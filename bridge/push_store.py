"""Persistent browser subscriptions and deduplication for the existing inbox."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from push_content import notification_content


def event_payload(event: dict, agent: str, kind: str) -> dict:
    key = hashlib.sha256(f"event:{event['id']}".encode()).hexdigest()
    return {'agent': agent, 'kind': kind, 'deal_id': event['deal_id'], 'notification_id': key,
            **notification_content(event, kind)}

class PushStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS push_device (
                    id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, agent TEXT NOT NULL,
                    baseline INTEGER NOT NULL DEFAULT 0, last_seen REAL NOT NULL,
                    last_test REAL NOT NULL DEFAULT 0, subscribed_at REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS push_seen (
                    device_id TEXT NOT NULL REFERENCES push_device(id) ON DELETE CASCADE,
                    event_key TEXT NOT NULL, seen_at REAL NOT NULL,
                    PRIMARY KEY(device_id,event_key));
                CREATE TABLE IF NOT EXISTS push_job (
                    device_id TEXT NOT NULL REFERENCES push_device(id) ON DELETE CASCADE,
                    event_key TEXT NOT NULL, agent TEXT NOT NULL, payload TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
                    lease_until REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(device_id,event_key));
            ''')
            columns = {r[1] for r in db.execute('PRAGMA table_info(push_device)')}
            if 'login' not in columns:
                db.execute("ALTER TABLE push_device ADD COLUMN login TEXT NOT NULL DEFAULT ''")
            if 'subscribed_at' not in columns:
                db.execute('ALTER TABLE push_device ADD COLUMN subscribed_at REAL NOT NULL DEFAULT 0')
                db.execute('UPDATE push_device SET subscribed_at=?', (time.time(),))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, device_id: str, token: str, agent: str, login: str = ''):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM push_device WHERE token=? AND id<>?', (token, device_id))
            previous = db.execute('SELECT agent,login FROM push_device WHERE id=?', (device_id,)).fetchone()
            if previous and (previous['agent'], previous['login']) != (agent, login):
                db.execute('DELETE FROM push_seen WHERE device_id=?', (device_id,))
                db.execute('DELETE FROM push_job WHERE device_id=?', (device_id,))
                db.execute('UPDATE push_device SET baseline=0,subscribed_at=? WHERE id=?', (time.time(), device_id))
            db.execute('''INSERT INTO push_device(id,token,agent,login,last_seen,subscribed_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET token=excluded.token,agent=excluded.agent,
                login=excluded.login,last_seen=excluded.last_seen''',
                (device_id, token, agent, login, time.time(), time.time()))

    def disconnect(self, device_id: str, login: str):
        with self.db() as db:
            db.execute('DELETE FROM push_device WHERE id=? AND login=?', (device_id, login))

    def queue_advance(self, notice, eligible):
        from datetime import datetime
        created = datetime.fromisoformat(notice['at']).timestamp()
        key = hashlib.sha256(f"advance:{notice['id']}".encode()).hexdigest()
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            devices = db.execute(
                '''SELECT id,agent,login FROM push_device WHERE login<>'' AND subscribed_at<=?
                   AND ((?<>'' AND login=?) OR (?<>'' AND agent=?))''',
                (created + .001, notice['login'], notice['login'], notice['role'], notice['role'])).fetchall()
            for device in devices:
                if not eligible(device['login'], device['agent']):
                    continue
                if not db.execute('INSERT OR IGNORE INTO push_seen VALUES(?,?,?)',
                                  (device['id'], key, now)).rowcount:
                    continue
                payload = {'agent': device['agent'], 'kind': 'advance', 'deal_id': '',
                           'notification_id': key, 'title': 'EntryX: заявка на аванс',
                           'body': notice['text']}
                db.execute('INSERT INTO push_job(device_id,event_key,agent,payload,available_at) VALUES(?,?,?,?,?)',
                           (device['id'], key, device['agent'], json.dumps(payload), now))

    def queue_discussion(self, notice, login):
        from datetime import datetime
        created = datetime.fromisoformat(notice['at']).timestamp()
        key = hashlib.sha256(f"discussion:{notice['seq']}:{notice['uid']}".encode()).hexdigest()
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            devices = db.execute("SELECT id,agent FROM push_device WHERE login=? AND subscribed_at<=?",
                                 (login, created)).fetchall()
            for device in devices:
                if not db.execute('INSERT OR IGNORE INTO push_seen VALUES(?,?,?)',
                                  (device['id'], key, now)).rowcount:
                    continue
                payload = {'agent':device['agent'], 'kind':'discussion', 'deal_id':notice['deal'], 'room_id':dict(notice).get('room'),
                           'notification_id':key, 'recipient':notice['uid'], 'title':'EntryX · Обсуждения',
                           'body':'Есть обновления в обсуждении сделки'}
                db.execute('INSERT INTO push_job(device_id,event_key,agent,payload,available_at) VALUES(?,?,?,?,?)',
                           (device['id'], key, device['agent'], json.dumps(payload), now))

    def queue_payment(self, notice_id, request_id, recipients, at):
        from datetime import datetime
        created = datetime.fromisoformat(at).timestamp()
        key = hashlib.sha256(f"payment:{notice_id}:{request_id}".encode()).hexdigest()
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for login in recipients:
                devices = db.execute('SELECT id,agent FROM push_device WHERE login=? AND subscribed_at<=?',
                                     (login, created)).fetchall()
                for device in devices:
                    if not db.execute('INSERT OR IGNORE INTO push_seen VALUES(?,?,?)',
                                      (device['id'], key, now)).rowcount:
                        continue
                    payload = {'agent': device['agent'], 'kind': 'payment', 'deal_id': '',
                               'notification_id': key, 'title': 'EntryX · Заявка на оплату',
                               'body': 'Статус заявки изменился. Откройте раздел «Заявки».'}
                    db.execute('INSERT INTO push_job(device_id,event_key,agent,payload,available_at) VALUES(?,?,?,?,?)',
                               (device['id'], key, device['agent'], json.dumps(payload), now))

    def remove(self, device_id: str, token: str):
        with self.db() as db:
            db.execute('DELETE FROM push_device WHERE id=? AND token=?', (device_id, token))

    def agents(self) -> list[str]:
        with self.db() as db:
            return [r[0] for r in db.execute('SELECT DISTINCT agent FROM push_device')]

    def queue_test(self, device_id: str, token: str, agent: str) -> str:
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            device = db.execute('SELECT * FROM push_device WHERE id=? AND token=? AND agent=?',
                                (device_id, token, agent)).fetchone()
            if not device:
                return 'missing'
            if device['last_test'] > now - 60:
                return 'limited'
            key = hashlib.sha256(f'test:{device_id}:{now}'.encode()).hexdigest()
            payload = {'agent': agent, 'kind': 'test', 'deal_id': '', 'notification_id': key,
                       'title': 'EntryX: тестовое уведомление', 'body': 'Проверка доставки push-уведомлений.'}
            db.execute('INSERT INTO push_job(device_id,event_key,agent,payload,available_at) VALUES(?,?,?,?,?)',
                       (device_id, key, agent, json.dumps(payload), now))
            db.execute('UPDATE push_device SET last_test=? WHERE id=?', (now, device_id))
            return 'queued'

    def queue_event(self, event: dict, recipients: dict[str, str], foreground=None):
        now = time.time()
        key = hashlib.sha256(f"event:{event['id']}".encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for agent, kind in recipients.items():
                # SQLite's event clock has millisecond precision; Python's registration clock is finer.
                # Treat records in that same clock tick as new, rather than dropping immediate events.
                devices = db.execute('SELECT id FROM push_device WHERE agent=? AND subscribed_at<=?',
                                     (agent, event['created_at'] + .001)).fetchall()
                for device in devices:
                    inserted = db.execute('INSERT OR IGNORE INTO push_seen VALUES(?,?,?)',
                                          (device['id'], key, now)).rowcount
                    if inserted and (device['id'], agent) not in (foreground or set()):
                        payload = event_payload(event, agent, kind)
                        db.execute('INSERT INTO push_job(device_id,event_key,agent,payload,available_at) VALUES(?,?,?,?,?)',
                                   (device['id'], key, agent, json.dumps(payload), now))

    def next_delay(self) -> float | None:
        with self.db() as db:
            row = db.execute('SELECT MIN(MAX(available_at,lease_until)) FROM push_job WHERE attempts<5').fetchone()
        return max(0, row[0] - time.time()) if row and row[0] is not None else None

    def claim(self) -> dict | None:
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT j.*,d.token,d.login FROM push_job j JOIN push_device d ON d.id=j.device_id
                WHERE j.agent=d.agent AND j.available_at<=? AND j.lease_until<=? AND j.attempts<5
                ORDER BY j.available_at LIMIT 1''', (now, now)).fetchone()
            if not row:
                return None
            db.execute('UPDATE push_job SET attempts=attempts+1,lease_until=? WHERE device_id=? AND event_key=?',
                       (now + 90, row['device_id'], row['event_key']))
            return dict(row)

    def delivered(self, job: dict):
        with self.db() as db:
            db.execute('DELETE FROM push_job WHERE device_id=? AND event_key=?', (job['device_id'], job['event_key']))

    def retry(self, job: dict):
        with self.db() as db:
            db.execute('UPDATE push_job SET available_at=?,lease_until=0 WHERE device_id=? AND event_key=?',
                       (time.time() + min(3600, 60 * 2 ** job['attempts']), job['device_id'], job['event_key']))
