"""The two version-one capture profiles and exact UTC conversion."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from .model import Severity

FIELD_NAMES = ("timestamp", "severity", "component", "message", "trace_id", "request_id")
DEFAULT_FIELDS = ("ts", "level", "service", "msg", "trace_id", "request_id")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")
TRACE = re.compile(r"[0-9a-f]{32}\Z")
REQUEST = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
OFFSET = re.compile(r"[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})?\Z")
SURROGATE = re.compile(r"[\ud800-\udfff]")
STRUCTURE = re.compile(r'["{}\[\]]')
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
SEVERITIES = {level.value: level for level in Severity}


class Rejected(ValueError):
    """A static reason code safe for operational diagnostics."""


@dataclass(frozen=True, slots=True)
class Profile:
    adapter: str
    fields: tuple[str, ...] | None
    fixed_offset: str | None = None
    request_namespace: str | None = None

    def __post_init__(self):
        if self.adapter == "jsonl":
            if (not isinstance(self.fields, tuple) or len(self.fields) != 6
                    or any(not isinstance(k, str) or not k or SURROGATE.search(k) for k in self.fields)
                    or len(set(self.fields)) != 6):
                raise ValueError("invalid_field_map")
        elif self.adapter != "delimited-text" or self.fields is not None:
            raise ValueError("unsupported_format")
        if self.fixed_offset is not None and not valid_offset(self.fixed_offset):
            raise ValueError("invalid_fixed_offset")
        if self.request_namespace is not None and not valid_label(self.request_namespace):
            raise ValueError("invalid_namespace")


@dataclass(frozen=True, slots=True)
class Parsed:
    original_time: str | None
    utc_us: int | None
    time_status: str
    severity_text: str | None
    severity: Severity
    component: str | None
    message: str
    trace: str | None
    request: str | None
    warnings: tuple[str, ...]


def valid_label(value):
    return isinstance(value, str) and LABEL.fullmatch(value) is not None


def valid_offset(value):
    return isinstance(value, str) and value != "-00:00" and OFFSET.fullmatch(value) is not None


def valid_trace(value):
    return TRACE.fullmatch(value) is not None and value != "0" * 32


def utc_microseconds(text, offset=None):
    if text is None or text == "":
        return None, "missing"
    match = STAMP.fullmatch(text)
    if not match:
        return None, "invalid_or_unsupported"
    suffix = match[1]
    if suffix not in (None, "Z") and not valid_offset(suffix):
        return None, "invalid_or_unsupported"
    try:
        instant = datetime.fromisoformat(text)
        if suffix is None:
            if offset is None:
                return None, "offset_required"
            instant = datetime.fromisoformat(text + offset)
        delta = instant.astimezone(UTC) - EPOCH
    except (ValueError, OverflowError):
        return None, "invalid_or_unsupported"
    return ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds,
            "recorded_offset" if suffix is not None else "assumed_offset")


def strict_json(text, *, preserve_numbers=False):
    depth = position = 0
    while match := STRUCTURE.search(text, position):
        char = match[0]
        position = match.end()
        if char == '"':
            value, position = json.decoder.scanstring(text, position, True)
            if SURROGATE.search(value):
                raise Rejected("invalid_unicode_scalar")
        elif char in "{[":
            depth += 1
            if depth > 64:
                raise Rejected("json_depth")
        else:
            depth -= 1
            if depth < 0:
                raise Rejected("invalid_json")
    numbers = {} if preserve_numbers else {"parse_int": _ignore_number, "parse_float": _ignore_number}
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_nonfinite, **numbers)


_NUMBER = object()


def _ignore_number(_token):
    return _NUMBER


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Rejected("duplicate_json_key")
    return result


def _nonfinite(_value):
    raise Rejected("nonfinite_json")


def _json_fields(text, fields, warnings):
    try:
        value = strict_json(text)
    except (json.JSONDecodeError, RecursionError) as error:
        raise Rejected("invalid_json") from error
    if not isinstance(value, dict):
        raise Rejected("expected_json_object")
    result = []
    for field, key in zip(FIELD_NAMES, fields, strict=True):
        item = value.get(key)
        if key in value and not isinstance(item, str):
            warnings.append(f"invalid_type:{field}")
            item = None
        result.append(item)
    return result


def _line_fields(text, warnings):
    parts = text.split(" | ", 3)
    if len(parts) != 4:
        raise Rejected("expected_four_fields")
    time, level, component, message = parts
    cursor, previous = message, -1
    values = [None, None]
    while True:
        token, space, rest = cursor.partition(" ")
        name, equals, value = token.partition("=")
        if name not in ("trace_id", "request_id"):
            break
        slot = 0 if name == "trace_id" else 1
        valid = valid_trace(value) if slot == 0 else REQUEST.fullmatch(value) is not None
        if slot <= previous or not (equals and space and valid and rest.strip()):
            warnings.append("invalid_identifier_prefix")
            return time, level, component or None, message, None, None
        values[slot] = value
        cursor, previous = rest, slot
    return time, level, component or None, cursor, *values


def parse_record(raw: bytes, profile: Profile, first: bool) -> Parsed:
    if raw.endswith(b"\n"):
        raw = raw[:-2] if raw.endswith(b"\r\n") else raw[:-1]
    try:
        text = raw.decode("utf-8-sig" if first and raw.startswith(b"\xef\xbb\xbf") else "utf-8")
    except UnicodeDecodeError as error:
        raise Rejected("invalid_utf8") from error
    warnings = []
    if profile.adapter == "jsonl":
        time, level, component, message, trace, request = _json_fields(text, profile.fields, warnings)
    else:
        time, level, component, message, trace, request = _line_fields(text, warnings)
    if message is None or not message.strip():
        raise Rejected("missing_message")
    micros, status = utc_microseconds(time, profile.fixed_offset)
    if status != "recorded_offset":
        warnings.append(f"time:{status}")
    if trace is not None and not valid_trace(trace):
        warnings.append("invalid_trace_id")
        trace = None
    if request is not None and REQUEST.fullmatch(request) is None:
        warnings.append("invalid_request_id")
        request = None
    return Parsed(time, micros, status, level, SEVERITIES.get(level.upper() if level else "", Severity.UNKNOWN),
                  component, message, trace, request, tuple(warnings))
