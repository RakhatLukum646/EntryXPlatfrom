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


def configure_service(app):
    client = ServiceClient(os.getenv("SERVICE_SUPABASE_URL", ""), os.getenv("SERVICE_SUPABASE_KEY", ""))
    read_only = os.getenv("SERVICE_READ_ONLY", "").lower() in {"1", "true", "yes"}
    tasks = ServiceTasks(os.getenv("SERVICE_TASKS_DB") or
                         Path(os.getenv("BRIDGE_DB") or Path(__file__).with_name("data") / "bridge.db").with_name("service-tasks.db"))
    router = APIRouter()
    bot = ServiceBot()

    def admin(request):
        # Existing EntryX role accounts have no Supabase identity/complex grants.
        # Keep this module admin-only until explicit service access rules are configured.
        if not getattr(request.state, "user", None) or getattr(request.state, "agents", []) is not None:
            raise HTTPException(403, "Раздел «Сервис» доступен администратору")

    @router.get("/service", include_in_schema=False)
    def page(request: Request):
        admin(request)
        return FileResponse(Path(__file__).with_name("static") / "service.html", headers={"Cache-Control": "no-store"})

    @router.get("/service-chat.js", include_in_schema=False)
    def chat_script(request: Request):
        admin(request)
        return FileResponse(Path(__file__).with_name("static") / "service-chat.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/service/config")
    def config(request: Request):
        admin(request)
        return {"configured": client.configured, "read_only": read_only, "bot_configured": bot.configured}

    @router.get("/service-ui.js", include_in_schema=False)
    @router.get("/service-request-ui.js", include_in_schema=False)
    @router.get("/service-refresh.js", include_in_schema=False)
    @router.get("/service.css", include_in_schema=False)
    def service_asset(request: Request):
        admin(request)
        name = request.url.path.rsplit("/", 1)[-1]
        return FileResponse(Path(__file__).with_name("static") / name,
                            media_type="text/javascript" if name.endswith(".js") else "text/css",
                            headers={"Cache-Control": "no-store"})

    @router.get("/api/service/summary")
    def summary(request: Request):
        admin(request)
        today = datetime.now(timezone(timedelta(hours=5))).date()
        return {"active": client.count({"status": "in.(open,in_progress,deferred)"}),
                "new": client.count({"status": "eq.open"}),
                "closed_week": client.count({"status": "eq.closed", "closed_at": f"gte.{today - timedelta(days=6)}",
                                              "and": f"(closed_at.lte.{today})"})}

    @router.get("/api/service/requests")
    def requests(request: Request, status: str = "active", offset: int = 0):
        admin(request)
        if status not in STATUSES | {"active", "all"} or offset < 0 or offset > 1_000_000:
            raise HTTPException(422, "Неверный фильтр")
        params = {"select": FIELDS, "order": "created_at.desc,id.desc", "limit": "51", "offset": str(offset)}
        if status == "active":
            params["status"] = "in.(open,in_progress,deferred)"
        elif status != "all":
            params["status"] = f"eq.{status}"
        rows = client.call("GET", "requests", params=params)
        return {"items": rows[:50], "has_more": len(rows) > 50}

    @router.get("/api/service/requests/{request_id}")
    def detail(request_id: UUID, request: Request):
        admin(request)
        row = client.get(request_id)
        history = client.call("GET", "request_history", params={"request_id": f"eq.{request_id}",
                              "select": "id,kind,body,actor_name,created_at,media_paths,media_kinds",
                              "order": "created_at.desc", "limit": "100"})
        media = client.call("GET", "media", params={"request_id": f"eq.{request_id}", "select": MEDIA_FIELDS,
                                                    "order": "created_at.desc", "limit": "100"})
        for item in media:
            item["url"] = f"/api/service/requests/{request_id}/media/{item['id']}"
            item.pop("storage_path", None)
        return {"item": row, "history": history, "media": media}

    @router.get("/api/service/requests/{request_id}/media/{media_id}")
    def open_media(request_id: UUID, media_id: UUID, request: Request):
        admin(request)
        records = client.call("GET", "media", params={"id": f"eq.{media_id}", "request_id": f"eq.{request_id}",
                                                       "select": MEDIA_FIELDS})
        if not records:
            raise HTTPException(404, "Файл не найден")
        path = records[0]["storage_path"]
        if not path or path.startswith("/") or ".." in path.split("/") or ":" in path:
            raise HTTPException(422, "Некорректный путь файла")
        signed = client.storage("POST", "object/sign/request-media/" + quote(path, safe="/"), body={"expiresIn": 3600})
        url = signed.get("signedURL", "")
        if not url.startswith("/object/sign/request-media/"):
            raise HTTPException(502, "Не удалось открыть файл")
        return RedirectResponse(client.url + "/storage/v1" + url, headers={"Cache-Control": "no-store"})

    @router.post("/api/service/requests/{request_id}/media")
    async def add_media(request_id: UUID, request: Request):
        admin(request)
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
        item = await run_in_threadpool(upload_media, client, request_id, data)
        item["url"] = f"/api/service/requests/{request_id}/media/{item['id']}"
        item.pop("storage_path", None)
        return {"item": item}

    @router.post("/api/service/requests/{request_id}/report")
    def report(request_id: UUID, report: WorkReport, request: Request):
        admin(request)
        if read_only:
            raise HTTPException(403, "Заявки доступны только для просмотра")
        return save_report(client, request_id, report, request.state.user)

    @router.post("/api/service/requests/{request_id}/status")
    def status(request_id: UUID, change: StatusChange, request: Request):
        admin(request)
        if read_only:
            raise HTTPException(403, "Тестовое подключение: доступен только просмотр заявок")
        return {"item": client.change_status(request_id, change, request.state.user)}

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
        admin(request)
        return {"turns": tasks.conversation(request.state.user, kind, card_id), "configured": bot.configured}

    @router.post("/api/service/{kind}/{card_id}/chat")
    def chat_send(kind: Literal["requests", "tasks"], card_id: UUID, question: ServiceQuestion, request: Request):
        admin(request)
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

    app.include_router(router)
    return client
