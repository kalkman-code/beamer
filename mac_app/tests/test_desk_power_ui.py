"""Power grant persistence and actual callbacks without starting NSApplication."""

import ast
import logging
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))
from core import peerlist, desk_power, feature_flags, protocol
import settings_store


def method(name, **namespace):
    tree = ast.parse((ROOT / "mac_app/machines_panel.py").read_text())
    node = next(item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef) and item.name == name)
    environment = {"tr": lambda text: text, "desk_power": desk_power, "peerlist": peerlist, **namespace}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / "mac_app/machines_panel.py"), "exec"), environment)
    return environment[name]


class View:
    def setAccessibilityLabel_(self, value):
        self.label = value


class PowerGrantTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.multiple(feature_flags, LOCK_ALL_ENABLED=True, PEER_AWAKE_ENABLED=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        self.store = settings_store.SettingsStore(self.path)
        saved = self.store._fresh()
        self.peer = {**settings_store.PEER_DEFAULTS, "id": protocol.id_text(b"p" * 16),
                     "token": protocol.id_text(b"s" * 32), "platform": "windows", "port": 24820,
                     "name": "Studio", "host": "192.0.2.20", "label": "Desk"}
        saved["peers"] = [self.peer]
        self.store.save_settings(saved)

    def test_grants_survive_real_atomic_settings_reload_without_changing_other_fields(self):
        self.store.set_peer_desk_power(self.peer["token"], "allow_lock", True)
        self.store.set_peer_desk_power(self.peer["token"], "keep_awake", True)
        restored = settings_store.SettingsStore(self.path).current()
        grant = restored["peers"][0]["desk_power"]
        self.assertEqual(grant, {"allow_lock": True, "lock_with_desk": False,
                                 "allow_awake": False, "keep_awake": True})
        self.assertEqual(restored["peers"][0]["label"], "Desk")
        self.assertEqual(restored["same_groups"], [])

    def test_failed_grant_validation_leaves_file_unchanged(self):
        before = self.path.read_bytes()
        with self.assertRaises(settings_store.SettingsError):
            self.store.set_peer_desk_power(self.peer["token"], "allow_lock", "yes")
        self.assertEqual(self.path.read_bytes(), before)

    def test_extracted_save_callback_persists_and_refreshes(self):
        panel = types.SimpleNamespace(settings_store=self.store, refresh=mock.Mock(),
                                      logger=logging.getLogger("power-ui-test"), owner=types.SimpleNamespace(_say=mock.Mock()))
        method("_desk_power")(panel, self.peer["token"], "allow_awake", True)
        self.assertTrue(settings_store.SettingsStore(self.path).current()["peers"][0]["desk_power"]["allow_awake"])
        panel.refresh.assert_called_once_with()
        panel.owner._say.assert_not_called()

    def test_failed_save_callback_reports_error_and_refreshes_saved_values(self):
        panel = types.SimpleNamespace(settings_store=self.store, refresh=mock.Mock(),
                                      logger=logging.getLogger("power-ui-test"), owner=types.SimpleNamespace(_say=mock.Mock()))
        with mock.patch.object(self.store, "set_peer_desk_power", side_effect=OSError("read only")):
            method("_desk_power")(panel, self.peer["token"], "allow_lock", True)
        self.assertTrue(panel.owner._say.called)
        panel.refresh.assert_called_once_with()
        self.assertIsNone(panel._rows_key)

    def test_controls_use_independent_flags_and_saved_values(self):
        switches = []
        class Switch:
            def __init__(self, title, on_change):
                self.title, self.callback, self.view = title, on_change, View()
                switches.append(self)
        widgets = types.SimpleNamespace(stack=lambda **kw: [], note=lambda *args, **kw: types.SimpleNamespace(view=View()),
                                        add=lambda parent, view, **kw: parent.append(view), Switch=Switch)
        # Each power switch is a label-left row that keeps its named label.
        panel = types.SimpleNamespace(_desk_power=mock.Mock(), _toggle_row=lambda switch, _title, _help, label:
                                      switch.view.setAccessibilityLabel_(label) or switch.view)
        peer = {**self.peer, "desk_power": {"allow_awake": True}}
        with mock.patch.object(feature_flags, "LOCK_ALL_ENABLED", False):
            method("_power_controls", widgets=widgets)(panel, peer, "Studio")
        self.assertEqual(len(switches), 2)
        self.assertTrue(switches[0].value)
        self.assertFalse(switches[1].value)
        switches[0].callback(False)
        panel._desk_power.assert_called_once_with(self.peer["token"], "allow_awake", False)
        self.assertEqual(switches[0].view.label, "Studio: Allow it to keep this screen awake")
        switches.clear()
        Switch.set_enabled = lambda self, on: setattr(self, "enabled", on)
        method("_power_controls", widgets=widgets)(panel, {**peer, "group_id": "g"}, "Studio")
        self.assertEqual({(False, False)}, {(switch.value, switch.enabled) for switch in switches})


if __name__ == "__main__":
    unittest.main()
