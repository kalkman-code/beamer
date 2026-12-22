"""Mobile page cards keep the full panel width with every phone permission switched on (A114)."""

import unittest

from mac_app.tests.design_offscreen import AppKit
from mac_app.tests import test_uibuild
from mac_app.tests.test_uibuild import click, walk


class MobileCardWidthTests(unittest.TestCase):
    setUpClass = classmethod(test_uibuild.UIBuildTests.setUpClass.__func__)
    tearDownClass = classmethod(test_uibuild.UIBuildTests.tearDownClass.__func__)
    show = test_uibuild.UIBuildTests.show

    def test_phone_card_fills_its_panel_with_every_permission_on(self):
        self.show("mobile", 640)
        def switches():
            return [view for view in walk(self.control.pages["mobile"])
                    if str(view.accessibilityLabel() or "").startswith("Synthetic phone: ")
                    and view.accessibilityValue() in (0, 1)]
        self.assertTrue(switches())
        while (off := [view for view in switches() if view.accessibilityValue() == 0]):
            click(self.window, off[0])
        for dark in (False, True):
            self.control._apply_appearance("dark" if dark else "light")
            for width in (640, 1024):
                with self.subTest(dark=dark, width=width):
                    self.show("mobile", width)
                    body = self.control.pages["mobile"].documentView().subviews()[0]
                    found = switches()
                    self.assertTrue(found)
                    self.assertTrue(all(view.accessibilityValue() == 1 for view in found))
                    card = found[0]
                    while card.superview() is not None and card.superview() is not body:
                        card = card.superview()
                    self.assertIs(card.superview(), body)
                    siblings = [view for view in body.arrangedSubviews()
                                if not view.isHidden() and view.frame().size.height > 40]
                    widest = max(view.frame().size.width for view in siblings)
                    self.assertGreaterEqual(card.frame().size.width, widest - 1)
                    self.assertLessEqual(AppKit.NSMaxX(card.frame()), body.bounds().size.width + 1)
                    for view in found:
                        rect = view.convertRect_toView_(view.bounds(), card)
                        self.assertLessEqual(AppKit.NSMaxX(rect), card.bounds().size.width + 1)


def load_tests(loader, _tests, _pattern):
    return loader.loadTestsFromName("test_phone_card_fills_its_panel_with_every_permission_on",
                                    MobileCardWidthTests)


if __name__ == "__main__":
    unittest.main()
