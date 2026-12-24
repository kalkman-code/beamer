"""Native sender control contracts; no capture API, audio device or helper launch."""

import unittest
import os
import select
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.tests import test_audio_security


class NativeSenderChannelTests(unittest.TestCase):
    def channels(self, clock):
        return test_audio_security.AudioSecurityTests().channels(clock=clock)

    def test_binding_exports_only_live_authorised_sender_state(self):
        now = [10.]
        _, _, tx, rx = self.channels(lambda: now[0])
        sender = Mock()
        tx.bind_native_sender(sender)
        args = sender.update.call_args.args
        self.assertEqual(args, (tx._key, tx._stream, tx._source, tx._destination, 70.))
        with self.assertRaises(ValueError):
            rx.bind_native_sender(Mock())
        with self.assertRaises(ValueError):
            tx.bind_native_sender(Mock())
        with self.assertRaises(ValueError):
            tx.seal(0, 0, 0, b'opus')

    def test_renewal_updates_native_owner_and_revocation_stops_it_synchronously(self):
        now = [10.]
        _, _, tx, _ = self.channels(lambda: now[0])
        sender = Mock()
        tx.bind_native_sender(sender)
        now[0] = 55.
        tx.renew(bytes(range(32)), b'n' * 16, 2)
        self.assertEqual(sender.update.call_args.args,
                         (bytes(range(32)), b'n' * 16, tx._source, tx._destination, 115.))
        tx.revoke()
        sender.cancel.assert_called_once_with()
        self.assertIsNone(tx._key)
        tx.revoke()
        sender.cancel.assert_called_once_with()

    def test_failed_binding_and_failed_renewal_revoke_the_channel(self):
        for operation in ('bind', 'renew'):
            _, _, tx, _ = self.channels(lambda: 10.)
            sender = Mock()
            if operation == 'renew':
                tx.bind_native_sender(sender)
            sender.update.side_effect = OSError('control pipe closed')
            with self.assertRaises(OSError):
                if operation == 'bind':
                    tx.bind_native_sender(sender)
                else:
                    tx.renew(bytes(32), b'n' * 16, 2)
            self.assertIsNone(tx._key)
            sender.cancel.assert_called_once_with()

    def test_expired_channel_cannot_attach_native_owner(self):
        now = [10.]
        _, _, tx, _ = self.channels(lambda: now[0])
        now[0] = 70.
        sender = Mock()
        with self.assertRaises(ValueError):
            tx.bind_native_sender(sender)
        sender.update.assert_not_called()

    def test_failed_native_stop_retains_owner_and_does_not_skip_other_media(self):
        session, _, tx, _ = self.channels(lambda: 10.)
        sender = Mock()
        tx.bind_native_sender(sender)
        sender.cancel.side_effect = OSError('ownership unknown')
        video, headless = Mock(), Mock()
        session._video, session._headless_media = video, headless
        with self.assertRaises(OSError):
            session.revoke_media()
        self.assertIsNone(tx._key)
        self.assertIs(tx._native_sender, sender)
        video.revoke.assert_called_once_with()
        headless.revoke.assert_called_once_with()
        sender.cancel.side_effect = None
        tx.revoke()
        self.assertIsNone(tx._native_sender)

    def test_link_revokes_other_media_even_if_one_audio_cleanup_fails(self):
        session, _, tx, _ = self.channels(lambda: 10.)
        video, headless = Mock(), Mock()
        session._video, session._headless_media = video, headless
        with patch.object(tx, 'revoke', side_effect=OSError('cleanup failed')):
            with self.assertRaisesRegex(OSError, 'cleanup failed'):
                session.revoke_media()
        video.revoke.assert_called_once_with()
        headless.revoke.assert_called_once_with()


