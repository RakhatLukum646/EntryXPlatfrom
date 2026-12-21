import copy
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
from test_target_flow import MemoryCRM
from core_context import identity
from engine import Engine, Store
from step_feedback import configure_step_feedback


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'bridge.db'
        patcher = patch('engine.AGENT_DRAFTS', False)
        patcher.start(); self.addCleanup(patcher.stop)
        self.crm = MemoryCRM({'id': 'deal', 'name': 'ЖК Тест', 'stage': 'SVERKA'})
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.engine = Engine(self.crm, None, self.store)
        self.addCleanup(self.engine.draft_pool.shutdown, wait=True, cancel_futures=True)
        self.engine.on_deal(self.crm.get('opportunities', 'deal'))
        self.task = self.store.db.execute("SELECT id FROM task WHERE role='yulia' LIMIT 1").fetchone()[0]
        self.engine.accounts = SimpleNamespace(visible=lambda task, login: login != 'other')
        self.auth = SimpleNamespace(users={'admin': {'name': 'Администратор'}, 'yulia': {'name': 'Юлия'},
                                          'manager': {'name': 'Данил'}, 'other': {'name': 'Другой сотрудник'}})
        self.client = TestClient(self.make_app())
        self.client.__enter__(); self.addCleanup(self.client.__exit__, None, None, None)
        self.payload = {'task_id': self.task, 'agent': 'zakupka', 'request_id': str(uuid4()),
                        'problem': 'Не получается сверить скан.', 'expected': 'Нужно принимать Excel.'}

    def make_app(self):
        app = FastAPI()
        @app.middleware('http')
        async def session(request: Request, next):
            login = request.headers.get('x-user', 'yulia')
            request.state.user = login
            request.state.agents = None if login == 'admin' else ['manager'] if login == 'manager' else ['zakupka']
            token = identity.set(login if login != 'admin' else None)
            try: return await next(request)
            finally: identity.reset(token)
        configure_step_feedback(app, self.auth, self.crm, self.engine, threading.Lock(), self.path)
        return app

    def send(self, payload=None, user='yulia'):
        return self.client.post('/api/step-feedback', json=payload or self.payload, headers={'x-user': user})

    def reports(self, **params):
        return self.client.get('/api/step-feedback', params=params, headers={'x-user': 'admin'})

    def test_saves_server_context_without_modifying_process(self):
        before_crm = copy.deepcopy(self.crm.data)
        before_tasks = self.store.db.execute('SELECT * FROM task').fetchall()
        before_deals = self.store.db.execute('SELECT * FROM deal').fetchall()
        before_events = self.store.events('deal')
        response = self.send()
        self.assertEqual(response.status_code, 201, response.text)
        record = self.reports().json()['items'][0]
        self.assertEqual(record['employee_name'], 'Юлия')
        self.assertEqual(record['employee_login'], 'yulia')
        self.assertEqual(record['deal_name'], 'ЖК Тест')
        self.assertEqual(record['stage_label'], 'Сверка')
        self.assertEqual(record['process'], 'Договор')
        self.assertEqual(record['step_id'], '1/2a')
        self.assertEqual(record['task_id'], self.task)
        self.assertTrue(record['created_at'].endswith('+00:00'))
        self.assertEqual(self.crm.data, before_crm)
        self.assertEqual(self.store.db.execute('SELECT * FROM task').fetchall(), before_tasks)
        self.assertEqual(self.store.db.execute('SELECT * FROM deal').fetchall(), before_deals)
        self.assertEqual(self.store.events('deal'), before_events)

    def test_retries_are_idempotent_and_snapshot_survives_changes(self):
        first = self.send().json()
        self.crm.update('opportunities', 'deal', {'stage': 'PODPIS', 'name': 'Новое имя'})
        self.assertEqual(self.send().json(), first)
        with TestClient(self.make_app()) as other_client:
            result = other_client.get('/api/step-feedback', headers={'x-user': 'admin'}).json()
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['deal_name'], 'ЖК Тест')
        self.assertEqual(result['items'][0]['stage'], 'SVERKA')
        self.assertEqual(self.send({**self.payload, 'problem': 'Изменено'}).status_code, 409)

    def test_permissions_and_client_identity_cannot_be_spoofed(self):
        self.assertEqual(self.send(user='unknown').status_code, 401)
        self.assertEqual(self.send(user='other').status_code, 404)
        self.assertEqual(self.send(user='manager').status_code, 403)
        self.assertEqual(self.send({**self.payload, 'agent': 'manager'}).status_code, 403)
        self.assertEqual(self.send({**self.payload, 'agent': 'manager'}, user='manager').status_code, 404)
        self.assertEqual(self.send({**self.payload, 'task_id': 'missing'}).status_code, 404)
        self.assertEqual(self.send({**self.payload, 'employee_login': 'admin'}).status_code, 422)
        self.assertEqual(self.client.get('/api/step-feedback').status_code, 403)
        self.assertEqual(self.client.get('/step-feedback').status_code, 403)
        self.assertEqual(self.reports().json()['total'], 0)

    def test_validation_and_pagination(self):
        for fields in ({'problem': '   '}, {'expected': ''}, {'problem': 'x' * 6001}, {'request_id': 'invalid'}):
            self.assertEqual(self.send({**self.payload, **fields}).status_code, 422)
        for _ in range(3):
            self.assertEqual(self.send({**self.payload, 'request_id': str(uuid4())}).status_code, 201)
        first = self.reports(limit=2).json()
        last = self.reports(limit=2, offset=2).json()
        self.assertEqual(first['total'], 3)
        self.assertEqual(len(first['items']), 2)
        self.assertEqual(len(last['items']), 1)
        self.assertFalse({r['id'] for r in first['items']} & {r['id'] for r in last['items']})
        self.assertEqual(self.reports(limit=101).status_code, 422)

    def test_admin_comment_and_status_live_next_to_the_untouched_message(self):
        saved = self.send().json()
        url = f"/api/step-feedback/{saved['id']}/note"
        self.assertEqual(self.client.put(url, json={'comment': 'x'}).status_code, 403)  # сотрудник не может
        self.assertEqual(self.client.put(url, json={'status': 'done'}, headers={'x-user': 'admin'}).status_code, 422)
        self.assertEqual(self.client.put('/api/step-feedback/nope/note', json={}, headers={'x-user': 'admin'}).status_code, 404)
        ok = self.client.put(url, json={'comment': '  Поправим в пятницу ', 'status': 'in_work'}, headers={'x-user': 'admin'})
        self.assertEqual((ok.status_code, ok.json()['comment'], ok.json()['note_updated_by']), (200, 'Поправим в пятницу', 'admin'))
        table = self.client.get('/api/step-feedback/all', headers={'x-user': 'admin'}).json()
        row = table['items'][0]
        self.assertEqual((row['comment'], row['status'], row['problem']), ('Поправим в пятницу', 'in_work', self.payload['problem']))
        self.assertEqual(table['statuses']['fixed'], 'Исправлено')
        self.assertEqual(self.client.get('/api/step-feedback/all').status_code, 403)
        self.assertEqual(self.reports().json()['items'][0]['problem'], self.payload['problem'])

    def test_notice_is_private_and_retries_do_not_duplicate(self):
        saved = self.send().json()
        url = f"/api/step-feedback/{saved['id']}/note"
        headers = {'x-user':'admin'}
        data = dict(assignee='manager',status='fixed')
        for _ in range(2):
            self.assertEqual(self.client.put(url,json=data,headers=headers).json()['assignee'],'manager')
        path = '/api/step-feedback/notices'
        self.assertEqual(self.client.get(path,headers=headers).json(),[])
        notice, = self.client.get(path).json()
        self.client.delete(path+'/'+notice['id'],headers=headers)
        self.assertEqual(len(self.client.get(path).json()),1)
        self.client.delete(path+'/'+notice['id'])
        self.assertEqual(self.client.get(path).json(),[])

    def test_crm_error_does_not_save_incomplete_report(self):
        with patch.object(self.crm, 'get', side_effect=RuntimeError('private connection string')):
            response = self.send()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('private connection string', response.text)
        self.assertEqual(self.reports().json()['total'], 0)
