
import threading
import unittest

from core import protocol
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
from core.tests.test_link import Side
from core.tests import waiting
from tools import pointer_delay_sim as simulated

RATE = 1000
SECONDS = 1.5
INJECT_MS = (1, 2, 10, 20, 30)
MAX_LAG_MS = 100
MAX_CALLS_SHARE = 0.9
HELD_FLOOD = 500
MAX_HELD_CALLS = 10


class PointerDelayTests(unittest.TestCase):
    def check_delay(self, place):
        for paths in (False, True):
            for inject_ms in INJECT_MS:
                with self.subTest(paths=paths, inject_ms=inject_ms):
                    row = simulated.measure(hz=RATE, cost_ms=inject_ms, place=place, paths=paths, seconds=SECONDS)
                    self.assertLess(row["worst_ms"], MAX_LAG_MS, row)
                    if inject_ms > 1:
                        self.assertLess(row["native_moves"], RATE * SECONDS * MAX_CALLS_SHARE,
                                        "moves reached the injector unmerged")

    def check_joining(self, cursor=None, drag=False):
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
        entered, release, calls = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)

        def inject(dx, dy):
            entered.set()
            release.wait(10)
            calls.append((dx, dy))

        machine.injector.inject_mouse_move = inject
        self.assertTrue(link.send_input(protocol.mousemove_msg(1, 1)))
        self.assertTrue(waiting.happened(entered))
        for _ in range(HELD_FLOOD - 1):
            self.assertTrue(link.send_input(protocol.mousemove_msg(1, 1)))
        release.set()
        self.assertTrue(wait_for(lambda: sum(dx for dx, _dy in calls) >= HELD_FLOOD, 15.0))
        self.assertEqual((sum(dx for dx, _dy in calls), sum(dy for _dx, dy in calls)), (HELD_FLOOD, HELD_FLOOD))
        self.assertLessEqual(len(calls), MAX_HELD_CALLS)

    def test_open_desktop(self):
        self.check_delay("open")
        self.check_joining()

    def test_against_a_display_edge(self):
        self.check_delay("edge")
        self.check_joining(cursor=(2, 540))

    def test_while_dragging(self):
        self.check_delay("drag")
        self.check_joining(drag=True)


if __name__ == "__main__":
    unittest.main()
