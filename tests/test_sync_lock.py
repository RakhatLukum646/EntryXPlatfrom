import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SyncLockTest(unittest.TestCase):
    def test_sync_pass_releases_the_lock_between_deals(self):
        with tempfile.TemporaryDirectory() as data:
            env = {**os.environ, "TWENTY_API_KEY": "test", "BRIDGE_DB": str(Path(data) / "bridge.db"),
                   "POLL_SECONDS": "0", "PYTHONPATH": str(ROOT / "bridge"), "PYTHONIOENCODING": "utf-8"}
            run = subprocess.run([sys.executable, str(ROOT / "tests" / "sync_lock_cases.py")], env=env,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
