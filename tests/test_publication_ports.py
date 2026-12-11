"""Publication use case with substitutable ports, no SQLite or HTTP allowed."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from app import planner, planner_publish
from app.publication_contracts import PublicationJob, PublishedBoard, LostOwnership


class MemoryJobs:
    def __init__(self, job):
        self.job = job
        self.events = []
        self.board = None
        self.error = None

    def claim(self):
        job,self.job = self.job,None
        return job

    def prepared(self, job, plan): self.events.append(('prepared',plan))
    def submitting(self, job): self.events.append(('submitting',))
    def received(self, job, receipt): self.events.append(('received',receipt))
    def complete(self, job, board):
        self.events.append(('complete',))
        self.board = board
    def fail(self, job, error, *, diagnostic=None):
        self.events.append(('failed',))
        self.error = error


class MemoryBoard:
    def __init__(self):
        self.calls = []

    def prepare(self, sheets):
        self.calls.append('prepare')
        assert len(sheets) == 1
        return {'artifact_names':[sheet.svg for sheet in sheets]}

    def create(self, plan):
        self.calls.append('create')
        return {'memory_receipt':'version-1'}

    def verify(self, plan, receipt):
        self.calls.append('verify')
        assert 'artifact_names' in plan and receipt == {'memory_receipt':'version-1'}
        return PublishedBoard('version-1','memory://version-1',tuple(f'day-{i}' for i in range(6)))


class PublicationPortTests(TestCase):
    def job(self, **changes):
        job = PublicationJob('job','owner','queued',
            {'revision':7,'settings':planner.preset(),'lessons':{}},None,None)
        return replace(job,**changes)

    def without_infrastructure(self, jobs, board):
        with patch('sqlite3.connect',side_effect=AssertionError('SQLite must stay behind the port')), \
             patch('requests.Session.request',side_effect=AssertionError('HTTP must stay behind the port')):
            return planner_publish.process_once(jobs,board)

    def test_complete_workflow_accepts_non_cnvs_plan_and_receipt(self):
        jobs,board = MemoryJobs(self.job()),MemoryBoard()
        self.assertTrue(self.without_infrastructure(jobs,board))
        self.assertEqual(board.calls,['prepare','create','verify'])
        self.assertEqual([event[0] for event in jobs.events],['prepared','submitting','received','complete'])
        self.assertEqual(jobs.board.url,'memory://version-1')
        self.assertIsNone(jobs.error)

    def test_saved_verification_does_not_render_or_recreate(self):
        jobs = MemoryJobs(self.job(stage='verifying',plan={'artifact_names':['persisted']},
                                  receipt={'memory_receipt':'version-1'}))
        board = MemoryBoard()
        with patch.object(planner_publish,'prepare_sheets',side_effect=AssertionError('must reuse saved plan')):
            self.assertTrue(self.without_infrastructure(jobs,board))
        self.assertEqual(board.calls,['verify'])
        self.assertEqual(jobs.board.board_id,'version-1')

    def test_uncertain_creation_never_reaches_board_adapter(self):
        jobs,board = MemoryJobs(self.job(stage='submitting')),MemoryBoard()
        self.without_infrastructure(jobs,board)
        self.assertEqual(board.calls,[])
        self.assertIn('результат неизвестен',jobs.error)
        self.assertIsNone(jobs.board)

    def test_ownership_loss_never_promotes_or_records_another_failure(self):
        jobs,board = MemoryJobs(self.job()),MemoryBoard()
        with patch.object(jobs,'received',side_effect=LostOwnership):
            self.without_infrastructure(jobs,board)
        self.assertEqual(board.calls,['prepare','create'])
        self.assertIsNone(jobs.board)
        self.assertIsNone(jobs.error)
