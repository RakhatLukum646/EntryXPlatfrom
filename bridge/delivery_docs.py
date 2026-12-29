"""Проверки документов поставки. Извлечённые факты кэшируются, правила сделки — нет."""
from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import doc_table

LABELS = {"waybill": "накладная", "vat_invoice": "счёт-фактура", "cmr": "CMR", "hardware": "ведомость"}
HEADERS = {
    # «Товарная накладная, № 2126» с запятой — ссылка из счёта-фактуры, а не сама накладная.
    "waybill": r"(?:товарн[а-я]*\s+накладн[а-я]*(?![а-я])(?!\s*,\s*№)|накладная\s+(?:№|на\s+отпуск)|накладная\s*$)",
    "vat_invoice": r"сч[её]т[ -]фактур[а-я]*",
    "cmr": r"\bCMR\b|международн[а-я]*\s+(?:товарно[ -])?транспортн[а-я]*\s+накладн[а-я]*",
    "hardware": r"ведомост[а-я]*\s*(?:фурнитур[а-я]*|комплект[а-я]*|№|$)",
}
SLOTS = {"driver_poa", "customer_poa", "factory_scans", "shipment_customer_invoice", "sales_invoices"}
BUNDLED = ("factory_scans", "sales_invoices")  # несколько файлов проверяются вместе
MANUAL = "Проверка не завершена. Откройте файлы, проверьте все пункты карточки и отметьте их вручную."


def norm(value):
    return re.sub(r"[^а-яa-z0-9]+", " ", str(value or "").casefold().replace("ё", "е")).strip()


def contains(text, value):
    return bool(norm(value) and re.search(r"(?<!\w)" + re.escape(norm(value)) + r"(?!\w)", norm(text)))


def word_forms(word):
    """Фамилия или имя в любом падеже: в доверенности пишут «выдана Иванову Ивану»."""
    if len(word) > 4 and word.endswith(("ий", "ый", "ой")):
        return re.escape(word[:-2]) + r"(?:ий|ый|ой|ого|ому|им|ым|ом)"
    if word.endswith("й"):
        return re.escape(word[:-1]) + r"(?:й|я|ю|ем|е|и)"
    if word.endswith("ь"):
        return re.escape(word[:-1]) + r"(?:ь|я|ю|ем|е|и)"
    if len(word) > 2 and word.endswith(("а", "я")):
        return re.escape(word[:-1]) + r"(?:а|я|ы|и|е|у|ю|ой|ей)"
    return re.escape(word) + r"(?:а|у|ом|ем|ым|е|ой)?"


PATRONYMIC = r"\w{2,}(?:ич(?:а|у|ем|е)?|(?:в|ч)(?:на|ны|не|ну|ной))|\w+(?:улы|уулу|кызы|оглы)"


def person_match(text, name):
    """«yes» — это тот человек, «maybe» — совпала только часть имени, «no» — его в тексте нет."""
    words, hay = norm(name).split(), norm(text)

    def mentions(pattern, where=None):
        return list(re.finditer(r"(?<!\w)(?:" + pattern + r")(?!\w)", hay if where is None else where))

    if not words:
        return "no"
    surname = word_forms(words[0])
    if len(words) > 1:
        first, initial = word_forms(words[1]), re.escape(words[1][0])
        given = []  # отчество или второй инициал при каждом упоминании человека
        if len(words[1]) > 1:
            for pattern in (surname + " " + first + r"(?: (" + PATRONYMIC + r"))?",
                            first + r"(?: (" + PATRONYMIC + r"))? " + surname):
                given += [m[1] for m in mentions(pattern)]
        # Инициалы ищем в тексте с точками, иначе предлог после «Иванов И.» выглядит вторым инициалом.
        raw = str(text).lower().replace("ё", "е")
        # Второй инициал: слитно («И.П») или через пробел с точкой и с большой буквы («И. П.», но не «И. г.»).
        second = r"(?:([а-яa-z])(?![а-яa-z])\.?|\s+([а-яa-z])\.)?"
        given += [m[1] or (m[2] if m[2] and str(text)[m.start(2)].isupper() else None)
                  for m in mentions(surname + r"\s+" + initial + r"(?![\w])\.?" + second, raw)]
        given += [m[1] for m in mentions(initial + r"\.\s*(?:([а-яa-z])\.\s*)?" + surname, raw)]
        patronymic = words[2] if len(words) > 2 else ""
        said = [g for g in given if g and patronymic]
        if any(g == patronymic[0] if len(g) == 1 else re.fullmatch(word_forms(patronymic), g) for g in said):
            return "yes"
        if said:
            return "no"  # тёзка с другим отчеством — другой человек
        if given:
            return "yes"
    return "maybe" if mentions(surname) else "no"


