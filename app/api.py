"""
FastAPI REST API для расписания.

Swagger UI (как у FastAPI by default):
  http://localhost:5001/docs      — Swagger UI
  http://localhost:5001/redoc     — ReDoc (альтернативный вид)
  http://localhost:5001/openapi.json — сырая OpenAPI 3.1 спека

Документация генерируется автоматически из:
  - Pydantic-моделей (схемы запроса/ответа)
  - аннотаций типов и Enum (валидация + dropdown'ы в Swagger UI)
  - параметра `responses=` у эндпоинтов (коды ошибок)
"""
from contextlib import asynccontextmanager
import asyncio
from enum import Enum
from typing import Optional, Literal

from fastapi import FastAPI, HTTPException, Path, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import schedule, storage
from . import observability as obs
from .weekly_operations import PendingOperationError
from .config import DAYS, TIME_SLOTS, COLORS_BY_TYPE, FORMAT_ICONS, WEEKS, WEEK_LABELS, WEEK_BOTH
from .cnvs_client import CnvsError


# ============================================================
# Enum'ы — превращаются в dropdown'ы в Swagger UI
# ============================================================

# Динамически собираем Enum'ы из config.py, чтобы не дублировать значения.
# StrEnum (Python 3.11+) удобен, но для совместимости делаем через (str, Enum).
DayEnum = Enum("DayEnum", {d: d for d in DAYS}, type=str)
SlotEnum = Enum("SlotEnum", {s.replace(":", "_").replace("-", "_"): s for s in TIME_SLOTS}, type=str)
LessonTypeEnum = Enum(
    "LessonTypeEnum",
    {t: t for t in COLORS_BY_TYPE if t != "default"},
    type=str,
)
FormatEnum = Enum("FormatEnum", {f: f for f in FORMAT_ICONS}, type=str)
WeekEnum = Enum(
    "WeekEnum",
    {w.replace("ё", "е"): w for w in WEEKS},  # ключи enum без «ё» — значения остаются с «ё»
    type=str,
)


# ============================================================
# Pydantic-модели запроса/ответа
# ============================================================

class LessonCreate(BaseModel):
    """Данные для создания новой пары."""
    day: DayEnum = Field(..., description="День недели")
    slot: SlotEnum = Field(..., description="Временной слот пары")
    subject: str = Field(..., min_length=1, max_length=200,
                         examples=["Математический анализ"])
    lesson_type: LessonTypeEnum = Field(..., description="Тип занятия — определяет цвет текста карточки")
    format: FormatEnum = Field(..., description="Формат проведения")
    teacher: str = Field(..., min_length=1, max_length=200, examples=["Иванов И.И."])
    room: str = Field(
        ..., min_length=1, max_length=50, examples=["414", "А-201", "Zoom"],
        description="Номер аудитории. Обязательно. Для дистанта укажи 'Zoom' / 'BigBlueButton' и т.п.",
    )
    week: WeekEnum = Field(
        WeekEnum(WEEK_BOTH),
        description="Чётность недели: 'обе' (на всю ячейку), 'нечётная' (числитель, верх), 'чётная' (знаменатель, низ)",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "day": "Понедельник",
                "slot": "09:00-10:30",
                "subject": "Математический анализ",
                "lesson_type": "лекция",
                "format": "очно",
                "teacher": "Иванов И.И.",
                "room": "414",
                "week": "нечётная",
            }
        }
    }


class LessonPatch(BaseModel):
    """Изменение пары. Все поля опциональны. day/slot менять через /move."""
    subject: Optional[str] = Field(None, min_length=1, max_length=200)
    lesson_type: Optional[LessonTypeEnum] = None
    format: Optional[FormatEnum] = None
    teacher: Optional[str] = Field(None, min_length=1, max_length=200)
    room: Optional[str] = Field(None, min_length=1, max_length=50)


class MoveRequest(BaseModel):
    """Перенос пары в другую ячейку сетки и/или смена чётности недели."""
    day: DayEnum
    slot: SlotEnum
    week: Optional[WeekEnum] = Field(
        None, description="Новая чётность недели. Если не указана — сохраняется текущая.")


class Lesson(BaseModel):
    """Пара как она хранится: данные + ID нашей записи и ID карточки в cnvs.app."""
    id: str
    day: str
    slot: str
    week: str = WEEK_BOTH
    subject: str
    lesson_type: str
    format: str
    teacher: str
    room: str
    item_id: str


