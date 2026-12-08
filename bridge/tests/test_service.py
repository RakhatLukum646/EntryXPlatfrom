import os
import asyncio
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import configure_service

ID = "25016a16-91af-4950-af27-7ff19a65ddec"
STAMP = "2026-12-03T10:00:00+00:00"


class LocalClient:
    def __init__(self, app):
        self.app = app

    def request(self, method, path, **kwargs):
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url="http://testserver", trust_env=False) as client:
                return await client.request(method, path, **kwargs)
        return asyncio.run(send())

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.role = None
        self.login = "admin"
        self.row = {"id": ID, "status": "open", "updated_at": STAMP}
        self.conflict = False
        self.failure = False
        app = FastAPI()

        @app.middleware("http")
        async def session(request, call_next):
            request.state.user = self.login
            request.state.agents = self.role
            return await call_next(request)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task_db = str(Path(tmp.name) / "service-tasks.db")
        with patch.dict(os.environ, {"SERVICE_SOURCE":"supabase", "SERVICE_SUPABASE_URL": "https://example.supabase.co", "SERVICE_SUPABASE_KEY": "private-test-key", "SERVICE_TASKS_DB": self.task_db}):
            self.source = configure_service(app)
        self.source.transport = httpx.MockTransport(self.upstream)
        self.web = LocalClient(app)

    def upstream(self, request):
        self.calls.append(request)
        if self.failure:
            return httpx.Response(401, json={"message": "secret upstream diagnostic private-test-key"})
        if request.method == "PATCH":
            import json
            body = json.loads(request.content)
            if self.conflict:
                return httpx.Response(200, json=[])
            self.row.update(body)
        if request.url.path.endswith("request_history"):
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[self.row])

    def test_list_reads_separate_source_and_filters_active_requests(self):
        res = self.web.get("/api/service/requests")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["items"][0]["id"], ID)
        call = self.calls[0]
        self.assertEqual(call.url.path, "/rest/v1/requests")
        self.assertEqual(call.url.params["status"], "in.(open,in_progress,deferred)")
        self.assertNotIn("private-test-key", res.text)

    def test_closed_filter_and_pagination(self):
        self.web.get("/api/service/requests?status=closed&offset=50")
        self.assertEqual(self.calls[0].url.params["status"], "eq.closed")
        self.assertEqual(self.calls[0].url.params["offset"], "50")

    def test_close_updates_only_matching_request_with_concurrency_guard(self):
        res = self.web.post(f"/api/service/requests/{ID}/status", json={"status": "closed", "expected_updated_at": STAMP})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["item"]["closed_by"], "admin")
        self.assertRegex(res.json()["item"]["closed_at"], r"\d{4}-\d{2}-\d{2}")
        self.assertEqual(self.calls[-1].url.params["id"], f"eq.{ID}")
        self.assertEqual(self.calls[-1].url.params["updated_at"], f"eq.{STAMP}")

    def test_reopen_clears_close_metadata(self):
        self.row.update(status="closed", closed_by="admin", closed_at="2026-12-03")
        res = self.web.post(f"/api/service/requests/{ID}/status", json={"status": "open", "expected_updated_at": STAMP})
        self.assertIsNone(res.json()["item"]["closed_at"])
        self.assertIsNone(res.json()["item"]["closed_by"])

    def test_stale_card_cannot_overwrite_changes(self):
        res = self.web.post(f"/api/service/requests/{ID}/status", json={"status": "closed", "expected_updated_at": "old"})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(len(self.calls), 1)

    def test_race_between_read_and_update_returns_conflict(self):
        self.conflict = True
        res = self.web.post(f"/api/service/requests/{ID}/status", json={"status": "closed", "expected_updated_at": STAMP})
        self.assertEqual(res.status_code, 409)

    def test_role_accounts_cannot_read_or_write_service(self):
        self.role = ["manager"]
        for method, path in [("GET", "/service"), ("GET", "/api/service/config"),
                             ("GET", "/api/service/requests"), ("GET", f"/api/service/requests/{ID}"),
                             ("POST", f"/api/service/requests/{ID}/status")]:
            options = {"json": {"status": "closed", "expected_updated_at": STAMP}} if method == "POST" else {}
            self.assertEqual(self.web.request(method, path, **options).status_code, 403)
        self.assertEqual(self.calls, [])

    def test_invalid_ids_status_and_filter_do_not_reach_source(self):
        self.assertEqual(self.web.get("/api/service/requests/not-a-uuid").status_code, 422)
        self.assertEqual(self.web.get("/api/service/requests?status=unknown").status_code, 422)
        self.assertEqual(self.web.get("/api/service/requests?offset=-1").status_code, 422)
        self.assertEqual(self.web.post(f"/api/service/requests/{ID}/status", json={"status": "done", "expected_updated_at": STAMP}).status_code, 422)
        self.assertEqual(self.calls, [])

    def test_missing_configuration_is_explicit_and_never_looks_like_empty_list(self):
        self.source.key = ""
        self.assertFalse(self.web.get("/api/service/config").json()["configured"])
        self.assertEqual(self.web.get("/api/service/requests").status_code, 503)
        self.assertEqual(self.calls, [])

    def test_upstream_errors_do_not_expose_secrets(self):
        self.failure = True
        res = self.web.get("/api/service/requests")
        self.assertEqual(res.status_code, 502)
        self.assertNotIn("private-test-key", res.text)

    def test_card_reads_own_history(self):
        res = self.web.get(f"/api/service/requests/{ID}")
        self.assertEqual(res.status_code, 200)
        history = next(c for c in self.calls if c.url.path.endswith('/request_history'))
        self.assertEqual(history.url.params["request_id"], f"eq.{ID}")

    def test_manual_task_is_persisted_without_a_supabase_request(self):
        body = {"id": ID, "title": "  Проверить дверь  ", "description": "Не закрывается", "assignee": "Данил", "due_date": "2026-12-10", "urgency": "urgent"}
        created = self.web.post("/api/service/tasks", json=body)
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["item"]["title"], "Проверить дверь")
        self.assertEqual(self.web.get("/api/service/tasks").json()["items"][0]["assignee"], "Данил")
        from service_tasks import ServiceTasks
        self.assertEqual(ServiceTasks(self.task_db).get(ID)["due_date"], "2026-12-10")
        # A retry of the same form submission returns the same task.
        self.web.post("/api/service/tasks", json=body)
        self.assertEqual(len(self.web.get("/api/service/tasks").json()["items"]), 1)
        self.assertEqual(self.calls, [])

    def test_manual_task_close_and_reopen_with_history_and_concurrency(self):
        self.web.post("/api/service/tasks", json={"id": ID, "title": "Проверка"})
        url = f"/api/service/tasks/{ID}/status"
        closed = self.web.post(url, json={"status": "closed", "version": 1})
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()["item"]["closed_by"], "admin")
        self.assertEqual(len(self.web.get("/api/service/tasks").json()["items"]), 0)
        self.assertEqual(self.web.post(url, json={"status": "open", "version": 1}).status_code, 409)
        reopened = self.web.post(url, json={"status": "open", "version": 2}).json()["item"]
        self.assertIsNone(reopened["closed_at"])
        self.assertEqual(len(reopened["history"]), 3)
        self.assertEqual(self.calls, [])

    def test_manual_task_validation_and_role_access(self):
        self.assertEqual(self.web.post("/api/service/tasks", json={"id": ID, "title": "   "}).status_code, 422)
        self.assertEqual(self.web.post("/api/service/tasks", json={"id": ID, "title": "Test", "due_date": "not-a-date"}).status_code, 422)
        self.role = ["manager"]
        self.assertEqual(self.web.post("/api/service/tasks", json={"id": ID, "title": "Test"}).status_code, 403)
        self.assertEqual(self.web.get("/api/service/tasks").status_code, 403)

    def test_read_only_source_allows_local_tasks_but_blocks_source_writes(self):
        with patch.dict(os.environ, {"SERVICE_READ_ONLY": "true"}):
            self.setUp()
        self.assertEqual(self.web.post(f"/api/service/requests/{ID}/status", json={"status": "closed", "expected_updated_at": STAMP}).status_code, 403)
        self.assertEqual(self.web.post("/api/service/tasks", json={"id": ID, "title": "Local only"}).status_code, 200)
        self.assertEqual(self.calls, [])

    def test_card_chat_uses_live_context_and_does_not_create_task_from_draft(self):
        draft = {"title": "Проверить дверь", "description": "Осмотр", "assignee": "", "due_date": None, "urgency": "normal"}
        with patch.dict(os.environ, {"DIFY_SERVICE_KEY": "test"}), patch('service.ServiceBot.ask', return_value={"answer": "Черновик готов", "task": draft}) as bot:
            url = f"/api/service/requests/{ID}/chat"
            body = {"id": ID, "query": "Создай задачу проверить дверь"}
            res = self.web.post(url, json=body)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["task"]["title"], "Проверить дверь")
            self.assertEqual(bot.call_args.args[4]["id"], ID)
            self.assertEqual(self.web.post(url, json=body).status_code, 200)
            self.assertEqual(bot.call_count, 1)
            self.assertEqual(len(self.web.get(url).json()["turns"]), 1)
            self.assertEqual(self.web.get("/api/service/tasks").json()["items"], [])
            self.assertTrue(all(c.method == "GET" for c in self.calls))
            self.login = "other-admin"
            self.assertEqual(self.web.get(url).json()["turns"], [])
            self.login = "admin"
            self.assertEqual(self.web.get('/api/service/requests/11111111-1111-4111-8111-111111111111/chat').json()["turns"], [])

    def test_chat_unavailable_and_role_protection_do_not_call_provider(self):
        with patch.dict(os.environ, {"DIFY_SERVICE_KEY": ""}):
            self.assertEqual(self.web.post(f"/api/service/requests/{ID}/chat", json={"id": ID, "query": "Статус?"}).status_code, 503)
        self.role = ["manager"]
        self.assertEqual(self.web.get(f"/api/service/requests/{ID}/chat").status_code, 403)
        self.assertEqual(self.web.post(f"/api/service/requests/{ID}/chat", json={"id": ID, "query": "Статус?"}).status_code, 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
