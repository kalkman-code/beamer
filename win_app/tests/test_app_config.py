import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import app_config
from core import desktop_shortcuts_wire, protocol, ways
from core.tests import responder_harness as h, waiting
from dataclasses import replace

from app_config import ConfigError, config_from_dict, config_to_dict, default_config


BASE = {"host": "192.0.2.3", "port": 51820, "auth_token": "shared-token"}


class InputModeConfigTests(unittest.TestCase):
    def test_sidebar_by_task_is_local_boolean_and_survives_reload(self):
        from core import settings_sync
        config = config_from_dict(BASE)
        self.assertIs(config.sidebar_by_task, False)
        config.sidebar_by_task = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, config)
            restored = app_config.load_config(path, unpaired_ok=True)
            self.assertIs(restored.sidebar_by_task, True)
            self.assertNotIn("sidebar_by_task", settings_sync.pc_values(restored))
        for invalid in (1, None, "yes"):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                config_from_dict(dict(BASE, sidebar_by_task=invalid))

    def test_centre_pointer_on_leave_is_local_boolean_and_survives_reload(self):
        from core import settings_sync
        config = config_from_dict(BASE)
        self.assertIs(config.centre_pointer_on_leave, False)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            for enabled in (True, False):
                config.centre_pointer_on_leave = enabled
                app_config.save_config(path, config)
                restored = app_config.load_config(path, unpaired_ok=True)
                self.assertIs(restored.centre_pointer_on_leave, enabled)
            self.assertNotIn("centre_pointer_on_leave", settings_sync.pc_values(config))
        for invalid in (1, None, "yes", "always"):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                config_from_dict(dict(BASE, centre_pointer_on_leave=invalid))

    def test_cursor_concealment_defaults_off_and_explicit_values_round_trip(self):
        config = config_from_dict(BASE)
        self.assertFalse(config.cursor_concealment)
        for enabled in (True, False):
            config.cursor_concealment = enabled
            self.assertEqual(config_from_dict(config_to_dict(config)).cursor_concealment, enabled)
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, 'cursor_concealment': 'yes'})

    def test_gallery_favourites_migrate_and_survive_a_real_settings_file(self):
        raw = dict(BASE, glow_style="rupture", shortcut_arrival_style="rangefinder",
                   design_browser={"crossing": {"favourites": ["weave", "beam"]}})
        config = config_from_dict(raw)
        self.assertEqual(config.style_favourites, {"crossing": ["thread", "beam"], "switch": []})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, config)
            restored = app_config.load_config(path, unpaired_ok=True)
        self.assertEqual(restored.style_favourites, config.style_favourites)
        self.assertEqual((restored.glow_style, restored.shortcut_arrival_style), ("rupture", "rangefinder"))

    def test_extended_resistance_round_trips_and_rejects_values_above_the_limit(self):
        for value in (120, 500, 2000):
            with self.subTest(value=value):
                config = config_from_dict({**BASE, "crossing_resistance_px": value,
                                           "own_screens_resistance_px": value})
                self.assertEqual(config_to_dict(config)["crossing_resistance_px"], value)
        for key in ("crossing_resistance_px", "own_screens_resistance_px", "mac_resistance_px"):
            with self.subTest(key=key), self.assertRaises(ConfigError):
                config_from_dict({**BASE, key: 2001})

    def test_shake_animation_defaults_saves_and_rejects_unknown_choices(self):
        default = config_from_dict(dict(BASE))
        self.assertEqual(default.shake_animation, "standard")
        for style in ("cloud-dust", "firefly-flick"):
            with self.subTest(style=style):
                config = config_from_dict({**BASE, "shake_animation": style})
                self.assertEqual(config_to_dict(config)["shake_animation"], style)
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "shake_animation": "sparkles"})

    def test_application_shortcuts_and_disabled_return_round_trip(self):
        overrides = {"quit": "ctrl+alt+q", "zoom_in": "", "page:features": "ctrl+shift+1"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            config = config_from_dict({**BASE, "application_shortcuts": overrides, "home_chord": ""})
            self.assertEqual(config.application_shortcuts, overrides)
            app_config.save_config(path, config)
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual(loaded.application_shortcuts, overrides)
            self.assertEqual(config_to_dict(loaded)["application_shortcuts"], overrides)
            self.assertEqual(loaded.home_chord, "")

    def test_application_shortcuts_reject_invalid_saved_shapes(self):
        for overrides in ([], {"quit": "q"}, {"unknown": "ctrl+k"}, {"quit": 3}):
            with self.subTest(overrides=overrides), self.assertRaises(ConfigError):
                config_from_dict({**BASE, "application_shortcuts": overrides})

    def test_duplicate_local_display_values_migrate_to_crossing_controls(self):
        config = config_from_dict({**BASE, "crossing_resistance_px": 120,
                                   "own_screens_resistance_px": 180,
                                   "hold_full_screen": False,
                                   "own_screens_hold_full_screen": True})
        self.assertEqual((config.crossing_resistance_px, config.own_screens_resistance_px), (180, 180))
        self.assertEqual((config.hold_full_screen, config.own_screens_hold_full_screen), (True, True))
        saved = config_to_dict(config)
        self.assertEqual((saved["crossing_resistance_px"], saved["own_screens_resistance_px"]), (180, 180))
        self.assertEqual((saved["hold_full_screen"], saved["own_screens_hold_full_screen"]), (True, True))

    def test_new_languages_save_in_a_key_older_readers_ignore(self):
        for language in ("es", "de", "fr", "pt_BR", "zh_Hans", "ru", "tr"):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "settings.json"
                config = config_from_dict({**BASE, "language": language})
                app_config.save_config(path, config)
                saved = app_config.load_settings(path)
                self.assertEqual(saved["language"], "auto")
                self.assertEqual(saved["language_1_6"], language)
                self.assertEqual(app_config.load_config(path, unpaired_ok=True).language, language)

    def test_legacy_mouse_only_migrates_without_overriding_explicit_input_mode(self):
        self.assertEqual(config_from_dict({**BASE, "mouse_only": True}).input_mode, "mouse")
        self.assertEqual(config_from_dict({**BASE, "mouse_only": False}).input_mode, "both")
        self.assertEqual(config_from_dict({**BASE, "mouse_only": True, "input_mode": "keyboard"}).input_mode, "keyboard")

    def test_headless_viewer_opt_in_is_local_default_off_and_round_trips(self):
        from core import settings_sync
        default = config_from_dict(dict(BASE))
        self.assertIs(default.headless_viewer_enabled, False)
        enabled = config_from_dict({**BASE, "headless_viewer_enabled": True})
        self.assertIs(config_to_dict(enabled)["headless_viewer_enabled"], True)
        self.assertNotIn("headless_viewer_enabled", settings_sync.pc_values(enabled))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, enabled)
            self.assertIs(app_config.load_config(path, unpaired_ok=True).headless_viewer_enabled, True)
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "headless_viewer_enabled": "yes"})

    def test_headless_viewer_session_is_exact_and_local(self):
        from core import settings_sync
        mode = {"width": 1920, "height": 1080, "visible": {"x": 0, "y": 0,
                "width": 1920, "height": 1080}, "scale": 1, "codec": "hevc",
                "profile": "main", "level": "5.1", "cadence": 60,
                "rate_bps": 20_000_000, "max_access_unit": 4 * 1024 * 1024,
                "colour": "bt709-sdr420-8"}
        session = {"role": "viewer", "peer_id": protocol.id_text(bytes.fromhex("00112233445566778899aabbccddeeff")),
                   "mode": mode, "source_display": "0", "side": "right",
                   "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}
        config = config_from_dict({**BASE, "headless_viewer_enabled": True,
                                   "headless_session": session})
        self.assertEqual(config_from_dict(config_to_dict(config)).headless_session, session)
        self.assertNotIn("headless_session", settings_sync.pc_values(config))
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "headless_session": {**session, "extra": True}})

    def test_display_assignments_round_trip_locally_without_session_confirmation(self):
        assignment = {"host_displays": {"0": {"x": 0, "y": 0, "w": 100, "h": 100}},
                      "assignments": {"1": {"peer": "guest", "target_display": "0", "peer_displays": {}}}}
        config = replace(default_config(), display_peers=assignment)
        self.assertEqual(config_from_dict(config_to_dict(config)).display_peers, assignment)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, config)
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual(loaded.display_peers, assignment)
            self.assertNotIn("confirmed", loaded.display_peers)

    def test_defaults_to_both_and_round_trips_locally(self):
        from core import profiles, settings_sync
        self.assertEqual(config_from_dict(dict(BASE)).input_mode, "both")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, default_config())
            row = profiles.live_row(app_config.load_settings(path))
            for mode in ("keyboard", "mouse", "both"):
                with self.subTest(mode=mode):
                    config = replace(default_config(), input_mode=mode)
                    app_config.save_config(path, config)
                    self.assertEqual(app_config.load_config(path, unpaired_ok=True).input_mode, mode)
                    self.assertEqual(app_config.load_settings(path)["input_mode"], mode)
                    self.assertNotIn("input_mode", settings_sync.pc_values(config))
                    self.assertEqual(profiles.live_row(app_config.load_settings(path)), row)

    def test_rejects_unknown_or_non_text_values(self):
        for mode in ("", "trackpad", "Keyboard", None, True, 1, [], {}):
            with self.subTest(mode=mode), self.assertRaises(ConfigError):
                config_from_dict({**BASE, "input_mode": mode})


