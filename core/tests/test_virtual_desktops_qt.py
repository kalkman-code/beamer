"""Exercise Qt platform arbitration as plain source; never import a GUI or native module."""

import ast
import logging
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

from core import desk_zones, local_actions, protocol, return_edge, virtual_desktops
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]


def backend_class():
    path = ROOT / "win_app/virtual_desktop_actions.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    namespace = dict(local_actions=local_actions, return_edge=return_edge, LOGGER=logging.getLogger(__name__),
                     nullcontext=nullcontext, time=time, sys=sys, protocol=protocol)
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace["Backend"]


class QtAdapterSourceTests(unittest.TestCase):
    def setUp(self):
        self.rect = return_edge.Rect(0, 0, 100, 100)
        self.other = return_edge.Rect(100, 0, 100, 100)
        self.keys = []
        self.events = []
        self.observation = dict(fullscreen="windowed", window=2)
        self.desktop = NS(local_display_map=lambda: {"A": self.rect, "B": self.other},
                          cursor_position=lambda: (0, 50), display_map=lambda: {"0": self.rect, "1": self.other},
                          local_action_state=lambda: dict(self.observation),
                          set_cursor_position=lambda *point: self.events.append(point))
        self.peer = protocol.id_text(b"p" * 16)
        self.sender = NS(_entries=[dict(id=self.peer, side="left", online=False)], _zone_list=[],
                         _buttons_held=set(), _keys_down=set(), crossing_paused=False, crossing_held=False,
                         redirecting=False, _full_screen_app=None)
        self.config = NS(hold_full_screen=False, own_screens_hold_full_screen=False, edge_glow=False,
                         crossing_resistance_px=120)
        self.app = NS(sender=self.sender, _config=self.config, server=NS(_available=lambda: True),
                      bridge=NS(own_screens_pressure=NS(emit=lambda *args: self.events.append(args))))
        self.parts = NS(desktop=self.desktop, WAYLAND=False,
                        injector=NS(inject_key=lambda key, down: self.keys.append((key, down))))
        self.backend = backend_class()(self.app, self.parts)
        self.backend.runtime = NS(config=virtual_desktops.normalise(None, platform="windows"))

    def test_map_edge_fires_only_on_its_monitor_and_span(self):
        doc = desk_zones.paint(desk_zones.empty(), "pc", "1",
                               [{"side": "left", "span": [.6, 1]}], {"kind": "next"}, zone_id="next")
        doc = desk_zones.paint(doc, "pc", "1", [{"side": "left", "span": [0, .3]}],
                               {"kind": "cross", "target": self.peer}, zone_id="cross")
        compiled = desk_zones.compile_runtime(doc, "pc")
        self.sender._zone_list = compiled["zones"]
        for point, expected in (((0, 75), False), ((100, 29), False), ((100, 31), False),
                                ((100, 59), False), ((100, 61), True), ((100, 99), True)):
            with self.subTest(point=point):
                self.desktop.cursor_position = lambda: point
                self.keys.clear()
                runtime = local_actions.Runtime(self.backend, compiled, platform="windows")
                runtime.motion(-150, 0)
                self.assertEqual(self.keys.count(("right", True)), int(expected))
                self.assertEqual(runtime.config["actions"][0]["display"], "1")

    def test_unmatched_and_ambiguous_map_screens_stay_unavailable(self):
        self.desktop.local_display_map = lambda: {"A": self.rect, "B": self.rect}
        self.assertEqual(self.backend.displays(), {"A": self.rect, "B": self.rect})

    def test_reused_index_cannot_drive_a_different_monitor(self):
        self.config.machine_id = "pc"
        self.config.layout = {"pc": {"displays": {"0": {"stable_id": "B"}, "1": {"stable_id": "A"}}}}
        self.assertEqual(self.backend.displays(), {"A": self.rect, "B": self.other})
        self.desktop.display_map = lambda: {"0": self.other, "1": self.rect}
        self.assertEqual(list(self.backend.displays()), ["A", "B", "0", "1"])
        self.assertEqual(self.backend.displays()["0"], self.other)

    def test_shortcut_is_only_accepted_and_uses_owned_reverse_key_releases(self):
        decision = virtual_desktops.Decision("switch", dict(action="next"), chord="ctrl+cmd+right")
        self.assertEqual(self.backend.switch(decision), "accepted")
        self.assertEqual(self.keys, [("ctrl", True), ("cmd", True), ("right", True),
                                     ("right", False), ("cmd", False), ("ctrl", False)])

    def test_modifier_pressed_between_pressure_and_injection_cancels_request(self):
        self.observation["modifiers"] = True
        decision = virtual_desktops.Decision("switch", dict(action="next"), chord="ctrl+cmd+right")
        self.assertEqual(self.backend.switch(decision), "failed_unknown")
        self.assertEqual(self.keys, [])

    def test_remote_owned_key_is_never_released_by_a_local_shortcut(self):
        self.parts.injector._mods_down = {"ctrl"}
        decision = virtual_desktops.Decision("switch", dict(action="next"), chord="ctrl+cmd+right")
        self.assertEqual(self.backend.switch(decision), "failed_unknown")
        self.assertEqual(self.backend.check_chord(decision.chord), "failed_unknown")
        self.assertEqual(self.keys, [])

    def test_missing_authoritative_lock_observation_disables_commands(self):
        self.observation["locked"] = True
        self.assertTrue(self.backend.state()["locked"])
        self.assertEqual(self.backend.check_chord("ctrl+cmd+right"), "failed_unknown")
        self.assertEqual(self.keys, [])

    def test_fullscreen_on_another_display_cannot_arm_escape(self):
        self.observation.update(fullscreen="confirmed", fullscreen_rect=self.other)
        self.assertEqual(self.backend.state()["fullscreen"], "unknown")
        self.observation["fullscreen_rect"] = self.rect
        self.assertEqual(self.backend.state()["fullscreen"], "confirmed")

    def test_either_existing_fullscreen_hold_blocks_wrap(self):
        self.sender._full_screen_app = "Game"
        for flag in ("hold_full_screen", "own_screens_hold_full_screen"):
            setattr(self.config, flag, True)
            self.assertTrue(self.backend.state()["fullscreen_hold"])
            setattr(self.config, flag, False)

    def test_wayland_has_no_positioning_or_escape_capability(self):
        self.parts.WAYLAND = True
        self.assertEqual(self.backend.displays(), {})
        state = self.backend.state()
        self.assertEqual(state["supported"], ())
        self.assertFalse(state["permission"])

    def test_offline_machine_contact_owns_only_intersection_of_its_thirds(self):
        self.sender._zone_list = [dict(peer=self.peer, kind="part", display="0", contact_span=[.2, .5], parts=["start", "middle"])]
        rows = self.backend.machine_zones(self.backend.displays())
        self.assertEqual([row["display"] for row in rows], ["A", "A", "0", "0"])
        self.assertEqual([row["span"] for row in rows], [(.2, 1/3), (1/3, .5)] * 2)

    def test_shortcut_feedback_does_not_claim_peer_crossing(self):
        row = dict(action="next", display="A", edge="left")
        self.backend.feedback(virtual_desktops.Decision("switch", row, pressure=1))
        self.assertEqual(self.events[0], ("left", 1, False, "A", None))

    def test_physical_and_remote_use_one_runtime_before_machine_dispatch(self):
        app = (ROOT / "win_app/kvm_bridge_win.py").read_text(encoding="utf-8")
        sender = (ROOT / "win_app/sender.py").read_text(encoding="utf-8")
        self.assertIn("self.server.local_motion = self.local_actions.motion", app)
        self.assertIn("self.sender.local_actions = None if platform_parts.WAYLAND else self.local_actions", app)
        self.assertIn("lambda: self.local_actions.enabled and not platform_parts.WAYLAND", app)
        tree = ast.parse(sender)
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "on_motion")
        text = ast.get_source_segment(sender, method)
        self.assertLess(text.index("runtime.motion("), text.index("self._press_edge("))
        self.assertIn("if consumed or suppress:", text)

    def test_queued_conflict_snapshot_cannot_restore_a_newer_user_edit(self):
        source = (ROOT / "win_app/kvm_bridge_win.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                      and node.name == "_save_local_action_conflicts")
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), "<conflict-slot>", "exec"), namespace)
        saved = []
        app = NS(local_actions=NS(config={"actions": []}), _save_local_actions=saved.append)
        namespace[method.name](app, {"actions": [dict(id="old")]})
        self.assertEqual(saved, [])
        namespace[method.name](app, {"actions": []})
        self.assertEqual(saved, [{"actions": []}])


if __name__ == "__main__":
    unittest.main()
