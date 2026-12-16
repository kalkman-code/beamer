"""Native fold-out regressions in a separate process."""

import unittest

import Quartz
import theme
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


class SettingsInspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)

    def tearDown(self):
        self.control.window.close()

    def size(self, width, height=640):
        self.control.window.setFrame_display_(((100000, 100000), (width, height)), False)
        self.control.windowDidResize_(None)
        settle(self.control.window)

    def test_the_body_follows_its_row_in_the_page_scroll_at_every_width(self):
        self.control._select_page("features")
        for width in (520, 900, 1300, 1728, 900):
            self.size(width)
            for key, panel, title, detail in (
                    ("pointer-feel", "pointer", self.control.pointer_numeral.view, self.control.pointer_ruler.view),
                    ("media-keys", "media", None, self.control.route_media_target.view)):
                with self.subTest(width=width, key=key):
                    root = self.control.feature_modules[key]
                    row_view = root.arrangedSubviews()[0] if key == "pointer-feel" else root
                    row = row_view.list_row_owner
                    self.assertTrue(root.isDescendantOf_(self.control.input_panels[panel].body))
                    self.assertTrue(detail.isDescendantOf_(row.body))
                    self.assertIs(detail.enclosingScrollView(), self.control.pages["features"])
                    reading = title or row.title.view
                    heading_rect = reading.convertRect_toView_(reading.bounds(), row.body)
                    detail_rect = detail.convertRect_toView_(detail.bounds(), row.body)
                    if key == "media-keys":
                        self.assertFalse(AppKit.NSIntersectsRect(heading_rect, detail_rect))
                        self.assertGreater(detail_rect.size.width, 0)
                    elif row.body.isFlipped():
                        self.assertLessEqual(AppKit.NSMaxY(heading_rect), AppKit.NSMinY(detail_rect))
                    else:
                        self.assertLessEqual(AppKit.NSMaxY(detail_rect), AppKit.NSMinY(heading_rect))

    def test_short_modules_keep_their_natural_height(self):
        self.size(1728, 1084)
        self.control._select_page("app")
        section = next(section for section in self.control.page_sections["app"] if section.key == "updates")
        settle(self.control.window)
        self.assertFalse(section.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(self.control.updates_switch.view.isDescendantOf_(section.panel.body))
        self.assertLess(section.view.bounds().size.height, 250)
        self.assertLess(section.panel.body.bounds().size.height, 250)
        self.control._select_page("crossing")
        settle(self.control.window)
        self.assertLess(self.control.pointer_module.view.bounds().size.height, 250)

    def test_modules_repaint_when_opened_in_each_appearance(self):
        self.size(1300)
        for appearance in ("light", "dark", "light"):
            self.control._apply_appearance(appearance)
            for page, ledger in self.control.capability_ledgers.items():
                self.control._select_page(page)
                for key, *_ in ledger.capabilities:
                    ledger.select(key)
                    settle(self.control.window)
                    root = (self.control.feature_modules[key] if page == "features"
                            else ledger.sections[key].body)
                    stack = [root]
                    while stack:
                        view = stack.pop()
                        layer = view.layer()
                        spec = layer.valueForKey_("beamerTint_background") if layer is not None else None
                        if spec:
                            with self.subTest(appearance=appearance, page=page, capability=key,
                                              view=type(view).__name__):
                                self.assertTrue(Quartz.CGColorEqualToColor(
                                    layer.backgroundColor(), theme._cg_spec(str(spec))))
                        stack.extend(view.subviews())


if __name__ == "__main__":
    unittest.main()
