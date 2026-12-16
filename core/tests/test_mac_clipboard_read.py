"""Exercise extracted clipboard read functions without importing the native adapter."""

import ast
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest import mock


class MacClipboardReadTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[2] / "mac_app" / "clipboard_mac.py"
        selected = {"_empty_bundle", "_bounded_data", "get_bundle", "get_contents"}
        tree = ast.parse(source.read_text())
        functions = ast.Module(body=[node for node in tree.body
                                    if isinstance(node, ast.FunctionDef) and node.name in selected],
                               type_ignores=[])
        compat = ast.parse(source.with_name("macos_compat.py").read_text())
        functions.body.insert(0, next(node for node in compat.body
                                     if isinstance(node, ast.FunctionDef) and node.name == "data_bytes"))
        self.board = SimpleNamespace(changeCount=lambda: 1)
        self.item = SimpleNamespace(dataForType_=lambda kind: b"copied" if kind == "text" else None)
        self.namespace = {
            "AppKit": SimpleNamespace(NSPasteboard=SimpleNamespace(generalPasteboard=lambda: self.board)),
            "N_": lambda value: value, "_LOCK": threading.Lock(),
            "_NATIVE_TYPES": {"text/plain": "text", "image/png": "png"},
            "_FILE_TYPE": "file", "MAX_REPRESENTATION_BYTES": 1024, "MAX_BUNDLE_BYTES": 2048,
            "legacy_bundle": lambda bundle: bundle,
            "_change_count": lambda: self.board.changeCount(),
        }
        exec(compile(functions, str(source), "exec"), self.namespace)
        self.namespace["_snapshot"] = lambda board, exclusions: (
            board.changeCount(), [(self.item, ("text", "png"))], self.namespace["_empty_bundle"]())

    def test_a_failed_image_provider_keeps_stable_text_after_privacy_checks(self):
        def read(kind):
            if kind == "png":
                raise RuntimeError("synthetic image provider failure")
            return b"copied"

        self.item.dataForType_ = read
        bundle = self.namespace["get_bundle"]()
        self.assertFalse(bundle["blocked"])
        self.assertEqual(bundle["representations"], {"text/plain": b"copied"})

    def test_strict_legacy_read_distinguishes_empty_from_an_advertised_provider_failure(self):
        self.item.dataForType_ = mock.Mock(side_effect=OSError("synthetic text provider failure"))
        with self.assertRaises(OSError):
            self.namespace["get_contents"](strict=True)
        self.assertEqual(self.namespace["get_contents"](), (None, None))
        self.namespace["_snapshot"] = lambda *_: (1, [], self.namespace["_empty_bundle"]())
        self.item.dataForType_.reset_mock()
        self.assertEqual(self.namespace["get_contents"](strict=True), (None, None))
        self.item.dataForType_.assert_not_called()

    def test_strict_legacy_read_keeps_valid_text_when_only_the_image_provider_fails(self):
        def read(kind):
            if kind == "png":
                raise OSError("synthetic image provider failure")
            return b"copied"

        self.item.dataForType_ = read
        self.assertEqual(self.namespace["get_contents"](strict=True), ("copied", None))

    def test_strict_legacy_read_retries_an_advertised_text_provider_returning_nil(self):
        self.item.dataForType_ = lambda _kind: None
        with self.assertRaises(OSError):
            self.namespace["get_contents"](strict=True)
        self.item.dataForType_ = lambda kind: b"copied" if kind == "text" else None
        self.assertEqual(self.namespace["get_contents"](strict=True), ("copied", None))

    def test_strict_legacy_read_rejects_a_generation_that_never_stabilises(self):
        self.board.count = 1
        self.board.changeCount = lambda: self.board.count

        def read(_kind):
            self.board.count += 1
            return b"copied"

        self.item.dataForType_ = read
        with self.assertRaises(OSError):
            self.namespace["get_contents"](strict=True)
        self.assertEqual(self.namespace["get_contents"](), (None, None))

    def test_strict_legacy_read_never_falls_back_around_a_privacy_block(self):
        self.item.dataForType_ = mock.Mock()
        self.namespace["_snapshot"] = lambda *_: (1, [(self.item, ("text", "png"))],
                                                   self.namespace["_empty_bundle"]("private clipboard"))
        self.assertEqual(self.namespace["get_contents"](strict=True), (None, None))
        self.item.dataForType_.assert_not_called()

    def test_an_oversize_image_still_discards_the_entire_read(self):
        self.namespace["MAX_REPRESENTATION_BYTES"] = 4
        self.item.dataForType_ = lambda kind: b"ok" if kind == "text" else b"image"
        bundle = self.namespace["get_bundle"]()
        self.assertTrue(bundle["blocked"])
        self.assertIn("size limit", bundle["reason"])
        self.assertEqual(bundle["representations"], {})

    def test_a_failed_text_provider_still_discards_the_entire_read(self):
        self.item.dataForType_ = mock.Mock(side_effect=RuntimeError("synthetic text provider failure"))
        bundle = self.namespace["get_bundle"]()
        self.assertTrue(bundle["blocked"])
        self.assertEqual(bundle["representations"], {})

    def test_a_privacy_block_never_reads_a_representation(self):
        self.item.dataForType_ = mock.Mock()
        self.namespace["_snapshot"] = lambda *_: (1, [(self.item, ("text", "png"))],
                                                   self.namespace["_empty_bundle"]("private clipboard"))
        self.assertTrue(self.namespace["get_bundle"]()["blocked"])
        self.item.dataForType_.assert_not_called()

    def test_legacy_read_retries_a_changed_generation_until_stable(self):
        self.namespace["_change_count"] = mock.Mock(side_effect=[1, 2, 2, 2])
        self.namespace["get_bundle"] = mock.Mock(side_effect=[
            self.namespace["_empty_bundle"]("snapshot changed"),
            {"blocked": False, "representations": {"text/plain": b"latest"}},
        ])
        self.assertEqual(self.namespace["get_contents"](), ("latest", None))
        self.assertEqual(self.namespace["get_bundle"].call_count, 2)

    def test_legacy_retry_still_honours_the_new_generation_privacy_block(self):
        self.namespace["_change_count"] = mock.Mock(side_effect=[1, 2, 2, 2])
        self.namespace["get_bundle"] = mock.Mock(side_effect=[
            self.namespace["_empty_bundle"]("snapshot changed"),
            self.namespace["_empty_bundle"]("private clipboard"),
        ])
        self.assertEqual(self.namespace["get_contents"](), (None, None))
        self.assertEqual(self.namespace["get_bundle"].call_count, 2)


if __name__ == "__main__":
    unittest.main()