def company_key(name):
    """Название без формы собственности; похожие латинские и русские буквы («EntryХ») считаем одной."""
    key = norm(name).translate(str.maketrans("авекмнорстух", "abekmhopctyx"))
    forms = [norm(f).translate(str.maketrans("авекмнорстух", "abekmhopctyx"))
             for f in ("товарищество с ограниченной ответственностью", "тоо", "ооо", "ао", "ип")]
    return " ".join(re.sub(r"(?<!\w)(?:" + "|".join(forms) + r")(?!\w)", " ", key).split())


def result(problems=(), unknown=(), facts=(), prefill=None):
    problems, unknown, facts = list(map(str, problems)), list(map(str, unknown)), list(map(str, facts))
    return {"ok": not problems, "status": "mismatch" if problems else "unverified" if unknown else "verified",
            "problems": list(problems), "unknown": list(unknown), "facts": list(facts), "prefill": prefill or {},
            "message": " · ".join([*problems, *facts, *unknown])}


def amount(value):
    n = doc_table.number(str(value or ""))
    return Decimal(str(n)) if n is not None else None


def plain(number):
    out = f"{number:f}"
    return out.rstrip("0").rstrip(".") if "." in out else out


def total(text, summary):
    value = (summary.get("totals") or {}).get("sum")
    if value is not None:
        return value
    for line in reversed((text or '').splitlines()):
        if not re.search(r'\bитого\b', line, re.I):
            continue
        numbers = [m.group(0) for m in re.finditer(
            r'(?<!\w)\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|(?<!\w)\d+(?:[.,]\d{1,2})?', line)
            if not re.match(r'\s*%', line[m.end():])]
        if numbers:
            return doc_table.number(numbers[-1])
    matches = re.findall(r"(?:итого(?:\s+к\s+оплате)?|всего\s+на\s+сумму|на\s+сумму|сумма(?:\s+доверенности)?)"
                         r"\s*[:=—-]?\s*(\d[\d \u00a0\u202f]*(?:[.,]\d{1,2})?)", text, re.I)
    if matches:
        return doc_table.number(matches[-1].strip())
    items = summary.get("items") or []
    if items and len(items) == (summary.get("totals") or {}).get("positions", len(items)):
        line_totals = []
        for item in items:
            row_total = amount(item.get("sum"))
            if row_total is None:
                price, quantity = amount(item.get("price")), amount(item.get("qty"))
                if price is None or quantity is None:
                    return None
                row_total = price * quantity
            line_totals.append(row_total)
        return doc_table.number(str(sum(line_totals)))
    return None


def split(text):
    """Части файла по заголовкам, по порядку: [(вид документа, текст)]."""
    hits = sorted((m.start(), k) for k, p in HEADERS.items()
                  for m in re.finditer(r"^[ \t|]*(?:" + p + r")", text, re.I | re.M))
    # «Международная транспортная накладная CMR» — один документ.
    hits = [(pos, k) for pos, k in hits if not (k == "waybill" and any(
        other == "cmr" and abs(start - pos) < 100 for start, other in hits))]
    return [(kind, text[pos:hits[i + 1][0] if i + 1 < len(hits) else len(text)]) for i, (pos, kind) in enumerate(hits)]


def sections(text):
    out = {}
    for kind, piece in split(text):
        out.setdefault(kind, []).append(piece)
    return {k: "\n".join(v) for k, v in out.items()}


def waybill_tables(text):
    """Каждая таблица позиций из накладных файла: в одном PDF или Word накладных бывает несколько."""
    out, number = [], None
    for kind, piece in split(text):
        if kind != "waybill":
            continue
        number = doc_table.meta(piece)["number"] or number
        for rows in doc_table.tables(piece):
            found = json.loads(doc_table.main("\n".join("| " + " | ".join(row) + " |" for row in rows))["summary"])
            if found["items"]:
                out.append({**found, "number": number, "date": None, "parties": []})
    return out


