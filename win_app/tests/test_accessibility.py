"""Desktop accessibility contracts, using Qt's real accessibility interfaces offscreen."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

import platform_parts
import theme
import tokens
import widgets


def contrast(one, two):
    def luminance(colour):
        channels = [int(colour[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in channels]
        return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))
    light, dark = sorted((luminance(one), luminance(two)), reverse=True)
    return (light + .05) / (dark + .05)


class SharedAccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        widgets.keyboard_navigation()

    def test_form_rows_name_inputs_and_preserve_specific_names(self):
        control = QWidget()
        layout = QHBoxLayout(control)
        first, second = QComboBox(), QLineEdit()
        second.setAccessibleName("Specific field")
        layout.addWidget(first)
        layout.addWidget(second)
        heading = widgets.label("Destination", "key")
        row = widgets.FormRow(heading, control, (widgets.label("Choose a paired computer", "note"),))
        self.addCleanup(row.deleteLater)
        self.assertIs(heading.buddy(), first)
        self.assertEqual(QAccessible.queryAccessibleInterface(first).text(QAccessible.Text.Name), "Destination")
        self.assertEqual(first.accessibleDescription(), "Choose a paired computer")
        self.assertEqual(second.accessibleName(), "Specific field")

    def test_beam_time_condition_fields_have_distinct_names(self):
        from beam_page import _ConditionFields
        from core.beam_editor import default_condition
        fields = _ConditionFields(default_condition("local_time"))
        self.addCleanup(fields.deleteLater)
        names = [QAccessible.queryAccessibleInterface(control).text(QAccessible.Text.Name)
                 for control in (fields.start, fields.end)]
        self.assertEqual(names, ["Time window start", "Time window end"])

    def test_elision_keeps_the_whole_machine_name_for_screen_readers(self):
        button = widgets.ElidingActionButton("A computer with a very long descriptive name")
        self.addCleanup(button.deleteLater)
        button.resize(80, 40)
        button._elide()
        self.assertNotEqual(button.text(), button.full_text)
        self.assertEqual(QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Name), button.full_text)
        button.set_full_text("A renamed computer with another very long name")
        self.assertEqual(button.accessibleName(), button.full_text)

    def test_arrangement_selection_announces_the_focused_computer(self):
        from diagram import AtlasCanvas
        canvas = AtlasCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.own_id = "here"
        canvas.tiles = {"here": {"x": 0, "y": 0, "w": 100, "h": 100},
                        "other": {"x": 100, "y": 0, "w": 100, "h": 100}}
        canvas.labels = {"other": "Office computer"}
        messages = []
        canvas.on_announce = messages.append
        self.assertTrue(canvas.focusNextPrevChild(True))
        self.assertEqual(messages, ["Selected computer: Office computer"])

    def test_unmodified_escape_cancels_recording_and_tab_leaves_it(self):
        for factory in (
            lambda callback: widgets.InputRecorder("F8", callback, lambda *_: 0),
            lambda callback: widgets.JumpKeyRecorder(callback),
        ):
            host = QWidget()
            layout = QVBoxLayout(host)
            recorded = []
            recorder = factory(lambda *args: recorded.append(args))
            after = QLineEdit()
            layout.addWidget(recorder)
            layout.addWidget(after)
            host.show()
            self.app.processEvents()
            if platform_parts.WAYLAND:
                # Wayland activates a new window after a compositor round trip, not within one event
                # pass; flush earlier deferred deletes first so they do not outlast the wait.
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QTest.qWaitForWindowActive(host)
            recorder.setFocus()
            recorder._toggle()
            QTest.keyClick(recorder, Qt.Key.Key_Escape)
            self.assertFalse(recorder.armed)
            self.assertFalse(recorded)
            recorder._toggle()
            QTest.keyClick(recorder, Qt.Key.Key_Tab)
            self.assertFalse(recorder.armed)
            self.assertTrue(after.hasFocus())
            self.assertFalse(recorded)
            host.close()
            host.deleteLater()

    def test_text_and_control_boundaries_in_both_appearances(self):
        for palette in (tokens.PALETTE, tokens.PALETTE_LIGHT):
            for background in ("ground", "panel", "well"):
                for foreground in ("ink", "ink_2", "ink_3", "signal", "amber", "fault"):
                    with self.subTest(background=background, foreground=foreground, ground=palette["ground"]):
                        self.assertGreaterEqual(contrast(palette[foreground], palette[background]), 4.5)
                self.assertGreaterEqual(contrast(palette["edge"], palette[background]), 3)

    def test_native_editors_and_placeholders_use_the_current_appearance(self):
        from PySide6.QtGui import QPalette
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            field = QLineEdit()
            field.setPlaceholderText("Computer address")
            field.ensurePolished()
            palette = field.palette()
            self.assertGreaterEqual(contrast(palette.color(QPalette.ColorRole.PlaceholderText).name(),
                                             theme.P["ground"]), 4.5)
            self.assertGreaterEqual(contrast(palette.color(QPalette.ColorRole.HighlightedText).name(),
                                             palette.color(QPalette.ColorRole.Highlight).name()), 4.5)
            field.deleteLater()
        theme.set_dark(True)
        theme.apply_stylesheet(self.app)


class PageAccessibilityTests(unittest.TestCase):
    def setUp(self):
        from test_pages_win import CrossingPageTest
        CrossingPageTest.setUp(self)

    def test_page_inputs_have_screen_reader_names_at_normal_and_large_zoom(self):
        from PySide6.QtWidgets import QAbstractButton, QAbstractItemView, QAbstractSpinBox, QPlainTextEdit, QSlider, QTextEdit
        import pages_win
        missing = []
        for zoom in (1, 2):
            self.page._set_zoom(zoom)
            for key in pages_win.KEYS:
                self.page._select_page(key)
                self.app.processEvents()
                root = self.page.stack.currentWidget()
                for control in root.findChildren(QWidget):
                    if not isinstance(control, (QAbstractButton, QAbstractItemView, QComboBox, QAbstractSpinBox, QLineEdit, QPlainTextEdit, QTextEdit, QSlider)):
                        continue
                    if not control.isVisibleTo(root) or control.focusPolicy() == Qt.FocusPolicy.NoFocus:
                        continue
                    if isinstance(control.parentWidget(), (QAbstractSpinBox, QComboBox)):
                        continue
                    interface = QAccessible.queryAccessibleInterface(control)
                    if not interface or not interface.text(QAccessible.Text.Name).strip():
                        missing.append((zoom, key, type(control).__name__, control.objectName()))
            for ledger in self.page._page_ledgers.values():
                for _item, capability in ledger._records:
                    ledger.select(capability.key)
                    self.app.processEvents()
                    for control in capability.controls.findChildren(QWidget):
                        if not isinstance(control, (QComboBox, QAbstractSpinBox, QLineEdit, QPlainTextEdit, QTextEdit, QSlider)):
                            continue
                        if not control.isVisibleTo(capability.controls) or control.focusPolicy() == Qt.FocusPolicy.NoFocus:
                            continue
                        if isinstance(control.parentWidget(), (QAbstractSpinBox, QComboBox)):
                            continue
                        interface = QAccessible.queryAccessibleInterface(control)
                        if not interface or not interface.text(QAccessible.Text.Name).strip():
                            missing.append((zoom, capability.key, type(control).__name__, control.objectName()))
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
