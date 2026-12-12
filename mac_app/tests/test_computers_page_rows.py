"""Computers page rows through native events, real disk storage and a page round trip."""

import json
from types import SimpleNamespace
from unittest import mock

import shell_windows_mac
import test_row_interaction as row_interaction

from test_crossing_page_machines import BEE, Page, token


class ComputersPageRowTests(Page):
    def test_same_names_switch_is_bare_below_this_macs_name_and_saves_a_click(self):
        self.enterContext(mock.patch.object(shell_windows_mac, 'windows', return_value=[]))
        control = self.build([(BEE, token(100), 'Bee', {'side': 'right'})])
        control._select_page('computers')
        clicker = SimpleNamespace(window=control.window)
        switch = control.names_same_switch
        name_view = control.panel._own_rename_views[0]
        page = control.pages['computers'].documentView()
        # The Mac's own name leads the card; the switch follows it, bare in its row.
        name_y = name_view.convertRect_toView_(name_view.bounds(), page).origin.y
        switch_y = switch.view.convertRect_toView_(switch.view.bounds(), page).origin.y
        self.assertLess(name_y, switch_y) if page.isFlipped() else self.assertGreater(name_y, switch_y)
        layer = switch.view.superview().layer()
        self.assertTrue(layer is None or layer.backgroundColor() is None)
        self.assertFalse(switch.value)

        row_interaction.RowInteractionTests.click(clicker, switch.view)
        control._flush()
        self.assertTrue(switch.value)
        self.assertIn('names', json.loads(self.store.path.read_text())['same_groups'])
        control._select_page('advanced')
        control._select_page('computers')
        self.assertTrue(control.names_same_switch.value)

        row_interaction.RowInteractionTests.click(clicker, switch.view)
        control._flush()
        self.assertFalse(switch.value)
        self.assertNotIn('names', json.loads(self.store.path.read_text())['same_groups'])
        self.assertFalse(control.window.isVisible())
