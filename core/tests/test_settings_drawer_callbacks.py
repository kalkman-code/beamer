"""Exercise real drawer callbacks without loading Qt."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock


def method(filename, class_name, name, **namespace):
    path = Path(__file__).resolve().parents[2] / "win_app" / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    node = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace.setdefault("motion", SimpleNamespace(should_animate=lambda _register: False))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


class SettingsDrawerCallbackTests(unittest.TestCase):
    def test_closure_clears_the_inspector_and_cancels_outgoing_recorders(self):
        window = SimpleNamespace(features_page=object(), _cancel_outgoing_capability_recorders=mock.Mock(),
                                 _set_inspector_source=mock.Mock(), _run_previews=mock.Mock())
        callback = method("kvm_bridge_win.py", "WindowsApplication", "_feature_page_selected")
        callback(window, None)
        window._cancel_outgoing_capability_recorders.assert_called_once_with(window.features_page, None)
        window._set_inspector_source.assert_called_once_with("", "features")
        window._run_previews.assert_called_once_with()

    def test_reopening_the_same_row_restores_its_inspector_once(self):
        ledger = SimpleNamespace(_active_capability=SimpleNamespace(key="desktop-actions"),
                                 _sheet_open=False, _drawer_key="desktop-actions", _narrow=False, inline_rows=False,
                                 _on_select=mock.Mock(), _apply_pane_visibility=mock.Mock(),
                                 _adapt_timer=mock.Mock(), _schedule_adapt=mock.Mock(), register=mock.Mock())
        open_sheet = method("feature_ledger.py", "CapabilityLedgerPage", "_open_sheet",
                            Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=0)))
        open_sheet(ledger)
        self.assertTrue(ledger._sheet_open)
        ledger._on_select.assert_called_once_with("desktop-actions")
        open_sheet(ledger)
        ledger._on_select.assert_called_once_with("desktop-actions")

    def test_selecting_another_row_after_closure_does_not_notify_twice(self):
        first = SimpleNamespace(key="desktop-actions", title="Actions", scope="Local", outcome="Move", description="Move",
                                specimen="crossing", sample=lambda: "", specimen_values=lambda: {}, controls=object())
        other = SimpleNamespace(**{**vars(first), "key": "crossing-overview"})
        ledger = mock.Mock()
        ledger.inline_rows = False
        ledger._active_capability = first
        ledger._drawer_key = first.key
        ledger._sheet_open = ledger._narrow = ledger._selection_reveal = False
        ledger._detail_rows = []
        ledger._records = []
        ledger.register._mouse_selection = False
        ledger.detail_content_layout.count.return_value = 0
        activate = method("feature_ledger.py", "CapabilityLedgerPage", "_activate_current",
                          Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=0)),
                          Capability=SimpleNamespace, tr=lambda text: text)
        ledger.register.currentItem.return_value.data.return_value = other
        activate(ledger)
        ledger._on_select.reset_mock()
        ledger.register.currentItem.return_value.data.return_value = first
        activate(ledger)
        method("feature_ledger.py", "CapabilityLedgerPage", "_open_sheet",
               Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=0)))(ledger)
        ledger._on_select.assert_called_once_with(first.key)


if __name__ == "__main__":
    unittest.main()
