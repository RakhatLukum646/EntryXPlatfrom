import copy
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date,datetime,timedelta
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI,Request,HTTPException
from fastapi.testclient import TestClient
import engine
from flow_simulator import Simulator,engine_module
from flow_console import configure_flow_console,demo_deal

class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.manager=Simulator(Path(self.tmp.name)/'simulation.db')
        self.addCleanup(self.close)
    def close(self):
        for session in self.manager.cache.values():session.close()
    def run_demo(self,key='demo:elite',day=date(2026,4,21)):
        return self.manager.create('admin',demo_deal(key,day),day)
    def test_real_process_creates_parallel_tasks_with_stage_and_phase_in_journal(self):
        run=self.run_demo();state=run.state()
        self.assertEqual({t['role'] for t in state['current']},{'yulia','buh'})
        self.assertTrue(all(event['stage_label']=='Сверка' and event['phase']=='Договор' for event in state['events']))
        created=[event for event in state['events'] if event['kind']=='task']
        self.assertTrue(all(event['step'] for event in created))
    def test_virtual_clock_opens_scheduled_task_and_rewinds_it(self):
        run=self.run_demo('demo:atlant');before=run.state()
        self.assertTrue(before['planned']);self.assertEqual(before['next_date'],'2026-04-22')
        run.move_clock('next_action',0)
        self.assertEqual(str(run.day),'2026-04-22')
        self.assertGreater(len(run.state()['current']),len(before['current']))
        run.move_clock('previous_day',1)
        self.assertEqual({t['step'] for t in run.state()['current']},{t['step'] for t in before['current']})
    def test_answer_uses_actual_chain_and_does_not_complete_parallel_role(self):
        run=self.run_demo();task=next(t for t in run.state()['current'] if t['step']=='1/2a')
        run.answer(task['id'],0,{},'',True,0,task['checks'])
        state=run.state()
        self.assertIn('1/2a',[t['step'] for t in state['completed']])
        self.assertIn('1/6',[t['step'] for t in state['current']])
        self.assertIn('buh',[t['role'] for t in state['current']])
        with self.assertRaises(HTTPException):run.answer(task['id'],0,{},'',True,0,[])
    def test_later_answer_disappears_on_rewind_and_restores_on_forward(self):
        run=self.run_demo();run.move_clock('next_day',0)
        task=next(t for t in run.state()['current'] if t['step']=='1/2a')
        run.answer(task['id'],0,{},'',True,1,task['checks'])
        run.move_clock('previous_day',2);self.assertFalse(run.state()['completed'])
        run.move_clock('next_day',3);self.assertIn('1/2a',[t['step'] for t in run.state()['completed']])
    def test_keep_option_leaves_task_open_and_missing_documents_do_not_mutate(self):
        run=self.run_demo();first=next(t for t in run.state()['current'] if t['step']=='1/2a')
        run.answer(first['id'],0,{},'',True,0,first['checks'])
        invoice=next(t for t in run.state()['current'] if t['step']=='1/6')
        before=run.state()
        with self.assertRaises(HTTPException):run.answer(invoice['id'],0,{},'',False,1,[])
        after=run.state();after.pop('real_date');before.pop('real_date');self.assertEqual(after,before)
        run.answer(invoice['id'],0,{},'',True,1,invoice['checks'])
        review=next(t for t in run.state()['current'] if t['step']=='1/7')
        run.answer(review['id'],1,{},'Тестовые замечания',True,2,[])
        self.assertIn(review['id'],[t['id'] for t in run.state()['current']])
        self.assertNotIn('1/7',[t['step'] for t in run.state()['completed']])

    def test_changes_in_past_create_new_future_branch(self):
        run=self.run_demo();run.move_clock('next_day',0)
        first=next(t for t in run.state()['current'] if t['step']=='1/2a')
        run.answer(first['id'],0,{},'',True,1,[])
        run.move_clock('previous_day',2)
        run.update(None,{'needCustomerAdvance':False},3)
        run.move_clock('next_day',4)
        self.assertNotIn('1/2a',[t['step'] for t in run.state()['completed']])

    def test_restart_restores_session_and_reset_returns_initial_state(self):
        run=self.run_demo();run.move_clock('next_week',0)
        other=Simulator(self.manager.path)
        loaded=other.get(run.id,'admin')
        try:
            self.assertEqual(str(loaded.day),'2026-04-28')
            loaded.move_clock('reset',1)
            self.assertEqual(str(loaded.day),'2026-04-21');self.assertFalse(loaded.state()['completed'])
        finally:loaded.close()
    def test_unknown_fields_and_foreign_tasks_are_rejected(self):
        run=self.run_demo()
        with self.assertRaises(HTTPException):run.update(None,{'secret':'x'},0)
        with self.assertRaises(HTTPException):run.answer('production-task',0,{},'',True,0)
        with self.assertRaises(HTTPException):self.manager.get(run.id,'other-admin')
    def test_simulation_has_no_network_or_production_clock_mutation(self):
        actual=engine.datetime
        with patch('httpx.Client',side_effect=AssertionError('Network is forbidden')):
            run=self.run_demo();run.move_clock('next_week',0);run.state()
        self.assertIs(engine.datetime,actual);self.assertIs(engine.datetime,datetime)
    def test_concurrent_sessions_have_separate_clock_contexts(self):
        first=self.run_demo(day=date(2070,1,1));second=self.run_demo(day=date(2080,1,1))
        def check(run):
            for _ in range(15):
                with run.clock():self.assertEqual(engine_module().datetime.now().date(),run.day)
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(check,[first,second]))
        self.assertEqual(engine.datetime.now().date(),date.today())

class ConsoleApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.deal={'id':'real-id','name':'Проект CRM','stage':'SVERKA'}
        source=copy.deepcopy(self.deal)
        class ReadOnlyCRM:
            def list(self,kind):return [copy.deepcopy(source)]
            def get(self,kind,key):return copy.deepcopy(source) if key==source['id'] else {}
            def update(self,*args,**kwargs):raise AssertionError('Real CRM write forbidden')
            def create(self,*args,**kwargs):raise AssertionError('Real CRM write forbidden')
        app=FastAPI()
        @app.middleware('http')
        async def session(request:Request,next):
            request.state.user=request.headers.get('x-user','admin');request.state.agents=[] if request.headers.get('x-staff') else None
            return await next(request)
        self.sim=configure_flow_console(app,ReadOnlyCRM(),Path(self.tmp.name)/'runs.db')
        self.client=TestClient(app);self.client.__enter__();self.addCleanup(self.client.__exit__,None,None,None)
        self.addCleanup(lambda:[s.close() for s in self.sim.cache.values()])
    def test_admin_access_only_and_owner_scope(self):
        self.assertEqual(self.client.get('/flow-console',headers={'x-staff':'1'}).status_code,403)
        run=self.client.post('/api/flow-console/runs',json={'project':'demo:elite'}).json()
        self.assertEqual(self.client.get('/api/flow-console/runs/'+run['id'],headers={'x-user':'other'}).status_code,404)
    def test_real_project_is_copied_and_only_sandbox_changes(self):
        response=self.client.post('/api/flow-console/runs',json={'project':'real-id','date':'2026-04-21'})
        self.assertEqual(response.status_code,200,response.text);run=response.json()
        change=self.client.post('/api/flow-console/runs/'+run['id']+'/deal',json={'revision':0,'stage':'IZGOTOVLENIE','fields':{'productionDue':'2026-06-01'}})
        self.assertEqual(change.status_code,200,change.text)
        projects=self.client.get('/api/flow-console/catalog').json()['projects']
        self.assertEqual(next(p for p in projects if p['id']=='real-id')['stage'],'SVERKA')
        self.assertEqual(self.client.post('/api/flow-console/runs/'+run['id']+'/clock',json={'revision':0,'action':'next_day'}).status_code,409)
