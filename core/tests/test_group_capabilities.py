import unittest

from core import beam_wire, portal_wire, protocol


BASE = ("clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings", "design_sync", "layout",
    "profiles", "displays", "ping_rtt", "phone_layout_v1", "files_v1", "files_v2", "clipboard_v2",
    "desktop_context_v1", "desktop_actions_v1")


class GroupCapabilitiesTests(unittest.TestCase):
    def test_ordinary_capability_offer_is_unchanged(self):
        for platform in ("macos", "windows", "linux", "ios", "android"):
            irrelevant = "desktop_actions_v1" if platform in ("ios", "android") else "desktop_context_v1"
            self.assertEqual([cap for cap in BASE if cap != irrelevant], protocol.caps_for_peer(BASE, platform))

    def test_desktop_group_uses_unused_phone_slot(self):
        for platform in ("macos", "windows", "linux"):
            caps = protocol.caps_for_peer(BASE + ("group_intro_v1",), platform)
            self.assertEqual(protocol.MAX_CAPS, len(caps))
            self.assertIn("group_intro_v1", caps)
            self.assertIn("ping_rtt", caps)
            self.assertIn("desktop_actions_v1", caps)
            self.assertNotIn("phone_layout_v1", caps)
            self.assertNotIn("desktop_context_v1", caps)

    def test_phone_offer_retains_phone_controls_and_omits_desktop_settings(self):
        for platform in ("ios", "android"):
            caps = protocol.caps_for_peer(BASE + ("audio_follow_v1", "group_intro_v1"), platform)
            self.assertLessEqual(len(caps), protocol.MAX_CAPS)
            for cap in ("group_intro_v1", "phone_layout_v1", "desktop_context_v1", "audio_follow_v1"):
                self.assertIn(cap, caps)
            for cap in ("settings", "design_sync", "layout", "profiles", "displays", "desktop_actions_v1"):
                self.assertNotIn(cap, caps)

    def test_audio_and_group_can_use_telemetry_slot(self):
        caps = protocol.caps_for_peer(BASE + ("audio_follow_v1", "group_intro_v1"), "windows")
        self.assertEqual(protocol.MAX_CAPS, len(caps))
        self.assertIn("group_intro_v1", caps)
        self.assertIn("audio_follow_v1", caps)
        self.assertNotIn("ping_rtt", caps)

    def test_crowded_drag_audio_route_retains_existing_features(self):
        base = tuple("file_drag_v1" if cap == "ping_rtt" else cap for cap in BASE)
        caps = protocol.caps_for_peer(base + ("audio_follow_v1", "group_intro_v1"), "windows")
        self.assertEqual(protocol.MAX_CAPS, len(caps))
        self.assertNotIn("group_intro_v1", caps)
        self.assertIn("audio_follow_v1", caps)
        self.assertIn("file_drag_v1", caps)

    def test_audio_refusal_uses_only_the_extended_capability_suffix(self):
        offered = BASE + ("audio_follow_v1", "audio_refusal_v1")
        legacy = protocol.caps_for_peer(offered, "windows")
        extended = protocol.caps_for_peer(offered, "windows", extended=True)
        self.assertEqual(protocol.MAX_CAPS, len(legacy))
        self.assertNotIn("audio_refusal_v1", legacy)
        self.assertEqual(legacy, extended[:protocol.MAX_CAPS])
        self.assertIn("audio_refusal_v1", extended[protocol.MAX_CAPS:])

    def test_short_offer_keeps_refusal_out_of_legacy_identity_and_peer_caps(self):
        offered = ("audio_follow_v1", "audio_refusal_v1")
        hello = protocol.hello_v6(bytes(range(16)), "Synthetic", "windows", "1.6.0", offered, 24820)
        self.assertEqual(["audio_follow_v1"], hello["data"]["caps"])
        self.assertEqual(["audio_refusal_v1"], hello["data"]["caps_extra"])
        self.assertEqual(list(offered), protocol.read_hello(hello)["caps"])
        self.assertEqual(["audio_follow_v1"], protocol.caps_seen_by_peer(offered, {}))

    def test_enabled_features_fit_legacy_frame_and_keep_the_extended_offer(self):
        base = (
            "clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings",
            "design_sync", "layout", "profiles", "desk_zone_registers_v1", "displays",
            "display_peer_v1", "file_drag_v1", "phone_layout_v1", "files_v1", "files_v2",
            "clipboard_v2", "desktop_context_v1", "desktop_actions_v1", "identify_screens",
            "motion_path",
        )
        offered = protocol.caps_for_peer(
            base + ("audio_follow_v1", "headless_display_v1", "group_intro_v1"), "macos")
        offered = beam_wire.capability_offer(offered, None, "macos", enabled=True, flows=True)
        offered = portal_wire.capability_offer(offered, None, "macos", enabled=True)

        hello = protocol.hello_v6(bytes(range(16)), "Synthetic", "macos", "1.6.0", offered, 24820)
        self.assertLessEqual(len(hello["data"]["caps"]), protocol.MAX_CAPS)
        self.assertEqual(protocol.read_hello(hello)["caps"], offered)
        beta7 = set(offered).intersection(BASE)
        for capability in (
            "gestures", "media_keys", "text", "settings", "clipboard", "clipboard_image",
            "clipboard_v2", "files_v1",
        ):
            self.assertIn(capability, beta7)
        self.assertIn("file_drag_v1", offered)

    def test_link_with_audio_beam_and_headless_on_offers_beta7_capabilities_without_raising(self):
        from core import feature_flags
        beta7 = ("clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings", "design_sync",
                 "layout", "profiles", "desk_zone_registers_v1", "displays", "display_peer_v1", "ping_rtt",
                 "phone_layout_v1", "files_v1", "files_v2", "clipboard_v2", "desktop_context_v1",
                 "desktop_actions_v1", "identify_screens", "motion_path")
        for drag in (False, True):
            caps = ["file_drag_v1" if drag and cap == "ping_rtt" else cap for cap in beta7]
            caps += ["audio_follow_v1", "group_intro_v1", "headless_display_v1"]
            caps = feature_flags.headless_capabilities(caps)
            for platform in ("macos", "windows", "linux", "ios", "android"):
                offered = protocol.caps_for_peer(caps, platform)
                offered = beam_wire.capability_offer(offered, None, platform, enabled=True, flows=True)
                offered = portal_wire.capability_offer(offered, None, platform, enabled=True)
                hello = protocol.hello_v6(bytes(range(16)), "Synthetic", platform, "1.6.0", offered, 24820)
                self.assertLessEqual(len(hello["data"]["caps"]), protocol.MAX_CAPS, (drag, platform))
                self.assertEqual(protocol.read_hello(hello)["caps"], offered, (drag, platform))
                if platform in ("macos", "windows", "linux"):
                    for capability in ("clipboard", "text", "settings", "gestures", "media_keys", "files_v1"):
                        self.assertIn(capability, offered, (drag, platform))
