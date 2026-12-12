"""Selected-key capture candidate with fake X devices; never opens an X connection."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from core.tests.responder_harness import B
from core import protocol

from win_app.tests.test_capture_x11 import FakeConnection, KEYBOARD, capture_x11, key, raw


class Connection(FakeConnection):
    def __init__(self):
        super().__init__()
        self.selected = set()
        self.conflicts = set()

    def configure_key_routes(self, codes):
        self.calls.append(("routes", frozenset(codes)))
        self.selected = set(codes) - self.conflicts
        return self.selected

    def release_key_route_grab(self, master):
        self.calls.append(("release_passive", master))


class SelectedKeyCapture(unittest.TestCase):
    def setUp(self):
        self.connection = Connection()
        self.local, self.remote = [], []
        self.routes = {"f8": protocol.id_text(B)}
        self.cancelled = []
        self.hooks = capture_x11.Hooks(
            lambda *event: self.local.append(event) or False,
            lambda *_args: False, lambda *_args: None)
        self.hooks._connection = self.connection
        self.hooks._read_devices()
        self.hooks.configure_key_routes(lambda: self.routes,
            lambda *event: self.remote.append(event) or True,
            lambda: self.cancelled.append(True))
        self.code = 66 + capture_x11.KEYCODE_OFFSET

    def sync(self):
        with patch.object(capture_x11, "SELECTED_KEY_ROUTING_QUALIFIED", True):
            self.hooks._sync_key_routes()

    def press(self, down=True, repeat=False):
        self.hooks._handle(key(down, self.code, flags=capture_x11.XI_KEY_REPEAT if repeat else 0, sequence=101))

    def test_candidate_is_on_after_native_qualification(self):
        self.assertTrue(capture_x11.SELECTED_KEY_ROUTING_QUALIFIED)
        with patch.object(capture_x11, "SELECTED_KEY_ROUTING_QUALIFIED", False):
            self.hooks._sync_key_routes()
        self.assertFalse(self.connection.selected)
        self.assertFalse(self.hooks._route_codes)

    def test_conflicting_key_is_not_captured_or_routed(self):
        self.connection.conflicts.add(self.code)
        self.sync()
        self.assertNotIn(self.code, self.hooks._route_codes)
        self.hooks._handle(raw(capture_x11.XI_RAW_KEY_PRESS, self.code, sequence=101))
        self.assertEqual([], self.remote)
        self.assertEqual("f8", self.local[-1][0])

    def test_passive_press_promotes_keyboard_without_pointer_and_pins_repeat_release(self):
        self.sync()
        self.press()
        self.assertEqual([("f8", True, None)], self.remote)
        self.assertEqual([KEYBOARD.deviceid], self.connection.grabs)
        self.press(repeat=True)
        self.press(False)
        self.assertEqual([("f8", True, None), ("f8", True, None), ("f8", False, None)], self.remote)
        self.hooks._tick()
        self.assertEqual([], self.connection.grabs)
        self.assertEqual([], self.local)

    def test_raw_copy_of_passively_grabbed_key_never_routes_twice(self):
        self.sync()
        self.hooks._handle(raw(capture_x11.XI_RAW_KEY_PRESS, self.code, sequence=101))
        self.assertEqual([], self.remote)
        self.assertEqual([], self.local)
        self.press()
        self.assertEqual(1, len(self.remote))

    def test_failed_promotion_does_not_send_remote_press(self):
        self.sync()
        self.connection.refuse.add(KEYBOARD.deviceid)
        with self.assertLogs(capture_x11.LOGGER, "WARNING"):
            self.press()
        self.assertEqual([], self.remote)
        self.assertIn(("release_passive", KEYBOARD.deviceid), self.connection.calls)
        self.assertIn(("fake_key", self.code, True, ()), self.connection.calls)

    def test_local_key_replay_suspends_passive_routes_before_xtest(self):
        self.sync()
        self.press()
        self.hooks._key(38, True, 0, 0, True)
        fake_index = next(i for i, call in enumerate(self.connection.calls) if call[:3] == ("fake_key", 38, True))
        self.assertEqual(("routes", frozenset()), self.connection.calls[fake_index - 2])
        self.assertIn(("routes", frozenset({self.code})), self.connection.calls[fake_index + 1:])
        self.assertEqual("a", self.local[-1][0])

    def test_mapping_change_releases_remote_and_retains_held_key_until_release(self):
        self.sync()
        self.press()
        self.hooks._handle(("mapping", 1))
        self.assertEqual([True], self.cancelled)
        self.assertIn(self.code, self.hooks._route_down)
        self.press(False)
        self.assertEqual(2, len(self.remote))

    def test_beam_trigger_is_excluded_from_selected_grabs(self):
        self.hooks._beam_trigger = "key:f8"
        self.sync()
        self.assertNotIn(self.code, self.hooks._route_codes)

    def test_configuration_removal_preserves_release_ownership(self):
        self.sync()
        self.press()
        self.routes.clear()
        self.sync()
        self.assertEqual([True], self.cancelled)
        self.press(False)
        self.assertEqual("f8", self.remote[-1][0])

    def native(self, core_refused=False, xi2_failed=False):
        native = capture_x11._Connection.__new__(capture_x11._Connection)
        native._route_grabs = set()
        native._X = SimpleNamespace(CurrentTime=0, AnyModifier=1 << 15, GrabModeAsync=1, GrabModeSync=0,
                                    ReplayKeyboard=2)
        native._xinput = SimpleNamespace(AnyModifier=1 << 31, GrabModeAsync=1)
        native._BadAccess = type("BadAccess", (Exception,), {})
        calls = []

        def core_grab(*args, onerror=None):
            calls.append(("core-grab", args))
            if core_refused:
                onerror(native._BadAccess())

        native.root = SimpleNamespace(
            grab_key=core_grab, ungrab_key=lambda *args: calls.append(("core-ungrab", args)),
            xinput_grab_keycode=lambda *args: calls.append(("grab", args)) or SimpleNamespace(
                modifiers=[1 << 31] if xi2_failed else []),
            xinput_ungrab_keycode=lambda *args: calls.append(("ungrab", args)))
        native.display = SimpleNamespace(sync=lambda: None,
                                         allow_events=lambda *args: calls.append(("replay", args)))
        return native, calls

    def test_failed_any_modifier_reply_removes_any_partial_grab(self):
        native, calls = self.native(xi2_failed=True)
        with self.assertLogs(capture_x11.LOGGER, "WARNING"):
            self.assertEqual(set(), native.configure_key_routes({self.code}))
        self.assertEqual(["core-grab", "core-ungrab", "replay", "grab", "ungrab"], [call[0] for call in calls])

    def test_another_clients_core_key_grab_leaves_the_key_local(self):
        native, calls = self.native(core_refused=True)
        with self.assertLogs(capture_x11.LOGGER, "WARNING"):
            self.assertEqual(set(), native.configure_key_routes({self.code}))
        self.assertEqual(["core-grab"], [call[0] for call in calls])

    def test_free_key_is_probed_then_held_by_xi2_only(self):
        native, calls = self.native()
        self.assertEqual({self.code}, native.configure_key_routes({self.code}))
        self.assertEqual(["core-grab", "core-ungrab", "replay", "grab"], [call[0] for call in calls])
        self.assertEqual(0, calls[0][1][4], "the probe freezes a press instead of taking it")
        self.assertEqual((2, 0), calls[2][1])

    def test_routed_release_seen_only_raw_while_routes_are_let_go_is_routed_once(self):
        self.sync()
        self.press()
        self.assertEqual(("f8", True), self.remote[-1][:2])
        self.hooks._let_go()  # as _replay does around a local key
        self.hooks._handle(raw(capture_x11.XI_RAW_KEY_RELEASE, self.code, sequence=60000))
        self.assertEqual(("f8", False), self.remote[-1][:2])
        routed = len(self.remote)
        self.press(False)
        self.assertEqual(routed, len(self.remote), "the grabbed twin of that release is dropped")
        self.press()
        self.assertEqual(("f8", True), self.remote[-1][:2])

    def test_declined_route_releases_the_replayed_local_press(self):
        self.sync()
        self.hooks._route_callback = lambda *_args: False
        self.press()
        self.assertIn(self.code, self.hooks._played_keys)
        self.hooks._tick()
        self.hooks._handle(raw(capture_x11.XI_RAW_KEY_RELEASE, self.code, sequence=105))
        self.assertNotIn(self.code, self.hooks._played_keys)
        self.assertIn(("fake_key", self.code, False, ()), self.connection.calls)

    def test_unselected_modifier_and_repeat_keep_the_local_replay_path(self):
        self.sync()
        self.press()
        for down in (True, False):
            self.hooks._key(37, down, capture_x11.CONTROL_MASK, 0, True)
        self.assertEqual([("cmd", True), ("cmd", False)], [(event[0], event[1]) for event in self.local])
        self.assertEqual([("f8", True, None)], self.remote)

    def test_cancel_failure_does_not_prevent_capture_connection_cleanup(self):
        self.connection.raise_in_events = ConnectionError("synthetic closed X server")
        self.hooks._connect = lambda: self.connection
        self.hooks._route_down.add(self.code)
        self.hooks._route_cancel = lambda: (_ for _ in ()).throw(RuntimeError("synthetic route cancellation"))
        with self.assertLogs(capture_x11.LOGGER, "ERROR"):
            self.hooks._run()
        self.assertTrue(self.connection.closed)
        self.assertIsNone(self.hooks._connection)
        self.assertEqual(set(), self.hooks._route_down)


if __name__ == "__main__":
    unittest.main()
