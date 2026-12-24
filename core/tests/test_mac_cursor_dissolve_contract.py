"""Execute the Mac cursor contracts with native fakes, without importing a Mac module."""

import ast
import logging
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from core import cursor_dissolve, design_policy, effects, portal_presentation
from core.tests import waiting


ROOT = Path(__file__).resolve().parents[2]


def definitions(path, names, namespace, class_name=None):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    if class_name is not None:
        tree = next(node for node in tree.body if getattr(node, "name", None) == class_name)
    nodes = [node for node in tree.body if getattr(node, "name", None) in names]

    class WithoutImports(ast.NodeTransformer):
        def visit_Import(self, node):
            return None

        def visit_ImportFrom(self, node):
            return None

    module = WithoutImports().visit(ast.Module(body=nodes, type_ignores=[]))
    exec(compile(ast.fix_missing_locations(module), path, "exec"), namespace)
    return namespace


class NativeCursor:
    def __init__(self):
        self.hidden = 0
        self.shown = threading.Event()
        self.show_status = 0

    def CGMainDisplayID(self):
        return 7

    def CGDisplayHideCursor(self, _display):
        self.hidden += 1
        self.shown.clear()
        return 0

    def CGDisplayShowCursor(self, _display):
        if self.show_status == 0:
            self.hidden -= 1
            self.shown.set()
        return self.show_status


class MacCursorContract(unittest.TestCase):
    def setUp(self):
        self.native = NativeCursor()
        self.snapshot = cursor_dissolve.Snapshot(2, 1, b"\xff\x00\x00\xff" * 2, (1, 0), 2)
        self.hiders = definitions("mac_app/pointer_hide.py", {"PointerHider"}, dict(
            Quartz=self.native, threading=threading, logging=logging,
            atexit=SimpleNamespace(register=lambda _: None), allow_background_hiding=lambda: None))
        self.desktop = definitions("mac_app/desktop_mac.py", {"hide_pointer", "show_pointer"}, dict(
            PointerHider=self.hiders["PointerHider"], _pointer_hiders={},
            _pointer_hide_lock=threading.Lock(), _require=lambda: self.native))
        self.overlay_type = definitions("mac_app/effects_overlay.py", {"EffectsOverlay"}, dict(
            effects=effects, cursor_dissolve=cursor_dissolve, design_policy=design_policy,
            player_view=portal_presentation.player_view,
            desktop_mac=SimpleNamespace(capture_pointer=lambda: self.snapshot,
                hide_pointer=self.desktop["hide_pointer"], show_pointer=self.desktop["show_pointer"]),
            FrameClock=lambda *_: mock.Mock(), time=time))["EffectsOverlay"]
        self.controller = SimpleNamespace(cfg=SimpleNamespace(crossing={"glow_style": "dissolve"}))
        self.overlay = self.overlay_type(self.controller, mock.Mock())
        self.overlay.fx = effects.effect("dissolve")
        self.overlay.box = (0, 0, 100, 100)
        self.overlay.palette = ["#ffffff"]
        self.overlay._show = mock.Mock()
        self.addCleanup(self.overlay.cursor.finish)

    def start(self):
        hidden = self.native.hidden
        self.started = getattr(self, "started", 0.0) + 1.0
        self.overlay.player.arrive(self.started, "edge", (20, 20), "left")
        self.overlay._sync_cursor(self.started)
        self.assertEqual(self.native.hidden, hidden + 1)

    def test_normal_finish_shows_native_cursor(self):
        self.start()
        with mock.patch.object(time, "monotonic", return_value=2.0):
            self.overlay._draw()
        self.assertEqual(self.native.hidden, 0)

    def test_pressure_only_captures_then_crossing_hides_until_the_last_particle(self):
        self.overlay._prepare_cursor()
        self.overlay.player.push(1.0, "edge", {"edge": "right"}, (20, 20), 0.5)
        self.overlay._sync_cursor(1.0)
        self.assertEqual(self.native.hidden, 0)
        self.overlay.player.cross(1.0)
        self.overlay._sync_cursor(1.0)
        self.assertEqual(self.native.hidden, 1)
        self.overlay._sync_cursor(1.0 + self.overlay.fx.depart_seconds + 0.001)
        self.assertEqual(self.native.hidden, 0)
        self.assertIsNone(self.overlay.player.depart)

    def test_repeated_pressure_keeps_the_cue_without_installing_or_hiding_a_capture(self):
        region = {"kind": "edge", "edge": "right", "x": 99, "y": 0, "w": 1, "h": 100}
        for now in (1.0, 1.01, 1.02):
            self.overlay._prepare_cursor()
            self.overlay.player.push(now, "edge", region, (90, 20), 0.5)
            self.overlay._sync_cursor(now)
            self.assertIsNone(self.overlay.player.cursor_snapshot)
            self.assertEqual(self.native.hidden, 0)
            pens = self.overlay.player.frames(now, self.overlay.fx, (100, 100, "mac"),
                self.overlay.palette, False, True)
            self.assertTrue(pens)
            self.assertTrue(any(pen.ops for pen in pens))
            self.overlay._hide()

    def test_switch_hide_waits_for_settle_and_uses_the_switch_style(self):
        self.overlay.fx = effects.effect("rupture")
        self.overlay.player.switched(1.0, (20, 20), "left", effects.effect("dissolve"))
        self.overlay._prepare_cursor()
        self.overlay._sync_cursor(1.0)
        self.assertEqual(self.native.hidden, 0)
        started = self.overlay.player.arrival["started"]
        self.overlay._sync_cursor(started)
        self.assertEqual(self.native.hidden, 1)
        self.overlay._sync_cursor(started + effects.effect("dissolve").arrive_seconds + 0.001)
        self.assertEqual(self.native.hidden, 0)

    def test_render_failure_shows_native_cursor(self):
        self.start()
        self.overlay._guard(mock.Mock(side_effect=RuntimeError("renderer failed")))
        self.assertTrue(self.overlay.disabled)
        self.assertEqual(self.native.hidden, 0)

    def test_watchdog_shows_native_cursor_without_a_render_tick(self):
        self.start()
        self.assertTrue(waiting.happened(self.native.shown))
        self.assertEqual(self.native.hidden, 0)
        self.overlay._sync_cursor(1.1)
        self.assertIsNone(self.overlay.player.arrival)
        self.assertEqual(self.native.hidden, 0)

    def test_disconnect_stop_and_local_return_restore_before_other_work(self):
        methods = definitions("mac_app/bridge.py", {"stop", "_return_local", "_drop_up"}, {}, "KVMController")
        for method, args in (("stop", ()), ("_return_local", ()), ("_drop_up", (mock.Mock(),))):
            with self.subTest(method=method):
                self.start()
                target = SimpleNamespace(cursor_dissolve=self.overlay.cursor,
                    responder=SimpleNamespace(cancel_key_routes=mock.Mock(side_effect=RuntimeError("boundary"))),
                    _headless_emergency=mock.Mock(side_effect=RuntimeError("boundary")))
                if args:
                    type(args[0]).peer_id = mock.PropertyMock(side_effect=RuntimeError("boundary"))
                with self.assertRaisesRegex(RuntimeError, "boundary"):
                    methods[method](target, *args)
                self.assertEqual(self.native.hidden, 0)

    def test_animation_show_preserves_an_existing_owner_hide(self):
        owner = self.hiders["PointerHider"](self.native, background=lambda: None)
        owner.hide()
        self.start()
        self.overlay.cursor.finish()
        self.assertEqual(self.native.hidden, 1)
        owner.show()
        self.assertEqual(self.native.hidden, 0)

    def test_native_show_failure_keeps_the_count_for_a_retry(self):
        self.desktop["hide_pointer"]("dissolve")
        self.native.show_status = 1
        with self.assertRaises(RuntimeError):
            self.desktop["show_pointer"]("dissolve")
        self.assertEqual(self.native.hidden, 1)
        self.native.show_status = 0
        self.desktop["show_pointer"]("dissolve")
        self.assertEqual(self.native.hidden, 0)

    def test_capture_failure_never_hides_or_draws_the_catalogue_specimen(self):
        self.overlay.cursor.capture = lambda: None
        self.overlay.player.arrive(1.0, "edge", (20, 20), "left")
        self.overlay._sync_cursor(1.0)
        self.assertEqual(self.native.hidden, 0)
        self.assertIsNone(self.overlay.player.arrival)


