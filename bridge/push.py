"""Firebase Web Push adapter with task text and stage in notification previews."""
from __future__ import annotations

import json
import logging
import os
import asyncio
from pathlib import Path
from uuid import UUID
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from push_store import PushStore
from push_events import EventSource
from push_dispatch import PushService, ExpiredToken
from realtime import RealtimeHub
from push_content import TITLES

log = logging.getLogger('entryx.push')



class FirebaseSender:
    def __init__(self, credential: Path, project_id: str, public_url: str):
        import firebase_admin
        from firebase_admin import credentials, messaging
        info = json.loads(credential.read_text())
        if info.get('project_id') != project_id or info.get('type') != 'service_account':
            raise ValueError('Firebase project mismatch')
        self.messaging = messaging
        self.app = firebase_admin.initialize_app(credentials.Certificate(info),
            {'projectId': project_id, 'httpTimeout': 15}, name='entryx-web-push')
        self.public_url = public_url.rstrip('/')

    def send(self, token: str, payload: dict):
        m = self.messaging
        url = self.public_url + '/app?' + urlencode({'agent': payload['agent']}) + (
            '#requests' if payload['kind'] == 'payment' else '#notif')
        title = payload.get('title') or TITLES.get(payload['kind'], TITLES['info'])
        body = payload.get('body') or 'Откройте уведомления EntryX, чтобы посмотреть подробности.'
        message = m.Message(token=token, data={**payload, 'url': url},
            notification=m.Notification(title=title, body=body),
            webpush=m.WebpushConfig(headers={'TTL': '86400', 'Urgency': 'normal'},
                notification=m.WebpushNotification(tag=payload['notification_id']),
                fcm_options=m.WebpushFCMOptions(link=url)))
        try:
            m.send(message, app=self.app)
        except m.UnregisteredError as exc:
            raise ExpiredToken() from exc


class Device(BaseModel):
    installation_id: UUID
    token: str = Field(min_length=20, max_length=4096)
    agent: str = Field(min_length=1, max_length=80)

DEVICE_COOKIE = 'entryx_push_device'


