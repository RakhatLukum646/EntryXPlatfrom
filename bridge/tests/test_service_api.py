import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import httpx
from fastapi import FastAPI, Request, HTTPException
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_app import create_app
from service_gateway import ServiceGateway
from service_transport import sign

SECRET = 'isolated-service-key-for-tests-32-bytes'
LEAD = {'login':'chief','name':'Руководитель','role':'lead','display_name':'Руководитель'}

class ServiceApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {'SERVICE_API_SECRET':SECRET,'SERVICE_SOURCE':'local','SERVICE_TASKS_DB':str(Path(self.tmp.name)/'service-tasks.db'),
                    'SERVICE_API_URL':'','SERVICE_READ_ONLY':'false','SERVICE_BOT_ENABLED':'false'}
        with patch.dict(os.environ, self.env): self.app = create_app()
        self.source = self.app.state.source
        self.cid, self.aid = str(uuid4()), str(uuid4())
        self.source.call('POST','complexes',body={'id':self.cid,'name':'Тест ЖК','product':'door'})
        self.source.call('POST','apartments',body={'id':self.aid,'complex_id':self.cid,'number':'12','kind':'flat'})
        self.body = {'id':str(uuid4()),'kind':'apartment','complex_id':self.cid,'apartment_id':self.aid,'problem':'Заедает дверь'}

    def request(self, method, path, body=None, actor=LEAD, headers=None, app=None, files=None):
        async def run():
            request = httpx.Request(method,'http://worker'+path,json=body,files=files) if body is not None or files else httpx.Request(method,'http://worker'+path)
            content = request.read()
            request.headers.update(headers if headers is not None else sign(SECRET,method,request.url.raw_path.decode(),content,actor))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app or self.app)) as client:
                return await client.send(request)
        return asyncio.run(run())

    def create(self):
        result = self.request('POST','/api/service/requests',self.body)
        self.assertEqual(result.status_code,200,result.text)
        return result.json()['item']

    def test_health_is_public_but_data_requires_signature(self):
        self.assertEqual(self.request('GET','/health',headers={}).json(),{'ok':True})
        self.assertEqual(self.request('GET','/api/service/requests',headers={}).status_code,401)
        self.assertEqual(self.request('GET','/service').status_code,404)

    def test_creation_is_idempotent_across_worker_restart_and_logs_actor(self):
        first=self.create()
        with patch.dict(os.environ,self.env): restarted=create_app()
        second=self.request('POST','/api/service/requests',self.body,app=restarted)
        self.assertEqual(second.status_code,200,second.text)
        self.assertEqual(first['id'],second.json()['item']['id'])
        self.assertEqual(self.source.count({}),1)
        history=self.source.call('GET','request_history')
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]['actor_name'],'Руководитель')
        self.assertIsNone(first['created_by'])

    def test_conflicting_id_or_owner_is_rejected(self):
        self.create()
        self.assertEqual(self.request('POST','/api/service/requests',{**self.body,'problem':'Другая'}).status_code,409)
        self.assertEqual(self.request('POST','/api/service/requests',self.body,actor={**LEAD,'login':'other'}).status_code,409)

    def test_retry_after_source_write_response_lost(self):
        original=self.source.call
        lost=[True]
        def write(method,table,**kwargs):
            result=original(method,table,**kwargs)
            if method=='POST' and table=='requests' and lost[0]:
                lost[0]=False
                raise HTTPException(502,'Connection lost')
            return result
        with patch.object(self.source,'call',side_effect=write):
            self.assertEqual(self.request('POST','/api/service/requests',self.body).status_code,502)
            self.create()
        self.assertEqual(self.source.count({}),1)
        self.assertEqual(len(self.source.call('GET','request_history')),1)

    def test_cross_complex_apartment_is_rejected_without_request_write(self):
        self.body['complex_id']=str(uuid4())
        self.source.call('POST','complexes',body={'id':self.body['complex_id'],'product':'door'})
        self.assertEqual(self.request('POST','/api/service/requests',self.body).status_code,422)
        self.assertEqual(self.source.count({}),0)

    def test_number_reuses_apartment_and_bulk_retail_keep_native_shapes(self):
        del self.body['apartment_id']
        self.body['apartment_number']='12'
        self.assertEqual(self.create()['apartment_id'],self.aid)
        self.body={'id':str(uuid4()),'kind':'bulk_paid','complex_id':self.cid,'problem':'Заказ','price':12000}
        self.assertEqual(self.create()['type'],'paid')
        self.body={'id':str(uuid4()),'kind':'retail','address':'Улица 10','city':'Алматы','problem':'Замок'}
        row=self.create()
        self.assertEqual(row['product'],'lock')
        self.assertIsNone(row['complex_id'])

    def test_creates_missing_apartment_once(self):
        del self.body['apartment_id'];self.body['apartment_number']='99'
        row=self.create();self.create()
        found=self.source.call('GET','apartments',params={'number':'eq.99'})
        self.assertEqual(len(found),1)
        self.assertEqual(found[0]['complex_id'],self.cid)
        self.assertEqual(row['apartment_id'],found[0]['id'])

    def test_edit_uses_concurrency_guard_and_cannot_change_state_or_parent(self):
        row=self.create();path='/api/service/requests/'+row['id']
        edit={'expected_updated_at':row['updated_at'],'problem':'Уточнено'}
        result=self.request('PATCH',path,edit)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.request('PATCH',path,edit).status_code,409)
        self.assertEqual(self.request('PATCH',path,{**edit,'status':'closed'}).status_code,422)
        self.assertEqual(self.request('PATCH',path,{**edit,'complex_id':str(uuid4())}).status_code,422)

    def test_technician_cannot_create_or_read_unassigned_or_internal(self):
        row=self.create()
        tech={**LEAD,'role':'technician','profile_id':self.source.call('GET','profiles')[0]['id']}
        self.assertEqual(self.request('POST','/api/service/requests',self.body,actor=tech).status_code,403)
        self.assertEqual(self.request('GET','/api/service/requests/'+row['id'],actor=tech).status_code,404)
        self.assertEqual(self.request('GET','/internal/profiles',actor=tech).status_code,403)
        self.assertEqual(self.request('GET','/internal/profiles',actor=None).status_code,200)
        self.assertEqual(self.request('GET','/api/service/requests',actor=None).status_code,403)

    def test_signed_body_path_and_actor_cannot_be_changed_and_nonce_survives_restart(self):
        path='/api/service/requests'
        signature=sign(SECRET,'GET',path,actor=LEAD)
        self.assertEqual(self.request('GET',path,headers=signature).status_code,200)
        with patch.dict(os.environ,self.env): restarted=create_app()
        self.assertEqual(self.request('GET',path,headers=signature,app=restarted).status_code,401)
        self.assertEqual(self.request('GET',path+'?offset=1',headers=sign(SECRET,'GET',path,actor=LEAD)).status_code,401)
        self.assertEqual(self.request('POST',path,self.body,headers=sign(SECRET,'POST',path,b'{}',LEAD)).status_code,401)
        headers=sign(SECRET,'GET',path,actor=LEAD)
        headers['x-entryx-actor']=base64.urlsafe_b64encode(json.dumps({**LEAD,'login':'attacker'}).encode()).decode()
        self.assertEqual(self.request('GET',path,headers=headers).status_code,401)
        self.assertEqual(self.request('GET',path,headers=sign(SECRET,'GET',path,actor=LEAD,stamp=int(time.time())-120)).status_code,401)

    def test_missing_secret_fails_startup(self):
        with patch.dict(os.environ,{**self.env,'SERVICE_API_SECRET':''}):
            with self.assertRaises(ValueError): create_app()

    def test_bad_native_configuration_never_falls_back_to_supabase(self):
        for source in ('postgress','postgres'):
            with self.subTest(source=source), patch.dict(os.environ,{**self.env,'SERVICE_SOURCE':source,'SERVICE_DATABASE_URL':''}):
                with self.assertRaises(ValueError): create_app()

    def test_worker_does_not_allow_legacy_close_to_bypass_review(self):
        row=self.create();path='/api/service/requests/'+row['id']
        response=self.request('POST',path+'/status',{'status':'closed','expected_updated_at':row['updated_at']})
        self.assertEqual(response.status_code,409,response.text)
        response=self.request('POST',path+'/report',{'id':str(uuid4()),'comment':'Попытка обхода',
            'media_ids':[str(uuid4())],'close':True,'expected_updated_at':row['updated_at']})
        self.assertEqual(response.status_code,403,response.text)
        self.assertEqual(self.source.get(row['id'])['status'],'open')

    def test_gateway_forwards_verified_identity_and_multipart_not_browser_headers(self):
        row=self.create()
        gateway=ServiceGateway('http://worker',SECRET,transport=httpx.ASGITransport(app=self.app))
        frontend=FastAPI()
        @frontend.api_route('/api/service/{rest:path}',methods=['GET','POST'])
        async def proxy(rest:str,request:Request):
            request.state.agents=None
            return await gateway.forward(request,{k:v for k,v in LEAD.items() if k not in {'is_admin','active_role'}})
        # Actual JPEG signature accepted by existing media validation.
        response=self.request('POST',f"/api/service/requests/{row['id']}/media?stage=before",files={'file':('test.jpg',b'\xff\xd8\xff'+b'\x00'*20,'image/jpeg')},
                              headers={'x-entryx-actor':'forged','Authorization':'Bearer forged'},app=frontend)
        self.assertEqual(response.status_code,200,response.text)
        media=self.source.call('GET','media')[0]
        self.assertEqual(media['complex_id'],self.cid)
        self.assertTrue(media['storage_path'].startswith(self.cid+'/'+row['id']+'/before/'))
        detail=self.request('GET','/api/service/requests/'+row['id'],headers={},app=frontend)
        self.assertEqual(detail.status_code,200,detail.text)
        self.assertNotIn('set-cookie',detail.headers)

    def test_read_only_blocks_new_commands(self):
        with patch.dict(os.environ,{**self.env,'SERVICE_READ_ONLY':'true'}): app=create_app()
        self.assertEqual(self.request('POST','/api/service/requests',self.body,app=app).status_code,403)

    def test_internal_core_snapshot_is_durable_and_not_writable_by_browser_actor(self):
        payload={'items':[{'id':str(uuid4()),'name':'Сделка'}]}
        self.assertEqual(self.request('POST','/internal/core',payload,actor=LEAD).status_code,403)
        response=self.request('POST','/internal/core',payload,actor=None)
        self.assertEqual(response.status_code,200,response.text)
        with patch.dict(os.environ,self.env): restarted=create_app()
        result=self.request('GET','/api/service/business/core-deals',app=restarted)
        self.assertEqual(result.json()['items'],payload['items'])

    def test_edit_history_failure_is_retried_when_card_is_opened(self):
        row=self.create();original=self.source.call
        def unavailable(method,table,**kwargs):
            if table=='request_history':raise HTTPException(502,'History unavailable')
            return original(method,table,**kwargs)
        with patch.object(self.source,'call',side_effect=unavailable):
            result=self.request('PATCH','/api/service/requests/'+row['id'],{'expected_updated_at':row['updated_at'],'problem':'Уточнение'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertFalse(result.json()['history_synced'])
        detail=self.request('GET','/api/service/requests/'+row['id'])
        self.assertEqual(detail.status_code,200,detail.text)
        self.assertEqual(len([r for r in detail.json()['history'] if r['kind']=='edited']),1)
        self.request('GET','/api/service/requests/'+row['id'])
        self.assertEqual(len([r for r in self.source.call('GET','request_history') if r['kind']=='edited']),1)

    def test_technical_room_and_defect_flags_follow_source_contract(self):
        del self.body['apartment_id']
        self.body.update(apartment_number='Тех-1',apartment_kind='tech',is_factory_defect=True,is_replacement=True)
        row=self.create()
        apartment=self.source.call('GET','apartments',params={'id':'eq.'+row['apartment_id']})[0]
        self.assertEqual(apartment['kind'],'tech')
        self.assertTrue(row['is_factory_defect'])
        self.assertTrue(row['is_replacement'])
