"""Minimal aggregate feed for the local MCP connector. No raw CRM fields in responses."""
import hashlib
import json
import re
import secrets
import time
from collections import Counter
from datetime import datetime
from typing import Literal

from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from engine import BUSINESS_TZ, PROCESS, STAGES
from entryx_reports import PERIODS, admin
from report_data import Snapshot
from report_money import summary
from report_people import stats
from report_quality import quality
from report_supply import logistics

PATH = '/api/analytics-reader/summary'
KEYS = '/api/analytics-reader/key'
TEST = re.compile(r'демо|тест|учеб|demo|test|training|sandbox', re.I)
TTL = 90 * 86400


def aggregate(engine, deals, days, scope):
    now = datetime.now(BUSINESS_TZ)
    selected, marked = [], 0
    for d in deals:
        flag = bool(TEST.search(d.get('name') or ''))
        marked += int(flag)
        if scope == 'all' or flag == (scope == 'marked'):
            selected.append(d)
    s = Snapshot(engine, selected, now, days)
    orders = list(s.deals.values())
    closed = [d for d in orders if d['finished'] and not d['presale']]
    current = [t for t in s.tasks if t['pending'] or s.inside(t['closed'])]
    tasks = stats(current)
    roles = {}
    for role, spec in PROCESS['roles'].items():
        rows = [t for t in current if t['role'] == role]
        if rows:
            roles[spec['name']] = dict(open_now=sum(t['pending'] for t in rows),
                                       late_now=sum(bool(t['pending'] and t['late']) for t in rows),
                                       closed=sum(bool(t['closed']) for t in rows))
    shipping = logistics(s,'')['k']
    q = quality(s,'')
    issues = list(s.period_facts('issue','claim'))
    with engine.store.lock:
        db = engine.store.db
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='installation_state'").fetchone()
        states = [json.loads(body) for key,body in db.execute('SELECT deal,body FROM installation_state')
                  if key in s.deals] if exists else []
    def values(tiles, labels):
        return {label: None if tile['v']=='—' else tile['v'] for label,tile in zip(labels,tiles,strict=True)}
    stages = Counter(STAGES[d['stage']]['label'] for d in orders)
    return dict(
        as_of=now.isoformat(timespec='seconds'), period_start=s.start.date().isoformat(), days=days,
        scope=scope, crm_total=len(deals), marked_total=marked, included=len(orders),
        unknown_stage=len(selected)-len(orders),
        caveat='Маркировка по названию. unmarked не гарантирует реальные данные. null — нет данных, не ноль. Текущие остатки не ограничены периодом.',
        people=dict(closed=tasks['count'],open_now=sum(t['pending'] for t in current),
                    overdue_now=tasks['late_now'],without_timing_now=sum(t['pending'] and t['late'] is None for t in current),
                    on_time_pct=tasks['ontime'],median_hours=tasks['median'],p90_hours=tasks['p90'],by_role=roles),
        deals=dict(stages_now=dict(stages),active_supply_now=sum(d['active'] for d in orders),
                   awaiting_payment_now=sum(d['stage']=='OZHIDAET_OPLATU' for d in orders),
                   stalled_now=sum(bool(d['active'] and d['stuck']) for d in orders),
                   closed_supply_period=summary(closed),
                   paid_missing_amount=sum(d['stage']=='OPLACHENO' and d['price'] is None for d in closed)),
        logistics=values(shipping,['trips','shipping_per_door','on_time_dispatch','median_days','unloading_per_door']),
        quality=dict(**values(q['k'],['losses','issues','on_time_in_full','claims_per_100_doors','caught_before_dispatch']),
                     issue_records=len(issues),open_records=sum(not x.get('resolved') for x in issues),
                     claim_records=sum(x['kind']=='claim' for x in issues)),
        installation=dict(tracked=len(states),in_progress=sum(x.get('stage')==5 for x in states),
                          handed_over=sum(bool(x.get('handover')) for x in states),
                          awaiting_act=sum(bool(x.get('pending')) for x in states),
                          installed_doors=sum(len(x['done']) for x in states),
                          planned_doors=sum(len(x['doors']) for x in states),
                          training=sum(bool(x.get('demo')) for x in states)))


def configure_reader(app, engine, crm, auth):
    store = engine.store
    with store.lock, store.db:
        store.db.execute("""CREATE TABLE IF NOT EXISTS analytics_reader(
            owner TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, version TEXT NOT NULL, expires INTEGER NOT NULL)""")

    @app.post(KEYS)
    def issue(request: Request):
        admin(request)
        owner = request.state.user
        token = secrets.token_urlsafe(40)
        expires = int(time.time())+TTL
        with store.lock, store.db:
            store.db.execute("INSERT OR REPLACE INTO analytics_reader VALUES(?,?,?,?)",
                             (owner,hashlib.sha256(token.encode()).hexdigest(),auth.users[owner]['session_version'],expires))
        return JSONResponse(dict(token=token,expires=expires),headers={'Cache-Control':'no-store'})

    @app.delete(KEYS)
    def revoke(request: Request):
        admin(request)
        with store.lock, store.db:
            store.db.execute('DELETE FROM analytics_reader WHERE owner=?',(request.state.user,))
        return {'revoked':True}

    @app.get(PATH)
    def read(request: Request, days:int=30,scope:Literal['marked','unmarked','all']='unmarked'):
        header=request.headers.get('authorization','')
        if not header.startswith('Bearer '):
            raise HTTPException(401,'Нужен ключ аналитики')
        digest=hashlib.sha256(header[7:].encode()).hexdigest()
        with store.lock:
            row=store.db.execute('SELECT owner,version FROM analytics_reader WHERE digest=? AND expires>?',
                                 (digest,int(time.time()))).fetchone()
        if not row:
            raise HTTPException(401,'Ключ отсутствует или истёк')
        auth.refresh()
        owner=auth.users.get(row[0])
        if not owner or owner.get('agents',[]) is not None or owner.get('session_version')!=row[1]:
            raise HTTPException(403,'Доступ отозван')
        if days not in PERIODS:
            raise HTTPException(422,'Неизвестный период')
        return JSONResponse(aggregate(engine,crm.list('opportunities'),days,scope),headers={'Cache-Control':'no-store'})
