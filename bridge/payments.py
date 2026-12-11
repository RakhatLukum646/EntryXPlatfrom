"""Check labelled bank parties and the payment amount, never incidental mentions."""
import re
from decimal import Decimal, InvalidOperation

LEGAL = re.compile(r'\b(?:тоо|ооо|ао|ип|llp|llc|ltd)\b', re.I)
LABEL = re.compile(r'(?im)(?<!\w)(?P<label>плательщик|отправитель(?:\s+денег)?|payer|sender|бенефициар|получатель(?:\s+денег)?|beneficiary|receiver)\s*[:|—-]?\s*')
BOUNDARY = re.compile(r'(?im)\b(?:банк|иик|бин|иин|инн|бик|iban|сч[её]т|сумма|назначение|purpose)\b\s*[:|]')

def company_key(value):
    return ' '.join(LEGAL.sub(' ', re.sub(r'[^а-яa-z0-9]+', ' ', str(value or '').lower().replace('ё', 'е'))).split())

def factory_key(value):
    """Один завод пишут и «Гладиум», и «Завод Гладиум»."""
    key = company_key(value)
    return re.sub(r'^завод ', '', key) or key

def same_company(actual, expected):
    a, e = company_key(actual), company_key(expected)
    return bool(e and re.search(r'(?<!\w)' + re.escape(e) + r'(?!\w)', a))

def parties(text):
    markers, result = list(LABEL.finditer(text or '')), {}
    for i, marker in enumerate(markers):
        if re.search(r'банк(?:а)?\s*$', text[max(0, marker.start()-30):marker.start()], re.I):
            continue
        value = text[marker.end():markers[i+1].start() if i+1 < len(markers) else len(text)]
        value = BOUNDARY.split(value, maxsplit=1)[0].strip(' \n\t|:—-')[:300]
        kind = 'payer' if marker['label'].lower().startswith(('плательщик', 'отправитель', 'payer', 'sender')) else 'receiver'
        if value:
            result.setdefault(kind, []).append(value)
    return result

def amount(text):
    match = re.search(r'(?im)(?:^|[\n|])\s*(?:сумма(?:\s+(?:платежа|перевода))?|итого(?:\s+к\s+оплате)?)\s*[:|—-]?\s*(\d[\d \u00a0\u202f]*(?:[.,]\d{1,2})?)(?!\d)', text or '')
    if not match:
        return None
    try:
        return Decimal(re.sub(r'[ \u00a0\u202f]', '', match[1]).replace(',', '.'))
    except InvalidOperation:
        return None

def problem(text, slot, deal, our_patterns):
    if slot not in {'customer_advance_payment', 'customer_payment', 'factory_payment'} or not (text or '').strip():
        return ''
    fields = parties(text)
    receivers, payers = fields.get('receiver', []), fields.get('payer', [])
    if not receivers:
        return 'В платёжке не удалось определить получателя. Выберите документ с реквизитами получателя и плательщика.'
    def ours(value):
        selected = deal.get('ourCompany')
        patterns = [(name, pattern) for name, pattern in our_patterns if not selected or same_company(name, selected)]
        return any(pattern.search(value) for _, pattern in patterns) or bool(selected and same_company(value, selected))
    if slot == 'factory_payment':
        factory = str(deal.get('factory') or '').strip()
        if factory and not all(same_company(r, factory) for r in receivers):
            return f'В платёжке не вижу получателя «{factory}». Выберите платёжку этому заводу.'
    else:
        if not all(ours(receiver) for receiver in receivers):
            return 'В платёжке не вижу нашу компанию получателем: это не оплата нам. Выберите платёжку заказчика.'
        if any(ours(payer) for payer in payers):
            return 'Плательщик — наша компания. Это исходящая оплата, а нужна платёжка от заказчика.'
        customer = str(deal.get('customerCompany') or '').strip()
        if not customer:
            return 'Не указано юрлицо заказчика. Заполните поле «Заказчик по договору» в сделке, чтобы проверить плательщика.'
        if not payers or not all(same_company(payer, customer) for payer in payers):
            return f'Плательщик в платёжке не совпадает с заказчиком «{customer}». Выберите оплату этой сделки.'
    sum_field = {'factory_payment': 'factoryAdvanceSum', 'customer_advance_payment': 'customerAdvanceSum'}.get(slot)
    if sum_field and deal.get(sum_field):
        try:
            expected = Decimal(str(deal[sum_field]).replace(' ', '').replace(',', '.'))
        except InvalidOperation:
            return 'Проверьте сумму аванса в сделке.'
        if amount(text) != expected:
            return f'В платёжке нет суммы аванса {expected:,.0f}'.replace(',', ' ') + '. Сумма платежа должна совпадать, а не встречаться в назначении.'
    return ''
