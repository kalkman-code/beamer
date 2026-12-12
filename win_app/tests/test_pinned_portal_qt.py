"""Native Qt callbacks, run on Windows/Linux; never on a busy Mac."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from core import pinned_portal, protocol
from pinned_portal_qt import PinnedPortalTarget, placement_available


class PinnedPortalQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve() / "file.txt"
        self.path.write_text("source", encoding="utf-8")
        self.config = {"enabled": True, "peer_id": protocol.id_text(b"p" * 16)}
        self.offer = Mock(return_value="transfer")
        self.policy = pinned_portal.Controller(self.offer, [{"id": b"p" * 16, "name": "Desk",
            "platform": "windows", "port": 24820, "connected": True, "caps": ["files_v1"]}],
            lambda: self.config)
        self.hide = Mock()
        self.target = PinnedPortalTarget(self.policy, lambda: self.config, self.hide)
        self.addCleanup(self.target.close)

    def mime(self):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(self.path))])
        return mime

    def test_native_hover_does_not_stat_or_offer_and_copy_drop_offers_once(self):
        mime = self.mime()
        event = QDragEnterEvent(QPointF(10, 10).toPoint(), Qt.DropAction.CopyAction,
                               mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        with patch("pinned_portal_qt.placement_available", return_value=True):
            with patch("pinned_portal_qt.local_regular_paths", side_effect=AssertionError("hover stat")):
                self.target.target.dragEnterEvent(event)
            self.assertTrue(event.isAccepted())
            self.offer.assert_not_called()
            drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.target.target.dropEvent(drop)
        self.assertTrue(drop.isAccepted())
        self.offer.assert_called_once_with(b"p" * 16, (self.path,))

    def test_visible_target_has_hide_and_does_not_take_focus(self):
        with patch("pinned_portal_qt.placement_available", return_value=True):
            self.target.refresh()
        self.assertTrue(self.target.target.isVisible())
        self.assertTrue(self.target.target.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(self.target.target.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.target.target.hide_button.click()
        self.hide.assert_called_once()
        self.assertFalse(self.target.target.isVisible())

    def test_wayland_is_unavailable_without_a_proven_placement_backend(self):
        self.assertFalse(placement_available("wayland"))
        self.assertTrue(placement_available("xcb"))
        self.assertTrue(placement_available("windows"))
        with patch("pinned_portal_qt.placement_available", return_value=False):
            self.target.refresh()
        self.assertFalse(self.target.target.isVisible())
        self.assertIn("Wayland", self.target.unavailable_reason)

    def test_idle_opacity_and_proximity_fade_preserve_drop(self):
        self.config["idle_opacity"] = 25
        with patch("pinned_portal_qt.placement_available", return_value=True):
            self.target.refresh()
            rect = self.target.current_rect
            self.assertAlmostEqual(self.target.update_proximity(None), 0.25)
            self.assertGreater(self.target.update_proximity((rect[0] - 30, rect[1] + 10)), 0.25)
            self.assertAlmostEqual(self.target.update_proximity((rect[0] + 10, rect[1] + 10)), 1.0)
            self.assertAlmostEqual(self.target.update_proximity((rect[0] - 200, rect[1] - 200)), 0.25)
            mime = self.mime()
            event = QDragEnterEvent(QPointF(10, 10).toPoint(), Qt.DropAction.CopyAction,
                                    mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.target.target.dragEnterEvent(event)
            self.assertTrue(event.isAccepted())
            self.assertAlmostEqual(self.target.current_opacity, 1.0)
            drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.target.target.dropEvent(drop)
            self.assertTrue(drop.isAccepted())
            self.offer.assert_called_once_with(b"p" * 16, (self.path,))


if __name__ == "__main__":
    unittest.main()
