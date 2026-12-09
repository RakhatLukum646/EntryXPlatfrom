"""An isolated copy of the real process engine with a per-request virtual clock.
The production Engine module, CRM, integrations and files are never mutated.
"""
import copy
import importlib.util
import json
import sqlite3
import sys
import threading
import zlib
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date,datetime,time,timedelta,timezone
from functools import lru_cache
from pathlib import Path
from uuid import uuid4
from fastapi import HTTPException
from service_transport import database

CLOCK=ContextVar('entryx_simulation_clock',default=None)
TZ=timezone(timedelta(hours=5))

class SimDatetime(datetime):
    @classmethod
    def now(cls,tz=None):
        value=CLOCK.get()
        if value is None:return datetime.now(tz)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)

class SimDate(date):
    @classmethod
    def today(cls):return (CLOCK.get() or datetime.now(TZ)).date()

@lru_cache(maxsize=1)
def engine_module():
    spec=importlib.util.spec_from_file_location('_entryx_sandbox_engine',Path(__file__).with_name('engine.py'))
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    module.datetime,module.date=SimDatetime,SimDate
    return module

class SandboxCRM:
    def __init__(self,deal):self.data={'opportunities':{deal['id']:copy.deepcopy(deal)},'tasks':{},'workspaceMembers':{}}
    def list(self,kind):return copy.deepcopy(list(self.data.get(kind,{}).values()))
    def get(self,kind,key):return copy.deepcopy(self.data.get(kind,{}).get(key,{}))
    def create(self,kind,value):
        row={**copy.deepcopy(value),'id':'sim-'+str(uuid4())};self.data.setdefault(kind,{})[row['id']]=row;return copy.deepcopy(row)
    def update(self,kind,key,value):self.data[kind][key].update(copy.deepcopy(value));return self.get(kind,key)
    def open_tasks(self):return [t for t in self.list('tasks') if t.get('status')!='DONE']
    def attach(self,*args,**kwargs):raise RuntimeError('Sandbox cannot attach to a real CRM')

PHASES=None

@lru_cache(maxsize=1)
def sandbox_classes():
    module=engine_module()
    class SimStore(module.Store):
        def __init__(self,session):
            super().__init__(Path(':memory:'));self.session=session
            self.db.execute('CREATE TABLE IF NOT EXISTS console_event(id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT,kind TEXT,stage TEXT,step TEXT,text TEXT)')
            self.db.commit()
        def log(self,deal_id,kind,text):
            super().log(deal_id,kind,text)
            stage=self.session.deal().get('stage') or ''
            self.db.execute('INSERT INTO console_event(at,kind,stage,step,text) VALUES(?,?,?,?,?)',
                [SimDatetime.now(TZ).isoformat(),kind,stage,self.session.action_step,text])
            self.db.commit()
    class SimEngine(module.Engine):
        def _create_task(self,deal,stage,wave,step,draft,extra=''):
            previous=self.store.session.action_step;self.store.session.action_step=step.get('id','')
            try:return super()._create_task(deal,stage,wave,step,draft,extra)
            finally:self.store.session.action_step=previous
        def create_tasks(self,deal,stage,wave,steps):
            for step in steps:self._create_task(deal,stage,wave,step,module.Agents._template(step,deal))
        def save_files(self,deal_id,task_id,kind,files,role,*args,**kwargs):
            saved=[]
            for file in files:
                identifier=str(uuid4());name=file[0]
                self.store.add_doc(identifier,deal_id,task_id,kind,name,0,role)
                self.store.log(deal_id,'document','Тестовый документ: '+module.DOC_TYPES.get(kind,kind))
                saved.append(self.store.doc(identifier))
            return saved
        def stamp_signed(self,deal_id,task_id,step,role,*args,**kwargs):
            self.store.log(deal_id,'simulation','Подпись смоделирована; юридическая подпись не создаётся')
            return []
        def doc_path(self,*args,**kwargs):return None
        def send_comments(self,*args,**kwargs):
            self.store.log(self.crm.list('opportunities')[0]['id'],'simulation','Письмо смоделировано, отправки нет')
            return 'Письмо смоделировано'
        def _to_crm(self,*args,**kwargs):raise RuntimeError('Sandbox has no CRM attachment transport')
    return SimStore,SimEngine

