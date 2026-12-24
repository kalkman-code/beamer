
import threading
import types
import unittest
from unittest import mock

import desktop_mac
from bridge_fakes import PAIRED_TOKEN, FakeClock, FakeQuartz, crossing_config, stop_controller
from core import protocol, screen_options
from fake_link import PEER_ID, bring_up
from test_bridge import make_controller

KEYS = (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)


class SessionQuartz(FakeQuartz):
    session = {}

    @classmethod
    def CGSessionCopyCurrentDictionary(cls):
        return dict(cls.session)


class Case(unittest.TestCase):
    def setUp(self):
        SessionQuartz.session = {"kCGSSessionOnConsoleKey": True}
        FakeQuartz.reset_cursor_spies()
        self.clock = FakeClock()
        self.secure = False
        self.alerts = []

    def controller(self, **crossing):
        cfg = crossing_config(PAIRED_TOKEN, **crossing)
        controller = make_controller(self.clock, cfg, quartz=SessionQuartz, cleanup=self.addCleanup,
                                     secure_input=lambda: self.secure)
        controller.on_user_alert = lambda _title, message: self.alerts.append(message)
        controller._displays_cache = [(0, 0, 1920, 1080)]
        controller._displays_at = self.clock.value
        self.link = bring_up(controller, PEER_ID)
        return controller

    def tick(self, controller, seconds=0.05):
        self.clock.value += seconds
        controller._check_tap_watchdog()

    def push(self, controller, times=12):
        event = {"location": (1919.0, 500.0), FakeQuartz.kCGMouseEventDeltaX: 30, FakeQuartz.kCGMouseEventDeltaY: 0}
        controller._waiting_for_interior_motion = False
        for _ in range(times):
            self.clock.value += 0.02
            controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, dict(event), None)


class SecureInputTests(Case):
    def test_a_switch_is_refused_aloud_each_time_and_works_again_once_it_ends(self):
        controller = self.controller()
        self.secure = True
        for reason in ("menu", "shortcut double-tap"):
            self.assertFalse(controller.set_redirecting(True, reason=reason))
        self.assertEqual(self.alerts, ["Cannot switch: an app is keeping the keyboard to itself"] * 2)
        self.secure = False
        self.assertTrue(controller.set_redirecting(True))

    def test_it_ends_a_visit_on_the_next_tick_and_lets_go_of_what_was_held(self):
        controller = self.controller()
        self.assertTrue(controller.set_redirecting(True))
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "a"}
        controller._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, event, None)
        controller._process_outbound(controller.outbound.get_nowait())
        self.secure = True
        self.tick(controller)
        self.assertFalse(controller.redirecting)
        self.assertFalse(controller.owner.away)
        self.assertEqual([m["type"] for m in self.link.sent if m["type"] in KEYS], list(KEYS))
        self.assertEqual(self.alerts, ["An app is keeping the keyboard to itself. Input returned to this Mac"])

    def test_the_notice_names_the_program_macos_names(self):
        controller = self.controller()
        self.secure = True
        SessionQuartz.session["kCGSSessionSecureInputPID"] = 77
        app = types.SimpleNamespace(localizedName=lambda: "Terminal")
        running = types.SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda pid: app if pid == 77 else None)
        with mock.patch.dict("sys.modules", AppKit=types.SimpleNamespace(NSRunningApplication=running)):
            self.assertFalse(controller.set_redirecting(True))
            self.secure = False
            self.assertTrue(controller.set_redirecting(True))
            self.secure = True
            self.tick(controller)
        self.assertFalse(controller.redirecting)
        self.assertEqual(self.alerts, ["Cannot switch: Terminal is keeping the keyboard to itself",
                                       "Terminal is keeping the keyboard to itself. Input returned to this Mac"])

    def test_the_mouse_alone_still_crosses(self):
        controller = self.controller()
        controller.cfg.input_mode = "mouse"
        controller.owner.set_input_mode("mouse")
        self.secure = True
        self.assertTrue(controller.set_redirecting(True))
        self.tick(controller)
        self.assertTrue(controller.redirecting)
        self.assertEqual(self.alerts, [])

    def test_pushing_at_the_edge_for_hours_says_why_and_crosses_once_it_ends(self):
        controller = self.controller(edge="right", methods=("edge",), resistance_px=40)
        self.secure = True
        now = [1000.0]
        with mock.patch("core.crossing_gate.time.monotonic", lambda: now[0]):
            for _ in range(3):
                self.push(controller)
                now[0] += 3600.0
            self.assertFalse(controller.redirecting)
            self.assertEqual(self.alerts, ["Cannot switch: an app is keeping the keyboard to itself"] * 3)
            self.secure = False
            self.clock.value += 1.0
            self.push(controller)
        self.assertTrue(controller.redirecting)

    def test_macos_is_asked_through_its_own_call(self):
        self.assertIs(type(desktop_mac.secure_input_enabled()), bool)
        with mock.patch.object(desktop_mac, "_secure_input_reader", side_effect=OSError):
            self.assertFalse(desktop_mac.secure_input_enabled())


