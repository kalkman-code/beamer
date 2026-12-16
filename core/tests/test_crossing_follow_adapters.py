"""Execute desktop synchronisation methods without importing either GUI toolkit."""

import ast
import copy
import __future__
import inspect
import logging
import sys
import threading
import time
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from core import crossing_follow, crossing_resistance, crossing_state, peerlist, profiles, protocol, return_edge, screen_options, settings_sync, virtual_desktops, ways
from core.tests.test_crossing_follow import A, B, C, settings
from core.tests.test_settings_sync import mac_raw, pc_config

ROOT = Path(__file__).resolve().parents[2]


def extract(path, owner, names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    selected = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in selected:
        node.decorator_list = []
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROOT / path), "exec",
                 flags=__future__.annotations.compiler_flag), namespace)
    return {name: namespace[name] for name in names}


class Store:
    def __init__(self, value):
        self.value = copy.deepcopy(value)
        self.saves = 0

    def current(self):
        return copy.deepcopy(self.value)

    def save(self, value):
        self.value.update(copy.deepcopy(value))
        self.saves += 1
        return SimpleNamespace(**copy.deepcopy(self.value))

    def write(self, _path, value):
        self.value = copy.deepcopy(value)
        self.saves += 1

    def _config(self, value):
        return SimpleNamespace(**copy.deepcopy(value))


def metadata(own, leader):
    return dict(machine_id=own, design_follow_peer=leader, design_set_at=10, design_by=own,
                same_on_both=False, same_groups=[], same_set_at=1, same_by=own, same_stamps={})


def common_namespace(store):
    return dict(settings_sync=settings_sync, copy=copy, peerlist=peerlist, protocol=protocol,
                time=time, LOGGER=logging.getLogger(__name__), app_config=SimpleNamespace(load_settings=lambda _: store.current(),
                                                      write_settings=store.write, SETTINGS_LOCK=threading.RLock()),
                replace=lambda cfg, **changes: SimpleNamespace(**{**vars(cfg), **changes}))


