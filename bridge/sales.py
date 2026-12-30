"""Small sales extension of the existing deal process, not a separate CRM."""
import re
from typing import Literal
from datetime import date
from decimal import Decimal, ROUND_FLOOR

from uuid import uuid4
from fastapi import UploadFile, Form, APIRouter, HTTPException, Request
from urllib.parse import quote

from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sales_intake import DOOR_TYPES, SOURCE_KIND
from deal_names import short_name, similar_names

SALES_START = "SALES_NEW"


def sales_fields(step, option, deal, values, today):
    """Validate before any file/CRM write and derive fields on the server."""
    if not option.get("save"):
        return values
    rule = step.get("sales_rule")
    result = dict(values)
    if rule == "economics":
        revenue, cost = Decimal(values["salesRevenue"]), Decimal(values["salesCost"])
        if revenue <= 0 or cost < 0 or not revenue.is_finite() or not cost.is_finite():
            raise ValueError("Укажите положительную выручку и неотрицательные затраты.")
        margin = (revenue - cost) * 100 / revenue
        result.update(salesMargin=str(margin.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)),
                      salesNeedsMarginApproval=margin < 10, salesMarginApproved=False)
    elif rule == "offer":
        if deal.get("salesNeedsMarginApproval") and not deal.get("salesMarginApproved"):
            raise ValueError("Низкая маржа ещё не согласована опердиром.")
        if result.get('salesOfferCompany') not in ('Entryx', 'MCPG'):
            raise ValueError('Выберите нашу ТОО для КП.')
        for key, label, limit in (('salesOfferDelivery', 'Срок поставки', 200),
                                  ('salesOfferPayment', 'Условия оплаты', 1000)):
            value = (result.get(key) or '').strip()
            if not value or len(value) > limit:
                raise ValueError(f'Заполните поле «{label}» (до {limit} символов).')
            result[key] = value
        issued = date.fromisoformat(values["salesOfferDate"])
        from business_calendar import add_bank_days
        until = add_bank_days(issued, 10)
        if until < today:
            raise ValueError("Срок действия КП уже истёк. Загрузите актуальное КП.")
        result["salesOfferValidUntil"] = until.isoformat()
    elif rule == "customer_decision" and not option.get("keep"):
        until = deal.get("salesOfferValidUntil")
        if not until or date.fromisoformat(until) < today:
            raise ValueError("КП истекло или срок не указан. Вернитесь к пересчёту и обновите КП.")
    elif rule == "contract_review" and not values.get("salesManagerReviewed"):
        raise ValueError("Перед согласованием менеджер должен изучить договор.")
    return result


def display_name(value):
    import re
    return re.sub(r'^жк(?=\s|$)', 'ЖК', ' '.join(value.split()), flags=re.I)


def object_key(value):
    import re
    return re.sub(r'[\W_]+', '', display_name(value or '').casefold().removeprefix('жк ').replace('ё','е'))


