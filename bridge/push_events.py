"""Capture committed process records. No inbox polling or clock-based reminders."""
from __future__ import annotations


class EventSource:
    def __init__(self, process_store, process: dict):
        self.store, self.process = process_store, process
        with self.store.lock:
            self.store.db.executescript('''
                CREATE TABLE IF NOT EXISTS push_event_outbox (
                    event_id INTEGER PRIMARY KEY, created_at REAL NOT NULL, stage TEXT);
            ''')
            columns = {row[1] for row in self.store.db.execute('PRAGMA table_info(push_event_outbox)')}
            if 'stage' not in columns:
                self.store.db.execute('ALTER TABLE push_event_outbox ADD COLUMN stage TEXT')
            self.store.db.executescript('''
                BEGIN;
                DROP TRIGGER IF EXISTS entryx_push_after_event;
                CREATE TRIGGER entryx_push_after_event
                AFTER INSERT ON event
                WHEN NEW.kind IN ('task','problem','held','errand') OR
                    (NEW.kind='stage' AND (instr(NEW.text,'Отложена')>0 OR instr(NEW.text,'Отменена')>0))
                BEGIN
                    INSERT INTO push_event_outbox(event_id,created_at,stage)
                    VALUES(NEW.id,(julianday('now')-2440587.5)*86400.0,
                           (SELECT stage FROM deal WHERE id=NEW.deal_id));
                END;
                COMMIT;
            ''')

    def pending(self) -> list[dict]:
        with self.store.lock:
            rows = self.store.db.execute('''SELECT e.id,e.deal_id,e.kind,e.text,o.created_at,COALESCE(o.stage,d.stage,'')
                FROM push_event_outbox o JOIN event e ON e.id=o.event_id LEFT JOIN deal d ON d.id=e.deal_id
                ORDER BY e.id LIMIT 100''').fetchall()
        stages = {stage['key']: stage['label'] for stage in self.process.get('stages', [])}
        events = [dict(zip(('id', 'deal_id', 'kind', 'text', 'created_at', 'stage'), row)) for row in rows]
        for event in events:
            event['stage'] = stages.get(event['stage'], '')
        return events

    def recipients(self, event: dict) -> dict[str, str]:
        agents, roles = self.process['agents'], self.process['roles']
        kind, text = event['kind'], event['text']
        if kind == 'task':
            owners = {key for key, role in roles.items() if text.startswith(f"Задача для {role['person']}:")}
            return {key: 'new' for key, agent in agents.items() if owners.intersection(agent.get('roles', []))}
        if kind == 'errand':  # поручение или ответ на него — только тому, кому написали
            owners = {key for key, role in roles.items() if text.startswith(f"Для {role['person']}:")}
            return {key: 'errand' for key, agent in agents.items() if owners.intersection(agent.get('roles', []))}
        with self.store.lock:
            involved = {r[0] for r in self.store.db.execute('SELECT DISTINCT role FROM task WHERE deal_id=?', (event['deal_id'],))}
        lead = self.process.get('escalation', {}).get('to', 'zhenya')
        result = {}
        for key, agent in agents.items():
            own_roles = set(agent.get('roles', []))
            is_lead = lead in own_roles
            if kind == 'held':
                eligible = is_lead
            else:
                eligible = is_lead or bool(own_roles.intersection(involved))
                if kind == 'problem' and any(text.startswith(roles[r]['person'] + ':') for r in own_roles):
                    eligible = False
            if eligible:
                result[key] = 'info' if kind == 'stage' else kind
        return result

    def acknowledge(self, event_id: int):
        with self.store.lock:
            self.store.db.execute('DELETE FROM push_event_outbox WHERE event_id=?', (event_id,))
            self.store.db.commit()
