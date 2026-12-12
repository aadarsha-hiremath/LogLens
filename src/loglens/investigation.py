"""Capture transactions and shared investigation semantics."""

import shutil
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import uuid4

from .model import Context, Event, EventKey, Incident, Mode, Reason, Result, View
from .parsing import Rejected, parse_record
from .scratch import Scratch
from .source import (BLOCK, DIAGNOSTIC_LIMIT, INPUT_LIMIT, Cancelled, CapturedSource, CaptureError,
                     Diagnostic, Framer, admit_bindings, noop, open_source)
from .storage import PAGE_LIMIT, CaptureStore, DenseStore, SqliteStore, Writer, store_budget

PAGE_SIZE = 100
EVIDENCE_LIMIT = 200


class Rules:
    def _base(self, event: Event, view: View) -> Reason | None:
        if view.start is not None and (event.utc is None or event.utc < view.start):
            return None
        if view.end is not None and (event.utc is None or event.utc > view.end):
            return None
        if view.mode is Mode.TRACE:
            return Reason.TRACE if event.trace == view.identifier else None
        if view.mode is Mode.REQUEST:
            namespace = self._namespaces[event.key.alias]
            return Reason.REQUEST if event.request == view.identifier and namespace == view.namespace else None
        if (view.literal in event.message
                and (not view.severities or event.severity in view.severities)
                and (not view.component or event.component == view.component)
                and (not view.components or event.component in view.components)):
            return Reason.FIND
        return None

    @staticmethod
    def _neighbors(event: Event, anchor: Event, context: Context):
        if context.seconds is not None and event.utc is not None and anchor.utc is not None:
            if abs(event.utc - anchor.utc) <= timedelta(seconds=context.seconds):
                yield Reason.NEARBY
        if context.lines is not None and event.key.alias == anchor.key.alias:
            if abs(event.line - anchor.line) <= context.lines:
                yield Reason.ADJACENT

    def pivot(self, mode: Mode, event: Event) -> View:
        """Use the displayed source set and bounds for the exact pivot."""
        view = replace(self.view, mode=mode, literal="", severities=frozenset(), component="", components=frozenset(), context=None)
        if mode is Mode.TRACE and event.trace:
            return replace(view, identifier=event.trace, namespace=None)
        namespace = self._namespaces[event.key.alias]
        if mode is Mode.REQUEST and event.utc and event.request and namespace:
            start = view.start or self.bounds[0]
            end = view.end or self.bounds[1]
            return replace(view, identifier=event.request, namespace=namespace, start=start, end=end)
        raise ValueError("This event has no usable identifier for that pivot.")

    def reason_text(self, result: Result) -> str:
        view = self.view
        if view.literal:
            find = "Find match"
        else:
            predicates = view.sources or view.severities or view.component or view.components or view.start or view.end
            find = "Within filters" if predicates else "All messages"
        labels = {
            Reason.FIND: find, Reason.TRACE: "Exact trace", Reason.REQUEST: "Exact request",
            Reason.NEARBY: "Nearby time", Reason.ADJACENT: "Source context",
        }
        return " + ".join(labels[reason] for reason in result.reasons)


