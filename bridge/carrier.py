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
                                           r"(?=\s*(?:[\n;]|$)|[,.]?\s+(?:БИН|ИИН|ИНН|ИИК|IBAN|БИК|[Бб]анк|[Тт]ел|р/с|"
                                           r"[Дд]иректор|[Рр]уководител|[Вв]\s+лице|[Кк]онтакт))")),
)
# Счёт подписан, но записан не по форме (буквы не те, не та длина): показываем как есть и просим проверить.
LOOSE_IIK = re.compile(r"(?:ИИК|IBAN)[^\n:]{0,12}?[:\-–—]?\s*(KZ[^\n;,]{6,34}?)(?=\s*(?:[\n;,]|$)|\s+(?:БИК|БИН|ИИН|[Бб]анк))")
FIRM = re.compile(r"\b(?:ТОО|ИП|АО|ООО)\s*[«\"]([^»\"\n]{2,60})[»\"]")


def file_name(text: str) -> str:
    """Название перевозчика из файла реквизитов: первая фирма, которая не банк."""
    return next((m.group(1).strip() for m in FIRM.finditer(text) if not re.search(r"банк|bank", m.group(1), re.I)), "")


def name_conflict(in_file: str | None, in_deal: str | None) -> str:
    def key(value: str) -> str:
        return re.sub(r"\b(?:тоо|ип|ао|ооо)\b|[^0-9a-zа-я]", "", value.lower().replace("ё", "е"))

    mine, theirs = key(in_file or ""), key(in_deal or "")
    if not mine or not theirs or mine in theirs or theirs in mine:
        return ""
    return f"В реквизитах «{in_file}», а в заявке «{in_deal}». Проверьте, чей это файл."


# Ответ модели (воркфлоу doc-truck) → поле карточки. Реквизиты из модели берём, только если их нет в тексте.
MODEL_KEYS = {
    "truck_passport": (("truckPlates", "plates"), ("truckVin", "vin"), ("truckModel", "vehicle")),
    "driver_license": (("driverFullName", "driver_name"), ("driverIin", "driver_iin"),
                       ("driverLicense", "license_number"), ("driverLicenseUntil", "license_until")),
    "carrier_requisites": (("carrierBin", "bin"), ("carrierBank", "bank"), ("carrierIik", "iik"),
                           ("carrierBik", "bik"), ("carrierAddress", "address")),
}
LABELS = {
    "truckPlates": "Госномера по техпаспорту", "truckVin": "VIN", "truckModel": "Машина по техпаспорту",
    "driverFullName": "Водитель по удостоверению", "driverIin": "ИИН водителя",
    "driverLicense": "Номер удостоверения", "driverLicenseUntil": "Удостоверение действует до",
    "carrierBin": "БИН/ИИН перевозчика", "carrierBank": "Банк", "carrierIik": "ИИК", "carrierBik": "БИК",
    "carrierAddress": "Адрес перевозчика",
}


def read_model(kind: str, res: dict) -> dict:
    """Поля из ответа модели по документу этого вида: только непустые строки."""
    out = {}
    for key, name in MODEL_KEYS.get(kind, ()):
        value = res.get(name)
        if isinstance(value, list):
            value = ", ".join(str(v).strip() for v in value if str(v or "").strip())
        value = str(value or "").strip()[:200]
        if key == "driverIin" and not re.fullmatch(r"\d{12}", value):
            continue
        if value and value.lower() not in ("null", "none", "-", "—"):
            out[key] = value
    return out


def describe(values: dict) -> str:
    return "; ".join(f"{LABELS[k]}: {v}" for k, v in values.items() if k in LABELS)


def data_file(values: dict) -> bytes:
    """Текстовый файл для Светланы: что бот переписал из документов машины и водителя."""
    lines = [f"{label}: {values[key]}" for key, label in LABELS.items() if values.get(key)]
    return ("\ufeff" + "\r\n".join(["Данные из документов перевозчика. Сверьте с оригиналами.", "", *lines, ""])
            ).encode("utf-8")


def facts(text: str, models: dict | None = None) -> dict:
    """Реквизиты из текста файла и данные, прочитанные моделью с фото (`models`: вид документа → ответ).

    `carrierMissing` — каких реквизитов не нашлось.
    """
    read = {}
    for kind, res in (models or {}).items():
        read.update(read_model(kind, res))
    out, missing = {k: v for k, v in read.items() if not k.startswith("carrier")}, []
    clean = (text or "").replace("\u00a0", " ").replace("\r", "")
    for key, label, pattern in REQUISITES:
        m = pattern.search(clean)
        value = next((g for g in m.groups() if g), "") if m else ""
        value = value or read.get(key, "")
        if not value and key == "carrierIik" and (loose := LOOSE_IIK.search(clean)):
            value = loose.group(1)
            missing.append("счёт (ИИК) записан не по форме")
        if value:
            out[key] = value.strip(" .,")
        else:
            missing.append(label)
    if name := file_name(clean):
        out["carrierFileName"] = name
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
        "1.5. ИИН водителя: {driverIin|%(b)s}, удостоверение № {driverLicense|%(b)s}. "
        "Госномера по техпаспорту: {truckPlates|%(b)s}.",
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
