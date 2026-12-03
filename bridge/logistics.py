"""Заявка на логистику (шаг 3/1) из того, что в сделке уже есть: Юлия проверяет, а не набирает заново.

Значения — только подсказки для пустых полей карточки: в сделку они попадают, когда человек отправил заявку.
Чего в сделке и документах нет, то не выдумываем — поле остаётся пустым.
"""

from __future__ import annotations

import math
import re
from typing import Callable

from doc_check import spec_quantity, supplier

# Из эталона ЖК «Атлант»: 120 дверей — одна фура 20 т, тент.
DOORS_PER_TRUCK = 120
INVOICE_NUMBER = re.compile(r"сч[её]т[^№\n]{0,40}№\s*([\w./-]*\d[\w./-]*)", re.I)
ORDER_NUMBER = re.compile(r"заказ\w*[^№\n]{0,30}№\s*([\w./-]*\d[\w./-]*)", re.I)
SPEC_NUMBER = re.compile(r"(?:спецификаци\w*|кп|коммерческое предложение)\s*№\s*([\w./-]*\d[\w./-]*)", re.I)


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def found(pattern: re.Pattern, text: str) -> str:
    m = pattern.search((text or "")[:4000])
    return m.group(1).rstrip(".-/") if m else ""


def doc_facts(text_of: Callable[[str], str]) -> dict:
    """Завод и количество дверей из уже прочитанных документов сделки."""
    out = {}
    for kind in ("factory_invoice", "factory_bill"):
        if name := supplier(text_of(kind))[0]:
            out["factory"] = name
            break
    for kind in ("spec_final", "spec"):
        if qty := spec_quantity(text_of(kind)):
            out["doorsCount"] = str(qty)
            break
    return out


def defaults(deal: dict, text_of: Callable[[str], str]) -> dict:
    """Поле сделки → значение. `text_of(вид)` — текст последнего прочитанного документа этого вида."""
    out = {k: v for k, v in doc_facts(text_of).items() if not deal.get(k)}
    deal = {**deal, **out}
    factory = str(deal.get("factory") or "").strip()
    if factory:
        out["pickupAddress"] = factory if "завод" in factory.lower() else f"Завод {factory}"
        for kind in ("factory_invoice", "factory_bill"):
            name, city = supplier(text_of(kind))
            if city and name == factory:
                out["pickupAddress"] += f", {city}"
                break
    try:
        doors = int(float(str(deal.get("doorsCount") or "").replace(" ", "").replace(",", ".")))
    except ValueError:
        doors = 0
    if doors > 0:
        kind = ", технические" if deal.get("techDoors") else ""
        out["cargoDescription"] = f"{doors} {plural(doors, 'дверь', 'двери', 'дверей')}{kind}"
        trucks = math.ceil(doors / DOORS_PER_TRUCK)
        out["truckCount"] = f"{trucks} {plural(trucks, 'фура', 'фуры', 'фур')} 20 т, тент"
    if number := found(INVOICE_NUMBER, text_of("factory_invoice")) or found(INVOICE_NUMBER, text_of("factory_bill")):
        out["invoiceNumber"] = number
    spec = text_of("spec_final")
    if number := found(ORDER_NUMBER, spec) or found(SPEC_NUMBER, spec):
        out["orderNumber"] = number
    return out
