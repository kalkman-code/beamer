"""Grouped remaining pages with a direct, searchable page ledger."""

from dataclasses import replace
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QComboBox, QWidget, QVBoxLayout, QScrollArea, QLabel, QSlider
import widgets
import tokens
import theme
import feature_previews
from core.i18n import N_, tr
from core.transfer_preview import PAIR_WIDTH
from grouped_settings import SectionPanel, OptionRow, ChildWell, attach_note, is_note, place_note


def _chip(scope):
    """The words beside a section title. A capability's scope is a sentence ("This PC only."); the
    chip names the same scope as every other grouped page does."""
    return tr('This PC') if scope == 'This PC only.' else tr(scope)


def _inline(row):
    """A converted row that already sits inside a card: no second card, no second inset."""
    row.setProperty('vernier', 'plain')
    row.setProperty('grouped', 'inline')
    margins = row.line.contentsMargins()
    row.line.setContentsMargins(0, margins.top(), 0, margins.bottom())
    row.style().unpolish(row)
    row.style().polish(row)
    return row


def _convert_rows(root, owner=None, *, nested=False):
    from app_settings import PropertyRow
    for legacy in list(root.findChildren(QWidget)):
        if not isinstance(legacy, (PropertyRow, widgets.FormRow)):
            continue
        aligns_names = owner is not None and legacy is getattr(owner, 'names_setting_row', None)
        layout = legacy.parentWidget().layout()
        if layout is None or layout.indexOf(legacy) < 0:
            continue
        index = layout.indexOf(legacy)
        following = layout.itemAt(index + 1).widget() if index + 1 < layout.count() else None
        ruler = None
        if isinstance(legacy.control, widgets.Figure) and isinstance(following, QSlider):
            # A readout's ruler belongs inside its row.
            ruler = following
            layout.removeWidget(ruler)
        layout.removeWidget(legacy)
        row = OptionRow(legacy.heading.text(), legacy.control, content=ruler)
        # The legacy heading named its control for assistive technology; the new title takes over.
        if legacy.heading.buddy() is not None:
            row.title.setBuddy(legacy.heading.buddy())
        if isinstance(legacy, PropertyRow):
            widgets.detach_widget(legacy.help)
            row.reading.addWidget(legacy.help)
            row.heading, row.help = row.title, legacy.help
            if owner is not None:
                for key, value in owner.app_setting_rows.items():
                    if value is legacy:
                        owner.app_setting_rows[key] = row
                        if key == "Language":
                            attach_note(row, legacy.help)
                            row.header.setMinimumHeight(0)
                            margins = row.line.contentsMargins()
                            row.line.setContentsMargins(margins.left(), margins.top(),
                                                        margins.right(), round(tokens.GROUPED["description_gap"]))
                        break
        else:
            for note in legacy._notes:
                widgets.detach_widget(note)
                row.reading.addWidget(note)
        if nested:
            _inline(row)
        if aligns_names:
            # Peer controls sit inside the child-row border and trailing inset.
            theme.keep_width_floor(row.control, lambda control=row.control: control.sizeHint().width(), fixed=True)
            margins = row.line.contentsMargins()
            row.line.setContentsMargins(margins.left(), margins.top(), round(tokens.CARD_PADDING) + 1, margins.bottom())
            owner.names_setting_row = row
        layout.insertWidget(index, row)
        legacy.hide()
        widgets.reparent(legacy, root)
    if isinstance(root, widgets.Module):
        widgets.embed_card(root)
        root.eyebrow.hide()


def _fill(panel, root):
    """Static property blocks cede their rows; live service modules keep their root."""
    layout = root.layout()
    if layout is None:
        return panel.add(OptionRow(content=root))
    first = None
    views = [layout.itemAt(index).widget() for index in range(layout.count())]
    for view in views:
        if view is None:
            continue
        if isinstance(root, widgets.Module) and view is root.eyebrow:
            continue
        if isinstance(view, OptionRow):
            row = panel.add(view)
        elif is_note(view):
            # A note joins the card of the row it follows; it never gets a card of its own. A note
            # that opens this root starts its own row: the row before it belongs to another setting.
            placed = place_note(panel.rows[-1] if panel.rows and first is not None else None, view)
            row = panel.add(placed) if placed is not None else panel.rows[-1]
        else:
            row = panel.add(OptionRow(content=view))
        if first is None:
            first = row
    return first


