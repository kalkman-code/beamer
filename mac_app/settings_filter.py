"""Native Settings search over retained pages, disclosures and shortcut records."""

import copy
from functools import lru_cache
from time import perf_counter

import AppKit
import objc
import Quartz
from Foundation import NSTimer

from core.i18n import tr, trn
from core.settings_catalogue import SearchEntry, search_settings
from core import feature_flags, shortcut_customiser, overview
import closed_rows
import motion
import pages
import theme
import tokens
import widgets

HIGHLIGHT_HOLD_SECONDS = 1.5
HIGHLIGHT_FADE_SECONDS = 0.35


@lru_cache(maxsize=None)
def _view_kind(cls):
    if issubclass(cls, AppKit.NSTextField):
        return 'text'
    if issubclass(cls, AppKit.NSPopUpButton):
        return 'pop-up'
    if issubclass(cls, AppKit.NSButton):
        return 'button'
    return 'control' if issubclass(cls, AppKit.NSControl) else 'view'


def band_inset(target):
    """How far the jump band grows past the text on each side: the card inset, less what any
    clipping ancestor leaves, so a band at a page or card edge is never cut off."""
    inset = tokens.CARD_PADDING
    view = target.superview()
    while view is not None:
        layer = view.layer()
        if isinstance(view, AppKit.NSClipView) or layer is not None and layer.masksToBounds():
            edge = target.convertRect_toView_(target.bounds(), view)
            frame = view.bounds()
            inset = min(inset, max(0, edge.origin.x - frame.origin.x),
                        max(0, frame.origin.x + frame.size.width - edge.origin.x - edge.size.width))
        view = view.superview()
    return inset


def walk(root):
    pending = [root]
    while pending:
        view = pending.pop()
        yield view
        if _view_kind(type(view)) == 'view':
            pending.extend(reversed(closed_rows.subviews(view)))


def _label_steps(root):
    result = []
    for view in walk(root):
        kind = _view_kind(type(view))
        if kind == 'text' and not view.isEditable():
            result.append(str(view.stringValue()))
        elif kind in ('button', 'pop-up'):
            result.append(str(view.attributedTitle().string() or view.title()))
        accessibility_label = view.accessibilityLabel()
        if accessibility_label:
            result.append(str(accessibility_label))
        if kind == 'pop-up':
            result.extend(str(title) for title in view.itemTitles())
        yield
    return tuple(text for text in result if text)


def _finish(steps):
    try:
        while True:
            next(steps)
    except StopIteration as done:
        return done.value


def labels(root):
    return _finish(_label_steps(root))


def hidden_inside(view, root):
    while view is not None and view != root:
        if view.isHidden():
            return True
        view = view.superview()
    return False


class _SettingsFilterDelegate(AppKit.NSObject):
    def controlTextDidBeginEditing_(self, _notification):
        self.owner.cancel_recorders()

    def controlTextDidChange_(self, notification):
        self.owner.queue_query(str(notification.object().stringValue()))

    def control_textView_doCommandBySelector_(self, control, text_view, selector):
        name = selector.decode() if isinstance(selector, bytes) else str(selector)
        if name == 'cancelOperation:':
            self.owner.cancel()
            return True
        if name in ('insertNewline:', 'moveDown:'):
            return self.owner.result_command(name)
        return False


class _SettingsResultButton(widgets.Pressable):
    def becomeFirstResponder(self):
        accepted = objc.super(_SettingsResultButton, self).becomeFirstResponder()
        self.scrollRectToVisible_(self.bounds())
        return accepted

    def keyDown_(self, event):
        direction = {AppKit.NSDownArrowFunctionKey: 1, AppKit.NSUpArrowFunctionKey: -1}.get(
            event.charactersIgnoringModifiers())
        if direction is not None:
            buttons = self.search_owner.buttons
            index = buttons.index(self) + direction
            if index < 0:
                self.search_owner.focus()
            elif index < len(buttons):
                self.window().makeFirstResponder_(buttons[index])
            return
        objc.super(_SettingsResultButton, self).keyDown_(event)


