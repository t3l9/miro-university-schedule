"""SQLite state, immutable academic history, and cross-process operation gate."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import quote
from . import observability as obs

HISTORY_LIMIT = 100


def check_ready(source,validator):
    database=Path(str(Path(source).resolve())+'.sqlite3')
    # Never create a missing DB, migrate, commit or inspect external services.
    with closing(sqlite3.connect('file:'+quote(str(database))+'?mode=rw',uri=True,
                               timeout=.25,isolation_level=None)) as connection:
        if connection.execute('PRAGMA user_version').fetchone()[0]!=4:
            raise RuntimeError('Unexpected database schema')
        connection.execute('BEGIN IMMEDIATE')
        try:
            row=connection.execute('SELECT value FROM state WHERE id=1').fetchone()
            if row is None:raise RuntimeError('Missing state')
            state=json.loads(row[0])
            validator(state)
            connection.execute('SELECT context,diagnostic FROM publication_jobs LIMIT 0')
            connection.execute('SELECT revision FROM academic_history LIMIT 0')
            connection.execute('SELECT id,academic_year,term,state_json FROM schedule_periods LIMIT 0')
            connection.execute('SELECT id,period_id,name,snapshot FROM schedule_versions LIMIT 0')
            if 'settings' in state and not connection.execute('''SELECT 1 FROM schedule_workspace w
                JOIN schedule_periods p ON p.id=w.active_period_id WHERE w.id=1''').fetchone():
                raise RuntimeError('Active academic period is missing')
        finally:connection.rollback()


class StateRepository:
    def __init__(self, source, loader, validator, project, migrate):
        self.validator, self.project, self.migrate = validator, project, migrate
        self.source = Path(source)
        self.path = Path(str(self.source) + '.sqlite3')
        self.local = threading.local()
        self.mutex = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            try:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        connection.execute('PRAGMA journal_mode=WAL')
                        break
                    except sqlite3.OperationalError as exc:
                        if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                            raise
                        time.sleep(.05)
                connection.execute('BEGIN IMMEDIATE')
                version = connection.execute('PRAGMA user_version').fetchone()[0]
                if version not in (0,1,2,3,4):
                    raise RuntimeError('Неизвестная версия схемы SQLite; обновите сервис.')
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if version >= 1 and not {'state','publication_jobs','academic_history'} <= tables:
                    raise RuntimeError('Схема SQLite повреждена; автоматическое создание пустых таблиц запрещено.')
                connection.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL, previous TEXT)')
                connection.execute('''CREATE TABLE IF NOT EXISTS publication_jobs (
                    id TEXT PRIMARY KEY, stage TEXT NOT NULL, snapshot TEXT NOT NULL,
                    plan TEXT, result TEXT, owner TEXT, lease_until REAL NOT NULL DEFAULT 0,
                    error TEXT, created_at REAL NOT NULL)''')
                connection.execute('''CREATE TABLE IF NOT EXISTS academic_history (
                    revision INTEGER PRIMARY KEY, document TEXT NOT NULL,
                    created_at TEXT NOT NULL, reason TEXT NOT NULL, lesson_count INTEGER NOT NULL)''')
                columns={row[1] for row in connection.execute('PRAGMA table_info(publication_jobs)')}
                for name in ('context','diagnostic'):
                    if name not in columns:
                        if version>=3:raise RuntimeError('Схема заданий повреждена')
                        connection.execute(f'ALTER TABLE publication_jobs ADD COLUMN {name} TEXT')
                row = connection.execute('SELECT value,previous FROM state WHERE id=1').fetchone()
                if row is None and 'state' in tables:
                    raise RuntimeError('Строка состояния отсутствует; повторный импорт или сброс запрещен.')
                try:
                    value = json.loads(row['value']) if row else loader(self.source)
                except (ValueError,TypeError) as exc:
                    raise RuntimeError('Повреждено состояние; автоматический сброс запрещен.') from exc
                current = self._checked(value,migrate=True)
                if row:
                    connection.execute('UPDATE state SET value=? WHERE id=1',(json.dumps(current,ensure_ascii=False),))
                else:
                    connection.execute('INSERT INTO state(id,value) VALUES(1,?)',(json.dumps(current,ensure_ascii=False),))
                if row and row['previous'] is not None:
                    previous = self._checked(json.loads(row['previous']),migrate=True)
                    connection.execute('UPDATE state SET previous=? WHERE id=1',(json.dumps(self._clean_previous(previous),ensure_ascii=False),))
                    if previous['revision'] < current['revision']:
                        self._record(connection,previous,'previous-at-migration')
                    elif version == 0:
                        connection.execute('UPDATE state SET previous=NULL WHERE id=1')
                if version < 2:
                    for historical in connection.execute('SELECT revision,document FROM academic_history').fetchall():
                        document=json.loads(historical['document'])
                        candidate={**document,'publication':None} if 'settings' in document else document
                        upgraded=self._checked(candidate,migrate=True)
                        connection.execute('UPDATE academic_history SET document=? WHERE revision=?',
                            (json.dumps(self.project(upgraded),ensure_ascii=False),historical['revision']))
                self._record(connection,current,'migration' if version == 0 else 'initial')
                if version>=4 and not {'schedule_periods','schedule_workspace','schedule_versions'} <= tables:
                    raise RuntimeError('Схема учебных периодов повреждена; данные не сброшены.')
                connection.execute('''CREATE TABLE IF NOT EXISTS schedule_periods (
                    id TEXT PRIMARY KEY, academic_year TEXT NOT NULL, term TEXT NOT NULL CHECK(term IN ('autumn','spring')),
                    state_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(academic_year,term))''')
                connection.execute('''CREATE TABLE IF NOT EXISTS schedule_workspace (
                    id INTEGER PRIMARY KEY CHECK(id=1), active_period_id TEXT NOT NULL)''')
                connection.execute('''CREATE TABLE IF NOT EXISTS schedule_versions (
                    id TEXT PRIMARY KEY, period_id TEXT NOT NULL, name TEXT NOT NULL,
                    snapshot TEXT NOT NULL, created_at TEXT NOT NULL, revision INTEGER NOT NULL,
                    UNIQUE(period_id,name))''')
                if 'settings' in current and not connection.execute('SELECT 1 FROM schedule_workspace').fetchone():
                    if version>=4:
                        raise RuntimeError('Указатель активного периода отсутствует; данные не сброшены.')
                    import uuid
                    identifier=uuid.uuid4().hex
                    term='spring' if 'вес' in current['settings']['title'].casefold() else 'autumn'
                    connection.execute('INSERT INTO schedule_periods VALUES(?,?,?,?,?)',
                        (identifier,current['settings']['academic_year'],term,json.dumps(current,ensure_ascii=False),datetime.now(timezone.utc).isoformat()))
                    connection.execute('INSERT INTO schedule_workspace VALUES(1,?)',(identifier,))
                if 'settings' in current and not connection.execute('''SELECT 1 FROM schedule_workspace w
                    JOIN schedule_periods p ON p.id=w.active_period_id WHERE w.id=1''').fetchone():
                    raise RuntimeError('Активный учебный период поврежден; данные не сброшены.')
                connection.execute('PRAGMA user_version=4')
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.execute('PRAGMA synchronous=FULL')
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def transaction(self):
        if getattr(self.local,'connection',None) is not None:
            yield self.local.connection
            return
        connection = self.connect()
        try:
            connection.execute('BEGIN IMMEDIATE')
            self.local.connection = connection
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            self.local.connection = None
            connection.close()

    def _checked(self, state, migrate=False):
        try:
            if not isinstance(state,dict):
                raise ValueError('Состояние должно быть объектом')
            if migrate:
                state = self.migrate(state)
            self.validator(state)
            return state
        except (ValueError,KeyError,TypeError) as exc:
            raise RuntimeError('Некорректная схема хранилища. Данные не сброшены; используйте проверенную копию или историю.') from exc

    def read(self, previous=False):
        connection = getattr(self.local,'connection',None)
        own = connection is None
        if own:
            connection = self.connect()
        try:
            row = connection.execute('SELECT previous,value FROM state WHERE id=1').fetchone()
            if row is None:
                raise RuntimeError('В БД отсутствует состояние; автоматический сброс запрещен.')
            raw = row['previous' if previous else 'value']
            if raw is None:
                return None
            try:
                return self._checked(json.loads(raw))
            except ValueError as exc:
                raise RuntimeError('Поврежден JSON в SQLite; автоматический сброс запрещен.') from exc
        finally:
            if own:
                connection.close()

    def _record(self, connection, state, reason):
        document = self.project(state)
        connection.execute('''INSERT OR IGNORE INTO academic_history
            (revision,document,created_at,reason,lesson_count) VALUES(?,?,?,?,?)''',
            (state['revision'],json.dumps(document,ensure_ascii=False),
             state.get('updated_at') or datetime.now(timezone.utc).isoformat(),reason,len(state['lessons'])))
        connection.execute('DELETE FROM academic_history WHERE revision NOT IN (SELECT revision FROM academic_history ORDER BY revision DESC LIMIT ?)',(HISTORY_LIMIT,))

    def _clean_previous(self, state):
        previous = self.project(state)
        if 'settings' in previous:
            previous['publication'] = None
        return previous

    def write(self, state, *, academic=False, reason='change'):
        self._checked(state)
        encoded = json.dumps(state,ensure_ascii=False)
        with self.transaction() as connection:
            current = self.read()
            if academic:
                if state['revision'] != current['revision'] + 1:
                    raise ValueError('Учебная ревизия должна увеличиваться на единицу')
                self._record(connection,state,reason)
                connection.execute('UPDATE state SET previous=?,value=? WHERE id=1',
                                   (json.dumps(self._clean_previous(current),ensure_ascii=False),encoded))
            else:
                if self.project(state) != self.project(current):
                    raise ValueError('Учебные данные нельзя изменять технической записью')
                connection.execute('UPDATE state SET value=? WHERE id=1',(encoded,))
            if 'settings' in state:
                self._sync_period(connection,state,encoded)

    def _sync_period(self,connection,state,encoded):
        active=connection.execute('SELECT active_period_id FROM schedule_workspace WHERE id=1').fetchone()
        if active is None:
            raise RuntimeError('Активный учебный период отсутствует')
        collision=connection.execute('''SELECT id FROM schedule_periods WHERE academic_year=? AND
            term=(SELECT term FROM schedule_periods WHERE id=?) AND id<>?''',
            (state['settings']['academic_year'],active[0],active[0])).fetchone()
        if collision:
            raise ValueError('Этот учебный период уже существует. Переключитесь на него в выборе периода.')
        changed=connection.execute('UPDATE schedule_periods SET academic_year=?,state_json=? WHERE id=?',
            (state['settings']['academic_year'],encoded,active[0])).rowcount
        if changed!=1:raise RuntimeError('Активный учебный период не найден')

    def history(self):
        with closing(self.connect()) as connection:
            return [dict(row) for row in connection.execute('SELECT revision,created_at,reason,lesson_count FROM academic_history ORDER BY revision DESC')]

    def historical(self, revision):
        connection = getattr(self.local,'connection',None)
        own = connection is None
        if own:
            connection = self.connect()
        try:
            row = connection.execute('SELECT document FROM academic_history WHERE revision=?',(revision,)).fetchone()
            if row is None:
                raise LookupError('Учебная ревизия не найдена в истории')
            try:
                document = json.loads(row['document'])
                self._checked({**document,'publication':None} if 'settings' in document else document)
                if document['revision'] != revision:
                    raise ValueError('Ревизия снимка не совпадает с ключом истории')
                return document
            except (ValueError,TypeError) as exc:
                raise RuntimeError('Поврежден снимок истории; восстановление отменено.') from exc
        finally:
            if own:
                connection.close()

    @contextmanager
    def operation(self):
        with self.mutex:
            if getattr(self.local,'operation',False):
                yield
                return
            gate = sqlite3.connect(str(self.path)+'.operations',timeout=300,isolation_level=None)
            try:
                gate.execute('BEGIN IMMEDIATE')
                self.local.operation = True
                yield
            finally:
                self.local.operation = False
                gate.rollback()
                gate.close()


@lru_cache(maxsize=128)
def repository(source, loader, validator, project, migrate):
    return StateRepository(source,loader,validator,project,migrate)


class PublicationRepository:
    """Durable job transitions and publication-pointer switch in the same DB.

    Call enqueue inside the schedule service's revision-checked transaction.
    SQL, JSON persistence, lease renewal and owner fencing stay in this module.
    """
    LEASE_SECONDS = 120

    def __init__(self, state_repository):
        self._state_store = state_repository

    def enqueue(self, state, snapshot, *, total):
        import uuid
        job_id = uuid.uuid4().hex
        with self._state_store.transaction() as connection:
            context={'request_id':obs.current().get('request_id')}
            connection.execute('INSERT INTO publication_jobs(id,stage,snapshot,created_at,context) VALUES(?,?,?,?,?)',
                (job_id,'queued',json.dumps(snapshot,ensure_ascii=False),time.time(),json.dumps(context)))
            obs.bind(job_id=job_id,revision=state['revision'])
            obs.event('publication_queued',phase='queued')
            state['publication'] = {**(state.get('publication') or {}),'job_id':job_id,
                'status':'running','phase':'queued','completed':0,'total':total,
                'error':None,'error_id':None,'target_revision':state['revision']}
            self._state_store.write(state)
            return dict(state['publication'])

    def claim(self):
        import uuid
        from .publication_contracts import PublicationJob
        now = time.time()
        with self._state_store.transaction() as connection:
            row = connection.execute("SELECT * FROM publication_jobs WHERE stage NOT IN ('done','error') AND lease_until<=? ORDER BY created_at LIMIT 1",(now,)).fetchone()
            if row is None:
                return None
            owner = uuid.uuid4().hex
            connection.execute('UPDATE publication_jobs SET owner=?,lease_until=? WHERE id=?',
                               (owner,now+self.LEASE_SECONDS,row['id']))
            context={};snapshot={}
            try:
                context = json.loads(row['context']) if row['context'] is not None else {}
                snapshot = json.loads(row['snapshot'])
                plan = json.loads(row['plan']) if row['plan'] is not None else None
                receipt = json.loads(row['result']) if row['result'] is not None else None
                if not isinstance(context,dict) or not isinstance(snapshot,dict) or type(snapshot.get('revision')) is not int or snapshot['revision']<0 or (context.get('request_id') is not None and not isinstance(context['request_id'],str)) or any(value is not None and not isinstance(value,dict) for value in (plan,receipt)):
                    raise ValueError('Job records must be JSON objects')
            except (ValueError,TypeError) as exc:
                detail=obs.diagnostic(exc,'claim')
                detail.update(job_id=row['id'],revision=snapshot.get('revision') if isinstance(snapshot,dict) and type(snapshot.get('revision')) is int else None,
                    request_id=context.get('request_id') if isinstance(context,dict) and isinstance(context.get('request_id'),str) else None)
                obs.event('publication_corrupt',level=40,**detail)
                error = 'Повреждено сохраненное задание публикации; внешняя запись не выполнялась.'
                connection.execute("UPDATE publication_jobs SET stage='error',error=?,diagnostic=?,lease_until=0 WHERE id=?",(error,json.dumps(detail),row['id']))
                state = self._state_store.read()
                if (state.get('publication') or {}).get('job_id') == row['id']:
                    state['publication'].update(status='error',phase='error',error=error,error_id=detail['error_id'])
                    self._state_store.write(state)
                return None
            return PublicationJob(id=row['id'],owner=owner,stage=row['stage'],
                snapshot=snapshot,plan=plan,receipt=receipt,context=context)

    def _transition(self, job, stage, *, plan=None, receipt=None, error=None, board=None, diagnostic=None):
        from .publication_contracts import LostOwnership
        with self._state_store.transaction() as connection:
            changed = connection.execute('''UPDATE publication_jobs SET stage=?,plan=COALESCE(?,plan),
                result=COALESCE(?,result),error=?,diagnostic=COALESCE(?,diagnostic),lease_until=?
                WHERE id=? AND owner=? AND lease_until>?''',
                (stage,json.dumps(plan) if plan is not None else None,
                 json.dumps(receipt) if receipt is not None else None,error,json.dumps(diagnostic) if diagnostic else None,
                 0 if stage in ('done','error') else time.time()+self.LEASE_SECONDS,
                 job.id,job.owner,time.time())).rowcount
            if not changed:
                raise LostOwnership()
            state = self._state_store.read()
            pub = state.get('publication') or {}
            if pub.get('job_id') != job.id:
                raise LostOwnership()
            pub.update(phase=stage,error=error)
            if stage == 'error':
                pub['status'] = 'error'
                pub['error_id'] = diagnostic['error_id'] if diagnostic else None
            if board is not None:
                pub.update(status='done',board_id=board.board_id,board_url=board.url,
                    image_ids=list(board.image_ids),completed=len(board.image_ids),total=len(board.image_ids),
                    published_layout=job.snapshot.get('layout_version'),
                    published_revision=job.snapshot['revision'],
                    published_at=datetime.now(timezone.utc).isoformat(),
                    access_key=board.access_key)
            state['publication'] = pub
            self._state_store.write(state)
            obs.event('publication_transition',phase=stage)

    def prepared(self, job, plan):
        self._transition(job,'prepared',plan=plan)

    def submitting(self, job):
        self._transition(job,'submitting')

    def received(self, job, receipt):
        self._transition(job,'verifying',receipt=receipt)

    def complete(self, job, board):
        self._transition(job,'done',board=board)

    def fail(self, job, error, *, diagnostic=None):
        self._transition(job,'error',error=error,diagnostic=diagnostic)

    def release(self,job):
        # Fence an unfinished owner; preserve its phase/plan/receipt for recovery.
        with self._state_store.transaction() as connection:
            connection.execute("UPDATE publication_jobs SET owner=NULL,lease_until=0 WHERE id=? AND owner=? AND stage NOT IN ('done','error')",(job.id,job.owner))

    def status(self):
        with closing(self._state_store.connect()) as connection:
            row=connection.execute("SELECT json_extract(value,'$.publication') FROM state WHERE id=1").fetchone()
            if row is None:raise RuntimeError('Missing state')
            return json.loads(row[0]) if row[0] is not None else None

    def diagnostic(self,job_id):
        with closing(self._state_store.connect()) as connection:
            row=connection.execute("SELECT id,stage,context,diagnostic,CASE WHEN json_valid(snapshot) THEN CASE WHEN json_type(snapshot,'$.revision')='integer' THEN json_extract(snapshot,'$.revision') ELSE NULL END ELSE NULL END AS revision FROM publication_jobs WHERE id=?",(job_id,)).fetchone()
            if row is None:raise LookupError('Задание публикации не найдено')
            try:context=json.loads(row['context']) if row['context'] else {}
            except (ValueError,TypeError):context={}
            if not isinstance(context,dict):context={}
            return {'job_id':row['id'],'stage':row['stage'],'revision':row['revision'],
                'request_id':context.get('request_id') if isinstance(context.get('request_id'),str) else None,'diagnostic':json.loads(row['diagnostic']) if row['diagnostic'] else None}
