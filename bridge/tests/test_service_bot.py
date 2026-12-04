import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_bot import ServiceBot, card_context, parse_answer


class ServiceBotTests(unittest.TestCase):
    def test_card_context_excludes_contacts_keys_storage_and_other_cards(self):
        row = {"id": "one", "problem": "Дверь не закрывается", "resident_contact": "secret-phone",
               "resident_name": "private-name", "price": 999, "key": "secret-key",
               "complex": {"name": "ЖК Тест"}, "other_cards": ["two"]}
        ctx = card_context("request", row, [{"body": "Осмотр", "media_paths": ["private/storage.jpg"]}])
        text = json.dumps(ctx, ensure_ascii=False)
        for secret in ("secret-phone", "private-name", "999", "secret-key", "private/storage.jpg", "two"):
            self.assertNotIn(secret, text)
        self.assertEqual(ctx["history"][0]["attachment_count"], 1)
        self.assertFalse(ctx["attachment_contents_available"])

    def test_valid_answer_and_task_draft_with_date(self):
        data = parse_answer('```json\n' + json.dumps({"answer": "Подготовил черновик", "task": {
            "title": "Проверить дверь", "due_date": "2026-12-04", "urgency": "urgent"}}) + '\n```')
        self.assertEqual(data["task"]["due_date"], "2026-12-04")
        self.assertEqual(data["task"]["assignee"], "")

    def test_invalid_answers_and_invalid_task_dates_fail_explicitly(self):
        for answer in ("I created it", '{"answer":""}', '{"answer":"ok","task":{"title":"","due_date":"tomorrow"}}'):
            with self.assertRaises(HTTPException) as err:
                parse_answer(answer)
            self.assertEqual(err.exception.status_code, 502)

    def test_dify_receives_server_context_and_scoped_identity(self):
        calls = []
        def respond(request):
            calls.append(request)
            return httpx.Response(200, json={"answer": '{"answer":"Статус: новая","task":null}'})
        with patch.dict(os.environ, {"DIFY_SERVICE_KEY": "test-app-key", "DIFY_SERVICE_API": "https://dify.example/v1"}):
            bot = ServiceBot(httpx.MockTransport(respond))
            for login, card in (("admin", "one"), ("admin", "two"), ("other", "one")):
                result = bot.ask(login, "requests", card, "Статус?", {"id": card}, [])
                self.assertIsNone(result["task"])
        payloads = [json.loads(c.content) for c in calls]
        self.assertEqual(len({p["user"] for p in payloads}), 3)
        self.assertEqual(json.loads(payloads[0]["inputs"]["card_context"]), {"id": "one"})
        self.assertNotIn("test-app-key", str(payloads))
        self.assertTrue(all(c.method == "POST" and c.url.path == "/v1/chat-messages" for c in calls))

    def test_provider_errors_never_expose_key_or_diagnostics(self):
        with patch.dict(os.environ, {"DIFY_SERVICE_KEY": "private"}):
            bot = ServiceBot(httpx.MockTransport(lambda r: httpx.Response(500, text="private upstream")))
            with self.assertRaises(HTTPException) as err:
                bot.ask("admin", "tasks", "id", "test", {}, [])
            self.assertNotIn("private", err.exception.detail)

    def test_disabled_bot_never_contacts_dify(self):
        def unexpected(request):
            self.fail("Disabled bot must not call Dify")
        with patch.dict(os.environ, {"DIFY_SERVICE_KEY": "private", "SERVICE_BOT_ENABLED": "false"}):
            bot = ServiceBot(httpx.MockTransport(unexpected))
            self.assertFalse(bot.configured)
            with self.assertRaises(HTTPException) as err:
                bot.ask("admin", "requests", "id", "test", {}, [])
            self.assertEqual(err.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
