import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

import machines_win
import peers_view
import secure_driver_ui as ui
from core import secure_driver as driver
from core.tests.responder_harness import B, entry


class Model:
    name = "Office <b>PC</b>"
    closed = False

    def __init__(self):
        self.shown = driver.Screen("First", "", ((driver.APPROVE, "Approve secure input"), (driver.LEAVE, "Close")))
        self.acted = []

    def screen(self):
        return self.shown

    def act(self, action, shown):
        self.acted.append((action, shown))
        self.closed = action == driver.LEAVE

    def close(self):
        self.closed = True


class DriverDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = Model()
        self.dialog = ui.SecureDriverDialog(self.model)
        self.addCleanup(self.dialog.close)

    def test_shows_the_digits_and_answers_with_the_screen_the_person_saw(self):
        self.assertFalse(self.dialog.digits.isVisibleTo(self.dialog))
        self.model.shown = driver.Screen("Compare", "403 1782", ((driver.MATCH, "Numbers match"), (driver.LEAVE, "Numbers differ")))
        self.dialog.refresh()
        self.assertEqual(self.dialog.digits.text(), "403 1782")
        self.assertTrue(self.dialog.digits.isVisibleTo(self.dialog))
        self.assertTrue(self.dialog.buttons[driver.LEAVE].isDefault())
        self.assertFalse(self.dialog.buttons[driver.MATCH].isDefault())
        self.dialog.buttons[driver.MATCH].click()
        self.assertEqual(self.model.acted, [(driver.MATCH, self.model.shown)])

    def test_closing_the_window_cancels(self):
        self.dialog.show()
        self.dialog.close()
        self.assertTrue(self.model.closed)
        self.assertFalse(self.dialog.timer.isActive() and self.dialog.isVisible())

    def test_names_are_plain_text(self):
        self.assertEqual(self.dialog.title.text(), "Office <b>PC</b>")
        self.assertEqual(self.dialog.title.textFormat().name, "PlainText")


class ComputerRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def module(self, opened):
        nothing = lambda *_: None
        return machines_win.MachinesModule(nothing, nothing, nothing, nothing, nothing, nothing,
                                           peer_kind="computer", on_secure_input=opened)

    def test_only_a_windows_pc_offers_secure_input(self):
        opened = Mock()
        for platform, offered in (("windows", True), ("macos", False), ("linux", False)):
            module = self.module(opened)
            peer = {**entry(B, "Office PC", platform=platform), "host": "192.0.2.4"}
            state = peers_view.PeerState("signal", "Connected", "")
            module.set_peers([(peer, "Office PC", state, "Windows")])
            row = module.rows[peer["token"]]
            self.assertIs(not row.secure_input.isHidden(), offered, platform)
            if offered:
                row.secure_input.click()
                opened.assert_called_once_with(peer["token"])
            module.deleteLater()


if __name__ == "__main__":
    unittest.main()