class BoardInitRequest(BaseModel):
    title: str = Field("Расписание на неделю", min_length=1, max_length=200, examples=["Расписание ИУ7, 3 курс"])


class BoardInitResponse(BaseModel):
    board_id: str
    board_url: str
    layout_id: str
    header_ids: dict[str, str]
    time_label_ids: dict[str, str]
    message: str


class BoardClearResponse(BaseModel):
    deleted_cards: int
    grid_deleted: bool


class MetaResponse(BaseModel):
    days: list[str]
    slots: list[str]
    lesson_types: list[str]
    formats: list[str]
    weeks: list[str]
    week_labels: dict[str, str]
    colors_by_type: dict[str, dict[str, str]]


class ScheduleCell(BaseModel):
    """Содержимое одной ячейки (день × слот) в разрезе чётности недели."""
    обе: Optional[Lesson] = None
    нечётная: Optional[Lesson] = None
    чётная: Optional[Lesson] = None


class ScheduleRow(BaseModel):
    slot: str
    cells: dict[str, ScheduleCell]


class ScheduleResponse(BaseModel):
    days: list[str]
    slots: list[str]
    weeks: list[str]
    rows: list[ScheduleRow]


class SyncResponse(BaseModel):
    operation: dict | None = None
    ready_to_finalize: bool | None = None
    preview: bool
    applied: bool
    outside_grid: list[dict]
    moved: list[dict]
    conflicts: list[dict]
    missing_on_board: list[dict]
    lessons: Optional[list[Lesson]] = None
    message: str


class HealthResponse(BaseModel):
    status: str = "ok"


class DeleteResponse(BaseModel):
    deleted: Lesson


class ErrorResponse(BaseModel):
    error: str


# ============================================================
# Приложение
# ============================================================

@asynccontextmanager
async def lifespan(app):
    from . import planner, planner_publish, cnvs_client
    obs.configure_logging()
    app.state.stopping=False
    app.state.publication_worker=None
    try:
        storage.initialize()  # Import once, without changing the source JSON.
        worker=planner_publish.start_worker(planner.publication_jobs(),cnvs_client.SemesterBoardAdapter())
    except Exception as exc:
        app.state.stopping=True
        obs.event('startup_failed',level=40,**obs.diagnostic(exc,'startup'))
        raise
    app.state.publication_worker=worker
    try:
        yield
    finally:
        from .config import PUBLICATION_SHUTDOWN_SECONDS
        app.state.stopping=True
        await asyncio.to_thread(worker.close,PUBLICATION_SHUTDOWN_SECONDS)


app = FastAPI(
    separate_input_output_schemas=False,
    lifespan=lifespan,
    title="cnvs.app University Schedule API",
    description=(
        "REST API для управления расписанием университета на доске cnvs.app.\n\n"
        "**Как пользоваться:**\n"
        "1. Вызови `POST /api/board/init` — на доске появится сетка.\n"
        "2. Добавляй пары через `POST /api/lessons`.\n"
        "3. Редактируй через `PATCH /api/lessons/{id}`, "
        "переноси через `POST /api/lessons/{id}/move`."
    ),
    version="2.0.0",
    # Хочешь поменять URL Swagger UI? docs_url="/swagger"
)


app.add_middleware(obs.RequestLogMiddleware)

# ---- Обработчики ошибок ----
# ValueError из бизнес-логики -> 400, LookupError -> 404, CnvsError -> прокидываем код cnvs.app.
# Неожиданные ошибки логируются на сервере.



@app.exception_handler(ValueError)
async def _value_error_handler(_, exc: ValueError):
    return JSONResponse(status_code=400, content={"error": str(exc)})


@app.exception_handler(LookupError)
async def _lookup_error_handler(_, exc: LookupError):
    return JSONResponse(status_code=404, content={"error": str(exc)})


@app.exception_handler(CnvsError)
async def _cnvs_error_handler(_, exc: CnvsError):
    return JSONResponse(
        status_code=exc.status,
        content={"error": str(exc), "cnvs_payload": exc.payload},
    )


@app.exception_handler(Exception)
async def _unhandled_exception_handler(_, exc: Exception):
    obs.event('request_failed',level=40,**obs.diagnostic(exc,'request'))
    return JSONResponse(
        status_code=500,
        content={
            "error": "Внутренняя ошибка сервиса",
            "hint": "Полный traceback — в логах uvicorn",
        },
    )


