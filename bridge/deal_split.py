"""Частичная отгрузка: сделка делится на «N из M» (едет) и остаток (ждёт на заявке на логистику).

Едет сама сделка: у неё остаются все задачи, она входит в заявку, меняются только название и число дверей.
Остаток — новая сделка в CRM: те же поля, документы, история и ответы, свои задачи. Номер заказа общий,
счета и суммы копируются без пересчёта.

Порядок, чтобы деление не осталось на полпути:
1. `create` — запись «готовится» и новая сделка в CRM. Не вышло — всё убираем, заявка не отправлена.
2. `write` — состояние новой сделки в базе моста, в той же транзакции, что и заявка.
3. `complete` — файлы, название исходной и открытые задачи. Оборвалось — доделает следующий опрос.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from deal_names import part_name

log = logging.getLogger("entryx.split")

# Стандартные поля сделки Twenty, которые переносим вместе с полями процесса.
STANDARD = ("amount", "closeDate", "companyId", "pointOfContactId", "ownerId")
# Что у частей своё и в копию не идёт.
OWN = ("name", "stage", "doorsCount", "cargoDescription", "tripInfo", "truckCount", "trucksPlanned",
       "advanceCredited", "nowOn", "nextStep", "processStatus")
# Таблицы моста, где строки привязаны к сделке: копируются в новую часть как есть.
BY_DEAL = ("sales_record", "pto_launch", "document_alias", "document_alias_history")


def amount(value) -> Decimal:
    try:
        return Decimal(str(value or "0").replace(" ", "").replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return Decimal(0)


class DealParts:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.store = engine.store
        with self.store.lock:
            self.store.db.execute("create table if not exists deal_part(deal_id text primary key, root text not null,"
                                  " total integer not null, state text not null, data text not null default '{}')")
            self.store.db.commit()

    @property
    def crm(self):
        return self.engine.crm

    def get(self, deal_id: str) -> dict | None:
        row = self.store.db.execute("select deal_id, root, total, state, data from deal_part where deal_id=?",
                                    (deal_id,)).fetchone()
        if not row:
            return None
        return {"deal_id": row[0], "root": row[1], "total": row[2], "state": row[3], "data": json.loads(row[4])}

    def _save(self, deal_id: str, root: str, total: int, state: str, data: dict) -> None:
        with self.store.lock:
            self.store.db.execute("insert or replace into deal_part values (?,?,?,?,?)",
                                  (deal_id, root, total, state, json.dumps(data, ensure_ascii=False)))
            self.store.db.commit()

    def pending(self, deal_id: str) -> bool:
        """Новая часть, которую ещё не записали в базу моста: процесс по ней не запускаем."""
        part = self.get(deal_id)
        return bool(part and part["state"] == "pending")

    def family(self, deal_id: str) -> list[str]:
        """Все части того же заказа."""
        part = self.get(deal_id)
        if not part:
            return []
        return [r[0] for r in self.store.db.execute(
            "select deal_id from deal_part where root=? and state<>'pending'", (part["root"],))]

    # --- деление -----------------------------------------------------------------
    def create(self, deal: dict, going: int, doors: int) -> dict:
        """Завести в CRM сделку на остаток. `doors` — сколько дверей в сделке сейчас, `going` — сколько едет."""
        from engine import PROCESS
        part = self.get(deal["id"])
        root, total = (part["root"], part["total"]) if part else (deal["id"], doors)
        rest = doors - going
        copied = [*STANDARD, *PROCESS["flags"], *PROCESS["fields"]]
        body = {k: deal[k] for k in copied if k not in OWN and deal.get(k) not in (None, "")}
        body.update(id=str(uuid.uuid4()), name=part_name(deal.get("name"), rest, total), stage=deal["stage"],
                    doorsCount=str(rest))
        split = {"source": deal["id"], "new": body["id"], "root": root, "total": total, "going": going, "rest": rest,
                 "source_name": part_name(deal.get("name"), going, total), "name": body["name"]}
        self._save(split["new"], root, total, "pending", {})
        try:
            created = self.crm.create("opportunities", body)
        except Exception:
            self.cancel(split)
            raise
        if created["id"] != split["new"]:  # CRM выдала свой номер записи
            self._drop(split["new"])
            split["new"] = created["id"]
            self._save(split["new"], root, total, "pending", {})
        return split

    def _drop(self, deal_id: str) -> None:
        with self.store.lock:
            self.store.db.execute("delete from deal_part where deal_id=? and state='pending'", (deal_id,))
            self.store.db.commit()

    def cancel(self, split: dict) -> None:
        """Заявка не отправилась: убираем заведённую копию."""
        try:
            if self.crm.get("opportunities", split["new"]).get("id"):
                self.crm.delete("opportunities", split["new"])
        except Exception:  # запись «готовится» остаётся — по этой копии бот ничего не будет делать
            log.exception("split %s: copy %s not removed from CRM", split["source"], split["new"])
            return
        self._drop(split["new"])

    def write(self, db, split: dict) -> None:
        """Состояние новой части в базе моста. Без commit: пишется вместе с заявкой."""
        source, new = split["source"], split["new"]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        stage, wave, _ = self.store.deal(source)
        db.execute("insert or replace into deal(id, stage, wave, held) values (?,?,?,null)", (new, stage, wave))
        db.execute("insert into event(deal_id, at, kind, text) select ?, at, kind, text from event"
                   " where deal_id=? order by id", (new, source))
        db.execute("insert into event(deal_id, at, kind, text) values (?,?,?,?)",
                   (new, now, "stage", f"Остаток после деления: {split['rest']} из {split['total']} дверей"
                                       " ждут следующую машину"))
        tasks: dict[str, str] = {}
        open_steps = []
        rows = db.execute("select id, stage, wave, role, card, blocking, done, due, spec, at from task"
                          " where deal_id=? order by rowid", (source,)).fetchall()
        for task_id, t_stage, t_wave, role, card, blocking, done, due, spec, at in rows:
            if not done:
                open_steps.append({"stage": t_stage, "wave": t_wave, "step": json.loads(spec or "{}")})
                continue
            tasks[task_id] = copy = str(uuid.uuid4())
            db.execute("insert into task(id, deal_id, stage, wave, role, card, blocking, done, due, spec, at)"
                       " values (?,?,?,?,?,?,?,?,?,?,?)",
                       (copy, new, t_stage, t_wave, role, card, blocking, done, due, spec, at))
            db.execute("insert into answer select ?, ?, role, at, label, reply, data from answer where task_id=?",
                       (copy, new, task_id))
            if self._has_table(db, "delivery_report"):
                db.execute("insert or ignore into delivery_report select ?, sources, result from delivery_report"
                           " where task_id=?", (copy, task_id))
        for table in BY_DEAL:
            self._copy_rows(db, table, source, new)
        data = {"source": source, "source_name": split["source_name"], "going": split["going"],
                "rest": split["rest"], "tasks": tasks, "open": open_steps, "docs": {}}
        db.execute("insert or replace into deal_part values (?,?,?,?,?)",
                   (new, split["root"], split["total"], "copying", json.dumps(data, ensure_ascii=False)))
        db.execute("insert or replace into deal_part values (?,?,?,?,?)",
                   (source, split["root"], split["total"], "done", json.dumps({"rest_deal": new})))
        db.execute("insert into event(deal_id, at, kind, text) values (?,?,?,?)",
                   (source, now, "group", f"В группу: Сделка разделена: {split['going']} из {split['total']} дверей"
                                          f" едут, {split['rest']} ждут следующую машину"))

    @staticmethod
    def _has_table(db, name: str) -> bool:
        return bool(db.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone())

    def _copy_rows(self, db, table: str, source: str, new: str) -> None:
        if not self._has_table(db, table):
            return
        columns = [c[1] for c in db.execute(f"pragma table_info({table})")]
        for row in db.execute(f"select * from {table} where deal_id=?", (source,)).fetchall():
            values = dict(zip(columns, row))
            values["deal_id"] = new
            if "id" in values:
                values["id"] = str(uuid.uuid4())
            db.execute(f"insert or ignore into {table}({','.join(columns)}) values ({','.join('?' * len(columns))})",
                       [values[c] for c in columns])

    def complete(self, deal_id: str, files_dir=None, public_url: str = "") -> bool:
        """Доделать деление, в котором участвует сделка. True — что-то изменилось."""
        part = self.get(deal_id)
        if part and part["data"].get("rest_deal"):  # исходная: доделываем её новую часть
            part = self.get(part["data"]["rest_deal"])
        if not part or part["state"] != "copying":
            return False
        from engine import STAGES
        new, data = part["deal_id"], part["data"]
        source = data["source"]
        if not self.crm.get("opportunities", source).get("id") or not self.crm.get("opportunities", new).get("id"):
            return False
        self.crm.update("opportunities", source, {"name": data["source_name"], "doorsCount": str(data["going"]),
                                                  "cargoDescription": ""})
        self._copy_accounts(source, new, data["tasks"])
        for doc in self.store.docs(source):
            if doc["id"] in data["docs"]:
                continue
            copies = self.engine.copy_doc(doc, source, new, data["tasks"].get(doc["task_id"], ""), files_dir,
                                          public_url)
            data["docs"][doc["id"]] = copies[0]["id"] if copies else ""
            if copies:
                self._copy_reading(doc["id"], copies[0]["id"])
            self._save(new, part["root"], part["total"], "copying", data)
        deal = self.crm.get("opportunities", new)
        for item in data["open"]:
            step = item["step"]
            if not self._has_open(new, step):
                self.engine.create_tasks(deal, STAGES[item["stage"]], item["wave"], [step])
        self._save(new, part["root"], part["total"], "done", {"source": source})
        return True

    def _has_open(self, deal_id: str, step: dict) -> bool:
        for (spec,) in self.store.db.execute("select spec from task where deal_id=? and done=0", (deal_id,)):
            have = json.loads(spec or "{}")
            if (have.get("id"), have.get("branch")) == (step.get("id"), step.get("branch")):
                return True
        return False

    def _copy_reading(self, old: str, new: str) -> None:
        """Прочитанный текст файла: копию не гоним через модель заново."""
        with self.store.lock:
            if self._has_table(self.store.db, "doc_read"):
                self.store.db.execute(
                    "insert or replace into doc_read(doc_id, status, summary, text, error, attempts, at, run)"
                    " select ?, status, summary, text, error, attempts, at, run from doc_read where doc_id=?",
                    (new, old))
                self.store.db.commit()

    def _copy_accounts(self, source: str, new: str, tasks: dict[str, str]) -> None:
        """Кто выполнял задачи: по этим назначениям сотрудник видит и новую часть."""
        accounts = getattr(self.engine, "accounts", None)
        if not accounts:
            return
        with accounts.connect() as db:
            for old, copy in tasks.items():
                db.execute("insert or ignore into core_assignments select ?, ?, role, login, at from core_assignments"
                           " where task_id=?", (copy, new, old))

    # --- аванс заказчика -------------------------------------------------------
    def credit_advance(self, deal_id: str) -> None:
        """Аванс выставлен на весь заказ, а счёт за отгрузку у каждой части свой: аванс зачитываем один раз.
        В сделку пишем, сколько аванса уже ушло в счета других частей."""
        others = [d for d in self.family(deal_id) if d != deal_id]
        deal = self.crm.get("opportunities", deal_id)
        advance = amount(deal.get("customerAdvanceSum"))
        if not others or not advance:
            return
        used = Decimal(0)
        for other_id in others:
            other = self.crm.get("opportunities", other_id)
            left = max(advance - amount(other.get("advanceCredited")), Decimal(0))
            used += min(left, amount(other.get("shipmentCustomerInvoiceSum")))
        used = min(used, advance)
        value = str(int(used) if used == used.to_integral_value() else used)
        self.crm.update("opportunities", deal_id, {"advanceCredited": value})
