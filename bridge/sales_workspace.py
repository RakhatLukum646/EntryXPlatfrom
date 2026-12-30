"""Task-scoped sales workspace; the server owns access, calculations and document checks."""
import base64
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from core_context import can_see_task
from engine import BUSINESS_TZ, PROCESS, STAGES, step_of, door_kind
from sales_book import book_of, calculate, check_factory_positions
from sales_quote_reader import factory_key, factory_names, metadata, quote_ocr, structured_quote


class QuoteInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    quote_id: UUID | None = None
    revision: UUID | None = None
    factory: str = Field(min_length=1, max_length=200)
    lead_days: int | None = Field(default=None, ge=1, le=3650)
    lead_date: date | None = None
    lead_kind: str = Field(default='calendar', pattern='^(calendar|business)$')
    currency: str | None = Field(default=None, pattern='^(KZT|RUB|USD|EUR|CNY)$')
    confirm_currency: bool = False
    payment_mode: str = Field(default='custom', pattern='^(prepaid|postpaid|custom)$')
    prepayment_percent: float | None = Field(default=None, gt=0, le=100)
    terms: str = Field(default='', max_length=2000)
    status: str = Field(pattern='^(received|waiting|no_response)$')
    name: str = Field(default='', max_length=250)
    data: str = Field(default='', max_length=36_000_000)
    confirm_checks: bool = False
    manual_total: str | None = Field(default=None, max_length=32)
    manual_quantity: int | None = Field(default=None, ge=1, le=999999)


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    quote_id: UUID
    revision: UUID