def normalize_phone(value):
    """8701… и +7701… — один номер; храним как +7XXXXXXXXXX."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10:
        return "+7" + digits
    if len(digits) != 11 or digits[0] not in "78":
        raise ValueError("Проверьте номер: нужно 10 цифр после +7.")
    return "+7" + digits[1:]


CLOSED_STAGES = {"OTMENENA", "OPLACHENO"}


class NewSale(BaseModel):
    startStage: Literal["SALES_NEW", "DOGOVOR"] = SALES_START
    doorsCount: int | None = Field(default=None, gt=0, le=999999)
    channel: str = Field(default="", pattern="^(Звонок|WhatsApp|Тендер|Повторный)?$")
    confirmedDuplicate: bool = False
    # Ответ на «Это ТЗ заказчика?» и на сводку по фото или скану.
    tzAnswer: str = Field(default="", pattern="^(yes|no)?$")
    summaryChecked: str = Field(default="", pattern="^(confirmed|skipped)?$")
    managerLogin: str = Field(default='', max_length=120)  # только админ: на какого менеджера заводим сделку
    customerCompany: str = Field(default='', max_length=200)
    name: str = Field(min_length=1, max_length=200)
    # Необязательные поля формы «/создать» в чате: те же, что менеджер проверяет на П1/1.
    doorType: str | None = Field(default=None, max_length=40)
    objectAddress: str | None = Field(default=None, max_length=300)
    gisLink: str | None = Field(default=None, max_length=500)
    contactName: str | None = Field(default=None, max_length=120)
    contactPhone: str | None = Field(default=None, max_length=40)


def first_card_fields(body: NewSale, process) -> dict:
    """Поля новой сделки; список типов дверей — один на все экраны."""
    out = {}
    if body.doorType:
        door_type = "Квартирные" if body.doorType == "Входные" else body.doorType
        if door_type not in DOOR_TYPES:
            raise HTTPException(422, "Тип дверей: выберите вариант из списка")
        out["salesDoorType"] = door_type
        if door_type != "Разные":
            out["techDoors"] = door_type == "Технические"
    if body.channel:
        out["salesLeadChannel"] = body.channel
    if body.doorsCount:
        out["doorsCount"] = str(body.doorsCount)
    link = (body.gisLink or "").strip()
    if link and not re.match(r"https?://\S+$", link):
        raise HTTPException(422, "Ссылка 2ГИС должна начинаться с https://")
    phone = (body.contactPhone or "").strip()
    if phone:
        try:
            phone = normalize_phone(phone)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    for key, value in (("objectAddress", body.objectAddress), ("gisLink", link),
                       ("salesContactName", body.contactName), ("salesContactPhone", phone)):
        if (value or "").strip():
            out[key] = value.strip()
    return out


def configure_sales(app, crm, engine, lock, files_dir=None):
    from sales_workspace import configure_workspace
    configure_workspace(app, crm, engine, lock)
    router = APIRouter()

    def manager(request):
        allowed = getattr(request.state, "agents", [])
        if not getattr(request.state, "user", None) or (allowed is not None and "manager" not in allowed):
            raise HTTPException(403, "Создание сделки доступно менеджеру")

    # Отдельной страницы больше нет (правка Юсупа 18.12): сделку создают в чате словом «создать».
    # Старые ссылки и закладки ведут в чат менеджера с открытой формой.
    @router.get("/sales/new", include_in_schema=False)
    def page(request: Request):
        manager(request)
        return RedirectResponse("/app?agent=manager&question=" + quote("/создать") + "#achat", 303)

    def managers(request):
        """Менеджеры, на которых админ может завести сделку. Менеджеру список не нужен: сделка его собственная."""
        accounts = getattr(engine, "accounts", None)
        if getattr(request.state, "agents", []) is not None or not accounts:
            return []
        return [{"login": p["login"], "name": p["name"]} for p in accounts.list() if p["active"] and "manager" in p["roles"]]

    @router.get("/api/sales/managers")
    def manager_choices(request: Request):
        manager(request)
        return managers(request)

    @router.get("/api/sales/suggestions")
    def suggestions(request: Request):
        from core_context import can_see_deal
        manager(request)
        return [{k: d.get(k) for k in ("id", "name", "customerCompany", "stage")}
                for d in crm.list("opportunities") if can_see_deal(engine, d["id"])]

    def vision():
        return getattr(getattr(engine, "document_reviewer", None), "vision", None)

    def duplicates(name):
        """Открытые сделки с похожим названием, в том числе чужие: у чужих только название, этап и менеджер."""
        from core_context import can_see_deal
        from engine import STAGES
        accounts = getattr(engine, "accounts", None)
        names = {p["login"]: p["name"] for p in accounts.list()} if accounts else {}
        found = []
        for deal in crm.list("opportunities"):
            stage = deal.get("stage")
            if stage in CLOSED_STAGES or not similar_names(name, short_name(deal.get("name"))):
                continue
            mine = can_see_deal(engine, deal["id"])
            label = STAGES.get(stage, {}).get("label", stage or "")
            found.append({"name": deal.get("name"), "stage": label.split(" · ")[0],
                          "manager": names.get(deal.get("managerLogin")) or "Не назначен",
                          "id": deal["id"] if mine else None})
        return found

    @router.get("/api/sales/duplicates")
    def duplicate_names(request: Request, name: str):
        manager(request)
        return duplicates(name[:200])

    @router.post("/api/sales/preview")
    def preview_source(request: Request, file: list[UploadFile]):
        from sales_intake import source_files, preview
        manager(request)
        return preview(*source_files(file), vision=vision())

    @router.post("/api/sales/with-source")
    def with_source(request: Request, file: list[UploadFile], draft: str = Form(...)):
        from sales_intake import source_files
        manager(request)
        try:
            body = NewSale.model_validate_json(draft)
        except ValueError:
            raise HTTPException(422, "Проверьте поля сделки")
        return save(body, request, source_files(file))

    @router.post("/api/sales/deals")
    def create(body: NewSale, request: Request):
        return save(body, request)

    def save(body, request, source=None):
        manager(request)
        if source and body.startStage == "DOGOVOR":
            raise HTTPException(422, "Загрузите подписанный договор и спецификацию в первой задаче сделки")
        name = display_name(body.name)
        if not object_key(name) or name == "ЖК":
            raise HTTPException(422, "Введите название объекта")
        from engine import PROCESS
        intake = {}
        if source:
            from sales_intake import preview
            intake = preview(*source, convert=False, vision=vision())
            extracted = intake["fields"]
            if body.tzAnswer == "no":
                source, extracted = None, {}
            prefill = {key: extracted[key] for key in ("doorType", "objectAddress", "doorsCount", "customerCompany")
                       if key in extracted and not getattr(body, key)}
            effective = NewSale.model_validate({**body.model_dump(), **prefill})
        else:
            effective = body
        extra = first_card_fields(effective, PROCESS)
        if effective.customerCompany.strip():
            extra['customerCompany'] = ' '.join(effective.customerCompany.split())
        with lock:
            if hasattr(crm, 'refresh'):
                crm.refresh('opportunities')
            if not body.confirmedDuplicate and (found := duplicates(name)):
                first = found[0]
                raise HTTPException(409, f"Похоже, сделка «{first['name']}» уже есть ({first['stage']}, {first['manager']}).")
            if not effective.customerCompany.strip():
                raise HTTPException(422, "Укажите заказчика")
            owner = request.state.user
            if request.state.agents is None:
                choices = managers(request)
                chosen = next((m for m in choices if m["login"] == body.managerLogin), None)
                if not chosen:
                    raise HTTPException(422, "Выберите менеджера")
                owner = chosen["login"]
            extra["managerLogin"] = owner
            accounts = getattr(engine, "accounts", None)
            if accounts and not any(p["login"] == owner and p["active"] and not p["archived"]
                                    and "manager" in p["roles"] for p in accounts.list()):
                raise HTTPException(422, "Выберите активного менеджера, которому можно назначить новую сделку")
            customer_tz = source and intake.get("documentKind") != "contract"
            if customer_tz:
                extra["salesTzSource"] = "От заказчика"
            deal = crm.create("opportunities", {"name": name, "stage": body.startStage, **extra})
            if accounts:
                accounts.include_created_deal(owner, deal["id"], request.state.user)
            if source:
                filename, data = source
                doc_id = str(uuid4())
                folder = files_dir / deal["id"]
                folder.mkdir(parents=True, exist_ok=True)
                (folder / (doc_id + "_source." + filename[-5:].lower().split(".")[-1])).write_bytes(data)
                engine.store.add_doc(doc_id, deal["id"], "", SOURCE_KIND if customer_tz else "other",
                                     filename, len(data), "manager")
                from sales_book import book_of
                book_of(engine).add(deal["id"], "intake", intake["fields"])
                if body.tzAnswer == "yes" and intake.get("question"):
                    engine.store.log(deal["id"], "doc_check_skipped",
                                     f"{request.state.user}: подтвердил, что «{filename}» — ТЗ заказчика. {intake['question']}")
                if intake.get("needsConfirm") or intake.get("warning"):
                    how = "подтвердил сводку" if body.summaryChecked == "confirmed" else "продолжил без проверки"
                    engine.store.log(deal["id"], "doc_check_skipped",
                                     f"{request.state.user}: {how}: «{filename}». {intake.get('warning') or intake.get('summary')}"[:900])
            deal = {**deal, **extra, "stage": body.startStage}
            engine.on_deal(deal)
        return {"id": deal["id"], "url": "/app?agent=manager#deal=" + deal["id"]}

    app.include_router(router)
