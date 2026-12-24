"""Synthetic Audio settings persistence regressions."""

import base64
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import audio_product, profiles, settings_sync
from settings_store import SettingsStore, config_to_raw


PEER = base64.urlsafe_b64encode(bytes([1]) * 16).decode().rstrip("=")
LEGACY = dict(enabled=True, capture_consent=True, destination=PEER, sources=[PEER],
              output='synthetic-headphones', capture_app='music', follow_input=False,
              full_duplex=True, mic_enabled=True, mic_muted=True, mute_local_speaker=True)
PREFERENCES = audio_product.desktop_preferences(LEGACY)
BASE = dict(host="192.0.2.10", port=24820, auth_token="synthetic-token",
            trigger_key="alt_r", double_tap_ms=300, key_map={"cmd": "ctrl", "cmd_r": "ctrl"},
            reconnect_interval_s=2.0)


class AudioSettingsTest(unittest.TestCase):
    def test_mixer_levels_for_each_output_and_individual_mutes_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            store.save(BASE)
            prefs = audio_product.set_local_mix(None, volume=73, mute_shared_here=True)
            prefs = audio_product.set_peer_route(prefs, PEER, muted=True, volume=42)
            prefs = audio_product.set_output_mix(prefs, volume=67, limit=80)
            prefs = audio_product.set_output_device(prefs, 'phones')
            prefs = audio_product.set_output_mix(prefs, limit=50, muted=True, only=PEER)
            store.set_audio_follow(prefs)
            saved = SettingsStore(path).load_settings()['audio_follow']
            self.assertEqual(saved, prefs)
            self.assertTrue(saved['mute_shared_here'])
            self.assertFalse(saved['local_muted'])
            self.assertEqual(saved['peer_routes'][PEER]['volume'], 42)
            self.assertTrue(saved['peer_routes'][PEER]['muted'])
            self.assertEqual(audio_product.output_mix(saved), (50, 50, True, PEER))
            default = audio_product.set_output_device(saved, '')
            self.assertEqual(audio_product.output_mix(default), (67, 80, True, PEER))

    def test_only_a_new_install_starts_on_follow_keyboard_and_mouse(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            fresh = SettingsStore(path).load_settings()["audio_follow"]
            self.assertEqual((fresh["local_route"], fresh["local_route_origin"]), ("follow", "default"))
            self.assertEqual(SettingsStore(path).load_settings()["audio_follow"], fresh)
            settings = json.loads(path.read_text(encoding="utf-8"))
            for saved in (None, {"local_route": "local"}, {"hear_controlled": True}):
                with self.subTest(saved=saved):
                    settings.pop("audio_follow", None)
                    path.write_text(json.dumps(settings | ({"audio_follow": saved} if saved else {})), encoding="utf-8")
                    after = SettingsStore(path).load_settings()["audio_follow"]
                    self.assertEqual(after["local_route"], "local")
                    self.assertNotIn("local_route_origin", after)

    def test_audio_round_trips_and_survives_an_unrelated_config_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            store.save(BASE)
            store.set_audio_follow(copy.deepcopy(LEGACY))
            reloaded = SettingsStore(path)
            reloaded.load()
            self.assertEqual(reloaded.current()["audio_follow"], PREFERENCES)
            raw = config_to_raw(reloaded.load())
            raw["check_updates"] = not raw["check_updates"]
            reloaded.save(raw)
            self.assertEqual(SettingsStore(path).load_settings()["audio_follow"], PREFERENCES)

    def test_defaults_do_not_authorise_capture_or_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            store.save(BASE)
            defaults = store.current()['audio_follow']
            self.assertTrue(defaults['hear_controlled'])
            self.assertFalse(defaults['mic_enabled'])
            self.assertFalse(defaults['capture_consent'])
            migrated = store.set_audio_follow(dict(enabled=1, capture_consent='true', output=None))
            self.assertFalse(migrated['hear_controlled'])
            self.assertEqual(migrated['output'], '')

    def test_audio_does_not_enter_profiles_or_shared_values(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            store.save(BASE)
            row = copy.deepcopy(profiles.live_row(store.current()))
            desk = profiles.desk_message(store.current())
            store.set_audio_follow(PREFERENCES)
            self.assertEqual(profiles.live_row(store.current()), row)
            self.assertEqual(profiles.desk_message(store.current()), desk)
            self.assertNotIn("audio_follow", settings_sync.mac_values(config_to_raw(store.load())))


if __name__ == "__main__":
    unittest.main()
