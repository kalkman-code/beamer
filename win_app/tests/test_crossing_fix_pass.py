"""Regressions from the ledger review and the seven offscreen states."""

import threading
import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest

import app_config
import kvm_bridge_win as kvm
import theme
from core import desk_zones, protocol
from core.map_viewport import map_height
from core.return_edge import Rect
from core.tests import waiting
import test_crossing_page_parity as parity
from zone_painter import ZoneCanvas


class CrossingFixPass(unittest.TestCase):
    setUp = parity.CrossingPageParityTests.setUp
    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def test_extreme_displays_keep_every_caption_inside_the_editor(self):
        canvas = ZoneCanvas()
        self.addCleanup(canvas.deleteLater)
        shapes = ((1080, 3840), (3840, 1080), (100, 10000), (10000, 100), (400, 1920))
        for count in (1, 2, 5, 12):
            for width in (320, 640, 1004):
                with self.subTest(count=count, width=width):
                    canvas.resize(width, canvas.height())
                    displays = {str(i): dict(w=shapes[i % len(shapes)][0], h=shapes[i % len(shapes)][1])
                                for i in range(count)}
                    canvas.set_atlas(dict(atlas={'pc': {'displays': displays}},
                                          labels={'pc': 'Synthetic ' + 'Workstation' * 4},
                                          computer='pc', display='0'), desk_zones.empty())
                    occupied = []
                    for computer, display, label, tile in canvas.map_frames():
                        machine, screen = label.rsplit('\n', 1)
                        lock = QRectF(canvas.padlocks[computer, display].geometry())
                        self.assertTrue(QRectF(canvas.rect()).contains(lock))
                        if tile.contains(lock):
                            self.assertTrue(tile.adjusted(12, 12, -12, -12).contains(lock))
                        else:
                            self.assertGreaterEqual(lock.top() - tile.bottom(), 12)
                        captions = canvas._map_captions[computer, display]
                        self.assertEqual([item[0].text() for item in captions],
                                         [machine, screen, 'Editing' if display == '0' else 'Click to select'])
                        for text, origin, _height in captions:
                            self.assertGreater(text.lineCount(), 0)
                            self.assertTrue(QRectF(canvas.rect()).contains(text.boundingRect().translated(origin)))
                            for index in range(text.lineCount()):
                                line = text.lineAt(index)
                                self.assertLessEqual(line.naturalTextWidth(), line.width() + 1)
                                bounds = line.naturalTextRect().translated(origin)
                                self.assertFalse(any(bounds.intersects(other) for other in occupied))
                                self.assertFalse(bounds.intersects(lock))
                                occupied.append(bounds)
                        self.assertGreater(tile.height(), 0)
                    self.assertEqual(len(canvas.map_frames()), count)
                    self.assertFalse(canvas.grab().isNull())

    def test_keys_preserves_a_concurrent_link_save_and_other_peer_choices(self):
        peer = self.peers[0]["id"]
        load = app_config.load_settings
        started, finished = threading.Event(), threading.Event()
        threads = []
        def link_save():
            started.set()
            with app_config.SETTINGS_LOCK:
                saved = load(self.path)
                saved["peers"][0]["label"] = "Name learned on link"
                saved["peers"][1]["shortcut_cycle"] = False
                app_config.write_settings(self.path, saved)
            finished.set()
        def keys_read(path):
            saved = load(path)
            if not threads:
                thread = threading.Thread(target=link_save)
                threads.append(thread)
                thread.start()
                self.assertTrue(waiting.happened(started))
                finished.wait(.15)
            return saved
        with mock.patch.object(app_config, "load_settings", side_effect=keys_read):
            self.window._set_shortcut_cycle(peer, False)
        waiting.ended(threads[0])
        self.assertFalse(threads[0].is_alive())
        saved = load(self.path)
        self.assertEqual(saved["peers"][0].get("label"), "Name learned on link")
        self.assertFalse(saved["peers"][0]["shortcut_cycle"])
        self.assertFalse(saved["peers"][1]["shortcut_cycle"])

    def test_link_announcement_arranges_before_picture_without_early_target_send(self):
        peer = protocol.read_id(self.peers[0]["id"])
        for gap in (False, True):
            with self.subTest(gap=gap):
                saved = app_config.load_settings(self.path)
                if gap:
                    saved["layout"][self.peers[0]["id"]]["x"] = 600
                app_config.write_settings(self.path, saved)
                self.window._read_crossing()
                sent = []
                with mock.patch.object(self.window, "_peer_caps", return_value={peer: {"layout", "settings"}}), \
                     mock.patch.object(self.window, "_layout_capable", return_value={self.window._config.machine_id, self.peers[0]["id"]}), \
                     mock.patch.object(self.window, "_send_to", side_effect=lambda target, message: sent.append((target, message))):
                    messages = self.window._announce(peer)
                self.assertEqual([message["type"] for target, message in sent if target == peer], [])
                kinds = [message["type"] for message in messages]
                self.assertLess(kinds.index("arrangement"), kinds.index("settings"))

    def test_link_announcement_sends_nothing_while_holding_the_settings_lock(self):
        peer = protocol.read_id(self.peers[0]["id"])
        held = []
        record = lambda *args, **kwargs: held.append(app_config.SETTINGS_LOCK._is_owned())
        with mock.patch.object(self.window, "_peer_caps", return_value={peer: {"layout", "settings"}}), \
             mock.patch.object(self.window, "_layout_capable", return_value={self.window._config.machine_id, self.peers[0]["id"]}), \
             mock.patch.object(self.window, "_carry_desk", side_effect=record), \
             mock.patch.object(self.window, "_send_to"):
            self.window._announce(peer)
        self.assertEqual(held, [False])

    def test_worker_own_displays_reads_a_copy_of_the_gui_cache(self):
        from display_map_fixture import refresh_own_displays
        desktop = mock.Mock()
        desktop.display_map.return_value = {"screen": Rect(0, 0, 160, 100)}
        with mock.patch.object(self.window, "_refresh_own_displays",
                               refresh_own_displays.__get__(self.window)), \
             mock.patch.object(self.window.sender, "_desktop_module", return_value=desktop), \
             mock.patch.object(kvm, "_NATIVE_PLATFORM", "linux"):
            self.window._displays_changed()
            desktop.display_map.reset_mock()
            result = []
            thread = threading.Thread(target=lambda: result.append(self.window._own_displays()))
            thread.start()
            thread.join(waiting.HANG_SECONDS)
            self.assertEqual(result, [{"screen": Rect(0, 0, 160, 100)}])
            desktop.display_map.assert_not_called()
            result[0].clear()
            self.assertTrue(self.window._own_displays())

    def test_a_screen_the_portal_reports_after_qt_reaches_the_map(self):
        import desktop_portal
        from display_map_fixture import refresh_own_displays
        one, two = Rect(0, 0, 1280, 800), Rect(1280, 0, 1024, 768)
        self.addCleanup(desktop_portal.set_zones, [])
        self.addCleanup(setattr, desktop_portal, "_screens", [])
        desktop_portal._screens = [one]
        desktop_portal.set_zones([one])
        self.addCleanup(setattr, desktop_portal, "on_geometry", None)
        desktop_portal.on_geometry = self.window.bridge.portal_displays_changed.emit
        with mock.patch.object(self.window, "_refresh_own_displays",
                               refresh_own_displays.__get__(self.window)), \
             mock.patch.object(self.window.sender, "_desktop_module", return_value=desktop_portal), \
             mock.patch.object(desktop_portal, "refresh_qt_screens"), \
             mock.patch.object(kvm, "_NATIVE_PLATFORM", "linux"), \
             mock.patch.object(self.window, "_start_sending") as started:
            self.window._displays_changed()
            self.assertEqual(len(self.window._own_displays()), 1)
            for screens in ([one, two], [one]):
                desktop_portal._screens = screens
                self.window._displays_changed()
                worker = threading.Thread(target=desktop_portal.set_zones, args=(screens,))
                worker.start()
                worker.join(2)
                self.app.processEvents()
                self.assertEqual(len(self.window._own_displays()), len(screens))
                own = app_config.load_settings(self.window.config_path)["layout"][self.window._config.machine_id]
                self.assertEqual(len(own["displays"]), len(screens))
            started.reset_mock()
            self.window._portal_displays_changed()
            started.assert_not_called()

    def test_escape_cancels_jump_and_restores_empty_or_saved_chip(self):
        self.window._select_feature_capability("crossing-ways")
        parity.settle(self.window)
        row = self.window.crossing_ledger.rows[self.peers[0]["id"]]
        for value, text in (("", "Change jump shortcut ›"), ("alt+f18", "Alt F18 ›")):
            with self.subTest(value=value):
                self.window._ledger_jump(row.peer, value)
                row.jump.click()
                parity.settle(self.window)
                recorder = self.window.switching_shortcuts.rows['peer:' + row.peer]['recorder']
                self.assertTrue(recorder.isVisible())
                recorder.click()
                self.assertTrue(self.window.sender.jump_recording)
                QTest.keyClick(recorder, Qt.Key.Key_Escape)
                self.assertFalse(recorder.armed)
                self.assertFalse(self.window.sender.jump_recording)
                self.assertEqual(recorder.value, value)
                self.window.settings_filter.back()
                parity.settle(self.window)
                self.assertEqual(row.jump.key.text(), text)

    def test_empty_jump_uses_quiet_sans_text_and_keeps_recorded_chip(self):
        self.window._select_feature_capability("crossing-ways")
        parity.settle(self.window)
        row = self.window.crossing_ledger.rows[self.peers[0]["id"]]
        self.assertEqual(row.jump.property("vernier"), "plain")
        self.assertEqual(row.jump.key.font().family(), theme.font(theme.TYPE["note"]).family())
        self.window._ledger_jump(row.peer, "alt+f18")
        self.assertEqual(row.jump.property("vernier"), "keycap")
        parity.settle(self.window)
        self.assertEqual(row.clear.font().weight(), 400)
        row.clear.click()
        self.assertEqual(row.jump.property("vernier"), "plain")

    def test_checked_keys_indicator_has_a_visible_dark_tick(self):
        self.window._select_feature_capability("crossing-ways")
        parity.settle(self.window)
        check = self.window.crossing_ledger.rows[self.peers[0]["id"]].cycle
        check.setChecked(True)
        image = QImage(check.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        check.render(image)
        dark = sum(1 for y in range(max(0, check.height() // 2 - 5), min(check.height(), check.height() // 2 + 5))
                   for x in range(4, 14) if image.pixelColor(x, y).lightnessF() < .2)
        self.assertGreater(dark, 5)

    def test_grouped_canvas_toolbar_and_hint_keep_their_gaps_with_and_without_corner(self):
        self.window._select_feature_capability("crossing-overview")
        self.assertTrue(self.window.crossing_page.arranging)
        self.assertTrue(self.window.crossing_stage.isVisible())
        for width in (900, 960, 640):
            self.window.resize(width, 760)
            for corner in (False, True):
                with self.subTest(width=width, corner=corner):
                    self.window._write_ways(self.peers[0]["id"], corner=corner, corner_at="top_left")
                    parity.settle(self.window)
                    canvas, identify, hint = (self.window.atlas_canvas, self.window.identify_button,
                                              self.window.atlas_canvas_hint)
                    root = self.window.crossing_stage
                    self.assertTrue(root.isVisible())
                    self.assertTrue(self.window.crossing_page.sections['map'][0].isAncestorOf(identify))
                    bottom = canvas.mapTo(root, QPoint(0, canvas.height())).y()
                    self.assertTrue(root.isAncestorOf(hint))
                    self.assertTrue(self.window.crossing_page.sections['map'][0].isAncestorOf(root))
                    self.assertGreaterEqual(hint.mapTo(root, QPoint()).y(), bottom)

    def test_arranged_map_keeps_layout_margins_when_compact_or_toolbar_wraps(self):
        self.window._select_feature_capability("crossing-overview")
        stage = self.window.crossing_stage
        canvas = self.window.atlas_canvas
        self.window.identify_button.setText("Identify every screen on this shared desk")
        for border in (1, 3):
            stage.setStyleSheet(f"border: {border}px solid black;")
            for width, height in ((960, 760), (640, 480), (900, 760)):
                with self.subTest(border=border, width=width, height=height):
                    self.window.resize(width, height)
                    parity.settle(self.window)
                    self.assertTrue(stage.isVisible())
                    self.assertEqual(stage.frameWidth(), border)
                    hint = self.window.atlas_canvas_hint
                    self.assertTrue(stage.isAncestorOf(hint))
                    self.assertGreaterEqual(hint.mapTo(stage, QPoint()).y(),
                                            canvas.mapTo(stage, QPoint(0, canvas.height())).y())

    def test_wrapped_chips_have_room_for_every_line_in_the_edges_cell(self):
        self.window._select_feature_capability("crossing-ways")
        parity.settle(self.window)
        row = self.window.crossing_ledger.rows[self.peers[0]["id"]]
        self.window._ledger_side(row.peer, "top")
        self.window._ledger_side(row.peer, "bottom")
        for width in (900, 640):
            self.window.resize(width, 760)
            parity.settle(self.window)
            chips = row.edge_chips
            shown = [chip for chip in chips.chips.values() if not chip.isHidden()]
            self.assertEqual(len(shown), 4)
            self.assertGreaterEqual(chips.height(), chips.flow.heightForWidth(chips.width()))
            self.assertGreaterEqual(row.height(), chips.mapTo(row, QPoint()).y() + chips.height())
            for chip in shown:
                self.assertLessEqual(chip.geometry().right(), chips.width())
                self.assertLessEqual(chip.geometry().bottom(), chips.height())

    def test_narrow_jump_stays_beside_its_label(self):
        self.window._select_feature_capability("crossing-ways")
        self.window.resize(640, 700)
        parity.settle(self.window)
        row = self.window.crossing_ledger.rows[self.peers[0]["id"]]
        self.assertLess(row.jump.x(), 60)

    def test_wide_ledger_keeps_full_width_rows_with_table_header(self):
        self.window._select_feature_capability("crossing-ways")
        self.window.resize(1920, 900)
        parity.settle(self.window)
        self.assertFalse(self.window.crossing_ledger.narrow)
        self.assertTrue(self.window.crossing_ledger.header.isVisible())
        for row in self.window.crossing_ledger.rows.values():
            self.assertEqual(row.width(), self.window.crossing_ledger.width())
        self.window._select_feature_capability("crossing-overview")
        self.window.resize(1300, 900)
        parity.settle(self.window)
        self.assertTrue(self.window.crossing_stage.isVisible())
        self.assertTrue(self.window.atlas_canvas.isVisible())
        view = self.window.crossing_deck_scroll.viewport().height()
        self.assertEqual(self.window.atlas_canvas.height(), map_height(view))
        self.assertLess(self.window.atlas_canvas.height(), view)
        canvas = self.window.atlas_canvas
        stage = self.window.crossing_stage
        self.assertLessEqual(canvas.mapTo(stage, QPoint(0, canvas.height())).y(), stage.height())
        self.assertGreaterEqual(self.window.crossing_deck_scroll.viewport().height(), 200)

    def test_map_background_is_ground(self):
        self.window._select_feature_capability("crossing-overview")
        parity.settle(self.window)
        canvas = self.window.atlas_canvas
        self.assertTrue(canvas.isVisible())
        image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        canvas.render(image)
        self.assertEqual(image.pixelColor(20, 20).name(), theme.colour("ground"))


if __name__ == "__main__":
    unittest.main()
