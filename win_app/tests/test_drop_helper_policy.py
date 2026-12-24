"""Pipe framing, helper authority and lifetime policy through inert Win32 seams."""
import ctypes
import importlib
import queue
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from core.tests import waiting


class InertApi:
    def __init__(self):
        self.functions = {}

    def __getattr__(self, name):
        if name.isupper():
            return 1
        return self.functions.setdefault(name, Mock())


apis = {name: InertApi() for name in ("win32api", "win32con", "win32event", "win32file", "win32job",
                                    "win32pipe", "win32process", "win32security")}
apis["pywintypes"] = NS(error=OSError, OVERLAPPED=lambda: NS(hEvent=None))
with patch.dict("sys.modules", apis), patch.object(ctypes, "WinDLL", return_value=Mock(), create=True):
    ipc = importlib.import_module("drop_helper_ipc")


class ChannelTests(unittest.TestCase):
    def test_completed_operation_releases_event_and_pending_reference(self):
        event = Mock()
        operation = NS(hEvent=None)
        with patch.object(ipc.pywintypes, "OVERLAPPED", return_value=operation), \
                patch.object(ipc.win32event, "CreateEvent", return_value=event), \
                patch.object(ipc.win32file, "GetOverlappedResult", return_value=23):
            channel = ipc.Channel(Mock())
            self.assertEqual(channel.perform(lambda *args: (0, "buffer")), ((0, "buffer"), 23))
        self.assertEqual(channel.pending, [])
        event.Close.assert_called_once()

    def test_connected_pipe_race_oversize_frame_and_closed_channel_are_distinct(self):
        for status, error in ((535, None), (234, ValueError)):
            event = Mock()
            with self.subTest(status=status), patch.object(ipc.win32event, "CreateEvent", return_value=event):
                channel = ipc.Channel(Mock())
                if error:
                    with self.assertRaises(error):
                        channel.perform(lambda *args: status)
                else:
                    self.assertEqual(channel.perform(lambda *args: status), (535, 0))
                self.assertEqual(channel.pending, [])
                event.Close.assert_called_once()
        with patch.object(ipc.win32event, "CreateEvent", return_value=Mock()):
            channel.closed = True
            call = Mock()
            with self.assertRaises(OSError):
                channel.perform(call)
            call.assert_not_called()

    def test_close_cancels_and_waits_before_releasing_pipe_once(self):
        order = []
        pipe = Mock()
        pipe.Close.side_effect = lambda: order.append("close")
        channel = ipc.Channel(pipe)
        channel.pending = [NS(hEvent="pending-event")]
        with patch.object(ipc, "cancel_pipe", side_effect=lambda _: order.append("cancel")), \
                patch.object(ipc.win32event, "WaitForSingleObject", side_effect=lambda *args: order.append("wait")):
            channel.close()
            channel.close()
        self.assertEqual(order, ["cancel", "wait", "close"])

    def test_framing_sends_encoded_message_and_refuses_malformed_read(self):
        channel = ipc.Channel(Mock())
        with patch.object(channel, "perform") as perform:
            channel.send({"kind": "state"})
            self.assertEqual(ipc.decode(perform.call_args.args[1]), {"kind": "state"})
        with patch.object(ipc.win32file, "AllocateReadBuffer", return_value=bytearray(b"malformed")), \
                patch.object(channel, "perform", return_value=(None, 9)), self.assertRaises(ValueError):
            channel.read()


