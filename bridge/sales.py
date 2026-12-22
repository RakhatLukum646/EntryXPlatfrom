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
from sales_intake import SOURCE_KIND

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


class NewSale(BaseModel):
    startStage: Literal["SALES_NEW", "DOGOVOR"] = SALES_START
    doorsCount: int | None = Field(default=None, gt=0, le=999999)
    channel: str = Field(default="", pattern="^(Звонок|WhatsApp|Тендер|Повторный)?$")
    confirmedDuplicate: bool = False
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
    """Поля новой сделки; тип дверей — по вариантам из процесса."""
    def find(node):
        if isinstance(node, dict):
            if node.get("id") == "П2/1":
                return node
            node = list(node.values())
        if isinstance(node, list):
            for item in node:
                if (hit := find(item)):
                    return hit
        return None
    step = find(process.get("stages")) or {}
    doors = next((f for f in step.get("fields") or [] if f.get("key") == "techDoors"), {})
    out = {}
    if body.doorType:
        choices = doors.get("choices") or ["Технические", "Квартирные"]
        door_type = "Квартирные" if body.doorType == "Входные" else body.doorType
        if door_type not in (*choices, "Межкомнатные", "Разные"):
            raise HTTPException(422, "Тип дверей: выберите вариант из списка")
        out["salesDoorType"] = door_type
        if door_type in choices:
            out["techDoors"] = door_type == choices[0]
    if body.channel:
        out["salesLeadChannel"] = body.channel
    if body.doorsCount:
        out["doorsCount"] = str(body.doorsCount)
    link = (body.gisLink or "").strip()
    if link and not re.match(r"https?://\S+$", link):
        raise HTTPException(422, "Ссылка 2ГИС должна начинаться с https://")
    phone = (body.contactPhone or "").strip()
    if phone:
        digits = re.sub(r"\D", "", phone)
        if len(digits) != 11 or digits[0] not in "78":
            raise HTTPException(422, "Телефон контакта: укажите номер полностью, например +7 701 123 45 67")
        phone = "+7" + digits[1:]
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

    @router.post("/api/sales/preview")
    def preview_source(request: Request, file: UploadFile):
        from sales_intake import source_file, preview
        manager(request)
        return preview(*source_file(file))

    @router.post("/api/sales/with-source")
    def with_source(request: Request, file: UploadFile, draft: str = Form(...)):
        from sales_intake import source_file
        manager(request)
        try:
            body = NewSale.model_validate_json(draft)
        except ValueError:
            raise HTTPException(422, "Проверьте поля сделки")
        return save(body, request, source_file(file))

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
            intake = preview(*source, convert=False)
            extracted = intake["fields"]
            prefill = {key: extracted[key] for key in ("doorType", "objectAddress", "doorsCount")
                       if key in extracted and not getattr(body, key)}
            effective = NewSale.model_validate({**body.model_dump(), **prefill})
        else:
            effective = body
        extra = first_card_fields(effective, PROCESS)
        if body.customerCompany.strip():
            extra['customerCompany'] = ' '.join(body.customerCompany.split())
        with lock:
            if hasattr(crm, 'refresh'):
                crm.refresh('opportunities')
            if not body.confirmedDuplicate and any(object_key(d.get('name')) == object_key(name) for d in crm.list('opportunities')):
                raise HTTPException(409, "Объект с таким названием уже есть. Откройте его в CRM или уточните очередь и корпус.")
            if not body.customerCompany.strip():
                raise HTTPException(422, "Укажите заказчика")
            owner = request.state.user
            if request.state.agents is None:
                choices = managers(request)
                chosen = next((m for m in choices if m["login"] == body.managerLogin), None)
                if not chosen:
                    raise HTTPException(422, "Выберите менеджера, на которого заводим сделку")
                owner = chosen["login"]
            extra["managerLogin"] = owner
            accounts = getattr(engine, "accounts", None)
            if accounts and not any(p["login"] == owner and p["active"] and not p["archived"]
                                    and "manager" in p["roles"] for p in accounts.list()):
                raise HTTPException(422, "Выберите активного менеджера, которому можно назначить новую сделку")
            if source:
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
                engine.store.add_doc(doc_id, deal["id"], "", SOURCE_KIND, filename, len(data), "manager")
                from sales_book import book_of
                book_of(engine).add(deal["id"], "intake", intake["fields"])
            deal = {**deal, **extra, "stage": body.startStage}
            engine.on_deal(deal)
        return {"id": deal["id"], "url": "/app?agent=manager#deal=" + deal["id"]}

    app.include_router(router)
