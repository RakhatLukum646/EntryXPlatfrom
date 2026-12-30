"""Движок: этап сделки в CRM -> волны задач по ролям -> переход на следующий этап.

Состояние процесса хранится в CRM (этап, флаги, задачи). Здесь только служебная
таблица: какие задачи мост создал и какая волна этапа сейчас открыта.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
import logging
import math
import os
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

import carrier
import doc_check
import logistics
import report_journal as metrics
import report_inputs
from deal_names import short_name
from deal_split import DealParts
from logistics_request import LogisticsRequests
from trucks import COMPOSE_STEP, DEPARTURE_STAGE, REQUEST_STEP, Trucks
from twenty import Twenty

log = logging.getLogger("entryx.engine")
ROOT = Path(__file__).resolve().parent.parent
PROCESS = yaml.safe_load((ROOT / "process" / "stages.yaml").read_text(encoding="utf-8"))
STAGES = {s["key"]: s for s in PROCESS["stages"]}
OPTION_SETS = PROCESS.get("option_sets", {})
BRANCHES = PROCESS.get("branches", {})
DOC_TYPES = PROCESS.get("doc_types", {})
DEFAULT_OPTIONS = [{"label": "Подтвердить"}]
BOT_MARK = "Подготовил бот · подтвердите"
DRAFT_WAIT_SECONDS = 5
# Тексты задач агентами Dify. По умолчанию выключено: карточки — готовые тексты процесса (режим без ИИ),
# так карточка появляется сразу. Шаги нового вида (с `title`) агент не переписывает никогда.
AGENT_DRAFTS = os.getenv("AGENT_DRAFTS", "0") == "1"
INHERIT = ("role", "card", "head", "blocking")  # что шаг цепочки берёт у первого шага


def _normalize(step: dict) -> None:
    """Шаг нового вида (карточка как в прототипе) пишет `title`; старый код и генераторы читают `task`."""
    if step.get("title") and not step.get("task"):
        step["task"] = step["title"]
    for item in (step.get("chain") or []) + (step.get("spawn") or []):
        _normalize(item)


for _stage in PROCESS["stages"]:
    for _wave in _stage.get("waves", []):
        for _step in _wave:
            _normalize(_step)


def chain_next(step: dict) -> dict | None:
    """Следующая задача цепочки: приходит тому же человеку после выполнения предыдущей."""
    chain = step.get("chain") or []
    if not chain:
        return None
    return {**{k: step[k] for k in INHERIT if k in step}, **chain[0], "chain": chain[1:]}


def spawned(step: dict) -> list[dict]:
    """Задачи, которые открываются параллельно после этой (например, «договор подписан → Саше и Султану»)."""
    return [{**{k: step[k] for k in INHERIT if k in step}, **item} for item in step.get("spawn") or []]


# Дата из календаря карточки: «20 ноября» или «20 ноября 2027».
DATE_RE = re.compile(r"^\d{1,2} (января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)( \d{4})?$")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
BUSINESS_TZ = timezone(timedelta(hours=5))


def calendar_date(value: str) -> str:
    """Store ISO dates; accept old Russian dates while migrating existing deals."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        if DATE_RE.fullmatch(value):
            parts = value.split()
            return datetime(int(parts[2]) if len(parts) == 3 else datetime.now().year,
                            MONTHS.index(parts[1]) + 1, int(parts[0])).date().isoformat()
    except ValueError:
        pass
    raise ValueError("Выберите существующую дату в календаре.")


