from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from planner_client import PlannerClient as TestClient
from app.api import app
from app import planner, planner_publish, storage, recover
from app.repository import repository, HISTORY_LIMIT


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name)/'state.json'
        file_patch = patch.object(planner,'FILE',self.source)
        file_patch.start()
        self.addCleanup(file_patch.stop)
        self.client = TestClient(app)

    def create(self):
        return planner.put_lesson(planner.LessonDraft(subject='Алгебра',day=planner.DAYS[0],slot=1,
            groups=['g1'],weeks=[1],room='101',notes='Исходная версия'))['lesson']

    def test_technical_writes_never_rotate_academic_history(self):
        lesson = self.create()
        updated = {key:value for key,value in lesson.items() if key != 'id'}
        updated['room'] = '202'
        planner.put_lesson(planner.LessonDraft(**updated),lesson_id=lesson['id'])
        before = planner.repo().read(previous=True)
        history = planner.repo().history()
        snapshot = planner.repo().historical(1)
        job = planner.request_publication()
        jobs = planner.publication_jobs()
        claimed = jobs.claim()
        jobs.prepared(claimed,{})
        jobs.submitting(claimed)
        jobs.received(claimed,{})
        jobs.fail(claimed,'Test failure')
        self.assertEqual(planner.repo().history(),history)
        self.assertEqual(planner.repo().historical(1),snapshot)
        self.assertEqual(planner.repo().read(previous=True),before)
        self.assertEqual(before['lessons'][lesson['id']]['room'],'101')
        self.assertNotIn('publication',snapshot)
        self.assertEqual(planner.load()['revision'],2)

    def test_restore_is_a_new_revision_preserves_ids_and_publication(self):
        lesson = self.create()
        first = planner.repo().historical(1)
        planner.delete_lesson(lesson['id'])
        state = planner.load()
        state['publication'] = {'status':'done','board_id':'old-board','board_url':'https://cnvs.app/#old-board','published_revision':1}
        planner.save(state)
        before = planner.load()
        from fastapi.testclient import TestClient as RawClient
        self.assertEqual(RawClient(app).post('/api/planner/history/1/restore').status_code,422)
        self.assertEqual(self.client.post('/api/planner/history/1/restore',headers={'If-Match':'1'}).status_code,409)
        self.assertEqual(planner.load(),before)
        result = self.client.post('/api/planner/history/1/restore',headers={'If-Match':'2'})
        self.assertEqual(result.status_code,200,result.text)
        current = planner.load()
        self.assertEqual(current['revision'],3)
        self.assertEqual(current['lessons'],first['lessons'])
        self.assertEqual(current['publication'],before['publication'])
        revisions = self.client.get('/api/planner/history').json()['revisions']
        self.assertEqual([row['revision'] for row in revisions],[3,2,1,0])
        self.assertEqual(revisions[0]['reason'],'restore:1')
        self.assertEqual(self.client.get('/api/planner/history/1').json(),first)

    def test_previous_snapshot_never_contains_a_job_to_replay(self):
        lesson = self.create()
        planner.request_publication()
        planner.delete_lesson(lesson['id'])
        previous = planner.repo().read(previous=True)
        self.assertIsNone(previous['publication'])
        self.assertIn(lesson['id'],previous['lessons'])
        self.assertEqual(planner.load()['publication']['status'],'running')

    def test_technical_save_cannot_change_lessons(self):
        self.create()
        before = planner.load()
        changed = deepcopy(before)
        next(iter(changed['lessons'].values()))['subject'] = 'Неучтённая правка'
        with self.assertRaises(ValueError):
            planner.save(changed)
        self.assertEqual(planner.load(),before)

    def test_history_retains_last_100_academic_revisions(self):
        planner.load()
        for i in range(HISTORY_LIMIT+3):
            state = planner.load()
            settings = planner.Settings(**{**state['settings'],'version':str(i+1)})
            planner.update_settings(settings)
        history = planner.repo().history()
        self.assertEqual(len(history),HISTORY_LIMIT)
        self.assertEqual(history[0]['revision'],HISTORY_LIMIT+3)
        self.assertEqual(history[-1]['revision'],4)
        with self.assertRaises(LookupError):
            planner.repo().historical(0)

    def corrupt_current(self, value):
        repo = planner.repo()
        with repo.transaction() as connection:
            connection.execute('UPDATE state SET value=? WHERE id=1',(json.dumps(value),))

    def test_invalid_current_state_is_not_reset_and_history_is_recoverable(self):
        lesson = self.create()
        before = planner.load()
        broken = {**before,'schema_version':99}
        self.corrupt_current(broken)
        with self.assertRaises(RuntimeError):
            planner.load()
        with closing(planner.repo().connect()) as connection:
            self.assertEqual(json.loads(connection.execute('SELECT value FROM state').fetchone()['value']),broken)
        output = Path(self.tmp.name)/'recovered.json'
        recover.recover(planner.repo().path,1,output)
        recovered = json.loads(output.read_text())
        self.assertEqual(recovered['lessons'],before['lessons'])
        self.assertIsNone(recovered['publication'])
        with patch.object(planner,'FILE',output):
            self.assertEqual(planner.load()['lessons'][lesson['id']],lesson)
        with self.assertRaises(FileExistsError):
            recover.recover(planner.repo().path,1,output)

    def test_loading_rejects_bad_types_references_and_unknown_fields(self):
        self.create()
        valid = planner.load()
        mutations = [[],{**valid,'revision':True},{**valid,'unexpected':1}]
        for key,value in [('subgroup','9'),('groups',['unknown']),('id','wrong-key')]:
            changed = deepcopy(valid)
            next(iter(changed['lessons'].values()))[key] = value
            mutations.append(changed)
        for broken in mutations:
            with self.subTest(broken=type(broken).__name__):
                self.corrupt_current(broken)
                with self.assertRaises(RuntimeError):
                    planner.load()
        self.corrupt_current(valid)
        self.assertEqual(planner.load(),valid)

    def test_corrupt_history_is_rejected_before_restore(self):
        self.create()
        before = planner.load()
        broken = planner.repo().historical(1)
        next(iter(broken['lessons'].values()))['groups'] = ['unknown']
        with planner.transaction() as connection:
            connection.execute('UPDATE academic_history SET document=? WHERE revision=1',(json.dumps(broken),))
        with self.assertRaises(RuntimeError):
            planner.restore_revision(1,expected=1)
        self.assertEqual(planner.load(),before)

    def test_future_sqlite_schema_is_not_downgraded(self):
        repo = planner.repo()
        with closing(repo.connect()) as connection:
            connection.execute('PRAGMA user_version=99')
        repository.cache_clear()
        with self.assertRaises(RuntimeError):
            planner.load()
        with closing(sqlite3.connect(repo.path)) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0],99)

    def test_sqlite_v0_and_weekly_unversioned_state_migrate_atomically(self):
        legacy = {'provider':'cnvs','board_id':None,'layout_id':None,'initialized':False,
                  'grid_items':[],'header_ids':{},'time_label_ids':{},'lessons':{}}
        database = str(self.source)+'.sqlite3'
        self.source.write_text(json.dumps(legacy))
        with closing(sqlite3.connect(database)) as connection:
            connection.execute('CREATE TABLE state(id INTEGER PRIMARY KEY,value TEXT,previous TEXT)')
            connection.execute('INSERT INTO state VALUES(1,?,?)',(json.dumps(legacy),json.dumps(legacy)))
            connection.commit()
        with patch.object(storage,'STORAGE_FILE',self.source):
            current = storage.load()
            self.assertEqual(current,{**legacy,'schema_version':1,'revision':0})
            self.assertEqual(storage.repo().history()[0]['revision'],0)
            self.assertIsNone(storage.repo().read(previous=True))
        self.assertEqual(json.loads(self.source.read_text()),legacy)

    def test_missing_state_never_reimports_stale_json(self):
        self.source.write_text(json.dumps(planner._empty()))
        self.create()
        repo = planner.repo()
        with repo.transaction() as connection:
            connection.execute('DELETE FROM state')
        repository.cache_clear()
        with self.assertRaises(RuntimeError):
            planner.load()
        with closing(sqlite3.connect(repo.path)) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM state').fetchone()[0],0)

    def test_invalid_weekly_journal_and_unknown_state_version_are_rejected(self):
        with patch.object(storage,'STORAGE_FILE',self.source):
            valid = storage.load()
            for change in [{'schema_version':2},{'pending_operation':{'kind':'move'}},{'lessons':{'broken':{}}}]:
                with storage.repo().transaction() as connection:
                    connection.execute('UPDATE state SET value=?',(json.dumps({**valid,**change}),))
                with self.assertRaises(RuntimeError):
                    storage.load()
