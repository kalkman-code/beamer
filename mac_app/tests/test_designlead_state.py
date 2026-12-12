"""Pure UA-04 against the production page-change callback and config parser."""

import ast
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import config
import pages
from core import custom_colours
from design_page_model import DesignSelection, TRIGGERS


def method(name, **environment):
    tree = ast.parse((Path(__file__).resolve().parents[1] / "kvm_bridge_app.py").read_text())
    node = next(item for cls in tree.body if isinstance(cls, ast.ClassDef) for item in cls.body
                if isinstance(item, ast.FunctionDef) and item.name == name)
    node.decorator_list = []
    namespace = {"pages": pages, "tr": lambda text: text, **environment}
    exec(compile(ast.Module(body=[node], type_ignores=[]), name, "exec"), namespace)
    return namespace[name]


class StudioStateTests(unittest.TestCase):
    def test_two_appearance_controls_share_a_value_without_sharing_a_view(self):
        window = SimpleNamespace(appearance_select=SimpleNamespace(value="system"),
            design_appearance_select=SimpleNamespace(value="system"),
            _apply_appearance=mock.Mock(), _changed=mock.Mock())
        method("_appearance_chosen")(window, "dark")
        self.assertEqual(window.appearance_select.value, "dark")
        self.assertEqual(window.design_appearance_select.value, "dark")
        window._apply_appearance.assert_called_once_with("dark")
        window._changed.assert_called_once()

    def test_target_header_does_not_call_the_removed_catalogue_disclosure(self):
        window = mock.MagicMock()
        window._design_target = (None, None)
        window.style_for_select.value = "crossing"
        window.settings_store.current.return_value = {"crossing": {}}
        window.glow_style_select = SimpleNamespace(entries=[])
        method("_refresh_design_target_header")(window, "default")
        window.design_target_select.view.setAccessibilityHelp_.assert_called_with("All crossings without a custom design")

    def test_colour_and_trigger_survive_leave_and_return_without_opening_writes(self):
        gradient = custom_colours.make(["#123456", "#fedcba"], 45)
        selection = DesignSelection(gradient, "ocean")
        selection.select_trigger("switch")
        before = selection.save({"glow_style": "glow"})
        # _select_page leaves the moment value in its existing control; no reload on return.
        callback = method("_design_moment_changed")
        fake = SimpleNamespace(_close_design_catalogue=lambda: None, _design_target=(None, None),
            design_custom_row=SimpleNamespace(isHidden=lambda: True),
            design_target_header=SimpleNamespace(isHidden=lambda: True), _reflect=lambda: None)
        callback(fake, selection.trigger)
        self.assertEqual(selection.trigger, "switch")
        self.assertEqual(selection.save({"glow_style": "glow"}), before)
        window = mock.MagicMock()
        window.page = "design"
        window.pages = {"app": mock.Mock(), "design": mock.Mock()}
        window.design_sections = []
        window.design_primary_section = None
        window.capability_ledgers = {}
        window.crossing_ledger.rows = {}
        window.style_for_select.value = selection.trigger
        window.glow_colour_select.value = selection.crossing_colour
        window.shortcut_colour_select.value = selection.shortcut_colour
        select_page = method("_select_page", AppKit=SimpleNamespace(NSView=type("NativeView", (), {}),
            NSLayoutConstraint=SimpleNamespace(deactivateConstraints_=mock.Mock(), activateConstraints_=mock.Mock())))
        select_page(window, "app")
        select_page(window, "design")
        self.assertEqual(window.style_for_select.value, "switch")
        self.assertEqual(window.glow_colour_select.value, gradient)
        self.assertEqual(window.shortcut_colour_select.value, "ocean")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic-config.json"
            raw = {"host": "synthetic.invalid", "port": 24820, "auth_token": "synthetic-only",
                   "crossing": before}
            path.write_text(json.dumps(raw))
            loaded = config.load_config(path)
            self.assertEqual(loaded.crossing["glow_colour"], gradient)
            self.assertEqual(loaded.crossing["shortcut_colour"], "ocean")

    def test_all_three_triggers_are_named_and_explained(self):
        self.assertEqual([name for _key, name, *_ in TRIGGERS], ["Crossing", "Shortcut", "Shake"])
        self.assertTrue(all(sentence.endswith(".") and symbol for _key, _name, sentence, symbol in TRIGGERS))
        with self.assertRaises(ValueError):
            DesignSelection().select_trigger("unknown")

    def test_old_config_inherits_crossing_colour(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic-config.json"
            path.write_text(json.dumps({"host": "synthetic.invalid", "port": 24820,
                                        "auth_token": "synthetic-only"}))
            self.assertEqual(config.load_config(path).crossing["shortcut_colour"], "match")


if __name__ == "__main__":
    unittest.main()