def poa(text, summary, deal, kind, model=None, today=None):
    problems, unknown, facts = [], [], []
    if not re.search(r"\bдоверенност[ьи]\b", text, re.I):
        return result(["В файле не найдена доверенность."] if text.strip() else [],
                      [] if text.strip() else ["Текст доверенности не распознан."])
    facts.append("Доверенность")
    if kind == "driver_poa":
        driver = deal.get("driverFullName") or deal.get("driverName")
        # Не принимаем только совпадение распространённого имени. Нужна фамилия/полное имя из карточки.
        if not driver:
            unknown.append("В сделке не указан водитель для сверки.")
        elif (match := person_match(text, driver)) == "no":
            problems.append(f"В доверенности не найден водитель «{driver}».")
        elif match == "maybe":
            unknown.append(f"Водитель «{driver}»: совпала только часть имени, проверьте в документе.")
        else:
            facts.append(f"Водитель: {driver}")
        invoice = deal.get("invoiceNumber")
        ref = r"сч[её]т\w*(?:\s+на\s+(?:оплату|аванс))?\s*(?:№|N)?\s*"
        if not invoice:
            unknown.append("В сделке нет номера счёта для сверки.")
        else:
            # В одной фуре несколько заказов: в доверенности на водителя должны быть номера всех их счетов,
            # в том числе перечнем («счета №1656, 1657»).
            listed = r"(?:[\w/-]+\s*(?:,|и)\s*(?:№\s*)?)*"
            missing = [n.strip() for n in str(invoice).split(",") if n.strip()
                       and not re.search(ref + listed + re.escape(n.strip()) + r"(?![\w/-])", text, re.I)]
            # Другой номер счёта — расхождение; номера не видно совсем — смотрит человек.
            if missing and re.search(r"сч[её]т\w*(?:\s+на\s+(?:оплату|аванс))?\s*(?:№|N)\s*\d", text, re.I):
                problems.append(f"Не найден счёт №{', '.join(missing)} из сделки.")
            elif missing:
                unknown.append(f"Номер счёта {', '.join(missing)} в доверенности не распознан.")
    else:
        company = deal.get("ourCompanyName") or deal.get("ourCompany")
        if not company:
            unknown.append("В сделке не указано наше юрлицо.")
        elif not contains(company_key(text), company_key(company)):
            problems.append(f"Доверенность выдана не на указанное юрлицо «{company}».")
        needed = amount(deal.get("shipmentCustomerInvoiceSum"))
        stated = total(text, summary)
        if needed is None or needed <= 0:
            unknown.append("Нет суммы счёта заказчику: сначала загрузите счёт в 6.1/1.")
        elif stated is None:
            unknown.append("Не найдена сумма доверенности.")
        elif amount(stated) < needed:
            problems.append(f"Сумма доверенности {stated} меньше суммы счёта {needed}.")
        else:
            facts.append(f"Сумма доверенности {stated}, счёт {needed}")
    until = re.search(r"(?:действител\w*|срок\s+действия)[^\n]{0,65}?\bдо\s*[«\"]?(\d{1,2})[./](\d{1,2})[./](\d{4})", text, re.I)
    if until:
        try:
            last = date(int(until[3]), int(until[2]), int(until[1]))
            due = date.fromisoformat(str(deal.get("readyDate") or "")[:10]) if deal.get("readyDate") else today or date.today()
            if last < due:
                problems.append(f"Доверенность действует до {last:%d.%m.%Y}, получение планируется {due:%d.%m.%Y}.")
            else:
                facts.append(f"Действует до {last:%d.%m.%Y}")
        except ValueError:
            unknown.append("Не разобран срок действия доверенности.")
    else:
        unknown.append("Срок действия не распознан: проверьте в документе.")
    seal = (model or {}).get("signature", "unclear")
    stamp = (model or {}).get("stamp", "unclear")
    for value, label in ((seal, "Подпись"), (stamp, "Печать")):
        if value == "no":
            problems.append(f"{label} на доверенности не найдена.")
        elif value != "yes":
            unknown.append(f"{label}: нужна ручная проверка.")
    return result(problems, unknown, facts)


