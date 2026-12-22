"""Phone pairings must survive each desktop's legacy flat settings view.

Only selected AST nodes are executed: neither platform module nor its test package is imported.
"""

import ast
import base64
import copy
import dataclasses
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import colour_catalogue, crossing_state, peerlist, protocol, return_edge, ways, virtual_desktops, feature_flags
from core import crossing_gate, crossing_resistance, desktop_shortcuts_wire, node_mode, node_storage
from core import input_mode_audit, screen_options
from core.file_transfer import valid_receive_peers
from core import audio_product, beam_source, media_key_policy, phone_zone, pinned_portal, profile_preferences, profiles
from core import clipboard as clipboard_core
from core.desktop_context_wire import permissions as context_permissions
from core.tests.app_methods import load_methods
from core.settings_catalogue import CONTROL_DEFAULTS, merged_crossing_controls
from core.feature_panels import SETTING_ROWS
from core.shortcut_customiser import valid_application_shortcuts


ROOT = Path(__file__).resolve().parents[2]


def selected_nodes(relative_path, names, namespace):
    path = ROOT / relative_path
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    nodes = []
    found = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            selected = {node.name} & set(names)
        elif isinstance(node, ast.Assign):
            selected = {target.id for target in node.targets if isinstance(target, ast.Name)} & set(names)
        else:
            selected = set()
        if selected:
            nodes.append(node)
            found |= selected
    missing = set(names) - found
    if missing:
        raise AssertionError(f"Source functions or constants missing: {sorted(missing)}")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def namespace():
    return dict(__name__=__name__, copy=copy, dataclass=dataclasses.dataclass,
                field=dataclasses.field, fields=dataclasses.fields, peerlist=peerlist, feature_flags=feature_flags,
                protocol=protocol, return_edge=return_edge, ways=ways, virtual_desktops=virtual_desktops,
                colour_catalogue=colour_catalogue,
                clipboard_core=clipboard_core, Path=Path, context_permissions=context_permissions,
                crossing_gate=crossing_gate, crossing_gate_module=crossing_gate,
                _crossing_gate=crossing_gate, crossing_resistance=crossing_resistance,
                screen_options=screen_options, desktop_shortcuts_wire=desktop_shortcuts_wire,
                node_mode=node_mode, node_storage=node_storage,
                input_mode_audit=input_mode_audit, CONTROL_DEFAULTS=CONTROL_DEFAULTS,
                merged_crossing_controls=merged_crossing_controls,
                valid_application_shortcuts=valid_application_shortcuts, SETTING_ROWS=SETTING_ROWS)


MAC_CROSSING = selected_nodes("mac_app/crossing.py", ("DEFAULT_CROSSING", "CORNERS", "METHODS"), namespace())
MAC_CONFIG = selected_nodes("mac_app/config.py", ("DEFAULT_KEY_MAP", "Config"),
                            {**namespace(), "DEFAULT_CROSSING": MAC_CROSSING["DEFAULT_CROSSING"]})
MAC = selected_nodes("mac_app/settings_store.py", (
    "SETTINGS_ONLY", "MOVED_CROSSING", "ZONE_KINDS", "PEER_DEFAULTS", "config_to_raw",
    "_corner_edge", "_zones_for", "_apply_zones", "_crossing_from_zones", "raw_from_settings",
    "_entry_from_config", "_rename_zones", "_merge_config"),
    {**namespace(), **MAC_CROSSING,
     "config_module": SimpleNamespace(DEFAULT_CROSSING=MAC_CROSSING["DEFAULT_CROSSING"],
                                      key_map_style=lambda _mapping: None)})
WIN = selected_nodes("win_app/app_config.py", (
    "Config", "_ELSEWHERE", "KEPT_FIELDS", "KINDS", "EDGES", "CORNERS", "_stamp", "_text", "_flag",
    "_peer_entry", "_zone_fields", "_zones_of", "_flat_from_settings", "_apply_flat", "config_to_dict"),
    {**namespace(), "sys": sys, "validate_config": lambda _config: None})


