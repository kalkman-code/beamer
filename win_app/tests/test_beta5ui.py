"""Native regressions with synthetic settings and Qt offscreen."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from core import design_browser
from effect_library import EffectLibrary
import feature_ledger
import theme
import widgets


GROUPS = (("Two portals", (("two_portals", "Two portals", "Signature"),)),
          ("Selvedge", (("thread", "Thread", "Quiet"), ("weave", "Weave", "Medium"))))


class _Preview(QWidget):
    def __init__(self, key):
        super().__init__()
        self.set_effect(key, key, False)

    def set_effect(self, effect, crossing_style, switching):
        self.effect, self.crossing_style, self.switching = effect, crossing_style, switching


class Beta5UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def settle(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_section_header_state_and_keyboard_collapse_keep_controls_outside(self):
        changes = []
        controls = widgets.Module("Controls")
        controls.body.addWidget(QLabel("A saved setting"))
        capability = feature_ledger.Capability("test", "A wrapping capability heading", controls,
            lambda: "Off", "This PC", "Change one setting", "app", lambda: "Off")
        second_controls = widgets.Module("Other controls")
        second_controls.body.addWidget(QLabel("Another saved setting"))
        second = feature_ledger.Capability("other", "Another section", second_controls,
            lambda: "Off", "This PC", "Change another setting", "app", lambda: "Off")
        ledger = feature_ledger.CapabilityLedgerPage(None, [("App", [capability, second])], changes.append)
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        ledger.resize(600, 640)
        ledger.show()
        self.addCleanup(ledger.close)
        self.settle()
        QApplication.setActiveWindow(ledger)
        item = ledger._records[0][0]
        ledger.register.setCurrentItem(item)
        self.settle()
        self.assertIn("collapsed", item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        self.assertFalse(hasattr(ledger, "back_to_register"))
        self.assertFalse(ledger.detail_header.isAncestorOf(controls))
        changes.clear()
        QTest.keyClick(ledger.register, Qt.Key.Key_Space)
        self.assertTrue(ledger._sheet_open)
        self.assertEqual(changes, [])
        self.assertIn("expanded", item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        other_item = ledger._records[1][0]
        QTest.keyClick(ledger.register, Qt.Key.Key_Down)
        self.settle()
        self.assertIn("collapsed", item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        self.assertIn("expanded", other_item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        QTest.keyClick(ledger.register, Qt.Key.Key_Space)
        self.settle()
        self.assertFalse(ledger._sheet_open)
        self.assertIn("collapsed", other_item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        QTest.keyClick(ledger.register, Qt.Key.Key_Space)
        self.settle()
        self.assertTrue(ledger._sheet_open)
        for opened in (False, True):
            QTest.qWait(1000)
            self.settle()
            rect = ledger.register.visualItemRect(other_item)
            self.assertTrue(ledger.register.viewport().rect().contains(rect.center()))
            QTest.mouseClick(ledger.register.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
            self.settle()
            self.assertEqual(ledger._sheet_open, opened)
            self.assertIn("expanded" if opened else "collapsed",
                          other_item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        changes.clear()
        QTest.keyClick(ledger.register, Qt.Key.Key_Enter)
        self.settle()
        self.assertFalse(ledger._sheet_open)
        self.assertIn("collapsed", other_item.data(0, Qt.ItemDataRole.AccessibleTextRole).casefold())
        self.assertEqual(changes, [None])
        ledger.deleteLater()

    def test_catalogue_defaults_and_saved_choice_round_trip(self):
        changes = []
        picker = EffectLibrary(GROUPS, "two_portals", on_change=lambda: None, on_audition=lambda _key: None,
            preview_factory=_Preview, browser_state=design_browser.read({}, "crossing"),
            on_browser_change=changes.append)
        self.addCleanup(picker.view.deleteLater)
        self.assertFalse(picker.content.isHidden())
        self.assertEqual(picker._category, "Favourites")
        self.assertEqual(picker._favourites, {"Two portals", "Selvedge"})
        picker._set_expanded(True)
        self.assertFalse(picker.content.isHidden())
        picker._set_category("All")
        picker._toggle_favourite("Two portals", False)
        picker._toggle_favourite("Selvedge", False)
        restored = EffectLibrary(GROUPS, "two_portals", on_change=lambda: None, on_audition=lambda _key: None,
            preview_factory=_Preview, browser_state=changes[-1])
        self.addCleanup(restored.view.deleteLater)
        self.assertFalse(restored.content.isHidden())
        self.assertEqual(restored._category, "All")
        self.assertEqual(restored._favourites, set())

        reduced = EffectLibrary(GROUPS[:1], "two_portals", on_change=lambda: None,
            on_audition=lambda _key: None, preview_factory=_Preview,
            browser_state=design_browser.read({}, "crossing"), on_browser_change=changes.append)
        self.addCleanup(reduced.view.deleteLater)
        reduced._save_browser()
        self.assertEqual(set(changes[-1]["favourites"]), {"two_portals", "thread"})

    def test_light_inspector_boundary_is_distinct_and_dark_rule_is_unchanged(self):
        previous = theme.is_dark()
        self.addCleanup(theme.set_dark, previous)
        for dark in (False, True):
            theme.set_dark(dark)
            self.assertEqual(theme.P["inspector_edge"], theme.P["rule" if dark else "edge"])
            self.assertIn('QFrame[vernier="inspector"]', theme.stylesheet())

    def test_flat_gallery_keeps_shuffle_outside_and_respects_locks(self):
        changes = []
        picker = EffectLibrary(GROUPS, "two_portals", on_change=lambda: None, on_audition=lambda _key: None,
            preview_factory=_Preview, browser_state=design_browser.read({}, "crossing"),
            on_shuffle=changes.append)
        self.addCleanup(picker.view.deleteLater)
        self.assertFalse(picker.content.isHidden())
        self.assertTrue(picker.featured_scroll.isHidden())
        picker._choose_shuffle("favourites")
        self.assertEqual(changes, [["two_portals", "thread", "weave"]])
        picker.set_enabled(False)
        self.assertFalse(picker._enabled)
        picker._choose_shuffle("all")
        picker.set_enabled(True)
        picker._favourites.clear()
        picker._apply_family_filter()
        picker._choose_shuffle("favourites")
        self.assertEqual(len(changes), 1)
