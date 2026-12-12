"""Real input-event checks for the session-only Grouped App Beam controls."""

import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import test_app_beam_page as fixture
from grouped_settings import SectionPanel


class GroupedAppBeamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.AppBeamPageTests.setUpClass.__func__(cls)

    def setUp(self):
        fixture.AppBeamPageTests.setUp(self)
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.page.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.page.resize(420, 1600)
        self.page.show()
        self.app.processEvents()

    def tearDown(self):
        fixture.AppBeamPageTests.tearDown(self)

    def test_original_choices_start_stop_and_survive_delayed_refresh(self):
        self.assertTrue(all(isinstance(section, SectionPanel) for section in self.page.sections))
        retained = (self.page.app, self.page.destination, self.page.quality, self.page.start, self.page.stop)
        self.feature.service.attach('link', 'peer', ['app_beam_v1'], lambda _message: True)
        self.page.refresh()
        for choice in (self.page.app, self.page.destination, self.page.quality):
            self.assertTrue(choice.isVisible())
            QTest.keyClick(choice, Qt.Key.Key_Down)
            self.app.processEvents()
        self.assertEqual(self.page.app.currentData(), 'window')
        self.assertEqual(self.page.destination.currentData(), 'link')
        self.assertEqual(self.page.quality.currentData(), 'low')
        QTest.qWait(1100)
        self.page.refresh()
        self.assertEqual(self.page.quality.currentData(), 'low')
        self.runtime.local_approval.return_value = True
        QTest.mouseClick(self.page.start, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.feature.service.snapshot()['state'], 'offering')
        self.assertEqual(self.page.state.text(), 'Waiting for approval')
        self.assertFalse(self.page.start.isEnabled())
        self.assertTrue(self.page.stop.isVisible())
        QTest.qWait(1100)
        self.page.refresh()
        self.assertTrue(self.page.stop.isVisible())
        QTest.mouseClick(self.page.stop, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.feature.service.snapshot()['state'], 'idle')
        self.assertTrue(self.page.stop.isHidden())
        self.assertEqual(retained, (self.page.app, self.page.destination, self.page.quality,
                                    self.page.start, self.page.stop))

    def test_pending_actions_remain_in_session_card_after_refresh(self):
        self.snapshot.update(state='pending', incoming=dict(peer='peer', label='Synthetic notes', stream='a' * 32))
        with mock.patch.object(self.feature.service, 'snapshot', side_effect=lambda: self.snapshot):
            self.page.refresh()
            self.assertTrue(self.page.allow.isVisible())
            self.assertTrue(self.page.decline.isVisible())
            self.assertTrue(self.page.session.isAncestorOf(self.page.allow))
            QTest.qWait(1100)
            self.page.refresh()
            self.assertTrue(self.page.allow.isVisible())
            self.assertIn('Synthetic notes', self.page.feedback.text())
            with mock.patch.object(self.feature, 'decide') as decide:
                QTest.mouseClick(self.page.decline, Qt.MouseButton.LeftButton)
                decide.assert_called_once_with(False)
            self.page.hide()
            self.page.show()
            self.app.processEvents()
            self.page.refresh()
            self.assertTrue(self.page.allow.isVisible())
            self.assertTrue(self.page.allow.isEnabled())
            self.assertIs(self.page.allow.parentWidget(), self.page.status_actions)


if __name__ == '__main__':
    unittest.main()