class PeerAddressConfigTests(unittest.TestCase):
    def test_explicitly_saving_the_same_learnt_host_pins_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            config = config_from_dict({**BASE, "mac_host": "192.0.2.10"})
            app_config.save_config(path, config)
            settings = app_config.load_settings(path)
            settings["peers"][0]["host_pinned"] = False
            app_config.write_settings(path, settings)
            config = app_config.load_config(path)
            app_config.save_config(path, config)
            self.assertIs(app_config.load_settings(path)["peers"][0]["host_pinned"], False)
            app_config.save_config(path, config, pin_address=True)
            self.assertIs(app_config.load_settings(path)["peers"][0]["host_pinned"], True)

    def test_editing_a_learnt_host_pins_it_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            config = config_from_dict({**BASE, "mac_host": "192.0.2.10"})
            app_config.save_config(path, config)
            settings = app_config.load_settings(path)
            settings["peers"][0]["host_pinned"] = False
            app_config.write_settings(path, settings)
            self.assertIs(app_config.load_settings(path)["peers"][0]["host_pinned"], False)
            config = app_config.load_config(path)
            app_config.save_config(path, replace(config, mac_host="198.51.100.10"))
            peer = app_config.load_settings(path)["peers"][0]
            self.assertEqual(peer["host"], "198.51.100.10")
            self.assertIs(peer["host_pinned"], True)


