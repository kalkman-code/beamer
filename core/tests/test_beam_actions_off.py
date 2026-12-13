"""With Beam switched off, saved actions must stay intact and inactive."""

import copy
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import beam_source, desk_zones, feature_flags, local_actions, return_edge, virtual_desktops
from core.beam_store import BeamStore
from core.tests.test_local_actions import Backend

OWNER = 'AQEBAQEBAQEBAQEBAQEBAQ'
SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'
PEER = "AgICAgICAgICAgICAgICAg"
DESKTOP_KINDS = ("wrap", "next", "previous", "desktop", "shell")


def saved_zones():
    return {"version": 1, "zones": [
        {"id": "top-right", "computer": "mac", "display": "0",
         "path": [{"side": "top", "span": [0.7, 1.0]}], "job": {"kind": "next"}},
        {"id": "left", "computer": "mac", "display": "0",
         "path": [{"side": "left", "span": [0.0, 1.0]}], "job": {"kind": "wrap"}},
        {"id": "desk3", "computer": "mac", "display": "0",
         "path": [{"side": "bottom", "span": [0.2, 0.4]}], "job": {"kind": "desktop", "number": 3}},
    ], "notches": []}


def edge_config(action, **row):
    return dict(actions=[dict(id="action", display="screen", shape="edge", edge="left",
                              action=action, enabled=True, **row)], accept_remote=True)


def setUpModule():
    from core import support_matrix
    # DEVICE_ONLY is assembled at import time. Restore it after restoring the flag.
    unittest.addModuleCleanup(importlib.reload, support_matrix)
    unittest.enterModuleContext(mock.patch.object(feature_flags, "BEAM_ENABLED", False))
    importlib.reload(support_matrix)


class DisabledActions(unittest.TestCase):
    def test_only_full_screen_return_keeps_running(self):
        for kind in DESKTOP_KINDS + ("ssh",):
            self.assertFalse(feature_flags.action_runs(kind), kind)
        self.assertTrue(feature_flags.action_runs("escape"))
        with mock.patch.object(feature_flags, "BEAM_ENABLED", True):
            for kind in DESKTOP_KINDS + ("ssh", "escape"):
                self.assertTrue(feature_flags.action_runs(kind), kind)

    def test_the_desktop_action_capability_is_not_offered_to_peers(self):
        caps = ["text", "files_v1", "desktop_actions_v1"]
        self.assertEqual(feature_flags.headless_capabilities(caps), ["text", "files_v1"])
        with mock.patch.object(feature_flags, "BEAM_ENABLED", True):
            self.assertIn("desktop_actions_v1", feature_flags.headless_capabilities(caps))


