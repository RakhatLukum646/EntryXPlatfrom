"""Проверка файла в карточке задачи, пока человек выбирает его (до кнопки ответа).

Что за документ (договор, спецификация, счёт, платёжка) и что из него подставить в сделку — без модели,
по тексту, который отдаёт воркфлоу doc-reader в Dify (xlsx, docx, pdf с текстом). Сканы пока не читаем:
о них честно говорим «прочитать не могу».

Договор: тип дверей, аванс (есть ли, процент, до какой даты), дни оплаты после поставки, адрес объекта,
наша ТОО, дата и стороны. Спецификация: позиции и количество дверей. Счёт: сумма и «оплатить до».
Результат кэшируется по sha256 файла: при ответе на задачу мост подставляет найденное в пустые поля сделки.
"""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import date, datetime, timedelta, timezone

import httpx

import carrier
from doc_reader import ext_of, parse_summary
from doc_table import MONTHS, meta, number

# Какой документ ждёт слот карточки (ключ из doc_types процесса).
EXPECT = {"contract": "contract", "spec": "spec", "spec_final": "spec", "factory_bill": "invoice",
          "factory_invoice": "invoice", "factory_payment": "payment", "customer_invoice": "invoice",
          "customer_advance_payment": "payment", "customer_payment": "payment"}
# Документы монтажа: только «то ли это». Поля сделки из них не берём — это не договор и счёт с заказчиком.
OWN = {"mont_contract": "contract", "mont_contract_signed": "contract", "smr_contract": "contract",
       "mont_invoice": "invoice", "mont_prepay": "payment"}
SIGNS = {"biot_docs": ("журнал допуска или инструктажа", r"журнал|инструктаж"),
         "site_act": ("акт готовности объекта", r"\bакт(?:а|у|ом|е)?\b"),
         "layout": ("раскладку по проёмам", r"раскладк|про[её]м"),
         "gpr": ("график работ", r"график|\bГПР\b"),
         "acceptance_act": ("акт приёма-передачи", r"\bакт\w*[\s\S]{0,120}?при[её]м|при[её]м\w*\s*[-–—]\s*передач"),
         "signed_invoices": ("накладную", r"накладн"),
         # Договор перевозки бывает коротким (договор-заявка): общий разбор договоров его не узнаёт.
         "carrier_contract": ("договор перевозки", r"договор[\s\S]{0,300}?(?:перевоз|экспедиц|груз)|"
                                                   r"(?:перевоз|экспедиц)\w*[\s\S]{0,300}?договор")}
# Платёжки, где кроме вида документа сверяем сумму и получателя со сделкой.
PAYMENTS = {"factory_payment": "factoryAdvanceSum", "customer_advance_payment": "customerAdvanceSum"}
ADVANCE_SUM = re.compile(r"(?:аванс|предоплат)\w*(?:\s*\(?\s*(\d{1,3}(?:[.,]\d+)?)\s*%\s*\)?)?"
                         r"\s*(?:(?:в размере|составляет)\s+|[:\-–—=]\s*)?"
                         r"((?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{5,})(?:[.,]\d{1,2})?)(?![\d.,]|\s*%)", re.I)
BILL_DATE = re.compile(r"сч[её]т(?:\s+на\s+\w+)?\s*(?:№|N)\s*[\w/-]+\s+от\s+«?(\d{1,2})»?[.\s]+(\d{1,2}|[а-я]+)[.\s]+(\d{4})",
                       re.I)
READY = re.compile(r"(?:готовност\w*|срок\s+изготовлени\w*|дата\s+выпуска)[^\d\n]{0,25}?«?(\d{1,2})»?[.\s]+(\d{1,2}|[а-я]+)[.\s]+(\d{4})",
                   re.I)
ORDER = re.compile(r"(?:номер\s+заказа\s*[:№]|заказ\s*:|заказ(?:а|у)?(?:\s+завода)?\s*(?:№|N))\s*([\w./-]*\d[\w./-]*)", re.I)
# Документы машины и водителя (шаг 3/5): по тексту файла — то ли это. Фото и сканы пока не читаем.
TRUCK = {
    "carrier_requisites": ("реквизиты перевозчика", [r"\b(?:БИН|ИИН|ИНН)\b",
                                                     r"\bKZ[0-9A-Z]{18}\b|\b(?:IBAN|БИК|ИИК)\b|р/с|расч[её]тн\w+\s+сч[её]т"]),
    "truck_passport": ("техпаспорт тягача и прицепа", [r"свидетельств\w*\s+о\s+(?:государственной\s+)?регистрации\s+"
                                                       r"(?:транспортн|тс\b)|техническ\w+\s+паспорт|техпаспорт|\bVIN\b|\bСРТС\b"]),
    "driver_license": ("удостоверение водителя", [r"водительск\w+\s+удостоверени|удостоверени\w+\s+(?:личности|водител)|"
                                                  r"driving\s+licen|жүргізуші"]),
}
NAMES = {"contract": "договор", "spec": "спецификация", "invoice": "счёт на оплату",
         "payment": "платёжное поручение", "other": "другой документ"}
WRONG = {"contract": "Это не договор", "spec": "Не вижу спецификацию", "invoice": "Это не счёт на оплату",
         "payment": "Это не платёжное поручение"}
READABLE = {"xlsx", "xls", "docx", "pdf"}
CONVERTED = {"xlsx", "xls", "xlsm", "ods", "csv", "docx", "doc", "rtf", "odt"}  # см. doc_formats
log = logging.getLogger("entryx.doc_check")

TECH = re.compile(r"техническ\w*\s+двер|двер\w*\s+техническ|противопожарн|\bEI\s?-?\d{2}|дымогазонепрониц|"
                  r"\bДПМ\b|\bДПС\b|двер\w*\s+(?:в\s+)?(?:тех\.?\s*помещ|электрощитов|венткамер)", re.I)
FLAT = re.compile(r"квартирн\w*\s+(?:входн\w*\s+)?двер|входн\w*\s+квартирн\w*\s+двер|двер\w*\s+квартирн|входн\w*\s+двер\w*\s+(?:в\s+)?квартир", re.I)
ADVANCE = re.compile(r"аванс|предоплат|предварительн\w*\s+оплат", re.I)
NO_ADVANCE = re.compile(r"без\s+(?:аванс|предоплат)|(?:аванс|предоплат)\w*\s+не\s+(?:предусм|производ|выплач)|"
                        r"не\s+(?:предусм\w*|производ\w*)\s+(?:аванс|предоплат)", re.I)
DAYS = re.compile(r"(?:в\s+течени[ие]|не\s+позднее|в\s+срок)\s+(\d{1,3})\s*(?:\([^)]{0,40}\))?\s*"
                  r"(рабоч|банковск|календарн)?\w*\s*дн", re.I)
