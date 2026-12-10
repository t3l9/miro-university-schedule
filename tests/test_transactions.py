"""Real spawned-process checks; only temporary files and simulated board I/O."""
import json
import multiprocessing
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app import planner, storage


def draft(index=0):
    return planner.LessonDraft(subject='Занятие '+str(index), day=planner.DAYS[0], slot=index+1,
                               groups=['g1'], weeks=[1])


def edit_process(path, index, expected, barrier, queue):
    planner.FILE = Path(path)
    barrier.wait(15)
    try:
        queue.put(('ok',planner.put_lesson(draft(index),expected=expected)['revision']))
    except planner.ConflictError:
        queue.put(('conflict',None))


def weekly_process(path, barrier, queue):
    storage.STORAGE_FILE = Path(path)
    barrier.wait(15)
    with storage.operation():
        state = storage.load()
        time.sleep(.1)
        state['layout_id'] = 'test-'+str(state['revision']+1)
        storage.commit(state,'test-operation')
    queue.put('ok')


def crash_in_transaction(path, ready):
    planner.FILE = Path(path)
    with planner.transaction():
        state = planner.load()
        state['revision'] = 1
        planner.save(state,academic=True,reason='crash-test')
        ready.set()
        time.sleep(60)


def weekly_journal_process(path, ready):
    storage.STORAGE_FILE = Path(path)
    with storage.operation():
        state = storage.load()
        from app.config import DAYS,TIME_SLOTS,WEEK_BOTH
        state['pending_lesson'] = {'id':'pending','item_id':'remote-id','day':DAYS[0],
            'slot':TIME_SLOTS[0],'week':WEEK_BOTH,'subject':'Математика','lesson_type':'лекция',
            'format':'очно','teacher':'Иванов','room':'414'}
        storage.save(state)
        ready.set()
        time.sleep(60)


