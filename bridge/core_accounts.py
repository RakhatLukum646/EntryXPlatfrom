"""Persistent job logins, credential versions, actor history and task assignments."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from service_accounts import password_hash

ROSTER = [
    ('coo', 'Женя', ['zhenya']), ('cfo', 'Мадина', ['madina']), ('procurement', 'Юлия', ['yulia']),
    ('manager1', 'Данил', ['manager']), ('manager2', 'Гульбану', ['manager']), ('manager3', 'Влад', ['manager']),
    ('accountant1', 'Светлана', ['sveta','buh','samal']), ('accountant2', 'Анара', ['anara']),
    ('logistics', 'Руслан', ['ruslan']), ('warehouse', 'Ерканат', ['erkanat']),
    ('installation', 'Александр', ['alex']), ('engineering', 'Султан', ['sultan']),
    ('safety', 'Игорь', ['igor']), ('lawyer', 'Светлана', ['lawyer']),
]

def now():
    return datetime.now(timezone.utc).isoformat()

class CoreAccounts:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS core_accounts(login TEXT PRIMARY KEY,id TEXT UNIQUE NOT NULL,name TEXT NOT NULL,roles TEXT NOT NULL,password_hash TEXT,version INTEGER NOT NULL DEFAULT 1,active INTEGER NOT NULL DEFAULT 0,twenty_member_id TEXT,created_at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS core_account_history(id TEXT PRIMARY KEY,login TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS core_assignments(task_id TEXT PRIMARY KEY,deal_id TEXT NOT NULL,role TEXT NOT NULL,login TEXT NOT NULL,at TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS core_assignment_history(id TEXT PRIMARY KEY,task_id TEXT NOT NULL,actor TEXT NOT NULL,at TEXT NOT NULL,body TEXT NOT NULL)')
            for prefix, name, roles in ROSTER:
                db.execute('INSERT OR IGNORE INTO core_accounts(login,id,name,roles,created_at) VALUES(?,?,?,?,?)',
                           (prefix+'@entryx.kz', str(uuid4()), name, json.dumps(roles), now()))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def public(row):
        return {k: (json.loads(v) if k == 'roles' else bool(v) if k == 'active' else v)
                for k,v in dict(row).items() if k != 'password_hash'}

    def list(self):
        with self.connect() as db:
            return [self.public(row) for row in db.execute('SELECT * FROM core_accounts ORDER BY login')]

    def users(self, process):
        with self.connect() as db:
            return {r['login']: {'encoded_password': r['password_hash'], 'name': r['name'], 'roles': json.loads(r['roles']),
                                'agents': sorted({process['roles'][role]['agent'] for role in json.loads(r['roles']) if role in process['roles']}),
                                'session_version': str(r['version']), 'account_id': r['id']}
                    for r in db.execute('SELECT * FROM core_accounts WHERE active=1 AND password_hash IS NOT NULL')}

    def save(self, login, name, roles, actor, *, active=False, twenty_member_id=None, password=None):
        login = login.strip().lower()
        if not login or any(c in login for c in '|\r\n') or len(login)>160:
            raise ValueError('Некорректный должностной логин')
        if not name.strip() or not roles:
            raise ValueError('Заполните имя и роли')
        if password is not None and len(password)<12:
            raise ValueError('Пароль должен содержать не меньше 12 символов')
        with self.connect() as db:
            old = db.execute('SELECT * FROM core_accounts WHERE login=?', (login,)).fetchone()
            encoded = password_hash(password) if password else old['password_hash'] if old else None
            if active and not encoded:
                raise ValueError('Сначала выдайте сотруднику пароль')
            data = (login, old['id'] if old else str(uuid4()), name.strip(), json.dumps(sorted(set(roles))), encoded,
                    old['version']+1 if old else 1, int(active), twenty_member_id or None, old['created_at'] if old else now())
            db.execute('INSERT INTO core_accounts VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(login) DO UPDATE SET name=excluded.name,roles=excluded.roles,password_hash=excluded.password_hash,version=excluded.version,active=excluded.active,twenty_member_id=excluded.twenty_member_id', data)
            body = {'before': self.public(old) if old else None, 'after': {'name': name.strip(), 'roles': roles, 'active': active}, 'password_reset': bool(password)}
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()),login,actor,now(),json.dumps(body,ensure_ascii=False)))
        return next(r for r in self.list() if r['login']==login)

    def history(self, login):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT login,actor,at,body FROM core_account_history WHERE login=? ORDER BY at DESC', (login,))]

    def resolve(self, role, deal):
        people = [p for p in self.list() if p['active'] and role in p['roles']]
        preferred = deal.get('managerLogin') if role=='manager' else None
        if preferred:
            return next((p for p in people if p['login']==preferred), None)
        owner = deal.get('ownerId')
        return next((p for p in people if owner and p['twenty_member_id']==owner), None) or next(iter(people), None)

    def assign(self, task_id, deal_id, role, login, actor):
        person = next((p for p in self.list() if p['login']==login and p['active'] and role in p['roles']), None)
        if not person:
            raise ValueError('Исполнитель должен быть активным сотрудником этой роли')
        with self.connect() as db:
            previous = db.execute('SELECT login FROM core_assignments WHERE task_id=?', (task_id,)).fetchone()
            if previous and previous['login']==login:
                return person
            db.execute('INSERT INTO core_assignments VALUES(?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET login=excluded.login,at=excluded.at', (task_id,deal_id,role,login,now()))
            body = json.dumps({'previous':previous['login'] if previous else None,'login':login,'name':person['name']},ensure_ascii=False)
            db.execute('INSERT INTO core_assignment_history VALUES(?,?,?,?,?)', (str(uuid4()),task_id,actor,now(),body))
        return person

    def assignment(self, task_id):
        with self.connect() as db:
            row = db.execute('SELECT a.*,u.name,u.twenty_member_id,u.active,u.roles FROM core_assignments a JOIN core_accounts u USING(login) WHERE task_id=?',(task_id,)).fetchone()
            return dict(row) if row else None

    def visible(self, task_id, login):
        assigned = self.assignment(task_id)
        return bool(assigned and assigned['active'] and assigned['login']==login and assigned['role'] in json.loads(assigned['roles']))

    def visible_deal(self, deal_id, login):
        with self.connect() as db:
            rows=db.execute('SELECT a.role,u.roles,u.active FROM core_assignments a JOIN core_accounts u USING(login) WHERE a.deal_id=? AND a.login=?',(deal_id,login))
            return any(row['active'] and row['role'] in json.loads(row['roles']) for row in rows)
