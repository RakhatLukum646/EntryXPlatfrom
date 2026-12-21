"""Installation stream keyed by Twenty opportunity. No changes to the supply funnel."""
import json
import os
from datetime import date, datetime, timedelta, timezone
from threading import RLock

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field
from business_calendar import add_bank_days
from installation_steps import EXTRA, STEPS, actions, extra_change

TITLES = ['Главная','Объекты и стадии','Условия старта','Раскладка ПТО','Первый день',
          'Передача бригаде','План дверей','Промежуточный акт','Дефект при вскрытии',
          'Рекламация заводу','Запрос фурнитуры','Комиссия','Двери подняты','Сдача ЖК',
          'АВР и гарантия','Подписание','Проверка комплекта','Гарантия · С1','Лента проекта']
STAGES = ['Договор','Подготовка','Готов к монтажу','Ожидает старта','Монтаж идёт',
          'Монтаж завершён','Сдача','Сдан']
AGENT = {'montazh':'Александр','pto':'ПТО','foreman':'Бригадир','manager':'Менеджер',
         'rukovoditel':'Опердир','zakupka':'Юлия','priemka':'Ерканат','biot':'БиОТ'}
PRE = {'mont_contract_signed':'Подписанный договор','mont_prepay':'Предоплата за монтаж',
       'smr_contract':'Договор СМР','biot_docs':'Допуски БиОТ','site_act':'Акт стройготовности',
       'layout':'Раскладка по проёмам','gpr':'ГПР','acceptance_act':'Акт приёма-передачи',
       'install_hardware':'Ведомость фурнитуры'}
TZ = timezone(timedelta(hours=5))
FINAL = ['three','hidden','avr','scheme']
# (screen, roles, label, fields, supporting files)
OPS = {
 'layout':(3,'pto','Подтвердить раскладку','doors hardware crew checked',''),
 'start':(2,'montazh','Разрешить выход','advance register ready',''),
 'first':(4,'foreman montazh','Принять объект','itr safety project','safety'),
 'accept':(5,'foreman montazh','Подтвердить передачу','received fittings reason accepted','handover'),
 'day':(6,'foreman montazh','Завершить смену','day plan',''),
 'daily':(7,'foreman montazh','Подтвердить акт','day number itrSign visa reasons included','daily'),
 'pack':(7,'foreman montazh','Подтвердить упаковку','packed',''),
 'defect':(8,'foreman montazh','Передать Юлии','door day','door defect label'),
 'claim':(9,'zakupka','Сохранить ответ завода','ticket sent reply',''),
 'request':(10,'foreman montazh','Запросить фурнитуру','item qty need move',''),
 'route':(10,'montazh','Передать Ерканату','ticket',''),
 'issue':(10,'priemka','Выдать по акту','ticket day','issue'),
 'schedule':(11,'montazh','Назначить комиссию','door day',''),
 'commission':(11,'montazh','Подтвердить вскрытие','ticket participants signed','commission'),
 'lift':(12,'montazh','Подтвердить подъём','lifted',''),
 'submit':(13,'pto','Передать менеджеру','ks2','hidden scheme'),
 'terms':(14,'manager','Передать Александру','amount paid years rate due sla factory crew contract builder address product','avr'),
 'sign':(15,'montazh','Передать на проверку','signed','three'),
 'finish':(16,'pto','Сдать и передать в сервис','day review',''),
 'service':(17,'','Подтвердить приём в сервис','checked zip',''),
 'stop':(2,'rukovoditel','Приостановить монтаж','comment',''),
 'resume':(2,'rukovoditel','Возобновить монтаж','comment',''),
 'training':(2,'','Подтвердить учебные условия старта','ready',''),
}
OPS.update(EXTRA)
OPS['override']=(2,'rukovoditel','Запустить монтаж без оплаты','comment','')
MANUAL = {
 'start':(2,'montazh','Начать приёмку','ready',''),
 'daily':(7,'foreman','Принять промежуточный акт и фото','day number itrSign visa reasons','daily photo1 photo2'),
 'lift':(12,'foreman','Монтаж завершён','day number itrSign visa reasons','last'),
 'defect':(8,'foreman','Передать Юлии в рекламации','door day','door defect label'),
 'request':(10,'foreman','Запросить фурнитуру','item qty need move',''),
 'sign':(15,'montazh','Передать подписанный комплект','signed','three hidden avr scheme'),
}
if os.getenv('INSTALL_PROJECT','1')=='0':
    MANUAL['meet']=(4,'foreman','Познакомиться с ИТР','itr','')