class NativeSenderTransportTests(unittest.TestCase):
    def test_native_codec_reports_are_bounded_and_share_the_stream_log(self):
        from core.audio_native_sender import NativeMacSender
        sender = NativeMacSender(Mock(), Mock(), Mock())
        report = b'{"audio_settings":[48000,2,96000,1105,480,2]}\n'
        with self.assertLogs('core.audio_codec', 'INFO') as logs:
            sender._read_reports(report[:20])
            sender._read_reports(report[20:] + report)
            sender._read_reports(b'{"audio_settings":[48000,2,64000,1104,480,2]}\n')
        self.assertEqual(len(logs.output), 2)
        self.assertIn('bandwidth=fullband', logs.output[0])
        self.assertIn('settings changed', logs.output[1])
        self.assertIn('bandwidth=superwideband', logs.output[1])
        sender._read_reports(b'{"error":"sendto: No route to host (errno 65)"}\n')
        self.assertEqual(sender._last_error, 'sendto: No route to host (errno 65)')
        with self.assertRaisesRegex(ValueError, 'Oversized'):
            sender._read_reports(b'x' * 4097)

    def test_configuration_is_one_bounded_pipe_record_with_no_argv_key(self):
        from core.audio_native_sender import NativeMacSender, CONFIG
        capture = Mock(command=['/synthetic/beamer-audio', 'tap-live', '123'])
        sender = NativeMacSender(Mock(), Mock(), capture)
        sender.process = Mock()
        sender.process.stdin.fileno.return_value = 91
        sender.process.poll.return_value = None
        with patch('core.audio_native_sender.os.write', return_value=CONFIG.size) as write:
            sender.update(bytes(range(32)), b's' * 16, b'a' * 16, b'b' * 16, 60.)
        record = write.call_args.args[1]
        self.assertEqual(CONFIG.unpack(record),
                         (bytes(range(32)), b's' * 16, b'a' * 16, b'b' * 16, 60_000_000_000))
        self.assertEqual(len(record), 88)

    def test_partial_control_write_is_fatal(self):
        from core.audio_native_sender import NativeMacSender
        sender = NativeMacSender(Mock(), Mock(), Mock())
        sender.process = Mock()
        sender.process.poll.return_value = None
        with patch('core.audio_native_sender.os.write', return_value=1):
            with self.assertRaises(OSError):
                sender.update(bytes(32), bytes(16), bytes(16), bytes(16), 60.)

    def test_eof_timeout_signals_only_the_same_unreaped_child(self):
        from core.audio_native_sender import NativeMacSender
        sender = NativeMacSender(Mock(), Mock(), Mock())
        sender.process = Mock()
        sender.process.stdin.closed = False
        sender.process.poll.return_value = None
        sender.process_identity = ('42', '7', 'birth')
        sender.process.wait.side_effect = [subprocess.TimeoutExpired('helper', 1),
                                          subprocess.TimeoutExpired('helper', 1), 0]
        with patch.object(sender, '_child_identity', return_value=sender.process_identity) as identity:
            sender.cancel()
        self.assertEqual(identity.call_count, 2)
        sender.process.terminate.assert_called_once_with()
        sender.process.kill.assert_called_once_with()

    def test_unknown_child_identity_is_never_signalled(self):
        from core.audio_native_sender import NativeMacSender
        sender = NativeMacSender(Mock(), Mock(), Mock())
        sender.process = Mock()
        sender.process.stdin.closed = False
        sender.process.poll.return_value = None
        sender.process_identity = ('42', '7', 'birth')
        sender.process.wait.side_effect = subprocess.TimeoutExpired('helper', 1)
        with patch.object(sender, '_child_identity', return_value=('42', '7', 'other birth')):
            with self.assertRaisesRegex(OSError, 'no signal sent'):
                sender.cancel()
        sender.process.terminate.assert_not_called()
        sender.process.kill.assert_not_called()

    def run_monitor(self, *, result=0, record=None, stderr=b'', helper='/synthetic/helper'):
        from core.audio_native_sender import NativeMacSender, STATUS
        channel, sock = Mock(), Mock()
        channel._endpoint = ('127.0.0.1', 12345)
        sock.gettimeout.return_value = 0
        capture = Mock(command=[helper])
        sender = NativeMacSender(channel, sock, capture)
        worker = SimpleNamespace(stop=threading.Event())
        process = Mock()
        process.poll.return_value = result
        process.stdin.closed = False
        status = record if record is not None else STATUS.pack(b'ASN1', 0, 0, 123, 0, 10, 11, 12, 13, 0, 14)
        process.stdout.fileno.return_value = 'stdout'
        process.stderr.fileno.return_value = 'stderr'
        stdout = [status, b'']
        error = None

        def read(fd, size):
            return stderr if fd == 'stderr' else stdout.pop(0)
        with patch('core.audio_native_sender.subprocess.Popen', return_value=process) as popen, \
                patch('core.audio_native_sender.library_path', return_value='/synthetic/opus'), \
                patch.object(sender, '_child_identity', return_value=('42', '7', 'birth')), \
                patch('core.audio_native_sender.os.set_blocking'), \
                patch('core.audio_native_sender.os.read', side_effect=read) as reader, \
                patch('core.audio_native_sender.select.select', return_value=([process.stdout], [], [])):
            if result:
                with self.assertRaisesRegex(OSError, 'sender failed') as raised:
                    sender.run(worker)
                error = str(raised.exception)
            else:
                sender.run(worker)
        self._last_popen = popen
        return sender, worker, capture, reader, error

    def test_bundled_helper_resolves_sibling_libopus_when_env_override_is_unset(self):
        from core.audio_native_sender import opus_library_path
        with tempfile.TemporaryDirectory() as root:
            contents = Path(root) / 'Beamer.app' / 'Contents'
            helper = contents / 'MacOS' / 'beamer-audio'
            bundled = contents / 'Frameworks' / 'libopus.0.dylib'
            helper.parent.mkdir(parents=True)
            bundled.parent.mkdir(parents=True)
            helper.write_bytes(b'')
            bundled.write_bytes(b'')
            symlink = Path(root) / 'beamer-audio-link'
            symlink.symlink_to(helper)
            env = dict(os.environ)
            env.pop('AUD1_OPUS_LIBRARY', None)
            with patch.dict(os.environ, env, clear=True), \
                    patch('core.audio_native_sender.library_path',
                          return_value='/opt/homebrew/lib/libopus.0.dylib') as fallback:
                resolved = opus_library_path(str(helper))
                self.assertEqual(resolved, str(bundled.resolve()))
                self.assertEqual(opus_library_path(str(symlink)), str(bundled.resolve()))
                fallback.assert_not_called()
                self.run_monitor(helper=str(helper))
                self.assertEqual(self._last_popen.call_args.args[0][6], str(bundled.resolve()))

    def test_explicit_opus_library_env_overrides_bundled_helper_sibling(self):
        from core.audio_native_sender import opus_library_path
        with tempfile.TemporaryDirectory() as root:
            contents = Path(root) / 'Beamer.app' / 'Contents'
            helper = contents / 'MacOS' / 'beamer-audio'
            bundled = contents / 'Frameworks' / 'libopus.0.dylib'
            helper.parent.mkdir(parents=True)
            bundled.parent.mkdir(parents=True)
            helper.write_bytes(b'')
            bundled.write_bytes(b'')
            with patch.dict(os.environ, {'AUD1_OPUS_LIBRARY': '/custom/libopus.0.dylib'}), \
                    patch('core.audio_native_sender.library_path',
                          return_value='/opt/homebrew/lib/libopus.0.dylib') as fallback:
                self.assertEqual(opus_library_path(str(helper)), '/custom/libopus.0.dylib')
                fallback.assert_not_called()
                self.run_monitor(helper=str(helper))
                self.assertEqual(self._last_popen.call_args.args[0][6], '/custom/libopus.0.dylib')

    def test_packaged_linux_app_finds_its_own_libopus_without_the_launcher(self):
        from core import audio_codec
        with tempfile.TemporaryDirectory() as root:
            internal = Path(root) / '_internal'
            internal.mkdir()
            bundled = internal / 'libopus.so.0'
            bundled.write_bytes(b'')
            env = dict(os.environ)
            env.pop('AUD1_OPUS_LIBRARY', None)
            with patch.object(audio_codec.sys, 'executable', str(Path(root) / 'Beamer')), \
                    patch.object(audio_codec.sys, '_MEIPASS', str(internal), create=True), \
                    patch.object(audio_codec.ctypes.util, 'find_library', return_value=None):
                with patch.dict(os.environ, env, clear=True):
                    self.assertEqual(audio_codec.library_path(), str(bundled))
                with patch.dict(os.environ, {'AUD1_OPUS_LIBRARY': '/custom/libopus.so.0'}):
                    self.assertEqual(audio_codec.library_path(), '/custom/libopus.so.0')

    def test_non_bundled_helper_falls_back_to_library_path(self):
        from core.audio_native_sender import opus_library_path
        with tempfile.TemporaryDirectory() as root:
            helper = Path(root) / 'dev' / 'beamer-audio'
            helper.parent.mkdir(parents=True)
            helper.write_bytes(b'')
            env = dict(os.environ)
            env.pop('AUD1_OPUS_LIBRARY', None)
            with patch.dict(os.environ, env, clear=True), \
                    patch('core.audio_native_sender.library_path',
                          return_value='/opt/homebrew/lib/libopus.0.dylib') as fallback:
                self.assertEqual(opus_library_path(str(helper)), '/opt/homebrew/lib/libopus.0.dylib')
                fallback.assert_called_once_with()
                self.run_monitor(helper=str(helper))
                self.assertEqual(self._last_popen.call_args.args[0][6], '/synthetic/opus')

    def test_final_status_is_drained_even_if_the_child_already_exited(self):
        _, worker, capture, read, _ = self.run_monitor()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(worker.sent, 123)
        self.assertEqual(worker.native_metrics['max_capture_to_send_ns'], 10)
        capture.start_capture.assert_called_once_with()

    def test_native_failure_is_reported_after_draining_final_metrics(self):
        _, worker, _, _, _ = self.run_monitor(result=2)
        self.assertEqual(worker.sent, 123)

    def test_native_failure_names_the_helper_step_and_errno(self):
        _, _, _, _, error = self.run_monitor(
            result=2, stderr=b'{"error":"sendto: No route to host (errno 65)"}\n')
        self.assertEqual(error, 'Native audio sender failed: sendto: No route to host (errno 65)')

    def test_native_failure_without_a_report_keeps_the_raw_line_or_exit_status(self):
        for stderr, expected in ((b'', 'exit -11'), (b'Fatal error: boom\n', 'Fatal error: boom'),
                                 (b'x' * 500, 'x' * 300)):
            _, _, _, _, error = self.run_monitor(result=-11, stderr=stderr)
            self.assertEqual(error, f'Native audio sender failed: {expected}')


@unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('BEAMER_MAC_SENDER_HELPER'),
                     'explicit native helper required')
class NativeSenderDiagnosticsTests(unittest.TestCase):
    def test_real_helper_reports_its_encoded_packet_settings(self):
        from tools.audio_follow.test_mac_sender import NativeLoopback
        with self.assertLogs('core.audio_codec', 'INFO') as logs:
            fixture = NativeLoopback(Path(os.environ['BEAMER_MAC_SENDER_HELPER']))
            try:
                # Process startup is outside the steady-state packet-rate measurement.
                self.assertTrue(select.select([fixture.rx_socket], [], [], 3)[0],
                                'native helper never sent its first packet')
                self.assertGreaterEqual(len(fixture.receive(.15)), 10)
            finally:
                fixture.close()
        send = [line for line in logs.output if 'direction=send' in line]
        self.assertEqual(len(send), 1, logs.output)
        for field in ('sample_rate=48000', 'channels=2', 'bitrate=96000',
                      'bandwidth=fullband', 'frame_samples=480'):
            self.assertIn(field, send[0])


if __name__ == '__main__':
    unittest.main()
