"""Entryx CRM UI. Twenty owns opportunities, the process engine owns transitions."""

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from core_context import can_see_deal, identity
from engine import (
    BUSINESS_TZ,
    PROCESS,
    STAGES,
    as_list,
    checks_of,
    field_value,
    fill,
    options_of,
)

STATIC = Path(__file__).with_name("static")
GROUPS = {
    "Заказчик и объект": {
        0: "customerCompany salesContactName salesContactPhone",
        7: "customerContractNumber customerContractDate salesSignMethod salesContractRegistry salesOriginals ourCompany objectAddress gisLink siteChiefName siteChiefPhone",
        12: "siteReadyDate",
        14: "siteReadiness",
        19: "serviceHandoverDate",
    },
    "Завод": {
        3: "factory factoryEmail",
        8: "orderNumber invoiceNumber factoryBillDate factoryBillSum doorsCount positionsCount closerColor productionDue",
        9: "factoryAdvanceSum",
        11: "factoryReadyDate readyDate launchRemindDays launchRemindOn",
        12: "factoryContact",
    },
    "Деньги": {
        3: "salesRevenue salesCost salesMargin salesFactoryTerms",
        7: "customerContractSum customerContractPrice customerAdvanceSum customerAdvanceDue paymentDays contractPaymentDue",
        10: "factoryAdvanceSum factoryAdvanceDue factoryInvoiceRegistered registryLink fadvDays",
        17: "paymentDue shipmentCustomerInvoiceNumber shipmentCustomerInvoiceSum",
        18: "promisedPayDate customerPaidSum advanceCredited",
    },
    "Логистика": {
        12: "truckCount tripInfo carrierName transportCost truckNumber driverName driverPhone pickupAddress transportRoute cargoDescription",
        13: "waybillNumber waybillSum",
        14: "sntNumber borderPoint borderDate arrivalTime",
        15: "order1c",
        16: "loadersCost deliveredDate",
    },
    "Монтаж": {11: "brigadeName brigadeVolume brigadeRate montPrepayDue"},
    "Продажа": {
        0: "salesTzSource salesRequirements salesBudget salesRequestedProductionDate salesDoorsChoice salesReplacements salesNoAlternative salesFactoryOffers salesFactoryLeadDays salesOfferDate salesOfferValidUntil salesLastContact salesContactNote"
    },
}
FIELDS = {
    key: PROCESS["fields"][key]
    for group in GROUPS.values()
    for row in group.values()
    for key in row.split()
}
ROLES = PROCESS["roles"]


def paid_summary(deal, total, text_of):
    """Read-only display values. Never write the act price to the contract."""
    from doc_check import spec_quantity
    from delivery_docs import contract_values
    doors = deal.get("doorsCount")
    source = ""
    if total is None and text_of:
        total = contract_values(text_of("contract") or "").get("customerContractSum") or None
        if total:
            source = "По договору"
    if not doors and text_of:
        doors = spec_quantity(text_of("spec_final")) or spec_quantity(text_of("spec"))
    if text_of and (not doors or total is None):
        act = (text_of("acceptance_act") or "").replace("\xa0", " ")
        if not doors:
            quantities = set(re.findall(r"(?i)(?<![\w.,-])(\d+)\s+(?:doors?|дверь|двери|дверей)\b", act))
            if len(quantities) == 1:
                doors = next(iter(quantities))
        if total is None:
            sums = set(re.findall(
                r"(?i)(?:итого|всего|общая сумма|на сумму|(?:doors?|дверь|двери|дверей)\s*/)\s*[:—-]?\s*"
                r"(\d+(?: \d{3})*(?:[.,]\d{1,2})?)\s*(?:₸|тенге\b|KZT\b)", act))
            if len(sums) == 1:
                total = next(iter(sums)).replace(" ", "").replace(",", ".")
                source = "По акту"
    return doors, total, source


