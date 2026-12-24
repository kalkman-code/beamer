"""GitHub #70: a PC left in the tray for weeks saw its link end over a thousand times as the Mac
slept and woke. Each ending must leave no thread, responder link or retained allocation behind."""

import gc
import threading
import tracemalloc
import unittest
from pathlib import Path

from core.tests import made_up_time
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side, machine_with_peer
from core import link_trace
from core.link import OutboundLink

CORE = str(Path(__file__).resolve().parents[1])
TESTS = str(Path(__file__).resolve().parent)
CYCLES = 60
# Link timing traces are rings capped at link_trace.EVENT_LIMIT; they fill, then stay that size.
TRACE = link_trace.__file__


@made_up_time.each_test
class LinkChurnResourceTests(unittest.TestCase):
    def setUp(self):
        self.machine = machine_with_peer()
        self.addCleanup(self.machine.stop)
        self.side = Side(self.machine)
        self.ups = 0

        def up(link, fields):
            self.ups += 1

        # Callbacks that keep nothing, so any growth measured belongs to Beamer, not the test.
        self.link = OutboundLink(
            self.side.peer()["token"], self.side.book, self.side.identity,
            state=lambda link, up, text: None, up=up, message=lambda link, message: None,
            reconnect_seconds=0.05)
        self.addCleanup(self.link.stop)
        self.link.start()
        self.assertTrue(wait_for(lambda: self.ups, 5.0))

    def end_and_relink(self):
        first = self.ups
        self.side.peer()["linked"] = True
        for live in list(self.machine.responder._links.values()):
            live.close()
        self.assertTrue(wait_for(lambda: self.ups > first, 5.0))
        self.machine.statuses.clear()  # the harness's own record of status texts

    def test_repeated_link_endings_retain_no_threads_links_or_memory(self):
        for _ in range(10):
            self.end_and_relink()
        gc.collect()
        threads = threading.active_count()
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        before = tracemalloc.take_snapshot()
        for _ in range(CYCLES):
            self.end_and_relink()
        gc.collect()
        wait_for(lambda: threading.active_count() <= threads, 3.0)
        after = tracemalloc.take_snapshot()

        self.assertLessEqual(threading.active_count(), threads)
        self.assertLessEqual(len(self.machine.responder._links), 1)
        grown = [stat for stat in after.compare_to(before, "lineno")
                 if stat.traceback[0].filename.startswith(CORE)
                 and not stat.traceback[0].filename.startswith(TESTS)
                 and stat.traceback[0].filename != TRACE
                 and stat.count_diff >= CYCLES]
        # One object kept per ending is the leak shape; bounded rings and caches stay below it.
        self.assertEqual([], [str(stat) for stat in grown])


if __name__ == "__main__":
    unittest.main()
