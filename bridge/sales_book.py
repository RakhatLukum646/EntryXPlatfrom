"""Persistent sales offers, calculation versions, confirmations and contract register."""
import io
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4


D = Decimal


def quote_facts(read):
    """Only explicit factory terms and complete priced rows are safe to prefill."""
    text = read.get('text') or ''
    lead = re.search(r'(?:срок\s+(?:изготовления|производства)|изготовление)[^\d\n]{0,35}(\d{1,3})\s*(?:(календарн\w*|рабоч\w*)\s+)?(?:дн|день)', text, re.I)
    explicit_date = re.search(r'\b(?:изготовить|изготовление|готовность|срок изготовления)\s*(?:[:—-]\s*)?до\s+'
                              r'(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})', text, re.I)
    lead_date = None
    if explicit_date:
        try:
            value = explicit_date[1]
            lead_date = (datetime.fromisoformat(value) if '-' in value else datetime.strptime(value, '%d.%m.%Y')).date().isoformat()
        except ValueError:
            pass  # An invalid date is left for the user to fill in.
    terms = re.search(r'(?:условия\s+оплаты|порядок\s+оплаты|оплата)\s*[:—-]\s*([^\n|]{4,200})', text, re.I)
    payment = terms.group(1).strip(' .;') if terms else ''
    prepayment = re.search(r'\b(?:предоплата|аванс)\s*(?:в размере|составляет)?\s*[:—-]?\s*'
                           r'(\d{1,3}(?:[.,]\d+)?)\s*%', payment or text, re.I)
    percent = float(prepayment[1].replace(',', '.')) if prepayment else None
    if percent is None and re.search(r'\b(?:без\s+(?:аванса|предоплаты)|постоплата)\b', payment or text, re.I):
        percent = 0
    items = (read.get('summary') or {}).get('items') or []
    positions = []
    for item in items:
        qty, price = item.get('qty'), item.get('price')
        if price is None and qty and item.get('sum') is not None:
            price = D(str(item['sum'])) / D(str(qty))
        if not item.get('name') or not qty or D(str(qty)) != D(str(qty)).to_integral_value() or price is None:
            positions = []
            break
        positions.append({'name': item['name'], 'quantity': int(qty), 'factory_price': str(price)})
    return {'file_lead_days': int(lead.group(1)) if lead else None,
            'file_lead_kind': 'business' if lead and (lead.group(2) or '').lower().startswith('рабоч') else 'calendar',
            'file_lead_date': lead_date, 'file_terms': payment,
            'file_prepayment_percent': percent if percent is not None and percent <= 100 else None,
            'positions': positions}


def number(value, name='Число', minimum=0):
    try:
        result = D(str(value).replace(' ', '').replace(',', '.'))
        if not result.is_finite() or result < minimum or result > D('1000000000000'):
            raise ValueError()
        return result
    except Exception:
        raise ValueError(f'{name}: укажите число от {minimum} до 1 000 000 000 000.') from None


def money(value):
    return str(value.quantize(D('.01'), rounding=ROUND_HALF_UP))


def check_factory_positions(quote, rows):
    """The first calculation after a factory switch must start from that factory's rows."""
    source = quote.get('positions') or []
    if not source:
        raise ValueError('В новом просчёте нет распознанных позиций и цен. Попросите Юлию обновить просчёт.')

    def position(row, currency):
        return (str(row.get('name') or '').strip(), row.get('source_sheet') or '',
                number(row.get('quantity'), 'Количество', 1),
                number(row.get('factory_price'), 'Цена завода', D('.01')), currency)

    if Counter(position(row, row.get('currency')) for row in rows) != Counter(
        position(row, quote.get('currency') or 'KZT') for row in source
    ):
        raise ValueError('Позиции или цены относятся к другому расчёту. Загрузите позиции выбранного завода заново.')


def kzt(value):
    amount = D(str(value)).quantize(D('.01'), rounding=ROUND_HALF_UP)
    formatted = f'{amount:,.2f}'.replace(',', ' ').replace('.', ',')
    return (formatted[:-3] if formatted.endswith(',00') else formatted) + ' ₸'


COMMON_COSTS = ('rate', 'markup', 'delivery_mode', 'delivery', 'installation', 'other', 'commission')


def calculate(rows, common=None):
    if not 1 <= len(rows) <= 100:
        raise ValueError('В калькуляторе должно быть от 1 до 100 позиций.')
    if common:
        total_quantity = sum(number(row.get('quantity'), 'Количество', 1) for row in rows)
        defaults = dict(common)
        if defaults.get('delivery_mode') == 'total':
            defaults['delivery'] = str(number(defaults.get('delivery', 0), 'Доставка') / total_quantity)
            defaults['delivery_mode'] = 'unit'
        effective = []
        for row in rows:
            manual = row.get('manual') or []
            if not isinstance(manual, list) or any(field not in COMMON_COSTS for field in manual):
                raise ValueError('Некорректные ручные настройки позиции.')
            effective.append({**row, **{key: defaults[key] for key in COMMON_COSTS
                                      if key in defaults and key not in manual}})
        rows = effective
    out = []
    vat = number(os.getenv('SALES_VAT_PERCENT', '16'), 'НДС') / 100
    for row in rows:
        kind, currency = row.get('kind'), row.get('currency')
        if kind not in ('apartment', 'interior', 'technical', 'lock') or currency not in ('KZT', 'RUB', 'EUR', 'USD', 'CNY'):
            raise ValueError('Выберите товар и валюту из списка.')
        name = str(row.get('name') or '').strip()
        if not name or len(name) > 300:
            raise ValueError('Укажите название позиции, до 300 символов.')
        qty = number(row.get('quantity'), 'Количество', 1)
        if qty != qty.to_integral_value():
            raise ValueError('Количество должно быть целым.')
        price = number(row.get('factory_price'), 'Цена завода', D('.01'))
        rate = D(1) if currency == 'KZT' else number(row.get('rate'), 'Курс', D('.000001'))
        delivery_mode = row.get('delivery_mode') or 'unit'
        if delivery_mode not in ('unit', 'total', 'unknown'):
            raise ValueError('Выберите способ учёта доставки.')
        delivery = D(0) if delivery_mode == 'unknown' else number(row.get('delivery', 0), 'Доставка')
        if delivery_mode == 'total':
            delivery /= qty
        installation, other, commission, markup = [number(row.get(k, 0), k) for k in ('installation', 'other', 'commission', 'markup')]
        duty_rate = number(os.getenv('SALES_LOCK_DUTY_PERCENT' if kind == 'lock' else 'SALES_TECH_DUTY_PERCENT' if kind == 'technical' else 'SALES_DOOR_DUTY_PERCENT', '7' if kind == 'lock' else '0' if kind == 'technical' else '6')) / 100
        cost = price * rate
        duty = (cost + delivery) * duty_rate if currency in ('USD', 'CNY') else D(0)
        if row.get('duty_override') not in (None, ''):
            duty = number(row['duty_override'], 'Растаможка')
        tax = (cost + delivery + duty if currency in ('USD', 'CNY', 'EUR') else cost) * vat
        unit = ((cost + tax + delivery + duty + installation + other) * (1 + markup / 100)).quantize(
            D('1'), rounding=ROUND_HALF_UP)
        if not unit:
            raise ValueError('Цена за штуку после округления должна быть не меньше 1 ₸.')
        contract = unit * qty
        if row.get('sez') not in (True, False):
            raise ValueError('Укажите, относится ли объект к СЭЗ.')
        revenue = contract if row['sez'] else contract / (1 + vat)
        total_cost = (cost + delivery + duty + installation + other + commission) * qty
        profit = revenue - total_cost
        profit_after_vat = profit - tax * qty if row['sez'] else profit
        margin = profit * 100 / revenue
        threshold = number(os.getenv('SALES_LOCK_MARGIN_PERCENT' if kind == 'lock' else 'SALES_DOOR_MARGIN_PERCENT', '20' if kind == 'lock' else '10'))
        out.append({'input': {**row, 'rate': str(rate)}, 'name': name, 'quantity': str(qty),
                    'delivery_unknown': delivery_mode == 'unknown', 'delivery_per_unit': money(delivery),
                    **{k: money(v) for k, v in {'factory_kzt': cost, 'duty': duty, 'vat': tax, 'unit_price': unit,
                                               'contract': contract, 'revenue': revenue, 'cost': total_cost,
                                               'profit': profit, 'profit_after_vat': profit_after_vat,
                                               'profit_unit': profit / qty, 'margin': margin}.items()},
                    'threshold': str(threshold), 'needs_approval': margin < threshold})
    sums = {key: sum(D(r[key]) for r in out) for key in ('contract', 'revenue', 'cost', 'profit', 'profit_after_vat')}
    return {'rows': out, 'delivery_warning': any(r['delivery_unknown'] or D(r['delivery_per_unit']) == 0 for r in out),
            **{k: money(v) for k, v in sums.items()},
            'margin': money(sums['profit'] * 100 / sums['revenue']),
            'needs_approval': any(r['needs_approval'] for r in out), 'vat_percent': str(vat * 100)}