# ============================================================
# Health / Meta
# ============================================================

@app.get("/api/health", response_model=HealthResponse, tags=["Health"],
         summary="Проверка живости")
async def health():
    return {"status": "ok"}


@app.get("/api/meta", response_model=MetaResponse, tags=["Health"],
         summary="Справочник: дни, слоты, типы, форматы, цвета")
async def meta():
    return {
        "days": DAYS,
        "slots": TIME_SLOTS,
        "lesson_types": [t for t in COLORS_BY_TYPE if t != "default"],
        "formats": list(FORMAT_ICONS.keys()),
        "weeks": WEEKS,
        "week_labels": WEEK_LABELS,
        "colors_by_type": COLORS_BY_TYPE,
    }


# ============================================================
# Board
# ============================================================

@app.post(
    "/api/board/init",
    response_model=BoardInitResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Board"],
    summary="Создать сетку расписания на доске cnvs.app",
    responses={500: {"model": ErrorResponse, "description": "Ошибка cnvs.app API"}},
)
def board_init(body: Optional[BoardInitRequest] = None):
    title = body.title if body else "Расписание на неделю"
    return schedule.init_board(title=title)


@app.delete(
    "/api/board",
    response_model=BoardClearResponse,
    tags=["Board"],
    summary="Снести расписание",
)
def board_clear(
    keep_grid: bool = Query(False, description="Оставить сетку, удалить только пары"),
    keep_frame: Optional[bool] = Query(None, deprecated=True, description="Старое имя keep_grid"),
):
    return schedule.clear_all(delete_grid=not (keep_grid if keep_frame is None else keep_frame))


@app.get(
    "/api/schedule",
    response_model=ScheduleResponse,
    tags=["Board"],
    summary="Расписание сеткой (дни × слоты × чётность) из локального хранилища",
)
def schedule_grid():
    """
    Готовая к отображению сетка: строки — слоты, столбцы — дни, в каждой
    ячейке три ячейки чётности (обе / нечётная / чётная).
    Берётся из storage и НЕ ходит в cnvs.app.
    """
    return schedule.get_schedule_grid()


@app.post(
    "/api/board/sync",
    response_model=SyncResponse,
    tags=["Board"],
    summary="Считать актуальное состояние расписания с доски cnvs.app",
    responses={404: {"model": ErrorResponse, "description": "Доска не инициализирована"}},
)
def board_sync(
    preview: bool = Query(
        False,
        description="Только показать, что считалось, не записывая изменения в storage"),
    detect_week: bool = Query(
        False,
        description="Пытаться определить чётность недели по верх/низ половине ячейки"),
):
    """
    Считывает фактические позиции карточек на доске и сопоставляет каждую
    ближайшей ячейке (день × слот), затем обновляет локальное хранилище.
    Используется, когда расписание правили вручную прямо в cnvs.app.

    - `preview=true` — сухой прогон: вернёт, что увидели, ничего не меняя.
    - `detect_week=true` — заодно пробует определить числитель/знаменатель.

    Карточки на доске не двигаются (остаются на своих местах);
    При конфликтах изменения не записываются. Текст карточек не импортируется.
    """
    return schedule.sync_from_board(preview=preview, detect_week=detect_week)


# ============================================================
# Lessons
# ============================================================

@app.get(
    "/api/lessons",
    response_model=list[Lesson],
    tags=["Lessons"],
    summary="Список всех пар (с фильтром по дню)",
)
def lessons_list(
    day: Optional[DayEnum] = Query(None, description="Фильтр по дню"),
    week: Optional[WeekEnum] = Query(None, description="Фильтр по чётности недели"),
):
    return schedule.list_lessons(
        day=day.value if day else None,
        week=week.value if week else None,
    )


@app.post(
    "/api/lessons",
    response_model=Lesson,
    status_code=status.HTTP_201_CREATED,
    tags=["Lessons"],
    summary="Создать пару",
    responses={
        400: {"model": ErrorResponse, "description": "Ячейка занята / не пройдена валидация"},
    },
)
def lessons_create(body: LessonCreate):
    return schedule.create_lesson(body.model_dump(mode="json"))


