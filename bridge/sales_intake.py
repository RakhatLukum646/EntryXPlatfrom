"""Read a draft specification before creating a CRM opportunity."""
from io import BytesIO
from itertools import islice
import json
from pathlib import Path
import logging
import re
import time
from uuid import UUID, uuid4
from zipfile import ZipFile

from fastapi import HTTPException
import httpx
import openpyxl

import doc_formats
import doc_table


SOURCE_KIND = "Источник ТЗ"
MAX_SOURCE = doc_formats.MAX_FILE
DOOR_TYPES = ("Технические", "Квартирные", "Межкомнатные", "Разные")
# Конвертер только уточняет количество: человек не должен ждать его дольше нескольких секунд.
CONVERTER_WAIT, CONVERTER_PAUSE = 8, 600
_converter_down_until = 0.0


def _zip_has(data, member):
    try:
        with ZipFile(BytesIO(data)) as z:
            return member in z.namelist()
    except Exception:
        return False


def _looks_right(ext, data):
    """Содержимое совпадает с расширением. Пароль и порчу разбираем позже: такой файл сохраняем."""
    if ext == "pdf":
        return data.startswith(b"%PDF")
    if ext in ("xlsx", "xlsm", "docx"):
        member = "word/document.xml" if ext == "docx" else "xl/workbook.xml"
        return data.startswith(doc_formats.OLE) or _zip_has(data, member)
    if ext in ("ods", "odt"):
        return data.startswith(b"PK")
    if ext in ("doc", "xls"):
        return data.startswith(doc_formats.OLE)
    if ext == "rtf":
        return data.startswith(b"{\\rtf")
    if ext in ("jpg", "jpeg"):
        return data.startswith(b"\xff\xd8")
    if ext == "png":
        return data.startswith(b"\x89PNG")
    if ext == "webp":
        return data[8:12] == b"WEBP"
    if ext in ("heic", "heif"):
        return data[4:8] == b"ftyp"
    return ext == "csv" and b"\x00" not in data[:4096]


def source_file(upload):
    name = Path(upload.filename.replace("\\", "/")).name[:180]
    data = upload.file.read(MAX_SOURCE + 1)
    if len(data) > MAX_SOURCE:
        raise HTTPException(413, "Файл больше 25 МБ")
    ext = doc_formats.ext_of(name)
    if ext not in doc_formats.SUPPORTED or not _looks_right(ext, data):
        raise HTTPException(422, "Нужен документ: PDF, фото, Excel, Word или LibreOffice")
    return name, data


def source_files(uploads):
    """Один файл — как есть; несколько фото одной загрузки — один PDF в выбранном порядке."""
    if len(uploads) > 20:
        raise HTTPException(422, "Выберите не больше 20 фото")
    files = [source_file(upload) for upload in uploads]
    if len(files) == 1:
        return files[0]
    if not doc_formats.all_images(files):
        raise HTTPException(422, "Несколько файлов можно выбрать только для фото одного документа")
    try:
        return doc_formats.merge_images(files)
    except doc_formats.Unreadable as exc:
        raise HTTPException(422, str(exc)) from None


def spreadsheet_rows(ext, data):
    if ext == "xls":
        from python_calamine import CalamineWorkbook
        with CalamineWorkbook.from_filelike(BytesIO(data)) as book:
            for name in book.sheet_names:
                yield from book.get_sheet_by_name(name).iter_rows()
        return
    with ZipFile(BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) >= doc_formats.MAX_UNPACKED:
            raise ValueError("Слишком большой Excel после распаковки")
    book = openpyxl.load_workbook(BytesIO(doc_formats.readable_copy("source.xlsx", data)[1]),
                                  read_only=True, data_only=True)
    try:
        for sheet in book:
            yield from sheet.iter_rows(values_only=True)
    finally:
        book.close()


def read_document(name, data, vision=None):
    """(текст, это скан или фото). Таблицы отдаём строками «| … |», чтобы doc_table нашёл позиции."""
    name, data = doc_formats.readable_copy(name, data)
    ext = doc_formats.ext_of(name)
    if ext == "pdf":
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            text = "\n".join(pdf[i].get_text() for i in range(min(20, len(pdf))))
        if len(text.strip()) >= 40:
            return text, False
        return (vision.ocr(name, data) if vision else ""), True
    if ext in doc_formats.IMAGES:
        return (vision.ocr(name, data) if vision else ""), True
    if ext == "docx":
        import docx
        doc = docx.Document(BytesIO(data))
        rows = ("| " + " | ".join(c.text for c in row.cells) + " |" for table in doc.tables for row in table.rows)
        return "\n".join([p.text for p in doc.paragraphs[:2000]] + list(islice(rows, 5000))), False
    if ext == "txt":
        return data.decode("utf-8-sig", errors="replace"), False
    if ext == "xlsx":
        return "\n".join("| " + " | ".join("" if v is None else str(v) for v in row[:40]) + " |"
                         for row in islice(spreadsheet_rows(ext, data), 5000)), False
    return "", False


