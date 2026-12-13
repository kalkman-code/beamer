"""Check composed Crossing row pixels without ordering windows or sending input."""

from mac_app.tests.test_crossing_page_machines import Page, BEE, token
from mac_app.tests.legacy_zone_fixture import setUpModule  # noqa: F401
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, settle


def ink_pixels(rep):
    count = 0
    for y in range(rep.pixelsHigh()):
        for x in range(rep.pixelsWide()):
            colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
            count += min(colour.redComponent(), colour.greenComponent(), colour.blueComponent()) > .55
    return count


def composed_heading_ink(section, document):
    rect = section.heading.view.convertRect_toView_(section.heading.view.bounds(), document)
    rep = document.bitmapImageRepForCachingDisplayInRect_(rect)
    document.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
    return ink_pixels(rep)


class CrossingPaintTests(Page):
    def test_disconnected_rows_keep_their_headings_and_map(self):
        control = self.build([(BEE, token(100), "Offline computer", {"in_use": False})])
        control._apply_appearance("dark")
        self.assertFalse(control.controller.connected)
        for width, height in ((994, 1084), (640, 900)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            for extras in (False, True, False):
                control.crossing_page.show_extras(extras)
                settle(control.window)
                document = control.pages["crossing"].documentView()
                visible = {key for key, section in control.crossing_page.sections.items()
                           if not section.view.isHiddenOrHasHiddenAncestor()}
                self.assertEqual(visible, {"profiles", "desktop-actions", "desktop-permissions"}
                                 if extras else {"map", "mode", "back", "shortcut", "guard"})
                for key, section in control.crossing_page.sections.items():
                    if section.view.isHiddenOrHasHiddenAncestor():
                        continue
                    with self.subTest(width=width, extras=extras, row=key):
                        self.assertGreater(composed_heading_ink(section, document), 15,
                                           f"Crossing row {key} paints a blank band")
                if not extras:
                    control.crossing_page.show_advanced_edges(True)
                    settle(control.window)
                    adv_visible = {key for key, section in control.crossing_page.sections.items()
                                   if not section.view.isHiddenOrHasHiddenAncestor()}
                    self.assertIn("ways", adv_visible)
                    for key in ("advanced-mode", "advanced-zones", "display-size", "ways"):
                        if key in adv_visible:
                            with self.subTest(width=width, extras=extras, advanced=True, row=key):
                                self.assertGreater(composed_heading_ink(control.crossing_page.sections[key], document), 15,
                                                   f"Crossing row {key} paints a blank band")
                    canvas = control.edge_canvas
                    self.assertFalse(canvas.isHiddenOrHasHiddenAncestor())
                    frames = canvas.map_frames()
                    self.assertEqual({row[0] for row in frames}, {control.own_id()})
                    for computer, display, _label, (x, y, w, h) in frames:
                        rect = AppKit.NSMakeRect(x + 12, y + 12, w - 24, h - 24)
                        rep = canvas.bitmapImageRepForCachingDisplayInRect_(rect)
                        canvas.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
                        self.assertGreater(ink_pixels(rep), 15,
                                           f"Crossing computer {computer}/{display} has no visible screen label")
                    control.crossing_page.show_advanced_edges(False)
                    settle(control.window)
                self.assertFalse(control.window.isVisible())


class CrossingNameTruncationTests(Page):
    def test_long_computer_name_over_a_tile_ends_in_an_ellipsis(self):
        import edge_tools
        control = self.build([(BEE, token(100), "Offline computer", {"in_use": False})])
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        settle(control.window)
        canvas = control.edge_canvas
        own = control.own_id()
        long_name = "A very long workstation name with translated length " * 2
        labels = dict(control.atlas_canvas.labels)
        labels[own] = long_name
        control.atlas_canvas.labels = labels
        drawn = []
        real = edge_tools.widgets.attributed

        def record(text, *args, **kwargs):
            result = real(text, *args, **kwargs)
            drawn.append((text, result))
            return result

        with mock.patch.object(edge_tools.widgets, "attributed", record):
            rect = canvas.bounds()
            rep = canvas.bitmapImageRepForCachingDisplayInRect_(rect)
            canvas.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
        names = [result for text, result in drawn if text == long_name]
        self.assertTrue(names)
        for result in names:
            style = result.attribute_atIndex_effectiveRange_(AppKit.NSParagraphStyleAttributeName, 0, None)[0]
            self.assertEqual(style.lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
        self.assertFalse(control.window.isVisible())