def compare(invoice, specification, aliases=None):
    """Точное сопоставление позиций/размеров; неоднозначные и усечённые таблицы не объявляем совпавшими."""
    if not invoice or not specification:
        return result(unknown=["Для сверки нужны накладная и окончательная спецификация."])
    left, right = invoice.get("items") or [], specification.get("items") or []
    if not left or not right:
        return result(unknown=["Не удалось выделить таблицы позиций в обоих документах."])
    if not all(isinstance(rows, list) and all(isinstance(row, dict) for row in rows) for rows in (left, right)):
        return result(unknown=["Распознаватель вернул некорректную таблицу. Нужна ручная сверка."])
    if any((amount((s.get("totals") or {}).get("positions")) or 0) > len(s.get("items") or []) for s in (invoice, specification)):
        return result(unknown=["Таблица распознана не полностью; автоматическая сверка невозможна."])
    def grouped(items,mapping=None):
        out = {}
        for item in items:
            key = (norm(item.get("name")), norm(item.get("size")))
            key=(mapping or {}).get(key,key)
            if not key[0] or amount(item.get("qty")) is None:
                return None
            row = out.setdefault(key, {"name": item["name"], "qty": Decimal(0), "sum": Decimal(0), "sums": True})
            row["qty"] += amount(item["qty"])
            v = amount(item.get("sum"))
            row["sums"] &= v is not None
            row["sum"] += v or Decimal(0)
        return out
    actual, expected = grouped(left,aliases), grouped(right)
    if actual is None or expected is None:
        return result(unknown=["В таблице не распознаны наименование или количество."])
    problems, unknown, positions = [], [], []
    for key in sorted(expected.keys() | actual.keys()):
        before = len(problems), len(unknown)
        a, b = actual.get(key), expected.get(key)
        if not a:
            problems.append(f"Нет в накладной: {b['name']} ({b['qty']} шт).")
        elif not b:
            problems.append(f"Лишняя позиция: {a['name']} ({a['qty']} шт).")
        else:
            if a["qty"] != b["qty"]:
                problems.append(f"{a['name']}: в накладной {a['qty']}, в спецификации {b['qty']} шт.")
            if a["sums"] and b["sums"]:
                if abs(a["sum"] - b["sum"]) > Decimal("0.01"):
                    problems.append(f"{a['name']}: сумма {a['sum']}, в спецификации {b['sum']}.")
            else:
                unknown.append(f"{a['name']}: не распознана сумма позиции.")
        positions.append({"name": (a or b)["name"], "size": key[1],
                          "result": "mismatch" if len(problems) > before[0] else
                                    "unknown" if len(unknown) > before[1] else "match"})
    for source in (invoice, specification):
        unknown.extend(source.get("notes") or [])
    for key, label in (("sum", "сумма"), ("qty", "количество")):
        a = amount((invoice.get("totals") or {}).get(key))
        b = amount((specification.get("totals") or {}).get(key))
        if a is not None and b is not None and abs(a - b) > Decimal("0.01"):
            problems.append(f"Итог, {label}: накладная {a}, спецификация {b}.")
    if problems:
        shipped, ordered = (sum(row["qty"] for row in rows.values()) for rows in (actual, expected))
        more = len(problems) - 8
        paid = [amount((s.get("totals") or {}).get("sum")) for s in (invoice, specification)]
        same = shipped == ordered and None not in paid and abs(paid[0] - paid[1]) <= Decimal("0.01")
        head = (f"Количество ({shipped} шт) и итоговая сумма совпадают — расходятся только названия или размеры."
                if same else f"Всего в накладной {shipped} шт, в спецификации {ordered} шт.")
        problems = [head, *problems[:8],
                    *([f"И ещё расхождений: {more}."] if more > 0 else [])]
    report = result(problems, unknown, [f"Сверено позиций: {len(actual)} / {len(expected)}"])
    report["positions"] = positions
    # Частичная отгрузка и другое написание у завода выглядят так же, как ошибка: решает человек.
    report["soft"] = True
    return report


def extract(name, data, vision=None):
    """Локальное чтение исходного файла; сканы — только через настроенный OCR."""
    from doc_formats import readable_copy
    name, data = readable_copy(name, data)
    ext = name.rsplit(".", 1)[-1].lower()
    unread = 0  # страницы-картинки без текста внутри обычного PDF
    if ext == "pdf":
        import fitz
        with fitz.open(stream=data, filetype="pdf") as pdf:
            pages = []
            for page in pdf:
                text = page.get_text()
                unread += bool(len(text.strip()) < 20 and page.get_images())
                for table in page.find_tables().tables:
                    text += "\n" + "\n".join("| " + " | ".join(str(c or "").replace("\n", " ") for c in row) + " |" for row in table.extract())
                pages.append(text)
            text = "\n".join(pages)
        if len(text.strip()) < 200 and vision:
            text, unread = vision.ocr(name, data), 0
    elif ext == "docx":
        from docx import Document
        from docx.table import Table
        doc = Document(io.BytesIO(data))
        text = "\n".join("\n".join("| " + " | ".join(c.text for c in row.cells) + " |" for row in part.rows)
                         if isinstance(part, Table) else part.text for part in doc.iter_inner_content())
    elif ext in {"xls", "xlsx"}:
        from sales_intake import spreadsheet_rows
        text = "\n".join("| " + " | ".join(str(c) if c is not None else "" for c in row) + " |"
                         for row in spreadsheet_rows(ext, data))
    elif ext in {"png", "jpg", "jpeg", "webp"}:
        text = vision.ocr(name, data) if vision else ""
    elif ext == "txt":
        text = data.decode("utf-8-sig")
    else:
        text = ""
    return {"text": text, "summary": json.loads(doc_table.main(text, ext)["summary"]), "unread": unread}


