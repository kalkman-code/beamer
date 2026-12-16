"""Exercise callback ownership without importing AppKit."""

import ast
import gc
from pathlib import Path
from types import SimpleNamespace
import unittest
import weakref

from core.tests.test_crossing_follow_adapters import extract


class Target:
    def __init__(self, callback):
        self.callback = callback


class View:
    def __init__(self, target):
        self.target = weakref.ref(target)


class ActionButtonLifetimeTests(unittest.TestCase):
    def test_send_input_logs_missing_permissions_before_attempting_a_route(self):
        import logging
        from unittest.mock import Mock

        namespace = {"tr": lambda text: text}
        method = extract("mac_app/kvm_bridge_app.py", "ControlWindow", ("_send_input_to",), namespace)["_send_input_to"]
        logger = logging.getLogger(__name__)
        controller = SimpleNamespace(redirecting=False, input_ready=False, logger=logger,
                                     set_redirecting=Mock())
        window = SimpleNamespace(controller=controller, _say=Mock(), refresh=Mock(), _explain_capture=Mock())
        with self.assertLogs(logger, level="INFO") as logs:
            method(window, "private-peer")
        self.assertEqual([record.getMessage() for record in logs.records], [
            "crossing start method=menu edge=none",
            "crossing result=refused reason=permissions_missing",
        ])
        controller.set_redirecting.assert_not_called()

    def test_view_keeps_callback_until_the_view_is_released(self):
        path = Path(__file__).resolve().parents[2] / "mac_app/widgets.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        function = next(node for node in tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == "action_button")
        namespace = dict(
            callback_target=Target,
            Button=lambda _title, target, _action, **_options: SimpleNamespace(view=View(target)),
            objc=SimpleNamespace(setAssociatedObject=lambda view, _key, target: setattr(view, "owner", target)),
        )
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
        calls = []
        button = namespace["action_button"]("Send input", lambda: calls.append("sent"))
        view = button.view
        target = view.target
        del button
        gc.collect()
        self.assertIsNotNone(target(), "retaining the native view must retain its callback")
        target().callback()
        self.assertEqual(calls, ["sent"])
        del view
        gc.collect()
        self.assertIsNone(target(), "releasing the native view must release its callback")
