"""Repeated native text construction must release Python values passed through the bridge."""

import gc
import sys
import tracemalloc
import unittest

import AppKit
import objc

AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)

import widgets


class AttributedMemory(unittest.TestCase):
    def render(self, count):
        for index in range(count):
            with objc.autorelease_pool():
                text = widgets.attributed(f'Changed status {index}', 12.5, 500, tracking=.07)
                self.assertEqual(text.string(), f'Changed status {index}')
                text.size()
                del text

    def test_changing_status_text_does_not_retain_attributes(self):
        self.render(30)
        sys._clear_type_cache()
        gc.collect()
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot()
            self.render(1000)
            # PyObjC's temporary attribute names occupy CPython's bounded type lookup cache.
            sys._clear_type_cache()
            gc.collect()
            after = tracemalloc.take_snapshot()
            retained = sum(stat.size_diff for stat in after.compare_to(before, 'filename')
                           if stat.traceback[0].filename == widgets.__file__)
            self.assertLess(retained, 8192, f'native text retains {retained} bytes')
        finally:
            tracemalloc.stop()


if __name__ == '__main__':
    unittest.main()
