"""Current trust, rather than onboarding history, owns mobile services."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from core import alpha, feature_flags, i18n, mobile_access, pairing, peerlist
from core.tests.app_methods import load_methods


def phone():
    return pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                              pairing._b64(bytes([3]) * 32), "", 100)


@mock.patch.object(feature_flags, "PHONE_FEATURES", True)
class MobileAccessTests(unittest.TestCase):
    def test_download_target_is_the_public_pocket_route(self):
        self.assertEqual(mobile_access.DOWNLOAD_URL, 'https://beamerapp.co.uk/pocket')

    def test_download_invitation_has_a_translation_in_each_supported_language(self):
        invitation = "Pocket for iPhone and Android is in an invited test. Scan the code with your phone's camera to ask for a place."
        for code in i18n.LANGUAGES:
            if code != 'en':
                with self.subTest(language=code):
                    self.assertNotEqual(i18n.load(code).gettext(invitation), invitation)

    def test_history_and_desktop_peers_cannot_unlock_mobile(self):
        for invalid in (None, [], {}, {"peers": None}, {"peers": {}}):
            self.assertFalse(mobile_access.paired(invalid))
        data = {"mobile_ever_paired": True, "peers": []}
        self.assertFalse(mobile_access.paired(data))
        desktop = {**phone(), "platform": "windows", "port": 24820}
        data["peers"] = [desktop]
        self.assertFalse(mobile_access.paired(data))

    def test_only_valid_stored_phone_trust_unlocks_mobile(self):
        valid = phone()
        self.assertTrue(mobile_access.paired({"peers": [valid]}))
        for changes in ({"id": "invalid"}, {"token": "invalid"}, {"port": False},
                        {"from_1_4": True}, {"platform": "windows"}):
            with self.subTest(changes=changes):
                self.assertFalse(mobile_access.paired({"peers": [{**valid, **changes}]}))
        self.assertFalse(mobile_access.paired({"machine_id": valid["id"], "peers": [valid]}))

    def test_remove_last_phone_resets_legacy_flag_and_keeps_desktop(self):
        valid = phone()
        desktop = {**phone(), "platform": "windows", "port": 24820, "token": "synthetic-desktop"}
        data = {"mobile_ever_paired": True, "peers": [valid, desktop], "zones": []}
        peerlist.remove_peer(data, valid["token"])
        self.assertFalse(data["mobile_ever_paired"])
        self.assertEqual(data["peers"], [desktop])
        self.assertFalse(mobile_access.paired(data))

    def test_offline_or_disabled_phone_is_still_paired(self):
        self.assertTrue(mobile_access.paired({"peers": [{**phone(), "in_use": False}]}))

    def test_mobile_is_marked_beta(self):
        self.assertEqual(alpha.BETA_SURFACES, {"page-mobile"})
        self.assertTrue(alpha.marked("page-mobile"))
        self.assertEqual(alpha.label("page-mobile"), "Beta")


@mock.patch.object(feature_flags, "PHONE_FEATURES", True)
class MobileServicesTests(unittest.TestCase):
    def fixture(self, platform):
        self.saved = {"mobile_ever_paired": True, "peers": []}
        self.feed = mock.Mock()
        self.feed_factory = mock.Mock(return_value=self.feed)
        self.zone = mock.Mock()
        self.zone_factory = mock.Mock(return_value=self.zone)
        self.adapter_factory = mock.Mock()
        if platform == "macos":
            methods = load_methods("mac_app/kvm_bridge_app.py", "TrayApp", ("_sync_mobile_services",),
                {"mobile_access": mobile_access, "DesktopContextFeed": self.feed_factory,
                 "DesktopContextAdapter": self.adapter_factory})
            app = methods()
            app.settings_store = SimpleNamespace(current=lambda: self.saved)
            app.windows_input = SimpleNamespace(server=object())
            app.controller = SimpleNamespace(phone_zone=None, file_drag=SimpleNamespace(phone_zone=None))
            native = SimpleNamespace(PhoneZoneTarget=SimpleNamespace(alloc=lambda: SimpleNamespace(
                init=lambda: SimpleNamespace(configure=self.zone_factory))))
            self.enterContext(mock.patch.dict("sys.modules", phone_zone_mac=native))
        else:
            config = SimpleNamespace(SETTINGS_LOCK=threading.RLock(), load_settings=lambda _path: self.saved)
            methods = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ("_sync_mobile_services",),
                {"mobile_access": mobile_access, "DesktopContextFeed": self.feed_factory,
                 "OWN_PLATFORM": platform, "_NATIVE_PLATFORM": "win32" if platform == "windows" else "linux",
                 "app_config": config, "ConfigError": ValueError})
            app = methods()
            app.config_path = "synthetic-path"
            app.server = object()
            app.file_drag = SimpleNamespace(phone_zone=None, wake=lambda: None) if platform == "windows" else None
            app.phone_zone = None
            self.enterContext(mock.patch.dict("sys.modules",
                desktop_context_win=SimpleNamespace(DesktopContextAdapter=self.adapter_factory),
                phone_zone_qt=SimpleNamespace(PhoneZoneQt=self.zone_factory)))
        app.desktop_context = None
        return app

    def test_pair_remove_repair_reconciles_services_on_each_desktop(self):
        for platform in ("macos", "windows", "linux"):
            with self.subTest(platform=platform):
                app = self.fixture(platform)
                app._sync_mobile_services()
                self.feed_factory.assert_not_called()
                self.zone_factory.assert_not_called()
                self.saved["peers"] = [phone()]
                app._sync_mobile_services()
                app._sync_mobile_services()
                if platform != "linux":
                    self.feed_factory.assert_called_once()
                    self.feed.start.assert_called_once()
                    self.zone_factory.assert_called_once()
                else:
                    self.feed_factory.assert_not_called()
                    self.zone_factory.assert_not_called()
                self.saved["peers"] = []
                app._sync_mobile_services()
                if platform != "linux":
                    self.feed.stop.assert_called_once()
                    self.zone.close.assert_called_once()
                    drag = app.controller.file_drag if platform == "macos" else app.file_drag
                    self.assertIsNone(drag.phone_zone)
                self.assertIsNone(app.desktop_context)
                self.saved["peers"] = [phone()]
                app._sync_mobile_services()
                if platform != "linux":
                    self.assertEqual(self.feed_factory.call_count, 2)
                    self.assertEqual(self.zone_factory.call_count, 2)


if __name__ == "__main__":
    unittest.main()
