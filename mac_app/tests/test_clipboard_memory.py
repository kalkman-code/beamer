"""Native image copies must release their NSData exporters."""

import gc
import sys
import tracemalloc
import unittest

import AppKit
import objc

import clipboard_mac
from test_clipboard_mac import tiny_png


class Board:
    def __init__(self, kind, data):
        self.kind, self.data = kind, data

    def dataForType_(self, kind):
        return self.data if kind == self.kind else None

    def types(self):
        return [self.kind]


class ClipboardMemory(unittest.TestCase):
    def test_native_image_copies_do_not_retain_sources_or_outputs(self):
        with objc.autorelease_pool():
            raw = tiny_png()
            png = AppKit.NSData.dataWithBytes_length_(raw, len(raw))
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(png)
            tiff = rep.TIFFRepresentation()
            del rep
        boards = (Board(AppKit.NSPasteboardTypePNG, png),
                  Board(AppKit.NSPasteboardTypeTIFF, tiff))
        operations = (
            (png, lambda: clipboard_mac._bounded_data(boards[0], AppKit.NSPasteboardTypePNG, 100000)),
            (png, lambda: clipboard_mac._png_from_pasteboard(boards[0])),
            (tiff, lambda: clipboard_mac._png_from_image(tiff)),
            (tiff, lambda: clipboard_mac._png_from_pasteboard(boards[1])),
        )
        for source, operation in operations:
            with self.subTest(operation=operation):
                before = sys.getrefcount(source)
                with objc.autorelease_pool():
                    for _ in range(1000):
                        self.assertTrue(operation().startswith(b'\x89PNG'))
                gc.collect()
                self.assertEqual(sys.getrefcount(source), before)
        sys._clear_type_cache()
        gc.collect()
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot()
            with objc.autorelease_pool():
                for _ in range(1000):
                    self.assertTrue(clipboard_mac._png_from_image(tiff).startswith(b'\x89PNG'))
            sys._clear_type_cache()
            gc.collect()
            after = tracemalloc.take_snapshot()
            retained = sum(stat.size_diff for stat in after.compare_to(before, 'filename')
                           if stat.traceback[0].filename == clipboard_mac.__file__)
            self.assertLess(retained, 8192)
        finally:
            tracemalloc.stop()


if __name__ == '__main__':
    unittest.main()
