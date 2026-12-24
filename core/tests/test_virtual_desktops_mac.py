"""Run Mac adapter decisions as extracted Python AST, without importing a GUI framework."""

import ast
import copy
import ctypes
import dataclasses
import functools
import logging
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import crossing_gate, feature_flags, local_actions, return_edge, virtual_desktops
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from mac_app import macos_compat

ROOT = Path(__file__).resolve().parents[2]
SCREEN = return_edge.Rect(0, 0, 100, 100)


def source(name, nodes, namespace=None, owner=None):
    tree = ast.parse((ROOT / "mac_app" / name).read_text(encoding="utf-8"))
    body = tree.body
    if owner is not None:
        body = next(node for node in body if isinstance(node, ast.ClassDef) and node.name == owner).body
    selected = [node for node in body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in nodes]
    namespace = dict(namespace or {})
    from core import feature_flags, log_repeat
    namespace.setdefault('feature_flags', feature_flags)
    namespace.setdefault('log_repeat', log_repeat)
    namespace.setdefault('threading', threading)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROOT / "mac_app" / name), "exec"), namespace)
    return namespace


def action(kind="wrap", edge="left", display="screen", **extra):
    return dict(actions=[dict(id="one", display=display, action=kind, shape="edge", edge=edge,
                              enabled=True, **extra)])


class MotionOrigin(unittest.TestCase):
    def setUp(self):
        self.origin = source("local_actions_mac.py", {"motion_origin"})["motion_origin"]

    def test_repeated_os_clipped_events_keep_the_whole_outward_delta(self):
        point = None
        backend = SimpleNamespace(point=(0, 50), displays=lambda: {"screen": SCREEN}, state=lambda: dict(
            effects=False, resistance_px=30, topology=1), feedback=lambda _: None, save=lambda _: None)
        backend.pointer = lambda: backend.point
        backend.place = lambda position: setattr(backend, "point", position)
        runtime = local_actions.Runtime(backend, action(), clock=lambda: 0)
        results = []
        for _ in range(3):
            origin = self.origin(point, (0, 50), -10, 0, backend.displays())
            point = (0, 50)
            results.append(runtime.motion(-10, 0, pointer=origin))
        self.assertEqual(backend.point, (95, 50))
        self.assertEqual(results[-1], (True, True))

    def test_large_seam_crossing_uses_the_tracked_source_display(self):
        displays = {"screen": SCREEN, "second": return_edge.Rect(100, 0, 100, 100)}
        self.assertEqual(self.origin((50, 50), (130, 50), 80, 0, displays), (50, 50))
        backend = SimpleNamespace(point=(130, 50), displays=lambda: displays, state=lambda: dict(
            effects=False, resistance_px=20, topology=1), feedback=lambda _: None, save=lambda _: None)
        backend.pointer = lambda: backend.point
        backend.place = lambda position: setattr(backend, "point", position)
        runtime = local_actions.Runtime(backend, action(edge="right"), clock=lambda: 0)
        self.assertEqual(runtime.motion(80, 0, pointer=(50, 50)), (True, True))
        self.assertEqual(backend.point, (4, 50))

    def test_exterior_clipping_handles_negative_display_origins(self):
        display = {"left": return_edge.Rect(-100, -100, 100, 100)}
        self.assertEqual(self.origin((-85, -50), (-100, -50), -40, 0, display), (-100, -50))

    def test_actual_controller_flow_counts_repeated_clipped_pressure(self):
        backend = SimpleNamespace(point=(0, 50), displays=lambda: {"screen": SCREEN}, state=lambda: dict(
            effects=False, resistance_px=30, topology=1), feedback=lambda _: None, save=lambda _: None)
        runtime = local_actions.Runtime(backend, action(), clock=lambda: 0)
        controller = SimpleNamespace(
            home_hold=SimpleNamespace(blocks=lambda _: False), clock=lambda: 0,
            _drag19_trace_until=0,
            crossing=mock.Mock(armed=False), local_screens=mock.Mock(), _local_screens_pointer=None,
            _display_peer_result={"routes": [], "inactive": {}},
            _current_displays=lambda: [(0, 0, 100, 100)], logger=logging.getLogger(__name__),
            _local_action_pointer=None, _crossing_failed=False, _crossing_failed_at=0,
            _waiting_for_interior_motion=False, _explain_edge=lambda *args, **kwargs: None,
            _handle_display_peer_mouse=lambda *_: False,
            _modifier_crossing_held=lambda _: False,
            crossing_paused=False, crossing_held=False, drawing_hold=False, redirecting=False, receiving=False, full_screen_app=None,
            translator=SimpleNamespace(movement_event_types={1}), cfg=SimpleNamespace(crossing={}, crossing_modifier=""),
            local_actions=runtime, local_actions_backend=backend, _cursor_read_error_logged=False,
            quartz=SimpleNamespace(CGEventGetLocation=lambda event: event["point"],
                CGEventGetDoubleValueField=lambda event, key: event[key],
                kCGMouseEventDeltaX="dx", kCGMouseEventDeltaY="dy"))
        backend.pointer = lambda: backend.point
        def place(point):
            backend.point = point
            controller._local_action_pointer = point
        backend.place = place
        methods = source("bridge.py", {"_handle_local_mouse", "_modifier_crossing_held", "_drag19_trace_gate",
                                       "_log_app_hold"}, dict(
            local_actions_mac=SimpleNamespace(motion_origin=self.origin), crossing_gate=crossing_gate,
            feature_flags=feature_flags, CROSSING_RETRY_SECONDS=30, APP_HOLD_LOG_SECONDS=60.0), owner="KVMController")
        controller._modifier_crossing_held = methods["_modifier_crossing_held"].__get__(controller)
        controller._drag19_trace_gate = methods["_drag19_trace_gate"].__get__(controller)
        controller._log_app_hold = methods["_log_app_hold"].__get__(controller)
        handle = methods["_handle_local_mouse"]
        for _ in range(3):
            self.assertIsNone(handle(controller, 1, dict(point=(0, 50), dx=-10, dy=0)))
        self.assertEqual(backend.point, (95, 50))


