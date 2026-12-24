import unittest
from unittest import mock

from core import portable_runtime, receiver


class PortInUse(unittest.TestCase):
    def test_each_computer_is_told_what_it_can_do(self):
        field = "Another app is using port 24820. In Computers, under Connection, choose More and change Local listening port."
        fixed = "Another app is using port 24820. Close that app. Beamer will try again."
        for platform, portable, expected in (("win32", False, field), ("linux", False, field),
                                             ("win32", True, fixed), ("darwin", False, fixed)):
            with self.subTest(platform=platform, portable=portable), \
                    mock.patch.object(receiver, "sys", mock.Mock(platform=platform)), \
                    mock.patch.object(portable_runtime, "enabled", return_value=portable):
                self.assertEqual(receiver.port_in_use(24820), expected)


if __name__ == "__main__":
    unittest.main()
