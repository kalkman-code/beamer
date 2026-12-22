"""GH #95 v2 regression tests (macOS): all five symptoms with two local displays + peer.

1. "Animate transitions between this Mac's displays" (`local_displays`) toggle stays visible and is
   honoured on every path (OFF = nothing plays between own displays; ON = animates as designed).
2. Resistance 0 at the own-display seam (via global 0, per-seam 0 with `same=False`, or
   `own_screens_resistance=False`) produces no resistance and no cursor warp; drag bypass is honoured.
3. Settings persist cleanly across Cmd+Q restart (including flushing pending debounced saves).
4. "Pause crossing" suppresses both own-display resistance and own-display animations.
5. Turning off sharing sticks in both directions and is not bounced back by a peer or stale stamps.
"""

import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import (
    crossing_gate,
    crossing_resistance,
    crossing_state,
    feature_flags,
    local_screens,
    protocol,
    return_edge,
    screen_options,
    settings_sync,
)
from core.tests.app_methods import load_methods
import crossing
import effects_overlay
import kvm_bridge_app
import local_displays
import notch_island
from settings_store import SettingsStore, config_to_raw


MAC_ID = protocol.id_text(b"\x11" * 16)
LINUX_ID = protocol.id_text(b"\x22" * 16)
LINUX_ID_BYTES = b"\x22" * 16


def _mac_controller(displays, **crossing_overrides):
    controller_type = load_methods(
        "mac_app/bridge.py",
        "KVMController",
        [
            "_handle_local_mouse",
            "_reset_local_screens",
            "_handle_display_peer_mouse",
            "_edge_notch_return",
            "_modifier_crossing_held",
            "_drag19_trace_gate",
            "_log_app_hold",
            "send_settings",
        ],
        dict(
            return_edge=return_edge,
            feature_flags=feature_flags,
            crossing_resistance=crossing_resistance,
            screen_options=screen_options,
            crossing_gate=crossing_gate,
            protocol=protocol,
            settings_sync=settings_sync,
            CROSSING_RETRY_SECONDS=5,
            APP_HOLD_LOG_SECONDS=60.0,
        ),
    )
    controller = controller_type()
    controller_type.crossing_held = property(lambda app: app.crossing_paused)
    controller_type.app_hold = lambda app: ("full_screen", app.full_screen_app) if app.full_screen_app else None
    controller.clock = lambda: 10.0
    controller._drag19_trace_until = 0.0
    controller.home_hold = SimpleNamespace(blocks=lambda now: False)
    controller.crossing = SimpleNamespace(armed=False, reset=lambda: None, peers=[])
    controller.local_screens = local_screens.LocalScreens(controller.clock)
    controller._local_screens_pointer = None
    controller._local_screens_monitors = None
    controller._local_screens_display_map = None
    controller._modifier_crossing_held = lambda _event: False
    controller._crossing_failed = False
    controller._crossing_failed_at = 0
    controller._waiting_for_interior_motion = False
    controller._explain_edge = lambda *args, **kwargs: None
    controller._cursor_read_error_logged = False
    controller.crossing_paused = False
    controller.drawing_hold = False
    controller.full_screen_app = None
    controller._full_screen_app = None
    controller.redirecting = False
    controller.receiving = False
    controller.beam_feedback_paused = False
    controller.book = SimpleNamespace(lock=threading.RLock(), _load=lambda: {})
    controller._headless_pending = controller._headless_route = None
    controller._display_peer_result = {"routes": [], "inactive": {}}
    controller._peers_up = {}
    controller.responder = None
    controller.identity = lambda: {"id": b"\x11" * 16}
    controller.owner = SimpleNamespace(input_mode="both", on=None, away=False)
    feel = dict(crossing.DEFAULT_CROSSING, **crossing_overrides)
    controller.cfg = SimpleNamespace(crossing_modifier="", crossing=feel)
    controller.translator = SimpleNamespace(movement_event_types={1, 2})
    controller.quartz = SimpleNamespace(
        CGEventGetLocation=lambda event: event["point"],
        CGEventGetDoubleValueField=lambda event, field: event[field],
        kCGEventMouseMoved=1,
        kCGEventLeftMouseDragged=2,
        kCGMouseEventDeltaX="dx",
        kCGMouseEventDeltaY="dy",
    )
    controller._current_displays = lambda: list(displays)
    controller._current_desktop_bounds = lambda: (
        min(d[0] for d in displays),
        min(d[1] for d in displays),
        max(d[2] for d in displays),
        max(d[3] for d in displays),
    )
    controller._warp_cursor_to = mock.Mock()
    controller.on_local_screens = None
    controller.local_actions = SimpleNamespace(enabled=False, cancel=lambda: None)
    controller.logger = logging.getLogger("test-gh95-mac")
    return controller


