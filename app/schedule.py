"""Расписание cnvs.app: одна пара = один редактируемый текстовый объект."""
from functools import wraps
import re
import uuid

from . import cnvs_client as canvas, storage, weekly_operations as operations, weekly_state
from copy import deepcopy
from .config import (
    DAYS, TIME_SLOTS, WEEKS, WEEK_BOTH, WEEK_ODD, WEEK_EVEN,
    WEEK_LABELS, COLORS_BY_TYPE, FORMAT_ICONS, DAY_COLORS,
    GRID_X, GRID_Y, TIME_COL_WIDTH, CARD_WIDTH, CARD_HEIGHT,
    COL_GAP, ROW_GAP, SUBCELL_GAP, CARD_PADDING,
)


def serialized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with storage.operation():
            return fn(*args, **kwargs)
    return wrapped


def _state():
    state = storage.load()
    if state["board_id"] and state["board_id"] != canvas.board_id():
        raise ValueError("CNVS_BOARD_ID отличается от доски в хранилище. "
                         "Для другой доски задайте отдельный STORAGE_FILE.")
    return state


def _cell_origin(day, slot):
    return (GRID_X + TIME_COL_WIDTH + DAYS.index(day) * (CARD_WIDTH + COL_GAP),
            GRID_Y + TIME_SLOTS.index(slot) * (CARD_HEIGHT + ROW_GAP))


def _card_position(day, slot, week):
    x, y = _cell_origin(day, slot)
    if week == WEEK_EVEN:
        y += (CARD_HEIGHT + SUBCELL_GAP) / 2
    return x + CARD_PADDING, y + CARD_PADDING


def _validate(data, partial=False):
    required = ("day", "slot", "subject", "lesson_type", "format", "teacher", "room")
    for key in required:
        if key in data or not partial:
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Поле '{key}' обязательно и не может быть пустым")
    enums = {"day": DAYS, "slot": TIME_SLOTS, "week": WEEKS,
             "format": FORMAT_ICONS, "lesson_type": [k for k in COLORS_BY_TYPE if k != "default"]}
    for key, values in enums.items():
        if key in data and data[key] not in values:
            raise ValueError(f"{key} должен быть одним из {list(values)}")


def _conflict(lessons, day, slot, week, exclude_id=None):
    return next((l for l in lessons.values()
                 if l["id"] != exclude_id and l["day"] == day and l["slot"] == slot
                 and weekly_state.weeks_conflict(l["week"], week)), None)


def _check_cell(state, day, slot, week, exclude_id=None):
    other = _conflict(state["lessons"], day, slot, week, exclude_id)
    if other:
        raise ValueError(f"На {day} {slot} ({WEEK_LABELS[week]}) уже есть «{other['subject']}»")


def _escape(text):
    # Данные преподавателя/дисциплины не должны становиться Markdown-разметкой.
    return re.sub(r'([\\`*_{}\[\]<>#!|])', r'\\\1', text.replace("\n", " ").replace("\r", " "))


def _card_content(lesson):
    week = {WEEK_BOTH: "Каждую неделю", WEEK_ODD: "I · нечетная", WEEK_EVEN: "II · четная"}[lesson["week"]]
    return (f"**{lesson['lesson_type'].upper()} · {week}**\n\n"
            f"### {_escape(lesson['subject'])}\n\n"
            f"{FORMAT_ICONS[lesson['format']]} {lesson['format']} · {_escape(lesson['room'])}\n\n"
            f"👤 {_escape(lesson['teacher'])}")


def _text_by_id(snapshot):
    return {item["id"]: item for item in snapshot.get("texts", [])}


