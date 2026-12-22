"""GH #95 regression tests (Windows/Linux Qt): local display-to-display moves never play a
crossing effect, and turning crossing animations off suppresses effects on every path."""

import logging
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import crossing_resistance, local_screens, return_edge, screen_options
from core.tests.app_methods import load_methods

try:
    from PySide6.QtWidgets import QApplication
    import kvm_bridge_win
except ImportError as error:
    if not (error.name or "").startswith("PySide6"):
        raise
    kvm_bridge_win = None


def _qt_sender(monitors, *, resistance_px=120):
    sender_type = load_methods(
        "win_app/sender.py",
        "LinkSender",
        ["_press_local_screens", "_setting", "_crossing_distance", "_resistance"],
        dict(
            crossing_resistance=crossing_resistance,
            screen_options=screen_options,
            return_edge=return_edge,
            LOGGER=logging.getLogger("test-gh95-qt"),
        ),
    )
    sender = sender_type()
    sender_type.crossing_held = property(lambda app: app.crossing_paused)
    sender._config = SimpleNamespace(
        crossing_resistance_px=resistance_px,
        own_screens_hold_full_screen=False,
        own_screens_drag_bypass=True,
        own_screens_resistance=True,
    )
    sender.crossing_paused = False
    sender._local_full_screen_active = False
    sender._local_screens = local_screens.LocalScreens(lambda: 10.0)
    sender._cached_monitors = lambda: list(monitors)
    sender._cached_display_map = lambda: {str(i): m for i, m in enumerate(monitors)}
    sender._desktop_module = lambda: SimpleNamespace(set_cursor_position=mock.Mock())
    sender._own_screens_pressure_callback = None
    return sender


