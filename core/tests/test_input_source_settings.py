"""Exercise the real config and persistence methods without loading a desktop GUI."""

import base64
import binascii
import copy
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import colour_catalogue, crossing_designs, crossing_gate, custom_colours, effects, effect_gallery, ignored, i18n, media_key_policy, protocol, settings_sync
from core.tests.app_methods import load_methods
from core.tests.test_mobile_pairing_config import (
    MAC, MAC_CROSSING, WIN, mac_config, machine_id, namespace, peer, selected_nodes, settings,
)


SOURCE_DEFAULTS = dict(independent_sources=False, keyboard_source="", pointer_source="")
SOURCE_CHOICE = dict(independent_sources=True, keyboard_source=machine_id(4), pointer_source="local")


def config_adapters():
    common = {**namespace(), "colour_catalogue": colour_catalogue, "crossing_gate": crossing_gate,
              "effects": effects, "custom_colours": custom_colours,
              "crossing_designs": crossing_designs, "effect_gallery": effect_gallery,
              "ignored": ignored, "media_key_policy": media_key_policy,
              "settings_sync": settings_sync, "i18n": i18n, "sys": sys,
              "LANGUAGES": i18n.LANGUAGES,
              "tokens": SimpleNamespace(APPEARANCES=("system", "light", "dark"),
                                        PALETTES={"colourful": ()})}
    mac = selected_nodes("mac_app/config.py", (
        "DEFAULT_KEY_MAP", "LEGACY_POSITIONAL_KEY_MAP", "APPEARANCES", "KEY_MAP_STYLES",
        "ConfigError", "Config", "_stamp", "_same_stamps", "parse_config"),
        {**common, "DEFAULT_CROSSING": MAC_CROSSING["DEFAULT_CROSSING"]})
    win = selected_nodes("win_app/app_config.py", (
        "ConfigError", "Config", "GLOW_STYLES", "GLOW_COLOURS", "EDGES", "CORNERS", "METHODS",
        "TRIGGER_STYLES", "MODIFIER_STYLES", "_stamp", "migrated_port", "validate_config",
        "config_from_dict", "config_to_dict", "_b64", "_unb64", "is_machine_id"),
        {**common, "base64": base64, "binascii": binascii,
         "TRIGGER_KEYS": {"cmd_r": "Right Control"}, "validate_trigger": lambda _trigger: None})
    return mac, win


MAC_CONFIG, WIN_CONFIG = config_adapters()


