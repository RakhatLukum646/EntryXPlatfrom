"""Isolated request backend. Start with uvicorn service_app:create_app --factory."""
import json
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from service_transport import MAX_BODY, Verifier, database

class SignedRequests:
    def __init__(self, app, verifier):
        self.app, self.verifier = app, verifier

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        if scope['path'] == '/health' and scope['method'] == 'GET':
            return await self.app(scope, receive, send)
        try:
            body = bytearray()
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect': return
                body.extend(message.get('body', b''))
                if len(body) > MAX_BODY: raise HTTPException(413, 'Запрос слишком большой')
                if not message.get('more_body'): break
            headers = {k.decode('latin1').lower():v.decode('latin1') for k,v in scope['headers']}
            target = scope.get('raw_path', scope['path'].encode()).decode('ascii')
            if scope.get('query_string'): target += '?'+scope['query_string'].decode('ascii')
            from starlette.concurrency import run_in_threadpool
            actor = await run_in_threadpool(self.verifier.verify, scope['method'], target, bytes(body), headers)
            if scope['path'].startswith('/api/service/'):
                if not actor: raise HTTPException(403, 'Service actor required')
                scope.setdefault('state', {}).update(user=actor.login, service_name=actor.name,
                    agents=None if actor.is_admin else [], active_role=actor.active_role,
                    service_view={'role':actor.role, 'profile_id':str(actor.profile_id) if actor.profile_id else None,
                                  'display_name':actor.display_name or actor.name})
            elif scope['path'].startswith('/internal/'):
                if actor: raise HTTPException(403, 'Internal identity required')
            else:
                raise HTTPException(404, 'Not found')
        except HTTPException as error:
            return await JSONResponse({'detail':error.detail}, status_code=error.status_code)(scope, receive, send)
        delivered = False
        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        await self.app(scope, replay, send)

class CoreDeal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=160)
    name: str | None = Field(default=None, max_length=500)
    serviceHandoverDate: str | None = Field(default=None, max_length=100)
    objectAddress: str | None = Field(default=None, max_length=1000)
    factory: str | None = Field(default=None, max_length=500)
    brigadeName: str | None = Field(default=None, max_length=500)
    customerContractNumber: str | None = Field(default=None, max_length=240)

class Snapshot(BaseModel):
    model_config = ConfigDict(extra='forbid')
    items: list[CoreDeal] = Field(max_length=10000)

class CoreSnapshot:
    def __init__(self, path):
        self.path = path
        with database(path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS core_snapshot(id TEXT PRIMARY KEY,body TEXT NOT NULL)')
    def save(self, items):
        with database(self.path) as db:
            db.execute('DELETE FROM core_snapshot')
            db.executemany('INSERT INTO core_snapshot VALUES(?,?)', [(r['id'],json.dumps(r)) for r in items])
    def list(self, table):
        if table != 'opportunities': raise ValueError('Unsupported Core collection')
        with database(self.path) as db:
            return [json.loads(r[0]) for r in db.execute('SELECT body FROM core_snapshot ORDER BY id')]
    def get(self, table, identifier):
        return next((r for r in self.list(table) if r['id']==identifier), None)

def create_app():
    # Fail closed before opening any source connection if the deployment key is missing.
    path = Path(os.getenv('SERVICE_TASKS_DB', '/data/service-tasks.db'))
    verifier = Verifier(os.getenv('SERVICE_API_SECRET', ''), path.with_name('service-auth.db'))
    app = FastAPI(title='EntryX Service API', version='1.0', docs_url=None, redoc_url=None, openapi_url=None)
    snapshot = CoreSnapshot(path.with_name('service-core.db'))
    from service import configure_service
    client = configure_service(app, crm=snapshot, serve_ui=False)
    app.state.source = client
    app.add_middleware(SignedRequests, verifier=verifier)

    @app.get('/health')
    def health(): return {'ok':True}

    @app.get('/internal/profiles')
    def profiles():
        return {'items':client.call('GET','profiles',params={'role':'eq.installer','select':'id,full_name,role','order':'full_name.asc','limit':'1000'})}

    @app.post('/internal/core')
    def core(value: Snapshot):
        items=[r.model_dump() for r in value.items]
        snapshot.save(items)
        return {'created':client.business.sync_core(items)}

    @app.get('/internal/alerts')
    def alerts(): return {'items':client.business.alerts()}

    return app
