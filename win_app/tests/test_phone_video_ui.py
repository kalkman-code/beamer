import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import phone_video_controls as controls
from core.tests.phone_video_fixture import Fixture
from core.tests.responder_harness import wait_for
from phone_video_ui import PhoneVideoPanel, SharingIndicator


class PhoneVideoUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def panel(self):
        self.indicator = None

        def indicate(active):
            self.indicator.show() if active else self.indicator.hide()

        fixture = Fixture(indicate)
        self.addCleanup(fixture.close)
        self.indicator = SharingIndicator(fixture.model.stop)
        self.addCleanup(self.indicator.deleteLater)
        panel = PhoneVideoPanel(fixture.model)
        self.addCleanup(panel.deleteLater)
        panel.resize(640, 420)
        panel.show()
        self.app.processEvents()
        return fixture, panel

    def test_select_start_refresh_accept_and_indicator_stop_use_real_controls(self):
        fixture, panel = self.panel()
        panel.screen.setCurrentIndex(1)
        QTest.mouseClick(panel.start, Qt.MouseButton.LeftButton)
        self.assertEqual(fixture.capture.prepared, [('second', 'small')])
        self.assertEqual(panel.status.text(), controls.WAITING)
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(panel.stop.isEnabled())
        panel.refresh()
        self.assertEqual(panel.screen.currentData(), 'second')
        self.assertTrue(fixture.accept())
        self.app.processEvents()
        self.assertTrue(self.indicator.isVisible())
        self.assertEqual(self.indicator.windowTitle(), controls.SHARING)
        QTest.mouseClick(self.indicator.stop, Qt.MouseButton.LeftButton)
        panel.refresh()
        self.assertFalse(self.indicator.isVisible())
        self.assertFalse(fixture.controller.video_service.snapshot()['sharing'])
        self.assertTrue(panel.start.isEnabled())

    def test_denied_local_approval_never_prepares_capture(self):
        fixture, panel = self.panel()
        fixture.approved = False
        QTest.mouseClick(panel.start, Qt.MouseButton.LeftButton)
        self.assertEqual(fixture.capture.prepared, [])
        self.assertEqual(panel.status.text(), controls.UNAVAILABLE)
        self.assertFalse(self.indicator.isVisible())

    def test_unavailable_capture_keeps_the_panel_open(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        fixture.controller.video_service = None
        fixture.model.source = None
        panel = PhoneVideoPanel(fixture.model)
        self.addCleanup(panel.deleteLater)
        panel.refresh()
        self.assertFalse(panel.start.isEnabled())

    def test_phone_request_is_visible_and_capture_still_needs_local_approval(self):
        fixture, panel = self.panel()
        self.assertTrue(fixture.controller.video_service.handle('synthetic-link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'a' * 32, 'profile': 'expanded'}))
        panel.refresh()
        self.assertEqual(panel.start.text(), 'Allow screen view')
        self.assertEqual(fixture.model.status, controls.REQUESTED)
        self.assertTrue(panel.start.isEnabled())
        self.assertTrue(panel.stop.isEnabled())
        fixture.approved = False
        QTest.mouseClick(panel.start, Qt.MouseButton.LeftButton)
        self.assertEqual(fixture.capture.prepared, [])

    def test_stop_ends_a_share_started_from_a_phone_request(self):
        fixture, panel = self.panel()
        request = {'type': 'screen_view_request', 'version': 1,
                   'request': 'b' * 32, 'profile': 'expanded'}
        self.assertTrue(fixture.controller.video_service.handle('synthetic-link', request))
        panel.refresh()
        QTest.mouseClick(panel.start, Qt.MouseButton.LeftButton)
        self.assertTrue(fixture.accept())
        self.assertTrue(fixture.controller.video_service.snapshot()['sharing'])

        fixture.model.stop()

        self.assertFalse(fixture.controller.video_service.snapshot()['sharing'])
        self.assertTrue(wait_for(lambda: fixture.capture.stopped == 1))


if __name__ == '__main__':
    unittest.main()
