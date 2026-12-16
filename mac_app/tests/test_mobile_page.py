from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

import AppKit
from Foundation import NSDate, NSRunLoop

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

from core import pairing, phone_layout, feature_flags
from core import desktop_shortcuts_wire as shortcuts_wire
import mobile_page
import settings_ledger
import theme
from core import mobile_access


def paired_settings(**settings):
    peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                              pairing._b64(bytes([3]) * 32), "", 100)
    return {"peers": [peer], **settings}

class FakeShortcutStore:
    def __init__(self):
        self.settings = {"mobile_ever_paired": True}
        self.saved = []

    def current(self):
        return self.settings

    def set_mobile_shortcuts(self, items):
        self.settings["mobile_shortcuts"] = shortcuts_wire.saved(self.settings.get("mobile_shortcuts"), items)
        self.saved.append(items)


class MobilePageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "PAIRING_QR_VISIBLE", True))
        enabled = patch.object(feature_flags, "PHONE_FEATURES", True)
        enabled.start()
        self.addCleanup(enabled.stop)

    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def make_page(self, width=1000, settings_store=None):
        if settings_store is None:
            settings_store = SimpleNamespace(current=lambda: paired_settings())
        page = mobile_page.MobilePage(SimpleNamespace(settings_store=settings_store))
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (width, 900)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        host = window.contentView()
        host.addSubview_(page.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            page.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
            page.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            page.view.trailingAnchor().constraintEqualToAnchor_(host.trailingAnchor()),
        ])
        host.layoutSubtreeIfNeeded()
        page.reflow()
        host.layoutSubtreeIfNeeded()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        return window, page

    @staticmethod
    def descendants(view):
        result = [view]
        for child in view.subviews():
            result.extend(MobilePageTests.descendants(child))
        return result

    @staticmethod
    def text_values(view):
        values = [str(view.stringValue())] if isinstance(view, AppKit.NSTextField) else []
        for child in view.subviews():
            values.extend(MobilePageTests.text_values(child))
        return values

    def test_download_stage_copy_and_address_link(self):
        window, page = self.make_page()
        self.assertIn("Use your phone as the trackpad and keyboard for this computer.",
                      self.text_values(page.download_layout.view))
        self.assertEqual(str(page.download_note.view.stringValue()),
                         "Pocket for iPhone and Android is in an invited test. Scan the code with your phone's camera to ask for a place.")
        self.assertEqual(str(page.download_address.view.accessibilityLabel()), "Address of Beamer Pocket")
        with patch.object(mobile_page, "_open_url") as open_url:
            page.download_address.view.performClick_(None)
        open_url.assert_called_once_with(mobile_access.DOWNLOAD_URL)
        self.assertFalse(window.isVisible())

    def test_download_qr_uses_the_same_destination_as_the_address(self):
        with patch.object(mobile_page.qr, "image", wraps=mobile_page.qr.image) as encode:
            window, page = self.make_page(settings_store=SimpleNamespace(current=lambda: {"peers": []}))
        self.addCleanup(window.close)
        encode.assert_any_call(mobile_access.DOWNLOAD_URL, mobile_page.QR_SIDE)
        self.assertIsNotNone(page.download_image.image())
        self.assertFalse(window.isVisible())

    def test_mobile_page_excludes_layout_editor_and_handles_legacy_layout_messages_without_error(self):
        window, page = self.make_page()
        for removed in ("canvas", "tabs", "rack", "library", "preview", "inspector", "footer", "context"):
            self.assertFalse(hasattr(page, removed), removed)
        capability_keys = tuple(item[0] for item in settings_ledger.CAPABILITIES["mobile"])
        self.assertEqual(capability_keys, ("phone-connection", "phone-zone", "desktop-shortcuts"))
        self.assertNotIn("phone-layout", capability_keys)

        request_id = "11111111-2222-4333-8444-555555555555"
        for kind in phone_layout.LEGACY_RESPONSE_TYPES:
            self.assertIsNone(page.handle_legacy_message("peer-1", {"type": kind, "request_id": request_id}))
        for kind in phone_layout.LEGACY_REQUEST_TYPES:
            reply = page.handle_legacy_message("peer-1", {"type": kind, "request_id": request_id})
            self.assertEqual(reply["type"], "phone_layout_result")
            self.assertEqual(reply["status"], "unsupported")
        self.assertFalse(window.isVisible())

    def test_desktop_shortcuts_add_edit_reorder_delete_and_send(self):
        store = FakeShortcutStore()
        window, page = self.make_page(settings_store=store)
        sent = Mock()
        page.app.controller = SimpleNamespace(responder=SimpleNamespace(send_shortcuts=sent))
        self.assertIn("No shortcuts yet.", self.text_values(page.shortcuts_module.view))

        page._add_shortcut()
        page._shortcut_draft.update(name="Build", icon="terminal", key_name="", character="b")
        page._save_shortcut()
        self.assertIsNone(page._shortcut_draft)
        doc = store.settings["mobile_shortcuts"]
        self.assertEqual(doc["revision"], 1)
        self.assertEqual(doc["shortcuts"][0]["chord"], {"key": "b", "modifiers": ["primary"]})
        sent.assert_called_once_with()
        self.assertTrue(any("Cmd+B" in text for text in self.text_values(page.shortcuts_module.view)))

        page._add_shortcut()
        page._shortcut_draft.update(name="Refresh", icon="arrow", key_name="f5", modifiers=[])
        page._save_shortcut()
        first, second = (item["id"] for item in store.settings["mobile_shortcuts"]["shortcuts"])
        page._move_shortcut(1, -1)
        self.assertEqual([i["id"] for i in store.settings["mobile_shortcuts"]["shortcuts"]], [second, first])

        page._edit_shortcut(first)
        self.assertEqual(page._shortcut_draft["character"], "b")
        page._shortcut_draft["name"] = "Compile"
        page._save_shortcut()
        self.assertEqual(store.settings["mobile_shortcuts"]["shortcuts"][1]["name"], "Compile")

        page._delete_shortcut(second)
        page._delete_shortcut(first)
        self.assertEqual(store.settings["mobile_shortcuts"]["shortcuts"], [])
        self.assertEqual(store.settings["mobile_shortcuts"]["revision"], 6)
        self.assertEqual(sent.call_count, 6)
        self.assertFalse(window.isVisible())

    def test_desktop_shortcut_editor_reports_invalid_input_without_saving(self):
        store = FakeShortcutStore()
        window, page = self.make_page(settings_store=store)
        page._add_shortcut()
        page._save_shortcut()
        self.assertIsNotNone(page._shortcut_draft)
        self.assertTrue(page._shortcut_error)
        self.assertEqual(store.saved, [])
        page._set_draft(icon="star")
        self.assertEqual(page._shortcut_error, "")
        page._cancel_shortcut()
        self.assertIsNone(page._shortcut_draft)

    def test_open_shortcut_editor_keeps_draft_and_symbols_when_resized(self):
        window, page = self.make_page(settings_store=FakeShortcutStore())
        page._add_shortcut()
        page._shortcut_draft.update(name="Build", icon="terminal", character="b")
        page._render_shortcuts()
        draft = page._shortcut_draft
        labels = {mobile_page.tr(value) for value in mobile_page.SYMBOL_NAMES.values()}
        for width, rows in ((1000, 4), (600, 8), (1000, 4)):
            with self.subTest(width=width):
                window.setContentSize_((width, 900))
                window.contentView().layoutSubtreeIfNeeded()
                page.reflow()
                window.contentView().layoutSubtreeIfNeeded()
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
                window.contentView().layoutSubtreeIfNeeded()
                body = page.shortcuts_module.body
                buttons = [view for view in self.descendants(body)
                           if isinstance(view, AppKit.NSButton) and str(view.accessibilityLabel()) in labels]
                self.assertEqual(len(buttons), 16)
                widths = dict(host=window.contentView().bounds().size.width,
                              page=page.view.bounds().size.width,
                              module=page.shortcuts_module.view.bounds().size.width,
                              body=body.bounds().size.width,
                              grid=buttons[0].superview().bounds().size.width)
                self.assertAlmostEqual(widths['host'], width, delta=1, msg=str(widths))
                self.assertAlmostEqual(widths['page'], widths['host'], delta=1, msg=str(widths))
                self.assertAlmostEqual(widths['module'], widths['page'], delta=1, msg=str(widths))
                self.assertAlmostEqual(widths['body'], widths['module'] - 32, delta=1, msg=str(widths))
                self.assertAlmostEqual(widths['grid'], widths['body'] - 2, delta=1, msg=str(widths))
                frame_rects = [view.convertRect_toView_(view.bounds(), body) for view in buttons]
                rects = [view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), body)
                         for view in buttons]
                self.assertEqual(len({round(rect.origin.y, 1) for rect in rects}), rows,
                                 str((body.bounds(), [(rect.origin.x, rect.origin.y, rect.size.width) for rect in rects])))
                columns = 16 // rows
                cell_width = (widths['grid'] - (columns - 1)) / columns
                for rect in rects:
                    self.assertAlmostEqual(rect.size.width, cell_width, delta=1, msg=str(widths))
                for rect in frame_rects:
                    self.assertGreaterEqual(rect.origin.x, -1)
                    self.assertLessEqual(rect.origin.x + rect.size.width, body.bounds().size.width + 1)
                self.assertIs(page._shortcut_draft, draft)
                self.assertEqual(draft['name'], 'Build')
                self.assertEqual(draft['icon'], 'terminal')
                self.assertEqual(draft['character'], 'b')
                self.assertEqual(draft['modifiers'], ['primary'])
        self.assertFalse(window.isVisible())

    def test_pairing_expiry_replaces_native_cards_and_removes_manual_code(self):
        window, page = self.make_page()
        offer = "beamer://pair?host=192.0.2.10&port=24821&code=123456&k=AAECAwQFBgcICQoLDA0ODw"
        urls = {platform: pairing.pocket_qr_text(offer, platform) for platform in ("ios", "android")}
        service = SimpleNamespace(begin_pairing=Mock(), code="123456", seconds_left=1,
                                  outcome=None, pocket_qr_texts=lambda: urls)
        page.app.panel = SimpleNamespace(service=service, stop_showing=Mock())
        page.app.refresh_activity_handler = Mock()
        page.open_pairing()
        self.assertEqual(page.pairing_status.text, "Pairing codes expire in 1 second.")
        service.seconds_left = 2
        page.refresh()
        self.assertEqual(page.pairing_status.text, "Pairing codes expire in 2 seconds.")
        self.assertIn("123456", page.pairing_manual.text)
        page.app.refresh_activity_handler.assert_called_once_with(visible=True)
        service.code, service.seconds_left, service.outcome = None, 0, "expired"
        page.refresh()
        self.assertFalse(page.pairing.live)
        self.assertIn("expired", page.pairing_status.text.lower())
        self.assertNotIn("123456", page.pairing_manual.text)
        self.assertIsNone(page._pairing_signature)
        service.begin_pairing.assert_called_once()
        self.assertFalse(window.isVisible())

    def test_phone_zone_size_and_value_driven_preview_remain_available_while_off(self):
        config = {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"}

        class Store:
            def current(self):
                return paired_settings(phone_zone=dict(config))

            def set_phone_zone(self, value):
                config.update(value)

        store = Store()
        screens = [{"id": "primary", "name": "Built-in Display", "rect": (0, 0, 1440, 900),
                    "primary": True, "hardware_id": "mac:test"}]
        with patch("phone_zone_mac.displays", return_value=screens):
            window, page = self.make_page(settings_store=store)
            controls = MobilePageTests.descendants(page.phone_zone_module.view)
            texts = MobilePageTests.text_values(page.phone_zone_module.view)
            self.assertIn("Drag files onto a strip at the edge of your screen to send them to your phone.", texts)
            self.assertIn("Where the strip sits on your screen", texts)
            self.assertIn("Off · standard strip, right centre of the primary screen", texts)
            self.assertNotIn("Phone zone", texts)
            self.assertFalse(any("logical pixels" in text for text in texts))
            self.assertFalse(any("Changing size does not enable it" in text for text in texts))
            preview = next(view for view in controls if getattr(view, "accessibilityLabel", lambda: None)() ==
                           "Phone zone preview, off, 192 by 72 logical pixels")
            self.assertIsNotNone(preview)
            popups = {view.identifier(): view for view in controls if isinstance(view, AppKit.NSPopUpButton)}
            self.assertFalse(popups["mobile-screen"].isEnabled())
            self.assertFalse(popups["mobile-position"].isEnabled())
            self.assertTrue(popups["mobile-size"].isEnabled())

            popups["mobile-size"].selectItemAtIndex_(3)
            popups["mobile-size"].target().fire_(popups["mobile-size"])
            self.assertEqual(config["size"], "xlarge")
            self.assertFalse(config["enabled"])
            controls = MobilePageTests.descendants(page.phone_zone_module.view)
            preview = next(view for view in controls if getattr(view, "accessibilityLabel", lambda: None)() ==
                           "Phone zone preview, off, 480 by 192 logical pixels")
            self.assertIsNotNone(preview)

            page._phone_zone_enable_changed(True)
            controls = MobilePageTests.descendants(page.phone_zone_module.view)
            texts = MobilePageTests.text_values(page.phone_zone_module.view)
            self.assertIn("On · extra large strip, right centre of the primary screen", texts)
            popups = {view.identifier(): view for view in controls if isinstance(view, AppKit.NSPopUpButton)}
            self.assertTrue(popups["mobile-screen"].isEnabled())
            self.assertTrue(popups["mobile-position"].isEnabled())
            self.assertTrue(config["enabled"])
            self.assertFalse(window.isVisible())

    def test_first_pairing_disables_phone_zone_controls_until_unlocked(self):
        raw = {"mobile_ever_paired": False}
        window, page = self.make_page(settings_store=SimpleNamespace(current=lambda: raw))
        for view in self.descendants(page.phone_zone_module.view):
            if isinstance(view, AppKit.NSTextField) and not view.isEditable():
                continue
            if isinstance(view, AppKit.NSControl):
                if isinstance(view, AppKit.NSButton) and str(view.title()) == "Pair a phone":
                    continue
                self.assertFalse(view.isEnabled(), str(view.accessibilityLabel()))
        self.assertFalse(window.isVisible())

    def test_the_mobile_page_never_sends_the_reader_to_itself(self):
        window, page = self.make_page(settings_store=SimpleNamespace(current=lambda: {"mobile_ever_paired": False}))
        texts = self.text_values(page.view)
        titles = [str(view.title()) for view in self.descendants(page.view) if isinstance(view, AppKit.NSButton)]
        self.assertFalse([text for text in texts if "Open Mobile" in text])
        self.assertNotIn("Open Mobile", titles)
        self.assertIn("Pair a phone", titles)
        self.assertFalse(page.pair_row.isHidden())
        self.assertTrue(page.zone_section.view.isHidden())
        self.assertFalse(window.isVisible())

    def test_unpaired_pair_row_sits_inside_its_card_and_is_said_once(self):
        for width in (1000, 640, 1000):
            window, page = self.make_page(width=width, settings_store=SimpleNamespace(current=lambda: {"mobile_ever_paired": False}))
            page.refresh()
            window.contentView().layoutSubtreeIfNeeded()
            card = page.phones_section.view
            button = page.pair_button.view.convertRect_toView_(page.pair_button.view.bounds(), card)
            bounds = card.bounds()
            self.assertGreaterEqual(button.origin.x, 8, width)
            self.assertGreaterEqual(button.origin.y, 4, width)
            self.assertLessEqual(button.origin.y + button.size.height, bounds.size.height - 4, width)
            self.assertIs(page.pair_row.superview(), page.phones_section.body)
            said = [text for text in self.text_values(page.view) if text == "Once Pocket is on your phone, pair it here."]
            self.assertEqual(len(said), 1)
            self.assertFalse(window.isVisible())
            window.close()

    def test_current_phone_unlocks_controls_and_last_removal_locks_them(self):
        raw = {"mobile_ever_paired": True, "peers": []}
        window, page = self.make_page(settings_store=SimpleNamespace(current=lambda: raw))
        self.assertFalse(page.mobile_unlocked)
        raw["peers"] = paired_settings()["peers"]
        page.refresh()
        controls = self.descendants(page.phone_zone_module.view)
        size = next(view for view in controls if view.identifier() == "mobile-size")
        self.assertTrue(size.isEnabled())
        page.refresh()
        self.assertTrue(page.mobile_unlocked)
        # Show the QR to the app until paired, then the phone's options.
        self.assertTrue(page.download_view.isHidden())
        self.assertFalse(page.zone_section.view.isHidden())
        raw["peers"] = []
        page.refresh()
        self.assertFalse(page.mobile_unlocked)
        self.assertFalse(page.download_view.isHidden())
        self.assertTrue(page.zone_section.view.isHidden())
        self.assertFalse(window.isVisible())

    def test_grouped_size_policy_survives_cold_refresh_toggle_and_trust_changes(self):
        config = {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"}
        raw = paired_settings(phone_zone=config)
        store = SimpleNamespace(current=lambda: raw, set_phone_zone=lambda value: config.update(value))
        window, page = self.make_page(settings_store=store)
        self.addCleanup(window.close)
        page.grouped()
        size = page.phone_zone_size
        for enabled in (False, True, False):
            config["enabled"] = enabled
            page.refresh()
            self.assertIs(page.phone_zone_size, size)
            self.assertTrue(size.isEnabled())
            self.assertEqual(page.phone_zone_screen.isEnabled(), enabled)
            self.assertEqual(page.phone_zone_position.isEnabled(), enabled)
        size.selectItemAtIndex_(3)
        size.target().fire_(size)
        self.assertEqual(config["size"], "xlarge")
        self.assertFalse(config["enabled"])
        raw["peers"] = []
        page.refresh()
        self.assertFalse(size.isEnabled())
        raw["peers"] = paired_settings()["peers"]
        page.refresh()
        self.assertTrue(size.isEnabled())
        self.assertFalse(page.phone_zone_screen.isEnabled())
        self.assertFalse(page.phone_zone_position.isEnabled())
        self.assertEqual(size.mobile_keys[size.indexOfSelectedItem()], "xlarge")
        self.assertFalse(window.isVisible())

    def test_cards_use_both_platforms_without_renewing_and_leave_cancels(self):
        window, page = self.make_page(width=640)
        inner = pairing.qr_text("192.0.2.10", 9876, "123456", b"x" * 16)
        service = SimpleNamespace(begin_pairing=Mock(), cancel_pairing=Mock(), code="123456",
                                  seconds_left=60, outcome=None, qr_text=Mock(return_value=inner))
        service.pocket_qr_texts = lambda: pairing.PairingService.pocket_qr_texts(service)
        page.app.panel = SimpleNamespace(service=service, stop_showing=Mock())
        page.open_pairing()
        self.assertEqual({platform: label.stringValue() for platform, label in page.pairing_labels.items()},
                         {"ios": mobile_page.tr("iPhone and iPad"), "android": mobile_page.tr("Android")})
        for _ in range(2):
            page.refresh()
            page.reflow()
        service.begin_pairing.assert_called_once_with()
        self.assertEqual(set(dict(page._pairing_signature)), {"ios", "android"})
        for image in page.pairing_images.values():
            self.assertIsNotNone(image.image())
        self.assertEqual(page.pairing_cards.orientation(), AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        page.view.setFrameSize_((400, 900))
        page.pairing_module.view.setFrameSize_((400, 900))
        page.reflow()
        self.assertEqual(page.pairing_cards.orientation(), AppKit.NSUserInterfaceLayoutOrientationVertical)
        page.deactivate()
        service.cancel_pairing.assert_called_once_with()
        self.assertFalse(window.isVisible())

    def test_mobile_modules_reflow_without_horizontal_overflow(self):
        for window_width in (640, 1024, 1280):
            width = window_width - (150 if window_width == 640 else 180) - 65
            for appearance in (True, False):
                with self.subTest(window_width=window_width, dark=appearance):
                    theme.set_dark(appearance)
                    window, page = self.make_page(width)
                    self.assertAlmostEqual(page.view.frame().size.width, width, delta=1)
                    for module in (page.pairing_module, page.phone_zone_module):
                        if not module.view.isHidden():
                            frame = module.view.convertRect_toView_(module.view.bounds(), page.view)
                            self.assertGreaterEqual(frame.origin.x, -1)
                            self.assertLessEqual(frame.origin.x + frame.size.width, width + 1)
                    self.assertFalse(window.isVisible())
        theme.set_dark(True)


if __name__ == "__main__":
    unittest.main()
