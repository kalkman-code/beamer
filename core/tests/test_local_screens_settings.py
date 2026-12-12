"""Own-screen preferences survive platform settings saves and never reach a peer.

The existing AST harness executes settings decisions without importing either GUI app.
"""

import copy
import tempfile
import unittest
from pathlib import Path

from core import protocol, settings_sync
from core.tests.test_mobile_pairing_config import MAC, WIN, disk_adapters, mac_config, peer, settings, win_flat
from core.tests.test_settings_sync import KEYS, mac_raw, pc_config


LOCAL = dict(own_screens_resistance=True, own_screens_resistance_px=235,
             own_screens_hold_full_screen=True)


class LocalScreensSettings(unittest.TestCase):
    def test_mac_disk_save_rejects_invalid_resistance_before_merging_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            store, _qt, _qt_path = disk_adapters(Path(directory))
            initial = store.current()
            original = store.path.read_bytes()
            for key in ("resistance_px", "own_screens_resistance_px"):
                for value in (-1, protocol.MAX_RESISTANCE_PX + 1, True, 1.5):
                    with self.subTest(key=key, value=value):
                        data = copy.deepcopy(initial)
                        data["crossing"][key] = value
                        with self.assertRaisesRegex(ValueError, "crossing." + key):
                            store.save_settings(data)
                        self.assertEqual(store.path.read_bytes(), original)

    def test_mac_disk_save_keeps_the_supported_resistance_range(self):
        with tempfile.TemporaryDirectory() as directory:
            store, _qt, _qt_path = disk_adapters(Path(directory))
            for value in (0, 120, 500, 501, protocol.MAX_RESISTANCE_PX):
                data = store.current()
                data["crossing"].update(resistance_px=value, own_screens_resistance_px=value)
                store.save_settings(data)
                store._cache = None
                crossing = store.current()["crossing"]
                self.assertEqual(crossing["resistance_px"], value)
                self.assertEqual(crossing["own_screens_resistance_px"], value)

    def test_mac_preferences_survive_no_peer_and_paired_saves(self):
        for peers in ([], [peer(3, "windows", 24820)]):
            with self.subTest(paired=bool(peers)):
                base = settings(peers)
                cfg = mac_config(base)
                cfg.crossing.update(LOCAL)
                saved = MAC["_merge_config"](base, cfg)
                reloaded = MAC["raw_from_settings"](saved)
                self.assertEqual({key: reloaded["crossing"][key] for key in LOCAL}, LOCAL)
                self.assertEqual(saved["peers"], base["peers"])

    def test_qt_preferences_survive_no_peer_and_paired_saves(self):
        for peers in ([], [peer(3, "mac", 24820)]):
            with self.subTest(paired=bool(peers)):
                base = settings(peers)
                saved = copy.deepcopy(base)
                WIN["_apply_flat"](saved, win_flat(base, **LOCAL))
                reloaded = WIN["_flat_from_settings"](saved)
                self.assertEqual({key: reloaded[key] for key in LOCAL}, LOCAL)
                self.assertEqual(saved["peers"], base["peers"])

    def test_mac_same_on_all_machines_does_not_send_local_preferences(self):
        self.assert_local_not_sent(settings_sync.mac_values(mac_raw(**LOCAL)))

    def test_qt_same_on_all_machines_does_not_send_local_preferences(self):
        self.assert_local_not_sent(settings_sync.pc_values(pc_config(**LOCAL)))

    def assert_local_not_sent(self, values):
        data = settings_sync.message_data(True, 7, {**values, **LOCAL})
        self.assertTrue(set(LOCAL).isdisjoint(data["crossing"]))
        self.assertTrue(set(LOCAL).isdisjoint(data["design"]))

    def test_peer_cannot_change_local_settings_even_with_unknown_fields(self):
        data = settings_sync.message_data(True, 7)
        data.setdefault("crossing", {}).update(LOCAL)
        _on, _stamp, values = settings_sync.read(data, KEYS)
        self.assertTrue(set(LOCAL).isdisjoint(values))
        changed = settings_sync.apply_mac(mac_raw(**LOCAL), {key: False for key in LOCAL})
        self.assertEqual({key: changed["crossing"][key] for key in LOCAL}, LOCAL)
