"""AppKit settings row census and binding checks for Wave 4 (P17) 1.6.0 Mac UI controls.

Covers:
- #31 / PR #38 / PR #40: own-display effects parity, passive zero-hold toggle, drag bypass
- #24 / PR #27: triple-Esc come-home toggle, local control toggle/status & shorthand IPC
- #76: per-app crossing exclusion list UI & foreground app polling
- #77: cursor centring selector
- #47 / PR #53: Russian/English keyboard layout sync toggle
- #37: One shared pointer toggle
- #82: UI font selector next to Window size
- #79: opt-in AWDL mitigation toggle, status, privilege setup sheet, and menu bar quick toggle
- #29: automatic copy-paste file transfer toggle and MB limit
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import awdl_mac
import rumps
import theme
from core import audio_product, return_edge, ui_font
from core.tests.audio_page_fixture import AudioFixture
from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from settings_store import SettingsStore, config_to_raw
from tray_menu import TrayMenu


def _real_store(control):
    """Replace offscreen_control_window's mocked store with a real disk-backed SettingsStore."""
    old_store = control.settings_store
    real = SettingsStore(old_store.path)
    real.save_settings(old_store.current())
    control.settings_store = real
    control.controller.book = real.book()
    return real


def _apply_real_settings(control):
    """Run ControlWindow._apply_settings even when offscreen_control_window stubbed the instance."""
    kvm_bridge_app.ControlWindow._apply_settings(control)


def _fake_awdl_snapshot(
    *,
    status=awdl_mac.STATUS_OFF,
    enabled=False,
    authorised=False,
    rule_installed=False,
    awdl_active=True,
    wifi_linked=False,
    lowered_by_beamer=False,
    last_error="",
):
    return awdl_mac.AwdlSnapshot(
        status=status,
        enabled=enabled,
        authorised=authorised,
        rule_installed=rule_installed,
        awdl_active=awdl_active,
        wifi_linked=wifi_linked,
        lowered_by_beamer=lowered_by_beamer,
        suspended=False,
        relower_count=0,
        last_error=last_error,
    )


