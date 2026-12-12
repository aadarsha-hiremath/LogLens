"""Native and offscreen automation. Only the file picker return values are supplied."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPushButton

from loglens.desktop.theme import Theme
from loglens.desktop.window import Window
from loglens.model import Mode
from loglens.package import format_value
from loglens.query import Ledger
from test_production import A, B, KEYS, fixture


@unittest.skipUnless(os.name == "nt", "Windows file guards")
class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["LogLens"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths, self.files = fixture(self.root)
        self.out = self.root / "review.json"
        self.w = None

    def show(self, scale=1):
        self.w = Window(Theme(self.app,scale))
        self.w.resize(1280,800)
        self.w.show()
        self.w.activateWindow()
        self.app.processEvents()
        self.assertIsNone(self.w.session)
        self.shot("empty")

    def shot(self, name, widget=None):
        if os.environ.get("LOGLENS_PHASE7_PROOF") != "1":
            return
        self.assertEqual(self.app.platformName(),"windows")
        output = Path(__file__).resolve().parents[1]/"specs/001-incident-evidence/native7"
        output.mkdir(exist_ok=True)
        self.app.processEvents()
        self.assertTrue((widget or self.w).grab().save(str(output/(name+("-200" if self.w.theme.scale>1 else "")+".png"))))

    def wait(self, condition=None):
        deadline = time.monotonic()+20
        while not (condition() if condition else self.w.jobs.kind is None):
            self.app.processEvents()
            time.sleep(.005)
            if time.monotonic()>deadline:
                self.fail("Operation timed out: "+self.w.statusBar().currentMessage())
        self.app.processEvents()

    def tearDown(self):
        if self.w:
            self.w.close()
            self.wait(lambda:not self.w.jobs.worker.isRunning())
            self.app.processEvents()
            self.assertFalse(self.w.isVisible())
            self.w.deleteLater()

    def press(self, widget):
        widget.setFocus()
        QTest.keyClick(widget, Qt.Key.Key_Space)
        self.app.processEvents()

    def load(self):
        w = self.w
        self.press(w.open_files)
        with patch.object(QFileDialog,"getOpenFileNames",return_value=([str(p) for p in self.paths.values()],"")):
            self.press(w.sources.choose)
        for n, (_,_,alias,adapter,namespace,opts) in enumerate(w.sources.rows):
            alias.setText("AB"[n])
            adapter.setCurrentIndex(n+1)
            namespace.setText("shop")
            if n==0:
                opts["fields"]=self.files[0].profile.fields
        self.shot("sources")
        self.press(w.sources.load)
        self.wait()
        self.assertIsInstance(w.session,Ledger,w.statusBar().currentMessage())

    def test_real_workflow(self):
        self.journey(1)

    def test_scaled_workflow(self):
        self.journey(2)

    def journey(self,scale):
        self.show(scale)
        w = self.w
        self.paths["A"].write_bytes(A + b'{"ts":"2026-12-09T09:00:01Z","level":"INFO","request_id":"pay-7","msg":"Payment accepted"}\n')
        self.paths["B"].write_bytes(B + b'not a log record\n' + b''.join(
            f"2026-12-09T09:00:{i:02}Z | INFO | worker | request_id=pay-{i} Queued retry {i}\n".encode() for i in range(1,23)))
        self.load()
        self.assertIn("pay-7", [r.event.request for r in w.session.batch.rows])
        self.shot("investigation")
        if scale==1:
            visible = w.table.viewport().height() // w.table.rowHeight(0)
            self.assertGreaterEqual(visible,12)
            print("Complete timeline rows",visible)
        self.press(w.nav_buttons["Sources"])
        self.shot("imported")
        self.assertEqual([w.source_list.item(1,i).text() for i in range(1,6)],
                         ["delimited-text", "B", "shop", "25", "1"])
        self.assertIn("Rejected line 4", w.sources.details.toPlainText())
        w.source_list.setCurrentCell(0, 0)
        self.assertTrue(w.sources.details.isHidden())
        self.press(w.nav_buttons["Investigation"])
        QTest.keyClick(w.table,Qt.Key.Key_F,Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(w.find.hasFocus())
        QTest.keyClicks(w.find,"Payment accepted")
        QTest.keyClick(w.find,Qt.Key.Key_Return)
        self.wait()
        self.assertEqual(len(w.session.batch.rows),1)
        w.open_details()
        self.press(w.inspector.follow_request)
        self.wait()
        self.assertEqual(w.session.view.mode,Mode.REQUEST)
        self.assertEqual(len(w.session.batch.rows),2)
        self.press(w.clear_pivot)
        self.wait()
        w.table.setCurrentIndex(w.table.event_model.index(1,1))
        self.wait()
        self.assertEqual(w.session.current,KEYS[1])
        w.open_details()
        self.press(w.inspector.follow_trace)
        self.wait()
        self.assertEqual(w.session.view.mode,Mode.TRACE)
        w.open_details()
        self.press(w.inspector.raw_panel.button)
        self.wait()
        self.assertIn("Verified span",w.inspector.original.toPlainText())
        self.shot("original")
        self.press(w.inspector.context_details.button)
        self.press(w.inspector.show_context)
        self.wait()
        self.assertEqual(w.session.view.context.anchor,KEYS[1])
        self.press(w.untimed)
        self.wait()
        self.assertEqual(w.session.current,KEYS[3])
        self.press(w.table)
        self.press(w.timed)
        self.wait()
        self.press(w.table)
        self.press(w.review)
        self.assertEqual(w.evidence_list.count(),2)
        w.evidence_list.setCurrentRow(1)
        self.press(w.remove_selected)
        self.assertEqual(len(w.session.selection),1)
        w.evidence_list.setCurrentRow(0)
        self.press(w.evidence_list)
        self.shot("evidence")
        dialog_seen=[]
        def confirm():
            popup = self.app.activeModalWidget()
            if not isinstance(popup,QDialog):
                QTimer.singleShot(20,w,confirm)
                return
            dialog_seen.append(True)
            self.shot("preview",popup)
            button=next(b for b in popup.findChildren(QPushButton) if b.text().startswith("Confirm"))
            QTest.keyClick(button,Qt.Key.Key_Space)
        with patch.object(QFileDialog,"getSaveFileName",return_value=(str(self.out),"")):
            QTimer.singleShot(50,w,confirm)
            self.press(w.evidence.review)
            self.wait()
        self.assertTrue(dialog_seen)
        self.assertTrue(self.out.exists(),w.statusBar().currentMessage())
        self.assertIn("raw_b64",json.loads(self.out.read_bytes())["selection"][0])
        self.press(w.nav_buttons["Verify"])
        self.shot("verify")
        with patch.object(QFileDialog,"getOpenFileName",return_value=(str(self.out),"")):
            self.press(w.verifier.load)
            self.wait()
        for alias,path in self.paths.items():
            with patch.object(QFileDialog,"getOpenFileName",return_value=(str(path),"")):
                self.press(w.verifier.labels[alias][0])
        self.press(w.verifier.run)
        self.wait()
        self.assertTrue(w.verifier.status.text().startswith("Verified"),w.verifier.status.text())
        self.shot("verified")
        w.verifier.bind("A", self.paths["A"])
        self.assertTrue(all(label.text().startswith("Bound") for _,label in w.verifier.labels.values()))
        saved = self.paths["B"].read_bytes()
        self.paths["B"].write_bytes(saved+b"changed")
        self.press(w.verifier.run)
        self.wait()
        self.assertIn("Fingerprint mismatch",w.verifier.status.text())
        self.shot("modified")
        self.paths["B"].unlink()
        self.press(w.verifier.run)
        self.wait()
        self.assertIn("Source missing",w.verifier.status.text())
        self.paths["B"].write_bytes(saved)
        self.press(w.verifier.run)
        self.wait()
        self.assertTrue(w.verifier.status.text().startswith("Verified"))
        self.press(w.nav_buttons["Investigation"])
        w.resize(960,760)
        self.app.processEvents()
        self.shot("compact")
        self.assertEqual(len(w.session.selection),1)

    def test_empty_evidence_returns_to_workspace(self):
        self.show()
        w = self.w
        self.press(w.nav_buttons["Evidence"])
        self.assertTrue(w.evidence.back.hasFocus())
        self.assertFalse(w.evidence.review.isVisible())
        self.shot("no-evidence")
        QTest.keyClick(w.evidence.back, Qt.Key.Key_Space)
        self.assertTrue(w.open_files.hasFocus())

    def test_cancel_replacement_and_stale_inspection(self):
        self.show()
        self.load()
        w=self.w
        old=w.session
        for index in [1,2,0,2]:
            w.table.setCurrentIndex(w.table.event_model.index(index,1))
        self.wait()
        self.assertEqual(w.inspector.message.toPlainText(),"Another request")
        self.paths["A"].write_bytes(A*50000)
        w.navigate("Sources")
        w.sources.load.click()
        self.wait(lambda:w.jobs.worker.progress and w.jobs.worker.progress[1].stage=="capture")
        w.jobs.tick()
        self.shot("progress")
        self.press(w.cancel)
        self.wait()
        self.assertIs(w.session,old)
        self.assertIn("cancelled",w.sources.note.text())
        self.paths["A"].unlink()
        self.press(w.sources.load)
        self.wait()
        self.assertIs(w.session,old)
        self.assertIn("missing",w.sources.note.text())
        self.shot("failure")
        self.paths["A"].write_bytes(A)
        self.press(w.sources.load)
        self.wait()
        self.assertIsNot(w.session,old)

    def test_multifolder_tab_chain_and_long_scope(self):
        self.show()
        w = self.w
        sub = self.root/"nested"
        sub.mkdir()
        second = self.paths["B"].rename(sub/"worker.log")
        self.press(w.open_files)
        for path in (self.paths["A"], second):
            with patch.object(QFileDialog,"getOpenFileNames",return_value=([str(path)],"")):
                self.press(w.sources.choose)
            if len(w.sources.rows)==1:
                w.sources.rows[0][2].setText("gateway")
                w.sources.rows[0][3].setCurrentIndex(1)
        self.assertEqual(w.sources.rows[0][2].text(),"gateway")
        w.sources.rows[1][3].setCurrentIndex(2)
        self.assertTrue(w.sources.load.isEnabled())
        w.sources.choose.setFocus()
        reached=set()
        for _ in range(36):
            QTest.keyClick(self.app.focusWidget(),Qt.Key.Key_Tab)
            reached.add(self.app.focusWidget())
        for row in w.sources.rows:
            self.assertTrue(set(row[1:5]) <= reached)
        self.press(w.sources.load)
        self.wait()
        self.assertIsInstance(w.session,Ledger)
        w.session.view = replace(w.session.view,literal="x "*2048)
        w._scope_labels()
        self.app.processEvents()
        self.assertGreater(w.table.viewport().height(),300)
        self.assertEqual(len(w.find.text()),4096)

    def test_cancel_preview_resets_consent_and_close_during_capture(self):
        self.show()
        self.load()
        w = self.w
        self.press(w.table)
        self.press(w.review)
        w.evidence_list.setCurrentRow(0)
        self.press(w.evidence_list)
        def dismiss():
            dialog = self.app.activeModalWidget()
            if dialog:
                QTest.keyClick(dialog,Qt.Key.Key_Escape)
            else:
                QTimer.singleShot(20,w,dismiss)
        QTimer.singleShot(25,w,dismiss)
        self.press(w.evidence.review)
        self.wait()
        self.assertEqual(w.evidence_list.item(0).checkState(), Qt.CheckState.Unchecked)
        self.assertFalse(self.out.exists())
        self.paths["A"].write_bytes(A*50000)
        w.navigate("Sources")
        w.sources.load.click()
        w.close()
        self.wait(lambda:not w.jobs.worker.isRunning())
        self.assertFalse(w.isVisible())

    def test_cli_export_and_recipient(self):
        manifest=self.root/"log manifest.json"
        manifest.write_text(json.dumps([dict(alias=b.alias,path=b.path.name,format=format_value(b.profile)) for b in self.files]))
        commands=(f'find "Checkout failed"\npivot trace {"1"*32}\ncontext B@0 --seconds 0 --lines 2\n'
                  f'inspect B@0 --raw\nselect A@0 B@0\nexport "{self.out}" --excerpt B@0\nconfirm\nquit\n')
        def run(*args,stdin=""):
            return subprocess.run([sys.executable,"-B","-m","loglens.cli",*args],input=stdin,
                                  capture_output=True,encoding="utf-8",timeout=20)
        sender=run("investigate","--sources",manifest,"--jsonl",stdin=commands)
        self.assertEqual(sender.returncode,0,sender.stderr)
        self.assertTrue(self.out.exists(),sender.stderr)
        self.assertNotIn("Checkout failed",sender.stderr)
        events=[r for r in map(json.loads,sender.stdout.splitlines()) if r["type"]=="event"]
        self.assertEqual(events[-1]["reasons"],["nearby_time","adjacent_source"])
        args=["verify",self.out,"--json","--bind","A",self.paths["A"],"--bind","B",self.paths["B"]]
        self.assertEqual(run(*args).returncode,0)
        self.paths["A"].write_bytes(A+b"altered")
        self.assertEqual(run(*args).returncode,3)
        self.out.write_bytes(b"{}")
        self.assertEqual(run(*args).returncode,2)

    def test_limit_feedback_across_pages_and_controls(self):
        self.show()
        self.paths["A"].write_bytes(A*205)
        self.load()
        w = self.w
        model = w.table.event_model
        for page in (0,1):
            self.assertEqual(w.page, page)
            for row in range(100):
                self.assertTrue(w.session.select(model.rows[row].event.key, True))
            self.press(w.next)
            self.wait()
        self.assertEqual(len(w.session.selection), 200)
        for action in (lambda: model.setData(model.index(0,0),Qt.CheckState.Checked,Qt.ItemDataRole.CheckStateRole),
                       lambda: self.press(w.inspector.evidence), lambda: self.press(w.table)):
            w.statusBar().clearMessage()
            action()
            self.assertIn("200 records",w.statusBar().currentMessage())
            self.assertEqual(len(w.session.selection), 200)
        self.press(w.previous)
        self.wait()
        self.assertEqual(w.page,1)
        self.assertTrue(w.next.isEnabled())

    def test_long_capture_metadata_is_paged_and_original_editor_reveals_on_tab(self):
        self.show(2)
        prefix = b'{"ts":"2026-12-09T08:00:00Z","level":"ERROR","msg":"Test","service":"'
        suffix = b'"}\n'
        component = b"x" * (2**20 - len(prefix) - len(suffix))
        self.paths["A"].write_bytes(prefix + component + suffix)
        self.load()
        w = self.w
        QTest.keyClick(w.table, Qt.Key.Key_Return)
        self.app.processEvents()
        panel = w.inspector
        self.assertEqual(panel.message.toPlainText(), "Test")
        self.assertIn(component.decode(), panel.metadata.toPlainText())
        self.assertLessEqual(len(panel.metadata.editor.toPlainText()), panel.metadata.PART_SIZE)
        self.press(panel.raw_panel.button)
        self.wait()
        self.assertTrue(panel.original.toPlainText().startswith("Verified span"))
        self.assertLessEqual(len(panel.original.editor.toPlainText()), panel.original.PART_SIZE)
        panel.raw_panel.button.setFocus()
        QTest.keyClick(panel.raw_panel.button, Qt.Key.Key_Tab)
        self.app.processEvents()
        editor = panel.original.editor
        self.assertTrue(editor.hasFocus())
        self.assertEqual(editor.visibleRegion().boundingRect(), editor.rect())

    def test_raw_supersedes_inspect_without_losing_normalized_detail(self):
        self.show()
        self.paths["B"].write_bytes(B.replace(b"Payment timed out", b"Payment " + b"x"*800 + b" final"))
        self.load()
        w = self.w
        w.table.setCurrentIndex(w.table.event_model.index(1,1))
        w.inspector.raw_panel.button.click()
        self.wait()
        self.assertTrue(w.inspector.message.toPlainText().endswith(" final"))
        self.assertIn("worker", w.inspector.metadata.toPlainText())
        self.assertIn("Verified span",w.inspector.original.toPlainText())
        w.inspector.raw_panel.button.click()
        self.paths["B"].unlink()
        w.inspector.raw_panel.button.click()
        self.wait()
        self.assertTrue(w.inspector.message.toPlainText().endswith(" final"))
        self.assertIn("Unverified",w.inspector.original.toPlainText())
