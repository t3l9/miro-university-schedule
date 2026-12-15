"""Period isolation, immutable versions, CAS, and atomic recovery."""
from copy import deepcopy
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.api import app
from app import planner, planner_periods


class PeriodTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        context = patch.object(planner, 'FILE', Path(self.tmp.name) / 'planner.json')
        context.start(); self.addCleanup(context.stop)
        self.client = TestClient(app)

    def view(self):
        return self.client.get('/api/planner').json()

    def post(self, url, data=None, expected=None):
        return self.client.post('/api/planner/' + url, json=data,
            headers={'If-Match': str(self.view()['revision'] if expected is None else expected)})

    def lesson(self):
        return planner.put_lesson(planner.LessonDraft(subject='Анализ', day='Понедельник', slot=1, groups=['g1'], weeks=[1]))['lesson']

    def test_existing_schedule_migrates_to_initial_period_without_changes(self):
        lesson = self.lesson()
        before = planner.load()
        with planner.repo().transaction() as db:
            for table in ('schedule_versions', 'schedule_workspace', 'schedule_periods'):
                db.execute('DROP TABLE ' + table)
            db.execute('PRAGMA user_version=3')
        from app.repository import StateRepository
        repository = StateRepository(planner.FILE, planner._read_legacy, planner.validate_state,
                                     planner.academic_projection, planner.migrate_state)
        self.assertEqual(repository.read(), before)
        state = self.view()
        self.assertEqual(state['lessons'], [lesson])
        self.assertEqual(len(state['workspace']['periods']), 1)
        with closing(repository.connect()) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 4)

    def test_periods_are_isolated_and_switching_preserves_ids_and_publication(self):
        lesson = self.lesson()
        current = planner.load()
        current['publication'] = {'status':'done','board_url':'https://cnvs.app/#old',
                                  'published_revision': current['revision']}
        planner.save(current)
        first = self.view()['workspace']['active_period_id']
        created = self.post('periods', {'academic_year':'2026/27','term':'spring','mode':'empty'})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()['lessons'], [])
        self.assertIsNone(created.json()['publication'])
        second = created.json()['workspace']['active_period_id']
        self.assertNotEqual(first, second)
        planner.put_lesson(planner.LessonDraft(subject='Физика', day='Вторник', slot=2, groups=['g1'], weeks=[2]))
        response = self.post('periods/' + first + '/activate')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['lessons'], [lesson])
        self.assertEqual(response.json()['publication']['board_url'], 'https://cnvs.app/#old')
        self.assertEqual(response.json()['publication']['published_revision'], response.json()['revision'])
        back = self.post('periods/' + second + '/activate').json()
        self.assertEqual([x['subject'] for x in back['lessons']], ['Физика'])
        self.assertEqual(back['settings']['academic_year'], '2026/27')

    def test_copy_new_academic_year_keeps_old_period_and_copies_catalogs(self):
        lesson = self.lesson()
        original = self.view()
        result = self.post('periods', {'academic_year':'2027/28','term':'autumn','mode':'copy'})
        self.assertEqual(result.status_code, 201, result.text)
        copy = result.json()
        self.assertEqual(copy['lessons'], [lesson])
        self.assertEqual(copy['settings']['resources'], original['settings']['resources'])
        self.assertEqual(copy['settings']['academic_year'], '2027/28')
        planner.delete_lesson(lesson['id'])
        back = self.post('periods/' + original['workspace']['active_period_id'] + '/activate')
        self.assertEqual(back.json()['lessons'], [lesson])

    def test_saved_versions_are_immutable_and_restore_protects_unsaved_revision(self):
        lesson = self.lesson()
        saved = self.post('versions', {'name':'Утверждено'})
        self.assertEqual(saved.status_code, 201, saved.text)
        version_id = saved.json()['workspace']['versions'][0]['id']
        snapshot = deepcopy(planner_periods.repository().get_version(version_id))
        planner.delete_lesson(lesson['id'])
        self.assertEqual(planner_periods.repository().get_version(version_id), snapshot)
        revision = self.view()['revision']
        restored = self.post('versions/' + version_id + '/restore')
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()['lessons'], [lesson])
        self.assertGreater(restored.json()['revision'], revision)
        versions = restored.json()['workspace']['versions']
        self.assertEqual(len(versions), 2)
        before_id = next(v['id'] for v in versions if v['id'] != version_id)
        self.assertEqual(planner_periods.repository().get_version(before_id)['lessons'], {})
        self.assertEqual(planner_periods.repository().get_version(version_id), snapshot)

    def test_wrong_period_version_stale_revision_and_duplicate_are_atomic(self):
        self.lesson()
        response = self.post('versions', {'name':'Версия 1'})
        version_id = response.json()['workspace']['versions'][0]['id']
        before = planner.load()
        duplicate = self.post('versions', {'name':'Версия 1'})
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(planner.load(), before)
        self.assertEqual(self.post('periods', {'academic_year':'2027/28','term':'autumn'}, expected=0).status_code, 409)
        self.assertEqual(planner.load(), before)
        self.assertEqual(self.post('periods', {'academic_year':'2026/27','term':'autumn'}).status_code, 400)
        self.assertEqual(planner.load(), before)
        self.assertEqual(self.post('periods', {'academic_year':'2027/29','term':'autumn'}).status_code, 422)
        self.assertEqual(planner.load(), before)
        self.post('periods', {'academic_year':'2027/28','term':'autumn'})
        after = planner.load()
        self.assertEqual(self.post('versions/' + version_id + '/restore').status_code, 404)
        self.assertEqual(planner.load(), after)

    def test_switch_and_restore_are_blocked_during_publication(self):
        saved = self.post('versions', {'name':'Черновик'}).json()
        identifier = saved['workspace']['active_period_id']
        version_id = saved['workspace']['versions'][0]['id']
        planner.request_publication()
        before = planner.load()
        for path, data in [('periods',{'academic_year':'2027/28','term':'autumn'}),
                           ('periods/'+identifier+'/activate',None),
                           ('versions/'+version_id+'/restore',None)]:
            self.assertEqual(self.post(path, data).status_code, 409)
            self.assertEqual(planner.load(), before)

    def test_failed_switch_rolls_back_pointer_and_state(self):
        first = self.view()['workspace']['active_period_id']
        self.post('periods', {'academic_year':'2027/28','term':'autumn'})
        before = self.view()
        with patch.object(planner, '_commit', side_effect=RuntimeError('disk failed')):
            with self.assertRaises(RuntimeError):
                planner_periods.activate_period(first, before['revision'])
        self.assertEqual(self.view(), before)

    def test_api_contract_preconditions_and_reopen(self):
        before = self.view()
        self.assertEqual(self.client.post('/api/planner/periods', json={'academic_year':'2027/28','term':'autumn'}).status_code, 422)
        self.assertEqual(self.client.post('/api/planner/versions', json={'name':'x'}, headers={'If-Match':'*'}).status_code, 400)
        self.assertEqual(self.view(), before)
        self.lesson()
        self.post('versions', {'name':'Снимок'})
        created = self.post('periods', {'academic_year':'2027/28','term':'autumn'}).json()
        from app.repository import repository
        repository.cache_clear()
        self.assertEqual(self.view(), created)
        schema = self.client.get('/openapi.json').json()
        for path in ('/api/planner/periods','/api/planner/versions'):
            self.assertIn('requestBody', schema['paths'][path]['post'])
            self.assertIn('$ref', schema['paths'][path]['post']['responses']['201']['content']['application/json']['schema'])

    def test_delete_version_updates_active_label_and_rejects_missing(self):
        v1 = self.post('versions', {'name': 'Версия 2'}).json()['workspace']['versions'][0]['id']
        v2 = self.post('versions', {'name': 'Версия 3'}).json()['workspace']['versions'][0]['id']
        deleted = self.client.delete('/api/planner/versions/' + v2, headers={'If-Match': str(self.view()['revision'])})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual([v['name'] for v in deleted.json()['workspace']['versions']], ['Версия 2'])
        self.assertEqual(deleted.json()['settings']['version'], 'Версия 2')
        missing = self.client.delete('/api/planner/versions/' + v2, headers={'If-Match': str(self.view()['revision'])})
        self.assertEqual(missing.status_code, 404)
        deleted_last = self.client.delete('/api/planner/versions/' + v1, headers={'If-Match': str(self.view()['revision'])})
        self.assertEqual(deleted_last.status_code, 200, deleted_last.text)
        self.assertEqual(deleted_last.json()['workspace']['versions'], [])
        self.assertEqual(deleted_last.json()['settings']['version'], '1')
