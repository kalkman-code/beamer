import json
import math
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import machines_win
from render_artefacts import head_sha, render_output
import theme


class PairCodeRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        previous_font = cls.app.font()
        previous_stylesheet = cls.app.styleSheet()
        previous_dark = theme.is_dark()
        cls.addClassCleanup(theme.set_dark, previous_dark)
        cls.addClassCleanup(cls.app.setStyleSheet, previous_stylesheet)
        cls.addClassCleanup(cls.app.setFont, previous_font)
        # The pixel threshold measures pale digit ink, so a prior window's light palette cannot leak in.
        theme.set_dark(True)
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.app.setStyleSheet(theme.stylesheet())

    def _dispose_widget(self, widget):
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def setUp(self):
        self.sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.sheet.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.sheet.select_step("code")
        self.sheet.resize(432, 900)
        self.sheet.show()
        self.app.processEvents()
        self.addCleanup(self._dispose_widget, self.sheet)

    def test_full_digit_ink_fits_at_minimum_width_and_larger_text(self):
        self.sheet.show_code("482913", 60, "", None, "")
        self.sheet.code.setText("123456")
        for larger in (False, True):
            for widget in (self.sheet.code_label, self.sheet.code):
                with self.subTest(larger=larger, widget=type(widget).__name__):
                    if larger:
                        widget.setFont(theme.mono_font(widget.font().pixelSize() + 12))
                        self.app.processEvents()
                    self.sheet.resize(self.sheet.minimumSizeHint().width(), 900)
                    self.app.processEvents()
                    digits = widget.text().replace(" ", "")
                    self.assertEqual(len(digits), 6)
                    metrics = QFontMetricsF(widget.font())
                    for digit, cell in zip(digits, widget.digit_cells()):
                        self.assertTrue(QRectF(widget.rect()).contains(cell), (widget.size(), cell))
                        bounds = metrics.tightBoundingRect(digit)
                        baseline = cell.center() - bounds.center()
                        placed = bounds.translated(QPointF(round(baseline.x()), round(baseline.y())))
                        self.assertTrue(cell.contains(placed), (digit, cell, placed))

    def test_pairing_methods_only_describe_the_fields_they_show(self):
        sheet = self.sheet
        sheet.back_to_methods()
        self.assertTrue(sheet.choose_box.isVisible())
        self.assertFalse(sheet.code.isVisible())
        self.assertFalse(sheet.address.isVisible())

        sheet.code_method_button.click()
        self.assertTrue(sheet.host_instructions.isVisible())
        self.assertIn("go back and choose Enter an address", sheet.host_instructions.text().replace("\u00a0", " "))
        self.assertTrue(sheet.none_heard.isVisible())
        self.assertNotIn("choose IP address", sheet.none_heard.text().replace("\u00a0", " ").lower())
        self.assertTrue(sheet.code.isVisible())
        self.assertFalse(sheet.address.isVisible())
        sheet.code.setFocus()
        QTest.keyClicks(sheet.code, "482913")
        self.assertTrue(sheet.pair_prompt.isVisible())
        self.assertIn("choose IP\u00a0address first", sheet.pair_prompt.text())
        self.assertNotIn("enter", sheet.pair_prompt.text().lower())
        self.assertNotIn("enter its address", sheet.pair_prompt.text())

        sheet.back_button.click()
        sheet.address_method_button.click()
        self.assertFalse(sheet.network_box.isVisible())
        self.assertTrue(sheet.address.isVisible())
        self.assertIn("choose Pairing code and show a code", sheet.address_instructions.text())
        self.assertTrue(sheet.code.isVisible())

        sheet.back_button.click()
        sheet.nearby_method_button.click()
        sheet.set_nearby({"state": "searching", "seconds_left": 60})
        self.assertTrue(sheet.nearby_note.isVisible())
        self.assertEqual(sheet.nearby_note.text(), "Press Pair nearby on the other\u00a0computer.")
        self.assertFalse(sheet.address.isVisible())
        self.assertFalse(sheet.code.isVisible())

    def test_hidden_nearby_candidate_uses_a_distinct_rendered_name(self):
        self.sheet._hide_addresses = lambda: True
        self.sheet.select_step("nearby")
        peer = {"id": "candidate", "name": "Computer 2", "address": "192.0.2.5",
                "platform": "macos", "pairing": 3}
        self.sheet.set_nearby({"state": "choosing", "seconds_left": 50,
                               "peers": [peer], "peer": None})
        button = self.sheet.nearby_group.buttons()[0]
        self.app.processEvents()
        image = button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertIn("Nearby device 1", button.accessibleName())
        self.assertNotIn("Computer 2", button.accessibleName())
        self.assertNotIn("192.0.2.5", button.accessibleName())
        self.assertGreater(ink, 30, "the distinct anonymised name must paint in the candidate row")
        self.sheet.set_nearby({"state": "confirm", "seconds_left": 35,
                               "peers": [peer], "peer": peer, "sas": "0042831", "attempt": "attempt-1"})
        self.assertEqual(self.sheet.nearby_peer.text(), "Selected: Nearby device 1\u00a0·\u00a0Mac")
        self.assertNotIn("Computer 2", self.sheet.nearby_peer.text())
        self.assertNotIn("192.0.2.5", self.sheet.nearby_peer.text())

    def test_p11_hidden_candidate_name_is_stable_when_discovery_order_changes(self):
        self.sheet._hide_addresses = lambda: True
        self.sheet.select_step("nearby")
        first = {"id": "candidate-a", "name": "workstation-a.example", "address": "192.0.2.5",
                 "reply_port": 24821, "platform": "windows", "pairing": 3}
        second = {"id": "candidate-b", "name": "workstation-b.example", "address": "192.0.2.6",
                  "reply_port": 24821, "platform": "macos", "pairing": 3}
        selected_labels = []
        for width, height, peers in ((432, 540, [first, second]), (1227, 1333, [second, first])):
            self.sheet.resize(width, height)
            self.sheet.set_nearby({"state": "choosing", "seconds_left": 50,
                                   "peers": peers, "peer": None})
            self.app.processEvents()
            button = next(item for item in self.sheet.nearby_group.buttons()
                          if item.property("nearby_peer") == first)
            image = button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
            ink = sum(1 for y in range(image.height()) for x in range(image.width())
                      if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
            label = button.accessibleName()
            self.assertIn("Nearby device 1", label)
            self.assertNotIn("workstation-a.example", label)
            self.assertGreater(ink, 30, "the private candidate label must paint at both window sizes")
            self.sheet.set_nearby({"state": "exchanging", "seconds_left": 45,
                                   "peers": peers, "peer": first})
            self.app.processEvents()
            selected = self.sheet.nearby_peer.text()
            self.assertIn("Nearby device 1", selected)
            self.assertNotIn("192.0.2.5", selected)
            selected_labels.append(selected)
        self.assertEqual(selected_labels[0], selected_labels[1])

    def test_code_prompt_routes_to_the_address_field_before_requesting_an_address(self):
        self.sheet.select_step("code")
        self.sheet.code.setText("482913")
        self.sheet._typed_code("482913")
        self.app.processEvents()
        image = self.sheet.pair_prompt.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertFalse(self.sheet.address.isVisible())
        self.assertIn("choose IP\u00a0address first", self.sheet.pair_prompt.text())
        self.assertNotIn("enter", self.sheet.pair_prompt.text().lower())
        self.assertNotIn("enter its address below", self.sheet.pair_prompt.text())
        self.assertGreater(ink, 10, "the recovery instruction must render while the address field is hidden")

    def test_long_nearby_candidate_uses_the_row_width_and_keeps_its_hostname_together(self):
        self.sheet.resize(900, 900)
        self.sheet.select_step("nearby")
        peer = {"id": "candidate", "name": "pairing-fixture-with-a-long-hostname.example",
                "address": "192.0.2.20", "platform": "windows", "pairing": 3}
        self.sheet.set_nearby({"state": "choosing", "seconds_left": 50,
                               "peers": [peer], "peer": None})
        self.app.processEvents()
        button = self.sheet.nearby_group.buttons()[0]
        image = button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertGreater(button.width(), 700, "the candidate row must use available panel width")
        self.assertIn("pairing\N{NON-BREAKING HYPHEN}fixture", button.text())
        self.assertIn("Windows", button.text())
        self.assertIn("Windows\N{NO-BREAK SPACE}·\N{NO-BREAK SPACE}192.0.2.20", button.text())
        self.assertGreater(ink, 30, "the full-width candidate text must paint")

    def test_nearby_confirmation_digits_render_in_the_same_six_boxes_as_pairing_codes(self):
        self.sheet.select_step("nearby")
        self.sheet.set_nearby({"state": "confirm", "seconds_left": 35, "peers": [], "peer": None,
                               "sas": "0123456", "attempt": "attempt-1"})
        self.app.processEvents()
        self.assertEqual(self.sheet.nearby_digits.text(), "012 3456")
        self.assertIsInstance(self.sheet.nearby_digits, machines_win.PairCodeLabel)
        self._assert_box_borders(self.sheet.nearby_digits)

    def test_qr_caption_uses_the_qr_width_instead_of_wrapping_into_a_narrow_column(self):
        from unittest.mock import patch

        rows = [[False] * 21 for _ in range(21)]
        with patch.object(machines_win.feature_flags, "PHONE_FEATURES", True), \
                patch.object(machines_win.feature_flags, "PAIRING_QR_VISIBLE", True):
            self.sheet.show_code("012345", 60, "", rows, "")
        self.app.processEvents()
        self.assertEqual(self.sheet.qr_caption.minimumWidth(), self.sheet.qr.width())
        self.assertGreaterEqual(self.sheet.qr_caption.width(), self.sheet.qr.width())
        if folder := os.environ.get("BEAMER_PAIRUI_RENDERS"):
            caption = self.sheet.qr_caption.geometry().translated(
                self.sheet.qr_caption.mapTo(self.sheet.code_box, self.sheet.qr_caption.rect().topLeft()))
            report = {"version": 1, "source": {"sha": head_sha(),
                "platform": "windows-qt", "units": "px"},
                "expectedScenes": ["pair-dialog/qr-caption"],
                "scenes": [{"id": "pair-dialog/qr-caption", "containers": [{
                    "id": "pairing-code", "rect": [0, 0, self.sheet.code_box.width(), self.sheet.code_box.height()],
                    "minInset": 0, "texts": [{"id": "qr-caption", "rect": [caption.x(), caption.y(),
                                                                              caption.width(), caption.height()]}],
                }]}]}
            (Path(folder) / "uifix4-pair-dialog-geometry.json").write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8")

    def test_p20_nearby_digits_keep_the_pair_code_box_treatment_at_minimum_and_large_sizes(self):
        scenes = []
        self.sheet.show_code("012345", 60, "192.0.2.20", None, "")
        self.app.processEvents()
        code_borders = self.sheet.code_label._cell_rectangles()
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.sheet.resize(width, height)
                self.sheet.select_step("nearby")
                self.sheet.set_nearby({"state": "confirm", "seconds_left": 35, "peers": [], "peer": None,
                                       "sas": "0123456", "attempt": "attempt-1"})
                self.app.processEvents()
                widget = self.sheet.nearby_digits
                image = widget.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                self._assert_box_borders(widget)
                cells = widget._cell_rectangles()
                self.assertEqual(len(cells), 7)  # core.easy_pair.SAS_DIGITS, one box each
                self.assertEqual(widget.text(), "012 3456")
                self.assertEqual(widget.property("vernier"), "code")
                self.assertGreater(image.width(), 0)
                self.assertEqual(len(code_borders), 6)
                rect = widget.geometry()
                scenes.append({"id": f"nearby-code-treatment-{width}x{height}", "containers": [{
                    "id": "nearby-code", "rect": [0, 0, width, height], "minInset": 0,
                    "texts": [{"id": "nearby-digits", "rect": [rect.x(), rect.y(), rect.width(), rect.height()]}],
                }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        report = {"version": 1, "source": {"sha": head_sha(),
            "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes}
        (output / "p20-nearby-code-geometry.json").write_text(json.dumps(report, indent=2) + "\n")

    def test_p24_orphan_recovery_words_stay_with_their_phrase_in_rendered_labels(self):
        from core import pairing, peerlist

        scenes = []
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.sheet.resize(width, height)
                self.sheet.select_step("code")
                self.sheet.code.setText("482913")
                self.sheet._typed_code("482913")
                prompt = self.sheet.pair_prompt.text()
                self.assertIn("IP\u00a0address", prompt)
                error = peerlist.pairing_error_text(Exception(pairing.ERROR_VERSION), "PC")
                nearby = peerlist.nearby_pairing_message("expired")
                self.assertIn("to\u00a0pair.", error)
                self.assertIn("another\u00a0method", nearby)
                self.sheet.host_note.setText(error)
                self.sheet.host_note.show()
                self.sheet.nearby_box.show()
                self.sheet.nearby_note.setText(nearby)
                self.sheet.nearby_note.show()
                self.app.processEvents()
                rendered = []
                for name, label in (("address-prompt", self.sheet.pair_prompt),
                                    ("expired-error", self.sheet.host_note),
                                    ("nearby-expired", self.sheet.nearby_note)):
                    image = label.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    ink = sum(1 for y in range(image.height()) for x in range(image.width())
                              if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
                    self.assertGreater(ink, 10, f"{name} must paint at this window size")
                    rect = label.geometry()
                    rendered.append({"id": name, "rect": [rect.x(), rect.y(), rect.width(), rect.height()]})
                scenes.append({"id": f"orphan-recovery-copy-{width}x{height}", "containers": [{
                    "id": "pairing-sheet", "rect": [0, 0, width, height], "minInset": 0, "texts": rendered,
                }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p24-orphan-recovery-copy-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_p27_terminal_and_waiting_statuses_have_no_empty_band_below_the_message(self):
        scenes = []
        states = ("expired", "not_saved", "refused", "waiting")
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            for state in states:
                with self.subTest(width=width, height=height, state=state):
                    self.sheet.resize(width, height)
                    self.sheet.select_step("nearby")
                    self.sheet.set_nearby({"state": state, "seconds_left": 35, "peers": [],
                                           "peer": None, "sas": "0123456" if state == "waiting" else None,
                                           "attempt": "attempt-1" if state == "waiting" else None})
                    self.app.processEvents()
                    note_image = self.sheet.nearby_note.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    ink = sum(1 for y in range(note_image.height()) for x in range(note_image.width())
                              if note_image.pixelColor(x, y).alpha() and note_image.pixelColor(x, y).lightness() < 220)
                    self.assertGreater(ink, 10, "nearby status must render")
                    box = self.sheet.nearby_box
                    note = self.sheet.nearby_note
                    note_rect = note.rect().translated(note.mapTo(box, QPoint()))
                    self.assertTrue(box.contentsRect().contains(note_rect))
                    back = self.sheet.back_button
                    self.assertTrue(back.isVisibleTo(self.sheet))
                    self.assertEqual(back.accessibleName(), "Back to pairing methods")
                    if state == "waiting":
                        following = self.sheet.nearby_count
                        self.assertTrue(following.isVisibleTo(box))
                        following_rect = following.rect().translated(following.mapTo(box, QPoint()))
                        gap = following_rect.top() - note_rect.bottom() - 1
                        self.assertGreaterEqual(gap, 0)
                        self.assertLessEqual(gap, 16, f"{state} leaves {gap}px below its status")
                    else:
                        self.assertTrue(self.sheet.nearby_back_button.isHidden())
                        self.assertTrue(self.sheet.nearby_count.isHidden())
                        gap = box.contentsRect().bottom() - note_rect.bottom()
                        self.assertLessEqual(gap, 16, f"{state} leaves {gap}px below its status")
                        self.assertLess(back.mapTo(self.sheet, back.rect().bottomLeft()).y(),
                                        note.mapTo(self.sheet, QPoint()).y())
                        following = back
                    note_top = note.mapTo(self.sheet, QPoint())
                    following_top = following.mapTo(self.sheet, QPoint())
                    scenes.append({"id": f"nearby-status-{state}-{width}x{height}", "containers": [{
                        "id": "nearby-status-panel", "rect": [0, 0, width, height], "minInset": 0,
                        "texts": [
                            {"id": "status", "rect": [note_top.x(), note_top.y(), note.width(), note.height()]},
                            {"id": "next-content", "rect": [following_top.x(), following_top.y(), following.width(),
                                following.height()]},
                        ],
                    }]})
                    cancel = self.sheet._on_cancel_nearby = Mock()
                    back.click()
                    cancel.assert_called_once_with()
                    self.assertEqual(self.sheet.step, "choose")
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p27-nearby-status-spacing-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_nearby_method_renders_as_a_choice_not_a_selected_primary(self):
        self.sheet.select_step("choose")
        self.app.processEvents()
        image = self.sheet.nearby_method_button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        panel = QColor(theme.colour("panel"))
        primary = QColor(theme.colour("ink"))
        panel_fill = 0
        primary_fill = 0
        for y in range(5, image.height() - 5):
            for x in range(5, image.width() - 5):
                colour = image.pixelColor(x, y)
                distance = max(abs(colour.red() - panel.red()), abs(colour.green() - panel.green()),
                               abs(colour.blue() - panel.blue()))
                if distance < 12:
                    panel_fill += 1
                distance = max(abs(colour.red() - primary.red()), abs(colour.green() - primary.green()),
                               abs(colour.blue() - primary.blue()))
                if distance < 12:
                    primary_fill += 1
        area = max(1, (image.width() - 10) * (image.height() - 10))
        self.assertGreater(panel_fill / area, 0.7, "the available method must render with the panel background")
        self.assertLess(primary_fill / area, 0.08,
                        "an unselected pairing method must not render with the filled primary background")

    def test_p30_pair_nearby_has_the_same_unselected_pixels_in_both_themes_and_sizes(self):
        previous = theme.is_dark()
        samples = []
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                self.app.setStyleSheet(theme.stylesheet())
                for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                                      (1227, 1333)):
                    self.sheet.resize(width, height)
                    self.sheet.select_step("choose")
                    self.app.processEvents()
                    image = self.sheet.nearby_method_button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    colors = [image.pixelColor(x, y) for y in range(5, image.height() - 5)
                              for x in range(5, image.width() - 5)]
                    self.assertGreater(len(colors), 40, "Pair nearby must paint at minimum and large sizes")
                    primary = QColor(theme.colour("ink"))
                    primary_fill = sum(1 for color in colors if max(abs(color.red() - primary.red()),
                                          abs(color.green() - primary.green()), abs(color.blue() - primary.blue())) < 12)
                    self.assertGreater(len(colors), 40, "Pair nearby must paint its label and button surface")
                    self.assertLess(primary_fill / len(colors), 0.08,
                                    "Pair nearby must not paint as the selected primary action")
                    samples.append((dark, width, height, image.width(), image.height()))
        finally:
            theme.set_dark(previous)
            self.app.setStyleSheet(theme.stylesheet())
        self.assertEqual(len(samples), 4)

    def test_p28_address_mode_places_the_visible_field_before_help_at_minimum_and_large_sizes(self):
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.sheet.resize(width, height)
                self.sheet.select_step("address")
                self.app.processEvents()
                self.assertTrue(self.sheet.address_box.isVisible())
                self.assertFalse(self.sheet.network_box.isVisible())
                self.assertFalse(self.sheet.entry_heading.isVisible())
                self.assertTrue(self.sheet.address.isVisible())
                self.assertGreater(self.sheet.address.y(), self.sheet.address_instructions.y())
                field = self.sheet.address.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                pixels = sum(1 for y in range(field.height()) for x in range(field.width())
                             if field.pixelColor(x, y).alpha())
                self.assertGreater(pixels, 40, "the address field must visibly render in IP-address mode")

    def test_nearby_expiry_text_ends_at_the_right_edge_of_its_rendered_column(self):
        self.sheet.select_step("nearby")
        self.sheet.set_nearby({"state": "searching", "seconds_left": 60, "peers": []})
        self.app.processEvents()
        image = self.sheet.nearby_count.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = QColor(theme.colour("ink"))
        points = [(x, y) for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and
                  max(abs(image.pixelColor(x, y).red() - ink.red()),
                      abs(image.pixelColor(x, y).green() - ink.green()),
                      abs(image.pixelColor(x, y).blue() - ink.blue())) < 40]
        self.assertTrue(points, "the expiry label must render")
        self.assertGreater(max(x for x, _ in points), image.width() * 0.75,
                           "nearby expiry must align with the right edge like code expiry")

    def test_address_mode_renders_its_field_before_secondary_network_help(self):
        scenes = []
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.sheet.resize(width, height)
                self.sheet.select_step("address")
                self.app.processEvents()
                field = self.sheet.address.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                help_link = self.sheet.network_help_button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                field_ink = sum(1 for y in range(field.height()) for x in range(field.width())
                                if field.pixelColor(x, y).alpha() and field.pixelColor(x, y).lightness() < 230)
                help_ink = sum(1 for y in range(help_link.height()) for x in range(help_link.width())
                               if help_link.pixelColor(x, y).alpha() and help_link.pixelColor(x, y).lightness() < 230)
                self.assertGreater(field_ink, 20, "the address entry must paint in address mode")
                self.assertGreater(help_ink, 10, "network setup help must remain available")
                self.assertTrue(self.sheet.entry_heading.isHidden(), "the code heading must leave address mode")
                self.assertLess(self.sheet.address.mapTo(self.sheet.address_box, self.sheet.address.rect().topLeft()).y(),
                                self.sheet.network_help_button.mapTo(self.sheet.address_box,
                                                                    self.sheet.network_help_button.rect().topLeft()).y(),
                                "the address field must precede secondary network help")
                scene = {"id": f"address-order-{width}x{height}", "containers": [{
                    "id": "address-form", "rect": [0, 0, width, height], "minInset": 0,
                    "texts": [{"id": "address-field", "rect": [self.sheet.address.x(), self.sheet.address.y(),
                               self.sheet.address.width(), self.sheet.address.height()]},
                              {"id": "network-help", "rect": [self.sheet.network_help_button.x(),
                               self.sheet.network_help_button.y(), self.sheet.network_help_button.width(),
                               self.sheet.network_help_button.height()]}],
                }]}
                scenes.append(scene)
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p28-address-order-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")

    def test_pairing_code_header_exit_replaces_the_inner_cancel_button(self):
        self.sheet.show_code("482913", 60, "192.0.2.20", None, "")
        for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                              (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.sheet.resize(width, height)
                self.app.processEvents()
                self.assertEqual(self.sheet.back_button.text(), "Back")
                self.assertTrue(self.sheet.back_button.isVisible())
                self.assertTrue(self.sheet.cancel_button.isHidden())
                image = self.sheet.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                dark_pixels = sum(1 for y in range(image.height()) for x in range(image.width())
                                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 70)
                self.assertGreater(dark_pixels, 20, "the host code and its single Back exit must render")

    def test_p29_expired_code_status_has_clear_rendered_contrast_in_both_themes_and_sizes(self):
        def luminance(color):
            channels = [color.redF(), color.greenF(), color.blueF()]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                      for value in channels]
            return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

        previous = theme.is_dark()
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                self.app.setStyleSheet(theme.stylesheet())
                for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                                      (1227, 1333)):
                    with self.subTest(dark=dark, width=width, height=height):
                        self.sheet.resize(width, height)
                        self.sheet.select_step("nearby")
                        self.sheet.set_nearby({"state": "expired", "seconds_left": 0, "peers": [],
                                               "peer": None})
                        self.app.processEvents()
                        label = self.sheet.nearby_note
                        self.assertIn("expired", label.text().lower())
                        self.assertEqual(label.property("vernier"), "note-fault")
                        image = label.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                        visible_ink = sum(1 for y in range(image.height()) for x in range(image.width())
                                          if image.pixelColor(x, y).alpha() and
                                          image.pixelColor(x, y).lightness() < 230)
                        self.assertGreater(visible_ink, 12, "the expired-state words must render")
                        foreground, background = QColor(theme.colour("fault")), QColor(theme.colour("ground"))
                        high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
                        self.assertGreater((high + 0.05) / (low + 0.05), 3.0,
                                           "the expired-code tone must remain readable on the page ground")
        finally:
            theme.set_dark(previous)
            self.app.setStyleSheet(theme.stylesheet())

    def _pixel_metrics(self, widget, digit):
        cells = widget.digit_cells()
        self.assertEqual(len(cells), 6)
        image = widget.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        scale = image.devicePixelRatio()
        result = []
        for index, cell in enumerate(cells):
            left = max(0, math.ceil(cell.left() * scale - 0.5))
            top = max(0, math.ceil(cell.top() * scale - 0.5))
            right = min(image.width(), math.ceil(cell.right() * scale - 0.5))
            bottom = min(image.height(), math.ceil(cell.bottom() * scale - 0.5))
            points = []
            for y in range(top, bottom):
                for x in range(left, right):
                    colour = image.pixelColor(x, y)
                    if colour.red() > 175 and colour.green() > 175 and colour.blue() > 165:
                        points.append((x, y))
            if not points:
                result.append(None)
                continue
            ink_box = (min(x for x, _ in points), min(y for _, y in points),
                       max(x for x, _ in points), max(y for _, y in points))
            box_centre = (cell.center().x() * scale, cell.center().y() * scale)
            ink_centre = ((ink_box[0] + ink_box[2] + 1) / 2,
                          (ink_box[1] + ink_box[3] + 1) / 2)
            result.append({"digit": digit, "slot": index,
                           "dx": round(ink_centre[0] - box_centre[0], 3),
                           "dy": round(ink_centre[1] - box_centre[1], 3)})
        return result

    def _save(self, widget, name):
        root = Path(__file__).resolve().parents[2] / "renders" / "qt"
        root.mkdir(parents=True, exist_ok=True)
        widget.grab().save(str(root / name))

    def _save_atlas(self, images, name):
        from PySide6.QtGui import QPainter

        first = images[0]
        atlas = QImage(first.width(), first.height() * len(images), QImage.Format.Format_ARGB32)
        atlas.fill(QColor(theme.colour("ground")))
        painter = QPainter(atlas)
        for index, image in enumerate(images):
            image.setDevicePixelRatio(1)
            painter.drawImage(0, index * image.height(), image)
        painter.end()
        root = Path(__file__).resolve().parents[2] / "renders" / "qt"
        root.mkdir(parents=True, exist_ok=True)
        atlas.save(str(root / name))

    @staticmethod
    def _name(view, widget, width=None):
        scale = widget.grab().devicePixelRatio()
        width_tag = f"-{width}px" if width else ""
        return f"{view}{width_tag}-{scale:g}x.png"

    def _assert_box_borders(self, widget):
        image = widget.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        scale = image.devicePixelRatio()
        edge = QColor(theme.colour("edge"))
        for cell in widget._cell_rectangles():
            self.assertGreaterEqual(cell.left(), 0, f"cell extends left of its widget: {cell}, {widget.size()}")
            self.assertLessEqual(cell.right(), widget.width(), f"cell extends right of its widget: {cell}, {widget.size()}")
            self.assertGreaterEqual(cell.top(), 0, f"cell extends above its widget: {cell}, {widget.size()}")
            self.assertLessEqual(cell.bottom(), widget.height(), f"cell extends below its widget: {cell}, {widget.size()}")
            x = round(cell.center().x() * scale)
            y = round(cell.top() * scale)
            found = False
            for px in range(x - 2, x + 3):
                for py in range(y - 2, y + 3):
                    if not (0 <= px < image.width() and 0 <= py < image.height()):
                        continue
                    colour = image.pixelColor(px, py)
                    if max(abs(colour.red() - edge.red()), abs(colour.green() - edge.green()),
                           abs(colour.blue() - edge.blue())) < 24:
                        found = True
            self.assertTrue(found, f"missing rendered cell border near {(x, y)}")

    def test_typed_digits_are_ink_centred_in_six_boxes_for_every_digit(self):
        measurements = []
        for width in (432, 640):
            self.sheet.resize(width, 900)
            self.app.processEvents()
            samples = []
            for digit in "0123456789":
                with self.subTest(width=width, digit=digit):
                    self.sheet.code.setText(digit * 6)
                    self.app.processEvents()
                    offsets = self._pixel_metrics(self.sheet.code, digit)
                    self.assertTrue(all(offset is not None for offset in offsets), offsets)
                    measurements.extend(offsets)
                    samples.append(self.sheet.code.grab().toImage())
            self._save_atlas(samples, self._name("digits-typed", self.sheet.code, width))
            self.sheet.code.setText("012345")
            self.app.processEvents()
            self._save(self.sheet, self._name("sheet-typed", self.sheet, width))
            self._assert_box_borders(self.sheet.code)
            self.sheet.code.clear()
            self.app.processEvents()
            self._save(self.sheet, self._name("sheet-empty", self.sheet, width))
            self._assert_box_borders(self.sheet.code)
            self.assertTrue(all(offset is None for offset in self._pixel_metrics(self.sheet.code, "")))
        self._write_measurements("typed", measurements)
        self.assertTrue(all(abs(offset[axis]) <= 1 for offset in measurements for axis in ("dx", "dy")),
                        measurements)

    def test_shown_digits_are_ink_centred_in_six_boxes_for_every_digit(self):
        measurements = []
        for width in (432, 640):
            self.sheet.resize(width, 900)
            self.app.processEvents()
            samples = []
            for digit in "0123456789":
                with self.subTest(width=width, digit=digit):
                    self.sheet.show_code(digit * 6, 60, "192.0.2.1:51820", None, "")
                    self.app.processEvents()
                    offsets = self._pixel_metrics(self.sheet.code_label, digit)
                    self.assertTrue(all(offset is not None for offset in offsets), offsets)
                    measurements.extend(offsets)
                    samples.append(self.sheet.code_label.grab().toImage())
            self._save_atlas(samples, self._name("digits-shown", self.sheet.code_label, width))
            self.sheet.show_code("012345", 60, "192.0.2.1:51820", None, "")
            self.app.processEvents()
            self._save(self.sheet, self._name("sheet-shown", self.sheet, width))
            self._assert_box_borders(self.sheet.code_label)
        self._write_measurements("shown", measurements)
        self.assertTrue(all(abs(offset[axis]) <= 1 for offset in measurements for axis in ("dx", "dy")),
                        measurements)

    def test_pair_action_precedes_the_machines_list(self):
        module = machines_win.MachinesModule(*([lambda *_: None] * 6))
        self.addCleanup(self._dispose_widget, module)
        module.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        module.resize(560, 300)
        module.show()
        self.app.processEvents()
        button_y = module.pair_button.mapTo(module, module.pair_button.rect().topLeft()).y()
        empty_y = module.empty.mapTo(module, module.empty.rect().topLeft()).y()
        self._save(module, self._name("machines-empty", module))
        self.assertLess(button_y, empty_y)
        entry = {"token": "test-machine", "name": "Studio", "platform": "macos", "port": 24820,
                 "host": "192.0.2.10", "send": True, "allow_drive": False, "in_use": True}
        state = machines_win.peers_view.PeerState("amber", "Waiting", "Looking for Studio.")
        module.set_peers([(entry, "Studio", state, "Mac · 192.0.2.10 · port 24820")], cycle_mode="last")
        self.app.processEvents()
        row = module.rows["test-machine"]
        button_y = module.pair_button.mapTo(module, module.pair_button.rect().topLeft()).y()
        row_y = row.mapTo(module, row.rect().topLeft()).y()
        self.assertLess(button_y, row_y)
        self._save(module, self._name("machines-filled", module))

    def test_paste_and_backspace_keep_the_six_digit_editing_contract(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        self.sheet.code.setFocus()
        self.app.clipboard().setText("123 456")
        QTest.keyClick(self.sheet.code, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.sheet.code.text(), "123456")
        self._save(self.sheet, self._name("sheet-typed-input", self.sheet, 432))
        QTest.keyClick(self.sheet.code, Qt.Key.Key_Backspace)
        self.assertEqual(self.sheet.code.text(), "12345")

    def test_cell_click_shift_selection_drag_and_final_backspace_follow_visible_slots(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        code = self.sheet.code
        code.setText("123456")
        cells = code._cell_rectangles()
        point = lambda index, after=False: QPoint(round(cells[index].center().x() + (1 if after else -1)), round(cells[index].center().y()))
        QTest.mouseClick(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(0))
        QTest.mouseClick(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, point(3))
        self.assertEqual(code.selectedText(), "123")

        code.setText("123456")
        QTest.mousePress(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(0))
        QTest.mouseMove(code, point(5, True))
        QTest.mouseRelease(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(5, True))
        self.assertEqual(code.selectedText(), "123456")

        code.setText("123456")
        last = cells[5]
        QTest.mouseClick(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(round(last.right() - 1), round(last.center().y())))
        self.assertEqual(code.cursorPosition(), 6)
        QTest.keyClick(code, Qt.Key.Key_Backspace)
        self.assertEqual(code.text(), "12345")

        code.setText("123456")
        code.setCursorPosition(6)
        QTest.mouseClick(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, point(2))
        self.assertEqual(code.selectedText(), "3456")
        QTest.mouseDClick(code, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(2))
        self.assertEqual(code.selectedText(), "3")

    def test_shown_code_selection_uses_the_six_visible_cells(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        label = self.sheet.code_label
        self.sheet.show_code("123456", 60, "192.0.2.1:51820", None, "")
        cells = label._cell_rectangles()
        point = lambda index, after=False: QPoint(round(cells[index].center().x() + (1 if after else -1)), round(cells[index].center().y()))
        QTest.mousePress(label, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(0))
        QTest.mouseMove(label, point(5, True))
        QTest.mouseRelease(label, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(5, True))
        self.assertEqual(label.selectedText(), "123 456")
        QTest.mouseClick(label, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(5, True))
        QTest.mouseClick(label, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, point(2))
        self.assertEqual(label.selectedText(), "3 456")
        QTest.mouseDClick(label, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point(2))
        self.assertEqual(label.selectedText(), "3")

    def test_pairing_method_buttons_share_size_without_wrapping_across_languages_and_widths(self):
        from core import i18n

        previous_language = i18n.language()
        try:
            for code in i18n.LANGUAGES:
                i18n.install(code)
                sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
                sheet.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                sheet.select_step("choose")
                try:
                    for width in (720, 620, 520, 432):
                        with self.subTest(language=code, width=width):
                            sheet.resize(width, 400)
                            sheet.show()
                            self.app.processEvents()
                            buttons = list(sheet.method_buttons.values())
                            widths = [button.width() for button in buttons]
                            heights = [button.height() for button in buttons]
                            self.assertTrue(all(w > 0 for w in widths), widths)
                            self.assertTrue(all(h > 0 for h in heights), heights)
                            self.assertEqual(max(widths) - min(widths), 0,
                                             f"method buttons must share width in {code}@{width}: {widths}")
                            self.assertEqual(max(heights) - min(heights), 0,
                                             f"method buttons must share height in {code}@{width}: {heights}")
                            rects = []
                            for button in buttons:
                                hint = button.sizeHint()
                                self.assertGreaterEqual(button.width(), hint.width(),
                                                        f"button clipped {button.text()!r} in {code}@{width}")
                                self.assertLessEqual(button.height(), max(hint.height(), machines_win.widgets.MIN_TARGET) + 4,
                                                     f"button wrapped {button.text()!r} in {code}@{width}")
                                rects.append(button.geometry())
                            for index, first in enumerate(rects):
                                self.assertTrue(sheet.method_button_row.rect().contains(first),
                                                f"button outside row in {code}@{width}: {first} vs {sheet.method_button_row.rect()}")
                                for second in rects[index + 1:]:
                                    self.assertFalse(first.intersects(second),
                                                     f"buttons overlapped in {code}@{width}: {first} vs {second}")
                finally:
                    self._dispose_widget(sheet)
        finally:
            i18n.install(previous_language)

    def _write_measurements(self, state, measurements):
        scale = QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1
        path = Path(__file__).resolve().parents[2] / "renders" / "qt" / f"metrics-{state}-{scale:g}x.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"scale": scale, "measurements": measurements}, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
