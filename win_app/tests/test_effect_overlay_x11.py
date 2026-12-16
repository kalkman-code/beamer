import json
import os
import sys
import struct
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import effect_overlay_x11
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
import effect_overlay
from core import effects
from core.return_edge import Rect


def recorded_frame(pens):
    def value(item):
        if isinstance(item, effects.Gradient):
            return vars(item)
        if isinstance(item, (tuple, list)):
            return [value(part) for part in item]
        return item
    return [(pen.bounds, getattr(pen, "clip", None), value(pen.ops)) for pen in pens]


HYPRLAND = {"XDG_CURRENT_DESKTOP": "Hyprland"}


def transparent_image(size):
    image = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    return image


class HelperWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_helper_windows_bypass_shell_window_tracking(self):
        overlay, glow = effect_overlay_x11.create_overlays()
        for widget in (overlay, glow):
            self.assertEqual(widget.windowType(), Qt.WindowType.ToolTip)
            self.assertTrue(widget.windowFlags() & Qt.WindowType.X11BypassWindowManagerHint)
            self.assertTrue(widget.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertTrue(widget.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            widget.close()

    def test_completed_effect_clears_and_unmaps_between_crossings(self):
        overlay, glow = effect_overlay_x11.create_overlays(environ=HYPRLAND)
        overlay.show()
        overlay._dirty_rect = QRect(10, 20, 30, 40)
        updates = []
        overlay.update = lambda rect: updates.append(QRect(rect))
        overlay._clear_fixed()
        self.assertEqual(updates, [QRect(10, 20, 30, 40)])
        self.assertTrue(overlay._hide_after_paint)
        self.assertFalse(overlay._timer.isActive())
        image = QImage(overlay.size(), QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(image)
        overlay.render(painter, QPoint(0, 0))
        painter.end()
        self.assertFalse(overlay._hide_after_paint)
        self.assertTrue(overlay.isHidden())
        overlay.show()
        overlay._clear_fixed()
        self.assertTrue(overlay.isHidden())
        glow.close()

    def test_gnome_keeps_the_cleared_surface_mapped_so_the_dash_never_flashes(self):
        for value in ("GNOME", "ubuntu:GNOME"):
            with self.subTest(desktop=value):
                overlay, glow = effect_overlay_x11.create_overlays(environ={"XDG_CURRENT_DESKTOP": value})
                overlay.show()
                overlay._dirty_rect = QRect(10, 20, 30, 40)
                updates = []
                overlay.update = lambda rect: updates.append(QRect(rect))
                overlay._clear_fixed()
                self.assertEqual(updates, [QRect(10, 20, 30, 40)])
                self.assertFalse(overlay._hide_after_paint)
                self.assertFalse(overlay._timer.isActive())
                self.assertFalse(overlay.isHidden())
                overlay.stop()
                overlay.close()
                glow.close()

    def test_next_effect_remaps_the_cleared_surface_after_unmapping_idle(self):
        overlay, glow = effect_overlay_x11.create_overlays(environ=HYPRLAND)
        overlay.configure("discharge", "signal")
        overlay.show = mock.Mock(wraps=overlay.show)
        now = [10.0]
        with mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
             mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False):
            for start in (10.0, 20.0):
                now[0] = start
                overlay.arrive("edge", "left", QPointF(1, 100))
                self.assertFalse(overlay.isHidden())
                for step in range(1, 100):
                    now[0] = start + step * 0.05
                    overlay._tick()
                    if not overlay.player.busy:
                        break
                self.assertFalse(overlay.player.busy)
                image = QImage(overlay.size(), QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(0xffffffff)
                painter = QPainter(image)
                overlay.render(painter, QPoint(0, 0))
                painter.end()
                self.assertEqual(image, transparent_image(image.size()))
                self.assertTrue(overlay.isHidden())
        self.assertEqual(overlay.show.call_count, 2)
        overlay.stop()
        glow.close()

    def test_helper_size_and_lifetime_match_native_at_each_scale(self):
        now = [10.0]
        for scale in (1, 2):
            desk = QRect(0, 0, 1920 // scale, 1080 // scale)
            screen = mock.Mock()
            screen.geometry.return_value = desk
            screen.devicePixelRatio.return_value = scale
            screen.refreshRate.return_value = 60.0
            with mock.patch.object(effect_overlay.QGuiApplication, "screens", return_value=[screen]), \
                 mock.patch.object(effect_overlay, "desktop_box", return_value=desk), \
                 mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
                 mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False), \
                 mock.patch.object(effect_overlay, "system_dark", return_value=True):
                for style in ("flint", "filings", "discharge"):
                    for phase in ("departure", "arrival"):
                        helper, glow = effect_overlay_x11.create_overlays()
                        native = effect_overlay.EffectOverlay()
                        now[0] = 10.0
                        point = QPointF(desk.width() - 2, desk.height() * 0.4)
                        for widget in (helper, native):
                            widget.configure(style, "signal", "long", "large", 1.35, 0.052)
                            if phase == "departure":
                                widget.push("right", 1.0, True, point)
                            else:
                                widget.arrive("edge", "right", point)
                        drawn = False
                        for step in range(100):
                            now[0] = 10.0 + step * 0.05
                            helper._tick()
                            native._tick()
                            self.assertEqual(recorded_frame(helper._pens), recorded_frame(native._pens),
                                             (scale, style, phase, step))
                            self.assertEqual(helper.player.busy, native.player.busy)
                            if helper._pens:
                                drawn = True
                                self.assertFalse(helper.isHidden())
                            if not helper.player.busy:
                                break
                        self.assertTrue(drawn)
                        self.assertFalse(helper.player.busy)
                        for widget in (helper, native, glow):
                            widget.close()

    def _mock_screen(self, geometry, scale=1.0, refresh=60.0):
        screen = mock.Mock()
        screen.geometry.return_value = QRect(geometry)
        screen.devicePixelRatio.return_value = scale
        screen.refreshRate.return_value = refresh
        return screen

    def test_hidpi_and_large_desktops_fall_back_to_frame_sized_helper_surfaces(self):
        from core import design_policy

        cases = (
            ("hidpi_3200x1800_2x", [QRect(0, 0, 1600, 900)], 2.0, {"XDG_CURRENT_DESKTOP": "GNOME"}),
            ("hidpi_3200x1800_2x_hyprland", [QRect(0, 0, 1600, 900)], 2.0, HYPRLAND),
            ("single_2880x1800_1x", [QRect(0, 0, 2880, 1800)], 1.0, HYPRLAND),
            ("single_4k_1x", [QRect(0, 0, 3840, 2160)], 1.0, {"XDG_CURRENT_DESKTOP": "GNOME"}),
            ("dual_2560x1440_1x", [QRect(0, 0, 2560, 1440), QRect(2560, 0, 2560, 1440)], 1.0, HYPRLAND),
        )
        for name, rects, scale, env in cases:
            with self.subTest(case=name):
                desk = QRect()
                for rect in rects:
                    desk = desk.united(rect)
                self.assertGreater(
                    design_policy.surface_bytes(desk.width(), desk.height(), scale, 2),
                    design_policy.SURFACE_BYTES,
                )
                screens = [self._mock_screen(rect, scale) for rect in rects]
                now = [10.0]
                overlay, glow = effect_overlay_x11.create_overlays(environ=env)
                try:
                    overlay.configure("rupture", "signal")
                    with mock.patch.object(effect_overlay.QGuiApplication, "screens", return_value=screens), \
                         mock.patch.object(effect_overlay.QGuiApplication, "screenAt", return_value=None), \
                         mock.patch.object(effect_overlay, "desktop_box", return_value=QRect(desk)), \
                         mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
                         mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False), \
                         mock.patch.object(effect_overlay, "system_dark", return_value=True), \
                         mock.patch.object(design_policy, "check_surfaces",
                                           wraps=design_policy.check_surfaces) as checked:
                        for event_kind in ("departure", "arrival", "switch"):
                            drawn = False
                            now[0] += 10.0
                            start = now[0]
                            if event_kind == "departure":
                                overlay.push("right", 1.0, True, QPointF(desk.width() - 2, desk.height() * 0.4))
                            elif event_kind == "arrival":
                                overlay.arrive("edge", "left", QPointF(1, desk.height() * 0.4))
                            else:
                                overlay.switched(QPointF(desk.width() * 0.5, desk.height() * 0.5), "locator")
                            for step in range(1, 100):
                                now[0] = start + step * 0.05
                                overlay._tick()
                                if overlay._pens:
                                    drawn = True
                                    self.assertFalse(overlay.isHidden())
                                    self.assertFalse(overlay._using_fixed_geometry)
                                    self.assertNotEqual(overlay.geometry(), desk)
                                    self.assertLessEqual(design_policy.SURFACES.used, design_policy.SURFACE_BYTES)
                                if not overlay.player.busy:
                                    break
                            self.assertTrue(drawn, (name, event_kind))
                            self.assertFalse(overlay.failed)
                            self.assertFalse(overlay._budget.omitted)
                            self.assertTrue(overlay.isHidden())
                            self.assertNotIn(overlay, design_policy.SURFACES.reservations)
                        self.assertGreater(checked.call_count, 0)
                finally:
                    overlay.stop()
                    overlay.close()
                    glow.close()

    def test_helper_remaps_and_clears_surface_on_3200x1800_desktop(self):
        desk = QRect(0, 0, 3200, 1800)
        screen = self._mock_screen(desk, scale=1.0)
        overlay, glow = effect_overlay_x11.create_overlays(environ=HYPRLAND)
        try:
            overlay.configure("discharge", "signal")
            overlay.show = mock.Mock(wraps=overlay.show)
            now = [10.0]
            with mock.patch.object(effect_overlay.QGuiApplication, "screens", return_value=[screen]), \
                 mock.patch.object(effect_overlay.QGuiApplication, "screenAt", return_value=None), \
                 mock.patch.object(effect_overlay, "desktop_box", return_value=QRect(desk)), \
                 mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
                 mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False):
                for start in (10.0, 20.0):
                    now[0] = start
                    overlay.arrive("edge", "left", QPointF(1, 100))
                    self.assertFalse(overlay.isHidden())
                    self.assertNotEqual(overlay.geometry(), desk)
                    for step in range(1, 100):
                        now[0] = start + step * 0.05
                        overlay._tick()
                        if not overlay.player.busy:
                            break
                    self.assertFalse(overlay.player.busy)
                    image = QImage(overlay.size(), QImage.Format.Format_ARGB32_Premultiplied)
                    image.fill(0xffffffff)
                    painter = QPainter(image)
                    overlay.render(painter, QPoint(0, 0))
                    painter.end()
                    self.assertEqual(image, transparent_image(image.size()))
                    self.assertTrue(overlay.isHidden())
            self.assertEqual(overlay.show.call_count, 2)
        finally:
            overlay.stop()
            overlay.close()
            glow.close()

    def test_desktop_within_budget_keeps_fixed_surface_and_switches_cleanly_on_hotplug(self):
        from core import design_policy

        small_desk = QRect(0, 0, 1920, 1080)
        large_desk = QRect(0, 0, 5760, 2160)
        small_screens = [self._mock_screen(small_desk, scale=1.0)]
        large_screens = [self._mock_screen(small_desk, scale=1.0),
                         self._mock_screen(QRect(1920, 0, 3840, 2160), scale=1.0)]
        current = {"desk": small_desk, "screens": small_screens}
        now = [10.0]
        overlay, glow = effect_overlay_x11.create_overlays(environ={"XDG_CURRENT_DESKTOP": "GNOME"})
        try:
            overlay.configure("discharge", "signal")
            with mock.patch.object(effect_overlay.QGuiApplication, "screens",
                                   side_effect=lambda: current["screens"]), \
                 mock.patch.object(effect_overlay.QGuiApplication, "screenAt", return_value=None), \
                 mock.patch.object(effect_overlay, "desktop_box", side_effect=lambda: QRect(current["desk"])), \
                 mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
                 mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False):
                # Fits 32 MiB: fixed desktop surface, stays mapped on GNOME after finishing.
                overlay.arrive("edge", "left", QPointF(1, 100))
                self.assertTrue(overlay._using_fixed_geometry)
                self.assertEqual(overlay.geometry(), small_desk)
                for step in range(1, 100):
                    now[0] = 10.0 + step * 0.05
                    overlay._tick()
                    if not overlay.player.busy:
                        break
                self.assertFalse(overlay.isHidden())

                # Plug in a 4K display: switches to frame-sized surface and hides when done.
                current["desk"] = large_desk
                current["screens"] = large_screens
                now[0] = 20.0
                overlay.arrive("edge", "left", QPointF(1, 100))
                self.assertFalse(overlay._using_fixed_geometry)
                self.assertFalse(overlay.isHidden())
                self.assertNotEqual(overlay.geometry(), large_desk)
                for step in range(1, 100):
                    now[0] = 20.0 + step * 0.05
                    overlay._tick()
                    if not overlay.player.busy:
                        break
                self.assertTrue(overlay.isHidden())
                self.assertNotIn(overlay, design_policy.SURFACES.reservations)

                # Unplug back to 1080p: returns to fixed desktop surface.
                current["desk"] = small_desk
                current["screens"] = small_screens
                now[0] = 30.0
                overlay.arrive("edge", "left", QPointF(1, 100))
                self.assertTrue(overlay._using_fixed_geometry)
                self.assertEqual(overlay.geometry(), small_desk)
        finally:
            overlay.stop()
            overlay.close()
            glow.close()

    def test_frame_sized_fallback_still_omits_a_single_over_budget_frame(self):
        from core import design_policy
        from types import SimpleNamespace

        desk = QRect(0, 0, 1600, 900)
        screen = self._mock_screen(desk, scale=2.0)
        overlay, glow = effect_overlay_x11.create_overlays(environ=HYPRLAND)
        try:
            overlay.configure("rupture", "signal")
            huge = effects.Pen()
            huge.rect(0, 0, 1600, 900)
            huge.fill()
            small = effects.Pen()
            small.rect(0, 0, 100, 100)
            small.fill()
            now = [10.0]
            with mock.patch.object(effect_overlay.QGuiApplication, "screens", return_value=[screen]), \
                 mock.patch.object(effect_overlay.QGuiApplication, "screenAt", return_value=None), \
                 mock.patch.object(effect_overlay, "desktop_box", return_value=QRect(desk)), \
                 mock.patch.object(effect_overlay.time, "monotonic", side_effect=lambda: now[0]), \
                 mock.patch.object(effect_overlay, "system_reduced_motion", return_value=False):
                overlay.player = SimpleNamespace(depart={"crossed_at": None}, arrival=None, busy=True,
                                                 cursor_snapshot=None, frames=lambda *a, **k: [huge])
                overlay._drain = mock.Mock()
                self.assertTrue(overlay._start(now[0]))
                with mock.patch.object(overlay, "setGeometry") as allocate:
                    overlay._tick()
                allocate.assert_not_called()
                self.assertFalse(overlay.failed)
                self.assertEqual(overlay._budget.rate, 0)
                self.assertTrue(overlay._budget.omitted)
                self.assertTrue(overlay.isHidden())
                self.assertNotIn(overlay, design_policy.SURFACES.reservations)

                # The next crossing starts afresh and draws within budget.
                overlay.player = SimpleNamespace(depart={"crossed_at": None}, arrival=None, busy=True,
                                                 cursor_snapshot=None, frames=lambda *a, **k: [small])
                now[0] = 20.0
                self.assertTrue(overlay._start(now[0]))
                overlay._tick()
                self.assertFalse(overlay.isHidden())
                self.assertFalse(overlay._budget.omitted)
                self.assertLessEqual(design_policy.SURFACES.used, design_policy.SURFACE_BYTES)
        finally:
            overlay.stop()
            overlay.close()
            glow.close()