AFTER_DELIVERY = re.compile(r"поставк|отгрузк|приемк|приёмк|накладн|получени\w*\s+(?:товар|продукц)|передач", re.I)
PERCENT = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*(?:\([^)]{0,30}\))?\s*%")
# Процент пени, неустойки и штрафа — не предоплата («пеня 0,01% от суммы предоплаты»).
PENALTY_PCT = re.compile(r"(?:пен(?:я|и|ю|ей|е)\b|неустойк\w*|штраф\w*)[^.;%]{0,80}?\d{1,3}(?:[.,]\d+)?\s*(?:\([^)]{0,30}\))?\s*%|"
                         r"\d{1,3}(?:[.,]\d+)?\s*%\s*(?:пен(?:я|и|ю|ей|е)\b|неустойк|штраф)", re.I)
# «Всего 150 дверей» — количество, а не сумма договора.
COUNT_UNIT = re.compile(r"\s*(?:шт|ед\b|ед\.|двер|компл|позиц|издел|квартир|этаж|дн|дней|чел)", re.I)
ABS_DATE = re.compile(r"\bдо\s+«?(\d{1,2})»?[.\s]+(\d{1,2}|[а-я]+)[.\s]+(\d{4})", re.I)
ADDRESS = re.compile(r"(?:адрес\w*\s+(?:объекта|поставки|доставки|строительства)|место\s+(?:поставки|доставки)|"
                     r"объект\s+строительства)\s*[:\-–—]?\s*([^\n;]{8,200})", re.I)
# «на объект: <название>, расположенный по адресу: <адрес> (далее — «Объект»)».
LOCATED = re.compile(r"объект\w*[^;]{0,400}?(?:расположенн\w*|находящ\w*)\s+по\s+адресу\s*[:\-–—]?\s*"
                     r"(.{8,200}?)(?=\s*\(\s*далее|,?\s+в\s+(?:количестве|соответствии|сроки)|;|\s\d+\.\d+\.|$)", re.I)
# «…двери для объекта ЖК «Элит», г. Астана, пр. Туран, 30, в количестве …».
OBJECT_AT = re.compile(r"(?:для|на)\s+объект\w*\s+[^;]{0,80}?,\s*((?:г\.|город\s).{5,150}?)"
                       r"(?=,?\s+в\s+(?:количестве|соответствии|сроки)|;|\s+\(|\.\s+\d+\.|$)", re.I)
OURS = [("Entryx", re.compile(r"entryx|энтрикс|ентрикс", re.I)), ("MCPG", re.compile(r"mcpg|мспг|эмсипиджи", re.I))]
TOTAL = re.compile(r"(?:всего\s+к\s+оплате|итого\s+к\s+оплате|к\s+оплате|итого|всего)\s*(?:\(\s*с\s+НДС\s*\)\s*)?[:\-]?\s*"
                   r"((?:\d{1,3}(?:[\s ]\d{3})+|\d+)(?:[.,]\d{1,2})?)", re.I)
# Счёт без «Итого»: «Сумма: 12 000 000», «Общая сумма заказа: …». «Сумма НДС» и «сумма аванса» — не итог.
STATED_TOTAL = re.compile(r"(?<!\w)(?:сумма(?:\s+(?:сч[её]та|заказа|к\s+оплате))?|всего\s+на\s+сумму|стоимость\s+заказа)\s*[:\-–—=]\s*"
                          r"((?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?)", re.I)
PAY_UNTIL = re.compile(r"(?:оплатить\s+до|срок\s+оплаты|сч[её]т\s+действителен\s+до|действителен\s+до)\s*[:\-]?\s*"
                       r"«?(\d{1,2})»?[.\s]+(\d{1,2}|[а-я]+)[.\s]+(\d{4})", re.I)
# Стороны названы в преамбуле: «<название>, именуемое в дальнейшем «Покупатель»».
# Сторону называют «…, именуемое в дальнейшем Покупатель» или коротко: «ТОО «Х» (Покупатель)».
NAMED = re.compile(r",?\s*(?:\([^)]{0,80}\)\s*,?\s*)?именуем\w*|"
                   r"\s*\(\s*(?:далее\s*[-–—:]?\s*)?[«\"]?(?:Поставщик|Покупатель|Заказчик|Подрядчик|Исполнитель)[»\"]?\s*\)")
FORM = r"(?:ТОО|ООО|АО|ОАО|ЗАО|ИП|Товарищество с ограниченной ответственностью)"
PARTY = re.compile(
    rf"(?:{FORM}\s*[«\"“][^»\"”]{{2,80}}[»\"”]"  # ТОО «Ромашка»
    rf"|[«\"“][^»\"”]{{2,80}}[»\"”]\s*{FORM}"  # «Ромашка» ТОО
    rf"|\bИП\s+[А-ЯЁӘҒҚҢӨҰҮҺІA-Z][\w.\- ]{{2,60}}"
    rf"|(?:\b[A-ZА-ЯЁӘҒҚҢӨҰҮҺІ][\w.&\-]*\s+){{1,5}}(?:ТОО|ООО|АО))\s*$")  # UlyDala Miras ТОО
# Договор подписывают ЭЦП на портале: росчерков и печатей в файле и не должно быть.
EDS = re.compile(r"договор\w*\s+(?:считается\s+(?:заключ|подписан)\w*|заключа\w+|подписыва\w+)[^.]{0,250}?"
                 r"(?:\bЭЦП\b|электронн\w*\s+цифров\w*\s+подпис)", re.I)
# Срок аванса отсчитывают от даты договора только если это так и написано (или не названо никакое событие).
FROM_EVENT = re.compile(r"(?:с\s+(?:момента|даты|дня)|со\s+дня|после)\s+(?!(?:его\s+)?(?:подписани|заключени)\w*"
                        r"(?:\s+(?:сторонами\s+)?(?:настоящ\w+\s+)?договор|\s*[.,;]|\s*$))([^.;]{3,60})", re.I)


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text or "")


def parties(text: str) -> list[str]:
    """Стороны договора — только из преамбулы: компании из остальных пунктов (гаранты, банки) не стороны."""
    head = flat(text)[:3000]
    found: list[str] = []
    for m in NAMED.finditer(head):
        hit = PARTY.search(head[max(0, m.start() - 150):m.start()])
        if hit and (name := hit.group(0).strip()) not in found:
            found.append(name)
    return found[:2]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sentences(text: str) -> list[str]:
    flat = re.sub(r"[ \t ]+", " ", re.sub(r"\|\s*nan\s*", "| ", text or ""))
    return [s.strip() for s in re.split(r"(?<=[.;])\s+(?=[А-ЯA-Z0-9«])|\n{2,}|\n(?=\d+\.\d*\s)", flat) if s.strip()]


