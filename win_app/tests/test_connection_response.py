"""Fresh connection pings drive both Qt readouts without input ACKs or shown windows."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win as app
import theme
from core.response_time import ResponseTime


def _no_service_but_group_keyring(thread):
    # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Groups are not
    # under test here, so that setup is left pending; any other service is still a failure.
    if thread.name != "Beamer-groups":
        raise AssertionError("service started")


class ConnectionResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(self.folder) / 'settings.json'
        settings = app_config.load_settings(path)
        settings['check_updates'] = False
        app_config.write_settings(path, settings)
        self.enterContext(mock.patch.object(app, '_NATIVE_PLATFORM', 'offscreen'))
        self.enterContext(mock.patch.object(app.feature_flags, 'AUDIO_FOLLOW_ENABLED', False))
        self.enterContext(mock.patch.object(threading.Thread, 'start', _no_service_but_group_keyring))
        self.enterContext(mock.patch.object(app.WindowsApplication, '_make_pairing', return_value=None))
        self.enterContext(mock.patch.object(theme, 'watch_system'))
        self.window = app.WindowsApplication(path, input_controller_available=False)
        self.addCleanup(self.dispose)
        self.window.sidebar.set_window_width(1100)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.enterContext(mock.patch.object(self.window, '_settings_window_active', return_value=True))
        self.now = 10.0
        self.samples = ResponseTime(clock=lambda: self.now)
        self.enterContext(mock.patch.object(self.window, '_header_response_time',
            side_effect=lambda: ('Windows PC', self.samples.response_time_ms, True)))

    def dispose(self):
        self.window._closing = True
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.tray.hide()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def echo(self, milliseconds):
        probe = self.samples.new_probe()
        self.samples.sent(probe)
        self.now += milliseconds / 1000
        self.assertTrue(self.samples.echoed(probe))

    def test_idle_ping_updates_both_readouts_and_expires_as_unknown(self):
        self.window._select_page('overview')
        self.assertFalse(self.window.sender.redirecting)
        for milliseconds in (17, 29):
            self.echo(milliseconds)
            self.window._refresh_window()
            self.assertIn(f'{milliseconds} ms', self.window.overview_page.delay.accessibleName())
            self.assertTrue(self.window.sidebar.response_time.isHidden())
            self.assertEqual(self.window.round_trip_readout.text(), f'{milliseconds} ms')
            self.assertFalse(self.window.round_trip_row.isHidden())
        self.now += 3.001
        self.window._refresh_window()
        self.assertIn('Not measured', self.window.overview_page.delay.accessibleName())
        self.assertEqual(self.window.round_trip_readout.text(), '— ms')
        self.assertFalse(self.window.round_trip_row.isHidden())

    def test_page_failure_does_not_freeze_the_value_or_cancel_expiry_ticks(self):
        self.echo(17)
        self.window._refresh_window()
        self.window.refresh_timer.stop()
        self.now += 3.001
        with mock.patch.object(self.window.clipboard_privacy, 'refresh', side_effect=RuntimeError('synthetic page failure')):
            with self.assertLogs(app.LOGGER, level='ERROR'):
                self.window.refresh_timer.timeout.emit()
        self.assertTrue(self.window.sidebar.response_time.isHidden())
        self.assertEqual(self.window.round_trip_readout.text(), '— ms')
        self.assertTrue(self.window.refresh_timer.isActive())
        self.assertEqual(self.window.refresh_timer.interval(), 1000)


if __name__ == '__main__':
    unittest.main()
