from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import planner, planner_publish as publish, cnvs_client


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        file_patch = patch.object(planner, 'FILE', Path(self.tmp.name) / 'draft.json')
        file_patch.start()
        self.addCleanup(file_patch.stop)
        planner.put_lesson(planner.LessonDraft(subject='Математика', day=planner.DAYS[0], slot=1,
                                               groups=['g1'], weeks=[1,3], subgroup='5'))
        state = planner.load()
        state['publication'] = {'status':'done','board_id':'previous','board_url':'https://cnvs.app/#previous',
                                'published_revision':0,'published_at':'previous-date','image_ids':['old']*6}
        planner.save(state)
        self.previous = deepcopy(state['publication'])
        self.boards = {'previous':{'images':[{'id':'old','dataUrl':'old semester'}]}}
        self.calls = []
        self.jobs = planner.publication_jobs()
        self.adapter = cnvs_client.SemesterBoardAdapter()

    def remote(self, method, path, body=None):
        self.calls.append((method,path))
        if method == 'POST':
            self.assertEqual(path, '/api/boards')
            self.assertEqual(body.get('lock'), 'write')
            self.assertIn(len(body['content']['images']),(1,6))
            count=len(body['content']['images'])
            board_id = 'version-' + str(len(self.boards))
            ids = [f'{board_id}-{i}' for i in range(count)]
            self.boards[board_id] = {'images':[{'id':ident, **deepcopy(image)} for ident,image in zip(ids,body['content']['images'])]}
            return {'id':board_id,'access_key':'key-'+board_id,'imported':{'images':count},'ids':{'images':ids}}
        return deepcopy(self.boards[path.rsplit('/',1)[-1]])

    def assert_previous(self):
        current = planner.publication_status()
        for key in ['board_id','board_url','published_revision','published_at','image_ids']:
            self.assertEqual(current[key], self.previous[key])
        self.assertEqual(self.boards['previous']['images'], [{'id':'old','dataUrl':'old semester'}])

    def test_atomic_version_switch_preserves_concurrent_edits(self):
        job = planner.request_publication(expected=1)
        self.assert_previous()
        def editing_remote(method,path,body=None):
            result = self.remote(method,path,body)
            if method == 'POST':
                planner.put_lesson(planner.LessonDraft(subject='Физика',day=planner.DAYS[1],slot=2,groups=['g2'],weeks=[1]))
                self.assert_previous()  # not promoted until verification
            return result
        with patch.object(cnvs_client, '_request', side_effect=editing_remote):
            self.assertTrue(publish.process_once(self.jobs,self.adapter))
        state = planner.load()
        self.assertEqual(state['revision'], 2)
        self.assertEqual(len(state['lessons']), 2)
        self.assertEqual(state['publication']['status'], 'done')
        self.assertEqual(state['publication']['published_revision'], 1)
        self.assertNotEqual(state['publication']['board_id'], 'previous')
        old_boards = deepcopy(self.boards)
        planner.request_publication(expected=2)
        with patch.object(cnvs_client, '_request', side_effect=self.remote):
            publish.process_once(self.jobs,self.adapter)
        for key, value in old_boards.items():
            self.assertEqual(self.boards[key], value)
        self.assertEqual(len(self.boards), 3)
        self.assertEqual([m for m,p in self.calls], ['POST','GET','POST','GET'])

    def test_prepare_all_days_before_any_external_write(self):
        planner.request_publication()
        with patch.object(publish.planner_render, 'sheet', side_effect=ValueError('second sheet failed')), patch.object(cnvs_client,'_request') as request:
            publish.process_once(self.jobs,self.adapter)
        request.assert_not_called()
        self.assertEqual(planner.publication_status()['status'],'error')
        self.assert_previous()

    def test_failed_atomic_create_does_not_touch_previous(self):
        planner.request_publication()
        with patch.object(cnvs_client,'_request',side_effect=cnvs_client.CnvsError(503,'timeout after commit')) as request:
            publish.process_once(self.jobs,self.adapter)
        self.assertEqual(request.call_count,1)
        self.assertEqual(planner.publication_status()['status'],'error')
        self.assert_previous()
        self.assertFalse(publish.process_once(self.jobs,self.adapter))  # no automatic POST replay

    def test_missing_atomic_import_confirmation_is_not_success(self):
        planner.request_publication()
        with patch.object(cnvs_client,'_request',return_value={'id':'empty-board'}):
            publish.process_once(self.jobs,self.adapter)
        self.assertEqual(planner.publication_status()['status'],'error')
        self.assert_previous()

    def test_verification_rejects_partial_or_changed_board(self):
        for damage in ('missing','changed'):
            with self.subTest(damage=damage):
                planner.request_publication()
                def damaged(method,path,body=None):
                    result = self.remote(method,path,body)
                    if method == 'GET':
                        if damage == 'missing':
                            result['images'].pop()
                        else:
                            result['images'][0]['dataUrl'] = 'different semester'
                    return result
                with patch.object(cnvs_client,'_request',side_effect=damaged):
                    publish.process_once(self.jobs,self.adapter)
                self.assertEqual(planner.publication_status()['status'],'error')
                self.assert_previous()

    def test_prepared_job_resumes_and_verifying_job_only_reads(self):
        planner.request_publication()
        repository = planner.repo()
        job = self.jobs.claim()
        plan = self.adapter.prepare(publish.prepare_sheets(job.snapshot))
        self.jobs.prepared(job,plan)
        with repository.transaction() as connection:
            connection.execute('UPDATE publication_jobs SET lease_until=0')
        with patch.object(publish,'prepare_sheets',side_effect=AssertionError('prepared plan must be reused')), patch.object(cnvs_client,'_request',side_effect=self.remote):
            publish.process_once(self.jobs,self.adapter)
        self.assertEqual(planner.publication_status()['status'],'done')
        planner.request_publication()
        job = self.jobs.claim()
        plan = self.adapter.prepare(publish.prepare_sheets(job.snapshot))
        result = self.remote('POST','/api/boards',plan)
        self.jobs.prepared(job,plan)
        self.jobs.received(job,result)
        with repository.transaction() as connection:
            connection.execute('UPDATE publication_jobs SET lease_until=0 WHERE id=?',(job.id,))
        self.calls.clear()
        with patch.object(cnvs_client,'_request',side_effect=self.remote):
            publish.process_once(self.jobs,self.adapter)
        self.assertEqual(self.calls,[('GET','/api/boards/'+result['id'])])
        self.assertEqual(planner.publication_status()['status'],'done')

    def test_uncertain_post_after_restart_is_not_replayed(self):
        planner.request_publication()
        repository = planner.repo()
        job = self.jobs.claim()
        self.jobs.prepared(job,self.adapter.prepare(publish.prepare_sheets(job.snapshot)))
        self.jobs.submitting(job)
        with repository.transaction() as connection:
            connection.execute('UPDATE publication_jobs SET lease_until=0')
        with patch.object(cnvs_client,'_request') as request:
            publish.process_once(self.jobs,self.adapter)
        request.assert_not_called()
        self.assertEqual(planner.publication_status()['status'],'error')
        self.assertIn('результат неизвестен',planner.publication_status()['error'])
        self.assert_previous()

    def test_owner_fencing_and_read_only_status(self):
        planner.request_publication()
        repository = planner.repo()
        first = self.jobs.claim()
        self.assertIsNone(self.jobs.claim())
        before = planner.load()
        previous = repository.read(previous=True)
        self.assertEqual(planner.publication_status(), before['publication'])
        self.assertEqual(planner.load(), before)
        self.assertEqual(repository.read(previous=True), previous)
        with repository.transaction() as connection:
            connection.execute('UPDATE publication_jobs SET lease_until=0')
        second = self.jobs.claim()
        self.assertNotEqual(first.owner, second.owner)
        with self.assertRaises(publish.LostOwnership):
            self.jobs.fail(first,'stale worker')
        self.assertEqual(planner.publication_status()['status'],'running')

    def test_corrupt_storage_record_is_rejected_inside_job_store(self):
        planner.request_publication()
        with planner.transaction() as connection:
            connection.execute("UPDATE publication_jobs SET snapshot='{broken'")
        with patch.object(cnvs_client,'_request') as request:
            self.assertFalse(publish.process_once(self.jobs,self.adapter))
        request.assert_not_called()
        self.assertEqual(planner.publication_status()['status'],'error')
        self.assert_previous()

    def test_start_is_serialized_and_rejects_stale_revision(self):
        with self.assertRaises(planner.ConflictError):
            planner.request_publication(expected=0)
        planner.request_publication(expected=1)
        with self.assertRaises(planner.ConflictError):
            planner.request_publication(expected=1)
