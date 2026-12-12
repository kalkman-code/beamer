"""Synthetic config and native Files controls for the pinned portal."""
import tempfile
from dataclasses import replace
from pathlib import Path
import unittest
from types import SimpleNamespace, MethodType
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
import app_config
from core import protocol, settings_sync
from pinned_portal_settings import PinnedPortalSettings


class PinnedPortalSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_local_pinned_config_round_trips_without_enabling_capture_or_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            config = app_config.default_config()
            self.assertFalse(config.pinned_portal["enabled"])
            self.assertEqual(config.pinned_portal["idle_opacity"], 30)
            target = {"enabled": True, "receive_enabled": True, "peer_id": protocol.id_text(b"p" * 16),
                      "screen_id": "primary", "position": "top_left", "size": "standard", "idle_opacity": 45}
            app_config.save_config(path, replace(config, pinned_portal=target, files_receive=False))
            restored = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual(restored.pinned_portal, target)
            self.assertFalse(restored.files_receive)
            self.assertNotIn("pinned_portal", settings_sync.pc_values(restored))

    def test_choice_boxes_are_wide_enough_for_a_long_translated_name(self):
        state = {"config": {"enabled": False, "receive_enabled": False, "peer_id": "", "screen_id": "primary",
                            "position": "right", "size": "standard", "idle_opacity": 30},
                 "peers": [], "displays": [{"id": "primary", "name": "Display", "primary": True}],
                 "supported": True, "reason": "", "text": ""}
        page = PinnedPortalSettings(lambda: state, lambda **value: True)
        self.addCleanup(page.close)
        page.fill(page.screen, [("Основной экран", "primary")], "primary")
        need = page.screen.fontMetrics().horizontalAdvance("Основной экран")
        self.assertGreater(page.screen.minimumWidth(), need)

    def test_controls_keep_explicit_destination_and_save_independent_toggles(self):
        changes = []
        ident = protocol.id_text(b"p" * 16)
        state = {"config": {"enabled": False, "receive_enabled": False, "peer_id": ident,
                 "screen_id": "primary", "position": "right", "size": "standard", "idle_opacity": 30},
                 "peers": [{"id": b"p" * 16, "name": "Desk", "eligible": True}],
                 "displays": [{"id": "primary", "name": "Display", "primary": True}],
                 "supported": True, "reason": "", "text": ""}
        page = PinnedPortalSettings(lambda: state, lambda **value: changes.append(value) or True)
        self.addCleanup(page.close)
        self.assertEqual(page.peer.currentData(), ident)
        self.assertFalse(page.enabled.isChecked())
        self.assertEqual(page.idle_opacity.value(), 30)
        page.enabled.click()
        page.receive.click()
        page.idle_opacity.setValue(60)
        self.assertEqual(changes, [{"enabled": True}, {"receive_enabled": True}, {"idle_opacity": 60}])
        self.assertIn("can accept in Transfers", page.note.text())
        for width in (900, 320):
            page.resize(width, 700)
            page.show()
            self.app.processEvents()
            for choice in (page.peer, page.screen, page.position):
                self.assertLessEqual(choice.width(), 320)
                self.assertLessEqual(choice.mapTo(page, choice.rect().topRight()).x(), page.width())

    def test_files_control_persists_then_shows_native_target_and_hide_revokes_both_toggles(self):
        from kvm_bridge_win import WindowsApplication
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            peer = b"p" * 16
            config = app_config.default_config()
            config.pinned_portal.update(peer_id=protocol.id_text(peer))
            fake = SimpleNamespace(_config=config, _closing=False, _pinned_policy=None,
                _settings_window_active=lambda **_kwargs: False,
                pinned_portal_target=None, _phone_zone_session_ids={}, _phone_zone_session_screen_refs={},
                sender=SimpleNamespace(peers_up=lambda: [peer]), server=SimpleNamespace(links=lambda: []),
                book=SimpleNamespace(peers=lambda: [{"id": protocol.id_text(peer), "name": "Desk",
                    "platform": "windows", "port": 24820}]),
                files=SimpleNamespace(snapshot=lambda: [], offer=lambda *_args, **_kwargs: "transfer"),
                _file_peer_caps=lambda: {peer: ["files_v1"]}, _pinned_portal_allowed=lambda: True,
                _phone_zone_capacity=lambda: True)
            def persist():
                app_config.save_config(path, config)
                return True
            fake._persist = persist
            for name in ("_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_offer",
                         "_pinned_portal_policy", "_pinned_portal_state", "_set_pinned_portal", "_tick_pinned_portal"):
                setattr(fake, name, MethodType(getattr(WindowsApplication, name), fake))
            with patch("pinned_portal_qt.placement_available", return_value=True):
                page = PinnedPortalSettings(fake._pinned_portal_state, fake._set_pinned_portal)
                self.addCleanup(page.close)
                fake.pinned_portal_settings = page
                page.enabled.click()
                self.addCleanup(fake.pinned_portal_target.close)
                self.assertTrue(fake.pinned_portal_target.target.isVisible())
                self.assertTrue(app_config.load_config(path, unpaired_ok=True).pinned_portal["enabled"])
                page.receive.click()
                fake.pinned_portal_target.target.hide_button.click()
                restored = app_config.load_config(path, unpaired_ok=True).pinned_portal
                self.assertFalse(restored["enabled"])
                self.assertFalse(restored["receive_enabled"])
                self.assertEqual(restored["peer_id"], protocol.id_text(peer))
                self.assertFalse(fake.pinned_portal_target.target.isVisible())

    def test_acknowledged_wayland_target_uses_independent_safe_session_for_deliberate_drop(self):
        import kvm_bridge_win
        from core import pinned_portal
        from unittest.mock import Mock
        safe = [True]
        fake = SimpleNamespace(_phone_zone_allowed=lambda: True,
            _pinned_session_safety=SimpleNamespace(safe=lambda: safe[0]))
        allowed = MethodType(kvm_bridge_win.WindowsApplication._pinned_portal_allowed, fake)
        config = {"enabled": True, "peer_id": protocol.id_text(b"p" * 16)}
        offers = Mock(return_value="transfer")
        policy = pinned_portal.Controller(offers, [{"id": b"p" * 16, "name": "Desk", "platform": "linux",
            "port": 24820, "connected": True, "caps": ["files_v1"]}], lambda: config, allowed=allowed)
        with tempfile.TemporaryDirectory() as directory, patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "linux"), \
                patch.object(kvm_bridge_win.sys, "platform", "linux"), \
                patch.object(kvm_bridge_win.platform_parts, "WAYLAND", True), \
                patch("pinned_portal_qt.placement_available", return_value=True):
            path = Path(directory).resolve() / "source.txt"
            path.write_text("source", encoding="utf-8")
            self.assertEqual(policy.enter()["state"], "candidate")
            self.assertEqual(policy.drop([path])["state"], "sent")
            offers.assert_called_once_with(b"p" * 16, (path,))
            policy.enter()
            safe[0] = False
            self.assertEqual(policy.drop([path])["state"], "refused")
            self.assertEqual(offers.call_count, 1)


if __name__ == "__main__":
    unittest.main()
