"""1.6.0 review: wire compatibility with 1.5.21 peers (core/protocol.py)."""
import importlib.util
import os
import subprocess
import tempfile
import unittest

from core import protocol

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MID = bytes(range(1, 17))


def _old_protocol():
    source = subprocess.run(["git", "show", "v1.5.21:core/protocol.py"], cwd=ROOT,
                            capture_output=True, check=True).stdout
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "old_protocol.py")
    with open(path, "wb") as handle:
        handle.write(source)
    spec = importlib.util.spec_from_file_location("old_protocol", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OldPeerHandshake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.old = _old_protocol()
        except (OSError, subprocess.CalledProcessError):
            raise unittest.SkipTest("v1.5.21 tag not available")

    def test_old_hello_and_welcome_read(self):
        for build, read in ((lambda: self.old.hello_v6(MID, "Desk", "macos", "1.5.21", ["a"], 5000), protocol.read_hello),
                            (lambda: self.old.welcome_v6(MID, "Desk", "macos", "1.5.21", ["a"], True), protocol.read_welcome)):
            fields = read(protocol.parse_message(self.old.dumps_message(build())))
            self.assertEqual(fields["caps"], ["a"])
            self.assertFalse(fields["caps_extended"])

    def test_new_hello_read_by_old_peer(self):
        hello = protocol.hello_v6(MID, "Desk", "macos", "1.6", ["c%d" % i for i in range(40)], 5000)
        fields = self.old.read_hello(self.old.parse_message(protocol.dumps_message(hello)))
        self.assertEqual(len(fields["caps"]), 16)

    def test_old_peer_name_with_control_character_is_not_refused(self):
        # 1.5.21 sends the hostname unfiltered (PAIRING.md: any valid Unicode, 1 to 48 code points),
        # so a trailing newline or tab must not make 1.6 refuse the whole link.
        for name in ("Desk\n", "Lab\tPC", "A‮B"):
            hello = self.old.hello_v6(MID, name, "macos", "1.5.21", ["a"], 5000)
            fields = protocol.read_hello(protocol.parse_message(self.old.dumps_message(hello)))
            self.assertTrue(protocol.showable(fields["name"]))
            self.assertTrue(fields["name"])


if __name__ == "__main__":
    unittest.main()
