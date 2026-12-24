"""Stacked-display return journeys with synthetic desktops and controlled hook/link threads."""

import socket
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from links_rig import B, HERE, Rig, edge_zone
from core import protocol, receiver, return_edge
from core.return_edge import Rect
from core.tests.responder_harness import CAPS, TOKENS, FakeDesktop, Machine, entry
from core.tests import waiting


STACKED = [Rect(0, -1080, 1920, 1080), Rect(0, 0, 1920, 1080)]
DEPARTURE = (1919, -540)
LOWER_ARRIVAL = (1919, 540)


class StackedReturnTests(unittest.TestCase):
    def journey(self, batch_size=1):
        host = Rig(cursor=DEPARTURE, monitors=STACKED,
                   entries=[entry(HERE, "Single", side="right", token=TOKENS[B])],
                   zones=[edge_zone(HERE, side="right")], up=(HERE,),
                   machine_id=protocol.id_text(B))
        host.settings.data["machine_id"] = protocol.id_text(B)
        host.push(dx=20)
        self.assertTrue(host.sender.redirecting)
        focus = host.sent(HERE, protocol.MSG_FOCUS)[0]
        self.assertEqual((focus["data"]["edge"], focus["data"]["offset"]), ("left", .25))

        far = Machine([entry(B, "Stacked", side="left")],
                      [{"peer": protocol.id_text(B), "kind": "edge", "side": "left"}],
                      desktop=FakeDesktop([Rect(0, 0, 1920, 1080)]))
        self.addCleanup(far.stop)
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        link = receiver._Link(left, SimpleNamespace(revoke_media=lambda: None), B,
                              protocol.key_id(TOKENS[B]), "127.0.0.1", "Stacked", CAPS,
                              HERE, CAPS, True, platform="windows")
        self.addCleanup(link.close)
        far.responder._links[B] = link
        far.responder.cursor_concealment = lambda: False
        with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0):
            far.responder._on_focus(link, focus)
        self.assertIs(far.responder._owner, link)
        host.links.caps_of[HERE] = frozenset(CAPS)
        host.links._link = lambda peer: SimpleNamespace(live=lambda: True, caps=CAPS, _own_caps=CAPS)
        host.inbound(HERE, next(m for m in link.outbox if m["type"] == protocol.MSG_ACCEPT))
        subscription = host.sent(HERE, protocol.MSG_CROSSING_HOLD)[-1]
        far.responder._on_crossing_hold(link, subscription)
        host.inbound(HERE, next(m for m in link.outbox if m["type"] == protocol.MSG_CROSSING_HOLD_RESULT))
        self.assertEqual(host.sender.owner, HERE)
        self.assertIsNone(host.sender._owner._wait)
        self.assertEqual(far.desktop.cursor, (0, 270))

        def move(dx, dy):
            x, y = far.desktop.cursor
            far.desktop.cursor = (max(0, min(1919, x + dx)), max(0, min(1079, y + dy)))

        far.injector.inject_mouse_move = move
        clock = [0.0]
        for _peer, model in far.responder._armed:
            model._clock = lambda: clock[0]
            model._last_at = 0.0
        # Leave the wall, descend, then push back left: the reporter's mirrored C.
        samples = [(1, 0)] * 128 + [(0, 1)] * 540 + [(-1, 0)] * 208
        seq = 0
        for start in range(0, len(samples), batch_size):
            merged = None
            for dx, dy in samples[start:start + batch_size]:
                seq += 1
                message = protocol.mousemove_msg(dx, dy, seq=seq)
                merged = message if merged is None else protocol.coalesce_mousemove(merged, message)
                self.assertIsNotNone(merged)
            clock[0] = seq / 1000
            far.responder._on_input(link, merged)
        switches = [m for m in link.outbox if m["type"] == protocol.MSG_SWITCH]
        self.assertEqual(len(switches), 1)
        switch = switches[0]
        read = protocol.read_switch(switch)
        self.assertEqual((read["edge"], read["offset"]), ("right", .75))
        self.assertEqual(host.sender._pin_point, DEPARTURE)
        self.assertEqual(host.sender._own_id, B)
        self.assertFalse(host.sender._owner.crossing_paused)
        self.assertFalse(host.sender._owner.crossing_hold_pending)
        return host, switch

    def test_individual_and_coalesced_zone_returns_land_on_lower_screen(self):
        for batch_size in (1, 16, 32):
            with self.subTest(batch_size=batch_size):
                host, switch = self.journey(batch_size)
                host.inbound(HERE, switch)
                self.assertFalse(host.sender.redirecting)
                self.assertEqual(host.arrivals[-1], ("right", *LOWER_ARRIVAL))
                self.assertEqual(host.desktop.cursor, LOWER_ARRIVAL)

    def test_an_inflight_departure_pin_cannot_overwrite_the_lower_screen_return(self):
        host, switch = self.journey(32)
        entered, release, arrived = threading.Event(), threading.Event(), threading.Event()
        place = host.desktop.set_cursor_position
        failures, contended = [], threading.Event()
        lock = host.sender._lock

        class Contended:
            def acquire(self, blocking=True, timeout=-1):
                if lock.acquire(False):
                    return True
                if not blocking:
                    return False
                contended.set()
                return lock.acquire(True, timeout)

            def release(self):
                lock.release()

            def __enter__(self):
                return self.acquire()

            def __exit__(self, *_exc):
                lock.release()

            def __getattr__(self, name):
                return getattr(lock, name)

        host.sender._lock = Contended()

        def paused_pin(x, y):
            if (x, y) == DEPARTURE:
                entered.set()
                if not release.wait(waiting.HANG_SECONDS):
                    failures.append("pin release timed out")
            place(x, y)
            if (x, y) == LOWER_ARRIVAL:
                arrived.set()

        def run(callback):
            try:
                callback()
            except BaseException as error:
                failures.append(repr(error))

        host.desktop.set_cursor_position = paused_pin
        hook = threading.Thread(target=lambda: run(host.sender.on_pointer_move), name="synthetic-hook")
        returning = threading.Thread(target=lambda: run(lambda: host.inbound(HERE, switch)),
                                     name="synthetic-link")
        hook.start()
        try:
            self.assertTrue(waiting.happened(entered), "the captured pointer never entered its pin warp")
            returning.start()
            # Either the return completes first (the broken ordering) or waits for the old warp.
            waiting.until(lambda: arrived.is_set() or contended.is_set())
        finally:
            release.set()
            waiting.ended(hook)
            if returning.ident is not None:
                waiting.ended(returning)
        self.assertFalse(hook.is_alive())
        self.assertFalse(returning.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(host.arrivals[-1], ("right", *LOWER_ARRIVAL))
        self.assertEqual(host.desktop.cursor, LOWER_ARRIVAL, host.desktop.placed)

    def test_coordinate_return_respects_each_stacked_display_and_explicit_target(self):
        for fields, expected in ((dict(edge="right", offset=.25), DEPARTURE),
                                 (dict(edge="right", offset=.75), LOWER_ARRIVAL),
                                 (dict(edge="right", offset=.5, display="1", side="right"), LOWER_ARRIVAL)):
            with self.subTest(fields=fields):
                host, _switch = self.journey()
                host.inbound(HERE, protocol.switch_v6(host.sender._owner.route, B, **fields))
                self.assertEqual(host.desktop.cursor, expected)

    def test_explicit_home_without_position_preserves_the_departure_pointer(self):
        host, _switch = self.journey()
        host.inbound(HERE, protocol.switch_v6(host.sender._owner.route, B))
        self.assertFalse(host.sender.redirecting)
        self.assertEqual(host.desktop.cursor, DEPARTURE)
        self.assertEqual(host.arrivals[-1], (None, *DEPARTURE))

    def test_the_hook_does_not_wait_for_an_owner_transaction(self):
        host, _switch = self.journey()
        locked, release, completed = threading.Event(), threading.Event(), threading.Event()

        def transaction():
            with host.sender._lock:
                locked.set()
                release.wait()

        def hook():
            host.sender.on_pointer_move()
            completed.set()

        owner = threading.Thread(target=transaction, name="synthetic-owner")
        pointer = threading.Thread(target=hook, name="synthetic-hook")
        owner.start()
        try:
            self.assertTrue(waiting.happened(locked))
            placed_before = list(host.desktop.placed)
            pointer.start()
            self.assertTrue(waiting.happened(completed), "the mouse hook waited for an owner transaction")
            self.assertEqual(host.desktop.placed, placed_before, "a contended pin must be skipped")
        finally:
            release.set()
            waiting.ended(owner)
            if pointer.ident is not None:
                waiting.ended(pointer)
        self.assertFalse(owner.is_alive())
        self.assertFalse(pointer.is_alive())

    def test_deferred_pin_recovery_cannot_overwrite_return_or_a_new_visit(self):
        for state in ("current", "returned", "new_visit"):
            with self.subTest(state=state):
                host, switch = self.journey()
                pending = []
                place = host.desktop.set_cursor_position

                def placement(x, y, on_placed=None, *, place_if_current=None):
                    def apply():
                        place(x, y)
                        if on_placed is not None:
                            on_placed()
                        return True

                    def attempt():
                        return apply() if place_if_current is None else place_if_current(apply)

                    if (x, y) == DEPARTURE:
                        pending.append(attempt)
                    else:
                        attempt()

                host.desktop.set_cursor_position = placement
                host.desktop.set_cursor_position_with_callback = placement
                host.sender.on_pointer_move()
                self.assertEqual(len(pending), 1)
                if state == "current":
                    host.desktop.cursor = (1800, -500)
                    pending.pop()()
                    self.assertEqual(host.desktop.cursor, DEPARTURE)
                    self.assertTrue(host.sender.redirecting)
                    continue
                host.inbound(HERE, switch)
                self.assertEqual(host.desktop.cursor, LOWER_ARRIVAL)
                if state == "new_visit":
                    # Same coordinates in a later visit must not authorise an old recovery callback.
                    host.desktop.cursor = DEPARTURE
                    self.assertTrue(host.sender.set_redirecting(True, peer=HERE))
                    host.desktop.cursor = (1800, -500)
                expected = host.desktop.cursor
                result = pending.pop()()
                self.assertEqual(host.desktop.cursor, expected)
                self.assertIsNone(result, "a cancelled pin must not request native failure recovery")


if __name__ == "__main__":
    unittest.main()
