"""Missing macOS APIs must degrade without granting permissions or hiding navigation."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "macos_compat", Path(__file__).resolve().parents[2] / "mac_app" / "macos_compat.py")
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)


class MacOSCompatibilityTests(unittest.TestCase):
    def test_missing_symbols_return_none_without_looking_up_configuration(self):
        appkit = SimpleNamespace(NSImage=object())
        self.assertIsNone(compat.system_symbol(appkit, "square.dashed", "Move"))
        compat.configure_symbol(appkit, object(), 13)

    def test_existing_symbol_and_configuration_are_used(self):
        image = object()
        maker = Mock(return_value=image)
        configuration = Mock(return_value="configuration")
        appkit = SimpleNamespace(
            NSImage=SimpleNamespace(imageWithSystemSymbolName_accessibilityDescription_=maker),
            NSImageSymbolConfiguration=SimpleNamespace(configurationWithPointSize_weight_=configuration),
            NSFontWeightRegular=0)
        view = Mock()
        self.assertIs(compat.system_symbol(appkit, "square.dashed", "Move"), image)
        maker.assert_called_once_with("square.dashed", "Move")
        compat.configure_symbol(appkit, view, 13)
        view.setSymbolConfiguration_.assert_called_once_with("configuration")

    def test_partial_symbol_api_does_not_require_image_view_configuration(self):
        appkit = SimpleNamespace(NSImageSymbolConfiguration=SimpleNamespace(
            configurationWithPointSize_weight_=Mock()), NSFontWeightRegular=0)
        compat.configure_symbol(appkit, object(), 13)

    def test_modern_input_permission_helpers_remain_the_first_choice(self):
        quartz = SimpleNamespace(CGPreflightListenEventAccess=Mock(return_value=True),
                                 CGRequestListenEventAccess=Mock(return_value=False))
        with patch.object(compat.ctypes, "CDLL", side_effect=AssertionError("legacy path")):
            self.assertTrue(compat.input_monitoring(quartz))
            self.assertFalse(compat.input_monitoring(quartz, request=True))

    def test_catalina_uses_listen_access_and_only_granted_counts(self):
        check = Mock(return_value=0)
        request = Mock(return_value=True)
        library = SimpleNamespace(IOHIDCheckAccess=check, IOHIDRequestAccess=request)
        with patch.object(compat.ctypes, "CDLL", return_value=library):
            self.assertTrue(compat.input_monitoring(object()))
            check.assert_called_once_with(1)
            self.assertTrue(compat.input_monitoring(object(), request=True))
            request.assert_called_once_with(1)
            for denied in (1, 2):
                check.return_value = denied
                self.assertFalse(compat.input_monitoring(object()))

    def test_missing_legacy_permission_api_fails_closed(self):
        with patch.object(compat.ctypes, "CDLL", side_effect=OSError("missing")):
            self.assertFalse(compat.input_monitoring(object()))
            self.assertFalse(compat.input_monitoring(object(), request=True))

    def test_old_post_permission_check_uses_accessibility(self):
        ax = SimpleNamespace(AXIsProcessTrusted=Mock(return_value=True))
        self.assertTrue(compat.post_event_access(object(), ax))
        ax.AXIsProcessTrusted.return_value = False
        self.assertFalse(compat.post_event_access(object(), ax))
        ax.AXIsProcessTrusted.return_value = True
        quartz = SimpleNamespace(CGPreflightPostEventAccess=lambda: False)
        self.assertFalse(compat.post_event_access(quartz, ax))

    def test_post_event_preflight_request_and_iokit_fallback(self):
        quartz = SimpleNamespace(CGPreflightPostEventAccess=Mock(return_value=True),
                                 CGRequestPostEventAccess=Mock(return_value=False))
        with patch.object(compat.ctypes, "CDLL", side_effect=AssertionError("legacy path")):
            self.assertTrue(compat.post_event(quartz))
            self.assertFalse(compat.post_event(quartz, request=True))
        check = Mock(return_value=0)
        request = Mock(return_value=True)
        library = SimpleNamespace(IOHIDCheckAccess=check, IOHIDRequestAccess=request)
        with patch.object(compat.ctypes, "CDLL", return_value=library):
            self.assertTrue(compat.post_event(object()))
            check.assert_called_once_with(0)
            self.assertTrue(compat.post_event(object(), request=True))
            request.assert_called_once_with(0)
            check.return_value = 1
            self.assertFalse(compat.post_event(object()))
        with patch.object(compat.ctypes, "CDLL", side_effect=OSError("missing")):
            self.assertFalse(compat.post_event(object()))
            self.assertFalse(compat.post_event(object(), request=True))

    def test_accessibility_pane_variant_matches_macos_version_and_system_label(self):
        self.assertEqual(compat.accessibility_pane_variant((15, 4)), "accessibility")
        self.assertEqual(compat.accessibility_pane_variant((26, 2)), "accessibility")
        self.assertEqual(compat.accessibility_pane_variant((27, 0)), "device_control")
        self.assertEqual(compat.accessibility_pane_variant((27, 2)), "device_control")
        self.assertEqual(compat.accessibility_pane_variant((27, 3)), "protection_override")
        with patch.object(compat, "macos_version", return_value=(27, 2)), \
             patch.object(compat, "_system_accessibility_label",
                          return_value="System & App Protection Override"):
            self.assertEqual(compat.accessibility_pane_variant(), "protection_override")
        with patch.object(compat, "macos_version", return_value=(27, 2)), \
             patch.object(compat, "_system_accessibility_label",
                          return_value="Device Control and Data Access"):
            self.assertEqual(compat.accessibility_pane_variant(), "device_control")
        with patch.object(compat, "macos_version", return_value=(26, 0)), \
             patch.object(compat, "_system_accessibility_label",
                          return_value="System & App Protection Override"):
            self.assertEqual(compat.accessibility_pane_variant(), "accessibility")
        self.assertFalse(compat.post_event_shares_accessibility_pane((15, 4)))
        self.assertFalse(compat.post_event_shares_accessibility_pane((26, 2)))
        self.assertTrue(compat.post_event_shares_accessibility_pane((27, 0)))
        self.assertTrue(compat.post_event_shares_accessibility_pane((27, 3)))
        self.assertTrue(compat.post_event_shares_accessibility_pane((27, 4)))


if __name__ == "__main__":
    unittest.main()