class EdgeGlowConfigTests(unittest.TestCase):
    def test_defaults_on_and_round_trips(self):
        self.assertTrue(config_from_dict(dict(BASE)).edge_glow)
        config = config_from_dict({**BASE, "edge_glow": False})
        self.assertFalse(config.edge_glow)
        self.assertIs(config_to_dict(config)["edge_glow"], False)

    def test_rejects_a_non_boolean(self):
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "edge_glow": "yes"})


class PhoneZoneConfigTests(unittest.TestCase):
    def test_defaults_disabled_and_local_placement_round_trips(self):
        default = config_from_dict(dict(BASE))
        self.assertEqual(default.phone_zone,
                         {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"})
        config = config_from_dict({**BASE, "phone_zone": {
            "enabled": True, "screen_id": "qt:stable-hash", "position": "bottom_left", "size": "large"
        }})
        self.assertEqual(config_to_dict(config)["phone_zone"], config.phone_zone)


class MobileShortcutsConfigTests(unittest.TestCase):
    def test_default_and_round_trip(self):
        self.assertEqual(default_config().mobile_shortcuts, {"revision": 0, "shortcuts": []})
        item = desktop_shortcuts_wire.new_shortcut("Copy", "copy", {"key": "c", "modifiers": ["primary"]})
        doc = {"revision": 4, "shortcuts": [item]}
        config = config_from_dict({**BASE, "mobile_shortcuts": doc})
        self.assertEqual(config_to_dict(config)["mobile_shortcuts"], doc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-shortcuts.json"
            app_config.save_config(path, config)
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).mobile_shortcuts, doc)

    def test_repairs_bad_documents_and_drops_invalid_or_duplicate_items(self):
        item = desktop_shortcuts_wire.new_shortcut("Copy", "copy", {"key": "c", "modifiers": []})
        config = config_from_dict({**BASE, "mobile_shortcuts": {
            "revision": True, "shortcuts": [None, item, item, {**item, "name": ""}]}})
        self.assertEqual(config.mobile_shortcuts, {"revision": 1, "shortcuts": [item]})
        for bad in (None, [], "bad", {"revision": -1, "shortcuts": "bad"}):
            with self.subTest(bad=bad):
                self.assertEqual(config_from_dict({**BASE, "mobile_shortcuts": bad}).mobile_shortcuts,
                                 {"revision": 0, "shortcuts": []})
        direct = replace(default_config(), mobile_shortcuts=None)
        app_config.validate_config(direct)
        self.assertEqual(direct.mobile_shortcuts, {"revision": 0, "shortcuts": []})

    def test_setter_saves_revisions_and_preserves_other_settings(self):
        item = desktop_shortcuts_wire.new_shortcut("Copy", "copy", {"key": "c", "modifiers": ["primary"]})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-shortcuts.json"
            app_config.save_config(path, replace(default_config(), hide_addresses=True))
            first = app_config.set_mobile_shortcuts(path, [item])
            self.assertEqual(first, {"revision": 1, "shortcuts": [item]})
            self.assertEqual(app_config.set_mobile_shortcuts(path, [item]), first)
            first["shortcuts"].clear()
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).mobile_shortcuts["shortcuts"], [item])
            self.assertTrue(app_config.load_config(path, unpaired_ok=True).hide_addresses)
            self.assertEqual(app_config.set_mobile_shortcuts(path, []), {"revision": 2, "shortcuts": []})

    def test_bad_save_raises_config_error_without_overwriting(self):
        item = desktop_shortcuts_wire.new_shortcut("Copy", "copy", {"key": "c", "modifiers": []})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic-shortcuts.json"
            previous = app_config.set_mobile_shortcuts(path, [item])
            for items in ([{**item, "name": ""}], [item, item]):
                with self.subTest(items=items), self.assertRaises(ConfigError):
                    app_config.set_mobile_shortcuts(path, items)
                self.assertEqual(app_config.load_config(path, unpaired_ok=True).mobile_shortcuts, previous)


class HomeShortcutConfigTests(unittest.TestCase):
    def test_off_by_default_since_turning_it_on_asks_the_desktop_and_round_trips(self):
        self.assertFalse(config_from_dict(dict(BASE)).home_shortcut)
        config = config_from_dict({**BASE, "home_shortcut": True})
        self.assertTrue(config.home_shortcut)
        self.assertIs(config_to_dict(config)["home_shortcut"], True)

    def test_rejects_a_non_boolean(self):
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "home_shortcut": "yes"})


