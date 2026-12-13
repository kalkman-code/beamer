"""The linked 1 s Settings clock must not rebuild the Machines tab order when nothing changed.

The installed Windows app idled at 2.74% of a core with Settings shown against 0.85% hidden. The
linked clock calls set_peers every second, and each call walked the whole window's focus chain
(about 2,500 widgets) through order_tab_groups.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

import machines_win
import theme
import widgets


def _entry(token, name, port=24820):
    return {"token": token, "name": name, "platform": "macos", "port": port, "host": "192.0.2.10",
            "send": True, "allow_drive": False, "in_use": True}


def _item(token, name):
    state = machines_win.peers_view.PeerState("signal", "Connected", "")
    return (_entry(token, name), name, state, "Mac · 192.0.2.10")


def _chain(module):
    """The module's tab-focusable widgets in the window's focus-chain order."""
    focusable = {child for child in module.findChildren(QWidget) if child.focusPolicy() & Qt.FocusPolicy.TabFocus}
    order, control = [], module.window().nextInFocusChain()
    while control is not module.window():
        if control in focusable:
            order.append(control)
        control = control.nextInFocusChain()
    return order


class MachinesTabOrderClockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.module = machines_win.MachinesModule(*([lambda *_: None] * 6))
        self.addCleanup(self.module.deleteLater)
        self.module.resize(640, 600)
        self.module.show()
        self.app.processEvents()
        self.module.set_peers([_item("studio", "Studio")])
        self.app.processEvents()

    def test_removal_confirmation_preserves_the_offline_setup_action(self):
        row = self.module.rows["studio"]
        row._screen_view_info = lambda _: (True, False, "Set up screen viewing")
        self.module.set_peers([_item("studio", "Studio")])
        row._ask(True)
        self.assertTrue(row.screen_view.isHidden())
        row._ask(False)
        self.assertFalse(row.screen_view.isHidden())
        self.assertEqual(row.screen_view.text(), "Set up screen viewing")

    def test_unchanged_peers_leave_the_tab_order_alone(self):
        with patch.object(widgets, "order_tab_groups", wraps=widgets.order_tab_groups) as order:
            for _ in range(5):
                self.module.set_peers([_item("studio", "Studio")])
        order.assert_not_called()

    def test_added_moved_and_removed_rows_still_get_the_layout_tab_order(self):
        for items in ([_item("studio", "Studio"), _item("office", "Office")],
                      [_item("office", "Office"), _item("studio", "Studio")], [_item("office", "Office")]):
            names = [item[1] for item in items]
            with self.subTest(rows=names):
                with patch.object(widgets, "order_tab_groups", wraps=widgets.order_tab_groups) as order:
                    self.module.set_peers(items)
                order.assert_called_once()
                chain = _chain(self.module)
                owners = []
                for control in chain:
                    row = next((token for token, held in self.module.rows.items()
                                if held is control or held.isAncestorOf(control)), None)
                    if row is not None and (not owners or owners[-1] != row):
                        owners.append(row)
                # Each row's controls are contiguous and the rows follow the layout's order.
                self.assertEqual(owners, [item[0]["token"] for item in items])
                widgets.order_tab_groups([self.module])
                self.assertEqual(chain, _chain(self.module))

    def test_a_row_that_changes_its_controls_reorders_once(self):
        row = self.module.rows["studio"]
        with patch.object(widgets, "order_tab_groups", wraps=widgets.order_tab_groups) as order:
            extra = widgets.Switch("Probe switch", parent=row)
            self.module.set_peers([_item("studio", "Studio")])
            self.module.set_peers([_item("studio", "Studio")])
        order.assert_called_once()
        self.assertIn(extra, _chain(self.module))


if __name__ == "__main__":
    unittest.main()
