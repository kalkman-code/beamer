"""A fold-out's chevron points down while the fold is shut and up while it is open, as on the Qt page."""
import unittest

import AppKit

from mac_app import grouped_settings


def _ends_above_apex(opened):
    view = grouped_settings._Chevron.alloc().initWithFrame_(((0, 0), (24, 12)))
    view.opened = opened
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    ink = [(x, y) for y in range(rep.pixelsHigh()) for x in range(rep.pixelsWide())
           if rep.colorAtX_y_(x, y).alphaComponent() > 0.2]
    width = rep.pixelsWide()
    ends = [y for x, y in ink if x < width * 0.25 or x > width * 0.75]
    middle = [y for x, y in ink if width * 0.4 < x < width * 0.6]
    # Bitmap rows run top to bottom: a chevron pointing down has its ends on smaller rows than its apex.
    return sum(ends) / len(ends) < sum(middle) / len(middle)


class ChevronDirection(unittest.TestCase):
    def test_shut_fold_points_down_and_open_fold_points_up(self):
        AppKit.NSApplication.sharedApplication()
        self.assertTrue(_ends_above_apex(False), "a shut fold's chevron should point down")
        self.assertFalse(_ends_above_apex(True), "an open fold's chevron should point up")


if __name__ == "__main__":
    unittest.main()
