import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from core import protocol
import theme
from mobile_page import MobilePage

PHONE = protocol.id_text(bytes([40]) * 16)


class Fake:
    """Stands in for LinkResponder.reverse_offers and Sender.reverse_action."""

    def __init__(self):
        self.rows = []
        self.actions = []

    def offers(self):
        return list(self.rows)

    def act(self, peer, action):
        self.actions.append((protocol.id_text(peer), action))
        self.rows = [dict(self.rows[0], state="accepted" if action == "accept" else "stopped")]
        return True


class ReverseRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        self.fake = Fake()
        self.page = MobilePage(
            None, phone_zone_state=lambda: {"config": {"enabled": False, "screen_id": "primary",
                                                       "position": "right", "size": "standard"},
                                            "displays": [], "supported": True, "fallback": False},
            update_phone_zone=lambda **changes: None, has_paired=lambda: True,
            reverse_offers=self.fake.offers, reverse_action=self.fake.act)
        self.page.resize(1100, 760)
        self.page.show()
        self.app.processEvents()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def texts(self):
        return [label.text() for label in self.page.reverse_controls.findChildren(QLabel)]

    def buttons(self):
        return [button.text() for button in self.page.reverse_controls.findChildren(QPushButton)]

    def refresh(self):
        self.page._reverse_signature = None
        self.page._refresh_reverse_controls()
        self.app.processEvents()

    def test_row_is_hidden_unless_a_phone_offers(self):
        self.fake.rows = [dict(id=PHONE, name="Pixel 9", state="offered", reason="")]
        self.refresh()
        self.assertTrue(self.page.reverse_controls.isHidden())
        self.assertEqual(self.buttons(), [])
        self.fake.rows.clear()
        with patch("core.feature_flags.ANDROID_REVERSE_ENABLED", True):
            self.refresh()
            self.assertTrue(self.page.reverse_controls.isHidden())
            self.assertEqual(self.buttons(), [])

    @patch("core.feature_flags.ANDROID_REVERSE_ENABLED", True)
    def test_offer_shows_accept_then_accepted_shows_stop(self):
        self.fake.rows = [dict(id=PHONE, name="Pixel 9", state="offered", reason="")]
        self.refresh()
        self.assertFalse(self.page.reverse_controls.isHidden())
        self.assertIn("Pixel 9 offers control from this computer", self.texts())
        self.assertEqual(self.buttons(), ["Accept"])
        self.page.reverse_controls.findChildren(QPushButton)[0].click()
        self.assertEqual(self.fake.actions, [(PHONE, "accept")])
        self.assertIn("Pixel 9 is on the Crossing map", self.texts())
        self.assertEqual(self.buttons(), ["Stop"])
        self.page.reverse_controls.findChildren(QPushButton)[0].click()
        self.assertEqual(self.fake.actions[-1], (PHONE, "stop"))
        self.assertEqual(self.buttons(), [])
        self.assertIn("Control of Pixel 9 ended", self.texts())

    @patch("core.feature_flags.ANDROID_REVERSE_ENABLED", True)
    def test_active_session_offers_stop_only(self):
        self.fake.rows = [dict(id=PHONE, name="Pixel 9", state="active", reason="")]
        self.refresh()
        self.assertIn("Controlling Pixel 9", self.texts())
        self.assertEqual(self.buttons(), ["Stop"])


if __name__ == "__main__":
    unittest.main()
