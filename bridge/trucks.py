"""Фуры: в одной фуре едут несколько заказов одного завода, большой заказ — в нескольких фурах.

Юля подаёт заявку на логистику с числом фур, заполняет состав каждой, Руслан находит машины.
У каждой фуры своя дорожка задач внутри обычного процесса: задача фуры — это обычная задача сделки,
в шаге которой записан номер фуры (`truck`). Поэтому этап сделки сам считается по самой отстающей фуре.

- Шаги фуры (`truck.shared` в stages.yaml) человек делает один раз: копии задачи есть у каждого заказа фуры,
  видна одна, а ответ, файлы и поля повторяются в остальных.
- Шаги заказа в фуре (`truck.cargo`: сканы завода, СНТ, приёмка и разгрузка) у каждого заказа свои.
- Дорожка фуры идёт вперёд сама, даже если сделка ещё ждёт вторую фуру на прежнем этапе.
- Выезжает фура, только когда все её заказы готовы.

Фура может прийти из заявки «ЛГ-NNN» (bridge/logistics_request.py): тип машины и несколько заводов,
состав готов сразу, задачи «Заполнить фуру» нет, после отправки состав и порядок не меняются.

Пока состав не готов, задачи фуры лежат на сделке, по которой подали заявку.
Сделки без фур (начатые раньше) идут по-старому.
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timezone

from deal_names import short_name
from payments import factory_key

log = logging.getLogger("entryx.trucks")

CAPACITY = 100  # дверей в фуру, пока нет таблицы по типам дверей; у конкретной фуры число можно поменять
COMPOSE_STEP = "3/6"
REQUEST_STEP = "3/1"
MACHINE_STEP = "3/2"
LETTER_STEP = "5/1"
CUSTOMER_STEP = "6.1/1"  # счёт заказчику — с выездом первой фуры заказа
SNT_STEPS = ("7/1", "7/3")  # Нацкаталог и СНТ: без них фура не выезжает
DEPARTURE_STAGE = "POGRUZKA"
TRANSIT_STAGE = "V_PUTI"
# Когда заказ ещё можно положить в фуру: завод известен, а погрузка не началась.
JOINABLE = ("SVERKA", "PODPIS", "AVANS_ZAVOD", "IZGOTOVLENIE", "PODGOTOVKA")
VEHICLES = {"fura": "Фура 20 т, тент", "gazelle": "Газель до 2 т"}
# Поля завода: когда заводов в заявке несколько, у каждого свои. Поле сделки → ключ в данных заявки.
FACTORY_FIELDS = {"factoryEmail": "email", "pickupAddress": "address", "factoryContact": "contact"}
# Что записано в самой фуре и повторяется в сделках (две фуры — два значения через «/»).
TRUCK_FIELDS = ("carrierName", "driverName", "driverPhone", "truckNumber")


def number(value) -> float:
    try:
        result = float(str(value or "").replace(" ", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return 0.0
    return result if math.isfinite(result) else 0.0


def plain(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:.2f}"


class Trucks:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.store = engine.store
        with self.store.lock:
            self.store.db.executescript(
                "create table if not exists truck(id text primary key, home text not null, no integer not null,"
                " factory text, load_date text, capacity integer not null, composed integer not null default 0,"
                " data text not null default '{}', at text);"
                "create table if not exists cargo(truck_id text not null, deal_id text not null, doors integer not null,"
                " pos integer not null, ready text, primary key(truck_id, deal_id));")
            self.store.db.commit()

    @property
    def crm(self):
        return self.engine.crm

    def _write(self, query: str, args: tuple = ()) -> None:
        with self.store.lock:
            self.store.db.execute(query, args)
            self.store.db.commit()

    # --- что лежит в базе ------------------------------------------------------
    def get(self, truck_id: str | None) -> dict | None:
        row = self.store.db.execute(
            "select id, home, no, factory, load_date, capacity, composed, data from truck where id=?",
            (truck_id,)).fetchone()
        if not row:
            return None
        truck = dict(zip(("id", "home", "no", "factory", "load_date", "capacity", "composed", "data"), row))
        truck["data"] = json.loads(truck["data"] or "{}")
        return truck

    def cargo(self, truck_id: str) -> list[dict]:
        """Заказы фуры в порядке выгрузки: первый выгружается первым."""
        return [dict(zip(("deal_id", "doors", "pos", "ready"), row)) for row in self.store.db.execute(
            "select deal_id, doors, pos, ready from cargo where truck_id=? order by pos", (truck_id,))]

    def _set_data(self, truck_id: str, changes: dict) -> None:
        data = {**self.get(truck_id)["data"], **changes}
        self._write("update truck set data=? where id=?", (json.dumps(data, ensure_ascii=False), truck_id))

    def deal(self, deal_id: str) -> dict:
        return self.crm.get("opportunities", deal_id) or {}

    def active(self, deal_id: str) -> bool:
        """Сделка есть в CRM и не отложена и не отменена."""
        from engine import STAGES
        deal = self.deal(deal_id)
        return bool(deal.get("id")) and not STAGES.get(deal.get("stage"), {}).get("service")

    def holders(self, truck_id: str) -> list[str]:
        """У кого лежат задачи фуры: состав готов — у всех заказов фуры, иначе у сделки с заявкой."""
        truck = self.get(truck_id)
        if not truck:
            return []
        if not truck["composed"]:
            return [truck["home"]]
        return [c["deal_id"] for c in self.cargo(truck_id) if self.active(c["deal_id"])]

    def of_deal(self, deal_id: str) -> list[str]:
        """Фуры, задачи которых ведёт эта сделка."""
        rows = self.store.db.execute(
            "select id from truck where (composed=0 and home=?) or (composed=1 and id in"
            " (select truck_id from cargo where deal_id=?)) order by no, at", (deal_id, deal_id)).fetchall()
        return [r[0] for r in rows]

    def loaded_in(self, deal_id: str) -> list[str]:
        """Фуры, в составе которых лежит этот заказ (в том числе ещё не готовые)."""
        rows = self.store.db.execute(
            "select t.id from truck t join cargo c on c.truck_id=t.id where c.deal_id=? order by t.no, t.at",
            (deal_id,)).fetchall()
        return [r[0] for r in rows]

    def left(self, deal: dict) -> int | None:
        """Сколько дверей заказа ещё не разложено по фурам. None — число дверей в сделке не указано."""
        total = int(number(deal.get("doorsCount")))
        if not total:
            return None
        used = self.store.db.execute("select coalesce(sum(doors), 0) from cargo where deal_id=?", (deal["id"],)).fetchone()[0]
        return max(total - used, 0)

    def shares_truck(self, deal_id: str) -> bool:
        """Едет ли заказ в одной фуре с чужими."""
        return any(len(self.cargo(t)) > 1 for t in self.loaded_in(deal_id))

    def money_options(self, deal_id: str) -> None:
        """У открытой развилки «нет денег» в общей фуре другие кнопки: везём или убираем заказ из фуры."""
        opts = "money_decide_truck" if self.shares_truck(deal_id) else "money_decide"
        for task_id, spec in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("branch") == "money_decide" and step.get("opts") != opts:
                self._write("update task set spec=? where id=?",
                            (json.dumps({**step, "opts": opts}, ensure_ascii=False), task_id))

    def own_docs(self, deal_id: str, docs: list[dict], truck_id: str | None) -> list[dict]:
        """Без документов других фур этой сделки (доверенность на другого водителя)."""
        if not truck_id:
            return docs
        foreign = {r["id"] for r in self.rows(deal_id) if r["step"]["truck"] != truck_id}
        return [d for d in docs if d["task_id"] not in foreign]

    def request_no(self, truck_id: str | None) -> str:
        """Номер заявки «ЛГ-NNN», если фура создана заявкой на несколько заказов."""
        truck = self.get(truck_id)
        return truck["data"].get("request", "") if truck else ""

    def label(self, truck: dict) -> str:
        return f"Заявка {truck['data']['request']}" if truck["data"].get("request") else f"Фура {truck['no']}"

    def request_rows(self, truck_id: str) -> list[dict]:
        """Заявка так, как её получает Руслан: машина, дата, погрузка и разгрузка по порядку."""
        data = self.get(truck_id)["data"]
        cargo = self.cargo(truck_id)
        names = {c["deal_id"]: self.base_name(self.deal(c["deal_id"])) for c in cargo}
        loading = "\n".join(
            f"{i}. {point['factory']} — "
            + ", ".join(f"{names.get(r['deal'], 'заказ убран')} {r['doors']}" for r in point["rows"])
            for i, point in enumerate(data["points"], 1))
        address = {s["deal"]: s["address"] or s["gis"] for s in data["stops"]}
        unload = "\n".join(f"{i}. {names[c['deal_id']]}, {c['doors']} дв. — {address.get(c['deal_id'], '')}"
                           for i, c in enumerate(cargo, 1))
        day = self.get(truck_id)["load_date"]
        rows = [("Заявка", data["request"]), ("Машина", VEHICLES[data["vehicle"]]),
                ("Дата погрузки", ".".join(reversed(day.split("-")))), ("Погрузка по заводам", loading),
                ("Разгрузка по порядку", unload),
                ("Всего", f"{sum(c['doors'] for c in cargo)} дверей")]
        return [{"label": label, "value": value, "link": False} for label, value in rows]

    # --- заводы заявки ---------------------------------------------------------
    def factories(self, truck_id: str | None) -> list[dict]:
        """Заводы заявки по порядку объезда: название, заказы и то, что про завод уже известно."""
        truck = self.get(truck_id)
        if not truck or not truck["data"].get("request"):
            return []
        saved = truck["data"].get("factories") or {}
        inside = {c["deal_id"] for c in self.cargo(truck_id)}
        out = []
        for point in truck["data"]["points"]:
            rows = [r for r in point["rows"] if r["deal"] in inside]
            if not rows:
                continue
            deals = [self.deal(r["deal"]) for r in rows]
            # В сделке записаны почта и адрес её поставщика: другому заводу, где она тоже грузится, они не подходят.
            own = [d for d in deals if self._supplies(point["factory"], d)]
            known = {}
            # Адрес завода могли сохранить под другим написанием его названия.
            for name in [*(d.get("factory") for d in own), point["factory"]]:
                known.update(self.store.factory_contact(name or ""))
            known.update({k: d[k] for d in own for k in FACTORY_FIELDS if d.get(k)})
            info = {short: saved.get(point["factory"], {}).get(short) or str(known.get(key) or "")
                    for key, short in FACTORY_FIELDS.items()}
            out.append({"factory": point["factory"], "rows": rows, "deals": deals, **info})
        return out

    @staticmethod
    def _supplies(factory: str, deal: dict) -> bool:
        return not deal.get("factory") or factory_key(deal["factory"]) == factory_key(factory)

    def many(self, truck_id: str | None) -> list[dict]:
        """Заводы заявки, только если их несколько: тогда у каждого свои поля и письма."""
        found = self.factories(truck_id)
        return found if len(found) > 1 else []

    def _record_factories(self, truck_id: str, fields: dict) -> dict[str, dict]:
        """Почта, адрес и контакт каждого завода из карточки. Возвращает, что записать в сделки."""
        factories = self.many(truck_id)
        saved = dict(self.get(truck_id)["data"].get("factories") or {})
        out: dict[str, dict] = {}
        for i, factory in enumerate(factories):
            info = {short: str(fields.get(f"{key}:{i}", factory[short]) or "").strip()
                    for key, short in FACTORY_FIELDS.items()}
            saved[factory["factory"]] = info
            values = {key: info[short] for key, short in FACTORY_FIELDS.items() if info[short]}
            for row, deal in zip(factory["rows"], factory["deals"]):
                if self._supplies(factory["factory"], deal):
                    out.setdefault(row["deal"], {}).update(values)
            if info["address"] or info["contact"]:
                from core_context import identity
                self.store.save_factory_contact(factory["factory"], info["address"], info["contact"],
                                                identity.get() or "")
        self._set_data(truck_id, {"factories": saved})
        return out

    def driver_message(self, truck_id: str) -> str:
        """Водителю: куда и в каком порядке ехать на погрузку."""
        lines = ["Здравствуйте! Завтра погрузка на нескольких заводах, на первом нужно быть в 8:00. По порядку:"]
        for i, f in enumerate(self.factories(truck_id), 1):
            lines.append(f"{i}. {f['factory']}. Адрес: {f['address'] or 'уточню'}. Встречает: {f['contact'] or 'уточню'}.")
        return "\n".join(lines)

    def factory_letters(self, truck_id: str) -> list[dict]:
        """Письмо каждому заводу: только его груз, в том порядке, в котором грузить."""
        truck = self.get(truck_id)
        factories = self.factories(truck_id)
        day = ".".join(reversed(truck["load_date"].split("-")))
        out, loaded = [], 0
        for number_, factory in enumerate(factories, 1):
            stop = f", вы {number_}-я точка погрузки из {len(factories)}" if len(factories) > 1 else ""
            lines = [f"Здравствуйте! Заявка {truck['data']['request']}, погрузка {day}{stop}.", "Грузить в таком порядке:"]
            for i, (row, deal) in enumerate(zip(factory["rows"], factory["deals"]), 1):
                details = [f"заказ {deal['orderNumber']}" if deal.get("orderNumber") else "",
                           f"счёт №{deal['invoiceNumber']}" if deal.get("invoiceNumber") else "",
                           f"менеджер {self.manager(deal)}" if self.manager(deal) else "",
                           f"маркировка «{self.base_name(deal)}»"]
                place = "В голову" if not loaded else "Затем"
                loaded += 1
                lines.append(f"{i}. {place}: {self.base_name(deal)}, {row['doors']} дверей"
                             f" ({', '.join(d for d in details if d)}).")
            lines.append(f"{len(factory['rows']) + 1}. Фурнитуру положить после дверей, каждую коробку"
                         " подписать номером заказа.")
            out.append({**factory, "text": "\n".join(lines)})
        return out

    # --- задачи фуры -----------------------------------------------------------
    @staticmethod
    def _lists() -> tuple[list[str], list[str]]:
        from engine import PROCESS
        rules = PROCESS.get("truck") or {}
        return rules.get("shared", []), rules.get("cargo", [])

    def is_lane(self, step: dict) -> bool:
        shared, cargo = self._lists()
        return not step.get("branch") and step.get("id") in shared + cargo

    def shared(self, step: dict | None) -> bool:
        step = step or {}
        return bool(step.get("truck")) and not step.get("branch") and step.get("id") in self._lists()[0]

    def rows(self, deal_id: str, truck_id: str | None = None) -> list[dict]:
        """Задачи сделки по фурам (или по одной фуре): открытые и закрытые."""
        out = []
        for task_id, stage, wave, blocking, spec, done in self.store.db.execute(
                "select id, stage, wave, blocking, spec, done from task where deal_id=? order by rowid", (deal_id,)):
            step = json.loads(spec or "{}")
            if step.get("truck") and (truck_id is None or step["truck"] == truck_id):
                out.append({"id": task_id, "stage": stage, "wave": wave, "blocking": blocking, "step": step, "done": done})
        return out

    def has(self, deal_id: str, step_id: str, truck_id: str | None) -> bool:
        for (spec,) in self.store.db.execute("select spec from task where deal_id=?", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == step_id and step.get("truck") == truck_id and not step.get("branch"):
                return True
        return False

    def open_task(self, deal_id: str, step_id: str, truck_id: str) -> str | None:
        found = [r["id"] for r in self.rows(deal_id, truck_id)
                 if not r["done"] and r["step"].get("id") == step_id and not r["step"].get("branch")]
        return found[-1] if found else None

    def done(self, truck_id: str, step_id: str) -> bool:
        return any(r["done"] == 1 and r["step"].get("id") == step_id and not r["step"].get("branch")
                   for d in self.holders(truck_id) for r in self.rows(d, truck_id))

    def expand(self, deal: dict, steps: list[dict]) -> list[dict]:
        """Шаги волны для сделки: шаг фуры — по задаче на каждую фуру, без повторов уже созданных."""
        trucks = self.of_deal(deal["id"])
        out = []
        for step in steps:
            if self.is_lane(step):
                if trucks:
                    out += [{**step, "truck": t} for t in trucks if not self.has(deal["id"], step["id"], t)
                        and not (step["id"] == COMPOSE_STEP and self.request_no(t))]
                elif step["id"] != COMPOSE_STEP:  # сделка без фур: как раньше
                    out.append(step)
            elif step.get("id") == REQUEST_STEP and (trucks or self.loaded_in(deal["id"])):
                continue  # заказ уже в фуре: своя заявка не нужна
            elif step.get("id") == CUSTOMER_STEP and trucks and self.has(deal["id"], CUSTOMER_STEP, None):
                continue  # счёт уже выставляют: задача открылась с выездом первой фуры
            else:
                out.append(step)
        return out

    def siblings(self, task_id: str) -> list[str]:
        """Открытые копии того же шага фуры у других заказов."""
        from engine import step_of
        row = self.store.task_row(task_id)
        step = step_of(row) if row else None
        if not self.shared(step):
            return []
        found = [self.open_task(d, step["id"], step["truck"]) for d in self.holders(step["truck"]) if d != row[1]]
        return [t for t in found if t]

    def hidden(self, row: tuple) -> bool:
        """Копию шага фуры людям не показываем: отвечают в одной карточке — первого по выгрузке заказа."""
        from engine import step_of
        step = step_of(row)
        if not self.shared(step):
            return False
        for deal_id in self.holders(step["truck"]):
            if self.open_task(deal_id, step["id"], step["truck"]):
                return deal_id != row[1]
        return False

    # --- движение по дорожке -----------------------------------------------------
    @staticmethod
    def _order() -> list[str]:
        from engine import PROCESS
        return [s["key"] for s in PROCESS["stages"]]

    def positions(self) -> list[tuple[str, int, list[dict]]]:
        """Где в процессе начинаются шаги фуры: (этап, волна, шаги)."""
        from engine import PROCESS
        out = []
        for stage in PROCESS["stages"]:
            for wave, steps in enumerate(stage.get("waves", [])):
                if found := [s for s in steps if self.is_lane(s)]:
                    out.append((stage["key"], wave, found))
        return out

    def ready_to_leave(self, deal_id: str, truck_id: str) -> bool:
        """Заказ готов уехать этой фурой: всё на погрузке сделано, проверки документов и СНТ тоже."""
        from engine import STAGES
        order = self._order()
        departure = order.index(DEPARTURE_STAGE)
        rows = self.rows(deal_id, truck_id)
        if any(order.index(r["stage"]) > departure for r in rows):
            return True
        if not any(r["stage"] == DEPARTURE_STAGE for r in rows):
            stage = self.deal(deal_id).get("stage")
            return stage in order and order.index(stage) > departure  # перевели в CRM вручную
        required = {*STAGES[DEPARTURE_STAGE].get("require_before_departure", []), *SNT_STEPS}
        return not any(not r["done"] and (r["blocking"] or r["step"].get("id") in required) for r in rows)

    def departure_wait(self, deal_id: str) -> str:
        """Почему сделке рано уходить с погрузки: какая-то из её фур ещё не готова."""
        for truck_id in self.of_deal(deal_id):
            waiting = [d for d in self.holders(truck_id) if not self.ready_to_leave(d, truck_id)]
            if waiting:
                names = ", ".join(f"«{self.name(self.deal(d))}»" for d in waiting)
                return (f"Фура {self.get(truck_id)['no']} ещё не готова к выезду: ждём {names} "
                        "(погрузка, проверки документов и СНТ)")
        return ""

    def advance(self, truck_id: str) -> None:
        """Все задачи фуры на текущем шаге закрыты — открываем следующий, не дожидаясь этапа сделки."""
        from engine import STAGES
        if not self.get(truck_id):
            return
        order = self._order()
        positions = self.positions()
        for deal_id in self.holders(truck_id):
            deal = self.deal(deal_id)
            if not deal.get("id") or STAGES.get(deal.get("stage"), {}).get("service"):
                continue
            rows = self.rows(deal_id, truck_id)
            if not rows or any(not r["done"] and r["blocking"] for r in rows):
                continue
            reached = max((order.index(r["stage"]), r["wave"]) for r in rows)
            following = next((p for p in positions if (order.index(p[0]), p[1]) > reached), None)
            if not following:
                continue
            stage_key, wave, steps = following
            departing = order.index(stage_key) > order.index(DEPARTURE_STAGE) >= reached[0]
            if departing and not all(self.ready_to_leave(d, truck_id) for d in self.holders(truck_id)):
                continue
            new = [{**s, "truck": truck_id} for s in steps
                   if self.engine.needed(deal, s) and not self.has(deal_id, s["id"], truck_id)]
            if new:
                self.engine.create_tasks(deal, STAGES[stage_key], wave, new)
            if stage_key == TRANSIT_STAGE and not self.has(deal_id, CUSTOMER_STEP, None):
                self._customer_invoice(deal)
        for deal_id in self.holders(truck_id):  # сделка ждала эту фуру на погрузке
            known, _, held = self.store.deal(deal_id)
            if known == DEPARTURE_STAGE and held and (deal := self.deal(deal_id)).get("stage") == known:
                self.engine.try_advance(deal, known)

    def _customer_invoice(self, deal: dict) -> None:
        from engine import STAGES
        for wave, steps in enumerate(STAGES[TRANSIT_STAGE]["waves"]):
            for step in steps:
                if step.get("id") == CUSTOMER_STEP:
                    self.engine.create_tasks(deal, STAGES[TRANSIT_STAGE], wave, [{**step, "early": True}])

    # --- заявка и состав -----------------------------------------------------
    def request(self, deal: dict, count: int) -> None:
        """Юля отправила заявку на логистику: создаём столько фур, сколько заказано."""
        if self.of_deal(deal["id"]) or self.loaded_in(deal["id"]):
            return
        ids = [self._new_truck(deal) for _ in range(count)]
        if count == 1:  # один заказ в одной фуре: состав уже заполнен, Юле только подтвердить
            doors = min(int(number(deal.get("doorsCount"))), CAPACITY)
            self._write("insert into cargo values (?,?,?,?,?)", (ids[0], deal["id"], doors, 1, ""))
        self.store.log(deal["id"], "info", f"Заявка на логистику: фур — {count}")

    def _new_truck(self, deal: dict) -> str:
        truck_id = os.urandom(6).hex()
        used = self.store.db.execute("select coalesce(max(no), 0) from truck where home=?", (deal["id"],)).fetchone()[0]
        self._write("insert into truck(id, home, no, factory, load_date, capacity, composed, data, at)"
                    " values (?,?,?,?,?,?,0,'{}',?)",
                    (truck_id, deal["id"], used + 1, deal.get("factory") or "", str(deal.get("productionDue") or ""),
                     CAPACITY, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return truck_id

    def _editable(self, truck_id: str) -> dict:
        truck = self.get(truck_id)
        if not truck:
            raise ValueError("Фура не найдена.")
        if truck["composed"]:
            raise ValueError("Состав этой фуры уже готов.")
        return truck

    def candidates(self, truck_id: str) -> list[dict]:
        """Заказы того же завода, у которых остались неразложенные двери."""
        truck = self.get(truck_id)
        factory = factory_key(truck["factory"])
        inside = {c["deal_id"] for c in self.cargo(truck_id)}
        out = []
        for deal in self.crm.list("opportunities"):
            home = deal["id"] == truck["home"]
            if deal["id"] in inside or not (home or (factory and factory_key(deal.get("factory") or "") == factory)):
                continue
            if not home and deal.get("stage") not in JOINABLE:
                continue
            if not self.loaded_in(deal["id"]) and self.store.step_state(deal["id"], MACHINE_STEP)[0]:
                continue  # под этот заказ машину нашли ещё без фур
            left = self.left(deal)
            if left == 0:
                continue
            out.append({"id": deal["id"], "name": self.name(deal), "left": left,
                        "total": int(number(deal.get("doorsCount"))) or None, "manager": self.manager(deal)})
        return sorted(out, key=lambda d: d["name"])

    def used(self, truck_id: str, without: str = "") -> int:
        return sum(c["doors"] for c in self.cargo(truck_id) if c["deal_id"] != without)

    def put(self, truck_id: str, deal_id: str, doors) -> None:
        """Положить заказ в фуру или поменять количество дверей."""
        truck = self._editable(truck_id)
        count = int(number(doors))
        if count <= 0:
            raise ValueError("Укажите, сколько дверей положить.")
        existing = next((c for c in self.cargo(truck_id) if c["deal_id"] == deal_id), None)
        if not existing and deal_id not in {c["id"] for c in self.candidates(truck_id)}:
            raise ValueError("Этот заказ положить нельзя: нужен тот же завод и неразложенные двери.")
        deal = self.deal(deal_id)
        if (left := self.left(deal)) is not None and count > left + (existing["doors"] if existing else 0):
            raise ValueError(f"У заказа «{self.name(deal)}» не разложено только "
                             f"{left + (existing['doors'] if existing else 0)} дверей.")
        free = truck["capacity"] - self.used(truck_id, deal_id)
        if count > free:
            raise ValueError(f"Не влезает: в фуре свободно {free} из {truck['capacity']} дверей.")
        if existing:
            self._write("update cargo set doors=? where truck_id=? and deal_id=?", (count, truck_id, deal_id))
        else:
            pos = max((c["pos"] for c in self.cargo(truck_id)), default=0) + 1
            self._write("insert into cargo values (?,?,?,?,?)", (truck_id, deal_id, count, pos, ""))

    def take_out(self, truck_id: str, deal_id: str) -> None:
        self._editable(truck_id)
        self._write("delete from cargo where truck_id=? and deal_id=?", (truck_id, deal_id))

    def move_up(self, truck_id: str, deal_id: str) -> None:
        """Поднять заказ в порядке выгрузки. Можно, пока письмо с порядком погрузки не ушло заводу."""
        if self.done(truck_id, LETTER_STEP):
            raise ValueError("Порядок погрузки уже отправлен заводу: менять поздно, звоните на завод.")
        if self.request_no(truck_id):
            raise ValueError("Заявка уже отправлена: порядок в ней не меняют.")
        cargo = self.cargo(truck_id)
        index = next((i for i, c in enumerate(cargo) if c["deal_id"] == deal_id), 0)
        if not index:
            return
        cargo[index - 1], cargo[index] = cargo[index], cargo[index - 1]
        for pos, item in enumerate(cargo, 1):
            self._write("update cargo set pos=? where truck_id=? and deal_id=?", (pos, truck_id, item["deal_id"]))
        if self.get(truck_id)["composed"]:
            self._announce(truck_id, "поменяли порядок выгрузки: "
                           + ", ".join(self.name(self.deal(c["deal_id"])) for c in cargo))

    def set_capacity(self, truck_id: str, capacity) -> None:
        self._editable(truck_id)
        value = int(number(capacity))
        if value < max(self.used(truck_id), 1):
            raise ValueError(f"В фуре уже лежит {self.used(truck_id)} дверей.")
        self._write("update truck set capacity=? where id=?", (value, truck_id))

    def add_truck(self, truck_id: str) -> str:
        """Ещё одна фура по той же заявке. Руслан получает уведомление и задачу найти машину."""
        from engine import STAGES
        truck = self.get(truck_id)
        deal = self.deal(truck["home"])
        new = self._new_truck(deal)
        for stage_key, wave, steps in self.positions():
            if any(s["id"] == COMPOSE_STEP for s in steps):
                self.engine.create_tasks(deal, STAGES[stage_key], wave, [{**s, "truck": new} for s in steps])
        self._count_changed(deal)
        return new

    def drop_truck(self, truck_id: str) -> None:
        """Фура не нужна: пустую можно убрать, пока под неё не нашли машину."""
        truck = self._editable(truck_id)
        if self.cargo(truck_id):
            raise ValueError("Сначала уберите заказы из этой фуры.")
        if self.done(truck_id, MACHINE_STEP):
            raise ValueError("Под эту фуру уже нашли машину.")
        others = self.store.db.execute("select count(*) from truck where home=? and id<>?",
                                       (truck["home"], truck_id)).fetchone()[0]
        if not others:
            raise ValueError("Это единственная фура по заявке.")
        deal = self.deal(truck["home"])
        self._drop_tasks(truck["home"], truck_id, "фуру убрали из заявки")
        self._write("delete from truck where id=?", (truck_id,))
        self._count_changed(deal)
        self.engine.on_deal(self.deal(truck["home"]))

    def _count_changed(self, deal: dict) -> None:
        count = self.store.db.execute("select count(*) from truck where home=?", (deal["id"],)).fetchone()[0]
        self.crm.update("opportunities", deal["id"], {"trucksPlanned": str(count)})
        self.store.log(deal["id"], "group", f"В группу: Руслану: изменилось число фур по «{self.name(deal)}», теперь {count}.")

    def check_composition(self, truck_id: str) -> None:
        """Можно ли отметить состав готовым."""
        truck = self._editable(truck_id)
        cargo = self.cargo(truck_id)
        if not cargo:
            raise ValueError("В фуре пусто: добавьте хотя бы один заказ или уберите фуру.")
        if len(cargo) > 1 and any(not c["doors"] for c in cargo):
            raise ValueError("Укажите количество дверей у каждого заказа.")
        if self.used(truck_id) > truck["capacity"]:
            raise ValueError(f"В фуре больше дверей, чем влезает ({truck['capacity']}).")
        home = truck["home"]
        others = self.store.db.execute("select count(*) from truck where home=? and composed=0 and id<>?",
                                       (home, truck_id)).fetchone()[0]
        if not others and not self.loaded_in(home):
            raise ValueError(f"Заказ «{self.name(self.deal(home))}», по которому подана заявка, не лежит ни в одной фуре.")

    def compose(self, truck_id: str, answering: str) -> None:
        """Состав готов: задачи фуры появляются у каждого её заказа. `answering` — закрываемая задача состава."""
        home = self.get(truck_id)["home"]
        source = self.rows(home, truck_id)
        self._write("update truck set composed=1 where id=?", (truck_id,))
        members = self.holders(truck_id)
        for deal_id in members:
            self._close_request(deal_id)
            if deal_id != home:
                self._mirror(home, deal_id, truck_id, source)
        if home not in members:
            self._drop_tasks(home, truck_id, "этот заказ едет другой фурой", keep=answering)
        self.sync_deals(truck_id)
        for deal_id in members:
            self.money_options(deal_id)
        self._announce(truck_id, "состав готов")

    def _mirror(self, source_deal: str, deal_id: str, truck_id: str, source: list[dict]) -> None:
        """Копии задач фуры для ещё одного заказа: открытые — открытыми, сделанные — с тем же ответом."""
        from engine import STAGES
        deal = self.deal(deal_id)
        for item in source:
            step = item["step"]
            if step.get("branch") or step.get("id") not in self._lists()[0] or self.has(deal_id, step["id"], truck_id) \
                    or item["done"] == 2:
                continue
            self.engine.create_tasks(deal, STAGES[item["stage"]], item["wave"], [step])
            if not item["done"]:
                continue
            copy = self.open_task(deal_id, step["id"], truck_id)
            self.engine.close_twin(copy, "уже сделано для всей фуры")
            self.store.mark_done(copy)
            if answer := self.store.db.execute(
                    "select role, label, reply, data from answer where task_id=?", (item["id"],)).fetchone():
                role, label, reply, data = answer
                self.store.save_answer(copy, deal_id, role, label, reply, {**json.loads(data or "{}"), "files": []})
            for doc in self.store.docs(source_deal):
                if doc["task_id"] == item["id"]:
                    self.engine.copy_doc(doc, source_deal, deal_id, copy)

    def _close_request(self, deal_id: str) -> None:
        """Заказ положили в чужую фуру: его открытая заявка на логистику больше не нужна."""
        for (task_id, spec) in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == REQUEST_STEP and not step.get("branch"):
                self.engine.close_twin(task_id, "заказ уже в фуре")
                self.store.drop(task_id)

    def _drop_tasks(self, deal_id: str, truck_id: str, why: str, keep: str = "") -> None:
        for item in self.rows(deal_id, truck_id):
            if not item["done"] and item["id"] != keep:
                self.engine.close_twin(item["id"], why)
                self.store.drop(item["id"])

    def remove_deal(self, deal_id: str, why: str) -> None:
        """Заказ убрали из фур (нет денег): остальные заказы едут дальше."""
        for truck_id in {*self.loaded_in(deal_id), *self.of_deal(deal_id)}:
            truck = self.get(truck_id)
            self._drop_tasks(deal_id, truck_id, why)
            self._write("delete from cargo where truck_id=? and deal_id=?", (truck_id, deal_id))
            rest = [c["deal_id"] for c in self.cargo(truck_id) if self.active(c["deal_id"])]
            if truck["home"] == deal_id:
                if rest:
                    self._write("update truck set home=? where id=?", (rest[0], truck_id))
                    if not truck["composed"]:
                        self._mirror(deal_id, rest[0], truck_id, self.rows(deal_id, truck_id))
                else:
                    self._write("delete from truck where id=?", (truck_id,))
                    continue
            elif truck["composed"] and not rest:
                self._write("delete from truck where id=?", (truck_id,))
                continue
            if truck["composed"]:
                self.sync_deals(truck_id)
                self._announce(truck_id, f"убрали заказ «{self.name(self.deal(deal_id))}»")
                self.advance(truck_id)

    # --- деньги, поля и сделки в CRM ------------------------------------------
    def shares(self, truck_id: str) -> dict[str, float]:
        """Доля каждого заказа в цене фуры: по числу дверей."""
        cost = number(self.get(truck_id)["data"].get("transportCost"))
        cargo = self.cargo(truck_id)
        if not cost or not cargo:
            return {}
        total = sum(c["doors"] for c in cargo)
        out, spent = {}, 0.0
        for item in cargo[:-1]:
            part = float(round(cost * (item["doors"] / total if total else 1 / len(cargo))))
            out[item["deal_id"]], spent = part, spent + part
        out[cargo[-1]["deal_id"]] = cost - spent
        return out

    def deal_values(self, deal_id: str) -> dict:
        """Что записать в сделку по всем её фурам."""
        trucks = [self.get(t) for t in self.of_deal(deal_id)]
        out: dict = {}
        for key in TRUCK_FIELDS:
            values = list(dict.fromkeys(str(t["data"][key]) for t in trucks if t["data"].get(key)))
            if values:
                out[key] = " / ".join(values)
        if borders := [t["data"]["borderDate"] for t in trucks if t["data"].get("borderDate")]:
            out["borderDate"] = max(borders)
        ready = [c["ready"] for t in trucks for c in self.cargo(t["id"]) if c["deal_id"] == deal_id and c["ready"]]
        if ready:
            out["readyDate"] = max(ready)
        cost = sum(self.shares(t["id"]).get(deal_id, 0) for t in trucks if t["composed"])
        if cost:
            out["transportCost"] = plain(cost)
        return out

    def sync_deals(self, truck_id: str) -> None:
        for deal_id in self.holders(truck_id):
            values = self.deal_values(deal_id)
            if values:
                self.crm.update("opportunities", deal_id, values)
            self._mark(deal_id)

    def _mark(self, deal_id: str) -> None:
        """Поле сделки «Фуры»: в какой фуре что едет."""
        parts = []
        for truck_id in self.of_deal(deal_id):
            truck = self.get(truck_id)
            if not truck["composed"]:
                continue
            mine = next((c for c in self.cargo(truck_id) if c["deal_id"] == deal_id), None)
            others = [self.name(self.deal(c["deal_id"])) for c in self.cargo(truck_id) if c["deal_id"] != deal_id]
            parts.append(f"{self.label(truck)}: {mine['doors'] if mine else 0} дв."
                         + (f", вместе с {', '.join(others)}" if others else ""))
        try:
            self.crm.update("opportunities", deal_id, {"tripInfo": "; ".join(parts)})
        except Exception as exc:  # поля в CRM ещё нет (не запускали setup_crm.py) — фуры работают и без него
            log.warning("deal %s: tripInfo not saved: %s", deal_id, exc)

    def _announce(self, truck_id: str, what: str) -> None:
        truck = self.get(truck_id)
        names = ", ".join(self.name(self.deal(c["deal_id"])) for c in self.cargo(truck_id))
        for deal_id in self.holders(truck_id):
            self.store.log(deal_id, "group", f"В группу: {self.label(truck)} ({names}): {what}.")

    def record(self, deal_id: str, step: dict, stored: dict, fields: dict) -> dict[str, dict]:
        """Ответ на шаг фуры: общее — в фуру, даты разгрузки — по заказам. Возвращает, что записать в сделки."""
        truck_id = step["truck"]
        per_factory: dict[str, dict] = {}
        if self.many(truck_id) and set(stored) & set(FACTORY_FIELDS):
            per_factory = self._record_factories(truck_id, fields)
            stored = {k: v for k, v in stored.items() if k not in FACTORY_FIELDS}
        changes = {k: stored[k] for k in (*TRUCK_FIELDS, "transportCost", "borderDate") if k in stored}
        ready = {}
        if "readyDate" in stored:
            from engine import calendar_date, validate_schedule
            for item in self.cargo(truck_id):
                if item["deal_id"] not in self.holders(truck_id):
                    continue
                own = item["deal_id"] == deal_id
                value = str(stored["readyDate"] if own else fields.get("ready:" + item["deal_id"]) or "").strip()
                if not value:
                    raise ValueError(f"Укажите, когда фура будет на объекте «{self.name(self.deal(item['deal_id']))}».")
                value = calendar_date(value)
                validate_schedule(self.deal(item["deal_id"]), {"borderDate": stored.get("borderDate"), "readyDate": value})
                ready[item["deal_id"]] = value
            ordered = [ready[c["deal_id"]] for c in self.cargo(truck_id) if c["deal_id"] in ready]
            if ordered != sorted(ordered):
                raise ValueError("Даты идут не в порядке выгрузки: кто выгружается первым, получает двери раньше.")
        if changes:
            self._set_data(truck_id, changes)
        for target, value in ready.items():
            self._write("update cargo set ready=? where truck_id=? and deal_id=?", (value, truck_id, target))
        composed = self.get(truck_id)["composed"]
        out = {}
        for target in self.holders(truck_id):
            rest = {k: v for k, v in stored.items() if k not in ("transportCost", "readyDate", *TRUCK_FIELDS)}
            out[target] = {**rest, **per_factory.get(target, {}), **(self.deal_values(target) if composed else {})}
        return out

    # --- что показывают карточки -------------------------------------------------
    @staticmethod
    def name(deal: dict) -> str:
        return short_name(deal.get("name"))

    @staticmethod
    def base_name(deal: dict) -> str:
        """Без пометки части: в карточке заявки рядом и так стоит число дверей."""
        return (deal.get("name") or "Сделка").split(" · ")[0].strip()

    def manager(self, deal: dict) -> str:
        accounts = getattr(self.engine, "accounts", None)
        found = accounts.resolve("manager", deal) if accounts else None
        return (found or {}).get("name") or ""

    def title(self, truck_id: str) -> str:
        return " + ".join(self.name(self.deal(c["deal_id"])) for c in self.cargo(truck_id)) or \
            self.name(self.deal(self.get(truck_id)["home"]))

    def view(self, deal: dict, step: dict) -> dict:
        """Сделка глазами одной фуры: её машина и водитель; для общего шага — весь груз фуры."""
        truck = self.get((step or {}).get("truck"))
        if not truck or not deal:
            return deal
        data, cargo = truck["data"], self.cargo(truck["id"])
        mine = next((c for c in cargo if c["deal_id"] == deal.get("id")), None)
        out = {**deal, **{k: data.get(k, "") for k in (*TRUCK_FIELDS, "borderDate")},
               "readyDate": (mine or {}).get("ready") or "",
               "productionDue": truck["load_date"] or deal.get("productionDue")}
        if not self.shared(step):
            share = self.shares(truck["id"]).get(deal.get("id"))
            out["transportCost"] = plain(share) if share else ""
            if mine and mine["doors"]:
                out["doorsCount"] = str(mine["doors"])
                if part := self._part(deal, mine["doors"]):
                    out["cargoDescription"] = part
            return out
        out["transportCost"] = data.get("transportCost", "")
        deals = [self.deal(c["deal_id"]) for c in cargo]
        if total := sum(c["doors"] for c in cargo):
            out["doorsCount"] = str(total)
        if len(cargo) == 1 and (part := self._part(deals[0], cargo[0]["doors"])):
            out["cargoDescription"] = part
        if data.get("request"):
            out["truckCount"] = VEHICLES[data["vehicle"]]
        if factories := self.many(truck["id"]):
            out["factory"] = " → ".join(f["factory"] for f in factories)
            out["pickupAddress"] = " → ".join(f["address"] or f["factory"] for f in factories)
            out["factoryContact"] = "; ".join(f"{f['contact']} ({f['factory']})" for f in factories if f["contact"])
            out["factoryEmail"] = ", ".join(f["email"] for f in factories if f["email"])
        if len(deals) > 1:
            out["name"] = self.title(truck["id"])
            # Груз — то, что едет в этой фуре, а не весь заказ.
            out["cargoDescription"] = " + ".join(f"{c['doors']} дверей ({self.name(d)})" for c, d in zip(cargo, deals))
            for key, joiner in (("objectAddress", ", затем "), ("siteChief", "; ")):
                if values := [f"{d[key]} ({self.name(d)})" for d in deals if d.get(key)]:
                    out[key] = joiner.join(values)
            for key in ("invoiceNumber", "orderNumber"):
                if values := list(dict.fromkeys(str(d[key]) for d in deals if d.get(key))):
                    out[key] = ", ".join(values)
        return out

    @staticmethod
    def _part(deal: dict, doors: int) -> str:
        """«60 дверей из 120», когда в фуре едет не весь заказ."""
        total = str(deal.get("doorsCount") or "").strip()
        return f"{doors} дверей из {total}" if total.isdigit() and 0 < doors < int(total) else ""

    def info(self, deal: dict, step: dict) -> list[dict]:
        truck = self.get((step or {}).get("truck"))
        if not truck:
            return []
        if truck["data"].get("request"):
            return self.request_rows(truck["id"])
        cargo = self.cargo(truck["id"])
        rows = [("Фура", f"№{truck['no']}" + (f", погрузка {truck['load_date']}" if truck["load_date"] else ""))]
        if cargo and step.get("id") != COMPOSE_STEP:
            rows.append(("Порядок выгрузки", ", ".join(
                f"{i}) {self.name(self.deal(c['deal_id']))}, {c['doors']} дв." for i, c in enumerate(cargo, 1))))
        return [{"label": label, "value": value, "link": False} for label, value in rows]

    def letter(self, truck_id: str) -> str:
        """Письмо заводу: порядок погрузки обратен порядку выгрузки, фурнитура — в хвост."""
        truck = self.get(truck_id)
        if truck["data"].get("request"):
            return "\n\n".join(f"— Письмо на завод {f['factory']} —\n{f['text']}"
                                for f in self.factory_letters(truck_id))
        lines = [f"Здравствуйте! Фура {truck['no']}, погрузка {truck['load_date'] or 'уточним'}.",
                 "Грузить в таком порядке:"]
        loading = list(reversed(self.cargo(truck_id)))
        for i, item in enumerate(loading, 1):
            deal = self.deal(item["deal_id"])
            place = "в голову" if i == 1 else "затем"
            details = [f"заказ {deal['orderNumber']}" if deal.get("orderNumber") else "",
                       f"счёт №{deal['invoiceNumber']}" if deal.get("invoiceNumber") else "",
                       f"менеджер {self.manager(deal)}" if self.manager(deal) else "",
                       f"маркировка «{self.name(deal)}»"]
            lines.append(f"{i}. {place.capitalize()}: {self.name(deal)}, {item['doors']} дверей"
                         f" ({', '.join(d for d in details if d)}).")
        lines.append(f"{len(loading) + 1}. В хвост: фурнитура по всем заказам, каждая коробка подписана номером заказа.")
        return "\n".join(lines)

    def checks(self, step: dict) -> list[str]:
        if step.get("id") == "5/8" and step.get("truck") and len(self.cargo(step["truck"])) > 1:
            return ["Двери каждого заказа помечены: что чьё"]
        return []

    def fields(self, deal: dict, step: dict, fields: list[dict]) -> list[dict]:
        """Поля шага фуры: цена за всю фуру и дата разгрузки каждого объекта."""
        if not self.shared(step):
            return fields
        others = [c for c in self.cargo(step["truck"])
                  if c["deal_id"] != deal.get("id") and c["deal_id"] in self.holders(step["truck"])]
        factories = self.many(step["truck"])
        out = []
        for f in fields:
            if factories and f["key"] in FACTORY_FIELDS:
                out += [{**f, "key": f"{f['key']}:{i}", "required": False, "label": f"{f['label']} · {x['factory']}",
                         "value": x[FACTORY_FIELDS[f["key"]]]} for i, x in enumerate(factories)]
            elif f["key"] == "transportCost":
                out.append({**f, "label": "Стоимость всей фуры, ₸", "value": self.get(step["truck"])["data"].get("transportCost", "")})
            elif f["key"] == "readyDate" and others:
                out.append({**f, "label": f"Доставка на объект «{self.name(deal)}»"})
                out += [{"key": "ready:" + c["deal_id"], "type": "date", "required": False, "value": c["ready"] or "",
                         "label": f"Доставка на объект «{self.name(self.deal(c['deal_id']))}»"} for c in others]
            else:
                out.append(f)
        return out

    def card(self, step: dict) -> dict | None:
        """Блок «Состав фуры» на карточке: заполнить состав или поменять порядок выгрузки."""
        truck = self.get((step or {}).get("truck"))
        if not truck or truck["data"].get("request") or step.get("branch") \
                or step.get("id") not in (COMPOSE_STEP, MACHINE_STEP, LETTER_STEP):
            return None
        items = []
        for item in self.cargo(truck["id"]):
            deal = self.deal(item["deal_id"])
            left = self.left(deal)
            items.append({"id": item["deal_id"], "name": self.name(deal), "doors": item["doors"], "left": left,
                          "manager": self.manager(deal), "total": int(number(deal.get("doorsCount"))) or None})
        editable = step["id"] == COMPOSE_STEP and not truck["composed"]
        candidates = self.candidates(truck["id"]) if editable else []
        rest = [f"{i['name']}: ещё {i['left']}" for i in items if i["left"]]
        return {"id": truck["id"], "no": truck["no"], "capacity": truck["capacity"], "used": self.used(truck["id"]),
                "factory": truck["factory"], "items": items, "editable": editable,
                "can_reorder": len(items) > 1 and not self.done(truck["id"], LETTER_STEP),
                "candidates": candidates, "rest": rest if editable else [],
                "loading": " → ".join(f"{i['name']} ({i['doors']})" for i in reversed(items))}

    def status(self, deal_id: str, truck_id: str) -> str:
        truck = self.get(truck_id)
        rows = self.rows(deal_id, truck_id)
        closed = {r["step"].get("id") for r in rows if r["done"] == 1 and not r["step"].get("branch")}
        if "11/4" in closed:
            return "Разгружен"
        if "8/5" in closed:
            return "Граница пройдена"
        if any(r["stage"] == TRANSIT_STAGE for r in rows):
            return "В пути"
        if any(r["stage"] == DEPARTURE_STAGE for r in rows):
            return "Погрузка"
        if self.done(truck_id, MACHINE_STEP):
            return "Машина найдена"
        if truck["data"].get("request"):
            return "Отправлена"
        return "Состав заполнен" if truck["composed"] else "Ищем машину"

    def summary(self, deal_id: str) -> list[dict]:
        """Блок «Фуры этого заказа» в карточке сделки."""
        out = []
        for truck_id in self.of_deal(deal_id):
            truck = self.get(truck_id)
            cargo = self.cargo(truck_id)
            mine = next((c for c in cargo if c["deal_id"] == deal_id), None)
            share = self.shares(truck_id).get(deal_id) if truck["composed"] else None
            out.append({"no": truck["no"], "request": truck["data"].get("request", ""),
                        "doors": mine["doors"] if mine else None,
                        "status": self.status(deal_id, truck_id),
                        "driver": truck["data"].get("driverName", ""), "number": truck["data"].get("truckNumber", ""),
                        "with": [self.name(self.deal(c["deal_id"])) for c in cargo if c["deal_id"] != deal_id],
                        "cost": plain(share) if share else ""})
        return out
