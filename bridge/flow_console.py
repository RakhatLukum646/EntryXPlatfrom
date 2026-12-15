"""Admin console plus backwards-compatible isolated simulation endpoints."""
import copy
import json
from datetime import date as Date,timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID
from fastapi import HTTPException,Request
from fastapi.responses import FileResponse
from pydantic import BaseModel,ConfigDict,Field,model_validator
from flow_simulator import Simulator,engine_module

class CreateRun(BaseModel):
    model_config=ConfigDict(extra='forbid')
    project: str=Field(max_length=120)
    stage: str|None=Field(default=None,max_length=100)
    date: Date|None=None

class ClockCommand(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    action:Literal['previous_day','next_day','next_week','next_action','reset']

class TaskCommand(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    task_id:str=Field(max_length=120)
    option:int=Field(ge=0,le=100)
    fields:dict[str,str|bool]=Field(default_factory=dict,max_length=100)
    reason:str=Field(default='',max_length=2000)
    test_documents:bool=True
    checks:list[str]=Field(default_factory=list,max_length=100)
    @model_validator(mode='after')
    def bounded(self):
        if len(json.dumps(self.fields))>64000:raise ValueError('Слишком много данных')
        return self

class DealCommand(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=0)
    stage:str|None=Field(default=None,max_length=100)
    fields:dict[str,str|bool]=Field(default_factory=dict,max_length=100)
    @model_validator(mode='after')
    def bounded(self):
        if len(json.dumps(self.fields))>64000:raise ValueError('Слишком много данных')
        return self

DEMOS={'demo:elite':('ЖК Элит 1000','SVERKA'),'demo:atlant':('ЖК Атлант','IZGOTOVLENIE'),'demo:north':('ЖК Северный','PODGOTOVKA')}

def demo_deal(key,day):
    name,stage=DEMOS[key]
    future=lambda days:str(day+timedelta(days=days))
    return {'id':key,'name':name,'stage':stage,'factory':'Тестовый завод','doorsCount':'100','customerCompany':'Тестовый заказчик',
            'ourCompany':'Entryx','objectAddress':'Тестовый адрес','needCustomerAdvance':True,'customerAdvancePaid':False,'needFactoryAdvance':True,
            'factoryReadyDate':future(22),'productionDue':future(22),'readyDate':future(22),'borderDate':future(27),'paymentDue':future(45),'contractPaymentDue':future(45),'paymentDays':'15',
            'orderNumber':'TEST-1000','ourContractNumber':'TEST-1','customerAdvanceSum':'100000','factoryAdvanceDue':future(3),
            'biGroup':False,'techDoors':False,'moneyReady':False}

def configure_flow_console(app,crm,path,engine=None,lock=None):
    simulator=Simulator(path)
    def admin(request):
        if not getattr(request.state,'user',None) or getattr(request.state,'agents',[]) is not None:
            raise HTTPException(403,'Пульт этапов доступен администратору')
        return request.state.user
    if engine is not None:
        from flow_live import configure_live_flow
        configure_live_flow(app,crm,engine,lock,admin)
    @app.get('/flow-console',include_in_schema=False)
    @app.get('/flow-console.js',include_in_schema=False)
    @app.get('/flow-console.css',include_in_schema=False)
    def page(request:Request):
        admin(request);name='flow-console.html' if request.url.path=='/flow-console' else request.url.path[1:]
        return FileResponse(Path(__file__).with_name('static')/name,headers={'Cache-Control':'no-store'})
    @app.get('/api/flow-console/catalog')
    def catalog(request:Request):
        owner=admin(request);module=engine_module()
        projects=[{'id':key,'name':value[0],'stage':value[1],'demo':True} for key,value in DEMOS.items()]
        warning=None
        try:
            projects+=[{'id':d['id'],'name':d.get('name') or d['id'],'stage':d['stage'],'demo':False} for d in crm.list('opportunities') if d.get('stage') in module.STAGES]
        except Exception:warning='CRM сейчас недоступна. Демонстрационные проекты работают.'
        from service_transport import database
        with database(simulator.path) as db:
            runs=[{'id':r[0],'name':json.loads(r[1]).get('name'),'date':r[2]} for r in db.execute('SELECT id,initial,day FROM console_run WHERE owner=? ORDER BY updated DESC LIMIT 30',[owner])]
        return {'projects':projects,'runs':runs,'warning':warning,'phases':module.PROCESS['phases'],
                'stages':[{'key':k,'label':v['label']} for k,v in module.STAGES.items()],
                'flags':module.PROCESS['flags'],'fields':module.PROCESS['fields']}
    @app.post('/api/flow-console/runs')
    def create(value:CreateRun,request:Request):
        owner=admin(request);module=engine_module();day=value.date or (Date(2026,4,21) if value.project in DEMOS else Date.today())
        if not 2020<=day.year<=2100:raise HTTPException(422,'Выберите дату с 2020 по 2100 год')
        if value.project in DEMOS:deal=demo_deal(value.project,day)
        else:
            try:deal=crm.get('opportunities',value.project)
            except Exception:raise HTTPException(503,'Не удалось прочитать сделку CRM. Можно выбрать демонстрационный объект.') from None
            if not deal:raise HTTPException(404,'Проект CRM не найден')
            deal={key:copy.deepcopy(v) for key,v in deal.items() if key in {'id',*module.DEAL_KEYS}}
        if value.stage:deal['stage']=value.stage
        session=simulator.create(owner,deal,day)
        with session.lock:return session.state()
    @app.get('/api/flow-console/runs/{identifier}')
    def state(identifier:UUID,request:Request):
        session=simulator.get(str(identifier),admin(request))
        with session.lock:return session.state()
    @app.post('/api/flow-console/runs/{identifier}/clock')
    def clock(identifier:UUID,value:ClockCommand,request:Request):
        session=simulator.get(str(identifier),admin(request))
        with session.lock:session.move_clock(value.action,value.revision);return session.state()
    @app.post('/api/flow-console/runs/{identifier}/answer')
    def answer(identifier:UUID,value:TaskCommand,request:Request):
        session=simulator.get(str(identifier),admin(request))
        with session.lock:session.answer(value.task_id,value.option,value.fields,value.reason,value.test_documents,value.revision,value.checks);return session.state()
    @app.post('/api/flow-console/runs/{identifier}/deal')
    def update(identifier:UUID,value:DealCommand,request:Request):
        session=simulator.get(str(identifier),admin(request))
        with session.lock:session.update(value.stage,value.fields,value.revision);return session.state()
    return simulator