class BeamCaptureConfigTests(unittest.TestCase):
    def test_local_capture_defaults_off_and_trigger_round_trips(self):
        config = config_from_dict(dict(BASE))
        self.assertFalse(config.beam_capture_enabled)
        self.assertEqual(config.beam_trigger, "button:back")
        self.assertTrue(config.beam_show_feedback)
        enabled = config_from_dict({**BASE, "beam_capture_enabled": True, "beam_trigger": "key:f13"})
        self.assertTrue(enabled.beam_capture_enabled)
        self.assertEqual(config_to_dict(enabled)["beam_trigger"], "key:f13")
        self.assertIs(config_to_dict(enabled)["beam_show_feedback"], True)
        muted = config_from_dict({**BASE, "beam_show_feedback": False})
        self.assertIs(config_to_dict(muted)["beam_show_feedback"], False)

    def test_invalid_trigger_and_non_boolean_enabled_value_are_rejected(self):
        for raw in ({"beam_trigger": "button:right"}, {"beam_capture_enabled": "yes"},
                    {"beam_show_feedback": "yes"}):
            with self.subTest(raw=raw), self.assertRaises(ConfigError):
                config_from_dict({**BASE, **raw})


class OverlappingZonesTests(unittest.TestCase):
    def _legacy_contacts(self):
        own, a, b = (protocol.id_text(peer) for peer in (h.HERE, h.B, h.C))
        settings = app_config.migrate(None, machine_id=own)
        settings["peers"] = [h.entry(h.B, "Studio", side="right"), h.entry(h.C, "Laptop", side="right")]
        settings["zones"] = [{"peer": a, "kind": "edge"}, {"peer": b, "kind": "edge"}]
        settings["layout"] = {own: dict(x=0, y=0, w=100, h=100),
                              a: dict(x=100, y=0, w=100, h=50),
                              b: dict(x=100, y=50, w=100, h=50)}
        return settings

    def test_overlapping_legacy_choices_load_as_intent_and_contact_zones(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            app_config.write_settings(path, self._legacy_contacts())
            saved = app_config.load_settings(path)
        self.assertTrue(all(peer["ways"]["edge"] for peer in saved["peers"]))
        self.assertIsNone(ways._clashing(saved))
        self.assertEqual({zone["peer"] for zone in saved["zones"]},
                         {protocol.id_text(h.B), protocol.id_text(h.C)})

    def test_inactive_peer_zones_do_not_refuse_the_settings_file(self):
        for inactive in ({"in_use": False}, {"left_out": True}):
            with self.subTest(inactive=inactive):
                settings = self._legacy_contacts()
                settings["peers"][0].update(inactive)
                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / "settings.json"
                    app_config.write_settings(path, settings)
                    saved = app_config.load_settings(path)
                self.assertTrue(saved["peers"][0]["ways"]["edge"])
                self.assertFalse(any(zone["peer"] == protocol.id_text(h.B) for zone in saved["zones"]))
                self.assertIsNone(ways._clashing(saved))

    def test_showing_where_the_pointer_lands_is_on_for_an_old_config_and_round_trips_off(self):
        self.assertTrue(config_from_dict(dict(BASE)).shortcut_arrival)
        config = config_from_dict({**BASE, "shortcut_arrival": False})
        self.assertIs(config_to_dict(config)["shortcut_arrival"], False)
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "shortcut_arrival": "yes"})

    def test_what_a_switch_plays_defaults_to_the_crossing_and_round_trips(self):
        self.assertEqual(config_from_dict(dict(BASE)).shortcut_arrival_style, "match")
        config = config_from_dict({**BASE, "shortcut_arrival_style": "discharge"})
        self.assertEqual(config_to_dict(config)["shortcut_arrival_style"], "discharge")
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "shortcut_arrival_style": "sparkle"})

    def test_style_and_colour_default_to_the_original_look_and_round_trip(self):
        config = config_from_dict(dict(BASE))
        self.assertEqual((config.glow_style, config.glow_colour), ("glow", "colourful"))
        existing = config_from_dict({**BASE, "glow_colour": "signal"})
        self.assertEqual(existing.glow_colour, "signal")
        config = config_from_dict({**BASE, "glow_style": "beam", "glow_colour": "sunset"})
        saved = config_to_dict(config)
        self.assertEqual((saved["glow_style"], saved["glow_colour"]), ("beam", "sunset"))

    def test_surprise_me_settings_default_off_and_round_trip(self):
        from core import effects
        config = config_from_dict(dict(BASE))
        self.assertIs(config.surprise_style, False)
        enabled = config_from_dict({**BASE, "surprise_style": True, "surprise_style_pool": "selected",
                                    "surprise_styles": ["beam", effects.EFFECT_IDS[0]], "surprise_colour": True,
                                    "surprise_size": True, "surprise_length": True})
        saved = config_to_dict(enabled)
        loaded = config_from_dict(saved)
        self.assertEqual(loaded.surprise_styles, ["beam", effects.EFFECT_IDS[0]])
        self.assertIs(loaded.surprise_length, True)
        for field, value in (("surprise_style", "yes"), ("surprise_style_pool", "random"),
                             ("surprise_styles", ["unknown"]), ("surprise_colour", 1)):
            with self.subTest(field=field), self.assertRaises(ConfigError):
                config_from_dict({**BASE, field: value})

    def test_a_file_from_before_per_crossing_designs_keeps_its_one_design_as_the_default(self):
        old = config_from_dict({**BASE, "glow_style": "beam", "glow_colour": "sunset"})
        self.assertEqual(old.crossing_designs, {})
        self.assertEqual((old.glow_style, old.glow_colour), ("beam", "sunset"))
        self.assertEqual(config_from_dict(config_to_dict(old)).crossing_designs, {})

    def test_per_crossing_designs_round_trip_and_invalid_ones_are_refused(self):
        designs = {"AAAAAAAAAAAAAAAAAAAAAA:edge:right": {"glow_style": "beam"}}
        loaded = config_from_dict(config_to_dict(config_from_dict({**BASE, "crossing_designs": designs})))
        self.assertEqual(loaded.crossing_designs, designs)
        with self.assertRaises(ConfigError):
            app_config.validate_config(replace(loaded, crossing_designs={"x:y": {"glow_style": "nope"}}))

    def test_colour_choices_are_the_shared_palettes_then_the_effect_packs(self):
        from core import effects
        import tokens

        self.assertEqual(app_config.GLOW_COLOURS, tuple(tokens.PALETTES) + effects.PACK_IDS)

    def test_all_original_saved_colours_keep_their_id_and_stops(self):
        from pathlib import Path
        import json
        fixture = Path(__file__).resolve().parents[2] / 'core/tests/colour_packs_rc3.json'
        for value, stops in json.loads(fixture.read_text()).items():
            with self.subTest(value=value):
                saved = config_to_dict(config_from_dict({**BASE, 'glow_colour': value}))
                loaded = config_from_dict(saved)
                self.assertEqual(loaded.glow_colour, value)
                self.assertEqual(app_config.palette_colours(loaded.glow_colour), tuple(stops))

    def test_every_crossing_effect_and_pack_is_accepted_and_round_trips(self):
        from core import colour_catalogue, effects

        for style in effects.EFFECT_IDS:
            with self.subTest(style=style):
                saved = config_to_dict(config_from_dict({**BASE, "glow_style": style}))
                self.assertEqual(config_from_dict(saved).glow_style, style)
        for colour in effects.PACK_IDS:
            with self.subTest(colour=colour):
                saved = config_to_dict(config_from_dict({**BASE, "glow_colour": colour}))
                restored = config_from_dict(saved).glow_colour
                self.assertEqual(restored, colour_catalogue.migrate(colour))
                self.assertEqual(colour_catalogue.palette(restored), colour_catalogue.palette(colour))

    def test_any_colour_goes_with_any_style(self):
        config = config_from_dict({**BASE, "glow_style": "glow", "glow_colour": "ember"})
        self.assertEqual((config.glow_style, config.glow_colour), ("glow", "ember"))
        config = config_from_dict({**BASE, "glow_style": "discharge", "glow_colour": "sunset"})
        self.assertEqual((config.glow_style, config.glow_colour), ("discharge", "sunset"))
        config = config_from_dict({**BASE, "glow_style": "aperture", "glow_colour": "marbled"})
        self.assertEqual((config.glow_style, config.glow_colour), ("aperture", "marbled"))

    def test_a_colour_resolves_to_todays_palette_else_its_pack(self):
        from core import effects
        import tokens

        self.assertEqual(app_config.palette_colours("sunset"), tuple(tokens.PALETTES["sunset"]))
        self.assertEqual(app_config.palette_colours("forge"), tuple(effects.pack("forge")[1]))
        self.assertEqual(app_config.palette_colours("tartan"), tuple(tokens.PALETTES["signal"]))

    def test_custom_colours_validate_round_trip_and_resolve_to_their_stops(self):
        from core import custom_colours

        for value, stops in (("custom:0:#336699", ["#336699"]),
                             ("custom:135:#ff0000,#00ff00,#0000ff", ["#ff0000", "#00ff00", "#0000ff"])):
            with self.subTest(value=value):
                loaded = config_from_dict({**BASE, "glow_colour": value})
                self.assertEqual(config_to_dict(loaded)["glow_colour"], value)
                self.assertEqual(list(app_config.palette_colours(loaded.glow_colour)), stops)
                self.assertEqual(app_config.palette_colours(loaded.glow_colour).angle,
                                 custom_colours.parse(value)["angle"])

    def test_the_length_defaults_to_normal_and_round_trips(self):
        self.assertEqual(config_from_dict(dict(BASE)).effect_length, "normal")
        config = config_from_dict({**BASE, "effect_length": "long"})
        self.assertEqual(config_to_dict(config)["effect_length"], "long")
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "effect_length": "forever"})

    def test_effect_size_defaults_to_medium_and_round_trips(self):
        self.assertEqual(config_from_dict(dict(BASE)).effect_size, "medium")
        config = config_from_dict({**BASE, "effect_size": "large"})
        self.assertEqual(config_to_dict(config)["effect_size"], "large")
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "effect_size": "huge"})

    def test_frame_rate_defaults_to_display_and_round_trips(self):
        self.assertEqual(config_from_dict(dict(BASE)).frame_rate, "display")
        config = config_from_dict({**BASE, "frame_rate": "quarter"})
        self.assertEqual(config_to_dict(config)["frame_rate"], "quarter")
        with self.assertRaises(ConfigError):
            config_from_dict({**BASE, "frame_rate": "eighth"})

    def test_a_saved_warp_choice_reads_as_its_stand_in(self):
        # Warp is offered nowhere for now; a PC that chose it keeps working.
        config = config_from_dict({**BASE, "glow_style": "light_slit", "glow_colour": "neon",
                                   "shortcut_arrival_style": "wormhole"})
        self.assertEqual((config.glow_style, config.glow_colour, config.shortcut_arrival_style),
                         ("beam", "colourful", "match"))
        self.assertEqual(config_from_dict({**BASE, "glow_style": "wormhole"}).glow_style, "glow")
        # Ink likewise.
        config = config_from_dict({**BASE, "glow_style": "capillary", "glow_colour": "matcha",
                                   "shortcut_arrival_style": "sumi_bloom"})
        self.assertEqual((config.glow_style, config.glow_colour, config.shortcut_arrival_style),
                         ("glow", "colourful", "match"))

    def test_rejects_an_unknown_style_or_colour(self):
        for key, value in (("glow_style", "sparkle"), ("glow_colour", "tartan")):
            with self.subTest(key=key), self.assertRaises(ConfigError) as caught:
                config_from_dict({**BASE, key: value})
            self.assertIn(key, str(caught.exception))


