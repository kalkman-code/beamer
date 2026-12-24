import os
import json
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
from core.tests.phone_features import phone_features
from core.tests import waiting

RENDER_ROOT = os.environ.get('BEAMER_PAIRUI_RENDERS')
OUT = Path(RENDER_ROOT) if RENDER_ROOT else None


class SettingsSearchTests(unittest.TestCase):
    def test_search_field_edges_match_the_rendered_page_column(self):
        scenes = []
        for width, height in ((640, 540), (1227, 1333)):
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            self.control.windowDidResize_(None)
            settle(self.window)
            field = self.control.settings_filter.fields[0]
            column = self.control.page_bodies["overview"]
            field_rect = field.convertRect_toView_(field.bounds(), self.window.contentView())
            column_rect = column.convertRect_toView_(column.bounds(), self.window.contentView())
            self.assertLessEqual(abs(field_rect.origin.x - column_rect.origin.x), 1,
                                 f"search left edge should match the rendered content column: {field_rect}, {column_rect}")
            self.assertLessEqual(abs(field_rect.origin.x + field_rect.size.width -
                                     column_rect.origin.x - column_rect.size.width), 1,
                                 f"search right edge should match the rendered content column: {field_rect}, {column_rect}")
            rect = lambda item: [round(item.origin.x, 2), round(item.origin.y, 2),
                                 round(item.size.width, 2), round(item.size.height, 2)]
            scenes.append({"id": f"search-{width}x{height}", "containers": [{
                "id": "settings-page", "rect": rect(self.window.contentView().bounds()), "minInset": 0,
                "texts": [{"id": "search-field", "rect": rect(field_rect), "group": "content-column"},
                          {"id": "page-content", "rect": rect(column_rect), "group": "content-column"}],
            }]})
            if OUT:
                OUT.mkdir(parents=True, exist_ok=True)
                (OUT / f"settings-search-{width}x{height}.png").write_bytes(capture(self.window.contentView()))
        if OUT:
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (OUT / "settings-search-geometry.json").write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2) + "\n")

    def test_input_mode_search_keeps_mounted_heading_visible(self):
        self.window.setFrame_display_(((100000, 100000), (900, 640)), False)
        self.control.windowDidResize_(None)
        search = self.control.settings_filter
        entry = next(item for item in search.entries() if item.page == 'features' and item.key == 'input-mode')
        search.open_result(entry)
        settle(self.window)
        heading = self.control.input_panels['sending'].heading
        self.assertIs(search.highlighted[0], heading)
        self.assertTrue(AppKit.NSContainsRect(heading.visibleRect(), heading.bounds()))

    def test_unpaired_mobile_search_does_not_offer_unavailable_controls(self):
        self.assertFalse(self.control.mobile_workbench.mobile_unlocked)
        keys = {entry.key for entry in self.control.settings_filter.entries() if entry.page == 'mobile'}
        self.assertIn('phones', keys)
        self.assertNotIn('phone-zone', keys)
        self.assertNotIn('shortcuts', keys)

    def test_mobile_overview_marks_the_retained_setting_not_a_private_control_child(self):
        from core import overview
        search = self.control.settings_filter
        entry = overview.target(search.entries(), 'mobile')
        button = self.control.mobile_workbench.pair_button.view
        target = search.targets[(entry.page, entry.key)][0]
        self.assertTrue(target is button or button.isDescendantOf_(target), type(target).__name__)
        search.open_result(entry)
        settle(self.window)
        marked = search.highlighted[0]
        parent = marked.superview()
        while parent is not None:
            self.assertNotIsInstance(parent, AppKit.NSControl)
            parent = parent.superview()
        self.assertTrue(AppKit.NSContainsRect(marked.visibleRect(), marked.bounds()))

    def setUp(self):
        self.enterContext(phone_features())
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window
        self.control._select_page('overview')

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()

    def wait_for_query(self, text):
        search = self.control.settings_filter
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while search._query_timer is not None and time.monotonic() < deadline:
            # Advance the scheduled search without flushing unrelated deferred AppKit draws.
            search._query_timer.fire()
            settle(self.window)
        self.assertIsNone(search._query_timer)
        self.assertEqual(search.query, text)

    def test_typing_does_not_scan_settings_in_key_dispatch(self):
        import settings_filter

        search = self.control.settings_filter
        for page in ('overview', 'computers'):
            with self.subTest(page=page):
                self.control._select_page(page)
                search.focus()
                field = search.active_field()
                with patch.object(settings_filter, 'walk', wraps=settings_filter.walk) as walk:
                    for char, code in (('w', 13), ('a', 0), ('k', 40), ('e', 14)):
                        event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.window.windowNumber(),
                            None, char, char, False, code)
                        field.currentEditor().keyDown_(event)
                    self.assertEqual(walk.call_count, 0)
                self.assertEqual(field.currentEditor().string(), 'wake')
                self.wait_for_query('wake')
                self.assertEqual(search.matches[0].page, 'computers')
                if page == 'computers':
                    self.assertTrue(all(entry.page == page for entry in search.matches))

    def test_pending_search_blocks_stale_results_and_stops_on_window_close(self):
        search = self.control.settings_filter
        overview = self.control.pages['overview']
        search.set_query('clipboard')
        self.assertTrue(overview.isHidden())
        self.assertEqual(overview.window(), self.window)
        stale = search.buttons[0]
        search.queue_query('wake')
        self.assertFalse(stale.accessibilityPerformPress())
        self.assertEqual(self.control.page, 'overview')
        self.assertTrue(search.result_command('insertNewline:'))
        self.window.close()
        self.wait_for_query('')
        self.assertEqual(self.control.page, 'overview')
        self.assertFalse(overview.isHidden())
        self.assertIn(overview, self.control.page_host.arrangedSubviews())

    def test_render_matrix(self):
        if OUT is not None:
            OUT.mkdir(parents=True, exist_ok=True)
        phase = os.environ.get('BEAMER_SEARCH_PHASE', 'after')
        minimum = self.window.minSize()
        for appearance in ('dark', 'light'):
            for size, dimensions in (('normal', (900, 700)), ('minimum', minimum)):
                self.control._apply_appearance(appearance)
                self.window.setFrame_display_(((100000, 100000), dimensions), False)
                self.control._select_page('computers')
                if phase == 'after':
                    search = self.control.settings_filter
                    self.control._select_page('overview')
                    search.set_query('wake')
                    self.assertTrue(search.matches)
                    self.assertFalse(search.active_field().isHiddenOrHasHiddenAncestor())
                settle(self.window)
                sidebar = self.control.sidebar
                footer = sidebar.footer_words.view.superview()
                footer_rect = footer.convertRect_toView_(footer.bounds(), sidebar.view)
                self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), footer_rect), footer_rect)
                header = sidebar.header.convertRect_toView_(sidebar.header.bounds(), sidebar.view)
                self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), header), header)
                captions = sidebar.word.view, sidebar.footer_words.view
                if sidebar.collapsed:
                    self.assertTrue(all(label.isHiddenOrHasHiddenAncestor() for label in captions))
                    self.assertFalse(sidebar.footer_icon.isHiddenOrHasHiddenAncestor())
                else:
                    for label in captions:
                        rect = label.convertRect_toView_(label.bounds(), sidebar.view)
                        self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), rect), rect)
                        self.assertGreater(rect.size.height, 8, rect)
                        self.assertGreater(rect.size.width, 20, rect)
                        self.assertFalse(label.isHiddenOrHasHiddenAncestor())
                visible_rows = 0
                for _name, row, *_ in sidebar.rows.values():
                    visible = row.visibleRect()
                    if AppKit.NSIsEmptyRect(visible):
                        continue
                    visible_rows += 1
                    rect = row.convertRect_toView_(visible, sidebar.view)
                    self.assertFalse(AppKit.NSIntersectsRect(rect, footer_rect), (appearance, size, rect, footer_rect))
                self.assertGreater(visible_rows, 0, (appearance, size))
                if OUT is not None:
                    (OUT / f'mac-{phase}-{size}-{appearance}.png').write_bytes(capture(self.window.contentView()))
                if phase == 'after':
                    search.open_result(search.matches[0])
                    self.assertEqual(self.control.page, 'computers')
                    self.assertFalse(self.control.wake_state.view.isHiddenOrHasHiddenAncestor())
                    search.set_query('')

    def test_filter_shortcut_and_escape(self):
        search = self.control.settings_filter
        event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), AppKit.NSEventModifierFlagCommand,
            0, self.window.windowNumber(), None, 'f', 'f', False, 3)
        self.assertTrue(self.window.performKeyEquivalent_(event))
        self.assertIsNotNone(search.active_field().currentEditor())
        self.assertEqual(search.active_field().accessibilityLabel(), 'Search all settings')
        for character, code in (('w', 13), ('a', 0), ('k', 40), ('e', 14)):
            typed = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.window.windowNumber(), None,
                character, character, False, code)
            search.active_field().currentEditor().keyDown_(typed)
        enter = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.window.windowNumber(), None, '\r', '\r', False, 36)
        search.active_field().currentEditor().keyDown_(enter)
        self.wait_for_query('')
        self.assertEqual(self.control.page, 'computers')
        for query in ('Clipboard', 'Shake', 'Wake-on-LAN', 'ctrl+alt+shift+h'):
            self.control._select_page('overview')
            search.set_query(query)
            self.assertTrue(search.matches, query)
            search.open_result(search.matches[0])
        self.control._select_page('overview')
        search.set_query('no-such-setting-xyz')
        self.assertFalse(search.matches)
        self.assertIn('No settings match', search.status.text)
        search.cancel()
        self.assertEqual(search.query, '')
        self.assertFalse(self.control.pages[self.control.page].isHidden())

    def test_resize_keeps_filter_editing_and_selection(self):
        search = self.control.settings_filter
        self.window.setFrame_display_(((100000, 100000), (900, 700)), False)
        settle(self.window)
        search.focus()
        self.control._select_page('overview')
        search.set_query('wake')
        search.active_field().currentEditor().setSelectedRange_((2, 1))
        for dimensions in ((480, 300), (900, 700)):
            self.window.setFrame_display_(((100000, 100000), dimensions), False)
            settle(self.window)
            editor = search.active_field().currentEditor()
            self.assertIsNotNone(editor)
            self.assertEqual(tuple(editor.selectedRange()), (2, 1))
            self.assertEqual(search.query, 'wake')
        event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.window.windowNumber(), None,
            'x', 'x', False, 7)
        editor.keyDown_(event)
        self.assertEqual(editor.string(), 'waxe')
        self.wait_for_query('waxe')

    def test_search_reveals_and_focuses_section_controls(self):
        from settings_filter import walk
        search = self.control.settings_filter
        self.window.setFrame_display_(((100000, 100000), (480, 300)), False)
        settle(self.window)
        sections = [(page, key, section) for page, ledger in self.control.capability_ledgers.items()
                    for key, section in ledger.sections.items()]
        sections += [(page, section.key, section) for page, values in self.control.page_sections.items()
                     for section in values]
        sections += [('design', section.key, section) for section in self.control.design_sections]
        checked = 0
        for page, key, section in sections:
            with self.subTest(page=page, key=key):
                if page == 'mobile' and section.view.isHidden():
                    self.assertFalse(any(entry.page == page and entry.key == key for entry in search.entries()))
                    continue
                self.control._select_page('parity' if page == 'parity' else 'overview')
                search.set_query(section.row.title.text)
                entry = next(entry for entry in search.matches if entry.page == page and entry.key == key)
                search.open_result(entry)
                settle(self.window)
                target = section.inline_control or section.content
                if not any(view.acceptsFirstResponder() and not view.isHiddenOrHasHiddenAncestor()
                           for view in walk(target)):
                    continue
                responder = self.window.firstResponder()
                field = responder.delegate() if isinstance(responder, AppKit.NSTextView) else responder
                self.assertTrue(field == target or field.isDescendantOf_(target), repr(field))
                rect = field.convertRect_toView_(field.bounds(), target)
                self.assertTrue(AppKit.NSIntersectsRect(rect, target.visibleRect()), (page, key, rect))
                checked += 1
        self.assertGreaterEqual(checked, 12)

    def test_each_shortcut_opens_by_keyboard_and_preserves_crossing_stage(self):
        search = self.control.settings_filter
        crossing = self.control.shortcut_customiser.rows
        application = self.control.app_shortcut_customiser.rows
        recorders = {'switch': self.control.key_recorder, 'home': self.control.home_chord}
        for key, row in {**crossing, **application}.items():
            self.control._select_page('overview')
            search.set_query(row['entry'].title)
            index = next(i for i, entry in enumerate(search.matches) if entry.key == 'shortcut:' + key)
            button = search.buttons[index]
            self.window.makeFirstResponder_(button)
            event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, self.window.windowNumber(), None, '\r', '\r', False, 36)
            button.keyDown_(event)
            settle(self.window)
            self.assertEqual(search.query, '')
            latest_row = (application if key in application else crossing)[key]
            recorder = recorders.get(key, latest_row['recorder'])
            self.assertFalse(recorder.view.isHiddenOrHasHiddenAncestor(), key)
            if key in crossing:
                self.assertEqual(self.control.page, 'crossing')
                self.assertFalse(self.control.crossing_stage_host.isHidden(), key)
            else:
                self.assertEqual(self.control.page, 'app')

    def test_design_style_labels_remain_findable_without_changing_design(self):
        search = self.control.settings_filter
        library = self.control.glow_style_select
        before = library.value
        self.control._select_page('overview')
        search.set_query(library.entries[-1][1])
        entry = next(entry for entry in search.matches if entry.page == 'design' and entry.key == 'styles')
        search.open_result(entry)
        self.assertTrue(library.cells)
        self.assertFalse(library.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(library.value, before)

    def test_every_section_label_is_indexed_and_section_opens(self):
        from core.settings_catalogue import search_settings
        from mac_app.tests.test_mobile_page import paired_settings
        # This exhaustive journey includes phone-only sections; the unpaired journey hides them.
        self.control.settings_store._cache['peers'].extend(paired_settings()['peers'])
        self.control.mobile_workbench.refresh()
        self.assertTrue(self.control.mobile_workbench.mobile_unlocked)
        search = self.control.settings_filter
        entries = search.entries()
        sections = [(page, section.key, section) for page, values in self.control.page_sections.items()
                    for section in values]
        sections += [('design', section.key, section) for section in self.control.design_sections]
        sections += [(page, key, section) for page, ledger in self.control.capability_ledgers.items()
                     for key, section in ledger.sections.items()]
        label_count = 0
        def walk(view):
            yield view
            for child in view.subviews():
                yield from walk(child)
        for page, key, section in sections:
            entries = search.entries()
            if page == 'mobile' and section.view.isHidden():
                self.assertFalse(any(entry.page == page and entry.key == key for entry in entries))
                continue
            for root in (section.view, section.content):
                for child in walk(root):
                    if isinstance(child, AppKit.NSTextField) and not child.isEditable():
                        text = str(child.stringValue())
                        if any(character.isalnum() for character in text):
                            self.assertTrue(search_settings(entries, text), (page, key, text))
                            label_count += 1
            self.control._select_page('parity' if page == 'parity' else 'overview')
            search.set_query(section.row.title.text)
            index = next(i for i, entry in enumerate(search.matches) if entry.page == page and entry.key == key)
            self.assertTrue(search.buttons[index].accessibilityPerformPress())
            settle(self.window)
            if page == 'app' or (page, key) in (('mobile', 'phones'), ('audio', 'routing-status')):
                # These duplicate headings are hidden; the retained settings body stays visible.
                self.assertFalse(section.content.isHiddenOrHasHiddenAncestor(), (page, key))
            else:
                self.assertFalse(section.row.view.isHiddenOrHasHiddenAncestor(), (page, key))
        print(f'Mac: {len(sections)} sections opened with accessibility press; {label_count} native labels searchable')
