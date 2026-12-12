import logging
import threading
import time
import unittest
from unittest.mock import patch

from core import thread_cpu_log


class ThreadCpuLogTests(unittest.TestCase):
    def test_logs_process_faults_and_busy_thread_cpu_then_stop_wakes_sampler(self):
        logger = logging.getLogger(f'thread-cpu-{id(self)}')
        logger.setLevel(logging.INFO)
        records = []
        class Handler(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())
        handler = Handler()
        logger.addHandler(handler)
        started = threading.Event()
        stop_busy = threading.Event()

        def burn_cpu():
            started.set()
            while not stop_busy.is_set():
                pass

        handle = thread_cpu_log.start(logger, interval=.2)
        time.sleep(.02)
        busy = threading.Thread(target=burn_cpu, name='busy-test')
        busy.start()
        self.assertTrue(started.wait(.5))
        try:
            deadline = time.monotonic() + 2
            while not records and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(records)
            self.assertIn('thread cpu 0.2s: process ', records[0])
            self.assertIn(' faults ', records[0])
            self.assertRegex(records[0], r'\| busy-test [0-9]+\.[0-9]{3}%')
        finally:
            began = time.monotonic()
            handle.stop()
            stop_busy.set()
            busy.join(1)
            logger.removeHandler(handler)
        self.assertLess(time.monotonic() - began, .5)

    def test_sampler_failure_logs_once_and_does_not_escape_thread(self):
        logger = logging.getLogger(f'thread-cpu-error-{id(self)}')
        logger.setLevel(logging.INFO)
        records = []
        class Handler(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())
        handler = Handler()
        logger.addHandler(handler)
        with patch.object(thread_cpu_log, '_sample', side_effect=OSError('sample failed')):
            handle = thread_cpu_log.start(logger, interval=.01)
            deadline = time.monotonic() + 1
            while not records and time.monotonic() < deadline:
                time.sleep(.005)
            handle._thread.join(1)
        logger.removeHandler(handler)
        self.assertEqual(len(records), 1)
        self.assertIn('sample failed', records[0])


if __name__ == '__main__':
    unittest.main()
