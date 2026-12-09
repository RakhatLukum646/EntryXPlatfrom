import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

spec=importlib.util.spec_from_file_location('migration',Path(__file__).resolve().parents[2]/'tools/migrate_service_data.py')
migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)

class ServiceMigrationTests(unittest.TestCase):
    def test_dry_run_then_consistent_copy_and_contract_path_rebase(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root);source=root/'old';dest=root/'new';source.mkdir()
            (source/'service-contracts').mkdir();(source/'service-contracts'/'signed.pdf').write_bytes(b'fixture')
            with closing(sqlite3.connect(source/'service-business.db')) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE service_contract_files(id TEXT,path TEXT)')
                db.execute('INSERT INTO service_contract_files VALUES(?,?)',['doc','/data/service-contracts/signed.pdf'])
                db.commit()
                (source/'bridge.db').write_bytes(b'do-not-copy')
                migration.migrate(source,dest)
                self.assertFalse(dest.exists())
                migration.migrate(source,dest,True,'/new-worker-data')
            self.assertFalse((dest/'bridge.db').exists())
            self.assertEqual((dest/'service-contracts/signed.pdf').read_bytes(),b'fixture')
            with closing(sqlite3.connect(dest/'service-business.db')) as db:
                self.assertEqual(db.execute('SELECT path FROM service_contract_files').fetchone()[0],str(Path('/new-worker-data/service-contracts/signed.pdf')))
            with self.assertRaises(ValueError):migration.migrate(source,dest,True)
            self.assertEqual((source/'bridge.db').read_bytes(),b'do-not-copy')

    def test_refuses_overlapping_directories(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):migration.migrate(root,Path(root)/'nested',True)
