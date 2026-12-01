import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from push_store import PushStore

class PushStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = PushStore(Path(self.temp.name) / 'push.db')
        self.store.register('device', 'token-one', 'manager')
        self.event = {'id': 1, 'deal_id': 'deal', 'created_at': time.time() + 1}
    def tearDown(self):
        self.temp.cleanup()
    def queue(self):
        self.store.queue_event(self.event, {'manager': 'new'})
    def test_registration_does_not_create_backlog(self):
        self.assertIsNone(self.store.claim())
        self.assertIsNone(self.store.next_delay())
    def test_new_record_is_queued_immediately_and_only_once(self):
        self.queue()
        job = self.store.claim()
        self.assertEqual(json.loads(job['payload'])['kind'], 'new')
        self.store.delivered(job)
        self.queue()
        self.assertIsNone(self.store.claim())
    def test_record_created_before_subscription_is_not_sent(self):
        self.event['created_at'] = time.time() - 100
        self.queue()
        self.assertIsNone(self.store.claim())
    def test_sqlite_clock_rounding_does_not_drop_immediate_notification(self):
        with self.store.db() as db:
            subscribed = db.execute('SELECT subscribed_at FROM push_device WHERE id=?', ('device',)).fetchone()[0]
        self.event['created_at'] = subscribed - .0004
        self.queue()
        self.assertIsNotNone(self.store.claim())
    def test_foreground_ack_does_not_suppress_other_devices(self):
        self.store.register('phone', 'phone-token', 'manager')
        self.store.queue_event(self.event, {'manager': 'new'}, foreground={('device', 'manager')})
        job = self.store.claim()
        self.assertEqual(job['device_id'], 'phone')
        self.store.delivered(job)
        self.assertIsNone(self.store.claim())
        self.queue()
        self.assertIsNone(self.store.claim())
    def test_unrelated_role_does_not_receive_record(self):
        self.store.queue_event(self.event, {'finance': 'new'})
        self.assertIsNone(self.store.claim())
    def test_token_rotation_preserves_subscription_and_uses_latest_token(self):
        self.queue()
        self.store.register('device', 'token-two', 'manager')
        self.assertEqual(self.store.claim()['token'], 'token-two')
    def test_role_switch_removes_old_jobs_and_excludes_old_records(self):
        self.queue()
        self.store.register('device', 'token-one', 'finance')
        self.assertIsNone(self.store.claim())
        self.event['created_at'] = time.time() - 1
        self.store.queue_event(self.event, {'finance': 'new'})
        self.assertIsNone(self.store.claim())
    def test_lease_prevents_duplicate_worker_delivery(self):
        self.queue()
        self.assertIsNotNone(self.store.claim())
        self.assertIsNone(PushStore(self.store.path).claim())
        self.assertGreater(self.store.next_delay(), 0)
    def test_retry_sets_specific_deadline_without_polling(self):
        self.queue()
        job = self.store.claim()
        self.store.retry(job)
        self.assertIsNone(self.store.claim())
        self.assertGreater(self.store.next_delay(), 0)
        with patch('push_store.time.time', return_value=10**12):
            self.assertIsNotNone(self.store.claim())
    def test_disabling_device_removes_pending_jobs(self):
        self.queue()
        self.store.remove('device', 'token-one')
        self.assertIsNone(self.store.claim())
        self.assertIsNone(self.store.next_delay())
    def test_token_is_unique_across_installations(self):
        self.store.register('other-device', 'token-one', 'manager')
        with self.store.db() as db:
            self.assertEqual(db.execute('select count(*) from push_device').fetchone()[0], 1)
    def test_manual_push_requires_matching_device_and_is_rate_limited(self):
        self.assertEqual(self.store.queue_test('device', 'wrong', 'manager'), 'missing')
        self.assertEqual(self.store.queue_test('device', 'token-one', 'finance'), 'missing')
        self.assertEqual(self.store.queue_test('device', 'token-one', 'manager'), 'queued')
        self.assertEqual(self.store.queue_test('device', 'token-one', 'manager'), 'limited')
        self.assertEqual(json.loads(self.store.claim()['payload'])['kind'], 'test')
    def test_previous_polling_schema_migrates_without_losing_subscription(self):
        import sqlite3
        p = Path(self.temp.name) / 'old.db'
        with sqlite3.connect(p) as db:
            db.executescript("CREATE TABLE push_device(id TEXT PRIMARY KEY,token TEXT UNIQUE NOT NULL,agent TEXT NOT NULL,baseline INTEGER NOT NULL DEFAULT 0,last_seen REAL NOT NULL,last_test REAL NOT NULL DEFAULT 0); INSERT INTO push_device VALUES('old','old-token','manager',1,0,0);")
        db.close()
        migrated = PushStore(p)
        migrated.queue_event(self.event, {'manager': 'new'})
        self.assertEqual(migrated.claim()['token'], 'old-token')

if __name__ == '__main__':
    unittest.main()
