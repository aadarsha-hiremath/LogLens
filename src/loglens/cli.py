"""Interactive incident investigation and independent handoff verification."""

import argparse
import base64
import json
import signal
import sys
from dataclasses import replace
from datetime import datetime
import sqlite3

from .evidence import commit, original, prepare, verify
from .package import read_package, view_value
from .model import Context, EventKey, Mode, Severity, View
from .query import Query, browse, check, first_ledger, utc

from .investigation import Cancellation, Session
from .parsing import valid_label, utc_microseconds
from .source import Cancelled, CaptureError, read_manifest

HELP = """Open a UTF-8 array of 2–5 local sources. Example entry:
{"alias":"A","path":"api.log","format":{"adapter":"delimited-text","version":1,
"fields":null,"fixed_offset":null,"request_namespace":"shop"}}
For jsonl, map timestamp, severity, component, message, trace_id and request_id
to distinct key names under fields. Use open --sources FILE to replace.
find [LITERAL] [--source A] [--severity ERROR] [--component api] [--start UTC] [--end UTC]
Repeat filters for alternatives. Literal is case sensitive. Bounds are inclusive and end in Z.
pivot trace VALUE | pivot request VALUE --namespace NAME --start UTC --end UTC
Pivots take --source and optional trace bounds. Reused IDs can match multiple events.
context ALIAS@BYTE [--seconds 0..60] [--lines 1..20] | context clear
view timed|unplaced | page next|previous | inspect KEY [--raw]
select KEY ... (replace selection, no keys clears) | export PATH [--excerpt KEY ...]
Export prints all shareable fields. Review, then type confirm or replace to allow overwrite.
help | quit. Exit 0 success, 2 invalid, 3 unverified, 4 operational failure, 130 cancelled."""
HINTS = {
    "selection_limit": "Select 1–200 eligible records for export. Use select with fewer keys to replace the selection.",
    "excerpt_limit": "Include fewer raw excerpts. The decoded limit is 8 MiB.",
    "invalid_range": "Enter inclusive UTC bounds in order, with the end at or after the start.",
    "invalid_request": "Supply a valid request ID, namespace and both UTC bounds.",
    "private_folder_required": "Choose a private local folder owned by your Windows account.",
    "protected_source": "Choose a destination separate from every source.",
    "outside_view": "Select unique event keys from the active view.",
    "source_count": "Specify two to five captured files.",
    "input_limit": "Use captures totaling at most 2 GiB.",
    "source_sharing_violation": "Close the process writing or replacing this capture and retry.",
    "source_missing": "Check the local binding and retry.",
    "source_unreadable": "Check read access and retry.",
    "duplicate_source_identity": "Bind distinct physical files.",
    "source_path_rejected": "Use a regular file on a local fixed volume without redirects or alternate streams.",
    "source_changed": "Capture a stable local copy and retry.",
    "manifest_unavailable": "Use a readable local UTF-8 sources file.",
    "invalid_manifest": "Use a UTF-8 array of alias, path and format objects.",
    "private_scratch_unavailable": "Check local private storage and permissions.",
    "scratch_space": "Free space on the private scratch volume and retry.",
    "scratch_cleanup_pending": "Close the session and retry so abandoned scratch can be recovered.",
    "no_parseable_events": "Check the chosen parsers and capture contents.",
}


def _safe(value):
    # Keep controls such as ANSI escapes out of human terminal output.
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in value)


def _error(error):
    alias = f" [{error.alias}]" if error.alias is not None else ""
    detail = HINTS.get(error.code, "Check the capture configuration and retry.")
    print(f"{error.code}{alias}: {detail}", file=sys.stderr)


def _progress(event):
    if event.stage == "cleanup_pending":
        _error(CaptureError("scratch_cleanup_pending"))
    elif event.processed is None:
        print(event.stage + (f" [{event.alias}]" if event.alias else ""), file=sys.stderr)
    elif event.processed == event.total or event.processed % (4 * 1024**2) == 0:
        print(f"{event.stage} [{event.alias}] {event.processed}/{event.total} bytes", file=sys.stderr)


def _json(value):
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")))


def _emit_snapshot(snapshot, jsonl):
    for source in snapshot.sources:
        summary = {"type": "source", "alias": source.binding.alias, "size_bytes": source.metadata.size,
                   "sha256": source.digest.hex(), "parsed": source.parsed, "rejected": source.rejected}
        if jsonl:
            _json(summary)
        else:
            print(f"{summary['alias']}: {summary['parsed']} accepted, {summary['rejected']} rejected, "
                  f"{summary['size_bytes']} bytes · {snapshot.strategy}")
        for diagnostic in source.diagnostics:
            print(f"{diagnostic.code} [{source.binding.alias}] line {diagnostic.line}, "
                  f"byte {diagnostic.byte_start} + {diagnostic.byte_length}", file=sys.stderr)


