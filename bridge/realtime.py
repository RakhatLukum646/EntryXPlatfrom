"""Authenticated foreground delivery; only a browser ACK suppresses its own push."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from uuid import uuid4

from push_store import event_payload


@dataclass
class Connection:
    socket: object
    id: str = field(default_factory=lambda: str(uuid4()))
    installation: str = ''
    agent: str = ''
    visible: bool = False
    updated: float = 0
    login: str = ''
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, message):
        async with self.send_lock:
            await self.socket.send_json(message)


class RealtimeHub:
    def __init__(self, ack_timeout=1.2):
        self.loop = None
        self.clients = {}
        self.pending = {}
        self.ack_timeout = ack_timeout

    def bind(self):
        self.loop = asyncio.get_running_loop()

    def add(self, socket):
        connection = Connection(socket)
        self.clients[connection.id] = connection
        return connection

    def remove(self, connection):
        self.clients.pop(connection.id, None)
        for (client_id, _), future in list(self.pending.items()):
            if client_id == connection.id and not future.done():
                future.set_result(False)

    def state(self, connection, installation, agent, visible):
        connection.installation, connection.agent = installation, agent
        connection.visible, connection.updated = visible, time.monotonic()

    def acknowledge(self, connection, notification_id):
        future = self.pending.get((connection.id, notification_id))
        if future is not None and not future.done() and connection.visible:
            future.set_result(True)

    async def broadcast(self, payloads, installation=None, login=None):
        waiters = []
        try:
            for connection in list(self.clients.values()):
                if login and connection.login != login:
                    continue
                if not connection.visible or not connection.installation or time.monotonic() - connection.updated > 65:
                    continue
                if installation is not None and installation != connection.installation:
                    continue
                payload = payloads.get(connection.agent)
                if payload is None:
                    continue
                key = (connection.id, payload['notification_id'])
                future = asyncio.get_running_loop().create_future()
                self.pending[key] = future
                waiters.append((key, future, connection.installation, connection.agent))
                try:
                    async with asyncio.timeout(1):
                        await connection.send({'type': 'notification', 'data': payload})
                except Exception:
                    if not future.done():
                        future.set_result(False)
            if not waiters:
                return set()
            await asyncio.wait([w[1] for w in waiters], timeout=self.ack_timeout)
            return {(device, agent) for _, future, device, agent in waiters
                    if future.done() and not future.cancelled() and future.result()}
        finally:
            for key, future, _, _ in waiters:
                self.pending.pop(key, None)
                if not future.done():
                    future.cancel()

    def _call(self, coroutine):
        if self.loop is None or not self.loop.is_running():
            coroutine.close()
            return set()
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return future.result(timeout=self.ack_timeout + 3)
        except Exception:
            future.cancel()
            return set()

    def publish(self, event, recipients):
        return self._call(self.broadcast({agent: event_payload(event, agent, kind) for agent, kind in recipients.items()}))

    def offer(self, job):
        import json
        acked = self._call(self.broadcast({job['agent']: json.loads(job['payload'])}, installation=job['device_id'], login=job.get('login')))
        return (job['device_id'], job['agent']) in acked