def configure_push(app, crm, engine, db_path: Path, auth=None):
    from engine import PROCESS
    try:
        from auth import PUBLIC
    except ImportError:
        pass
    else:
        # Browsers update the worker without a login session; these assets contain public settings only.
        PUBLIC.update({'/firebase-messaging-sw.js', '/entryx.webmanifest'})
    static = Path(__file__).with_name('static')
    config_path = static / 'firebase-web-config.json'
    config = json.loads(config_path.read_text()) if config_path.is_file() else {}
    vapid = os.getenv('FIREBASE_VAPID_KEY', '')
    credential = Path(os.getenv('FIREBASE_CREDENTIALS', '/run/secrets/firebase-admin.json'))
    public_url = os.getenv('BRIDGE_PUBLIC_URL', '').rstrip('/')
    sender = None
    if config.get('projectId') and vapid and credential.is_file() and urlparse(public_url).scheme == 'https':
        try:
            sender = FirebaseSender(credential, config['projectId'], public_url)
        except Exception as exc:
            log.warning('Firebase push configuration unavailable (%s)', type(exc).__name__)
    hub = RealtimeHub()
    service = PushService(PushStore(db_path.parent / 'push.db'), EventSource(engine.store, PROCESS), sender, realtime=hub)
    if auth is not None:
        def advance_eligible(login, agent):
            auth.refresh()
            allowed = auth.agents_of(login)
            return login in auth.users and (allowed is None or agent in allowed)
        service.advance_eligible = advance_eligible
    engine.store.on_event_created = service.wake
    router = APIRouter()

    def check_access(request: Request, device: Device):
        allowed = getattr(request.state, 'agents', None)
        if allowed is not None and device.agent not in allowed:
            raise HTTPException(403, 'Эта роль вам недоступна')

    @router.websocket('/api/realtime')
    async def realtime(socket: WebSocket):
        from auth import COOKIE
        expected = urlparse(public_url)
        origin = f'{expected.scheme}://{expected.netloc}'
        if socket.headers.get('origin') != origin:
            await socket.close(code=4403)
            return
        if auth is None or not auth.user(socket.cookies.get(COOKIE)):
            await socket.close(code=4401)
            return
        await socket.accept()
        connection = hub.add(socket)
        try:
            await connection.send({'type': 'ready'})
            while True:
                raw = await asyncio.wait_for(socket.receive_text(), timeout=65)
                login = auth.user(socket.cookies.get(COOKIE))
                if not login:
                    await socket.close(code=4401)
                    break
                if len(raw) > 4096:
                    await socket.close(code=1009)
                    break
                message = json.loads(raw)
                if message.get('type') == 'state':
                    installation = str(UUID(message['installation_id']))
                    agent = message['agent']
                    allowed = auth.agents_of(login)
                    if agent not in PROCESS['agents'] or (allowed is not None and agent not in allowed):
                        await socket.close(code=4403)
                        break
                    if not isinstance(message.get('visible'), bool):
                        raise ValueError('Invalid visibility')
                    connection.login = login
                    hub.state(connection, installation, agent, message['visible'])
                    await connection.send({'type': 'state', 'agent': agent})
                elif message.get('type') == 'ack':
                    hub.acknowledge(connection, str(message.get('notification_id', ''))[:128])
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except (ValueError, KeyError, TypeError, AttributeError):
            await socket.close(code=1008)
        finally:
            hub.remove(connection)

    @router.get('/api/push/config')
    def public_config():
        return {'enabled': service.sender is not None, 'firebaseConfig': config, 'vapidKey': vapid}

    @router.post('/api/push/devices')
    def register(device: Device, request: Request):
        check_access(request, device)
        if device.agent not in PROCESS['agents']:
            raise HTTPException(422, 'Неизвестная роль')
        if service.sender is None:
            raise HTTPException(503, 'Push пока не настроены')
        installation_id = str(device.installation_id)
        service.store.register(installation_id, device.token, device.agent, request.state.user)
        response = JSONResponse({'registered': True, 'agent': device.agent})
        response.set_cookie(DEVICE_COOKIE, installation_id, max_age=31536000,
                            httponly=True, secure=True, samesite='lax', path='/')
        return response

    @router.post('/api/push/devices/remove')
    def unregister(device: Device, request: Request):
        check_access(request, device)
        service.store.remove(str(device.installation_id), device.token)
        return {'removed': True}

    @router.post('/api/push/test')
    def test_notification(device: Device, request: Request):
        check_access(request, device)
        if service.sender is None:
            raise HTTPException(503, 'Push пока не настроены')
        result = service.store.queue_test(str(device.installation_id), device.token, device.agent)
        if result == 'missing':
            raise HTTPException(404, 'Браузер не зарегистрирован')
        if result == 'limited':
            raise HTTPException(429, 'Тест можно отправлять раз в минуту')
        service.wake()
        return {'queued': True}

    @router.get('/push-client.js', include_in_schema=False)
    def client_asset():
        return FileResponse(static / 'push-client.js', media_type='text/javascript')

    @router.get('/entryx.webmanifest', include_in_schema=False)
    def web_manifest():
        return JSONResponse({'id': '/app', 'name': 'EntryX', 'short_name': 'EntryX',
            'start_url': '/app', 'scope': '/', 'display': 'standalone',
            'background_color': '#ffffff', 'theme_color': '#ffffff'},
            media_type='application/manifest+json')

    @router.get('/firebase-messaging-sw.js', include_in_schema=False)
    def worker_asset():
        return FileResponse(static / 'firebase-messaging-sw.js', media_type='text/javascript',
            headers={'Service-Worker-Allowed': '/', 'Cache-Control': 'no-cache'})

    app.include_router(router)
    async def startup():
        hub.bind()
        service.start()

    async def shutdown():
        await asyncio.to_thread(service.stop)

    app.on_event('startup')(startup)
    app.on_event('shutdown')(shutdown)
    app.state.push_service = service
    app.state.realtime = hub
    return service
