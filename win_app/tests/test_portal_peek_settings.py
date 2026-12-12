"""Local capture opt-in is persisted separately from shared design choices."""
import unittest
from PySide6.QtWidgets import QApplication
import app_config
from core import settings_sync
from portal_peek_settings import PortalPeekSettings


class PortalPeekSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
    def test_default_off_and_local_only(self):
        config = app_config.default_config()
        self.assertFalse(config.portal_peek_enabled)
        config.portal_peek_enabled = True
        self.assertTrue(app_config.config_to_dict(config)['portal_peek_enabled'])
        self.assertNotIn('portal_peek_enabled', settings_sync.pc_values(config))
    def test_reflect_does_not_request_permission_and_only_user_toggle_does(self):
        changes = []
        page = PortalPeekSettings(False, changes.append)
        self.addCleanup(page.close)
        page.reflect(True)
        self.assertEqual(changes, [])
        page.enabled.click()
        page.enabled.click()
        self.assertEqual(changes, [False, True])
        self.assertIn('Shares', page.explanation.text())
