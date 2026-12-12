"""Compare the recorder with an uninstrumented idle loopback link in the same process."""

import json
import os
from pathlib import Path
import time
import unittest
from unittest import mock
import sys

from core import link_timing
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side, machine_with_peer


# Windows process CPU samples advanced in 15.625 ms steps on the qualification rig.
# The original 35 s comparison rejected NoTrace versus NoTrace at 0.1339%.
# More observation time improves precision; the 0.1% steady-idle limit stays unchanged.
IDLE_SAMPLE_SECONDS = 350.0 if sys.platform == 'win32' else 35.0


class NoTrace:
    def __init__(self, *_args, **_kwargs):
        pass

    def bind(self, *_args):
        pass

    def enable_socket(self, *_args):
        pass

    def event(self, *_args, **_kwargs):
        pass

    def received(self, *_args, **_kwargs):
        pass

    def queue_depth(self, *_args):
        pass

    def close(self):
        pass

    def prepare(self, message):
        return message

    def recv(self, sock, size):
        return sock.recv(size)


class IdleCostTests(unittest.TestCase):
    def measure(self, enabled):
        factory = link_timing.LinkTrace if enabled else NoTrace
        with mock.patch.object(link_timing, "LinkTrace", factory):
            machine = machine_with_peer()
            outbound = Side(machine).link(reconnect_seconds=30)
            try:
                outbound.start()
                self.assertTrue(wait_for(lambda: outbound.live(), 5.0))
                self.assertTrue(wait_for(lambda: outbound._quiet.quiet(time.monotonic()), 15.0))
                before = time.process_time()
                wall = time.monotonic()
                time.sleep(IDLE_SAMPLE_SECONDS)
                cpu, elapsed = time.process_time() - before, time.monotonic() - wall
                self.assertTrue(outbound.live())
                self.assertEqual(machine.injected(), [])
                return {"enabled": enabled, "cpu_seconds": cpu, "wall_seconds": elapsed,
                        "one_core_percent": 100 * cpu / elapsed}
            finally:
                outbound.stop()
                machine.stop()

    def test_idle_cpu_increase_is_below_one_tenth_of_one_core_percent(self):
        baseline = self.measure(False)
        recorded = self.measure(True)
        result = {"baseline": baseline, "recorder": recorded,
                  "added_one_core_percent": recorded["one_core_percent"] - baseline["one_core_percent"],
                  "budget_one_core_percent": 0.1}
        destination = os.environ.get("PERFLAG2_SAMPLE")
        if destination:
            Path(destination).with_name("idle-cost.json").write_text(json.dumps(result, indent=2) + "\n")
        self.assertLessEqual(result["added_one_core_percent"], 0.1, result)


if __name__ == "__main__":
    unittest.main()
