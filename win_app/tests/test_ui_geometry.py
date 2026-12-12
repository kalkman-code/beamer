"""Offscreen geometry regression bounds using production fonts and ink checks."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QScrollArea, QStyle, QStyleOptionButton, QVBoxLayout, QWidget

import diagram
import machines_win
import theme
import widgets
from core import i18n
from scripts.ui_audit.qt_audit import entry_findings, measure, text_measure


class AuditGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.app.setStyleSheet(theme.stylesheet())

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def page(self, item, width=800, height=160):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(item)
        layout.addStretch(1)
        scroll.setWidget(root)
        scroll.resize(width, height)
        scroll.show()
        self.addCleanup(scroll.deleteLater)
        self.settle()
        return scroll

    def test_entry_geometry_catches_content_and_inset_at_double_text_size(self):
        import re

        original = self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, original)
        self.app.setStyleSheet(re.sub(
            r"(font-size:\s*)([\d.]+)px",
            lambda match: f"{match[1]}{float(match[2]) * 2:g}px", original))
        port = QLineEdit("24820")
        port.setObjectName("listening_port")
        theme.keep_width_floor(port, lambda: widgets.field_text_width(port, "0123456789", 5))
        self.page(widgets.FormRow(widgets.label("Empfangsport dieses PCs", "key"), port))
        theme.run_font_hooks(port)
        self.settle()
        self.assertEqual(list(entry_findings(port)), [])
        port.setFixedWidth(35)
        port.setStyleSheet("padding: 0;")
        self.settle()
        self.assertEqual({finding["kind"] for finding in entry_findings(port)},
                         {"entry-inset", "entry-ink"})

        combo = QComboBox()
        combo.setPlaceholderText("Automatisch erkennen")
        combo.setFixedWidth(65)
        self.page(combo)
        self.assertIn("entry-ink", {finding["kind"] for finding in entry_findings(combo)})

    def test_large_action_leaves_padding_around_a_long_compound_word(self):
        button = widgets.ActionButton("Rechnerberechtigungen verwalten")
        button.setStyleSheet("font-size: 26px; padding: 5px 12px; border: 1px solid gray;")
        self.page(button)
        self.assertGreater(button.width(), 240)
        self.assertIsNone(text_measure(button))

    def test_wrapped_note_allocates_height_for_its_actual_width(self):
        note = widgets.label(
            "This screen decides, including when another machine drives it. On, a full-screen app here "
            "holds pointer crossings; shortcuts and jump keys still work. Off, another machine's pointer "
            "can go home or onward through the configured ways.", "note", wrap=True)
        self.page(note)
        self.assertIsNone(text_measure(note), f"actual note size {note.size().toTuple()}: {text_measure(note)}")

    def test_audit_measures_wrapped_switch_ink_in_both_dimensions(self):
        switch = widgets.Switch("Hold this PC's edges while an app on it is full screen")
        self.addCleanup(switch.deleteLater)
        switch.resize(183, switch.heightForWidth(183))
        self.assertIsNone(text_measure(switch))
        switch.resize(183, 30)
        self.assertEqual(text_measure(switch)['kind'], 'switch-ink')

    def test_choice_children_fit_their_allocated_row(self):
        choice = widgets.Choice((("auto", "Automatic"), ("same", "Same keys"), ("swap", "Swap keys")), 3, "auto")
        module = widgets.Module("Modifier keys")
        module.body.addWidget(choice.view)
        self.page(module, height=85)
        self.assertFalse(measure(module), measure(module))

    def peer(self):
        row = machines_win.PeerRow("synthetic", *([lambda *_: None] * 5))
        row.refresh({"port": 24820}, "Studio MacBook Pro with an exceptionally long mach",
                    SimpleNamespace(tone="off", word="Waiting", detail="Waiting for this machine."), "Mac",
                    cycle_mode="last")
        return row

    def test_direction_switches_have_separate_uncropped_tracks(self):
        row = self.peer()
        row.directions.setChecked(True)
        self.page(row, width=700, height=160)
        self.assertFalse(measure(row.direction_group), measure(row.direction_group))
        for text, width, height in (("This computer drives it", 178, 12),
                                    ("UnbreakableSwitchLabel", 60, 60)):
            with self.subTest(text=text, width=width, height=height):
                clipped = widgets.Switch(text)
                self.addCleanup(clipped.deleteLater)
                clipped.setFixedSize(width, height)
                finding = text_measure(clipped)
                self.assertIsNotNone(finding)
                self.assertEqual(finding["kind"], "switch-ink")
                self.assertGreater(finding["excess"], 1)

    def test_switch_off_knob_uses_quiet_ink(self):
        switch = widgets.Switch("Hide addresses")
        switch.resize(220, 30)
        image = QImage(switch.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        switch.render(image)
        x = round(switch.width() - switch.TRACK.width() - 2.5 + 2.5 + 7)
        y = round(switch.height() / 2)
        self.assertEqual(image.pixelColor(x, y), QColor(theme.colour("ink_2")))

    def test_translated_peer_rename_keeps_its_full_label_in_a_narrow_row(self):
        self.addCleanup(i18n.install, "en")
        for language in ("de", "ru"):
            with mock.patch.dict(os.environ, BEAMER_LANGUAGE=language):
                i18n.install(language)
                row = self.peer()
                row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                row.show()
                try:
                    for width in (160, 176, 192, 320):
                        with self.subTest(language=language, width=width):
                            row.resize(width, 500)
                            self.settle()
                            button = row.rename_button
                            option = QStyleOptionButton()
                            button.initStyleOption(option)
                            content = button.style().subElementRect(
                                QStyle.SubElement.SE_PushButtonContents, option, button)
                            self.assertLessEqual(button.fontMetrics().horizontalAdvance(button.text()), content.width())
                            self.assertLessEqual(button.mapTo(row, button.rect().topRight()).x(), row.width())
                finally:
                    row.close()
                    row.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    self.app.processEvents()

    def test_confirmation_ink_and_controls_fit(self):
        row = self.peer()
        row._ask(True)
        self.page(row, width=700, height=160)
        self.assertFalse(measure(row.confirm), measure(row.confirm))

    def test_machine_actions_stay_compact_and_left_aligned(self):
        row = self.peer()
        self.page(row, width=700, height=220)
        self.settle()
        self.assertLessEqual(row.rename_button.width(), row.rename_button.sizeHint().width())
        # Left out and Input direction are label-left rows, Remove sits beside Rename,
        # and the remaining actions start at the left of their strip.
        self.assertTrue(row._toggles.isAncestorOf(row.left_out))
        strip = row._computer_actions
        self.assertFalse(strip.isAncestorOf(row.left_out))

        def left(widget):
            return widget.mapTo(strip, QPoint()).x()

        self.assertTrue(row._direction_row.isAncestorOf(row.direction_choice))
        self.assertEqual(left(row.send_input), 0)
        self.assertTrue(row._name_line.isAncestorOf(row.remove_button))

    def test_diagram_reports_required_height_before_parent_allocation(self):
        drawing = diagram.ArrangementDiagram()
        drawing.set_machines([dict(key="desk", label="Desk", side="right", methods=["edge"],
                                   parts=["middle"], corner="top_right", chosen=True)], "F13", "double_tap", True)
        self.assertTrue(drawing.hasHeightForWidth())
        for width in (254, 361, 800):
            drawing.resize(width, 100)
            self.assertGreaterEqual(drawing.heightForWidth(width), drawing._height())


if __name__ == "__main__":
    unittest.main()
