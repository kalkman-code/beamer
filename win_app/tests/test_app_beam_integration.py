"""App Beam in the actual synthetic Qt settings window; no native capture or transport starts."""

import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'win_app' / 'tests'))
sys.path.insert(0, str(ROOT / 'win_app'))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

import app_config
import kvm_bridge_win as kvm
import pages_win
from sender import LinkSet
import theme
from core import feature_flags
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
from test_app_beam_page import synthetic_jpeg


class AppBeamIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='app-beam-integration-')
        self.addCleanup(self.folder.cleanup)
        self.path = write_synthetic_settings(Path(self.folder.name))
        self.capture = mock.Mock(reason='Choose an app window to share.')
        self.capture.available.return_value = True
        self.capture.windows.side_effect = AssertionError('Opening settings must never enumerate real windows')
        self.capture.capture.side_effect = AssertionError('Synthetic integration must never read real pixels')
        for target, value in (('motion.reduced', True), ('portal_capture_qt.desktop_safe', True)):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        if sys.platform == 'win32':
            patcher = mock.patch('file_drag_win.NativeFileDrag._start_helper')
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch('app_beam_feature.AppWindowCapture', return_value=self.capture)
        self.capture_factory = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: importlib.reload(pages_win))

    def window(self, enabled):
        flag = mock.patch.object(feature_flags, 'APP_BEAM_ENABLED', enabled)
        flag.start()
        self.addCleanup(flag.stop)
        # App Beam shares the Beam runtime, which exists only while Beam is on.
        beam = mock.patch.object(feature_flags, 'BEAM_ENABLED', True)
        beam.start()
        self.addCleanup(beam.stop)
        importlib.reload(pages_win)
        window = SyntheticWindow(self.path)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        if window.app_beam_feature is not None:
            window.app_beam_feature.timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(self.close_window, window)
        return window

    def close_window(self, window):
        if not window._closing:
            window.quit()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_flag_off_has_no_page_service_capture_or_advertisement(self):
        window = self.window(False)
        self.assertNotIn('app-beam', pages_win.KEYS)
        self.assertNotIn('app-beam', window._page_indexes)
        self.assertFalse(hasattr(window, 'app_beam_page'))
        self.assertIsNone(window.app_beam_feature)
        self.assertIsNone(window._app_beam_session_safety)
        self.assertIsNone(window.app_beam_service)
        self.assertIsNone(window.sender.app_beam_service)
        self.assertIsNone(window.server._app_beam_service)
        self.capture_factory.assert_not_called()

    def test_flag_on_mounts_shared_service_and_physical_runtime_then_clears_on_quit(self):
        window = self.window(True)
        feature = window.app_beam_feature
        service = feature.service
        self.assertIn('app-beam', pages_win.KEYS)
        self.assertIn('app-beam', window._page_indexes)
        self.assertIs(window.sender.app_beam_service, service)
        self.assertIs(window.server._app_beam_service, service)
        self.assertIs(window.app_beam_page.feature, feature)
        self.assertIs(feature._runtime(), window.beam_endpoint.runtime)
        self.capture_factory.assert_called_once()
        self.capture.windows.assert_not_called()
        self.capture.capture.assert_not_called()
        feature.arm_approval()
        self.assertFalse(feature.local_action())
        window._beam_physical('button', 'left', True)
        self.assertFalse(feature.local_action())
        window._beam_physical('button', 'left', False)
        self.assertTrue(feature.local_action())
        self.assertFalse(feature.local_action(), 'A physical release approves only once')
        settings = app_config.load_settings(self.path)
        peer = settings['peers'][0]['id']
        service.attach('synthetic-link', peer, ['app_beam_v1'], lambda _: True)
        service._active = dict(key='synthetic-link', stream='c'*32, state='viewing', label='Synthetic app')
        service._image = synthetic_jpeg()
        window._select_page('app-beam')
        window.app_beam_page.refresh()
        self.assertIsNotNone(window.app_beam_page._image)
        window.quit()
        self.assertTrue(service._closed)
        self.assertTrue(window.beam_endpoint.runtime._closed)
        self.assertFalse(window._app_beam_session_safety.safe())
        self.assertIsNone(window.app_beam_page._image)
        self.assertTrue(window.app_beam_page.picture.pixmap().isNull())
        self.assertEqual(service.snapshot()['state'], 'idle')

    def test_link_factory_receives_service_used_by_outbound_transport(self):
        from core.tests.responder_harness import B, entry
        service = object()
        sender = SimpleNamespace(_hardware=None, beam_endpoint=None, _book=object(), _identity=lambda: {},
                                 app_beam_service=service)
        factory = mock.Mock()
        links = LinkSet(sender, is_local=lambda _: False, link_class=factory)
        links.sync([entry(B, 'Synthetic laptop')])
        self.assertIs(factory.call_args.kwargs.get('app_beam_service'), service)

    def test_flatpak_startup_register_uses_explicit_consent_without_native_toggle(self):
        window = self.window(False)
        if hasattr(window, 'logon_switch'):
            del window.logon_switch
        with mock.patch.object(kvm.sys, 'platform', 'linux'), \
                mock.patch('portal.sandboxed', return_value=True), \
                mock.patch('autostart_flatpak.JeepneyBus') as bus:
            window.sign_in_module = window._sign_in_module()
            groups = window._app_capabilities()
        startup = next(capability for _title, rows in groups for capability in rows if capability.key == 'startup')
        self.assertIs(window.sign_in_module, window._flatpak_startup)
        self.assertEqual(startup.state(), 'Unknown')
        self.assertIsNone(startup.toggle)
        self.assertEqual(window._startup_state(), 'Unknown')
        self.assertTrue(window._flatpak_startup.enable.isEnabled())
        self.assertTrue(window._flatpak_startup.disable.isEnabled())
        bus.assert_not_called()
        window._flatpak_startup.confirmed = True
        self.assertEqual(startup.state(), 'On')
        window._flatpak_startup.confirmed = False
        self.assertEqual(startup.state(), 'Off')


if __name__ == '__main__':
    unittest.main()