def advance_terms(text: str) -> list[str]:
    """Предложения договора про аванс: без процентов пени, а чисто штрафные — пропускаем."""
    out = []
    for s in sentences(text):
        clean = PENALTY_PCT.sub(" ", s)
        if clean != s and not (PERCENT.search(clean) or DAYS.search(clean) or ABS_DATE.search(clean)):
            continue
        if ADVANCE.search(clean):
            out.append(clean)
    return out


def parse_day(d: str, m: str, y: str) -> date | None:
    try:
        month = int(m) if m.isdigit() else next((v for k, v in MONTHS.items() if m.lower().startswith(k)), 0)
        return date(int(y), month, int(d))
    except (ValueError, TypeError):
        return None


def add_days(start: date, days: int, kind: str | None) -> date:
    """Рабочие и банковские дни — без суббот и воскресений (праздники не учитываем)."""
    if not kind or kind.lower().startswith("календар"):
        return start + timedelta(days=days)
    day = start
    while days > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days -= 1
    return day


SUPPLY_TITLE = re.compile(r"^[ \t]*договор\w*[ \t]+(?:поставки|купли[- ]продажи)[^\n]*(?:\n[^\n]*)?", re.I | re.M)
WORKS_WORDS = re.compile(r"монтаж|подряд|\bсмр\b|установк", re.I)
# Счёт, который сам и есть аванс: тогда его итог — сумма аванса, процент второй раз не берём.
ADVANCE_INVOICE = re.compile(r"сч[её]т[^\n]{0,60}?на\s+(?:аванс|предоплат)|(?:аванс|предоплат)\w*(?:\s*\d{1,2}\s*%)?"
                             r"\s+(?:по|согласно)\s+(?:договор|заказ)", re.I)


def classify(text: str, summary: dict) -> str:
    head = (text or "")[:800].lower()
    body = (text or "").lower()
    positions = (summary.get("totals") or {}).get("positions") or 0
    if re.search(r"плат[её]жн\w*\s+поручени", head):
        return "payment"
    contract_body = re.search(r"предмет\s+договора|именуем\w*\s+в\s+дальнейшем|настоящ\w+\s+договор", body)
    # Договор подряда, монтажа или СМР виден по заголовку, даже без обычных договорных оборотов.
    works = re.search(r"^\s*договор[^\n]{0,60}?(?:подряд|монтаж|\bсмр\b|строительно-монтаж)", head, re.M)
    invoice = re.search(r"сч[её]т\s+(?:на\s+оплату|на\s+аванс|№|n\s?\d)|сч[её]т\s+на\s+предоплату", head)
    # «Расчётный счёт №» внутри договора подряда не делает его счётом.
    if invoice and not re.search(r"сч[её]т-фактур", head) and not (works and works.start() < invoice.start()):
        return "invoice"
    if works:
        return "contract"
    spec_head = re.search(r"спецификаци", head)
    # «Договор поставки» со сторонами остаётся договором, даже когда ссылается на спецификацию.
    supply = SUPPLY_TITLE.search(head)
    supply_sections = (re.search(r"\bпокупател\w*\b", body) and
                       re.search(r"\bпоставщик\w*\b", body) and
                       re.search(r"\bпредмет\b", body) and
                       re.search(r"\b(?:цен\w*|стоимост\w*)\b", body) and
                       re.search(r"\bоплат\w*\b", body))
    if supply and (contract_body or supply_sections) and not (spec_head and spec_head.start() < supply.start()):
        return "contract"
    # Договор монтажа бывает на одну страницу: тогда его выдаёт заголовок «Договор …» отдельной строкой.
    titled = not spec_head and re.search(r"^\s*договор(?:-заявка)?\b", head, re.M)
    if contract_body and (len(body) > 2000 or titled) and not (spec_head and positions >= 2):
        return "contract"
    if spec_head or positions >= 1:
        return "spec"
    return "other"


def door_kind(text: str) -> str | None:
    """«Технические» или «Квартирные» — если в тексте явно только один тип дверей."""
    tech, apartment = bool(TECH.search(text or "")), bool(FLAT.search(text or ""))
    return None if tech == apartment else "Технические" if tech else "Квартирные"


def doors_conflict(contract: str | None, spec: str | None, spec_name: str = "спецификации") -> str:
    """Договор и спецификация про разные двери — бот говорит об этом человеку до отправки."""
    if not (contract and spec) or contract == spec:
        return ""
    return (f"В договоре {contract.lower()} двери, а в {spec_name} {spec.lower()}. "
            "Проверьте, те ли это документы.")


def contract_facts(text: str, signed: date | None) -> dict:
    """Условия договора по тексту: что нашли — в `prefill` (поля сделки), что сказать человеку — в `facts`."""
    prefill, facts, ask = {}, [], []
    if (kind := door_kind(text)):
        prefill["techDoors"] = kind
        facts.append(f"Двери: {prefill['techDoors'].lower()}")
    else:
        ask.append("Это что за двери? Технические или квартирные — в договоре прямо не сказано.")
    adv = advance_terms(text)
    if any(NO_ADVANCE.search(s) for s in adv) or not adv:
        prefill["needCustomerAdvance"] = "Не нужен"
        facts.append("Аванс по договору не вижу")
    else:
        prefill["needCustomerAdvance"] = "Нужен"
        main = next((s for s in adv if PERCENT.search(s) or DAYS.search(s) or ABS_DATE.search(s)), adv[0])
        pct = PERCENT.search(main)
        due, term = None, ""
        if (m := ABS_DATE.search(main)):
            due = parse_day(*m.groups())
        elif (m := DAYS.search(main)):
            event = FROM_EVENT.search(flat(main[m.start():]))
            if event:  # дата события неизвестна — не выдумываем, показываем условие
                condition = re.split(r"[.;]", flat(main[m.start():]))[0].strip()
                term = f", срок: {condition} — дату впишите, когда она станет известна"
            elif signed:
                due = add_days(signed, int(m.group(1)), m.group(2))
        if due:
            prefill["customerAdvanceDue"] = due.isoformat()
            term = f", оплатить до {due.strftime('%d.%m.%Y')}"
        facts.append("Аванс" + (f" {pct.group(1)}%" if pct else "") + (term or ", срок оплаты аванса не нашёл"))
    for s in sentences(text):
        if re.search(r"оплат|оплач|расч[её]т", s, re.I) and AFTER_DELIVERY.search(s) and not ADVANCE.search(s):
            if (m := DAYS.search(s)):
                prefill["paymentDays"] = m.group(1)
                kind = (m.group(2) or "календарн").lower()
                facts.append(f"Оплата: {m.group(1)} {'банковских' if kind.startswith('банк') else 'рабочих' if kind.startswith('рабоч') else 'календарных'} дней после поставки")
                break
    if (m := LOCATED.search(flat(text)) or ADDRESS.search(text) or OBJECT_AT.search(flat(text))):
        prefill["objectAddress"] = flat(m.group(1)).strip(" .,:")[:200]
        facts.append(f"Адрес объекта: {prefill['objectAddress']}")
    ours = [name for name, pat in OURS if pat.search(text)]
    if len(ours) == 1:
        prefill["ourCompany"] = ours[0]
    customers = [name for name in parties(text) if not any(pattern.search(name) for _, pattern in OURS)]
    if len(customers) == 1:
        prefill["customerCompany"] = customers[0]
    return {"prefill": prefill, "facts": facts, "ask": ask}