def comparison_rows(payload):
    rows, matched = [], 0
    results = payload.get("results") or []
    for i, r in enumerate(results):
        if r.get("compliance_status") == "match":
            matched += 1
            continue
        label = (
            r.get("spec_mark")
            or r.get("kp_mark")
            or r.get("spec_raw")
            or r.get("kp_raw")
            or str(i + 1)
        )
        diffs = [
            x
            for x in r.get("field_diffs", [])
            if (x.get("status") or ("match" if x.get("match") else "mismatch"))
            == "mismatch"
            or (x.get("status") == "unknown" and (x.get("spec_val") or x.get("kp_val")))
        ]
        for j, x in enumerate(diffs or [{}]):
            qty = x.get("field", "qty") == "qty"
            rows.append(
                {
                    "key": f"{i}.{j}",
                    "label": label,
                    "field": x.get("field") or r.get("compliance_status"),
                    "spec": r.get("spec_group_qty", r.get("spec_qty"))
                    if qty
                    else x.get("spec_val"),
                    "factory": r.get("kp_group_qty", r.get("kp_qty"))
                    if qty
                    else x.get("kp_val"),
                }
            )
    return {
        "established": payload.get("comparison_established") is True,
        "matched": matched,
        "total": len(results),
        "rows": rows,
    }


def next_stage(deal, engine):
    key = STAGES[deal["stage"]].get("next")
    while key and not engine.needed(deal, STAGES[key]):
        key = STAGES[key].get("next")
    return key


def templates(stage, deal, engine):
    def walk(step):
        if engine.needed(deal, step):
            yield step
            for child in engine.following(step):
                yield from walk(child)

    for wave in stage.get("waves", []):
        for step in wave:
            yield from walk(step)


def describe(step):
    options = options_of(step)
    files = list(
        dict.fromkeys(
            k for o in options for k in as_list(o.get("upload")) if isinstance(k, str)
        )
    )
    fields = [
        f
        for f in step.get("fields") or []
        if isinstance(f, dict) and f.get("key") in FIELDS
    ]
    return {
        "title": step.get("title") or step.get("task") or step.get("id"),
        "files": files,
        "documents": [
            key
            for key in as_list(step.get("docs"))
            if isinstance(key, str) and key in PROCESS["doc_types"]
        ],
        "fields": fields,
        "sign": any(o.get("sign") for o in options),
        "compare": step.get("id") == "1/7",
        "role": step.get("role"),
    }