def _qt_owner(sender, *, edge_glow=True, glow_style="rupture", shortcut_arrival=True):
    config = SimpleNamespace(
        edge_glow=edge_glow,
        glow_style=glow_style,
        glow_colour="signal",
        shortcut_arrival=shortcut_arrival,
        shortcut_arrival_style="match",
        shortcut_colour="match",
        effect_length="normal",
        effect_size="medium",
        effect_pace=1.0,
        effect_size_fraction=0.045,
        surprise_style=False,
        surprise_style_pool="all",
        surprise_styles=[],
        surprise_colour=False,
        surprise_size=False,
        surprise_length=False,
        crossing_designs={},
        machine_id="a" * 32,
    )
    owner = SimpleNamespace(
        _closing=False,
        beam_feedback_paused=False,
        _config=config,
        sender=sender,
        effects=mock.Mock(failed=False, _fx=object()),
        glow=mock.Mock(),
        own_screens_strip=mock.Mock(value=mock.Mock(return_value=sender._config.crossing_resistance_px)),
        own_screens_pressure_timer=mock.Mock(),
        _own_screens_pressure_px=0.0,
        _own_screens_pressure_at=0.0,
        portal_feature=None,
    )
    owner._effect_overlay = lambda peer_id=None, way=None, arrival=False: (
        kvm_bridge_win.WindowsApplication._effect_overlay(owner, peer_id, way, arrival=arrival)
    )
    owner._switch_overlay = lambda: kvm_bridge_win.WindowsApplication._switch_overlay(owner)
    owner._on_pressure = mock.Mock(
        side_effect=lambda *args, **kwargs: kvm_bridge_win.WindowsApplication._on_pressure(owner, *args, **kwargs)
    )
    return owner


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class QtGH95LocalDisplayEffectTests(unittest.TestCase):
    TWO_LOCAL_MONITORS = [
        return_edge.Rect(0, 0, 1440, 900),
        return_edge.Rect(1440, 0, 1920, 1080),
    ]

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        wayland = mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False)
        wayland.start()
        self.addCleanup(wayland.stop)

    def test_local_display_move_never_plays_effect_with_effects_on_or_off(self):
        cases = [
            ("effects_on_zero_res", True, 0, "rupture"),
            ("effects_on_nonzero_res_rupture", True, 120, "rupture"),
            ("effects_on_nonzero_res_glow", True, 120, "glow"),
            ("effects_off_zero_res", False, 0, "rupture"),
            ("effects_off_nonzero_res", False, 120, "glow"),
        ]
        for name, edge_glow, resistance_px, style in cases:
            with self.subTest(case=name):
                sender = _qt_sender(self.TWO_LOCAL_MONITORS, resistance_px=resistance_px)
                owner = _qt_owner(sender, edge_glow=edge_glow, glow_style=style)
                sender._own_screens_pressure_callback = (
                    lambda edge, pressure, crossed, display, anchor:
                    kvm_bridge_win.WindowsApplication._on_own_screens_pressure(
                        owner, edge, pressure, crossed, display=display, position=anchor
                    )
                )
                # Feed local display-to-display moves (HOLD then CROSS) between Monitor 0 and Monitor 1.
                sender._press_local_screens(20, 0, (1435, 450))
                sender._press_local_screens(150, 0, (1439, 450))

                owner._on_pressure.assert_not_called()
                owner.effects.push.assert_not_called()
                owner.effects.arrive.assert_not_called()
                owner.effects.switched.assert_not_called()
                owner.glow.set_pressure.assert_not_called()

    def test_animation_off_suppresses_effects_on_every_qt_path(self):
        sender = _qt_sender(self.TWO_LOCAL_MONITORS, resistance_px=120)
        owner = _qt_owner(sender, edge_glow=False, glow_style="rupture", shortcut_arrival=True)

        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.5, False)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 1.0, True)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 2.0, 450.0, peer_id="peer-1")
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "corner:top_left", "left", 2.0, 2.0, peer_id="peer-1")
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "switch", "", 500.0, 450.0, peer_id="peer-1")
        kvm_bridge_win.WindowsApplication._on_own_screens_pressure(
            owner, "right", 1.0, True, display="0", position=(1439, 450)
        )

        self.assertIsNone(owner._effect_overlay("peer-1", "edge:left"))
        self.assertIsNone(owner._switch_overlay())
        owner.effects.push.assert_not_called()
        owner.effects.arrive.assert_not_called()
        owner.effects.switched.assert_not_called()
        owner.glow.set_pressure.assert_not_called()

    def test_shortcut_arrival_off_suppresses_switch_landing_even_when_edge_glow_on(self):
        sender = _qt_sender(self.TWO_LOCAL_MONITORS, resistance_px=120)
        owner = _qt_owner(sender, edge_glow=True, glow_style="rupture", shortcut_arrival=False)

        kvm_bridge_win.WindowsApplication._on_arrival(owner, "switch", "", 500.0, 450.0, peer_id="peer-1")
        self.assertIsNone(owner._switch_overlay())
        owner.effects.switched.assert_not_called()

    def test_remote_peer_crossing_still_plays_effect_when_edge_glow_is_on(self):
        sender = _qt_sender(self.TWO_LOCAL_MONITORS, resistance_px=120)
        owner = _qt_owner(sender, edge_glow=True, glow_style="rupture")

        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 1.0, True)
        owner.effects.push.assert_called_once_with("left", 1.0, True, part=None)

    def test_zero_resistance_and_per_seam_zero_pass_without_cursor_warp(self):
        sender = _qt_sender(self.TWO_LOCAL_MONITORS, resistance_px=120)
        sender._config.own_screens_resistance = False
        sender._config.crossing_resistance = {
            "same": False,
            "distances": {crossing_resistance.pair("0", "", "1"): 0},
        }
        warp = mock.Mock()
        sender._desktop_module = lambda: SimpleNamespace(set_cursor_position=warp)

        self.assertFalse(sender._press_local_screens(15, 0, (1435, 450)))
        warp.assert_not_called()

        # Uniform mode with global resistance 0 also passes without warping.
        sender._config.crossing_resistance = {"same": True, "distances": {}}
        sender._config.crossing_resistance_px = 0
        self.assertFalse(sender._press_local_screens(15, 0, (1435, 450)))
        warp.assert_not_called()
        sender._config.crossing_resistance_px = 120

        sender._config.crossing_resistance = {
            "same": False,
            "distances": {crossing_resistance.pair("0", "", "1"): 80},
        }
        self.assertFalse(sender._press_local_screens(15, 0, (1435, 450)))
        warp.assert_not_called()
        sender._config.own_screens_resistance = True
        self.assertTrue(sender._press_local_screens(15, 0, (1435, 450)))
        warp.assert_called_once()

        warp.reset_mock()
        sender.crossing_paused = True
        self.assertFalse(sender._press_local_screens(15, 0, (1435, 450)))
        warp.assert_not_called()

    def test_desk_only_frame_does_not_flip_same_on_both_back_on(self):
        import app_config
        from core import crossing_state, profiles, protocol, settings_sync

        mac = protocol.id_text(b"\x11" * 16)
        linux = protocol.id_text(b"\x22" * 16)
        settings = app_config.migrate(None, machine_id=linux)
        settings["peers"] = [{
            "id": mac, "name": "MacBook", "platform": "macos", "token": "a" * 32,
            "host": "192.0.2.5", "port": 24820, "hw": "", "send": True, "allow_drive": True,
            "in_use": True, "side": "right", "side_set_at": 100, "side_by": linux,
            "paired_with": [], "paired_at": 0, "linked": True, "from_1_4": False, "jump_key": "",
        }]
        settings = crossing_state.migrate(settings, "linux")["settings"]
        settings, _ = profiles.before_load(settings, now=100)
        settings, _ = profiles.after_load(settings, platform="linux", now=100)
        config = app_config.config_from_dict(app_config._flat_from_settings(settings))
        config.same_on_both = False
        config.same_groups = []
        config.same_set_at = 200
        config.same_by = linux

        owner = SimpleNamespace(
            config_path=None,
            _config=config,
            _peer_caps=lambda: {protocol.read_id(mac): {"settings", "profiles", "layout"}},
            _crossing_event_args=lambda: {"platform": "linux", "live": lambda _p: True, "gone": lambda _p: False, "now": 250},
            _profile_last_heard={},
            _carry_crossing=mock.Mock(),
            _design_states={},
            _persist=mock.Mock(return_value=True),
            _send_same=mock.Mock(),
            _show_same=mock.Mock(),
            _reflect_config=mock.Mock(),
            _configure_trigger=mock.Mock(),
            _apply_followed_design=mock.Mock(),
            _refresh_design_follow=mock.Mock(),
            same_undo=settings_sync.UndoSlot(),
            same_undo_timer=mock.Mock(),
            book=SimpleNamespace(peers=lambda: settings["peers"]),
            sender=mock.Mock(),
        )
        # Desk-only frame carrying a stale on=True envelope must NOT flip same_on_both back on!
        desk_only = settings_sync.desk_message_data(
            {"on": True, "set_at": 250, "by": mac, "groups": ["crossing"]},
            profiles.desk_message(settings),
        )
        with mock.patch.object(app_config, "load_settings", return_value=settings):
            kvm_bridge_win.WindowsApplication._on_settings(owner, mac, desk_only)

        self.assertFalse(owner._config.same_on_both)
        self.assertEqual(owner._config.same_groups, [])
        self.assertEqual(owner._config.same_set_at, 200)
        owner._persist.assert_not_called()
        owner._send_same.assert_not_called()

    def test_set_same_groups_off_flushes_pending_save_and_stamps_above_design_and_key_stamps(self):
        from core import protocol, settings_sync

        linux = protocol.id_text(b"\x22" * 16)
        config = SimpleNamespace(
            machine_id=linux,
            same_on_both=True,
            same_groups=["crossing"],
            same_set_at=500,
            same_by=linux,
            same_stamps={"resistance_px": [505, linux]},
            design_set_at=504,
        )
        calls = []
        owner = SimpleNamespace(
            _config=config,
            _save_pending=True,
            _persist=mock.Mock(side_effect=lambda: (calls.append("persist"), setattr(owner, "_save_pending", False), True)[2]),
            _send_same=mock.Mock(side_effect=lambda: calls.append("send")),
            _apply_followed_design=mock.Mock(),
            _show_same=mock.Mock(),
        )
        with mock.patch("time.time", return_value=501.0):
            kvm_bridge_win.WindowsApplication._set_same_groups(owner, [])

        self.assertFalse(config.same_on_both)
        self.assertEqual(config.same_groups, [])
        self.assertGreater(config.same_set_at, 505)
        self.assertEqual(calls, ["persist", "persist", "send"])


if __name__ == "__main__":
    unittest.main()
