"""A wrapping label's height follows its width alone.

NSTextField's own intrinsic height follows the frame height it was last given, rounded to the
zoomed view's pixel grid. With the 760 pt page column and Window size at 90%, the window's footer
sat at a width where that height alternated between 15.0 and 15.56 pt on every constraints pass, and
AppKit stopped Beamer with SIGTRAP. Longer translations wrap at other widths, so every
catalogue's footers are swept across the column's widths."""

import unittest

import AppKit

import pages
import widgets
from core import i18n
from window_zoom import ZoomContentView


class WrappingLabelHeightTests(unittest.TestCase):
    def test_height_does_not_follow_the_frame_height_it_was_last_given(self):
        AppKit.NSApplication.sharedApplication()
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (1100, 900)), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False)
        self.addCleanup(window.close)
        self.addCleanup(i18n.install, i18n.SOURCE)
        window.setReleasedWhenClosed_(False)
        languages = [i18n.SOURCE] + sorted(path.stem for path in i18n.locales_dir().glob("*.po"))
        self.assertIn("pt_BR", languages)
        flips = []
        for language in languages:
            i18n.install(language)
            for page in ("app", "mobile"):
                for zoom in (0.75, 0.8, 0.9, 1.0, 1.1, 1.25):
                    content = ZoomContentView.alloc().initWithFrame_(((0, 0), (1100, 900)))
                    window.setContentView_(content)
                    content.set_zoom(zoom)
                    label = widgets.note(pages.footer(page)).view
                    label.setTranslatesAutoresizingMaskIntoConstraints_(True)
                    content.canvas_view().addSubview_(label)
                    for step in range(721):
                        width = 400 + step * 0.5
                        heights = set()
                        for height in (15.0, 15.56, 16.0, 30.0):
                            label.setFrameSize_(AppKit.NSMakeSize(width, height))
                            heights.add(round(label.intrinsicContentSize().height, 2))
                        if len(heights) > 1:
                            flips.append((language, page, zoom, width, sorted(heights)))
        self.assertEqual(flips[:5], [], f"{len(flips)} widths where the height followed the frame")


if __name__ == "__main__":
    unittest.main()
