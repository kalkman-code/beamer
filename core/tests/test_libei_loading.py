"""Native-library loading diagnostics without a compositor or native input."""

import unittest
from unittest.mock import Mock, patch

from win_app import libei


class LibeiLoadingTests(unittest.TestCase):
    def setUp(self):
        self.cache = patch.object(libei, "_lib", None)
        self.cache.start()
        self.addCleanup(self.cache.stop)

    def test_missing_library_reports_the_attempted_soname_and_loader_error(self):
        error = OSError("libei.so.1: cannot open shared object file")
        with patch.object(libei.ctypes.util, "find_library", return_value=None), \
                patch.object(libei.ctypes, "CDLL", side_effect=error) as load:
            with self.assertRaises(RuntimeError) as failure:
                libei._load()
        load.assert_called_once_with("libei.so.1")
        self.assertIn("libei.so.1", str(failure.exception))
        self.assertIn(str(error), str(failure.exception))
        self.assertIs(failure.exception.__cause__, error)
        self.assertIsNone(libei._lib)

    def test_missing_dependency_is_not_reported_as_an_absent_libei(self):
        error = OSError("libdependency.so.0: cannot open shared object file")
        path = "/app/lib/libei.so.1"
        with patch.object(libei.ctypes.util, "find_library", return_value=path), \
                patch.object(libei.ctypes, "CDLL", side_effect=error):
            with self.assertRaises(RuntimeError) as failure:
                libei._load()
        message = str(failure.exception)
        self.assertIn(path, message)
        self.assertIn(str(error), message)
        self.assertNotIn("libei is not installed", message)

    def test_success_configures_the_library_and_reuses_the_cache(self):
        library = Mock()
        with patch.object(libei.ctypes.util, "find_library", return_value="libei.so.1") as find, \
                patch.object(libei.ctypes, "CDLL", return_value=library) as load:
            self.assertIs(libei._load(), library)
            self.assertIs(libei._load(), library)
        find.assert_called_once_with("ei")
        load.assert_called_once_with("libei.so.1")
        self.assertEqual(library.ei_new_sender.argtypes, [libei.ctypes.c_void_p])
        self.assertIsNone(library.ei_seat_bind_capabilities.restype)

    def test_libei_without_ei_disconnect_loads(self):
        # libei 1.2.1, Ubuntu 24.04 and Zorin 18: every bound symbol but ei_disconnect (since 1.4).
        library = Mock()
        del library.ei_disconnect
        with patch.object(libei.ctypes.util, "find_library", return_value="libei.so.1"), \
                patch.object(libei.ctypes, "CDLL", return_value=library):
            self.assertIs(libei._load(), library)
        self.assertEqual(library.ei_unref.argtypes, [libei.ctypes.c_void_p])

    def test_libei_with_ei_disconnect_configures_it(self):
        library = Mock()
        with patch.object(libei.ctypes.util, "find_library", return_value="libei.so.1"), \
                patch.object(libei.ctypes, "CDLL", return_value=library):
            libei._load()
        self.assertEqual(library.ei_disconnect.argtypes, [libei.ctypes.c_void_p])
        self.assertIsNone(library.ei_disconnect.restype)

    def test_failure_does_not_poison_a_later_load(self):
        library = Mock()
        with patch.object(libei.ctypes.util, "find_library", return_value=None), \
                patch.object(libei.ctypes, "CDLL", side_effect=[OSError("unavailable"), library]):
            with self.assertRaises(RuntimeError):
                libei._load()
            self.assertIs(libei._load(), library)


if __name__ == "__main__":
    unittest.main()
