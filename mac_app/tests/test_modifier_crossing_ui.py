import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

import config
from settings_store import SettingsError, config_to_raw


class ModifierCrossingControls(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "kvm_bridge_app.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "_set_crossing_modifier")
        method.decorator_list = []
        namespace = dict(replace=replace, config_to_raw=config_to_raw, SettingsError=SettingsError,
                         config_module=config, tr=str)
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        self.save_choice = namespace["_set_crossing_modifier"]
        self.control = SimpleNamespace(controller=mock.Mock(cfg=config.Config("", 24820, "")),
                                       settings_store=mock.Mock(), crossing_modifier_choice=SimpleNamespace(value="shift"),
                                       _say=mock.Mock())

    def test_selection_saves_and_updates_the_controller(self):
        control = self.control
        control.settings_store.save.side_effect = config.parse_config
        self.save_choice(control, "shift")
        saved = control.settings_store.save.call_args.args[0]
        self.assertEqual(saved["crossing_modifier"], "shift")
        self.assertEqual(control.controller.update_config.call_args.args[0].crossing_modifier, "shift")

    def test_failed_save_restores_the_previous_choice(self):
        control = self.control
        with mock.patch.object(control.settings_store, "save", side_effect=OSError("synthetic failure")):
            self.save_choice(control, "shift")
        self.assertEqual(control.crossing_modifier_choice.value, "")
        self.assertEqual(control.controller.cfg.crossing_modifier, "")
