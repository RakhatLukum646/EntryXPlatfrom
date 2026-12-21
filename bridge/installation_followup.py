"""Durable, role-scoped installation notices and C1 delivery. Local time is Kazakhstan."""
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from core_context import can_see_deal
from installation_warranty import RemoteRegistry, transfer
from service_business import ServiceBusiness

TZ = timezone(timedelta(hours=5))
TEAM = 'montazh manager pto zakupka priemka rukovoditel'
ROUTES = {
 'override': ('montazh foreman',2,'Опердир согласовал старт без оплаты'),
 'shortage':('montazh',5,'Бригадир нашёл расхождение при приёмке'),
 'resolve':('foreman',5,'Повторите сверку поставки'),
 'transfer':('priemka',10,'Выдайте фурнитуру и ЗИП по акту'),
 'supply':('foreman',6,'Фурнитура передана. Откройте план дверей'),
 'invoice':('manager',14,'Заполните поля гарантии'),
 'layout': ('montazh',2,'Раскладка подтверждена. Проверьте условия выхода'),
 'start': ('foreman montazh',4,'Разрешён выход. Проведите инструктаж и приёмку'),
 'first': ('foreman montazh',5,'Подтвердите передачу бригаде'),
 'accept': ('montazh foreman',6,'Бригада приняла объект. Откройте план дверей'),
 'day': ('foreman',7,'Смена закрыта. Подготовьте промежуточный акт'),
 'daily': ('montazh foreman',7,'Акт принят. Подтвердите упаковку'),
 'defect': ('zakupka',9,'Дефект при вскрытии. Отправьте рекламацию заводу'),
 'claim': ('montazh foreman',9,'Обновлён ответ по рекламации'),
 'request': ('montazh',10,'Новый запрос фурнитуры'),
 'route': ('priemka',10,'Подготовьте фурнитуру и акт выдачи'),
 'issue': ('montazh foreman',10,'Фурнитура выдана'),
 'schedule': ('montazh foreman',11,'Назначена комиссия'),
 'commission': ('montazh pto',11,'Акт комиссии принят'),
 'lift': (TEAM,13,'Двери подняты. ПТО готовит комплект сдачи'),
 'submit': ('manager',14,'Заполните АВР и условия гарантии'),
 'terms': ('montazh',15,'Соберите подписи на бумаге'),
 'sign': ('pto',16,'Проверьте сканы сдачи'),
 'finish': (TEAM,17,'Объект сдан. Комплект передаётся в сервис'),
 'service': ('montazh pto',17,'Руководитель сервиса принял гарантию'),
 'stop': ('montazh foreman',2,'Монтаж приостановлен'),
 'resume': ('montazh foreman',6,'Монтаж возобновлён')
}
OWNERS={'submit':('pto',13,'комплект сдачи'),'terms':('manager',14,'АВР и гарантия'),
        'sign':('montazh',15,'подписание'),'finish':('pto',16,'проверка комплекта'),
        'service':('service-lead',17,'приём объекта на гарантию')}


def reminders(s, now):
    if s.get('stop'):
        return
    today=now.date()
    pending=s.get('pending')
    if pending:
        due=date.fromisoformat(s['days'][pending]['due'])
        if today>due or today==due and now.hour>=18:
            yield 'act:'+pending,'foreman',7,'Нет промежуточного акта за '+pending
        if today>due:
            yield 'act-lead:'+pending,'montazh',7,'Второй день нет акта за '+pending
    if s.get('next') in OWNERS:
        op=s['next']
        role,screen,label=OWNERS[op]
        due=date.fromisoformat(s['due'])
        if today>due:
            yield 'late:'+op,role,screen,'Просрочено · '+label+' до '+str(due)
        if today>=due+timedelta(days=3):
            yield 'coo:'+op,'rukovoditel',screen,'Просрочка от трёх дней · '+label+' до '+str(due)
    for key,task in s['tickets'].items():
        if task['next']=='claim':
            age=(today-date.fromisoformat(task['created'])).days
            if age>=3:yield 'claim:'+key,'zakupka',9,'Проверьте ответ завода по рекламации № '+key
            if age>5:yield 'claim-coo:'+key,'rukovoditel',9,'Нет решения завода более пяти дней · № '+key
        if task['next'] in ('route','issue') and task['need']<str(today):
            yield 'hardware:'+key,'priemka' if task['next']=='issue' else 'montazh',10,'Просрочена выдача фурнитуры · № '+key
        if task['next']=='commission' and task['day']<str(today):
            yield 'commission:'+key,'montazh',11,'Нет акта комиссии · № '+key


