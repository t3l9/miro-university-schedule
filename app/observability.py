"""Request/job correlation and JSON logs without request bodies or local variables."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime,timezone
import json
import logging
from pathlib import Path
import re
import time
import traceback
import uuid

_context=ContextVar('operation_context',default=None)
logger=logging.getLogger('schedule')


def current():return dict(_context.get() or {})


def bind(**values):
    # AnyIO copies the context to sync workers; this request-owned dict is shared.
    context=_context.get()
    if context is not None:context.update(values)


@contextmanager
def context(**values):
    token=_context.set(dict(values))
    try:yield
    finally:_context.reset(token)


def frames(exc):
    return [{'file':Path(frame.filename).name,'function':frame.name,'line':frame.lineno}
            for frame in traceback.extract_tb(exc.__traceback__)[-25:]]


def diagnostic(exc,phase):
    causes=[];cause=exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    while cause is not None and len(causes)<5:
        causes.append({'error_type':type(cause).__module__+'.'+type(cause).__qualname__,'frames':frames(cause)})
        cause=cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
    return {**{key:current().get(key) for key in ('request_id','job_id','revision')},
        'error_id':uuid.uuid4().hex,'occurred_at':datetime.now(timezone.utc).isoformat(),
        'phase':phase,'error_type':type(exc).__module__+'.'+type(exc).__qualname__,'frames':frames(exc),'causes':causes}


def event(name,*,level=logging.INFO,**values):
    logger.log(level,name,extra={'fields':{**current(),**values}})


class JsonFormatter(logging.Formatter):
    def format(self,record):
        value={'time':datetime.fromtimestamp(record.created,timezone.utc).isoformat(),
               'level':record.levelname,'event':record.getMessage(),**getattr(record,'fields',{})}
        if record.exc_info and record.exc_info[1]:
            exc=record.exc_info[1]
            value.update(error_type=type(exc).__module__+'.'+type(exc).__qualname__,frames=frames(exc))
        return json.dumps(value,ensure_ascii=False,default=str)


def configure_logging():
    if not any(getattr(handler,'schedule_json',False) for handler in logger.handlers):
        handler=logging.StreamHandler();handler.schedule_json=True;handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate=False


class RequestLogMiddleware:
    def __init__(self,app):self.app=app

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        supplied=dict(scope.get('headers',())).get(b'x-request-id',b'').decode('latin1')
        request_id=supplied if re.fullmatch(r'[A-Za-z0-9._-]{1,64}',supplied) else uuid.uuid4().hex
        started=time.perf_counter();status=500;sent=False
        with context(request_id=request_id,method=scope['method']):
            async def response(message):
                nonlocal status,sent
                if message['type']=='http.response.start':
                    status=message['status'];sent=True
                    headers=[(key,value) for key,value in message.get('headers',[]) if key.lower() not in (b'x-request-id',b'cache-control')]
                    headers.append((b'x-request-id',request_id.encode()))
                    # No academic-revision-only HTTP caching of mutable publication state.
                    policy=b'no-store' if scope['path'].startswith('/api/') else next((v for k,v in message.get('headers',[]) if k.lower()==b'cache-control'),b'no-cache')
                    headers.append((b'cache-control',policy));message={**message,'headers':headers}
                await send(message)
            try:
                await self.app(scope,receive,response)
            except Exception as exc:
                details=diagnostic(exc,'request')
                event('request_failed',level=logging.ERROR,**details)
                if sent:raise
                from starlette.responses import JSONResponse
                await JSONResponse({'error':'Внутренняя ошибка сервиса','request_id':request_id,'error_id':details['error_id']},status_code=500)(scope,receive,response)
            finally:
                event('request_finished',route=getattr(scope.get('route'),'path','unmatched'),
                      status=status,duration_ms=round((time.perf_counter()-started)*1000,3))