def money(value) -> str:
    """«6114163.39» → «6 114 163,39». Не число — как есть."""
    try:
        number = Decimal(str(value).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except InvalidOperation:
        return str(value)
    if not number.is_finite():
        return str(value)
    formatted = f"{number:,.2f}".replace(",", " ").replace(".", ",")
    return formatted[:-3] if formatted.endswith(",00") else formatted


PLACEHOLDER = re.compile(r"\{(\w+)(?::(first))?(?:\|([^}]*))?\}")
# «{techDoors?техническим:квартирным}»: текст по отметке или полю сделки (есть значение — первый вариант).
CONDITION = re.compile(r"\{(\w+)\?([^:{}]*):([^{}]*)\}")


def upload_kinds(opt: dict) -> list[str]:
    """Какие документы требует кнопка: `upload: spec` или `upload: [contract, spec]`."""
    kinds = opt.get("upload") or []
    return [kinds] if isinstance(kinds, str) else list(kinds)


def field_value(f: dict, value) -> str:
    """Значение поля для показа: у «да/нет» — подпись варианта, а не True/False."""
    if f.get("type") == "bool":
        return f["choices"][0] if value is True else ""  # «нет» в CRM не отличить от «не выбрано»: пусть выберут
    if f.get("not_past") and str(value or "") < datetime.now(BUSINESS_TZ).date().isoformat():
        return ""  # прошедшую «дату готовности» не подставляем заново
    return "" if value in (None, False) else str(value)


def delivery_date(deal: dict) -> str:
    """Срок поставки на объект: вписанный в сделку, а до этого — готовность плюс дорога (`transit_days`)."""
    try:
        if deal.get("readyDate"):
            return calendar_date(str(deal["readyDate"]).split(",")[0].strip())
        day = datetime.fromisoformat(calendar_date(str(deal.get("productionDue") or "").split(",")[0].strip()))
    except ValueError:
        return str(deal.get("readyDate") or "")
    return (day + timedelta(days=PROCESS.get("transit_days", 0))).date().isoformat()


def haul_delivery_date(deal: dict) -> str:
    """Срок доставки для договора перевозки. Раньше погрузки он быть не может — тогда пусто: впишет человек."""
    day = delivery_date(deal)
    try:
        if calendar_date(day.split(",")[0].strip()) < calendar_date(str(deal.get("productionDue") or "").split(",")[0].strip()):
            return ""
    except ValueError:
        pass
    return day


def validate_schedule(deal: dict, changes: dict, loaded: str = "") -> None:
    """Проверяем связанные даты до записи в CRM, в том числе при вводе из чата.
    `loaded` — день, когда подтвердили погрузку: загрузились раньше срока завода — считаем от него."""
    keys = {"productionDue", "borderDate", "readyDate"}
    changed = keys.intersection(k for k, v in changes.items() if str(v or "").strip())
    if not changed:
        return
    values = {**deal, **changes}
    dates = {}
    for key in keys:
        if values.get(key):
            try:
                dates[key] = calendar_date(str(values[key]).split(",")[0].strip())
            except ValueError:
                if key in changed:
                    raise
    if loaded and loaded < dates.get("productionDue", ""):  # подтвердить могли и позже погрузки — срок не поднимаем
        dates["productionDue"] = loaded
    for earlier, later, message in (
        ("productionDue", "borderDate", "Дата прохода границы не может быть раньше погрузки"),
        ("borderDate", "readyDate", "Дата доставки не может быть раньше прохода границы"),
        ("productionDue", "readyDate", "Дата доставки не может быть раньше погрузки"),
    ):
        if changed.intersection((earlier, later)) and earlier in dates and later in dates and dates[later] < dates[earlier]:
            raise ValueError(f"{message}: {dates[earlier]} → {dates[later]}. Проверьте обе даты.")


def next_weekday(weekday: int, after):
    """Ближайший такой день недели строго после `after`: в день запуска статус не спрашиваем."""
    return after + timedelta(days=(weekday - after.weekday() - 1) % 7 + 1)


def as_list(value) -> list:
    return value if isinstance(value, list) else [value] if value else []


def add_bank_days(start: date, days: int) -> date:
    """Банковские дни: без выходных и праздников из `holidays` процесса."""
    from business_calendar import add_bank_days as advance
    return advance(start, days, PROCESS.get('holidays') or [])


def overdue_days(deal: dict) -> str:
    """Сколько дней прошло после срока по договору (перенос по обещанию заказчика его не сдвигает)."""
    try:
        due = date.fromisoformat(str(deal.get("contractPaymentDue") or deal.get("paymentDue") or "")[:10])
    except ValueError:
        return ""
    late = (datetime.now(BUSINESS_TZ).date() - due).days
    return f"{late} дн." if late > 0 else ""


def payment_rest(deal: dict) -> str:
    """Сколько заказчик должен за поставку: счёт после отгрузки минус оплаченный аванс и частичные оплаты.
    У разделённого заказа из аванса вычитаем то, что уже зачтено в счетах других частей (`advanceCredited`)."""
    def num(key):
        try:
            return Decimal(str(deal.get(key) or "0").replace(" ", "").replace("\u00a0", "").replace(",", "."))
        except InvalidOperation:
            return Decimal(0)
    if not num("shipmentCustomerInvoiceSum"):
        return ""
    rest = num("shipmentCustomerInvoiceSum") - num("customerPaidSum")
    if deal.get("customerAdvancePaid"):
        rest -= max(num("customerAdvanceSum") - num("advanceCredited"), Decimal(0))
    return str(int(rest) if rest == rest.to_integral_value() else rest) if rest > 0 else ""


DOOR_DATIVE = {"Технические": "техническим", "Квартирные": "квартирным", "Межкомнатные": "межкомнатным",
               "Разные": "разным"}
# Сколько штук каждого типа отмечают в сделке с разными дверями (в CRM отдельных полей нет).
DOOR_MIX = ("salesDoorsTechnical", "salesDoorsApartment", "salesDoorsInterior")


def door_kind(deal: dict) -> str:
    """Тип дверей сделки; у старых сделок без него — по галочке «Технические двери»."""
    kind = deal.get("salesDoorType")
    return kind if kind in DOOR_DATIVE else "Технические" if deal.get("techDoors") else "Квартирные"


def render_required(values: dict) -> bool:
    """Рендер нужен для квартирных и межкомнатных дверей, в том числе в составе «Разных»."""
    kind = values.get("salesDoorType")
    if kind == "Разные":
        return any(str(values.get(k) or "0") not in ("0", "") for k in DOOR_MIX[1:])
    return kind in ("Квартирные", "Межкомнатные")


def fill(text: str, deal: dict) -> str | None:
    """«{deal}: Данил, …» → «ЖК Атлант: Данил, …». Поля сделки — по имени. Нет значения — None.

    `{поле:first}` — только до первой запятой: «16 ноября, по письму завода» → «16 ноября».
    `{поле|текст}` — если поле пустое, подставить текст (тогда None не будет).
    """
    ours = str(deal.get("ourCompany") or "").strip()
    kind = door_kind(deal)
    values = {"deal": short_name(deal.get("name")), "deliveryDate": delivery_date(deal),
              "doorKind": kind, "doorKindDative": DOOR_DATIVE[kind],
              # Имя менеджера этого заказа подставляет тот, кто показывает текст. Не назначен — обращаемся по роли.
              "managerName": "менеджер" if deal.get("managerName") == "Не назначен" else deal.get("managerName"),
              "paymentRest": payment_rest(deal), "overdueDays": overdue_days(deal),
              "contractPaymentDue": deal.get("contractPaymentDue") or deal.get("paymentDue"),
              "ourRequisites": (PROCESS.get("requisites") or {}).get(ours) or "",
              "haulDeliveryDate": haul_delivery_date(deal),
              "ourCompanyName": f"ТОО «{ours.upper()}»" if ours else ""}  # в сделке «Entryx», на бумаге — одно написание
    missing = False
    text = CONDITION.sub(lambda m: m.group(2) if values.get(m.group(1), deal.get(m.group(1))) else m.group(3),
                         text or "")

    def sub(m: re.Match) -> str:
        nonlocal missing
        v = values.get(m.group(1), deal.get(m.group(1)))
        if v in (None, "", False):
            if m.group(3) is not None:
                return m.group(3)
            missing = True
            return ""
        if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            try:
                d = datetime.strptime(v, "%Y-%m-%d")
                v = f"{d.day} {MONTHS[d.month - 1]}" + (f" {d.year}" if d.year != datetime.now().year else "")
            except ValueError:
                pass
        if m.group(1) in PROCESS.get("money_fields", []):
            return money(v)
        return str(v).split(",")[0].strip() if m.group(2) else str(v)

    out = PLACEHOLDER.sub(sub, text or "")
    return None if missing else out


def checks_of(step: dict, deal: dict) -> list[str]:
    """Пункты проверки для этой сделки: условия `when`/`unless`, подстановки, запасной текст `alt`."""
    out = []
    for c in step.get("checks") or []:
        c = {"t": c} if isinstance(c, str) else c
        if c.get("when") and not deal.get(c["when"]):
            continue
        if c.get("unless") and deal.get(c["unless"]):
            continue
        text = fill(c["t"], deal)
        if text is None:
            text = c.get("alt")
        if text:
            out.append(text)
    return out


DEAL_KEYS = ["name", "stage", "amount", "closeDate", *PROCESS["flags"], *PROCESS["fields"], *PROCESS.get("bot_fields", {})]


def slim_deal(deal: dict) -> dict:
    """Только поля сделки, нужные агенту (без служебных полей Twenty)."""
    out = {k: deal.get(k) for k in DEAL_KEYS if deal.get(k) not in (None, "", False)}
    if out.get("stage") in STAGES:
        out["stage"] = STAGES[out["stage"]]["label"]
    amount = deal.get("amount") or {}
    if amount.get("amountMicros"):
        out["amount"] = f"{amount['amountMicros'] / 1_000_000:,.0f} {amount.get('currencyCode', '')}".replace(",", " ")
    return out


class TaskUnavailableError(ValueError):
    """Задача или связанная сделка больше не доступны для подтверждения."""


class Pending(ValueError):
    """Ответ принят в работу, но задачу закроет бот позже (ПТО переводит файл). Текст — для человека."""


ADD_CARRIER = "Добавить ТОО"


class Store:
    def carriers(self) -> list[str]:
        return [r[0] for r in self.db.execute("select name from carrier order by name collate nocase")]

    def add_carrier(self, name: str, bin_: str) -> None:
        with self.lock:
            self.db.execute("insert or replace into carrier values (?,?,?)",
                            (name, bin_, datetime.now(timezone.utc).isoformat(timespec="seconds")))
            self.db.commit()

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()  # одно соединение на потоки опроса, чата и агентов
        metrics.setup(self.db)
        self.db.executescript(
            """
            create table if not exists deal(id text primary key, stage text, wave integer, held text);
            create table if not exists task(id text primary key, deal_id text, stage text, wave integer,
                role text, card text, blocking integer, done integer default 0);
            create table if not exists task_creator_history(
                revision integer primary key autoincrement, task_id text not null, deal_id text not null,
                creator text, display_name text not null, changed_by text, at text not null);
            create index if not exists task_creator_by_deal on task_creator_history(deal_id,task_id,revision);
            create table if not exists event(id integer primary key autoincrement, deal_id text, at text,
                kind text, text text);
            """
        )
        try:
            self.db.execute("alter table task add column due text")  # срок задачи: для статуса «Просрочено»
        except sqlite3.OperationalError:
            pass
        try:
            self.db.execute("alter table task add column spec text")  # шаг или ветка задачи (JSON): варианты ответа
        except sqlite3.OperationalError:
            pass
        try:
            self.db.execute("alter table task add column at text")  # когда мост создал задачу: для досоздания волны
        except sqlite3.OperationalError:
            pass
        # Перевозчики, уже заведённые в системе: Руслан выбирает из списка, новых добавляет кнопкой «Добавить ТОО».
        self.db.execute("create table if not exists carrier(name text primary key, bin text, at text)")
        # Вариант ответа, для которого бот ждёт причину следующим сообщением (по агенту чата).
        self.db.execute("create table if not exists pending(agent text primary key, task_id text, opt integer)")
        # Поля карточки, которые человек написал текстом в чате, пока карточка ждёт файлы или остальные поля.
        self.db.execute("create table if not exists draft(task_id text primary key, fields text, at text)")
        # Ответ человека на карточку (для ленты чата: что нажал, что отметил и вписал, что ответил бот).
        self.db.execute(
            "create table if not exists answer(task_id text primary key, deal_id text, role text, at text,"
            " label text, reply text, data text)"
        )
        # Документы сделки: файл лежит в папке моста, в CRM — ссылка в задаче.
        self.db.execute(
            "create table if not exists doc(id text primary key, deal_id text, task_id text, kind text,"
            " name text, size integer, at text, role text)"
        )
        # Индексы и журнал WAL: цикл синхронизации читает базу сотни раз за проход, без них он держал общий замок десятки секунд.
        for ddl in (
            "create index if not exists task_deal on task(deal_id, done)",
            "create index if not exists task_open on task(done)",
            "create index if not exists event_deal on event(deal_id, id)",
            "create index if not exists answer_deal on answer(deal_id)",
            "create index if not exists doc_deal on doc(deal_id)",
        ):
            self.db.execute(ddl)
        try:
            self.db.execute("pragma journal_mode=wal")
            self.db.execute("pragma synchronous=normal")
        except sqlite3.OperationalError:
            pass  # файловая система без WAL — остаёмся на обычном журнале
        self.db.commit()

        self.db.execute('CREATE TABLE IF NOT EXISTS factory_contact(factory_key TEXT PRIMARY KEY,factory TEXT NOT NULL,address TEXT NOT NULL,contact TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS factory_contact_history(id INTEGER PRIMARY KEY,factory_key TEXT NOT NULL,body TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL)')

    def factory_contact(self,factory):
        from payments import company_key
        row=self.db.execute('SELECT address,contact FROM factory_contact WHERE factory_key=?',(company_key(factory or ''),)).fetchone()
        return {'pickupAddress':row[0],'factoryContact':row[1]} if row else {}

    def save_factory_contact(self,factory,address,contact,actor):
        from payments import company_key
        key=company_key(factory or '')
        if not key or not address or not contact:return
        with self.lock:
            if self.factory_contact(factory)=={'pickupAddress':address,'factoryContact':contact}:return
            at=datetime.now(timezone.utc).isoformat()
            self.db.execute('INSERT INTO factory_contact VALUES(?,?,?,?,?,?) ON CONFLICT(factory_key) DO UPDATE SET factory=excluded.factory,address=excluded.address,contact=excluded.contact,actor=excluded.actor,at=excluded.at',(key,factory,address,contact,actor,at))
            self.db.execute('INSERT INTO factory_contact_history(factory_key,body,actor,at) VALUES(?,?,?,?)',(key,json.dumps({'address':address,'contact':contact},ensure_ascii=False),actor,at))
            self.db.commit()

    def save_answer(self, task_id: str, deal_id: str, role: str, label: str, reply: str, data: dict,
                    *, answered_at: str | None = None) -> None:
        with self.lock:
            self.db.execute(
                "insert or replace into answer values (?,?,?,?,?,?,?)",
                (task_id, deal_id, role, answered_at or datetime.now(timezone.utc).isoformat(timespec="seconds"), label, reply,
                 json.dumps(data, ensure_ascii=False)),
            )
            self.db.commit()

    def step_state(self, deal_id: str, step_id: str, truck: str | None = None) -> tuple[bool | None, str]:
        """Задача шага по сделке (или по одной её фуре): (закрыта, последняя нажатая кнопка).
        (None, "") — задачи ещё не было."""
        state: tuple[bool | None, str] = (None, "")
        for done, spec, label in self.db.execute(
                "select t.done, t.spec, a.label from task t left join answer a on a.task_id=t.id"
                " where t.deal_id=? and t.done<2 order by t.rowid", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == step_id and not step.get("branch") and (not truck or step.get("truck") == truck):
                state = (bool(done), label or "")
        return state

    def loaded_on(self, deal_id: str) -> str:
        """День (по Астане), когда подтвердили погрузку у завода: закрытая задача 5/8. Пусто — ещё не грузили."""
        for spec, at in self.db.execute(
                "select t.spec, a.at from task t join answer a on a.task_id=t.id"
                " where t.deal_id=? and t.done=1 order by a.at", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == "5/8" and not step.get("branch"):
                return datetime.fromisoformat(at).astimezone(BUSINESS_TZ).date().isoformat()
        return ""

    def answers(self, deal_id: str, roles: list[str]) -> list[dict]:
        marks = ",".join("?" * len(roles)) or "null"
        rows = self.db.execute(
            f"select a.task_id, a.at, a.label, a.reply, a.data, t.spec, t.role from answer a join task t on t.id=a.task_id"
            f" where a.deal_id=? and a.role in ({marks}) order by a.at", (deal_id, *roles),
        ).fetchall()
        return [{"task_id": r[0], "at": r[1], "label": r[2], "reply": r[3], "data": json.loads(r[4] or "{}"),
                 "step": json.loads(r[5] or "{}"), "role": r[6]} for r in rows]

    def add_doc(self, doc_id: str, deal_id: str, task_id: str, kind: str, name: str, size: int, role: str) -> None:
        with self.lock:
            self.db.execute(
                "insert into doc values (?,?,?,?,?,?,?,?)",
                (doc_id, deal_id, task_id, kind, name, size, datetime.now(timezone.utc).isoformat(timespec="seconds"), role),
            )
            self.db.commit()

    def docs(self, deal_id: str, kind: str | None = None) -> list[dict]:
        q, args = "select id, task_id, kind, name, size, at, role from doc where deal_id=?", [deal_id]
        if kind:
            q, args = q + " and kind=?", args + [kind]
        return [dict(zip(("id", "task_id", "kind", "name", "size", "at", "role"), r))
                for r in self.db.execute(q + " order by at, rowid", args)]

    def contract_draft(self, deal_id: str, step_id: str, kind: str):
        if step_id == "П7/1" and kind in ("sales_contract_draft", "sales_spec_draft"):
            docs = self.docs(deal_id, kind)
            return docs[-1] if docs else None
        return None

    def doc(self, doc_id: str) -> dict | None:
        r = self.db.execute("select id, deal_id, kind, name from doc where id=?", (doc_id,)).fetchone()
        return dict(zip(("id", "deal_id", "kind", "name"), r)) if r else None

    def signed(self, deal_id: str, key: str) -> set[str]:
        """Кто подписал документ `key` в этой сделке (роли)."""
        return {role for role, data in self.db.execute(
            "select role, data from answer where deal_id=?", (deal_id,)) if json.loads(data or "{}").get("sign") == key}

    def tasks_after(self, deal_id: str, stage: str, wave: int, since: str | None) -> list[dict]:
        """Шаги задач волны, созданных после входа в этап (для досоздания цепочек)."""
        rows = self.db.execute(
            "select spec, done from task where deal_id=? and stage=? and wave=? and coalesce(at, '9999') >= ?",
            (deal_id, stage, wave, since or ""),
        ).fetchall()
        return [{**json.loads(s or "{}"), "_done": d == 1} for s, d in rows]

    def log(self, deal_id: str, kind: str, text: str) -> None:
        """Журнал процесса для трекера: stage, task, done, held, manual."""
        with self.lock:
            self.db.execute(
                "insert into event(deal_id, at, kind, text) values (?,?,?,?)",
                (deal_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), kind, text),
            )
            self.db.commit()
        # The event/outbox transaction is committed before waking the delivery worker.
        callback = getattr(self, "on_event_created", None)
        if callback:
            try:
                callback()
            except Exception:
                log.exception("Could not wake push delivery worker")

    def events(self, deal_id: str, limit: int = 40) -> list[tuple[str, str, str]]:
        return self.db.execute(
            "select at, kind, text from event where deal_id=? order by id desc limit ?", (deal_id, limit)
        ).fetchall()

    def stage_since(self, deal_id: str) -> str | None:
        row = self.db.execute(
            "select at from event where deal_id=? and kind in ('stage','manual') order by id desc limit 1", (deal_id,)
        ).fetchone()
        return row[0] if row else None

    def deal(self, deal_id: str) -> tuple[str | None, int, str | None]:
        row = self.db.execute("select stage, wave, held from deal where id=?", (deal_id,)).fetchone()
        return (row[0], row[1], row[2]) if row else (None, 0, None)

    def set_deal(self, deal_id: str, stage: str, wave: int, held: str | None = None) -> None:
        with self.lock:
            previous = self.deal(deal_id)[0]
            self.db.execute("insert or replace into deal values (?,?,?,?)", (deal_id, stage, wave, held))
            if previous != stage:
                metrics.record(self, deal_id, "transition", stage=stage, previous=previous)
            self.db.commit()

    def add_task(self, task_id: str, deal_id: str, stage: str, wave: int, step: dict, due: str | None = None) -> None:
        with self.lock:
            self.db.execute(
                "insert or replace into task(id, deal_id, stage, wave, role, card, blocking, due, spec, at)"
                " values (?,?,?,?,?,?,?,?,?,?)",
                (task_id, deal_id, stage, wave, step["role"], step["card"], int(step.get("blocking", True)), due,
                 json.dumps(step, ensure_ascii=False), datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            from core_context import task_actor
            login, name = task_actor.get() or (None, "Система")
            self.db.execute(
                "INSERT INTO task_creator_history(task_id,deal_id,creator,display_name,changed_by,at) "
                "SELECT ?,?,?,?,?,? WHERE NOT EXISTS "
                "(SELECT 1 FROM task_creator_history WHERE deal_id=? AND task_id=?)",
                (task_id, deal_id, login, name, login, datetime.now(timezone.utc).isoformat(), deal_id, task_id))
            self.db.commit()

    def task_creators(self, deal_id):
        rows = self.db.execute(
            "SELECT task_id,revision,creator,display_name FROM task_creator_history "
            "WHERE deal_id=? ORDER BY revision", (deal_id,))
        return {tid: (rev, login, name) for tid, rev, login, name in rows}

    def change_creator(self, deal_id, task_id, revision, login, name, actor):
        # Check the deal and revision in the same statement as the write.
        with self.lock, self.db:
            result = self.db.execute(
                "INSERT INTO task_creator_history(task_id,deal_id,creator,display_name,changed_by,at) "
                "SELECT id,deal_id,?,?,?,? FROM task WHERE id=? AND deal_id=? AND "
                "coalesce((SELECT max(revision) FROM task_creator_history WHERE task_id=? AND deal_id=?),0)=?",
                (login, name, actor, datetime.now(timezone.utc).isoformat(),
                 task_id, deal_id, task_id, deal_id, revision))
            return result.rowcount == 1

    def wave_roles(self, deal_id: str, stage: str, wave: int, since: str | None) -> list[tuple[str, str]]:
        """(роль, карточка) задач этой волны, созданных после входа в этап. Старые строки без `at` — считаем созданными."""
        return self.db.execute(
            "select role, card from task where deal_id=? and stage=? and wave=? and coalesce(at, '9999') >= ?",
            (deal_id, stage, wave, since or ""),
        ).fetchall()

    def task_row(self, task_id: str) -> tuple | None:
        return self.db.execute(
            "select id, deal_id, stage, wave, role, card, blocking, spec from task where id=?", (task_id,)
        ).fetchone()

    def set_pending(self, agent: str, task_id: str | None, opt: int = 0) -> None:
        from core_context import identity
        if identity.get():agent=agent+'|'+identity.get()
        with self.lock:
            if task_id:
                self.db.execute("insert or replace into pending values (?,?,?)", (agent, task_id, opt))
            else:
                self.db.execute("delete from pending where agent=?", (agent,))
            self.db.commit()

    def pending(self, agent: str) -> tuple[str, int] | None:
        from core_context import identity
        if identity.get():agent=agent+'|'+identity.get()
        row = self.db.execute("select task_id, opt from pending where agent=?", (agent,)).fetchone()
        return (row[0], row[1]) if row else None

    def draft(self, task_id: str) -> dict:
        row = self.db.execute("select fields from draft where task_id=?", (task_id,)).fetchone()
        return json.loads(row[0]) if row else {}

    def set_draft(self, task_id: str, fields: dict | None) -> None:
        with self.lock:
            if fields:
                self.db.execute("insert or replace into draft values (?,?,?)", (
                    task_id, json.dumps(fields, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(timespec="seconds")))
            else:
                self.db.execute("delete from draft where task_id=?", (task_id,))
            self.db.commit()

    def open_task_ids(self) -> list[str]:
        return [r[0] for r in self.db.execute("select id from task where done=0")]

    def mark_done(self, task_id: str) -> tuple[str, str, int] | None:
        with self.lock:
            row = self.db.execute("select deal_id, stage, wave from task where id=? and done=0", (task_id,)).fetchone()
            if row:
                self.db.execute("update task set done=1 where id=?", (task_id,))
                metrics.record(self, row[0], "closed", task_id)
                self.db.commit()
            return row

    def drop(self, task_id: str) -> None:
        """Закрыть задачу без ответа (done=2): её цепочка не продолжается."""
        with self.lock:
            self.db.execute("update task set done=2 where id=? and done=0", (task_id,))
            self.db.commit()

    def wave_open_blocking(self, deal_id: str, stage: str, wave: int) -> int:
        return self.db.execute(
            "select count(*) from task where deal_id=? and stage=? and wave=? and blocking=1 and done=0",
            (deal_id, stage, wave),
        ).fetchone()[0]


class Agents:
    """Вызов агентов Dify. Нет ключа агента — задача создаётся по шаблону (ручная версия)."""

    def __init__(self, api_base: str) -> None:
        self.api_base = api_base.rstrip("/")

    def key_for(self, agent: str) -> str | None:
        return os.getenv(f"DIFY_KEY_{agent.upper()}") or None

    def draft(self, agent: str, role: str, stage: dict, deal: dict, steps: list[dict]) -> list[dict]:
        key = self.key_for(agent)
        if key and AGENT_DRAFTS and not any(s.get("title") for s in steps):
            try:
                return self._call_dify(key, role, stage, deal, steps)
            except Exception as exc:  # агент недоступен — не останавливаем процесс
                log.warning("agent %s failed, using template: %s", agent, exc)
        return [self._template(step) for step in steps]

    def _call_dify(self, key: str, role: str, stage: dict, deal: dict, steps: list[dict]) -> list[dict]:
        r = httpx.post(
            f"{self.api_base}/chat-messages",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "inputs": {
                    "role": f"{PROCESS['roles'][role]['person']} ({PROCESS['roles'][role]['name']})",
                    "stage": stage["label"],
                    "stage_key": stage["key"],
                    "deal": json.dumps(slim_deal(deal), ensure_ascii=False, default=str)[:19000],
                    "steps": json.dumps([{k: v for k, v in s.items() if k != "opts"} for s in steps], ensure_ascii=False),
                },
                "query": "РЕЖИМ: ЗАДАЧИ. Подготовь задачи по шагам, которые открылись.",
                "response_mode": "blocking",
                "user": "entryx-bridge",
            },
            timeout=DRAFT_WAIT_SECONDS,
        )
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
        text = re.sub(r"^```(?:json)?|```$", "", r.json()["answer"].strip(), flags=re.M).strip()
        drafted = json.loads(text)["tasks"]
        if len(drafted) != len(steps):
            raise RuntimeError(f"agent returned {len(drafted)} tasks for {len(steps)} steps")
        return [{"title": d["title"], "body": d["body"], "by_agent": True} for d in drafted]

    @staticmethod
    def _template(step: dict, deal: dict | None = None) -> dict:
        if step.get("title"):  # карточка нового вида: короткий текст и чек-лист
            deal = deal or {}
            body = fill(step.get("ask") or "", deal) or step.get("ask") or ""
            checks = checks_of(step, deal)
            if checks:
                body += "\n\n" + "\n".join(f"- [ ] {c}" for c in checks)
            return {"title": step["title"], "body": body.strip(), "by_agent": False}
        body = step["task"]
        if step.get("rules"):
            body += "\n\n**Правила**\n" + "\n".join(f"- {r}" for r in step["rules"])
        return {"title": step["task"].split(".")[0], "body": body, "by_agent": False}


def options_of(step: dict | None) -> list[dict]:
    """Кнопки ответа на задачу: свои кнопки шага, набор из option_sets или одна «Подтвердить»."""
    step = step or {}
    return step.get("options") or OPTION_SETS.get(step.get("opts"), DEFAULT_OPTIONS)


def process_steps(step: dict):
    """Resolve inherited roles and flat chains exactly as task completion does."""
    yield step
    for item in spawned(step):
        yield from process_steps(item)
    nxt = chain_next(step)
    if nxt:
        yield from process_steps(nxt)


STEP_CATALOG = {step["id"]: step for stage in STAGES.values() for wave in stage.get("waves", [])
                for root in wave for step in process_steps(root) if step.get("id")}


def step_key(step: dict) -> tuple:
    """Какой это шаг: номер карточки и фура."""
    return step.get("id"), step.get("truck")


def step_of(row: tuple) -> dict | None:
    """Шаг процесса задачи: из сохранённого JSON, а для старых задач — поиском по этапу, роли и карточке."""
    _, _, stage, wave, role, card, _, spec = row
    if spec:
        step = json.loads(spec)
        # У уже открытых задач сохранена прежняя версия формы.
        step_id = step.get("id")
        if stage.startswith("SALES_") and re.fullmatch(r"Продажи · П[1-7]", step.get("head") or ""):
            step["head"] = "Продажи"
        if step_id == "П1/1":
            current = STEP_CATALOG[step_id]
            step.update(fields=current["fields"], ask=current["ask"], options=current["options"])
        elif step_id == "П2/1":
            fields = step.get("fields") or []
            if not any(field["key"] == "salesDoorType" for field in fields):
                door = [f for f in STEP_CATALOG[step_id]["fields"] if f["key"] in ("salesDoorType", *DOOR_MIX)]
                step["fields"] = [*door, *(f for f in fields if f["key"] != "techDoors")]
            deadline = next(f for f in STEP_CATALOG[step_id]["fields"] if f["key"] == "salesRequestedProductionDate")
            step["fields"] = [
                deadline if f["key"] == "salesRequestedProductionDays"
                else {**f, "collapse": True} if f["key"] in ("salesDoorType", "doorsCount")
                else f
                for f in step["fields"]
            ]
            optional = step.get("optional_docs") or []
            if "sales_render" not in optional:
                step["optional_docs"] = [*optional, "sales_render"]
            for option in step.get("options") or []:
                if upload_kinds(option) == ["sales_tz"]:
                    option["slot"] = True
        elif step_id in ("П4/1", "П5/1"):
            current = STEP_CATALOG[step_id]
            step.update(ask=current["ask"], docs=current["docs"], fields=current["fields"], options=current["options"], checks=[])
        elif step_id == "П7/2":
            step["info"] = STEP_CATALOG[step_id]["info"]
        elif step_id == "П7/6":
            definitions = {f["key"]: f for f in STEP_CATALOG[step_id]["fields"]
                           if f["key"] in ("siteChiefName", "siteChiefPhone", "salesOriginals")}
            step["fields"] = [definitions.get(f["key"], f) for f in step.get("fields") or []
                              if f["key"] != "salesChiefIsContact"]
            stored_keys = {f["key"] for f in step["fields"]}
            step["fields"].extend(f for key, f in definitions.items() if key not in stored_keys)
        elif step_id == "П6/скидка" and role == "yulia":
            step["sales_workspace"] = True
            options = step.get("options") or []
            decline = next(option for option in PROCESS["branches"]["sales_discount"]["options"]
                           if option.get("sales_discount_declined"))
            step["options"] = [option for option in options if not option.get("sales_discount_declined")] + [decline]
        elif step_id == "1/6":
            fields = step.get("fields", [])
            if fields and not any(f["key"] == "invoiceNumber" for f in fields):
                fields.insert(1, {"key": "invoiceNumber", "label": "Номер счёта", "required": False})
            for field in fields:
                if field["key"] == "factoryReadyDate":
                    field["required"] = True
        return step
    waves = STAGES.get(stage, {}).get("waves", [])
    for s in (waves[wave] if wave < len(waves) else []):
        if s["role"] == role and s["card"] == card:
            return s
    return None


def rework_step(row_step: dict, back: dict, who: str, reason: str) -> dict:
    """Согласующий вернул документ: задача «исправить и загрузить» с той же цепочкой — согласование идёт заново."""
    source = STEP_CATALOG[back["to"]]
    kind = upload_kinds(options_of(source)[0])[0]
    person = PROCESS["roles"][source["role"]]["person"]
    why = re.sub(r"[{}]", "", reason or "").strip()  # фигурные скобки fill() принял бы за поле сделки
    ask = (f"{{deal}}: {person}, замечания ({who}): «{why}». Исправь и загрузи новую версию. "
           f"Согласование пойдёт заново: {back['order']}.")
    return {**source, "title": back["title"], "task": back["title"], "ask": ask, "checks": [], "docs": [kind],
            "open": "Открыть", "due_days": 1, "branch": "rework"}


class Engine:
    before_apply = None  # проверка перед ответом на задачу (подключает сервис ПТО)
    mailer = None  # письма заводу с почты бота (mailer.Mailer), кнопка с `mail: true`
    registry = None  # реестр платежей (registry.Registry), кнопка с `registry: true`
    doc_text = None  # (сделка, вид документа) → прочитанный текст (подключает приложение)
    doc_model = None  # (сделка, вид документа) → что модель прочитала на фото или в pdf (подключает приложение)
    document_reviewer = None  # документы поставки: извлечение, сверка и проверка перед сохранением

    def __init__(self, crm: Twenty, agents: Agents, store: Store) -> None:
        self.crm, self.agents, self.store = crm, agents, store
        self.trucks = Trucks(self)  # фуры: несколько заказов в машине, большой заказ — в нескольких
        self.requests = LogisticsRequests(self)  # заявка «ЛГ-NNN»: одна машина, несколько заказов и заводов
        self.parts = DealParts(self)  # частичная отгрузка: «N из M» и остаток
        self.draft_pool = ThreadPoolExecutor(max_workers=len(PROCESS["roles"]))
        self.default_member = os.getenv("TWENTY_DEFAULT_MEMBER_ID") or None
        if not self.default_member:
            members = crm.list("workspaceMembers")
            self.default_member = members[0]["id"] if members else None

    # --- flags ---------------------------------------------------------------
    @staticmethod
    def flag(deal: dict, name: str | None) -> bool:
        return True if not name else bool(deal.get(name))

    def needed(self, deal: dict, item: dict) -> bool:
        if item.get('id') in ('П7/2','П7/3','П7/4'):
            from sales_book import book_of
            if item['id'] in (book_of(self).latest(deal['id'],'p7_package') or {}).get('retained',{}):
                return False
        return self.flag(deal, item.get("when"))

    def available_on(self, step: dict, deal: dict):
        deal = self.trucks.view(deal, step)  # у задачи фуры даты берутся из фуры
        if step.get('_test_opened_on'):
            return datetime.fromisoformat(step['_test_opened_on']).date()
        if step.get('_on'):  # дата самой задачи (еженедельный запрос статуса), не поле сделки
            return datetime.fromisoformat(step['_on']).date()
        value = deal.get(step.get("available_field"))
        if not value:
            return None
        try:
            return datetime.fromisoformat(calendar_date(str(value))).date() + timedelta(days=step.get("available_days", 0))
        except ValueError:
            return None

    def stage_limit(self, stage: dict, step: dict, deal: dict) -> str | None:
        """Общий срок от входа в этап. Параллельные ветки и переносы живут по своему графику."""
        days = stage.get("stage_days")
        if days is None or step.get("branch") or step.get("card") == "7":
            return None
        if step.get("blocking") is False and stage["key"] not in {"POGRUZKA", "RAZGRUZKA"}:
            return None
        if any(step.get(k) for k in ("_on", "_due", "_test_opened_on", "weekly", "due_today")):
            return None
        if self.store.deal(deal["id"])[0] != stage["key"]:
            return None
        since = self.store.stage_since(deal["id"])
        if not since:
            return None
        start = datetime.fromisoformat(since).astimezone(BUSINESS_TZ)
        limit = start + timedelta(days=days)
        if days == 0:
            limit = limit.replace(hour=18, minute=0, second=0, microsecond=0)
        return limit.isoformat()

    def due_from_field(self, step: dict, deal: dict) -> str | None:
        """Срок задачи по дате из сделки (`due_field` ± `due_offset`), 18:00 по Астане."""
        deal = self.trucks.view(deal, step)
        if step.get('_due'):  # человек перенёс напоминание (`snooze`)
            return datetime.fromisoformat(step['_due']).replace(hour=18, tzinfo=BUSINESS_TZ).isoformat()
        if step.get('_test_opened_on'):
            return datetime.fromisoformat(step['_test_opened_on']).replace(hour=18, tzinfo=BUSINESS_TZ).isoformat()
        if step.get('_on'):
            return datetime.fromisoformat(step['_on']).replace(hour=18, tzinfo=BUSINESS_TZ).isoformat()
        cap = step.get("_stage_limit")
        value = deal.get(step.get("due_field"))
        if not value:
            return cap
        try:
            day = datetime.fromisoformat(calendar_date(str(value))) + timedelta(days=step.get("due_offset", 0))
        except ValueError:
            return cap
        deadline = day.replace(hour=18, tzinfo=BUSINESS_TZ).isoformat()
        return min(deadline, cap) if cap else deadline

    @staticmethod
    def due_limit(step: dict, deal: dict) -> str | None:
        """Не позже чем за `due_before_days` до даты `due_before` (раскладка — до отгрузки), но не раньше сегодня."""
        value = deal.get(step.get("due_before"))
        if not value:
            return None
        try:
            day = datetime.fromisoformat(calendar_date(str(value))).date() - timedelta(days=step.get("due_before_days", 0))
        except ValueError:
            return None
        return max(day, datetime.now(BUSINESS_TZ).date()).isoformat()

    def refresh_due(self, deal: dict) -> None:
        """Дату в сделке перенесли (в карточке или в CRM) — сроки уже открытых задач переносятся вместе с ней."""
        rows = self.store.db.execute(
            "select id, spec, due from task where deal_id=? and done=0", (deal["id"],)).fetchall()
        for task_id, spec, due in rows:
            new = self.due_from_field(json.loads(spec or "{}"), deal)
            if new and new != due:
                self.crm.update("tasks", task_id, {"dueAt": new})
                with self.store.lock:
                    self.store.db.execute("update task set due=? where id=?", (new, task_id))
                    self.store.db.commit()
                log.info("deal %s: due of task %s moved to %s", deal.get("name"), task_id, new)

    def pending_before(self,step,deal):
        # Missing history is allowed for legacy deals imported at a later stage.
        return [key for key in step.get('after_steps',[])
                if self.store.step_state(deal.get('id'),key,step.get('truck'))[0] is False]

    def available(self, step: dict, deal: dict) -> bool:
        if self.pending_before(step,deal):return False
        day = self.available_on(step, deal)
        return day is None or day <= datetime.now(BUSINESS_TZ).date()

    def open_today(self, task_id: str) -> dict:
        """Open this scheduled task only; leave source dates, other tasks and future waves unchanged."""
        row = self.store.task_row(task_id)
        if not row:
            raise TaskUnavailableError('Задача не найдена.')
        done = self.store.db.execute('SELECT done FROM task WHERE id=?', (task_id,)).fetchone()[0]
        task = self.crm.get('tasks', task_id)
        deal = self.crm.get('opportunities', row[1])
        if done or not task or task.get('status') == 'DONE' or not deal:
            raise TaskUnavailableError('Задача уже закрыта или сделка удалена.')
        if STAGES.get(deal.get('stage'), {}).get('service'):
            raise TaskUnavailableError('Сделка отложена или отменена.')
        step = step_of(row) or {}
        if self.pending_before(step,deal):
            raise TaskUnavailableError('Сначала подтвердите готовность участка и договорённость с грузчиками.')
        if self.available(step, deal):
            return {'available': True, 'changed': False}
        step = {**step, '_test_opened_on': datetime.now(BUSINESS_TZ).date().isoformat()}
        due = self.due_from_field(step, deal)
        self.crm.update('tasks', task_id, {'dueAt': due})
        with self.store.lock:
            self.store.db.execute('UPDATE task SET spec=?,due=? WHERE id=?',
                (json.dumps(step, ensure_ascii=False), due, task_id))
            self.store.db.commit()
        self.store.log(row[1], 'info', 'Для теста открыта на сегодня задача: ' + (step.get('title') or task.get('title') or task_id))
        return {'available': True, 'changed': True, 'date': step['_test_opened_on']}

    # --- entry points --------------------------------------------------------
    def on_deal(self, deal: dict) -> None:
        if self.parts.pending(deal["id"]):
            return  # копия сделки, которую деление ещё не записало
        if self.parts.complete(deal["id"]):  # деление оборвалось на полпути — доделали
            deal = self.crm.get("opportunities", deal["id"])
        from sales_book import book_of
        book_of(self).poll(deal)
        metrics.observe(self.store, deal)
        stage_key = deal.get("stage")
        if stage_key not in STAGES:
            return
        if not STAGES[stage_key].get("service"):
            self.requests.finish(deal["id"])  # отправка заявки оборвалась на полпути — доделываем
            self.refresh_due(deal)
            self.drop_stale(deal, stage_key)
        if not STAGES[stage_key].get("service") and stage_key != "OPLACHENO":
            self.repair_continuations(deal)
        known_stage, wave, held = self.store.deal(deal["id"])
        if known_stage != stage_key:
            log.info("deal %s: stage %s -> %s", deal.get("name"), known_stage, stage_key)
            if known_stage is None:
                self.store.log(deal["id"], "stage", f"Сделка в процессе: этап «{STAGES[stage_key]['label']}»")
            else:
                prev = STAGES.get(known_stage, {}).get("label", known_stage)
                self.store.log(deal["id"], "manual", f"Сделку перевели вручную: «{prev}» → «{STAGES[stage_key]['label']}»")
            self.open_wave(deal, stage_key, 0)
        elif held:
            self.try_advance(deal, stage_key)
        else:
            self.heal(deal, stage_key, wave)
        self.repeat_weekly(deal)

    # --- этап по дате и еженедельные задачи ----------------------------------
    @staticmethod
    def leave_date(deal: dict, stage_key: str):
        """С какого дня бот переводит сделку с этапа (`leave_on`). None — даты в сделке нет."""
        rule = STAGES.get(stage_key, {}).get("leave_on")
        if not rule:
            return None
        try:
            day = datetime.fromisoformat(calendar_date(str(deal.get(rule["field"]) or "").split(",")[0].strip()))
        except ValueError:
            return None
        return day.date() + timedelta(days=rule.get("offset", 0))

    def waits(self, deal: dict, stage_key: str) -> bool:
        """Все задачи этапа закрыты, но переводить сделку рано."""
        rule = STAGES[stage_key].get("leave_on")
        if not rule:
            return False
        day = self.leave_date(deal, stage_key)
        if day:
            return datetime.now(BUSINESS_TZ).date() < day
        made = self.store.tasks_after(deal["id"], stage_key, 0, self.store.stage_since(deal["id"]))
        return not any(s.get("id") == rule["answer"] and s["_done"] for s in made)

    def schedule_weekly(self, step: dict, deal: dict) -> dict | None:
        """Дата еженедельной задачи. None — до перевода сделки такого дня уже не будет."""
        today = datetime.now(BUSINESS_TZ).date()
        day = next_weekday(step["weekly"], today)
        stage_key = deal.get("stage")
        leave = self.leave_date(deal, stage_key)
        if leave and day >= leave:
            return None
        return {**step, "_on": day.isoformat()}

    @staticmethod
    def weekly_chains() -> dict[str, set[str]]:
        """Еженедельный шаг → карточки его цепочки."""
        return {s["id"]: {x.get("id") for x in process_steps(s)}
                for st in STAGES.values() for w in st.get("waves", []) for s in w if "weekly" in s}

    def repeat_weekly(self, deal: dict) -> None:
        """Статус спрошен, а сделка всё ещё на этапе — ставим тот же вопрос на следующую неделю.
        Сделка ушла с этапа — неотвеченные еженедельные вопросы закрываем."""
        stage_key = deal.get("stage")
        # `deal` мог устареть: пока шла обработка, бот перевёл сделку дальше (это уже обработано при переводе).
        if stage_key not in STAGES or self.store.deal(deal["id"])[0] != stage_key:
            return
        rows = self.store.db.execute(
            "select id, stage, spec, done from task where deal_id=? order by rowid", (deal["id"],)).fetchall()
        specs = [(task_id, stage, json.loads(spec or "{}"), done) for task_id, stage, spec, done in rows]
        chains = self.weekly_chains()
        for ids in chains.values():
            own = [t for t in specs if t[2].get("id") in ids]
            for task_id, stage, step, done in own:
                if not done and stage != stage_key:
                    self.close_unasked(deal, task_id, stage_key)
        if STAGES[stage_key].get("service"):
            return
        wave = self.store.deal(deal["id"])[1]
        since = self.store.stage_since(deal["id"])
        for number, steps in enumerate(STAGES[stage_key].get("waves", [])):
            for step in steps:
                if "weekly" not in step or not self.needed(deal, step):
                    continue
                made = self.store.tasks_after(deal["id"], stage_key, number, since)
                made = [s for s in made if s.get("id") in chains[step["id"]]]
                busy = any(not t[3] and t[1] == stage_key and t[2].get("id") in chains[step["id"]] for t in specs)
                # Первую задачу ставит волна; здесь только повтор после ответа (или когда перенесли срок).
                answered = any(s["_done"] for s in made) or wave > number
                if not busy and answered:
                    self.create_tasks(deal, STAGES[stage_key], number, [step])

    def close_unasked(self, deal: dict, task_id: str, stage_key: str) -> None:
        task = self.crm.get("tasks", task_id) or {}
        label = STAGES[stage_key]["label"]
        if task.get("id"):
            body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
            self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {
                "markdown": body + f"\n\n**Закрыта ботом:** сделка уже на этапе «{label}»."}})
        self.store.drop(task_id)

    def drop_stale(self, deal: dict, stage_key: str) -> None:
        """Сделку перевели в CRM вручную через этапы: блокирующие задачи прежних этапов уже ничего не держат.

        Бот сам переводит этап только когда блокирующих задач нет, поэтому открытая блокирующая задача
        другого этапа — хвост ручного перевода. Закрываем её с пометкой, цепочку не продолжаем.
        """
        rows = self.store.db.execute(
            "select id, stage, role, card, spec from task where deal_id=? and done=0 and blocking=1 and stage<>?",
            (deal["id"], stage_key)).fetchall()
        label = STAGES[stage_key]["label"]
        order = [s["key"] for s in PROCESS["stages"]]
        for task_id, stage, role, card, spec in rows:
            step = json.loads(spec or "{}")
            if ((step.get("truck") or step.get("early")) and stage in order and stage_key in order
                    and order.index(stage) > order.index(stage_key)):
                continue  # фура ушла вперёд, а сделка ждёт вторую фуру
            task = self.crm.get("tasks", task_id) or {}
            if task.get("id"):
                body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
                self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {
                    "markdown": body + f"\n\n**Закрыта ботом:** сделку перевели на этап «{label}»."}})
            self.store.drop(task_id)
            was = STAGES.get(stage, {}).get("label", stage)
            self.store.log(deal["id"], "info",
                           f"Закрыта задача {PROCESS['roles'][role]['person']}, карточка {card} · «{was}»: сделка уже на этапе «{label}»")
            log.info("deal %s: dropped stale task %s (%s)", deal.get("name"), task_id, stage)

    def repair_continuations(self, deal: dict) -> None:
        """Retry missing handoffs, including parallel chains from an earlier stage."""
        rows = self.store.db.execute(
            "select rowid, stage, wave, spec, done from task where deal_id=? order by rowid", (deal["id"],)
        ).fetchall()
        recorded = [(seq, step_key(json.loads(spec or "{}"))) for seq, _, _, spec, _ in rows]
        for seq, stage, wave, spec, done in rows:
            if done != 1 or stage not in STAGES:
                continue
            step = json.loads(spec or "{}")
            for child in self.following(step):
                screen = step_key(child)
                if screen[0] and self.needed(deal, child) and not any(n > seq and key == screen for n, key in recorded):
                    self.create_tasks(deal, STAGES[stage], wave, [child])
                    recorded.append((seq + 0.5, screen))

    def heal(self, deal: dict, stage_key: str, wave: int) -> None:
        """Волна открыта, а задач нет: создание упало (Twenty или сеть не ответили). Досоздаём недостающие.

        Без этого сделка стоит навсегда: мост уже записал этап и волну, а закрывать нечего.
        Пока в волне есть открытая блокирующая задача, ничего не трогаем (флаг мог поменяться позже — это не сбой).
        """
        waves = STAGES[stage_key].get("waves", [])
        if wave >= len(waves):
            self.try_advance(deal, stage_key)  # этап пройден, а перевод в CRM не прошёл — повторяем (без next ничего не делает)
            return
        if self.store.wave_open_blocking(deal["id"], stage_key, wave):
            return
        # Цепочка оборвалась: задача закрыта, а следующая за ней не создалась.
        made = self.store.tasks_after(deal["id"], stage_key, wave, self.store.stage_since(deal["id"]))
        ids = {step_key(s) for s in made}
        for s in made:
            nxt = next(iter(self.following(s, spawn=False)), None) if s["_done"] else None
            if nxt and step_key(nxt) not in ids and not self.trucks.has(deal["id"], nxt.get("id"), nxt.get("truck")):
                log.warning("deal %s: chain %s broke after %s, creating %s", deal.get("name"), stage_key, s.get("id"), nxt.get("id"))
                self.create_tasks(deal, STAGES[stage_key], wave, [nxt])
                return
        # Сверяем по роли и карточке, а не по тексту шага: текст в stages.yaml могли поправить после создания.
        have = [(r, c) for r, c in self.store.wave_roles(deal["id"], stage_key, wave, self.store.stage_since(deal["id"]))]
        missing = []
        lanes = bool(self.trucks.of_deal(deal["id"]))
        for s in waves[wave]:
            if not self.needed(deal, s):
                continue
            if lanes and self.trucks.is_lane(s):
                missing += self.trucks.expand(deal, [s])  # по задаче на каждую фуру, которой ещё нет
                continue
            if not self.trucks.expand(deal, [s]):
                continue
            if (s["role"], s["card"]) in have:
                have.remove((s["role"], s["card"]))
            else:
                missing.append(s)
        if missing:
            log.warning("deal %s: wave %s/%s without tasks, creating %d", deal.get("name"), stage_key, wave, len(missing))
            self.create_tasks(deal, STAGES[stage_key], wave, missing)
        else:
            self.open_wave(deal, stage_key, wave + 1)  # задачи волны закрыты, а следующая не открылась

    def on_task_done(self, task_id: str) -> None:
        siblings = self.trucks.siblings(task_id)
        row = self.store.mark_done(task_id)
        if not row:
            return
        truck = (step_of(self.store.task_row(task_id)) or {}).get("truck")
        self._task_done(task_id, row)
        for twin in siblings:  # шаг фуры: у остальных её заказов он тоже сделан
            self.close_twin(twin, "Шаг фуры сделан в общей карточке.")
            if twin_row := self.store.mark_done(twin):
                self._task_done(twin, twin_row)
        if truck:
            self.trucks.advance(truck)

    def close_twin(self, task_id: str, why: str) -> None:
        task = self.crm.get("tasks", task_id) or {}
        if task.get("id") and task.get("status") != "DONE":
            body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
            self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {"markdown": f"{body}\n\n**Фура:** {why}"}})

    @staticmethod
    def following(step: dict, spawn: bool = True) -> list[dict]:
        """Следующие задачи цепочки. Номер фуры переходит по цепочке вместе с задачей."""
        nxt = chain_next(step)
        more = ([nxt] if nxt else []) + (spawned(step) if spawn else [])
        if step.get("truck"):
            more = [{**s, "truck": step["truck"]} for s in more]
        return more

    def _task_done(self, task_id: str, row: tuple) -> None:
        deal_id, stage_key, wave = row
        role, card = self.store.db.execute("select role, card from task where id=?", (task_id,)).fetchone()
        person = PROCESS["roles"][role]["person"]
        if getattr(self,'accounts',None) and (assignee:=self.accounts.assignment(task_id)):
            person=assignee['name']+' ('+assignee['login']+')'
        stage_label = STAGES.get(stage_key, {}).get("label", stage_key)
        self.store.log(deal_id, "done", f"{person} подтвердил(а) задачу, карточка {card} · «{stage_label}»")
        known_stage, current_wave, _ = self.store.deal(deal_id)
        # Цепочка и вилка задач: продолжаются и после смены этапа (дорожка монтажа идёт параллельно),
        # но не у отменённой или отложенной сделки.
        step = step_of(self.store.task_row(task_id)) or {}
        more = self.following(step)
        if more and known_stage in STAGES and not STAGES[known_stage].get("service") and stage_key in STAGES:
            deal = self.crm.get("opportunities", deal_id)
            more = [s for s in more if self.needed(deal, s)]
            self.create_tasks(deal, STAGES[stage_key], wave, more)
        if known_stage != stage_key or current_wave != wave:
            if known_stage in STAGES:
                # A parallel task may release a gate (SNT or original invoices) right now.
                self.on_deal(self.crm.get("opportunities", deal_id))
            return  # закрыли неблокирующую задачу прошлого этапа
        if any(s.get("blocking", True) for s in more):
            return
        if self.store.wave_open_blocking(deal_id, stage_key, wave) == 0:
            deal = self.crm.get("opportunities", deal_id)
            if deal:
                self.on_deal(deal)

    # --- поля бота в CRM ----------------------------------------------------
    def crm_fields(self, deal_id: str, deal: dict | None = None) -> dict | None:
        """«Сейчас на ком», «Дальше», «Статус процесса» по состоянию процесса (без LLM)."""
        stage_key, wave, held = self.store.deal(deal_id)
        if stage_key not in STAGES:
            return None
        stage = STAGES[stage_key]
        rows = self.store.db.execute(
            "select id, deal_id, stage, wave, role, card, blocking, spec, due from task"
            " where deal_id=? and stage=? and wave=? and blocking=1 and done=0",
            (deal_id, stage_key, wave),
        ).fetchall()
        now = datetime.now(timezone.utc)
        late = any(due and datetime.fromisoformat(due.replace("Z", "+00:00")) < now for *_, due in rows)

        from core_context import task_person
        def who(row: tuple) -> str:
            # Задача, которая откроется только к дате (available_field), у человека ещё не видна:
            # в CRM пишем дату, а не «сейчас на нём».
            step = step_of(row[:8]) or {}
            later = None if deal is None or self.available(step, deal) else self.available_on(step, deal)
            text = f"{task_person(self, row[0], row[4])} ({row[5]})"
            return f"{text} с {later.strftime('%d.%m')}" if later else text

        people = " · ".join(who(r) for r in rows)
        # Все задачи этапа ещё по расписанию (заявка на логистику — за 7 дней до готовности): сейчас никто
        # ничего не должен. Пишем «Ждём до …», а не «на Юлии» — иначе кажется, что у Юли задача висит.
        if rows and deal is not None and not any(self.available(step_of(r[:8]) or {}, deal) for r in rows):
            first = min(self.available_on(step_of(r[:8]) or {}, deal) for r in rows)
            names = " · ".join(f"{task_person(self, r[0], r[4])} ({r[5]})" for r in rows)
            people = f"Ждём до {first.strftime('%d.%m')}: дальше {names}"
        if stage_key == "OPLACHENO":
            return {"nowOn": "Всё сделано", "nextStep": "", "processStatus": "Оплачено"}
        if stage.get("service"):
            return {"nowOn": "", "nextStep": "", "processStatus": stage["label"]}
        waiting = ""
        if not people and deal is not None and (day := self.leave_date(deal, stage_key)) \
                and day > datetime.now(BUSINESS_TZ).date():
            waiting = f"Ждём до {day.strftime('%d.%m')}: завод делает двери"
        if held:
            now_on = f"Стоит: {held}"
        else:
            now_on = people or waiting or "Бот переводит дальше"
        nxt = [f"{PROCESS['roles'][s['role']]['person']} ({s['card']})"
               for w in stage.get("waves", [])[wave + 1:] for s in w if s.get("blocking", True)]
        nxt_stage = STAGES[stage["next"]]["label"] if stage.get("next") else ""
        next_step = " → ".join(nxt + ([f"этап «{nxt_stage}»"] if nxt_stage else []))
        status = "Стоит" if held else "Просрочено" if late else "По плану"
        return {"nowOn": now_on, "nextStep": next_step, "processStatus": status}

    # --- process -------------------------------------------------------------
    def open_wave(self, deal: dict, stage_key: str, wave: int) -> None:
        stage = STAGES[stage_key]
        waves = stage.get("waves", [])
        while wave < len(waves):
            steps = self.trucks.expand(deal, [s for s in waves[wave] if self.needed(deal, s)])
            if steps:
                self.store.set_deal(deal["id"], stage_key, wave)
                self.create_tasks(deal, stage, wave, steps)
            if self.store.wave_open_blocking(deal["id"], stage_key, wave):  # в том числе задачи фуры, открытые раньше
                self.store.set_deal(deal["id"], stage_key, wave)
                return
            wave += 1
        self.store.set_deal(deal["id"], stage_key, wave)
        self.try_advance(deal, stage_key)

    def try_advance(self, deal: dict, stage_key: str) -> None:
        stage = STAGES[stage_key]
        nxt = stage.get("next")
        if not nxt:
            return
        _, cur_wave, _ = self.store.deal(deal["id"])
        if self.store.wave_open_blocking(deal["id"], stage_key, cur_wave):
            return  # открыта задача проблемной ветки: переход держит она
        required = set(stage.get('require_before_departure',[]))
        pending = [json.loads(spec or '{}').get('id') for (spec,) in self.store.db.execute(
            'SELECT spec FROM task WHERE deal_id=? AND done=0',(deal['id'],))]
        if required.intersection(pending):
            message='До выезда завершите проверки документов: '+', '.join(sorted(required.intersection(pending)))
            if self.store.deal(deal['id'])[2] != message:
                self.store.set_deal(deal['id'],stage_key,cur_wave,held=message)
                self.store.log(deal['id'],'held','Стоит: '+message)
            return
        gate = stage.get("gate")
        if gate and self.flag(deal, gate.get("when")) and not self.flag(deal, gate["flag"]):
            _, wave, held = self.store.deal(deal["id"])
            if held != gate['message']:
                log.info("deal %s held at %s: %s", deal.get("name"), stage_key, gate["message"])
                self.store.set_deal(deal["id"], stage_key, wave, held=gate["message"])
                self.store.log(deal["id"], "held", f"Стоит: {gate['message']}")
            return
        if stage_key == DEPARTURE_STAGE and (message := self.trucks.departure_wait(deal["id"])):
            _, wave, held = self.store.deal(deal["id"])
            if held != message:
                self.store.set_deal(deal["id"], stage_key, wave, held=message)
                self.store.log(deal["id"], "held", f"Стоит: {message}")
            return
        if self.waits(deal, stage_key):
            return  # ждём даты (`leave_on`): следующий опрос повторит попытку
        while nxt and not self.needed(deal, STAGES[nxt]):
            nxt = STAGES[nxt].get("next")
        log.info("deal %s: advance %s -> %s", deal.get("name"), stage_key, nxt)
        self.crm.update("opportunities", deal["id"], {"stage": nxt})
        self.store.log(deal["id"], "stage", f"Бот перевёл сделку: «{stage['label']}» → «{STAGES[nxt]['label']}»")
        if text := STAGES[nxt].get('group_on_enter'):
            self.store.log(deal['id'],'group','В группу: '+fill(text,deal))
        deal = {**deal, "stage": nxt}
        self.open_wave(deal, nxt, 0)
        self.repeat_weekly(deal)

    def fill_from_docs(self) -> int:
        """Сделки в работе: завод и количество дверей из прочитанных раньше документов — только в пустые поля."""
        if not self.doc_text:
            return 0
        filled = 0
        for (deal_id,) in self.store.db.execute("select distinct deal_id from task where done=0").fetchall():
            deal = self.crm.get("opportunities", deal_id)
            if not deal or not deal.get("id"):
                continue
            facts = logistics.doc_facts(lambda kind: self.doc_text(deal_id, kind))
            if not deal.get('customerCompany'):
                from doc_check import contract_facts
                facts.update({k:v for k,v in contract_facts(self.doc_text(deal_id,'contract') or '',None).get('prefill',{}).items() if k=='customerCompany'})
            if update := {k: v for k, v in facts.items() if not deal.get(k)}:
                self.crm.update("opportunities", deal_id, update)
                self.store.log(deal_id, "info", "Из документов сделки записано: " + ", ".join(
                    f"{PROCESS['fields'][k]} — {v}" for k, v in update.items()))
                filled += 1
        return filled

    def upgrade(self) -> int:
        """Сделки, начатые до переноса шагов на новые карточки, — на новый флоу.

        Задача помнит свой шаг с момента создания, поэтому старая сделка шла по старым карточкам, пока их не закроют.
        Открытая задача старого вида, у которой в процессе на том же этапе, волне и карточке теперь шаг нового вида,
        закрывается с пометкой, а вместо неё ставится карточка нового вида (с начала её цепочки). Ветки не трогаем.
        """
        rows = self.store.db.execute(
            "select id, deal_id, stage, wave, role, card, blocking, spec from task where done=0").fetchall()
        groups: dict[tuple, list[str]] = {}
        refreshed = 0
        weekly = {i for ids in self.weekly_chains().values() for i in ids}
        for task_id, deal_id, stage_key, wave, role, card, blocking, spec in rows:
            step = json.loads(spec) if spec else {}
            if blocking and step.get("id") in weekly and not step.get("branch"):
                # Запрос статуса раньше держал этап сам; теперь этап держит дата (`leave_on`).
                self.store.db.execute("update task set blocking=0 where id=?", (task_id,))
                refreshed += 1
            if role == "manager" and card == "1б" and stage_key in ("DOGOVOR", "SALES_SIGN") and not step.get("branch") and step.get("blocking", True):
                # Счёт на аванс раньше держал договор, и «Сверка» ждала его: открытые задачи делаем параллельными.
                step = {**step, "blocking": False}
                self.store.db.execute("update task set blocking=0, spec=? where id=?",
                                      (json.dumps(step, ensure_ascii=False), task_id))
                refreshed += 1
            if role == "manager" and card == "1б" and stage_key in ("DOGOVOR", "SALES_SIGN") and not step.get("branch") and not step.get("id"):
                # Счёт на аванс заказчику был карточкой без файла: открытые задачи — на новую, с обязательным счётом.
                step = {**STEP_CATALOG["П7/аванс" if stage_key == "SALES_SIGN" else "1/1б"], "blocking": False}
                self.store.db.execute("update task set spec=? where id=?", (json.dumps(step, ensure_ascii=False), task_id))
                refreshed += 1
            merged = {"7/4": ("7/3", "Ввод номера СНТ перенесён в открытую карточку подписи СНТ"),
                      "11/8": ("11/2", "Инструктаж грузчикам перенесён в карточку подсчёта фурнитуры"),
                      "11/3": ("11/9", "Раскладка дверей перенесена в карточку сверки с накладной"),
                      "9/3": ("9/2", "Загрузка накладных перенесена в открытую карточку реализации")}
            if step.get("id") in merged and not step.get("branch"):
                # Две карточки объединены в одну. При двух открытых оставляем одну.
                target, note = merged[step["id"]]
                sibling = any(other[1] == deal_id and other[0] != task_id and
                              json.loads(other[7] or "{}").get("id") == target for other in rows)
                if sibling:
                    self.crm.update("tasks", task_id, {"status": "DONE"})
                    self.store.mark_done(task_id)
                    self.store.log(deal_id, "info", note)
                    refreshed += 1
                    continue
            alias = {"5/3": "5/2", "7/4": "7/3", "9/3": "9/2", "11/8": "11/2", "11/3": "11/9"}
            current = STEP_CATALOG.get(alias.get(step.get("id"), step.get("id")))
            if current:  # даты самой задачи — не часть процесса, при обновлении карточки сохраняются
                current = {**current,
                           **{k: step[k] for k in ('_test_opened_on', '_on', '_due', '_remind', 'truck', 'early') if step.get(k)}}
            if current and current != step and not step.get("branch"):
                # Refresh open cards in place, including their remaining chains. Completed history stays intact.
                self.store.db.execute("update task set spec=? where id=?", (json.dumps(current, ensure_ascii=False), task_id))
                refreshed += 1
            if step.get("title") or step.get("branch") or stage_key not in STAGES:
                continue
            waves = STAGES[stage_key].get("waves") or []
            if wave < len(waves) and any(s.get("title") and s["card"] == card and s["role"] == role for s in waves[wave]):
                groups.setdefault((deal_id, stage_key, wave, role, card), []).append(task_id)
            else:
                legacy = {("POGRUZKA", "anara"): "5/19", ("V_PUTI", "anara"): "7/1",
                          ("PODGOTOVKA", "yulia"): "4/7", ("GRANICA", "buh"): "9/2",
                          ("NAKLADNYE", "buh"): "12/4", ("OZHIDAET_OPLATU", "buh"): "13/7"}
                screen = legacy.get((stage_key, role))
                if screen:
                    groups.setdefault((deal_id, stage_key, wave, role, card, screen), []).append(task_id)
        self.store.db.commit()
        upgraded = 0
        for group, ids in groups.items():
            deal_id, stage_key, wave, role, card, *screen = group
            deal = self.crm.get("opportunities", deal_id)
            if not deal or not deal.get("id"):
                continue  # Deleted deals must not close old tasks or create orphan replacements.
            known, _, _ = self.store.deal(deal_id)
            if known not in STAGES or STAGES[known].get("service"):
                continue  # отложенную или отменённую сделку не будим
            for task_id in ids:
                task = self.crm.get("tasks", task_id) or {}
                body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
                self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {
                    "markdown": body + "\n\n**Заменена карточкой нового вида** — ответ в приложении Entryx."}})
                self.store.mark_done(task_id)  # без on_task_done: это не ответ человека, процесс не двигаем
            steps = [STEP_CATALOG[screen[0]]] if screen else [s for s in STAGES[stage_key]["waves"][wave] if s.get("title") and s["card"] == card and s["role"] == role
                     and self.needed(deal, s)]
            self.create_tasks(deal, STAGES[stage_key], wave, steps)
            self.store.log(deal_id, "info", f"Карточка {card} переведена на новый вид")
            log.info("deal %s: upgraded %d old tasks at %s/%s card %s", deal_id, len(ids), stage_key, wave, card)
            upgraded += 1
        return upgraded + refreshed + self.fill_from_docs()

    def create_tasks(self, deal: dict, stage: dict, wave: int, steps: list[dict]) -> None:
        by_role: dict[str, list[dict]] = {}
        for step in steps:
            by_role.setdefault(step["role"], []).append(step)
        if not AGENT_DRAFTS:  # режим без ИИ: готовые тексты процесса, карточка сразу
            for step in steps:
                self._create_task(deal, stage, wave, step, Agents._template(step, deal))
            return
        # Один срок для всей волны. Карточки запаздывающих агентов создаются по шаблону процесса.
        futures = {
            role: self.draft_pool.submit(self.agents.draft, PROCESS["roles"][role]["agent"], role, stage, deal, role_steps)
            for role, role_steps in by_role.items()
        }
        ready, pending = wait(futures.values(), timeout=DRAFT_WAIT_SECONDS)
        if pending:
            log.info("deal %s: using task templates for %d slow agents at %s/%s",
                     deal["id"], len(pending), stage["key"], wave)
        for future in pending:
            future.cancel()
        for role, role_steps in by_role.items():
            future = futures[role]
            drafts = future.result() if future in ready else [Agents._template(step) for step in role_steps]
            for step, draft in zip(role_steps, drafts):
                self._create_task(deal, stage, wave, step, draft)

    def _create_task(self, deal: dict, stage: dict, wave: int, step: dict, draft: dict,
                     extra: str = "") -> str | None:
        if not deal or not deal.get("id"):
            raise TaskUnavailableError("Связанная сделка удалена или больше не доступна в CRM.")
        if "weekly" in step and "_on" not in step:
            step = self.schedule_weekly(step, {**deal, "stage": stage["key"]})
            if not step:
                return None
            if not deal.get("orderNumber") and (number := self.found(deal).get("orderNumber")):
                self.crm.update("opportunities", deal["id"], {"orderNumber": number})
                deal = {**deal, "orderNumber": number}
                draft = Agents._template(step, deal)
        role = PROCESS["roles"][step["role"]]
        person = self.accounts.resolve(step['role'],deal) if getattr(self,'accounts',None) else None
        person_name = (person or {}).get('name') or ('Не назначен' if getattr(self, 'accounts', None) else role['person'])
        # Задача фуры: текст про её груз и машину. Копии у остальных заказов фуры людям не показываются.
        by_name = "{managerName" in (step.get("ask") or "")
        truck = self.trucks.get(step.get("truck"))
        if step.get("title") and not draft["by_agent"] and (truck or by_name):
            draft = Agents._template(step, {**self.trucks.view(deal, step), **({"managerName": person_name} if by_name else {})})
        hidden = bool(truck) and self.trucks.shared(step) and self.trucks.holders(truck["id"])[:1] != [deal["id"]]
        if truck:
            extra += f"**{self.trucks.label(truck)}:** {self.trucks.title(truck['id'])}.\n\n"
        opts = options_of(step)
        if len(opts) > 1:
            extra += "**Варианты ответа:** " + " / ".join(o["label"] for o in opts) + "\n\n"
        if step.get("title"):  # карточка нового вида: в CRM тот же короткий текст, что в приложении
            body = (f"{step.get('head', '')} · {stage['label']}\n\n{draft['body']}\n\n---\n{extra}"
                    "Ответ — в карточке задачи в приложении Entryx: там загрузка файлов, поля и отметки.")
        else:
            source = "агент Dify" if draft["by_agent"] else "шаблон процесса"
            body = (
                f"**{BOT_MARK}** ({source})\n\n"
                f"Роль: {person_name} · {role['name']}  \nЭтап: {stage['label']} · карточка {step['card']}\n\n"
                f"{draft['body']}\n\n---\n"
                f"{extra}Ответ — кнопкой варианта в чате агента («Что на мне сегодня») или отметкой задачи выполненной. "
                f"{'Когда закрыты все задачи этапа, сделка перейдёт дальше.' if step.get('blocking', True) else 'Задача не держит переход этапа.'}"
            )
        payload: dict = {
            "title": f"[{person_name}] {step['card']} · {draft['title']}"[:200],
            "bodyV2": {"markdown": body},
            "status": "TODO",
        }
        member = (person or {}).get('twenty_member_id')
        if not member and not (getattr(self, 'accounts', None) and step['role'] == 'manager' and stage['key'].startswith('SALES_')):
            member = os.getenv(f"TWENTY_MEMBER_{step['role'].upper()}") or self.default_member
        if member:
            payload["assigneeId"] = member
        if step.get("due_days"):
            payload["dueAt"] = (datetime.now(timezone.utc) + timedelta(days=step["due_days"])).isoformat()
        if step.get('due_bank_days'):
            now = datetime.now(BUSINESS_TZ)
            day = add_bank_days(now.date(), int(step['due_bank_days']))
            payload['dueAt'] = datetime.combine(day, now.time(), tzinfo=BUSINESS_TZ).isoformat()
        if step.get("due_today"):  # дело дня погрузки: срок — сегодня до 18:00 по Астане
            payload["dueAt"] = datetime.now(BUSINESS_TZ).replace(hour=18, minute=0, second=0, microsecond=0).isoformat()
        if limit := self.stage_limit(stage, step, deal):
            if payload.get("dueAt") and datetime.fromisoformat(payload["dueAt"]) < datetime.fromisoformat(limit):
                limit = payload["dueAt"]
            step = {**step, "_stage_limit": limit}
        if due := self.due_from_field(step, deal):
            payload["dueAt"] = due
        if payload.get("dueAt") and (limit := self.due_limit(step, deal)) and limit < payload["dueAt"][:10]:
            payload["dueAt"] = datetime.fromisoformat(limit).replace(hour=18, tzinfo=BUSINESS_TZ).isoformat()
        task = self.crm.create("tasks", payload)
        self.crm.create("taskTargets", {"taskId": task["id"], "targetOpportunityId": deal["id"]})
        self.store.add_task(task["id"], deal["id"], stage["key"], wave, step, payload.get("dueAt"))
        metrics.record(self.store, deal["id"], "assigned", task["id"], hidden=hidden,
                       login=(person or {}).get("login"), title=draft["title"], due=payload.get("dueAt"))
        if person:
            self.accounts.assign(task['id'],deal['id'],step['role'],person['login'],'system')
        self.store.log(deal["id"], "info" if hidden else "task", f"Задача для {person_name}: {draft['title']}")
        log.info("task for %s: %s", role["person"], payload["title"])
        return task["id"]

    def sales_mix(self, deal_id: str) -> dict:
        from sales_book import book_of
        saved = book_of(self).latest(deal_id, "door_mix") or {}
        return {k: saved[k] for k in DOOR_MIX if saved.get(k)}

    def suggested(self, step: dict, deal: dict) -> dict:
        """Чем заполнить пустые поля карточки из сделки и её документов."""
        if step.get("id") == "П5/1":
            return {"salesOfferDate": datetime.now(BUSINESS_TZ).date().isoformat(),
                    "salesOfferCompany": deal.get("ourCompany") or ""}
        if step.get("id") in ("П1/1", "П2/1"):
            out = {}
            if not deal.get("salesDoorType"):
                if deal.get("techDoors"):
                    out["salesDoorType"] = "Технические"
                elif re.search(r"Тип дверей\s*[—–:-]\s*(Входные|Квартирные)", deal.get("salesRequirements") or ""):
                    out["salesDoorType"] = "Квартирные"  # старые сделки: тип записан только в комментарии
            if step.get("id") == "П2/1" and deal.get("id"):
                out.update(self.sales_mix(deal["id"]))
                days = str(deal.get("salesRequestedProductionDays") or "")
                if not deal.get("salesRequestedProductionDate") and days.isdecimal() and 0 < int(days) <= 3650:
                    anchor = self.store.stage_since(deal["id"])
                    start = datetime.fromisoformat(anchor).astimezone(BUSINESS_TZ).date() if anchor else datetime.now(BUSINESS_TZ).date()
                    out["salesRequestedProductionDate"] = (start + timedelta(days=int(days))).isoformat()
            return out
        if step.get('autofill') == 'sales_customer_contract':
            return {k: deal[k] for k in ('customerAdvanceDue', 'paymentDays', 'ourCompany') if deal.get(k)}
        if step.get("autofill") == "carrier":
            facts = self.carrier_facts(deal.get("id"))
            if warning := carrier.name_conflict(facts.get("carrierFileName"), deal.get("carrierName")):
                facts["carrierMismatch"] = warning
            return facts
        if step.get("autofill") == "factory_advance":
            return {k: v for k, v in self.advance_facts(deal.get("id")).items() if not deal.get(k)}
        if step.get("autofill") == "factory_ready":
            ready = deal.get("factoryReadyDate")
            return {"productionDue": ready} if ready and not deal.get("productionDue") else {}
        if step.get("autofill") == "mont_summary":
            return doc_check.contract_summary(self.doc_text(deal.get("id"), "mont_contract") if self.doc_text else "")
        if step.get("autofill") in ("customer_contract", "shipment_facts"):
            import delivery_docs
            text = self.doc_text(deal.get("id"), "contract") if self.doc_text else ""
            out = delivery_docs.contract_values(text)
            loaded = self.doc_text(deal.get("id"), "factory_scans") if self.doc_text else ""
            bill = delivery_docs.Reviewer.waybill({"text": loaded})
            if bill:
                if bill.get("number"):
                    out["waybillNumber"] = bill["number"]
                value = delivery_docs.total("", bill)
                if value is not None:
                    out["waybillSum"] = str(value)
            return {k: v for k, v in out.items() if v and not deal.get(k)}
        if step.get("autofill") == "doors":
            doors = deal.get("doorsCount") or self.found(deal).get("doorsCount")
            return {k: str(doors) for k in ("brigadeVolume", "doorsCount") if doors and not deal.get(k)}
        if step.get("autofill") != "logistics":
            return {}
        return {k: v for k, v in self.found(deal).items() if not deal.get(k)}

    def advance_facts(self, deal_id: str) -> dict:
        """Сумма и срок аванса заводу из счёта на аванс, а если его нет — из счёта завода."""
        out: dict = {}
        for kind in ("factory_invoice", "factory_bill"):
            text = self.doc_text(deal_id, kind) if self.doc_text else ""
            if text:
                prefill = doc_check.invoice_facts(text, {}, kind)["prefill"]
                for key in ("factoryAdvanceSum", "factoryAdvanceDue"):
                    if prefill.get(key):
                        out.setdefault(key, prefill[key])
        return out

    def field_choices(self, f: dict) -> list[str]:
        """Варианты поля: из карточки процесса или (choices_from: carriers) из списка заведённых перевозчиков."""
        if f.get("choices_from") == "carriers":
            return [*self.store.carriers(), ADD_CARRIER]
        return f.get("choices") or []

    def carrier_facts(self, deal_id: str) -> dict:
        """Реквизиты перевозчика и данные из документов машины и водителя (текст файлов и то, что прочитано с фото)."""
        models = {kind: res for kind in carrier.MODEL_KEYS
                  if self.doc_model and (res := self.doc_model(deal_id, kind))}
        return carrier.facts(self.doc_text(deal_id, "carrier_requisites") if self.doc_text else "", models)

    def found(self, deal: dict) -> dict:
        out=logistics.defaults(deal, lambda kind: self.doc_text(deal.get("id"), kind) if self.doc_text else "")
        contact=self.store.factory_contact(deal.get('factory') or out.get('factory'))
        out.update({k:v for k,v in contact.items() if not deal.get(k)})
        return out

    # --- ответы на задачу: варианты, проблемные ветки -------------------------
    def answer(self, task_id: str, idx: int, checks: list[str] | None = None, fields: dict | None = None,
               files: list[tuple[str, bytes]] | None = None, reason: str | None = None,
               files_dir: Path | None = None, public_url: str = "") -> dict:
        """Ответ из карточки приложения: файлы, поля, отметки чек-листа, подпись, кнопка.

        Проверяет, что сделано всё, чего требует кнопка, иначе ValueError с текстом для человека.
        Переход дальше (следующая задача цепочки, волна, этап) вызывающий делает сразу: engine.on_task_done.
        """
        row = self.store.task_row(task_id)
        if not row or self.store.db.execute("select done from task where id=?", (task_id,)).fetchone()[0]:
            raise ValueError("На эту задачу уже ответили.")
        from core_context import can_see_task
        if not can_see_task(self,task_id):
            raise ValueError('Эта задача назначена другому сотруднику.')
        _, deal_id, stage_key, wave, role, card, _, _ = row
        step = step_of(row) or {}
        opts = options_of(step)
        if not 0 <= idx < len(opts):
            raise ValueError("Нет такой кнопки.")
        opt = opts[idx]
        if not opt.get("reason"):  # текст причины от другой кнопки к этому ответу не относится
            reason = None
        deal = self.trucks.view(self.crm.get("opportunities", deal_id) or {}, step)
        if self.pending_before(step,deal):
            raise ValueError('Сначала подтвердите готовность участка и договорённость с грузчиками: '+', '.join(self.pending_before(step,deal)))
        if not self.available(step, deal):
            raise ValueError(f"Эта задача запланирована на {self.available_on(step, deal).strftime('%d.%m.%Y')}.")
        if step.get("id") == COMPOSE_STEP and not opt.get("keep"):
            self.trucks.check_composition(step.get("truck"))
        problem = not opt.get("normal_action") and bool(opt.get("then") or opt.get("reason") or opt.get("stage"))
        files, checks = files or [], checks or []
        # Что человек написал текстом в чате — под полями формы: форма уже показывала эти значения.
        draft = {k: v for k, v in self.store.draft(task_id).items() if not k.startswith('__')}
        fields = {**draft, **{k: v for k, v in (fields or {}).items() if str(v).strip() or k not in draft}}
        if step.get("id") == "П2/1" and not fields.get("salesRequestedProductionDate"):
            days = str(fields.get("salesRequestedProductionDays") or "")
            if days.isdecimal() and 0 < int(days) <= 3650:
                fields["salesRequestedProductionDate"] = (datetime.now(BUSINESS_TZ).date() + timedelta(days=int(days))).isoformat()
        discount = None
        if opt.get("then") == "sales_discount":
            from sales_book import book_of
            discount = book_of(self).discount_request(deal_id, fields.get("discountBudget"), fields.get("discountPercent"))
            reason = discount["summary"] + (f" Комментарий: {reason.strip()}" if reason and reason.strip() else "")
        closure = metrics.outcome(self, stage_key, opt.get("stage"), reason, fields)
        additional = report_inputs.clean(step, opt, fields)
        if additional.get("review") and not any(
                r["login"] == additional["review"] for r in report_inputs.reviews(self.store, deal_id)):
            raise ValueError("Выберите завершённую сверку СмартПТО этой сделки.")
        if opt.get("reason") and not (reason or "").strip():
            raise ValueError(f"{opt.get('reason_label') or 'Напишите, что случилось'}: это уйдёт в задачу следующему.")
        # Пункты проверки — подсказка, а не замок (замечание босса): отмеченные записываем в ответ, пустые не мешают.
        # Исключение — кнопка с `all_checks`: она объявляет группе, что всё проверено.
        if opt.get("all_checks") and (left := [c for c in checks_of(step, deal) if c not in checks]):
            raise ValueError("Отметьте все пункты: " + "; ".join(f"«{c}»" for c in left) + "."
                             + (" Если чего-то нет, нажмите другую кнопку и напишите причину."
                                if any(o.get("reason") for o in opts) else ""))
        if rule := opt.get("blocked_by"):  # соседний шаг сказал «нет» — объявлять готовность рано
            done, last = self.store.step_state(deal_id, rule["step"])
            if done is False and last == rule["answer"]:
                raise ValueError(rule["message"])
        if opt.get("once") and (open_one := self.open_branch(deal_id, opt["then"])):  # второе нажатие — не второе событие
            who = PROCESS["roles"][open_one["role"]]["person"]
            raise ValueError(f"Уже передано, повторять не нужно: задача по этой проблеме ещё открыта ({who}).")
        for name in opt.get("clear") or []:  # проблему сначала закрывает тот, кому она ушла
            if open_one := self.open_branch(deal_id, name):
                who = PROCESS["roles"][open_one["role"]]["person"]
                raise ValueError(f"Пока не принять: сначала задачу по этой проблеме должен решить {who}.")
        if allowed := opt.get("file_types"):
            if any(str(f[0]).rsplit(".", 1)[-1].lower() not in allowed for f in files):
                raise ValueError(opt.get("file_message") or "Такой файл здесь не подходит.")
        if opt.get("facts_match") or opt.get("facts_report"):
            source = "hardware" if str(step.get("positions")).startswith("hardware") else "waybill"
            differ, blank = self.counted(deal_id, fields, source)
            if opt.get("facts_match"):
                if blank:
                    raise ValueError("Впишите, сколько приехало по факту, в каждой строке.")
                if differ:
                    raise ValueError("Не сходится: " + "; ".join(differ) + ". Исправьте или нажмите «Расхождение».")
                if not self.document_positions(deal_id, source) and [c for c in checks_of(step, deal) if c not in checks]:
                    raise ValueError("Позиции из файла не распознаны: проверьте по нему и отметьте все пункты.")
            elif differ:
                reason = f"{(reason or '').strip()}. По строкам: {'; '.join(differ)}".lstrip(". ")
        if opt.get("no_open_problems"):
            mine = set(as_list(opt.get("close")))
            if left := [s for s in self.open_problems(deal_id) if s["branch"] not in mine]:
                names = "; ".join(f"{PROCESS['roles'][s['role']]['person']}: {s['task'].split('.')[0]}" for s in left)
                raise ValueError(f"Сделку не закрыть, открыты проблемы — {names}.")
        for kind in opt.get("requires") or []:  # без чужого документа объявлять нечего (раскладка для ГПР)
            if not self.store.docs(deal_id, kind):
                raise ValueError(f"Пока не принять: в сделке нет документа «{DOC_TYPES.get(kind, kind)}». "
                                 "Задача остаётся у вас, вернитесь к ней после загрузки.")
        # Файлы «по желанию» (СНТ, скрин очереди) не заменяют обязательные и не требуются.
        optional = step.get("optional_docs") or []
        extra = [f for f in files if len(f) > 2 and f[2] in optional]
        files = [f for f in files if not (len(f) > 2 and f[2] in optional)]
        kinds = upload_kinds(opt)
        sales_kind = {"П4/1": "sales_factory_spec", "П5/1": "sales_offer"}.get(step.get("id"))
        if sales_kind and opt.get("save"):
            # Ответ от старого интерфейса ещё может содержать документ из убранного слота.
            if any(len(f) > 2 and f[2] != sales_kind for f in files):
                raise ValueError("Этот тип файла не относится к действию.")
            if files:
                opt = {**opt, "upload": sales_kind}
                kinds = [sales_kind]
        if step.get("id") == "П2/1" and kinds == ["sales_tz"] and not files:
            from sales_intake import MAX_SOURCE, SOURCE_KIND
            if fields.get("salesTzSource", deal.get("salesTzSource")) == "От заказчика":
                sources = self.store.docs(deal_id, SOURCE_KIND)
                path = self.doc_path(deal_id, SOURCE_KIND, files_dir) if sources else None
                if path and not any(d["task_id"] == task_id for d in self.store.docs(deal_id, "sales_tz")):
                    if path.stat().st_size > MAX_SOURCE:
                        raise ValueError("ТЗ больше 25 МБ. Выберите файл меньшего размера.")
                    files = [(sources[-1]["name"], path.read_bytes(), "sales_tz")]
        had = self.store.docs(deal_id) if kinds else []
        if len(kinds) == 1 and not files and not any(d["task_id"] == task_id for d in had):
            raise ValueError("Загрузите файл: без него задачу не закрыть.")
        for kind in kinds if len(kinds) > 1 else []:  # несколько документов: каждый своей кнопкой в карточке
            if not any(len(f) > 2 and f[2] == kind for f in files) and not any(
                    d["task_id"] == task_id and d["kind"] == kind for d in had) and not self.store.contract_draft(deal_id, step.get("id"), kind):
                raise ValueError(f"Загрузите файл: «{DOC_TYPES.get(kind, kind)}».")
        field_defs = {f["key"]: f for f in step.get("fields") or []}
        suggested = self.suggested(step, deal)
        if "salesDoorType" in field_defs and not fields.get("salesDoorType") and fields.get("techDoors"):
            fields = {**fields, "salesDoorType": fields["techDoors"]}  # ответ старым полем «Тип дверей»
        if step.get("id") == "П7/6" and (fields.get("salesSignMethod") or deal.get("salesSignMethod")) == "Внешняя ЭДО":
            fields["salesOriginals"] = ""  # состояние бумажных оригиналов сюда не переносим
        values = {k: str(fields.get(k) if k in fields else field_value(f, deal.get(k)) or suggested.get(k) or "").strip()
                  for k, f in field_defs.items()}
        required_fields = [f for f in step.get('fields') or [] if f.get('required', True) or (
            f.get('required_when') and values.get(f['required_when']['key']) == f['required_when']['value'])]
        if step.get("id") == "1/6" and opt.get("save") and not values.get("factoryReadyDate"):
            raise ValueError("Укажите дату готовности по счёту завода.")
        if opt.get("save") and any(not values[f["key"]] for f in required_fields):
            missing = [('Требования заказчика' if f['key'] == 'salesRequirements' else f['label'])
                       for f in required_fields if not values[f['key']]]
            raise ValueError('Не заполнено: ' + ', '.join(missing) + '.' if step.get('sales_workspace') else 'Заполните все поля.')
        if step.get("id") == "П2/1" and opt.get("save") and values.get("salesDoorType") == "Разные":
            if not any(str(values.get(k) or "0") not in ("0", "") for k in DOOR_MIX):
                raise ValueError("Отметьте, какие типы дверей входят в сделку и сколько штук каждого.")
        if step.get("id") == "П2/1" and opt.get("save") and render_required(values):
            if not any(f[2] == "sales_render" for f in extra) and not any(
                    d["task_id"] == task_id for d in self.store.docs(deal_id, "sales_render")):
                raise ValueError("Для квартирных и межкомнатных дверей загрузите рендер.")
        for key in opt.get("need") or []:  # поле, обязательное только для этой кнопки («Нет» → через сколько дней)
            if key in field_defs and not values.get(key):
                raise ValueError(f"Заполните поле «{field_defs[key]['label']}».")
        if opt.get("mail") and not self.mailer:
            raise ValueError("Почта бота не подключена. Отправьте письмо сами и нажмите «Внести вручную».")
        if opt.get("registry") and not self.registry:
            manual = "Внесено вручную" if opt["registry"] == "smr" else "Уже в реестре"
            raise ValueError(f"Реестр не подключён. Внесите сами и нажмите «{manual}».")
        for f in step.get("fields") or []:
            value = values.get(f["key"])
            if not value or not opt.get("save"):
                continue
            if f.get("pattern") and not re.fullmatch(f["pattern"], value):
                raise ValueError(f"«{f['label']}»: {f.get('pattern_hint') or 'проверьте формат'}.")
            if f.get("format") == "phone":
                from sales import normalize_phone
                values[f["key"]] = normalize_phone(value)
            if f.get("type") == "date":
                values[f["key"]] = calendar_date(value)
                if f.get("not_past") and values[f["key"]] < datetime.now(BUSINESS_TZ).date().isoformat():
                    raise ValueError(f"«{f['label']}»: эта дата уже прошла.")
            if f.get("type") == "time":
                try:
                    datetime.strptime(value, "%H:%M")
                except ValueError as exc:
                    raise ValueError(f"«{f['label']}»: укажите время в формате ЧЧ:ММ.") from exc
            if f.get("type") == "number":
                try:
                    number = float(value.replace(" ", "").replace(",", "."))
                except ValueError:
                    number = float("nan")
                if not math.isfinite(number) or number < f.get("min", 0):
                    raise ValueError(f"«{f['label']}»: укажите число не меньше {f.get('min', 0)}.")
                values[f["key"]] = str(int(number)) if number.is_integer() else str(number)
            if f.get("type") in ("select", "bool") and value not in self.field_choices(f):
                raise ValueError(f"«{f['label']}»: выберите вариант из списка.")
        for f in step.get("fields") or []:  # перевозчик: из списка или новый (название и БИН), новый запоминаем
            if f.get("choices_from") == "carriers" and opt.get("save"):
                if values.get(f["key"]) == ADD_CARRIER:
                    name = (values.get("newCarrierName") or "").strip()
                    bin_ = re.sub(r"\D", "", values.get("newCarrierBin") or "")
                    if not name or len(bin_) != 12:
                        raise ValueError("Впишите название перевозчика и БИН (12 цифр) или приложите реквизиты.")
                    self.store.add_carrier(name, bin_)
                    values[f["key"]] = name
                for extra_key in ("newCarrierName", "newCarrierBin"):
                    values.pop(extra_key, None)
        # для ленты и задачи в CRM: «Технические», а не True; суммы — с разрядами
        shown = {k: money(v) if v and k in PROCESS.get("money_fields", []) else v for k, v in values.items()}
        stored = {k: (v == field_defs[k]["choices"][0]) if field_defs[k].get("type") == "bool" else v
                  for k, v in values.items()}

        mix = {k: stored.pop(k) for k in DOOR_MIX if k in stored}
        if "salesDoorType" in stored:
            kind = stored["salesDoorType"]
            if not kind or not opt.get("save"):
                stored.pop("salesDoorType")
            else:
                stored["techDoors"] = kind == "Технические" or (
                    kind == "Разные" and bool(mix.get("salesDoorsTechnical")) and not render_required(values))

        if stored.get("salesDoorType") == "Разные" and any(mix.values()):
            from sales_book import book_of
            book_of(self).add(deal_id, "door_mix", mix)
        sales_book = None
        if step.get('sales_workspace'):
            from sales_book import book_of
            sales_book = book_of(self)
            stored = sales_book.prepare(step, opt, deal, stored, files, task_id, checks, files_dir)
        if step.get("sales_rule"):
            from sales import sales_fields
            if not (sales_book and step.get('sales_rule') == 'economics'):
                stored = sales_fields(step, opt, deal, stored, datetime.now(BUSINESS_TZ).date())

        if opt.get("save"):
            validate_schedule(deal, stored, self.store.loaded_on(deal_id))
            if step.get("branch") == "factory_shift" and not str(fields.get("shiftReason") or "").strip():
                raise ValueError("Укажите причину переноса срока заводом.")

        try:
            review = self.document_reviewer.validate(step, opt, {**deal, **stored}, files, checks, task_id) if self.document_reviewer else {}
        except ValueError as exc:  # проверка документов рекомендательная: подтверждённый человеком ответ идёт дальше
            from core_context import Advisory, advisory_ok
            if not advisory_ok.get():
                raise Advisory(str(exc)) from exc
            self.store.log(deal_id, "doc_check_skipped", f"проверка не пройдена, менеджер продолжил сам. {exc}"[:900])
            review = {}
        extracted = {k: v for k, v in review.get("prefill", {}).items() if k in PROCESS["fields"] and k not in stored}
        # Повторная загрузка счёта обновляет его реквизиты; старый авансовый счёт остаётся отдельным видом.
        stored.update(extracted)
        shown.update(extracted)
        others: dict[str, dict] = {}  # что из ответа записать в остальные заказы фуры
        if self.trucks.shared(step) and opt.get("save"):
            others = self.trucks.record(deal_id, step, stored, fields)
            stored = others.pop(deal_id, stored)

        if sales_kind == "sales_offer" and opt.get("save") and sales_book:
            issued = datetime.fromisoformat(stored["salesOfferDate"]).date()
            files = [sales_book.offer_document({**deal, **stored}, sales_book.version(deal_id), issued)]
            kinds = [sales_kind]
        if len(kinds) > 1:
            saved = []
            for kind in kinds:
                saved += self.save_files(deal_id, task_id, kind, [f[:2] for f in files if len(f) > 2 and f[2] == kind],
                                         role, files_dir, public_url)
        else:
            saved = self.save_files(deal_id, task_id, kinds[0] if kinds else "other", [f[:2] for f in files],
                                    role, files_dir, public_url)
        if opt.get("save"):
            for kind in optional:
                saved += self.save_files(deal_id, task_id, kind, [f[:2] for f in extra if f[2] == kind],
                                         role, files_dir, public_url)
        if "truck_passport" in kinds:  # Светлане — всё прочитанное из документов одним текстовым файлом
            read = self.carrier_facts(deal_id)
            if any(k in carrier.LABELS for k in read):
                saved += self.save_files(deal_id, task_id, "truck_data",
                                         [("Данные из документов перевозчика.txt", carrier.data_file(read))],
                                         role, files_dir, public_url)
        if "siteChiefName" in stored or "siteChiefPhone" in stored:  # письма и справки читают единый «имя, телефон»
            stored["siteChief"] = ", ".join(x for x in (stored.get("siteChiefName"), stored.get("siteChiefPhone")) if x)
        if ((values or stored) and opt.get("save")) or extracted:
            if stored:
                self.crm.update("opportunities", deal_id, stored)
                if any(k in stored for k in metrics.PLANS):
                    metrics.observe(self.store, deal)
                    metrics.observe(self.store, {**deal, **stored}, fields.get("shiftReason") or reason)
            deal = self.trucks.view({**deal, **stored}, step)
            for other_id, changes in others.items():
                if changes:
                    self.crm.update("opportunities", other_id, changes)
        if stored.get("shipmentCustomerInvoiceSum") or extracted.get("shipmentCustomerInvoiceSum"):
            self.parts.credit_advance(deal_id)
            deal = {**deal, "advanceCredited": self.crm.get("opportunities", deal_id).get("advanceCredited")}
        if step.get("id") == REQUEST_STEP and opt.get("save"):
            count = int(float(values.get("trucksPlanned") or 1))
            if not 1 <= count <= 20:
                raise ValueError("Укажите, сколько фур нужно: от 1 до 20.")
            self.trucks.request(self.crm.get("opportunities", deal_id), count)
        if step.get('id')=='5/2' and opt.get('save') and not self.trucks.many(step.get('truck')):
            from core_context import identity
            self.store.save_factory_contact(deal.get('factory'),deal.get('pickupAddress'),deal.get('factoryContact'),identity.get() or role)
        self.store.set_draft(task_id, None)
        if opt.get("stamp"):  # дата нажатия (плюс `stamp_days` дней из сделки) — в поле сделки
            days = str(deal.get(opt.get("stamp_days")) or "").strip() if opt.get("stamp_days") else \
                str(opt.get("stamp_in", 0))
            if days.isdigit():  # срок в договоре не указан — дату вписывает человек
                start = datetime.now(BUSINESS_TZ).date()
                if base := str(deal.get(opt.get("stamp_from")) or "")[:10]:
                    start = date.fromisoformat(base)
                day = (add_bank_days(start, int(days)) if opt.get("bank_days")
                       else start + timedelta(days=int(days))).isoformat()
                self.crm.update("opportunities", deal_id, {opt["stamp"]: day})
                deal = {**deal, opt["stamp"]: day}
        from core_context import task_person
        person = task_person(self,task_id,role)
        if opt.get("mail"):
            mail = step.get("mail") or {}
            values_ = {**deal, "person": person}
            paths = [p for kind in mail.get("attach") or []
                     for p in [self.doc_path(deal_id, kind, files_dir, step.get("truck"))] if p]
            letters = [values_]
            if mail.get("to") == "factoryEmail" and (factories := self.trucks.many(step.get("truck"))):
                # Заводов несколько: каждому своё письмо про его заказы. Адреса проверяем до первой отправки.
                if empty := [f["factory"] for f in factories if not f["email"]]:
                    raise ValueError("Впишите почту завода: " + ", ".join(empty) + ".")
                letters = [{**values_, "factoryEmail": f["email"],
                            "name": " + ".join(self.trucks.base_name(d) for d in f["deals"])} for f in factories]
            for letter_values in letters:
                to = str(letter_values.get(mail.get("to")) or "")
                subject = fill(mail.get("subject") or "", letter_values) or ""
                self.mailer.send(to, subject, fill(mail.get("body") or "", letter_values) or "", paths)
                self.store.log(deal_id, "mail", f"Письмо «{subject}» → {to}")
        mail_note = ""
        if letter := opt.get("comment_mail"):
            mail_note = self.send_comments(letter, deal, deal_id, person, reason or "", files_dir)
        registry_link = ""
        if opt.get("registry") == "smr":
            contract = self.store.docs(deal_id, "smr_contract")
            registry_link = self.registry.add({
                "service": "Договор СМР с бригадой", "supplier": deal.get("brigadeName") or "",
                "description": f"{fill('{deal}', deal)}: монтаж" + (f" ({contract[-1]['name']})" if contract else ""),
                "due": "", "amount": deal.get("brigadeRate") or "", "currency": "KZT",
                "comment": f"Поставил бот по задаче {person}" + (
                    f". Договор: {public_url}/files/{contract[-1]['id']}" if contract else ""),
            })
        elif opt.get("registry"):
            invoice = self.store.docs(deal_id, "factory_invoice")
            link = self.registry.add({
                "service": "Аванс заводу", "supplier": deal.get("factory") or "",
                "description": f"{fill('{deal}', deal)}: аванс по счёту завода" + (f" ({invoice[-1]['name']})" if invoice else ""),
                "due": fill("{factoryAdvanceDue}", deal) or "", "amount": deal.get("factoryAdvanceSum") or "",
                "currency": "KZT", "comment": f"Поставил бот по задаче {person}" + (
                    f". Счёт: {public_url}/files/{invoice[-1]['id']}" if invoice else ""),
            })
            if link:
                self.crm.update("opportunities", deal_id, {"registryLink": link})
                deal = {**deal, "registryLink": link}
        if opt.get("sign") and not opt.get("no_stamp"):  # СНТ подписывают в ИС ЭСФ: сканы завода не штампуем
            saved += self.stamp_signed(deal_id, task_id, step, role, files_dir, public_url)
        groups = opt.get("group") or []
        posted = [fill(g, deal) or g for g in ([groups] if isinstance(groups, str) else groups)]
        for title in posted:
            self.store.log(deal_id, "group", f"В группу: {title}")

        lines = []
        if checks:
            lines.append("**Проверено:** " + "; ".join(checks))
        for f in step.get("fields") or []:
            if shown.get(f["key"]):
                lines.append(f"**{f['label']}:** {shown[f['key']]}")
        for d in saved:
            lines.append(f"**Файл:** [{d['name']}]({public_url}/files/{d['id']})")
        if opt.get("sign"):
            lines.append(f"**Подписал(а):** {PROCESS['roles'][role]['person']}")
        if conflict := self.date_conflict(step, deal_id, values):
            lines.append(f"**{conflict}**")
            self.store.log(deal_id, "problem", conflict)
        if reason and (key := opt.get("append_reason")) and values.get(key):  # дата — прямо в задачу следующему
            reason = f"{reason.rstrip('. ')}. {field_defs[key]['label']}: {fill('{' + key + '}', deal)}"
        answered_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if sales_book:
            sales_book.after(step, opt, deal, task_id, saved, files_dir, public_url)
        res = self.apply_option(task_id, idx, reason, "\n\n".join(lines), closure=closure, discount=discount)
        if opt.get("sales_discount_declined"):
            sales_book.discount_declined(deal, task_id, reason, step.get("discount_request") or {})
        metrics.record(self.store, deal_id, "response", task_id, step=step.get("id"),
                       branch=step.get("branch"), returned=bool(opt.get("back")),
                       single=not (files or reason or checks or values), signed=bool(opt.get("sign")),
                       fields={k: v for k,v in values.items() if k in ("factoryBillSum","customerContractSum","transportCost","loadersCost")},
                       truck=step.get("truck"), opt=idx, extra=additional, origin=step.get("claim_origin"),
                       next_branch=opt.get("then"), decision=opt["label"])
        reply_deal = self.crm.get("opportunities", deal_id) or deal
        reply = fill(opt.get("reply") or "", reply_deal) or opt.get("reply") or ""
        if registry_link:
            reply += f" Строка: {registry_link}"
        if mail_note:
            reply = f"{mail_note} {reply}".strip()
        if conflict:
            reply = f"{reply} {conflict}".strip()
        following = self.next_line(step, opt, deal, res.get("forecast") or "")
        if following:
            reply = f"{reply} {following}".strip()
        if not reply and opt.get("then") in PROCESS.get("branches", {}):
            # Проблемная кнопка без своего текста: человек видит, кому ушла задача, а не пустой ответ.
            br = PROCESS["branches"][opt["then"]]
            reply = f"Записал. Задача — {PROCESS['roles'][br['role']]['person']}: {br['task'].split('.')[0]}."
        data = {"checks": checks, "fields": {k: v for k, v in shown.items() if opt.get("save")},
                "files": saved, "sign": opt.get("sign"), "reason": reason or "", "pri": idx == 0}
        if review.get("reports"):
            data["document_review"] = review["reports"]
        if posted:  # лента группы берёт файлы и поля из этого ответа, а не из сегодняшней сделки
            data["posted"] = posted
            data["snapshot"] = {k: deal[k] for k in ["name", *PROCESS["fields"]] if deal.get(k)}
        if res.get("kept"):  # задача осталась открытой: нажатие и ответ бота всё равно видны в ленте
            data["kept"] = True
        self.store.save_answer(task_id, deal_id, role, opt["label"], reply, data, answered_at=answered_at)
        if step.get("id") == COMPOSE_STEP and not res.get("kept"):
            self.trucks.compose(step["truck"], task_id)
        for twin in self.trucks.siblings(task_id):
            self.copy_answer(twin, task_id, step, role, opt, reply, data, files_dir, public_url)
        return {**res, "reply": reply, "files": saved, "fields": data["fields"], "next": following}

    def copy_doc(self, doc: dict, source_id: str, deal_id: str, task_id: str,
                 files_dir: Path | None = None, public_url: str = "") -> list[dict]:
        """Копия файла в другую сделку той же фуры."""
        root = files_dir or Path(os.getenv("FILES_DIR")
                                or Path(os.getenv("BRIDGE_DB") or Path(__file__).with_name("bridge.db")).parent / "files")
        path = next((root / source_id).glob(f"{doc['id']}_*"), None)
        if not path:
            return []
        return self.save_files(deal_id, task_id, doc["kind"], [(doc["name"], path.read_bytes())], doc["role"], root, public_url)

    def copy_answer(self, twin: str, task_id: str, step: dict, role: str, opt: dict, reply: str, data: dict,
                    files_dir: Path | None, public_url: str) -> None:
        """Ответ на шаг фуры — и в остальные её заказы: файлы, статусы в группу и запись в чате сделки."""
        deal_id, other_id = self.store.task_row(task_id)[1], self.store.task_row(twin)[1]
        mine = {d["id"]: d for d in self.store.docs(deal_id)}
        copies = []
        for doc in data.get("files") or []:
            if doc["id"] in mine:
                copies += self.copy_doc(mine[doc["id"]], deal_id, other_id, twin, files_dir, public_url)
        other = self.trucks.view(self.crm.get("opportunities", other_id) or {}, step)
        groups = opt.get("group") or []
        posted = [fill(g, other) or g for g in ([groups] if isinstance(groups, str) else groups)]
        for title in posted:
            self.store.log(other_id, "group", f"В группу: {title}")
        fields = dict(data.get("fields") or {})
        if "readyDate" in fields:  # у каждого объекта своя дата разгрузки
            fields["readyDate"] = other.get("readyDate") or fields["readyDate"]
        copy = {**data, "files": copies, "fields": fields}
        if posted:
            copy["posted"] = posted
            copy["snapshot"] = {k: other[k] for k in ["name", *PROCESS["fields"]] if other.get(k)}
        self.store.save_answer(twin, other_id, role, opt["label"], reply, copy)

    def open_branch(self, deal_id: str, name: str) -> dict | None:
        """Открытая задача проблемной ветки `name` по сделке."""
        for (spec,) in self.store.db.execute("select spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("branch") == name:
                return step
        return None

    def open_problems(self, deal_id: str) -> list[dict]:
        """Все незакрытые задачи проблемных веток сделки (возвраты на доработку — тоже)."""
        rows = self.store.db.execute("select spec from task where deal_id=? and done=0", (deal_id,)).fetchall()
        return [s for s in (json.loads(spec or "{}") for (spec,) in rows) if s.get("branch")]

    def document_positions(self, deal_id: str, source: str = "waybill") -> list[dict]:
        return self.document_reviewer.positions(deal_id, source) if self.document_reviewer else []

    def counted(self, deal_id: str, fields: dict, source: str) -> tuple[list[str], bool]:
        """«По факту» из карточки против накладной или ведомости завода: расхождения и есть ли пустые строки."""
        differ, blank = [], False
        for i, row in enumerate(self.document_positions(deal_id, source)):
            fact = str(fields.get(f"fact:{i}") or "").replace(",", ".").replace(" ", "")
            if not fact:
                blank = True
                continue
            try:
                same = Decimal(fact) == Decimal(str(row["qty"] or "0").replace(" ", ""))
            except InvalidOperation:
                same = False
            if not same:
                paper = "ведомости" if source == "hardware" else "накладной"
                differ.append(f"{row['name']}: по {paper} {row['qty']}, по факту {fact}")
        return differ, blank

    def date_conflict(self, step: dict, deal_id: str, values: dict) -> str:
        """Вписанная руками дата расходится с той, что в загруженном документе (`date_check`), — говорим об этом."""
        rule = step.get("date_check")
        if not rule or not self.doc_text or not values.get(rule["field"]):
            return ""
        text = self.doc_text(deal_id, rule["doc"])
        stated = doc_check.check(text, {}, None, rule["doc"])["prefill"].get(rule["field"]) if text else None
        if not stated or calendar_date(stated) == calendar_date(values[rule["field"]]):
            return ""
        day = lambda v: datetime.fromisoformat(calendar_date(v)).strftime("%d.%m.%Y")
        return (f"Внимание: по договору срок предоплаты {day(stated)}, а вписано {day(values[rule['field']])}. "
                "Оставил вписанную дату.")

    def send_comments(self, letter: dict, deal: dict, deal_id: str, person: str, reason: str,
                      files_dir: Path | None) -> str:
        """Комментарии заводу письмом. Нет почты бота или адреса — не мешаем ответу, а говорим, что не ушло."""
        to = str(deal.get(letter.get("to")) or "").strip()
        if not self.mailer:
            return "Письмо заводу не ушло: почта бота не подключена, отправьте комментарии сами."
        if not to:
            return "Письмо заводу не ушло: не вписана почта завода."
        values = {**deal, "person": person, "reason": reason.strip()}
        paths = [p for kind in letter.get("attach") or [] for p in [self.doc_path(deal_id, kind, files_dir)] if p]
        subject = fill(letter.get("subject") or "", values) or ""
        self.mailer.send(to, subject, fill(letter.get("body") or "", values) or "", paths)
        self.store.log(deal_id, "mail", f"Письмо «{subject}» → {to}")
        return f"Комментарии ушли письмом на {to}."

    def next_line(self, step: dict, opt: dict, deal: dict, forecast: str) -> str:
        """«Следующий шаг: …» в конце действия, если дальше ждём человека или дату (замечание босса)."""
        if opt.get("keep") or opt.get("back") or opt.get("stage"):
            return ""
        nxt = chain_next(step)
        if step.get("id") in self.weekly_answers() and not opt.get("then"):
            return self.next_status(deal)
        if nxt and not self.available(nxt, deal):
            if self.pending_before(nxt,deal):return 'Следующий шаг откроется после подтверждения готовности участка и грузчиков.'
            return (f"Следующий шаг: {nxt.get('title') or nxt.get('task')} — "
                    f"{self.available_on(nxt, deal).strftime('%d.%m.%Y')}. Задача появится на «Сегодня».")
        items = [s for s in ([nxt] if nxt else []) + spawned(step) if self.needed(deal, s)]
        if items:
            names = []
            for s in items:
                title = (s.get("title") or s.get("task") or "").split(".")[0]
                names.append(f"{title[:1].lower() + title[1:]} — {self.person(deal, s['role'])}")
            return "Следующий шаг: " + "; ".join(names) + "."
        if step.get("blocking", True) and forecast.startswith(("Карточка", "На этом шаге", "Бот ", "Сделка останется",
                                                               "Шаг закрыт", "Это был")):
            return forecast
        # Голое «Принято.» оставляет человека гадать, ждут ли от него ещё что-то.
        bare = opt.get("reply") in ("Принято.", "Записал.", "Отмечено.", "Готово.")
        return "Эта задача закрыта, следующей по ней нет." if bare and not opt.get("then") else ""

    @staticmethod
    def weekly_answers() -> set[str]:
        return {st["leave_on"]["answer"] for st in STAGES.values() if st.get("leave_on")}

    def next_status(self, deal: dict) -> str:
        """Что после ответа о статусе: вопрос в следующую среду или перевод этапа по дате."""
        stage_key = deal.get("stage")
        stage = STAGES.get(stage_key, {})
        step = next((s for w in stage.get("waves", []) for s in w if "weekly" in s), None)
        leave = self.leave_date(deal, stage_key)
        if not step or not leave or leave <= datetime.now(BUSINESS_TZ).date():
            return ""
        if scheduled := self.schedule_weekly(step, deal):
            day = datetime.fromisoformat(scheduled["_on"])
            return f"Следующий шаг: снова спросить завод — {day.strftime('%d.%m.%Y')}. Задача появится на «Сегодня»."
        return (f"Сделка перейдёт на этап «{STAGES[stage['next']]['label']}» {leave.strftime('%d.%m.%Y')}: "
                "тогда придут задачи по отгрузке.")

    def doc_path(self, deal_id: str, kind: str, files_dir: Path | None, truck: str | None = None) -> Path | None:
        """Файл последней версии документа этого вида в сделке (у задачи фуры — не из соседней фуры)."""
        docs = self.trucks.own_docs(deal_id, self.store.docs(deal_id, kind), truck)
        if not docs:
            return None
        return next(((files_dir or Path("files")) / deal_id).glob(f"{docs[-1]['id']}_*"), None)

    def stamp_signed(self, deal_id: str, task_id: str, step: dict, role: str, files_dir: Path | None,
                     public_url: str) -> list[dict]:
        """Подпись в приложении → новая версия каждого подписанного документа с отметкой внизу."""
        import stamp  # PyMuPDF и openpyxl грузим только при подписи

        r = PROCESS["roles"][role]
        now = datetime.now(BUSINESS_TZ)
        from core_context import task_person
        person=task_person(self,task_id,role)
        text = f"Подписал {r.get('name', '').strip()} {person}, {now:%d.%m.%Y} в {now.hour}:{now:%M}".replace("  ", " ")
        out = []
        for kind in step.get("docs") or []:
            path = self.doc_path(deal_id, kind, files_dir)
            if not path:
                continue
            name = path.name.split("_", 1)[-1]
            data = stamp.stamp(name, path.read_bytes(), text)
            if data:
                out += self.save_files(deal_id, task_id, kind, [(stamp.stamped_name(name), data)], role,
                                       files_dir, public_url)
        return out

    def save_files(self, deal_id: str, task_id: str, kind: str, files: list[tuple[str, bytes]], role: str,

                   files_dir: Path | None, public_url: str) -> list[dict]:
        """Файлы — в папку моста (data/files/<сделка>) для приложения и во вкладку «Файлы» сделки в CRM."""
        saved = []
        for name, data in files:
            doc_id = os.urandom(8).hex()
            safe = re.sub(r"[^\w.\- ()«»№]+", "_", name)[-120:] or "file"
            folder = (files_dir or Path("files")) / deal_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{doc_id}_{safe}").write_bytes(data)
            self.store.add_doc(doc_id, deal_id, task_id, kind, name, len(data), role)
            saved.append({"id": doc_id, "name": name, "size": len(data)})
            self._to_crm(deal_id, kind, name, data, f"{public_url}/files/{doc_id}", role)
        return saved

    def _to_crm(self, deal_id: str, kind: str, name: str, data: bytes, url: str, role: str) -> None:
        """Файл — в сделку CRM (вкладка «Файлы»). Не вышло (лимит размера, старый Twenty) — заметка со ссылкой на мост."""
        try:
            self.crm.attach(name, data, deal_id)
            return
        except Exception as exc:
            log.warning("deal %s: file %s not uploaded to CRM, leaving a note: %s", deal_id, name, exc)
        try:
            note = self.crm.create("notes", {
                "title": f"{DOC_TYPES.get(kind, 'Документ')}: {name}"[:200],
                "bodyV2": {"markdown": f"[{name}]({url})\n\nЗагрузил(а): {PROCESS['roles'][role]['person']}"},
            })
            self.crm.create("noteTargets", {"noteId": note["id"], "targetOpportunityId": deal_id})
        except Exception as exc:  # файл уже сохранён у моста; заметка — только витрина в CRM
            log.warning("deal %s: note for %s not created: %s", deal_id, name, exc)

    def close_branch(self, deal_id: str, name: str, why: str) -> None:
        """Проблема снята ответом того, кто о ней сообщил: решать по ней больше нечего."""
        rows = self.store.db.execute("select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall()
        for task_id, spec in rows:
            if json.loads(spec or "{}").get("branch") != name:
                continue
            task = self.crm.get("tasks", task_id) or {}
            if task and task.get("status") != "DONE":
                body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
                self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {
                    "markdown": f"{body}\n\n**Снята:** {why}"}})
            self.store.drop(task_id)
            self.store.log(deal_id, "info", f"Задача «{task.get('title') or name}» снята — {why}")

    def apply_option(self, task_id: str, idx: int, reason: str | None = None, note_md: str = "", *,
                     closure: dict | None = None, discount: dict | None = None) -> dict:
        """Человек выбрал вариант ответа: флаги в сделку, задача ветки, итог в задачу, задача закрыта.

        Переход по волнам делает обычная синхронизация: она увидит закрытую задачу в CRM.
        """
        row = self.store.task_row(task_id)
        if not row:
            raise TaskUnavailableError("Задача больше не доступна.")
        _, deal_id, stage_key, wave, role, card, _, _ = row
        deal = self.crm.get("opportunities", deal_id)
        if not deal:
            raise TaskUnavailableError("Связанная сделка удалена или больше не доступна в CRM.")
        task = self.crm.get("tasks", task_id)
        if not task or task.get("status") == "DONE":
            raise TaskUnavailableError("Задача уже закрыта или удалена в CRM.")
        if self.before_apply:
            self.before_apply(row, idx)  # может отказать (ValueError): например, ПТО ещё не закончил
        opts = options_of(step_of(row))
        opt = opts[idx] if 0 <= idx < len(opts) else opts[0]
        if opt.get("stage") in ("OTLOZHENA", "OTMENENA") and not closure:
            raise ValueError("Укажите причину закрытия в карточке задачи.")
        from core_context import task_person
        person = task_person(self,task_id,role)
        if opt.get("set"):
            self.crm.update("opportunities", deal_id, opt["set"])
            deal = {**deal, **opt["set"]}
        for target, source in (opt.get("move") or {}).items():
            if target == "paymentDue" and deal.get(target) and not deal.get("contractPaymentDue"):
                self.crm.update("opportunities", deal_id, {"contractPaymentDue": deal[target]})
                deal = {**deal, "contractPaymentDue": deal[target]}
            self.move_date(deal, target, source)
            deal = self.crm.get("opportunities", deal_id) or deal
        for name in as_list(opt.get("close")):
            self.close_branch(deal_id, name, f"{person}: «{opt['label']}»")
        note = f"{person}: «{opt['label']}»" + (f". Причина: {reason}" if reason else "")
        problem = not opt.get("normal_action") and bool(opt.get("then") or opt.get("stage") or reason)
        self.store.log(deal_id, "problem" if problem else "answer", note)
        branch = None
        cur_stage, cur_wave, _ = self.store.deal(deal_id)
        branches=([opt['then']] if opt.get('then') else [])+opt.get('also',[])
        for key in branches:
            waiting=any(json.loads(s or '{}').get('branch')==key for (s,) in self.store.db.execute('select spec from task where deal_id=? and done=0',(deal_id,)).fetchall())
            if waiting or cur_stage not in STAGES:continue
            created = {**BRANCHES[key], 'branch':key}
            if key == 'sales_discount' and discount:
                created['discount_request'] = discount
                created['ask'] = f'{created["ask"]} {reason}'
            if key in ("claim","claim_delivery","claim_escalate"):
                created["claim_origin"] = (step_of(row) or {}).get("claim_origin") or task_id
            if key == 'money_decide' and self.trucks.shares_truck(deal_id):
                created['opts'] = 'money_decide_truck'
            if truck := (step_of(row) or {}).get('truck'):
                created['truck'] = truck
            if key==opt.get('then'):branch=created
            # «Откуда задача» приложение прячет как служебную строку, поэтому причину пишем отдельно: она нужна в карточке.
            why = f"**Причина:** {reason}\n\n" if reason else ""
            # Справка ветки (долг и просрочка для Жени) — строками в самой задаче: цифры на момент передачи.
            why += "".join(f"**{i['label']}:** {value}\n\n" for i in created.get("info") or []
                           if (value := fill(i["value"], deal)))
            branch_id = self._create_task(deal, STAGES[cur_stage], cur_wave, created, Agents._template(created),
                                          f"**Откуда задача:** {note}\n\n{why}")
            if branch_id and created["role"] == "zhenya":
                metrics.record(self.store, deal_id, "escalation", branch_id, source_task=task_id,
                               reason=reason or opt["label"])
        if opt.get("back") and stage_key in STAGES:
            branch = rework_step(step_of(row), opt["back"], person, reason or "")
            self._create_task(deal, STAGES[stage_key], wave, branch, Agents._template(branch, deal),
                              f"**Откуда задача:** {note}\n\n")
        # Прогноз считаем до закрытия задачи в CRM: потом её подхватит опрос и откроет следующий шаг.
        forecast = "" if opt.get("stage") or opt.get("back") else self.forecast(deal, stage_key, wave, task_id)
        body = ((task.get("bodyV2") or {}).get("markdown") or "").rstrip()
        body += f"\n\n**Ответ:** {opt['label']}" + (f"  \n**Причина:** {reason}" if reason else "")
        if note_md:
            body += "\n\n" + note_md
        if opt.get("keep"):
            # Не закрываем: человек продолжает (логист ищет машину), а руководитель получает уведомление о проблеме.
            update = {"bodyV2": {"markdown": body}}
            if opt.get("reschedule_days"):
                update["dueAt"] = (datetime.now(timezone.utc) + timedelta(days=opt["reschedule_days"])).isoformat()
            self.crm.update("tasks", task_id, update)
            if update.get("dueAt"):
                with self.store.lock:
                    self.store.db.execute("update task set due=? where id=?", (update["dueAt"], task_id))
                    self.store.db.commit()
            if opt.get("snooze"):
                self.snooze(task_id, step_of(row), deal, opt["snooze"])
            return {"option": opt, "person": person, "title": task.get("title"), "branch": None, "deal": deal,
                    "stage": stage_key, "wave": wave, "card": card, "forecast": "", "kept": True}
        if opt.get("back"):
            self.store.drop(task_id)  # done=2: это не согласование, цепочку от этой задачи не продолжаем
        siblings = self.trucks.siblings(task_id)
        self.crm.update("tasks", task_id, {"status": "DONE", "bodyV2": {"markdown": body}})
        for twin in siblings:
            self.close_twin(twin, f"шаг сделан: {note}")
            self.store.log(self.store.task_row(twin)[1], "answer", note)
        if opt.get("stage"):
            self.move(deal, opt["stage"], note)
            if closure:
                metrics.record(self.store, deal_id, "outcome", task_id, **closure)
            if opt.get("drop_from_truck"):
                self.trucks.remove_deal(deal_id, note)
            if opt.get("restart"):
                # A sales revision starts a fresh task cycle, including same-stage contract returns.
                # Old parallel approvals must not count towards the replacement document package.
                if opt['stage'] == 'SALES_SIGN':
                    self.crm.update('opportunities', deal_id, {'salesManagerReviewed': None})
                    deal = {**deal, 'salesManagerReviewed': None}
                rows = self.store.db.execute("select id,stage from task where deal_id=? and done=0", (deal_id,)).fetchall()
                for old_id, old_stage in rows:
                    if old_stage.startswith("SALES_"):
                        old = self.crm.get("tasks", old_id)
                        if old and old.get("status") != "DONE":
                            self.crm.update("tasks", old_id, {"status": "DONE"})
                        self.store.drop(old_id)
                self.open_wave({**deal, "stage": opt["stage"]}, opt["stage"], 0)
                if reason and str(stage_key).startswith("SALES_"):
                    for (new_id,) in self.store.db.execute(
                            "select id from task where deal_id=? and stage=? and wave=0 and done=0",
                            (deal_id, opt["stage"])).fetchall():
                        replacement = self.crm.get("tasks", new_id)
                        if replacement:
                            current = ((replacement.get("bodyV2") or {}).get("markdown") or "").rstrip()
                            self.crm.update("tasks", new_id, {"bodyV2": {
                                "markdown": f"{current}\n\n**Возврат задачи — {person}. Причина:** {reason}"}})
        return {"option": opt, "person": person, "title": task.get("title"), "branch": branch,
                "deal": deal, "stage": stage_key, "wave": wave, "card": card, "forecast": forecast}

    def move_date(self, deal: dict, target: str, source: str) -> None:
        """Переносим дату сделки на дату из другого поля — только вперёд; сроки задач едут следом."""
        def day(key):
            try:
                return calendar_date(str(deal.get(key) or ""))
            except ValueError:
                return ""
        new, old = day(source), day(target)
        label = PROCESS["fields"].get(target, target)
        if not new or (old and new <= old):
            self.store.log(deal["id"], "info", f"{label}: дата не изменена, более поздней даты готовности нет")
            return
        self.crm.update("opportunities", deal["id"], {target: new})
        self.refresh_due({**deal, target: new})
        self.store.log(deal["id"], "group", f"В группу: Разгрузка перенесена на {fill('{' + target + '}', {target: new})}")

    def snooze(self, task_id: str, step: dict, deal: dict, days: int) -> None:
        """«Напомнить завтра»: карточка остаётся открытой. Дальний срок не сокращаем, а только напоминаем;
        если срок раньше напоминания, переносим его на день напоминания."""
        day = (datetime.now(BUSINESS_TZ).date() + timedelta(days=days)).isoformat()
        if step.get("remind_before") and deal.get(step["remind_before"]):
            try:
                deadline = calendar_date(str(deal[step["remind_before"]]))
                day = max(datetime.now(BUSINESS_TZ).date().isoformat(), min(day, deadline))
            except ValueError:
                pass
        current = self.store.db.execute("select due from task where id=?", (task_id,)).fetchone()[0]
        if current and current[:10] > day:
            with self.store.lock:
                self.store.db.execute("update task set spec=? where id=?",
                                      (json.dumps({**step, "_remind": day}, ensure_ascii=False), task_id))
                self.store.db.commit()
            return
        step = {**step, "_due": day}
        due = self.due_from_field(step, deal)
        self.crm.update("tasks", task_id, {"dueAt": due})
        with self.store.lock:
            self.store.db.execute("update task set spec=?, due=? where id=?",
                                  (json.dumps(step, ensure_ascii=False), due, task_id))
            self.store.db.commit()

    def move(self, deal: dict, stage_key: str, why: str) -> None:
        """Перевод в служебный этап по решению человека (Отложена / Отменена)."""
        self.crm.update("opportunities", deal["id"], {"stage": stage_key})
        self.store.set_deal(deal["id"], stage_key, 0)
        self.store.log(deal["id"], "stage", f"Сделка в «{STAGES[stage_key]['label']}» — {why}")

    def person(self, deal: dict, role: str) -> str:
        """Кто делает шаг роли в этой сделке: менеджер — тот, что назначен на сделку, а не имя роли."""
        accounts = getattr(self, "accounts", None)
        if role == "manager" and accounts and (login := deal.get("managerLogin")):
            if name := next((p["name"] for p in accounts.list() if p["login"] == login), None):
                return name
        if role == "samal" and accounts and (assigned := accounts.resolve(role, deal)):
            return assigned["name"]
        return PROCESS['roles'][role]['person']

    def who(self, steps: list[dict], deal: dict) -> str:
        def short(task: str) -> str:
            first = task.split(".")[0]
            return first[:1].lower() + first[1:]
        return "; ".join(
            f"{self.person(deal, s['role'])} — {short(s['task'])}" if re.match(r"^П[1-7](?:/|$)", s['card'])
            else f"{self.person(deal, s['role'])} ({s['card']}) — {short(s['task'])}"
            for s in steps
        )

    def forecast(self, deal: dict, stage_key: str, wave: int, closing: str) -> str:
        """Что будет после закрытия задачи: кого ещё ждём или кому уходит карточка (без LLM)."""
        cur_stage, cur_wave, _ = self.store.deal(deal["id"])
        if cur_stage != stage_key:
            return f"Сделка сейчас на этапе «{STAGES.get(cur_stage, {}).get('label', cur_stage)}»."
        if cur_wave != wave:
            return "Эта задача переход не держала, сделка остаётся на своём шаге."
        others = self.store.db.execute(
            "select role, card from task where deal_id=? and stage=? and wave=? and blocking=1 and done=0 and id<>?",
            (deal["id"], stage_key, wave, closing),
        ).fetchall()
        if others:
            people = [PROCESS['roles'][role]['person'] for role, _ in others] if stage_key == 'SALES_SIGN' else [
                f"{PROCESS['roles'][role]['person']} ({card})" for role, card in others
            ]
            return "На этом шаге ещё ждём: " + ", ".join(people) + "."
        stage = STAGES[stage_key]
        for w in stage.get("waves", [])[wave + 1:]:
            steps = [s for s in w if self.needed(deal, s)]
            if steps:
                return "Карточка уходит дальше: " + self.who(steps, deal) + "."
        gate = stage.get("gate")
        if gate and self.flag(deal, gate.get("when")) and not self.flag(deal, gate["flag"]):
            return f"Шаг закрыт, но сделка встанет: {gate['message']}."
        if (day := self.leave_date(deal, stage_key)) and day > datetime.now(BUSINESS_TZ).date():
            return f"Сделка останется на этапе «{stage['label']}» до {day.strftime('%d.%m.%Y')}."
        nxt = stage.get("next")
        while nxt and not self.needed(deal, STAGES[nxt]):
            nxt = STAGES[nxt].get("next")
        if not nxt:
            return "Это был последний шаг процесса."
        first = next(([s for s in w if self.needed(deal, s)] for w in STAGES[nxt].get("waves", [])
                      if any(self.needed(deal, s) for s in w)), [])
        return f"Бот переводит сделку на этап «{STAGES[nxt]['label']}»." + (f" Дальше: {self.who(first, deal)}." if first else "")
