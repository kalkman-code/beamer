
import unittest

from PySide6.QtWidgets import QApplication

from core import protocol
from core.tests.responder_harness import B, C, TOKENS, entry
from secure_settings import Status
from secure_settings_ui import SecureInputSettings

FIRST, SECOND = protocol.id_text(B), protocol.id_text(C)
STOPPED = "Secure input is stopped. Remove or approve a computer to update its permissions."
RUNNING = "Secure input is running."


class Backend:
    def __init__(self, value):
        self.value = value

    def status(self):
        return self.value


class LapsedPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def page(self, peers, **fields):
        values = dict(installed=True, running=True, approved=(FIRST,), addresses=("192.0.2.1",),
                      pairings=((FIRST, protocol.key_id(TOKENS[B]).hex()),))
        values.update(fields)
        panel = SecureInputSettings("settings.json", lambda: {"peers": peers}, backend=Backend(Status(**values)))
        self.addCleanup(panel.deleteLater)
        return panel, {ident: (row[1].text(), row[1].isEnabled()) for ident, row in panel.rows.items()}

    def peer(self, ident=B, **fields):
        return entry(ident, "Mac", **{"host": "192.0.2.1", "platform": "macos", "allow_drive": True, **fields})

    def test_a_current_approval_can_be_removed(self):
        panel, rows = self.page([self.peer()])
        self.assertEqual((panel.state.text(), rows), (RUNNING, {FIRST: ("Remove permission", True)}))

    def test_a_new_address_or_a_new_pairing_asks_for_approval_again(self):
        for change in ({"host": "192.0.2.9"}, {"token": TOKENS[C]}):
            with self.subTest(change):
                panel, rows = self.page([self.peer(**change)])
                self.assertEqual((panel.state.text(), rows), (STOPPED, {FIRST: ("Approve secure input…", True)}))

    def test_another_computer_that_still_works_keeps_it_running(self):
        panel, rows = self.page([self.peer(host="192.0.2.9"), self.peer(C, host="192.0.2.2")],
                                approved=(FIRST, SECOND), addresses=("192.0.2.1", "192.0.2.2"))
        self.assertEqual(panel.state.text(), RUNNING)
        self.assertEqual(rows, {FIRST: ("Approve secure input…", True), SECOND: ("Remove permission", True)})


if __name__ == "__main__":
    unittest.main()