class FakeStdin:
    def __init__(self):
        self.lines = []

    def write(self, line):
        self.lines.append(line)

    def flush(self):
        pass

    def close(self):
        pass


class FakeProcess:
    def __init__(self, returncode=None):
        self.stdin = FakeStdin()
        self.stdout = None
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return self.returncode

    def terminate(self):
        self.returncode = -1


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.process = FakeProcess()
        self.failed = []
        self.proxy = effect_overlay_x11.EffectOverlayX11Proxy(
            on_failure=lambda: self.failed.append(True), popen=lambda *args, **kwargs: self.process
        )

    def test_arrival_snapshot_preserves_the_original_deadline_across_the_helper_queue(self):
        from core.portal_peek import Frame
        jpeg = b'\xff\xd8\xff\xc0\x00\x0b\x08' + struct.pack('>HH', 9, 16) + b'\x01\x01\x11\x00\xff\xd9'
        frame = Frame(jpeg, 16, 9, 'jpeg')
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.1):
            self.proxy.arrive('edge', 'left', 0, 432, [0, 0, 1536, 864], portal_view=(frame, 10.6))
        command = json.loads(self.process.stdin.lines[-1])
        overlay = mock.Mock()
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.4):
            effect_overlay_x11.dispatch(command, overlay, mock.Mock(), QRect(0, 0, 1536, 864), QPointF)
        overlay.arrive.assert_called_once()
        received = overlay.arrive.call_args.kwargs['portal_view']
        self.assertEqual(received[0], frame)
        self.assertAlmostEqual(received[1], 10.6)
        overlay.reset_mock()
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.6):
            effect_overlay_x11.dispatch(command, overlay, mock.Mock(), QRect(0, 0, 1536, 864), QPointF)
        overlay.arrive.assert_called_once_with('edge', 'left', QPointF(0, 432))

    def test_departure_snapshot_does_not_gain_a_fresh_helper_preview_lifetime(self):
        from core.portal_peek import Frame
        jpeg = b'\xff\xd8\xff\xc0\x00\x0b\x08' + struct.pack('>HH', 9, 16) + b'\x01\x01\x11\x00\xff\xd9'
        frame = Frame(jpeg, 16, 9, 'jpeg')
        candidate = dict(peer='private-peer', edge='left', point=(0, 432), screen=(0, 0, 1536, 864))
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.1):
            self.proxy.portal_peek(frame, candidate, QRect(0, 0, 1536, 864), expires_at=10.3)
        command = json.loads(self.process.stdin.lines[-1])
        self.assertNotIn('peer', command['candidate'])
        overlay = mock.Mock()
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.25):
            effect_overlay_x11.dispatch(command, overlay, mock.Mock(), QRect(0, 0, 1536, 864), QPointF)
        self.assertAlmostEqual(overlay.portal_peek.call_args.kwargs['expires_at'], 10.3)
        overlay.reset_mock()
        with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.3):
            effect_overlay_x11.dispatch(command, overlay, mock.Mock(), QRect(0, 0, 1536, 864), QPointF)
        overlay.portal_peek.assert_called_once_with(None)

    def test_helper_rejects_an_unbounded_or_invalid_snapshot(self):
        for payload in (None, {}, dict(sent_at=10, remaining=.61, message={}),
                        dict(sent_at=float('nan'), remaining=.1, message={}),
                        dict(sent_at=10, remaining=.1, message={})):
            with mock.patch.object(effect_overlay_x11.time, 'monotonic', return_value=10.05):
                self.assertIsNone(effect_overlay_x11._unpack_view(payload))

    def test_calls_write_the_helper_protocol(self):
        surprise_settings = {"surprise_style": True, "surprise_style_pool": "all", "surprise_styles": []}
        self.proxy.configure("flint", "ocean", "long", "large", 1.35, 0.052,
                             surprise_settings=surprise_settings, surprise_crossing=True)
        self.proxy.push("right", 0.7, False, part="end")
        self.proxy.arrive("edge", "left", 768, 432, [0, 0, 1536, 864])
        self.proxy.crossed_in()
        self.proxy.switched(384, 216, [0, 0, 1536, 864], "match")
        self.proxy.configure_glow("beam", "sunset", "short", "small", 0.75, 0.03)
        self.proxy.set_pressure("bottom", 1.0, True, "start")
        self.proxy.stop()

        self.assertEqual([json.loads(line) for line in self.process.stdin.lines], [
            {"op": "effect_configure", "style": "flint", "colour": "ocean", "length": "long", "size": "large",
             "effect_pace": 1.35, "size_fraction": 0.052, "surprise_settings": surprise_settings,
             "surprise_crossing": True, "divisor": 1},
            {"op": "push", "edge": "right", "pressure": 0.7, "crossed": False, "part": "end"},
            {"op": "arrive", "method": "edge", "edge": "left", "x": 768, "y": 432, "desk": [0, 0, 1536, 864]},
            {"op": "crossed_in"},
            {"op": "switched", "x": 384, "y": 216, "desk": [0, 0, 1536, 864], "choice": "match"},
            {"op": "glow_configure", "style": "beam", "colour": "sunset", "length": "short", "size": "small",
             "effect_pace": 0.75, "size_fraction": 0.03, "divisor": 1},
            {"op": "glow_pressure", "edge": "bottom", "pressure": 1.0, "crossed": True, "part": "start"},
            {"op": "stop"},
        ])

    def test_dispatch_forwards_surprise_settings_to_the_overlay(self):
        overlay = mock.Mock()
        command = {
            "op": "effect_configure", "style": "flint", "colour": "ocean", "length": "long", "size": "large",
            "effect_pace": 1.35, "size_fraction": 0.052,
            "surprise_settings": {"surprise_style": True}, "surprise_crossing": True,
        }
        with mock.patch("frame_clock.set_divisor"):
            effect_overlay_x11.dispatch(command, overlay, mock.Mock(), None)
        overlay.configure.assert_called_once_with("flint", "ocean", "long", "large", 1.35, 0.052,
                                                  {"surprise_style": True}, True)

    def test_surprise_style_roll_can_render_classic_glow(self):
        overlay, glow = effect_overlay_x11.create_overlays()
        self.addCleanup(overlay.close)
        self.addCleanup(glow.close)
        settings = {"surprise_style": True, "surprise_style_pool": "selected", "surprise_styles": ["glow"]}
        with mock.patch.object(effect_overlay, "surprise") as picker:
            picker.roll.return_value = {"glow_style": "glow"}
            overlay.configure("flint", "ocean", surprise_settings=settings, surprise_crossing=True)
        self.assertIs(overlay._fx, effects.CLASSIC["glow"])

    def test_the_frame_rate_divisor_reaches_the_helper_process(self):
        import frame_clock
        self.addCleanup(frame_clock.set_divisor, 1)
        frame_clock.set_divisor(4)
        self.proxy.configure("flint", "ocean")
        sent = json.loads(self.process.stdin.lines[-1])
        self.assertEqual(sent["divisor"], 4)
        frame_clock.set_divisor(1)
        overlay, glow = mock.Mock(), mock.Mock()
        effect_overlay_x11.dispatch(sent, overlay, glow, None)
        self.assertEqual(frame_clock.divisor(), 4)

    def test_shake_starts_the_helper_with_the_frame_rate_divisor(self):
        import frame_clock
        self.addCleanup(frame_clock.set_divisor, 1)
        frame_clock.set_divisor(4)
        self.proxy.play_shake("cloud-dust", 100, 200, [0, 0, 1920, 1080])
        sent = json.loads(self.process.stdin.lines[-1])
        self.assertEqual(sent["divisor"], 4)
        overlay = mock.Mock()
        with mock.patch("frame_clock.set_divisor") as set_divisor:
            effect_overlay_x11.dispatch(sent, overlay, mock.Mock(), QRect(0, 0, 1920, 1080))
        set_divisor.assert_called_once_with(4)
        overlay.play_shake.assert_called_once_with("cloud-dust", (100.0, 200.0))

    def test_push_with_cursor_serialises_the_cursor_and_desktop_bounds(self):
        self.proxy.push("right", 0.7, False, cursor=QPointF(1590, 440), desk=QRect(100, -20, 1600, 900))

        self.assertEqual(json.loads(self.process.stdin.lines[0]), {
            "op": "push", "edge": "right", "pressure": 0.7, "crossed": False, "part": None,
            "x": 1590, "y": 440, "desk": [100, -20, 1600, 900],
        })

    def test_push_without_cursor_keeps_the_existing_protocol(self):
        self.proxy.push("right", 0.7, False, part="end")

        self.assertEqual(json.loads(self.process.stdin.lines[0]), {
            "op": "push", "edge": "right", "pressure": 0.7, "crossed": False, "part": "end",
        })

    def test_local_glow_owner_is_serialised_and_restored_in_the_helper(self):
        owner = Rect(100, -50, 800, 600)
        self.proxy.set_pressure("right", 0.4, False, owner=owner)
        sent = json.loads(self.process.stdin.lines[-1])
        self.assertEqual(sent["owner"], [100, -50, 800, 600])

        glow = mock.Mock()
        effect_overlay_x11.dispatch(sent, mock.Mock(), glow, None)
        glow.set_pressure.assert_called_once_with("right", 0.4, False, None, owner)

    def test_helper_exit_marks_proxy_failed_once(self):
        self.proxy.configure("flint", "ocean")
        self.process.returncode = 1
        self.proxy.check_process()
        self.proxy.check_process()

        self.assertTrue(self.proxy.failed)
        self.assertEqual(self.failed, [True])

    @unittest.skipIf(sys.platform == "win32", "select() on a pipe is POSIX only; the helper runs only on Linux")
    def test_helper_failure_message_marks_proxy_failed(self):
        read_fd, write_fd = os.pipe()
        self.process.stdout = os.fdopen(read_fd, "r")
        os.write(write_fd, b"failed effect\n")
        os.close(write_fd)

        self.proxy.configure("flint", "ocean")
        self.proxy.check_process()

        self.assertTrue(self.proxy.failed)
        self.assertEqual(self.failed, [True])

    def test_helper_start_failure_marks_proxy_failed(self):
        proxy = effect_overlay_x11.EffectOverlayX11Proxy(
            on_failure=lambda: self.failed.append(True),
            popen=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("unavailable")),
        )
        proxy.configure("flint", "ocean")

        self.assertTrue(proxy.failed)
        self.assertEqual(self.failed, [True])

    def test_timer_polls_fast_while_showing_slowly_while_idle_and_stops_once_failed(self):
        from PySide6.QtWidgets import QApplication
        _app = QApplication.instance() or QApplication([])
        self.proxy.configure("flint", "ocean")
        timer = self.proxy._timer
        self.assertIsNotNone(timer)
        self.assertEqual((timer.isActive(), timer.interval()), (True, 100))
        self.proxy._on_timer()
        self.assertEqual((timer.isActive(), timer.interval()), (True, 1000), "idle, the helper is still watched")
        self.proxy.push("right", 0.7, False)
        self.assertEqual((timer.isActive(), timer.interval()), (True, 100))
        self.proxy._on_timer()
        self.assertEqual(timer.interval(), 100, "still showing")
        self.proxy.stop()
        self.assertEqual((timer.isActive(), timer.interval()), (True, 1000))
        self.proxy.arrive("edge", "left", 768, 432, [0, 0, 1536, 864])
        self.assertEqual(timer.interval(), 100)
        self.process.returncode = 1
        self.proxy._on_timer()
        self.assertTrue(self.proxy.failed)
        self.assertFalse(timer.isActive())
