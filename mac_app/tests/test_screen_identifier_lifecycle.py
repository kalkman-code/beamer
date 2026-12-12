"""Screen numbering and timer ownership using inert panels, never desktop windows."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import identify_screens_mac as numbers


class ScreenIdentifierLifecycleTests(unittest.TestCase):
    def setUp(self):
        real_appkit = numbers.AppKit
        self.ids = [22, 99, 11]
        self.screens = [self.screen(11, 0), self.screen(22, 1920)]
        self.panels, self.views, self.later = [], [], []
        panel_class = mock.Mock()

        def panel(*args):
            value = mock.Mock(rect=args[0])
            self.panels.append(value)
            return value

        panel_class.alloc.return_value.initWithContentRect_styleMask_backing_defer_.side_effect = panel
        fake = NS(NSPanel=panel_class, NSScreen=NS(screens=lambda: self.screens),
                  NSMakeRect=lambda *args: tuple(args), NSColor=real_appkit.NSColor)
        for name in ("NSWindowStyleMaskBorderless", "NSWindowStyleMaskNonactivatingPanel", "NSBackingStoreBuffered",
                     "NSStatusWindowLevel", "NSWindowCollectionBehaviorCanJoinAllSpaces",
                     "NSWindowCollectionBehaviorFullScreenAuxiliary", "NSWindowCollectionBehaviorIgnoresCycle",
                     "NSWindowCollectionBehaviorStationary"):
            setattr(fake, name, getattr(real_appkit, name))
        self.enterContext(mock.patch.object(numbers, "AppKit", fake))
        view_class = self.enterContext(mock.patch.object(numbers, "ScreenNumberView"))

        def view(_rect):
            value = mock.Mock()
            self.views.append(value)
            return value

        view_class.alloc.return_value.initWithFrame_.side_effect = view
        self.enterContext(mock.patch.object(numbers.desktop_mac, "display_ids", side_effect=lambda: self.ids))
        self.enterContext(mock.patch.object(numbers.AppHelper, "callLater",
                                           side_effect=lambda delay, callback: self.later.append((delay, callback))))
        self.identifier = numbers.ScreenIdentifier()
        self.addCleanup(self.identifier.hide)

    @staticmethod
    def screen(ident, x):
        return NS(deviceDescription=lambda: {"NSScreenNumber": ident},
                  frame=lambda: NS(origin=NS(x=x, y=0), size=NS(width=1920, height=1080)))

    def test_numbers_follow_quartz_order_and_do_not_renumber_missing_native_screens(self):
        self.identifier.show()
        self.assertEqual([view.number for view in self.views], ["1", "3"])
        self.assertEqual([panel.rect for panel in self.panels], [(2800, 460, 160, 160), (880, 460, 160, 160)])
        for panel in self.panels:
            panel.setIgnoresMouseEvents_.assert_called_once_with(True)
            panel.setHidesOnDeactivate_.assert_called_once_with(False)
            panel.orderFrontRegardless.assert_called_once_with()
            panel.makeKeyAndOrderFront_.assert_not_called()
        delay, expire = self.later[0]
        self.assertEqual(delay, 3)
        expire()
        self.assertEqual(self.identifier.panels, [])
        self.assertTrue(all(panel.close.call_count == 1 for panel in self.panels))

    def test_old_expiry_callback_cannot_close_a_new_identification(self):
        self.identifier.show()
        old_panels = list(self.identifier.panels)
        old_expiry = self.later[0][1]
        self.identifier.show()
        current = list(self.identifier.panels)
        self.assertTrue(all(panel.close.call_count == 1 for panel in old_panels))
        old_expiry()
        self.assertEqual(self.identifier.panels, current)
        self.assertTrue(all(panel.close.call_count == 0 for panel in current))
        self.later[1][1]()
        self.assertEqual(self.identifier.panels, [])

    def test_partial_panel_failure_closes_already_created_panels(self):
        create = numbers.AppKit.NSPanel.alloc.return_value.initWithContentRect_styleMask_backing_defer_
        first = mock.Mock()
        create.side_effect = [first, OSError("panel unavailable")]
        with self.assertRaisesRegex(OSError, "panel unavailable"):
            self.identifier.show()
        first.orderOut_.assert_called_once_with(None)
        first.close.assert_called_once_with()
        self.assertEqual(self.identifier.panels, [])
        self.assertEqual(self.later, [])

    def test_no_matching_screens_creates_no_panels_and_hide_remains_idempotent(self):
        self.screens.clear()
        self.identifier.show()
        self.identifier.hide()
        self.identifier.hide()
        self.assertEqual(self.identifier.panels, [])
        numbers.AppKit.NSPanel.alloc.assert_not_called()
