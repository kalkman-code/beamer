"""Qt App Beam states, local approval, bounded presentation and synthetic offscreen renders."""

import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QImage, QPainter, QColor

from app_beam_capture import _encode
from app_beam_feature import AppBeamFeature, create_feature
from app_beam_page import AppBeamPage
import theme
from core.tests import waiting


def synthetic_jpeg():
    image = QImage(640, 360, QImage.Format.Format_RGB32)
    image.fill(QColor('#123644'))
    painter = QPainter(image)
    painter.fillRect(0, 0, 640, 48, QColor('#235f76'))
    painter.setPen(QColor('#ffffff'))
    painter.drawText(24, 31, 'Synthetic app window')
    painter.fillRect(24, 78, 592, 32, QColor('#d4e5ea'))
    painter.fillRect(24, 126, 390, 16, QColor('#8ab7c4'))
    painter.fillRect(24, 162, 505, 16, QColor('#8ab7c4'))
    painter.end()
    return _encode(image, 'balanced')


class AppBeamPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        appearance = os.environ.get('QTPORT4_RENDER_APPEARANCE')
        if appearance in ('light', 'dark'):
            theme.set_dark(appearance == 'dark')
        theme.apply_stylesheet(cls.app)

    def setUp(self):
        self.settings = lambda: {'peers': [dict(id='peer', platform='linux', name='Synthetic laptop', port=24800)]}
        self.snapshot = dict(state='idle', incoming=None, links=[('link', 'peer')], image=None)
        self.capture = Mock(reason='Choose an app window to share.')
        self.capture.available.return_value = True
        self.capture.windows.return_value = [('window', 'Synthetic editor')]
        self.runtime = Mock()
        self.runtime.physical_serial.return_value = 10
        self.runtime.local_approval.return_value = False
        self.safe = True
        self.flag = patch('core.feature_flags.APP_BEAM_ENABLED', True)
        self.flag.start()
        self.feature = AppBeamFeature(SimpleNamespace(), self.settings, safe=lambda: self.safe,
                                      runtime=lambda: self.runtime, capture=self.capture)
        self.feature.timer.stop()
        self.feature._windows = [('window', 'Synthetic editor')]
        self.page = AppBeamPage(self.settings, self.feature)

    def tearDown(self):
        self.feature.close()
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        self.flag.stop()

    def test_open_does_not_enumerate_capture_or_start(self):
        self.capture.windows.assert_not_called()
        self.capture.capture.assert_not_called()
        self.assertEqual(self.feature.service.snapshot()['state'], 'idle')
        with patch('core.feature_flags.APP_BEAM_ENABLED', False), patch('app_beam_feature.AppWindowCapture') as factory:
            self.assertIsNone(create_feature(SimpleNamespace(), self.settings, safe=lambda: True))
            factory.assert_not_called()

    def test_wayland_refresh_button_requires_local_consent_before_desktop_chooser(self):
        self.capture.requires_consent = True
        import threading
        selection = threading.Event()
        self.capture.prepare_selection.return_value = selection
        self.page.show()
        self.app.processEvents()
        QTest.mouseClick(self.page.refresh_button, Qt.MouseButton.LeftButton)
        self.capture.windows.assert_not_called()
        self.assertIn('Use this computer', self.feature.status)
        self.runtime.local_approval.return_value = True
        QTest.mouseClick(self.page.refresh_button, Qt.MouseButton.LeftButton)
        import time
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while self.feature._listing and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.app.processEvents()
        self.capture.windows.assert_called_once_with(selection)
        self.assertEqual(self.feature.windows, [('window', 'Synthetic editor')])

    def test_start_and_allow_require_fresh_local_physical_approval(self):
        service = self.feature.service
        service.attach('link', 'peer', ['app_beam_v1'], lambda _: True)
        self.feature.arm_approval()
        self.assertFalse(self.feature.start('link', 'window', 'Synthetic editor', 'balanced'))
        self.assertEqual(service.snapshot()['state'], 'idle')
        self.runtime.local_approval.assert_called_with(10)
        self.runtime.local_approval.return_value = True
        self.assertTrue(self.feature.start('link', 'window', 'Synthetic editor', 'balanced'))
        self.assertEqual(service.snapshot()['state'], 'offering')
        self.safe = False
        self.feature.tick()
        self.assertEqual(service.snapshot()['state'], 'idle')
        with patch.object(service, 'decide') as decide:
            self.feature.decide(True)
            decide.assert_not_called()
            self.feature.decide(False)
            decide.assert_called_once_with(False)

    def test_selected_controls_start_and_stop_a_session(self):
        self.feature.service.attach('link', 'peer', ['app_beam_v1'], lambda _: True)
        self.page.refresh()
        self.page.app.setCurrentIndex(1)
        self.page.destination.setCurrentIndex(1)
        self.page.quality.setCurrentIndex(1)
        self.assertTrue(self.page.start.isEnabled())
        self.runtime.local_approval.return_value = True
        self.page.start.click()
        self.assertEqual(self.feature.service.snapshot()['state'], 'offering')
        self.assertFalse(self.page.start.isEnabled())
        self.assertTrue(self.page.stop.isEnabled())
        self.page.stop.click()
        self.assertEqual(self.feature.service.snapshot()['state'], 'idle')
        self.assertFalse(self.page.stop.isEnabled())

    def test_picture_clears_immediately_on_stop_revocation_and_invalid_frame(self):
        raw = synthetic_jpeg()
        with patch.object(self.feature.service, 'snapshot', side_effect=lambda: self.snapshot):
            self.snapshot.update(state='viewing', image=raw)
            self.page.refresh()
            self.assertIsNotNone(self.page.picture.pixmap())
            self.assertFalse(self.page.picture.pixmap().isNull())
            self.snapshot.update(state='idle', image=raw)
            self.page.refresh()
            self.assertIsNone(self.page._image)
            self.assertTrue(self.page.picture.pixmap().isNull())
            self.snapshot.update(state='viewing', image=b'bad JPEG')
            self.page.refresh()
            self.assertIsNone(self.page._image)

    def test_incoming_stays_on_page_and_rearms_approval(self):
        with patch.object(self.feature.service, 'snapshot', side_effect=lambda: self.snapshot):
            self.snapshot.update(state='pending', incoming=dict(peer='peer', label='Synthetic notes', stream='a'*32))
            self.feature.tick()
            self.assertEqual(self.page.state.text(), 'An app window is waiting')
            self.assertIn('Synthetic laptop wants to share Synthetic notes.', self.page.feedback.text())
            self.assertEqual(self.page.incoming.text(), 'Allow or decline the request above.')
            self.assertTrue(self.page.allow.isEnabled())
            self.runtime.physical_serial.assert_called()
            self.assertFalse(self.page.isWindow() and self.page.isVisible())

    def test_request_actions_live_in_status_card_and_stop_is_hidden_at_idle(self):
        self.assertTrue(self.page.stop.isHidden())
        self.assertTrue(self.page.status_actions.isHidden())
        self.assertIs(self.page.allow.parentWidget(), self.page.status_actions)
        self.assertIs(self.page.decline.parentWidget(), self.page.status_actions)
        self.assertEqual(self.page.allow.property('vernier'), 'primary')
        send_buttons = self.page.send_actions.layout()
        self.assertIs(send_buttons.itemAt(0).widget(), self.page.start)
        self.assertIs(send_buttons.itemAt(1).widget(), self.page.refresh_button)
        self.assertEqual(self.page.start.property('vernier'), 'primary')
        with patch.object(self.feature.service, 'snapshot', side_effect=lambda: self.snapshot):
            self.snapshot.update(state='pending', incoming=dict(peer='peer', label='Synthetic notes', stream='a'*32))
            self.page.refresh()
            self.assertEqual(self.page.feedback.text(), 'Synthetic laptop wants to share Synthetic notes.')
            self.assertEqual(self.page.incoming.text(), 'Allow or decline the request above.')
            self.assertFalse(self.page.allow.isHidden())
            self.assertFalse(self.page.decline.isHidden())
            self.assertTrue(self.page.stop.isHidden())
            self.assertFalse(self.page.status_actions.isHidden())

            self.snapshot.update(state='offering', incoming=None)
            self.page.refresh()
            self.assertTrue(self.page.allow.isHidden())
            self.assertTrue(self.page.decline.isHidden())
            self.assertFalse(self.page.stop.isHidden())

    def test_narrow_and_wide_synthetic_states_fit_and_render(self):
        output = os.environ.get('QTPORT4_RENDER_DIR')
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
        with patch.object(self.feature.service, 'snapshot', side_effect=lambda: self.snapshot):
            for width in (420, 720):
                for state in ('idle', 'pending', 'viewing'):
                    self.snapshot.update(state=state, image=synthetic_jpeg() if state == 'viewing' else None,
                        incoming=dict(peer='peer', label='Synthetic notes', stream='a'*32) if state == 'pending' else None)
                    self.page.refresh()
                    self.page.resize(width, 1000)
                    self.page.ensurePolished()
                    self.page.layout().activate()
                    self.app.processEvents()
                    image = QImage(self.page.size(), QImage.Format.Format_RGB32)
                    image.fill(QColor('#ffffff'))
                    self.page.render(image)
                    self.assertEqual(self.page.width(), width)
                    for widget in (self.page.session, self.page.app, self.page.destination, self.page.quality):
                        origin = widget.mapTo(self.page, widget.rect().topLeft())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertLessEqual(origin.x()+widget.width(), width)
                    if output:
                        self.assertTrue(image.save(str(Path(output, f'app-beam-{width}-{state}.png'))))


if __name__ == '__main__':
    unittest.main()
