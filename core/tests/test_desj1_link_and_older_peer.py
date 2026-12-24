"""DESJ1 pure-Python verification: link-payload hygiene, older-peer retention and reduced motion."""

import copy
import json
from pathlib import Path
import tempfile
import time
import unittest

from core import (
    custom_colours,
    design_policy,
    design_presets as presets,
    effects,
    protocol,
    receiver,
    settings_sync,
    shake_effects,
)
from core.design_library_flow import Flow
from core.link import OutboundLink
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, TOKENS, Machine, Settings, entry, wait_for
from core.tests.test_settings_sync import mac_raw, pc_config


ME = protocol.id_text(B)
PEER = protocol.id_text(HERE)
TRIGGERS = {"alt_r", "cmd_r"}


@made_up_time.each_test
class LinkPayloadHygieneTests(unittest.TestCase):
    """No library path, UUID, file body, creator or licence may ever travel on the wire."""

    def test_loopback_settings_sync_carries_no_library_metadata(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            lib_dir = Path(directory) / "private-design-library-folder"
            raw = mac_raw(glow_style="glow", glow_colour="signal", effect_pace=1.0,
                          effect_size_fraction=0.045, effect_length="normal", effect_size="medium",
                          shortcut_arrival_style="match")
            raw["machine_id"] = ME
            preset = {
                "format": "beamer-design",
                "version": 1,
                "name": "PRIVATE_NAME_" + "N" * 51,
                "author": "PRIVATE_CREATOR_" + "A" * 64,
                "licence": "CC-BY-4.0",
                "design": {
                    "style": "beam",
                    "colours": {"stops": ["#336699", "#aabbcc"], "angle": 45},
                    "pace": 2.0,
                    "size_fraction": 0.06,
                    "arrival": "locator",
                },
            }
            self.assertEqual(len(preset["name"]), 64)
            self.assertEqual(len(preset["author"]), 80)

            def commit(values):
                nonlocal raw
                raw = settings_sync.apply_mac(raw, {k: values[k] for k in presets.SETTING_KEYS}, ME)
                return True

            flow = Flow(lib_dir, lambda: settings_sync.mac_values(raw, ME), commit,
                        lambda: False, lambda _: ["#336699"])
            saved = flow.library.save(preset)
            exported_bytes = flow.library.export(saved["id"], licence="CC-BY-4.0")
            self.assertIn(b"PRIVATE_CREATOR_", exported_bytes)
            flow.apply(saved["preset"])

            values = settings_sync.mac_values(raw, ME)
            now = int(time.time())
            design_state = {
                "set_at": now,
                "by": ME,
                "values": {k: values[k] for k in settings_sync.FOLLOW_KEYS if k in values},
                "path": [ME],
            }
            stamps, _ = settings_sync.stamp_changes(
                settings_sync.held_stamps({}, 10, ME), {}, values, ME, floor=10, now=now)
            wire = settings_sync.message_data(
                True, now, values, by=ME, design_state=design_state, groups=["design"], stamps=stamps)

            machine = Machine([entry(B, "Sender", token=TOKENS[B], send=False)],
                              caps=["settings", "design_sync"], own=HERE, name="Receiver").start()
            self.addCleanup(machine.stop)
            settings = Settings([entry(HERE, "Receiver", token=TOKENS[B],
                                       host="127.0.0.1", port=machine.port)], own=B)
            book = receiver.PeerBook(settings.load, settings.save)
            link = OutboundLink(
                TOKENS[B], book,
                lambda: {"id": B, "name": "Sender", "platform": "macos", "app": "1.6.4",
                         "caps": ["settings", "design_sync"], "port": 24820},
                reconnect_seconds=0.1,
            )
            link.start()
            self.addCleanup(link.stop)
            self.assertTrue(wait_for(link.live, timeout=5))
            filtered = settings_sync.for_capabilities(wire, link.caps, own_id=ME)
            self.assertTrue(link.post(protocol.settings_msg(filtered)))
            self.assertTrue(wait_for(lambda: bool(machine.settings_seen), timeout=5))

            _peer, received = machine.settings_seen[-1]
            payload_text = json.dumps(received, sort_keys=True)
            for forbidden in (
                str(lib_dir),
                "private-design-library-folder",
                saved["id"],
                "beamer-design",
                ".beamerdesign",
                preset["name"],
                "PRIVATE_NAME_",
                preset["author"],
                "PRIVATE_CREATOR_",
                "CC-BY-4.0",
                '"licence"',
                '"author"',
            ):
                self.assertNotIn(forbidden, payload_text, f"Forbidden metadata leaked on link: {forbidden}")
            self.assertEqual(received["design"]["glow_colour"], "custom:45:#336699,#aabbcc")
            self.assertEqual(received["design"]["glow_style"], "beam")
            self.assertEqual(received["design_sync"]["values"]["glow_colour"], "custom:45:#336699,#aabbcc")


@made_up_time.each_test
class OlderPeerRetentionTests(unittest.TestCase):
    """Unknown custom colours or future styles leave a peer's previous recognised choice intact."""

    def test_unknown_colour_and_style_preserve_previous_recognised_choice_mac_and_pc(self):
        now = 1_800_000_000
        for unknown_colour in ("custom:v2:future:#112233", "future_pack_99", "not-a-colour"):
            with self.subTest(colour=unknown_colour):
                wire = settings_sync.message_data(
                    True, now,
                    {
                        "glow_style": "beam",
                        "glow_colour": unknown_colour,
                        "shortcut_colour": unknown_colour,
                        "effect_pace": 2.0,
                        "effect_length": "long",
                    },
                    by=ME, groups=["design"],
                    stamps={k: (now, ME) for k in ("glow_style", "glow_colour", "shortcut_colour",
                                                   "effect_pace", "effect_length")},
                )
                merged = settings_sync.merge(
                    wire, {}, 10, TRIGGERS, by_here=PEER, on_here=True, now=now, current_groups=["design"])
                self.assertIsNotNone(merged)
                self.assertNotIn("glow_colour", merged["values"])
                self.assertNotIn("shortcut_colour", merged["values"])
                self.assertEqual(merged["values"]["glow_style"], "beam")
                self.assertEqual(merged["values"]["effect_length"], "long")

                mac_before = mac_raw(glow_style="glow", glow_colour="ocean", shortcut_colour="sunset")
                mac_after = settings_sync.apply_mac(mac_before, merged["values"], PEER)
                self.assertEqual(mac_after["crossing"]["glow_colour"], "ocean")
                self.assertEqual(mac_after["crossing"]["shortcut_colour"], "sunset")
                self.assertEqual(mac_after["crossing"]["glow_style"], "beam")

                pc_before = pc_config(glow_style="glow", glow_colour="ocean", shortcut_colour="sunset")
                settings_sync.apply_pc(pc_before, merged["values"])
                self.assertEqual(pc_before.glow_colour, "ocean")
                self.assertEqual(pc_before.shortcut_colour, "sunset")
                self.assertEqual(pc_before.glow_style, "beam")

    def test_design_follow_ignores_unknown_colour_and_keeps_recognised_choice(self):
        now = 1_800_000_000
        wire = settings_sync.message_data(
            False, now, by=ME,
            design_state={
                "set_at": now,
                "by": ME,
                "path": [ME],
                "values": {
                    "glow_style": "beam",
                    "glow_colour": "future_colour_v9",
                    "effect_pace": 1.5,
                    "effect_length": "long",
                },
            },
        )
        state = settings_sync.read_design_state(wire, TRIGGERS, now=now)
        self.assertIsNotNone(state)
        self.assertNotIn("glow_colour", state["values"])
        self.assertEqual(state["values"]["glow_style"], "beam")
        current = settings_sync.mac_values(mac_raw(glow_style="glow", glow_colour="ocean"), PEER)
        adopted = settings_sync.followed_design(current, state, ME, ME, False, 0, PEER, own_id=PEER)
        self.assertIsNotNone(adopted)
        self.assertEqual(adopted["values"]["glow_colour"], "ocean")
        self.assertEqual(adopted["values"]["glow_style"], "beam")


@made_up_time.each_test
class ReducedMotionPureTests(unittest.TestCase):
    """Reduced motion holds previews still, skips shake particles, and keeps crossing pens bounded."""

    def test_preview_time_and_shake_honour_reduced_motion(self):
        for still_at in (0.5, 1.8, 2.2):
            for elapsed in (0.0, 0.25, 1.5, 4.0):
                self.assertEqual(effects.preview_time(still_at, elapsed, reduced=True), still_at)
                self.assertEqual(effects.preview_time(still_at, elapsed, reduced=True, switch=True), still_at)
        for style in shake_effects.STYLES:
            for elapsed in (0.0, 0.05, 0.2):
                self.assertIsNone(shake_effects.frame(style, elapsed, (400.0, 300.0), reduced=True))

    def test_every_crossing_and_switch_effect_plays_bounded_under_reduced_motion_and_goes_idle(self):
        palette = ("#336699", "#aabbcc")
        region = {"kind": "edge", "edge": "right", "x": 1439.0, "y": 0.0, "w": 1.0, "h": 900.0}
        for style in ("glow", "beam") + effects.EFFECT_IDS:
            fx = effects.preview_effect(style)
            with self.subTest(style=style):
                player = effects.Player()
                player.push(0.0, "edge", region, (1439.0, 450.0), 0.7, display=(0.0, 0.0, 1440.0, 900.0))
                pens = player.frames(0.05, fx, (1440.0, 900.0, "mac"), palette, True, True)
                design_policy.validate_pens(pens)
                player.cross(0.1)
                pens = player.frames(0.15, fx, (1440.0, 900.0, "mac"), palette, True, True)
                design_policy.validate_pens(pens)
                player.arrive(0.2, "edge", (2.0, 450.0), "left", (0.0, 0.0, 1440.0, 900.0))
                pens = player.frames(0.25, fx, (1440.0, 900.0, "mac"), palette, True, True)
                design_policy.validate_pens(pens)
                after = player.frames(10.0, fx, (1440.0, 900.0, "mac"), palette, True, True)
                self.assertEqual(after, [])
                self.assertFalse(player.busy)

        for switch_id in effects.SWITCH_STYLES:
            if switch_id == "random":
                continue
            fx = effects.switch_effect(switch_id, "beam")
            with self.subTest(switch_style=switch_id):
                player = effects.Player()
                player.switched(0.0, (720.0, 450.0), "right", fx, (0.0, 0.0, 1440.0, 900.0))
                pens = player.frames(0.05, fx, (1440.0, 900.0, "mac"), palette, True, True)
                design_policy.validate_pens(pens)
                after = player.frames(10.0, fx, (1440.0, 900.0, "mac"), palette, True, True)
                self.assertEqual(after, [])
                self.assertFalse(player.busy)


@made_up_time.each_test
class SharedFixtureAndCreatorTests(unittest.TestCase):
    """Shared preset fixture yields identical normalised fields and preserves 80-char creator across restart."""

    def test_fixture_seven_fields_and_80_char_creator_survive_restart(self):
        fixture = presets.read_file(Path(__file__).with_name("design_preset_v1.beamerdesign"))
        normalised = presets.settings_values(fixture)
        expected_keys = ("glow_style", "glow_colour", "effect_pace", "effect_size_fraction",
                         "effect_length", "effect_size", "shortcut_arrival_style")
        for key in expected_keys:
            self.assertIn(key, normalised)
        self.assertTrue(custom_colours.valid(normalised["glow_colour"]))

        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            lib_dir = Path(directory) / "designs"
            state = copy.deepcopy(normalised)
            state["frame_rate"] = "quarter"
            locked = [False]
            commits = []

            def commit(values):
                commits.append(dict(values))
                state.update({k: values[k] for k in presets.SETTING_KEYS})
                return True

            flow = Flow(lib_dir, lambda: dict(state), commit, lambda: locked[0], lambda _: ["#336699"])
            long_name = "N" * 64
            long_author = "C" * 80
            entry_saved = flow.save(long_name, long_author)
            entry_saved["preset"]["licence"] = "CC-BY-4.0"
            flow.library._write(entry_saved["id"], entry_saved["preset"])
            flow.apply(entry_saved["preset"])

            restarted = Flow(lib_dir, lambda: dict(state), commit, lambda: locked[0], lambda _: ["#336699"])
            loaded = restarted.library.get(entry_saved["id"])["preset"]
            self.assertEqual(loaded["name"], long_name)
            self.assertEqual(loaded["author"], long_author)
            self.assertEqual(loaded["licence"], "CC-BY-4.0")
            self.assertEqual(restarted.active["author"], long_author)
            self.assertEqual(restarted.active["licence"], "CC-BY-4.0")


if __name__ == "__main__":
    unittest.main()
