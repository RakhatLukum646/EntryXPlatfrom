"""Administrator controls for the actual CRM workflow, using the shared engine lock."""
import logging
import hashlib
import json
from datetime import date
from flow_simulator import Simulation

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from engine import PROCESS, STAGES
from tracker import all_tasks

log = logging.getLogger(__name__)


class StartStage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stage: str = Field(min_length=1, max_length=100)
    expected_stage: str = Field(max_length=100)


class ConfirmStage(StartStage):
    reason: str = Field(min_length=1, max_length=500)
    revision: str
    confirmed: bool


def preview(engine, crm, deal, target):
    did = deal['id']
    sim = Simulation(None, 'preview', 'admin', {**deal, 'stage': target}, date.today())
    try:
        with engine.store.lock:
            if engine.store.db.in_transaction:
                raise HTTPException(409, 'Данные обновляются. Повторите просмотр.')
            engine.store.db.backup(sim.store.db)
        sim.store.db.execute("CREATE TABLE IF NOT EXISTS console_event(id INTEGER PRIMARY KEY,at TEXT,kind TEXT,stage TEXT,step TEXT,text TEXT)")
        def tasks():
            return {i: PROCESS['roles'][role]['name'] + ' · ' + (json.loads(spec or '{}').get('title') or card)
                    for i, role, card, spec in sim.store.db.execute(
                        "SELECT id,role,card,spec FROM task WHERE deal_id=? AND done=0 ORDER BY id", (did,))}
        before = tasks()
        for tid in before:
            sim.crm.data['tasks'][tid] = dict(crm.get('tasks', tid) or {})
        sim.engine.on_deal(sim.deal())
        after = tasks()
        plan = dict(close=sorted(before[i] for i in before.keys()-after.keys()),
                    create=sorted(after[i] for i in after.keys()-before.keys()),
                    stage=STAGES[sim.deal()['stage']]['label'])
        payload = json.dumps([did, deal.get('stage'), target, before, plan], sort_keys=True)
        return dict(plan, revision=hashlib.sha256(payload.encode()).hexdigest())
    finally:
        sim.close()


def configure_live_flow(app, crm, engine, lock, admin):
    def fresh():
        if hasattr(crm, 'refresh'):
            crm.refresh('opportunities')

    def deal_of(identifier):
        deal = crm.get('opportunities', identifier)
        if not deal:
            raise HTTPException(404, 'Сделка не найдена в CRM')
        return deal

    def view(deal):
        key = deal.get('stage')
        phase = next((p['name'] for p in PROCESS['phases'] if key in p['stages']), None)
        return {'id': deal['id'], 'name': deal.get('name') or deal['id'], 'stage': key,
                'stage_label': STAGES.get(key, {}).get('label', key), 'phase': phase}

    @app.get('/api/flow-console/live')
    def catalog(request: Request):
        admin(request)
        with lock:
            try:
                fresh()
                return {'projects': [view(d) for d in crm.list('opportunities')],
                        'stages': [{'key': k, 'label': s['label']} for k, s in STAGES.items()]}
            except Exception:
                log.exception('Unable to load live flow catalog')
                raise HTTPException(503, 'Не удалось загрузить сделки из CRM') from None

    @app.get('/api/flow-console/live/{identifier}')
    def detail(identifier: str, request: Request):
        admin(request)
        with lock:
            try:
                fresh()
                deal = deal_of(identifier)
                return {'project': view(deal),
                        'tasks': [t for t in all_tasks(crm, engine)['tasks'] if t['deal_id'] == identifier],
                        'events': [{'at': a, 'kind': k, 'text': t} for a, k, t in engine.store.events(identifier)]}
            except HTTPException:
                raise
            except Exception:
                log.exception('Unable to read live flow %s', identifier)
                raise HTTPException(503, 'Не удалось прочитать состояние сделки') from None

    @app.post('/api/flow-console/live/{identifier}/preview')
    def plan(identifier: str, value: StartStage, request: Request):
        admin(request)
        with lock:
            fresh()
            deal = deal_of(identifier)
            if value.stage not in STAGES:
                raise HTTPException(422, 'Неизвестный этап')
            if deal.get('stage') != value.expected_stage:
                raise HTTPException(409, 'Этап изменился, перечитайте данные.')
            return preview(engine, crm, deal, value.stage)

    @app.post('/api/flow-console/live/{identifier}/stage')
    def start(identifier: str, value: ConfirmStage, request: Request):
        owner = admin(request)
        if not value.confirmed or not value.reason.strip():
            raise HTTPException(422, 'Подтвердите действие и укажите причину')
        if value.stage not in STAGES:
            raise HTTPException(422, 'Неизвестный этап процесса')
        with lock:
            try:
                fresh()
                deal = deal_of(identifier)
                if deal.get('stage') != value.expected_stage:
                    raise HTTPException(409, 'Этап уже изменился. Обновите сделку и повторите выбор.')
                if preview(engine, crm, deal, value.stage)['revision'] != value.revision:
                    raise HTTPException(409, 'Задачи изменились. Повторите просмотр.')
                changed = deal.get('stage') != value.stage
                if changed:
                    crm.update('opportunities', identifier, {'stage': value.stage})
            except HTTPException:
                raise
            except Exception:
                log.exception('Unable to change live stage %s', identifier)
                raise HTTPException(503, 'Не удалось подтвердить изменение этапа. Обновите состояние сделки перед повтором.') from None
            try:
                if not changed:
                    engine.store.log(identifier, "console", f"{owner}: сверка задач. Причина: {value.reason.strip()}")
                if changed:
                    before = STAGES.get(deal.get('stage'), {}).get('label', deal.get('stage'))
                    engine.store.log(identifier, 'console',
                                     f'{owner}: «{before}» → «{STAGES[value.stage]["label"]}» (пульт этапов). Причина: {value.reason.strip()}')
                engine.on_deal({**deal, 'stage': value.stage})
                current = crm.get('opportunities', identifier)
                fields = engine.crm_fields(identifier, current)
                if fields:
                    crm.update('opportunities', identifier, fields)
                return {'project': view(current), 'changed': changed, 'tasks_synced': True}
            except Exception:
                log.exception('Stage saved, workflow sync failed for %s', identifier)
                return {'changed': changed, 'tasks_synced': False,
                        'warning': 'Этап записан в CRM, но обновление задач не завершилось. Перечитайте данные и нажмите «Сверить задачи этапа».'}
