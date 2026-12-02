import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))
import doc_reader  # noqa: E402
from doc_reader import MAX_ATTEMPTS, Reader, Vision, parse_summary  # noqa: E402
from engine import Store  # noqa: E402

SUMMARY = """```json
{"doc_type": "спецификация", "number": "12", "date": "01.12.2026", "parties": ["ООО Гладиум"],
 "items": [{"name": "Дверь ДП-01", "size": "2080х960", "qty": 2, "unit": "шт", "price": 100, "sum": 200}],
 "totals": {"positions": 1, "qty": 2, "sum": 1157220, "currency": "RUB"}, "notes": ["Срок 15 дней"], "readable": true}
```"""


SCAN = json.dumps({"readable": False, "need_ocr": True, "method": "text", "items": []})


class FakeClient:
    def __init__(self, fail: int = 0, scan: bool = False) -> None:
        self.calls, self.texts, self.fail, self.scan = [], [], fail, scan

    def read_text(self, name: str, text: str, kind: str) -> dict:
        self.texts.append((name, text, kind))
        return {"text": text, "summary": SUMMARY, "run": "run2"}

    def read(self, name: str, data: bytes, kind: str) -> dict:
        self.calls.append((name, data, kind))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("503 high demand")
        if self.scan:
            return {"text": "", "summary": SCAN, "run": "run1"}
        return {"text": "| Дверь ДП-01 | 2 |", "summary": SUMMARY, "run": "run1"}


class FakeVision:
    def __init__(self) -> None:
        self.calls = []

    def ocr(self, name: str, data: bytes) -> str:
        self.calls.append(name)
        return "Спецификация № 12\nДверь ДП-01 2080х960 2 шт"


class DocReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "test.db")
        self.files = self.root / "files"

    def tearDown(self) -> None:
        self.store.db.close()
        self.temp.cleanup()

    def add(self, doc_id: str, name: str, data: bytes = b"x", kind: str = "spec") -> None:
        (self.files / "deal1").mkdir(parents=True, exist_ok=True)
        (self.files / "deal1" / f"{doc_id}_{name}").write_bytes(data)
        self.store.add_doc(doc_id, "deal1", "task1", kind, name, len(data), "manager")

    def reader(self, client, vision=None) -> Reader:
        return Reader(self.store, client, self.files, vision)

    def drain(self, r: Reader) -> None:
        r.pool.shutdown(wait=True)
        r.pool = type(r.pool)(max_workers=1)

    def test_old_documents_are_not_sent_when_reader_is_enabled(self):
        self.add("old", "old.xlsx")
        client = FakeClient()
        r = self.reader(client)
        self.assertEqual(r.poll(), 0)
        self.assertEqual(client.calls, [])
        self.assertEqual(r.brief("old"), [])

    def test_new_document_is_read_and_shown_to_agent(self):
        client = FakeClient()
        r = self.reader(client)
        self.add("d1", "spec.xlsx", b"PK", "spec")
        self.assertEqual(r.poll(), 1)
        self.drain(r)
        self.assertEqual(client.calls, [("spec.xlsx", b"PK", "spec")])
        lines = r.brief("d1")
        self.assertEqual(lines[0], "спецификация № 12 от 01.12.2026: 1 позиций, 2 шт всего, сумма 1 157 220 RUB")
        self.assertIn("· Дверь ДП-01 2080х960 × 2", lines)
        self.assertTrue(any("Срок 15 дней" in x for x in lines))
        self.assertEqual(r.poll(), 0)  # прочитанный не отправляем повторно

    def test_unreadable_formats_are_skipped_without_calling_dify(self):
        client = FakeClient()
        r = self.reader(client)
        self.add("v1", "storage.mp4", b"video", "storage_video")
        self.assertEqual(r.poll(), 0)
        self.assertEqual(client.calls, [])
        self.assertEqual(r.result("v1")["status"], "skipped")
        self.assertEqual(r.brief("v1"), [])

    def test_failure_is_retried_later_and_then_given_up(self):
        client = FakeClient(fail=MAX_ATTEMPTS)
        r = self.reader(client)
        self.add("d1", "scan.pdf")
        for attempt in range(MAX_ATTEMPTS):
            self.assertEqual(r.poll(), 1)
            self.drain(r)
            self.assertEqual(r.result("d1")["status"], "failed")
            self.assertEqual(r.poll(), 0)  # повтор не сразу, а через RETRY_AFTER
            self.store.db.execute("update doc_read set at='2000-01-01T00:00:00+00:00' where doc_id='d1'")
        self.assertEqual(r.poll(), 0)  # попытки кончились
        self.assertEqual(r.brief("d1"), ["не удалось прочитать документ, откройте файл сами"])

    def test_restart_mid_read_is_retried(self):
        self.store.db.execute("create table doc_read(doc_id text primary key, status text, summary text, text text,"
                              " error text, attempts integer, at text, run text)")
        self.add("d1", "spec.xlsx")
        self.store.db.execute("insert into doc_read values ('d1','running','','','',1,'2000-01-01T00:00:00+00:00','')")
        r = self.reader(FakeClient())
        self.assertEqual(r.result("d1")["status"], "failed")
        self.assertEqual(r.result("d1")["attempts"], 0)  # перезапуск попытку не съедает
        self.assertEqual(r.poll(), 1)
        self.drain(r)
        self.assertEqual(r.result("d1")["status"], "done")

    def test_without_key_nothing_is_sent(self):
        self.add("d1", "spec.xlsx")
        self.assertEqual(self.reader(None).poll(), 0)

    def test_scan_pdf_goes_to_vision_then_back_to_workflow_as_text(self):
        client, vision = FakeClient(scan=True), FakeVision()
        r = self.reader(client, vision)
        self.add("s1", "scan.pdf", b"%PDF")
        r.poll()
        self.drain(r)
        self.assertEqual(vision.calls, ["scan.pdf"])
        self.assertEqual(client.texts, [("scan.pdf", "Спецификация № 12\nДверь ДП-01 2080х960 2 шт", "spec")])
        self.assertEqual(r.result("s1")["status"], "done")
        self.assertIn("Спецификация № 12", r.result("s1")["text"])
        self.assertTrue(r.brief("s1")[0].startswith("спецификация № 12"))

    def test_photo_skips_file_branch_and_goes_straight_to_vision(self):
        client, vision = FakeClient(), FakeVision()
        r = self.reader(client, vision)
        self.add("p1", "photo.jpg", b"JPG", "factory_scans")
        r.poll()
        self.drain(r)
        self.assertEqual(client.calls, [])  # Dify не получает фото файлом
        self.assertEqual(vision.calls, ["photo.jpg"])
        self.assertEqual(len(client.texts), 1)

    def test_scan_without_vision_key_says_ocr_is_not_configured(self):
        r = self.reader(FakeClient(scan=True))
        self.add("s1", "scan.pdf")
        self.add("p1", "photo.png")
        r.poll()
        self.drain(r)
        for doc in ("s1", "p1"):
            self.assertEqual(r.result(doc)["status"], "done")
            self.assertIn("OCR не настроен", r.brief(doc)[0])

    def test_vision_reads_long_pdf_in_batches_of_five_pages(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)["requests"][0]
            self.assertEqual(request.headers["X-Goog-Api-Key"], "k")
            self.assertNotIn("key=", str(request.url))
            pages = body.get("pages") or [1, 2, 3, 4, 5]
            seen.append(body.get("pages"))
            return httpx.Response(200, json={"responses": [{"totalPages": 7, "responses": [
                {"fullTextAnnotation": {"text": f"текст {n}"}} for n in pages]}]})

        real = httpx.Client
        with mock.patch.object(doc_reader.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            text = Vision("k").ocr("scan.pdf", b"%PDF")
        self.assertEqual(seen, [None, [6, 7]])
        self.assertIn("--- страница 7 ---\nтекст 7", text)
        self.assertEqual(text.count("--- страница"), 7)

    def test_summary_parsing(self):
        self.assertEqual(parse_summary(SUMMARY)["totals"]["qty"], 2)
        self.assertEqual(parse_summary('{"readable": false}'), {"readable": False})
        self.assertIsNone(parse_summary("не JSON"))


if __name__ == "__main__":
    unittest.main()
