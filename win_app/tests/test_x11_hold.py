
import os
import queue
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_x11
import lock_watch_linux
from core import protocol
from core.return_edge import Rect
from tests.links_rig import B, C, Rig, edge_zone, harness
from tests.test_capture_x11 import KEYS, FakeConnection, key, raw

PRESS, RELEASE = capture_x11.XI_RAW_KEY_PRESS, capture_x11.XI_RAW_KEY_RELEASE


class HoldTest(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(entries=[harness.entry(B, "Bee", side="left"), harness.entry(C, "Sea", side="right")],
                       zones=[edge_zone(B), edge_zone(C)], up=(B, C), crossing_resistance_px=0)
        self.sender = self.rig.sender
        self.connection = FakeConnection()
        self.hooks = capture_x11.Hooks(self.on_key, self.on_mouse, self.sender.on_motion,
                                       connect=lambda: self.connection)
        self.hooks._connection = self.connection
        self.hooks._thread = threading.current_thread()
        self.hooks._read_devices()
        self.hooks._buttons = self.connection.pointer_mapping()
        self.hooks.grab_devices_while(lambda: self.sender.keyboard_redirecting, lambda: self.sender.pointer_redirecting)
        self.sender.hold_input = self.hooks.hold_for_crossing
        self.hooks.on_hold_lost = self.sender.hold_lost
        self.local = []
        for name in ("HOLD_WAIT_SECONDS", "PLAYED_GRACE_SECONDS"):
            patch = mock.patch.object(capture_x11, name, 0.0)
            patch.start()
            self.addCleanup(patch.stop)

    def on_key(self, name, down, vk, us):
        taken = self.sender.on_key(name, down, vk, us)
        if not taken:
            self.local.append((name, down))
        return taken

    def on_mouse(self, message, x, y, data):
        event = capture_x11.mouse_event(message, data)
        return self.sender.on_button(event[1], event[2]) if event and event[0] == "button" else False

    def feed(self, *events):
        for event in events:
            self.hooks._handle(event)
        self.hooks._tick()

    def keys_at(self, peer):
        self.rig.flush()
        return [(message["type"], message["data"]["key"]) for to, message in self.rig.links.sent
                if to == peer and message["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)]

    def buttons_at(self, peer):
        self.rig.flush()
        return [message for to, message in self.rig.links.sent
                if to == peer and message["type"] in (protocol.MSG_MOUSEDOWN, protocol.MSG_MOUSEUP)]

    def type(self, code, sequence=None):
        at = self.connection.serial if sequence is None else sequence
        if self.connection.grabs:
            self.feed(raw(PRESS, code, sourceid=KEYS.deviceid, sequence=at), key(True, code, sequence=at),
                      raw(RELEASE, code, sourceid=KEYS.deviceid, sequence=at), key(False, code, sequence=at))
        else:
            self.feed(raw(PRESS, code, sourceid=KEYS.deviceid, sequence=at),
                      raw(RELEASE, code, sourceid=KEYS.deviceid, sequence=at))

    def cross(self):
        self.assertTrue(self.sender.go(B))
        self.rig.accept_take(B)
        self.hooks._tick()

    def refuse(self, *devices):
        self.connection.refuse = set(devices)

    def test_the_keyboard_and_mouse_are_held_before_input_goes_away(self):
        away_at_grab = []
        grab = self.connection.grab
        self.connection.grab = lambda device: away_at_grab.append(self.sender.redirecting) or grab(device)
        self.cross()
        self.assertEqual(away_at_grab, [False, False])
        self.type(38)
        self.assertEqual(self.keys_at(B), [("keydown", "a"), ("keyup", "a")])
        self.assertEqual(self.local, [])

    def test_a_shortcut_does_not_cross_while_another_app_holds_the_keyboard(self):
        for refused in ((3,), (2,), (2, 3)):
            with self.subTest(refused):
                self.refuse(*refused)
                self.rig.alerts.clear()
                self.assertFalse(self.sender.go(B))
                self.assertFalse(self.sender.redirecting)
                self.assertEqual(self.connection.grabs, [])
                self.assertEqual(self.rig.alerts, ["Cannot cross"])
                self.type(38)
                self.assertEqual(self.keys_at(B), [])
                self.assertEqual(self.rig.sent(B, "focus"), [])

    def test_an_edge_does_not_cross_while_a_lock_screen_holds_the_keyboard_and_works_after_it(self):
        self.refuse(2, 3)
        self.rig.desktop.position = self.rig.desktop.cursor = (0, 500)
        for _ in range(6):
            self.feed(raw(capture_x11.XI_RAW_MOTION, values={0: -60.0}, sequence=self.connection.serial))
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.rig.alerts, ["Cannot cross"])
        self.type(38)
        self.assertEqual(self.keys_at(B), [])
        self.refuse()
        self.feed(raw(capture_x11.XI_RAW_MOTION, values={0: -60.0}, sequence=self.connection.serial))
        self.assertTrue(self.sender.redirecting)
        self.assertEqual(sorted(self.connection.grabs), [2, 3])

    def test_losing_the_keyboard_brings_input_home_and_lets_go_of_keys_there(self):
        self.cross()
        at = self.connection.serial
        self.feed(key(True, 50, sequence=at))
        self.assertEqual(self.keys_at(B), [("keydown", "shift")])
        self.hooks._let_go()
        self.refuse(3)
        self.hooks._tick()
        self.assertFalse(self.sender.redirecting)
        self.assertEqual(self.keys_at(B), [("keydown", "shift"), ("keyup", "shift")])
        self.assertEqual(self.rig.alerts, ["Bee returned the input"])
        self.type(38)
        self.assertEqual(self.keys_at(B), [("keydown", "shift"), ("keyup", "shift")])
        self.assertEqual(self.local[-2:], [("a", True), ("a", False)])

    def test_a_key_and_a_click_while_the_hold_is_lost_are_not_also_sent(self):
        self.cross()
        self.hooks._let_go()
        self.refuse(2, 3)
        at = self.connection.serial
        for event in (raw(PRESS, 38, sourceid=KEYS.deviceid, sequence=at), raw(RELEASE, 38, sourceid=KEYS.deviceid, sequence=at),
                      raw(capture_x11.XI_RAW_BUTTON_PRESS, 1, sequence=at), raw(capture_x11.XI_RAW_BUTTON_RELEASE, 1, sequence=at)):
            self.hooks._handle(event)
        self.assertEqual(self.keys_at(B), [])
        self.assertEqual(self.buttons_at(B), [])

    def test_a_key_pressed_just_before_the_crossing_stays_here_with_its_repeats_and_release(self):
        before = self.connection.serial
        self.assertTrue(self.sender.go(B))
        self.rig.accept_take(B)
        self.feed(raw(PRESS, 38, sourceid=KEYS.deviceid, sequence=before))
        inside = self.connection.serial
        self.feed(key(True, 38, flags=capture_x11.XI_KEY_REPEAT, sequence=inside),
                  raw(RELEASE, 38, sourceid=KEYS.deviceid, sequence=inside), key(False, 38, sequence=inside))
        self.assertEqual(self.keys_at(B), [])
        self.type(38)
        self.assertEqual(self.keys_at(B), [("keydown", "a"), ("keyup", "a")])

    def test_a_key_released_after_the_hold_was_lost_is_let_go_there_once(self):
        self.cross()
        self.feed(key(True, 38, sequence=self.connection.serial))
        self.hooks._let_go()
        self.refuse(3)
        self.feed(raw(RELEASE, 38, sourceid=KEYS.deviceid, sequence=self.connection.serial))
        self.assertEqual(self.keys_at(B), [("keydown", "a"), ("keyup", "a")])
        self.assertFalse(self.sender.redirecting)

    def test_a_key_played_here_may_hold_the_keyboard_until_it_is_released(self):
        self.cross()
        self.hooks._played_keys.add(123)
        self.hooks._let_go()
        self.refuse(3)
        self.hooks._tick()
        self.assertTrue(self.sender.redirecting)
        self.type(38)
        self.assertEqual(self.keys_at(B), [])
        self.hooks._played_keys.clear()
        self.hooks._tick()
        self.assertFalse(self.sender.redirecting)

    def test_going_on_to_another_computer_keeps_the_same_hold(self):
        self.cross()
        self.refuse(2, 3)
        self.assertTrue(self.sender.go(C))
        self.assertEqual(self.sender.owner, C)
        self.assertEqual(self.connection.calls.count(("grab", 3)), 1)

    def test_a_shortcut_waits_for_its_own_key_to_be_let_go(self):
        self.refuse(3)
        slept = []

        def sleep(_seconds):
            slept.append(True)
            self.refuse()

        with mock.patch.object(capture_x11, "HOLD_WAIT_SECONDS", 1.0), mock.patch.object(capture_x11.time, "sleep", sleep):
            self.assertTrue(self.sender.go(B))
        self.assertEqual(len(slept), 1)

    def test_nothing_is_taken_while_the_desktop_is_locking(self):
        self.cross()
        self.hooks.yield_devices(5.0)
        self.hooks._tick()
        self.assertEqual(self.connection.grabs, [])
        self.type(38)
        self.assertEqual(self.keys_at(B), [])
        self.sender.set_redirecting(False)
        self.assertFalse(self.sender.go(B))


class HoldFromAnotherThreadTest(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.away = False
        self.hooks = capture_x11.Hooks(lambda *a: self.away, lambda *a: self.away, lambda *a: None,
                                       connect=lambda: self.connection)
        self.hooks.grab_while(lambda: self.away)

    def wait_for(self, condition):
        end = time.monotonic() + 2
        while not condition() and time.monotonic() < end:
            time.sleep(0.005)
        self.assertTrue(condition())

    def test_the_tray_gets_the_devices_and_they_are_let_go_if_input_stays(self):
        self.hooks.start()
        self.addCleanup(self.hooks.stop)
        self.assertTrue(self.hooks.hold_for_crossing())
        self.assertEqual(sorted(self.connection.grabs), [2, 3])
        self.wait_for(lambda: not self.connection.grabs)

    def test_the_tray_keeps_them_when_input_goes(self):
        self.hooks.start()
        self.addCleanup(self.hooks.stop)
        self.assertTrue(self.hooks.hold_for_crossing())
        self.away = True
        time.sleep(capture_x11.HOLD_KEEP_SECONDS + 0.1)
        self.assertEqual(self.connection.calls.count(("grab", 3)), 1)
        self.assertEqual(sorted(self.connection.grabs), [2, 3])

    def test_the_tray_is_refused_while_another_app_holds_them_or_capture_is_stopped(self):
        self.assertFalse(self.hooks.hold_for_crossing())
        self.connection.refuse = {3}
        self.hooks.start()
        self.addCleanup(self.hooks.stop)
        self.assertFalse(self.hooks.hold_for_crossing())
        self.assertEqual(self.connection.grabs, [])

    def test_a_lock_signal_lets_go_of_the_keyboard_and_brings_input_home(self):
        buses = {name: FakeBus(name) for name in lock_watch_linux.SIGNALS}
        home = []

        def come_home():
            home.append(sorted(self.connection.grabs))
            self.away = False

        self.hooks.on_desktop_lock = come_home
        watch = lock_watch_linux.LockWatch
        with mock.patch.object(lock_watch_linux, "LockWatch", lambda callback: watch(callback, buses.__getitem__)):
            self.hooks.start()
        self.assertTrue(self.hooks.hold_for_crossing())
        self.away = True
        self.wait_for(lambda: self.hooks.grabbed)
        buses["SYSTEM"].emit(("/org/freedesktop/login1", lock_watch_linux.LOGIND_MANAGER, "PrepareForSleep", (True,)))
        self.wait_for(lambda: home and not self.connection.grabs)
        self.assertFalse(self.hooks.hold_for_crossing())
        self.hooks.stop()
        self.wait_for(lambda: all(bus.closed for bus in buses.values()))


class FakeBus:
    def __init__(self, name):
        self.own_session = "/org/freedesktop/login1/session/_32" if name == "SYSTEM" else None
        self.queue = queue.SimpleQueue()
        self.closed = False

    def emit(self, *signals):
        self.queue.put(list(signals))

    def receive(self):
        found = self.queue.get()
        if found is None:
            raise ConnectionError("closed")
        return found

    def abort(self):
        self.queue.put(None)

    def close(self):
        self.closed = True


class LockSignalTest(unittest.TestCase):
    def test_only_locking_and_sleeping_count(self):
        own = "/org/freedesktop/login1/session/_32"
        saver, presence = "org.gnome.ScreenSaver", lock_watch_linux.PRESENCE
        manager, session = lock_watch_linux.LOGIND_MANAGER, lock_watch_linux.LOGIND_SESSION
        for signal, expected in (
            (("/x", manager, "PrepareForSleep", (True,)), True), (("/x", manager, "PrepareForSleep", (False,)), False),
            ((own, session, "Lock", ()), True), (("/org/freedesktop/login1/session/c9", session, "Lock", ()), False),
            ((own, session, "Unlock", ()), False),
            (("/x", saver, "ActiveChanged", (True,)), True), (("/x", saver, "ActiveChanged", (False,)), False),
            (("/x", presence, "StatusChanged", (3,)), True), (("/x", presence, "StatusChanged", (0,)), False),
            (("/x", "org.example.Other", "ActiveChanged", (True,)), False), (("/x", saver, "ActiveChanged", ()), False),
        ):
            with self.subTest(signal):
                self.assertIs(lock_watch_linux.is_locking(*signal, own_session=own), expected)
        self.assertTrue(lock_watch_linux.is_locking("/any", session, "Lock", (), own_session=None))

    def test_a_missing_bus_leaves_the_other_one_heard(self):
        bus, heard = FakeBus("SESSION"), threading.Event()

        def connect(name):
            if name == "SYSTEM":
                raise OSError("no system bus")
            return bus

        watch = lock_watch_linux.LockWatch(heard.set, connect)
        watch.start()
        self.addCleanup(watch.stop)
        bus.emit(("/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "ActiveChanged", (True,)))
        self.assertTrue(heard.wait(2))


class FakeShield:
    def __init__(self, active=False, locks=True, idle=True, delay=0.0):
        self.is_active, self.locks, self.is_idle, self.delay = active, locks, idle, delay
        self.asked = 0
        self.closed = threading.Event()

    def active(self):
        return self.is_active

    def lock_enabled(self):
        return self.locks

    def lock_delay(self):
        return self.delay

    def idle(self):
        return self.is_idle

    def lock(self):
        self.asked += 1
        self.is_active = True

    def close(self):
        self.closed.set()


class MissedLockTest(unittest.TestCase):
    LOCK = ("/org/freedesktop/login1/session/_32", lock_watch_linux.LOGIND_SESSION, "Lock", ())
    SLEEP = ("/org/freedesktop/login1", lock_watch_linux.LOGIND_MANAGER, "PrepareForSleep", (True,))
    IDLE = ("/org/gnome/SessionManager/Presence", lock_watch_linux.PRESENCE, "StatusChanged", (3,))

    def setUp(self):
        for name in ("LOCK_GRACE_SECONDS", "IDLE_FADE_SECONDS"):
            patch = mock.patch.object(lock_watch_linux, name, 0.02)
            patch.start()
            self.addCleanup(patch.stop)

    def hear(self, signal, shield, bus="SYSTEM"):
        buses = {name: FakeBus(name) for name in lock_watch_linux.SIGNALS}
        order = []
        watch = lock_watch_linux.LockWatch(lambda: order.append(shield.asked), buses.__getitem__, lambda: shield)
        watch.start()
        self.addCleanup(watch.stop)
        buses[bus].emit(signal)
        self.assertTrue(shield.closed.wait(2))
        self.assertEqual(order, [0])

    def test_a_desktop_that_missed_its_lock_is_asked_again_once(self):
        for signal, bus in ((self.LOCK, "SYSTEM"), (self.SLEEP, "SYSTEM"), (self.IDLE, "SESSION")):
            with self.subTest(signal):
                shield = FakeShield()
                self.hear(signal, shield, bus)
                self.assertEqual(shield.asked, 1)

    def test_a_desktop_that_locked_or_cannot_say_is_left_alone(self):
        for active in (True, None):
            with self.subTest(active):
                shield = FakeShield(active=active)
                self.hear(self.LOCK, shield)
                self.assertEqual(shield.asked, 0)

    def test_sleep_and_idle_follow_the_lock_setting(self):
        for signal, bus in ((self.SLEEP, "SYSTEM"), (self.IDLE, "SESSION")):
            with self.subTest(signal):
                shield = FakeShield(locks=False)
                self.hear(signal, shield, bus)
                self.assertEqual(shield.asked, 0)

    def test_idle_that_ended_does_not_lock(self):
        shield = FakeShield(idle=False)
        self.hear(self.IDLE, shield, "SESSION")
        self.assertEqual(shield.asked, 0)

    def test_stopping_abandons_the_second_request(self):
        shield = FakeShield(delay=30.0)
        buses = {name: FakeBus(name) for name in lock_watch_linux.SIGNALS}
        heard = threading.Event()
        watch = lock_watch_linux.LockWatch(heard.set, buses.__getitem__, lambda: shield)
        watch.start()
        buses["SESSION"].emit(self.IDLE)
        self.assertTrue(heard.wait(2))
        watch.stop()
        self.assertTrue(shield.closed.wait(2))
        self.assertEqual(shield.asked, 0)


if __name__ == "__main__":
    unittest.main()
