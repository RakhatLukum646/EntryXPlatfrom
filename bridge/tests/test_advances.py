import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from advances import configure_advances
from push_store import PushStore


class FakeAuth:
    users = {
        'worker': {'name': 'Сотрудник'},
        'other': {'name': 'Другой'},
        'leader': {'name': 'Женя'},
        'finance': {'name': 'Мадина'},
        'service': {'name': 'Сервисник', 'service_role': 'technician',
                    'profile_id': 'ba64ecbe-8a12-4812-981d-6ad9811b99a7'},
    }


class AdvancesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app = FastAPI()
        @app.middleware('http')
        async def identity(request: Request, call_next):
            login = request.headers.get('x-test-user', 'worker')
            request.state.user = login
            request.state.agents = {
                'worker': ['manager'], 'other': ['manager'],
                'leader': ['rukovoditel'], 'finance': ['finance'],
                'service': [],
            }[login]
            return await call_next(request)
        self.store = configure_advances(app, FakeAuth(), Path(self.tmp.name) / 'advances.db')
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def user(self, login, role):
        return {'X-Test-User': login, 'X-Entryx-Agent': role}

    def create(self, login='worker', role='manager', request_id=None):
        return self.client.post('/api/advances', headers=self.user(login, role),
            data={'id': request_id or str(uuid4()), 'amount': '150000.25',
                  'purpose': 'Расходы по объекту', 'due': '2026-12-20'},
            files=[('files', ('receipt.pdf', b'%PDF-test', 'application/pdf'))])

    def action(self, item, login, role, action, comment=''):
        return self.client.post('/api/advances/' + item['id'] + '/action',
            headers=self.user(login, role),
            json={'action': action, 'comment': comment, 'version': item['version']})

    def test_cross_account_approval_and_private_files(self):
        created = self.create()
        self.assertEqual(created.status_code, 201, created.text)
        row = created.json()
        self.assertEqual(row['amount'], 150000.25)
        self.assertEqual(len(row['files']), 1)
        self.assertEqual(self.client.get('/api/advances', headers=self.user('other', 'manager')).json()['items'], [])
        self.assertEqual(self.client.get('/api/advances/' + row['id'], headers=self.user('other', 'manager')).status_code, 404)
        path = '/api/advances/' + row['id'] + '/files/' + row['files'][0]['id']
        self.assertEqual(self.client.get(path, headers=self.user('other', 'manager')).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.user('leader', 'rukovoditel')).content, b'%PDF-test')
        self.assertEqual(self.action(row, 'other', 'manager', 'approve').status_code, 404)
        self.assertEqual(self.action(row, 'finance', 'finance', 'approve').status_code, 404)
        leader_view = self.client.get('/api/advances', headers=self.user('leader', 'rukovoditel')).json()['items']
        self.assertEqual(len(leader_view), 1)
        row = self.action(row, 'leader', 'rukovoditel', 'approve').json()
        self.assertEqual(row['step'], 1)
        self.assertEqual(self.action(created.json(), 'leader', 'rukovoditel', 'approve').status_code, 409)
        self.assertEqual(self.action(row, 'leader', 'rukovoditel', 'approve').status_code, 403)
        row = self.action(row, 'finance', 'finance', 'approve').json()
        self.assertEqual(row['step'], 2)
        self.assertEqual(self.action(row, 'worker', 'manager', 'withdraw').status_code, 403)
        row = self.action(row, 'finance', 'finance', 'pay').json()
        self.assertEqual(row['status'], 'paid')
        self.assertEqual([d['action'] for d in row['decisions']], ['approve','approve','pay'])
        self.assertEqual(self.action(row, 'finance', 'finance', 'pay').status_code, 409)

    def test_rejection_withdrawal_and_idempotency(self):
        request_id = str(uuid4())
        first = self.create(request_id=request_id).json()
        duplicate = self.create(request_id=request_id).json()
        self.assertEqual(first['number'], duplicate['number'])
        self.assertEqual(len(self.client.get('/api/advances', headers=self.user('worker','manager')).json()['items']), 1)
        self.assertEqual(self.action(first, 'leader', 'rukovoditel', 'reject').status_code, 422)
        rejected = self.action(first, 'leader', 'rukovoditel', 'reject', 'Не хватает данных').json()
        self.assertEqual(rejected['reason'], 'Не хватает данных')
        self.assertEqual(self.action(rejected, 'worker', 'manager', 'withdraw').status_code, 409)
        second = self.create().json()
        withdrawn = self.action(second, 'worker', 'manager', 'withdraw').json()
        self.assertEqual(withdrawn['status'], 'withdrawn')
        self.assertEqual(len(withdrawn['decisions']), 1)

    def test_service_identity_cannot_claim_finance_role(self):
        self.assertEqual(self.create('service', 'finance').status_code, 403)
        self.assertEqual(self.create('service', 'service-technician-ba64ecbe-8a12-4812-981d-6ad9811b99a7').status_code, 201)

    def test_notices_follow_the_approval_and_only_the_author_gets_the_result(self):
        devices = PushStore(Path(self.tmp.name) / 'push.db')
        people = [('worker', 'manager'), ('other', 'manager'),
                  ('leader', 'rukovoditel'), ('finance', 'finance')]
        for login, role in people:
            devices.register(login, 'token-' + login, role, login)

        def notifications(login, role):
            response = self.client.get('/api/advances/notifications', headers=self.user(login, role))
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['items']

        def deliver_to(login):
            for notice in self.store.pending_notices():
                devices.queue_advance(notice, lambda login, agent: (login, agent) in people)
                devices.queue_advance(notice, lambda login, agent: (login, agent) in people)
                self.store.acknowledge_notice(notice['id'])
            job = devices.claim()
            self.assertIsNotNone(job)
            self.assertEqual(job['device_id'], login)
            devices.delivered(job)
            self.assertIsNone(devices.claim())

        item = self.create().json()
        self.create(request_id=item['id'])
        self.assertEqual(len(notifications('leader', 'rukovoditel')), 1)
        deliver_to('leader')
        item = self.action(item, 'leader', 'rukovoditel', 'approve').json()
        deliver_to('finance')
        item = self.action(item, 'finance', 'finance', 'approve').json()
        deliver_to('finance')
        self.action(item, 'finance', 'finance', 'pay')
        deliver_to('worker')
        self.assertIn('Выплата отмечена', notifications('worker', 'manager')[0]['text'])
        self.assertEqual(notifications('other', 'manager'), [])

        item = self.create().json()
        deliver_to('leader')
        self.action(item, 'leader', 'rukovoditel', 'reject', 'Нужны документы')
        deliver_to('worker')
        self.assertIn('Заявка отклонена', notifications('worker', 'manager')[0]['text'])
        self.assertEqual(notifications('other', 'manager'), [])


if __name__ == '__main__':
    unittest.main()
