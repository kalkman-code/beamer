"""Easy Crossing mode, six Arrange-view visual fixes, click popover, and Advanced edges deck (Qt)."""

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

import app_config
import diagram
import easy_edge_popover
import test_crossing_page_parity as parity
from actions_on_fixture import actions_on_for
from core import crossing_resistance, crossing_state, desk_zones, i18n, profiles
from core.tests.crossing_harness import per_screen_layout


class CrossingEasyQtTests(unittest.TestCase):
    def setUp(self):
        actions_on_for(self, "test_easy_edge_popover_rows_speak_state_and_follow_window_size",
                       "test_easy_edge_popover_edits_edge_thirds_corners_and_screen_lock")
        parity.CrossingPageParityTests.setUp(self)

    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def test_easy_mode_is_default_crossing_page_with_identify_and_contextual_fixes(self):
        window = self.window
        page = window.crossing_page
        # parity.setUp sets legacy methods=[], parts=[] (which intentionally triggers Advanced);
        # restore default touching-edge intent to verify the clean Easy default state.
        for peer, side in ((self.peers[0]["id"], "right"), (self.peers[1]["id"], "left")):
            app_config.set_ways(self.path, peer, side=side, methods=["edge"],
                                parts=["start", "middle", "end"], corner="top_left")
        window._read_crossing()
        page.refresh_states()
        parity.settle(window)

        self.assertTrue(page.main.isVisible())
        self.assertFalse(page.showing_advanced_edges)
        self.assertTrue(page.advanced_edges.isHidden())
        self.assertTrue(window.atlas_canvas.isVisibleTo(page))
        self.assertTrue(window.atlas_canvas.easy_mode)
        self.assertTrue(page.arrange_button.isHidden())
        self.assertTrue(page.screen_panel.isHidden())
        self.assertTrue(page.overlap_fix.isHidden())
        self.assertTrue(page.sections["map"][0].isAncestorOf(window.identify_button))
        self.assertTrue(window.match_real_sizes_button.isVisibleTo(page))
        self.assertEqual(window.match_real_sizes_button.toolTip(),
                         "Sets each screen to its real size. This replaces sizes you typed in.")
        self.assertTrue(window.fit_map_button.isVisibleTo(page))
        self.assertEqual(
            window.atlas_canvas_hint.text(),
            "Drag to arrange. Click an edge to change it. More tips",
        )
        self.assertTrue(page.easy_legend.isVisibleTo(page))
        self.assertTrue(page.crossing_sharing.isVisibleTo(page))
        self.assertIs(page.crossing_sharing.control, window.same_ways_switch)
        self.assertTrue(page.advanced_active_banner_body.isHidden())
        self.assertTrue(page.upgrade_notice_banner_body.isHidden())
        self.assertTrue(page.shared_custom_banner_body.isHidden())

    def test_select_and_set_two_crossing_distances_on_the_map(self):
        window = self.window
        page = window.crossing_page
        for index, peer in enumerate(self.peers):
            app_config.set_ways(self.path, peer["id"], side=("right", "left")[index],
                                methods=["edge"], parts=["start", "middle", "end"], corner="top_left")
        window._read_crossing()
        parity.settle(window)
        self.assertTrue(page.same_resistance.isChecked())
        page.same_resistance.click()
        parity.settle(window)
        segments = window.atlas_canvas.resistance_segments()
        self.assertEqual(len(segments), 2)
        for index, (_key, start, end) in enumerate(segments):
            pos = QPoint(round((start[0] + end[0]) / 2), round((start[1] + end[1]) / 2))
            modifiers = Qt.KeyboardModifier.ShiftModifier if index else Qt.KeyboardModifier.NoModifier
            QTest.mouseClick(window.atlas_canvas, Qt.MouseButton.LeftButton, modifiers, pos)
        self.assertEqual(page.resistance_selection, {key for key, *_ in segments})
        page.edge_distance.setValue(73)
        page._save_resistance_selection()
        parity.settle(window)
        saved = app_config.load_settings(self.path)["crossing_resistance"]
        self.assertEqual(saved["distances"], dict.fromkeys(page.resistance_selection, 73))
        self.assertEqual({page.resistance_value(key) for key in page.resistance_selection}, {73})

    def resistance_map(self):
        window = self.window
        self.enterContext(mock.patch.object(window, "_stop_sending"))
        page = window.crossing_page
        settings = app_config.load_settings(self.path)
        own = settings["machine_id"]
        right = self.peers[0]["id"]
        settings["layout"][own].update(w=320, displays={
            "0": dict(x=0, y=0, w=160, h=100), "1": dict(x=160, y=0, w=160, h=100)})
        settings["layout"][right]["x"] = 320
        app_config.write_settings(self.path, settings)
        window._read_crossing()
        page.same_resistance.click()
        parity.settle(window)
        local = crossing_resistance.pair("0", "", "1")
        peer = crossing_resistance.pair("1", right, "0")
        return local, peer

    def resistance_labels(self):
        atlas = self.window.atlas_canvas
        painter = mock.Mock()
        painter.fontMetrics.return_value = atlas.fontMetrics()
        atlas._paint_resistance(painter)
        return {call.args[-1]: call.args[0] for call in painter.drawText.call_args_list}

    def test_local_off_label_fits_without_covering_screen_numbers(self):
        self.resistance_map()
        self.addCleanup(i18n.install, i18n.language())
        i18n.install("es")
        self.window.resize(640, 800)
        parity.settle(self.window)
        atlas = self.window.atlas_canvas
        atlas.render(QImage(atlas.size(), QImage.Format.Format_ARGB32))
        label = self.resistance_labels()[i18n.tr("Off")]
        self.assertTrue(atlas.rect().contains(label.toAlignedRect()))
        self.assertEqual(sum(machine == atlas._own_id() for machine, *_ in atlas.display_number_rects), 2)
        for *_screen, number in atlas.display_number_rects:
            self.assertFalse(label.intersects(number))

    def test_distance_labels_leave_every_number_clear_on_a_four_screen_desk(self):
        self.resistance_map()
        window = self.window
        settings = app_config.load_settings(self.path)
        settings["layout"][self.peers[1]["id"]].update(x=-160, y=0)
        app_config.write_settings(self.path, settings)
        window._read_crossing()
        atlas = window.atlas_canvas
        own = atlas._own_id()
        for local in (False, True):
            if window.own_screens_switch.isChecked() != local:
                window.own_screens_switch.click()
            for width in (640, 680, 720, 760, 800, 840):
                with self.subTest(local=local, width=width):
                    window.resize(width, 800)
                    parity.settle(window)
                    atlas.render(QImage(atlas.size(), QImage.Format.Format_ARGB32))
                    painter = mock.Mock()
                    painter.fontMetrics.return_value = atlas.fontMetrics()
                    atlas._paint_resistance(painter)
                    labels = [call.args[0] for call in painter.drawText.call_args_list]
                    self.assertEqual(len(labels), 3)
                    self.assertEqual(sum(machine == own for machine, *_ in atlas.display_number_rects), 2)
                    for index, label in enumerate(labels):
                        self.assertTrue(atlas.rect().contains(label.toAlignedRect()))
                        for *_screen, number in atlas.display_number_rects:
                            self.assertFalse(label.intersects(number))
                        for other in labels[index + 1:]:
                            self.assertFalse(label.intersects(other))

    def test_local_resistance_off_ignores_map_clicks_and_keeps_the_peer_editable(self):
        local, peer = self.resistance_map()
        window = self.window
        atlas = window.atlas_canvas
        page = window.crossing_page

        def click(key, extend=False):
            segments = {k: (a, b) for k, a, b in atlas.resistance_segments()}
            start, end = segments[key]
            pos = QPoint(*(round((a + b) / 2) for a, b in zip(start, end)))
            modifiers = Qt.KeyboardModifier.ShiftModifier if extend else Qt.KeyboardModifier.NoModifier
            QTest.mouseClick(atlas, Qt.MouseButton.LeftButton, modifiers, pos)

        self.assertIn("Off", self.resistance_labels())
        click(local)
        self.assertEqual(page.resistance_selection, set())
        self.assertTrue(page.resistance_value_row.isHidden())
        self.assertIn("Local resistance is off", page.resistance_caption.text())
        with mock.patch.object(window, "_profile_event") as save:
            page._save_resistance_selection()
            save.assert_not_called()

        window.own_screens_switch.click()
        click(local)
        self.assertFalse(page.resistance_value_row.isHidden())
        page.edge_distance.setValue(73)
        page._save_resistance_selection()
        click(peer, extend=True)
        self.assertEqual(page.resistance_selection, {local, peer})
        window.own_screens_switch.click()
        self.assertEqual(page.resistance_selection, {peer})
        self.assertIn("Off", self.resistance_labels())
        self.assertNotIn("73 px", self.resistance_labels())
        page.edge_distance.setValue(0)
        click(local, extend=True)
        self.assertEqual(page.resistance_selection, {peer})
        page._save_resistance_selection()
        saved = app_config.load_settings(self.path)[crossing_resistance.KEY]
        self.assertEqual(saved["distances"], {local: 73, peer: 0})
        self.assertIn("0 px", self.resistance_labels())
        window.own_screens_switch.click()
        self.assertNotIn("Off", self.resistance_labels())
        self.assertIn("73 px", self.resistance_labels())
        click(local)
        self.assertEqual(page.edge_distance.value(), 73)

    def test_select_screen_and_override_pointer_landing(self):
        window = self.window
        page = window.crossing_page
        settings = app_config.load_settings(self.path)
        own = settings["machine_id"]
        settings["layout"][own]["displays"] = {"0": dict(x=0, y=0, w=1920, h=1080)}
        app_config.write_settings(self.path, settings)
        window._read_crossing()
        parity.settle(window)
        window._reflect_ways()
        point = window.atlas_canvas.display_rect(own, "0").center().toPoint()
        QTest.mouseClick(window.atlas_canvas, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, point)
        self.assertEqual(page.selected_screen, (own, "0"))
        self.assertTrue(page.landing_row.isVisibleTo(page))
        page.landing_choice.activated.emit(page.landing_choice.findData("always"))
        self.assertEqual(app_config.load_settings(self.path)["screen_landing"], {"0": "always"})
        page.landing_choice.activated.emit(page.landing_choice.findData(""))
        self.assertEqual(app_config.load_settings(self.path)["screen_landing"], {})

    def test_six_visual_fixes_individual_screen_titles_and_no_stray_grip(self):
        canvas = diagram.AtlasCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.resize(720, 260)
        canvas.set_easy_mode(True)

        own = "own-pc"
        multi_peer = "studio-pc"
        single_peer = "laptop"
        layout = per_screen_layout(own, multi_peer, a_sizes=((160, 90), (160, 90)), b_sizes=((160, 90), (160, 90)))
        tiles = {
            own: {"x": 0, "y": 0, "w": 160, "h": 90,
                  "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
            multi_peer: layout[multi_peer],
            single_peer: {"x": -220, "y": 0, "w": 160, "h": 90,
                          "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
        }
        states = {
            own: {"state": "this", "linked": True},
            multi_peer: {"state": "edge", "linked": True, "crosses": True},
            single_peer: {"state": "gap", "linked": True, "crosses": False},
        }
        labels = {own: "This PC", multi_peer: "Studio Workstation", single_peer: "MacBook Pro"}
        canvas.set_tiles(tiles, labels, states, multi_peer, own_id=own)
        canvas.locked_at = lambda machine, display: False

        image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        canvas.render(image)

        self.assertTrue(all(not btn.isVisible() for btn in canvas.padlocks.values()))

        for display in ("0", "1"):
            screen = canvas.display_rect(multi_peer, display)
            self.assertTrue(screen.contains(canvas.screen_title_rects[multi_peer, display]))
            self.assertTrue(screen.contains(canvas.screen_label_rects[multi_peer, display]))
        grip = canvas._resize_grip_rect(multi_peer)
        self.assertTrue(any(canvas.display_rect(multi_peer, display).contains(grip) for display in ("0", "1")))

        # Fix 3: status pills sit strictly below the screen boxes (zero overlap with screens).
        for peer in (multi_peer, single_peer):
            self.assertIn(peer, canvas.footer_pill_rects)
            pill = canvas.footer_pill_rects[peer]
            box = canvas.tile_rect(peer)
            self.assertGreaterEqual(pill.top(), box.bottom())
            self.assertFalse(pill.intersects(box))

        # Fix 4: permanent interior 3x3 grid lines are deleted.
        self.assertEqual(canvas.grid_lines_drawn, 0)

        # Fix 5: no stray "1" badges on 1-screen computers; 2+ screen computers keep 1 & 2.
        own_badges = [n for p, _d, n, _r in canvas.display_number_rects if p == own]
        single_badges = [n for p, _d, n, _r in canvas.display_number_rects if p == single_peer]
        multi_badges = sorted(n for p, _d, n, _r in canvas.display_number_rects if p == multi_peer)
        self.assertEqual(own_badges, [])
        self.assertEqual(single_badges, [])
        self.assertEqual(multi_badges, [1, 2])

        # Identifying temporarily reveals badges for 1-screen computers too.
        canvas.set_identifying(True)
        canvas.render(image)
        self.assertEqual([n for p, _d, n, _r in canvas.display_number_rects if p == own], [1])
        self.assertEqual([n for p, _d, n, _r in canvas.display_number_rects if p == single_peer], [1])

    def test_single_screen_drag_never_creates_detached_display_offsets(self):
        canvas = diagram.AtlasCanvas()
        self.addCleanup(canvas.deleteLater)
        canvas.resize(520, 260)
        own, peer = "own-pc", "peer-pc"
        tiles = {
            own: {"x": 0, "y": 0, "w": 160, "h": 90, "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
            peer: {"x": 160, "y": 0, "w": 160, "h": 90, "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
        }
        canvas.set_tiles(tiles, {own: "This PC", peer: "Peer"}, {own: {"state": "this"}, peer: {"state": "edge"}},
                         peer, own_id=own)
        center = canvas.tile_rect(peer).center().toPoint()
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=center)
        QTest.mouseMove(canvas, center + QPoint(24, 0))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=center + QPoint(24, 0))
        self.assertNotIn("display_offsets", canvas.tiles[peer])

    def test_easy_edge_popover_edits_edge_thirds_corners_and_screen_lock(self):
        window = self.window
        own = window._config.machine_id
        peer_a = self.peers[0]["id"]
        peer_b = self.peers[1]["id"]
        parity.settle(window)

        # Open popover on right edge, switch to middle third, and set Hold (job=None).
        window._open_easy_edge_popover("0", "edge", "right", "middle", QPoint(200, 200))
        pop = window._easy_edge_popover
        self.assertIsInstance(pop, easy_edge_popover.EasyEdgePopover)
        self.assertEqual(pop.scope, "whole")
        pop.set_scope("middle")
        self.assertEqual(pop.scope, "middle")
        self.assertIn("hold", pop.item_buttons)
        self.assertIn("wrap", pop.item_buttons)
        self.assertIn(f"peer:{peer_b}", pop.item_buttons)
        pop.item_buttons["hold"].click()
        parity.settle(window)

        doc = desk_zones.normalise(profiles.effective_zone_document(window._profile_settings()))
        state = desk_zones.easy_part_job(doc, own, "0", "right", "middle")
        self.assertEqual(state["status"], "override")
        self.assertIsNone(state["job"])

        # Re-opening a mixed edge opens directly on the clicked third.
        window._open_easy_edge_popover("0", "edge", "right", "middle", QPoint(200, 200))
        self.assertEqual(window._easy_edge_popover.scope, "middle")
        window._easy_edge_popover.close()

        # Open popover on whole left edge and swap target to a non-touching peer.
        touching_left = window._touching_peer_for_edge("0", "left", "whole")
        swap_peer = peer_a if touching_left == peer_b else peer_b
        window._open_easy_edge_popover("0", "edge", "left", "whole", QPoint(200, 200))
        pop = window._easy_edge_popover
        pop.item_buttons[f"peer:{swap_peer}"].click()
        parity.settle(window)
        doc = desk_zones.normalise(profiles.effective_zone_document(window._profile_settings()))
        left_state = desk_zones.easy_part_job(doc, own, "0", "left", "whole")
        self.assertEqual(left_state["status"], "override")
        self.assertEqual(left_state["job"], {"kind": "cross", "target": swap_peer})

        # Open popover on top-right corner and set Next desktop.
        window._open_easy_edge_popover("0", "corner", "top_right", None, QPoint(200, 200))
        pop = window._easy_edge_popover
        pop.item_buttons["next"].click()
        parity.settle(window)
        doc = desk_zones.normalise(profiles.effective_zone_document(window._profile_settings()))
        corner_state = desk_zones.easy_corner_job(doc, own, "0", "top_right")
        self.assertEqual(corner_state["status"], "override")
        self.assertEqual(corner_state["job"], {"kind": "next"})

        # Toggle screen lock from popover and verify right-click menu reflects Locked state.
        window._open_easy_edge_popover("0", "edge", "bottom", "whole", QPoint(200, 200))
        pop = window._easy_edge_popover
        pop.item_buttons["lock"].click()
        parity.settle(window)
        self.assertTrue(profiles.screen_locked(window._profile_settings(), own, "0"))
        menu = easy_edge_popover.build_tile_context_menu(
            window, machine_label="This PC", locked=True, multi_screen=False)
        self.assertIn("Unlock", menu.actions()[0].text())

        # Paint UI has been removed from Easy popovers in favour of on-map Advanced edges.
        window._open_easy_edge_popover("0", "edge", "bottom", "whole", QPoint(200, 200))
        self.assertNotIn("paint", window._easy_edge_popover.item_buttons)
        window._easy_edge_popover.close()

    def test_easy_edge_popover_rows_speak_state_and_follow_window_size(self):
        pop = easy_edge_popover.EasyEdgePopover(
            self.window, kind="corner", target_id="top_left", display="0", display_label="",
            computer_label="This PC", current_for_scope=lambda _s: {"status": "override", "job": None}, zoom=3.0)
        hold = pop.item_buttons["hold"]
        # The tick replaces the word "Active" on screen; Narrator still reads it.
        self.assertEqual(hold.accessibleName(), "Keep pointer here (Active)")
        shown = [label.text() for label in hold.findChildren(QLabel)]
        self.assertIn("✓", shown)
        self.assertNotIn("Active", shown)
        self.assertEqual(pop.item_buttons["desktop"].accessibleName(), "Go to desktop… (1–16 ›)")
        self.assertGreaterEqual(pop.width(), 336 * 3)
        full = pop.height()
        pop._max_height = 400
        pop._fit()
        self.assertEqual(pop.height(), 400)
        self.assertGreater(full, 400)

    def test_advanced_edges_search_reveals_the_map_switch_and_skips_an_empty_reset_section(self):
        window = self.window
        page = window.crossing_page
        # The parity fixture has custom routes that start in Advanced mode.
        window._toggle_advanced_edges(False, confirm=False)
        parity.settle(window)
        self.assertFalse(page.advanced_edges_switch.isChecked())
        page.show_advanced_edges(True)
        parity.settle(window)
        self.assertTrue(page.sections['advanced-mode'][0].isHidden())
        window.settings_filter.set_query("Advanced edges")
        match = window.settings_filter.matches[0]
        self.assertIs(window.settings_filter.targets[(match.page, match.key)][0], page.advanced_edges_row)
        window.settings_filter.open_result(match)
        parity.settle(window)
        self.assertFalse(page.showing_advanced_edges)
        self.assertTrue(page.advanced_edges_switch.isVisibleTo(page))
        self.assertFalse(page.advanced_edges_switch.isChecked())
        self.assertIn("Advanced edges", window.ways_explained.text())

    def test_advanced_edges_master_switch_pauses_and_restores_custom_zones(self):
        window = self.window
        page = window.crossing_page
        own = window._config.machine_id
        peer = self.peers[0]["id"]
        custom_doc = desk_zones.paint(
            desk_zones.empty(), own, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": peer},
            zone_id="custom-span-1",
        )
        self.assertTrue(window._save_zone_document(custom_doc))
        parity.settle(window)

        # Custom painted span activates Advanced edges automatically.
        settings = window._profile_settings()
        self.assertTrue(profiles.advanced_edges_on(settings))
        self.assertTrue(page.advanced_active_banner_body.isHidden())
        self.assertTrue(page.advanced_edges_switch.isChecked())
        self.assertFalse(page.sections['advanced-mode'][0].isHidden())
        self.assertFalse(page.reset_custom_zones_row.isHidden())
        self.assertTrue(page.reset_custom_zones_button.isEnabled())

        # Switching Advanced off pauses custom zones without deleting them.
        window._toggle_advanced_edges(False, confirm=False)
        parity.settle(window)
        settings = window._profile_settings()
        self.assertFalse(profiles.advanced_edges_on(settings))
        self.assertTrue(profiles.custom_zones_paused(settings))
        self.assertEqual(profiles.effective_zone_document(settings)["zones"], [])
        self.assertEqual(len(settings["crossing_own"]["paused_zones"]), 1)

        # Turning Advanced back on restores the exact custom painted zone untouched.
        window._toggle_advanced_edges(True)
        parity.settle(window)
        settings = window._profile_settings()
        self.assertTrue(profiles.advanced_edges_on(settings))
        self.assertFalse(profiles.custom_zones_paused(settings))
        restored = profiles.effective_zone_document(settings)["zones"]
        self.assertEqual([z["id"] for z in restored], ["custom-span-1"])
        self.assertEqual(restored[0]["path"], [{"side": "right", "span": [0.12, 0.58]}])

        # Reset custom zones permanently clears custom spans.
        window._reset_custom_zones(confirm=False)
        parity.settle(window)
        settings = window._profile_settings()
        self.assertFalse(profiles.has_own_custom_zones(settings))
        self.assertTrue(page.sections['advanced-mode'][0].isHidden())
        self.assertTrue(page.reset_custom_zones_row.isHidden())
        self.assertEqual(profiles.effective_zone_document(settings)["zones"], [])

    def test_custom_segments_keep_crossing_on_the_map_with_advanced_edges_on(self):
        window = self.window
        page = window.crossing_page
        own = window._config.machine_id
        custom_doc = desk_zones.paint(
            desk_zones.empty(), own, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": self.peers[0]["id"]},
            zone_id="custom-span-open",
        )
        self.assertTrue(window._save_zone_document(custom_doc))
        parity.settle(window)

        window._select_page("overview")
        parity.settle(window)
        self.assertFalse(page.showing_advanced_edges)
        window._select_page("crossing")
        parity.settle(window)
        self.assertFalse(page.showing_advanced_edges)
        self.assertTrue(page.main.isVisible())
        self.assertTrue(page.advanced_edges_switch.isChecked())
        self.assertTrue(window.atlas_canvas.advanced_edges)

        # Switching Advanced edges off pauses the custom zones and stays on the map.
        window._toggle_advanced_edges(False, confirm=False)
        parity.settle(window)
        window._select_page("overview")
        parity.settle(window)
        window._select_page("crossing")
        parity.settle(window)
        self.assertFalse(page.showing_advanced_edges)
        self.assertTrue(page.main.isVisible())
        self.assertFalse(window.atlas_canvas.advanced_edges)

    def test_narrow_screen_tiles_fit_their_label_whole(self):
        wide_font, wide = diagram.fitted_screen_label("Screen 1", 1, 400)
        self.assertEqual(wide, "Screen 1")
        self.assertEqual(wide_font.pixelSize(), round(diagram.SCREEN_LABEL_SIZES[0]))
        from PySide6.QtGui import QFontMetrics
        full = QFontMetrics(wide_font).horizontalAdvance("Screen 2")
        font, text = diagram.fitted_screen_label("Screen 2", 2, full - 4)
        self.assertEqual(text, "Screen 2")
        self.assertLess(font.pixelSize(), wide_font.pixelSize())
        self.assertLessEqual(QFontMetrics(font).horizontalAdvance(text), full - 4)
        # Too narrow for any size: the number alone, never "Scre…".
        _font, text = diagram.fitted_screen_label("Screen 2", 2, 20)
        self.assertEqual(text, "2")

    def test_settings_search_deep_links_into_advanced_edges_deck(self):
        window = self.window
        page = window.crossing_page
        parity.settle(window)

        for query, expected_target, advanced in (
            ("Cross into a virtual machine", page.sections["vm-display"][0], True),
            ("Screen size on the map", window.settings_destinations['crossing', 'map/display-size'][0], True),
            ("Crossing routes by computer", page.sections["ways"][0], True),
        ):
            with self.subTest(query=query):
                page.show_advanced_edges(False)
                parity.settle(window)
                window.settings_filter.set_query(query)
                self.assertTrue(window.settings_filter.matches, f"no Settings Search result for {query!r}")
                window.settings_filter.open_result(window.settings_filter.matches[0])
                parity.settle(window)
                self.assertEqual(window._page, "crossing")
                self.assertEqual(page.showing_advanced_edges, advanced)
                self.assertTrue(expected_target.isVisibleTo(page))


if __name__ == "__main__":
    unittest.main()
