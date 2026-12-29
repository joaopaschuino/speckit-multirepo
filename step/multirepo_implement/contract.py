"""The step's output contract: per-member shapes and status vocabularies.

Later workflow steps and gates (``{{ steps.implement.output.* }}``), the
verification report, the orchestration page and the agent commands read these
values, so they are typed here and checked by mypy: a misspelled status or key
is a type error, not a silent new value. Values stay plain strings at run time.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

#: Member readiness, from the filesystem and integration checks.
ReadinessStatus = Literal[
    "ready",
    "not-cloned",
    "not-initialized",
    "no-integration",
    "unknown-integration",
    "no-dispatch",
    "command-missing",
    "constitution-missing",
]

#: Outcome of one member in ``results``.
ResultStatus = Literal["completed", "failed", "skipped", "missing", "not-ready"]

#: Objective verification of one member.
VerificationStatus = Literal["verified", "incomplete", "failed", "skipped"]

#: One verification command.
CheckStatus = Literal["passed", "failed"]

#: Values the step writes to the Status column of ``<feature>/tasks.md``.
PageStatus = Literal["dispatched", "verified", "completed", "incomplete", "failed", "skipped"]


class Readiness(TypedDict):
    status: ReadinessStatus
    integration: str | None
    reason: str | None


class MemberEntry(TypedDict):
    """One member of the ``members`` readiness report."""

    repo: str
    path: str
    tasks_file: str
    status: ReadinessStatus
    reason: NotRequired[str]
    integration: NotRequired[str]
    url: NotRequired[str]
    suggested_url: NotRequired[str]
    constitution: NotRequired[str]
    domain: NotRequired[str]
    communicates_with: NotRequired[list[str]]
    verify_only: NotRequired[bool]
    ready: NotRequired[bool]
    held_reason: NotRequired[str]
    participant: NotRequired[bool]


class CheckResult(TypedDict):
    name: str
    command: str
    expected_exit: int
    exit_code: int | None
    status: CheckStatus
    timed_out: bool
    duration: float
    log_tail: str


class VerificationOutcome(TypedDict):
    status: VerificationStatus
    commands: list[CheckResult]
    attempt: NotRequired[int]
    label: NotRequired[str]
    log: NotRequired[str]
    runs: NotRequired[int]
    reason: NotRequired[str]
    open_tasks: NotRequired[list[str]]


class MemberResult(TypedDict):
    repo: str
    wave: int | None
    tasks_file: str
    integration: str | None
    constitution: str | None
    governance: str | None
    status: ResultStatus
    exit_code: int | None
    attempts: NotRequired[int]
    dispatch_log: NotRequired[str]
    verification: NotRequired[VerificationOutcome | None]
    error: NotRequired[str]
    reason: NotRequired[str]
    timed_out: NotRequired[bool]
    blocked: NotRequired[bool]
    mode: NotRequired[Literal["verify-only"]]
    dispatch: NotRequired[Literal["external"]]
