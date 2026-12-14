"""Проверенные дополнительные факты. Идентификатор источника делает повторный импорт идемпотентным."""

import json
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Money = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Text = Annotated[str, Field(min_length=1, max_length=256)]


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    key: Text
    day: date


class Plan(Fact):
    kind: Literal["plan"]
    login: Text
    until: date
    amount: Money


class Absence(Fact):
    kind: Literal["absence"]
    login: Text
    until: date


class Effort(Fact):
    kind: Literal["effort"]
    step: Text
    minutes: Money
    hourly_rate: Money | None = None
    sla_hours: Money | None = None


class Targets(Fact):
    kind: Literal["targets"]
    reaction_minutes: float | None = Field(None, gt=0)
    unload_per_door: float | None = Field(None, gt=0)
    min_load_percent: int | None = Field(None, gt=0, le=100)
    max_late_percent: int | None = Field(None, ge=0, le=100)
    max_invoice_error_percent: int | None = Field(None, ge=0, le=100)
    max_reply_hours: Money | None = None
    max_defects_per_100: Money | None = None
    max_mismatches_per_100: Money | None = None
    score_strong: int | None = Field(None, gt=0, le=100)
    score_normal: int | None = Field(None, gt=0, le=100)
    cycle_days: int | None = Field(None, gt=0)
    documents_percent: int | None = Field(None, gt=0, le=100)
    tasks_percent: int | None = Field(None, gt=0, le=100)
    shipment_percent: int | None = Field(None, gt=0, le=100)
    stage_days: dict[Text, Annotated[int, Field(gt=0)]] | None = None


class DealFact(Fact):
    deal_id: Text


class Delivery(DealFact):
    kind: Literal["delivery"]
    signed: date | None = None
    waybill: date | None = None
    paid: date | None = None
    shipped: date | None = None
    ready: date | None = None
    border: date | None = None
    delivered: date | None = None
    full: bool | None = None
    revenue: Money | None = None
    factory_cost: Money | None = None
    factory_paid: Money | None = None
    transport: Money | None = None
    unload: Money | None = None
    compensation: Money | None = None
    city: Text | None = None
    reply_hours: Money | None = None
    invoice_error: bool | None = None
    team: Text | None = None
    workers: int | None = Field(None, ge=0)
    actual_workers: int | None = Field(None, ge=0)
    hours: Money | None = None
    actual_hours: Money | None = None
    agreed: Money | None = None
    confirmed: bool | None = None


class Trip(Fact):
    kind: Literal["trip"]
    truck_id: Text
    arrival: date | None = None
    border_days: Money | None = None
    direction: Text | None = None


class Issue(DealFact):
    kind: Literal["issue", "claim"]
    source: Literal["Завод", "Логистика", "Перевозчик", "ENTRYX", "Заказчик"]
    reason: Text
    title: Text
    stage: Text
    note: Text | None = None
    position: Text | None = None
    truck_id: Text | None = None
    review: Text | None = None
    delay: Money | None = None
    cost: Money | None = None
    compensation: Money | None = None
    resolved: date | None = None

    @model_validator(mode="after")
    def valid_claim(self):
        if self.kind == "claim" and (
            not self.position
            or self.reason
            not in ("Брак", "Пересорт", "Повреждение в пути", "Ошибка спецификации", "Недостача")
        ):
            raise ValueError("Укажите позицию и причину рекламации из справочника.")
        return self


class Position(DealFact):
    kind: Literal["position"]
    review: Text
    position: Text
    source: Literal["Счёт завода", "Спецификация заказчика"] | None = None
    caught: Literal["bot", "human", "missed"] | None = None
    cost: Money | None = None


class BotAction(DealFact):
    kind: Literal["bot"]
    step: Text
    accepted: bool | None = None
    model_cost: Money | None = None
    automated: bool = False


class Import(BaseModel):
    facts: list[
        Annotated[
            Plan | Absence | Effort | Targets | Delivery | Trip | Issue | Position | BotAction,
            Field(discriminator="kind"),
        ]
    ] = Field(min_length=1, max_length=5000)


def save(store, batch, actor, deals, logins):
    now = datetime.now(timezone.utc).isoformat()
    with store.lock:
        for f in batch.facts:
            if isinstance(f, DealFact) and f.deal_id not in deals:
                raise ValueError("Сделка не найдена")
            if isinstance(f, (Plan, Absence)) and (f.login not in logins or f.until < f.day):
                raise ValueError("Проверьте сотрудника и даты")
            if isinstance(f, Issue) and f.resolved and f.resolved < f.day:
                raise ValueError("Проверьте дату решения")
            if isinstance(f, Position) and bool(f.source) != bool(f.caught):
                raise ValueError("Укажите источник и результат сверки")
            if (
                isinstance(f, Trip)
                and not store.db.execute("select 1 from truck where id=?", (f.truck_id,)).fetchone()
            ):
                raise ValueError("Рейс не найден")
            if (
                isinstance(f, Issue)
                and f.truck_id
                and not store.db.execute(
                    "select 1 from cargo where truck_id=? and deal_id=?", (f.truck_id, f.deal_id)
                ).fetchone()
            ):
                raise ValueError("Заказ не входит в рейс")
        with store.db:
            store.db.executemany(
                "insert into metric_fact(kind,key,body,actor,at) values(?,?,?,?,?) "
                "on conflict(kind,key) do update set body=excluded.body,actor=excluded.actor,at=excluded.at",
                [(f.kind, f.key, f.model_dump_json(exclude_none=True), actor, now) for f in batch.facts],
            )


def read(store):
    return [json.loads(r[0]) for r in store.db.execute("select body from metric_fact order by at,rowid")]
