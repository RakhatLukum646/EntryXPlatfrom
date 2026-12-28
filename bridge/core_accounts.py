"""Persistent job logins, credential versions, actor history and task assignments."""
import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from service_accounts import password_hash

ADMIN_ROLE = 'admin'  # не роль процесса: видит все сделки и управляет сотрудниками
RESET_SECONDS = 30 * 60
RESET_PAUSE = 60
INVITE_SECONDS = 7 * 24 * 3600
PASSWORD_RULES = (  # правила пароля, который сотрудник задаёт сам (правка Юсупа 18.12)
    ('не меньше 8 символов', lambda p: len(p) >= 8),
    ('заглавная буква', lambda p: any(c.isupper() for c in p)),
    ('цифра', lambda p: any(c.isdigit() for c in p)),
    ('спецсимвол', lambda p: any(not c.isalnum() and not c.isspace() for c in p)),
)


class ResetRefused(ValueError):
    def __init__(self, message, status=404):
        super().__init__(message)
        self.status = status


def password_problems(password):
    """Невыполненные правила; пустой список — пароль подходит."""
    return [label for label, ok in PASSWORD_RULES if not ok(password)]
EMAIL = re.compile(r'^[^@\s,;|]+@[^@\s,;|]+\.[^@\s,;|]+$')

