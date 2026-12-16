"""Real-click settings row checks with paired, synthetic desktop settings."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSignalBlocker, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (QApplication, QAbstractButton, QComboBox, QLineEdit,
                               QScrollArea, QSlider, QSpinBox, QDoubleSpinBox, QWidget,
                               QAbstractItemView, QPlainTextEdit, QTextEdit, QListWidget)

import app_config
import theme
import feature_ledger
import effect_overlay
import kvm_bridge_win as kvm
import motion
import platform_parts
from grouped_settings import DisclosureRow, SectionPanel
from phone_features_fixture import phone_features
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

CONTROLS = (QAbstractButton, QComboBox, QLineEdit, QSlider, QSpinBox, QDoubleSpinBox,
            QAbstractItemView, QPlainTextEdit, QTextEdit)


class RowInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise RuntimeError("Row interaction checks require the offscreen Qt platform")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        # Retention checks inspect settled geometry for every click.
        self.enterContext(patch.object(motion, "reduced", return_value=True))
        self.enterContext(patch.object(theme, "watch_system"))
        self.enterContext(patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(patch.object(kvm.capture_win.Hooks, "start",
                                     side_effect=AssertionError("native capture forbidden")))
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-rowfix-")
        self.path = write_synthetic_settings(Path(self.folder.name))
        settings = app_config.load_settings(self.path)
        settings["peers"] = [settings["peers"][0],
                             dict(settings["peers"][1], name="Synthetic phone", platform="android", port=0)]
        settings["home_chord"] = "alt+shift+h"
        app_config.write_settings(self.path, settings)
        self.window = SyntheticWindow(self.path, input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(1000, 900)
        self.window.show()
        self.controls_exercised = 0
        self.settle()
        QApplication.setActiveWindow(self.window)
        self.assertIs(QApplication.activeWindow(), self.window)

    def tearDown(self):
        self.window.design_picker.hide()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    # Grouped settings replaced
    # every capability register with mounted SectionPanel/OptionRow documents. A record's first
    # element is now its mounted root (capability.controls), there is no row to fold, and each
    # row's heading is its section's title.
    @staticmethod
    def scroll_of(ledger):
        parent = ledger.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        return parent

    @staticmethod
    def section_of(root):
        while root is not None and (not isinstance(root, SectionPanel) or root.title.isHidden()):
            root = root.parentWidget()
        return root

    def select(self, ledger, key):
        # Crossing's select returns nothing; every ledger records the capability it selected.
        ledger.select(key)
        self.assertEqual(getattr(ledger._active_capability, "key", None), key, key)

    @staticmethod
    def available(ledger, capability):
        # Grouped Crossing mounts each record as its section panel and keeps availability on the
        # retained module it was built from (capability_controls).
        original = getattr(ledger, "capability_controls", {}).get(capability.key)
        return feature_ledger.is_available(original if original is not None else capability.controls)

    def click_into_view(self, ledger, button):
        self.scroll_of(ledger).ensureWidgetVisible(button, 0, 12)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.settle()

    def reveal(self, ledger, capability):
        """Shows Crossing's extras, Advanced edges or main deck with its real button, then the row's section heading."""
        # Crossing's Advanced edges (464584752) is a deck of its own, opened from the Map
        # section's Advanced edges button in the main deck, not by the extras toggle.
        advanced = capability.key in getattr(ledger, "advanced_keys", ())
        extra = capability.key in getattr(ledger, "extra_keys", ()) and not advanced
        if getattr(ledger, "showing_advanced_edges", False) and not advanced:
            self.click_into_view(ledger, ledger.advanced_back_button)
        if extra != getattr(ledger, "showing_extras", False):
            self.click_into_view(ledger, self.window.crossing_extra_button if extra else ledger.back_button)
        if advanced and not ledger.showing_advanced_edges:
            self.click_into_view(ledger, ledger.advanced_edges_button)
            self.assertTrue(ledger.showing_advanced_edges, capability.key)
        ancestors = []
        parent = capability.controls.parentWidget()
        while parent is not None and parent is not ledger:
            if isinstance(parent, DisclosureRow):
                ancestors.append(parent)
            parent = parent.parentWidget()
        for disclosure in reversed(ancestors):
            if not disclosure.is_open:
                self.scroll_of(ledger).ensureWidgetVisible(disclosure.button, 0, 12)
                QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                self.settle()
        section = self.section_of(capability.controls)
        self.assertIsNotNone(section, capability.key)
        heading = section.title
        self.scroll_of(ledger).ensureWidgetVisible(heading, 0, 12)
        self.settle()
        return section, heading

    def assert_attached(self, ledger, capability, controls):
        from test_settings_ledger import mounted_section_owner

        root = capability.controls
        self.assertTrue(root.isVisible(), capability.key)
        self.assertGreater(root.width(), 0, capability.key)
        self.assertGreater(root.height(), 0, capability.key)
        section = self.section_of(root)
        self.assertIsNotNone(section, capability.key)
        self.assertTrue(section.title.text().strip(), capability.key)
        self.assertTrue(section.title.isVisible(), capability.key)
        for control in controls:
            self.assertTrue(control.isVisible(), (capability.key, control.accessibleName()))
            self.assertGreater(control.width(), 0, capability.key)
            self.assertGreater(control.height(), 0, capability.key)
            self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(control), capability.key)

    def exercise_controls(self, ledger, root):
        controls = [control for control in (root, *root.findChildren(QWidget))
                    if isinstance(control, CONTROLS) and control.isVisibleTo(root)]
        values = []
        checked = [(control, control.isChecked()) for control in controls
                   if isinstance(control, QAbstractButton) and control.isCheckable()]
        indexes = [(control, control.currentIndex()) for control in controls if isinstance(control, QComboBox)]
        # Isolate widget retention from services and destructive application actions.
        blockers = [QSignalBlocker(control) for control in controls]
        try:
            for index, control in enumerate(controls):
                if not control.isEnabled():
                    continue
                self.controls_exercised += 1
                self.scroll_of(ledger).ensureWidgetVisible(control, 0, 12)
                control.setFocus()
                self.settle()
                if isinstance(control, QAbstractButton):
                    blockers[index].unblock()
                    pressed = QSignalSpy(control.pressed)
                    QTest.mousePress(control, Qt.MouseButton.LeftButton,
                                     pos=QPoint(8, control.height() // 2))
                    self.assertTrue(control.isDown(), control.accessibleName() or control.text())
                    self.assertEqual(pressed.count(), 1)
                    QTest.mouseRelease(control, Qt.MouseButton.LeftButton, pos=QPoint(-10, -10))
                    blockers[index].reblock()
                    if control.isCheckable():
                        QTest.mouseClick(control, Qt.MouseButton.LeftButton,
                                         pos=QPoint(8, control.height() // 2))
                elif isinstance(control, (QSlider, QSpinBox, QDoubleSpinBox)):
                    old = control.value()
                    if control.minimum() != control.maximum():
                        forward, backward = ((Qt.Key.Key_Right, Qt.Key.Key_Left) if isinstance(control, QSlider)
                                             else (Qt.Key.Key_Up, Qt.Key.Key_Down))
                        QTest.keyClick(control, forward if old < control.maximum() else backward)
                        self.assertNotEqual(control.value(), old, control.accessibleName())
                elif isinstance(control, QComboBox) and control.count() > 1:
                    old = control.currentIndex()
                    QTest.keyClick(control, Qt.Key.Key_Down if old < control.count() - 1 else Qt.Key.Key_Up)
                    self.assertNotEqual(control.currentIndex(), old, control.accessibleName())
                elif isinstance(control, QLineEdit):
                    QTest.keyClick(control, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual(control.selectedText(), control.text())
                elif isinstance(control, (QPlainTextEdit, QTextEdit)):
                    QTest.keyClick(control, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual(control.textCursor().selectedText().replace("\u2029", "\n"),
                                     control.toPlainText())
                elif isinstance(control, QAbstractItemView):
                    QTest.keyClick(control, Qt.Key.Key_Down)
                    if control.model() is not None and control.model().rowCount():
                        self.assertTrue(control.currentIndex().isValid())
            # Model-backed toggles refresh on selection; do not leave an unsaved toggle behind.
            for control, value in checked:
                control.setChecked(value)
            for control, value in indexes:
                control.setCurrentIndex(value)
            for control in controls:
                getter = (control.isChecked if isinstance(control, QAbstractButton) and control.isCheckable()
                          else control.value if isinstance(control, (QSlider, QSpinBox, QDoubleSpinBox))
                          else control.currentIndex if isinstance(control, QComboBox)
                          else control.text if isinstance(control, QLineEdit)
                          else control.toPlainText if isinstance(control, (QPlainTextEdit, QTextEdit)) else None)
                if getter is not None:
                    values.append((control, getter, getter()))
        finally:
            for blocker in blockers:
                blocker.unblock()
        # Item views can close their temporary editor when keyboard selection changes.
        controls = [control for control in controls if control.isVisibleTo(root)]
        values = [(control, getter, value) for control, getter, value in values if control.isVisibleTo(root)]
        return controls, values

    def test_emergency_return_open_keeps_the_saved_shortcut_and_controls(self):
        window = self.window
        page, ledger, item, capability = next(
            (page, ledger, item, cap) for page, ledger in window._page_ledgers.items()
            for item, cap in ledger._records if cap.key == "home-shortcut")
        window._select_page(page)
        before = self.path.read_bytes()
        chord = window._config.home_chord
        self.assertIs(item, capability.controls)
        self.select(ledger, capability.key)
        QTest.qWait(1000)
        self.settle()
        self.assertTrue(capability.controls.isVisible())
        self.assertTrue(window.home_chord_recorder.isVisible())
        self.assertGreater(window.home_chord_recorder.height(), 0)
        self.assertEqual(window.home_chord_recorder.value, chord)
        self.assertEqual(self.path.read_bytes(), before)
        QTest.mouseClick(window.home_chord_recorder, Qt.MouseButton.LeftButton)
        self.assertTrue(window.home_chord_recorder.armed)
        QTest.keyClick(window.home_chord_recorder, Qt.Key.Key_J,
                       Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier)
        chord = window.home_chord_recorder.value
        self.assertEqual(chord, "alt+shift+j")
        self.assertEqual(app_config.load_config(self.path).home_chord, chord)
        before = self.path.read_bytes()
        # Real clicks on the row's heading and on every disclosure beside it in its section must
        # leave the recorder mounted with the saved chord.
        section, heading = self.reveal(ledger, capability)
        disclosures = [row for row in section.findChildren(DisclosureRow) if row.isVisibleTo(section)]
        for _ in range(2):
            QTest.mouseClick(heading, Qt.MouseButton.LeftButton, pos=QPoint(8, heading.height() // 2))
            self.settle()
            self.assertTrue(window.home_chord_recorder.isVisible())
            for disclosure in disclosures:
                for _click in range(2):
                    self.scroll_of(ledger).ensureWidgetVisible(disclosure.button, 0, 12)
                    QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
                    QTest.qWait(1000)
                    self.settle()
                    self.assertTrue(window.home_chord_recorder.isVisible())
                    self.assertEqual(window.home_chord_recorder.value, chord)
        window._select_page("app")
        window._select_page(page)
        self.select(ledger, capability.key)
        QTest.qWait(1000)
        self.settle()
        self.assertTrue(window.home_chord_recorder.isVisible())
        self.assertEqual(window.home_chord_recorder.value, chord)
        self.assertEqual(self.path.read_bytes(), before)

    def test_every_row_retains_its_controls(self):
        before = self.path.read_bytes()
        # Grouped rows have no register item to click open: each row is reached the way search
        # and destinations reach it, through its page's select(), then selected again, refreshed
        # and revisited after another page.
        ledgers = dict(self.window._page_ledgers, features=self.window.features_page)
        count = 0
        pages = {}
        expected = {(page, capability.key) for page, ledger in ledgers.items()
                    for _item, capability in ledger._records
                    if self.available(ledger, capability)}
        covered = set()
        for page, ledger in ledgers.items():
            self.window._select_page(page)
            self.assertFalse(hasattr(ledger, "register"), page)
            for item, capability in ledger._records:
                with self.subTest(page=page, row=capability.key):
                    self.assertIs(item, capability.controls)
                    if not self.available(ledger, capability):
                        if platform_parts.WAYLAND and capability.key == "drag-protection":
                            # On Wayland the Protection section stays to give the reason edges are
                            # never held (fec0ffd66); only this PC's pointer controls go.
                            section, note = capability.controls, self.window.wayland_crossing_note
                            self.assertFalse(section.isHidden())
                            self.assertTrue(section.isAncestorOf(note))
                            self.assertTrue(note.isVisibleTo(section))
                            self.assertFalse(ledger.capability_controls[capability.key].isVisibleTo(section))
                        else:
                            self.assertFalse(capability.controls.isVisibleTo(ledger))
                        continue
                    self.reveal(ledger, capability)
                    self.select(ledger, capability.key)
                    self.settle()
                    root = capability.controls
                    self.assertTrue(root.isVisible(), capability.key)
                    original_controls = [control for control in (root, *root.findChildren(QWidget))
                                         if isinstance(control, CONTROLS) and control.isVisibleTo(root)]
                    QTest.qWait(1000)
                    self.assert_attached(ledger, capability, original_controls)
                    controls, values = self.exercise_controls(ledger, root)
                    self.assert_attached(ledger, capability, controls)
                    self.select(ledger, capability.key)
                    self.settle()
                    self.assertTrue(root.isVisible())
                    self.assert_attached(ledger, capability, controls)
                    for control, getter, value in values:
                        self.assertEqual(getter(), value, control.accessibleName())
                    self.window._select_page("app" if page != "app" else "readiness")
                    self.window._select_page(page)
                    self.reveal(ledger, capability)
                    self.select(ledger, capability.key)
                    ledger.refresh_states()
                    self.settle()
                    self.assertTrue(root.isVisible())
                    self.assert_attached(ledger, capability, controls)
                    for control, getter, value in values:
                        self.assertEqual(getter(), value, control.accessibleName())
                    count += 1
                    covered.add((page, capability.key))
                    pages[page] = pages.get(page, 0) + 1
        print("ROWS COVERED", count, flush=True)
        self.assertEqual(covered, expected)
        self.assertGreaterEqual(count, 30)
        self.assertGreater(self.controls_exercised, 30)
        print("ROWS BY PAGE", pages, flush=True)
        print("ENABLED CONTROLS EXERCISED", self.controls_exercised, flush=True)
        self.assertGreater(count, 0)
        self.assertGreater(self.controls_exercised, 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_every_compact_row_retains_controls_after_real_header_click_and_refresh(self):
        ledgers = {page: ledger for page, ledger in self.window._page_ledgers.items()
                   if not hasattr(ledger, "register")}
        expected = {(page, cap.key) for page, ledger in ledgers.items()
                    for _item, cap in ledger._records if self.available(ledger, cap)}
        self.assertTrue(expected)
        covered = set()
        exercised = 0
        before = self.path.read_bytes()

        def reveal(ledger, capability):
            # The Grouped section heading is the row header a person can click.
            header, heading = self.reveal(ledger, capability)
            self.assertTrue(header.isVisible(), capability.key)
            self.assertTrue(heading.text().strip(), capability.key)
            self.assertTrue(heading.isVisible(), capability.key)
            self.assertTrue(header.isAncestorOf(heading), capability.key)
            self.assertGreater(heading.height(), 0, capability.key)
            QTest.mouseClick(heading, Qt.MouseButton.LeftButton, pos=QPoint(8, heading.height() // 2))
            self.settle()
            return header, heading

        for page, ledger in ledgers.items():
            self.window._select_page(page)
            for item, capability in ledger._records:
                if (page, capability.key) not in expected:
                    continue
                with self.subTest(page=page, row=capability.key):
                    self.assertIs(item, capability.controls)
                    header, heading = reveal(ledger, capability)
                    actual = feature_ledger.row_controls(capability.controls)
                    visible = [control for control in actual if control.isVisibleTo(self.window)]
                    if actual:
                        self.assertTrue(visible, capability.key)
                    for control in visible:
                        self.assertGreater(control.width(), 0, capability.key)
                        self.assertGreater(control.height(), 0,
                                           (capability.key, type(control).__name__, control.accessibleName()))
                    controls, values = self.exercise_controls(ledger, capability.controls)
                    exercised += len(controls)
                    ledger.refresh_states()
                    self.settle()
                    self.assertTrue(header.isAncestorOf(heading), capability.key)
                    for control in visible:
                        self.assertTrue(control.isVisibleTo(self.window), capability.key)
                    self.window._select_page("app")
                    self.window._select_page(page)
                    reveal(ledger, capability)
                    ledger.refresh_states()
                    self.settle()
                    for control in visible:
                        self.assertTrue(control.isVisibleTo(self.window), capability.key)
                    for control, getter, value in values:
                        self.assertEqual(getter(), value, control.accessibleName())
                    covered.add((page, capability.key))
        self.assertEqual(covered, expected)
        self.assertGreater(exercised, 0)
        self.assertEqual(self.path.read_bytes(), before)
        print("COMPACT ROWS COVERED", len(covered), "CONTROLS EXERCISED", exercised, flush=True)

    def test_changing_rows_then_closing_takes_one_click(self):
        self.window._select_page("features")
        ledger = self.window._page_ledgers["features"]
        retained = []
        before = self.path.read_bytes()
        # Grouped rows stay open; what opens and closes is a row's disclosure, which select()
        # opens. Open two in turn, then one real click must close the second.
        keys, seen = [], set()
        for key, target in ledger._targets.items():
            if isinstance(target, DisclosureRow) and id(target) not in seen:
                seen.add(id(target))
                keys.append(key)
        self.assertGreaterEqual(len(keys), 2, keys)
        for key in keys[:2]:
            item, capability = next((item, cap) for item, cap in ledger._records if cap.key == key)
            disclosure = ledger._targets[key]
            owner = capability.controls.parentWidget()
            retained.append((capability, disclosure, owner))
            self.select(ledger, key)
            self.settle()
            self.assertTrue(disclosure.is_open, key)
            self.assertTrue(disclosure.well.isVisibleTo(ledger), key)
            self.assertTrue(disclosure.header.isVisibleTo(ledger), key)
        self.scroll_of(ledger).ensureWidgetVisible(disclosure.button, 0, 12)
        self.settle()
        QTest.mouseClick(disclosure.button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertTrue(ledger.always_open)
        self.assertFalse(disclosure.is_open)
        self.assertFalse(disclosure.well.isVisibleTo(ledger))
        for index, (capability, disclosure, owner) in enumerate(retained):
            self.assertEqual(disclosure.is_open, index == 0, capability.key)
            self.assertIs(capability.controls.parentWidget(), owner)
            self.assertTrue(disclosure.header.isVisibleTo(ledger))
            self.assertTrue(capability.controls.isVisibleTo(ledger))
        self.assertEqual(self.path.read_bytes(), before)

    def test_arrow_key_in_an_empty_control_keeps_the_settings_row_open(self):
        from core import feature_flags
        if not feature_flags.BEAM_ENABLED:
            self.skipTest("Beam library is disabled")
        self.window._select_page("features")
        ledger = self.window.features_page
        item, capability = next((item, cap) for item, cap in ledger._records if cap.key == "beam-library")
        self.select(ledger, capability.key)
        self.settle()
        owner = capability.controls.parentWidget()
        actions = next(control for control in capability.controls.findChildren(QListWidget)
                       if control.accessibleName() == "Actions in the selected destination set")
        self.assertEqual(actions.count(), 0)
        self.assertFalse(actions.isVisible())
        # Empty lists now hide; expose the retained control to test empty-list key handling.
        actions.show()
        self.settle()
        self.assertTrue(actions.isVisible())
        self.scroll_of(ledger).ensureWidgetVisible(actions, 0, 12)
        QApplication.setActiveWindow(self.window)
        actions.setFocus(Qt.FocusReason.OtherFocusReason)
        self.settle()
        QTest.mouseClick(actions.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(8, 8))
        self.assertIs(QApplication.focusWidget(), actions)
        QTest.keyClick(actions, Qt.Key.Key_Down)
        self.settle()
        self.assertIs(ledger._active_capability, capability)
        self.assertIs(item, capability.controls)
        self.assertIs(capability.controls.parentWidget(), owner)
        self.assertTrue(capability.controls.isAncestorOf(actions))
        self.assertIs(QApplication.focusWidget(), actions)
        self.assertTrue(capability.controls.isVisible())

    def test_choosing_a_fixed_style_stops_shuffle(self):
        window = self.window
        window._shuffle_favourites(None)
        self.assertTrue(window._config.surprise_style)
        window._select_page("design")
        window._open_design_picker()
        window.glow_style_choice._set_category("All")
        button = window.glow_style_choice._family_buttons["Pointer handoff"]
        self.settle()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(window._config.glow_style, "shadow_handoff")
        self.assertFalse(window.shuffle_styles_toggle.isChecked())
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(getattr(window._config, key), key)
            self.assertFalse(getattr(app_config.load_config(self.path), key), key)

    def test_disabling_shuffle_discards_a_busy_overlays_previous_roll(self):
        overlay = effect_overlay.EffectOverlay()
        self.addCleanup(overlay.stop)
        rolled = {"glow_style": "circuit_run", "effect_size_fraction": 0.05}
        with patch.object(effect_overlay.surprise, "roll", return_value=rolled):
            overlay.configure("glow", "signal", surprise_settings={"surprise_style": True},
                              surprise_crossing=True)
        overlay.player.arrive(0, "edge", (100, 100), "right")
        self.assertTrue(overlay.player.busy)
        overlay.configure("glow", "signal", surprise_settings={"surprise_style": False},
                          surprise_crossing=True)
        self.assertEqual(overlay._style, "glow")
        self.assertIsNone(overlay._surprise_roll)


if __name__ == "__main__":
    unittest.main()
