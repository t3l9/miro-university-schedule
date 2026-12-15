"""Period archives and immutable named versions inside the schedule transaction."""
import json
from datetime import datetime, timezone
import uuid


class PeriodRepository:
    def __init__(self, state_store):
        self.store = state_store

    def active_id(self, connection):
        row = connection.execute('SELECT active_period_id FROM schedule_workspace WHERE id=1').fetchone()
        if row is None:
            raise RuntimeError('Активный учебный период отсутствует')
        return row[0]

    def workspace(self):
        with self.store.transaction() as connection:
            active = self.active_id(connection)
            periods = [dict(row) for row in connection.execute('''SELECT id,academic_year,term,
                json_extract(state_json,'$.revision') AS revision,
                (SELECT count(*) FROM json_each(state_json,'$.lessons')) AS lesson_count
                FROM schedule_periods ORDER BY academic_year DESC,term ASC''')]
            if not any(row['id'] == active for row in periods):
                raise RuntimeError('Активный учебный период не найден')
            versions = [dict(row) for row in connection.execute('''SELECT id,name,revision,created_at,
                (SELECT count(*) FROM json_each(snapshot,'$.lessons')) AS lesson_count
                FROM schedule_versions WHERE period_id=? ORDER BY created_at DESC,id''', (active,))]
            return {'active_period_id': active, 'periods': periods, 'versions': versions}

    def add_period(self, academic_year, term, state):
        with self.store.transaction() as connection:
            if connection.execute('SELECT 1 FROM schedule_periods WHERE academic_year=? AND term=?', (academic_year, term)).fetchone():
                raise ValueError('Этот учебный период уже есть. Выберите его в списке.')
            identifier = uuid.uuid4().hex
            connection.execute('INSERT INTO schedule_periods VALUES(?,?,?,?,?)', (
                identifier, academic_year, term, json.dumps(state, ensure_ascii=False), datetime.now(timezone.utc).isoformat()))
            self.activate(identifier)
            return identifier

    def get_period(self, identifier):
        with self.store.transaction() as connection:
            row = connection.execute('SELECT state_json FROM schedule_periods WHERE id=?', (identifier,)).fetchone()
            if row is None:
                raise LookupError('Учебный период не найден')
            state = json.loads(row[0])
            self.store._checked(state)
            return state

    def activate(self, identifier):
        with self.store.transaction() as connection:
            if not connection.execute('SELECT 1 FROM schedule_periods WHERE id=?', (identifier,)).fetchone():
                raise LookupError('Учебный период не найден')
            connection.execute('UPDATE schedule_workspace SET active_period_id=? WHERE id=1', (identifier,))

    def add_version(self, name, snapshot):
        with self.store.transaction() as connection:
            period_id = self.active_id(connection)
            if connection.execute('SELECT 1 FROM schedule_versions WHERE period_id=? AND name=?', (period_id, name)).fetchone():
                raise ValueError('Версия с таким названием уже сохранена.')
            identifier = uuid.uuid4().hex
            connection.execute('INSERT INTO schedule_versions VALUES(?,?,?,?,?,?)', (
                identifier, period_id, name, json.dumps(snapshot, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), snapshot['revision']))
            return identifier

    def get_version(self, identifier):
        with self.store.transaction() as connection:
            row = connection.execute('SELECT snapshot FROM schedule_versions WHERE id=? AND period_id=?',
                                     (identifier, self.active_id(connection))).fetchone()
            if row is None:
                raise LookupError('Версия этого учебного периода не найдена')
            return json.loads(row[0])

    def delete_version(self, identifier):
        with self.store.transaction() as connection:
            period_id = self.active_id(connection)
            row = connection.execute('SELECT name FROM schedule_versions WHERE id=? AND period_id=?',
                                     (identifier, period_id)).fetchone()
            if row is None:
                raise LookupError('Версия этого учебного периода не найдена')
            connection.execute('DELETE FROM schedule_versions WHERE id=? AND period_id=?', (identifier, period_id))
            return row[0]