class SettingsFilter:
    def __init__(self, window, pane):
        self.window = window
        self.query = ''
        self.matches = []
        self.targets = {}
        self.buttons = []
        self.hidden_views = []
        self._query_timer = self._query_work = self._queued_text = self._queued_command = None
        self.fields = []
        self.holders = []
        self.mounts = []
        self.delegate = _SettingsFilterDelegate.alloc().init()
        self.delegate.owner = self
        self.scope = 'overview'
        self.highlighted = None
        self.history = []
        for parent, index in ((pane, 0),):
            holder = widgets.box()
            field = AppKit.NSSearchField.alloc().init()
            field.setTranslatesAutoresizingMaskIntoConstraints_(False)
            field.setPlaceholderString_(tr('Filter settings'))
            field.setAccessibilityLabel_(tr('Filter settings'))
            field.setAccessibilityHelp_(tr('Search all settings and shortcuts. Down selects results; Return opens; Esc clears.'))
            field.setDelegate_(self.delegate)
            field.setSendsSearchStringImmediately_(True)
            line = widgets.stack(False, spacing=8)
            widgets.add(line, field)
            holder.addSubview_(line)
            self.line_width = line.widthAnchor().constraintEqualToConstant_(tokens.PAGE_CONTENT_MAX)
            self.line_centre = line.centerXAnchor().constraintEqualToAnchor_(holder.centerXAnchor())
            self.line_leading = line.leadingAnchor().constraintEqualToAnchor_constant_(
                holder.leadingAnchor(), tokens.GROUPED["column_inset"])
            AppKit.NSLayoutConstraint.activateConstraints_([
                line.topAnchor().constraintEqualToAnchor_constant_(holder.topAnchor(), 8),
                line.bottomAnchor().constraintEqualToAnchor_constant_(holder.bottomAnchor(), -8),
                self.line_centre,
                self.line_width,
            ])
            field.heightAnchor().constraintEqualToConstant_(28).setActive_(True)
            parent.insertArrangedSubview_atIndex_(holder, index)
            width = holder.widthAnchor().constraintEqualToAnchor_(parent.widthAnchor())
            width.setPriority_(480)
            width.setActive_(True)
            self.holder_max = holder.widthAnchor().constraintLessThanOrEqualToConstant_(tokens.PAGE_CONTENT_MAX)
            self.holder_max.setActive_(True)
            holder.centerXAnchor().constraintEqualToAnchor_(parent.centerXAnchor()).setActive_(True)
            self.mounts.append((parent, index, width))
            self.fields.append(field)
            self.holders.append(holder)
        self.body = widgets.stack(spacing=8)
        self.status = widgets.Label('', theme.TYPE['body'], weight=600, wrap=True)
        widgets.add(self.body, self.status.view)
        self.rows = widgets.stack(spacing=8)
        widgets.add(self.body, self.rows)
        document = widgets.box(cls=widgets._Flipped)
        document.addSubview_(self.body)
        widgets.pin(self.body, document, (16, 16, 16, 16))
        self.results = AppKit.NSScrollView.alloc().init()
        self.results.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.results.setHasVerticalScroller_(True)
        self.results.setDrawsBackground_(False)
        self.results.setDocumentView_(document)
        document.widthAnchor().constraintEqualToAnchor_(self.results.contentView().widthAnchor()).setActive_(True)
        self.results.setHidden_(True)
        widgets.add(window.page_host, self.results)
        self.resize(window.window.contentView().logical_size().width)

    def resize(self, width):
        compact = width < 480
        sidebar = self.window._sidebar_width_at(width)
        page_width = width - (0 if compact else sidebar + 1)
        grouped = self.scope in getattr(self.window, "grouped_pages", ())
        inset = 2 * (tokens.GROUPED["column_inset"] if grouped else
                     tokens.PAGE_INSET if page_width >= 640 else tokens.CARD_PADDING)
        maximum = (tokens.CROSSING_CONTENT_MAX if self.scope == "crossing" else
                   page_width if self.scope == "overview" else tokens.PAGE_CONTENT_MAX)
        self.holder_max.setConstant_(maximum)
        self.line_leading.setActive_(False)
        self.line_centre.setActive_(True)
        self.line_width.setConstant_(min(maximum, max(0, page_width - inset)))

    def page_changed(self, page):
        self.scope = page
        width = self.window.window.contentView().logical_size().width
        if width:
            self.resize(width)
        title = tr(overview.GLOBAL_SEARCH if page == 'overview' else overview.PAGE_SEARCH)
        self.fields[0].setPlaceholderString_(title)
        self.fields[0].setAccessibilityLabel_(title)
        self.fields[0].setAccessibilityHelp_(title)
        self.clear_highlight()

    def clear_highlight(self):
        if self.highlighted is not None:
            _target, ring, timer = self.highlighted
            if timer is not None:
                timer.invalidate()
            ring.removeFromSuperlayer()
            self.highlighted = None

    def active_field(self):
        return self.fields[0]

    def focus(self):
        self.cancel_recorders()
        self.window.window.makeFirstResponder_(self.active_field())
        self.active_field().selectText_(None)

    def cancel_recorders(self):
        for key in ('crossing-ways', 'shortcut', 'home-shortcut', 'local-keys', 'desktop-shortcuts'):
            self.window._deactivate_capability('crossing' if key != 'local-keys' else 'features', key)
        if hasattr(self.window, 'app_shortcut_customiser'):
            self.window.app_shortcut_customiser.cancel()

    def entries(self):
        entries, self.targets = _finish(self._entry_steps(include_comparison=True))
        return entries

    def _entry_steps(self, scope=None, *, include_comparison=False):
        result, targets = [], {}
        order = (*pages.KEYS, 'parity')
        keys = order if include_comparison else pages.KEYS
        keys = tuple(page for page in (keys if scope is None else (scope,)) if page != 'overview' and page in order)
        missing = tuple(page for page in keys if page not in self.window.pages)
        # Native labels reflect current settings and peers. Keep new pages off-window and yield
        # between builders so clearing the query can stop the remaining work.
        for page in missing:
            while self.window._step_page(page):
                yield
        if missing:
            self.window.refresh()
        self.window.page_deck.finish_entering()
        for page in keys:
            entries, destinations = yield from self._page_entries(page, order.index(page))
            result.extend(entries)
            targets.update(destinations)
        return result, targets

    def _page_entries(self, page, root_number):
        control = self.window
        # A setting is found, and then revealed, by where it stands among the views around it.
        for _ in closed_rows.bring_back_steps(control.pages[page]):
            yield
        if page in ('computers', 'mobile') and (control.panel._rows_key is None or control.panel._rows_deferred):
            control.panel.refresh(force_rows=True)
        # The views themselves: a proxy's id() is free for another view as soon as the walk moves on,
        # and up to fifty labels came and went between searches.
        result, targets, covered = [], {}, set()

        def add(key, title, summary, root, section=None, ledger=None, extra=()):
            root_labels = yield from _label_steps(root)
            section_labels = (yield from _label_steps(section.content)) if section else ()
            result.append(SearchEntry(page, key, title, summary, (*root_labels, *section_labels, *extra)))
            targets[(page, key)] = (root, section, ledger)
            for node in (root,) if section is None else (root, section.content):
                for view in walk(node):
                    covered.add(view)
                    yield

        ledger = control.capability_ledgers.get(page)
        if ledger is not None:
            for key, section in ledger.sections.items():
                yield from add(key, section.row.title.text, section.row.summary.text, section.view, section, ledger)
        sections = control.design_sections if page == 'design' else control.page_sections.get(page, ())
        for section in sections:
            if page == 'mobile' and section.view.isHidden():
                continue
            yield from add(section.key, section.row.title.text, section.row.summary.text, section.view, section)
        if page == 'design':
            for key, (title, root) in control.grouped_design_anchors.items():
                extra = (tuple(text for library in (control.glow_style_select, control.switch_style_select)
                               for _key, name, detail in library.entries for text in (name, detail))
                         if key == 'styles' else ())
                yield from add(key, title, '', root, extra=extra)
        if page == 'crossing':
            edges = control.crossing_page.advanced_edges_row.view
            if not edges.isHidden():
                yield from add('advanced-edges', tr('Advanced edges'), '', edges)
            for key, section in control.crossing_page.sections.items():
                if not section.view.isHidden():
                    yield from add('crossing:' + key, section.heading.text, '', section.view)
        if page in ('crossing', 'app'):
            editor = control.shortcut_customiser if page == 'crossing' else control.app_shortcut_customiser
            editor.refresh()
            for entry in shortcut_customiser.entries(editor.snapshot(), 'mac'):
                key = entry.key
                if key.startswith('application:') != (page == 'app'):
                    continue
                if key.startswith(('desktop:', 'numbered:', 'action:')) and not feature_flags.BEAM_ENABLED:
                    continue
                if key == 'switch':
                    root = control.key_recorder.view
                elif key == 'home':
                    root = control.home_chord.view
                elif key.startswith('desktop:'):
                    root = control.local_actions_editor.setup_roots[key.split(':', 1)[1]]
                elif key.startswith('numbered:'):
                    root = control.local_actions_editor.setup_roots['numbered']
                elif key.startswith('action:'):
                    root = control.local_actions_editor.module.view
                else:
                    root = editor.rows[key]['view']
                yield from add('shortcut:' + key, entry.title, entry.group, root,
                               extra=(entry.value, ' + '.join(shortcut_customiser.keycaps(entry.value, 'mac'))))
        roots = [control.page_bodies[page]]
        if page == 'design':
            roots.append(control.design_stage_host)
        if page == 'crossing':
            roots.append(control.crossing_stage_host)
        for offset, body in enumerate(roots):
            for number, view in enumerate(walk(body)):
                yield
                kind = _view_kind(type(view))
                if view in covered or kind not in ('text', 'button', 'pop-up'):
                    continue
                if hidden_inside(view, body):
                    continue
                text = (str(view.accessibilityLabel() or '') if kind == 'text' and view.isEditable()
                        else str(view.stringValue()) if kind == 'text'
                        else str(view.attributedTitle().string() or view.title()))
                if text:
                    yield from add(f'label:{root_number}:{offset}:{number}', text, '', view)
        return result, targets

    def has_query(self):
        return bool(self.query or self._queued_text is not None)

    def has_pending_query(self):
        return self._query_work is not None

    def queue_query(self, text):
        if not text.strip() and self._query_work is not None:
            self.set_query(text)
            return
        self._queued_text = text
        self._queued_command = None
        if self._query_timer is None:
            self._set_results_enabled(False)
            self._query_work = self._queued_search()
            self._query_timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
                .001, True, self._advance_query)

    def _cancel_query_work(self):
        if self._query_timer is not None:
            self._query_timer.invalidate()
            self._set_results_enabled(True)
        self._query_timer = self._query_work = self._queued_text = self._queued_command = None

    def cancel_pending_query(self):
        if self._query_timer is not None:
            self.set_query('', restore_page=False)

    def _set_results_enabled(self, enabled):
        self.body.setAlphaValue_(1.0 if enabled else .45)
        for button in self.buttons:
            button.enabled = enabled

    def _advance_query(self, _timer):
        # AppKit views must be read and updated on the main thread. Yield to input and painting.
        deadline = perf_counter() + .008
        try:
            while perf_counter() < deadline:
                next(self._query_work)
        except StopIteration:
            command = self._queued_command
            cleared = not self._queued_text.strip()
            self._cancel_query_work()
            if cleared:
                self.window._select_page(self.window.page)
            elif command is not None:
                self.result_command(command)

    def _queued_search(self):
        entries = None
        while True:
            if entries is None and self._queued_text.strip():
                entries = yield from self._entry_steps(self._page_scope())
            text = self._queued_text
            for _ in self._query_steps(text, restore_page=False, entries=entries):
                yield
                if self._queued_text != text:
                    break
            else:
                return

    def result_command(self, command):
        if self._query_work is not None:
            self._queued_command = command
            return True
        if command == 'insertNewline:' and self.matches:
            self.open_result(self.matches[0])
            return True
        if command == 'moveDown:' and self.buttons:
            self.window.window.makeFirstResponder_(self.buttons[0])
            return True
        return False

    def set_query(self, text, *, restore_page=True):
        self._cancel_query_work()
        _finish(self._query_steps(text, restore_page=restore_page))

    def _page_scope(self):
        return None if self.scope == 'overview' else self.scope

    def _query_steps(self, text, *, restore_page=True, entries=None):
        if text.strip() and not self.query.strip():
            self.hidden_views = [(view, view.isHidden()) for view in self.window.page_host.arrangedSubviews()
                                 if view != self.results]
        self.query = text
        for field in self.fields:
            if str(field.stringValue()) != text:
                field.setStringValue_(text)
        for child in list(self.rows.arrangedSubviews()):
            self.rows.removeArrangedSubview_(child)
            child.removeFromSuperview()
            yield
        self.buttons = []
        if not text.strip():
            self.matches = []
            self.results.setHidden_(True)
            page_keys = {view: key for key, view in self.window.pages.items()}
            for view, hidden in self.hidden_views:
                if not hidden and view in page_keys:
                    view.setAppearance_(None)
                    self.window.page_deck.show(page_keys[view], view)
                    continue
                view.setHidden_(hidden)
            self.hidden_views = []
            if restore_page:
                self.window._select_page(self.window.page)
            return
        if entries is None:
            entries = yield from self._entry_steps(self._page_scope())
        entries, self.targets = entries
        if self.scope == 'overview':
            # Comparison text describes settings; their editable owners are the global results.
            entries = [entry for entry in entries if entry.page != 'parity']
        self.matches = search_settings(entries, text)
        self.status.set(trn('{count} matching setting', '{count} matching settings', len(self.matches)).format(count=len(self.matches)) if self.matches
                        else tr('No settings match. Try another word or clear the filter.'))
        for entry in self.matches:
            button = widgets.pressable(lambda entry=entry: self.open_result(entry), fill='panel', cls=_SettingsResultButton)
            button.search_owner = self
            button.enabled = self._query_work is None
            column = widgets.stack(spacing=4)
            widgets.add(column, widgets.Label(entry.title, theme.TYPE['body'], weight=600, wrap=True).view)
            page = self.window.sidebar.rows.get(entry.page, (tr('App'),))[0]
            detail = page + (' · ' + entry.summary if entry.summary else '')
            widgets.add(column, widgets.Label(detail, theme.TYPE['small'], ink='ink_2', wrap=True).view)
            button.addSubview_(column)
            widgets.pin(column, button, (12, 12, 12, 12))
            button.setAccessibilityLabel_(entry.title + ', ' + detail)
            button.setAccessibilityHelp_(tr('Open this setting'))
            widgets.add(self.rows, button)
            self.buttons.append(button)
            yield
        page_keys = {view: key for key, view in self.window.pages.items()}
        for view in self.window.page_host.arrangedSubviews():
            if view in page_keys:
                view.setAppearance_(self.window.window.appearance())
                self.window.page_deck.hide(page_keys[view])
                continue
            view.setHidden_(view != self.results)
        self.results.setHidden_(False)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        self.results.contentView().scrollToPoint_((0, 0))
        self.results.reflectScrolledClipView_(self.results.contentView())
        if self.active_field().currentEditor() is not None:
            AppKit.NSAccessibilityPostNotificationWithUserInfo(
                self.active_field(), AppKit.NSAccessibilityAnnouncementRequestedNotification,
                {AppKit.NSAccessibilityAnnouncementKey: self.status.text,
                 AppKit.NSAccessibilityPriorityKey: AppKit.NSAccessibilityPriorityMedium})

    def cancel(self):
        self.set_query('')
        self.focus()

    def remember_origin(self):
        control = self.window
        scroll = control.pages[control.page]
        point = scroll.contentView().bounds().origin
        responder = control.window.firstResponder()
        state = dict(page=control.page, query=self.query, scroll=(point.x, point.y), focus=responder,
            result_scroll=self.results.contentView().bounds().origin.y,
            directions=set(control.panel.directions_open),
            name_drafts=control.panel.navigation_drafts() if 'computers' in control.pages else {},
            focus_destination=widgets.view_metadata(responder).get('settings_destination'),
            result_index=next((index for index, button in enumerate(self.buttons) if button == responder), None),
            local_filters=[(editor, str(editor.search.stringValue())) for editor in (
                getattr(control, 'shortcut_customiser', None), getattr(control, 'app_shortcut_customiser', None))
                if editor is not None],
            legacy_disclosures=[(view, not view.feature_body.isHidden())
                                for group in control.page_disclosures.values() for view in group],
            disclosures=[(row, row.is_open) for group in control.grouped_disclosures.values() for row in group])
        if 'crossing' in control.pages:
            index = control.display_size_select.indexOfSelectedItem()
            state.update(extras=control.crossing_page.showing_extras,
                advanced_edges=getattr(control.crossing_page, 'showing_advanced_edges', False),
                arranging=control.crossing_page.arranging,
                chosen_peer=control.chosen_peer, viewed_machine=control.viewed_machine,
                action_draft=control.local_actions_editor.navigation_state(),
                earlier_open=not control.earlier_host.isHidden(),
                display_context=getattr(control, '_display_size_context', None),
                map_display=getattr(control, '_zone_display_id', ''),
                map_selection=(control.edge_canvas.selected_zone, copy.deepcopy(control.edge_canvas.selected_part),
                               getattr(control, '_edge_selected_feature', None)),
                size_selected=control._display_size_ids[index] if 0 <= index < len(control._display_size_ids) else None)
        if 'design' in control.pages:
            state.update(moment=control.style_for_select.value, design_target=control.design_target_select.value,
                colour_forms=[editor.navigation_state(source=control._colour_sources.get(moment),
                                                      draft=control._colour_drafts.get(moment))
                              for moment, editor in zip(('crossing', 'switch'),
                                  (control.custom_colour_editor, control.shortcut_custom_colour_editor))],
                colour_sources=dict(control._colour_sources), colour_drafts=dict(control._colour_drafts))
        self.history.append(state)

    def forget_origins(self):
        self.history.clear()

    def back(self):
        if not self.history:
            return
        self.cancel_recorders()
        state = self.history.pop()
        control = self.window
        self.set_query('', restore_page=False)
        control._select_page(state['page'])
        if 'map_selection' in state:
            control.chosen_peer, control.viewed_machine = state['chosen_peer'], state['viewed_machine']
            control._zone_display_id = state['map_display']
            control._display_size_context = state['display_context']
            if state['page'] == 'crossing':
                control._load_ways()
                control._show_arrangement()
                control.edge_canvas.selected_zone, control.edge_canvas.selected_part, control._edge_selected_feature = state['map_selection']
                control._refresh_edge_selection(control.settings_store.current())
            control.local_actions_editor.restore_navigation_state(state['action_draft'])
            if state['size_selected'] in control._display_size_ids:
                control.display_size_select.selectItemAtIndex_(control._display_size_ids.index(state['size_selected']))
            elif state['size_selected'] is not None:
                control._display_size_context = state['size_selected']
            control._refresh_display_size()
        if 'colour_forms' in state:
            control.style_for_select.value = state['moment']
            control._design_moment_changed(state['moment'])
            control.design_target_select.value = state['design_target']
            control._design_target_changed(state['design_target'])
            for moment, editor, form in zip(('crossing', 'switch'),
                    (control.custom_colour_editor, control.shortcut_custom_colour_editor), state['colour_forms']):
                if form['dirty'] or form['source_changed'] or form['draft_changed']:
                    editor.restore_navigation_state(form)
                    control._colour_sources[moment] = state['colour_sources'][moment]
                    if moment in state['colour_drafts']:
                        control._colour_drafts[moment] = state['colour_drafts'][moment]
                    else:
                        control._colour_drafts.pop(moment, None)
            control._refresh_colour_role()
            control.design_preview.setNeedsDisplay_(True)
        control.panel.directions_open = state['directions']
        control.panel.refresh()
        control.panel.restore_navigation_drafts(state['name_drafts'])
        for editor, query in state['local_filters']:
            editor.search.setStringValue_(query)
            editor.filter()
        if 'map_selection' in state:
            if state.get('advanced_edges') and hasattr(control.crossing_page, 'show_advanced_edges'):
                control.crossing_page.show_advanced_edges(True)
            else:
                if hasattr(control.crossing_page, 'show_advanced_edges'):
                    control.crossing_page.show_advanced_edges(False)
                control.crossing_page.show_extras(state['extras'])
            if state['earlier_open'] != (not control.earlier_host.isHidden()):
                control._toggle_earlier()
        for disclosure, opened in state['disclosures']:
            disclosure.set_open(opened)
        for disclosure, opened in state['legacy_disclosures']:
            if not disclosure.refresh_disclosure():
                disclosure.grouped_row.set_open(opened)
                disclosure.feature_body.setHidden_(not opened)
        control.window.contentView().layoutSubtreeIfNeeded()
        scroll = control.pages[state['page']]
        scroll.contentView().scrollToPoint_(state['scroll'])
        scroll.reflectScrolledClipView_(scroll.contentView())
        if state['query']:
            self.set_query(state['query'])
            self.results.contentView().scrollToPoint_((0, state['result_scroll']))
            index = state['result_index']
            if index is not None and index < len(self.buttons):
                control.window.makeFirstResponder_(self.buttons[index])
            else:
                self.focus()
        else:
            responder = state['focus']
            if (not isinstance(responder, AppKit.NSView) or responder.window() != control.window
                    or responder.isHiddenOrHasHiddenAncestor()):
                destination = state['focus_destination']
                responder = next((view for view in walk(control.page_bodies[state['page']])
                    if destination is not None and widgets.view_metadata(view).get('settings_destination') == destination), None)
            if isinstance(responder, AppKit.NSView) and not responder.isHiddenOrHasHiddenAncestor():
                control.window.makeFirstResponder_(responder)
    def open_destination(self, page, section, *, remember=True, **context):
        """Contextual cues share the search result reveal and focus path."""
        self.cancel_recorders()
        if page in ('advanced', 'connection') and section in ('animation', 'frame-rate'):
            page, section = 'design', 'playback'
        destination = pages.page_for_destination(page)
        if page == 'mobile' and destination == 'overview':
            section, context = None, {}
        page = destination
        if remember:
            self.remember_origin()
        self.set_query('', restore_page=False)
        self.window._request_page(page, lambda: self._reveal_destination(page, section, context))

    def _reveal_destination(self, page, section, context):
        control = self.window
        message = ''
        requested_section = section
        aliases = {'computers': {'paired': 'computers', 'pairing': 'computers',
                                 'diagnostics': 'connection', 'groups/pending': 'groups', 'this-computer': 'name'},
                   'app': {'this-window': 'appearance', 'this-window/appearance': 'appearance', 'startup': 'login'},
                   'design': {'artwork': 'sharing', 'frame-rate': 'playback'},
                   'crossing': {'protection': 'guard', 'switching': 'shortcut', 'map/profiles': 'profiles',
                                'vm-screen': 'vm-display',
                                'other-controls': 'ways'},
                   'features': {'keyboard/key-routes': 'media-keys'}}
        section = aliases.get(page, {}).get(section, section)
        if page == 'computers' and section == 'connection':
            control.connection_more.set_open(True)
        root, matched, ledger = None, None, None
        mark_heading, panel_root = None, None
        if page == 'parity':
            root = control.parity_header
        elif page == 'readiness':
            panel = control.readiness_panels.get('access' if section == 'permissions' else 'link')
            root = panel.view
            mark_heading, panel_root = panel.panel, root
        elif page == 'crossing':
            if section == 'advanced-edges':
                root = control.crossing_page.advanced_edges_row.view
            elif section == 'map/display-size':
                root = control.map_display_size_row.view
            elif section == 'map/sharing':
                root = control.crossing_page.crossing_sharing.view
            elif section == 'desktop-actions/check-destinations':
                root = control.local_actions_editor.setup_module.view
            else:
                panel = control.crossing_page.sections.get(section)
                root = panel.view if panel is not None else control.crossing_page.sections['map'].view
                mark_heading, panel_root = (panel or control.crossing_page.sections['map']).heading_row, root
            # Show the deck that holds the target: Crossing can open inside Advanced edges.
            crossing = control.crossing_page
            if hasattr(crossing, 'advanced_edges') and root is not None:
                crossing.show_advanced_edges(bool(root.isDescendantOf_(crossing.advanced_edges)))
                if root.isDescendantOf_(crossing.extras):
                    crossing.show_extras(True)
        elif page == 'mobile' and section == 'phones/pairing':
            root = control.mobile_workbench.pair_button.view
        elif page == 'audio' and section == 'hear-controlled' and hasattr(control, 'audio_page'):
            audio = control.audio_page
            if audio.switch_panel is not None:
                audio.more.set_open(True)
            root = audio.automatic.toggle.view
        elif page == 'features' and section in control.feature_ledger.sections:
            ledger = control.feature_ledger
            matched = ledger.sections[section]
            root = matched.view
        else:
            sections = control.design_sections if page == 'design' else control.page_sections.get(page, ())
            matched = next((item for item in sections if item.key == section), None)
            root = matched.view if matched is not None else control.page_bodies[page]
            if page == 'design' and section in control.grouped_design_anchors:
                root = control.grouped_design_anchors[section][1]
        if page == 'design' and context.get('moment'):
            control.style_for_select.value = context['moment']
            control._design_moment_changed(context['moment'])
        peer_id = context.get('peer')
        if peer_id is not None:
            peer = next((item for item in control.settings_store.current().get('peers', ()) if item.get('id') == peer_id), None)
            if peer is None:
                message = tr('That computer is no longer available. Choose a computer here.')
                if page == 'design':
                    control.design_target_select.value = 'default'
                    control._design_target_changed('default')
            elif page == 'computers' and section == 'computers':
                direction = control.panel._computer_direction_controls.get(peer.get('token'))
                if direction is not None:
                    control.panel.computer_more[peer['token']].set_open(True)
                    root, matched = direction[0], None
                focus_name = context.get('focus')
                if focus_name:
                    focus_name = 'shortcut_cycle' if focus_name == 'cycle' else focus_name
                    target = next((view for view in walk(control.panel.list)
                        if widgets.view_metadata(view).get('focus_id') == (peer.get('token'), focus_name)), None)
                    if target is not None:
                        root, matched = target, None
                    else:
                        message = tr('This control is unavailable for the selected computer.')
            elif page == 'crossing' and requested_section != 'map/display-size':
                control._atlas_selected(peer_id)
            elif page == 'design':
                way = context.get('way')
                target = next((key for key, value in control._design_target_map.items()
                               if value[0] == peer_id and (not way or value[1] == way)), None)
                if target is not None:
                    control.style_for_select.value = 'crossing'
                    control._design_moment_changed('crossing')
                    control.design_target_select.value = target
                    control._design_target_changed(target)
                else:
                    control.design_target_select.value = 'default'
                    control._design_target_changed('default')
                    message = tr('That crossing is no longer available. Choose a crossing here.')
        if page == 'crossing' and context.get('action'):
            action_id = context['action']
            if any(row['id'] == action_id for row in control.local_actions_editor.config['actions']):
                control.local_actions_editor.saved.value = action_id
                control.local_actions_editor.select_row(action_id)
            else:
                message = tr('That action is no longer available. Choose a desktop action here.')
        shortcut = context.get('shortcut', '')
        if shortcut:
            editor = control.app_shortcut_customiser if page == 'app' else control.shortcut_customiser
            editor.search.setStringValue_('')
            editor.refresh()
        if page == 'crossing' and shortcut in ('switch', 'home'):
            root, matched = (control.key_recorder.view if shortcut == 'switch' else control.home_chord.view), None
        if page == 'app' and shortcut in control.app_shortcut_customiser.rows:
            root, matched = control.app_shortcut_customiser.rows[shortcut]['view'], None
        if page == 'crossing' and shortcut in control.shortcut_customiser.rows:
            row = control.shortcut_customiser.rows[shortcut]
            if row['recorder'] is not None:
                root, matched = row['view'], None
        if page == 'crossing' and shortcut.startswith('numbered:'):
            number = shortcut.split(':', 1)[1]
            control.local_actions_editor.numbered_index.value = number
            control.local_actions_editor.load_numbered(number)
            root, matched = control.local_actions_editor.setup_roots['numbered'], None
        elif page == 'crossing' and shortcut.startswith('desktop:'):
            root, matched = control.local_actions_editor.setup_roots[shortcut.split(':', 1)[1]], None
        if page == 'computers' and requested_section == 'pairing':
            control._open_computer_pairing()
            root, matched = control.panel.sheet.view, None
        if page == 'computers' and section == 'groups' and requested_section != 'groups/pending':
            control.groups_more.set_open(True)
        if page == 'computers' and context.get('group') in control.same_group_rows:
            control.sharing_more.set_open(True)
            root, matched = control.same_group_rows[context['group']].view, None
        if page == 'crossing' and requested_section == 'map/display-size' and context.get('peer'):
            control._display_size_context = context['peer']
            if control._editing_other():
                control.viewed_machine = control.own_id()
                control._load_ways()
                control._show_arrangement()
            control._refresh_display_size()
            popup = control.display_size_select
            peer = context['peer']
            choice = next((index for index, key in enumerate(control._display_size_ids) if key == peer), None)
            if choice is not None:
                popup.selectItemAtIndex_(choice)
                control._refresh_display_size()
            else:
                message = tr('That computer is unavailable. Choose a computer here.')
        entry = SearchEntry(page, section if ledger is not None else 'destination:' + section, section, '', ())
        self.targets[(page, entry.key)] = (root, matched, ledger)
        # A section panel taller than the viewport would hand the mark to its first control.
        self.mark_heading = mark_heading if root is panel_root and root is not None else None
        self.open_result(entry, remember=False, page_selected=True)
        self.mark_heading = None
        if context.get('focus_pairing'):
            control._focus_pairing()
        if page == 'design' and context.get('display'):
            control._navigation_display = context['display']
            control.design_preview.setAccessibilityHelp_(tr('Selected display: {display}').format(display=context['display']))
        if message:
            control._say(message)

    def open_result(self, entry, *, remember=True, page_selected=False):
        if hasattr(self, 'history'):
            self.cancel_recorders()
        if entry.key.startswith('shortcut:'):
            key = entry.key.removeprefix('shortcut:')
            if key.startswith('application:'):
                return self.open_destination('app', 'keyboard-shortcuts', shortcut=key, remember=remember)
            if key.startswith(('desktop:', 'numbered:')):
                return self.open_destination('crossing', 'desktop-actions/check-destinations', shortcut=key, remember=remember)
            if key.startswith('action:'):
                return self.open_destination('crossing', 'desktop-actions', action=key[7:], remember=remember)
            return self.open_destination('crossing', 'back' if key == 'home' else 'shortcut',
                                         shortcut=key, remember=remember)
        target, section, ledger = self.targets[(entry.page, entry.key)]
        if remember and hasattr(self, 'history'):
            self.remember_origin()
        self.set_query('', restore_page=False)
        if not page_selected:
            self.window._select_page(entry.page)
        if ledger is not None:
            ledger.show_extras(entry.key in ledger.extra_keys)
            ledger.select(entry.key)
            target = section.inline_control or section.content
        elif section is not None:
            section.set_open(True)
            target = section.inline_control or section.content
        if entry.page == 'crossing' and not entry.key.startswith('shortcut:'):
            cp = self.window.crossing_page
            if hasattr(cp, 'advanced_edges') and target.isDescendantOf_(cp.advanced_edges):
                cp.show_advanced_edges(True)
            elif target.isDescendantOf_(cp.extras):
                cp.show_extras(True)
            else:
                if hasattr(cp, 'show_advanced_edges'):
                    cp.show_advanced_edges(False)
                cp.show_extras(False)
        root = section.content if section is not None else target
        # What is about to be opened and scrolled to has to be in the page first.
        closed_rows.bring_back_around(root)
        closed_rows.bring_back_around(target)
        closed_rows.bring_back_all(root)
        for disclosure in self.window.grouped_disclosures.get(entry.page, ()):
            if (disclosure.view == root or disclosure.view.isDescendantOf_(root)
                    or root.isDescendantOf_(disclosure.view)) and not disclosure.is_open:
                disclosure.set_open(True)
        ancestor = root.superview()
        while ancestor is not None:
            metadata = widgets.view_metadata(ancestor)
            button = metadata.get('feature_button')
            if button is not None and ancestor.feature_body.isHidden():
                ancestor.open_disclosure()
            ancestor = ancestor.superview()
        for view in walk(root):
            button = widgets.view_metadata(view).get('feature_button')
            if button is not None and view.feature_body.isHidden():
                view.open_disclosure()
        self.window.window.contentView().layoutSubtreeIfNeeded()
        scroll = target.enclosingScrollView()
        if scroll is not None:
            rect = target.convertRect_toView_(target.bounds(), scroll.documentView())
            viewport = scroll.contentView().bounds().size.height
            if entry.page == 'readiness' and AppKit.NSMaxY(rect) <= viewport:
                scroll.contentView().scrollToPoint_((0, 0))
            else:
                scroll.contentView().scrollToPoint_((0, max(0, rect.origin.y - 16)))
            scroll.reflectScrolledClipView_(scroll.contentView())
        if entry.page == 'readiness' and entry.key == 'destination:permissions':
            # When all permissions are already granted, do not hand initial focus to a cross-page link.
            candidates = [view for view in (
                self.window.access_button.view,
                self.window.post_event_button.view,
                self.window.input_button.view,
                self.window.relaunch_button.view,
            ) if view.isDescendantOf_(target)]
        else:
            candidates = list(walk(target))
            if section is not None:
                candidates.append(section.row.view)
        focus = next((view for view in candidates if view.acceptsFirstResponder()
                      and not view.isHiddenOrHasHiddenAncestor()), None)
        if focus is not None:
            self.window.window.makeFirstResponder_(focus)
            focus.scrollRectToVisible_(focus.bounds())
        if section is not None:
            heading = section.row.title.view.superview()
            if (heading is not None and heading.isDescendantOf_(section.view)
                    and not heading.isHiddenOrHasHiddenAncestor()):
                target = heading
        elif entry.key.startswith('crossing:'):
            target = self.window.crossing_page.sections[entry.key.removeprefix('crossing:')].heading_row
        # Native buttons can focus a private text view. Mark the retained setting owner instead.
        mounted_heading = getattr(section, 'search_heading', None) if section is not None else None
        override = getattr(self, 'mark_heading', None)
        if mounted_heading is None and override is not None and not override.isHiddenOrHasHiddenAncestor():
            mounted_heading = override
        if mounted_heading is not None and focus is not None:
            scroll = focus.enclosingScrollView()
            document = scroll.documentView() if scroll is not None else None
            if document is not None:
                heading_rect = mounted_heading.convertRect_toView_(mounted_heading.bounds(), document)
                focus_rect = focus.convertRect_toView_(focus.bounds(), document)
                visible_pair = AppKit.NSUnionRect(heading_rect, focus_rect)
                if visible_pair.size.height <= scroll.contentView().bounds().size.height:
                    document.scrollRectToVisible_(visible_pair)
                else:
                    mounted_heading = None
        if mounted_heading is not None:
            target = mounted_heading
        target.scrollRectToVisible_(target.bounds())
        if focus is not None and mounted_heading is None:
            focus.scrollRectToVisible_(focus.bounds())
            scroll = target.enclosingScrollView()
            viewport = scroll.contentView().bounds().size.height if scroll is not None else float('inf')
            # Only a target taller than the viewport hands the mark to the focused control; a
            # heading that is merely partly scrolled stays the mark so it names the destination.
            if (not AppKit.NSContainsRect(target.visibleRect(), target.bounds())
                    and target.bounds().size.height > viewport):
                target = focus
        self.clear_highlight()
        target.setWantsLayer_(True)
        # A border paints over the heading's first letter, and a ring outside the bounds is
        # clipped by a scroll view or card edge, so the mark is a tint inside the bounds.
        ring = Quartz.CALayer.layer()
        card = widgets.is_card(target)
        inset = 0 if card else band_inset(target)
        radius = (target.layer().cornerRadius() or tokens.RADIUS['section']) if card else 4
        ring.setFrame_(((-inset, 0), (target.bounds().size.width + 2 * inset, target.bounds().size.height)))
        ring.setAutoresizingMask_(Quartz.kCALayerWidthSizable | Quartz.kCALayerHeightSizable)
        theme.tint(ring, background=('signal', 0.24))
        ring.setCornerRadius_(radius)
        if card:
            target.layer().insertSublayer_atIndex_(ring, 0)
        else:
            target.layer().addSublayer_(ring)

        def fade(_timer):
            if self.highlighted is None or self.highlighted[1] != ring:
                return
            if not motion.live(target):
                self.clear_highlight()
                return

            def finish():
                if self.highlighted is not None and self.highlighted[1] == ring:
                    ring.removeFromSuperlayer()
                    self.highlighted = None

            Quartz.CATransaction.begin()
            Quartz.CATransaction.setAnimationDuration_(HIGHLIGHT_FADE_SECONDS)
            Quartz.CATransaction.setAnimationTimingFunction_(motion.timing())
            Quartz.CATransaction.setCompletionBlock_(finish)
            ring.setOpacity_(0.0)
            Quartz.CATransaction.commit()

        timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(HIGHLIGHT_HOLD_SECONDS, False, fade)
        self.highlighted = (target, ring, timer)
