"""Publication workflow over job/board ports, with durable diagnostics and fencing."""
import threading
import xml.etree.ElementTree as ET

from . import planner_render,observability as obs
from .config import DAYS
from .publication_contracts import BoardPublication,PublicationJobs,RenderedSheet,LostOwnership


def prepare_sheets(snapshot):
    sheets,y=[],100
    for day in DAYS:
        svg=planner_render.sheet(snapshot,day=day)
        root=ET.fromstring(svg);width,height=int(root.attrib['width']),int(root.attrib['height'])
        sheets.append(RenderedSheet(svg=svg,x=200,y=y,width=width,height=height));y+=height+80
    return sheets


def process_once(jobs:PublicationJobs,board:BoardPublication,*,on_claim=None,check_active=None):
    job=jobs.claim()
    if job is None:return False
    phase=job.stage
    def check():
        if check_active:check_active(job)
    with obs.context(request_id=job.context.get('request_id'),job_id=job.id,
                     operation_id=job.id,revision=job.snapshot.get('revision'),phase=phase):
        try:
            if on_claim:on_claim(job)
            obs.event('publication_claimed')
            if job.stage=='submitting':
                raise ValueError('Сервер перезапущен во время создания доски: результат неизвестен. '
                                 'Предыдущая публикация сохранена. Запустите новую публикацию вручную.')
            check()
            phase='prepare';obs.bind(phase=phase)
            plan=job.plan if job.plan is not None else board.prepare(prepare_sheets(job.snapshot))
            receipt=job.receipt
            if receipt is None:
                check();jobs.prepared(job,plan)
                check();jobs.submitting(job)
                phase='submitting';obs.bind(phase=phase)
                check();receipt=board.create(plan)
                check();jobs.received(job,receipt)
            phase='verifying';obs.bind(phase=phase)
            check();verified=board.verify(plan,receipt)
            check();jobs.complete(job,verified)
            obs.event('publication_completed',phase='done')
        except LostOwnership:
            obs.event('publication_owner_lost',level=30)
        except Exception as exc:
            detail=obs.diagnostic(exc,phase)
            obs.event('publication_failed',level=40,**detail)
            try:
                check();jobs.fail(job,str(exc),diagnostic=detail)
            except LostOwnership:obs.event('publication_owner_lost',level=30)
            except Exception as persistence_error:
                failed=obs.diagnostic(persistence_error,'save_diagnostic');failed['error_id']=detail['error_id']
                obs.event('publication_diagnostic_save_failed',level=40,**failed)
                raise
    return True


class PublicationWorker:
    def __init__(self,jobs,board):
        self.jobs,self.board=jobs,board
        self.stop=threading.Event();self.lock=threading.Lock()
        self.active=None;self.fenced=False;self.healthy=True
        self.thread=threading.Thread(target=self.work,name='planner-publish',daemon=True)
        self.thread.start()

    def claimed(self,job):
        with self.lock:
            if self.fenced:
                self.jobs.release(job)
                raise LostOwnership()
            self.active=job

    def check_active(self,job):
        with self.lock:
            if self.fenced:raise LostOwnership()

    def work(self):
        while not self.stop.is_set():
            try:
                process_once(self.jobs,self.board,on_claim=self.claimed,check_active=self.check_active)
                self.healthy=True
            except Exception as exc:
                self.healthy=False
                obs.event('publication_worker_failed',level=40,**obs.diagnostic(exc,'worker'))
            finally:
                with self.lock:self.active=None
            self.stop.wait(1)

    def ready(self):
        return self.thread.is_alive() and self.healthy and not self.stop.is_set()

    def close(self,timeout):
        self.stop.set()  # No next claim; allow the current attempt to finish first.
        self.thread.join(timeout)
        if not self.thread.is_alive():
            obs.event('publication_worker_stopped',drained=True);return True
        with self.lock:
            self.fenced=True;job=self.active
        if job is not None:
            try:self.jobs.release(job)  # Keep the durable phase, revoke all later writes.
            except Exception as exc:
                detail=obs.diagnostic(exc,'shutdown');detail.update(job_id=job.id,revision=job.snapshot.get('revision'))
                obs.event('publication_shutdown_fence_failed',level=40,**detail)
                raise
        obs.event('publication_worker_stopped',level=30,drained=False,
                  job_id=job.id if job else None,revision=job.snapshot.get('revision') if job else None)
        return False


def start_worker(jobs:PublicationJobs,board:BoardPublication):return PublicationWorker(jobs,board)
