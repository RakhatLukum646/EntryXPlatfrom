"""Step feedback is an append-only record, never a workflow action."""
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core_context import can_see_task
from engine import PROCESS, STAGES, step_of
from service_transport import database


class FeedbackMessage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    task_id: str = Field(min_length=1, max_length=160)
    agent: str = Field(min_length=1, max_length=100)
    request_id: UUID
    problem: str = Field(min_length=1, max_length=6000)
    expected: str = Field(min_length=1, max_length=6000)

    @field_validator('problem', 'expected')
    @classmethod
    def not_blank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('Заполните оба поля')
        return value


def configure_step_feedback(app, auth, crm, engine, lock, path):
    with database(path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS step_feedback('
                   'id TEXT PRIMARY KEY, employee_login TEXT NOT NULL, request_id TEXT NOT NULL, '
                   'created_at TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(employee_login,request_id))')
        db.execute('CREATE INDEX IF NOT EXISTS step_feedback_date ON step_feedback(created_at DESC)')

    def employee(request):
        login = getattr(request.state, 'user', None)
        if not login or login not in auth.users:
            raise HTTPException(401, 'Войдите в приложение')
        return login, auth.users[login]

    def admin(request):
        employee(request)
        if getattr(request.state, 'agents', []) is not None:
            raise HTTPException(403, 'Сообщения о проблемах доступны администратору')

    @app.post('/api/step-feedback', status_code=201)
    def report(value: FeedbackMessage, request: Request):
        login, person = employee(request)
        agents = getattr(request.state, 'agents', [])
        if value.agent not in PROCESS['agents'] or (agents is not None and value.agent not in agents):
            raise HTTPException(403, 'Эта роль вам недоступна')
        with lock:
            row = engine.store.task_row(value.task_id)
            if not row or not can_see_task(engine, value.task_id) or row[4] not in PROCESS['agents'][value.agent]['roles']:
                raise HTTPException(404, 'Шаг не найден среди ваших задач')
            # A retry returns the saved snapshot, even if the deal moved or was deleted meanwhile.
            with database(path) as db:
                old = db.execute('SELECT body FROM step_feedback WHERE employee_login=? AND request_id=?',
                                 (login, str(value.request_id))).fetchone()
            if old:
                saved = json.loads(old[0])
                if any(saved[k] != getattr(value, k) for k in ('task_id', 'agent', 'problem', 'expected')):
                    raise HTTPException(409, 'Это сообщение уже отправлено с другим содержимым')
                return {'id': saved['id'], 'created_at': saved['created_at']}
            try:
                deal = crm.get('opportunities', row[1])
            except Exception:
                raise HTTPException(503, 'Не удалось прочитать сделку. Сообщение не сохранено, попробуйте ещё раз.') from None
            if not deal:
                raise HTTPException(404, 'Сделка не найдена')
            step = step_of(row) or {}
            stage = row[2]
            phase = next((p['name'] for p in PROCESS['phases'] if stage in p['stages']), None)
            record = {'id': str(uuid4()), 'created_at': datetime.now(timezone.utc).isoformat(),
                      'employee_login': login, 'employee_name': person['name'], 'account_id': person.get('account_id'),
                      'agent': value.agent, 'role': row[4], 'role_name': PROCESS['roles'][row[4]]['name'],
                      'deal_id': row[1], 'deal_name': deal.get('name') or row[1],
                      'process': phase or 'Процесс ENTRYX', 'stage': stage,
                      'stage_label': STAGES.get(stage, {}).get('label', stage),
                      'current_stage': deal.get('stage'), 'task_id': row[0], 'step_id': step.get('id'),
                      'card': row[5], 'step_title': step.get('title') or step.get('task') or row[5],
                      'problem': value.problem, 'expected': value.expected}
            with database(path) as db:
                db.execute('INSERT INTO step_feedback VALUES(?,?,?,?,?)',
                           (record['id'], login, str(value.request_id), record['created_at'], json.dumps(record, ensure_ascii=False)))
            return {'id': record['id'], 'created_at': record['created_at']}

    @app.get('/api/step-feedback')
    def reports(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
        admin(request)
        with database(path) as db:
            total = db.execute('SELECT COUNT(*) FROM step_feedback').fetchone()[0]
            rows = db.execute('SELECT body FROM step_feedback ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?',
                              (limit, offset)).fetchall()
        return {'items': [json.loads(r[0]) for r in rows], 'total': total, 'offset': offset, 'limit': limit}

    @app.get('/step-feedback', include_in_schema=False)
    def page(request: Request):
        admin(request)
        return FileResponse(Path(__file__).with_name('static') / 'step-feedback.html', headers={'Cache-Control': 'no-store'})