class AXObservation(unittest.TestCase):
    def observe(self, fullscreen=True, error=0, position=(0, 0), size=(100, 100)):
        attrs = {"AXFocusedWindow": object(), "AXFullScreen": fullscreen,
                 "AXPosition": position, "AXSize": size}
        services = SimpleNamespace(
            AXUIElementCreateApplication=lambda _: object(),
            kAXValueCGPointType=1, kAXValueCGSizeType=2,
            AXValueGetValue=lambda value, _kind, _out: (True, value))
        app = SimpleNamespace(bundleIdentifier=lambda: "test.app", localizedName=lambda: "Test",
                              processIdentifier=lambda: 42)
        function = source("kvm_bridge_app.py", {"_ax_full_screen_observation", "_ax_full_screen"}, dict(
            ApplicationServices=services, macos_compat=SimpleNamespace(
                ax_copy_attribute_value=lambda _window, attribute: (
                    error if attribute == "AXFullScreen" else 0, attrs[attribute])),
            desktop_mac=SimpleNamespace(stable_display_map=lambda: {"screen": SCREEN})))
        return function["_ax_full_screen_observation"](app)

    def test_focused_ax_fullscreen_is_confirmed_on_its_matching_display(self):
        observed = self.observe()
        self.assertEqual(observed["fullscreen"], "confirmed")
        self.assertEqual(observed["display"], "screen")

    def test_ax_failure_is_unknown_not_windowed(self):
        self.assertEqual(self.observe(error=-25205)["fullscreen"], "unknown")

    def test_successful_false_is_windowed(self):
        self.assertEqual(self.observe(fullscreen=False)["fullscreen"], "windowed")

    def test_window_spanning_unidentified_displays_cannot_arm_escape(self):
        self.assertEqual(self.observe(size=(200, 100))["fullscreen"], "unknown")


