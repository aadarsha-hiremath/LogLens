import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLineEdit

from loglens.desktop.theme import CONTROL, Theme
from loglens.desktop.window import Window


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = Window(Theme(self.app, 1))
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def sample(self):
        QTest.mouseClick(self.window.open_sample, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        return self.window.session

    def test_long_inspector_text_is_paged_and_copies_exactly(self):
        self.sample()
        inspector = self.window.inspector
        text = "Leading Ω message " + "X"*1048200 + " final"
        for field in (inspector.message, inspector.metadata, inspector.original):
            field.setPlainText(text)
            self.assertEqual(field.editor.toPlainText(), text[:field.PART_SIZE])
            self.assertEqual(field.toPlainText(), text)
            self.assertNotEqual(field.editor.accessibleDescription(), "")
            field.next.click()
            self.assertEqual(field.editor.toPlainText(), text[field.PART_SIZE:2*field.PART_SIZE])
            field.setPlainText(text)
            self.assertEqual(field.editor.toPlainText(), text[field.PART_SIZE:2*field.PART_SIZE])
            field.previous.click()
            self.assertEqual(field.editor.toPlainText(), text[:field.PART_SIZE])
            try:
                field.copy.click()
                self.assertEqual(QApplication.clipboard().text(), text)
            finally:
                QApplication.clipboard().clear()
            field.setPlainText("New selection")
            self.assertTrue(field.controls.isHidden())
            self.assertEqual(field.editor.toPlainText(), "New selection")
            self.assertEqual(field.editor.accessibleDescription(), "")

    def test_honest_startup_and_quit(self):
        self.assertIsNone(self.window.session)
        self.assertTrue(self.window.open_sample.isVisible())
        self.assertFalse(self.window.table.isVisible())
        self.window.close()
        self.assertFalse(self.window.isVisible())

    def test_fonts_and_names(self):
        self.assertTrue(self.window.theme.fonts_loaded)
        self.sample()
        self.assertEqual(self.window.table.accessibleName(), "Event timeline")
        self.assertEqual(self.window.find.accessibleName(), "Find in messages")
        self.assertEqual(self.window.inspector.trace[1].accessibleName(), "Copy Trace ID")

    def test_native_model_density_and_accessible_headers(self):
        self.sample()
        table = self.window.table
        row = table.event_model.index(0, 1)
        self.assertGreaterEqual((table.viewport().height() + table.rowViewportPosition(0)) // table.rowHeight(0), 12)
        self.assertEqual(table.event_model.data(row, Qt.ItemDataRole.DisplayRole), "10:09:58.11")
        accessible = QAccessible.queryAccessibleInterface(table)
        self.assertEqual(accessible.role(), QAccessible.Role.Table)
        children = (accessible.child(i) for i in range(accessible.childCount()))
        header_names = [child.text(QAccessible.Text.Name) for child in children
                        if child.role() == QAccessible.Role.ColumnHeader]
        self.assertEqual(len(header_names), 7)
        self.assertEqual(header_names[0], "Evidence")
        self.assertIn("Message", header_names)

    def test_current_check_and_inspector_are_independent(self):
        session = self.sample()
        symptom = session.current
        self.assertIn("gateway timeout", self.window.inspector.message.toPlainText())
        QTest.keyClick(self.window.table, Qt.Key.Key_Space)
        self.assertTrue(session.includes(symptom))
        QTest.keyClick(self.window.table, Qt.Key.Key_Down)
        self.assertNotEqual(session.current, symptom)
        self.assertTrue(session.includes(symptom))
        self.assertFalse(session.includes(session.current))
        self.assertIn("returned 504", self.window.inspector.message.toPlainText())

    def test_pointer_check_does_not_inspect_another_row(self):
        session = self.sample()
        key = session.current
        model, table = self.window.table.event_model, self.window.table
        item = model.index(2, 0)
        position = table.visualRect(item).center()
        position.setX(8)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(session.current, key)
        self.assertTrue(session.includes(model.value(2).event.key))

    def test_full_identifiers_and_raw_disclosure(self):
        self.sample()
        inspector = self.window.inspector
        self.assertEqual(inspector.trace[0].toPlainText(), "64dfb59ec6a14016ac70d993f93dd80b")
        self.assertFalse(inspector.original.isVisible())
        inspector.raw_panel.button.click()
        self.assertIn("gateway timeout", inspector.original.toPlainText())
        inspector.raw_panel.button.click()
        self.assertFalse(inspector.original.isVisible())

    def test_keyboard_copy_passes_the_exact_identifier(self):
        self.sample()
        copy = self.window.inspector.trace[1]
        clipboard = Mock()
        self.window.open_details()
        copy.setFocus()
        with patch.object(QApplication, "clipboard", return_value=clipboard):
            QTest.keyClick(copy, Qt.Key.Key_Space)
        clipboard.setText.assert_called_once_with("64dfb59ec6a14016ac70d993f93dd80b")
        self.assertEqual(self.window.statusBar().currentMessage(), "Trace ID copied.")

    def test_keyboard_find_and_details_return(self):
        self.sample()
        self.window.activateWindow()
        QTest.keyClick(self.window.table, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(self.window.find.hasFocus())
        QTest.keyClicks(self.window.find, "gateway timeout")
        QTest.keyClick(self.window.find, Qt.Key.Key_Return)
        self.assertEqual(self.window.table.event_model.rowCount(), 1)
        self.window.table.setFocus()
        QTest.keyClick(self.window.table, Qt.Key.Key_Return)
        self.assertTrue(self.window.inspector.scroll.hasFocus())
        QTest.keyClick(self.window.inspector.scroll, Qt.Key.Key_Escape)
        self.assertTrue(self.window.table.hasFocus())

    def test_range_updates_accessible_name_with_microseconds(self):
        self.sample()
        self.window.inspector.follow_request.click()
        self.window.range.click()
        dialog = self.window.findChild(QDialog)
        for edit in dialog.findChildren(QLineEdit):
            bound = "118000" if edit.accessibleName() == "Start UTC" else "122000"
            edit.setText(f"2026-01-18T10:10:13.{bound}Z")
        buttons = dialog.findChild(QDialogButtonBox)
        buttons.button(QDialogButtonBox.StandardButton.Ok).click()
        self.assertEqual(self.window.table.event_model.rowCount(), 2)
        name = QAccessible.queryAccessibleInterface(self.window.range).text(QAccessible.Text.Name)
        self.assertEqual(name, "UTC range set")
        self.assertEqual(QAccessible.queryAccessibleInterface(self.window.timed).text(QAccessible.Text.Name), "Timed (2)")

    def test_navigation_and_evidence_remove(self):
        self.sample()
        self.window.inspector.evidence.click()
        self.window.review.click()
        self.assertEqual(self.window.route, "Evidence")
        self.assertEqual(self.window.evidence_list.count(), 1)
        self.window.evidence_list.setCurrentRow(0)
        self.window.remove_selected.click()
        self.assertFalse(self.window.session.selection)
        self.window.nav_buttons["Sources"].click()
        self.assertEqual(self.window.source_list.rowCount(), 3)
        self.window.nav_buttons["Verify"].click()
        self.assertEqual(self.window.route, "Verify")

    def test_primary_button_focus_has_contrast_at_both_scales(self):
        for scale in (1, 2):
            window = Window(Theme(self.app, scale))
            try:
                window.show()
                window.activateWindow()
                self.app.processEvents()
                for route, button in (("Investigation", window.open_files),
                                      ("Verify", window.verifier.load)):
                    window.navigate(route)
                    window.nav_buttons[route].setFocus()
                    self.app.processEvents()
                    plain = button.grab().toImage()
                    button.setFocus(Qt.FocusReason.TabFocusReason)
                    self.app.processEvents()
                    self.assertTrue(button.hasFocus())
                    focused = button.grab().toImage()
                    self.assertEqual(plain.size(), focused.size())
                    x = focused.width() // 2
                    inside = round(5 * focused.devicePixelRatio())
                    self.assertGreater(plain.pixelColor(x, inside).lightness(), 180)
                    self.assertLess(focused.pixelColor(x, inside).lightness(), 70)
                    self.assertGreater(focused.pixelColor(x, 1).lightness(), 180)
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()

    def test_inspector_keyboard_focus_paints_a_visible_border(self):
        for scale in (1, 2):
            window = Window(Theme(self.app, scale))
            try:
                window.show()
                window.activateWindow()
                window.load_sample()
                window.open_details()
                inspector = window.inspector
                inspector.context_details.button.click()
                self.app.processEvents()
                for control in (inspector.scroll, inspector.raw_panel.button,
                                inspector.context_details.button, inspector.use_lines, inspector.lines):
                    inspector.evidence.setFocus()
                    self.app.processEvents()
                    plain = control.grab().toImage()
                    control.setFocus(Qt.FocusReason.TabFocusReason)
                    self.app.processEvents()
                    self.assertTrue(control.hasFocus(), control.accessibleName())
                    focused = control.grab().toImage()
                    x = focused.width() // 2
                    self.assertNotEqual(plain.pixelColor(x, 1), focused.pixelColor(x, 1))
                    self.assertEqual(focused.pixelColor(x, 1).name(), "#d1d0cb")
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()

    def test_tab_reveals_entire_context_editor(self):
        for scale in (1, 2):
            window = Window(Theme(self.app, scale))
            try:
                window.resize(1280, 800)
                window.show()
                window.activateWindow()
                window.load_sample()
                self.app.processEvents()
                QTest.keyClick(window.table, Qt.Key.Key_Return)
                panel = window.inspector
                visited = []
                for _ in range(60):
                    focus = self.app.focusWidget()
                    if focus == panel.context_details.button:
                        QTest.keyClick(focus, Qt.Key.Key_Space)
                        self.app.processEvents()
                    if focus in (panel.seconds, panel.lines):
                        visited.append(focus)
                        for part in (focus, focus.lineEdit()):
                            self.assertEqual(part.visibleRegion().boundingRect(), part.rect())
                        if focus == panel.lines:
                            break
                    QTest.keyClick(focus, Qt.Key.Key_Tab)
                    self.app.processEvents()
                self.assertEqual(visited, [panel.seconds, panel.lines])
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()

    def test_focus_has_rendered_cue(self):
        self.sample()
        table = self.window.table
        table.setFocus()
        self.app.processEvents()
        focused = table.grab().toImage()
        self.window.find.setFocus()
        self.app.processEvents()
        self.assertNotEqual(focused, table.grab().toImage())

    def test_unchecked_indicators_paint_the_control_outline(self):
        self.sample()
        table = self.window.table
        image = table.viewport().grab().toImage()
        scale = image.devicePixelRatio()
        for row in (0, table.currentIndex().row()):
            with self.subTest(row=row):
                frame = table.visualRect(table.event_model.index(row, 0))
                pixels = [image.pixelColor(x, y).name().upper()
                          for x in range(round(2 * scale), round(23 * scale))
                          for y in range(round((frame.y() + 6) * scale), round((frame.y() + 28) * scale))]
                self.assertIn(CONTROL, pixels)

    def test_compact_and_large_text_scroll_to_core_controls(self):
        self.sample()
        self.window.resize(960, 760)
        self.app.processEvents()
        self.assertTrue(self.window.open_details_button.isVisible())
        self.window.open_details()
        self.assertTrue(self.window.inspector.isVisible())
        self.window.close_details()
        self.assertTrue(self.window.table.hasFocus())
        scaled = Window(Theme(self.app, 2))
        try:
            scaled.resize(700, 560)
            scaled.show()
            scaled.load_sample()
            self.app.processEvents()
            self.assertGreaterEqual(scaled.table.viewport().height(), 3 * scaled.table.rowHeight(0))
            self.assertGreaterEqual(scaled.table.viewport().visibleRegion().boundingRect().height(),
                                    3 * scaled.table.rowHeight(0))
            self.assertLessEqual(scaled.find.geometry().bottom(), scaled.range.geometry().top())
            self.assertGreater(scaled.central.verticalScrollBar().maximum(), 0)
            self.assertEqual(scaled.central.horizontalScrollBar().maximum(), 0)
            QTest.keyClick(scaled.table, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            self.app.processEvents()
            self.assertTrue(scaled.find.hasFocus())
            self.assertEqual(scaled.find.visibleRegion().boundingRect(), scaled.find.rect())
            scaled.open_details()
            self.assertTrue(scaled.inspector.evidence.isVisible())
            scaled.close_details()
            self.app.processEvents()
            self.assertFalse(scaled.table.viewport().visibleRegion().isEmpty())
            scaled.filters.click()
            self.app.processEvents()
            dialog = scaled.findChild(QDialog)
            self.assertLess(dialog.height(), scaled.height())
            dialog.reject()
            scaled.resize(1280, 800)
            scaled.activateWindow()
            self.app.processEvents()
            scaled.close_details()
            QTest.keyClick(scaled.table, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            self.app.processEvents()
            self.assertTrue(scaled.find.hasFocus())
            self.assertEqual(scaled.find.visibleRegion().boundingRect(), scaled.find.rect())
        finally:
            scaled.close()
            scaled.deleteLater()

    def test_process_shutdown_releases_single_app(self):
        script = ('from PySide6.QtWidgets import QApplication; from PySide6.QtCore import QTimer; '
                  'from loglens.desktop.window import Window; from loglens.desktop.theme import Theme; '
                  'app=QApplication([]); w=Window(Theme(app,1)); w.show(); w.load_sample(); '
                  'QTimer.singleShot(0,w.close); raise SystemExit(app.exec())')
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()
