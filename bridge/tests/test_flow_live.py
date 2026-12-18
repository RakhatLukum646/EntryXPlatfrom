"""Real stage control against the real engine and a writable isolated CRM."""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
from test_target_flow import MemoryCRM
from engine import Engine, Store
from flow_console import configure_flow_console


class LiveConsoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(patch.stopall)
        patch('engine.AGENT_DRAFTS', False).start()
        self.crm = MemoryCRM({'id': 'deal', 'name': 'Тест', 'stage': 'SALES_NEW'})
        self.store = Store(Path(self.tmp.name) / 'bridge.db')
        self.addCleanup(self.store.db.close)
        self.engine = Engine(self.crm, None, self.store)
        self.addCleanup(self.engine.draft_pool.shutdown, wait=True, cancel_futures=True)
        self.engine.on_deal(self.crm.get('opportunities', 'deal'))
        app = FastAPI()

        @app.middleware('http')
        async def session(request: Request, next):
            request.state.user = 'admin'
            request.state.agents = [] if request.headers.get('x-staff') else None
            return await next(request)

        configure_flow_console(app, self.crm, Path(self.tmp.name) / 'simulation.db',
                               engine=self.engine, lock=threading.RLock())
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def start(self, stage, expected='SALES_NEW', **kwargs):
        data = {'stage': stage, 'expected_stage': expected}
        plan = self.client.post('/api/flow-console/live/deal/preview', json=data, **kwargs)
        if plan.status_code != 200:
            return plan
        return self.client.post('/api/flow-console/live/deal/stage',
            json=dict(data, reason='Проверка', confirmed=True, revision=plan.json()['revision']), **kwargs)

    def test_preview_without_write_and_invalid_confirmation(self):
        data = dict(stage='SVERKA', expected_stage='SALES_NEW')
        path = '/api/flow-console/live/deal/'
        plan = self.client.post(path+'preview', json=data).json()
        self.assertTrue(plan['close'] and plan['create'])
        self.assertEqual(self.crm.get('opportunities','deal')['stage'], 'SALES_NEW')
        for reason, confirmed, rev, code in [(' ',True,plan['revision'],422),('ok',False,plan['revision'],422),('ok',True,'old',409)]:
            self.assertEqual(self.client.post(path+'stage',json=dict(data,reason=reason,confirmed=confirmed,revision=rev)).status_code,code)

    def test_tracker_and_signed_contract(self):
        from tracker import history
        from sales_book import book_of
        at = '2026-12-18T11:00:00+00:00'
        events = [(at,'actor','Админ (admin): Согласовано'),(at,'done','Мадина подтвердил(а) задачу'),(at,'answer','Мадина: «Согласовано»')]
        self.assertEqual(len(history(events)),1)
        self.assertIn('Админ',history(events)[0]['text'])
        old = set(self.store.open_task_ids())
        for key,when in [('before','2026-12-17'),('after','2026-12-19')]:
            self.crm.data['tasks'][key] = dict(id=key,status='TODO')
            self.store.db.execute("INSERT INTO task(id,deal_id,card,blocking,at) VALUES(?,'deal','П7/изменения',0,?)",(key,when))
        self.store.db.commit()
        book_of(self.engine).close_revision_notices('deal',at)
        self.assertEqual(set(self.store.open_task_ids()),old|{'after'})
        self.assertEqual(self.crm.get('tasks','before')['status'],'DONE')

    def test_changes_actual_crm_closes_old_tasks_and_creates_target_tasks(self):
        old = set(self.store.open_task_ids())
        self.assertTrue(old)
        result = self.start('SVERKA')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()['tasks_synced'])
        self.assertEqual(self.crm.get('opportunities', 'deal')['stage'], 'SVERKA')
        self.assertTrue(all(self.crm.get('tasks', t)['status'] == 'DONE' for t in old))
        tasks = self.client.get('/api/flow-console/live/deal').json()['tasks']
        self.assertTrue(tasks)
        self.assertTrue(all(t['stage_label'] == 'Сверка' for t in tasks))
        self.assertTrue(any('admin:' in t for _, _, t in self.store.events('deal')))

    def test_same_stage_retry_does_not_duplicate_tasks_and_can_return_to_previous_stage(self):
        self.start('SVERKA')
        before = set(self.store.open_task_ids())
        result = self.start('SVERKA', 'SVERKA')
        self.assertFalse(result.json()['changed'])
        self.assertEqual(set(self.store.open_task_ids()), before)
        self.assertEqual(self.start('SALES_NEW', 'SVERKA').status_code, 200)
        self.assertEqual(self.crm.get('opportunities', 'deal')['stage'], 'SALES_NEW')
        self.assertTrue(set(self.store.open_task_ids()) - before)

    def test_invalid_stale_missing_and_staff_cannot_write(self):
        self.assertEqual(self.start('unknown').status_code, 422)
        self.assertEqual(self.start('SVERKA', 'DOGOVOR').status_code, 409)
        self.assertEqual(self.start('SVERKA', headers={'x-staff': '1'}).status_code, 403)
        self.assertEqual(self.client.get('/api/flow-console/live', headers={'x-staff': '1'}).status_code, 403)
        self.assertEqual(self.client.get('/api/flow-console/live/deal', headers={'x-staff': '1'}).status_code, 403)
        self.assertEqual(self.crm.get('opportunities', 'deal')['stage'], 'SALES_NEW')
        del self.crm.data['opportunities']['deal']
        self.assertEqual(self.start('SVERKA').status_code, 404)

    def test_partial_sync_failure_is_reported_and_retry_repairs_tasks(self):
        with patch.object(self.engine, 'on_deal', side_effect=RuntimeError('private detail')):
            result = self.start('SVERKA')
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()['tasks_synced'])
        self.assertNotIn('private detail', result.text)
        self.assertEqual(self.crm.get('opportunities', 'deal')['stage'], 'SVERKA')
        self.assertTrue(self.start('SVERKA', 'SVERKA').json()['tasks_synced'])
        self.assertTrue(self.client.get('/api/flow-console/live/deal').json()['tasks'])

    def test_crm_failure_is_not_reported_as_success(self):
        with patch.object(self.crm, 'update', side_effect=RuntimeError('secret')):
            result = self.start('SVERKA')
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('secret', result.text)
        self.assertEqual(self.crm.get('opportunities', 'deal')['stage'], 'SALES_NEW')

    def test_catalog_has_actual_deals_only_and_reads_are_not_writes(self):
        with patch.object(self.crm, 'update', side_effect=AssertionError('read must not mutate')):
            result = self.client.get('/api/flow-console/live')
            detail = self.client.get('/api/flow-console/live/deal')
        self.assertEqual(result.status_code, 200)
        self.assertEqual([p['id'] for p in result.json()['projects']], ['deal'])
        self.assertEqual(detail.json()['project']['phase'], 'Продажи')
