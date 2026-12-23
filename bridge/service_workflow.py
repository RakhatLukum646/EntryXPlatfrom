"""Persistent service assignments and audit trail, keyed by the DoorApp request UUID."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator


class VisitCommand(BaseModel):
    id: UUID
    action: Literal['accept', 'assign', 'start', 'problem', 'return', 'close']
    version: int = Field(ge=0)
    assignee_id: UUID | None = None
    visit_at: datetime | None = None
    defect: str = Field(default='', max_length=240)
    work_plan: str = Field(default='', max_length=2000)
    tools: str = Field(default='', max_length=500)
    helper: bool = False
    reason: str = Field(default='', max_length=2000)

    @field_validator('visit_at')
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError('Укажите время выезда с часовым поясом')
        return value


class ServiceWorkflow:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS service_visits(
            request_id TEXT PRIMARY KEY, data TEXT NOT NULL, version INTEGER NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS service_visit_events(
            id TEXT PRIMARY KEY, request_id TEXT NOT NULL, actor TEXT NOT NULL,
            fingerprint TEXT NOT NULL, body TEXT NOT NULL, at TEXT NOT NULL,
            synced INTEGER NOT NULL DEFAULT 0)''')
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, request_id):
        with self.connect() as db:
            row = db.execute('SELECT data FROM service_visits WHERE request_id=?', [str(request_id)]).fetchone()
            return json.loads(row['data']) if row else None

    def get_many(self, request_ids):
        ids = [str(i) for i in request_ids]
        if not ids:
            return {}
        with self.connect() as db:
            rows = db.execute('SELECT request_id,data FROM service_visits WHERE request_id IN ('
                              + ','.join('?' * len(ids)) + ')', ids).fetchall()
        return {row['request_id']: json.loads(row['data']) for row in rows}

    def assigned_ids(self, profile_id):
        with self.connect() as db:
            rows = db.execute('SELECT request_id,data FROM service_visits').fetchall()
            return [r['request_id'] for r in rows if json.loads(r['data']).get('assignee_id') == profile_id]

    def managed_ids(self):
        with self.connect() as db:
            return [r['request_id'] for r in db.execute('SELECT request_id FROM service_visits')]

    def history(self, request_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id,actor,body,at,synced FROM service_visit_events WHERE request_id=? ORDER BY at,id', [str(request_id)])]

    def repeat(self, request_id, command, person):
        with self.connect() as db:
            event = db.execute('SELECT * FROM service_visit_events WHERE id=?', [str(command.id)]).fetchone()
            if not event:
                return None
            if event['request_id'] != str(request_id) or event['actor'] != person['login'] or event['fingerprint'] != command.model_dump_json():
                raise HTTPException(409, 'Идентификатор действия уже использован')
            return self.get(request_id)

    def change(self, request_id, command, person, assignee=None, before_commit=None):
        """CAS, command idempotency, state and audit event commit in one local transaction."""
        request_id, event_id = str(request_id), str(command.id)
        fingerprint = command.model_dump_json()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM service_visit_events WHERE id=?', [event_id]).fetchone()
            if previous:
                if previous['request_id'] != request_id or previous['actor'] != person['login'] or previous['fingerprint'] != fingerprint:
                    raise HTTPException(409, 'Идентификатор действия уже использован')
                return json.loads(db.execute('SELECT data FROM service_visits WHERE request_id=?', [request_id]).fetchone()['data'])
            row = db.execute('SELECT data,version FROM service_visits WHERE request_id=?', [request_id]).fetchone()
            data = json.loads(row['data']) if row else {'phase': 'new', 'version': 0}
            if data['version'] != command.version:
                raise HTTPException(409, 'Назначение уже изменилось. Обновите карточку.')
            phase, action = data['phase'], command.action
            if person['role'] == 'technician':
                if data.get('assignee_id') != person['profile_id']:
                    raise HTTPException(404, 'Заявка не найдена')
                if action not in {'start', 'problem'}:
                    raise HTTPException(403, 'Действие доступно руководителю')
            now = datetime.now(timezone.utc).isoformat()
            if action == 'accept':
                if phase != 'new':
                    raise HTTPException(409, 'Заявка уже принята')
                data.update(phase='accepted', accepted_by=person['name'], accepted_at=now)
                body = 'Заявка принята в сервис'
            elif action == 'assign':
                if phase in {'completed', 'closed'}:
                    raise HTTPException(409, 'Сначала верните заявку в работу')
                if not assignee or not command.visit_at or not command.work_plan.strip():
                    raise HTTPException(422, 'Выберите исполнителя, время и описание работы')
                data.update(phase='assigned', assignee_id=str(command.assignee_id), assignee_name=assignee['full_name'],
                            visit_at=command.visit_at.isoformat(), work_plan=command.work_plan.strip(), tools=command.tools.strip(),
                            helper=command.helper, defect=command.defect.strip(), assigned_by=person['name'], assigned_at=now)
                body = f"Назначен {assignee['full_name']}; выезд {command.visit_at.isoformat()}. Работа: {command.work_plan.strip()}"
            elif action == 'start':
                if phase not in {'assigned', 'problem'}:
                    raise HTTPException(409, 'Выезд ещё не назначен или уже завершён')
                data.update(phase='working', started_at=now, problem=None)
                body = 'Исполнитель начал работу'
            elif action == 'problem':
                if phase not in {'assigned', 'working', 'problem'} or not command.reason.strip():
                    raise HTTPException(422, 'Опишите проблему по текущему выезду')
                data.update(phase='problem', problem=command.reason.strip())
                body = 'Проблема на выезде: ' + command.reason.strip()
            elif action == 'return':
                if phase not in {'completed', 'closed'} or not command.reason.strip():
                    raise HTTPException(422, 'Укажите причину возврата завершённой заявки')
                data.update(phase='assigned' if data.get('assignee_id') else 'accepted', return_reason=command.reason.strip())
                body = 'Возвращено в работу: ' + command.reason.strip()
            elif action == 'close':
                if phase != 'completed':
                    raise HTTPException(409, 'Нет завершённого отчёта для проверки')
                data.update(phase='closed', reviewed_by=person['name'], reviewed_at=now)
                body = 'Руководитель проверил отчёт и закрыл заявку'
            else:
                raise HTTPException(422, 'Неизвестное действие')
            data.update(version=data['version'] + 1, updated_at=now)
            if before_commit:
                before_commit()
            db.execute('INSERT INTO service_visits VALUES(?,?,?) ON CONFLICT(request_id) DO UPDATE SET data=excluded.data,version=excluded.version',
                       [request_id, json.dumps(data, ensure_ascii=False), data['version']])
            db.execute('INSERT INTO service_visit_events(id,request_id,actor,fingerprint,body,at) VALUES(?,?,?,?,?,?)',
                       [event_id, request_id, person['login'], fingerprint, person['name'] + ': ' + body, now])
            return data

    def complete(self, request_id, report_id, person, expected_assignee=None):
        """Called only after the native Supabase report was persisted successfully."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT data FROM service_visits WHERE request_id=?', [str(request_id)]).fetchone()
            if not row:
                return None
            data = json.loads(row['data'])
            if data.get('report_id') == str(report_id):
                return data
            if expected_assignee and data.get('assignee_id') != expected_assignee:
                raise HTTPException(409, 'Исполнитель изменился во время отправки отчёта; отчёт сохранён, сообщите руководителю')
            if data['phase'] not in {'assigned', 'working', 'problem'}:
                raise HTTPException(409, 'Назначение уже изменилось; отчёт сохранён в истории')
            data.update(phase='completed', report_id=str(report_id), completed_at=datetime.now(timezone.utc).isoformat(),
                        completed_by=person['name'], version=data['version']+1)
            db.execute('UPDATE service_visits SET data=?,version=? WHERE request_id=?', [json.dumps(data, ensure_ascii=False), data['version'], str(request_id)])
            return data

    def flush_history(self, client, request_id):
        """Durable outbox: history failures can be retried without duplicate events."""
        try:
            with self.connect() as db:
                pending = db.execute('SELECT * FROM service_visit_events WHERE request_id=? AND synced=0 ORDER BY at,id', [str(request_id)]).fetchall()
                for event in pending:
                    have = client.call('GET', 'request_history', params={'id': 'eq.'+event['id'], 'select': 'id'})
                    if not have:
                        client.call('POST', 'request_history', body={'id': event['id'], 'request_id': str(request_id), 'kind': 'comment',
                                    'body': event['body'], 'actor_name': event['actor'], 'media_paths': [], 'media_kinds': [],
                                    'event_key': 'entryx-visit:'+event['id'], 'created_at': event['at']})
                    db.execute('UPDATE service_visit_events SET synced=1 WHERE id=?', [event['id']])
            return True
        except HTTPException:
            return False
