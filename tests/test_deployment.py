"""Delivery invariants: WAL-safe backups and the single-worker production entry."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.backup_data import backup_data
from scripts.check_python import check_python
import run


class DeploymentTests(unittest.TestCase):
    def test_backup_copies_committed_wal_and_both_stores_without_touching_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            sources=[Path(tmp)/name for name in ('planner.json','weekly.json')]
            connections=[]
            try:
                for index,source in enumerate(sources):
                    source.write_text('immutable legacy seed')
                    connection=sqlite3.connect(str(source)+'.sqlite3');connections.append(connection)
                    connection.execute('PRAGMA journal_mode=WAL')
                    connection.execute('PRAGMA wal_autocheckpoint=0')
                    connection.execute('CREATE TABLE state(value TEXT)')
                    connection.execute('INSERT INTO state VALUES(?)',(str(index),));connection.commit()
                    self.assertTrue(Path(str(source)+'.sqlite3-wal').exists())
                destination=Path(tmp)/'backup'
                manifest=backup_data(sources,destination)
                self.assertTrue(manifest['complete'])
                self.assertEqual(json.loads((destination/'manifest.json').read_text()),manifest)
                for record in manifest['files']:
                    self.assertEqual(hashlib.sha256((destination/record['file']).read_bytes()).hexdigest(),record['sha256'])
                for index,source in enumerate(sources):
                    with closing(sqlite3.connect(destination/(source.name+'.sqlite3'))) as copied:
                        self.assertEqual(copied.execute('SELECT value FROM state').fetchone()[0],str(index))
                    self.assertEqual(connections[index].execute('SELECT value FROM state').fetchone()[0],str(index))
                    self.assertEqual(source.read_text(),'immutable legacy seed')
                with self.assertRaises(FileExistsError):backup_data(sources,destination)
            finally:
                for connection in connections:connection.close()

    def test_backup_missing_or_colliding_stores_never_create_empty_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing=Path(tmp)/'missing.json';destination=Path(tmp)/'backup'
            with self.assertRaises(FileNotFoundError):backup_data([missing],destination)
            self.assertFalse(Path(str(missing)+'.sqlite3').exists())
            self.assertFalse(destination.exists())
            with self.assertRaises(ValueError):backup_data([missing,missing],destination)
            self.assertFalse(destination.exists())
            reserved=Path(tmp)/'manifest.json'
            reserved.write_text('seed')
            Path(str(reserved)+'.sqlite3').touch()
            with self.assertRaises(ValueError):backup_data([reserved],destination)
            self.assertFalse(destination.exists())

    def test_production_always_has_one_worker_and_no_reload(self):
        with patch.object(run,'APP_RELOAD',True),patch.object(run.uvicorn,'run') as server:
            run.main(['--production'])
            self.assertEqual(server.call_args.kwargs['workers'],1)
            self.assertFalse(server.call_args.kwargs['reload'])
            run.main([])
            self.assertTrue(server.call_args.kwargs['reload'])
            self.assertEqual(server.call_args.kwargs['workers'],1)

    def test_unsupported_python_line_is_rejected(self):
        with patch('scripts.check_python.sys.version_info',(3,13,9)):
            with self.assertRaises(SystemExit):check_python()
