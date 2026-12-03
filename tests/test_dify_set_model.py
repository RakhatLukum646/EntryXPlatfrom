import copy
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import dify_set_model as m  # noqa: E402


class Console:
    def __init__(self, draft):
        self.draft, self.posts = draft, []

    def req(self, method, path, **kw):
        if method == "GET":
            return copy.deepcopy(self.draft)
        self.posts.append((path, kw.get("json")))


class SetModelTests(unittest.TestCase):
    def test_only_the_model_name_changes_and_the_app_is_published(self):
        app = yaml.safe_load((ROOT / "dify-apps" / "entryx-zakupka.yml").read_text(encoding="utf-8"))
        graph = app["workflow"]["graph"]
        original = copy.deepcopy(graph)
        count = m.swap(graph, "gemini-3.5-flash-lite", "gemini-flash-latest")
        self.assertGreater(count, 0)
        c = Console({"graph": graph, "features": {}, "hash": "h", "conversation_variables": []})
        with tempfile.TemporaryDirectory() as tmp:
            m.BACKUP = Path(tmp)
            text = m.update(c, {"id": "abcdefgh1", "name": "entryx-zakupka"}, "gemini-flash-latest",
                            "gemini-3.5-flash-lite")
        self.assertIn(f"({count})", text)
        self.assertEqual(c.posts[0][1]["graph"], original)
        self.assertEqual(set(c.posts[0][1]), {"graph", "features", "hash", "conversation_variables"})
        self.assertTrue(c.posts[1][0].endswith("/workflows/publish"))


if __name__ == "__main__":
    unittest.main()