def check_review(store, task_id):
    db = store.db
    run = db.execute(
        "SELECT id,status FROM pto_run WHERE task_id=? AND kind='compare' ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if not run:
        return
    if run[1] == "running":
        raise ValueError("Дождитесь окончания сверки")
    if run[1] != "done":
        return
    cached = db.execute(
        "SELECT body FROM crm_comparison WHERE run=?", (run[0],)
    ).fetchone()
    if not cached:
        raise ValueError("Откройте результаты СмартПТО в CRM для проверки позиций")
    required = {r["key"] for r in json.loads(cached[0])["rows"]}
    accepted = {
        row[0]
        for row in db.execute("SELECT item FROM crm_review WHERE run=?", (run[0],))
    }
    if required - accepted:
        raise ValueError("Остались неразобранные расхождения СмартПТО")


def creator_admin(request, auth):
    return request.state.agents is None and not auth.users[request.state.user].get("service_role")


def creator_choices(auth):
    return [{"login": p["login"], "name": p["name"]} for p in auth.accounts.list()
            if p["active"] and not p["archived"]]


def set_creator(request, auth, store, did, body):
    if not creator_admin(request, auth):
        raise HTTPException(403, "Изменить создателя может только администратор")
    task_id, revision = body.get("task"), body.get("revision")
    if not isinstance(task_id, str) or type(revision) is not int or revision < 0 or revision >= 2**63:
        raise HTTPException(422, "Проверьте задачу и версию записи")
    choice = next((p for p in creator_choices(auth) if p["login"] == body.get("creator")), None)
    if not choice:
        raise HTTPException(422, "Выберите действующего сотрудника")
    if not store.change_creator(did, task_id, revision, choice["login"], choice["name"], request.state.user):
        raise HTTPException(409, "Задача изменилась или недоступна. Обновите страницу.")
    return {"ok": True}


def configure_crm(app, engine, crm, auth, lock, pto):
    store = engine.store
    db = store.db
    stages = [
        {"key": k, "label": s["label"], "days": s.get("stage_days")}
        for k, s in STAGES.items()
    ]
    with store.lock:
        db.execute(
            "CREATE TABLE IF NOT EXISTS crm_comparison(run TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS crm_review(run TEXT, item TEXT, actor TEXT, PRIMARY KEY(run,item))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS crm_read(login TEXT, deal TEXT, last_id INTEGER, PRIMARY KEY(login,deal))"
        )
        db.commit()

    @app.get("/crm", include_in_schema=False)
    @app.get("/service/crm", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "crm.html", headers={"Cache-Control": "no-store"})

    @app.get("/service/crm-assets/{name}", include_in_schema=False)
    @app.get("/crm-assets/{name}", include_in_schema=False)
    def asset(name: str):
        if name not in {
            "crm.js",
            "crm-layout.js",
            "crm-design.js",
            "crm-new-deal.js",
            "crm-agent.js",
            "crm.css",
            "latin.woff2",
            "cyrillic.woff2",
        }:
            raise HTTPException(404)
        return FileResponse(STATIC / name)

    def tasks(request, deal):
        agents = request.state.agents
        result = []
        accounts = getattr(engine, "accounts", None)
        assigned_all = accounts.deal_assignments(deal["id"]) if accounts else {}
        login = identity.get()
        for tid, stage, role, done, due, at, blocking, raw in db.execute(
            "SELECT id,stage,role,done,due,at,blocking,spec FROM task WHERE deal_id=? ORDER BY rowid",
            (deal["id"],),
        ).fetchall():
            meta = ROLES.get(role, {})
            assignment = assigned_all.get(tid)
            agent = meta.get("agent")
            mine = (agents is None or agent in agents) and (
                login is None
                or accounts is None
                or bool(
                    assignment
                    and assignment["active"]
                    and assignment["login"] == login
                    and assignment["role"] in json.loads(assignment["roles"])
                )
            )
            spec = json.loads(raw or "{}")
            result.append(
                {
                    "id": tid,
                    "stage": stage,
                    "role": role,
                    "agent": agent,
                    "account": assignment["login"] if assignment else None,
                    "done": bool(done),
                    "due": due,
                    "at": at,
                    "blocking": bool(blocking),
                    "mine": mine,
                    "spec": spec,
                    "person": assignment["name"]
                    if assignment
                    else ("Не назначен" if accounts else meta.get("person", role)),
                }
            )
        return result

    def visible(request, deal, rows):
        agents = request.state.agents
        return agents is None or bool(
            agents
            and can_see_deal(engine, deal["id"])
            and (
                auth.users[request.state.user].get("account_id")
                or any(t["mine"] for t in rows)
                or deal.get("managerLogin") == request.state.user
            )
        )

    def get(request, deal_id):
        deal = crm.get("opportunities", str(deal_id))
        if not deal or deal.get("stage") not in STAGES:
            raise HTTPException(404, "Сделка не найдена")
        rows = tasks(request, deal)
        if not visible(request, deal, rows):
            raise HTTPException(403, "Нет доступа к сделке")
        return deal, rows

    def project(request, d, rows, detail=False):
        key = d["stage"]
        did = d["id"]
        stage = STAGES[key]
        known, _, held = store.deal(did)
        if known != key:
            held = None
        active = [
            t
            for t in rows
            if not t["done"] and t["stage"] == key and not stage.get("service")
        ]
        active.sort(key=lambda t: (not t["blocking"], t["due"] or "9999"))
        now = datetime.now(BUSINESS_TZ)
        for t in active:
            t["late"] = 0
            if t["due"]:
                deadline = datetime.fromisoformat(t["due"])
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=BUSINESS_TZ, hour=18)
                if deadline < now:
                    t["late"] = max(
                        1, (now.date() - deadline.astimezone(BUSINESS_TZ).date()).days
                    )
        current = active[0] if active else None
        manager = d.get("managerLogin")
        owner = (
            auth.users.get(manager, {}).get("name")
            or manager
            or next(
                (t["person"] for t in reversed(rows) if t["role"] == "manager"), None
            )
        )
        gate = stage.get("gate")
        if gate and engine.needed(d, gate) and not d.get(gate["flag"]):
            held = gate["message"]
        amount = d.get("amount") or {}
        total = d.get("customerContractSum") or (
            float(amount.get("amountMicros", 0)) / 1000000
            if isinstance(amount, dict) and amount.get("amountMicros") is not None
            else None
        )
        admin = request.state.agents is None
        manage = admin or (
            "manager" in request.state.agents
            and (
                manager == request.state.user
                or (
                    not manager
                    and any(t["mine"] and t["role"] == "manager" for t in rows)
                )
            )
        )
        data = {
            "id": did,
            "name": d.get("name"),
            "stage": key,
            "total": total,
            "owner": owner,
            "manage": manage,
            "admin": admin,
            "mine": manager == request.state.user or any(t["mine"] for t in rows),
            "count": sum(t["mine"] for t in active),
            "held": held,
            "next": next_stage(d, engine),
            "updated": d.get("updatedAt"),
            "since": store.stage_since(did),
            "agent": next((t["agent"] for t in reversed(rows) if t["mine"]), None),
        }
        for field in [
            "doorsCount",
            "factory",
            "customerCompany",
            "ourCompany",
            "factoryAdvanceSum",
            "readyDate",
            "factoryReadyDate",
            "orderNumber",
            "customerContractNumber",
        ]:
            data[field] = d.get(field)
        if key == "OPLACHENO":
            read_doc = getattr(engine, "doc_text", None)
            data["doorsCount"], data["total"], data["totalSource"] = paid_summary(
                d, total, (lambda kind: read_doc(did, kind)) if read_doc else None
            )
        if current:
            data.update(
                person=current["person"],
                late=current["late"],
                due=current["due"],
                start=current["at"],
                action=current["spec"].get("title") or current["spec"].get("task"),
                agent=current["agent"] if current["mine"] else data["agent"],
            )
        else:
            data["action"] = (engine.crm_fields(did, d) or {}).get("nowOn")
            if key == "OPLACHENO":
                data.update(person="Оплачено", action=data.get("totalSource") or "Поставка оплачена")
        data["sign"] = any(describe(t["spec"])["sign"] for t in active)
        login = request.state.user
        last = db.execute(
            "SELECT last_id FROM crm_read WHERE login=? AND deal=?", (login, did)
        ).fetchone()
        identities = {login, auth.users[login]["name"]}
        recipients = {manager} if manager else set()
        for t in rows:
            if t["mine"] and not admin:
                identities.add(t["person"])
            if t["account"]:
                recipients.add(t["account"])
        names = identities | {t["person"] for t in rows} | recipients
        if owner:
            names.add(owner)

        def tagged(text, name):
            import re

            return bool(
                name and re.search(r"@" + re.escape(name) + r"(?![\w.-])", text, re.I)
            )

        pending = []
        for event_id, at, kind, text in db.execute(
            """SELECT id,at,kind,text FROM event WHERE deal_id=? AND id>?
            AND kind IN ('group','field','doc','manual','stage','held','pto','problem','done') ORDER BY id DESC""",
            (did, last[0] if last else 0),
        ):
            if kind == "group" and text.startswith(auth.users[login]["name"] + ": "):
                continue
            if "@" in text:
                explicit = {name for name in names if tagged(text, name)}
                if explicit and not (identities & explicit):
                    continue
            elif (
                not admin
                and login != manager
                and not any(t["mine"] and not t["done"] for t in rows)
            ):
                continue
            pending.append({"id": event_id, "at": at, "kind": kind, "text": text[:240]})
        data["unread"] = len(pending)
        data["notifications"] = pending[:5]
        if not detail:
            return data
        since = data["since"] or ""
        relevant = [
            t
            for t in rows
            if (t["stage"] == key and (not t["done"] or (t["at"] or "") >= since))
            or (
                not t["done"]
                and t["spec"].get("card") == "2.1"
                and not stage.get("service")
                and key != "OPLACHENO"
            )
        ]
        data["steps"] = [
            {**describe(t["spec"]), **{k: v for k, v in t.items() if k != "spec"}}
            for t in relevant
        ]
        creators = store.task_creators(did)
        edit_creator = creator_admin(request, auth)
        if edit_creator:
            data["creatorChoices"] = creator_choices(auth)
        for item, t in zip(data["steps"], relevant):
            rev, creator, name = creators.get(t["id"], (0, None, "Не указан"))
            item["creatorName"] = name
            if edit_creator:
                item.update(creatorLogin=creator, creatorRevision=rev)
            step = t["spec"]
            if t["mine"] and not t["done"]:
                context = engine.trucks.view(d, step)
                suggested = engine.suggested(step, context)
                if step.get("id") == "П7/1":
                    item["contractDrafts"] = {
                        kind: {"id": doc["id"], "name": doc["name"]}
                        for kind in ("sales_contract_draft", "sales_spec_draft")
                        if (doc := store.contract_draft(d["id"], step["id"], kind))
                    }
                if step.get("id") in ("П3/1", "П4/1", "П5/1"):
                    from sales_book import book_of
                    book = book_of(engine)
                    if step["id"] == "П3/1":
                        item["salesQuoteProgress"] = book.quote_progress(d["id"])
                    elif step["id"] == "П4/1":
                        item["salesComparisonDocs"] = book.comparison_documents(d["id"])
                    else:
                        item["salesOfferReady"] = bool(book.version(d["id"]))
                item["checks"] = checks_of(step, context)
                item["inputs"] = [
                    {
                        "key": f["key"],
                        "label": f.get("label", f["key"]),
                        "type": f.get("type"),
                        "choices": f.get("choices"),
                        "required": f.get("required", True),
                        "show_when": f.get("show_when") if step.get("id") == "П7/6" else None,
                        "value": field_value(f, context.get(f["key"])) or suggested.get(f["key"], ""),
                    }
                    for f in step.get("fields") or []
                ]
                item["options"] = [
                    {
                        "label": fill(o.get("label", ""), d) or o.get("label"),
                        "reason": bool(o.get("reason")),
                        "sign": bool(o.get("sign")),
                        "files": as_list(o.get("upload")),
                    }
                    for o in options_of(step)
                ]
                item["step_id"]=step.get("id")
                item["workspace"] = bool(step.get("sales_workspace")) and not str(step.get("id")).startswith("П7/")
        if key == "SVERKA":
            for item in data["steps"]:
                if item["compare"] and not item["done"]:
                    extra = ["productionDue"] + (
                        ["closerColor"] if d.get("techDoors") else []
                    )
                    item["fields"].extend(
                        {"key": k, "label": FIELDS[k], "required": True} for k in extra
                    )
                    if item.get("mine"):
                        item["inputs"].extend(
                            {
                                "key": k,
                                "label": FIELDS[k],
                                "required": True,
                                "value": d.get(k),
                                "inline": True,
                            }
                            for k in extra
                        )
                        if d.get("biGroup"):
                            item["checks"].append("Сверено со стандартами BI Group")
        data["people"] = {}
        for t in rows:
            data["people"][t["role"]] = {"name": t["person"], "done": t["done"]}
        if owner:
            data["people"].setdefault("manager", {"name": owner, "done": False})
        data["plan"] = {
            k: [describe(step) for step in templates(s, d, engine)]
            for k, s in STAGES.items()
        }
        data["flags"] = {f: bool(d.get(f)) for f in PROCESS["flags"]}
        data["values"] = {f: d.get(f) for f in FIELDS}
        data["salesDoorType"] = d.get("salesDoorType")
        data["values"]["customerContractSum"] = total
        data["values"]["truckCount"] = d.get("truckCount") or d.get("trucksPlanned")
        data["values"]["customerCompany"] = d.get("customerCompany") or (
            d.get("company") or {}
        ).get("name")
        data["docs"] = [
            doc for doc in store.docs(did) if not doc["kind"].startswith("install_")
        ]
        data["events"] = [
            {"id": i, "at": a, "kind": k, "text": v}
            for i, a, k, v in db.execute(
                "SELECT id,at,kind,text FROM event WHERE deal_id=? AND kind IN ('crm','group','stage','manual','done','answer','problem','pto','held','field','actor','doc') ORDER BY id DESC LIMIT 500",
                (did,),
            )
        ]
        return data

    @app.get("/api/crm")
    def board(request: Request):
        items = []
        accounts = getattr(engine, "accounts", None)
        login = identity.get()
        allowed = accounts.visible_deal_ids(login) if accounts and login is not None and request.state.agents is not None else None
        for d in crm.list("opportunities"):
            if d.get("stage") not in STAGES:
                continue
            # Skip task queries and JSON parsing for deals outside the account.
            if allowed is not None and d["id"] not in allowed:
                continue
            rows = tasks(request, d)
            if visible(request, d, rows):
                items.append(project(request, d, rows))
        return {
            "items": items,
            "stages": stages,
            "groups": GROUPS,
            "fields": FIELDS,
            "roles": ROLES,
            "types": PROCESS["doc_types"],
            "name": auth.users[request.state.user]["name"],
            "admin": request.state.agents is None,
            "create": request.state.agents is None or "manager" in request.state.agents,
        }

    @app.get("/api/crm/{deal_id}")
    def detail(request: Request, deal_id: UUID):
        return project(request, *get(request, deal_id), detail=True)

    @app.get("/api/crm/{deal_id}/signature/{task_id}")
    def signing(request: Request, deal_id: UUID, task_id: str):
        from crm_signature import settings, documents

        _, rows = get(request, deal_id)
        task = next(
            (t for t in rows if t["id"] == task_id and t["mine"] and not t["done"]),
            None,
        )
        if not task or not describe(task["spec"])["sign"]:
            raise HTTPException(403, "Нет задания на подпись")
        if not settings(request.state.user):
            raise HTTPException(
                409,
                "Для ЭЦП настройте доверенный УЦ и открытый сертификат сотрудника в CRM_SIGNATURE_TRUST. Задача остаётся открытой.",
            )
        try:
            paths = documents(engine, str(deal_id), task["spec"], pto.files_dir)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {
            "files": [
                {"id": p.name.partition("_")[0], "name": p.name.partition("_")[2]}
                for p in paths
            ]
        }

    @app.get("/api/crm/{deal_id}/comparison")
    def comparison(request: Request, deal_id: UUID):
        get(request, deal_id)
        run = db.execute(
            "SELECT status,note,remote_id,error,id,task_id FROM pto_run WHERE deal_id=? AND kind='compare' ORDER BY rowid DESC LIMIT 1",
            (str(deal_id),),
        ).fetchone()
        if not run:
            return {}
        result = {
            "status": run[0],
            "note": run[1] or run[3],
            "run": run[4],
            "task": run[5],
        }
        if run[0] == "done":
            report = next(
                (
                    f
                    for f in reversed(store.docs(str(deal_id), "pto_result"))
                    if run[4][:8] in f["name"]
                ),
                None,
            )
            if report:
                result["report"] = report
        if run[0] == "done" and pto.compare and run[2]:
            cached = db.execute(
                "SELECT body FROM crm_comparison WHERE run=?", (run[4],)
            ).fetchone()
            try:
                if cached:
                    result.update(json.loads(cached[0]))
                else:
                    payload = (
                        pto.compare.http.get(
                            "result/" + str(UUID(run[2])) + "/details", timeout=12
                        )
                        .raise_for_status()
                        .json()
                    )
                    analysis = comparison_rows(payload)
                    result.update(analysis)
                    with store.lock, db:
                        db.execute(
                            "INSERT OR IGNORE INTO crm_comparison VALUES(?,?)",
                            (run[4], json.dumps(analysis, ensure_ascii=False)),
                        )
                result["accepted"] = [
                    r[0]
                    for r in db.execute(
                        "SELECT item FROM crm_review WHERE run=?", (run[4],)
                    )
                ]
            except (ValueError, OSError, httpx.HTTPError):
                result["warning"] = "Детализация недоступна. Откройте Excel-отчёт."
        return result

    @app.post("/api/crm/{deal_id}")
    def change(request: Request, deal_id: UUID, body: dict):
        if request.headers.get("x-entryx") != "crm":
            raise HTTPException(403)
        login = request.state.user
        author = auth.users[login]["name"]
        did = str(deal_id)
        action = body.get("action")
        with lock:
            deal, rows = get(request, deal_id)
            if action == "creator":
                return set_creator(request, auth, store, did, body)
            data = project(request, deal, rows)
            if action == "read":
                latest = (
                    db.execute(
                        "SELECT max(id) FROM event WHERE deal_id=?", (did,)
                    ).fetchone()[0]
                    or 0
                )
                if (
                    not isinstance(body.get("last"), int)
                    or not 0 <= body["last"] <= latest
                ):
                    raise HTTPException(422, "Неизвестное событие")
                with store.lock:
                    db.execute(
                        "INSERT INTO crm_read VALUES(?,?,?) ON CONFLICT(login,deal) DO UPDATE SET last_id=max(last_id,excluded.last_id)",
                        (login, did, int(body["last"])),
                    )
                    db.commit()
                return {"ok": True}
            if action == "remind":
                responsible = next(
                    (
                        t
                        for t in rows
                        if t["stage"] == deal["stage"]
                        and not t["done"]
                        and t["person"] == data.get("person")
                    ),
                    None,
                )
                if not responsible or not data.get("late"):
                    raise HTTPException(409, "Шаг уже выполнен или срок изменился")
                target = responsible["account"] or responsible["person"]
                late = f"Просрочен шаг «{data['action']}»"
                text = (f"{late}, исполнитель не назначен. Назначьте, пожалуйста." if target == "Не назначен"
                        else f"@{target} {late}. Обновите статус, пожалуйста.")
                store.log(did, "group", f"{author}: {text}")
                return {"ok": True}
            if action == "message":
                message = str(body.get("text") or "").strip()
                if not 0 < len(message) <= 4000:
                    raise HTTPException(422, "Введите сообщение до 4000 символов")
                store.log(did, "group", f"{author}: {message}")
                return {"ok": True}
            if action == "delete":
                if request.state.agents is not None:
                    raise HTTPException(403, "Удалять сделки может только администратор")
                if body.get("updated") != deal.get("updatedAt"):
                    raise HTTPException(409, "Сделка изменилась. Обновите страницу.")
                # Twenty переносит запись в корзину: из интерфейса её можно вернуть.
                crm.delete("opportunities", did)
                with store.lock:
                    # Открытые задачи и назначения убираем, чтобы сделка не висела у людей в списках;
                    # события, ответы и документы остаются как журнал.
                    db.execute("DELETE FROM task WHERE deal_id=? AND done=0", (did,))
                    db.commit()
                with auth.accounts.connect() as accounts:
                    accounts.execute("DELETE FROM core_assignments WHERE deal_id=?", (did,))
                logging.getLogger(__name__).warning(
                    "Сделка %s удалена администратором %s", did, login
                )
                return {"ok": True}
            if body.get("stage") != deal["stage"] or body.get("updated") != deal.get(
                "updatedAt"
            ):
                raise HTTPException(409, "Сделка изменилась. Обновите страницу.")
            mine = [
                t
                for t in rows
                if t["mine"]
                and not t["done"]
                and t["stage"] == deal["stage"]
                and not STAGES[deal["stage"]].get("service")
            ]
            tag = " @" + data["person"] if data.get("person") else ""
            if action == "accept":
                run = db.execute(
                    "SELECT id,task_id,status FROM pto_run WHERE deal_id=? AND kind='compare' ORDER BY rowid DESC LIMIT 1",
                    (did,),
                ).fetchone()
                item = body.get("item", "")
                if (
                    not run
                    or run[0] != body.get("run")
                    or run[2] != "done"
                    or not any(t["id"] == run[1] for t in mine)
                ):
                    raise HTTPException(409, "Обновите сверку или проверьте назначение")
                if (
                    not isinstance(item, str)
                    or len(item) > 32
                    or not all(x.isdigit() for x in item.split("."))
                    or item.count(".") != 1
                ):
                    raise HTTPException(422, "Неизвестная позиция")
                cached = db.execute(
                    "SELECT body FROM crm_comparison WHERE run=?", (run[0],)
                ).fetchone()
                if not cached or item not in {
                    r["key"] for r in json.loads(cached[0])["rows"]
                }:
                    raise HTTPException(409, "Позиция не найдена в актуальной сверке")
                with store.lock:
                    db.execute(
                        "INSERT OR IGNORE INTO crm_review VALUES(?,?,?)",
                        (run[0], item, login),
                    )
                    db.commit()
                store.log(
                    did,
                    "field",
                    f"{author} принял расхождение {item} в сверке {run[0][:8]}",
                )
                return {"ok": True}
            if action == "edit":
                fields = body.get("fields")
                allowed = (
                    set(FIELDS)
                    if data["manage"]
                    else {f["key"] for t in mine for f in describe(t["spec"])["fields"]}
                )
                if deal.get("techDoors") and any(t["role"] == "yulia" for t in mine):
                    allowed.add("closerColor")
                if any(t["spec"].get("id") == "1/7" for t in mine):
                    allowed.add("productionDue")
                if not deal.get("techDoors"):
                    allowed.discard("closerColor")
                if not isinstance(fields, dict) or not fields or set(fields) - allowed:
                    raise HTTPException(403, "Нет прав на изменение этих полей")
                if not all(
                    isinstance(v, str) and len(v) <= 6000 for v in fields.values()
                ):
                    raise HTTPException(422, "Некорректные значения")
                from sales import normalize_phone
                for key in ("salesContactPhone", "siteChiefPhone"):
                    if fields.get(key):
                        try:
                            fields[key] = normalize_phone(fields[key])
                        except ValueError as exc:
                            raise HTTPException(422, str(exc)) from exc
                if (
                    "gisLink" in fields
                    and fields["gisLink"]
                    and not fields["gisLink"].startswith(("https://", "http://"))
                ):
                    raise HTTPException(422, "Укажите ссылку 2ГИС с https://")
                patch = {k: v.strip() for k, v in fields.items()}
                if "customerContractSum" in fields:
                    from decimal import Decimal, InvalidOperation

                    try:
                        value = Decimal(
                            "".join(patch["customerContractSum"].split()).replace(
                                ",", "."
                            )
                        )
                        if not value.is_finite() or not 0 <= value <= 10**15:
                            raise ValueError
                        patch["amount"] = {
                            "amountMicros": int(value * 1000000),
                            "currencyCode": (deal.get("amount") or {}).get(
                                "currencyCode"
                            )
                            or "KZT",
                        }
                    except (InvalidOperation, ValueError):
                        raise HTTPException(422, "Укажите сумму договора числом")
                crm.update("opportunities", did, patch)
                store.log(
                    did,
                    "field",
                    author
                    + " изменил поля «"
                    + "», «".join(FIELDS[k] for k in fields)
                    + "»"
                    + tag,
                )
                engine.on_deal({**deal, **patch})
            elif action == "advance" and (data["manage"] or mine):
                if (
                    not data["next"]
                    or body.get("target") != data["next"]
                    or data["held"]
                    or any(
                        t["blocking"] and not t["done"] and t["stage"] == deal["stage"]
                        for t in rows
                    )
                ):
                    raise HTTPException(409, "Сначала завершите пункты текущего этапа")
                engine.on_deal(deal)
                if store.deal(did)[0] == deal["stage"]:
                    raise HTTPException(
                        409,
                        store.deal(did)[2]
                        or "Процесс ожидает выполнения условий этапа",
                    )
            elif action in ("OTLOZHENA", "OTMENENA") and data["manage"]:
                engine.move(deal, action, author)
            else:
                raise HTTPException(403, "Действие недоступно")
        return {"ok": True}
