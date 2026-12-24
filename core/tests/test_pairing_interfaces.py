import unittest
from unittest.mock import Mock, patch

from core import pairing


class PosixInterfaceLibraryTests(unittest.TestCase):
    def test_posix_interfaces_loads_libc_once(self):
        if pairing.sys.platform == 'win32':
            self.skipTest('POSIX interfaces are unavailable on Windows')
        original = pairing._posix_libc
        pairing._posix_libc = None
        try:
            with patch.object(pairing.ctypes.util, 'find_library', wraps=pairing.ctypes.util.find_library) as find:
                self.assertIsInstance(pairing._posix_interfaces(), list)
                self.assertIsInstance(pairing._posix_interfaces(), list)
                self.assertLessEqual(find.call_count, 1)
        finally:
            pairing._posix_libc = original


class ChangingNetworkTests(unittest.TestCase):
    def setUp(self):
        self.interfaces = [('192.168.1.10', '255.255.255.0')]
        self.enterContext(patch.object(pairing, '_interfaces', side_effect=lambda: list(self.interfaces)))
        self.enterContext(patch.object(pairing.socket, 'getaddrinfo', return_value=[]))
        self.enterContext(patch.object(pairing, 'local_address_towards',
                                       side_effect=lambda _host: self.interfaces[0][0]))
        self.log = Mock()
        self.service = pairing.PairingService(
            'Me', b'm' * 16, 'macos', lambda: 24820, lambda: [], lambda *_: None, logger=self.log)
        self.service._own_addresses = frozenset({'192.168.1.10', '127.0.0.1'})
        self.sock = Mock()
        self.service._announce(self.sock)

    def heard(self, address):
        message = pairing.beacon_msg('Me', 24820, None)
        self.service._dispatch(self.sock, message, (address, self.service.bind_port), 0, {}, {})
        return [machine['address'] for machine in self.service.machines()]

    def test_own_beacons_stay_hidden_after_the_address_changes(self):
        self.assertEqual(self.heard('192.168.1.10'), [])
        self.interfaces = [('10.0.5.20', '255.255.255.0')]
        self.service._announce(self.sock)
        self.assertEqual(self.heard('10.0.5.20'), [])
        self.assertEqual(self.heard('192.168.1.10'), ['192.168.1.10'])

    def test_an_offline_computer_logs_once_for_each_outage(self):
        for _outage in range(2):
            self.sock.sendto.side_effect = OSError('no network')
            for _ in range(50):
                self.service._announce(self.sock)
            self.sock.sendto.side_effect = None
            self.service._announce(self.sock)
        self.assertEqual(self.log.warning.call_count, 2)


if __name__ == '__main__':
    unittest.main()
