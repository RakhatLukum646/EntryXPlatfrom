"""DoorApp request commands, kept independent of Core and its stage engine."""
import json
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import UUID, uuid5, NAMESPACE_URL
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from service_transport import database

WorkType = Literal['реставрация', 'регулировка', 'замена']

class NewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: UUID
    kind: Literal['apartment', 'bulk_paid', 'retail']
    complex_id: UUID | None = None
    apartment_id: UUID | None = None
    apartment_number: str | None = Field(default=None, min_length=1, max_length=80)
    apartment_kind: Literal['flat','tech'] | None = None
    type: Literal['warranty', 'paid'] = 'warranty'
    urgency: Literal['normal', 'urgent'] = 'normal'
    problem: str = Field(min_length=1, max_length=10000)
    note: str | None = Field(default=None, max_length=10000)
    work_type: WorkType | None = None
    is_factory_defect: bool = False
    is_replacement: bool = False
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=200)
    resident_name: str | None = Field(default=None, max_length=240)
    resident_contact: str | None = Field(default=None, max_length=240)
    lock_model: str | None = Field(default=None, max_length=240)
    price: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)

    @model_validator(mode='after')
    def links(self):
        if self.apartment_kind and not self.apartment_number:
            raise ValueError('Тип помещения задаётся при создании по номеру')
        if self.kind == 'retail':
            if self.complex_id or self.apartment_id or self.apartment_number or not self.address:
                raise ValueError('Розничная заявка: укажите адрес, без ЖК и квартиры')
            if self.type != 'warranty':
                raise ValueError('Розничная заявка создаётся гарантийной')
        elif not self.complex_id:
            raise ValueError('Укажите ЖК')
        elif self.kind == 'apartment':
            if bool(self.apartment_id) == bool(self.apartment_number):
                raise ValueError('Укажите квартиру или её номер')
        elif self.apartment_id or self.apartment_number:
            raise ValueError('Оптовый заказ не относится к квартире')
        if self.price is not None and self.kind != 'bulk_paid':
            raise ValueError('Стоимость при создании доступна для оптового заказа')
        return self

class EditRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    expected_updated_at: str = Field(min_length=1, max_length=80)
    problem: str | None = Field(default=None, min_length=1, max_length=10000)
    note: str | None = Field(default=None, max_length=10000)
    work_type: WorkType | None = None
    urgency: Literal['normal', 'urgent'] | None = None
    resident_name: str | None = Field(default=None, max_length=240)
    resident_contact: str | None = Field(default=None, max_length=240)
    is_factory_defect: bool | None = None
    is_replacement: bool | None = None

    @model_validator(mode='after')
    def nonnull(self):
        for key in ('problem', 'urgency', 'is_factory_defect', 'is_replacement'):
            if key in self.model_fields_set and getattr(self, key) is None:
                raise ValueError('Обязательное поле не может быть пустым')
        return self