class Investigation(Rules):
    def __init__(self, incident: Incident):
        self.incident = incident
        self.view = View()
        self.current: EventKey | None = None
        self._selected: set[EventKey] = set()
        self._events = tuple(sorted(incident.events, key=self._order))
        timed = [e.utc for e in self._events if e.utc is not None]
        self.bounds = (timed[0], timed[-1]) if timed else (None, None)
        self._namespaces = {source.alias: source.namespace for source in incident.sources}
        self._results: dict[EventKey, Result] = {}
        self._sections: tuple[tuple[Result, ...], tuple[Result, ...]] = ((), ())
        self.apply(self.view)

    @staticmethod
    def _order(event: Event):
        return (event.utc is None, event.utc, event.key.alias, event.key.byte_start)

    def result(self, key: EventKey | None) -> Result | None:
        return self._results.get(key) if key is not None else None

    @property
    def selection(self) -> tuple[Result, ...]:
        return tuple(result for key, result in self._results.items() if key in self._selected)

    def includes(self, key: EventKey) -> bool:
        return key in self._selected

    def select(self, key: EventKey, included: bool) -> bool:
        if key not in self._results:
            return False
        if included:
            if key not in self._selected and len(self._selected) >= EVIDENCE_LIMIT:
                return False
            self._selected.add(key)
        else:
            self._selected.discard(key)
        return True

    def count(self, unplaced: bool) -> int:
        return len(self._sections[unplaced])

    def page(self, unplaced: bool, number: int) -> tuple[Result, ...]:
        start = max(0, number) * PAGE_SIZE
        return self._sections[unplaced][start : start + PAGE_SIZE]

    def apply(self, view: View) -> tuple[int, bool]:
        if view.start and view.end and view.start > view.end:
            raise ValueError("End UTC must be at or after Start UTC.")
        if view.mode is Mode.REQUEST and not (view.start and view.end and view.namespace):
            raise ValueError("Request matching requires a namespace and both UTC bounds.")
        scoped = tuple(e for e in self._events if not view.sources or e.key.alias in view.sources)
        direct = {e.key: (e, reason) for e in scoped if (reason := self._base(e, view)) is not None}
        context = view.context
        loses_anchor = context is not None and context.anchor not in direct
        if loses_anchor:
            view = replace(view, context=None)
            context = None
        anchor = direct[context.anchor][0] if context else None
        results = {}
        timed, unplaced = [], []
        for event in scoped:
            match = direct.get(event.key)
            reasons = [match[1]] if match else []
            if anchor and context and anchor.key != event.key:
                reasons.extend(self._neighbors(event, anchor, context))
            if reasons:
                result = Result(event, tuple(reasons))
                results[event.key] = result
                (timed if event.utc is not None else unplaced).append(result)
        removed = len(self._selected - results.keys())
        self._selected.intersection_update(results)
        if self.current not in results:
            self.current = None
        self._results = results
        self._sections = (tuple(timed), tuple(unplaced))
        self.view = view
        return removed, loses_anchor

class Cancellation:
    """One cooperative flag per synchronous operation."""

    def __init__(self):
        self.requested = False

    def request(self):
        self.requested = True

    def check(self):
        if self.requested:
            raise Cancelled()


@dataclass(frozen=True, slots=True)
class Progress:
    stage: str
    alias: str | None = None
    processed: int | None = None
    total: int | None = None


@dataclass(frozen=True, slots=True)
class Cursor:
    generation: str
    unplaced: bool
    key: tuple[int, ...]


class Snapshot:
    def __init__(self, stage, store, sources):
        self.stage, self.store, self.sources = stage, store, sources
        self.generation = uuid4().hex

    @property
    def strategy(self):
        return self.store.strategy

    def cursor(self, row):
        return Cursor(self.generation, row.utc_us is None, row.key)

    def page(self, unplaced=False, cursor=None, *, size=PAGE_SIZE, previous=False, cancellation=None):
        if type(size) is not int or not 1 <= size <= PAGE_LIMIT:
            raise CaptureError("invalid_page_size", invalid=True)
        if cursor is not None and (cursor.generation != self.generation or cursor.unplaced != unplaced):
            raise CaptureError("stale_cursor", invalid=True)
        cancel = cancellation or Cancellation()
        cancel.check()
        try:
            page = self.store.page(unplaced, cursor.key if cursor else None, size, previous, cancel)
        except (OSError, sqlite3.Error) as error:
            raise CaptureError("page_read_failed") from error
        cancel.check()  # Page publication claim.
        return page

    def close(self):
        try:
            self.store.close()
        finally:
            self.stage.close()


