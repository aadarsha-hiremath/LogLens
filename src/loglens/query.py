"""Snapshot-scoped queries. Only bounded previews and one inspection leave the store."""
import hashlib
import heapq
from dataclasses import dataclass, replace
from datetime import timedelta

from .investigation import Cancellation, EVIDENCE_LIMIT, PAGE_SIZE, Rules
from .model import Diagnostic, Event, EventKey, Incident, Mode, Reason, Result, Severity, Source, View
from .parsing import EPOCH, REQUEST, Rejected, parse_record, valid_label, valid_trace
from .source import BLOCK, CaptureError, Framer, open_source
from .storage import PAGE_LIMIT, PREVIEW, interruptible


def check(condition, code):
    if not condition:
        raise CaptureError(code, invalid=True)


def instant(us):
    return None if us is None else EPOCH + timedelta(microseconds=us)


def micros(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


def utc(dt):
    return dt.isoformat(timespec="microseconds").replace("+00:00", "Z") if dt else None


def validate(view, aliases):
    check(view.sources <= aliases, "unknown_source")
    check(all(d is None or d.utcoffset() == timedelta(0) for d in (view.start, view.end)), "invalid_utc")
    check(not view.start or not view.end or view.start <= view.end, "invalid_range")
    check(len(view.literal) <= 4096 and not (view.component and view.components), "invalid_find")
    if view.mode == Mode.FIND:
        check(not view.identifier and view.namespace is None, "unexpected_pivot")
    else:
        check(not (view.literal or view.component or view.components or view.severities), "unexpected_find")
        if view.mode == Mode.TRACE:
            check(valid_trace(view.identifier) and view.namespace is None, "invalid_trace")
        else:
            check(view.mode == Mode.REQUEST and REQUEST.fullmatch(view.identifier) and
                  valid_label(view.namespace) and view.start and view.end, "invalid_request")
    if c := view.context:
        check(c.seconds is not None or c.lines is not None, "empty_context")
        check(c.seconds is None or type(c.seconds) is int and 0 <= c.seconds <= 60, "invalid_seconds")
        check(c.lines is None or type(c.lines) is int and 1 <= c.lines <= 20, "invalid_lines")


def order(result):
    e = result.event
    return e.utc is None, e.utc, e.key.alias, e.key.byte_start


def short(event):
    message = event.message.encode("utf-8")
    return replace(event, message=message[:PREVIEW].decode("utf-8", "ignore"), truncated=len(message) > PREVIEW,
                   original_time=None, component=None, severity_text=None)


@dataclass(frozen=True, slots=True)
class Boundary:
    generation: str
    view: View
    event: Event


@dataclass(frozen=True)
class Batch:
    rows: tuple[Result, ...]
    more: bool


def _event(alias, start, length, line, digest, original, us, status, level, severity,
           component, message, trace, request, warnings):
    note = "" if status == "recorded_offset" else status.replace("_", " ").capitalize()
    return Event(EventKey(alias, start), line, length, instant(us), original, Severity(severity),
                 component, message, trace, request, note, digest, level, warnings, False, status)


class Query(Rules):
    def __init__(self, snapshot, view=View(), cancel=None, *, prune=False):
        self.snapshot, self.view = snapshot, view
        self.cancel = cancel or Cancellation()
        self.cancel.check()
        self.db = getattr(snapshot.store, "db", None)
        self.index = {s.binding.alias: i for i, s in enumerate(snapshot.sources)}
        self._namespaces = {s.binding.alias: s.binding.profile.request_namespace for s in snapshot.sources}
        validate(view, self.index.keys())
        self.anchor = None
        if c := view.context:
            base = self.matches([c.anchor], full=True)
            if not base and prune:
                self.view = replace(view, context=None)
            else:
                check(base, "ineligible_anchor")
                self.anchor = base[0].event
                check(c.seconds is None or self.anchor.utc, "untimed_anchor")

    def _scan(self, keys=None):
        for i, source in enumerate(self.snapshot.sources):
            alias = source.binding.alias
            if self.view.sources and alias not in self.view.sources:
                continue
            if keys is not None and not any(k.alias == alias for k in keys):
                continue
            with (self.snapshot.store.path / f"capture-{i}.bin").open("rb") as file:
                for span in Framer(file, checkpoint=self.cancel.check):
                    if span.raw is None or keys is not None and EventKey(alias, span.start) not in keys:
                        continue
                    try:
                        p = parse_record(span.raw, source.binding.profile, span.line == 1)
                    except Rejected:
                        continue
                    yield _event(alias, span.start, span.length, span.line, hashlib.sha256(span.raw).digest(),
                                 p.original_time, p.utc_us, p.time_status, p.severity_text, p.severity,
                                 p.component, p.message, p.trace, p.request, p.warnings)

    def _lookup(self, keys):
        if self.db is None:
            yield from self._scan(keys)
            return
        with interruptible(self.db, self.cancel):
            for key in keys:
                self.cancel.check()
                row = self.db.execute("""SELECT length,line,digest,original_time,utc,time_status,
                    severity_text,severity,component,message,trace,request,warnings FROM events
                    WHERE source=? AND start=?""", (self.index.get(key.alias), key.byte_start)).fetchone()
                if row:
                    yield _event(key.alias, key.byte_start, *row[:-1], tuple(row[-1].split()))

    def _result(self, event, full=False):
        if self.view.sources and event.key.alias not in self.view.sources:
            return None
        reason = self._base(event, self.view)
        reasons = [reason] if reason else []
        if self.anchor and self.anchor.key != event.key:
            reasons.extend(self._neighbors(event, self.anchor, self.view.context))
        if reasons:
            return Result(event if full else short(event), tuple(reasons))

    def matches(self, keys, *, full=False):
        keys = set(keys)
        if not keys:
            return ()
        results = (self._result(e, full) for e in self._lookup(keys))
        return tuple(sorted(filter(None, results), key=order))

    def inspect(self, key):
        results = self.matches([key], full=True)
        check(results, "outside_view")
        return results[0]

    def _branches(self, unplaced):
        v, a, c = self.view, self.anchor, self.view.context
        where, args = [], []
        if v.mode == Mode.TRACE:
            where.append("trace=?")
            args.append(v.identifier)
        elif v.mode == Mode.REQUEST:
            where.append("namespace=? AND request=?")
            args.extend((v.namespace, v.identifier))
        else:
            for name, values in (("severity", v.severities), ("component", v.components or ([v.component] if v.component else []))):
                if values:
                    where.append(name + " IN (" + ",".join("?" for _ in values) + ")")
                    args.extend(values)
        for predicate, bound in (("utc>=?", v.start), ("utc<=?", v.end)):
            if bound:
                where.append(predicate)
                args.append(micros(bound))
        if v.literal:
            where.append("instr(message,?)>0")
            args.append(v.literal)
        if not unplaced or not (v.start or v.end):
            yield where, args
        if a:
            exclude = "NOT (source=? AND start=?)"
            identity = [self.index[a.key.alias], a.key.byte_start]
            if c.seconds is not None and not unplaced:
                delta, center = c.seconds * 1000000, micros(a.utc)
                yield [exclude, "utc BETWEEN ? AND ?"], identity + [center - delta, center + delta]
            if c.lines:
                yield [exclude, "source=? AND line BETWEEN ? AND ?"], identity + [identity[0], a.line-c.lines, a.line+c.lines]

    def _sql_page(self, unplaced, boundary, previous, size):
        columns = ["source", "start"] if unplaced else ["utc", "source", "start"]
        direction = ",".join(col + (" DESC" if previous else "") for col in columns)
        cols = ",".join(columns)
        keys = set()
        with interruptible(self.db, self.cancel):
            for where, args in self._branches(unplaced):
                where.append("utc IS NULL" if unplaced else "utc IS NOT NULL")
                if self.view.sources:
                    where.append("source IN (" + ",".join("?" for _ in self.view.sources) + ")")
                    args.extend(self.index[s] for s in self.view.sources)
                if boundary:
                    op = "<" if previous else ">"
                    where.append(f"({cols}) {op} (" + ",".join("?" for _ in columns) + ")")
                    args.extend(boundary)
                # Reading large messages in timestamp order causes random overflow-page reads.
                # Keep only keys in SQLite's bounded top-N sorter on literal scans.
                scan = " INDEXED BY sqlite_autoindex_events_1" if "instr(message,?)>0" in where else ""
                sql = f"SELECT {cols} FROM events{scan} WHERE {' AND '.join(where)} ORDER BY {direction} LIMIT ?"
                keys.update(self.db.execute(sql, [*args, size + 1]))
        chosen = sorted(keys, reverse=previous)[:size]
        aliases = tuple(self.index)
        return Batch(self.matches(EventKey(aliases[k[-2]], k[-1]) for k in chosen), len(keys) > size)

    def cursor(self, row):
        return Boundary(self.snapshot.generation, self.view, row.event)

    def page(self, unplaced=False, *, edge=None, previous=False, size=PAGE_SIZE):
        check(type(size) is int and 1 <= size <= PAGE_LIMIT, "invalid_page_size")
        self.cancel.check()
        def key(e):
            pair = self.index[e.key.alias], e.key.byte_start
            return pair if e.utc is None else (micros(e.utc), *pair)
        if edge is not None:
            check(isinstance(edge, Boundary) and edge.generation == self.snapshot.generation
                  and edge.view == self.view and (edge.event.utc is None) == unplaced
                  and edge.event.key.alias in self.index, "stale_cursor")
        boundary = key(edge.event) if edge else None
        components = self.view.components
        if self.db is not None and len(components) <= 256 and sum(len(v.encode()) for v in components) <= 65536:
            page = self._sql_page(unplaced, boundary, previous, size)
        else:
            def eligible():
                for event in self._stream():
                    if (event.utc is None) != unplaced:
                        continue
                    if boundary and (key(event) >= boundary if previous else key(event) <= boundary):
                        continue
                    if result := self._result(event):
                        yield result
            choose = heapq.nlargest if previous else heapq.nsmallest
            rows = choose(size + 1, eligible(), key=order)
            page = Batch(tuple(sorted(rows[:size], key=order)), len(rows) > size)
        self.cancel.check()
        return page

    def _stream(self):
        if self.db is None:
            yield from self._scan()
        else:
            aliases = tuple(self.index)
            for i, start in self.db.execute("SELECT source,start FROM events"):
                yield from self._lookup([EventKey(aliases[i], start)])

    def request_bounds(self):
        if self.db is not None:
            with interruptible(self.db, self.cancel):
                return tuple(instant(self.db.execute(f"SELECT {fn}(utc) FROM events WHERE utc IS NOT NULL").fetchone()[0])
                             for fn in ("min", "max"))
        first = last = None
        for event in self._scan():
            if event.utc:
                first = min(first or event.utc, event.utc)
                last = max(last or event.utc, event.utc)
        return first, last

    def diagnostics(self):
        if not self.anchor or not self.view.context.lines:
            return ()
        source = self.snapshot.sources[self.index[self.anchor.key.alias]]
        if not source.rejected:
            return ()
        try:
            return _neighbors(source, self.anchor, self.view.context.lines, self.cancel)
        except (CaptureError, OSError, ValueError):
            return ("Source context unavailable. Restore the unchanged original.",)


def _neighbors(source, anchor, radius, cancel):
    """Find the first requested LF boundary in reverse, then frame verified blocks."""
    with open_source(source.binding.path) as guard:
        def block(i):
            cancel.check()
            guard.file.seek(i * BLOCK)
            data = guard.file.read(BLOCK)
            if hashlib.sha256(data).digest() != source.block_digests[32*i:32*i+32]:
                raise CaptureError("source_changed")
            return data
        start = anchor.key.byte_start
        needed = radius + 1
        while start:
            i = (start - 1) // BLOCK
            prefix = block(i)[:start - i * BLOCK]
            pos = len(prefix)
            while needed and (pos := prefix.rfind(b"\n", 0, pos)) >= 0:
                needed -= 1
            start = i * BLOCK
            if not needed:
                start += pos + 1
                break

        class Reader:
            offset = start

            def read(self, _size):
                if self.offset >= source.metadata.size:
                    return b""
                i, skip = divmod(self.offset, BLOCK)
                data = block(i)[skip:]
                self.offset += len(data)
                return data

        first = max(1, anchor.line - radius)
        diagnostics = []
        for span in Framer(Reader(), checkpoint=cancel.check):
            line = span.line + first - 1
            try:
                if span.raw is None:
                    raise Rejected("record_too_large")
                parse_record(span.raw, source.binding.profile, line == 1)
            except Rejected as error:
                diagnostics.append(f"Rejected line {line} · byte {start + span.start} + {span.length} · {error} · unavailable for selection")
            if line == anchor.line + radius:
                break
        guard.verify(source.metadata.size)
        return tuple(diagnostics)


class Ledger(Rules):
    """A bounded presentation value. Rebuild on scope changes, never carry a DB handle."""
    def __init__(self, snapshot, page, view=View(), selection=(), diagnostics=(), anchor=None):
        self.generation, self.view, self.batch = snapshot.generation, view, page
        self.diagnostics, self.anchor = diagnostics, anchor
        self.current = None
        self._selected = {r.event.key: r for r in selection}
        sources = tuple(Source(s.binding.alias, s.binding.path.name, s.binding.profile.adapter,
                               s.binding.profile.request_namespace, s.metadata.size, s.parsed,
                               tuple(Diagnostic(d.line, d.byte_start, f"{d.code} · {d.byte_length} bytes") for d in s.diagnostics),
                               s.rejected) for s in snapshot.sources)
        self.incident = Incident("Local capture", sources, ())
        self._namespaces = {s.alias: s.namespace for s in sources}
        self.bounds = (None, None)

    @property
    def selection(self):
        return tuple(sorted(self._selected.values(), key=order))

    def cursor(self, previous):
        return Boundary(self.generation, self.view, self.batch.rows[0 if previous else -1].event)

    def includes(self, key):
        return key in self._selected

    def result(self, key):
        return next((r for r in self.batch.rows if r.event.key == key), None)

    def select(self, key, included):
        if not included:
            self._selected.pop(key, None)
            return True
        result = self.result(key)
        if not result or len(self._selected) >= EVIDENCE_LIMIT and key not in self._selected:
            return False
        self._selected[key] = result
        return True


def browse(snapshot, view, selected=(), *, unplaced=False, edge=None, previous=False, cancel=None, prune=False):
    query = Query(snapshot, view, cancel, prune=prune)
    batch = query.page(unplaced, edge=edge, previous=previous)
    selection = query.matches(selected)
    diagnostics = query.diagnostics()
    query.cancel.check()
    return Ledger(snapshot, batch, query.view, selection, diagnostics, short(query.anchor) if query.anchor else None)



def first_ledger(snapshot, page):
    """Reuse the capture transaction's already committed first page, including on dense stores."""
    rows = []
    for r in page.rows:
        status = r.time_status
        event = Event(EventKey(r.alias, r.byte_start), r.line, r.byte_length, instant(r.utc_us), None,
                      Severity(r.severity), None, r.message, r.trace, r.request, truncated=r.truncated, time_status=status,
                      time_note="" if status == "recorded_offset" else status.replace("_", " ").capitalize())
        rows.append(Result(event, (Reason.FIND,)))
    return Ledger(snapshot, Batch(tuple(rows), page.more))
