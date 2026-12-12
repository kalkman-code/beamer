"""Focused action and state coverage for nearby pairing's Windows Qt surface."""

import json
import os
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.append(str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from render_artefacts import head_sha, render_output

from core import feature_flags, pairing, peerlist

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSize, Qt
    from PySide6.QtGui import QImage, QResizeEvent
    from PySide6.QtWidgets import QApplication, QBoxLayout, QVBoxLayout, QWidget
    from PySide6.QtTest import QTest
    import kvm_bridge_win
    import machines_win
    import theme
    import widgets
    from core import alpha
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "needs PySide6")
class NearbyPairingUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_replacement_candidates_are_measurable_when_the_layout_change_is_announced(self):
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        sheet.setStyleSheet(theme.stylesheet())
        sheet.resize(320, 640)
        sheet.show()
        peer = {"id": "first", "name": "Studio PC on the upstairs landing", "platform": "windows",
                "address": "192.0.2.51"}
        sheet.set_nearby({"state": "choosing", "peers": [peer]})
        self.app.processEvents()
        measurements = []

        def fit_candidates(_reveal):
            widgets.fit_height_for_width(sheet)
            measurements.append([(button.isVisible(), button.height(), button.heightForWidth(button.width()))
                                 for button in sheet.nearby_group.buttons()])

        sheet.layout_changed.connect(fit_candidates)
        sheet.set_nearby({"state": "choosing", "peers": [peer, dict(peer, id="second", name="Second PC")]})
        self.assertEqual(len(measurements), 1)
        self.assertEqual(len(measurements[0]), 2)
        for visible, height, required in measurements[0]:
            self.assertTrue(visible, "The page must be able to measure replacement candidates before fitting")
            self.assertGreaterEqual(height, required)

    def test_manual_network_setup_is_marked_alpha_and_help_wraps(self):
        with mock.patch.object(alpha, "ACTIVE", True):
            sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        marks = [badge.surface for badge in sheet.findChildren(widgets.AlphaBadge)]
        self.assertIn("overview-network-pairing", marks)
        self.assertTrue(sheet.network_help.wordWrap())
        self.assertTrue(sheet.network_help.isHidden())
        sheet.network_help_button.click()
        self.assertFalse(sheet.network_help.isHidden())
        self.assertIn("static IP address does not cross NAT", sheet.network_help.text())

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_machine_actions_keep_typed_and_nearby_pairing(self):
        calls = []
        callbacks = [lambda *_args, action=action: calls.append(action)
                     for action in ("send", "allow", "in_use", "left_out", "remove", "typed")]
        module = machines_win.MachinesModule(
            *callbacks,
            on_pair_nearby=lambda: calls.append("nearby"),
        )

        self.assertEqual(module.pair_button.text(), 'Pair a computer')
        self.assertEqual(module.pair_nearby_button.text(), "Pair nearby")
        self.assertTrue(module.pair_phone_button.isHidden())
        self.assertEqual(module.pair_actions.itemAt(0).widget(), module.pair_button)
        self.assertEqual(module.pair_actions.itemAt(1).widget(), module.pair_nearby_button)
        self.assertEqual(module.pair_button.property("vernier"), "primary")
        self.assertNotEqual(module.pair_nearby_button.property("vernier"), "primary")
        module.ensurePolished()
        buttons = (module.pair_button, module.pair_nearby_button)
        margins = module.body.contentsMargins()
        fit_width = (sum(button.sizeHint().width() for button in buttons)
                     + module.pair_actions.spacing() + margins.left() + margins.right())
        for width, direction in ((fit_width - 1, QBoxLayout.Direction.TopToBottom),
                                 (fit_width, QBoxLayout.Direction.LeftToRight),
                                 (fit_width + 64, QBoxLayout.Direction.LeftToRight)):
            with self.subTest(width=width):
                previous = module.size()
                module.resize(width, 300)
                module.resizeEvent(QResizeEvent(QSize(width, 300), previous))
                module.body.setGeometry(module.rect())
                self.assertEqual(module.pair_actions.direction(), direction)
                for button in buttons:
                    self.assertFalse(button.isHidden())
                    self.assertTrue(button.isEnabled())
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                typed, nearby = (button.geometry() for button in buttons)
                if direction == QBoxLayout.Direction.TopToBottom:
                    self.assertLess(typed.bottom(), nearby.top())
                else:
                    self.assertLess(typed.right(), nearby.left())
        module.pair_button.click()
        module.pair_nearby_button.click()

        self.assertEqual(calls, ["typed", "nearby"])

    def test_pair_buttons_stay_side_by_side_at_default_and_minimum_window_widths_and_when_toggling_sheet(self):
        callbacks = [lambda *_args: None for _ in range(6)]
        module = machines_win.MachinesModule(*callbacks, on_pair_nearby=lambda: None)
        module.ensurePolished()
        for width in (900, 640, 320):
            with self.subTest(width=width):
                previous = module.size()
                module.resize(width, 300)
                module.resizeEvent(QResizeEvent(QSize(width, 300), previous))
                module.body.setGeometry(module.rect())
                module.body.activate()
                self.assertEqual(module.pair_actions.direction(), QBoxLayout.Direction.LeftToRight)
                typed = module.pair_button.geometry()
                nearby = module.pair_nearby_button.geometry()
                self.assertEqual(typed.y(), nearby.y())
                self.assertLess(typed.right(), nearby.left())
                module.set_pairing_open(True)
                module.body.activate()
                self.assertEqual(module.pair_actions.direction(), QBoxLayout.Direction.LeftToRight)
                self.assertEqual(module.pair_button.geometry().y(), module.pair_nearby_button.geometry().y())
                module.set_pairing_open(False)
                module.body.activate()
                self.assertEqual(module.pair_actions.direction(), QBoxLayout.Direction.LeftToRight)
                self.assertEqual(module.pair_button.geometry().y(), module.pair_nearby_button.geometry().y())

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", False)
    def test_phone_pairing_stays_hidden_while_nearby_pairing_remains_available(self):
        calls = []
        callbacks = [lambda *_args: None for _ in range(6)]
        module = machines_win.MachinesModule(
            *callbacks,
            on_pair_phone=lambda: calls.append("phone"),
            on_pair_nearby=lambda: calls.append("nearby"),
        )

        self.assertTrue(module.pair_phone_button.isHidden())
        self.assertFalse(module.pair_nearby_button.isHidden())
        module.pair_nearby_button.click()
        self.assertEqual(calls, ["nearby"])

    def test_nearby_status_copy_candidates_and_manual_confirmation(self):
        calls = []
        sheet = machines_win.PairingSheet(
            lambda: None, lambda: None, lambda *_: None, lambda *_: None,
            lambda peer: calls.append(("choose", peer)),
            lambda sas, attempt: calls.append(("confirm", sas, attempt)),
            lambda: calls.append(("cancel",)),
        )
        self.addCleanup(sheet.deleteLater)
        sheet.set_nearby({"state": "searching", "seconds_left": 60, "peers": [], "peer": None,
                          "sas": None, "attempt": "attempt-1"})
        self.assertEqual(sheet.nearby_note.text(), 'Press Pair nearby on the other\u00a0computer.')
        self.assertEqual(sheet.nearby_count.text(), "Expires in 60 s")
        self.assertTrue(sheet.nearby_confirm.isHidden())

        peer = {"id": "machine-id", "nearby": "window-a", "name": "Studio Mac", "platform": "macos",
                "address": "192.0.2.50"}
        shown = lambda text: f"Private {text.replace('192.0.2.50', '•••')}" if text else ""
        sheet.set_nearby({"state": "choosing", "seconds_left": 50, "peers": [peer], "peer": None,
                          "sas": None, "attempt": "attempt-1"}, shown)
        self.assertEqual(sheet.nearby_note.text(), 'Choose a computer to pair\u00a0nearby.')
        self.assertEqual(len(sheet.nearby_group.buttons()), 1)
        self.assertIn("Private Studio Mac", sheet.nearby_group.buttons()[0].text())
        self.assertIn("•••", sheet.nearby_group.buttons()[0].text())
        self.assertNotIn("192.0.2.50", sheet.nearby_group.buttons()[0].text())
        self.assertEqual(sheet.nearby_peer.text(), "")
        self.assertEqual(calls, [])
        sheet.nearby_group.buttons()[0].click()
        self.assertEqual(calls, [("choose", peer)])
        renewed = dict(peer, nearby="window-b")
        sheet.set_nearby({"state": "choosing", "seconds_left": 48, "peers": [renewed], "peer": None,
                          "sas": None, "attempt": "attempt-2"}, shown)
        self.assertEqual(sheet.nearby_group.buttons()[0].property("nearby_peer"), renewed)
        sheet.nearby_group.buttons()[0].click()
        self.assertEqual(calls[-1], ("choose", renewed))

        sheet.set_nearby({"state": "confirm", "seconds_left": 35, "peers": [], "peer": peer,
                          "sas": "0123456", "attempt": "attempt-1"}, shown)
        self.assertEqual(sheet.nearby_note.text(), 'Compare the digits on both computers. Choose Numbers match on each only if all digits match. Do not enter these digits in a code\u00a0field.')
        self.assertEqual(sheet.nearby_digits.text(), "012 3456")
        self.assertIsInstance(sheet.nearby_digits, machines_win.PairCodeLabel)
        self.assertEqual(sheet.nearby_confirm.text(), "Numbers match")
        self.assertEqual(sheet.nearby_cancel.text(), "Numbers differ")
        self.assertEqual(sheet.nearby_peer.text(), "Private Selected: Studio Mac\u00a0·\u00a0Mac")
        self.assertTrue(sheet.nearby_confirm.isEnabled())
        self.assertFalse(sheet.nearby_confirm.isDefault())
        self.assertFalse(sheet.nearby_confirm.autoDefault())
        sheet.nearby_confirm.click()
        self.assertEqual(calls[-1], ("confirm", "0123456", "attempt-1"))

        sheet.set_nearby({"state": "waiting", "seconds_left": 17, "peers": [], "peer": peer,
                          "sas": "0123456", "attempt": "attempt-1"}, shown)
        self.assertEqual(sheet.nearby_note.text(), 'Waiting for confirmation on the other\u00a0computer.')
        self.assertEqual(sheet.nearby_digits.text(), "012 3456")
        self.assertFalse(sheet.nearby_digits.isHidden())
        self.assertTrue(sheet.nearby_confirm.isHidden())
        self.assertEqual(sheet.nearby_peer.text(), "Private Selected: Studio Mac\u00a0·\u00a0Mac")
        self.assertEqual(sheet.nearby_count.text(), "Expires in 17 s")

    def test_selected_platform_marker_stays_on_the_name_line_at_minimum_and_large_sizes(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        layout.addWidget(sheet)
        self.addCleanup(window.close)
        self.addCleanup(sheet.deleteLater)
        peer = {"id": "fixture", "name": "Computer 1", "platform": "macos", "address": "192.0.2.42"}
        shown = lambda text: text.replace("192.0.2.42", "•••") if text else ""
        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                window.show()
                sheet.set_nearby({"state": "exchanging", "peer": peer, "peers": [peer]})
                self.app.processEvents()
                label = sheet.nearby_peer
                self.assertIn("Computer 1\u00a0·\u00a0Mac", label.text())
                self.assertLessEqual(label.fontMetrics().boundingRect(label.text()).height(),
                                     label.fontMetrics().height() + 2)
                image = label.grab().toImage()
                background = image.pixelColor(2, 2)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if sum(abs(a - b) for a, b in zip(
                              (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                              (background.red(), background.green(), background.blue()))) > 80)
                self.assertGreater(ink, 20, "the selected name and platform marker must paint together")

        sheet.set_nearby({"state": "exchanging", "seconds_left": 42, "peers": [], "peer": peer,
                          "sas": None, "attempt": "attempt-1"}, shown)
        self.assertEqual(sheet.nearby_note.text(), 'Connecting to the selected\u00a0computer…')
        sheet.set_nearby({"state": "paired", "seconds_left": 0, "peers": [], "peer": peer,
                          "sas": None, "attempt": "attempt-1"}, shown)
        self.assertEqual(sheet.nearby_note.text(), "Nearby pairing\u00a0complete.")

    def test_pairing_error_and_fields_show_recovery_and_persistent_labels(self):
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        self.assertEqual(sheet.network_help_button.text(), "Network setup help")
        self.assertEqual(sheet.address.accessibleName(), "Address of the other computer")
        self.assertIn("Use this if the other computer is missing", sheet.network_help_hint.text())
        sheet.set_nearby({"state": "not_saved"})
        self.assertIn("Choose Back", sheet.nearby_note.text())
        self.assertFalse(sheet.back_button.isHidden())
        self.assertTrue(sheet.nearby_back_button.isHidden())

    def test_manual_address_error_points_to_the_address_form_and_renders_there(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        layout.addWidget(sheet)
        self.addCleanup(window.close)
        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                sheet.select_step("address")
                sheet.address.setText("192.0.2.70")
                message = peerlist.pairing_error_text(pairing.PairingError("no_answer"), "192.0.2.70")
                sheet.say_pair(message, "note-fault")
                window.show()
                self.app.processEvents()
                self.assertIn("Check the address", sheet.pair_note.text())
                self.assertNotIn("Choose Back", sheet.pair_note.text())
                self.assertEqual(sheet.address.text(), "192.0.2.70")
                image = sheet.pair_note.grab().toImage()
                background = image.pixelColor(2, 2)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if sum(abs(a - b) for a, b in zip(
                              (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                              (background.red(), background.green(), background.blue()))) > 80)
                self.assertGreater(ink, 10, "the manual recovery copy must paint in the visible address view")

    def test_hidden_addresses_remove_real_identity_and_duplicate_computer_name_from_rendered_rows(self):
        hostname = socket.gethostname()
        address = pairing.pairing_address() or pairing._local_ipv4_addresses()[0]
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None,
                                          hide_addresses=lambda: True)
        self.addCleanup(sheet.deleteLater)
        peer = {"id": "local", "name": hostname, "platform": "windows", "address": address}
        duplicate = {"id": "duplicate", "name": "Computer 2", "platform": "macos",
                    "address": "192.0.2.77"}
        sheet.set_nearby({"state": "choosing", "peers": [peer, duplicate]})
        sheet.show()
        self.app.processEvents()
        buttons = sheet.nearby_group.buttons()
        text = " ".join(value for button in buttons
                        for value in (button.text(), button.accessibleName()))
        self.assertIn("Nearby device 1", text)
        self.assertIn("Nearby device 2", text)
        self.assertNotIn("Computer 2", text)
        self.assertNotIn(hostname, text)
        self.assertNotIn(address, text)
        for button in buttons:
            image = button.grab().toImage()
            background = image.pixelColor(2, 2)
            ink = sum(1 for y in range(image.height()) for x in range(image.width())
                      if sum(abs(a - b) for a, b in zip(
                          (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                          (background.red(), background.green(), background.blue()))) > 80)
            self.assertGreater(ink, 10, "privacy-safe nearby labels must be visible in rendered pixels")

    def test_duplicate_long_candidate_rows_fit_and_paint_at_minimum_and_large_sizes(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        layout.addWidget(sheet)
        window.resize(1227, 1333)
        window.show()
        self.addCleanup(window.close)
        self.addCleanup(sheet.deleteLater)
        peer = {"id": "long", "name": "pairing-fixture-with-a-long-descriptive-workstation-name.example",
                "platform": "windows", "address": "192.0.2.42"}
        duplicate = dict(peer, id="long-second", address="192.0.2.43")
        scenes = []
        for width, height in ((1227, 1333), (982, 866)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                sheet.set_nearby({"state": "choosing", "peers": [peer, duplicate]})
                self.app.processEvents()
                buttons = sheet.nearby_group.buttons()
                self.assertEqual(len(buttons), 2)
                for index, button in enumerate(buttons):
                    self.assertGreater(button.width(), 360, "candidate rows must use the available card width")
                    self.assertIn("\u2011", button.text())
                    self.assertNotIn("-", button.text(), "hostnames must not split at their hyphens")
                    self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
                    row = button.rect()
                    row.moveTopLeft(button.mapTo(sheet, QPoint()))
                    self.assertGreaterEqual(row.x(), 0)
                    self.assertLessEqual(row.right(), sheet.width())
                    text = button.fontMetrics().boundingRect(
                        button.contentsRect(), int(Qt.TextFlag.TextWordWrap), button.text())
                    text_x = row.x() + button.contentsRect().x() + text.x()
                    text_y = row.y() + button.contentsRect().y() + text.y()
                    image = button.grab().toImage()
                    background = image.pixelColor(2, 2)
                    lower_ink = sum(
                        1 for y in range(image.height() // 2, max(image.height() // 2, image.height() - 5))
                        for x in range(5, max(5, image.width() - 5))
                        if sum(abs(a - b) for a, b in zip(
                            (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                            (background.red(), background.green(), background.blue()))) > 80
                    )
                    self.assertGreater(lower_ink, 0, "The wrapped row's lower text must be visible in rendered pixels")
                    scenes.append({"id": f"candidate-row-{width}-{index}", "containers": [{
                        "id": "candidate-row", "rect": [row.x(), row.y(), row.width(), row.height()],
                        "minInset": 0, "texts": [{"id": "candidate-label",
                            "rect": [text_x, text_y, text.width(), text.height()], "group": "candidate-label"}],
                    }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "nearby-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2), encoding="utf-8")

    def test_typed_code_without_a_selected_machine_explains_disabled_pair_action(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        layout.addWidget(sheet)
        window.resize(1227, 1333)
        window.show()
        self.addCleanup(window.close)
        sheet.select_step("code")
        sheet.code.setFocus()
        QTest.keyClicks(sheet.code, "987654")
        self.assertFalse(sheet.pair_button.isEnabled())
        self.assertFalse(sheet.pair_prompt.isHidden())
        self.assertIn("Choose a computer", sheet.pair_prompt.text())
        self.assertIn("IP\u00a0address first", sheet.pair_prompt.text())
        self.assertNotIn("enter its address", sheet.pair_prompt.text().lower())
        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                self.app.processEvents()
                image = sheet.pair_prompt.grab().toImage()
                background = image.pixelColor(2, 2)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if sum(abs(a - b) for a, b in zip(
                              (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                              (background.red(), background.green(), background.blue()))) > 80)
                self.assertGreater(ink, 10, "the visible recovery hint must paint without an address field")

    def test_code_entry_hidden_and_disabled_during_every_active_nearby_state(self):
        calls = []
        sheet = machines_win.PairingSheet(
            lambda: None, lambda: None, lambda *args: calls.append(args), lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        sheet.address.setText("192.0.2.50")
        for state in ("searching", "choosing", "exchanging", "confirm", "waiting"):
            with self.subTest(state=state):
                sheet.set_nearby({"state": state})
                self.assertTrue(sheet.code_entry_box.isHidden())
                self.assertTrue(sheet.code_host_box.isHidden())
                sheet.code.setText("123456")
                sheet._typed_code("123456")
                sheet._pair()
                self.assertFalse(sheet.pair_button.isEnabled())
                self.assertEqual(calls, [])
        for state in ("expired", "refused", "not_saved", "paired"):
            with self.subTest(state=state):
                sheet.set_nearby({"state": state})
                self.assertEqual(sheet.step, "nearby")
                self.assertTrue(sheet.code_entry_box.isHidden())
                self.assertTrue(sheet.code_host_box.isHidden())
        sheet.set_nearby({"state": "inactive"})
        sheet.select_step("address")
        sheet.address.setText("192.0.2.50")
        sheet._typed_address("192.0.2.50")
        self.assertFalse(sheet.code_entry_box.isHidden())
        self.assertTrue(sheet.code_host_box.isHidden())
        self.assertTrue(sheet.pair_button.isEnabled())
        sheet._pair()
        self.assertEqual(calls, [(None, "192.0.2.50", "123456")])

    def test_first_step_offers_methods_without_ip_fields_and_ip_page_reveals_them(self):
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        sheet.resize(520, 640)
        sheet.show()
        self.app.processEvents()
        self.assertEqual(sheet.step, "choose")
        self.assertFalse(sheet.choose_box.isHidden())
        self.assertFalse(sheet.back_button.isHidden())
        self.assertTrue(sheet.code_host_box.isHidden())
        self.assertTrue(sheet.code_entry_box.isHidden())
        self.assertTrue(sheet.address_box.isHidden())
        self.assertFalse(sheet.address.isVisibleTo(sheet))
        self.assertLessEqual(sheet.sizeHint().height(), 640)

        sheet.code_method_button.click()
        self.assertEqual(sheet.step, "code")
        self.assertTrue(sheet.choose_box.isHidden())
        self.assertFalse(sheet.back_button.isHidden())
        self.assertFalse(sheet.code_host_box.isHidden())
        self.assertFalse(sheet.code_entry_box.isHidden())
        self.assertFalse(sheet.network_box.isHidden())
        self.assertTrue(sheet.address_box.isHidden())
        self.assertFalse(sheet.address.isVisibleTo(sheet))
        self.assertLessEqual(sheet.sizeHint().height(), 640)

        sheet.back_button.click()
        self.assertEqual(sheet.step, "choose")
        self.assertFalse(sheet.choose_box.isHidden())
        self.assertFalse(sheet.back_button.isHidden())
        self.assertFalse(sheet.address.isVisibleTo(sheet))

        sheet.address_method_button.click()
        self.assertEqual(sheet.step, "address")
        self.assertTrue(sheet.choose_box.isHidden())
        self.assertFalse(sheet.back_button.isHidden())
        self.assertTrue(sheet.code_host_box.isHidden())
        self.assertFalse(sheet.code_entry_box.isHidden())
        self.assertTrue(sheet.network_box.isHidden())
        self.assertFalse(sheet.address_box.isHidden())
        self.assertTrue(sheet.address.isVisibleTo(sheet))
        self.assertLessEqual(sheet.sizeHint().height(), 640)

        sheet.back_button.click()
        self.assertEqual(sheet.step, "choose")
        self.assertFalse(sheet.address.isVisibleTo(sheet))

    def test_pasted_comparison_digits_do_not_become_a_six_digit_code(self):
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        sheet.address.setText("192.0.2.50")
        for text in ("0123456", "01 23 456"):
            sheet.code.setText(text)
            sheet._typed_code(text)
            self.assertEqual(sheet.code.text(), "")
            self.assertFalse(sheet.pair_button.isEnabled())
        sheet.code.setText("123 456")
        sheet._typed_code("123 456")
        self.assertEqual(sheet.code.text(), "123456")
        self.assertTrue(sheet.pair_button.isEnabled())

    def test_numbers_differ_cancels_without_approving(self):
        calls = []
        sheet = machines_win.PairingSheet(
            lambda: None, lambda: None, lambda *_: None, lambda *_: None,
            on_confirm_nearby=lambda *_: calls.append("approved"),
            on_cancel_nearby=lambda: calls.append("cancelled"))
        self.addCleanup(sheet.deleteLater)
        sheet.set_nearby({"state": "confirm", "sas": "0123456", "attempt": "attempt"})
        sheet.nearby_cancel.click()
        self.assertEqual(calls, ["cancelled"])
        sheet.set_nearby({"state": "confirm", "sas": "012345", "attempt": "attempt"})
        self.assertFalse(sheet.nearby_confirm.isEnabled())
        sheet._confirm_nearby()
        self.assertEqual(calls, ["cancelled"])

    def test_waiting_terminal_copy_and_cancel_action(self):
        sheet = machines_win.PairingSheet(
            lambda: None, lambda: None, lambda *_: None, lambda *_: None,
            on_cancel_nearby=lambda: setattr(self, "cancelled", True),
        )
        self.addCleanup(sheet.deleteLater)
        cases = {
            "waiting": "Waiting for confirmation on the other\u00a0computer.",
            "expired": "Nearby pairing expired. Choose Back to select another\u00a0method.",
            "refused": "Nearby pairing was refused. Choose Back to select another\u00a0method.",
            "not_saved": "The paired computer could not be saved. Choose Back to try\u00a0again.",
        }
        for state, text in cases.items():
            with self.subTest(state=state):
                sheet.set_nearby({"state": state, "seconds_left": 0, "peers": [], "peer": None,
                                  "sas": None, "attempt": "attempt-1"})
                self.assertEqual(sheet.nearby_note.text(), text)
        self.assertTrue(sheet.nearby_cancel.isHidden())
        sheet.back_button.click()
        self.assertTrue(self.cancelled)

    def test_p25_computer_page_module_does_not_render_a_second_computers_heading(self):
        module = machines_win.MachinesModule(*([lambda *_: None] * 6), peer_kind="computer")
        self.addCleanup(module.deleteLater)
        scenes = []
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                module.resize(width, height)
                module.show()
                self.app.processEvents()
                before = module.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                title_text = module.eyebrow.text()
                module.eyebrow.setText("")
                self.app.processEvents()
                after = module.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                module.eyebrow.setText(title_text)
                self.app.processEvents()
                changed = sum(1 for y in range(before.height()) for x in range(before.width())
                              if before.pixelColor(x, y) != after.pixelColor(x, y))
                self.assertEqual(changed, 0, "the rendered module must not repeat the page's Computers title")
                pair_image = module.pair_button.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                pair_ink = sum(1 for y in range(pair_image.height()) for x in range(pair_image.width())
                               if pair_image.pixelColor(x, y).alpha() and pair_image.pixelColor(x, y).lightness() < 230)
                self.assertGreater(pair_ink, 10, "pairing remains available after removing the duplicate heading")
                scenes.append({"id": f"computers-module-{width}x{height}", "containers": [{
                    "id": "module", "rect": [0, 0, width, height], "minInset": 0,
                    "texts": [{"id": "pair-action", "rect": [module.pair_button.x(), module.pair_button.y(),
                               module.pair_button.width(), module.pair_button.height()]}],
                }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p25-computers-heading-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")

    def test_p8_nearby_terminal_copy_keeps_its_last_pair_together_in_the_render(self):
        self.sheet = machines_win.PairingSheet(lambda: None, lambda: None,
                                               lambda *_: None, lambda *_: None)
        self.addCleanup(self.sheet.deleteLater)
        self.sheet.setStyleSheet(theme.stylesheet())
        scenes = []
        for state in ("refused", "expired", "not_saved"):
            for width, height in ((self.sheet.minimumSizeHint().width(), self.sheet.minimumSizeHint().height()),
                                  (1227, 1333)):
                with self.subTest(state=state, width=width, height=height):
                    self.sheet.resize(width, height)
                    self.sheet.select_step("nearby")
                    self.sheet.set_nearby({"state": state, "seconds_left": 0, "peers": [],
                                           "peer": None})
                    self.app.processEvents()
                    label = self.sheet.nearby_note
                    image = label.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                    ink = sum(1 for y in range(image.height()) for x in range(image.width())
                              if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 240)
                    self.assertGreater(ink, 10, "the terminal nearby guidance must paint")
                    self.assertIn("\u00a0", label.text(),
                                  "the last two words must stay together at both rendered sizes")
                    rect = label.geometry()
                    scenes.append({"id": f"{state}-{width}x{height}", "containers": [{
                        "id": "nearby-status", "rect": [0, 0, width, height], "minInset": 0,
                        "texts": [{"id": "status-copy", "rect": [rect.x(), rect.y(), rect.width(), rect.height()]}],
                    }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p8-nearby-copy-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")

    def test_terminal_nearby_back_action_paints_inside_the_visible_status_panel(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        layout.addWidget(sheet)
        self.addCleanup(window.close)
        self.addCleanup(sheet.deleteLater)
        window.show()

        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                sheet.set_nearby({"state": "refused"})
                self.app.processEvents()
                button = sheet.back_button
                origin = button.mapTo(sheet, QPoint(0, 0))
                self.assertGreaterEqual(origin.x(), 0)
                self.assertGreaterEqual(origin.y(), 0)
                self.assertLessEqual(origin.x() + button.width(), sheet.width())
                self.assertLessEqual(origin.y() + button.height(), sheet.height())
                image = button.grab().toImage()
                colours = {image.pixelColor(x, y).rgba() for x in range(image.width())
                           for y in range(image.height())}
                self.assertGreater(len(colours), 2,
                                   "the terminal nearby recovery action must paint inside the visible panel")

    def test_nearby_candidates_removal_and_sheet_destruction_clears_deferred_deletes(self):
        sheet = machines_win.PairingSheet(
            lambda: None, lambda: None, lambda *_: None, lambda *_: None,
            lambda *_: None, lambda *_: None, lambda: None,
        )
        peer = {"id": "peer-1", "nearby": "win-1", "name": "Desk PC", "platform": "windows",
                "address": "192.0.2.20"}
        sheet.set_nearby({"state": "choosing", "seconds_left": 50, "peers": [peer], "peer": None,
                          "sas": None, "attempt": "attempt-1"})
        self.assertEqual(len(sheet.nearby_group.buttons()), 1)
        # Transitioning away from choosing removes candidate buttons via deleteLater.
        sheet.set_nearby({"state": "confirm", "seconds_left": 30, "peers": [], "peer": peer,
                          "sas": "1234567", "attempt": "attempt-1"})
        self.assertEqual(len(sheet.nearby_group.buttons()), 0)
        # Destroy the sheet while candidate buttons have pending deferred deletes.
        # Buttons must have been unparented so sheet's destruction doesn't double-free them
        # when deferred delete events are delivered.
        sheet.setParent(None)
        sheet.deleteLater()
        del sheet
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_nearby_confirm_layout_gaps_equal_buttons_and_wrapped_note(self):
        sheet = machines_win.PairingSheet(lambda: None, lambda: None, lambda *_: None, lambda *_: None)
        self.addCleanup(sheet.deleteLater)
        sheet.setStyleSheet(theme.stylesheet())
        min_width, min_height = theme.tokens.MIN_WINDOW["windows"]
        column_width = round(kvm_bridge_win.page_column_width(
            min_width - theme.SIDEBAR_WIDTH - 16, grouped=True))
        sheet.resize(column_width, min_height)
        sheet.show()
        peer = {"id": "machine-id", "nearby": "window-a", "name": "Studio Mac", "platform": "macos",
                "address": "192.0.2.50"}
        sheet.select_step("nearby")
        sheet.set_nearby({"state": "confirm", "seconds_left": 35, "peers": [], "peer": peer,
                          "sas": "6435830", "attempt": "attempt-1"})
        self.app.processEvents()
        widgets.fit_height_for_width(sheet)
        self.app.processEvents()

        digits = sheet.nearby_digits
        self.assertEqual(len(digits.digit_cells()), len("6435830"))
        self.assertEqual(digits._digit_positions()[-1], len(digits.text()) - 1)
        self.assertEqual(digits.height(), digits._cell_size().height())
        self.assertGreaterEqual(digits.height(), digits.sizeHint().height())

        digits_rect = QRect(digits.mapTo(sheet, QPoint()), digits.size())
        confirm_rect = QRect(sheet.nearby_confirm.mapTo(sheet, QPoint()), sheet.nearby_confirm.size())
        cancel_rect = QRect(sheet.nearby_cancel.mapTo(sheet, QPoint()), sheet.nearby_cancel.size())
        self.assertFalse(digits_rect.intersects(confirm_rect))
        self.assertFalse(digits_rect.intersects(cancel_rect))
        gap = confirm_rect.top() - (digits_rect.bottom() + 1)
        self.assertGreaterEqual(gap, round(theme.tokens.PAGE_SECTION_GAP))

        self.assertEqual(sheet.nearby_confirm.property("vernier"), "primary")
        self.assertNotEqual(sheet.nearby_cancel.property("vernier"), "small")
        self.assertEqual(sheet.nearby_confirm.width(), sheet.nearby_cancel.width())
        self.assertEqual(sheet.nearby_confirm.height(), sheet.nearby_cancel.height())
        self.assertEqual(confirm_rect.top(), cancel_rect.top())

        note = sheet.nearby_note
        self.assertTrue(note.wordWrap())
        self.assertLessEqual(note.width(), sheet.nearby_box.contentsRect().width())
        note_rect = QRect(note.mapTo(sheet, QPoint()), note.size())
        self.assertLessEqual(note_rect.right(), sheet.contentsRect().right())
        content_width = note.contentsRect().width()
        bounds = note.fontMetrics().boundingRect(
            QRect(0, 0, content_width, 10000), int(Qt.TextFlag.TextWordWrap), note.text())
        self.assertLessEqual(bounds.width(), content_width)
        self.assertGreater(bounds.height(), note.fontMetrics().height())
        self.assertGreaterEqual(note.contentsRect().height(), bounds.height())

    def test_new_window_repair_and_window_close_cancel_nearby(self):
        calls = []
        service = SimpleNamespace(cancel_nearby=lambda: calls.append("cancel"),
                                  cancel_pairing=lambda: calls.append("cancel-code"), machines=lambda: [])
        address = SimpleNamespace(setText=lambda value: calls.append(("address", value)))
        sheet = SimpleNamespace(address=address, setVisible=lambda value: calls.append(("visible", value)))
        machines = SimpleNamespace(set_pairing_open=lambda value: calls.append(("open", value)))
        app = SimpleNamespace(
            _peer_entries=[{"token": "known", "host": "192.0.2.22"}],
            pairing=service,
            _pairing_open=False,
            _select_page=lambda page: calls.append(("page", page)),
            _hide_addresses=lambda: False,
            sheet=sheet,
            machines=machines,
            _refresh_pairing=lambda: calls.append("refresh"),
            _cancel_nearby=lambda: (service.cancel_nearby(), calls.append("refresh")),
            _mount_pairing_sheet=lambda owner: calls.append(("mount", owner)),
            _closing=False,
            _reveal_pairing_sheet=lambda: None,
            tray=SimpleNamespace(isVisible=lambda: False),
            quit=lambda: (service.cancel_nearby(), calls.append("cancel"), calls.append("quit")),
        )
        for name in ("_cancel_code", "_close_phone_pairing", "_open_pairing_sheet"):
            setattr(app, name, getattr(kvm_bridge_win.WindowsApplication, name).__get__(app))
        kvm_bridge_win.WindowsApplication._re_pair(app, "known")
        self.assertIn("cancel", calls)
        self.assertLess(calls.index("cancel"), calls.index("cancel-code"))
        self.assertLess(calls.index("cancel-code"), calls.index(("mount", "computer")))
        self.assertTrue(app._pairing_open)
        self.assertEqual(app._pairing_owner, "computer")
        self.assertIn(("address", "192.0.2.22"), calls)

        calls.clear()
        event = SimpleNamespace(accept=lambda: calls.append("accept"), ignore=lambda: calls.append("ignore"))
        kvm_bridge_win.WindowsApplication.closeEvent(app, event)
        self.assertIn("cancel", calls)
        self.assertIn("quit", calls)
        self.assertIn("accept", calls)


if __name__ == "__main__":
    unittest.main()