class MapDrawnActionDisplays(unittest.TestCase):
    """Actions drawn on the Crossing map carry its display index; the Mac feed is keyed by UUID."""

    def backend(self, stable, indexed):
        ns = source("local_actions_mac.py", {"Backend"}, dict(
            local_actions=local_actions,
            desktop_mac=SimpleNamespace(stable_display_map=lambda: stable, display_map=lambda: indexed)))
        return ns["Backend"](SimpleNamespace())

    def test_index_keys_follow_the_stable_keys_with_the_same_rectangle(self):
        other = return_edge.Rect(100, 0, 100, 100)
        shown = self.backend({"uuid-a": SCREEN, "uuid-b": other}, {"0": SCREEN, "1": other}).displays()
        self.assertEqual(list(shown), ["uuid-a", "uuid-b", "0", "1"])
        self.assertEqual(shown["0"], SCREEN)
        self.assertEqual(shown["1"], other)

    def test_an_index_with_no_matching_stable_display_stays_unavailable(self):
        shown = self.backend({"uuid-a": SCREEN}, {"0": SCREEN, "1": return_edge.Rect(100, 0, 100, 100)}).displays()
        self.assertEqual(list(shown), ["uuid-a", "0"])

    def test_a_map_drawn_next_action_fires_on_a_push_into_its_edge(self):
        backend = self.backend({"uuid-a": SCREEN}, {"0": SCREEN})
        backend.pointer = lambda: (0, 50)
        backend.physical_held = lambda: (False, False)
        backend.state = lambda: dict(effects=False, resistance_px=30, topology=1, supported=("switch",))
        backend.feedback = lambda _: None
        backend.save = lambda _: None
        backend.place = lambda _: None
        backend.switch = lambda decision: "queued"
        for display, fires in (("0", True), ("uuid-a", True), ("9", False)):
            runtime = local_actions.Runtime(backend, action("next", display=display), clock=lambda: 0)
            self.assertEqual(runtime.engine.config["actions"][0]["display"], display)
            fired = False
            for _ in range(10):
                runtime.motion(-10, 0, pointer=(0, 50))
                fired = fired or runtime.last_decision.kind == "switch"
            self.assertEqual(fired, fires, display)


