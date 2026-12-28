"""Persistent task discussions. All readers, including CRM, use the same API."""
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from core_context import account_can_see_deal

LIMIT = 50 * 1024 * 1024
DDL = """
CREATE TABLE IF NOT EXISTS discussion(
 id TEXT PRIMARY KEY, deal TEXT NOT NULL, project TEXT NOT NULL, task TEXT NOT NULL,
 step TEXT NOT NULL, title TEXT NOT NULL, topic TEXT NOT NULL, owner TEXT NOT NULL,
 creator TEXT NOT NULL, writable INTEGER NOT NULL, opened TEXT NOT NULL, resolved TEXT, resolver TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON discussion(deal,step) WHERE resolved IS NULL;
CREATE TABLE IF NOT EXISTS participant(
 room TEXT REFERENCES discussion(id), uid TEXT, name TEXT, invited_by TEXT, joined TEXT,
 muted INTEGER DEFAULT 0, seen BIGINT DEFAULT 0, PRIMARY KEY(room,uid));
CREATE TABLE IF NOT EXISTS discussion_guest(
 room TEXT, uid TEXT, PRIMARY KEY(room,uid),
 FOREIGN KEY(room,uid) REFERENCES participant(room,uid));
CREATE TABLE IF NOT EXISTS post(
 seq INTEGER PRIMARY KEY, room TEXT REFERENCES discussion(id), uid TEXT, author TEXT,
 body TEXT, kind TEXT, at TEXT, mentions TEXT, nonce TEXT, UNIQUE(uid,nonce));
CREATE INDEX IF NOT EXISTS post_room ON post(room,seq);
CREATE TABLE IF NOT EXISTS attachment(
 id TEXT PRIMARY KEY, seq BIGINT UNIQUE REFERENCES post(seq), filename TEXT, bytes BIGINT, version INTEGER);
CREATE TABLE IF NOT EXISTS notice(
 seq BIGINT REFERENCES post(seq), uid TEXT, queued INTEGER DEFAULT 0, PRIMARY KEY(seq,uid));
CREATE INDEX IF NOT EXISTS pending_notice ON notice(queued,seq);
"""