class DispatchTests(unittest.TestCase):
    def test_dispatch_maps_points_by_fraction_and_calls_the_overlays(self):
        overlay = mock.Mock()
        glow = mock.Mock()
        commands = [
            {"op": "effect_configure", "style": "flint", "colour": "ocean", "length": "normal", "size": "medium",
             "effect_pace": 1.4, "size_fraction": 0.055},
            {"op": "push", "edge": "right", "pressure": 0.5, "crossed": False, "part": None,
             "x": 778, "y": 452, "desk": [10, 20, 1536, 864]},
            {"op": "arrive", "method": "edge", "edge": "left", "x": 768, "y": 432, "desk": [0, 0, 1536, 864]},
            {"op": "crossed_in"},
            {"op": "switched", "x": 384, "y": 216, "desk": [0, 0, 1536, 864], "choice": "match"},
            {"op": "glow_configure", "style": "beam", "colour": "sunset", "length": "short", "size": "small",
             "effect_pace": 0.8, "size_fraction": 0.025},
            {"op": "glow_pressure", "edge": "bottom", "pressure": 1.0, "crossed": True, "part": "end"},
            {"op": "stop"},
        ]

        class Bounds:
            def x(self): return 100
            def y(self): return -50
            def width(self): return 3072
            def height(self): return 1728

        for command in commands[:-1]:
            effect_overlay_x11.dispatch(command, overlay, glow, Bounds(), lambda x, y: (x, y))

        self.assertEqual(overlay.configure.call_args.args,
                         ("flint", "ocean", "normal", "medium", 1.4, 0.055, None, False))
        self.assertEqual(overlay.push.call_args, mock.call("right", 0.5, False, cursor=(1636, 814), part=None))
        effect_overlay_x11.dispatch(
            {"op": "push", "edge": "left", "pressure": 0.2, "crossed": False}, overlay, glow, Bounds(),
            lambda x, y: (x, y)
        )
        self.assertEqual(overlay.push.call_args, mock.call("left", 0.2, False, part=None))
        self.assertEqual(overlay.arrive.call_args.args, ("edge", "left", (1636, 814)))
        self.assertEqual(overlay.switched.call_args.args, ((868, 382), "match"))
        self.assertEqual(glow.configure.call_args.args,
                         ("beam", "sunset", "short", "small", 0.8, 0.025))
        self.assertEqual(glow.set_pressure.call_args, mock.call("bottom", 1.0, True, "end", None))
        overlay.crossed_in.assert_called_once_with()
        self.assertTrue(effect_overlay_x11.dispatch(commands[-1], overlay, glow, Bounds()))
        overlay.stop.assert_called_once_with()
        glow.hide.assert_called_once_with()


class BridgeSelectionTests(unittest.TestCase):
    def test_proxy_is_selected_only_for_wayland_with_display(self):
        available = effect_overlay_x11.available
        self.assertTrue(available(True, {"DISPLAY": ":0"}))
        self.assertFalse(available(True, {}))
        self.assertFalse(available(False, {"DISPLAY": ":0"}))


if __name__ == "__main__":
    unittest.main()
