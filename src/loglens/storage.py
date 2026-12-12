"""Immutable SQLite and dense-capture stages with bounded keyset pages."""

import hashlib
import heapq
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .parsing import Rejected, parse_record
from .source import Cancelled, CaptureError, Framer

SQLITE_PAGE = 4096
MIB = 1024 ** 2
PAGE_LIMIT = 200
PREVIEW = 512

SCHEMA = (
    """CREATE TABLE sources (
      id INTEGER PRIMARY KEY, alias TEXT NOT NULL UNIQUE COLLATE BINARY, size INTEGER NOT NULL,
      sha256 BLOB NOT NULL, block_digests BLOB NOT NULL, format TEXT NOT NULL,
      parsed INTEGER NOT NULL, rejected INTEGER NOT NULL, diagnostics TEXT NOT NULL
    )""",
    """CREATE TABLE events (
      source INTEGER NOT NULL, start INTEGER NOT NULL, length INTEGER NOT NULL, line INTEGER NOT NULL,
      digest BLOB NOT NULL, original_time TEXT, utc INTEGER, time_status TEXT NOT NULL,
      severity_text TEXT, severity TEXT NOT NULL, component TEXT, message TEXT NOT NULL,
      trace TEXT, request TEXT, namespace TEXT, warnings TEXT NOT NULL,
      PRIMARY KEY (source, start), UNIQUE (source, line)
    ) WITHOUT ROWID""",
    "CREATE INDEX timed_order ON events(utc, source, start) WHERE utc IS NOT NULL",
    "CREATE INDEX trace_order ON events(trace, utc, source, start) WHERE trace IS NOT NULL",
    """CREATE INDEX request_order ON events(namespace, request, utc, source, start)
       WHERE namespace IS NOT NULL AND request IS NOT NULL AND utc IS NOT NULL""",
)


class DenseStore(Exception):
    pass


@dataclass(frozen=True, slots=True)
class PageRow:
    key: tuple[int, ...]
    alias: str
    byte_start: int
    byte_length: int
    line: int
    utc_us: int | None
    time_status: str
    severity: str
    message: str
    truncated: bool
    trace: str | None
    request: str | None


@dataclass(frozen=True, slots=True)
class Page:
    rows: tuple[PageRow, ...]
    more: bool


def store_budget(input_size):
    return 4 * input_size + 64 * MIB


@contextmanager
def interruptible(db, cancel):
    db.set_progress_handler(lambda: int(cancel.requested), 1000)
    try:
        cancel.check()
        yield
    except sqlite3.OperationalError as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and cancel.requested:
            raise Cancelled() from error
        raise
    finally:
        db.set_progress_handler(None, 0)


@contextmanager
def staged_write():
    try:
        yield
    except sqlite3.OperationalError as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise DenseStore() from error
        raise


def connection(path: Path, *, readonly=False):
    db = sqlite3.connect(path.as_uri() + ("?mode=ro" if readonly else "?mode=rwc"), uri=True, autocommit=True)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        if db.execute("PRAGMA temp_store").fetchone() != (2,):
            raise CaptureError("sqlite_temp_unavailable")
        db.execute("PRAGMA cache_size=-16384")
        if readonly:
            db.execute("PRAGMA query_only=ON")
        return db
    except BaseException:
        db.close()
        raise