class QuotePreview(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    data: str = Field(max_length=36_000_000)


class DiscountPreview(BaseModel):
    budget: str = Field(max_length=32)


class Calculation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    base_version: UUID | None = None
    rows: list[dict] = Field(min_length=1, max_length=100)
    common: dict[str, str | float] | None = None
    draft_revision: UUID | None = None
    quote_revision: UUID | None = None
    reason: str = Field(default='', max_length=300)


class CalculationDraft(BaseModel):
    base_version: UUID | None = None
    revision: UUID | None = None
    quote_revision: UUID | None = None
    rows: list[dict] = Field(max_length=100)
    common: dict[str, str | float]


class OfferInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    issued: date
    salesOfferCompany: Literal['Entryx', 'MCPG']
    salesOfferDelivery: str = Field(max_length=200)
    salesOfferPayment: str = Field(max_length=1000)
    name: str = Field(default='', max_length=250)
    data: str = Field(default='', max_length=36_000_000)
    confirm_checks: bool = False


def calculator_door_kind(deal):
    return {'Технические': 'technical', 'Межкомнатные': 'interior', 'Разные': ''}.get(door_kind(deal), 'apartment')


def calculate_preview(value):
    try:
        if len(json.dumps(value.rows)) > 100_000:
            raise ValueError('Слишком много данных в калькуляции.')
        return calculate(value.rows, value.common)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def configure_workspace(app, crm, engine, lock):
    book = book_of(engine)

    def offer_version(deal_id):
        version = book.version(deal_id)
        quote = book.selection(deal_id)
        if not version:
            raise HTTPException(422, 'Сначала сохраните калькуляцию.')
        if not quote or version.get('quote_revision') != quote['id']:
            raise HTTPException(409, 'Просчёт изменился. Сохраните расчёт по выбранному заводу перед подготовкой КП.')
        return version

    def check_quote_revision(value, quote):
        if value.quote_revision and str(value.quote_revision) != (quote or {}).get('id'):
            raise HTTPException(409, 'Выбран другой просчёт. Откройте актуальный расчёт.')

    def active_draft(deal_id, latest, quote):
        latest = latest or {}
        draft = book.calculation_draft(deal_id, latest.get('id'))
        if draft and quote and draft.get('quote_revision', latest.get('quote_revision', quote['id'])) != quote['id']:
            return None
        return draft

    def calculator_login(request):
        agents = request.state.agents
        if agents is not None and 'manager' not in agents:
            raise HTTPException(403, 'Калькулятор доступен менеджеру.')
        return request.state.user

    def manager_deals(login):
        accounts = getattr(engine, 'accounts', None)
        return accounts.visible_deal_ids(login, role='manager') if accounts else set()

    def calculator_deal(request, deal_id):
        login = calculator_login(request)
        deal = crm.get('opportunities', deal_id)
        if not deal or (request.state.agents is not None and not owns_deal(deal, login, manager_deals(login))):
            raise HTTPException(404, 'Сделка не найдена.')
        return deal

    def owns_deal(deal, login, assigned):
        owner = deal.get('managerLogin')
        return owner == login if owner else deal['id'] in assigned

    @app.get('/api/sales/calculator/deals')
    def calculator_deals(request: Request):
        login = calculator_login(request)
        deals = crm.list('opportunities')
        assigned = manager_deals(login) if request.state.agents is not None else set()
        return [{'id': d['id'], 'name': d.get('name') or 'Без названия', 'quantity': d.get('doorsCount')}
                for d in deals if request.state.agents is None or owns_deal(d, login, assigned)]

    @app.get('/sales/calculator', include_in_schema=False)
    def calculator_page(request: Request, project: UUID | None = None):
        calculator_login(request)
        if project:
            key = str(project)
            deal = calculator_deal(request, key)
            if deal.get('stage') in ('SALES_COMPARE', 'SALES_NEGOTIATE'):
                with engine.store.lock:
                    tasks = engine.store.db.execute(
                        "SELECT id FROM task WHERE deal_id=? AND stage=? AND role='manager' AND done=0",
                        (key, deal['stage']),
                    ).fetchall()
                for (task_id,) in tasks:
                    if can_see_task(engine, task_id) and (step_of(engine.store.task_row(task_id)) or {}).get('sales_workspace'):
                        return RedirectResponse('/sales/workspace?' + urlencode({'task_id': task_id, 'agent': 'manager'}), 303)
        return FileResponse(Path(__file__).with_name('static') / 'sales-workspace.html', headers={'Cache-Control': 'no-store'})

    @app.get('/api/sales/calculator')
    def calculator_state(request: Request, project: UUID | None = None):
        login = calculator_login(request)
        deal = calculator_deal(request, str(project)) if project else {}
        key = deal.get('id')
        with lock:
            quotes = [{k: v for k, v in q.items() if k != 'terms'}
                      for q in book.quotes(key) if q['status'] == 'received'] if key else []
            return {
                'deal': {'id': key, 'name': deal.get('name') or 'Калькулятор без сделки',
                         'quantity': deal.get('doorsCount'), 'door_kind': calculator_door_kind(deal)},
                'task': {'stage': STAGES.get(deal.get('stage'), {}).get('label', '')},
                'quotes': quotes, 'quote_history': [], 'selection': book.selection(key) if key else None,
                'discount_history': book.discount_history(key) if key else [],
                'versions': book.records(key, 'calculation') if key else [], 'can_calculate': True,
                'draft_login': login, 'calculator_note': 'Предварительный расчёт. Черновик сохраняется в этом браузере.',
            }

    @app.post('/api/sales/calculator/preview')
    def calculator_preview(value: Calculation, request: Request, project: UUID | None = None):
        calculator_login(request)
        if project:
            calculator_deal(request, str(project))
        return calculate_preview(value)

    def context(request, task_id, agent, write=False, roles=None):
        login = getattr(request.state, 'user', None)
        agents = getattr(request.state, 'agents', [])
        if not login:
            raise HTTPException(401, 'Войдите в приложение')
        if agent not in PROCESS['agents'] or agents is not None and agent not in agents:
            raise HTTPException(403, 'Роль недоступна')
        row = engine.store.task_row(task_id)
        if not row or row[4] not in PROCESS['agents'][agent]['roles'] or not can_see_task(engine, task_id):
            raise HTTPException(404, 'Задача не найдена')
        step = step_of(row) or {}
        if not step.get('sales_workspace'):
            raise HTTPException(404, 'Это не задача продаж')
        if roles and row[4] not in roles:
            raise HTTPException(403, 'Это действие выполняет другой участник процесса')
        if write:
            task = crm.get('tasks', task_id)
            if not task or task.get('status') == 'DONE' or task_id not in engine.store.open_task_ids():
                raise HTTPException(409, 'Эта задача уже закрыта. Откройте актуальный шаг.')
        deal = crm.get('opportunities', row[1])
        if not deal:
            raise HTTPException(404, 'Сделка не найдена')
        return login, row, deal

    def raw(data):
        try:
            content = base64.b64decode(data, validate=True)
        except ValueError:
            raise ValueError('Файл передан с ошибкой.') from None
        if not content or len(content) > 25 * 1024 * 1024:
            raise ValueError('Выберите файл размером от 1 байта до 25 МБ.')
        return content

    def paths():
        path = Path(os.getenv('FILES_DIR') or Path(os.getenv('BRIDGE_DB') or Path(__file__).with_name('bridge.db')).parent / 'files')
        return path, os.getenv('BRIDGE_PUBLIC_URL', '').rstrip('/')

    def read_quote(name, data, deal):
        from sales_book import quote_facts
        from delivery_docs import extract
        suffix = Path(name).suffix.casefold()
        try:
            if suffix in {'.png', '.jpg', '.jpeg', '.webp', '.heic', '.heif'}:
                read = {'text': quote_ocr(name, data, getattr(engine.document_reviewer, 'vision', None))}
            else:
                read = extract(name, data)
                if suffix == '.pdf' and (read['unread'] or len(read['text'].strip()) < 20):
                    read = {'text': quote_ocr(name, data, getattr(engine.document_reviewer, 'vision', None))}
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'Файл {suffix} не прочитан. Цена не попадёт в калькулятор. '
                             'Совет: введите сумму и количество вручную или загрузите другой файл.') from exc
        facts = quote_facts(read)
        if suffix == '.txt':
            _, price = book.verify('sales_factory_quotes', name, data, deal)
            if price is None:
                raise ValueError('Цена не распознана в просчёте. Загрузите файл с итоговой суммой.')
            facts.update(price=str(price), quantity=sum(p['quantity'] for p in facts['positions']) or None,
                         **metadata(read['text']))
        else:
            try:
                facts.update(structured_quote(name, data, read['text']))
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError('Файл не сверен: позиции и итог не разобраны. Расчёт может быть неверным. '
                                 'Совет: введите сумму и количество вручную или загрузите другой файл.') from exc
        quantity = facts.get('quantity')
        planned = deal.get('doorsCount')
        facts['warnings'] = []
        if quantity and planned and quantity != float(planned):
            facts['warnings'].append(f'В просчёте {quantity} шт, в ТЗ сделки {planned} шт. Цена может быть на другое '
                                     'количество. Совет: уточните у завода, на какое количество цена.')
        return facts

    @app.post('/api/sales/workspace/quotes/preview')
    def quote_preview(value: QuotePreview, request: Request, task_id: str, agent: str):
        _, _, deal = context(request, task_id, agent, True, ('yulia',))
        try:
            content = raw(value.data)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            facts = read_quote(value.name, content, deal)
            from engine import add_bank_days
            today = datetime.now(BUSINESS_TZ).date()
            days = facts.get('file_lead_days')
            due = (add_bank_days(today, days) if facts.get('file_lead_kind') == 'business'
                   else today + timedelta(days=days)) if days else None
            return {**facts, 'file_lead_date': facts.get('file_lead_date') or (due.isoformat() if due else None),
                    'supplier_keys': factory_names(facts['supplier']) if facts.get('supplier') else []}
        except ValueError as exc:
            return JSONResponse({'detail': str(exc), 'advisory': True}, status_code=422)

    @app.post('/api/sales/workspace/discount/preview')
    def discount_preview(value: DiscountPreview, request: Request, task_id: str, agent: str):
        _, row, deal = context(request, task_id, agent, True, ('manager',))
        if (step_of(row) or {}).get('id') != 'П6/1':
            raise HTTPException(403, 'Запрос скидки доступен в переговорах.')
        try:
            return book.discount_request(deal['id'], value.budget, suggest=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get('/sales/workspace', include_in_schema=False)
    def page(request: Request, task_id: str, agent: str):
        context(request, task_id, agent)
        return FileResponse(Path(__file__).with_name('static') / 'sales-workspace.html', headers={'Cache-Control': 'no-store'})

    @app.get('/api/sales/workspace')
    def workspace(request: Request, task_id: str, agent: str):
        with lock:
            login, row, deal = context(request, task_id, agent)
            quotes = book.quotes(deal['id'])
            for quote in quotes:
                days = quote.get('calendar_days', quote.get('lead_days'))
                if not quote.get('lead_date') and isinstance(days, int) and quote.get('at'):
                    start = datetime.fromisoformat(quote['at']).astimezone(BUSINESS_TZ).date()
                    quote['lead_date'] = (start + timedelta(days=days)).isoformat()
            if row[4] not in ('yulia', 'zhenya', 'madina'):
                quotes = [{k: v for k, v in q.items() if k != 'terms'} for q in quotes]
            selection = book.latest(deal['id'], 'selection')
            versions = book.records(deal['id'], 'calculation')
            history = [{'quote_id': q['quote_id'], 'factory': q['factory'], 'price': q.get('price'),
                        'currency': q.get('currency'), 'document': q.get('document'), 'at': q['at']}
                       for q in book.quote_history(deal['id'])]
            selected = book.selection(deal['id'])
            latest = book.version(deal['id'])
            can_calculate = row[4] == 'manager' and row[2] in ('SALES_COMPARE', 'SALES_NEGOTIATE')
            draft = active_draft(deal['id'], latest, selected if row[2] == 'SALES_COMPARE' else None) if can_calculate else None
            step_id = (step_of(row) or {}).get('id')
            returned = None
            if step_id == 'П3/1':
                task = crm.get('tasks', row[0]) or {}
                body = (task.get('bodyV2') or {}).get('markdown') or ''
                returned = re.search(r'\*\*Возврат задачи — (.*?)\. Причина:\*\* ([^\n]+)', body)
            return {'deal': {'id': deal['id'], 'name': deal.get('name'), 'quantity': deal.get('doorsCount'),
                             'door_kind': calculator_door_kind(deal),
                             'requested_days': deal.get('salesRequestedProductionDays'),
                             'requested_date': deal.get('salesRequestedProductionDate')},
                    'task': {'id': row[0], 'step': step_id, 'role': row[4],
                             'return_note': returned[2] if returned else None,
                             'stage': STAGES[row[2]]['label']},
                    'quotes': quotes, 'quote_history': history, 'selection': selection, 'versions': versions,
                    'discount_history': book.discount_history(deal['id']) if row[4] in ('yulia', 'manager', 'zhenya') else [],
                    'calculation_stale': bool(selected and latest and latest.get('quote_revision') != selected['id']),
                    'can_quote': row[4] == 'yulia', 'can_calculate': can_calculate,
                    'can_select': can_calculate and row[2] == 'SALES_COMPARE',
                    'quote_progress': book.quote_progress(deal['id']) if row[4] == 'yulia' else None,
                    'can_handoff_quotes': step_id == 'П3/1' and row[0] in engine.store.open_task_ids(),
                    'draft_login': login if can_calculate or row[4] == 'yulia' else None,
                    'calculation_draft': draft,
                    'can_offer': row[4] == 'manager' and row[2] == 'SALES_NEGOTIATE',
                    'offer_fields': {key: deal.get(key) or '' for key in
                                     ('salesOfferCompany', 'salesOfferDelivery', 'salesOfferPayment')} if row[4] == 'manager' else {},
                    'calculator_note': 'Правила из бизнес-прототипа. НДС 16%, двери 10%, замки 20%; технические двери: растаможка 0% по формуле файла. Значения настраиваются на сервере.',
                    'confirmed': book.latest(deal['id'], 'confirmed'), 'register': book.latest(deal['id'], 'contract_register')}

    @app.get('/api/sales/workspace/offer-draft')
    def offer_draft(request: Request, task_id: str, agent: str, issued: date | None = None, preview: bool = False,
                    salesOfferCompany: Literal['', 'Entryx', 'MCPG'] | None = None,
                    salesOfferDelivery: str | None = Query(default=None, max_length=200),
                    salesOfferPayment: str | None = Query(default=None, max_length=1000)):
        with lock:
            _, _, deal = context(request, task_id, agent)
            version = offer_version(deal['id'])
            from urllib.parse import quote
            issued = issued or datetime.now(BUSINESS_TZ).date()
            overrides = {key: value.strip() for key, value in (
                ('salesOfferCompany', salesOfferCompany), ('salesOfferDelivery', salesOfferDelivery),
                ('salesOfferPayment', salesOfferPayment)) if value is not None}
            name, content = book.offer_document({**deal, **overrides}, version, issued)
            if preview:
                from docx import Document
                from html import escape
                from io import BytesIO
                doc = Document(BytesIO(content))
                paragraphs = ''.join(f'<p>{escape(p.text)}</p>' for p in doc.paragraphs if p.text)
                rows = ''.join('<tr>' + ''.join(f'<td>{escape(cell.text)}</td>' for cell in row.cells) + '</tr>'
                               for row in doc.tables[0].rows)
                download = '?' + escape(urlencode({'task_id': task_id, 'agent': agent, 'issued': issued.isoformat(), **overrides}))
                return HTMLResponse(
                    '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<title>Коммерческое предложение</title><style>body{font:16px system-ui;margin:24px auto;padding:0 16px;max-width:840px}'
                    'table{border-collapse:collapse;width:100%}td{padding:8px;border:1px solid #ddd}p:first-of-type{font-size:1.4rem;font-weight:bold}</style>'
                    f'<a href="{download}">Скачать Word</a>{paragraphs}<table>{rows}</table></html>',
                    headers={'Cache-Control': 'no-store'})
            return Response(content, media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                            headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name),
                                     'Cache-Control': 'no-store'})

    @app.post('/api/sales/workspace/quotes')
    def quote(value: QuoteInput, request: Request, task_id: str, agent: str):
        try:
            _, _, deal = context(request, task_id, agent, True, ('yulia',))
            facts = {}
            content = b''
            read_failure, kept = None, None

            def manual(reason):
                """Без проверки: цену и количество вводит человек. Пустую цену нулём не заменяем."""
                from decimal import Decimal
                from sales_book import number
                total = number(value.manual_total, 'Сумма по просчёту', .01) if value.manual_total else None
                quantity = value.manual_quantity
                positions = [{'name': 'Двери', 'quantity': quantity,
                              'factory_price': str((total / quantity).quantize(Decimal('.01')))}] if total and quantity else []
                marks = ['Не проверено системой'] + ([] if total else ['Цена не введена'])
                return {'price': str(total) if total else None, 'currency': None, 'quantity': quantity,
                        'positions': positions, 'warnings': [*marks, reason]}

            if value.status == 'received':
                if not value.data and value.confirm_checks and value.quote_id:
                    # Цену к уже принятому без проверки просчёту вводят позже, файл повторно не нужен.
                    kept = book.quote(deal['id'], str(value.quote_id))
                    if not kept or not kept.get('unchecked') or not kept.get('document'):
                        raise ValueError('Выберите файл просчёта.')
                    read_failure = kept.get('check_warning') or 'Проверка файла пропущена вручную'
                    facts = manual(read_failure)
                else:
                    content = raw(value.data)
                    try:
                        facts = read_quote(value.name, content, deal)
                    except ValueError as exc:
                        if not value.confirm_checks:
                            return JSONResponse({'detail': str(exc), 'advisory': True}, status_code=422)
                        read_failure = f'Проверка файла пропущена вручную: {exc}'
                        facts = manual(read_failure)
            with lock:
                login, row, deal = context(request, task_id, agent, True, ('yulia',))
                factory = value.factory.strip() or facts.get('supplier')
                if not factory:
                    raise ValueError('Укажите завод.')
                terms = {'prepaid':'Предоплата', 'postpaid':'Постоплата'}.get(value.payment_mode)
                prepayment = value.prepayment_percent if value.payment_mode == 'prepaid' else 0 if value.payment_mode == 'postpaid' else None
                if value.payment_mode == 'prepaid' and value.status == 'received' and prepayment is None:
                    raise ValueError('Укажите процент предоплаты заводу.')
                if prepayment:
                    terms = f'{terms} {prepayment:g}%'
                terms = ' · '.join(filter(None, (terms, value.terms.strip())))
                from engine import add_bank_days
                today = datetime.now(BUSINESS_TZ).date()
                days = (value.lead_date - today).days if value.lead_date else value.lead_days
                lead_kind = 'calendar' if value.lead_date else value.lead_kind
                if value.lead_date and not 0 <= days <= 3650:
                    raise ValueError('Выберите дату изготовления начиная с сегодняшнего дня, в пределах 10 лет.')
                if value.status == 'received' and (not terms or days is None):
                    missing = (['укажите срок изготовления'] if days is None else []) + (
                        ['укажите условия оплаты'] if not terms else [])
                    raise ValueError(factory + ': ' + ', '.join(missing) + '.')
                existing = next((q for q in book.quotes(deal['id']) if factory_key(q['factory']) == factory_key(factory)), None)
                if value.quote_id and existing and existing['quote_id'] != str(value.quote_id):
                    raise HTTPException(409, 'Это название уже используется в другом предложении завода.')
                identifier = str(value.quote_id or (existing or {}).get('quote_id') or uuid4())
                old = book.quote(deal['id'], identifier)
                if value.quote_id and old and old['id'] != str(value.revision):
                    raise HTTPException(409, 'Просчёт уже изменён. Обновите страницу.')
                if value.quote_id and not old:
                    raise HTTPException(404, 'Предложение не найдено')
                document, price, currency = None, None, None
                if value.status == 'received':
                    price = facts['price']
                    if price is not None:
                        from sales_book import number
                        number(price, 'Цена из просчёта', .01)
                    file_currency = facts['currency']
                    if file_currency and value.currency and file_currency != value.currency and not value.confirm_currency:
                        raise ValueError(f'В файле валюта {file_currency}, выбрана {value.currency}. Подтвердите валюту просчёта.')
                    currency = value.currency or file_currency or (old or {}).get('currency')
                    if price is not None and not currency:
                        raise ValueError('Выберите валюту: в файле она не указана однозначно.')
                    if price and value.manual_quantity and not facts.get('quantity'):
                        from decimal import Decimal
                        facts['quantity'] = value.manual_quantity
                        facts['positions'] = [{'name': 'Двери', 'quantity': value.manual_quantity,
                                               'factory_price': str((Decimal(price) / value.manual_quantity).quantize(Decimal('.01')))}]
                        facts['warnings'].append('Количество указано вручную, цена за штуку рассчитана по итогу файла.')
                    if kept:
                        document = kept['document']
                    else:
                        directory, public = paths()
                        docs = engine.save_files(deal['id'], task_id, 'sales_factory_quotes', [(value.name, content)], 'yulia', directory, public)
                        document = docs[-1]['id']
                warnings = list(facts.get('warnings', []))
                if facts.get('supplier') and factory_key(facts['supplier']) != factory_key(factory):
                    warnings.append(f'В файле поставщик {facts["supplier"]}, вы ввели «{factory}».')
                calendar_days = (add_bank_days(today, days) - today).days if days and lead_kind == 'business' else days
                file_days = facts.get('file_lead_days')
                if file_days:
                    file_calendar = ((add_bank_days(today, file_days) - today).days
                                     if facts.get('file_lead_kind') == 'business' else file_days)
                    if file_calendar != calendar_days:
                        warnings.append(f'Срок в файле в календарных днях: {file_calendar}. По карточке: {calendar_days}.')
                if facts.get('file_terms') and ' '.join(facts['file_terms'].lower().split()) != ' '.join(value.terms.lower().split()):
                    warnings.append('Условия оплаты в файле отличаются от введённых: ' + facts['file_terms'])
                requested = (step_of(row) or {}).get('discount_request') or {}
                if price and requested.get('quote_id') == identifier and currency and requested.get('currency') == currency:
                    from decimal import Decimal
                    delta = (1 - Decimal(price) / Decimal(requested['price'])) * 100
                    warnings.append(f'Изменение цены: {delta:.2f}% снижения при запросе {requested["percent"]}%.'
                                    if delta >= 0 else f'Цена выросла на {-delta:.2f}%. Запрошена скидка {requested["percent"]}%.')
                due = today + timedelta(days=calendar_days) if calendar_days is not None else None
                if due and facts.get('file_lead_date') and facts['file_lead_date'] != due.isoformat():
                    file_due = date.fromisoformat(facts['file_lead_date']).strftime('%d.%m.%Y')
                    warnings.append(f'В файле дата готовности {file_due}, в карточке — {due:%d.%m.%Y}.')
                record = book.add(deal['id'], 'quote', {'quote_id': identifier, 'factory': factory,
                    'lead_days': days, 'lead_kind': lead_kind, 'calendar_days': calendar_days,
                    'lead_date': due.isoformat() if due else None,
                    'terms': terms, 'terms_details': value.terms.strip(), 'payment_mode': value.payment_mode, 'status': value.status,
                    'prepayment_percent': prepayment,
                    'price': str(price) if price is not None else None, 'currency': currency, 'document': document,
                    'quantity': facts.get('quantity'),
                    'positions': facts.get('positions') or [], 'warnings': warnings,
                    'unchecked': bool(read_failure), 'check_warning': read_failure,
                    'remind_on': (date.today() + timedelta(days=3)).isoformat()}, login)
                if read_failure:
                    engine.store.log(deal['id'], 'doc_check_skipped',
                                     f'{login}: {value.name or "цена введена позже"}. {read_failure}'[:900])
                if old and deal.get('stage') == 'SALES_NEGOTIATE' and book.latest(deal['id'], 'selection') and (
                        book.latest(deal['id'], 'selection')['quote_id'] == identifier):
                    book.price_revision(deal, old, record)
                return record
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post('/api/sales/workspace/selection')
    def select(value: Selection, request: Request, task_id: str, agent: str):
        with lock:
            login, row, deal = context(request, task_id, agent, True, ('manager',))
            if row[2] != 'SALES_COMPARE':
                raise HTTPException(403, 'Во время переговоров обновление просчёта запрашивает Юлия.')
            quote = book.quote(deal['id'], str(value.quote_id))
            if not quote or quote['status'] != 'received':
                raise HTTPException(422, 'Выберите полученный просчёт завода')
            if quote['id'] != str(value.revision):
                raise HTTPException(409, 'Просчёт уже обновлён. Обновите страницу.')
            previous = book.latest(deal['id'], 'selection')
            if previous and previous['quote_revision'] == quote['id']:
                return previous
            with engine.store.lock:
                engine.store.db.execute('DELETE FROM sales_calculation_draft WHERE deal_id=?', (deal['id'],))
                return book.add(deal['id'], 'selection', {'quote_id': quote['quote_id'], 'quote_revision': quote['id']}, login)

    @app.post('/api/sales/workspace/calculations')
    def calculation(value: Calculation, request: Request, task_id: str, agent: str):
        try:
            with lock:
                login, row, deal = context(request, task_id, agent, True, ('manager',))
                if row[2] not in ('SALES_COMPARE', 'SALES_NEGOTIATE'):
                    raise HTTPException(403, 'Калькуляция редактируется в П4 или П6')
                if len(json.dumps(value.rows)) > 100_000:
                    raise ValueError('Слишком много данных в калькуляции.')
                latest = book.version(deal['id'])
                quote = book.selection(deal['id']) if row[2] == 'SALES_COMPARE' else None
                retry = next((v for v in book.records(deal['id'], 'calculation') if v.get('request_id') == str(value.request_id)), None)
                reason = value.reason.strip()
                if retry and (retry.get('inputs') != value.rows or retry.get('common') != value.common or
                              retry.get('reason', '') != reason):
                    raise ValueError('Этот запрос уже сохранён с другими данными.')
                if retry and (latest['id'] != retry['id'] or (quote and retry['quote_revision'] != quote['id'])):
                    return retry  # An old network retry must not overwrite a later calculation in CRM.
                if not retry and (latest or {}).get('id') != (str(value.base_version) if value.base_version else None):
                    raise HTTPException(409, 'Расчёт уже обновлён. Откройте последнюю версию.')
                if not retry:
                    if row[2] == 'SALES_COMPARE':
                        check_quote_revision(value, quote)
                        previous = latest
                        if not previous:
                            selections = book.records(deal['id'], 'selection')
                            previous = selections[-2] if len(selections) > 1 else None
                        if previous and quote and previous['quote_id'] != quote['quote_id']:
                            check_factory_positions(quote, value.rows)
                    draft = active_draft(deal['id'], latest, quote)
                    if draft and draft['revision'] != str(value.draft_revision):
                        changed_by = draft['actor']
                        changed_at = datetime.fromisoformat(draft['at']).astimezone(BUSINESS_TZ).strftime('%d.%m.%Y %H:%M')
                        raise HTTPException(409, f'Расчёт изменил {changed_by} · {changed_at}. Откройте актуальный черновик.')
                directory, public = paths()
                result = book.save_version(deal, value.rows, str(value.request_id), login, directory, public, task_id,
                                           value.common, reason)
                approval = book.latest(deal['id'], 'margin_approval')
                crm.update('opportunities', deal['id'], {'salesRevenue': result['revenue'], 'salesCost': result['cost'],
                    'salesMargin': result['margin'], 'salesNeedsMarginApproval': result['needs_approval'],
                    'salesMarginApproved': bool(approval and approval['version'] == result['id'])})
                book.margin_revision({**deal, 'salesRevenue': result['revenue'], 'salesCost': result['cost'], 'salesMargin': result['margin']}, result)
                book.close_price_recalculation(deal, result)
                return result
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post('/api/sales/workspace/calculation-draft')
    def save_calculation_draft(value: CalculationDraft, request: Request, task_id: str, agent: str):
        with lock:
            login, row, deal = context(request, task_id, agent, True, ('manager',))
            if row[2] not in ('SALES_COMPARE', 'SALES_NEGOTIATE'):
                raise HTTPException(403, 'Калькуляция редактируется при выборе завода и в переговорах.')
            if len(json.dumps(value.model_dump(mode='json'))) > 110_000:
                raise HTTPException(422, 'Слишком много данных в черновике.')
            latest = book.version(deal['id'])
            quote = book.selection(deal['id']) if row[2] == 'SALES_COMPARE' else None
            check_quote_revision(value, quote)
            base_version = str(value.base_version) if value.base_version else None
            if (latest or {}).get('id') != base_version:
                changed_at = (datetime.fromisoformat(latest['at']).astimezone(BUSINESS_TZ).strftime('%d.%m.%Y %H:%M')
                              if latest else '')
                raise HTTPException(409, f"Расчёт изменил {(latest or {}).get('actor', 'другой сотрудник')} · {changed_at}. "
                                         'Откройте актуальный расчёт.')
            current = active_draft(deal['id'], latest, quote)
            if (current or {}).get('revision') != (str(value.revision) if value.revision else None):
                if current and current['actor'] == login and current['rows'] == value.rows and current['common'] == value.common:
                    return current  # the server may already have accepted a retry before navigation
                changed_at = datetime.fromisoformat(current['at']).astimezone(BUSINESS_TZ).strftime('%d.%m.%Y %H:%M') if current else ''
                raise HTTPException(409, f"Черновик изменил {(current or {}).get('actor', 'другой сотрудник')} · {changed_at}. "
                                         'Откройте актуальный черновик.')
            return book.save_calculation_draft(deal['id'], base_version, value.rows, value.common, login,
                                               (quote or {}).get('id'))

    @app.post('/api/sales/workspace/preview')
    def preview(value: Calculation, request: Request, task_id: str, agent: str):
        context(request, task_id, agent, True, ('manager',))
        return calculate_preview(value)

    @app.post('/api/sales/workspace/offer')
    def offer(value: OfferInput, request: Request, task_id: str, agent: str):
        from sales import sales_fields
        try:
            context(request, task_id, agent, True, ('manager',))
            if bool(value.name) != bool(value.data):
                raise ValueError('Передайте имя и содержимое файла вместе.')
            content = raw(value.data) if value.data else b''
            if content and engine.document_reviewer:
                engine.document_reviewer.read(value.name, content)
            with lock:
                login, row, deal = context(request, task_id, agent, True, ('manager',))
                if row[2] != 'SALES_NEGOTIATE':
                    raise HTTPException(403, 'Эта кнопка для новой версии КП в переговорах')
                version = offer_version(deal['id'])
                approved = book.latest(deal['id'], 'margin_approval')
                if version['needs_approval'] and (not approved or approved['version'] != version['id']):
                    raise ValueError('Калькуляцию с низкой маржой должен согласовать Женя.')
                fields = sales_fields({'sales_rule': 'offer'}, {'save': True}, {**deal, 'salesNeedsMarginApproval': False},
                                      {'salesOfferDate': value.issued.isoformat(), 'salesOfferCompany': value.salesOfferCompany,
                                       'salesOfferDelivery': value.salesOfferDelivery, 'salesOfferPayment': value.salesOfferPayment},
                                      datetime.now(BUSINESS_TZ).date())
                if content:
                    try:
                        read, _ = book.verify('sales_offer', value.name, content, deal, version['contract'])
                        from doc_table import meta
                        found_date = (read.get('summary') or {}).get('date') or meta(read['text']).get('date')
                        if found_date and found_date != value.issued.strftime('%d.%m.%Y'):
                            raise ValueError(f"В файле дата КП {found_date}, в поле {value.issued.strftime('%d.%m.%Y')}.")
                    except ValueError as exc:
                        if not value.confirm_checks:
                            return JSONResponse({'detail': str(exc), 'advisory': True}, status_code=422)
                        engine.store.log(deal['id'], 'doc_check_skipped', f'{login}: {value.name}. {exc}'[:900])
                directory, public = paths()
                generated = book.offer_document({**deal, **fields}, version, value.issued)
                saved = engine.save_files(deal['id'], task_id, 'sales_offer', [generated], 'manager', directory, public)
                crm.update('opportunities', deal['id'], fields)
                book.after({'id': 'П5/1'}, {'save': True}, {**deal, **fields}, task_id, saved)
                book.close_price_recalculation(deal, version)
                return {'ok': True}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def registry_access(request):
        agents=request.state.agents
        if not request.state.user or (agents is not None and 'lawyer' not in agents):
            raise HTTPException(403,'Реестр доступен юристу и администратору')

    @app.get('/sales/register', include_in_schema=False)
    def register_page(request: Request):
        registry_access(request)
        return FileResponse(Path(__file__).with_name('static') / 'sales-register.html')

    @app.get('/api/sales/requisites')
    def company_cards(request:Request):
        from p7 import reference
        registry_access(request)
        from p7 import org
        from core_context import can_see_deal
        cards={name:reference(book,name) for name in PROCESS.get('requisites',{})}
        # Only propose data from independently confirmed contracts, never from a current draft.
        for deal_id, in engine.store.db.execute("SELECT DISTINCT deal_id FROM sales_record WHERE kind='p7_confirmation'"):
            if not can_see_deal(engine,deal_id):continue
            rec=book.latest(deal_id,'contract_register') or {}
            if rec.get('state')!='signed' or rec.get('at')!=book.latest(deal_id,'p7_confirmation')['record']:continue
            if re.search(r'тест|учеб|test',rec.get('deal_name') or '',re.I):continue
            for name,(values,source) in cards.items():
                if values or org(rec.get('supplier'))!=org(name):continue
                candidate=rec.get('supplierDetails') or {}
                if all(candidate.get(k) for k in ('bin','bank','iban','bic')):
                    cards[name]=(candidate,'Из договора № '+str(rec.get('number'))+' · проверьте и подтвердите')
        return cards

    @app.post('/api/sales/requisites')
    def save_company_card(request:Request,body:dict):
        from p7 import org
        registry_access(request)
        name=body.get('company')
        if name not in PROCESS.get('requisites',{}) or body.get('verified') is not True:
            raise HTTPException(422,'Выберите ТОО и подтвердите сверку')
        values={k:str(body.get(k) or '').strip() for k in ('bin','bank','iban','bic')}
        if not (re.fullmatch('[0-9]{12}',values['bin']) and 2<=len(values['bank'])<=160
                and re.fullmatch('KZ[A-Z0-9]{18}',values['iban']) and re.fullmatch('[A-Z0-9]{8}([A-Z0-9]{3})?',values['bic'])):
            raise HTTPException(422,'Проверьте БИН, банк, ИИК и БИК')
        with lock:
            book.add("org:"+org(name),"p7_reference",dict(values=values),request.state.user)
        return {'ok':True}

    @app.get('/api/sales/register')
    def register(request: Request):
        registry_access(request)
        def records(kind):
            # У разделённой сделки («200 из 500» и остаток) записи скопированы в обе части: в реестре заказ один раз.
            return [dict(json.loads(body), at=at, deal_id=deal_id) for deal_id, body, at in engine.store.db.execute(
                "SELECT deal_id,body,at FROM sales_record WHERE rowid IN"
                " (SELECT MIN(rowid) FROM sales_record WHERE kind=? GROUP BY body,at) ORDER BY rowid DESC LIMIT 200",
                (kind,))]

        from core_context import can_see_deal
        def visible(kind):
            return [r for r in records(kind) if can_see_deal(engine,r['deal_id'])]
        contracts=visible('contract_register')
        current={}
        for r in contracts:
            deal = engine.crm.get('opportunities', r['deal_id'])
            if deal:
                r['manager'] = engine.person(deal, 'manager')
            r['previous']=r['deal_id'] in current
            current[r['deal_id']]=True
            check=book.latest(r['deal_id'],'p7_confirmation') or {}
            r['verifiedBy']=check.get('actor') if check.get('record')==r['at'] else None
            balance=book.latest(r['deal_id'],'p7_balance') or {}
            r['restDue']=balance.get('due')
            r['advanceDue']=r.get('advanceDue') or balance.get('dates',{}).get('аванс')
            r['status']='Оригинал получен' if r.get('originals')=='Оригиналы сданы юристу' else 'Подписан ЭЦП' if r.get('originals')=='Подписано через ЭДО' else 'Оригинал ожидается' if r.get('state')=='signed' else 'Согласован'
        return {'contracts': contracts, 'confirmed': visible('confirmed')}

    @app.post('/api/sales/register/{deal_id}/confirm')
    def confirm_record(request:Request,deal_id:str,body:dict):
        from core_context import can_see_deal
        registry_access(request)
        if not can_see_deal(engine,deal_id):raise HTTPException(403,'Нет доступа к сделке')
        with lock:
            last=book.latest(deal_id,'contract_register')
            if not last or last['at']!=body.get('at'):raise HTTPException(409,'Обновите реестр')
            book.add(deal_id,'p7_confirmation',dict(record=last['at']),request.state.user)
            return {'ok':True}

    @app.post('/api/sales/register/{deal_id}/revision')
    def revision(request:Request,deal_id:str,body:dict):
        from core_context import can_see_deal
        from p7 import facts
        registry_access(request)
        if not can_see_deal(engine,deal_id):raise HTTPException(403,'Нет доступа к сделке')
        name=Path(str(body.get('name',''))).name
        if not body.get('verified') or not name.lower().endswith(('.pdf','.docx')):
            raise HTTPException(422,'Подтвердите проверку подписанного PDF или DOCX')
        try:
            data=raw(body.get('data',''))
            text=book.read(name,data)['text']
            parsed=facts(text)
        except ValueError as exc:raise HTTPException(422,str(exc)) from None
        with lock:
            last=book.latest(deal_id,'contract_register')
            if not last or last.get('state')!='signed' or last['at']!=body.get('at'):
                raise HTTPException(409,'Обновите реестр и выберите последнюю версию')
            import re
            if not last.get('number') or re.sub(r'\s','',''+last['number']).lower() not in re.sub(r'\s','',text).lower():
                raise HTTPException(422,'Нет ссылки на номер договора')
            updates={k:parsed[k] for k in ('days','expires','advance','paymentDays') if parsed.get(k)}
            if parsed.get('customerContractSum'):updates['amount']=parsed['customerContractSum']
            if not updates:raise HTTPException(422,'Не удалось извлечь изменения договора')
            saved=engine.save_files(deal_id,last['id'],'contract_revision',[(name,data)],'lawyer',*paths())
            fields={k:v for k,v in last.items() if k not in ('id','actor','at')}
            fields.update(updates,documents=[saved[0]['id']]+last.get('documents',[]))
            book.add(deal_id,'contract_register',fields,request.state.user)
            return {'ok':True}

    @app.get('/api/sales/register.xlsx')
    def export_register(request:Request):
        from openpyxl import Workbook
        w=Workbook();ws=w.active;ws.title='Договоры'
        ws.append(['Номер','Дата','Вид','Заказчик','Объект','Сумма','Аванс, %','Поставка, дней','Менеджер','Статус','Файл','БИН','Срок действия','Дата аванса','Срок остатка','Проверил','Версия','Аванс, ₸'])
        for r in register(request)['contracts']:
            vals=[r.get(k) for k in ['number','date','type','customer','deal_name','amount','advance','days','manager','status']]
            vals.append(str(request.base_url)+'files/'+r['documents'][0] if r.get('documents') else '')
            vals.extend(r.get(k) for k in ('buyerBin','expires','advanceDue','restDue','verifiedBy','at'))
            from decimal import Decimal,InvalidOperation
            try:vals.append((Decimal(str(r.get('amount')))*Decimal(str(r.get('advance')).replace(',','.'))/100).quantize(Decimal('.01')))
            except InvalidOperation:vals.append(None)
            ws.append(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in vals])
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        stream=io.BytesIO();w.save(stream)
        return Response(stream.getvalue(),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="contracts.xlsx"'})
