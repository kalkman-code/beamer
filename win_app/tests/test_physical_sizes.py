import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QRect, QSizeF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import physical_sizes
import app_config
import test_crossing_page_parity as fixture
from core.return_edge import Rect


def edid(width=48, height=27):
    data = bytearray(128)
    data[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    data[21:23] = bytes((width, height))
    data[-1] = -sum(data) % 256
    return bytes(data)


class MeasurementTests(unittest.TestCase):
    def test_invalid_display_snapshot_keeps_the_saved_layout_until_all_screens_are_ready(self):
        from core import crossing_state

        saved = app_config.migrate(None)
        screen = Rect(0, 0, 1920, 1080)
        displays = {"0": screen, "1": Rect(1920, 0, 1280, 720)}

        def update(rectangles):
            return crossing_state.displays_changed(
                saved, platform=app_config.CROSSING_PLATFORM,
                own_displays=physical_sizes.measure(rectangles, screens=[]), now=1)

        saved = update(displays)["settings"]
        for missing in ({"0": Rect(0, 0, 0, 0)}, {"0": screen, "1": Rect(1920, 0, 0, 720)},
                        {str(i): Rect(1920*i, 0, 1920, 1080) for i in range(17)}):
            with self.subTest(count=len(missing)):
                self.assertEqual(update(missing)["settings"]["layout"], saved["layout"])
        self.assertTrue(update({"0": screen})["changed"])

    def test_windows_scales_screen_size_but_keeps_native_origin(self):
        app = QApplication.instance() or QApplication([])
        screen = SimpleNamespace(geometry=lambda: QRect(1920, 0, 1280, 720),
                                 devicePixelRatio=lambda: 1.5, name=lambda: "DISPLAY2")
        with patch.object(physical_sizes, "windows_size", return_value=(480, 270)):
            measured = physical_sizes.measure({"1": Rect(1920, 0, 1920, 1080)}, screens=[screen], platform="win32")
        self.assertEqual((measured["1"].mm_width, measured["1"].mm_height), (480, 270))

    def test_windows_reads_edid_by_monitor_instance_and_refuses_unknown_size(self):
        paths = []
        size = physical_sizes.windows_size("screen", devices=r"\\?\DISPLAY#DEL1234#5&ABC&UID42#{12345678-1234-1234-1234-123456789abc}",
                                           read_edid=lambda path: paths.append(path) or edid())
        self.assertEqual(size, (480, 270))
        self.assertEqual(paths, [r"SYSTEM\CurrentControlSet\Enum\DISPLAY\DEL1234\5&ABC&UID42\Device Parameters"])
        self.assertIsNone(physical_sizes.edid_size(edid(0, 0)))
        self.assertIsNone(physical_sizes.edid_size(b"\0" * 128))

    def test_linux_qscreen_measurements_are_matched_by_geometry_not_enumeration(self):
        app = QApplication.instance() or QApplication([])
        def screen(rect, size):
            return SimpleNamespace(geometry=lambda: QRect(*rect), physicalSize=lambda: QSizeF(*size),
                                   devicePixelRatio=lambda: 1)
        rectangles = {"0": Rect(1920, 0, 1920, 1080), "1": Rect(0, 0, 1920, 1080)}
        screens = [screen((0, 0, 1920, 1080), (480, 270)), screen((1920, 0, 1920, 1080), (600, 340))]
        measured = physical_sizes.measure(rectangles, screens=screens, platform="linux")
        self.assertEqual((measured["0"].mm_width, measured["1"].mm_width), (600, 480))


class MatchActionTests(unittest.TestCase):
    setUp = fixture.CrossingPageParityTests.setUp
    _open_window = fixture.CrossingPageParityTests._open_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    tearDown = fixture.CrossingPageParityTests.tearDown
    _close_window = fixture.CrossingPageParityTests._close_window

    def test_screen_click_prefills_detected_values_and_auto_restores_them(self):
        from core import screen_sizes, ways

        settings = app_config.load_settings(self.path)
        own, peer = settings["machine_id"], self.peers[0]["id"]
        screen = dict(x=0, y=0, w=1920, h=1080)
        settings["layout"][own] = dict(x=0, y=0, w=160, h=90, displays={"0": screen})
        settings["layout"][peer] = dict(x=160, y=0, w=160, h=90, displays={"0": screen})
        app_config.write_settings(self.path, settings)
        self.window._read_crossing()
        self.window._reflect_ways()
        fixture.settle(self.window)

        canvas = self.window.atlas_canvas
        page = self.window.crossing_page
        point = canvas.display_rect(peer, "0").center().toPoint()
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
        self.assertTrue(page.screen_panel.isVisibleTo(page))
        self.assertEqual((page.resolution_width.text(), page.resolution_height.text()), ("1920", "1080"))
        page.resolution_width.setText("1280")
        page.resolution_height.setText("720")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        edited = app_config.load_settings(self.path)["layout"]
        self.assertEqual(edited[own], settings["layout"][own])
        self.assertEqual(screen_sizes.saved_resolution(edited[peer], "0"), (1280, 720))
        self.assertEqual(edited[peer]["displays"]["0"], screen)
        self.assertEqual(ways.display_contacts(edited[own], edited[peer])[0][1][0], "right")
        self.assertEqual(edited[peer]["w"], 107)
        QTest.mouseClick(page.resolution_auto, Qt.MouseButton.LeftButton)
        restored = app_config.load_settings(self.path)["layout"]
        self.assertEqual(ways._display_frames(restored[peer]), ways._display_frames(settings["layout"][peer]))
        self.assertIsNone(screen_sizes.saved_resolution(restored[peer], "0"))

    def test_trap_recovery_range_validation_and_auto(self):
        from core import screen_sizes, ways

        settings = app_config.load_settings(self.path)
        own, peer = settings["machine_id"], self.peers[0]["id"]
        settings["layout"][own] = dict(x=0, y=0, w=160, h=100, displays={
            "0": dict(x=0, y=0, w=1728, h=1117, pixel_w=3456, pixel_h=2234),
        })
        settings["layout"][peer] = dict(x=160, y=0, w=160, h=100, displays={
            "0": dict(x=0, y=0, w=3440, h=1440, pixel_w=3440, pixel_h=1440),
        })
        app_config.write_settings(self.path, settings)
        self.window._read_crossing()
        self.window._reflect_ways()
        fixture.settle(self.window)

        canvas = self.window.atlas_canvas
        page = self.window.crossing_page
        point = canvas.display_rect(peer, "0").center().toPoint()
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)

        # Reject >4x detected (14400) and out-of-range values before applying.
        page.resolution_width.setText("3440")
        page.resolution_height.setText("14400")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        self.assertIsNone(screen_sizes.saved_resolution(app_config.load_settings(self.path)["layout"][peer], "0"))
        self.assertFalse(page.resolution_feedback.isHidden())
        self.assertIn("13760", page.resolution_feedback.text())
        self.assertIn("5760", page.resolution_feedback.text())

        page.resolution_width.setText("200")
        page.resolution_height.setText("1080")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        self.assertIn("320", page.resolution_feedback.text())
        self.assertIn("16384", page.resolution_feedback.text())

        # In-range 4x tall size then returning to 3440x1440 succeeds and hides feedback.
        page.resolution_width.setText("3440")
        page.resolution_height.setText("5760")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        self.assertEqual(screen_sizes.saved_resolution(app_config.load_settings(self.path)["layout"][peer], "0"), (3440, 5760))
        self.assertTrue(page.resolution_feedback.isHidden())

        page.resolution_width.setText("3440")
        page.resolution_height.setText("1440")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        self.assertEqual(screen_sizes.saved_resolution(app_config.load_settings(self.path)["layout"][peer], "0"), (3440, 1440))
        self.assertTrue(page.resolution_feedback.isHidden())

        # A pre-existing trapped 3440x14400 layout recovers via Apply or Auto.
        trapped = app_config.load_settings(self.path)
        own_tile = trapped["layout"][own]
        peer_tile = trapped["layout"][peer]
        scale = screen_sizes.pixel_scale(own_tile, ways._display_frames(own_tile))
        trapped["layout"][peer] = screen_sizes.resized(
            peer_tile, ways._display_frames(peer_tile)[0], "0", (3440, 14400), {"left"},
            auto=False, desk_scale=scale,
        )
        app_config.write_settings(self.path, trapped)
        self.window._read_crossing()
        self.window._reflect_ways()
        fixture.settle(self.window)
        page.select_screen(peer, "0")
        page.resolution_width.setText("3440")
        page.resolution_height.setText("1440")
        QTest.mouseClick(page.resolution_apply, Qt.MouseButton.LeftButton)
        self.assertEqual(screen_sizes.saved_resolution(app_config.load_settings(self.path)["layout"][peer], "0"), (3440, 1440))
        self.assertTrue(page.resolution_feedback.isHidden())

        app_config.write_settings(self.path, trapped)
        self.window._read_crossing()
        self.window._reflect_ways()
        fixture.settle(self.window)
        page.select_screen(peer, "0")
        QTest.mouseClick(page.resolution_auto, Qt.MouseButton.LeftButton)
        self.assertIsNone(screen_sizes.saved_resolution(app_config.load_settings(self.path)["layout"][peer], "0"))
        self.assertTrue(page.resolution_feedback.isHidden())
