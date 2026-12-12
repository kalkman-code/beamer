"""The macOS approval path for start at login."""

import unittest
from unittest.mock import Mock, patch
from pathlib import Path

import login_item


class LoginItemTests(unittest.TestCase):
    def test_missing_service_is_unavailable_and_cannot_register(self):
        with patch.object(login_item, "SMAppService", None):
            self.assertEqual(login_item.status(), login_item.UNAVAILABLE)
            self.assertFalse(login_item.is_enabled())
            self.assertFalse(login_item.can_toggle(login_item.UNAVAILABLE, "/Applications/Beamer.app"))
            with self.assertRaises(OSError):
                login_item.set_enabled(True)
            login_item.set_enabled(False)

    def test_requires_approval_has_a_clear_status(self):
        self.assertEqual(login_item.status_text(login_item.REQUIRES_APPROVAL), "Requires approval")

    def test_only_an_applications_bundle_is_eligible_for_login(self):
        self.assertTrue(login_item.installed_in_applications("/Applications/Beamer.app"))
        self.assertTrue(login_item.installed_in_applications("/Applications/Utilities/Beamer.app"))
        with patch.object(login_item.Path, "home", return_value=Path.home().resolve()):
            self.assertTrue(login_item.installed_in_applications(str(Path.home() / "Applications" / "Beamer.app")))
        self.assertFalse(login_item.installed_in_applications("/Downloads/Beamer.app"))
        self.assertFalse(login_item.installed_in_applications("/AppTranslocation/Beamer.app"))

    def test_a_moved_app_can_remove_but_not_add_its_login_item(self):
        path = "/Downloads/Beamer.app"
        self.assertFalse(login_item.can_toggle(login_item.NOT_REGISTERED, path))
        self.assertTrue(login_item.can_toggle(login_item.ENABLED, path))

    def test_non_default_launch_stays_in_the_menu_bar(self):
        self.assertTrue(login_item.is_background_launch(False))
        self.assertFalse(login_item.is_background_launch(True))
        self.assertFalse(login_item.is_background_launch(None))

    def test_opens_login_items_settings(self):
        service = Mock()
        with patch.object(login_item, "SMAppService", service):
            login_item.open_system_settings()
        service.openSystemSettingsLoginItems.assert_called_once_with()

    def test_loading_the_framework_does_not_scan_every_class(self):
        """The default scan of every Objective-C class in the process cost 0.75 s of the app's
        1.4 s import; the one class wanted is looked up by name."""
        import importlib
        import objc
        with patch.object(objc, "loadBundle", wraps=objc.loadBundle) as load:
            importlib.reload(login_item)
        load.assert_called_once()
        self.assertIs(load.call_args.kwargs.get("scan_classes"), False)
        self.assertIsNotNone(login_item.SMAppService)
        self.assertIn(login_item.status(), (login_item.NOT_REGISTERED, login_item.ENABLED,
                                            login_item.REQUIRES_APPROVAL, login_item.NOT_FOUND))


if __name__ == "__main__":
    unittest.main()
