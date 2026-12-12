"""The Mobile page's row for a phone that offers control (Accept / Stop and its status text)."""

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

import AppKit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

from core import feature_flags, pairing
import mobile_page

PHONE = "2829" * 8


class FakeServer:
    def __init__(self):
        self.rows = []

    def reverse_offers(self):
        return list(self.rows)


class FakeController:
    def __init__(self, server):
        self.server = server
        self.calls = []

    def accept_reverse(self, peer):
        self.calls.append(("accept", peer))
        self.server.rows = [dict(self.server.rows[0], state="accepted")]
        return True

    def stop_reverse(self, peer):
        self.calls.append(("stop", peer))
        self.server.rows = [dict(self.server.rows[0], state="stopped")]
        return True


def paired_settings():
    peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "android", 0,
                              pairing._b64(bytes([3]) * 32), "", 100)
    return {"peers": [peer]}


class ReverseRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        for name in ("PHONE_FEATURES", "ANDROID_REVERSE_ENABLED"):
            patcher = patch.object(feature_flags, name, True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = FakeServer()
        self.controller = FakeController(self.server)
        app = SimpleNamespace(settings_store=SimpleNamespace(current=lambda: paired_settings()),
                              windows_input=SimpleNamespace(server=self.server), controller=self.controller)
        self.page = mobile_page.MobilePage(app)

    @staticmethod
    def descendants(view):
        result = [view]
        for child in view.subviews():
            result.extend(ReverseRowTests.descendants(child))
        return result

    def texts(self):
        return [str(v.stringValue()) for v in self.descendants(self.page.reverse_controls)
                if isinstance(v, AppKit.NSTextField)]

    def buttons(self):
        return [v for v in self.descendants(self.page.reverse_controls) if isinstance(v, AppKit.NSButton)]

    def test_hidden_without_an_offer(self):
        self.page._refresh_reverse_controls()
        self.assertTrue(self.page.reverse_controls.isHidden())
        self.assertEqual(self.buttons(), [])

    def test_offer_accept_then_stop(self):
        self.server.rows = [dict(id=PHONE, name="Pixel 9", state="offered", reason="")]
        self.page._refresh_reverse_controls()
        self.assertFalse(self.page.reverse_controls.isHidden())
        self.assertIn("Pixel 9 offers control from this computer", self.texts())
        accept = [b for b in self.buttons() if b.identifier() == "mobile-reverse-accept"]
        self.assertEqual(len(accept), 1)
        accept[0].performClick_(None)
        self.assertEqual(self.controller.calls, [("accept", PHONE)])
        self.assertIn("Pixel 9 is on the Crossing map", self.texts())
        stop = [b for b in self.buttons() if b.identifier() == "mobile-reverse-stop"]
        self.assertEqual(len(stop), 1)
        stop[0].performClick_(None)
        self.assertEqual(self.controller.calls[-1], ("stop", PHONE))
        self.assertIn("Control of Pixel 9 ended", self.texts())


if __name__ == "__main__":
    unittest.main()
