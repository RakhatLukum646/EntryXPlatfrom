"""Договор перевозки (шаг 4/1): реквизиты перевозчика из файла Руслана и типовой черновик в Word.

Чего в файле реквизитов и в сделке нет, то не выдумываем: в черновике остаётся пустая строка,
в карточке — перечень того, что Светлане сверить с файлом.
"""

from __future__ import annotations

import io
import re
from typing import Callable

BLANK = "______________"
REQUISITES = (
    ("carrierBin", "БИН/ИИН", re.compile(r"\b(?:БИН|ИИН|ИНН)\b(?:\s*/\s*(?:БИН|ИИН))?\D{0,10}?(\d{10,12})\b")),
    ("carrierIik", "счёт (ИИК)", re.compile(r"\b(KZ\d{2}(?: ?[0-9A-Z]){16})(?![0-9A-Z])|"
                                            r"(?:р/с|[Рр]асч[её]тный\s+сч[её]т)\D{0,15}?(\d{20})\b")),
    ("carrierBank", "банк", re.compile(r"((?:ДБ\s+)?(?:АО|ПАО)\s*[«\"][^»\"\n]*(?:[Бб]анк|[Bb]ank|БАНК|BANK)[^»\"\n]*[»\"])|"
                                       r"\b[Бб]анк(?:\s+получателя)?\s*:\s*([^\n,;]{3,80})")),
    ("carrierBik", "БИК", re.compile(r"\bБИК\b\W{0,5}([A-Z0-9]{8,11})\b")),
    ("carrierAddress", "адрес", re.compile(r"[Аа]дрес\w*\s*[:\-–—]\s*([^\n;]{8,160}?)"
                                           r"(?=\s*(?:[\n;]|$)|[,.]?\s+(?:БИН|ИИН|ИНН|ИИК|IBAN|БИК|[Бб]анк|[Тт]ел|р/с))")),
)


def facts(text: str) -> dict:
    """Реквизиты из текста файла. `carrierMissing` — что не нашлось (фото и сканы без текста — всё)."""
    out, missing = {}, []
    for key, label, pattern in REQUISITES:
        m = pattern.search((text or "").replace(" ", " ").replace("\r", ""))
        value = next((g for g in m.groups() if g), "") if m else ""
        if value:
            out[key] = value.strip(" .,")
        else:
            missing.append(label)
    if missing:
        out["carrierMissing"] = ", ".join(missing) + " — сверьте с файлом реквизитов"
    return out


SECTIONS = (
    ("1. Предмет договора", (
        "1.1. Перевозчик обязуется доставить вверенный ему груз по маршруту {pickupAddress|%(b)s} → "
        "{objectAddress|%(b)s}, а Заказчик — принять услугу и оплатить её.",
        "1.2. Груз: {cargoDescription|%(b)s}. Транспорт: {truckCount|%(b)s}.",
        "1.3. Дата погрузки: {productionDue:first|%(b)s}. Срок доставки: {haulDeliveryDate|%(b)s}.",
        "1.4. Водитель: {driverName|%(b)s}, телефон {driverPhone|%(b)s}. Машина и госномер: {truckNumber|%(b)s}.",
    )),
    ("2. Обязанности сторон", (
        "2.1. Перевозчик подаёт исправное транспортное средство в согласованные дату и место погрузки, "
        "принимает груз по накладным и обеспечивает его сохранность до передачи получателю.",
        "2.2. Перевозчик сообщает Заказчику о задержках, повреждении груза и иных происшествиях в пути без промедления.",
        "2.3. Заказчик передаёт сведения о грузе, обеспечивает погрузку, выгрузку и оформление доверенности на водителя.",
    )),
    ("3. Стоимость и расчёты", (
        "3.1. Стоимость перевозки: {transportCost|%(b)s} тенге.",
        "3.2. Порядок и срок оплаты: %(b)s.",
    )),
    ("4. Ответственность и прочие условия", (
        "4.1. Перевозчик отвечает за утрату, недостачу и повреждение груза с момента приёма до передачи получателю "
        "в соответствии с законодательством Республики Казахстан.",
        "4.2. Споры решаются переговорами, а при недостижении согласия — в суде по законодательству Республики Казахстан.",
        "4.3. Договор действует до полного исполнения обязательств сторонами.",
    )),
)
PARTIES = (
    ("ЗАКАЗЧИК", ("{ourCompanyName|%(b)s}", "БИН: %(b)s", "Банк: %(b)s", "ИИК: %(b)s", "БИК: %(b)s", "Адрес: %(b)s")),
    ("ПЕРЕВОЗЧИК", ("{carrierName|%(b)s}", "БИН/ИИН: {carrierBin|%(b)s}", "Банк: {carrierBank|%(b)s}",
                    "ИИК: {carrierIik|%(b)s}", "БИК: {carrierBik|%(b)s}", "Адрес: {carrierAddress|%(b)s}")),
)


def contract(fill: Callable[[str], str]) -> bytes:
    """Типовой черновик договора перевозки. `fill` подставляет поля сделки в строку шаблона."""
    from docx import Document  # нужен только здесь

    def line(text: str) -> str:
        return fill(text % {"b": BLANK})

    doc = Document()
    doc.add_paragraph("ЧЕРНОВИК — проверьте условия и реквизиты перед отправкой перевозчику")
    doc.add_heading("Договор перевозки груза № ______", level=1)
    doc.add_paragraph("г. Астана                                                    «___» ____________ 20__ г.")
    doc.add_paragraph(line("{ourCompanyName|%(b)s}, именуемое в дальнейшем «Заказчик», и {carrierName|%(b)s}, "
                           "именуемый в дальнейшем «Перевозчик», заключили настоящий договор о нижеследующем."))
    for title, clauses in SECTIONS:
        doc.add_heading(title, level=2)
        for clause in clauses:
            doc.add_paragraph(line(clause))
    doc.add_heading("5. Реквизиты и подписи сторон", level=2)
    table = doc.add_table(rows=1, cols=2)
    for cell, (title, rows) in zip(table.rows[0].cells, PARTIES):
        cell.text = "\n".join([title, *map(line, rows), "", "Подпись ______________", "М.П."])
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
