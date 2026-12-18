import sqlite3
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analytics_mcp as m


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.addCleanup(self.db.close)
        engine = SimpleNamespace(store=SimpleNamespace(db=self.db, lock=threading.Lock()))
        self.user = dict(agents=None, session_version='v')
        self.crm = Mock()
        app = FastAPI()

        @app.middleware('http')
        async def login(request: Request, call_next):
            request.state.agents = self.user['agents']
            request.state.user = 'tester'
            return await call_next(request)

        m.configure_mcp(app, engine, self.crm, SimpleNamespace(users={'tester': self.user}, refresh=lambda: None))
        self.client = TestClient(app)
        self.manage = {'X-Entryx-MCP': 'manage'}

    def issue(self):
        return self.client.post(m.KEYS, json={'label':'Alice'}, headers=self.manage).json()

    def call(self, key, method='ping', **params):
        return self.client.post(m.PATH, headers={'Authorization':'Bearer '+key['token']},
                                json={'id':1, 'jsonrpc':'2.0', 'method':method, 'params':params})

    def test_usage(self):
        import time
        for days in (0,91):
            self.assertEqual(self.client.post(m.KEYS,json=dict(label="test",days=days),headers=self.manage).status_code,422)
        key = self.client.post(m.KEYS,json=dict(label="test",days=7),headers=self.manage).json()
        row, = self.client.get(m.KEYS).json()
        self.assertIsNone(row['last_used'])
        self.assertAlmostEqual(row['expires']-time.time(), 604800, delta=5)
        self.assertEqual(self.call(key).status_code,200)
        self.assertTrue(self.client.get(m.KEYS).json()[0]['last_used'])

    def test_access(self):
        self.assertEqual(self.client.post(m.KEYS, json={'label':'a'}).status_code, 403)
        a,b = self.issue(),self.issue()
        self.assertNotIn(a['token'],self.client.get(m.KEYS).text)
        self.assertNotIn(a['token'],str(list(self.db.iterdump())))
        self.assertEqual(self.client.post(m.PATH).status_code,401)
        self.assertEqual(self.client.get(m.PATH).status_code,405)
        self.assertEqual(self.client.post(m.PATH,headers={'origin':'https://example.org'}).status_code,403)
        self.assertEqual(self.client.delete(m.KEYS+'/'+a['id'],headers=self.manage).status_code,204)
        self.assertEqual(self.call(a).status_code,401)
        self.assertEqual(self.call(b).status_code,200)
        self.user['agents']=['sales']
        self.assertEqual(self.client.get(m.KEYS).status_code,403)
        self.assertEqual(self.client.post(m.KEYS,json={'label':'a'},headers=self.manage).status_code,403)
        self.assertEqual(self.call(b).status_code,401)
        self.user.update(agents=None,session_version='new')
        self.assertEqual(self.call(b).status_code,401)
        c=self.issue()
        self.db.execute('UPDATE analytics_mcp_keys SET expires=0')
        self.assertEqual(self.call(c).status_code,401)

    def test_tools(self):
        a=self.issue()
        self.assertEqual(self.call(a,'initialize',protocolVersion='2025-03-26').json()['result']['protocolVersion'],'2025-03-26')
        self.assertEqual(len(self.call(a,'tools/list').json()['result']['tools']),2)
        for args in ({'days':1},{'scope':'private'},{'section':'files'},{'extra':True}):
            self.assertEqual(self.call(a,'tools/call',name='entryx_current',arguments=args).json()['error']['code'],-32602)
        self.crm.list.assert_not_called()
        data = dict.fromkeys(m.COMMON+m.SECTIONS, 1)
        with patch.object(m,'aggregate',return_value=data):
            for section in m.SECTIONS:
                result=self.call(a,'tools/call',name='entryx_report',arguments={'section':section}).json()['result']
                self.assertEqual(set(result['structuredContent']),set(m.COMMON)|{section})
        self.crm.list.side_effect=RuntimeError('private')
        error=self.call(a,'tools/call',name='entryx_current').json()['result']
        self.assertTrue(error['isError'])
        self.assertNotIn('private',str(error))
