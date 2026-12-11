import base64
import copy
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
            request.state.user = 'tester'
            request.state.agents = ['manager'] if request.headers.get('x-manager') else None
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
        with self.assertRaisesRegex(ValueError,'в калькуляторе'):
            self.flow.engine.answer(task[0],0,fields={'salesOfferDate':'2026-12-10'},files=[('bad.txt','Коммерческое предложение. Итого 1'.encode(),'sales_offer')])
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
        result=self.flow.finish('П6/1',option=3,reason='Нужна скидка 5%')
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

    def test_document_kind_and_previously_uploaded_other_file_cannot_bypass_validation(self):
        self.ready();self.flow.finish('П4/1')
        task=self.flow.row('П5/1')
        for files in [[('menu.txt','Меню кафе. Итого 116000'.encode(),'other')], [('menu.txt','Меню кафе. Итого 116000'.encode(),'sales_calc')]]:
            with self.assertRaises(ValueError):
                self.flow.engine.answer(task[0],0,fields={'salesOfferDate':'2026-12-10'},files=files,files_dir=Path(self.flow.tmp.name)/'files')
        self.flow.engine.save_files('sale',task[0],'other',[('menu.txt',b'menu')],'manager',Path(self.flow.tmp.name)/'files','http://test')
        with self.assertRaises(ValueError):
            self.flow.engine.answer(task[0],0,fields={'salesOfferDate':'2026-12-10'},files_dir=Path(self.flow.tmp.name)/'files')

    def test_offer_draft_uses_saved_version_and_company_working_days(self):
        self.ready()
        result=self.client.post(self.url('/calculations','П4/1','manager'),json={'request_id':str(uuid4()),'rows':[self.row_input()]}).json()
        response=self.client.get(self.url('/offer-draft','П4/1','manager')+'&issued=2026-12-08')
        self.assertEqual(response.status_code,200,response.text[:100])
        from delivery_docs import extract
        parsed=extract('offer.docx',response.content)
        self.assertIn('116000.00',parsed['text'])
        self.assertIn('2026-12-23',parsed['text'])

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
            self.assertEqual([i['value'] for i in card['info'] if i['label']=='Сумма КП, ₸'],['116000.00'])
            self.assertEqual([i['value'] for i in card['info'] if i['label']=='Выручка без НДС, ₸'],['100000.00'])
