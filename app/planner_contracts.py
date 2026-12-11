"""Public semester HTTP models. Persistence models remain private to the service."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from . import planner
from .resources import LessonResourceChecks, ResourceCatalog


class Contract(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Conflict(Contract):
    lesson_id: str
    subject: str
    weeks: list[int]
    day: str
    slot: int
    reasons: list[str]


class ValidationIssue(Contract):
    loc: list[str|int]
    msg: str
    type: str


class ApiError(Contract):
    error: str
    request_id: str|None=None
    error_id: str|None=None
    code: Literal['validation_error','invalid_operation','invalid_revision','conflict','not_found','payload_too_large','internal_error']
    detail: list[ValidationIssue]=Field(default_factory=list)
    conflicts: list[Conflict]=Field(default_factory=list)


class Stats(Contract):
    groups: int
    lessons: int
    teachers: int
    rooms: int


class Limits(Contract):
    lessons: int
    document_bytes: int


class Choices(Contract):
    subgroup: list[str]
    lesson_type: list[str]
    department: list[str]
    format: list[str]


class Notation(Contract):
    version: str
    colors: dict[str,str]
    types: dict[str,str]
    subjects: dict[str,str]
    legend: list[str]


class PeriodItem(Contract):
    id: str
    academic_year: str
    term: Literal['autumn','spring']
    revision: int
    lesson_count: int


class SavedVersion(Contract):
    id: str
    name: str
    revision: int
    created_at: str
    lesson_count: int


class Workspace(Contract):
    active_period_id: str
    periods: list[PeriodItem]
    versions: list[SavedVersion]


class PlannerView(Contract):
    workspace: Workspace
    notation: Notation
    schema_version: Literal[2]
    revision: int
    settings: planner.Settings
    lessons: list[planner.StoredLesson]
    publication: planner.PublicationState|None
    updated_at: str|None
    days: list[str]
    choices: Choices
    limits: Limits
    stats: Stats
    resource_checks: dict[str,LessonResourceChecks]


class LessonResult(Contract):
    lesson: planner.StoredLesson
    revision: int
    resource_checks: LessonResourceChecks


class RevisionResult(Contract):
    revision: int


class CheckResult(Contract):
    conflicts: list[Conflict]
    resource_checks: LessonResourceChecks


class HistoryItem(Contract):
    revision: int
    created_at: str
    reason: str
    lesson_count: int


class History(Contract):
    revisions: list[HistoryItem]


class AcademicSnapshot(Contract):
    schema_version: Literal[2]
    revision: int
    settings: planner.Settings
    lessons: dict[str,planner.StoredLesson]
    updated_at: str|None


class CatalogResult(Contract):
    revision: int
    resources: ResourceCatalog


class DiagnosticFrame(Contract):
    file: str
    function: str
    line: int


class DiagnosticCause(Contract):
    error_type: str
    frames: list[DiagnosticFrame]


class FailureDiagnostic(Contract):
    request_id: str|None
    job_id: str|None
    revision: int|None
    error_id: str
    occurred_at: str
    phase: str
    error_type: str
    frames: list[DiagnosticFrame]
    causes: list[DiagnosticCause]


class PublicationDiagnostic(Contract):
    job_id: str
    stage: str
    revision: int|None
    request_id: str|None
    diagnostic: FailureDiagnostic|None