class SavedActionsStayAsTheyWere(unittest.TestCase):
    def test_saved_zone_jobs_normalise_to_themselves_and_still_compile(self):
        document = saved_zones()
        self.assertEqual(desk_zones.normalise(copy.deepcopy(document)), document)
        compiled = desk_zones.compile_runtime(document, "mac")
        self.assertEqual({row["action"] for row in compiled["actions"]}, {"next", "wrap", "desktop"})

    def test_saved_desktop_actions_survive_a_normalise_round_trip(self):
        config = edge_config("next")
        again = virtual_desktops.normalise(virtual_desktops.normalise(config))
        self.assertEqual(again, virtual_desktops.normalise(config))
        self.assertEqual([row["action"] for row in again["actions"]], ["next"])
        self.assertTrue(again["accept_remote"])

    def test_the_runtime_keeps_the_saved_config_and_never_saves_it_back_changed(self):
        backend = Backend()
        runtime = local_actions.Runtime(backend, edge_config("wrap"))
        saved = runtime.config
        runtime.motion(-20, 0)
        runtime.motion(-20, 0)
        self.assertEqual(runtime.config, saved)
        self.assertEqual(backend.saved, [])
        self.assertNotIn("conflict", saved["actions"][0])

    def test_saved_beam_library_and_trigger_load_without_the_flag(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "beam-library.json"
            store = BeamStore(path, OWNER)
            store.create_set(SET, "Published")
            draft = store.local_put(SET, ACTION, "circle",
                                    {"version": 1, "name": "Open palette",
                                     "steps": [{"kind": "beamer", "action": "show_action_list"}]},
                                    base_revision=0, base_collection_revision=store.collection_revision)
            store.approve_draft(draft)
            before = path.read_bytes()
            reopened = BeamStore(path, OWNER)
            self.assertIsNotNone(reopened.get_action(SET, ACTION))
            self.assertEqual(path.read_bytes(), before)
        saved = {"enabled": True, "trigger_kind": "key", "trigger_id": 61, "announce": True, "sound": False}
        self.assertEqual(beam_source.preferences(saved), saved)


class NothingRunsAnAction(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.backend = Backend()

    def runtime(self, action, **row):
        return local_actions.Runtime(self.backend, edge_config(action, **row), clock=lambda: self.now)

    def test_edge_actions_do_not_fire_and_the_pointer_is_left_alone(self):
        for action, row in (("wrap", {}), ("next", {}), ("previous", {}), ("desktop", {"desktop": 2})):
            with self.subTest(action=action):
                self.backend = Backend()
                runtime = self.runtime(action, **row)
                self.assertFalse(runtime.enabled)
                self.assertEqual(runtime.motion(-30, 0), (False, False))
                self.assertEqual(self.backend.switches, [])
                self.assertEqual(self.backend.placements, [])

    def test_the_same_actions_fire_when_the_flag_is_on(self):
        with mock.patch.object(feature_flags, "BEAM_ENABLED", True):
            runtime = self.runtime("wrap")
            self.assertTrue(runtime.enabled)
            self.assertEqual(runtime.motion(-20, 0), (True, True))
            self.assertEqual(self.backend.placements, [(95, 50)])

    def test_hotkey_actions_and_remote_requests_are_refused(self):
        config = dict(actions=[dict(id="key", display="screen", shape="hotkey", action="next",
                                    hotkey="ctrl+alt+n", enabled=True)], accept_remote=True)
        runtime = local_actions.Runtime(self.backend, config, clock=lambda: self.now)
        self.assertFalse(runtime.enabled)
        self.assertFalse(runtime.queue_hotkey("ctrl+alt+n"))
        self.assertFalse(runtime.command("next"))
        self.assertFalse(runtime.command("desktop", 3))
        with mock.patch.object(feature_flags, "BEAM_ENABLED", True):
            self.assertTrue(runtime.command("next"))

    def test_the_engine_ignores_action_rows_even_when_fed_directly(self):
        engine = virtual_desktops.Engine(edge_config("next"))
        displays = {"screen": return_edge.Rect(0, 0, 100, 100)}
        result = engine.feed(displays, (0, 50), -20, 0, effects=False, resistance_px=0, topology=1)
        self.assertEqual(result.kind, "pass")
        self.assertNotIn("conflict", engine.config["actions"][0])
        row = dict(engine.config["actions"][0])
        self.assertEqual(engine.trigger(row, displays, (0, 50), topology=1).kind, "pass")

    def test_full_screen_return_still_runs(self):
        config = dict(actions=[dict(id="back", display="screen", shape="rectangle", action="escape",
                                    rect=[0.0, 0.0, 1.0, 1.0], enabled=True, target="normal")])
        runtime = local_actions.Runtime(self.backend, config, clock=lambda: self.now)
        self.assertTrue(runtime.enabled)


class AnActionEdgeStaysBlocked(unittest.TestCase):
    def test_an_automatic_crossing_does_not_come_back_over_a_saved_action_zone(self):
        document = saved_zones()
        automatic = [{"peer": "pc", "kind": "edge", "side": "top", "display": "0", "contact_span": [0.0, 1.0]},
                     {"peer": "pc", "kind": "edge", "side": "left", "display": "0", "contact_span": [0.0, 1.0]}]
        out = desk_zones.mask_automatic_zones(automatic, document, "mac")
        self.assertEqual([(zone["side"], zone["contact_span"]) for zone in out], [("top", [0.0, 0.7])])

    def test_the_action_zone_makes_no_crossing_zone_when_compiled(self):
        compiled = desk_zones.compile_runtime(saved_zones(), "mac")
        self.assertEqual(compiled["zones"], [])


class TheComparisonPageDropsTheActionRows(unittest.TestCase):
    def test_rows_and_notes_return_with_the_flag(self):
        from core import support_matrix
        self.assertEqual(len(support_matrix.MATRIX), 37)
        for title in ("Virtual desktop actions and shortcuts", "Wrap round local screen edges",
                      "Beam gestures, library and drafts"):
            self.assertFalse(support_matrix.is_shown(title), title)
        self.assertTrue(support_matrix.is_shown("Edge resistance"))
        self.assertIn("Edge segments and corners", dict(support_matrix.MATRIX))
        for note in support_matrix.PLATFORM_FEATURES:
            self.assertNotIn("Beam gesture", note)
            self.assertNotIn("desktop actions", note)
            self.assertNotIn("desktop edge actions", note)
        self.assertNotIn("Beam drafts can be inspected and saved; draft execution is disabled.",
                         support_matrix.DEVICE_ONLY)
        self.addCleanup(importlib.reload, support_matrix)
        with mock.patch.object(feature_flags, "BEAM_ENABLED", True):
            importlib.reload(support_matrix)
            self.assertTrue(support_matrix.is_shown("Beam gestures, library and drafts"))
            self.assertTrue(any("Beam gesture" in note for note in support_matrix.PLATFORM_FEATURES))
            self.assertIn("Beam drafts can be inspected and saved; draft execution is disabled.",
                          support_matrix.DEVICE_ONLY)


if __name__ == "__main__":
    unittest.main()
