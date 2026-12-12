"""Traces every crossing-effect "move" from sender.py/receiver.py's pressure and arrival
callbacks to the call that actually reaches EffectOverlay or EdgeGlow, at the one hop that has no
test today: kvm_bridge_win.py's WindowsApplication._on_pressure / _on_arrival.

sender.py's LinkSender._notify_pressure(edge, pressure, crossed, part) and its arrival_callback --
an edge push, a Part-of-the-edge push, a corner push, a crossing, a switch home -- are already
proven by test_links.py's EdgeTests, CornerTests, TakingTests and OnwardTests. receiver.py's
pressure_callback and arrival_callback (the return-edge push and its arrival) are proven by
test_receiver.py's tests around line 716. Neither is repeated here: these tests start from the
(edge, pressure, crossed, part) / (method, edge, x, y) values those callbacks already produce and
check where they land.

_on_pressure and _on_arrival read self._effect_overlay() / self._switch_overlay() / self.effects /
self.glow / self._config, so a SimpleNamespace "owner" stands in for WindowsApplication -- the
same pattern test_effect_overlay.py's test_the_app_shows_a_switch_only_with_both_switches_on uses
to call WindowsApplication._switch_overlay directly, without building a whole app (tray icon,
hooks, Announcer, a real receiver socket). _effect_overlay and _switch_overlay are themselves
mocked here, at the overlay: what decides whether the chosen style
counts as "an effect" is config plumbing already covered by test_effect_overlay.py, not this
file's concern."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock
from PySide6.QtCore import QPointF, QRect

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# win_app first: run from the checkout root, its Mac theme.py would otherwise be the one imported.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PySide6.QtWidgets import QApplication

    import effect_overlay
    import kvm_bridge_win
except ImportError as error:  # PySide6 is only in the Windows venv
    if not (error.name or "").startswith("PySide6"):
        raise
    kvm_bridge_win = None


def _owner(edge_glow=True, glow_style="glow", glow_colour="signal", shortcut_arrival=True,
           shortcut_arrival_style="match", effect_size="medium", effects=None, glow=None):
    config = SimpleNamespace(
        edge_glow=edge_glow, glow_style=glow_style, glow_colour=glow_colour,
        shortcut_arrival=shortcut_arrival, shortcut_arrival_style=shortcut_arrival_style, effect_length="normal",
        effect_size=effect_size, effect_pace=1.0, effect_size_fraction=0.045,
        surprise_style=False, surprise_style_pool="all", surprise_styles=[],
    )
    return SimpleNamespace(_closing=False, beam_feedback_paused=False, _config=config,
                           effects=effects, glow=glow)


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class PressureRoutingTest(unittest.TestCase):
    """The Mac driving this PC and pushing back at the way home (receiver.py's pressure_callback,
    always with part=None) and this PC's own crossing out (sender.py's, part carrying Part of the
    edge) both end up on the same bridge.pressure signal and the same _on_pressure -- nothing
    here tells the two apart, which is why one set of tests covers both directions."""

    def setUp(self):
        # X11 and Windows, whatever session runs the suite; the Wayland tests set it themselves.
        wayland = mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False)
        wayland.start()
        self.addCleanup(wayland.stop)

    def test_an_edge_push_reaches_the_effects_overlay_when_the_style_is_an_effect(self):
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        overlay.push.assert_called_once_with("left", 0.4, False, part=None)

    def test_sender_pressure_is_sent_to_effects_and_the_local_resistance_strip(self):
        owner = SimpleNamespace(bridge=SimpleNamespace(
            pressure=mock.Mock(), local_pressure=mock.Mock()))
        kvm_bridge_win.WindowsApplication._relay_sender_pressure(owner, "top", 0.4, False, "start")
        owner.bridge.pressure.emit.assert_called_once_with("top", 0.4, False, "start")
        owner.bridge.local_pressure.emit.assert_called_once_with("top", 0.4, False, "start")

    def test_an_edge_push_reaches_edge_glow_when_the_style_is_glow(self):
        owner = _owner(glow_style="glow", glow_colour="ocean", glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        owner.glow.configure.assert_called_once_with("glow", "ocean", "normal", "medium", 1.0, 0.045)
        owner.glow.set_pressure.assert_called_once_with("left", 0.4, False, None, owner=None)

    def test_a_beam_style_push_configures_the_glow_as_beam(self):
        owner = _owner(glow_style="beam", glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        owner.glow.configure.assert_called_once_with("beam", "signal", "normal", "medium", 1.0, 0.045)

    def test_the_selected_size_reaches_the_glow_renderer(self):
        owner = _owner(glow_style="glow", glow=mock.Mock(), effect_size="large")
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        owner.glow.configure.assert_called_once_with("glow", "signal", "normal", "large", 1.0, 0.045)

    def test_an_effect_that_failed_earlier_falls_back_to_plain_glow(self):
        """_on_pressure's own comment: an effect that failed earlier in the run falls back to
        today's glow. A style that is neither "glow" nor "beam" (an effect id) still configures
        EdgeGlow as plain "glow" -- the effect id itself is never passed through."""
        owner = _owner(glow_style="wormhole", glow_colour="mono", glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        owner.glow.configure.assert_called_once_with("glow", "mono", "normal", "medium", 1.0, 0.045)

    def test_a_part_of_the_edge_push_passes_the_part_through_to_the_overlay(self):
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "right", 0.5, False, "end")
        overlay.push.assert_called_once_with("right", 0.5, False, part="end")

    def test_a_part_of_the_edge_push_passes_the_part_through_to_the_glow(self):
        owner = _owner(glow_style="glow", glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "right", 0.5, False, "end")
        owner.glow.set_pressure.assert_called_once_with("right", 0.5, False, "end", owner=None)

    def test_a_corner_push_reaches_the_overlay_with_its_corner(self):
        """sender.py names the corner in `part` (test_links.py's CornerTests), and the overlay
        plays the corner form from it."""
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "top", 1.0, True, "top_left")
        overlay.push.assert_called_once_with("top", 1.0, True, part="top_left")

    def test_a_crossing_carries_crossed_true_through_to_the_overlay(self):
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 1.0, True)
        overlay.push.assert_called_once_with("left", 1.0, True, part=None)

    @mock.patch.dict(os.environ, {"DISPLAY": ":0"})
    def test_wayland_pressure_passes_the_authoritative_cursor_to_a_native_overlay(self):
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        with mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", True), \
             mock.patch.object(kvm_bridge_win.platform_parts.desktop, "cursor_position", return_value=(7.5, 91.0)):
            kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)

        overlay.push.assert_called_once_with("left", 0.4, False, cursor=QPointF(7.5, 91.0), part=None)

    @mock.patch.dict(os.environ, {"DISPLAY": ":0"})
    def test_wayland_pressure_passes_cursor_and_desktop_bounds_to_the_proxy(self):
        owner = _owner(glow_style="rupture")
        overlay = kvm_bridge_win.EffectOverlayX11Proxy()
        overlay.push = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        box = QRect(-1920, 0, 3840, 2160)
        with mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", True), \
             mock.patch.object(kvm_bridge_win.platform_parts.desktop, "cursor_position", return_value=(7.5, 91.0)), \
             mock.patch.object(kvm_bridge_win, "desktop_box", return_value=box):
            kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)

        overlay.push.assert_called_once_with("left", 0.4, False, cursor=QPointF(7.5, 91.0), part=None, desk=box)

    def test_a_crossing_carries_crossed_true_through_to_the_glow(self):
        owner = _owner(glow_style="glow", glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 1.0, True)
        owner.glow.set_pressure.assert_called_once_with("left", 1.0, True, None, owner=None)

    def test_edge_glow_switched_off_in_settings_draws_nothing(self):
        owner = _owner(edge_glow=False, glow=mock.Mock())
        owner._effect_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        owner._effect_overlay.assert_not_called()
        owner.glow.set_pressure.assert_not_called()

    def test_a_closing_window_draws_nothing(self):
        owner = _owner(glow_style="rupture")
        owner._closing = True
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_pressure(owner, "left", 0.4, False)
        overlay.push.assert_not_called()


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class ArrivalMethodTest(unittest.TestCase):
    """Only a Mac has a notch: a PC below this one lands on its bottom edge as an edge crossing."""

    def test_a_mac_landing_on_the_bottom_edge_came_through_its_notch(self):
        self.assertEqual(kvm_bridge_win.arrival_method("bottom", "macos"), "notch")

    def test_a_pc_landing_on_the_bottom_edge_crossed_an_edge(self):
        self.assertEqual(kvm_bridge_win.arrival_method("bottom", "windows"), "edge")

    def test_an_unknown_driver_on_the_bottom_edge_crossed_an_edge(self):
        self.assertEqual(kvm_bridge_win.arrival_method("bottom", ""), "edge")

    def test_other_edges_are_edges_and_no_edge_is_a_switch(self):
        self.assertEqual(kvm_bridge_win.arrival_method("left", "macos"), "edge")
        self.assertEqual(kvm_bridge_win.arrival_method(None, "macos"), "switch")

    def test_receiver_event_uses_original_peer_platform_after_the_owner_changes(self):
        mac, pc = b'a'*16, b'b'*16
        owner = SimpleNamespace(server=SimpleNamespace(owner=pc), _peer_entries=[
            dict(id=kvm_bridge_win.protocol.id_text(mac), platform='macos'),
            dict(id=kvm_bridge_win.protocol.id_text(pc), platform='windows')],
            bridge=SimpleNamespace(arrived=SimpleNamespace(emit=mock.Mock())))
        owner._driver_platform = kvm_bridge_win.WindowsApplication._driver_platform.__get__(owner)
        current = lambda: True
        kvm_bridge_win.WindowsApplication._receiver_arrival(owner, mac, 'bottom', 10, 20, current)
        owner.bridge.arrived.emit.assert_called_once_with('notch', 'bottom', 10., 20., mac, current)
        owner.bridge.arrived.emit.reset_mock()
        owner.server.owner = mac
        kvm_bridge_win.WindowsApplication._receiver_arrival(owner, pc, 'bottom', 10, 20, current)
        owner.bridge.arrived.emit.assert_called_once_with('edge', 'bottom', 10., 20., pc, current)
        self.assertEqual(owner._driver_platform(b'c'*16), '')


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class ArrivalRoutingTest(unittest.TestCase):
    """`method` is decided before _on_arrival ever runs, by the inline lambdas that wire
    the responder's and sender.py's arrival_callback in WindowsApplication.__init__
    (kvm_bridge_win.py: "notch" if edge == "bottom" else "edge", or "switch" if edge is None, for
    the responder around line 286; "switch" if edge is None else "edge" for the sender around line
    312 -- the sender has no notch of its own, since only the Mac has one). Neither lambda is a
    separately callable unit, so it is not unit-tested on its own; these tests start from the
    method it would have produced and check where _on_arrival sends it."""

    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        # X11 and Windows, whatever session runs the suite.
        wayland = mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False)
        wayland.start()
        self.addCleanup(wayland.stop)

    def test_an_edge_crossing_arrival_reaches_the_effects_overlay_when_wanted(self):
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 10.0, 20.0)
        expected = effect_overlay.logical_point(10.0, 20.0)
        overlay.arrive.assert_called_once_with("edge", "left", expected)

    def test_arrival_snapshot_uses_the_peer_from_the_event_instead_of_a_new_owner(self):
        owner = _owner(glow_style="two_portals")
        view = (object(), 10.6)
        owner._active_peer_id = 'new-owner'
        owner.portal_feature = SimpleNamespace(clear_arrival=mock.Mock(), arrival_view=mock.Mock(return_value=view))
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 10, 20, 'original-peer')
        owner.portal_feature.clear_arrival.assert_called_once_with()
        owner.portal_feature.arrival_view.assert_called_once_with('original-peer', 'left', 10, 20, current=None)
        overlay.arrive.assert_called_once_with("edge", "left", effect_overlay.logical_point(10, 20), portal_view=view)

    def test_shortcut_replaces_and_clears_the_previous_arrival_snapshot(self):
        owner = _owner(glow_style="two_portals")
        owner.portal_feature = SimpleNamespace(clear_arrival=mock.Mock(), arrival_view=mock.Mock())
        owner._switch_overlay = mock.Mock(return_value=mock.Mock())
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "switch", "", 10, 20, 'original-peer')
        owner.portal_feature.clear_arrival.assert_called_once_with()
        owner.portal_feature.arrival_view.assert_not_called()

    def test_delayed_arrival_cannot_replace_a_newer_visit_without_a_snapshot(self):
        owner = _owner(glow_style="two_portals")
        owner.portal_feature = SimpleNamespace(clear_arrival=mock.Mock(), arrival_view=mock.Mock())
        owner._effect_overlay = mock.Mock()
        kvm_bridge_win.WindowsApplication._on_arrival(owner, 'edge', 'left', 10, 20,
                                                     'old-peer', current=lambda: False)
        owner._effect_overlay.assert_not_called()
        owner.portal_feature.clear_arrival.assert_not_called()
        owner.portal_feature.arrival_view.assert_not_called()

    def test_a_notch_crossing_arrival_reaches_the_effects_overlay_with_its_own_method(self):
        """The Mac's notch always lands on this PC's bottom edge (the receiver arrival lambda's
        own comment: "The Mac's notch crossing lands on this PC's bottom edge"), remapped to
        method "notch" before this point -- _on_arrival forwards the method name unchanged."""
        owner = _owner(glow_style="rupture")
        overlay = mock.Mock()
        owner._effect_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "notch", "bottom", 10.0, 20.0)
        expected = effect_overlay.logical_point(10.0, 20.0)
        overlay.arrive.assert_called_once_with("notch", "bottom", expected)

    def test_an_arrival_under_glow_only_calls_crossed_in_when_an_overlay_already_exists(self):
        """Glow and Beam are edge styles with no arrival. crossed_in only makes a waiting switch
        give way, so with no effects window yet there is nothing to tell (see the next test)."""
        owner = _owner(glow_style="glow")
        owner._effect_overlay = mock.Mock(return_value=None)
        owner.effects = mock.Mock()
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 10.0, 20.0)
        owner.effects.crossed_in.assert_called_once()

    def test_an_arrival_under_glow_with_no_overlay_ever_built_calls_nothing(self):
        owner = _owner(glow_style="glow")
        owner._effect_overlay = mock.Mock(return_value=None)
        owner.effects = None
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 10.0, 20.0)
        self.assertIsNone(owner.effects)

    def test_a_switch_arrival_with_no_edge_reaches_the_switch_overlay(self):
        owner = _owner(shortcut_arrival=True, shortcut_arrival_style="locator")
        overlay = mock.Mock()
        owner._switch_overlay = mock.Mock(return_value=overlay)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "switch", "", 10.0, 20.0)
        expected = effect_overlay.logical_point(10.0, 20.0)
        overlay.switched.assert_called_once_with(expected, "locator")

    def test_a_switch_arrival_does_nothing_when_the_locator_is_off(self):
        owner = _owner(shortcut_arrival=False)
        owner._switch_overlay = mock.Mock(return_value=None)
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "switch", "", 10.0, 20.0)
        owner._switch_overlay.assert_called_once()

    def test_an_arrival_plays_the_senders_per_crossing_design(self):
        owner = _owner(glow_style="glow")
        owner._config.machine_id = "pc"
        owner._config.surprise_style = False
        owner._config.surprise_style_pool = "curated"
        owner._config.surprise_styles = []
        owner._config.surprise_colour = False
        owner._config.surprise_size = False
        owner._config.surprise_length = False
        owner._config.crossing_designs = {
            "mac->pc:corner:top_right": {"glow_style": "aperture", "glow_colour": "sunset"},
            "mac->pc:part:right:middle": {"glow_style": "rupture", "glow_colour": "ocean"},
            "mac->pc:edge:right": {"glow_style": "flint", "glow_colour": "aurora"},
            "mac->pc:notch": {"glow_style": "bubble", "glow_colour": "mono"},
        }
        owner.sender = SimpleNamespace(
            _last_on="mac",
            _cached_monitors=lambda: [kvm_bridge_win.crossing.Rect(0, 0, 1920, 1080)],
        )
        owner.effects = SimpleNamespace(failed=False, _fx=True, configure=mock.Mock(), arrive=mock.Mock())
        owner._effect_overlay = lambda peer_id=None, way=None, arrival=False: (
            kvm_bridge_win.WindowsApplication._effect_overlay(owner, peer_id, way, arrival=arrival)
        )
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 0.0, 2.0)
        self.assertEqual(owner.effects.configure.call_args.args[:2], ("aperture", "sunset"))
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 0.0, 540.0)
        self.assertEqual(owner.effects.configure.call_args.args[:2], ("rupture", "ocean"))
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "edge", "left", 0.0, 900.0)
        self.assertEqual(owner.effects.configure.call_args.args[:2], ("flint", "aurora"))
        kvm_bridge_win.WindowsApplication._on_arrival(owner, "notch", "bottom", 960.0, 1078.0)
        self.assertEqual(owner.effects.configure.call_args.args[:2], ("bubble", "mono"))


if __name__ == "__main__":
    unittest.main()
