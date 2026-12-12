import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from loglens.evidence import commit, original, prepare, verify
from loglens.investigation import Cancellation, Session
from loglens.model import Context, EventKey, Mode, Severity, View
from loglens.package import decode, encode
from loglens.parsing import Profile
from loglens.query import Query, browse
from loglens.source import Binding, Cancelled, CaptureError

A = b'{"ts":"2026-12-09T10:00:00+01:00","level":"ERROR","service":"gateway","trace":"11111111111111111111111111111111","msg":"Checkout failed"}\n'
B = (b'2026-12-09T09:00:00Z | ERROR | worker | trace_id=11111111111111111111111111111111 Payment timed out\n'
     b'2026-12-09T09:00:00Z | INFO | worker | trace_id=22222222222222222222222222222222 Another request\n'
     b'unknown | WARNING | worker | Retry queue drained\n')
KEYS = (EventKey("A", 0), EventKey("B", 0), EventKey("B", 100), EventKey("B", 197))
TRACE = View(Mode.TRACE, identifier="1"*32, context=Context(KEYS[1], 0, 2))


def fixture(root):
    paths = {"A": root / "α gateway.jsonl", "B": root / "β worker.log"}
    paths["A"].write_bytes(A)
    paths["B"].write_bytes(B)
    profiles = [Profile("jsonl", ("ts","level","service","msg","trace","request_id"), None, "shop"),
                Profile("delimited-text", None, None, "shop")]
    return paths, tuple(Binding(k, p, profile) for (k,p),profile in zip(paths.items(), profiles))


