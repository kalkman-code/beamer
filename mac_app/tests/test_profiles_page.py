"""Crossing profiles in the native page, built offscreen with synthetic desks.

Run this module in its own process on macOS. It imports AppKit but starts no
links, event taps or input capture, and never orders a window onto the screen.
"""

import copy
import json
import unittest
from unittest import mock

from test_crossing_page_machines import BEE, SEA, Page, kvm_bridge_app, press, token
from test_tray_native_menu import item, perform, titles
from core import crossing_state, profiles, protocol, settings_sync, ways
from core.tests.audio_page_fixture import AudioFixture
from grouped_settings import OptionRow

AppKit = kvm_bridge_app.AppKit


def click(button):
    view = getattr(button, "view", button)
    if hasattr(view, "_ledger_target"):
        press(view)
    else:
        view.performClick_(None)


def switch_profile(page, ident):
    index = next(index for index, (key, _label) in enumerate(page.profile_choices) if key == ident)
    button = page.profile_buttons[index]
    if button.view.isHiddenOrHasHiddenAncestor():
        menu, targets = page._more_profiles_menu()
        assert not page.profile_more.view.isHiddenOrHasHiddenAncestor()
        assert page.profile_more.view.isEnabled()
        menu.performActionForItemAtIndex_(index - page._visible_profiles)
    else:
        assert button.view.isEnabled()
        click(button)


