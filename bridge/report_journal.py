"""События, которых нет в старом журнале процесса. Время хранится в UTC."""

import json
from datetime import date, datetime, timedelta, timezone

SALES_REASONS = ("Цена", "Срок поставки", "Ушли к конкуренту", "Нет бюджета", "Не прошли стандарты заказчика")
SUPPLY_REASONS = (
    "Объект заморожен",
    "У объекта нет денег",
    "Заказчик перенёс сроки",
    "Заказчик отказался от части позиций",
    "Срыв срока заводом",
    "Ошибка в спецификации",
)
PLANS = ("productionDue", "borderDate", "readyDate", "paymentDue")


def setup(db):
    db.executescript("""
        create table if not exists metric_fact(kind text,key text,body text,actor text,at text,primary key(kind,key));
        create table if not exists metric_event(
            id integer primary key, at text not null, deal_id text not null, task_id text,
            kind text not null, data text not null);
        create index if not exists metric_task on metric_event(task_id,kind);
        create index if not exists metric_deal on metric_event(deal_id,kind);
        create unique index if not exists metric_first on metric_event(task_id,kind)
            where kind in ('open','closed','assigned');
    """)


def record(store, deal_id, kind, task_id=None, **data):
    with store.lock:
        store.db.execute(
            "insert or ignore into metric_event(at,deal_id,task_id,kind,data) values(?,?,?,?,?)",
            (
                datetime.now(timezone.utc).isoformat(),
                deal_id,
                task_id,
                kind,
                json.dumps(data, ensure_ascii=False, default=str),
            ),
        )
        store.db.commit()


def observe(store, deal, reason=None):
    values = {k: deal[k] for k in PLANS if deal.get(k)}
    if not values:
        return
    with store.lock:
        prev = store.db.execute(
            "select data from metric_event where deal_id=? and kind='plan' order by id desc limit 1",
            (deal["id"],),
        ).fetchone()
        old = json.loads(prev[0])["values"] if prev else {}
        if {**old, **values} != old:
            record(store, deal["id"], "plan", values={**old, **values}, reason=reason)


def waiting(store, task_id):
    row = store.db.execute(
        "select kind from metric_event where task_id=? and kind in ('wait','resume') order by id desc limit 1",
        (task_id,),
    ).fetchone()
    return bool(row and row[0] == "wait")


def action(store, task_id, kind):
    with store.lock:
        row = store.db.execute("select deal_id from task where id=? and done=0", (task_id,)).fetchone()
        if not row or kind not in ("open", "wait", "resume"):
            raise ValueError("Нет открытой задачи или неизвестно действие")
        record(store, row[0], "open", task_id)
        if kind != "open" and waiting(store, task_id) != (kind == "wait"):
            record(store, row[0], kind, task_id)
        return waiting(store, task_id)


def checked(store, row, slot, result):
    if not slot or not isinstance(result.get("ok"), bool):
        return
    issues = [*(result.get("ask") or []), *(result.get("unknown") or []), *(result.get("problems") or [])]
    amounts = ("factoryBillSum", "customerContractSum", "transportCost", "loadersCost")
    record(
        store,
        row[1],
        "check",
        row[0],
        slot=slot,
        ok=result["ok"] and not issues,
        items=issues,
        proposed={k: v for k, v in (result.get("prefill") or {}).items() if k in amounts},
    )


def reasons(stage):
    return SALES_REASONS if stage.startswith("SALES_") else SUPPLY_REASONS


def outcome(engine, stage, target, reason, fields):
    if target not in ("OTLOZHENA", "OTMENENA"):
        return None
    if fields.get("lossReason") not in reasons(stage) or not (reason or "").strip():
        raise ValueError("Выберите причину из списка и напишите комментарий в карточке задачи.")
    result = dict(category=fields["lossReason"], comment=reason, stage=target, previous=stage)
    if target == "OTLOZHENA":
        try:
            day = date.fromisoformat(str(fields.get("returnDate")))
        except ValueError:
            raise ValueError("Укажите дату возврата сделки.") from None
        if day <= datetime.now(timezone(timedelta(hours=5))).date():
            raise ValueError("Дата возврата должна быть в будущем.")
        login = fields.get("returnOwner")
        if not login or not any(p["login"] == login for p in owners(engine)):
            raise ValueError("Выберите ответственного за возврат.")
        result.update(day=day.isoformat(), owner=login)
    return result


def owners(engine):
    if getattr(engine, "accounts", None):
        return [
            dict(login=p["login"], name=p["name"])
            for p in engine.accounts.list()
            if p["active"] and "admin" not in p["roles"]
        ]
    from engine import PROCESS

    return [dict(login=k, name=v["person"]) for k, v in PROCESS["roles"].items()]
