import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import global_shortcut_portal
import portal
from portal_fakes import FakeBus, wait_for
from core.tests import waiting


SESSION = "/org/freedesktop/portal/desktop/session/1_42/beamer2"
INTERFACE = global_shortcut_portal.INTERFACE


class GlobalShortcutPortalTest(unittest.TestCase):
    def start_shortcut(self, bus, callback=None, stopping=lambda: False):
        bus.answers.setdefault("CreateSession", (0, {"session_handle": SESSION}))
        bus.answers.setdefault("BindShortcuts", (0, {"shortcuts": [
            (global_shortcut_portal.SHORTCUT_ID, {"trigger_description": "Super+Shift+B"})
        ]}))
        shortcut = global_shortcut_portal.GlobalShortcut(lambda: bus, callback or (lambda: None), stopping)
        shortcut.start()
        return shortcut

    def test_binds_with_the_portal_signature_description_and_preferred_trigger(self):
        bus = FakeBus(versions={INTERFACE: 1})
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")

        call = next(item for item in bus.calls if item[1] == "BindShortcuts")
        self.assertEqual(call[0], INTERFACE)
        self.assertEqual(dict(bus.signatures)["BindShortcuts"], "oa(sa{sv})sa{sv}")
        self.assertEqual(call[2][0], SESSION)
        self.assertEqual(call[2][1][0][0], global_shortcut_portal.SHORTCUT_ID)
        self.assertEqual(call[2][1][0][1]["description"], ("s", 'Send input to another computer'))
        self.assertEqual(call[2][1][0][1]["preferred_trigger"], ("s", global_shortcut_portal.PREFERRED_TRIGGER))
        self.assertEqual(bus.made("BindShortcuts")[0], (SESSION, [(global_shortcut_portal.SHORTCUT_ID, {
            "description": ("s", 'Send input to another computer'),
            "preferred_trigger": ("s", global_shortcut_portal.PREFERRED_TRIGGER),
        })], "", {"handle_token": ("s", "beamer3")}))
        self.assertTrue(shortcut.available)
        self.assertEqual(shortcut.trigger_description, "Super+Shift+B")

    def test_activated_requires_our_session_and_shortcut_id(self):
        bus = FakeBus(versions={INTERFACE: 1})
        fired = []
        shortcut = self.start_shortcut(bus, lambda: fired.append(True))
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION, "other", 1, {}))
        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION + "-other", global_shortcut_portal.SHORTCUT_ID, 1, {}))
        time.sleep(0.03)
        self.assertEqual(fired, [])

        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION, global_shortcut_portal.SHORTCUT_ID, 1, {}))
        wait_for(lambda: len(fired) == 1, what="the activation callback")

    def test_shortcuts_changed_updates_the_trigger_description(self):
        bus = FakeBus(versions={INTERFACE: 1})
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        bus.emit(portal.OBJECT_PATH, INTERFACE, "ShortcutsChanged", (SESSION, [
            (global_shortcut_portal.SHORTCUT_ID, {"trigger_description": "Ctrl+Alt+K"})
        ]))
        wait_for(lambda: shortcut.trigger_description == "Ctrl+Alt+K", what="the changed trigger")

    def test_missing_interface_is_unavailable_without_creating_a_session(self):
        bus = FakeBus(versions={INTERFACE: 0})
        shortcut = self.start_shortcut(bus)
        shortcut._thread.join(waiting.HANG_SECONDS)

        self.assertFalse(shortcut.available)
        self.assertEqual(bus.made("CreateSession"), [])
        shortcut.stop()

    def test_refused_binding_sets_refused_without_escaping(self):
        bus = FakeBus(versions={INTERFACE: 1})
        bus.answers["BindShortcuts"] = (1, {})
        shortcut = self.start_shortcut(bus)
        shortcut._thread.join(waiting.HANG_SECONDS)

        self.assertTrue(shortcut.available)
        self.assertTrue(shortcut.refused)
        self.assertIsNone(shortcut.trigger_description)
        shortcut.stop()

    def test_callback_exception_does_not_end_the_signal_loop(self):
        bus = FakeBus(versions={INTERFACE: 1})
        fired = []

        def callback():
            fired.append(True)
            if len(fired) == 1:
                raise RuntimeError("callback failure")

        shortcut = self.start_shortcut(bus, callback)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        with self.assertLogs(global_shortcut_portal.LOGGER, level="ERROR"):
            bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION, global_shortcut_portal.SHORTCUT_ID, 1, {}))
            wait_for(lambda: len(fired) == 1, what="the first callback")
        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION, global_shortcut_portal.SHORTCUT_ID, 2, {}))
        wait_for(lambda: len(fired) == 2, what="the second callback")

    def test_a_closed_session_is_opened_again_once(self):
        bus = FakeBus(versions={INTERFACE: 1})
        sessions = iter((SESSION, SESSION + "-second", SESSION + "-third"))
        bus.answers["CreateSession"] = lambda _body: (0, {"session_handle": next(sessions)})
        fired = []
        shortcut = self.start_shortcut(bus, lambda: fired.append(True))
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        bus.emit(SESSION, portal.SESSION, "Closed", ())
        wait_for(lambda: shortcut.session_handle == SESSION + "-second" and shortcut.trigger_description,
                 what="the second session")
        self.assertTrue(shortcut.available)
        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated",
                 (SESSION + "-second", global_shortcut_portal.SHORTCUT_ID, 1, {}))
        wait_for(lambda: fired, what="the activation callback")

        bus.emit(SESSION + "-second", portal.SESSION, "Closed", ())
        wait_for(lambda: not shortcut._thread.is_alive(), what="the end of the shortcut")
        self.assertFalse(shortcut.available)
        self.assertIsNone(shortcut.trigger_description)
        self.assertEqual(len(bus.made("CreateSession")), 2)
        self.assertTrue(bus.closed)

    def test_a_session_closed_under_its_dialog_is_asked_for_again_once(self):
        bus = FakeBus(versions={INTERFACE: 1})
        bus.answers["BindShortcuts"] = lambda _body: bus.emit(SESSION, portal.SESSION, "Closed", ())
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: not shortcut._thread.is_alive(), what="the end of the shortcut")
        self.assertEqual(len(bus.made("BindShortcuts")), 2)
        self.assertFalse(shortcut.available)
        self.assertFalse(shortcut.refused)

    def test_another_sessions_close_leaves_the_shortcut_alone(self):
        bus = FakeBus(versions={INTERFACE: 1})
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        bus.emit(SESSION + "-other", portal.SESSION, "Closed", ())
        time.sleep(0.05)
        self.assertTrue(shortcut.available)
        self.assertEqual(len(bus.made("CreateSession")), 1)

    def test_turning_it_on_again_after_a_refusal_asks_again(self):
        bus = FakeBus(versions={INTERFACE: 1})
        bus.answers["BindShortcuts"] = (1, {})
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.refused and not shortcut._thread.is_alive(), what="the refusal")
        bus.closed = False
        bus.answers["BindShortcuts"] = (0, {"shortcuts": [
            (global_shortcut_portal.SHORTCUT_ID, {"trigger_description": "Super+Shift+B"})
        ]})
        shortcut.start()
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        self.assertFalse(shortcut.refused)

    def test_stop_closes_session_and_bus_and_ends_the_thread(self):
        bus = FakeBus(versions={INTERFACE: 1})
        shortcut = self.start_shortcut(bus)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        thread = shortcut._thread

        shortcut.stop()

        self.assertTrue(bus.closed)
        self.assertIn((portal.SESSION, "Close", ()), [(iface, method, body) for iface, method, body in bus.calls])
        self.assertFalse(thread.is_alive())

    def test_stop_never_uses_the_connection_the_shortcut_thread_is_reading(self):
        bus = FakeBus(versions={INTERFACE: 1})
        used = []
        for name in ("call", "receive", "close"):
            method = getattr(bus, name)
            setattr(bus, name, lambda *args, method=method, name=name: (
                used.append((name, threading.current_thread())), method(*args))[1])
        shortcut = self.start_shortcut(bus)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        thread = shortcut._thread
        shortcut.stop()
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(bus.made("Close")), 1)
        self.assertEqual({user for _name, user in used}, {thread})

    def test_stop_cuts_off_a_desktop_that_no_longer_answers(self):
        bus = FakeBus(versions={INTERFACE: 1})
        cut = threading.Event()
        read, abort = bus.receive, bus.abort

        def receive(timeout):
            if bus.made("BindShortcuts") and shortcut.trigger_description:
                cut.wait(5)
                raise portal.PortalError("the connection is closed")
            return read(timeout)

        bus.receive = receive
        bus.abort = lambda: (abort(), cut.set())
        shortcut = self.start_shortcut(bus)
        wait_for(lambda: shortcut.trigger_description is not None, what="the bound trigger")
        thread, started = shortcut._thread, time.monotonic()
        shortcut.stop()
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(bus.aborted)

    def test_turning_off_during_connection_closes_the_late_bus_without_asking(self):
        bus = FakeBus(versions={INTERFACE: 1})

        def connect():
            shortcut.stop()
            return bus

        shortcut = global_shortcut_portal.GlobalShortcut(connect, lambda: None)
        shortcut._run()
        self.assertEqual((bus.closed, bus.made("CreateSession")), (True, []))

    def test_turning_off_during_signal_delivery_discards_queued_activations(self):
        bus = FakeBus(versions={INTERFACE: 1})
        bus.answers["CreateSession"] = (0, {"session_handle": SESSION})
        bus.answers["BindShortcuts"] = (0, {"shortcuts": [
            (global_shortcut_portal.SHORTCUT_ID, {"trigger_description": "Super+Shift+B"})
        ]})
        fired = []
        receive = bus.receive

        def signals(timeout):
            if shortcut.trigger_description:
                shortcut.stop()
                bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated",
                         (SESSION, global_shortcut_portal.SHORTCUT_ID, 1, {}))
            return receive(timeout)

        bus.receive = signals
        shortcut = global_shortcut_portal.GlobalShortcut(lambda: bus, lambda: fired.append(True))
        shortcut._run()
        self.assertEqual(fired, [])

    def test_stopping_drops_the_shortcut_and_its_session(self):
        bus = FakeBus(versions={INTERFACE: 1})
        shortcut = self.start_shortcut(bus)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description, what="the bound trigger")
        shortcut.stop()
        self.assertIsNone(shortcut.session_handle)
        self.assertIsNone(shortcut.trigger_description)
        self.assertIsNone(shortcut._bus)

    def test_a_shortcut_thread_failure_is_nonfatal_and_can_be_retried(self):
        bus = FakeBus(versions={INTERFACE: 0})
        shortcut = global_shortcut_portal.GlobalShortcut(lambda: bus, lambda: None)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), \
                self.assertLogs(global_shortcut_portal.LOGGER, level="ERROR"):
            shortcut.start()
        self.assertFalse(shortcut.available)
        shortcut.stop()
        shortcut.start()
        self.addCleanup(shortcut.stop)
        wait_for(lambda: bus.closed, what="the new connection to finish")

    def test_an_activation_can_switch_the_shortcut_off(self):
        bus = FakeBus(versions={INTERFACE: 1})
        stopped = threading.Event()

        def disable():
            shortcut.stop()
            stopped.set()

        shortcut = self.start_shortcut(bus, disable)
        self.addCleanup(shortcut.stop)
        wait_for(lambda: shortcut.trigger_description, what="the bound trigger")
        worker = shortcut._thread
        bus.emit(portal.OBJECT_PATH, INTERFACE, "Activated", (SESSION, global_shortcut_portal.SHORTCUT_ID, 1, {}))
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(stopped.is_set())
        self.assertTrue(bus.closed)

    def test_switching_back_on_before_a_slow_connection_ends_uses_a_fresh_session(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                entered, finish = threading.Event(), threading.Event()
                old = FakeBus(versions={INTERFACE: 1})
                new = FakeBus(versions={INTERFACE: 1})
                new.answers["CreateSession"] = (0, {"session_handle": SESSION})
                new.answers["BindShortcuts"] = (0, {"shortcuts": [
                    (global_shortcut_portal.SHORTCUT_ID, {"trigger_description": "Super+Shift+B"})
                ]})

                def connect():
                    if entered.is_set():
                        return new
                    entered.set()
                    finish.wait(waiting.HANG_SECONDS)
                    return old

                shortcut = global_shortcut_portal.GlobalShortcut(connect, lambda: None)
                try:
                    shortcut.start()
                    self.assertTrue(waiting.happened(entered))
                    thread = shortcut._thread
                    with patch.object(thread, "join"):
                        shortcut.stop()
                        shortcut.start()
                        if not enabled:
                            shortcut.stop()
                    finish.set()
                    if enabled:
                        wait_for(lambda: shortcut.trigger_description, what="the re-enabled shortcut")
                    else:
                        waiting.ended(thread)
                        self.assertFalse(thread.is_alive())
                    self.assertEqual(len(new.made("BindShortcuts")), int(enabled))
                    self.assertEqual(old.made("CreateSession"), [])
                    self.assertTrue(old.closed)
                finally:
                    finish.set()
                    shortcut.stop()


if __name__ == "__main__":
    unittest.main()