def _group_pinned_portal(owner, root):
    portal = owner.pinned_portal_settings
    module = root.findChild(widgets.Module)
    layout = module.body
    enabled = OptionRow(content=portal.enabled)
    # As on the Mac: the choices the switch opens sit in its card's well, its note under them.
    well = enabled.add_well(ChildWell())
    rows = {row.control: row for row in root.findChildren(OptionRow) if row.control is not None}
    for key, label in (("peer", N_("Drop target computer")), ("screen", N_("Screen")),
                       ("position", N_("Position"))):
        control = getattr(portal, key)
        # The legacy caption held a menu at least 320 px wide, past the well's indent at 480 px.
        # A well's menu instead grows to its longest choice up to CHOICE_CAP (Russian needs more
        # than a row menu's 246 px) and narrows with the row to that width in a narrow window.
        control.setProperty("setting_caption", None)
        control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        row = OptionRow(tr(label), control, child=True, full_caption="large-text")
        row._control_room = widgets.CHOICE_CAP
        widgets.cap_choice_to_contents(control, 120)
        previous = rows[control]
        layout.removeWidget(previous)
        previous.hide()
        previous.control = None
        if key == "peer":
            attach_note(row, widgets.label(tr("Files dropped on the target are offered to this computer."), "note", wrap=True))
        well.add(row)
    figure = portal.idle_opacity_figure
    opacity = OptionRow(tr("Visibility when idle"), figure, child=True, content=portal.idle_opacity)
    previous = rows[figure]
    layout.removeWidget(previous)
    previous.hide()
    previous.control = None
    attach_note(opacity, widgets.label(tr("Set how visible the drop target is when the pointer is away from it."), "note", wrap=True))
    well.add(opacity)
    well.add(OptionRow(content=portal.receive, child=True))
    attach_note(enabled, portal.note)
    layout.addWidget(enabled)
    layout.addWidget(OptionRow(content=portal.status))


class _Page(QWidget):
    def __init__(self, owner, key, old):
        super().__init__()
        self.setProperty('vernier', 'plain')
        self._active_capability = None
        self._visible_keys = None
        self.always_open = True
        self._records, self.sections, self.disclosures = [], {}, []
        self._search_targets = {}
        self.legacy = old
        old._retired = True
        old.hide()
        old._adapt_timer.stop()
        for item in list(old._inline_controls):
            old._restore_inline(item)
        # Conversion extracts controls from their original rows. Retire their old
        # page observers while those descendants still belong to the original roots.
        for _item, capability in old._records:
            for view in (capability.controls, *capability.controls.findChildren(QWidget)):
                view.removeEventFilter(old)
        self._on_select = lambda value: owner._ledger_page_selected(key, value)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        app_groups = {}
        for _item, capability in old._records:
            root = capability.controls
            root.setMinimumHeight(0)
            root.setMaximumHeight(16777215)
            _convert_rows(root, owner if key == 'app' else None, nested=key != 'app')
            if key == 'app':
                title = ('This window' if capability.key in ('appearance', 'window-size', 'language') else
                         'Startup and window' if capability.key in ('startup', 'tray') else 'Support')
                panel = app_groups.get(title)
                if panel is None:
                    panel = SectionPanel(tr(title))
                    layout.addWidget(panel)
                    app_groups[title] = panel
                self._search_targets[capability.key] = _fill(panel, root)
            elif key == 'advanced' and capability.key == 'frame-rate':
                # As on the Mac: an Animation section whose one row names the setting and holds
                # its switch at the row's edge, centred, instead of a bare switch atop an empty card.
                panel = SectionPanel(tr('Animation'), _chip(capability.scope))
                panel.add(OptionRow(tr('Frame rate'), owner.frame_rate_choice.view))
                root.hide()
                layout.addWidget(panel)
            else:
                if key == 'transfers' and capability.key == 'pinned-portal':
                    _group_pinned_portal(owner, root)
                if key == 'advanced':
                    # The section's scope chip already says This PC; an inner card and eyebrow
                    # repeated it and inset the rows a second time.
                    for module in root.findChildren(widgets.Module):
                        module.eyebrow.hide()
                        widgets.embed_card(module)
                if key == 'transfers':
                    # A section named as its block is ("Clipboard", "Pinned portal") needs the name
                    # once. A heading that carries the Alpha mark stays, to keep the mark.
                    for module in root.findChildren(widgets.Module):
                        if (module.eyebrow.text().casefold() == tr(capability.title).casefold()
                                and not isinstance(module.eyebrow.parentWidget(), widgets._AlphaLine)):
                            module.eyebrow.hide()
                panel = SectionPanel(tr(capability.title), _chip(capability.scope))
                if key == 'transfers' and capability.key == 'file-sending':
                    picture = feature_previews.picture(capability.key)
                    gap = round(tokens.SIDE_BY_SIDE_GAP)
                    pair = widgets.SideBySide(picture, root, gap=gap, beside_threshold=2 * PAIR_WIDTH + gap)
                    for view in (picture, root):
                        pair.layout().setAlignment(view, Qt.AlignmentFlag.AlignTop)
                    panel.add(OptionRow(content=pair))
                if key == 'transfers' and capability.key == 'file-receiving':
                    panel.add(OptionRow(content=feature_previews.picture(capability.key)))
                if key == 'transfers' and capability.key == 'pinned-portal':
                    # Its rows are cards of their own, as on the Mac. A card round them left the
                    # well's menu too narrow at 480 px for a localised computer name.
                    panel.body.addWidget(widgets.detach_widget(root))
                elif key != 'transfers' or capability.key != 'file-sending':
                    content = OptionRow(content=root)
                    if key == 'advanced':
                        holder = content.body.itemAt(1).widget()
                        margins = holder.layout().contentsMargins()
                        holder.layout().setContentsMargins(margins.left(), 0, margins.right(), margins.bottom() + 10)
                    panel.add(content)
                root.show()
                layout.addWidget(panel)
            capability = replace(capability, controls=panel)
            self.sections[capability.key] = panel
            self._records.append((panel, capability))
            for view in (root, *root.findChildren(QWidget)):
                view.removeEventFilter(old)
        # Queued legacy fits must not claim the controls after the page has moved them.
        old._records = []
        old._group_roots = []
        old._active_capability = None
        old._adapt_timer.stop()
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
        self.back_shortcut.activated.connect(self.collapse_all)

    def select(self, key, reveal=True):
        match = next(((section, cap) for section, cap in self._records if cap.key == key), None)
        if match is None:
            return False
        section, self._active_capability = match
        self._on_select(key)
        if reveal:
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                parent.ensureWidgetVisible(section)
        return True

    def refresh_states(self):
        for panel in self.sections.values():
            for row in panel.rows:
                if isinstance(row, OptionRow):
                    row.refresh_visibility()

    def collapse_all(self):
        for disclosure in self.disclosures:
            disclosure.set_open(False)

    def refit(self):
        self.updateGeometry()

    def _open_sheet(self):
        # Existing language actions request that their restart controls become visible.
        if self._active_capability is not None:
            self.select(self._active_capability.key, reveal=True)