class SalesBook:
    def __init__(self, engine):
        self.engine, self.store, self.crm = engine, engine.store, engine.crm
        with self.store.lock:
            self.store.db.execute('CREATE TABLE IF NOT EXISTS sales_record(id TEXT PRIMARY KEY,deal_id TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL)')
            self.store.db.execute('CREATE INDEX IF NOT EXISTS sales_record_deal ON sales_record(deal_id,kind)')
            self.store.db.execute('''CREATE TABLE IF NOT EXISTS sales_calculation_draft(
                deal_id TEXT PRIMARY KEY, revision TEXT NOT NULL, base_version TEXT,
                body TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL)''')
            self.store.db.commit()

    def records(self, deal_id, kind):
        return [dict(json.loads(body), id=key, actor=actor, at=at) for key, body, actor, at in self.store.db.execute(
            'SELECT id,body,actor,at FROM sales_record WHERE deal_id=? AND kind=? ORDER BY rowid', (deal_id, kind))]

    def add(self, deal_id, kind, body, actor=None):
        from core_context import identity
        identifier, at = str(uuid4()), datetime.now(timezone.utc).isoformat()
        actor = actor or identity.get() or 'admin'
        with self.store.lock:
            self.store.db.execute('INSERT INTO sales_record VALUES(?,?,?,?,?,?)', (identifier, deal_id, kind, json.dumps(body, ensure_ascii=False), actor, at))
            self.store.db.commit()
        return {**body, 'id': identifier, 'actor': actor, 'at': at}

    def latest(self, deal_id, kind):
        return next(iter(reversed(self.records(deal_id, kind))), None)

    def read(self, name, data):
        from delivery_docs import extract
        reviewer = self.engine.document_reviewer
        result = reviewer.read(name, data) if reviewer else extract(name, data)
        if not str(result.get('text') or '').strip() or result.get('unread'):
            suffix = name.rsplit('.', 1)[-1].lower()
            advice = ('переснимите документ ровно и целиком' if suffix in ('jpg', 'jpeg', 'png', 'webp', 'heic', 'heif')
                      else 'загрузите текстовый PDF' if suffix in ('doc', 'docx', 'xls', 'xlsx') else
                      'загрузите Word, Excel или текстовый PDF')
            raise ValueError(f'Не удалось прочитать весь документ «{name}». Его содержимое не проверено. '
                             f'Совет: {advice}.')
        return result

    def verify(self, kind, name, data, deal, total=None):
        from doc_check import classify
        from delivery_docs import total as read_total
        try:
            read = self.read(name, data)
        except ValueError:
            if kind == 'sales_tz' and name.lower().endswith(('.xls', '.xlsx')):
                raise ValueError('Не удалось прочитать ТЗ из Excel. Проверьте, открывается ли файл и защищён ли он паролем.') from None
            raise
        text = read['text']; lower = text.lower().replace('ё', 'е')
        if kind in ('sales_contract_draft', 'contract', 'sales_our_signed'):
            good = classify(text, read.get('summary') or {}) == 'contract'
        elif kind in ('sales_spec_draft', 'spec', 'sales_factory_spec'):
            good = classify(text, read.get('summary') or {}) == 'spec'
        else:
            words = {'sales_tz': r'техническ\w*\s+задан|требован\w*\s+заказчика|\bтз\b',
                     'sales_factory_quotes': r'коммерческ\w*\s+предложен|просч[её]т|расч[её]т|спецификац|сч[её]т\s+на\s+оплату',
                     'sales_offer': r'коммерческ\w*\s+предложен|\bкп\b', 'sales_calc': r'калькуляц|себестоимост'}
            good = bool(re.search(words.get(kind, r'(?!)'), lower))
            if kind == 'sales_tz' and not good:  # ТЗ бывает простой таблицей без слова «ТЗ»
                from sales_intake import question_for
                good = question_for(text) is None
        if not good:
            expected = {
                'sales_factory_quotes': 'Это не просчёт завода',
                'sales_contract_draft': 'Это не договор',
                'sales_spec_draft': 'Это не спецификация',
                'sales_offer': 'Это не коммерческое предложение',
            }.get(kind, 'Документ не подходит для этого шага')
            if kind == 'sales_tz':
                raise ValueError(f'Документ не подходит для этого шага: «{name}». Это ТЗ заказчика? '
                                 'Если нет, в просчёт попадут чужие данные. Совет: выберите файл ТЗ или продолжите без проверки.')
            raise ValueError(f'{expected}: «{name}». Выберите нужный документ.')
        amount = read_total(text, read.get('summary') or {})
        if kind in ('sales_contract_draft', 'contract', 'sales_our_signed'):
            from delivery_docs import contract_values
            amount = contract_values(text).get('customerContractSum') or amount
        if total is not None and (amount is None or abs(D(str(amount)) - D(str(total))) > D('.02')):
            actual = kzt(amount) if amount is not None else 'сумма не распознана'
            difference = f' Разница {kzt(abs(D(str(amount)) - D(str(total))))}.' if amount is not None else ''
            raise ValueError(f'В файле «{name}»: {actual}. В расчёте: {kzt(total)}.{difference}')
        if kind in ('contract', 'spec', 'sales_our_signed'):
            from core_context import SignatureReview, signature_reviewed
            if signature_reviewed.get():
                return read, amount
            checker = getattr(self.engine, 'sales_checker', None)
            if not checker or not checker.seal_client:
                raise SignatureReview('Проверка подписей не подключена.')
            from doc_check import sha
            state = checker.start_seal(name, data, True)
            state = checker.seal(sha(data))
            if state.get('status') != 'done':
                raise SignatureReview('Не удалось автоматически подтвердить подписи.')
            raw = self.store.db.execute('SELECT result FROM doc_seal WHERE sha=?', (sha(data),)).fetchone()
            sig = json.loads(raw[0]) if raw and raw[0] else {}
            # Checker exposes `ok` for both signatures. A sole company signature is checked separately below.
            if kind == 'sales_our_signed':
                if not (sig.get('supplier_signature') == 'yes' or state.get('ok')):
                    raise SignatureReview('Не подтверждена подпись нашей стороны в договоре.')
            elif not all(sig.get(k) == 'yes' for k in ('customer_signature', 'supplier_signature')):
                missing = ', '.join(label for k,label in [('supplier_signature','поставщика'),('customer_signature','заказчика')] if sig.get(k)!='yes')
                raise SignatureReview(f'В файле «{name}» не подтверждены подписи: {missing}.')
        return read, amount

    def verify_factory_spec(self, deal, read, amount):
        """Tie the factory specification to the selected quote before P4 advances."""
        quote = self.selection(deal['id'])
        if not quote or quote.get('status') != 'received':
            raise ValueError('Сначала выберите полученный просчёт завода.')
        text = read['text']
        selected = quote['factory'].strip()
        known = {q['factory'].strip() for q in self.quotes(deal['id']) if q.get('factory')}
        named = {name for name in known if re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text, re.I)}
        explicit = re.search(r'(?im)^\s*(?:завод(?:-изготовитель)?|изготовитель|поставщик)\s*[:—-]?\s*([^\n,;]{2,100})', text)
        if not explicit:
            explicit = re.search(r'(?im)^\s*спецификаци\w*\s+завода\s+([^\n.,;]{2,100})', text)
        if named - {selected}:
            other = sorted(named - {selected})[0]
            raise ValueError(f'Спецификация завода {other}, а выбран {selected}. Загрузите спецификацию выбранного завода.')
        if explicit and selected.casefold() not in explicit.group(1).casefold():
            other = explicit.group(1).strip(' .«»"')
            raise ValueError(f'Спецификация завода {other}, а выбран {selected}. Загрузите спецификацию выбранного завода.')
        if selected not in named and not explicit:
            raise ValueError(f'В спецификации не найден завод {selected}. Загрузите файл с названием выбранного завода.')
        if amount is None:
            raise ValueError('Не удалось прочитать сумму спецификации завода. Проверьте файл и загрузите его снова.')
        expected = quote.get('price')
        if expected is None:
            raise ValueError('В выбранном просчёте не найдена сумма. Обновите просчёт завода.')
        total_line = next((line for line in reversed(text.splitlines()) if re.search(r'итого|всего|сумма', line, re.I)), '')
        currency = next((code for code, pattern in (
            ('USD', r'\bUSD\b|доллар|\$'), ('EUR', r'\bEUR\b|евро|€'),
            ('RUB', r'\bRUB\b|рубл|₽'), ('CNY', r'\bCNY\b|юан|¥'),
            ('KZT', r'\bKZT\b|тенге|₸|\bтг\b')) if re.search(pattern, total_line, re.I)), None)
        quote_currency = quote.get('currency')
        if quote_currency and (currency and currency != quote_currency or not currency and quote_currency != 'KZT'):
            raise ValueError(f'В спецификации валюта {currency or "не указана"}, в выбранном просчёте {quote_currency}. Исправьте расхождение.')
        if abs(D(str(amount)) - D(str(expected))) > D('.02'):
            shown = lambda value: kzt(value) if quote_currency in (None, 'KZT') else f'{money(D(str(value)))} {quote_currency}'
            raise ValueError(f'Сумма спецификации {shown(amount)} ≠ выбранный просчёт {shown(expected)} ({selected}).')
        summary = read.get('summary') or {}
        items = summary.get('items') or []
        quantities = [D(str(item['qty'])) for item in items if item.get('qty') is not None]
        if not quantities:
            quantities = [D(x.replace(' ', '')) for x in re.findall(r'(?<!\d)(\d[\d ]*)\s*шт\.?\b', text, re.I)]
        quantity = sum(quantities) if len(quantities) == 1 or items else None
        expected_quantity = sum(D(str(p['quantity'])) for p in quote.get('positions') or [] if p.get('quantity'))
        if not expected_quantity and deal.get('doorsCount'):
            expected_quantity = D(str(deal['doorsCount']))
        if quantity is not None and expected_quantity and quantity != expected_quantity:
            raise ValueError(f'В спецификации {quantity} шт., в выбранном просчёте {expected_quantity} шт. Исправьте расхождение.')

    def quotes(self, deal_id):
        latest = {}
        for r in self.records(deal_id, 'quote'):
            latest[r['quote_id']] = r
        return list(latest.values())

    def quote(self, deal_id, identifier):
        return next((q for q in self.quotes(deal_id) if q['quote_id'] == identifier), None)

    def quote_history(self, deal_id):
        return [q for q in self.records(deal_id, 'quote') if q.get('status') == 'received']

    def discount_summary(self, deal_id):
        from engine import money

        by_factory = {}
        for quote in self.quote_history(deal_id):
            by_factory.setdefault(quote['quote_id'], []).append(quote)
        rows = []
        for versions in by_factory.values():
            if len(versions) < 2:
                continue
            previous, current = versions[-2:]
            currency = current.get('currency')
            if not currency or not previous.get('currency'):
                continue
            if previous['currency'] != currency:
                rows.append({'label': f"Просчёт · {current['factory']}",
                             'value': f"Валюта изменилась: {previous['currency']} → {currency}", 'link': False})
                continue
            if not previous.get('price') or not current.get('price') or D(previous['price']) <= 0:
                continue
            base, price = D(previous['price']), D(current['price'])
            percent = (price / base - 1) * 100
            label = 'Скидка завода' if percent < 0 else 'Цена завода'
            change = f'{percent:+.2f}'.rstrip('0').rstrip('.').replace('-', '−').replace('.', ',') if percent else '0'
            value = f"{change}% ({money(base)} → {money(price)} {currency})"
            rows.append({'label': f"{label} · {current['factory']}",
                         'value': value, 'link': False})
        return rows

    def discount_history(self, deal_id):
        result = []
        for event in self.records(deal_id, 'discount_response'):
            if event.get('status') != 'declined':
                continue
            if not event.get('quote_id'):
                row = self.store.task_row(event['task_id'])
                request = (json.loads(row[7]).get('discount_request') or {}) if row and row[7] else {}
                event.update(quote_id=request.get('quote_id'), percent=request.get('percent'))
            if event.get('quote_id'):
                result.append({key: event.get(key) for key in ('quote_id', 'percent', 'comment', 'at')})
        return result

    def selection(self, deal_id):
        selected = self.latest(deal_id, 'selection')
        return self.quote(deal_id, selected['quote_id']) if selected else None

    def version(self, deal_id):
        return self.latest(deal_id, 'calculation')

    def calculation_draft(self, deal_id, base_version):
        current = self.store.db.execute(
            'SELECT revision, body, actor, at FROM sales_calculation_draft WHERE deal_id=? AND base_version IS ?',
            (deal_id, base_version)).fetchone()
        if current:
            revision, body, actor, at = current
            return {**json.loads(body), 'revision': revision, 'actor': actor, 'at': at}

    def save_calculation_draft(self, deal_id, base_version, rows, common, actor, quote_revision=None):
        body = {'rows': rows, 'common': common}
        if quote_revision:
            body['quote_revision'] = quote_revision
        revision, at = str(uuid4()), datetime.now(timezone.utc).isoformat()
        self.store.db.execute('''INSERT INTO sales_calculation_draft VALUES(?,?,?,?,?,?)
            ON CONFLICT(deal_id) DO UPDATE SET revision=excluded.revision, base_version=excluded.base_version,
            body=excluded.body, actor=excluded.actor, at=excluded.at''',
            (deal_id, revision, base_version, json.dumps(body, ensure_ascii=False), actor, at))
        self.store.db.commit()
        return {**body, 'revision': revision, 'actor': actor, 'at': at}

    def comparison_documents(self, deal_id):
        requirements = self.store.docs(deal_id, 'sales_tz')
        result = [{'id': requirements[-1]['id'], 'label': 'Что просит заказчик (ТЗ)'}] if requirements else []
        selected = self.selection(deal_id)
        if selected and selected.get('document'):
            result.append({'id': selected['document'], 'label': 'Что предлагает ' + selected['factory']})
        return result

    def quote_progress(self, deal_id):
        from sales_quote_reader import factory_key

        accepted, pending = set(), []
        for quote in self.quotes(deal_id):
            if quote['status'] == 'received':
                missing = [label for key, label in (('document', 'приложите файл'), ('price', 'укажите цену'),
                           ('terms', 'укажите условия оплаты')) if not quote.get(key)]
                if quote.get('lead_days') is None:
                    missing.append('укажите срок')
                if not missing:
                    accepted.add(factory_key(quote['factory']))
                    continue
                reason = ', '.join(missing)
            else:
                reason = {'waiting': 'ждём ответ', 'no_response': 'завод не ответил'}.get(quote['status'], 'просчёт не принят')
            pending.append(quote['factory'] + ': ' + reason)
        return {'accepted': len(accepted), 'pending': pending}

    def offer_document(self, deal, version, issued):
        from business_calendar import add_bank_days
        from docx import Document
        from sales_quote_reader import customer_position_name

        document = Document()
        document.add_heading('Коммерческое предложение', 0)
        document.add_paragraph(str(deal.get('name') or deal['id']))
        document.add_paragraph('Дата: ' + issued.strftime('%d.%m.%Y'))
        for label, value in self.offer_terms(deal, version):
            document.add_paragraph(f'{label}: {value}')
        table = document.add_table(rows=1, cols=4)
        for cell, text in zip(table.rows[0].cells, ('Наименование', 'Количество', 'Цена за штуку, ₸', 'Сумма, ₸')):
            cell.text = text
        factories = {quote['factory'].strip() for quote in self.quotes(deal['id']) if quote.get('factory', '').strip()}
        if deal.get('factory'):
            factories.add(deal['factory'].strip())
        names = '|'.join(re.escape(name) for name in sorted(factories - {''}, key=len, reverse=True))
        supplier = re.compile(r'(?<!\w)(?:' + names + r')(?!\w)', re.I) if names else None
        for row in version['rows']:
            name = row['name'] if row.get('input', {}).get('source_sheet') else customer_position_name(row['name'])
            if supplier:
                name = supplier.sub('', name).strip(' «»()\t-–—,')
            for cell, text in zip(table.add_row().cells, (name or 'Двери', row['quantity'], kzt(row['unit_price']), kzt(row['contract']))):
                cell.text = str(text)
        document.add_paragraph('Итого: ' + kzt(version['contract']))
        document.add_paragraph('Срок действия: до ' + add_bank_days(issued, 10).strftime('%d.%m.%Y'))
        stream = io.BytesIO()
        document.save(stream)
        return 'КП от ' + issued.strftime('%d.%m.%Y') + '.docx', stream.getvalue()

    def offer_terms(self, deal, version):
        company = deal.get('salesOfferCompany')
        vat = D(str(version.get('vat_percent') or os.getenv('SALES_VAT_PERCENT', '16')))
        delivery = deal.get('readyDate')
        if delivery and re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(delivery)):
            delivery = datetime.fromisoformat(delivery).strftime('%d.%m.%Y')
        terms = [
            ('Заказчик', deal.get('customerCompany')),
            ('Поставщик', f'ТОО «{company.upper()}»' if company else deal.get('ourCompanyName') or deal.get('ourCompany')),
            ('НДС', format(vat.normalize(), 'f').replace('.', ',') + '%'),
            ('Срок поставки', deal.get('salesOfferDelivery') or delivery),
            ('Условия оплаты', deal.get('salesOfferPayment') or
             (f'В течение {deal["paymentDays"]} дн. после поставки' if deal.get('paymentDays') else None)),
        ]
        return [(label, value) for label, value in terms if value]

    def info(self, deal_id, role):
        version, quote = self.version(deal_id), self.selection(deal_id)
        from engine import money as display_money
        rows = []
        if role in ('manager', 'yulia', 'zhenya'):
            rows += [{'label': 'Не проверено системой', 'link': False,
                      'value': q['factory'] + ('' if q.get('price') else ' · цена не введена')}
                     for q in self.quotes(deal_id) if q.get('unchecked')]
        if version:
            rows += [{'label': label, 'value': value, 'link': False} for label, value in (
                ('Калькуляция от', datetime.fromisoformat(version['at']).strftime('%d.%m.%Y')),
                ('Сумма КП, ₸', display_money(version['contract'])), ('Выручка, ₸', display_money(version['revenue'])),
                ('Валовая прибыль, ₸', display_money(version['profit'])), ('Маржа, %', str(version['margin']).replace('.', ',')))]
            if version.get('delivery_warning'):
                rows.append({'label': 'Доставка', 'value': '0 ₸ — маржа завышена', 'link': False})
        if quote:
            lead = str(quote['lead_days'])
            if quote.get('lead_kind') == 'business':
                lead = f"{lead} рабочих ≈ {quote['calendar_days']} календарных"
            rows += [{'label': 'Завод', 'value': quote['factory'], 'link': False},
                     {'label': 'Срок завода, дней', 'value': lead, 'link': False}]
            if role in ('yulia', 'zhenya', 'madina'):
                rows.append({'label': 'Условия оплаты завода', 'value': quote['terms'], 'link': False})
            if role in ('manager', 'yulia', 'zhenya'):
                rows.extend({'label': 'Просчёт завода', 'value': warning, 'link': False}
                            for warning in quote.get('warnings') or [])
        if role == 'samal':
            deal = self.crm.get('opportunities', deal_id) or {}
            amount = deal.get('customerContractSum') or (version or {}).get('contract')
            if amount:
                rows.append({'label': 'Цена с НДС 16%, ₸', 'value': display_money(amount), 'link': False})
            if deal.get('paymentDays'):
                rows.append({'label': 'Оплата после поставки, дней', 'value': str(deal['paymentDays']), 'link': False})
            if deal.get('customerAdvanceSum'):
                rows.append({'label': 'Аванс, ₸', 'value': display_money(deal['customerAdvanceSum']), 'link': False})
            contract = self.engine.doc_text(deal_id, 'sales_contract_draft') if self.engine.doc_text else ''
            bins = list(dict.fromkeys(re.findall(r'\bБИН\s*[:№-]?\s*(\d{12})\b', contract, re.I)))
            if bins:
                rows.append({'label': 'БИН сторон из договора', 'value': ', '.join(bins), 'link': False})
            banks = list(dict.fromkeys(line.strip() for line in contract.splitlines()
                                       if re.search(r'\b(?:банк|БИК|ИИК|IBAN)\b', line, re.I)))[:4]
            if banks:
                rows.append({'label': 'Банки и счета из договора', 'value': '; '.join(banks), 'link': False})
        return rows

    def margin_revision(self, deal, version):
        if deal.get('stage') != 'SALES_NEGOTIATE':
            return
        from engine import STAGES
        # Only the latest revision may be approved.
        for task_id in self.store.open_task_ids():
            row = self.store.task_row(task_id)
            spec = json.loads(row[7] or '{}')
            if row[1] == deal['id'] and spec.get('id') == 'П6/маржа' and spec.get('sales_version') != version['id']:
                self.engine.close_unasked(deal, task_id, deal['stage'])
        if not version['needs_approval']:
            return
        if any(json.loads(self.store.task_row(t)[7] or '{}').get('sales_version') == version['id'] for t in self.store.open_task_ids()):
            return
        step = {'id': 'П6/маржа', 'role': 'zhenya', 'card': 'П6/маржа', 'blocking': False,
                'sales_workspace': True, 'sales_version': version['id'], 'due_bank_days': 1,
                'head': 'Переговоры · новая калькуляция', 'title': 'Согласовать новую калькуляцию с низкой маржой',
                'task': 'Согласовать новую калькуляцию с низкой маржой', 'docs': ['sales_calc'],
                'options': [{'label': 'Согласовать'}, {'label': 'Вернуть менеджеру: пересчитать', 'reason': True}]}
        self.engine.create_tasks(deal, STAGES[deal['stage']], self.store.deal(deal['id'])[1], [step])

    def price_revision(self, deal, old, current):
        """A changed selected factory quote reaches the manager without waiting for a poll."""
        if current.get('status') != 'received' or (old.get('price'), old.get('currency')) == (current.get('price'), current.get('currency')):
            return
        from engine import STAGES
        def display(quote):
            if not quote.get('price'):
                return 'не указана'
            currency = quote.get('currency')
            return kzt(quote['price']) if currency == 'KZT' else f"{money(D(quote['price']))} {currency or ''}".strip()
        before, after = display(old), display(current)
        self.store.log(deal['id'], 'answer', f"{current['factory']}: новая цена {before} → {after}. Калькуляция устарела.")
        if any((self.store.task_row(t)[1] == deal['id'] and
                json.loads(self.store.task_row(t)[7] or '{}').get('id') == 'П6/цена')
               for t in self.store.open_task_ids()):
            return
        step = {'id': 'П6/цена', 'role': 'manager', 'card': 'П6/цена', 'blocking': False,
                'sales_workspace': True, 'head': 'Продажи · новая цена завода',
                'title': 'Пересчитать сделку после новой цены завода',
                'task': f"{current['factory']} дал новую цену: {before} → {after}. Пересчитайте калькуляцию и КП.",
                'ask': f"{current['factory']} дал новую цену: {before} → {after}. Калькуляция устарела. Пересчитайте позиции.",
                'options': [{'label': 'Расчёт обновлён'}]}
        self.engine.create_tasks(deal, STAGES[deal['stage']], self.store.deal(deal['id'])[1], [step])

    def discount_request(self, deal_id, budget=None, percent=None, *, suggest=False):
        quote, version = self.selection(deal_id), self.version(deal_id)
        if not quote or not quote.get('price') or not version or version['quote_revision'] != quote['id']:
            raise ValueError('Сначала сохраните актуальный расчёт с выбранным заводом.')
        budget = number(budget, 'Бюджет заказчика', D('.01')) if budget not in (None, '') else None
        price = number(quote['price'], 'Цена завода', D('.01'))
        required = None
        if budget is not None:
            def total_at(discount):
                factor = 1 - discount / 100
                rows = [{**row, 'factory_price':str(max(D('.01'), number(row['factory_price']) * factor))}
                        for row in version['inputs']]
                return D(calculate(rows, version.get('common'))['contract'])
            if budget >= D(version['contract']):
                required = D(0)
            elif total_at(D('99.99')) <= budget:
                low, high = 0, 9999
                while low < high:
                    middle = (low + high) // 2
                    if total_at(D(middle) / 100) <= budget:
                        high = middle
                    else:
                        low = middle + 1
                required = D(high) / 100
            elif suggest:
                raise ValueError('При текущих расходах бюджет недостижим даже с максимальной скидкой.')
        if suggest and percent in (None, '') and required is None:
            raise ValueError('Укажите бюджет заказчика.')
        chosen = number(percent, 'Скидка от завода', D('.01')) if percent not in (None, '') else required
        if chosen is None or (not suggest and chosen <= 0) or chosen >= 100:
            raise ValueError('Укажите скидку от завода больше 0 и меньше 100%.')
        target = money(price * (1 - chosen / 100))
        currency = quote.get('currency')
        def format_price(value):
            return kzt(value) if currency in (None, 'KZT') else f'{money(D(str(value)))} {currency}'
        summary = f'{quote["factory"]}: текущая цена {format_price(price)}, запросить {chosen.normalize():f}%, цель {format_price(target)}.'
        if budget is not None:
            summary += f' Бюджет заказчика {kzt(budget)}.'
        return {'quote_id': quote['quote_id'], 'price': str(price), 'currency': currency,
                'percent': str(chosen), 'target': target, 'budget': str(budget) if budget else None,
                'summary': summary}

    def discount_declined(self, deal, task_id, comment, request):
        from engine import STAGES
        self.add(deal['id'], 'discount_response', {
            'status': 'declined', 'task_id': task_id, 'comment': comment,
            'quote_id': request.get('quote_id'), 'percent': request.get('percent'),
        })
        title = 'Завод не дал скидку'
        step = {'id': 'П6/отказ-завода/' + task_id, 'card': 'П6/отказ-завода', 'role': 'manager',
                'blocking': False, 'title': title, 'task': title, 'head': 'Продажи · скидка завода',
                'ask': f'{title}. Комментарий Юлии: {comment}', 'options': [{'label': 'Ознакомился'}]}
        self.engine.create_tasks(deal, STAGES['SALES_NEGOTIATE'], self.store.deal(deal['id'])[1], [step])

    def close_revision_notices(self, deal_id, signed_at):
        if not signed_at:
            return
        rows = self.store.db.execute(
            "SELECT id FROM task WHERE deal_id=? AND card='П7/изменения' AND done=0 AND blocking=0 "
            "AND julianday(at)<=julianday(?)", (deal_id, signed_at)).fetchall()
        for (tid,) in rows:
            self.engine.crm.update("tasks", tid, {"status": "DONE"})
            self.store.mark_done(tid)
            self.store.log(deal_id, "info", "Уведомление об изменении договора закрыто после подписания")

    def close_price_recalculation(self, deal, version=None):
        if deal.get('stage') != 'SALES_NEGOTIATE':
            return
        deal_id = deal['id']
        tasks = self.store.db.execute(
            "SELECT id,at FROM task WHERE deal_id=? AND card='П6/цена' AND done=0 AND blocking=0",
            (deal_id,)).fetchall()
        if not tasks:
            return
        quote = self.selection(deal_id)
        version = version or self.version(deal_id)
        if not quote or not version or version.get('quote_revision') != quote['id']:
            return
        saved_at = datetime.fromisoformat(version['at'])
        for task_id, opened_at in tasks:
            if saved_at < datetime.fromisoformat(opened_at):
                continue
            self.crm.update('tasks', task_id, {'status': 'DONE'})
            self.store.mark_done(task_id)
            self.store.log(deal_id, 'info', f"Пересчёт после новой цены завода завершён. Сохранён расчёт {version['number']}.")

    def poll(self, deal):
        from engine import STAGES, BUSINESS_TZ
        self.close_price_recalculation(deal)
        today = datetime.now(BUSINESS_TZ).date().isoformat()
        contract=self.latest(deal['id'],'contract_register')
        if contract and contract.get('state')=='signed' and deal.get('stage') in STAGES:
            self.close_revision_notices(deal['id'], contract.get('signedAt'))
            from datetime import timedelta
            from engine import add_bank_days
            now=datetime.now(BUSINESS_TZ).date()
            dates={'окончание договора':contract.get('expires'),
                   'аванс':None if deal.get('customerAdvancePaid') else deal.get('customerAdvanceDue'),
                   'остаток':deal.get('paymentDue') or deal.get('contractPaymentDue')}
            if (dates['остаток'] or dates['аванс']) and (self.latest(deal['id'],'p7_balance') or {}).get('dates')!=dates:
                self.add(deal['id'],'p7_balance',dict(due=dates['остаток'],dates=dict(dates)))
            if deal.get('salesPaperOriginals'):
                start=contract.get('signedAt') or contract['at']
                dates['оригинал']=add_bank_days(datetime.fromisoformat(start).astimezone(BUSINESS_TZ).date(),5).isoformat()
            sent={r['tag'] for r in self.records(deal['id'],'p7_notice')}
            for label,raw in dates.items():
                if not raw:continue
                try:due=datetime.strptime(str(raw)[:10],'%d.%m.%Y' if '.' in str(raw)[:10] else '%Y-%m-%d').date()
                except ValueError:continue
                paper=label=='оригинал'
                if not (due<now if paper else now<=due<=now+timedelta(days=5)):continue
                for role in (['manager','lawyer'] if paper else ['manager']):
                    tag=f'{label}:{due}:{role}'
                    if tag in sent:continue
                    title=f"Договор № {contract.get('number') or '—'} · {label} · {due:%d.%m.%Y}"
                    step=dict(id='П7/контроль/'+tag,role=role,card='П7/контроль',blocking=False,
                              title=title,head='Контроль договора',task=title,options=[{'label':'Ознакомился'}])
                    self.engine.create_tasks(deal,STAGES[deal['stage']],self.store.deal(deal['id'])[1],[step])
                    self.add(deal['id'],'p7_notice',dict(tag=tag))
        if deal.get('needCustomerAdvance'):
            late = not deal.get('customerAdvancePaid') and bool(deal.get('customerAdvanceDue')) and str(deal['customerAdvanceDue'])[:10] < today
            if bool(deal.get('salesAdvanceOverdue')) != late:
                self.crm.update('opportunities', deal['id'], {'salesAdvanceOverdue': late})
                if late:
                    self.store.log(deal['id'], 'held', 'Аванс не оплачен: запуск заказа в производство заблокирован до оплаты.')
        for quote in self.quotes(deal['id']):
            if quote['status'] not in ('waiting', 'no_response') or quote.get('remind_on', '9999') > today or deal.get('stage') not in STAGES:
                continue
            if any(r.get('quote_revision') == quote['id'] for r in self.records(deal['id'], 'quote_reminder')):
                continue
            step = {'id': 'П3/напоминание/' + quote['id'], 'role': 'yulia', 'card': 'П3/напоминание',
                    'blocking': False, 'head': 'Просчёты · нет ответа', 'title': 'Уточнить ответ завода ' + quote['factory'],
                    'task': 'Уточнить ответ завода ' + quote['factory'], 'sales_workspace': True,
                    'options': [{'label': 'Связалась с заводом'}]}
            self.engine.create_tasks(deal, STAGES[deal['stage']], self.store.deal(deal['id'])[1], [step])
            self.add(deal['id'], 'quote_reminder', {'quote_revision': quote['id']})

    def save_version(self, deal, rows, request_id, actor, files_dir, public_url, task_id, common=None, reason=''):
        if old := next((v for v in self.records(deal['id'], 'calculation') if v.get('request_id') == request_id), None):
            if old.get('inputs') != rows or old.get('common') != common or old.get('reason', '') != reason:
                raise ValueError('Этот запрос уже сохранён с другими данными. Обновите страницу.')
            return old
        quote = self.selection(deal['id'])
        if not quote or quote['status'] != 'received':
            raise ValueError('Сначала выберите полученный просчёт завода.')
        result = calculate(rows, common)
        count = len(self.records(deal['id'], 'calculation')) + 1
        # A real Excel artifact is generated from the same server calculation; no second manual input.
        from openpyxl import Workbook
        workbook = Workbook(); sheet = workbook.active; sheet.title = 'Калькуляция'
        sheet.append(['Калькуляция сделки', deal.get('name'), 'Версия', count])
        sheet.append(['Позиция', 'Количество', 'Цена', 'Сумма договора', 'Выручка', 'Себестоимость',
                      'Валовая прибыль', 'Прибыль после НДС', 'Маржа %'])
        for r in result['rows']:
            sheet.append([r['name'], *[float(r[k]) for k in ('quantity', 'unit_price', 'contract', 'revenue',
                                                            'cost', 'profit', 'profit_after_vat', 'margin')]])
        sheet.append(['Итого', '', '', *[float(result[k]) for k in ('contract', 'revenue', 'cost', 'profit',
                                                                   'profit_after_vat', 'margin')]])
        if result['delivery_warning']:
            sheet.append(['Внимание', 'Доставка не учтена — маржа завышена'])
        output = io.BytesIO(); workbook.save(output)
        docs = self.engine.save_files(deal['id'], task_id, 'sales_calc', [(f'Расчёт {count}.xlsx', output.getvalue())], 'manager', files_dir, public_url)
        return self.add(deal['id'], 'calculation', {**result, 'number': count, 'inputs': rows, 'common': common, 'quote_id': quote['quote_id'],
                        'quote_revision': quote['id'], 'request_id': request_id, 'document': docs[-1]['id'],
                        'reason': reason}, actor)

    def prepare(self, step, option, deal, values, files, task_id, checks, files_dir=None):
        """Validate against persisted records before file writes or task completion."""
        key, deal_id = step.get('id', ''), deal['id']
        if option.get('reason'):
            return values
        if key == 'П1/1' and option.get('save'):
            from urllib.parse import urlparse
            link = urlparse(values.get('gisLink') or '')
            if link.scheme != 'https' or not (link.hostname in ('2gis.kz', '2gis.ru', 'go.2gis.com') or (link.hostname or '').endswith('.2gis.kz')):
                raise ValueError('Укажите действительную HTTPS-ссылку на объект в 2ГИС.')
            contact = ', '.join(part for part in (values.get(k) or deal.get(k)
                                                for k in ('salesContactName', 'salesContactPhone')) if part)
            if contact:
                values['salesContact'] = contact
        if key == 'П2/1' and option.get('save') and values.get('salesRequestedProductionDate'):
            from engine import BUSINESS_TZ
            due = datetime.fromisoformat(values['salesRequestedProductionDate']).date()
            values['salesRequestedProductionDays'] = str((due - datetime.now(BUSINESS_TZ).date()).days)
        if key == 'П3/1':
            progress = self.quote_progress(deal_id)
            count = progress['accepted']
            if not count or (count < 2 and not values.get('salesNoAlternative')):
                pending = ' ' + '; '.join(progress['pending']) + '.' if progress['pending'] else ''
                raise ValueError(f'Принятые просчёты: {count} из 2.{pending} Нужны просчёты минимум двух заводов или объяснение, почему нет альтернативы.')
        if key == 'П2/1' and values.get('salesTzSource') == 'Составляю сам':
            if any(not values.get(k) for k in ('salesBudget', 'salesDoorsChoice', 'salesReplacements')):
                raise ValueError('Для своего ТЗ укажите бюджет, подобранные двери и замены (или «без замен»).')
            number(values['salesBudget'], 'Бюджет', D('.01'))
        if key == 'П7/6':
            if not values.get('siteChiefName') or not values.get('siteChiefPhone'):
                raise ValueError('Укажите имя и телефон начальника участка.')
            if values.get('salesSignMethod') == 'Внешняя ЭДО':
                values['salesOriginals'] = 'Подписано через ЭДО'
            elif not values.get('salesOriginals') or values['salesOriginals'] == 'Подписано через ЭДО':
                raise ValueError('Для бумажного договора укажите состояние оригиналов.')
            values['salesPaperOriginals'] = values.get('salesSignMethod') == 'Бумажное подписание' and values.get('salesOriginals') != 'Оригиналы сданы юристу'
        if key == 'П6/скидка' and not option.get('sales_discount_declined'):
            since = self.store.db.execute('SELECT at FROM task WHERE id=?', (task_id,)).fetchone()[0]
            requested = step.get('discount_request') or {}
            if not any(q['status'] == 'received' and q['at'] >= since and
                       (not requested or requested['quote_id'] == q['quote_id']) for q in self.quotes(deal_id)):
                raise ValueError('Обновите просчёт завода в рабочем столе перед передачей менеджеру.')
        if key == 'П6/цена':
            quote, version = self.selection(deal_id), self.version(deal_id)
            if not quote or not version or version.get('quote_revision') != quote['id']:
                raise ValueError('Калькуляция устарела. Сохраните расчёт с новой ценой завода.')
        if key in ('П4/2', 'П6/маржа') and step.get('sales_version') and step['sales_version'] != (self.version(deal_id) or {}).get('id'):
            raise ValueError('Калькуляция уже изменилась. Откройте актуальную задачу согласования.')
        if key in ('П4/1', 'П5/1', 'П6/1') and not option.get('keep'):
            quote, version = self.selection(deal_id), self.version(deal_id)
            if not quote or not version or version['quote_revision'] != quote['id']:
                raise ValueError('Выберите завод и сохраните актуальную версию калькуляции.')
            approved = self.latest(deal_id, 'margin_approval')
            if key != 'П4/1' and version['needs_approval'] and (not approved or approved['version'] != version['id']):
                raise ValueError('Текущую версию калькуляции должен согласовать Женя.')
            values.update(factory=quote['factory'], salesFactoryLeadDays=str(quote.get('calendar_days') or quote['lead_days']), salesFactoryTerms=quote['terms'],
                          salesRevenue=version['revenue'], salesCost=version['cost'], salesMargin=version['margin'],
                          salesNeedsMarginApproval=version['needs_approval'], salesMarginApproved=bool(approved and approved['version'] == version['id']))
            if key == 'П6/1':
                offer = self.latest(deal_id, 'offer')
                if not offer or offer['version'] != version['id']:
                    raise ValueError('После пересчёта сначала отправьте актуальное КП заказчику из рабочего стола сделки.')
        if key == 'П7/1' and option.get('save'):
            version = self.version(deal_id)
            if not version:
                raise ValueError('В сделке нет калькуляции.')
        from engine import upload_kinds
        kinds = upload_kinds(option)
        verify_files = [(f[0], f[1], kinds[0] if len(kinds) == 1 else (f[2] if len(f) > 2 else '')) for f in files]
        for kind in kinds:
            if not any(f[2] == kind for f in verify_files if len(f) > 2):
                saved = [d for d in self.store.docs(deal_id, kind) if d['task_id'] == task_id]
                if not saved and (prior := self.store.contract_draft(deal_id, key, kind)):
                    saved = [prior]
                if not saved:
                    from engine import DOC_TYPES
                    raise ValueError('Загрузите документ: ' + DOC_TYPES.get(kind, kind) + '.')
                for doc in saved[-1:]:
                    path = next((files_dir / deal_id).glob(doc['id'] + '_*'), None) if files_dir else None
                    if not path:
                        raise ValueError('Не удалось прочитать ранее загруженный файл. Выберите его заново.')
                    verify_files.append((doc['name'], path.read_bytes(), kind))
        reviewed_amounts = {}
        from core_context import Advisory, SignatureReview, advisory_ok, identity, signature_reviewed

        def issue(message):
            if not advisory_ok.get():
                raise Advisory(message)
            self.store.log(deal_id, 'doc_check_skipped', f'{identity.get() or step["role"]}: {message}'[:900])

        signature_ok = True
        for name, data, kind in verify_files:
            if kind.startswith('sales_') and kind not in ('sales_render', 'sales_design') or key == 'П7/6' and kind in ('contract', 'spec'):
                expected = None
                if kind in ('sales_offer', 'sales_contract_draft', 'sales_our_signed', 'contract') and key not in ('П7/1', 'П7/6', 'П5/1'):
                    version = self.version(deal_id)
                    expected = version['contract'] if version else None
                try:
                    read, amount = self.verify(kind, name, data, deal, expected)
                except SignatureReview:
                    raise
                except ValueError as exc:
                    if key in ('П7/5', 'П7/6') and kind in ('contract', 'spec', 'sales_our_signed') and not signature_reviewed.get():
                        raise SignatureReview(str(exc)) from exc
                    issue(str(exc))
                    if kind in ('contract', 'spec', 'sales_our_signed'):
                        signature_ok = False
                    continue
                if key == 'П4/1' and kind == 'sales_factory_spec':
                    try:
                        self.verify_factory_spec(deal, read, amount)
                    except ValueError as exc:
                        issue(str(exc))
                if key == 'П5/1' and kind == 'sales_offer':
                    from doc_table import meta
                    found_date = (read.get('summary') or {}).get('date') or meta(read['text']).get('date')
                    if found_date and datetime.strptime(found_date, '%d.%m.%Y').date().isoformat() != values.get('salesOfferDate'):
                        issue(f"В файле дата КП {found_date}, в поле {values.get('salesOfferDate')}.")
                    version = self.version(deal_id)
                    if amount is None:
                        issue(f"Не нашёл итог КП в файле. Последний расчёт: {kzt(version['contract'])}.")
                    if amount is not None and abs(D(str(amount)) - D(str(version['contract']))) > D('.02'):
                        issue(f"В КП вижу {kzt(amount)}, в последнем расчёте {kzt(version['contract'])}.")
                if key in ('П7/1', 'П7/6') and kind in ('sales_contract_draft', 'sales_spec_draft', 'contract', 'spec'):
                    if amount is None:
                        issue(f'Не удалось определить итоговую сумму файла «{name}».')
                    else:
                        reviewed_amounts[kind] = D(str(amount)).quantize(D('.01'), rounding=ROUND_HALF_UP)
        if key in ('П7/1', 'П7/6') and option.get('save'):
            contract = reviewed_amounts.get('sales_contract_draft' if key == 'П7/1' else 'contract')
            spec = reviewed_amounts.get('sales_spec_draft' if key == 'П7/1' else 'spec')
            offer = self.latest(deal_id, 'offer')
            if not offer or offer.get('total') is None:
                raise ValueError('Нет последнего КП с подтверждённой суммой. Сначала отправьте КП заказчику.')
            offer_total = D(str(offer['total'])).quantize(D('.01'), rounding=ROUND_HALF_UP)
            if spec is not None and contract is not None and spec != contract:
                issue(f'Спецификация {kzt(spec)} ≠ договор {kzt(contract)}. Разница {kzt(abs(spec - contract))}.')
            if contract is not None and contract != offer_total:
                issue(f'Договор {kzt(contract)} ≠ последнее КП {kzt(offer_total)}. Разница {kzt(abs(contract - offer_total))}.')
        if key in ('П7/1', 'П7/6'):
            from doc_check import contract_facts, PERCENT, advance_terms
            from delivery_docs import contract_values
            contract = next((f for f in verify_files if f[2] == ('contract' if key == 'П7/6' else 'sales_contract_draft')), None)
            def text_of(document):
                if not document:
                    return ''
                try:
                    return self.read(document[0], document[1])['text']
                except ValueError as exc:
                    issue(str(exc))
                    return ''

            text = text_of(contract)
            if text:
                from doc_table import meta
                from p7 import contract_advance
                try:
                    signed_on = datetime.strptime(meta(text).get('date') or '', '%d.%m.%Y').date()
                except ValueError:
                    signed_on = None
                facts = contract_facts(text, signed_on).get('prefill', {})
                if key == 'П7/6' and facts.get('paymentDays') and str(values.get('paymentDays') or '') != str(facts['paymentDays']):
                    issue(f"В договоре оплата через {facts['paymentDays']} дней после поставки, в поле — {values.get('paymentDays')}.")
                    facts.pop('paymentDays')
                if key == 'П7/6' and advance_terms(text) and facts.get('needCustomerAdvance') and values.get('needCustomerAdvance') != (facts['needCustomerAdvance'] == 'Нужен'):
                    issue('Условие аванса в карточке отличается от договора.')
                    facts.pop('needCustomerAdvance')
                values.update({k: v for k, v in facts.items() if k in ('customerAdvanceDue', 'paymentDays', 'ourCompany')})
                if advance_terms(text) and 'needCustomerAdvance' in facts:
                    values['needCustomerAdvance'] = facts.get('needCustomerAdvance') == 'Нужен'
                values.update(contract_values(text))
                pct = next((PERCENT.search(s) for s in advance_terms(text) if PERCENT.search(s)), None)
                if pct and number(pct[1]) > 100:
                    issue('Процент аванса в договоре больше 100%.')
                elif (advance := contract_advance(text, values.get('customerContractSum'))) is not None:
                    values['customerAdvanceSum'] = money(advance)
            if key == 'П7/1':
                from doc_check import door_kind
                contract_kind = door_kind(text) if contract else None
                specification = next((f for f in verify_files if f[2] == 'sales_spec_draft'), None)
                if specification and not contract_kind:
                    spec_kind = door_kind(text_of(specification))
                    if spec_kind:
                        values['techDoors'] = spec_kind == 'Технические'
        if key in ('П7/1','П7/5','П7/6') and option.get('save'):
            from p7 import evaluate,digest_rows
            result = evaluate(self, deal, key, values, verify_files, files_dir, submitted=True,
                              allow_unread=advisory_ok.get(), signatures_verified=signature_ok)
            if result['blocked']:
                issue('Замечания при проверке: ' + ', '.join(result['blocked']) + '.')
            if key=='П7/1':
                previous=self.latest(deal_id,'p7_package') or {}
                sections={role:digest_rows(result,indices) for role,indices in [('П7/2',[4,7]),('П7/3',[1,2,3]),('П7/4',[9])]}
                retained={}
                for h in reversed(self.records(deal_id,'p7_history')):
                    if h['step']=='П7/1':break
                    if h['step'] in sections and h.get('approved') and previous.get('sections',{}).get(h['step'])==sections[h['step']]:
                        retained[h['step']]=h['actor']
                for k,v in previous.get('retained',{}).items():
                    if previous['sections'][k]==sections[k]:retained[k]=v
                self.add(deal_id,'p7_package',dict(sections=sections,retained=retained,version=result['version']))
            self.add(deal_id,'p7_checked',result)
        return values

    def after(self, step, option, deal, task_id, saved, files_dir=None, public_url=''):
        key, deal_id = step.get('id'), deal['id']
        if key=='П7/1' and option.get('save'):
            from engine import STAGES
            pkg=self.latest(deal_id,'p7_package') or {}
            checks=self.records(deal_id,'p7_checked')
            prior=next((c for c in reversed(checks[:-1]) if c['step']=='П7/1'),None)
            if prior:
                changes=[a['title'] for a,b in zip(checks[-1]['rows'],prior['rows']) if (a['reason'],a['quotes'])!=(b['reason'],b['quotes'])]
                for screen in pkg.get('retained',{}):
                    role={'П7/2':'madina','П7/3':'zhenya','П7/4':'samal'}[screen]
                    title='Договор изменён после вашего согласования — посмотрите изменения'
                    note=dict(id='П7/изменения/'+task_id+'/'+role,role=role,card='П7/изменения',blocking=False,
                              title=title,head='Договор · изменения',task=title,
                              ask=', '.join(changes) or 'В вашем разделе изменений не найдено. Согласование сохранено.',
                              docs=['sales_contract_draft','sales_spec_draft'],options=[{'label':'Ознакомился'}])
                    self.engine.create_tasks(deal,STAGES['SALES_SIGN'],self.store.deal(deal_id)[1],[note])
        if key.startswith('П7/'):
            self.add(deal_id,'p7_history',dict(step=key,role=step.get('role'),label=option.get('label'),task=task_id,approved=not option.get('stage') and not option.get('reason')))
        if option.get('reason'):
            return
        if key in ('П4/2', 'П6/маржа') and not option.get('stage'):
            self.add(deal_id, 'margin_approval', {'version': self.version(deal_id)['id']})
        if key == 'П5/1' and option.get('save'):
            version = self.version(deal_id)
            self.add(deal_id, 'offer', {'version': version['id'], 'date': deal['salesOfferDate'],
                                      'total': version['contract'], 'terms': dict(self.offer_terms(deal, version)),
                                      'documents': [d['id'] for d in saved]})
        if key == 'П6/1' and not option.get('keep') and not option.get('stage'):
            offer = self.latest(deal_id, 'offer')
            self.add(deal_id, 'confirmed', {'version': self.version(deal_id)['id'], 'offer': offer,
                                           'deal_name': deal.get('name'), 'factory': deal.get('factory'),
                                           'total': self.version(deal_id)['contract'], 'margin': deal.get('salesMargin')})
        if key == 'П7/6' and not option.get('stage'):
            info=(self.latest(deal_id,'p7_checked') or {}).get('facts',{})
            self.add(deal_id, 'contract_register', {**info,'advanceDue':deal.get('customerAdvanceDue'),'signedAt':datetime.now(timezone.utc).isoformat(),'customer':deal.get('customerCompany') or info.get('buyer'),'manager':self.engine.person(deal,'manager'),'amount':(self.version(deal_id) or {}).get('contract'),'method':deal.get('salesSignMethod'),'number': deal.get('salesContractRegistry'), 'deal_name': deal.get('name'),
                      'state': 'signed' if key == 'П7/6' else 'approved', 'originals': deal.get('salesOriginals'),
                      'documents': [d['id'] for d in saved], 'version': (self.version(deal_id) or {}).get('id')})
        if key == 'П7/6' and deal.get('needCustomerAdvance') and deal.get('customerAdvanceSum') and files_dir:
            existing = [d for d in self.store.docs(deal_id, 'customer_invoice') if d['task_id'] == task_id]
            if not existing:
                from openpyxl import Workbook
                workbook = Workbook(); sheet = workbook.active; sheet.title = 'Счёт на аванс'
                sheet.append(['Счёт на аванс №', 'ENX-' + task_id[-8:], 'Дата', datetime.now().date().isoformat()])
                sheet.append(['Объект', deal.get('name')]); sheet.append(['Договор', deal.get('salesContractRegistry')])
                sheet.append(['Получатель', deal.get('ourCompany')]); sheet.append(['Назначение', 'Аванс по договору поставки'])
                sheet.append(['К оплате, тенге', float(number(deal['customerAdvanceSum']))])
                sheet.append(['Оплатить до', deal.get('customerAdvanceDue')])
                sheet.append(['Перед отправкой', 'Проверьте банковские реквизиты и номер счёта. Они приведены в приложенном подписанном договоре.'])
                sheet.append(['Подписанный договор', public_url + '/files/' + next((d['id'] for d in reversed(self.store.docs(deal_id,'contract')) if d['task_id']==task_id), '')])
                output = io.BytesIO(); workbook.save(output)
                self.engine.save_files(deal_id, task_id, 'customer_invoice', [('Счёт на аванс — проверить реквизиты.xlsx', output.getvalue())], 'manager', files_dir, public_url)
        if key == 'П7/оригиналы' and not option.get('keep'):
            self.crm.update('opportunities', deal_id, {'salesOriginals': 'Оригиналы сданы юристу', 'salesPaperOriginals': False})
            last = self.latest(deal_id, 'contract_register') or {}
            self.add(deal_id, 'contract_register', {k: v for k, v in {**last, 'originals': 'Оригиналы сданы юристу'}.items() if k not in ('id', 'actor', 'at')})


def book_of(engine):
    if not getattr(engine, 'sales_book', None):
        engine.sales_book = SalesBook(engine)
    return engine.sales_book