def _tray_app(controller):
    app = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
    app.logger = logging.getLogger("test-gh95-mac-tray")
    app.controller = controller
    app.effects_overlay = effects_overlay.EffectsOverlay(controller, app.logger)
    app.effects_overlay.timer = mock.Mock()
    app.effects_overlay.timer.is_alive.return_value = False
    app.effects_overlay._notch = mock.Mock(return_value=None)
    app.effects_overlay._run = mock.Mock()
    app.edge_glow = kvm_bridge_app.EdgeGlow(controller, app.logger)
    app.edge_glow._draw = mock.Mock()
    app.notch_beam = mock.Mock()
    app.notch_island = mock.Mock()
    app.haptics = mock.Mock()
    app.gesture_overlay = mock.Mock()
    app.local_displays = local_displays.LocalDisplayWatcher(
        app._local_crossing,
        lambda: app.effects_overlay.wanted_local(controller.cfg.crossing),
        app.logger,
        suppressed=lambda: bool(
            controller.redirecting
            or controller.receiving
            or controller.crossing_held
            or controller.beam_feedback_paused
        ),
        monitors_provider=lambda: [
            return_edge.Rect(d[0], d[1], d[2] - d[0], d[3] - d[1])
            for d in controller._current_displays()
        ],
    )
    app.local_displays._read_displays()
    controller.on_local_screens = lambda *args: app._local_screens_feedback_main(*args)
    return app


def _layout_with_two_screens_and_peer():
    return {
        "machine_id": MAC_ID,
        "peers": [{"id": LINUX_ID, "name": "Ubuntu", "platform": "linux", "side": "left", "port": 24820}],
        "layout": {
            MAC_ID: {
                "x": 0, "y": 0, "w": 3360, "h": 1080,
                "displays": {
                    "0": {"x": 0, "y": 0, "w": 1440, "h": 900},
                    "1": {"x": 1440, "y": 0, "w": 1920, "h": 1080},
                },
            },
            LINUX_ID: {"x": -1920, "y": 0, "w": 1920, "h": 1080},
        },
    }


