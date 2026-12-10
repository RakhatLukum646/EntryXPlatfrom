import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
import twenty  # noqa: E402


class RateLimitTest(unittest.TestCase):
    def setUp(self):
        self.limited, self.calls, self.pauses = 0, 0, []

        def handler(request):
            self.calls += 1
            if self.limited:
                self.limited -= 1
                return httpx.Response(429, json={"retryAfterSeconds": 1})
            if request.url.path == "/rest/opportunities":
                return httpx.Response(200, json={"data": {"opportunities": [{"id": "d1", "name": "Сделка"}]}, "pageInfo": {}})
            return httpx.Response(200, json={"data": {"company": {"id": "c1", "name": "Фирма"}}})

        self.crm = twenty.Twenty("http://crm", "key")
        self.crm.http = httpx.Client(base_url="http://crm", transport=httpx.MockTransport(handler))
        patcher = mock.patch.object(twenty.time, "sleep", self.pauses.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def age(self, seconds):
        """Как будто всё прочитанное прочитано `seconds` секунд назад."""
        for store in (self.crm._snap, self.crm._cache):
            for key, (at, data) in list(store.items()):
                store[key] = (time.monotonic() - seconds, data)

    def test_recent_list_is_returned_without_waiting(self):
        self.crm.list("opportunities")
        self.age(twenty.SNAPSHOT_SECONDS + 1)
        self.limited, self.calls = 100, 0
        for _ in range(5):
            self.assertEqual(self.crm.list("opportunities")[0]["name"], "Сделка")
        self.assertEqual(self.pauses, [])
        self.assertEqual(self.calls, 1, "после отказа список не переспрашиваем сразу")

    def test_recent_record_is_returned_without_waiting(self):
        self.crm.get("companies", "c1")
        self.age(twenty.CACHE_SECONDS + 1)
        self.limited = 100
        self.assertEqual(self.crm.get("companies", "c1")["name"], "Фирма")
        self.assertEqual(self.pauses, [])

    def test_without_data_it_waits_and_retries(self):
        self.limited = 2
        self.assertEqual(self.crm.list("opportunities")[0]["name"], "Сделка")
        self.assertEqual(len(self.pauses), 2)

    def test_old_data_is_not_served(self):
        self.crm.list("opportunities")
        self.age(twenty.STALE_SECONDS + 1)
        self.limited = 2
        self.crm.list("opportunities")
        self.assertEqual(len(self.pauses), 2)

    def test_fresh_data_after_the_limit_ends(self):
        self.crm.list("opportunities")
        self.age(twenty.SNAPSHOT_SECONDS + 1)
        self.limited = 1
        self.crm.list("opportunities")
        self.crm._paused.clear()  # пауза прошла
        self.calls = 0
        self.crm.list("opportunities")
        self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()
