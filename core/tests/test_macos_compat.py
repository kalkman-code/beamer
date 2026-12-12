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


if __name__ == "__main__":
    unittest.main()