class Simulation:
    def __init__(self,manager,identifier,owner,initial,day,revision=0):
        self.manager,self.id,self.owner=manager,identifier,owner
        self.initial=copy.deepcopy(initial);self.day=day;self.revision=revision;self.lock=threading.RLock();self.action_step=''
        self.crm=SandboxCRM(initial);Store,Engine=sandbox_classes();self.store=Store(self);self.engine=Engine(self.crm,None,self.store)
        # Explicit local stand-ins: no network clients, real mailers, PТО or signatures.
        session=self
        class Mail:
            def send(self,*args,**kwargs):session.store.log(session.deal()['id'],'simulation','Письмо смоделировано, отправки нет')
        class Registry:
            def add(self,*args,**kwargs):session.store.log(session.deal()['id'],'simulation','Запись реестра смоделирована');return '#simulation'
        self.engine.mailer=Mail();self.engine.registry=Registry()
    def close(self):self.store.db.close();self.engine.draft_pool.shutdown(wait=False,cancel_futures=True)
    def deal(self):return self.crm.list('opportunities')[0]
    @contextmanager
    def clock(self):
        token=CLOCK.set(datetime.combine(self.day,time(10,0),TZ))
        try:yield
        finally:CLOCK.reset(token)
    def poll(self):
        with self.clock():
            self.engine.on_deal(self.deal())
            if fields:=self.engine.crm_fields(self.deal()['id'],self.deal()):self.crm.update('opportunities',self.deal()['id'],fields)
    def pack(self):return zlib.compress(self.store.db.serialize()),json.dumps(self.crm.data,ensure_ascii=False)
    def unpack(self,blob,data):self.store.db.deserialize(zlib.decompress(blob));self.crm.data=json.loads(data)
    def checkpoint(self,branch=False):
        blob,data=self.pack()
        with database(self.manager.path) as db:
            if branch:db.execute('DELETE FROM console_snapshot WHERE run_id=? AND day>?',[self.id,str(self.day)])
            db.execute('INSERT INTO console_snapshot(run_id,day,blob,data) VALUES(?,?,?,?)',[self.id,str(self.day),blob,data])
            db.execute('UPDATE console_run SET day=?,revision=?,updated=? WHERE id=?',[str(self.day),self.revision,datetime.now(timezone.utc).isoformat(),self.id])
    def check(self,revision):
        if revision!=self.revision:raise HTTPException(409,'Пульт уже изменился. Обновите страницу.')
    def next_date(self):
        module=engine_module();deal=self.deal();dates=[]
        with self.clock():
            for (identifier,) in self.store.db.execute('SELECT id FROM task WHERE done=0'):
                step=module.step_of(self.store.task_row(identifier)) or {}
                if value:=self.engine.available_on(step,deal):dates.append(value)
                task=self.crm.get('tasks',identifier)
                if task.get('dueAt'):dates.append(datetime.fromisoformat(task['dueAt'].replace('Z','+00:00')).astimezone(TZ).date())
            if value:=self.engine.leave_date(deal,deal['stage']):dates.append(value)
        return min((d for d in dates if d>self.day),default=None)
    def move_clock(self,action,revision):
        self.check(revision)
        if action=='reset':
            with database(self.manager.path) as db:
                original=db.execute('SELECT day,blob,data FROM console_snapshot WHERE run_id=? ORDER BY id LIMIT 1',[self.id]).fetchone()
                db.execute('DELETE FROM console_snapshot WHERE run_id=? AND id<>(SELECT min(id) FROM console_snapshot WHERE run_id=?)',[self.id,self.id])
            self.unpack(original[1],original[2]);self.day=date.fromisoformat(original[0]);self.revision+=1;self.checkpoint();return
        target=self.next_date() if action=='next_action' else self.day+timedelta(days={'previous_day':-1,'next_day':1,'next_week':7}[action])
        if target is None:raise HTTPException(409,'Дальше нужно действие сотрудника. Подтвердите задачу на экране.')
        start=date.fromisoformat(self.initial['_simulation_start'])
        if target<start or target>start+timedelta(days=730):raise HTTPException(422,'Дата должна быть в пределах двух лет от начала симуляции')
        with database(self.manager.path) as db:
            snapshot=db.execute('SELECT day,blob,data FROM console_snapshot WHERE run_id=? AND day<=? ORDER BY day DESC,id DESC LIMIT 1',[self.id,str(target)]).fetchone()
        self.unpack(snapshot[1],snapshot[2]);self.day=date.fromisoformat(snapshot[0])
        while self.day<target:self.day+=timedelta(days=1);self.poll()
        self.revision+=1;self.checkpoint()
    def answer(self,task_id,option,fields,reason,test_documents,revision,checks=None):
        self.check(revision);module=engine_module();row=self.store.task_row(task_id)
        if not row:raise HTTPException(404,'Задача не найдена в этой симуляции')
        step=module.step_of(row) or {};opts=module.options_of(step)
        if not 0<=option<len(opts):raise HTTPException(422,'Нет такого варианта ответа')
        if set(fields)-{f['key'] for f in step.get('fields',[])}:raise HTTPException(422,'Неизвестные поля задачи')
        before=self.pack();self.action_step=step.get('id','')
        try:
            with self.clock():
                opt=opts[option]
                if test_documents:
                    for kind in opt.get('requires') or []:
                        if not self.store.docs(row[1],kind):self.engine.save_files(row[1],task_id,kind,[('Тестовый документ.pdf',b'')],row[4])
                kinds=module.upload_kinds(opt);suffix=(opt.get('file_types') or ['pdf'])[0]
                files=[('Тестовый документ.'+suffix,b'',kind) for kind in kinds] if test_documents else []
                result=self.engine.answer(task_id,option,checks=checks or [],fields=fields,files=files,reason=reason)
                if not result.get('kept'):self.engine.on_task_done(task_id)
                self.poll()
        except Exception as error:
            self.unpack(*before)
            if isinstance(error,(ValueError,RuntimeError)):raise HTTPException(422,str(error)) from None
            raise
        finally:self.action_step=''
        self.revision+=1;self.checkpoint(branch=True)
    def update(self,stage,fields,revision):
        self.check(revision);module=engine_module()
        if stage and stage not in module.STAGES:raise HTTPException(422,'Неизвестный этап')
        if set(fields)-set(module.PROCESS['fields'])-set(module.PROCESS['flags']):raise HTTPException(422,'Неизвестные поля сделки')
        if any(key in module.PROCESS['flags'] and not isinstance(value,bool) for key,value in fields.items()):
            raise HTTPException(422,'Условия-флаги принимают только да/нет')
        before=self.pack()
        try:
            with self.clock():
                self.crm.update('opportunities',self.deal()['id'],{**fields,**({'stage':stage} if stage else {})})
                self.store.log(self.deal()['id'],'settings','Изменены условия тестовой сделки'+(' · выбран этап' if stage else ''))
                self.poll()
        except Exception:
            self.unpack(*before);raise
        self.revision+=1;self.checkpoint(branch=True)
    def state(self):
        module=engine_module();deal=self.deal();tasks=[];done=[];planned=[]
        with self.clock():
            for (identifier,status) in self.store.db.execute('SELECT id,done FROM task ORDER BY rowid').fetchall():
                row=self.store.task_row(identifier);step=module.step_of(row) or {};role=module.PROCESS['roles'].get(row[4],{})
                task=self.crm.get('tasks',identifier);available=self.engine.available(step,deal)
                value=self.engine.available_on(step,deal)
                data={'id':identifier,'step':step.get('id',''),'role':row[4],'person':role.get('person',row[4]),'role_name':role.get('name',''),
                      'title':step.get('title') or step.get('task') or task.get('title',''),'body':module.fill(step.get('ask') or step.get('task') or '',deal) or '',
                      'stage':row[2],'stage_label':module.STAGES.get(row[2],{}).get('label',row[2]),'due':task.get('dueAt'),
                      'available_on':str(value) if value else None,'available':available,'blocking':bool(row[6]),
                      'checks':module.checks_of(step,deal),
                      'fields':[{**f,'value':deal.get(f['key']) if deal.get(f['key']) is not None else ''} for f in step.get('fields',[])],
                      'options':[{'label':o.get('label','Подтвердить'),'reason':bool(o.get('reason')),'files':module.upload_kinds(o)} for o in module.options_of(step)]}
                if status==1:done.append(data)
                elif status==0:(tasks if available else planned).append(data)
            current_steps={t['step'] for t in tasks+planned+done}
            future=[];seen=set();stage=deal['stage']
            while stage and stage not in seen:
                seen.add(stage);definition=module.STAGES[stage]
                if self.engine.needed(deal,definition):
                    for wave in definition.get('waves',[]):
                        batch=[]
                        for root in wave:
                            for step in module.process_steps(root):
                                if step.get('id') in current_steps or not self.engine.needed(deal,step):continue
                                role=module.PROCESS['roles'][step['role']];value=self.engine.available_on(step,deal)
                                batch.append({'step':step.get('id',''),'person':role['person'],'role':step['role'],'title':step.get('title') or step.get('task'),
                                  'stage':stage,'stage_label':definition['label'],'available_on':str(value) if value else None})
                        if batch:future.append({'stage_label':definition['label'],'tasks':batch})
                stage=definition.get('next')
            next_date=self.next_date()
        events=[{'id':r[0],'at':r[1],'kind':r[2],'stage':r[3],'stage_label':module.STAGES.get(r[3],{}).get('label',r[3]),
                 'phase':next((p['name'] for p in module.PROCESS['phases'] if r[3] in p['stages']),''),'step':r[4],'text':r[5]}
                for r in self.store.db.execute('SELECT id,at,kind,stage,step,text FROM console_event ORDER BY id DESC LIMIT 100')]
        return {'id':self.id,'revision':self.revision,'project':{'id':deal['id'],'name':deal.get('name'),'stage':deal['stage'],'stage_label':module.STAGES[deal['stage']]['label']},
                'date':str(self.day),'start_date':deal['_simulation_start'],'real_date':datetime.now(timezone(timedelta(hours=6))).isoformat(),
                'current':tasks,'planned':planned,'completed':done[-12:],'future':future,'events':events,'next_date':str(next_date) if next_date else None,
                'held':self.store.deal(deal['id'])[2],'fields':{k:deal.get(k) for k in [*module.PROCESS['fields'],*module.PROCESS['flags']]}}