class Database:
    def __init__(self, path, url):
        self.path, self.url = path, url
        with self.connect(write=True, initialize=True) as sql:
            for stmt in DDL.strip().rstrip(';').split(';'):
                sql(stmt.replace('seq INTEGER PRIMARY KEY', 'seq BIGSERIAL PRIMARY KEY') if url else stmt)

    @contextmanager
    def connect(self, write=False, initialize=False):
        if self.url:
            import psycopg
            from psycopg.rows import dict_row
            conn = psycopg.connect(self.url, row_factory=dict_row)
        else:
            conn = sqlite3.connect(self.path, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA foreign_keys=ON')
        with closing(conn), conn:
            if self.url:
                if initialize:
                    conn.execute('CREATE SCHEMA IF NOT EXISTS entryx_discussions')
                conn.execute('SET LOCAL search_path TO entryx_discussions')
            elif write:
                conn.execute('BEGIN IMMEDIATE')
            yield lambda q, args=(): conn.execute(q.replace('?', '%s') if self.url else q, args)


def key(login, user):
    return str(user.get('account_id') or 'admin:' + login)


def configure_discussions(app, engine, crm, auth, db_path, files_dir, push, roles=None):
    db = Database(db_path.with_name('discussions.db'), os.getenv('DISCUSSIONS_DATABASE_URL'))
    root = files_dir / 'discussions'
    base = '/api/discussions'
    store = engine.store

    @app.get('/discussions.js')
    def script():
        return FileResponse(Path(__file__).with_name('static') / 'discussions.js', media_type='text/javascript')

    def allowed(login, deal):
        u = auth.users.get(login)
        return bool(u and not u.get('service_role') and (u['agents'] is None or
                    (u.get('account_id') and u['agents'] and account_can_see_deal(engine, auth.accounts, deal, login))))

    def access(request, deal):
        login = request.state.user
        if not allowed(login, deal):
            raise HTTPException(403, 'Нет доступа к сделке')
        return key(login, auth.users[login])

    def people():
        return {key(login, u): dict(name=u['name'], roles=[(roles or {}).get(r, {}).get('name',r) for r in u.get('roles', [])])
                for login, u in auth.users.items() if u.get('active', True) and not u.get('archived')}

    def guest(sql, rid, uid):
        return sql('SELECT 1 FROM discussion_guest WHERE room=? AND uid=?', (rid, uid)).fetchone() is not None

    def task_info(request, task):
        with store.lock:
            row = store.db.execute('SELECT deal_id,stage,card,spec,done FROM task WHERE id=?', (task,)).fetchone()
        if not row or row[4]:
            raise HTTPException(404, 'Задача уже закрыта или не найдена')
        deal, stage, card, spec, _ = row
        uid = access(request, deal)
        if request.state.agents is not None and not auth.accounts.visible(task, request.state.user):
            raise HTTPException(403, 'Нет доступа к задаче')
        data = json.loads(spec or '{}')
        return deal, uid, str(data.get('id') or stage + '/' + card), data.get('title') or card

    def room_for(sql, request, rid, lock=False):
        suffix = ' FOR UPDATE' if lock and db.url else ''
        row = sql('SELECT * FROM discussion WHERE id=?' + suffix, (rid,)).fetchone()
        if not row:
            raise HTTPException(404, 'Обсуждение не найдено')
        login = request.state.user
        uid = key(login, auth.users[login])
        if not guest(sql, rid, uid):
            access(request, row['deal'])
        return dict(row), uid

    def member(sql, rid, uid):
        return sql('SELECT * FROM participant WHERE room=? AND uid=?', (rid, uid)).fetchone()

    @app.get(base + '/task/{task}')
    def context(request: Request, task: str):
        deal, uid, step, title = task_info(request, task)
        with db.connect() as sql:
            active = sql('SELECT id FROM discussion WHERE deal=? AND step=? AND resolved IS NULL',
                         (deal, step)).fetchone()
        return dict(me=uid, title=title, people=people(), active=active and active['id'])

    @app.get(base)
    def rooms(request: Request, deal: str = ''):
        login = request.state.user
        uid = key(login, auth.users[login])
        result, visibility = [], {}
        with db.connect() as sql:
            query = """SELECT d.*,p.joined,p.muted,g.uid AS guest_uid,
                (SELECT max(at) FROM post WHERE room=d.id) AS updated,
                (SELECT count(*) FROM post m WHERE m.room=d.id AND m.uid<>? AND m.seq>coalesce(p.seen,0)
                 AND m.kind IN ('open','text','resolve')) AS unread,
                (SELECT count(*) FROM notice n JOIN post m ON n.seq=m.seq WHERE m.room=d.id
                 AND n.uid=? AND m.seq>coalesce(p.seen,0)) AS alerts
                FROM discussion d LEFT JOIN participant p ON p.room=d.id AND p.uid=? LEFT JOIN discussion_guest g ON g.room=d.id AND g.uid=p.uid"""
            for row in sql(query + (' WHERE d.deal=?' if deal else '') +
                           ' ORDER BY (d.resolved IS NOT NULL),updated DESC', (uid,uid,uid) + ((deal,) if deal else ())):
                did = row['deal']
                if did not in visibility:
                    visibility[did] = allowed(login, did)
                if visibility[did] or row['guest_uid']:
                    item = dict(row)
                    item.pop('guest_uid')
                    result.append(item)
            if deal and not result:
                access(request, deal)
            if deal:
                for item in result:
                    item['files'] = [dict(f) for f in sql('''SELECT a.* FROM attachment a JOIN post m
                        ON m.seq=a.seq WHERE m.room=? ORDER BY m.seq DESC''', (item['id'],))]
        return result

    @app.get(base + '/{rid}')
    def history(request: Request, rid: str, after: int = 0):
        with db.connect() as sql:
            room, uid = room_for(sql, request, rid)
            members = {r['uid']:r['name'] for r in sql('SELECT * FROM participant WHERE room=? AND joined IS NOT NULL',(rid,))}
            mine = member(sql, rid, uid)
            posts = [dict(r) for r in sql('''SELECT m.seq,m.uid,m.author,m.body,m.kind,m.at,m.mentions,
                a.id AS file,a.filename,a.bytes,a.version FROM post m LEFT JOIN attachment a ON m.seq=a.seq
                WHERE m.room=? AND m.seq>? ORDER BY m.seq''', (rid,after))]
            return dict(room=room, me=uid, members=members, can_open_step=allowed(request.state.user,room['deal']), muted=bool(mine and mine['muted']),
                        write=bool(not room['resolved'] and (room['writable'] or uid in members)),
                        posts=posts, people=people() if not after else {})

    @app.get(base + '/files/{fid}')
    def download(request: Request, fid: str):
        with db.connect() as sql:
            item = sql('''SELECT m.room,a.filename,a.id FROM attachment a JOIN post m ON m.seq=a.seq
                          WHERE a.id=?''', (fid,)).fetchone()
            if not item:
                raise HTTPException(404, 'Файл не найден')
            room_for(sql, request, item['room'])
            return FileResponse(root / item['id'], filename=item['filename'], media_type='application/octet-stream',
                                headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    def flush():
        with db.connect() as sql:
            rows = sql('''SELECT n.seq,n.uid,m.at,d.deal,m.room FROM notice n JOIN post m ON m.seq=n.seq
                          JOIN discussion d ON d.id=m.room WHERE queued=0''').fetchall()
        if not rows:
            return
        with db.connect(write=True) as sql:
            users = {key(k,u):k for k,u in auth.users.items()}
            for n in rows:
                login = users.get(n['uid'])
                if login and (guest(sql,n['room'],n['uid']) or allowed(login,n['deal'])):
                    push.store.queue_discussion(n,login)
                sql('UPDATE notice SET queued=1 WHERE seq=? AND uid=?',(n['seq'],n['uid']))

    push.flush_discussions = flush
    def can_notify(login, payload):
        user = auth.users.get(login)
        if not user or key(login, user) != payload['recipient']:
            return False
        if allowed(login, payload['deal_id']):
            return True
        with db.connect() as sql:
            return guest(sql, payload.get('room_id',''), payload['recipient'])

    push.discussion_allowed = can_notify

    @app.post(base)
    def change(request: Request, data: str = Form(...), file: UploadFile | None = File(None)):
        if request.headers.get('x-entryx') != 'discussion':
            raise HTTPException(403, 'Некорректный запрос')
        try:
            body = json.loads(data)
            action = body['action']
            rid = str(body.get('id',''))
            text = str(body.get('text','')).strip()
            nonce = str(body.get('nonce',''))
            tags = set(map(str,body.get('tags',[])))
            add = set(map(str,body.get('add',[])))
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, 'Проверьте запрос')
        if action not in ('open','text','resolve','invite','seen','mute') or len(text)>10000:
            raise HTTPException(422, 'Некорректное действие или слишком длинное сообщение')
        if action in ('open','text') and (not nonce or len(nonce)>100 or not (text or file)):
            raise HTTPException(422, 'Введите сообщение')
        if file and (action not in ('open','text') or (file.size or 0)>LIMIT):
            raise HTTPException(413, 'Максимальный размер файла 50 МБ')
        name = auth.users[request.state.user]['name']
        if action == 'open':
            task = str(body.get('task',''))
            deal, uid, step, title = task_info(request,task)
            project = crm.get('opportunities',deal)
            if not project:
                raise HTTPException(404,'Сделка не найдена')
        with db.connect(write=True) as sql:
            if action != 'open':
                room, uid = room_for(sql,request,rid,True)
                deal = room['deal']
            if body.get('sender',uid) != uid:
                raise HTTPException(403,'Сменился пользователь. Откройте обсуждение заново.')
            if action in ('open','text'):
                old = sql('SELECT room FROM post WHERE uid=? AND nonce=?',(uid,nonce)).fetchone()
                if old:
                    if action != 'open' and old['room'] != rid:
                        raise HTTPException(409,'Повторный идентификатор сообщения')
                    room_for(sql,request,old['room'])
                    return {'id':old['room']}
            now = datetime.now(timezone.utc).isoformat()
            if action == 'open':
                rid = uuid4().hex
                created = sql('''INSERT INTO discussion VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)
                                 ON CONFLICT DO NOTHING''',
                              (rid,deal,project['name'],task,step,title,text or 'Документ',uid,name,
                               int(body.get('write') is True),now))
                if not created.rowcount:
                    raise HTTPException(409,'Обсуждение уже открыто. Откройте его из задачи.')
                sql('INSERT INTO participant(room,uid,name,invited_by,joined) VALUES(?,?,?,?,?)',(rid,uid,name,uid,now))
            else:
                mine = member(sql,rid,uid)
                joined = mine and mine['joined']
                if action == 'seen':
                    seq = body.get('seq')
                    if type(seq) is not int or not sql('SELECT 1 FROM post WHERE room=? AND seq=?',(rid,seq)).fetchone():
                        raise HTTPException(422,'Сообщение не найдено')
                    sql('''INSERT INTO participant(room,uid,name,seen) VALUES(?,?,?,?)
                        ON CONFLICT(room,uid) DO UPDATE SET seen=excluded.seen WHERE participant.seen<excluded.seen''',
                        (rid,uid,name,seq))
                    return {'id':rid}
                if action == 'mute' and joined:
                    sql('UPDATE participant SET muted=? WHERE room=? AND uid=?',(int(body.get('mute') is True),rid,uid))
                    return {'id':rid}
                if room['resolved'] or not (joined or room['writable'] or action == 'invite') or action=='mute':
                    raise HTTPException(403,'Обсуждение доступно только для чтения')
                if action == 'resolve':
                    if uid != room['owner']:
                        raise HTTPException(403,'Закрыть может только автор')
                    sql('UPDATE discussion SET resolved=?,resolver=? WHERE id=?',(now,name,rid))
            if (action not in ('invite','open','text') and (tags or add)) or (action=='invite' and tags):
                raise HTTPException(422,'Недопустимые участники')
            if uid in add:
                raise HTTPException(403,'Нельзя пригласить себя')
            roster = people() if add or tags else {}
            existing = {r['uid'] for r in sql('SELECT uid FROM participant WHERE room=? AND joined IS NOT NULL',(rid,))}
            if (add | tags) - roster.keys() or tags - existing - add or any('@' + roster[t]['name'] not in text for t in tags):
                raise HTTPException(422,'Проверьте выбранных сотрудников и упоминания')
            def post(kind, content, targets, token=None):
                seq = sql('''INSERT INTO post(room,uid,author,body,kind,at,mentions,nonce)
                    VALUES(?,?,?,?,?,?,?,?) RETURNING seq''',
                    (rid,uid,name,content,kind,now,json.dumps(sorted(tags) if token else []),token)).fetchone()['seq']
                for target in targets - {uid}:
                    sql('INSERT INTO notice(seq,uid) VALUES(?,?)',(seq,target))
                return seq

            new = add - existing
            logins = {key(login,u):login for login,u in auth.users.items()} if new else {}
            for person in sorted(new):
                label = roster[person]['name']
                sql('''INSERT INTO participant(room,uid,name,invited_by,joined) VALUES(?,?,?,?,?)
                    ON CONFLICT(room,uid) DO UPDATE SET joined=excluded.joined,invited_by=excluded.invited_by,name=excluded.name''',
                    (rid,person,label,uid,now))
                # Preserve deal-based revocation for existing staff. External invitees
                # have an explicit grant for this room only.
                if not allowed(logins[person],deal):
                    sql('INSERT INTO discussion_guest(room,uid) VALUES(?,?) ON CONFLICT DO NOTHING',(rid,person))
                if action != 'open':
                    post('invite',label,{person})
            if action == 'resolve':
                post('resolve','',existing)
            elif action in ('open','text'):
                active = {r['uid'] for r in sql('SELECT uid FROM participant WHERE room=? AND joined IS NOT NULL AND muted=0',(rid,))}
                seq = post(action,text, (active | tags) - (new if action=='text' else set()),nonce)
                if file:
                    filename = Path((file.filename or 'Файл').replace('\\','/')).name[:220] or 'Файл'
                    version = sql('''SELECT count(*) AS n FROM attachment a JOIN post m ON a.seq=m.seq
                                     WHERE m.room=? AND a.filename=?''',(rid,filename)).fetchone()['n'] + 1
                    root.mkdir(parents=True,exist_ok=True)
                    fid = uuid4().hex
                    path = root / fid
                    try:
                        with path.open('xb') as out:
                            while chunk := file.file.read(1024*1024):
                                if out.tell()+len(chunk)>LIMIT:
                                    raise HTTPException(413,'Максимальный размер файла 50 МБ')
                                out.write(chunk)
                        sql('INSERT INTO attachment VALUES(?,?,?,?,?)',(fid,seq,filename,path.stat().st_size,version))
                    except Exception:
                        path.unlink(missing_ok=True)
                        raise
        push.wake()
        return {'id':rid}
    return db
