"""Page-map acceptance through process-local AppKit events and synthetic settings."""

import copy
import unittest
from unittest import mock

from design_offscreen import offscreen_control_window, settle, AppKit
from test_complayout import click, walk
import widgets
import pages
from core.tests.phone_features import phone_features
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class MovedPages(unittest.TestCase):
    def setUp(self):
        if self._testMethodName == 'test_shared_map_link_uses_viewed_peer_and_selected_display':
            self.enterContext(mock.patch('core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED', True))
        self.enterContext(phone_features())
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for cleanup in (self.control.window.close, self.control.previews.stop,
                        self.control.appearance_watch.stop, self.control.shortcut_customiser.cancel):
            self.addCleanup(cleanup)
        self.control.window.setFrame_display_(((100000, 100000), (1100, 900)), False)

    def back_in_settings(self):
        window = self.control.window
        event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), AppKit.NSEventModifierFlagCommand, 0,
            window.windowNumber(), None, '[', '[', False, 33)
        self.assertTrue(window.performKeyEquivalent_(event))
        settle(window)

    def reveal(self, view):
        view.scrollRectToVisible_(view.bounds())
        settle(self.control.window)
        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
        self.assertGreater(view.bounds().size.width, 0)

    def select(self, page):
        click(self.control.sidebar.rows[page][1])
        settle(self.control.window)
        self.assertEqual(self.control.page, page)

    def test_ten_sidebar_pages_and_old_destinations(self):
        self.assertEqual(pages.KEYS, ('overview', 'crossing', 'features', 'design', 'mobile',
                                     'transfers', 'audio', 'computers', 'readiness', 'app'))
        for page in pages.KEYS:
            self.select(page)
        for old, current in (('advanced', 'computers'), ('connection', 'computers'),
                             ('diagnostics', 'computers'), ('frame-rate', 'design')):
            self.control._select_page(old)
            settle(self.control.window)
            self.assertEqual(self.control.page, current)
            self.assertIsNotNone(self.control.settings_filter.highlighted)

    def test_each_editor_has_its_full_home(self):
        control = self.control
        homes = {'computers': (control.host_field, control.port_field, control.hide_switch.view,
                              control.panel.groups.view, control.same_master_switch.view),
                 'design': (control.frame_rate_select.view,),
                 'crossing': (control.hold_box.view, control.display_size_select, control.home_chord.view),
                 'app': (next(iter(control.app_shortcut_customiser.rows.values()))['view'],)}
        for page, controls in homes.items():
            self.select(page)
            if page == 'computers':
                control.connection_more.set_open(True)
                control.groups_more.set_open(True)
                settle(control.window)
            for view in controls:
                with self.subTest(page=page, view=str(view.accessibilityLabel())):
                    self.assertTrue(view.isDescendantOf_(control.page_bodies[page]), (page, view))
                    if page == 'crossing' and view.isDescendantOf_(control.crossing_page.advanced_edges):
                        control.crossing_page.show_advanced_edges(True)
                        settle(control.window)
                    self.reveal(view)
                    if page == 'crossing' and control.crossing_page.showing_advanced_edges:
                        control.crossing_page.show_advanced_edges(False)
                        settle(control.window)
        self.assertIsNone(control.shortcut_customiser.rows['switch']['recorder'])
        self.assertIsNone(control.shortcut_customiser.rows['home']['recorder'])
        self.assertFalse(any(key.startswith(('application:', 'desktop:', 'numbered:', 'action:'))
                             for key in control.shortcut_customiser.rows))
        self.assertTrue(all(key.startswith('application:') for key in control.app_shortcut_customiser.rows))
        self.assertEqual(str(control.same_group_rows['design'].home_link.view.title()), 'Change in Design ›')
        self.assertEqual(str(control.same_group_rows['shortcut'].home_link.view.title()), 'Change in Crossing ›')

    def test_crossing_settings_sharing_and_display_size_stay_with_the_map(self):
        control = self.control
        map_panel = control.crossing_page.sections['map']
        profiles = control.crossing_page.sections['profiles']
        display_size_panel = control.crossing_page.sections['display-size']
        self.assertTrue(control.crossing_page.crossing_sharing.view.isDescendantOf_(map_panel.view))
        self.assertTrue(control.display_size_select.isDescendantOf_(display_size_panel.view))
        self.assertTrue(display_size_panel.view.isDescendantOf_(control.crossing_page.advanced_edges))
        before = control.settings_store.current()
        control.settings_filter.open_destination('crossing', 'map/profiles')
        settle(control.window)
        self.assertTrue(control.crossing_page.showing_extras)
        self.reveal(profiles.view)
        self.assertEqual(control.settings_store.current(), before)

    def test_invalid_port_explains_the_range_without_saving(self):
        self.select('computers')
        control = self.control
        control.connection_more.set_open(True)
        for text in ('', 'abc', '0', '65536'):
            control.port_field.setStringValue_(text)
            control.connect_(None)
            self.assertEqual(control._footer_message, 'Enter a port number from 1 to 65535.')
            control.settings_store.save.assert_not_called()

    def test_connection_privacy_uses_existing_action_and_keeps_pending_endpoint(self):
        control = self.control
        self.select('computers')
        from dataclasses import replace
        control.settings_store.save.side_effect = lambda raw: replace(control.controller.cfg,
                                                                    hide_addresses=raw['hide_addresses'])
        control.host_field.setStringValue_('192.0.2.125')
        self.reveal(control.hide_switch.view)
        before = control.hide_switch.value
        click(control.hide_switch.view)
        settle(control.window)
        self.assertEqual(control.hide_switch.value, not before)
        self.assertEqual(str(control.host_secret.stringValue()), '192.0.2.125')
        self.select('app')
        self.select('computers')
        self.assertEqual(str(control.host_secret.stringValue()), '192.0.2.125')

    def test_keys_links_reveal_the_existing_shortcut_editors(self):
        for page, section in (('crossing', 'switching'), ('app', 'keyboard-shortcuts')):
            self.select('features')
            link = next(view for view in walk(self.control.input_panels['protection'].view)
                        if widgets.view_metadata(view).get('settings_destination', ())[:2] == (page, section))
            self.reveal(link)
            click(link)
            settle(self.control.window)
            self.assertEqual(self.control.page, page)
            self.assertIsNone(self.control.ignored_recorder.monitor)

    def test_crossing_protection_and_shake_links_reveal_canonical_controls(self):
        control = self.control
        self.select('features')
        link = next(view for view in walk(control.input_fullscreen_row.view)
                    if widgets.view_metadata(view).get('settings_destination'))
        self.reveal(link)
        click(link)
        self.assertEqual(control.page, 'crossing')
        self.reveal(control.hold_box.view)
        old = control.hold_box.value
        click(control.hold_box.view)
        self.assertNotEqual(control.hold_box.value, old)
        link = next(view for view in walk(control.crossing_page.sections['back'].view)
                    if widgets.view_metadata(view).get('settings_destination', (None,))[0] == 'design')
        self.reveal(link)
        click(link)
        settle(control.window)
        self.assertEqual(control.page, 'design')
        self.assertEqual(control.style_for_select.value, 'shake')
        self.reveal(control.shake_animation.view)

    def test_app_and_home_recorders_cancel_when_leaving(self):
        control = self.control
        self.select('crossing')
        self.reveal(control.home_chord.view)
        click(control.home_chord.view)
        self.assertIsNotNone(control.home_chord.monitor)
        self.select('app')
        self.assertIsNone(control.home_chord.monitor)
        recorder = next(row['recorder'] for row in control.app_shortcut_customiser.rows.values())
        self.reveal(recorder.view)
        click(recorder.view)
        self.assertIsNotNone(recorder.monitor)
        self.select('readiness')
        self.assertIsNone(recorder.monitor)
        self.select('crossing')
        self.reveal(control.home_chord.view)
        click(control.home_chord.view)
        self.assertIsNotNone(control.home_chord.monitor)
        click(control.home_chord.view)
        self.assertIsNone(control.home_chord.monitor)

    def test_search_back_restores_query_scroll_and_design_moment_without_writes(self):
        control = self.control
        search = control.settings_filter
        self.select('overview')
        state = copy.deepcopy(control.settings_store.current())
        search.set_query('frame rate')
        self.assertTrue(search.matches)
        entry = next(item for item in search.matches if item.page == 'design')
        button = search.buttons[search.matches.index(entry)]
        click(button)
        settle(control.window)
        self.assertEqual(control.page, 'design')
        self.assertEqual(search.query, '')
        self.back_in_settings()
        settle(control.window)
        self.assertEqual(control.page, 'overview')
        self.assertEqual(search.query, 'frame rate')
        self.assertFalse(search.results.isHidden())
        self.assertEqual(control.settings_store.current(), state)

    def test_frame_rate_preserves_follow_lock(self):
        control = self.control
        self.select('design')
        self.reveal(control.frame_rate_select.view)
        control._lock_followed_design({}, 'Synthetic computer')
        self.assertFalse(control.frame_rate_select.enabled)
        control._lock_followed_design(None, '')
        self.assertTrue(control.frame_rate_select.enabled)

    def test_overview_daily_switches_and_node_details(self):
        control = self.control
        self.select('overview')
        page = control.overview_page
        self.assertEqual(set(page.controls), {'crossing', 'send', 'receive'})
        self.assertEqual(set(page.links), {'computers'})
        self.assertTrue(page.node_switch.view.isHiddenOrHasHiddenAncestor())
        for key in page.controls:
            self.assertFalse(page.controls[key].view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(page.reasons[key].text)
        self.assertEqual(len(page.sections['quick'].rows), 3)
        self.assertEqual(len(page.sections['quick'].separators), 2)
        self.reveal(page.connection_link.view)
        click(page.connection_link.view)
        settle(control.window)
        self.assertEqual(control.page, 'computers')
        self.assertFalse(page.node_switch.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(page.connection_details.isDescendantOf_(control.pages['computers']))
        self.assertFalse(page.fields.isHiddenOrHasHiddenAncestor())

    def test_portal_disclosure_keeps_layout_owners_when_reopened(self):
        import gc
        self.select('transfers')
        portal = self.control.pinned_portal_settings
        more = next(row for row in self.control.grouped_disclosures['transfers']
                    if portal.peer.isDescendantOf_(row.view))
        self.assertFalse(more.is_open)
        for width in (640, 1100):
            gc.collect()
            views = [view for view in walk(more.view) if getattr(view, 'list_row_owner', None) is not None]
            self.assertGreaterEqual(len(views), 5)
            for view in views:
                self.assertIs(view.list_row_owner.view, view)
            self.control.window.setFrame_display_(((100000, 100000), (width, 800)), False)
            more.set_open(True)
            settle(self.control.window)
            for view in (portal.peer, portal.screen, portal.position, portal.receive.view):
                self.reveal(view)
            more.set_open(False)
            settle(self.control.window)
            self.assertTrue(portal.peer.isHiddenOrHasHiddenAncestor())

    def test_clipboard_save_failure_does_not_present_previous_success(self):
        control = self.control
        self.select('transfers')
        status = dict(state='idle', direction='', done=0, total=0, detail='Clipboard settings saved.')
        with mock.patch.object(control.controller, 'clipboard_status', side_effect=lambda: dict(status)):
            control._refresh_clipboard()
            self.assertIn('Clipboard settings saved.', control.clipboard_status.text)
            before = control.clipboard_send.value
            with mock.patch.object(control.controller, 'set_clipboard_settings', return_value=False):
                self.reveal(control.clipboard_send.view)
                click(control.clipboard_send.view)
                settle(control.window)
            self.assertEqual(control.clipboard_send.value, before)
            self.assertIn('could not be saved', control.clipboard_feedback.text)
            self.assertNotIn('Clipboard settings saved.', control.clipboard_status.text)
            control._refresh_clipboard()
            self.assertNotIn('Clipboard settings saved.', control.clipboard_status.text)
            status.update(state='receiving', direction='receive', detail='Synthetic transfer detail')
            control._refresh_clipboard()
            self.assertIn('Synthetic transfer detail', control.clipboard_status.text)

    def test_shortcut_search_reveals_each_canonical_editor(self):
        control = self.control
        search = control.settings_filter
        for shortcut, page, expected in (
            ('home', 'crossing', control.home_chord.view),
            ('switch', 'crossing', control.key_recorder.view),
            ('desktop:next', 'crossing', control.local_actions_editor.shortcut_controls['next'].view),
            ('numbered:7', 'crossing', control.local_actions_editor.numbered_recorder.view),
            ('application:close', 'app', control.app_shortcut_customiser.rows['application:close']['recorder'].view)):
            self.select('overview')
            search.set_query('shortcut')
            entries = search.entries()
            entry = next(item for item in entries if item.key == 'shortcut:' + shortcut)
            search.open_result(entry)
            settle(control.window)
            self.assertEqual(control.page, page)
            self.reveal(expected)
        self.assertEqual(control.local_actions_editor.numbered_index.value, '7')

    def test_back_preserves_desktop_action_draft(self):
        control = self.control
        editor = control.local_actions_editor
        self.select('crossing')
        editor.ssh_entry.setStringValue_('unfinished-synthetic-alias')
        editor.geometry['start'].value = 23
        before = editor.navigation_state()
        control.settings_filter.open_destination('design', 'styles', moment='shake')
        self.back_in_settings()
        self.assertEqual(editor.navigation_state(), before)

    def test_desktop_shortcut_reset_aligns_with_its_disclosure_group(self):
        control = self.control
        editor = control.local_actions_editor
        control.settings_filter.open_destination('crossing', 'desktop-actions/check-destinations',
                                               shortcut='desktop:next')
        body = editor.setup_module.body
        disclosures = [view for view in body.arrangedSubviews() if hasattr(view, 'feature_button')]
        normal = next(view for view in disclosures if editor.setup_roots['normal'].isDescendantOf_(view))
        numbered = next(view for view in disclosures if editor.setup_roots['numbered'].isDescendantOf_(view))
        reset = editor.reset.view
        for width in (640, 1100):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                self.reveal(reset)
                reset_rect = reset.convertRect_toView_(reset.bounds(), body)
                title = normal.feature_button.view
                title_rect = title.convertRect_toView_(title.bounds(), body)
                self.assertAlmostEqual(reset_rect.origin.x, title_rect.origin.x, delta=1)
                order = body.arrangedSubviews()
                self.assertTrue(any(reset.isDescendantOf_(view)
                                    for view in order[order.index(normal) + 1:order.index(numbered)]))

    def test_design_cue_back_preserves_unapplied_colour_forms_without_writes(self):
        control = self.control
        def form(editor):
            return (editor.mode.value, editor.count.value, str(editor.angle.stringValue()),
                    tuple(str(field.stringValue()) for field in editor.fields),
                    editor.sample.value, editor.note.text, editor.note.ink)
        self.select('design')
        for moment in ('crossing', 'switch'):
            with self.subTest(moment=moment):
                control.style_for_select.value = moment
                control._design_moment_changed(moment)
                for editor in (control.custom_colour_editor, control.shortcut_custom_colour_editor):
                    editor.mode.value = 'gradient'
                    editor.count.value = '3'
                    for field, text in zip(editor.fields, ('#123456', '#abcdef', '#fedcba')):
                        field.setStringValue_(text)
                    editor.angle.setStringValue_('73')
                    editor.preview()
                    editor.fields[0].setStringValue_('#12')
                    editor.fields[2].setStringValue_('unfinished colour')
                    editor.angle.setStringValue_('-')
                    editor.preview()
                control._colour_sources = {'crossing': 'custom', 'switch': 'custom'}
                control._colour_drafts = {'crossing': control.custom_colour_editor.sample.value,
                                          'switch': control.shortcut_custom_colour_editor.sample.value}
                control._refresh_colour_role()
                forms = [form(editor) for editor in
                         (control.custom_colour_editor, control.shortcut_custom_colour_editor)]
                sources, drafts = dict(control._colour_sources), dict(control._colour_drafts)
                persisted = copy.deepcopy(control.settings_store.current())
                saves = (control.settings_store.save.call_count, control.settings_store.save_settings.call_count)
                self.reveal(control.design_appearance_link.view)
                click(control.design_appearance_link.view)
                self.assertEqual(control.page, 'app')
                self.back_in_settings()
                settle(control.window)
                self.assertEqual(control.page, 'design')
                self.assertEqual(control.style_for_select.value, moment)
                self.assertEqual(control.design_target_select.value, 'default')
                self.assertEqual([form(editor) for editor in
                                 (control.custom_colour_editor, control.shortcut_custom_colour_editor)], forms)
                self.assertEqual(control._colour_sources, sources)
                self.assertEqual(control._colour_drafts, drafts)
                self.assertEqual(control.settings_store.current(), persisted)
                self.assertEqual((control.settings_store.save.call_count,
                                  control.settings_store.save_settings.call_count), saves)

    def test_design_source_only_custom_selection_survives_app_cue_back(self):
        control = self.control
        self.select('design')
        editor = control.custom_colour_editor
        fields = tuple(str(field.stringValue()) for field in editor.fields)
        persisted = copy.deepcopy(control.settings_store.current())
        saves = (control.settings_store.save.call_count, control.settings_store.save_settings.call_count)
        self.assertEqual(control._colour_sources['crossing'], 'named')
        custom = next(cell for value, cell, _words in control.colour_source_select.cells if value == 'custom')
        self.reveal(custom)
        click(custom)
        self.assertEqual(control._colour_sources['crossing'], 'custom')
        self.assertEqual(tuple(str(field.stringValue()) for field in editor.fields), fields)
        drafts = dict(control._colour_drafts)
        self.reveal(control.design_appearance_link.view)
        click(control.design_appearance_link.view)
        self.assertEqual(control.page, 'app')
        self.back_in_settings()
        settle(control.window)
        self.assertEqual(control.page, 'design')
        self.assertEqual(control._colour_sources['crossing'], 'custom')
        self.assertEqual(control.colour_source_select.value, 'custom')
        self.assertEqual(control._colour_drafts, drafts)
        self.reveal(editor.fields[0])
        self.assertEqual(control.settings_store.current(), persisted)
        self.assertEqual((control.settings_store.save.call_count,
                          control.settings_store.save_settings.call_count), saves)

    def test_design_back_preserves_pending_native_field_editor_text(self):
        control = self.control
        self.select('design')
        custom = next(cell for value, cell, _words in control.colour_source_select.cells if value == 'custom')
        self.reveal(custom)
        click(custom)
        field = control.custom_colour_editor.fields[0]
        self.reveal(field)
        self.assertTrue(control.window.makeFirstResponder_(field))
        native_editor = field.currentEditor()
        self.assertIsNotNone(native_editor)
        native_editor.setString_('#12 unfinished')
        self.assertEqual(str(native_editor.string()), '#12 unfinished')
        persisted = copy.deepcopy(control.settings_store.current())
        saves = (control.settings_store.save.call_count, control.settings_store.save_settings.call_count)
        self.reveal(control.design_appearance_link.view)
        click(control.design_appearance_link.view)
        self.assertEqual(control.page, 'app')
        self.back_in_settings()
        settle(control.window)
        self.assertEqual(control.page, 'design')
        self.assertEqual(str(field.stringValue()), '#12 unfinished')
        if field.currentEditor() is not None:
            self.assertEqual(str(field.currentEditor().string()), '#12 unfinished')
        self.assertEqual(control.settings_store.current(), persisted)
        self.assertEqual((control.settings_store.save.call_count,
                          control.settings_store.save_settings.call_count), saves)
        self.assertFalse(control.window.isVisible())

    def test_clean_origin_back_keeps_colour_applied_at_design_destination(self):
        import config
        import settings_store
        control = self.control
        store = control.settings_store
        def save(raw):
            cfg = config.parse_config(raw)
            store._cache = settings_store._merge_config(copy.deepcopy(store._cache), cfg)
            return cfg
        store.save.side_effect = save
        del control._apply_settings
        self.select('overview')
        self.assertFalse(control.custom_colour_editor.navigation_state()['dirty'])
        control.settings_filter.open_destination('design', 'on-screen', moment='crossing')
        self.assertEqual(control.page, 'design')
        control._colour_source_changed('custom')
        editor = control.custom_colour_editor
        editor.mode.value = 'gradient'
        editor.count.value = '2'
        editor.fields[0].setStringValue_('#123456')
        editor.fields[1].setStringValue_('#abcdef')
        editor.angle.setStringValue_('73')
        editor.preview()
        editor.apply()
        control._flush()
        saved_colour = 'custom:73:#123456,#abcdef'
        self.assertEqual(store.current()['crossing']['glow_colour'], saved_colour)
        self.assertFalse(editor.navigation_state()['dirty'])
        persisted = copy.deepcopy(store.current())
        saves = (store.save.call_count, store.save_settings.call_count)
        self.back_in_settings()
        settle(control.window)
        self.assertEqual(control.page, 'overview')
        self.assertEqual(editor.sample.value, saved_colour)
        self.assertEqual(str(editor.fields[0].stringValue()), '#123456')
        self.assertEqual(str(editor.fields[1].stringValue()), '#abcdef')
        self.assertEqual(str(editor.angle.stringValue()), '73')
        self.assertEqual(control._colour_sources['crossing'], 'custom')
        self.assertEqual(store.current(), persisted)
        self.assertEqual((store.save.call_count, store.save_settings.call_count), saves)

    def test_stale_peer_and_map_size_context_never_edit_another_computer(self):
        control = self.control
        control.settings_filter.open_destination('computers', 'paired', peer='removed-peer')
        self.assertIn('no longer available', control.message_label.text)
        peer = control.settings_store.current()['peers'][0]['id']
        state = copy.deepcopy(control.settings_store.current())
        state['peers'][0]['left_out'] = True
        control.settings_store._cache = state
        control.settings_filter.open_destination('crossing', 'map/display-size', peer=peer)
        self.assertEqual(control.display_size_select.indexOfSelectedItem(), -1)
        self.assertFalse(control.display_smaller.enabled)
        self.assertFalse(control.display_larger.enabled)
        self.assertIn('unavailable', control.message_label.text)
        control._refresh_display_size()
        self.assertEqual(control.display_size_select.indexOfSelectedItem(), -1)
        self.assertFalse(control.display_larger.enabled)

    def test_exact_shortcut_reveal_clears_local_filter_and_back_restores_it(self):
        control = self.control
        self.select('app')
        editor = control.app_shortcut_customiser
        editor.search.setStringValue_('close')
        editor.filter()
        recorder = editor.rows['application:quit']['recorder']
        self.assertTrue(recorder.view.isHiddenOrHasHiddenAncestor())
        control.settings_filter.open_destination('app', 'keyboard-shortcuts', shortcut='application:quit')
        self.reveal(recorder.view)
        self.back_in_settings()
        self.assertEqual(str(editor.search.stringValue()), 'close')
        self.assertTrue(recorder.view.isHiddenOrHasHiddenAncestor())

    def test_back_restores_legacy_disclosure_and_saved_deep_link_alias(self):
        control = self.control
        self.select('crossing')
        control.settings_filter.open_destination('crossing', 'desktop-actions/check-destinations', shortcut='desktop:next')
        # page_disclosures holds each page's disclosures under its page key.
        root = next(view for view in control.page_disclosures.get('crossing', ())
                    if control.local_actions_editor.setup_roots['next'].isDescendantOf_(view.feature_body))
        self.reveal(root.feature_button.view)
        if root.feature_body.isHidden():
            click(root.feature_button.view)
        self.assertFalse(root.feature_body.isHidden())
        control.settings_filter.open_destination('advanced', 'animation')
        self.assertEqual(control.page, 'design')
        self.back_in_settings()
        self.assertEqual(control.page, 'crossing')
        self.assertFalse(root.feature_body.isHidden())

    def test_shared_map_link_uses_viewed_peer_and_selected_display(self):
        from core import crossing_state, profiles
        control = self.control
        control.settings_store.save_settings.side_effect = lambda raw: setattr(control.settings_store, '_cache', copy.deepcopy(raw))
        control.controller.book = control.settings_store.book()
        outcome = control._profile_event(crossing_state.set_same_ways, True)
        self.assertIsNotNone(outcome, control.message_label.text)
        self.assertTrue(profiles.same_ways_on(control.settings_store.current()), control.message_label.text)
        peer = control.settings_store.current()['peers'][0]['id']
        self.select('crossing')
        control.crossing_page.show_advanced_edges(True)
        settle(control.window)
        control._atlas_selected(peer)
        self.assertEqual(control.viewed_machine, peer)
        self.assertNotEqual(control.chosen_peer, peer)
        link = next(view for view in walk(control.crossing_page.sections['advanced-zones'].view)
                    if widgets.view_metadata(view).get('settings_destination', (None,))[0] == 'design')
        self.reveal(link)
        display = control.edge_canvas.display
        click(link)
        self.assertEqual(control.page, 'design')
        self.assertEqual(control._design_target[0], peer)
        self.assertEqual(control._navigation_display, display)

    def test_back_restores_manually_selected_map_size_computer(self):
        control = self.control
        self.select('crossing')
        control._display_size_context = None
        control._refresh_display_size()
        own = control.own_id()
        control.display_size_select.selectItemAtIndex_(control._display_size_ids.index(own))
        peer = control.settings_store.current()['peers'][0]['id']
        control.settings_filter.open_destination('computers', 'paired')
        control.settings_filter.open_destination('crossing', 'map/display-size', peer=peer)
        self.back_in_settings()
        self.back_in_settings()
        self.assertEqual(control._display_size_ids[control.display_size_select.indexOfSelectedItem()], own)

    def test_same_page_section_navigation_cancels_switching_recorder(self):
        control = self.control
        self.select('crossing')
        recorder = control.shortcut_customiser.rows['pause']['recorder']
        self.reveal(recorder.view)
        click(recorder.view)
        self.assertIsNotNone(recorder.monitor)
        control.settings_filter.open_destination('crossing', 'desktop-actions/check-destinations')
        self.assertIsNone(recorder.monitor)

    def test_input_recorder_cancels_on_direct_crossing_sidebar_navigation(self):
        control = self.control
        self.select('features')
        disclosure = control.input_disclosures['local-keys']
        self.reveal(disclosure.button.view)
        click(disclosure.button.view)
        self.reveal(control.ignored_recorder.view)
        click(control.ignored_recorder.view)
        self.assertIsNotNone(control.ignored_recorder.monitor)
        self.select('crossing')
        self.assertIsNone(control.ignored_recorder.monitor)

    def test_comparison_child_back_restores_app_origin_focus(self):
        control = self.control
        self.select('app')
        self.reveal(control.parity_button.view)
        control.window.makeFirstResponder_(control.parity_button.view)
        point = control.pages['app'].contentView().bounds().origin.y
        click(control.parity_button.view)
        self.assertEqual(control.page, 'parity')
        click(control.parity_back.view)
        self.assertEqual(control.page, 'app')
        self.assertAlmostEqual(control.pages['app'].contentView().bounds().origin.y, point, delta=1)
        self.assertEqual(control.window.firstResponder(), control.parity_button.view)

    def test_computer_context_link_preserves_unfinished_name(self):
        control = self.control
        self.select('computers')
        token = control.settings_store.current()['peers'][0]['token']
        views = control.panel._rename_views[token]
        self.reveal(views[1])
        click(views[1])
        editor = views[3].currentEditor()
        self.assertIsNotNone(editor)
        editor.selectAll_(None)
        editor.insertText_('Unfinished synthetic name')
        peer = control.settings_store.current()['peers'][0]['id']
        control.settings_filter.open_destination('crossing', 'map', peer=peer)
        self.back_in_settings()
        views = control.panel._rename_views[token]
        self.assertFalse(views[2].isHidden())
        self.assertEqual(str(views[3].stringValue()), 'Unfinished synthetic name')
        self.assertEqual(str(views[3].currentEditor().string()), 'Unfinished synthetic name')

    def test_same_page_back_cancels_desktop_destination_recorder(self):
        control = self.control
        self.select('crossing')
        control.settings_filter.open_destination('crossing', 'desktop-actions/check-destinations', shortcut='desktop:next')
        recorder = control.local_actions_editor.shortcut_controls['next']
        self.reveal(recorder.view)
        click(recorder.view)
        self.assertIsNotNone(recorder.monitor)
        self.back_in_settings()
        self.assertIsNone(recorder.monitor)


if __name__ == '__main__':
    unittest.main()
