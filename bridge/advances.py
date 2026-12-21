"""Persistent advance requests and their approval trail."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

MAX_FILE = 10 * 1024 * 1024
MAX_TOTAL = 30 * 1024 * 1024
APPROVERS = {0: 'rukovoditel', 1: 'finance', 2: 'finance'}


class Action(BaseModel):
    action: str
    comment: str = Field(default='', max_length=2000)
    version: int = Field(ge=0)


class AdvanceStore:
    def __init__(self, path: Path):
        self.path = path
        self.files_dir = path.parent / 'advances' / 'files'
        self.files_dir.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS advance (
                    id TEXT PRIMARY KEY, number INTEGER UNIQUE, author TEXT NOT NULL,
                    author_name TEXT NOT NULL, amount_cents INTEGER NOT NULL,
                    purpose TEXT NOT NULL, due TEXT NOT NULL, created TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active', step INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS advance_decision (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, advance_id TEXT NOT NULL REFERENCES advance(id),
                    step INTEGER NOT NULL, actor TEXT NOT NULL, actor_name TEXT NOT NULL,
                    action TEXT NOT NULL, comment TEXT NOT NULL, at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS advance_file (
                    id TEXT PRIMARY KEY, advance_id TEXT NOT NULL REFERENCES advance(id),
                    name TEXT NOT NULL, content_type TEXT NOT NULL, size INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS advance_author ON advance(author);
                CREATE INDEX IF NOT EXISTS advance_decision_request ON advance_decision(advance_id);
                CREATE TABLE IF NOT EXISTS advance_notice (
                    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL REFERENCES advance(id),
                    role TEXT NOT NULL DEFAULT '', login TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL, at TEXT NOT NULL, queued INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS advance_notice_pending ON advance_notice(queued,id);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def notices(self, login, role):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                '''SELECT request_id,text,at FROM advance_notice
                   WHERE (login<>'' AND login=?) OR (role<>'' AND role=?)
                   ORDER BY id DESC LIMIT 50''', (login, role))]

    def pending_notices(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                'SELECT * FROM advance_notice WHERE queued=0 ORDER BY id LIMIT 100')]

    def acknowledge_notice(self, notice_id):
        with self.connect() as db:
            db.execute('UPDATE advance_notice SET queued=1 WHERE id=?', (notice_id,))

    @staticmethod
    def add_notice(db, request_id, number, text, at, *, role='', login=''):
        db.execute('INSERT INTO advance_notice(request_id,role,login,text,at) VALUES(?,?,?,?,?)',
                   (request_id, role, login, f'Аванс № З-{number:04d}. {text}', at))

    @staticmethod
    def allowed(row, login, role, admin):
        return admin or row['author'] == login or (role == 'rukovoditel' and
            (row['step'] == 0 or row['leader_seen'])) or (role == 'finance' and
            (row['step'] >= 1 or row['finance_seen']))

    def get(self, db, request_id, login, role, admin):
        row = db.execute('''SELECT a.*,
            EXISTS(SELECT 1 FROM advance_decision d WHERE d.advance_id=a.id AND d.step=0) leader_seen,
            EXISTS(SELECT 1 FROM advance_decision d WHERE d.advance_id=a.id AND d.step>0) finance_seen
            FROM advance a WHERE a.id=?''', (request_id,)).fetchone()
        if not row or not self.allowed(row, login, role, admin):
            raise HTTPException(404, 'Заявка не найдена')
        return row

    def serialize(self, db, row):
        decisions = [dict(x) for x in db.execute('''SELECT step,actor,actor_name actorName,
            action,comment,at FROM advance_decision WHERE advance_id=? ORDER BY id''', (row['id'],))]
        files = [dict(x) for x in db.execute('''SELECT id,name,content_type type,size
            FROM advance_file WHERE advance_id=? ORDER BY rowid''', (row['id'],))]
        return {'id': row['id'], 'number': str(row['number']).zfill(4),
            'author': row['author'], 'authorName': row['author_name'],
            'amount': row['amount_cents'] / 100, 'purpose': row['purpose'],
            'due': row['due'], 'created': row['created'], 'status': row['status'],
            'step': row['step'], 'reason': row['reason'], 'version': row['version'],
            'decisions': decisions, 'files': files}


def configure_advances(app, auth, path: Path, push=None):
    store = AdvanceStore(path)
    router = APIRouter(prefix='/api/advances')
    if push is not None:
        push.advances = store

    def identity(request: Request):
        login = request.state.user
        agents = request.state.agents
        role = request.headers.get('x-entryx-agent', '')
        service = auth.users[login].get('service_role')
        if service:
            expected = ('service-lead' if service == 'lead' else
                        'service-technician-' + auth.users[login]['profile_id'])
            valid = role == expected
        else:
            valid = not role or agents is None or role in agents
        if not valid:
            raise HTTPException(403, 'Эта роль вам недоступна')
        return login, role, agents is None

    @router.get('')
    def list_advances(request: Request):
        login, role, admin = identity(request)
        with store.connect() as db:
            rows = db.execute('''SELECT a.*,
                EXISTS(SELECT 1 FROM advance_decision d WHERE d.advance_id=a.id AND d.step=0) leader_seen,
                EXISTS(SELECT 1 FROM advance_decision d WHERE d.advance_id=a.id AND d.step>0) finance_seen
                FROM advance a ORDER BY a.number DESC''').fetchall()
            return {'items': [store.serialize(db, row) for row in rows
                if store.allowed(row, login, role, admin)]}

    @router.get('/notifications')
    def notifications(request: Request):
        login, role, _ = identity(request)
        return {'items': store.notices(login, role)}

    @router.get('/{request_id}')
    def get_advance(request_id: UUID, request: Request):
        login, role, admin = identity(request)
        with store.connect() as db:
            return store.serialize(db, store.get(db, str(request_id), login, role, admin))

    @router.post('', status_code=201)
    def create_advance(request: Request, id: UUID = Form(...), amount: str = Form(...),
                       purpose: str = Form(...), due: str = Form(...),
                       files: list[UploadFile] = File(default=[])):
        login, role, admin = identity(request)
        try:
            cents = Decimal(amount) * 100
            if cents != cents.to_integral_value() or not (1 <= cents <= 10_000_000_000):
                raise ValueError
            date.fromisoformat(due)
        except (InvalidOperation, ValueError, OverflowError):
            raise HTTPException(422, 'Проверьте сумму и дату')
        purpose = purpose.strip()
        if not 1 <= len(purpose) <= 2000:
            raise HTTPException(422, 'Нужен комментарий к заявке')
        if len(files) > 5:
            raise HTTPException(422, 'Не больше пяти файлов')
        now = datetime.now(timezone.utc).isoformat()
        names = []
        total = 0
        saved = []
        try:
            for upload in files:
                name = Path(upload.filename or '').name[:255]
                if not name:
                    raise HTTPException(422, 'У файла нет имени')
                file_id = str(uuid4())
                target = store.files_dir / file_id
                size = 0
                with target.open('xb') as output:
                    saved.append(target)
                    while chunk := upload.file.read(1024 * 1024):
                        size += len(chunk)
                        total += len(chunk)
                        if size > MAX_FILE or total > MAX_TOTAL:
                            raise HTTPException(413, 'Файлы слишком большие')
                        output.write(chunk)
                names.append((file_id, name, upload.content_type or 'application/octet-stream', size))
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                existing = db.execute('SELECT author FROM advance WHERE id=?', (str(id),)).fetchone()
                if existing:
                    if existing['author'] != login:
                        raise HTTPException(409, 'Номер заявки уже занят')
                    db.rollback()
                    return store.serialize(db, store.get(db, str(id), login, role, admin))
                number = db.execute('SELECT COALESCE(MAX(number),0)+1 FROM advance').fetchone()[0]
                author_name = auth.users[login].get('name') or login
                db.execute('''INSERT INTO advance(id,number,author,author_name,amount_cents,purpose,due,created)
                    VALUES(?,?,?,?,?,?,?,?)''', (str(id), number, login, author_name,
                    int(cents), purpose, due, now))
                db.executemany('''INSERT INTO advance_file(id,advance_id,name,content_type,size)
                    VALUES(?,?,?,?,?)''', [(fid, str(id), name, kind, size) for fid,name,kind,size in names])
                store.add_notice(db, str(id), number, 'Требуется согласование руководителя.', now,
                                 role=APPROVERS[0])
                db.commit()
                if push is not None:
                    push.wake()
                result = store.serialize(db, store.get(db, str(id), login, role, admin))
            saved.clear()
            return result
        finally:
            for target in saved:
                target.unlink(missing_ok=True)

    @router.post('/{request_id}/action')
    def decide(request_id: UUID, body: Action, request: Request):
        login, role, admin = identity(request)
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = store.get(db, str(request_id), login, role, admin)
            if row['version'] != body.version:
                raise HTTPException(409, 'Заявка уже изменилась. Обновите страницу')
            if row['status'] != 'active':
                raise HTTPException(409, 'Заявка уже закрыта')
            step, action = row['step'], body.action
            comment = body.comment.strip()
            if action == 'withdraw':
                if row['author'] != login or step >= 2:
                    raise HTTPException(403, 'Отозвать заявку нельзя')
                status, next_step, reason = 'withdrawn', step, ''
            else:
                if role != APPROVERS[step]:
                    raise HTTPException(403, 'Сейчас решение принимает другой сотрудник')
                if action == 'approve' and step < 2:
                    status, next_step, reason = 'active', step + 1, ''
                elif action == 'reject' and step < 2 and comment:
                    status, next_step, reason = 'rejected', step, comment
                elif action == 'pay' and step == 2:
                    status, next_step, reason = 'paid', step, ''
                else:
                    raise HTTPException(422, 'Недопустимое действие или нет причины отказа')
            db.execute('''UPDATE advance SET status=?,step=?,reason=?,version=version+1 WHERE id=?''',
                       (status, next_step, reason, str(request_id)))
            at = datetime.now(timezone.utc).isoformat()
            db.execute('''INSERT INTO advance_decision(advance_id,step,actor,actor_name,action,comment,at)
                VALUES(?,?,?,?,?,?,?)''', (str(request_id), step, login,
                auth.users[login].get('name') or login, action, comment, at))
            if action == 'approve':
                text = 'Требуется согласование финдиректора.' if next_step == 1 else 'Аванс согласован. Отметьте выплату.'
                store.add_notice(db, row['id'], row['number'], text, at, role=APPROVERS[next_step])
            elif action in ('reject', 'pay'):
                text = 'Заявка отклонена. Причина указана в карточке.' if action == 'reject' else 'Выплата отмечена.'
                store.add_notice(db, row['id'], row['number'], text, at, login=row['author'])
            db.commit()
            if push is not None and action != 'withdraw':
                push.wake()
            return store.serialize(db, store.get(db, str(request_id), login, role, admin))

    @router.get('/{request_id}/files/{file_id}')
    def download(request_id: UUID, file_id: UUID, request: Request):
        login, role, admin = identity(request)
        with store.connect() as db:
            store.get(db, str(request_id), login, role, admin)
            row = db.execute('''SELECT name,content_type FROM advance_file
                WHERE id=? AND advance_id=?''', (str(file_id), str(request_id))).fetchone()
        if not row:
            raise HTTPException(404, 'Файл не найден')
        return FileResponse(store.files_dir / str(file_id), media_type=row['content_type'],
                            filename=row['name'])

    app.include_router(router)
    return store
