import os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4,uuid5,NAMESPACE_URL
from datetime import datetime,timedelta,timezone,date
from unittest.mock import patch
from fastapi import FastAPI,Request
from fastapi.testclient import TestClient
from service import configure_service

class ServiceBusinessTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.env=patch.dict(os.environ,{'SERVICE_SOURCE':'local','SERVICE_TASKS_DB':str(Path(self.temp.name)/'tasks.db'),
            'SERVICE_SUPABASE_URL':'','SERVICE_SUPABASE_KEY':'','SERVICE_READ_ONLY':'false','SERVICE_BOT_ENABLED':'false'})
        self.env.start();self.addCleanup(self.env.stop)
        self.worker=str(uuid5(NAMESPACE_URL,'entryx-service-installer:Дмитрий'))
        auth=SimpleNamespace(users={'lead':{'name':'Игорь'},'tech':{'name':'Дмитрий','service_role':'technician','profile_id':self.worker}})
        self.app=FastAPI()
        @self.app.middleware('http')
        async def login(request:Request,next):
            request.state.user=request.headers.get('x-test-user','lead')
            request.state.agents=None if request.state.user=='lead' else []
            return await next(request)
        self.source=configure_service(self.app,auth)
        self.client=TestClient(self.app);self.client.__enter__();self.addCleanup(self.client.__exit__,None,None,None)

    def post(self,path,body,code=200,tech=False):
        r=self.client.post('/api/service/'+path,json=body,headers={'x-test-user':'tech'} if tech else {})
        self.assertEqual(r.status_code,code,r.text)
        return r.json()

    def object(self,**kw):
        data={'name':'ЖК Тест','factory':'Завод А','brigade':'Бригада Б','warranty_start':'2020-01-01','warranty_end':'2021-01-01',
            'sla_days':2,'retention_amount':'10000','retention_due':'2020-01-01','retention_owner':'lead',**kw}
        return self.post('business/objects',data)['item']

    def intake(self,obj,**kw):
        return self.post('business/intake',{'object_id':obj['id'],'problem':'Не работает замок','defect':'Замок',
            'received_at':(datetime.now(timezone.utc)-timedelta(days=4)).isoformat(),**kw})['item']

    def test_expired_warranty_needs_approval_then_full_worker_report_closes_once(self):
        obj=self.object();row=self.intake(obj);rid=row['id']
        self.post(f'requests/{rid}/workflow',{'id':str(uuid4()),'action':'accept','version':0})
        command={'id':str(uuid4()),'action':'assign','version':1,'assignee_id':self.worker,'visit_at':datetime.now(timezone.utc).isoformat(),'work_plan':'Заменить замок'}
        self.post(f'requests/{rid}/workflow',command,409)
        self.post(f'business/requests/{rid}',{'version':0,'object_id':obj['id'],'defect':'Замок','billing':'exception','reason':'Согласовано руководителем'})
        assigned=self.post(f'requests/{rid}/workflow',command)
        self.assertEqual(assigned['service']['phase'],'assigned')
        self.post(f'requests/{rid}/workflow',{'id':str(uuid4()),'action':'start','version':2},tech=True)
        detail=self.client.get(f'/api/service/requests/{rid}',headers={'x-test-user':'tech'}).json()
        self.assertNotIn('retention_amount',str(detail))
        upload=self.client.post(f'/api/service/requests/{rid}/media',files={'file':('after.png',b'\x89PNG\r\n\x1a\n'+b'x'*100,'image/png')},headers={'x-test-user':'tech'})
        self.assertEqual(upload.status_code,200,upload.text)
        media=upload.json()['item']
        report={'id':str(uuid4()),'comment':'Замок заменён','media_ids':[media['id']],'expected_updated_at':detail['item']['updated_at']}
        self.post(f'requests/{rid}/report',report,tech=True)
        closed=self.post(f'requests/{rid}/workflow',{'id':str(uuid4()),'action':'close','version':4})
        self.assertEqual(closed['service']['phase'],'closed')
        stats=self.client.get('/api/service/business/analytics').json()
        self.assertEqual(stats['totals']['closed'],1)
        self.assertEqual(stats['totals']['closed_late'],1)
        self.assertEqual(self.client.get('/api/service/business/analytics',headers={'x-test-user':'tech'}).status_code,403)

    def test_receipt_retry_does_not_duplicate_money_and_overpayment_is_rejected(self):
        obj=self.object();receipt={'id':str(uuid4()),'amount':'4000','paid_at':str(date.today()),'reference':'Выписка №1'}
        for _ in range(2):self.assertEqual(self.post(f"business/objects/{obj['id']}/receipts",receipt)['item']['retention_remaining'],'6000')
        self.post(f"business/objects/{obj['id']}/receipts",{**receipt,'id':str(uuid4()),'amount':'6000.01'},422)
        self.post(f"business/objects/{obj['id']}/receipts",{**receipt,'amount':'5000'},409)

    def test_sla_is_frozen_and_filtered_csv_escapes_formula_cells(self):
        obj=self.object(name='=1+2');row=self.intake(obj)
        before=self.client.get('/api/service/business/analytics').json()['items'][0]['contract']['due_date']
        fields={k:v for k,v in obj.items() if k in {'id','version','name','factory','brigade','sla_days','retention_amount','retention_due'}}
        self.post('business/objects',{**fields,'sla_days':7})
        data=self.client.get('/api/service/business/analytics?factory=Завод%20А&defect=Замок').json()
        self.assertEqual(data['totals']['total'],1);self.assertEqual(data['totals']['overdue'],1)
        self.assertEqual(data['items'][0]['contract']['due_date'],before)
        self.assertEqual(self.client.get('/api/service/business/analytics?factory=Другой').json()['totals']['total'],0)
        export=self.client.get('/api/service/business/analytics?export=true')
        self.assertIn("'=1+2",export.text)

    def test_manual_intake_is_idempotent_and_object_updates_use_versions(self):
        obj=self.object();identifier=str(uuid4())
        self.intake(obj,id=identifier);self.intake(obj,id=identifier)
        self.assertEqual(self.source.count({}),1)
        self.post('business/objects',{'id':obj['id'],'version':0,'name':'Чужая версия'},409)
        self.assertEqual(self.client.get('/api/service/config').json()['source'],'entryx')

    def test_core_handover_requires_installation_date_and_is_idempotent(self):
        deal={'id':str(uuid4()),'name':'Сданный объект','stage':'OPLACHENO','objectAddress':'Адрес'}
        self.assertEqual(self.source.business.sync_core([deal]),0)
        deal['serviceHandoverDate']=str(date.today()+timedelta(days=2))
        self.assertEqual(self.source.business.sync_core([deal]),0)
        deal['serviceHandoverDate']='2026-01-02'
        self.assertEqual(self.source.business.sync_core([deal]),1)
        self.assertEqual(self.source.business.sync_core([deal]),0)
        obj=self.source.business.objects()[0]
        self.assertEqual(obj['core_deal_id'],deal['id'])
        self.assertEqual(obj['warranty_status'],'unknown')

    def test_accepted_sla_waits_for_acceptance_and_due_override_requires_reason(self):
        obj=self.object(sla_basis='accepted');row=self.intake(obj)
        self.assertIsNone(self.source.business.snapshot(row,{'assigned_at':'2026-01-01'})['due_date'])
        meta=self.source.business.snapshot(row,{'accepted_at':'2026-01-01'})
        self.assertEqual(meta['due_date'],'2026-01-03')
        self.post('business/requests/'+row['id'],{'version':meta['version'],'object_id':obj['id'],'due_date':'2026-01-06'},422)
        changed=self.post('business/requests/'+row['id'],{'version':meta['version'],'object_id':obj['id'],'due_date':'2026-01-06','reason':'Заказчик согласовал перенос'})['item']
        self.assertEqual(changed['due_date'],'2026-01-06')

    def test_monthly_types_work_and_defects_use_business_dates_and_real_fields(self):
        cid=str(uuid4())
        self.source.call('POST','complexes',body={'id':cid,'name':'ЖК Месяц','product':'door'})
        rows=[
            {'received_at':'2026-11-30T23:30:00+00:00','type':'warranty','work_type':'Регулировка','defect':'Петля','is_factory_defect':True},
            {'received_at':'2026-12-15T12:00:00+05:00','type':'paid','work_type':None,'work_detail':'Свободный текст, не классификация'},
            {'received_at':'2026-12-31T20:00:00+00:00','type':'warranty','work_type':'Замена'},
            {'received_at':'invalid','created_at':'invalid','type':'warranty'}]
        for row in rows:
            self.source.call('POST','requests',body={'id':str(uuid4()),'complex_id':cid,'status':'open','problem':'Тест','product':'door',**row})
        response=self.client.get('/api/service/business/analytics?start=2026-12-01&end=2026-12-31')
        self.assertEqual(response.status_code,200,response.text)
        data=response.json()
        self.assertEqual(data['totals']['total'],2)
        self.assertEqual(data['totals']['warranty'],1)
        self.assertEqual(data['totals']['paid'],1)
        self.assertEqual(data['totals']['factory_defect'],1)
        self.assertEqual(data['groups']['work_type']['Регулировка']['total'],1)
        self.assertEqual(data['groups']['work_type']['Не указано']['total'],1)
        self.assertEqual(data['groups']['defect_name']['Петля']['total'],1)
        self.assertEqual(data['groups']['defect_name']['Не указано']['total'],1)
        self.assertEqual(data['groups']['object_name']['ЖК Месяц']['total'],2)
        self.assertIn('2026-12-01',[row['received_date'] for row in data['items']])

if __name__=='__main__':unittest.main()
