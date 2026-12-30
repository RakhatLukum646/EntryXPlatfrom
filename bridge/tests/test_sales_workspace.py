import base64
import copy
import io
import json
import sys
import threading
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
import test_sales_flow as fixtures
from sales_workspace import configure_workspace
from sales_book import calculate


class SalesWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.flow = fixtures.SalesFlowTests()
        self.flow.setUp(); self.addCleanup(self.flow.doCleanups)
        self.flow.finish('П1/1'); self.flow.finish('П2/1')
        app = FastAPI()
        @app.middleware('http')
        async def session(request: Request, next):
            request.state.user = request.headers.get('x-test-login', 'tester')
            role = request.headers.get('x-test-role')
            request.state.agents = [role or 'manager'] if role or request.headers.get('x-manager') else None
            return await next(request)
        configure_workspace(app, self.flow.crm, self.flow.engine, threading.Lock())
        self.client = TestClient(app); self.client.__enter__(); self.addCleanup(self.client.__exit__, None, None, None)
        self.env = patch.dict('os.environ', {'FILES_DIR': str(Path(self.flow.tmp.name) / 'files')})
        self.env.start(); self.addCleanup(self.env.stop)

    def url(self, suffix='', screen='П3/1', agent='zakupka'):
        return '/api/sales/workspace' + suffix + '?task_id=' + self.flow.row(screen)[0] + '&agent=' + agent

    def quote(self, factory='Завод А', status='received', **extra):
        text = 'Коммерческое предложение. Двери 10 шт. Итого 80 000 тенге.'
        return self.client.post(self.url('/quotes'), json={'factory':factory,'lead_days':30,'terms':'Без аванса',
            'status':status,'name':'offer.txt','data':base64.b64encode(text.encode()).decode(),**extra})

    def ready(self):
        first=self.quote().json(); self.quote('Завод Б')
        self.flow.finish('П3/1')
        response=self.client.post(self.url('/selection','П4/1','manager'),json={'quote_id':first['quote_id'],'revision':first['id']})
        self.assertEqual(response.status_code,200,response.text)
        return first

    def row_input(self, **updates):
        return {'name':'Двери','kind':'apartment','quantity':10,'factory_price':8000,'currency':'KZT','rate':1,'markup':25,'sez':False,**updates}

    def test_calculator_rounds_unit_price_before_quantity_and_shows_profit_after_vat(self):
        row = self.row_input(kind='technical', quantity=170, factory_price=23500,
                             currency='RUB', rate='5.45', markup=30, sez=True)
        result = calculate([row])
        self.assertEqual(result['rows'][0]['unit_price'], '193137.00')
        self.assertEqual(result['contract'], '32833290.00')
        self.assertEqual(result['cost'], '21772750.00')
        self.assertEqual(result['profit'], '11060540.00')
        self.assertEqual(result['profit_after_vat'], '7576900.00')
        self.assertEqual(result['margin'], '33.69')
        outside = calculate([{**row, 'sez': False}])
        self.assertEqual(outside['profit_after_vat'], outside['profit'])

    def test_factory_switch_rejects_previous_rows_and_only_previews_the_current_calculation(self):
        first = self.quote('Альфа').json()
        source = ('Коммерческое предложение\n| Наименование | Количество | Цена | Итого |\n'
                  '| Дверь Б-1 | 6 | 14000 | 84000 |\n| Дверь Б-2 | 4 | 16500 | 66000 |\nИтого 150000 тенге')
        second = self.quote('Бета', data=base64.b64encode(source.encode()).decode()).json()
        self.flow.finish('П3/1')
        selection = self.url('/selection', 'П4/1', 'manager')
        calculations = self.url('/calculations', 'П4/1', 'manager')
        drafts = self.url('/calculation-draft', 'П4/1', 'manager')
        offer = self.url('/offer-draft', 'П4/1', 'manager')
        for quote in (first, second):
            response = self.client.post(selection, json={'quote_id':quote['quote_id'], 'revision':quote['id']})
            self.assertEqual(response.status_code, 200, response.text)
            if quote is first:
                rows = [self.row_input(delivery=500)]
                original = self.client.post(calculations, json={'request_id':str(uuid4()), 'rows':rows}).json()
                draft = self.client.post(drafts, json={'base_version':original['id'], 'quote_revision':first['id'], 'rows':rows, 'common':{}})
                self.assertEqual(draft.status_code, 200, draft.text)
        self.assertEqual(self.client.get(offer).status_code, 409)
        self.assertIsNone(self.client.get(self.url('', 'П4/1', 'manager')).json()['calculation_draft'])
        self.assertEqual(self.client.post(drafts, json={'base_version':original['id'], 'quote_revision':first['id'],
                                                      'rows':rows, 'common':{}}).status_code, 409)
        request = {'request_id':str(uuid4()), 'base_version':original['id'], 'quote_revision':second['id']}
        rejected = self.client.post(calculations, json={**request, 'rows':rows})
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.flow.book.version('sale')['id'], original['id'])
        imported = [self.row_input(**item, delivery=500) for item in second['positions']]
        saved = self.client.post(calculations, json={**request, 'rows':imported})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['quote_id'], second['quote_id'])
        self.assertEqual(saved.json()['cost'], '155000.00')
        from delivery_docs import extract
        document = self.client.get(offer)
        self.assertEqual(document.status_code, 200)
        parsed = extract('offer.docx', document.content)['text']
        self.assertIn('Дверь Б-1', parsed)
        self.assertIn('Дверь Б-2', parsed)

    def test_quick_calculator_uses_same_math_and_only_opens_owned_deals(self):
        own, other = str(uuid4()), str(uuid4())
        deals = self.flow.crm.data['opportunities']
        deals[own] = {'id': own, 'name': 'Мой объект', 'stage': 'SALES_NEW', 'managerLogin': 'tester'}
        deals[other] = {'id': other, 'name': 'Чужой объект', 'stage': 'SALES_NEW', 'managerLogin': 'other'}
        manager = {'x-test-role': 'manager'}
        purchaser = {'x-test-role': 'zakupka'}
        url = '/api/sales/calculator'
        self.assertEqual([row['id'] for row in self.client.get(url + '/deals', headers=manager).json()], [own])
        self.assertEqual(self.client.get(url + '?project=' + other, headers=manager).status_code, 404)
        self.assertEqual(self.client.get(url, headers=purchaser).status_code, 403)
        self.assertEqual(self.client.get(url + '?project=' + own, headers=manager).json()['deal']['name'], 'Мой объект')
        rows = [self.row_input()]
        response = self.client.post(url + '/preview', headers=manager, json={'request_id': str(uuid4()), 'rows': rows})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), calculate(rows))

    def test_quote_requires_real_content_and_alternatives(self):
        bad=self.client.post(self.url('/quotes'),json={'factory':'Кафе','lead_days':30,'terms':'50%',
            'status':'received','name':'menu.txt','data':base64.b64encode('Меню кафе: суп и кофе. Итого 1000'.encode()).decode()})
        self.assertEqual(bad.status_code,422)
        self.assertEqual(self.quote().status_code,200)
        # Direct engine call cannot bypass the two-offer rule.
        row=self.flow.row('П3/1')
        with self.assertRaisesRegex(ValueError,'минимум двух'):
            self.flow.engine.answer(row[0],0,fields={})
        self.assertEqual(self.flow.crm.get('opportunities','sale')['stage'],'SALES_CALC')
        reason = 'Второй завод не выпускает двери этой серии'
        self.flow.engine.answer(row[0], 0, fields={'salesNoAlternative': reason})
        self.flow.engine.on_task_done(row[0])
        from appdata import card_of
        from chat_views import ChatViews
        from engine import step_of
        manager_task = self.flow.row('П4/1')
        view = ChatViews(self.flow.crm, self.flow.engine, lambda: None)
        deal = self.flow.crm.get('opportunities', 'sale')
        self.assertEqual(card_of(view, step_of(manager_task), deal, manager_task)['sales_single_quote_reason'], reason)

    def test_factory_deadline_is_saved_as_calendar_date(self):
        from datetime import datetime, timedelta
        from engine import BUSINESS_TZ

        due = datetime.now(BUSINESS_TZ).date() + timedelta(days=14)
        response = self.quote(lead_date=due.isoformat(), lead_days=None)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['lead_date'], due.isoformat())
        self.assertEqual(response.json()['calendar_days'], 14)

    def test_quote_preview_detects_payment_and_quantity_even_without_a_deadline(self):
        quote = ('Коммерческое предложение\nПоставщик: ТОО Тест Альфа\nУсловия оплаты: предоплата 50%, остаток при отгрузке\n'
                 '| Наименование | Количество | Цена | Итого |\n| Дверь А | 10 | 8000 | 80000 |\nИтого 80 000 тенге')
        for suffix in ('', '\nСрок изготовления: 40 календарных дней', '\nИзготовить до 18.08.2027'):
            payload = {'name': 'quote.txt', 'data': base64.b64encode((quote + suffix).encode()).decode()}
            response = self.client.post(self.url('/quotes/preview'), json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertEqual(data['supplier'], 'ТОО Тест Альфа')
            self.assertEqual(data['currency'], 'KZT')
            self.assertEqual(data['quantity'], 10)
            self.assertEqual(data['file_prepayment_percent'], 50)
            self.assertEqual(bool(data['file_lead_date']), bool(suffix))
            if '18.08.2027' in suffix:
                self.assertEqual(data['file_lead_date'], '2027-08-18')

    def test_excel_quote_prefills_supplier_from_a_table_cell(self):
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        sheet.append(['Поставщик:', 'ТОО Тест Альфа'])
        sheet.append(['Условия оплаты: предоплата 50%'])
        sheet.append(['Наименование', 'Количество', 'Цена', 'Итого'])
        sheet.append(['Дверь А', 10, 8000, 80000])
        sheet.append(['Итого', None, None, 80000])
        sheet.append(['Валюта тенге'])
        stream = io.BytesIO()
        book.save(stream)
        payload = {'name': 'quote.xlsx', 'data': base64.b64encode(stream.getvalue()).decode()}
        response = self.client.post(self.url('/quotes/preview'), json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data['supplier'], 'ТОО Тест Альфа')
        self.assertEqual(data['file_prepayment_percent'], 50)
        self.assertEqual(data['quantity'], 10)
        self.assertEqual(data['currency'], 'KZT')
        self.assertIsNone(data['file_lead_date'])

    def test_unreadable_quote_requires_explicit_manual_total_and_keeps_file(self):
        data = base64.b64encode(b'unreadable test content').decode()
        response = self.quote(name='offer.pdf', data=data)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertTrue(response.json()['advisory'])
        self.assertFalse(self.flow.book.quotes('sale'))
        unpriced = self.quote(name='offer.pdf', data=data, confirm_checks=True)
        self.assertEqual(unpriced.status_code, 200, unpriced.text)
        saved = unpriced.json()
        self.assertIsNone(saved['price'])  # ноль вместо цены не подставляем
        self.assertTrue(saved['unchecked'])
        self.assertIn('Цена не введена', saved['warnings'])
        later = self.quote(name='', data='', confirm_checks=True, quote_id=saved['quote_id'], revision=saved['id'],
                           manual_total='80000', manual_quantity=10, currency='KZT')
        self.assertEqual(later.status_code, 200, later.text)
        self.assertEqual(later.json()['document'], saved['document'])
        self.assertEqual(later.json()['positions'][0]['factory_price'], '8000.00')
        self.assertTrue(any(row['label'] == 'Не проверено системой' for row in self.flow.book.info('sale', 'zhenya')))
        confirmed = self.quote(name='offer.pdf', data=data, confirm_checks=True, manual_total='80000', currency='KZT',
                               quote_id=saved['quote_id'], revision=later.json()['id'])
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()['price'], '80000')
        self.assertTrue(confirmed.json()['document'])
        self.assertTrue(any(event[1] == 'doc_check_skipped' for event in self.flow.store.events('sale')))

    def test_factory_file_positions_and_mismatched_terms_are_kept(self):
        text = ('Коммерческое предложение. Срок изготовления: 40 дней.\n'
                'Условия оплаты: 50% аванс\n'
                '| Наименование | Количество | Цена за ед. | Сумма |\n'
                '| ДТ-1 | 120 | 88 000 | 10 560 000 |\n'
                '| EI60 | 30 | 132 000 | 3 960 000 |\n'
                'ИТОГО с НДС 16% за поставку 14 520 000 тенге')
        response = self.client.post(self.url('/quotes'), json={'factory': 'Лидер', 'lead_days': 20,
            'terms': 'Без аванса', 'status': 'received', 'name': 'quote.txt',
            'data': base64.b64encode(text.encode()).decode()})
        self.assertEqual(response.status_code, 200, response.text)
        quote = response.json()
        self.assertEqual(quote['price'], '14520000')
        self.assertEqual([p['quantity'] for p in quote['positions']], [120, 30])
        self.assertEqual([p['factory_price'] for p in quote['positions']], ['88000', '132000'])
        self.assertEqual(len(quote['warnings']), 3)
        self.assertTrue(any('в ТЗ сделки' in warning for warning in quote['warnings']))

    def test_gladium_short_name_preserves_quote_history(self):
        text = 'Коммерческое предложение.\nПоставщик: ООО «Гладиум-Сервис»\nИтого 80 000 тенге.'
        data = base64.b64encode(text.encode()).decode()
        preview = self.client.post(self.url('/quotes/preview'), json={'name': 'offer.txt', 'data': data})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertIn('гладиум', preview.json()['supplier_keys'])
        first = self.quote('Гладиум', data=data)
        second = self.quote('ООО «Гладиум-Сервис»', data=data)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()['quote_id'], second.json()['quote_id'])
        self.assertFalse(any('поставщик' in warning for warning in first.json()['warnings']))
        self.assertEqual(len(self.flow.book.quote_history('sale')), 2)
        different = self.quote('Лидер', data=data)
        self.assertTrue(any('поставщик' in warning for warning in different.json()['warnings']))

    def test_quote_keeps_currency_and_requires_confirmation_for_conflict(self):
        no_currency = base64.b64encode('Коммерческое предложение. Итого 80 000.'.encode()).decode()
        first = self.quote(currency='RUB', data=no_currency)
        self.assertEqual(first.status_code, 200, first.text)
        updated = self.quote(quote_id=first.json()['quote_id'], revision=first.json()['id'], data=no_currency)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()['currency'], 'RUB')
        self.assertEqual(self.quote(currency='RUB').status_code, 422)
        confirmed = self.quote(currency='RUB', confirm_currency=True, payment_mode='prepaid', prepayment_percent=25)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()['prepayment_percent'], 25)
        self.assertEqual(confirmed.json()['currency'], 'RUB')

    def test_manager_and_zhenya_see_factory_discount_in_sales_cards(self):
        from types import SimpleNamespace
        from appdata import card_of
        from engine import step_of

        self.ready()
        p4 = self.flow.row('П4/1')
        self.flow.finish('П4/1')
        self.flow.finish('П5/1')
        p6 = self.flow.row('П6/1')
        self.flow.finish('П6/1')
        p7 = self.flow.row('П7/1')
        self.flow.finish('П7/1')
        zhenya = self.flow.row('П7/3')
        quote = self.flow.book.selection('sale')
        self.flow.book.add('sale', 'quote', {**quote, 'price': '77600'})
        views = SimpleNamespace(engine=self.flow.engine, crm=self.flow.crm, pto=None)
        deal = self.flow.crm.get('opportunities', 'sale')
        for row in (p4, p6, p7, zhenya):
            card = card_of(views, step_of(row), deal, row)
            self.assertIn('−3% (80 000 → 77 600 KZT)', [item['value'] for item in card['info']])
        self.flow.book.add('sale', 'quote', {**quote, 'price': '1000', 'currency': 'RUB'})
        card = card_of(views, step_of(zhenya), deal, zhenya)
        self.assertIn('Валюта изменилась: KZT → RUB', [item['value'] for item in card['info']])
        self.assertFalse(any(item['label'].startswith('Скидка завода') for item in card['info']))

    def test_new_selected_factory_price_creates_manager_recalculation_task(self):
        selected = self.ready()
        self.flow.finish('П4/1'); self.flow.finish('П5/1')
        self.flow.finish('П6/1', option=3, fields={'discountPercent':'5'})
        discount = self.flow.row('П6/скидка')
        legacy = json.loads(discount[7])
        legacy.pop('sales_workspace')
        self.flow.store.db.execute('update task set spec=? where id=?',
                                   (json.dumps(legacy), discount[0]))
        update = self.client.post(self.url('/quotes', 'П6/скидка', 'zakupka'), json={
            'quote_id': selected['quote_id'], 'revision': selected['id'], 'factory': 'Завод А',
            'lead_days': 30, 'terms': 'Без аванса', 'status': 'received', 'name': 'updated.txt',
            'data': base64.b64encode('Коммерческое предложение. Итого 78 000 тенге.'.encode()).decode()})
        self.assertEqual(update.status_code, 200, update.text)
        recalculation = self.flow.row('П6/цена')
        self.assertIsNotNone(recalculation)
        state = self.client.get(self.url('', 'П6/1', 'manager')).json()
        self.assertTrue(state['calculation_stale'])
        self.assertEqual(len([q for q in state['quote_history'] if q['quote_id'] == selected['quote_id']]), 2)

        self.flow.book.poll(self.flow.crm.get('opportunities', 'sale'))
        self.assertIsNotNone(self.flow.row('П6/цена'))
        version = self.client.post(self.url('/calculations', 'П6/1', 'manager'), json={
            'request_id': str(uuid4()), 'base_version': state['versions'][-1]['id'],
            'rows': [self.row_input(factory_price=7800, delivery=5000)],
        })
        self.assertEqual(version.status_code, 200, version.text)
        self.assertEqual(self.flow.crm.get('tasks', recalculation[0])['status'], 'DONE')
        self.assertIsNone(self.flow.row('П6/цена'))
        self.assertIsNotNone(self.flow.row('П6/1'))

    def test_discount_can_be_declined_on_an_existing_task_without_new_quote(self):
        self.ready()
        self.flow.finish('П4/1')
        self.flow.finish('П5/1')
        selected = self.flow.book.selection('sale')
        self.flow.finish('П6/1', option=3, fields={'discountPercent':'5'})
        task = self.flow.row('П6/скидка')
        legacy = json.loads(task[7])
        legacy['options'] = legacy['options'][:1]
        self.flow.store.db.execute('update task set spec=? where id=?', (json.dumps(legacy), task[0]))
        with self.assertRaisesRegex(ValueError, 'Комментарий завода'):
            self.flow.finish('П6/скидка', option=1)
        result = self.flow.finish('П6/скидка', option=1, reason='Цена уже минимальная')
        self.assertIn('Завод не дал скидку', result['reply'])
        self.assertIsNone(self.flow.row('П6/скидка'))
        self.assertIsNone(self.flow.row('П6/цена'))
        self.assertEqual(self.flow.book.selection('sale')['id'], selected['id'])
        self.assertEqual(self.flow.crm.get('opportunities', 'sale')['stage'], 'SALES_NEGOTIATE')
        self.assertEqual(self.flow.book.latest('sale', 'discount_response')['status'], 'declined')
        history = self.client.get(self.url('', 'П6/1', 'manager')).json()['discount_history']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['quote_id'], selected['quote_id'])
        self.assertEqual(history[0]['percent'], '5')
        self.assertEqual(history[0]['comment'], 'Цена уже минимальная')
        self.assertTrue(history[0]['at'])

    def test_excel_preview_reconciles_each_sheet_and_requires_currency(self):
        from openpyxl import Workbook
        wb = Workbook()
        wb.remove(wb.active)
        for index in range(5):
            sheet = wb.create_sheet(str(index))
            padding = [None] * index
            sheet.append(['Технические двери','Помещение','Размер','Кол-во в шт',*padding,'Цена','Итого'])
            sheet.append(['ДТ-1', f'Блок {index}', '900×2100', 2,*padding,500,1000])
            sheet.append([None]* (5 + index) + [1000])
        output = io.BytesIO()
        wb.save(output)
        upload = {'name':'quote.xlsx','data':base64.b64encode(output.getvalue()).decode()}
        preview = self.client.post(self.url('/quotes/preview'), json=upload)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual((preview.json()['price'], preview.json()['quantity']), ('5000', 10))
        self.assertEqual(preview.json()['positions'][-1]['source_sheet'], '4')
        self.assertIn('Блок 4', preview.json()['positions'][-1]['name'])
        self.assertFalse(preview.json()['positions'][-1]['name'].endswith(' · 4'))
        self.assertIsNone(preview.json()['currency'])
        payload = {**upload,'factory':'Лидер','lead_days':5,'lead_kind':'business','payment_mode':'postpaid','status':'received'}
        self.assertEqual(self.client.post(self.url('/quotes'), json=payload).status_code, 422)
        first = self.client.post(self.url('/quotes'), json={**payload,'currency':'RUB'})
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(self.url('/quotes'), json={**payload,'factory':'ООО «Лидер»','currency':'RUB'})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()['quote_id'], second.json()['quote_id'])
        wb['4']['J3'] = 999
        output = io.BytesIO()
        wb.save(output)
        broken = {**upload, 'data':base64.b64encode(output.getvalue()).decode()}
        result = self.client.post(self.url('/quotes/preview'), json=broken)
        self.assertEqual(result.status_code, 422, result.text)

    def test_quote_reader_combines_tables_and_rejects_missing_page(self):
        from sales_quote_reader import structured_quote
        header = '| № | Наименование | Кол-во | Ед. | Цена | Сумма |\n'
        first = header + '| 1 | ДТ-1 | 6 | шт | 8000 | 48000 |\n'
        second = '| 2 EI60 | 2 | EI60 | 4 | шт | 9000 | 36000 | |\n'
        total = '\nВсего к оплате: 84 000 руб.\nВсего наименований 2'
        quote = structured_quote('quote.pdf', b'', first + '\n' + second + total)
        self.assertEqual((quote['quantity'], quote['price'], quote['currency']), (10, '84000', 'RUB'))
        with self.assertRaisesRegex(ValueError, '84000.*48000'):
            structured_quote('quote.pdf', b'', first + total)

    def test_heic_is_converted_before_sending_to_existing_ocr(self):
        from PIL import Image
        from pillow_heif import register_heif_opener
        from sales_quote_reader import quote_ocr
        register_heif_opener()
        data = io.BytesIO()
        Image.new('RGB', (64, 64)).save(data, format='HEIF')
        with patch('doc_reader.Vision.ocr', return_value='Прочитано') as ocr:
            from doc_reader import Vision
            self.assertEqual(quote_ocr('photo.heic', data.getvalue(), Vision('test')), 'Прочитано')
            args = ocr.call_args
            self.assertEqual(args.args[0], 'quote.jpg')
            self.assertTrue(args.args[1].startswith(b'\xff\xd8'))
            self.assertTrue(args.kwargs['layout'])

    def test_common_total_delivery_is_spread_once_and_manual_cost_is_preserved(self):
        rows = [self.row_input(quantity=4), self.row_input(quantity=6, markup=30, manual=['markup'])]
        result = calculate(rows, {'delivery_mode':'total','delivery':50000,'markup':20})
        self.assertEqual([r['delivery_per_unit'] for r in result['rows']], ['5000.00','5000.00'])
        self.assertEqual(result['rows'][1]['input']['markup'], 30)

    def test_budget_proposes_discount_with_existing_delivery_and_markup(self):
        self.ready()
        self.flow.finish('П4/1')
        self.flow.finish('П5/1')
        version = self.flow.book.version('sale')
        budget = str(int(float(version['contract'])) - 5000)
        preview = self.client.post(self.url('/discount/preview','П6/1','manager'), json={'budget':budget})
        self.assertEqual(preview.status_code, 200, preview.text)
        details = preview.json()
        self.assertGreater(float(details['percent']), 0)
        self.assertLess(float(details['target']), float(details['price']))
        self.flow.finish('П6/1', fields={'discountBudget':budget,'discountPercent':details['percent']}, option=3)
        self.assertEqual(json.loads(self.flow.row('П6/скидка')[7])['discount_request']['target'], details['target'])

    def test_quotes_read_only_for_manager_and_terms_are_hidden(self):
        self.quote(); self.flow.finish('П3/1')
        state=self.client.get(self.url('', 'П4/1','manager')).json()
        self.assertTrue(state['quotes'])
        self.assertTrue(all('terms' not in q for q in state['quotes']))
        response=self.client.post(self.url('/quotes','П4/1','manager'),json={'factory':'Х','lead_days':1,'terms':'Х','status':'waiting'})
        self.assertEqual(response.status_code,403)

    def test_version_artifact_idempotency_and_concurrent_edit_guard(self):
        self.ready(); url=self.url('/calculations','П4/1','manager')
        value={'request_id':str(uuid4()),'rows':[self.row_input()]}
        response=self.client.post(url,json=value)
        self.assertEqual(response.status_code,200,response.text)
        first=response.json()
        self.assertEqual(first['contract'],'116000.00')
        self.assertEqual(self.client.post(url,json=value).json()['id'],first['id'])
        self.assertEqual(self.client.post(url,json={**value,'request_id':str(uuid4())}).status_code,409)
        second=self.client.post(url,json={**value,'request_id':str(uuid4()),'base_version':first['id'],'rows':[self.row_input(markup=30)]})
        self.assertEqual(second.status_code,200,second.text)
        self.assertEqual(second.json()['number'],2)
        self.assertEqual(self.client.post(url,json=value).json()['id'],first['id'])
        self.assertEqual(self.flow.crm.get('opportunities','sale')['salesRevenue'],second.json()['revenue'])
        self.assertTrue(self.flow.store.docs('sale','sales_calc'))

    def test_wrong_amount_and_no_signatures_are_blocked_before_any_crm_write(self):
        self.flow.to_sign = lambda: None
        self.ready()
        self.flow.finish('П4/1')
        task=self.flow.row('П5/1')
        with self.assertRaisesRegex(ValueError,'в последнем расчёте'):
            self.flow.engine.answer(task[0],0,fields={**fixtures.OFFER_TERMS, 'salesOfferDate':'2026-12-10'},files=[('bad.txt','Коммерческое предложение. Итого 1'.encode(),'sales_offer')])
        self.assertIsNotNone(self.flow.row('П5/1'))
        self.flow.finish('П5/1');self.flow.finish('П6/1')
        self.flow.finish('П7/1');self.flow.finish('П7/2');self.flow.finish('П7/3');self.flow.finish('П7/4');self.flow.finish('П7/5')
        self.flow.engine.sales_checker = None
        with self.assertRaisesRegex(ValueError,'подписей'):
            self.flow.finish('П7/6')
        self.assertEqual(self.flow.crm.get('opportunities','sale')['stage'],'SALES_SIGN')

    def test_discount_keeps_negotiation_and_creates_separate_task(self):
        self.ready();self.flow.finish('П4/1');self.flow.finish('П5/1');self.flow.finish('П6/1')
        self.flow.finish('П7/1',option=1,reason='Торг')
        main=self.flow.row('П6/1')[0]
        result=self.flow.finish('П6/1',option=3,fields={'discountPercent':'5'})
        self.assertTrue(result['kept'])
        self.assertEqual(self.flow.row('П6/1')[0],main)
        self.assertIsNotNone(self.flow.row('П6/скидка'))
        self.assertEqual(self.flow.crm.get('opportunities','sale')['stage'],'SALES_NEGOTIATE')

    def test_calculator_per_position_thresholds_and_business_date(self):
        doors=calculate([self.row_input(markup=25)])
        locks=calculate([self.row_input(kind='lock',markup=15)])
        self.assertFalse(doors['needs_approval']);self.assertTrue(locks['needs_approval'])
        for bad in ('NaN','Infinity','-1'):
            with self.assertRaises(ValueError):calculate([self.row_input(factory_price=bad)])

    def test_delivery_modes_keep_total_and_warn_when_unknown(self):
        unit = calculate([self.row_input(delivery_mode='unit', delivery=100)])
        total = calculate([self.row_input(delivery_mode='total', delivery=1000)])
        self.assertEqual(unit['contract'], total['contract'])
        self.assertEqual(total['rows'][0]['delivery_per_unit'], '100.00')
        unknown = calculate([self.row_input(delivery_mode='unknown', delivery=1000)])
        self.assertTrue(unknown['delivery_warning'])
        self.assertEqual(unknown['rows'][0]['delivery_per_unit'], '0.00')
        self.ready()
        saved = self.client.post(self.url('/calculations', 'П4/1', 'manager'), json={
            'request_id': str(uuid4()), 'rows': [self.row_input(delivery_mode='unknown', delivery=1000)]})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertIn('0 ₸ — маржа завышена', [x['value'] for x in self.flow.book.info('sale', 'zhenya')])

    def test_offer_date_with_slashes_is_read_for_prefill(self):
        from doc_table import meta
        self.assertEqual(meta('Коммерческое предложение от 15/12/2026')['date'], '15.12.2026')

    def test_offer_does_not_use_files_from_other_slots(self):
        self.ready();self.flow.finish('П4/1')
        task=self.flow.row('П5/1')
        for files in [[('menu.txt','Меню кафе. Итого 116000'.encode(),'other')], [('menu.txt','Меню кафе. Итого 116000'.encode(),'sales_calc')]]:
            with self.assertRaises(ValueError):
                self.flow.engine.answer(task[0],0,fields={**fixtures.OFFER_TERMS, 'salesOfferDate':'2026-12-10'},files=files,files_dir=Path(self.flow.tmp.name)/'files')
        self.flow.engine.save_files('sale',task[0],'other',[('menu.txt',b'menu')],'manager',Path(self.flow.tmp.name)/'files','http://test')
        self.flow.engine.answer(task[0], 0, fields=fixtures.OFFER_TERMS, files_dir=Path(self.flow.tmp.name) / 'files')
        generated = self.flow.store.docs('sale', 'sales_offer')
        self.assertEqual(len(generated), 1)
        self.assertTrue(generated[0]['name'].endswith('.docx'))
        self.assertEqual(self.flow.store.docs('sale', 'other')[-1]['name'], 'menu.txt')

    def test_offer_draft_uses_saved_version_and_company_working_days(self):
        self.ready()
        result=self.client.post(self.url('/calculations','П4/1','manager'),json={'request_id':str(uuid4()),'rows':[self.row_input(name='Завод А — Двери · Просчёт')]}).json()
        response=self.client.get(self.url('/offer-draft','П4/1','manager')+'&issued=2026-12-08')
        self.assertEqual(response.status_code,200,response.text[:100])
        from delivery_docs import extract
        parsed=extract('offer.docx',response.content)
        self.assertIn('116 000 ₸',parsed['text'])
        self.assertIn('23.12.2026',parsed['text'])
        self.assertNotIn('Завод А',parsed['text'])
        self.assertNotIn('· Просчёт',parsed['text'])
        preview=self.client.get(self.url('/offer-draft','П4/1','manager')+'&issued=2026-12-08&preview=true')
        self.assertEqual(preview.status_code,200)
        self.assertIn('Скачать Word',preview.text)
        self.assertIn('116 000 ₸',preview.text)

    def test_calculation_draft_is_restored_and_rejects_concurrent_overwrite(self):
        self.ready()
        url = self.url('/calculation-draft', 'П4/1', 'manager')
        draft = {'rows': [self.row_input(factory_price='')], 'common': {'delivery': 5000}}
        saved = self.client.post(url, json=draft, headers={'x-test-login': 'danil'})
        self.assertEqual(saved.status_code, 200, saved.text)
        initial = saved.json()

        reopened = self.client.get(self.url('', 'П4/1', 'manager'), headers={'x-test-login': 'vlada'}).json()
        self.assertEqual(reopened['calculation_draft'], initial)
        stale = self.client.post(url, json={**draft, 'common': {'delivery': 7000}}, headers={'x-test-login': 'vlada'})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIn('danil', stale.json()['detail'])
        self.assertEqual(self.client.get(self.url('', 'П4/1', 'manager')).json()['calculation_draft']['common'],
                         {'delivery': 5000})

    def test_offer_saves_generated_file_with_prefilled_date(self):
        self.ready()
        self.flow.finish('П4/1')
        task_id = self.flow.row('П5/1')[0]
        directory = Path(self.flow.tmp.name) / 'files'
        with self.assertRaisesRegex(ValueError, 'Срок поставки'):
            self.flow.engine.answer(task_id, 0, fields={'salesOfferCompany': 'Entryx'}, files_dir=directory)
        self.flow.engine.answer(task_id, 0, fields=fixtures.OFFER_TERMS, files_dir=directory, public_url='http://test')
        self.flow.engine.on_task_done(task_id)
        offer = self.flow.book.latest('sale', 'offer')
        files = self.flow.store.docs('sale', 'sales_offer')
        self.assertEqual(offer['documents'], [files[-1]['id']])
        self.assertTrue(files[-1]['name'].endswith('.docx'))
        from delivery_docs import extract
        path = next((Path(self.flow.tmp.name) / 'files' / 'sale').glob(files[-1]['id'] + '_*'))
        rendered = extract(files[-1]['name'], path.read_bytes())['text']
        self.assertIn('Коммерческое предложение', rendered)
        self.assertNotIn('Завод А', rendered)
        self.assertNotIn('Маржа', rendered)
        self.assertIn('Поставщик: ТОО «ENTRYX»', rendered)
        self.assertEqual(offer['terms']['Срок поставки'], '45 календарных дней')
        self.assertIn('Предоплата 50%', rendered)

        url = self.url('/offer', 'П6/1', 'manager')
        revised = {'issued': offer['date'], 'salesOfferCompany': 'MCPG', 'salesOfferDelivery': '60 календарных дней',
                   'salesOfferPayment': 'Оплата после приёмки'}
        response = self.client.post(url, json=revised)
        self.assertEqual(response.status_code, 200, response.text)
        latest = self.flow.book.latest('sale', 'offer')
        document = next((directory / 'sale').glob(latest['documents'][0] + '_*'))
        text = extract('offer.docx', document.read_bytes())['text']
        self.assertIn('ТОО «MCPG»', text)
        self.assertIn('60 календарных дней', text)
        self.assertIn('Оплата после приёмки', text)
        self.assertEqual(latest['terms']['Условия оплаты'], 'Оплата после приёмки')
        self.assertEqual(self.flow.book.records('sale', 'offer')[0], offer)
        self.assertEqual(extract(files[-1]['name'], path.read_bytes())['text'], rendered)

    def test_low_margin_revision_in_p6_has_its_own_approval_and_stale_versions_cannot_pass(self):
        self.ready();self.flow.finish('П4/1');self.flow.finish('П5/1');self.flow.finish('П6/1')
        self.flow.finish('П7/1',option=1,reason='Торг')
        previous=self.flow.book.version('sale')
        result=self.client.post(self.url('/calculations','П6/1','manager'),json={'request_id':str(uuid4()),'base_version':previous['id'],'rows':[self.row_input(markup=5)]})
        self.assertEqual(result.status_code,200,result.text)
        self.assertIsNotNone(self.flow.row('П6/маржа'))
        with self.assertRaisesRegex(ValueError,'согласовать Женя'):
            self.flow.finish('П6/1')
        self.flow.finish('П6/маржа')
        with self.assertRaisesRegex(ValueError,'актуальное КП'):
            self.flow.finish('П6/1')
        self.assertEqual(self.flow.crm.get('opportunities','sale')['stage'],'SALES_NEGOTIATE')

    def test_unanswered_factory_reminder_is_created_once(self):
        self.flow.book.add('sale','quote',{'quote_id':str(uuid4()),'factory':'Завод без ответа','lead_days':30,
            'terms':'Ожидаем условия','status':'waiting','price':None,'document':None,'remind_on':'2000-01-01'})
        deal=self.flow.crm.get('opportunities','sale')
        self.flow.engine.on_deal(deal);self.flow.engine.on_deal(deal)
        reminders=[r for r in self.flow.store.open_task_ids() if (self.flow.store.task_row(r)[5] == 'П3/напоминание')]
        self.assertEqual(len(reminders),1)

    def test_registry_reference_and_transit(self):
        import json
        from p7 import reference,transit,report
        from test_p7 import CONTRACT,SPEC
        f=self.flow
        url='/api/sales/requisites'
        values=dict(company='Entryx',bin='123456789012',bank='Банк А',iban='KZ123456789012345678',bic='ABCDEFGH',verified=True)
        self.assertEqual(self.client.post(url,json=values,headers={'x-manager':'1'}).status_code,403)
        self.assertEqual(self.client.post(url,json={**values,'verified':False}).status_code,422)
        self.assertEqual(self.client.post(url,json=values).status_code,200)
        ref,source=reference(f.book,'ТОО «ENTRYX»')
        self.assertEqual(self.client.get(url).json()['Entryx'][0],ref)
        self.assertIn('CRM',source)
        deal=dict(id='sale',ourCompany='Entryx',p7Reference={'Entryx':ref},factory='A',transportRoute='X')
        text=CONTRACT.replace('Банк А','Банк: Банк А, БИК ABCDEFGH')
        def status(c):
            return report(c,SPEC,deal,{},{},'П7/1',{})['rows'][8]['state']
        self.assertEqual(status(text),'green')
        self.assertEqual(status(text.replace('123456789012','987654321012')),'red')
        self.assertEqual(status(text.replace('Банк А','Банк Б')),'red')
        self.assertEqual(status(text.replace('БИК ABCDEFGH','')),'yellow')
        self.assertEqual(transit(f.book,deal)[0],7)
        db=f.store.db
        history=[]
        for i,days in enumerate([4,7,20,24]):
            history.append(dict(deal,id=str(i),name='Тест' if i==3 else 'Дом',deliveredDate=f'2026-01-{days+1:02}',transportRoute='Y' if i==2 else 'X'))
            db.execute('INSERT INTO truck(id,load_date,data,composed,home,no,capacity) VALUES (?,?,?,1,1,1,1)',(str(i),'2026-01-01',json.dumps(dict(stops=[dict(deal=str(i))]))))
        with patch.object(f.book.crm,'list',return_value=history):
            self.assertEqual(transit(f.book,deal)[0],6)

    def test_legal_revision_requires_current_record_and_confirmation(self):
        from test_delivery_docs import docx_bytes
        f=self.flow
        f.book.add('sale','contract_register',dict(number='Т-1/2026',state='signed',days='45',documents=[]))
        url='/api/sales/register/sale/'
        last=f.book.latest('sale','contract_register')
        token={'at':last['at']}
        self.assertEqual(self.client.post(url+'confirm',json=token,headers={'x-manager':'1'}).status_code,403)
        self.assertEqual(self.client.post(url+'confirm',json=token).status_code,200)
        text='Дополнительное соглашение к договору № Т-1/2026. Срок поставки 60 дней.'
        data=dict(**token,verified=True,name='ТЕСТ.docx',data=base64.b64encode(docx_bytes(text)).decode())
        res=self.client.post(url+'revision',json=data)
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(self.client.post(url+'revision',json=data).status_code,409)
        self.assertEqual([r['days'] for r in f.book.records('sale','contract_register')],['45','60'])

    def test_paper_originals_are_a_separate_legal_task_and_update_register(self):
        self.ready();self.flow.finish('П4/1');self.flow.finish('П5/1');self.flow.finish('П6/1')
        for step in ('П7/1','П7/2','П7/3','П7/4','П7/5'):self.flow.finish(step)
        self.flow.finish('П7/6',{'salesSignMethod':'Бумажное подписание','salesOriginals':'Сканы есть, оригиналы ожидаются'})
        self.assertIsNotNone(self.flow.row('П7/оригиналы'))
        self.assertEqual(self.flow.crm.get('opportunities','sale')['stage'],'SVERKA')
        self.flow.finish('П7/оригиналы')
        self.assertEqual(self.flow.book.latest('sale','contract_register')['originals'],'Оригиналы сданы юристу')

    def test_contract_approvers_see_offer_total_once_and_revenue_separately(self):
        from types import SimpleNamespace
        from appdata import card_of
        from engine import step_of
        self.ready();self.flow.finish('П4/1');self.flow.finish('П5/1');self.flow.finish('П6/1');self.flow.finish('П7/1')
        deal=self.flow.crm.get('opportunities','sale')
        views=SimpleNamespace(engine=self.flow.engine,crm=self.flow.crm,pto=None)
        for key in ('П7/2','П7/3'):
            row=self.flow.row(key)
            card=card_of(views,step_of(row),deal,row)
            self.assertEqual([i['value'] for i in card['info'] if i['label']=='Сумма КП, ₸'],['116 000'])
            self.assertEqual([i['value'] for i in card['info'] if i['label']=='Выручка, ₸'],['100 000'])
        for key in ('П7/2', 'П7/3', 'П7/4'):
            self.flow.finish(key)
        lawyer = self.flow.row('П7/5')
        card = card_of(views, step_of(lawyer), self.flow.crm.get('opportunities', 'sale'), lawyer)
        self.assertEqual({a['step'] for a in card['sales_approvals']}, {'П7/2', 'П7/3', 'П7/4'})

    def test_sales_reply_return_and_document_history(self):
        from types import SimpleNamespace
        from appdata import card_of
        from engine import money, step_of
        self.assertEqual(money('6114163.39'), '6 114 163,39')
        self.ready()
        result = self.flow.finish('П4/1')
        self.assertNotIn('При низкой марже', result['reply'])
        self.flow.finish('П5/1')
        offer = self.flow.row('П6/1')
        views = SimpleNamespace(engine=self.flow.engine, crm=self.flow.crm, pto=None)
        card = card_of(views, step_of(offer), self.flow.crm.get('opportunities', 'sale'), offer)
        self.assertEqual(len(card['sales_offers']), 1)
        self.assertEqual(len(card['sales_offers'][0]['docs']), 1)
        self.flow.finish('П6/1')
        self.flow.finish('П7/1')
        self.flow.finish('П7/2')
        self.flow.finish('П7/3', option=1, reason='Изменить срок поставки')
        replacement = self.flow.row('П7/1')
        body = self.flow.crm.get('tasks', replacement[0])['bodyV2']['markdown']
        self.assertIn('Изменить срок поставки', body)
        returned_card = card_of(views, step_of(replacement), self.flow.crm.get('opportunities', 'sale'), replacement)
        self.assertEqual(returned_card['return_note']['reason'], 'Изменить срок поставки')

    def test_low_margin_reply_matches_approval_task(self):
        self.ready()
        result = self.flow.finish('П4/1', fields={'salesRevenue': '100000', 'salesCost': '95000'})
        self.assertIn('Женя получил задачу', result['reply'])
        self.assertIsNotNone(self.flow.row('П4/2'))
