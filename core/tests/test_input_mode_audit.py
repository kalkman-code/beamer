"""Exercise real persistence and caller methods without importing either desktop application."""

import copy
from dataclasses import replace
import hashlib
import json
import logging
import os
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import colour_catalogue, input_mode_audit, profile_preferences, settings_sync, crossing_state, node_mode, node_storage
from core import audio_product, feature_flags
from core.tests.app_methods import load_methods
from core.tests.test_input_source_settings import MAC_CONFIG, WIN_CONFIG
from core.tests.test_mobile_pairing_config import MAC, selected_nodes, settings, mac_config


LOGGER = logging.getLogger("input-mode-audit-test")
BOTH = dict(input_mode="both", mouse_only=False)
MOUSE = dict(input_mode="mouse", mouse_only=True)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        common = dict(copy=copy, json=json, os=os, tempfile=tempfile, threading=threading,
                      time=time, Path=Path, LOGGER=LOGGER, input_mode_audit=input_mode_audit,
                      node_mode=node_mode, node_storage=node_storage,
                      colour_catalogue=colour_catalogue, profile_preferences=profile_preferences,
                      SCHEMA=6, _backup_before_profile_upgrade=lambda _path: None,
                      SettingsError=ValueError, SettingsFileError=ValueError)
        cls = load_methods("mac_app/settings_store.py", "SettingsStore", ["_write", "_migrate"], {
            **MAC, **common, "audio_product": audio_product, "profiles": SimpleNamespace(before_load=lambda value: (value, []),
                                         refresh_preferences=lambda value, **_kw: None),
            "editable_default_config": lambda: mac_config(settings([])),
            "_sha256": lambda value: hashlib.sha256(value.encode()).hexdigest() if value else ""})
        self.mac = cls()
        self.mac.path = self.path
        self.mac.legacy_path = self.path.with_name("config.json")
        self.mac._validate = lambda _cfg: None
        self.mac._fresh = lambda: settings([])
        self.mac.save_settings = self.mac_write
        self.mac._legacy_config = lambda: None
        self.portable = SimpleNamespace(enabled=lambda: False)
        self.pc = selected_nodes("win_app/app_config.py", (
            "CROSSING_PLATFORM", "_refuse_unreadable_target", "_write_json", "load_settings"), {
                **common, "N_": lambda text: text, "tr": lambda text, *_a, **_k: text, "sys": sys, "portable_runtime": self.portable, "PortableStoreError": RuntimeError,
                "feature_flags": feature_flags, "audio_product": audio_product,
                "legacy_config_path": lambda path: path.with_name("config.json"),
                "_read_object": lambda path: json.loads(path.read_text()) if path.exists() else None,
                "migrate": lambda legacy: dict(settings([]), **(legacy or {})),
                "profiles": SimpleNamespace(before_load=lambda value: (value, []),
                                             after_load=lambda value, **_kw: (value, []),
                                             refresh_preferences=lambda value, **_kw: None),
                "crossing_state": SimpleNamespace(migrate=lambda value, *_a: {"settings": value},
                    paired=lambda value, **_kw: {"settings": value}),
                "_remember_profile_notes": lambda *_a: None, "PROFILE_APP_VERSION": "synthetic",
                "settings_changed": lambda: None})

    def seed(self, **values):
        self.path.write_text(json.dumps(dict(settings([]), **values)))

    def mac_write(self, value):
        self.mac._write(value)
        return value

    def pc_write(self, value):
        self.pc["_write_json"](self.path, value)
        return value

    def assert_transition_once(self, action, caller):
        with self.assertLogs(LOGGER, level="INFO") as captured:
            action()
            action()
        self.assertEqual(len(captured.records), 1, captured.output)
        line = captured.records[0].getMessage()
        self.assertIn(f"caller={caller}", line)
        self.assertIn("input_mode=both->mouse", line)
        self.assertIn("mouse_only=False->True", line)
        self.assertEqual(json.loads(self.path.read_text())["input_mode"], "mouse")

    def test_each_storage_boundary_logs_one_combined_transition(self):
        for write in (self.mac_write, self.pc_write):
            with self.subTest(write=write.__name__):
                self.seed(**BOTH)
                self.assert_transition_once(lambda: write(dict(settings([]), **MOUSE)), "settings")

    def test_defaults_and_legacy_migration_are_attributed_on_both_apps(self):
        for platform in ("mac", "pc"):
            for legacy in (None, MOUSE):
                with self.subTest(platform=platform, legacy=legacy):
                    self.path.unlink(missing_ok=True)
                    legacy_path = self.path.with_name("config.json")
                    legacy_path.unlink(missing_ok=True)
                    if legacy is not None:
                        legacy_path.write_text(json.dumps(legacy))
                    self.mac._legacy_config = lambda: mac_config(settings([]), **legacy) if legacy else None
                    action = self.mac._migrate if platform == "mac" else lambda: self.pc["load_settings"](self.path)
                    with self.assertLogs(LOGGER, level="INFO") as captured:
                        action()
                    self.assertEqual(len(captured.records), 1)
                    line = captured.records[0].getMessage()
                    self.assertIn("caller=migration" if legacy else "caller=defaults", line)
                    expected = "mouse" if legacy else "both" if platform == "mac" else "absent"
                    self.assertIn(f"input_mode=uninitialised->{expected}", line)
                    with self.assertNoLogs(LOGGER, level="INFO"):
                        (self.mac_write if platform == "mac" else self.pc_write)(json.loads(self.path.read_text()))

    def test_ui_writers_include_unrelated_mac_save_and_pc_mode_choice(self):
        self.seed(**BOTH)
        cfg = MAC_CONFIG["parse_config"](dict(host="", port=24820, auth_token="", **MOUSE))
        cls = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ["_set_hide_addresses"],
                           dict(replace=replace, config_to_raw=MAC["config_to_raw"], SettingsError=ValueError))
        window = cls()
        window.controller = SimpleNamespace(cfg=cfg, update_config=lambda _cfg: None)
        window.settings_store = SimpleNamespace(save=lambda raw: self.mac_write(dict(settings([]), **raw)))
        # Address privacy now refreshes several Mac views after persistence (ad408baf2).
        window._show_host_field = window._refresh_privacy = lambda: None
        self.assert_transition_once(lambda: window._set_hide_addresses(True), "ui")

        self.seed(**BOTH)
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_set_input_mode"],
                           dict(platform_parts=SimpleNamespace(WAYLAND=False)))
        window = cls()
        window._config = SimpleNamespace(**BOTH)
        window._persist = lambda: bool(self.pc_write(dict(settings([]), **vars(window._config))))
        window.sender = SimpleNamespace(update_config=lambda _cfg: None)
        self.assert_transition_once(lambda: window._set_input_mode("mouse"), "ui")

    def test_peer_design_sync_attributes_stale_local_mode_on_both_apps(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                self.seed(**BOTH)
                adapter = MAC_CONFIG if platform == "mac" else WIN_CONFIG
                cfg = adapter["parse_config" if platform == "mac" else "config_from_dict"](
                    dict(host="", port=24820, auth_token="", design_follow_peer="synthetic-peer", **MOUSE))
                sync = SimpleNamespace(**vars(settings_sync))
                sync.followed_design = lambda *_a, **_kw: dict(cycle=False, path=["synthetic-peer"],
                    changed=False, values={}, set_at=10, by="synthetic-peer")
                sync.DESIGN_KEYS = ()
                filename, classname = ("mac_app/kvm_bridge_app.py", "ControlWindow") if platform == "mac" else (
                    "win_app/kvm_bridge_win.py", "WindowsApplication")
                cls = load_methods(filename, classname, ["_apply_followed_design", *(["_mac_values", "_apply_mac"] if platform == "mac" else [])],
                    dict(settings_sync=sync, config_to_raw=MAC["config_to_raw"], time=time, SettingsError=ValueError))
                window = cls()
                window._design_states = {cfg.design_follow_peer: {}}
                window._followed_version = None
                window._design_path = [cfg.design_follow_peer]
                window._send_same = window._refresh_design_follow = lambda: None
                if platform == "mac":
                    window.controller = SimpleNamespace(cfg=cfg, apply_settings=lambda _cfg: None)
                    def save(raw):
                        self.mac_write(dict(settings([]), **raw))
                        return cfg
                    window.settings_store = SimpleNamespace(save=save)
                    window.own_id = lambda: "synthetic-own"
                    window._load_shared = lambda _raw: None
                else:
                    window._config = cfg
                    window._same_fields = lambda: {}
                    window._design_fields = lambda: ()
                    window._reflect_config = lambda _cfg: None
                    window._persist = lambda: bool(self.pc_write(dict(settings([]), **WIN_CONFIG["config_to_dict"](cfg))))
                self.assert_transition_once(window._apply_followed_design, "settings_sync_from_peer")

    def test_profile_persistence_attributes_injected_transition_on_both_apps(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                self.seed(**BOTH)
                outcome = dict(accepted=True, settings=dict(settings([]), **MOUSE))
                filename, classname = ("mac_app/kvm_bridge_app.py", "ControlWindow") if platform == "mac" else (
                    "win_app/kvm_bridge_win.py", "WindowsApplication")
                cls = load_methods(filename, classname, ["_profile_event"], dict(
                    crossing_state=crossing_state, time=time, SettingsError=ValueError, ConfigError=ValueError,
                    app_config=SimpleNamespace(SETTINGS_LOCK=threading.RLock(), load_settings=lambda _p: settings([]),
                                               CROSSING_PLATFORM=self.pc["CROSSING_PLATFORM"])))
                window = cls()
                window._show_same = lambda: None
                if platform == "mac":
                    window._flush = window._load_ways = window._show_arrangement = lambda: None
                    window._live = window._gone = lambda _p: False
                    def event(*_a, **_kw):
                        self.mac_write(outcome["settings"])
                        return outcome
                    window.controller = SimpleNamespace(crossing_capable=lambda: (), crossing_event=event)
                else:
                    window._config = object()
                    window.config_path = self.path
                    window._crossing_event_args = lambda: {}
                    window.profile_note = SimpleNamespace(hide=lambda: None)
                    window._carry_crossing = lambda result, **options: (self.pc_write(result["settings"])
                        if options.get("phase") != "notify" else None)
                self.assert_transition_once(lambda: window._profile_event(lambda *_a, **_kw: outcome), "profile_switch")

    def test_failed_replace_has_no_transition_and_keeps_old_file(self):
        for write in (self.mac_write, self.pc_write):
            with self.subTest(write=write.__name__):
                self.seed(**BOTH)
                with self.assertNoLogs(LOGGER, level="INFO"), patch.object(os, "replace", side_effect=OSError("synthetic")):
                    with self.assertRaises((OSError, ValueError)):
                        write(dict(settings([]), **MOUSE))
                self.assertEqual(json.loads(self.path.read_text())["input_mode"], "both")

    def test_mac_post_commit_permission_failure_keeps_the_transition_record(self):
        self.seed(**BOTH)
        chmod = os.chmod
        def fail_after_commit(path, mode):
            if path == self.path:
                raise OSError("synthetic")
            chmod(path, mode)
        with self.assertLogs(LOGGER, level="INFO") as captured, patch.object(os, "chmod", side_effect=fail_after_commit):
            with self.assertRaises(ValueError):
                self.mac_write(dict(settings([]), **MOUSE))
        self.assertEqual(len(captured.records), 1)
        self.assertEqual(json.loads(self.path.read_text())["input_mode"], "mouse")

    def test_boolean_only_change_and_untrusted_fields_are_safe(self):
        for write in (self.mac_write, self.pc_write):
            with self.subTest(write=write.__name__):
                self.seed(**BOTH)
                with self.assertLogs(LOGGER, level="INFO") as captured:
                    write(dict(settings([]), input_mode="both", mouse_only=True, token="never-log-this"))
                self.assertEqual(len(captured.records), 1)
                self.assertIn("input_mode=both->both mouse_only=False->True", captured.records[0].getMessage())
                self.assertNotIn("never-log-this", str(captured.output))
        with self.assertLogs(LOGGER, level="INFO") as captured:
            with input_mode_audit.writer("never-log-this"):
                input_mode_audit.record(LOGGER, BOTH, dict(input_mode="never-log-this", mouse_only="never-log-this"))
        self.assertEqual(captured.records[0].getMessage(),
            "input-mode changed caller=settings input_mode=both->invalid mouse_only=False->invalid")

    def test_portable_writer_logs_success_once_and_never_failed_write(self):
        held = dict(BOTH)
        self.portable.enabled = lambda: True
        def write(payload):
            held.clear()
            held.update(payload)
        self.pc["_portable_store"] = lambda _path: SimpleNamespace(read=lambda: held, write=write)
        with self.assertLogs(LOGGER, level="INFO") as captured:
            self.pc_write(MOUSE)
            self.pc_write(MOUSE)
        self.assertEqual(len(captured.records), 1)
        held.update(BOTH)
        self.pc["_portable_store"] = lambda _path: SimpleNamespace(read=lambda: held,
            write=lambda _payload: (_ for _ in ()).throw(RuntimeError("synthetic")))
        with self.assertNoLogs(LOGGER, level="INFO"), self.assertRaises(ValueError):
            self.pc_write(MOUSE)

    def test_first_portable_save_from_an_empty_vault_is_not_suppressed(self):
        held = {}
        self.portable.enabled = lambda: True
        self.pc["_portable_store"] = lambda _path: SimpleNamespace(read=lambda: held, write=held.update)
        with self.assertLogs(LOGGER, level="INFO") as captured:
            self.pc_write(BOTH)
            self.pc_write(BOTH)
        self.assertEqual(len(captured.records), 1)
        self.assertIn("input_mode=absent->both mouse_only=absent->False", captured.records[0].getMessage())

    def test_equivalent_legacy_fallback_does_not_hide_field_addition_or_removal(self):
        for write in (self.mac_write, self.pc_write):
            with self.subTest(write=write.__name__):
                self.seed(mouse_only=False)
                with self.assertLogs(LOGGER, level="INFO") as captured:
                    write(dict(settings([]), **BOTH))
                    write(dict(settings([]), mouse_only=False))
                self.assertEqual(len(captured.records), 2)
                self.assertIn("input_mode=absent->both mouse_only=False->False", captured.records[0].getMessage())
                self.assertIn("input_mode=both->absent mouse_only=False->False", captured.records[1].getMessage())

    def test_origin_is_restored_after_failure_and_does_not_cross_threads(self):
        def record():
            input_mode_audit.record(LOGGER, BOTH, MOUSE)
        with self.assertLogs(LOGGER, level="INFO") as captured:
            with input_mode_audit.writer("migration"):
                thread = threading.Thread(target=record)
                thread.start()
                thread.join()
                with self.assertRaises(RuntimeError):
                    with input_mode_audit.writer("defaults"):
                        raise RuntimeError("synthetic")
                record()
            record()
        self.assertEqual(len(captured.records), 3)
        self.assertEqual([line.getMessage().split()[2] for line in captured.records],
                         ["caller=settings", "caller=migration", "caller=settings"])


if __name__ == "__main__":
    unittest.main()
