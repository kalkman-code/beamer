"""Native synthetic loopback only. Never opens a capture or playback device."""

import errno
import os
from pathlib import Path
import re
import select
import socket
import sys
import time
import unittest

from core.audio_macos import NativeAudioWorker
from core.audio_runtime import SendStream
from core.tests.test_audio_security import pair, A, B, STREAM


class NativeLoopback:
    def __init__(self, helper, *, source_seconds=15, destination=None):
        self.tx_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for sock in (self.tx_socket, self.rx_socket):
            sock.bind(('127.0.0.1', 0))
            sock.setblocking(False)
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        self.tx = self.a.audio_channel(STREAM, sending=True, endpoint=self.rx_socket.getsockname())
        if destination is not None:
            # Test-only: endpoint() refuses broadcast, so set the address the helper is given directly.
            self.tx._endpoint = destination
        self.rx = self.b.audio_channel(STREAM, sending=False, endpoint=self.tx_socket.getsockname())
        self.capture = NativeAudioWorker([str(helper), 'synthetic-silence', str(source_seconds)])
        self.failures = []
        self.worker = SendStream(self.tx, self.tx_socket, self.capture,
                                 lambda: self.failures.append(self.worker.error), start=False)
        self.worker.start()

    def receive(self, seconds):
        frames = []
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if select.select([self.rx_socket], [], [], min(.05, max(0, until - time.monotonic())))[0]:
                frames.append(self.rx.receive(self.rx_socket))
            if self.failures:
                raise RuntimeError(self.failures[0])
        return frames

    def renew(self):
        offer = self.a.audio_renew(STREAM)
        accepted = self.b.accept_audio_renew(offer)
        self.a.finish_audio_renew(accepted)

    def close(self):
        try:
            self.worker.close()
        finally:
            self.rx_socket.close()


@unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('BEAMER_MAC_SENDER_HELPER'),
                     'requires an explicitly built native helper on macOS')
class MacSenderTests(unittest.TestCase):
    def fixture(self, **kwargs):
        fixture = NativeLoopback(Path(os.environ['BEAMER_MAC_SENDER_HELPER']), **kwargs)
        self.addCleanup(fixture.close)
        self.assertIsNotNone(getattr(fixture.worker, 'native_sender', None))
        return fixture

    def test_packets_authenticate_and_decode_with_the_existing_python_receiver(self):
        from core.audio_codec import Opus
        fixture = self.fixture()
        frames = fixture.receive(.25)
        self.assertGreaterEqual(len(frames), 10)
        self.assertEqual([frame[0] for frame in frames], list(range(len(frames))))
        codec = Opus()
        try:
            self.assertTrue(all(len(codec.decode(frame[3])) == 1920 for frame in frames))
        finally:
            codec.close()
        self.assertFalse(fixture.failures)

    def test_sender_progress_does_not_require_the_python_interpreter(self):
        fixture = self.fixture()
        first = fixture.receive(.1)
        old_interval = sys.getswitchinterval()
        try:
            sys.setswitchinterval(.5)
            until = time.monotonic() + .2
            while time.monotonic() < until:
                pass
        finally:
            sys.setswitchinterval(old_interval)
        frames = fixture.receive(.1)
        self.assertGreaterEqual(len(frames), 20)
        self.assertLess(frames[-1][0] - first[-1][0], 50)
        fixture.worker.close()
        self.assertLess(fixture.worker.native_metrics['max_capture_to_send_ns'], 20_000_000)
        self.assertEqual(fixture.worker.dropped, 0)

    def test_renewal_preserves_sequence_and_revocation_stops_native_transmission(self):
        fixture = self.fixture()
        before = fixture.receive(.15)
        fixture.renew()
        after = fixture.receive(.15)
        self.assertEqual(after[0][0], before[-1][0] + 1)
        self.assertEqual(fixture.tx.epoch, 2)
        fixture.tx.revoke()
        self.assertIsNotNone(fixture.worker.native_sender.process.poll())
        # Drain already-sent packets, then verify no new datagram arrives.
        while select.select([fixture.rx_socket], [], [], 0)[0]:
            fixture.rx_socket.recvfrom(1200)
        self.assertFalse(select.select([fixture.rx_socket], [], [], .05)[0])

    def test_unexpected_native_capture_eof_reaches_the_failure_callback(self):
        fixture = self.fixture(source_seconds=1)
        until = time.monotonic() + 3
        while not fixture.failures and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(fixture.failures, ['Native audio sender failed: capture ended'])
        self.assertEqual(fixture.worker.sent, 100)

    def test_socket_error_reaches_the_failure_callback_with_step_and_errno(self):
        # Broadcast without SO_BROADCAST fails in sendto (EACCES with a route, ENETUNREACH or
        # EHOSTUNREACH without one), a stand-in for the field EHOSTUNREACH that used to surface
        # only as "native workers stopped".
        fixture = self.fixture(destination=('255.255.255.255', 9))
        until = time.monotonic() + 3
        while not fixture.failures and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(len(fixture.failures), 1)
        code = int(re.fullmatch(r'Native audio sender failed: sendto: .+ \(errno (\d+)\)',
                                fixture.failures[0]).group(1))
        self.assertIn(code, (errno.EACCES, errno.ENETUNREACH, errno.EHOSTUNREACH))
        self.assertIn(os.strerror(code), fixture.failures[0])

    def test_native_epoch_expires_without_waiting_for_python_housekeeping(self):
        fixture = self.fixture()
        fixture.receive(.1)
        with fixture.tx._lock:
            fixture.tx._created = time.monotonic() - 59.8
            expires = fixture.tx._created + 60
            fixture.tx._update_native_sender()
        until = time.monotonic() + 2
        while not fixture.failures and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual(len(fixture.failures), 1)
        self.assertIn(fixture.failures[0], (
            'Native audio sender failed: epoch expired',
            'Native audio sender failed: epoch expired before send',
        ))
        self.assertLess(fixture.worker.native_metrics['last_send_ns'], round(expires * 1e9))


if __name__ == '__main__':
    unittest.main()
