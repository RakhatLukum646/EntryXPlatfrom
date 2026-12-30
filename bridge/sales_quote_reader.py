"""Extract and reconcile priced factory rows without changing other document readers."""
import io
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import doc_table


FACTORY_ALIASES = {'гладиум': 'гладиумсервис'}


def customer_position_name(name):
    """Remove the legacy worksheet suffix from saved calculation rows."""
    return re.sub(r'\s+·\s+(?:просч[её]т|блок\s*\d+|паркинг)\s*$', '', name, flags=re.I)


def normalize_factory(name):
    return re.sub(r'[^\w]|_', '', re.sub(r'\b(?:ооо|тоо)\b', '', name.casefold()))


def factory_key(name):
    key = normalize_factory(name)
    return FACTORY_ALIASES.get(key, key)


def factory_names(name):
    key = factory_key(name)
    return [key, *(alias for alias, canonical in FACTORY_ALIASES.items() if canonical == key)]


def decimal(value):
    clean = re.sub(r'[\s₸₽$€]|\b(?:руб|тенге|тг|kzt|rub|usd|eur|cny)\b\.?', '', str(value or ''), flags=re.I)
    try:
        result = Decimal(clean.replace(',', '.'))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def header_of(row):
    name = doc_table.find(row, re.compile(doc_table.NAME.pattern + r'|технические двери|помещение', re.I))
    qty = doc_table.find(row, doc_table.QTY)
    price = doc_table.find(row, doc_table.PRICE)
    amount = doc_table.find(row, doc_table.SUM, price if price is not None else -1)
    if None in (name, qty, price, amount):
        return None
    return name, qty, price, amount


TOTAL = re.compile(r'^\s*(?:итого\b|всего(?:\s+к\s+оплате)?\b|к\s+оплате\b)', re.I)
MONEY = re.compile(r'(?<!\w)\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|(?<!\w)\d+(?:[.,]\d{1,2})?')


def align_continuation(rows, header):
    """A continuation table can gain a leading column from the PDF extractor."""
    indices, headings = header
    if any(header_of(row) for row in rows):
        return header
    count = max((len(row) for row in rows), default=0)
    shifts = range(max(0, count - len(headings)) + 1)
    def score(shift):
        name, qty, price, amount = (index + shift for index in indices)
        matches = 0
        for row in rows:
            if len(row) <= amount or not row[name] or decimal(row[name]) is not None:
                continue
            q, unit, subtotal = map(decimal, (row[qty], row[price], row[amount]))
            if q and q > 0 and q == int(q) and unit and subtotal and abs(q * unit - subtotal) <= Decimal('.02'):
                matches += 1
        return matches
    scores = {shift: score(shift) for shift in shifts}
    best = max(scores, key=scores.get)
    if best and scores[best] > scores[0] and list(scores.values()).count(scores[best]) == 1:
        return tuple(index + best for index in indices), [''] * best + headings
    return header


def read_rows(rows, *, blank_footer=False, header=None):
    rows = [[re.sub(r'\s+', ' ', str(cell or '')).strip() for cell in source] for source in rows]
    if header and rows:
        header = align_continuation(rows, header)
    positions, totals = [], []
    incomplete = False
    for row in rows:
        if (candidate := header_of(row)) is not None:
            header = candidate, row
            continue
        if header is None:
            continue
        (name, qty, price, amount), headings = header
        get = lambda i: row[i] if i is not None and i < len(row) else ''
        quantity, unit, stated = map(lambda i: decimal(get(i)), (qty, price, amount))
        label = get(name)
        room = doc_table.find(headings, re.compile('помещение', re.I))
        if any(TOTAL.match(c) for c in row[:amount + 1]) or (
            blank_footer and not label and quantity is None and unit is None and stated is not None
        ):
            if stated is not None:
                totals.append(stated)
            continue
        if quantity is None or quantity <= 0:
            if label and (unit is not None or stated is not None):
                incomplete = True
            continue
        if not label and get(room):
            label = headings[name]
        if not label or quantity != quantity.to_integral_value() or (unit is None and stated is None):
            incomplete = True
            continue
        unit = unit if unit is not None else stated / quantity
        subtotal = (unit * quantity).quantize(Decimal('.01'))
        if stated is not None and abs(stated - subtotal) > Decimal('.02'):
            incomplete = True
        width = doc_table.find(headings, doc_table.WIDTH)
        height = doc_table.find(headings, doc_table.HEIGHT)
        size = get(doc_table.find(headings, doc_table.SIZE)) or '×'.join(filter(None, (get(width), get(height))))
        title = ' · '.join(dict.fromkeys(x for x in (label, get(room), size) if x))
        positions.append(({'name': title, 'quantity': int(quantity), 'factory_price': str(unit)},
                          stated if stated is not None else subtotal))
    return positions, totals, incomplete, header


def printed_total(text):
    for line in reversed(text.splitlines()):
        if not TOTAL.match(line):
            continue
        if re.match(r'\s*(?:всего|итого)\s+(?:наименован\w*|позиц\w*|шт\b)', line, re.I):
            amount_part = re.search(r'\bна сумму\b(.*)', line, re.I)
            if not amount_part:
                continue
            line = amount_part[1]
        matches = [m for m in MONEY.finditer(line) if not re.match(r'\s*%', line[m.end():])]
        if matches:
            return decimal(matches[-1][0])
    return None