def _grid_plan(title):
    plan, headers, times = [], {}, {}

    def text(content, x, y, width, color="auto"):
        item_id = str(uuid.uuid4())
        plan.append({"kind": "texts", "id": item_id, "body": {
            "content": content, "x": x, "y": y, "width": width, "color": color,
        }})
        return item_id

    def line(points, color="lightgray"):
        plan.append({"kind": "strokes", "id": str(uuid.uuid4()),
                     "body": {"points": points, "color": color}})

    text(f"# {_escape(title)}", GRID_X, 100, 1600)
    text("Понедельник - суббота · 7 пар\nI - нечетная: сверху · II - четная: снизу",
         GRID_X, 180, 1600, "gray")
    for index, day in enumerate(DAYS):
        x, _ = _cell_origin(day, TIME_SLOTS[0])
        headers[day] = text(f"## {day}", x + CARD_PADDING, GRID_Y - 70,
                            CARD_WIDTH - 2 * CARD_PADDING, DAY_COLORS[index])
    for slot in TIME_SLOTS:
        _, y = _cell_origin(DAYS[0], slot)
        start, end = slot.split("-")
        times[slot] = text(f"**{start}**\n- {end}", GRID_X, y + CARD_PADDING, 170, "gray")
    right = GRID_X + TIME_COL_WIDTH + len(DAYS) * (CARD_WIDTH + COL_GAP)
    bottom = GRID_Y + len(TIME_SLOTS) * (CARD_HEIGHT + ROW_GAP)
    for row in range(len(TIME_SLOTS) + 1):
        y = GRID_Y + row * (CARD_HEIGHT + ROW_GAP)
        line([[GRID_X, y], [right, y]])
    for col in range(len(DAYS) + 1):
        x = GRID_X + TIME_COL_WIDTH + col * (CARD_WIDTH + COL_GAP)
        line([[x, GRID_Y], [x, bottom]])
    for row in range(len(TIME_SLOTS)):
        y = GRID_Y + row * (CARD_HEIGHT + ROW_GAP) + CARD_HEIGHT / 2
        line([[GRID_X + TIME_COL_WIDTH, y], [right, y]])
    return plan, headers, times


def _init_response(state, message):
    return {"board_id": state["board_id"], "board_url": canvas.board_url(),
            "layout_id": state["layout_id"], "header_ids": state["header_ids"],
            "time_label_ids": state["time_label_ids"], "message": message}


def _card_body(lesson, position=None):
    x,y = position or _card_position(lesson['day'],lesson['slot'],lesson['week'])
    return {'content':_card_content(lesson),'x':x,'y':y,'width':CARD_WIDTH-2*CARD_PADDING,
            'color':COLORS_BY_TYPE[lesson['lesson_type']]['color'],'postit':True}


def _adopt_pending(state, persist=True):
    legacy = state.get('pending_lesson')
    if not legacy:
        return state
    state = deepcopy(state)
    state.pop('pending_lesson')
    after = deepcopy(state)
    after['lessons'][legacy['id']] = legacy
    state = operations.begin(state,after,[operations.step('texts',legacy['item_id'],None,_card_body(legacy))],
                             'create',persist=False)
    state['pending_operation']['id'] = 'legacy-'+legacy['id']
    if persist:
        storage.save(state)
    return state


@serialized
def init_board(title="Расписание на неделю"):

    title = title.strip()
    if not title:
        raise ValueError('Название расписания не может быть пустым')
    state = _state()
    pending = state.get('pending_operation')
    if pending and pending['kind'] == 'init':
        return _init_response(operations.drive(state,pending['id']),'создана')
    operations.require_ready(state)
    if state['initialized']:
        return _init_response(state,'уже инициализирована')
    snapshot = canvas.snapshot()
    if snapshot.get('mode','draw') != 'draw':
        raise ValueError('Расписанию нужна доска в режиме draw, а не kanban')
    plan,headers,times = (state['grid_items'],state['header_ids'],state['time_label_ids']) if state['grid_items'] else _grid_plan(title)
    after = deepcopy(state)
    after.update(board_id=canvas.board_id(),layout_id=state['layout_id'] or str(uuid.uuid4()),grid_items=plan,
                 header_ids=headers,time_label_ids=times,initialized=True)
    steps = [operations.step(item['kind'],item['id'],operations.observed(snapshot,item['kind'],item['id']),item['body']) for item in plan]
    state = operations.begin(state,after,steps,'init')
    return _init_response(operations.drive(state,state['pending_operation']['id']),'создана')