def operations(s):
    if not s.get('manual'): return OPS
    return {k:v for k,v in {**OPS,**MANUAL}.items() if k not in ('first','accept','day','pack','supply','route','training')}

FIELD = {
 'intact':'Позиции по акту и ведомости проверены','sent_invoice':'АВР и счёт переданы заказчику',
 'builder':'Заказчик','address':'Адрес объекта','product':'Изделия',
 'doors':'Список дверей ПТО, по одной в строке','hardware':'Фурнитура по ведомости, шт.',
 'crew':'Бригада','checked':'Документы проверены','advance':'Подтверждена предоплата 30%',
 'register':'СМР в реестре','ready':'Стройготовность и условия выхода подтверждены',
 'itr':'Представитель ИТР','safety':'Инструктаж по ТБ пройден','project':'Проект сверен со спецификацией и подписан начальником участка или ГИПом',
 'received':'Принято дверей','fittings':'Получено фурнитуры','reason':'Объяснение расхождения',
 'accepted':'Передача по акту подтверждена','day':'Дата','number':'Дверей за смену по акту',
 'itrSign':'Есть подпись ИТР','visa':'Есть виза начальника участка','reasons':'Причины отражены',
 'included':'Фурнитура указана','packed':'Двери упакованы','door':'Номер двери',
 'sent':'Рекламация отправлена заводу вручную','item':'Фурнитура','qty':'Количество','need':'Нужно к',
 'move':'С другого объекта по акту с подписью Жени','participants':'Заказчик, надзор и СБ',
 'signed':'Все подписи собраны','lifted':'Двери подняты по плану','ks2':'Заказчик требует КС-2',
 'amount':'Сумма заявки, ₸','paid':'Оплачено по акту, ₸','years':'Гарантия, лет',
 'rate':'Удержание, %','due':'Возврат удержания','sla':'Срок сервиса по договору, дней',
 'factory':'Завод','contract':'Номер договора','zip':'ЗИП и оговорки','comment':'Основание решения'}
CHECKS = 'intact sent_invoice checked advance register ready safety project accepted itrSign visa reasons included packed sent move signed lifted ks2'.split()
NUM = 'hardware received fittings number qty amount paid years rate sla'.split()
BOOL_OPT = ('project','move','ks2')
REPLIES = ['Ждём ответа','Скидка','Замена за счёт завода','Отказ']

class Change(BaseModel):
    version: int
    action: str
    data: dict = Field(default_factory=dict, max_length=40)

def require(ok, msg):
    if not ok:
        raise HTTPException(422, msg)

def calendar_day(s):
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        raise HTTPException(422, 'Укажите дату') from None

def demo(d):
    return (d.get('name') or '').startswith(('[УЧЕБНАЯ] ', 'ДЕМО ЖК-'))

def eligible(d):
    return d.get('stage') == os.getenv('INSTALL_START_STAGE','OPLACHENO')

def allowed(op, state, admin, agents, training):
    if op=='override': return not admin and 'rukovoditel' in agents and not state.get('started')
    if op == 'training':
        return admin and training and not state.get('started')
    return admin or any(a in agents for a in operations(state)[op][1].split())

def stage(s, d, kinds):
    if s.get('stage'):
        return s['stage']
    if s.get('manual'):
        if set(PRE)-{'gpr','install_hardware','acceptance_act'} <= kinds:
            return 4 if eligible(d) or s.get('override') else 3
        return 2 if 'mont_contract_signed' in kinds else 1
    if eligible(d) or s.get('training'):
        return 4
    if set(PRE)-{'install_hardware','acceptance_act'} <= kinds:
        return 3
    return 2 if 'mont_contract_signed' in kinds else 1