class CrossingFollowAdapterTests(unittest.TestCase):
    def test_blocked_opposite_edge_does_not_save_or_advance_adoption(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                window, store, _own, _leader = self.window(platform)
                store.value["peers"].append({"id": C, "port": 24820, "side": "left"})
                store.value["layout"][C] = dict(x=-160, y=0, w=160, h=100)
                before = store.current()
                with self.assertLogs(level="WARNING"):
                    window._apply_followed_design(force=True)
                self.assertEqual(store.current(), before)
                self.assertEqual(store.saves, 0)
                self.assertIsNone(window._followed_version)
                self.assertEqual(window.sent, [])

    def setUp(self):
        module = SimpleNamespace(MOVED_CROSSING=())
        self.settings_module = patch.dict(sys.modules, {"settings_store": module})
        self.settings_module.start()
        self.addCleanup(self.settings_module.stop)

    def leader(self, own=A, other=B):
        source = settings(own, other)
        return {"set_at": 20, "by": own, "path": [own],
                "values": {"resistance_px": 230, "block_while_dragging": False},
                "crossing": crossing_follow.snapshot(source)}

    def window(self, platform, shared=False):
        own, leader = (A, B) if platform == "mac" else (B, A)
        raw = settings(own, leader, "right")
        raw.update(metadata(own, leader))
        if platform == "mac":
            raw.update(mac_raw())
        else:
            raw.update(vars(pc_config(**metadata(own, leader), layout=copy.deepcopy(raw["layout"]),
                                      layout_set_at=raw["layout_set_at"], layout_by=own,
                                      display_peers={})))
        if shared:
            raw, _ = profiles.before_load(raw, now=100)
            raw, _ = profiles.after_load(raw, platform=platform, now=100)
            raw = crossing_state.set_same_ways(raw, True, platform=platform, now=101)["settings"]
        store = Store(raw)
        window = SimpleNamespace(settings_store=store, config_path="synthetic", logger=logging.getLogger(__name__),
                                 _design_states={leader: self.leader(leader, own)}, _design_path=[own],
                                 _followed_version=None, _design_seen=None, _same_seen=None,
                                 _load_shared=Mock(), _refresh_design_follow=Mock(),
                                 _reflect_config=Mock(), _reflect_ways=Mock(), _reflect_look=Mock(),
                                 _refresh_tray_profiles=Mock(), _carry_desk=Mock(), _tell=Mock(),
                                 _configure_shake=Mock(), isVisible=lambda: False, isMinimized=lambda: False,
                                 sender=Mock(), server=Mock())
        options = lambda: dict(platform=platform, capable=(A, B), live=lambda _: True,
                               gone=lambda _: False, now=200)
        window.sent = []
        namespace = common_namespace(store)
        if platform == "mac":
            namespace.update(config_to_raw=lambda cfg: copy.deepcopy(vars(cfg)), SettingsError=ValueError)
            methods = extract("mac_app/kvm_bridge_app.py", "ControlWindow",
                              ("same_state", "_apply_followed_design"), namespace)
            window.controller = SimpleNamespace(cfg=SimpleNamespace(**store.current()))
            window.controller.apply_settings = lambda cfg: setattr(window.controller, "cfg", cfg)
            window.own_id = lambda: own
            window._mac_values = lambda value: settings_sync.mac_values(value, own)
            window._apply_mac = lambda value, fields: settings_sync.apply_mac(value, fields, own)
            window._crossing_args = options

            controller_namespace = {**namespace, "inspect": inspect, "ways": ways,
                                    "crossing": return_edge,
                                    "crossing_resistance": crossing_resistance,
                                    "screen_options": screen_options,
                                    "dataclasses": SimpleNamespace(replace=namespace["replace"])}
            controller_methods = extract("mac_app/bridge.py", "KVMController",
                                         ("_save_crossing", "crossing_event", "carry_crossing"),
                                         controller_namespace)
            controller = window.controller
            controller.book = SimpleNamespace(_load=store.current, _save=store.save, lock=threading.RLock())
            controller._cfg_lock = threading.RLock()
            controller.crossing_capable = lambda: (A, B)
            controller.zones_changed = Mock()
            controller.responder = Mock()
            controller.send_arrangement = Mock(return_value=True)
            controller._send_crossing_picture = Mock()
            controller._send_desk = Mock()
            controller.publish_desk = Mock()
            controller.announce = lambda: [protocol.settings_msg(window.same_state())]
            def send_crossing_settings(data, **kwargs):
                self.assertTrue(kwargs.get("include_inbound", False))
                window.sent.append((data, window._followed_version, list(window._design_path)))

            controller.send_settings = send_crossing_settings
            for name, function in controller_methods.items():
                setattr(controller, name, MethodType(function, controller))
            window.cfg = lambda: window.controller.cfg
        else:
            local_platform = "linux" if sys.platform.startswith("linux") else "windows"
            namespace["OWN_PLATFORM"] = local_platform
            methods = extract("win_app/kvm_bridge_win.py", "WindowsApplication",
                              ("_same_state", "_apply_followed_design", "_carry_crossing", "_design_fields"), namespace)
            window._config = SimpleNamespace(**store.current())
            window._config.virtual_desktops = virtual_desktops.normalise({}, platform=local_platform)
            window.local_actions = SimpleNamespace(config=copy.deepcopy(window._config.virtual_desktops))
            window.local_actions.replace = lambda value: setattr(window.local_actions, "config", copy.deepcopy(value))
            window.bridge = Mock()
            window._crossing_event_args = options
            window._same_fields = lambda: settings_sync.pc_values(window._config)

            def persist():
                store.save(vars(window._config))
                return True

            window._persist = persist
            window.cfg = lambda: window._config
        for name, function in methods.items():
            setattr(window, name, MethodType(function, window))
        state = window.same_state if platform == "mac" else window._same_state

        def send(**kwargs):
            if kwargs.get("layout_only"):
                return
            window.sent.append((state(), window._followed_version, list(window._design_path)))

        window._send_same = send
        return window, store, own, leader

    def test_both_actual_advertisements_include_crossing_choices_and_controls(self):
        for platform, colour in (("mac", "match"), ("pc", "match"), ("pc", "custom:0:#336699")):
            with self.subTest(platform=platform, colour=colour):
                window, store, _own, leader = self.window(platform)
                if platform == "pc":
                    window._config.shortcut_colour = colour
                data = window.same_state() if platform == "mac" else window._same_state()
                state = data["design_sync"]
                self.assertEqual(state["crossing"], crossing_follow.snapshot(store.current()))
                self.assertIn(leader, state["crossing"])
                expected = set(settings_sync.FOLLOW_KEYS)
                self.assertEqual(set(state["values"]), expected)
                self.assertEqual(state["values"]["shortcut_colour"], colour)

    def test_actual_apply_methods_save_opposite_edge_and_notch_preference(self):
        for platform in ("mac", "pc"):
            for shared in (False, True):
                with self.subTest(platform=platform, shared=shared):
                    window, store, own, leader = self.window(platform, shared)
                    window._apply_followed_design(force=True)
                    entry = next(peer for peer in store.value["peers"] if peer["id"] == leader)
                    self.assertEqual(entry["side"], "left")
                    self.assertFalse(entry["notch_return"])
                    self.assertEqual(window.cfg().crossing["resistance_px"] if platform == "mac"
                                     else window.cfg().crossing_resistance_px, 230)
                    self.assertTrue(any(zone.get("side") == "left" for zone in store.value["zones"]))
                    self.assertTrue(window.sent)
                    for data, cursor, path in window.sent:
                        self.assertEqual(cursor, (leader, 20, leader))
                        self.assertEqual(path, [leader, own])
                        self.assertEqual(data["design_sync"]["path"], path)
                        self.assertGreater(data["design_sync"]["set_at"], 10)
                    if shared:
                        self.assertEqual(profiles.in_force(store.value)[0][leader]["ways"]["edges"], ["bottom"])

    def test_actual_apply_adoption_cursor_makes_repeated_state_idempotent(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                window, store, _own, _leader = self.window(platform)
                window._apply_followed_design(force=True)
                before = store.current(), len(window.sent), store.saves
                window._apply_followed_design()
                self.assertEqual((store.current(), len(window.sent), store.saves), before)

    def test_shared_design_keeps_local_values_but_adopts_crossing_geometry(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                window, store, own, leader = self.window(platform)
                window.cfg().same_on_both = True
                window.cfg().same_groups = ["design"]
                store.value.update(same_on_both=True, same_groups=["design"])
                window._design_states[leader]["values"]["glow_style"] = "beam"
                window._apply_followed_design(force=True)
                entry = next(peer for peer in store.value["peers"] if peer["id"] == leader)
                self.assertEqual(entry["side"], "left")
                current = window.cfg()
                self.assertEqual(current.crossing["resistance_px"] if platform == "mac"
                                 else current.crossing_resistance_px, 120)
                self.assertEqual(current.crossing["glow_style"] if platform == "mac"
                                 else current.glow_style, "glow")
                self.assertTrue(window.sent)
                for data, cursor, path in window.sent:
                    self.assertEqual(cursor, (leader, 20, leader))
                    self.assertEqual(path, [leader, own])
                    self.assertEqual(data["design_sync"]["path"], [leader, own])
                before = store.current(), len(window.sent), store.saves
                window._apply_followed_design()
                self.assertEqual((store.current(), len(window.sent), store.saves), before)

    def test_actual_cycle_branch_clears_follow_before_any_announcement(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                window, _store, own, leader = self.window(platform)
                window._design_states[leader]["path"] = [own, leader]
                window._apply_followed_design(force=True)
                self.assertEqual(window.cfg().design_follow_peer, "")
                self.assertTrue(window.sent)
                for data, cursor, path in window.sent:
                    self.assertIsNone(cursor)
                    self.assertEqual(path, [own])
                    self.assertEqual(data["design_sync"]["path"], [own])

    def test_crossing_event_stamps_only_changed_snapshot_and_notifies(self):
        for shared in (False, True):
            source = settings()
            source.update(design_set_at=10, design_by=A)
            if shared:
                source, _ = profiles.before_load(source, now=100)
                source, _ = profiles.after_load(source, platform="mac", now=100)
                source = crossing_state.set_same_ways(source, True, platform="mac", now=101)["settings"]
            args = dict(platform="mac", live=lambda _: True, gone=lambda _: False, now=200, capable=(A, B))
            changed = crossing_state.edit_ways(source, B, thirds=["end"], **args)
            self.assertTrue(changed["send_design"])
            self.assertGreater(changed["settings"]["design_set_at"], source["design_set_at"])
            repeated = crossing_state.edit_ways(changed["settings"], B, thirds=["end"], **args)
            self.assertFalse(repeated.get("send_design", False))
            self.assertEqual(repeated["settings"]["design_set_at"], changed["settings"]["design_set_at"])

    def test_repeated_crossing_snapshot_is_idempotent_with_shared_profile_on_or_off(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                source = settings(B, A)
                source.update(design_set_at=10, design_by=B)
                if shared:
                    source, _ = profiles.before_load(source, now=100)
                    source, _ = profiles.after_load(source, platform="mac", now=100)
                    source = crossing_state.set_same_ways(source, True, platform="mac", now=101)["settings"]
                args = dict(platform="mac", live=lambda _: True, gone=lambda _: False, now=200, capable=(A, B))
                snapshot = crossing_follow.snapshot(settings())
                changed = crossing_follow.follow(source, A, snapshot, **args)
                if shared:
                    self.assertIn({"peer": A, "kind": "notch", "display": "0"},
                                  changed["settings"]["zones"])
                repeated = crossing_follow.follow(changed["settings"], A, snapshot, **args)
                self.assertFalse(repeated["changed"])
                self.assertFalse(repeated.get("send_design", False))
                self.assertEqual(repeated["settings"], changed["settings"])

    def test_actual_mac_settings_sender_reaches_responder_only_link_without_duplicates(self):
        send = extract("mac_app/bridge.py", "KVMController", ("send_settings",),
                       dict(protocol=protocol, settings_sync=settings_sync))["send_settings"]
        for outbound in (False, True):
            with self.subTest(outbound=outbound):
                caps = {"settings", "design_sync"}
                link = Mock(caps=caps)
                link.live.return_value = True
                link.post.return_value = True
                responder = Mock()
                responder.links.return_value = [protocol.read_id(B)]
                responder.caps_of.return_value = caps
                responder.send.return_value = True
                controller = SimpleNamespace(_peers_up={B: link} if outbound else {},
                                             responder=responder, identity=lambda: {"id": protocol.read_id(A)})
                data = settings_sync.message_data(False, 10, design_state=self.leader())
                self.assertTrue(send(controller, data, include_inbound=True))
                if outbound:
                    link.post.assert_called_once()
                    responder.send.assert_not_called()
                    delivered = link.post.call_args.args[0]
                else:
                    responder.send.assert_called_once()
                    self.assertEqual(responder.send.call_args.args[0], protocol.read_id(B))
                    delivered = responder.send.call_args.args[1]
                self.assertEqual(delivered["data"]["design_sync"]["crossing"],
                                 data["design_sync"]["crossing"])
                link.post.reset_mock()
                responder.send.reset_mock()
                self.assertFalse(send(controller, data, source=B, include_inbound=True))
                link.post.assert_not_called()
                responder.send.assert_not_called()
                if not outbound:
                    self.assertFalse(send(controller, data))
                    responder.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