class SessionTests(Case):
    def test_leaving_the_session_brings_input_home_at_once_without_a_notice(self):
        controller = self.controller()
        self.assertTrue(controller.set_redirecting(True))
        controller.session_left()
        self.assertFalse(controller.redirecting)
        self.assertFalse(controller.owner.away)
        self.assertEqual(self.alerts, [])

    def test_a_lock_nobody_announced_ends_the_visit_and_bars_the_next(self):
        controller = self.controller()
        for state in ({"CGSSessionScreenIsLocked": True}, {"kCGSSessionOnConsoleKey": False}):
            with self.subTest(state=state):
                SessionQuartz.session = {"kCGSSessionOnConsoleKey": True}
                self.assertTrue(controller.set_redirecting(True))
                SessionQuartz.session = state
                self.tick(controller, 0.6)
                self.assertFalse(controller.redirecting)
                self.assertFalse(controller.set_redirecting(True))
        SessionQuartz.session = {}
        self.assertTrue(controller.set_redirecting(True))

    def test_a_visit_waiting_for_its_link_does_not_resume_on_a_locked_mac(self):
        controller = self.controller()
        self.assertTrue(controller.set_redirecting(True))
        peer = controller.owner.on
        controller._step(lambda owner: owner.link_down(peer, resume=True))
        self.assertEqual(controller.owner.resuming, peer)
        controller.session_left()
        self.assertIsNone(controller.owner.resuming)
        self.assertFalse(controller.owner.away)


class TapQuartz(SessionQuartz):
    enabled = True
    allowed = True
    created = 0

    @classmethod
    def reset(cls):
        cls.enabled, cls.allowed, cls.created = True, True, 0
        cls.loop = threading.Event()

    def __getattr__(self, name):
        return 0

    @classmethod
    def CGEventTapIsEnabled(cls, tap):
        return tap == cls.created and cls.enabled

    @classmethod
    def CGEventTapEnable(cls, tap, enabled):
        if cls.allowed and tap == cls.created:
            cls.enabled = enabled

    @classmethod
    def CGEventTapCreate(cls, *_args):
        if not cls.allowed:
            return None
        cls.created += 1
        cls.enabled = True
        cls.loop = threading.Event()
        return cls.created

    @classmethod
    def CFRunLoopGetCurrent(cls):
        return cls.loop

    @classmethod
    def CFRunLoopRun(cls):
        cls.loop.wait(5)

    @staticmethod
    def CFRunLoopStop(loop):
        loop.set()

    CGEventMaskBit = staticmethod(lambda _bit: 0)
    CFMachPortCreateRunLoopSource = staticmethod(lambda *_args: object())
    CFRunLoopAddSource = CFRunLoopRemoveSource = CFMachPortInvalidate = staticmethod(lambda *_args: None)


class CaptureTests(Case):
    def setUp(self):
        super().setUp()
        TapQuartz.reset()
        self.capture = make_controller(self.clock, quartz=TapQuartz(), secure_input=lambda: False)
        self.addCleanup(stop_controller, self.capture)
        self.capture._drag19_install_annotated_tap = lambda _loop: None
        self.link = bring_up(self.capture, PEER_ID)
        self.start()

    def start(self):
        self.assertTrue(self.capture.start_input_capture())
        self.assertTrue(self.capture.tap_ready.wait(2))
        self.assertTrue(self.capture.input_ready)

    def ended(self, thread):
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.capture.input_capture_state(), (False, None))

    def test_a_permission_taken_away_and_given_back_gets_a_new_tap(self):
        thread = self.capture.capture_thread
        self.assertTrue(self.capture.set_redirecting(True))
        TapQuartz.allowed = TapQuartz.enabled = False
        self.capture.capture_permissions_changed()
        self.ended(thread)
        self.assertFalse(self.capture.redirecting)
        TapQuartz.allowed = True
        self.start()
        self.assertEqual(self.capture.event_tap, 2)

    def test_a_tap_macos_will_not_switch_on_again_is_not_called_ready(self):
        thread = self.capture.capture_thread
        TapQuartz.allowed = TapQuartz.enabled = False
        with self.assertLogs(self.capture.logger, "WARNING"):
            self.capture._event_tap_callback(None, FakeQuartz.kCGEventTapDisabledByUserInput, {}, None)
        self.ended(thread)

    def test_a_tap_that_only_timed_out_is_kept(self):
        TapQuartz.enabled = False
        self.capture._event_tap_callback(None, FakeQuartz.kCGEventTapDisabledByTimeout, {}, None)
        self.assertTrue(TapQuartz.enabled)
        self.assertTrue(self.capture.input_ready)
        self.assertEqual(self.capture.event_tap, 1)


class ShortcutLandingTests(Case):
    SCREENS = [(0, 0, 1920, 1080), (1920, 0, 3200, 1024)]

    def landed(self, pointer, home, **crossing):
        controller = self.controller(**crossing)
        controller._current_displays = lambda: self.SCREENS
        self.assertTrue(controller.set_redirecting(True))
        with mock.patch.object(FakeQuartz, "cursor_pin_location", pointer):
            FakeQuartz.reset_cursor_spies()
            home(controller)
        return SessionQuartz.warp_calls

    def test_coming_home_by_shortcut_follows_the_screen_the_pointer_is_on(self):
        ways_home = {
            "from here": lambda controller: controller.set_redirecting(False),
            "from there": lambda controller: controller._arrive(None, None),
        }
        for label, home in ways_home.items():
            with self.subTest(way=label):
                chosen = {screen_options.LANDING: {"1": "always"}, "cursor_centering": "off"}
                self.assertEqual(self.landed((2000.0, 500.0), home, **chosen), [(2560.0, 512.0)])
                self.assertEqual(self.landed((100.0, 500.0), home, **chosen), [])
                chosen = {screen_options.LANDING: {"1": "off"}, "cursor_centering": "always"}
                self.assertEqual(self.landed((2000.0, 500.0), home, **chosen), [])
                self.assertEqual(self.landed((100.0, 500.0), home, **chosen), [(960.0, 540.0)])


if __name__ == "__main__":
    unittest.main()
