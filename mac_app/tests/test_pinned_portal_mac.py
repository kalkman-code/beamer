"""Mac runner only: native pinned-portal consent and no-focus contract."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import AppKit
from core import pinned_portal, protocol
from pinned_portal_mac import PinnedPortalTarget


class PinnedPortalMacTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve() / "source.txt"
        self.path.write_text("source", encoding="utf-8")
        self.config = {"enabled": True, "peer_id": protocol.id_text(b"p" * 16)}
        self.offer = Mock(return_value="transfer")
        self.policy = pinned_portal.Controller(self.offer, [{"id": b"p" * 16, "name": "Desk",
            "platform": "windows", "port": 24820, "connected": True, "caps": ["files_v1"]}],
            lambda: self.config)
        self.target = PinnedPortalTarget.alloc().init().configure(self.policy, lambda: self.config, Mock())
        self.addCleanup(self.target.close)
        self.info = SimpleNamespace(draggingSequenceNumber=lambda: 42,
            draggingSourceOperationMask=lambda: AppKit.NSDragOperationCopy,
            draggingPasteboard=lambda: SimpleNamespace(types=lambda: [AppKit.NSPasteboardTypeFileURL]))

    def test_hover_never_reads_file_payload_and_matching_native_copy_drop_sends_once(self):
        with patch("pinned_portal_mac._local_file_paths", side_effect=AssertionError("hover read")):
            self.assertEqual(self.target.drag_enter(self.info), AppKit.NSDragOperationCopy)
        self.offer.assert_not_called()
        with patch("pinned_portal_mac._local_file_paths", return_value=[str(self.path)]):
            self.assertTrue(self.target.perform_drop(self.info))
            self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_called_once_with(b"p" * 16, (self.path,))

    def test_changed_native_sequence_or_hide_cancels(self):
        self.target.drag_enter(self.info)
        self.info.draggingSequenceNumber = lambda: 43
        self.assertFalse(self.target.perform_drop(self.info))
        self.offer.assert_not_called()

    def test_idle_opacity_and_proximity_fade_keep_drop_working(self):
        self.config["idle_opacity"] = 20
        self.target.current_rect = (1676, 517, 244, 46)
        self.assertAlmostEqual(self.target.update_proximity(None), 0.20)
        self.assertGreater(self.target.update_proximity((1650, 540)), 0.20)
        self.assertAlmostEqual(self.target.update_proximity((1700, 540)), 1.0)
        self.assertAlmostEqual(self.target.update_proximity((1200, 200)), 0.20)
        self.assertEqual(self.target.drag_enter(self.info), AppKit.NSDragOperationCopy)
        self.assertAlmostEqual(self.target.current_opacity, 1.0)
        with patch("pinned_portal_mac._local_file_paths", return_value=[str(self.path)]):
            self.assertTrue(self.target.perform_drop(self.info))
        self.offer.assert_called_once_with(b"p" * 16, (self.path,))


if __name__ == "__main__":
    unittest.main()
