"""Narrator control states and reading order, with synthetic settings offscreen."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (QAbstractButton, QAbstractScrollArea, QAbstractSpinBox, QGridLayout,
                               QApplication, QComboBox, QHBoxLayout, QPushButton, QVBoxLayout, QWidget)

import test_qtport_pages as fixture
import widgets


def tab_chain(root):
    controls = [root]
    control = root.nextInFocusChain()
    while control is not root:
        controls.append(control)
        control = control.nextInFocusChain()
    return controls


class FocusAccessibility(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_every_focusable_control_has_a_name_role_and_matching_enabled_state(self):
        for key in self.window._page_indexes:
            self.window._select_page(key)
            fixture.settle(self.app)
            root = self.window._zoom_content
            for control in root.findChildren(QWidget):
                if not control.isVisibleTo(root) or control.focusPolicy() == Qt.FocusPolicy.NoFocus:
                    continue
                if isinstance(control.parentWidget(), (QComboBox, QAbstractSpinBox, QAbstractScrollArea)):
                    continue
                interface = QAccessible.queryAccessibleInterface(control)
                with self.subTest(page=key, control=type(control).__name__, name=control.accessibleName()):
                    self.assertIsNotNone(interface)
                    self.assertTrue(interface.text(QAccessible.Text.Name).strip())
                    self.assertNotEqual(interface.role(), QAccessible.Role.NoRole)
                    self.assertEqual(bool(interface.state().disabled), not control.isEnabled())
                    if isinstance(control, QAbstractButton) and control.isCheckable():
                        self.assertTrue(interface.state().checkable)
                        self.assertEqual(bool(interface.state().checked), control.isChecked())

    def test_tab_order_follows_mounted_ledger_rows(self):
        for key in self.window._page_indexes:
            self.window._select_page(key)
            fixture.settle(self.app)
            ledger = self.window._page_ledgers.get(key)
            if ledger is None:
                continue
            groups = []
            if hasattr(ledger, "register"):
                for item, _capability in ledger._records:
                    groups.append(ledger.register.itemWidget(item, 0))
                    groups.extend(ledger.register.itemWidget(item.child(index), 0)
                                  for index in range(item.childCount()))
            else:
                groups = [section[0] if isinstance(section, tuple) else section
                          for section in ledger.sections.values()]
            ranked = {}
            for rank, group in enumerate(groups):
                if group is not None:
                    for control in (group, *group.findChildren(QWidget)):
                        if (control.isVisibleTo(ledger) and control.isEnabled()
                                and control.focusPolicy() & Qt.FocusPolicy.TabFocus):
                            ranked[control] = rank
            chain = [control for control in tab_chain(ledger) if control in ranked]
            if not chain:
                continue
            first = min(range(len(chain)), key=lambda index: ranked[chain[index]])
            chain = chain[first:] + chain[:first]
            ranks = [ranked[control] for control in chain]
            with self.subTest(page=key):
                self.assertEqual(ranks, sorted(ranks),
                                 [(ranked[control], control.accessibleName()) for control in chain])


class CustomFocusAccessibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_reordered_rows_keep_card_and_choice_internal_order(self):
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = QVBoxLayout(host)
        later = QWidget(host)
        later_layout = QHBoxLayout(later)
        later_buttons = [QPushButton(name) for name in ("Later select", "Later favourite")]
        for button in later_buttons:
            later_layout.addWidget(button)
        earlier = QWidget(host)
        earlier_layout = QHBoxLayout(earlier)
        earlier_buttons = [QPushButton(name) for name in ("Earlier left", "Earlier right")]
        for button in earlier_buttons:
            earlier_layout.addWidget(button)
        layout.addWidget(earlier)
        layout.addWidget(later)
        widgets.order_tab_groups([host])
        expected = earlier_buttons + later_buttons
        chain = [control for control in tab_chain(earlier_buttons[0]) if control in expected]
        self.assertEqual(chain, expected)
        widgets.order_tab_groups([host])
        self.assertEqual([control for control in tab_chain(earlier_buttons[0]) if control in expected], expected)

    def test_grid_focus_follows_rows_when_controls_are_inserted_in_reverse(self):
        host = QWidget()
        self.addCleanup(host.deleteLater)
        layout = QGridLayout(host)
        bottom, right, left = [QPushButton(name) for name in ("Bottom", "Right", "Left")]
        layout.addWidget(bottom, 1, 0)
        layout.addWidget(right, 0, 1)
        layout.addWidget(left, 0, 0)
        widgets.order_tab_groups([host])
        self.assertEqual([control for control in tab_chain(left) if isinstance(control, QPushButton)],
                         [left, right, bottom])

    def test_custom_canvas_roles_expose_live_read_only_and_disabled_states(self):
        from diagram import AtlasCanvas
        from zone_painter import ZoneCanvas
        for factory in (AtlasCanvas, ZoneCanvas):
            canvas = factory()
            self.addCleanup(canvas.deleteLater)
            interface = QAccessible.queryAccessibleInterface(canvas)
            with self.subTest(canvas=factory.__name__):
                self.assertEqual(interface.role(), QAccessible.Role.Canvas)
                self.assertTrue(interface.text(QAccessible.Text.Name))
                self.assertTrue(interface.state().focusable)
                self.assertFalse(interface.state().readOnly)
                canvas.read_only = True
                self.assertTrue(interface.state().readOnly)
                canvas.setEnabled(False)
                self.assertTrue(interface.state().disabled)

    def test_switch_checked_and_disabled_states_follow_real_changes(self):
        switch = widgets.Switch("Receive input")
        self.addCleanup(switch.deleteLater)
        interface = QAccessible.queryAccessibleInterface(switch)
        self.assertEqual(interface.role(), QAccessible.Role.CheckBox)
        self.assertFalse(interface.state().checked)
        switch.setChecked(True)
        self.assertTrue(interface.state().checked)
        switch.setEnabled(False)
        self.assertTrue(interface.state().checked)
        self.assertTrue(interface.state().disabled)


if __name__ == "__main__":
    unittest.main()