def machine_id(number):
    return base64.urlsafe_b64encode(bytes([number]) * 16).decode().rstrip("=")


def peer(number, platform, port, **changes):
    result = {**copy.deepcopy(MAC["PEER_DEFAULTS"]), "id": machine_id(number), "name": platform.title(),
              "platform": platform, "port": port, "token": f"synthetic-{platform}-{number}",
              "host": "" if port == 0 else f"192.0.2.{number}", "side": "" if port == 0 else "right",
              "side_set_at": 17 if port else 0, "side_by": machine_id(number), "linked": True}
    result.update(changes)
    return result


def settings(peers):
    return dict(schema=6, machine_id=machine_id(1), name="Test desktop", port=protocol.DEFAULT_PORT,
                shortcut=True, peers=copy.deepcopy(peers), zones=[
                    dict(peer=p["id"], kind="edge") for p in peers if p["port"] != 0],
                migrated_token_sha256="", crossing=copy.deepcopy(MAC_CROSSING["DEFAULT_CROSSING"]),
                appearance="dark")


def mac_config(base, **changes):
    raw = MAC["raw_from_settings"](base)
    known = {field.name for field in dataclasses.fields(MAC_CONFIG["Config"])}
    cfg = MAC_CONFIG["Config"](**{key: value for key, value in raw.items() if key in known})
    return dataclasses.replace(cfg, **changes)


def win_flat(base, **changes):
    cfg = WIN["Config"](host="", port=base["port"], auth_token="")
    flat = WIN["config_to_dict"](cfg)
    flat.update(WIN["_flat_from_settings"](base))
    flat.update(changes)
    return flat


def disk_adapters(folder):
    """Execute real settings IO and migration methods without importing either GUI package."""
    common = {**namespace(), "json": json, "os": os, "shutil": shutil, "tempfile": tempfile,
              "threading": threading, "time": time, "LOGGER": logging.getLogger(__name__),
              "profiles": profiles, "profile_preferences": profile_preferences,
              "crossing_state": crossing_state, "SCHEMA": 6, "MAX_PEERS": 32,
              "PROFILE_APP_VERSION": profiles.APP_VERSION, "audio_product": audio_product,
              "new_machine_id": lambda: machine_id(1),
              "is_machine_id": lambda value: protocol.read_id(value) is not None}
    constants = selected_nodes("mac_app/crossing.py", ("DEFAULT_CROSSING", "EDGES", "CORNERS", "METHODS"), namespace())
    dock = selected_nodes("mac_app/dock_visibility.py", ("DEFAULT_SHOW_IN_DOCK", "DEFAULT_SHOW_IN_TRAY",
                          "complete_settings", "validate_settings"), {})
    def missing_legacy(path):
        raise FileNotFoundError(path)
    mac_namespace = {**common, **constants, "SettingsError": ValueError,
                     "valid_receive_peers": valid_receive_peers,
                     "beam_source": beam_source, "phone_zone": phone_zone, "pinned_portal": pinned_portal,
                     "media_key_policy": media_key_policy, "dock_visibility": SimpleNamespace(**dock),
                     "config_module": SimpleNamespace(DEFAULT_CROSSING=constants["DEFAULT_CROSSING"],
                         load_config=missing_legacy, ConfigError=ValueError)}
    selected_nodes("mac_app/settings_store.py", (
        "SETTINGS_ONLY", "MOVED_CROSSING", "ZONE_KINDS", "PEER_DEFAULTS", "CLIPBOARD_DEFAULTS",
        "FILE_DEFAULTS", "PHONE_ZONE_DEFAULTS", "PHONE_ZONE_POSITIONS", "PHONE_ZONE_SIZES",
        "_normalise_phone_zone", "_validate_display_peers", "_rename_zones", "_without_profile_state",
        "_backup_before_profile_upgrade"), mac_namespace)
    store_type = load_methods("mac_app/settings_store.py", "SettingsStore", (
        "_fresh", "_complete", "_check", "_ensure_zones", "_write", "_read", "_save_settings",
        "save_settings", "load_settings", "_file_state", "current", "add_peer", "remove_peer",
        "_reimport", "_legacy_config"), mac_namespace)
    store = store_type()
    store.path = folder / "mac" / "settings.json"
    store.legacy_path = store.path.with_name("config.json")
    store.lock = threading.RLock()
    store._cache = None
    store.on_change = None
    store.profile_load_notes = set()
    store._profile_load_notes_seen = set()
    store._write(store._fresh())
    qt = selected_nodes("win_app/app_config.py", (
        "CROSSING_PLATFORM", "_remember_profile_notes", "legacy_config_path", "migrate", "load_settings", "write_settings",
        "_read_object", "_refuse_unreadable_target", "_write_json", "_without_profile_state",
        "_backup_before_profile_upgrade"),
        {**common, "sys": sys, "SettingsFileError": ValueError, "ConfigError": ValueError,
         "portable_runtime": SimpleNamespace(enabled=lambda: False), "_PROFILE_LOAD_NOTES": {},
         "settings_changed": lambda: None})
    return store, qt, folder / "qt" / "settings.json"


class DurablePhoneOnboardingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.store, self.qt, self.qt_path = disk_adapters(Path(self.tmp.name))

    def valid_phone(self):
        return peer(2, "ios", 0, token=protocol.id_text(bytes(range(32))), in_use=False)

    def test_fresh_settings_are_locked_on_both_desktops(self):
        self.assertIs(self.store.load_settings().get("mobile_ever_paired"), False)
        self.assertIs(self.qt["load_settings"](self.qt_path).get("mobile_ever_paired"), False)

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_existing_phone_migration_survives_restart_and_locks_after_unpair(self):
        for path, load, write in ((self.store.path, self.store.load_settings, self.store._write),
                                 (self.qt_path, lambda: self.qt["load_settings"](self.qt_path),
                                  lambda data: self.qt["_write_json"](self.qt_path, data))):
            with self.subTest(platform=path.parent.name):
                data = load()
                data.pop("mobile_ever_paired", None)
                data["peers"] = [self.valid_phone()]
                write(data)
                saved = load()
                self.assertIs(saved.get("mobile_ever_paired"), True)
                self.assertIs(json.loads(path.read_text())["mobile_ever_paired"], True)
                saved["peers"] = []
                write(saved)
                cache = path.with_name("synthetic-layout-cache.json")
                cache.write_text("{}")
                cache.unlink()
                self.store._cache = None
                self.assertIs(load().get("mobile_ever_paired"), False)

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_mac_success_commits_peer_and_flag_together(self):
        self.store.add_peer(self.valid_phone())
        disk = json.loads(self.store.path.read_text())
        self.assertEqual(disk["peers"][0]["id"], machine_id(2))
        self.assertIs(disk.get("mobile_ever_paired"), True)
        self.store.remove_peer(self.valid_phone()["token"])
        self.store._cache = None
        self.assertIs(self.store.load_settings().get("mobile_ever_paired"), False)

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_mac_failed_atomic_replace_keeps_disk_and_memory_locked(self):
        self.store.load_settings()
        original = self.store.path.read_bytes()
        with mock.patch.object(os, "replace", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(ValueError):
                self.store.add_peer(self.valid_phone())
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertIs(self.store.current().get("mobile_ever_paired"), False)
        self.assertEqual(self.store.current()["peers"], [])

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_qt_peer_save_commits_peer_and_flag_together_or_neither_on_failure(self):
        methods = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ("_store_peer",),
                               {"app_config": SimpleNamespace(**self.qt, SETTINGS_LOCK=threading.RLock()),
                                "ConfigError": ValueError, "peerlist": peerlist, "ways": ways,
                                "crossing_state": crossing_state, "copy": copy, "time": time})
        controller = methods()
        controller.config_path = self.qt_path
        controller._own_displays = lambda: {}
        controller._layout_capable = set
        controller._carry_crossing = lambda outcome, **kw: self.qt["write_settings"](self.qt_path, outcome["settings"])
        self.qt["load_settings"](self.qt_path)
        original = self.qt_path.read_bytes()
        with mock.patch.object(os, "replace", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                controller._store_peer(self.valid_phone(), None)
        self.assertEqual(self.qt_path.read_bytes(), original)
        controller._store_peer(self.valid_phone(), None)
        saved = self.qt["load_settings"](self.qt_path)
        self.assertEqual(saved["peers"][0]["id"], machine_id(2))
        self.assertIs(saved.get("mobile_ever_paired"), True)

    def test_flat_settings_cannot_grant_or_erase_the_local_flag(self):
        for initial in (False, True):
            base = settings([])
            base["mobile_ever_paired"] = initial
            self.assertNotIn("mobile_ever_paired", MAC["raw_from_settings"](base))
            saved = MAC["_merge_config"](base, mac_config(base, appearance="light"))
            self.assertIs(saved.get("mobile_ever_paired"), initial)
            flat = win_flat(base, mobile_ever_paired=not initial)
            WIN["_apply_flat"](base, flat)
            self.assertIs(base.get("mobile_ever_paired"), initial)


class FirstDesktopTests(unittest.TestCase):
    def test_phone_only_list_has_no_flat_desktop(self):
        self.assertIsNone(peerlist.first_desktop([peer(2, "ios", 0), peer(3, "android", 0)]))
        self.assertIsNone(peerlist.first_desktop([]))

    def test_mixed_order_uses_first_desktop_and_keeps_legacy_entries(self):
        phone = peer(2, "ios", 0)
        first = peer(3, "windows", 24820)
        second = peer(4, "linux", 24820)
        self.assertIs(peerlist.first_desktop([phone, first, second]), first)
        self.assertIs(peerlist.first_desktop([first, phone, second]), first)
        legacy = {"token": "synthetic-legacy", "from_1_4": True}
        self.assertIs(peerlist.first_desktop([phone, legacy]), legacy)


class MacPhonePairingConfigTests(unittest.TestCase):
    def test_phone_only_flat_view_has_empty_desktop_credentials_and_nonzero_listener_port(self):
        base = settings([peer(2, "ios", 0), peer(3, "android", 0)])
        raw = MAC["raw_from_settings"](base)
        self.assertEqual((raw["host"], raw["auth_token"], raw["pc_name"]), ("", "", ""))
        self.assertEqual(raw["port"], protocol.DEFAULT_PORT)

    def test_mixed_flat_view_reads_desktop_after_phone(self):
        desktop = peer(3, "windows", 34999)
        base = settings([peer(2, "ios", 0), desktop])
        raw = MAC["raw_from_settings"](base)
        self.assertEqual((raw["host"], raw["port"], raw["auth_token"]),
                         (desktop["host"], desktop["port"], desktop["token"]))
        self.assertEqual(raw["crossing"]["edge"], desktop["side"])

    def test_saving_own_preferences_does_not_drop_or_rewrite_phone_pairings(self):
        base = settings([peer(2, "ios", 0), peer(3, "android", 0)])
        before = copy.deepcopy(base)
        saved = MAC["_merge_config"](base, mac_config(base, appearance="light"))
        self.assertEqual(saved["peers"], before["peers"])
        self.assertEqual(saved["zones"], [])
        self.assertEqual(saved["appearance"], "light")
        self.assertEqual(base, before)

    def test_changing_desktop_address_keeps_phone_and_desktop_arrangement(self):
        base = settings([peer(2, "ios", 0), peer(3, "windows", 24820)])
        phone = copy.deepcopy(base["peers"][0])
        zones = copy.deepcopy(base["zones"])
        saved = MAC["_merge_config"](base, mac_config(base, host="192.0.2.99", pc_name="Renamed desktop"))
        self.assertEqual(saved["peers"][0], phone)
        self.assertEqual(saved["peers"][1]["host"], "192.0.2.99")
        self.assertEqual(saved["peers"][1]["side_set_at"], 17)
        self.assertEqual(saved["zones"], zones)

    def test_new_desktop_is_added_beside_existing_phones(self):
        base = settings([peer(2, "ios", 0)])
        saved = MAC["_merge_config"](base, mac_config(base, auth_token="synthetic-new-desktop",
                                                     host="192.0.2.99", pc_name="New desktop"))
        self.assertEqual(saved["peers"][0], base["peers"][0])
        self.assertEqual(len(saved["peers"]), 2)
        self.assertEqual(peerlist.first_desktop(saved["peers"])["token"], "synthetic-new-desktop")
        self.assertFalse(any(zone["peer"] == base["peers"][0]["id"] for zone in saved["zones"]))

    def test_clearing_flat_desktop_removes_only_that_desktop(self):
        base = settings([peer(2, "ios", 0), peer(3, "windows", 24820), peer(4, "linux", 24820)])
        saved = MAC["_merge_config"](base, mac_config(base, auth_token=""))
        self.assertEqual([p["id"] for p in saved["peers"]], [machine_id(2), machine_id(4)])
        self.assertEqual([z["peer"] for z in saved["zones"]], [machine_id(4)])

    def test_add_peer_does_not_give_a_phone_a_desktop_side_or_zone(self):
        methods = load_methods("mac_app/settings_store.py", "SettingsStore", ("add_peer",),
                               {"copy": copy, "peerlist": peerlist, "SettingsError": ValueError,
                                "crossing_state": crossing_state, "time": time})
        store = methods()
        store.lock = threading.RLock()
        store.saved = settings([])
        store.current = lambda: store.saved
        store.save_settings = lambda value: setattr(store, "saved", value)
        phone = peer(2, "ios", 0)
        store.add_peer(phone)
        self.assertEqual(store.saved["peers"], [phone])
        self.assertEqual(store.saved["zones"], [])
        self.assertEqual(phone["side"], "")

    def test_phone_first_does_not_make_a_current_desktop_edit_look_stale(self):
        methods = load_methods("mac_app/settings_store.py", "SettingsStore", ("_without_stale_pairing",),
                               {"dataclasses": dataclasses, "raw_from_settings": MAC["raw_from_settings"],
                                "peerlist": peerlist})
        base = settings([peer(2, "ios", 0), peer(3, "windows", 24820)])
        token = base["peers"][1]["token"]
        changed = mac_config(base, host="192.0.2.99", pc_name="New address", send_to_windows=False)
        result = methods._without_stale_pairing(changed, base, token)
        self.assertEqual(result.host, changed.host)
        self.assertEqual(result.pc_name, changed.pc_name)
        self.assertFalse(result.send_to_windows)

    def test_genuinely_stale_desktop_edit_uses_new_desktop_and_keeps_own_preferences(self):
        methods = load_methods("mac_app/settings_store.py", "SettingsStore", ("_without_stale_pairing",),
                               {"dataclasses": dataclasses, "raw_from_settings": MAC["raw_from_settings"],
                                "peerlist": peerlist})
        old = settings([peer(2, "ios", 0), peer(3, "windows", 24820)])
        stale = mac_config(old, appearance="light")
        current = settings([peer(2, "ios", 0), peer(4, "linux", 24820)])
        result = methods._without_stale_pairing(stale, current, stale.auth_token)
        self.assertEqual(result.auth_token, current["peers"][1]["token"])
        self.assertEqual(result.host, current["peers"][1]["host"])
        self.assertEqual(result.appearance, "light")

    def test_phone_pairing_does_not_trigger_a_settings_reload_on_every_refresh(self):
        methods = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ("_follow_first_peer",),
                               {"peerlist": peerlist})
        for peers in ([peer(2, "ios", 0)], [peer(2, "ios", 0), peer(3, "windows", 24820)]):
            with self.subTest(desktop_present=len(peers) > 1):
                desktop = peerlist.first_desktop(peers)
                window = methods()
                reloads = []
                window.controller = SimpleNamespace(book=SimpleNamespace(peers=lambda: peers, read=lambda: peers),
                                                    cfg=SimpleNamespace(auth_token=desktop["token"] if desktop else ""))
                window.peers_changed = lambda: reloads.append(True)
                window._follow_first_peer()
                self.assertEqual(reloads, [])


