"""Native offscreen Mobile journey: the download stage until a phone is paired, the open deck once
one is, and the stage again after the last removal, with synthetic accepted pairing and real saved
removal."""

import copy
import json
import os
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests.test_window_geometry import offscreen_control_window, kvm_bridge_app
from mac_app.tests.design_offscreen import settle
from mac_app.tests.test_click_focus import mouse
from core import mobile_access, pairing
from core.tests.phone_features import phone_features
import settings_store

AppKit = kvm_bridge_app.AppKit
theme = kvm_bridge_app.theme
widgets = kvm_bridge_app.widgets


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


def visible(view):
    while view is not None:
        if view.isHidden():
            return False
        view = view.superview()
    return True


class MobileAccessPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def click(self, control, view):
        self.assertTrue(visible(view))
        view.scrollRectToVisible_(view.bounds())
        settle(control.window)
        if isinstance(view, AppKit.NSButton):
            view.performClick_(None)
        else:
            view.mouseDown_(mouse(control.window, view, AppKit.NSEventTypeLeftMouseDown))
            view.mouseUp_(mouse(control.window, view, AppKit.NSEventTypeLeftMouseUp))
        settle(control.window)
        self.assertFalse(control.window.isVisible())

    def find(self, root, label):
        controls = [view for view in walk(root) if visible(view)
                    and isinstance(view, (AppKit.NSControl, widgets.Pressable))
                    and not (isinstance(view, AppKit.NSTextField) and not view.isEditable())]
        found = next((view for view in controls if str(view.accessibilityLabel() or "") == label), None)
        self.assertIsNotNone(found, f"Missing visible {label!r}; labels: " + repr([
            str(view.accessibilityLabel()) for view in controls if view.accessibilityLabel()]))
        return found

    def words(self, root):
        return [str(view.stringValue()) for view in walk(root)
                if visible(view) and isinstance(view, AppKit.NSTextField) and str(view.stringValue())]

    def render(self, control, name):
        root = control.window.contentView()
        root.layoutSubtreeIfNeeded()
        rep = root.bitmapImageRepForCachingDisplayInRect_(root.bounds())
        self.assertIsNotNone(rep)
        root.cacheDisplayInRect_toBitmapImageRep_(root.bounds(), rep)
        self.assertGreater(rep.pixelsWide(), 0)
        self.assertGreater(rep.pixelsHigh(), 0)
        output = os.environ.get("BEAMER_MOBILE_RENDER_DIR")
        if output:
            path = Path(output) / (name + ".png")
            path.parent.mkdir(parents=True, exist_ok=True)
            self.assertTrue(rep.representationUsingType_properties_(
                AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True))
        self.assertFalse(control.window.isVisible())

    def assert_download_stage(self, control):
        """Unpaired: the title, the stage with the one QR, and Pair a phone; no deck."""
        page = control.pages["mobile"]
        workbench = control.mobile_workbench
        self.assertFalse(workbench.mobile_unlocked)
        self.assertTrue(visible(control.page_titles["mobile"].view))
        self.assertTrue(visible(workbench.download_view))
        self.assertFalse(visible(workbench.phones_section.head))
        self.assertFalse(visible(workbench.zone_section.view))
        self.assertFalse(visible(workbench.pairing_module.view))
        self.assertTrue(visible(workbench.pair_row))
        self.assertEqual(workbench.pair_button.title, "Pair a phone")
        words = self.words(page)
        self.assertIn("Get Beamer Pocket", words)
        self.assertIn("beamerapp.co.uk/pocket", words)
        self.assertIn("Once Pocket is on your phone, pair it here.", words)
        self.assertNotIn("Phones", words)
        for text in ("Desktop shortcuts", "No shortcuts yet.", "Add shortcut"):
            self.assertNotIn(text, words)
        images = [view for view in walk(page) if visible(view) and isinstance(view, AppKit.NSImageView)
                  and view.image() is not None]
        self.assertEqual(images, [workbench.download_image])
        clip = page.contentView()
        qr = workbench.download_image.convertRect_toView_(workbench.download_image.bounds(), clip)
        bounds = clip.bounds()
        self.assertAlmostEqual(qr.size.width, 176, delta=1)
        self.assertAlmostEqual(qr.size.height, 176, delta=1)
        self.assertGreaterEqual(qr.origin.x, bounds.origin.x - 1)
        self.assertLessEqual(qr.origin.x + qr.size.width, bounds.origin.x + bounds.size.width + 1)
        self.assertGreaterEqual(qr.origin.y, bounds.origin.y - 1)
        self.assertLessEqual(qr.origin.y + qr.size.height, bounds.origin.y + bounds.size.height + 1)
        self.assertFalse(workbench.pairing.live)
        # The stage was a column a third of the page wide, the address read
        # "beamerapp. co. uk/pocket" in a monospaced face, and Pair a phone sat in its own strip.
        address = workbench.download_address.view
        self.assertFalse(address.font().isFixedPitch())
        self.assertEqual(str(address.title()), "beamerapp.co.uk/pocket")
        words = address.convertRect_toView_(address.bounds(), clip)
        self.assertGreater(words.origin.x, qr.origin.x + qr.size.width)
        pair = workbench.pair_row.convertRect_toView_(workbench.pair_row.bounds(), clip)
        self.assertGreater(pair.origin.y, qr.origin.y + qr.size.height)
        if hasattr(workbench, '_grouped_panels'):
            card = workbench.phones_section.view
            self.assertTrue(workbench.download_view.isDescendantOf_(card))
            self.assertTrue(workbench.pair_row.isDescendantOf_(card))
        badges = [view for view in walk(page) if visible(view)
                  and str(view.accessibilityIdentifier() or "") == "alpha:page-mobile"]
        self.assertEqual(len(badges), 1)
        self.assertEqual(badges[0].accessibilityLabel(), "Beta")
        self.assertEqual(badges[0].superview(), control.page_titles["mobile"].view.superview())

    def make_control(self, width, dark):
        self.enterContext(phone_features())
        control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.settings_store._test_directory.cleanup)
        store = control.settings_store
        store.legacy_path = store.path.with_name("legacy.json")
        store.save_settings = settings_store.SettingsStore.save_settings.__get__(store)
        store.save_settings(copy.deepcopy(store.current()))
        # The geometry fixture's controller has a separate flat in-memory book; production uses
        # this SettingsStore book, so accepted phone trust and the panel must read the same peers.
        control.controller.book = store.book()
        control.controller._memory = None
        control.window.setAppearance_(theme.appearance_named(dark))
        control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
        settle(control.window)
        self.assertAlmostEqual(control.window.frame().size.width, width, delta=1)
        return control

    def test_preview_fills_its_card_and_tracks_each_setting(self):
        screens = [
            {"id": "primary", "name": "Primary", "rect": (0, 0, 1920, 1080), "primary": True},
            {"id": "wide", "name": "Wide", "rect": (1920, 0, 1920, 1200)},
            {"id": "portrait", "name": "Portrait", "rect": (3840, 0, 1080, 1920)},
        ]
        with mock.patch("phone_zone_mac.displays", return_value=screens):
            control = self.make_control(640, False)
            self.click(control, control.sidebar.rows["mobile"][1])
            peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                      pairing._b64(bytes([3]) * 32), "", 100)
            control.settings_store.add_peer(peer)
            control.peers_changed()
            workbench = control.mobile_workbench
            self.click(control, workbench.phone_zone_enabled.view)
            preview = workbench.phone_zone_preview

            def select(popup, value):
                self.assertTrue(popup.isEnabled())
                popup.selectItemAtIndex_(popup.mobile_keys.index(value))
                self.assertTrue(AppKit.NSApp.sendAction_to_from_(popup.action(), popup.target(), popup))
                settle(control.window)
                self.assertTrue(workbench.phone_zone_error.view.isHidden())

            def check(ratio):
                self.assertTrue(visible(preview))
                frame_width = preview.superview().bounds().size.width
                self.assertAlmostEqual(preview.bounds().size.width, frame_width, delta=1)
                (x, _, width, height), strip = preview.preview_rects()
                self.assertAlmostEqual(x, 1, delta=1)
                self.assertAlmostEqual(width, frame_width - 2, delta=2)
                self.assertAlmostEqual(width / height, ratio, places=2)
                return strip

            right = check(16 / 9)
            select(workbench.phone_zone_screen, "wide")
            wide = check(16 / 10)
            select(workbench.phone_zone_screen, "portrait")
            portrait = check(9 / 16)
            self.assertNotEqual(right, wide)
            self.assertNotEqual(wide, portrait)
            select(workbench.phone_zone_position, "left")
            left = check(9 / 16)
            self.assertLess(left[0], portrait[0])
            select(workbench.phone_zone_size, "xlarge")
            large = check(9 / 16)
            self.assertGreater(large[2], left[2])
            self.assertGreater(large[3], left[3])

    def test_in_use_copy_follows_computer_and_phone_switches(self):
        control = self.make_control(640, False)
        store = control.settings_store
        control.direction_handler = lambda token, **changes: store.set_peer(token, **changes)
        for index, (platform, port, page) in enumerate((("windows", 24820, "computers"), ("ios", 0, "mobile")), 2):
            name = f"Synthetic {platform}"
            peer = pairing.peer_entry(bytes([index]) * 16, name, platform, port,
                                      pairing._b64(bytes([index + 2]) * 32), "192.0.2.3" if port else "", 100)
            store.add_peer(peer)
            control.peers_changed()
            self.click(control, control.sidebar.rows[page][1])
            if page == "computers":
                for more in control.panel.computer_more.values():
                    more.set_open(True)
            for enabled in (True, False, True):
                with self.subTest(platform=platform, enabled=enabled):
                    root = control.pages[page]
                    if page == "computers":
                        for more in control.panel.computer_more.values():
                            more.set_open(True)
                    switch = self.find(root, name + ": Allow connection")
                    if page == "computers":
                        expected = ("The paired computer can connect." if enabled
                                    else "The paired computer is disconnected.")
                    else:
                        expected = "On:" if enabled else "Off:"
                    self.assertTrue(str(switch.toolTip()).startswith(expected), switch.toolTip())
                    self.assertIn(str(switch.toolTip()), self.words(root))
                    self.assertEqual(next(row.in_use for row in control.panel.rows() if row.label == name), enabled)
                    self.click(control, switch)

    def test_download_address_fits_at_supported_widths(self):
        self.addCleanup(theme.set_dark, theme.is_dark())
        for dark in (False, True):
            theme.set_dark(dark)
            control = self.make_control(theme.MIN_WINDOW[0], dark)
            self.click(control, control.sidebar.rows["mobile"][1])
            self.assertEqual(control.page, "mobile")
            address = control.mobile_workbench.download_address.view
            minimum = control.window.minSize()
            sizes = ((minimum.width, minimum.height), (640, 900), (900, 900),
                     (1280, 900), (1440, 900), (2560, 900))
            for width, height in sizes:
                with self.subTest(width=width, height=height, dark=dark):
                    control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                    control.windowDidResize_(None)
                    settle(control.window)
                    self.assertAlmostEqual(control.window.frame().size.width, width, delta=1)
                    self.assertTrue(visible(address))
                    address.scrollRectToVisible_(address.bounds())
                    settle(control.window)
                    title = address.attributedTitle()
                    self.assertEqual(str(title.string()), "beamerapp.co.uk/pocket")
                    text_rect = address.cell().titleRectForBounds_(address.bounds())
                    self.assertTrue(AppKit.NSContainsRect(address.visibleRect(), text_rect))
                    self.assertGreaterEqual(text_rect.size.width, title.size().width)
                    self.assertGreaterEqual(text_rect.size.height, title.size().height)

    def test_mobile_stage_pair_deck_and_confirmed_last_unpair(self):
        screens = [{"id": "primary", "name": "Synthetic display", "rect": (0, 0, 1440, 900),
                    "primary": True, "hardware_id": "synthetic:mobile"}]
        previous = theme.is_dark()
        self.addCleanup(theme.set_dark, previous)
        with mock.patch("phone_zone_mac.displays", return_value=screens), mock.patch.object(
                kvm_bridge_app, "accessibility_granted", return_value=True), mock.patch.object(
                kvm_bridge_app, "input_monitoring_granted", return_value=True):
            for dark in (False, True):
                theme.set_dark(dark)
                for width in (640, 900, 1024, 2560):
                    with self.subTest(width=width, dark=dark):
                        control = self.make_control(width, dark)
                        store = control.settings_store
                        workbench = control.mobile_workbench
                        name = f"mac-{'dark' if dark else 'light'}-{width}"
                        self.click(control, control.sidebar.rows["mobile"][1])
                        self.assertEqual(control.page, "mobile")
                        self.assert_download_stage(control)
                        self.render(control, name + "-unpaired")
                        workbench = control.mobile_workbench
                        inner = pairing.qr_text('192.0.2.1', 24820, '123456', bytes([1]) * 16)
                        service = mock.Mock(code='123456', seconds_left=60, outcome=None, error=None,
                            nearby_status={'state': 'inactive'}, known=None, tcp_port=24820, tcp_error=None)
                        service.qr_text.return_value = inner
                        service.machines.return_value = []
                        service.pocket_qr_texts = lambda: pairing.PairingService.pocket_qr_texts(service)
                        control.panel.service = service

                        # Pair a phone opens the codes in place, under the stage; Cancel closes them.
                        with mock.patch.object(control.panel, 'stop_showing'):
                            self.click(control, workbench.pair_button.view)
                        service.begin_pairing.assert_called_once()
                        workbench.refresh()
                        self.assertTrue(workbench.pairing.opened)
                        self.assertTrue(workbench.pairing.live)
                        self.assertTrue(visible(workbench.pairing_module.view))
                        self.assertFalse(visible(workbench.pair_row))
                        self.assertTrue(visible(workbench.download_view))
                        self.assertIn('123456', str(workbench.pairing_manual.view.stringValue()))
                        self.assertTrue(all(image.image() is not None for image in workbench.pairing_images.values()))
                        self.render(control, name + "-unpaired-live-pairing")
                        self.click(control, workbench.cancel_pairing.view)
                        self.assert_download_stage(control)

                        peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                                  pairing._b64(bytes([3]) * 32), "", 100)
                        accepted = widgets.action_button("Complete synthetic accepted phone pairing", lambda: (
                            store.add_peer(peer), control.peers_changed()))
                        accepted.view.performClick_(None)
                        settle(control.window)
                        self.assertTrue(mobile_access.paired(store.current()))
                        service.code, service.seconds_left, service.outcome = None, 0, 'paired'
                        workbench.refresh()
                        self.assertFalse(visible(workbench.download_view))
                        self.assertTrue(visible(workbench.phones_section.head))
                        self.assertTrue(visible(workbench.zone_section.view))
                        self.assertEqual(workbench.pair_button.title, "Pair another phone")
                        words = self.words(control.pages["mobile"])
                        for expected in ("Phones", "Phone zone", "Synthetic phone", "Share desktop context"):
                            self.assertIn(expected, words)
                        self.assertNotIn("Get Beamer Pocket", words)
                        switch = self.find(control.pages["mobile"], "Enable Phone zone")
                        self.click(control, switch)
                        self.assertTrue(store.current()["phone_zone"]["enabled"])
                        self.render(control, name + "-paired")
                        remove = self.find(control.pages["mobile"], "Remove Synthetic phone")
                        self.click(control, remove)
                        confirm = self.find(control.pages["mobile"], "Confirm removing Synthetic phone")
                        self.click(control, confirm)
                        self.assertEqual(store.current()["peers"], [])
                        self.assertEqual(json.loads(store.path.read_text())["peers"], [])
                        self.assert_download_stage(control)
                        self.render(control, name + "-unpaired-after-remove")
                        control.window.close()


    def test_reconnect_and_denied_context_keep_trusted_phone_options(self):
        control = self.make_control(640, False)
        control._select_page("mobile")
        peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                  pairing._b64(bytes([3]) * 32), "", 100)
        peer["desktop_context"] = dict(enabled=True, media=True)
        control.settings_store.add_peer(peer)
        control.peers_changed()
        workbench = control.mobile_workbench
        connected = [False]
        link = SimpleNamespace(live=lambda: connected[0], kind="idle", status="",
                               flush=lambda *args: None, stop=lambda *args, **kwargs: None)
        control.controller.links[peer["token"]] = link
        for online in (False, True, False, True):
            with self.subTest(connected=online):
                connected[0] = online
                control.panel.refresh()
                workbench.refresh()
                settle(control.window)
                self.assertTrue(mobile_access.paired(control.settings_store.current()))
                self.assertFalse(visible(workbench.download_view))
                self.assertTrue(visible(workbench.zone_section.view))
                self.assertFalse(workbench.pairing.live)
                self.assertFalse(control.window.isVisible())
        before = copy.deepcopy(control.settings_store.current()["peers"])
        control.panel.context_access_result(peer["token"], {"Synthetic media app": "denied"})
        workbench.refresh()
        settle(control.window)
        self.assertIn("App access was denied. Check Beamer's access in macOS privacy settings, then try again.",
                      self.words(control.pages["mobile"]))
        self.assertEqual(control.settings_store.current()["peers"], before)
        self.assertFalse(visible(workbench.download_view))
        self.assertFalse(control.window.isVisible())


if __name__ == "__main__":
    unittest.main()