class Simulator:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True);self.lock=threading.RLock();self.cache={}
        with database(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS console_run(id TEXT PRIMARY KEY,owner TEXT,initial TEXT,day TEXT,revision INTEGER,updated TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS console_snapshot(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,day TEXT,blob BLOB,data TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS console_snap_run_day ON console_snapshot(run_id,day,id)')
    def create(self,owner,deal,day):
        with self.lock:
            module=engine_module();deal=copy.deepcopy(deal)
            if deal.get('stage') not in module.STAGES:raise HTTPException(422,'В этой сделке нет этапа процесса')
            deal['_simulation_start']=str(day);identifier=str(uuid4());session=Simulation(self,identifier,owner,deal,day)
            with database(self.path) as db:
                count=db.execute('SELECT count(*) FROM console_run WHERE owner=?',[owner]).fetchone()[0]
                if count>=30:session.close();raise HTTPException(409,'Достигнут лимит 30 симуляций; продолжите существующую')
                db.execute('INSERT INTO console_run VALUES(?,?,?,?,?,?)',[identifier,owner,json.dumps(deal,ensure_ascii=False),str(day),0,datetime.now(timezone.utc).isoformat()])
            with session.clock():session.store.log(deal['id'],'created','Создана тестовая копия проекта. Рабочие данные не изменяются')
            session.poll();session.checkpoint();self.cache[identifier]=session;return session
    def get(self,identifier,owner):
        with self.lock:
            with database(self.path) as db:
                row=db.execute('SELECT owner,initial,day,revision FROM console_run WHERE id=?',[str(identifier)]).fetchone()
                if not row or row[0]!=owner:raise HTTPException(404,'Симуляция не найдена')
                if identifier not in self.cache:
                    session=Simulation(self,str(identifier),owner,json.loads(row[1]),date.fromisoformat(row[2]),row[3])
                    snapshot=db.execute('SELECT blob,data FROM console_snapshot WHERE run_id=? ORDER BY id DESC LIMIT 1',[str(identifier)]).fetchone()
                    session.unpack(*snapshot);self.cache[identifier]=session
            return self.cache[identifier]