class Session:
    """Own one current snapshot and the scratch stages for its replacements."""

    def __init__(self, *, scratch_parent=None, chunk_size=BLOCK, soft_pages=None):
        self.current = None
        self.chunk_size, self.soft_pages = chunk_size, soft_pages
        self.scratch = Scratch(scratch_parent)

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def close(self):
        try:
            if self.current is not None:
                current, self.current = self.current, None
                current.close()
        finally:
            self.scratch.close()

    def open(self, bindings, *, cancellation=None, progress=noop):
        cancel = cancellation or Cancellation()
        bindings = admit_bindings(bindings)
        cancel.check()
        with ExitStack() as originals:
            guards, identities, total = [], set(), 0
            for binding in bindings:
                progress(Progress("validate", binding.alias))
                cancel.check()
                try:
                    guard = originals.enter_context(open_source(binding.path))
                except OSError as error:
                    codes = {2: "source_missing", 3: "source_missing", 5: "source_unreadable",
                             32: "source_sharing_violation", 33: "source_sharing_violation"}
                    raise CaptureError(codes.get(error.winerror, "source_unreadable"), binding.alias) from error
                except ValueError as error:
                    raise CaptureError("source_path_rejected", binding.alias, invalid=True) from error
                meta = guard.initial
                if meta.identity in identities:
                    raise CaptureError("duplicate_source_identity", binding.alias, invalid=True)
                identities.add(meta.identity)
                total += meta.size
                if total > INPUT_LIMIT:
                    raise CaptureError("input_limit", binding.alias, invalid=True)
                guards.append(guard)
            cancel.check()
            try:
                stage = self.scratch.stage()
            except (OSError, ValueError) as error:
                raise CaptureError("private_scratch_unavailable") from error
            store = None
            try:
                try:
                    progress(Progress("index"))
                    writer = Writer(stage, total, cancel, soft_pages=self.soft_pages)
                    try:
                        sources = self._scan(bindings, guards, cancel, progress, writer=writer)
                        writer.finish()
                    finally:
                        writer.close()
                    store = SqliteStore(stage.path / "store.db", sources)
                except DenseStore:
                    cancel.check()
                    stage.clear()
                    if total + 4 * 1024**2 > min(store_budget(total), shutil.disk_usage(stage.path).free):
                        raise CaptureError("scratch_space")
                    progress(Progress("fallback"))
                    sources = self._scan(bindings, guards, cancel, progress, copy_dir=stage.path)
                    store = CaptureStore(stage, sources)
                if not any(source.parsed for source in sources):
                    raise CaptureError("no_parseable_events")
                candidate = Snapshot(stage, store, sources)
                progress(Progress("first_page"))
                first = candidate.page(cancellation=cancel)
                for binding, guard, captured in zip(bindings, guards, sources, strict=True):
                    cancel.check()
                    self._check_guard(binding, guard, captured.metadata.size)
                cancel.check()  # Publication claim. An interrupt after this check is late.
            except BaseException as error:
                try:
                    if store is not None:
                        store.close()
                finally:
                    stage.close()
                if isinstance(error, sqlite3.Error):
                    raise CaptureError("sqlite_operation_failed") from error
                if isinstance(error, OSError):
                    raise CaptureError("capture_io_failed") from error
                raise
            old, self.current = self.current, candidate
        if old is not None:
            try:
                old.close()
            except (CaptureError, sqlite3.Error):
                self.scratch.residual = True
                progress(Progress("cleanup_pending"))
        return first

    @staticmethod
    def _check_guard(binding, guard, size):
        try:
            guard.verify(size)
        except (OSError, ValueError, CaptureError) as error:
            raise CaptureError("source_changed", binding.alias) from error

    def _scan(self, bindings, guards, cancel, progress, *, writer=None, copy_dir=None):
        sources = []
        for index, (binding, guard) in enumerate(zip(bindings, guards, strict=True)):
            cancel.check()
            guard.file.seek(0)
            source = self._scan_source(index, binding, guard, cancel, progress, writer, copy_dir)
            sources.append(source)
            if writer is not None:
                writer.source(index, source)
        return tuple(sources)

    def _scan_source(self, index, binding, guard, cancel, progress, writer, copy_dir):
        stage = "copy" if copy_dir is not None else "capture"
        total = guard.initial.size

        def observed(size):
            if size > total:
                raise CaptureError("source_changed", binding.alias)
            progress(Progress(stage, binding.alias, size, total))
            cancel.check()

        parsed_count = rejected_count = 0
        diagnostics = []
        observed(0)
        try:
            with ExitStack() as resources:
                output = resources.enter_context((copy_dir / f"capture-{index}.bin").open("xb")) if copy_dir else None
                framer = Framer(guard.file, chunk_size=self.chunk_size, checkpoint=cancel.check,
                                on_block=observed, copy=output)
                for span in framer:
                    try:
                        if span.raw is None:
                            raise Rejected("record_too_large")
                        parsed = parse_record(span.raw, binding.profile, span.line == 1)
                    except Rejected as error:
                        rejected_count += 1
                        if len(diagnostics) < DIAGNOSTIC_LIMIT:
                            diagnostics.append(Diagnostic(span.line, span.start, span.length, str(error)))
                        continue
                    parsed_count += 1
                    if writer is not None:
                        writer.row(index, span, parsed, binding.profile)
        except OSError as error:
            raise CaptureError("capture_io_failed", binding.alias) from error
        self._check_guard(binding, guard, framer.size)
        return CapturedSource(binding, guard.initial, framer.digest.digest(), bytes(framer.block_digests),
                              parsed_count, rejected_count, tuple(diagnostics))
