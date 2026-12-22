import copy
import json
import unittest

from core import audio_product, crossing_state, overview, profile_preferences, profiles, protocol


OWN = protocol.id_text(bytes([1]) * 16)
PEER = protocol.id_text(bytes([2]) * 16)
OTHER = protocol.id_text(bytes([3]) * 16)


def settled(values, platform="pc", *, paired=False):
    peers = [{"id": PEER, "port": protocol.DEFAULT_PORT, "token": "synthetic-pairing-material",
              "linked": True, "allow_drive": True, "send": True, "side": "right"}] if paired else []
    raw = {"schema": 6, "machine_id": OWN, "peers": peers, "zones": [], "layout": {}, **values}
    loaded, _ = profiles.before_load(raw, now=10)
    return profiles.after_load(loaded, platform=platform, now=10)[0]


def new_profile(settings, platform="pc"):
    outcome = crossing_state.new_profile(settings, "Sofa", platform=platform, now=20)
    assert outcome["accepted"]
    saved = outcome["settings"]
    ident = next(item["id"] for item in profiles.profile_list(saved) if item["name"] == "Sofa")
    return saved, ident


class GlobalProfileTests(unittest.TestCase):
    def test_switch_restores_each_pages_preferences_unpaired(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                first_design = {"glow_style": "glow", "block_while_dragging": True}
                second_design = {"glow_style": "beam", "block_while_dragging": False}
                if platform == "mac":
                    first_design = {"crossing": {**first_design, "methods": ["edge", "shortcut"], "glow": True}}
                    second_design = {"crossing": {**second_design, "methods": ["edge"], "glow": False}}
                else:
                    first_design["edge_glow"] = True
                    second_design["edge_glow"] = False
                first = {**first_design, "appearance": "system", "shortcut": True, "hide_addresses": False,
                         "phone_zone": {"position": "right", "enabled": False, "size": "small", "screen_id": "A"},
                         "audio_follow": {"enabled": True, "playback_muted": True, "capture_consent": False},
                         "files_max_mib": 1024, "clipboard_send_enabled": False,
                         "same_on_both": False, "same_groups": ["design"]}
                settings, ident = new_profile(settled(first, platform), platform)
                settings = crossing_state.switch_profile(settings, ident, platform=platform, now=30)["settings"]
                settings.update(**second_design, appearance="dark", shortcut=False, hide_addresses=True,
                                phone_zone={"position": "left", "enabled": True, "size": "large", "screen_id": "B"},
                                audio_follow={"enabled": False, "capture_consent": True, "destination": PEER,
                                              "sources": [OTHER], "output": "current-output", "capture_app": "current-app",
                                              "send_muted": True, "playback_muted": False, "hear_controlled": True,
                                              "mute_shared_here": True, "shared_here_volume": 40,
                                              "output_levels": {"current-output": {"volume": 30, "limit": 60}}},
                                files_max_mib=256, clipboard_send_enabled=True, same_groups=["design", "names"])
                settings = crossing_state.set_shake(settings, False, platform=platform, now=31)["settings"]
                active_edit = profiles.active_preferences(settings)
                outcome = crossing_state.switch_profile(settings, profiles.DESK_ID, platform=platform, now=32)
                self.assertTrue(outcome["accepted"])
                self.assertTrue(outcome["send_preferences"])
                self.assertTrue(outcome["send_design"])
                saved = outcome["settings"]
                expected = settled(first, platform)
                self.assertEqual(profiles.active_preferences(saved), profiles.active_preferences(expected))
                self.assertTrue(profiles.shake_on(saved))
                self.assertFalse(profiles.same_ways_on(saved))
                self.assertFalse(saved["same_on_both"])
                self.assertEqual(saved["same_groups"], ["design"])
                self.assertEqual(saved["audio_follow"]["destination"], PEER)
                self.assertEqual(saved["audio_follow"]["sources"], [OTHER])
                self.assertEqual(saved["audio_follow"]["output"], "current-output")
                self.assertEqual(saved["audio_follow"]["capture_app"], "current-app")
                self.assertTrue(saved["audio_follow"]["mute_shared_here"])
                self.assertEqual(saved["audio_follow"]["shared_here_volume"], 40)
                self.assertEqual(saved["audio_follow"]["output_levels"], {"current-output": {"volume": 30, "limit": 60}})
                self.assertTrue(saved["audio_follow"]["capture_consent"])
                self.assertTrue(saved["audio_follow"]["muted"])
                self.assertFalse(audio_product.desktop_preferences(saved["audio_follow"])["hear_controlled"])
                self.assertEqual(saved["phone_zone"]["screen_id"], "B")
                self.assertEqual(saved[profile_preferences.KEY][ident], active_edit)

                reopened, _ = profiles.before_load(json.loads(json.dumps(saved)), now=33)
                reopened, _ = profiles.after_load(reopened, platform=platform, now=33)
                outcome = crossing_state.switch_profile(reopened, ident, platform=platform, now=34)
                self.assertTrue(outcome["accepted"])
                self.assertTrue(outcome["settings"]["audio_follow"]["hear_controlled"])
                self.assertEqual(profiles.active_preferences(outcome["settings"]), active_edit)

    def test_crossing_migration_keeps_existing_registers_and_live_values(self):
        saved, ident = new_profile(settled({"hide_addresses": True, "glow_style": "beam"}))
        saved["crossing_desk"]["profiles"][ident]["home"]["shake"]["value"] = False
        saved["crossing_desk"]["profiles"][ident]["mode"]["value"] = "shortcut"
        saved.pop(profile_preferences.KEY)
        original = copy.deepcopy(saved)
        upgraded, _ = profiles.before_load(saved, now=30)
        upgraded, _ = profiles.after_load(upgraded, platform="pc", now=30)
        self.assertEqual(upgraded["crossing_desk"], original["crossing_desk"])
        self.assertEqual({key: value for key, value in upgraded.items() if key != profile_preferences.KEY}, original)
        for value in upgraded[profile_preferences.KEY].values():
            self.assertTrue(value["hide_addresses"])
            self.assertEqual(value["glow_style"], "beam")

    def test_remote_selection_keeps_live_outgoing_and_uses_local_incoming_values(self):
        settings, ident = new_profile(settled({"hide_addresses": False}, paired=True))
        settings[profile_preferences.KEY][ident]["hide_addresses"] = True
        settings["phone_zone"] = {"size": "large", "screen_id": "current-screen"}
        settings["files_max_mib"] = 725
        previous = copy.deepcopy(settings)
        received = crossing_state.desk_arrived(settings, {"active": profiles.register(ident, 40, PEER)},
                                               source=PEER, platform="pc", now=40)
        self.assertTrue(received["accepted"])
        self.assertTrue(received["send_preferences"])
        self.assertEqual(settings, previous)
        saved = received["settings"]
        self.assertTrue(saved["hide_addresses"])
        self.assertEqual(saved["phone_zone"]["screen_id"], "current-screen")
        self.assertNotIn("files_max_mib", saved)
        self.assertEqual(saved[profile_preferences.KEY][profiles.DESK_ID]["files_max_mib"], 725)
        self.assertEqual(saved[profile_preferences.KEY][profiles.DESK_ID]["phone_zone"]["size"], "large")
        unknown = crossing_state.desk_arrived(saved, {"active": profiles.register(OTHER, 50, PEER)},
                                              source=PEER, platform="pc", now=50)
        self.assertTrue(unknown["accepted"])
        self.assertTrue(unknown["send_preferences"])
        self.assertEqual(profiles.active_preferences(unknown["settings"]), profiles.active_preferences(saved))
        choices, active = overview.profile_choices(unknown["settings"])
        self.assertEqual(active, OTHER)
        self.assertEqual(dict(choices)[active], "Unavailable")

    def test_snapshot_sanitises_nested_values_and_does_not_enter_wire_messages(self):
        values = {"name": "Private Name", "phone_zone": {"size": "large", "screen_id": PEER, "token": "hidden"},
                  "audio_follow": {"enabled": False, "capture_consent": True, "destination": PEER,
                                   "sources": [OTHER], "output": "private-output", "muted": True},
                  "crossing": {"glow_style": "glow", "style_favourites": {"crossing": ["beam"], "token": "hidden"},
                               "crossing_designs": {"peer": PEER}, "token": "hidden"}}
        settings, ident = new_profile(settled(values, "mac", paired=True), "mac")
        settings[profile_preferences.KEY][ident]["crossing_own"]["row"] = {PEER: {"token": "hidden"}}
        settings[profile_preferences.KEY][ident]["audio_follow"]["capture_consent"] = True
        settings[profile_preferences.KEY][ident]["phone_zone"]["screen_id"] = PEER
        profiles.refresh_preferences(settings)
        stored = json.dumps(settings[profile_preferences.KEY])
        for excluded in (OWN, PEER, OTHER, "hidden", "token", "private-output", "Private Name", "capture_consent",
                         "crossing_designs", "screen_id", "sources", "destination"):
            self.assertNotIn(excluded, stored)
        prefs = settings[profile_preferences.KEY][ident]
        self.assertEqual(prefs["audio_follow"], {"enabled": False, "send_muted": True, "playback_muted": True})
        self.assertEqual(prefs["crossing"]["style_favourites"], {"crossing": ["beam"], "switch": []})
        self.assertNotIn(profile_preferences.KEY, profiles.desk_message(settings))
        self.assertNotIn("audio_follow", json.dumps(profiles.desk_message(settings)))
        removed = crossing_state.remove_profile(settings, ident, platform="mac", now=30)
        self.assertNotIn(ident, removed["settings"][profile_preferences.KEY])

    def test_project_same_names_updates_same_on_both_without_enabling_dormant_groups(self):
        # Removing the last active group clears same_on_both.
        only_names = {"same_on_both": True, "same_groups": ["names"]}
        profile_preferences.project(only_names, {"same_names": False})
        self.assertEqual(only_names["same_groups"], [])
        self.assertFalse(only_names["same_on_both"])

        # Enabling names when no groups were held turns same_on_both on.
        empty_off = {"same_on_both": False, "same_groups": []}
        profile_preferences.project(empty_off, {"same_names": True})
        self.assertEqual(empty_off["same_groups"], ["names"])
        self.assertTrue(empty_off["same_on_both"])

        # Discarding names while same_on_both is False must not enable dormant groups.
        dormant = {"same_on_both": False, "same_groups": ["design", "names"]}
        profile_preferences.project(dormant, {"same_names": False})
        self.assertEqual(dormant["same_groups"], ["design"])
        self.assertFalse(dormant["same_on_both"])
