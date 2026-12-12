"""Retired settings controls must not leave process-wide animation bookkeeping."""

import gc
import tracemalloc
import unittest
from unittest import mock

import AppKit
import objc

import motion


class MotionLifetime(unittest.TestCase):
    def test_retired_views_release_animation_bookkeeping(self):
        with objc.autorelease_pool():
            warmup = AppKit.NSView.alloc().init()
            motion.set_hidden(warmup, True)
            del warmup
        gc.collect()
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot()
            with objc.autorelease_pool():
                views = [AppKit.NSView.alloc().init() for _ in range(1000)]
                for view in views:
                    motion.set_hidden(view, True)
                    self.assertTrue(motion.heading_hidden(view))
                    self.assertFalse(motion.moving(view))
                del view, views
            gc.collect()
            after = tracemalloc.take_snapshot()
            retained = sum(stat.size_diff for stat in after.compare_to(before, 'filename')
                           if stat.traceback[0].filename == motion.__file__)
            details = [str(stat) for stat in after.compare_to(before, 'lineno')
                       if stat.traceback[0].filename == motion.__file__]
            self.assertLess(retained, 8192, f'retired motion state retains {retained} bytes: {details}')
        finally:
            tracemalloc.stop()

    def test_reversed_hide_does_not_run_its_stale_completion(self):
        pending = []

        def group(duration, changes, done=None):
            changes()
            if done:
                pending.append(done)

        with objc.autorelease_pool():
            view = AppKit.NSView.alloc().init()
            with mock.patch.object(motion, 'live', return_value=True), \
                    mock.patch.object(motion, '_group', side_effect=group):
                motion.set_hidden(view, True)
                self.assertTrue(motion.heading_hidden(view))
                self.assertTrue(motion.moving(view))
                motion.set_hidden(view, False)
                self.assertFalse(motion.heading_hidden(view))
                for callback in pending:
                    callback()
                self.assertFalse(view.isHidden())
                self.assertFalse(motion.moving(view))


if __name__ == '__main__':
    unittest.main()
