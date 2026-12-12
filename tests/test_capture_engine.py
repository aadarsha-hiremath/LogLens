import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from loglens.investigation import Cancellation, Session
from loglens.parsing import DEFAULT_FIELDS, FIELD_NAMES, Profile, parse_record
from loglens.source import Binding, Cancelled, CaptureError, Guard, INPUT_LIMIT, RECORD_LIMIT, open_source, read_manifest
from loglens.storage import Writer, connection

JSON_PROFILE = Profile("jsonl", DEFAULT_FIELDS)
TEXT_PROFILE = Profile("delimited-text", None, request_namespace="checkout")


@unittest.skipUnless(os.name == "nt", "Windows capture boundary")
class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = self.root / "A capture.jsonl"
        self.b = self.root / "β capture.log"
        self.a.write_bytes(b'{"ts":"2026-01-18T01:00:01+01:00","msg":"A1"}\n'
                           b'{"ts":"2026-01-18T00:00:00.000001Z","msg":"A2"}\n')
        self.b.write_bytes(b"2026-01-18T00:00:01Z | INFO | api | B1\r\n | WARN | api | B2")

    def bindings(self):
        return (Binding("A", self.a, JSON_PROFILE), Binding("B", self.b, TEXT_PROFILE))

    def _manifest(self):
        path = self.root / "my manifest.json"
        profile = lambda kind, fields: {"adapter": kind, "version": 1, "fields": fields,
                                         "fixed_offset": None, "request_namespace": None}
        with path.open("w", encoding="utf-8") as file:
            json.dump([
                {"alias": "A", "path": self.a.name, "format": profile("jsonl", dict(zip(FIELD_NAMES, DEFAULT_FIELDS)))},
                {"alias": "B", "path": self.b.name, "format": profile("delimited-text", None)},
            ], file)
        return path

    def test_mixed_order_source_hashes_and_paged_previous(self):
        with Session(scratch_parent=self.root, chunk_size=13) as session:
            page = session.open(self.bindings()[::-1])
            snapshot = session.current
            self.assertEqual(snapshot.strategy, "sqlite")
            self.assertEqual([r.message for r in page.rows], ["A2", "A1", "B1"])
            self.assertEqual(snapshot.page(True).rows[0].message, "B2")
            first = snapshot.page(size=2)
            tail = snapshot.page(cursor=snapshot.cursor(first.rows[-1]), size=2)
            self.assertEqual([r.message for r in tail.rows], ["B1"])
            self.assertEqual(snapshot.page(cursor=snapshot.cursor(tail.rows[0]), size=2, previous=True).rows, first.rows)
            for source in snapshot.sources:
                self.assertEqual(source.digest, hashlib.sha256(source.binding.path.read_bytes()).digest())
            for row in page.rows:
                path = self.a if row.alias == "A" else self.b
                raw = path.read_bytes()[row.byte_start:row.byte_start + row.byte_length]
                digest = snapshot.store.db.execute("SELECT digest FROM events WHERE source=? AND start=?",
                                                   (row.key[-2], row.byte_start)).fetchone()[0]
                self.assertEqual(digest, hashlib.sha256(raw).digest())
            self.assertEqual(snapshot.store.db.execute("PRAGMA temp_store").fetchone(), (2,))
            plans = snapshot.store.db.execute("EXPLAIN QUERY PLAN SELECT utc FROM events WHERE utc IS NOT NULL "
                                              "ORDER BY utc, source, start LIMIT 5").fetchall()
            self.assertIn("timed_order", plans[0][-1])
            stage = snapshot.stage.path
        self.assertFalse(stage.exists())

    def test_bad_lines_sample_cap_and_raw_source_digest(self):
        raw = b"\xff\n" + b"\n" * 110 + b"x" * RECORD_LIMIT + b"\n" + b'{"msg":"recovered"}'
        self.a.write_bytes(raw)
        with Session(scratch_parent=self.root) as session:
            session.open(self.bindings())
            source = session.current.sources[0]
            self.assertEqual((source.parsed, source.rejected, len(source.diagnostics)), (1, 112, 100))
            self.assertEqual(source.diagnostics[0].code, "invalid_utf8")
            self.assertEqual(source.digest, hashlib.sha256(raw).digest())
            row = session.current.page(True).rows[0]
            self.assertEqual((row.message, row.line, row.byte_start), ("recovered", 113, len(raw) - 19))

    def test_admission_limits_and_changed_source_leave_old_snapshot_usable(self):
        with Session(scratch_parent=self.root) as session:
            page = session.open(self.bindings())
            first, second = self.bindings()
            original = session.current
            for invalid in ((first,), (first,) * 6):
                with self.assertRaisesRegex(CaptureError, "source_count"):
                    session.open(invalid)
            metadata = Guard.metadata

            def oversized(guard):
                return replace(metadata(guard), size=INPUT_LIMIT)

            with patch.object(Guard, "metadata", oversized):
                with self.assertRaisesRegex(CaptureError, "input_limit"):
                    session.open((first, second))

            source = self.a.read_bytes()
            self.a.unlink()
            with self.assertRaisesRegex(CaptureError, "source_missing"):
                session.open((first, second))
            self.a.write_bytes(source)
            observations = 0

            def truncated_during_read(guard):
                nonlocal observations
                observations += 1
                actual = metadata(guard)
                return replace(actual, size=actual.size - 1) if observations > 2 else actual

            with patch.object(Guard, "metadata", truncated_during_read):
                with self.assertRaisesRegex(CaptureError, "source_changed"):
                    session.open((first, second))
            self.assertIs(session.current, original)
            self.assertEqual(session.current.page(), page)
            self.assertEqual(session.open((first, second)), page)

    def test_refuses_scratch_with_inherited_access(self):
        path = self.root / "LogLens-scratch-v1"
        path.mkdir()
        with self.assertRaisesRegex(CaptureError, "private_scratch_unavailable"):
            Session(scratch_parent=self.root)
        self.assertEqual(list(path.iterdir()), [])

    def test_duplicate_hard_link_and_distinct_equal_bytes(self):
        other = self.root / "alias.jsonl"
        os.link(self.a, other)
        with Session(scratch_parent=self.root) as session:
            with self.assertRaisesRegex(CaptureError, "duplicate_source_identity"):
                session.open((self.bindings()[0], Binding("other", other, JSON_PROFILE)))
            other.unlink()
            other.write_bytes(self.a.read_bytes())
            page = session.open((self.bindings()[0], Binding("other", other, JSON_PROFILE)))
            self.assertEqual([row.alias for row in page.rows], ["A", "other", "A", "other"])

    def test_guard_denies_ordinary_writes_and_replacement(self):
        incoming = self.root / "replacement.jsonl"
        incoming.write_bytes(b"replacement")
        before = self.a.read_bytes()
        with open_source(self.a) as held:
            with self.assertRaises(OSError):
                self.a.open("r+b")
            with self.assertRaises(OSError):
                os.replace(incoming, self.a)
            held.verify(len(before))
        self.assertEqual(self.a.read_bytes(), before)
        with self.a.open("r+b"), Session(scratch_parent=self.root) as session:
            with self.assertRaisesRegex(CaptureError, "source_sharing_violation"):
                session.open(self.bindings())

    def test_unsafe_path_forms_rejected_before_open(self):
        from loglens._windows import local_path

        for bad in (r"\\server\share\test.log", r"\\?\C:\test.log", r"C:relative.log", r"C:\file:stream", r"C:\NUL.txt"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "unsafe_local_path"):
                local_path(bad)

    def test_directory_junction_cannot_be_used_as_source_parent(self):
        redirect = self.root / "redirect"
        target = self.root / "target"
        target.mkdir()
        (target / "sample.log").write_bytes(self.b.read_bytes())
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(redirect), str(target)],
                                capture_output=True, timeout=5)
        if result.returncode:
            self.skipTest("NTFS junction creation unavailable")
        try:
            with Session(scratch_parent=self.root) as session:
                with self.assertRaisesRegex(CaptureError, "source_path_rejected"):
                    session.open((self.bindings()[0], Binding("B", redirect / "sample.log", TEXT_PROFILE)))
        finally:
            redirect.rmdir()

    def test_dense_fallback_matches_sqlite_and_survives_changed_original(self):
        with Session(scratch_parent=self.root) as sql, Session(scratch_parent=self.root, soft_pages=1) as dense:
            sql.open(self.bindings())
            dense.open(self.bindings())
            left, right = sql.current, dense.current
            self.assertEqual(right.strategy, "capture")
            self.assertEqual({p.name for p in right.stage.path.iterdir()}, {"lease", "capture-0.bin", "capture-1.bin"})
            for unplaced in (False, True):
                self.assertEqual(left.page(unplaced), right.page(unplaced))
                first = left.page(unplaced, size=1)
                head = left.cursor(first.rows[0])
                self.assertEqual(left.page(unplaced, head, size=1), right.page(unplaced, right.cursor(first.rows[0]), size=1))
            self.assertEqual(left.sources, right.sources)
            self.b.write_bytes(b"changed")
            self.assertEqual(right.page(True).rows[0].message, "B2")

    def test_cancel_during_fallback_copy_and_scan_leaves_old_snapshot(self):
        with Session(scratch_parent=self.root, soft_pages=1) as session:
            first = session.open(self.bindings())
            previous = session.current
            cancel = Cancellation()

            def during_copy(update):
                if update.stage == "copy" and update.processed:
                    cancel.request()

            with self.assertRaises(Cancelled):
                session.open(self.bindings(), cancellation=cancel, progress=during_copy)
            self.assertIs(session.current, previous)
            cancel = Cancellation()

            def during_scan(*args, **kwargs):
                parsed = parse_record(*args, **kwargs)
                cancel.request()
                return parsed

            with patch("loglens.storage.parse_record", side_effect=during_scan), self.assertRaises(Cancelled):
                previous.page(cancellation=cancel)
            self.assertEqual(previous.page(), first)
            self.assertEqual(list(session.scratch.path.glob("session-*")), [previous.stage.path])

    def test_default_page_budget_triggers_private_copy_for_dense_records(self):
        dense = b" |  |  | x\n"
        lines = 900_000
        self.b.write_bytes(dense * lines)
        with Session(scratch_parent=self.root) as session:
            stages = []
            page = session.open(self.bindings(), progress=lambda event: stages.append(event.stage))
            snapshot = session.current
            self.assertEqual(snapshot.strategy, "capture")
            self.assertIn("fallback", stages)
            self.assertEqual([row.message for row in page.rows], ["A2", "A1"])
            self.assertEqual(snapshot.sources[1].parsed, lines)
            self.assertEqual(snapshot.sources[1].digest, hashlib.sha256(dense * lines).digest())
            self.assertEqual(sum(path.stat().st_size for path in snapshot.stage.path.glob("capture-*.bin")),
                             len(dense) * lines + self.a.stat().st_size)

    def test_sqlite_full_at_commit_falls_back_and_checks_free_space(self):
        def full_at_commit(path, *, readonly=False):
            if readonly:
                return connection(path, readonly=True)
            real = connection(path)

            class FullCommit:
                def __getattr__(self, name):
                    return getattr(real, name)

                def execute(self, statement, *args):
                    if statement == "COMMIT":
                        error = sqlite3.OperationalError("injected full commit")
                        error.sqlite_errorcode = sqlite3.SQLITE_FULL
                        raise error
                    return real.execute(statement, *args)

            return FullCommit()

        with Session(scratch_parent=self.root) as session:
            page = session.open(self.bindings())
            former = session.current
            with patch("loglens.storage.connection", side_effect=full_at_commit):
                with patch("loglens.investigation.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
                    with self.assertRaisesRegex(CaptureError, "scratch_space"):
                        session.open(self.bindings())
                self.assertIs(session.current, former)
                self.assertEqual(session.current.page(), page)
                self.assertEqual(session.open(self.bindings()), page)
                self.assertEqual(session.current.strategy, "capture")
                self.assertEqual(len(list(session.scratch.path.glob("session-*"))), 1)

    def test_page_read_error_is_sanitized_and_current_page_can_be_retried(self):
        with Session(scratch_parent=self.root) as session:
            first = session.open(self.bindings())
            snapshot = session.current
            for error in (sqlite3.OperationalError(str(self.root)), OSError(str(self.root))):
                with patch.object(snapshot.store, "page", side_effect=error):
                    with self.assertRaisesRegex(CaptureError, "^page_read_failed$"):
                        snapshot.page()
                self.assertIs(session.current, snapshot)
                self.assertEqual(snapshot.page(), first)
            cursor = snapshot.cursor(first.rows[0])
            session.open(self.bindings())
            with self.assertRaisesRegex(CaptureError, "stale_cursor"):
                session.current.page(cursor=cursor)

    def test_replacement_failure_and_prepublication_cancellation_keep_snapshot(self):
        with Session(scratch_parent=self.root) as session:
            first = session.open(self.bindings())
            old = session.current
            for stop in ("validate", "index", "capture", "first_page"):
                cancel = Cancellation()
                with self.subTest(stop=stop), self.assertRaises(Cancelled):
                    session.open(self.bindings(), cancellation=cancel,
                                 progress=lambda event: cancel.request() if event.stage == stop else None)
                self.assertIs(session.current, old)
                self.assertEqual(session.current.page(), first)
            self.a.write_bytes(b"not-json")
            self.b.write_bytes(b"not-delimited")
            with self.assertRaisesRegex(CaptureError, "no_parseable_events"):
                session.open(self.bindings())
            self.assertIs(session.current, old)
            self.assertEqual([p for p in session.scratch.path.iterdir() if p.is_dir()], [old.stage.path])

    def test_cancel_during_sqlite_batch_discards_staging(self):
        cancel = Cancellation()
        original = Writer.flush

        def cancel_flush(writer):
            if writer.batch:
                cancel.request()
            original(writer)

        with Session(scratch_parent=self.root) as session, patch.object(Writer, "flush", cancel_flush):
            with self.assertRaises(Cancelled):
                session.open(self.bindings(), cancellation=cancel)
            self.assertIsNone(session.current)
            self.assertEqual(list(session.scratch.path.glob("session-*")), [])

    def test_manifest_and_cli_jsonl_open_replacement_and_privacy(self):
        manifest = self._manifest()
        self.assertEqual([b.path.name for b in read_manifest(manifest)], [self.a.name, self.b.name])
        env = {**os.environ, "LOCALAPPDATA": str(self.root)}
        finished = subprocess.run([sys.executable, "-B", "-m", "loglens.cli", "investigate", "--jsonl", "--sources", str(manifest)],
                                  input=f'view unplaced\nopen --sources "{self.root / "missing path.json"}"\n'
                                        f'open --sources "{manifest}"\nquit\n',
                                  capture_output=True, encoding="utf-8", env=env, timeout=20)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertNotIn(str(self.root), finished.stderr + finished.stdout)
        self.assertIn("manifest_unavailable", finished.stderr)
        rows = [json.loads(line) for line in finished.stdout.splitlines()]
        self.assertEqual([r["section"] for r in rows if r["type"] == "page"], ["timed", "unplaced", "timed"])
        self.assertEqual(list((self.root / "LogLens-scratch-v1").glob("session-*")), [])

    def test_manifest_rejects_file_path_with_trailing_separator(self):
        manifest = self._manifest()
        with self.assertRaisesRegex(CaptureError, "manifest_unavailable"):
            read_manifest(str(manifest) + "\\")
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        entries[0]["path"] += "\\"
        manifest.write_text(json.dumps(entries), encoding="utf-8")
        with self.assertRaisesRegex(CaptureError, "expected_file_path"):
            read_manifest(manifest)

    def test_cli_sigint_during_initial_capture_returns_cancelled(self):
        from loglens.cli import main

        manifest = self._manifest()
        err, out = StringIO(), StringIO()

        def interrupt(progress):
            if progress.stage == "capture" and progress.processed:
                signal.raise_signal(signal.SIGINT)

        with (patch.dict(os.environ, LOCALAPPDATA=str(self.root)), patch("loglens.cli._progress", interrupt),
              redirect_stderr(err), redirect_stdout(out)):
            self.assertEqual(main(["investigate", "--sources", str(manifest), "--jsonl"]), 130)
        self.assertEqual(err.getvalue(), "cancelled\n")
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(list((self.root / "LogLens-scratch-v1").glob("session-*")), [])

    def test_next_start_recovers_abandoned_stage_but_keeps_live_stage(self):
        code = """import os, sys
from loglens.scratch import Scratch
root = Scratch(sys.argv[1]); stage = root.stage()
(stage.path / 'capture-0.bin').write_bytes(b'synthetic')
os._exit(0)
"""
        with Session(scratch_parent=self.root) as live:
            live.open(self.bindings())
            former = live.current.stage.path
            done = subprocess.run([sys.executable, "-B", "-c", code, str(self.root)],
                                  capture_output=True, timeout=10)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(len(list(live.scratch.path.glob("session-*"))), 2)
            with Session(scratch_parent=self.root):
                self.assertEqual(list(live.scratch.path.glob("session-*")), [former])

    def test_close_retries_while_another_process_holds_cleanup_lock(self):
        code = """import sys, time
from loglens.scratch import Scratch
with Scratch(sys.argv[1])._cleanup_lock() as locked:
    print(locked, flush=True)
    time.sleep(.18)
"""
        with Session(scratch_parent=self.root) as session:
            session.open(self.bindings())
            stage = session.current.stage.path
            with subprocess.Popen([sys.executable, "-B", "-c", code, str(self.root)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
                self.assertEqual(child.stdout.readline().strip(), "True")
                session.current.close()
                _, error = child.communicate(timeout=5)
                self.assertEqual(child.returncode, 0, error)
            self.assertFalse(stage.exists())


if __name__ == "__main__":
    unittest.main()
