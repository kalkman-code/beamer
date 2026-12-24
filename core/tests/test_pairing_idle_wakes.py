"""PairingService wakes for scheduled work, packets, and shutdown."""

import logging
import socket
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from core import pairing
from core.pairing import PairingService
from core.tests import made_up_time


@made_up_time.each_test
class PairingIdleWakeTests(unittest.TestCase):
    def make_service(self):
        return PairingService(
            'Idle peer', b'i' * 16, 'windows', lambda: 24820, list, lambda *_: None,
            logger=logging.getLogger('pairing-idle-wakes-test'), bind_port=0, tcp_port=0,
            announce_to=('127.0.0.1', 1),
        )

    def test_receive_timeout_tracks_idle_and_active_deadlines(self):
        service = self.make_service()
        now = time.monotonic()
        next_beacon = now + pairing.BEACON_INTERVAL_SECONDS
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 2.0)
        service.group_recovery = SimpleNamespace(recovery_messages=lambda: [])
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 2.0)
        service.group_recovery.recovery_messages = lambda: [({}, None)]
        service._recovery_next = now + 0.2
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 0.2)
        service.group_recovery = None
        service._recovery_next = 0.0

        service.active_discovery = True
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 0.5)
        service.active_discovery = False
        service._nearby = SimpleNamespace(active=True, deadline=now + 0.2)
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 0.2)

        service._nearby = None
        service.host.code = '123456'
        service.host.expires_at = now + 0.3
        self.assertAlmostEqual(service._receive_timeout(now, next_beacon), 0.3)

    def test_idle_loop_beacons_on_schedule_and_handles_packets_promptly(self):
        target = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        target.bind(('127.0.0.1', 0))
        target.settimeout(0.1)
        self.addCleanup(target.close)
        service = self.make_service()
        service.announce_to = ('127.0.0.1', target.getsockname()[1])
        loop_passes = []
        handled = threading.Event()
        handled_at = []
        send_find = service._send_find
        dispatch = service._dispatch

        def counted_send_find(sock):
            loop_passes.append(time.monotonic())
            send_find(sock)

        def observed_dispatch(*args):
            dispatch(*args)
            handled_at.append(time.monotonic())
            handled.set()

        with mock.patch.object(service, '_send_find', side_effect=counted_send_find), \
                mock.patch.object(service, '_dispatch', side_effect=observed_dispatch):
            service.start()
            self.addCleanup(service.stop)
            deadline = time.monotonic() + 4.5
            beacons = []
            while time.monotonic() < deadline:
                try:
                    data, _address = target.recvfrom(pairing.MAX_DATAGRAM_BYTES + 1)
                except socket.timeout:
                    continue
                message = pairing.decode(data)
                if message and message.get('type') == pairing.MSG_BEACON:
                    beacons.append(time.monotonic())

            idle_pass_count = len(loop_passes)
            self.assertLessEqual(idle_pass_count, 4, 'idle loop passes should follow beacon deadlines')
            self.assertGreaterEqual(len(beacons), 3, 'beacons continue during the idle interval')
            gaps = [later - earlier for earlier, later in zip(beacons, beacons[1:])]
            self.assertTrue(all(1.7 <= gap <= 2.3 for gap in gaps), gaps)

            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sent_at = time.monotonic()
                sender.sendto(pairing.encode({'type': pairing.MSG_FIND}),
                              ('127.0.0.1', service.listening_port))
                self.assertTrue(handled.wait(0.2), 'a datagram wakes the receive loop promptly')
                self.assertLessEqual(handled_at[0] - sent_at, 0.2)
            finally:
                sender.close()

            thread = service._thread
            stopping_at = time.monotonic()
            service.stop()
            self.assertFalse(thread.is_alive(), 'stop wakes the longer idle receive timeout')
            self.assertLess(time.monotonic() - stopping_at, 2.0)


if __name__ == '__main__':
    unittest.main()
