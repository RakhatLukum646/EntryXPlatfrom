"""Small sales extension of the existing deal process, not a separate CRM."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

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
        if issued > today:
            raise ValueError("Дата отправленного КП не может быть в будущем.")
        until, days = issued, 0
        while days < 10:
            until += timedelta(days=1)
            days += until.weekday() < 5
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


class NewSale(BaseModel):
    name: str = Field(min_length=1, max_length=200)


def configure_sales(app, crm, engine, lock):
    router = APIRouter()

    def manager(request):
        allowed = getattr(request.state, "agents", [])
        if not getattr(request.state, "user", None) or (allowed is not None and "manager" not in allowed):
            raise HTTPException(403, "Создание сделки доступно менеджеру")

    @router.get("/sales/new", include_in_schema=False)
    def page(request: Request):
        manager(request)
        return FileResponse(Path(__file__).with_name("static") / "sales-new.html", headers={"Cache-Control": "no-store"})

    @router.post("/api/sales/deals")
    def create(body: NewSale, request: Request):
        manager(request)
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "Введите название объекта")
        with lock:
            deal = crm.create("opportunities", {"name": name, "stage": SALES_START})
            engine.on_deal(deal)
        return {"id": deal["id"], "url": "/app?agent=manager#deal=" + deal["id"]}

    app.include_router(router)
