"""Supplier payment requests, approval history and protected invoice attachments."""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
import os
import re
import sqlite3
import json

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError
from urllib.parse import quote


MAX_FILE = 10 * 1024**2
MAX_FILES = 5
STATUSES = {
    'head': 'У Ивана на согласовании', 'accountant': 'У бухгалтера завода',
    'finance': 'У Мадины на решении', 'returned': 'Возвращена на доработку',
    'deferred': 'Отложена', 'rejected': 'Отклонена', 'approved': 'Ждёт отметки об оплате',
    'paid': 'Оплачена', 'withdrawn': 'Отозвана',
}
MIMES = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
         '.png': 'image/png', '.webp': 'image/webp', '.heic': 'image/heic', '.heif': 'image/heif'}


class Draft(BaseModel):
    direction: Literal['trade', 'factory'] = 'trade'
    payer: Literal['entryx', 'mcpc', 'mcpg'] = 'entryx'
    amount: str = Field(max_length=32)
    supplier: str = Field(max_length=240)
    purpose: str = Field(max_length=2000)
    reason: str = Field(max_length=2000)
    urgent: bool
    due: date
    invoice: str = Field(default='', max_length=120)
    bin: str = Field(default='', pattern=r'^([0-9]{12})?$')
    object: str = Field(default='', max_length=200)


class Decision(BaseModel):
    version: int
    action: Literal['approve', 'defer', 'return', 'reject', 'pay', 'resume', 'withdraw']
    amount: str | None = Field(default=None, max_length=32)
    comment: str = Field(default='', max_length=2000)
    category: str | None = Field(default=None, max_length=120)
    defer_until: date | None = None


def cents(value):
    try:
        amount = Decimal(str(value).replace(' ', '').replace(',', '.')) * 100
        if amount.is_finite() and 1 <= amount <= 10**13 and amount == amount.to_integral_value():
            return int(amount)
    except InvalidOperation:
        pass
    raise HTTPException(422, 'Укажите положительную сумму с точностью до тиына')


@contextmanager
def database(path):
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    try:
        with db:
            yield db
    finally:
        db.close()


def file_bytes(upload):
    import doc_formats
    from PIL import Image
    name = Path((upload.filename or '').replace('\\', '/')).name[:240]
    mime = MIMES.get(Path(name).suffix.lower())
    if not mime:
        raise HTTPException(422, 'Приложите PDF или фото счёта')
    data = upload.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(413, 'Файл счёта больше 10 МБ')
    try:
        doc_formats.inspect(name, data)
        if mime.startswith('image/'):
            from io import BytesIO
            if mime in ('image/heic', 'image/heif'):
                from pillow_heif import register_heif_opener
                register_heif_opener()
            with Image.open(BytesIO(data)) as image:
                image.verify()
    except doc_formats.Unreadable as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, 'Фото счёта не открывается') from exc
    return str(uuid4()), name, mime, data