def list_lessons(day=None, week=None):
    lessons = [l for l in _state()["lessons"].values()
               if (day is None or l["day"] == day) and (week is None or l["week"] == week)]
    return sorted(lessons, key=lambda l: (DAYS.index(l["day"]), TIME_SLOTS.index(l["slot"]), WEEKS.index(l["week"])))


def get_schedule_grid():
    lessons = list_lessons()
    rows = []
    for slot in TIME_SLOTS:
        cells = {day: {week: None for week in WEEKS} for day in DAYS}
        for lesson in lessons:
            if lesson["slot"] == slot:
                cells[lesson["day"]][lesson["week"]] = lesson
        rows.append({"slot": slot, "cells": cells})
    return {"days": DAYS, "slots": TIME_SLOTS, "weeks": WEEKS, "rows": rows}


@serialized
def create_lesson(data):
    _validate(data)
    data = {key:value.strip() if isinstance(value,str) else value for key,value in data.items()}
    state = _state()
    operations.require_ready(state)
    week = data.get('week',WEEK_BOTH)
    _check_cell(state,data['day'],data['slot'],week)
    if not state['initialized']:
        init_board()
        state = _state()
    lesson = {key:data[key] for key in ('day','slot','subject','lesson_type','format','teacher','room')}
    lesson.update(id=uuid.uuid4().hex[:12],item_id=str(uuid.uuid4()),week=week)
    after = deepcopy(state)
    after['lessons'][lesson['id']] = lesson
    state = operations.begin(state,after,[operations.step('texts',lesson['item_id'],None,_card_body(lesson))],'create')
    operations.drive(state,state['pending_operation']['id'])
    return lesson


@serialized
def update_lesson(lesson_id, patch):
    state = _state()
    operations.require_ready(state)
    lesson = state['lessons'].get(lesson_id)
    if lesson is None:
        raise LookupError(f'Пара {lesson_id} не найдена')
    _validate(patch,partial=True)
    if any(key in patch for key in ('day','slot','week')):
        raise ValueError('День, слот и неделю меняйте через /move')
    updated = {**lesson,**{key:value.strip() for key,value in patch.items()
                           if key in ('subject','lesson_type','format','teacher','room')}}
    if updated == lesson:
        return lesson
    before = operations.observed(canvas.snapshot(),'texts',lesson['item_id'])
    if before is None:
        raise LookupError('Карточки нет на доске. Вызовите /api/board/restore для восстановления.')
    after = deepcopy(state)
    after['lessons'][lesson_id] = updated
    state = operations.begin(state,after,[operations.step('texts',lesson['item_id'],before,
                    _card_body(updated,(before['x'],before['y'])))],'edit')
    operations.drive(state,state['pending_operation']['id'])
    return updated


@serialized
def move_lesson(lesson_id,new_day,new_slot,new_week=None):
    state = _state()
    operations.require_ready(state)
    lesson = state['lessons'].get(lesson_id)
    if lesson is None:
        raise LookupError(f'Пара {lesson_id} не найдена')
    week = new_week if new_week is not None else lesson['week']
    _validate({'day':new_day,'slot':new_slot,'week':week},partial=True)
    _check_cell(state,new_day,new_slot,week,exclude_id=lesson_id)
    updated = {**lesson,'day':new_day,'slot':new_slot,'week':week}
    before = operations.observed(canvas.snapshot(),'texts',lesson['item_id'])
    if before is None:
        raise LookupError('Карточки нет на доске. Вызовите /api/board/restore.')
    if lesson['week'] == week:
        x,y = _card_position(new_day,new_slot,week)
        body = {**before,'x':x,'y':y}
    else:
        body = _card_body(updated)
    after = deepcopy(state)
    after['lessons'][lesson_id] = updated
    state = operations.begin(state,after,[operations.step('texts',lesson['item_id'],before,body)],'move')
    operations.drive(state,state['pending_operation']['id'])
    return updated


