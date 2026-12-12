"""Mount the gated page in an unordered synthetic settings window."""
import importlib
import unittest
from unittest.mock import patch

from core import feature_flags
from mac_app.tests.test_window_geometry import offscreen_control_window, kvm_bridge_app


class AppBeamIntegrationTests(unittest.TestCase):
    def test_default_off_and_enabled_page_mount_without_capture(self):
        pages = kvm_bridge_app.pages
        self.assertFalse(feature_flags.APP_BEAM_ENABLED)
        self.assertNotIn('app-beam', pages.KEYS)
        try:
            with patch.object(feature_flags, 'APP_BEAM_ENABLED', True):
                importlib.reload(pages)
                control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
                control._select_page('app-beam')
                self.assertIn('app-beam', control.pages)
                self.assertEqual(control.page_titles['app-beam'].text, 'App Beam')
                self.assertFalse(control.window.isVisible())
                self.assertIsNone(control.app_beam_page.feature)
                self.assertFalse(control.app_beam_page.start.enabled)
                control.window.close()
        finally:
            importlib.reload(pages)
        self.assertNotIn('app-beam', pages.KEYS)
