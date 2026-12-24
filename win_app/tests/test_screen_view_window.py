import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from screen_view_window import ScreenViewWindow
from unittest.mock import patch
import threading

from core import picture_in_picture as pip
from core.tests.test_picture_in_picture import Capture
from core.tests import waiting


class ScreenViewWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_computer_action_requests_selected_peer_at_narrow_and_wide_widths(self):
        from PySide6.QtWidgets import QWidget
        from screen_view_feature import ScreenViewFeature
        from core.picture_in_picture import CAPABILITY
        from peers_view import PeerState
        from machines_win import PeerRow
        parent = QWidget()
        feature = ScreenViewFeature(parent)
        feature.timer.stop()
        self.addCleanup(feature.close)
        self.addCleanup(parent.deleteLater)
        sent = []
        peer = 'a' * 32
        feature.service.attach(object(), peer, 'Computer A', {CAPABILITY}, lambda m: sent.append(m) or True)
        row = PeerRow('synthetic', *([lambda *_: None] * 5), on_screen_view=feature.toggle,
                      screen_view_info=lambda p: (feature.service.available(p), feature.service.viewing(p)))
        self.addCleanup(row.close)
        self.addCleanup(row.deleteLater)
        row.refresh(dict(id=peer, port=24820, send=True, allow_drive=True), 'Computer A',
                    PeerState('signal', 'Connected', ''), 'Windows')
        row.more.set_open(True)
        row.show()
        for width in (400, 720):
            row.resize(width, 220)
            self.app.processEvents()
            rect = row.screen_view.rect()
            rect.moveTopLeft(row.screen_view.mapTo(row, QPoint()))
            self.assertGreaterEqual(rect.left(), 0)
            self.assertLessEqual(rect.right(), row.width())
        with patch.object(ScreenViewWindow, 'show'):
            row.screen_view.click()
        self.assertEqual(sent[0]['action'], 'request')
        self.assertTrue(feature.service.viewing(peer))

    def test_live_frame_expands_resizes_and_closes_without_remote_input(self):
        closed = []
        window = ScreenViewWindow(lambda: closed.append(True))
        image = QImage(320, 180, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.green)
        self.assertTrue(window.set_image(image))
        window.show()
        self.app.processEvents()
        window.resize(720, 480)
        self.app.processEvents()
        self.assertLessEqual(window.frame_view.pixmap().deviceIndependentSize().width(), window.frame_view.width())
        self.assertLessEqual(window.frame_view.pixmap().deviceIndependentSize().height(), window.frame_view.height())
        window.toggle_expanded()
        self.assertTrue(window.isMaximized())
        window.toggle_expanded()
        self.assertFalse(window.isMaximized())
        window.clear()
        self.assertTrue(window.frame_view.pixmap().isNull())
        window.close()
        self.assertEqual(closed, [True])
        self.assertFalse(window.set_image(image))


class ScreenViewTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QWidget
        from screen_view_feature import ScreenViewFeature
        self.parent = QWidget()
        self.capture = Capture()
        with patch('screen_view_feature._Capture', return_value=self.capture):
            self.feature = ScreenViewFeature(self.parent)
        self.addCleanup(self.parent.deleteLater)
        self.addCleanup(self.feature.close)
        self.now = 0
        self.feature.service._clock = lambda: self.now
        self.key = object()
        self.feature.service.attach(self.key, 'a' * 32, 'Computer A', {pip.CAPABILITY}, lambda _: True)

    def test_capture_error_keeps_independent_viewer_open_and_retries_in_place(self):
        peer = "a" * 32
        self.parent.show()
        self.feature.toggle(peer)
        request, window = self.feature.windows[peer]
        self.parent.close()
        self.assertTrue(window.isVisible())
        self.feature.service.handle(self.key, dict(type=pip.MESSAGE, action="status",
                                                  request=request, status="unavailable"))
        self.app.processEvents()
        self.assertTrue(window.isVisible())
        self.assertTrue(window.retry.isVisible())
        self.assertIn("could not capture", window.statusBar().currentMessage())
        window.retry.click()
        next_request, same_window = self.feature.windows[peer]
        self.assertIs(same_window, window)
        self.assertNotEqual(next_request, request)
        self.assertFalse(window.retry.isVisible())
        window.close()
        self.assertFalse(self.feature.service.viewing(peer))

    def test_idle_feature_never_starts_polling_without_a_request(self):
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())

    def test_viewer_pending_and_live_keep_timer_until_live_timeout(self):
        self.feature.timer.stop()
        request = self.feature.service.request('a' * 32)
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.feature.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'status',
                                              'request': request, 'status': 'live'})
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.now = 2
        self.feature.timer.timeout.emit()
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())

    def test_source_request_from_worker_starts_timer_before_consent(self):
        self.feature.timer.stop()
        worker = threading.Thread(target=self.feature.service.handle,
            args=(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32}))
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.assertIsNotNone(self.capture.approve)
        self.capture.approve(True)
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.feature.service.cancel('a' * 32)
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())

    def test_pending_consent_expiry_stops_timer_and_fences_late_approval(self):
        self.feature.service.handle(self.key, {'type': pip.MESSAGE, 'action': 'request', 'request': '1' * 32})
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.now = 31
        self.feature.timer.timeout.emit()
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())
        self.capture.approve(True)
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())
        self.assertFalse(self.feature.service.consent_pending.is_set())

    def test_cancel_keeps_timer_until_last_request_detaches(self):
        other = object()
        self.feature.service.attach(other, 'b' * 32, 'Computer B', {pip.CAPABILITY}, lambda _: True)
        self.feature.service.request('a' * 32)
        self.feature.service.request('b' * 32)
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.feature.service.cancel('a' * 32)
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.feature.service.detach(other)
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())

    def test_close_stops_timer_with_pending_requests_and_queued_state(self):
        self.feature.service.request('a' * 32)
        self.app.processEvents()
        self.assertTrue(self.feature.timer.isActive())
        self.feature.close()
        self.app.processEvents()
        self.assertFalse(self.feature.timer.isActive())

    def test_sharp_viewport_and_pixmap_use_device_pixels(self):
        from screen_view_feature import ScreenViewFeature
        from PySide6.QtWidgets import QWidget
        parent = QWidget()
        feature = ScreenViewFeature(parent)
        self.addCleanup(parent.deleteLater)
        self.addCleanup(feature.close)
        peer, sent = 'a' * 32, []
        feature.service.attach(object(), peer, 'Computer A', {pip.CAPABILITY, pip.SHARP_CAPABILITY},
                               lambda msg: sent.append(msg) or True)
        feature.toggle(peer)
        window = feature.windows[peer][1]
        window.resize(720, 480)
        self.app.processEvents()
        feature._tick()
        self.assertEqual(sent[0]['version'], 2)
        self.assertEqual(sent[-1]['action'], 'resize')
        ratio = window.frame_view.devicePixelRatioF()
        self.assertEqual((sent[-1]['width'], sent[-1]['height']),
                         (round(window.frame_view.width() * ratio), round(window.frame_view.height() * ratio)))
        image = QImage(1920, 1080, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.green)
        window.set_image(image)
        pixmap = window.frame_view.pixmap()
        self.assertEqual(pixmap.devicePixelRatio(), ratio)
        self.assertGreater(pixmap.width(), 0)
