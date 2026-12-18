"""Stateless Streamable HTTP MCP endpoint for the Entryx aggregate report."""
import hashlib
import json
import secrets
import time
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from analytics_reader import aggregate, PERIODS, admin

PATH = '/entryx-mcp'
KEYS = '/api/analytics-mcp/keys'
VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26')
SECTIONS = ('people', 'deals', 'logistics', 'quality')
SCOPES = ('unmarked', 'marked', 'all')
COMMON = ('as_of', 'period_start', 'days', 'scope', 'included', 'crm_total',
          'marked_total', 'unknown_stage', 'caveat')
NO_STORE = {'Cache-Control': 'no-store'}
INSTRUCTIONS = ('Указывай дату, период, выборку и пробелы данных. null не равен нулю. '
                'Сравнивай marked и unmarked отдельно. Фильтр по названию неточен. '
                'Открытые задачи показаны на момент запроса. Суммы в тенге, '
                'win в процентах, margin как доля. Отделяй предположения от фактов.')


def tool(section):
    props = dict(days=dict(type='integer', enum=list(PERIODS), default=30),
                 scope=dict(type='string', enum=list(SCOPES), default='unmarked',
                            description='marked — учебные по названию, unmarked — остальные, all — все'))
    if section:
        props['section'] = dict(type='string', enum=list(SECTIONS))
    return dict(name='entryx_report' if section else 'entryx_current',
                description=('Раздел аналитики Entryx по ролям, сделкам, логистике или качеству.'
                             if section else 'Текущая общая сводка Entryx CRM и показатели за период.'),
                annotations=dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
                inputSchema=dict(type='object', properties=props, additionalProperties=False,
                                 required=['section'] if section else []))


TOOLS = [tool(False), tool(True)]


