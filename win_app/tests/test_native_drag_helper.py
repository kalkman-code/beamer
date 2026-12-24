"""Helper event generations and failure handling; offscreen, no native input or settings."""
import os
from contextlib import nullcontext
from pathlib import Path
import queue
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication
from tests.native_drag_fixture import drag_module, helper_module
from core.tests import waiting

drag = drag_module()
windows_handles = unittest.skipUnless(
    sys.platform == "win32", "Requires real pywin32 process/event handles; covered on the Windows rig.")


class HelperEventsTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        QObject.__init__(self.adapter)
        self.adapter.paths = [r'C:\current.txt']
        self.adapter._helper_generation = 4
        self.adapter._helper_probe = None
        self.helper = mock.Mock()
        self.helper.closed = threading.Event()
        self.helper.events = queue.Queue()
        self.adapter.drop_helper = self.helper

    def test_a_helper_thread_failure_does_not_abort_startup_and_can_recover(self):
        host = QObject()
        host.files, host._send_file_to, host._files_peer_caps = mock.Mock(), mock.Mock(), {}
        start = mock.Mock(side_effect=[RuntimeError("can't start new thread"), self.helper])
        with mock.patch.dict(sys.modules, {"drop_helper_ipc": SimpleNamespace(DropHelper=start)}), \
                mock.patch.object(drag, "pywintypes", SimpleNamespace(error=OSError), create=True), \
                mock.patch.object(drag.time, "monotonic", return_value=1000) as now:
            with self.assertLogs("Beamer", level="ERROR"):
                adapter = drag.NativeFileDrag(host)
            self.addCleanup(host.deleteLater)
            self.addCleanup(adapter.close)
            self.assertIsNone(adapter.drop_helper)
            adapter._poll_helper()
            start.assert_called_once()
            now.return_value += 1
            adapter._poll_helper()
            self.assertIs(adapter.drop_helper, self.helper)
            self.assertIs(adapter.service.source_context, self.helper.source_context)

    def test_a_failed_drag_thread_releases_the_drag_and_the_event_filter(self):
        self.adapter.native_running = threading.Event()
        self.adapter._shielded = False
        self.addCleanup(self.adapter._shield, False)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), \
                self.assertRaises(RuntimeError):
            self.adapter.start("drag", [], threading.Event(), mock.Mock(), mock.Mock(), mock.Mock())
        self.assertFalse(self.adapter.native_running.is_set())
        self.assertIsNone(self.adapter._run)
        self.assertFalse(self.adapter._shielded)

    def test_ole_start_failure_ends_the_drag_without_starting_it(self):
        self.adapter.native_running = threading.Event()
        self.adapter._shielded = False
        self.addCleanup(self.adapter._shield, False)
        started, ended = mock.Mock(), mock.Mock()
        with mock.patch.object(threading, "Thread") as thread:
            self.adapter.start("drag", [], threading.Event(), started, ended, mock.Mock())
        ole = mock.Mock()
        ole.OleInitialize.side_effect = OSError("OLE unavailable")
        with mock.patch.object(drag, "pythoncom", ole, create=True), \
                mock.patch.object(drag.ctypes, "OleDLL", create=True) as library, \
                self.assertLogs("Beamer", level="ERROR"):
            thread.call_args.kwargs["target"]()
        library.assert_not_called()
        started.assert_not_called()
        ended.assert_called_once_with(False)
        self.assertFalse(self.adapter.native_running.is_set())
        self.assertIsNone(self.adapter._run)

    def test_stale_events_cannot_replace_current_probe_paths(self):
        self.helper.events.put(dict(kind='paths', generation=3, paths=[r'C:\stale.txt']))
        self.adapter._poll_helper()
        self.assertEqual([r'C:\current.txt'], self.adapter.paths)
        self.helper.events.put(dict(kind='paths', generation=4, paths=[r'C:\fresh.txt']))
        self.adapter._poll_helper()
        self.assertEqual([r'C:\fresh.txt'], self.adapter.paths)

    def test_malformed_paths_disable_the_helper_and_clear_capture(self):
        self.helper.events.put(dict(kind='paths', generation=4, paths=[r'\\remote\share\file']))
        with self.assertLogs('Beamer', level='ERROR'):
            self.adapter._poll_helper()
        self.assertEqual([], self.adapter.paths)
        self.assertIsNone(self.adapter.drop_helper)
        self.helper.close.assert_called_once()

    def test_crashed_helper_cannot_leave_a_stale_capture(self):
        self.helper.error = 'synthetic pipe failure'
        self.helper.closed.set()
        with self.assertLogs('Beamer', level='ERROR'):
            self.adapter._poll_helper()
        self.assertEqual([], self.adapter.paths)
        self.assertIsNone(self.adapter.drop_helper)

    def poll_for(self, clock, seconds, started, lives=False):
        def start():
            helper = mock.Mock(closed=threading.Event(), events=queue.Queue(), error='synthetic exit')
            if not lives:
                helper.closed.set()
            started.append(clock[0])
            return helper
        isolated_ipc = (nullcontext() if sys.platform == "win32" else
                        mock.patch.dict(sys.modules, {"drop_helper_ipc": SimpleNamespace(DropHelper=None)}))
        with isolated_ipc, mock.patch("drop_helper_ipc.DropHelper", side_effect=start), \
                mock.patch.object(drag.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(drag.LOGGER, "exception"):
            for _ in range(round(seconds / .15)):
                clock[0] += .15
                self.adapter._poll_helper()

    def test_a_helper_that_keeps_dying_is_started_less_and_less_often(self):
        self.adapter.drop_helper = None
        clock, started = [1000.0], []
        self.poll_for(clock, 60, started)
        self.assertGreaterEqual(len(started), 3)
        self.assertLessEqual(len(started), 6)
        self.poll_for(clock, 600, started)
        self.assertLessEqual(len(started), 17)

    def test_a_helper_that_ran_well_is_restarted_at_once(self):
        self.adapter.drop_helper = None
        clock, started = [1000.0], []
        self.poll_for(clock, 30, started)
        started.clear()
        self.poll_for(clock, 120, started, lives=True)
        self.assertEqual(len(started), 1)
        self.adapter.drop_helper.closed.set()
        self.poll_for(clock, .3, started, lives=True)
        self.assertEqual(len(started), 2)

    def test_a_stopped_helper_is_restarted_on_a_later_poll(self):
        replacement = mock.Mock()
        replacement.closed = threading.Event()
        replacement.events = queue.Queue()
        self.adapter._helper_retry_at = 0
        self.adapter.app = mock.Mock()
        self.helper.closed.set()
        with self.assertLogs('Beamer', level='ERROR'):
            self.adapter._poll_helper()
        self.assertIsNone(self.adapter.drop_helper)
        isolated_ipc = (nullcontext() if sys.platform == "win32" else
                        mock.patch.dict(sys.modules, {"drop_helper_ipc": SimpleNamespace(DropHelper=None)}))
        with isolated_ipc, mock.patch("drop_helper_ipc.DropHelper", return_value=replacement):
            self.adapter._poll_helper()
        self.assertIs(self.adapter.drop_helper, replacement)

    def test_late_polls_after_quit_cannot_restart_the_helper(self):
        self.adapter.keep_lock = threading.Lock()
        self.adapter.timer = mock.Mock()
        self.adapter.service = mock.Mock()
        self.adapter.phone_zone = self.adapter._probe = self.adapter.active_cancel = None
        self.adapter.targets = []
        self.adapter._shielded = self.adapter.keeping = False
        self.helper.close.side_effect = self.helper.closed.set
        self.adapter.close()
        started = []
        self.poll_for([1000.0], 1, started, lives=True)
        self.assertEqual(started, [])
        self.helper.close.assert_called_once()
        self.assertEqual(self.adapter.paths, [])

    def test_oversize_notice_reaches_the_user_alert(self):
        self.adapter.app = mock.Mock()
        self.helper.events.put(dict(kind='notice', generation=4, reason='selection_too_large'))
        self.adapter._poll_helper()
        self.adapter.app.bridge.alert.emit.assert_called_once()
        self.assertIn('Select fewer files', self.adapter.app.bridge.alert.emit.call_args.args[1])

    def test_handoff_invalidates_events_and_removes_the_probe(self):
        self.adapter._helper_probe = [10, 20, 16, 16]
        self.adapter._reset_helper()
        self.assertEqual(5, self.adapter._helper_generation)
        self.assertIsNone(self.adapter._helper_probe)
        self.helper.events.put(dict(kind='paths', generation=4, paths=[]))
        self.adapter._poll_helper()
        self.assertEqual([r'C:\current.txt'], self.adapter.paths)

    def test_hiding_an_ordinary_drag_invalidates_its_delayed_paths(self):
        generation = self.adapter._helper_generation
        self.adapter._helper_targets([[0, 0, 2, 1080]])
        self.adapter._helper_targets([])
        self.helper.events.put(dict(kind='paths', generation=generation, paths=[r'C:\previous.txt']))
        self.adapter._poll_helper()
        self.assertEqual([], self.adapter.paths)
        self.assertNotEqual(generation, self.helper.state.call_args.args[0]['generation'])


@windows_handles
class HelperSurfaceTests(unittest.TestCase):
    """The helper process side: a carry home reuses the window OLE is already inside."""

    def setUp(self):
        import win32api
        import drop_helper_main as helper_main
        self.main = helper_main
        self.app = QApplication.instance() or QApplication([])
        self.surfaces = helper_main.Surfaces.__new__(helper_main.Surfaces)
        QObject.__init__(self.surfaces)
        self.surfaces.app, self.surfaces.parent = self.app, win32api.GetCurrentProcess()
        self.surfaces.generation, self.surfaces.targets = 6, []
        self.surfaces.incoming, self.surfaces.outgoing = queue.Queue(), queue.Queue()
        self.surfaces.failed = threading.Event()
        self.surfaces.incoming.put(dict(kind='state', generation=6, rects=[[100, 1078, 400, 2]], probe=None))
        self.surfaces.tick()
        self.surfaces.targets[0].entered = [r'C:\held.txt']
        self.addCleanup(lambda: [target.close() for target in self.surfaces.targets])

    def sent(self):
        messages = []
        while not self.surfaces.outgoing.empty():
            messages.append(self.surfaces.outgoing.get_nowait())
        return messages

    def carry(self, cursor):
        self.sent()
        self.surfaces.incoming.put(dict(kind='state', generation=7, rects=[], probe=[192, 1071, 16, 16]))
        with mock.patch.object(self.main.QCursor, 'pos', return_value=cursor):
            self.surfaces.tick()
        return self.sent()

    def test_probe_reusing_the_entered_edge_target_resends_its_paths(self):
        from PySide6.QtCore import QPoint
        self.assertEqual([dict(kind='paths', generation=7, paths=[r'C:\held.txt'])], self.carry(QPoint(200, 1079)))

    def test_a_target_moved_away_from_the_pointer_sends_nothing(self):
        from PySide6.QtCore import QPoint
        self.assertEqual([dict(kind='paths', generation=7, paths=[])], self.carry(QPoint(900, 500)))


class OversizeSelectionTests(unittest.TestCase):
    def test_oversize_paths_are_rejected_with_a_notice_without_failing_the_helper(self):
        drop_helper_main = helper_module()

        surfaces = drop_helper_main.Surfaces.__new__(drop_helper_main.Surfaces)
        surfaces.generation = 1
        surfaces.outgoing = queue.Queue()
        surfaces.failed = threading.Event()
        paths = ["C:\\Users\\Example\\Documents\\" + "a" * 55 + f"{index:04}.txt"
                 for index in range(1000)]
        self.assertFalse(surfaces.paths(paths))
        notice = surfaces.outgoing.get_nowait()
        self.assertEqual(notice["kind"], "notice")
        self.assertEqual(notice["reason"], "selection_too_large")
        self.assertFalse(surfaces.failed.is_set())
        self.assertTrue(surfaces.paths([r"C:\small.txt"]))


class RepeatedStateTests(unittest.TestCase):
    def test_an_unchanged_state_is_not_resent_to_the_helper(self):
        app = QApplication.instance() or QApplication([])
        adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        QObject.__init__(adapter)
        adapter._helper_generation, adapter._helper_probe = 4, None
        adapter.drop_helper = mock.Mock()
        adapter._helper_targets([])
        adapter._helper_targets([])
        self.assertEqual(1, adapter.drop_helper.state.call_count)
        adapter._helper_targets([[0, 0, 2, 1080]])
        self.assertEqual(2, adapter.drop_helper.state.call_count)
        adapter.drop_helper = mock.Mock()
        adapter._helper_targets([[0, 0, 2, 1080]])
        self.assertEqual(1, adapter.drop_helper.state.call_count)


def run_thread(target):
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


class IdleWakeupTests(unittest.TestCase):
    """The drop helper threads block on events instead of polling, and still wake on every exit."""

    def blocked(self, thread):
        thread.join(.5)
        return thread.is_alive()

    def helper_side(self):
        import win32event
        import drop_helper_ipc as ipc
        helper = ipc.DropHelper.__new__(ipc.DropHelper)
        helper.closed, helper.ready = threading.Event(), threading.Event()
        helper.outgoing, helper.error = queue.Queue(maxsize=1), None
        helper.stop = win32event.CreateEvent(None, True, False, None)
        helper.close_lock = threading.Lock()
        helper.started = __import__('time').monotonic()
        return helper

    @windows_handles
    def test_writer_blocks_without_polling_and_wakes_on_close(self):
        helper = self.helper_side()
        helper.channel = mock.Mock()
        thread = run_thread(helper._write)
        self.assertTrue(self.blocked(thread))
        helper.outgoing.put(dict(kind='state'))
        for _ in range(50):
            if helper.channel.send.called:
                break
            thread.join(.02)
        helper.channel.send.assert_called_once_with(dict(kind='state'))
        helper._wake()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())

    @windows_handles
    def test_lifetime_watcher_blocks_then_reports_the_helper_exit(self):
        import win32event
        helper = self.helper_side()
        helper.ready.set()
        helper.process = win32event.CreateEvent(None, True, False, None)
        helper.close = mock.Mock()
        thread = run_thread(helper._watch)
        self.assertTrue(self.blocked(thread))
        win32event.SetEvent(helper.process)
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual('Drop helper exited', helper.error)
        helper.close.assert_called_once()

    @windows_handles
    def test_lifetime_watcher_wakes_when_the_helper_is_closed(self):
        import win32event
        helper = self.helper_side()
        helper.ready.set()
        helper.process = win32event.CreateEvent(None, True, False, None)
        helper.close = mock.Mock()
        thread = run_thread(helper._watch)
        self.assertTrue(self.blocked(thread))
        helper._wake()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(helper.error)

    @windows_handles
    def test_lifetime_watcher_still_enforces_the_connection_deadline(self):
        import time
        import win32event
        helper = self.helper_side()
        helper.started = time.monotonic() - 9.9
        helper.process = win32event.CreateEvent(None, True, False, None)
        helper.close = mock.Mock()
        thread = run_thread(helper._watch)
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual('Drop helper did not connect within ten seconds', helper.error)

    def test_helper_process_has_no_polling_timer_and_fails_through_its_signal(self):
        drop_helper_main = helper_module()
        self.assertNotIn('QTimer', vars(drop_helper_main))
        surfaces = drop_helper_main.Surfaces.__new__(drop_helper_main.Surfaces)
        QObject.__init__(surfaces)
        surfaces.failed, surfaces.outgoing = threading.Event(), queue.Queue(maxsize=32)
        surfaces.channel = mock.Mock()
        surfaces.changed = mock.Mock()
        thread = run_thread(surfaces.write)
        self.assertTrue(self.blocked(thread))
        surfaces.outgoing.put(dict(kind='notice'))
        for _ in range(50):
            if surfaces.channel.send.called:
                break
            thread.join(.02)
        surfaces.channel.send.assert_called_once_with(dict(kind='notice'))
        surfaces.fail()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertTrue(surfaces.failed.is_set())
        surfaces.changed.emit.assert_called_once()