class AppearanceConfigTests(unittest.TestCase):
    def test_defaults_to_system(self):
        self.assertEqual(config_from_dict(dict(BASE)).appearance, "system")

    def test_round_trips_light_and_dark(self):
        for choice in ("light", "dark"):
            config = config_from_dict({**BASE, "appearance": choice})
            self.assertEqual(config_to_dict(config)["appearance"], choice)

    def test_a_bad_value_falls_back_to_system_instead_of_erroring(self):
        self.assertEqual(config_from_dict({**BASE, "appearance": "sepia"}).appearance, "system")



class HandEditedListsTests(unittest.TestCase):
    def test_an_unhashable_entry_is_a_config_error_not_a_crash(self):
        base = {"host": "192.0.2.10", "port": 24820, "auth_token": "synthetic-token-for-tests"}
        for bad in ([["middle"]], [{}]):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                config_from_dict(dict(base, crossing_edge_parts=bad))
        with self.assertRaises(ConfigError):
            config_from_dict(dict(base, crossing_methods=[["edge"]]))



class HideAddressesTests(unittest.TestCase):
    def test_off_by_default_round_trips_and_refuses_a_non_bool(self):
        base = {"host": "192.0.2.10", "port": 24820, "auth_token": "synthetic-token-for-tests"}
        self.assertFalse(config_from_dict(base).hide_addresses)
        config = config_from_dict(dict(base, hide_addresses=True))
        self.assertTrue(config_to_dict(config)["hide_addresses"])
        with self.assertRaises(ConfigError):
            config_from_dict(dict(base, hide_addresses="yes"))


