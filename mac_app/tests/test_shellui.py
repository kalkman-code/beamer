"""Synthetic native shell journeys; windows stay unordered and never take focus."""

import unittest
from unittest import mock
from types import SimpleNamespace

from mac_app.tests import test_mobile_access_page as mobile_fixture
from mac_app.tests.design_offscreen import settle
from core import pairing

AppKit = mobile_fixture.AppKit
app = mobile_fixture.kvm_bridge_app


class ShellUITests(unittest.TestCase):
    click = mobile_fixture.MobileAccessPageTests.click
    find = mobile_fixture.MobileAccessPageTests.find
    render = mobile_fixture.MobileAccessPageTests.render

    @classmethod
    def setUpClass(cls):
        mobile_fixture.MobileAccessPageTests.setUpClass()

    def make_control(self, width, dark):
        control = mobile_fixture.MobileAccessPageTests.make_control(self, width, dark)
        choice = "dark" if dark else "light"
        control.settings_store.save_settings({**control.settings_store.current(), "appearance": choice})
        control.controller.cfg.appearance = choice
        control.appearance_select.value = choice
        control.design_appearance_select.value = choice
        control._apply_appearance(choice)
        return control

    def assert_phone_card_fills_column(self, control, card):
        workbench = control.mobile_workbench
        section = workbench._grouped_panels[0]
        self.assertIs(workbench.phones_section.view, section.view)
        phone_row = next(row for row in section.rows if row.content_only is workbench.phone_list)
        chain = (
            ('page to workbench', control.page_bodies['mobile'], workbench.view, 0),
            ('workbench to section', workbench.view, section.view, 0),
            ('section to panel', section.view, section.panel, 0),
            ('panel to rows', section.panel, section.body, 0),
            ('rows to phone row', section.body, phone_row.view, 0),
            ('phone row to body', phone_row.view, phone_row.body, phone_row.side),
            ('body to phone list', phone_row.body, workbench.phone_list, 0),
            ('phone list to card', workbench.phone_list, card, 0),
        )
        for label, parent, child, inset in chain:
            with self.subTest(ownership=label):
                self.assertIs(child.superview(), parent)
                self.assertFalse(child.isHiddenOrHasHiddenAncestor())
                self.assertGreater(child.bounds().size.width, 0)
                rect = child.convertRect_toView_(child.bounds(), parent)
                self.assertAlmostEqual(rect.origin.x, inset, delta=1)
                self.assertAlmostEqual(rect.size.width, parent.bounds().size.width - 2 * inset, delta=1)

    def test_mobile_permissions_keep_phone_card_full_width(self):
        for dark in (False, True):
            for width in (640, 1024):
                with self.subTest(dark=dark, width=width):
                    control = self.make_control(width, dark)
                    app.theme.set_dark(dark)
                    app.theme.repaint(control.window.contentView())
                    store = control.settings_store
                    peer = pairing.peer_entry(bytes([2]) * 16, "Synthetic iPhone", "ios", 0,
                                              pairing._b64(bytes([3]) * 32), "", 100)
                    store.add_peer(peer)
                    control.peers_changed()
                    tray = SimpleNamespace(controller=control.controller, settings_store=store,
                        windows_input=SimpleNamespace(server=mock.Mock()), desktop_context=None,
                        control_window=control)
                    control.desktop_context_handler = lambda token, **choices: app.TrayApp._set_desktop_context(
                        tray, token, **choices)
                    self.click(control, control.sidebar.rows["mobile"][1])
                    workbench = control.mobile_workbench
                    for enabled in (False, True, False):
                        grant = store.current()["peers"][0].get("desktop_context", {})
                        if bool(grant.get("enabled")) != enabled:
                            self.click(control, self.find(control.pages["mobile"],
                                                          "Synthetic iPhone: Share desktop context"))
                        if enabled:
                            for title in ("Window titles", "Media", "Presentation", "Speaker notes"):
                                self.click(control, self.find(control.pages["mobile"], "Synthetic iPhone: " + title))
                            control.panel.context_access_result(peer["token"], {})
                        control.panel.refresh()
                        workbench.refresh()
                        settle(control.window)
                        self.assertEqual(app.theme.is_dark(), dark)
                        self.assertEqual(store.current()["peers"][0].get("desktop_context", {}).get("enabled", False), enabled)
                        card = workbench.phone_list.arrangedSubviews()[0]
                        self.assert_phone_card_fills_column(control, card)
                        for view in mobile_fixture.walk(card):
                            if isinstance(view, AppKit.NSStackView) and not view.isHiddenOrHasHiddenAncestor():
                                self.assertGreater(view.bounds().size.width, 0)
                        self.render(control, f"shell-mobile-{'dark' if dark else 'light'}-{width}-permissions-{enabled}")

    def test_phone_zone_properties_stay_compact_and_save_native_choice(self):
        control = self.make_control(640, False)
        def popup_named(label):
            return next(view for view in mobile_fixture.walk(control.pages["mobile"])
                        if isinstance(view, AppKit.NSPopUpButton) and view.accessibilityLabel() == label)

        store = control.settings_store
        store.add_peer(pairing.peer_entry(bytes([4]) * 16, "Synthetic phone", "ios", 0,
                                         pairing._b64(bytes([5]) * 32), "", 100))
        control.peers_changed()
        self.click(control, control.sidebar.rows["mobile"][1])
        self.click(control, self.find(control.pages["mobile"], "Enable Phone zone"))
        popup = popup_named("Size")
        popup.menu().performActionForItemAtIndex_(2)
        self.assertEqual(store.current()["phone_zone"]["size"], "large")
        self.click(control, control.sidebar.rows["app"][1])
        self.click(control, control.sidebar.rows["mobile"][1])
        for width in (640, 1024):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            for label in ("Screen", "Position", "Size"):
                popup = popup_named(label)
                self.assertIsInstance(popup, AppKit.NSPopUpButton)
                self.assertLessEqual(popup.superview().bounds().size.height, 34)
                self.assertLessEqual(popup.superview().bounds().size.width, 240)
            self.assertEqual(popup_named("Size").indexOfSelectedItem(), 2)
            zone = control.mobile_workbench.zone_section.view
            zone.scrollRectToVisible_(zone.bounds())
            settle(control.window)
            self.render(control, f"shell-mobile-zone-light-{width}")

    def test_app_and_pairing_are_open_and_compact(self):
        control = self.make_control(640, False)
        self.click(control, control.sidebar.rows["app"][1])
        for section in control.page_sections["app"]:
            self.assertIsNone(section.inline_control, section.key)
            view = section.content
            self.assertIs(view, section.panel.panel, section.key)
            section.set_open(False)
            section.collapse()
            section.refresh()
            settle(control.window)
            self.assertTrue(view.isDescendantOf_(control.page_bodies['app']), section.key)
            self.assertFalse(view.isHiddenOrHasHiddenAncestor(), section.key)
            self.assertGreater(view.bounds().size.width, 0, section.key)
        self.render(control, "shell-app-light-640")
        choice = control.zoom_select
        choice.popup.menu().performActionForItemAtIndex_(1)
        self.assertEqual(choice.value, app.ui_zoom.LEVELS[1])
        self.assertLessEqual(choice.view.bounds().size.height, 34)
        control._select_page("computers")
        with mock.patch.object(control.panel, "_refresh_sheet"):
            self.click(control, control.panel.pair_button.view)
        panel = control.panel
        stack = list(panel.machines_module.body.arrangedSubviews())
        self.assertLess(stack.index(panel.pairing_host), stack.index(panel.list))
        self.assertFalse(panel.sheet.view.isHiddenOrHasHiddenAncestor())
        self.render(control, "shell-computers-pairing-light-640")
