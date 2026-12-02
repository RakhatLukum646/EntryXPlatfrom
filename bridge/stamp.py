"""Отметка подписи на файле: «Подписал Менеджер Данил, 22.10.2026 в 9:38» внизу документа.

pdf — строка внизу последней страницы (PyMuPDF), xlsx — строка под данными первого листа (openpyxl).
Остальные форматы не трогаем: подпись остаётся записью в сделке. Каждая подпись — новая версия файла
того же вида, поэтому следующий подписант видит уже подписанный документ, а отметки копятся.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

log = logging.getLogger("entryx.stamp")

# Шрифт с кириллицей: в контейнере — пакет fonts-dejavu-core, на Windows — Arial.
FONTS = [Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("C:/Windows/Fonts/arial.ttf")]


def stamped_name(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    base = stem if dot else name
    base = base.removesuffix(" (подписано)")
    return f"{base} (подписано).{ext}" if dot else f"{base} (подписано)"


def stamp(name: str, data: bytes, text: str) -> bytes | None:
    """Файл с отметкой или None, если формат не поддерживается или файл не открылся."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        if ext == "pdf":
            return _pdf(data, text)
        if ext == "xlsx":
            return _xlsx(data, text)
    except Exception as exc:  # битый файл не должен ломать ответ на задачу
        log.warning("stamp %s: %s", name, exc)
    return None


def _pdf(data: bytes, text: str) -> bytes | None:
    import fitz  # PyMuPDF

    font = next((f for f in FONTS if f.exists()), None)
    if not font:
        log.warning("stamp: нет шрифта с кириллицей")
        return None
    doc = fitz.open(stream=data, filetype="pdf")
    page = doc[-1]
    rect = page.rect
    # Прошлые отметки стоят выше: каждая следующая подпись — строкой выше предыдущей.
    used = sum(1 for b in page.get_text("blocks") if str(b[4]).startswith("Подписал"))
    y = rect.height - 18 - used * 14
    page.insert_text((36, y), text, fontsize=9, fontfile=str(font), fontname="stampfont", color=(0.05, 0.25, 0.6))
    out = doc.tobytes(garbage=1, deflate=True)
    doc.close()
    return out


def _xlsx(data: bytes, text: str) -> bytes | None:
    from openpyxl import load_workbook
    from openpyxl.styles import Font

    wb = load_workbook(io.BytesIO(data))
    ws = wb.worksheets[0]
    row = ws.max_row + (1 if any(str(c.value or "").startswith("Подписал") for c in ws[ws.max_row]) else 2)
    cell = ws.cell(row=row, column=1, value=text)
    cell.font = Font(italic=True, color="1F4E99")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