class Followup:
    def __init__(self, store, service, root):
        self.store=store
        self.db=store.db
        self.root=Path(root)
        self.service=service
        self.lock=threading.Lock()
        self.last=0
        with store.lock,self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS install_notice(
                 deal TEXT, code TEXT, audience TEXT, screen INTEGER, message TEXT,
                 at TEXT, training INTEGER, active INTEGER DEFAULT 1, PRIMARY KEY(deal,code));
                CREATE TABLE IF NOT EXISTS install_seen(
                 deal TEXT, code TEXT, login TEXT, PRIMARY KEY(deal,code,login));
                CREATE TABLE IF NOT EXISTS install_delivery(
                 deal TEXT PRIMARY KEY, result TEXT, retry REAL, attempts INTEGER);
            """)

    def notice(self, key, s, code, audience, screen, msg, at):
        self.db.execute('INSERT OR IGNORE INTO install_notice VALUES(?,?,?,?,?,?,?,1)',
                        (key,code,audience,screen,msg,at,int(bool(s.get('demo')))))

    def event(self,key,s,event):
        op=event['action']
        if op in ROUTES:
            roles,screen,msg=ROUTES[op]
            data=event['data']
            if s.get('manual'):
                roles,msg={
                    'transfer':('montazh foreman','Бригада приступила к монтажу'),
                    'daily':('foreman montazh','Акт и фотографии приняты'),
                    'request':('priemka','Выдайте фурнитуру по акту'),
                    'lift':(TEAM,'Монтаж завершён. ПТО готовит документы сдачи'),
                }.get(op,(roles,msg))
            if op=='claim':msg+=' · '+data['reply']
            if op=='day':msg+=' до '+s['days'][data['day']]['due']
            if data.get('door'):msg+=' · '+data['door']
            if op=='schedule':msg+=' · '+data['day']
            if op=='accept' and (data['received']!=len(s['doors']) or data['fittings']!=s['hardware']):
                msg+=' · есть расхождение по акту'
            self.notice(key,s,'event:'+str(event['version']),roles,screen,msg,event['at'])
        if op=='service':
            self.db.execute("UPDATE install_notice SET active=0 WHERE deal=? AND code='delivered'",(key,))
        self.deadlines(key,s,datetime.fromisoformat(event['at']))

    def deadlines(self,key,s,now):
        active=list(reminders(s,now))
        previous={r[0] for r in self.db.execute("SELECT code FROM install_notice WHERE deal=? AND code LIKE 'due:%' AND active=1",(key,))}
        for stale in previous-{'due:'+r[0] for r in active}:
            self.db.execute('UPDATE install_notice SET active=0 WHERE deal=? AND code=?',(key,stale))
        for code,roles,screen,msg in active:
            self.notice(key,s,'due:'+code,roles,screen,msg,now.isoformat(timespec='seconds'))
            self.db.execute('UPDATE install_notice SET active=1,audience=? WHERE deal=? AND code=? AND (active=0 OR audience!=?)',(roles,key,'due:'+code,roles))

    def sandbox(self):
        paths=self.db.execute('PRAGMA database_list').fetchall()
        directory=Path(paths[0][2]).parent if paths and paths[0][2] else self.root
        return ServiceBusiness(directory/'service-installation-demo.db')

    def result(self,key):
        with self.store.lock:
            row=self.db.execute('SELECT result FROM install_delivery WHERE deal=?',(key,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def deliver(self,key,s,deal,now):
        with self.store.lock:
            row=self.db.execute('SELECT result,retry,attempts FROM install_delivery WHERE deal=?',(key,)).fetchone()
        if row and (row[0] or row[1]>time.time()):return
        attempts=(row[2] if row else 0)+1
        try:
            if s.get('demo'):
                registry=self.sandbox()
            else:
                registry=self.service.business
                if hasattr(registry,'gateway'):
                    registry=RemoteRegistry(registry.gateway)
            result=transfer(registry,deal,s,self.store,self.root)
        except Exception as exc:
            logging.warning('C1 delivery pending for %s (%s)',key,type(exc).__name__)
            with self.store.lock,self.db:
                self.db.execute('INSERT OR REPLACE INTO install_delivery VALUES(?,NULL,?,?)',
                                (key,time.time()+min(900,30*2**min(5,attempts-1)),attempts))
                self.notice(key,s,'failure','pto rukovoditel',17,'Сервис не подтвердил С1. Сверьте договор и акты, повтор автоматический',now.isoformat())
            return
        with self.store.lock,self.db:
            self.db.execute('INSERT OR REPLACE INTO install_delivery VALUES(?,?,0,?)',(key,json.dumps(result),attempts))
            self.db.execute("UPDATE install_notice SET active=0 WHERE deal=? AND code='failure'",(key,))
            self.notice(key,s,'delivered','service-lead',17,'Объект на гарантии · проверьте акты сдачи и ЗИП',now.isoformat())
            if s.get('service'):
                self.db.execute("UPDATE install_notice SET active=0 WHERE deal=? AND code='delivered'",(key,))

    def tick(self,deals,force=False):
        if not self.lock.acquire(blocking=False):return
        try:
            if not force and time.monotonic()-self.last<30:return
            if not force:self.last=time.monotonic()
            now=datetime.now(TZ)
            by_id={d['id']:d for d in deals}
            with self.store.lock:
                rows=self.db.execute('SELECT deal,body FROM installation_state').fetchall()
            for key,body in rows:
                deal=by_id.get(key)
                if not deal:continue
                try:
                    s=json.loads(body)
                    with self.store.lock,self.db:
                        current=self.db.execute('SELECT body FROM installation_state WHERE deal=?',(key,)).fetchone()
                        if not current or current[0]!=body:continue
                        if s.get('demo') and not self.db.execute('SELECT 1 FROM install_notice WHERE deal=? LIMIT 1',(key,)).fetchone():
                            for row in self.db.execute('SELECT body FROM installation_log WHERE deal=? ORDER BY version',(key,)).fetchall():
                                self.event(key,s,json.loads(row[0]))
                        self.deadlines(key,s,now)
                    if s.get('handover'):
                        self.deliver(key,s,deal,now)
                except Exception:
                    logging.exception('Installation follow-up failed for %s',key)
        finally:
            self.lock.release()

    def notices(self,request,key=None,lead=False):
        admin=request.state.agents is None
        login=request.state.user
        roles={'service-lead'} if lead else set(request.state.agents or [])
        with self.store.lock:
            rows=self.db.execute("""SELECT n.deal,n.code,n.audience,n.screen,n.message,n.at,n.training,n.active,r.login
                FROM install_notice n LEFT JOIN install_seen r ON n.deal=r.deal AND n.code=r.code AND r.login=?
                WHERE (? IS NULL OR n.deal=?) ORDER BY n.at DESC,n.rowid DESC""",(login,key,key)).fetchall()
        visible={}
        for deal,code,audience,screen,msg,at,training,active,seen in rows:
            targets=audience.split()
            if lead and 'service-lead' not in targets:continue
            if training and not admin:continue
            if not (admin or roles.intersection(targets)):continue
            if not lead and not admin:
                if deal not in visible:visible[deal]=can_see_deal(self.store_engine,deal)
                if not visible[deal]:continue
            if not key and (not active or seen or training):continue
            href=('/service-install/'+deal+'?agent=service-lead' if lead or audience=='service-lead'
                  else '/installation?deal_id='+deal+('#17' if screen==17 else ''))
            yield dict(deal=deal,code=code,roles=targets,screen=screen,text=msg,at=at,
                       active=bool(active),seen=bool(seen),training=bool(training),href=href)
    def connect(self,app,engine,crm,project,read):
        self.store_engine=engine

        @app.get('/api/installation-notices')
        @app.get('/service-install-notices')
        def inbox(request:Request):
            lead=request.url.path.startswith('/service-')
            if lead and getattr(request.state,'service_view',{}).get('role')!='lead':
                raise HTTPException(403)
            if os.getenv('INSTALL_ENABLED')=='1':
                with self.store.lock,self.db:
                    now=datetime.now(TZ)
                    for deal,body in self.db.execute('SELECT deal,body FROM installation_state').fetchall():
                        state=json.loads(body)
                        if state.get('manual'): self.deadlines(deal,state,now)
            messages=list(self.notices(request,lead=lead))
            if messages:
                names={d['id']:d.get('name') for d in crm.list('opportunities')}
                messages=[dict(m,name=names[m['deal']]) for m in messages if m['deal'] in names]
            return dict(items=messages)

        @app.post('/api/installation/{deal_id}/seen')
        @app.post('/service-install/{deal_id}/seen')
        def seen(request:Request,deal_id:str,code:str):
            lead=request.url.path.startswith('/service-')
            if lead:
                if getattr(request.state,'service_view',{}).get('role')!='lead':raise HTTPException(403)
            else:project(request,deal_id)
            if not any(n['code']==code for n in self.notices(request,deal_id,lead)):raise HTTPException(404)
            with self.store.lock,self.db:
                self.db.execute('INSERT OR IGNORE INTO install_seen VALUES(?,?,?)',(deal_id,code,request.state.user))
            return {'ok':True}

        @app.get('/api/installation/{deal_id}/training-service')
        def demo_record(request:Request,deal_id:str,doc:str=''):
            if request.state.agents is not None:raise HTTPException(403)
            with self.store.lock:s=read(deal_id)
            if not s.get('demo'):raise HTTPException(404)
            result=self.result(deal_id)
            if not result:raise HTTPException(404,'Сервис ещё не принял комплект')
            repository=self.sandbox()
            obj=repository.object(result['id'])
            if not obj or obj['core_deal_id']!=deal_id:raise HTTPException(404)
            if not doc:return obj
            with repository.connect() as db:
                row=db.execute('SELECT path,name FROM service_contract_files WHERE id=? AND object_id=?',(doc,obj['id'])).fetchone()
            if not row:raise HTTPException(404)
            return FileResponse(row['path'],filename=row['name'],headers={'Cache-Control':'no-store'})

        @app.get('/api/installation/{deal_id}/training-reminders')
        def preview(request:Request,deal_id:str):
            if request.state.agents is not None:raise HTTPException(403)
            with self.store.lock:
                s=read(deal_id)
                events=self.db.execute('SELECT body FROM installation_log WHERE deal=? ORDER BY version',(deal_id,)).fetchall()
            if not s.get('demo'):raise HTTPException(404)
            results=[]
            def sample(label,state,due,days):
                stamp=datetime.fromisoformat(due+'T18:00:00+05:00')+timedelta(days=days)
                for code,role,screen,text in reminders(state,stamp):
                    results.append(dict(scenario=label,at=stamp.isoformat(),code=code,role=role,text=text))
            for day,shift in s['days'].items():
                for n in (0,1):
                    sample('Акт не загружен',dict(pending=day,days=s['days'],tickets={}),shift['due'],n)
            for row in events:
                event=json.loads(row[0])
                if event['action']=='lift':
                    from business_calendar import add_bank_days
                    due=str(add_bank_days(date.fromisoformat(event['at'][:10]),int(os.getenv('INSTALL_STEP_DAYS','5'))))
                    for n in (1,3):
                        sample('ПТО не сдал комплект',dict(next='submit',due=due,tickets={}),due,n)
            return {'simulation':True,'items':results}