class CaptureContract(unittest.TestCase):
    def test_system_shape_pixels_hotspot_and_retina_scale_are_preserved(self):
        cursor = SimpleNamespace(image=lambda: SimpleNamespace(
            CGImageForProposedRect_context_hints_=lambda *_: ("image", None),
            size=lambda: SimpleNamespace(width=1.0)), hotSpot=lambda: SimpleNamespace(x=0.5, y=0))
        system_cursor = mock.Mock(return_value=cursor)
        native = SimpleNamespace(CGImageGetWidth=lambda _: 2, CGImageGetHeight=lambda _: 1,
            kCGColorSpaceSRGB=1, kCGImageAlphaPremultipliedLast=1, kCGBitmapByteOrder32Big=2,
            CGColorSpaceCreateWithName=lambda _: None,
            CGBitmapContextCreate=lambda rgba, *_: rgba,
            CGContextDrawImage=lambda rgba, *_: rgba.__setitem__(slice(None), b"\x40\x20\x00\x80\xff\x00\x00\xff"))
        capture = definitions("mac_app/desktop_mac.py", {"capture_pointer"}, dict(
            AppKit=SimpleNamespace(NSCursor=SimpleNamespace(currentSystemCursor=system_cursor)),
            Snapshot=cursor_dissolve.Snapshot, _require=lambda: native))["capture_pointer"]
        snapshot = capture()
        system_cursor.assert_called_once_with()
        self.assertEqual((snapshot.width, snapshot.height, snapshot.hotspot, snapshot.scale), (2, 1, (1, 0), 2))
        self.assertEqual(snapshot.rgba, b"\x80\x40\x00\x80\xff\x00\x00\xff")


if __name__ == "__main__":
    unittest.main()