if __name__ == "__main__":
    unittest.main()


class LegacyTriggerTests(unittest.TestCase):
    def test_right_alt_is_a_choice_and_is_kept(self):
        # "alt_r" was once rewritten to "cmd_r" as a dead default, but it is a live entry in
        # TRIGGER_KEYS that the window offers, so a person who picked it lost it on every load.
        config = config_from_dict(
            {"host": "192.0.2.3", "port": 51820, "auth_token": "t", "trigger_key": "alt_r"}
        )
        self.assertEqual(config.trigger_key, "alt_r")

    def test_a_fresh_install_has_no_address_and_still_saves(self):
        config = default_config()
        self.assertEqual(config.host, "")
        config_to_dict(replace(config, auth_token="t"))

    def test_a_key_someone_chose_is_left_alone(self):
        config = config_from_dict(
            {"host": "192.0.2.3", "port": 51820, "auth_token": "t", "trigger_key": "shift_r"}
        )
        self.assertEqual(config.trigger_key, "shift_r")


class LegacyPortTests(unittest.TestCase):
    def test_the_old_default_port_is_moved_out_of_the_ephemeral_range(self):
        config = config_from_dict(
            {"host": "192.0.2.3", "port": protocol.LEGACY_DEFAULT_PORT, "auth_token": "t"}
        )
        self.assertEqual(config.port, protocol.DEFAULT_PORT)
        self.assertLess(protocol.DEFAULT_PORT, 49152)
        self.assertLess(protocol.PAIRING_PORT, 49152)

    def test_a_port_someone_chose_is_left_alone(self):
        config = config_from_dict({"host": "192.0.2.3", "port": 9000, "auth_token": "t"})
        self.assertEqual(config.port, 9000)

    def test_a_new_config_starts_on_the_new_port(self):
        self.assertEqual(default_config().port, protocol.DEFAULT_PORT)

    def test_migrating_a_config_on_the_old_port_writes_the_move_down(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "config.json").write_text(
                json.dumps(
                    {"host": "192.0.2.3", "port": protocol.LEGACY_DEFAULT_PORT, "auth_token": "t"}
                ),
                encoding="utf-8",
            )
            path = Path(directory) / "settings.json"
            self.assertEqual(app_config.load_config(path).port, protocol.DEFAULT_PORT)
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["port"], protocol.DEFAULT_PORT)


