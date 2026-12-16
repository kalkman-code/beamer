"""Read-error variants through selected adapter functions, without native imports."""

import ctypes
from types import SimpleNamespace
from typing import Optional, Tuple
import unittest
from unittest import mock

from core import clipboard
from core.tests.test_mobile_pairing_config import selected_nodes


class WindowsClipboardReadTests(unittest.TestCase):
    def setUp(self):
        self.text = ctypes.create_string_buffer("copied\0".encode("utf-16-le"))
        self.win32 = SimpleNamespace(
            GetClipboardSequenceNumber=lambda: 1, RegisterClipboardFormatW=lambda name: 100,
            IsClipboardFormatAvailable=lambda fmt: False, GetClipboardData=lambda fmt: fmt,
            CloseClipboard=mock.Mock())
        self.memory = SimpleNamespace(
            GlobalSize=lambda handle: len(self.text.raw) - 1 if handle == 13 else 16,
            GlobalLock=lambda handle: ctypes.addressof(self.text) if handle == 13 else 0,
            GlobalUnlock=mock.Mock())
        self.namespace = selected_nodes("win_app/clipboard_win.py", (
            "_empty_bundle", "_read_bytes", "_get_bundle", "CF_UNICODETEXT", "CF_DIB", "CF_TIFF", "CF_HDROP",
            "MIME_FORMATS", "PRIVACY_FORMATS", "REGISTERED_FORMATS"), dict(
                ctypes=ctypes, MAX_REPRESENTATION_BYTES=1024, MAX_BUNDLE_BYTES=2048,
                N_=lambda value: value, normalise_bundle=clipboard.normalise_bundle,
                _open_clipboard=lambda win32: True, _owner_identifier=lambda *_: "",
                privacy_reason=clipboard.privacy_reason))

    def test_unavailable_image_memory_keeps_readable_text(self):
        bundle = self.namespace["_get_bundle"](self.win32, self.memory)
        self.assertFalse(bundle["blocked"])
        self.assertEqual(bundle["representations"], {"text/plain": b"copied"})
        self.win32.CloseClipboard.assert_called_once()

    def test_unavailable_advertised_providers_without_readable_content_remain_retryable(self):
        self.memory.GlobalLock = lambda handle: 0
        self.win32.IsClipboardFormatAvailable = lambda fmt: fmt in (13, 8)
        with self.assertRaises(OSError):
            self.namespace["_get_bundle"](self.win32, self.memory)
        self.win32.CloseClipboard.assert_called_once()

    def test_oversize_image_memory_still_blocks_the_entire_read(self):
        self.memory.GlobalSize = lambda handle: len(self.text.raw) - 1 if handle == 13 else 1025
        bundle = self.namespace["_get_bundle"](self.win32, self.memory)
        self.assertTrue(bundle["blocked"])
        self.assertIn("size limit", bundle["reason"])
        self.assertEqual(bundle["representations"], {})

    def test_unavailable_privacy_marker_memory_allows_retry_without_reading_content(self):
        self.win32.IsClipboardFormatAvailable = lambda fmt: fmt == 100
        self.win32.GetClipboardData = mock.Mock(side_effect=lambda fmt: fmt)
        with self.assertRaises(OSError):
            self.namespace["_get_bundle"](self.win32, self.memory)
        self.win32.GetClipboardData.assert_called_once_with(100)
        self.win32.CloseClipboard.assert_called_once()


