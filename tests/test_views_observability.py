"""Projection equivalence, cache semantics, correlated failures and worker recovery."""
import asyncio
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch,Mock

import httpx
from fastapi.testclient import TestClient
from app import planner,storage,planner_publish as publish,observability as obs
from app.api import app
from app.assets import Assets
from app.publication_contracts import PublishedBoard
from app.repository import StateRepository
from app.schedule_view import index_cells


class Board:
    def __init__(self,block=None,error=False):
        self.block=block;self.error=error;self.entered=threading.Event();self.resume=threading.Event();self.calls=[]
    def wait(self,phase):
        self.calls.append(phase)
        if self.block==phase:
            self.entered.set()
            if not self.resume.wait(5):raise RuntimeError('Test release timed out')
    def prepare(self,sheets):self.wait('prepare');return {'opaque':'plan'}
    def create(self,plan):
        self.wait('create')
        if self.error:raise RuntimeError('private exception payload') from TimeoutError('secret cause')
        return {'receipt':'opaque'}
    def verify(self,plan,receipt):
        self.wait('verify');return PublishedBoard('new','https://cnvs.app/#new',tuple(str(i) for i in range(6)))


class ViewsObservabilityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.directory=Path(tmp.name)
        for module,name,path in [(planner,'FILE','planner.json'),(storage,'STORAGE_FILE','weekly.json')]:
            mock=patch.object(module,name,self.directory/path);mock.start();self.addCleanup(mock.stop)
        self.client=TestClient(app)

    def lesson(self,**changes):
        data=planner.LessonDraft(subject='Алгебра',day=planner.DAYS[0],slot=1,groups=['g1'],weeks=[1],**changes).model_dump()
        return data

    def fake_ready_worker(self):
        worker=Mock();worker.ready.return_value=True
        for name,value in [('publication_worker',worker),('stopping',False)]:
            patched=patch.object(app.state,name,value,create=True);patched.start();self.addCleanup(patched.stop)

    def test_cells_match_scan_with_shared_groups_duration_and_order(self):
        lessons=[]
        for n,(week,subgroup,slot,duration,groups) in enumerate([(4,'2',1,2,['g1','g2']),(1,'1',2,3,['g1']),(1,'2',1,1,['g1'])]):
            item={**self.lesson(),'weeks':[week],'subgroup':subgroup,'slot':slot,'duration':duration,'groups':groups,'id':str(n)};lessons.append(item)
        before=deepcopy(lessons);indexed=index_cells(lessons)
        for day in planner.DAYS:
            for slot in range(1,8):
                for group in ('g1','g2','g3'):
                    expected=sorted([l for l in lessons if l['day']==day and group in l['groups'] and l['slot']<=slot<l['slot']+l['duration']],key=lambda l:(min(l['weeks']),l['subgroup']))
                    self.assertEqual(indexed.get((day,slot,group),[]),expected)
        self.assertIs(indexed[(planner.DAYS[0],1,'g2')][0],lessons[0]);self.assertEqual(lessons,before)

    def test_frozen_asset_urls_etags_and_explicit_cache_policy(self):
        html=self.client.get('/');self.assertEqual(html.headers['cache-control'],'no-cache')
        url=re.search(r'src="(/static/[a-f0-9]{64}/planner.js)"',html.text)[1]
        resource=self.client.get(url);self.assertEqual(resource.status_code,200)
        self.assertIn('immutable',resource.headers['cache-control'])
        self.assertEqual(self.client.get(url,headers={'If-None-Match':resource.headers['etag']}).status_code,304)
        head=self.client.head(url);self.assertEqual(head.content,b'');self.assertEqual(head.headers['content-length'],str(len(resource.content)))
        self.assertEqual(self.client.get('/static/planner.js').headers['cache-control'],'no-cache')
        wrong=url.replace(url.split('/')[2],'0'*64)
        response=self.client.get(wrong);self.assertEqual(response.status_code,404);self.assertNotIn('immutable',response.headers['cache-control'])
        (self.directory/'a.js').write_text('first');first=Assets(self.directory)
        (self.directory/'a.js').write_text('second');second=Assets(self.directory)
        self.assertNotEqual(first.version,second.version);self.assertEqual(first.files['a.js'],b'first')

    def test_publication_is_fresh_at_same_academic_revision_and_status_skips_full_read(self):
        planner.request_publication();before=self.client.get('/api/planner')
        job=planner.publication_jobs().claim();planner.publication_jobs().prepared(job,{'opaque':'plan'})
        after=self.client.get('/api/planner',headers={'If-None-Match':before.headers['etag']})
        self.assertEqual(after.status_code,200);self.assertEqual(after.headers['cache-control'],'no-store')
        self.assertEqual(before.headers['etag'],after.headers['etag'])
        self.assertNotEqual(before.json()['publication']['phase'],after.json()['publication']['phase'])
        with patch.object(planner.repo(),'read',side_effect=AssertionError('Full state must not be loaded')):
            response=self.client.get('/api/planner/publication')
            self.assertEqual(response.status_code,200);self.assertEqual(response.json()['phase'],'prepared')

    def test_request_id_is_propagated_validated_and_in_error_contract(self):
        response=self.client.post('/api/planner/lessons',json={},headers={'X-Request-ID':'request-123'})
        self.assertEqual(response.status_code,422);self.assertEqual(response.headers['x-request-id'],'request-123')
        self.assertEqual(response.json()['request_id'],'request-123')
        response=self.client.get('/api/health',headers={'X-Request-ID':'invalid id'})
        self.assertRegex(response.headers['x-request-id'],r'^[a-f0-9]{32}$')

    def test_unexpected_weekly_error_has_correlated_safe_logs(self):
        with patch.object(storage,'load',side_effect=RuntimeError('secret payload')),self.assertLogs('schedule',level='INFO') as captured:
            response=self.client.get('/api/schedule?search=private',headers={'X-Request-ID':'failed-request'})
        self.assertEqual(response.status_code,500);self.assertEqual(response.headers['x-request-id'],'failed-request')
        values=[json.loads(obs.JsonFormatter().format(record)) for record in captured.records]
        self.assertNotIn('secret payload',json.dumps(values));self.assertNotIn('search=private',json.dumps(values))
        error=next(value for value in values if value['event']=='request_failed')
        self.assertEqual(error['request_id'],'failed-request');self.assertTrue(error['frames'])
        self.assertEqual(response.json()['error_id'],error['error_id'])

    def test_concurrent_request_contexts_are_isolated_across_sync_workers(self):
        value=planner.view();barrier=threading.Barrier(2)
        def view():
            identity=obs.current()['request_id'];barrier.wait(3)
            obs.bind(revision=1 if identity=='one' else 2);return value
        async def probe():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                return await asyncio.gather(*[client.get('/api/planner',headers={'X-Request-ID':identity}) for identity in ('one','two')])
        with patch.object(planner,'view',side_effect=view),self.assertLogs('schedule',level='INFO') as captured:
            responses=asyncio.run(probe())
        self.assertTrue(all(response.status_code==200 for response in responses))
        values={record.fields['request_id']:record.fields['revision'] for record in captured.records if record.msg=='request_finished'}
        self.assertEqual(values,{'one':1,'two':2})

    def test_background_failure_context_survives_in_database_and_api(self):
        with self.assertLogs('schedule',level='INFO') as captured:
            result=self.client.post('/api/planner/publish',headers={'X-Request-ID':'original-request'})
            job=result.json()['job_id'];board=Board(error=True)
            publish.process_once(planner.publication_jobs(),board)
        state=planner.publication_status();diagnostic=self.client.get(f'/api/planner/publications/{job}/diagnostic')
        self.assertEqual(diagnostic.status_code,200,diagnostic.text)
        value=diagnostic.json();self.assertEqual(value['request_id'],'original-request')
        detail=value['diagnostic'];self.assertEqual(detail['error_id'],state['error_id'])
        self.assertEqual(detail['phase'],'submitting');self.assertEqual(detail['revision'],0);self.assertTrue(detail['frames']);self.assertIn('TimeoutError',detail['causes'][0]['error_type'])
        failed=next(record for record in captured.records if record.msg=='publication_failed')
        self.assertEqual(failed.fields['request_id'],'original-request');self.assertEqual(failed.fields['job_id'],job)
        self.assertNotIn('private exception payload',obs.JsonFormatter().format(failed))
        # Read through a new repository object to establish persistence, without live state mutation.
        repository=StateRepository(str(planner.FILE.resolve()),planner._read_legacy,planner.validate_state,planner.academic_projection,planner.migrate_state)
        with closing(repository.connect()) as connection:
            stored=json.loads(connection.execute('SELECT diagnostic FROM publication_jobs WHERE id=?',(job,)).fetchone()[0])
        self.assertEqual(stored,detail)

    def test_corrupt_job_has_a_readable_correlated_diagnostic(self):
        response=self.client.post('/api/planner/publish',headers={'X-Request-ID':'corrupt-job-request'})
        job=response.json()['job_id']
        with planner.transaction() as connection:
            connection.execute("UPDATE publication_jobs SET snapshot='{broken' WHERE id=?",(job,))
        with self.assertLogs('schedule',level='ERROR') as captured:
            self.assertFalse(publish.process_once(planner.publication_jobs(),Board()))
        response=self.client.get(f'/api/planner/publications/{job}/diagnostic')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['diagnostic']['request_id'],'corrupt-job-request')
        self.assertEqual(captured.records[0].fields['request_id'],'corrupt-job-request')
        self.assertEqual(response.json()['diagnostic']['phase'],'claim')

    def test_readiness_does_not_create_missing_stores_and_liveness_stays_ok(self):
        self.fake_ready_worker()
        response=self.client.get('/api/ready');self.assertEqual(response.status_code,503)
        self.assertFalse(response.json()['checks']['planner']);self.assertFalse(response.json()['checks']['weekly'])
        self.assertFalse(list(self.directory.iterdir()))
        self.assertEqual(self.client.get('/api/health').status_code,200)

    def test_readiness_checks_writes_schema_and_state_without_changing_history(self):
        self.fake_ready_worker();planner.initialize();storage.initialize()
        before=(planner.load(),storage.load(),planner.history())
        with patch('requests.Session.request',side_effect=AssertionError('No external readiness probe')):
            self.assertEqual(self.client.get('/api/ready').status_code,200)
        self.assertEqual((planner.load(),storage.load(),planner.history()),before)
        with planner.transaction():
            response=self.client.get('/api/ready')
            self.assertEqual(response.status_code,503);self.assertFalse(response.json()['checks']['planner'])
        self.assertEqual(self.client.get('/api/ready').status_code,200)
        with patch.object(planner,'validate_state',side_effect=ValueError('broken')):
            self.assertEqual(self.client.get('/api/ready').status_code,503)
        app.state.stopping=True;self.assertEqual(self.client.get('/api/ready').status_code,503)

    def worker_attempt(self,phase):
        state=planner.load();state['publication']={'status':'done','board_id':'previous','board_url':'https://cnvs.app/#previous','published_revision':0};planner.save(state)
        planner.request_publication();board=Board(block=phase);worker=publish.start_worker(planner.publication_jobs(),board)
        self.addCleanup(board.resume.set)
        self.assertTrue(board.entered.wait(3));self.assertFalse(worker.close(.01));self.assertFalse(worker.ready())
        self.assertEqual(planner.publication_status()['board_id'],'previous')
        board.resume.set();worker.thread.join(3);self.assertFalse(worker.thread.is_alive())
        return board

    def test_shutdown_fences_unsubmitted_plan_and_restart_can_resume(self):
        board=self.worker_attempt('prepare');self.assertNotIn('create',board.calls)
        resumed=Board();publish.process_once(planner.publication_jobs(),resumed)
        self.assertEqual(resumed.calls,['prepare','create','verify']);self.assertEqual(planner.publication_status()['board_id'],'new')

    def test_shutdown_fences_uncertain_post_without_late_promotion_or_replay(self):
        board=self.worker_attempt('create');self.assertNotIn('verify',board.calls)
        resumed=Board();publish.process_once(planner.publication_jobs(),resumed)
        self.assertEqual(resumed.calls,[]);self.assertEqual(planner.publication_status()['board_id'],'previous')
        self.assertEqual(planner.publication_status()['status'],'error')

    def test_shutdown_keeps_receipt_and_restart_only_verifies(self):
        self.worker_attempt('verify');resumed=Board()
        publish.process_once(planner.publication_jobs(),resumed)
        self.assertEqual(resumed.calls,['verify']);self.assertEqual(planner.publication_status()['board_id'],'new')

    def test_shutdown_grace_allows_active_job_to_finish(self):
        planner.request_publication();board=Board(block='verify');worker=publish.start_worker(planner.publication_jobs(),board)
        self.assertTrue(board.entered.wait(3));timer=threading.Timer(.02,board.resume.set);timer.start()
        try:self.assertTrue(worker.close(2))
        finally:board.resume.set();timer.join();worker.thread.join(3)
        self.assertEqual(planner.publication_status()['status'],'done')

    def test_sqlite_v2_job_migration_keeps_state_history_and_existing_jobs(self):
        planner.request_publication();before=planner.load();history=planner.history();repository=planner.repo()
        with closing(repository.connect()) as connection:
            connection.execute('ALTER TABLE publication_jobs DROP COLUMN context')
            connection.execute('ALTER TABLE publication_jobs DROP COLUMN diagnostic')
            connection.execute('PRAGMA user_version=2')
        upgraded=StateRepository(str(planner.FILE.resolve()),planner._read_legacy,planner.validate_state,planner.academic_projection,planner.migrate_state)
        self.assertEqual(upgraded.read(),before);self.assertEqual(upgraded.history(),history)
        job=planner.publication_jobs().claim();self.assertEqual(job.context,{})