def _words(command):
    from ctypes import POINTER, WinDLL, byref, c_int
    from ctypes.wintypes import LPCWSTR, LPWSTR
    from ._windows import _free

    shell = WinDLL("shell32", use_last_error=True)
    parse = shell.CommandLineToArgvW
    parse.argtypes, parse.restype = (LPCWSTR, POINTER(c_int)), POINTER(LPWSTR)
    size = c_int()
    result = parse(command, byref(size))
    if not result:
        raise CaptureError("invalid_command", invalid=True)
    try:
        return result[:size.value]
    finally:
        _free(result)


def _key(text):
    alias, _, start = text.partition("@")
    check(valid_label(alias) and start.isascii() and start.isdigit() and len(start) <= 10, "invalid_key")
    return EventKey(alias, int(start))


def _bounds(text):
    if not text:
        return None
    check(text.endswith("Z") and utc_microseconds(text)[0] is not None, "invalid_utc")
    return datetime.fromisoformat(text)


def _options(args, allowed, multiple=()):
    check(len(args) % 2 == 0, "invalid_command")
    out = {}
    for key, value in zip(args[::2], args[1::2]):
        check(key.startswith("--") and key[2:] in allowed, "invalid_command")
        name = key[2:]
        if name in multiple:
            out.setdefault(name, []).append(value)
        else:
            check(name not in out, "duplicate_option")
            out[name] = value
    return out


def _scope(verb, args, current):
    if verb == "context":
        if args == ["clear"]:
            return replace(current, context=None)
        opts = _options(args[1:], ("seconds", "lines"))
        return replace(current, context=Context(_key(args[0]), **{k:int(v) for k,v in opts.items()}))
    values = {}
    allowed = ["source", "start", "end"]
    if verb == "pivot":
        check(args[0] in ("trace", "request"), "invalid_pivot")
        values.update(mode=Mode(args[0]), identifier=args[1])
        args = args[2:]
        allowed.append("namespace")
    else:
        if len(args) % 2:
            values["literal"] = args[0]
            args = args[1:]
        allowed.extend(("component", "severity"))
    opts = _options(args, allowed, ("source", "component", "severity"))
    return View(**values, start=_bounds(opts.get("start")), end=_bounds(opts.get("end")),
                namespace=opts.get("namespace"), sources=frozenset(opts.get("source", ())),
                components=frozenset(opts.get("component", ())),
                severities=frozenset(map(Severity, opts.get("severity", ()))))


def _row(row, full=False):
    e = row.event
    value = dict(type="event", key=f"{e.key.alias}@{e.key.byte_start}", source=e.key.alias, line=e.line,
                 byte_start=e.key.byte_start, byte_length=e.byte_length, utc=utc(e.utc), time_status=e.time_status,
                 severity=e.severity, message_preview=e.message, truncated=e.truncated, reasons=row.reasons)
    if full:
        value.update(type="inspection", original_time=e.original_time, severity_text=e.severity_text,
                     component=e.component, trace_id=e.trace, request_id=e.request, warnings=e.warnings,
                     sha256=e.digest.hex())
    return value


def _emit(ledger, unplaced, jsonl):
    page = ledger.batch
    section = "unplaced" if unplaced else "timed"
    scope = view_value(ledger.view, ledger._namespaces)
    if jsonl:
        _json(dict(type="page",section=section,shown=len(page.rows),more=page.more,view=scope))
    else:
        print(json.dumps(scope, ensure_ascii=True))
        if not page.rows:
            print(f"No {section} events.")
    for result in page.rows:
        row = _row(result)
        if jsonl:
            _json(row)
        else:
            print(row["utc"] or "Unplaced", row["key"], row["severity"], _safe(row["message_preview"]),
                  "…" if row["truncated"] else "", "+".join(row["reasons"]))
    for diagnostic in ledger.diagnostics:
        _json(dict(type="diagnostic",detail=diagnostic)) if jsonl else print(diagnostic)