class QtPhonePairingConfigTests(unittest.TestCase):
    def test_phone_only_flat_view_retains_listener_port_and_empty_remote_credentials(self):
        flat = WIN["_flat_from_settings"](settings([peer(2, "ios", 0), peer(3, "android", 0)]))
        self.assertEqual((flat["auth_token"], flat["mac_host"]), ("", ""))
        self.assertEqual(flat["port"], protocol.DEFAULT_PORT)

    def test_mixed_flat_view_reads_the_desktop_after_a_phone(self):
        desktop = peer(3, "macos", 34999)
        flat = WIN["_flat_from_settings"](settings([peer(2, "android", 0), desktop]))
        self.assertEqual((flat["auth_token"], flat["mac_host"], flat["paired_with"]),
                         (desktop["token"], desktop["host"], desktop["name"]))
        self.assertEqual(flat["mac_return_edge"], desktop["side"])

    def test_phone_only_preferences_save_keeps_pairings(self):
        base = settings([peer(2, "ios", 0), peer(3, "android", 0)])
        phones = copy.deepcopy(base["peers"])
        WIN["_apply_flat"](base, win_flat(base, appearance="light"))
        self.assertEqual(base["peers"], phones)
        self.assertEqual(base["zones"], [])
        self.assertEqual(base["appearance"], "light")

    def test_edit_desktop_in_mixed_list_preserves_phone_and_zones(self):
        base = settings([peer(2, "android", 0), peer(3, "macos", 24820)])
        phone, zones = copy.deepcopy(base["peers"][0]), copy.deepcopy(base["zones"])
        WIN["_apply_flat"](base, win_flat(base, mac_host="192.0.2.99", paired_with="New name", send_to_mac=False))
        self.assertEqual(base["peers"][0], phone)
        self.assertEqual(base["peers"][1]["host"], "192.0.2.99")
        self.assertFalse(base["peers"][1]["send"])
        self.assertEqual(base["zones"], zones)

    def test_new_desktop_token_replaces_only_first_desktop(self):
        base = settings([peer(2, "ios", 0), peer(3, "macos", 24820), peer(4, "linux", 24820)])
        phone, second = copy.deepcopy(base["peers"][0]), copy.deepcopy(base["peers"][2])
        WIN["_apply_flat"](base, win_flat(base, auth_token="synthetic-replacement"))
        self.assertEqual(base["peers"][0], phone)
        self.assertEqual(base["peers"][2], second)
        self.assertEqual(base["peers"][1]["token"], "synthetic-replacement")
        self.assertEqual(base["peers"][1]["side_set_at"], 17)
        self.assertEqual(base["zones"][0]["peer"], "")
        self.assertEqual(base["zones"][1]["peer"], second["id"])

    def test_new_desktop_beside_phone_only_pairings_keeps_the_phones(self):
        base = settings([peer(2, "android", 0)])
        phone = copy.deepcopy(base["peers"][0])
        WIN["_apply_flat"](base, win_flat(base, auth_token="synthetic-new-desktop", mac_host="192.0.2.99"))
        self.assertIn(phone, base["peers"])
        self.assertEqual(peerlist.first_desktop(base["peers"])["token"], "synthetic-new-desktop")
        self.assertEqual(base["zones"], [])

    def test_listener_port_changes_do_not_make_phone_pairings_dialable(self):
        base = settings([peer(2, "ios", 0), peer(3, "macos", protocol.DEFAULT_PORT)])
        WIN["_apply_flat"](base, win_flat(base, port=34999))
        self.assertEqual(base["peers"][0]["port"], 0)
        self.assertEqual(base["peers"][1]["port"], 34999)


if __name__ == "__main__":
    unittest.main()
