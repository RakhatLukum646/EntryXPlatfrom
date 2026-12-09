import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from service_files import PrivateFiles
spec=importlib.util.spec_from_file_location('storage_migration',Path(__file__).resolve().parents[2]/'tools/migrate_service_storage.py')
migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)

class PrivateStorageTests(unittest.TestCase):
    def test_logical_keys_cannot_escape_root_or_collide_across_buckets(self):
        with tempfile.TemporaryDirectory() as root:
            files=PrivateFiles(root)
            path=files.path('request-media','../../a/../../../file.jpg')
            self.assertTrue(path.is_relative_to(Path(root).resolve()))
            self.assertNotEqual(path,files.path('closing-private','../../a/../../../file.jpg'))
            self.assertNotEqual(files.path('request-media','A'),files.path('request-media','a'))
    def test_verified_objects_resume_without_network_and_preserve_index(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root);manifest=root/'manifest.json'
            manifest.write_text(json.dumps([{'bucket':'request-media','name':'a.jpg','size':3,'etag':'etag-a'},{'bucket':'request-media','name':'b.jpg','size':3,'etag':'etag-b'}]))
            count=[0]
            def request(req):
                count[0]+=1
                name=req.url.path.rsplit('/',1)[-1]
                return httpx.Response(200,content=b'abc',headers={'etag':'etag-'+name[0]})
            result=migration.migrate(manifest,root/'files','https://example.supabase.co','private-key',workers=1,transport=httpx.MockTransport(request))
            self.assertEqual(result['verified'],2);self.assertEqual(count[0],2)
            result=migration.migrate(manifest,root/'files','https://example.supabase.co','private-key',workers=1,transport=httpx.MockTransport(request))
            self.assertEqual(result['verified'],2);self.assertEqual(count[0],2)
            self.assertEqual(len(json.loads((root/'files/migration-index.json').read_text())),2)
    def test_changed_or_truncated_source_is_not_marked_successful(self):
        for size,etag in [(4,'tag'),(3,'changed')]:
            with self.subTest(size=size,etag=etag),tempfile.TemporaryDirectory() as root:
                root=Path(root);manifest=root/'manifest.json'
                manifest.write_text(json.dumps([{'bucket':'request-media','name':'a.jpg','size':size,'etag':'tag'}]))
                with self.assertRaises(RuntimeError):migration.migrate(manifest,root/'files','https://example.supabase.co','private-key',workers=1,transport=httpx.MockTransport(lambda r:httpx.Response(200,content=b'abc',headers={'etag':etag})))
                self.assertFalse(PrivateFiles(root/'files').path('request-media','a.jpg').exists())
                report=json.loads((root/'files/migration-report.json').read_text())
                self.assertEqual(report['verified'],0)