TOTAL_ROW = re.compile(r"^\s*(?:итого|всего)\b[^\d\n]*?(\d[\d ]*)?\s*$", re.I)
SUPPLIER = re.compile(r"поставщик\w*\s*:?(?:(?!покупател)[^«\"]){0,60}?[«\"]([^»\"\n]{2,60})[»\"]"
                      r"(?:\s*,\s*(г\.\s*[\w-]+))?", re.I)


def row_quantity(row: str) -> int | None:
    """Количество в строке позиции из pdf: «… 80 360 000 28 800 000» (кол-во, цена, сумма) или «… левое 90»."""
    row = re.sub(r"[.,]00\b", "", re.sub(r"(?<=\s)шт\.?(?=\s|$)", "", row.replace("\u00a0", " ")))
    tail = re.search(r"(?<=\s)\d+(?:\s+\d+)*\s*$", row)
    if not tail:
        return None
    n = tail.group().split()
    if len(n) == 1:
        return int(n[0])
    qty = int(n[0])  # где кончается цена и начинается сумма, решает арифметика
    for cut in range(2, len(n)):
        if qty * int("".join(n[1:cut])) == int("".join(n[cut:])):
            return qty
    return None


# Спецификация без таблицы: «Двери квартирные — 150 шт», «150 дверей квартирных».
LINE_QTY = re.compile(r"^([^\n]*двер[^\n]*?)(?:[—–:]|\s-)\s*(\d{1,4})\s*шт", re.I | re.M)
WORD_QTY = re.compile(r"(?<![\d.,])(\d{1,4})\s+двер(?:ь|и|ей)(?!\w)", re.I)


def stated_quantity(text: str) -> int | None:
    """Количество, названное строкой. Строка «Итого/Всего» главнее суммы строк; разные числа словами — не гадаем."""
    if "спецификаци" not in (text or "").lower():
        return None
    text = text.replace("\u00a0", " ")
    rows = [(head.strip().lower(), int(n)) for head, n in LINE_QTY.findall(text)]
    if rows:
        totals = [n for head, n in rows if head.startswith(("итого", "всего"))]
        return totals[-1] if totals else sum(n for _, n in rows)
    words = {int(n) for n in WORD_QTY.findall(text)}
    return words.pop() if len(words) == 1 else None


def spec_quantity(text: str) -> int | None:
    """Сколько дверей в спецификации, пришедшей текстом (pdf): таблицу из такого текста выжимка не собирает.
    Берём число из строки «Итого» и только если оно сходится с суммой по строкам позиций."""
    head = (text or "").lower()
    if "наименов" not in head or not re.search(r"кол-?\s*во|количеств|кол\.", head):
        return stated_quantity(text)
    lines = (text or "").replace("\u00a0", " ").splitlines()
    for i, line in enumerate(lines):
        if not (m := TOTAL_ROW.match(line)):
            continue
        total = (m.group(1) or (lines[i + 1] if i + 1 < len(lines) else "")).strip()
        rows = [row_quantity(x) for x in lines[:i] if re.match(r"\s*\d{1,3}[.)]?\s+(?=\D).*двер", x, re.I)]
        if rows and None not in rows and re.match(rf"{sum(rows)}(?!\d)", total):
            return sum(rows)
        # Таблица без цен: в «Итого» одно число, спутать не с чем.
        if total.isdigit() and 0 < int(total) < 10000 and not re.search(r"цена|сумм|стоимост", head):
            return int(total)
    return None


def supplier(text: str) -> tuple[str, str]:
    """Завод из счёта: («Завод Гладиум», «г. Белгород»). Наши компании и банк — не завод."""
    for m in SUPPLIER.finditer(text or ""):
        name = m.group(1).strip()
        if not re.search(r"банк|bank", name, re.I) and not any(p.search(name) for _, p in OURS):
            return name, (m.group(2) or "").strip()
    return "", ""


def plain(n) -> str:
    return str(int(n) if float(n).is_integer() else n)


def invoice_total(text: str, summary: dict):
    total = (summary.get("totals") or {}).get("sum")
    if not total:
        found = [number(m.group(1)) for m in TOTAL.finditer(text)]
        found = [n for n in found if n] or [n for m in STATED_TOTAL.finditer(text) if (n := number(m.group(1)))]
        total = max(found) if found else None
    return total


def mont_invoice_note(invoice: str, contract: str) -> tuple[str, bool]:
    """Счёт на предоплату монтажа против договора: строка для карточки и сходится ли. Пусто — сравнить не с чем."""
    terms = contract_summary(contract) if (contract or "").strip() else {}
    percent = PERCENT.search(terms.get("montPrepay") or "")
    whole, billed = number(terms.get("montSum") or ""), invoice_total(invoice or "", {})
    if not (percent and whole and billed):
        return "", True
    share = percent.group(1)
    expected = round(whole * float(share.replace(",", ".")) / 100)
    if round(billed) == expected:
        return f"Счёт {fmt(billed)} = {share}% от {fmt(whole)} ✓", True
    return f"Проверьте сумму: в счёте {fmt(billed)}, а {share}% от {fmt(whole)} по договору — {fmt(expected)}.", False


