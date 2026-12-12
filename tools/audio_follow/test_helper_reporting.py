"""Keep a failed helper's evidence without inventing native counters."""
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from receipt_reporting import helper_result, ReceiverDiagnostics


class HelperReportingTests(unittest.TestCase):
    def player(self, stderr, code):
        return SimpleNamespace(process=SimpleNamespace(stdin=io.BytesIO(), wait=Mock(return_value=code)),
                               errors=Mock(), _stderr=bytearray(stderr))

    def test_empty_report_keeps_exit_and_fails_closed(self):
        result = helper_result(self.player(b'', 1))
        self.assertEqual(result['helper_exit'], 1)
        self.assertIsNone(result['helper_report'])
        self.assertEqual(result['helper_stderr'], '')
        self.assertTrue(result['helper_report_error'])

    def test_native_error_is_retained(self):
        result = helper_result(self.player(b'output device was lost\n', 2))
        self.assertEqual(result['helper_exit'], 2)
        self.assertEqual(result['helper_stderr'], 'output device was lost\n')
        self.assertIsNone(result['helper_report'])

    def test_valid_report_preserves_original_counters(self):
        result = helper_result(self.player(b'{"underruns":1,"submitted_frames":480}\n', 0))
        self.assertEqual(result['helper_report'], dict(underruns=1, submitted_frames=480))
        self.assertEqual(result['helper_report_error'], '')

    def test_non_object_report_fails_closed(self):
        self.assertIsNone(helper_result(self.player(b'[]\n', 0))['helper_report'])

    def test_enumeration_timeout_is_retained_and_hooks_are_restored(self):
        import subprocess
        from unittest.mock import patch
        from core.audio_windows import WindowsPlaybackWorker
        original_close = WindowsPlaybackWorker.close
        with patch('receipt_reporting.subprocess.run', side_effect=subprocess.TimeoutExpired('outputs', 2)) as original:
            diagnostics = ReceiverDiagnostics()
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    subprocess.run(['synthetic-helper.exe', 'outputs'])
            finally:
                result = diagnostics.close()
            self.assertIs(subprocess.run, original)
        self.assertIs(WindowsPlaybackWorker.close, original_close)
        self.assertEqual(result['events'][-1]['kind'], 'enumeration_error')
        self.assertEqual(result['events'][-1]['error'], 'TimeoutExpired')

    def test_close_keeps_call_stack_and_original_exit_state(self):
        import threading
        from unittest.mock import patch
        from core.audio_windows import WindowsPlaybackWorker
        worker = SimpleNamespace(closed=threading.Event(), process=Mock(), _error=OSError('lost'))
        worker.process.poll.return_value = None
        with patch.object(WindowsPlaybackWorker, 'close') as original:
            diagnostics = ReceiverDiagnostics()
            try:
                WindowsPlaybackWorker.close(worker)
            finally:
                result = diagnostics.close()
            original.assert_called_once_with(worker)
        event = result['events'][-1]
        self.assertEqual(event['kind'], 'player_close')
        self.assertEqual(event['error'], 'lost')
        self.assertIsNone(event['returncode'])
        self.assertFalse(event['already_closed'])
        self.assertIn('test_close_keeps_call_stack_and_original_exit_state', event['stack'])


if __name__ == '__main__':
    unittest.main()
