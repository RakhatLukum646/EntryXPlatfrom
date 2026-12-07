import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from auth import Auth
from service_accounts import password_hash


class ServiceAccountTests(unittest.TestCase):
    def test_hashed_service_account_has_separate_role_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory/'service-accounts.json'
            path.write_text(json.dumps({'users':[{'login':'master','name':'Дмитрий','role':'technician',
                'profile_id':'ba64ecbe-8a12-4812-981d-6ad9811b99a7','password_hash':password_hash('test-password')}]}),encoding='utf-8')
            with patch.dict(os.environ, {'APP_ADMIN_PASSWORD':'admin-test','SERVICE_ACCOUNTS_FILE':str(path)}):
                auth = Auth(directory)
            self.assertTrue(auth.check('master','test-password','account-test'))
            self.assertFalse(auth.check('master','wrong','account-test'))
            self.assertEqual(auth.users['master']['service_role'],'technician')
            self.assertEqual(auth.agents_of('master'),[])
            self.assertEqual(auth.user(auth.issue('master')),'master')
            self.assertNotIn('test-password',path.read_text())
