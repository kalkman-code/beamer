"""Grouped Design settings retain the existing editors and their save callbacks."""

from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget, QSizePolicy

from core.i18n import N_, tr
from grouped_settings import SectionPanel, OptionRow
import theme
import tokens
import widgets


def _plain_column(*controls):
    result = QWidget()
    result.setProperty('vernier', 'plain')
    layout = QVBoxLayout(result)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(round(tokens.GROUPED['description_gap']))
    for control in controls:
        widgets.detach_widget(control)
        layout.addWidget(control)
    return result


def _switch_row(control, description):
    accessible_title = control.text()
    control.setText('')
    control.setAccessibleName(accessible_title)
    result = OptionRow(accessible_title, control, description, row_height=42, reading_minimum=0,
                       inline_spacing=10)
    result.setProperty('vernier', 'plain')
    result.setProperty('grouped', 'child')
    result.line.setContentsMargins(0, 3, 0, 3)
    control.show()
    return result


def _stash_layout(layout, legacy, *, keep=None):
    while layout.count():
        item = layout.itemAt(0)
        if item.widget() is not None:
            widget = widgets.take_widget(layout)
            if widget is not keep:
                widget.setParent(legacy)
                widget.hide()
        elif item.layout() is not None:
            nested = widgets.take_layout(layout)
            holder = QWidget(legacy)
            holder.setLayout(nested)
            holder.hide()
        else:
            widgets.delete_layout_item(layout.takeAt(0))