class Issues16MacUiTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(theme.set_ui_font, ui_font.DEFAULT)

    def test_own_display_controls_exist_bind_and_persist(self):
        control = self.control
        store = _real_store(control)
        control._select_page("crossing")
        settle(control.window)

        self.assertFalse(control.own_screens_resistance_box.value)
        self.assertTrue(control.own_screens_drag_bypass_box.value)
        self.assertFalse(control.local_displays_box.value)

        with mock.patch.object(
            control, "_local_wrap_displays", return_value=[("0", "Built-in"), ("1", "Studio")]
        ):
            control._show_local_wrap()
            self.assertFalse(control.own_screens_resistance_box.view.isHidden())
            self.assertFalse(control.own_screens_drag_bypass_box.view.isHidden())
            self.assertFalse(control.local_displays_box.view.isHidden())
            self.assertFalse(control.local_displays_note.view.isHidden())

        with mock.patch.object(
            control, "_local_wrap_displays", return_value=[("0", "Built-in")]
        ):
            control._show_local_wrap()
            self.assertTrue(control.local_displays_box.view.isHidden())
            self.assertTrue(control.local_displays_note.view.isHidden())

        control.own_screens_drag_bypass_box.value = False
        control._own_screens_drag_bypass_changed(False)
        self.assertFalse(control.controller.cfg.crossing["own_screens_drag_bypass"])

        control.local_displays_box.value = True
        control._local_displays_changed(True)
        self.assertTrue(control.controller.cfg.crossing["local_displays"])

        _apply_real_settings(control)
        reloaded = SettingsStore(store.path).load()
        self.assertFalse(reloaded.crossing.get("own_screens_drag_bypass"))
        self.assertTrue(reloaded.crossing.get("local_displays"))

        control._load_profile_controls(config_to_raw(reloaded), page="crossing")
        self.assertFalse(control.own_screens_drag_bypass_box.value)
        self.assertTrue(control.local_displays_box.value)
        self.assertFalse(control.window.isVisible())

    def test_local_screens_feedback_honours_local_displays_toggle(self):
        app = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
        app.controller = SimpleNamespace(
            crossing_held=False,
            beam_feedback_paused=False,
            cfg=SimpleNamespace(
                crossing={"glow": True, "glow_style": "rupture", "glow_colour": "#ff3366", "local_displays": False}
            ),
        )
        app.effects_overlay = SimpleNamespace(
            wanted_own_screen=mock.Mock(side_effect=lambda feel: bool(feel.get("glow", True) and feel.get("local_displays", False))),
            own_screen=mock.Mock(),
        )
        app.edge_glow = SimpleNamespace(own_screen=mock.Mock())
        app.local_displays = SimpleNamespace(note_active_crossing=mock.Mock())

        app._local_screens_feedback_main(
            return_edge.CROSS, "right", 1.0, (1919, 500), 120, (0, 0, 1920, 1080)
        )
        app.effects_overlay.own_screen.assert_not_called()
        app.edge_glow.own_screen.assert_not_called()

        app.controller.cfg.crossing["local_displays"] = True
        with mock.patch.object(kvm_bridge_app.desktop_mac, "cursor_position", return_value=(1925, 500)):
            app._local_screens_feedback_main(
                return_edge.CROSS, "right", 1.0, (1919, 500), 120, (0, 0, 1920, 1080)
            )
            app._local_screens_feedback_main(
                return_edge.HOLD, "right", 0.5, (1919, 500), 120, (0, 0, 1920, 1080)
            )

        self.assertEqual(app.local_displays.note_active_crossing.call_count, 3)
        self.assertEqual(app.effects_overlay.own_screen.call_count, 2)
        app.edge_glow.own_screen.assert_not_called()

    def test_crossing_way_home_exclusions_and_cursor_centering_controls(self):
        control = self.control
        store = _real_store(control)
        control._select_page("crossing")
        settle(control.window)

        # Mounted in grouped Crossing panels
        back_panel = control.crossing_page.grouped_panels["back"]
        guard_panel = control.crossing_page.grouped_panels["guard"]
        self.assertTrue(control.escape_home_switch.view.isDescendantOf_(back_panel.view))
        self.assertTrue(control.cursor_centering_select.view.isDescendantOf_(
            control.crossing_page.grouped_panels["mode"].view))
        self.assertTrue(control.centre_pointer_on_leave_switch.view.isDescendantOf_(
            control.crossing_page.grouped_panels["mode"].view))
        self.assertTrue(control.crossing_exclusions.isDescendantOf_(guard_panel.view))

        # Defaults
        self.assertFalse(control.escape_home_switch.value)
        self.assertEqual(control.cursor_centering_select.value, "off")
        self.assertFalse(control.centre_pointer_on_leave_switch.value)
        self.assertEqual(
            [value for value, _title in control.cursor_centering_select.choices],
            list(return_edge.CURSOR_CENTERING_MODES),
        )
        self.assertEqual(str(control.crossing_exclusions.stringValue()), "")

        # Persist escape_home, cursor_centering and centre_pointer_on_leave through _apply_settings
        control.escape_home_switch.value = True
        control.cursor_centering_select.value = "shortcut"
        control.centre_pointer_on_leave_switch.value = True
        _apply_real_settings(control)

        reloaded = SettingsStore(store.path).load()
        self.assertTrue(reloaded.escape_home)
        self.assertEqual(reloaded.crossing.get("cursor_centering"), "shortcut")
        self.assertTrue(reloaded.crossing.get("centre_pointer_on_leave"))

        # Save per-app crossing exclusions via field action
        control.crossing_exclusions.setStringValue_("Steam, com.obsproject.obs-studio, Steam")
        control.crossingExclusionsChanged_(control.crossing_exclusions)
        self.assertEqual(control.crossing_exclusions_feedback.text, "")
        self.assertEqual(
            SettingsStore(store.path).load().crossing_excluded_apps,
            ["Steam", "com.obsproject.obs-studio"],
        )
        self.assertEqual(
            str(control.crossing_exclusions.stringValue()),
            "Steam, com.obsproject.obs-studio",
        )

        # Invalid control characters show error and revert to saved list
        control.crossing_exclusions.setStringValue_("Bad\x07App")
        control.crossingExclusionsChanged_(control.crossing_exclusions)
        self.assertTrue(control.crossing_exclusions_feedback.text)
        self.assertEqual(
            str(control.crossing_exclusions.stringValue()),
            "Steam, com.obsproject.obs-studio",
        )
        self.assertFalse(control.window.isVisible())

    def test_background_timer_and_foreground_app_polling_for_excluded_apps(self):
        app = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
        timer = SimpleNamespace(
            _alive=False,
            is_alive=lambda: timer._alive,
            start=lambda: setattr(timer, "_alive", True),
            stop=lambda: setattr(timer, "_alive", False),
        )
        app.full_screen_timer = timer
        app._quitting = False
        app._notch_failed = False
        app.display_watch = object()
        app.request_status_refresh = mock.Mock()
        app.control_window = SimpleNamespace(
            _pinned_portal_config=lambda: {"enabled": False, "receive_enabled": False}
        )
        app.controller = SimpleNamespace(
            input_ready=True,
            full_screen_app=None,
            foreground_app=None,
            _display_peer_fullscreen_display=None,
            cfg=SimpleNamespace(crossing={"hold_full_screen": False}, crossing_excluded_apps=["Steam"]),
            crossing_excluded_apps=lambda: list(app.controller.cfg.crossing_excluded_apps),
        )
        front_app = SimpleNamespace(
            bundleIdentifier=lambda: "com.valvesoftware.steam",
            localizedName=lambda: "Steam",
        )
        fake_workspace = SimpleNamespace(
            sharedWorkspace=lambda: SimpleNamespace(frontmostApplication=lambda: front_app)
        )
        with mock.patch.object(kvm_bridge_app.AppKit, "NSWorkspace", fake_workspace):
            app._sync_background_timer()
            self.assertTrue(timer.is_alive())
            app.check_full_screen(None)
            self.assertEqual(app.controller.foreground_app, ("com.valvesoftware.steam", "Steam"))
            app.controller.cfg.crossing_excluded_apps = []
            app._sync_background_timer()
            self.assertIsNone(app.controller.foreground_app)
            self.assertFalse(timer.is_alive())

    def test_keys_and_mouse_keyboard_sync_and_shared_pointer_toggles(self):
        control = self.control
        store = _real_store(control)
        control._select_page("features")
        settle(control.window)

        keyboard_panel = control.input_panels["keyboard"]
        sending_panel = control.input_panels["sending"]
        self.assertTrue(control.keyboard_sync_box.view.isDescendantOf_(keyboard_panel.view))
        self.assertTrue(control.shared_pointer_box.view.isDescendantOf_(sending_panel.view))
        self.assertFalse(control.keyboard_sync_box.value)
        self.assertFalse(control.shared_pointer_box.value)

        control.keyboard_sync_box.value = True
        control.shared_pointer_box.value = True
        _apply_real_settings(control)

        reloaded = SettingsStore(store.path).load()
        self.assertTrue(reloaded.keyboard_sync)
        self.assertTrue(reloaded.shared_pointer_mode)

        control._load(config_to_raw(reloaded), page="features")
        self.assertTrue(control.keyboard_sync_box.value)
        self.assertTrue(control.shared_pointer_box.value)
        self.assertFalse(control.window.isVisible())

    def test_ui_font_selector_next_to_window_size_applies_and_persists(self):
        control = self.control
        store = _real_store(control)
        control._select_page("app")
        settle(control.window)

        self.assertIn("Settings text and controls size", control.app_setting_rows)
        self.assertIn("Interface font", control.app_setting_rows)
        self.assertEqual(
            [value for value, _label in control.ui_font_select.choices],
            list(ui_font.CHOICES),
        )
        self.assertEqual(control.ui_font_select.value, "default")

        index = next(
            idx for idx, (value, _label) in enumerate(control.ui_font_select.choices)
            if value == "system"
        )
        control.ui_font_select.popup.menu().performActionForItemAtIndex_(index)
        settle(control.window)

        self.assertEqual(control._ui_font, "system")
        self.assertEqual(theme.ui_font_choice(), "system")
        self.assertEqual(SettingsStore(store.path).load().ui_font, "system")
        self.assertFalse(control.window.isVisible())

    def test_ui_font_switch_redraws_drawn_label_text_live(self):
        # #82: labels draw attributed strings that carry their own font; a live switch must
        # reface them, not only the controls whose setFont_ it calls.
        control = self.control
        _real_store(control)
        control._select_page("app")
        settle(control.window)

        def drawn_families():
            families, stack = [], [control.window.contentView()]
            while stack:
                view = stack.pop()
                stack.extend(view.subviews() or ())
                read = getattr(view, "attributedStringValue", None)
                text = read() if callable(read) else None
                if text is None or not text.length():
                    continue
                index = 0
                while index < text.length():
                    face, span = text.attribute_atIndex_effectiveRange_(
                        AppKit.NSFontAttributeName, index, None)
                    if face is not None and theme._is_managed_nsfont(face):
                        families.append(str(face.familyName()))
                    index = span.location + span.length
            return families

        before = drawn_families()
        self.assertGreater(len(before), 10)
        for choice in ("readable", "system", "default"):
            index = next(idx for idx, (value, _label) in enumerate(control.ui_font_select.choices)
                         if value == choice)
            control.ui_font_select.popup.menu().performActionForItemAtIndex_(index)
            settle(control.window)
            self.assertEqual(theme.ui_font_choice(), choice)
            expected = {str(theme.font(13).familyName()), str(theme.mono_font(13).familyName())}
            stale = sorted(set(drawn_families()) - expected)
            self.assertEqual(stale, [], choice)

    def test_ui_font_switch_refaces_choices_and_resizes_buttons_on_built_pages(self):
        # #82 pre-pass: on Keys & mouse a disabled choice kept its styled title in the old face, and
        # High legibility clipped "Key routing details" in the width measured in the old face.
        control = self.control
        _real_store(control)
        control._select_page("features")
        settle(control.window)
        page = control.pages["features"].documentView()

        def views(root):
            stack = [root]
            while stack:
                view = stack.pop()
                stack.extend(view.subviews() or ())
                yield view

        for choice in ("readable", "system", "default"):
            control._select_page("app")
            settle(control.window)
            index = next(idx for idx, (value, _label) in enumerate(control.ui_font_select.choices)
                         if value == choice)
            control.ui_font_select.popup.menu().performActionForItemAtIndex_(index)
            control._select_page("features")
            settle(control.window)
            family = str(theme.font(13).familyName())
            for view in views(page):
                if isinstance(view, AppKit.NSPopUpButton) and not view.isEnabled():
                    item = view.selectedItem()
                    title = item.attributedTitle() if item is not None else None
                    if title is not None and title.length():
                        face = title.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)[0]
                        self.assertEqual(str(face.familyName()), family, (choice, str(item.title())))
                elif isinstance(view, AppKit.NSButton) and str(view.title()) == "Key routing details":
                    available = view.cell().drawingRectForBounds_(view.bounds()).size.width
                    self.assertLessEqual(view.attributedTitle().size().width, available + 1, choice)

    def test_ui_font_switch_refaces_the_detached_crossing_header(self):
        # polish300 #1: the Crossing stage (title, intro, active profile, Pause crossing) is out of
        # the window while another page shows, so a switch made on App left it in the old face.
        control = self.control
        _real_store(control)
        for key in ("crossing", "app"):
            control._select_page(key)
            settle(control.window)
        title = control.page_titles["crossing"].view
        self.assertIsNone(title.window())
        for choice in ("system", "readable", "default"):
            index = next(idx for idx, (value, _label) in enumerate(control.ui_font_select.choices)
                         if value == choice)
            control.ui_font_select.popup.menu().performActionForItemAtIndex_(index)
            settle(control.window)
            face = title.attributedStringValue().attribute_atIndex_effectiveRange_(
                AppKit.NSFontAttributeName, 0, None)[0]
            self.assertEqual(str(face.familyName()), str(theme.font(13).familyName()), choice)

    def test_segmented_measures_its_single_line_width_again_in_a_new_face(self):
        # polish300 #2: rows stack a choice under its caption from single_line_width; measured in
        # the build face, High legibility wrapped "System" mid-word at 300%.
        import widgets
        choices = [("system", "System"), ("light", "Light"), ("dark", "Dark")]
        selector = widgets.Segmented(choices)
        built = selector.single_line_width
        self.addCleanup(theme.set_ui_font, theme.ui_font_choice())
        theme.apply_ui_font("readable", view=selector.view)
        self.assertEqual(selector.single_line_width, widgets.Segmented(choices).single_line_width)
        self.assertNotEqual(selector.single_line_width, built)

    def test_segmented_re_measures_its_own_cap_in_a_new_face_but_keeps_a_set_one(self):
        # Final review #4: refit re-measured single_line_width but kept the build face's cap, so
        # a wider face stayed capped below its own single-line width.
        import widgets
        choices = [("system", "System"), ("light", "Light"), ("dark", "Dark")]
        selector = widgets.Segmented(choices)
        fixed = widgets.Segmented(choices)
        fixed.set_cap(208)
        built = selector.cap
        self.addCleanup(theme.set_ui_font, theme.ui_font_choice())
        theme.apply_ui_font("readable", view=selector.view)
        theme.apply_ui_font("readable", view=fixed.view)
        fresh = widgets.Segmented(choices)
        self.assertNotEqual(fresh.cap, built)
        self.assertEqual(selector.cap, fresh.cap)
        self.assertEqual(selector.cap_constraint.constant(), fresh.cap)
        self.assertEqual(fixed.cap, 208)

    def test_ui_font_switch_keeps_mixed_runs_in_one_label(self):
        text = AppKit.NSMutableAttributedString.alloc().initWithString_("Plain Bold")
        text.addAttribute_value_range_(AppKit.NSFontAttributeName, theme.font(13, 400), (0, 6))
        text.addAttribute_value_range_(AppKit.NSFontAttributeName, theme.font(13, 700), (6, 4))
        field = AppKit.NSTextField.labelWithString_("")
        field.setAttributedStringValue_(text)
        theme.apply_ui_font("readable", view=field)
        shown = field.attributedStringValue()
        plain = shown.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)[0]
        bold = shown.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 7, None)[0]
        self.assertEqual(str(plain.familyName()), str(theme.font(13).familyName()))
        self.assertEqual(str(bold.familyName()), str(theme.font(13).familyName()))
        self.assertNotEqual(theme._weight_from_nsfont(plain), theme._weight_from_nsfont(bold))

    def test_awdl_toggle_status_and_privilege_sheet_on_computers_page(self):
        control = self.control
        store = _real_store(control)
        control._select_page("computers")
        settle(control.window)

        snap = _fake_awdl_snapshot(
            status=awdl_mac.STATUS_NEEDS_PERMISSION,
            enabled=True,
            authorised=False,
            rule_installed=False,
        )
        fake_awdl = SimpleNamespace(
            available=True,
            status=awdl_mac.STATUS_NEEDS_PERMISSION,
            snapshot=mock.Mock(return_value=snap),
            refresh_authorisation=mock.Mock(return_value=False),
            grant_privilege=mock.Mock(return_value=awdl_mac.PrivilegeResult(ok=True)),
            revoke_privilege=mock.Mock(return_value=awdl_mac.PrivilegeResult(ok=True)),
            set_enabled=mock.Mock(),
            stop=mock.Mock(),
        )
        control.controller.awdl_controller = fake_awdl

        self.assertTrue(control.awdl_switch.view.isDescendantOf_(control.page_bodies["computers"]))
        control._awdl_toggled(True)
        self.assertTrue(SettingsStore(store.path).load().disable_awdl_while_linked)
        fake_awdl.refresh_authorisation.assert_called_once_with()
        self.assertEqual(
            control.awdl_status_label.text,
            awdl_mac.status_text(awdl_mac.STATUS_NEEDS_PERMISSION),
        )
        self.assertFalse(control.awdl_setup_button.view.isHidden())
        self.assertTrue(control.awdl_revoke_button.view.isHidden())

        # Privilege setup sheet triggers grant_privilege when approved
        captured = {}

        class FakeAlert:
            def setMessageText_(self, text):
                captured["message"] = text

            def setInformativeText_(self, text):
                captured["info"] = text

            def addButtonWithTitle_(self, title):
                captured.setdefault("buttons", []).append(title)
                return SimpleNamespace(setKeyEquivalent_=lambda _key: None)

            def beginSheetModalForWindow_completionHandler_(self, win, handler):
                captured["window"] = win
                captured["handler"] = handler

        fake_alert = FakeAlert()
        fake_alert_cls = SimpleNamespace(alloc=lambda: SimpleNamespace(init=lambda: fake_alert))

        def fake_show_alert(alert, decline, handler, **_kwargs):
            captured["alert"] = alert
            captured["decline"] = decline
            captured["handler"] = handler

        import setup_once_ui
        with mock.patch.object(
            kvm_bridge_app.AppKit, "NSAlert", fake_alert_cls
        ), mock.patch.object(
            setup_once_ui, "show_alert", side_effect=fake_show_alert
        ), mock.patch.object(control, "_run_awdl_privilege_action") as run_action:
            control._open_awdl_privilege_sheet()
            self.assertIs(captured["alert"], fake_alert)
            self.assertEqual(captured["decline"], AppKit.NSAlertSecondButtonReturn)
            self.assertIn("AWDL", captured["info"])
            captured["handler"](AppKit.NSAlertFirstButtonReturn)
            run_action.assert_called_once_with(fake_awdl.grant_privilege)

        # Error result surfaces detail text; ok result clears it. The real controller
        # records a failed grant's error in its snapshot, which the refresh then shows.
        fake_awdl.snapshot.return_value = _fake_awdl_snapshot(
            status=awdl_mac.STATUS_NEEDS_PERMISSION,
            enabled=True,
            authorised=False,
            rule_installed=False,
            last_error="Refused by macOS",
        )
        control._apply_awdl_privilege_result(
            awdl_mac.PrivilegeResult(ok=False, cancelled=False, error="Refused by macOS")
        )
        self.assertEqual(control.awdl_detail_note.text, "Refused by macOS")
        fake_awdl.snapshot.return_value = _fake_awdl_snapshot(
            status=awdl_mac.STATUS_ACTIVE, enabled=True, authorised=True, rule_installed=True
        )
        control._apply_awdl_privilege_result(awdl_mac.PrivilegeResult(ok=True))
        self.assertEqual(control.awdl_detail_note.text, "")
        self.assertTrue(control.awdl_setup_button.view.isHidden())
        self.assertFalse(control.awdl_revoke_button.view.isHidden())
        self.assertFalse(control.window.isVisible())

    def test_tray_menu_shows_awdl_status_and_toggles_when_available(self):
        AppKit.NSApplication.sharedApplication()
        app = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
        with mock.patch.object(rumps.rumps, "application_support", return_value=""):
            rumps.App.__init__(app, "Beamer", quit_button=None)
        settings = {
            "peers": [],
            "audio_follow": audio_product.normalise({"enabled": False}),
            "crossing_desk": {"active": {"value": "desk"}, "profiles": {}},
        }
        awdl_stub = SimpleNamespace(available=True, status=awdl_mac.STATUS_ACTIVE)
        app.controller = SimpleNamespace(
            cfg=SimpleNamespace(hide_addresses=False, input_mode="both", disable_awdl_while_linked=True),
            owner=SimpleNamespace(on=None),
            redirecting=False,
            driver=None,
            crossing_paused=False,
            input_ready=True,
            _peers_up={},
            book=SimpleNamespace(peers=lambda: []),
            audio_service=AudioFixture(),
            awdl_controller=awdl_stub,
            _ready=lambda _ident: False,
            _may_send=lambda _ident: False,
            set_redirecting=mock.Mock(),
        )
        app.control_window = SimpleNamespace(
            inbound_ids=lambda: set(),
            _opening_page=mock.Mock(return_value="overview"),
            show=mock.Mock(),
            showAbout_=mock.Mock(),
            _profile_event=mock.Mock(),
            _save_audio_follow=mock.Mock(),
        )
        app.settings_store = SimpleNamespace(current=lambda: settings, lock=RLock())
        app.logger = mock.Mock()
        app.update_notice = None
        for name in (
            "open_log_folder", "reload_config", "quit_app", "refresh_status", "toggle_pause",
            "toggle_awdl", "toggle_send_to_windows", "toggle_windows_drives", "open_update",
        ):
            setattr(app, name, mock.Mock(name=name))
        menu = app.menu._menu
        tray = app.tray_menu = TrayMenu.alloc().initWithOwner_menu_(app, menu)
        self.addCleanup(tray.stop)

        menu.delegate().menuNeedsUpdate_(menu)
        titles = [None if item.isSeparatorItem() else str(item.title()) for item in menu.itemArray()]
        expected_title = f"Turn off AWDL while linked · {awdl_mac.status_text(awdl_mac.STATUS_ACTIVE)}"
        self.assertIn(expected_title, titles)
        idx = titles.index(expected_title)
        self.assertEqual(menu.itemAtIndex_(idx).state(), AppKit.NSControlStateValueOn)
        menu.performActionForItemAtIndex_(idx)
        app.toggle_awdl.assert_called_once_with(None)

    def test_local_control_toggle_status_and_ipc_gating(self):
        control = self.control
        store = _real_store(control)
        control._select_page("computers")
        settle(control.window)

        self.assertTrue(control.local_control_switch.view.isDescendantOf_(control.page_bodies["computers"]))
        self.assertTrue(control.local_control_switch.value)

        backend = SimpleNamespace(home=mock.Mock(return_value=True), capture_window=lambda: b"png")
        control.research_control = backend

        with mock.patch.object(
            kvm_bridge_app.shell_send_mac, "on_main_thread", side_effect=lambda cb, _sched: cb()
        ):
            # Enabled: both v1 and shorthand commands work
            self.assertEqual(control.shell_request({"command": "home"}), {"ok": True})
            backend.home.assert_called_once_with()

            # Turn off local control via UI callback
            control._set_local_control_enabled(False)
            self.assertFalse(SettingsStore(store.path).load().local_control_enabled)
            self.assertFalse(control.local_control_switch.value)

            # Disabled: commands are refused cleanly
            refused = control.shell_request({"version": 1, "op": "control", "command": "home"})
            self.assertFalse(refused["ok"])
            self.assertEqual(backend.home.call_count, 1)

            refused_short = control.shell_request({"command": "home"})
            self.assertFalse(refused_short["ok"])
            self.assertEqual(backend.home.call_count, 1)

    def test_clipboard_file_paste_toggle_and_limit_persist(self):
        control = self.control
        store = _real_store(control)
        control._select_page("transfers")
        settle(control.window)

        self.assertTrue(
            control.clipboard_file_paste_switch.view.isDescendantOf_(control.page_bodies["transfers"])
        )
        self.assertTrue(
            control.clipboard_file_paste_limit.isDescendantOf_(control.page_bodies["transfers"])
        )
        self.assertFalse(control.clipboard_file_paste_switch.value)
        self.assertEqual(str(control.clipboard_file_paste_limit.stringValue()), "50")

        control._clipboard_file_paste_changed(True)
        self.assertTrue(SettingsStore(store.path).current()["clipboard_file_paste"])
        self.assertTrue(control.clipboard_file_paste_switch.value)

        control.clipboard_file_paste_limit.setStringValue_("125")
        control.clipboardFilePasteLimitChanged_(control.clipboard_file_paste_limit)
        self.assertEqual(control.receive_feedback.text, "")
        self.assertEqual(SettingsStore(store.path).current()["clipboard_file_paste_max_mb"], 125)
        self.assertEqual(str(control.clipboard_file_paste_limit.stringValue()), "125")

        # Non-integer limit shows validation feedback without overwriting persisted value
        control.clipboard_file_paste_limit.setStringValue_("abc")
        control.clipboardFilePasteLimitChanged_(control.clipboard_file_paste_limit)
        self.assertTrue(control.receive_feedback.text)
        self.assertEqual(SettingsStore(store.path).current()["clipboard_file_paste_max_mb"], 125)
        self.assertFalse(control.window.isVisible())


if __name__ == "__main__":
    unittest.main()
