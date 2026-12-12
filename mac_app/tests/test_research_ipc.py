"""Exercise the actual AppKit dispatch method without constructing NSApplication."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import feature_flags


def shell_request():
    path = Path(__file__).resolve().parents[1] / 'kvm_bridge_app.py'
    tree = ast.parse(path.read_text())
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ControlWindow')
    method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == 'shell_request')
    method.decorator_list = []
    module = ast.Module(body=[method], type_ignores=[])
    dispatch = Mock(side_effect=lambda callback, schedule: callback())
    namespace = dict(shell_send_mac=SimpleNamespace(on_main_thread=dispatch),
                     AppHelper=SimpleNamespace(callAfter=Mock()))
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), namespace)
    return namespace['shell_request'], dispatch


class IPCDispatchTests(unittest.TestCase):
    def test_control_uses_existing_main_thread_dispatch_without_opening_window(self):
        method, dispatch = shell_request()
        backend = SimpleNamespace(home=Mock(return_value=True))
        window = SimpleNamespace(research_control=backend)
        payload = dict(version=1, op='control', command='home')
        with patch.object(feature_flags, 'LOCAL_CONTROL_ENABLED', False):
            self.assertFalse(method(window, payload)['ok'])
        backend.home.assert_not_called()
        self.assertEqual(method(window, payload), dict(ok=True))
        backend.home.assert_called_once_with()
        self.assertEqual(dispatch.call_count, 2)
