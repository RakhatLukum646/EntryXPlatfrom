from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from push_events import EventSource
from push_store import PushStore
from push_dispatch import PushService

PROCESS = {'roles': {'sales': {'person': 'Sales'}, 'lawyer': {'person': 'Lawyer'}, 'lead': {'person': 'Lead'}},
           'agents': {'manager': {'roles': ['sales']}, 'legal': {'roles': ['lawyer']}, 'boss': {'roles': ['lead']}},
           'escalation': {'to': 'lead'}, 'stages': [{'key':'SVERKA','label':'Сверка'}, {'key':'PODPIS','label':'Подпись и запуск'}]}


class PushEventTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.process = Mock()
        self.process.lock = threading.RLock()
        self.process.db = sqlite3.connect(Path(self.temp.name) / 'bridge.db', check_same_thread=False)
        self.process.db.executescript('CREATE TABLE event(id INTEGER PRIMARY KEY,deal_id TEXT,kind TEXT,text TEXT); CREATE TABLE task(id TEXT,deal_id TEXT,role TEXT); CREATE TABLE deal(id TEXT PRIMARY KEY,stage TEXT);')
        self.source = EventSource(self.process, PROCESS)
        self.store = PushStore(Path(self.temp.name) / 'push.db')
        self.store.register('device', 'token', 'manager')
        self.service = None

    def tearDown(self):
        if self.service:
            self.service.stop()
        self.process.db.close()
        self.temp.cleanup()

    def insert(self, kind='task', text='Задача для Sales: Test', commit=True):
        with self.process.lock:
            self.process.db.execute('INSERT INTO event(deal_id,kind,text) VALUES(?,?,?)', ('deal', kind, text))
            if commit:
                self.process.db.commit()

    def test_trigger_captures_new_record_in_same_transaction(self):
        self.insert(commit=False)
        self.process.db.rollback()
        self.assertEqual(self.source.pending(), [])
        self.insert()
        self.assertEqual(len(self.source.pending()), 1)

    def test_existing_history_is_not_replayed_when_installed(self):
        self.process.db.execute('DROP TRIGGER entryx_push_after_event')
        self.insert()
        EventSource(self.process, PROCESS)
        self.assertEqual(self.source.pending(), [])

    def test_updates_and_normal_process_history_do_not_create_push(self):
        self.insert('done', 'Completed')
        self.insert('stage', 'Normal transition')
        self.process.db.execute("UPDATE event SET text='Changed'")
        self.process.db.commit()
        self.assertEqual(self.source.pending(), [])

    def test_new_task_targets_only_its_role(self):
        self.insert()
        self.assertEqual(self.source.recipients(self.source.pending()[0]), {'manager': 'new'})

    def test_push_keeps_stage_at_creation_even_after_deal_moves(self):
        self.process.db.execute("INSERT INTO deal VALUES('deal','SVERKA')")
        self.insert('task', 'Задача для Sales: Загрузить спецификацию')
        self.process.db.execute("UPDATE deal SET stage='PODPIS' WHERE id='deal'")
        self.process.db.commit()
        event = self.source.pending()[0]
        self.assertEqual(event['stage'], 'Сверка')
        self.store.queue_event(event, self.source.recipients(event))
        import json
        payload = json.loads(self.store.claim()['payload'])
        self.assertEqual(payload['body'], 'Загрузить спецификацию\nЭтап: Сверка')

    def test_old_outbox_migration_preserves_queued_event_without_replaying_history(self):
        self.process.db.execute("INSERT INTO deal VALUES('deal','SVERKA')")
        self.insert()
        event = self.source.pending()[0]
        self.process.db.executescript('DROP TABLE push_event_outbox; CREATE TABLE push_event_outbox(event_id INTEGER PRIMARY KEY,created_at REAL NOT NULL);')
        self.process.db.execute('INSERT INTO push_event_outbox VALUES(?,?)', (event['id'], event['created_at']))
        self.process.db.commit()
        migrated = EventSource(self.process, PROCESS).pending()
        self.assertEqual(len(migrated), 1)
        self.assertEqual(migrated[0]['id'], event['id'])
        self.assertEqual(migrated[0]['stage'], 'Сверка')

    def test_problem_excludes_author_and_targets_involved_roles_and_lead(self):
        self.process.db.executemany('INSERT INTO task VALUES(?,?,?)', [('1', 'deal', 'sales'), ('2', 'deal', 'lawyer')])
        self.process.db.commit()
        self.insert('problem', 'Sales: Problem')
        self.assertEqual(self.source.recipients(self.source.pending()[0]), {'legal': 'problem', 'boss': 'problem'})

    def test_held_targets_lead_and_cancel_targets_participants(self):
        self.insert('held', 'Waiting')
        self.assertEqual(self.source.recipients(self.source.pending()[0]), {'boss': 'held'})
        self.source.acknowledge(self.source.pending()[0]['id'])
        self.insert('stage', 'Отменена')
        self.assertEqual(self.source.recipients(self.source.pending()[0]), {'boss': 'info'})

    def test_delivery_is_woken_by_record_and_does_not_check_inbox_when_idle(self):
        delivered = threading.Event()
        sender = Mock()
        sender.send.side_effect = lambda *_: delivered.set()
        source = Mock(wraps=self.source)
        self.service = PushService(self.store, source, sender)
        self.service.start()
        time.sleep(.05)
        idle_reads = source.pending.call_count
        time.sleep(.05)
        self.assertEqual(source.pending.call_count, idle_reads)
        self.insert()
        started = time.monotonic()
        self.service.wake()
        self.assertTrue(delivered.wait(2), 'Record did not wake delivery')
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(sender.send.call_count, 1)

    def test_restart_recovers_committed_record_and_deduplicates_after_crash(self):
        self.insert()
        event = self.source.pending()[0]
        self.store.queue_event(event, self.source.recipients(event))
        job = self.store.claim()
        self.store.delivered(job)
        # Crash after accepting FCM but before acknowledging the source event.
        sender = Mock()
        self.service = PushService(self.store, EventSource(self.process, PROCESS), sender)
        self.service.tick()
        sender.send.assert_not_called()
        self.assertEqual(self.source.pending(), [])

    def test_acknowledged_realtime_delivery_does_not_send_firebase(self):
        self.insert()
        realtime = Mock()
        realtime.publish.return_value = {('device', 'manager')}
        sender = Mock()
        self.service = PushService(self.store, self.source, sender, realtime=realtime)
        self.service.tick()
        sender.send.assert_not_called()
        self.assertEqual(self.source.pending(), [])

    def test_unacknowledged_realtime_delivery_falls_back_to_firebase(self):
        self.insert()
        realtime = Mock()
        realtime.publish.return_value = set()
        realtime.offer.return_value = False
        sender = Mock()
        self.service = PushService(self.store, self.source, sender, realtime=realtime)
        self.service.tick()
        sender.send.assert_called_once()

if __name__ == '__main__':
    unittest.main()
