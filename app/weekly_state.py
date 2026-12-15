"""Persisted weekly schema and explicit migration of the unversioned JSON format."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .config import DAYS, TIME_SLOTS, WEEKS, FORMAT_ICONS, COLORS_BY_TYPE


class WeeklyLesson(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=64)
    item_id: str = Field(min_length=1, max_length=64)
    day: str
    slot: str
    week: str
    subject: str = Field(min_length=1)
    lesson_type: str
    format: str
    teacher: str = Field(min_length=1)
    room: str = Field(min_length=1)

    @model_validator(mode='after')
    def enums(self):
        for value, choices in [(self.day,DAYS),(self.slot,TIME_SLOTS),(self.week,WEEKS),
                               (self.format,FORMAT_ICONS),(self.lesson_type,[k for k in COLORS_BY_TYPE if k != 'default'])]:
            if value not in choices:
                raise ValueError('Неизвестное значение справочника')
        return self


class GridItem(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['texts','strokes']
    id: str = Field(min_length=1, max_length=64)
    body: dict[str,Any]


class WeeklyAcademic(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal[1]
    revision: int = Field(ge=0)
    provider: Literal['cnvs']
    board_id: str | None
    layout_id: str | None
    initialized: bool
    grid_items: list[GridItem]
    header_ids: dict[str,str]
    time_label_ids: dict[str,str]
    lessons: dict[str,WeeklyLesson]

    @model_validator(mode='after')
    def references(self):
        if any(key != lesson.id for key, lesson in self.lessons.items()):
            raise ValueError('ID занятия не совпадает с ключом')
        ids = [item.id for item in self.grid_items] + [lesson.item_id for lesson in self.lessons.values()]
        if len(set(ids)) != len(ids):
            raise ValueError('Повторяющиеся ID объектов')
        grid_ids = {item.id for item in self.grid_items if item.kind == 'texts'}
        if (set(self.header_ids) - set(DAYS) or set(self.time_label_ids) - set(TIME_SLOTS)
                or set(self.header_ids.values()) - grid_ids or set(self.time_label_ids.values()) - grid_ids):
            raise ValueError('Некорректные ссылки сетки')
        lessons = list(self.lessons.values())
        for index,a in enumerate(lessons):
            for b in lessons[index+1:]:
                if a.day == b.day and a.slot == b.slot and weeks_conflict(a.week,b.week):
                    raise ValueError('Пересечение подтвержденных недельных занятий')
        if self.lessons and not self.initialized:
            raise ValueError('Занятия существуют без инициализированной сетки')
        if self.initialized and (not self.board_id or not self.layout_id
                                 or set(self.header_ids) != set(DAYS) or set(self.time_label_ids) != set(TIME_SLOTS)):
            raise ValueError('Неполная инициализированная сетка')
        return self


class OperationStep(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['texts','strokes']
    id: str = Field(min_length=1, max_length=64)
    before: dict[str,Any] | None
    after: dict[str,Any] | None


class PendingOperation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=64)
    kind: Literal['create','edit','move','delete','clear','init','restore']
    board_id: str = Field(min_length=1, max_length=64)
    created_at: str
    goal: Literal['complete','cancel']
    status: Literal['pending','uncertain','blocked']
    before: WeeklyAcademic
    after: WeeklyAcademic
    steps: list[OperationStep]
    completed: int = Field(ge=0)
    error: str | None

    @model_validator(mode='after')
    def invariants(self):
        if self.before.revision != self.after.revision or self.completed > len(self.steps):
            raise ValueError('Некорректный журнал операции')
        keys = [(step.kind,step.id) for step in self.steps]
        if len(keys) != len(set(keys)):
            raise ValueError('Повторяющиеся шаги операции')
        owned = {(item.kind,item.id) for snapshot in (self.before,self.after) for item in snapshot.grid_items}
        owned |= {('texts',lesson.item_id) for snapshot in (self.before,self.after) for lesson in snapshot.lessons.values()}
        if set(keys) - owned:
            raise ValueError('Журнал ссылается на неуправляемый объект')
        return self


class WeeklyState(WeeklyAcademic):
    pending_operation: PendingOperation | None = None
    pending_lesson: WeeklyLesson | None = None  # legacy recovery only


def migrate(state):
    if not isinstance(state,dict):
        raise ValueError('Состояние должно быть объектом')
    version = state.get('schema_version',0)
    if type(version) is not int or version not in (0,1):
        raise ValueError('Неизвестная версия недельного хранилища')
    if version == 0:
        state = {'board_id':None,'layout_id':None,'initialized':False,'grid_items':[],
                 'header_ids':{},'time_label_ids':{},'lessons':{},**state,'schema_version':1,'revision':0}
    return state


def validate(state):
    if type(state.get('schema_version')) is not int or state['schema_version'] != 1:
        raise ValueError('Неизвестная версия недельной схемы')
    model = WeeklyState.model_validate(state)
    for item in model.grid_items:
        remote_body(item.kind,item.body)
    if model.pending_operation:
        operation = model.pending_operation
        if operation.before.model_dump() != project(state):
            raise ValueError('Исходное состояние журнала не совпадает с подтвержденным')
        for item in operation.steps:
            for body in (item.before,item.after):
                if body is not None and remote_body(item.kind,body) != body:
                    raise ValueError('Неканоническое тело шага')


def project(state):
    return {key:value for key,value in state.items() if key not in ('pending_operation','pending_lesson')}


def remote_body(kind, body):
    """Only mutable fields owned by the weekly editor; normalize snapshot shapes."""
    import json
    import math
    if body is None:
        return None
    if kind == 'texts':
        value = {key:body[key] for key in ('content','x','y')}
        value['width'] = body.get('width')
        value.update(color=body.get('color','auto'),postit=body.get('postit',False))
        if not isinstance(value['content'],str) or not isinstance(value['color'],str) or type(value['postit']) is not bool:
            raise ValueError('Некорректное тело текста')
        coordinates = [value['x'],value['y']] + ([] if value['width'] is None else [value['width']])
    else:
        points = body['points']
        if isinstance(points,str):
            points = json.loads(points)
        if not isinstance(points,list):
            raise ValueError('Некорректные точки линии')
        if points and isinstance(points[0],list):
            if any(not isinstance(point,list) or len(point) != 2 for point in points):
                raise ValueError('Некорректная пара координат')
            points = [coordinate for point in points for coordinate in point]
        if len(points) < 4 or len(points)%2:
            raise ValueError('Некорректные точки линии')
        value = {'points':points,'color':body.get('color','lightgray')}
        coordinates = points
    if any(type(n) not in (int,float) or not math.isfinite(n) for n in coordinates):
        raise ValueError('Некорректные координаты')
    return value



def weeks_conflict(a, b):
    return a == 'обе' or b == 'обе' or a == b


def empty_state():
    return {'schema_version':1,'revision':0,'provider':'cnvs','board_id':None,'layout_id':None,
            'initialized':False,'grid_items':[],'header_ids':{},'time_label_ids':{},'lessons':{}}
