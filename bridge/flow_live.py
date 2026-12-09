"""Administrator controls for the actual CRM workflow, using the shared engine lock."""
import logging

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from engine import PROCESS, STAGES
from tracker import all_tasks

log = logging.getLogger(__name__)


class StartStage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    stage: str = Field(min_length=1, max_length=100)
    expected_stage: str = Field(max_length=100)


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

    @app.post('/api/flow-console/live/{identifier}/stage')
    def start(identifier: str, value: StartStage, request: Request):
        owner = admin(request)
        if value.stage not in STAGES:
            raise HTTPException(422, 'Неизвестный этап процесса')
        with lock:
            try:
                fresh()
                deal = deal_of(identifier)
                if deal.get('stage') != value.expected_stage:
                    raise HTTPException(409, 'Этап уже изменился. Обновите сделку и повторите выбор.')
                changed = deal.get('stage') != value.stage
                if changed:
                    crm.update('opportunities', identifier, {'stage': value.stage})
            except HTTPException:
                raise
            except Exception:
                log.exception('Unable to change live stage %s', identifier)
                raise HTTPException(503, 'Не удалось подтвердить изменение этапа. Обновите состояние сделки перед повтором.') from None
            try:
                if changed:
                    before = STAGES.get(deal.get('stage'), {}).get('label', deal.get('stage'))
                    engine.store.log(identifier, 'console',
                                     f'{owner}: «{before}» → «{STAGES[value.stage]["label"]}» (пульт этапов)')
                engine.on_deal({**deal, 'stage': value.stage})
                current = crm.get('opportunities', identifier)
                fields = engine.crm_fields(identifier, current)
                if fields:
                    crm.update('opportunities', identifier, fields)
                return {'project': view(current), 'changed': changed, 'tasks_synced': True}
            except Exception:
                log.exception('Stage saved, workflow sync failed for %s', identifier)
                return {'changed': changed, 'tasks_synced': False,
                        'warning': 'Этап записан в CRM, но обновление задач не завершилось. Обновите состояние и нажмите «Обновить задачи».'}
