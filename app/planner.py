"""Семестровый редактор: группы, учебные недели, черновик и конфликты ресурсов."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

from .config import BASE_DIR, DAYS
from .repository import repository
from . import observability as obs
from . import planner_notation
from .svg_text import ExportTextModel
from . import resources as resource_identity

FILE = Path(os.getenv('PLANNER_STORAGE_FILE', str(BASE_DIR / 'planner-storage.json')))

# The canonical UTF-8 export is the shared budget for every draft mutation.
MAX_LESSONS = 1000
MAX_LESSONS_PER_CELL = 2
MAX_DOCUMENT_BYTES = 2_000_000
Subgroup = Literal['', '1', '2', '3', '4', '5', '6', '7', '8',
                   '1*', '2*', '3*', '4*', '5*', '6*', '7*', '8*']
CHOICE_FIELDS = ('subgroup', 'lesson_type', 'department', 'format')


class ConflictError(ValueError):
    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


class Group(ExportTextModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1, max_length=80)
    course: str = Field(min_length=1, max_length=80)


class Settings(ExportTextModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    title: str = Field(default='Расписание занятий на осенний семестр', min_length=1, max_length=200)
    academic_year: str = Field(default='2026/27', min_length=1, max_length=30)
    version: str = Field(default='1', min_length=1, max_length=30)
    weeks_count: int = Field(default=16, ge=1, le=30)
    groups: list[Group] = Field(min_length=1, max_length=30)
    slots_count: int = Field(default=7, ge=1, le=12)
    resources: resource_identity.ResourceCatalog = Field(default_factory=resource_identity.ResourceCatalog)
    templates: list[resource_identity.LessonTemplate] = Field(default_factory=list, max_length=1000)
    slot_times: list[str] = Field(default_factory=lambda: [''] * 7, max_length=12)

    @model_validator(mode='after')
    def unique_groups(self):
        if len({g.id for g in self.groups}) != len(self.groups):
            raise ValueError('ID групп должны быть уникальными')
        if len({g.name.casefold() for g in self.groups}) != len(self.groups):
            raise ValueError('Названия групп должны быть уникальными')
        if len({t.id for t in self.templates}) != len(self.templates):
            raise ValueError('ID шаблонов занятий должны быть уникальными')
        if len(self.slot_times) != self.slots_count:
            raise ValueError('Укажите время (или пустую строку) для каждой пары')
        for value in self.slot_times:
            if value and not re.fullmatch(r'\d{2}:\d{2}-\d{2}:\d{2}', value):
                raise ValueError('Время пары: ЧЧ:ММ-ЧЧ:ММ')
            if value:
                start, end = value.split('-')
                if any(int(t[:2]) > 23 or int(t[3:]) > 59 for t in (start, end)) or start >= end:
                    raise ValueError('Некорректное время пары')
        previous_end = None
        for value in self.slot_times:
            if value:
                start, end = value.split('-')
                if previous_end and start < previous_end:
                    raise ValueError('Время пар должно идти по порядку и не пересекаться')
                previous_end = end
        return self


class LessonDraft(ExportTextModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    subject: str = Field(min_length=1, max_length=300)
    day: str
    slot: int = Field(ge=1, le=12)
    duration: int = Field(default=1, ge=1, le=12)
    groups: list[str] = Field(min_length=1, max_length=30)
    weeks: list[int] = Field(min_length=1, max_length=30)
    subgroup: Subgroup = ''
    lesson_type: Literal['лекция', 'практика', 'лабораторная', 'семинар', 'блок'] = 'лекция'
    department: Literal['vm', 'vega', 'other'] = 'vm'
    teacher_id: str | None = Field(default=None,min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    room_id: str | None = Field(default=None,min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    teacher: str = Field(default='', max_length=200)
    room: str = Field(default='', max_length=100)
    format: Literal['очно', 'дистанционно', 'гибрид'] = 'очно'
    changed: bool = False
    notes: str = Field(default='', max_length=1000)

    @model_validator(mode='after')
    def normalize(self):
        if self.day not in DAYS:
            raise ValueError('Неизвестный день недели')
        if any(w < 1 or w > 30 for w in self.weeks):
            raise ValueError('Недели должны быть в диапазоне от 1 до 30')
        self.groups = list(dict.fromkeys(self.groups))
        self.weeks = sorted(set(self.weeks))
        return self


class ImportDocument(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: Literal[1,2] = 2
    settings: Settings
    lessons: list[LessonDraft] = Field(max_length=MAX_LESSONS)


def preset():
    groups = []
    courses = [
        ('1 курс', ['КМБО-21-26', 'КМБО-22-26', 'КМБО-23-26', 'КМБО-24-26']),
        ('2 курс', ['КМБО-21-25', 'КМБО-22-25', 'КМБО-23-25']),
        ('3 курс', ['КМБО-21-24', 'КМБО-22-24', 'КМБО-23-24', 'КМБО-24-24']),
        ('4 курс', ['КМБО-02-23', 'КМБО-05-23']),
        ('Магистратура · 1 курс', ['КММО-11-26', 'КММО-12-26']),
        ('Магистратура · 2 курс', ['КММО-11-25', 'КММО-12-25']),
    ]
    for course, names in courses:
        for name in names:
            groups.append({'id': 'g' + str(len(groups) + 1), 'name': name, 'course': course})
    return Settings(groups=groups).model_dump()


def _empty():
    return {'schema_version': 2, 'revision': 0, 'settings': preset(), 'lessons': {},
            'publication': None, 'updated_at': None}


def _read_legacy(path):
    if not path.exists():
        return _empty()
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(state,dict) or state.get('schema_version') not in (1,2) or not isinstance(state['lessons'], dict):
            raise ValueError('Неизвестная схема черновика')
        if (state.get('publication') or {}).get('status') == 'running':
            state['publication'].update(status='error', phase='legacy-interrupted',
                error='Публикация старого формата прервана. Запустите новую публикацию.')
        return state
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise RuntimeError('Не удалось прочитать исходный черновик; миграция отменена.') from exc


def repo():
    return repository(str(FILE.resolve()), _read_legacy, validate_state, academic_projection, migrate_state)


def transaction():
    return repo().transaction()


def load():
    state=repo().read()
    obs.bind(revision=state['revision'])
    return state


def save(state, *, academic=False, reason='change'):
    repo().write(state, academic=academic, reason=reason)


def _check_revision(state, expected):
    if expected is not None and state['revision'] != expected:
        raise ConflictError('Черновик изменился в другой вкладке. Обновите таблицу перед сохранением.')


def _document(state):
    settings = deepcopy(state['settings'])
    if not settings.get('templates'):
        settings.pop('templates', None)
    return {'schema_version': 2, 'settings': settings,
            'lessons': [{k: v for k, v in lesson.items() if k != 'id'}
                        for lesson in state['lessons'].values()]}


def serialize_document(document):
    # Keep unbound v1 schedules within their previous export budget after migration.
    # Optional empty catalog/null identities add no bytes to the canonical backup.
    document=deepcopy(document)
    if not any(document['settings'].get('resources',{}).values()):
        document['settings'].pop('resources',None)
    if not document['settings'].get('templates'):
        document['settings'].pop('templates',None)
    for lesson in document['lessons']:
        for field in ('teacher_id','room_id'):
            if lesson.get(field) is None:lesson.pop(field,None)
    return json.dumps(document, ensure_ascii=False, indent=2).encode('utf-8')


def _validate_document_limits(state):
    if len(state['lessons']) > MAX_LESSONS:
        raise ValueError(f'В расписании может быть не более {MAX_LESSONS} занятий.')
    if len(serialize_document(_document(state))) > MAX_DOCUMENT_BYTES:
        raise ValueError('Расписание превышает 2 МБ в формате резервной копии. '
                         'Сократите примечания или объем расписания.')


def _commit(state, reason='change'):
    _validate_document_limits(state)
    state['revision'] += 1
    state['updated_at'] = datetime.now(timezone.utc).isoformat()
    save(state, academic=True, reason=reason)
    obs.bind(revision=state['revision'])
    return deepcopy(state)


def _validate_lesson(lesson, settings):
    if set(lesson['groups']) - {g['id'] for g in settings['groups']}:
        raise ValueError('В занятии указана неизвестная группа')
    if max(lesson['weeks']) > settings['weeks_count']:
        raise ValueError('Неделя выходит за пределы семестра')
    if lesson['slot'] + lesson['duration'] - 1 > settings['slots_count']:
        raise ValueError('Блок выходит за последнюю пару дня')


def _subgroup_overlap(a, b):
    # Разбиения 1/2 и 1*/2* независимы: они могут пересекаться.
    return not a or not b or a == b or a.endswith('*') != b.endswith('*')


def conflicts_for(lesson, state, exclude_id=None):
    result = []
    room_id=lesson.get('room_id')
    room=next((record for record in state['settings']['resources']['rooms'] if record['id']==room_id),None)
    for other in state['lessons'].values():
        if other['id'] == exclude_id or other['day'] != lesson['day']:
            continue
        weeks = sorted(set(other['weeks']) & set(lesson['weeks']))
        if not weeks or lesson['slot'] >= other['slot'] + other['duration'] or other['slot'] >= lesson['slot'] + lesson['duration']:
            continue
        reasons = []
        shared_groups = set(lesson['groups']) & set(other['groups'])
        if shared_groups and _subgroup_overlap(lesson['subgroup'], other['subgroup']):
            names = [g['name'] for g in state['settings']['groups'] if g['id'] in shared_groups]
            reasons.append('Группа: ' + ', '.join(names))
        teacher_id=lesson.get('teacher_id')
        if teacher_id and teacher_id==other.get('teacher_id'):
            reasons.append('Преподаватель: '+lesson['teacher'])
        if (room_id and room_id==other.get('room_id') and room is not None and not room['virtual']
                and lesson['format']!='дистанционно' and other['format']!='дистанционно'):
            reasons.append('Аудитория: '+lesson['room'])
        if reasons:
            result.append({'lesson_id': other['id'], 'subject': other['subject'], 'weeks': weeks,
                           'day': other['day'], 'slot': other['slot'], 'reasons': reasons})
    group_names = {g['id']: g['name'] for g in state['settings']['groups']}
    for slot in range(lesson['slot'], lesson['slot'] + lesson['duration']):
        for group in lesson['groups']:
            occupying = [
                other for other in state['lessons'].values()
                if other['id'] != exclude_id
                and other['day'] == lesson['day']
                and other['slot'] <= slot < other['slot'] + other['duration']
                and group in other['groups']
            ]
            if len(occupying) >= MAX_LESSONS_PER_CELL:
                result.append({
                    'lesson_id': occupying[0]['id'],
                    'subject': ', '.join(o['subject'] for o in occupying),
                    'weeks': sorted({w for o in occupying for w in o['weeks']}),
                    'day': lesson['day'],
                    'slot': slot,
                    'reasons': [f'Группа: {group_names.get(group, group)} (не более {MAX_LESSONS_PER_CELL} занятий в ячейке)'],
                })
    return result


def view():
    with transaction():
        from .period_repository import PeriodRepository
        state = load()
        workspace = PeriodRepository(repo()).workspace()
        choices = LessonDraft.model_json_schema()['properties']
        return {**state, 'workspace':workspace, 'notation':planner_notation.notation(state['settings']['weeks_count']), 'days': DAYS, 'lessons': list(state['lessons'].values()),
                'choices': {name: choices[name]['enum'] for name in CHOICE_FIELDS},
                'resource_checks':{key:resource_identity.checks(lesson,state['settings']['resources']) for key,lesson in state['lessons'].items()},
                'limits': {'lessons': MAX_LESSONS, 'document_bytes': MAX_DOCUMENT_BYTES},
                'stats': {'lessons': len(state['lessons']), 'groups': len(state['settings']['groups']),
                          'teachers': len({('id',l['teacher_id']) if l.get('teacher_id') else ('text',l['teacher']) for l in state['lessons'].values() if l['teacher'] or l.get('teacher_id')}),
                          'rooms': len({('id',l['room_id']) if l.get('room_id') else ('text',l['room']) for l in state['lessons'].values() if l['room']})}}

def put_lesson(draft, lesson_id=None, expected=None):
    with transaction():
        state = load()
        _check_revision(state, expected)
        if lesson_id and lesson_id not in state['lessons']:
            raise LookupError('Занятие не найдено')
        if lesson_id is None and len(state['lessons']) >= MAX_LESSONS:
            raise ValueError(f'В расписании может быть не более {MAX_LESSONS} занятий.')
        lesson = resource_identity.bind(draft.model_dump(),state['settings']['resources'])
        _validate_lesson(lesson, state['settings'])
        conflicts = conflicts_for(lesson, state, lesson_id)
        if conflicts:
            raise ConflictError('Нельзя сохранить занятие: найдено пересечение.', conflicts)
        lesson['id'] = lesson_id or uuid.uuid4().hex
        state['lessons'][lesson['id']] = lesson
        obs.bind(operation_id=lesson['id'])
        _commit(state, 'edit' if lesson_id else 'create')
        return {'lesson':lesson,'revision':state['revision'],'resource_checks':resource_identity.checks(lesson,state['settings']['resources'])}


def delete_lesson(lesson_id, expected=None):
    obs.bind(operation_id=lesson_id)
    with transaction():
        state = load()
        _check_revision(state, expected)
        if lesson_id not in state['lessons']:
            raise LookupError('Занятие не найдено')
        del state['lessons'][lesson_id]
        _commit(state, 'delete')
        return {'revision': state['revision']}


def update_settings(settings, expected=None):
    with transaction():
        state = load()
        _check_revision(state, expected)
        data = settings.model_dump()
        if 'resources' not in settings.model_fields_set:
            data['resources']=state['settings']['resources']
        if 'templates' not in settings.model_fields_set:
            data['templates']=state['settings'].get('templates',[])
        data['templates']=resource_identity.sync_templates_with_catalog(data['templates'],data['resources'])
        candidate={**state,'settings':data,'lessons':{key:resource_identity.bind(lesson,data['resources'],refresh_names=True) for key,lesson in state['lessons'].items()}}
        validate_restorable(candidate)
        for lesson in state['lessons'].values():
            _validate_lesson(lesson, data)
        state.update(settings=data,lessons=candidate['lessons'])
        _commit(state, 'settings')
        return view()


def export_document():
    state = load()
    return _document(state)


def import_document(document, expected=None):
    with transaction():
        state = load()
        _check_revision(state, expected)
        candidate = {**state, 'settings': document.settings.model_dump(), 'lessons': {}}
        for draft in document.lessons:
            lesson = resource_identity.bind(draft.model_dump(),candidate['settings']['resources'])
            _validate_lesson(lesson, candidate['settings'])
            conflicts = conflicts_for(lesson, candidate)
            if conflicts:
                raise ConflictError('Импорт отменен: в файле есть пересечения.', conflicts)
            lesson['id'] = uuid.uuid4().hex
            candidate['lessons'][lesson['id']] = lesson
        _commit(candidate, 'import')
        return view()


class StoredLesson(LessonDraft):
    id: str = Field(min_length=1, max_length=64)


class PublicationState(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    status: Literal['running','done','error']
    job_id: str | None = None
    phase: str | None = None
    board_id: str | None = None
    board_url: str | None = None
    image_ids: list[str] | None = None
    completed: int = Field(default=0, ge=0, le=6)
    total: int = Field(default=6, ge=0, le=6)
    target_revision: int | None = Field(default=None,ge=0)
    published_revision: int | None = Field(default=None,ge=0)
    published_at: str | None = None
    published_layout: str | None = None
    access_key: str | None = None
    error: str | None = None
    error_id: str | None = None


class PlannerState(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal[2]
    revision: int = Field(ge=0)
    settings: Settings
    lessons: dict[str,StoredLesson]
    publication: PublicationState | None
    updated_at: str | None

    @model_validator(mode='after')
    def references(self):
        for key,lesson in self.lessons.items():
            if key != lesson.id:
                raise ValueError('ID занятия не совпадает с ключом')
            _validate_lesson(lesson.model_dump(),self.settings.model_dump())
            resource_identity.checks(lesson.model_dump(),self.settings.resources.model_dump())
        return self


def migrate_state(state):
    if not isinstance(state,dict) or type(state.get('schema_version')) is not int or state['schema_version'] not in (1,2):
        raise ValueError('Неизвестная версия схемы семестрового хранилища')
    if state['schema_version']==1:
        state=deepcopy(state)
        state['schema_version']=2
        state['settings']['resources']={'teachers':[],'rooms':[]}
        for lesson in state['lessons'].values():
            lesson.update(teacher_id=None,room_id=None)
    return state


def validate_state(state):
    if migrate_state(state) is not state:
        raise ValueError('Состояние требует миграции')
    model = PlannerState.model_validate(state,strict=True)
    # Persisted values must already be normalized. Loading never silently edits them.
    for key,lesson in model.lessons.items():
        if lesson.model_dump() != state['lessons'][key]:
            raise ValueError('Неканоническое занятие в хранилище')
    dumped_settings = model.settings.model_dump()
    stored_settings = state['settings']
    if 'templates' not in stored_settings and not dumped_settings['templates']:
        dumped_settings = {k: v for k, v in dumped_settings.items() if k != 'templates'}
    if dumped_settings != stored_settings:
        raise ValueError('Неканонические настройки в хранилище')


def academic_projection(state):
    return {key:state[key] for key in ('schema_version','revision','settings','lessons','updated_at')}


def restore_revision(revision, expected=None):
    with transaction():
        state = load()
        _check_revision(state,expected)
        historical = repo().historical(revision)
        candidate = {**state,'settings':deepcopy(historical['settings']),
                     'lessons':deepcopy(historical['lessons'])}
        validate_restorable(candidate)
        _commit(candidate, 'restore:'+str(revision))
        return view()


def validate_restorable(state):
    _validate_document_limits(state)
    checked = {**state,'lessons':{}}
    for lesson in state['lessons'].values():
        if conflicts_for(lesson,checked):
            raise ValueError('В снимке истории есть пересечения; восстановление отменено.')
        checked['lessons'][lesson['id']] = lesson


def check_lesson(draft, exclude_id=None):
    """Validate against the current semester and return conflicts without writing."""
    state = load()
    lesson = resource_identity.bind(draft.model_dump(),state['settings']['resources'])
    _validate_lesson(lesson,state['settings'])
    return {'conflicts':conflicts_for(lesson,state,exclude_id),'resource_checks':resource_identity.checks(lesson,state['settings']['resources'])}


def history():
    return repo().history()


def historical(revision):
    return repo().historical(revision)


def render_sheet(*, day=None, week=0, group=None, course=None, search=''):
    from . import planner_render
    return planner_render.sheet(load(),day,week,group,course,search)


def publication_jobs():
    from .repository import PublicationRepository
    return PublicationRepository(repo())


def request_publication(expected=None):
    """Capture a revision and enqueue its publication in the same transaction."""
    with transaction():
        state = load()
        _check_revision(state,expected)
        if (state.get('publication') or {}).get('status') == 'running':
            raise ConflictError('Дождитесь завершения текущей публикации')
        snapshot = {'schema_version':2,'layout_version':planner_notation.VERSION,'revision':state['revision'],'settings':state['settings'],'lessons':state['lessons']}
        return publication_jobs().enqueue(state,snapshot,total=1)


def publication_status():
    state=publication_jobs().status()
    if state is not None:
        PublicationState.model_validate(state)
        obs.bind(revision=state.get('target_revision'),job_id=state.get('job_id'))
    return state


def initialize():
    load()


def resource_catalog():
    state=load()
    return {'revision':state['revision'],'resources':state['settings']['resources']}


def update_resources(catalog,expected=None):
    with transaction():
        state=load()
        _check_revision(state,expected)
        settings=Settings(**{**state['settings'],'resources':catalog.model_dump()})
        return update_settings(settings,expected=expected)


def update_templates(templates,expected=None):
    with transaction():
        state=load()
        _check_revision(state,expected)
        synced=resource_identity.sync_templates_with_catalog([t.model_dump() for t in templates],state['settings']['resources'])
        settings=Settings(**{**state['settings'],'templates':synced})
        return update_settings(settings,expected=expected)


def import_json(raw,expected=None):
    return import_document(ImportDocument.model_validate_json(raw),expected=expected)


def publication_diagnostic(job_id):return publication_jobs().diagnostic(job_id)


def check_ready():
    from .repository import check_ready as probe
    return probe(FILE,validate_state)
