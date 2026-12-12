"""Enrolment permission discovery and Full-runtime shutdown, without native services."""

import copy
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import node_mode, receiver
from core.tests.test_node_input_adapters import load
from core.tests.test_node_mode import active, settings


class NodeManagementTests(unittest.TestCase):
    def mac(self):
        self.compat = SimpleNamespace(post_event_access=Mock(return_value=False),
            input_monitoring=Mock(return_value=True))
        return load('mac_app/node_management.py', {'ApplicationServices': Mock(), 'Quartz': Mock(),
            'desktop_mac': Mock(), 'macos_compat': self.compat})

    def test_mac_clipboard_is_available_without_input_access_and_never_prompts(self):
        module = self.mac()
        self.assertEqual(module.permissions(), ('clipboard',))
        self.compat.post_event_access.return_value = True
        self.assertEqual(module.permissions(), ('input', 'clipboard'))

    def test_qt_clipboard_remains_available_on_wayland_and_locked_windows(self):
        parts = SimpleNamespace(WAYLAND=True, desktop=Mock())
        module = load('win_app/node_management.py', {'app_config': Mock(), 'platform_parts': parts})
        self.assertEqual(module.permissions(), ('clipboard',))
        parts.WAYLAND = False
        with patch.object(module.sys, 'platform', 'win32'), patch.dict('sys.modules', {
                'secure_desktop_win': SimpleNamespace(normal_desktop_available=lambda: False)}):
            self.assertEqual(module.permissions(), ('clipboard',))

    def test_mac_local_enrolment_stops_full_capture_and_keeps_input_blocked_until_local_start(self):
        module = self.mac()
        held = settings()
        lock = threading.RLock()

        def change(transform):
            staged = transform(copy.deepcopy(held))
            held.clear()
            held.update(staged)
            return copy.deepcopy(held)

        store = SimpleNamespace(path='/unused', current=lambda: held, node_transaction=change, lock=lock)
        book = receiver.PeerBook(store.current, lambda value: None, lock)
        controller = SimpleNamespace(book=book, _identity_fn=lambda: {'caps': []}, _peers_up={},
            _return_local=Mock(), stop=Mock())
        session = module.attach(controller, store)
        self.assertIn(node_mode.CAPABILITY, controller._identity_fn()['caps'])
        session._change(lambda value: active())
        controller.stop.assert_called_once()
        self.assertTrue(book.node_local_start_required)
        self.assertFalse(book.group_input_allowed(held['node_mode']['parent_id']))
        session._change(lambda value: value)
        controller.stop.assert_called_once()