def apply(owner, page_key, page):
    owner.__dict__.setdefault('remaining_panels', {})[page_key] = []
    if page_key == 'parity':
        page.grouped()
        return
    column = page.column_fit.column
    layout = column.layout()
    layout.setAlignment(Qt.AlignmentFlag.AlignTop)
    first = widgets.take_widget(layout)
    subtitle = widgets.take_widget(layout)
    header = QWidget()
    header.setProperty('vernier', 'plain')
    heading = QVBoxLayout(header)
    heading.setContentsMargins(0, 0, 0, 0)
    heading.setSpacing(round(tokens.GROUPED['subtitle_gap']))
    heading.addWidget(first)
    heading.addWidget(subtitle)
    if page_key == 'computers':
        heading.addWidget(widgets.detach_widget(owner.profile_indicators['computers']))
    for title in ([first] if isinstance(first, QLabel) else first.findChildren(QLabel)):
        if title.property('vernier') == 'heading':
            title.setFont(theme.font(tokens.TYPE['page_title'], 600))
            title.setProperty('vernier', 'grouped-page-title')
    layout.insertWidget(0, header)
    layout.setSpacing(round(tokens.GROUPED['section_gap']))
    owner.__dict__.setdefault('remaining_headers', {})[page_key] = header
    if page_key in ('app', 'transfers', 'advanced'):
        old = owner._page_ledgers[page_key]
        index = layout.indexOf(old)
        layout.removeWidget(old)
        replacement = _Page(owner, page_key, old)
        layout.insertWidget(index, replacement)
        old.setParent(replacement)
        old.hide()
        owner._page_ledgers[page_key] = replacement
        if old in owner._capability_ledgers:
            owner._capability_ledgers[owner._capability_ledgers.index(old)] = replacement
        owner.remaining_panels[page_key] = list(replacement.sections.values())
    elif page_key == 'mobile':
        owner.mobile_page.grouped()
        if hasattr(owner, 'mobile_access_page'):
            owner.mobile_access_page.grouped()
        # Mobile has additional live hosts (Pocket download, pairing, phone peers).
        _convert_rows(column)
    elif page_key == 'computers':
        roots = [owner.machines, owner.machine_name_module]
        if hasattr(owner, 'single_machine_module'):
            roots.insert(1, owner.single_machine_module)
        for root in roots:
            title = getattr(root, 'section_title', None) or (root.eyebrow.text() if hasattr(root, 'eyebrow') else tr('Computers'))
            _convert_rows(root, owner, nested=True)
            panel = SectionPanel(title)
            index = layout.indexOf(root)
            layout.removeWidget(root)
            panel.add(OptionRow(content=root))
            layout.insertWidget(index, panel)
            owner.remaining_panels[page_key].append(panel)
    column.setProperty('grouped_page', True)
