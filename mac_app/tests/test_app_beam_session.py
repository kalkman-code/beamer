"""Exercise the App Beam safety decision without constructing an app or capture session."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.tests.app_methods import load_methods


class SessionTests(unittest.TestCase):
    def feature(self, state, **constants):
        quartz = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: state, **constants)
        cls = load_methods("mac_app/app_beam_feature.py", "AppBeamFeature", ["safe"], {"Quartz": quartz})
        feature = cls()
        feature._closed = False
        feature.controller = SimpleNamespace(receiving=False, redirecting=False,
            owner=SimpleNamespace(away=False), stop_event=SimpleNamespace(is_set=lambda: False))
        feature.capture = SimpleNamespace(_adapter=lambda: SimpleNamespace(safe=lambda: True))
        return feature

    def test_sdk_literal_console_key_permits_safe_local_session(self):
        feature = self.feature({"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True})
        self.assertTrue(feature.safe())

    def test_constants_and_existing_lock_login_ownership_checks_remain_required(self):
        state = {"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True}
        feature = self.feature(state, kCGSessionOnConsoleKey="kCGSSessionOnConsoleKey", kCGSessionLoginDoneKey="kCGSessionLoginDoneKey")
        self.assertTrue(feature.safe())
        for key in ("kCGSSessionOnConsoleKey", "kCGSessionLoginDoneKey"):
            state[key] = False
            self.assertFalse(feature.safe(), key)
            state[key] = True
        state["CGSSessionScreenIsLocked"] = True
        self.assertFalse(feature.safe())
        state["CGSSessionScreenIsLocked"] = False
        for key in ("receiving", "redirecting"):
            setattr(feature.controller, key, True)
            self.assertFalse(feature.safe(), key)
            setattr(feature.controller, key, False)
        feature.controller.owner.away = True
        self.assertFalse(feature.safe())

    def test_capture_adapter_and_shutdown_keep_feature_unavailable(self):
        feature = self.feature({"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True})
        feature.capture = SimpleNamespace(_adapter=lambda: SimpleNamespace(safe=lambda: False))
        self.assertFalse(feature.safe())
        feature.capture = SimpleNamespace(_adapter=lambda: SimpleNamespace(safe=lambda: True))
        feature._closed = True
        self.assertFalse(feature.safe())
        feature._closed = False
        feature.controller.stop_event = SimpleNamespace(is_set=lambda: True)
        self.assertFalse(feature.safe())


if __name__ == "__main__":
    unittest.main()
