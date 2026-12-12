"""Fixed Design intent through presets, seam sharing and runtime random choices."""

import copy
import json
import random
import tempfile
import unittest
from pathlib import Path

from core import crossing_designs as seams, design_presets as presets, effects, settings_sync, surprise
from core.design_library_flow import Flow
from core.tests.test_settings_sync import mac_raw, pc_config


ME = "AAAAAAAAAAAAAAAAAAAAAA"
PEER = "BBBBBBBBBBBBBBBBBBBBBA"
OTHER = "CCCCCCCCCCCCCCCCCCCCCA"
FLAGS = ("surprise_style", "surprise_colour", "surprise_size", "surprise_length")
WAYS = ("edge:right", "part:right:middle", "corner:top_right", "notch")
FIXED = dict(glow_style="beam", glow_colour="custom:0:#112233", effect_pace=1.25,
             effect_size_fraction=.05, effect_length="normal", effect_size="medium",
             shortcut_arrival_style="locator", shortcut_colour="sunset")
CUSTOM = dict(glow_style="glow", glow_colour="sunset", effect_pace=.8,
              effect_size_fraction=.04, effect_length="normal", effect_size="medium")


class FixedDesignMatrixTests(unittest.TestCase):
    def assert_fixed_rolls(self, values):
        previous = None
        for seed in range(40):
            rolled = surprise.roll(values, ("#112233", "#abcdef"),
                                   rng=random.Random(seed), previous_style=previous)
            self.assertEqual(rolled, {}, (seed, values))
            previous = values["glow_style"]

    def original(self, flags):
        return dict(FIXED, **CUSTOM, **flags, surprise_style_pool="selected",
                    surprise_styles=["beam", "glow"], shortcut_arrival=True,
                    frame_rate="quarter", reduced_motion=True,
                    crossing_designs={seams.way_key(PEER, way): dict(CUSTOM) for way in WAYS})

    def test_each_shuffle_combination_apply_reload_runtime_and_undo(self):
        preset = presets.from_settings(FIXED, "Fixed synthetic")
        for mask in range(16):
            flags = {key: bool(mask & (1 << index)) for index, key in enumerate(FLAGS)}
            with self.subTest(flags=flags):
                original = self.original(flags)
                updated, undo = presets.apply(preset, original)
                reloaded = json.loads(json.dumps(updated))
                self.assertEqual(original, self.original(flags))
                for key in FLAGS:
                    self.assertFalse(reloaded[key])
                for peer in (PEER, OTHER):
                    for way in WAYS:
                        selected = seams.resolve(reloaded, reloaded["crossing_designs"], peer, way)
                        expected = CUSTOM if peer == PEER else FIXED
                        for key in seams.OVERRIDE_KEYS:
                            self.assertEqual(selected[key], expected[key])
                        self.assert_fixed_rolls(selected)
                        self.assertEqual(selected["shortcut_arrival_style"], FIXED["shortcut_arrival_style"])
                        self.assertEqual(selected["shortcut_colour"], FIXED["shortcut_colour"])
                        self.assertIs(effects.switch_effect(selected["shortcut_arrival_style"],
                                                            selected["glow_style"]), effects.LOCATOR)
                for key in ("frame_rate", "reduced_motion", "shortcut_arrival", "crossing_designs",
                            "surprise_style_pool", "surprise_styles"):
                    self.assertEqual(reloaded[key], original[key])
                restored = presets.undo(reloaded, undo)
                self.assertEqual(restored, original)
                roll = surprise.roll(restored, ("#112233", "#abcdef"), rng=random.Random(7))
                self.assertEqual("glow_style" in roll, flags["surprise_style"])
                self.assertEqual("palette" in roll, flags["surprise_colour"])
                self.assertEqual("effect_size_fraction" in roll, flags["surprise_size"])
                self.assertEqual("effect_pace" in roll, flags["surprise_length"])

    def test_mac_pc_shared_fixed_design_preserves_owned_departures_and_sender_arrivals(self):
        original = self.original(dict.fromkeys(FLAGS, True))
        fixed, _ = presets.apply(presets.from_settings(FIXED, "Shared synthetic"), original)
        raw = mac_raw(**fixed)
        raw["machine_id"] = ME
        values = settings_sync.mac_values(raw)
        message = settings_sync.message_data(True, 100, values, by=ME, groups=["design"])
        accepted = settings_sync.read(message, {"alt_r", "cmd_r"}, now=100,
                                      current_groups=["design"])
        self.assertIsNotNone(accepted)
        receiver = pc_config(machine_id=PEER, crossing_designs={
            seams.way_key(ME, "edge:left"): dict(CUSTOM)})
        settings_sync.apply_pc(receiver, accepted[2])
        receiver = pc_config(**json.loads(json.dumps(vars(receiver))))
        for way in WAYS:
            selected = seams.resolve_arrival(settings_sync.pc_values(receiver),
                                             receiver.crossing_designs, ME, PEER, way)
            for key in seams.OVERRIDE_KEYS:
                self.assertEqual(selected[key], CUSTOM[key])
            self.assert_fixed_rolls(selected)
        self.assertEqual(receiver.crossing_designs[seams.way_key(ME, "edge:left")], CUSTOM)
        self.assert_fixed_rolls(seams.resolve(settings_sync.pc_values(receiver),
                                             receiver.crossing_designs, ME, "edge:left"))
        returned = settings_sync.apply_mac(raw, settings_sync.pc_values(receiver))
        for way in WAYS:
            self.assertEqual(returned["crossing"]["crossing_designs"][seams.way_key(PEER, way)], CUSTOM)
        self.assert_fixed_rolls(settings_sync.mac_values(returned))
        without_design = settings_sync.message_data(True, 100, values, by=ME, groups=["crossing"])
        self.assertNotIn("crossing_designs", without_design["design"])

    def test_follow_adopts_fixed_flags_without_overwriting_independent_moments(self):
        leader, _ = presets.apply(presets.from_settings(FIXED, "Follow synthetic"),
                                  self.original(dict.fromkeys(FLAGS, True)))
        current = settings_sync.mac_values(mac_raw(**self.original(dict.fromkeys(FLAGS, True))))
        state = {"set_at": 100, "by": ME, "path": [ME],
                 "values": settings_sync.mac_values(mac_raw(**leader))}
        adopted = settings_sync.followed_design(current, state, ME, ME, False, 0, PEER, own_id=PEER)
        self.assertIsNotNone(adopted)
        self.assert_fixed_rolls(adopted["values"])
        for key in ("shortcut_arrival_style", "shortcut_colour"):
            self.assertEqual(adopted["values"][key], FIXED[key])
        self.assertIsNone(settings_sync.followed_design(current, state, OTHER, ME,
                                                       False, 0, PEER, own_id=PEER))
        self.assertIsNone(settings_sync.followed_design(current, state, ME, ME,
                                                       True, 0, PEER, own_id=PEER))

    def test_library_disk_reload_and_follow_lock_keep_fixed_and_undo_intent(self):
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as directory:
            root = Path(directory)
            state_path = root / "synthetic-settings.json"
            original = self.original(dict.fromkeys(FLAGS, True))
            state_path.write_text(json.dumps(original))
            def read():
                return json.loads(state_path.read_text())
            def commit(values):
                state_path.write_text(json.dumps(values))
                return True
            locked = [False]
            flow = Flow(root / "library", read, commit, lambda: locked[0], lambda _: ["#112233"])
            entry = flow.save("Disk synthetic")
            flow.apply(entry["preset"])
            reopened = Flow(root / "library", read, commit, lambda: locked[0], lambda _: ["#112233"])
            self.assertTrue(reopened.is_active(entry["preset"]))
            self.assert_fixed_rolls(reopened.read())
            before = copy.deepcopy(read())
            locked[0] = True
            for action in (lambda: reopened.apply(entry["preset"]), flow.undo):
                with self.assertRaises(ValueError):
                    action()
                self.assertEqual(read(), before)
            locked[0] = False
            flow.undo()
            self.assertEqual(read(), original)


if __name__ == "__main__":
    unittest.main()