def configure_requests(router, client, access, writable, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with database(path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS request_commands(id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, body TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS request_edit_audit(id TEXT PRIMARY KEY, request_id TEXT NOT NULL, event TEXT NOT NULL, synced INTEGER NOT NULL DEFAULT 0)')
    lock = RLock()

    def flush_edits(request_id):
        with lock, database(path) as db:
            events = db.execute('SELECT id,event FROM request_edit_audit WHERE request_id=? AND synced=0',[str(request_id)]).fetchall()
            for identifier, raw in events:
                try:
                    if not client.call('GET','request_history',params={'id':'eq.'+identifier,'select':'id','limit':'1'}):
                        client.call('POST','request_history',body=json.loads(raw))
                    db.execute('UPDATE request_edit_audit SET synced=1 WHERE id=?',[identifier])
                except HTTPException:
                    return False
        return True
    client.flush_request_edits = flush_edits

    def find(table, identifier):
        rows = client.call('GET', table, params={'id': 'eq.'+str(identifier), 'select': '*', 'limit':'1'})
        if not rows: raise HTTPException(404, 'ЖК или квартира не найдены')
        return rows[0]

    @router.get('/api/service/catalog/complexes')
    def complexes(request: Request, offset: int = 0):
        access(request, lead=True)
        if not 0 <= offset <= 1000000: raise HTTPException(422, 'Неверная страница')
        return {'items':client.call('GET','complexes',params={'select':'id,name,address,city,product','order':'name.asc,id.asc','limit':'50','offset':str(offset)})}

    @router.get('/api/service/catalog/complexes/{complex_id}/apartments')
    def apartments(complex_id: UUID, request: Request, offset: int = 0):
        access(request, lead=True)
        if not 0 <= offset <= 1000000: raise HTTPException(422, 'Неверная страница')
        find('complexes', complex_id)
        return {'items':client.call('GET','apartments',params={'complex_id':'eq.'+str(complex_id),'select':'id,complex_id,number,kind,block_id','order':'number.asc,id.asc','limit':'50','offset':str(offset)})}

    @router.post('/api/service/requests')
    def create(value: NewRequest, request: Request):
        person = access(request, lead=True); writable()
        identifier = str(value.id)
        payload = value.model_dump_json()
        # Persist the intent BEFORE writing remotely. A lost HTTP response can then be
        # retried with the same UUID without creating another request or adopting one.
        with lock, database(path) as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT owner,payload,body FROM request_commands WHERE id=?',[identifier]).fetchone()
            if old:
                if old[0] != person['login'] or old[1] != payload:
                    raise HTTPException(409, 'Идентификатор уже использован другой заявкой')
                body = json.loads(old[2])
            else:
                if client.call('GET','requests',params={'id':'eq.'+identifier,'select':'id','limit':'1'}):
                    raise HTTPException(409, 'Заявка с этим идентификатором уже существует')
                complex_row = find('complexes', value.complex_id) if value.complex_id else None
                product = complex_row.get('product') if complex_row else 'lock'
                if product not in {'door','lock'}:
                    raise HTTPException(422, 'У ЖК не указан поддерживаемый продукт')
                apartment_id = str(value.apartment_id) if value.apartment_id else None
                if apartment_id:
                    if find('apartments', apartment_id).get('complex_id') != str(value.complex_id):
                        raise HTTPException(422, 'Квартира относится к другому ЖК')
                elif value.apartment_number:
                    candidates = client.call('GET','apartments',params={'complex_id':'eq.'+str(value.complex_id),'number':'eq.'+value.apartment_number,'block_id':'is.null','select':'*','limit':'2'})
                    if len(candidates)>1: raise HTTPException(409, 'Уточните квартиру: найдены дубли')
                    if candidates:
                        if value.apartment_kind and candidates[0].get('kind')!=value.apartment_kind:
                            raise HTTPException(409, 'Тип существующего помещения отличается')
                        apartment_id = candidates[0]['id']
                    else:
                        apartment_id = str(uuid5(NAMESPACE_URL,'entryx-apartment:'+str(value.complex_id)+':'+value.apartment_number))
                        apartment = {'id':apartment_id,'complex_id':str(value.complex_id),'number':value.apartment_number,'kind':value.apartment_kind or 'flat'}
                        try: client.call('POST','apartments',body=apartment)
                        except HTTPException:
                            # Concurrent creation with our deterministic ID is safe only
                            # if every parent/number field matches.
                            found=find('apartments',apartment_id)
                            if any(found.get(k)!=v for k,v in apartment.items()): raise
                now = datetime.now(timezone.utc).isoformat()
                body = {k:getattr(value,k) for k in ('problem','note','urgency','work_type','address','city','resident_name','resident_contact','lock_model','is_factory_defect','is_replacement')}
                body.update(id=identifier,complex_id=str(value.complex_id) if value.complex_id else None,
                            apartment_id=apartment_id,product=product,type='paid' if value.kind=='bulk_paid' else value.type,
                            status='open',created_by=None,created_at=now,updated_at=now)
                if value.kind=='bulk_paid': body['price']=value.price
                db.execute('INSERT INTO request_commands VALUES(?,?,?,?)',[identifier,person['login'],payload,json.dumps(body)])
            db.commit()
        with lock:
            existing=client.call('GET','requests',params={'id':'eq.'+identifier,'select':'*','limit':'1'})
            if existing:
                row=existing[0]
                if any(row.get(k)!=body.get(k) for k in ('complex_id','apartment_id','product','created_by')) or datetime.fromisoformat(row['created_at'])!=datetime.fromisoformat(body['created_at']):
                    raise HTTPException(409, 'Идентификатор занят другой записью в источнике')
            if not existing:
                try: client.call('POST','requests',body=body)
                except HTTPException:
                    # The write may have committed although the response was lost.
                    # Leave the durable command pending; the next retry rechecks it.
                    raise
            event_id=str(uuid5(NAMESPACE_URL,'entryx-request-created:'+identifier))
            if not client.call('GET','request_history',params={'id':'eq.'+event_id,'select':'id','limit':'1'}):
                client.call('POST','request_history',body={'id':event_id,'request_id':identifier,'kind':'created',
                    'body':'Заявка создана в EntryX ('+value.kind+')','actor_name':person['name'],
                    'event_key':'entryx-request-created:'+identifier})
            return {'item':client.get(identifier)}

    @router.patch('/api/service/requests/{request_id}')
    def edit(request_id: UUID, value: EditRequest, request: Request):
        person = access(request, lead=True); writable()
        row = client.get(request_id)
        if row['status'] in {'closed','cancelled'}: raise HTTPException(409, 'Сначала верните заявку в работу')
        if row['updated_at'] != value.expected_updated_at: raise HTTPException(409, 'Заявка изменилась. Обновите карточку.')
        body = value.model_dump(exclude_unset=True, exclude={'expected_updated_at'})
        if not body: return {'item':row}
        body['updated_at'] = datetime.now(timezone.utc).isoformat()
        rows = client.call('PATCH','requests',params={'id':'eq.'+str(request_id),'updated_at':'eq.'+value.expected_updated_at},body=body)
        if not rows: raise HTTPException(409, 'Заявка изменилась. Обновите карточку.')
        event_id = str(uuid5(NAMESPACE_URL,'entryx-edit:'+str(request_id)+':'+value.expected_updated_at+':'+value.model_dump_json()))
        changes = {k:{'before':row.get(k),'after':v} for k,v in body.items() if k!='updated_at'}
        event = {'id':event_id,'request_id':str(request_id),'kind':'edited','actor_name':person['name'],
                 'body':('Изменения заявки: '+json.dumps(changes,ensure_ascii=False))[:5000],
                 'event_key':'entryx-edit:'+event_id}
        with database(path) as db:
            db.execute('INSERT OR IGNORE INTO request_edit_audit(id,request_id,event) VALUES(?,?,?)',
                       [event_id,str(request_id),json.dumps(event,ensure_ascii=False)])
        return {'item':rows[0], 'history_synced':flush_edits(request_id)}
