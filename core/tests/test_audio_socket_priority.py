"""Audio UDP sockets request the macOS interactive voice queue without blocking audio."""

import socket
import sys
import unittest
from unittest import mock

from core.audio_service import AudioService


class AudioSocketPriorityTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin', 'macOS socket service type')
    def test_macos_socket_uses_interactive_voice(self):
        with AudioService._socket(None) as sock:
            self.assertEqual(sock.getsockopt(socket.SOL_SOCKET, 0x1116), 4)
            self.assertFalse(sock.getblocking())
            self.assertGreater(sock.getsockname()[1], 0)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS socket service type')
    def test_other_platforms_keep_default_service_type(self):
        for platform in ('win32', 'linux'):
            with self.subTest(platform=platform), mock.patch('sys.platform', platform):
                with AudioService._socket(None) as sock:
                    self.assertEqual(sock.getsockopt(socket.SOL_SOCKET, 0x1116), 0)
                    self.assertFalse(sock.getblocking())
                    self.assertGreater(sock.getsockname()[1], 0)

    def test_refused_priority_is_logged_and_socket_remains_usable(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as real:
            wrapper = mock.Mock(wraps=real)
            wrapper.setsockopt.side_effect = OSError('service type refused')
            with mock.patch('sys.platform', 'darwin'), \
                    mock.patch('core.audio_service.socket.socket', return_value=wrapper), \
                    self.assertLogs('core.audio_service', level='WARNING') as logs:
                self.assertIs(AudioService._socket(None), wrapper)
            self.assertIn('service type refused', '\n'.join(logs.output))
            self.assertFalse(real.getblocking())
            self.assertGreater(real.getsockname()[1], 0)


if __name__ == '__main__':
    unittest.main()