class DesignPage(QWidget):
    def __init__(self, owner, old_ledger, scroll):
        super().__init__()
        self.owner = owner
        self.scroll = scroll
        self.setProperty('vernier', 'plain')
        self._active_capability = None
        self._visible_keys = None
        self._group_roots = []
        self.always_open = True
        self._records = []
        self.sections = {}
        self.disclosures = []
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
        self.back_shortcut.activated.connect(self.collapse_all)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        # Anonymous refresh slots retain the original capabilities; they must never own
        # the mounted Grouped panels when a gallery or setting emits a value change.
        retired_capabilities = [capability for _item, capability in old_ledger._records]
        capabilities = {capability.key: replace(capability) for capability in retired_capabilities}
        self.legacy_hosts = [capability.controls for capability in capabilities.values()]
        appearance_controls = capabilities['appearance'].controls
        for host in self.legacy_hosts:
            for control in (host, *host.findChildren(QWidget)):
                control.removeEventFilter(old_ledger)
        for capability in retired_capabilities:
            retired = QWidget(old_ledger)
            retired.hide()
            capability.controls = retired
            capability.toggle = None
        old_ledger._records = []
        old_ledger._group_roots = []
        old_ledger._active_capability = None
        old_ledger._inline_controls.clear()
        old_ledger._header_toggles.clear()
        old_ledger._adapt_timer.stop()

        def register(key, root):
            self.sections[key] = root
            capability = capabilities[key]
            capability.controls = root
            self._records.append((root, capability))

        libraries = (owner.glow_style_choice.view, owner.switch_style_choice.view)
        styles_title = widgets.label(tr('Animation styles'), 'key')
        style_list = _plain_column(styles_title, *libraries, owner.shake_animation_row)
        style_list.title = styles_title
        for library in libraries:
            library.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
            library.setSizePolicy(library.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Maximum)
        style_list.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        style_list.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        register('animation-styles', style_list)
        examples = _plain_column(owner.preview_frame, owner.design_preview_details, style_list)
        examples.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        self.frame_rate = owner._design_menu_row(tr('Animation frame rate'), owner.frame_rate_choice)
        self.timing = _plain_column(owner.length_module, owner.size_module)
        playback = _plain_column(owner.follow_banner, self.timing, owner.preview_at_row,
                                 owner.place_note, self.frame_rate)
        register('effect-pace', playback)

        owner.colour_module.body.setContentsMargins(0, 0, 0, 0)
        register('colour-palette', owner.colour_module)
        owner.colour_module.show()

        shuffle = _switch_row(owner.shuffle_styles_toggle, tr('Picks a style each time you cross.'))
        self.shuffle_row = shuffle
        register('shuffle', shuffle)

        saved = OptionRow(tr('Design library'), owner.saved_designs_button,
                          tr('Save, import or apply a complete design.'))

        animation = _switch_row(owner.glow_toggle, tr('Controls crossing and landing effects.'))
        landing = _switch_row(owner.landing_toggle, tr('Marks arrivals from keys and menus.'))
        register('on-screen-rate', animation)
        register('shortcut-arrival', landing)
        self.activation = _plain_column(shuffle, animation, landing)

        owner.design_follow_choice.setAccessibleName(tr('Match design with'))
        follow = _plain_column(widgets.label(tr('Match design with'), 'key', wrap=True),
                               owner.design_follow_choice, owner.design_follow_note)
        register('follow-design', follow)

        controls = _plain_column(playback, owner.colour_module, self.activation, follow)
        controls.layout().setAlignment(Qt.AlignmentFlag.AlignTop)
        controls.layout().setSpacing(12)
        stage = owner.design_preview_stage
        stage.body.addWidget(widgets.detach_widget(owner.design_moment_choice.view))
        stage.body.addWidget(widgets.detach_widget(owner.design_target_header))
        stage.body.addWidget(widgets.detach_widget(owner.design_custom_toggle))
        stage.body.addWidget(widgets.SideBySide(examples, controls, gap=16,
            beside_threshold=tokens.DESIGN_EDITOR_COLUMNS_MIN_WIDTH))
        stage.body.addWidget(saved)
        register('saved-designs', saved)

        appearance = SectionPanel(tr('Window appearance'), tr('This window'))
        appearance_link = QPushButton(tr('Appearance'))
        appearance_link.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        appearance_link.clicked.connect(lambda: owner.overview_page.open('app'))
        appearance.add(appearance_link)
        appearance_controls.hide()
        owner.design_appearance_link = appearance_link
        register('appearance', appearance)
        layout.addWidget(appearance)

        self.refresh_states()

    def select(self, key, reveal=True):
        match = next(((section, capability) for section, capability in self._records
                      if capability.key == key), None)
        if match is None:
            return False
        section, self._active_capability = match
        for disclosure in self.disclosures:
            if section.isAncestorOf(disclosure):
                disclosure.set_open(True)
        self.owner._ledger_page_selected('design', key)
        if reveal:
            self.scroll.ensureWidgetVisible(section)
        return True

    def refresh_states(self):
        self.sections['saved-designs'].refresh_visibility()
        moment = self.owner._design_scope
        self.shuffle_row.setVisible(moment == 'crossing')
        self.owner.colour_module.setVisible(moment != 'shake')
        self.timing.setVisible(moment != 'shake')
        self.activation.setVisible(moment != 'shake')

    def collapse_all(self):
        for disclosure in self.disclosures:
            disclosure.set_open(False)

    def set_visible_keys(self, keys):
        self._visible_keys = None if keys is None else set(keys)
        self.sections['appearance'].setVisible(self._visible_keys is None or 'appearance' in self._visible_keys)

    def refit(self):
        self.refresh_states()
        self.updateGeometry()
        self.scroll.column_fit.invalidate()


