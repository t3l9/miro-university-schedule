"""Publication ports. Prepared plans and receipts are opaque JSON records.

Only the board adapter interprets their fields. The job store persists them
unchanged so an existing attempt can resume across application restarts.
"""
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class RenderedSheet:
    svg: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class PublishedBoard:
    board_id: str
    url: str
    image_ids: tuple[str, ...]
    access_key: str | None = None


@dataclass(frozen=True)
class PublicationJob:
    id: str
    owner: str
    stage: str
    snapshot: dict
    plan: dict | None
    receipt: dict | None
    context: dict = field(default_factory=dict)


class LostOwnership(Exception):
    """The job store rejected an expired or superseded owner."""


class BoardPublication(Protocol):
    def prepare(self, sheets: list[RenderedSheet]) -> dict: ...
    def create(self, plan: dict) -> dict: ...
    def verify(self, plan: dict, receipt: dict) -> PublishedBoard: ...


class PublicationJobs(Protocol):
    def claim(self) -> PublicationJob | None: ...
    def prepared(self, job: PublicationJob, plan: dict) -> None: ...
    def submitting(self, job: PublicationJob) -> None: ...
    def received(self, job: PublicationJob, receipt: dict) -> None: ...
    def complete(self, job: PublicationJob, board: PublishedBoard) -> None: ...
    def fail(self, job: PublicationJob, error: str, *, diagnostic: dict | None = None) -> None: ...
    def release(self, job: PublicationJob) -> None: ...
