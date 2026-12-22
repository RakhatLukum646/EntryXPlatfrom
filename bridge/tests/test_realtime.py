import asyncio
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from realtime import RealtimeHub


class RealtimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = RealtimeHub(ack_timeout=.02)
        self.hub.bind()
        self.messages = []
        self.payload = {'agent': 'manager', 'kind': 'new', 'deal_id': 'deal', 'notification_id': 'event-1'}

    def connect(self, device='device', agent='manager', visible=True, ack=True):
        hub, messages = self.hub, self.messages
        class Socket:
            async def send_json(self, message):
                messages.append(message)
                if ack:
                    hub.acknowledge(connection, message['data']['notification_id'])
        connection = hub.add(Socket())
        hub.state(connection, device, agent, visible)
        return connection

    async def test_personal_notification_requires_same_login_even_on_same_device(self):
        self.connect('phone').login = 'alice'
        self.connect('phone').login = 'bob'
        await self.hub.broadcast({'manager': self.payload}, installation='phone', login='alice')
        self.assertEqual(len(self.messages), 1)

    async def test_visible_browser_ack_suppresses_only_its_own_device(self):
        self.connect('phone')
        self.connect('desktop', visible=False)
        self.assertEqual(await self.hub.broadcast({'manager': self.payload}), {('phone', 'manager')})
        self.assertEqual(len(self.messages), 1)

    async def test_connected_hidden_browser_never_suppresses_push(self):
        self.connect(visible=False)
        self.assertEqual(await self.hub.broadcast({'manager': self.payload}), set())
        self.assertEqual(self.messages, [])

    async def test_no_ack_falls_back_to_push_even_if_socket_is_open(self):
        self.connect(ack=False)
        self.assertEqual(await self.hub.broadcast({'manager': self.payload}), set())
        self.assertEqual(self.hub.pending, {})

    async def test_stale_presence_and_wrong_role_are_not_used(self):
        stale = self.connect()
        stale.updated = time.monotonic() - 70
        self.connect('other', agent='legal')
        self.assertEqual(await self.hub.broadcast({'manager': self.payload}), set())
        self.assertEqual(self.messages, [])

    async def test_delivery_job_cannot_be_acknowledged_by_other_device(self):
        self.connect('desktop')
        self.assertEqual(await self.hub.broadcast({'manager': self.payload}, installation='phone'), set())
        self.assertEqual(self.messages, [])

    async def test_disconnect_during_delivery_does_not_suppress_push(self):
        connection = self.connect(ack=False)
        task = asyncio.create_task(self.hub.broadcast({'manager': self.payload}))
        await asyncio.sleep(.001)
        self.hub.remove(connection)
        self.assertEqual(await task, set())

    async def test_cancellation_cleans_pending_acknowledgements(self):
        self.connect(ack=False)
        self.hub.ack_timeout = 60
        waiting = asyncio.Event()
        original_wait = asyncio.wait

        async def wait_for_ack(*args, **kwargs):
            waiting.set()
            return await original_wait(*args, **kwargs)

        with patch('realtime.asyncio.wait', side_effect=wait_for_ack):
            task = asyncio.create_task(self.hub.broadcast({'manager': self.payload}))
            try:
                await asyncio.wait_for(waiting.wait(), timeout=2)
                self.assertTrue(self.hub.pending)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.hub.pending, {})

    async def test_cancellation_as_send_completes_is_not_swallowed(self):
        hub = self.hub

        class Socket:
            async def send_json(self, message):
                asyncio.get_running_loop().call_soon(task.cancel)

        connection = hub.add(Socket())
        hub.state(connection, 'device', 'manager', True)
        task = asyncio.create_task(hub.broadcast({'manager': self.payload}))
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.hub.pending, {})

    async def test_notifications_work_without_a_push_subscription(self):
        self.connect('without-push')
        event = {'id': 5, 'deal_id': 'deal'}
        acked = await asyncio.to_thread(self.hub.publish, event, {'manager': 'new'})
        self.assertEqual(acked, {('without-push', 'manager')})

if __name__ == '__main__':
    unittest.main()
