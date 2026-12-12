"""Exercise native accessibility dispatch without requiring a window-server connection."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
import uuid
from unittest import mock

from core import desk_zones, drawn, ways


def load_class(filename, class_name, names, namespace):
    tree = ast.parse(Path(__file__).resolve().parents[1].joinpath(filename).read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    cls.bases = []
    cls.body = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in cls.body:
        node.decorator_list = []
    exec(compile(ast.Module(body=[cls], type_ignores=[]), filename, "exec"), namespace)
    return namespace[class_name]


class AccessibilityPureTests(unittest.TestCase):
    def canvas(self):
        cls = load_class("edge_tools.py", "EdgeCanvas", {
            "keyboard_targets", "select_keyboard_target", "activate_keyboard_target", "keyDown_", "cycle_display",
            "adjust_keyboard_span", "append_keyboard_edge", "announce_keyboard_path",
            "reset_keyboard_draft", "refresh", "mouseDown_",
            "accessibilityPerformPress", "accessibilityPerformIncrement", "accessibilityPerformDecrement",
        }, {"ways": ways, "drawn": drawn, "desk_zones": desk_zones, "tr": lambda text: text,
            "AppKit": SimpleNamespace(NSEventModifierFlagShift=1, NSEventModifierFlagOption=2,
                                      NSEventModifierFlagControl=4,
                                      NSAccessibilityPostNotification=mock.Mock(),
                                      NSAccessibilityValueChangedNotification="value-changed"),
            "objc": SimpleNamespace(super=lambda *_: SimpleNamespace(keyDown_=mock.Mock()))})
        canvas = cls()
        canvas.keyboard_index, canvas.read_only, canvas.has_notch = 0, False, True
        canvas.locked = False
        canvas.keyboard_path, canvas.keyboard_piece, canvas.keyboard_dirty = [], 0, False
        canvas.keyboard_ready, canvas.keyboard_committing = True, False
        canvas.computer, canvas.display, canvas.tool = "this", "0", "select"
        canvas.document = desk_zones.empty()
        canvas.selected_zone = None
        canvas.control = mock.Mock()
        canvas.setAccessibilityValue_ = mock.Mock()
        canvas.setNeedsDisplay_ = mock.Mock()
        canvas._zone_at = mock.Mock(return_value=None)
        return canvas

    def event(self, code, flags=0):
        return SimpleNamespace(keyCode=lambda: code, modifierFlags=lambda: flags)

    def test_every_third_corner_and_notch_is_reachable_without_a_pointer(self):
        canvas = self.canvas()
        for _ in range(len(canvas.keyboard_targets())):
            canvas.accessibilityPerformIncrement()
        self.assertEqual(canvas.control._edge_part_selected.call_count, 12)
        self.assertEqual(canvas.control._edge_corner_clicked.call_count, 4)
        self.assertEqual(canvas.control._edge_notch_clicked.call_count, 1)
        for call in canvas.control._edge_part_selected.call_args_list:
            self.assertIn(call.args[1], ("left", "right", "top", "bottom"))
            self.assertIn(call.args[2], (1 / 6, .5, 5 / 6))

    def test_arrows_wrap_and_space_and_return_activate_the_focused_target(self):
        canvas = self.canvas()
        canvas.keyDown_(self.event(123))
        self.assertEqual(canvas.keyboard_index, 16)
        canvas.control._edge_notch_clicked.assert_called_once()
        for key in (36, 49, 76):
            canvas.keyDown_(self.event(key))
        self.assertEqual(canvas.control._edge_notch_clicked.call_count, 4)
        canvas.keyDown_(self.event(124))
        self.assertEqual(canvas.keyboard_index, 0)
        canvas.control._edge_part_selected.assert_called_once_with(None, "left", 1 / 6)

    def test_read_only_surface_refuses_accessibility_changes(self):
        canvas = self.canvas()
        canvas.read_only = True
        self.assertFalse(canvas.accessibilityPerformPress())
        self.assertFalse(canvas.accessibilityPerformIncrement())
        self.assertFalse(canvas.accessibilityPerformDecrement())
        canvas.control._edge_part_selected.assert_not_called()

    def test_locked_surface_refuses_keyboard_activation(self):
        canvas = self.canvas()
        canvas.locked = True
        self.assertFalse(canvas.accessibilityPerformPress())
        canvas.control._edge_part_selected.assert_not_called()
        canvas.control._edge_path_edited.assert_not_called()

    def test_page_keys_reach_each_display_without_a_pointer(self):
        canvas = self.canvas()
        canvas.computer, canvas.display = "this", "0"
        canvas.read_only = True
        canvas.map_frames = lambda: [("this", "0", "Main", None), ("this", "1", "Second", None)]
        canvas.keyDown_(self.event(121))
        canvas.control._zone_notch_display_changed.assert_called_once_with("1")

    def test_saved_short_and_multi_edge_zones_are_exact_targets(self):
        canvas = self.canvas()
        canvas.document["zones"] = [dict(id="short", computer="this", display="0",
            path=[dict(side="left", span=[.1, .12])]),
            dict(id="multi", computer="this", display="0", path=[dict(side="top", span=[.9, 1]),
                                                                    dict(side="right", span=[0, .2])])]
        for index, zone in enumerate(canvas.document["zones"], 17):
            canvas.keyboard_index = index
            canvas.select_keyboard_target()
            self.assertEqual(canvas.selected_zone, zone["id"])
            self.assertEqual(canvas.keyboard_path, zone["path"])
        canvas.control._edge_path_edited.assert_not_called()
        canvas.control._clear_painted_zones.assert_not_called()

    def test_occupied_third_retains_all_exact_saved_segments_before_resize(self):
        canvas = self.canvas()
        zone = dict(id="multi", computer="this", display="0", path=[dict(side="top", span=[.8, 1]),
                                                                      dict(side="left", span=[.1, .2])])
        canvas.document["zones"] = [zone]
        canvas._zone_at.return_value = zone
        canvas.select_keyboard_target()
        self.assertEqual(canvas.keyboard_path, zone["path"])
        self.assertEqual(canvas.keyboard_piece, 1)
        canvas.adjust_keyboard_span(1)
        self.assertEqual(canvas.keyboard_path[0], zone["path"][0])
        self.assertEqual(canvas.keyboard_path[1]["span"], [.1, .21])
        canvas.activate_keyboard_target()
        canvas.control._edge_path_edited.assert_called_once_with(
            "this", "0", canvas.keyboard_path, False, replace_id="multi")

    def test_range_drafts_adjust_one_percent_and_apply_once_on_return(self):
        canvas = self.canvas()
        canvas.select_keyboard_target()
        canvas.keyDown_(self.event(124, 1))
        self.assertAlmostEqual(canvas.keyboard_path[0]["span"][1], .3433)
        canvas.keyDown_(self.event(124, 2))
        self.assertEqual(canvas.keyboard_path[0]["span"][0], .01)
        canvas.control._edge_path_edited.assert_not_called()
        canvas.keyDown_(self.event(36))
        canvas.control._edge_path_edited.assert_called_once_with("this", "0", canvas.keyboard_path, False)

    def test_drawing_can_append_and_edit_another_edge_before_commit(self):
        canvas = self.canvas()
        canvas.tool = "draw"
        canvas.select_keyboard_target()
        canvas.keyDown_(self.event(36, 4))
        self.assertEqual(len(canvas.keyboard_path), 2)
        self.assertEqual(canvas.keyboard_piece, 1)
        canvas.keyDown_(self.event(124, 1))
        canvas.keyDown_(self.event(123, 4))
        self.assertEqual(canvas.keyboard_piece, 0)
        canvas.control._edge_path_edited.assert_not_called()
        canvas.keyDown_(self.event(36))
        canvas.control._edge_path_edited.assert_called_once_with("this", "0", canvas.keyboard_path, False)

    def test_each_tool_applies_only_on_activation(self):
        # Clear removes the drawing; Reset restores the default crossing zones.
        for tool in ("paint", "draw", "erase", "reset", "clear"):
            with self.subTest(tool=tool):
                canvas = self.canvas()
                canvas.tool = tool
                canvas.keyDown_(self.event(124))
                canvas.control._edge_path_edited.assert_not_called()
                canvas.control._clear_painted_zones.assert_not_called()
                canvas.control._clear_drawing_from_map.assert_not_called()
                canvas.keyDown_(self.event(36))
                if tool == "reset":
                    canvas.control._clear_painted_zones.assert_called_once()
                elif tool == "clear":
                    canvas.control._clear_drawing_from_map.assert_called_once_with(canvas.computer)
                else:
                    canvas.control._edge_path_edited.assert_called_once_with(
                        "this", "0", canvas.keyboard_path, tool == "erase")

    def test_corner_and_notch_tools_commit_or_remove_only_on_activation(self):
        for target in (12, 16):
            for tool in ("paint", "draw", "erase"):
                with self.subTest(target=target, tool=tool):
                    canvas = self.canvas()
                    canvas.keyboard_index, canvas.tool = target, tool
                    canvas.select_keyboard_target()
                    canvas.control._edge_action_changed.assert_not_called()
                    canvas.control._remove_edge_selection.assert_not_called()
                    canvas.activate_keyboard_target()
                    if tool == "erase":
                        canvas.control._remove_edge_selection.assert_called_once()
                    else:
                        canvas.control._edge_action_changed.assert_called_once_with(None)

    def test_mouse_interaction_discards_draft_before_any_hit_test(self):
        canvas = self.canvas()
        canvas.select_keyboard_target()
        canvas.adjust_keyboard_span(1)
        canvas._point = lambda event: (0, 0)
        canvas.map_frames = lambda: []
        canvas.mouseDown_(None)
        self.assertEqual(canvas.keyboard_path, [])
        self.assertFalse(canvas.activate_keyboard_target())
        canvas.control._edge_path_edited.assert_not_called()

    def test_refresh_discards_external_and_context_changes_but_preserves_own_commit(self):
        for external, committing, other_display in ((True, False, False), (True, True, False),
                                                  (False, False, True)):
            with self.subTest(external=external, committing=committing, other_display=other_display):
                canvas = self.canvas()
                canvas.select_keyboard_target()
                canvas.adjust_keyboard_span(1)
                draft = list(canvas.keyboard_path)
                canvas.keyboard_committing = committing
                document = desk_zones.empty()
                if external:
                    document = desk_zones.paint(document, "this", "0", [dict(side="top", span=[.1, .2])],
                                               None, zone_id="external")
                canvas.map_frames = mock.Mock()
                canvas.screen_locked = mock.Mock(return_value=False)
                canvas.place_padlocks = mock.Mock()
                canvas.refresh(document, "this", "1" if other_display else "0", read_only=False,
                               corners=[], has_notch=True, notch_on=False, runtime_paths=[], display_label="Main")
                self.assertEqual(canvas.keyboard_path, draft if committing else [])
                self.assertEqual(canvas.keyboard_ready, committing)

    def test_saved_zone_resize_replaces_only_that_zone_when_confirmed(self):
        canvas = self.canvas()
        canvas.document["zones"] = [dict(id="short", computer="this", display="0",
                                        path=[dict(side="left", span=[.1, .12])])]
        canvas.keyboard_index = 17
        canvas.select_keyboard_target()
        canvas.keyDown_(self.event(124, 1))
        self.assertEqual(canvas.document["zones"][0]["path"][0]["span"], [.1, .12])
        canvas.keyDown_(self.event(36))
        canvas.control._edge_path_edited.assert_called_once_with(
            "this", "0", canvas.keyboard_path, False, replace_id="short")

    def test_saved_zone_replacement_is_atomic_and_keeps_its_identifier(self):
        from core import desk_zones
        from mac_app import pages
        event = object()
        cls = load_class("kvm_bridge_app.py", "ControlWindow", {"_edge_path_edited"},
                         {"pages": pages, "uuid": uuid, "tr": lambda text: text,
                          "crossing_state": SimpleNamespace(set_zone_document=event)})
        control = cls()
        original = desk_zones.empty()
        original["zones"] = [dict(id="short", computer="this", display=None,
                                  path=[dict(side="left", span=[.1, .12])], job=None),
                             dict(id="other", computer="other", display="0",
                                  path=[dict(side="right", span=[.2, .4])], job=None)]
        control._local_zone_document = lambda: original
        control._zone_notch_exclusion = lambda *_: (None, None)
        control._selected_zone_job = lambda: None
        control._profile_event = mock.Mock()
        control._say = mock.Mock()
        control._edge_path_edited("this", "0", [dict(side="left", span=[.11, .13])], False,
                                  replace_id="short")
        control._profile_event.assert_called_once()
        written = control._profile_event.call_args.args[1]
        self.assertEqual(next(zone for zone in written["zones"] if zone["id"] == "short")["path"],
                         [dict(side="left", span=[.11, .13])])
        self.assertIsNone(next(zone for zone in written["zones"] if zone["id"] == "short")["display"])
        self.assertTrue(any(zone["id"] == "other" for zone in written["zones"]))
        self.assertEqual(original["zones"][0]["path"][0]["span"], [.1, .12])

    def test_disabled_ruler_refuses_actions_and_reports_bounds(self):
        cls = load_class("widgets.py", "_RulerView", {
            "accessibilityPerformIncrement", "accessibilityPerformDecrement",
            "accessibilityMinValue", "accessibilityMaxValue",
        }, {})
        ruler = cls()
        ruler.owner = SimpleNamespace(enabled=False, low=0, high=100, nudge=mock.Mock())
        self.assertEqual(ruler.accessibilityMinValue(), 0)
        self.assertEqual(ruler.accessibilityMaxValue(), 100)
        self.assertFalse(ruler.accessibilityPerformIncrement())
        self.assertFalse(ruler.accessibilityPerformDecrement())
        ruler.owner.nudge.assert_not_called()
        ruler.owner.enabled = True
        self.assertTrue(ruler.accessibilityPerformIncrement())
        ruler.owner.nudge.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
