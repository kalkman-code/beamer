"""Batch 01 Crossing profile, offline map, lock, Reset and corner acceptance."""

import copy
import unittest
from unittest import mock

import app_config
import test_crossing_page_parity as fixture
from PySide6.QtCore import QPoint, Qt, QRectF
from PySide6.QtGui import QImage, QTextLayout
from PySide6.QtTest import QTest
from PySide6.QtTest import QSignalSpy
from core import crossing_state, ways, desk_zones, return_edge
from zone_painter import ZoneCanvas


class Batch01Crossing(unittest.TestCase):
    def setUp(self):
        if self._testMethodName in {
            "test_profile_is_above_crossing_on_overview_and_starts_with_desk",
            "test_draw_tool_exits_arrangement_and_leaves_the_edge_editor_ready",
            "test_profile_keeps_linked_mac_on_the_map_while_local_display_is_unknown",
        }:
            self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))
        fixture.CrossingPageParityTests.setUp(self)

    tearDown = fixture.CrossingPageParityTests.tearDown
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    _close_window = fixture.CrossingPageParityTests._close_window
    _open_window = fixture.CrossingPageParityTests._open_window

    def test_clear_is_disabled_while_viewing_another_computers_profile(self):
        from unittest import mock

        with mock.patch.object(self.window, "_profile_remote", return_value=True), \
                mock.patch.object(self.window, "_profile_read_only", return_value=False):
            self.window._refresh_crossing_tools()
        self.assertFalse(self.window.crossing_tool_buttons["clear"].isEnabled())

    def test_profile_is_above_crossing_on_overview_and_starts_with_desk(self):
        window = self.window
        page = window.crossing_page
        editor = window.crossing_zone_editor
        fixture.settle(window)
        layout = page.main.layout()
        map_panel, _heading, _scope, _rows = page.sections["map"]
        self.assertIs(layout.itemAt(0).widget(), map_panel)
        self.assertTrue(page.map_editor_row.isAncestorOf(editor))
        self.assertIs(editor.layout().itemAt(0).widget(), editor.canvas)
        window._select_page("overview")
        fixture.settle(window)
        overview = window.overview_page
        top = overview.groups["profile"]
        self.assertTrue(overview.header.isAncestorOf(top))
        self.assertLess(overview.header.geometry().bottom(), overview.panel.y())
        self.assertTrue(top.isAncestorOf(overview.controls["profile"]))
        self.assertEqual(overview.controls["profile"].currentText(), "Desk")
        self.assertEqual(overview.profile_manage.text(), "Manage profiles")

    def test_draw_tool_exits_arrangement_and_leaves_the_edge_editor_ready(self):
        from unittest import mock

        window = self.window
        page = window.crossing_page
        displays = mock.patch.object(window, '_own_displays', return_value={
            '0': return_edge.Rect(0, 0, 1920, 1080)})
        displays.start()
        self.addCleanup(displays.stop)
        window.crossing_zone_editor.refresh_context()
        window._refresh_crossing_tools()
        self.assertEqual(window.crossing_zone_editor.display.count(), 1)
        page.show_advanced_edges(True)
        fixture.settle(window)
        self.assertTrue(page.showing_advanced_edges)

        draw = window.crossing_tool_buttons["draw"]
        page.scroll.ensureWidgetVisible(draw)
        fixture.settle(window)
        self.assertTrue(draw.isVisibleTo(page))
        self.assertTrue(draw.isEnabled())
        QTest.mouseClick(draw, Qt.MouseButton.LeftButton)
        fixture.settle(window)

        self.assertTrue(window.crossing_zone_editor.isVisible())
        self.assertTrue(window.crossing_tool_buttons["draw"].isChecked())
        self.assertEqual(window.crossing_zone_editor._mode, "draw")

    def test_offline_paired_peer_keeps_a_dim_selectable_tile(self):
        peer = self.peers[0]["id"]
        window = self.window
        own = self.window._config.machine_id
        canvas = ZoneCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.resize(500, 320)
        context = {"settings": {"machine_id": own}, "computer": own, "display": "0",
                   "atlas": {own: {"displays": {"0": {}}, "linked": True},
                             peer: {"displays": {"0": {}}, "linked": False}},
                   "labels": {own: "This PC", peer: "MacBook Pro"}}
        texts = []

        class RecordingLayout(QTextLayout):
            # 55697e6b1 lays the map captions out with QTextLayout and paints them with draw().
            def draw(self, *args):
                texts.append(self.text())
                return super().draw(*args)

        from unittest import mock
        with mock.patch("zone_painter.QTextLayout", RecordingLayout):
            canvas.set_atlas(context, {"zones": [], "notches": []})
            frames = canvas.map_frames()
            peer_rect = next(rect for computer, _display, _label, rect in frames if computer == peer)
            own_rect = next(rect for computer, _display, _label, rect in frames if computer == own)
            self.assertFalse(canvas.atlas[peer]["linked"])
            image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
            canvas.render(image)
        # c8d84ea86 "Label every Beamer map screen tile" draws the computer, screen and status
        # as three lines, so the offline status follows the peer's own name and screen.
        index = texts.index("MacBook Pro")
        self.assertEqual(texts[index:index + 3], ["MacBook Pro", "Screen 1", "Offline"])
        own_index = texts.index("This PC")
        self.assertEqual(texts[own_index:own_index + 3], ["This PC", "Screen 1", "Editing"])
        offline_pixel = image.pixelColor(round(peer_rect.left() + 12), round(peer_rect.top() + 12))
        online_pixel = image.pixelColor(round(own_rect.left() + 12), round(own_rect.top() + 12))
        self.assertNotEqual(offline_pixel, online_pixel)
        selected = QSignalSpy(canvas.displaySelected)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                         pos=QPoint(round(peer_rect.center().x()), round(peer_rect.center().y())))
        self.assertEqual(selected.count(), 1)
        self.assertEqual(selected.at(0), [peer, "0"])

    def test_each_screen_tile_has_its_own_padlock_that_blocks_paint_gestures_on_that_screen_only(self):
        window = self.window
        own = window._config.machine_id
        locks = {(own, "0"): False, (own, "1"): False}
        canvas = ZoneCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.resize(600, 320)
        context = {"settings": {"machine_id": own}, "computer": own, "display": "0",
                   "atlas": {own: {"displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                                                 "1": {"x": 1920, "y": 0, "w": 1920, "h": 1080}},
                                   "linked": True}},
                   "labels": {own: "This PC"}, "screen_locked": lambda computer, display: locks[(computer, display)]}
        canvas.set_atlas(context, {"zones": [], "notches": []})
        canvas.show()
        frames = {(computer, display): rect for computer, display, _label, rect in canvas.map_frames()}
        self.assertEqual(set(frames), set(locks))
        self.assertEqual(set(canvas.padlocks), set(frames))
        padlock = canvas.padlocks[(own, "0")]
        self.assertEqual(padlock.accessibleName(), "Lock Screen 1 on This PC")
        self.assertIn("cannot change", padlock.toolTip())
        # A fixed corner of the tile, clear of the edge and corner hit bands.
        rect = frames[(own, "0")]
        self.assertTrue(rect.contains(QRectF(padlock.geometry())))
        self.assertGreater(padlock.x(), rect.center().x())
        self.assertLess(padlock.y(), rect.center().y())
        toggled = QSignalSpy(canvas.padlockToggled)
        padlock.click()
        self.assertEqual(toggled.at(0), [own, "0"])
        locks[(own, "0")] = True
        canvas.set_atlas(context, {"zones": [], "notches": []})
        self.assertTrue(canvas.locked)
        self.assertEqual(padlock.accessibleName(), "Unlock Screen 1 on This PC")
        self.assertEqual(canvas.padlocks[(own, "1")].accessibleName(), "Lock Screen 2 on This PC")
        resets = []
        canvas.on_tool_reset = lambda: resets.append(True)
        canvas.set_tool("paint")
        finished = QSignalSpy(canvas.pathFinished)
        left = rect.left()
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(round(left), round(rect.top() + 30)))
        QTest.mouseMove(canvas, QPoint(round(left), round(rect.bottom() - 30)))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(round(left), round(rect.bottom() - 30)))
        self.assertEqual(finished.count(), 0)
        self.assertEqual((canvas.tool, resets), ("select", [True]))
        # Picking the other screen reads its own padlock: it stays editable.
        other = frames[(own, "1")]
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=other.center().toPoint())
        self.assertFalse(canvas.locked)

    def test_a_window_padlock_toggle_saves_per_screen_and_gates_the_tools_and_ledger(self):
        from core import profiles
        from unittest import mock
        window = self.window
        editor = window.crossing_zone_editor
        canvas = editor.canvas
        peer = self.peers[0]["id"]
        displays = mock.patch.object(window, "_own_displays", return_value={"0": return_edge.Rect(0, 0, 1920, 1080)})
        displays.start()
        self.addCleanup(displays.stop)
        window._select_crossing_computer(peer)
        editor.refresh_context()
        fixture.settle(window)
        self.assertFalse(hasattr(window, "crossing_lock_button"), "the map-wide Lock button is gone")
        key = (canvas.computer, canvas.display)
        self.assertTrue(key[0] and key[1], key)
        window._set_crossing_tool("reset")
        window._toggle_screen_lock(*key)
        fixture.settle(window)
        settings = window._profile_settings()
        self.assertTrue(profiles.screen_locked(settings, *key))
        self.assertNotIn("crossing_map_locked", app_config.load_settings(self.path))
        self.assertTrue(window._selected_screen_locked())
        for tool in ("clear", "reset", "draw"):
            self.assertFalse(window.crossing_tool_buttons[tool].isEnabled(), tool)
        window._set_crossing_tool("reset")
        self.assertEqual(canvas.tool, "select")
        window._ledger_draw(peer)
        self.assertIsNone(getattr(window, "_drawing", None))
        # The lock is saved in the profile, so a reload still reads it.
        self.assertTrue(profiles.screen_locked(app_config.load_settings(self.path), *key))
        window._toggle_screen_lock(*key)
        fixture.settle(window)
        self.assertFalse(window._selected_screen_locked())
        self.assertTrue(window.crossing_tool_buttons["reset"].isEnabled())

    def test_arrange_padlocks_cover_each_screen_and_sync_back_to_map(self):
        from core import profiles

        window = self.window
        own = window._config.machine_id
        page = window.crossing_page
        canvas = window.atlas_canvas
        fixture.settle(window)

        # Easy mode hides always-on padlock buttons from inside screen tiles; locks are toggled
        # via the click popover, right-click menu, or _toggle_screen_lock and sync to ZoneCanvas.
        for button in canvas.padlocks.values():
            self.assertFalse(button.isVisible())
        frames = {}
        for peer, tile in canvas.tiles.items():
            if peer in canvas.shelf_ids:
                continue
            displays = tile.get("displays") or {"0": {}}
            for display in displays:
                rect = (canvas.display_rect(peer, display).adjusted(2, 2, -2, -2)
                        if canvas._separate_screens(tile) else canvas.tile_rect(peer))
                frames[(peer, str(display))] = rect
        self.assertEqual(len(frames), 3)

        key = next(key for key in frames if key[0] == own)
        window._toggle_screen_lock(*key)
        fixture.settle(window)
        self.assertTrue(profiles.screen_locked(window._profile_settings(), *key))

        page.show_advanced_edges(True)
        fixture.settle(window)
        self.assertTrue(window.crossing_zone_editor.canvas.padlocks[key].locked)
        page.show_advanced_edges(False)
        fixture.settle(window)

    def test_a_locked_screen_tile_cannot_be_dragged_in_arrange_but_an_unlocked_one_can(self):
        from core import profiles
        window = self.window
        fixture.settle(window)
        canvas = window.atlas_canvas
        peer = self.peers[0]["id"]
        canvas.locked_at = lambda machine, display: machine == peer
        before = copy.deepcopy(canvas.tiles[peer])
        rect = canvas.tile_rect(peer)
        start = rect.center().toPoint()
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, start + QPoint(40, 0))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start + QPoint(40, 0))
        self.assertEqual(canvas.tiles[peer], before)
        canvas.locked_at = lambda machine, display: False
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, start + QPoint(40, 0))
        self.assertNotEqual(canvas.tiles[peer], before)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=start + QPoint(40, 0))

    def test_clear_tool_clears_clicked_peer_or_selected_peer_from_own_screen(self):
        window = self.window
        peer = self.peers[0]["id"]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        window._save_drawing(peer, drawing)
        fixture.settle(window)
        window.atlas_canvas.set_easy_mode(False)
        window._set_crossing_tool("clear")
        canvas = window.atlas_canvas
        rect = canvas.tile_rect(peer)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        fixture.settle(window)
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)
        self.assertEqual(window.crossing_zone_editor.heading.text(),
                         "Clear: click a computer to remove its drawn crossing path.")

        window._save_drawing(peer, drawing)
        window._select_crossing_computer(peer)
        own = window._config.machine_id
        rect = canvas.tile_rect(own)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        fixture.settle(window)
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)

    def test_reset_tool_resets_the_clicked_map_display(self):
        window = self.window
        own = window._config.machine_id
        from core.tests.crossing_harness import per_screen_layout
        from unittest import mock
        from core.tests import responder_harness
        monitors = [responder_harness.Rect(0, 0, 1920, 1080),
                    responder_harness.Rect(1920, 0, 1920, 1080)]
        self.enterContext(mock.patch.object(window, "_own_displays",
                                            return_value={str(index): rect
                                                          for index, rect in enumerate(monitors)}))
        window._select_page("crossing")
        window.crossing_zone_editor.refresh_context()
        fixture.settle(window)
        document = {"version": desk_zones.VERSION, "zones": [
            {"id": "first", "computer": own, "display": "0",
             "path": [{"side": "top", "span": [0.0, 1.0]}], "job": None},
            {"id": "second", "computer": own, "display": "1",
             "path": [{"side": "right", "span": [0.0, 1.0]}], "job": None}], "notches": []}
        self.assertTrue(window._save_zone_document(document))
        fixture.settle(window)
        tiles = per_screen_layout(own, "synthetic-peer")
        window.atlas_canvas.set_easy_mode(False)
        window.atlas_canvas.set_tiles({own: tiles[own]}, {own: "This PC"}, {}, own, own_id=own)
        window._set_crossing_tool("reset")
        rect = window.atlas_canvas.display_rect(own, "0")
        QTest.mouseClick(window.atlas_canvas, Qt.MouseButton.LeftButton,
                         pos=QPoint(round(rect.center().x()), round(rect.center().y())))
        fixture.settle(window)
        remaining = window.crossing_zone_editor._document(window._profile_settings())
        self.assertEqual([zone["id"] for zone in remaining["zones"]], ["second"])

    def test_clear_tool_works_in_the_zone_editor_with_click_and_keyboard(self):
        window = self.window
        peer = self.peers[0]["id"]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        from unittest import mock
        from core.tests import responder_harness
        self.enterContext(mock.patch.object(window, "_own_displays",
                                            return_value={"0": responder_harness.MONITORS[0]}))
        window._select_page("crossing")
        window.crossing_zone_editor.refresh_context()
        fixture.settle(window)
        window._save_drawing(peer, drawing)
        window._select_crossing_computer(peer)
        fixture.settle(window)
        window._set_crossing_tool("clear")
        canvas = window.crossing_zone_editor.canvas
        own = window._config.machine_id
        rect = next(rect for computer, _display, _label, rect in canvas.map_frames() if computer == own)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        fixture.settle(window)
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)
        self.assertEqual(window.crossing_zone_editor.heading.text(),
                         "Clear: click a computer to remove its drawn crossing path.")

        window._save_drawing(peer, drawing)
        window._set_crossing_tool("clear")
        QTest.keyClick(canvas, Qt.Key.Key_Enter)
        fixture.settle(window)
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)

        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        self.assertEqual(window.crossing_zone_editor.heading.text(),
                         "This computer has no drawn crossing path.")

    def test_clear_tool_keyboard_activation_empty_hint_and_lock(self):
        window = self.window
        peer = self.peers[0]["id"]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        window._save_drawing(peer, drawing)
        fixture.settle(window)
        window.atlas_canvas.set_easy_mode(False)
        window._set_crossing_tool("clear")
        window.atlas_canvas.selected = peer
        QTest.keyClick(window.atlas_canvas, Qt.Key.Key_Return)
        fixture.settle(window)
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)
        self.assertFalse(window._clear_drawing_from_map(peer))
        self.assertEqual(window.crossing_zone_editor.heading.text(), "This computer has no drawn crossing path.")
        window._reflect_ways()
        self.assertEqual(window.crossing_zone_editor.heading.text(), "This computer has no drawn crossing path.")
        other_peer = self.peers[1]["id"]
        window._save_drawing(other_peer, drawing)
        self.assertTrue(window._clear_drawing_from_map(other_peer))
        self.assertEqual(window.crossing_zone_editor.heading.text(),
                         "Clear: click a computer to remove its drawn crossing path.")
        window._save_drawing(peer, drawing)
        window.atlas_canvas.locked_at = lambda machine, display: machine == peer
        window.crossing_zone_editor.canvas.computer = peer
        window._refresh_crossing_tools()
        self.assertFalse(window.crossing_tool_buttons["clear"].isEnabled() and window._selected_screen_locked())
        rect = window.atlas_canvas.tile_rect(peer)
        QTest.mouseClick(window.atlas_canvas, Qt.MouseButton.LeftButton, pos=rect.center().toPoint())
        entry = next(row for row in app_config.load_settings(self.path)["peers"] if row["id"] == peer)
        self.assertIn("drawn", entry)

    def test_new_profile_names_beside_the_overview_picker(self):
        window = self.window
        window._select_page("overview")
        page = window.overview_page
        menu = page._profile_menu()
        menu.actions()[0].trigger()
        menu.deleteLater()
        fixture.settle(window)
        self.assertTrue(page.groups['profile'].isAncestorOf(page.profile_name_row))
        self.assertTrue(page.groups['profile'].isAncestorOf(page.profile_note))
        self.assertTrue(page.profile_name_row.isVisible())

    def test_profile_keeps_linked_mac_on_the_map_while_local_display_is_unknown(self):
        window = self.window
        mac = self.peers[0]["id"]
        own = window._config.machine_id
        canvas = window.crossing_zone_editor.canvas
        self.assertTrue(window._live(mac))
        with mock.patch.object(window, "_own_displays", return_value={}):
            self.assertTrue(window._profile_event(crossing_state.set_same_ways, True))
            window._select_page("overview")
            page = window.overview_page
            fixture.settle(window)
            menu = page._profile_menu()
            menu.actions()[0].trigger()
            menu.deleteLater()
            self.assertTrue(page.profile_name_row.isVisible())
            QTest.keyClicks(page.profile_name, "k")
            QTest.keyClick(page.profile_name, Qt.Key.Key_Return)
            choice = page.controls["profile"]
            QTest.keyClick(choice, Qt.Key.Key_End)
            self.assertEqual(choice.currentText(), "k")
            window._select_page("crossing")
            window.crossing_page.show_advanced_edges(True)
            fixture.settle(window)
            self.assertEqual(window.crossing_zone_editor.display.count(), 0)
            self.assertFalse(canvas.isEnabled())
            self.assertTrue(canvas.isVisible())
            self.assertIn(mac, window.atlas_canvas.tiles)
            frames = {(peer, display): (label, rect) for peer, display, label, rect in canvas.map_frames()}
            self.assertIn((own, "0"), frames)
            label, frame = frames[mac, "0"]
            self.assertEqual(label, "MacBook Pro\nScreen 1")
            self.assertTrue(canvas.atlas[mac]["linked"])
            self.assertTrue(frame.contains(QRectF(canvas.padlocks[mac, "0"].geometry())))
            self.assertEqual(page.profile_manage.x() - choice.geometry().right() - 1,
                             page.profile_controls.spacing())

    def test_reset_keeps_the_clear_tool_id_and_corner_map_round_trips_to_ledger_and_settings(self):
        window = self.window
        peer = self.peers[0]["id"]
        self.assertEqual(list(window.crossing_tool_buttons),
                         ["select", "clear", "reset", "draw", "redraw"])
        self.assertEqual(window.crossing_tool_buttons["clear"].text(), "Clear")
        self.assertEqual(window.crossing_tool_buttons["clear"].toolTip(),
                         "Clear: click a computer to remove its drawn crossing path.")
        self.assertEqual(window.crossing_tool_buttons["reset"].text(), "Reset a screen")
        self.assertIn("restore its automatic crossings", window.crossing_tool_buttons["reset"].toolTip())
        window._select_crossing_computer(peer)
        fixture.settle(window)
        canvas = window.atlas_canvas
        canvas.set_easy_mode(False)
        own = window._config.machine_id
        row = window.crossing_ledger.rows[peer].corner_grid.buttons["top_right"]
        for enabled in (True, False):
            rect = canvas.tile_rect(own)
            point = QPoint(round(rect.right()), round(rect.top()))
            self.assertEqual(canvas._corner_at(point), (peer, "top_right"))
            QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
            fixture.settle(window)
            saved = app_config.load_settings(self.path)
            self.assertEqual("top_right" in ways.ways(saved, peer)["corners"], enabled)
            self.assertEqual(row.isChecked(), enabled)


if __name__ == "__main__":
    unittest.main()
