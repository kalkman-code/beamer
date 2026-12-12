"""Synthetic onboarding surfaces; run one module per process with Qt offscreen.

The authorised runner repeats this module with QT_SCALE_FACTOR=1.5. No installed
Beamer settings, network pairing service or phone is used by these checks.
"""

from copy import deepcopy
import base64
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel, QWidget

from mobile_page import MobilePage
from pocket_pairing import PocketPairing
import qr_code
import theme
from test_mobile_page import Controller


PLATFORM_URLS = {
    "ios": "https://beamerapp.co.uk/pocket/ios",
    "android": "https://beamerapp.co.uk/pocket/android",
}
OFFER = "beamer://pair?host=192.0.2.10&port=24821&code=123456&k=AAECAwQFBgcICQoLDA0ODw"


def envelope(platform, offer):
    encoded = base64.urlsafe_b64encode(offer.encode("utf-8")).decode("ascii").rstrip("=")
    return PLATFORM_URLS[platform] + "#pair=" + encoded


class SyntheticQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))
        cls.app.setStyleSheet(theme.stylesheet())

    def keep(self, surface):
        self.addCleanup(self.dispose, surface)
        surface.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        return surface

    def dispose(self, surface):
        surface.close()
        surface.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def layout_surface(self, surface, width):
        surface.resize(width, 1600)
        surface.show()
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        self.assertEqual(surface.width(), width, "A minimum width must not force horizontal scrolling")
        self.assertAlmostEqual(surface.devicePixelRatioF(), float(os.environ.get("QT_SCALE_FACTOR", "1")), delta=.01)

    def assert_inside_horizontally(self, surface):
        for child in surface.findChildren(QWidget):
            if not child.isVisibleTo(surface):
                continue
            left = child.mapTo(surface, child.rect().topLeft()).x()
            right = child.mapTo(surface, child.rect().bottomRight()).x()
            with self.subTest(control=child.objectName() or child.metaObject().className()):
                self.assertGreaterEqual(left, 0)
                self.assertLess(right, surface.width())


