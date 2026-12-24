import os
import queue
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_portal
import lock_watch_linux as watch_module
import portal
from core import protocol
from links_rig import B, Rig
from portal_fakes import FakeBus, vardict, wait_for
from test_capture_portal import Clock, Harness

OWN = "/org/freedesktop/login1/session/_32"
OTHER = "/org/freedesktop/login1/session/_33"
GNOME, KDE = "org.gnome.ScreenSaver", "org.freedesktop.ScreenSaver"
MONITOR = "/org/freedesktop/portal/desktop/session/1_42/beamer1"


class FakeStateBus:
    def __init__(self, savers=None, session=None):
        self.savers = savers or {}
        self.session = session or {}
        self.own_session = OWN
        self.queue = queue.SimpleQueue()
        self.slow = False
        self.closed = False

    def ask(self, name, path, interface, method, signature=None, body=()):
        return self.savers.get(name)

    def read(self, name, path, interface, key):
        return self.session.get(key)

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


def properties(path=OWN, **values):
    return path, watch_module.PROPERTIES, "PropertiesChanged", (watch_module.LOGIND_SESSION, values, [])


def lock(path=OWN):
    return path, watch_module.LOGIND_SESSION, "Lock", ()


def saver(interface, active):
    return "/", interface, "ActiveChanged", (active,)


def sleep(value):
    return "/org/freedesktop/login1", watch_module.LOGIND_MANAGER, "PrepareForSleep", (value,)


def owner(name, now):
    return "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameOwnerChanged", (name, "", now)


ABOUT_TO_LOCK = ("/ScreenSaver", watch_module.KDE_SAVER, "AboutToLock", ())


