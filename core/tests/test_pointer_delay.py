"""A flood of pointer moves must not queue behind a receiver that injects them one at a time.

preview.15 (build 3315) dispatched every raw move: at 1000 moves a second against a 1 ms injection the
backlog grew to 700 ms and more in both directions. The same flood now has to arrive as merged moves with the
delay bounded by a few injections, with the pointer on open desktop, against a display edge, and mid-drag
(the last two take the unsafe path in the receiver, which 1.5.10 left unmerged)."""

import bisect
import time
import unittest

from core import protocol
from core.tests.test_link import Side
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for

RATE = 1000
INJECT_SECONDS = 0.001
SEND_SECONDS = 1.5
MAX_LAG_P95 = 0.25
MAX_CALLS_SHARE = 0.9


class PointerDelayTests(unittest.TestCase):
    def flood(self, cursor=None, drag=False):
        machine = Machine([entry(B, "A")]).start()
        self.addCleanup(machine.stop)
        link = Side(machine).link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(link.live))
        link.post(protocol.focus_v6(1, HERE, resistance_px=120, reach=[]))
        self.assertTrue(wait_for(lambda: machine.responder.driven))
        if cursor is not None:
            machine.desktop.cursor = cursor
        if drag:
            link.send_input({"type": protocol.MSG_MOUSEDOWN, "data": {"button": "left"}})

        injected_at, injected_total = [], []
        travelled = [0]

        def inject(dx, dy):
            time.sleep(INJECT_SECONDS)
            travelled[0] += dx
            injected_at.append(time.perf_counter())
            injected_total.append(travelled[0])

        machine.injector.inject_mouse_move = inject

        sent_at = []
        started = time.perf_counter()
        while time.perf_counter() - started < SEND_SECONDS:
            due = started + len(sent_at) / RATE
            now = time.perf_counter()
            if now < due:
                time.sleep(max(0.0, due - now - 0.0002))
                continue
            self.assertTrue(link.send_input(protocol.mousemove_msg(1, 1)))
            sent_at.append(time.perf_counter())
        self.assertTrue(wait_for(lambda: travelled[0] >= len(sent_at), 15.0))

        lags = sorted(injected_at[bisect.bisect_left(injected_total, number)] - sent
                      for number, sent in enumerate(sent_at, 1))
        return len(sent_at), len(injected_at), lags[int(len(lags) * 0.95)]

    def check(self, **where):
        sent, calls, lag = self.flood(**where)
        self.assertLess(calls, sent * MAX_CALLS_SHARE, "moves reached the injector unmerged")
        self.assertLess(lag, MAX_LAG_P95, "95th percentile pointer lag in seconds")

    def test_open_desktop(self):
        self.check()

    def test_against_a_display_edge(self):
        self.check(cursor=(2, 540))

    def test_while_dragging(self):
        self.check(drag=True)


if __name__ == "__main__":
    unittest.main()