class Adapter(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.events, self.queued = [], []
        self.injector = SimpleNamespace(_state_lock=threading.RLock(), _mods_down=set(),
                                        _held_codes={}, _buttons_down=set(),
                                        inject_key=lambda key, down: self.events.append((key, down)))
        quartz = SimpleNamespace(CGPreflightPostEventAccess=lambda: True)
        ns = source("local_actions_mac.py", {"Backend"}, dict(
            Quartz=quartz, ApplicationServices=SimpleNamespace(AXIsProcessTrusted=lambda: True),
            macos_compat=macos_compat,
            time=SimpleNamespace(monotonic=lambda: self.now), copy=copy, return_edge=return_edge,
            desktop_mac=SimpleNamespace(display_map=lambda: {"0": SCREEN}),
            input_injector_mac=self.injector, local_actions=local_actions,
            AppHelper=SimpleNamespace(callAfter=lambda callback, *args: self.queued.append((callback, args)))))
        self.controller = SimpleNamespace(cfg=SimpleNamespace(crossing={}, virtual_desktops={}),
                                          _full_screen_app=None, crossing_paused=False, crossing_held=False, redirecting=False,
                                          on_local_screens=None, notch_range=None, logger=logging.getLogger(__name__))
        self.backend = ns["Backend"](self.controller)
        self.backend.displays = lambda: {"screen": SCREEN}
        self.backend.pointer = lambda: (0, 50)
        self.backend.physical_held = lambda: (False, False)
        self.backend.machine_zones = lambda _: []
        self.backend.observation = dict(fullscreen="confirmed", display="screen", app="test.app", window=1, locked=False)
        self.backend.observed_at = 10
        self.backend.detector = lambda: dict(self.backend.observation)
        self.backend.place = lambda _: None

    def runtime(self, config=None):
        runtime = local_actions.Runtime(self.backend, config or action("next"), clock=lambda: self.now)
        self.controller.local_actions = runtime
        return runtime

    def drain(self):
        for callback, args in self.queued:
            callback(*args)
        self.queued.clear()

    def test_cached_detection_is_independent_of_fullscreen_hold(self):
        self.assertEqual(self.backend.state()["fullscreen"], "confirmed")
        self.assertFalse(self.backend.state()["fullscreen_hold"])

    def test_another_display_or_stale_observation_never_confirms_escape(self):
        self.backend.observation["display"] = "other"
        self.assertEqual(self.backend.state()["fullscreen"], "unknown")
        self.backend.observation["display"] = "screen"
        self.now += .3
        self.assertEqual(self.backend.state()["fullscreen"], "unknown")

    def test_queued_request_rechecks_cancellation_before_posting(self):
        runtime = self.runtime()
        runtime.motion(-200, 0)
        runtime.cancel()
        self.drain()
        self.assertEqual(self.events, [])

    def test_queued_request_rechecks_window_and_held_keys(self):
        for change in (lambda: self.backend.observation.update(window=2),
                       lambda: self.injector._held_codes.update(a=0)):
            self.setUp()
            runtime = self.runtime()
            runtime.motion(-200, 0)
            change()
            self.drain()
            self.assertEqual(self.events, [])

    def test_accepted_insertion_lands_once_without_claiming_observed_space(self):
        self.backend.place = mock.Mock()
        runtime = self.runtime()
        runtime.motion(-200, 0)
        self.backend.place.assert_not_called()
        self.drain()
        self.assertEqual(self.events, [("ctrl", True), ("right", True), ("right", False), ("ctrl", False)])
        self.assertEqual(runtime.last_decision.kind, "accepted")
        self.assertFalse(runtime.request_active(runtime.last_decision.request_id))
        self.backend.place.assert_called_once_with((15, 50))
        runtime.complete(runtime.last_decision.request_id, "observed")
        self.backend.place.assert_called_once_with((15, 50))

    def test_status_refresh_reads_permission_without_logging_locked_while_state_stays_locked(self):
        self.backend.observation = {}
        self.backend.observed_at = 0
        self.controller.cfg.virtual_desktops = virtual_desktops.normalise(None)
        self.controller.local_actions_backend = self.backend
        records = []
        self.controller.logger = SimpleNamespace(info=lambda msg, *args: records.append(msg % args if args else msg))
        refresh_status = source(
            "local_actions_ui.py",
            {"refresh_status"},
            dict(
                time=SimpleNamespace(monotonic=lambda: self.now),
                AppKit=SimpleNamespace(NSScreen=SimpleNamespace(screensHaveSeparateSpaces=lambda: True)),
                tr=lambda text: text,
                shell_targets=SimpleNamespace(option=lambda value: value),
            ),
            owner="Editor",
        )["refresh_status"]
        editor = SimpleNamespace(
            controller=self.controller,
            status=SimpleNamespace(set=mock.Mock()),
            action_status=SimpleNamespace(set=mock.Mock()),
            permissions_module=SimpleNamespace(view=SimpleNamespace(isHiddenOrHasHiddenAncestor=lambda: False)),
            action_module=SimpleNamespace(view=SimpleNamespace(isHiddenOrHasHiddenAncestor=lambda: False)),
            shell_checked_at=self.now,
            refresh_shell_choices=mock.Mock(),
            display_signature=(("screen", SCREEN),),
            refresh_displays=mock.Mock(),
            saved=SimpleNamespace(value=""),
            display=SimpleNamespace(value="screen"),
            config=virtual_desktops.normalise(None),
            available_shells=(),
        )
        refresh_status(editor)
        self.assertEqual(records, [])
        self.assertNotIn("Needs permission", editor.status.set.call_args.args[0])
        self.assertTrue(self.backend.state(log_blocked=False)["locked"])
        self.assertEqual(records, [])
        state = self.backend.state()
        self.assertTrue(state["locked"])
        self.assertTrue(any("session is locked or suspended" in entry for entry in records))

    def test_unchecked_normal_escape_cannot_post(self):
        config = action("escape", target="normal")
        config["shortcuts"] = {"normal": "ctrl+1"}
        runtime = self.runtime(config)
        runtime.motion(-200, 0)
        self.drain()
        self.assertEqual(self.events, [])

    def test_sleep_blocks_wrap_and_switch(self):
        self.backend.suspended = True
        runtime = self.runtime()
        self.assertEqual(runtime.motion(-200, 0), (False, False))
        self.assertEqual(self.queued, [])

    def test_permission_revocation_after_queueing_prevents_posting(self):
        runtime = self.runtime()
        runtime.motion(-200, 0)
        state = self.backend.state
        self.backend.state = lambda: {**state(), "permission": False}
        self.drain()
        self.assertEqual(self.events, [])

    def test_display_removal_after_queueing_prevents_posting(self):
        runtime = self.runtime()
        runtime.motion(-200, 0)
        self.backend.displays = lambda: {}
        self.drain()
        self.assertEqual(self.events, [])

    def test_silent_failure_paths_emit_rate_limited_logs(self):
        # Permission, locked, and topology failures each emit once per interval, then suppress repeats.
        self.controller.logger = mock.Mock()
        self.backend.LOG_INTERVAL = 60.0
        runtime = self.runtime()

        # 1. Permission denied on queued switch
        runtime.motion(-200, 0)
        orig_state = self.backend.state
        self.backend.state = lambda: {**orig_state(), "permission": False}
        self.drain()
        perm_count = sum("permission" in str(call.args[0]) for call in self.controller.logger.info.call_args_list)
        self.assertEqual(perm_count, 1)
        # Immediate repeat is rate-limited
        self.assertIsNone(self.backend._rate_limited_logger("permission"))

        # 2. Locked / suspended
        self.backend.state = orig_state
        self.backend.suspended = True
        self.backend.state()
        self.backend.state()
        locked_count = sum("locked or suspended" in str(call.args[0]) for call in self.controller.logger.info.call_args_list)
        self.assertEqual(locked_count, 1)
        self.backend.suspended = False

        # 3. Topology missing display
        self.backend.displays = lambda: {}
        self.backend.state()
        self.backend.state()
        topo_count = sum("topology" in str(call.args[0]) for call in self.controller.logger.info.call_args_list)
        self.assertEqual(topo_count, 1)

        # After the rate-limit interval elapses, another line is emitted.
        self.backend._logged_at["topology"] -= self.backend.LOG_INTERVAL + 1
        self.backend.state()
        self.assertEqual(sum("topology" in str(call.args[0]) for call in self.controller.logger.info.call_args_list), 2)

    def test_topology_logs_exclude_display_identifiers_and_pointer_positions(self):
        self.backend.pointer = lambda: (1234, 5678)
        decision = virtual_desktops.Decision("switch", dict(display="private-display"))
        with self.assertLogs(self.controller.logger, "INFO") as logs:
            self.backend.state()
            self.backend.feedback(decision)
            self.now += self.backend.LOG_INTERVAL
            self.backend.feedback(decision)
            self.backend.handoff(decision)
        self.assertEqual(len(logs.records), 2)
        for record in logs.records:
            self.assertIn("topology", record.getMessage())
            self.assertNotRegex(record.getMessage(), "private-display|1234|5678")


class DisplayIdentity(unittest.TestCase):
    def test_uuid_symbol_is_loaded_from_colorsync_with_explicit_ownership(self):
        libraries = []
        create = mock.Mock(return_value=27)
        read, release = mock.Mock(), mock.Mock()
        def library(path):
            libraries.append(path)
            return SimpleNamespace(CGDisplayCreateUUIDFromDisplayID=create) if "ColorSync.framework" in path else SimpleNamespace(
                CFUUIDGetUUIDBytes=read, CFRelease=release)
        fake_ctypes = SimpleNamespace(Structure=ctypes.Structure, c_uint8=ctypes.c_uint8,
                                     c_uint32=ctypes.c_uint32, c_void_p=ctypes.c_void_p, CDLL=library)
        ns = source("desktop_mac.py", {"_UUIDBytes", "_display_uuid_functions", "stable_display_key"}, dict(
            ctypes=fake_ctypes, functools=functools, uuid=uuid,
            _require=lambda: SimpleNamespace(CGDisplayMirrorsDisplay=lambda _: 0)))
        read.return_value = ns["_UUIDBytes"](*range(16))
        key = ns["stable_display_key"](11)
        self.assertEqual(key, "00010203-0405-0607-0809-0a0b0c0d0e0f")
        self.assertEqual(libraries, ["/System/Library/Frameworks/ColorSync.framework/ColorSync",
                                     "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"])
        create.assert_called_once_with(11)
        release.assert_called_once_with(27)
        self.assertEqual(create.argtypes, [ctypes.c_uint32])
        self.assertEqual(read.restype, ns["_UUIDBytes"])
        self.assertEqual(ctypes.sizeof(read.restype), 16)
        read.side_effect = RuntimeError("unknown UUID")
        with self.assertRaises(RuntimeError):
            ns["stable_display_key"](11)
        self.assertEqual(release.call_count, 2)

    def test_ids_stay_local_and_do_not_follow_transient_enumeration_order(self):
        order = [21, 3]
        rectangles = {21: SCREEN, 3: return_edge.Rect(-100, 0, 100, 100)}
        def bounds(identity):
            rect = rectangles[identity]
            return SimpleNamespace(origin=SimpleNamespace(x=rect.x, y=rect.y),
                                   size=SimpleNamespace(width=rect.width, height=rect.height))
        function = source("desktop_mac.py", {"stable_display_map"}, dict(
            _require=lambda: SimpleNamespace(CGDisplayBounds=bounds), display_ids=lambda _: order,
            stable_display_key=lambda identity: {21: "uuid-right", 3: "uuid-left"}[identity], Rect=return_edge.Rect))[
                "stable_display_map"]
        first = function()
        order.reverse()
        self.assertEqual(first, function())
        self.assertEqual(first["uuid-left"].x, -100)

    def test_mirrored_rectangles_are_one_logical_target_and_missing_identity_is_skipped(self):
        rect = SimpleNamespace(origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=100, height=100))
        function = source("desktop_mac.py", {"stable_display_map"}, dict(
            _require=lambda: SimpleNamespace(CGDisplayBounds=lambda _: rect), display_ids=lambda _: [1, 2, 3],
            stable_display_key=lambda identity: None if identity == 1 else "uuid", Rect=return_edge.Rect))[
                "stable_display_map"]
        self.assertEqual(function(), {"uuid": SCREEN})