def configure_payments(app, auth, path, vision=None, push=None):
    router = APIRouter()
    static = Path(__file__).with_name('static')
    with database(path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS payment_request (
                number INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, author TEXT NOT NULL,
                author_name TEXT NOT NULL, direction TEXT NOT NULL, payer TEXT NOT NULL,
                total INTEGER NOT NULL, paid INTEGER NOT NULL DEFAULT 0, approval INTEGER NOT NULL DEFAULT 0,
                supplier TEXT NOT NULL, purpose TEXT NOT NULL, reason TEXT NOT NULL,
                urgent INTEGER NOT NULL, due TEXT NOT NULL, invoice TEXT NOT NULL, bin TEXT NOT NULL,
                status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL,
                finance_seen INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS payment_history (
                seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL REFERENCES payment_request(id),
                actor TEXT NOT NULL, action TEXT NOT NULL, comment TEXT NOT NULL, amount INTEGER, at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS payment_attachment (
                id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES payment_request(id),
                name TEXT NOT NULL, mime TEXT NOT NULL, content BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS payment_author ON payment_request(author);
            CREATE INDEX IF NOT EXISTS payment_history_request ON payment_history(request_id);
            CREATE INDEX IF NOT EXISTS payment_attachment_request ON payment_attachment(request_id);
            CREATE TABLE IF NOT EXISTS payment_notice (
                id INTEGER PRIMARY KEY, request_id TEXT NOT NULL REFERENCES payment_request(id),
                recipients TEXT NOT NULL, at TEXT NOT NULL, queued INTEGER NOT NULL DEFAULT 0
            );
        """)
        columns = {column['name'] for column in db.execute('PRAGMA table_info(payment_request)')}
        for name in ('object', 'category', 'defer_until'):
            if name not in columns:
                db.execute(f"ALTER TABLE payment_request ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")

    def factory_logins(key):
        return {value.strip().casefold() for value in
                os.getenv('PAYMENTS_FACTORY_' + key.upper(), '').split(',') if value.strip()}

    def access(request):
        login = request.state.user
        user = auth.users[login]
        factory = {key for key in ('author', 'head', 'accountant') if login.casefold() in factory_logins(key)}
        return login, user.get('name', login), request.state.agents is None, 'madina' in user.get('roles', []), factory

    def visible(row, who):
        login, _, admin, finance, factory = who
        return (admin or row['author'] == login or finance and bool(row['finance_seen']) or
                row['direction'] == 'factory' and (row['status'] in factory or
                    'head' in factory and row['status'] == 'accountant' or
                    bool(factory & {'head', 'accountant'}) and bool(row['finance_seen'])))

    def row_for(db, request_id, who):
        row = db.execute('SELECT * FROM payment_request WHERE id=?', (str(request_id),)).fetchone()
        if not row or not visible(row, who):
            raise HTTPException(404, 'Заявка не найдена')
        return row

    def actions(row, who):
        login, _, _, finance, factory = who
        status = row['status']
        result = []
        if row['author'] == login:
            if status == 'returned':
                result.append('resend')
            if status in ('head', 'accountant', 'finance', 'returned', 'deferred') and not row['paid']:
                result.append('withdraw')
        if row['author'] != login and row['direction'] == 'factory' and status in factory:
            result += ['approve', 'return', 'reject']
        if finance and status == 'finance':
            result += ['approve', 'defer', 'return', 'reject']
        if finance and status == 'deferred':
            result.append('resume')
        if finance and status == 'approved':
            result.append('pay')
        return result

    def show(db, row, who):
        result = dict(row)
        result['statusLabel'] = STATUSES[row['status']]
        result['viewable'] = visible(row, who)
        result['actions'] = actions(row, who)
        result['files'] = [dict(r) for r in db.execute(
            'SELECT id,name FROM payment_attachment WHERE request_id=? ORDER BY rowid', (row['id'],))]
        result['history'] = [dict(r) for r in db.execute(
            'SELECT actor,action,comment,amount,at FROM payment_history WHERE request_id=? ORDER BY seq', (row['id'],))]
        return result

    def event(db, request_id, who, action, comment='', amount=None):
        at = datetime.now(timezone.utc).isoformat()
        db.execute('INSERT INTO payment_history(request_id,actor,action,comment,amount,at) VALUES(?,?,?,?,?,?)',
                   (request_id, who[1], action, comment, amount, at))
        if push is None:
            return
        row = db.execute('SELECT * FROM payment_request WHERE id=?', (request_id,)).fetchone()
        stage = row['status']
        recipients = set()
        if stage in ('head', 'accountant'):
            recipients.update(login for login in auth.users if login.casefold() in factory_logins(stage))
        if stage == 'finance':
            recipients.update(login for login, user in auth.users.items() if 'madina' in user.get('roles', []))
        if action not in ('create', 'resend', 'withdraw'):
            recipients.add(row['author'])
        recipients.discard(who[0])
        if recipients:
            db.execute('INSERT INTO payment_notice(request_id,recipients,at) VALUES(?,?,?)',
                       (request_id, json.dumps(sorted(recipients)), at))

    if push is not None:
        def flush_notices():
            with database(path) as db:
                pending = db.execute('SELECT * FROM payment_notice WHERE queued=0 ORDER BY id LIMIT 100').fetchall()
            for notice in pending:
                push.store.queue_payment(notice['id'], notice['request_id'], json.loads(notice['recipients']), notice['at'])
                with database(path) as db:
                    db.execute('UPDATE payment_notice SET queued=1 WHERE id=?', (notice['id'],))
        push.flush_payments = flush_notices

    def commit(db):
        db.commit()
        if push is not None:
            push.wake()

    def payload(draft, files, who):
        try:
            data = Draft.model_validate_json(draft)
        except ValidationError as exc:
            raise HTTPException(422, 'Проверьте обязательные поля, дату и БИН счёта') from exc
        if not all(x.strip() for x in (data.supplier, data.purpose, data.reason)):
            raise HTTPException(422, 'Укажите получателя, за что платим и зачем нужна оплата')
        if data.direction == 'factory' and not (who[2] or 'author' in who[4]):
            raise HTTPException(403, 'Подача заявок завода доступна только назначенным сотрудникам')
        if (data.direction == 'trade') != (data.payer == 'entryx'):
            raise HTTPException(422, 'Выберите плательщика для направления заявки')
        if len(files) > MAX_FILES:
            raise HTTPException(422, 'Можно приложить до пяти файлов')
        attachments = [file_bytes(f) for f in files]
        if sum(len(item[3]) for item in attachments) > 25 * 1024**2:
            raise HTTPException(413, 'Общий размер файлов больше 25 МБ')
        values = (data.direction, data.payer, cents(data.amount), data.supplier.strip(), data.purpose.strip(),
                  data.reason.strip(), int(data.urgent), data.due.isoformat(), data.invoice.strip(), data.bin,
                  'head' if data.direction == 'factory' else 'finance', data.object.strip())
        return values, attachments

    def add_files(db, request_id, files):
        db.executemany('INSERT INTO payment_attachment VALUES(?,?,?,?,?)',
                       [(fid, request_id, name, mime, content) for fid, name, mime, content in files])

    @router.get('/payments')
    @router.get('/payments/accounting')
    def page(request: Request):
        who = access(request)
        if request.url.path.endswith('/accounting') and not (who[2] or who[3]):
            raise HTTPException(403, 'Экран бухгалтерии доступен Мадине и администратору')
        filename = 'payment-accounting.html' if request.url.path.endswith('/accounting') else 'payments.html'
        return FileResponse(static / filename, headers={'Cache-Control': 'no-store'})

    @router.get('/payments.js')
    def script():
        return FileResponse(static / 'payments.js', media_type='text/javascript')

    @router.get('/payment-assets/{name}')
    def asset(name: str):
        media = {'payment-form.js': 'text/javascript', 'payment-accounting.js': 'text/javascript',
                 'payment-accounting.css': 'text/css'}.get(name)
        if not media:
            raise HTTPException(404)
        return FileResponse(static / name, media_type=media, headers={'Cache-Control': 'no-cache'})

    @router.get('/api/payments')
    def listing(request: Request, accounting: bool = False):
        who = access(request)
        if accounting and not (who[2] or who[3]):
            raise HTTPException(403, 'Экран бухгалтерии доступен Мадине и администратору')
        with database(path) as db:
            rows = db.execute('SELECT * FROM payment_request ORDER BY number DESC').fetchall()
            items = [show(db, row, who) for row in rows if visible(row, who) and
                     (accounting or row['author'] == who[0] or row['direction'] == 'factory' and who[4])]
        steps = [{'key': key, 'name': ', '.join(user.get('name', login) for login, user in auth.users.items()
                                               if login.casefold() in factory_logins(role)) or fallback}
                 for key, role, fallback in [('head', 'head', 'Иван'), ('acc', 'accountant', 'Бухгалтер завода')]]
        return {'items': items, 'accounting': who[2] or who[3], 'factory': who[2] or 'author' in who[4],
                'factoryAuthor': 'author' in who[4], 'factorySteps': steps}

    @router.post('/api/payments/preview')
    def preview(request: Request, file: UploadFile = File(...)):
        access(request)
        _, name, _, content = file_bytes(file)
        from doc_check import invoice_total, PAY_UNTIL, parse_day
        from delivery_docs import extract
        from sales_quote_reader import metadata
        try:
            result = extract(name, content, vision() if vision else None)
            text = result['text']
            amount = invoice_total(text, result['summary'])
            details = metadata(text)
            invoice = re.search(r'сч[её]т(?:\s+на\s+оплату)?\s*№\s*([\w/-]+)', text, re.I)
            bins = set(re.findall(r'(?:БИН|ИИН)\s*[:№-]?\s*(\d{12})', text, re.I))
            positions = [str(item['name']) for item in result['summary'].get('items', []) if item.get('name')]
            due = (m := PAY_UNTIL.search(text)) and parse_day(*m.groups())
            fields = {'amount': str(amount) if amount else '', 'supplier': details.get('supplier') or '',
                      'currency': details.get('currency') or '',
                      'invoice': invoice[1] if invoice else '', 'bin': next(iter(bins)) if len(bins) == 1 else '',
                      'purpose': ', '.join(positions[:5])[:2000],
                      'due': due.isoformat() if due else ''}
            return {'fields': {key: value for key, value in fields.items() if value}}
        except Exception:
            return {'fields': {}, 'warning': 'Счёт не удалось прочитать. Заполните поля вручную.'}

    @router.post('/api/payments', status_code=201)
    def create(request: Request, id: UUID = Form(...), draft: str = Form(...), files: list[UploadFile] = File(default=[])):
        who = access(request)
        values, attachments = payload(draft, files, who)
        with database(path) as db:
            db.execute('BEGIN IMMEDIATE')
            request_id = str(id)
            existing = db.execute('SELECT * FROM payment_request WHERE id=?', (request_id,)).fetchone()
            if existing:
                if existing['author'] != who[0]:
                    raise HTTPException(409, 'Идентификатор заявки уже занят')
                return show(db, existing, who)
            db.execute("""INSERT INTO payment_request(id,author,author_name,direction,payer,total,supplier,purpose,
                       reason,urgent,due,invoice,bin,status,object,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (request_id, who[0], who[1], *values, datetime.now(timezone.utc).isoformat()))
            if values[0] == 'trade':
                db.execute('UPDATE payment_request SET finance_seen=1 WHERE id=?', (request_id,))
            add_files(db, request_id, attachments)
            event(db, request_id, who, 'create')
            commit(db)
            return show(db, row_for(db, id, who), who)

    @router.get('/api/payments/{request_id}')
    def detail(request_id: UUID, request: Request):
        who = access(request)
        with database(path) as db:
            return show(db, row_for(db, request_id, who), who)

    @router.post('/api/payments/{request_id}/resend')
    def resend(request_id: UUID, request: Request, version: int = Form(...), draft: str = Form(...),
               files: list[UploadFile] = File(default=[]), keep: str | None = Form(default=None)):
        who = access(request)
        values, attachments = payload(draft, files, who)
        with database(path) as db:
            db.execute('BEGIN IMMEDIATE')
            row = row_for(db, request_id, who)
            if row['version'] != version or 'resend' not in actions(row, who):
                raise HTTPException(409, 'Заявка уже изменилась. Откройте её снова')
            if values[0] != row['direction'] or values[2] < row['paid']:
                raise HTTPException(422, 'Направление должно совпадать. Сумма не может быть меньше оплаченной')
            request_id = str(request_id)
            db.execute("""UPDATE payment_request SET direction=?,payer=?,total=?,supplier=?,purpose=?,reason=?,
                           urgent=?,due=?,invoice=?,bin=?,status=?,object=?,finance_seen=?,approval=paid,
                           defer_until='',version=version+1 WHERE id=?""",
                       (*values, int(values[0] == 'trade'), request_id))
            if keep is not None:
                try:
                    retained = json.loads(keep)
                    if not isinstance(retained, list) or len(retained) > MAX_FILES or not all(
                            isinstance(value, str) for value in retained):
                        raise ValueError
                    retained = {str(UUID(x)) for x in retained}
                except ValueError as exc:
                    raise HTTPException(422, 'Проверьте список сохранённых файлов') from exc
                existing = {f['id']: f['size'] for f in db.execute(
                    'SELECT id,length(content) AS size FROM payment_attachment WHERE request_id=?', (request_id,))}
                if not retained.issubset(existing) or len(retained) + len(attachments) > MAX_FILES:
                    raise HTTPException(422, 'Можно приложить до пяти файлов этой заявки')
                if sum(existing[x] for x in retained) + sum(len(f[3]) for f in attachments) > 25 * 1024**2:
                    raise HTTPException(413, 'Общий размер файлов больше 25 МБ')
                db.executemany('DELETE FROM payment_attachment WHERE request_id=? AND id=?',
                               [(request_id, f) for f in existing.keys() - retained])
            elif attachments:
                db.execute('DELETE FROM payment_attachment WHERE request_id=?', (request_id,))
            add_files(db, request_id, attachments)
            event(db, request_id, who, 'resend')
            commit(db)
            return show(db, row_for(db, request_id, who), who)

    @router.post('/api/payments/{request_id}/action')
    def action(request_id: UUID, body: Decision, request: Request):
        who = access(request)
        with database(path) as db:
            db.execute('BEGIN IMMEDIATE')
            row = row_for(db, request_id, who)
            if row['version'] != body.version:
                raise HTTPException(409, 'Заявка уже изменилась. Обновите страницу')
            if body.action not in actions(row, who):
                raise HTTPException(403, 'Это действие сейчас недоступно')
            action, comment = body.action, body.comment.strip()
            category = row['category']
            if body.category is not None and who[3]:
                category = body.category.strip()
            paid, approval, amount = row['paid'], row['approval'], None
            if action in ('return', 'reject', 'defer') and not comment:
                raise HTTPException(422, 'Укажите причину')
            if action == 'approve' and row['status'] in ('head', 'accountant'):
                status = 'accountant' if row['status'] == 'head' else 'finance'
            elif action == 'approve':
                amount = cents(body.amount)
                if amount > row['total'] - paid:
                    raise HTTPException(422, 'Согласованная сумма превышает остаток')
                approval, status = paid + amount, 'approved'
            elif action == 'pay':
                amount = approval - paid
                paid = approval
                status = 'paid' if paid == row['total'] else 'finance'
            else:
                status = {'return': 'returned', 'reject': 'rejected', 'defer': 'deferred',
                          'resume': 'finance', 'withdraw': 'withdrawn'}[action]
            request_id = str(request_id)
            defer_until = body.defer_until.isoformat() if action == 'defer' and body.defer_until else ''
            db.execute('''UPDATE payment_request SET status=?,approval=?,paid=?,finance_seen=?,category=?,
                          defer_until=?,version=version+1 WHERE id=?''',
                       (status, approval, paid, int(row['finance_seen'] or status == 'finance'),
                        category, defer_until, request_id))
            event(db, request_id, who, action, comment, amount)
            commit(db)
            updated = db.execute('SELECT * FROM payment_request WHERE id=?', (request_id,)).fetchone()
            return show(db, updated, who)

    @router.get('/api/payments/{request_id}/files/{file_id}')
    def attachment(request_id: UUID, file_id: UUID, request: Request):
        who = access(request)
        with database(path) as db:
            row_for(db, request_id, who)
            file = db.execute('SELECT * FROM payment_attachment WHERE request_id=? AND id=?',
                              (str(request_id), str(file_id))).fetchone()
        if not file:
            raise HTTPException(404, 'Вложение не найдено')
        return Response(file['content'], media_type=file['mime'],
                        headers={'Content-Disposition': "inline; filename*=UTF-8''" + quote(file['name']),
                                 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

    app.include_router(router)
