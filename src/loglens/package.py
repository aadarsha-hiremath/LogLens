"""Closed, untrusted v1 handoffs. A package never supplies a filesystem path."""
import base64
import json
import re
from datetime import datetime

from .model import Context, EventKey, Mode, Reason, Severity, View
from .parsing import FIELD_NAMES, strict_json, valid_label
from .query import check, utc, validate
from .source import INPUT_LIMIT, RECORD_LIMIT, CaptureError, _profile, open_source

PACKAGE_LIMIT = 16 * 1024**2
RAW_LIMIT = 8 * 1024**2
ORDERING = "utc-alias-offset-v1"


def encode(document):
    return (json.dumps(document, ensure_ascii=False, allow_nan=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def format_value(profile):
    return dict(adapter=profile.adapter, version=1, fields=dict(zip(FIELD_NAMES, profile.fields)) if profile.fields else None,
                fixed_offset=profile.fixed_offset, request_namespace=profile.request_namespace)


def view_value(v, aliases):
    find = pivot = context = None
    if v.mode == Mode.FIND:
        find = dict(literal=v.literal or None, components=[v.component] if v.component else sorted(v.components),
                    severities=sorted(v.severities))
    else:
        pivot = dict(value=v.identifier, namespace=v.namespace)
    if c := v.context:
        context = dict(anchor=dict(alias=c.anchor.alias, byte_start=c.anchor.byte_start),
                       time_radius_seconds=c.seconds, line_radius=c.lines)
    return dict(mode=v.mode, source_aliases=sorted(v.sources or aliases), start_utc=utc(v.start), end_utc=utc(v.end),
                find=find, pivot=pivot, context=context, ordering=ORDERING)


def _fields(obj, names):
    check(isinstance(obj, dict) and obj.keys() == set(names.split()), "invalid_package_fields")


def _integer(n, lower, upper):
    check(type(n) is int and lower <= n <= upper, "invalid_package_number")
    return n


def _digest(text):
    check(isinstance(text, str) and re.fullmatch("[0-9a-f]{64}", text), "invalid_fingerprint")


def _strings(seq):
    check(isinstance(seq, list) and all(isinstance(s, str) for s in seq)
          and all(a < b for a, b in zip(seq, seq[1:])), "invalid_filter_list")
    return frozenset(seq)


def _date(text):
    if text is None:
        return None
    value = datetime.fromisoformat(text)
    check(utc(value) == text and text.endswith("Z"), "invalid_utc")
    return value


def row_key(item):
    return EventKey(item["alias"], item["byte_start"])


def decode_view(obj, sizes):
    _fields(obj, "mode source_aliases start_utc end_utc find pivot context ordering")
    check(obj["ordering"] == ORDERING, "unsupported_order")
    scope = _strings(obj["source_aliases"])
    check(scope and scope <= sizes.keys(), "unknown_source")
    find, pivot, c = obj["find"], obj["pivot"], obj["context"]
    mode, context = Mode(obj["mode"]), None
    args = {}
    if mode == Mode.FIND:
        _fields(find, "literal components severities")
        literal = find["literal"]
        check(pivot is None and (literal is None or isinstance(literal, str) and literal), "invalid_find")
        args = dict(literal=literal or "", components=_strings(find["components"]),
                    severities=frozenset(map(Severity, _strings(find["severities"]))))
    else:
        _fields(pivot, "value namespace")
        check(find is None and isinstance(pivot["value"], str), "invalid_pivot")
        args = dict(identifier=pivot["value"], namespace=pivot["namespace"])
    if c is not None:
        _fields(c, "anchor time_radius_seconds line_radius")
        _fields(c["anchor"], "alias byte_start")
        key = row_key(c["anchor"])
        check(key.alias in scope, "invalid_anchor")
        _integer(key.byte_start, 0, sizes[key.alias] - 1)
        context = Context(key, c["time_radius_seconds"], c["line_radius"])
    view = View(mode=mode, sources=scope, start=_date(obj["start_utc"]), end=_date(obj["end_utc"]),
                context=context, **args)
    validate(view, sizes.keys())
    return view


def decode(raw):
    check(len(raw) <= PACKAGE_LIMIT, "package_too_large")
    try:
        doc = strict_json(raw.decode("utf-8"), preserve_numbers=True)
        _fields(doc, "schema_version sources view selection")
        check(type(doc["schema_version"]) is int and doc["schema_version"] == 1, "unsupported_schema")
        sources, selection = doc["sources"], doc["selection"]
        check(isinstance(sources, list) and 2 <= len(sources) <= 5, "source_count")
        sizes, profiles = {}, {}
        for s in sources:
            _fields(s, "alias size_bytes sha256 format")
            alias = s["alias"]
            check(valid_label(alias) and alias not in sizes, "invalid_alias")
            sizes[alias] = _integer(s["size_bytes"], 0, INPUT_LIMIT)
            _digest(s["sha256"])
            try:
                profiles[alias] = _profile(s["format"])
            except ValueError as error:
                raise CaptureError("unsupported_or_invalid_format", invalid=True) from error
        check(sum(sizes.values()) <= INPUT_LIMIT and sorted(sizes) == list(sizes), "invalid_sources")
        view = decode_view(doc["view"], sizes)
        check(isinstance(selection, list) and 1 <= len(selection) <= 200, "selection_limit")
        base = {Mode.FIND: Reason.FIND, Mode.TRACE: Reason.TRACE, Mode.REQUEST: Reason.REQUEST}[view.mode]
        allowed = [base]
        if view.context:
            if view.context.seconds is not None:
                allowed.append(Reason.NEARBY)
            if view.context.lines is not None:
                allowed.append(Reason.ADJACENT)
        keys, total = set(), 0
        for item in selection:
            names = "alias byte_start byte_length line_number sha256 reasons"
            _fields(item, names + (" raw_b64" if "raw_b64" in item else ""))
            key = row_key(item)
            check(key.alias in view.sources and key not in keys, "invalid_selection")
            keys.add(key)
            size = sizes[key.alias]
            _integer(key.byte_start, 0, size - 1)
            length = _integer(item["byte_length"], 1, min(RECORD_LIMIT, size - key.byte_start))
            _integer(item["line_number"], 1, key.byte_start + 1)
            _digest(item["sha256"])
            reasons = item["reasons"]
            check(isinstance(reasons, list) and reasons and reasons == [r for r in allowed if r in reasons],
                  "invalid_reasons")
            if "raw_b64" in item:
                total += length
                check(total <= RAW_LIMIT, "excerpt_limit")
                data = item["raw_b64"]
                check(isinstance(data, str) and len(data) == 4 * ((length + 2) // 3), "invalid_excerpt")
                binary = base64.b64decode(data, validate=True)
                check(len(binary) == length and base64.b64encode(binary).decode() == data, "invalid_excerpt")
        return doc, profiles, view
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise CaptureError("malformed_package", invalid=True) from error


def read_package(path):
    try:
        with open_source(path) as guard:
            raw = guard.file.read(PACKAGE_LIMIT + 1)
            check(len(raw) <= PACKAGE_LIMIT, "package_too_large")
            guard.verify(len(raw))
            return raw
    except (OSError, ValueError) as error:
        raise CaptureError("package_unavailable") from error
