"""Mobile visibility and saved phone trust gate desktop pairing."""
import ast
import importlib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tempfile

from core import feature_flags, pairing, protocol
from core.tests.app_methods import load_methods
from core.tests.phone_features import phone_features

ROOT = Path(__file__).resolve().parents[2]


class DesktopPhoneGateTests(unittest.TestCase):
    def test_shipping_sidebars_hide_mobile_and_app_beam(self):
        for module in ("mac_app.pages", "win_app.pages_win"):
            with self.subTest(platform=module):
                pages = importlib.import_module(module)
                self.assertNotIn("mobile", pages.KEYS)
                self.assertNotIn("app-beam", pages.KEYS)
                self.assertEqual(pages.page_for_destination("mobile"), "overview")

    def test_gate_closing_after_start_refuses_a_phone_confirmation(self):
        from core.tests.test_pairing_v3 import Rig
        rig = Rig()
        rig.host.peer_allowed = feature_flags.phone_peer_allowed
        rig.begin()
        client = rig.client(platform="ios", port=0)
        with phone_features(True):
            answer = rig.host.handle(client.start(), "192.0.2.1")
            confirm = client.accept(answer)
        with phone_features(False):
            reply = rig.host.handle(confirm, "192.0.2.1")
        self.assertEqual(reply["error"], pairing.ERROR_REFUSED)
        self.assertFalse(rig.host_book.stored)

    def test_both_sidebars_and_saved_destination_hide_mobile_without_phone_features(self):
        for module, opening_args in (("mac_app.pages", (True, True, True)),
                                     ("win_app.pages_win", (False,))):
            with self.subTest(platform=module), phone_features(False):
                pages = importlib.import_module(module)
                self.assertEqual(pages.KEYS, ("overview", "crossing", "features", "design",
                                              "transfers", "audio", "computers", "readiness", "app"))
                self.assertEqual(pages.page_for_destination("mobile"), "overview")
                self.assertEqual(pages.opening_page("mobile", *opening_args), "overview")

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_direct_mobile_entry_selects_mobile_and_opens_pairing(self):
        for path, cls in (("mac_app/kvm_bridge_app.py", "ControlWindow"),
                          ("win_app/kvm_bridge_win.py", "BeamerApp")):
            with self.subTest(platform=path):
                if cls == "BeamerApp":
                    tree = ast.parse((ROOT / path).read_text())
                    cls = next(node.name for node in tree.body if isinstance(node, ast.ClassDef)
                               and any(isinstance(child, ast.FunctionDef) and child.name == "_pair_mobile"
                                       for child in node.body))
                methods = load_methods(path, cls, ["_pair_mobile"], {})
                owner = Mock()
                owner._pairing_open = False
                owner._mobile_unlocked.return_value = False
                methods._pair_mobile(owner)
                owner._select_page.assert_called_once_with("mobile")
                if path.startswith("mac_app/"):
                    owner.mobile_workbench.open_pairing.assert_called_once_with()
                else:
                    self.assertEqual(owner._pairing_owner, "phone")
                    self.assertTrue(owner._pairing_open)
                    owner.mobile_page.set_pairing_open.assert_called_once_with(True)
                    owner._refresh_phone_offer.assert_called_once_with()
                    owner.pairing.cancel_pairing.assert_not_called()

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_repeat_pairing_keeps_the_current_mobile_page_on_both_desktops(self):
        for path, cls, page_attribute in (
            ("mac_app/kvm_bridge_app.py", "ControlWindow", "page"),
            ("win_app/kvm_bridge_win.py", "WindowsApplication", "_page"),
        ):
            with self.subTest(platform=path):
                methods = load_methods(path, cls, ["_pair_mobile"], {})
                owner = Mock()
                setattr(owner, page_attribute, "mobile")
                owner._pairing_open = True
                owner._pairing_owner = "phone"
                methods._pair_mobile(owner)
                owner._select_page.assert_not_called()
                if page_attribute == "page":
                    owner.mobile_workbench.open_pairing.assert_called_once_with()
                else:
                    owner.pocket_pairing.refresh_button.setFocus.assert_called_once_with()
                    owner._refresh_phone_offer.assert_not_called()

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    @patch.object(feature_flags, "PAIRING_QR_VISIBLE", True)
    def test_mac_onboarding_requires_current_trust_and_explicit_pairing_starts_once(self):
        from mac_app.mobile_onboarding import PairingCards, unlocked
        self.assertFalse(unlocked({"mobile_ever_paired": True}))
        phone = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                   protocol.id_text(bytes(range(32))), "", 100)
        self.assertTrue(unlocked({"peers": [phone]}))
        self.assertFalse(unlocked({"peers": [dict(phone, token="invalid")]}))
        service = Mock()
        cards = PairingCards()
        cards.open(service)
        cards.open(service)
        self.assertTrue(cards.live)
        service.begin_pairing.assert_called_once_with()
        cards.cancel(service)
        self.assertFalse(cards.live)
        service.cancel_pairing.assert_called_once_with()

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_qt_mobile_unlock_requires_current_trust_and_fresh_settings(self):
        path = "win_app/kvm_bridge_win.py"
        tree = ast.parse((ROOT / path).read_text())
        cls = next(node.name for node in tree.body if isinstance(node, ast.ClassDef)
                   and any(isinstance(child, ast.FunctionDef) and child.name == "_mobile_unlocked"
                           for child in node.body))
        methods = load_methods(path, cls, ["_mobile_unlocked"], {})
        owner = SimpleNamespace(_window_settings=lambda: {"mobile_ever_paired": True})
        self.assertFalse(methods._mobile_unlocked(owner))
        phone = pairing.peer_entry(bytes([2]) * 16, "Synthetic phone", "ios", 0,
                                   protocol.id_text(bytes(range(32))), "", 100)
        owner._window_settings = lambda: {"peers": [phone]}
        self.assertTrue(methods._mobile_unlocked(owner))
        owner._window_settings_stale = True
        self.assertFalse(methods._mobile_unlocked(owner))
        owner._window_settings_stale = False
        owner._window_settings = lambda: {"peers": [dict(phone, token="invalid")]}
        self.assertFalse(methods._mobile_unlocked(owner))

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_saved_phone_trust_survives_normalised_settings_round_trips(self):
        import copy
        import json
        from core.tests.test_mobile_pairing_config import disk_adapters, peer, MAC, WIN, mac_config, win_flat
        phone = peer(2, "ios", 0, send=True, host="192.0.2.18", hw="synthetic",
                     side="left", way_back="right", future_phone_setting={"kept": True},
                     token=protocol.id_text(bytes(range(32))))
        phone.pop("desktop_context")
        expected = dict(phone, send=False, host="", hw="", side="", side_set_at=0,
                        side_by="", jump_key="", desktop_context=dict(
                            enabled=False, window_titles=False, media=False, presentation=False, notes=False))
        expected.pop("way_back")
        with tempfile.TemporaryDirectory() as folder:
            store, qt, _path = disk_adapters(Path(folder))
            for platform in ("mac", "qt"):
                with self.subTest(platform=platform):
                    settings = store._fresh()
                    settings["peers"] = [copy.deepcopy(phone)]
                    settings["mobile_ever_paired"] = True
                    if platform == "mac":
                        store._write(settings)
                        loaded = store.load_settings()
                        loaded = MAC["_merge_config"](loaded, mac_config(loaded, appearance="light"))
                        store.save_settings(loaded)
                        saved = json.loads(store.path.read_text())
                    else:
                        path = Path(folder) / "qt-settings.json"
                        qt["_write_json"](path, settings)
                        loaded = qt["load_settings"](path)
                        WIN["_apply_flat"](loaded, win_flat(loaded, appearance="light"))
                        qt["write_settings"](path, loaded)
                        saved = json.loads(path.read_text())
                    self.assertEqual(saved["peers"], [expected])
                    self.assertTrue(saved["mobile_ever_paired"])
