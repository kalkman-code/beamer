"""Response tray preference, native-size glyphs and hidden-window ping updates."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
import theme
import tray_glyph
import test_idle_refresh as idle_fixture

import app_config


class TrayResponseConfigTests(unittest.TestCase):
    def test_off_by_default_and_restored_after_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            config = app_config.config_from_dict({'host': '127.0.0.1', 'port': 50000, 'auth_token': ''})
            self.assertFalse(config.tray_response_time)
            config.tray_response_time = True
            app_config.save_config(path, config)
            self.assertTrue(app_config.load_config(path, unpaired_ok=True).tray_response_time)
            from core import settings_sync
            self.assertNotIn('tray_response_time', settings_sync.pc_values(config))

    def test_only_booleans_are_accepted(self):
        for value in (None, 1, 'yes'):
            with self.subTest(value=value), self.assertRaises(app_config.ConfigError):
                app_config.config_from_dict({'host': '127.0.0.1', 'port': 50000,
                                             'auth_token': '', 'tray_response_time': value})


class TrayResponseGlyphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_all_values_fit_with_transparent_margin_at_each_shell_size(self):
        for value in (None, 0, 5, 24, 100, 888, 999, 3000):
            for dark in (False, True):
                for size in (16, 20, 24, 32):
                    with self.subTest(value=value, dark=dark, size=size):
                        image = tray_glyph.response_pixmap(value, size, dark).toImage()
                        ink = [(x, y) for x in range(size) for y in range(size)
                               if image.pixelColor(x, y).alpha()]
                        self.assertTrue(ink)
                        xs, ys = zip(*ink)
                        self.assertGreaterEqual(min(xs), 1)
                        self.assertGreaterEqual(min(ys), 1)
                        self.assertLessEqual(max(xs), size - 2)
                        self.assertLessEqual(max(ys), size - 2)
                        solid = max((image.pixelColor(x, y) for x, y in ink), key=lambda c: c.alpha())
                        self.assertEqual(solid.name(), '#ffffff' if dark else '#000000')
        self.assertEqual(tray_glyph.response_text(3000), '999')
        self.assertEqual(tray_glyph.response_text(None), '—')

    def test_icon_contains_each_native_size(self):
        sizes = tray_glyph.response_icon(24, False).availableSizes()
        self.assertEqual({size.width() for size in sizes}, set(tray_glyph.SIZES))


class TrayResponseWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        idle_fixture.IdleRefreshTest.setUpClass()

    def setUp(self):
        self.enterContext(mock.patch.object(QSystemTrayIcon, 'isSystemTrayAvailable', return_value=True))
        self.fixture = idle_fixture.IdleRefreshTest('test_hidden_window_does_not_poll_or_refresh_widgets')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.window = self.fixture.window
        self.app = self.fixture.app
        self.window._select_page('app')
        self.app.processEvents()

    def test_switch_event_persists_and_survives_leaving_app_page(self):
        switch = self.window.tray_response_switch
        timers_before = len(self.window.findChildren(QTimer))
        self.assertTrue(switch.isVisible())
        self.assertTrue(switch.isEnabled())
        self.assertFalse(switch.isChecked())
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.assertTrue(switch.isChecked())
        self.assertTrue(app_config.load_settings(self.fixture.path)['tray_response_time'])
        self.window._select_page('crossing')
        self.window._select_page('app')
        self.assertTrue(switch.isVisible())
        self.assertTrue(switch.isChecked())
        self.assertTrue(self.window.tray_response_counter.enabled)
        self.assertEqual(len(self.window.findChildren(QTimer)), timers_before)
        QTest.mouseClick(switch, Qt.MouseButton.LeftButton)
        self.assertFalse(app_config.load_settings(self.fixture.path)['tray_response_time'])
        self.assertNotEqual(self.window._tray_icon_key[0], 'response')

    def test_hidden_ping_updates_have_no_settings_refresh_or_periodic_callback(self):
        window = self.window
        QTest.mouseClick(window.tray_response_switch, Qt.MouseButton.LeftButton)
        window.hide()
        self.app.processEvents()
        for timer in window.findChildren(QTimer):
            timer.stop()
        now = [10.0]
        window.tray_response_counter._clock = lambda: now[0]
        window.tray_response_counter.set_enabled(False)
        window.tray_response_counter.set_enabled(True)
        calls = []
        window.bridge.response_time.connect(lambda: calls.append(now[0]))
        with mock.patch.object(window, '_header_response_time', return_value=('Peer', 5, True)) as reading, \
                mock.patch.object(window, '_refresh_window', side_effect=AssertionError('hidden Settings refresh')):
            QTest.qWait(1100)
            self.assertEqual(calls, [])
            for moment, value in ((10, 5), (10.5, 24), (11, 24)):
                now[0] = moment
                reading.return_value = ('Peer', value, True)
                for _ in range(100):
                    window.tray_response_counter.request()
                self.app.processEvents()
            self.assertEqual(calls, [10, 11])
            self.assertEqual(window._tray_icon_key[:2], ('response', '24'))
            self.assertIn('24 ms', window.tray.toolTip())
            reading.return_value = ('', 24, False)
            window._refresh_tray_state()
            self.assertEqual(window._tray_icon_key[:2], ('response', '—'))
        self.assertFalse(window.isVisible())
        self.assertFalse(window.refresh_timer.isActive())

    def test_failed_save_restores_switch_and_keeps_existing_icon(self):
        key = self.window._tray_icon_key
        with mock.patch.object(self.window, '_persist', return_value=False):
            QTest.mouseClick(self.window.tray_response_switch, Qt.MouseButton.LeftButton)
        self.assertFalse(self.window.tray_response_switch.isChecked())
        self.assertFalse(self.window.tray_response_counter.enabled)
        self.assertEqual(self.window._tray_icon_key, key)

    def test_unpaired_failed_save_restores_switch(self):
        self.window._config = None
        error = OSError('synthetic read-only settings')
        with self.assertLogs('kvm_bridge_win', level='ERROR') as logged, \
                mock.patch.object(app_config, 'set_own', side_effect=error):
            QTest.mouseClick(self.window.tray_response_switch, Qt.MouseButton.LeftButton)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('kvm_bridge_win', 'ERROR', 'Response time in tray could not be saved', (), OSError, error)])
        self.assertFalse(self.window.tray_response_switch.isChecked())
        self.assertFalse(self.window.tray_response_counter.enabled)