def invoice_facts(text: str, summary: dict, slot: str = "") -> dict:
    """Что взять из счёта. В счёте завода сумма всего заказа и сумма аванса — разные поля."""
    text = text or ""
    prefill, facts = {}, []
    total = invoice_total(text, summary)
    if total:
        facts.append(f"Сумма: {fmt(total)}")
    advance, percent = None, ""
    if total and slot == "factory_bill" and re.search(r"сч[её]т\s+на\s+(?:аванс|предоплат)", text, re.I):
        advance = total
    elif (m := ADVANCE_SUM.search(text)):
        percent, advance = m.group(1) or "", number(m.group(2))
    elif total and (m := re.search(r"(?:аванс|предоплат)\w*\s*[:\-–—]?\s*(\d{1,2})\s*%", text, re.I)):
        whole = slot in ("customer_invoice", "factory_invoice") and ADVANCE_INVOICE.search(text)
        percent, advance = m.group(1), total if whole else round(total * int(m.group(1)) / 100)
    if advance:
        facts.append("Аванс" + (f" {percent}%" if percent else "") + f": {fmt(advance)}")
    due = (m := PAY_UNTIL.search(text)) and parse_day(*m.groups())
    if due:
        facts.append(f"Оплатить до {due.strftime('%d.%m.%Y')}")
    if slot == "customer_invoice":
        if (amount := advance or total):
            prefill["customerAdvanceSum"] = plain(amount)
        return {"prefill": prefill, "facts": facts, "ask": []}
    if slot == "factory_bill":
        if total:
            prefill["factoryBillSum"] = plain(total)
        if advance:
            prefill["factoryAdvanceSum"] = plain(advance)
        if (m := ORDER.search(text)):
            prefill["orderNumber"] = m.group(1).rstrip("./-")
            facts.append(f"Заказ № {prefill['orderNumber']}")
        if (m := BILL_DATE.search(text)) and (day := parse_day(*m.groups())):
            prefill["factoryBillDate"] = day.isoformat()
        if (m := READY.search(text)) and (day := parse_day(*m.groups())):
            prefill["factoryReadyDate"] = day.isoformat()
            facts.append(f"Готовность {day.strftime('%d.%m.%Y')}")
    elif (amount := advance or total):  # счёт на аванс: нужна сумма аванса, а не всего заказа
        prefill["factoryAdvanceSum"] = plain(amount)
    if due:
        prefill["factoryAdvanceDue"] = due.isoformat()
    return {"prefill": prefill, "facts": facts, "ask": []}


def has_amount(text: str, amount) -> bool:
    """Есть ли в тексте именно эта сумма, с любыми разделителями разрядов."""
    digits = str(int(amount))
    head = len(digits) % 3 or 3
    groups = [digits[:head], *(digits[i:i + 3] for i in range(head, len(digits), 3))]
    sep = r"[ \u00a0\u202f.,']?"
    return bool(re.search(rf"(?<!\d){sep.join(groups)}(?!\d)(?![ \u00a0\u202f']\d{{3}})", text))


def act_check(out: dict, text: str, deal: dict) -> dict:
    """Акт против приёмки: «без замечаний» при рекламации не принимаем, на пропавшее количество указываем."""
    if not text.strip():
        return out
    if deal.get("hasDefect") and re.search(r"без\s+замечаний|замечани\w+\s+нет|претензи\w+\s+не\s+име", text, re.I):
        return {**out, "ok": False, "message": "В акте написано, что замечаний нет, а по приёмке есть рекламация. "
                                               "Впишите замечания в акт и загрузите заново."}
    doors = str(deal.get("doorsCount") or "").strip()
    if doors.isdigit() and int(doors) and not has_amount(text, int(doors)):
        return {**out, "message": f"Файл выбран. Не вижу в акте количество {doors}: проверьте."}
    return out


def paid_to_us(text: str) -> bool:
    """Получатель — мы, а не плательщик: наша платёжка заводу тоже называет нашу компанию."""
    from payments import parties as payment_parties
    receivers = payment_parties(text).get('receiver', [])
    return bool(receivers) and all(any(pattern.search(block) for _, pattern in OURS) for block in receivers)


def payment_problem(text: str, slot: str, deal: dict) -> str:
    """Платёжка не про этот аванс: другая сумма или другой получатель. Пусто — расхождений не нашли."""
    from payments import problem
    return problem(text, slot, deal, OURS)


PER_UNIT = re.compile(r"(?<!\w)(?:одн(?:ой|у|ого)|за\s+(?:единицу|штуку|шт\b|1\s)|единицы)", re.I)
CONTRACT_SUM = re.compile(r"(?:стоимост\w*|цена|сумма)\s+(?:настоящего\s+)?(?:договора|(?:[\w-]*монтажных\s+)?работ|услуг|монтажа|смр)"
                          r"[^\d\n]{0,60}?"
                          r"(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{5,})", re.I)
SUBJECT = re.compile(r"предмет\s+договора\s*[:.]?\s*(?:\d+(?:\.\d+)*\.?\s*)?(.{15,220}?)(?:\.(?=\s|$)|$)", re.I)


def contract_summary(text: str) -> dict:
    """Коротко о договоре: стороны, сумма, предоплата, предмет. Чего в тексте нет, того в сводке нет."""
    if not (text or "").strip():
        return {"montSubject": "Текст файла не прочитан: откройте договор"}
    out = {}
    if sides := parties(text):
        out["montSides"] = ", ".join(sides)
    found = [number(m.group(1)) for m in CONTRACT_SUM.finditer(text)
             if not PER_UNIT.search(m.group(0) + text[m.end():m.end() + 30].split("\n")[0].split(".")[0])]
    found = found or [number(m.group(1)) for m in TOTAL.finditer(text) if not COUNT_UNIT.match(text, m.end())]
    if found := [n for n in found if n]:
        out["montSum"] = f"{fmt(max(found))}"
    for s in advance_terms(text):
        if pct := PERCENT.search(s):
            money = ADVANCE_SUM.search(s)
            out["montPrepay"] = f"{pct.group(1)}%" + (f" — {fmt(number(money.group(2)))}" if money else "")
            break
    if m := SUBJECT.search(flat(text)):
        out["montSubject"] = m.group(1).strip(" .,;")
    return out


def fmt(n) -> str:
    return f"{n:,.0f}".replace(",", " ") if isinstance(n, (int, float)) else str(n)


def prepay_facts(text: str, signed: date) -> dict:
    """Договор на монтаж от заказчика: до какой даты обещана предоплата (если в договоре есть срок)."""
    due = contract_facts(text, signed)["prefill"].get("customerAdvanceDue")
    if not due:
        ask = "Срок предоплаты в договоре не нашёл: когда заказчик обещал оплатить?"
        return {"ok": True, "found": "contract", "facts": [], "prefill": {}, "ask": [ask], "message": "Договор выбран."}
    message = f"Предоплата по договору до {date.fromisoformat(due).strftime('%d.%m.%Y')}"
    return {"ok": True, "found": "contract", "facts": [message], "prefill": {"montPrepayDue": due}, "ask": [],
            "message": message}


