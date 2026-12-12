import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel, QWidget

from core import mobile_access, phone_layout
from core.tests.phone_features import phone_features
from core.i18n import tr
import mobile_page
import pages_win
import qr_code
from mobile_page import MobilePage
import theme


class Controller:
    def __init__(self, screen="drawer"):
        self.calls = []
        self.state = {
            "devices": [{"id": "phone-1", "name": "Pixel 9", "platform": "android", "connected": True, "supported": True}],
            "selected_device_id": "phone-1",
            "screen": screen,
        }

    def snapshot(self):
        return dict(self.state)

    def pair(self):
        self.calls.append(("pair",))


class MobilePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))
        cls.app.setStyleSheet(theme.stylesheet())

    def test_mobile_page_purpose_fits_one_line_at_minimum_content_width(self):
        from PySide6.QtWidgets import QLabel

        purpose = QLabel(tr(dict((key, text) for key, _title, text in pages_win.PAGES)["mobile"]))
        purpose.setFont(theme.font(13))
        purpose.setWordWrap(True)
        purpose.setFixedWidth(560)
        purpose.adjustSize()
        self.assertLessEqual(purpose.height(), purpose.fontMetrics().lineSpacing())

    def test_pocket_download_copy_and_keyboard_reachable_address_link(self):
        options = QWidget()
        options.refresh = lambda: None
        page = mobile_page.MobileAccessPage(options, lambda: False)
        self.addCleanup(page.deleteLater)
        page.resize(640, 400)
        page.show()
        self.app.processEvents()
        labels = {label.accessibleName(): label for label in page.findChildren(QLabel)}
        visible = [label.text() for label in page.findChildren(QLabel)]
        self.assertIn('Use your phone as the trackpad and keyboard for this computer.', visible)
        self.assertIn("Pocket for iPhone and Android is in an invited test. Scan the code with your phone's camera to ask for a place.", visible)
        address = labels['Address of Beamer Pocket']
        self.assertNotEqual(address.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertTrue(address.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        with mock.patch.object(mobile_page, '_open_url') as open_url:
            QTest.mouseClick(address, Qt.MouseButton.LeftButton,
                             pos=QPoint(5, address.rect().center().y()))
        open_url.assert_called_once_with(mobile_access.DOWNLOAD_URL)
    def test_download_qr_encodes_the_invitation_destination(self):
        with mock.patch.object(qr_code, "modules", wraps=qr_code.modules) as encode:
            options = QWidget()
            options.refresh = lambda: None
            page = mobile_page.MobileAccessPage(options, lambda: False)
        self.addCleanup(page.deleteLater)
        encode.assert_any_call(mobile_access.DOWNLOAD_URL)
        self.assertTrue(page.qr._rows)
        self.assertIn(mobile_access.DOWNLOAD_URL, page.qr.accessibleDescription())

    def setUp(self):
        self.controller = Controller()
        self.unlocked = True
        self.zone_changes = []
        self.zone = {
            "config": {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"},
            "displays": [
                {"id": "primary", "name": "Primary display"},
                {"id": "1920x1080@1920,0", "name": "Display 2 (1920×1080)"},
            ],
            "supported": True,
            "fallback": False,
        }
        self.page = MobilePage(
            self.controller,
            phone_zone_state=lambda: self.zone,
            update_phone_zone=lambda **changes: self.zone_changes.append(changes),
            has_paired=lambda: self.unlocked,
        )
        self.page.resize(1100, 760)
        self.page.show()
        self.app.processEvents()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_mobile_page_excludes_layout_editor_and_handles_legacy_layout_messages_without_error(self):
        for removed in (
            "profile_module", "device", "profile", "library",
            "canvas", "inspector", "tabs", "apply_button", "undo_button",
            "cancel_button", "conflicts", "receipt",
        ):
            self.assertFalse(hasattr(self.page, removed), removed)

        request_id = "11111111-2222-4333-8444-555555555555"
        for kind in phone_layout.LEGACY_RESPONSE_TYPES:
            self.assertIsNone(self.page.handle_legacy_message("peer-1", {"type": kind, "request_id": request_id}))
        for kind in phone_layout.LEGACY_REQUEST_TYPES:
            reply = self.page.handle_legacy_message("peer-1", {"type": kind, "request_id": request_id})
            self.assertEqual(reply["type"], "phone_layout_result")
            self.assertEqual(reply["status"], "unsupported")

    def test_pair_action_and_unlock_gate_control_phone_zone_availability(self):
        self.unlocked = False
        self.page.refresh()
        self.assertFalse(self.page.phone_zone_module.isEnabled())
        self.assertFalse(self.page.unlock_note.isHidden())
        self.assertTrue(self.page.pair_button.isEnabled())
        self.page.pair_button.click()
        self.assertEqual(self.controller.calls, [("pair",)])

        self.unlocked = True
        self.page.refresh()
        self.assertTrue(self.page.phone_zone_module.isEnabled())
        self.assertTrue(self.page.unlock_note.isHidden())

    def test_download_code_shows_until_a_phone_is_paired(self):
        # Show the QR to the app until paired, then the phone's options.
        options = QWidget()
        options.refresh = lambda: None
        paired = [False]
        page = mobile_page.MobileAccessPage(options, lambda: paired[0])
        self.addCleanup(page.deleteLater)
        page.refresh()
        self.assertFalse(page.download.isHidden())
        paired[0] = True
        page.refresh()
        self.assertTrue(page.download.isHidden())
        paired[0] = False
        page.refresh()
        self.assertFalse(page.download.isHidden())

    def test_unlock_note_does_not_send_the_reader_to_the_page_they_are_on(self):
        self.assertNotIn("Open Mobile", self.page.unlock_note.text())

    def test_the_paired_phones_module_never_sends_the_reader_to_the_page_they_are_on(self):
        import machines_win
        from PySide6.QtWidgets import QWidget
        callbacks = [lambda *_args: None for _ in range(6)]
        module = machines_win.MachinesModule(*callbacks, on_desktop_context=lambda *_args: None, peer_kind="phone")
        module.show()
        module.set_peers([])
        words = []
        for widget in [module, *module.findChildren(QWidget)]:
            words.append(widget.accessibleDescription())
            words.append(widget.toolTip())
            if hasattr(widget, "text"):
                words.append(widget.text())
        self.assertFalse([text for text in words if "Open Mobile" in text])
        module.close()

    def test_phone_zone_intro_makes_no_promise_where_the_desktop_has_no_strip(self):
        self.zone["supported"] = False
        self.page.refresh()
        self.assertEqual(self.page.phone_zone_intro.text(),
                         'This computer cannot show a drop strip. Use Transfers to send to your phone.')
        self.zone["supported"] = True
        self.page.refresh()
        self.assertTrue(self.page.phone_zone_intro.text().startswith("Drag files onto a strip"))

    def test_phone_zone_copy_uses_plain_words(self):
        self.assertEqual(
            self.page.phone_zone_intro.text(),
            "Drag files onto a strip at the edge of your screen to send them to your phone.",
        )
        self.assertEqual(self.page.phone_zone_preview_label.text(), "Where the strip sits on your screen")
        self.assertEqual(self.page.phone_zone_position.currentText(), "Right centre")
        self.assertEqual(self.page.phone_zone_note.text(), "Off · standard strip, right centre of the primary screen")
        self.assertTrue(self.page.phone_zone_fallback_note.isHidden())
        self.zone["fallback"] = True
        self.zone["config"]["screen_id"] = "qt:missing"
        self.page.refresh()
        self.assertFalse(self.page.phone_zone_fallback_note.isHidden())
        self.assertEqual(self.page.phone_zone_fallback_note.text(), "Screen unavailable — using primary")

    def test_phone_zone_controls_and_fallback_status(self):
        self.page.phone_zone_enabled.setChecked(True)
        self.assertEqual(self.zone_changes[-1], {"enabled": True})
        self.page.phone_zone_position.setCurrentIndex(self.page.phone_zone_position.findData("top_left"))
        self.assertEqual(self.zone_changes[-1], {"position": "top_left"})
        self.page.phone_zone_size.setCurrentIndex(self.page.phone_zone_size.findData("large"))
        self.assertEqual(self.zone_changes[-1], {"size": "large"})

        self.zone["fallback"] = True
        self.zone["config"]["screen_id"] = "missing"
        self.page.refresh()
        self.assertIn("Screen unavailable", self.page.phone_zone_fallback_note.text())

        self.zone["supported"] = False
        self.page.refresh()
        self.assertFalse(self.page.phone_zone_enabled.isEnabled())
        self.assertFalse(self.page.phone_zone_preview.isVisibleTo(self.page))
        self.assertIn("Use Transfers", self.page.phone_zone_note.text())

    def test_grouped_size_stays_available_while_off_and_refreshes_without_changing_saved_values(self):
        def update(**changes):
            self.zone_changes.append(changes)
            self.zone["config"].update(changes)

        self.page._update_phone_zone = update
        self.page.grouped()
        size = self.page.phone_zone_size
        for enabled in (False, True, False):
            self.zone["config"]["enabled"] = enabled
            self.page.refresh()
            self.assertTrue(size.isEnabled())
            self.assertEqual(self.page.phone_zone_screen.isEnabled(), enabled)
            self.assertEqual(self.page.phone_zone_position.isEnabled(), enabled)
        size.setCurrentIndex(size.findData("large"))
        self.assertEqual(self.zone_changes, [{"size": "large"}])
        self.assertEqual(size.currentData(), "large")
        self.assertEqual(self.zone["config"]["size"], "large")
        self.assertFalse(self.zone["config"]["enabled"])
        self.unlocked = False
        self.page.refresh()
        self.assertFalse(size.isEnabled())
        self.unlocked = True
        self.page.refresh()
        self.assertTrue(size.isEnabled())
        self.assertFalse(self.page.phone_zone_screen.isEnabled())
        self.assertFalse(self.page.phone_zone_position.isEnabled())
        self.assertEqual(size.currentData(), "large")
        self.assertEqual(self.zone["config"]["size"], "large")

    def test_connection_and_phone_zone_adapt_cleanly_across_widths(self):
        self.unlocked = False
        self.page.refresh()
        for width in (360, 720):
            self.page._adapt_zone_width(width)
            layout = self.page.zone_controls_layout
            for row, (name, control) in enumerate(self.page.zone_control_rows, 1):
                setting = layout.itemAt(row).widget()
                self.assertIs(setting.heading, name)
                self.assertIs(setting.control, control)
                self.assertTrue(setting.isAncestorOf(control))


if __name__ == "__main__":
    unittest.main()
