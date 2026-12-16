import unittest
from unittest import mock
from core.tests.audio_page_fixture import switch_on_for
from core.tests.phone_features import phone_features
from design_offscreen import offscreen_control_window, settle, AppKit
from test_complayout import click
from grouped_settings import SectionPanel, OptionRow
import tokens
import widgets

PAGES = ('mobile', 'transfers', 'audio', 'computers', 'app', 'parity')


class RemainingPages(unittest.TestCase):
    def setUp(self):
        switch_on_for(self, "test_retained_controls_stay_on_their_pages",
                      "test_audio_destination_reveals_the_hearing_switch")
        self.enterContext(phone_features())
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_all_pages_retain_grouped_content_after_refresh(self):
        control = self.control
        for key in PAGES:
            with self.subTest(page=key):
                control._select_page(key)
                settle(control.window)
                self.assertIn(key, control.grouped_pages)
                self.assertGreater(len(control.page_bodies[key].arrangedSubviews()), 1)
                control.refresh()
                settle(control.window)
                self.assertFalse(control.window.isVisible())

    def test_retained_controls_stay_on_their_pages(self):
        control = self.control
        controls = {
            'mobile': (control.mobile_workbench.pair_button.view,),
            'transfers': (control.files_peer, control.files_receive.view, control.files_limit),
            'computers': (control.panel.pair_button.view, control.port_field),
            'app': (control.language_select.view, control.updates_switch.view, control.check_updates_button.view),
            'parity': (control.parity_back.view,),
        }
        if hasattr(control, 'audio_page'):
            audio = control.audio_page
            controls['audio'] = (audio.local_row.play_on_popup, audio.output, audio.automatic.mic.view)
        for key, views in controls.items():
            control._select_page(key)
            if key == 'computers':
                control.connection_more.set_open(True)
            if key == 'transfers':
                for row in control.grouped_disclosures.get('transfers', ()):
                    row.set_open(True)
            settle(control.window)
            for view in views:
                with self.subTest(page=key, control=str(view.accessibilityLabel())):
                    self.assertTrue(view.isDescendantOf_(control.window.contentView()))
                    self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                    self.assertGreater(view.bounds().size.width, 0)
            if key == 'audio':
                toggle = control.audio_page.automatic.toggle.view
                self.assertTrue(toggle.isHiddenOrHasHiddenAncestor())
                control.audio_page.open_more()
                settle(control.window)
                self.assertFalse(toggle.isHiddenOrHasHiddenAncestor())
                self.assertGreater(toggle.bounds().size.width, 0)

    def test_audio_destination_reveals_the_hearing_switch(self):
        from core.overview import DESTINATIONS

        control = self.control
        audio = control.audio_page
        control._select_page('audio')
        settle(control.window)
        toggle = audio.automatic.toggle.view
        self.assertTrue(toggle.isHiddenOrHasHiddenAncestor())
        control._select_page('overview')
        page, section = DESTINATIONS['audio']
        control.settings_filter.open_destination(page, section)
        settle(control.window)
        self.assertEqual(control.page, 'audio')
        self.assertTrue(audio.more.is_open)
        self.assertFalse(toggle.isHiddenOrHasHiddenAncestor())
        target, _, _ = control.settings_filter.targets[page, 'destination:' + section]
        self.assertEqual(target, toggle)

    def test_first_paired_computer_fields_clear_the_rules(self):
        control = self.control
        control._select_page('computers')
        control.connection_more.set_open(True)
        control.host_field.setStringValue_('192.0.2.3')
        control.wake_state.set('00:00:5e:00:53:6f')
        for width in (640, 1024):
            control.window.setFrame_display_(((100000, 100000), (width, 800)), False)
            settle(control.window)
            for field in (control.host_field, control.port_field):
                view = field.superview()
                while not isinstance(getattr(view, 'field_owner', None), widgets.FieldRow):
                    view = view.superview()
                row = view.field_owner
                with self.subTest(width=width, field=row.caption):
                    frame = row.control.convertRect_toView_(row.control.bounds(), view)
                    rule = row.rule.convertRect_toView_(row.rule.bounds(), view)
                    self.assertGreaterEqual(AppKit.NSMinY(frame) - AppKit.NSMaxY(rule), 7)
        self.assertEqual(control.host_field.stringValue(), '192.0.2.3')
        self.assertEqual(control.wake_state.view.stringValue(), '00:00:5e:00:53:6f')
        for view in (control.host_field, control.wake_state.view):
            font, _ = view.attributedStringValue().attribute_atIndex_effectiveRange_(
                AppKit.NSFontAttributeName, 0, None)
            self.assertFalse(font.isFixedPitch())

    def test_emergency_shortcut_field_stays_at_280_points(self):
        control = self.control
        control._select_page('crossing')
        settle(control.window)
        self.assertLessEqual(control.home_chord.view.bounds().size.width, 280)

    def test_one_and_five_computer_rows_keep_controls_inside(self):
        from test_window_geometry import offscreen_control_window as make_window
        for count in (1, 5):
            control = make_window(computers=count + 1, cleanup=self.addCleanup)
            control.controller.book = control.settings_store.book()
            self.addCleanup(control.window.close)
            self.addCleanup(control.previews.stop)
            self.addCleanup(control.appearance_watch.stop)
            control.window.setFrame_display_(((100000, 100000), (640, 860)), False)
            control._select_page('computers')
            control.panel.refresh()
            for more in control.panel.computer_more.values():
                more.set_open(True)
            settle(control.window)
            rows = control.panel.list.arrangedSubviews()
            self.assertEqual(len(rows), count)
            for row in rows:
                pending = [row]
                while pending:
                    view = pending.pop()
                    if view.isHidden():
                        continue
                    rect = view.convertRect_toView_(view.bounds(), row)
                    self.assertGreaterEqual(rect.origin.x, -1)
                    self.assertLessEqual(AppKit.NSMaxX(rect), row.bounds().size.width + 1)
                    pending.extend(view.subviews())

    def test_real_navigation_edit_return_and_delayed_refresh(self):
        control = self.control
        for key in PAGES:
            click(control.parity_button.view if key == 'parity' else control.sidebar.rows[key][1])
            settle(control.window)
            self.assertEqual(control.page, key)
        click(control.sidebar.rows['app'][1])
        control.pages['app'].documentView().scrollRectToVisible_(control.updates_switch.view.frame())
        before = control.updates_switch.value
        retained = control.updates_switch.view
        click(retained)
        settle(control.window)
        self.assertNotEqual(control.updates_switch.value, before)
        click(control.sidebar.rows['mobile'][1])
        click(control.sidebar.rows['app'][1])
        from Foundation import NSDate, NSRunLoop
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(1.05))
        control.refresh()
        settle(control.window)
        self.assertIs(control.updates_switch.view, retained)
        self.assertNotEqual(control.updates_switch.value, before)
        self.assertTrue(retained.isDescendantOf_(control.page_bodies['app']))

    def test_grouped_components_at_three_widths(self):
        control = self.control
        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            for key in PAGES:
                control._select_page(key)
                settle(control.window)
                body = control.page_bodies[key]
                self.assertLessEqual(body.bounds().size.width, tokens.PAGE_CONTENT_MAX + 1)
                for panel in control.remaining_panels[key]:
                    self.assertEqual(panel.title.size, 15)
                    for row in panel.rows:
                        if isinstance(row, OptionRow) and row.title.text:
                            self.assertEqual(row.title.size, 13)

    def test_comparison_uses_grouped_rows_with_aligned_answers(self):
        control = self.control
        control._select_page('parity')
        self.assertEqual(len(control.systems_comparison.grouped_panels), 8)
        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            for _feature, answers in control.systems_comparison.rows:
                for index, answer in enumerate(answers):
                    header = control.parity_columns.systems[index]
                    rect = answer.convertRect_toView_(answer.bounds(), control.window.contentView())
                    caption = header.convertRect_toView_(header.bounds(), control.window.contentView())
                    self.assertAlmostEqual(AppKit.NSMidX(rect), AppKit.NSMidX(caption), delta=1)

    def test_mobile_pairing_open_close_and_page_return(self):
        control = self.control
        mobile = control.mobile_workbench
        service = mock.Mock(code=None, seconds_left=31, outcome=None, tcp_port=24820,
                            nearby_status={'state': 'idle'}, error=None, known=None)
        service.machines.return_value = []
        service.begin_pairing.side_effect = lambda: setattr(service, 'code', '123456')
        service.cancel_pairing.side_effect = lambda: setattr(service, 'code', None)
        from core import pairing, protocol
        service.pocket_qr_texts.return_value = dict(pairing.POCKET_URLS)
        self.enterContext(mock.patch.object(control.panel, 'service', service))
        click(control.sidebar.rows['mobile'][1])
        for _ in range(2):
            click(mobile.pair_button.view)
            settle(control.window)
            self.assertTrue(mobile.pairing.opened)
            self.assertFalse(mobile.cancel_pairing.view.isHiddenOrHasHiddenAncestor())
            click(mobile.cancel_pairing.view)
            settle(control.window)
            self.assertFalse(mobile.pairing.opened)
            self.assertFalse(mobile.pair_button.view.isHiddenOrHasHiddenAncestor())
        click(mobile.pair_button.view)
        click(control.sidebar.rows['app'][1])
        click(control.sidebar.rows['mobile'][1])
        settle(control.window)
        self.assertFalse(mobile.pairing.opened)
        self.assertFalse(mobile.pair_button.view.isHiddenOrHasHiddenAncestor())

    def test_search_reveals_new_section_roots(self):
        entries = self.control.settings_filter.entries()
        for key in ('app', 'transfers', 'computers'):
            entry = next(entry for entry in entries if entry.page == key)
            self.control.settings_filter.open_result(entry)
            settle(self.control.window)
            self.assertEqual(self.control.page, key)

    def test_phone_zone_edit_retains_control_after_refresh(self):
        from core import pairing
        from copy import deepcopy
        control = self.control
        control.settings_store.save_settings.side_effect = lambda raw: setattr(
            control.settings_store, '_cache', deepcopy(raw))
        state = control.settings_store.current()
        from core import protocol
        state['peers'].append(pairing.peer_entry(bytes([71]) * 16, 'Synthetic phone', 'android',
                                                0, protocol.id_text(bytes([80]) * 32), '192.0.2.71', 0))
        control.settings_store._cache['peers'] = state['peers']
        control.controller.book = control.settings_store.book()
        mobile = control.mobile_workbench
        mobile.refresh()
        self.assertTrue(mobile.mobile_unlocked)
        click(control.sidebar.rows['mobile'][1])
        retained = mobile.phone_zone_enabled
        self.assertTrue(retained.enabled)
        before = retained.value
        click(retained.view)
        settle(control.window)
        mobile.refresh()
        self.assertIs(mobile.phone_zone_enabled, retained)
        self.assertNotEqual(retained.value, before)
        self.assertTrue(retained.view.isDescendantOf_(control.page_bodies['mobile']))
        self.assertFalse(retained.view.isHiddenOrHasHiddenAncestor())


if __name__ == '__main__':
    unittest.main()