class Reviewer:
    def __init__(self, store, files_dir, vision=None, model=None):
        from document_aliases import DocumentAliases
        self.aliases=DocumentAliases(store)
        self.store, self.files_dir, self.vision, self.model = store, Path(files_dir), vision, model
        self._positions = {}
        with store.lock:
            store.db.execute("create table if not exists delivery_read(sha text primary key, data text)")
            store.db.execute("create table if not exists delivery_report(task_id text primary key, sources text, result text)")
            store.db.commit()

    def read(self, name, data):
        digest = hashlib.sha256(data).hexdigest()
        row = self.store.db.execute("select data from delivery_read where sha=?", (digest,)).fetchone()
        if row:
            cached = json.loads(row[0])
            fresh_unknown = (datetime.now().timestamp() - cached.get("_at", 0) < 30
                             and cached.get("_model_enabled") == bool(self.model))
            if (cached.get("text", "").strip() and (not self.model or cached.get("model"))) or fresh_unknown:
                return cached
        try:
            out = extract(name, data, self.vision)
        except Exception:
            out = {"text": "", "summary": {}}
        # Переиспользуем уже выполненный разбор Dify, в том числе таблицы из старых PDF/XLS.
        if self.store.db.execute("select 1 from sqlite_master where name='doc_check'").fetchone():
            previous = self.store.db.execute("select result from doc_check where sha=?", (digest,)).fetchone()
            if previous:
                hit = json.loads(previous[0])
                if not out["text"].strip():
                    out["text"] = hit.get("text") or ""
                if not out["summary"].get("items") and (hit.get("summary") or {}).get("items"):
                    out["summary"] = hit["summary"]
        model = {}
        if self.model and name.rsplit(".", 1)[-1].lower() in {"pdf", "png", "jpg", "jpeg", "webp"}:
            try:
                model = self.model.check(name, data)
                if not isinstance(model, dict):
                    model = {}
            except Exception:
                pass
        docs = [d for d in model.get("documents", []) if isinstance(d, dict)] if isinstance(model.get("documents"), list) else []
        if not out["text"].strip() and docs:
            out = {"text": "\n".join(str(d.get("text") or "") for d in docs), "summary": {}}
        out.update(model=model, documents=docs)
        if docs:
            out["unread"] = 0  # модель смотрела на весь файл
        out["summary"] = out["summary"] or json.loads(doc_table.main(out["text"])["summary"])
        specs = [d for d in docs if d.get("type") == "specification"]
        if not out["summary"].get("items") and len(specs) == 1:
            out["summary"] = self.model_table(specs[0])
        # Неудача кэшируется лишь на 30 секунд, чтобы API и повторная серверная проверка не вызвали модель дважды.
        out.update(_at=datetime.now().timestamp(), _model_enabled=bool(self.model))
        with self.store.lock:
            self.store.db.execute("insert or replace into delivery_read values (?,?)", (digest, json.dumps(out, ensure_ascii=False)))
            self.store.db.commit()
        return out

    def batch(self, deal_id):
        """Последний загруженный комплект сканов погрузки. Копии с отметкой «подписано» комплект не заменяют."""
        docs = self.store.docs(deal_id, "factory_scans")
        docs = [d for d in docs if " (подписано)" not in d["name"]] or docs
        return [d for d in docs if d["task_id"] == docs[-1]["task_id"]] if docs else []

    def positions(self, deal_id, source="waybill"):
        """Позиции накладной или ведомости завода для карточек — из уже прочитанного, без вызова моделей."""
        docs = self.batch(deal_id)
        key = (deal_id, source, tuple(d["id"] for d in docs))
        if key in self._positions:
            return self._positions[key]
        reads = []
        for doc in docs:
            path = next((self.files_dir / deal_id).glob(f"{doc['id']}_*"), None)
            if not path:
                continue
            data = path.read_bytes()
            row = self.store.db.execute("select data from delivery_read where sha=?",
                                        (hashlib.sha256(data).hexdigest(),)).fetchone()
            try:
                reads.append(json.loads(row[0]) if row else extract(doc["name"], data))
            except Exception:
                reads.append({"text": "", "summary": {}})
        bill = None
        if reads and source == "waybill":
            bill = self.waybill(self.bundle(reads))
        elif reads and (piece := sections(self.bundle(reads).get("text") or "").get("hardware")):
            bill = json.loads(doc_table.main(piece)["summary"])
        rows = {}
        for item in (bill or {}).get("items") or []:
            name = " ".join(x for x in (str(item.get("name") or "").strip(), str(item.get("size") or "").strip()) if x)
            if name:
                rows[name] = rows.get(name, Decimal(0)) + (amount(item.get("qty")) or Decimal(0))
        out = [{"name": name, "qty": plain(qty) if qty else ""} for name, qty in rows.items()]
        if out:  # пустой результат не запоминаем: файл могут дочитать позже
            self._positions[key] = out
        return out

    def sales_review(self, read, deal_id):
        """Накладные заказчику против накладной завода. Только общее количество: названия в 1С другие."""
        shipped = sum((amount(row["qty"]) or Decimal(0) for row in self.positions(deal_id)), Decimal(0))
        if not shipped:
            return result()
        # Повтор того же файла не считаем; разные накладные с одинаковыми строками — считаем обе.
        parts = list({p["text"]: p for p in read.get("parts") or [read]}.values())
        bills = [self.waybill(p) or p.get("summary") or {} for p in parts]
        if self.unreadable(read) or not all(b.get("items") for b in bills):
            return result(unknown=["Накладные распознаны не полностью: сверьте позиции и количество сами."])
        stated = sum((amount(i.get("qty")) or Decimal(0) for b in bills for i in b["items"]), Decimal(0))
        if stated == shipped:
            return result(facts=[f"Количество совпадает с накладной завода: {plain(shipped)} шт"])
        report = result([f"В накладных {plain(stated)} шт, в накладной завода {plain(shipped)} шт."])
        report["soft"] = True  # частичная реализация возможна: решает человек
        return report

    def saved(self, deal_id, kind):
        docs = self.store.docs(deal_id, kind)
        if not docs:
            return None
        latest = self.batch(deal_id) if kind == "factory_scans" else docs[-1:]
        reads = []
        for doc in latest:
            path = next((self.files_dir / deal_id).glob(f"{doc['id']}_*"), None)
            if path:
                read = self.read(doc["name"], path.read_bytes())
                if self.store.db.execute("select 1 from sqlite_master where name='doc_read'").fetchone():
                    old = self.store.db.execute("select summary, text from doc_read where doc_id=? and status='done'", (doc["id"],)).fetchone()
                    if old:
                        if not read["text"].strip():
                            read["text"] = old[1] or ""
                        structured = json.loads(old[0] or "{}")
                        if not read["summary"].get("items") and structured.get("items"):
                            read["summary"] = structured
                reads.append(read)
        return self.bundle(reads) if kind == "factory_scans" and reads else reads[0] if reads else None

    @staticmethod
    def bundle(reads):
        return {"text": "\n\n".join(r["text"] for r in reads), "summary": {},
                "documents": [d for r in reads for d in r.get("documents", [])], "parts": reads}

    @staticmethod
    def model_table(doc):
        summary = json.loads(doc_table.main(str(doc.get("text") or ""))["summary"])
        items = doc.get("items")
        if isinstance(items, list) and items and all(isinstance(x, dict) for x in items):
            summary["items"] = items
            count = amount(doc.get("position_count"))
            summary["totals"] = {"positions": int(count) if count is not None and count >= 0 and count == int(count) else len(items)}
        if doc.get("complete") is not True:
            summary["notes"].append("Модель не подтвердила, что таблица распознана полностью.")
        summary["number"] = doc.get("number") or summary.get("number")
        summary["stated_sum"] = doc.get("sum")
        return summary

    @staticmethod
    def unreadable(read):
        """Сколько файлов набора не прочитано хотя бы частично: там может быть что угодно, в том числе накладная."""
        return sum(1 for p in read.get("parts") or [read] if not p["text"].strip() or p.get("unread"))

    @staticmethod
    def merge(bills):
        """Одна машина — часто несколько накладных (2125 и 2126): сверяем их вместе, повтор файла не считаем."""
        bills = list({json.dumps(b, sort_keys=True, ensure_ascii=False): b for b in bills}.values())
        if len(bills) < 2:
            return bills[0] if bills else None
        items = [item for bill in bills for item in bill.get("items") or []]
        totals, notes = {}, [note for bill in bills for note in bill.get("notes") or []]
        for key in ("sum", "qty", "positions"):
            values = [amount((bill.get("totals") or {}).get(key)) for bill in bills]
            if all(v is not None for v in values):
                totals[key] = int(sum(values)) if key == "positions" else str(sum(values))
        if any(not bill.get("items") for bill in bills):
            notes.append("Не во всех накладных распознана таблица позиций.")
        numbers = list(dict.fromkeys(str(b["number"]) for b in bills if b.get("number")))
        stated = [amount(b.get("stated_sum")) for b in bills]
        return {"items": items, "totals": totals, "notes": notes, "number": ", ".join(numbers),
                "stated_sum": str(sum(stated)) if all(v is not None for v in stated) else None}

    @staticmethod
    def waybill(read):
        if read.get("parts"):
            return Reviewer.merge([s for part in read["parts"] if (s := Reviewer.waybill(part)) is not None])
        candidates = []
        for doc in read.get("documents", []):
            if doc.get("type") == "waybill":
                candidates.append(Reviewer.model_table(doc))
        if candidates:
            return Reviewer.merge(candidates)
        if len(tables := waybill_tables(read.get("text") or "")) > 1:
            return Reviewer.merge(tables)
        pieces = sections(read.get("text") or "")
        piece = pieces.get("waybill")
        if piece and set(pieces) == {"waybill"} and (read.get("summary") or {}).get("items"):
            return read["summary"]
        return json.loads(doc_table.main(piece)["summary"]) if piece else None

    def file_review(self, kind, read, deal):
        text, summary = read["text"], read["summary"]
        if kind == "sales_invoices":
            return self.sales_review(read, deal.get("id"))
        if kind in {"driver_poa", "customer_poa"}:
            return poa(text, summary, deal, kind, read.get("model"))
        if kind == "factory_scans":
            found = set(sections(text)) | {d.get("type") for d in read.get("documents", [])}
            missing = [label for key, label in LABELS.items() if key not in found]
            if not text.strip():
                return result(unknown=["Погрузочный комплект не распознан."])
            bill = self.waybill(read)
            prefill = {}
            if bill:
                if bill.get("number"):
                    prefill["waybillNumber"] = bill["number"]
                value = total("", bill) or bill.get("stated_sum")
                if value is not None:
                    prefill["waybillSum"] = str(value)
            # Фото без распознавания или незнакомый заголовок — не доказательство, что документа нет.
            parts = read.get("parts") or [read]
            blind = [p for p in parts if not (set(sections(p["text"])) | {d.get("type") for d in p.get("documents", [])})
                     & set(LABELS)]
            unsure = blind and (found & set(LABELS) or any(not p["text"].strip() for p in blind))
            lacking = ["В комплекте не найдены: " + ", ".join(missing)] if missing else []
            doubts = [f"Не распознано файлов: {len(blind)}. Не вижу: {', '.join(missing)}."] if unsure and missing else []
            if not doubts and (hidden := self.unreadable(read)):
                doubts = [f"Не прочитано файлов: {hidden}. Откройте их: там может быть ещё один документ."]
            return result([] if unsure else lacking, doubts,
                          ["Распознано: " + ", ".join(v for k, v in LABELS.items() if k in found)], prefill)
        if kind == "shipment_customer_invoice":
            if not text.strip():
                return result(unknown=["Счёт заказчику не распознан."])
            if not re.search(r"сч[её]т\s*(?:на\s+оплату|№|N\s*\d)", text, re.I) or re.search(r"сч[её]т[ -]фактур", text[:300], re.I):
                return result(["Это не счёт на оплату заказчику."])
            value = total(text, summary)
            entered = amount(deal.get("shipmentCustomerInvoiceSum"))
            if value is not None and entered is not None and entered != amount(value):
                return result([f"В счёте сумма {value}, а в карточке {entered}. Исправьте сумму в карточке."])
            if summary.get("number") and deal.get("shipmentCustomerInvoiceNumber") and norm(summary["number"]) != norm(deal["shipmentCustomerInvoiceNumber"]):
                return result([f"В файле счёт №{summary['number']}, проверьте номер в карточке."])
            prefill = {"shipmentCustomerInvoiceNumber": summary["number"]} if summary.get("number") else {}
            if value is not None and amount(value) > 0:
                prefill["shipmentCustomerInvoiceSum"] = str(value)
            billed = amount(value) if value is not None else entered
            agreed = amount(deal.get("customerContractSum"))
            if billed is not None and agreed is not None and billed != agreed:
                # Частичная отгрузка — норма, поэтому не запрет: человек подтверждает галочками.
                report = result([f"Сумма счёта {billed} не равна сумме договора {agreed}. "
                                 "Если это частичная отгрузка, проверьте цены."], prefill=prefill)
                report["soft"] = True
                return report
            return result(unknown=[] if value is not None else ["Сумма счёта не распознана: впишите её в карточку."],
                          facts=[f"Счёт заказчику: {value}" if value is not None else "Счёт на оплату"], prefill=prefill)
        return result()

    def comparison(self, deal_id):
        loaded = self.saved(deal_id, "factory_scans")
        spec = self.saved(deal_id, "spec_final")
        report = compare(self.waybill(loaded) if loaded else None, spec["summary"] if spec else None,self.aliases.mappings(deal_id))
        if loaded and (hidden := self.unreadable(loaded)):
            note = f"Не прочитано файлов погрузки: {hidden}. В них может быть ещё одна накладная."
            report = {**report, **result(report["problems"], [*report["unknown"], note], report["facts"])}
        return report

    def sources(self, deal_id):
        return json.dumps({'docs':[d['id'] for d in self.store.docs(deal_id) if d['kind'] in {'factory_scans','spec_final'}],
                           'aliases':self.aliases.rows(deal_id)},ensure_ascii=False)

    def review_task(self, task_id, deal_id):
        sources = self.sources(deal_id)
        report = self.comparison(deal_id)
        if sources != self.sources(deal_id):
            raise ValueError("Документы изменились во время сверки. Проверьте новые версии ещё раз.")
        with self.store.lock:
            self.store.db.execute("insert or replace into delivery_report values (?,?,?)",
                                  (task_id, sources, json.dumps(report, ensure_ascii=False)))
            self.store.db.commit()
        return report

    def task_report(self, task_id, deal_id):
        row = self.store.db.execute("select sources, result from delivery_report where task_id=?", (task_id,)).fetchone()
        return json.loads(row[1]) if row and row[0] == self.sources(deal_id) else None

    def validate(self, step, opt, deal, files, checks, task_id=None):
        if opt.get("keep") or opt.get("then") or opt.get("reason"):
            return {}
        from engine import checks_of, upload_kinds
        reports, prefill = [], {}
        kinds = upload_kinds(opt)
        bundles = {kind: [] for kind in BUNDLED}
        for file in files:
            name, data = file[:2]
            kind = (file[2] if len(file) > 2 else "") or (kinds[0] if len(kinds) == 1 else "")
            if kind in SLOTS:
                read = self.read(name, data)
                if kind in BUNDLED:
                    bundles[kind].append(read)
                    continue
                reviewed = self.file_review(kind, read, deal)
                reports.append(reviewed)
                prefill.update(reviewed["prefill"])
        for kind, reads in bundles.items():
            if reads:
                reviewed = self.file_review(kind, self.bundle(reads), deal)
                reports.append(reviewed)
                prefill.update(reviewed["prefill"])
        if step.get("document_review") == "invoice_spec":
            if task_id and self.task_report(task_id, deal["id"]) is None:
                raise ValueError("Сначала нажмите «Проверить документы» и изучите результат сверки актуальных файлов.")
            reports.append(self.comparison(deal["id"]))
        needed = checks_of(step, deal)
        for report in reports:
            if report["problems"] and not report.get("soft"):
                raise ValueError(" ".join(report["problems"]))
            doubts = report["unknown"] + (report["problems"] if report.get("soft") else [])
            # Без галочек в карточке (правка Юсупа) сомнения не запирают задачу: их видно в отчёте проверки.
            if doubts and needed and any(c not in checks for c in needed):
                raise ValueError(" ".join(doubts) + " " + MANUAL)
            report["confirmation"] = "manual" if doubts else "automatic"
        return {"prefill": prefill, "reports": reports}

def contract_values(text):
    number = re.search(r"договор[^\n№]{0,60}№\s*([\w/-][\w./-]{0,40}[\w/]|\d+)", text[:800], re.I)
    match = re.search(r"(?:сумма|стоимость|цена)\s+(?:настоящего\s+)?договора[^\d\n]{0,40}(\d[\d \u00a0]*(?:[.,]\d{1,2})?)", text, re.I)
    price = re.search(r"цена\s+(?:за\s+)?(?:одн[а-я]*\s+)?(?:двер[а-я]*|единиц[а-я]*)[^\d\n]{0,20}(\d[\d \u00a0]*(?:[.,]\d{1,2})?)", text, re.I)
    return {k: v for k, v in {
        "customerContractSum": str(doc_table.number(match[1].strip())) if match else "",
        "customerContractPrice": str(doc_table.number(price[1].strip())) if price else "",
        "customerContractNumber": number[1] if number else "",
    }.items() if v and v != "None"}
