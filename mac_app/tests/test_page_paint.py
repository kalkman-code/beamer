"""Every settings document paints text through its composed plain-view hierarchy."""

import unittest
import Quartz

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests.test_crossing_paint import ink_pixels
from mac_app.tests.test_uibuild import click, walk
from core.tests.phone_features import phone_features
import paint_diagnostics


def painted_pixels(rep):
    """Pixels that differ from the label's background corner; unlike ink_pixels, this also counts
    coloured text such as fault and amber states, which are never near-white."""
    def rgb(x, y):
        colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
        return colour.redComponent(), colour.greenComponent(), colour.blueComponent()
    ground = rgb(0, 0)
    return sum(max(abs(a - b) for a, b in zip(rgb(x, y), ground)) > .25
               for y in range(rep.pixelsHigh()) for x in range(rep.pixelsWide()))


def clipped_inside(view, document):
    """True when an ancestor below the page document clips the label away, as a folded row does.
    Scrolling is not clipping here: the page paints its whole document."""
    node = view.superview()
    while node is not None and node is not document:
        rect = view.convertRect_toView_(view.bounds(), node)
        if not AppKit.NSIntersectsRect(rect, node.bounds()):
            return True
        node = node.superview()
    return False


class PagePaintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.control._apply_appearance("dark")

    @classmethod
    def tearDownClass(cls):
        cls.control.tile_hover.stop()
        cls.control.previews.stop()
        cls.control.appearance_watch.stop()
        # Leave the content view attached on close (matching the app's close path and
        # test_i18n_pages) so detaching all 12 mounted pages does not hit AppKit's
        # NSISEngine variable-removal exception; close_offscreen_control finishes cleanup.
        cls.control.window.setDelegate_(None)
        cls.control.window.close()

    def assert_page_paints(self, key):
        control = self.control
        if key == "app-beam" and key not in control.pages:
            self.skipTest("App Beam is disabled in this build")
        for width in (640, 994):
            with self.subTest(page=key, width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                if key == "parity":
                    click(control.window, control.sidebar.rows["app"][1])
                    click(control.window, control.parity_button.view)
                else:
                    click(control.window, control.sidebar.rows[key][1])
                settle(control.window)
                Quartz.CATransaction.flush()
                document = control.pages[key].documentView()
                self.assertEqual(paint_diagnostics.snapshot(control)["page"], key)
                self.assertTrue(document.isFlipped())
                containers = list(control.page_bodies[key].arrangedSubviews())[1:]
                if key == "crossing":
                    containers = [section.view for section in control.crossing_page.sections.values()]
                elif key == "design":
                    containers = [section.view for section in control.design_sections]
                elif key == "readiness":
                    containers = [section.view for section in control.readiness_panels.values()]
                elif key in control.capability_ledgers:
                    containers = [section.view for section in control.capability_ledgers[key].sections.values()]
                elif key in control.page_sections:
                    containers = [section.view for section in control.page_sections[key]]
                checked = 0
                for container in containers:
                    if container.isHiddenOrHasHiddenAncestor():
                        continue
                    labels = [view for view in walk(container) if isinstance(view, AppKit.NSTextField)
                              and str(view.stringValue()).strip() and view.bounds().size.height > 0
                              and view.bounds().size.width > 0
                              and not view.isHiddenOrHasHiddenAncestor()
                              and not clipped_inside(view, document)]
                    if not labels:
                        continue
                    for label in labels:
                        rect = label.convertRect_toView_(label.bounds(), document)
                        rep = document.bitmapImageRepForCachingDisplayInRect_(rect)
                        document.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
                        threshold = 8 if label.stringValue().strip() == "-" else 15
                        self.assertGreater(painted_pixels(rep), threshold,
                                           f"{key} section {label.stringValue()!r} paints blank")
                    checked += 1
                self.assertGreater(checked, 0, f"{key} has no content paint checks")
                if key == "crossing":
                    for section_key, section in control.crossing_page.sections.items():
                        if section.view.isHiddenOrHasHiddenAncestor():
                            continue
                        rect = section.view.bounds()
                        rep = section.view.bitmapImageRepForCachingDisplayInRect_(rect)
                        section.view.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
                        self.assertGreater(ink_pixels(rep), 15, f"Crossing row {section_key} paints blank")
                self.assertFalse(control.window.isVisible())

    def test_design_family_cards_paint(self):
        import pages
        import widgets
        from effect_library import EffectLibrary

        control = self.control
        click(control.window, control.sidebar.rows["design"][1])
        picker = EffectLibrary(pages.style_groups()[:2])
        widgets.add(control.page_bodies["design"], picker.view)
        try:
            for width in (640, 994):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                Quartz.CATransaction.flush()
                self.assertEqual(len(picker.visible_families), 2)
                for name in picker.visible_families:
                    card = picker.family_cards[name]
                    title = card["title"].view
                    rect = title.convertRect_toView_(title.bounds(), card["view"])
                    rep = card["view"].bitmapImageRepForCachingDisplayInRect_(rect)
                    card["view"].cacheDisplayInRect_toBitmapImageRep_(rect, rep)
                    self.assertGreater(ink_pixels(rep), 15, f"Design family {name} paints blank")
        finally:
            control.page_bodies["design"].removeArrangedSubview_(picker.view)
            picker.view.removeFromSuperview()


def page_test(key):
    def test(self):
        self.assert_page_paints(key)
    return test


for page in ("crossing", "features", "design", "mobile", "transfers", "audio",
             "app-beam", "computers", "readiness", "app", "overview", "parity"):
    setattr(PagePaintTests, "test_" + page.replace("-", "_") + "_paints", page_test(page))