def publication_process(path, barrier, queue):
    from app import planner_publish, cnvs_client
    planner.FILE = Path(path)
    def remote(method, endpoint, body=None):
        if method == 'POST':
            with open(path+'.requests','a') as log:
                log.write('POST\n')
            time.sleep(.15)
            return {'id':'new-board','imported':{'images':6},'ids':{'images':[f'image-{i}' for i in range(6)]}}
        with planner.transaction() as connection:
            plan = json.loads(connection.execute('SELECT plan FROM publication_jobs ORDER BY created_at DESC LIMIT 1').fetchone()['plan'])
        return {'images':[{'id':f'image-{i}',**image} for i,image in enumerate(plan['content']['images'])]}
    barrier.wait(15)
    with patch.object(cnvs_client,'_request',side_effect=remote):
        queue.put(planner_publish.process_once(planner.publication_jobs(),cnvs_client.SemesterBoardAdapter()))


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'state.json'
        file_patch = patch.object(planner,'FILE',self.path)
        file_patch.start()
        self.addCleanup(file_patch.stop)
        self.ctx = multiprocessing.get_context('spawn')

    def race(self, target, args):
        barrier, queue = self.ctx.Barrier(2), self.ctx.Queue()
        processes = [self.ctx.Process(target=target,args=(*values,barrier,queue)) for values in args]
        for process in processes:
            process.start()
        try:
            results = [queue.get(timeout=20) for _ in processes]
            for process in processes:
                process.join(20)
                self.assertEqual(process.exitcode,0)
            return results
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
            queue.close()

    def test_two_processes_same_revision_only_one_commit(self):
        planner.load()
        results = self.race(edit_process,[(str(self.path),0,0),(str(self.path),1,0)])
        self.assertEqual(sorted(result[0] for result in results),['conflict','ok'])
        self.assertEqual(planner.load()['revision'],1)
        self.assertEqual(len(planner.load()['lessons']),1)

    def test_without_if_match_both_edits_survive(self):
        # Also exercise simultaneous first-use initialization, without a parent connection.
        results = self.race(edit_process,[(str(self.path),0,None),(str(self.path),1,None)])
        self.assertEqual(sorted(result[1] for result in results),[1,2])
        self.assertEqual(len(planner.load()['lessons']),2)

    def test_weekly_operation_excludes_other_processes(self):
        results = self.race(weekly_process,[(str(self.path),),(str(self.path),)])
        with patch.object(storage,'STORAGE_FILE',self.path):
            self.assertEqual(storage.load()['revision'],2)
        self.assertEqual(results,['ok','ok'])

    def test_process_crash_rolls_back_uncommitted_state(self):
        before = planner.load()
        ready = self.ctx.Event()
        process = self.ctx.Process(target=crash_in_transaction,args=(str(self.path),ready))
        process.start()
        try:
            self.assertTrue(ready.wait(15))
        finally:
            process.terminate()
            process.join(10)
        self.assertEqual(planner.load(),before)
        self.assertEqual(planner.put_lesson(draft(),expected=0)['revision'],1)

    def test_weekly_pending_journal_survives_owner_death(self):
        ready = self.ctx.Event()
        process = self.ctx.Process(target=weekly_journal_process,args=(str(self.path),ready))
        process.start()
        try:
            self.assertTrue(ready.wait(15))
        finally:
            process.terminate()
            process.join(10)
        with patch.object(storage,'STORAGE_FILE',self.path):
            with storage.operation():
                state = storage.load()
                self.assertEqual(state['pending_lesson']['item_id'],'remote-id')
                state.pop('pending_lesson')
                storage.save(state)
            self.assertNotIn('pending_lesson',storage.load())

    def test_two_workers_only_one_publication_owner(self):
        from app import planner_publish
        planner.request_publication()
        results = self.race(publication_process,[(str(self.path),),(str(self.path),)])
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual(Path(str(self.path)+'.requests').read_text(),'POST\n')
        self.assertEqual(planner.publication_status()['status'],'done')

    def test_persisted_verification_resumes_in_another_process(self):
        from app import planner_publish as publish
        planner.request_publication()
        from app.cnvs_client import SemesterBoardAdapter
        jobs = planner.publication_jobs()
        job = jobs.claim()
        plan = SemesterBoardAdapter().prepare(publish.prepare_sheets(job.snapshot))
        result = {'id':'new-board','imported':{'images':6},'ids':{'images':[f'image-{i}' for i in range(6)]}}
        jobs.prepared(job,plan)
        jobs.received(job,result)
        with planner.transaction() as connection:
            connection.execute('UPDATE publication_jobs SET lease_until=0')
        results = self.race(publication_process,[(str(self.path),),(str(self.path),)])
        self.assertEqual(sorted(results),[False,True])
        self.assertFalse(Path(str(self.path)+'.requests').exists())
        self.assertEqual(planner.publication_status()['status'],'done')

    def test_one_time_migration_preserves_source_and_revision(self):
        state = planner._empty()
        state['revision'] = 7
        state['lessons'] = {'kept':{'id':'kept',**draft().model_dump()}}
        self.path.write_text(json.dumps(state,ensure_ascii=False))
        original = self.path.read_bytes()
        self.assertEqual(planner.load(),state)
        self.assertEqual(planner.put_lesson(draft(1),expected=7)['revision'],8)
        self.assertEqual(self.path.read_bytes(),original)
        self.assertEqual(planner.repo().read(previous=True),state)
        self.assertEqual(planner.load()['lessons']['kept']['id'],'kept')

    def test_invalid_migration_never_initializes_empty_state(self):
        self.path.write_text('{broken')
        with self.assertRaises(RuntimeError):
            planner.load()
        self.assertEqual(self.path.read_text(),'{broken')
        self.path.write_text(json.dumps(planner._empty()))
        self.assertEqual(planner.load()['revision'],0)

    def test_migration_marks_legacy_inflight_job_explicitly(self):
        state = planner._empty()
        state['publication'] = {'status':'running','board_id':'previous','published_revision':0}
        self.path.write_text(json.dumps(state))
        self.assertEqual(planner.load()['publication']['status'],'error')
        self.assertEqual(planner.load()['publication']['board_id'],'previous')
