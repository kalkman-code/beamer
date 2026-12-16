"""Grouped Design surfaces keep the native editors, save paths and search roots."""

from types import SimpleNamespace
import AppKit
import widgets
import tokens
from core.i18n import tr, N_
from core.row_descriptions import description_for
from grouped_settings import SectionPanel, OptionRow, DisclosureRow, register_disclosures, destination_link
from row_controls import detach, logical_controls


class _DesignSection(SectionPanel):
    """The Design refresh/search protocol over a Grouped section, without legacy extraction."""

    always_open = True
    inline_control = None

    def __init__(self, owner, key, title, summary, scope):
        super().__init__(title, scope)
        self.owner = owner
        self.key = key
        self.content = self.panel
        self.disclosures = []
        self.visibility_source = None
        self.row = SimpleNamespace(view=self.view, title=self.title,
            summary=SimpleNamespace(text=tr(description_for(key, summary)) if summary else summary), set_narrow=self.set_narrow, toggle=None)

    def set_narrow(self, _narrow):
        # The shell's legacy page-title rule runs before this page-specific width callback.
        self.owner.page_titles['design'].set(size=tokens.TYPE['page_title'])

    def _owner_hidden(self):
        return self.visibility_source is not None and self.visibility_source.isHidden()

    @property
    def is_open(self):
        return not self.view.isHidden()

    def set_open(self, opened):
        if opened:
            for disclosure in self.disclosures:
                disclosure.set_open(True)

    def collapse(self):
        self.refresh()

    def refresh(self):
        super().refresh()
        self.view.setHidden_(self._owner_hidden())
        if self.key == 'trackpad':
            for disclosure in self.disclosures:
                disclosure.well.set_enabled(self.owner.haptics_box.value)

    def control_views(self):
        return logical_controls(self.panel)


def _switch_row(control, description='', *, inline=False):
    accessible_title = control.words.text
    control.view.setAccessibilityLabel_(accessible_title)
    control.words.view.setHidden_(True)
    control.view.setHidden_(False)
    if inline:
        row = OptionRow(accessible_title, control.view, description, row_height=42,
                        padding=3, reading_minimum=0, wrap_title=True)
        row.set_inset(0)
        return row
    return OptionRow(accessible_title, control.view, description)


def _menu_row(title, choice):
    row = widgets.stack(False, spacing=10)
    caption = widgets.Label(title, tokens.TYPE['note'], ink='ink_2', wrap=True)
    caption.view.widthAnchor().constraintEqualToConstant_(tokens.DESIGN_EDITOR_LABEL_WIDTH).setActive_(True)
    detach(choice.view)
    # The spacer takes spare width while the native menu keeps its measured caption width.
    for view in (caption.view, choice.view, widgets.box()):
        row.addArrangedSubview_(view)
    # The 30-point menu wrapper is taller than its native popup. Centre the
    # face itself so its spare space cannot move above or below the caption.
    align = choice.popup.centerYAnchor().constraintEqualToAnchor_(caption.view.centerYAnchor())
    align.setPriority_(999)
    align.setActive_(True)
    return row


def _top_aligned(content):
    column = widgets.box()
    column.addSubview_(content)
    # The two columns share a height. Keep spare space below the shorter
    # stack instead of distributing it among its segmented controls.
    fit = content.heightAnchor().constraintEqualToConstant_(0)
    fit.setPriority_(AppKit.NSLayoutPriorityFittingSizeCompression)
    AppKit.NSLayoutConstraint.activateConstraints_([
        fit,
        content.leadingAnchor().constraintEqualToAnchor_(column.leadingAnchor()),
        content.trailingAnchor().constraintEqualToAnchor_(column.trailingAnchor()),
        content.topAnchor().constraintEqualToAnchor_(column.topAnchor()),
        column.bottomAnchor().constraintGreaterThanOrEqualToAnchor_(content.bottomAnchor()),
    ])
    return column