ROSTER = [
    ('admin', 'Администратор', ['admin']),
    ('coo', 'Женя', ['zhenya']), ('cfo', 'Мадина', ['madina']), ('procurement', 'Юлия', ['yulia']),
    ('manager1', 'Данил', ['manager']), ('manager2', 'Гульбану', ['manager']), ('manager3', 'Влад', ['manager']),
    ('manager4', 'Максим', ['manager']),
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
            if 'deal_scope' not in {r['name'] for r in db.execute('PRAGMA table_info(core_accounts)')}:
                db.execute('ALTER TABLE core_accounts ADD COLUMN deal_scope TEXT')
            if 'email' not in {r['name'] for r in db.execute('PRAGMA table_info(core_accounts)')}:
                db.execute('ALTER TABLE core_accounts ADD COLUMN email TEXT')
            # Архив вместо удаления: входа нет, в списке не мешает, история и прежние задачи на месте.
            if 'archived' not in {r['name'] for r in db.execute('PRAGMA table_info(core_accounts)')}:
                db.execute('ALTER TABLE core_accounts ADD COLUMN archived INTEGER NOT NULL DEFAULT 0')
            db.execute('CREATE TABLE IF NOT EXISTS core_password_resets(token_hash TEXT PRIMARY KEY,login TEXT NOT NULL,version INTEGER NOT NULL,created REAL NOT NULL,expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS previous_logins(login TEXT PRIMARY KEY, account_id TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS core_invites(token_hash TEXT PRIMARY KEY,login TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL)')
            for prefix, name, roles in ROSTER:
                if db.execute('SELECT 1 FROM previous_logins WHERE login=?',(prefix+'@entryx.kz',)).fetchone():
                    continue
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
        data = dict(row)
        # Сам хеш наружу не отдаём, только признак: странице сотрудников нужно знать, есть ли пароль.
        return {**{k: (json.loads(v) if k in ('roles', 'deal_scope') and v else bool(v) if k == 'active' else v)
                   for k,v in data.items() if k not in ('password_hash', 'archived')},
                'archived': bool(data.get('archived')),
                'has_password': bool(data.get('password_hash'))}

    def list(self):
        with self.connect() as db:
            return [self.public(row) for row in db.execute('SELECT * FROM core_accounts ORDER BY login')]

    def users(self, process):
        with self.connect() as db:
            return {r['login']: {'encoded_password': r['password_hash'], 'name': r['name'], 'roles': json.loads(r['roles']),
                                'agents': None if ADMIN_ROLE in json.loads(r['roles']) else ['foreman'] if json.loads(r['roles'])==['foreman'] else
                                          sorted({process['roles'][role]['agent'] for role in json.loads(r['roles']) if role in process['roles']}),
                                'session_version': str(r['version']), 'account_id': r['id']}
                    for r in db.execute('SELECT * FROM core_accounts WHERE active=1 AND archived=0 AND password_hash IS NOT NULL')}

    def save(self, login, name, roles, actor, *, active=False, twenty_member_id=None, password=None, email=None, deal_scope=None, edit_id=None):
        login = login.strip().lower()
        if not login or any(c in login for c in '|\r\n') or len(login)>160:
            raise ValueError('Некорректный должностной логин')
        if not name.strip() or not roles:
            raise ValueError('Заполните имя и роли')
        if password is not None and len(password)<8:
            raise ValueError('Пароль должен содержать не меньше 8 символов')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM core_accounts WHERE login=?', (login,)).fetchone()
            if edit_id == '' and old:
                raise ValueError('Этот логин уже занят')
            if edit_id:
                if old and old['id'] != edit_id:
                    raise ValueError('Этот логин уже занят')
                old = db.execute('SELECT * FROM core_accounts WHERE id=?',(edit_id,)).fetchone()
                if not old:
                    raise ValueError('Сотрудник не найден')
            if db.execute('SELECT 1 FROM previous_logins WHERE login=? AND account_id!=?', (login,old['id'] if old else '')).fetchone():
                raise ValueError('Логин ранее использовался другим сотрудником')
            if db.execute('SELECT 1 FROM core_accounts WHERE email=? AND id!=?',(login,old['id'] if old else '')).fetchone():
                raise ValueError('Логин совпадает с почтой другого сотрудника')
            if old and old['login'] != login:
                previous = old['login']
                db.execute('INSERT OR IGNORE INTO previous_logins VALUES(?,?)',(previous,old['id']))
                db.execute('UPDATE core_accounts SET login=? WHERE id=?',(login,old['id']))
                db.execute('UPDATE core_assignments SET login=? WHERE login=?',(login,previous))
                db.execute('UPDATE core_account_history SET login=? WHERE login=?',(login,previous))
                db.execute('DELETE FROM core_password_resets WHERE login=?',(previous,))
            encoded = password_hash(password) if password else old['password_hash'] if old else None
            # None — почту не меняли; пустая строка — убрали.
            email = (old['email'] if old else None) if email is None else email.strip().lower() or None
            if email and (len(email) > 160 or not EMAIL.match(email)):
                raise ValueError('Почта должна быть вида name@company.kz')
            if email and db.execute('SELECT 1 FROM core_accounts WHERE login!=? AND (email=? OR login=?)', (login, email, email)).fetchone():
                raise ValueError('Эта почта уже указана у другого сотрудника')
            if active and old and old['archived']:
                raise ValueError('Сотрудник в архиве. Сначала верните его.')
            if active and not encoded:
                raise ValueError('Сначала выдайте сотруднику пароль')
            data = (login, old['id'] if old else str(uuid4()), name.strip(), json.dumps(sorted(set(roles))), encoded,
                    old['version']+1 if old else 1, int(active), twenty_member_id or None, old['created_at'] if old else now())
            db.execute('INSERT INTO core_accounts(login,id,name,roles,password_hash,version,active,twenty_member_id,created_at,email) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(login) DO UPDATE SET name=excluded.name,roles=excluded.roles,password_hash=excluded.password_hash,version=excluded.version,active=excluded.active,twenty_member_id=excluded.twenty_member_id,email=excluded.email', (*data, email))
            if deal_scope is not None:
                if deal_scope and db.execute("SELECT 1 FROM core_assignments WHERE login=? LIMIT 1", (login,)).fetchone():
                    raise ValueError("Ограничение доступно до первого назначения")
                db.execute("UPDATE core_accounts SET deal_scope=? WHERE login=?", (json.dumps(deal_scope) if deal_scope else None, login))
            body = {'before': self.public(old) if old else None, 'after': {'login': login, 'name': name.strip(), 'roles': roles, 'active': active, 'email': email}, 'password_reset': bool(password), 'deal_scope':deal_scope}
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()),login,actor,now(),json.dumps(body,ensure_ascii=False)))
        return next(r for r in self.list() if r['login']==login)

    def login_by_email(self, email):
        with self.connect() as db:
            row = db.execute('SELECT login FROM core_accounts WHERE email=?', (email.strip().lower(),)).fetchone()
            return row['login'] if row else None

    def start_reset(self, email):
        """(почта, имя, одноразовый токен). В базе лежит только хеш токена; новая ссылка отменяет прежнюю.
        ResetRefused с причиной: такой почты нет, доступ выключен, письмо уже ушло меньше минуты назад."""
        value, now_ts = email.strip().lower(), time.time()
        with self.connect() as db:
            row = db.execute('SELECT * FROM core_accounts WHERE email=?', (value,)).fetchone()
            if not row:
                raise ResetRefused('Такого пользователя нет')
            if not row['active'] or not row['password_hash']:
                raise ResetRefused('Доступ для этой почты выключен. Обратитесь к администратору.')
            if db.execute('SELECT 1 FROM core_password_resets WHERE login=? AND created>?', (row['login'], now_ts - RESET_PAUSE)).fetchone():
                raise ResetRefused('Письмо уже отправлено. Повторно можно через минуту.', 429)
            token = secrets.token_urlsafe(32)
            db.execute('DELETE FROM core_password_resets WHERE login=? OR expires<=?', (row['login'], now_ts))
            db.execute('INSERT INTO core_password_resets VALUES(?,?,?,?,?)',
                       (self._token_hash(token), row['login'], row['version'], now_ts, now_ts + RESET_SECONDS))
        return row['email'], row['name'], token

    @staticmethod
    def _token_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def finish_reset(self, token, password):
        """Меняет пароль по ссылке из письма. Версия учётки растёт, поэтому прежние сессии перестают действовать."""
        if (missing := password_problems(password)):
            raise ValueError('В пароле не хватает: ' + ', '.join(missing))
        encoded, key = password_hash(password), self._token_hash(token)
        expired = ValueError('Ссылка недействительна или устарела. Запросите новую.')
        with self.connect() as db:
            reset = db.execute('SELECT * FROM core_password_resets WHERE token_hash=? AND expires>?', (key, time.time())).fetchone()
            # DELETE — замок на ссылку: из двух одновременных запросов пароль сменит только один.
            if not reset or db.execute('DELETE FROM core_password_resets WHERE token_hash=?', (key,)).rowcount != 1:
                raise expired
            changed = db.execute('UPDATE core_accounts SET password_hash=?,version=version+1 WHERE login=? AND version=? AND active=1',
                                 (encoded, reset['login'], reset['version'])).rowcount
            if not changed:
                raise expired
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)',
                       (str(uuid4()), reset['login'], reset['login'], now(), json.dumps({'password_reset': 'по ссылке из письма'}, ensure_ascii=False)))
        return reset['login']

    def archive(self, login, actor, open_task_ids):
        """В архив: доступ закрыт, сессии завершены, ссылки отменены. С открытыми задачами нельзя — сначала переназначить."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM core_accounts WHERE login=?', (login,)).fetchone()
            if not row:
                raise ValueError('Сотрудник не найден')
            tasks = {r['task_id'] for r in db.execute('SELECT task_id FROM core_assignments WHERE login=?', (login,))}
            if busy := len(tasks & set(open_task_ids)):
                raise ValueError(f'У сотрудника открытых задач: {busy}. Сначала переназначьте их в «Назначениях задач».')
            db.execute('UPDATE core_accounts SET archived=1,active=0,version=version+1 WHERE login=?', (login,))
            db.execute('DELETE FROM core_invites WHERE login=?', (login,))
            db.execute('DELETE FROM core_password_resets WHERE login=?', (login,))
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()), login, actor, now(),
                       json.dumps({'archived': 'доступ закрыт, учётка в архиве'}, ensure_ascii=False)))
        return row['name']

    def restore(self, login, actor):
        """Из архива: учётка снова в списке, доступ выключен — включить его или выслать приглашение."""
        with self.connect() as db:
            row = db.execute('SELECT * FROM core_accounts WHERE login=? AND archived=1', (login,)).fetchone()
            if not row:
                raise ValueError('В архиве такого сотрудника нет')
            db.execute('UPDATE core_accounts SET archived=0 WHERE login=?', (login,))
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()), login, actor, now(),
                       json.dumps({'archived': 'возвращён из архива'}, ensure_ascii=False)))
        return row['name']

    # --- приглашения: личная ссылка, по которой сотрудник сам задаёт почту и пароль ---------------
    def invite(self, login, actor):
        """Одноразовая ссылка на 7 дней. Новая отменяет прежнюю; текущий пароль работает, пока приглашение не принято."""
        with self.connect() as db:
            row = db.execute('SELECT * FROM core_accounts WHERE login=?', (login,)).fetchone()
            if not row:
                raise ValueError('Сотрудник не найден')
            if ADMIN_ROLE in json.loads(row['roles']):
                raise ValueError('Администратору приглашение не нужно')
            if row['archived']:
                raise ValueError('Сотрудник в архиве. Сначала верните его.')
            token, now_ts = secrets.token_urlsafe(32), time.time()
            db.execute('DELETE FROM core_invites WHERE login=? OR expires<=?', (login, now_ts))
            db.execute('INSERT INTO core_invites VALUES(?,?,?,?)', (self._token_hash(token), login, now_ts, now_ts + INVITE_SECONDS))
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()), login, actor, now(),
                       json.dumps({'invite': 'выдана ссылка-приглашение на 7 дней'}, ensure_ascii=False)))
        return token

    def invite_everyone(self, actor):
        """Ссылки всем, кроме администраторов, бригадиров и учёток, выключенных намеренно (пароль был, доступ снят)."""
        out = []
        for person in self.list():
            if person['archived'] or ADMIN_ROLE in person['roles'] or person['roles'] == ['foreman'] or (person['has_password'] and not person['active']):
                continue
            out.append({'login': person['login'], 'name': person['name'], 'token': self.invite(person['login'], actor)})
        return out

    def invite_info(self, token):
        with self.connect() as db:
            row = db.execute('SELECT a.login,a.name,a.email FROM core_invites i JOIN core_accounts a ON a.login=i.login '
                             'WHERE i.token_hash=? AND i.expires>?', (self._token_hash(token), time.time())).fetchone()
        return dict(row) if row else None

    def accept_invite(self, token, email, password):
        """Сотрудник указал почту и пароль: доступ включается, прежние сессии завершаются."""
        if (missing := password_problems(password)):
            raise ValueError('В пароле не хватает: ' + ', '.join(missing))
        email, key = email.strip().lower(), self._token_hash(token)
        if len(email) > 160 or not EMAIL.match(email):
            raise ValueError('Почта должна быть вида name@mail.kz')
        expired = ValueError('Приглашение недействительно или устарело. Попросите администратора прислать новое.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            invite = db.execute('SELECT * FROM core_invites WHERE token_hash=? AND expires>?', (key, time.time())).fetchone()
            if not invite:
                raise expired
            login = invite['login']
            if db.execute('SELECT 1 FROM core_accounts WHERE login!=? AND (email=? OR login=?)', (login, email, email)).fetchone():
                raise ValueError('Эта почта уже указана у другого сотрудника')
            db.execute('DELETE FROM core_invites WHERE login=?', (login,))
            db.execute('DELETE FROM core_password_resets WHERE login=?', (login,))
            db.execute('UPDATE core_accounts SET email=?,password_hash=?,active=1,version=version+1 WHERE login=?',
                       (email, password_hash(password), login))
            db.execute('INSERT INTO core_account_history VALUES(?,?,?,?,?)', (str(uuid4()), login, login, now(),
                       json.dumps({'invite': 'принято: сотрудник указал почту и пароль', 'email': email}, ensure_ascii=False)))
        return login

    def history(self, login):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT login,actor,at,body FROM core_account_history WHERE login=? ORDER BY at DESC', (login,))]

    def include_created_deal(self, login, deal_id, actor):
        """Only after a successful create. Never expand access during sync or lookup."""
        if not deal_id:
            raise ValueError("Нет идентификатора новой сделки")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM core_accounts WHERE login=? AND active=1 AND archived=0",
                             (login,)).fetchone()
            if not row or "manager" not in json.loads(row["roles"]):
                raise ValueError("Менеджер недоступен")
            scope = json.loads(row["deal_scope"] or "[]")
            if not scope or deal_id in scope:
                return
            db.execute("UPDATE core_accounts SET deal_scope=? WHERE login=?",
                       (json.dumps([*scope, deal_id]), login))
            db.execute("INSERT INTO core_account_history VALUES(?,?,?,?,?)",
                       (str(uuid4()), login, actor, now(), json.dumps({"created_deal": deal_id})))

    def resolve(self, role, deal):
        people = [p for p in self.list() if p['active'] and role in p['roles']
                  and (not p.get('deal_scope') or deal.get('id') in p['deal_scope'])]
        preferred = deal.get('managerLogin') if role=='manager' else None
        if preferred:
            with self.connect() as db:
                prior = db.execute('SELECT account_id FROM previous_logins WHERE login=?',(preferred,)).fetchone()
            return next((p for p in people if p['login']==preferred or (prior and p['id']==prior[0])), None)
        owner = deal.get('ownerId')
        member = next((p for p in people if owner and p['twenty_member_id']==owner), None)
        if role == 'manager' and (deal.get('stage') or '').startswith('SALES_'):
            return member
        return member or next(iter(people), None)

    def assign(self, task_id, deal_id, role, login, actor):
        person = next((p for p in self.list() if p['login']==login and p['active'] and role in p['roles']), None)
        if person and person.get('deal_scope') and deal_id not in person['deal_scope']:
            raise ValueError('Сделка вне разрешённого списка сотрудника')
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

    def deal_assignments(self, deal_id):
        """Все назначения сделки одним запросом: {task_id: строка}. Доска CRM раньше открывала базу на каждую задачу."""
        with self.connect() as db:
            rows = db.execute('SELECT a.*,u.name,u.twenty_member_id,u.active,u.roles FROM core_assignments a JOIN core_accounts u USING(login) WHERE a.deal_id=?',(deal_id,)).fetchall()
            return {r['task_id']: dict(r) for r in rows}

    def visible(self, task_id, login):
        assigned = self.assignment(task_id)
        return bool(assigned and assigned['active'] and assigned['login']==login and assigned['role'] in json.loads(assigned['roles']))

    def visible_deal_ids(self, login, *, role=None):
        """Board equivalent of visible_deal, one connection for all deals."""
        with self.connect() as db:
            account = db.execute("SELECT roles,deal_scope FROM core_accounts WHERE login=? AND active=1",
                                 (login,)).fetchone()
            if not account:
                return set()
            roles = json.loads(account["roles"])
            if roles == ["foreman"] and role is None:
                return set(json.loads(account["deal_scope"] or "[]"))
            rows = db.execute("SELECT deal_id,role FROM core_assignments WHERE login=?", (login,))
            return {row["deal_id"] for row in rows if row["role"] in roles and (role is None or row["role"] == role)}

    def visible_deal(self, deal_id, login, *, include_manager=True):
        with self.connect() as db:
            account=db.execute('SELECT roles,deal_scope,active FROM core_accounts WHERE login=?',(login,)).fetchone()
            if account and json.loads(account['roles'])==['foreman']:
                return bool(account['active'] and deal_id in json.loads(account['deal_scope'] or '[]'))
            rows=db.execute('SELECT a.role,u.roles,u.active FROM core_assignments a JOIN core_accounts u USING(login) WHERE a.deal_id=? AND a.login=?',(deal_id,login))
            return any(row['active'] and row['role'] in json.loads(row['roles'])
                       and (include_manager or row['role'] != 'manager') for row in rows)
