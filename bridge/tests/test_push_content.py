import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from push_content import notification_content
from push_store import event_payload
from push import FirebaseSender


class PushContentTests(unittest.TestCase):
    def test_task_name_and_stage_are_shown_without_internal_owner_prefix(self):
        event = {'id':1, 'deal_id':'deal', 'kind':'task', 'text':'Задача для Юлия: Подписать спецификации', 'stage':'Подпись и запуск'}
        payload = event_payload(event, 'zakupka', 'new')
        self.assertEqual(payload['title'], 'EntryX: новая задача')
        self.assertEqual(payload['body'], 'Подписать спецификации\nЭтап: Подпись и запуск')
        self.assertEqual(payload['agent'], 'zakupka')
        self.assertTrue(all(isinstance(value, str) for value in payload.values()))

    def test_problem_text_and_missing_stage_remain_readable(self):
        self.assertEqual(notification_content({'kind':'problem','text':'Юлия: завод задерживает поставку'}, 'problem')['body'], 'Юлия: завод задерживает поставку')
        self.assertEqual(notification_content({'kind':'held','text':'Стоит: не получен аванс','stage':'Аванс заводу'}, 'held')['body'], 'Стоит: не получен аванс\nЭтап: Аванс заводу')

    def test_unicode_previews_are_bounded_for_notification_and_data_payloads(self):
        for value in ('я'*2000, '🚪'*2000, 'x'*2000):
            payload = event_payload({'id':1, 'deal_id':'deal', 'kind':'task', 'text':value, 'stage':'Этап '*200}, 'manager', 'new')
            message = {'data':{**payload, 'url':'https://example.com/app?agent=manager#notif'},
                       'notification':{'title':payload['title'],'body':payload['body']}}
            self.assertLess(len(json.dumps(message).encode()), 3500)
            self.assertNotIn('\ufffd', payload['body'])

    def test_firebase_receives_preview_instead_of_generic_body(self):
        sender = FirebaseSender.__new__(FirebaseSender)
        construct = lambda **kw: kw
        sender.messaging = SimpleNamespace(Message=construct, Notification=construct, WebpushConfig=construct,
            WebpushNotification=construct, WebpushFCMOptions=construct, send=Mock(), UnregisteredError=RuntimeError)
        sender.app = object(); sender.public_url = 'https://example.com'
        payload = event_payload({'id':1, 'deal_id':'deal', 'kind':'task', 'text':'Задача для Данил: Загрузить договор', 'stage':'Договор с заказчиком'}, 'manager', 'new')
        sender.send('test-device-token', payload)
        message = sender.messaging.send.call_args.args[0]
        self.assertEqual(message['notification']['body'], 'Загрузить договор\nЭтап: Договор с заказчиком')
        self.assertEqual(message['data']['body'], message['notification']['body'])


if __name__ == '__main__':
    unittest.main()