def apply(owner, page_key, page):
    if page_key != 'design':
        return
    scroll = next(view for view in page.findChildren(QScrollArea) if hasattr(view, 'column_fit'))
    column = scroll.column_fit.column
    column.setProperty('grouped_page', True)
    old_ledger = owner._page_ledgers['design']
    old_ledger.back_shortcut.setEnabled(False)
    old_ledger._adapt_timer.stop()
    old_ledger._adapt_timer.timeout.disconnect()
    for item in tuple(old_ledger._inline_controls):
        old_ledger._restore_inline(item)
    for slot in old_ledger._header_toggles.values():
        control, _parent, _layout, _position, _marker, caption, minimum, maximum = slot
        control.setText(caption)
        control.setMinimumWidth(minimum)
        control.setMaximumWidth(maximum)
    legacy = QWidget(page)
    legacy.hide()
    widgets.detach_widget(old_ledger)
    old_ledger.setParent(legacy)
    old_ledger.hide()

    # The old pinned stage owns a resize timer whose closure would reparent it after adaptation.
    # The Grouped wrapper, rather than its retained child, owns responsive pinning.
    for timer in page.findChildren(QTimer, options=Qt.FindChildOption.FindDirectChildrenOnly):
        timer.stop()
        timer.timeout.disconnect()
    owner._prepare_design_stage = scroll.column_fit.fit
    owner._fit_design_stage = scroll.column_fit.invalidate

    header = owner.page_subtitles['design'].parentWidget()
    heading = widgets.take_widget(header.layout())
    subtitle = owner.page_subtitles['design']
    for label in (heading, *heading.findChildren(QLabel)):
        if isinstance(label, QLabel):
            label.setProperty('vernier', 'grouped-page-title')
            label.setFont(theme.font(tokens.TYPE['page_title'], 600))
    title_block = _plain_column(heading, subtitle, owner.profile_indicators['design'])
    title_block.layout().setSpacing(round(tokens.GROUPED['subtitle_gap']))

    layout = column.layout()
    _stash_layout(layout, legacy)
    layout.setContentsMargins(0, round(tokens.GROUPED['page_top']), 0, round(tokens.GROUPED['page_top']))
    layout.setSpacing(round(tokens.GROUPED['section_gap']))
    layout.addWidget(title_block)

    preview = SectionPanel(tr('Selected animation'))
    stage = owner.design_preview_stage
    widgets.embed_card(stage)
    stage.setMinimumHeight(0)
    _stash_layout(stage.body, legacy)
    preview.add(OptionRow(content=stage))
    layout.addWidget(preview)
    stage.body.setSpacing(12)
    stage.body.setAlignment(Qt.AlignmentFlag.AlignTop)

    sharing = SectionPanel(tr('Shared design'))
    switch = owner.same_switches['design']
    switch.setAccessibleName(tr('Share this design across computers'))
    switch.setText('')
    marker = owner.same_markers['design']
    widgets.detach_widget(marker.detail)
    widgets.detach_widget(marker.undo)
    from page_homes import link
    manage = link(owner, N_('Manage design sharing'), 'computers', 'settings-sharing', group='design')
    actions = _plain_column(switch, manage, marker.undo)
    actions.layout().setDirection(QBoxLayout.Direction.LeftToRight)
    sharing.add(OptionRow(control=actions, caption=marker.detail))
    layout.addWidget(sharing)

    grouped = DesignPage(owner, old_ledger, scroll)
    owner._fit_design_stage = grouped.refit
    layout.addWidget(grouped)
    owner.effect_inspector.setParent(legacy)
    owner.effect_inspector.hide()
    owner.design_picker.hide()
    for library in (owner.glow_style_choice, owner.switch_style_choice):
        # Preview galleries use the full family grid; their legacy featured carousels stay hidden.
        widgets.detach_widget(library.featured_scroll)
        library.featured_scroll.setParent(legacy)
        library.featured_scroll.hide()
    grouped.legacy = legacy
    grouped.legacy_ledger = old_ledger
    grouped.preview = preview
    grouped.sharing = sharing
    grouped.refresh_states()
    owner._page_ledgers['design'] = grouped
    owner._capability_ledgers[owner._capability_ledgers.index(old_ledger)] = grouped

    outer = page.layout()
    _stash_layout(outer, legacy, keep=scroll)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    outer.addWidget(scroll)
    page.column_fit = scroll.column_fit
    owner._prepare_design_stage = scroll.column_fit.fit
    stage.show()
    grouped.show()
    scroll.column_fit.invalidate()