def check(text: str, summary: dict | None, expect: str | None, slot: str = "") -> dict:
    """Что за документ и подходит ли он слоту. ok=False — карточка не примет файл и покажет `message`."""
    summary = summary or {}
    # pdf отдаёт «;» греческим знаком вопроса (U+037E) — выглядит так же, а регулярки его не видят.
    text = (text or "").replace(";", ";")
    if not (text or "").strip():
        return {"ok": True, "found": None, "message": "Похоже на скан: текст прочитать не могу, проверьте файл сами.",
                "facts": [], "prefill": {}, "ask": []}
    if expect in TRUCK:
        name, signs = TRUCK[expect]
        if all(re.search(p, text, re.I) for p in signs):
            return {"ok": True, "found": expect, "facts": [], "prefill": {}, "ask": [], "message": f"Вижу {name}."}
        return {"ok": False, "found": None, "facts": [], "prefill": {}, "ask": [],
                "message": f"Не вижу {name} в этом файле. Выберите другой файл."}
    if slot in SIGNS:
        name, sign = SIGNS[slot]
        ok = bool(re.search(sign, text, re.I))
        return {"ok": ok, "found": slot if ok else None, "facts": [], "prefill": {}, "ask": [],
                "message": "Файл выбран." if ok else f"Не похоже на {name}. Выберите другой файл."}
    found = classify(text, summary)
    if slot in OWN:
        expect = OWN[slot]
        if found != expect:
            guess = f": похоже, это {NAMES[found]}" if found != "other" else ""
            return {"ok": False, "found": found, "facts": [], "prefill": {}, "ask": [],
                    "message": f"{WRONG[expect]}{guess}. Выберите другой файл."}
        if expect == "contract" and (title := SUPPLY_TITLE.search(text[:800])) and not WORKS_WORDS.search(title.group(0)):
            needed = "договор СМР с бригадой" if slot == "smr_contract" else "договор на монтаж"
            return {"ok": False, "found": found, "facts": [], "prefill": {}, "ask": [],
                    "message": f"Это договор поставки, а нужен {needed}. Выберите другой файл."}
        if slot != "mont_contract_signed":
            return {"ok": True, "found": found, "facts": [], "prefill": {}, "ask": [], "message": "Файл выбран."}
    m = meta(text)
    # Номер договора — из его заголовка, а не из ссылки на «Спецификацию № 1» ниже.
    if found == "contract" and (own := re.match(r"\s*договор(?:[ \t-]+[а-яё]+){0,4}[ \t]*№[ \t]*([\w./-]+)", text, re.I)):
        m["number"] = own.group(1).rstrip(".")
    signed = parse_day(*m["date"].split(".")) if m.get("date") else None
    if slot == "mont_contract_signed":
        return prepay_facts(text, signed or date.today())
    out = {"ok": True, "found": found, "facts": [], "prefill": {}, "ask": []}
    if expect and found != expect:
        guess = f": похоже, это {NAMES[found]}" if found != "other" else ""
        return {**out, "ok": False, "message": f"{WRONG.get(expect, 'Не тот документ')}{guess}. Выберите другой файл."}
    stated = m.get("date")
    if found == "invoice":  # первая дата в счёте — часто срок готовности, а не дата счёта
        bill = (b := BILL_DATE.search(text)) and parse_day(*b.groups())
        stated = bill.strftime("%d.%m.%Y") if bill else None
    title = NAMES[found].capitalize() + (f" № {m['number']}" if m.get("number") else "") + \
        (f" от {stated}" if stated else "")
    out["facts"].append(title)
    if found == "contract":
        extra = contract_facts(text, signed)
        if slot == "contract" and m.get("number"):
            extra["prefill"]["customerContractNumber"] = m["number"]
        if (sides := parties(text)):
            out["facts"].append("Стороны: " + ", ".join(sides))
        out["facts"] += extra["facts"]
        if EDS.search(flat(text)):
            out["facts"].append("Подписывается ЭЦП на портале")
        out["prefill"], out["ask"] = extra["prefill"], extra["ask"]
    elif found == "spec":
        if slot == "spec_final":
            import logistics
            order = logistics.found(ORDER, text) or logistics.found(logistics.SPEC_NUMBER, text)
            if not order and (label := re.search(r"спецификация\s+завода\s*№\s*([\w./-]*\d[\w./-]*)", text, re.I)):
                order = label.group(1).rstrip("./-")
                out["facts"].append(f"Номер заказа из спецификации № {order} — проверьте")
            if order:
                out["prefill"]["orderNumber"] = order
            if (match := READY.search(text)) and (day := parse_day(*match.groups())):
                out["prefill"]["factoryReadyDate"] = day.isoformat()
            if (period := re.search(r"срок изготовления\s*[-—:]\s*(\d+)\s+(?:календарных\s+)?дней после (?:получения )?аванса", flat(text), re.I)):
                out["facts"].append(f"Готовность через {period[1]} дн. после аванса — уточните дату у завода")
        if (kind := door_kind(text)):
            out["facts"].append(f"Двери: {kind.lower()}")
        t = summary.get("totals") or {}
        if t.get("positions"):
            out["facts"].append(f"{t['positions']} позиций, {fmt(t.get('qty'))} шт" +
                                (f", сумма {fmt(t['sum'])}" if t.get("sum") else ""))
            if t.get("qty"):
                out["prefill"]["doorsCount"] = str(int(t["qty"]) if float(t["qty"]).is_integer() else t["qty"])
        elif qty := spec_quantity(text):
            out["facts"].append(f"{qty} шт")
            out["prefill"]["doorsCount"] = str(qty)
    elif found == "invoice":
        extra = invoice_facts(text, summary, slot)
        if slot == "factory_bill" and m.get("number"):
            extra["prefill"]["invoiceNumber"] = m["number"]
        out["facts"] += extra["facts"]
        out["prefill"] = extra["prefill"]
        if slot in ("factory_bill", "factory_invoice") and (name := supplier(text)[0]):
            out["facts"].append(f"Завод: {name}")
            out["prefill"]["factory"] = name
    if found in ("contract", "spec"):
        out["doors"] = door_kind(text)  # карточка сверяет договор со спецификацией
    out["message"] = " · ".join(out["facts"])
    return out


SEAL_EXT = {"pdf", "jpg", "jpeg", "png", "webp"}
YES = {"yes": "есть", "no": "нет", "unclear": "не разобрать"}


def seal_text(res: dict) -> tuple[str, bool]:
    """Ответ модели → строка для карточки и «всё ли в порядке» (подписи обеих сторон и печать заказчика)."""
    sig = {k: res.get(f"{k}_signature") for k in ("customer", "supplier")}
    if res.get("both_only"):  # договор перевозки: нужны подписи обеих сторон, кто из них кто — модель не знает
        ok = all(v == "yes" for v in sig.values())
        line = "Подписи обеих сторон есть" if ok else "Проверьте: обе подписи в файле не видны"
        if res.get("comment"):
            line += f". {str(res['comment']).rstrip('.')}"
        return line, ok
    stamp = res.get("customer_stamp")
    ok = all(v == "yes" for v in sig.values()) and stamp == "yes"
    if ok:
        line = "Подписи обеих сторон и печать заказчика есть"
    else:
        missing = [f"подпись {w}: {YES.get(sig[k], 'не разобрать')}" for k, w in
                   (("customer", "заказчика"), ("supplier", "нашей стороны")) if sig[k] != "yes"]
        if stamp != "yes":
            missing.append(f"печать заказчика: {YES.get(stamp, 'не разобрать')}")
        line = "Проверьте: " + ", ".join(missing)
    if res.get("comment"):
        line += f". {str(res['comment']).rstrip('.')}"
    return line, ok


