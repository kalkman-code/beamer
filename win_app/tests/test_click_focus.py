"""Spec section 6: a click never leaves a focus ring; Tab, Shift-Tab and the arrows show one.

A ring is anything the control draws differently with focus than without, so each check grabs the
control focused and again with focus cleared, offscreen, and compares the two."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(ROOT / "win_app" / "tests"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QWidget, QStyle, QStyleOptionFrame

import pages_win
import theme
import widgets
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings

PAGE_KEYS = tuple(key for key, _name, _purpose in pages_win.PAGES)


class ClickFocusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            raise RuntimeError("Click-focus checks require QT_QPA_PLATFORM=offscreen")
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        scratch = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", ROOT / "win_app" / "renders")) / "test-working"
        scratch.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-click-focus-", dir=scratch)
        self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(1100, 900)
        self.window.show()
        self.window.activateWindow()
        self.settle()
        if self.app.platformName() == "offscreen":
            QApplication.setActiveWindow(self.window)
            self.settle()

    def tearDown(self):
        self.window.quit()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def settle(self):
        for _ in range(5):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def field_style_state(self, widget):
        if not isinstance(widget, QLineEdit):
            return None
        option = QStyleOptionFrame()
        widget.initStyleOption(option)
        style = widget.style()
        ancestors = []
        parent = widget
        while parent is not None:
            if parent.property('beamer_appearance') is not None:
                ancestors.append([type(parent).__name__, parent.property('beamer_appearance')])
            parent = parent.parentWidget()
        return dict(focus=bool(option.state & QStyle.StateFlag.State_HasFocus),
                    active=bool(option.state & QStyle.StateFlag.State_Active),
                    window_active=widget.window().isActiveWindow(), frame=widget.hasFrame(),
                    read_only=widget.isReadOnly(), vernier=widget.property('vernier'),
                    style=style.metaObject().className(), line_width=option.lineWidth,
                    frame_width=style.pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, option, widget),
                    contents=style.subElementRect(QStyle.SubElement.SE_LineEditContents, option, widget).getRect(),
                    ancestors=ancestors)

    def ring_drawn(self, widget):
        self.settle()
        self.assertTrue(widget.hasFocus(), f"{widget!r} should hold focus for this check")
        focused_style = self.field_style_state(widget)
        focused = widget.grab().toImage()
        focused_active = self.window.isActiveWindow()
        widget.clearFocus()
        self.settle()
        plain_style = self.field_style_state(widget)
        plain = widget.grab().toImage()
        cleared = not widget.hasFocus()
        focus_after_clear = QApplication.focusWidget()
        changed = focused != plain
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self.settle()
        changed_after_restore = focused != plain
        if not changed_after_restore and isinstance(widget, QLineEdit):
            valid = not focused.isNull() and not plain.isNull() and focused.size() == plain.size()
            differences = sum(focused.pixel(x, y) != plain.pixel(x, y)
                              for y in range(focused.height()) for x in range(focused.width())) if valid else None
            points = [(1, focused.height() // 2), (2, focused.height() // 2),
                      (focused.width() // 2, 1), (focused.width() // 2, 2)] if valid and min(focused.width(), focused.height()) > 2 else []
            print('CLICK_FOCUS_DIAGNOSTICS ' + json.dumps(dict(
                object_name=widget.objectName(), platform=self.app.platformName(),
                focused_window_active=focused_active, cleared=cleared,
                changed_before_restore=changed, changed_after_restore=changed_after_restore,
                focused_style=focused_style, plain_style=plain_style,
                focused_border=[focused.pixelColor(x, y).name() for x, y in points],
                plain_border=[plain.pixelColor(x, y).name() for x, y in points],
                focus_after_clear=type(focus_after_clear).__name__,
                focused_size=[focused.width(), focused.height()], plain_size=[plain.width(), plain.height()],
                focused_null=focused.isNull(), plain_null=plain.isNull(), different_pixels=differences,
                inline_stylesheet=widget.styleSheet()), sort_keys=True), flush=True)
        return changed_after_restore

    def press(self, widget):
        """A mouse press that takes focus, released off the control so nothing is triggered."""
        self.assertEqual(self.app.platformName(), "offscreen")
        QApplication.setActiveWindow(self.window)
        self.assertTrue(self.window.isActiveWindow())
        QTest.mousePress(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         widget.rect().center())
        QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                           QPoint(-50, -50))
        self.settle()

    def visible(self, kind, page, test=lambda _widget: True):
        self.window._select_page(page)
        ledger = self.window.features_page if page == "features" else self.window._page_ledgers.get(page)
        capabilities = [None] + ([capability for item, capability in ledger._records
                                  if item is None or not item.isHidden()]
                                 if ledger is not None else [])
        for capability in capabilities:
            if capability is not None:
                ledger.select(capability.key, reveal=page != "crossing")
            self.settle()
            for widget in self.window.findChildren(kind):
                if widget.isVisibleTo(self.window) and widget.focusPolicy() & Qt.FocusPolicy.ClickFocus and test(widget):
                    return widget
        return None

    def controls(self):
        found = {}
        kinds = {
            "choice": (QPushButton, lambda w: w.property("vernier") == "choice"),
            "tile": (widgets._Tile, lambda _w: True),
            "swatch": (widgets._Swatch, lambda _w: True),
            "switch": (widgets.Switch, lambda _w: True),
            "remove": (QPushButton, lambda w: w.property("vernier") == "remove"),
            "primary": (QPushButton, lambda w: w.property("vernier") == "primary"),
            "button": (QPushButton, lambda w: w.property("vernier") in (None, "", "small")),
            "keycap": (QPushButton, lambda w: w.property("vernier") == "keycap"),
        }
        for name, (kind, test) in kinds.items():
            for page in PAGE_KEYS:
                widget = self.visible(kind, page, test)
                if widget is not None:
                    found[name] = (page, widget)
                    break
        # The new tile and swatch pickers must keep the component focus contract.
        for name, make in (("tile", lambda: widgets._Tile(lambda: None, self.window)),
                           ("swatch", lambda: widgets._Swatch(["#36c7b5"], "Synthetic colour", self.window))):
            if name not in found:
                control = make()
                control.setGeometry(8, 48 if name == "tile" else 132, 120, 72)
                control.show()
                found[name] = (PAGE_KEYS[0], control)
        if "remove" not in found:
            # Remove buttons exist only beside ignored inputs, which the synthetic settings lack.
            remove = QPushButton("Remove", self.window)
            remove.setProperty("vernier", "remove")
            remove.move(8, 8)
            remove.show()
            found["remove"] = (PAGE_KEYS[0], remove)
        return found

    def test_a_press_on_each_control_type_leaves_no_ring(self):
        found = self.controls()
        self.assertTrue({"choice", "tile", "swatch", "switch", "remove", "button"} <= set(found), sorted(found))
        for name, (page, widget) in found.items():
            with self.subTest(control=name, page=page):
                self.assertIs(self.visible(type(widget), page, lambda candidate: candidate is widget), widget)
                self.press(widget)
                if widget.hasFocus():
                    self.assertFalse(self.ring_drawn(widget), name)

    def test_tab_shows_a_ring_and_the_next_press_clears_it(self):
        page, choice = self.controls()["choice"]
        self.assertIs(self.visible(type(choice), page, lambda candidate: candidate is choice), choice)
        self.press(choice)
        choice.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(choice, Qt.Key.Key_Tab)
        self.settle()
        tabbed = QApplication.focusWidget()
        self.assertIsNotNone(tabbed)
        self.assertIsNot(tabbed, choice)
        if not isinstance(tabbed, QLineEdit):
            self.assertTrue(self.ring_drawn(tabbed), repr(tabbed))
        QTest.keyClick(tabbed, Qt.Key.Key_Backtab)
        self.settle()
        back = QApplication.focusWidget()
        self.assertTrue(self.ring_drawn(back), repr(back))
        words = next(w for w in self.window.findChildren(QLabel)
                     if w.isVisibleTo(self.window) and w.focusPolicy() == Qt.FocusPolicy.NoFocus and w.width() > 20)
        self.press(words)
        self.assertIs(QApplication.focusWidget(), back, "a press on a label keeps focus where it was")
        self.assertFalse(self.ring_drawn(back), "but ends keyboard navigation")
        QTest.keyClick(back, Qt.Key.Key_Tab)
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
        self.settle()
        self.assertTrue(self.ring_drawn(QApplication.focusWidget()))
        self.press(choice)
        if choice.hasFocus():
            self.assertFalse(self.ring_drawn(choice))
        back.setFocus(Qt.FocusReason.OtherFocusReason)
        self.settle()
        self.assertFalse(self.ring_drawn(back), "a press ends keyboard navigation everywhere")

    def test_other_keys_after_a_press_leave_the_ring_off(self):
        page, choice = self.controls()["choice"]
        self.assertIs(self.visible(type(choice), page, lambda candidate: candidate is choice), choice)
        self.press(choice)
        choice.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(choice, Qt.Key.Key_A)
        QTest.keyClick(choice, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertFalse(self.ring_drawn(choice))

    def test_arrows_count_as_navigation(self):
        self.assertTrue(widgets.is_navigation_key(Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier))
        self.assertTrue(widgets.is_navigation_key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier))
        self.assertFalse(widgets.is_navigation_key(Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier))
        self.assertFalse(widgets.is_navigation_key(Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier))

    def test_a_line_edit_keeps_its_ring_while_typing(self):
        self.window._select_page("computers")
        self.window._page_ledgers["computers"].select("connection")
        self.settle()
        field = self.window.port_entry
        self.assertTrue(field.isVisibleTo(self.window))
        self.assertTrue(field.isEnabled())
        self.press(field)
        self.assertTrue(field.hasFocus(),
                        f"active={self.window.isActiveWindow()} focus={QApplication.focusWidget()!r}")
        self.assertTrue(self.ring_drawn(field))
        QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(field, "24831")
        self.settle()
        self.assertEqual(field.text(), "24831")
        self.assertTrue(self.ring_drawn(field))


if __name__ == "__main__":
    unittest.main()
