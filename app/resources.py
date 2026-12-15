"""Resource identity: explicit IDs, normalized aliases, and visible uncertainty."""
import unicodedata
from typing import Literal
from pydantic import ConfigDict, Field, model_validator
from .svg_text import ExportTextModel


def name_key(value):
    return ' '.join(unicodedata.normalize('NFKC',value).split()).casefold()


class Teacher(ExportTextModel):
    id: str = Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1,max_length=200)
    description: str = Field(default='',max_length=200)
    aliases: list[str] = Field(default_factory=list,max_length=20)

    @model_validator(mode='after')
    def valid_aliases(self):
        keys=[]
        for alias in self.aliases:
            if not isinstance(alias,str) or not alias.strip() or len(alias)>200:
                raise ValueError('Алиас должен содержать от 1 до 200 символов')
            from .svg_text import require_xml_text
            require_xml_text(alias)
            keys.append(name_key(alias))
        if len(set(keys)) != len(keys):
            raise ValueError('Алиасы одной записи не должны повторяться')
        return self


class Room(Teacher):
    name: str = Field(min_length=1,max_length=100)
    virtual: bool = False

    @model_validator(mode='after')
    def room_alias_lengths(self):
        if any(len(alias)>100 for alias in self.aliases):
            raise ValueError('Алиас аудитории не должен превышать 100 символов')
        return self


class LessonTemplate(ExportTextModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    subject: str = Field(min_length=1, max_length=300)
    lesson_type: Literal['лекция', 'практика', 'лабораторная', 'семинар', 'блок'] = 'лекция'
    department: Literal['vm', 'vega', 'other'] = 'vm'
    duration: int = Field(default=1, ge=1, le=12)
    format: Literal['очно', 'дистанционно', 'гибрид'] = 'очно'
    teacher_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    room_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    teacher: str = Field(default='', max_length=200)
    room: str = Field(default='', max_length=100)
    notes: str = Field(default='', max_length=1000)


def sync_templates_with_catalog(templates, catalog):
    result = []
    for template in templates:
        item = dict(template)
        for kind in ('teacher', 'room'):
            identity = item.get(kind + '_id')
            if not identity:
                continue
            record = next((r for r in entries(catalog, kind) if r['id'] == identity), None)
            if record is None:
                item[kind + '_id'] = None
            else:
                item[kind] = record['name']
        result.append(item)
    return result


class ResourceCatalog(ExportTextModel):
    teachers: list[Teacher] = Field(default_factory=list,max_length=1000)
    rooms: list[Room] = Field(default_factory=list,max_length=1000)

    @model_validator(mode='after')
    def unique_ids(self):
        for entries in (self.teachers,self.rooms):
            if len({entry.id for entry in entries}) != len(entries):
                raise ValueError('ID в одном справочнике должны быть уникальными')
        return self


class ResourceCheck(ExportTextModel):
    status: Literal['verified','unverified','ambiguous','missing','not_required']
    resource_id: str | None = None
    candidates: list[str] = Field(default_factory=list)


class LessonResourceChecks(ExportTextModel):
    teacher: ResourceCheck
    room: ResourceCheck


def entries(catalog, kind):
    return catalog['teachers' if kind=='teacher' else 'rooms']


def resolve(value, resource_id, catalog, kind):
    records=entries(catalog,kind)
    if resource_id is not None:
        record=next((record for record in records if record['id']==resource_id),None)
        if record is None:
            raise ValueError('Неизвестный ID преподавателя' if kind=='teacher' else 'Неизвестный ID аудитории')
        labels=[record['name'],*record['aliases']]
        if value and name_key(value) not in {name_key(label) for label in labels}:
            raise ValueError('Текст не соответствует выбранному ID ресурса. Укажите его имя или алиас.')
        return record,ResourceCheck(status='verified',resource_id=resource_id)
    if not value:
        return None,ResourceCheck(status='missing')
    key=name_key(value)
    matches=[record for record in records if key in {name_key(label) for label in [record['name'],*record['aliases']]}]
    if len(matches)==1:
        return matches[0],ResourceCheck(status='verified',resource_id=matches[0]['id'])
    return None,ResourceCheck(status='ambiguous' if matches else 'unverified',candidates=[record['id'] for record in matches])


def bind(lesson, catalog, *, refresh_names=False):
    lesson=dict(lesson)
    for kind in ('teacher','room'):
        identity=lesson.get(kind+'_id')
        value=lesson[kind]
        if identity is None:
            continue  # Free text is deliberately unbound; identity requires an explicit selection.
        if refresh_names and identity:
            value=''
        record,check=resolve(value,identity,catalog,kind)
        if record is not None:
            lesson[kind]=record['name']
            lesson[kind+'_id']=record['id']
    return lesson


def checks(lesson, catalog):
    result={}
    for kind in ('teacher','room'):
        identity=lesson.get(kind+'_id')
        record,check=resolve(lesson[kind],identity,catalog,kind)
        # A stored free-text label is not a verified binding until an operation saves its ID.
        if identity is None and check.status=='verified':
            check=ResourceCheck(status='unverified',candidates=[record['id']])
        if kind=='room' and (lesson['format']=='дистанционно' or (record is not None and record.get('virtual',False))):
            check=ResourceCheck(status='not_required',resource_id=identity)
        result[kind]=check
    return LessonResourceChecks(**result).model_dump()
