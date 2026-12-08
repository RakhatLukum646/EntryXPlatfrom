import json
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from test_service import LocalClient, ID, STAMP
import test_service_reports as report_fixtures
from test_service_reports import PNG
from service import configure_service

DMITRY = 'ba64ecbe-8a12-4812-981d-6ad9811b99a7'
ALEX = 'eb4e8b74-972f-42ff-8da8-c72cf4d35165'


class ServiceRoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = report_fixtures.ReportTests()
        self.data.calls, self.data.media, self.data.history = [], [], []
        self.data.row = {'id': ID, 'status': 'open', 'updated_at': STAMP}
        self.data.fail_table = None
        self.data.storage_failure = False
        self.login = 'chief'
        self.accounts = {'chief': {'name': 'Руководитель', 'service_role': 'lead', 'agents': []},
                         'dmitry': {'name': 'Дмитрий', 'service_role': 'technician', 'agents': [], 'profile_id': DMITRY},
                         'alex': {'name': 'Александр', 'service_role': 'technician', 'agents': [], 'profile_id': ALEX},
                         'manager': {'name': 'Менеджер', 'agents': ['manager']}}
        app = FastAPI()

        @app.middleware('http')
        async def auth(request, call_next):
            request.state.user = self.login
            request.state.agents = self.accounts[self.login]['agents']
            return await call_next(request)

        with patch.dict(os.environ, {'SERVICE_SOURCE':'supabase', 'SERVICE_SUPABASE_URL': 'https://source.invalid', 'SERVICE_SUPABASE_KEY': 'sb_secret_test',
                                    'SERVICE_READ_ONLY': 'false', 'SERVICE_TASKS_DB': str(Path(self.tmp.name)/'service.db')}):
            self.source = configure_service(app, auth=SimpleNamespace(users=self.accounts))
        self.source.transport = httpx.MockTransport(self.upstream)
        self.web = LocalClient(app)
        self.version = 0

    def upstream(self, request):
        if request.url.path.endswith('/profiles'):
            self.data.calls.append(request)
            people = [{'id': DMITRY, 'full_name': 'Дмитрий'}, {'id': ALEX, 'full_name': 'Александр'}]
            if 'id' in request.url.params:
                people = [p for p in people if 'eq.'+p['id'] == request.url.params['id']]
            return httpx.Response(200, json=people)
        return report_fixtures.ReportTests.upstream(self.data, request)

    def act(self, action, **values):
        command = {'id': str(uuid4()), 'action': action, 'version': self.version, **values}
        response = self.web.post(f'/api/service/requests/{ID}/workflow', json=command)
        if response.status_code == 200:
            self.version = response.json()['service']['version']
        return response

    def assign(self, profile=DMITRY):
        response = self.act('assign', assignee_id=profile, visit_at='2026-12-08T10:00:00+05:00', work_plan='Проверить петли')
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_assignment_persists_in_same_request_and_audit_is_synced(self):
        self.assertEqual(self.act('accept').status_code, 200)
        self.assign()
        row = self.web.get(f'/api/service/requests/{ID}').json()['item']
        self.assertEqual(row['service']['assignee_id'], DMITRY)
        self.assertIn('10:00', row['service']['visit_at'])
        self.assertEqual(len(self.data.history), 2)
        self.assertFalse(any(c.method == 'POST' and c.url.path.endswith('/requests') for c in self.data.calls))

    def test_stage_filters_follow_visit_instead_of_native_open_status(self):
        self.assign()
        self.assertEqual(self.web.get('/api/service/requests?status=all&phase=new').json()['items'], [])
        rows = self.web.get('/api/service/requests?status=all&phase=assigned').json()['items']
        self.assertEqual([r['id'] for r in rows], [ID])
        self.assertEqual(self.web.get('/api/service/requests?phase=invalid').status_code, 422)
        self.web.get('/api/service/summary')
        counts = [c for c in self.data.calls if c.headers.get('Prefer') == 'count=exact']
        self.assertTrue(any(c.url.params.get('id') == 'not.in.('+ID+')' for c in counts))

    def test_legacy_working_request_keeps_its_stage(self):
        self.data.row['status'] = 'in_progress'
        row = self.web.get(f'/api/service/requests/{ID}').json()['item']
        self.assertEqual(row['service']['phase'], 'working')

    def test_technician_sees_only_owned_requests_and_cannot_self_assign(self):
        self.assign()
        self.login = 'alex'
        before = len(self.data.calls)
        self.assertEqual(self.web.get('/api/service/requests').json()['items'], [])
        for suffix in ('', '/chat', '/media/'+str(uuid4())):
            self.assertEqual(self.web.get(f'/api/service/requests/{ID}'+suffix).status_code, 404)
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/workflow', json={'id':str(uuid4()), 'action':'assign', 'version':self.version}).status_code, 404)
        self.assertEqual(self.web.get('/api/service/notifications').json()['items'], [])
        self.assertEqual(self.web.get('/api/service/team').status_code, 403)
        self.assertEqual(self.web.get('/api/service/tasks').status_code, 403)
        self.assertEqual(len(self.data.calls), before)
        self.login = 'dmitry'
        self.assertEqual(self.web.get(f'/api/service/requests/{ID}').status_code, 200)
        notifications = self.web.get('/api/service/notifications').json()['items']
        self.assertTrue(notifications)
        self.assertTrue(all(n['request_id']==ID for n in notifications))
        self.assertEqual(self.act('assign', assignee_id=ALEX).status_code, 403)

    def test_reassignment_immediately_revokes_previous_technician(self):
        self.assign()
        self.assign(ALEX)
        self.login = 'dmitry'
        self.assertEqual(self.web.get(f'/api/service/requests/{ID}').status_code, 404)
        self.login = 'alex'
        self.assertEqual(self.web.get(f'/api/service/requests/{ID}').status_code, 200)

    def test_report_review_close_and_return_flow(self):
        self.assign()
        self.login = 'dmitry'
        self.assertEqual(self.act('start').status_code, 200)
        upload = self.web.post(f'/api/service/requests/{ID}/media', files={'file':('photo.png', PNG, 'image/png')})
        self.assertEqual(upload.status_code, 200, upload.text)
        report = {'id':str(uuid4()), 'comment':'Петли отрегулированы', 'media_ids':[upload.json()['item']['id']],
                  'close':False, 'expected_updated_at':STAMP}
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report', json={**report, 'close':True}).status_code, 403)
        saved = self.web.post(f'/api/service/requests/{ID}/report', json=report)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['service']['phase'], 'completed')
        self.assertEqual(self.data.row['status'], 'open')
        self.version = saved.json()['service']['version']
        self.assertEqual(self.act('close').status_code, 403)
        self.login = 'chief'
        self.assertEqual(self.act('close').status_code, 200)
        self.assertEqual(self.data.row['status'], 'closed')
        self.data.row['closed_at'] = str(datetime.now(timezone(timedelta(hours=5))).date()-timedelta(days=1))
        self.login = 'dmitry'
        day = self.web.get('/api/service/requests?status=active&limit=1').json()
        self.assertEqual(day['items'], [])
        self.assertEqual(day['day']['yesterday_closed'], 1)
        self.assertEqual(day['day']['yesterday_reports'], 1)
        self.login = 'chief'
        self.assertEqual(self.act('return', reason='Нужно проверить притвор').status_code, 200)
        self.assertEqual(self.data.row['status'], 'in_progress')
        self.login = 'dmitry'
        self.assertEqual(self.web.get(f'/api/service/requests/{ID}').json()['item']['service']['phase'], 'assigned')

    def test_stale_and_invalid_commands_never_close_source(self):
        self.assign()
        self.assertEqual(self.act('close').status_code, 409)
        self.assertEqual(self.act('return', reason='Ошибка').status_code, 422)
        self.assertEqual(self.data.row['status'], 'open')
        old = self.version
        self.version = 0
        self.assertEqual(self.act('assign', assignee_id=ALEX).status_code, 409)
        self.version = old

    def test_retries_and_history_outage_do_not_duplicate_assignments(self):
        self.data.fail_table = 'request_history'
        command = {'id':str(uuid4()), 'action':'assign', 'version':0, 'assignee_id':DMITRY,
                   'visit_at':'2026-12-08T10:00:00+05:00', 'work_plan':'Осмотр'}
        url = f'/api/service/requests/{ID}/workflow'
        response = self.web.post(url, json=command)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['history_synced'])
        self.data.fail_table = None
        response = self.web.post(url, json=command)
        self.assertTrue(response.json()['history_synced'])
        self.assertEqual(response.json()['service']['version'], 1)
        self.assertEqual(len(self.data.history), 1)

    def test_new_requests_are_paginated_independently(self):
        rows = [{**self.data.row, 'id': str(uuid4()), 'created_at': str(n)} for n in range(12)]
        original = self.upstream
        def upstream(req):
            if req.method == 'GET' and req.url.path.endswith('/requests'):
                start = int(req.url.params.get('offset', 0))
                return httpx.Response(200, json=rows[start:start+int(req.url.params.get('limit', 500))])
            return original(req)
        self.source.transport = httpx.MockTransport(upstream)
        pages = [self.web.get('/api/service/requests?status=all&phase=new&limit=5&offset='+str(n)).json() for n in (0,5,10)]
        self.assertEqual([len(p['items']) for p in pages], [5,5,2])
        self.assertEqual([p['has_more'] for p in pages], [True,True,False])
        self.assertEqual(len({r['id'] for p in pages for r in p['items']}), 12)

    def test_today_visits_include_legacy_dates_and_local_timezone_before_pagination(self):
        today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=5))).date().isoformat()
        # 01:00 UTC belongs to today in Kazakhstan. A legacy appointment has no time.
        self.assign()
        command = {'id':str(uuid4()), 'action':'assign', 'version':self.version, 'assignee_id':DMITRY,
                   'visit_at':today+'T01:00:00+00:00', 'work_plan':'Осмотр'}
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/workflow',json=command).status_code,200)
        rows = [self.data.row, {**self.data.row,'id':str(uuid4()),'planned_date':today},
                {**self.data.row,'id':str(uuid4()),'planned_date':today,'status':'closed'},
                {**self.data.row,'id':str(uuid4()),'planned_date':'2000-01-01'}]
        original = self.upstream
        def upstream(req):
            if req.method=='GET' and req.url.path.endswith('/requests'):
                result = rows
                for k,v in req.url.params.multi_items():
                    if v.startswith('eq.'):result=[r for r in result if str(r.get(k))==v[3:]]
                    elif v.startswith('in.'):result=[r for r in result if str(r.get(k)) in v[4:-1].split(',')]
                return httpx.Response(200,json=result)
            return original(req)
        self.source.transport=httpx.MockTransport(upstream)
        first=self.web.get('/api/service/visits/today?limit=1').json()
        second=self.web.get('/api/service/visits/today?limit=1&offset=1').json()
        self.assertEqual(first['date'],today)
        self.assertEqual(first['total'],2)
        self.assertTrue(first['has_more'])
        self.assertFalse(second['has_more'])
        self.assertEqual(first['items'][0]['id'],ID)
        self.assertEqual(second['items'][0]['id'],rows[1]['id'])
        self.login='dmitry'
        self.assertEqual(self.web.get('/api/service/visits/today').status_code,403)

    def test_crm_manager_cannot_choose_service_role_via_request(self):
        self.login = 'manager'
        self.assertEqual(self.web.get('/api/service/config?role=lead').status_code, 403)
        self.assertFalse(self.data.calls)
