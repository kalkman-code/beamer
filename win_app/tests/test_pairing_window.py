"""Overview's machines and the pairing sheet in the real window, built offscreen as
the README's screenshots build it, which starts no receiver, hooks or announcer."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import feature_flags, pairing, peerlist, protocol, ways
from core.tests import responder_harness as harness
from core.tests.phone_features import phone_features
import qr_code
import machines_win

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, QRectF, Qt
    from PySide6.QtGui import QFontMetricsF
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea

    import app_config
    import kvm_bridge_win
    import theme
except ImportError:  # PySide6 is only in the Windows venv
    kvm_bridge_win = None

TOKEN_A = protocol.id_text(bytes(range(32)))
TOKEN_B = protocol.id_text(bytes(range(1, 33)))
ID_A = b"\x0a" * 15 + b"\x01"
ID_B = b"\x0b" * 15 + b"\x02"


def peer(identity, name, token, host, platform="macos", paired_at=1_780_000_000, in_use=True):
    entry = pairing.peer_entry(identity, name, platform, 24820, token, host, paired_at)
    entry["in_use"] = in_use
    return entry


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class IdentityCapabilitiesTest(unittest.TestCase):
    def identity(self, platform, wayland):
        window = SimpleNamespace(_config=kvm_bridge_win.default_config(), _settings_port=24830)
        with mock.patch.object(kvm_bridge_win, "OWN_PLATFORM", platform), \
                mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", wayland):
            return kvm_bridge_win.WindowsApplication._identity(window)

    def test_wayland_does_not_offer_text_that_its_layout_cannot_type(self):
        caps = self.identity("linux", True)["caps"]
        self.assertNotIn("text", caps)
        self.assertIn("clipboard", caps)
        self.assertIn("media_keys", caps)

    def test_windows_and_x11_keep_unicode_text_support(self):
        for platform in ("windows", "linux"):
            with self.subTest(platform=platform):
                self.assertIn("text", self.identity(platform, False)["caps"])


class _WindowTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        self.enterContext(mock.patch.object(kvm_bridge_win.desktop_win, "CAN_HIDE_POINTER", False, create=True))
        if sys.platform == "win32":
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())))
        theme.init_fonts()
        self.windows = []
        # These tests choose appearance directly; native scheme callbacks otherwise retain windows.
        watcher = mock.patch.object(theme, "watch_system")
        watcher.start()
        self.addCleanup(watcher.stop)
        self.addCleanup(self.dispose_windows)

    def new_window(self):
        window = kvm_bridge_win.WindowsApplication(self.path)
        self.windows.append(window)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.show()
        self.app.processEvents()
        return window

    def dispose_windows(self):
        for window in self.windows:
            window._apply_serial += 1
            window._closing = True
            window.refresh_timer.stop()
            window.full_screen_timer.stop()
            window.update_checker.stop()
            if window.pairing is not None:
                window.pairing.stop()
            window.server.stop()
            window.sender.stop()
            window.hooks.stop()
            window.tray.hide()
            window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.windows.clear()


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class MachinesWindowTest(_WindowTest):
    def test_narrow_peer_metrics_keep_labels_with_their_values_in_rendered_pixels(self):
        text = machines_win.response_metrics_text(4, 5, 1)
        self.assertIn("Other computer:\u00a05 ms", text)
        self.assertIn("Variation:\u00a01 ms", text)
        label = machines_win.widgets.label(text, "note", wrap=True)
        label.resize(250, 72)
        label.show()
        self.app.processEvents()
        image = label.grab().toImage()
        background = image.pixelColor(2, 2)
        ink_rows = [y for y in range(image.height())
                    if any(sum(abs(a - b) for a, b in zip(
                        (image.pixelColor(x, y).red(), image.pixelColor(x, y).green(), image.pixelColor(x, y).blue()),
                        (background.red(), background.green(), background.blue()))) > 80
                       for x in range(image.width()))]
        self.assertGreater(len(ink_rows), 12, "peer metrics must paint inside the narrow rendered label")
        self.assertLess(max(ink_rows), image.height() - 2, "peer metrics must not clip at the card edge")

    def test_response_metrics_hide_unavailable_values_in_rendered_text(self):
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QLabel

        self.assertEqual(machines_win.response_metrics_text(None, None, None), "")
        shown = machines_win.response_metrics_text(4, None, 1)
        self.assertEqual(shown, "Here:\u00a04 ms\u00a0·\u00a0Variation:\u00a01 ms")
        for width in (536, 775):
            with self.subTest(width=width):
                label = QLabel(shown)
                label.resize(width, 36)
                image = QImage(label.size(), QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(Qt.GlobalColor.transparent)
                label.render(image)
                ink_rows = [y for y in range(image.height())
                            if any(image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 180
                                   for x in range(image.width()))]
                self.assertTrue(ink_rows)

    def test_phone_gate_hides_mobile_and_ignores_saved_phone_without_changing_it(self):
        self.enterContext(phone_features(False))
        phone = peer(ID_B, "Pocket", TOKEN_B, "", platform="ios")
        phone.update(port=0, send=False, future_phone_setting={"kept": True})
        self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), phone, mobile_ever_paired=True)
        self.assertNotIn("mobile", self.window._page_indexes)
        self.assertFalse(hasattr(self.window, "mobile_page"))
        self.assertIsNone(self.window.phone_zone)
        self.assertEqual(len(self.window.book.peers()), 1)
        self.assertFalse(self.window._mobile_unlocked())
        self.window._pair_mobile()
        self.assertFalse(self.window._pairing_open)
        self.assertTrue(self.window.files_page.mobile_link.isHidden())
        self.assertTrue(self.window.files_page.mobile_note.isHidden())
        self.assertNotIn("phone", self.window.files_page.send_note.text().lower())
        self.window._persist()
        self.assertEqual(next(item for item in self.settings()["peers"] if item["id"] == phone["id"]), phone)

    def setUp(self):
        super().setUp()
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "settings.json"
        self.window = None

    def open(self, *entries, **top):
        settings = app_config.load_settings(self.path)
        settings["peers"] = list(entries)
        settings["port"] = harness.free_port()
        settings.update(top)
        app_config.write_settings(self.path, settings)
        self.window = self.new_window()
        self.stub(self.window)
        self.window._refresh_window()
        return self.window

    def stub(self, window):
        """No real listener, hook or link: what would start them is recorded instead."""
        self.calls = []
        window._start_receiver = lambda config: self.calls.append("receiver")
        window.hooks = SimpleNamespace(start=lambda: self.calls.append("hooks"), stop=lambda: self.calls.append("hooks off"))
        window.sender.start = lambda config: self.calls.append("sender")
        window.sender.stop = lambda: self.calls.append("sender off")

    def settings(self):
        return json.loads(self.path.read_text())

    def test_connect_and_wake_target_only_the_named_computer(self):
        second = peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11")
        second.update(hw="00:00:5e:00:53:01", send=True)
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10", in_use=False), second)
        window._select_page("computers")
        row = window.machines.rows[TOKEN_B]
        self.assertFalse(row.more.is_open)
        self.assertTrue(row.wake_button.isVisibleTo(row))
        self.assertIn("Laptop", row.more.button.accessibleName())
        link = mock.Mock(kind="timeout")
        link.live.return_value = False
        before = self.settings()
        with mock.patch.dict(window.sender.links._links, {TOKEN_B: link}), \
                mock.patch.object(window.sender, "wake", return_value=True) as wake:
            row.connect_button.click()
            link.redial_now.assert_called_once_with()
            row.wake_button.click()
            wake.assert_called_once_with(ID_B)
        self.assertEqual(self.settings(), before)
        window.machines.rows[TOKEN_A].connect_button.click()
        self.assertTrue(self.settings()["peers"][0]["in_use"])
        self.assertEqual(self.settings()["peers"][1], before["peers"][1])

    def test_connect_explains_a_missing_pairing_or_failed_save(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10", in_use=False))
        with mock.patch.object(window, "_on_alert") as alert:
            self.assertFalse(window._edit_peer(TOKEN_B, in_use=True))
            alert.assert_called_once_with("Beamer", "This computer is no longer paired.")
            with mock.patch.object(app_config, "write_settings", side_effect=OSError):
                window.machines.rows[TOKEN_A].connect_button.click()
            self.assertIn("Could not save", alert.call_args.args[1])
        self.assertFalse(self.settings()["peers"][0]["in_use"])

    def test_address_pin_can_be_released_and_restored_per_machine(self):
        first = peer(ID_A, "Studio", TOKEN_A, "192.0.2.10")
        first["host_pinned"] = True
        self.open(first, peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        row = self.window.machines.rows[TOKEN_A]
        row.more.set_open(True)
        self.assertTrue(row.pin_address.isChecked())
        row.pin_address.click()
        self.assertIs(self.settings()["peers"][0]["host_pinned"], False)
        self.window._persist()
        self.assertIs(self.settings()["peers"][0]["host_pinned"], False)
        row.pin_address.click()
        self.assertIs(self.settings()["peers"][0]["host_pinned"], True)
        self.assertIs(self.settings()["peers"][1]["host_pinned"], False)

    def test_two_machines_with_one_name_do_not_show_their_ids(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "studio", TOKEN_B, "192.0.2.11", "windows"))
        labels = [row.name.text() for row in window.machines.rows.values()]
        self.assertEqual(labels, ["Studio", "studio"])

    def test_peer_name_uses_header_space_and_status_badges_share_a_column(self):
        first = peer(ID_A, "Studio computer in the upstairs office", TOKEN_A, "192.0.2.10")
        second = peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11", "windows")
        window = self.open(first, second)
        window.resize(1227, 1333)
        self.app.processEvents()
        rows = list(window.machines.rows.values())
        rows[0].word.setText("Waiting")
        rows[1].word.setText("Connected")
        window.machines._align_status_pills(list(window.machines.rows))
        self.app.processEvents()
        self.assertGreater(rows[0].name.width(), 120)
        self.assertEqual(rows[0].word_pill.width(), rows[1].word_pill.width())
        for row in rows:
            self.assertGreater(row.word_pill.width(), row.word.fontMetrics().horizontalAdvance(row.word.text()))
            self.assertGreater(row.rename_button.x(), row.word_pill.x())
        self.assertEqual(window.machines.empty.isHidden(), True)

    def test_a_row_names_the_platform_and_address_and_a_state(self):
        from PySide6.QtGui import QImage

        window = self.open(peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"))
        row = next(iter(window.machines.rows.values()))
        row.more.set_open(True)
        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                self.app.processEvents()
                self.assertEqual(row.where.text(), "Mac · 192.0.2.10")
                self.assertNotIn("Waiting", row.facts.text())
                self.assertTrue(row.where.isHidden())
                self.assertFalse(row.facts.isHidden())
                facts = row.facts.text().split(" · ")
                for value in ("Mac", "192.0.2.10", "port 24820"):
                    self.assertIn(value, facts)
                self.assertEqual(row.name.text(), "Studio Mac")
                self.assertFalse(row.word.isHidden())
                self.assertEqual(row.word.text(), "Waiting")
                # e09bfd923 wraps the state word in a neutral StatusPill on the name line.
                self.assertIs(row.word.parentWidget(), row.word_pill)
                self.assertIs(row.word_pill.parentWidget(), row.name.parentWidget())
                self.assertTrue(row.state_pill.isHidden())
                self.assertIn("Studio Mac", row.detail.text())
                image = row.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
                self.assertGreater(ink, 30, "the one status badge and machine facts must render in the card")

    def test_renaming_a_machine_saves_on_return_and_escape_cancels(self):
        window = self.open(peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"))
        row = next(iter(window.machines.rows.values()))
        row.rename_button.click()
        self.assertFalse(row.rename_edit.isHidden())
        self.assertEqual(row.rename_note.text(), "Press Enter to save or Esc to cancel.\n"
                         "Only on this computer when name sharing is off.")
        row.rename_edit.setText("  Work Mac  ")
        QTest.keyClick(row.rename_edit, Qt.Key.Key_Return)
        self.assertEqual(window.machines.rows[TOKEN_A].name.text(), "Work Mac")
        self.assertEqual(self.settings()["peers"][0]["label"], "Work Mac")

        row = window.machines.rows[TOKEN_A]
        row.rename_button.click()
        row.rename_edit.setText("Discard this")
        QTest.keyClick(row.rename_edit, Qt.Key.Key_Escape)
        self.assertEqual(self.settings()["peers"][0]["label"], "Work Mac")
        self.assertTrue(row.rename_edit.isHidden())
        self.assertFalse(row.name.isHidden())

    def test_a_left_out_row_can_be_put_back_and_names_the_shortcut(self):
        entry = peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10")
        entry.update(left_out=True, left_out_ways=["edge"])
        window = self.open(entry)
        row = next(iter(window.machines.rows.values()))

        # The Left out toggle row replaces the leave-out button and note.
        self.assertTrue(row.left_out.isChecked())
        row.left_out.click()

        self.assertNotIn("left_out", self.settings()["peers"][0])
        self.assertNotIn("left_out_ways", self.settings()["peers"][0])
        self.assertFalse(row.left_out.isChecked())

    def test_desktop_directions_are_shown_in_the_compact_selector(self):
        window = self.open(peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"))
        row = next(iter(window.machines.rows.values()))
        self.assertTrue(row.directions.isHidden())
        self.assertTrue(row.direction_group.isHidden())
        row.more.set_open(True)
        self.assertFalse(row.direction_choice.isHidden())
        self.assertEqual(row.direction_choice.currentData(), 3)
        self.assertIs(row._direction_row.control, row.direction_choice)
        self.assertEqual(row._direction_row.title.text(), "Input direction")
        self.assertEqual(row._direction_row.description.text(), "This computer allows control both ways. The other computer must also allow the direction you use.")
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Down)
        saved = self.settings()["peers"][0]
        self.assertTrue(saved["send"])
        self.assertFalse(saved["allow_drive"])
        self.assertEqual(row._direction_row.description.text(),
                         "This computer can send input to the other computer if it allows it.")
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Up)
        saved = self.settings()["peers"][0]
        self.assertTrue(saved["send"])
        self.assertTrue(saved["allow_drive"])

    def test_computer_remove_confirms_with_cancel_as_default(self):
        from PySide6.QtWidgets import QMessageBox

        window = self.open(peer(ID_A, "<Studio>", TOKEN_A, "192.0.2.10"))
        row = window.machines.rows[TOKEN_A]
        self.assertIs(row.remove_button.parent(), row.rename_button.parent())
        self.assertTrue(row.remove_button.property("destructive"))
        snapshots = []

        def choose(box, *, confirm):
            cancel = box.defaultButton()
            remove = next(button for button in box.buttons()
                          if box.buttonRole(button) == QMessageBox.ButtonRole.DestructiveRole)
            snapshots.append((box.text(), box.informativeText(), box.textFormat(),
                              cancel.text(), box.escapeButton() is cancel, remove.text()))
            (remove if confirm else cancel).click()

        for confirm in (False, True):
            with mock.patch.object(QMessageBox, "exec", lambda box: choose(box, confirm=confirm)):
                row.remove_button.click()
            self.assertEqual(TOKEN_A in window.machines.rows, not confirm)
        self.assertEqual(snapshots, [
            ("Forget <Studio>?", "This removes the pairing from this computer. If <Studio> still lists this computer, remove it there before pairing again.",
             Qt.TextFormat.PlainText, "Cancel", True, "Forget")
        ] * 2)

    def test_repeated_machine_controls_name_the_machine_they_change(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"),
                           peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        for row, name in zip(window.machines.rows.values(), ("Studio", "Laptop")):
            for control in (row.in_use, row.send, row.allow, row.directions,
                            row.remove_button, row.really, row.keep):
                self.assertIn(name, control.accessibleName())
            row.directions.click()
            self.assertIn(name, row.directions.accessibleName())
            self.assertIn("Hide directions", row.directions.accessibleName())
            row.resize(180, row.height())
            self.app.processEvents()
            self.assertIn(name, row.directions.accessibleName())
        window.machines.rows[TOKEN_A].refresh(
            window.book.peers()[0], "Renamed", SimpleNamespace(tone="off", word="Waiting", detail=""), "")
        self.assertEqual(window.machines.rows[TOKEN_A].in_use.accessibleName(), "Renamed: Allow connection")
        row = window.machines.rows[TOKEN_A]
        row.directions.click()
        self.assertIn("Renamed", row.directions.accessibleName())
        self.assertNotIn("Studio", row.directions.accessibleName())

    def test_machine_names_and_status_text_are_never_interpreted_as_markup(self):
        window = self.open(peer(ID_A, "<b>Studio & desk</b>", TOKEN_A, "192.0.2.10"))
        row = window.machines.rows[TOKEN_A]
        for item in (row.name, row.detail, row.confirm_text):
            self.assertEqual(item.textFormat(), Qt.TextFormat.PlainText)
            self.assertIn("<b>Studio & desk</b>", item.text())
        window.ways_module.eyebrow.setText("Ways to <b>Studio & desk</b>")
        self.assertEqual(window.ways_module.eyebrow.textFormat(), Qt.TextFormat.PlainText)
    def test_windows_receiving_direction_is_selectable_even_when_receiving_is_off(self):
        entry = peer(ID_A, "Other PC", TOKEN_A, "192.0.2.10", platform="windows")
        entry["allow_drive"] = False
        window = self.open(entry)
        row = window.machines.rows[TOKEN_A]
        self.assertTrue(row.directions.isHidden())
        self.assertTrue(row.direction_group.isHidden())
        row.more.set_open(True)
        self.assertFalse(row.direction_choice.isHidden())
        self.assertEqual(row.direction_choice.currentData(), 1)
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Up)
        self.assertEqual(row.direction_choice.currentData(), 3)
        self.assertTrue(self.settings()["peers"][0]["allow_drive"])

    def test_the_send_button_names_the_only_machine_in_use(self):
        window = self.open(peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"),
                           peer(ID_B, "Inactive", TOKEN_B, "192.0.2.11", in_use=False))
        window.sender.shortcut_target = lambda: None
        self.assertEqual(window._redirect_text(), "Send input to Studio Mac")

    def test_the_paired_announcement_omits_machines_not_in_use(self):
        window = self.open(peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"),
                           peer(ID_B, "Inactive", TOKEN_B, "192.0.2.11", in_use=False))
        sent = []
        window._send_to = lambda ident, message: sent.append((ident, message)) or True
        window._send_paired()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], ID_A)
        self.assertEqual(sent[0][1]["data"]["ids"], [])

    def test_any_token_from_1_4_x_asks_to_pair_again(self):
        # "A" * 43 has pairing's shape: 1.4.x kept no record of whether a token was paired or typed.
        for token in ("typed by hand", "A" * 43):
            with self.subTest(token=token):
                for name in ("config.json", "settings.json"):
                    (self.folder / name).unlink(missing_ok=True)
                (self.folder / "config.json").write_text(json.dumps({
                    "host": "192.0.2.20", "port": harness.free_port(), "auth_token": token, "paired_with": "MacBook Pro",
                    "mac_host": "192.0.2.10", "mac_return_edge": "left"}))
                self.window = self.new_window()
                row = next(iter(self.window.machines.rows.values()))
                self.assertEqual(row.word.text(), "Pair again")
                self.window = None

    def test_with_nothing_paired_the_list_says_so(self):
        self.window = self.new_window()
        self.window.show()
        self.assertFalse(self.window.machines.empty.isHidden())
        self.assertEqual(self.window.machines.empty.text(), "No computers paired yet.")
        self.assertFalse(self.window._paired)
        self.assertFalse(self.window.same_master_switch.isEnabled())

    def test_a_queued_update_result_cannot_restore_download_after_checks_are_disabled(self):
        import motion

        window = self.open(check_updates=True)
        found = ("99.0.0", "https://example.com/beamer")
        window._on_update(found)
        self.assertTrue(motion.target_shown(window.update_button))
        self.assertTrue(window.header_action.isEnabled())
        window._set_check_updates(False)
        window._on_update(found)
        self.assertIsNone(window._update)
        self.assertFalse(motion.target_shown(window.update_button))
        self.assertEqual(window.update_button.text(), "Download")
        self.assertFalse(window.header_action.isEnabled())
        self.assertNotIn("99.0.0", window.header_action.text())

    def test_with_nothing_paired_appearance_and_speed_still_save(self):
        self.window = self.new_window()
        self.stub(self.window)
        self.window._appearance_chosen("dark")
        self.window._speed_changed("pointer_speed", 150)
        self.window._reverse_scroll_changed(True)
        self.window._persist()
        saved = self.settings()
        self.assertEqual((saved["appearance"], saved["pointer_speed"], saved["reverse_scroll"]), ("dark", 1.5, True))
        self.assertEqual(saved["peers"], [])
        again = self.new_window()
        self.stub(again)
        self.assertEqual((again._config.appearance, again._config.pointer_speed), ("dark", 1.5))

    def test_a_switch_writes_that_machines_entry_only(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        window._set_peer_send(TOKEN_B, False)
        window._set_peer_allow(TOKEN_A, False)
        by_name = {entry["name"]: entry for entry in self.settings()["peers"]}
        self.assertEqual((by_name["Laptop"]["send"], by_name["Laptop"]["allow_drive"]), (False, True))
        self.assertEqual((by_name["Studio"]["send"], by_name["Studio"]["allow_drive"]), (True, False))
        window._refresh_window()
        rows = list(window.machines.rows.values())
        self.assertEqual([(row.send.isChecked(), row.allow.isChecked()) for row in rows], [(True, False), (False, True)])

    def test_the_tray_send_items_omit_machines_not_in_use(self):
        entries = [
            peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"),
            peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"),
            peer(b"\x0c" * 15 + b"\x03", "Spare", protocol.id_text(bytes(range(2, 34))), "192.0.2.12"),
        ]
        window = self.open(*entries)
        window._edit_peer(protocol.id_text(bytes(range(2, 34))), in_use=False)
        window._after_peers_edit()
        window._refresh_tray_machines()
        self.assertEqual(list(window.machine_actions), [protocol.id_text(ID_A), protocol.id_text(ID_B)])

    def test_the_trays_ticks_change_every_machine_in_one_write(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        window._set_every_peer("allow_drive", False)
        self.assertEqual([entry["allow_drive"] for entry in self.settings()["peers"]], [False, False])
        window._refresh_window()
        self.assertFalse(window.drive_action.isChecked())
        self.assertTrue(window.send_action.isChecked())

    def test_removing_a_machine_takes_its_entry_and_zones_and_keeps_the_rest(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        settings = self.settings()
        settings["peers"][1]["ways"]["edge"] = False
        app_config.write_settings(self.path, settings)
        window._remove_peer(TOKEN_A)
        after = self.settings()
        self.assertEqual([entry["name"] for entry in after["peers"]], ["Laptop"])
        self.assertFalse(after["peers"][0]["ways"]["edge"])
        self.assertEqual(after["zones"], [])
        self.assertEqual(list(window.machines.rows), [TOKEN_B])
        self.assertEqual(window._config.auth_token, TOKEN_B)

    def test_removing_the_last_machine_leaves_the_window_unpaired(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"))
        window._remove_peer(TOKEN_A)
        self.assertEqual(self.settings()["peers"], [])
        self.assertFalse(window._paired)
        self.assertFalse(window.same_master_switch.isEnabled())
        self.assertFalse(window.machines.empty.isHidden())
        window._refresh_window()

    def test_the_first_pairing_makes_the_window_paired(self):
        self.window = self.new_window()
        self.stub(self.window)
        entry = peer(ID_A, "Studio", TOKEN_A, "192.0.2.10")
        self.window._store_peer(entry, None)
        self.window._on_paired(entry)
        self.assertTrue(self.window._paired)
        self.assertEqual(list(self.window.machines.rows), [TOKEN_A])
        self.assertEqual(self.window.sheet.host_note.text(), "Paired with Studio.")

    def test_pairing_a_machine_starts_sending_when_nothing_could_send_before(self):
        (self.folder / "config.json").write_text(json.dumps({
            "host": "192.0.2.20", "port": harness.free_port(), "auth_token": "typed by hand", "paired_with": "MacBook Pro",
            "mac_host": "192.0.2.10", "mac_return_edge": "left"}))
        self.window = self.new_window()
        self.stub(self.window)
        self.assertNotIn("sender", self.calls)
        entry = peer(ID_A, "Studio", TOKEN_A, "192.0.2.10")
        self.window._store_peer(entry, self.window.book.peers()[0])
        self.window._on_paired(entry)
        self.assertIn("sender", self.calls)
        self.assertIn("hooks", self.calls)

    def test_removing_the_only_machine_that_could_be_sent_to_stops_sending(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        window._set_peer_send(TOKEN_B, False)
        self.calls.clear()
        window._remove_peer(TOKEN_A)
        self.assertIn("hooks off", self.calls)
        self.assertIn("sender off", self.calls)

    def input_on(self, window, peer):
        from core.owner import Owner

        homes = []
        owner = Owner(window.sender._own_id, window.sender._clock)
        owner.input_mode = window.sender.input_mode
        owner.on = peer
        window.sender._owner = owner
        window.sender.set_redirecting = lambda value, came_home=True: homes.append(value)
        return homes

    def test_turning_send_off_for_the_machine_input_is_on_brings_it_home_first(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        homes = self.input_on(window, ID_A)
        window._set_peer_send(TOKEN_A, False)
        self.assertEqual(homes, [False])

    def test_turning_send_off_for_every_machine_brings_input_home_first(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        self.input_on(window, ID_A)
        order = []
        window.sender.set_redirecting = lambda value, came_home=True: order.append("home")
        refresh = window.sender.refresh
        window.sender.refresh = lambda: (order.append("links follow"), refresh())
        window._set_every_peer("send", False)
        self.assertEqual(order[0], "home")
        self.assertEqual([entry["send"] for entry in self.settings()["peers"]], [False, False])

    def test_input_comes_home_before_send_off_is_saved(self):
        # The links read `send` from the settings on their own each second: one that read it in
        # between would end itself with input still on its machine.
        from unittest import mock
        for turn_off in (lambda window: window._set_peer_send(TOKEN_A, False),
                         lambda window: window._set_every_peer("send", False)):
            window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"))
            self.input_on(window, ID_A)
            order = []
            window.sender.set_redirecting = lambda value, came_home=True: order.append("home")
            write = kvm_bridge_win.app_config.write_settings
            with mock.patch.object(kvm_bridge_win.app_config, "write_settings", side_effect=lambda *a, **k: (order.append("saved"), write(*a, **k))[1]):
                turn_off(window)
            self.assertEqual(order[:2], ["home", "saved"])

    def test_turning_send_on_for_every_machine_or_drive_off_leaves_input_where_it_is(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"))
        homes = self.input_on(window, ID_A)
        window._set_every_peer("send", True)
        window._set_every_peer("allow_drive", False)
        self.assertEqual(homes, [])

    def test_turning_send_off_for_another_machine_leaves_input_where_it_is(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        homes = self.input_on(window, ID_A)
        window._set_peer_send(TOKEN_B, False)
        self.assertEqual(homes, [])

    def test_the_connection_pages_port_is_this_pcs_and_leaves_every_machines_port_alone(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"))
        window.port_entry.setText("24830")
        window.save()
        after = self.settings()
        self.assertEqual(after["port"], 24830)
        self.assertEqual([entry["port"] for entry in after["peers"]], [24820])
        self.assertEqual(window._announced_port(), 24830)

    def test_the_port_a_pairing_proves_survives_the_last_machine_going(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), port=24830)
        window._remove_peer(TOKEN_A)
        self.assertFalse(window._paired)
        self.assertEqual(window._announced_port(), 24830)
        self.assertEqual(window._identity()["port"], 24830)

    def test_hide_addresses_holds_with_no_machine_paired(self):
        window = self.open(hide_addresses=True)
        self.assertTrue(window.hide_switch.isChecked())
        self.assertEqual(window._shown("Reach it at 192.0.2.5"), "Reach it at •••")
        window.hide_switch.setChecked(False)
        self.assertFalse(self.settings()["hide_addresses"])
        window.hide_switch.setChecked(True)
        self.assertTrue(self.settings()["hide_addresses"])

    def test_hiding_addresses_also_hides_existing_pairing_errors(self):
        window = self.open()
        window.sheet.say_host("Could not bind 192.0.2.70", "note-fault")
        window.sheet.say_pair("192.0.2.71 did not answer", "note-fault")
        window._set_hide_addresses(True)
        self.assertNotIn("192.0.2.70", window.sheet.host_note.text())
        self.assertNotIn("192.0.2.71", window.sheet.pair_note.text())
        window._set_hide_addresses(False)
        self.assertEqual(window.sheet.host_note.text(), "Could not bind 192.0.2.70")
        self.assertEqual(window.sheet.pair_note.text(), "192.0.2.71 did not answer")

    def test_manual_pairing_address_is_masked_without_losing_its_value(self):
        from PySide6.QtWidgets import QLineEdit

        window = self.open()
        window.sheet.address.setText("192.0.2.70")
        for hidden in (False, True, False):
            with self.subTest(hidden=hidden):
                window._set_hide_addresses(hidden)
                expected = QLineEdit.EchoMode.Password if hidden else QLineEdit.EchoMode.Normal
                self.assertEqual(window.sheet.address.echoMode(), expected)
                self.assertEqual(window.sheet.address.text(), "192.0.2.70")

    def test_a_label_that_is_an_address_is_hidden_with_the_rest(self):
        window = self.open(peer(ID_A, "", TOKEN_A, "192.0.2.10"), hide_addresses=True)
        row = next(iter(window.machines.rows.values()))
        self.assertNotIn("192.0.2.10", row.name.text())
        self.assertNotIn("192.0.2.10", row.detail.text())

    def test_a_pairing_replaces_the_machine_it_was_meant_to_and_keeps_it_first(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        replaced = window.book.peers()[0]
        fresh = peer(b"\x0c" * 16, "Studio", protocol.id_text(bytes(range(2, 34))), "192.0.2.10")
        window._store_peer(fresh, replaced)
        self.assertEqual([entry["name"] for entry in self.settings()["peers"]], ["Studio", "Laptop"])
        self.assertEqual(self.settings()["peers"][0]["id"], protocol.id_text(b"\x0c" * 16))

    def test_a_pairing_does_not_replace_a_machine_that_linked_since_it_was_read(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        replaced = window.book.peers()[0]
        settings = self.settings()
        settings["peers"][0]["linked"] = True
        app_config.write_settings(self.path, settings)
        fresh = peer(b"\x0c" * 16, "Studio", protocol.id_text(bytes(range(2, 34))), "192.0.2.10")
        with self.assertRaises(Exception):
            window._store_peer(fresh, replaced)
        self.assertEqual([entry["token"] for entry in self.settings()["peers"]], [TOKEN_A, TOKEN_B])
        self.assertTrue(self.settings()["peers"][0]["linked"])

    def test_re_pairing_same_identity_keeps_intent_cycle_and_jump(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"))
        settings = self.settings()
        intent = {"edge": False, "thirds": ["start", "end"], "corner": True,
                  "corner_at": "top_right", "notch": False}
        settings["peers"][0].update(ways=intent, shortcut_cycle=False, jump_key="ctrl+shift+2")
        app_config.write_settings(self.path, settings)
        replaced = window.book.peers()[0]
        fresh = peer(ID_A, "Studio", TOKEN_B, "192.0.2.12")

        window._store_peer(fresh, replaced)

        saved = self.settings()["peers"][0]
        self.assertEqual(saved["token"], TOKEN_B)
        # A 1.5.2 intent is read losslessly: its one corner becomes the corners list.
        self.assertEqual(saved["ways"], {**intent, "edges": [], "corners": ["top_right"]})
        self.assertFalse(saved["shortcut_cycle"])
        self.assertEqual(saved["jump_key"], "ctrl+shift+2")

    def test_a_pairing_does_not_replace_a_machine_that_was_removed_since_it_was_read(self):
        window = self.open(peer(ID_A, "Studio", TOKEN_A, "192.0.2.10"), peer(ID_B, "Laptop", TOKEN_B, "192.0.2.11"))
        replaced = window.book.peers()[0]
        window._remove_peer(TOKEN_A)
        fresh = peer(b"\x0c" * 16, "Studio", protocol.id_text(bytes(range(2, 34))), "192.0.2.10")
        with self.assertRaises(Exception):
            window._store_peer(fresh, replaced)
        self.assertEqual([entry["token"] for entry in self.settings()["peers"]], [TOKEN_B])

    def test_pairing_the_mac_at_the_1_4_entrys_address_again_keeps_its_side_and_intent(self):
        # Every 1.4.x upgrader pairs again (no token migrates since 1.5.0), on purpose and at the
        # screen: where that Mac sits is not theirs to set a second time.
        migrated = {**peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"), "id": "", "from_1_4": True, "linked": False,
                    "paired_at": 0, "side": "top", "side_set_at": 1_790_000_000,
                    "shortcut_cycle": False, "jump_key": "ctrl+shift+2"}
        window = self.open(migrated, zones=[{"peer": "", "kind": "edge"}, {"peer": "", "kind": "corner",
                                                                           "corner": "top_left", "edge": "top", "off": True}])
        fresh = peer(b"\x0c" * 16, "Studio Mac", protocol.id_text(bytes(range(2, 34))), "192.0.2.10")
        window._store_peer(fresh, window.book.peers()[0])
        after = self.settings()
        new_id = protocol.id_text(b"\x0c" * 16)
        from display_map_fixture import display_fields
        self.assertEqual(after["zones"], [{"peer": new_id, "kind": "edge", "side": "top",
                                          "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
                                          **display_fields(window)}])
        self.assertEqual(after["peers"][0]["ways"],
                         {"edge": True, "thirds": list(ways.PARTS), "edges": [], "corner": False,
                          "corner_at": "top_left", "corners": [], "notch": False})
        self.assertEqual((after["peers"][0]["side"], after["peers"][0]["side_set_at"]), ("top", 1_790_000_000))
        self.assertFalse(after["peers"][0]["shortcut_cycle"])
        self.assertEqual(after["peers"][0]["jump_key"], "ctrl+shift+2")

    def test_pairing_another_platform_at_that_address_keeps_nothing_of_it(self):
        migrated = {**peer(ID_A, "Studio Mac", TOKEN_A, "192.0.2.10"), "id": "", "from_1_4": True, "linked": False,
                    "paired_at": 0, "side": "top", "side_set_at": 1_790_000_000,
                    "shortcut_cycle": False, "jump_key": "ctrl+shift+2"}
        window = self.open(migrated, zones=[{"peer": "", "kind": "edge"}])
        fresh = peer(b"\x0c" * 16, "Studio PC", protocol.id_text(bytes(range(2, 34))), "192.0.2.10", platform="windows")
        window._store_peer(fresh, window.book.peers()[0])
        after = self.settings()
        new_id = protocol.id_text(b"\x0c" * 16)
        side = ways._rect_contact(after["layout"][after["machine_id"]], after["layout"][new_id])[0]
        from display_map_fixture import display_fields
        self.assertEqual(after["zones"], [{"peer": new_id, "kind": "edge", "side": side,
                                          "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
                                          **display_fields(window)}])
        self.assertEqual(after["peers"][0]["side"], side)
        self.assertNotEqual(side, "top")
        self.assertTrue(after["peers"][0]["ways"]["edge"])
        self.assertFalse(after["peers"][0]["ways"]["corner"])
        self.assertTrue(after["peers"][0].get("shortcut_cycle", True))
        self.assertFalse(after["peers"][0].get("jump_key"))


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class PairingSheetWindowTest(_WindowTest):
    def setUp(self):
        import importlib
        import pages_win
        phone_features = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
        phone_features.start()
        importlib.reload(pages_win)
        def restore_phone_features():
            phone_features.stop()
            importlib.reload(pages_win)
        self.addCleanup(restore_phone_features)
        self.phone_pairing_flag = mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
        self.phone_pairing_flag.start()
        self.addCleanup(self.phone_pairing_flag.stop)
        # British spelling, whatever region the machine running the suite is set to.
        us_region = mock.patch("core.locale.is_us_region", return_value=False)
        us_region.start()
        self.addCleanup(us_region.stop)
        super().setUp()
        folder = Path(tempfile.mkdtemp())
        self.path = folder / "settings.json"
        self.window = self.new_window()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            spare = probe.getsockname()[1]
        # Its own TCP port, so a real Beamer or another suite on this machine never meets it.
        self.service = self.window.pairing = pairing.PairingService(
            "Test PC", b"\x09" * 16, "windows", lambda: 24820, self.window.book.peers, self.window._store_peer,
            on_paired=self.window.bridge.paired.emit, tcp_port=spare,
        )
        self.window._toggle_pairing_sheet()

    def tearDown(self):
        self.service.cancel_pairing()

    def show_code(self):
        self.window._show_code()
        return self.service.code

    def test_showing_a_code_fills_the_sheet(self):
        code = self.show_code()
        self.assertEqual(self.window.sheet.code_label.text(), f"{code[:3]} {code[3:]}")
        self.assertTrue(self.window.sheet.code_showing)
        self.assertTrue(self.window.sheet.count_label.text().startswith("Expires in "))

    def test_code_expiry_keeps_the_same_leading_alignment_as_nearby_expiry(self):
        from PySide6.QtGui import QImage

        sheet = self.window.sheet
        scenes = []
        for size in ((982, 866), (1227, 1333)):
            with self.subTest(size=size):
                self.window.resize(*size)
                sheet.set_nearby({"state": "inactive"})
                sheet.select_step("code")
                sheet.show_code("012345", 60, "192.0.2.20", None, "")
                self.app.processEvents()
                code_label = sheet.count_label
                self.assertTrue(code_label.alignment() & Qt.AlignmentFlag.AlignLeft)
                code_image = code_label.grab().toImage()
                self.assertIsInstance(code_image, QImage)
                code_background = code_image.pixelColor(0, 0)
                code_ink = sum(1 for y in range(code_image.height()) for x in range(code_image.width())
                               if max(abs(code_image.pixelColor(x, y).red() - code_background.red()),
                                      abs(code_image.pixelColor(x, y).green() - code_background.green()),
                                      abs(code_image.pixelColor(x, y).blue() - code_background.blue())) > 32)
                self.assertGreater(code_ink, 0, "code expiry text must paint")
                code_rect = code_label.geometry()
                scenes.append({"id": f"code-expiry-{size[0]}", "containers": [{
                    "id": "code-panel", "rect": [0, 0, sheet.code_box.width(), sheet.code_box.height()],
                    "minInset": 0, "texts": [{"id": "expiry", "rect": [code_rect.x(), code_rect.y(),
                        code_rect.width(), code_rect.height()]}],
                }]})

                sheet.set_nearby({"state": "confirm", "seconds_left": 60, "sas": "0123456",
                                  "attempt": "attempt-1", "peer": {"name": "Studio", "platform": "macos"}})
                self.app.processEvents()
                nearby_label = sheet.nearby_count
                self.assertTrue(nearby_label.alignment() & Qt.AlignmentFlag.AlignLeft)
                nearby_image = nearby_label.grab().toImage()
                self.assertIsInstance(nearby_image, QImage)
                nearby_background = nearby_image.pixelColor(0, 0)
                nearby_ink = sum(1 for y in range(nearby_image.height()) for x in range(nearby_image.width())
                                 if max(abs(nearby_image.pixelColor(x, y).red() - nearby_background.red()),
                                        abs(nearby_image.pixelColor(x, y).green() - nearby_background.green()),
                                        abs(nearby_image.pixelColor(x, y).blue() - nearby_background.blue())) > 32)
                self.assertGreater(nearby_ink, 0, "nearby expiry text must paint")
                nearby_rect = nearby_label.geometry()
                scenes.append({"id": f"nearby-expiry-{size[0]}", "containers": [{
                    "id": "nearby-panel", "rect": [0, 0, sheet.nearby_box.width(), sheet.nearby_box.height()],
                    "minInset": 0, "texts": [{"id": "expiry", "rect": [nearby_rect.x(), nearby_rect.y(),
                        nearby_rect.width(), nearby_rect.height()]}],
                }]})
        output = os.environ.get("BEAMER_PAIRUI_RENDERS")
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (output / "expiry-geometry.json").write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2), encoding="utf-8")

    def test_hidden_host_error_redacts_real_ip_and_hostname(self):
        import platform
        from PySide6.QtGui import QImage

        self.window._config.hide_addresses = True
        hostname = platform.node()
        address = pairing.pairing_address() or pairing._local_ipv4_addresses()[0]
        self.service.begin_pairing = mock.Mock(
            side_effect=pairing.PairingError(f"Could not bind {address} for {hostname}"))
        self.window._show_code()
        shown = self.window.sheet.host_note.text()
        self.assertNotIn(address, shown)
        self.assertNotIn(hostname, shown)
        image = self.window.sheet.host_note.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertGreater(ink, 10, "the redacted host error must remain visibly rendered")

    def test_pairing_host_error_names_the_visible_back_control(self):
        from PySide6.QtGui import QImage

        self.service.error = "unavailable"
        self.window._show_code()
        self.assertFalse(self.window.sheet.back_button.isHidden())
        message = self.window.sheet.host_note.text()
        self.assertIn("Go back", message)
        self.assertIn("another pairing method", message)
        self.assertNotIn("Could not bind", message)
        image = self.window.sheet.host_note.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertGreater(ink, 10, "the recovery instruction must paint in the host error card")
        self.window.sheet.back_button.click()
        self.assertEqual(self.window.sheet.step, "choose")
        self.assertTrue(self.window.sheet.choose_box.isVisible())
        self.assertFalse(self.window.sheet.host_note.text())

    def test_bind_error_uses_plain_recovery_copy_in_the_rendered_host_card(self):
        from PySide6.QtGui import QImage

        self.service.begin_pairing = mock.Mock(side_effect=pairing.PairingError("Could not bind 192.0.2.70"))
        self.window._show_code()
        message = self.window.sheet.host_note.text()
        self.assertIn("Pairing could not start on this PC", message)
        self.assertIn("Choose Back", message)
        self.assertNotIn("bind", message.lower())
        image = self.window.sheet.host_note.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
        self.assertGreater(ink, 10, "the recovery copy must paint in the host error card")

    def test_overflowing_computers_page_shows_a_rendered_scrollbar(self):
        self.window.resize(900, 600)
        self.window._select_page("computers")
        self.app.processEvents()
        scroll = next(area for area in self.window.findChildren(QScrollArea)
                      if area.accessibleName() == "Computers")
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0, "the computers page fixture must overflow vertically")
        image = bar.grab().toImage()
        colours = {image.pixelColor(x, y).rgb() for x in range(image.width()) for y in range(image.height())}
        self.assertGreater(len(colours), 1, "the overflow scrollbar thumb must be visible at rest")

    def test_hidden_own_name_does_not_repeat_the_this_pc_heading(self):
        from PySide6.QtGui import QColor, QImage

        self.window._config.name = "pairing-fixture.example"
        self.window._set_hide_addresses(True)
        image = self.window.own_name_label.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        ink_colour = QColor(theme.colour("ink"))
        ink = sum(1 for y in range(image.height()) for x in range(image.width())
                  if image.pixelColor(x, y).alpha() and
                  max(abs(image.pixelColor(x, y).red() - ink_colour.red()),
                      abs(image.pixelColor(x, y).green() - ink_colour.green()),
                      abs(image.pixelColor(x, y).blue() - ink_colour.blue())) < 40)
        self.assertEqual(self.window.own_name_label.text(), "Name hidden")
        self.assertNotIn("pairing-fixture.example", self.window.own_name_label.text())
        self.assertGreater(ink, 10, "the privacy-safe own-name value must render beneath This PC")

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_pairing_qr_uses_the_shipped_encoder_and_paints_modules(self):
        text = pairing.qr_text("192.0.2.20", 24820, "482913", b"\x09" * 32)
        rows = qr_code.modules(text)
        self.assertIsNotNone(rows, "segno is required by the Windows build")
        self.window.sheet.show_code("482913", 60, "", rows, "")
        self.app.processEvents()
        image = self.window.sheet.qr.grab().toImage()
        dark = sum(1 for y in range(image.height()) for x in range(image.width())
                   if image.pixelColor(x, y).red() < 64
                   and image.pixelColor(x, y).green() < 64
                   and image.pixelColor(x, y).blue() < 64)
        self.assertGreater(dark, 200, "The rendered pairing QR must contain dark modules")

    def test_hidden_address_always_explains_why_qr_is_absent(self):
        self.window._config.hide_addresses = True
        with mock.patch.object(self.window, "_mobile_unlocked", return_value=False):
            self.show_code()
        self.assertTrue(self.window.sheet.qr.isHidden())
        self.assertTrue(self.window.sheet.qr_caption.isVisible())
        self.assertIn("stays hidden while address privacy is on", self.window.sheet.qr_caption.text())

    def test_pairing_has_one_close_or_back_control_and_one_nearby_method(self):
        sheet = self.window.sheet
        self.assertTrue(sheet.back_button.isVisible())
        self.assertEqual(sheet.back_button.text(), "Cancel")
        self.assertTrue(self.window.machines.pair_button.isHidden())
        self.assertTrue(self.window.machines.pair_nearby_button.isHidden())
        nearby_methods = [button for button in sheet.findChildren(QPushButton)
                          if button.text() == "Pair nearby"]
        self.assertEqual(nearby_methods, [sheet.nearby_method_button])
        sheet.code_method_button.click()
        self.assertEqual(sheet.back_button.text(), "Back")
        sheet.back_button.click()
        self.assertEqual(sheet.back_button.text(), "Cancel")
        sheet.back_button.click()
        self.assertFalse(self.window._pairing_open)
        self.assertFalse(self.window.machines.pair_button.isHidden())

    def test_network_help_opens_and_closes_from_its_button(self):
        sheet = self.window.sheet
        self.assertEqual(sheet.network_help_button.text(), "Network setup help")
        self.assertTrue(sheet.network_help_hint.text())
        self.assertEqual(sheet.address.accessibleName(), "Address of the other computer")
        self.assertTrue(sheet.network_help.isHidden())
        sheet.network_help_button.click()
        self.assertFalse(sheet.network_help.isHidden())
        help_text = sheet.network_help.text().lower()
        for explanation in ("ethernet", "hotspot", "subnet", "gateway", "vpn", "nat", "static", "firewall"):
            self.assertIn(explanation, help_text)
        self.assertIn(str(self.service.tcp_port), help_text)
        self.assertIn("24820", help_text)
        sheet.network_help_button.click()
        self.assertTrue(sheet.network_help.isHidden())

    def test_hosting_unavailable_disables_show_code_until_the_error_clears(self):
        sheet = self.window.sheet
        sheet.say_host("Pairing is not available: this PC's settings could not be read.", "note-fault")
        self.assertFalse(sheet.show_button.isEnabled())
        sheet.say_host("", "note")
        self.assertTrue(sheet.show_button.isEnabled())

    def test_host_shows_the_direct_ethernet_address_alongside_the_preferred_address_privately(self):
        self.window._pairing_address = lambda: "192.0.2.9"
        with mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.9", "192.0.2.37"]):
            self.show_code()
            shown = self.window.sheet.address_note.text()
            self.assertIn("192.0.2.9", shown)
            self.assertIn("Other addresses:", shown)
            self.assertIn("192.0.2.37", shown)
            self.assertIn(str(self.service.tcp_port), shown)
            self.window._config.hide_addresses = True
            self.window._refresh_pairing()
            hidden = self.window.sheet.address_note.text()
            self.assertEqual(hidden, "Addresses hidden")
            self.assertNotIn("192.0.2.9", hidden)
            self.assertNotIn("192.0.2.37", hidden)
            self.window._config.hide_addresses = False
            self.window._refresh_pairing()
            self.assertIn("192.0.2.37", self.window.sheet.address_note.text())

    def test_phone_pairing_is_owned_by_mobile_not_the_computer_list(self):
        self.assertTrue(self.window.machines.pair_phone_button.isHidden())
        self.window._select_page("mobile")
        self.assertFalse(self.window.mobile_page.pair_button.isHidden())
        self.window.mobile_page.pair_button.click()
        self.app.processEvents()
        self.assertEqual(self.window._page, "mobile")
        self.assertEqual(self.window._pairing_owner, "phone")
        self.assertIs(self.window.pocket_pairing.parentWidget(), self.window.mobile_page.connection_module)
        self.assertIsNotNone(self.service.code)
        self.assertIn(self.service.code, self.window.pocket_pairing.manual.text())
        if qr_code.segno is not None:
            self.assertTrue(all(not qr.isHidden() for qr in self.window.pocket_pairing.qrs.values()))
        self.window.mobile_page.pair_button.click()
        self.assertIsNotNone(self.service.code, "Opening the same pairing surface must not renew or cancel its offer")
        self.window.pocket_pairing.cancel_button.click()
        self.assertIsNone(self.service.code)
        self.assertTrue(self.window.sheet.isHidden())
        self.assertEqual(self.window.mobile_page.pair_button.text(), "Pair a phone")

    def test_hiding_the_window_cancels_an_active_nearby_window(self):
        from PySide6.QtGui import QHideEvent

        self.service.begin_nearby()
        self.assertEqual(self.service.nearby_status["state"], "searching")
        self.window.hideEvent(QHideEvent())
        self.assertEqual(self.service.nearby_status["state"], "inactive")

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", False)
    def test_pairing_dialog_hides_the_qr_and_caption(self):
        from PySide6.QtGui import QImage

        self.window.sheet.show_code("482913", 60, "This PC's address: 192.0.2.20 · port 24821",
                                    [[True, False], [False, True]], "")
        self.app.processEvents()
        self.assertTrue(self.window.sheet.qr.isHidden())
        self.assertTrue(self.window.sheet.qr_caption.isHidden())
        self.window.sheet.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.sheet.resize(700, 720)
        self.window.sheet.show()
        self.app.processEvents()
        image = QImage(self.window.sheet.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        self.window.sheet.render(image)
        destination = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", "renders")) / "qt-pairing-dialog.png"
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.assertTrue(image.save(str(destination)), f"could not save {destination} ({image.width()}x{image.height()})")

    def test_hidden_address_keeps_the_qr_privacy_explanation_when_locked(self):
        self.window._config.hide_addresses = True
        with mock.patch.object(self.window, "_mobile_unlocked", return_value=False):
            self.show_code()
        self.app.processEvents()
        self.assertTrue(self.window.sheet.qr.isHidden())
        self.assertTrue(self.window.sheet.qr_caption.isVisible())
        self.assertIn("stays hidden while address privacy is on", self.window.sheet.qr_caption.text())

    def test_pairing_code_boxes_start_at_the_panel_left_edge(self):
        self.show_code()
        alignment = self.window.sheet.code_label.alignment()
        self.assertTrue(alignment & Qt.AlignmentFlag.AlignLeft)
        self.assertLessEqual(self.window.sheet.code_label.digit_cells()[0].left(), 1)
        self.assertLessEqual(self.window.sheet.code_label.digit_cells()[-1].right(),
                             self.window.sheet.code_label.width())
        self.assertEqual(self.window.sheet.code.width(), self.window.sheet.code.sizeHint().width())

    def test_all_pairing_digits_fit_in_the_window_at_its_minimum_width(self):
        window, sheet = self.window, self.window.sheet
        window.resize(window.minimumSize())
        with mock.patch.object(window, "_pairing_address", return_value="192.0.2.9"), \
                mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.9"]):
            self.show_code()
        sheet.code.setText("123456")
        scroll = sheet.parentWidget()
        while scroll is not None and not isinstance(scroll, QScrollArea):
            scroll = scroll.parentWidget()
        self.assertIsNotNone(scroll)
        viewport = scroll.viewport()
        for larger in (False, True):
            for widget in (sheet.code_label, sheet.code):
                with self.subTest(larger=larger, widget=type(widget).__name__):
                    if larger:
                        widget.setFont(theme.mono_font(widget.font().pixelSize() + 12))
                    self.app.processEvents()
                    self.assertEqual(window.width(), window.minimumWidth())
                    self.assertTrue(widget.isVisibleTo(window))
                    digits = widget.text().replace(" ", "")
                    self.assertEqual(len(digits), 6)
                    metrics = QFontMetricsF(widget.font())
                    origin = widget.mapTo(viewport, widget.rect().topLeft())
                    for digit, cell in zip(digits, widget.digit_cells()):
                        self.assertTrue(QRectF(widget.rect()).contains(cell), (widget.size(), cell))
                        self.assertGreaterEqual(origin.x() + cell.left(), 0)
                        self.assertLessEqual(origin.x() + cell.right(), viewport.width())
                        bounds = metrics.tightBoundingRect(digit)
                        baseline = cell.center() - bounds.center()
                        placed = bounds.translated(QPointF(round(baseline.x()), round(baseline.y())))
                        self.assertTrue(cell.contains(placed), (digit, cell, placed))

    def test_entered_code_ink_is_centred_in_the_code_box(self):
        from PySide6.QtGui import QImage

        code = self.window.sheet.code
        code.setFixedSize(240, 48)
        code.setText("408819")
        self.app.processEvents()
        image = QImage(code.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        code.render(image)
        contents = code.contentsRect().adjusted(4, 4, -4, -4)
        background = image.pixelColor(contents.left(), contents.top())
        ink = []
        for y in range(contents.top(), contents.bottom() + 1):
            for x in range(contents.left(), contents.right() + 1):
                colour = image.pixelColor(x, y)
                if (abs(colour.red() - background.red()) + abs(colour.green() - background.green())
                        + abs(colour.blue() - background.blue())) > 24:
                    ink.append((x, y))
        self.assertTrue(ink, "no code digits were rendered")
        left, right = min(x for x, _ in ink), max(x for x, _ in ink)
        top, bottom = min(y for _, y in ink), max(y for _, y in ink)
        ink_centre = ((left + right + 1) / 2, (top + bottom + 1) / 2)
        box_centre = (code.width() / 2, code.height() / 2)
        self.assertLessEqual(abs(ink_centre[0] - box_centre[0]), 1,
                             f"code digits are off-centre horizontally: {ink_centre} vs {box_centre}")
        self.assertLessEqual(abs(ink_centre[1] - box_centre[1]), 1,
                             f"code digits are off-centre vertically: {ink_centre} vs {box_centre}")

    def test_cancelling_the_code_puts_the_button_back_and_says_nothing(self):
        self.show_code()
        self.window._cancel_code()
        self.assertFalse(self.window.sheet.code_showing)
        self.assertEqual(self.window.sheet.host_note.text(), "")

    def test_closing_the_sheet_cancels_a_code_that_is_up(self):
        self.show_code()
        self.window._toggle_pairing_sheet()
        self.assertIsNone(self.service.code)

    def test_hiding_or_closing_the_window_cancels_only_its_hosted_code(self):
        for close in (False, True):
            with self.subTest(close=close):
                self.window.show()
                self.app.processEvents()
                self.assertIsNotNone(self.show_code())
                self.window.sheet.busy(True)
                if close:
                    self.window.close()
                else:
                    self.window.hide()
                self.assertIsNone(self.service.code)
                self.assertFalse(self.window.sheet.code_showing)
                self.assertTrue(self.window.sheet._working)
                self.window.show()
                self.app.processEvents()
                self.assertFalse(self.window.sheet.show_button.isHidden())
                self.assertTrue(self.window.sheet.cancel_button.isHidden())
                self.window.hide()

    def test_a_wrong_code_ends_the_code_and_says_so(self):
        self.show_code()
        host = self.service.host
        client = pairing.PairingClient(host.pair_id, "000000" if host.code != "000000" else "000001", "Test machine",
                                       b"\x01" * 16, version=pairing.PAIRING_V3, platform="macos", port=24820)
        host.handle(client.start(), "192.0.2.50")
        host.handle(client.abort(), "192.0.2.50")
        self.window._refresh_pairing()
        self.assertIsNone(self.service.code)
        self.assertEqual(self.window.sheet.host_note.text(), peerlist.host_outcome_text("refused", None))

    def test_a_machine_on_the_old_exchange_is_listed_as_older_and_chosen_at_once(self):
        old = {"name": "Old Mac", "address": "192.0.2.60", "port": 24820, "reply_port": 24821, "pair_id": "x",
               "pairing": 2, "platform": None}
        self.window.sheet.set_machines([old])
        button = self.window.sheet.group.buttons()[0]
        self.assertIn("Update Beamer on this computer", button.text())
        button.click()
        self.assertEqual(self.window.sheet.pair_note.text(),
                         peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_VERSION), "Old Mac"))

    STUDIO = {"name": "example-studio.example", "address": "192.0.2.22", "port": 24820, "reply_port": 24821,
              "pair_id": "first", "pairing": 3, "platform": "windows"}

    def test_one_machine_heard_on_two_interfaces_shows_each_row_s_address(self):
        twice = [self.STUDIO, dict(self.STUDIO, address="192.0.2.37", pair_id="second")]
        self.window.sheet.set_machines(twice, self.window._shown)
        self.assertEqual([button.text() for button in self.window.sheet.group.buttons()], [
            "example\u2011studio.example\nWindows\u00a0·\u00a0192.0.2.22\u00a0·\u00a0Code ready",
            "example\u2011studio.example\nWindows\u00a0·\u00a0192.0.2.37\u00a0·\u00a0Code ready",
        ])

    def test_a_lone_machine_s_row_is_as_it_was(self):
        self.window.sheet.set_machines([self.STUDIO], self.window._shown)
        self.assertEqual(self.window.sheet.group.buttons()[0].text(),
                         "example\u2011studio.example\nWindows\u00a0·\u00a0Code ready")

    def test_the_addresses_follow_hide_addresses(self):
        twice = [self.STUDIO, dict(self.STUDIO, address="192.0.2.37", pair_id="second")]
        self.window.sheet.set_machines(twice, self.window._shown)
        self.window._config.hide_addresses = True
        self.window.sheet.set_machines(twice, self.window._shown)
        texts = [button.text() for button in self.window.sheet.group.buttons()]
        self.assertEqual(len(texts), 2)
        self.assertFalse([text for text in texts if "192.0.2.22" in text or "192.0.2.37" in text], texts)

    def test_a_discovered_machine_name_that_is_an_address_follows_privacy_changes(self):
        named = dict(self.STUDIO, name="Desk 192.0.2.70")
        self.window.sheet.set_machines([named], self.window._shown)
        self.assertIn("192.0.2.70", self.window.sheet.group.buttons()[0].text())
        self.window._config.hide_addresses = True
        self.window.sheet.set_machines([named], self.window._shown)
        self.assertNotIn("192.0.2.70", self.window.sheet.group.buttons()[0].text())
        self.window._config.hide_addresses = False
        self.window.sheet.set_machines([named], self.window._shown)
        self.assertIn("192.0.2.70", self.window.sheet.group.buttons()[0].text())

    def test_pairing_columns_switch_between_private_names_and_pairing_addresses(self):
        sheet = self.window.sheet
        name = "pairing-fixture.example"
        machines = [dict(self.STUDIO, name=name, address="192.0.2.70"),
                    dict(self.STUDIO, name=name, address="192.0.2.71", pair_id="other")]
        self.service.machines = lambda: machines
        with mock.patch.object(self.window, "_pairing_address", return_value="192.0.2.72"), \
                mock.patch.object(pairing, "pairing_addresses", return_value=["192.0.2.72"]):
            self.show_code()
            for hidden in (False, True, False):
                with self.subTest(hidden=hidden):
                    self.window._set_hide_addresses(hidden)
                    sheet.set_machines(machines, self.window._shown)
                    self.assertEqual(len(sheet.group.buttons()), 2)
                    rows = [button.text() for button in sheet.group.buttons()]
                    accessible = [button.accessibleName() for button in sheet.group.buttons()]
                    caption = sheet.address_note.text()
                    for value in ("pairing\N{NON-BREAKING HYPHEN}fixture.example", "192.0.2.70", "192.0.2.71"):
                        self.assertEqual(value in "\n".join(rows + accessible), not hidden)
                    self.assertEqual("192.0.2.72" in caption, not hidden)
                    self.assertNotEqual(rows[0], rows[1])
                    self.assertTrue(all("\n" in button.text() for button in sheet.group.buttons()))
                    if not hidden:
                        self.assertTrue(all("pairing\N{NON-BREAKING HYPHEN}fixture.example" in button.text()
                                            for button in sheet.group.buttons()))

    def test_host_errors_hide_addresses_when_privacy_is_enabled(self):
        self.window._config.hide_addresses = True
        self.service.error = "Could not bind 192.0.2.70"
        self.window._show_code()
        shown = self.window.sheet.host_note.text()
        self.assertIn("Go back to choose another pairing method", shown)
        self.assertNotIn("192.0.2.70", shown)
        self.window._set_hide_addresses(False)
        self.assertEqual(shown, self.window.sheet.host_note.text())
        self.assertNotIn("192.0.2.70", self.window.sheet.host_note.text())

    def test_host_errors_hide_unknown_dns_names_as_well_as_addresses(self):
        self.window._config.hide_addresses = True
        self.service.error = "Could not bind 192.0.2.70 for pairing-fixture.example"
        private = self.window._shown(self.service.error)
        self.assertNotIn("192.0.2.70", private)
        self.assertNotIn("pairing-fixture.example", private)
        self.window._show_code()
        shown = self.window.sheet.host_note.text()
        self.assertNotIn("192.0.2.70", shown)
        self.assertNotIn("pairing-fixture.example", shown)

    def test_nearby_host_error_hides_the_real_hostname_and_ip(self):
        self.window._config.hide_addresses = True
        hostname = socket.gethostname()
        address = pairing._local_ipv4_addresses()[0]
        self.service.error = f"Could not bind {address} for {hostname}"
        self.window._start_nearby()
        shown = self.window.sheet.host_note.text()
        self.assertNotIn(hostname, shown)
        self.assertNotIn(address, shown)

    def test_host_error_hostname_does_not_break_at_its_hyphen(self):
        from PySide6.QtGui import QImage

        for width, height in ((982, 866), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.resize(width, height)
                self.window.sheet.say_host(
                    "Pairing is not available: pairing-fixture.example", "note-fault")
                self.app.processEvents()
                self.assertIn("pairing\u2011fixture.example", self.window.sheet.host_note.text())
                image = self.window.sheet.host_note.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 220)
                self.assertGreater(ink, 10, "the host error and hostname must paint at this window size")

    def test_older_machine_errors_hide_addresses_in_the_name(self):
        self.window._config.hide_addresses = True
        self.window._pick_machine(dict(self.STUDIO, name="Desk 192.0.2.70", pairing=2))
        self.assertNotIn("192.0.2.70", self.window.sheet.pair_note.text())
        self.window._set_hide_addresses(False)
        self.assertIn("192.0.2.70", self.window.sheet.pair_note.text())

    def test_only_a_machine_showing_a_code_is_listed(self):
        quiet = {"name": "Quiet", "address": "192.0.2.61", "port": 24820, "reply_port": 24821, "pair_id": None,
                 "pairing": 3, "platform": "macos"}
        self.window.sheet.set_machines([quiet])
        self.assertEqual(self.window.sheet.group.buttons(), [])
        self.assertFalse(self.window.sheet.none_heard.isHidden())

    def test_pair_waits_for_a_chosen_machine_or_an_address_and_six_digits(self):
        sheet = self.window.sheet
        self.assertFalse(sheet.pair_button.isEnabled())
        sheet.address.setText("192.0.2.70")
        sheet._typed_address("192.0.2.70")
        sheet._typed_code("482 913")
        self.assertEqual(sheet.code.text(), "482913")
        self.assertTrue(sheet.pair_button.isEnabled())

    def test_manual_address_is_plain_and_validates_before_pairing(self):
        sheet = self.window.sheet
        sheet.select_step("address")
        sheet._typed_code("482 913")
        self.assertEqual(sheet.address.inputMask(), "")
        for address in ("192.0.2.3", "studio", "studio-mac.local.", "büro.local",
                        "192. 0. 2. 3", "256.0.0.3", "-studio.local", "host:24820",
                        "https://studio.local"):
            with self.subTest(address=address):
                sheet.address.setText(address)
                sheet._typed_address(address)
                self.assertEqual(sheet.address.text(), address)
                self.assertEqual(sheet.pair_button.isEnabled(), address in (
                    "192.0.2.3", "studio", "studio-mac.local.", "büro.local"))

    def test_the_machine_pair_sends_is_the_one_last_heard_not_the_one_first_listed(self):
        first = {"name": "Mac", "address": "192.0.2.60", "port": 24820, "reply_port": 1, "pair_id": "old", "pairing": 3, "platform": "macos"}
        self.window.sheet.set_machines([first])
        self.window.sheet.group.buttons()[0].click()
        self.window.sheet.set_machines([dict(first, pair_id="new")])
        self.assertEqual(self.window.sheet.chosen_machine()["pair_id"], "new")

    def test_installed_and_portable_on_one_ip_keep_separate_selection(self):
        installed = dict(self.STUDIO, pair_id="installed")
        portable = dict(self.STUDIO, name="Studio (Portable)", port=53000,
                        reply_port=53001, pair_id="portable")
        sheet = self.window.sheet
        sheet.set_machines([installed, portable])
        sheet.group.buttons()[1].click()
        self.assertEqual(sheet.chosen_machine(), portable)
        refreshed = dict(portable, pair_id="new-portable")
        sheet.set_machines([dict(installed, pair_id="new-installed"), refreshed])
        self.assertEqual(sheet.chosen_machine(), refreshed)
        sheet.group.buttons()[0].click()
        self.assertEqual(sheet.chosen_machine()["pair_id"], "new-installed")

    def test_pair_stays_off_while_a_pairing_is_under_way(self):
        sheet = self.window.sheet
        sheet.address.setText("192.0.2.70")
        sheet._typed_address("192.0.2.70")
        sheet.code.setText("482913")
        sheet._typed_code("482913")
        self.assertTrue(sheet.pair_button.isEnabled())
        sheet.busy(True)
        sheet._typed_code("482913")
        self.assertFalse(sheet.pair_button.isEnabled())
        sheet.busy(False)
        self.assertTrue(sheet.pair_button.isEnabled())

    def test_a_pair_error_hides_an_address_when_addresses_are_hidden(self):
        self.window._config = kvm_bridge_win.default_config()
        self.window._config.hide_addresses = True
        self.window._pairing_target = "192.0.2.70"
        self.window._on_pair_finished(None, pairing.PairingError("no_answer"))
        self.assertNotIn("192.0.2.70", self.window.sheet.pair_note.text())

    def test_an_unreachable_typed_address_explains_the_route_and_firewall(self):
        self.window._pairing_target = "192.0.2.70"
        self.window._on_pair_finished(None, pairing.PairingError("no_answer"))
        text = self.window.sheet.pair_note.text()
        self.assertIn("192.0.2.70 could not be reached", text)
        for explanation in ("address", "route", "firewall", "code"):
            self.assertIn(explanation, text.lower())
        self.assertNotIn("same network", text.lower())
        self.assertFalse(self.window.sheet.pair_button.isEnabled())

    def test_a_failed_pairing_says_why_in_the_peers_name(self):
        self.window._pairing_target = "Studio"
        self.window._on_pair_finished(None, pairing.PairingError(pairing.ERROR_REFUSED))
        self.assertEqual(self.window.sheet.pair_note.text(),
                         peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_REFUSED), "Studio"))

    @unittest.skipIf(qr_code.segno is None, "segno is not installed")
    def test_the_code_shows_a_qr_only_for_paired_mobile_unless_addresses_are_hidden(self):
        self.window._code_address = "192.0.2.5"
        self.window._pairing_address = lambda: "192.0.2.5"
        self.show_code()
        self.assertFalse(self.window._mobile_unlocked())
        self.assertTrue(self.window.sheet.qr.isHidden())
        settings = app_config.load_settings(self.path)
        settings["peers"] = [peer(ID_B, "Pocket", TOKEN_B, "", platform="ios")]
        settings["peers"][0]["port"] = 0
        app_config.write_settings(self.path, settings)
        self.window._window_settings(force=True)
        self.assertTrue(self.window._mobile_unlocked())
        self.window._refresh_pairing()
        self.assertFalse(self.window.sheet.qr.isHidden())
        self.assertIn("192.0.2.5", self.window.sheet.address_note.text())
        self.window._config = kvm_bridge_win.default_config()
        self.window._config.hide_addresses = True
        self.window._refresh_pairing()
        self.assertTrue(self.window.sheet.qr.isHidden())
        self.assertNotIn("192.0.2.5", self.window.sheet.address_note.text())
        self.assertIn("address privacy", self.window.sheet.qr_caption.text())

    def computers_scroll(self):
        window = self.window
        return window.stack.widget(window._page_indexes["computers"])

    def test_pairing_sheet_has_its_own_card_above_the_paired_list(self):
        from PySide6.QtCore import QPoint
        window, sheet = self.window, self.window.sheet
        for size in ((640, 540), (984, 705), (1227, 800), (1840, 900)):
            with self.subTest(size=size):
                window.resize(*size)
                self.app.processEvents()
                self.assertFalse(window.machines.isAncestorOf(sheet))
                titles = [label.text() for label in self.computers_scroll().findChildren(QLabel)
                          if label.isVisibleTo(window) and label.text() in {"Computers", "Paired computers"}]
                self.assertEqual(sorted(titles), ["Computers", "Paired computers"])
                sheet_bottom = sheet.mapTo(window, QPoint(0, sheet.height())).y()
                self.assertLessEqual(sheet_bottom, window.machines.mapTo(window, QPoint()).y())

    def test_search_box_spans_the_content_column_it_starts_on(self):
        from PySide6.QtCore import QPoint
        window = self.window
        field = window.settings_filter.fields[0]
        for size in ((640, 540), (984, 705), (1227, 800), (1840, 900)):
            with self.subTest(size=size):
                window.resize(*size)
                self.app.processEvents()
                column = self.computers_scroll().column_fit.column
                self.assertEqual(field.mapTo(window, QPoint()).x(), column.mapTo(window, QPoint()).x())
                self.assertGreaterEqual(field.width(), min(column.width(), 420))
                self.assertLessEqual(field.width(), column.width())

    NEARBY_PEER = {"id": "machine-id", "nearby": "window-a", "name": "Studio Mac", "platform": "macos",
                   "address": "192.0.2.50"}

    def nearby(self, state, **extra):
        status = {"state": state, "seconds_left": 40, "peers": [], "peer": None, "sas": None,
                  "attempt": "attempt-1"}
        status.update(extra)
        self.window.sheet.set_nearby(status, self.window._shown)

    def minimum_window(self):
        from PySide6.QtCore import QSize
        self.window.resize(QSize(*self.MINIMUM))
        self.app.processEvents()

    MINIMUM = (640, 540)

    def assert_in_view(self, label, *widgets_):
        QTest.qWait(40)
        self.app.processEvents()
        viewport = self.computers_scroll().viewport()
        for widget in widgets_:
            with self.subTest(step=label, widget=widget.objectName() or type(widget).__name__):
                self.assertTrue(widget.isVisibleTo(self.window))
                rect = QRect(widget.mapTo(viewport, QPoint()), widget.size())
                self.assertTrue(viewport.rect().contains(rect), (label, rect, viewport.rect()))

    def qr_rows(self):
        return qr_code.modules("https://pair.example.invalid/p?a=192.0.2.9&p=24821&c=482913&k=" + "k" * 43)

    def test_each_pairing_step_keeps_back_and_its_action_inside_the_viewport_at_minimum(self):
        sheet = self.window.sheet
        self.minimum_window()
        sheet.select_step("choose")
        self.assert_in_view("choose", sheet.back_button, sheet.nearby_method_button, sheet.address_method_button)
        sheet.select_step("code")
        self.assert_in_view("code-empty", sheet.back_button, sheet.host_instructions, sheet.show_button,
                            sheet.entry_heading, sheet.code, sheet.pair_button)
        qr_rows = self.qr_rows() if qr_code.segno is not None else None
        sheet.show_code("482913", 60, "This PC's address: 192.0.2.9 · port 24821", qr_rows, "")
        if qr_rows is not None:
            self.window._reveal_pairing_span()
            self.assertFalse(sheet.qr.isHidden())
            self.assertTrue(sheet.qr.isVisibleTo(self.window))
            self.assertTrue(sheet.qr_caption.isVisibleTo(self.window))
            self.assertTrue(sheet.back_button.isVisibleTo(self.window))
            self.assertEqual(sheet.qr.width(), sheet.qr.height())
            self.assertEqual(sheet.qr.width() % len(qr_rows), 0)
        else:
            self.assertTrue(sheet.qr.isHidden())
            self.assert_in_view("code-no-qr", sheet.back_button, sheet.code_label, sheet.count_label,
                                sheet.address_note)
        sheet.hide_code()
        sheet.select_step("address")
        self.computers_scroll().ensureWidgetVisible(sheet.pair_button, 0, 0)
        self.assert_in_view("address-action", sheet.address, sheet.code, sheet.pair_button)
        self.computers_scroll().ensureWidgetVisible(sheet.back_button, 0, 0)
        self.assert_in_view("address-back", sheet.back_button)
        sheet.address.setText("192.0.2.9")
        sheet.code.setText("123456")
        sheet.say_pair("Beamer could not reach that address. Check the address and the firewall on the other computer.",
                       "note-fault")
        self.computers_scroll().ensureWidgetVisible(sheet.pair_note, 0, 0)
        self.assert_in_view("address-error-action", sheet.pair_button, sheet.pair_note)
        self.computers_scroll().ensureWidgetVisible(sheet.back_button, 0, 0)
        self.assert_in_view("address-error-back", sheet.back_button)
        sheet.say_pair("", "note")
        sheet.select_step("nearby")
        self.nearby("confirm", peers=[], peer=self.NEARBY_PEER, sas="0123456")
        self.assert_in_view("nearby-confirm", sheet.back_button, sheet.nearby_digits,
                            sheet.nearby_confirm, sheet.nearby_cancel)
        self.nearby("refused", peer=self.NEARBY_PEER)
        self.assert_in_view("nearby-refused", sheet.back_button, sheet.nearby_note)
        self.assertTrue(sheet.nearby_back_button.isHidden())


if __name__ == "__main__":
    unittest.main()