def seal_refusal(state: dict, left: list[str], strict: bool = False) -> str:
    """Можно ли принять файл договора при такой проверке подписей. `left` — неотмеченные пункты карточки:
    отметил все — значит, проверил сам, и модель его не запирает."""
    if strict:  # накладные заказчика — основание для оплаты: галочки не заменяют подпись
        if state.get("status") == "running":
            return "Ещё проверяю подпись и печать заказчика. Подождите и нажмите ещё раз."
        if absent := state.get("absent"):
            return f"Нет {' и '.join(absent)} заказчика, загрузите подписанную накладную."
    if not left:
        return ""
    ticks = "; ".join(f"«{c}»" for c in left)
    if state.get("status") == "running":
        return f"Ещё проверяю подписи в файле. Подождите или, если проверили сами, отметьте: {ticks}."
    if state.get("status") == "done" and not state.get("ok"):
        found = str(state.get("text") or "").rstrip(" .")
        return f"{found}. Если подписи в файле есть, отметьте {ticks} и загрузите ещё раз."
    return ""


class SealClient:
    """Воркфлоу doc-seal: модель смотрит на сам файл договора и говорит, есть ли подписи и печать."""

    ENV, OUTPUT = "DIFY_KEY_DOC_SEAL", "seal"

    def __init__(self, api: str, key: str, timeout: float = 600) -> None:
        self.api, self.key, self.timeout = api.rstrip("/"), key, timeout

    @classmethod
    def from_env(cls) -> "SealClient | None":
        key = os.getenv(cls.ENV)
        return cls(os.getenv("DIFY_API", "http://localhost/v1"), key) if key else None

    def check(self, name: str, data: bytes) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"}
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        kind = "image" if ext_of(name) in {"jpg", "jpeg", "png", "webp"} else "document"
        with httpx.Client(timeout=self.timeout) as http:
            up = http.post(f"{self.api}/files/upload", headers=headers, data={"user": "bridge"},
                           files={"file": (name, data, mime)})
            up.raise_for_status()
            r = http.post(f"{self.api}/workflows/run", headers=headers, json={
                "inputs": {"file": {"type": kind, "transfer_method": "local_file", "upload_file_id": up.json()["id"]}},
                "response_mode": "blocking", "user": "bridge"})
            r.raise_for_status()
        run = r.json().get("data") or {}
        if run.get("status") not in ("succeeded", "partial-succeeded"):
            raise RuntimeError(run.get("error") or f"воркфлоу: {run.get('status')}")
        res = parse_summary((run.get("outputs") or {}).get(self.OUTPUT) or "")
        if not isinstance(res, dict):
            raise RuntimeError("модель ответила не JSON")
        return res


class TruckClient(SealClient):
    """Воркфлоу doc-truck: что за документ машины или водителя на фото и какие в нём данные."""

    ENV, OUTPUT = "DIFY_KEY_DOC_TRUCK", "truck"


class DeliveryClient(SealClient):
    """Сам файл доверенности/погрузочных документов; отдельный сценарий Dify."""

    ENV, OUTPUT = "DIFY_KEY_DOC_DELIVERY", "delivery"


