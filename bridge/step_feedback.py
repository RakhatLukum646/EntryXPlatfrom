"""Step feedback is an append-only record, never a workflow action.

Сообщение сотрудника не меняется. Комментарий и статус администратора лежат рядом, в step_feedback_note
(правка Юсупа 18.12: таблица с комментарием прямо в строке)."""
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


STATUSES = {'new': 'Новое', 'in_work': 'В работе', 'fixed': 'Исправлено'}


class FeedbackNote(BaseModel):
    assignee: str = Field(default="", max_length=160)
    model_config = ConfigDict(extra='forbid')
    comment: str = Field(default='', max_length=4000)
    status: str = Field(default='new', pattern='^(new|in_work|fixed)$')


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
        db.execute('CREATE TABLE IF NOT EXISTS step_feedback_note('
                   'feedback_id TEXT PRIMARY KEY REFERENCES step_feedback(id), comment TEXT NOT NULL DEFAULT \'\', '
                   'status TEXT NOT NULL DEFAULT \'new\', updated_at TEXT NOT NULL, updated_by TEXT NOT NULL)')

        if 'assignee' not in {r[1] for r in db.execute("pragma table_info(step_feedback_note)")}:
            db.execute("ALTER TABLE step_feedback_note ADD COLUMN assignee TEXT NOT NULL DEFAULT ''")
        db.execute("CREATE TABLE IF NOT EXISTS feedback_notice(id TEXT PRIMARY KEY, feedback_id TEXT, login TEXT)")

    def employee(request):
        login = getattr(request.state, 'user', None)
        if not login or login not in auth.users:
            raise HTTPException(401, 'Войдите в приложение')
        return login, auth.users[login]

    def admin(request):
        employee(request)
        if getattr(request.state, 'agents', []) is not None:
            raise HTTPException(403, 'Сообщения о проблемах доступны администратору')

    @app.get('/api/step-feedback/notices')
    def notices(request: Request):
        login, _ = employee(request)
        with database(path) as db:
            rows = db.execute("SELECT n.id,f.body FROM feedback_notice n JOIN step_feedback f ON f.id=n.feedback_id WHERE n.login=?", (login,)).fetchall()
        return [dict(id=i, deal=json.loads(body)['deal_name'], step=json.loads(body)['step_title']) for i,body in rows]

    @app.delete('/api/step-feedback/notices/{nid}')
    def dismiss(nid: str, request: Request):
        login, _ = employee(request)
        with database(path) as db:
            db.execute("DELETE FROM feedback_notice WHERE login=? AND id=?", (login,nid))
        return {'ok':True}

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

    @app.get('/api/step-feedback/all')
    def table(request: Request):
        """Все сообщения с комментариями — для таблицы: сортировка и фильтры работают на странице."""
        admin(request)
        with database(path) as db:
            rows = db.execute('SELECT f.body, n.comment, n.status, n.updated_at, n.updated_by,n.assignee FROM step_feedback f '
                              'LEFT JOIN step_feedback_note n ON n.feedback_id=f.id ORDER BY f.created_at DESC, f.id DESC').fetchall()
        return {'items': [{**json.loads(body), 'comment': comment or '', 'status': status or 'new',
                           'note_updated_at': updated_at, 'note_updated_by': updated_by, 'assignee': assignee or ''}
                          for body, comment, status, updated_at, updated_by, assignee in rows],
                'people': {k:v.get('name') or k for k,v in auth.users.items()},
                'statuses': STATUSES}

    @app.put('/api/step-feedback/{feedback_id}/note')
    def note(feedback_id: str, value: FeedbackNote, request: Request):
        admin(request)
        login = getattr(request.state, 'user', '')
        moment = datetime.now(timezone.utc).isoformat()
        with database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT f.employee_login,n.status,n.assignee FROM step_feedback f LEFT JOIN step_feedback_note n ON f.id=n.feedback_id WHERE f.id=?", (feedback_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Сообщение не найдено')
            if value.assignee and value.assignee not in auth.users and value.assignee != row[2]:
                raise HTTPException(422, 'Сотрудник не найден')
            if row[1] != value.status:
                db.execute('DELETE FROM feedback_notice WHERE feedback_id=?', (feedback_id,))
                if value.status == 'fixed':
                    db.execute('INSERT INTO feedback_notice VALUES(?,?,?)', (str(uuid4()),feedback_id,row[0]))
            db.execute('INSERT INTO step_feedback_note VALUES(?,?,?,?,?,?) ON CONFLICT(feedback_id) DO UPDATE SET assignee=excluded.assignee, '
                       'comment=excluded.comment, status=excluded.status, updated_at=excluded.updated_at, updated_by=excluded.updated_by',
                       (feedback_id, value.comment.strip(), value.status, moment, login, value.assignee))
        return {'assignee': value.assignee, 'comment': value.comment.strip(), 'status': value.status, 'note_updated_at': moment, 'note_updated_by': login}

    @app.get('/step-feedback', include_in_schema=False)
    def page(request: Request):
        admin(request)
        return FileResponse(Path(__file__).with_name('static') / 'step-feedback.html', headers={'Cache-Control': 'no-store'})
