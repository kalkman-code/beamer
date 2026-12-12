"""Profiles page behaviour; run offscreen, one module per process."""

import copy
import unittest
import sys
from unittest.mock import patch

import test_crossing_page_parity as fixture
from core import crossing_state, profiles, protocol, ways
import app_config
from PySide6.QtWidgets import QComboBox, QLabel, QMenu, QTabBar
from PySide6.QtCore import Qt, QCoreApplication, QEvent, QPoint
from PySide6.QtTest import QTest


class ProfilesPageTests(unittest.TestCase):
    setUp = fixture.CrossingPageParityTests.setUp
    tearDown = fixture.CrossingPageParityTests.tearDown
    _open_window = fixture.CrossingPageParityTests._open_window
    _close_window = fixture.CrossingPageParityTests._close_window
    _stop_patches = fixture.CrossingPageParityTests._stop_patches

    def test_profile_popup_menus_are_released_after_dismissal(self):
        page = self.overview()
        button = page.profile_manage
        before = len(button.findChildren(QMenu))
        for _ in range(3):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            menu, = [menu for menu in button.findChildren(QMenu) if menu.isVisible()]
            QTest.keyClick(menu, Qt.Key.Key_Escape)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertEqual(len(button.findChildren(QMenu)), before)

    def overview(self):
        window = self.window
        window._select_page("overview")
        fixture.settle(window)
        return window.overview_page

    def inspect(self, capability):
        self.window._select_feature_capability(capability)
        fixture.settle(self.window)
        ledger = self.window.crossing_page if capability in {
            "crossing-overview", "own-screens", "vm-display", "headless-screen", "desktop-actions",
            "crossing-ways", "crossing-profile", "return-home", "mouse-shortcuts", "drag-protection",
            "linux-guidance", "edge-resistance", "keyboard-shortcut",
            "home-shortcut", "desktop-shortcuts", "desktop-permissions",
        } else self.window.features_page
        if capability == 'crossing-profile':
            self.assertEqual(ledger._active_capability.key, 'crossing-overview')
            self.assertTrue(ledger.showing_extras)
            self.assertTrue(ledger.sections['profiles'][0].isAncestorOf(self.window.profile_controls))
            self.assertTrue(self.window.profile_controls.isVisibleTo(ledger))
        else:
            self.assertEqual(ledger._active_capability.key, capability)

    def enable(self):
        self.window._design_peer_caps = lambda: {
            entry["id"]: {"layout", "profiles"} for entry in self.peers}
        self.window._profile_event(crossing_state.set_same_ways, True)
        self.inspect("crossing-profile")

    def test_off_keeps_home_and_global_profile_available(self):
        self.inspect("crossing-profile")
        self.assertFalse(self.window.same_ways_switch.isChecked())
        self.assertTrue(self.window.shake_home_switch.isChecked())
        self.assertTrue(self.window.profile_off_note.isVisible())
        self.assertEqual(self.window.shake_sensitivity.currentData(), 100)
        page = self.overview()
        self.assertTrue(page.controls['profile'].isVisible())
        self.assertTrue(page.profile_manage.isEnabled())

    def test_way_home_sensitivity_is_saved_and_reflected(self):
        self.inspect("return-home")
        self.assertTrue(self.window.shake_sensitivity.isVisible())
        choice = self.window.shake_sensitivity
        choice.setCurrentIndex(choice.findData(150))
        choice.activated.emit(choice.currentIndex())
        settings = app_config.load_settings(self.path)
        self.assertEqual(profiles.shake_sensitivity(settings), 150)
        self.assertEqual(self.window.shake_sensitivity.currentData(), 150)
        self.assertEqual(choice.currentText(), "High")
        self.window._profile_event(crossing_state.set_shake_sensitivity, 111)
        self.assertEqual(choice.currentText(), "Normal")
        self.assertEqual(profiles.shake_sensitivity(app_config.load_settings(self.path)), 111)


    def test_profile_switch_keeps_the_same_crossing_row(self):
        self.enable()
        window = self.window
        self.inspect("crossing-overview")
        self.assertTrue(window.same_checks["ways"].isChecked())
        settings = app_config.load_settings(self.path)
        before = profiles.view_row(settings, settings["machine_id"])
        window._profile_event(crossing_state.new_profile, "Sofa")
        settings = app_config.load_settings(self.path)
        sofa = next(item["id"] for item in profiles.profile_list(settings) if item["name"] == "Sofa")
        window._profile_event(crossing_state.switch_profile, sofa)
        self.assertEqual(self.overview().controls['profile'].currentData(), sofa)
        self.assertEqual(app_config.load_settings(self.path)["crossing_desk"]["active"]["value"], sofa)
        self.assertEqual(profiles.view_row(app_config.load_settings(self.path), settings["machine_id"]), before)

    def test_remote_view_edits_that_row_and_hides_local_controls(self):
        self.enable()
        window = self.window
        machine, destination = (entry["id"] for entry in self.peers)
        window._edit_profile_machine(machine)
        fixture.settle(window)
        self.assertEqual(window.atlas_canvas.own_id, machine)
        self.assertEqual(window._crossing_view_settings()["machine_id"], machine)
        self.assertIn("MacBook Pro", window.profile_editing.text())
        self.inspect("drag-protection")
        self.assertFalse(window.pointer_module.isVisible())
        self.inspect("crossing-ways")
        self.assertTrue(window.profile_editing.isVisible())
        window._write_ways(peer=destination, edge=False, corners=["top_left"])
        settings = app_config.load_settings(self.path)
        self.assertFalse(profiles.view_row(settings, machine)[destination]["ways"]["edge"])
        self.assertTrue(window.profile_back.isVisible())
        window.profile_back.click()
        self.assertFalse(window._profile_remote())
        self.assertFalse(window.profile_back.isVisible())

    def test_unknown_waiting_peer_is_named_and_removed_from_the_profile(self):
        self.enable()
        window = self.window
        settings = app_config.load_settings(self.path)
        own = settings["machine_id"]
        unknown = protocol.id_text(bytes([7]) * 16)
        profile_id = settings["crossing_desk"]["active"]["value"]
        row = settings["crossing_desk"]["profiles"][profile_id]["rows"][own]["value"]
        row[unknown] = dict(row[next(iter(row))])
        settings, _ = profiles.reconcile(settings, platform="pc", now=1_700_000_100)
        register = settings["crossing_desk"]["profiles"][profile_id]["rows"][own]
        settings["crossing_desk"]["status"][own]["value"].update(
            in_force="desk", profile=profile_id,
            row=[register["set_at"], register["by"]], waiting=[unknown])
        self.assertEqual(profiles.waiting_for_active_row(settings, own), [unknown])
        app_config.write_settings(self.path, settings)
        self.assertEqual(window._profile_machine(), own)
        self.assertEqual(profiles.waiting_for_active_row(window._window_settings(force=True), own), [unknown])
        window._reflect_ways()

        self.assertIn("an unknown computer", window.profile_machine_status.text())
        self.assertFalse(window.profile_remove_unknown.isHidden())
        window.profile_remove_unknown.click()

        saved = app_config.load_settings(self.path)
        self.assertNotIn(unknown, saved["crossing_desk"]["profiles"][profile_id]["rows"][own]["value"])
        self.assertTrue(window.profile_remove_unknown.isHidden())

    def test_same_ways_shelves_left_out_machine_in_picker_and_remote_layout(self):
        own = app_config.load_settings(self.path)["machine_id"]
        viewed, shelved = (entry["id"] for entry in self.peers)
        settings = app_config.load_settings(self.path)
        next(peer for peer in settings["peers"] if peer["id"] == shelved).update(
            left_out=True)
        settings["layout"][shelved] = dict(settings["layout"][viewed])
        app_config.write_settings(self.path, settings)

        self.enable()
        self.window._edit_profile_machine(shelved)
        self.assertEqual(self.window._profile_machine(), own)
        self.window._edit_profile_machine(viewed)
        viewed_settings = self.window._crossing_view_settings()
        self.assertEqual(viewed_settings["machine_id"], viewed)
        states = ways.compile_layout(viewed_settings, viewed_settings["layout"], platform="pc")["tiles"]
        self.assertEqual(states[shelved]["state"], "dormant")
        self.assertNotEqual(states.get(own, {}).get("state"), "overlap")
        self.assertNotEqual(states.get(viewed, {}).get("state"), "overlap")

    def test_older_machine_is_read_only(self):
        self.enable()
        machine, destination = (entry["id"] for entry in self.peers)
        self.window._design_peer_caps = lambda: {machine: {"layout"}, destination: {"layout", "profiles"}}
        self.window._edit_profile_machine(machine)
        before = app_config.load_settings(self.path)
        self.assertTrue(self.window._profile_read_only())
        self.assertFalse(self.window._write_ways(peer=destination, edge=False))
        self.assertEqual(app_config.load_settings(self.path), before)
        self.assertIn("Read only", self.window.profile_machine_status.text())

    def test_profile_actions_create_rename_and_protect_active_profile(self):
        page = self.overview()
        self.assertTrue(page.profile_manage.isVisible())
        menus = []

        def action(title):
            menu = page._profile_menu()
            menus.append(menu)
            return next(action for action in menu.actions() if action.text() == title)

        self.assertFalse(action("Delete…").isEnabled(), "the only profile cannot go")
        action("New profile…").trigger()
        QTest.keyClicks(page.profile_name, "Sofa")
        QTest.keyClick(page.profile_name, Qt.Key.Key_Return)
        settings = app_config.load_settings(self.path)
        sofa = next(item["id"] for item in profiles.profile_list(settings) if item["name"] == "Sofa")
        self.assertTrue(action("Delete…").isEnabled())
        action("Rename “Desk”…").trigger()
        self.assertEqual(page.profile_name.text(), "Desk")
        QTest.keyClicks(page.profile_name, "Studio desk")
        QTest.keyClick(page.profile_name, Qt.Key.Key_Return)
        names = {item["name"] for item in profiles.profile_list(app_config.load_settings(self.path))}
        self.assertEqual(names, {"Studio desk", "Sofa"})
        self.assertIn(sofa, [page.controls['profile'].itemData(index)
                            for index in range(page.controls['profile'].count())])
        delete, = action("Delete…").menu().actions()
        self.assertEqual(delete.text(), "Sofa")
        delete.trigger()
        self.assertEqual(len(profiles.profile_list(app_config.load_settings(self.path))), 1)
        self.assertFalse(action("Delete…").isEnabled())
        for menu in menus:
            menu.deleteLater()

    def test_override_actions_share_a_plain_row_with_archive(self):
        self.enable()
        self.inspect("crossing-profile")
        window = self.window
        self.assertEqual(window.profile_archive.property("vernier"), "plain")
        self.assertFalse(hasattr(window, "profile_keep_own"))
        window.profile_archive_toggle.click()
        self.assertIn("▴", window.profile_archive_toggle.text())
        window.profile_archive_toggle.click()
        self.assertIn("▾", window.profile_archive_toggle.text())

    def test_remote_header_order_and_shortcut_link_open_readiness(self):
        self.enable()
        window = self.window
        window._edit_profile_machine(self.peers[0]["id"])
        self.inspect("crossing-ways")
        self.assertTrue(window.profile_editing.isVisible())
        self.assertTrue(window.profile_back.isVisible())
        self.assertEqual(window.profile_editing.parentWidget(), window.profile_back.parentWidget())
        self.assertEqual(window.profile_editing.geometry().top(), window.profile_back.geometry().top())
        module = window.profile_ledger_module

        def position(widget):
            # Consecutive notes share one card; compare their displayed order inside it too.
            self.assertTrue(module.isAncestorOf(widget))
            self.assertTrue(widget.isVisible())
            self.assertGreater(widget.height(), 0)
            return widget.mapTo(module, QPoint()).y()

        order = [position(widget) for widget in (window.profile_editing_row, window.profile_machine_status_row,
                                                 window.profile_remote_note, window.profile_permissions_note)]
        self.assertEqual(order, sorted(set(order)))
        self.inspect("return-home")
        self.assertIsInstance(window.profile_shortcut, QLabel)
        self.assertTrue(window.profile_shortcut.isVisible())
        self.assertIn("font-family", window.profile_shortcut.text())
        self.assertIn("Crossing → Switch with a shortcut", window.profile_shortcut.text())
        with patch.object(window, "_select_page", wraps=window._select_page) as select:
            window.profile_shortcut.linkActivated.emit("shortcut")
        fixture.settle(window)
        select.assert_called_with("crossing")
        self.assertEqual(window._page, "crossing")
        self.assertEqual(window.crossing_page._active_capability.key, "keyboard-shortcut")
        self.assertTrue(window.same_checks["shortcut"].isVisible())
        self.assertEqual(window.focusWidget(), window.same_checks["shortcut"])

    def test_remote_warning_uses_viewed_machine_and_preserves_platforms(self):
        self.enable()
        window = self.window
        machine = self.peers[0]["id"]
        window._edit_profile_machine(machine)
        settings = app_config.load_settings(self.path)
        with patch.object(profiles, "no_way_back", return_value=["Studio PC"]) as missing:
            window._reflect_profiles(settings)
        missing.assert_called_once_with(settings, machine)
        self.assertIn("back to MacBook Pro", window.profile_no_return.text())
        viewed = window._crossing_view_settings()
        real = {entry["id"]: entry.get("platform") for entry in settings["peers"]}
        for entry in viewed["peers"]:
            local = "linux" if sys.platform.startswith("linux") else "windows"
            self.assertEqual(entry.get("platform"), local if entry["id"] == settings["machine_id"] else real[entry["id"]])

    def test_crossing_hint_and_narrow_overview_keep_profile_controls_visible(self):
        self.enable()
        window = self.window
        self.inspect("crossing-overview")
        self.assertTrue(window.atlas_canvas_hint.isVisible())
        self.assertEqual(window.atlas_canvas_hint.text(),
                         "Drag to arrange. Click an edge to change it. More tips")
        page = self.overview()
        row = page.rows['profile']
        self.assertFalse(page.groups['profile'].isAncestorOf(window.same_ways_switch))
        for width in (640, 1300):
            window.resize(width, 540)
            fixture.settle(window)
            self.assertTrue(page.header.isAncestorOf(row))
            for control in (page.controls['profile'], page.profile_manage):
                self.assertTrue(row.rect().contains(control.geometry()))
                self.assertTrue(control.visibleRegion().contains(control.rect()))

    def test_profile_is_one_drop_down_listing_every_profile_and_switching_on_choice(self):
        self.enable()
        window = self.window
        for name in ("k", "jj"):
            window._profile_event(crossing_state.new_profile, name)
        settings = app_config.load_settings(self.path)
        ids = {item["name"]: item["id"] for item in profiles.profile_list(settings)}
        window._profile_event(crossing_state.switch_profile, ids["k"])
        for width in (900, 1300, 2560):
            window.resize(width, 900)
            page = self.overview()
            with self.subTest(width=width):
                row = page.rows['profile']
                choice = page.controls['profile']
                self.assertIsInstance(choice, QComboBox)
                self.assertTrue(choice.isVisible())
                self.assertTrue(row.isAncestorOf(choice))
                self.assertEqual([w for w in row.findChildren(QTabBar) if w.isVisible()], [])
                self.assertEqual([choice.itemText(index) for index in range(choice.count())], ["Desk", "k", "jj"])
                self.assertEqual([choice.itemData(index) for index in range(choice.count())],
                                 [profiles.DESK_ID, ids["k"], ids["jj"]])
                self.assertEqual(choice.currentText(), "k")
                choice.showPopup()
                try:
                    self.assertTrue(choice.view().isVisible())
                    self.assertEqual(choice.view().model().rowCount(), 3)
                finally:
                    choice.hidePopup()
                self.assertTrue(page.profile_manage.isVisible())
                self.assertFalse(page.profile_manage.isFlat())
        # Choosing from the open list, as a click does, switches the whole desk.
        choice = page.controls['profile']
        choice.showPopup()
        view = choice.view()
        target = choice.model().index(2, 0)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         view.visualRect(target).center())
        fixture.settle(window)
        self.assertFalse(choice.view().isVisible())
        self.assertEqual(app_config.load_settings(self.path)["crossing_desk"]["active"]["value"], ids["jj"])
        self.assertEqual(choice.currentText(), "jj")

    def test_long_profiles_use_one_native_chooser_and_reflection_does_not_switch_profiles(self):
        self.enable()
        window = self.window
        for index in range(7):
            window._profile_event(crossing_state.new_profile, f"Saved crossing profile {index}")
        window.resize(1300, 900)
        page = self.overview()
        choice = page.controls['profile']
        self.assertEqual(choice.count(), 8)
        before = app_config.load_settings(self.path)
        with patch.object(window, "_profile_event", wraps=window._profile_event) as event:
            window._reflect_profiles(before)
            fixture.settle(window)
        event.assert_not_called()
        self.assertEqual(app_config.load_settings(self.path), before)
        target = choice.itemData(7)
        QTest.keyClick(choice, Qt.Key.Key_End)
        self.assertEqual(app_config.load_settings(self.path)["crossing_desk"]["active"]["value"], target)

    def test_profile_keyboard_switch_and_natural_actions_fit_inspectors(self):
        self.enable()
        window = self.window
        window._profile_event(crossing_state.new_profile, "Sofa")
        window.resize(900, 900)
        page = self.overview()
        choice = page.controls['profile']
        current = choice.currentIndex()
        QTest.keyClick(choice, Qt.Key.Key_Down if current == 0 else Qt.Key.Key_Up)
        self.assertNotEqual(choice.currentIndex(), current)
        self.assertEqual(app_config.load_settings(self.path)["crossing_desk"]["active"]["value"],
                         choice.currentData())
        for width in (900, 1300, 2560):
            window.resize(width, 900)
            self.overview()
            button = page.profile_manage
            self.assertTrue(button.isVisible())
            with self.subTest(width=width, action=button.text()):
                self.assertGreaterEqual(button.width(), button.sizeHint().width())
                self.assertEqual(button.heightForWidth(button.width()), button.sizeHint().height())
            self.inspect("crossing-profile")
            archive = window.profile_archive_toggle
            if archive.isVisible():
                self.assertGreaterEqual(archive.width(), archive.sizeHint().width())
                self.assertEqual(archive.heightForWidth(archive.width()), archive.sizeHint().height())

    def test_archive_restore_updates_the_selected_desk_row_and_shake(self):
        self.enable()
        window = self.window
        current = app_config.load_settings(self.path)
        earlier = copy.deepcopy(current["crossing_own"]["row"])
        earlier[next(iter(earlier))]["ways"]["edge"] = False
        profiles.archive(current, earlier, "edited", 1_700_000_010)
        app_config.write_settings(self.path, current)
        saved = next(item for item in profiles.saved_list(current)
                     if item["row"] == profiles.canonical_row(earlier))
        self.assertTrue(window._profile_event(crossing_state.restore_saved, saved["id"]))
        restored = app_config.load_settings(self.path)
        self.assertFalse(restored["crossing_own"]["use_own"])
        self.assertEqual(profiles.in_force(restored)[0], earlier)
        self.inspect("return-home")
        self.assertTrue(window.shake_home_switch.isVisible())
        window.shake_home_switch.click()
        self.assertFalse(profiles.shake_on(app_config.load_settings(self.path)))

    def test_invalid_profile_name_and_full_desk_use_page_note(self):
        page = self.overview()
        self.window._profile_event(crossing_state.new_profile, " ")
        self.assertTrue(page.profile_note.text())
        for index in range(7):
            self.window._profile_event(crossing_state.new_profile, str(index))
        self.window._profile_event(crossing_state.new_profile, "Too many")
        self.assertIn("full", page.profile_note.text())

    def test_older_version_note_is_consumed_into_page_memory(self):
        with patch.object(app_config, "load_notes", return_value=["older_version"]):
            self.window._reflect_ways()
        self.window._reflect_ways()
        self.inspect("crossing-profile")
        self.assertTrue(self.window.profile_load_note.isVisible())
        self.assertIn("older Beamer", self.window.profile_load_note.text())

    def test_unreadable_settings_leave_a_safe_profile_snapshot(self):
        with patch.object(self.window, "_config", None), \
                patch.object(self.window, "_window_settings", side_effect=app_config.SettingsFileError("unreadable")), \
                patch.object(app_config, "write_settings") as write:
            snapshot = self.window._profile_settings()
        self.assertIn("crossing_own", snapshot)
        self.assertIn("crossing_desk", snapshot)
        self.assertFalse(profiles.same_ways_on(snapshot))
        self.assertTrue(profiles.shake_on(snapshot))
        write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
