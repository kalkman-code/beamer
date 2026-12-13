"""WINZONE controls against a paired two-computer synthetic window."""

import json
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

import app_config
import kvm_bridge_win as kvm
import theme
from core import crossing_state, desk_zones, return_edge
from actions_on_fixture import actions_on_for
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


def setUpModule():
    # Only this module tests the compatibility painter. Other modules borrow
    # WinzoneTests.setUp for a paired desk with the release controls.
    unittest.enterModuleContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))


class WinzoneTests(unittest.TestCase):
    def test_zerozone_screenshot_load_holds_right_edge_at_ends_third_and_between(self):
        from core import protocol, receiver
        from core.tests.test_zerozone import collapsed_routes, screenshot_document

        settings = app_config.load_settings(self.path)
        document = screenshot_document(self.own, "2")
        settings = crossing_state.set_zone_document(settings, document, now=100)["settings"]
        settings["zones"] = [dict(zone, peer=self.peer, display="2") for zone in collapsed_routes()]
        self.path.write_text(json.dumps(settings))
        loaded = app_config.load_settings(self.path)
        models = receiver.zone_models(loaded["zones"], loaded["peers"], {protocol.read_id(self.peer)}, 0)
        monitors = [return_edge.Rect(0, 0, 1000, 1000)]
        for y in (0, 170, 330, 333, 500, 830, 999):
            with self.subTest(y=y):
                for _peer, model in models:
                    model.reset()
                    result = model.feed(monitors, (999, y), 20, 0, {"2": monitors[0]})
                    self.assertNotEqual(result.action, return_edge.CROSS)
        self.assertFalse([zone for zone in loaded["zones"] if zone.get("display") == "2"])

    def test_new_zone_action_never_enumerates_private_windows(self):
        editor = self.window.crossing_zone_editor
        with mock.patch("zone_painter.shell_windows.windows", side_effect=AssertionError("window discovery")) as windows:
            editor.job.showPopup()
            self.settle()
            self.assertFalse(any(str(editor.job.itemData(i)).startswith("shell:")
                                 for i in range(editor.job.count())))
            QTest.keyClick(editor.job, Qt.Key.Key_End)
            QTest.keyClick(editor.job, Qt.Key.Key_Return)
            self.settle()
            self.assertEqual(editor.job.currentData(), "desktop")
            self.assertTrue(editor.number.isVisibleTo(editor))
            self.assertLessEqual(editor.job.view().height(), 320)
            windows.assert_not_called()

    def test_saved_shell_zone_retains_identity_without_window_discovery(self):
        import zone_painter
        editor = self.window.crossing_zone_editor
        target = {"platform": "windows" if sys.platform == "win32" else "x11",
                  "app": "Terminal", "pid": 123, "started": "1", "window": "1",
                  "session": "synthetic", "title": "PRIVATE command and path"}
        job = {"kind": "shell", "shell": target}
        document = desk_zones.paint(desk_zones.empty(), self.own, "1",
                                    [{"side": "left", "span": [.25, .65]}], job, zone_id="saved-shell")
        with mock.patch.object(zone_painter, "_shell_platform", return_value=target["platform"]), \
                mock.patch.object(self.window.local_actions_module, "refresh_shell_choices"), \
                mock.patch("zone_painter.shell_windows.windows", side_effect=AssertionError("window discovery")):
            self.assertTrue(self.window._save_zone_document(document))
            self.settle()
            QTest.keyClick(editor.canvas, Qt.Key.Key_End)
            self.settle()
            self.assertEqual(editor._selected_job(), job)
            self.assertEqual(editor.job.currentText(), "Existing terminal window")
            self.assertNotIn("unavailable", editor.shell_note.text().lower())
            self.assertNotIn(target["title"], " ".join(editor.job.itemText(i) for i in range(editor.job.count())))
            QTest.keyClick(editor.canvas, Qt.Key.Key_Return)
            self.settle()
            self.assertEqual(editor._document(self.window._profile_settings())["zones"][0]["job"], job)
            editor.new_zone.click()
            self.settle()
            self.assertFalse(any(str(editor.job.itemData(i)).startswith("shell:") for i in range(editor.job.count())))

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        actions_on_for(self, "test_new_zone_action_never_enumerates_private_windows",
                       "test_saved_shell_zone_retains_identity_without_window_discovery")
        targets = ["motion.reduced"]
        if sys.platform == "win32":
            targets.append("file_drag_win.NativeFileDrag._start_helper")
        for target in targets:
            patcher = mock.patch(target, return_value=True if target == "motion.reduced" else None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.folder = tempfile.TemporaryDirectory(prefix="winzone-")
        self.addCleanup(self.folder.cleanup)
        self.path = write_synthetic_settings(Path(self.folder.name))
        settings = app_config.load_settings(self.path)
        settings["peers"] = settings["peers"][:1]
        self.peer = settings["peers"][0]["id"]
        self.own = settings["machine_id"]
        displays = {"1": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                    "2": {"x": 1920, "y": 0, "w": 1920, "h": 1080}}
        settings["layout"] = {
            self.own: {"x": 0, "y": 0, "w": 320, "h": 90, "displays": displays},
            self.peer: {"x": 320, "y": 0, "w": 320, "h": 90, "displays": displays}}
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        app_config.write_settings(self.path, settings)
        display_map = mock.patch.object(kvm.platform_parts.desktop, "display_map", return_value={
            key: return_edge.Rect(data["x"], data["y"], data["w"], data["h"])
            for key, data in displays.items()})
        display_map.start()
        self.addCleanup(display_map.stop)
        self.window = SyntheticWindow(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._own_display_map = {key: return_edge.Rect(data["x"], data["y"], data["w"], data["h"])
                                        for key, data in displays.items()}
        self.window._live = lambda _peer: True
        self.window._gone = lambda _peer: False
        self.window._design_peer_caps = lambda: {self.peer: {"layout", "profiles", "desk_zone_registers_v1"}}
        self.window._reflect_ways()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(900, 800)
        self.window._select_page("crossing")
        self.window.show()
        self.settle()
        self.addCleanup(self.close_window)

    def settle(self):
        for _ in range(7):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def close_window(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_toolbar_is_exclusive_and_starts_in_select(self):
        buttons = self.window.crossing_tool_buttons
        self.assertEqual(list(buttons), ["select", "clear", "reset", "draw", "redraw"])
        self.assertEqual([key for key, button in buttons.items() if button.isChecked()], ["select"])
        editor = self.window.crossing_zone_editor
        self.assertTrue(all(self.window.crossing_page.mapping_tools.isAncestorOf(button)
                            for key, button in buttons.items()))
        self.assertFalse(hasattr(self.window, "crossing_lock_button"))
        self.assertFalse(self.window.crossing_stage.isHidden())
        self.assertTrue(self.window.atlas_canvas.isVisibleTo(self.window))
        # The 7-button paint toolbar lives in the Advanced edges deck with the zone editor.
        self.window.crossing_page.show_advanced_edges(True)
        self.assertTrue(self.window.crossing_page.mapping_tools.isVisibleTo(self.window))
        self.assertTrue(editor.precision_controls.isHidden())
        for key in ("select",):
            buttons[key].click()
            self.assertEqual([name for name, button in buttons.items() if button.isChecked()], [key])
            self.assertEqual(self.window.crossing_zone_editor.canvas.tool, key)
        buttons["clear"].click()
        self.assertTrue(buttons["clear"].isChecked())
        self.assertEqual(editor.canvas.tool, "clear-drawing")
        self.assertIn("remove its drawn crossing path", editor.heading.text())
        self.window.crossing_page.show_advanced_edges(False)
        self.assertFalse(self.window.crossing_stage.isHidden())
        self.assertEqual(self.window.atlas_canvas_hint.text(),
                         "Drag to arrange. Click an edge to change it. More tips")

    def test_escape_cancels_tools_before_window_quit(self):
        window = self.window
        with mock.patch.object(window, "quit") as quit_window, mock.patch.object(window, "hide") as hide:
            for receiver in (window, window.atlas_canvas, window.crossing_zone_editor.canvas):
                window.crossing_tool_buttons["reset"].click()
                QTest.keyClick(receiver, Qt.Key.Key_Escape)
                self.assertTrue(window.crossing_tool_buttons["select"].isChecked())
            quit_window.assert_not_called()
            hide.assert_not_called()
            with mock.patch.object(kvm.QSystemTrayIcon, "isSystemTrayAvailable", return_value=False):
                QTest.keyClick(window, Qt.Key.Key_Escape)
            quit_window.assert_called_once()

    def test_two_remote_displays_fill_selector(self):
        self.window._select_crossing_computer(self.peer)
        editor = self.window.crossing_zone_editor
        self.assertEqual(editor.display.count(), 2)
        self.assertEqual({editor.display.itemData(index)[0] for index in range(2)}, {"1", "2"})
        editor.display.setCurrentIndex(1)
        editor.refresh_context()
        self.assertEqual(editor._display, "2")
        self.assertTrue(all(editor.display.itemText(index) for index in range(2)))

    def test_drawing_edits_the_selected_edge_without_a_native_overlay(self):
        window = self.window
        self.assertEqual(window.crossing_tool_buttons["draw"].text(), "Draw it")
        drawing = {"display": "1", "path": [{"side": "right", "span": [0.0, 1.0]}]}
        window._save_drawing(self.peer, drawing)
        self.assertEqual(window.crossing_tool_buttons["draw"].text(), "Draw it")
        with mock.patch.object(window, "_ledger_draw") as draw:
            window.crossing_tool_buttons["draw"].click()
            draw.assert_not_called()
        self.assertEqual(window.crossing_zone_editor.canvas.tool, "draw")

    def test_redraw_replaces_the_started_zone_and_keeps_its_job_and_identity(self):
        window = self.window
        original_path = [{"side": "left", "span": [.25, .65]}]
        job = {"kind": "wrap"}
        document = desk_zones.paint(desk_zones.empty(), self.own, "1", original_path, job,
                                    zone_id="redraw-target")
        self.assertTrue(window._save_zone_document(document))
        editor = window.crossing_zone_editor
        canvas = editor.canvas
        rect = canvas._screen_rect()
        start = QPointF(rect.left(), rect.top() + rect.height() * .4)
        end = QPointF(rect.left(), rect.top() + rect.height() * .6)
        editor._set_mode("redraw")
        canvas.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, start, start,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, end, end,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, end, end,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.settle()
        zones = editor._document(window._profile_settings())["zones"]
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["id"], "redraw-target")
        self.assertEqual(zones[0]["job"], job)
        self.assertEqual(zones[0]["path"], [{"side": "left", "span": [.4, .6]}])

    def test_redraw_started_off_zone_shows_recovery_note_without_saving(self):
        window = self.window
        document = desk_zones.paint(desk_zones.empty(), self.own, "1",
            [{"side": "left", "span": [.25, .65]}], {"kind": "wrap"}, zone_id="redraw-target")
        self.assertTrue(window._save_zone_document(document))
        editor = window.crossing_zone_editor
        canvas = editor.canvas
        rect = canvas._screen_rect()
        start = QPointF(rect.left(), rect.top() + rect.height() * .8)
        end = QPointF(rect.left(), rect.top() + rect.height() * .9)
        editor._set_mode("redraw")
        canvas.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, start, start,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, end, end,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, end, end,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.settle()
        zones = editor._document(window._profile_settings())["zones"]
        self.assertEqual(zones[0]["id"], "redraw-target")
        self.assertEqual(zones[0]["path"], [{"side": "left", "span": [.25, .65]}])
        self.assertEqual(editor.error.text(), "Start on a zone to redraw it.")

    def test_redraw_click_on_a_zone_does_not_save(self):
        window = self.window
        document = desk_zones.paint(desk_zones.empty(), self.own, "1",
            [{"side": "left", "span": [.25, .65]}], {"kind": "wrap"}, zone_id="redraw-target")
        self.assertTrue(window._save_zone_document(document))
        editor = window.crossing_zone_editor
        canvas = editor.canvas
        rect = canvas._screen_rect()
        point = QPointF(rect.left(), rect.top() + rect.height() * .4)
        editor._set_mode("redraw")
        before = editor._document(window._profile_settings())
        canvas.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, point, point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease, point, point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.settle()
        self.assertEqual(editor._document(window._profile_settings()), before)

    def seed_zone(self, computer, display, path):
        """Save a painted zone the way an older build did, so the map and editor still read it."""
        window = self.window
        document = desk_zones.paint(window.crossing_zone_editor._document(window._profile_settings()),
                                    computer, display, path, None, zone_id="seed-" + display + computer[:4])
        self.assertTrue(window._save_zone_document(document))

    def test_profile_with_painted_zones_still_loads_and_draws_on_the_map(self):
        from PySide6.QtGui import QImage
        window = self.window
        document = desk_zones.empty()
        for zone_id, side, span, job in (
                ("old-cross", "right", [0., .4], {"kind": "cross", "target": self.peer}),
                ("old-action", "left", [.2, .6], {"kind": "desktop", "number": 3}),
                ("old-blocked", "top", [.1, .9], None)):
            document = desk_zones.paint(document, self.own, "1", [{"side": side, "span": span}], job,
                                        zone_id=zone_id)
        self.assertTrue(window._save_zone_document(document))
        window._refresh_crossing_tools()
        self.settle()
        ids = {"old-cross", "old-action", "old-blocked"}
        self.assertEqual({zone["id"] for zone in window.atlas_canvas.desk_zone_document["zones"]}, ids)
        self.assertEqual({zone["id"] for zone in
                          window.crossing_zone_editor._document(window._profile_settings())["zones"]}, ids)
        image = QImage(window.atlas_canvas.size(), QImage.Format.Format_ARGB32)
        window.atlas_canvas.render(image)
        self.assertFalse(image.isNull())
        for name in ("paint_mode", "erase_mode", "set_paint_mode", "on_zone_paint"):
            self.assertFalse(hasattr(window.atlas_canvas, name), name)
        self.assertFalse(hasattr(window, "clear_zones_button"))
        self.assertNotIn("paint", window.crossing_tool_buttons)
        self.assertNotIn("erase", window.crossing_tool_buttons)

    def test_redraw_is_after_draw_and_disables_with_locked_map(self):
        buttons = self.window.crossing_tool_buttons
        self.assertEqual([button.text() for button in buttons.values()],
                         ["Select", "Clear", "Reset a screen", "Draw it", "Redraw"])
        self.assertFalse(buttons["redraw"].isEnabled())
        self.seed_zone(self.own, "1", [{"side": "left", "span": [.2, .7]}])
        self.window._refresh_crossing_tools()
        self.assertTrue(buttons["redraw"].isEnabled())
        canvas = self.window.crossing_zone_editor.canvas
        self.window._toggle_screen_lock(canvas.computer, canvas.display)
        self.window._refresh_crossing_tools()
        self.assertFalse(buttons["redraw"].isEnabled())

    def test_clear_zones_only_clears_selected_display(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        self.assertFalse(hasattr(window, "clear_zones_button"))
        document = {"version": desk_zones.VERSION, "zones": [
            {"id": "first", "computer": self.own, "display": "1",
             "path": [{"side": "top", "span": [0.0, 1.0]}], "job": None},
            {"id": "second", "computer": self.own, "display": "2",
             "path": [{"side": "top", "span": [0.0, 1.0]}], "job": None}], "notches": []}
        self.assertTrue(window._save_zone_document(document))
        reset = window.crossing_tool_buttons["reset"]
        self.assertTrue(reset.isVisibleTo(window))
        reset.click()
        self.assertTrue(reset.isChecked())
        rect = window.crossing_zone_editor.canvas._screen_rect()
        QTest.mouseClick(window.crossing_zone_editor.canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        remaining = window.crossing_zone_editor._document(window._profile_settings())
        self.assertEqual([zone["id"] for zone in remaining["zones"]], ["second"])

    def test_clear_drawing_ignores_drags_just_outside_a_screen(self):
        window = self.window
        editor = window.crossing_zone_editor
        canvas = editor.canvas
        window.crossing_tool_buttons["clear"].click()
        rect = canvas._screen_rect()
        start = QPoint(round(rect.left() - 11), round(rect.center().y()))
        end = QPoint(start.x(), start.y() + 8)
        before = editor._document(window._profile_settings())
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        self.settle()
        after = editor._document(window._profile_settings())
        self.assertEqual(after, before)
        self.assertIsNone(canvas._gesture)

    def test_main_window_constructs_without_the_removed_tree_api(self):
        self.assertIsNotNone(self.window.crossing_page)
        source = Path(kvm.__file__).with_name("feature_ledger.py").read_text(encoding="utf-8")
        self.assertNotIn("setFirstItemColumnSpanned", source)

    def test_zone_controls_fit_at_640_with_two_displays(self):
        window = self.window
        window.crossing_page.show_advanced_edges(True)
        self.seed_zone(self.own, "1", [{"side": "top", "span": [0.25, 0.75]}])
        window.resize(640, 1080)
        self.settle()
        editor = window.crossing_zone_editor
        zone = editor.canvas.zones[0]
        editor.canvas.selected_zone = zone["id"]
        editor._selection_changed()
        self.settle()
        remove = editor.remove_zone
        self.assertLessEqual(remove.mapTo(editor, QPoint(remove.width(), 0)).x(), editor.width())
        self.assertGreater(editor.display.width(), editor.display.fontMetrics().horizontalAdvance("Display 1"))

    def test_paired_shortcut_only_cancels_tools_and_disables_edge_editing(self):
        window = self.window
        window.crossing_tool_buttons["reset"].click()
        window._set_crossing_mode("shortcut")
        self.assertTrue(window.crossing_tool_buttons["select"].isChecked())
        for tool in ("reset", "draw", "redraw"):
            self.assertFalse(window.crossing_tool_buttons[tool].isEnabled())
        window._set_crossing_mode("edges")
        self.assertTrue(window.crossing_tool_buttons["reset"].isEnabled())


if __name__ == "__main__":
    unittest.main()
