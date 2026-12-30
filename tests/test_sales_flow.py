"""Sales P1–P7 uses the existing cards and flows into the existing purchasing process."""
import sys
import tempfile
import json
from decimal import Decimal
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "bridge"), str(Path(__file__).resolve().parent)]
from engine import Engine, Store, STAGES, PROCESS, step_of, options_of, BUSINESS_TZ
from sales import sales_fields
from test_target_flow import MemoryCRM
from sales_book import book_of

OFFER_TERMS = {'salesOfferCompany': 'Entryx', 'salesOfferDelivery': '45 календарных дней',
               'salesOfferPayment': 'Предоплата 50%, остаток при отгрузке'}


class SalesFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.crm = MemoryCRM({"id": "sale", "name": "Тест продаж", "stage": "SALES_NEW",
                              "salesContactName": "Иван", "salesContactPhone": "+77000000000"})
        self.store = Store(Path(self.tmp.name) / "bridge.db")
        self.addCleanup(self.store.db.close)
        self.engine = Engine(self.crm, None, self.store)
        self.addCleanup(self.engine.draft_pool.shutdown, wait=True, cancel_futures=True)
        self.book = book_of(self.engine)
        self.store.db.execute('CREATE TABLE IF NOT EXISTS doc_seal(sha TEXT PRIMARY KEY,status TEXT,result TEXT,error TEXT,at TEXT)')
        class Signatures:
            seal_client = True
            def start_seal(checker, name, data, both):
                from doc_check import sha
                self.store.db.execute('INSERT OR REPLACE INTO doc_seal VALUES(?,?,?,?,?)',
                    (sha(data),'done',json.dumps({'supplier_signature':'yes','customer_signature':'yes'}),'','now'))
                self.store.db.commit()
            def seal(checker, digest):return {'status':'done','ok':True}
        self.engine.sales_checker = Signatures()
        self.engine.on_deal(self.crm.get("opportunities", "sale"))

    def row(self, screen):
        return next((self.store.task_row(t) for t in self.store.open_task_ids()
                     if (step_of(self.store.task_row(t)) or {}).get("id") == screen), None)

    def finish(self, screen, fields=None, option=0, reason=None, files=True, file_texts=None):
        row = self.row(screen)
        self.assertIsNotNone(row, screen)
        step = step_of(row)
        values = {}
        deal = self.crm.get('opportunities', 'sale')
        for f in step.get("fields", []):
            if not f.get("required", True):
                continue
            if f["key"] == "salesDoorType" and (deal.get("salesDoorType")
                                                or self.engine.suggested(step, deal).get("salesDoorType")):
                continue
            values[f["key"]] = ("+77000000000" if f.get("format") == "phone" else
                                f["choices"][0] if f.get("choices") else
                                date.today().isoformat() if f.get("type") == "date" else
                                str(max(f.get("min", 0), 10)) if f.get("type") == "number" else "Тест")
        values.update(fields or {})
        if screen == 'П7/5' and 'salesContractRegistry' not in (fields or {}):
            values['salesContractRegistry'] = '1'
        if screen == 'П1/1':
            values['gisLink'] = 'https://2gis.kz/astana/geo/123456'
        if screen == 'П3/1':
            for factory in ('Завод А','Завод Б'):
                self.book.add('sale','quote',{'quote_id':factory,'factory':factory,'lead_days':30,'terms':'Без аванса','status':'received','price':'100000','document':'fixture'})
        if screen == 'П4/1' and option == 0:
            quote=self.book.quotes('sale')[0]
            self.book.add('sale','selection',{'quote_id':quote['quote_id'],'quote_revision':quote['id']})
            revenue=Decimal((fields or {}).get('salesRevenue','100000'));cost=Decimal((fields or {}).get('salesCost','80000'))
            self.book.save_version(self.crm.get('opportunities','sale'),[{'name':'Двери','kind':'apartment','quantity':10,
                'factory_price':str(cost/10),'currency':'KZT','rate':1,'markup':str((revenue/cost-1)*100),'sez':False}],
                str(__import__('uuid').uuid4()),'manager',Path(self.tmp.name)/'files','http://test',row[0])
        upload = options_of(step)[option].get("upload") or []
        upload = [upload] if isinstance(upload, str) else upload
        if screen == 'П4/1' and 'sales_factory_spec' in (file_texts or {}):
            upload = ['sales_factory_spec']  # simulate an older client explicitly sending the retired slot
        total=(self.book.version('sale') or {}).get('contract','116000')
        selected = self.book.selection('sale') if screen == 'П4/1' else None
        factory_spec = (f"Спецификация завода {selected['factory']}. Двери {values.get('doorsCount') or self.crm.get('opportunities', 'sale').get('doorsCount') or 10} шт. "
                        f"Итого {selected['price']}") if selected else ''
        content={'sales_tz':'Техническое задание заказчика. Двери квартирные. Количество 10 шт.',
                 'sales_factory_spec':factory_spec,
                 'sales_offer':'Коммерческое предложение. Двери 10 шт. Итого '+total,
                 'sales_spec_draft':'Спецификация № 1. Двери 10 шт. Итого '+total,
                 'spec':'Спецификация № 1. Двери 10 шт. Итого '+total}
        content.update(file_texts or {})
        contract='Договор поставки № 1\nПоставщик ТОО ENTRYX и Покупатель ТОО Тест. Предмет договора: поставка дверей.\nСумма договора: '+total+' тенге.\nИтого '+total
        attachments = [(kind + '.txt',content.get(kind,contract).encode('utf-8'),kind) for kind in upload] if files else []
        result = self.engine.answer(row[0], option, checks=step.get('checks',[]) if option==0 else [], fields=values, files=attachments, reason=reason,
                                    files_dir=Path(self.tmp.name) / "files", public_url="http://test")
        if not result.get("kept"):
            self.engine.on_task_done(row[0])
        return result

    def to_compare(self):
        self.finish('П1/1')
        self.finish('П2/1')
        self.finish('П3/1')

    def to_sign(self):
        self.to_compare()
        self.finish('П4/1', {"salesRevenue": "100000", "salesCost": "80000"})
        self.finish('П5/1')
        self.finish('П6/1')

    def test_manager_can_confirm_unreadable_factory_spec_without_removing_the_check(self):
        from core_context import Advisory, advisory_ok

        self.to_compare()
        with self.assertRaisesRegex(Advisory, 'Не удалось прочитать весь документ'):
            self.finish('П4/1', file_texts={'sales_factory_spec': ' '})
        self.assertIsNotNone(self.row('П4/1'))
        self.assertFalse(self.store.docs('sale', 'sales_factory_spec'))
        token = advisory_ok.set(True)
        try:
            self.finish('П4/1', file_texts={'sales_factory_spec': ' '})
        finally:
            advisory_ok.reset(token)
        self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'SALES_OFFER')
        self.assertTrue(self.store.docs('sale', 'sales_factory_spec'))
        self.assertTrue(any(kind == 'doc_check_skipped' and 'Не удалось прочитать' in text
                            for _, kind, text in self.store.events('sale')))

    def test_p7_draft_mismatch_can_be_confirmed_without_approving_reviewers(self):
        from core_context import Advisory, advisory_ok

        self.to_sign()
        files = {'sales_spec_draft': 'Спецификация № 1. Двери 10 шт. Итого 93000'}
        with self.assertRaises(Advisory):
            self.finish('П7/1', file_texts=files)
        self.assertIsNotNone(self.row('П7/1'))
        self.assertFalse(self.store.docs('sale', 'sales_spec_draft'))
        token = advisory_ok.set(True)
        try:
            self.finish('П7/1', file_texts=files)
        finally:
            advisory_ok.reset(token)
        self.assertTrue(self.store.docs('sale', 'sales_spec_draft'))
        self.assertTrue(self.book.latest('sale', 'p7_checked')['blocked'])
        self.assertTrue(any(kind == 'doc_check_skipped' for _, kind, _ in self.store.events('sale')))
        self.assertIsNotNone(self.row('П7/3'))

    def test_complete_sale_goes_to_existing_sverka_with_same_deal_and_signed_docs(self):
        from appdata import answers_of
        from chat_views import ChatViews

        self.to_sign()
        self.finish('П7/1')
        task_id = self.row('П7/2')[0]
        expected = ['На этом шаге ещё ждём: Женя, Самал.', 'На этом шаге ещё ждём: Самал.']
        replies = []
        for screen in ('П7/2', 'П7/3'):
            replies.append(self.finish(screen)['reply'])
            self.assertIsNone(self.row('П7/5'))
        self.assertEqual(replies, expected)
        self.store.db.execute('UPDATE answer SET reply=? WHERE task_id=?',
                              ('На этом шаге ещё ждём: Женя (П7/3), Самал (П7/4).', task_id))
        view = ChatViews(self.crm, self.engine, lambda: None)
        replies = answers_of(view, self.crm.get('opportunities', 'sale'), ['madina'])
        self.assertEqual(replies[0]['reply'], expected[0])
        self.finish('П7/4')
        self.finish('П7/5')
        self.finish('П7/6', {"needCustomerAdvance": "Не нужен"})
        deal = self.crm.get('opportunities', 'sale')
        self.assertEqual(deal['stage'], 'SVERKA')
        self.assertTrue(deal['salesSigned'])
        self.assertTrue(self.store.docs('sale', 'contract'))
        self.assertTrue(self.store.docs('sale', 'spec'))
        self.assertEqual(len(self.crm.list('opportunities')), 1)
        self.assertIsNone(self.row('1/1'))  # no repeated upload task from the legacy entry
        self.assertTrue(any(r[0] for r in self.store.db.execute("select id from task where stage='SVERKA' and done=0")))

    def test_signed_sales_files_pass_to_yulia_after_one_wait_for_both_checks(self):
        from doc_check import Checker

        class Seal:
            def check(self, name, data):
                return {'customer_signature': 'yes', 'supplier_signature': 'yes', 'customer_stamp': 'yes'}

        self.to_sign()
        for screen in ('П7/1', 'П7/2', 'П7/3', 'П7/4', 'П7/5'):
            self.finish(screen)
        total = self.book.version('sale')['contract']
        contract = ('Договор поставки № 1\nПоставщик ТОО ENTRYX и Покупатель ТОО Тест. '
                    'Предмет договора: поставка дверей.\nСумма договора: ' + total + ' тенге.\nИтого ' + total)
        spec = 'Спецификация № 1. Двери 10 шт. Итого ' + total
        checker = Checker(self.store, None, Seal())
        self.engine.sales_checker = checker
        try:
            digests = [checker.start_seal(name, data.encode(), True)['sha'] for name, data in
                       (('contract.txt', contract), ('spec.txt', spec))]
            self.assertTrue(all(checker.wait_seal(digest, 5)['status'] == 'done' for digest in digests))
            self.finish('П7/6', {'needCustomerAdvance': 'Не нужен'})
            self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'SVERKA')
            self.assertEqual(self.row('1/2a')[4], 'yulia')
        finally:
            checker.pool.shutdown(wait=True)

    def test_supply_contract_with_specification_reference_matches_p7_contract_slot(self):
        deal = self.crm.get('opportunities', 'sale')
        contract = ("ДОГОВОР ПОСТАВКИ № Т-1/2026 от 14.12.2026\n"
                    "Покупатель ТОО Заказчик и Поставщик ТОО ENTRYX.\n"
                    "1. Предмет: поставка дверей по спецификации (приложение 1).\n"
                    "2. Цена: 20 380 544,64 тенге.\n"
                    "3. Оплата: в течение 15 дней после поставки.\n")
        specification = ("СПЕЦИФИКАЦИЯ от 14.12.2026\n"
                         "Приложение 1 к договору поставки Т-1/2026.\n"
                         "Итого: 20 380 544,64 тенге.\n")
        self.book.verify('sales_contract_draft', 'contract.txt', contract.encode(), deal)
        self.book.verify('sales_spec_draft', 'spec.txt', specification.encode(), deal)
        with self.assertRaisesRegex(ValueError, 'Это не договор'):
            self.book.verify('sales_contract_draft', 'spec.txt', specification.encode(), deal)

    def test_p7_generic_confirmation_cannot_replace_manual_signature_review(self):
        from core_context import SignatureReview, advisory_ok, signature_reviewed

        self.to_sign()
        for screen in ('П7/1', 'П7/2', 'П7/3', 'П7/4', 'П7/5'):
            self.finish(screen)
        self.engine.sales_checker = None
        generic = advisory_ok.set(True)
        try:
            with self.assertRaises(SignatureReview):
                self.finish('П7/6')
            self.assertIsNotNone(self.row('П7/6'))
            manual = signature_reviewed.set(True)
            try:
                self.finish('П7/6', {'needCustomerAdvance': 'Не нужен'})
            finally:
                signature_reviewed.reset(manual)
            self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'SVERKA')
        finally:
            advisory_ok.reset(generic)

    def test_low_margin_waits_for_zhenya_and_is_reset_by_new_calculation(self):
        self.to_compare()
        self.finish('П4/1', {"salesRevenue": "100000", "salesCost": "95000"})
        self.assertEqual(self.crm.get('opportunities', 'sale')['salesMargin'], '5.00')
        self.assertIsNone(self.row('П5/1'))
        self.assertEqual(self.row('П4/2')[4], 'zhenya')
        self.finish('П4/2')
        self.assertIsNotNone(self.row('П5/1'))
        self.finish('П5/1', option=1, reason='Новая цена')
        self.finish('П4/1', {"salesRevenue": "100000", "salesCost": "96000"})
        self.assertFalse(self.crm.get('opportunities', 'sale')['salesMarginApproved'])
        self.assertIsNotNone(self.row('П4/2'))

    def test_old_customer_invoice_after_sales_is_upgraded_without_blocking_purchasing(self):
        self.to_sign()
        for screen in ('П7/1', 'П7/2', 'П7/3', 'П7/4', 'П7/5'):
            self.finish(screen)
        self.finish('П7/6', {'needCustomerAdvance': 'Нужен'})
        row = self.row('П7/аванс')
        self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'SVERKA')
        import json
        legacy = {'role': 'manager', 'card': '1б', 'when': 'needCustomerAdvance',
                  'task': 'Выставить счёт на аванс', 'blocking': True}
        self.store.db.execute('update task set spec=?, blocking=1 where id=?', (json.dumps(legacy), row[0]))
        self.engine.upgrade()
        refreshed = self.store.task_row(row[0])
        self.assertEqual(step_of(refreshed)['id'], 'П7/аванс')
        self.assertFalse(refreshed[6])
        with self.assertRaisesRegex(ValueError, 'Загрузите файл'):
            self.engine.answer(row[0], 0)

    def test_missing_tz_cannot_close_qualification(self):
        self.finish('П1/1')
        with self.assertRaises(ValueError):
            self.finish('П2/1', files=False)
        self.assertIsNotNone(self.row('П2/1'))

    def test_customer_tz_comment_is_optional_but_apartment_render_is_required(self):
        self.crm.update('opportunities', 'sale', {'techDoors': False, 'salesDoorType': 'Квартирные'})
        self.finish('П1/1')
        row = self.row('П2/1')
        legacy = json.loads(row[7])
        legacy.pop('optional_docs')
        legacy['fields'] = [field for field in legacy['fields'] if field['key'] != 'techDoors']
        legacy['options'][0].pop('slot')
        self.store.db.execute('update task set spec=? where id=?', (json.dumps(legacy), row[0]))
        step = step_of(self.row('П2/1'))
        self.assertIn('sales_render', step['optional_docs'])
        self.assertTrue(options_of(step)[0]['slot'])
        with self.assertRaisesRegex(ValueError, 'рендер'):
            self.finish('П2/1')
        row = self.row('П2/1')
        self.engine.answer(row[0], 0, fields={
            'salesTzSource': 'От заказчика', 'doorsCount': '10', 'salesRequestedProductionDays': '10'},
            files=[('tz.txt', 'Техническое задание заказчика'.encode(), 'sales_tz'),
                   ('render.png', b'fixture', 'sales_render')],
            files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.engine.on_task_done(row[0])
        self.assertIsNotNone(self.row('П3/1'))
        self.assertEqual({d['kind'] for d in self.store.docs('sale') if d['task_id'] == row[0]}, {'sales_tz', 'sales_render'})

    def test_optional_render_for_technical_doors_is_saved_with_tz(self):
        self.finish('П1/1')
        row = self.row('П2/1')
        self.engine.answer(row[0], 0, fields={
            'techDoors': 'Технические', 'salesTzSource': 'От заказчика', 'doorsCount': '10', 'salesRequestedProductionDays': '10'},
            files=[('tz.txt', 'Техническое задание заказчика'.encode(), 'sales_tz'),
                   ('render.png', b'fixture', 'sales_render')],
            files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.assertEqual({d['kind'] for d in self.store.docs('sale') if d['task_id'] == row[0]}, {'sales_tz', 'sales_render'})

    def test_mixed_doors_need_counts_and_render_only_for_apartment_or_interior(self):
        self.finish('П1/1', fields={'salesDoorType': 'Разные'})
        with self.assertRaisesRegex(ValueError, 'какие типы дверей'):
            self.finish('П2/1', fields={'salesDoorType': 'Разные', 'salesDoorsTechnical': '0'})
        with self.assertRaisesRegex(ValueError, 'рендер'):
            self.finish('П2/1', fields={'salesDoorType': 'Разные', 'salesDoorsTechnical': '4', 'salesDoorsInterior': '6'})
        self.finish('П2/1', fields={'salesDoorType': 'Разные', 'salesDoorsTechnical': '10'})
        deal = self.crm.get('opportunities', 'sale')
        self.assertEqual(deal['salesDoorType'], 'Разные')
        self.assertTrue(deal['techDoors'])
        self.assertNotIn('salesDoorsTechnical', deal)
        self.assertEqual(self.engine.sales_mix('sale'), {'salesDoorsTechnical': '10'})

    def test_interior_doors_require_render_and_are_priced_like_apartment(self):
        from sales_book import calculate
        self.finish('П1/1', fields={'salesDoorType': 'Межкомнатные'})
        with self.assertRaisesRegex(ValueError, 'рендер'):
            self.finish('П2/1')
        row = {'name': 'Двери', 'quantity': 10, 'factory_price': '100', 'currency': 'USD', 'rate': 500, 'sez': False}
        interior, apartment = calculate([{**row, 'kind': 'interior'}]), calculate([{**row, 'kind': 'apartment'}])
        for key in ('contract', 'cost', 'margin'):
            self.assertEqual(interior[key], apartment[key])

    def test_legacy_p1_asks_only_address_and_map_and_missing_door_type_moves_to_p2(self):
        self.crm.update('opportunities', 'sale', {'salesContactName': '', 'salesContactPhone': ''})
        row = self.row('П1/1')
        saved = json.loads(row[7])
        saved['fields'].append({'key': 'salesContactPhone', 'label': 'Телефон'})
        self.store.db.execute('update task set spec=? where id=?', (json.dumps(saved), row[0]))
        updated = step_of(self.row('П1/1'))
        self.assertEqual([field['key'] for field in updated['fields']],
                         ['salesDoorType', 'salesContactName', 'salesContactPhone', 'doorsCount', 'objectAddress', 'gisLink'])
        self.finish('П1/1')
        self.assertIsNotNone(self.row('П2/1'))
        with self.assertRaisesRegex(ValueError, 'Не заполнено: Тип дверей'):
            self.finish('П2/1', fields={'salesDoorType': ''})
        self.finish('П2/1', fields={'techDoors': 'Технические'})
        self.assertTrue(self.crm.get('opportunities', 'sale')['techDoors'])

    def test_factory_spec_must_match_selected_factory_and_quote_amount(self):
        self.to_compare()
        with self.assertRaisesRegex(ValueError, 'Метпром.*выбран Завод А'):
            self.finish('П4/1', file_texts={'sales_factory_spec':
                'Спецификация завода Метпром. Двери 10 шт. Итого 96000'})
        with self.assertRaisesRegex(ValueError, 'Сумма спецификации.*выбранный просчёт'):
            self.finish('П4/1', file_texts={'sales_factory_spec':
                'Спецификация завода Завод А. Двери 10 шт. Итого 96000'})
        with self.assertRaisesRegex(ValueError, 'В спецификации 9 шт'):
            self.finish('П4/1', file_texts={'sales_factory_spec':
                'Спецификация завода Завод А. Двери 9 шт. Итого 100000'})
        self.assertIsNotNone(self.row('П4/1'))
        self.assertIsNone(self.row('П5/1'))

    def test_factory_spec_currency_must_match_quote(self):
        self.to_compare()
        quote = self.book.quotes('sale')[0]
        revised = self.book.add('sale', 'quote', {**{k: v for k, v in quote.items() if k not in ('id', 'actor', 'at')},
            'currency': 'USD'})
        self.book.add('sale', 'selection', {'quote_id': revised['quote_id'], 'quote_revision': revised['id']})
        with self.assertRaisesRegex(ValueError, 'валюта KZT.*USD'):
            self.book.verify_factory_spec(self.crm.get('opportunities', 'sale'),
                {'text': 'Спецификация завода Завод А. Двери 10 шт. Итого 100000 тенге', 'summary': {}}, '100000')

    def test_own_tz_requires_requirements(self):
        self.finish('П1/1')
        with self.assertRaisesRegex(ValueError, 'Требования заказчика'):
            self.finish('П2/1', fields={'salesTzSource': 'Составляю сам', 'salesBudget': '100000',
                                        'salesDoorsChoice': 'Двери', 'salesReplacements': 'Без замен'})

    def test_saved_step_draft_is_visible_after_reopening(self):
        from types import SimpleNamespace
        from appdata import card_of
        row = self.row('П1/1')
        self.store.set_draft(row[0], {'objectAddress': 'Астана, тестовая улица 1'})
        reopened = Store(Path(self.tmp.name) / 'bridge.db')
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.draft(row[0])['objectAddress'], 'Астана, тестовая улица 1')
        views = SimpleNamespace(engine=self.engine, crm=self.crm, pto=None)
        card = card_of(views, step_of(row), self.crm.get('opportunities', 'sale'), row)
        self.assertEqual(next(f['value'] for f in card['fields'] if f['key'] == 'objectAddress'),
                         'Астана, тестовая улица 1')

    def test_contract_rejection_closes_old_approvals_and_starts_fresh_cycle(self):
        self.to_sign()
        self.finish('П7/1')
        self.finish('П7/2')
        old_ids = {self.row(s)[0] for s in ('П7/3', 'П7/4')}
        self.finish('П7/3', option=1, reason='Изменить срок оплаты')
        self.assertIsNotNone(self.row('П7/1'))
        self.assertIsNone(self.crm.get('opportunities', 'sale').get('salesManagerReviewed'))
        self.assertTrue(all(self.crm.get('tasks', t)['status'] == 'DONE' for t in old_ids))
        self.assertIsNone(self.row('П7/5'))
        self.finish('П7/1')
        self.assertIsNone(self.row('П7/2'))
        self.assertTrue(all(self.row(s) is not None for s in ('П7/3', 'П7/4')))
        self.assertTrue(all(self.row(s)[0] not in old_ids for s in ('П7/3', 'П7/4')))

    def test_offer_date_and_contract_number_are_checked_against_files(self):
        self.to_compare(); self.finish('П4/1')
        row = self.row('П5/1')
        amount = self.book.version('sale')['contract']
        with self.assertRaisesRegex(ValueError, 'В файле дата КП'):
            self.engine.answer(row[0], 0, fields={**OFFER_TERMS, 'salesOfferDate': '2026-12-15'},
                files=[('offer.txt', f'Коммерческое предложение от 14.12.2026. Итого {amount}'.encode(), 'sales_offer')],
                files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.finish('П5/1'); self.finish('П6/1'); self.finish('П7/1')
        for key in ('П7/2', 'П7/3', 'П7/4'):
            self.finish(key)
        with self.assertRaisesRegex(ValueError, 'В файле номер договора 1'):
            self.finish('П7/5', fields={'salesContractRegistry': 'Т-99/2026'})

    def test_open_offer_task_removes_old_checkbox_and_still_checks_total(self):
        self.to_compare()
        self.finish('П4/1')
        row = self.row('П5/1')
        legacy = json.loads(row[7])
        old_check = 'Сумму КП сверил с последней калькуляцией'
        legacy['checks'] = [old_check]
        self.store.db.execute('update task set spec=? where id=?', (json.dumps(legacy), row[0]))
        self.assertEqual(step_of(self.row('П5/1'))['checks'], [])
        with self.assertRaisesRegex(ValueError, 'Не нашёл итог КП'):
            self.engine.answer(row[0], 0, checks=[old_check],
                fields={**OFFER_TERMS, 'salesOfferDate': date.today().isoformat()},
                files=[('offer.txt', 'Коммерческое предложение без итоговой суммы'.encode(), 'sales_offer')],
                files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.finish('П5/1')
        self.assertIsNotNone(self.row('П6/1'))

    def test_contact_keeps_task_and_reschedules_both_crm_and_store(self):
        self.to_sign()
        self.finish('П7/1', option=1, reason='Заказчик уточняет условия')
        task_id = self.row('П6/1')[0]
        result = self.finish('П6/1', option=1, fields={'salesContactNote': 'Позвонил, ждём ответ'})
        self.assertTrue(result['kept'])
        self.assertEqual(self.row('П6/1')[0], task_id)
        due = self.crm.get('tasks', task_id)['dueAt']
        self.assertEqual(self.store.db.execute('select due from task where id=?', [task_id]).fetchone()[0], due)
        self.assertEqual(self.crm.get('opportunities', 'sale')['salesLastContact'], date.today().isoformat())

    def test_expired_offer_blocks_customer_acceptance_but_allows_recalculation(self):
        self.to_sign()
        self.finish('П7/1', option=1, reason='Уточнение')
        self.crm.update('opportunities', 'sale', {'salesOfferValidUntil': '2000-01-01'})
        with self.assertRaisesRegex(ValueError, 'КП истекло'):
            self.finish('П6/1')
        self.finish('П6/1', option=2, reason='Обновить цену')
        self.assertIsNotNone(self.row('П6/1'))
        self.assertEqual(self.crm.get('opportunities','sale')['stage'], 'SALES_NEGOTIATE')

    def test_manager_must_review_contract_and_signed_files_are_required(self):
        self.to_sign()
        with self.assertRaisesRegex(ValueError, 'изучить'):
            self.finish('П7/1', {'salesManagerReviewed': 'Не изучил'})
        self.finish('П7/1')
        for screen in ('П7/2', 'П7/3', 'П7/4', 'П7/5'):
            self.finish(screen)
        with self.assertRaises(ValueError):
            self.finish('П7/6', files=False)
        self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'SALES_SIGN')

    def test_contract_approval_rejects_spec_amount_different_from_contract(self):
        from core_context import Advisory, advisory_ok

        self.to_sign()
        task_id = self.row('П7/1')[0]
        files = [
            ('contract.txt', 'Договор поставки № 1\nПоставщик ТОО ENTRYX и Покупатель ТОО Тест. Предмет договора: поставка дверей.\nСумма договора: 20 380 544,64 тенге.\nИтого 20 380 544,64'.encode(), 'sales_contract_draft'),
            ('spec.txt', 'Спецификация к договору. Итого 19 320 000'.encode(), 'sales_spec_draft'),
        ]
        with self.assertRaisesRegex(Advisory, 'Спецификация 19 320 000 ₸ ≠ договор 20 380 544,64 ₸'):
            self.engine.answer(task_id, 0, fields={'salesManagerReviewed': 'Изучил'}, files=files,
                               files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.assertIsNotNone(self.row('П7/1'))
        self.assertFalse(self.store.docs('sale', 'sales_contract_draft'))
        self.assertFalse(self.store.docs('sale', 'sales_spec_draft'))
        self.assertIsNone(self.row('П7/2'))
        token = advisory_ok.set(True)
        try:
            self.engine.answer(task_id, 0, fields={'salesManagerReviewed': 'Изучил'}, files=files,
                               files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        finally:
            advisory_ok.reset(token)
        self.engine.on_task_done(task_id)
        self.assertIsNotNone(self.row('П7/2'))
        self.assertTrue(any(kind == 'doc_check_skipped' and '≠ договор' in text
                            for _, kind, text in self.store.events('sale')))

    def test_contract_approval_rejects_matching_documents_different_from_last_offer(self):
        self.to_sign()
        task_id = self.row('П7/1')[0]
        files = [
            ('contract.txt', 'Договор поставки № 1\nПоставщик ТОО ENTRYX и Покупатель ТОО Тест. Предмет договора: поставка дверей.\nСумма договора: 120 000 тенге.\nИтого 120 000'.encode(), 'sales_contract_draft'),
            ('spec.txt', 'Спецификация к договору. Итого 120 000'.encode(), 'sales_spec_draft'),
        ]
        with self.assertRaisesRegex(ValueError, 'Договор 120 000 ₸ ≠ последнее КП'):
            self.engine.answer(task_id, 0, fields={'salesManagerReviewed': 'Изучил'}, files=files,
                               files_dir=Path(self.tmp.name) / 'files', public_url='http://test')
        self.assertIsNotNone(self.row('П7/1'))
        self.assertIsNone(self.row('П7/2'))

    def test_existing_purchase_deal_stays_on_existing_path(self):
        self.crm.update('opportunities', 'sale', {'stage': 'DOGOVOR'})
        self.engine.on_deal(self.crm.get('opportunities', 'sale'))
        self.assertIsNotNone(self.row('1/1'))
        self.assertEqual(self.crm.get('opportunities', 'sale')['stage'], 'DOGOVOR')

    def test_margin_boundary_and_offer_weekends(self):
        out = sales_fields({'sales_rule':'economics'}, {'save':True}, {}, {'salesRevenue':'100','salesCost':'90'}, date.today())
        self.assertFalse(out['salesNeedsMarginApproval'])
        out = sales_fields({'sales_rule':'offer'}, {'save':True}, {}, {**OFFER_TERMS, 'salesOfferDate':'2026-12-04'}, date(2026,12,4))
        self.assertEqual(out['salesOfferValidUntil'], '2026-12-21')


if __name__ == '__main__':
    unittest.main()
