"""Idempotent C1 delivery to the native service repository or its authenticated API."""
import hashlib
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid5, NAMESPACE_URL

import httpx

from service_business import ServiceObject, instant


def warranty_object(deal, state):
    t = state['terms']
    return ServiceObject(
        id=uuid5(NAMESPACE_URL, 'entryx-handover:' + deal['id']),
        name=deal['name'], core_deal_id=UUID(deal['id']),
        builder=t.get('builder') or deal.get('customerCompany') or '',
        address=t.get('address') or deal.get('objectAddress') or '',
        brigade=t['crew'], factory=t['factory'], contract_number=t['contract'],
        warranty_terms=t.get('product') or 'Двери',
        handover_date=state['handover'], warranty_start=state['handover'],
        warranty_end=state['end'], sla_days=t['sla'],
        retention_amount=Decimal(t['amount'])*t['rate']/100, retention_due=t['due'])


class RemoteRegistry:
    """Only the internal handover worker uses this actor. No browser input controls routing."""
    def __init__(self, gateway):
        self.gateway = gateway

    def request(self, method, path, **fields):
        from service_transport import Actor, sign
        gateway = self.gateway
        actor = Actor(login='installation-handover', name='Передача С1', role='lead',
                      active_role='service-lead').model_dump(mode='json')
        req = httpx.Request(method, gateway.url+'/api/service/business/objects'+path, **fields)
        data = req.read()
        req.headers.update(sign(gateway.secret, method, req.url.raw_path.decode('ascii'), data, actor))
        with httpx.Client(transport=gateway.transport, trust_env=False, timeout=60) as client:
            response = client.send(req)
            response.raise_for_status()
            return response.json()

    def objects(self):
        return self.request('GET','')['items']

    def save_object(self, value, actor):
        return self.request('POST','',json=value.model_dump(mode='json'))['item']

    def attach(self, identifier, name, content):
        self.request('POST','/'+str(UUID(identifier))+'/documents', files={'file':(name,content)})


def attach_local(registry, identifier, name, content):
    key = str(uuid5(UUID(identifier), name))
    folder = Path(registry.path).with_name(Path(registry.path).stem+'-installation-files')
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder/(key+Path(name).suffix)
    temporary = dest.with_suffix('.part')
    temporary.write_bytes(content)
    temporary.replace(dest)
    with registry.connect() as db:
        db.execute('INSERT OR IGNORE INTO service_contract_files VALUES(?,?,?,?,?,?)',
                   (key,identifier,name,str(dest),'installation-handover',instant()))


def transfer(registry, deal, state, store, root):
    target = warranty_object(deal, state)
    key = deal['id']
    uploads = {}
    for kind, doc_id in state['bundle'].items():
        with store.lock:
            doc = store.doc(doc_id)
            row = store.db.execute('SELECT digest FROM install_upload WHERE id=? AND deal=? AND crm_id IS NOT NULL',
                                   (doc_id,key)).fetchone()
        if not row or not doc or doc['deal_id'] != key or doc['kind'] != 'install_'+kind:
            raise ValueError('Документ не принадлежит комплекту')
        path = root/key/(doc_id+'_'+doc['name'])
        if hashlib.sha256(path.read_bytes()).hexdigest() != row[0]:
            raise ValueError('Нарушена целостность акта')
        uploads['C1_'+kind+'_'+doc_id+'_'+doc['name']] = path
    if not {'three','hidden','avr','scheme'} <= state['bundle'].keys() or (state.get('ks2') and 'ks2' not in state['bundle']):
        raise ValueError('Комплект С1 не заполнен')

    def existing():
        return next((o for o in registry.objects() if o.get('core_deal_id')==key), None)

    obj = existing()
    if obj:
        # Retain any service edits. Only populate missing terms on an existing record.
        old = ServiceObject.model_validate(obj).model_dump(mode='json')
        merged = dict(old)
        for k,v in target.model_dump(mode='json').items():
            if k in ('id','name','version','core_deal_id') or v in ('',None):
                continue
            if old[k] in (None,'') or (k=='retention_amount' and not Decimal(old[k])):
                merged[k] = v
            elif (Decimal(old[k])!=Decimal(v) if k=='retention_amount' else old[k]!=v):
                raise ValueError('Условия договора расходятся с карточкой сервиса')
        if old!=merged:
            obj=registry.save_object(ServiceObject.model_validate(merged),'installation-handover')
    else:
        obj=registry.save_object(target,'installation-handover')
    names={f['name'] for f in obj['documents']}
    for name,path in uploads.items():
        if name not in names:
            if isinstance(registry,RemoteRegistry):
                registry.attach(obj['id'],name,path.read_bytes())
            else:
                attach_local(registry,obj['id'],name,path.read_bytes())
    result=existing()
    if not result or not set(uploads)<=set(d['name'] for d in result['documents']):
        raise ValueError('Сервис не подтвердил комплект')
    for k in ('handover_date','factory','brigade','warranty_start','warranty_end','sla_days','contract_number','retention_due'):
        if str(result.get(k))!=str(getattr(target,k)):
            raise ValueError('Сервис не подтвердил договор')
    if Decimal(result['retention_amount'])!=target.retention_amount:
        raise ValueError('Сервис не подтвердил удержание')
    return dict(id=result['id'],documents=[f['id'] for f in result['documents'] if f['name'] in uploads])
