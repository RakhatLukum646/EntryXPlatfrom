"""Сборный рейс: два заказа разных менеджеров едут в одной фуре.

У каждого заказа остаются свои задачи, этапы и волны — движок ведёт их как обычно. Рейс добавляет три правила:
- общие шаги (`trip.steps` в stages.yaml) человек делает один раз: карточка видна у первого заказа, а ответ,
  файлы и поля повторяются во втором, и его задача закрывается вместе с первой;
- общий шаг не закрыть, пока второй заказ до него не дошёл, а фура не уезжает, пока оба не готовы к выезду;
- цена фуры делится на заказы, а у каждого объекта своя дата разгрузки.

Если один из заказов отложен, отменён или удалён, второй идёт как обычный одиночный.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from payments import company_key

JOIN_STEP = "3/2"  # объединяют и разъединяют на карточке «Найти машину», пока машина не найдена
DEPARTURE_STAGE = "POGRUZKA"
LOADING_STEPS = ("5/1", "5/2", "5/8")
# Когда второй заказ ещё можно взять в рейс: завод известен, а машину под него не искали.
JOINABLE = ("SVERKA", "PODPIS", "AVANS_ZAVOD", "IZGOTOVLENIE", "PODGOTOVKA")


def _number(value) -> float:
    try:
        number = float(str(value or "").replace(" ", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return 0.0
    return number if math.isfinite(number) else 0.0


def _plain(number: float) -> str:
    return str(int(number)) if number == int(number) else f"{number:.2f}"


class Trips:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.store = engine.store
        with self.store.lock:
            self.store.db.execute(
                "create table if not exists trip(a text primary key, b text not null unique, first text not null,"
                " total text, at text)")
            self.store.db.commit()

    @property
    def crm(self):
        return self.engine.crm

    # --- кто с кем едет ------------------------------------------------------
    def of(self, deal_id: str) -> dict | None:
        row = self.store.db.execute(
            "select a, b, first, total from trip where a=? or b=?", (deal_id, deal_id)).fetchone()
        if not row:
            return None
        a, b, first, total = row
        return {"a": a, "b": b, "first": first, "total": total or "", "other": b if deal_id == a else a}

    def partner(self, deal_id: str) -> dict | None:
        """Сделка второго заказа, если рейс действует: она есть в CRM и не отложена и не отменена."""
        from engine import STAGES
        trip = self.of(deal_id)
        if not trip:
            return None
        deal = self.crm.get("opportunities", trip["other"])
        if not deal or not deal.get("id") or STAGES.get(deal.get("stage"), {}).get("service"):
            return None
        return deal

    @staticmethod
    def shared(step: dict | None) -> bool:
        from engine import PROCESS
        step = step or {}
        return not step.get("branch") and step.get("id") in PROCESS.get("trip_steps", [])

    def twin(self, deal_id: str, step_id: str) -> str | None:
        """Открытая задача того же общего шага во втором заказе."""
        import json
        for task_id, spec in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0 order by rowid desc", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == step_id and not step.get("branch"):
                return task_id
        return None

    def twin_of(self, task_id: str) -> str | None:
        from engine import step_of
        row = self.store.task_row(task_id)
        step = step_of(row) if row else None
        if not self.shared(step) or not (partner := self.partner(row[1])):
            return None
        return self.twin(partner["id"], step["id"])

    def hidden(self, row: tuple) -> bool:
        """Задачу второго заказа людям не показываем: отвечают в карточке первого."""
        from engine import step_of
        trip = self.of(row[1])
        if not trip or row[1] != trip["b"] or not self.shared(step_of(row)):
            return False
        return self.partner(row[1]) is not None

    def wait_reason(self, deal_id: str, stage_key: str, step: dict) -> str:
        """Почему общий шаг пока не закрыть: второй заказ до него не дошёл."""
        from engine import PROCESS
        if not self.shared(step) or not (partner := self.partner(deal_id)):
            return ""
        if self.twin(partner["id"], step["id"]) or self.store.step_state(partner["id"], step["id"])[0]:
            return ""
        order = [s["key"] for s in PROCESS["stages"]]
        if partner.get("stage") in order and stage_key in order and order.index(partner["stage"]) > order.index(stage_key):
            return ""  # сделку перевели в CRM вручную дальше этого шага
        return (f"Это общий шаг рейса: заказ «{self.name(partner)}» до него ещё не дошёл. "
                "Задача останется у вас, вернитесь к ней позже.")

    def departure_wait(self, deal_id: str) -> str:
        """Фура одна: с погрузки сделка уходит, только когда оба заказа готовы к выезду."""
        from engine import PROCESS, STAGES
        partner = self.partner(deal_id)
        if not partner:
            return ""
        order = [s["key"] for s in PROCESS["stages"]]
        stage_key = partner.get("stage")
        if stage_key in order and order.index(stage_key) > order.index(DEPARTURE_STAGE):
            return ""
        stage = STAGES[DEPARTURE_STAGE]
        known, wave, _ = self.store.deal(partner["id"])
        ready = (stage_key == known == DEPARTURE_STAGE and wave >= len(stage["waves"]) - 1
                 and not self._holds_departure(partner, stage))
        return "" if ready else (f"Фура уедет с двумя заказами: ждём «{self.name(partner)}» "
                                 "(погрузка, проверки документов и СНТ)")

    def _holds_departure(self, deal: dict, stage: dict) -> bool:
        """Что держит сам заказ на погрузке: открытые задачи, проверки документов, СНТ."""
        import json
        required = set(stage.get("require_before_departure", []))
        for stage_key, blocking, spec in self.store.db.execute(
                "select stage, blocking, spec from task where deal_id=? and done=0", (deal["id"],)).fetchall():
            if (blocking and stage_key == DEPARTURE_STAGE) or json.loads(spec or "{}").get("id") in required:
                return True
        gate = stage.get("gate")
        return bool(gate and not deal.get(gate["flag"]))

    # --- объединить и разъединить ---------------------------------------------
    @staticmethod
    def name(deal: dict) -> str:
        return (deal.get("name") or "Сделка").split(" · ")[0].strip()

    def machine_found(self, deal_id: str) -> bool:
        return bool(self.store.step_state(deal_id, JOIN_STEP)[0])

    def candidates(self, deal: dict) -> list[dict]:
        """Заказы, которые можно взять в ту же фуру: тот же завод, машину ещё не искали."""
        factory = company_key(deal.get("factory") or "")
        if not factory:
            return []
        out = []
        for other in self.crm.list("opportunities"):
            if (other["id"] != deal["id"] and other.get("stage") in JOINABLE
                    and company_key(other.get("factory") or "") == factory
                    and not self.of(other["id"]) and not self.machine_found(other["id"])):
                out.append({"id": other["id"], "name": other.get("name") or "Сделка"})
        return sorted(out, key=lambda d: d["name"])

    def join(self, deal_id: str, other_id: str, first_id: str = "") -> str:
        deal = self.crm.get("opportunities", deal_id)
        if not deal or not deal.get("id"):
            raise ValueError("Сделка не найдена.")
        if self.of(deal_id):
            raise ValueError("Этот заказ уже в сборном рейсе.")
        if self.machine_found(deal_id):
            raise ValueError("Машина уже найдена: объединять поздно.")
        if other_id not in {c["id"] for c in self.candidates(deal)}:
            raise ValueError("Этот заказ взять в рейс нельзя: нужен тот же завод, а машина под него ещё не найдена.")
        first_id = first_id or deal_id
        if first_id not in (deal_id, other_id):
            raise ValueError("Выберите, какой из двух объектов разгружаем первым.")
        with self.store.lock:
            self.store.db.execute("insert into trip values (?,?,?,?,?)",
                                  (deal_id, other_id, first_id, "",
                                   datetime.now(timezone.utc).isoformat(timespec="seconds")))
            self.store.db.commit()
        self._money_options(deal_id)
        self._money_options(other_id)
        return self._announce(deal_id, "объединили")

    def set_first(self, deal_id: str, first_id: str) -> str:
        trip = self.of(deal_id)
        if not trip or first_id not in (trip["a"], trip["b"]):
            raise ValueError("Выберите, какой из двух объектов разгружаем первым.")
        if self.store.step_state(trip["a"], "5/8")[0]:
            raise ValueError("Машину уже грузят: порядок разгрузки не поменять.")
        with self.store.lock:
            self.store.db.execute("update trip set first=? where a=?", (first_id, trip["a"]))
            self.store.db.commit()
        return self._announce(deal_id, "поменяли порядок разгрузки")

    def split(self, deal_id: str, why: str = "", force: bool = False) -> str:
        trip = self.of(deal_id)
        if not trip:
            raise ValueError("Этот заказ не в сборном рейсе.")
        if not force and (self.machine_found(trip["a"]) or self.machine_found(trip["b"])):
            raise ValueError("Машина уже найдена: разъединить рейс нельзя.")
        deals = [self.crm.get("opportunities", i) or {} for i in (trip["a"], trip["b"])]
        with self.store.lock:
            self.store.db.execute("delete from trip where a=?", (trip["a"],))
            self.store.db.commit()
        text = "Сборный рейс разъединён" + (f": {why}" if why else "")
        for item, other in zip(deals, reversed(deals)):
            if not item.get("id"):
                continue
            self._money_options(item["id"])
            self._crm_mark(item["id"], "")
            self.store.log(item["id"], "group", f"В группу: {text}. Заказ «{self.name(other)}» едет отдельно.")
        return text + "."

    def _announce(self, deal_id: str, what: str) -> str:
        trip = self.of(deal_id)
        deals = {i: self.crm.get("opportunities", i) or {} for i in (trip["a"], trip["b"])}
        first = self.name(deals[trip["first"]])
        for item_id, item in deals.items():
            other = deals[trip["b"] if item_id == trip["a"] else trip["a"]]
            self._crm_mark(item_id, f"С заказом «{self.name(other)}», первым разгружаем «{first}»")
            self.store.log(item_id, "group",
                           f"В группу: Сборный рейс с «{self.name(other)}»: {what}. Первым разгружаем «{first}».")
        return (f"Сборный рейс: «{self.name(deals[trip['a']])}» и «{self.name(deals[trip['b']])}», "
                f"первым разгружаем «{first}».")

    def _crm_mark(self, deal_id: str, text: str) -> None:
        import logging
        try:
            self.crm.update("opportunities", deal_id, {"tripInfo": text})
        except Exception as exc:  # поля в CRM ещё нет (не запускали setup_crm.py) — рейс работает и без него
            logging.getLogger("entryx.trip").warning("deal %s: tripInfo not saved: %s", deal_id, exc)

    def _money_options(self, deal_id: str) -> None:
        """У открытой развилки «нет денег» в рейсе другие кнопки: везём оба, второй едет один, оба ждут."""
        import json
        opts = "money_decide_trip" if self.of(deal_id) else "money_decide"
        for task_id, spec in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("branch") == "money_decide" and step.get("opts") != opts:
                with self.store.lock:
                    self.store.db.execute("update task set spec=? where id=?",
                                          (json.dumps({**step, "opts": opts}, ensure_ascii=False), task_id))
                    self.store.db.commit()

    # --- что показывает карточка общего шага -------------------------------------
    def ordered(self, deal: dict, partner: dict) -> list[dict]:
        """Два заказа в порядке разгрузки."""
        first = self.of(deal["id"])["first"]
        return sorted([deal, partner], key=lambda d: d["id"] != first)

    def view(self, deal: dict, step: dict) -> dict:
        """Сделка глазами всей фуры: оба названия, оба адреса, весь груз и полная цена перевозки."""
        if not self.shared(step) or not deal or not (partner := self.partner(deal.get("id"))):
            return deal
        pair = self.ordered(deal, partner)
        out = {**deal, "name": " + ".join(self.name(d) for d in pair)}
        doors = sum(_number(d.get("doorsCount")) for d in pair)
        if doors:
            out["doorsCount"] = _plain(doors)
        for key, joiner in (("objectAddress", ", затем "), ("cargoDescription", " + "), ("siteChief", "; ")):
            values = [f"{d[key]} ({self.name(d)})" for d in pair if d.get(key)]
            if values:
                out[key] = joiner.join(values)
        # Дата погрузки — по заказу, который будет готов позже.
        ready = [str(d["productionDue"]) for d in pair if d.get("productionDue")]
        if ready:
            out["productionDue"] = max(ready)
        out["transportCost"] = self.of(deal["id"])["total"]
        return out

    def info(self, deal: dict, step: dict) -> list[dict]:
        if not self.shared(step) or not (partner := self.partner(deal.get("id"))):
            return []
        pair = self.ordered(deal, partner)
        rows = [("Сборный рейс", " и ".join(f"«{self.name(d)}»" for d in pair)),
                ("Порядок разгрузки", f"1) {self.name(pair[0])}, 2) {self.name(pair[1])}")]
        if step.get("id") in LOADING_STEPS:
            loading = [self.name(d) + (f" ({d['doorsCount']} дв.)" if d.get("doorsCount") else "")
                       for d in reversed(pair)]
            rows.append(("Порядок погрузки", " → ".join(loading) + ": что разгружаем первым, грузят последним"))
        return [{"label": label, "value": value, "link": False} for label, value in rows]

    def checks(self, deal: dict, step: dict) -> list[str]:
        if step.get("id") != "5/8" or not self.partner(deal.get("id")):
            return []
        return ["Двери каждого заказа помечены: что чьё"]

    def fields(self, deal: dict, step: dict, fields: list[dict]) -> list[dict]:
        """Поля карточки в рейсе: цена за всю фуру с долей заказа и дата разгрузки каждого объекта."""
        if not self.shared(step) or not (partner := self.partner(deal.get("id"))):
            return fields
        mine, other = self.name(deal), self.name(partner)
        out = []
        for f in fields:
            if f["key"] == "transportCost":
                out.append({**f, "label": "Цена за всю фуру, ₸", "value": self.of(deal["id"])["total"]})
                out.append({"key": "tripShare", "label": f"Из них на «{mine}», ₸", "type": "number", "min": 0,
                            "required": False, "value": "", "hint": "пусто — поделю по числу дверей"})
            elif f["key"] == "readyDate":
                out.append({**f, "label": f"Доставка на объект «{mine}»"})
                out.append({"key": "tripReady", "label": f"Доставка на объект «{other}»", "type": "date",
                            "required": False, "value": str(partner.get("readyDate") or "")})
            else:
                out.append(f)
        return out

    def card(self, deal: dict, step: dict) -> dict | None:
        """Блок «Сборный рейс» на карточке «Найти машину»."""
        if step.get("id") != JOIN_STEP or step.get("branch"):
            return None
        trip = self.of(deal.get("id"))
        if not trip:
            found = self.candidates(deal)
            return {"joined": False, "deal": {"id": deal["id"], "name": self.name(deal)},
                    "candidates": [{"id": c["id"], "name": self.name(c)} for c in found]} if found else None
        other = self.crm.get("opportunities", trip["other"]) or {}
        return {"joined": True, "first": trip["first"],
                "orders": [{"id": d.get("id"), "name": self.name(d)} for d in (deal, other)]}

    # --- ответ на общий шаг ----------------------------------------------------
    def split_values(self, deal: dict, step: dict, stored: dict, fields: dict) -> tuple[dict, dict, str]:
        """Что записать в свою сделку и что во вторую. Третье значение — цена за всю фуру, если её вписали."""
        partner = self.partner(deal["id"])
        mine, theirs, total = dict(stored), dict(stored), ""
        if "transportCost" in stored:
            whole = _number(stored["transportCost"])
            share = str(fields.get("tripShare") or "").strip()
            if share:
                part = _number(share)
                if not 0 <= part <= whole:
                    raise ValueError(f"Доля заказа должна быть от 0 до цены всей фуры ({_plain(whole)} ₸).")
            else:
                doors, others = _number(deal.get("doorsCount")), _number(partner.get("doorsCount"))
                if not doors or not others:
                    raise ValueError("Не знаю число дверей в обоих заказах: впишите долю этого заказа в цене фуры.")
                part = float(round(whole * doors / (doors + others)))
            total = _plain(whole)
            mine["transportCost"], theirs["transportCost"] = _plain(part), _plain(whole - part)
        if "readyDate" in stored:
            from engine import calendar_date, validate_schedule
            other_date = str(fields.get("tripReady") or "").strip()
            if not other_date:
                raise ValueError(f"Укажите, когда фура будет на объекте «{self.name(partner)}».")
            other_date = calendar_date(other_date)
            theirs["readyDate"] = other_date
            validate_schedule(partner, {"borderDate": stored.get("borderDate"), "readyDate": other_date})
            first = self.of(deal["id"])["first"]
            early, late = ((stored["readyDate"], other_date) if deal["id"] == first
                           else (other_date, stored["readyDate"]))
            if late < early:
                raise ValueError("Объект, который разгружаем первым, не может получить двери позже второго. "
                                 "Проверьте даты.")
        return mine, theirs, total

    def set_total(self, deal_id: str, total: str) -> None:
        with self.store.lock:
            self.store.db.execute("update trip set total=? where a=? or b=?", (total, deal_id, deal_id))
            self.store.db.commit()
