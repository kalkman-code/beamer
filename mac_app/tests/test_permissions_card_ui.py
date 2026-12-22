"""Offscreen AppKit tests for the Permissions ('This Mac') card layout and one-click prompts."""

from types import SimpleNamespace
from unittest import mock

from mac_app.tests.test_machines_panel import Base
from mac_app.tests.design_offscreen import settle
from mac_app.tests.test_window_geometry import kvm_bridge_app

import AppKit
import mac_permissions
import macos_compat
import readiness_page
import setup_card


class PermissionsCardUITests(Base):
    def setUp(self):
        super().setUp()
        self.grants = {"access": False, "post_event": False, "listening": False, "screen": True}
        for target, name, key in (
            (kvm_bridge_app, "accessibility_granted", "access"),
            (kvm_bridge_app, "post_event_granted", "post_event"),
            (kvm_bridge_app, "input_monitoring_granted", "listening"),
            (setup_card, "screen_recording_granted", "screen"),
        ):
            patcher = mock.patch.object(target, name, side_effect=lambda key=key: self.grants[key])
            patcher.start()
            self.addCleanup(patcher.stop)

        self.audio_states = {"system_audio": "not_determined", "microphone": "denied"}
        self.audio_requests = []
        self.audio_invalidations = []
        self.adapter = mock.Mock(supported=True, helper="/fake/beamer-audio")
        self.adapter.system_audio_permission.side_effect = lambda: self.audio_states["system_audio"]
        self.adapter.mic_permission_status.side_effect = lambda: self.audio_states["microphone"]
        self.adapter.request_automatic_permission.side_effect = (
            lambda direction, endpoint: self.audio_requests.append(direction) or True
        )
        self.adapter.invalidate_permission_cache.side_effect = (
            lambda key=None: self.audio_invalidations.append(key)
        )
        self.window.controller.audio_service = mock.Mock(adapter=self.adapter, available=True)

        self.fresh_probes = {}
        self.window._permission_probe_fn = lambda key: self.fresh_probes.get(key, False)
        self.tcc_calls = []

        def fake_tcc(cmd, **kwargs):
            self.tcc_calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.window._permission_reset_runner = fake_tcc

        self.opened = []
        patcher = mock.patch.object(
            setup_card, "open_settings", side_effect=lambda url: self.opened.append(url) or True
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        # Start from a clean permission history (preload_pages ran with synthetic grants=True).
        self.window.setup_flow.record.asked = frozenset()
        self.window.setup_flow.record.granted = frozenset()

        # Dismiss the first-launch setup card so all five permission rows are visible in the card.
        self.window._select_page("readiness")
        self.window.setup_card.flow.skip_all(self.window.setup_card.needs())
        self.refresh_card()

    def refresh_card(self):
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)

    def click(self, button):
        view = button.view
        self.assertFalse(view.isHiddenOrHasHiddenAncestor(), view.title())
        self.assertTrue(view.isEnabled(), view.title())
        self.assertTrue(
            AppKit.NSApp.sendAction_to_from_(view.action(), view.target(), view)
        )
        settle(self.window.window)

    def test_grid_columns_line_up_in_light_and_dark_across_widths(self):
        # Mix all display states simultaneously:
        # accessibility: Required (Allow…), post_event: Granted (hidden button),
        # input_monitoring: Granted pending relaunch (Relaunch), system_audio: Optional (Allow…),
        # microphone: Optional/Denied (Allow…)
        self.grants["post_event"] = True
        self.fresh_probes["input_monitoring"] = True
        self.audio_states["system_audio"] = "not_determined"
        self.audio_states["microphone"] = "denied"

        panel = self.window.readiness_panels["access"].panel
        keys = (
            ("accessibility", "input_monitoring", "system_audio", "microphone")
            if macos_compat.post_event_shares_accessibility_pane()
            else ("accessibility", "post_event", "input_monitoring", "system_audio", "microphone")
        )

        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for size in ((640, 800), (900, 900), (1100, 900), (1227, 1000)):
                with self.subTest(appearance=appearance, size=size):
                    self.window.window.setFrame_display_(((100000, 100000), size), False)
                    self.window.windowDidResize_(None)
                    self.refresh_card()

                    badge_rects = []
                    slot_rects = []
                    visible_button_rects = []
                    desc_rects = []
                    for key in keys:
                        row, button, _status = self.window.readiness_permission_rows[key]
                        self.assertFalse(row.view.isHiddenOrHasHiddenAncestor(), key)
                        badge_rect = row.status_pill.view.convertRect_toView_(
                            row.status_pill.view.bounds(), panel
                        )
                        slot_rect = row.button_slot.convertRect_toView_(
                            row.button_slot.bounds(), panel
                        )
                        desc_rect = row.description.view.convertRect_toView_(
                            row.description.view.bounds(), panel
                        )
                        badge_rects.append((key, badge_rect))
                        slot_rects.append((key, slot_rect))
                        desc_rects.append((key, desc_rect))
                        if not button.view.isHidden():
                            btn_rect = button.view.convertRect_toView_(button.view.bounds(), panel)
                            visible_button_rects.append((key, btn_rect))

                    # Every badge lines up with identical x, width and right edge.
                    ref_badge = badge_rects[0][1]
                    for key, rect in badge_rects[1:]:
                        self.assertAlmostEqual(rect.origin.x, ref_badge.origin.x, delta=0.5, msg=key)
                        self.assertAlmostEqual(rect.size.width, ref_badge.size.width, delta=0.5, msg=key)
                        self.assertAlmostEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(ref_badge), delta=0.5, msg=key)

                    # Every button slot and visible button shares identical x, width and right edge.
                    ref_slot = slot_rects[0][1]
                    for key, rect in slot_rects[1:]:
                        self.assertAlmostEqual(rect.origin.x, ref_slot.origin.x, delta=0.5, msg=key)
                        self.assertAlmostEqual(rect.size.width, ref_slot.size.width, delta=0.5, msg=key)
                        self.assertAlmostEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(ref_slot), delta=0.5, msg=key)
                    self.assertGreaterEqual(len(visible_button_rects), len(keys) - 1)
                    for key, rect in visible_button_rects:
                        self.assertAlmostEqual(rect.origin.x, ref_slot.origin.x, delta=0.5, msg=key)
                        self.assertAlmostEqual(rect.size.width, ref_slot.size.width, delta=0.5, msg=key)
                        self.assertAlmostEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(ref_slot), delta=0.5, msg=key)

                    # Every row's description wraps in a column of one identical width.
                    ref_desc = desc_rects[0][1]
                    for key, rect in desc_rects[1:]:
                        self.assertAlmostEqual(rect.origin.x, ref_desc.origin.x, delta=0.5, msg=key)
                        self.assertAlmostEqual(rect.size.width, ref_desc.size.width, delta=0.5, msg=key)

                    # No visible subview inside any permission row overflows the card panel.
                    panel_bounds = AppKit.NSInsetRect(panel.bounds(), -0.5, -0.5)
                    for key in keys:
                        row = self.window.readiness_permission_rows[key][0]
                        pending = [row.view]
                        while pending:
                            view = pending.pop()
                            if view.isHidden():
                                continue
                            rect = view.convertRect_toView_(view.bounds(), panel)
                            if rect.size.width > 0 and rect.size.height > 0:
                                self.assertTrue(
                                    AppKit.NSContainsRect(panel_bounds, rect),
                                    f"{key} {type(view).__name__} overflowed: {rect} vs {panel_bounds}",
                                )
                            pending.extend(view.subviews())

    def test_buttons_use_short_labels_and_descriptive_accessibility_names(self):
        self.fresh_probes["input_monitoring"] = True
        for variant, expected_open in (
            (
                "protection_override",
                {
                    "accessibility": "Open System & App Protection Override settings",
                    "input_monitoring": "Open Input Monitoring settings",
                    "system_audio": "Open System Audio Recording settings",
                    "microphone": "Open Microphone settings",
                },
            ),
            (
                "accessibility",
                {
                    "accessibility": "Open Accessibility settings",
                    "post_event": "Open Accessibility settings",
                    "input_monitoring": "Open Input Monitoring settings",
                    "system_audio": "Open System Audio Recording settings",
                    "microphone": "Open Microphone settings",
                },
            ),
        ):
            with self.subTest(variant=variant), mock.patch.object(
                macos_compat, "accessibility_pane_variant", return_value=variant
            ):
                self.refresh_card()
                for key, expected_label in expected_open.items():
                    row, button, _status = self.window.readiness_permission_rows[key]
                    self.assertFalse(row.view.isHiddenOrHasHiddenAncestor(), key)
                    self.assertEqual(row.view.accessibilityRole(), AppKit.NSAccessibilityGroupRole, key)
                    self.assertEqual(row.view.accessibilityLabel(), row.permission_name, key)
                    if key == "input_monitoring":
                        self.assertEqual(button.title, "Relaunch")
                        self.assertIn("Input Monitoring", button.view.accessibilityLabel())
                        self.assertEqual(button.view.cell().accessibilityLabel(), button.view.accessibilityLabel())
                    else:
                        self.assertEqual(button.title, "Allow…", key)
                        self.assertIn(row.permission_name, button.view.accessibilityLabel())
                        self.assertEqual(button.view.cell().accessibilityLabel(), button.view.accessibilityLabel())
                    open_view = row.open_settings_button.view
                    self.assertEqual(row.open_settings_button.title, "Open settings", key)
                    self.assertEqual(open_view.accessibilityLabel(), expected_label, key)
                    self.assertEqual(open_view.cell().accessibilityLabel(), expected_label, key)

                # Walk the real AX hierarchy under the Readiness document view and verify each
                # exposed Open settings AXButtonCell carries its own pane label.
                ax_open_labels = []
                def walk_ax(el):
                    role = el.accessibilityRole() if hasattr(el, "accessibilityRole") else ""
                    title = el.accessibilityTitle() if hasattr(el, "accessibilityTitle") else ""
                    if role == AppKit.NSAccessibilityButtonRole and title == "Open settings":
                        ax_open_labels.append(el.accessibilityLabel())
                    for child in (el.accessibilityChildren() if hasattr(el, "accessibilityChildren") else ()) or ():
                        walk_ax(child)
                walk_ax(self.window.pages["readiness"].documentView())
                self.assertEqual(ax_open_labels, list(expected_open.values()))

    def test_accessibility_and_post_event_merge_on_macos_27_and_stay_separate_on_older_macos(self):
        # On macOS 27.x (protection_override / device_control), only one row is shown and it
        # requires both grants before displaying Granted.
        for variant, expected_title in (
            ("protection_override", "System & App Protection Override"),
            ("device_control", "Device Control and Data Access"),
        ):
            with self.subTest(variant=variant), mock.patch.object(
                macos_compat, "accessibility_pane_variant", return_value=variant
            ):
                self.window.setup_flow.record.asked = frozenset()
                self.window.setup_flow.record.granted = frozenset()
                self.window._permission_confirm_key = None
                self.grants.update(access=True, post_event=False, listening=True)
                self.audio_states.update(system_audio="ready", microphone="ready")
                self.refresh_card()
                access_row, access_btn, access_status = self.window.readiness_permission_rows["accessibility"]
                post_row = self.window.readiness_permission_rows["post_event"][0]
                self.assertFalse(access_row.view.isHiddenOrHasHiddenAncestor())
                self.assertTrue(post_row.view.isHiddenOrHasHiddenAncestor())
                self.assertEqual(access_row.title.text, expected_title)
                self.assertEqual(access_status.text, "Required")
                self.assertEqual(access_btn.title, "Allow…")
                self.assertFalse(access_btn.view.isHiddenOrHasHiddenAncestor())

                # Clicking Allow… when accessibility is granted but post_event is missing requests post_event.
                with mock.patch.object(kvm_bridge_app.macos_compat, "post_event", return_value=False) as post_req:
                    self.click(access_btn)
                post_req.assert_called_once_with(kvm_bridge_app.Quartz, request=True)

                # Second click while still missing opens reset confirmation on the merged row.
                self.click(access_btn)
                self.assertFalse(access_row.confirm_box.isHidden())
                self.click(access_row.confirm_cancel_button)
                self.assertTrue(access_row.confirm_box.isHidden())

                # Once both grants are present, the single merged row turns Granted.
                self.grants["post_event"] = True
                self.refresh_card()
                self.assertEqual(access_status.text, "Granted")
                self.assertTrue(access_btn.view.isHiddenOrHasHiddenAncestor())
                self.assertTrue(post_row.view.isHiddenOrHasHiddenAncestor())

        # On macOS <= 26, Accessibility and Control this Mac stay as two separate rows.
        with mock.patch.object(macos_compat, "accessibility_pane_variant", return_value="accessibility"):
            self.grants.update(access=True, post_event=False, listening=True)
            self.refresh_card()
            access_row, access_btn, access_status = self.window.readiness_permission_rows["accessibility"]
            post_row, post_btn, post_status = self.window.readiness_permission_rows["post_event"]
            self.assertFalse(access_row.view.isHiddenOrHasHiddenAncestor())
            self.assertFalse(post_row.view.isHiddenOrHasHiddenAncestor())
            self.assertEqual(access_row.title.text, "Accessibility")
            self.assertEqual(post_row.title.text, "Control this Mac")
            self.assertEqual(access_status.text, "Granted")
            self.assertTrue(access_btn.view.isHiddenOrHasHiddenAncestor())
            self.assertEqual(post_status.text, "Required")
            self.assertFalse(post_btn.view.isHiddenOrHasHiddenAncestor())

    def test_not_determined_requests_directly_without_reset_or_confirm(self):
        with mock.patch.object(
            kvm_bridge_app.ApplicationServices, "AXIsProcessTrustedWithOptions", return_value=False
        ) as ax, mock.patch.object(
            kvm_bridge_app.macos_compat, "input_monitoring", return_value=False
        ) as monitoring, mock.patch.object(
            type(self.window),
            "_start_audio_permission_request",
            side_effect=lambda _self, _key, direction, requester: requester(direction, ""),
            autospec=True,
        ):
            self.click(self.window.access_button)
            self.click(self.window.input_button)
            self.click(self.window.system_audio_button)

        ax.assert_called_once()
        monitoring.assert_called_once_with(kvm_bridge_app.Quartz, request=True)
        self.assertEqual(self.audio_requests, ["send"])
        self.assertEqual(self.tcc_calls, [])
        for key in ("accessibility", "input_monitoring", "system_audio"):
            row = self.window.readiness_permission_rows[key][0]
            self.assertTrue(row.confirm_box.isHidden())

    def test_denied_and_stale_confirm_before_resetting_single_service_and_reprompting(self):
        # Microphone starts denied; input_monitoring becomes stale after being asked once.
        self.window.setup_flow.record.mark_asked("input_monitoring")
        self.refresh_card()

        mic_row = self.window.readiness_permission_rows["microphone"][0]
        self.assertTrue(mic_row.confirm_box.isHidden())

        # First click opens inline confirmation sentence and does NOT run tccutil yet.
        self.click(self.window.microphone_button)
        self.assertFalse(mic_row.confirm_box.isHidden())
        self.assertEqual(
            mic_row.confirm_label.text,
            "macOS has an old entry for Beamer. Reset it and ask again?",
        )
        self.assertEqual(self.tcc_calls, [])

        # Cancelling closes confirmation without touching TCC.
        self.click(mic_row.confirm_cancel_button)
        self.assertTrue(mic_row.confirm_box.isHidden())
        self.assertEqual(self.tcc_calls, [])

        # Confirming resets ONLY Microphone for uk.co.kalkman.beamer, invalidates cache, and requests via helper.
        self.click(self.window.microphone_button)
        with mock.patch.object(
            type(self.window),
            "_start_audio_permission_request",
            side_effect=lambda _self, _key, direction, requester: requester(direction, ""),
            autospec=True,
        ):
            self.click(mic_row.confirm_reset_button)

        self.assertTrue(mic_row.confirm_box.isHidden())
        self.assertEqual(
            self.tcc_calls,
            [["/usr/bin/tccutil", "reset", "Microphone", "uk.co.kalkman.beamer"]],
        )
        self.assertEqual(self.audio_invalidations, ["microphone"])
        self.assertEqual(self.audio_requests, ["mic_send"])

        # Stale input_monitoring resets ONLY ListenEvent for uk.co.kalkman.beamer, then prompts.
        self.tcc_calls.clear()
        im_row = self.window.readiness_permission_rows["input_monitoring"][0]
        self.click(self.window.input_button)
        self.assertFalse(im_row.confirm_box.isHidden())
        with mock.patch.object(
            kvm_bridge_app.macos_compat, "input_monitoring", return_value=False
        ) as monitoring:
            self.click(im_row.confirm_reset_button)

        self.assertEqual(
            self.tcc_calls,
            [["/usr/bin/tccutil", "reset", "ListenEvent", "uk.co.kalkman.beamer"]],
        )
        monitoring.assert_called_once_with(kvm_bridge_app.Quartz, request=True)

    def test_granted_pending_relaunch_shows_relaunch_message_and_never_stale_copy(self):
        # Even if previously granted/asked, a fresh probe returning True means granted pending relaunch.
        self.window.setup_flow.record.mark_granted("input_monitoring")
        self.window.setup_flow.record.mark_granted("system_audio")
        self.audio_states["system_audio"] = "denied"
        self.fresh_probes["input_monitoring"] = True
        self.fresh_probes["system_audio"] = True
        self.refresh_card()

        for key in ("input_monitoring", "system_audio"):
            row, button, status = self.window.readiness_permission_rows[key]
            self.assertEqual(status.text, "Granted", key)
            self.assertEqual(row.description.text, "Relaunch Beamer to finish", key)
            self.assertNotIn("old permission", row.description.text.casefold())
            self.assertEqual(button.title, "Relaunch", key)
            self.assertFalse(button.view.isHiddenOrHasHiddenAncestor(), key)
            self.assertTrue(row.confirm_box.isHidden(), key)

        # Clicking Relaunch routes to relaunch_ without running tccutil.
        self.window.quit_handler = mock.Mock()
        with mock.patch.object(kvm_bridge_app.subprocess, "Popen") as popen:
            self.click(self.window.input_button)
        self.assertTrue(
            popen.called or self.window.capture_status.text == "Quit Beamer and start it again."
        )
        self.assertEqual(self.tcc_calls, [])

    def test_granted_hides_primary_button_and_keeps_open_settings_link(self):
        self.grants.update(access=True, post_event=True, listening=True)
        self.audio_states.update(system_audio="ready", microphone="ready")
        visible_keys = (
            ("accessibility", "input_monitoring", "system_audio", "microphone")
            if macos_compat.post_event_shares_accessibility_pane()
            else ("accessibility", "post_event", "input_monitoring", "system_audio", "microphone")
        )
        self.refresh_card()

        for key in visible_keys:
            row, button, status = self.window.readiness_permission_rows[key]
            self.assertEqual(status.text, "Granted", key)
            self.assertTrue(button.view.isHiddenOrHasHiddenAncestor(), key)
            self.assertFalse(row.open_settings_button.view.isHiddenOrHasHiddenAncestor(), key)

        # Clicking each visible row's Open settings link opens that row's exact System Settings pane.
        for key in visible_keys:
            row = self.window.readiness_permission_rows[key][0]
            self.click(row.open_settings_button)

        self.assertEqual(
            self.opened,
            [setup_card.PERMISSION_URLS[key] for key in visible_keys],
        )
