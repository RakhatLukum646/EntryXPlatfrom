"""Выжимка документа без модели: таблица позиций из текста, который отдал Document Extractor Dify.

Этот файл целиком встраивается в узел Code воркфлоу doc-reader (tools/gen_doc_reader.py), поэтому
только стандартная библиотека и точка входа main(text, ext) -> {"chars", "summary"}.

xlsx Dify отдаёт как markdown-таблицы (по листу), пустые ячейки — «nan». Ищем строку-шапку
с «Наименование» и «Кол-во», берём строки ниже, где есть название и число в количестве,
строку без названия с числами — как итог документа. Таблицы нет (договор, письмо, pdf без
сетки) — в выжимку идёт начало текста.

pdf, из которого текста почти нет, — скан: need_ocr=true, мост распознаёт его Google Vision и присылает
текст в тот же воркфлоу (ext="ocr").
"""

import json
import re

NAME = re.compile(r"наименов|изделие|номенклатур|товар", re.I)
QTY = re.compile(r"кол-?\s*во|количеств|кол\.", re.I)
PRICE = re.compile(r"цена", re.I)
SUM = re.compile(r"стоимост|сумм|итого", re.I)
HEIGHT = re.compile(r"высот", re.I)
WIDTH = re.compile(r"ширин", re.I)
SIZE = re.compile(r"размер|габарит", re.I)
UNIT = re.compile(r"ед\.?\s*изм|^ед\.?$", re.I)
EMPTY = {"", "nan", "none", "-", "—"}
PREVIEW = 1500
SCAN_CHARS = 200  # pdf с меньшим количеством текста считаем сканом
MAX_ITEMS = 300

MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
          "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}


def cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def blank(v):
    return v.strip().lower() in EMPTY


def number(v):
    """«16 180», «16180.0», «1,2», «14 400 ₽» → число; иначе None."""
    s = re.sub(r"[\s ₽$€]|руб\.?|тг\.?|kzt|rub", "", (v or "").strip().lower())
    if not s or not re.fullmatch(r"-?\d+(?:[.,]\d+)?", s):
        return None
    n = float(s.replace(",", "."))
    return int(n) if n.is_integer() else n


def tables(text):
    """Группы подряд идущих строк «| … |» без разделителей «| --- |»."""
    out, cur = [], []
    for line in (text or "").splitlines():
        if line.lstrip().startswith("|"):
            row = cells(line)
            if all(re.fullmatch(r":?-{3,}:?", c) for c in row if c):
                continue
            cur.append(row)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def find(header, pattern, after=-1):
    for i, c in enumerate(header):
        if i > after and pattern.search(c):
            return i
    return None


def parse_table(rows):
    """Лучшая таблица позиций внутри одной markdown-таблицы (шапка может быть не в первой строке)."""
    best = None
    for h, header in enumerate(rows):
        name, qty = find(header, NAME), find(header, QTY)
        if name is None or qty is None:
            continue
        price = find(header, PRICE)
        total = find(header, SUM, price if price is not None else -1)
        height, width, size = find(header, HEIGHT), find(header, WIDTH), find(header, SIZE)
        unit = find(header, UNIT)
        items, doc_total = [], None
        for row in rows[h + 1:]:
            get = lambda i: row[i] if i is not None and i < len(row) else ""  # noqa: E731
            q = number(get(qty))
            total_label = any(re.match(r"^\s*(?:итого|всего)\b", cell, re.I) for cell in row)
            if total_label or blank(get(name)):
                if items and (total_label or q is not None):
                    doc_total = {"qty": q, "sum": number(get(total))}
                    break
                continue
            if q is None:
                if items and NAME.search(get(name)):  # следующая шапка — конец таблицы
                    break
                continue
            dims = ""
            if height is not None and width is not None and number(get(height)) and number(get(width)):
                dims = f"{number(get(height))}х{number(get(width))}"
            elif size is not None and not blank(get(size)):
                dims = get(size)
            items.append({
                "name": re.sub(r"\s+", " ", get(name)), "size": dims or None, "qty": q,
                "unit": None if blank(get(unit)) else get(unit) or None,
                "price": number(get(price)), "sum": number(get(total)),
            })
        if items and (best is None or len(items) > len(best[0])):
            best = (items, doc_total)
    return best


def meta(text):
    head = (text or "")[:4000]
    number_m = re.search(r"(?:спецификаци[яи]|сч[её]т(?:-фактура|\s+на\s+(?:оплату|аванс))?|накладн\w*|кп|коммерческое предложение|"
                         r"договор\w*|акт\w*)\s*№\s*([\w./-]+)", head, re.I)
    date = None
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", head)
    if m:
        date = f"{int(m.group(1)):02d}.{int(m.group(2)):02d}.{m.group(3)}"
    else:
        m = re.search(r"«?(\d{1,2})»?\s+([а-я]+)\s+(\d{4})", head, re.I)
        month = next((v for k, v in MONTHS.items() if m and m.group(2).lower().startswith(k)), None)
        if m and month:
            date = f"{int(m.group(1)):02d}.{month:02d}.{m.group(3)}"
    parties = []
    # Стороны — по всему тексту: в xlsx шапка с реквизитами бывает на втором листе.
    for p in re.findall(r"\b(?:ООО|ТОО|АО|ОАО|ЗАО|ИП)\s*[«\"][^»\"]{2,60}[»\"]", text or ""):
        p = re.sub(r"\s+", " ", p)
        if p not in parties and not re.search(r"банк", p, re.I):  # банк из реквизитов — не сторона сделки
            parties.append(p)
    return {"number": number_m.group(1).rstrip(".") if number_m else None, "date": date, "parties": parties[:4]}


def main(text: str, ext: str = "") -> dict:
    text = text or ""
    chars = len(text.strip())
    found = None
    for rows in tables(text):
        res = parse_table(rows)
        if res and (found is None or len(res[0]) > len(found[0])):
            found = res
    need_ocr = ext == "pdf" and chars < SCAN_CHARS
    summary = {"doc_type": None, **meta(text), "items": [], "totals": {}, "notes": [], "readable": chars > 0,
               "method": "table" if found else "text", "need_ocr": need_ocr}
    if found:
        items, doc_total = found
        qty = sum(i["qty"] for i in items)
        sums = [i["sum"] for i in items if i["sum"] is not None]
        total = sum(sums) if sums else None
        summary["items"] = items[:MAX_ITEMS]
        summary["totals"] = {"positions": len(items), "qty": qty, "sum": total, "currency": None}
        if doc_total:
            # Итог в документе разошёлся с суммой строк — это важно показать, а не молча выбрать одно.
            if doc_total["qty"] is not None and doc_total["qty"] != qty:
                summary["notes"].append(f"в строке итогов {doc_total['qty']} шт, по строкам {qty} шт")
            if doc_total["sum"] is not None and total is not None and abs(doc_total["sum"] - total) > 1:
                summary["notes"].append(f"в строке итогов сумма {doc_total['sum']}, по строкам {total}")
        if len(items) > MAX_ITEMS:
            summary["notes"].append(f"в выжимке первые {MAX_ITEMS} позиций из {len(items)}")
    else:
        flat = re.sub(r"\|\s*nan\s*", "| ", text)
        summary["preview"] = re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", flat)).strip()[:PREVIEW]
    return {"chars": chars, "positions": len(found[0]) if found else 0,
            "summary": json.dumps(summary, ensure_ascii=False)}
