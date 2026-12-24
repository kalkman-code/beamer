"""Synthetic Audio settings persistence regressions."""

import base64
import copy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import app_config
from core import audio_product, profiles, settings_sync


PEER = base64.urlsafe_b64encode(bytes([1]) * 16).decode().rstrip("=")
LEGACY = dict(enabled=True, capture_consent=True, destination=PEER, sources=[PEER],
              output='synthetic-headphones', capture_app='music', follow_input=False,
              full_duplex=True, mic_enabled=True, mic_muted=True, mute_local_speaker=True)
PREFERENCES = audio_product.desktop_preferences(LEGACY)


class AudioSettingsTest(unittest.TestCase):
    def test_audio_round_trips_and_survives_an_unrelated_config_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, app_config.default_config())
            app_config.set_audio_follow(path, copy.deepcopy(LEGACY))
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual(app_config.load_settings(path)["audio_follow"], PREFERENCES)
            app_config.save_config(path, replace(loaded, check_updates=not loaded.check_updates))
            self.assertEqual(app_config.load_settings(path)["audio_follow"], PREFERENCES)

    def test_output_levels_shared_mute_and_solo_survive_a_settings_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, app_config.default_config())
            prefs = audio_product.set_local_mix({}, volume=72, mute_shared_here=True)
            prefs = audio_product.set_peer_route(prefs, PEER, volume=65, muted=True)
            prefs = audio_product.set_output_mix(prefs, volume=40, limit=55)
            prefs = audio_product.set_output_device(prefs, "synthetic-headphones")
            prefs = audio_product.set_output_mix(prefs, volume=68, limit=75, muted=True, only=PEER)
            app_config.set_audio_follow(path, prefs)

            saved = app_config.load_settings(path)["audio_follow"]
            self.assertEqual(saved, prefs)
            self.assertTrue(saved["mute_shared_here"])
            self.assertFalse(saved["local_muted"])
            self.assertEqual(audio_product.output_mix(saved), (68, 75, True, PEER))
            speakers = audio_product.set_output_device(saved, "")
            self.assertEqual(audio_product.output_mix(speakers), (40, 55, True, PEER))
            self.assertTrue(speakers["peer_routes"][PEER]["muted"])

    def test_only_a_new_install_starts_on_follow_keyboard_and_mouse(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            fresh = app_config.load_settings(path)["audio_follow"]
            self.assertEqual((fresh["local_route"], fresh["local_route_origin"]), ("follow", "default"))
            self.assertEqual(app_config.load_settings(path)["audio_follow"], fresh)
            kept = audio_product.set_local_route(fresh, "local")
            app_config.set_audio_follow(path, kept)
            self.assertEqual(app_config.load_settings(path)["audio_follow"]["local_route_origin"], "chosen")
            for saved in (None, {"local_route": "local"}, {"hear_controlled": True}):
                with self.subTest(saved=saved):
                    settings = json.loads(path.read_text(encoding="utf-8"))
                    settings.pop("audio_follow")
                    path.write_text(json.dumps(settings | ({"audio_follow": saved} if saved else {})), encoding="utf-8")
                    after = app_config.load_settings(path)["audio_follow"]
                    self.assertEqual(after["local_route"], "local")
                    self.assertNotIn("local_route_origin", after)

    def test_defaults_do_not_authorise_capture_or_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, app_config.default_config())
            defaults = app_config.load_settings(path)['audio_follow']
            self.assertTrue(defaults['hear_controlled'])
            self.assertFalse(defaults['mic_enabled'])
            self.assertFalse(defaults['capture_consent'])
            migrated = app_config.set_audio_follow(path, dict(enabled=1, capture_consent='true', output=None))
            self.assertFalse(migrated['hear_controlled'])
            self.assertEqual(migrated['output'], '')

    def test_audio_does_not_enter_profiles_or_shared_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, app_config.default_config())
            row = copy.deepcopy(profiles.live_row(app_config.load_settings(path)))
            desk = profiles.desk_message(app_config.load_settings(path))
            app_config.set_audio_follow(path, PREFERENCES)
            self.assertEqual(profiles.live_row(app_config.load_settings(path)), row)
            self.assertEqual(profiles.desk_message(app_config.load_settings(path)), desk)
            config = app_config.load_config(path, unpaired_ok=True)
            self.assertNotIn("audio_follow", settings_sync.pc_values(config))


if __name__ == "__main__":
    unittest.main()