class LinuxClipboardReadTests(unittest.TestCase):
    def setUp(self):
        self.payload = mock.Mock(side_effect=lambda mime, name, *args: b"copied" if name == "text/plain" else b"png")
        self.mime = SimpleNamespace(formats=lambda: ["text/plain", "image/png"],
                                    hasFormat=lambda name: name in ("text/plain", "image/png"), hasImage=lambda: False)
        self.board = SimpleNamespace(mimeData=lambda: self.mime)
        self.namespace = selected_nodes("win_app/clipboard_x11.py", ("_empty_bundle", "_read_bundle", "_read"), dict(
            Optional=Optional, Tuple=Tuple,
            _change_counter=1, _connect=lambda: None, _selection_owner=lambda: (1, ""),
            QGuiApplication=SimpleNamespace(clipboard=lambda: self.board), PRIVACY_FORMATS=(),
            _bounded_data=self.payload, privacy_reason=clipboard.privacy_reason,
            SUPPORTED_REPRESENTATIONS=clipboard.SUPPORTED_REPRESENTATIONS,
            MAX_BUNDLE_BYTES=2048, MAX_REPRESENTATION_BYTES=1024, PNG_MIME="image/png",
            normalise_bundle=clipboard.normalise_bundle, N_=lambda value: value))

    def test_image_provider_error_keeps_stable_text(self):
        def read(mime, name):
            if name == "image/png":
                raise RuntimeError("synthetic image provider failure")
            return b"copied"

        self.payload.side_effect = read
        bundle = self.namespace["_read_bundle"]()
        self.assertFalse(bundle["blocked"])
        self.assertEqual(bundle["representations"], {"text/plain": b"copied"})

    def test_oversize_image_still_blocks_the_entire_read(self):
        def read(mime, name):
            if name == "image/png":
                raise ValueError("synthetic size limit")
            return b"copied"

        self.payload.side_effect = read
        self.assertTrue(self.namespace["_read_bundle"]()["blocked"])

    def test_native_image_provider_error_keeps_stable_text(self):
        self.mime.hasFormat = lambda name: name == "text/plain"
        self.mime.hasImage = lambda: True
        self.board.image = mock.Mock(side_effect=RuntimeError("synthetic native image failure"))
        bundle = self.namespace["_read_bundle"]()
        self.assertFalse(bundle["blocked"])
        self.assertEqual(bundle["representations"], {"text/plain": b"copied"})

    def test_privacy_block_reads_no_payload(self):
        self.mime.formats = lambda: ["org.nspasteboard.ConcealedType", "text/plain", "image/png"]
        self.assertTrue(self.namespace["_read_bundle"]()["blocked"])
        self.payload.assert_not_called()

    def test_legacy_read_retries_a_changed_generation_and_rechecks_privacy(self):
        calls = []

        def read():
            calls.append(True)
            if len(calls) == 1:
                self.namespace["_change_counter"] += 1
                return {"blocked": True, "representations": {}}
            return {"blocked": False, "representations": {"text/plain": b"latest"}}

        self.namespace["_read_bundle"] = read
        self.assertEqual(self.namespace["_read"](), ("latest", None))
        self.assertEqual(len(calls), 2)

    def test_legacy_retry_keeps_a_new_generation_private(self):
        calls = []

        def read():
            calls.append(True)
            if len(calls) == 1:
                self.namespace["_change_counter"] += 1
            return {"blocked": True, "representations": {}}

        self.namespace["_read_bundle"] = read
        self.assertEqual(self.namespace["_read"](), (None, None))
        self.assertEqual(len(calls), 2)

    def test_unstable_generations_have_a_bounded_legacy_retry(self):
        calls = []

        def read():
            calls.append(True)
            self.namespace["_change_counter"] += 1
            return {"blocked": True, "representations": {}}

        self.namespace["_read_bundle"] = read
        self.assertEqual(self.namespace["_read"](), (None, None))
        self.assertEqual(len(calls), 3)


class PortalClipboardReadTests(unittest.TestCase):
    def wrapper(self, second):
        snapshots = [(["text/plain"], False, count) for count in (1, 2, 2, 2)]
        return selected_nodes("win_app/clipboard_portal.py", ("get_contents",), dict(
            Tuple=Tuple, Optional=Optional, PNG_MIME="image/png", LOGGER=mock.Mock(),
            _offered=mock.Mock(side_effect=snapshots), get_bundle=mock.Mock(side_effect=[
                {"blocked": True, "representations": {}}, second])))

    def test_legacy_read_retries_a_changed_offer_until_stable(self):
        namespace = self.wrapper({"blocked": False, "representations": {"text/plain": b"latest"}})
        self.assertEqual(namespace["get_contents"](), ("latest", None))
        self.assertEqual(namespace["get_bundle"].call_count, 2)

    def test_legacy_retry_keeps_a_new_offer_private(self):
        namespace = self.wrapper({"blocked": True, "representations": {}})
        self.assertEqual(namespace["get_contents"](), (None, None))
        self.assertEqual(namespace["get_bundle"].call_count, 2)


if __name__ == "__main__":
    unittest.main()
