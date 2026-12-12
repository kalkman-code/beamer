"""Synthetic VM viewer safety and wiring checks in a separate native process."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import display_peer_mac
from core import display_peers, feature_flags, protocol
from settings_store import SettingsError, SettingsStore, PEER_DEFAULTS, config_to_raw
from test_bridge import make_controller
from bridge_fakes import FakeClock, FakeQuartz


HOST = {"0": {"x": 0, "y": 0, "w": 100, "h": 100},
        "1": {"x": 100, "y": 0, "w": 100, "h": 100}}
GUEST = {"0": {"x": 0, "y": 0, "w": 200, "h": 100}}
PEER = protocol.id_text(bytes(range(1, 17)))


def window(owner="UTM", x=100, width=100, number=9):
    return {"kCGWindowOwnerName": owner, "kCGWindowOwnerPID": 20, "kCGWindowNumber": number,
            "kCGWindowLayer": 0, "kCGWindowAlpha": 1, "kCGWindowIsOnscreen": True,
            "kCGWindowBounds": {"X": x, "Y": 0, "Width": width, "Height": 100}}


class ViewerTests(unittest.TestCase):
    def test_only_full_display_viewer_is_eligible(self):
        self.assertEqual(display_peer_mac.viewers(HOST, [window()]), {"1": (20, 9)})
        for windows in ([window("Safari")], [window(width=99)], [window(x=99)], []):
            with self.subTest(windows=windows):
                self.assertEqual(display_peer_mac.viewers(HOST, windows), {})

    def test_window_above_viewer_invalidates_that_display(self):
        self.assertEqual(display_peer_mac.viewers(HOST, [window("Safari", width=50), window()]), {})

    def test_transparent_and_offscreen_windows_do_not_occlude(self):
        transparent = {**window("Safari"), "kCGWindowAlpha": 0}
        offscreen = {**window("Safari"), "kCGWindowIsOnscreen": False}
        self.assertEqual(display_peer_mac.viewers(HOST, [transparent, offscreen, window()]), {"1": (20, 9)})


class AssignmentSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"
        self.store = SettingsStore(self.path)
        self.store.load()
        self.settings = copy.deepcopy(self.store.current())
        self.settings["peers"] = [{**PEER_DEFAULTS, "id": PEER, "platform": "windows",
                                   "port": 24820, "caps": ["displays", "display_peer_v1"]}]
        self.settings["layout"] = {
            self.settings["machine_id"]: {"x": 0, "y": 0, "w": 200, "h": 100, "displays": HOST},
            PEER: {"x": 200, "y": 0, "w": 200, "h": 100, "displays": GUEST}}
        self.store.save_settings(self.settings)

    def test_assignment_survives_flat_settings_save_and_restart_without_session_confirmation(self):
        self.store.set_display_peer("1", PEER, "0")
        assignment = copy.deepcopy(self.store.current()["display_peers"])
        self.store.save(config_to_raw(self.store.load()))
        restarted = SettingsStore(self.path)
        restarted.load()
        self.assertEqual(restarted.current()["display_peers"], assignment)
        self.assertNotIn("display_peers", config_to_raw(restarted.load()))
        self.assertNotIn("confirmed", str(assignment))

    def test_rejected_assignment_does_not_write(self):
        before = self.path.read_bytes()
        with self.assertRaises(SettingsError):
            self.store.set_display_peer("1", PEER, "missing")
        self.assertEqual(self.path.read_bytes(), before)

    def test_clear_works_after_monitor_disappears(self):
        self.store.set_display_peer("1", PEER, "0")
        self.store.set_display_peer("1", None)
        self.assertNotIn("display_peers", self.store.current())

    def test_session_confirmation_cannot_be_persisted(self):
        self.store.set_display_peer("1", PEER, "0")
        settings = copy.deepcopy(self.store.current())
        settings["display_peers"]["confirmed"] = True
        with self.assertRaises(SettingsError):
            self.store.save_settings(settings)

    def test_reasons_name_no_retired_page(self):
        import display_peer_ui

        self.assertFalse([text for text in display_peer_ui.REASONS.values() if "Machines" in text])

    def test_native_controls_save_guest_choice_but_never_confirmation(self):
        import AppKit
        import display_peer_ui

        AppKit.NSApplication.sharedApplication()
        controller = SimpleNamespace(cfg=SimpleNamespace(input_mode="both", ignored_inputs=[]),
                                     _display_peer_confirmed={}, _display_peer_viewers={},
                                     _display_peer_result={"routes": [], "inactive": {}},
                                     refresh_display_peers=lambda: {"routes": [], "inactive": {}},
                                     deactivate_display_peer=mock.Mock(), activate_display_peer=mock.Mock(return_value=False))
        editor = display_peer_ui.Editor(SimpleNamespace(controller=controller, settings_store=self.store))
        editor.host.value, editor.peer.value = "1", PEER
        editor._peer_changed(PEER)
        editor.guest.value = "0"
        editor._assign()
        self.assertEqual(self.store.current()["display_peers"]["assignments"]["1"]["target_display"], "0")
        self.assertFalse(editor.confirmation.value)
        editor._confirm()
        controller.activate_display_peer.assert_not_called()
        editor._clear()
        self.assertNotIn("display_peers", self.store.current())


class NativeReservationTests(unittest.TestCase):
    def setUp(self):
        enabled = mock.patch.object(feature_flags, "HEADLESS_ENABLED", True)
        enabled.start()
        self.addCleanup(enabled.stop)
        FakeQuartz.reset_cursor_spies()
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.addCleanup(self.controller.stop_event.set)

    def test_viewer_confirmation_is_not_restored_on_start(self):
        self.assertEqual(self.controller._display_peer_viewers, {})
        self.assertEqual(self.controller._display_peer_confirmed, {})

    def test_binary_link_identity_revokes_only_its_confirmed_viewer(self):
        settings = {'display_peers': {'assignments': {
            '1': {'peer': PEER}, '2': {'peer': protocol.id_text(b'x' * 16)}}}}
        with mock.patch.object(self.controller, '_display_peer_settings', return_value=settings), \
                mock.patch.object(self.controller, 'deactivate_display_peer') as deactivate:
            self.controller._drop_up(SimpleNamespace(peer_id=protocol.read_id(PEER)))
        deactivate.assert_called_once_with('1')

    def test_pause_keeps_the_current_display_peer_visit(self):
        self.controller._display_peer_confirmed = {"1": (20, 9)}
        self.assertTrue(self.controller.toggle_pause())
        self.assertEqual(self.controller._display_peer_confirmed, {"1": (20, 9)})

    def test_pause_preserves_confirmation_until_explicit_deactivation(self):
        self.controller._display_peer_confirmed = {"1": (20, 9)}
        self.controller.crossing_paused = True
        self.assertTrue(self.controller.crossing_paused)
        self.assertEqual(self.controller._display_peer_confirmed, {"1": (20, 9)})
        self.controller.crossing_paused = False
        self.assertFalse(self.controller.crossing_paused)
        self.assertEqual(self.controller._display_peer_confirmed, {"1": (20, 9)})
        self.controller.deactivate_display_peer()
        self.assertEqual(self.controller._display_peer_confirmed, {})
        self.assertIsNone(self.controller._display_peer_visit)

    def test_viewer_replacement_cancels_before_another_input_event(self):
        self.controller._display_peer_confirmed = {"1": (20, 9)}
        with mock.patch.object(self.controller, "_display_peer_settings", return_value={"layout": {}}), \
                mock.patch.object(display_peer_mac, "observe", return_value={"1": (20, 10)}):
            self.controller.refresh_display_peers(observe=True)
        self.assertEqual(self.controller._display_peer_confirmed, {})

    def test_reserved_seam_runs_before_local_resistance(self):
        event = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10}
        with mock.patch.object(self.controller, "_handle_display_peer_mouse", return_value=True) as reserved, \
                mock.patch.object(self.controller.local_screens, "feed") as local:
            result = self.controller._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, event)
        self.assertIsNone(result)
        reserved.assert_called_once()
        local.assert_not_called()

    def test_display_settings_copy_only_the_entry_they_change(self):
        # The status tick reads these twice a second; a whole-document deepcopy was its largest cost.
        controller = self.controller
        own = controller.book.data["machine_id"]
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 100)]
        controller.book.data.update(layout={own: {"x": 0, "displays": {"0": {"x": 0, "y": 0, "w": 9, "h": 9}}},
                                            PEER: {"displays": GUEST}},
                                    peers=[{**PEER_DEFAULTS, "id": PEER, "caps": ["displays"]}])
        saved = copy.deepcopy(controller.book.data)
        with mock.patch.object(feature_flags, "VM_DISPLAY_ENABLED", True), \
                mock.patch("bridge.copy.deepcopy", side_effect=AssertionError("copied the document")):
            settings = controller._display_peer_settings()
        self.assertEqual(settings["layout"][own], {"x": 0, "displays": HOST})
        self.assertEqual(settings["layout"][PEER], {"displays": GUEST})
        self.assertEqual(settings["peers"], saved["peers"])
        self.assertEqual(controller.book.data, saved)

    def test_unsafe_split_input_is_not_ready(self):
        self.controller.cfg.input_mode = "mouse"
        self.assertFalse(self.controller._display_peer_ready(PEER))

    def _arm(self):
        controller = self.controller
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 0, 200, 100)]
        controller._current_desktop_bounds = lambda: (0, 0, 200, 100)
        controller.book.data.update(peers=[{**PEER_DEFAULTS, "id": PEER, "platform": "windows", "port": 24820,
                                           "caps": ["displays", "display_peer_v1"]}],
                                    layout={controller.book.data["machine_id"]: {"displays": HOST},
                                            PEER: {"displays": GUEST}})
        settings, reason = display_peers.assign(controller.book.data, "1", PEER, "0")
        self.assertEqual(reason, "")
        controller.book.data = settings
        controller._display_peer_ready = lambda _peer: True
        controller.display_peers.live = lambda _peer: True
        self.viewer = mock.patch.object(display_peer_mac, "observe", return_value={"1": (20, 9)})
        self.viewer.start()
        self.addCleanup(self.viewer.stop)
        self.assertTrue(controller.activate_display_peer("1"))

    def test_first_delta_is_clamped_before_zero_local_resistance(self):
        self._arm()
        self.controller.cfg.crossing.update(own_screens_resistance=True, own_screens_resistance_px=0)
        event = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10}
        self.assertIsNone(self.controller._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, event))
        self.assertEqual(FakeQuartz.warp_calls[-1], (99, 50))
        self.assertIsNone(self.controller._display_peer_visit)

    def test_takeover_carries_reciprocal_zone_and_rechecks_readiness(self):
        self._arm()
        self.controller.cfg.crossing["resistance_px"] = 0
        event = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10}
        with mock.patch.object(self.controller, "set_redirecting", return_value=True) as redirect:
            self.assertTrue(self.controller._handle_display_peer_mouse(FakeQuartz.kCGEventMouseMoved, event))
        self.assertEqual(redirect.call_args.kwargs["display_peer"]["target_display"], "0")
        self.assertEqual(self.controller._display_peer_recovery, (99, 50))

    def test_target_viewer_fullscreen_does_not_hold_source_seam(self):
        self._arm()
        self.controller.cfg.crossing.update(resistance_px=0, hold_full_screen=True)
        self.controller.full_screen_app = "UTM"
        self.controller._display_peer_fullscreen_display = "1"
        event = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10}
        with mock.patch.object(self.controller, "set_redirecting", return_value=True) as redirect:
            self.controller._handle_display_peer_mouse(FakeQuartz.kCGEventMouseMoved, event)
        redirect.assert_called_once()

    def test_source_fullscreen_hold_prevents_takeover_and_clamps(self):
        self._arm()
        self.controller.cfg.crossing.update(resistance_px=0, hold_full_screen=True)
        self.controller.full_screen_app = "Game"
        self.controller._display_peer_fullscreen_display = "0"
        event = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10}
        with mock.patch.object(self.controller, "set_redirecting") as redirect:
            self.controller._handle_display_peer_mouse(FakeQuartz.kCGEventMouseMoved, event)
        redirect.assert_not_called()
        self.assertEqual(FakeQuartz.warp_calls[-1], (99, 50))

    def test_nonforwarded_physical_input_is_suppressed_by_the_single_capture_path(self):
        self.controller._display_peer_visit = {"host_display": "1"}
        self.controller._redirecting = True
        event = {"location": (99, 50)}
        with mock.patch.object(self.controller, "refresh_display_peers"), \
                mock.patch.object(self.controller, "_event_tap_input", return_value=event):
            result = self.controller._event_tap_callback(None, FakeQuartz.kCGEventOtherMouseDown, event, None)
        self.assertIsNone(result)

    def test_failed_visit_recovers_original_source_and_clears_pressure(self):
        self._arm()
        route = self.controller._display_peer_result["routes"][0]
        self.controller._display_peer_visit = route
        self.controller._display_peer_recovery = (99, 50)
        self.controller._local_cleanup()
        self.assertIsNone(self.controller._display_peer_visit)
        self.assertIsNone(self.controller._display_peer_recovery)
        self.assertEqual(self.controller._display_peer_engine.pressure, 0)
        self.assertEqual(FakeQuartz.warp_calls[-1], (99, 50))

    def test_vm_return_lands_on_original_source_even_with_notch_return_enabled(self):
        self._arm()
        self.controller.notch_range = (40, 60)
        self.controller.book.data["zones"] = [dict(peer=PEER, kind="notch", return_here=True)]
        self.controller._arrive("right", .5, display="0", side="right", peer=PEER, prefer_notch=False)
        self.assertEqual(FakeQuartz.warp_calls[-1], (97, 49.5))

    def test_receiving_race_does_not_queue_a_visit_without_its_return_geometry(self):
        self._arm()
        self.controller.receiving = True
        self.controller._peers_up[PEER] = SimpleNamespace(live=lambda: True)
        with mock.patch.object(self.controller, "_go_after_let_go") as deferred:
            self.assertFalse(self.controller._redirect("left", .5, peer=PEER,
                                                       display_peer={"target_display": "0"}))
        deferred.assert_not_called()


if __name__ == "__main__":
    unittest.main()
