"""Native display adapter contracts in a separate process."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import capture_win
import x11_seams
from core import display_peers, protocol
from core.return_edge import Rect, ReturnEdge
from links_rig import B, CAPS, HERE, Rig


class ReservedSeamTests(unittest.TestCase):
    def test_large_first_delta_cannot_skip_the_viewer(self):
        displays = {"0": Rect(-100, 20, 100, 100), "1": Rect(0, 20, 100, 100)}
        model = ReturnEdge("right", display="0", contact_span=[.25, .75])
        self.assertEqual(capture_win.reserved_seam_position((-10, 70), (400, 70), displays, [model]), (-1, 70))
        self.assertIsNone(capture_win.reserved_seam_position((-10, 21), (400, 21), displays, [model]))
        self.assertIsNone(capture_win.reserved_seam_position((10, 70), (-10, 70), displays, [model]))

    def test_each_direction_clamps_to_the_source_display(self):
        displays = {"0": Rect(0, 0, 100, 100)}
        for side, point, expected in (("left", (-200, 50), (0, 50)),
                                       ("right", (300, 50), (99, 50)),
                                       ("top", (50, -200), (50, 0)),
                                       ("bottom", (50, 300), (50, 99))):
            with self.subTest(side=side):
                self.assertEqual(capture_win.reserved_seam_position((50, 50), point, displays,
                    [ReturnEdge(side, display="0")]), expected)

    def test_x11_barrier_matches_the_reciprocal_partial_span(self):
        screens = [Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)]
        model = ReturnEdge("right", display="0", contact_span=[.25, .75])
        found = x11_seams.armed_seams(screens, dict(zip(("0", "1"), screens)), [model])
        self.assertEqual([seam.key for seam in found], [(100, 25, 100, 74)])


class DisplayPeerSenderTests(unittest.TestCase):
    def rig(self):
        headless = mock.patch("sender.feature_flags.HEADLESS_ENABLED", True)
        headless.start()
        self.addCleanup(headless.stop)
        rig = Rig(cursor=(98, 50), monitors=[Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)])
        rig.desktop.display_map = lambda: {
            str(index): monitor for index, monitor in enumerate(rig.desktop.monitors())}
        host, peer = protocol.id_text(HERE), protocol.id_text(B)
        caps = set(CAPS) | {"displays", "display_peer_v1"}
        rig.sender._identity = lambda: {"caps": list(caps)}
        rig.links.caps_of[B] = caps
        rig.settings.data["peers"][0]["caps"] = list(caps)
        next(entry for entry in rig.sender._entries if entry.get("id") == peer)["caps"] = list(caps)
        rig.sender._config.layout = {
            host: {"displays": {"0": dict(x=0, y=0, w=100, h=100), "1": dict(x=100, y=0, w=100, h=100)}},
            peer: {"displays": {"0": dict(x=0, y=0, w=100, h=100)}}}
        settings = rig.sender._display_peer_settings()
        settings, reason = display_peers.assign(settings, "1", peer, "0")
        self.assertEqual(reason, "")
        rig.sender._config.display_peers = settings["display_peers"]
        rig.sender.refresh()
        rig.desktop.display_viewer = lambda display: (42, 7)
        if rig.sender._display_peers.platform == "wayland":
            # Wayland cannot reserve a seam or see a VM viewer, so the app refuses the assignment there;
            # the contracts below then run on the PC's fake desktop as the X11 adapter.
            self.assertFalse(rig.sender.confirm_display_peer("1"))
            self.assertEqual(rig.sender.display_peer_state()["inactive"]["1"], "platform_unsupported")
            rig.sender._display_peers.platform = "x11"
            rig.sender.refresh()
        return rig

    def test_saved_assignment_is_inert_until_confirmed(self):
        rig = self.rig()
        self.assertEqual(rig.sender.display_peer_state()["routes"], [])
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        self.assertTrue(rig.sender.display_peer_state()["routes"])

    def test_reserved_seam_precedes_local_screen_resistance(self):
        rig = self.rig()
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        with mock.patch.object(rig.sender, "_press_local_screens") as local:
            self.assertTrue(rig.sender.on_own_screen_motion(400, 0, (98, 50)))
            local.assert_not_called()
        self.assertEqual(rig.desktop.cursor_position(), (99, 50))

    def test_viewer_exit_and_link_reconnect_require_confirmation(self):
        rig = self.rig()
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        rig.desktop.display_viewer = lambda display: None
        rig.sender.check_display_peer_viewers()
        self.assertFalse(rig.sender.display_peer_state()["routes"])
        rig.desktop.display_viewer = lambda display: (42, 7)
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        rig.sender.on_link(B, True, True)
        self.assertFalse(rig.sender.display_peer_state()["routes"])

    def test_fullscreen_hold_keeps_the_seam_reserved(self):
        rig = self.rig()
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        rig.sender._config.hold_full_screen = True
        rig.sender.full_screen_app = "Editor"
        self.assertTrue(any(getattr(model, "display_peer", False) for model in rig.sender.zone_models()))
        rig.desktop.set_cursor_position(99, 50)
        rig.sender.on_motion(400, 0)
        self.assertFalse(rig.sender.redirecting)

    def test_pause_removes_reservation_and_reconfirmation_is_required(self):
        rig = self.rig()
        self.assertTrue(rig.sender.confirm_display_peer("1"))
        rig.sender.crossing_paused = True
        self.assertFalse(rig.sender.display_peer_state()["routes"])
        rig.sender.crossing_paused = False
        self.assertFalse(rig.sender.display_peer_state()["routes"])

    def test_split_or_kept_inputs_refuse_confirmation_and_takeover(self):
        for fields, reason in (({"input_mode": "mouse"}, "input_mode_split"),
                               ({"input_mode": "keyboard"}, "input_mode_split"),
                               ({"ignored_inputs": ["key:65"]}, "inputs_kept_local")):
            with self.subTest(fields=fields):
                rig = self.rig()
                for name, value in fields.items():
                    setattr(rig.sender._config, name, value)
                self.assertEqual(rig.sender.display_peer_input_reason(), reason)
                self.assertFalse(rig.sender._display_peer_live(protocol.id_text(B)))
                with mock.patch.object(rig.desktop, "display_viewer") as probe:
                    self.assertFalse(rig.sender.confirm_display_peer("1"))
                    probe.assert_not_called()
                self.assertEqual(rig.sender.display_peer_state()["inactive"]["1"], reason)
                self.assertFalse(rig.sender._go(B, display_peer={}))

    def test_input_settings_change_cancels_visit_and_requires_confirmation(self):
        for field, value in (("ignored_inputs", ["key:65"]), ("input_mode", "mouse")):
            with self.subTest(field=field):
                rig = self.rig()
                self.assertTrue(rig.sender.confirm_display_peer("1"))
                rig.desktop.set_cursor_position(99, 50)
                rig.sender.on_motion(400, 0)
                self.assertTrue(rig.sender.redirecting)
                setattr(rig.sender._config, field, value)
                rig.sender.update_config(rig.sender._config)
                self.assertFalse(rig.sender.redirecting)
                self.assertEqual(rig.desktop.cursor_position(), (99, 50))
                self.assertFalse(rig.sender.display_peer_state()["routes"])
                setattr(rig.sender._config, field, [] if field == "ignored_inputs" else "both")
                rig.sender.update_config(rig.sender._config)
                self.assertFalse(rig.sender.display_peer_state()["routes"])

    def test_missing_runtime_input_fields_fail_closed(self):
        from types import SimpleNamespace
        rig = self.rig()
        for fields in ({}, {"input_mode": "both"}, {"ignored_inputs": []},
                       {"input_mode": "both", "ignored_inputs": None}):
            with self.subTest(fields=fields):
                rig.sender._config = SimpleNamespace(**fields)
                self.assertEqual(rig.sender.display_peer_input_reason(), "input_settings_unavailable")
                self.assertFalse(rig.sender._display_peer_live(protocol.id_text(B)))
