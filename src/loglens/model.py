from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Severity(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"
    UNKNOWN = "UNKNOWN"


class Reason(StrEnum):
    FIND = "find_match"
    TRACE = "exact_trace"
    REQUEST = "exact_request"
    NEARBY = "nearby_time"
    ADJACENT = "adjacent_source"


class Mode(StrEnum):
    FIND = "find"
    TRACE = "trace"
    REQUEST = "request"


@dataclass(frozen=True, slots=True)
class EventKey:
    alias: str
    byte_start: int


@dataclass(frozen=True, slots=True)
class Event:
    key: EventKey
    line: int
    byte_length: int
    utc: datetime | None
    original_time: str | None
    severity: Severity
    component: str | None
    message: str
    trace: str | None = None
    request: str | None = None
    time_note: str = ""
    digest: bytes = b""
    severity_text: str | None = None
    warnings: tuple[str, ...] = ()
    truncated: bool = False
    time_status: str = ""


@dataclass(frozen=True, slots=True)
class Diagnostic:
    line: int
    byte_start: int
    message: str


@dataclass(frozen=True, slots=True)
class Source:
    alias: str
    label: str
    format: str
    namespace: str | None
    size: int
    parsed: int
    diagnostics: tuple[Diagnostic, ...] = ()
    rejected: int = 0


@dataclass(frozen=True, slots=True)
class Incident:
    title: str
    sources: tuple[Source, ...]
    events: tuple[Event, ...]


@dataclass(frozen=True, slots=True)
class Context:
    anchor: EventKey
    seconds: int | None = None
    lines: int | None = None


@dataclass(frozen=True, slots=True)
class View:
    mode: Mode = Mode.FIND
    literal: str = ""
    sources: frozenset[str] = frozenset()
    severities: frozenset[Severity] = frozenset()
    component: str = ""
    start: datetime | None = None
    end: datetime | None = None
    identifier: str = ""
    namespace: str | None = None
    context: Context | None = None
    components: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Result:
    event: Event
    reasons: tuple[Reason, ...]