class MacGH95AllSymptomsTests(unittest.TestCase):
    # Reporter's exact setup: MacBook Retina (1440x900) + external QG241Y (1920x1080).
    TWO_LOCAL_SCREENS = [(0, 0, 1440, 900), (1440, 0, 3360, 1080)]

    # Symptom 1: local_displays toggle honoured on every path.
    def test_symptom1_local_displays_off_never_plays_on_own_seam_with_peer_present(self):
        cases = [
            ("reporter_exact_setup", dict(
                glow=True, glow_style="rupture", local_displays=False,
                resistance_px=120, own_screens_resistance=False, own_screens_drag_bypass=True,
                crossing_resistance={"same": False, "distances": {crossing_resistance.pair("0", "", "1"): 0}},
            )),
            ("nonzero_own_resistance_local_off", dict(
                glow=True, glow_style="rupture", local_displays=False,
                resistance_px=120, own_screens_resistance=True,
            )),
            ("classic_glow_local_off", dict(
                glow=True, glow_style="glow", local_displays=False,
                resistance_px=120, own_screens_resistance=True,
            )),
            ("glow_off_local_on", dict(
                glow=False, glow_style="rupture", local_displays=True,
                resistance_px=120, own_screens_resistance=True,
            )),
        ]
        for name, settings in cases:
            with self.subTest(case=name):
                controller = _mac_controller(self.TWO_LOCAL_SCREENS, **settings)
                controller.book = SimpleNamespace(
                    lock=threading.RLock(), _load=_layout_with_two_screens_and_peer
                )
                app = _tray_app(controller)
                with mock.patch.object(kvm_bridge_app.desktop_mac, "cursor_position", return_value=(1445, 450)):
                    controller._handle_local_mouse(1, dict(point=(1445, 450), dx=10, dy=0))
                    controller._handle_local_mouse(1, dict(point=(1580, 450), dx=140, dy=0))
                    app.local_displays._cursor_position = lambda: (1438, 450)
                    app.local_displays._moved(None)
                    app.local_displays._cursor_position = lambda: (1445, 450)
                    app.local_displays._moved(None)
                    app._local_crossing((1439, 450), "right", (1445, 450), "left")
                    app.effects_overlay.own_screen(
                        "right", 1.0, True, (1439, 450), 120, (0, 0, 1440, 900),
                        landing=(1445, 450), entry_edge="left",
                    )
                    app.edge_glow.own_screen("right", 1.0, True, (1439, 450), 120, (0, 0, 1440, 900))

                self.assertIsNone(app.effects_overlay.player.depart)
                self.assertIsNone(app.effects_overlay.player.arrival)
                app.effects_overlay._run.assert_not_called()
                app.edge_glow._draw.assert_not_called()
                self.assertFalse(app.effects_overlay.wanted_local(controller.cfg.crossing))
                self.assertFalse(app.effects_overlay.wanted_own_screen(controller.cfg.crossing))

    def test_symptom1_local_displays_on_animates_both_passive_and_active_own_crossings(self):
        # Passive slide with resistance 0: LocalDisplayWatcher plays local_crossing.
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True, glow_style="rupture", local_displays=True,
            resistance_px=120, own_screens_resistance=False,
            crossing_resistance={"same": False, "distances": {crossing_resistance.pair("0", "", "1"): 0}},
        )
        app = _tray_app(controller)
        with mock.patch.object(effects_overlay.desktop_mac, "monitors", return_value=[
            return_edge.Rect(0, 0, 1440, 900), return_edge.Rect(1440, 0, 1920, 1080),
        ]):
            app.local_displays._cursor_position = lambda: (1438, 450)
            app.local_displays._moved(None)
            app.local_displays._cursor_position = lambda: (1445, 450)
            app.local_displays._moved(None)
        self.assertIsNotNone(app.effects_overlay.player.depart)
        self.assertIsNotNone(app.effects_overlay.player.arrival)
        app.effects_overlay._run.assert_called()

        # Active resistance crossing with local_displays=True plays own_screen effect.
        controller2 = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True, glow_style="rupture", local_displays=True,
            resistance_px=40, own_screens_resistance=True,
        )
        app2 = _tray_app(controller2)
        with mock.patch.object(kvm_bridge_app.desktop_mac, "cursor_position", return_value=(1445, 450)), \
                mock.patch.object(effects_overlay.desktop_mac, "monitors", return_value=[
                    return_edge.Rect(0, 0, 1440, 900), return_edge.Rect(1440, 0, 1920, 1080),
                ]):
            controller2._handle_local_mouse(1, dict(point=(1445, 450), dx=10, dy=0))
        self.assertIsNotNone(app2.effects_overlay.player.depart)
        app2.effects_overlay._run.assert_called()

    # Symptom 2: resistance 0 means no resistance and no warp; toggles honoured.
    def test_symptom2_zero_resistance_no_warp_and_toggles_honoured(self):
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True, glow_style="rupture", local_displays=False,
            resistance_px=120, own_screens_resistance=False, own_screens_drag_bypass=True,
            crossing_resistance={"same": False, "distances": {crossing_resistance.pair("0", "", "1"): 0}},
        )
        controller.book = SimpleNamespace(
            lock=threading.RLock(), _load=_layout_with_two_screens_and_peer
        )
        app = _tray_app(controller)

        # Zero per-seam distance passes the original event with zero warp and zero animation.
        ev = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, ev), ev)
        controller._warp_cursor_to.assert_not_called()
        app.effects_overlay._run.assert_not_called()

        controller.cfg.crossing[crossing_resistance.KEY] = {
            "same": False, "distances": {crossing_resistance.pair("0", "", "1"): 60},
        }
        controller._local_screens_pointer = None
        ev = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, ev), ev)
        controller._warp_cursor_to.assert_not_called()
        app.effects_overlay._run.assert_not_called()

        controller.cfg.crossing["own_screens_resistance"] = True
        controller._local_screens_pointer = None
        self.assertIsNone(controller._handle_local_mouse(1, dict(point=(1445, 450), dx=10, dy=0)))
        controller._warp_cursor_to.assert_called_once_with((1439, 450))

        controller._warp_cursor_to.reset_mock()
        controller.local_screens.reset()
        controller._local_screens_pointer = None
        drag_ev = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(2, drag_ev), drag_ev)
        controller._warp_cursor_to.assert_not_called()

        # With drag bypass OFF, dragging is held too.
        controller.cfg.crossing["own_screens_drag_bypass"] = False
        controller._local_screens_pointer = None
        self.assertIsNone(controller._handle_local_mouse(2, dict(point=(1445, 450), dx=10, dy=0)))
        controller._warp_cursor_to.assert_called_once_with((1439, 450))

    # Symptom 3: Cmd+Q restart persists settings and flushes pending edits.
    def test_symptom3_restart_persists_all_local_display_and_resistance_settings(self):
        with tempfile.TemporaryDirectory(prefix="beamer-gh95-") as folder:
            path = Path(folder) / "settings.json"
            store = SettingsStore(path)
            settings = store.load_settings()
            settings["peers"] = [{
                "id": LINUX_ID, "name": "Ubuntu", "platform": "linux", "token": "a" * 32,
                "host": "192.0.2.20", "port": 24820, "hw": "", "send": True, "allow_drive": True,
                "in_use": True, "side": "left", "side_set_at": 100, "side_by": settings["machine_id"],
                "paired_with": [], "paired_at": 0, "linked": True, "from_1_4": False, "jump_key": "",
            }]
            settings["layout"] = {
                settings["machine_id"]: {
                    "x": 0, "y": 0, "w": 3360, "h": 1080,
                    "displays": {
                        "0": {"x": 0, "y": 0, "w": 1440, "h": 900},
                        "1": {"x": 1440, "y": 0, "w": 1920, "h": 1080},
                    },
                },
                LINUX_ID: {"x": -1920, "y": 0, "w": 1920, "h": 1080},
            }
            store.save_settings(settings)

            # Save per-seam crossing_resistance (same=False, own seam=0) via crossing_state.
            step1 = crossing_state.set_crossing_resistance(store.current(), False)
            store.save_settings(step1["settings"])
            seam_key = crossing_resistance.pair("0", "", "1")
            step2 = crossing_state.set_crossing_resistance(store.current(), None, [seam_key], 0)
            self.assertTrue(step2["accepted"])
            store.save_settings(step2["settings"])

            # Save flat Config edits (local_displays=False, own_screens_drag_bypass=True, same_on_both=False).
            raw = config_to_raw(store.load())
            raw["crossing"]["local_displays"] = False
            raw["crossing"]["own_screens_resistance"] = False
            raw["crossing"]["own_screens_drag_bypass"] = True
            raw["crossing"]["resistance_px"] = 120
            raw["same_on_both"] = False
            raw["same_groups"] = []
            store.save(raw)

            # Simulate fresh launch after Cmd+Q.
            restarted = SettingsStore(path)
            cfg = restarted.load()
            self.assertFalse(cfg.crossing["local_displays"])
            self.assertFalse(cfg.crossing["own_screens_resistance"])
            self.assertTrue(cfg.crossing["own_screens_drag_bypass"])
            self.assertEqual(cfg.crossing["resistance_px"], 120)
            self.assertEqual(
                cfg.crossing[crossing_resistance.KEY],
                {"same": False, "distances": {seam_key: 0}},
            )
            self.assertFalse(cfg.same_on_both)
            self.assertEqual(cfg.same_groups, [])

            # Verify TrayApp.quit_app flushes pending debounced edits before teardown.
            flushed = []
            tray = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
            tray.logger = logging.getLogger("test-gh95-quit")
            tray.control_window = SimpleNamespace(
                _flush=lambda: flushed.append(True),
                _update_install_job=None,
                screen_ink_overlay=None,
            )
            tray.research_timer = tray.research = tray.app_beam_feature = None
            tray.display_watch = tray.desktop_context = None
            tray.settings_store = SimpleNamespace(on_change=None)
            tray.controller = SimpleNamespace(
                on_status_change=None, on_response_time=None, stop=mock.Mock()
            )
            with mock.patch.object(kvm_bridge_app, "_finish_quit"):
                tray.quit_app()
            self.assertEqual(flushed, [True])

    # Symptom 4: Pause crossing removes both effect and resistance.
    def test_symptom4_pause_crossing_removes_both_resistance_and_effect(self):
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True, glow_style="rupture", local_displays=True,
            resistance_px=120, own_screens_resistance=True,
        )
        controller.crossing_paused = True
        app = _tray_app(controller)

        ev = dict(point=(1445, 450), dx=10, dy=0)
        self.assertIs(controller._handle_local_mouse(1, ev), ev)
        controller._warp_cursor_to.assert_not_called()

        app.local_displays._cursor_position = lambda: (1438, 450)
        app.local_displays._moved(None)
        app.local_displays._cursor_position = lambda: (1445, 450)
        app.local_displays._moved(None)
        app._local_crossing((1439, 450), "right", (1445, 450), "left")
        app._local_screens_feedback_main(
            return_edge.CROSS, "right", 1.0, (1439, 450), 120, (0, 0, 1440, 900)
        )

        self.assertIsNone(app.effects_overlay.player.depart)
        self.assertIsNone(app.effects_overlay.player.arrival)
        app.effects_overlay._run.assert_not_called()
        app.edge_glow._draw.assert_not_called()

    # Symptom 5: Turning sharing off sticks and never echoes back to a bytes-identified peer.
    def test_symptom5_send_settings_normalises_bytes_source_and_never_echoes_sender(self):
        controller = _mac_controller(self.TWO_LOCAL_SCREENS)
        link = SimpleNamespace(caps={"settings"}, live=lambda: True, post=mock.Mock(return_value=True))
        controller._peers_up = {LINUX_ID: link}
        payload = settings_sync.message_data(False, 500, by=LINUX_ID, groups=[])

        # Source arriving as raw 16-byte machine ID from responder must match str key in _peers_up.
        controller.send_settings(payload, source=LINUX_ID_BYTES)
        link.post.assert_not_called()

        # A different peer still receives the forwarded message.
        other_id = protocol.id_text(b"\x33" * 16)
        other_link = SimpleNamespace(caps={"settings"}, live=lambda: True, post=mock.Mock(return_value=True))
        controller._peers_up[other_id] = other_link
        controller.send_settings(payload, source=LINUX_ID_BYTES)
        link.post.assert_not_called()
        other_link.post.assert_called_once()

    def test_symptom5_mac_toggle_sharing_off_flushes_and_holds_against_stale_peer_on(self):
        with tempfile.TemporaryDirectory(prefix="beamer-gh95-sync-") as folder:
            path = Path(folder) / "settings.json"
            store = SettingsStore(path)
            settings = store.load_settings()
            own_id = settings["machine_id"]
            settings["peers"] = [{
                "id": LINUX_ID, "name": "Ubuntu", "platform": "linux", "token": "a" * 32,
                "host": "192.0.2.20", "port": 24820, "hw": "", "send": True, "allow_drive": True,
                "in_use": True, "side": "left", "side_set_at": 100, "side_by": own_id,
                "paired_with": [], "paired_at": 0, "linked": True, "from_1_4": False, "jump_key": "",
            }]
            store.save_settings(settings)

            raw = config_to_raw(store.load())
            raw.update(
                same_on_both=True,
                same_groups=["crossing"],
                same_set_at=500,
                same_by=LINUX_ID,
                same_stamps={"resistance_px": [505, own_id]},
                design_set_at=504,
            )
            cfg = store.save(raw)

            flushed = []
            sent = []
            window_type = load_methods(
                "mac_app/kvm_bridge_app.py",
                "ControlWindow",
                ["_set_same_groups", "_same_switch_changed", "apply_same"],
                dict(
                    copy=__import__("copy"),
                    time=__import__("time"),
                    config_to_raw=config_to_raw,
                    settings_sync=settings_sync,
                    SettingsError=kvm_bridge_app.SettingsError,
                    profiles=kvm_bridge_app.profiles,
                    crossing_state=crossing_state,
                    node_mode=kvm_bridge_app.node_mode,
                    protocol=protocol,
                    peerlist=kvm_bridge_app.peerlist,
                    KEY_NAME_TO_CODE=kvm_bridge_app.KEY_NAME_TO_CODE,
                    core_ways=kvm_bridge_app.core_ways,
                ),
            )
            win = window_type()
            win.logger = logging.getLogger("test-gh95-sync")
            win.settings_store = store
            win.controller = SimpleNamespace(
                cfg=cfg,
                book=store.book(),
                apply_settings=lambda new_cfg: setattr(win.controller, "cfg", new_cfg),
            )
            win.own_id = lambda: own_id
            win._flush = lambda: flushed.append(True)
            win._send_same = lambda data=None, source=None: sent.append((data, source))
            win._apply_followed_design = mock.Mock()
            win._show_same = mock.Mock()
            win._load_shared = mock.Mock()
            win.refresh = mock.Mock()
            win.previews = None
            win._same_undo = settings_sync.UndoSlot()
            win._receive_layout = mock.Mock(return_value=False)
            win._receive_design = mock.Mock()
            win._mac_values = lambda r: settings_sync.mac_values(r, own_id)
            win._apply_mac = lambda r, vals: settings_sync.apply_mac(r, vals, own_id)
            win._profile_event = mock.Mock()

            # Turning off "crossing" sharing flushes pending edits and stamps above design_set_at and same_stamps.
            with mock.patch("time.time", return_value=501.0):
                win._same_switch_changed("crossing", False)
            self.assertEqual(flushed, [True])
            self.assertFalse(win.controller.cfg.same_on_both)
            self.assertEqual(win.controller.cfg.same_groups, [])
            self.assertGreater(win.controller.cfg.same_set_at, 505)
            self.assertEqual(len(sent), 1)

            # A stale peer message with on=True at stamp 505 must NOT flip Mac back on.
            stale_peer_on = settings_sync.message_data(
                True, 505, settings_sync.mac_values(raw, LINUX_ID),
                by=LINUX_ID, groups=["crossing"], stamps={"resistance_px": [505, LINUX_ID]},
            )
            win.apply_same(stale_peer_on, peer=LINUX_ID_BYTES)
            self.assertFalse(win.controller.cfg.same_on_both)
            self.assertEqual(win.controller.cfg.same_groups, [])
            self.assertEqual(len(sent), 1)

            # Re-enabling sharing and then receiving peer's newer OFF also sticks on Mac and forwards with str source.
            win._set_same_groups(["crossing"])
            self.assertTrue(win.controller.cfg.same_on_both)
            sent.clear()
            peer_off = settings_sync.message_data(
                False, win.controller.cfg.same_set_at + 1, by=LINUX_ID, groups=[],
            )
            win.same_state = lambda: {"design_sync": None}
            win.apply_same(peer_off, peer=LINUX_ID_BYTES)
            self.assertFalse(win.controller.cfg.same_on_both)
            self.assertEqual(win.controller.cfg.same_groups, [])
            self.assertEqual(sent[-1][1], LINUX_ID)
            self.assertIsInstance(sent[-1][1], str)

    def test_animation_off_suppresses_effects_on_every_mac_path(self):
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=False,
            glow_style="rupture",
            shortcut_arrival=True,
            local_displays=True,
        )
        app = _tray_app(controller)
        step = crossing.Step(
            pressure=0.8,
            hold=True,
            pin=(0.0, 450.0),
            mac_edge="left",
            region=(0.0, 0.0, 1.0, 900.0),
            via="edge",
            peer="peer-1",
            way="edge:left",
        )
        app._crossing_feedback_main("pressure", step)
        app._crossing_feedback_main("tick", step)
        app._crossing_feedback_main("cross", step)
        app._crossing_feedback_main("arrive", step)
        app._crossing_feedback_main("home", step)
        app._driven_pressure_main("left", 0.5, False, (2.0, 450.0), None)
        app._driven_pressure_main("left", 1.0, True, (2.0, 450.0), None)
        app._driven_arrival_main("left", 2.0, 450.0, "peer-1")
        app._driven_arrival_main(None, 500.0, 450.0, "peer-1")
        app._show_landing(500.0, 450.0)
        app._local_screens_feedback_main(return_edge.CROSS, "right", 1.0, (1439, 450), 120, (0, 0, 1440, 900))
        app._local_crossing((1439, 450), "right", (1445, 450), "left")

        app.effects_overlay.departure("cross", step)
        app.effects_overlay.return_push("left", 1.0, True, (2.0, 450.0))
        app.effects_overlay.arrival("edge", 2.0, 450.0, "left")
        app.effects_overlay.switched(500.0, 450.0)
        app.effects_overlay.own_screen("right", 1.0, True, (1439, 450), 120, (0, 0, 1440, 900),
                                       landing=(1445, 450), entry_edge="left")
        app.effects_overlay.local_crossing((1439, 450), "right", (1445, 450), "left")
        app.edge_glow.update("cross", step)
        app.edge_glow.driven("left", 1.0, True, (2.0, 450.0))
        app.edge_glow.own_screen("right", 1.0, True, (1439, 450), 120, (0, 0, 1440, 900))

        island = notch_island.NotchIsland(controller, app.logger)
        island._draw = mock.Mock()
        island.update("cross")

        self.assertIsNone(app.effects_overlay.player.depart)
        self.assertIsNone(app.effects_overlay.player.arrival)
        app.effects_overlay._run.assert_not_called()
        app.edge_glow._draw.assert_not_called()
        app.notch_beam.update.assert_not_called()
        app.notch_island.update.assert_not_called()
        island._draw.assert_not_called()

    def test_shortcut_arrival_off_suppresses_switch_landing_even_when_glow_on(self):
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True,
            glow_style="rupture",
            shortcut_arrival=False,
        )
        app = _tray_app(controller)
        app._show_landing(500.0, 450.0)
        app.effects_overlay.switched(500.0, 450.0)
        self.assertIsNone(app.effects_overlay.player.arrival)
        app.effects_overlay._run.assert_not_called()

    def test_remote_peer_crossing_still_plays_effect_when_glow_is_on(self):
        controller = _mac_controller(
            self.TWO_LOCAL_SCREENS,
            glow=True,
            glow_style="rupture",
        )
        app = _tray_app(controller)
        step = crossing.Step(
            pressure=1.0,
            hold=False,
            pin=(0.0, 450.0),
            mac_edge="left",
            region=(0.0, 0.0, 1.0, 900.0),
            via="edge",
            peer="peer-1",
            way="edge:left",
        )
        app._crossing_feedback_main("cross", step)
        self.assertIsNotNone(app.effects_overlay.player.depart)


if __name__ == "__main__":
    unittest.main()
