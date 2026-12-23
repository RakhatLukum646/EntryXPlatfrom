"""Service contracts, warranties, SLA snapshots and retention receipts owned by EntryX."""
import calendar
import csv
import io
import json
import sqlite3
from contextlib import contextmanager
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID,uuid4,uuid5,NAMESPACE_URL
from fastapi import HTTPException,Request,UploadFile,File
from fastapi.responses import FileResponse,Response
from pydantic import BaseModel,Field,model_validator

TZ=timezone(timedelta(hours=5))
def today():return datetime.now(TZ).date()
def instant():return datetime.now(timezone.utc).isoformat()
def as_day(value):
    try:return date.fromisoformat(str(value)[:10])
    except (ValueError,TypeError):return None
def add_days(start,days,kind):
    if kind=='calendar':return start+timedelta(days=days)
    # Contract explicitly selects workdays. Kazakhstan statutory days are shared with the flow.
    from business_calendar import add_bank_days
    return add_bank_days(start,days)

class WarrantyProduct(BaseModel):
    model: str = Field(min_length=1, max_length=160)
    type: str = Field(default='', max_length=120)
    quantity: int = Field(gt=0, le=1000000)


class ServiceObject(BaseModel):
    doors: list[WarrantyProduct] = Field(default_factory=list, max_length=200)
    locks: list[WarrantyProduct] = Field(default_factory=list, max_length=200)
    id:UUID=Field(default_factory=uuid4)
    version:int=Field(default=0,ge=0)
    name:str=Field(min_length=1,max_length=180)
    builder:str=Field(default='',max_length=180)
    address:str=Field(default='',max_length=400)
    factory:str=Field(default='',max_length=180)
    brigade:str=Field(default='',max_length=180)
    contract_number:str=Field(default='',max_length=180)
    core_deal_id:UUID|None=None
    handover_date:date|None=None
    warranty_start:date|None=None
    warranty_end:date|None=None
    warranty_terms:str=Field(default='',max_length=5000)
    sla_days:int|None=Field(default=None,ge=1,le=3650)
    sla_calendar:Literal['calendar','business']='calendar'
    sla_basis:Literal['received','accepted']='received'
    retention_amount:Decimal=Field(default=Decimal('0'),ge=0,max_digits=16,decimal_places=2)
    retention_due:date|None=None
    retention_conditions:str=Field(default='',max_length=3000)
    retention_owner:str=Field(default='',max_length=160)
    currency:Literal['KZT','RUB','USD','EUR']='KZT'
    @model_validator(mode='after')
    def chronology(self):
        if not self.name.strip():raise ValueError('Укажите название ЖК')
        if self.warranty_start and self.warranty_end and self.warranty_end<self.warranty_start:
            raise ValueError('Гарантия не может закончиться раньше начала')
        if self.retention_amount and not self.retention_due:
            raise ValueError('Укажите договорный срок возврата удержания')
        return self

class Receipt(BaseModel):
    id:UUID=Field(default_factory=uuid4)
    amount:Decimal=Field(gt=0,max_digits=16,decimal_places=2)
    paid_at:date
    reference:str=Field(min_length=1,max_length=300)

class Intake(BaseModel):
    id:UUID=Field(default_factory=uuid4)
    object_id:UUID
    problem:str=Field(min_length=1,max_length=4000)
    defect:str=Field(default='',max_length=240)
    source:Literal['manual','phone','email','whatsapp','aula']='manual'
    address:str=Field(default='',max_length=400)
    resident_name:str=Field(default='',max_length=180)
    resident_contact:str=Field(default='',max_length=180)
    type:Literal['warranty','paid']='warranty'
    urgency:Literal['normal','urgent']='normal'
    received_at:datetime|None=None

class RequestTerms(BaseModel):
    version:int=Field(ge=0)
    object_id:UUID|None=None
    defect:str=Field(default='',max_length=240)
    billing:Literal['unreviewed','warranty','paid','exception']='unreviewed'
    reason:str=Field(default='',max_length=2000)
    due_date:date|None=None