def apply(owner, page_key, page):
    if page_key != 'design':
        return
    body = owner.page_bodies[page_key]
    header = body.arrangedSubviews()[0]
    for view in list(body.arrangedSubviews())[1:]:
        detach(view)
    header.setSpacing_(tokens.GROUPED['subtitle_gap'])
    body.setSpacing_(tokens.GROUPED['section_gap'])
    owner.page_titles['design'].set(size=tokens.TYPE['page_title'])
    owner.design_sections = []
    owner.grouped_design_panels = {}
    owner.grouped_design_disclosures = []

    def section(key, title, summary='', scope=''):
        result = _DesignSection(owner, key, tr(title), tr(summary), tr(scope))
        widgets.add(body, result.view)
        owner.grouped_design_panels[key] = result
        owner.design_sections.append(result)
        return result

    editor = section('preview', tr('Selected animation'))
    owner.grouped_design_preview = editor
    owner.grouped_design_header = header
    editor.add(OptionRow(content=owner.design_browse))
    target = owner.design_target_header
    detach(target)
    detach(owner.design_custom_row)
    detach(owner.design_preview_details)
    owner.design_browse.insertArrangedSubview_atIndex_(target, 1)
    owner.design_browse.insertArrangedSubview_atIndex_(owner.design_custom_row, 2)
    target.widthAnchor().constraintEqualToAnchor_(owner.design_browse.widthAnchor()).setActive_(True)
    target_link = destination_link(owner, N_('Open the crossing map'), 'crossing', 'map',
        peer=lambda: owner._design_target[0])
    widgets.add(target, target_link.view, full_width=False)
    # The old stage had a full-width constraint independent of the stack's fill.
    for constraint in list(owner.design_browse.constraints()):
        if constraint.firstItem() == owner.design_preview_details and constraint.secondItem() == owner.design_browse:
            constraint.setActive_(False)
    yield

    examples = widgets.stack(spacing=12)
    widgets.add(examples, owner.design_preview_details)
    style_list = widgets.stack(spacing=6)
    widgets.add(style_list, widgets.Label(tr('Animation styles'), tokens.TYPE['option'], 600, wrap=True).view)
    detach(owner.design_library)
    widgets.add(style_list, owner.design_library)
    widgets.add(examples, style_list)

    controls = widgets.stack(spacing=12)
    playback = widgets.stack(spacing=8)
    for view in (owner.follow_banner, owner.length_row, owner.size_row):
        detach(view)
        widgets.add(playback, view)
    owner.effect_method_view = _menu_row(tr('Preview at'), owner.effect_method_select)
    widgets.add(playback, owner.effect_method_view)
    detach(owner.place_note.view)
    widgets.add(playback, owner.place_note.view)
    detach(owner.notch_row)
    widgets.add(playback, owner.notch_row)
    owner.frame_rate_row = _menu_row(tr('Animation frame rate'), owner.frame_rate_select)
    widgets.add(playback, owner.frame_rate_row)
    widgets.add(controls, playback)
    detach(owner.colour_module)
    widgets.add(controls, owner.colour_module)
    yield

    activation = widgets.stack(spacing=4)
    editor.shuffle_row = _switch_row(owner.shuffle_styles_switch, tr('Picks a style each time you cross.'), inline=True)
    editor.activation_row = _switch_row(owner.glow_box, tr('Controls crossing and landing effects.'), inline=True)
    editor.landing_row = _switch_row(owner.landing_box, tr('Marks arrivals from keys and menus.'), inline=True)
    owner._shuffle_module = editor.shuffle_row.view
    for row in (editor.shuffle_row, editor.activation_row, editor.landing_row):
        widgets.add(activation, row.view)
    widgets.add(controls, activation)

    follow = widgets.stack(spacing=6)
    widgets.add(follow, widgets.Label(tr('Match design with'), tokens.TYPE['option'], 600, wrap=True).view)
    for view in (owner.follow_host, owner.follow_note.view):
        detach(view)
        widgets.add(follow, view)
    widgets.add(controls, follow)
    column_minimum = (tokens.DESIGN_EDITOR_COLUMNS_MIN_WIDTH - 16) / 2
    examples_column, controls_column = _top_aligned(examples), _top_aligned(controls)
    columns = widgets.SideBySide(examples_column, controls_column, column_minimum, column_minimum, gap=16)
    equal_columns = examples_column.widthAnchor().constraintEqualToAnchor_(controls_column.widthAnchor())
    equal_columns.setPriority_(999)
    widgets.add(owner.design_browse, columns.view)
    widgets.add(owner.design_browse, owner.saved_designs_row)
    def fit_editor():
        owner.window.contentView().layoutSubtreeIfNeeded()
        # The horizontal stack can hold the document wider than its clip view.
        # Use the space inside the visible page insets when deciding to stack.
        browse = owner.design_browse
        columns.update_orientation(widgets.available_column_width(browse, browse.bounds().size.width))
        horizontal = columns.orientation() == AppKit.NSUserInterfaceLayoutOrientationHorizontal
        columns.view.setDistribution_(
            AppKit.NSStackViewDistributionFillEqually if horizontal
            else AppKit.NSStackViewDistributionFill
        )
        equal_columns.setActive_(horizontal)
    owner._grouped_fit_design_preview = fit_editor
    owner.grouped_design_anchors = {
        'styles': (tr('Animation styles'), style_list),
        'playback': (tr('Playback and placement'), playback),
        'colours': (tr('Colour palette'), owner.colour_module),
        'shuffle': (tr('Shuffle crossing animations'), owner._shuffle_module),
        'on-screen': (tr('On-screen animation'), activation),
        'follow-design': (tr('Match design with'), follow),
        'saved-designs': (tr('Saved designs'), owner.saved_designs_row),
    }
    owner.design_motion_controls = (owner.length_row, owner.size_row, owner.colour_module, activation)
    yield

    sharing = section('sharing', tr('Shared design'))
    actions = widgets.stack(False, spacing=8)
    switch = owner.design_same_switch
    switch.words.view.setHidden_(True)
    switch.view.setAccessibilityLabel_(switch.words.text)
    widgets.add(actions, switch.view, full_width=False)
    widgets.add(actions, destination_link(owner, N_('Manage design sharing'),
        'computers', 'settings-sharing', group='design').view, full_width=False)
    marker = owner.design_same_marker
    detach(marker.detail.view)
    detach(marker.undo_button.view)
    widgets.add(actions, marker.undo_button.view, full_width=False)
    sharing.add(OptionRow(control=actions, caption=marker.detail.view))
    owner.design_shared_heading = sharing.view
    yield

    trackpad = section('trackpad', tr('Trackpad feedback'),
        tr('Set the feedback used when crossing from this Mac.'), tr('This Mac'))
    trackpad.add(_switch_row(owner.haptics_box))
    details = widgets.stack(spacing=tokens.GROUPED['description_gap'])
    ticks = widgets.Label(tr('Ticks at'), tokens.TYPE['child'], 500, wrap=True)
    widgets.add(details, ticks.view)
    for view in (owner.tick_steps_select.view, owner.try_button.view, owner.tick_note.view):
        detach(view)
        widgets.add(details, view)
    widgets.add(details, widgets.note(tr('Press and hold with a finger on the trackpad.')).view)
    owner.tick_note.set(size=tokens.TYPE['small'])
    disclosure = trackpad.add(DisclosureRow(tr('Trackpad feedback details'), details))
    disclosure.ticks_label = ticks
    trackpad.disclosures.append(disclosure)
    owner.grouped_design_disclosures.append(disclosure)
    register_disclosures(owner, 'design', disclosure)
    yield

    appearance = section('appearance', tr('Window appearance'), tr('Choose the look of this window.'), tr('This window'))
    appearance_link = destination_link(owner, N_('Change window appearance in App'), 'app', 'this-window/appearance')
    appearance.add(OptionRow(content=appearance_link.view))
    owner.design_appearance_link = appearance_link