@app.get(
    "/api/lessons/{lesson_id}",
    response_model=Lesson,
    tags=["Lessons"],
    summary="Получить пару по ID",
    responses={404: {"model": ErrorResponse, "description": "Пара не найдена"}},
)
def lessons_get(lesson_id: str = Path(..., description="ID пары")):
    lesson = storage.get_lesson(lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail=f"Пара {lesson_id} не найдена")
    return lesson


@app.patch(
    "/api/lessons/{lesson_id}",
    response_model=Lesson,
    tags=["Lessons"],
    summary="Изменить пару (кроме day/slot)",
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
)
def lessons_patch(lesson_id: str, body: LessonPatch):
    # exclude_unset=True — отправляем в логику только реально переданные поля,
    # это превращает PATCH в честный частичный апдейт.
    patch = body.model_dump(mode="json", exclude_unset=True)
    return schedule.update_lesson(lesson_id, patch)


@app.post(
    "/api/lessons/{lesson_id}/move",
    response_model=Lesson,
    tags=["Lessons"],
    summary="Перенести пару в другую ячейку",
    responses={
        400: {"model": ErrorResponse, "description": "Целевая ячейка занята"},
        404: {"model": ErrorResponse, "description": "Пара не найдена"},
    },
)
def lessons_move(lesson_id: str, body: MoveRequest):
    return schedule.move_lesson(
        lesson_id, body.day.value, body.slot.value,
        new_week=body.week.value if body.week else None,
    )


@app.delete(
    "/api/lessons/{lesson_id}",
    response_model=DeleteResponse,
    tags=["Lessons"],
    summary="Удалить пару",
    responses={404: {"model": ErrorResponse, "description": "Пара не найдена"}},
)
def lessons_delete(lesson_id: str):
    return {"deleted": schedule.delete_lesson(lesson_id)}

@app.post("/api/board/backup", tags=["Board"], summary="Сохранить полную копию доски и расписания в backups/")
def board_backup():
    return schedule.backup_board()


@app.post("/api/board/restore", response_model=BoardInitResponse, tags=["Board"],
          summary="Восстановить сетку и карточки из локального хранилища")
def board_restore():
    return schedule.restore_board()


# Семестровый редактор работает с отдельным черновиком и не меняет старую недельную сетку.
from .planner_api import router as planner_router, STATIC
from .planner import ConflictError


@app.exception_handler(ConflictError)
async def _planner_conflict_handler(_, exc: ConflictError):
    return JSONResponse(status_code=409, content={"error": str(exc), "conflicts": exc.conflicts})


app.include_router(planner_router)
from .assets import RevalidatedStaticFiles
app.mount('/static', RevalidatedStaticFiles(directory=STATIC), name='static')


@app.exception_handler(PendingOperationError)
async def _pending_weekly_operation(_, exc):
    return JSONResponse(status_code=409,content={'error':str(exc),'operation':schedule.operation_status()})


@app.get('/api/board/operation', tags=['Board'], summary='Незавершённая недельная операция')
def board_operation():
    return schedule.operation_status()


@app.post('/api/board/operations/{operation_id}/{action}', tags=['Board'], summary='Завершить или отменить недельную операцию')
def recover_board_operation(operation_id: str, action: Literal['complete','cancel']):
    return schedule.recover_operation(operation_id,action)


class ReadinessChecks(BaseModel):
    planner: bool
    weekly: bool
    worker: bool
    stopping: bool


class ReadinessResponse(BaseModel):
    status: Literal['ready','not_ready']
    checks: ReadinessChecks


@app.get('/api/ready',response_model=ReadinessResponse,tags=['Health'],
         responses={503:{'model':ReadinessResponse}},summary='Готовность локальных хранилищ и фонового исполнителя')
def ready():
    from . import planner
    checks={}
    for name,probe in [('planner',planner.check_ready),('weekly',storage.check_ready)]:
        try:
            probe();checks[name]=True
        except Exception as exc:
            checks[name]=False
            obs.event('readiness_failed',level=40,component=name,**obs.diagnostic(exc,'readiness'))
    worker=getattr(app.state,'publication_worker',None)
    checks.update(worker=bool(worker and worker.ready()),stopping=bool(getattr(app.state,'stopping',True)))
    available=checks['planner'] and checks['weekly'] and checks['worker'] and not checks['stopping']
    value=ReadinessResponse(status='ready' if available else 'not_ready',checks=ReadinessChecks(**checks))
    return JSONResponse(value.model_dump(),status_code=200 if available else 503)
