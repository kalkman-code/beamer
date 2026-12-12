"""Synthetic Audio settings persistence regressions."""

import base64
import copy
from dataclasses import replace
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