class ProfilePage(Page):
    def desk(self, *, enabled=False, older=False):
        window = self.build([
            (BEE, token(100), "Bee", {"side": "right"}),
            (SEA, token(150), "Sea", {"side": "left"}),
        ])
        self.own = self.store.current()["machine_id"]
        settings = copy.deepcopy(self.store.current())
        settings["name"] = "Studio"
        settings["layout"] = {
            self.own: dict(x=0, y=0, w=160, h=100),
            BEE: dict(x=160, y=0, w=160, h=100),
            SEA: dict(x=-160, y=0, w=160, h=100),
        }
        for peer in settings["peers"]:
            peer["ways"] = dict(edge=True, thirds=list(ways.PARTS), edges=[],
                                corner=False, notch=False)
        settings["zones"] = [{"peer": BEE, "kind": "edge"}, {"peer": SEA, "kind": "edge"}]
        for key in ("crossing_own", "crossing_desk"):
            settings.pop(key, None)
        settings, _ = profiles.before_load(settings, now=1_700_000_000)
        settings, _ = profiles.after_load(settings, platform="mac", capable={BEE, SEA},
                                         now=1_700_000_001)
        if enabled:
            settings = crossing_state.set_same_ways(
                settings, True, platform="mac", capable={BEE, SEA}, now=1_700_000_002)["settings"]
        desk = settings["crossing_desk"]
        pid = desk["active"]["value"]
        for machine, target in ((BEE, self.own), (SEA, BEE)):
            row = profiles.canonical_row({target: {"ways": {
                "edge": True, "thirds": list(ways.PARTS), "edges": [],
                "corner": False, "notch": False,
            }, "notch_return": False}})
            desk["profiles"][pid]["rows"][machine] = dict(
                value=row, set_at=1_700_000_003, by=machine)
            desk["status"][machine] = dict(set_at=1_700_000_004, by=machine, value={
                "platform": "windows", "app": "1.5.5", "in_force": "desk",
                "profile": pid, "row": [1_700_000_003, machine], "waiting": [],
            })
        self.store.save_settings(settings)
        self.controller.cfg = self.store.load()
        self.controller.crossing_capable = mock.Mock(return_value={self.own, BEE, SEA})
        window.windows_input.server.caps_of.side_effect = lambda ident: (
            {"layout"} if older and ident == protocol.read_id(BEE)
            else {"layout", "profiles"})
        window._show_arrangement()
        return window

    def row_registers(self):
        desk = self.store.current()["crossing_desk"]
        return copy.deepcopy(desk["profiles"][desk["active"]["value"]]["rows"])

    def texts(self, view):
        result = []
        if hasattr(view, "stringValue"):
            result.append(view.stringValue())
        for child in view.subviews():
            result.extend(self.texts(child))
        return result

    def menu_tray(self):
        tray = mock.Mock()
        tray.controller = self.controller
        tray.settings_store = self.store
        tray.control_window = self.window
        tray.update_notice = None
        tray._drive_status.return_value = "Input on this Mac"
        menu = kvm_bridge_app.AppKit.NSMenu.alloc().init()
        adapter = kvm_bridge_app.TrayMenu.alloc().initWithOwner_menu_(tray, menu)
        self.addCleanup(adapter.stop)
        return adapter, menu

    def test_same_ways_off_keeps_local_ledger_and_global_profile(self):
        window = self.desk()
        self.assertFalse(window.ways_switch.value)
        self.assertEqual(window.overview_page.active_profile, profiles.DESK_ID)
        self.assertEqual(set(window.crossing_ledger.rows), {BEE, SEA})
        self.assertEqual(window.atlas_canvas.own_id, self.own)
        self.assertFalse(window.crossing_ledger.rows[BEE].cells["keys"].isHidden())
        before = copy.deepcopy(self.store.current())
        window._atlas_selected(BEE)
        self.assertEqual(window.viewed_machine, self.own)
        self.assertEqual(window.chosen_peer, BEE)
        self.assertEqual(self.store.current(), before)

    def test_global_profile_switch_reads_back_each_page_and_survives_reload(self):
        from mac_app.tests.design_offscreen import settle
        from mac_app.tests.test_overview_default import press_sidebar
        from settings_store import SettingsStore, config_to_raw
        from core.tests.phone_features import phone_features

        self.enterContext(phone_features())
        window = self.desk()
        service = AudioFixture()
        self.enterContext(mock.patch.object(window.audio_page, '_service', service))

        def save_preferences(on):
            settings = copy.deepcopy(self.store.current())
            settings.update(clipboard_send_enabled=on, hide_addresses=on)
            settings['crossing'].update(glow=on, block_while_dragging=on)
            settings['phone_zone']['enabled'] = on
            settings['audio_follow'] = dict(hear_controlled=on)
            self.store.save_settings(settings)

        def load(store):
            config = store.load()
            self.controller.update_config(config)
            window._load(config_to_raw(config))
            settle(window.window)

        def select(ident):
            press_sidebar(window, 'overview')
            settle(window.window)
            switch_profile(window.overview_page, ident)
            settle(window.window)
            self.assertEqual(profiles.active_id(self.store.current()), ident)

        def check_pages(name, on):
            controls = {
                'crossing': window.dragging_box,
                'design': window.glow_box,
                'mobile': window.mobile_workbench.phone_zone_enabled,
                'transfers': window.clipboard_send,
                'audio': window.audio_page.automatic.toggle,
                'computers': window.hide_switch,
            }
            for key, control in controls.items():
                with self.subTest(profile=name, page=key):
                    press_sidebar(window, key)
                    settle(window.window)
                    indicator = window.profile_indicators[key]
                    self.assertFalse(indicator.view.isHiddenOrHasHiddenAncestor())
                    self.assertTrue(AppKit.NSContainsRect(indicator.view.visibleRect(), indicator.view.bounds()))
                    self.assertIn(name, indicator.text)
                    self.assertEqual(control.value, on)

        save_preferences(False)
        load(self.store)
        original_id = profiles.active_id(self.store.current())
        self.assertTrue(window._profile_event(crossing_state.new_profile, 'Studio')['accepted'])
        studio_id = next(entry['id'] for entry in profiles.profile_list(self.store.current())
                         if entry['name'] == 'Studio')
        select(studio_id)
        save_preferences(True)
        select(original_id)
        check_pages('Desk', False)
        select(studio_id)
        check_pages('Studio', True)
        reopened = SettingsStore(self.store.path)
        self.assertEqual(profiles.active_id(reopened.current()), studio_id)
        load(reopened)
        check_pages('Studio', True)
        select(original_id)
        check_pages('Desk', False)

    def test_unknown_waiting_peer_is_named_and_can_be_removed_from_the_profile(self):
        window = self.desk(enabled=True)
        settings = copy.deepcopy(self.store.current())
        unknown = protocol.id_text(bytes([7]) * 16)
        profile_id = settings["crossing_desk"]["active"]["value"]
        row = settings["crossing_desk"]["profiles"][profile_id]["rows"][self.own]["value"]
        row[unknown] = copy.deepcopy(row[BEE])
        settings, _ = profiles.reconcile(settings, platform="mac", now=1_700_000_100)
        register = settings["crossing_desk"]["profiles"][profile_id]["rows"][self.own]
        settings["crossing_desk"]["status"][self.own]["value"].update(
            in_force="desk", profile=profile_id,
            row=[register["set_at"], register["by"]], waiting=[unknown])
        self.store.save_settings(settings)
        self.controller.cfg = self.store.load()
        window._show_arrangement()

        self.assertEqual(window.profile_status.text, "Saved routes refer to an unpaired computer.")
        self.assertFalse(window.profile_remove_unknown.view.isHidden())
        click(window.profile_remove_unknown)

        saved = self.store.current()
        self.assertNotIn(unknown, saved["crossing_desk"]["profiles"][profile_id]["rows"][self.own]["value"])
        self.assertTrue(window.profile_remove_unknown.view.isHidden())

    def test_switch_enables_shared_profile_and_desk_words_without_moving_tiles(self):
        window = self.desk()
        tiles = copy.deepcopy(window.atlas_canvas.tiles)
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            window.ways_switch._toggle()
        self.assertIs(event.call_args.args[0], crossing_state.set_same_ways)
        self.assertTrue(profiles.same_ways_on(self.store.current()))
        self.assertEqual(window.overview_page.active_profile, profiles.DESK_ID)
        self.assertEqual(window.atlas_canvas.tiles, tiles)
        for machine in (self.own, BEE, SEA):
            self.assertEqual(window.atlas_canvas.tile_words[machine], "Desk")

    def test_picking_another_machine_uses_its_row_and_hides_local_controls(self):
        window = self.desk(enabled=True)
        before = copy.deepcopy(self.store.current())
        with mock.patch.object(profiles, "view_settings", wraps=profiles.view_settings) as view:
            window._atlas_selected(BEE)
        self.assertTrue(any(call.args[1] == BEE for call in view.call_args_list))
        self.assertEqual(window.viewed_machine, BEE)
        self.assertEqual(window.atlas_canvas.own_id, BEE)
        self.assertEqual(set(window.crossing_ledger.rows), {self.own, SEA})
        self.assertEqual(window.ledger_heading.text, "Bee's edges")
        self.assertIn("Editing Bee's ways", window.edit_notice.text)
        self.assertIn("Jump keys and permissions are set on Bee", window.remote_permissions_note.text)
        self.assertEqual(window.remote_changes_note.text, "Changes go to Bee at once.")
        for row in window.crossing_ledger.rows.values():
            self.assertTrue(row.cells["keys"].isHidden())
            self.assertTrue(row.rename.isHidden())
            self.assertTrue(row.leave.isHidden())
        for module in (window.pointer_module, window.resistance_module, window.shortcut_module):
            self.assertTrue(module.view.isHidden())
        self.assertEqual(self.store.current(), before)

    def test_same_ways_shelves_left_out_machine_in_picker_and_remote_layout(self):
        window = self.desk()
        own = self.own
        viewed, shelved = BEE, SEA
        settings = self.store.current()
        next(peer for peer in settings["peers"] if peer["id"] == shelved).update(
            left_out=True)
        settings["layout"][shelved] = copy.deepcopy(settings["layout"][viewed])
        self.store.save_settings(settings)
        window.controller.cfg = self.store.load()
        window.ways_switch._toggle()
        self.assertTrue(profiles.same_ways_on(self.store.current()))

        window._atlas_selected(shelved)
        self.assertEqual(window.viewed_machine, own)
        window._atlas_selected(viewed)
        viewed_settings = window._view_settings()
        self.assertEqual(viewed_settings["machine_id"], viewed)
        states = ways.compile_layout(viewed_settings, viewed_settings["layout"], platform="pc")["tiles"]
        self.assertEqual(states[shelved]["state"], "dormant")
        self.assertNotEqual(states.get(own, {}).get("state"), "overlap")
        self.assertNotEqual(states.get(viewed, {}).get("state"), "overlap")
        self.assertNotIn(shelved, window.atlas_canvas.tiles)

    def test_remote_ledger_edit_calls_edit_other_and_changes_only_that_desk_row(self):
        window = self.desk(enabled=True)
        window._atlas_selected(BEE)
        before = self.row_registers()
        own_row = copy.deepcopy(self.store.current()["crossing_own"])
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            press(window.crossing_ledger.rows[self.own].contact())
        self.assertIs(event.call_args.args[0], crossing_state.edit_other)
        self.assertEqual(event.call_args.args[1:3], (BEE, self.own))
        after = self.row_registers()
        self.assertNotEqual(before[BEE], after[BEE])
        self.assertEqual(before[self.own], after[self.own])
        self.assertEqual(before[SEA], after[SEA])
        self.assertEqual(self.store.current()["crossing_own"]["row"], own_row["row"])
        self.assertFalse(after[BEE]["value"][self.own]["ways"]["edge"])

    def test_back_button_restores_own_machine_and_local_controls(self):
        window = self.desk(enabled=True)
        window._atlas_selected(BEE)
        click(window.back_ways_button)
        self.assertEqual(window.viewed_machine, self.own)
        self.assertEqual(window.atlas_canvas.own_id, self.own)
        self.assertFalse(window.crossing_ledger.rows[BEE].cells["keys"].isHidden())
        for module in (window.pointer_module, window.resistance_module, window.shortcut_module):
            self.assertFalse(module.view.isHidden())

    def test_switch_off_from_remote_view_restores_todays_local_ledger(self):
        window = self.desk(enabled=True)
        window._atlas_selected(BEE)
        window.ways_switch._toggle()
        self.assertFalse(profiles.same_ways_on(self.store.current()))
        self.assertEqual(window.viewed_machine, self.own)
        self.assertEqual(window.overview_page.active_profile, profiles.DESK_ID)
        self.assertEqual(set(window.crossing_ledger.rows), {BEE, SEA})
        self.assertFalse(window.crossing_ledger.rows[BEE].cells["keys"].isHidden())

    def test_map_return_and_space_pick_a_machine_without_changing_its_layout(self):
        window = self.desk(enabled=True)
        tiles = copy.deepcopy(window.atlas_canvas.tiles)
        for code, machine in ((36, BEE), (49, SEA)):
            with self.subTest(key=code):
                window.atlas_canvas.selected = machine
                event = mock.Mock()
                event.keyCode.return_value = code
                window.atlas_canvas.keyDown_(event)
                self.assertEqual(window.viewed_machine, machine)
                self.assertEqual(window.atlas_canvas.tiles, tiles)

    def test_picker_tab_does_not_change_the_viewed_machine_or_settings(self):
        window = self.desk(enabled=True)
        before = copy.deepcopy(self.store.current())
        event = mock.Mock()
        event.keyCode.return_value = 48
        event.modifierFlags.return_value = 0
        window.atlas_canvas.keyDown_(event)
        self.assertEqual(window.viewed_machine, self.own)
        self.assertEqual(self.store.current(), before)

    def test_remote_header_order_and_inline_back_link(self):
        window = self.desk(enabled=True)
        window._atlas_selected(BEE)
        self.assertEqual(window.edit_notice.text, "Editing Bee's ways ·")
        self.assertEqual(window.back_ways_button.title(), "Back to This Mac")
        self.assertEqual(list(window.edit_header.arrangedSubviews()),
                         [window.edit_notice.view, window.back_ways_button])
        section = window.crossing_page.sections["ways"]
        body = list(section.body.arrangedSubviews())
        ordered = [window.edit_header, window.remote_changes_note.view,
                   window.remote_permissions_note.view, window.profile_status_row]
        rows = []
        for view in ordered:
            matches = [row for row in section.rows
                       if isinstance(row, OptionRow) and row.content_only is view]
            self.assertEqual(len(matches), 1)
            self.assertIn(matches[0].view, body)
            self.assertTrue(view.isDescendantOf_(matches[0].view))
            self.assertIs(matches[0].view.window(), window.window)
            rows.append(matches[0].view)
        self.assertEqual([body.index(view) for view in rows],
                         sorted(body.index(view) for view in rows))

    def test_home_shortcut_opens_crossing_and_focuses_its_module_switch(self):
        window = self.desk(enabled=True)
        window._atlas_selected(BEE)
        self.assertEqual(window.home_shortcut_button.title(), "Share shortcuts")
        with mock.patch.object(window.window, "makeFirstResponder_") as focus:
            click(window.home_shortcut_button)
        self.assertEqual(window.page, "crossing")
        self.assertFalse(window.shortcut_module.view.isHiddenOrHasHiddenAncestor())
        focus.assert_called_with(window.same_checks["shortcut"].view)

    def test_home_shortcut_formats_only_the_key_in_mono_in_translated_order(self):
        window = self.desk(enabled=True)
        key = kvm_bridge_app.widgets.key_title(self.controller.cfg.trigger_key)
        self.assertFalse(window.home_shortcut_note.text.rstrip().endswith("·"))
        self.assertEqual(window.home_shortcut_note.text, f"Shortcut: double-tap {key}")
        translate = kvm_bridge_app.tr
        def key_first(message):
            if message == "Shortcut: {style} {key}":
                return "{key} : {style}"
            return translate(message)
        with mock.patch.object(kvm_bridge_app, "tr", side_effect=key_first), \
                mock.patch.object(kvm_bridge_app.widgets, "attributed",
                                  wraps=kvm_bridge_app.widgets.attributed) as attributed:
            window._show_profiles()
        mono = [call for call in attributed.call_args_list if call.kwargs.get("mono")]
        self.assertEqual(len(mono), 1)
        self.assertEqual(mono[0].args[0], key)
        self.assertTrue(window.home_shortcut_note.text.startswith(key + " : "))
        self.assertFalse(window.home_shortcut_note.text.rstrip().endswith("·"))
        self.assertEqual(window.home_shortcut_note.view.attributedStringValue().string(),
                         window.home_shortcut_note.text)

    def test_profiles_actions_are_visible_and_protect_active_and_last_profile(self):
        window = self.desk()
        window._select_page("overview")
        overview = window.overview_page
        self.assertFalse(overview.profile_manage.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(overview.profile_manage.view.isEnabled())
        self.assertFalse(item(overview._profile_menu(), "Delete…").isEnabled())
        with mock.patch.object(window, "_profile_name") as prompt:
            perform(overview._profile_menu(), "New profile…")
            prompt.assert_called_once_with()
        with mock.patch.object(window, "_profile_name") as prompt:
            perform(overview._profile_menu(), "Rename “Desk”…")
            prompt.assert_called_once_with(profiles.DESK_ID)
        window._profile_event(crossing_state.new_profile, "Sofa")
        delete = item(overview._profile_menu(), "Delete…")
        self.assertTrue(delete.isEnabled())
        self.assertEqual(titles(delete.submenu()), ["Sofa"])
        menu = mock.Mock()
        with mock.patch.object(overview, "_profile_menu", return_value=menu):
            overview._show_profile_menu()
        self.assertIs(menu.popUpMenuPositioningItem_atLocation_inView_.call_args.args[2],
                      overview.profile_manage.view)
        window.ways_switch._toggle()
        self.assertTrue(overview.profile_manage.view.isEnabled())

    def test_off_intro_and_on_hint_use_their_own_instructions(self):
        window = self.desk()
        self.assertTrue(window.crossing_intro.text.startswith("This Mac keeps its own crossing ways"))
        self.assertIn("Use Arrange screens", window.crossing_intro.text)
        self.assertIn("Crossing ways", window.crossing_intro.text)
        self.assertEqual(window.ways_off_note.text,
                         "Use Crossing ways to set each computer’s ways. Turning on shared desk profiles keeps each computer’s own ways.")
        window.ways_switch._toggle()
        self.assertIn("Click a computer on the map", window.crossing_intro.text)
        self.assertIn("ledger", window.crossing_intro.text)
        self.assertTrue(window.crossing_page.arranging)
        self.assertFalse(window.atlas_canvas_hint.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(window.atlas_canvas_hint.text,
                         "Drag to arrange. Click an edge to change it. More tips")

    def test_empty_archive_hides_toggle_and_own_band_fills_profile_panel(self):
        window = self.desk(enabled=True)
        settings = copy.deepcopy(self.store.current())
        settings["crossing_own"]["saved"] = []
        self.store.save_settings(settings)
        window._show_profiles()
        self.assertTrue(window.saved_toggle.isHidden())
        window._select_page("crossing")
        window.crossing_page.show_extras(True)
        window.window.contentView().layoutSubtreeIfNeeded()
        self.assertGreater(window.own_ways_module.view.frame().size.width, 0)
        self.assertAlmostEqual(window.own_ways_module.view.frame().size.width,
                               window.crossing_profile_module.view.frame().size.width, delta=1)

    def test_open_archive_fills_own_band_and_actions_align_at_the_right(self):
        window = self.desk(enabled=True)
        settings = copy.deepcopy(self.store.current())
        profiles.archive(settings, settings["crossing_own"]["row"], "edited", 1_700_000_010)
        self.store.save_settings(settings)
        window.refresh()
        window._show_profiles()
        click(window.saved_toggle)
        window._select_page("crossing")
        window.crossing_page.show_extras(True)
        window.window.contentView().layoutSubtreeIfNeeded()
        for pair in window._earlier_pairs:
            pair.update_orientation(700)
        window.window.contentView().layoutSubtreeIfNeeded()
        ledger_width = window.crossing_profile_module.view.frame().size.width
        self.assertGreater(ledger_width, 0)
        self.assertAlmostEqual(window.own_ways_module.view.frame().size.width, ledger_width, delta=1)
        for pair in window._earlier_pairs:
            frame = pair.second.frame()
            self.assertAlmostEqual(frame.origin.x + frame.size.width, pair.view.bounds().size.width, delta=1)
        for restore, delete in window.earlier_buttons.values():
            self.assertFalse(restore.isBordered())
            self.assertFalse(delete.isBordered())

    def test_same_ways_switch_hugs_its_label(self):
        window = self.desk(enabled=True)
        window._profile_event(crossing_state.new_profile, "Sofa")
        window._select_page("crossing")
        window.crossing_page.show_extras(True)
        window.window.contentView().layoutSubtreeIfNeeded()
        switch = window.ways_switch
        words, track = switch.words.view.frame(), switch.track.frame()
        # Label and toggle sit together (the Switch's own spacing), not split across the header.
        self.assertLessEqual(track.origin.x - words.origin.x - words.size.width, 16)

    def test_three_short_profiles_use_chips_with_natural_width_actions(self):
        from mac_app.tests.design_offscreen import settle

        window = self.desk(enabled=True)
        window._profile_event(crossing_state.new_profile, "k")
        window._profile_event(crossing_state.new_profile, "jj")
        overview = window.overview_page
        chips = overview.profile_chips
        for width in (900, 1300, 1728, 900):
            window.window.setFrame_display_(((100000, 100000), (width, 640)), False)
            window._select_page("overview")
            settle(window.window)
            with self.subTest(width=width):
                self.assertFalse(chips.isHiddenOrHasHiddenAncestor())
                self.assertEqual([button.view.accessibilityLabel() for button in overview.profile_buttons
                                  if not button.view.isHidden()], ["Desk", "k", "jj"])
                self.assertTrue(overview.profile_more.view.isHidden())
                frame = chips.frame()
                self.assertGreater(frame.size.width, 0)
                self.assertLessEqual(frame.origin.x + frame.size.width,
                                     chips.superview().bounds().size.width + 1)
                button = overview.profile_manage
                self.assertLessEqual(button.view.bounds().size.height, 31)
                self.assertGreaterEqual(button.view.bounds().size.width, button.width.constant() - 1)

    def test_many_long_profiles_use_overflow_without_horizontal_scrolling(self):
        from mac_app.tests.design_offscreen import settle

        window = self.desk(enabled=True)
        for number in range(7):
            window._profile_event(crossing_state.new_profile, f"Long desk profile number {number}")
        window._select_page("overview")
        page = window.overview_page
        for width in (640, 1300):
            with self.subTest(width=width):
                window.window.setFrame_display_(((100000, 100000), (width, 640)), False)
                settle(window.window)
                self.assertFalse(page.profile_more.view.isHidden())
                self.assertEqual(len(page.profile_choices), 8)
                self.assertEqual(page.active_profile, self.store.current()["crossing_desk"]["active"]["value"])
                self.assertLessEqual(page.rows['profile'].bounds().size.height, 34)
                menu, targets = page._more_profiles_menu()
                inline = [button.view.accessibilityLabel() for button in page.profile_buttons
                          if not button.view.isHidden()]
                self.assertEqual(inline + titles(menu), [label for _key, label in page.profile_choices])
                before = {pid: copy.deepcopy(profile["rows"]) for pid, profile in
                          self.store.current()["crossing_desk"]["profiles"].items()}
                target = next(key for key, _label in reversed(page.profile_choices[page._visible_profiles:])
                              if key != page.active_profile)
                switch_profile(page, target)
                settle(window.window)
                self.assertEqual(page.active_profile, target)
                self.assertEqual(self.store.current()["crossing_desk"]["active"]["value"], target)
                self.assertEqual({pid: profile["rows"] for pid, profile in
                                  self.store.current()["crossing_desk"]["profiles"].items()}, before)
                self.assertFalse(window.pages["crossing"].hasHorizontalScroller())

    def test_keep_own_controls_are_removed_and_earlier_ways_remain_available(self):
        window = self.desk(enabled=True)
        self.assertFalse(window.saved_toggle.isHidden())
        self.assertFalse(hasattr(window, "own_ways_button"))

    def test_earlier_ways_restore_preserves_saved_choices_and_delete_removes_one(self):
        window = self.desk(enabled=True)
        settings = copy.deepcopy(self.store.current())
        earlier = copy.deepcopy(settings["crossing_own"]["row"])
        earlier[BEE]["ways"]["edge"] = not earlier[BEE]["ways"]["edge"]
        profiles.archive(settings, earlier, "older_version", 1_700_000_010)
        saved_id = profiles.saved_list(settings)[0]["id"]
        self.store.save_settings(settings)
        window._show_profiles()
        click(window.saved_toggle)
        self.assertFalse(window.earlier_host.isHidden())
        self.assertEqual(window.saved_toggle.title(), "Earlier crossing routes ▴")
        self.assertIn("From an older Beamer", " ".join(self.texts(window.earlier_host)))
        restore, _delete = window.earlier_buttons[saved_id]
        click(restore)
        self.assertFalse(self.store.current()["crossing_own"]["use_own"])
        self.assertEqual(profiles.in_force(self.store.current()), (profiles.canonical_row(earlier), True))
        self.assertIn(saved_id, [item["id"] for item in profiles.saved_list(self.store.current())])
        _restore, delete = window.earlier_buttons[saved_id]
        click(delete)
        self.assertNotIn(saved_id, [item["id"] for item in profiles.saved_list(self.store.current())])

    def test_way_home_switch_calls_set_shake_for_the_current_profile(self):
        window = self.desk(enabled=True)
        self.assertTrue(window.shake_switch.value)
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            window.shake_switch._toggle()
        self.assertIs(event.call_args.args[0], crossing_state.set_shake)
        self.assertFalse(profiles.shake_on(self.store.current()))
        self.assertFalse(window.shake_switch.value)

    def test_way_home_sensitivity_calls_the_profile_event_and_shows_its_value(self):
        window = self.desk(enabled=True)
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            window.shake_sensitivity.value = 150
            window.shake_sensitivity._changed(window.shake_sensitivity.popup)
        self.assertIs(event.call_args.args[0], crossing_state.set_shake_sensitivity)
        self.assertEqual(profiles.shake_sensitivity(self.store.current()), 150)
        self.assertEqual(window.shake_sensitivity.popup.titleOfSelectedItem(), "High")

    def test_home_gestures_refresh_values_without_rebuilding_unchanged_map(self):
        window = self.desk(enabled=True)
        before = copy.deepcopy(self.store.current())
        chosen = window.chosen_peer
        with mock.patch.object(window, "_show_arrangement", wraps=window._show_arrangement) as redraw, \
             mock.patch.object(window, "_load_ways", wraps=window._load_ways) as machines, \
             mock.patch.object(window, "_show_profiles", wraps=window._show_profiles) as controls:
            window._profile_event(crossing_state.set_shake, False)
            self.assertFalse(window.shake_switch.value)
            self.assertFalse(window.shake_sensitivity.popup.isEnabled())
            window._profile_event(crossing_state.set_shake_sensitivity, 150)
            self.assertFalse(window.shake_sensitivity.popup.isEnabled())
            window._profile_event(crossing_state.set_shake, True)
        redraw.assert_not_called()
        machines.assert_not_called()
        self.assertEqual(controls.call_count, 3)
        self.assertTrue(window.shake_switch.value)
        self.assertTrue(window.shake_sensitivity.popup.isEnabled())
        self.assertEqual(window.shake_sensitivity.value, 150)
        self.assertEqual(window.shake_sensitivity.popup.titleOfSelectedItem(), "High")
        self.assertTrue(profiles.shake_on(self.store.current()))
        self.assertEqual(window.chosen_peer, chosen)
        for key in ("peers", "layout", "zones"):
            self.assertEqual(self.store.current().get(key), before.get(key))

    def test_way_home_preserves_a_saved_slider_value(self):
        window = self.desk(enabled=True)
        window._profile_event(crossing_state.set_shake_sensitivity, 111)
        self.assertEqual(window.shake_sensitivity.value, 100)
        self.assertEqual(profiles.shake_sensitivity(self.store.current()), 111)

    def test_no_way_back_warning_names_every_machine_without_an_edge_home(self):
        window = self.desk(enabled=True)
        settings = copy.deepcopy(self.store.current())
        desk = settings["crossing_desk"]
        pid = desk["active"]["value"]
        for machine in (BEE, SEA):
            desk["profiles"][pid]["rows"][machine]["value"] = {}
        self.store.save_settings(settings)
        missing = profiles.no_way_back(self.store.current(), self.own)
        self.assertTrue(missing, "the synthetic desk must exercise a missing way back")
        window._show_profiles()
        for name in missing:
            self.assertIn(f"{name} has no way back to This Mac except the shortcut and a shake.",
                          window.home_warning.text)

    def test_older_machine_is_labelled_read_only_and_ledger_cannot_write(self):
        window = self.desk(enabled=True, older=True)
        self.assertEqual(window.atlas_canvas.tile_words[BEE], "Older")
        window._atlas_selected(BEE)
        self.assertIn("Read only", window.profile_status.text)
        before = copy.deepcopy(self.store.current())
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            window._write_ways(self.own, edge=False)
        event.assert_not_called()
        self.assertEqual(self.store.current(), before)
        for row in window.crossing_ledger.rows.values():
            self.assertTrue(all(not chip.enabled for chip in row.chips.values()))
            self.assertTrue(all(not button.enabled for button in row.corner_buttons.values()))

    def test_offline_capable_machine_keeps_editable_ways_for_its_next_connection(self):
        window = self.desk(enabled=True)
        window.windows_input.server.links.return_value = [protocol.read_id(SEA)]
        window._show_arrangement()
        self.assertEqual(window.atlas_canvas.tile_words[BEE], "Offline")
        window._atlas_selected(BEE)
        self.assertIn("Offline. It takes these when it next connects", window.profile_status.text)
        before = self.row_registers()[BEE]
        window._write_ways(self.own, edge=False)
        self.assertNotEqual(self.row_registers()[BEE], before)

    def test_disconnected_older_machine_remains_read_only(self):
        window = self.desk(enabled=True, older=True)
        window.windows_input.server.links.return_value = [protocol.read_id(SEA)]
        window._show_arrangement()
        window._atlas_selected(BEE)
        self.assertEqual(window.atlas_canvas.tile_words[BEE], "Older")
        self.assertIn("Read only", window.profile_status.text)
        before = copy.deepcopy(self.store.current())
        window._write_ways(self.own, edge=False)
        self.assertEqual(self.store.current(), before)

    def test_profile_switch_and_removal_preserves_the_active_profile(self):
        window = self.desk(enabled=True)
        window._profile_event(crossing_state.new_profile, "Sofa")
        sofa = next(item["id"] for item in profiles.profile_list(self.store.current()) if item["name"] == "Sofa")
        window._select_page("overview")
        overview = window.overview_page
        def delete_choices():
            return titles(item(overview._profile_menu(), "Delete…").submenu())

        self.assertEqual(delete_choices(), ["Sofa"])
        switch_profile(overview, sofa)
        self.assertEqual(self.store.current()["crossing_desk"]["active"]["value"], sofa)
        self.assertEqual(delete_choices(), ["Desk"])
        window._profile_event(crossing_state.remove_profile, sofa)
        self.assertIn(sofa, dict(overview.profile_choices))
        switch_profile(overview, profiles.DESK_ID)
        window._profile_event(crossing_state.rename_profile, sofa, "Reading")
        self.assertEqual(next(item["name"] for item in profiles.profile_list(self.store.current())
                              if item["id"] == sofa), "Reading")
        window._profile_event(crossing_state.remove_profile, sofa)
        self.assertNotIn(sofa, dict(overview.profile_choices))
        self.assertEqual([item["id"] for item in profiles.profile_list(self.store.current())], [profiles.DESK_ID])

    def test_older_version_load_notice_is_shown_and_consumed_once(self):
        window = self.desk(enabled=True)
        raw = json.loads(self.store.path.read_text())
        peer = next(entry for entry in raw["peers"] if entry["id"] == BEE)
        peer["ways"]["edge"] = not peer["ways"]["edge"]
        self.store.path.write_text(json.dumps(raw))
        self.store.load_settings()
        self.assertIn("older_version", self.store.profile_load_notes)
        window._ways_module()
        self.assertEqual(window.older_ways_notice.text,
                         "This computer kept its crossing settings from an older Beamer.")
        self.assertFalse(window.older_ways_notice.view.isHidden())
        self.assertFalse(self.store.take_profile_load_note("older_version"))
        self.store.load_settings()
        self.assertFalse(self.store.take_profile_load_note("older_version"))

    def test_menu_profile_checks_active_and_click_switches_the_profile(self):
        window = self.desk(enabled=True)
        window._profile_event(crossing_state.new_profile, "Sofa")
        sofa = next(item["id"] for item in profiles.profile_list(self.store.current()) if item["name"] == "Sofa")
        tray, menu = self.menu_tray()
        tray.menuNeedsUpdate_(menu)
        children = item(menu, "Active profile: Desk").submenu()
        self.assertEqual(titles(children), ["Desk", "Sofa"])
        self.assertEqual(item(children, "Desk").state(), 1)
        self.assertEqual(item(children, "Sofa").state(), 0)
        with mock.patch.object(self.controller, "crossing_event", wraps=self.controller.crossing_event) as event:
            perform(children, "Sofa")
        self.assertIs(event.call_args.args[0], crossing_state.switch_profile)
        self.assertEqual(event.call_args.args[1], sofa)
        self.assertEqual(self.store.current()["crossing_desk"]["active"]["value"], sofa)
        tray.menuNeedsUpdate_(menu)
        self.assertEqual(item(children, "Desk").state(), 0)
        self.assertEqual(item(children, "Sofa").state(), 1)
        self.assertEqual(titles(menu)[-1], "Quit Beamer")

    def test_menu_switches_when_two_profiles_exist_with_same_ways_off(self):
        window = self.desk(enabled=True)
        tray, menu = self.menu_tray()
        tray.menuNeedsUpdate_(menu)
        self.assertNotIn("Active profile: Desk", titles(menu))
        window._profile_event(crossing_state.new_profile, "Sofa")
        tray.menuNeedsUpdate_(menu)
        self.assertIn("Active profile: Desk", titles(menu))
        window.ways_switch._toggle()
        tray.menuNeedsUpdate_(menu)
        self.assertIn("Active profile: Desk", titles(menu))

    def test_desk_frame_dispatches_once_without_echoing_same_settings_or_layout(self):
        window = self.desk(enabled=True)
        frame = profiles.frames(profiles.desk_message(self.store.current()))[0]
        data = settings_sync.desk_message_data({"on": True, "set_at": 1_700_000_020,
                                               "by": BEE}, frame)
        outcome = {"changed": False, "settings": self.store.current()}
        with mock.patch.object(self.controller, "receive_desk", return_value=outcome) as receive, \
                mock.patch.object(window, "_send_same") as send, \
                mock.patch.object(window, "_receive_layout") as layout, \
                mock.patch.object(window, "refresh"):
            window.apply_same(data, BEE)
        receive.assert_called_once()
        self.assertEqual(receive.call_args.args, (data, BEE))
        self.assertTrue(receive.call_args.kwargs["linked"])
        send.assert_not_called()
        layout.assert_not_called()

    def test_desk_full_outcome_is_explained_in_the_existing_page_note(self):
        window = self.desk(enabled=True)
        outcome = {"changed": False, "accepted": False, "reason": "desk_full",
                   "settings": self.store.current()}
        with mock.patch.object(self.controller, "crossing_event", return_value=outcome):
            result = window._profile_event(crossing_state.new_profile, "Sofa")
        self.assertEqual(result["reason"], "desk_full")
        expected = "The desk is full. Remove an unused profile before adding more ways."
        self.assertEqual(window.message_label.text, expected)
        window._select_page("overview")
        with mock.patch.object(self.controller, "crossing_event", return_value=outcome):
            window._profile_event(crossing_state.new_profile, "Sofa")
        self.assertEqual(window.overview_page.profile_note.text, expected)


if __name__ == "__main__":
    unittest.main()