def converted_count(name, data):
    import os
    if not os.getenv("SPECFLOW_API_KEY", "").strip():
        return None
    base = os.getenv("SPECFLOW_BASE_URL", "http://specflow-api:8000").rstrip("/").removesuffix("/api/v1")
    with httpx.Client(base_url=base+"/api/v1/", trust_env=False, timeout=CONVERTER_WAIT,
                      headers={"X-SpecFlow-API-Key": os.environ["SPECFLOW_API_KEY"].strip()}) as api:
        job = api.post("convert", files={"spec_file": (name, data)},
                       headers={"Idempotency-Key": str(uuid4())}).raise_for_status().json()
        key = str(UUID(job["task_id"]))
        deadline = time.monotonic() + CONVERTER_WAIT
        while True:
            status = api.get("status/"+key).raise_for_status().json()["state"]
            if status == "FAILURE":
                return None
            if status == "SUCCESS":
                break
            if time.monotonic() >= deadline:
                return None
            time.sleep(1)
        book = api.get("download/converted/"+key).raise_for_status().content
    wb = openpyxl.load_workbook(BytesIO(book), read_only=True)
    try:
        # SpecFlow converter.py, template body starts at D20 and ends with SUM.
        total = 0
        for (v,) in wb.active.iter_rows(min_col=4, max_col=4, min_row=20, values_only=True):
            if isinstance(v, str) and v.startswith("=SUM("):
                return total or None
            if not isinstance(v, (int, float)) or v <= 0 or int(v) != v:
                return None
            total += int(v)
    finally:
        wb.close()


# Номер строки в таблице позиций («1 | Дверь … | 12») — не количество дверей.
ROW_NUMBER = re.compile(
    r"(?m)^\|[ \t]*\d{1,4}[ \t]*(?=\|[^|\n]*[Дд][Вв][Ее][Рр][^|\n]*\|[^\n]*\d)"  # ячейки Excel и Word
    r"|^[ \t]*\d{1,3}[ \t]+(?=(?:[А-ЯЁ]\w+[ \t]+)?[Дд]верь\b[^\n]*[ \t]\d{1,4}[ \t]*(?:шт\.?)?[ \t]*$)")  # строка из PDF


def _is_contract(text):
    from doc_check import classify
    return bool(re.search(r"(?im)^[ \t|]*договор\s+(?:поставки|купли[-– ]продажи|№)", text)) or classify(text, {}) == "contract"


def _fields(text):
    fields, details = {}, {}
    flat = re.sub(r"[ \t]*\|[ \t|]*", " ", ROW_NUMBER.sub("", text)).strip()
    for key, pattern in {
        "name": r"\b(?:объект\s*[:–-]\s*|(?=ЖК\s))([^\n,;]{2,150}?)(?=\s+[—–-]\s+\d+|\s*[\n,;]|\s*$)",
        "customerCompany": r"(?m)^\s*заказчик\b[ \t]*[:—–-]?[ \t]*([^\n,;]{2,150})",
        "objectAddress": r"адрес(?:\s+объекта)?\s*[:—–-]\s*([^\n]{3,300})",
        "doorsCount": r"(?<![\d.,])\b(\d{1,6})(?:[^\S\n]+|\s+(?-i:(?=[а-я])))(?:(?:техническ|квартирн|межкомнатн|входн)\w*\s+)?двер",
    }.items():
        match = re.search(pattern, flat, re.I)
        if match:
            fields[key] = match[1].strip()
    if "doorsCount" not in fields:
        count = re.search(r"(?im)^.*(?:ЖК\s+|кол-?во|количество|двер\w*).*?\b(\d{1,6})\s*шт\b", flat)
        if count:
            fields["doorsCount"] = count[1]
    if "doorsCount" not in fields:  # количество только в таблице позиций
        items = json.loads(doc_table.main(text, "xlsx")["summary"]).get("items") or []
        total = sum(item.get("qty") or 0 for item in items
                    if isinstance(item.get("qty"), (int, float)))
        if total and total == int(total):
            fields["doorsCount"] = str(int(total))
    kinds = [kind for kind, pattern in (("Технические", "техническ(?!\\w*\\s+задани)"), ("Межкомнатные", "межкомнатн"),
                                        ("Квартирные", "квартирн|входн")) if re.search(pattern, flat, re.I)]
    if kinds:
        fields["doorType"] = kinds[0] if len(kinds) == 1 else "Разные"
    if _is_contract(flat):
        from doc_check import contract_facts
        prefill = contract_facts(flat, None)["prefill"]
        company = r'((?:ТОО|ООО|АО|ИП)\s+(?:[«"][^»"\n]+[»"]|[^\n,;]{2,100}?))'
        buyer = re.search(r'\b(?:покупатель|заказчик)\s*[:—–-]\s*' + company + r'(?=\s*[,;\n]|$)', flat, re.I)
        if not buyer:
            buyer = re.search(company + r'\s*,?\s*именуем\w*\s+(?:в\s+дальнейшем\s+)?[«"]?(?:покупател|заказчик)', flat, re.I)
        if buyer or prefill.get("customerCompany"):
            fields["customerCompany"] = buyer[1].strip() if buyer else prefill["customerCompany"]
        if not kinds and prefill.get("techDoors"):
            fields["doorType"] = prefill["techDoors"]
    size = re.search(r"\b(\d{3,4})\s*[xх×*]\s*(\d{3,4})\b", flat, re.I)
    if not size:  # бланк «параметр — значение»
        height = re.search(r"высота[^\d\n]{0,30}(\d{3,4})\b", flat, re.I)
        width = re.search(r"ширина[^\d\n]{0,30}(\d{3,4})\b", flat, re.I)
        size = height and width and re.match(r"(\d+) (\d+)", f"{height[1]} {width[1]}")
    if size:
        details["size"] = "×".join(size.groups())
    if color := re.search(r"([^\n|:;,.()]{0,40}?)\s*\bRAL\s*(\d{4})\b", text, re.I):
        words = re.sub(r"^.*\b(?:цвет|покрытие|отделка)\b", "", color[1], flags=re.I).strip(" -—–")
        details["color"] = " ".join(filter(None, (words, "RAL " + color[2])))
    return fields, details


