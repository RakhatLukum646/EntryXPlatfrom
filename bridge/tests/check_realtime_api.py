"""Run inside the bridge image; all events and sessions use temporary databases."""
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from auth import Auth, COOKIE
from engine import Store, PROCESS
from push import configure_push


class RealtimeAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'FIREBASE_CREDENTIALS': str(root/'missing.json'),
                                          'BRIDGE_PUBLIC_URL': 'https://entryx.test',
                                          'APP_ADMIN_LOGIN': 'tester', 'APP_ADMIN_PASSWORD': 'test-password-only'})
        self.env.start()
        self.auth = Auth(root)
        self.store = Store(root/'bridge.db')
        self.app = FastAPI()
        configure_push(self.app, None, SimpleNamespace(store=self.store), root/'bridge.db', auth=self.auth)
        self.client = TestClient(self.app, base_url='https://entryx.test')
        self.client.__enter__()
        self.origin = {'origin': 'https://entryx.test'}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.store.db.close()
        self.env.stop()
        self.temp.cleanup()

    def login(self):
        self.client.cookies.set(COOKIE, self.auth.issue('tester'))

    def test_session_required(self):
        with self.assertRaises(WebSocketDisconnect) as result:
            with self.client.websocket_connect('/api/realtime', headers=self.origin):
                pass
        self.assertEqual(result.exception.code, 4401)

    def test_cross_origin_connection_is_rejected(self):
        self.login()
        with self.assertRaises(WebSocketDisconnect) as result:
            with self.client.websocket_connect('/api/realtime', headers={'origin': 'https://other.test'}):
                pass
        self.assertEqual(result.exception.code, 4403)

    def test_role_access_is_enforced(self):
        self.login()
        self.auth.users['tester']['agents'] = ['manager']
        other = next(agent for agent in PROCESS['agents'] if agent != 'manager')
        with self.client.websocket_connect('/api/realtime', headers=self.origin) as ws:
            self.assertEqual(ws.receive_json()['type'], 'ready')
            ws.send_json({'type': 'state', 'installation_id': str(uuid4()), 'agent': other, 'visible': True})
            with self.assertRaises(WebSocketDisconnect) as result:
                ws.receive_json()
            self.assertEqual(result.exception.code, 4403)

    def test_foreground_delivery_works_without_firebase_permission(self):
        self.login()
        installation = str(uuid4())
        result = []
        with self.client.websocket_connect('/api/realtime', headers=self.origin) as ws:
            ws.receive_json()
            ws.send_json({'type': 'state', 'installation_id': installation, 'agent': 'manager', 'visible': True})
            self.assertEqual(ws.receive_json()['type'], 'state')
            thread = threading.Thread(target=lambda: result.append(self.app.state.realtime.publish(
                {'id': 1, 'deal_id': 'test-deal'}, {'manager': 'new'})))
            thread.start()
            message = ws.receive_json()
            self.assertEqual(message['type'], 'notification')
            self.assertEqual(message['data']['deal_id'], 'test-deal')
            ws.send_json({'type': 'ack', 'notification_id': message['data']['notification_id']})
            thread.join(timeout=3)
            self.assertEqual(result, [{(installation, 'manager')}])

if __name__ == '__main__':
    unittest.main()