class Checker:
    """Проверка через doc-reader с кэшем по содержимому файла (таблица doc_check в базе моста).
    Подпись и печать договора — фоном через doc-seal (модель отвечает десятки секунд): таблица doc_seal."""

    def __init__(self, store, client, seal: "SealClient | None" = None, truck: "TruckClient | None" = None) -> None:
        self.store, self.client, self.seal_client, self.truck_client = store, client, seal, truck
        self.pool = ThreadPoolExecutor(max_workers=2)
        self._seal_jobs = {}
        with store.lock:
            store.db.execute("create table if not exists doc_check(sha text primary key, result text, at text)")
            store.db.execute("create table if not exists doc_truck(sha text primary key, result text)")
            store.db.execute("create table if not exists doc_seal(sha text primary key, status text, result text,"
                             " error text, at text)")
            # Перезапуск моста посреди проверки — сама она не закончится: при следующем выборе файла начнётся заново.
            store.db.execute("delete from doc_seal where status='running'")
            store.db.commit()

    def cached(self, data: bytes) -> dict | None:
        row = self.store.db.execute("select result from doc_check where sha=?", (sha(data),)).fetchone()
        return json.loads(row[0]) if row else None

    # --- документы машины и водителя --------------------------------------------
    def truck(self, data: bytes) -> dict:
        """Что модель прочитала в этом файле раньше (пусто — не читала)."""
        row = self.store.db.execute("select result from doc_truck where sha=?", (sha(data),)).fetchone()
        return json.loads(row[0]) if row else {}

    def _check_truck(self, name: str, data: bytes, slot: str, out: dict) -> dict:
        res = self.truck(data)
        if not res:
            try:
                res = self.truck_client.check(name, data)
            except Exception as exc:  # проверка — помощь, а не замок
                log.warning("truck doc %s: %s", name, exc)
                return out
            if res.get("doc_type") != "unclear":  # неразборчивое пусть прочитает ещё раз при новой попытке
                with self.store.lock:
                    self.store.db.execute("insert or replace into doc_truck values (?,?)",
                                          (sha(data), json.dumps(res, ensure_ascii=False)))
                    self.store.db.commit()
        found, label = res.get("doc_type"), TRUCK[slot][0]
        if found == slot:
            values = carrier.read_model(slot, res)
            read = carrier.describe(values)
            # Руслан не вписывает водителя и машину сам: бот подставляет прочитанное, человек подтверждает.
            fill_ = {"driverName": values.get("driverFullName"), "truckNumber": values.get("truckPlates")}
            prefill = {**out.get("prefill", {}), **{k: v for k, v in fill_.items() if v}}
            return {**out, "ok": True, "found": slot, "prefill": prefill,
                    "message": f"Вижу {label}." + (f" {read}" if read else "")}
        if found == "other" or found in TRUCK:
            like = f" Похоже, это {TRUCK[found][0]}." if found in TRUCK else ""
            return {**out, "ok": False, "found": found, "message": f"Не вижу {label} в этом файле.{like} Выберите другой файл."}
        return {**out, "message": f"Не разобрал файл: убедитесь сами, что это {label}."} if out["ok"] else out

    # --- подпись и печать ------------------------------------------------------
    def seal(self, digest: str) -> dict:
        """Состояние проверки подписи и печати: none | running | done (text, ok) | failed."""
        with self.store.lock:
            row = self.store.db.execute("select status, result from doc_seal where sha=?", (digest,)).fetchone()
        if not row:
            return {"status": "none"}
        status, result = row
        if status == "done":
            text, ok = seal_text(json.loads(result))
            if not ok and self._signed_online(digest):
                text = ("По тексту договора он подписывается ЭЦП на портале, поэтому росчерков и печатей в файле "
                        "может не быть. Подписание проверьте на портале.")
            res = json.loads(result)
            absent = [w for k, w in (("customer_signature", "подписи"), ("customer_stamp", "печати"))
                      if res.get(k) == "no"]
            return {"status": "done", "text": text, "ok": ok, "absent": absent}
        if status == "failed":
            return {"status": "failed", "text": "Подпись и печать проверить не удалось — посмотрите в файле сами."}
        return {"status": "running", "text": "Проверяю подписи и печать…"}

    def _signed_online(self, digest: str) -> bool:
        row = self.store.db.execute("select result from doc_check where sha=?", (digest,)).fetchone()
        return bool(row and EDS.search(flat(json.loads(row[0]).get("text"))))

    def start_seal(self, name: str, data: bytes, both_only: bool = False) -> dict:
        digest = sha(data)
        with self.store.lock:
            state = self.seal(digest)
            if state["status"] in ("running", "done"):
                return {**state, "sha": digest}
            self.store.db.execute("insert or replace into doc_seal values (?,?,?,?,?)",
                                  (digest, "running", "", "", datetime.now(timezone.utc).isoformat(timespec="seconds")))
            self.store.db.commit()
            job = self.pool.submit(self._seal, digest, name, data, both_only)
            self._seal_jobs[digest] = job
            job.add_done_callback(lambda _: self._seal_jobs.pop(digest, None))
        return {**self.seal(digest), "sha": digest}

    def wait_seal(self, digest: str, timeout: float) -> dict:
        """Wait for a signature job already started for this file, without holding the workflow lock."""
        job = self._seal_jobs.get(digest)
        if job:
            try:
                job.result(timeout=max(0, timeout))
            except FutureTimeoutError:
                return self.seal(digest)
            except Exception:
                log.exception("seal job failed for %s", digest[:12])
                return {"status": "failed"}
        return self.seal(digest)

    def _seal(self, digest: str, name: str, data: bytes, both_only: bool = False) -> None:
        try:
            res, status, error = self.seal_client.check(name, data), "done", ""
            if both_only:
                res = {**res, "both_only": True}
        except Exception as exc:
            log.warning("seal check %s: %s", name, exc)
            res, status, error = {}, "failed", str(exc)[:500]
        with self.store.lock:
            self.store.db.execute("update doc_seal set status=?, result=?, error=? where sha=?",
                                  (status, json.dumps(res, ensure_ascii=False), error, digest))
            self.store.db.commit()

    # --- проверка файла в слоте --------------------------------------------------
    def run(self, name: str, data: bytes, slot: str, deal: dict | None = None) -> dict:
        out = self._run(name, data, slot)
        if deal and out["ok"] and slot == "acceptance_act":
            out = act_check(out, (self.cached(data) or {}).get("text") or "", deal)
        if deal and out["ok"] and out.get("found") == "payment":
            if (problem := payment_problem((self.cached(data) or {}).get("text") or "", slot, deal)):
                return {**out, "ok": False, "message": problem}
        return out

    def _run(self, name: str, data: bytes, slot: str) -> dict:
        expect = EXPECT.get(slot) or (slot if slot in TRUCK else None)
        ext = ext_of(name)
        if ext in CONVERTED and self.client:
            from doc_formats import Unreadable, readable_copy
            try:
                copy_name, copy_data = readable_copy(name, data)
            except Unreadable as exc:
                return {"ok": True, "found": None, "facts": [], "prefill": {}, "ask": [], "status": "unverified",
                        "message": str(exc)}
            ext = ext_of(copy_name)
        else:
            copy_name, copy_data = name, data
        if ext not in READABLE:
            out = {"ok": True, "found": None, "facts": [], "prefill": {}, "ask": [],
                   "message": "Текст из файла не читаю: проверяю xlsx, docx и pdf."}
        elif not self.client:
            out = {"ok": True, "found": None, "facts": [], "prefill": {}, "ask": [],
                   "message": "Проверка файлов не настроена (нет DIFY_KEY_DOC_READER)."}
        else:
            hit = self.cached(data)
            if hit is None:
                res = self.client.read(copy_name, copy_data, slot)
                summary = parse_summary(res.get("summary") or "") or {}
                hit = {"text": res.get("text") or "", "summary": summary}
                with self.store.lock:
                    self.store.db.execute("insert or replace into doc_check values (?,?,?)",
                                          (sha(data), json.dumps(hit, ensure_ascii=False),
                                           datetime.now(timezone.utc).isoformat(timespec="seconds")))
                    self.store.db.commit()
            out = check(hit["text"], hit["summary"], expect, slot)
            if ext != "pdf" and out.get("message", "").startswith("Похоже на скан"):
                out["message"] = ("Файл открылся, но текста и таблиц в нём нет. Проверьте, тот ли это документ; "
                                  "можно продолжить без проверки.")
        if slot in TRUCK and out.get("found") != slot and out["ok"]:
            out["message"] = f"Фото и сканы пока не проверяю: убедитесь сами, что это {TRUCK[slot][0]}."
        # Документы машины и водителя (и фото): что это и какие в нём данные, смотрит модель.
        if slot in TRUCK and ext in SEAL_EXT and self.truck_client:
            out = self._check_truck(name, data, slot, out)
        if slot == "carrier_requisites" and out["ok"] and (hit := self.cached(data)):
            facts = carrier.facts(hit["text"])  # «Добавить ТОО»: название и БИН из реквизитов, Руслан подтверждает
            found = {"newCarrierName": facts.get("carrierFileName"), "newCarrierBin": facts.get("carrierBin")}
            out = {**out, "prefill": {**out.get("prefill", {}), **{k: v for k, v in found.items() if v}}}
        # Договор (и скан, и фото): подпись и печать смотрит модель по самому файлу.
        haul = slot == "carrier_contract"
        sealed = expect == "contract" or haul or slot in ("signed_invoices", "acceptance_act")
        if sealed and out["ok"] and ext in SEAL_EXT and self.seal_client:
            out["seal"] = self.start_seal(name, data, haul)
        return out
