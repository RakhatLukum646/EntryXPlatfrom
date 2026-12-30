"""Данные для приложения Entryx (/app, экраны как в прототипе): «Сегодня», «Мои проекты», чат проекта.

Только чтение. Ответы на задачи идут через агента Dify теми же командами, что и кнопки в чате
(«Подтвердить: … [id]», «Вариант: … #n»), поэтому журнал разговоров остаётся в Dify.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from chat_views import CMD_CONFIRM, CMD_DRAFT, CMD_OPTION, ChatViews, clean_title
from engine import (render_required, BUSINESS_TZ, DOC_TYPES, PROCESS, STAGES, checks_of, field_value, upload_kinds, fill, money,
                    options_of, step_of)
from pto import card_service, launch_link
from core_context import task_person
import report_journal as metrics
import report_inputs
from deal_names import short_name

COLORS = ["#2457D6", "#7C3AED", "#0E7490", "#15803D", "#B45309", "#BE185D", "#4338CA", "#16181D"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]
# Служебные строки, которые мост дописывает в задачу для CRM: в приложении они лишние (там есть кнопки).
NOISE = re.compile(
    r"^\s*(\*\*Варианты ответа:\*\*.*|Ответ — кнопкой.*|\*\*Откуда задача:\*\*.*|\*\*Подготовил бот.*|Роль: .*|Этап: .*)$", re.M)


def letter_of(name: str) -> str:
    words = [w for w in re.split(r"[\s«»\"'·-]+", short_name(name)) if w and w.upper() not in {"ЖК", "ТОО", "ТЦ", "БЦ"}]
    return (words[0][0] if words else (name or "?")[0]).upper()


def color_of(deal_id: str) -> str:
    return COLORS[sum(map(ord, deal_id or "")) % len(COLORS)]


def phase_of(stage_key: str | None) -> int:
    for i, ph in enumerate(PROCESS.get("phases", [])):
        if stage_key in ph["stages"]:
            return i
    return 0


def day_month(iso: str | None) -> str:
    if not iso:
        return ""
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return f"{d.day} {MONTHS[d.month - 1]}"


def urgency(task: dict) -> tuple[str, bool]:
    """Подпись срока как в прототипе: «Срок — 13 окт», «Сегодня», «Просрочено на 2 дн.»."""
    if not task.get("dueAt"):
        return "Без срока", False
    d = datetime.fromisoformat(task["dueAt"].replace("Z", "+00:00"))
    d = d.astimezone(BUSINESS_TZ)
    days = (d.date() - datetime.now(BUSINESS_TZ).date()).days
    if days < 0:
        return f"Просрочено на {-days} дн.", True
    if days == 0:
        return "Срок — сегодня", True
    return f"Срок — {d.day} {MONTHS[d.month - 1][:3]}", days <= 1


def options(row: tuple, title: str) -> list[dict]:
    short = row[0][:8]
    opts = options_of(step_of(row))
    if len(opts) == 1:
        return [{"label": opts[0]["label"], "cmd": f"{CMD_CONFIRM} {title[:50]} [{short}]", "pri": True}]
    return [
        {"label": o["label"], "cmd": f"{CMD_OPTION} {o['label']} · {title[:30]} [{short}] #{i}", "pri": i == 0,
         "reason": bool(o.get("reason"))}
        for i, o in enumerate(opts)
    ]


def turn_line(views: ChatViews, deal: dict, roles: list[str] | None = None) -> str:
    """«Сейчас шаг Данила: загрузить договор…» — на ком держится сделка. Свой шаг смотрящего — первым."""
    key = deal.get("stage")
    cur_stage, wave, held = views.engine.store.deal(deal["id"])
    if held:
        return f"Сделка стоит: {held}"
    rows = views.engine.store.db.execute(
        "select id, role, card from task where deal_id=? and done=0 and blocking=1 and stage=?", (deal["id"], key)
    ).fetchall()
    if not rows:
        day = views.engine.leave_date(deal, key)
        if day and day > datetime.now(BUSINESS_TZ).date():
            return f"Завод делает двери: следующий этап с {day.strftime('%d.%m')}"
        return "Бот переводит сделку дальше" if key in STAGES and STAGES[key].get("next") else ""
    own = [r for r in rows if r[1] in (roles or [])]
    if own:
        task_id, role, card = own[0]
        step = step_of(views.engine.store.task_row(task_id)) or {}
        scheduled = views.engine.available_on(step, deal) if not views.engine.available(step, deal) else None
        try:
            title = clean_title(views.crm.get("tasks", task_id).get("title"))
        except RuntimeError:
            title = f"карточка {card}"
        r = PROCESS["roles"][role]
        name = task_person(views.engine, task_id, role)  # настоящий исполнитель, а не имя из роли
        r = r if name == r["person"] else {"person": "без исполнителя" if name == "Не назначен" else name}
        if scheduled:
            return f"Следующий шаг {r.get('gen') or r['person']} {scheduled.strftime('%d.%m')}: {title[:1].lower() + title[1:]}"
        return f"Сейчас шаг {r.get('gen') or r['person']}: {title[:1].lower() + title[1:]}"
    parts = []
    for task_id, role, card in rows[:3]:
        try:
            title = clean_title(views.crm.get("tasks", task_id).get("title"))
        except RuntimeError:
            title = f"карточка {card}"
        step = step_of(views.engine.store.task_row(task_id)) or {}
        later = None if views.engine.available(step, deal) else views.engine.available_on(step, deal)
        when = f" (с {later.strftime('%d.%m')})" if later else ""
        parts.append(f"{task_person(views.engine, task_id, role)}{when} — {title[:1].lower() + title[1:]}")
    return "Сейчас шаг: " + "; ".join(parts)


def doc_out(d: dict) -> dict:
    return {"id": d["id"], "name": d["name"], "size": d["size"], "kind": DOC_TYPES.get(d["kind"], d["kind"])}


def crew_options(deal: dict, history: list[dict]) -> list[dict]:
    """Suggest up to three actual crews, preferring comparable completed volumes."""
    def number(value):
        try:
            return float(str(value or "").replace(" ", "").replace(",", "."))
        except ValueError:
            return 0

    volume = number(deal.get("doorsCount"))
    candidates = []
    for previous in history:
        name = str(previous.get("brigadeName") or "").strip()
        size, rate = number(previous.get("brigadeVolume")), number(previous.get("brigadeRate"))
        if previous.get("id") == deal.get("id") or previous.get("stage") != "OPLACHENO" or not name or size <= 0 or rate <= 0:
            continue
        # Меньше 1000 ₸ за дверь — это старая ставка за дверь или тестовая запись, а не цена всей работы.
        candidates.append({"name": name, "volume": previous["brigadeVolume"],
                           "rate": previous["brigadeRate"] if rate >= size * 1000 else "",
                           "doors": str(deal.get("doorsCount") or ""),  # объём — из спецификации этой сделки
                           "project": short_name(previous.get("name")), "distance": abs(size - volume) if volume else 0})
    candidates.sort(key=lambda c: (c["distance"], c["name"]))
    unique = {}
    for candidate in candidates:
        unique.setdefault(candidate["name"].casefold(), candidate)
    return list(unique.values())[:3]


def pto_info(pto, step: dict, deal_id: str) -> list[dict]:
    """Ссылка на СмартПТО в карточке (`pto_link: true`): запуск этой сделки, а если его нет — сам сервис."""
    if not step.get("pto_link"):
        return []
    url = (launch_link(pto.launch_of(deal_id)) if pto else "") or PROCESS.get("pto_url") or ""
    return [{"label": "СмартПТО", "value": url, "link": True}] if url else []


def unload_summary(store, deal_id: str, deal: dict) -> list[dict]:
    """«Участок · Грузчики · Водитель»: то, что уже ответили на соседних карточках шага 10."""
    done, site = store.step_state(deal_id, "10/2")
    site_text = {"Всё готово": "готов", "Не готово": "не готов", "Не отвечает": "не отвечает"}.get(
        site, "отмечено" if done else "ждём ответа")
    done, loaders = store.step_state(deal_id, "10/6")
    cost = f"{money(deal['loadersCost'])} ₸" if deal.get("loadersCost") else ""
    loaders_text = ("просят дороже" if loaders == "Просят дороже" else
                    ", ".join(x for x in (cost, "подтвердили") if x) if loaders == "Подтвердили" or done else
                    "ещё не договорились")
    return [{"label": label, "value": value, "link": False} for label, value in (
        ("Участок", site_text), ("Начальник участка", str(deal.get('siteChief') or 'не указан')),
        ("Грузчики", loaders_text), ("Водитель", str(deal.get('driverName') or 'не указан')),
        ("Телефон водителя", str(deal.get('driverPhone') or 'не указан')),
        ("Время прибытия", str(deal.get("arrivalTime") or "время не записано")))]


def loaders_before(deal_id: str, deals: list[dict]) -> list[dict]:
    """Сколько платили грузчикам на другой сделке: чтобы цену называть заранее и не торговаться."""
    past = [d for d in deals if d.get("id") != deal_id and str(d.get("loadersCost") or "").strip()]
    if not past:
        return []
    d = max(past, key=lambda x: str(x.get("updatedAt") or x.get("createdAt") or ""))
    volume = f" за {d['doorsCount']} дверей" if d.get("doorsCount") else ""
    return [{"label": "Платили на другой сделке", "link": False,
             "value": f"{money(d['loadersCost'])} ₸{volume} · {fill('{deal}', d)}"}]


def card_of(views: ChatViews, step: dict, deal: dict, row: tuple) -> dict:
    """Карточка нового вида (как в прототипе): шапка шага, короткий текст, чек-лист, поля, документы, подписи."""
    store = views.engine.store
    opts = options_of(step)
    docs = []
    reviewer = views.engine.document_reviewer
    current_task = views.crm.get('tasks', row[0]) or {}
    current_body = ((current_task.get('bodyV2') or {}).get('markdown') or '')
    returned = re.search(r'\*\*Возврат задачи — (.*?)\. Причина:\*\* ([^\n]+)', current_body)
    for kind in step.get("docs") or []:
        if kind in ('sales_factory_quotes', 'sales_render', 'sales_design'):
            docs.extend(map(doc_out, store.docs(deal.get('id') or row[1], kind)))
            continue
        if kind == "factory_scans" and reviewer:  # комплект из нескольких файлов показываем целиком
            docs.extend(map(doc_out, reviewer.batch(deal.get("id") or row[1])))
            continue
        have = views.engine.trucks.own_docs(
            row[1], store.docs(deal.get("id") or row[1], kind), step.get("truck"))
        if have:
            docs.append(doc_out(have[-1]))  # последняя версия документа этого вида
    signed = set()
    for o in opts:
        if o.get("sign"):
            signed |= store.signed(row[1], o["sign"])
    trucks = views.engine.trucks
    whole = trucks.view(deal, step)  # задача фуры: машина, водитель и груз — из фуры
    suggested = views.engine.suggested(step, whole)
    shown = {**whole, **suggested}  # в справке карточки — и то, что бот подставил
    show_discount = row[4] in ('manager', 'zhenya') and row[2] in ('SALES_COMPARE', 'SALES_NEGOTIATE', 'SALES_SIGN')
    sales_book = __import__('sales_book').book_of(views.engine) if step.get('sales_workspace') or show_discount else None
    calculation = sales_book.version(row[1]) if step.get('id') == 'П4/1' else None
    selection = sales_book.selection(row[1]) if calculation else None
    offer_history = []
    approvals = []
    intake = sales_book.latest(row[1], "intake") if sales_book and step.get("id") in ("П1/1", "П2/1") else None
    source_tz = None
    if step.get("id") == "П2/1":
        from sales_intake import SOURCE_KIND
        sources = store.docs(row[1], SOURCE_KIND)
        source_tz = doc_out(sources[-1]) if sources else None
    if step.get('sales_workspace') and step.get('id') in ('П6/1', 'П7/5'):
        documents = {d['id']: d for d in store.docs(row[1])}
        versions = {v['id']: v for v in sales_book.records(row[1], 'calculation')}
        for offer in sales_book.records(row[1], 'offer'):
            version = versions.get(offer.get('version'), {})
            offer_history.append({
                'version': version.get('number'), 'at': offer['at'], 'amount': money(offer.get('total')),
                'docs': [doc_out(documents[key]) for key in offer.get('documents', []) if key in documents],
            })
    if step.get('sales_workspace') and step.get('id') == 'П7/5':
        approvals = [
            {'person': task_person(views.engine, a['task_id'], a['role']), 'at': a['at'],
             'step': a['step'].get('id'), 'title': a['step'].get('title') or 'Согласование договора',
             'decision': a['label']}
            for a in store.answers(row[1], ['madina', 'zhenya', 'samal'])
            if a['step'].get('id') in ('П7/2', 'П7/3', 'П7/4')
        ]
    if "{managerName" in (step.get("ask") or ""):
        shown["managerName"] = task_person(views.engine, row[0], row[4])
    mode, positions = step.get("positions"), []
    source = "hardware" if str(mode).startswith("hardware") else "waybill"
    if mode and reviewer:
        positions = reviewer.positions(deal.get("id") or row[1], source)
        if positions and source == "waybill" and not shown.get("positionsCount"):
            shown["positionsCount"] = str(len(positions))
    return {
        "v5": True,
        "shift": step.get("branch") == "factory_shift",
        "metric_fields": report_inputs.fields(step),
        "return_owners": metrics.owners(views.engine) if any(o.get("stage") == "OTLOZHENA" for o in opts) else [],
        # Задачу заявки на логистику закрывают формой: машина, точки погрузки, порядок разгрузки.
        "request_form": views.engine.requests.uses_form(row[0]),
        "sales_workspace": bool(step.get('sales_workspace')),
        "sales_comparison_docs": sales_book.comparison_documents(row[1]) if step.get('id') == 'П4/1' else [],
        "sales_calculation_ready": bool(selection and calculation.get('quote_revision') == selection['id']),
        "sales_quote_progress": sales_book.quote_progress(row[1]) if step.get('id') == 'П3/1' else None,
        "sales_single_quote_reason": deal.get('salesNoAlternative') if step.get('id') == 'П4/1' else None,
        "sales_offer_ready": bool(sales_book.version(row[1])) if step.get('id') == 'П5/1' else False,
        "contract_drafts": {
            kind: doc_out(d) for kind in ("sales_contract_draft", "sales_spec_draft")
            if (d := store.contract_draft(row[1], step.get("id"), kind))
        },
        "step_id": step.get('id'),
        "source_tz": source_tz,
        "intake_quantity": (intake or {}).get("doorsCount"),
        "intake_current_quantity": deal.get("doorsCount") if intake else None,
        "sales_offers": offer_history,
        "sales_approvals": approvals,
        "return_note": {'person': returned.group(1), 'reason': returned.group(2)} if returned else None,
        "service": card_service(views.pto, row[0], step, deal),
        "head": step.get("head") or f"Шаг {row[5]}",
        "title": step["title"],
        "type": step.get("type", "act"),
        "ask": fill(step.get("ask") or "", shown) or step.get("ask") or "",
        "checks": checks_of(step, whole) + trucks.checks(step),
        # Блок «Состав фуры»: заполнить состав, поменять порядок выгрузки.
        "truck": trucks.card(step),
        # Значение из чата («двери технические, 20 дней») — поверх сделки, пока карточку не отправили.
        "fields": trucks.fields(deal, step, [
            {**f, "type": f.get("type") or "text",
             **({"choices": views.engine.field_choices(f)} if f.get("choices_from") else {}),
             "value": store.draft(row[0]).get(f["key"]) or field_value(f, whole.get(f["key"]))
             or suggested.get(f["key"], "")}
            for f in step.get("fields") or []
            # `if_empty` — спрашиваем, только пока значения нет ни в сделке, ни в её документах.
            if not (f.get("if_empty") and (whole.get(f["key"]) or suggested.get(f["key"])))]),
        "docs": docs,
        "positions": {"mode": {"hardware": "fact", "hardware_list": "list"}.get(mode, mode), "rows": positions,
                      **({"source": source} if source == "hardware" else {})}
        if mode in ("mark", "list", "fact", "hardware", "hardware_list") else None,
        "attach": [{"kind": k, "label": DOC_TYPES.get(k, k),
                    "required": step.get('id') == 'П2/1' and k == 'sales_render'
                    and render_required({**whole, **suggested})}
                   for k in step.get("optional_docs") or []],
        "mine": [doc_out(d) for d in store.docs(row[1]) if d["task_id"] == row[0]],
        "signers": [{"person": PROCESS["roles"][r]["person"], "done": r in signed} for r in step.get("signers") or []],
        # Справка в карточке («Заказ · 120 дверей», «Оплатить до»): строка без данных в сделке не показывается.
        "info": trucks.info(deal, step)
        + [{"label": i["label"], "value": v, "link": bool(i.get("link"))} for i in step.get("info") or []
           if (v := fill(i["value"], shown))] + pto_info(views.pto, step, deal.get("id") or row[1])
        + (unload_summary(store, row[1], shown) if step.get("summary") == "unload" else [])
        + (loaders_before(row[1], views.crm.list("opportunities")) if step.get("loaders_history") else [])
        + ([i for i in sales_book.info(row[1], row[4])
            if i['label'] not in {x['label'] for x in step.get('info') or []}] if step.get('sales_workspace') else [])
        + (sales_book.discount_summary(row[1]) if show_discount else []),
        "mail": mail_preview(store, step, whole, row, views.engine),
        # Готовый текст, который человек копирует и отправляет сам (водителю).
        # Письмо заводу с порядком погрузки собирается из состава фуры.
        "message": trucks.letter(step["truck"]) if step.get("id") == "5/1" and trucks.get(step.get("truck"))
        else trucks.driver_message(step["truck"]) if step.get("id") == "5/2" and trucks.many(step.get("truck"))
        else fill(step.get("message") or "", shown) or "",
        "message_label": "Письмо заводу — скопируйте и отправьте" if step.get("id") == "5/1" and step.get("truck")
        else step.get("message_label") or "",
        "document_review": {"result": views.engine.document_reviewer.task_report(row[0], row[1])
                            if views.engine.document_reviewer else None} if step.get("document_review") else None,
        "draft": "Скачать черновик договора (Word)" if step.get("draft") == "carrier" else "",
        "crew_history": bool(step.get("crew_history")),
        "crews": crew_options(shown, views.crm.list("opportunities")) if step.get("crew_history") else [],
        "open": step.get("open") or ("Открыть" if any(o.get("sign") for o in opts) else ""),
        "opts": [{"i": i, "label": o["label"], "upload": bool(o.get("upload")), "save": bool(o.get("save")),
                  "need": o.get("need") or [],
                  # Несколько документов одной кнопкой: у каждого своя кнопка выбора файла в карточке.
                  # `slot: true` — один документ тоже своей кнопкой выбора («Счёт на аванс» рядом с ответом завода).
                  "slots": [{"kind": k, "label": DOC_TYPES.get(k, k), "multiple": bool(o.get("multi_files"))} for k in upload_kinds(o)]
                  if len(upload_kinds(o)) > 1 or o.get("slot") else [],
                  "mail": bool(o.get("mail")),
                  "sign": bool(o.get("sign")), "reason": bool(o.get("reason")),
                  "reason_label": o.get("reason_label") or "",
                  "discount_request": o.get("then") == "sales_discount",
                  "loss_reasons": metrics.reasons(row[2]) if o.get("stage") in ("OTLOZHENA", "OTMENENA") else [],
                  "defer": o.get("stage") == "OTLOZHENA",
                  "claim": {"reasons":report_inputs.CLAIM_TYPES, "sources":report_inputs.SOURCES,
                            "reviews":report_inputs.reviews(store, row[1])} if o.get("then")=="claim" else None,
                  "all": bool(o.get("all_checks")),
                  "keep": bool(o.get("keep")),
                  "pri": i == 0 and o["label"] != "Загрузить"} for i, o in enumerate(opts)],
    }


def mail_preview(store, step: dict, deal: dict, row: tuple, engine=None) -> dict | None:
    """Письмо, которое бот отправит по кнопке «Отправить»: кому, тема, текст, вложения."""
    mail = step.get("mail")
    if not mail:
        return None
    values = {**deal, "person": task_person(engine, row[0], row[4]) if engine and row[0] else PROCESS["roles"][row[4]]["person"]}
    files = [doc_out(d[-1]) for kind in mail.get("attach") or [] for d in [store.docs(deal.get("id") or row[1], kind)] if d]
    return {"to_field": mail.get("to"), "subject": fill(mail.get("subject") or "", values) or "",
            "body": fill(mail.get("body") or "", values) or "", "files": files}


def task_name(views: ChatViews, task_id: str) -> str:
    """Название задачи по шагу процесса (без запроса в CRM): «К задаче: …» у файла."""
    row = views.engine.store.task_row(task_id) if task_id else None
    step = step_of(row) if row else None
    return (step.get("title") or step["task"].split(".")[0]) if step else ""


def answers_of(views: ChatViews, deal: dict, roles: list[str]) -> list[dict]:
    """Сделанные задачи нового вида: серая строка «СДЕЛАНО», ответ человека пузырём, ответ бота."""
    out = []
    for a in views.engine.store.answers(deal["id"], roles):
        step = a["step"]
        title = step.get("title") or (step.get("task") or "").split(".")[0]  # карточка старого вида — по тексту задачи
        if not title:
            continue
        reply = a["reply"]
        if step.get("id") in ("П7/2", "П7/3", "П7/4"):
            # Старые ответы уже записаны с номерами параллельных согласований.
            reply = re.sub(r"На этом шаге ещё ждём: [^\r\n]+", lambda m: re.sub(r" \(П7/[234]\)(?=[,.])", "", m[0]), reply)
        out.append({
            "task_id": a["task_id"], "at": a["at"], "title": title,
            "head": re.sub(r"^Продажи · П[1-7]$", "Продажи", step.get("head") or "")
                    or (f"Шаг {step['card']}" if step.get("card") else ""),
            "ask": fill(step.get("ask") or "", {
                **views.engine.trucks.view(deal, step),
                **({"managerName": task_person(views.engine, a["task_id"], a["role"])}
                   if "{managerName" in (step.get("ask") or "") else {})}) or step.get("ask") or "",
            "label": a["label"], "reply": reply, "files": a["data"].get("files") or [],
            "fields": [{"label": f["label"], "value": fill("{" + f["key"] + "}", a["data"].get("fields", {})) or ""}
                       for f in step.get("fields") or [] if a["data"].get("fields", {}).get(f["key"])],
            "reason": a["data"].get("reason") or "", "checks": a["data"].get("checks") or [],
            # Экран «Отправлено» — только в той сделке, из которой отправляли.
            "request": views.engine.requests.result(a["data"]["truck"])
            if a["data"].get("truck") and not a["data"].get("auto") else None,
            "kept": bool(a["data"].get("kept")),
            # Что этот ответ написал в группу проекта — показываем и в чате сделки (замечание босса).
            "posted": a["data"].get("posted") or [],

            # «Подписано. Дальше — подпись Жени. · Юлия ✓ · Женя»: кто уже подписал этот документ.
            "signers": [{"person": PROCESS["roles"][r]["person"], "done": r in signed}
                        for signed in [views.engine.store.signed(deal["id"], a["data"]["sign"]) if a["data"].get("sign") else set()]
                        for r in (step.get("signers") or [] if a["data"].get("sign") else [])],
        })
    return out


def step_title(step: dict) -> str:
    return step.get("title") or (step.get("task") or "").split(".")[0]


def progress_of(views: ChatViews, deal: dict) -> dict:
    """«Ход сделки» для прогресс-бара: этапы по порядку (сделан / сейчас / дальше / не нужен) и по текущему этапу —
    кто уже сделал, у кого задача сейчас, кто следующий. Плюс параллельные задачи (монтаж) с других этапов.
    Только из базы моста и процесса — без запросов в CRM."""
    store, key = views.engine.store, deal.get("stage")
    cur_stage, cur_wave, held = store.deal(deal["id"])
    order = [s for s in PROCESS["stages"] if not s.get("service")]
    idx = next((i for i, s in enumerate(order) if s["key"] == key), None)
    stages = []
    for i, s in enumerate(order):
        state = ("skip" if not views.engine.needed(deal, s) else
                 "done" if idx is not None and (i < idx or key == "OPLACHENO") else "now" if i == idx else "next")
        stages.append({"key": s["key"], "label": s["label"], "state": state})
    rows = store.db.execute(
        "select id, stage, wave, role, card, blocking, done, spec from task where deal_id=? order by coalesce(at, ''), rowid", (deal["id"],)
    ).fetchall()

    def item(role: str, title: str, state: str, card: str = "", task_id: str = "") -> dict:
        r = PROCESS["roles"][role]
        return {"person": task_person(views.engine, task_id, role) if task_id else r["person"], "role": r["name"],
                "title": title, "state": state, "card": card, "id": task_id}

    steps, side = [], []
    if key in STAGES and not STAGES[key].get("service") and key != "OPLACHENO":
        for task_id, st, wave, role, card, blocking, done, spec in rows:
            step = json.loads(spec) if spec else {}
            if st == key and blocking:
                steps.append(item(role, step_title(step), "done" if done else "now", card, task_id))
        # Дальше на этом этапе: следующие волны по процессу (если нужны по флагам сделки).
        for w in (STAGES[key].get("waves") or [])[cur_wave + 1:] if cur_stage == key else []:
            for s in w:
                if s.get("blocking", True) and views.engine.needed(deal, s):
                    steps.append(item(s["role"], step_title(s), "next", s["card"]))
    for task_id, st, wave, role, card, blocking, done, spec in rows:
        if not done and (not blocking or st != key):
            side.append(item(role, step_title(json.loads(spec) if spec else {}), "now", card, task_id))
    nxt = STAGES[key].get("next") if key in STAGES else None
    return {"stages": stages, "steps": steps, "side": side, "held": held or "",
            "next_stage": STAGES[nxt]["label"] if nxt in STAGES else ""}


def moves_of(views: ChatViews, deal_id: str) -> list[dict]:
    """Смены этапа и кто их вызвал: этап переводит закрытая задача — последняя «done» перед сменой."""
    out, by = [], ""
    for at, kind, text in views.engine.store.db.execute(
            "select at, kind, text from event where deal_id=? and kind in ('done','stage') order by id", (deal_id,)):
        if kind == "done":
            by = text.split(" подтвердил")[0]
        else:
            out.append({"at": at, "text": text, "by": by})
    return out


def group_text(title: str, deal: dict) -> str:
    """Пояснение под статусом из `group_texts`; в записи журнала поля ключа уже подставлены."""
    for key, lines in PROCESS.get("group_texts", {}).items():
        if re.fullmatch(".*".join(map(re.escape, re.split(r"\{[^}]*\}", key))), title):
            return "\n".join(filter(None, (fill(line, deal) for line in lines)))
    return ""


def next_steps(views: ChatViews, deal_id: str, feed: list[dict]) -> None:
    """«Дальше · Юлия: …» под статусом: первая задача, которую бот поставил сразу после этой новости."""
    tasks = views.engine.store.db.execute(
        "select id, at, text from event where deal_id=? and kind='task' order by id", (deal_id,)).fetchall()
    when = datetime.fromisoformat
    for item, following in zip(feed, [*feed[1:], None]):
        if item["title"] == "Сделка стоит":  # она стоит: задачи, поставленные рядом, к этой новости не относятся
            continue
        for event_id, at, text in tasks:
            if event_id <= item["id"] or (following and event_id >= following["id"]):
                continue
            if (when(at) - when(item["at"])).total_seconds() <= 60:
                person, _, title = text.removeprefix("Задача для ").partition(": ")
                title = re.split(r"[.:](?:\s|$)", title)[0]  # только суть задачи, без перечня после двоеточия
                item["next"] = f"{person}: {title[:1].lower() + title[1:]}"
            break


def feed_of(views: ChatViews, deal: dict) -> list[dict]:
    """Лента группы проекта: статусы бота «В группу», смены этапа и проблемы — только факты по процессу."""
    deal_id = deal["id"]
    rows = views.engine.store.db.execute(
        "select id, at, kind, text from event where deal_id=? and kind in ('group','stage','manual','problem','held','signatures_reviewed')"
        " order by id", (deal_id,)).fetchall()
    when = datetime.fromisoformat
    # «В группу» пишется за секунды до перевода этапа тем же ответом — одну новость дважды не показываем.
    posted = [(when(at), text.removeprefix("В группу: ")) for _, at, kind, text in rows if kind == "group"]
    # Ответы, которые писали в группу: в них названия записей, файлы и поля сделки на тот момент.
    sent = [(when(at), data) for at, raw in views.engine.store.db.execute(
        "select at, data from answer where deal_id=? order by at", (deal_id,))
        if (data := json.loads(raw or "{}")).get("posted")]
    out: list[dict] = []
    for event_id, at, kind, text in rows:
        files: list[dict] = []
        title, body = text, ""
        if kind == "group":
            title = text.removeprefix("В группу: ")
            found = next((s for s in sent if title in s[1]["posted"]
                          and 0 <= (s[0] - when(at)).total_seconds() <= 60), None)
            if found:
                found[1]["posted"].remove(title)
                files = found[1].get("files") or []
            body = group_text(title, found[1].get("snapshot") or deal if found else deal)
        elif kind == "stage" and text.startswith("Сделка в процессе:"):
            title = "Группа проекта создана"
        elif kind in ("stage", "manual"):
            head, _, body = text.partition(" — ")
            labels = re.findall(r"«([^»]*)»", head)
            if not labels:
                continue
            title = f"Сделка в «{labels[-1]}»"
            # Ручной перевод в CRM показываем всегда: это не повтор записи бота.
            if kind == "stage" and any(abs((when(at) - t).total_seconds()) <= 60
                                       and (g == labels[-1] or g.startswith("Сделка в «")) for t, g in posted):
                continue
        elif kind == "problem":
            title, _, body = text.partition(". Причина: ")
        elif kind == "held":
            title, body = "Сделка стоит", text.removeprefix("Стоит: ")
        elif kind == "signatures_reviewed":
            title, body = "Подписи проверены вручную", text
        item = {"id": event_id, "at": at, "prob": kind in ("problem", "held"), "title": title, "text": body,
                "files": files, "next": ""}
        if out and (out[-1]["title"], out[-1]["text"]) == (title, body):
            out[-1] = item  # тот же ответ нажали повторно — в ленте одна строка
        else:
            out.append(item)
    next_steps(views, deal_id, out)
    return out


def without_title(body: str, title: str) -> str:
    """Карточка старого вида: название — первое предложение задачи, а текст начинается с него же. Дважды не показываем."""
    rest = body.removeprefix(title)
    if rest == body or (rest and rest[0] not in ".\n"):
        return body
    return rest.lstrip(". \n")


def auto_closed(views: ChatViews, roles: list[str], deals: dict) -> list[dict]:
    """«Закрыто автоматически» на «Сегодня»: задачи, которые сегодня закрыла чужая заявка на логистику."""
    from core_context import can_see_deal
    today = datetime.now(BUSINESS_TZ).date()
    marks = ",".join("?" * len(roles)) or "null"
    out = []
    for deal_id, at, data, spec in views.engine.store.db.execute(
            f"select a.deal_id, a.at, a.data, t.spec from answer a join task t on t.id=a.task_id"
            f" where a.role in ({marks}) order by a.at", tuple(roles)).fetchall():
        if (json.loads(data or "{}").get("auto") and deal_id in deals and can_see_deal(views.engine, deal_id)
                and datetime.fromisoformat(at).astimezone(BUSINESS_TZ).date() == today):
            out.append({"deal_id": deal_id, "deal": short_name(deals[deal_id].get("name")),
                        "title": json.loads(spec or "{}").get("title") or ""})
    return sorted(out, key=lambda x: x["deal"])


def me(views: ChatViews, agent: str) -> dict:
    roles = views.roles(agent)
    deals = {d["id"]: d for d in views.crm.list("opportunities")}
    tasks = []
    opened = dict(views.engine.store.db.execute("SELECT id, at FROM task WHERE done=0"))
    for _, _, _, row, task, _, holds in views.live_items(agent):
        deal = deals.get(row[1]) or {}
        title = clean_title(task.get("title"))
        raw = (task.get("bodyV2") or {}).get("markdown") or ""
        body = without_title(re.sub(r"\n{3,}", "\n\n", NOISE.sub("", raw)).strip(), title)
        lab, hot = urgency(task)
        step = step_of(row) or {}
        if not step.get("title") and (step.get("branch")=="claim" or any(
                o.get("stage") in ("OTLOZHENA", "OTMENENA") for o in options_of(step))):
            step = {**step, "title": title, "ask": step.get("task") or title}
        whole = views.engine.trucks.view(deal, step)  # общий шаг фуры подписан всеми её заказами
        label = short_name(whole.get("name"))
        if len(views.engine.trucks.of_deal(row[1])) > 1 and step.get("truck"):
            label += f" · Фура {views.engine.trucks.get(step['truck'])['no']}"
        tasks.append({
            "id": row[0], "deal_id": row[1], "deal": label, "deal_full": whole.get("name") or "",
            "opened_at": opened.get(row[0]) or task.get("createdAt"),
            "waiting": metrics.waiting(views.engine.store, row[0]),
            "color": color_of(row[1]), "letter": letter_of(deal.get("name")),
            "title": title, "body": body[:2500], "card": row[5], "person": task_person(views.engine,row[0],row[4]),
            "stage": STAGES[row[2]]["label"] if row[2] in STAGES else row[2],
            "due": lab, "due_date": day_month(task.get("dueAt")), "hot": hot, "holds": holds,
            "in_request": ((views.engine.trucks.get(step.get("truck")) or {}).get("data") or {}).get("request", ""),
            "branch": bool(step.get("branch")), "options": options(row, title), "by_bot": "Подготовил бот" in raw,
            "draft": f"{CMD_DRAFT} {title[:50]} [{row[0][:8]}]",
            **(card_of(views, step, deal, row) if step.get("title") else {}),
        })
    mine = {d for (d,) in views.engine.store.db.execute(
        f"select distinct deal_id from task where role in ({','.join('?' * len(roles)) or 'null'})", tuple(roles))} if roles else set()
    projects = []
    for deal in deals.values():
        from core_context import can_see_deal
        if not can_see_deal(views.engine,deal['id']):
            continue
        key = deal.get("stage")
        if key not in STAGES or (agent != "rukovoditel" and deal["id"] not in mine):
            continue
        events = views.engine.store.db.execute(
            "select at, kind, text from event where deal_id=? order by id desc limit 40", (deal["id"],)
        ).fetchall()
        scheduled = []
        for row in views.open_rows(agent):
            step = step_of(row) or {}
            if row[1] == deal["id"] and not views.engine.available(step, deal):
                when=views.engine.available_on(step,deal)
                scheduled.append({"id": row[0], "title": step_title(step), "date": when.strftime('%d.%m.%Y') if when else 'После предыдущих шагов'})
        projects.append({
            "id": deal["id"], "name": short_name(deal.get("name")), "full": deal.get("name") or "",
            # «Завершённые» на главной: оплаченные и отменённые — отдельным разделом под «Моими проектами».
            "closed": key in ("OPLACHENO", "OTMENENA"),
            "color": color_of(deal["id"]), "letter": letter_of(deal.get("name")),
            "stage": STAGES[key]["label"], "phase": phase_of(key), "turn": turn_line(views, deal, roles),
            "events": [{"at": at, "kind": kind, "text": text} for at, kind, text in reversed(events)],
            # Все смены этапа (их немного): строка «Бот перевёл сделку» под ответом, который её вызвал.
            "moves": moves_of(views, deal["id"]),
            "progress": progress_of(views, deal),
            "trucks": views.engine.trucks.summary(deal["id"]),
            "log": answers_of(views, deal, roles),
            "scheduled": scheduled,
            "feed": feed_of(views, deal),
            # Файлы, загруженные не ответом на карточку нового вида (чат, «+», старые карточки).
            # Результаты ПТО тоже здесь: они остаются под рукой и после того, как задача закрыта.
            "uploads": [{**doc_out(d), "at": d["at"], "task_id": d["task_id"], "task": task_name(views, d["task_id"]),
                         "pto": d["id"] in from_pto, "pto_note": from_pto.get(d["id"], "")}
                        for from_pto in [views.pto.report_notes(deal["id"]) if views.pto else {}]
                        for d in views.engine.store.docs(deal["id"]) if d["kind"] == "other" or d["id"] in from_pto],
        })
    projects.sort(key=lambda p: p["name"])
    return {
        "agent": agent, "title": PROCESS["agents"].get(agent, {}).get("title", agent),
        "people": [PROCESS["roles"][r]["person"] for r in roles],
        "roles": [PROCESS["roles"][r]["name"] for r in roles],
        "phases": [p["name"] for p in PROCESS.get("phases", [])],
        "tasks": tasks, "projects": projects, "auto_closed": auto_closed(views, roles, deals),
        "members": len({r["person"] for r in PROCESS["roles"].values()}),
    }