class SessionWatchTest(unittest.TestCase):
    def setUp(self):
        retry = mock.patch.object(watch_module, "RETRY_SECONDS", 0.02)
        retry.start()
        self.addCleanup(retry.stop)

    def follow(self, savers=None, session=None, desktop="gnome", slow=False):
        self.clock = Clock()
        self.system = FakeStateBus(session=session)
        self.session = FakeStateBus(savers=savers)
        self.session.slow = slow
        self.left = []
        watch = watch_module.SessionWatch(lambda: self.left.append(watch.away()),
                                          {"SYSTEM": self.system, "SESSION": self.session}.__getitem__,
                                          sandboxed=lambda: False, desktop=lambda: desktop, clock=self.clock)
        self.addCleanup(watch.stop)
        watch.start()
        return watch

    def test_input_may_leave_only_once_the_desktop_has_said_it_is_unlocked(self):
        watch = self.follow({watch_module.SHIELD: False})
        self.assertTrue(watch.wait(5))
        self.assertFalse(watch.away())
        self.assertEqual(self.left, [])

    def test_a_desktop_already_locked_at_the_start_counts_as_locked(self):
        self.assertTrue(self.follow({watch_module.SHIELD: True}).wait(5))
        wait_for(lambda: self.left == [True])

    def test_a_desktop_that_never_says_goes_on_sending_input(self):
        for desktop in ("hyprland", "", "gnome", "kde"):
            with self.subTest(desktop):
                watch = self.follow(desktop=desktop)
                self.assertFalse(watch.wait(0.1))
                self.assertFalse(watch.away())
                self.assertEqual(self.left, [])

    def test_a_desktop_without_a_lock_service_is_not_waited_for(self):
        watch = self.follow(desktop="hyprland")
        started = time.monotonic()
        self.assertFalse(watch.wait(5))
        self.assertLess(time.monotonic() - started, 4)

    def test_a_lock_service_that_starts_later_is_followed(self):
        watch = self.follow(desktop="hyprland")
        self.assertFalse(watch.wait(5))
        self.session.savers = {KDE: False}
        self.session.emit(owner(KDE, ":1.9"))
        wait_for(lambda: watch.known)
        self.assertFalse(watch.away())
        self.session.emit(saver(KDE, True))
        wait_for(lambda: self.left == [True])
        self.assertTrue(watch.away())

    def test_a_lock_service_that_starts_later_and_answers_late_is_asked_again(self):
        watch = self.follow(desktop="hyprland")
        self.assertFalse(watch.wait(5))
        asked = []
        self.session.ask = lambda name, *_args: asked.append(name) or (False if asked.count(KDE) > 1 else None)
        self.session.emit(owner(KDE, ":1.9"))
        wait_for(lambda: watch.known)

    def test_a_silent_desktop_still_brings_input_home_when_the_system_asks_for_a_lock(self):
        watch = self.follow(desktop="hyprland")
        self.assertFalse(watch.wait(5))
        self.system.emit(lock())
        wait_for(lambda: self.left == [True])
        self.clock.now += watch_module.LOCKING_SECONDS + 0.1
        self.assertFalse(watch.away())

    def test_a_desktop_slow_to_answer_at_first_is_asked_again(self):
        for desktop, slow in (("gnome", False), ("hyprland", True)):
            with self.subTest(desktop):
                watch = self.follow(desktop=desktop, slow=slow)
                self.assertFalse(watch.wait(0.1))
                self.session.savers = {watch_module.SHIELD: False}
                wait_for(lambda: watch.known)
                self.assertFalse(watch.away())

    def test_each_signal_brings_input_home_and_its_end_frees_it(self):
        for bus, begins, ends in (("session", saver(GNOME, True), saver(GNOME, False)),
                                  ("system", properties(LockedHint=True), properties(LockedHint=False)),
                                  ("system", properties(Active=False), properties(Active=True)),
                                  ("system", sleep(True), sleep(False))):
            with self.subTest(begins):
                watch = self.follow({watch_module.SHIELD: False})
                self.assertTrue(watch.wait(5))
                getattr(self, bus).emit(begins)
                wait_for(lambda: self.left == [True])
                getattr(self, bus).emit(ends)
                wait_for(lambda: not watch.away())
                self.assertEqual(self.left, [True])

    def test_a_lock_being_asked_for_counts_before_the_screen_is_locked_and_lapses_if_it_never_is(self):
        for bus, signal in (("system", lock()), ("session", ABOUT_TO_LOCK)):
            with self.subTest(signal):
                watch = self.follow({KDE: False})
                self.assertTrue(watch.wait(5))
                getattr(self, bus).emit(signal)
                wait_for(lambda: self.left == [True])
                self.clock.now += watch_module.LOCKING_SECONDS + 0.1
                self.assertFalse(watch.away())

    def test_unlocking_soon_after_a_lock_frees_input_at_once(self):
        watch = self.follow({KDE: False})
        self.assertTrue(watch.wait(5))
        self.session.emit(ABOUT_TO_LOCK, saver(KDE, True))
        wait_for(lambda: self.left == [True, True])
        self.session.emit(saver(KDE, False))
        wait_for(lambda: not watch.away())

    def test_another_persons_session_is_not_this_one(self):
        watch = self.follow({watch_module.SHIELD: False})
        self.assertTrue(watch.wait(5))
        self.system.emit(lock(OTHER), properties(OTHER, LockedHint=True), sleep(True))
        wait_for(lambda: self.left)
        self.system.emit(sleep(False))
        wait_for(lambda: not watch.away())
        self.assertEqual(self.left, [True])

    def test_losing_the_lock_screen_service_keeps_input_here_until_it_is_back(self):
        watch = self.follow({KDE: False})
        self.assertTrue(watch.wait(5))
        self.session.savers = {}
        self.session.emit(owner(KDE, ""))
        wait_for(lambda: self.left == [True])
        self.assertFalse(watch.known)
        self.assertTrue(watch.away())
        self.session.savers = {KDE: False}
        self.session.emit(owner(KDE, ":1.9"))
        wait_for(lambda: not watch.away())


