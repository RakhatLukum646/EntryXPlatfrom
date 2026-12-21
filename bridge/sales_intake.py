"""Read a draft specification before creating a CRM opportunity."""
from io import BytesIO
from pathlib import Path
import logging
import re
import time
from uuid import UUID, uuid4
from zipfile import ZipFile

from fastapi import HTTPException
import httpx
import openpyxl


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # старые .doc и .xls


def _zip_has(data, member):
    try:
        with ZipFile(BytesIO(data)) as z:
            return member in z.namelist() and sum(x.file_size for x in z.infolist()) < 150_000_000
    except Exception:
        return False


def source_file(upload):
    name = Path(upload.filename.replace("\\", "/")).name[:180]
    data = upload.file.read(50 * 1024**2 + 1)
    if len(data) > 50 * 1024**2:
        raise HTTPException(413, "Файл больше 50 МБ")
    low = name.lower()
    if (low.endswith(".pdf") and data.startswith(b"%PDF")
            or low.endswith(".xlsx") and _zip_has(data, "xl/workbook.xml")
            or low.endswith(".docx") and _zip_has(data, "word/document.xml")
            or low.endswith((".doc", ".xls")) and data.startswith(OLE)):
        return name, data
    raise HTTPException(422, "Нужен документ Word, Excel или PDF (.docx, .doc, .xlsx, .xls, .pdf)")

def read_text(name, data):
    if name.lower().endswith(".pdf"):
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            return "\n".join(pdf[i].get_text() for i in range(min(20, len(pdf))))
    if name.lower().endswith(".docx"):
        import docx
        doc = docx.Document(BytesIO(data))
        cells = (c.text for table in doc.tables for row in table.rows for c in row.cells)
        return "\n".join([p.text for p in doc.paragraphs[:2000]] + list(cells)[:5000])
    if not name.lower().endswith(".xlsx"):
        return ""  # старые .doc и .xls сохраняем как есть, без разбора
    wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        return "\n".join(" ".join(str(v) for v in row if v is not None)
                         for row in wb.active.iter_rows(max_row=500, max_col=30, values_only=True))
    finally:
        wb.close()


def converted_count(name, data):
    import os
    if not os.getenv("SPECFLOW_API_KEY", "").strip():
        return None
    base = os.getenv("SPECFLOW_BASE_URL", "http://specflow-api:8000").rstrip("/").removesuffix("/api/v1")
    with httpx.Client(base_url=base+"/api/v1/", trust_env=False, timeout=25,
                      headers={"X-SpecFlow-API-Key": os.environ["SPECFLOW_API_KEY"].strip()}) as api:
        job = api.post("convert", files={"spec_file": (name, data)},
                       headers={"Idempotency-Key": str(uuid4())}).raise_for_status().json()
        key = str(UUID(job["task_id"]))
        for _ in range(35):
            status = api.get("status/"+key).raise_for_status().json()["state"]
            if status == "FAILURE":
                return None
            if status == "SUCCESS":
                break
            time.sleep(1)
        else:
            return None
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


def preview(name, data):
    fields = {}
    try:
        text = read_text(name, data)
        for key, pattern in {
            "name": r"\b(?:объект\s*[:–-]\s*|(?=ЖК\s))([^\n,;]{2,150})",
            "customerCompany": r"заказчик\s*[:–-]?\s*([^\n,;]{2,150})",
            "doorsCount": r"\b(\d{1,6})\s+(?:(?:техническ|межкомнатн|входн)\w*\s+)?двер",
        }.items():
            match = re.search(pattern, text, re.I)
            if match:
                fields[key] = match[1].strip()
        kinds = [k for k in ("Технические", "Межкомнатные", "Входные") if k[:-2].lower() in text.lower()]
        if kinds:
            fields["doorType"] = kinds[0] if len(kinds) == 1 else "Разные"
    except Exception:
        logging.warning("Cannot extract specification text")
    try:
        count = converted_count(name, data) if name.lower().endswith((".pdf", ".xlsx")) else None
    except Exception:
        logging.warning("SpecFlow conversion unavailable")
        count = None
    if count:
        fields["doorsCount"] = count
    return {"fields": fields, "converted": bool(count)}
