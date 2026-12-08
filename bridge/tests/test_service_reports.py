import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from test_service import LocalClient, ID, STAMP
from service import configure_service
from service_reports import MAX_MEDIA

PNG = b'\x89PNG\r\n\x1a\n' + b'fixture'


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.role = None
        self.calls, self.media, self.history = [], [], []
        self.row = {'id': ID, 'status': 'in_progress', 'updated_at': STAMP}
        self.fail_table = None
        self.storage_failure = False
        app = FastAPI()

        @app.middleware('http')
        async def auth(request, call_next):
            request.state.user = 'admin'
            request.state.agents = self.role
            return await call_next(request)

        with patch.dict(os.environ, {'SERVICE_SOURCE':'supabase', 'SERVICE_SUPABASE_URL': 'https://source.invalid',
                        'SERVICE_SUPABASE_KEY': 'sb_secret_test', 'SERVICE_READ_ONLY': 'false',
                        'SERVICE_TASKS_DB': str(Path(self.tmp.name) / 'tasks.db')}):
            self.source = configure_service(app)
        self.source.transport = httpx.MockTransport(self.upstream)
        self.web = LocalClient(app)

    def upstream(self, req):
        self.calls.append(req)
        if '/storage/v1/' in req.url.path:
            if self.storage_failure:
                return httpx.Response(403, json={'error': 'sb_secret_test'})
            if '/object/sign/' in req.url.path:
                return httpx.Response(200, json={'signedURL': '/object/sign/request-media/file.png?token=temporary'})
            return httpx.Response(200, json={'Key': 'request-media/file.png'})
        table = req.url.path.rsplit('/', 1)[-1]
        if req.method == 'POST' and table == self.fail_table:
            return httpx.Response(500, json={'error': 'sb_secret_test'})
        if table == 'requests':
            if req.headers.get('Prefer') == 'count=exact':
                return httpx.Response(200, headers={'Content-Range': '0-0/134'}, json=[{'id': ID}])
            if req.method == 'PATCH':
                if self.row['updated_at'] != req.url.params['updated_at'][3:]:
                    return httpx.Response(200, json=[])
                self.row.update(json.loads(req.content))
            return httpx.Response(200, json=[self.row])
        rows = self.media if table == 'media' else self.history
        if req.method == 'POST':
            row = json.loads(req.content)
            rows.append(row)
            return httpx.Response(201, json=[row])
        result = list(rows)
        for key, value in req.url.params.multi_items():
            if value.startswith('eq.'):
                result = [r for r in result if str(r.get(key)) == value[3:]]
            if value.startswith('in.'):
                result = [r for r in result if str(r.get(key)) in value[4:-1].split(',')]
        return httpx.Response(200, json=result)

    def upload(self, data=PNG):
        return self.web.post(f'/api/service/requests/{ID}/media', files={'file': ('photo.png', data, 'image/png')})

    def report(self, media_id, **changes):
        return {'id': str(uuid4()), 'media_ids': [media_id], 'comment': 'Отрегулировал петли',
                'cause': 'installation', 'close': True, 'expected_updated_at': STAMP, **changes}

    def test_upload_is_native_after_media_and_stays_private(self):
        res = self.upload()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertNotIn('sb_secret_test', res.text)
        self.assertNotIn('storage_path', res.json()['item'])
        row = self.media[0]
        self.assertEqual((row['request_id'], row['stage'], row['kind']), (ID, 'after', 'photo'))
        storage = next(c for c in self.calls if '/storage/' in c.url.path)
        self.assertEqual(storage.headers['Content-Type'], 'image/png')
        self.assertNotIn('Authorization', storage.headers)

    def test_request_photo_is_before_media_and_cannot_complete_work_report(self):
        response=self.web.post(f'/api/service/requests/{ID}/media?stage=before',files={'file':('photo.png',PNG,'image/png')})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['item']['stage'],'before')
        self.assertEqual(self.media[0]['stage'],'before')
        report=self.report(response.json()['item']['id'],close=False)
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report',json=report).status_code,422)
        self.assertEqual(self.row['status'],'in_progress')
        self.assertEqual(self.history,[])

    def test_invalid_attachment_stage_never_writes_storage(self):
        response=self.web.post(f'/api/service/requests/{ID}/media?stage=invalid',files={'file':('photo.png',PNG,'image/png')})
        self.assertEqual(response.status_code,422)
        self.assertFalse(self.calls)

    def test_svg_and_spoofed_mime_are_rejected_without_storage_write(self):
        self.assertEqual(self.upload(b'<svg onload="alert(1)">').status_code, 422)
        self.assertFalse(any(c.method == 'POST' for c in self.calls))

    def test_video_is_saved_as_after_video(self):
        mp4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 12
        res = self.web.post(f'/api/service/requests/{ID}/media', files={'file': ('clip.mp4', mp4, 'video/mp4')})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.media[0]['kind'], 'video')
        self.assertEqual(self.media[0]['mime_type'], 'video/mp4')

    def test_report_can_be_saved_without_closing(self):
        body = self.report(self.upload().json()['item']['id'], close=False)
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report', json=body).status_code, 200)
        self.assertEqual(self.row['status'], 'in_progress')
        self.assertEqual(len(self.history), 1)

    def test_closed_request_rejects_uploads(self):
        self.row['status'] = 'closed'
        self.assertEqual(self.upload().status_code, 409)
        self.assertFalse(self.media)

    def test_large_and_empty_uploads_are_rejected(self):
        self.assertEqual(self.upload(b'').status_code, 422)
        self.assertEqual(self.upload(PNG + b'x' * MAX_MEDIA).status_code, 413)
        self.assertFalse(self.media)

    def test_failed_storage_does_not_create_metadata_or_close(self):
        self.storage_failure = True
        res = self.upload()
        self.assertEqual(res.status_code, 502)
        self.assertNotIn('sb_secret_test', res.text)
        self.assertFalse(self.media)
        self.assertEqual(self.row['status'], 'in_progress')

    def test_metadata_failure_removes_only_new_object(self):
        self.fail_table = 'media'
        self.assertEqual(self.upload().status_code, 502)
        deletes = [c for c in self.calls if c.method == 'DELETE']
        self.assertEqual(len(deletes), 1)
        self.assertEqual(len(json.loads(deletes[0].content)['prefixes']), 1)

    def test_report_saves_history_before_closing_and_retry_is_idempotent(self):
        media_id = self.upload().json()['item']['id']
        body = self.report(media_id)
        url = f'/api/service/requests/{ID}/report'
        res = self.web.post(url, json=body)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.row['status'], 'closed')
        self.assertIn('Монтаж', self.history[0]['body'])
        self.assertEqual(self.history[0]['actor_name'], 'admin')
        self.assertEqual(self.history[0]['media_paths'], [self.media[0]['storage_path']])
        writes = [r.url.path for r in self.calls if r.method in ('POST', 'PATCH')]
        self.assertLess(writes.index('/rest/v1/request_history'), writes.index('/rest/v1/requests'))
        self.assertEqual(self.web.post(url, json=body).status_code, 200)
        self.assertEqual(len(self.history), 1)
        self.assertEqual(self.web.post(url, json={**body, 'comment': 'Другой отчёт'}).status_code, 409)

    def test_failed_history_never_closes_and_preserves_evidence(self):
        body = self.report(self.upload().json()['item']['id'])
        self.fail_table = 'request_history'
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report', json=body).status_code, 502)
        self.assertEqual(self.row['status'], 'in_progress')
        self.assertEqual(len(self.media), 1)

    def test_report_requires_own_after_media_and_nonempty_result(self):
        media_id = self.upload().json()['item']['id']
        url = f'/api/service/requests/{ID}/report'
        self.assertEqual(self.web.post(url, json=self.report(str(uuid4()))).status_code, 422)
        self.assertEqual(self.web.post(url, json=self.report(media_id, comment='  ')).status_code, 422)
        self.media[0]['stage'] = 'before'
        self.assertEqual(self.web.post(url, json=self.report(media_id)).status_code, 422)
        self.assertFalse(self.history)

    def test_stale_report_does_not_overwrite_source(self):
        body = self.report(self.upload().json()['item']['id'], expected_updated_at='old')
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report', json=body).status_code, 409)
        self.assertFalse(self.history)

    def test_preview_verifies_card_ownership_and_returns_expiring_link(self):
        mid = self.upload().json()['item']['id']
        url = f'/api/service/requests/{ID}/media/{mid}'
        res = self.web.get(url)
        self.assertEqual(res.status_code, 307)
        self.assertIn('/storage/v1/object/sign/', res.headers['location'])
        wrong = f'/api/service/requests/{uuid4()}/media/{mid}'
        self.assertEqual(self.web.get(wrong).status_code, 404)

    def test_access_denied_before_any_source_request(self):
        self.role = ['manager']
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(self.web.post(f'/api/service/requests/{ID}/report', json=self.report(str(uuid4()))).status_code, 403)
        self.assertFalse(self.calls)

    def test_summary_counts_all_source_records_not_loaded_page(self):
        res = self.web.get('/api/service/summary')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['active'], 134)
        self.assertEqual(len(self.calls), 3)


if __name__ == '__main__':
    unittest.main()
