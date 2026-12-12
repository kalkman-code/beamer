import unittest
from unittest.mock import patch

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


if __name__ == '__main__':
    unittest.main()
