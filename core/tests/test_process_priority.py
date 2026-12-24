import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from core import process_priority
from core.tests import waiting

ROOT = Path(__file__).resolve().parents[2]


class RestoreTests(unittest.TestCase):
    def test_other_platforms_are_left_alone(self):
        with patch.object(sys, "platform", "linux"), patch.object(process_priority, "raise_to_normal") as raised:
            process_priority.restore()
        raised.assert_not_called()

    def test_no_failure_stops_the_start(self):
        # A missing export or a bad argument is not an OSError; neither may stop Beamer starting.
        for error in (OSError("refused"), AttributeError("no such export"), ctypes.ArgumentError("bad argument")):
            with self.subTest(error=type(error).__name__), patch.object(sys, "platform", "win32"), \
                    patch.object(process_priority, "raise_to_normal", side_effect=error), \
                    self.assertLogs("Beamer", "WARNING") as logs:
                process_priority.restore()
            self.assertIn("Could not give Beamer normal memory and disk priority", logs.output[0])

    def test_a_background_start_is_logged_with_what_it_was(self):
        with patch.object(sys, "platform", "win32"), \
                patch.object(process_priority, "raise_to_normal", return_value=(2, 1)), \
                self.assertLogs("Beamer", "INFO") as logs:
            process_priority.restore()
        self.assertIn("(memory priority 2, disk priority 1); raised to normal (5, 2)", logs.output[0])

    def test_a_normal_start_logs_nothing(self):
        with patch.object(sys, "platform", "win32"), \
                patch.object(process_priority, "raise_to_normal", return_value=(5, 2)), \
                self.assertNoLogs("Beamer", "INFO"):
            process_priority.restore()

    def test_every_windows_receiver_restores_its_priority(self):
        # The full app and the Node shell start by different paths; the stripped Node executable
        # reaches the shell without the full app's main().
        for name in ("win_app/kvm_bridge_win.py", "win_app/node_shell_qt.py"):
            with self.subTest(name=name):
                self.assertIn("process_priority.restore()", (ROOT / name).read_text(encoding="utf-8"))


@unittest.skipUnless(sys.platform == "win32", "process memory and disk priority are Windows calls")
class WindowsPriorityTests(unittest.TestCase):
    def setUp(self):
        self.kernel32, self.ntdll = process_priority._libraries()
        self.process = self.kernel32.GetCurrentProcess()
        memory, disk = process_priority.read()
        self.addCleanup(self._set, memory, disk)

    def _set(self, memory, disk):
        value = ctypes.c_uint32(memory)
        self.assertTrue(self.kernel32.SetProcessInformation(self.process, 0, ctypes.byref(value), 4))
        value = ctypes.c_uint32(disk)
        self.assertGreaterEqual(self.ntdll.NtSetInformationProcess(self.process, 33, ctypes.byref(value), 4), 0)

    def test_a_background_process_is_raised_to_normal(self):
        self._set(2, 1)  # What Task Scheduler's default task priority gives a program.
        self.assertEqual(process_priority.read(), (2, 1))
        self.assertEqual(process_priority.raise_to_normal(), (2, 1))
        self.assertEqual(process_priority.read(), (5, 2))

    def test_a_thread_started_while_low_follows_the_process(self):
        # Logging and the crash handler start threads before the call; they must not stay low.
        import threading
        self.kernel32.GetCurrentThread.restype = ctypes.c_void_p
        self.kernel32.GetThreadInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        self.ntdll.NtQueryInformationThread.restype = ctypes.c_long
        self.ntdll.NtQueryInformationThread.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                                        ctypes.c_ulong, ctypes.c_void_p]

        def values():
            memory, disk = ctypes.c_uint32(), ctypes.c_uint32()
            thread = self.kernel32.GetCurrentThread()
            self.assertTrue(self.kernel32.GetThreadInformation(thread, 0, ctypes.byref(memory), 4))
            self.assertGreaterEqual(self.ntdll.NtQueryInformationThread(thread, 22, ctypes.byref(disk), 4, None), 0)
            return memory.value, disk.value

        seen, started, raised = [], threading.Event(), threading.Event()

        def older():
            seen.append(values())
            started.set()
            raised.wait(5)
            seen.append(values())

        self._set(2, 1)
        thread = threading.Thread(target=older)
        thread.start()
        self.assertTrue(waiting.happened(started))
        process_priority.raise_to_normal()
        raised.set()
        thread.join(5)
        self.assertEqual(seen, [(2, 1), (5, 2)])

    def test_only_the_low_one_is_changed(self):
        self._set(5, 1)
        self.assertEqual(process_priority.raise_to_normal(), (5, 1))
        self.assertEqual(process_priority.read(), (5, 2))

    def test_the_product_call_leaves_a_normal_process_normal(self):
        self._set(5, 2)
        process_priority.restore()
        self.assertEqual(process_priority.read(), (5, 2))


if __name__ == "__main__":
    unittest.main()
