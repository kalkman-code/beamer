import ast
import copy
from pathlib import Path
from types import MethodType, SimpleNamespace
import threading
import unittest
from core.tests import waiting


SOURCE = Path(__file__).resolve().parents[2] / "win_app" / "kvm_bridge_win.py"


def application_method(name, namespace):
    tree = ast.parse(SOURCE.read_text())
    function = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    function = copy.deepcopy(function)
    function.decorator_list = []
    function.returns = None
    for argument in (*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs):
        argument.annotation = None
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[name]


class CrossingLockOrderTests(unittest.TestCase):
    def test_actual_carry_persists_under_settings_lock_and_notifies_after_release(self):
        settings_lock, responder_lock = threading.RLock(), threading.RLock()
        calls = []

        def notify(name):
            def invoke(*args, **kwargs):
                self.assertFalse(settings_lock._is_owned(), name)
                with responder_lock:
                    calls.append(name)
            return invoke

        def write(*args):
            self.assertTrue(settings_lock._is_owned())
            calls.append("write")

        namespace = {"app_config": SimpleNamespace(SETTINGS_LOCK=settings_lock, write_settings=write),
                     "copy": copy, "OWN_PLATFORM": "windows",
                     "replace": lambda value, **changes: SimpleNamespace(**{**vars(value), **changes})}
        carry = application_method("_carry_crossing", namespace)
        settings = {"peers": [], "zones": [], "layout": {}, "virtual_desktops": {}}
        current = SimpleNamespace(virtual_desktops={}, design_set_at=0, design_by="")
        owner = SimpleNamespace(config_path=None, _config=current,
            local_actions=SimpleNamespace(config={"old": True}, replace=notify("replace actions")),
            bridge=SimpleNamespace(local_zone_runtime_changed=SimpleNamespace(emit=notify("emit"))),
            sender=SimpleNamespace(update_config=notify("sender config"), refresh=notify("sender refresh")),
            server=SimpleNamespace(peers_changed=notify("responder peers"), rearm=notify("responder rearm")),
            _configure_shake=notify("shake"), _carry_desk=notify("desk"),
            _refresh_tray_profiles=notify("tray"), isVisible=lambda: False)
        outcome = {"changed": True, "settings": settings, "tell": [],
                   "send_picture": False, "forward_picture": False}
        ready, read_settings = threading.Event(), threading.Event()
        completed = []

        def responder():
            with responder_lock:
                ready.set()
                read_settings.wait(2)
                with settings_lock:
                    completed.append(True)

        thread = threading.Thread(target=responder)
        thread.start()
        self.assertTrue(waiting.happened(ready))
        try:
            with settings_lock:
                read_settings.set()
                carry(owner, outcome, phase="persist")
                self.assertEqual(calls, ["write"])
            carry(owner, outcome, phase="notify")
        finally:
            read_settings.set()
            waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(completed, [True])
        self.assertIn("responder peers", calls)
        self.assertIn("sender refresh", calls)
        self.assertIn("emit", calls)

    def test_every_lexically_locked_carry_call_is_persistence_only(self):
        findings = []

        def visit(node, locked=False):
            if isinstance(node, ast.With):
                locked = locked or any(ast.unparse(item.context_expr) == "app_config.SETTINGS_LOCK" for item in node.items)
            if (locked and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_carry_crossing"):
                phase = next((keyword.value for keyword in node.keywords if keyword.arg == "phase"), None)
                if not isinstance(phase, ast.Constant) or phase.value != "persist":
                    findings.append(node.lineno)
            for child in ast.iter_child_nodes(node):
                visit(child, locked)

        visit(ast.parse(SOURCE.read_text()))
        self.assertEqual(findings, [])

    def test_crossing_event_callbacks_use_a_frozen_observation(self):
        lock = threading.RLock()
        live = {"one"}
        gone = {"two"}

        def observe(values):
            def query(peer):
                self.assertFalse(lock._is_owned())
                return peer in values
            return query

        event_args = application_method("_crossing_event_args", {
            "app_config": SimpleNamespace(CROSSING_PLATFORM="windows"),
            "time": SimpleNamespace(time=lambda: 1)})
        owner = SimpleNamespace(_peer_entries=[{"id": "one"}, {"id": "two"}],
            _live=observe(live), _gone=observe(gone), _layout_capable=lambda: {"one", "two"})
        snapshot = event_args(owner)
        live.clear()
        gone.clear()
        with lock:
            self.assertTrue(snapshot["live"]("one"))
            self.assertTrue(snapshot["gone"]("two"))
            self.assertFalse(snapshot["live"]("two"))

    def test_no_responder_observation_is_nested_in_a_settings_transaction(self):
        forbidden = {"_peer_caps", "_layout_capable", "_crossing_event_args", "_live", "_gone"}
        tree = ast.parse(SOURCE.read_text())
        findings = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.With) and any(ast.unparse(item.context_expr) == "app_config.SETTINGS_LOCK"
                                                  for item in node.items)):
                findings.extend(call.lineno for call in ast.walk(node)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in forbidden)
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