class PortalMonitorTest(unittest.TestCase):
    def follow(self, desktop="gnome", version=3, session=None):
        self.bus = FakeBus(versions={watch_module.INHIBIT: version} if version else {})
        self.bus.REQUESTS = FakeBus.REQUESTS | {"CreateMonitor"}
        self.bus.answers["CreateMonitor"] = (0, {"session_handle": MONITOR})
        self.left = []
        self.system = FakeStateBus(session=session)
        watch = watch_module.SessionWatch(lambda: self.left.append(True), {"SYSTEM": self.system}.__getitem__, portal_bus=lambda: self.bus,
                                          sandboxed=lambda: True, desktop=lambda: desktop)
        self.addCleanup(watch.stop)
        watch.start()
        return watch

    def test_a_portal_slow_to_start_is_asked_again(self):
        with mock.patch.object(watch_module, "RETRY_SECONDS", 0.02):
            watch = self.follow(version=0)
            self.assertFalse(watch.wait(0.1))
            slow = self.bus
            self.bus = FakeBus(versions={watch_module.INHIBIT: 3})
            self.bus.REQUESTS, self.bus.answers = slow.REQUESTS, slow.answers
            self.say(False)
            self.assertTrue(watch.wait(5))

    def say(self, active, state=1, session=MONITOR):
        self.bus.emit(portal.OBJECT_PATH, watch_module.INHIBIT, "StateChanged",
                      (session, vardict({"screensaver-active": active, "session-state": state})))

    def test_a_sandboxed_app_hears_the_lock_from_the_portal(self):
        watch = self.follow()
        wait_for(lambda: self.bus.made("CreateMonitor"))
        self.assertFalse(watch.known)
        self.say(False)
        self.assertTrue(watch.wait(5))
        self.assertFalse(watch.away())
        self.say(True)
        wait_for(lambda: self.left == [True])
        self.assertTrue(watch.away())
        self.say(False)
        wait_for(lambda: not watch.away())

    def test_logging_out_is_answered_so_it_is_not_held_up(self):
        self.follow()
        self.say(False, state=watch_module.QUERY_END)
        wait_for(lambda: self.bus.made("QueryEndResponse") == [(MONITOR,)])

    def test_a_portal_that_may_be_deaf_is_not_believed(self):
        for desktop, version in (("hyprland", 3), ("", 3), ("gnome", 0)):
            with self.subTest(desktop=desktop, version=version):
                watch = self.follow(desktop, version)
                self.say(False)
                self.assertFalse(watch.wait(0.1))
                self.assertFalse(watch.known)
                self.assertEqual(self.bus.made("CreateMonitor"), [])

    def test_a_sandboxed_app_hears_login1_even_when_the_portal_says_it_is_not_locked(self):
        for begins, ends in ((properties(LockedHint=True), properties(LockedHint=False)),
                             (properties(Active=False), properties(Active=True)), (sleep(True), sleep(False))):
            with self.subTest(begins):
                watch = self.follow()
                self.say(False)
                self.assertTrue(watch.wait(5))
                self.system.emit(begins)
                wait_for(lambda: self.left == [True])
                self.assertTrue(watch.away())
                self.system.emit(ends)
                wait_for(lambda: not watch.away())

    def test_a_sandboxed_app_started_while_locked_reads_that_from_login1(self):
        watch = self.follow(session={"LockedHint": True, "Active": True})
        wait_for(lambda: self.left == [True])
        self.assertTrue(watch.away())


class StandInWatch:
    def __init__(self, on_leave, known=True, locked=False):
        self.on_leave, self.known, self.locked = on_leave, known, locked
        self.stopped = threading.Event()

    def start(self):
        pass

    def wait(self, _seconds):
        return self.known

    def away(self):
        return self.locked

    def stop(self):
        self.stopped.set()

    def lock(self):
        self.locked = True
        self.on_leave()