class ReadFallbackPeerBookTests(unittest.TestCase):
    """A read that fails (a scanner holding settings.json) gives the link's read-only calls the last
    good copy, but never a copy that a save could write back over what the window has since changed."""

    def setUp(self):
        self.disk = {"peers": [{"id": "a", "token": "t", "paired_with": []}], "zones": [{"peer": "a"}]}
        self.broken = False
        self.saved = []

        def load():
            if self.broken:
                raise OSError("locked by a scanner")
            return json.loads(json.dumps(self.disk))

        self.book = app_config.ReadFallbackPeerBook(load, self.saved.append)

    def test_the_read_only_calls_use_the_last_good_copy_when_a_read_fails(self):
        self.book.peers()
        self.broken = True
        self.assertEqual([peer["id"] for peer in self.book.peers()], ["a"])
        self.assertEqual(self.book.zones(), [{"peer": "a"}])

    def test_read_hands_out_copies_the_caller_may_change(self):
        self.book.read()
        first = self.book.read()
        first[0]["token"] = "changed"
        first[0]["paired_with"].append("x")
        again = self.book.read()
        self.assertEqual(again[0]["token"], "t")
        self.assertEqual(again[0]["paired_with"], [])

    def test_read_uses_the_last_good_copy_when_a_read_fails(self):
        self.book.read()
        self.broken = True
        self.assertEqual([peer["id"] for peer in self.book.read()], ["a"])

    def test_with_no_good_copy_yet_a_failed_read_raises(self):
        self.broken = True
        with self.assertRaises(OSError):
            self.book.peers()

    def test_authority_failure_revokes_the_last_good_full_snapshot(self):
        self.assertTrue(self.book.group_input_allowed("a"))
        def failed_authority():
            raise app_config.SettingsFileError("Node checkpoint needs recovery")
        self.book._read_settings = failed_authority
        app_config.settings_changed()
        with self.assertRaises(app_config.SettingsFileError):
            self.book.group_input_allowed("a")
        self.assertFalse(self.book.group_input_allowed("a"))
        self.assertFalse(self.book.group_payload_allowed("a", {"type": "mouse_move"}))
        self.book._read_settings = lambda: self.disk
        app_config.settings_changed()
        self.assertTrue(self.book.group_input_allowed("a"))

    def test_a_save_after_a_failed_read_raises_rather_than_write_the_stale_copy(self):
        self.book.peers()
        self.disk["peers"][0]["send"] = False
        self.broken = True
        with self.assertRaises(OSError):
            self.book.store_paired("a", ["b"])
        with self.assertRaises(OSError):
            self.book.admit(b"\x00" * 32, b"\x01" * 16, b"\x02" * 16, {})
        self.assertEqual(self.saved, [])

    def test_a_link_reading_under_its_own_lock_cannot_deadlock_the_window(self):
        """A link can deadlock during startup if _announce holds the settings lock while asking the
        responder for links, and the responder holds its own lock while reading the book."""
        import threading
        settings_lock, responder_lock = threading.RLock(), threading.RLock()
        self.book = app_config.ReadFallbackPeerBook(lambda: json.loads(json.dumps(self.disk)),
                                                    self.saved.append, settings_lock)
        self.book.peers()
        window_holds, responder_holds, window_got_links = threading.Event(), threading.Event(), threading.Event()
        link_read = []

        def window():
            with settings_lock:
                window_holds.set()
                waiting.happened(responder_holds)
                if responder_lock.acquire(timeout=waiting.HANG_SECONDS):
                    window_got_links.set()
                    responder_lock.release()

        def responder():
            with responder_lock:
                responder_holds.set()
                link_read.append(self.book.find(b"\x00" * 32))
                link_read.append([peer["id"] for peer in self.book.read()])

        threads = [threading.Thread(target=window, daemon=True)]
        threads[0].start()
        waiting.happened(window_holds)
        threads.append(threading.Thread(target=responder, daemon=True))
        threads[1].start()
        for thread in threads:
            waiting.ended(thread)
        self.assertTrue(window_got_links.is_set(), "the window waited on the responder's lock")
        self.assertEqual(link_read, [None, ["a"]])

    def test_both_paths_at_once_keep_one_lock_order_and_the_link_never_waits(self):
        """The window holds the settings lock and waits for the responder's; the responder holds its
        own and reads the book. Neither waits on the other, and the link's read does not stall."""
        import threading
        settings_lock, responder_lock = threading.RLock(), threading.RLock()
        waits = []

        class Recorded:
            def acquire(self, blocking=True, timeout=-1):
                waits.append((threading.current_thread().name, timeout))
                return settings_lock.acquire(blocking, timeout)

            def release(self):
                settings_lock.release()

            __enter__ = acquire

            def __exit__(self, *_exc):
                self.release()
        self.book = app_config.ReadFallbackPeerBook(lambda: json.loads(json.dumps(self.disk)),
                                                    self.saved.append, Recorded())
        self.book.outer_lock = responder_lock
        self.book.peers()
        window_holds, responder_holds = threading.Event(), threading.Event()
        window_done, responder_done, link_read = threading.Event(), threading.Event(), []

        def window():
            with settings_lock:
                window_holds.set()
                waiting.happened(responder_holds)
                with responder_lock:
                    window_done.set()

        def responder():
            waiting.happened(window_holds)
            with responder_lock:
                responder_holds.set()
                link_read.append([peer["id"] for peer in self.book.peers()])
                app_config.settings_changed()
                link_read.append([peer["id"] for peer in self.book.read()])
            responder_done.set()

        threads = [threading.Thread(target=window, daemon=True), threading.Thread(target=responder, name="responder", daemon=True)]
        for thread in threads:
            thread.start()
        for thread in threads:
            waiting.ended(thread)
        self.assertTrue(window_done.is_set() and responder_done.is_set(), "a thread was left waiting")
        self.assertEqual(link_read, [["a"], ["a"]])
        self.assertEqual({timeout for name, timeout in waits if name == "responder"}, {0},
                         "the link waited on the settings lock")

    def test_a_read_with_no_good_copy_raises_rather_than_wait_on_a_held_lock(self):
        import threading
        settings_lock, held, done = threading.RLock(), threading.Event(), threading.Event()
        self.book = app_config.ReadFallbackPeerBook(lambda: json.loads(json.dumps(self.disk)),
                                                    self.saved.append, settings_lock)

        def window():
            with settings_lock:
                held.set()
                done.wait()

        threading.Thread(target=window, daemon=True).start()
        waiting.happened(held)
        try:
            with self.assertRaises(TimeoutError):
                self.book.peers()
        finally:
            done.set()

    def counted_book(self, lock=None):
        self.reads = 0

        def load():
            self.reads += 1
            return json.loads(json.dumps(self.disk))

        self.book = app_config.ReadFallbackPeerBook(load, self.saved.append, lock)
        return self.book

    def test_many_input_events_cost_one_disk_read(self):
        """Per input event the sender asks the book twice; each ask parsed settings.json (1.1 to
        1.8 ms per parse)."""
        book = self.counted_book()
        for _ in range(500):
            self.assertTrue(book.group_input_allowed("a"))
            book.group_payload_allowed("a", {"type": "mouse_move"}, outgoing=True)
        self.assertEqual(self.reads, 1)

    def test_a_write_and_the_directory_watcher_make_the_next_read_fresh(self):
        book = self.counted_book()
        book.read()
        app_config.settings_changed()
        self.disk["peers"][0]["id"] = "b"
        self.assertEqual([peer["id"] for peer in book.read()], ["b"])
        self.assertEqual(self.reads, 2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            settings = app_config.load_settings(path)
            book.read()
            before = self.reads
            app_config.write_settings(path, settings)
            self.disk["peers"][0]["id"] = "c"
            self.assertEqual([peer["id"] for peer in book.read()], ["c"])
            self.assertEqual(self.reads, before + 1)

    def test_a_snapshot_thread_never_takes_the_settings_lock_or_the_disk(self):
        """The low-level hook thread: Windows removes a hook that stalls, so it gets the last good
        snapshot when the cache is cold, whoever holds the lock."""
        import threading

        class Counting:
            taken = 0

            def __init__(self):
                self.inner = threading.RLock()

            def acquire(self, *args, **kwargs):
                type(self).taken += 1
                return self.inner.acquire(*args, **kwargs)

            def release(self):
                self.inner.release()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *exc):
                self.release()

        lock = Counting()
        book = self.counted_book(lock)
        book.read()
        app_config.settings_changed()
        held, done, result = threading.Event(), threading.Event(), []
        reads, taken = self.reads, Counting.taken

        def window():
            with lock.inner:
                held.set()
                done.wait()

        def hook():
            from core import receiver
            receiver.snapshot_only_thread()
            result.append(book.group_input_allowed("a"))

        threading.Thread(target=window, daemon=True).start()
        waiting.happened(held)
        thread = threading.Thread(target=hook, daemon=True)
        thread.start()
        try:
            waiting.ended(thread)
        finally:
            done.set()
        self.assertEqual(result, [True], "the hook thread waited")
        self.assertEqual((self.reads, Counting.taken), (reads, taken))

    def test_a_removed_machine_does_not_come_back_through_a_pairing_message(self):
        self.book.peers()
        self.disk["peers"] = []
        self.broken = True
        with self.assertRaises(OSError):
            self.book.store_paired("a", ["b"])
        self.assertEqual(self.saved, [])
