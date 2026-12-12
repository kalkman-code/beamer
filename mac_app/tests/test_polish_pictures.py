"""Every feature picture on a page sits at the same inset and width.

Offscreen: the window is never ordered front and no input is sent."""

import unittest

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
import feature_previews


def pictures(view):
    if view.isHidden():
        return
    if isinstance(view, feature_previews.FeaturePicture):
        yield view
    for child in view.subviews():
        yield from pictures(child)


class FeaturePictureAlignmentTests(unittest.TestCase):
    def test_pictures_share_one_inset_and_width_on_every_page(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.setContentView_, None)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.tile_hover.stop)
        try:
            for width in (900, 640, 1440, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
                for page in ("transfers", "features"):
                    control._select_page(page)
                    settle(control.window)
                    document = control.pages[page].documentView()
                    frames = {}
                    shown = list(pictures(document))
                    for picture in shown:
                        rect = picture.convertRect_toView_(picture.bounds(), document)
                        frames[tuple(picture.spec[:3])] = (round(rect.origin.x), round(rect.size.width))
                    with self.subTest(width=width, page=page):
                        if page == 'transfers':
                            expected = {tuple(feature_previews.PICTURES[key]) for key in ('sending', 'receiving')}
                            self.assertEqual(len(shown), 2)
                            self.assertEqual({tuple(picture.spec) for picture in shown}, expected)
                            for key in ('sending', 'receiving'):
                                section = next(section for section in control.page_sections[page] if section.key == key)
                                picture = next(picture for picture in shown if tuple(picture.spec) == tuple(feature_previews.PICTURES[key]))
                                self.assertTrue(picture.isDescendantOf_(section.view))
                                self.assertIs(picture.window(), control.window)
                                self.assertGreater(picture.bounds().size.width, 0)
                        else:
                            keys = ('input-mode', 'input-sources', 'key-routes', 'key-source', 'local-keys', 'media-keys')
                            expected = {tuple(feature_previews.PICTURES[key]) for key in keys}
                            self.assertEqual(len(shown), len(keys))
                            self.assertEqual({tuple(picture.spec) for picture in shown}, expected)
                            for key in keys:
                                picture = next(picture for picture in shown
                                               if tuple(picture.spec) == tuple(feature_previews.PICTURES[key]))
                                self.assertTrue(picture.isDescendantOf_(control.feature_modules[key]))
                                self.assertIs(picture.window(), control.window)
                                self.assertGreater(picture.bounds().size.width, 0)
                        self.assertEqual(len(set(frames.values())), 1, frames)
                        scroll_width = control.pages[page].contentView().bounds().size.width
                        self.assertLessEqual(document.bounds().size.width, scroll_width + 0.5)
            self.assertFalse(control.window.isVisible())
        finally:
            control.window.close()


if __name__ == "__main__":
    unittest.main()