def change(s, op, raw, d, files, today, training):
    _, _, _, fields, attachments = operations(s)[op]
    x = {k:raw.get(k) for k in fields.split()}
    for k,v in x.items():
        if k in ('builder','address','product') and not v and training:
            x[k]={'builder':'Учебный заказчик','address':'Учебный адрес','product':'Двери'}[k]
            continue
        if k in CHECKS:
            require(isinstance(v,bool) and (v or k in BOOL_OPT),FIELD[k])
        elif k in NUM:
            require(type(v) is int and 0 <= v <= 10**12,FIELD[k])
        elif k in ('day','due','need'):
            calendar_day(v)
        elif k not in ('plan','review','reason'):
            require(isinstance(v,str) and v.strip() and len(v)<= (30000 if k=='doors' else 500),FIELD.get(k,'Выберите запись'))
    docs = {}
    for f in files:
        docs[f['kind']] = f
    st = stage(s,d,set(docs))
    require(st<8 or op in ('service','message','send_claim','claim'),'Объект уже сдан')
    if s.get('stop') and op not in ('resume','message'):
        raise HTTPException(409,'Монтаж приостановлен')
    if op in ('stop','resume'):
        require(st==5 and bool(s.get('stop'))==(op=='resume'),'Проверьте статус монтажа')
        s['stop']=x['comment'] if op=='stop' else ''
        return x
    if op=='training':
        require(training,'Только для учебной сделки')
        s['training']=True
        return x
    if op=='override':
        require(not eligible(d) and not s.get('started'),'Проверьте условия старта')
        s['override']=x
        return x
    if op=='layout':
        require(not s.get('started'),'Раскладка уже принята')
        items=[n.strip() for n in x['doors'].splitlines() if n.strip()]
        require(0<len(items)<=1000 and len(set(items))==len(items) and all(len(n)<=50 and n not in ('__proto__','constructor','prototype') for n in items),'Укажите уникальные номера дверей')
        s.update(doors=items,hardware=x['hardware'],crew=x['crew'])
        return x
    if op=='start':
        require(not s.get('started') and s.get('doors'),'Проверьте раскладку ПТО')
        if not (training and s.get('training')):
            require(eligible(d) or s.get('override'),'Не достигнута настроенная стадия поставки')
            require((set(PRE)-({'gpr'} if s.get('manual') else set()))<=set(docs),'Нужны документы подготовки и передачи')
        s['started']=True
        s['stage']=4
        return x
    if s.get('transfer') and op=='terms' and not s.get('invoice'):
        raise HTTPException(422,'Сначала подтвердите передачу АВР и счёта')
    if op in ('first','accept') and (s.get('brief') or s.get('shortage') or s.get('verify')):
        raise HTTPException(409,'Завершите приёмку в чате монтажа')
    if not s.get('manual') and op in ('day','lift') and s.get('transfer') and not s.get('supply'):
        raise HTTPException(422,'Дождитесь выдачи фурнитуры и ЗИП')
    if op in ('first','accept'):
        require(st==4 and s.get('started') and bool(s.get('first'))==(op=='accept'),'Проверьте условия первого дня')
    elif op in ('lift','day','daily','pack','request','defect','schedule'):
        require(st==5,'Монтаж должен идти')
    elif op in ('submit','terms','sign','finish','service'):
        require(s.get('next','submit')==op and st==dict(submit=6,terms=7,sign=7,finish=7,service=8)[op],'Проверьте предыдущий шаг сдачи')
    ticket=None
    if 'ticket' in x:
        ticket=s['tickets'].get(x['ticket'])
        require(ticket and ticket['next']==('claim' if op=='send_claim' else op),'Выберите открытую задачу')
    if 'door' in x:
        require(x['door'] in s['doors'],'Нет двери в раскладке')
    if 'day' in x:
        require(op=='schedule' or calendar_day(x['day'])<=today,'Дата ещё не наступила')
    needs=attachments.split()
    if s.get('manual'):
        if op=='meet' and 'project' in x: require(x['project'],'Нужен сверенный подписанный проект')
        if op=='sign' and s['ks2']: needs.append('ks2')
        if op=='lift': require(st==5 and x['day']==s['pending'],'Закройте предыдущие дни')
    if x.get('project'): needs.append('project')
    if x.get('move'): needs.append('transfer')
    if op=='finish': needs=FINAL+(['ks2'] if s['ks2'] else [])
    x['files']={}
    for k in needs:
        day=x.get('day') if op in ('daily','defect','issue','supply','lift') else None
        door=x.get('door') or (ticket or {}).get('door')
        if op=='commission': day=ticket['day']
        match=next((f for f in reversed(files) if f['kind']=='install_'+k and f.get('synced')
                    and (not day or f['day']==day) and (not door or f['door']==door)
                    and (not s.get('manual') or op!='sign' or f['id'] not in s['used'])
                    and (op not in ('issue','commission','transfer','defect','request','supply') or f['id'] not in s['used'])),None)
        require(match,'Нужен подтверждённый файл соответствующего типа, даты и двери · '+k)
        x['files'][k]=match['id']
        s['used'].append(match['id'])
    if s.get('manual') and op in ('daily','lift'):
        require(x['day']==s['pending'],'Проверьте дату акта')
        shift=s['days'][s['pending']]
        total=sum(a.get('number',0) for a in s['days'].values())+x['number']
        require(total<=len(s['doors']),'Превышено количество по ведомости')
        if op=='daily':
            require(str(today)>=shift['due'],'Акт сдаётся на следующий рабочий день')
            require(total<len(s['doors']),'Используйте «Монтаж завершён» для последнего дня')
            following=shift['due']
            s['pending']=following
            s['days'][following]={'due':str(add_bank_days(calendar_day(following),1))}
        else:
            require(total==len(s['doors']),'Не совпадает итоговое количество')
            require(any(t.get('commission') for t in s['tickets'].values()),'Нужен акт комиссии')
            s.update(stage=6,next='submit',pending=None,due=str(add_bank_days(today,int(os.getenv('INSTALL_STEP_DAYS','5')))))
        shift.update(act=x,number=x['number'])
        return x
    if op in EXTRA:
        extra_change(s,op,x,st,require)
        if s.get('manual') and op=='transfer':
            s.update(pending=str(today),days={str(today):{'due':str(add_bank_days(today,1))}})
        return x
    if op=='first':
        s['first']=x
    elif op=='accept':
        if x['received']!=len(s['doors']) or x['fittings']!=s['hardware']:
            require(isinstance(x['reason'],str) and x['reason'].strip(),'Объясните расхождение')
        s.update(stage=5,accept=x)
    elif op=='day':
        day=x['day']
        require(not s.get('pending') and not s.get('packing') and day>max(s['days'],default=''),'Закройте предыдущую смену и проверьте дату')
        plan=x['plan']
        require(isinstance(plan,dict) and set(plan)==set(s['doors']),'Отметьте все двери')
        require(all(isinstance(v,str) and v.strip() and len(v)<=300 for v in plan.values()),'Укажите причины неустановки')
        done=[n for n,v in plan.items() if v=='✓']
        require(set(s['done'])<=set(done),'Нельзя снять принятые двери')
        s['days'][day]={'plan':plan,'number':len(done)-len(s['done']),'due':str(add_bank_days(calendar_day(day),1))}
        s.update(pending=day,done=done)
    elif op=='daily':
        require(x['day']==s.get('pending'),'Нужен акт за открытую смену')
        shift=s['days'][x['day']]
        require(training or str(today)>=shift['due'],'Акт принимается на следующий рабочий день')
        require(shift['number']==x['number'],'Число дверей не совпадает с планом')
        shift['act']=x
        s.update(pending=None,packing=True)
    elif op=='pack':
        require(s.get('packing'),'Сначала примите акт')
        s['packing']=False
    elif op in ('defect','request','schedule'):
        if op=='request':
            require(x['qty'] and calendar_day(x['need'])>=today+timedelta(days=2),'Запросите за два дня')
        if op=='schedule': require(calendar_day(x['day'])>=today,'Нельзя назначить прошедшую дату')
        key=str(s['version']+1)
        s['tickets'][key]=dict(x,next={'defect':'claim','request':'route','schedule':'commission'}[op],source='Монтаж',created=str(today))
        if s.get('manual') and op=='request': s['tickets'][key]['next']='issue'
    elif ticket:
        if op=='claim' and s.get('transfer'):
            require(ticket.get('sent') or ticket.get('claim'),'Сначала подтвердите отправку рекламации')
        if op=='commission': require(calendar_day(ticket['day'])<=today,'Дата комиссии не наступила')
        if op=='claim': require(x['reply'] in (REPLIES[1:] if s.get('manual') else REPLIES),'Укажите решение завода')
        ticket[op]=x
        ticket['next']='issue' if op=='route' else 'claim' if x.get('reply')==REPLIES[0] else ''
    elif op=='lift':
        require(not s.get('pending') and not s.get('packing') and len(s['done'])==len(s['doors']),'Закройте смены и акты по всем дверям')
        require('site_act' in docs or training,'Нет акта стройготовности')
        s.update(stage=6,next='submit')
    elif op=='submit':
        s.update(ks2=x['ks2'],stage=7,next='terms')
    elif op=='terms':
        require(0<=x['paid']<=x['amount'] and x['amount'] and x['years'] in (2,3,5) and 3<=x['rate']<=5 and 1<=x['sla']<=3650 and calendar_day(x['due'])>=today,'Сверьте сумму, сроки, гарантию и удержание')
        s.update(terms=x,next='sign')
    elif op=='sign':
        s['next']='finish'
    elif op=='finish':
        require(not any(t['next'] and (not s.get('manual') or t['next']!='claim') for t in s['tickets'].values()),'Есть незакрытые задачи')
        require(isinstance(x['review'],dict),'Сверьте сканы')
        for k in needs:
            r=x['review'].get(k)
            require(isinstance(r,dict) and r.get('id')==x['files'][k] and r.get('seal') is True and r.get('signature') is True
                    and r.get('date')==docs['install_'+k]['day']<=str(today)
                    and r.get('amount')==s['terms']['amount'] and r.get('qty')==len(s['doors']),'Сверьте подписи, даты, печати, количество и сумму · '+k)
        require(x['day']>=max(docs['install_'+k]['day'] for k in needs),'Сдача раньше даты документов')
        start=calendar_day(x['day'])
        try: end=start.replace(year=start.year+s['terms']['years'])
        except ValueError: end=start.replace(year=start.year+s['terms']['years'],day=28)
        s.update(stage=8,next='service',handover=x['day'],end=str(end),bundle=x['files'])
    elif op=='service':
        s.update(next='closed',service=x)
    if op in ('lift','submit','terms','sign','finish'):
        s['due']=str(add_bank_days(today,1 if op=='finish' else int(os.getenv('INSTALL_STEP_DAYS','5'))))
    return x