@serialized
def delete_lesson(lesson_id):
    state = _state()
    operations.require_ready(state)
    lesson = state['lessons'].get(lesson_id)
    if lesson is None:
        raise LookupError(f'Пара {lesson_id} не найдена')
    before = operations.observed(canvas.snapshot(),'texts',lesson['item_id'])
    after = deepcopy(state)
    del after['lessons'][lesson_id]
    state = operations.begin(state,after,[operations.step('texts',lesson['item_id'],before,None)],'delete')
    operations.drive(state,state['pending_operation']['id'])
    return lesson


@serialized
def clear_all(delete_grid=True):
    state = _state()
    operations.require_ready(state)
    snapshot = canvas.snapshot()
    items = [{'kind':'texts','id':lesson['item_id']} for lesson in state['lessons'].values()]
    if delete_grid:
        items += state['grid_items']
    after = weekly_state.empty_state() if delete_grid else deepcopy(state)
    after.update(revision=state['revision'],lessons={})
    steps = [operations.step(item['kind'],item['id'],operations.observed(snapshot,item['kind'],item['id']),None) for item in items]
    journal = operations.begin(state,after,steps,'clear')
    operations.drive(journal,journal['pending_operation']['id'])
    return {'deleted_cards':len(state['lessons']),'grid_deleted':delete_grid}


@serialized
def recover_operation(operation_id,action='complete'):
    state = _adopt_pending(_state())
    operations.drive(state,operation_id,action)
    return {'resolved':True,'action':action,'operation_id':operation_id}


def operation_status():
    return operations.description(_adopt_pending(_state(),persist=False))


