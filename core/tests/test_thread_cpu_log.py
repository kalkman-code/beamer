import logging
import threading
import time
import unittest
from unittest.mock import patch

from core import thread_cpu_log
from core.tests import waiting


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
        self.assertTrue(waiting.happened(started))
        try:
            waiting.until(lambda: records)
            self.assertIn('thread cpu 0.2s: process ', records[0])
            self.assertIn(' faults ', records[0])
            self.assertRegex(records[0], r'\| busy-test [0-9]+\.[0-9]{3}%')
        finally:
            handle.stop()
            stop_busy.set()
            busy.join(1)
            logger.removeHandler(handler)

    def test_stop_wakes_a_sampler_that_waits_for_its_next_interval(self):
        handle = thread_cpu_log.start(logging.getLogger(f'thread-cpu-stop-{id(self)}'), interval=10 * waiting.HANG_SECONDS)
        stopper = threading.Thread(target=handle.stop, daemon=True)
        stopper.start()
        waiting.ended(stopper)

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
            waiting.until(lambda: records)
            time.sleep(.05)
            handle.stop()
        logger.removeHandler(handler)
        self.assertEqual(len(records), 1)
        self.assertIn('sample failed', records[0])

    def test_held_log_summaries_are_written_even_when_the_sampler_has_failed(self):
        written = threading.Event()
        with patch.object(thread_cpu_log, '_sample', side_effect=OSError('sample failed')), \
                patch.object(thread_cpu_log.log_repeat, 'flush_all', side_effect=written.set):
            handle = thread_cpu_log.start(logging.getLogger(f'thread-cpu-flush-{id(self)}'), interval=.01)
            self.addCleanup(handle.stop)
            self.assertTrue(waiting.happened(written))


if __name__ == '__main__':
    unittest.main()
