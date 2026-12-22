"""Данные для вкладки «Трекер» — ТРЕКЕР ДЛЯ АДМИНА (решение Юсупа 18.12).

Где каждая сделка, на ком она, что дальше, что горит, история. Дальше развивается под администратора."""

from __future__ import annotations

import os
from datetime import datetime, timezone

from chat_views import clean_title
from core_context import task_person
from engine import PROCESS, STAGES, Engine, step_of
from twenty import Twenty

PHASES = PROCESS.get("phases", [])
PHASE_OF = {key: i for i, ph in enumerate(PHASES) for key in ph["stages"]}
SERVICE = {s["key"] for s in PROCESS["stages"] if s.get("service")}
FINAL = "OPLACHENO"
# Адрес Twenty для ссылок в браузере (TWENTY_URL — внутренний, по нему мост читает CRM).
CRM_URL = (os.getenv("CRM_PUBLIC_URL") or os.getenv("TWENTY_PUBLIC_URL") or "http://localhost:3000").rstrip("/")


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def _person(role: str) -> dict:
    r = PROCESS["roles"][role]
    return {"person": r["person"], "role_name": r["name"], "role": role}


def history(events):
    """Collapse workflow echoes of one answer, keeping actor, role and reason."""
    rows = []
    answer = None
    for at, kind, text in reversed(events):
        if answer and (_parse(at) - _parse(answer['at'])).total_seconds() <= 30:
            if kind == 'actor' and '«'+text.partition(': ')[2]+'»' in answer['text']:
                answer['text'] += ' · ' + text.partition(': ')[0]
                answer = None
                continue
            if kind == 'done' and text.partition(' подтвердил')[0] == answer['text'].partition(':')[0]:
                continue
        row = dict(at=at, kind=kind, text=text)
        if kind in ('answer', 'problem'):
            answer = row
        rows.append(row)
    return rows[::-1]


def tracker(crm: Twenty, engine: Engine) -> dict:
    now = datetime.now(timezone.utc)
    store = engine.store
    deals_out = []
    for deal in crm.list("opportunities"):
        key = deal.get("stage")
        if key not in STAGES:
            continue
        stage = STAGES[key]
        _, wave, held = store.deal(deal["id"])
        rows = store.db.execute(
            "select id, role, card, blocking, stage, wave from task where deal_id=? and done=0", (deal["id"],)
        ).fetchall()
        now_items, side_items, overdue = [], [], False
        for task_id, role, card, blocking, st, wv in rows:
            try:
                task = crm.get("tasks", task_id)
            except RuntimeError:
                continue
            if not task or task.get("status") == "DONE":
                continue
            due = _parse(task.get("dueAt"))
            late = bool(due and due < now)
            item = {**_person(role), "person": task_person(engine, task_id, role),
                    "card": card, "title": clean_title(task.get("title")),
                    "due": due.date().isoformat() if due else None, "late": late,
                    "stage_label": STAGES[st]["label"] if st in STAGES else st}
            if blocking and st == key and wv == wave:
                now_items.append(item)
                overdue = overdue or late
            else:
                item["leftover"] = bool(blocking and st != key)
                side_items.append(item)
        nxt = [
            {**_person(s["role"]), "card": s["card"]}
            for w in stage.get("waves", [])[wave + 1:] for s in w if engine.needed(deal, s)
        ]
        if key == FINAL:
            status = "closed"
        elif key in SERVICE:
            status = "service"
        elif held:
            status = "stop"
        elif overdue:
            status = "late"
        else:
            status = "ok"
        since = _parse(store.stage_since(deal["id"])) if store.deal(deal["id"])[0] == key else None
        if since and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        amount = deal.get("amount") or {}
        deals_out.append({
            "id": deal["id"], "name": deal.get("name"), "stage": key, "stage_label": stage["label"],
            "phase": PHASE_OF.get(key), "status": status, "held": held,
            "days_on_stage": (now - since).days if since and now >= since else None,
            "since": since.isoformat() if since else None,
            "amount": round(amount["amountMicros"] / 1_000_000) if amount.get("amountMicros") else None,
            "currency": amount.get("currencyCode"),
            "factory": deal.get("factory"), "doors": deal.get("doorsCount"), "address": deal.get("objectAddress"),
            "flags": [PROCESS["flags"][f] for f in PROCESS["flags"] if deal.get(f)],
            "now": now_items, "side": side_items, "next": nxt,
            "next_stage": STAGES[stage["next"]]["label"] if stage.get("next") else None,
            "events": history(store.events(deal["id"])),
            "crm_url": f"{CRM_URL}/object/opportunity/{deal['id']}",
        })
    active = [d for d in deals_out if d["status"] not in ("closed", "service")]
    in_transit = [d for d in active if d["phase"] is not None and PHASES[d["phase"]]["name"] == "В пути"]
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "crm_url": CRM_URL,
        "phases": [p["name"] for p in PHASES],
        "kpi": {
            "active": len(active),
            "stop": sum(d["status"] == "stop" for d in active),
            "late": sum(d["status"] == "late" for d in active),
            "ok": sum(d["status"] == "ok" for d in active),
            "doors_in_transit": sum(int(d["doors"]) for d in in_transit if str(d.get("doors") or "").isdigit()),
            "closed": sum(d["status"] == "closed" for d in deals_out),
        },
        "deals": deals_out,
    }


def all_tasks(crm: Twenty, engine: Engine) -> dict:
    """Страница «Задачи»: каждая открытая задача процесса и человек, на котором она сейчас."""
    now = datetime.now(timezone.utc)
    store = engine.store
    deals = {d["id"]: d for d in crm.list("opportunities")}
    rows = store.db.execute(
        "select id, deal_id, stage, wave, role, card, blocking, spec, at from task where done=0"
    ).fetchall()
    out = []
    for *row, created in rows:
        task_id, deal_id, st, wv, role, card, blocking, _ = row
        deal = deals.get(deal_id)
        if not deal or deal.get("stage") not in STAGES or role not in PROCESS["roles"]:
            continue
        try:
            task = crm.get("tasks", task_id)
        except RuntimeError:
            continue
        if not task or task.get("status") == "DONE" or engine.trucks.hidden(tuple(row)):
            continue
        step = step_of(tuple(row)) or {}
        planned = None if engine.available(step, deal) else engine.available_on(step, deal)
        due = _parse(task.get("dueAt"))
        since = _parse(created)
        if since and not since.tzinfo:
            since = since.replace(tzinfo=timezone.utc)
        _, wave, held = store.deal(deal_id)
        out.append({
            **_person(role), "person": task_person(engine, task_id, role), "id": task_id, "card": card,
            "title": step.get("title") or clean_title(task.get("title")),
            "deal_id": deal_id, "deal": deal.get("name"),
            "stage_label": STAGES[st]["label"] if st in STAGES else st,
            "holds": bool(blocking and st == deal["stage"] and wv == wave),
            "held": held,
            "planned": planned.isoformat() if planned else None,
            "due": due.date().isoformat() if due else None,
            "late": bool(not planned and due and due < now),
            "days": max((now - since).days, 0) if since else None,
            "crm_url": f"{CRM_URL}/object/opportunity/{deal_id}",
        })
    # Просроченные — сверху, запланированные на будущее — в конце, внутри — по сроку.
    out.sort(key=lambda t: (not t["late"], bool(t["planned"]), t["due"] or "9999", t["deal"] or ""))
    people = [{"role": role, "person": r["person"], "role_name": r["name"]} for role, r in PROCESS["roles"].items()]
    return {"generated_at": now.isoformat(timespec="seconds"), "crm_url": CRM_URL, "people": people, "tasks": out}
