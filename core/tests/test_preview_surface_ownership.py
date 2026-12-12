"""Exercise canvas ownership methods without importing a native GUI framework."""

import ast
import gc
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

from core import design_policy


def canvas_class(source=None):
    path = Path(__file__).resolve().parents[2] / "mac_app" / "effects_overlay.py"
    tree = ast.parse(path.read_text() if source is None else source)
    canvas = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "EffectsCanvas")
    methods = [node for node in canvas.body if isinstance(node, ast.FunctionDef)
               and node.name in ("drawRect_", "viewWillMoveToWindow_")]

    class NativeView:
        __slots__ = ("__dict__",)

        def bounds(self):
            return SimpleNamespace(size=SimpleNamespace(width=80, height=40))

        def window(self):
            return None

        def viewWillMoveToWindow_(self, window):
            pass

    namespace = dict(design_policy=design_policy, time=time,
                     AppKit=SimpleNamespace(NSGraphicsContext=SimpleNamespace(currentContext=lambda: mock.Mock())),
                     objc=SimpleNamespace(super=super))
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), namespace)
    cls = type("EffectsCanvas", (NativeView,), dict(__slots__=(), **{
        node.name: namespace[node.name] for node in methods}))
    namespace["EffectsCanvas"] = cls
    return cls


class PreviewSurfaceOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.pool = design_policy.SurfacePool()
        self.patch = mock.patch.object(design_policy, "SURFACES", self.pool)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.view = canvas_class()()
        self.view.painter = lambda *_args: None

    def test_nonweak_view_draws_and_reuses_its_reservation(self):
        with self.assertRaises(TypeError):
            weakref.ref(self.view)
        self.view.drawRect_(None)
        self.assertIsNotNone(self.view.painter)
        self.assertEqual(self.pool.used, 102400)
        self.view.drawRect_(None)
        self.assertEqual(self.pool.used, 102400)

    def test_view_destruction_releases_the_lease_without_pool_retention(self):
        self.view.drawRect_(None)
        self.assertEqual(self.pool.used, 102400)
        del self.view
        gc.collect()
        self.assertEqual(self.pool.used, 0)

    def test_detach_releases_and_reattached_drawing_can_reserve_again(self):
        self.view.drawRect_(None)
        self.assertEqual(self.pool.used, 102400)
        self.view.viewWillMoveToWindow_(None)
        self.assertEqual(self.pool.used, 0)
        self.view.drawRect_(None)
        self.assertEqual(self.pool.used, 102400)

    def test_drawing_failure_releases_and_disables_without_escaping(self):
        def fail(*_args):
            raise design_policy.RenderLimit("synthetic drawing failure")
        self.view.painter = fail
        self.view.drawRect_(None)
        self.assertIsNone(self.view.painter)
        self.assertEqual(self.view.frame_budget.rate, 0)
        self.assertEqual(self.pool.used, 0)
        self.view.drawRect_(None)

    def test_reservation_failure_leaves_other_owners_accounted(self):
        owner = design_policy.SurfaceLease([(2048, 2048, 1, 2)])
        self.view.drawRect_(None)
        self.assertIsNone(self.view.painter)
        self.assertEqual(self.view.frame_budget.rate, 0)
        self.assertEqual(self.pool.used, 33554432)
        del owner
        gc.collect()
        self.assertEqual(self.pool.used, 0)


if __name__ == "__main__":
    unittest.main()
