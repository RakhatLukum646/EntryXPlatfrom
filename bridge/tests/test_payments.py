import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from payment_requests import configure_payments


class PaymentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'payments.db'
        self.env = patch.dict('os.environ', {
            'PAYMENTS_FACTORY_AUTHOR': 'dias', 'PAYMENTS_FACTORY_HEAD': 'ivan',
            'PAYMENTS_FACTORY_ACCOUNTANT': 'accountant',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.users = {name: {'name': name, 'roles': ['madina'] if name == 'madina' else []}
                      for name in ('danil', 'gulbanu', 'dias', 'ivan', 'accountant', 'madina', 'admin')}
        self.client = self.make_client()

    def make_client(self):
        app = FastAPI()

        @app.middleware('http')
        async def session(request, next_handler):
            login = request.headers['test-login']
            request.state.user = login
            request.state.agents = None if login == 'admin' else ['employee']
            return await next_handler(request)

        configure_payments(app, SimpleNamespace(users=self.users), self.path)
        return TestClient(app)

    def call(self, method, path, login, **kwargs):
        return self.client.request(method, '/api/payments' + path, headers={'test-login': login}, **kwargs)

    def draft(self, factory=False):
        return json.dumps({'amount': '220800', 'supplier': 'ТОО Сталь', 'purpose': 'Труба',
                           'reason': 'Для монтажа', 'urgent': False, 'due': '2027-01-10',
                           'direction': 'factory' if factory else 'trade',
                           'payer': 'mcpc' if factory else 'entryx'})

    def make(self, author, factory=False):
        result = self.call('POST', '', author, data={'id': str(uuid4()), 'draft': self.draft(factory)})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def action(self, payment, login, action, **kwargs):
        result = self.call('POST', f"/{payment['id']}/action", login,
                           json={'action': action, 'version': payment['version'], **kwargs})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_trade_returns_partial_payment_and_survives_restart(self):
        row = self.make('danil')
        request_id = row['id']
        self.assertEqual(self.call('GET', f'/{request_id}', 'gulbanu').status_code, 404)
        self.assertEqual(self.call('GET', '?accounting=true', 'danil').status_code, 403)
        self.assertEqual(self.call('GET', '?accounting=true', 'madina').json()['items'][0]['id'], request_id)
        row = self.action(row, 'madina', 'return', comment='Уточните объём')
        self.assertEqual(row['status'], 'returned')
        result = self.call('POST', f'/{request_id}/resend', 'danil',
                           data={'version': row['version'], 'draft': self.draft()})
        self.assertEqual(result.status_code, 200, result.text)
        row = self.action(result.json(), 'madina', 'approve', amount='100000')
        row = self.action(row, 'madina', 'pay')
        self.assertEqual((row['status'], row['paid']), ('finance', 10_000_000))
        self.client = self.make_client()
        row = self.call('GET', f'/{request_id}', 'danil').json()
        self.assertEqual((row['total'] - row['paid'], row['history'][1]['comment']), (12_080_000, 'Уточните объём'))
        row = self.action(row, 'madina', 'approve', amount='120800')
        self.assertEqual(self.action(row, 'madina', 'pay')['status'], 'paid')

    def test_factory_visibility_and_reset_after_return(self):
        row = self.make('dias', True)
        request_id = row['id']
        self.assertEqual(self.call('GET', f'/{request_id}', 'madina').status_code, 404)
        self.assertEqual(self.call('GET', f'/{request_id}', 'accountant').status_code, 404)
        row = self.action(row, 'ivan', 'approve')
        self.assertEqual(self.call('GET', f'/{request_id}', 'madina').status_code, 404)
        row = self.action(row, 'accountant', 'approve')
        self.assertEqual(self.call('GET', f'/{request_id}', 'madina').json()['status'], 'finance')
        row = self.action(row, 'madina', 'return', comment='Приложите счёт')
        result = self.call('POST', f'/{request_id}/resend', 'dias',
                           data={'version': row['version'], 'draft': self.draft(True)})
        self.assertEqual(result.json()['status'], 'head')
        self.assertEqual(self.call('GET', f'/{request_id}', 'madina').status_code, 404)

    def test_invoice_access_uses_the_request_permissions(self):
        from io import BytesIO
        from PIL import Image

        image = BytesIO()
        Image.new('RGB', (8, 8), 'white').save(image, 'PNG')
        raw = image.getvalue()
        response = self.call('POST', '', 'danil',
                             data={'id': str(uuid4()), 'draft': self.draft()},
                             files={'files': ('invoice.png', raw, 'image/png')})
        self.assertEqual(response.status_code, 201, response.text)
        row = response.json()
        path = f"/{row['id']}/files/{row['files'][0]['id']}"
        self.assertEqual(self.call('GET', path, 'gulbanu').status_code, 404)
        self.assertEqual(self.call('GET', path, 'madina').content, raw)
        self.client = self.make_client()
        self.assertEqual(self.call('GET', path, 'danil').content, raw)

        row = self.action(row, 'madina', 'return', comment='Добавьте второй счёт')
        result = self.call('POST', f"/{row['id']}/resend", 'danil',
                           data={'version': row['version'], 'draft': self.draft(),
                                 'keep': json.dumps([row['files'][0]['id']])},
                           files={'files': ('second.png', raw, 'image/png')})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual([f['name'] for f in result.json()['files']], ['invoice.png', 'second.png'])
        self.assertEqual(self.call('GET', path, 'danil').content, raw)

    def test_form_and_accounting_have_separate_entry_points(self):
        def page(path, login):
            return self.client.get(path, headers={'test-login': login})

        self.assertIn('/payment-assets/payment-form.js', page('/payments', 'danil').text)
        self.assertEqual(page('/payments/accounting', 'danil').status_code, 403)
        self.assertIn('/payment-assets/payment-accounting.css', page('/payments/accounting', 'madina').text)
        self.assertEqual(page('/payment-assets/payment-form.js', 'danil').status_code, 200)

        row = self.make('danil')
        row = self.action(row, 'madina', 'defer', comment='После сверки', defer_until='2027-01-05')
        self.assertEqual(row['defer_until'], '2027-01-05')
        row = self.action(row, 'madina', 'resume')
        self.assertEqual(row['defer_until'], '')
        self.assertEqual(self.action(row, 'madina', 'approve', amount='100000', category='Монтаж')['category'],
                         'Монтаж')