CURRENCY = {
    'KZT': r'\bkzt\b|тенге|₸|\bтг\b', 'RUB': r'\brub\b|рубл|\bруб\b|₽',
    'USD': r'\busd\b|доллар|\$', 'EUR': r'\beur\b|евро|€', 'CNY': r'\bcny\b|юан|¥',
}


def metadata(text):
    supplier = re.search(
        r'(?im)^[ \t]*(?:\|[ \t]*)?(?:поставщик|продавец|изготовитель)(?:[ \t]*\([^\n)]+\))?'
        r'(?:[ \t]*[:—-][ \t]*(?:\|[ \t]*|\n[ \t]*)?|[ \t]*\|[ \t]*|[ \t]*\n[ \t]*)([^\n|]+)', text)
    if supplier:
        name = re.split(r',\s*(?:инн|бин|кпп|адрес|\d{5,})\b', supplier[1], maxsplit=1, flags=re.I)[0].strip()
    else:
        name = ''
    found = [code for code, pattern in CURRENCY.items() if re.search(pattern, text, re.I)]
    return {'supplier': name[:200], 'currency': found[0] if len(found) == 1 else None}


def structured_quote(name, data, text):
    """Require verifiable totals for factory documents. Keep the reader isolated from SpecFlow."""
    suffix = Path(name).suffix.casefold()
    groups, labels = [], []
    if suffix == '.xlsx':
        from openpyxl import load_workbook
        from doc_formats import readable_copy
        wb = load_workbook(io.BytesIO(readable_copy(name, data)[1]), read_only=True, data_only=True)
        try:
            for sheet in wb:
                groups.append(list(sheet.iter_rows(values_only=True)))
                labels.append(sheet.title)
        finally:
            wb.close()
    elif suffix == '.docx':
        from docx import Document
        groups = [[[cell.text for cell in row.cells] for row in table.rows]
                  for table in Document(io.BytesIO(data)).tables]
    else:
        groups = doc_table.tables(text)
    entries, per_sheet, footer = [], [], []
    header, incomplete = None, False
    for index, rows in enumerate(groups):
        parsed, totals, bad, header = read_rows(
            rows, blank_footer=suffix == '.xlsx', header=None if suffix == '.xlsx' else header)
        if index < len(labels):
            for position, _ in parsed:
                position['source_sheet'] = labels[index]
        entries.extend(parsed)
        incomplete |= bad
        per_sheet.append((sum((amount for _, amount in parsed), Decimal(0)), totals[-1] if totals else None, bool(parsed)))
        footer.extend(totals)
    amount = sum((value for _, value in entries), Decimal(0))
    if suffix == '.xlsx':
        expected = sum((closing for _, closing, _ in per_sheet if closing is not None), Decimal(0))
        incomplete |= any(closing is None or abs(net - closing) > Decimal('.02')
                          for net, closing, has_rows in per_sheet if has_rows or closing is not None)
        incomplete |= any(not has_rows and closing is None and any(header_of([str(c or '') for c in row]) for row in rows)
                          for rows, (_, closing, has_rows) in zip(groups, per_sheet))
    else:
        expected = printed_total(text)
        if expected is None and footer:
            expected = footer[-1]
    declared_count = re.search(r'всего\s+наименовани[йя]\s*[:—-]?\s*(\d+)', text, re.I)
    if declared_count and int(declared_count[1]) != len(entries):
        incomplete = True
    if not entries or incomplete or expected is None or abs(expected - amount) > Decimal('.02'):
        count = f'{len(entries)} из {declared_count[1]} поз.' if declared_count else f'{len(entries)} поз.'
        kind = suffix.lstrip('.')
        if not entries:
            other = 'введите сумму и количество вручную' + (
                '' if suffix == '.xlsx' else ' или пересохраните файл в .xlsx')
            raise ValueError(f'Из файла .{kind} не прочитано ни одной позиции. Цена не попадёт в калькулятор. '
                             f'Совет: {other}.')
        stated = str(expected) if expected is not None else 'не найден'
        raise ValueError(f'В файле итог {stated}, по строкам {amount} ({count}). Расчёт может быть занижен. '
                         'Совет: проверьте последние страницы файла или введите сумму и количество вручную.')
    return {'positions': [position for position, _ in entries], 'price': str(expected),
            'quantity': sum(p['quantity'] for p, _ in entries), **metadata(text)}


def quote_ocr(name, data, vision):
    if not vision:
        raise ValueError('Снимок не распознан: OCR на сервере выключен. Цена не попадёт в калькулятор. '
                         'Совет: введите сумму и количество вручную.')
    if Path(name).suffix.casefold() in {'.heic', '.heif'}:
        from PIL import Image
        from pillow_heif import register_heif_opener
        register_heif_opener()
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > 35_000_000 or image.n_frames != 1:
                raise ValueError('Загрузите один снимок размером до 35 мегапикселей.')
            image.thumbnail((3200, 3200))
            jpeg = io.BytesIO()
            image.convert('RGB').save(jpeg, format='JPEG', quality=90)
        name, data = 'quote.jpg', jpeg.getvalue()
    text = vision.ocr(name, data, layout=True)
    if re.search(r'распознаны первые \d+ страниц из', text):
        raise ValueError('OCR прочитал не все страницы. Попросите у завода текстовый PDF или Excel.')
    return text