class Writer:
    def __init__(self, stage, input_size, cancel, *, soft_pages=None):
        self.path = stage.path / "store.db"
        with staged_write():
            self.db = connection(self.path)
        self.cancel = cancel
        # Reserve at least half of the store for a rollback journal and its framing.
        hard_pages = (store_budget(input_size) - 8 * MIB) // (2 * SQLITE_PAGE)
        self.soft_pages = hard_pages - 128 if soft_pages is None else min(soft_pages, hard_pages - 128)
        self.batch = []
        self.batch_bytes = 0
        try:
            with staged_write(), interruptible(self.db, cancel):
                self.db.execute(f"PRAGMA page_size={SQLITE_PAGE}")
                if self.db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                    raise CaptureError("sqlite_journal_unavailable")
                if self.db.execute(f"PRAGMA max_page_count={hard_pages}").fetchone() != (hard_pages,):
                    raise CaptureError("sqlite_quota_unavailable")
                self.db.execute("BEGIN")
                for statement in SCHEMA:
                    self.db.execute(statement)
        except BaseException:
            self.close()
            raise

    def row(self, source, span, parsed, profile):
        size = span.length + 256
        if len(self.batch) >= 1024 or self.batch_bytes + size > 4 * MIB:
            self.flush()
        self.batch.append((source, span.start, span.length, span.line, hashlib.sha256(span.raw).digest(),
                           parsed.original_time, parsed.utc_us, parsed.time_status, parsed.severity_text,
                           parsed.severity.value, parsed.component, parsed.message, parsed.trace,
                           parsed.request, profile.request_namespace, " ".join(parsed.warnings)))
        self.batch_bytes += size

    def flush(self):
        if not self.batch:
            return
        with staged_write(), interruptible(self.db, self.cancel):
            if self.db.execute("PRAGMA page_count").fetchone()[0] >= self.soft_pages:
                raise DenseStore()
            self.db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", self.batch)
        self.batch.clear()
        self.batch_bytes = 0

    def source(self, index, captured):
        self.flush()
        with staged_write(), interruptible(self.db, self.cancel):
            self.db.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?)", (
                index, captured.binding.alias, captured.metadata.size, captured.digest, captured.block_digests,
                json.dumps(asdict(captured.binding.profile)), captured.parsed, captured.rejected,
                json.dumps([asdict(item) for item in captured.diagnostics]),
            ))

    def finish(self):
        self.flush()
        with staged_write(), interruptible(self.db, self.cancel):
            self.db.execute("COMMIT")

    def close(self):
        try:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
        finally:
            self.batch.clear()
            self.db.close()


class SqliteStore:
    strategy = "sqlite"

    def __init__(self, path, sources):
        self.db = connection(path, readonly=True)
        self.sources = sources

    def close(self):
        self.db.close()

    def page(self, unplaced, cursor, size, previous, cancel):
        cols = "source, start" if unplaced else "utc, source, start"
        time_test = "utc IS NULL" if unplaced else "utc IS NOT NULL"
        comparison, order = ("<", " DESC") if previous else (">", "")
        args = []
        after = ""
        if cursor is not None:
            placeholders = ",".join("?" for _ in cursor)
            after = f" AND ({cols}) {comparison} ({placeholders})"
            args.extend(cursor)
        args.append(size + 1)
        direction = ", ".join(col + order for col in cols.split(", "))
        with interruptible(self.db, cancel):
            rows = self.db.execute(f"""
                SELECT utc, source, start, length, line, time_status, severity,
                       substr(CAST(message AS BLOB), 1, {PREVIEW}), length(CAST(message AS BLOB)), trace, request
                FROM events WHERE {time_test}{after} ORDER BY {direction} LIMIT ?
            """, args).fetchall()
        results = []
        for utc, source, start, length, line, status, severity, preview, total, trace, request in rows[:size]:
            key = (source, start) if unplaced else (utc, source, start)
            results.append(PageRow(key, self.sources[source].binding.alias, start, length, line, utc,
                                   status, severity, preview.decode("utf-8", errors="ignore"), total > PREVIEW, trace, request))
        return Page(tuple(reversed(results) if previous else results), len(rows) > size)


class CaptureStore:
    strategy = "capture"

    def __init__(self, stage, sources):
        self.path, self.sources = stage.path, sources

    def close(self):
        pass  # File handles belong to a scan, not the snapshot lifetime.

    def page(self, unplaced, cursor, size, previous, cancel):
        choose = heapq.nlargest if previous else heapq.nsmallest
        rows = choose(size + 1, self._rows(unplaced, cursor, previous, cancel), key=lambda row: row.key)
        results = rows[:size]
        return Page(tuple(reversed(results) if previous else results), len(rows) > size)

    def _rows(self, unplaced, cursor, previous, cancel):
        for index, source in enumerate(self.sources):
            with (self.path / f"capture-{index}.bin").open("rb") as file:
                for span in Framer(file, checkpoint=cancel.check):
                    if span.raw is None:
                        continue
                    try:
                        parsed = parse_record(span.raw, source.binding.profile, span.line == 1)
                    except Rejected:
                        continue
                    if (parsed.utc_us is None) != unplaced:
                        continue
                    key = (index, span.start) if unplaced else (parsed.utc_us, index, span.start)
                    if cursor is not None and (key >= cursor if previous else key <= cursor):
                        continue
                    encoded = parsed.message.encode("utf-8")
                    yield PageRow(key, source.binding.alias, span.start, span.length, span.line, parsed.utc_us,
                                  parsed.time_status, parsed.severity.value, encoded[:PREVIEW].decode("utf-8", errors="ignore"),
                                  len(encoded) > PREVIEW, parsed.trace, parsed.request)
