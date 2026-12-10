import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class LoginTest(unittest.TestCase):
    def test_roles_are_closed_and_password_reset_works_in_the_real_app(self):
        with tempfile.TemporaryDirectory() as data:
            env = {**os.environ, "TWENTY_API_KEY": "test", "BRIDGE_DB": str(Path(data) / "bridge.db"),
                   "POLL_SECONDS": "0", "PYTHONPATH": str(HERE.parent), "PYTHONIOENCODING": "utf-8",
                   "APP_ADMIN_LOGIN": "rescue", "APP_ADMIN_PASSWORD": "rescue-test-password", "APP_SECRET": "",
                   "SERVICE_ACCOUNTS_FILE": "", "SERVICE_SOURCE": "local", "FILES_DIR": "", "MAIL_HOST": "",
                   "BRIDGE_PUBLIC_URL": "https://entryx.test", "FIREBASE_CREDENTIALS": str(Path(data) / "none.json")}
            run = subprocess.run([sys.executable, str(HERE / "login_cases.py")], env=env, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=240)
        self.assertEqual(run.returncode, 0, run.stderr[-6000:])


if __name__ == "__main__":
    unittest.main()