@serialized
def sync_from_board(preview=False, detect_week=False):
    state = _adopt_pending(_state(),persist=not preview)
    if not state["initialized"] and not state.get("pending_operation"):
        raise LookupError("Сначала POST /api/board/init")
    snapshot = canvas.snapshot()
    by_id = _text_by_id(snapshot)
    if state.get('pending_operation'):
        complete = operations.inspect(state,snapshot)
        if not complete or preview:
            return {'preview':preview,'applied':False,'moved':[],'conflicts':[],
                    'missing_on_board':[],'outside_grid':[],'lessons':list(state['lessons'].values()),
                    'operation':operations.description(state),'ready_to_finalize':complete,
                    'message':'Завершите или отмените операцию из журнала.'}
        state = operations.finalize(state)
        if not state['initialized']:
            return {'preview':False,'applied':True,'moved':[],'conflicts':[],
                    'missing_on_board':[],'outside_grid':[],'lessons':list(state['lessons'].values()),
                    'message':'Незавершенная операция подтверждена.'}
    day_x = {day: by_id.get(state["header_ids"][day], {}).get("x", _card_position(day, TIME_SLOTS[0], WEEK_BOTH)[0]) for day in DAYS}
    slot_y = {slot: by_id.get(state["time_label_ids"][slot], {}).get("y", _card_position(DAYS[0], slot, WEEK_BOTH)[1]) for slot in TIME_SLOTS}
    proposals, moved, missing, outside = {}, [], [], []
    for lesson_id, lesson in state["lessons"].items():
        item = by_id.get(lesson["item_id"])
        if item is None:
            missing.append({"id": lesson_id, "subject": lesson["subject"]})
            continue
        x, y = float(item["x"]), float(item["y"])
        day = min(day_x, key=lambda d: abs(day_x[d] - x))
        # Нижняя половина принадлежит тому же слоту, а не ближайшей следующей строке.
        week = lesson["week"]
        offset = (CARD_HEIGHT + SUBCELL_GAP) / 2 if week == WEEK_EVEN else 0
        slot = min(slot_y, key=lambda s: abs(slot_y[s] - (y - (0 if detect_week else offset))))
        if detect_week:
            # Выбираем ближайший верх строки, учитывая обе половины.
            slot = min(slot_y, key=lambda s: min(abs(y - slot_y[s]), abs(y - slot_y[s] - (CARD_HEIGHT + SUBCELL_GAP) / 2)))
            if week != WEEK_BOTH:
                week = WEEK_EVEN if y - slot_y[slot] > CARD_HEIGHT / 4 else WEEK_ODD
        expected_y = slot_y[slot] + ((CARD_HEIGHT + SUBCELL_GAP) / 2 if week == WEEK_EVEN else 0)
        if abs(x - day_x[day]) > (CARD_WIDTH + COL_GAP) / 2 or abs(y - expected_y) > (CARD_HEIGHT + ROW_GAP) / 2:
            outside.append({"id": lesson_id, "subject": lesson["subject"]})
            continue
        proposed = {**lesson, "day": day, "slot": slot, "week": week}
        proposals[lesson_id] = proposed
        if proposed != lesson:
            moved.append({"id": lesson_id, "subject": lesson["subject"],
                          "from": {k: lesson[k] for k in ("day", "slot", "week")},
                          "to": {k: proposed[k] for k in ("day", "slot", "week")}})
    # Проверяем итоговое состояние, включая отсутствующие и оставленные вне сетки пары.
    final = {**state["lessons"], **proposals}
    conflicts = []
    lessons = list(final.values())
    for index, a in enumerate(lessons):
        for b in lessons[index + 1:]:
            if a["day"] == b["day"] and a["slot"] == b["slot"] and weekly_state.weeks_conflict(a["week"], b["week"]):
                conflicts.append({"day": a["day"], "slot": a["slot"],
                                  "lessons": [{"id": l["id"], "subject": l["subject"]} for l in (a, b)]})
    applied = not preview and not conflicts
    if applied:
        if state["lessons"] != final:
            state["lessons"] = final
            storage.commit(state,"sync")
    return {"preview": preview, "applied": applied, "moved": moved, "conflicts": conflicts,
            "missing_on_board": missing, "outside_grid": outside,
            "lessons": list(final.values()) if preview or conflicts else list_lessons(),
            "message": "Обнаружены конфликты; изменения не записаны." if conflicts else
                       ("Предпросмотр: хранилище не изменено." if preview else f"Синхронизировано. Перемещено: {len(moved)}.")}


@serialized
def restore_board():
    state = _adopt_pending(_state())
    if state.get('pending_operation'):
        if state['pending_operation']['kind'] == 'clear':
            raise operations.PendingOperationError('Для незавершенной очистки выберите явное завершение или отмену через /api/board/operations.')
        state = operations.drive(state,state['pending_operation']['id'],state['pending_operation']['goal'])
    if not state['grid_items']:
        raise LookupError('Нет сохраненной сетки для восстановления')
    snapshot = canvas.snapshot()
    if snapshot.get('mode','draw') != 'draw':
        raise ValueError('Для восстановления нужна доска в режиме draw')
    items = [{'kind':item['kind'],'id':item['id'],'body':item['body']} for item in state['grid_items']]
    items += [{'kind':'texts','id':lesson['item_id'],'body':_card_body(lesson)} for lesson in state['lessons'].values()]
    steps = [operations.step(item['kind'],item['id'],operations.observed(snapshot,item['kind'],item['id']),item['body']) for item in items]
    after = deepcopy(state)
    after['initialized'] = True
    state = operations.begin(state,after,steps,'restore')
    state = operations.drive(state,state['pending_operation']['id'])
    return _init_response(state,'Сетка и пары восстановлены из локального хранилища')


@serialized
def backup_board():
    """Полная копия доски с изображениями плюс локальное расписание."""
    state = _state()
    board = canvas.full_snapshot()
    return storage.backup(state,board,board_id=canvas.board_id())
