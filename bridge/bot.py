"""Ассистент Entryx без модели: ответы-виджеты по данным CRM и моста, поручения коллегам и письма.

Что спросили, решает bot_rules. Здесь — что ответить. Ответ — список блоков, их рисует static/bot.js:
{"blocks": [{"t": "text", "text": ...}, {"t": "orders", "rows": [...]}, ...]}.

Права: человек видит только свои проекты (где у его роли есть задачи), руководитель — все.
У должностных аккаунтов дополнительно действуют личные назначения (core_context.can_see_deal).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta, timezone

import appdata
import bot_rules
from bot_rules import Ask, norm, sentence
from chat_views import ChatViews, clean_title
from core_context import can_see_deal, identity, task_person
from deal_names import short_name
from engine import BUSINESS_TZ, DOC_TYPES, PROCESS, STAGES, STEP_CATALOG, calendar_date, options_of, step_of, upload_kinds
from mailer import ADDRESS, addresses
from payments import factory_key
from trucks import number

log = logging.getLogger("entryx.bot")

LEAD = "rukovoditel"
SERVICE_STAGES = {"OTLOZHENA", "OTMENENA"}
FUNNEL = [s for s in PROCESS["stages"] if not s.get("service") and not s["key"].startswith("SALES_")]
ARRIVED = {"RAZGRUZKA", "NAKLADNYE", "OZHIDAET_OPLATU", "OPLACHENO"}
ON_THE_WAY = {"POGRUZKA", "V_PUTI", "GRANICA"}
RISK = {"stop": ("Стоит", "bad"), "late": ("Просрочено", "warn"), "lag": ("Отстаёт", "amber"), "ok": ("По плану", "ok")}
RISK_ORDER = {"stop": 0, "late": 1, "lag": 2, "ok": 3}
SUGGEST = ["Где груз?", "Чей сейчас шаг?", "Что от меня нужно?", "Какие документы есть?", "Что горит?"]
ERRANDS = {"ask", "mention", "task", "taskdraft", "letter", "tell"}
ROWS = 6


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 10 < n < 20:
        return many
    return one if n % 10 == 1 else few if 1 < n % 10 < 5 else many


def count(n: int, one: str, few: str, many: str) -> str:
    return f"{n} {plural(n, one, few, many)}"


def orders_word(n: int) -> str:
    return count(n, "заказ", "заказа", "заказов")


def millions(value: float) -> str:
    return f"{value / 1_000_000:.1f}".replace(".", ",")


def parse_day(value) -> date | None:
    text = str(value or "").split(",")[0].strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(calendar_date(text)).date()
    except ValueError:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            return None


def day_words(day: date | None) -> str:
    return f"{day.day} {appdata.MONTHS[day.month - 1]}" if day else ""


def day_short(day: date | None) -> str:
    return f"{day.day} {appdata.MONTHS[day.month - 1][:3]}" if day else ""


def stamp(iso: str) -> str:
    at = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(BUSINESS_TZ)
    return f"{day_short(at.date())}, {at:%H:%M}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def person(role: str, case: str = "person") -> str:
    r = PROCESS["roles"][role]
    return r.get(case) or r["person"]


# Дательный и винительный — для «Передал Жене», «Спросил Юлию».
DATIVE = {"manager": "менеджеру", "yulia": "Юлии", "zhenya": "Жене", "madina": "Мадине", "anara": "Анаре",
          "sveta": "Светлане", "ruslan": "Руслану", "erkanat": "Ерканату", "alex": "Александру", "sultan": "Султану",
          "lawyer": "юристу", "igor": "Игорю", "samal": "Самал", "buh": "бухгалтерии"}
ACCUSATIVE = {"manager": "менеджера", "yulia": "Юлию", "zhenya": "Женю", "madina": "Мадину", "anara": "Анару",
              "sveta": "Светлану", "ruslan": "Руслана", "erkanat": "Ерканата", "alex": "Александра", "sultan": "Султана",
              "lawyer": "юриста", "igor": "Игоря", "samal": "Самал", "buh": "бухгалтерию"}


def text(value: str) -> dict:
    return {"t": "text", "text": value}


def hint(value: str) -> dict:
    return {"t": "hint", "text": value}


def chips(items: list) -> dict:
    return {"t": "chips", "items": [{"label": i, "ask": i} if isinstance(i, str) else i for i in items]}


def reply(*blocks: dict | None) -> dict:
    return {"blocks": [b for b in blocks if b]}


class Context:
    """Кто спрашивает и что ему видно. Собирается заново на каждый вопрос."""

    def __init__(self, bot: "Bot", agent: str, login: str, scope: str):
        self.bot, self.agent, self.login = bot, agent, login
        self.roles = bot.views.roles(agent)
        self.today = datetime.now(BUSINESS_TZ).date()
        engine, store = bot.engine, bot.engine.store
        mine = {d for (d,) in store.db.execute(
            f"select distinct deal_id from task where role in ({','.join('?' * len(self.roles)) or 'null'})",
            tuple(self.roles))} if self.roles else set()
        self.deals = {d["id"]: d for d in bot.crm.list("opportunities")
                      if d.get("stage") in STAGES and (agent == LEAD or d["id"] in mine)
                      and can_see_deal(engine, d["id"])}
        self.scope = [i for i in self.deals if scope and i.startswith(scope)]
        self.tasks = {t["id"]: t for t in bot.crm.open_tasks()}
        self.open: dict[str, list[tuple]] = {}
        for row in store.db.execute(
                "select id, deal_id, stage, wave, role, card, blocking, spec from task where done=0"):
            if row[1] in self.deals and (self.tasks.get(row[0]) or {}).get("status") != "DONE" and row[0] in self.tasks:
                self.open.setdefault(row[1], []).append(row)
        self._orders: dict[str, dict] = {}
        self._mine: list[dict] | None = None

    # --- мои задачи ------------------------------------------------------------
    def mine(self) -> list[dict]:
        """Открытые задачи спрашивающего, по срочности."""
        if self._mine is None:
            out = []
            for _, _, rank, row, task, _, holds in self.bot.views.live_items(self.agent):
                if row[1] not in self.deals:
                    continue
                label, hot = appdata.urgency(task)
                out.append({"task_id": row[0], "deal_id": row[1], "title": clean_title(task.get("title")),
                            "deal": short_name(self.deals[row[1]].get("name")), "due": label, "hot": hot,
                            "rank": rank, "holds": holds})
            self._mine = out
        return self._mine

    def my_task(self, deal_id: str) -> str:
        return next((t["task_id"] for t in self.mine() if t["deal_id"] == deal_id), "")

    # --- сводка по заказу ---------------------------------------------------
    def order(self, deal_id: str) -> dict:
        if deal_id not in self._orders:
            self._orders[deal_id] = self._order(self.deals[deal_id])
        return self._orders[deal_id]

    def _order(self, deal: dict) -> dict:
        engine, store, key = self.bot.engine, self.bot.engine.store, deal["stage"]
        name = deal.get("name") or "Сделка"
        found = re.search(r"ENX-\d+", name, re.I)
        amount = number(deal.get("customerContractSum")) or number((deal.get("amount") or {}).get("amountMicros")) / 1_000_000
        manager = ""
        accounts = getattr(engine, "accounts", None)
        if accounts and deal.get("managerLogin"):
            manager = next((p["name"] for p in accounts.list() if p["login"] == deal["managerLogin"]), "")
        state = ("closed" if key == "OPLACHENO" else "deferred" if key == "OTLOZHENA" else
                 "cancelled" if key == "OTMENENA" else "sales" if key.startswith("SALES_") else "work")
        rows = self.open.get(deal["id"], [])
        waits, late = [], []
        for row in rows:
            step = step_of(row) or {}
            if not engine.available(step, deal):
                continue
            task = self.tasks[row[0]]
            due = parse_day_time(task.get("dueAt"))
            if row[6] and row[2] == key:
                waits.append((row[4], clean_title(task.get("title"))))
            if due and due < self.today:
                late.append(((self.today - due).days, row[4], clean_title(task.get("title")), row[0]))
        held = store.deal(deal["id"])[2]
        problem = next((r for r in rows if (step_of(r) or {}).get("branch")), None)
        delivery = parse_day(deal.get("readyDate"))
        if state != "work":
            risk, why = "ok", ""
        elif held:
            risk, why = "stop", f"Сделка стоит: {held}"
        elif late:
            days, role, title, tid = max(late)
            risk, why = "late", f"{title} · {task_person(engine, tid, role)}, просрочено на {days} дн."
        elif problem:
            risk, why = "lag", f"Решается проблема: {clean_title(self.tasks[problem[0]].get('title'))} · {task_person(engine, problem[0], problem[4])}"
        elif delivery and delivery < self.today and key not in ARRIVED:
            risk, why = "lag", f"Доставка по плану была {day_words(delivery)}"
        else:
            risk, why = "ok", ""
        return {"id": deal["id"], "deal": deal, "no": found[0].upper() if found else "", "name": short_name(name),
                "stage": key, "label": STAGES[key]["label"], "state": state, "risk": risk, "why": why,
                "doors": int(number(deal.get("doorsCount"))), "sum": amount, "factory": str(deal.get("factory") or "").strip(),
                "manager": manager or ("Не назначен" if accounts else person("manager")), "delivery": delivery, "waits": waits, "held": held or ""}

    def orders(self, states: tuple = ("work",)) -> list[dict]:
        found = [self.order(i) for i in self.deals]
        return sorted((o for o in found if o["state"] in states),
                      key=lambda o: (RISK_ORDER[o["risk"]], o["name"]))


def parse_day_time(iso: str | None) -> date | None:
    if not iso:
        return None
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(BUSINESS_TZ).date()


class Bot:
    def __init__(self, crm, engine, views: ChatViews) -> None:
        self.crm, self.engine, self.views = crm, engine, views
        store = engine.store
        with store.lock:
            store.db.executescript("""
                create table if not exists bot_errand(id integer primary key autoincrement, kind text not null,
                    from_role text not null, from_login text not null, to_role text not null, deal_id text not null,
                    text text not null, due text not null, at text not null, status text not null,
                    reply text not null, replied_at text not null);
                create table if not exists bot_letter(id integer primary key autoincrement, login text not null,
                    role text not null, deal_id text not null, recipient text not null, email text not null,
                    subject text not null, body text not null, at text not null, sent_at text not null);
                create table if not exists bot_chat(id integer primary key autoincrement, agent text not null,
                    login text not null, scope text not null, at text not null, query text not null, answer text not null);
            """)
            for column in ("file_name", "file_path"):  # вложение к поручению
                try:
                    store.db.execute(f"alter table bot_errand add column {column} text not null default ''")
                except Exception:  # столбец уже есть
                    pass
            store.db.commit()

    def _write(self, sql: str, args: tuple):
        store = self.engine.store
        with store.lock:
            cursor = store.db.execute(sql, args)
            store.db.commit()
            return cursor.lastrowid

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        cursor = self.engine.store.db.execute(sql, args)
        names = [d[0] for d in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    # --- вход ------------------------------------------------------------------
    def recognize(self, ctx: Context, query: str) -> Ask | None:
        names = {i: d.get("name") or "" for i, d in ctx.deals.items()}
        managers = sorted({ctx.order(i)["manager"] for i in ctx.deals} | {person("manager")})
        # Названия заводов узнаём по всей CRM: на вопрос о заводе без своих заказов отвечаем «нет заказов».
        factories = sorted({str(d.get("factory") or "").strip() for d in self.crm.list("opportunities")} - {""},
                           key=len, reverse=True)
        short = [re.sub(r"^завод\s+", "", f, flags=re.I) for f in factories]
        return bot_rules.recognize(query, names=names, managers=managers, factories=list(dict.fromkeys(short)),
                                   me=set(ctx.roles), scope=ctx.scope, today=ctx.today)

    def answer(self, agent: str, login: str, query: str, scope: str = "", only: set | None = None) -> dict | None:
        """Ответ виджетом или None — запрос уходит дальше (в поля карточки или модели).
        only — отвечать лишь на эти виды запросов (поручения проверяются раньше разбора полей карточки)."""
        ctx = Context(self, agent, login, scope)
        if not ctx.roles:
            return None
        ask = self.recognize(ctx, query)
        if not ask or (only is not None and ask.kind not in only):
            return None
        out = getattr(self, "do_" + ask.kind)(ctx, ask)
        if out:
            self.remember(agent, login, scope, query, out)
        return out

    def remember(self, agent: str, login: str, scope: str, query: str, out: dict) -> None:
        asked = bot_rules.DEAL_PREFIX.sub("", query)
        self._write("insert into bot_chat(agent, login, scope, at, query, answer) values (?,?,?,?,?,?)",
                    (agent, login, scope, now_iso(), asked, json.dumps(out, ensure_ascii=False)))

    def history(self, agent: str, login: str, scope: str = "", since: str = "") -> list[dict]:
        """Вопросы и ответы бота в этом чате, старые сверху. Письма показывают, отправлены ли они."""
        rows = self._rows("select query, answer, at from bot_chat where agent=? and login=? and scope=? and at>=?"
                          " order by id desc limit 50", (agent, login, scope, since))
        out = []
        for row in reversed(rows):
            widget = json.loads(row["answer"])
            for block in widget["blocks"]:
                if block["t"] == "letter":
                    letter = self.letter(block["id"])
                    if letter:
                        block.update(sent=bool(letter["sent_at"]), email=letter["email"])
            out.append({"query": row["query"], "widget": widget,
                        "at": int(datetime.fromisoformat(row["at"]).timestamp())})
        return out

    def clear(self, agent: str, login: str) -> None:
        self._write("delete from bot_chat where agent=? and login=? and scope=''", (agent, login))

    # --- общие куски ------------------------------------------------------------
    @staticmethod
    def phases(order: dict) -> tuple[list[str], int]:
        all_phases = [p["name"] for p in PROCESS["phases"]]
        index = appdata.phase_of(order["stage"])
        if order["state"] == "sales":
            return all_phases, index
        return all_phases[1:], max(index - 1, 0)

    def stage_text(self, order: dict) -> str:
        deal, key = order["deal"], order["stage"]
        factory = re.sub(r"^завод\s+", "", order["factory"], flags=re.I)
        if order["held"]:
            return f"Сделка стоит: {order['held']}."
        ready = parse_day(deal.get("productionDue"))
        if key == "IZGOTOVLENIE":
            out = "На изготовлении" + (f" у завода {factory}" if factory else "") + "."
            return out + (f" Готовность — {day_words(ready)}." if ready else "")
        if key == "OZHIDAET_OPLATU":
            due = parse_day(deal.get("paymentDue"))
            return "Ждём оплату заказчика" + (f" до {day_words(due)}." if due else ".")
        if key == "OPLACHENO":
            return "Оплачено, поставка закрыта."
        if key == "V_PUTI":
            out = "Машина в пути."
        elif key == "GRANICA":
            out = "Машина прошла границу."
        elif key == "POGRUZKA":
            out = "Идёт погрузка" + (f" у завода {factory}." if factory else ".")
        elif key == "PODGOTOVKA":
            out = "Готовим отгрузку: деньги объекта, машина и документы."
        else:
            out = f"Этап «{order['label']}»."
        if order["delivery"] and key not in ARRIVED and order["state"] == "work":
            out += f" На объекте по плану {day_words(order['delivery'])}."
        return out

    def turn(self, ctx: Context, order: dict) -> str:
        line = appdata.turn_line(self.views, order["deal"], ctx.roles)
        return line

    def project_block(self, ctx: Context, order: dict, **extra) -> dict:
        phases, index = self.phases(order)
        return {"t": "project", "no": order["no"], "name": order["name"], "color": appdata.color_of(order["id"]),
                "deal_id": order["id"], "phases": phases, "phase": index, "text": self.stage_text(order), **extra}

    def row(self, order: dict, line: str = "", meta: str = "") -> dict:
        label, tone = ({"closed": ("Оплачено", "ok"), "deferred": ("Отложена", "mute"),
                        "cancelled": ("Отменена", "mute"), "sales": ("Продажи", "mute")}.get(order["state"])
                       or RISK[order["risk"]])
        return {"deal_id": order["id"], "no": order["no"], "name": order["name"], "pill": label, "tone": tone,
                "text": line or order["why"] or "Идёт по плану",
                "meta": meta or f"Этап: {order['label']} · {order['manager']}"}

    def orders_block(self, rows: list[dict]) -> dict | None:
        return {"t": "orders", "rows": rows[:ROWS], "more": max(len(rows) - ROWS, 0)} if rows else None

    def which(self, ctx: Context, phrase: str, ids: list[str] | None = None) -> dict:
        """«По какому проекту?» с кнопками."""
        ids = ids or [o["id"] for o in ctx.orders()] or list(ctx.deals)
        names = [short_name(ctx.deals[i].get("name")) for i in ids]
        return reply(text(phrase), chips([{"label": n, "ask": phrase.rstrip("?") + " — " + n} for n in names[:8]]))

    def next_step(self, ctx: Context) -> list[dict]:
        if not ctx.mine():
            return []
        first = ctx.mine()[0]
        return [hint(f"Ваш следующий шаг по {first['deal']} — «{first['title']}»."),
                {"t": "button", "label": "Перейти к задаче", "task_id": first["task_id"]}]

    def nothing(self, ctx: Context) -> dict | None:
        if ctx.deals:
            return None
        return reply(text("Доступных вам проектов пока нет. Они появятся, когда по сделке будет ваша задача."))

    def selected(self, ctx: Context, ask: Ask) -> list[dict]:
        ids = ask.deals or [o["id"] for o in ctx.orders()]
        return [ctx.order(i) for i in ids if i in ctx.deals]

    # --- проекты и шаги -----------------------------------------------------------
    def do_status(self, ctx: Context, ask: Ask) -> dict:
        orders = self.selected(ctx, ask)
        if not orders:
            return self.nothing(ctx) or reply(text("Живых проектов сейчас нет."), chips(["Мои проекты", "Закрытые заказы"]))
        blocks = [self.project_block(ctx, o, turn=self.turn(ctx, o), task_id=ctx.my_task(o["id"])) for o in orders[:5]]
        if len(orders) > 5:
            blocks.append(hint(f"Показаны 5 из {len(orders)}. Назовите проект, чтобы увидеть остальные."))
            blocks.append(chips(["Мои проекты"]))
        return reply(*blocks)

    def do_where(self, ctx: Context, ask: Ask) -> dict:
        orders = self.selected(ctx, ask)
        if not ask.deals:
            orders = sorted(orders, key=lambda o: o["stage"] not in ON_THE_WAY)
        if not orders:
            return self.nothing(ctx) or reply(text("Сейчас нет заказов в работе — везти нечего."))
        blocks = [text("Груз по всем проектам:" if not ask.deals else "Вот где груз:")]
        for o in orders[:ROWS + 2]:
            moving = o["stage"] in ON_THE_WAY
            pill = ("Приехал", "ok") if o["stage"] in ARRIVED else ("В пути", "info") if moving else ("Ещё не отгружен", "mute")
            facts, asked = [], ""
            if moving:
                facts = self.truck_facts(o["deal"])
                if "ruslan" not in ctx.roles:
                    self.errand(ctx, "where", "ruslan", o["id"],
                                f"Где машина по {o['name']}? Не задерживается ли — и если да, то насколько?", unique=True)
                    asked = "Спросил Руслана, где машина и не задерживается ли. Ответ придёт сюда"
            blocks.append(self.project_block(ctx, o, pill=pill[0], tone=pill[1], facts=facts, asked=asked,
                                             task_id=ctx.my_task(o["id"]), boxed=True))
        if len(orders) > ROWS + 2:
            blocks.append(hint(f"Ещё {len(orders) - ROWS - 2}: назовите проект, чтобы увидеть его."))
        return reply(*blocks)

    def truck_facts(self, deal: dict) -> list[list[str]]:
        trucks = self.engine.trucks
        views = [trucks.view(deal, {"truck": t}) for t in trucks.loaded_in(deal["id"])] or [deal]
        out = []
        for key, label in (("carrierName", "Перевозчик"), ("truckNumber", "Машина"), ("driverName", "Водитель")):
            values = list(dict.fromkeys(str(v.get(key) or "").strip() for v in views if v.get(key)))
            if values:
                out.append([label, ", ".join(values)])
        return out

    def do_team(self, ctx: Context, ask: Ask) -> dict:
        blocks = []
        for deal_id in ask.deals[:3]:
            o = ctx.order(deal_id)
            assigned: dict[str, str] = {}
            for task_id, role in self.engine.store.db.execute("select id, role from task where deal_id=?", (deal_id,)):
                assigned[role] = task_person(self.engine, task_id, role)
            rows = [[assigned.get(key, r["person"]), r["name"]] for key, r in PROCESS["roles"].items()
                    if key not in ("manager", "samal")]
            if o["factory"]:
                rows.append(["Завод", o["factory"]])
            blocks += [{"t": "title", "no": o["no"], "name": o["name"], "deal_id": deal_id},
                       text(f"Заказом занимается менеджер **{o['manager']}**. Остальные по ролям:"),
                       {"t": "roles", "rows": rows}, hint(self.turn(ctx, o))]
        return reply(*blocks)

    def do_turn(self, ctx: Context, ask: Ask) -> dict:
        orders = self.selected(ctx, ask)
        rows = [{"deal_id": o["id"], "name": o["name"], "color": appdata.color_of(o["id"]),
                 "text": self.turn(ctx, o) or self.stage_text(o)} for o in orders[:12]]
        if not rows:
            return self.nothing(ctx) or reply(text("Сейчас нет заказов в работе."))
        return reply(text("Чей сейчас шаг:"), {"t": "turns", "rows": rows},
                     hint(f"Ещё {len(orders) - 12}: назовите проект.") if len(orders) > 12 else None)

    def my_errands(self, ctx: Context, kinds: tuple) -> list[dict]:
        marks = ",".join("?" * len(ctx.roles))
        return [e for e in self._rows(
            f"select * from bot_errand where to_role in ({marks}) and status='open' order by id", tuple(ctx.roles))
            if e["kind"] in kinds]

    def todo(self, ctx: Context) -> list[dict]:
        rows = [{"task_id": t["task_id"], "title": t["title"], "sub": f"{t['deal']} · {t['due']}", "hot": t["hot"]}
                for t in ctx.mine() if not ask_only_deal(ctx, t)]
        for e in self.my_errands(ctx, ("task", "ask", "where")):
            due = parse_day(e["due"])
            what = "Задача от" if e["kind"] == "task" else "Вопрос от"
            rows.append({"errand": e["id"], "title": e["text"], "hot": bool(due and due <= ctx.today),
                         "sub": f"{what} {person(e['from_role'], 'gen')}" + (f" · срок {day_short(due)}" if due else "")})
        return sorted(rows, key=lambda r: not r["hot"])

    def do_mine(self, ctx: Context, ask: Ask) -> dict:
        rows = self.todo(ctx)
        if ask.deals:
            rows = [r for r in rows if any(t["task_id"] == r.get("task_id") for t in ctx.mine() if t["deal_id"] in ask.deals)]
        if not rows:
            later = self.upcoming_steps(ctx, 60)
            if later:
                day, title, deal, _ = later[0]
                return reply(text(f"Сейчас от вас ничего не нужно. Ближайший шаг — {day_words(day)}: {title} ({deal})."))
            return reply(text("Сейчас от вас ничего не нужно. Новые задачи появятся, когда сделка дойдёт до вашего шага."))
        first = rows[0]
        button = ({"t": "button", "label": "Перейти к первой задаче", "task_id": first["task_id"]}
                  if first.get("task_id") else {"t": "button", "label": "Открыть «Сегодня»", "go": "today"})
        return reply(text(f"Сейчас за вами {count(len(rows), 'дело', 'дела', 'дел')}, по срочности. Остальное идёт без вас."),
                     {"t": "todo", "rows": rows[:10]},
                     hint(f"Ещё {len(rows) - 10} — на «Сегодня».") if len(rows) > 10 else None, button)

    def upcoming_steps(self, ctx: Context, days: int) -> list[tuple]:
        """(день, что сделать, проект, задача) — мои открытые шаги на столько дней вперёд."""
        out = []
        for deal_id, rows in ctx.open.items():
            deal = ctx.deals[deal_id]
            for row in rows:
                if row[4] not in ctx.roles or self.engine.trucks.hidden(row):
                    continue
                step = step_of(row) or {}
                task = ctx.tasks[row[0]]
                day = parse_day_time(task.get("dueAt"))
                if not self.engine.available(step, deal):
                    day = self.engine.available_on(step, deal)
                if day and (day - ctx.today).days < days:
                    out.append((max(day, ctx.today), clean_title(task.get("title")), short_name(deal.get("name")), row[0]))
        return sorted(out)

    def do_week(self, ctx: Context, ask: Ask) -> dict:
        rows = [{"date": day_short(d), "title": title, "sub": deal, "task_id": task_id}
                for d, title, deal, task_id in self.upcoming_steps(ctx, 7)]
        for e in self.my_errands(ctx, ("task",)):
            due = parse_day(e["due"])
            if due and (due - ctx.today).days < 7:
                rows.append({"date": day_short(max(due, ctx.today)), "title": e["text"],
                             "sub": f"Задача от {person(e['from_role'], 'gen')}"})
        if not rows:
            return reply(text("На этой неделе сроков по вашим шагам нет."), chips(["Что от меня нужно?"]))
        return reply(text("На этой неделе у вас:"), {"t": "dated", "rows": rows[:12]},
                     hint("Обо всём напомню заранее: в день шага придёт задача на «Сегодня» и уведомление."))

    def files_of(self, deal_id: str) -> list[dict]:
        latest: dict = {}
        for doc in self.engine.store.docs(deal_id):  # по порядку загрузки: у каждого вида остаётся последняя версия
            latest[doc["kind"] if doc["kind"] != "other" else doc["id"]] = doc
        return list(latest.values())

    @staticmethod
    def file_row(doc: dict) -> dict:
        who = person(doc["role"]) if doc.get("role") in PROCESS["roles"] else ""
        when = day_short(parse_day_time(doc.get("at")))
        return {"id": doc["id"], "name": doc["name"], "meta": " · ".join(filter(None, (who, when))),
                "kind": DOC_TYPES.get(doc["kind"], "") if doc["kind"] != "other" else ""}

    def do_docs(self, ctx: Context, ask: Ask) -> dict:
        if not ask.deals:
            ids = [i for i in ctx.deals if self.engine.store.docs(i)]
            if not ids:
                return reply(text("В ваших проектах пока нет документов."))
            if len(ids) > 1:
                return reply(text("По какому проекту показать документы?"),
                             chips([f"Какие документы есть по {short_name(ctx.deals[i].get('name'))}?" for i in ids[:8]]))
            ask.deals = ids
        blocks = []
        for deal_id in ask.deals[:4]:
            name = short_name(ctx.deals[deal_id].get("name"))
            files = [self.file_row(d) for d in self.files_of(deal_id)]
            if files:
                blocks += [text(f"Документы по {name} — {len(files)}:"), {"t": "files", "rows": files}]
            else:
                blocks.append(text(f"По {name} документов пока нет."))
        return reply(*blocks)

    def do_doc_find(self, ctx: Context, ask: Ask) -> dict:
        label, match = ask.extra["label"], ask.extra["match"]
        if not ask.deals:
            ids = [i for i in ctx.deals if self.engine.store.docs(i)] or list(ctx.deals)
            if len(ids) != 1:
                if not ids:
                    return self.nothing(ctx)
                return reply(text(f"По какому проекту искать {label}?"),
                             chips([f"Найди {label} по {short_name(ctx.deals[i].get('name'))}" for i in ids[:8]]))
            ask.deals = ids

        def fits(value: str) -> bool:
            words = norm(value).replace("_", " ")
            return any(re.search(rf"(?<![а-яa-z]){re.escape(m)}", words) for m in match)

        blocks = []
        for deal_id in ask.deals[:4]:
            name = short_name(ctx.deals[deal_id].get("name"))
            files = self.files_of(deal_id)
            # Сначала по виду документа в процессе, и только если такого нет — по названию файла.
            found = [d for d in files if d["kind"] != "other" and fits(DOC_TYPES.get(d["kind"], ""))] \
                or [d for d in files if fits(d["name"])]
            if found:
                best = max(found, key=lambda d: d["at"])
                blocks += [text(f"Нашёл {label} по {name}."),
                           hint(f"Просмотрел {count(len(files), 'документ', 'документа', 'документов')} проекта."),
                           {"t": "found", "file": self.file_row(best),
                            "image": bool(re.search(r"\.(png|jpe?g|webp|gif)$", best["name"], re.I))}]
                others = [self.file_row(d) for d in found if d["id"] != best["id"]]
                if others:
                    blocks += [hint("Ещё подходят:"), {"t": "files", "rows": others}]
                continue
            who = self.who_uploads(match)
            blocks.append(text(f"{sentence(label, '')} по {name} ещё не загружали." + (f" Его загружает {who}." if who else "")))
            if files:
                blocks.append(chips([f"Какие документы есть по {name}?"]))
        return reply(*blocks)

    @staticmethod
    def who_uploads(match: tuple) -> str:
        for step in STEP_CATALOG.values():
            for option in options_of(step):
                for kind in upload_kinds(option):
                    if any(m in norm(DOC_TYPES.get(kind, "")) for m in match) and step.get("role") in PROCESS["roles"]:
                        return person(step["role"])
        return ""

    def do_summary(self, ctx: Context, ask: Ask) -> dict:
        mentions = self.my_errands(ctx, ("mention",))
        todo = self.todo(ctx)
        rows = [{"title": f"Вас тегнул(а) {person(e['from_role'])}", "text": e["text"], "errand": e["id"]} for e in mentions]
        rows += [{"title": "За вами", "text": f"{r['title']} · {r['sub'].split(' · ')[0]}", "task_id": r.get("task_id"),
                  "errand": r.get("errand")} for r in todo[:ROWS]]
        who = ", ".join(person(r) for r in ctx.roles[:1])
        return reply(text(f"{who}, сводка по группам ваших проектов."),
                     {"t": "tiles", "items": [{"v": len(mentions), "l": "раз вас тегнули"},
                                              {"v": len(todo), "l": plural(len(todo), "дело за вами", "дела за вами", "дел за вами"),
                                               "tone": "warn" if todo else ""}]},
                     {"t": "summary", "rows": rows} if rows else hint("Сейчас от вас ничего не ждут."),
                     {"t": "button", "label": "Открыть уведомления", "go": "notif", "link": True})

    def do_projects(self, ctx: Context, ask: Ask) -> dict:
        orders = sorted(ctx.orders(("work", "sales")), key=lambda o: o["name"])
        if not orders:
            return self.nothing(ctx) or reply(text("Проектов в работе сейчас нет."), chips(["Закрытые заказы"]))
        n = len(self.todo(ctx))
        return reply({"t": "projects", "rows": [{"deal_id": o["id"], "name": o["name"], "stage": o["label"]} for o in orders]},
                     text(f"От вас сейчас — {count(n, 'дело', 'дела', 'дел')}, по срочности." if n else "От вас сейчас ничего не нужно."),
                     {"t": "button", "label": "К делам на сегодня", "go": "today"})

    def events(self, ctx: Context, kinds: tuple, limit: int) -> list[tuple]:
        marks = ",".join("?" * len(kinds))
        out = []
        for deal_id, at, kind, value in self.engine.store.db.execute(
                f"select deal_id, at, kind, text from event where kind in ({marks}) order by id desc limit 400", kinds):
            if deal_id in ctx.deals and (not ctx.scope or deal_id in ctx.scope):
                out.append((deal_id, at, kind, value))
                if len(out) >= limit:
                    break
        return out

    def do_news(self, ctx: Context, ask: Ask) -> dict:
        found = self.events(ctx, ("group", "stage", "problem"), 40)
        if ask.deals:
            found = [e for e in found if e[0] in ask.deals]
        rows = [{"deal_id": d, "name": short_name(ctx.deals[d].get("name")), "color": appdata.color_of(d), "at": stamp(at),
                 "text": value.removeprefix("В группу: ")} for d, at, _, value in found[:ROWS]]
        if not rows:
            return reply(text("В группах проектов пока тихо."))
        return reply(text("Последнее в группах проектов:"), {"t": "news", "rows": rows},
                     {"t": "button", "label": "Открыть ленту", "go": "notif"})

    def do_journal(self, ctx: Context, ask: Ask) -> dict:
        kinds = ("done", "stage", "manual", "problem")
        found = self.events(ctx, kinds, 400)
        if ask.deals:
            found = [e for e in found if e[0] in ask.deals]
        if not found:
            return reply(text("Действий по вашим проектам пока не было."))
        rows = [{"deal_id": d, "at": stamp(at), "title": value, "sub": short_name(ctx.deals[d].get("name"))}
                for d, at, _, value in found[:8]]
        return reply(text(f"Последние действия по вашим проектам ({len(found)} всего):"), {"t": "journal", "rows": rows})

    # --- заказы в CRM -----------------------------------------------------------
    def do_order(self, ctx: Context, ask: Ask) -> dict:
        wanted = ask.extra.get("number")
        ids = [i for i in ctx.deals if wanted and ctx.order(i)["no"].endswith("-" + wanted)] if wanted else ask.deals
        if not ids:
            return reply(text(f"Заказа ENX-{wanted} среди доступных вам нет." if wanted else "Назовите заказ или объект."),
                         chips(["Мои проекты", "Сколько заказов в работе?"]))
        blocks = []
        for deal_id in ids[:3]:
            o = ctx.order(deal_id)
            stages = [s for s in FUNNEL if self.engine.needed(o["deal"], s)]
            keys = [s["key"] for s in stages]
            row = self.row(o)
            waits = "; ".join(f"{person(r)}: {t[:1].lower() + t[1:]}" for r, t in o["waits"][:2])
            facts = [["Этап", o["label"]], ["Сейчас", waits or "—"],
                     ["Дверей", " · ".join(filter(None, (str(o["doors"] or "—"), f"{millions(o['sum'])} млн ₸" if o["sum"] else "")))],
                     ["Завод", o["factory"] or "—"], ["Менеджер", o["manager"]],
                     ["На объекте", day_words(o["delivery"]) or "—"]]
            blocks += [{"t": "order", "no": o["no"], "name": o["name"], "deal_id": deal_id, "pill": row["pill"],
                        "tone": row["tone"], "steps": len(keys),
                        "step": keys.index(o["stage"]) + 1 if o["stage"] in keys else 0, "label": o["label"],
                        "text": o["why"] or ("Идёт по плану, проблем нет." if o["state"] == "work" else self.stage_text(o)),
                        "facts": facts}]
            if task_id := ctx.my_task(deal_id):
                blocks.append({"t": "button", "label": "Перейти к задаче", "task_id": task_id})
        return reply(*blocks)

    @staticmethod
    def totals(orders: list[dict]) -> str:
        """«на 231,7 млн ₸ (594 двери)» — только то, что вписано в сделки."""
        total, doors = sum(o["sum"] for o in orders), sum(o["doors"] for o in orders)
        out = f"на {millions(total)} млн ₸" if total else ""
        if doors:
            out += f" ({count(doors, 'дверь', 'двери', 'дверей')})"
        return out.strip()

    @staticmethod
    def bad(orders: list[dict]) -> list[dict]:
        return [o for o in orders if o["risk"] in ("stop", "late")]

    def attention(self, orders: list[dict]) -> str:
        n = len(self.bad(orders))
        return f"Требуют внимания — {n}." if n else "Все идут по плану."

    @staticmethod
    def risk_tiles(orders: list[dict]) -> list[dict]:
        out = []
        for key, one, many, tone in (("stop", "стоит", "стоят", "bad"), ("late", "просрочен", "просрочены", "warn"),
                                     ("lag", "отстаёт", "отстают", "amber")):
            n = sum(o["risk"] == key for o in orders)
            out.append({"v": n, "l": one if n % 10 == 1 and n % 100 != 11 else many, "tone": tone})
        return out

    @staticmethod
    def bars(groups: list[tuple[str, int, str]]) -> dict:
        top = max((n for _, n, _ in groups), default=1) or 1
        return {"t": "bars", "rows": [{"label": label, "v": n, "w": round(n / top, 3), "sub": sub} for label, n, sub in groups]}

    def do_hot(self, ctx: Context, ask: Ask) -> dict:
        orders = ctx.orders()
        if ask.deals and ask.named:
            orders = [o for o in orders if o["id"] in ask.deals]
        only, every = ask.extra.get("only"), ask.extra.get("all")
        kinds = [only] if only else ["stop", "late", "lag"] if every else ["stop", "late"]
        rows = [o for o in orders if o["risk"] in kinds]
        n = {k: sum(o["risk"] == k for o in orders) for k in ("stop", "late", "lag")}
        if every:
            head = (f"Проблем: {len(rows)}. Стоит {n['stop']}, просрочено {n['late']}, отстаёт {n['lag']}."
                    if rows else "Проблем нет — все заказы идут по плану.")
        elif only:
            word = {"stop": ("стоит", "стоят"), "late": ("просрочен", "просрочены"), "lag": ("отстаёт", "отстают")}[only]
            head = f"{orders_word(len(rows))} {word[0] if len(rows) % 10 == 1 and len(rows) % 100 != 11 else word[1]}:" \
                if rows else "Таких заказов сейчас нет."
        elif rows:
            head = (f"Горит {orders_word(len(rows))} из {len(orders)} в работе: стоят — {n['stop']}, "
                    f"просрочены — {n['late']}." + (f" Ещё отстают — {n['lag']}." if n["lag"] else ""))
        else:
            head = f"Ничего не горит: {orders_word(len(orders))} в работе без остановок и просрочек."
        return reply(text(head), {"t": "tiles", "items": self.risk_tiles(orders)},
                     self.orders_block([self.row(o) for o in rows]), *([] if only else self.next_step(ctx)))

    def do_overview(self, ctx: Context, ask: Ask) -> dict:
        orders = ctx.orders()
        rest = {k: len(ctx.orders((k,))) for k in ("closed", "deferred", "cancelled", "sales")}
        ok = sum(o["risk"] == "ok" for o in orders)
        head = f"В CRM {orders_word(len(orders))} в работе {self.totals(orders)}".strip()
        head += f", ещё оплачено — {rest['closed']}, отложено — {rest['deferred']}, отменено — {rest['cancelled']}"
        head += f", в продажах — {rest['sales']}" if rest["sales"] else ""
        head += f". По плану идут {ok}."
        groups = []
        for stage in FUNNEL:
            at = [o for o in orders if o["stage"] == stage["key"]]
            if at:
                doors = sum(o["doors"] for o in at)
                groups.append((stage["label"], len(at), f"{doors} дв." if doors else ""))
        attention = [self.row(o) for o in orders if o["risk"] != "ok"]
        return reply(text(head),
                     {"t": "tiles", "items": [*self.risk_tiles(orders), {"v": ok, "l": "по плану", "tone": "ok"}]},
                     self.bars(groups) if groups else None,
                     {"t": "cap_line", "text": "Требуют внимания"} if attention else None,
                     self.orders_block(attention), *self.next_step(ctx))

    def do_manager_orders(self, ctx: Context, ask: Ask) -> dict:
        name = ask.extra["manager"]
        orders = [o for o in ctx.orders() if norm(o["manager"]) == norm(name)]
        whose = person("manager", "gen") if name == person("manager") else name
        if not orders:
            return reply(text(f"Активных заказов у {whose} среди доступных вам нет."))
        total = sum(o["sum"] for o in orders)
        return reply(text(f"У {whose} в работе {orders_word(len(orders))} {self.totals(orders)}. {self.attention(orders)}"),
                     {"t": "tiles", "items": [{"v": len(orders), "l": "в работе"},
                                              {"v": len(self.bad(orders)), "l": "требуют внимания",
                                               "tone": "bad" if self.bad(orders) else "ok"},
                                              {"v": millions(total) if total else "—", "l": "млн ₸"}]},
                     self.orders_block([self.row(o) for o in orders]))

    def grouped(self, ctx: Context, key) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for o in ctx.orders():
            out.setdefault(key(o), []).append(o)
        return out

    def do_managers(self, ctx: Context, ask: Ask) -> dict:
        groups = self.grouped(ctx, lambda o: o["manager"])
        if not groups:
            return reply(text("Заказов в работе сейчас нет."))
        rows = []
        for name, orders in sorted(groups.items(), key=lambda g: -len(g[1])):
            total, bad = sum(o["sum"] for o in orders), len(self.bad(orders))
            rows.append((name, len(orders), " · ".join(filter(None, (
                f"{millions(total)} млн ₸" if total else "", f"требуют внимания: {bad}" if bad else "")))))
        return reply(text("Заказы в работе по менеджерам:"), self.bars(rows))

    def do_factory_orders(self, ctx: Context, ask: Ask) -> dict:
        name = ask.extra["factory"]
        orders = [o for o in ctx.orders() if factory_key(o["factory"]) == factory_key(name)]
        if not orders:
            return reply(text(f"На заводе «{name}» сейчас нет заказов в работе."), chips(["Заказы по заводам"]))
        return reply(text(f"На заводе «{name}» {orders_word(len(orders))} в работе {self.totals(orders)}. {self.attention(orders)}"),
                     self.orders_block([self.row(o) for o in orders]))

    def do_factories(self, ctx: Context, ask: Ask) -> dict:
        groups = self.grouped(ctx, lambda o: factory_key(o["factory"]))
        rows = []
        for key, orders in sorted(groups.items(), key=lambda g: -len(g[1])):
            name = re.sub(r"^завод\s+", "", orders[0]["factory"], flags=re.I) or "Завод не указан"
            doors, bad = sum(o["doors"] for o in orders), len(self.bad(orders))
            rows.append((name, len(orders), count(doors, "дверь", "двери", "дверей") + (f" · требуют внимания: {bad}" if bad else "")))
        if not rows:
            return reply(text("Заказов в работе сейчас нет."))
        return reply(text("Заказы в работе по заводам:"), self.bars(rows))

    def do_stage_orders(self, ctx: Context, ask: Ask) -> dict:
        stage = STAGES[ask.extra["stage"]]
        orders = [o for o in ctx.orders(("work", "closed")) if o["stage"] == stage["key"]]
        if not orders:
            return reply(text(f"На этапе «{stage['label']}» сейчас нет заказов."), chips(["Сколько заказов в работе?"]))
        return reply(text(f"На этапе «{stage['label']}» {orders_word(len(orders))} {self.totals(orders)}".strip() + "."),
                     self.orders_block([self.row(o) for o in orders]))

    def paused(self, ctx: Context, state: str, one: str, many: str) -> dict:
        orders = ctx.orders((state,))
        if not orders:
            return reply(text(f"{many} заказов сейчас нет."))
        rows = []
        for o in orders:
            events = self.engine.store.db.execute(
                "select at, text from event where deal_id=? and kind in ('stage','manual','problem') order by id desc",
                (o["id"],)).fetchall()
            when = next(((at, t) for at, t in events if o["label"] in t), None)
            before = ""
            if when and (found := re.findall(r"«([^»]*)»", when[1].partition(" — ")[0])):
                before = found[0] if found[0] != o["label"] else ""
            _, _, reason = (when[1] if when else "").partition(" — ")
            line = f"{one} {day_words(parse_day_time(when[0]))}" if when else one
            rows.append(self.row(o, line + (f": {reason}" if reason else ""),
                                 (f"Была стадия «{before}» · " if before else "") + o["manager"]))
        return reply(text(f"{one}: {orders_word(len(orders))} {self.totals(orders)}".strip() + ". Они не считаются в работе."),
                     self.orders_block(rows))

    def do_deferred(self, ctx: Context, ask: Ask) -> dict:
        return self.paused(ctx, "deferred", "Отложено", "Отложенных")

    def do_cancelled(self, ctx: Context, ask: Ask) -> dict:
        return self.paused(ctx, "cancelled", "Отменено", "Отменённых")

    def do_money(self, ctx: Context, ask: Ask) -> dict:
        orders = ctx.orders()
        if not orders:
            return reply(text("Заказов в работе сейчас нет."))
        total, risk = sum(o["sum"] for o in orders), sum(o["sum"] for o in self.bad(orders))
        closed = sum(o["sum"] for o in ctx.orders(("closed",)))
        top = sorted((o for o in orders if o["sum"]), key=lambda o: -o["sum"])[:5]
        without = sum(not o["sum"] for o in orders)
        rows = [self.row(o, f"{millions(o['sum'])} млн ₸ · {count(o['doors'], 'дверь', 'двери', 'дверей')} · {RISK[o['risk']][0].lower()}")
                for o in top]
        return reply(text(f"В работе {orders_word(len(orders))} {self.totals(orders)}".strip() + (". Крупнейшие:" if top else ".")),
                     {"t": "tiles", "items": [{"v": millions(total), "l": "в работе, млн ₸"},
                                              {"v": millions(risk), "l": "под риском, млн ₸", "tone": "bad" if risk else ""},
                                              {"v": millions(closed), "l": "закрыто, млн ₸"}]},
                     self.orders_block(rows),
                     hint(f"Сумма договора не вписана в {count(without, 'заказе', 'заказах', 'заказах')} — они в сумму не вошли.")
                     if without else None)

    def do_analytics(self, ctx: Context, ask: Ask) -> dict:
        store = self.engine.store
        cycles = []
        closed = ctx.orders(("closed",))
        for o in closed:
            start, end = store.db.execute(
                "select min(at), max(at) from event where deal_id=? and kind in ('stage','manual')", (o["id"],)).fetchone()
            if start and end and start != end:
                cycles.append((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 86400)
        average = sum(cycles) / len(cycles) if cycles else None
        short = average is not None and average < 1
        if average is not None:
            average = round(average)
        span = "меньше дня" if short else count(average, 'день', 'дня', 'дней') if cycles else ""
        moves = tasks = problems = docs = 0
        for deal_id, kind, value in store.db.execute("select deal_id, kind, text from event"):
            if deal_id in ctx.deals:
                moves += kind == "stage" and "→" in value
                tasks += kind == "task"
                problems += kind == "problem"
        for deal_id in ctx.deals:
            docs += len(store.docs(deal_id))
        head = (f"Заказ идёт в среднем {span} (закрытых заказов — {len(cycles)}). "
                if average is not None else "Закрытых заказов пока нет, средний цикл посчитаю после первого. ")
        head += (f"По вашим проектам Entryx AI поставил {count(tasks, 'задачу', 'задачи', 'задач')} и сам перевёл этапы "
                 f"{count(moves, 'раз', 'раза', 'раз')}.")
        return reply(text(head), {"t": "tiles", "items": [
            {"v": "<1" if short else average if cycles else "—", "l": "дней цикл"}, {"v": len(closed), "l": "закрыто"},
            {"v": problems, "l": "проблем за всё время"}, {"v": docs, "l": "документов в проектах"}]})

    def do_people_load(self, ctx: Context, ask: Ask) -> dict:
        load: dict[str, int] = {}
        bad: dict[str, int] = {}
        waiting = 0
        for o in ctx.orders():
            roles = {r for r, _ in o["waits"]}
            waiting += bool(roles)
            for role in roles:
                load[role] = load.get(role, 0) + 1
                bad[role] = bad.get(role, 0) + (o["risk"] in ("stop", "late"))
        if not load:
            return reply(text("Сейчас никто не держит заказы."))
        ranked = sorted(load, key=lambda r: (-load[r], -bad[r]))
        head = (f"Сейчас {orders_word(waiting)} {'ждёт' if waiting == 1 else 'ждут'} действий людей. "
                f"Больше всего — у {person(ranked[0], 'gen')} ({load[ranked[0]]}).")
        return reply(text(head), self.bars([(person(r), load[r], f"из них проблемных: {bad[r]}" if bad[r]
                                            else PROCESS["roles"][r]["name"]) for r in ranked]))

    def do_upcoming(self, ctx: Context, ask: Ask) -> dict:
        orders = sorted((o for o in ctx.orders() if o["delivery"] and o["stage"] not in ARRIVED),
                        key=lambda o: o["delivery"])
        if not orders:
            return reply(text("Плановых дат доставки в заказах сейчас нет."), chips(["Сколько заказов в работе?"]))
        first = orders[0]
        rows = [self.row(o, f"На объекте {day_words(o['delivery'])} · {RISK[o['risk']][0].lower()}") for o in orders]
        late = first["delivery"] < ctx.today
        return reply(text((f"Раньше всех по плану — {first['name']}, {day_words(first['delivery'])}" +
                           (" (срок уже прошёл)" if late else "") + ". По порядку:")), self.orders_block(rows))

    def do_closed(self, ctx: Context, ask: Ask) -> dict:
        orders = ctx.orders(("closed",))
        if not orders:
            return reply(text("Закрытых заказов пока нет."))
        return reply(text(f"Закрыто {orders_word(len(orders))} {self.totals(orders)}".strip() + "."),
                     self.orders_block([self.row(o, "Оплачен") for o in orders]))

    # --- служебное -----------------------------------------------------------------
    def do_capabilities(self, ctx: Context, ask: Ask) -> dict:
        orders = ctx.orders() or [ctx.order(i) for i in ctx.deals]
        name = orders[0]["name"] if orders else "ЖК Атлант"
        factory = next((re.sub(r"^завод\s+", "", o["factory"], flags=re.I) for o in orders if o["factory"]), "Гладиум")
        numbered = next((o["no"] for o in orders if o["no"]), "")
        other = "Юлии" if "yulia" not in ctx.roles else "Руслана"
        tell = "Жене" if "zhenya" not in ctx.roles else "Данилу"
        tag, to = ("Мадину", "Мадине") if "madina" not in ctx.roles else ("Данила", "Данилу")
        manager = person("manager", "gen")
        groups = [
            ("Проекты и шаги", [
                ("Статус проекта", f"Статус {name}"), ("Где груз", "Где груз?"),
                ("Кто отвечает за проект", f"Кто отвечает за {name}?"), ("Чей сейчас шаг", "Чей сейчас шаг?"),
                ("Мои дела", "Что от меня нужно?"), ("Неделя", "Что на этой неделе?"),
                ("Документы: спрашивает проект", "Какие документы есть?"),
                ("Документы проекта", f"Какие документы есть по {name}?"),
                ("Найти один документ", f"Найди спецификацию по {name}"), ("Сводка по группам", "Сводка"),
                ("Мои проекты", "Мои проекты"), ("Что нового", "Что нового?")]),
            ("Поручения коллегам", [
                ("Спросить коллегу", f"Спроси у {other}, подписан ли договор?"),
                ("Передать сообщение", f"Скажи {tell}, что документы готовы"),
                ("Тегнуть в группе", f"Тегни {tag}, проверить счёт"),
                ("Поставить задачу", f"Поставь {to} задачу проверить счёт до пятницы"),
                ("Письмо заводу или заказчику", "Напиши заводу, что ждём отгрузку")]),
            ("Заказы в CRM", [
                ("Карточка заказа", f"Статус {numbered}" if numbered else f"Карточка заказа {name}"),
                ("Что горит и проблемы", "Что горит?"), ("Общая картина", "Сколько заказов в работе?"),
                ("Заказы менеджера", f"Заказы {manager}"), ("Сравнение менеджеров", "Заказы по менеджерам"),
                ("Заказы завода", f"Заказы завода {factory}"), ("Сравнение заводов", "Заказы по заводам"),
                ("Заказы на этапе", "Что на погрузке?"), ("Отложенные и отменённые", "Что отложено?"),
                ("Деньги", "На какую сумму заказы?"), ("Аналитика и вклад бота", "Сколько в среднем идёт заказ?"),
                ("Загрузка по людям", "Загрузка по людям"), ("Журнал действий", "Последние события"),
                ("Ближайшие поставки", "Ближайшие поставки"), ("Закрытые заказы", "Закрытые заказы")]),
        ]
        return reply(text("Вот что я умею. Нажмите на пример, и я отвечу:"),
                     {"t": "cap", "groups": [{"title": g, "items": [{"title": t, "ask": q} for t, q in items]}
                                             for g, items in groups]},
                     hint("Можно спрашивать своими словами: если правило не подойдёт, отвечу с помощью модели."))

    def do_hello(self, ctx: Context, ask: Ask) -> dict:
        return reply(text("Здравствуйте! Спросите про статус, задачи или документы — или поручите что-то коллеге."),
                     chips(SUGGEST))

    def do_thanks(self, ctx: Context, ask: Ask) -> dict:
        return reply(text("Пожалуйста! Если что — я здесь."), chips(SUGGEST))

    def unknown(self) -> dict:
        """Правило не подошло, а модели у роли нет — показываем подсказки."""
        return reply(text("Я понимаю вопросы о статусе, задачах, документах и о заказах в CRM (проблемы, суммы, "
                          "аналитика), умею передать вопрос коллеге. Например:"), chips(SUGGEST))

    # --- поручения коллегам ----------------------------------------------------------
    def project_for(self, ctx: Context, ask: Ask, role: str = "") -> str:
        """Проект поручения: названный или чата; иначе тот, где у коллеги (или у меня) сейчас задача."""
        if ask.deals:
            return ask.deals[0]
        if role:
            for deal_id, rows in ctx.open.items():
                if any(r[4] == role for r in rows):
                    return deal_id
        return ctx.mine()[0]["deal_id"] if ctx.mine() else ""

    def errand(self, ctx: Context, kind: str, to: str, deal_id: str, value: str, due: date | None = None,
               unique: bool = False) -> int:
        sender = next((r for r in ctx.roles), "")
        if unique:
            found = self._rows("select id from bot_errand where kind=? and to_role=? and deal_id=? and status='open'"
                               " and from_login=? and from_role=?", (kind, to, deal_id, ctx.login, sender))
            if found:
                return found[0]["id"]
        status = "sent" if kind == "tell" else "open"
        errand_id = self._write(
            "insert into bot_errand(kind, from_role, from_login, to_role, deal_id, text, due, at, status, reply, replied_at)"
            " values (?,?,?,?,?,?,?,?,?,'','')",
            (kind, sender, ctx.login, to, deal_id, value, due.isoformat() if due else "", now_iso(), status))
        self.notify(to, deal_id, f"{person(sender)}: {value}")
        return errand_id

    def notify(self, role: str, deal_id: str, value: str) -> None:
        """Запись в журнал: по ней уходит пуш-уведомление коллеге."""
        self.engine.store.log(deal_id, "errand", f"Для {person(role)}: {value}")

    @staticmethod
    def sent(role: str) -> dict:
        return {"t": "sent", "text": f"Отправлено {DATIVE[role]} · {datetime.now(BUSINESS_TZ):%H:%M}"}

    def about(self, ctx: Context, deal_id: str) -> str:
        return short_name(ctx.deals[deal_id].get("name")) if deal_id in ctx.deals else ""

    def do_ask(self, ctx: Context, ask: Ask) -> dict:
        deal_id = self.project_for(ctx, ask, ask.role)
        question = sentence(ask.text, "?")
        if not question:
            return reply(text(f"Что спросить у {person(ask.role, 'gen')}? Напишите, например: "
                              f"«Спроси у {person(ask.role, 'gen')}, подписан ли договор?»"))
        self.errand(ctx, "ask", ask.role, deal_id if ask.deals else "", question)
        about = f" по {self.about(ctx, deal_id)}" if ask.deals else ""
        return reply(text(f"Спросил {ACCUSATIVE[ask.role]}{about}: «{question}» Напишу, как ответит."), self.sent(ask.role))

    def do_tell(self, ctx: Context, ask: Ask) -> dict:
        message = sentence(ask.text, ".")
        self.errand(ctx, "tell", ask.role, ask.deals[0] if ask.deals else "", message)
        return reply(text(f"Передал {DATIVE[ask.role]}: «{message}»"), self.sent(ask.role))

    def do_mention(self, ctx: Context, ask: Ask) -> dict:
        deal_id = self.project_for(ctx, ask, ask.role)
        if not deal_id:
            return self.which(ctx, f"Тегни {ACCUSATIVE[ask.role]}, {ask.text or 'посмотреть проект'}")
        message = sentence(ask.text, ".") or "Посмотрите проект."
        name = person(ask.role)
        sender = person(ctx.roles[0], "gen")
        self.engine.store.log(deal_id, "group",
                              f"В группу: @{name}, {message[:1].lower() + message[1:]} (по просьбе {sender})")
        self.errand(ctx, "mention", ask.role, deal_id, message)
        return reply({"t": "mention", "to": name, "deal": self.about(ctx, deal_id), "text": message, "deal_id": deal_id},
                     self.sent(ask.role),
                     hint("Написал в группу от имени ассистента — люди пишут в группу только через меня."))

    def do_task(self, ctx: Context, ask: Ask) -> dict:
        if not ask.text:
            return reply(text(f"Что поручить {DATIVE[ask.role]} и к какому сроку? Напишите, например: "
                              f"«Поставь {DATIVE[ask.role]} задачу проверить счёт до пятницы»."))
        title = sentence(ask.text, "")
        deal_id = ask.deals[0] if ask.deals else ""
        self.errand(ctx, "task", ask.role, deal_id, title, due=ask.due)
        when = f", срок — {day_words(ask.due)}" if ask.due else ""
        return reply({"t": "taskcard", "deal": self.about(ctx, deal_id), "title": title, "to": person(ask.role),
                      "due": day_words(ask.due)},
                     text(f"Поставил. У {person(ask.role, 'gen')} задача появится на «Сегодня» и в уведомлениях{when}."))

    def do_taskdraft(self, ctx: Context, ask: Ask) -> dict:
        """«Создай задачу…»: карточка с текстом, сроком, людьми и вложением. Задача уходит по кнопке «Сохранить»."""
        mine = ctx.roles[0]
        chosen = list(dict.fromkeys([*ask.extra.get("roles", []), *([mine] if ask.extra.get("self") else [])]))
        people = [{"role": r, "name": person(r) if r != mine else f"Себе · {person(r)}"} for r in DATIVE if r in PROCESS["roles"]]
        deal_id = ask.deals[0] if ask.deals else ""
        return reply(text("Создаю задачу. Проверьте карточку: можно поправить текст и срок, выбрать людей, "
                          "приложить файл и сохранить."),
                     {"t": "taskdraft", "id": secrets.token_hex(4), "text": sentence(ask.text, ""),
                      "due": ask.due.isoformat() if ask.due else "", "roles": chosen, "people": people,
                      "deal_id": deal_id, "deal": self.about(ctx, deal_id)})

    def create_tasks(self, agent: str, login: str, value: str, due: str, roles: list, deal_id: str = "",
                     file: tuple[str, str] | None = None) -> dict:
        """Сохранение карточки: по одному поручению каждому выбранному человеку (себе — тоже)."""
        ctx = Context(self, agent, login, "")
        if not ctx.roles:
            raise LookupError("Нет доступа.")
        value = sentence(" ".join(str(value or "").split())[:1000], "")
        if not value:
            raise ValueError("Напишите, что нужно сделать.")
        chosen = [r for r in dict.fromkeys(str(x) for x in roles) if r in DATIVE and r in PROCESS["roles"]]
        if not chosen:
            raise ValueError("Выберите хотя бы одного человека.")
        day = parse_day(due) if due else None
        if due and not day:
            raise ValueError("Срок указан неверно.")
        if deal_id and deal_id not in ctx.deals:
            deal_id = ""
        ids = []
        for role in chosen:
            errand_id = self.errand(ctx, "task", role, deal_id, value, due=day)
            if file:
                self._write("update bot_errand set file_name=?, file_path=? where id=?", (file[0], file[1], errand_id))
            ids.append(errand_id)
        return {"ids": ids, "count": len(ids), "people": [DATIVE[r] for r in chosen]}

    def errand_file(self, agent: str, login: str, errand_id: int) -> tuple[str, str]:
        found = self._rows("select * from bot_errand where id=?", (errand_id,))
        if not found or not found[0]["file_path"]:
            raise LookupError("Файл не найден.")
        e = found[0]
        if e["to_role"] not in self.views.roles(agent) and e["from_login"] != login:
            raise LookupError("Файл не найден.")
        return e["file_path"], e["file_name"]

    # --- письмо наружу ------------------------------------------------------------
    def do_letter(self, ctx: Context, ask: Ask) -> dict:
        to_factory = ask.extra["to"] == "factory"
        deal_id = self.project_for(ctx, ask)
        if not deal_id:
            if not ctx.deals:
                return self.nothing(ctx)
            who = "заводу" if to_factory else "заказчику"
            return self.which(ctx, f"Напиши {who}, {ask.text or 'есть вопрос'}")
        o = ctx.order(deal_id)
        factory = re.sub(r"^завод\s+", "", o["factory"], flags=re.I)
        recipient = (f"Завод {factory}".strip() if to_factory
                     else o["deal"].get("customerCompany") or f"Заказчик {o['name']}")
        email = str(o["deal"].get("factoryEmail") or "").strip() if to_factory else ""
        message = sentence(ask.text, ".") or f"Пишем по {o['name']}."
        sender = person(ctx.roles[0])
        body = f"Добрый день! {message}\nПишем по заказу {o['name']}.\n\nС уважением, {sender}, ENTRYX."
        subject = f"ENTRYX: {o['name']}"
        letter_id = self._write(
            "insert into bot_letter(login, role, deal_id, recipient, email, subject, body, at, sent_at)"
            " values (?,?,?,?,?,?,?,?,'')",
            (ctx.login, ctx.roles[0], deal_id, recipient, email, subject, body, now_iso()))
        return reply({"t": "letter", "id": letter_id, "to": recipient, "email": email, "deal": o["name"],
                      "subject": subject, "body": body, "sent": False})

    def letter(self, letter_id: int) -> dict | None:
        found = self._rows("select * from bot_letter where id=?", (letter_id,))
        return found[0] if found else None

    def send_letter(self, login: str, letter_id: int, email: str, body: str) -> dict:
        """Отправка черновика по кнопке человека. Повторное нажатие письмо второй раз не шлёт."""
        letter = self.letter(letter_id)
        if not letter or letter["login"] != login or not can_see_deal(self.engine, letter["deal_id"]):
            raise LookupError("Черновик не найден.")
        if letter["sent_at"]:
            raise ValueError("Это письмо уже отправлено.")
        email, body = (email or letter["email"]).strip(), (body or letter["body"]).strip()
        found = addresses(email)
        if not found or not all(ADDRESS.match(a) for a in found):
            raise ValueError("Впишите почту получателя: адрес вида zakaz@zavod.kz.")
        if not self.engine.mailer:
            raise ValueError("Почта бота не подключена: скопируйте текст и отправьте сами.")
        self.engine.mailer.send(email, letter["subject"], body, [])
        self._write("update bot_letter set sent_at=?, email=?, body=? where id=?", (now_iso(), email, body, letter_id))
        self.engine.store.log(letter["deal_id"], "info",
                              f"{person(letter['role'])}: письмо «{letter['recipient']}» отправлено на {email}")
        return {"sent": True, "email": email}

    # --- что пришло мне -------------------------------------------------------------
    def inbox(self, agent: str, login: str) -> list[dict]:
        """Поручения мне и ответы на мои — за две недели, плюс всё ещё открытое. Старые сверху."""
        roles = self.views.roles(agent)
        if not roles:
            return []
        marks = ",".join("?" * len(roles))
        since = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat(timespec="seconds")
        names: dict = {}

        def deal_name(deal_id: str) -> str:
            if deal_id and deal_id not in names:
                names[deal_id] = short_name((self.crm.get("opportunities", deal_id) or {}).get("name"))
            return names.get(deal_id, "")

        out = []
        for e in self._rows(f"select * from bot_errand where to_role in ({marks}) and (status='open' or at>=?)",
                            (*roles, since)):
            due = parse_day(e["due"])
            out.append({"id": e["id"], "kind": e["kind"], "mine": False, "from": person(e["from_role"]),
                        "text": e["text"], "deal": deal_name(e["deal_id"]), "due": day_words(due),
                        "open": e["status"] == "open", "reply": e["reply"], "at": e["replied_at"] or e["at"],
                        "file": e["file_name"] if e.get("file_path") else ""})
        for e in self._rows(f"select * from bot_errand where from_role in ({marks}) and from_login=?"
                            " and replied_at!='' and replied_at>=?", (*roles, login, since)):
            out.append({"id": e["id"], "kind": e["kind"], "mine": True, "from": person(e["to_role"]),
                        "text": e["text"], "deal": deal_name(e["deal_id"]), "due": "", "open": False,
                        "reply": e["reply"], "at": e["replied_at"]})
        return sorted(out, key=lambda x: x["at"])

    def reply_errand(self, agent: str, errand_id: int, value: str) -> dict:
        """Ответ на вопрос, «Готово» по задаче или «Понятно» на упоминание."""
        found = self._rows("select * from bot_errand where id=?", (errand_id,))
        if not found or found[0]["to_role"] not in self.views.roles(agent):
            raise LookupError("Поручение не найдено.")
        e = found[0]
        if e["status"] != "open":
            raise ValueError("На это уже ответили.")
        value = (value or "").strip()
        if e["kind"] in ("ask", "where") and not value:
            raise ValueError("Напишите ответ.")
        if e["kind"] == "mention":
            self._write("update bot_errand set status='done' where id=?", (errand_id,))
            return {"done": True}
        value = value or "Сделано."
        self._write("update bot_errand set status='done', reply=?, replied_at=? where id=?", (value, now_iso(), errand_id))
        self.notify(e["from_role"], e["deal_id"], f"{person(e['to_role'])} отвечает: {value}")
        return {"done": True}


def ask_only_deal(ctx: Context, task: dict) -> bool:
    """Задачи отложенных и отменённых сделок в список дел не попадают."""
    return ctx.deals[task["deal_id"]].get("stage") in SERVICE_STAGES