def question_for(text):
    """Файл не похож на ТЗ — не отклоняем, а спрашиваем."""
    from doc_check import classify
    items = json.loads(doc_table.main(text, "xlsx")["summary"])
    kind = classify(text, items)
    named = {"invoice": "счёт", "contract": "договор", "payment": "платёжное поручение"}.get(kind)
    if named:
        return f"Это ТЗ заказчика? Похоже на {named}."
    if not re.search(r"двер|\bтз\b|техническ\w*\s+задани", text, re.I):
        return "Это ТЗ заказчика? Тип документа определить не удалось."
    return None


def summary_line(fields, details):
    parts = [fields.get("doorType", "").lower() or "тип не найден",
             f"{fields['doorsCount']} шт" if fields.get("doorsCount") else "количество не найдено",
             details.get("size") or "размер не найден", details.get("color") or "цвет не найден"]
    return " · ".join(["ТЗ", *parts])


def preview(name, data, *, convert=True, vision=None):
    fields, details = {}, {}
    try:
        doc_formats.inspect(name, data)
        text, scan = read_document(name, data, vision)
        if not text.strip():
            if doc_formats.ext_of(name) in doc_formats.IMAGES:
                details["warning"] = doc_formats.photo_problem(data) if vision else (
                    "Распознавание снимков на сервере выключено.")
            elif scan:
                details["warning"] = ("Текст в скане не прочитан: проверьте, не пустые ли и не размыты ли страницы."
                                      if vision else "Распознавание сканов на сервере выключено.")
            else:
                details["warning"] = "Файл открылся, но текста в нём нет."
        else:
            fields, extra = _fields(text)
            details.update(extra, summary=summary_line(fields, extra))
            if _is_contract(text):
                details["documentKind"] = "contract"
                details["summary"] = details["summary"].replace("ТЗ", "Договор", 1)
            elif scan:
                details["needsConfirm"] = True
            if details.get("documentKind") != "contract" and (question := question_for(text)):
                details["question"] = question
    except doc_formats.Unreadable as exc:
        details["warning"] = str(exc)
    except Exception:
        logging.warning("Cannot extract specification text", exc_info=True)
        details["warning"] = "Не удалось прочитать файл. Проверьте, открывается ли он и не защищён ли паролем."
    if details.get("warning"):
        details["warning"] += " Файл сохранится, данные можно ввести вручную."
    global _converter_down_until
    count = None
    # Файл, который не прочитали мы сами (пароль, повреждён, пустой), конвертеру не отдаём.
    if (convert and not details.get("warning") and details.get("documentKind") != "contract" and name.lower().endswith((".pdf", ".xlsx"))
            and time.monotonic() >= _converter_down_until):
        try:
            count = converted_count(name, data)
        except httpx.TransportError:
            _converter_down_until = time.monotonic() + CONVERTER_PAUSE
            logging.warning("SpecFlow unreachable, skipping for %s s", CONVERTER_PAUSE)
        except Exception:
            logging.warning("SpecFlow conversion unavailable")
    if count:
        fields["doorsCount"] = count
    return {"fields": fields, "converted": bool(count), **details}
