import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entryx_reports import configure_reports
from report_service import build, export_csv
from service_gateway import ServiceGateway
from service_transport import Verifier


def row(identifier, status='open', due=None, closed=None, factory='', worker=''):
    return {'id': identifier, 'status': status, 'received_date': '2026-12-01',
            'closed_at': closed, 'object_name': 'ЖК Тест', 'defect_name': 'Замок',
            'factory_name': factory, 'brigade_name': '', 'worker_name': worker,
            'visit': {}, 'contract': {'object_id': None, 'due_date': due,
                                      'overdue': bool(due and due < '2026-12-15' and status == 'open'),
                                      'source': 'doorapp'}}


class ServiceAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.rows = [row('one'), row('two', 'closed', closed='2026-12-12', worker='Дмитрий')]
        self.service = SimpleNamespace(business=SimpleNamespace(
            analytics=lambda: {'items': self.rows}, objects=lambda: []))

    def test_missing_sla_is_unknown_and_filters_export(self):
        report = build({'report': {'items': self.rows}, 'objects': []}, date(2026, 12, 15), 30,
                       {'object_id': '', 'defect': '', 'factory': '', 'brigade': '', 'worker': ''})
        self.assertEqual(report['kpi']['active'], 1)
        self.assertIsNone(report['kpi']['overdue'])
        self.assertEqual(report['kpi']['no_due'], 1)
        self.assertEqual(report['kpi']['closed'], 1)
        self.assertIsNone(report['kpi']['on_time'])
        self.assertIn('ЖК Тест', export_csv(report))
        self.assertEqual(len(build({'report': {'items': self.rows}, 'objects': []}, date(2026, 12, 15), 30,
                            {'object_id': '', 'defect': '', 'factory': '', 'brigade': '', 'worker': 'Дмитрий'})['rows']), 1)

    def test_dashboard_is_admin_only_and_renders_real_values(self):
        app = FastAPI()
        @app.middleware('http')
        async def auth(request: Request, call_next):
            request.state.agents = None if request.headers.get('x-admin') else ['manager']
            return await call_next(request)
        configure_reports(app, None, None, None, self.service)
        with TestClient(app) as client:
            self.assertEqual(client.get('/analytics/service').status_code, 403)
            response = client.get('/analytics/service', headers={'x-admin': '1'})
            self.assertEqual(response.status_code, 200, response.text[:1000])
            self.assertIn('Просрочено сейчас', response.text)
            self.assertIn('Нет данных', response.text)
            self.assertIn('Сервис', response.text)
            self.assertNotIn('18,5 млн', response.text)
            export = client.get('/analytics/service/export.csv', headers={'x-admin': '1'})
            self.assertEqual(export.status_code, 200)
            self.assertIn('ЖК Тест', export.text)

    def test_gateway_reads_service_api_with_signed_lead_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            secret = 'a' * 40
            verifier = Verifier(secret, Path(folder) / 'nonces.db')
            paths = []
            def respond(request):
                actor = verifier.verify(request.method, request.url.raw_path.decode(),
                                        request.content, dict(request.headers))
                self.assertEqual(actor.role, 'lead')
                self.assertTrue(actor.is_admin)
                paths.append(request.url.path)
                return httpx.Response(200, json={'items': []} if request.url.path.endswith('objects')
                                      else {'items': self.rows})
            gateway = ServiceGateway('http://service-api:8790', secret,
                                     transport=httpx.MockTransport(respond))
            result = gateway.report_data()
            self.assertEqual(result['report']['items'], self.rows)
            self.assertEqual(paths, ['/api/service/business/analytics',
                                     '/api/service/business/objects'])


if __name__ == '__main__':
    unittest.main()