@unittest.skipUnless(os.name == "nt", "Windows capture boundary")
class Production(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths, self.files = fixture(self.root)
        self.out = self.root / "report.json"
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.engine = Session(scratch_parent=Path(storage.name))
        self.addCleanup(self.engine.close)
        self.engine.open(self.files)
        self.snap = self.engine.current

    def replay(self, raw, **options):
        return verify(raw, self.paths, scratch_parent=self.root, **options)

    def test_phase_zero_oracle_parity_with_context_and_reverse(self):
        packages = []
        for soft in [None,1]:
            with Session(scratch_parent=self.root, soft_pages=soft, chunk_size=13) as s:
                s.open(self.files[::-1])
                q = Query(s.current, TRACE)
                rows = q.page().rows + q.page(True).rows
                self.assertEqual(tuple(r.event.key for r in rows), KEYS)
                self.assertEqual([r.event.byte_length for r in rows], [138,100,97,49])
                self.assertEqual([r.reasons for r in rows], [("exact_trace","nearby_time"),("exact_trace",),
                    ("nearby_time","adjacent_source"),("adjacent_source",)])
                one = q.page(size=1)
                two = q.page(size=1, edge=q.cursor(one.rows[-1]))
                self.assertEqual(q.page(size=1, edge=q.cursor(two.rows[0]), previous=True).rows, one.rows)
                for invalid in (lambda:q.page(True,edge=q.cursor(one.rows[0])),
                                lambda:Query(s.current).page(edge=q.cursor(one.rows[0])),
                                lambda:Query(self.snap,TRACE).page(edge=q.cursor(one.rows[0]))):
                    with self.assertRaisesRegex(CaptureError,"stale_cursor"):
                        invalid()
                packages.append(prepare(s.current, TRACE, KEYS[::-1], KEYS[1:2]).payload)
                self.assertEqual(self.replay(packages[-1], soft_pages=soft), KEYS)
        self.assertEqual(packages[0], packages[1])

    def test_case_sensitive_intersection_range_and_pruning(self):
        stamp = datetime.fromisoformat("2026-12-09T09:00:00Z")
        view = View(literal="Payment", components=frozenset(["worker","other"]),
                    severities=frozenset([Severity.ERROR]), start=stamp,end=stamp)
        ledger = browse(self.snap,view,KEYS)
        self.assertEqual([r.event.key for r in ledger.selection],[KEYS[1]])
        for v in (replace(view,literal="payment"),replace(view,sources=frozenset("A"))):
            self.assertFalse(Query(self.snap,v).page().rows)
        self.assertFalse(Query(self.snap,view).page(True).rows)
        self.assertIsNone(browse(self.snap,replace(TRACE,sources=frozenset("A")),KEYS,prune=True).view.context)
        with self.assertRaises(CaptureError):
            Query(self.snap,replace(TRACE,identifier="0"*32))

    def test_typed_namespaces_and_unplaced_trace(self):
        raw = b'2026-12-09T09:00:00Z | INFO | api | request_id=ABC reused\n'
        self.paths["B"].write_bytes(raw * 2 + raw.replace(b"ABC",b"abc") + raw[20:] +
            b' | INFO | api | trace_id=11111111111111111111111111111111 undated\n')
        other = self.root / "other.log"
        other.write_bytes(raw)
        self.engine.open([*self.files,Binding("C",other,Profile("delimited-text",None,None,"other"))])
        t = datetime.fromisoformat("2026-12-09T09:00:00Z")
        v = View(Mode.REQUEST,start=t,end=t,namespace="shop",identifier="ABC")
        q = Query(self.engine.current,v)
        self.assertEqual([(r.event.key.alias,r.event.line) for r in q.page().rows],[("B",1),("B",2)])
        self.assertFalse(q.page(True).rows)
        self.assertEqual(len(Query(self.engine.current,replace(TRACE,context=None)).page(True).rows),1)
        with self.assertRaises(CaptureError):
            Query(self.snap,replace(v,end=None))

    def test_diagnostics_outside_samples_and_changed_block(self):
        self.paths["B"].write_bytes(b"bad\n"*105+B)
        self.engine.open(self.files)
        view = replace(TRACE,context=Context(EventKey("B",420),1,2))
        q = Query(self.engine.current,view)
        self.assertEqual(len(q.diagnostics()),2)
        self.assertIn("line 105",q.diagnostics()[1])
        self.paths["B"].write_bytes(b"BAD\n"*105+B)
        self.assertIn("unavailable",q.diagnostics()[0])
        self.assertTrue(q.page().rows)

    def test_preview_commit_and_renamed_replay(self):
        p = prepare(self.snap,TRACE,KEYS[:2])
        self.assertNotIn(b"raw_b64",p.payload)
        self.assertNotIn(b"Checkout",p.payload)
        self.assertNotIn(str(self.root).encode(),p.payload)
        commit(self.snap,TRACE,KEYS[:2],p,self.out)
        self.assertEqual(self.out.read_bytes(),p.payload)
        self.paths["B"] = self.paths["B"].rename(self.root/"new name.log")
        self.assertEqual(self.replay(p.payload),KEYS[:2])
        self.paths["B"].unlink()
        with self.assertRaisesRegex(CaptureError,"source_missing"):
            self.replay(p.payload)

    def test_modified_source_and_expired_preview(self):
        p = prepare(self.snap,TRACE,KEYS[:2],KEYS[:1])
        self.assertEqual(base64.b64decode(json.loads(p.payload)["selection"][0]["raw_b64"]),A)
        with self.assertRaisesRegex(CaptureError,"expired_preview"):
            commit(self.snap,TRACE,KEYS[:1],p,self.out)
        self.paths["B"].write_bytes(B.replace(b"Another",b"another"))
        event = Query(self.snap,TRACE).inspect(KEYS[1]).event
        self.assertEqual(original(self.snap,event),B[:100])
        with self.assertRaisesRegex(CaptureError,"fingerprint_mismatch"):
            self.replay(p.payload)
        self.paths["B"].write_bytes(B.replace(b"Payment",b"payment"))
        for op in [lambda:original(self.snap,event),lambda:commit(self.snap,TRACE,KEYS[:2],p,self.out)]:
            with self.assertRaisesRegex(CaptureError,"source_changed"):
                op()
        self.assertFalse(self.out.exists())

    def test_malformed_or_tampered(self):
        p = prepare(self.snap,TRACE,KEYS,KEYS[:1])
        for bad in [b'{"x":1,"x":1}',b'{"a":"\\ud800"}',b"["*65+b"]"*65,b" "*16777217]:
            with self.assertRaises(CaptureError):
                decode(bad)
        for mutate in [
            lambda d:d.update(schema_version=True),lambda d:d["sources"][0]["format"].update(version=2),
            lambda d:d["sources"][0].update(path="file"),lambda d:d["selection"][0].update(byte_start=-1),
            lambda d:d["selection"][0].update(raw_b64="?"),lambda d:d["view"]["context"].update(line_radius=True),
            lambda d:d["selection"].reverse(),lambda d:d["selection"][0].update(reasons=["exact_trace"]),
            lambda d:d["selection"][0].update(raw_b64=base64.b64encode(b'x'*138).decode()),
            lambda d:d["selection"].append(d["selection"][0])]:
            doc=json.loads(p.payload)
            mutate(doc)
            with self.assertRaises(CaptureError):
                self.replay(encode(doc))

    def test_protected_aliases_and_atomic_cancellation(self):
        p = prepare(self.snap,TRACE,KEYS)
        hard = self.root/"hard"
        hard.hardlink_to(self.paths["B"])
        for target in [hard,self.paths["A"]]:
            with self.assertRaisesRegex(CaptureError,"protected_source"):
                commit(self.snap,TRACE,KEYS,p,target,overwrite=True)
        self.out.write_bytes(b"prior")
        cancel = Cancellation()
        with self.assertRaises(Cancelled):
            commit(self.snap,TRACE,KEYS,p,self.out,overwrite=True,cancel=cancel,
                   progress=lambda e:cancel.request() if e.stage=="write" else None)
        for call in ("os.replace","os.fsync"):
            with patch(call,side_effect=OSError("disk full")),self.assertRaises(CaptureError):
                commit(self.snap,TRACE,KEYS,p,self.out,overwrite=True)
        self.assertEqual(self.out.read_bytes(),b"prior")
        self.assertFalse(list(self.root.glob(".loglens*")))
        cancel = Cancellation()
        operation = os.replace
        def late(*args):
            operation(*args)
            cancel.request()
        with patch("os.replace",late):
            commit(self.snap,TRACE,KEYS,p,self.out,overwrite=True,cancel=cancel)
        self.assertEqual(self.out.read_bytes(),p.payload)
        self.assertEqual(self.paths["B"].read_bytes(),B)

    def test_replay_cancel_and_retry(self):
        raw=prepare(self.snap,TRACE,KEYS[2:]).payload
        for stage in ["capture","replay","span"]:
            token=Cancellation()
            with self.assertRaises(Cancelled):
                self.replay(raw,cancel=token,progress=lambda e:token.request() if e.stage==stage else None)
        self.assertEqual(self.replay(raw),KEYS[2:])
        self.assertIs(self.engine.current,self.snap)

    def test_unselected_missing_original_keeps_fingerprint(self):
        self.paths["B"].unlink()
        p = prepare(self.snap, TRACE, KEYS[:1])
        commit(self.snap, TRACE, KEYS[:1], p, self.out)
        self.assertEqual(len(json.loads(self.out.read_bytes())["sources"]), 2)
        with self.assertRaisesRegex(CaptureError, "source_missing"):
            self.replay(p.payload)

    def test_recovery_of_locked_private_sibling(self):
        p = prepare(self.snap, TRACE, KEYS[:1], KEYS[:1])
        with patch("os.replace",side_effect=OSError()), patch.object(Path,"unlink",side_effect=PermissionError()):
            with self.assertRaisesRegex(CaptureError, "scratch_cleanup_pending"):
                commit(self.snap, TRACE, KEYS[:1], p, self.out)
        sibling, = self.root.glob(".loglens*")
        with self.assertRaisesRegex(CaptureError, "scratch_cleanup_pending"):
            commit(self.snap, TRACE, KEYS[:1], p, self.out)
        self.engine.close()
        self.assertFalse(sibling.exists())
        self.assertFalse(self.out.exists())

    def test_forced_process_exit_recovers_only_recorded_sibling(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        program = """
import os, sys
from pathlib import Path
from loglens.investigation import Session
from loglens.evidence import prepare, commit
from loglens.source import Binding
from loglens.model import EventKey, View
from loglens.parsing import Profile, DEFAULT_FIELDS
s = Session(scratch_parent=Path(sys.argv[1]))
s.open([Binding("A",Path(sys.argv[2]),Profile("jsonl",DEFAULT_FIELDS)),
        Binding("B",Path(sys.argv[3]),Profile("delimited-text",None))])
keys = [EventKey("A",0)]
p = prepare(s.current,View(),keys,keys)
os.replace = lambda *args: os._exit(72)
commit(s.current,View(),keys,p,sys.argv[4])
"""
        result = subprocess.run([sys.executable,"-B","-c",program,storage.name,*self.paths.values(),self.out],
                                capture_output=True,timeout=30)
        self.assertEqual(result.returncode,72,result.stderr)
        sibling, = self.root.glob(".loglens*")
        self.assertIn(b"raw_b64",sibling.read_bytes())
        untouched = self.root / (".loglens-" + "1"*32 + ".tmp")
        untouched.write_bytes(b"unrelated")
        with Session(scratch_parent=Path(storage.name)):
            self.assertFalse(sibling.exists())
        self.assertEqual(untouched.read_bytes(),b"unrelated")

    def test_selection_and_excerpt_limits(self):
        self.paths["A"].write_bytes(A*205)
        self.engine.open(self.files)
        snap = self.engine.current
        keys = [EventKey("A",len(A)*i) for i in range(201)]
        with self.assertRaisesRegex(CaptureError, "selection_limit"):
            prepare(snap,View(),keys)
        self.assertEqual(len(decode(prepare(snap,View(),keys[:200]).payload)[0]["selection"]),200)
        row = b'{"msg":"' + b"x"*1000000 + b'"}\n'
        self.paths["A"].write_bytes(row*9)
        self.engine.open(self.files)
        keys = [EventKey("A",len(row)*i) for i in range(9)]
        with self.assertRaisesRegex(CaptureError,"excerpt_limit"):
            prepare(self.engine.current,View(),keys,keys)