def configure_flow(app, engine, crm, project, service, root):
    store=engine.store
    db=store.db
    lock=RLock()
    with store.lock, db:
        db.execute('CREATE TABLE IF NOT EXISTS installation_state(deal TEXT PRIMARY KEY,body TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS installation_log(deal TEXT,version INTEGER,body TEXT,PRIMARY KEY(deal,version))')

    def read(key):
        row=db.execute('SELECT body FROM installation_state WHERE deal=?',(key,)).fetchone()
        if row: return json.loads(row[0])
        return dict(manual=os.getenv('INSTALL_ENABLED')=='1',version=0,doors=[],done=[],days={},tickets={},used=[])

    from installation_followup import Followup
    monitor=Followup(store,service,root)
    monitor.connect(app,engine,crm,project,read)
    engine.installation_followup=monitor

    def terms_for_service(key):
        with store.lock:
            saved=read(key)
        if not saved.get('handover') or saved.get('demo'):return {}
        t=saved['terms']
        return dict(factory=t['factory'],brigade=t['crew'],contract_number=t['contract'],
                    warranty_start=saved['handover'],warranty_end=saved['end'],sla_days=t['sla'],
                    retention_amount=round(t['amount']*t['rate']/100,2),retention_due=t['due'])
    if service is not None and hasattr(service,'business'):
        service.business.installation_terms=terms_for_service

    def files(key):
        rows=db.execute('SELECT id,day,door,crm_id FROM install_upload WHERE deal=?',(key,))
        meta={i:dict(day=day,door=door,synced=bool(cid)) for i,day,door,cid in rows}
        return [dict(f,**meta.get(f['id'],{})) for f in store.docs(key) if f['id'] in meta or f['kind'] in PRE]

    def summary(d, request):
        with store.lock:
            s=read(d['id'])
            kinds={x['kind'] for x in store.docs(d['id'])} if not s.get('stage') else set()
            idx=stage(s,d,kinds)
            agents=request.state.agents
            pending=actions(s,idx)
            if s.get('manual') and not eligible(d) and not s.get('override') and not s.get('started') and agents and 'rukovoditel' in agents:
                pending.append('override')
            if not eligible(d) and not s.get('override') and not s.get('training') and not s.get('started') and 'start' in pending:
                pending.remove('start')
            mine=[k for k in pending if allowed(k,s,agents is None,agents,demo(d))]
            if s.get('manual') and idx<4: mine=[k for k in mine if k=='override']
            return dict(claims=[dict(door=t['door'],status='Ответ получен' if not t['next'] else 'У завода' if t.get('sent') else 'Зафиксирован') for t in s['tickets'].values() if 'defect' in t.get('files',{})],index=idx,crew=s.get('crew'), involved=bool(idx>=4) if s.get('manual') else bool(s['version'] or idx>1 or kinds.intersection(PRE) or 'mont_contract' in kinds),
                        tasks=[dict(key=k,label=operations(s)[k][2],step='14/0' if k=='layout' and s.get('manual') else STEPS.get(k,'')) for k in mine],
                        demo=demo(d),done=len(s['done']),count=len(s['doors']),
                        due=s.get('due') if s.get('next')!='closed' else None,paused=bool(s.get('stop')))

    @app.get('/api/installation/{deal_id}/flow')
    def view(request:Request,deal_id:str):
        agents,d=project(request,deal_id)
        with store.lock:
            s=read(deal_id)
            feed=[json.loads(r[0]) for r in db.execute('SELECT body FROM installation_log WHERE deal=? ORDER BY version DESC',(deal_id,))]
            kinds={f['kind'] for f in files(deal_id)}
        admin=request.state.agents is None
        forms={k:v for k,v in operations(s).items() if allowed(k,s,admin,agents,demo(d))}
        if request.state.agents==['foreman']:
            s={k:v for k,v in s.items() if k not in ('invoice','terms','bundle','service')}
            feed=[f for f in feed if f['action'] not in ('invoice','terms','finish','service')]
        pending=actions(s,stage(s,d,kinds))
        if not eligible(d) and not s.get('override') and not s.get('training') and not s.get('started') and 'start' in pending:
            pending.remove('start')
        steps=dict(STEPS)
        if s.get('manual'): steps['layout']='14/0'
        if len(s['days']):steps.update(day='14/11')
        if len(s['days'])>1:steps.update(daily='14/12',pack='14/12')
        return dict(sequence=pending, steps=steps, login=request.state.user,
                    owners={k:operations(s)[k][1].split() for k in pending},state=s,feed=feed,notices=list(monitor.notices(request,deal_id)),
                    delivery=monitor.result(deal_id),titles=TITLES,stages=STAGES,ops=forms,fields=FIELD,roles=AGENT,
                    checks=CHECKS,numbers=NUM,optional=BOOL_OPT,replies=REPLIES[1:] if s.get('manual') else REPLIES,prep=PRE,
                    missing=list(set(PRE)-kinds-{'gpr'}),today=str(datetime.now(TZ).date()),final=FINAL,
                    foreman=request.state.agents==['foreman'],admin=admin)

    @app.post('/api/installation/{deal_id}/flow')
    def apply(request:Request,deal_id:str,body:Change):
        agents,d=project(request,deal_id)
        op=body.action
        if op not in OPS: raise HTTPException(422,'Нет такого действия')
        if len(json.dumps(body.data,ensure_ascii=False))>450000:raise HTTPException(413,'Слишком много данных')
        with lock:
            with store.lock:
                s=read(deal_id)
                docs=files(deal_id)
            require(op in operations(s),'Действие недоступно')
            if body.version!=s['version']:raise HTTPException(409,'Карточка обновилась. Перезагрузите страницу')
            if not allowed(op,s,request.state.agents is None,agents,demo(d)):raise HTTPException(403,'Действие другой роли')
            if s.get('demo') and not demo(d):raise HTTPException(409,'Учебная сделка переименована')
            s['demo']=demo(d)
            if s.get('training') and not demo(d):raise HTTPException(409,'Учебная сделка переименована')
            now=datetime.now(TZ)
            if op=='service' and request.state.agents is not None:
                raise HTTPException(403,'Принять объект может только руководитель сервиса')
            if op=='service' and service is not None and not monitor.result(deal_id):
                raise HTTPException(409,'Дождитесь подтверждения сервиса')
            x=change(s,op,body.data,d,docs,now.date(),demo(d))
            if op=='terms':
                for field in ('product','builder','address'):
                    v=body.data.get(field)
                    if v:
                        require(isinstance(v,str) and len(v)<=(400 if field=='address' else 180),'Проверьте данные договора')
                        x[field]=v.strip()
                require(all(len(x[k])<=180 for k in ('crew','contract','factory')),'Сократите название до 180 символов')
            if op=='finish' and (service is not None or (s.get('manual') and demo(d))):
                from installation_warranty import warranty_object
                try:
                    warranty_object(d,s)
                except ValueError:
                    raise HTTPException(422,'Проверьте реквизиты договора, адрес и данные гарантии') from None
            if op=='finish' and not demo(d):
                if d.get('serviceHandoverDate') and d['serviceHandoverDate'][:10]!=s['handover']:
                    raise HTTPException(409,'В CRM другая дата сдачи')
                crm.update('opportunities',deal_id,{'serviceHandoverDate':s['handover']})
            s['version']+=1
            entry=dict(at=now.isoformat(timespec='seconds'),actor=request.state.user,action=op,
                       title=operations(s)[op][2],screen=OPS[op][0],data=x,version=s['version'])
            with store.lock, db:
                db.execute('INSERT INTO installation_state VALUES (?,?) ON CONFLICT(deal) DO UPDATE SET body=excluded.body',(deal_id,json.dumps(s)))
                db.execute('INSERT INTO installation_log VALUES (?,?,?)',(deal_id,s['version'],json.dumps(entry)))
                monitor.event(deal_id,s,entry)
        if op=='finish' and (service is not None or (s.get('manual') and demo(d))):
            monitor.tick([d],force=True)
        return dict(version=s['version'],stage=s.get('stage'))

    @app.post('/service-install/{deal_id}/accept')
    def accept_service(request:Request,deal_id:str,details:dict):
        if getattr(request.state,'service_view',{}).get('role')!='lead':raise HTTPException(403)
        with lock,store.lock,db:
            s=read(deal_id)
            if not monitor.result(deal_id) or s.get('demo'):raise HTTPException(409,'Передача не завершена')
            now=datetime.now(TZ)
            x=change(s,'service',details,{},[],now.date(),False)
            s['version']+=1
            entry=dict(at=now.isoformat(timespec='seconds'),actor=request.state.user,action='service',
                       title=OPS['service'][2],screen=17,data=x,version=s['version'])
            db.execute('UPDATE installation_state SET body=? WHERE deal=?',(json.dumps(s),deal_id))
            db.execute('INSERT INTO installation_log VALUES (?,?,?)',(deal_id,s['version'],json.dumps(entry)))
            monitor.event(deal_id,s,entry)
            db.execute('INSERT OR IGNORE INTO install_seen VALUES(?,?,?)',(deal_id,'delivered',request.state.user))
        return {'ok':True}

    @app.get('/service-install/{deal_id}')
    def warranty(request:Request,deal_id:str,doc:str=''):
        from fastapi.responses import FileResponse, HTMLResponse
        from html import escape
        if getattr(request.state,'service_view',{}).get('role')!='lead':raise HTTPException(403)
        with store.lock:
            s=read(deal_id)
            if not s.get('handover') or s.get('demo'):raise HTTPException(404,'Нет комплекта сдачи')
            bundle=[store.doc(i) for i in s['bundle'].values()]
        if doc:
            f=next((f for f in bundle if f and f['id']==doc and f['deal_id']==deal_id),None)
            if not f:raise HTTPException(404)
            return FileResponse(root/deal_id/(doc+'_'+f['name']),filename=f['name'],media_type='application/octet-stream',headers={'Cache-Control':'no-store'})
        t=s['terms']
        lines=['Договор '+t['contract'],'Завод · '+t['factory'],'Бригада · '+t['crew'],
               'Гарантия · '+s['handover']+' — '+s['end'],f"Срок сервиса · {t['sla']} дн.",
               f"Удержание · {t['amount']*t['rate']/100:,.2f} ₸ до {t['due']}"]
        control='<p>Принято · '+escape(s['service']['zip'])+'</p>' if s.get('service') else '''<form>
        <p><label><input type="checkbox" required> Акты и оговорки проверены</label></p>
        <p><label>ЗИП и оговорки <input required maxlength="500" name="zip"></label></p>
        <button>Принять на гарантию</button></form><p id="result"></p>
        <script>document.querySelector('form').onsubmit=async e=>{
          e.preventDefault()
          const res=await fetch(location.pathname+'/accept?agent=service-lead',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({checked:true,zip:e.target.zip.value})})
          if(res.ok)location.reload()
          else document.getElementById('result').textContent='Проверьте статус передачи и заполнение формы'
        }</script>'''
        return HTMLResponse('<meta charset=utf-8><meta name=viewport content="width=device-width"><main style="font:16px system-ui;margin:5%"><h2>Объект на гарантии · С1</h2>'+
            ''.join('<p>'+escape(v)+'</p>' for v in lines)+''.join('<p><a href="?agent=service-lead&doc='+f['id']+'">'+escape(f['name'])+'</a></p>' for f in bundle if f)+control+'</main>',headers={'Cache-Control':'no-store'})
    return summary
