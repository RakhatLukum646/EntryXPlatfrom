"""Isolated service desk. Supabase requests are the cards; no CRM flow tasks are created."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from typing import Literal
from service_tasks import NewServiceTask, ServiceTasks, TaskStatusChange
from service_bot import ServiceBot, ServiceQuestion, card_context
from service_reports import MAX_MEDIA, MEDIA_FIELDS, WorkReport, upload_media, save_report
from urllib.parse import quote
from service_access import identity, require_lead, require_request
from service_workflow import ServiceWorkflow, VisitCommand
from threading import RLock

STATUSES = {"open", "in_progress", "closed", "cancelled", "deferred"}
FIELDS = ("id,complex_id,type,status,urgency,work_type,work_detail,problem,note,"
          "product,address,city,planned_date,closed_at,closed_by,created_at,updated_at,"
          "complex:complexes(name,address,city),apartment:apartments(number)")
DETAIL_FIELDS = (FIELDS + ",resident_name,resident_contact,door_type,lock_model,is_replacement,"
                 "is_factory_defect,received_at,planned_by,payment_status,price,amount_paid,paid_at,"
                 "payment_note,stage_quoted_at,stage_approved_at,stage_production_at,stage_delivered_at,bitrix_task_id")


class StatusChange(BaseModel):
    status: Literal["open", "in_progress", "closed", "cancelled", "deferred"]
    expected_updated_at: str


class ServiceClient:
    def __init__(self, url="", key="", transport=None):
        self.url = url.rstrip("/")
        self.key = key
        self.transport = transport

    @property
    def configured(self):
        return bool(self.url and self.key)

    def headers(self):
        headers = {"apikey": self.key, "Prefer": "return=representation"}
        if not self.key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.key}"
        return headers

    def storage(self, method, path, *, body=None, content=None, headers=None):
        if not self.configured:
            raise HTTPException(503, "Сервис ещё не подключён к источнику заявок")
        try:
            with httpx.Client(timeout=60, transport=self.transport, trust_env=False) as http:
                response = http.request(method, self.url + "/storage/v1/" + path,
                                        headers={**self.headers(), **(headers or {})}, json=body, content=content)
            response.raise_for_status()
            return response.json() if response.content else {}
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Не удалось сохранить или открыть файл. Повторите позже.") from None

    def count(self, params):
        if not self.configured:
            raise HTTPException(503, "Сервис ещё не подключён к источнику заявок")
        try:
            with httpx.Client(timeout=20, transport=self.transport, trust_env=False) as http:
                response = http.get(self.url + "/rest/v1/requests", params={"select": "id", **params},
                                    headers={**self.headers(), "Prefer": "count=exact", "Range": "0-0"})
            response.raise_for_status()
            return int(response.headers["Content-Range"].split("/")[-1])
        except (httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(502, "Не удалось загрузить показатели сервиса") from None

    def call(self, method, table, *, params=None, body=None):
        if not self.configured:
            raise HTTPException(503, "Сервис ещё не подключён к источнику заявок")
        try:
            with httpx.Client(timeout=20, transport=self.transport, trust_env=False) as client:
                headers = {"apikey": self.key, "Prefer": "return=representation"}
                if not self.key.startswith("sb_secret_"):
                    headers["Authorization"] = f"Bearer {self.key}"
                response = client.request(method, f"{self.url}/rest/v1/{table}", params=params, json=body,
                                          headers=headers)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, list):
                raise ValueError("Expected records")
            return data
        except (httpx.HTTPError, ValueError):
            # Never expose upstream response bodies, keys or connection details to the browser.
            raise HTTPException(502, "Не удалось обратиться к источнику заявок. Повторите позже.") from None

    def get(self, request_id):
        rows = self.call("GET", "requests", params={"select": DETAIL_FIELDS, "id": f"eq.{request_id}", "limit": "1"})
        if not rows:
            raise HTTPException(404, "Заявка не найдена")
        return rows[0]

    def change_status(self, request_id, change, login):
        row = self.get(request_id)
        if not change.expected_updated_at or row["updated_at"] != change.expected_updated_at:
            raise HTTPException(409, "Заявка уже изменилась. Обновите карточку.")
        if row["status"] == change.status:
            return row
        now = datetime.now(timezone.utc)
        body = {"status": change.status, "updated_at": now.isoformat()}
        if change.status == "closed":
            body.update(closed_at=now.astimezone(timezone(timedelta(hours=5))).date().isoformat(), closed_by=login)
        elif row["status"] == "closed":
            body.update(closed_at=None, closed_by=None)
        rows = self.call("PATCH", "requests", params={"id": f"eq.{request_id}",
                         "updated_at": f"eq.{change.expected_updated_at}", "select": FIELDS}, body=body)
        if not rows:
            raise HTTPException(409, "Заявка уже изменилась. Обновите карточку.")
        return rows[0]


def configure_service(app, auth=None, crm=None, *, serve_ui=True):
    if serve_ui and os.getenv('SERVICE_API_URL'):
        from service_gateway import configure_service_gateway
        return configure_service_gateway(app, auth, crm)
    source_mode=os.getenv('SERVICE_SOURCE','').lower()
    if source_mode not in {'','supabase','local','postgres'}:
        raise ValueError('Unknown SERVICE_SOURCE; use supabase, local or postgres')
    client = ServiceClient(os.getenv("SERVICE_SUPABASE_URL", ""), os.getenv("SERVICE_SUPABASE_KEY", ""))
    read_only = os.getenv("SERVICE_READ_ONLY", "").lower() in {"1", "true", "yes"}
    tasks = ServiceTasks(os.getenv("SERVICE_TASKS_DB") or
                         Path(os.getenv("BRIDGE_DB") or Path(__file__).with_name("data") / "bridge.db").with_name("service-tasks.db"))
    if source_mode=='local':
        from service_local import LocalServiceClient
        client=LocalServiceClient(tasks.path.with_name('service-source.db'),tasks.path.with_name('service-media'))
    elif source_mode=='postgres':
        from service_postgres import PostgresServiceClient
        client=PostgresServiceClient(os.getenv('SERVICE_DATABASE_URL',''),
            os.getenv('SERVICE_FILES_DIR') or tasks.path.with_name('service-files'))
    router = APIRouter()
    bot = ServiceBot()
    workflow = ServiceWorkflow(tasks.path)
    client.workflow = workflow
    workflow_lock = RLock()

    def access(request, request_id=None, lead=False):
        person = identity(request, auth)
        if lead:
            require_lead(person)
        if request_id is not None:
            require_request(person, workflow, request_id)
        return person

    def admin(request):
        access(request, lead=True)

    def decorate_many(rows):
        visits = workflow.get_many(row['id'] for row in rows)
        pairs = []
        for row in rows:
            phase = {'open': 'new', 'in_progress': 'working'}.get(row['status'], row['status'])
            pairs.append((row, visits.get(str(row['id'])) or {'phase': phase, 'version': 0}))
        result = []
        for (row, visit), contract in zip(pairs, business.snapshots(pairs)):
            if contract.get('object'):
                contract['object'] = {k: v for k, v in contract['object'].items() if k not in {'retention_amount','retention_received','retention_remaining','retention_conditions','retention_owner','retention_due','retention_overdue','receipts','documents'}}
            result.append({**row, 'service': visit, 'contract': contract})
        return result

    def decorate(row):
        return decorate_many([row])[0]

    def phase_of(row):
        return row['status'] if row['status'] in {'closed', 'cancelled'} else row['service']['phase']

    def own_rows(person):
        ids = workflow.assigned_ids(person['profile_id'])
        rows = []
        for offset in range(0, len(ids), 100):
            rows += client.call('GET', 'requests', params={'select': FIELDS, 'id': 'in.('+','.join(ids[offset:offset+100])+')',
                                                           'limit': '100', 'order': 'created_at.desc,id.desc'})
        return decorate_many(rows)

    def media_url(request, request_id, media_id):
        url = f'/api/service/requests/{request_id}/media/{media_id}'
        if selected := getattr(request.state, 'active_role', None):
            url += '?agent='+quote(selected, safe='')
        return url

    def writable():
        if read_only:
            raise HTTPException(403, 'Заявки доступны только для просмотра')

    from service_business import configure_service_business
    business=configure_service_business(router,client,workflow,access,writable,tasks.path.with_name('service-business.db'),crm=crm)
    client.business=business
    from service_report_draft import configure_report_draft
    configure_report_draft(router,client,workflow,access,bot)

    @router.get("/service", include_in_schema=False)
    def page(request: Request):
        access(request)
        response = FileResponse(Path(__file__).with_name("static") / "service.html", headers={"Cache-Control": "no-store"})
        if selected := getattr(request.state, 'active_role', None):
            from role_navigation import ROLE_COOKIE
            response.set_cookie(ROLE_COOKIE, selected, httponly=True, samesite='lax',
                                secure=request.url.scheme=='https' or request.headers.get('x-forwarded-proto')=='https', path='/')
        return response

    @router.get("/service-chat.js", include_in_schema=False)
    def chat_script(request: Request):
        access(request)
        return FileResponse(Path(__file__).with_name("static") / "service-chat.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/service/config")
    def config(request: Request):
        person = access(request)
        return {"configured": client.configured, "read_only": read_only, "bot_configured": bot.configured,
                'identity': person, 'active_role':getattr(request.state,'active_role',None), 'can_switch_core': getattr(request.state,'agents',[]) is None, 'technician_closes': False,'source':getattr(client,'source_name','entryx' if getattr(client,'is_local',False) else 'doorapp')}

    @router.get('/api/service/notifications')
    def service_notifications(request: Request, offset: int = 0):
        person = access(request)
        if not 0 <= offset <= 1_000_000:
            raise HTTPException(422, 'Неверная страница')
        ids = workflow.managed_ids() if person['role'] == 'lead' else workflow.assigned_ids(person['profile_id'])
        events = []
        for rid in ids:
            events.extend({'id': e['id'], 'request_id': rid, 'body': e['body'], 'at': e['at']} for e in workflow.history(rid))
            visit = workflow.get(rid)
            if visit.get('report_id'):
                events.append({'id': 'report:'+visit['report_id'], 'request_id': rid,
                               'body': (visit.get('completed_by') or 'Исполнитель')+' отправил фото/видеоотчёт',
                               'at': visit['completed_at']})
        events.sort(key=lambda e: (e['at'], e['id']), reverse=True)
        return {'items': events[offset:offset+50], 'has_more': len(events)>offset+50}

    @router.get("/service-ui.js", include_in_schema=False)
    @router.get("/service-request-ui.js", include_in_schema=False)
    @router.get("/service-refresh.js", include_in_schema=False)
    @router.get("/service-workflow-ui.js", include_in_schema=False)
    @router.get("/service.css", include_in_schema=False)
    def service_asset(request: Request):
        access(request)
        name = request.url.path.rsplit("/", 1)[-1]
        return FileResponse(Path(__file__).with_name("static") / name,
                            media_type="text/javascript" if name.endswith(".js") else "text/css",
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/service/summary")
    def summary(request: Request):
        person = access(request)
        today = datetime.now(timezone(timedelta(hours=5))).date()
        if person['role'] == 'technician':
            rows = own_rows(person)
            return {'active': sum(r['status'] not in {'closed', 'cancelled'} for r in rows),
                    'new': sum(r['service']['phase'] == 'assigned' for r in rows),
                    'closed_week': sum(r['status'] == 'closed' and (r.get('closed_at') or '') >= str(today-timedelta(days=6)) for r in rows)}
        new_filter = {"status": "eq.open"}
        managed = workflow.managed_ids()
        if managed:
            new_filter['id'] = 'not.in.('+','.join(managed)+')'
        return {"active": client.count({"status": "in.(open,in_progress,deferred)"}),
                "new": client.count(new_filter),
                "closed_week": client.count({"status": "eq.closed", "closed_at": f"gte.{today - timedelta(days=6)}",
                                              "and": f"(closed_at.lte.{today})"})}

    @router.get("/api/service/requests")
    def requests(request: Request, status: str = "active", offset: int = 0, phase: str | None = None, limit: int = 50):
        person = access(request)
        if not 1 <= limit <= 50:
            raise HTTPException(422, "Неверный размер страницы")
        if phase is not None and phase not in {'new', 'accepted', 'assigned', 'working', 'problem', 'completed', 'closed', 'deferred', 'cancelled'}:
            raise HTTPException(422, "Неверный этап сервиса")
        if status not in STATUSES | {"active", "all"} or offset < 0 or offset > 1_000_000:
            raise HTTPException(422, "Неверный фильтр")
        if person['role'] == 'technician':
            rows = own_rows(person)
            zone = timezone(timedelta(hours=5))
            today = datetime.now(zone).date()
            yesterday = str(today-timedelta(days=1))
            closed_yesterday = [r for r in rows if r['status'] == 'closed' and r.get('closed_at') == yesterday]
            due = [r for r in rows if phase_of(r) not in {'completed', 'closed', 'cancelled'}
                   and r['service'].get('visit_at')
                   and datetime.fromisoformat(r['service']['visit_at']).astimezone(zone).date() <= today]
            day = {'date': str(today), 'due_count': len(due), 'yesterday_closed': len(closed_yesterday),
                   'yesterday_reports': sum(bool(r['service'].get('report_id')) for r in closed_yesterday)}
            if phase:
                rows = [r for r in rows if phase_of(r) == phase]
            if status == 'active':
                rows = [r for r in rows if r['status'] not in {'closed', 'cancelled'}]
            elif status != 'all':
                rows = [r for r in rows if r['status'] == status]
            rows.sort(key=lambda r: (r['service'].get('visit_at') or '9999', r['id']))
            return {'items': rows[offset:offset+limit], 'has_more': len(rows) > offset+limit, 'day': day}
        params = {"select": FIELDS, "order": "created_at.desc,id.desc", "limit": str(limit+1), "offset": str(offset)}
        if status == "active":
            params["status"] = "in.(open,in_progress,deferred)"
        elif status != "all":
            params["status"] = f"eq.{status}"
        if phase:
            # Apply the local visit stage before pagination, not to a native-status page.
            params['limit'] = '500'
            params['offset'] = '0'
            matched = []
            while len(matched) <= offset + limit:
                batch = client.call('GET', 'requests', params=params)
                matched.extend(r for r in decorate_many(batch) if phase_of(r) == phase)
                if len(batch) < 500:
                    break
                params['offset'] = str(int(params['offset']) + len(batch))
            return {'items': matched[offset:offset+limit], 'has_more': len(matched) > offset+limit}
        rows = client.call("GET", "requests", params=params)
        return {"items": decorate_many(rows[:limit]), "has_more": len(rows) > limit}

    @router.get('/api/service/visits/today')
    def visits_today(request: Request, offset: int = 0, limit: int = 5):
        access(request, lead=True)
        if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 50:
            raise HTTPException(422, 'Неверная страница')
        zone = timezone(timedelta(hours=5))
        today = datetime.now(zone).date()
        ids = []
        for rid in workflow.managed_ids():
            visit = workflow.get(rid)
            value = visit.get('visit_at')
            if value and datetime.fromisoformat(value).astimezone(zone).date() == today:
                ids.append(rid)
        by_id = {}
        # Legacy DoorApp appointments have a date without time. Include all pages.
        start = 0
        while True:
            batch = client.call('GET', 'requests', params={'select': FIELDS, 'planned_date': 'eq.'+str(today),
                'status': 'in.(open,in_progress,deferred)', 'order': 'id.asc', 'limit': '500', 'offset': str(start)})
            by_id.update((r['id'], r) for r in batch)
            if len(batch) < 500:
                break
            start += len(batch)
        for start in range(0, len(ids), 100):
            batch = client.call('GET', 'requests', params={'select': FIELDS, 'id': 'in.('+','.join(ids[start:start+100])+')', 'limit': '100'})
            by_id.update((r['id'], r) for r in batch)
        rows = []
        for row in by_id.values():
            row = decorate(row)
            visit = row['service']
            value = visit.get('visit_at')
            actual_day = datetime.fromisoformat(value).astimezone(zone).date() if value else row.get('planned_date')
            if str(actual_day) == str(today) and phase_of(row) not in {'completed', 'closed', 'cancelled'}:
                rows.append(row)
        rows.sort(key=lambda r: (datetime.fromisoformat(r['service']['visit_at']).astimezone(zone).isoformat()
                                  if r['service'].get('visit_at') else str(today)+'T99', r['id']))
        return {'items': rows[offset:offset+limit], 'has_more': len(rows) > offset+limit,
                'total': len(rows), 'date': str(today), 'timezone': 'Asia/Almaty'}

    @router.get("/api/service/requests/{request_id}")
    def detail(request_id: UUID, request: Request):
        person = access(request, request_id)
        row = client.get(request_id)
        if not read_only:
            workflow.flush_history(client, request_id)
            client.flush_request_edits(request_id)
        history = client.call("GET", "request_history", params={"request_id": f"eq.{request_id}",
                              "select": "id,kind,body,actor_name,created_at,media_paths,media_kinds",
                              "order": "created_at.desc", "limit": "100"})
        media = client.call("GET", "media", params={"request_id": f"eq.{request_id}", "select": MEDIA_FIELDS,
                                                    "order": "created_at.desc", "limit": "100"})
        for item in media:
            item["url"] = media_url(request,request_id,item["id"])
            item.pop("storage_path", None)
        if person['role'] == 'technician':
            for key in ('price', 'amount_paid', 'payment_note', 'payment_status', 'paid_at', 'bitrix_task_id'):
                row.pop(key, None)
        return {"item": decorate(row), "history": history, "media": media,
                'workflow_history': workflow.history(request_id)}

    @router.get("/api/service/requests/{request_id}/media/{media_id}")
    def open_media(request_id: UUID, media_id: UUID, request: Request):
        access(request, request_id)
        records = client.call("GET", "media", params={"id": f"eq.{media_id}", "request_id": f"eq.{request_id}",
                                                       "select": MEDIA_FIELDS})
        if not records:
            raise HTTPException(404, "Файл не найден")
        path = records[0]["storage_path"]
        if not path or path.startswith("/") or ".." in path.split("/") or ":" in path:
            raise HTTPException(422, "Некорректный путь файла")
        if getattr(client,'is_local',False) or getattr(client,'has_local_files',False):
            target=client.file(path)
            if not target.is_file():raise HTTPException(404,'Файл не найден')
            return FileResponse(target,media_type=records[0].get('mime_type') or 'application/octet-stream',headers={'Cache-Control':'no-store'})
        signed = client.storage("POST", "object/sign/request-media/" + quote(path, safe="/"), body={"expiresIn": 3600})
        url = signed.get("signedURL", "")
        if not url.startswith("/object/sign/request-media/"):
            raise HTTPException(502, "Не удалось открыть файл")
        return RedirectResponse(client.url + "/storage/v1" + url, headers={"Cache-Control": "no-store"})

    @router.post("/api/service/requests/{request_id}/media")
    async def add_media(request_id: UUID, request: Request, stage: Literal["before", "after"] = "after"):
        person = access(request, request_id)
        if person['role'] == 'technician' and workflow.get(request_id)['phase'] not in {'assigned', 'working', 'problem'}:
            raise HTTPException(409, 'Заявка уже передана на проверку')
        if read_only:
            raise HTTPException(403, "Заявки доступны только для просмотра")
        if int(request.headers.get("content-length", "0")) > MAX_MEDIA + 1024 * 1024:
            raise HTTPException(413, "Один файл — не больше 25 МБ")
        async with request.form(max_files=1, max_fields=2) as form:
            file = form.get("file")
            if file is None or not hasattr(file, "read"):
                raise HTTPException(422, "Добавьте фото или видео")
            data = await file.read(MAX_MEDIA + 1)
        # Storage and PostgREST are synchronous; do not block realtime's event loop.
        from starlette.concurrency import run_in_threadpool
        item = await run_in_threadpool(upload_media, client, request_id, data, stage)
        item["url"] = media_url(request,request_id,item["id"])
        item.pop("storage_path", None)
        return {"item": item}

    @router.post("/api/service/requests/{request_id}/report")
    def report(request_id: UUID, report: WorkReport, request: Request):
        person = access(request, request_id)
        if not serve_ui and report.close:
            raise HTTPException(403, 'Отправьте отчёт на проверку руководителю')
        if read_only:
            raise HTTPException(403, "Заявки доступны только для просмотра")
        with workflow_lock:
            visit = workflow.get(request_id)
            if visit:
                if report.close:
                    raise HTTPException(403, 'Сначала отправьте отчёт руководителю на проверку')
                if visit['phase'] not in {'assigned', 'working', 'problem'} and visit.get('report_id') != str(report.id):
                    raise HTTPException(409, 'Заявка уже передана на проверку')
            result = save_report(client, request_id, report, request.state.user)
            if visit:
                result['service'] = workflow.complete(request_id, report.id, person,
                                      person['profile_id'] if person['role'] == 'technician' else None)
            return result

    @router.post("/api/service/requests/{request_id}/status")
    def status(request_id: UUID, change: StatusChange, request: Request):
        admin(request)
        if not serve_ui and change.status == 'closed':
            raise HTTPException(409, 'Закрывайте заявку после проверки отчёта через действия выезда')
        if read_only:
            raise HTTPException(403, "Тестовое подключение: доступен только просмотр заявок")
        if workflow.get(request_id):
            raise HTTPException(409, 'Используйте действия назначенного выезда')
        return {"item": client.change_status(request_id, change, request.state.user)}

    @router.get('/api/service/team')
    def team(request: Request):
        admin(request)
        rows = client.call('GET', 'profiles', params={'select': 'id,full_name,work_types,products', 'role': 'eq.installer',
                                                      'order': 'full_name.asc', 'limit': '100'})
        names = {n.strip().casefold() for n in os.getenv('SERVICE_TECHNICIAN_NAMES', 'Дмитрий,Александр').split(',') if n.strip()}
        if names:
            rows = [r for r in rows if (r.get('full_name') or '').casefold() in names]
        today = str(datetime.now(timezone(timedelta(hours=5))).date())
        for row in rows:
            visits = [workflow.get(rid) for rid in workflow.assigned_ids(row['id'])]
            row['today_visits'] = sum(v.get('visit_at', '').startswith(today) and v['phase'] in {'assigned', 'working', 'problem'} for v in visits)
        return {'items': rows}

    @router.post('/api/service/requests/{request_id}/workflow')
    def visit_action(request_id: UUID, command: VisitCommand, request: Request):
        person = access(request, request_id)
        writable()
        if command.action not in {'start', 'problem'}:
            require_lead(person)
        with workflow_lock:
            repeated = workflow.repeat(request_id, command, person)
            if repeated:
                return {'service': repeated, 'history_synced': workflow.flush_history(client, request_id)}
            source = client.get(request_id)
            if source['status'] in {'closed', 'cancelled'} and command.action != 'return':
                raise HTTPException(409, 'Исходная заявка уже закрыта; верните её в работу')
            assignee = None
            if command.action == 'assign':
                business.dispatch_check(source,workflow.get(request_id))
                candidates = client.call('GET', 'profiles', params={'id': f'eq.{command.assignee_id}', 'role': 'eq.installer',
                                                                 'select': 'id,full_name', 'limit': '1'})
                if not candidates:
                    raise HTTPException(422, 'Выберите действующего исполнителя DoorApp')
                assignee = candidates[0]
            if command.action == 'close':
                visit = workflow.get(request_id)
                if not visit or visit['phase'] != 'completed':
                    raise HTTPException(409, 'Нет отчёта на проверке')
                evidence = client.call('GET', 'request_history', params={'id': 'eq.'+visit['report_id'],
                                          'request_id': f'eq.{request_id}', 'select': 'id,media_paths', 'limit': '1'})
                if not evidence or not evidence[0].get('media_paths'):
                    raise HTTPException(409, 'Отчёт с фото/видео не найден')
            # Check before any source mutation. SQLite CAS still protects concurrent app workers.
            visit = workflow.get(request_id) or {'version': 0}
            if visit['version'] != command.version:
                raise HTTPException(409, 'Назначение изменилось. Обновите карточку.')
            def sync_status():
                if command.action in {'close', 'return'}:
                    client.change_status(request_id, StatusChange(status='closed' if command.action == 'close' else 'in_progress',
                                                                 expected_updated_at=source['updated_at']), person['name'])
            result = workflow.change(request_id, command, person, assignee, before_commit=sync_status)
            synced = workflow.flush_history(client, request_id)
        return {'service': result, 'history_synced': synced}

    @router.get("/api/service/tasks")
    def task_list(request: Request, status: str = "active", offset: int = 0):
        admin(request)
        if status not in {"active", "all", "open", "in_progress", "closed", "cancelled"} or not 0 <= offset <= 1_000_000:
            raise HTTPException(422, "Неверный фильтр")
        return tasks.list(status, offset)

    @router.post("/api/service/tasks")
    def task_create(task: NewServiceTask, request: Request):
        admin(request)
        return {"item": tasks.create(task, request.state.user)}

    @router.get("/api/service/tasks/{task_id}")
    def task_detail(task_id: UUID, request: Request):
        admin(request)
        return {"item": tasks.get(task_id)}

    @router.post("/api/service/tasks/{task_id}/status")
    def task_status(task_id: UUID, change: TaskStatusChange, request: Request):
        admin(request)
        return {"item": tasks.change_status(task_id, change, request.state.user)}

    def chat_card(kind, card_id):
        if kind == "requests":
            row = client.get(card_id)
            history = client.call("GET", "request_history", params={"request_id": f"eq.{card_id}",
                                  "select": "body,created_at,media_paths", "order": "created_at.desc", "limit": "30"})
            return card_context("request", row, history)
        row = tasks.get(card_id)
        return card_context("task", row, row["history"])

    @router.get("/api/service/{kind}/{card_id}/chat")
    def chat_history(kind: Literal["requests", "tasks"], card_id: UUID, request: Request):
        access(request, card_id if kind == 'requests' else None, lead=kind == 'tasks')
        return {"turns": tasks.conversation(request.state.user, kind, card_id), "configured": bot.configured}

    @router.post("/api/service/{kind}/{card_id}/chat")
    def chat_send(kind: Literal["requests", "tasks"], card_id: UUID, question: ServiceQuestion, request: Request):
        access(request, card_id if kind == 'requests' else None, lead=kind == 'tasks')
        if not question.query.strip():
            raise HTTPException(422, "Введите вопрос")
        if not bot.configured:
            raise HTTPException(503, "Бот сервиса ещё не подключён к Dify")
        previous = tasks.conversation(request.state.user, kind, card_id)
        cached = next((t for t in previous if t["id"] == str(question.id)), None)
        if cached:
            if cached["query"] != question.query.strip():
                raise HTTPException(409, "Идентификатор сообщения уже использован для другого вопроса")
            return {"answer": cached["answer"], "task": cached["task"]}
        result = bot.ask(request.state.user, kind, card_id, question.query.strip(), chat_card(kind, card_id), previous)
        tasks.save_turn(request.state.user, kind, card_id, question, result)
        return result

    from service_requests import configure_requests
    configure_requests(router, client, access, writable, tasks.path.with_name('service-commands.db'))
    if not serve_ui:
        router.routes[:] = [r for r in router.routes if r.path.startswith('/api/service/')]
    app.include_router(router)
    return client
