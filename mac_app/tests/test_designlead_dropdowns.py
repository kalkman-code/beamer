"""Pure coverage of the full proposal inventory and the time-field replacement."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock
from dropdown_choices import REPLACEMENTS, is_time_choices, mac_rows, parse_time, presentation


class DropdownReplacementTests(unittest.TestCase):
    def choose_method(self):
        path = Path(__file__).resolve().parents[1] / "inline_choice.py"
        tree = ast.parse(path.read_text())
        node = next(item for cls in tree.body if isinstance(cls, ast.ClassDef) for item in cls.body
                    if isinstance(item, ast.FunctionDef) and item.name == "choose")
        node.decorator_list = []
        namespace = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
        return namespace["choose"]

    def test_button_selection_sends_one_existing_action_and_respects_disabled_items(self):
        state = mock.Mock()
        state.isEnabled.return_value = True
        state.numberOfItems.return_value = 2
        state.itemAtIndex_.return_value.isEnabled.return_value = True
        state.action.return_value = "fire:"
        owner = SimpleNamespace(state=state)
        self.choose_method()(owner, 1)
        state.selectItemAtIndex_.assert_called_once_with(1)
        state.sendAction_to_.assert_called_once_with("fire:", state.target())
        state.reset_mock()
        state.itemAtIndex_.return_value.isEnabled.return_value = False
        self.choose_method()(owner, 1)
        state.selectItemAtIndex_.assert_not_called()
        state.sendAction_to_.assert_not_called()

    def test_selection_without_an_action_stays_inert(self):
        state = mock.Mock()
        state.isEnabled.return_value = True
        state.numberOfItems.return_value = 2
        state.itemAtIndex_.return_value.isEnabled.return_value = True
        state.action.return_value = None
        owner = SimpleNamespace(state=state)
        self.choose_method()(owner, 0)
        state.selectItemAtIndex_.assert_called_once_with(0)
        state.sendAction_to_.assert_not_called()

    def test_all_proposal_rows_have_descriptions_and_actions(self):
        self.assertEqual(len(REPLACEMENTS), 96)
        self.assertEqual(len(mac_rows()), 80)
        self.assertEqual(sum("Windows" in row[2] for row in REPLACEMENTS), 61)
        for row in mac_rows():
            self.assertTrue(row[5] and row[6], row)
            description, action = presentation(row[1])
            self.assertTrue(description and action)

    def test_only_desk_header_and_capture_consent_use_native_dropdowns_outside_adapter(self):
        root = Path(__file__).resolve().parents[1]
        native_headers = []
        consent_pickers = []
        source_consent_pickers = []
        for path in root.glob("*.py"):
            if path.name == "inline_choice.py":
                continue
            tree = ast.parse(path.read_text())
            header = next((node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                           and node.name == "_mount_crossing_header_controls"), None)
            header_nodes = set(ast.walk(header)) if header is not None else set()
            consent = next((node for owner in tree.body
                            if isinstance(owner, ast.ClassDef) and owner.name == "ScreenViewCapture"
                            for node in owner.body if isinstance(node, ast.FunctionDef)
                            and node.name == "_choose_display"), None)
            consent_nodes = set(ast.walk(consent)) if consent is not None else set()
            source_consent = next((node for owner in tree.body
                                   if isinstance(owner, ast.ClassDef) and owner.name == "_MacConsent"
                                   for node in owner.body if isinstance(node, ast.FunctionDef)
                                   and node.name == "choose_display"), None)
            source_consent_nodes = set(ast.walk(source_consent)) if source_consent is not None else set()
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "alloc" and isinstance(node.func.value, ast.Attribute)
                        and node.func.value.attr == "NSPopUpButton"):
                    if path.name == "screen_view_capture.py" and node in consent_nodes:
                        consent_pickers.append(node)
                        continue
                    if path.name == "screen_view_source.py" and node in source_consent_nodes:
                        source_consent_pickers.append(node)
                        continue
                    self.assertEqual(path.name, "kvm_bridge_app.py")
                    self.assertIn(node, header_nodes)
                    native_headers.append(node)
        self.assertEqual(len(native_headers), 0)
        self.assertEqual(len(consent_pickers), 1)
        self.assertEqual(len(source_consent_pickers), 1)
        for path in (root / "tests").glob("test_design*.py"):
            ast.parse(path.read_text())

    def test_local_time_uses_a_field_with_bounds_instead_of_1440_buttons(self):
        choices = [(n, f"{n // 60:02}:{n % 60:02}") for n in range(1440)]
        self.assertTrue(is_time_choices(choices))
        self.assertEqual(parse_time("00:00"), 0)
        self.assertEqual(parse_time("23:59"), 1439)
        self.assertEqual(parse_time(" 09:05 "), 545)
        for value in ("24:00", "12:60", "-1:30", "nine", "10:30:00"):
            with self.assertRaises(ValueError):
                parse_time(value)


if __name__ == "__main__":
    unittest.main()
