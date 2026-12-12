import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).parent.parent))

import AppKit

from core import phone_video_controls as controls
from core.tests.phone_video_fixture import Fixture
from phone_video_ui import PhoneVideoPanel


class PhoneVideoUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = AppKit.NSApplication.sharedApplication()

    def panel(self):
        states = []
        fixture = Fixture(lambda active: states.append(active))
        self.addCleanup(fixture.close)
        panel = PhoneVideoPanel(fixture.model)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (640, 500)), AppKit.NSWindowStyleMaskTitled,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        window.contentView().addSubview_(panel.view)
        panel.view.setFrame_(((0, 0), (640, 500)))
        window.contentView().layoutSubtreeIfNeeded()
        self.addCleanup(window.close)
        self.assertFalse(window.isVisible())
        return fixture, panel, states

    def test_hidden_native_select_start_refresh_accept_and_stop(self):
        fixture, panel, states = self.panel()
        panel.screen.selectItemAtIndex_(1)
        panel.start.view.performClick_(None)
        self.assertEqual(fixture.capture.prepared, [('second', 'small')])
        self.assertEqual(panel.status.view.stringValue(), controls.WAITING)
        self.assertFalse(panel.start.view.isEnabled())
        self.assertTrue(panel.stop.view.isEnabled())
        panel.refresh()
        self.assertEqual(panel.screen.indexOfSelectedItem(), 1)
        self.assertTrue(fixture.accept())
        self.assertEqual(states, [True])
        panel.stop.view.performClick_(None)
        self.assertEqual(states, [True, False])
        self.assertFalse(fixture.controller.video_service.snapshot()['sharing'])
        self.assertTrue(panel.start.view.isEnabled())

    def test_denied_native_button_does_not_prepare_capture(self):
        fixture, panel, states = self.panel()
        fixture.approved = False
        panel.start.view.performClick_(None)
        self.assertEqual(fixture.capture.prepared, [])
        self.assertEqual(panel.status.view.stringValue(), controls.UNAVAILABLE)
        self.assertEqual(states, [])

    def test_unavailable_capture_keeps_the_panel_open(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        fixture.controller.video_service = None
        fixture.model.source = None
        panel = PhoneVideoPanel(fixture.model)
        panel.refresh()
        self.assertFalse(panel.start.view.isEnabled())

    def test_phone_request_is_visible_and_capture_still_needs_local_approval(self):
        fixture, panel, _states = self.panel()
        self.assertTrue(fixture.controller.video_service.handle('synthetic-link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'a' * 32, 'profile': 'expanded'}))
        panel.refresh()
        self.assertEqual(panel.start.title, 'Allow screen view')
        self.assertEqual(fixture.model.status, controls.REQUESTED)
        self.assertTrue(panel.start.view.isEnabled())
        self.assertTrue(panel.stop.view.isEnabled())
        fixture.approved = False
        panel.start.view.performClick_(None)
        self.assertEqual(fixture.capture.prepared, [])

    def test_permission_button_consumes_local_approval_without_starting_capture(self):
        fixture, panel, _states = self.panel()
        permissions = []
        fixture.capture.available = lambda: False
        fixture.model.permission = lambda: permissions.append(True) or True
        panel.refresh()
        self.assertFalse(panel.permission.view.isHidden())
        fixture.approved = False
        panel.permission.view.performClick_(None)
        self.assertEqual(permissions, [])
        fixture.approved = True
        panel.permission.view.performClick_(None)
        self.assertEqual(permissions, [True])
        self.assertEqual(fixture.capture.prepared, [])


if __name__ == '__main__':
    unittest.main()