class Persistence(unittest.TestCase):
    def test_config_roundtrip_owns_a_separate_root_document(self):
        ns = source("config.py", {"Config"}, dict(dataclass=dataclasses.dataclass, field=dataclasses.field,
                    DEFAULT_KEY_MAP={}, DEFAULT_CROSSING={}, virtual_desktops=virtual_desktops))
        cfg = ns["Config"]("", 1, "")
        cfg.crossing.update(methods=[], edge_parts=[])
        config_module = SimpleNamespace(key_map_style=lambda _: None)
        convert = source("settings_store.py", {"config_to_raw"}, dict(copy=copy, config_module=config_module))["config_to_raw"]
        raw = convert(cfg)
        self.assertEqual(raw["virtual_desktops"], virtual_desktops.normalise(None))
        self.assertNotIn("virtual_desktops", raw["crossing"])
        raw["virtual_desktops"]["actions"].append({})
        self.assertEqual(cfg.virtual_desktops["actions"], [])

    def test_physical_and_received_paths_share_the_controller_runtime(self):
        receiver = ast.parse((ROOT / "mac_app/windows_input.py").read_text(encoding="utf-8"))
        callbacks = [keyword.value for node in ast.walk(receiver) if isinstance(node, ast.Call)
                     for keyword in node.keywords if keyword.arg == "local_motion"]
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(ast.unparse(callbacks[0]), "controller.local_actions.motion")
        bridge = (ROOT / "mac_app/bridge.py").read_text(encoding="utf-8")
        self.assertIn("self.local_actions.motion(dx, dy, pointer=origin)", bridge)
        self.assertLess(bridge.index("self.local_actions.motion(dx, dy, pointer=origin)"),
                        bridge.index("outcome = self.local_screens.feed("))


if __name__ == "__main__":
    unittest.main()
