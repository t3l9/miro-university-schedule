"""Academic period operations. All pointer, snapshot, and revision writes are atomic."""
from copy import deepcopy
from typing import Literal
import uuid
from pydantic import Field, model_validator
from .svg_text import ExportTextModel
from .period_repository import PeriodRepository
from . import planner


class NewPeriod(ExportTextModel):
    academic_year: str = Field(pattern=r'^20\d{2}/\d{2}$')
    term: Literal['autumn', 'spring']
    mode: Literal['empty', 'copy'] = 'empty'

    @model_validator(mode='after')
    def consecutive_year(self):
        if int(self.academic_year[5:]) != (int(self.academic_year[:4]) + 1) % 100:
            raise ValueError('Учебный год должен содержать соседние годы, например 2027/28.')
        return self


class NewVersion(ExportTextModel):
    name: str = Field(min_length=1, max_length=30)


def repository():
    return PeriodRepository(planner.repo())


def _idle(state):
    if (state.get('publication') or {}).get('status') == 'running':
        raise planner.ConflictError('Дождитесь завершения публикации на доску.')


def create_period(body, expected):
    with planner.transaction():
        current = planner.load()
        planner._check_revision(current, expected)
        _idle(current)
        candidate = deepcopy(current)
        candidate['settings'].update(academic_year=body.academic_year, version='1',
            title='Расписание занятий на ' + ('осенний' if body.term == 'autumn' else 'весенний') + ' семестр')
        candidate.update(publication=None, lessons=candidate['lessons'] if body.mode == 'copy' else {})
        planner.validate_restorable(candidate)
        repository().add_period(body.academic_year, body.term, candidate)
        planner._commit(candidate, 'period:create')
        return planner.view()


def activate_period(identifier, expected):
    with planner.transaction():
        current = planner.load()
        planner._check_revision(current, expected)
        _idle(current)
        archive = repository().get_period(identifier)
        if repository().workspace()['active_period_id'] == identifier:
            return planner.view()
        planner.validate_restorable(archive)
        candidate = deepcopy(archive)
        candidate['revision'] = current['revision']
        publication = candidate.get('publication')
        if publication and publication.get('published_revision') == archive['revision']:
            # The exact published content is being reactivated unchanged.
            publication['published_revision'] = current['revision'] + 1
        repository().activate(identifier)
        planner._commit(candidate, 'period:activate')
        return planner.view()


def save_version(body, expected):
    with planner.transaction():
        state = planner.load()
        planner._check_revision(state, expected)
        state['settings']['version'] = body.name
        planner._commit(state, 'version:save')
        repository().add_version(body.name, planner.academic_projection(state))
        return planner.view()


def restore_version(identifier, expected):
    with planner.transaction():
        state = planner.load()
        planner._check_revision(state, expected)
        _idle(state)
        snapshot = repository().get_version(identifier)
        planner.validate_state({**snapshot, 'publication': None})
        candidate = {**state, 'settings': deepcopy(snapshot['settings']), 'lessons': deepcopy(snapshot['lessons'])}
        planner.validate_restorable(candidate)
        # Keep the draft recoverable as a named snapshot before replacing it.
        repository().add_version('Автокопия · ' + uuid.uuid4().hex[:12], planner.academic_projection(state))
        planner._commit(candidate, 'version:restore')
        return planner.view()


def delete_version(identifier, expected):
    with planner.transaction():
        state = planner.load()
        planner._check_revision(state, expected)
        _idle(state)
        deleted_name = repository().delete_version(identifier)
        if state['settings']['version'] == deleted_name:
            remaining = [v for v in repository().workspace()['versions'] if not v['name'].startswith('Автокопия')]
            state['settings']['version'] = remaining[0]['name'] if remaining else '1'
        planner._commit(state, 'version:delete')
        return planner.view()
