"""Pinned portal configuration, receipt and timer lifecycle with fake panels."""

from contextlib import ExitStack
import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock, patch

import pinned_portal_mac as native
from tests import test_pinned_portal_mac as fixtures


class PinnedPortalLifecycleTests(unittest.TestCase):
    def setUp(self):
        fixtures.PinnedPortalMacTests.setUp(self)
        self.panel, self.view, self.button = MagicMock(), MagicMock(), MagicMock()
        self.panel.isVisible.return_value = True
        self.hidden = Mock()
        self.target._hide = self.hidden
        stack = self.enterContext(ExitStack())
        panel_class = stack.enter_context(patch.object(native, '_PortalPanel'))
        panel_class.alloc().initWithContentRect_styleMask_backing_defer_.return_value = self.panel
        view_class = stack.enter_context(patch.object(native, '_PortalView'))
        view_class.alloc().initWithFrame_.return_value = self.view
        button_class = stack.enter_context(patch.object(native.AppKit, 'NSButton'))
        button_class.alloc().initWithFrame_.return_value = self.button
        stack.enter_context(patch.object(native, 'displays', return_value=[
            dict(id='primary', rect=(0, 0, 1920, 1080), primary=True, name='Synthetic screen')]))
        self.mouse = NS(x=100, y=-100)
        stack.enter_context(patch.object(native.AppKit, 'NSEvent',
            NS(mouseLocation=lambda: self.mouse)))
        self.timer_factory = stack.enter_context(patch.object(native.Foundation, 'NSTimer'))
        self.timer_factory.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_.side_effect = (
            lambda *_args: Mock())

    def test_refresh_reuses_the_panel_and_configuration_change_invalidates_a_pending_drop(self):
        self.target.refresh()
        self.assertIs(self.target.panel, self.panel)
        self.view.registerForDraggedTypes_.assert_called_once_with([native.AppKit.NSPasteboardTypeFileURL])
        self.assertEqual(self.target.state_name, 'ready')
        self.assertEqual(self.target.drag_enter(self.info), native.AppKit.NSDragOperationCopy)
        self.assertTrue(self.target.candidate)
        first_timer = self.target.proximity_timer
        self.target.refresh()
        self.assertIs(self.target.proximity_timer, first_timer)
        self.config['position'] = 'top'
        self.target.refresh()
        self.assertEqual(self.target.edge, 'top')
        self.assertFalse(self.target.candidate)
        self.assertIsNone(self.target.sequence)
        self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_not_called()

    def test_disabled_or_missing_display_hides_the_target_and_stops_proximity_polling(self):
        self.target.refresh()
        timer = self.target.proximity_timer
        self.config['enabled'] = False
        self.target.refresh()
        timer.invalidate.assert_called_once_with()
        self.assertIsNone(self.target.proximity_timer)
        self.panel.orderOut_.assert_called_with(None)
        self.config['enabled'] = True
        with patch.object(native, 'displays', return_value=[]):
            self.target.refresh()
        self.assertIsNone(self.target.proximity_timer)
        self.offer.assert_not_called()

    def test_receipt_expiry_clears_arrival_and_close_invalidates_both_timers_once(self):
        self.config['receive_enabled'] = True
        self.target.refresh()
        snapshot = dict(id='verified-transfer', direction='receive', state='complete',
                        paths=[str(self.path)], peer=(b'p' * 16).hex())
        self.assertTrue(self.target.received([snapshot]))
        self.assertTrue(self.target.arrival)
        self.assertEqual(self.target.state_name, 'arrival')
        receipt = self.target.timer
        self.assertIsNotNone(receipt)
        self.target.receiptExpired_(None)
        self.assertFalse(self.target.arrival)
        self.assertIsNone(self.target.timer)
        self.assertEqual(self.target.state_name, 'ready')
        self.target._receipt_timer()
        receipt = self.target.timer
        proximity = self.target.proximity_timer
        self.target.close()
        self.target.close()
        receipt.invalidate.assert_called_once_with()
        proximity.invalidate.assert_called_once_with()
        self.panel.close.assert_called_once_with()
        self.assertIsNone(self.target.panel)

    def test_hide_cancels_candidate_hover_and_receipt_before_saving_the_hidden_choice(self):
        self.target.refresh()
        self.target.drag_enter(self.info)
        self.target.set_hovered(True)
        self.target._receipt_timer()
        self.target.hidePortal_(None)
        self.assertFalse(self.target.candidate)
        self.assertFalse(self.target.hovered)
        self.assertFalse(self.target.arrival)
        self.assertIsNone(self.target.timer)
        self.assertIsNone(self.target.proximity_timer)
        self.hidden.assert_called_once_with()

    def test_proximity_ignores_stationary_startup_position_then_tracks_real_movement(self):
        self.target.refresh()
        self.target.proximityTick_(None)
        self.assertIsNone(self.target._pointer_point)
        self.mouse.x = 110
        self.target.proximityTick_(None)
        self.assertEqual(self.target._pointer_point, (110, 100))
        self.target.set_hovered(False)
        self.assertIsNone(self.target._pointer_point)
