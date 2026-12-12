"""Run the native config methods through AST extraction, without importing GUI code."""

import copy
import sys
import json
import unittest
from types import SimpleNamespace

from core import key_routes, media_key_policy, profiles, protocol, settings_sync
from core.tests.app_methods import load_methods
from core.tests.test_input_source_settings import config_adapters
from core.tests.test_mobile_pairing_config import MAC, WIN, mac_config, machine_id, peer, settings


CHOICES = {"key_routes": {"media_play_pause": machine_id(3), "f8": machine_id(4)},
           "key_route_sources": {"media_play_pause": [machine_id(4)], "f8": [machine_id(3), machine_id(4)]}}


class KeyRouteSettings(unittest.TestCase):
    def editor(self, platform, policy="local", saved=True):
        mac = platform == "mac"
        cls = load_methods("mac_app/kvm_bridge_app.py" if mac else "win_app/kvm_bridge_win.py",
                           "ControlWindow" if mac else "WindowsApplication",
                           ("_key_route_target_changed", "_key_route_source_changed", "_save_key_routes"),
                           dict(copy=copy, key_routes=key_routes, media_key_policy=media_key_policy,
                                sys=SimpleNamespace(platform="win32"),
                                platform_parts=SimpleNamespace(WAYLAND=False),
                                settings_sync=settings_sync,
                                config_to_raw=MAC["config_to_raw"], SettingsError=ValueError))
        app = cls()
        cfg = self.mac["parse_config"](dict(host="", port=24800, auth_token="",
            crossing=dict(media_policy=policy), **copy.deepcopy(CHOICES))) if mac else self.win["config_from_dict"](
                dict(host="", port=24800, auth_token="", media_policy=policy, **copy.deepcopy(CHOICES)))
        app.controller = SimpleNamespace(cfg=cfg, apply_settings=lambda cfg: setattr(app.controller, "cfg", cfg))
        app._config = cfg
        if not mac:
            cfg.machine_id = machine_id(2)
        app.saved = []
        def save(raw):
            if not saved:
                raise ValueError("synthetic read-only settings")
            app.saved.append(copy.deepcopy(raw))
            return self.mac["parse_config"](raw)
        app.settings_store = SimpleNamespace(save=save)
        app._persist = lambda: app.saved.append(self.win["config_to_dict"](cfg)) is None if saved else False
        app.sender = SimpleNamespace(update_config=lambda _cfg: None)
        app.server = SimpleNamespace(key_routes_changed=lambda: None)
        app._refresh_key_routes = lambda: None
        app._say = lambda *_args: None
        app.own_id = lambda: machine_id(2)
        app.shared_updates = []
        app._send_same = lambda: app.shared_updates.append(copy.deepcopy(
            vars(app.controller.cfg if mac else app._config)))
        class Choice:
            def __init__(self, value):
                self.value = value
            def currentData(self):
                return self.value
            def isChecked(self):
                return self.value
            def set_value(self, value):
                self.value = value
        app.media_policy = app.media_policy_choice = Choice(policy)
        app.route_media_target = app.route_custom_target = Choice(machine_id(3))
        app.route_source = Choice(machine_id(4))
        app.route_media_allow = app.route_custom_allow = Choice(True)
        app.route_key = app.route_receive_key = Choice("f8")
        return app

    def policy(self, app, platform):
        return app.controller.cfg.crossing["media_policy"] if platform == "mac" else app._config.media_policy

    def test_selecting_media_destination_enables_send_in_same_save_and_updates_control(self):
        for platform in ("mac", "win"):
            for before, after in (("local", "send"), ("receive", "follow"),
                                  ("send", "send"), ("follow", "follow")):
                with self.subTest(platform=platform, before=before):
                    app = self.editor(platform, before)
                    app._key_route_target_changed("media")
                    self.assertEqual(self.policy(app, platform), after)
                    self.assertEqual(app.media_policy.value, after)
                    self.assertEqual(len(app.saved), 1)
                    raw = app.saved[0]
                    self.assertEqual(raw["crossing"]["media_policy"] if platform == "mac" else raw["media_policy"], after)
                    self.assertEqual(raw["key_routes"]["volume_up"], machine_id(3))
                    self.assertEqual(raw["key_route_sources"], CHOICES["key_route_sources"])

    def test_going_back_to_follow_keyboard_restores_the_policy_the_pick_replaced(self):
        # The pick turned on Send only and going back left it on.
        for platform in ("mac", "win"):
            for before, picked in (("local", "send"), ("receive", "follow"), ("send", "send")):
                with self.subTest(platform=platform, before=before):
                    app = self.editor(platform, before)
                    app._key_route_target_changed("media")
                    self.assertEqual(self.policy(app, platform), picked)
                    app.route_media_target.value = ""
                    app._key_route_target_changed("media")
                    self.assertEqual(self.policy(app, platform), before)
                    self.assertEqual(app.media_policy.value, before)
                    raw = app.saved[-1]
                    self.assertEqual(raw["crossing"]["media_policy"] if platform == "mac" else raw["media_policy"], before)
                    self.assertFalse(set(raw["key_routes"]) & set(key_routes.MEDIA_KEYS))

    def test_follow_keyboard_keeps_a_policy_changed_after_the_pick_or_a_media_key_still_routed(self):
        for platform in ("mac", "win"):
            with self.subTest(platform=platform, case="policy changed after the pick"):
                app = self.editor(platform)
                app._key_route_target_changed("media")
                if platform == "mac":
                    app.controller.cfg.crossing["media_policy"] = "follow"
                else:
                    app._config.media_policy = "follow"
                app.route_media_target.value = ""
                app._key_route_target_changed("media")
                self.assertEqual(self.policy(app, platform), "follow")
            with self.subTest(platform=platform, case="advanced media key still routed"):
                app = self.editor(platform)
                app._key_route_target_changed("media")
                app.route_key.value = "volume_up"
                app._key_route_target_changed("custom")
                app.route_custom_target.value = ""
                app.route_media_target.value = machine_id(3)
                app._key_route_target_changed("custom")
                self.assertEqual(self.policy(app, platform), "send")

    def test_allowing_media_source_enables_only_receive_and_retains_send(self):
        for platform in ("mac", "win"):
            for before, after in (("local", "receive"), ("send", "follow"),
                                  ("receive", "receive"), ("follow", "follow")):
                with self.subTest(platform=platform, before=before):
                    app = self.editor(platform, before)
                    app._key_route_source_changed("media")
                    self.assertEqual(self.policy(app, platform), after)
                    self.assertEqual(app.media_policy.value, after)

    def test_advanced_media_key_uses_same_directional_policy_as_media_group(self):
        for platform in ("mac", "win"):
            app = self.editor(platform)
            app.route_key.value = "volume_up"
            app._key_route_target_changed("custom")
            self.assertEqual(self.policy(app, platform), "send")
            app = self.editor(platform)
            app.route_receive_key.value = "volume_up"
            app._key_route_source_changed("custom")
            self.assertEqual(self.policy(app, platform), "receive")

    def test_removing_routes_or_editing_advanced_keys_does_not_enable_media(self):
        for platform in ("mac", "win"):
            for group in ("media", "custom"):
                with self.subTest(platform=platform, group=group):
                    app = self.editor(platform)
                    if group == "media":
                        app.route_media_target.value = ""
                        app.route_media_allow.value = False
                    app._key_route_target_changed(group)
                    app._key_route_source_changed(group)
                    self.assertEqual(self.policy(app, platform), "local")

    def test_failed_media_selection_save_keeps_policy_and_control_local(self):
        for platform in ("mac", "win"):
            for method in ("_key_route_target_changed", "_key_route_source_changed"):
                with self.subTest(platform=platform, method=method):
                    app = self.editor(platform, saved=False)
                    getattr(app, method)("media")
                    self.assertEqual(self.policy(app, platform), "local")
                    self.assertEqual(app.media_policy.value, "local")
                    cfg = app.controller.cfg if platform == "mac" else app._config
                    self.assertEqual(cfg.key_routes, CHOICES["key_routes"])
                    self.assertEqual(cfg.key_route_sources, CHOICES["key_route_sources"])

    def test_media_choice_is_newer_than_older_policy_received_after_reconnect(self):
        for platform, before in (("mac", "local"), ("mac", "send"), ("mac", "receive"),
                                 ("win", "send"), ("win", "receive")):
            direction = "receive" if before == "receive" else "send"
            handler = "_key_route_source_changed" if direction == "receive" else "_key_route_target_changed"
            with self.subTest(platform=platform, before=before):
                app = self.editor(platform, before)
                cfg = app.controller.cfg if platform == "mac" else app._config
                cfg.same_on_both = True
                cfg.same_groups = ["shortcut"]
                cfg.same_set_at = 100
                cfg.same_by = machine_id(2)
                cfg.same_stamps = {"media_policy": [100, machine_id(2)]}
                getattr(app, handler)("media")
                cfg = app.controller.cfg if platform == "mac" else app._config
                old_peer = settings_sync.message_data(True, 200, {"media_policy": "local"},
                    by=machine_id(3), groups=["shortcut"],
                    stamps={"media_policy": (200, machine_id(3))})
                merged = settings_sync.merge(old_peer, cfg.same_stamps, cfg.same_set_at,
                    {"cmd_r"}, by_here=cfg.same_by, on_here=True, current_groups=cfg.same_groups)
                self.assertIsNotNone(merged)
                if platform == "mac":
                    reloaded = self.mac["parse_config"](settings_sync.apply_mac(
                        MAC["config_to_raw"](cfg), merged["values"]))
                    self.assertEqual(reloaded.crossing["media_policy"], direction)
                else:
                    settings_sync.apply_pc(cfg, merged['values'])
                    reloaded = self.win["config_from_dict"](self.win["config_to_dict"](cfg))
                    self.assertEqual(reloaded.media_policy, direction)

    def test_failed_media_reselection_keeps_shared_stamps_and_author(self):
        for platform in ("mac", "win"):
            with self.subTest(platform=platform):
                app = self.editor(platform, "send", saved=False)
                cfg = app.controller.cfg if platform == "mac" else app._config
                cfg.same_on_both, cfg.same_groups = True, ["shortcut"]
                cfg.same_stamps = {"media_policy": [100, machine_id(2)]}
                cfg.same_set_at, cfg.same_by = 100, machine_id(2)
                before = copy.deepcopy((cfg.same_stamps, cfg.same_set_at, cfg.same_by))
                app._key_route_target_changed("media")
                current = app.controller.cfg if platform == "mac" else app._config
                self.assertEqual((current.same_stamps, current.same_set_at, current.same_by), before)
                self.assertEqual(app.shared_updates, [])

    def test_local_send_policy_block_has_actionable_feedback_without_claiming_ready(self):
        target = machine_id(3)
        text = key_routes.status_text({"volume_up": target},
                                      {"volume_up": "send_disabled"}, {target: "Desk"})
        self.assertIn("Media keys", text)
        self.assertIn("Send only", text)
        self.assertNotIn("Ready:", text)

    def test_feedback_names_missing_permission_and_does_not_claim_routes_are_ready(self):
        target = machine_id(3)
        routes = {"volume_up": target, "volume_down": target}
        self.assertEqual(key_routes.status_text(routes, {key: "not_allowed" for key in routes},
            {target: "Desk"}),
            "On Desk, open Allow routed keys here, choose this computer and allow Volume up, Volume down. Until then, these keys work here.")
        self.assertEqual(key_routes.status_text(routes, {key: "unlinked" for key in routes},
            {target: "Desk"}), "Desk is not linked. Chosen keys work here until it reconnects.")
        self.assertEqual(key_routes.status_text(routes, {key: "ready" for key in routes},
            {target: "Desk"}), "Ready: Volume up, Volume down to Desk.")
        self.assertEqual(key_routes.status_text({}, {}, {}), "")
        partial = key_routes.status_text(routes, {"volume_up": "ready", "volume_down": "not_allowed"},
                                        {target: "Desk"})
        self.assertIn("Ready: Volume up to Desk.", partial)
        self.assertIn("allow Volume down.", partial)
        self.assertNotIn("allow Volume up", partial)

    def setUp(self):
        self.mac, self.win = config_adapters()

    def test_off_by_default_and_defaults_are_independent(self):
        for adapter, parse in ((self.mac, "parse_config"), (self.win, "config_from_dict")):
            first = adapter[parse](dict(host="", port=24800, auth_token=""))
            second = adapter[parse](dict(host="", port=24800, auth_token=""))
            for field in CHOICES:
                self.assertEqual(getattr(first, field), {})
                getattr(first, field)["f8"] = machine_id(3)
                self.assertEqual(getattr(second, field), {})

    def test_both_platforms_round_trip_local_choices_without_linked_peers(self):
        base = settings([])
        cfg = mac_config(base, **copy.deepcopy(CHOICES))
        saved = MAC["_merge_config"](base, cfg)
        loaded = self.mac["parse_config"](MAC["raw_from_settings"](json.loads(json.dumps(saved))))
        self.assertEqual({field: getattr(loaded, field) for field in CHOICES}, CHOICES)
        cfg = self.win["config_from_dict"](dict(host="", port=24800, auth_token="", **CHOICES))
        WIN["_apply_flat"](base, self.win["config_to_dict"](cfg))
        loaded = self.win["config_from_dict"](WIN["_flat_from_settings"](json.loads(json.dumps(base))))
        self.assertEqual({field: getattr(loaded, field) for field in CHOICES}, CHOICES)

    def test_malformed_maps_fail_closed(self):
        invalid = [None, [], True, "f8", {"ctrl": machine_id(3)}, {"f8": machine_id(0)},
                   {"f8": "unknown"}, {"F8": machine_id(3)}]
        for adapter, parse in ((self.mac, "parse_config"), (self.win, "config_from_dict")):
            for value in invalid:
                with self.subTest(parser=parse, value=value):
                    with self.assertRaises(adapter["ConfigError"]):
                        adapter[parse](dict(host="", port=24800, auth_token="", key_routes=value))
            for value in [None, [], {"f8": machine_id(3)}, {"f8": [machine_id(0)]},
                          {"ctrl": [machine_id(3)]}, {"f8": [False]}]:
                with self.assertRaises(adapter["ConfigError"]):
                    adapter[parse](dict(host="", port=24800, auth_token="", key_route_sources=value))

    def test_mutated_configs_cannot_bypass_validation(self):
        mac = mac_config(settings([]))
        validate = load_methods("mac_app/settings_store.py", "SettingsStore", ("_validate",),
                                dict(protocol=protocol, SettingsError=ValueError))()._validate
        for method, cfg, error in ((validate, mac, ValueError),
                                  (self.win["validate_config"], self.win["Config"](
                                      host="", port=24800, auth_token=""), self.win["ConfigError"])):
            for field, value in (("key_routes", {"f8": "unknown"}),
                                 ("key_route_sources", {"f8": [machine_id(0)]})):
                broken = copy.deepcopy(cfg)
                setattr(broken, field, value)
                with self.assertRaises(error):
                    method(broken)

    def test_shared_settings_and_profiles_do_not_carry_or_change_routes(self):
        raw = dict(host="", port=24800, auth_token="", **copy.deepcopy(CHOICES))
        cfg = self.win["config_from_dict"](raw)
        mac_raw = MAC["config_to_raw"](self.mac["parse_config"](raw))
        for values in (settings_sync.mac_values(mac_raw), settings_sync.pc_values(cfg)):
            self.assertTrue(set(CHOICES).isdisjoint(values))
        settings_sync.apply_pc(cfg, {field: {} for field in CHOICES})
        self.assertEqual({field: getattr(cfg, field) for field in CHOICES}, CHOICES)
        applied = settings_sync.apply_mac(mac_raw, {field: {} for field in CHOICES})
        self.assertEqual({field: applied[field] for field in CHOICES}, CHOICES)
        base = settings([peer(3, "windows", 24820)])
        base.update(copy.deepcopy(CHOICES))
        projected, _notes = profiles.before_load(base)
        self.assertTrue(set(CHOICES).isdisjoint(projected.get("crossing_own", {})))
        self.assertNotIn("key_routes", json.dumps(projected.get("crossing_desk", {})))
        self.assertEqual({field: projected[field] for field in CHOICES}, CHOICES)

    def test_native_editors_change_only_the_chosen_destination_or_source(self):
        class Menu:
            def __init__(self, value):
                self.value = value

            def currentData(self):
                return self.value

            def isChecked(self):
                return self.value

        for path, class_name in (("mac_app/kvm_bridge_app.py", "ControlWindow"),
                                 ("win_app/kvm_bridge_win.py", "WindowsApplication")):
            cls = load_methods(path, class_name,
                ("_key_route_target_changed", "_key_route_source_changed"),
                dict(copy=copy, key_routes=key_routes, sys=SimpleNamespace(platform="win32"),
                     platform_parts=SimpleNamespace(WAYLAND=False)))
            app = cls()
            cfg = SimpleNamespace(**copy.deepcopy(CHOICES))
            app._config = cfg
            app.controller = SimpleNamespace(cfg=cfg)
            app.route_key = app.route_receive_key = Menu("f8")
            app.route_custom_target = Menu("")
            app.route_source = Menu(machine_id(3))
            app.route_custom_allow = Menu(False)
            saved = []
            app._save_key_routes = lambda **values: saved.append(values)
            app._key_route_target_changed("custom")
            self.assertEqual(saved[-1], {"routes": {"media_play_pause": machine_id(3)}, "media_direction": None,
                                         "media_policy": None})
            app._key_route_source_changed("custom")
            self.assertEqual(saved[-1], {"sources": {"media_play_pause": [machine_id(4)],
                                                    "f8": [machine_id(4)]}, "media_direction": None})
            self.assertEqual(cfg.key_route_sources, CHOICES["key_route_sources"])

    def test_failed_native_save_never_applies_a_new_policy(self):
        win_cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ("_save_key_routes",), {})
        app = win_cls()
        app._config = SimpleNamespace(**copy.deepcopy(CHOICES), media_policy="local")
        app.media_policy_choice = SimpleNamespace(set_value=lambda _value: None)
        app._persist = lambda: False
        app._refresh_key_routes = lambda: None
        app._save_key_routes(routes={}, sources={})
        self.assertEqual(vars(app._config), {**CHOICES, "media_policy": "local"})
        mac_cls = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ("_save_key_routes",),
                               dict(config_to_raw=lambda cfg: copy.deepcopy(vars(cfg)), SettingsError=ValueError))
        app = mac_cls()
        app.controller = SimpleNamespace(cfg=SimpleNamespace(**copy.deepcopy(CHOICES)))
        def fail(_raw):
            raise ValueError("synthetic read-only settings")
        app.settings_store = SimpleNamespace(save=fail)
        app._say = lambda *_: None
        app._refresh_key_routes = lambda: None
        app._save_key_routes(routes={}, sources={})
        self.assertEqual(vars(app.controller.cfg), CHOICES)

    def test_mac_pressable_hit_test_returns_pressable_for_static_label_and_keeps_nested_controls(self):
        class FakeView:
            def __init__(self, parent=None):
                self._parent = parent

            def superview(self):
                return self._parent

        class FakeControl(FakeView):
            pass

        class FakeTextField(FakeControl):
            def __init__(self, parent=None, editable=False, selectable=False):
                super().__init__(parent)
                self._editable = editable
                self._selectable = selectable

            def isEditable(self):
                return self._editable

            def isSelectable(self):
                return self._selectable

        class FakeRuler(FakeView):
            pass

        hit_holder = {}
        pressable_cls = load_methods(
            "mac_app/widgets.py", "Pressable", ("hitTest_",),
            dict(
                objc=SimpleNamespace(super=lambda _cls, _self: SimpleNamespace(
                    hitTest_=lambda _point: hit_holder["hit"])),
                AppKit=SimpleNamespace(NSView=FakeView, NSControl=FakeControl, NSTextField=FakeTextField),
                _RulerView=FakeRuler,
            ),
        )
        Pressable = type("Pressable", (pressable_cls, FakeView), {})
        pressable_cls.__init_subclass__
        # Bind Pressable name inside hitTest_ globals so isinstance(..., (Pressable, _RulerView)) matches.
        Pressable.hitTest_.__globals__["Pressable"] = Pressable

        cell = Pressable()
        static_label = FakeTextField(parent=cell, editable=False, selectable=False)
        hit_holder["hit"] = static_label
        self.assertIs(cell.hitTest_((10, 10)), cell)

        editable_field = FakeTextField(parent=cell, editable=True, selectable=False)
        hit_holder["hit"] = editable_field
        self.assertIs(cell.hitTest_((10, 10)), editable_field)

        nested_button = FakeControl(parent=cell)
        hit_holder["hit"] = nested_button
        self.assertIs(cell.hitTest_((10, 10)), nested_button)

        nested_pressable = Pressable(parent=cell)
        nested_label = FakeTextField(parent=nested_pressable, editable=False, selectable=False)
        hit_holder["hit"] = nested_label
        self.assertIs(nested_pressable.hitTest_((10, 10)), nested_pressable)
        hit_holder["hit"] = nested_pressable
        self.assertIs(cell.hitTest_((10, 10)), nested_pressable)

    def test_mac_media_policy_change_flushes_immediately_and_settings_window_recognises_console_key(self):
        timers = []
        cls = load_methods(
            "mac_app/kvm_bridge_app.py", "ControlWindow",
            ("_media_policy_changed", "_changed", "_flush", "_settings_window_active"),
            dict(
                AppHelper=SimpleNamespace(callLater=lambda delay, fn: timers.append((delay, fn))),
                AppKit=SimpleNamespace(NSWindowOcclusionStateVisible=2),
                Quartz=SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: {
                    "kCGSessionOnConsoleKey": True,
                    "kCGSessionLoginDoneKey": True,
                    "CGSSessionScreenIsLocked": False,
                }),
            ),
        )
        window = cls()
        window._save_pending = False
        window._apply_serial = 0
        window._reflect = lambda: None
        applied = []
        def apply_settings():
            window._save_pending = False
            applied.append(window.media_policy_value)
        window._apply_settings = apply_settings
        for policy in ("local", "follow", "send", "receive", "follow"):
            window.media_policy_value = policy
            window._media_policy_changed(policy)
            self.assertFalse(window._save_pending)
            self.assertEqual(applied[-1], policy)
        for _delay, callback in timers:
            callback()
        self.assertEqual(applied, ["local", "follow", "send", "receive", "follow"])

        window.window = SimpleNamespace(
            isVisible=lambda: True,
            isMiniaturized=lambda: False,
            occlusionState=lambda: 2,
        )
        window._settings_session_suspended = False
        window._settings_screen_locked = False
        self.assertTrue(window._settings_window_active())

    @unittest.skipUnless(sys.platform == 'darwin', 'Mac SettingsStore persistence runs on macOS only')
    def test_every_media_policy_persists_across_reopen_and_fresh_store_with_existing_key_routes(self):
        import sys
        import tempfile
        from pathlib import Path
        from unittest import mock
        from core.tests.test_feature_panel_states import FeaturePanelStateTests

        mac_source = str(Path(__file__).resolve().parents[2] / "mac_app")
        with mock.patch.object(sys, "path", [mac_source, *sys.path]):
            from settings_store import SettingsStore, config_to_raw

            panel_states = FeaturePanelStateTests()
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "settings.json"
                store = SettingsStore(path)
                raw = config_to_raw(store.load())
                raw["key_routes"] = {name: machine_id(3) for name in key_routes.MEDIA_KEYS}
                raw["key_route_sources"] = {name: [machine_id(4)] for name in key_routes.MEDIA_KEYS}
                cfg = store.save(raw)
                labels = {
                    "local": "This computer",
                    "follow": "Follow the pointer",
                    "send": "Send only",
                    "receive": "Receive only",
                }
                for policy in ("local", "follow", "send", "receive", "follow"):
                    with self.subTest(policy=policy):
                        raw = config_to_raw(cfg)
                        raw["crossing"]["media_policy"] = policy
                        cfg = store.save(raw)
                        self.assertEqual(cfg.crossing["media_policy"], policy)
                        self.assertEqual(store.current()["crossing"]["media_policy"], policy)
                        self.assertEqual(panel_states.state(store.current(), "media-keys"), labels[policy])
                        fresh = SettingsStore(path)
                        reloaded = fresh.load()
                        self.assertEqual(fresh.current()["crossing"]["media_policy"], policy)
                        self.assertEqual(reloaded.crossing["media_policy"], policy)
                        self.assertEqual(config_to_raw(reloaded)["crossing"]["media_policy"], policy)
                        self.assertEqual(panel_states.state(fresh.current(), "media-keys"), labels[policy])


if __name__ == "__main__":
    unittest.main()
