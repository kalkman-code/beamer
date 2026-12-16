"""Linux Beamer deletes its widgets before Python shuts down (1.6.0 Flatpak exit 139 on every close)."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[2] / "win_app" / "kvm_bridge_win.py"


def _tree():
    return ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))


def _function(tree, name):
    return next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name), None)


class FakeWidget:
    def __init__(self, events, name):
        self.events, self.name = events, name

    def deleteLater(self):
        self.events.append(("deleteLater", self.name))


def _run(platform, widgets=2, instance=True):
    function = _function(_tree(), "_delete_top_level_widgets")
    assert function is not None, "_delete_top_level_widgets is missing from win_app/kvm_bridge_win.py"
    events = []
    app = SimpleNamespace(topLevelWidgets=lambda: [FakeWidget(events, index) for index in range(widgets)])
    namespace = {
        "sys": SimpleNamespace(platform=platform),
        "QApplication": SimpleNamespace(instance=lambda: app if instance else None),
        "QCoreApplication": SimpleNamespace(
            sendPostedEvents=lambda receiver, event_type: events.append(("sendPostedEvents", receiver, event_type))),
        "QEvent": SimpleNamespace(Type=SimpleNamespace(DeferredDelete="DeferredDelete")),
        "LOGGER": SimpleNamespace(exception=lambda *args: events.append(("logged",))),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
    namespace["_delete_top_level_widgets"]()
    return events


class LinuxExitWidgetTests(unittest.TestCase):
    def test_linux_deletes_every_top_level_widget_then_flushes_deferred_deletes(self):
        self.assertEqual(_run("linux"), [
            ("deleteLater", 0), ("deleteLater", 1), ("sendPostedEvents", None, "DeferredDelete")])

    def test_other_platforms_and_a_missing_application_are_left_alone(self):
        for platform in ("win32", "darwin"):
            self.assertEqual(_run(platform), [], platform)
        self.assertEqual(_run("linux", instance=False), [])

    def test_a_failing_delete_is_logged_and_never_raised(self):
        function = _function(_tree(), "_delete_top_level_widgets")
        namespace = {
            "sys": SimpleNamespace(platform="linux"),
            "QApplication": SimpleNamespace(instance=lambda: SimpleNamespace(
                topLevelWidgets=lambda: (_ for _ in ()).throw(RuntimeError("boom")))),
            "QCoreApplication": None, "QEvent": None,
            "LOGGER": SimpleNamespace(exception=lambda *args: logged.append(args)),
        }
        logged = []
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), "exec"), namespace)
        namespace["_delete_top_level_widgets"]()
        self.assertEqual(len(logged), 1)

    def test_main_runs_it_after_the_application_quits_and_before_the_interpreter_exits(self):
        main = _function(_tree(), "main")
        lines = {}
        for node in ast.walk(main):
            if isinstance(node, ast.Try):
                for statement in node.finalbody:
                    for call in ast.walk(statement):
                        if isinstance(call, ast.Call):
                            target = ast.unparse(call.func)
                            lines.setdefault(target, []).append(call.lineno)
                            if target == "_run_exit_step" and len(call.args) >= 2:
                                lines.setdefault(ast.unparse(call.args[1]), []).append(call.lineno)
        self.assertEqual(len(lines.get("_delete_top_level_widgets", [])), 1,
                         "main()'s finally must call _delete_top_level_widgets once")
        self.assertLess(lines["application.quit"][0], lines["_delete_top_level_widgets"][0])
        release_lines = lines.get("release") or lines.get("instance_release", [])
        self.assertTrue(release_lines, "main()'s finally must release the instance lock")
        self.assertLess(lines["_delete_top_level_widgets"][0], release_lines[0])


if __name__ == "__main__":
    unittest.main()
