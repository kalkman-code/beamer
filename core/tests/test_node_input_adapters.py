"""Production adapter wiring with fake native backends; no GUI, sockets or capture."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import node_mode
from core.tests.test_node_mode import active, PARENT


ROOT = Path(__file__).resolve().parents[2]


def load(relative, modules):
    spec = importlib.util.spec_from_file_location('node_input_adapter_fixture', ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    with patch.dict('sys.modules', modules):
        spec.loader.exec_module(module)
    return module


class FakeController:
    def __init__(self, *args, **kwargs):
        self.event_tap = None
        self.capture_thread = None
        self.redirecting = False
        self.owner = SimpleNamespace(away=False)
        self.start = Mock()
        self.stop = Mock()
        self.update_config = Mock()
        self.start_input_capture = Mock()
        self.set_redirecting = Mock()
        self.clipboard_settings = Mock(return_value={})
        self.book = kwargs.get('book')

    def _event_tap_callback(self, *args):
        return 'translated'


class NodeAdaptersTests(unittest.TestCase):
    def setUp(self):
        self.saved = active()
        self.runtime = SimpleNamespace(book=Mock(), transport_book=Mock(),
            input_ready=Mock(return_value=False), identity=Mock(return_value={}),
            session=SimpleNamespace(link_ready=Mock(return_value=False)))

    def mac(self):
        return load('mac_app/node_input.py', {
            'ApplicationServices': Mock(), 'Quartz': Mock(),
            'bridge': SimpleNamespace(KVMController=FakeController, clipboard_mac=Mock()),
            'config': SimpleNamespace(parse_config=Mock(return_value=Mock())),
            'desktop_mac': Mock(), 'input_injector_mac': Mock(), 'macos_compat': Mock(),
            'settings_store': SimpleNamespace(raw_from_settings=Mock(return_value={})),
        })

    def qt(self):
        self.capture = Mock()
        self.config = SimpleNamespace(trigger_key='f12', trigger_style='double_tap', double_tap_ms=300)
        self.parts = SimpleNamespace(WAYLAND=False, capture=self.capture, desktop=Mock(),
            clipboard=Mock(), injector=Mock())
        return load('win_app/node_input.py', {
            'app_config': SimpleNamespace(config_from_dict=Mock(return_value=self.config),
                _flat_from_settings=Mock(return_value={})),
            'platform_parts': self.parts,
            'sender': SimpleNamespace(LinkSender=Mock(return_value=Mock())),
        })

    def test_mac_start_and_close_wire_restricted_books_without_native_capture(self):
        module = self.mac()
        server = Mock()
        link = Mock()
        with patch.object(module.receiver, 'LinkResponder', return_value=server) as responder, \
                patch.object(module, 'ServiceKeyLink', return_value=link) as outbound:
            backend = module.Backend(self.runtime)
            backend.start(self.saved, False)
            self.assertIs(responder.call_args.args[0], self.runtime.transport_book)
            self.assertIs(outbound.call_args.args[1], self.runtime.transport_book)
            self.assertIs(backend.controller.book, self.runtime.book)
            backend.controller.start_input_capture.assert_not_called()
            backend.close()
            link.stop.assert_called_once()
            server.stop.assert_called_once()
            backend.controller.stop.assert_called_once()

    def test_mac_native_capture_callback_rechecks_readiness(self):
        module = self.mac()
        controller = module._Controller()
        controller.node_runtime = self.runtime
        event = object()
        self.assertIs(controller._event_tap_callback(None, 1, event, None), event)
        self.runtime.input_ready.return_value = True
        self.assertEqual(controller._event_tap_callback(None, 1, event, None), 'translated')

    def test_qt_start_uses_existing_sender_and_separate_management_link(self):
        module = self.qt()
        server = Mock()
        link = Mock()
        with patch.object(module.receiver, 'LinkResponder', return_value=server) as responder, \
                patch.object(module, 'ServiceKeyLink', return_value=link) as outbound:
            backend = module.Backend(self.runtime)
            backend.start(self.saved, False)
            self.assertIs(responder.call_args.args[0], self.runtime.transport_book)
            self.assertIs(outbound.call_args.args[1], self.runtime.transport_book)
            self.capture.Hooks.return_value.start.assert_not_called()
            self.assertFalse(backend._key('a', True))
            backend.sender.on_key.assert_not_called()
            backend.close()
            server.stop.assert_called_once()
            link.stop.assert_called_once()
            backend.sender.stop.assert_called_once()

    def test_connection_readiness_uses_authenticated_session_snapshot_without_native_locks(self):
        for module in (self.mac(), self.qt()):
            backend = module.Backend(self.runtime)
            backend.parent_link = Mock()
            backend.parent_link.live.return_value = False
            backend.server = Mock()
            backend.server.group_caps_of.side_effect = AssertionError('Responder lock inversion')
            self.assertFalse(backend.connected(PARENT))
            self.runtime.session.link_ready.return_value = True
            self.assertTrue(backend.connected(PARENT))
            backend.server.group_caps_of.assert_not_called()
            self.runtime.session.link_ready.return_value = False


if __name__ == '__main__':
    unittest.main()
