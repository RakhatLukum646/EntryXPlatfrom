"""Заявка на логистику «ЛГ-NNN»: одна заявка — одна машина, в ней несколько заказов и заводов (ТЗ от 11.12.2026).

Юля собирает черновик: тип машины, дату, точки погрузки (завод и заказы с числом дверей) и порядок разгрузки.
Черновик: {"vehicle": "fura", "date": "2026-12-15",
           "points": [{"factory": "Гладиум", "rows": [{"deal": id, "doors": 200}]}],
           "unload": [id, ...]}   — без `unload` порядок разгрузки обратен порядку погрузки.

Отправленная заявка — это обычная фура (bridge/trucks.py) с готовым составом: шаги машины делаются один раз,
цена делится по дверям. Точки погрузки лежат в её данных, после отправки заявка не меняется.

Отправка применяется целиком: все проверки идут до первой записи, заявка пишется в базу одной транзакцией,
а закрытие задач в CRM, если оно оборвалось, доделывает следующий опрос (`finish`).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlparse

from core_context import can_see_deal
from payments import factory_key
from trucks import REQUEST_STEP, VEHICLES, number

log = logging.getLogger("entryx.logistics_request")
USE_FORM = "Заявку на логистику соберите в приложении: откройте карточку этой задачи."

# Задача менеджеру, когда без ссылки 2ГИС заявку не отправить. Этап она не держит.
GIS_STEP = {
    "id": "3/2gis", "role": "manager", "card": "3", "blocking": False, "due_days": 1,
    "head": "Шаг 3 · Заявка на логистику", "title": "Добавить ссылку 2ГИС",
    "ask": "{deal}: {managerName|Данил}, без ссылки 2ГИС машину на объект не заказать. Вставь ссылку на точку разгрузки.",
    "fields": [{"key": "gisLink", "label": "Ссылка 2ГИС", "link": True, "hint": "https://2gis.kz/astana/geo/…",
                "pattern": r"(?:[\s\S]*\s)?(https?://)?([\w-]+\.)*2gis\.[a-z]+(/\S*)?(?:\s[\s\S]*)?",
                "pattern_hint": "нужна ссылка из 2ГИС"}],
    "options": [{"label": "Сохранить", "save": True, "reply": "Ссылка в сделке, снабженец может отправлять заявку."}],
}


def loading_rows(points: list[dict]) -> list[str]:
    """Заказы в порядке погрузки: точки по очереди, внутри точки — строки по очереди."""
    return [row["deal"] for point in points for row in point["rows"]]


def default_unload(points: list[dict]) -> list[str]:
    """Порядок разгрузки, обратный погрузке: кто грузится последним, выгружается первым."""
    return list(dict.fromkeys(reversed(loading_rows(points))))


def order_conflicts(points: list[dict], unload: list[str]) -> list[tuple[str, str]]:
    """Пары (A, B): A грузится раньше B, но и выгружается раньше — лежит глубже, до него не добраться.
    Заказ, который грузят на двух заводах с чужим грузом между ними, даёт такую пару при любом порядке."""
    place = {deal: i for i, deal in enumerate(unload)}
    loading = loading_rows(points)
    found: dict[tuple[str, str], None] = {}
    for i, first in enumerate(loading):
        for second in loading[i + 1:]:
            if first != second and place[first] < place[second]:
                found[(first, second)] = None
    return list(found)


def gis_link(deal: dict) -> str:
    """Ссылка 2ГИС из сделки или пусто, если там не она. «Поделиться» вставляет перед ссылкой название места."""
    for word in str(deal.get("gisLink") or "").split():
        parsed = urlparse(word if "://" in word else "https://" + word)
        if "2gis" in (parsed.hostname or "").split("."):
            return parsed.geturl()
    return ""


class LogisticsRequests:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.store = engine.store
        with self.store.lock:
            self.store.db.execute("create table if not exists logistics_request("
                                  "no integer primary key autoincrement, truck_id text unique not null,"
                                  " author text, at text)")
            self.store.db.commit()

    @property
    def crm(self):
        return self.engine.crm

    @property
    def trucks(self):
        return self.engine.trucks

    # --- кто ждёт заявку ---------------------------------------------------------
    def open_request_task(self, deal_id: str) -> str | None:
        """Открытая задача «Отправить заявку на логистику» этой сделки."""
        for task_id, spec in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            step = json.loads(spec or "{}")
            if step.get("id") == REQUEST_STEP and not step.get("branch"):
                return task_id
        return None

    def uses_form(self, task_id: str) -> bool:
        """Эту задачу закрывают формой заявки, а не кнопкой карточки. Заказы старых фур доезжают по-старому."""
        row = self.store.task_row(task_id)
        return bool(row and task_id == self.open_request_task(row[1])
                    and not self.trucks.of_deal(row[1]) and not self.trucks.loaded_in(row[1]))

    def waiting(self) -> dict[str, dict]:
        """Сделки, которые стоят на заявке на логистику и видны этому сотруднику."""
        out = {}
        for deal in self.crm.list("opportunities"):
            deal_id = deal["id"]
            if (self.open_request_task(deal_id) and self.trucks.active(deal_id)
                    and not self.trucks.loaded_in(deal_id) and not self.trucks.of_deal(deal_id)
                    and can_see_deal(self.engine, deal_id)):
                # Завод и число дверей бывают ещё только в документах сделки.
                found = self.engine.found(deal)
                out[deal_id] = {**deal, **{k: found[k] for k in ("factory", "doorsCount")
                                           if found.get(k) and not deal.get(k)}}
        return out

    def _brief(self, deal: dict) -> dict:
        return {"id": deal["id"], "name": self.trucks.name(deal), "manager": self.manager(deal),
                "factory": str(deal.get("factory") or ""), "doors": int(number(deal.get("doorsCount"))),
                "address": str(deal.get("objectAddress") or ""), "gis": gis_link(deal),
                "asked": bool(self._gis_task(deal["id"]))}

    def manager(self, deal: dict) -> str:
        from engine import PROCESS
        return self.trucks.manager(deal) or PROCESS["roles"]["manager"]["person"]

    def _gis_task(self, deal_id: str) -> str | None:
        for task_id, spec in self.store.db.execute(
                "select id, spec from task where deal_id=? and done=0", (deal_id,)).fetchall():
            if json.loads(spec or "{}").get("id") == GIS_STEP["id"]:
                return task_id
        return None

    def ask_gis(self, task_id: str, deal_id: str) -> dict:
        """«Попросить менеджера добавить 2GIS»: задача менеджеру той сделки, где нет ссылки."""
        self._origin(task_id)
        deal = self.waiting().get(deal_id)
        if not deal:
            raise ValueError("Этот заказ больше не ждёт заявку на логистику.")
        if gis_link(deal):
            raise ValueError("Ссылка 2ГИС в сделке уже есть.")
        if not self._gis_task(deal_id):
            from engine import STAGES
            stage_key, wave, _ = self.store.deal(deal_id)
            self.engine.create_tasks(deal, STAGES[stage_key], wave, [GIS_STEP])
        return {"ok": True, "reply": f"Задача поставлена: {self.manager(deal)} добавит ссылку 2ГИС."}

    def _origin(self, task_id: str) -> str:
        row = self.store.task_row(task_id)
        if not row or task_id != self.open_request_task(row[1]):
            raise ValueError("Заявку собирают из открытой задачи «Отправить заявку на логистику».")
        return row[1]

    def form(self, task_id: str) -> dict:
        """С чего начинается заявка: текущий заказ в первой точке и все, кого можно добавить."""
        origin = self._origin(task_id)
        waiting = self.waiting()
        if origin not in waiting:
            raise ValueError("По этой сделке заявку уже отправили.")
        deals = [self._brief(d) for d in waiting.values()]
        mine = next(d for d in deals if d["id"] == origin)
        factories: dict[str, str] = {}
        # Вторым заводом заказа может быть тот, чьих заказов сейчас никто не ждёт: берём заводы всех сделок.
        for d in [mine, *deals, *self.crm.list("opportunities")]:
            if d.get("factory"):
                factories.setdefault(factory_key(d["factory"]), str(d["factory"]))
        for d in deals:  # «ТОО Гладиум» и «Гладиум» — один завод: в форме одно название
            if d["factory"]:
                d["factory"] = factories[factory_key(d["factory"])]
        return {"origin": origin, "others": len(deals) - 1, "factories": list(factories.values()),
                "deals": sorted(deals, key=lambda d: d["name"]),
                "vehicles": [{"key": k, "label": v} for k, v in VEHICLES.items()],
                "points": [{"factory": mine["factory"], "rows": [{"deal": origin, "doors": mine["doors"]}]}]}

    # --- проверки ----------------------------------------------------------------
    def check(self, task_id: str, draft: dict) -> dict:
        """Всё, что показывают экраны: итог, порядок разгрузки и что мешает отправить."""
        self._origin(task_id)
        waiting = self.waiting()
        errors: list[str] = []
        if draft.get("vehicle") not in VEHICLES:
            errors.append("Выберите тип машины.")
        date = str(draft.get("date") or "").strip()
        if not date:
            errors.append("Укажите желаемую дату погрузки.")
        else:
            from engine import calendar_date
            try:
                date = calendar_date(date)
            except ValueError as exc:
                errors.append(str(exc))

        points, used, factories = [], {}, set()
        for index, point in enumerate(draft.get("points") or [], 1):
            factory = str(point.get("factory") or "").strip()
            key = factory_key(factory)
            if not factory:
                errors.append(f"Точка погрузки {index}: выберите завод.")
            elif key in factories:
                errors.append(f"Завод «{factory}» уже есть в другой точке погрузки.")
            factories.add(key)
            rows = []
            for row in point.get("rows") or []:
                deal = waiting.get(str(row.get("deal") or ""))
                if not deal:
                    errors.append(f"Точка погрузки {index}: этот заказ больше не ждёт заявку на логистику.")
                    continue
                name = self.trucks.name(deal)
                doors = number(row.get("doors"))
                if doors < 1 or doors != int(doors):
                    errors.append(f"{name}: укажите, сколько дверей грузить.")
                    continue
                rows.append({"deal": deal["id"], "doors": int(doors)})
                used[deal["id"]] = used.get(deal["id"], 0) + int(doors)
            if not rows:
                errors.append(f"Точка погрузки {index}: добавьте заказ или уберите точку.")
            points.append({"factory": factory, "rows": rows})
        if not used:
            errors.append("Добавьте в заявку хотя бы один заказ.")
        # Заказ можно грузить на нескольких заводах, но часть его — обязательно у своего поставщика.
        supplier = {d: factory_key(str(waiting[d].get("factory") or "")) for d in used}
        at_home = {r["deal"] for p in points for r in p["rows"] if factory_key(p["factory"]) == supplier[r["deal"]]}
        for point in points:
            for row in point["rows"]:
                if point["factory"] and row["deal"] not in at_home:
                    errors.append(f"{self.trucks.name(waiting[row['deal']])}: поставщик не «{point['factory']}».")

        partial = []
        for deal_id, doors in used.items():
            name = self.trucks.name(waiting[deal_id])
            total = int(number(waiting[deal_id].get("doorsCount")))
            if not total:
                errors.append(f"{name}: в сделке не указано число дверей.")
            elif doors > total:
                errors.append(f"{name}: в заказе только {total} дверей.")
            elif doors < total:
                partial.append({"deal": deal_id, "name": name, "going": doors, "rest": total - doors})

        points_valid = [p for p in points if p["rows"]]
        unload = [str(d) for d in draft.get("unload") or []]
        if sorted(unload) != sorted(used):  # состав поменяли после того, как расставили порядок
            unload = default_unload(points_valid)
        name_of = {d: self.trucks.name(waiting[d]) for d in used}
        conflicts = [{"first": a, "second": b, "message":
                      f"{name_of[a]} грузится раньше {name_of[b]}, но выгружается раньше. {name_of[a]} будет лежать "
                      f"глубже — до него не добраться. Поменяйте местами {name_of[a]} и {name_of[b]} в разгрузке "
                      "или в погрузке."}
                     for a, b in order_conflicts(points_valid, unload)]
        stops, missing = [], []
        for deal_id in unload:
            brief = self._brief(waiting[deal_id])
            stops.append({**brief, "doors": used[deal_id]})
            if not brief["gis"]:
                missing.append({"deal": deal_id, "name": brief["name"], "manager": brief["manager"],
                                "message": f"В сделке {brief['name']} нет ссылки 2GIS. Без адреса заявку не отправить."})
        return {"date": date, "points": points, "unload": stops, "doors": sum(used.values()), "deals": len(used),
                "factories": len(points), "loading": [name_of[d] for d in dict.fromkeys(loading_rows(points_valid))],
                "errors": errors, "conflicts": conflicts, "missing_gis": missing, "partial": partial,
                "can_send": not (errors or conflicts or missing)}

    # --- отправка ----------------------------------------------------------------
    def send(self, task_id: str, draft: dict, author: str = "", files_dir=None, public_url: str = "") -> dict:
        """«Отправить Руслану»: заявка создана, у всех её заказов задача заявки закрыта.
        Заказ, взятый не целиком, делится: едет он сам, остаток — новой сделкой (bridge/deal_split.py)."""
        origin = self._origin(task_id)
        result = self.check(task_id, draft)
        problems = result["errors"] + [c["message"] for c in result["conflicts"]] \
            + [m["message"] for m in result["missing_gis"]]
        if problems:
            raise ValueError(problems[0])
        from engine import step_of
        step, deal = step_of(self.store.task_row(task_id)), self.crm.get("opportunities", origin) or {}
        if not self.engine.available(step, deal):
            raise ValueError(f"Эта задача запланирована на {self.engine.available_on(step, deal).strftime('%d.%m.%Y')}.")

        members = [stop["id"] for stop in result["unload"]]
        parts = self.engine.parts
        waiting = self.waiting()
        splits: list[dict] = []
        try:
            for item in result["partial"]:
                splits.append(parts.create(waiting[item["deal"]], item["going"], item["going"] + item["rest"]))
        except Exception as exc:
            log.exception("split failed, request is not sent")
            for split in splits:
                parts.cancel(split)
            raise ValueError("Не получилось разделить сделку: CRM не ответила. Заявка не отправлена, "
                             "нажмите ещё раз.") from exc
        truck_id = os.urandom(6).hex()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.store.lock:
            db = self.store.db
            try:
                no = db.execute("insert into logistics_request(truck_id, author, at) values (?,?,?)",
                                (truck_id, author, now)).lastrowid
                data = {"request": f"ЛГ-{no:03d}", "vehicle": draft["vehicle"], "origin": origin,
                        "points": result["points"], "splits": splits,
                        "stops": [{"deal": s["id"], "address": s["address"], "gis": s["gis"]} for s in result["unload"]]}
                db.execute("insert into truck(id, home, no, factory, load_date, capacity, composed, data, at)"
                           " values (?,?,?,?,?,?,1,?,?)",
                           (truck_id, members[0], no, result["points"][0]["factory"], result["date"], result["doors"],
                            json.dumps(data, ensure_ascii=False), now))
                for pos, stop in enumerate(result["unload"], 1):
                    db.execute("insert into cargo values (?,?,?,?,?)", (truck_id, stop["id"], stop["doors"], pos, ""))
                for split in splits:
                    parts.write(db, split)
                db.commit()
            except Exception:
                db.rollback()
                for split in splits:
                    parts.cancel(split)
                raise
        # Сделка, из которой отправили, — последней: пока открыта её карточка, человек может нажать ещё раз.
        for deal_id in sorted(members, key=lambda d: d == origin):
            try:
                parts.complete(deal_id, files_dir, public_url)
                self.finish(deal_id)
            except Exception:  # CRM не ответила: заявка уже создана, закрытие доделает опрос
                log.exception("request %s: deal %s not closed yet", data["request"], deal_id)
        return self.result(truck_id)

    def of_deal(self, deal_id: str) -> str | None:
        """Фура-заявка, в которой едет сделка."""
        return next((t for t in self.trucks.loaded_in(deal_id) if self.trucks.request_no(t)), None)

    def finish(self, deal_id: str) -> None:
        """Сделка уже в отправленной заявке, а задача заявки ещё открыта — закрываем как выполненную."""
        truck_id = self.of_deal(deal_id)
        task_id = truck_id and self.open_request_task(deal_id)
        if not task_id:
            return
        truck = self.trucks.get(truck_id)
        name = truck["data"]["request"]
        deal = self.crm.get("opportunities", deal_id) or {}
        if not deal.get("id"):
            return
        # Пустые поля заявки бот заполняет из документов, как делал на карточке одной сделки.
        found = {k: v for k, v in self.engine.found(deal).items() if v and not deal.get(k)}
        self.crm.update("opportunities", deal_id, {**found, "truckCount": VEHICLES[truck["data"]["vehicle"]],
                                                   "trucksPlanned": "1"})
        self.engine.close_twin(task_id, f"отправлена заявка на логистику {name}")
        role = self.store.task_row(task_id)[4]
        sent_here = deal_id == truck["data"]["origin"]
        reply = f"Заявка {name} ушла Руслану." if sent_here else \
            f"Закрыто автоматически: заказ едет по заявке {name}."
        self.store.save_answer(task_id, deal_id, role, "Отправить Руслану", reply,
                               {"checks": [], "fields": {}, "files": [], "sign": None, "reason": "", "pri": True,
                                "request": name, "truck": truck_id, "auto": not sent_here})
        self.store.log(deal_id, "group", f"В группу: Заявка на логистику {name} подана")
        self.trucks.sync_deals(truck_id)
        self.trucks.money_options(deal_id)
        self.engine.on_task_done(task_id)

    def _split_card(self, split: dict) -> dict:
        """Что показать на схеме деления: общее для обеих частей и текущая задача каждой."""
        from engine import DOC_TYPES
        deal = self.crm.get("opportunities", split["source"]) or {}
        docs = dict.fromkeys(DOC_TYPES.get(d["kind"], d["kind"]) for d in self.store.docs(split["source"])
                             if d["kind"] != "other")
        return {"order": str(deal.get("orderNumber") or ""), "manager": self.manager(deal),
                "address": str(deal.get("objectAddress") or ""), "documents": list(docs),
                "going_task": self._next_title(split["source"]), "rest_task": self._next_title(split["new"])}

    def _next_title(self, deal_id: str) -> str:
        for (spec,) in self.store.db.execute(
                "select spec from task where deal_id=? and done=0 and blocking=1 order by rowid", (deal_id,)).fetchall():
            if title := json.loads(spec or "{}").get("title"):
                return title
        return ""

    def _sent_card(self, truck: dict, cargo: list[dict], names: dict[str, str]) -> list[dict]:
        """Короткая карточка отправившему: как в строках Руслана, но разгрузка цепочкой и дата словами."""
        rows = {r["label"]: r["value"] for r in self.trucks.request_rows(truck["id"])}
        months = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
                  "октября", "ноября", "декабря")
        _, month, day = truck["load_date"].split("-")
        unload = " → ".join(f"{i}. {names[c['deal_id']]}" for i, c in enumerate(cargo, 1))
        return [{"label": label, "value": value} for label, value in (
            ("Машина", rows["Машина"].replace(" ", ", ", 1)), ("Дата", f"{int(day)} {months[int(month) - 1]}"),
            ("Погрузка", rows["Погрузка по заводам"]), ("Разгрузка", unload), ("Всего", rows["Всего"]))]

    def result(self, truck_id: str) -> dict:
        """Экран «Отправлено»: карточка заявки и что изменилось."""
        truck = self.trucks.get(truck_id)
        data = truck["data"]
        cargo = self.trucks.cargo(truck_id)
        names = {c["deal_id"]: self.trucks.base_name(self.trucks.deal(c["deal_id"])) for c in cargo}
        splits = [{**{k: s[k] for k in ("going", "rest", "total")}, "deal": s["source"], "rest_deal": s["new"],
                   "name": names.get(s["source"], ""), **self._split_card(s)} for s in data.get("splits") or []]
        divided = {s["deal"] for s in splits}
        return {"id": truck_id, "number": data["request"], "card": self._sent_card(truck, cargo, names),
                "instead_of": len(cargo), "closed": sorted(names[d] for d in names if d != data["origin"]),
                "moved": sorted(names[d] for d in names if d not in divided), "split": splits,
                "pending": [names[d] for d in names if self.open_request_task(d)]}
