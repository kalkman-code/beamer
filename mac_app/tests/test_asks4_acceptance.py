"""Native navigation checks without ordering a window or taking captures."""

import unittest
from unittest.mock import patch

from mac_app.tests.design_offscreen import AppKit, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from core import effects, feature_flags, protocol


class Asks4AcceptanceTests(unittest.TestCase):
    def setUp(self):
        import kvm_bridge_app
        with patch.object(kvm_bridge_app, "packaged_build", return_value="5237"):
            self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_design_navigation_has_no_live_portals_and_formats_playback_pace(self):
        control = self.control
        self.assertTrue(control.sidebar.rows["design"][1].accessibilityPerformPress())
        settle(control.window)
        self.assertEqual(control.page, "design")
        self.assertFalse(feature_flags.LIVE_PORTALS_ENABLED)
        self.assertFalse(hasattr(control, "portal_peek_switch"))
        control.length_select.set_numeric(1.7861673810840708)
        control._refresh_design_readouts()
        playback = control.grouped_design_anchors["playback"][1]
        self.assertTrue(control.length_readout.view.isDescendantOf_(playback))
        self.assertFalse(control.length_readout.view.isHiddenOrHasHiddenAncestor())
        seconds = effects.play_through_seconds(control._displayed_effect().id,
                                               control.length_select.numeric_value())
        self.assertEqual(control.length_readout.text, f"{seconds:.1f} s")
        self.assertEqual(effects.format_pace(control.length_select.numeric_value()), "1.79")
        self.assertIn("two_portals", [entry[0] for entry in control.glow_style_select.entries])
        import bridge
        offer = protocol.hello_v6(bytes([1]) * 16, "Synthetic Mac", "macos", "1.6", bridge.CAPABILITIES, 24820)
        self.assertTrue(offer["data"]["caps_extra"])
        self.assertLessEqual(len(offer["data"]["caps"]), protocol.MAX_CAPS)
        # The bridge lists supported capabilities. When paired setup is enabled,
        # setup_once_v1 travels only in caps_extra; when disabled, it is withheld
        # while every other offered capability is preserved.
        self.assertTrue(feature_flags.PAIRED_SETUP_ENABLED)
        self.assertIn(protocol.SETUP_ONCE_CAPABILITY, bridge.CAPABILITIES)
        self.assertNotIn(protocol.SETUP_ONCE_CAPABILITY, offer["data"]["caps"])
        self.assertIn(protocol.SETUP_ONCE_CAPABILITY, offer["data"]["caps_extra"])
        self.assertEqual(set(protocol.read_hello(offer)["caps"]), set(bridge.CAPABILITIES))
        with patch.object(feature_flags, "PAIRED_SETUP_ENABLED", False):
            held = protocol.hello_v6(bytes([1]) * 16, "Synthetic Mac", "macos", "1.6", bridge.CAPABILITIES, 24820)
            self.assertNotIn(protocol.SETUP_ONCE_CAPABILITY, held["data"]["caps_extra"])
            self.assertEqual(set(protocol.read_hello(held)["caps"]),
                             set(bridge.CAPABILITIES) - {protocol.SETUP_ONCE_CAPABILITY})

    def test_all_sidebar_rows_remain_separate_from_build_footer_after_clicks(self):
        control = self.control
        minimum = control.window.minSize()
        observations = []
        for appearance in ("dark", "light"):
            control._apply_appearance(appearance)
            for width in (minimum.width, 900):
                control.window.setFrame_display_(((100000, 100000), (width, minimum.height)), False)
                settle(control.window)
                sidebar = control.sidebar
                footer = sidebar.footer_words.view.superview()
                footer_rect = footer.convertRect_toView_(footer.bounds(), sidebar.view)
                for name, row, *_ in sidebar.rows.values():
                    self.assertTrue(row.accessibilityPerformPress(), name)
                    settle(control.window)
                    rect = row.convertRect_toView_(row.bounds(), sidebar.view)
                    self.assertFalse(AppKit.NSIntersectsRect(rect, footer_rect), (name, rect, footer_rect))
                    self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), rect), name)
                    if sidebar.view.isFlipped():
                        self.assertLessEqual(AppKit.NSMaxY(rect), AppKit.NSMinY(footer_rect), name)
                    else:
                        self.assertGreaterEqual(AppKit.NSMinY(rect), AppKit.NSMaxY(footer_rect), name)
                self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), footer_rect))
                self.assertFalse(control.window.isVisible())
                observations.append((appearance, width, footer_rect))
        print("ASKS4 Mac footer:", observations)
