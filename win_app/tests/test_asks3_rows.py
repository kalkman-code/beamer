"""Offscreen settings qualification without native services, focus or input events."""

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
import shiboken6
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtGui import QFontMetricsF, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QAbstractButton, QComboBox, QDoubleSpinBox,
                               QLabel, QLineEdit, QPlainTextEdit, QScrollArea, QSlider,
                               QPushButton, QSpinBox, QStyle, QStyleOptionViewItem, QTextEdit,
                               QBoxLayout, QVBoxLayout, QWidget)

import app_config
from core.row_descriptions import STATE_PILL_SIZE
import feature_ledger
from grouped_settings import OptionRow
import kvm_bridge_win as kvm
import motion
import theme
import widgets
from core.return_edge import Rect
from core.tests import waiting
from phone_features_fixture import phone_features
import test_settings_layout_acceptance as layout_fixture


class MeasuredPainter(QPainter):
    def __init__(self, device):
        super().__init__(device)
        self.clipped = []

    def drawText(self, rectangle, flags, text):
        required = QFontMetricsF(self.font()).boundingRect(rectangle, flags, text)
        if required.height() > rectangle.height() + 1:
            self.clipped.append(text)
        super().drawText(rectangle, flags, text)


class Asks3Rows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            raise RuntimeError("ASKS3 runs offscreen only")
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.enterContext(patch.object(theme, "watch_system"))
        self.enterContext(patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(patch.object(kvm.platform_parts, "WAYLAND", False))
        if sys.platform.startswith("linux"):
            import capture_x11
            self.enterContext(patch.object(kvm.platform_parts, "capture", capture_x11))
            self.enterContext(patch.object(kvm, "capture_win", capture_x11))
        desktop = kvm.platform_parts.desktop
        self.enterContext(patch.object(desktop, "monitors", return_value=[Rect(0, 0, 1920, 1080)]))
        self.enterContext(patch.object(desktop, "display_map", return_value={"0": Rect(0, 0, 1920, 1080)}))
        if hasattr(desktop, "local_display_map"):
            self.enterContext(patch.object(desktop, "local_display_map", return_value={}))
        self.enterContext(patch.object(kvm.autostart_win, "is_enabled", return_value=False))
        self.enterContext(patch.object(kvm.autostart_win, "can_run_for_current_user", return_value=False))
        hooks = SimpleNamespace(start=Mock(side_effect=AssertionError("native capture forbidden")),
                                stop=Mock())
        self.enterContext(patch.object(kvm.capture_win, "Hooks", return_value=hooks))
        self.errors = []
        self.enterContext(patch.object(sys, "excepthook", lambda *error: self.errors.append(error)))
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix="asks3-"))
        self.path = layout_fixture.write_synthetic_settings(Path(folder))
        settings = app_config.load_settings(self.path)
        settings["home_chord"] = "alt+shift+h"
        settings["peers"].append(layout_fixture.responder_harness.entry(
            layout_fixture.responder_harness.D, "Synthetic phone", platform="android", port=0))
        app_config.write_settings(self.path, settings)
        self.window = layout_fixture.SyntheticWindow(self.path, input_controller_available=False)
        for timer in self.window.findChildren(QTimer):
            if not timer.isSingleShot():
                timer.stop()
        self.window.settings_watcher.blockSignals(True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(900, 640)
        self.window.show()
        self.settle()
        self.before = self.path.read_bytes()

    def tearDown(self):
        self.window._closing = True
        self.window.server.stop()
        if self.window.audio_service is not None:
            self.window.audio_service.close()
        self.window.design_picker.hide()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def settle(self, milliseconds=0):
        if milliseconds:
            QTest.qWait(milliseconds)
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while any(getattr(view, '_motion_runs', {}).get('shown')
                  for view in self.window.findChildren(QWidget)) and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(any(getattr(view, '_motion_runs', {}).get('shown')
                             for view in self.window.findChildren(QWidget)),
                         'Disclosure motion did not finish')

    def finish_retention_fold(self, ledger):
        self.settle()
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while (ledger.register.state() == ledger.register.State.AnimatingState
               and time.monotonic() < deadline):
            QTest.qWait(10)
        self.settle()
        self.assertNotEqual(ledger.register.state(), ledger.register.State.AnimatingState,
                            "retention fold did not finish")

    @staticmethod
    def values(root):
        values = []
        for widget in (root, *root.findChildren(QWidget)):
            parent = widget.parentWidget()
            while parent is not None and parent is not root and not isinstance(
                    parent, (QComboBox, QSpinBox, QDoubleSpinBox)):
                parent = parent.parentWidget()
            if isinstance(parent, (QComboBox, QSpinBox, QDoubleSpinBox)):
                continue
            if isinstance(widget, QAbstractButton) and widget.isCheckable():
                values.append((widget, widget.isChecked()))
            elif isinstance(widget, (QSlider, QSpinBox, QDoubleSpinBox)):
                values.append((widget, widget.value()))
            elif isinstance(widget, QComboBox):
                values.append((widget, widget.currentText()))
            elif isinstance(widget, QLineEdit):
                values.append((widget, widget.text()))
            elif isinstance(widget, (QPlainTextEdit, QTextEdit)):
                values.append((widget, widget.toPlainText()))
        return values

    def select(self, ledger, key):
        # Crossing's select returns nothing; every ledger records the capability it selected.
        ledger.select(key)
        self.assertEqual(getattr(ledger._active_capability, "key", None), key, key)

    @staticmethod
    def option_rows(root, ledger):
        return [row for row in (root, *root.findChildren(OptionRow))
                if isinstance(row, OptionRow) and row.header.isVisibleTo(ledger)]

    @staticmethod
    def scroll_of(widget):
        parent = widget if isinstance(widget, QScrollArea) else widget.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        return parent

    @staticmethod
    def following(widget):
        layout = widget.parentWidget().layout() if widget.parentWidget() is not None else None
        index = layout.indexOf(widget) if layout is not None else -1
        if index < 0:
            return None
        for position in range(index + 1, layout.count()):
            view = layout.itemAt(position).widget()
            if view is not None and not view.isHidden():
                return view
        return None

    def assert_reading_fits(self, root):
        """Every shown label keeps the room its text needs, so nothing is painted clipped."""
        for label in root.findChildren(QLabel):
            if not label.isVisibleTo(root) or not label.text():
                continue
            if label.wordWrap():
                self.assertGreaterEqual(label.height() + 1, label.heightForWidth(label.width()), label.text())
            else:
                self.assertGreaterEqual(label.height() + 1, label.fontMetrics().height(), label.text())

    def assert_values_retained(self, current, retained):
        self.assertEqual(len(current), len(retained))
        for index, ((widget, value), (original, original_value)) in enumerate(zip(current, retained)):
            with self.subTest(control=index, widget_type=type(original).__name__):
                self.assertTrue(shiboken6.isValid(original), "The retained native control was deleted")
                self.assertTrue(shiboken6.isValid(widget))
                self.assertIs(widget, original)
                self.assertEqual(value, original_value)

    def test_current_settings_lists_keep_roomy_rows_and_fixed_state_geometry(self):
        counts = {}
        measurements = []
        with patch.object(motion, "reduced", return_value=True):
            for width in (480, 640, 1400):
                self.window.resize(width, 900)
                measured = 0
                for page, ledger in self.window._page_ledgers.items():
                    if not hasattr(ledger, "_records"):
                        continue
                    self.window._select_page(page)
                    ledger.refresh_states()
                    self.settle()
                    # Grouped settings paint no register rows: each
                    # setting is a mounted OptionRow whose header holds its reading and a fixed
                    # 264 x 48 state pill. Records that share a panel are measured once.
                    seen = set()
                    for root, capability in ledger._records:
                        if not root.isVisibleTo(ledger):
                            continue
                        for row in self.option_rows(root, ledger):
                            if id(row) in seen:
                                continue
                            seen.add(id(row))
                            header = row.header
                            with self.subTest(width=width, page=page, key=capability.key, row=row.title.text()):
                                # The Language note is part of the card, below its
                                # content-sized header (2ce9bf73d).
                                rectangle = QRect(row.mapTo(ledger, QPoint()), row.size())
                                measured_row = {"width": width, "page": page, "key": capability.key,
                                                "row_bounds": [rectangle.x(), rectangle.y(),
                                                               rectangle.width(), rectangle.height()]}
                                editor_switch = page == "design" and capability.key in (
                                    "shuffle", "on-screen-rate", "shortcut-arrival")
                                self.assertGreaterEqual(row.height(), 42 if editor_switch
                                                        else feature_ledger.ROOMY_ROW_HEIGHT)
                                self.assertGreaterEqual(header.height(), header.minimumSizeHint().height())
                                self.assertTrue(row.rect().contains(header.geometry()))
                                self.assertLessEqual(row.width(), root.width())
                                pill = getattr(row, "control_pill", None)
                                if pill is not None and pill.isVisibleTo(header):
                                    chip = QRect(pill.mapTo(header, QPoint()), pill.size())
                                    self.assertEqual((chip.width(), chip.height()), STATE_PILL_SIZE)
                                    self.assertTrue(QRect(QPoint(), header.size()).contains(chip), chip)
                                    measured_row["pill_bounds"] = [
                                        chip.x() + header.x(), chip.y() + header.y(), chip.width(), chip.height()]
                                self.assert_reading_fits(header)
                                measured_row["kind"] = "grouped-option-row"
                                measurements.append(measured_row)
                                measured += 1
                counts[width] = measured
                self.assertGreater(measured, 0)
        print("ASKS3_ROOMY_LISTS", counts, flush=True)
        print("ROWSIZE_QT_SETTINGS_LISTS", json.dumps(measurements, sort_keys=True), flush=True)
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_every_row_repeatedly_keeps_values_and_emergency_shortcut(self):
        cycles = max(2, int(os.environ.get("BEAMER_ROW_CYCLES", "20")))
        soak_seconds = float(os.environ.get("BEAMER_ROW_SOAK_SECONDS", "0"))
        deadline = time.monotonic() + soak_seconds
        retained = {}
        transitions = {}
        grouped_disclosure_transitions = 0
        inventory_before = None
        started = time.monotonic()
        cycle = 0
        while cycle < cycles or (soak_seconds > 0 and time.monotonic() < deadline):
            row_keys = {page: [] for page in self.window._page_indexes}
            controls = {}
            for page, ledger in self.window._page_ledgers.items():
                self.window._select_page(page)
                self.settle()
                records = getattr(ledger, "_records", [])
                if hasattr(ledger, "register"):
                    ledger.set_visible_keys(None)
                    self.settle()
                controls[page] = 0
                for item, capability in ledger._records:
                    key = (page, capability.key)
                    row_keys[page].append({"key": capability.key,
                                           "hidden": bool(item.isHidden()),
                                           "openable": bool(hasattr(ledger, "register")
                                                             and item.childCount() > 0)})
                    current = self.values(capability.controls)
                    expected = retained.setdefault(key, current)
                    self.assert_values_retained(current, expected)
                    controls[page] += len(current)
                    if not hasattr(ledger, "register") or item.isHidden():
                        self.assertEqual(self.path.read_bytes(), self.before)
                        continue
                    with self.subTest(cycle=cycle, page=page, row=capability.key):
                        ledger.select(capability.key)
                        self.finish_retention_fold(ledger)
                        if item.childCount() == 0:
                            self.assertFalse(ledger._sheet_open)
                            self.assertEqual(self.path.read_bytes(), self.before)
                            continue
                        self.assertTrue(item.isExpanded())
                        self.assertTrue(capability.controls.isVisibleTo(ledger))
                        shown = feature_ledger.CapabilityLedgerPage._state_text(capability)
                        ledger._open_item(item, 0)
                        self.finish_retention_fold(ledger)
                        self.assertFalse(item.isExpanded(), f"{page}/{capability.key}: row did not close")
                        self.assert_values_retained(self.values(capability.controls), retained[key])
                        self.assertEqual(self.path.read_bytes(), self.before)
                        self.assertEqual(feature_ledger.CapabilityLedgerPage._state_text(capability), shown)
                        ledger._open_item(item, 0)
                        self.finish_retention_fold(ledger)
                        self.assertTrue(item.isExpanded())
                        self.assertTrue(capability.controls.isVisibleTo(ledger))
                        self.assert_values_retained(self.values(capability.controls), retained[key])
                        self.assertEqual(self.path.read_bytes(), self.before)
                        self.assertEqual(feature_ledger.CapabilityLedgerPage._state_text(capability), shown)
                        self.assertEqual(self.window.home_chord_recorder.value, "alt+shift+h")
                        transitions[page] = transitions.get(page, 0) + 2
                disclosures = [disclosure for disclosure in getattr(ledger, "disclosures", ())
                               if hasattr(disclosure, "button") and hasattr(disclosure, "well")]
                disclosure_rows = []
                for index, disclosure in enumerate(disclosures):
                    key = f"disclosure:{index}:{disclosure.button.accessibleName()}"
                    disclosure_rows.append(key)
                    if hasattr(ledger, "advanced_edges") and hasattr(ledger, "show_advanced_edges"):
                        in_advanced = ledger.advanced_edges.isAncestorOf(disclosure)
                        if ledger.showing_advanced_edges != in_advanced:
                            ledger.show_advanced_edges(in_advanced)
                            self.settle()
                    retained_controls = self.values(disclosure.well)
                    expected = retained.setdefault((page, key), retained_controls)
                    self.assert_values_retained(retained_controls, expected)
                    controls[page] += len(retained_controls)
                    if disclosure in (getattr(ledger, "pending_disclosure", None),
                                      getattr(self.window, "groups_more", None)) \
                            and not disclosure.button.isVisibleTo(ledger):
                        # Shared desk hides pending_disclosure until a group request waits, and
                        # Computers hides groups_more while the group form itself is hidden.
                        if disclosure is getattr(ledger, "pending_disclosure", None):
                            self.assertFalse(retained_controls, f"{page}/{key}: hidden chevron hides controls")
                        self.assertFalse(disclosure.is_open, f"{page}/{key}: hidden chevron left open")
                        continue
                    if disclosure.is_open:
                        QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                        self.settle()
                    self.assertFalse(disclosure.is_open, f"{page}/{key}: disclosure did not start closed")
                    QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertTrue(disclosure.is_open, f"{page}/{key}: disclosure did not open")
                    self.assertTrue(disclosure.well.isVisibleTo(ledger),
                                    f"{page}/{key}: disclosure content is not visible")
                    self.assert_values_retained(self.values(disclosure.well), expected)
                    self.assertEqual(self.path.read_bytes(), self.before)
                    QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertFalse(disclosure.is_open, f"{page}/{key}: disclosure did not close")
                    self.assertFalse(disclosure.well.isVisibleTo(ledger),
                                     f"{page}/{key}: disclosure content stayed visible")
                    self.assert_values_retained(self.values(disclosure.well), expected)
                    self.assertEqual(self.path.read_bytes(), self.before)
                    transitions[page] = transitions.get(page, 0) + 2
                    grouped_disclosure_transitions += 2
                if getattr(ledger, "showing_advanced_edges", False):
                    ledger.show_advanced_edges(False)
                    self.settle()
                row_keys[page].extend(disclosure_rows)
            if cycle == 0:
                inventory_before = json.loads(json.dumps(dict(rows=row_keys, controls=controls)))
                print("ASKS3_INVENTORY " + json.dumps(inventory_before, sort_keys=True), flush=True)
            else:
                self.assertEqual(dict(rows=row_keys, controls=controls), inventory_before,
                                 "Page/row/control inventory changed between cycles")
            cycle += 1
            print(f"ASKS3_CYCLE {cycle} rows={sum(map(len, row_keys.values()))} "
                  f"transitions={transitions}", flush=True)
        self.assertGreater(sum(map(len, row_keys.values())), 0, "No settings rows were covered")
        self.assertGreater(grouped_disclosure_transitions, 0,
                           "Grouped disclosures were not exercised by real clicks")
        final_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(self.path.read_bytes(), self.before)
        print(f"ASKS3_RETAINED platform={sys.platform} cycles={cycle} "
              f"pages={{{', '.join(f'{page!r}: {len(rows)}' for page, rows in row_keys.items())}}} "
              f"rows={sum(map(len, row_keys.values()))} controls={sum(controls.values())} "
              f"transitions={transitions} grouped_disclosure_transitions={grouped_disclosure_transitions} "
              f"soak_seconds={soak_seconds:.1f} "
              f"seconds={time.monotonic() - started:.2f} "
              f"settings_sha256={hashlib.sha256(self.before).hexdigest()} "
              f"final_settings_sha256={final_hash}", flush=True)

    def test_palette_choice_survives_leaving_and_returning_to_design(self):
        self.window._select_page("design")
        choice = self.window.glow_colour_choice
        choice._swatches["sunset"].click()
        self.assertEqual(choice.value, "sunset")

        self.window._select_page("features")
        self.window._select_page("design")
        self.settle()

        self.assertEqual(choice.value, "sunset")
        self.assertEqual(app_config.load_settings(self.path)["glow_colour"], "sunset")

    def test_every_page_reads_in_order_and_rows_fit_at_supported_widths(self):
        with patch.object(motion, "reduced", return_value=True):
            for width, height in ((480, 300), (480, 540), (560, 540), (640, 540), (720, 640),
                                  (900, 640), (1100, 800), (1440, 900), (1920, 1080)):
                self.window.resize(width, height)
                for page, ledger in self.window._page_ledgers.items():
                    self.window._select_page(page)
                    if page == "design":
                        ledger.set_visible_keys(self.window.design_main_keys)
                    self.settle()
                    # Grouped pages (6a6b28799, 9b8133da6) mount their scroll area as the stack page,
                    # except Design, whose page also holds the pinned preview above it.
                    scroll = self.window.stack.currentWidget()
                    if not isinstance(scroll, QScrollArea):
                        scroll = scroll.findChild(QScrollArea)
                    self.assertIsInstance(scroll, QScrollArea)
                    document = scroll.widget()
                    self.assertLessEqual(document.width(), scroll.viewport().width() + 1)
                    if page == "design":
                        heading = next(label for label in self.window.stack.currentWidget().findChildren(QLabel)
                                       if label.text() == "Design")
                        container = self.window.stack.currentWidget()
                        heading_bottom = heading.mapTo(container, QPoint(0, heading.height())).y()
                        stage_top = self.window.design_preview_stage.mapTo(container, QPoint()).y()
                        self.assertLessEqual(heading_bottom, stage_top, "page title must precede its controls")
                        if width >= 640:
                            buttons = self.window.design_moment_choice.view.buttons
                            self.assertEqual(len({button.y() for button in buttons}), 1,
                                             "Crossing, Shortcut and Shake must stay on one line")
                            saved = next(capability for _, capability in ledger._records
                                         if capability.key == "saved-designs")
                            # Grouped Design (3d35429a6) mounts the button inside the record's own row.
                            self.assertTrue(saved.controls.isAncestorOf(self.window.saved_designs_button))
                            self.assertTrue(self.window.saved_designs_button.isVisibleTo(container))
                            self.assertLessEqual(self.window.saved_designs_button.height(), 40)
                            self.assertTrue(saved.controls.isVisibleTo(ledger))
                    # Each Grouped record is its mounted root: its controls sit inside it in reading
                    # order, and the next row in the same column starts below it. Design and
                    # Crossing show their additional features in place of the main deck, so each
                    # deck is read in turn; Crossing's select() opens the deck its record is in.
                    seen = set()
                    decks = ((self.window.design_main_keys, self.window.design_extra_keys)
                             if page == "design" else (None,))
                    records = [(keys, root, capability) for keys in decks
                               for root, capability in getattr(ledger, "_records", ())]
                    for keys, root, capability in records:
                        if keys is not None and getattr(ledger, "_visible_keys", None) != set(keys):
                            ledger.set_visible_keys(keys)
                            self.settle()
                        if id(root) in seen:
                            continue
                        if hasattr(ledger, "extra_keys") or root.isVisibleTo(ledger):
                            self.select(ledger, capability.key)
                            self.settle()
                        if not root.isVisibleTo(ledger):
                            continue
                        seen.add(id(root))
                        with self.subTest(width=width, page=page, row=capability.key):
                            self.assert_reading_fits(root)
                            following = self.following(root)
                            if following is not None:
                                layout = root.parentWidget().layout()
                                direction = layout.direction() if isinstance(layout, QBoxLayout) else QBoxLayout.Direction.TopToBottom
                                if direction == QBoxLayout.Direction.LeftToRight:
                                    self.assertGreaterEqual(following.x(), root.x() + root.width(), capability.key)
                                elif direction == QBoxLayout.Direction.RightToLeft:
                                    self.assertLessEqual(following.x() + following.width(), root.x(), capability.key)
                                else:
                                    self.assertGreaterEqual(following.y(), root.y() + root.height(), capability.key)
                            for control in root.findChildren(QWidget):
                                if not control.isVisibleTo(root):
                                    continue
                                # Palette strips intentionally scroll inside their own clipped viewport.
                                if any(area.widget() is not None and (area.widget() is control or
                                       area.widget().isAncestorOf(control)) for area in
                                       root.findChildren(QScrollArea)):
                                    continue
                                x = control.mapTo(root, QPoint()).x()
                                self.assertGreaterEqual(x, 0, type(control).__name__)
                                self.assertLessEqual(x + control.width(), root.width() + 1,
                                                     type(control).__name__)
                    if page == "design":
                        ledger.set_visible_keys(self.window.design_main_keys)
                    if hasattr(ledger, "show_extras"):
                        ledger.show_extras(False)
                    if hasattr(ledger, "collapse_all"):
                        ledger.collapse_all()
                    self.settle()
                    scroll.verticalScrollBar().setValue(0)
                    self.settle()
                    for button in document.findChildren(kvm.QPushButton):
                        if button.isVisibleTo(document) and button.text() and button.property("vernier") not in (
                                "page", "foot", "choice") and not isinstance(button, widgets._Swatch):
                            self.assertTrue(layout_fixture.SettingsLayoutAcceptance.paints_on_one_line(button),
                                            (width, page, button.text()))
                    render = os.environ.get("BEAMER_ROW_RENDER")
                    if render and width in (640, 900):
                        target = Path(render)
                        target.mkdir(parents=True, exist_ok=True)
                        self.window.grab().save(str(target / f"{page}-{width}.png"))
                    print(f"ASKS3_PAGE platform={sys.platform} width={width} page={page} "
                          f"rows={len(ledger._records)}", flush=True)
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_design_editor_scrolls_to_colours_and_shuffle_without_covering_the_preview(self):
        ledger = self.window._page_ledgers["design"]
        # 71bbb941c keeps Selected animation in the document, even in tall windows.
        preview = ledger.preview
        self.assertTrue(preview.isAncestorOf(self.window.design_preview_stage))
        for height in (900, 1200):
            with self.subTest(height=height):
                self.window.resize(1400, height)
                self.window._select_page("design")
                self.settle()
                self.window._fit_design_stage()
                self.settle()
                page = self.window.stack.currentWidget()
                scroll = ledger.scroll
                self.assertTrue(scroll.widget().isAncestorOf(preview))
                viewport_top = scroll.viewport().mapTo(page, QPoint()).y()
                viewport_bottom = scroll.viewport().mapTo(page, QPoint(0, scroll.viewport().height())).y()
                for key, heading in (("colour-palette", self.window.colour_title),
                                     ("shuffle", ledger.shuffle_row.title)):
                    root = next(root for root, capability in ledger._records if capability.key == key)
                    self.select(ledger, key)
                    self.settle()
                    self.assertTrue(preview.isAncestorOf(root), key)
                    self.assertTrue(root.isAncestorOf(heading), key)
                    self.assertTrue(heading.isVisibleTo(page), key)
                    row_top = heading.mapTo(page, QPoint()).y()
                    row_bottom = heading.mapTo(page, QPoint(0, heading.height())).y()
                    stage = self.window.preview_frame
                    self.assertFalse(QRect(heading.mapTo(page, QPoint()), heading.size()).intersects(
                        QRect(stage.mapTo(page, QPoint()), stage.size())), key)
                    self.assertGreaterEqual(row_top, viewport_top,
                                            f"the {key} heading must fit inside the settings viewport")
                    self.assertLessEqual(row_bottom, viewport_bottom,
                                         f"the {key} row must fit inside the settings viewport")

    def test_short_fold_finishes_after_rapid_switches_and_respects_reduced_motion(self):
        self.window._select_page("features")
        self.settle()
        flat = self.window.features_page
        self.assertTrue(flat.always_open)
        # Grouped Keyboard and mouse (f05af31a1) keeps every record mounted open; only its
        # DisclosureRows fold, with motion's slide, and Collapse all folds only those.
        shown = {capability.key: root.isVisibleTo(flat) for root, capability in flat._records}
        for root, capability in flat._records:
            flat.select(capability.key)
            self.settle()
            self.assertEqual(root.isVisibleTo(flat), shown[capability.key], capability.key)
        flat.collapse_all()
        self.settle()
        self.assertFalse(any(row.is_open for row in flat.disclosures))
        for root, capability in flat._records:
            self.assertEqual(root.isVisibleTo(flat), shown[capability.key], capability.key)
        folds = [row for row in flat.disclosures if row.has_content and row.isVisibleTo(flat)]
        self.assertGreater(len(folds), 0, "Keyboard and mouse has no fold to exercise")
        with patch.object(motion, "reduced", return_value=False):
            clicks = {id(row): 0 for row in folds}
            durations = []
            for index in range(121):
                row = folds[index % len(folds)]
                QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                clicks[id(row)] += 1
                running = getattr(row.well, "_motion_runs", {}).get("shown")
                if running is not None:
                    durations.append(running.duration())
                self.app.processEvents()
            self.assertTrue(durations, "the fold did not animate with motion on")
            self.assertLessEqual(max(durations), motion.DURATION)
            self.settle()
            for row in folds:
                self.assertEqual(row.is_open, clicks[id(row)] % 2 == 1)
                self.assertEqual(row.well.isVisibleTo(flat), row.is_open)
                if row.is_open:
                    self.assertGreater(row.well.height(), 0)
            self.assertTrue(any(row.is_open for row in folds), "the final click left nothing open")
            flat.collapse_all()
            self.settle()
        with patch.object(motion, "reduced", return_value=True):
            for row in folds:
                for opened in (True, False):
                    QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                    self.assertIsNone(getattr(row.well, "_motion_runs", {}).get("shown"))
                    self.assertEqual(row.is_open, opened)
                    self.assertEqual(row.well.isVisibleTo(flat), opened)
        capabilities = []
        for key in ("pointer-speed", "modifiers", "input-mode"):
            root = QWidget()
            body = QVBoxLayout(root)
            body.addWidget(QPushButton("First choice"))
            body.addWidget(QPushButton("Second choice"))
            capabilities.append(feature_ledger.Capability(
                key, key, root, lambda: "Ready", "This PC", "Choose a setting.", "app", lambda: "Ready"))
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Expandable settings", capabilities)])
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(640, 900)
        ledger.show()
        self.addCleanup(ledger.deleteLater)
        self.addCleanup(ledger.close)
        self.settle()
        with patch.object(motion, "reduced", return_value=False):
            ledger.collapse_all()
            self.settle(180)
            ledger.select("pointer-speed", reveal=False)
            ledger.register.scrollToItem(ledger.register.currentItem())
            self.settle()
            ledger._open_sheet()
            self.assertEqual(ledger.register.state(), ledger.register.State.AnimatingState)
            self.settle(180)
            elapsed = []
            for index in range(120):
                started = time.perf_counter()
                ledger.select(("modifiers", "pointer-speed", "input-mode")[index % 3])
                item = ledger.register.currentItem()
                ledger._open_item(item, 0)
                ledger._open_item(item, 0)
                self.app.processEvents()
                elapsed.append((time.perf_counter() - started) * 1000)
            self.settle(180)
            self.assertTrue(ledger.register.isAnimated())
            self.assertEqual(ledger.register.style().styleHint(
                QStyle.StyleHint.SH_Widget_Animation_Duration, None, ledger.register), 120)
            self.assertTrue(ledger._sheet_open)
            self.assertTrue(ledger.register.currentItem().isExpanded())
            self.assertTrue(ledger._active_capability.controls.isVisibleTo(ledger))
            ledger.collapse_all()
            self.settle(180)
            self.assertFalse(ledger._sheet_open)
            self.assertTrue(all(not item.isExpanded() for item, _cap in ledger._records))
            print(f"ASKS3_RAPID platform={sys.platform} operations=360 "
                  f"p95_ms={sorted(elapsed)[113]:.2f} max_ms={max(elapsed):.2f}", flush=True)
        with patch.object(motion, "reduced", return_value=True):
            ledger.select("pointer-speed")
            ledger.select("input-mode")
            self.settle()
            self.assertFalse(ledger.register.isAnimated())
            self.assertTrue(ledger.register.currentItem().isExpanded())
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_rapid_row_actions_retain_controls_without_folds_in_both_motion_modes(self):
        ledger = self.window.features_page
        self.window._select_page("features")
        self.settle()
        self.assertTrue(ledger.always_open)
        # Grouped Keyboard and mouse (f05af31a1): each record is a mounted root that stays open, so
        # selecting its rows and collapsing the page never folds or reparents them. Only a
        # details DisclosureRow that select() opened (Input sending details) slides its own well.
        wells = [row.well for row in ledger.disclosures]
        retained = {capability.key: (root, capability.controls.parentWidget(),
                                    self.values(capability.controls),
                                    root.isVisibleTo(ledger), capability.controls.isVisibleTo(ledger))
                    for root, capability in ledger._records}
        for reduced in (False, True):
            with self.subTest(reduced_motion=reduced), patch.object(motion, "reduced", return_value=reduced):
                elapsed = []
                for index in range(120):
                    started = time.perf_counter()
                    key = ("modifiers", "pointer-speed", "input-mode")[index % 3]
                    root, capability = next(record for record in ledger._records if record[1].key == key)
                    self.select(ledger, key)
                    self.select(ledger, key)
                    ledger.collapse_all()
                    self.app.processEvents()
                    elapsed.append((time.perf_counter() - started) * 1000)
                    self.assertFalse(any(row.is_open for row in ledger.disclosures))
                    moving = [view for view in (root, *root.findChildren(QWidget))
                              if getattr(view, "_motion_runs", {}).get("shown")
                              and not any(well is view or well.isAncestorOf(view) for well in wells)]
                    self.assertEqual(moving, [], key)
                self.settle(180)
                self.assertFalse(any(well.isVisibleTo(ledger) for well in wells))
                for root, capability in ledger._records:
                    mounted, owner, values, row_visible, controls_visible = retained[capability.key]
                    self.assertIs(root, mounted)
                    self.assertIs(capability.controls.parentWidget(), owner)
                    self.assert_values_retained(self.values(capability.controls), values)
                    self.assertEqual(root.isVisibleTo(ledger), row_visible, capability.key)
                    self.assertEqual(capability.controls.isVisibleTo(ledger), controls_visible,
                                     capability.key)
                print(f"ASKS3_RAPID platform={sys.platform} reduced={reduced} operations=360 "
                      f"p95_ms={sorted(elapsed)[113]:.2f} max_ms={max(elapsed):.2f}", flush=True)
        self.assertEqual(self.path.read_bytes(), self.before)


class RoomyRowGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def ledger(self, controls, *, key="future", toggle=None, state=lambda: "Ready"):
        capability = feature_ledger.Capability(
            key, "Future setting", controls, state, "This computer",
            "Choose how the setting works.", "app", state, toggle=toggle)
        ledger = feature_ledger.CapabilityLedgerPage(None, [("Future", [capability])])
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        ledger.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        ledger.resize(640, 500)
        ledger.show()
        self.addCleanup(ledger.deleteLater)
        self.settle()
        return ledger, ledger._records[0][0], capability

    def test_disclosure_fits_its_reading_and_264_by_48_state_after_refresh(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        toggle = widgets.Switch("Enabled")
        for widget in (toggle, QPushButton("First option"), QPushButton("Second option")):
            layout.addWidget(widget)
        state = lambda: "On · 3 px resistance" if toggle.isChecked() else "Off · 3 px resistance"
        ledger, item, capability = self.ledger(controls, toggle=toggle, state=state)
        for width in (640, 1400):
            ledger.resize(width, 500)
            self.settle()
            ledger.refresh_states()
            self.settle()
            rectangle = ledger.register.visualItemRect(item)
            chip = feature_ledger._DisclosureDelegate.chip_rect(rectangle, state())
            self.assertGreaterEqual(rectangle.height(), feature_ledger.ROOMY_ROW_HEIGHT)
            self.assertEqual(rectangle.height(), item.sizeHint(0).height())
            self.assertEqual((chip.width(), chip.height()), (264, 48))
            self.assertTrue(QRectF(rectangle).contains(chip))
            reading = feature_ledger._DisclosureDelegate.reading_rect(rectangle, capability)
            self.assertFalse(reading.intersects(chip))
            option = QStyleOptionViewItem()
            option.rect = rectangle
            option.font = ledger.font()
            pixmap = QPixmap(rectangle.size())
            painter = MeasuredPainter(pixmap)
            try:
                ledger.register.itemDelegate().paint(painter, option, ledger.register.indexFromItem(item))
                self.assertEqual(painter.clipped, [])
            finally:
                painter.end()
            before = toggle.isChecked()
            QTest.mouseClick(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                             pos=chip.center().toPoint())
            self.settle()
            ledger.refresh_states()
            self.settle()
            self.assertEqual(toggle.isChecked(), not before)
            self.assertFalse(item.isExpanded())
            self.assertIn(state(), item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))

    def test_real_inline_switch_stays_unboxed_in_a_content_sized_row(self):
        control = widgets.Switch("Future setting")
        ledger, item, _capability = self.ledger(control, state=lambda: "On" if control.isChecked() else "Off")
        for width in (640, 1400):
            ledger.resize(width, 500)
            self.settle()
            header = ledger.register.itemWidget(item, 0)
            self.assertGreaterEqual(header.height(), feature_ledger.ROOMY_ROW_HEIGHT)
            self.assertEqual(ledger.register.visualItemRect(item).height(), header.row_height(header.width()))
            self.assertEqual(control.width(), 44)
            self.assertEqual(control.text(), "")
            self.assertIsNone(header.value)
            self.assertFalse(item.isExpanded())
            before = control.isChecked()
            QTest.mouseClick(control, Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(control.isChecked(), not before)
            ledger.refresh_states()
            self.settle()
            self.assertIs(ledger.register.itemWidget(item, 0), header)

    def test_narrow_descriptive_state_keeps_its_toggle_inside_the_row(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        toggle = widgets.Switch("Enabled")
        for widget in (toggle, QPushButton("First option"), QPushButton("Second option")):
            layout.addWidget(widget)
        state = lambda: "On · 3 px resistance" if toggle.isChecked() else "Off · 3 px resistance"
        ledger, item, capability = self.ledger(controls, toggle=toggle, state=state)
        for width in (320, 360, 640):
            ledger.resize(width, 500)
            self.settle()
            ledger.refresh_states()
            self.settle()
            rectangle = ledger.register.visualItemRect(item)
            chip = feature_ledger._DisclosureDelegate.chip_rect(rectangle, state())
            switch = QRectF(toggle.geometry())
            self.assertEqual((chip.width(), chip.height()), (264, 48))
            self.assertTrue(QRectF(rectangle).contains(switch), (rectangle, switch))
            self.assertFalse(chip.intersects(switch))
            reading = feature_ledger._DisclosureDelegate.reading_rect(rectangle, capability)
            self.assertFalse(reading.intersects(switch))
            self.assertFalse(reading.intersects(chip))
            option = QStyleOptionViewItem()
            option.rect = rectangle
            option.font = ledger.font()
            pixmap = QPixmap(rectangle.size())
            painter = MeasuredPainter(pixmap)
            try:
                ledger.register.itemDelegate().paint(painter, option, ledger.register.indexFromItem(item))
                self.assertEqual(painter.clipped, [])
            finally:
                painter.end()
            before = toggle.isChecked()
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
            self.settle()
            ledger.refresh_states()
            self.settle()
            self.assertEqual(toggle.isChecked(), not before)
            self.assertFalse(item.isExpanded())
            self.assertIn(state(), item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))

    def test_long_warning_and_feature_picture_keep_their_required_height(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        warning = widgets.label("Permission is needed on both computers. " * 8, "note", wrap=True)
        layout.addWidget(warning)
        layout.addWidget(widgets.Switch("Future setting"))
        ledger, item, _capability = self.ledger(controls, key="input-sources")
        ledger.resize(360, 700)
        self.settle()
        header = ledger.register.itemWidget(item, 0)
        self.assertGreater(ledger.register.visualItemRect(item).height(), 120)
        self.assertIsNotNone(header.picture)
        self.assertGreaterEqual(header.picture.height(), header.picture.heightForWidth(header.picture.width()))
        visible_warnings = [copy for _source, copy in header.extra_notes if copy.isVisibleTo(header)]
        self.assertEqual(len(visible_warnings), 1)
        self.assertGreaterEqual(visible_warnings[0].height(),
                                visible_warnings[0].heightForWidth(visible_warnings[0].width()))


if __name__ == "__main__":
    unittest.main()
