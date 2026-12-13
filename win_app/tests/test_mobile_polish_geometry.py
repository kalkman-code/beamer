"""Offscreen geometry checks for the compact mobile and transfer surfaces."""

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QStyle, QStyleOptionButton, QWidget

import app_config
import kvm_bridge_win as kvm
import qr_code
from clipboard_view import ClipboardPrivacy
from core import pairing
from files_view import FilesPage
from machines_win import PairingSheet, PeerRow
from mobile_page import MobilePage
import theme
from test_desktop_context_ui import OFF, phone
from test_files import Service
from test_mobile_page import Controller
from phone_features_fixture import phone_features


WIDTHS = (360, 480, 800, 1100)
LONG_NAME = "Quarterly archive with a deliberately long document name " * 3


class MobilePolishGeometryTests(unittest.TestCase):
    def test_pending_accept_is_in_first_viewport_above_newer_history(self):
        service = Service()
        pending = {"id": "pending", "name": LONG_NAME, "direction": "receive", "state": "offered",
                   "peer": bytes(range(16)).hex(), "total": 1, "done": 0}
        service.items = [pending] + [{**pending, "id": f"old-{index}", "state": "complete"}
                                    for index in range(12)]
        owner = SimpleNamespace(
            files=service, scope_labels={}, _files_default_destination="/synthetic/received",
            page_subtitles={}, _profile_settings=lambda: {},
            _files_sandboxed=False, _files_phone_target=lambda _: False,
            _mobile_unlocked=lambda: True,
            _pair_mobile=lambda: self.fail("Geometry must not start pairing"),
            _save_files_setting=lambda *_: self.fail("Geometry must not change file settings"),
            clipboard_status=lambda: {"state": "idle"},
            _pinned_portal_state=lambda: {},
            _set_pinned_portal=lambda **_: self.fail("Geometry must not change pinned portal settings"),
        )
        _key, title, purpose = next(row for row in kvm.pages_win.PAGES if row[0] == "transfers")
        scroll, layout = kvm.WindowsApplication._page_shell(
            owner, kvm.tr(title), kvm.tr(purpose), scope=kvm.tr(kvm.pages_win.SCOPE["files"]), key="files")
        kvm.WindowsApplication._files_page(owner, layout, app_config.default_config())
        layout.addStretch(1)
        page = owner.files_page
        self.addCleanup(self._dispose_surfaces, scroll)
        page.refresh([(pending["peer"], "Synthetic desktop")])
        for width in (640, 1024):
            self._layout(scroll, width, 640)
            accept = page._rows["pending"].accept
            self.assertTrue(accept.isVisibleTo(scroll))
            self.assertGreaterEqual(accept.mapTo(scroll.viewport(), accept.rect().topLeft()).y(), 0)
            self.assertLessEqual(accept.mapTo(scroll.viewport(), accept.rect().bottomRight()).y(),
                                 scroll.viewport().height())
            self.assertLess(page.transfers.mapTo(scroll.widget(), page.transfers.rect().topLeft()).y(),
                            owner.clipboard_privacy.mapTo(scroll.widget(),
                                                         owner.clipboard_privacy.rect().topLeft()).y())
        self.assertEqual([], service.calls)
        scroll.hide()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))
        if not cls.app.font().family().lower().startswith("hanken"):
            raise AssertionError("Geometry checks require Beamer's bundled Hanken Grotesk font")

    def setUp(self):
        self.enterContext(phone_features())
        self._old_dark = theme.is_dark()
        self.addCleanup(self._restore_appearance)

    def _restore_appearance(self):
        theme.set_dark(self._old_dark)
        self.app.setStyleSheet(theme.stylesheet())

    def _dispose_surfaces(self, *surfaces):
        for surface in surfaces:
            surface.close()
            surface.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _layout(self, root, width, height=1000):
        root.resize(width, height)
        root.show()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertAlmostEqual(root.devicePixelRatioF(), float(os.environ.get("QT_SCALE_FACTOR", "1")), delta=.01)
        for child in root.findChildren(QWidget):
            if child.layout() is not None:
                child.layout().activate()
        self.app.processEvents()

    def _assert_controls_inside(self, root, width):
        for widget in root.findChildren(QWidget):
            if not widget.isVisibleTo(root):
                continue
            rect = widget.rect()
            top_left = widget.mapTo(root, rect.topLeft())
            bottom_right = widget.mapTo(root, rect.bottomRight())
            with self.subTest(widget=widget.metaObject().className(), name=widget.objectName()):
                self.assertGreaterEqual(top_left.x(), 0)
                self.assertLessEqual(bottom_right.x(), width)
                self.assertGreaterEqual(rect.width(), 0)

    def _assert_button_labels_fit(self, root):
        for button in root.findChildren(QPushButton):
            if not button.isVisibleTo(root):
                continue
            metrics = button.fontMetrics()
            text_width = metrics.horizontalAdvance(button.text())
            option = QStyleOptionButton()
            button.initStyleOption(option)
            content_width = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button).width()
            with self.subTest(button=button.text(), width=button.width()):
                self.assertLessEqual(text_width, content_width)

    def _surfaces(self):
        mobile = MobilePage(Controller())
        config = app_config.default_config()
        service = Service()
        peer_id = bytes(range(16)).hex()
        service.items = [
            {"id": "offered", "peer": peer_id, "name": LONG_NAME, "direction": "receive", "state": "offered", "total": 8192, "done": 0},
            {"id": "preparing", "peer": peer_id, "name": LONG_NAME, "direction": "receive", "state": "awaiting_accept", "total": 0, "done": 0},
            {"id": "transferring", "peer": peer_id, "name": LONG_NAME, "direction": "receive", "state": "transferring", "total": 8192, "done": 4096, "speed": 1024},
            {"id": "error", "peer": peer_id, "name": LONG_NAME, "direction": "receive", "state": "error", "total": 8192, "done": 2048, "error": "The destination folder is unavailable."},
            {"id": "complete", "peer": peer_id, "name": LONG_NAME, "direction": "receive", "state": "complete", "total": 8192, "done": 8192, "path": os.path.join(os.getcwd(), "received.bin")},
        ]
        files = FilesPage(service, config, lambda *_: True, os.getcwd())
        files.refresh([(peer_id, "A paired desktop with a long display name")])
        clipboard_controller = SimpleNamespace(clipboard_status=lambda: {
            "state": "receiving", "direction": "receive", "done": 512, "total": 1024,
            "detail": "Private-content markers remain blocked.",
        }, set_clipboard_settings=Mock())
        clipboard = ClipboardPrivacy(clipboard_controller, config)
        clipboard.exclusions.setText("org.example." * 20)
        grant_changes = Mock()
        peer_row = PeerRow("token", Mock(), Mock(), Mock(), Mock(), Mock(), grant_changes)
        entry = {**phone(), "desktop_context": {**OFF, "enabled": True, "window_titles": True,
                                                   "presentation": True, "notes": True}}
        peer_row.refresh(entry, "Pocket device with a long name", SimpleNamespace(tone="off", word="Waiting", detail=""), "")
        sheet = PairingSheet(Mock(), Mock(), Mock(), Mock())
        sheet.show_code("123456", 120, "192.0.2.20", qr_code.modules(
            pairing.qr_text("192.0.2.20", 24830, "123456", bytes(range(32)))), "")
        return mobile, files, clipboard, peer_row, sheet

    @unittest.skipIf(qr_code.segno is None, "needs segno")
    def test_surfaces_fit_across_widths_in_both_appearances(self):
        for dark in (False, True):
            with self.subTest(dark=dark):
                theme.set_dark(dark)
                self.app.setStyleSheet(theme.stylesheet())
                surfaces = self._surfaces()
                self.addCleanup(self._dispose_surfaces, *surfaces)
                for surface in surfaces:
                    for width in WIDTHS:
                        with self.subTest(surface=type(surface).__name__, width=width):
                            self._layout(surface, width)
                            self._assert_controls_inside(surface, width)
                            self._assert_button_labels_fit(surface)
                    surface.hide()
                mobile, files, clipboard, peer_row, sheet = surfaces
                self.assertFalse(hasattr(mobile, "profile_module"))
                for row in files._rows.values():
                    self.assertEqual(row.progress.accessibleName(), "File transfer progress")
                    self.assertEqual(row.progress.accessibleDescription(), row.status.text())
                self.assertEqual(clipboard.progress.accessibleName(), "Clipboard transfer progress")
                for switch in peer_row.context_switches.values():
                    self.assertIn("Pocket", switch.accessibleName())
                self.assertTrue(sheet.qr.accessibleName())

    @unittest.skipIf(qr_code.segno is None, "needs segno")
    @patch("core.feature_flags.PAIRING_QR_VISIBLE", True)
    def test_pairing_qr_is_square_and_high_contrast_in_memory(self):
        sheet = PairingSheet(Mock(), Mock(), Mock(), Mock())
        self.addCleanup(self._dispose_surfaces, sheet)
        rows = qr_code.modules(pairing.qr_text("192.0.2.20", 24830, "123456", bytes(range(32))))
        self.assertIsNotNone(rows)
        sheet.show_code("123456", 120, "", rows, "")
        self.assertEqual(sheet.qr.width(), sheet.qr.height())
        image = QImage(sheet.qr.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        sheet.qr.render(image)
        colours = {image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())}
        self.assertIn(QColor("#000000").name(), colours)
        self.assertIn(QColor("#ffffff").name(), colours)
        self.assertEqual(sheet.qr.width(), len(rows) * 5)
        sheet.deleteLater()


if __name__ == "__main__":
    unittest.main()
