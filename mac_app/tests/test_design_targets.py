"""The Design page's crossing targets follow the machines and ways the Crossing page has now."""
import ast
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pages
from core import peerlist, ways as core_ways

ROOT = Path(__file__).resolve().parents[2]
PEER = "BBBBBBBBBBBBBBBBBBBBBA"
OTHER = "CCCCCCCCCCCCCCCCCCCCCA"


def settings(*peers):
    return {"peers": [{"id": ident, "name": name, "token": f"t{ident[:2]}", "host": "h", "port": 24820,
                       "side": side, "ways": {"edge": True, "thirds": [], "edges": [], "corner": False,
                                              "corners": [], "notch": False}}
                      for ident, name, side in peers], "zones": []}


class DesignTargetChoicesTests(unittest.TestCase):
    def test_every_configured_crossing_is_a_target_after_all_crossings(self):
        choices, mapping = pages.design_target_choices(settings((PEER, "Desk", "right")))
        keys = [key for key, _title in choices]
        self.assertEqual(keys[0], "default")
        self.assertNotIn("shortcut", keys)
        self.assertEqual(mapping[f"crossing:{PEER}:edge:right"], (PEER, "edge:right"))

    def test_a_new_machine_or_a_changed_side_changes_the_choices(self):
        before, _ = pages.design_target_choices(settings((PEER, "Desk", "right")))
        added, mapping = pages.design_target_choices(settings((PEER, "Desk", "right"), (OTHER, "Lap", "left")))
        moved, _ = pages.design_target_choices(settings((PEER, "Desk", "left")))
        self.assertNotEqual(before, added)
        self.assertIn(f"crossing:{OTHER}:edge:left", mapping)
        self.assertNotEqual(before, moved)


def load_methods(names):
    tree = ast.parse((ROOT / "mac_app/kvm_bridge_app.py").read_text(encoding="utf-8"))
    body = [item for node in tree.body if isinstance(node, ast.ClassDef) for item in node.body
            if isinstance(item, ast.FunctionDef) and item.name in names]
    if {item.name for item in body} != set(names):
        raise AssertionError(f"kvm_bridge_app.py has no {sorted(set(names) - {item.name for item in body})}")
    for item in body:
        item.decorator_list = []
    namespace = {"pages": pages}
    exec(compile(ast.Module(body=body, type_ignores=[]), "kvm_bridge_app.py", "exec"), namespace)
    return namespace


class RefreshDesignTargetsTests(unittest.TestCase):
    def window(self, current):
        select = SimpleNamespace(choices=[("default", "All crossings without a custom design")],
                                 value="default")
        window = SimpleNamespace(
            design_target_select=select, _design_target_map={"default": (None, None)},
            _design_target=(None, None), settings_store=SimpleNamespace(current=lambda: current["now"]),
            _rebuild_design_target_select=mock.Mock(), _design_target_changed=mock.Mock(),
            _refresh_design_target_header=mock.Mock(),
            # The Design page is built lazily since 944553db9; the refresh skips an unbuilt page.
            pages={"design": object()})
        window._design_target_choices = lambda: pages.design_target_choices(current["now"])
        methods = load_methods({"_refresh_design_targets"})
        window._refresh_design_targets = methods["_refresh_design_targets"].__get__(window)
        return window

    def test_a_changed_crossing_list_rebuilds_the_selector_and_remaps_the_targets(self):
        current = {"now": settings()}
        window = self.window(current)
        window._refresh_design_targets()
        window._rebuild_design_target_select.assert_not_called()
        current["now"] = settings((PEER, "Desk", "right"))
        window._refresh_design_targets()
        window._rebuild_design_target_select.assert_called_once()
        self.assertIn(f"crossing:{PEER}:edge:right", window._design_target_map)
        window._design_target_changed.assert_not_called()
        window._refresh_design_target_header.assert_called_once_with("default")

    def test_renaming_a_preserved_target_refreshes_its_compact_chip_without_reloading_controls(self):
        current = {"now": settings((PEER, "Desk", "right"))}
        window = self.window(current)
        selected = f"crossing:{PEER}:edge:right"
        window.design_target_select.value = selected
        window.design_target_select.choices = pages.design_target_choices(current["now"])[0]
        current["now"] = settings((PEER, "Studio", "right"))
        window._refresh_design_targets()
        self.assertEqual(window.design_target_select.value, selected)
        window._refresh_design_target_header.assert_called_once_with(selected)
        window._design_target_changed.assert_not_called()

    def test_a_target_that_no_longer_exists_falls_back_to_the_default(self):
        current = {"now": settings((PEER, "Desk", "right"))}
        window = self.window(current)
        window._design_target_map[f"crossing:{PEER}:edge:right"] = (PEER, "edge:right")
        window.design_target_select.value = f"crossing:{PEER}:edge:right"
        window.design_target_select.choices = pages.design_target_choices(current["now"])[0]
        current["now"] = settings()
        window._refresh_design_targets()
        self.assertEqual(window.design_target_select.value, "default")
        window._design_target_changed.assert_called_once_with("default")


if __name__ == "__main__":
    unittest.main()