def _run(session, options, active):
    def opened(path):
        page = session.open(read_manifest(path), cancellation=active, progress=_progress)
        _emit_snapshot(session.current, options.jsonl)
        return first_ledger(session.current, page)

    ledger = opened(options.sources)
    _emit(ledger, False, options.jsonl)
    unplaced, number = False, 0
    for line in sys.stdin:
        if not line.strip():
            continue
        active.requested = False
        try:
            verb, *args = _words(line.strip())
            keys = [r.event.key for r in ledger.selection]
            snap, view = session.current, ledger.view
            if verb == "quit":
                break
            if verb == "help":
                print(HELP, file=sys.stderr)
                continue
            if verb == "inspect" and args and args[1:] in ([], ["--raw"]):
                result = Query(snap, view, active).inspect(_key(args[0]))
                value = _row(result, True)
                if len(args) == 2:
                    value["original_utf8"] = original(snap, result.event, active).decode()
                _json(value)
                continue
            if verb == "select":
                selected = [_key(arg) for arg in args]
                check(len(selected) <= 200, "selection_limit")
                rows = Query(snap,view,active).matches(selected)
                check(len(rows) == len(selected), "outside_view")
                active.check()
                ledger._selected = {r.event.key:r for r in rows}
                _json(dict(type="selection",count=len(rows)))
                continue
            if verb == "export" and args:
                excerpts = _options(args[1:], ("excerpt",), ("excerpt",)).get("excerpt", [])
                preview = prepare(snap,view,keys,map(_key,excerpts),cancel=active,progress=_progress)
                document = json.loads(preview.payload)
                _json(dict(type="preview",package=document))
                for item in document["selection"]:
                    if "raw_b64" in item:
                        _json(dict(type="excerpt",alias=item["alias"],line=item["line_number"],
                                   original_utf8=base64.b64decode(item["raw_b64"]).decode("utf-8")))
                sys.stdout.flush()
                print("Review every field. Type confirm for a new file, replace to overwrite, or cancel.", file=sys.stderr)
                reply = next(sys.stdin, "").strip()
                if reply not in ("confirm","replace"):
                    raise Cancelled()
                commit(snap,view,keys,preview,args[0],overwrite=reply=="replace",cancel=active,progress=_progress)
                _json(dict(type="export",status="completed"))
                continue
            target, page, edge, previous = False, 0, None, False
            if verb == "open" and len(args)==2 and args[0]=="--sources":
                ledger = opened(args[1])
            else:
                if verb in ("find","pivot","context"):
                    view = _scope(verb,args,view)
                elif verb == "view" and args in (["timed"],["unplaced"]):
                    target = args == ["unplaced"]
                elif verb == "page" and args in (["next"],["previous"]):
                    previous = args == ["previous"]
                    check(number if previous else ledger.batch.more, "page_boundary")
                    edge = ledger.cursor(previous)
                    target, page = unplaced, number + (-1 if previous else 1)
                else:
                    raise CaptureError("invalid_command",invalid=True)
                _progress_stage = "search" if not edge else "page"
                print(_progress_stage, file=sys.stderr)
                ledger = browse(snap,view,keys,unplaced=target,edge=edge,previous=previous,cancel=active)
                if previous:
                    ledger.batch = replace(ledger.batch,more=True)
                if len(ledger.selection) < len(keys):
                    _json(dict(type="selection",removed=len(keys)-len(ledger.selection),count=len(ledger.selection)))
            unplaced, number = target, page
            _emit(ledger,unplaced,options.jsonl)
        except Cancelled:
            print("cancelled: Previous snapshot retained.", file=sys.stderr)
        except CaptureError as error:
            _error(error)
        except (ValueError, IndexError, OverflowError):
            _error(CaptureError("invalid_command"))
        except (OSError, sqlite3.Error):
            _error(CaptureError("operation_failed"))
    return 0


def _verify(options, cancel):
    paths = dict(options.bind)
    try:
        check(len(paths) == len(options.bind), "duplicate_binding")
        keys = verify(read_package(options.package), paths, cancel=cancel, progress=_progress)
        outcome, code = dict(status="verified",count=len(keys)), 0
    except CaptureError as error:
        operational = error.code in ("package_unavailable","private_scratch_unavailable","scratch_space",
                                     "scratch_cleanup_pending","capture_io_failed","sqlite_operation_failed")
        code = 4 if operational else 2 if error.invalid and error.code not in (
            "duplicate_source_identity","source_path_rejected","input_limit") else 3
        outcome = dict(status="unverified",reason=error.code,alias=error.alias)
    if options.json:
        _json(outcome)
    else:
        print(outcome["status"], outcome.get("reason",""),outcome.get("alias") or "")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog="loglens", description="Capture and browse local logs on Windows.")
    verbs = parser.add_subparsers(dest="verb", required=True)
    cmd = verbs.add_parser("investigate", help="Open a local capture and browse bounded pages.", epilog=HELP)
    cmd.add_argument("--sources", required=True, help="Path of the local source manifest.")
    cmd.add_argument("--jsonl", action="store_true", help="Emit UTF-8 JSON Lines to stdout.")
    replay = verbs.add_parser("verify", help="Check fingerprints and replay a v1 handoff.", epilog=HELP)
    replay.add_argument("package")
    replay.add_argument("--bind", nargs=2, action="append", default=[], metavar=("ALIAS","PATH"))
    replay.add_argument("--json", action="store_true")
    options = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    cancel = Cancellation()
    prior = signal.signal(signal.SIGINT, lambda *_: cancel.request())
    try:
        if options.verb == "verify":
            return _verify(options, cancel)
        with Session() as session:
            return _run(session, options, cancel)
    except Cancelled:
        print("cancelled", file=sys.stderr)
        return 130
    except CaptureError as error:
        _error(error)
        return 2 if error.invalid else 4
    except (OSError, sqlite3.Error):
        _error(CaptureError("operation_failed"))
        return 4
    finally:
        signal.signal(signal.SIGINT, prior)


if __name__ == "__main__":
    raise SystemExit(main())
