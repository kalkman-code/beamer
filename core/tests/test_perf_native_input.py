"""Bound native event reads without starting capture or posting input."""

import unittest
from unittest.mock import Mock

from core.tests.test_kbsrc_mac_release_safety import Q, controller


class NativeInputWorkBudget(unittest.TestCase):
    def test_physical_button_reads_immutable_source_mark_once(self):
        app = controller()
        app._was_injected = Mock(return_value=False)
        event = {}
        self.assertIs(app._event_tap_input(None, Q.kCGEventLeftMouseDown, event, None), event)
        self.assertFalse(app.outbound.qsize())
        self.assertEqual(app.errors, [])
        app._was_injected.assert_called_once_with(event)

    def test_injected_button_reads_source_mark_once_and_stays_local(self):
        app = controller()
        app._was_injected = Mock(return_value=True)
        app._reset_local_screens = Mock()
        event = {}
        self.assertIs(app._event_tap_input(None, Q.kCGEventLeftMouseDown, event, None), event)
        self.assertFalse(app.outbound.qsize())
        self.assertEqual(app.errors, [])
        app._reset_local_screens.assert_called_once_with()
        app._was_injected.assert_called_once_with(event)