class Recipient(BaseModel):
    days: int = Field(default=90, ge=1, le=90, strict=True)
    label: str = Field(min_length=1, max_length=80)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def configure_mcp(app, engine, crm, auth):
    store = engine.store
    db = store.db
    with store.lock, db:
        db.execute("""CREATE TABLE IF NOT EXISTS analytics_mcp_keys(
            id TEXT PRIMARY KEY, label TEXT NOT NULL, owner TEXT NOT NULL,
            version TEXT NOT NULL, digest TEXT UNIQUE NOT NULL, expires INTEGER NOT NULL)""")

        if 'last_used' not in {r[1] for r in db.execute("pragma table_info(analytics_mcp_keys)")}:
            db.execute("ALTER TABLE analytics_mcp_keys ADD COLUMN last_used INTEGER")

    @app.get('/analytics-mcp')
    def manage(request: Request):
        admin(request)
        return FileResponse(Path(__file__).with_name('static')/'analytics-mcp.html',
                            headers={**NO_STORE, 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer'})

    @app.get(KEYS)
    def listing(request: Request):
        admin(request)
        with store.lock:
            rows = db.execute('SELECT id,label,owner,expires,last_used FROM analytics_mcp_keys ORDER BY expires DESC').fetchall()
        return JSONResponse([dict(id=i, label=l, owner=o, expires=e,last_used=u) for i,l,o,e,u in rows], headers=NO_STORE)

    def mutation(request):
        admin(request)
        if request.headers.get('x-entryx-mcp') != 'manage':
            raise HTTPException(403)

    @app.post(KEYS)
    def create(request: Request, recipient: Recipient):
        mutation(request)
        owner = request.state.user
        if not recipient.label.strip():
            raise HTTPException(422)
        token = 'exm_' + secrets.token_urlsafe(40)
        key = secrets.token_hex(16)
        with store.lock, db:
            db.execute('INSERT INTO analytics_mcp_keys(id,label,owner,version,digest,expires) VALUES (?,?,?,?,?,?)',
                       (key, recipient.label.strip(), owner, auth.users[owner]['session_version'],
                        digest(token), int(time.time()) + recipient.days * 86400))
        return JSONResponse(dict(id=key, token=token), headers=NO_STORE)

    @app.delete(KEYS+'/{key}')
    def revoke(request: Request, key: str):
        mutation(request)
        with store.lock, db:
            db.execute('DELETE FROM analytics_mcp_keys WHERE id=?', (key,))
        return Response(status_code=204)

    def authorized(token):
        with store.lock:
            row = db.execute('SELECT owner,version FROM analytics_mcp_keys WHERE digest=? AND expires>?',
                             (digest(token), int(time.time()))).fetchone()
        if not row:
            return False
        auth.refresh()
        owner = auth.users.get(row[0], {})
        if owner.get('agents', []) is not None or owner.get('session_version') != row[1]:
            return False
        with store.lock, db:
            now = int(time.time())
            return bool(db.execute("UPDATE analytics_mcp_keys SET last_used=? WHERE digest=? AND expires>?",
                                   (now, digest(token), now)).rowcount)

    def report(days, scope):
        return aggregate(engine, crm.list('opportunities'), days, scope)

    @app.post(PATH)
    async def rpc(request: Request):
        if request.headers.get('origin') not in (None, 'https://claude.ai'):
            return Response(status_code=403)
        scheme, _, token = request.headers.get('authorization', '').partition(' ')
        if scheme.lower() != 'bearer' or not token.startswith('exm_') or not await run_in_threadpool(authorized, token):
            return Response(status_code=401, headers={'WWW-Authenticate': 'Bearer realm="Entryx Analytics"'})
        if request.headers.get('content-type','').split(';')[0].strip().lower() != 'application/json':
            return Response(status_code=415)
        if request.headers.get('mcp-protocol-version', VERSIONS[0]) not in VERSIONS:
            return Response(status_code=400)

        ident = None

        def error(code, message, status=200):
            return JSONResponse(dict(jsonrpc='2.0', id=ident, error=dict(code=code, message=message)),
                                status_code=status, headers=NO_STORE)

        def result(**fields):
            return JSONResponse(dict(jsonrpc='2.0', id=ident, result=fields), headers=NO_STORE)

        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 65536:
                return Response(status_code=413)
            raw.extend(chunk)
        try:
            msg = json.loads(raw)
        except (ValueError, RecursionError):
            return error(-32700, 'Parse error', 400)
        if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
            return error(-32600, 'Invalid request', 400)
        method = msg['method']
        if 'id' not in msg:
            return Response(status_code=202)
        if type(msg['id']) not in (int, str):
            return error(-32600, 'Invalid id', 400)
        ident = msg['id']
        params = msg.get('params', {})
        if not isinstance(params, dict):
            return error(-32602, 'Invalid params')
        if method == 'initialize':
            version = params.get('protocolVersion')
            return result(protocolVersion=version if version in VERSIONS else VERSIONS[0],
                          capabilities={'tools': {}}, serverInfo=dict(name='Entryx Analytics', version='1.0'),
                          instructions=INSTRUCTIONS)
        if method == 'ping':
            return result()
        if method == 'tools/list':
            return result(tools=TOOLS)
        if method != 'tools/call':
            return error(-32601, 'Method not found')
        name = params.get('name')
        args = params.get('arguments', {})
        if name not in ('entryx_current', 'entryx_report') or not isinstance(args, dict):
            return error(-32602, 'Unknown tool or invalid arguments')
        section = args.get('section')
        allowed = {'days', 'scope'}
        if name == 'entryx_report':
            allowed.add('section')
            if section not in SECTIONS:
                return error(-32602, 'Invalid section')
        days, scope = args.get('days', 30), args.get('scope', 'unmarked')
        if set(args) - allowed or type(days) is not int or days not in PERIODS or scope not in SCOPES:
            return error(-32602, 'Invalid arguments')
        try:
            data = await run_in_threadpool(report, days, scope)
            if section:
                data = {key: data[key] for key in (*COMMON, section)}
            return result(content=[dict(type='text', text=json.dumps(data, ensure_ascii=False))],
                          structuredContent=data, isError=False)
        except Exception:
            return result(content=[dict(type='text', text='Сводка Entryx недоступна. Попробуйте позже.')],
                          isError=True)