class InputSourceSettings(unittest.TestCase):
    def test_mac_config_validates_shortcut_colour_without_design_module(self):
        for value, expected in (("ocean", "ocean"), ("match", "match"),
                                ("invalid", "match"), (None, "match"), ([], "match")):
            with self.subTest(value=value), patch.dict(sys.modules, {"design_page_model": None}):
                cfg = MAC_CONFIG["parse_config"](dict(
                    host="", port=24800, auth_token="", crossing={"shortcut_colour": value}))
                self.assertEqual(cfg.crossing["shortcut_colour"], expected)

    def test_pause_chord_is_unset_by_default_and_survives_config_round_trip(self):
        raw = dict(host="", port=24800, auth_token="")
        self.assertEqual(MAC_CONFIG["parse_config"](raw).crossing["pause_chord"], "")
        self.assertEqual(WIN_CONFIG["config_from_dict"](raw).pause_chord, "")
        for chord in ("ctrl+alt+p", ""):
            win = WIN_CONFIG["config_from_dict"]({**raw, "pause_chord": chord})
            stored = WIN_CONFIG["config_to_dict"](win)
            self.assertEqual(WIN_CONFIG["config_from_dict"](stored).pause_chord, chord)
            mac = MAC_CONFIG["parse_config"]({**raw, "crossing": {"pause_chord": chord}})
            self.assertEqual(mac.crossing["pause_chord"], chord)

    def test_legacy_media_routes_migrate_only_their_selected_directions(self):
        target = machine_id(4)
        cases = (({}, {}, "local"), ({"f1": target}, {}, "local"),
                 ({}, {"volume_up": []}, "local"),
                 ({"volume_up": target}, {"volume_up": []}, "send"),
                 ({"volume_up": target}, {}, "send"),
                 ({}, {"media_play_pause": [target]}, "receive"),
                 ({"volume_up": target}, {"media_play_pause": [target]}, "follow"))
        for routes, sources, expected in cases:
            raw = dict(host="", port=24800, auth_token="", key_routes=routes, key_route_sources=sources)
            with self.subTest(routes=routes, sources=sources):
                mac = MAC_CONFIG["parse_config"](raw)
                win = WIN_CONFIG["config_from_dict"](raw)
                self.assertEqual(mac.crossing["media_policy"], expected)
                self.assertEqual(win.media_policy, expected)

    def test_explicit_media_policy_and_custom_home_chord_survive_legacy_routes(self):
        for policy in ("local", "follow", "send", "receive"):
            raw = dict(host="", port=24800, auth_token="", key_routes={"volume_up": machine_id(4)},
                       media_policy=policy, home_chord="shift+cmd+f11",
                       crossing=dict(media_policy=policy, home_chord="shift+cmd+f11"))
            mac = MAC_CONFIG["parse_config"](raw)
            win = WIN_CONFIG["config_from_dict"](raw)
            self.assertEqual((mac.crossing["media_policy"], mac.crossing["home_chord"]),
                             (policy, "shift+cmd+f11"))
            self.assertEqual((win.media_policy, win.home_chord), (policy, "shift+cmd+f11"))

    def test_mac_settings_completion_migrates_before_filling_crossing_defaults(self):
        from core import audio_product, beam_source, pinned_portal
        dock = selected_nodes("mac_app/dock_visibility.py", (
            "DEFAULT_SHOW_IN_DOCK", "DEFAULT_SHOW_IN_TRAY", "complete_settings"), {})
        values = {**namespace(), "media_key_policy": media_key_policy, "audio_product": audio_product,
                  "beam_source": beam_source, "pinned_portal": pinned_portal,
                  "dock_visibility": SimpleNamespace(**dock), "SettingsError": ValueError,
                  "config_module": SimpleNamespace(DEFAULT_CROSSING=MAC_CROSSING["DEFAULT_CROSSING"]),
                  "FILE_DEFAULTS": {}, "CLIPBOARD_DEFAULTS": {}, "PHONE_ZONE_DEFAULTS": {},
                  "_normalise_phone_zone": lambda value: value, "MAX_PEERS": 32,
                  "PEER_DEFAULTS": MAC["PEER_DEFAULTS"], "MOVED_CROSSING": MAC["MOVED_CROSSING"],
                  "is_machine_id": WIN_CONFIG["is_machine_id"]}
        cls = load_methods("mac_app/settings_store.py", "SettingsStore", ["_complete"], values)
        store = cls()
        store._check = lambda _settings: None
        store._ensure_zones = lambda _settings: None
        base = settings([])
        base.update(layout={machine_id(1): dict(x=0, y=0, w=160, h=100)}, layout_set_at=0, layout_by="")
        store._fresh = lambda: base
        for saved_policy, expected in ((None, "send"), ("local", "local")):
            raw = copy.deepcopy(base)
            raw["crossing"].pop("media_policy")
            if saved_policy is not None:
                raw["crossing"]["media_policy"] = saved_policy
            raw["key_routes"] = {"volume_up": machine_id(4)}
            self.assertEqual(store._complete(raw)["crossing"]["media_policy"], expected)
        raw = copy.deepcopy(base)
        raw.pop("crossing")
        raw["key_routes"] = {"volume_up": machine_id(4)}
        self.assertEqual(store._complete(raw)["crossing"]["media_policy"], "send")

    def test_new_configs_offer_home_chord_without_a_function_key(self):
        raw = dict(host="", port=24800, auth_token="")
        self.assertEqual(MAC_CONFIG["parse_config"](raw).crossing["home_chord"], "ctrl+alt+shift+h")
        self.assertEqual(WIN_CONFIG["config_from_dict"](raw).home_chord, "ctrl+alt+shift+h")

    def test_unrelated_mac_config_save_preserves_current_beam_source_preferences(self):
        from core.beam_source import preferences
        base = settings([])
        stale = mac_config(base)
        base['beam_source'] = dict(preferences(), trigger_kind='key', trigger_id=105, sound=True)
        saved = MAC['_merge_config'](base, stale)
        self.assertEqual(saved['beam_source'], base['beam_source'])
        self.assertNotIn('beam_source', MAC['config_to_raw'](stale))

    def test_explicit_input_mode_overrides_legacy_mouse_only_on_load_and_save(self):
        raw = dict(host="", port=24800, auth_token="", mouse_only=True)
        for mode in ("both", "keyboard", "mouse"):
            with self.subTest(mode=mode):
                cfg = WIN_CONFIG["config_from_dict"](dict(raw, input_mode=mode))
                self.assertEqual(cfg.input_mode, mode)
                self.assertEqual(cfg.mouse_only, mode == "mouse")
                cfg.mouse_only = True
                self.assertEqual(WIN_CONFIG["config_to_dict"](cfg)["mouse_only"], mode == "mouse")
                base = settings([])
                WIN["_apply_flat"](base, WIN_CONFIG["config_to_dict"](cfg))
                loaded = WIN_CONFIG["config_from_dict"](WIN["_flat_from_settings"](base))
                self.assertEqual((loaded.input_mode, loaded.mouse_only), (mode, mode == "mouse"))
        legacy = WIN_CONFIG["config_from_dict"](raw)
        self.assertEqual((legacy.input_mode, legacy.mouse_only), ("mouse", True))

    def test_defaults_keep_existing_automatic_handover(self):
        raw = dict(host="", port=protocol.DEFAULT_PORT, auth_token="")
        for adapter, parse in ((MAC_CONFIG, "parse_config"), (WIN_CONFIG, "config_from_dict")):
            cfg = adapter[parse](raw)
            self.assertEqual({key: getattr(cfg, key, None) for key in SOURCE_DEFAULTS}, SOURCE_DEFAULTS)

    def test_both_platforms_save_selections_when_disabled_or_peer_unavailable(self):
        for peers in ([], [peer(3, "windows", 24820)]):
            for enabled in (True, False):
                choices = dict(SOURCE_CHOICE, independent_sources=enabled)
                base = settings(peers)
                cfg = mac_config(base)
                for key, value in choices.items():
                    setattr(cfg, key, value)
                saved = json.loads(json.dumps(MAC["_merge_config"](base, cfg)))
                loaded = MAC_CONFIG["parse_config"](MAC["raw_from_settings"](saved))
                self.assertEqual({key: getattr(loaded, key, None) for key in choices}, choices)
                win_cfg = WIN_CONFIG["config_from_dict"](dict(host="", port=24800, auth_token="", **choices))
                WIN["_apply_flat"](base, WIN_CONFIG["config_to_dict"](win_cfg))
                loaded = WIN_CONFIG["config_from_dict"](WIN["_flat_from_settings"](json.loads(json.dumps(base))))
                self.assertEqual({key: getattr(loaded, key, None) for key in choices}, choices)

    def test_source_fields_require_text_and_canonical_nonzero_machine_ids(self):
        raw = dict(host="", port=24800, auth_token="")
        invalid = (None, False, 1, [], {}, "automatic", "LOCAL", " local", "local ", "é",
                   machine_id(4) + "=", machine_id(0), "not-a-peer")
        for adapter, parse in ((MAC_CONFIG, "parse_config"), (WIN_CONFIG, "config_from_dict")):
            for key in ("keyboard_source", "pointer_source"):
                for value in invalid:
                    with self.subTest(platform=parse, field=key, value=value):
                        with self.assertRaises(adapter["ConfigError"]):
                            adapter[parse](dict(raw, **{key: value}))
                for value in ("", "local", machine_id(4)):
                    self.assertEqual(getattr(adapter[parse](dict(raw, **{key: value})), key, None), value)
            for value in (1, 0, "false", None, [], {}):
                with self.assertRaises(adapter["ConfigError"]):
                    adapter[parse](dict(raw, independent_sources=value))

    def test_mutated_config_validation_rejects_invalid_sources(self):
        cfg = mac_config(settings([]))
        methods = load_methods("mac_app/settings_store.py", "SettingsStore", ("_validate",),
                               dict(protocol=protocol, SettingsError=ValueError))
        for validate, config, error in ((methods()._validate, cfg, ValueError),
                                        (WIN_CONFIG["validate_config"], WIN_CONFIG["Config"](
                                            host="", port=24800, auth_token=""), WIN_CONFIG["ConfigError"])):
            for key, value in (("independent_sources", "true"), ("keyboard_source", False),
                               ("pointer_source", "unknown")):
                broken = copy.deepcopy(config)
                setattr(broken, key, value)
                with self.assertRaises(error):
                    validate(broken)

    def test_shared_settings_cannot_send_or_change_source_choices(self):
        raw = dict(host="", port=24800, auth_token="", **SOURCE_CHOICE)
        cfg = WIN_CONFIG["config_from_dict"](raw)
        mac_raw = MAC["config_to_raw"](MAC_CONFIG["parse_config"](raw))
        for values in (settings_sync.mac_values(mac_raw), settings_sync.pc_values(cfg)):
            self.assertTrue(set(SOURCE_CHOICE).isdisjoint(values))
        settings_sync.apply_pc(cfg, SOURCE_DEFAULTS)
        self.assertEqual({key: getattr(cfg, key, None) for key in SOURCE_CHOICE}, SOURCE_CHOICE)
        applied = settings_sync.apply_mac(mac_raw, SOURCE_DEFAULTS)
        self.assertEqual({key: applied.get(key) for key in SOURCE_CHOICE}, SOURCE_CHOICE)


if __name__ == "__main__":
    unittest.main()