@unittest.skipIf(sys.platform == "win32", "the Wayland back ends select on pipes, which Windows cannot")
class LockedCaptureTest(unittest.TestCase):
    def make(self, **state):
        h = self.h = Harness()

        def make_watch(on_leave):
            self.watch = StandInWatch(on_leave, **state)
            return self.watch

        h.hooks._make_session_watch = make_watch
        h.hooks.on_desktop_lock = lambda: setattr(h, "away", False)
        self.addCleanup(h.hooks.stop)
        return h

    def test_locking_while_input_is_away_lets_go_of_it_and_of_held_keys(self):
        h = self.make()
        h.start()
        h.cross()
        h.ei.feed(("key", h.keyboard, 42, True), ("frame", h.keyboard))
        wait_for(lambda: h.keys)
        self.watch.lock()
        h.land()
        h.let_go()
        h.ei.feed(("key", h.keyboard, 29, True), ("frame", h.keyboard))
        h.settle()
        self.assertEqual([(name, down) for name, down, _vk in h.keys], [("shift", True), ("shift", False)])

    def test_a_crossing_that_overlaps_the_lock_is_brought_home_before_a_key_is_read(self):
        h = self.make()
        h.start()
        h.cross()
        order = []
        h.hooks.on_home = lambda: order.append("home") or setattr(h, "away", False)
        h.hooks._on_key = lambda *key: order.append(h.away)
        self.watch.locked = True
        h.ei.feed(("key", h.keyboard, 29, True), ("frame", h.keyboard))
        wait_for(lambda: len(order) > 1)
        self.assertEqual(order[0], "home")
        self.assertNotIn(True, order)

    def test_a_locked_computer_has_no_edges_and_they_come_back_when_it_is_unlocked(self):
        h = self.make()
        h.start()
        self.watch.lock()
        wait_for(lambda: h.bus.made("SetPointerBarriers")[-1][2] == [])
        self.watch.locked = False
        wait_for(lambda: h.bus.made("SetPointerBarriers")[-1][2])

    def test_a_push_the_desktop_had_already_captured_as_it_locked_is_let_go(self):
        h = self.make()
        h.start()
        h.settle()
        self.watch.locked = True
        h.bus.emit(portal.OBJECT_PATH, capture_portal.INTERFACE, "Activated",
                   ("/org/freedesktop/portal/desktop/session/1_42/beamer2",
                    vardict({"activation_id": 3, "cursor_position": (1920.0, 500.0), "barrier_id": 1})))
        wait_for(lambda: h.bus.made("Release"))
        self.assertFalse(h.hooks.holding)
        self.assertEqual(h.motions, [])

    def test_a_desktop_that_does_not_say_whether_it_is_locked_goes_on_sending(self):
        h = self.make(known=False)
        said = []
        h.hooks.on_permission = lambda *report: said.append(report)
        h.start()
        h.cross()
        self.assertTrue(h.hooks.holding)
        self.assertEqual(h.failures, [])
        self.assertEqual([report[0] for report in said], ["ready"])


class LockedSenderTest(unittest.TestCase):
    def test_no_edge_shortcut_or_menu_sends_input_away_from_a_locked_computer(self):
        for name, start in (("edge", lambda rig: rig.push(times=6)), ("shortcut", lambda rig: rig.sender.toggle_shortcut()),
                            ("held shortcut", lambda rig: rig.sender.hold_shortcut(True)),
                            ("menu", lambda rig: rig.sender.set_redirecting(True, peer=B))):
            with self.subTest(name):
                rig = Rig()
                locked = [True]
                rig.sender.session_away = lambda: locked[0]
                pushed = []
                rig.sender.push_out = lambda *args, **kwargs: pushed.append(args)
                start(rig)
                self.assertFalse(rig.sender.redirecting)
                self.assertEqual((rig.sent(B, protocol.MSG_FOCUS), pushed, rig.alerts), ([], [], []))
                locked[0] = False
                start(rig)
                self.assertTrue(rig.sender.redirecting)


if __name__ == "__main__":
    unittest.main()
