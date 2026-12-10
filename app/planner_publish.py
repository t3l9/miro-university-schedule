"""Publication workflow over job-store and board ports; no SQL or provider paths."""
import logging
import threading
import xml.etree.ElementTree as ET

from . import planner_render
from .config import DAYS
from .publication_contracts import BoardPublication, PublicationJobs, RenderedSheet, LostOwnership

log = logging.getLogger(__name__)


def prepare_sheets(snapshot):
    sheets, y = [], 100
    for day in DAYS:
        svg = planner_render.sheet(snapshot,day=day)
        root = ET.fromstring(svg)
        width,height = int(root.attrib['width']),int(root.attrib['height'])
        sheets.append(RenderedSheet(svg=svg,x=200,y=y,width=width,height=height))
        y += height + 80
    return sheets


def process_once(jobs: PublicationJobs, board: BoardPublication):
    job = jobs.claim()
    if job is None:
        return False
    try:
        if job.stage == 'submitting':
            raise ValueError('Сервер перезапущен во время создания доски: результат неизвестен. '
                             'Предыдущая публикация сохранена. Запустите новую публикацию вручную.')
        plan = job.plan if job.plan is not None else board.prepare(prepare_sheets(job.snapshot))
        receipt = job.receipt
        if receipt is None:
            jobs.prepared(job,plan)
            jobs.submitting(job)
            receipt = board.create(plan)
            jobs.received(job,receipt)
        verified = board.verify(plan,receipt)
        jobs.complete(job,verified)
    except LostOwnership:
        pass
    except Exception as exc:
        log.warning('Publication %s failed: %s',job.id,exc)
        try:
            jobs.fail(job,str(exc))
        except LostOwnership:
            pass
    return True


def start_worker(jobs: PublicationJobs, board: BoardPublication):
    stop = threading.Event()
    def work():
        while not stop.is_set():
            try:
                process_once(jobs,board)
            except Exception:
                log.exception('Publication worker failed; durable queue retained')
            stop.wait(1)
    thread = threading.Thread(target=work,name='planner-publish',daemon=True)
    thread.start()
    return stop,thread
