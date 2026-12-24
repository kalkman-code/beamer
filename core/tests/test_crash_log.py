"""core/crash_log.py: a worker thread's uncaught exception reaches the log, and a fatal signal leaves
every thread's Python stack in crash.log."""

import logging
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import unittest.mock
from pathlib import Path

from core import crash_log

REPO = Path(__file__).resolve().parent.parent.parent


class Catch(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class AThreadThatRaises(unittest.TestCase):
    def setUp(self):
        before = threading.excepthook
        self.addCleanup(setattr, threading, "excepthook", before)
        self.logger = logging.getLogger("crash-log-test")
        self.logger.propagate = False
        self.catch = Catch()
        self.logger.addHandler(self.catch)
        self.addCleanup(self.logger.removeHandler, self.catch)

    def test_its_exception_and_the_thread_are_in_the_log(self):
        with tempfile.TemporaryDirectory() as directory:
            crash_log.install(directory, self.logger, fatal_signals=False)

            def fails():
                raise ValueError("lost on a worker thread")

            worker = threading.Thread(target=fails, name="Beamer-link")
            worker.start()
            worker.join()
        [record] = self.catch.records
        self.assertEqual(record.levelno, logging.CRITICAL)
        self.assertIn("Beamer-link", record.getMessage())
        self.assertIs(record.exc_info[0], ValueError)


class TheMainThreadThatRaises(unittest.TestCase):
    def test_its_exception_reaches_the_log_before_the_process_ends(self):
        # The beta.30 start-up crash: an exception out of main() went to a stderr that a launched
        # app discards, and Beamer.log stopped at its last ordinary line.
        script = (
            "import logging, sys\n"
            "from core import crash_log\n"
            "logger = logging.getLogger('Beamer')\n"
            "logger.setLevel(logging.INFO)\n"
            f"logger.addHandler(logging.FileHandler({str(Path(self.directory) / 'Beamer.log')!r}))\n"
            f"crash_log.install({self.directory!r}, logger, fatal_signals=False)\n"
            "logger.info('type: Hanken Grotesk / B612 Mono')\n"
            "raise KeyError('startup state this Mac holds')\n"
        )
        result = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True, timeout=30)
        text = (Path(self.directory) / "Beamer.log").read_text(encoding="utf-8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("the main thread ended on an uncaught exception", text)
        self.assertIn("KeyError: 'startup state this Mac holds'", text)
        self.assertIn("KeyError", result.stderr.decode(), "the earlier hook still reports it")

    def test_a_deliberate_exit_is_not_logged_as_a_crash(self):
        before = sys.excepthook
        self.addCleanup(setattr, sys, "excepthook", before)
        before_thread = threading.excepthook
        self.addCleanup(setattr, threading, "excepthook", before_thread)
        logger = logging.getLogger("crash-log-exit-test")
        logger.propagate = False
        catch = Catch()
        logger.addHandler(catch)
        self.addCleanup(logger.removeHandler, catch)
        # The hook under test chains to the one before it; a runner's own hook would record the exit.
        sys.excepthook = lambda *_details: None
        crash_log.install(self.directory, logger, fatal_signals=False)
        with open(os.devnull, "w") as quiet, unittest.mock.patch("sys.stderr", new=quiet):
            sys.excepthook(SystemExit, SystemExit(0), None)
        self.assertEqual(catch.records, [])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = temporary.name


def _run_child(directory, ending):
    script = (
        "import os, signal, threading, time\n"
        "from core import crash_log\n"
        f"crash_log.install({directory!r}, fatal_signals=True)\n"
        "def waits_on_the_link():\n"
        "    time.sleep(30)\n"
        "threading.Thread(target=waits_on_the_link, daemon=True).start()\n"
        "time.sleep(0.2)\n"
        + ending
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True, timeout=30)
    return result, (Path(directory) / "crash.log").read_text(encoding="utf-8")


class FatalSignalDefault(unittest.TestCase):
    def test_every_system_but_windows_keeps_a_crash_file(self):
        for platform, armed in (("darwin", True), ("linux", True), ("win32", False)):
            with self.subTest(platform), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(crash_log.sys, "platform", platform), \
                    mock.patch.object(crash_log.sys, "excepthook"), \
                    mock.patch.object(crash_log.threading, "excepthook"), \
                    mock.patch.object(crash_log, "_fault_file"), \
                    mock.patch.object(crash_log.faulthandler, "enable") as enable:
                crash_log.install(directory)
                self.assertEqual(enable.called, armed)
                if armed:
                    crash_log._fault_file.close()


# Not on macOS: a real fatal signal there makes ReportCrash put a crash report and its dialog on
# the desktop of whoever is at the Mac. The Mac test below proves the same
# wiring without dying.
@unittest.skipUnless(sys.platform.startswith("linux"), "a real fatal signal runs on Linux only")
class AFatalSignal(unittest.TestCase):
    def test_leaves_the_python_stack_of_every_thread_in_crash_log(self):
        with tempfile.TemporaryDirectory() as directory:
            result, text = _run_child(directory, "os.kill(os.getpid(), signal.SIGSEGV)\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Segmentation fault", text)
        self.assertIn("waits_on_the_link", text)


@unittest.skipUnless(sys.platform == "darwin", "the Mac's quiet stand-in for the fatal signal")
class TheFatalSignalHandlerOnTheMac(unittest.TestCase):
    def test_is_armed_and_writes_every_threads_stack_to_crash_log(self):
        # faulthandler's own dump into the very descriptor the fatal handler writes to: the stack
        # the signal would leave, with no process dying and nothing for ReportCrash to see.
        ending = (
            "import faulthandler, sys\n"
            "assert faulthandler.is_enabled()\n"
            "faulthandler.dump_traceback(file=crash_log._fault_file, all_threads=True)\n"
            "crash_log._fault_file.flush()\n"
            "sys.exit(3)\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            result, text = _run_child(directory, ending)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("waits_on_the_link", text)
        self.assertIn("Current thread", text)


if __name__ == "__main__":
    unittest.main()
