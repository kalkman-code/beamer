"""Reject an unusable private display path before starting a native compositor."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import linux_native_checks


class NativeDisplayPathTests(unittest.TestCase):
    def test_overlong_socket_never_launches_a_compositor(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(linux_native_checks, "OwnedProcess") as process:
            process.side_effect = AssertionError("An invalid display must not launch")
            with self.assertRaisesRegex(RuntimeError, "socket.*limit"):
                linux_native_checks.desktop_check(
                    Path(directory), Path(directory),
                    {"XDG_RUNTIME_DIR": "/" + "x" * 107}, "python", "gnome", "single")
            process.assert_not_called()
