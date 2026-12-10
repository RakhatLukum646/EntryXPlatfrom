import sys
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from twenty import Twenty  # noqa: E402


class DeletedRecordTest(unittest.TestCase):
    def test_deleted_deal_is_asked_once(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/rest/opportunities":
                return httpx.Response(200, json={"data": {"opportunities": []}, "pageInfo": {}})
            return httpx.Response(404, json={"error": "not found"})

        crm = Twenty("http://crm", "key")
        crm.http = httpx.Client(base_url="http://crm", transport=httpx.MockTransport(handler))
        for _ in range(5):
            self.assertEqual(crm.get("opportunities", "gone"), {})
        self.assertEqual(calls.count("/rest/opportunities/gone"), 1)
        crm.refresh("opportunities")  # вебхук CRM (приходит и на наши записи) не должен снова вызывать поток запросов
        crm.get("opportunities", "gone")
        self.assertEqual(calls.count("/rest/opportunities/gone"), 1)


if __name__ == "__main__":
    unittest.main()