class MobileOnboardingTests(SyntheticQtTest):
    def setUp(self):
        self.unlocked = False
        self.controller = Controller()
        self.zone_changes = []
        self.zone = {
            "config": {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"},
            "displays": [{"id": "primary", "name": "Synthetic display"}],
            "supported": True, "fallback": False,
        }
        self.page = self.keep(MobilePage(
            self.controller, has_paired=lambda: self.unlocked,
            phone_zone_state=lambda: self.zone,
            update_phone_zone=lambda **changes: self.zone_changes.append(changes),
        ))

    def test_first_pairing_disables_phone_zone_controls_but_keeps_pair_route(self):
        for control in (
            self.page.phone_zone_module,
            self.page.phone_zone_enabled, self.page.phone_zone_screen,
            self.page.phone_zone_position, self.page.phone_zone_size,
        ):
            with self.subTest(control=control.objectName()):
                self.assertFalse(control.isEnabled())
        self.assertTrue(self.page.pair_button.isEnabled())
        self.page.pair_button.click()
        self.assertEqual(self.controller.calls, [("pair",)])

    def test_successful_durable_unlock_refreshes_even_with_unchanged_controller_snapshot(self):
        before = self.controller.snapshot()
        self.unlocked = True
        self.page.refresh()
        self.assertEqual(self.controller.snapshot(), before)
        self.assertTrue(self.page.phone_zone_module.isEnabled())
        self.assertEqual(self.zone_changes, [])

    def test_direct_dispatch_and_zone_callback_cannot_bypass_first_pair_gate(self):
        before = self.controller.snapshot()
        calls = (
            ("apply", (), {}), ("undo", (), {}), ("cancel", (), {}),
            ("cancel_queued", (), {}), ("action", ("defaults",), {}),
            ("edit", (["name"], "Changed"), {}),
            ("set_preview", (), {"platform": "linux"}),
        )
        for method, args, kwargs in calls:
            with self.subTest(method=method):
                self.assertFalse(self.page._call(method, *args, **kwargs))
        self.page._change_phone_zone(enabled=True)
        self.assertEqual(self.controller.calls, [])
        self.assertEqual(self.controller.snapshot(), before)
        self.assertEqual(self.zone_changes, [])

    def test_last_phone_removed_keeps_local_controls_unlocked(self):
        self.unlocked = True
        self.controller.state.update(devices=[], selected_device_id=None)
        self.page.refresh()
        self.assertTrue(self.page.phone_zone_module.isEnabled())
        self.assertTrue(self.page.pair_button.isEnabled())

    def test_linux_phone_zone_stays_unsupported_after_unlock(self):
        self.unlocked = True
        self.zone["supported"] = False
        self.page.refresh()
        self.assertTrue(self.page.phone_zone_module.isEnabled())
        self.assertFalse(self.page.phone_zone_enabled.isEnabled())
        self.assertFalse(self.page.phone_zone_size.isEnabled())
        self.assertIn("Use Transfers", self.page.phone_zone_note.text())


class PocketPairingTests(SyntheticQtTest):
    def setUp(self):
        self.events = []
        self.surface = self.keep(PocketPairing(
            lambda: self.events.append("refresh"), lambda: self.events.append("cancel")))

    def qr_rows(self):
        return {platform: deepcopy(qr._rows) for platform, qr in self.surface.qrs.items()}

    def test_platform_qrs_wrap_the_same_offer_without_repeating_the_download_stage(self):
        self.surface.set_offer(OFFER, seconds=60, code="123456", address="192.0.2.10")
        self.assertIsNotNone(qr_code.modules(OFFER), "Install segno in the qualification environment")
        for platform in PLATFORM_URLS:
            self.assertEqual(self.surface.qrs[platform]._rows, qr_code.modules(envelope(platform, OFFER)))
        downloads = [label for label in self.surface.findChildren(QLabel)
                     if 'href="https://beamerapp.co.uk/beta/board"' in label.text()]
        self.assertEqual(downloads, [])
        self.assertIn("123456", self.surface.manual.text())
        self.assertIn("192.0.2.10", self.surface.manual.text())
        self.assertEqual(self.events, [])

    def test_refresh_changes_both_qrs_together_without_renewing_from_render(self):
        self.surface.set_offer(OFFER, seconds=60)
        before = self.qr_rows()
        self.surface.set_offer(OFFER, seconds=12)
        self.assertEqual(self.qr_rows(), before)
        second = OFFER.replace("123456", "654321")
        self.surface.set_offer(second, seconds=60)
        after = self.qr_rows()
        for platform in PLATFORM_URLS:
            self.assertNotEqual(before[platform], after[platform])
            self.assertEqual(after[platform], qr_code.modules(envelope(platform, second)))
        self.assertEqual(self.events, [])

    def test_expiry_hides_pairing_qrs_and_requires_explicit_refresh(self):
        self.surface.set_offer(OFFER, seconds=1)
        self.surface.set_offer(None, seconds=0, note="Pairing expired. Refresh pairing codes.")
        for qr in self.surface.qrs.values():
            self.assertEqual(qr._rows, [])
            self.assertFalse(qr.isVisibleTo(self.surface))
        self.assertIn("expired", self.surface.status.text().lower())
        self.assertTrue(self.surface.refresh_button.isEnabled())
        self.assertTrue(self.surface.cancel_button.isEnabled())
        self.assertNotIn("123456", self.surface.manual.text())
        self.assertEqual(self.events, [])
        self.surface.refresh_button.click()
        self.assertEqual(self.events, ["refresh"])

    def test_cancel_is_available_during_live_offer(self):
        self.surface.set_offer(OFFER, seconds=60)
        self.assertTrue(self.surface.cancel_button.isEnabled())
        self.surface.cancel_button.click()
        self.assertEqual(self.events, ["cancel"])

    def test_hidden_live_offer_keeps_cancel_available(self):
        self.surface.set_offer(None, seconds=60, note="Hide addresses is on.")
        self.assertTrue(self.surface.cancel_button.isEnabled())
        self.surface.cancel_button.click()
        self.assertEqual(self.events, ["cancel"])

    def test_cards_stack_at_640_and_return_to_equal_columns_when_wide(self):
        self.surface.set_offer(OFFER, seconds=60)
        for width, direction in ((640, QBoxLayout.Direction.TopToBottom),
                                 (1000, QBoxLayout.Direction.LeftToRight),
                                 (640, QBoxLayout.Direction.TopToBottom)):
            with self.subTest(width=width):
                self.layout_surface(self.surface, width)
                self.assertEqual(self.surface.cards_layout.direction(), direction)
                self.assert_inside_horizontally(self.surface)
                for qr in self.surface.qrs.values():
                    self.assertEqual(qr.width(), qr.height())
                    self.assertGreater(qr.width(), 0)

    def test_long_translated_copy_reflows_without_clipping_qrs_or_actions(self):
        self.surface.set_offer(OFFER, seconds=60, note="Pairing remains available on this computer. " * 4)
        for label in self.surface.findChildren(QLabel):
            if "href=" not in label.text() and label is not self.surface.manual:
                label.setText(label.text() + " Additional translated explanation." * 3)
        self.layout_surface(self.surface, 640)
        self.assert_inside_horizontally(self.surface)
        self.assertTrue(self.surface.refresh_button.isVisibleTo(self.surface))
        self.assertTrue(self.surface.cancel_button.isVisibleTo(self.surface))
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
