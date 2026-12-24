import threading
import time
import unittest

from core.idle_pointer import IdlePointer
from core.tests import made_up_time, waiting


class Pointer:
    def __init__(self):
        self.at = (100, 100)
        self.calls = []
        self.shown = threading.Event()
        self.sampled = threading.Event()

    def hide(self):
        self.calls.append("hide")

    def show(self):
        self.calls.append("show")
        self.shown.set()

    def position(self):
        position = self.at
        self.sampled.set()
        return position


def wait_for(predicate, seconds=1.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


@made_up_time.each_test
class IdlePointerTests(unittest.TestCase):
    def setUp(self):
        self.pointer = Pointer()
        self.idle = IdlePointer(
            self.pointer.hide, self.pointer.show, self.pointer.position, poll_seconds=0.01, settle_seconds=0.05
        )
        self.addCleanup(self.idle.cancel)

    def test_hidden_until_the_pointer_moves(self):
        self.idle.driver_left()
        self.assertEqual(self.pointer.calls, ["hide"])
        self.assertTrue(waiting.happened(self.pointer.sampled))
        self.assertEqual(self.pointer.calls, ["hide"])
        self.pointer.at = (101, 100)
        self.assertTrue(waiting.happened(self.pointer.shown))
        self.assertTrue(wait_for(lambda: not self.idle.hidden))
        self.assertEqual(self.pointer.calls, ["hide", "show"])

    def test_a_move_while_settling_is_the_drivers_and_does_not_show_it(self):
        self.idle.driver_left()
        self.pointer.at = (140, 90)
        time.sleep(0.15)
        self.assertEqual(self.pointer.calls, ["hide"])
        self.assertTrue(self.idle.hidden)
        self.idle.cancel()

    def test_a_driver_arriving_shows_it_once(self):
        self.idle.driver_left()
        self.idle.cancel()
        self.idle.cancel()
        time.sleep(0.1)
        self.assertEqual(self.pointer.calls, ["hide", "show"])

    def test_leaving_twice_hides_once(self):
        self.idle.driver_left()
        self.idle.driver_left()
        self.assertEqual(self.pointer.calls, ["hide"])
        self.idle.cancel()

    def test_hide_again_after_a_cancel_is_watched_afresh(self):
        self.idle.driver_left()
        self.idle.cancel()
        self.pointer.sampled.clear()
        self.idle.driver_left()
        self.assertTrue(waiting.happened(self.pointer.sampled))
        self.pointer.at = (0, 0)
        self.assertTrue(wait_for(lambda: self.pointer.calls == ["hide", "show", "hide", "show"]))

    def test_an_unreadable_pointer_is_shown_rather_than_left_hidden(self):
        error = OSError("gone")
        def broken():
            raise error

        idle = IdlePointer(self.pointer.hide, self.pointer.show, broken, poll_seconds=0.01, settle_seconds=0.01)
        with self.assertLogs("core.idle_pointer", level="ERROR") as logged:
            idle.driver_left()
            try:
                self.assertTrue(waiting.happened(self.pointer.shown))
                self.assertFalse(wait_for(lambda: idle.hidden, 0.05))
            finally:
                idle.cancel()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("core.idle_pointer", "ERROR", "could not read the pointer while it was hidden; showing it", (), OSError, error)])

    def test_a_failed_hide_watches_nothing(self):
        error = OSError("no")
        def refuse():
            raise error

        idle = IdlePointer(refuse, self.pointer.show, self.pointer.position)
        with self.assertLogs("core.idle_pointer", level="ERROR") as logged:
            idle.driver_left()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("core.idle_pointer", "ERROR", "could not hide the pointer after the driver left", (), OSError, error)])
        self.assertFalse(idle.hidden)
        idle.cancel()
        self.assertEqual(self.pointer.calls, [])


if __name__ == "__main__":
    unittest.main()
