"""Cross-page Settings search, using the labels of the retained native controls."""

import copy

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QScrollArea, QVBoxLayout, QWidget,
)

from core.i18n import N_, tr, trn
from core.settings_catalogue import SearchEntry, search_settings
from core import shortcut_customiser, overview
import widgets
import grouped_settings
import pages_win
import theme
import tokens


def labels(root):
    result = []
    for child in (root, *root.findChildren(QWidget)):
        ancestor = child
        while ancestor is not None and ancestor.property('ledger_available') is not False and ancestor is not root:
            ancestor = ancestor.parentWidget()
        if ancestor is not None and ancestor.property('ledger_available') is False:
            continue
        if isinstance(child, (QLabel, QAbstractButton)):
            result.append(child.text())
        elif isinstance(child, QComboBox):
            result.extend(child.itemText(index) for index in range(child.count()))
        if child.accessibleName():
            result.append(child.accessibleName())
        if isinstance(child, QLineEdit):
            result.append(child.placeholderText())
    return tuple(text for text in result if text)


class SettingsFilter(QObject):
    def __init__(self, window, pane_layout):
        super().__init__(window)
        self.window = window
        self.query = ''
        self._reveal_serial = 0
        self.matches = []
        self.targets = {}
        self.fields = []
        self.holders = []
        self.scope = 'overview'
        self.highlighted = None
        self._highlight_chain = ()
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.timeout.connect(self._clear_highlight)
        self._navigating = False
        self._history = []
        self._query_suspended = False
        for layout, index in ((pane_layout, 0),):
            holder = QWidget()
            holder_layout = QHBoxLayout(holder)
            holder_layout.setContentsMargins(0, 8, 0, 8)
            holder_layout.setSpacing(0)
            field = QLineEdit()
            field.setPlaceholderText(tr('Filter settings'))
            field.setAccessibleName(tr('Filter settings'))
            field.setAccessibleDescription(tr('Search all settings and shortcuts. Down selects results; Enter opens; Esc clears.'))
            field.setClearButtonEnabled(True)
            field.setMinimumWidth(0)
            field.textChanged.connect(self.set_query)
            field.installEventFilter(self)
            holder_layout.addWidget(field, 1)
            holder_layout.addStretch(1)
            self.header_layout = QHBoxLayout()
            self.header_layout.setSpacing(0)
            self.header_layout.addWidget(holder)
            self.header_layout.addStretch(1)
            layout.insertLayout(index, self.header_layout)
            self.header_rule = widgets.rule()
            self.header_rule.setFixedHeight(1)
            layout.insertWidget(index + 1, self.header_rule)
            self.fields.append(field)
            self.holders.append(holder)
        self.results = QWidget()
        layout = QVBoxLayout(self.results)
        layout.setContentsMargins(16, 16, 16, 16)
        self.status = widgets.label('', 'body', wrap=True)
        layout.addWidget(self.status)
        self.list = QListWidget()
        self.list.setObjectName('settings_results')
        self.list.setAccessibleName(tr('Matching settings'))
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(lambda item: self.open_result(self.matches[self.list.row(item)]))
        self.list.installEventFilter(self)
        layout.addWidget(self.list, 1)
        window.stack.addWidget(self.results)
        window.stack.currentChanged.connect(self._cancel_reveal)
        self.shortcut = QShortcut(QKeySequence('Ctrl+F'), window)
        self.shortcut.activated.connect(self.focus)
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), window)
        self.back_shortcut.activated.connect(self.back)
        for button in getattr(window, '_zoom_content', window).findChildren(QAbstractButton):
            if button.property('settings_page') or button.property('overview_link'):
                button.installEventFilter(self)
        self.resize(window.width())
        for index in set(window._page_indexes.values()):
            page = window.stack.widget(index)
            for view in (page, *page.findChildren(QScrollArea)):
                fit = getattr(view, 'column_fit', None)
                if fit is not None:
                    fit.placed.connect(self._column_placed)

    def _column_fit(self):
        index = self.window._page_indexes.get(self.scope)
        if index is None:
            return None
        page = self.window.stack.widget(index)
        fit = getattr(page, 'column_fit', None)
        if fit is not None:
            return fit
        return next((fit for view in page.findChildren(QScrollArea)
                     if (fit := getattr(view, 'column_fit', None)) is not None), None)

    def _column_placed(self):
        self.resize(self.window.width())

    def resize(self, width):
        holder = self.holders[0]
        padding = 0 if self.window.height() <= self.window.minimumHeight() else 8
        holder.layout().setContentsMargins(0, padding, 0, padding)
        pane = holder.parentWidget()
        fit = self._column_fit()
        if fit is not None and fit.column.width() > 0:
            origin = self.header_layout.geometry().left()
            left = max(0, fit.column.mapTo(pane, QPoint()).x() - origin)
            target = fit.column.width()
        else:
            from kvm_bridge_win import page_column_width
            free = pane.width() if pane is not None else round(width)
            target = max(0, round(page_column_width(free, grouped=True)))
            left = max(0, (free - target) // 2)
        self.header_layout.setContentsMargins(left, 0, 0, 0)
        holder.setFixedWidth(target)
        self.fields[0].setFixedWidth(target)

    def forget_origins(self):
        self._history.clear()

    def page_changed(self, page):
        self.scope = page
        title = tr(overview.GLOBAL_SEARCH if page == 'overview' else overview.PAGE_SEARCH)
        self.fields[0].setPlaceholderText(title)
        self.fields[0].setAccessibleName(title)
        self.fields[0].setAccessibleDescription(title)
        self.resize(self.window.width())
        QTimer.singleShot(0, self, self._column_placed)
        self._clear_highlight()

    def _clear_highlight(self):
        self._highlight_timer.stop()
        if self.highlighted is not None:
            import shiboken6
            for watched in self._highlight_chain:
                if shiboken6.isValid(watched):
                    watched.removeEventFilter(self)
            outline = self.highlighted[1]
            if shiboken6.isValid(outline):
                outline.hide()
                outline.deleteLater()
            self.highlighted = None
            self._highlight_chain = ()

    def active_field(self):
        return self.fields[0]

    def focus(self):
        self.active_field().setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.active_field().selectAll()

    def entries(self):
        result = []
        self.targets = {}
        covered = set()
        def add(page, key, title, summary, root, open_section=None, extra=()):
            entry = SearchEntry(page, key, title, summary, (*labels(root), *extra))
            result.append(entry)
            self.targets[(page, key)] = (root, open_section)
            covered.update(id(child) for child in (root, *root.findChildren(QWidget)))
        for (page, section), destination in getattr(self.window, 'settings_destinations', {}).items():
            root, title = destination
            add(page, 'section:' + section, title, '', root)
        for page, ledger in self.window._page_ledgers.items():
            if page == 'crossing':
                continue
            for item, cap in ledger._records:
                from feature_ledger import is_available
                if item is not None and item.isHidden() and not is_available(cap.controls):
                    continue
                roots = [cap.controls]
                if item is not None and hasattr(ledger, 'register'):
                    header = ledger.register.itemWidget(item, 0)
                    if header is not None:
                        roots.append(header)
                add(page, cap.key, tr(cap.title), cap.description, cap.controls, ledger,
                    extra=tuple(text for root in roots[1:] for text in labels(root)) +
                    (tuple(text for library in (self.window.glow_style_choice, self.window.switch_style_choice)
                           for _family, entries in library._family_groups
                           for _key, name, detail in entries for text in (name, detail))
                     if page == 'design' and cap.key == 'animation-styles' else ()))
                for root in roots[1:]:
                    covered.update(id(child) for child in (root, *root.findChildren(QWidget)))
            covered.update(id(child) for child in (ledger, *ledger.findChildren(QWidget)))
        for key, (root, heading, _scope, _controls) in self.window.crossing_page.sections.items():
            if root.isHidden():
                continue
            add('crossing', 'crossing:' + key, heading.text(), '', root)
        editor = self.window.shortcut_customiser
        editor.refresh()
        for key, row in editor.rows.items():
            entry = row['entry']
            page, section = self.shortcut_home(key)
            add(page, 'shortcut:' + key, entry.title, entry.group, row['view'],
                extra=(entry.value, ' + '.join(shortcut_customiser.keycaps(entry.value, 'windows'))))
        for page, index in self.window._page_indexes.items():
            if page == 'overview':
                continue
            root = self.window.stack.widget(index)
            for number, child in enumerate((root, *root.findChildren(QWidget))):
                if id(child) in covered or not isinstance(child, (QLabel, QAbstractButton)) or not child.text():
                    continue
                if not child.isVisibleTo(root):
                    continue
                add(page, 'label:' + str(number), child.text(), '', child)
        return result

    def set_query(self, text):
        self._cancel_reveal()
        self._query_suspended = False
        self.query = text
        for field in self.fields:
            field.blockSignals(True)
            field.setText(text)
            field.blockSignals(False)
        # Remove results through the view so it updates the selection before each item is destroyed.
        while self.list.count():
            self.list.takeItem(self.list.count() - 1)
        if not text.strip():
            self.matches = []
            self.window._select_page(self.window._page)
            return
        entries = self.entries()
        if self.scope == 'overview':
            # Comparison text describes settings; their editable owners are the global results.
            entries = [entry for entry in entries if entry.page != 'parity']
        else:
            entries = [entry for entry in entries if entry.page == self.scope]
        matches = search_settings(entries, text)
        # A section and the capability inside it can share a title, which listed the same
        # destination twice, once with no description. One result per page and title.
        described = {(entry.page, entry.title) for entry in matches if entry.summary}
        self.matches = [entry for entry in matches if entry.summary or (entry.page, entry.title) not in described]
        self.status.setText(trn('{count} matching setting', '{count} matching settings', len(self.matches)).format(count=len(self.matches)) if self.matches
                            else tr('No settings match. Try another word or clear the filter.'))
        page_titles = {key: tr(title) for key, title, _purpose in pages_win.PAGES}
        for entry in self.matches:
            page_title = page_titles.get(entry.page, "")
            item = QListWidgetItem(f'{entry.title}\n{page_title}' + (f' · {entry.summary}' if entry.summary else ''))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, item.text())
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.window.stack.setCurrentWidget(self.results)

    def cancel(self):
        self.set_query('')
        self.focus()

    def _remember(self):
        if not hasattr(self.window, 'stack'):
            return
        current = self.window.stack.currentWidget()
        scrolls = [(scroll, scroll.verticalScrollBar().value()) for scroll in
                   ((current,) if isinstance(current, QScrollArea) else ()) + tuple(current.findChildren(QScrollArea))]
        from grouped_settings import DisclosureRow
        from feature_details import _Details
        state = dict(fields=[(field, field.text()) for field in current.findChildren(QLineEdit) if not field.isReadOnly()],
                     action_draft=self.window.local_actions_module.navigation_state(),
                     display_size=getattr(self.window, '_display_size_target', self.window.display_size_machine.currentData()),
                     disclosures=[(view, view.is_open) for view in current.findChildren(DisclosureRow)],
                     details=[(view, view.toggle.isChecked()) for view in current.findChildren(_Details)])
        if self.window._page == 'design':
            owner = self.window
            state['design'] = (owner._design_scope, owner.design_target_choice.value,
                               {key: copy.deepcopy(getattr(owner, key, None)) for key in
                                ('_custom_colour_draft', '_custom_colour_spec', '_colour_editor_scope', '_colour_values', '_colour_modes')})
        owner = self.window
        state['crossing'] = (owner.crossing_page.showing_extras,
                             getattr(owner.crossing_page, 'showing_advanced_edges', False),
                             owner.crossing_page.arranging,
                             getattr(owner, '_profile_viewed', None), owner._chosen, owner.atlas_canvas.selected,
                             getattr(owner, '_crossing_selected', None))
        self._history.append((self.window._page, self.query, self.scope,
                              current is self.results, QApplication.focusWidget(), scrolls, state))

    @staticmethod
    def shortcut_home(key):
        if key.startswith('application:'):
            return 'app', 'keyboard-shortcuts'
        if key == 'home':
            return 'crossing', 'getting-back'
        if key.startswith(('desktop:', 'numbered:', 'action:')):
            return 'crossing', 'desktop-actions'
        return 'crossing', 'switching'

    def navigate(self, page, section=None, **context):
        import pages_win
        requested = page
        page = pages_win.page_for_destination(page)
        if requested == 'mobile' and page == 'overview':
            section, context = None, {}
        elif requested in ('advanced', 'connection', 'diagnostics'):
            section = 'connection'
        elif requested == 'frame-rate':
            section = 'frame-rate'
        self.entries()
        self._remember()
        self._query_suspended = True
        self._navigating = True
        try:
            self.window._select_page(page)
        finally:
            self._navigating = False
        route = getattr(self.window, 'reveal_settings_destination', None)
        target = route(page, section, context) if route is not None else None
        if target is None:
            target = self.window.stack.currentWidget()
        from grouped_settings import DisclosureRow
        from feature_details import _Details
        parent = target
        while parent is not None:
            if isinstance(parent, DisclosureRow):
                parent.set_open(True)
            elif isinstance(parent, _Details):
                parent.toggle.setChecked(True)
            parent = parent.parentWidget()
        serial = self._reveal_serial
        entry = SearchEntry(page, 'section:' + (section or ''), '', '', ())
        QTimer.singleShot(0, self, lambda: self._reveal_result(entry, target, None, serial))

    def back(self):
        if not self._history:
            ledger = self.window.features_page if self.window._page == 'features' else self.window._page_ledgers.get(self.window._page)
            if ledger is not None:
                ledger.collapse_all()
            return
        import shiboken6
        for editor in (self.window.switching_shortcuts, self.window.app_shortcuts):
            editor.cancel()
        page, query, scope, results, focus, scrolls, state = self._history.pop()
        self._navigating = True
        try:
            self.window._select_page(page)
            self.scope = scope
            if results:
                self.set_query(query)
            else:
                self.query = query
                self._query_suspended = bool(query)
                for field in self.fields:
                    field.blockSignals(True)
                    field.setText(query)
                    field.blockSignals(False)
        finally:
            self._navigating = False
        def restore():
            if 'crossing' in state:
                extras, advanced, arranging, viewed, chosen, selected, crossing = state['crossing']
                owner = self.window
                current = (getattr(owner, '_profile_viewed', None), owner._chosen,
                           owner.atlas_canvas.selected, getattr(owner, '_crossing_selected', None))
                if current != (viewed, chosen, selected, crossing):
                    owner._profile_viewed, owner._chosen = viewed, chosen
                    owner.atlas_canvas.selected, owner._crossing_selected = selected, crossing
                    owner._reflect_ways()
                    owner._reflect_look()
                if advanced and hasattr(self.window.crossing_page, 'show_advanced_edges'):
                    self.window.crossing_page.show_advanced_edges(True)
                else:
                    if hasattr(self.window.crossing_page, 'show_advanced_edges'):
                        self.window.crossing_page.show_advanced_edges(False)
                    self.window.crossing_page.show_extras(extras)
            self.window.local_actions_module.restore_navigation_state(state['action_draft'])
            size = self.window.display_size_machine
            index = size.findData(state['display_size'])
            self.window._select_display_size_target(state['display_size'])
            if index < 0 and state['display_size'] is not None:
                self.window.footer_note.setText(tr('That computer is unavailable. Choose a computer here.'))
                self.window.crossing_page.show_extras(False)
            if 'design' in state:
                moment, target, draft = state['design']
                self.window.design_moment_choice.set_value(moment)
                self.window._design_moment_changed(moment)
                self.window.design_target_choice.set_value(target)
                self.window._design_target_changed(target)
                for key, value in draft.items():
                    setattr(self.window, key, value)
            for view, opened in state['disclosures']:
                if shiboken6.isValid(view):
                    view.set_open(opened)
            for view, opened in state['details']:
                if shiboken6.isValid(view):
                    view.toggle.setChecked(opened)
            for field, value in state['fields']:
                if shiboken6.isValid(field):
                    field.blockSignals(True)
                    field.setText(value)
                    field.blockSignals(False)
            for scroll, value in scrolls:
                if shiboken6.isValid(scroll):
                    scroll.verticalScrollBar().setValue(value)
            if focus is not None and shiboken6.isValid(focus) and focus.isVisible():
                focus.setFocus(Qt.FocusReason.ShortcutFocusReason)
        QTimer.singleShot(0, self, restore)

    def open_result(self, entry):
        target, ledger = self.targets[(entry.page, entry.key)]
        if entry.key.startswith('shortcut:'):
            page, section = self.shortcut_home(entry.key.removeprefix('shortcut:'))
            self.navigate(page, section, shortcut=entry.key.removeprefix('shortcut:'))
            return
        if entry.key.startswith('section:'):
            self.navigate(entry.page, entry.key.removeprefix('section:'))
            return
        self._remember()
        self._query_suspended = True
        self._navigating = True
        try:
            self.window._select_page(entry.page)
        finally:
            self._navigating = False
        if ledger is not None:
            if entry.page == 'design':
                showing = entry.key in self.window.design_extra_keys
                ledger.set_visible_keys(self.window.design_extra_keys if showing else self.window.design_main_keys)
                self.window.design_extra_button.setText(tr('Back to controls') if showing else tr('Additional features'))
            ledger.select(entry.key)
            target = getattr(ledger, '_search_targets', {}).get(entry.key) or target
            item = next(item for item, cap in ledger._records if cap.key == entry.key)
            header = ledger.register.itemWidget(item, 0) if hasattr(ledger, 'register') else item
            # Content rows keep the destination in the row, with no separate control.
            target = getattr(header, 'control', None) or target
        if entry.page == 'design' and entry.key == 'animation-styles':
            for library in (self.window.glow_style_choice, self.window.switch_style_choice):
                library.reveal_for_search()
        from feature_details import _Details
        from grouped_settings import DisclosureRow
        ancestor = target.parentWidget()
        while ancestor is not None:
            if isinstance(ancestor, DisclosureRow):
                ancestor.set_open(True)
            ancestor = ancestor.parentWidget()
        for disclosure in (target, *target.findChildren(_Details), *target.findChildren(DisclosureRow)):
            if isinstance(disclosure, _Details):
                disclosure.toggle.setChecked(True)
            elif isinstance(disclosure, DisclosureRow):
                disclosure.set_open(True)
        if entry.page == 'crossing' and ledger is None:
            cp = self.window.crossing_page
            if hasattr(cp, 'advanced_edges') and cp.advanced_edges.isAncestorOf(target):
                cp.show_advanced_edges(True)
            elif cp.extras.isAncestorOf(target):
                cp.show_extras(True)
            else:
                if hasattr(cp, 'show_advanced_edges'):
                    cp.show_advanced_edges(False)
                cp.show_extras(False)
        # Row widths and wrapping settle after the destination page is shown.
        serial = self._reveal_serial
        QTimer.singleShot(0, self, lambda: self._reveal_result(entry, target, ledger, serial))

    def _cancel_reveal(self):
        self._reveal_serial += 1

    def _reveal_result(self, entry, target, ledger, serial):
        import shiboken6
        if (serial != self._reveal_serial or self.query and not self._query_suspended or self.window._page != entry.page
                or not shiboken6.isValid(target)):
            return
        if entry.page == 'design':
            self.window._prepare_design_stage()
        if ledger is not None and hasattr(ledger, 'register'):
            # Fit the page width before measuring rows: wrapping above the target moves it.
            ledger._notify_column_fit()
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            ledger._adapt_active_controls()
        parent = target.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and hasattr(parent, 'column_fit'):
                # Grouped rows can move when their pending column fit wraps earlier labels.
                parent.column_fit.ensure_fit()
            parent = parent.parentWidget()
        # Row fitting can reparent the preview stage and queue another column layout.
        QTimer.singleShot(0, self, lambda: self._focus_result(entry, target, ledger, serial))

    def _focus_result(self, entry, target, ledger, serial):
        import shiboken6
        if (serial != self._reveal_serial or self.query and not self._query_suspended or self.window._page != entry.page
                or not shiboken6.isValid(target)):
            return
        if not target.isVisible():
            # An unavailable capability retains its labelled row as the destination.
            target = ledger.register if ledger is not None and hasattr(ledger, 'register') else self.window.stack.currentWidget()
        candidates = [child for child in (target, *target.findChildren(QWidget))
                      if child.isVisible() and child.isEnabled() and child.focusPolicy() != Qt.FocusPolicy.NoFocus]
        # Reused controls retain construction order after the page moves them into visual order.
        focus = min(candidates, key=lambda child: (child.mapTo(target, QPoint()).y(),
                                                  child.mapTo(target, QPoint()).x()), default=None)
        if entry.page == 'crossing' and target is self.window.crossing_page.sections['map'][0]:
            adv_btn = getattr(self.window.crossing_page, 'advanced_edges_button', None)
            if (adv_btn is not None and target.isAncestorOf(adv_btn)
                    and adv_btn.isVisible() and adv_btn.isEnabled()):
                focus = adv_btn
            else:
                arrange = self.window.crossing_page.arrange_button
                if arrange.isVisible() and arrange.isEnabled():
                    focus = arrange
        heading = getattr(target, 'title', None)
        reveal = heading if isinstance(heading, QLabel) and heading.isVisible() else focus or target
        if isinstance(target, grouped_settings.OptionRow) and target.control is not None and not target.control.isEnabled():
            # A tall unavailable row can exceed the viewport; reveal its disabled control.
            reveal = target.control
        if entry.key.startswith('crossing:'):
            section = self.window.crossing_page.sections.get(entry.key.removeprefix('crossing:'))
            if section is not None:
                reveal = section[1]
        if not reveal.isVisible():
            reveal = focus or target
        scroll = self.window.stack.currentWidget()
        enter_readiness = (entry.page == 'readiness' and entry.key == 'section:permissions'
                           and isinstance(target, grouped_settings.SectionPanel)
                           and isinstance(scroll, QScrollArea) and reveal is target.title)
        if enter_readiness:
            # The first section is the page's entry point. Keep its title and introduction
            # in view, even if the first action would pull the document down.
            scroll.verticalScrollBar().setValue(0)
            if focus is not None:
                bounds = QRect(focus.mapTo(scroll.viewport(), QPoint()), focus.size())
                if not scroll.viewport().rect().contains(bounds):
                    focus = reveal
                    focus.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if focus is None:
            focus = ledger.register if ledger is not None and hasattr(ledger, 'register') else target
            focus.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        focus.setFocus(Qt.FocusReason.ShortcutFocusReason)
        parent = reveal.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and not (enter_readiness and parent is scroll):
                if parent.widget() is not None and parent.widget().layout() is not None:
                    parent.widget().layout().activate()
                QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                if target.height() + 48 <= parent.viewport().height():
                    # A compact destination includes its actions below the first focusable control.
                    parent.ensureWidgetVisible(target, 0, 24)
                elif isinstance(target, grouped_settings.SectionPanel) and parent.widget() is not None:
                    # A section heading at the viewport's foot leaves its controls out of sight.
                    top = reveal.mapTo(parent.widget(), QPoint()).y()
                    parent.verticalScrollBar().setValue(top - 24)
                    parent.ensureWidgetVisible(focus, 0, 24)
                    heading = QRect(reveal.mapTo(parent.viewport(), QPoint()), reveal.size())
                    if not parent.viewport().rect().contains(heading):
                        reveal = focus
                else:
                    parent.ensureWidgetVisible(reveal, 0, 24)
            parent = parent.parentWidget()
        self._clear_highlight()
        # A frame on the scrolled page paints above custom controls, whose painters do not draw QSS
        # borders, and, unlike a child of the heading, can reach past the heading's own edges.
        scroll = reveal.parentWidget()
        while scroll is not None and not isinstance(scroll, QScrollArea):
            scroll = scroll.parentWidget()
        host = scroll.widget() if scroll is not None and scroll.widget() is not None else reveal
        outline = QFrame(host)
        outline.setProperty('search_highlight', True)
        outline.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.highlighted = (reveal, outline)
        chain, watched = [], reveal
        while watched is not None:
            chain.append(watched)
            watched.installEventFilter(self)
            if watched is host:
                break
            watched = watched.parentWidget()
        self._highlight_chain = tuple(chain)
        self._place_outline()
        outline.raise_()
        self._highlight_timer.start(1500)

    def _place_outline(self):
        reveal, outline = self.highlighted
        host = outline.parentWidget()
        bounds = QRect(reveal.mapTo(host, QPoint()), reveal.size())
        if isinstance(reveal, QLabel):
            # Heading text needs space inside the outline. Controls already include their padding.
            inset = max(0, min(round(tokens.CARD_PADDING), bounds.x(), host.width() - bounds.right() - 1))
            bounds.adjust(-inset, 0, inset, 0)
        outline.setGeometry(bounds)
        outline.setVisible(reveal.isVisible())

    @theme.qt_override
    def eventFilter(self, watched, event):
        if (self.highlighted is not None and watched in self._highlight_chain
                and event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide)):
            self._place_outline()
        if event.type() == QEvent.Type.FocusIn and watched in self.fields:
            self._cancel_reveal()
            for ledger in self.window._page_ledgers.values():
                self.window._cancel_outgoing_capability_recorders(ledger, None)
        if event.type() == QEvent.Type.KeyPress:
            if (isinstance(watched, QAbstractButton) and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    and not event.modifiers()
                    and (watched.property('settings_page') or watched.property('overview_link'))):
                if not event.isAutoRepeat():
                    watched.click()
                return True
            if watched is self.list and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.matches:
                index = self.list.currentRow()
                if index >= 0:
                    self.open_result(self.matches[index])
                return True
            if event.key() == Qt.Key.Key_Escape and self.query:
                self.cancel()
                return True
            if watched in self.fields and event.key() == Qt.Key.Key_Down and self.matches:
                self.list.setFocus()
                self.list.setCurrentRow(0)
                return True
            if watched in self.fields and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.matches:
                self.open_result(self.matches[0])
                return True
        return super().eventFilter(watched, event)
