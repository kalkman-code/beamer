"""Offscreen geometry and accessibility checks for mobile-facing Mac surfaces."""

import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import theme
from core import pairing
from core.i18n import tr
from core.tests.phone_features import phone_features
from mac_app.tests.design_offscreen import offscreen_control_window, panel_overflows, settle


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


class MobilePolishGeometryTests(unittest.TestCase):
    def test_pending_accept_is_first_above_settings_and_inside_viewport(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        peer = "0102030405060708090a0b0c0d0e0f10"
        pending = {"id": "pending", "path": "", "direction": "receive", "state": "offered",
                   "peer": peer, "name": "Dropped.txt", "done": 0, "total": 100, "speed": 0}
        items = [pending, {**pending, "id": "newer", "state": "complete"}]
        window.controller.file_transfers.snapshot = lambda: items
        window.controller._name_of = lambda _peer: "Synthetic desktop"
        for width in (640, 1024):
            window.window.setFrame_display_(((100000, 100000), (width, 640)), False)
            # Accept lives on the native Receiving destination.
            window._refresh_files()
            window.settings_filter.open_destination('transfers', 'receiving')
            settle(window.window)
            body = window.pages["transfers"].documentView().subviews()[0]
            receiving = next(section for section in window.page_sections['transfers'] if section.key == 'receiving')
            self.assertTrue(window.files_rows.isDescendantOf_(receiving.view))
            self.assertEqual(list(window._files_row_views), ["pending", "newer"])
            accept = next(view for view in walk(window.files_rows.arrangedSubviews()[0])
                          if hasattr(view, "identifier") and str(view.identifier()) == "pending:accept")
            clip = window.pages["transfers"].contentView()
            rect = accept.convertRect_toView_(accept.bounds(), clip)
            # The clip's bounds are the visible part of the page, offset by the scroll position.
            visible = clip.bounds()
            self.assertGreaterEqual(rect.origin.y, visible.origin.y, (list(rect), list(visible)))
            self.assertLessEqual(rect.origin.y + rect.size.height, visible.origin.y + visible.size.height,
                                 (list(rect), list(visible)))
            self.assertEqual(panel_overflows(body), [])
        items[0] = {**pending, "state": "complete"}
        window._refresh_files()
        self.assertEqual(list(window._files_row_views), ["newer", "pending"])

    def test_files_page_controls_and_transfer_states_fit_at_supported_widths(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        original_dark = theme.is_dark()
        peer = "0102030405060708090a0b0c0d0e0f10"
        items = [
            {"id": "transfer-1", "path": "notes.pdf", "direction": "send", "state": "transferring",
             "peer": peer, "name": "notes.pdf", "done": 50, "total": 100, "speed": 10},
        ]
        window.controller.file_peers = lambda: [(bytes.fromhex(peer), "Synthetic desktop")]
        window.controller._name_of = lambda _peer: "Synthetic desktop"
        window.controller.file_transfers.snapshot = lambda: items
        window.controller.clipboard_status = lambda: {
            "state": "sending", "direction": "send", "done": 25, "total": 100,
        }
        try:
            window._select_page("files")
            for dark in (False, True):
                theme.set_dark(dark)
                window.window.setAppearance_(theme.appearance_named(dark))
                for width in (1024, 640, 1280):
                    window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    window._refresh_clipboard()
                    window._refresh_files()
                    settle(window.window)
                    body = window.pages["transfers"].documentView().subviews()[0]
                    overflows = panel_overflows(body)
                    with self.subTest(dark=dark, width=width, state="transferring"):
                        self.assertEqual(overflows, [])
                        self.assertLessEqual(body.frame().size.width,
                                             window.pages["transfers"].contentView().bounds().size.width)
                        for section in body.arrangedSubviews():
                            if not section.isHidden():
                                # A module holding a reading-width note stops at that width plus its
                                # 16 pt padding either side (the same on 1.6.0-preview.2); the rest fill.
                                expected = body.frame().size.width
                                self.assertLessEqual(section.frame().size.width, expected + 1)
                                if section.frame().size.width < expected - 1:
                                    self.assertAlmostEqual(section.frame().size.width, theme.READING_WIDTH + 32, delta=1)
                        self.assertEqual(window.clipboard_progress.accessibilityLabel(), tr("Clipboard transfer progress"))
                        self.assertEqual(window.clipboard_progress.doubleValue(), .25)
                        self.assertEqual(window.files_peer.accessibilityLabel(), tr("Destination computer"))
                        self.assertEqual(window._files_row_views["transfer-1"][2].accessibilityLabel(),
                                         tr("File transfer progress"))
                        self.assertEqual(window._files_row_views["transfer-1"][2].doubleValue(), .5)

                    items[0] = {**items[0], "state": "error", "error": "Destination unavailable"}
                    window._files_structure = None
                    window._refresh_files()
                    settle(window.window)
                    detail = window._files_row_views["transfer-1"][1].text
                    with self.subTest(dark=dark, width=width, state="error"):
                        self.assertIn(tr("Check the connection and destination folder, then send the files again."), detail)
                        self.assertIn("Destination unavailable", detail)
                        self.assertTrue(window._files_row_views["transfer-1"][2].isHidden())
                        self.assertEqual(panel_overflows(body), [])
                    items[0] = {**items[0], "state": "transferring"}
                    window._files_structure = None
        finally:
            theme.set_dark(original_dark)

    def test_context_access_result_is_visible_in_native_controls(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        panel = window.panel
        token = "synthetic-context-peer"
        peer = {"token": token, "desktop_context": {
            "enabled": True, "window_titles": False, "media": True, "presentation": False, "notes": False,
        }}
        panel._context_access_notes = {}
        panel.context_access_result(token, {})
        controls = panel._context_controls(peer, "Synthetic phone")
        labels = [getattr(view, "stringValue", lambda: "")() for view in walk(controls)]
        labels += [getattr(view, "text", "") for view in walk(controls)]
        self.assertIn(tr("No supported apps are open. Open a media or presentation app, then try again."), labels)
        switches = [view for view in walk(controls) if hasattr(view, "accessibilityLabel")]
        self.assertTrue(any(view.accessibilityLabel() == tr("Synthetic phone: Media") for view in switches))
        self.assertTrue(any(view.accessibilityLabel() == tr("Allow supported apps to share context with {name}").format(name="Synthetic phone") for view in switches))

    @phone_features()
    @patch("core.feature_flags.PAIRING_QR_VISIBLE", True)
    def test_pairing_qr_remains_square_with_a_full_pairing_payload(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        window.settings_store._cache["peers"].append(pairing.peer_entry(
            bytes([9]) * 16, "Synthetic phone", "ios", 0, pairing._b64(bytes([9]) * 32), "", 1))
        panel = window.panel
        payload = pairing.qr_text("192.0.2.20", 24830, "123456", bytes(range(32)))
        for dark in (False, True):
            theme.set_dark(dark)
            panel._qr_for = None
            panel._set_qr(payload, tr("The same code as a QR, for a phone to scan."))
            image = panel.qr_view.image()
            self.assertIsNotNone(image)
            self.assertEqual(image.size().width, image.size().height)
            self.assertLessEqual(image.size().width, 176)
            self.assertFalse(window.window.isVisible())


if __name__ == "__main__":
    unittest.main()