class HelperPolicyTests(unittest.TestCase):
    def test_medium_launcher_preserves_new_console_for_a_user_process(self):
        handle, thread = Mock(), Mock()
        with patch.object(ipc, "token_identity", return_value=("sid", 1, 0x2000)), \
                patch.object(ipc, "desktop_name", return_value="winsta0\\Default"), \
                patch.object(ipc.win32process, "STARTUPINFO", return_value=NS()), \
                patch.object(ipc.win32process, "CreateProcess", return_value=(handle, thread, 0, 0)) as create, \
                patch.object(ipc.win32job, "AssignProcessToJobObject"), \
                patch.object(ipc.win32process, "ResumeThread"):
            result = ipc.launch(Mock(), ["ssh.exe", "-p", "22", "sam@host"], Mock(), creation_flags=0x10)
        self.assertIs(result, handle)
        self.assertTrue(create.call_args.args[5] & 0x10)
        self.assertFalse(create.call_args.args[5] & 0x08000000)

    def helper(self):
        helper = ipc.DropHelper.__new__(ipc.DropHelper)
        helper.closed, helper.ready = threading.Event(), threading.Event()
        helper.close_lock = threading.Lock()
        helper.outgoing, helper.events = queue.Queue(maxsize=1), queue.Queue(maxsize=32)
        helper.error, helper.started = None, ipc.time.monotonic()
        helper.job, helper.process, helper.pipe, helper.token, helper.stop = [Mock() for _ in range(5)]
        helper.channel = Mock()
        return helper

    def test_state_coalesces_to_latest_and_expired_connection_fails_closed(self):
        helper = self.helper()
        helper.state({"kind": "state", "generation": 1})
        helper.state({"kind": "state", "generation": 2})
        self.assertEqual(helper.outgoing.get_nowait()["generation"], 2)
        helper.started -= 11
        with self.assertRaisesRegex(OSError, "ten seconds"):
            helper.state({"kind": "state"})
        self.assertTrue(helper.closed.is_set())

    def test_close_releases_owned_handles_once_and_closes_channel(self):
        helper = self.helper()
        handles = [helper.job, helper.process, helper.token]
        with self.processes(0):
            helper.close()
            helper.close()
            helper.finishing.join(waiting.HANG_SECONDS)
        for handle in handles:
            handle.Close.assert_called_once()
        helper.channel.close.assert_called_once()
        self.assertTrue(helper.closed.is_set())

    def processes(self, *counts):
        remaining = list(counts)
        return patch.object(ipc.win32job, "QueryInformationJobObject", side_effect=lambda *_args: {
            "ActiveProcesses": remaining.pop(0) if len(remaining) > 1 else remaining[0]})

    def test_close_lets_the_helper_leave_before_its_job_is_ended(self):
        helper = self.helper()
        order = []
        helper.channel.close.side_effect = lambda: order.append("pipe")
        helper.job.Close.side_effect = lambda: order.append("job")
        with self.processes(2, 1, 0) as query, \
                patch.object(ipc.time, "sleep", side_effect=lambda _seconds: order.append("wait")):
            helper.close()
            helper.finishing.join(waiting.HANG_SECONDS)
        self.assertEqual(order, ["pipe", "wait", "wait", "job"])
        self.assertEqual(query.call_count, 3)
        self.assertFalse(helper.finishing.daemon)

    def test_a_stuck_helper_is_still_ended(self):
        helper = self.helper()
        job = helper.job
        with self.processes(1), patch.object(ipc, "HELPER_EXIT_SECONDS", 0.1):
            helper.close()
            helper.finishing.join(waiting.HANG_SECONDS)
        job.Close.assert_called_once()

    def test_a_watcher_that_closes_first_preserves_the_shutdown_grace_period(self):
        helper = self.helper()
        helper.ready.set()
        job = helper.job
        watcher = threading.Thread(target=helper._watch, daemon=True)
        with self.processes(0), patch.object(ipc.win32api, "DuplicateHandle", return_value=Mock()), \
                patch.object(ipc.win32event, "WaitForMultipleObjects", return_value=ipc.win32event.WAIT_OBJECT_0):
            watcher.start()
            waiting.ended(watcher)
            self.assertFalse(watcher.is_alive())
            helper.close()
            helper.finishing.join(waiting.HANG_SECONDS)
        job.Close.assert_called_once()
        self.assertFalse(helper.finishing.daemon)

    def test_an_unreadable_job_is_still_ended(self):
        helper = self.helper()
        job = helper.job
        with patch.object(ipc.win32job, "QueryInformationJobObject", side_effect=OSError("gone")):
            helper.close()
            helper.finishing.join(waiting.HANG_SECONDS)
        job.Close.assert_called_once()

    def test_source_context_cannot_yield_when_closed_and_always_reverts(self):
        helper = self.helper()
        with patch.object(ipc.win32security, "ImpersonateLoggedOnUser") as impersonate, \
                patch.object(ipc.win32security, "RevertToSelf") as revert:
            with self.assertRaises(ValueError):
                with helper.source_context():
                    raise ValueError("source failed")
            impersonate.assert_called_once_with(helper.token)
            revert.assert_called_once()
            helper.closed.set()
            with self.assertRaises(OSError):
                with helper.source_context():
                    self.fail("closed helper yielded")
            impersonate.assert_called_once()

    def test_untrusted_pipe_client_never_sets_ready_or_starts_writer(self):
        helper = self.helper()
        process, token = Mock(), Mock()
        with patch.object(ipc, "pipe_pid", return_value=123), \
                patch.object(ipc.win32api, "OpenProcess", return_value=process), \
                patch.object(ipc.win32security, "OpenProcessToken", return_value=token), \
                patch.object(ipc.win32job, "IsProcessInJob", return_value=False), \
                patch.object(ipc.threading, "Thread") as thread:
            helper._connect()
        self.assertFalse(helper.ready.is_set())
        self.assertTrue(helper.closed.is_set())
        self.assertIn("Untrusted", helper.error)
        thread.assert_not_called()
        process.Close.assert_called_once()
        token.Close.assert_called_once()

    def test_writer_failure_wakes_lifetime_owner(self):
        helper = self.helper()
        helper.outgoing.put_nowait({"kind": "state"})
        helper.channel.send.side_effect = OSError("pipe gone")
        helper._write()
        self.assertTrue(helper.closed.is_set())
        self.assertEqual(helper.error, "pipe gone")

    def test_unavailable_writer_thread_never_leaves_a_ready_but_silent_helper(self):
        helper = self.helper()
        with patch.object(ipc, "pipe_pid", return_value=123), \
                patch.object(ipc, "token_identity", return_value=("same", 1, 0x2000)), \
                patch.object(ipc.win32job, "IsProcessInJob", return_value=True), \
                patch.object(ipc.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            helper._connect()
        self.assertFalse(helper.ready.is_set())
        self.assertTrue(helper.closed.is_set())
        self.assertEqual(helper.error, "can't start new thread")

    def test_process_exit_or_close_signal_releases_duplicated_handle(self):
        for signalled, error in ((1, "Drop helper exited"), (2, None)):
            helper = self.helper()
            helper.ready.set()
            process = Mock()
            with patch.object(ipc.win32api, "DuplicateHandle", return_value=process), \
                    patch.object(ipc.win32event, "WaitForMultipleObjects", return_value=signalled), \
                    patch.object(helper, "close") as close:
                helper._watch()
            self.assertEqual(helper.error, error)
            process.Close.assert_called_once()
            close.assert_called_once()

    def test_elevated_process_accepts_only_same_user_session_medium_shell_token(self):
        for identity, allowed in ((("user", 1, 0x2000), True), (("other", 1, 0x2000), False),
                                  (("user", 2, 0x2000), False), (("user", 1, 0x3000), False)):
            current, shell_token, process, duplicated = [Mock() for _ in range(4)]
            user32 = Mock()
            user32.GetShellWindow.return_value = 50
            with self.subTest(identity=identity), \
                    patch.object(ctypes, "WinDLL", return_value=user32, create=True), \
                    patch.object(ipc.win32process, "GetWindowThreadProcessId", return_value=(1, 42)), \
                    patch.object(ipc.win32api, "OpenProcess", return_value=process), \
                    patch.object(ipc.win32security, "OpenProcessToken", side_effect=[current, shell_token]), \
                    patch.object(ipc, "token_identity", side_effect=[("user", 1, 0x3000), identity]), \
                    patch.object(ipc.win32security, "DuplicateTokenEx", return_value=duplicated) as duplicate:
                if allowed:
                    self.assertIs(ipc.medium_token(), duplicated)
                    duplicate.assert_called_once()
                else:
                    with self.assertRaisesRegex(OSError, "same user/session"):
                        ipc.medium_token()
                    duplicate.assert_not_called()
                current.Close.assert_called_once()
                shell_token.Close.assert_called_once()
                process.Close.assert_called_once()

    def test_medium_process_uses_its_own_token_without_searching_for_explorer(self):
        current, token = Mock(), Mock()
        with patch.object(ipc.win32security, "OpenProcessToken", side_effect=[current, token]), \
                patch.object(ipc, "token_identity", return_value=("user", 1, 0x2000)), \
                patch.object(ctypes, "WinDLL", create=True) as dll:
            self.assertIs(ipc.medium_token(), token)
        current.Close.assert_called_once()
        token.Close.assert_not_called()
        dll.assert_not_called()
