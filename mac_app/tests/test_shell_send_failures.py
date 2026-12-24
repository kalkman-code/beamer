"""Finder requests preserve callback failures and tolerate unavailable service registration."""
import subprocess
import threading
import unittest
from unittest import mock

import shell_send_mac as shell
from core.tests import waiting


class FinderDispatchTests(unittest.TestCase):
    def test_main_thread_returns_directly_without_scheduling(self):
        schedule = mock.Mock()
        result = object()
        self.assertIs(shell.on_main_thread(lambda: result, schedule), result)
        schedule.assert_not_called()

    def test_main_thread_callback_error_reaches_requester(self):
        callbacks, errors = [], []
        scheduled = threading.Event()
        error = ValueError("invalid Finder selection")

        def schedule(callback):
            callbacks.append(callback)
            scheduled.set()

        def request():
            try:
                shell.on_main_thread(mock.Mock(side_effect=error), schedule)
            except Exception as caught:
                errors.append(caught)

        worker = threading.Thread(target=request)
        worker.start()
        try:
            self.assertTrue(waiting.happened(scheduled))
            callbacks.pop()()
        finally:
            waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [error])

    def test_an_unbundled_source_run_never_executes_a_finder_helper(self):
        with mock.patch.object(shell.Path, "is_file", return_value=False), mock.patch.object(shell.subprocess, "run") as run:
            shell.register_service("/synthetic/Beamer.app", mock.Mock())
        run.assert_not_called()

    def test_helper_failure_is_reported_without_preventing_app_startup(self):
        for outcome in (subprocess.CompletedProcess([], 7), OSError("missing helper"),
                        subprocess.TimeoutExpired("helper", 5)):
            with self.subTest(outcome=type(outcome).__name__), \
                    mock.patch.object(shell.Path, "is_file", return_value=True), \
                    mock.patch.object(shell.subprocess, "run") as run:
                if isinstance(outcome, Exception):
                    run.side_effect = outcome
                else:
                    run.return_value = outcome
                logger = mock.Mock()
                shell.register_service("/synthetic/Beamer.app", logger)
                logger.warning.assert_called_once()

    def test_a_slow_helper_does_not_hold_up_startup(self):
        release = threading.Event()
        called = threading.Event()

        def slow_run(*_args, **_kwargs):
            called.set()
            release.wait(waiting.HANG_SECONDS)
            return subprocess.CompletedProcess([], 0)

        logger = mock.Mock()
        with mock.patch.object(shell.Path, "is_file", return_value=True), \
                mock.patch.object(shell.subprocess, "run", side_effect=slow_run) as run:
            worker = shell.register_service_in_background("/synthetic/Beamer.app", logger)
            try:
                self.assertTrue(waiting.happened(called))
                self.assertTrue(worker.is_alive())
                self.assertTrue(worker.daemon)
                self.assertIsNot(worker, threading.main_thread())
            finally:
                release.set()
                waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        run.assert_called_once()
        logger.warning.assert_not_called()
