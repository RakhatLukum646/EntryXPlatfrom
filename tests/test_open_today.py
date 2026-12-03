"""Admin test opening affects one persisted task, not the project's manufacturing dates."""
import copy
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'bridge')]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from engine import Engine, Store, STEP_CATALOG, STAGES, BUSINESS_TZ, TaskUnavailableError, chain_next, step_of
from appdata import me
from chat_views import ChatViews
from open_today import configure_open_today
from test_target_flow import MemoryCRM


class OpenTodayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.db'
        self.deal = {'id':'calendar-test', 'name':'Любой тестовый проект', 'stage':'PODGOTOVKA', 'productionDue':'2099-12-25'}
        self.crm = MemoryCRM(self.deal)
        self.store = Store(self.path)
        self.engine = Engine(self.crm, None, self.store)
        self.views = ChatViews(self.crm, self.engine, lambda: None)
        self.store.set_deal(self.deal['id'], 'PODGOTOVKA', 0)
        self.engine.create_tasks(self.deal, STAGES['PODGOTOVKA'], 0, [STEP_CATALOG['3/1']])
        self.task_id = self.store.open_task_ids()[0]

    def tearDown(self):
        self.engine.draft_pool.shutdown()
        self.store.db.close(); self.temp.cleanup()

    def test_opens_only_chosen_task_and_keeps_manufacturing_date(self):
        other = next(s for s in STEP_CATALOG.values() if s.get('available_field')=='productionDue' and s['id']!='3/1')
        self.engine.create_tasks(self.deal, STAGES['PODGOTOVKA'], 0, [other])
        other_id = next(i for i in self.store.open_task_ids() if i != self.task_id)
        before = copy.deepcopy(self.crm.data)
        self.assertFalse(self.engine.available(step_of(self.store.task_row(self.task_id)), self.deal))
        result = self.engine.open_today(self.task_id)
        self.assertTrue(result['changed'])
        self.assertTrue(self.engine.available(step_of(self.store.task_row(self.task_id)), self.deal))
        self.assertEqual(self.crm.get('opportunities',self.deal['id']),before['opportunities'][self.deal['id']])
        self.assertEqual(self.crm.get('tasks',other_id),before['tasks'][other_id])
        self.assertFalse(self.engine.available(step_of(self.store.task_row(other_id)), self.deal))
        self.assertEqual(datetime.fromisoformat(self.crm.get('tasks',self.task_id)['dueAt']).date(),datetime.now(BUSINESS_TZ).date())

    def test_survives_upgrade_and_restart_but_does_not_propagate_to_next_step(self):
        self.engine.open_today(self.task_id)
        self.engine.upgrade(); self.engine.refresh_due(self.deal)
        step = step_of(self.store.task_row(self.task_id))
        self.assertIn('_test_opened_on', step)
        self.assertNotIn('_test_opened_on', chain_next(step) or {})
        reopened = Store(self.path)
        try:
            step = step_of(reopened.task_row(self.task_id))
            self.assertTrue(self.engine.available(step,self.deal))
        finally: reopened.db.close()
        count = self.store.db.execute('SELECT COUNT(*) FROM event').fetchone()[0]
        self.assertFalse(self.engine.open_today(self.task_id)['changed'])
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM event').fetchone()[0],count)

    def test_closed_or_missing_task_cannot_be_opened(self):
        with self.assertRaises(TaskUnavailableError): self.engine.open_today('missing')
        self.crm.update('tasks',self.task_id,{'status':'DONE'})
        with self.assertRaises(TaskUnavailableError): self.engine.open_today(self.task_id)

    def test_opening_does_not_skip_required_task_fields(self):
        self.engine.open_today(self.task_id)
        with self.assertRaises(ValueError):
            self.engine.answer(self.task_id, 0)
        self.assertIn(self.task_id, self.store.open_task_ids())

    def test_existing_task_appears_in_today_without_finishing_it(self):
        from engine import PROCESS
        agent = next(k for k,a in PROCESS['agents'].items() if 'yulia' in a['roles'])
        before = me(self.views,agent)
        self.assertEqual(before['tasks'],[])
        self.assertEqual(before['projects'][0]['scheduled'][0]['id'],self.task_id)
        self.engine.open_today(self.task_id)
        after = me(self.views,agent)
        self.assertEqual(after['tasks'][0]['id'],self.task_id)
        self.assertEqual(after['projects'][0]['scheduled'],[])
        self.assertIn(self.task_id,self.store.open_task_ids())

    def test_api_requires_admin_and_changes_nothing_for_restricted_users(self):
        app = FastAPI()
        @app.middleware('http')
        async def identity(request,call_next):
            request.state.user = request.headers.get('x-test-user')
            request.state.agents = None if request.headers.get('x-test-admin') else ['zakupka']
            return await call_next(request)
        configure_open_today(app,self.engine,threading.Lock())
        with TestClient(app) as client:
            url = '/api/tasks/'+self.task_id+'/open-today'
            self.assertEqual(client.post(url).status_code,401)
            self.assertEqual(client.post(url,headers={'x-test-user':'person'}).status_code,403)
            self.assertNotIn('_test_opened_on',step_of(self.store.task_row(self.task_id)))
            self.assertEqual(client.post(url,headers={'x-test-user':'admin','x-test-admin':'1'}).status_code,200)


if __name__ == '__main__': unittest.main()
