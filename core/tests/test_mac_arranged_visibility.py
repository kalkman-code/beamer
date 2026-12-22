"""Execute the visibility seam without importing a native framework."""

import ast
import gc
from pathlib import Path
from types import SimpleNamespace
import unittest
import weakref
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
KEY = "widgets.stack_fill"


class FakeObjc:
    """Associated objects keyed by the object itself, as the runtime keys them."""

    def __init__(self):
        self.associated = {}

    def setAssociatedObject(self, view, key, value):
        self.associated[(id(view), key)] = value

    def getAssociatedObject(self, view, key):
        return self.associated.get((id(view), key))


def load(path, name, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    selected = [node for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.Assign))
                and (getattr(node, "name", None) == name
                     or isinstance(node, ast.Assign) and any(
                         getattr(t, "id", None) in {"STACK_FILL", "STACK_FILL_PRIORITY_KEY"}
                         for t in node.targets))]
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROOT / path), "exec"), namespace)
    return namespace[name]


def visibility_helper(runtime):
    return load("mac_app/motion.py", "set_hidden_now",
                {"objc": runtime, "closed_rows": SimpleNamespace(bring_back=lambda _view: None)})


class ArrangedVisibilityTests(unittest.TestCase):
    def test_native_views_and_labels_do_not_keep_grid_layout_owners_alive(self):
        path = ROOT / "mac_app/widgets.py"
        selected = [node for node in ast.parse(path.read_text(encoding="utf-8")).body
                    if isinstance(node, ast.ClassDef) and node.name == "_CellLayout"]
        namespace = {"weakref": weakref, "_TileContent": type("TileContent", (), {})}
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
        mark = mock.Mock()
        mark.isHidden.return_value = True
        view = SimpleNamespace(setFrame_=mock.Mock(), selection_mark=mark,
                               selection_check=mock.Mock(), selection_size=16)
        content = SimpleNamespace(name=SimpleNamespace(view=mock.Mock()), chip=mock.Mock())
        owner = namespace["_CellLayout"](view, content)
        reference = weakref.ref(owner)
        self.assertIs(view._cell_layout(), owner)
        self.assertIs(content.name._cell_layout(), owner)
        del owner
        gc.collect()
        self.assertIsNone(reference())

    def test_ordinary_initially_hidden_view_registers_its_fill(self):
        runtime = FakeObjc()
        add = load("mac_app/widgets.py", "add", {
            "_WrappingButton": type("_WrappingButton", (), {}),
            "_width_cap": lambda _view: None, "objc": runtime, "motion": SimpleNamespace(STACK_FILL=KEY),
            "balanced_setting_view": lambda _parent, view: view,
            "AppKit": SimpleNamespace(NSLayoutPriorityDragThatCannotResizeWindow=490)})
        fill, parent, view = mock.Mock(), mock.Mock(), mock.Mock()
        view.isHidden.return_value = True
        parent.edgeInsets.return_value = SimpleNamespace(left=0, right=0)
        view.widthAnchor.return_value.constraintEqualToAnchor_constant_.return_value = fill
        add(parent, view)
        self.assertIs(runtime.getAssociatedObject(view, KEY), fill)
        fill.setActive_.assert_called_once_with(True)

    def test_hide_releases_only_the_registered_fill_tie(self):
        runtime = FakeObjc()
        hide = visibility_helper(runtime)
        fill, unrelated = mock.Mock(), mock.Mock()
        view = SimpleNamespace(setHidden_=mock.Mock(), constraints=lambda: [unrelated])
        runtime.setAssociatedObject(view, KEY, fill)
        hide(view, True)
        fill.setActive_.assert_called_once_with(False)
        view.setHidden_.assert_called_once_with(True)
        unrelated.setActive_.assert_not_called()

    def test_show_restores_fill_before_revealing_the_view(self):
        runtime = FakeObjc()
        hide = visibility_helper(runtime)
        operations = []
        parent = object()
        view = SimpleNamespace(superview=lambda: parent,
                               setHidden_=lambda hidden: operations.append(("hidden", hidden)))
        runtime.setAssociatedObject(
            view, KEY, SimpleNamespace(secondItem=lambda: parent,
                                       setActive_=lambda active: operations.append(("fill", active))))
        hide(view, False)
        self.assertEqual(operations, [("fill", True), ("hidden", False)])

    def test_detached_view_does_not_restore_its_old_fill(self):
        runtime = FakeObjc()
        hide = visibility_helper(runtime)
        fill = SimpleNamespace(secondItem=lambda: object(), setActive_=mock.Mock())
        view = SimpleNamespace(superview=lambda: None, setHidden_=mock.Mock())
        runtime.setAssociatedObject(view, KEY, fill)
        hide(view, False)
        fill.setActive_.assert_not_called()
        view.setHidden_.assert_called_once_with(False)

    def test_unregistered_views_keep_their_constraints(self):
        hide = visibility_helper(FakeObjc())
        view = SimpleNamespace(setHidden_=mock.Mock(), constraints=mock.Mock())
        hide(view, True)
        hide(view, False)
        self.assertEqual(view.setHidden_.call_args_list, [mock.call(True), mock.call(False)])
        view.constraints.assert_not_called()