class ServiceBusiness:
    def __init__(self,path):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS service_objects(id TEXT PRIMARY KEY,version INTEGER NOT NULL,body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS service_request_terms(id TEXT PRIMARY KEY,version INTEGER NOT NULL,body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS service_business_history(id TEXT PRIMARY KEY,entity_id TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS service_retention_receipts(id TEXT PRIMARY KEY,object_id TEXT NOT NULL,amount TEXT NOT NULL,paid_at TEXT NOT NULL,reference TEXT NOT NULL,actor TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS service_contract_files(id TEXT PRIMARY KEY,object_id TEXT NOT NULL,name TEXT NOT NULL,path TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL)')
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=20)
        db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()
    def audit(self,db,entity_id,actor,body):
        db.execute('INSERT INTO service_business_history VALUES(?,?,?,?,?)',(str(uuid4()),str(entity_id),actor,instant(),json.dumps(body,ensure_ascii=False)))
    def object(self,identifier):
        with self.connect() as db:
            row=db.execute('SELECT body FROM service_objects WHERE id=?',(str(identifier),)).fetchone()
            if not row:return None
            obj=json.loads(row['body'])
            receipts=[dict(r) for r in db.execute('SELECT * FROM service_retention_receipts WHERE object_id=? ORDER BY paid_at,id',(str(identifier),))]
            received=sum((Decimal(r['amount']) for r in receipts),Decimal(0))
            start,end=as_day(obj.get('warranty_start')),as_day(obj.get('warranty_end'))
            state='unknown' if not start or not end else 'future' if today()<start else 'expired' if today()>end else 'active'
            return {**obj,'warranty_status':state,'warranty_days_left':(end-today()).days if end else None,
                    'retention_received':str(received),'retention_remaining':str(Decimal(obj['retention_amount'])-received),
                    'retention_overdue':bool(obj.get('retention_due') and as_day(obj['retention_due'])<today() and received<Decimal(obj['retention_amount'])),
                    'receipts':receipts,'documents':[dict(r) for r in db.execute('SELECT id,name,actor,at FROM service_contract_files WHERE object_id=?',(str(identifier),))]}
    def objects(self):
        with self.connect() as db:ids=[r['id'] for r in db.execute('SELECT id FROM service_objects ORDER BY id')]
        return [self.object(i) for i in ids]
    def save_object(self,value,actor):
        data=value.model_dump(mode='json')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous=db.execute('SELECT * FROM service_objects WHERE id=?',(data['id'],)).fetchone()
            if previous:
                for key in ('doors','locks'):
                    if key not in value.model_fields_set:
                        data[key]=json.loads(previous['body']).get(key,[])
            if (previous['version'] if previous else 0)!=value.version:raise HTTPException(409,'Карточка ЖК изменилась. Обновите её.')
            if data.get('core_deal_id') and db.execute("SELECT 1 FROM service_objects WHERE id<>? AND json_extract(body,'$.core_deal_id')=?",(data['id'],data['core_deal_id'])).fetchone():
                raise HTTPException(409,'Эта сделка уже связана с сервисным объектом')
            received=sum((Decimal(r[0]) for r in db.execute('SELECT amount FROM service_retention_receipts WHERE object_id=?',(data['id'],))),Decimal(0))
            if value.retention_amount<received:raise HTTPException(409,'Удержание не может быть меньше уже возвращённой суммы')
            data.update(version=value.version+1,updated_at=instant())
            db.execute('INSERT INTO service_objects VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,body=excluded.body',(data['id'],data['version'],json.dumps(data,ensure_ascii=False)))
            self.audit(db,data['id'],actor,{'before':json.loads(previous['body']) if previous else None,'after':data})
        return self.object(data['id'])
    def receipt(self,object_id,value,actor):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT body FROM service_objects WHERE id=?',(str(object_id),)).fetchone()
            if not row:raise HTTPException(404,'ЖК не найден')
            previous=db.execute('SELECT * FROM service_retention_receipts WHERE id=?',(str(value.id),)).fetchone()
            if previous:
                if (previous['object_id'],Decimal(previous['amount']),previous['paid_at'],previous['reference'])!=(str(object_id),value.amount,str(value.paid_at),value.reference):
                    raise HTTPException(409,'Идентификатор возврата уже использован')
                return self.object(object_id)
            received=sum((Decimal(r[0]) for r in db.execute('SELECT amount FROM service_retention_receipts WHERE object_id=?',(str(object_id),))),Decimal(0))
            if received+value.amount>Decimal(json.loads(row['body'])['retention_amount']):raise HTTPException(422,'Возврат превышает остаток удержания')
            if value.paid_at>today():raise HTTPException(422,'Факт возврата не может быть в будущем')
            db.execute('INSERT INTO service_retention_receipts VALUES(?,?,?,?,?,?)',(str(value.id),str(object_id),str(value.amount),str(value.paid_at),value.reference,actor))
            self.audit(db,object_id,actor,{'retention_receipt':value.model_dump(mode='json')})
        return self.object(object_id)
    def terms(self,request_id):
        with self.connect() as db:
            row=db.execute('SELECT body FROM service_request_terms WHERE id=?',(str(request_id),)).fetchone()
            return json.loads(row['body']) if row else None
    def snapshot(self,row,visit=None):
        return self.snapshots([(row,visit)])[0]
    def snapshots(self,pairs):
        """Terms for a page of (row, visit) pairs: one connection, a write only for changed terms."""
        objects={}
        with self.connect() as db:
            known={r['id'] for r in db.execute('SELECT id FROM service_objects')}
            def find(identifier):
                key=str(identifier)
                if key not in objects:objects[key]=self.object(key) if key in known else None
                return objects[key]
            def terms(row,visit):
                stored=db.execute('SELECT body FROM service_request_terms WHERE id=?',(str(row['id']),)).fetchall()
                stored=stored[0]['body'] if stored else None
                meta=json.loads(stored) if stored else None
                obj=find((meta or {}).get('object_id') or row.get('complex_id'))
                if not meta:
                    meta={'id':str(row['id']),'version':0,'object_id':obj['id'] if obj else None,'defect':row.get('defect') or '', 'billing':'unreviewed','due_date':None,
                      'source':row.get('source') or 'doorapp','received_at':row.get('received_at') or row.get('created_at'),
                      'sla_snapshot':{k:obj[k] for k in ('sla_days','sla_calendar','sla_basis')} if obj else {}}
                if not meta.get('due_date'):
                    sla=meta.get('sla_snapshot') or {}
                    base=(visit or {}).get('accepted_at') if sla.get('sla_basis')=='accepted' else meta['received_at']
                    if sla.get('sla_days') and (start:=as_day(base)):
                        meta['due_date']=str(add_days(start,int(sla['sla_days']),sla.get('sla_calendar','calendar')))
                if row.get('status')=='closed' and not meta.get('completed_at'):
                    meta['completed_at']=(visit or {}).get('reviewed_at') or row.get('closed_at') or instant()
                    meta['completed_on_time']=as_day(meta['completed_at'])<=as_day(meta['due_date']) if meta.get('due_date') else None
                body=json.dumps(meta,ensure_ascii=False)
                return meta,obj,body if body!=stored else None
            found=[terms(row,visit) for row,visit in pairs]
            changed=[i for i,item in enumerate(found) if item[2] is not None]
            if changed:
                db.execute('BEGIN IMMEDIATE')
                for i in changed:
                    # Re-read under the write lock so a concurrent save_terms is not overwritten.
                    found[i]=meta,obj,body=terms(*pairs[i])
                    if body is not None:
                        db.execute('INSERT INTO service_request_terms VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body',
                                   (str(pairs[i][0]['id']),meta['version'],body))
        result=[]
        for (row,_),(meta,obj,_body) in zip(pairs,found):
            due=as_day(meta.get('due_date'))
            result.append({**meta,'overdue':bool(due and due<today() and row.get('status') not in {'closed','cancelled'}),
                           'days_left':(due-today()).days if due else None,'object':obj})
        return result
    def save_terms(self,row,value,actor,visit=None):
        current=self.snapshot(row,visit)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            saved=db.execute('SELECT version FROM service_request_terms WHERE id=?',(str(row['id']),)).fetchone()
            if saved['version']!=value.version:raise HTTPException(409,'Условия заявки изменились. Обновите карточку.')
            obj=self.object(value.object_id) if value.object_id else None
            if value.object_id and not obj:raise HTTPException(404,'ЖК не найден')
            if value.billing=='exception' and not value.reason.strip():raise HTTPException(422,'Укажите причину бесплатного выезда вне гарантии')
            if value.due_date and str(value.due_date)!=current.get('due_date') and not value.reason.strip():raise HTTPException(422,'Укажите причину изменения срока')
            data={k:v for k,v in current.items() if k not in {'object','overdue','days_left'}}
            if data.get('object_id')!=str(value.object_id or ''):
                data['sla_snapshot']={k:obj[k] for k in ('sla_days','sla_calendar','sla_basis')} if obj else {}
            data.update(object_id=str(value.object_id) if value.object_id else None,defect=value.defect,billing=value.billing,
                        billing_reason=value.reason,billing_approved_by=actor,version=value.version+1)
            if value.due_date:data['due_date']=str(value.due_date)
            db.execute('UPDATE service_request_terms SET version=?,body=? WHERE id=?',(data['version'],json.dumps(data,ensure_ascii=False),str(row['id'])))
            self.audit(db,row['id'],actor,{'before':current,'after':data})
        return self.snapshot(row,visit)
    def dispatch_check(self,row,visit=None):
        meta=self.snapshot(row,visit)
        obj=meta['object']
        if row.get('type')=='warranty' and obj and obj['warranty_status']!='active' and meta.get('billing') not in {'paid','exception'}:
            raise HTTPException(409,'Гарантия не подтверждена или закончилась. Согласуйте платный выезд либо бесплатное исключение с причиной.')
    def alerts(self):
        out=[]
        for obj in self.objects():
            if obj['retention_remaining']!='0' and Decimal(obj['retention_remaining'])>0 and obj.get('retention_due') and as_day(obj['retention_due'])<=today()+timedelta(days=7):
                out.append({'object_id':obj['id'],'kind':'retention','owner':obj['retention_owner'],'text':f"{obj['name']}: возврат удержания {obj['retention_remaining']} {obj['currency']} до {obj['retention_due']}"})
            if obj['warranty_days_left'] is not None and 0<=obj['warranty_days_left']<=30:
                out.append({'object_id':obj['id'],'kind':'warranty','text':f"{obj['name']}: гарантия заканчивается {obj['warranty_end']}"})
        return out

    def sync_core(self,deals):
        created=0
        for deal in deals:
            # Payment or delivery alone is not installation handover.
            if not (handed:=as_day(deal.get('serviceHandoverDate'))) or handed>today():continue
            identifier=uuid5(NAMESPACE_URL,'entryx-handover:'+deal['id'])
            if self.object(identifier) or any(o.get('core_deal_id')==deal['id'] for o in self.objects()):continue
            values=dict(address=deal.get('objectAddress') or '',factory=deal.get('factory') or '',
                        brigade=deal.get('brigadeName') or '',contract_number=deal.get('customerContractNumber') or '')
            if hasattr(self,'installation_terms'):
                values.update(self.installation_terms(deal['id']))
            self.save_object(ServiceObject(id=identifier,name=deal.get('name') or 'Объект',core_deal_id=UUID(deal['id']),
                **values,handover_date=handed),'core-handover')
            created+=1
        return created

def configure_service_business(router,client,workflow,access,writable,path,crm=None):
    business=ServiceBusiness(path)
    def all_requests():
        rows=[]
        for page in range(2000):
            batch=client.call('GET','requests',params={'select':'*,complex:complexes(name,address,city),apartment:apartments(number)','order':'created_at.desc,id.desc','limit':'500','offset':str(page*500)})
            rows.extend(batch)
            if len(batch)<500:return rows
        raise HTTPException(422,'Сузьте период отчёта')
    def analytics(start=None,end=None,object_id=None,factory=None,defect=None,worker=None,brigade=None):
        result=[]
        for row in all_requests():
            value=row.get('received_at') or row.get('created_at')
            try:
                stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
                received=stamp.astimezone(TZ).date() if stamp.tzinfo else stamp.date()
            except (ValueError,TypeError):received=as_day(value)
            if (start or end) and (received is None or (start and received<start) or (end and received>end)):continue
            visit=workflow.get(row['id']) or {}
            meta=business.snapshot(row,visit)
            obj=meta['object'] or {}
            item={**row,'contract':meta,'visit':visit,'object_name':obj.get('name') or (row.get('complex') or {}).get('name') or '',
                  'factory_name':obj.get('factory',''),'brigade_name':obj.get('brigade',''),'defect_name':meta.get('defect') or visit.get('defect',''),'worker_name':visit.get('assignee_name',''),
                  'received_date':str(received) if received else None}
            if any(value and str(actual)!=str(value) for actual,value in [(meta.get('object_id'),object_id),(item['factory_name'],factory),(item['defect_name'],defect),(item['worker_name'],worker),(item['brigade_name'],brigade)]):continue
            result.append(item)
        groups={name:{} for name in ['factory_name','defect_name','worker_name','brigade_name','work_type','object_name']}
        for row in result:
            for dimension,buckets in groups.items():
                name=str(row.get(dimension) or '').strip() or 'Не указано'
                bucket=buckets.setdefault(name,{'total':0,'closed':0,'overdue':0})
                bucket['total']+=1;bucket['closed']+=row['status']=='closed';bucket['overdue']+=bool(row['contract']['overdue'])
        return {'items':result,'totals':{'total':len(result),'active':sum(r['status'] not in {'closed','cancelled'} for r in result),
            'closed':sum(r['status']=='closed' for r in result),'overdue':sum(r['contract']['overdue'] for r in result),
            'closed_late':sum(r['contract'].get('completed_on_time') is False for r in result),
            'warranty':sum(r.get('type')=='warranty' for r in result),
            'paid':sum(r.get('type')=='paid' for r in result),
            'type_unknown':sum(r.get('type') not in {'warranty','paid'} for r in result),
            'factory_defect':sum(bool(r.get('is_factory_defect')) for r in result),
            'replacement':sum(bool(r.get('is_replacement')) for r in result)},'groups':groups}
    @router.get('/service/business',include_in_schema=False)
    def page(request:Request):
        access(request,lead=True)
        return FileResponse(Path(__file__).with_name('static')/'service-business.html')
    @router.get('/service-business.css',include_in_schema=False)
    @router.get('/service-business.js',include_in_schema=False)
    def asset(request:Request):
        access(request,lead=True)
        name=request.url.path.rsplit('/',1)[-1]
        return FileResponse(Path(__file__).with_name('static')/name,headers={'Cache-Control':'no-store'})
    @router.get('/api/service/business/objects')
    def objects(request:Request):
        access(request,lead=True)
        return {'items':business.objects(),'alerts':business.alerts(),'local_source':bool(getattr(client,'is_local',False)), 'source':getattr(client,'source_name','entryx' if getattr(client,'is_local',False) else 'doorapp')}
    @router.get('/api/service/business/core-deals')
    def core_deals(request:Request):
        access(request,lead=True)
        return {'items':[{'id':d['id'],'name':d.get('name') or d['id']} for d in crm.list('opportunities')]} if crm else {'items':[]}
    @router.post('/api/service/business/objects')
    def save_object(value:ServiceObject,request:Request):
        person=access(request,lead=True);writable()
        if value.core_deal_id and crm and not crm.get('opportunities',str(value.core_deal_id)):
            raise HTTPException(404,'Сделка CRM не найдена')
        saved=business.save_object(value,person['login'])
        if getattr(client,'is_local',False):
            have=client.call('GET','complexes',params={'id':'eq.'+saved['id']})
            client.call('PATCH' if have else 'POST','complexes',params={'id':'eq.'+saved['id']},body={'id':saved['id'],'name':saved['name'],'address':saved['address'],'product':(have[0].get('product') if have else None) or ('lock' if saved['locks'] and not saved['doors'] else 'door')})
        return {'item':saved}
    @router.post('/api/service/business/objects/{object_id}/receipts')
    def receipt(object_id:UUID,value:Receipt,request:Request):
        person=access(request,lead=True);writable()
        return {'item':business.receipt(object_id,value,person['login'])}
    @router.post('/api/service/business/intake')
    def intake(value:Intake,request:Request):
        person=access(request,lead=True);writable()
        if not getattr(client,'is_local',False):raise HTTPException(409,'Создание заявки в DoorApp требует подключения его контракта. Используйте исходную систему.')
        obj=business.object(value.object_id)
        if not obj:raise HTTPException(404,'ЖК не найден')
        data=value.model_dump(mode='json')
        if value.received_at and (value.received_at.tzinfo is None or value.received_at>datetime.now(timezone.utc)):
            raise HTTPException(422,'Укажите прошедшее время поступления с часовым поясом')
        existing=client.call('GET','requests',params={'id':'eq.'+str(value.id)})
        if existing:
            if any(existing[0].get(k)!=v for k,v in data.items() if k not in {'object_id','received_at'}):raise HTTPException(409,'Идентификатор заявки уже использован')
            return {'item':existing[0]}
        row=client.call('POST','requests',body={**data,'complex_id':obj['id'],'status':'open','work_type':value.defect or 'Сервис',
            'work_detail':value.problem,'received_at':data['received_at'] or instant(),'address':value.address or obj['address'],'closed_at':None,'closed_by':None})[0]
        business.snapshot(row)
        client.call('POST','request_history',body={'request_id':row['id'],'kind':'created','body':'Заявка зарегистрирована вручную; источник: '+value.source,'actor_name':person['name']})
        return {'item':row}
    @router.post('/api/service/business/requests/{request_id}')
    def terms(request_id:UUID,value:RequestTerms,request:Request):
        person=access(request,request_id,lead=True);writable()
        return {'item':business.save_terms(client.get(request_id),value,person['login'],workflow.get(request_id))}
    @router.get('/api/service/business/analytics')
    def report(request:Request,start:date|None=None,end:date|None=None,object_id:UUID|None=None,factory:str|None=None,defect:str|None=None,worker:str|None=None,brigade:str|None=None,export:bool=False):
        access(request,lead=True)
        if start and end and end<start:raise HTTPException(422,'Конец периода раньше начала')
        data=analytics(start,end,str(object_id) if object_id else None,factory,defect,worker,brigade)
        if not export:return data
        buffer=io.StringIO();writer=csv.writer(buffer,delimiter=';')
        writer.writerow(['Заявка','ЖК','Источник','Статус','Получена','Срок','Завод','Дефект','Бригада','Исполнитель','Просрочена','Закрыта вовремя'])
        for row in data['items']:
            cells=[row['id'],row['object_name'],row['contract']['source'],row['status'],row['contract']['received_at'],row['contract']['due_date'],row['factory_name'],row['defect_name'],row['brigade_name'],row['worker_name'],row['contract']['overdue'],row['contract'].get('completed_on_time')]
            writer.writerow(["'"+str(c) if str(c or '').startswith(('=','+','-','@')) else c for c in cells])
        return Response('\ufeff'+buffer.getvalue(),media_type='text/csv; charset=utf-8',headers={'Content-Disposition':'attachment; filename="entryx-service.csv"'})
    @router.get('/api/service/business/history/{entity_id}')
    def history(entity_id:UUID,request:Request):
        access(request,lead=True)
        with business.connect() as db:return {'items':[dict(r) for r in db.execute('SELECT actor,at,body FROM service_business_history WHERE entity_id=? ORDER BY at',(str(entity_id),))]}
    @router.post('/api/service/business/objects/{object_id}/documents')
    async def document(object_id:UUID,request:Request,file:UploadFile=File(...)):
        person=access(request,lead=True);writable()
        if not business.object(object_id):raise HTTPException(404,'ЖК не найден')
        data=await file.read(25*1024*1024+1)
        suffix=Path(file.filename or '').suffix.lower()
        if len(data)>25*1024*1024:raise HTTPException(413,'Документ больше 25 МБ')
        if not data or suffix not in {'.pdf','.docx','.xlsx','.jpg','.jpeg','.png'}:raise HTTPException(422,'Выберите PDF, Word, Excel или изображение')
        identifier=str(uuid4());directory=Path(path).with_name('service-contracts');directory.mkdir(exist_ok=True)
        target=directory/(identifier+suffix)
        target.write_bytes(data)
        with business.connect() as db:db.execute('INSERT INTO service_contract_files VALUES(?,?,?,?,?,?)',(identifier,str(object_id),Path(file.filename).name,str(target),person['login'],instant()))
        return {'id':identifier,'name':Path(file.filename).name}
    @router.get('/api/service/business/documents/{document_id}')
    def open_document(document_id:UUID,request:Request):
        access(request,lead=True)
        with business.connect() as db:row=db.execute('SELECT * FROM service_contract_files WHERE id=?',(str(document_id),)).fetchone()
        if not row or not Path(row['path']).is_file():raise HTTPException(404,'Документ не найден')
        return FileResponse(row['path'],filename=row['name'],headers={'Cache-Control':'no-store'})
    business.analytics=analytics
    return business
