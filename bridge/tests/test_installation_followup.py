import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
from uuid import uuid4
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from engine import Store
from installations import configure_installations
from installation_followup import reminders, TZ
from installation_warranty import transfer, RemoteRegistry
from service_app import create_app
from service_gateway import ServiceGateway
from service_business import ServiceBusiness
from test_installation_flow import exercise


class InstallationFollowupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Store(self.root/'bridge.db')
        self.addCleanup(self.store.db.close)
        self.key=str(uuid4())
        self.deal=dict(id=self.key,name='ДЕМО ЖК-42',stage='PODGOTOVKA')
        engine=SimpleNamespace(store=self.store)
        crm=Mock()
        crm.get.return_value=self.deal
        crm.list.return_value=[self.deal]
        crm.attach.return_value={'id':'confirmed'}
        self.prod=ServiceBusiness(self.root/'production.db')
        app=FastAPI()
        self.roles=None
        @app.middleware('http')
        async def auth(request:Request,call):
            request.state.user='tester'
            request.state.agents=self.roles
            request.state.service_view={'role':'lead'}
            return await call(request)
        @app.get('/files/{uid}')
        def file(uid:str):
            doc=self.store.doc(uid)
            return FileResponse(self.root/self.key/(uid+'_'+doc['name']))
        configure_installations(app,crm,engine,self.root,SimpleNamespace(business=self.prod))
        self.monitor=engine.installation_followup
        self.client=TestClient(app)
        self.prefix='/api/installation/'+self.key
        self.addCleanup(self.client.close)

    def test_chat_roles(self):
        c=self.client
        url=self.prefix+'/flow'
        def post(op,**data):
            v=c.get(url).json()['state']['version']
            return c.post(url,json={'action':op,'version':v,'data':data}).status_code
        self.roles=['pto']
        self.assertEqual(post('layout',doors='201',hardware=1,crew='тест',checked=True),200)
        self.assertEqual(post('training',ready=True),403)
        self.roles=None
        self.assertEqual(post('training',ready=True),200)
        self.roles=['montazh']
        self.assertEqual(post('start',advance=True,register=True,ready=True),200)
        self.assertEqual(post('brief',safety=True),403)
        self.roles=['foreman']
        self.assertEqual(c.get('/api/installation').json()['items'][0]['tasks'][0]['key'],'brief')
        self.assertEqual(post('message',comment='На объекте'),200)
        self.assertEqual(post('resolve',comment='Проверено'),403)
        self.assertEqual(post('verify',received=1,fittings=1,intact=True),422)
        self.assertEqual(c.get(url).json()['feed'][0]['data']['comment'],'На объекте')
        self.roles=['manager']
        self.assertEqual(c.get('/api/installation').json()['items'][0]['tasks'],[])
        self.assertEqual(post('brief',safety=True),403)
        self.roles=['unknown']
        self.assertEqual(c.get(url).status_code,403)

    def test_end_to_end_and_isolation(self):
        c=self.client
        exercise(c,self.key)
        for _ in range(2):self.monitor.tick([self.deal],True)
        self.assertEqual(self.prod.objects(),[])
        self.assertEqual(len(self.monitor.sandbox().objects()),1)
        self.assertEqual(c.get('/api/installation-notices').json()['items'],[])
        self.assertEqual(c.get('/service-install-notices').json()['items'],[])
        obj=c.get(self.prefix+'/training-service').json()
        self.assertEqual(obj['warranty_status'],'active')
        self.assertEqual(obj['sla_days'],7)
        self.assertEqual(len(obj['documents']),4)
        for f in obj['documents']:
            self.assertTrue(c.get(self.prefix+'/training-service?doc='+f['id']).content.startswith(b'%PDF'))
        events=c.get(self.prefix+'/flow').json()['notices']
        self.assertEqual(sum(e['code']=='delivered' for e in events),1)
        self.assertEqual(len(events),len({e['code'] for e in events}))
        self.assertIn('coo:submit',[r['code'] for r in c.get(self.prefix+'/training-reminders').json()['items']])
        self.roles=['montazh']
        self.assertEqual(c.get(self.prefix+'/training-service').status_code,403)
        self.assertEqual(c.get(self.prefix+'/training-reminders').status_code,403)
        self.assertEqual(c.get(self.prefix+'/flow').json()['notices'],[])

    def test_retry_and_remote_registry(self):
        exercise(self.client,self.key)
        state=self.client.get(self.prefix+'/flow').json()['state']
        secret='installation-service-fixture-only-32-bytes'
        self.deal['name']='ЖК'
        with patch.dict(os.environ,dict(SERVICE_API_SECRET=secret,SERVICE_SOURCE='local',
                SERVICE_TASKS_DB=str(self.root/'service-tasks.db'),SERVICE_API_URL='',
                SERVICE_READ_ONLY='false',SERVICE_BOT_ENABLED='false')):
            app=create_app()
        with TestClient(app) as client:
            def handle(request):
                r=client.request(request.method,request.url.path,headers=dict(request.headers),content=request.read())
                return httpx.Response(r.status_code,content=r.content,headers=dict(r.headers))
            gateway=ServiceGateway('http://testserver',secret,transport=httpx.MockTransport(handle))
            registry=RemoteRegistry(gateway)
            gateway.business.sync_core([dict(self.deal,serviceHandoverDate=state['handover'])])
            a=transfer(registry,self.deal,state,self.store,self.root)
            b=transfer(registry,self.deal,state,self.store,self.root)
            self.assertEqual(a,b)
            self.assertEqual(len(registry.objects()),1)
            self.assertEqual(len(b['documents']),4)
            self.assertEqual(registry.objects()[0]['warranty_end'],state['end'])

    def test_failed_delivery_retries_once(self):
        exercise(self.client,self.key)
        db=self.store.db
        with db:
            db.execute('DELETE FROM install_delivery')
            db.execute("DELETE FROM install_notice WHERE code='delivered'")
        with patch('installation_followup.transfer',side_effect=OSError('offline')):
            self.monitor.tick([self.deal],True)
        self.assertIsNone(self.monitor.result(self.key))
        self.assertEqual(db.execute("SELECT active FROM install_notice WHERE code='failure'").fetchone()[0],1)
        with db:db.execute('UPDATE install_delivery SET retry=0')
        self.monitor.tick([self.deal],True)
        self.assertEqual(len(self.monitor.result(self.key)['documents']),4)
        self.assertEqual(db.execute("SELECT active FROM install_notice WHERE code='failure'").fetchone()[0],0)
        self.assertEqual(len(self.monitor.sandbox().objects()),1)

    def test_overdue_and_seen(self):
        day=datetime(2026,12,15,18,tzinfo=TZ)
        s=dict(tickets={},days={'shift':dict(due='2026-12-15')},pending='shift')
        self.assertFalse(list(reminders(s,day-timedelta(minutes=1))))
        self.assertEqual([r[1] for r in reminders(s,day)],['foreman'])
        self.assertEqual([r[1] for r in reminders(s,day+timedelta(days=1))],['foreman','montazh'])
        s=dict(tickets={},next='terms',due='2026-12-15')
        self.assertEqual([r[1] for r in reminders(s,day+timedelta(days=2))],['manager'])
        for _ in range(3):self.monitor.deadlines(self.key,s,day+timedelta(days=3))
        c=self.client
        self.roles=['pto']
        self.assertFalse(c.get('/api/installation-notices').json()['items'])
        self.roles=['rukovoditel']
        rows=c.get('/api/installation-notices').json()['items']
        self.assertEqual([r['code'] for r in rows],['due:coo:terms'])
        self.assertEqual(c.post(self.prefix+'/seen?code=due:coo:terms').status_code,200)
        self.assertFalse(c.get('/api/installation-notices').json()['items'])
        self.roles=['manager']
        self.assertEqual(len(c.get('/api/installation-notices').json()['items']),1)
        self.monitor.deadlines(self.key,dict(tickets={},next='closed'),day)
        self.assertFalse(c.get('/api/installation-notices').json()['items'])
