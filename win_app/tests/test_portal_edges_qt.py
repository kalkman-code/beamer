
import unittest
from unittest import mock

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage

import app_config
import kvm_bridge_win
import portal_edges
import test_crossing_page_parity as parity
from core import profiles
from core.return_edge import Rect

GNOME = portal_edges.Edges({"0": Rect(0, 0, 1280, 800)}, "gnome")
SCALED = portal_edges.Edges({"0": Rect(0, 0, 960, 600)}, "gnome")
KDE = portal_edges.Edges({"0": Rect(0, 0, 1920, 1080), "1": Rect(1920, 300, 1920, 1080)}, "kde")
STAGGERED = portal_edges.Edges({"0": Rect(0, 0, 1920, 1080), "1": Rect(1920, 300, 1920, 1080)}, "gnome")
KDE_CORNER = portal_edges.Edges({"0": Rect(0, 0, 1920, 1080), "1": Rect(1920, 300, 1920, 1080),
                                 "2": Rect(300, 1080, 1620, 1080)}, "kde")


class PortalEdgesPageTests(unittest.TestCase):
    tearDown = parity.CrossingPageParityTests.tearDown
    _open_window = parity.CrossingPageParityTests._open_window
    _close_window = parity.CrossingPageParityTests._close_window
    _stop_patches = parity.CrossingPageParityTests._stop_patches

    def setUp(self):
        parity.CrossingPageParityTests.setUp(self)
        self.own = self.window._config.machine_id
        app_config.set_ways(self.path, self.peers[0]["id"], side="right", methods=["edge"],
                            parts=["start", "middle", "end"], corner="top_left")

    def on(self, edges):
        self.window._desktop_edges = lambda: edges
        self.window._read_crossing()
        self.window._reflect_ways()
        parity.settle(self.window)

    def offered(self, kind, target, part="whole"):
        self.window._open_easy_edge_popover("0", kind, target, part, QPoint(200, 200))
        popover = self.window._easy_edge_popover
        return [key for key in popover.item_buttons if key.startswith("peer:")]

    def test_the_window_opens_with_the_desktop_edges_already_known(self):
        for edges, blocked in ((GNOME, False), (KDE, True), (KDE_CORNER, True)):
            with self.subTest(edges=edges):
                self._close_window()
                with mock.patch.object(kvm_bridge_win.WindowsApplication, "_desktop_edges", lambda _window, edges=edges: edges):
                    self._open_window()
                    parity.settle(self.window)
                    self.assertEqual("Blocked" in self.window.atlas_canvas.accessibleDescription(), blocked)
                    self.window.atlas_canvas.grab()

    def test_gnome_offers_the_top_left_corner_and_the_top_of_the_right_edge_as_normal(self):
        self.on(GNOME)
        self.assertNotIn("Blocked", self.window.atlas_canvas.accessibleDescription())
        self.assertEqual(len(self.offered("corner", "top_left")), 2)
        peer = self.peers[0]["id"]
        self.assertTrue(self.window.crossing_ledger.rows[peer].corner_grid.buttons["top_left"].isEnabled())
        self.window._ledger_corner(peer, "top_left")
        self.assertEqual(profiles.ways.ways(app_config.load_settings(self.path), peer)["corners"], ["top_left"])
        self.assertEqual(self.window.atlas_canvas.states[peer]["corners"], ["top_left"])

    def test_a_corner_that_cannot_cross_is_not_offered(self):
        self.on(KDE_CORNER)
        self.assertEqual(self.offered("corner", "bottom_right"), [])
        self.assertIn("hold", self.window._easy_edge_popover.item_buttons)
        self.assertEqual(len(self.offered("corner", "top_right")), 2)
        self.assertEqual(len(self.offered("edge", "left")), 2)
        row = self.window.crossing_ledger.rows[self.peers[0]["id"]]
        blocked, free = (row.corner_grid.buttons[corner] for corner in ("bottom_right", "top_right"))
        self.assertEqual((blocked.isEnabled(), blocked.toolTip()), (False, "Blocked"))
        self.assertTrue(free.isEnabled())
        self.window._ledger_corner(self.peers[0]["id"], "bottom_right")
        settings = app_config.load_settings(self.path)
        self.assertNotIn("bottom_right", self.window.atlas_canvas.states[self.peers[0]["id"]]["corner_options"])
        self.assertEqual(profiles.ways.ways(settings, self.peers[0]["id"])["corners"], [])

    def test_a_saved_corner_that_cannot_cross_can_be_turned_off_and_is_not_shown_crossing(self):
        app_config.set_ways(self.path, self.peers[0]["id"], side="right", methods=["corner"], parts=[],
                            corner="bottom_right")
        self.on(None)
        peer = self.peers[0]["id"]
        self.assertTrue(self.window.atlas_canvas.states[peer]["crosses"])
        self.on(KDE_CORNER)
        state = self.window.atlas_canvas.states[peer]
        self.assertEqual((state["corners"], state["crosses"]), ([], False))
        self.window._ledger_corner(peer, "bottom_right")
        self.assertEqual(profiles.ways.ways(app_config.load_settings(self.path), peer)["corners"], [])

    def test_an_edge_kde_will_not_take_is_not_offered(self):
        self.on(KDE)
        self.assertEqual(self.offered("edge", "right"), [])
        self.assertEqual(len(self.offered("edge", "left")), 2)

    def test_changing_thirds_rechecks_the_exposed_part_of_a_gnome_edge(self):
        self.on(STAGGERED)
        self.assertEqual(len(self.offered("edge", "right")), 2)
        popover = self.window._easy_edge_popover
        for scope, count in (("middle", 0), ("start", 2), ("end", 0), ("whole", 2)):
            with self.subTest(scope=scope):
                popover.scope_buttons[scope].click()
                self.assertIn("hold", popover.item_buttons)
                self.assertEqual(sum(key.startswith("peer:") for key in popover.item_buttons), count)

    def test_a_blocked_saved_override_can_be_cleared_even_with_a_touching_peer(self):
        self.on(GNOME)
        self.offered("edge", "right")
        self.window._easy_edge_popover.item_buttons["hold"].click()
        self.on(KDE)
        self.assertEqual(self.offered("edge", "right"), [])
        self.window._easy_edge_popover.item_buttons["clear"].click()
        self.on(GNOME)
        self.offered("edge", "right")
        self.assertEqual(self.window._easy_edge_popover.current_for_scope("whole")["status"], "automatic")

    def test_the_map_only_lights_thirds_that_can_cross_on_the_assigned_screen(self):
        saved = app_config.load_settings(self.path)
        saved["layout"][self.own]["displays"] = {"0": dict(x=0, y=0, w=1920, h=1080)}
        app_config.write_settings(self.path, saved)
        peer = self.peers[0]["id"]
        for edges, parts in ((KDE, []), (STAGGERED, ["start"]), (GNOME, ["start", "middle", "end"])):
            with self.subTest(parts=parts):
                self.on(edges)
                state = self.window.atlas_canvas.states[peer]
                self.assertEqual(state["crosses"], bool(parts))
                self.assertEqual(state["lit"], parts)
        self.assertEqual(profiles.ways.ways(app_config.load_settings(self.path), peer)["methods"], ["edge"])

    def test_a_working_top_wrap_does_not_light_a_blocked_right_contact(self):
        saved = app_config.load_settings(self.path)
        saved["layout"][self.own]["displays"] = {"0": dict(x=0, y=0, w=1920, h=1080)}
        app_config.write_settings(self.path, saved)
        peer = self.peers[0]["id"]
        self.on(GNOME)
        self.window._ledger_side(peer, "top")
        self.on(KDE)
        canvas = self.window.atlas_canvas
        canvas.set_advanced_edges(False)
        canvas.grab()
        self.assertTrue(canvas.states[peer]["crosses"])
        self.assertIn("top", canvas._wrap_sides(canvas.states[peer]))
        self.assertEqual(canvas.states[peer]["lit"], [])
        self.assertNotIn("right", [side for side, *_, width in canvas.seam_paths if width == 4])

    def test_two_right_edges_with_one_destination_light_only_the_reachable_screen(self):
        saved = app_config.load_settings(self.path)
        saved["layout"][self.own]["displays"] = {"0": dict(x=0, y=0, w=1920, h=1080),
                                                "1": dict(x=0, y=1080, w=1920, h=1080)}
        app_config.write_settings(self.path, saved)
        self.on(portal_edges.Edges({"0": Rect(0, 0, 1920, 1080), "1": Rect(0, 1080, 1920, 1080),
                                    "2": Rect(1920, 300, 1920, 780)}, "kde"))
        canvas = self.window.atlas_canvas
        canvas.set_advanced_edges(False)
        for selected in (self.peers[0]["id"], self.peers[1]["id"]):
            with self.subTest(selected=selected):
                canvas.selected = selected
                canvas.grab()
                starts = [one.y() for side, one, _, _, width in canvas.seam_paths if side == "right" and width == 4]
                self.assertTrue(starts, (canvas.states[self.peers[0]["id"]], canvas.seam_paths))
                self.assertGreaterEqual(min(starts), canvas.display_rect(self.own, "1").top())

    def test_a_short_piece_at_the_top_of_the_right_edge_crosses_on_gnome_and_not_on_kde(self):
        self.on(SCALED)
        self.window._split_edge_segment("0", "right", 0.05)
        canvas = self.window.atlas_canvas
        for edges, peers, label in ((SCALED, 2, "Crosses to"), (KDE, 0, "Blocked")):
            with self.subTest(label=label):
                self.on(edges)
                self.assertEqual([seg["span"] for seg in canvas._segments_for("0", "right")], [[0.0, 0.05], [0.05, 1.0]])
                self.window._open_segment_popover("0", "right", 0, QPoint(200, 200))
                popover = self.window._easy_edge_popover
                self.assertEqual(len([key for key in popover.item_buttons if key.startswith("peer:")]), peers)
                self.assertIn(label, canvas._segment_accessibility_label(("0", "right", 0)))

    def test_the_map_draws_and_names_the_kept_stretches(self):
        canvas = self.window.atlas_canvas

        def picture():
            image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
            image.fill(0)
            canvas.render(image)
            return image

        self.on(None)
        before = picture()
        self.assertNotIn("Blocked", canvas.accessibleDescription())
        self.on(GNOME)
        self.assertEqual(picture(), before)
        self.on(KDE)
        after = picture()
        rect = canvas._screen_box(self.own, "0")
        changed = [(x, y) for x in range(before.width()) for y in range(before.height())
                   if before.pixel(x, y) != after.pixel(x, y)]
        self.assertTrue(changed)
        self.assertTrue(all(abs(x - rect.right()) <= 8 and rect.top() - 6 <= y <= rect.bottom() + 6 for x, y in changed))
        self.assertIn("Right edge (0%–28%): Blocked", canvas.accessibleDescription())

    def test_the_page_follows_what_the_desktop_says_once_capture_is_ready(self):
        self.on(None)
        self.window._desktop_edges = lambda: KDE
        self.window._on_permission("capture", "ready", "", False)
        self.assertIn("Blocked", self.window.atlas_canvas.accessibleDescription())

    def test_selecting_a_computer_preserves_the_blocked_stretches(self):
        self.on(KDE)
        canvas = self.window.atlas_canvas
        canvas.announce(canvas._selection_message(self.peers[0]["id"]))
        self.assertIn("Right edge (0%–28%): Blocked", canvas.accessibleDescription())
        self.on(GNOME)
        canvas.announce(canvas._selection_message(self.peers[0]["id"]))
        self.assertNotIn("Blocked", canvas.accessibleDescription())

    def test_a_move_announcement_does_not_promise_an_unavailable_crossing(self):
        saved = app_config.load_settings(self.path)
        saved["layout"][self.own]["displays"] = {"0": dict(x=0, y=0, w=1920, h=1080)}
        app_config.write_settings(self.path, saved)
        peer = self.peers[0]["id"]
        canvas = self.window.atlas_canvas
        messages = []
        canvas.on_announce = messages.append
        for edges, result in ((KDE, "Blocked"), (GNOME, "Crosses.")):
            with self.subTest(result=result):
                self.on(edges)
                canvas._announce_move(peer)
                self.assertTrue(messages[-1].endswith(result), messages[-1])

    def test_only_a_wayland_page_for_this_computer_has_kept_edges(self):
        with mock.patch.object(portal_edges, "current", return_value=KDE):
            self.assertIsNone(self.window._desktop_edges())
            with mock.patch.object(parity.kvm.platform_parts, "WAYLAND", True):
                self.assertIs(self.window._desktop_edges(), KDE)
                with mock.patch.object(self.window, "_profile_remote", return_value=True):
                    self.assertIsNone(self.window._desktop_edges())


if __name__ == "__main__":
    unittest.main()
