"""Each page's most-changed settings, grouped by page, each with its own quick control and a way in."""
import math

import AppKit
import macos_compat
import objc
from core import crossing_state, feature_flags, node_mode, node_overview, overview, peerlist, profiles
from core.i18n import N_, tr, trn
from core.row_descriptions import SETTINGS_CHEVRON_GAP, SETTINGS_ROW_HEIGHT
import highlight_style
import dock_visibility
import pages
import theme
import tokens
import widgets
from grouped_settings import OptionRow, SectionPanel
from row_controls import detach

# The native ledger keeps a few destinations under its own names.
_NATIVE = {'shuffle': ('design', 'shuffle'), 'appearance': ('app', 'appearance')}
ROW_HEIGHT = SETTINGS_ROW_HEIGHT
# The compact quick-control rows on the Overview cards (and the Node mode row) have a lower floor.
QUICK_ROW_HEIGHT = 32


class _Hover(widgets._StatePressable):
    """A way into a page, with a pointing hand over the link."""

    underline = None

    def isFlipped(self):
        return True

    def resetCursorRects(self):
        self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.pointingHandCursor())

    @objc.python_method
    def set_hovered(self, hovered):
        objc.super(_Hover, self).set_hovered(hovered)
        if self.underline is not None:
            text = AppKit.NSMutableAttributedString.alloc().initWithAttributedString_(
                self.underline.attributedStringValue())
            text.addAttribute_value_range_(AppKit.NSUnderlineStyleAttributeName, int(self.hovered),
                                           (0, text.length()))
            self.underline.setAttributedStringValue_(text)


class _Link:
    """A setting caption that opens its detailed controls."""

    def __init__(self, title, callback, weight=400, text_only=False):
        self.view = widgets.pressable(callback, cls=_Hover)
        self.view.layer().setCornerRadius_(6)
        self.view.ring_inset = 0
        line = widgets.stack(False, spacing=SETTINGS_CHEVRON_GAP)
        line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.words = widgets.Label(title, theme.TYPE['body'], weight=weight)
        if text_only:
            self.view.underline = self.words.view
        line.addArrangedSubview_(widgets.hug(self.words.view, AppKit.NSLayoutPriorityRequired))
        self.chevron = widgets.Label('›', theme.TYPE['body'] + 3, weight=700, ink='signal')
        widgets.add(line, widgets.hug(self.chevron.view), full_width=False)
        if not text_only:
            line.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self.view.addSubview_(line)
        insets = highlight_style.COMPACT_LINK_INSETS if text_only else highlight_style.LINK_INSETS
        widgets.pin(line, self.view, insets)
        self.minimum = self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(28)
        self.minimum.setActive_(True)
        self.set_title(title)

    def set_title(self, title):
        self.title = title
        self.words.set(title)
        self.view.setAccessibilityLabel_(title + ' ›')
        self.view.setAccessibilityHelp_(tr('Open this setting'))


class _LatencyHistory(widgets.Spark):
    seconds = overview.LATENCY_SECONDS
    show_events = True

    def drawRect_(self, _rect):
        size = self.bounds().size
        width, height = size.width, size.height
        ticks, bins, spikes, spikes_at, average = overview.chart_data(self.samples, self.ages, self.seconds, width)
        font_size = theme.TYPE['small']
        values = [widgets.attributed(tr('{value} ms').format(value=f'{tick:g}'), font_size, ink='ink_2')
                  for tick in ticks]
        times = [widgets.attributed(label, font_size, ink='ink_2')
                 for label in overview.history_axis_labels(self.seconds)]
        label_height = max(label.size().height for label in values + times)
        left = max(label.size().width for label in values) + 9
        lane = 22 if bins and self.show_events else 0
        axis_room = label_height + 8
        right = width - 12
        spike_caption = None
        if spikes:
            # One caption for the highest off-scale reading. The other readings keep their
            # markers and timeline events even when they are only a pixel apart.
            spike_age, spike_value = max(spikes, key=lambda spike: (spike[1], -spike[0]))
            label = widgets.attributed(tr('{value} ms').format(value=f'{spike_value:g}'),
                                       font_size, ink='amber')
            if label.size().width <= right - left:
                spike_caption = label
        caption_height = spike_caption.size().height if spike_caption is not None else 0
        top = max(label_height / 2 + 4, caption_height + 4)
        bottom = height - axis_room - lane
        span, vertical = right - left, bottom - top
        if span <= 0 or vertical <= 0:
            return
        empty_label = None if bins else widgets.attributed(tr('Not measured'), theme.TYPE['body'], ink='ink_2')
        empty_rect = None
        if empty_label is not None:
            size = empty_label.size()
            empty_rect = AppKit.NSMakeRect((left + right - size.width) / 2 - 8,
                                           (top + bottom - size.height) / 2 - 4,
                                           size.width + 16, size.height + 8)
        stroke = AppKit.NSBezierPath.strokeLineFromPoint_toPoint_

        def grid_line(start, end):
            if empty_rect is None:
                stroke(start, end)
                return
            x1, y1 = start
            x2, y2 = end
            x_min, x_max = AppKit.NSMinX(empty_rect), AppKit.NSMaxX(empty_rect)
            y_min, y_max = AppKit.NSMinY(empty_rect), AppKit.NSMaxY(empty_rect)
            if y1 == y2 and y_min <= y1 <= y_max and x1 < x_max and x2 > x_min:
                if x1 < x_min:
                    stroke(start, (x_min, y1))
                if x_max < x2:
                    stroke((x_max, y1), end)
            elif x1 == x2 and x_min <= x1 <= x_max and y1 < y_max and y2 > y_min:
                if y1 < y_min:
                    stroke(start, (x1, y_min))
                if y_max < y2:
                    stroke((x1, y_max), end)
            else:
                stroke(start, end)

        theme.colour('rule').setStroke()
        previous_y = bottom + label_height + 2
        for index, label in enumerate(values):
            y = bottom - index * vertical / (len(values) - 1)
            grid_line((left, y), (right, y))
            if index and index < len(values) - 1 and min(previous_y - y, y - top) < label_height + 2:
                continue
            if index == 0 and vertical < label_height + 2:
                continue
            label.drawAtPoint_((left - label.size().width - 6, y - label.size().height / 2))
            previous_y = y

        previous_end = left
        last_start = right - times[-1].size().width
        for index, label in enumerate(times):
            x = left + index * span / (len(times) - 1)
            grid_line((x, top), (x, bottom))
            size = label.size()
            start = left if index == 0 else last_start if index == len(times) - 1 else x - size.width / 2
            if index < len(times) - 1 and (start < previous_end or start + size.width + 4 > last_start):
                continue
            label.drawAtPoint_((start, bottom + 4))
            previous_end = start + size.width + 4

        if empty_label is not None:
            size = empty_label.size()
            empty_label.drawAtPoint_((AppKit.NSMidX(empty_rect) - size.width / 2,
                                      AppKit.NSMidY(empty_rect) - size.height / 2))
            return

        def position(value):
            return bottom - min(value, ticks[-1]) / ticks[-1] * vertical

        def x_at(age):
            return right - span * age / self.seconds

        def path_for(points):
            path = AppKit.NSBezierPath.bezierPath()
            path.moveToPoint_(points[0])
            for point in points[1:]:
                path.lineToPoint_(point)
            return path

        upper = [(x_at(age), position(high)) for age, low, middle, high in bins]
        lower = [(x_at(age), position(low)) for age, low, middle, high in reversed(bins)]
        band = path_for(upper + lower)
        band.closePath()
        theme.colour('signal_dim').setFill()
        band.fill()
        average_y = position(float(average))
        theme.colour('ink_3').setStroke()
        for x in range(int(left), int(right), 8):
            AppKit.NSBezierPath.strokeLineFromPoint_toPoint_((x, average_y), (min(x + 4, right), average_y))
        # The Average readout names the dashed line; a label on the plot would repeat it.
        points = [(x_at(age), position(middle)) for age, low, middle, high in bins]
        path = path_for(points)
        path.setLineWidth_(2)
        theme.colour('signal').setStroke()
        theme.colour('signal').setFill()
        path.stroke()
        point = points[-1]
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((point[0] - 2.5, point[1] - 2.5), (5, 5))).fill()
        theme.colour('amber').setFill()
        for age, _value in spikes:
            x = x_at(age)
            marker = path_for([(x, top), (x - 4, top + 6), (x + 4, top + 6)])
            marker.closePath()
            marker.fill()
        if spike_caption is not None:
            x = min(x_at(spike_age) + 6, right - spike_caption.size().width)
            spike_caption.drawAtPoint_((x, top - caption_height))
        if lane:
            center = bottom + axis_room + lane / 2
            for age, kind in self.events + spikes_at:
                x = x_at(age)
                colour = theme.colour({'crossing': 'ink_2', 'spike': 'amber', 'reconnect': 'fault'}[kind])
                colour.setStroke()
                colour.setFill()
                if kind == 'crossing':
                    AppKit.NSBezierPath.strokeLineFromPoint_toPoint_((x, center - 4), (x, center + 4))
                elif kind == 'spike':
                    AppKit.NSBezierPath.bezierPathWithOvalInRect_(((x - 2.5, center - 2.5), (5, 5))).fill()
                else:
                    marker = path_for([(x, center - 4), (x + 4, center), (x, center + 4), (x - 4, center)])
                    marker.closePath()
                    marker.fill()


CHART_MIN_HEIGHT = 90
CHART_MAX_HEIGHT = 160
CHART_ASPECT_DIVISOR = 4


def chart_height_for_width(width):
    """Scale chart height with its width (~1:4 aspect), clamped to [90, 160] pt."""
    if width <= 0:
        return CHART_MIN_HEIGHT
    return max(CHART_MIN_HEIGHT, min(CHART_MAX_HEIGHT, round(width / CHART_ASPECT_DIVISOR)))


# With "settings" on the end a link no longer fits beside its setting, so the cards grow past
# their column; the tooltip keeps the full wording.
SHORT_LINKS = {
    'crossing': N_('Open Crossing'),
    'input': N_('Open Keys & mouse'),
    'send': N_('Open Transfers'),
    'receive': N_('Open Transfers'),
    'files': N_('Open Transfers'),
}


class OverviewPage:
    def __init__(self, owner, body, heading):
        for _ in self._build(owner, body, heading):
            pass

    @classmethod
    def prepare(cls, owner, body, heading):
        page = cls.__new__(cls)
        yield from page._build(owner, body, heading)
        return page

    def _build(self, owner, body, heading):
        self.owner = owner
        self.rows, self.values, self.controls, self.reasons, self.links = {}, {}, {}, {}, {}
        self.groups, self.headings, self.captions = {}, {}, {}
        self.sections = {}
        self.options = {}
        self.body = body
        self.column_width = 0
        self.body_height = 0
        self.live_fields = {}
        self._field_data = ()
        self._field_keys = ()
        self._section_keys = ()
        self._fold_spacing_after = None
        self._audio_available = False
        self._audio_fault = False
        self._retry_save = None
        self._has_desktops = False
        self._measured = set()
        body.setSpacing_(overview.SECTION_GAP)
        self.attention = self._attention()
        heading.arrangedSubviews()[1].setHidden_(True)
        self.groups['profile'] = self._profile()
        self.header = widgets.SideBySide(heading, self.attention, 318, 282, gap=8)
        widgets.add(body, self.header.view)
        yield
        settings = self._box('every-page', N_('Every page'))
        self.profile_scope = widgets.Label(tr('Profile and Node set every page: Crossing to Computers.'),
                                           theme.TYPE['small'], ink='ink_2', wrap=True)
        self.profile_scope.view.setIdentifier_('overview-profile-scope')
        settings.heading.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        settings.heading.insertArrangedSubview_atIndex_(self.profile_scope.view, 1)
        settings.add(OptionRow(content=self.groups['profile'], padding=tokens.GROUPED['title_gap']))
        self._build_node(settings)
        widgets.add(body, settings.view)
        yield
        self.feedback = widgets.stack(spacing=4)
        self.feedback.setIdentifier_('overview-feedback')
        widgets.add(body, self.feedback)
        self.feedback.setHidden_(True)
        self.panel = widgets.stack(spacing=8)
        self.panel.setIdentifier_('overview-groups')
        for group, name, rows in overview.GROUPS:
            if group == 'app':
                rows = (*rows, ('tray', N_('Show in menu bar'), 'switch'))
            self.groups[group] = (self._connection(group, name) if group == 'computers'
                                  else self._group(group, name, rows).view)
            yield
        self.card = self.groups['computers']
        widgets.add(self.panel, self.card)
        self.fields = widgets.stack(spacing=overview.FACT_GAP)
        self.quick = widgets.stack(spacing=8)
        widgets.add(self.panel, self.fields)
        widgets.add(self.panel, self.quick)
        widgets.add(body, self.panel)
        self.message = widgets.Label('', theme.TYPE['body'], ink='fault', wrap=True)
        self.message.view.setHidden_(True)
        self.retry = widgets.action_button(tr('Retry'), self._retry_failed_save, scale='small', single_line=True)
        self.retry.view.setIdentifier_('overview-save-retry')
        fault_row = widgets.stack(False, spacing=12)
        widgets.add(fault_row, widgets.hug(self.message.view), full_width=False)
        widgets.squeeze(self.message.view)
        widgets.add(fault_row, self.retry.view, full_width=False)
        widgets.add(fault_row, widgets.hug(widgets.box(), 1), full_width=False)
        self.save_fault = widgets.box(fill='panel', stroke='fault', radius=8)
        self.save_fault.setIdentifier_('overview-save-fault')
        self.save_fault.addSubview_(fault_row)
        widgets.pin(fault_row, self.save_fault, (6, 12, 6, 12))
        self.save_fault.setHidden_(True)
        self._save_fault_width = self.save_fault.widthAnchor().constraintEqualToAnchor_constant_(
            owner.page_host.widthAnchor(), -2 * tokens.GROUPED['column_inset'])
        self.fields.setHidden_(True)

    def sync_save_fault(self):
        host = self.owner.page_host
        show = self.owner.page == 'overview' and bool(self.message.text)
        mounted = self.save_fault.superview() == host
        if show == mounted:
            return False
        self.save_fault.setHidden_(not show)
        if show:
            host.insertArrangedSubview_atIndex_(self.save_fault, 0)
            self._save_fault_width.setActive_(True)
        else:
            self._save_fault_width.setActive_(False)
            detach(self.save_fault)
        return True

    def _set_save_fault(self, error='', retry=None):
        self._retry_save = retry
        self.message.set(error)
        self.message.view.setHidden_(not error)
        if self.sync_save_fault():
            self.owner._fit_overview()

    def _retry_failed_save(self):
        if self._retry_save is not None:
            self._retry_save()

    # Building

    def _profile(self):
        bar = widgets.stack(spacing=2)
        bar.setIdentifier_('overview-group-profile')
        actions = widgets.stack(False, spacing=6)
        actions.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        # Leave room for the native Manage button title beyond its trailing alignment edge.
        actions.setEdgeInsets_(AppKit.NSEdgeInsetsMake(0, 0, 0, 4))
        title = widgets.Label(tr('Profile'), theme.TYPE['body'], 600)
        title.view.setIdentifier_('overview-heading-profile')
        title.view.setAccessibilityRole_(macos_compat.heading_role(AppKit))
        widgets.add(actions, widgets.hug(title.view), full_width=False)
        self.profile_chips = widgets.stack(False, spacing=6)
        self.profile_chips.setIdentifier_('overview-control-profile')
        self.profile_chips.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.profile_choices, self.active_profile = [], None
        self.profile_buttons = []
        widgets.add(actions, self.profile_chips, full_width=False)
        self.profile_more = widgets.action_button(tr('More profiles'), self._show_more_profiles, single_line=True)
        widgets.add(actions, self.profile_more.view, full_width=False)
        self.profile_more.view.setHidden_(True)
        self.profile_new = widgets.action_button('+ ' + tr('New profile'), self.owner._profile_name,
                                                single_line=True)
        widgets.add(actions, self.profile_new.view, full_width=False)
        actions.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self.profile_manage = widgets.action_button(tr('Manage profiles'), self._show_profile_menu,
                                                    scale='small', single_line=True)
        self.profile_manage.view.setIdentifier_('overview-profile-manage')
        widgets.add(actions, self.profile_manage.view, full_width=False)
        actions.setIdentifier_('overview-row-profile')
        self.headings['profile'] = title
        self.rows['profile'] = actions
        widgets.add(bar, actions)
        self.profile_note = widgets.Label('', theme.TYPE['body'], ink='fault', wrap=True)
        self.profile_note.view.setHidden_(True)
        widgets.add(bar, self.profile_note.view)
        return bar

    def _box(self, group, name, *, wrap_title=True):
        section = SectionPanel(tr(name), wrap_title=wrap_title, inset_heading=False,
                               fit_heading_frame=group == 'app')
        section.view.setIdentifier_('overview-group-' + group)
        section.title.view.setIdentifier_('overview-heading-' + group)
        self.headings[group] = section.title
        self.sections[group] = section
        return section

    def _group(self, group, name, rows):
        section = self._box(group, name)
        for key, caption, kind in rows:
            actions = widgets.stack(False, spacing=8)
            actions.setAlignment_(AppKit.NSLayoutAttributeCenterY)
            if kind == 'link':
                control = None
            elif kind == 'switch':
                control = widgets.Switch('', lambda value, key=key: self.change(key, value))
                control.view.setIdentifier_('overview-control-' + key)
                control.view.setAccessibilityLabel_(tr(caption))
                control.view.setAccessibilityHelp_(tr('This computer'))
                control.words.view.setHidden_(True)
                widgets.add(actions, control.view, full_width=False)
            else:
                if kind == 'menu':
                    control = widgets.MenuChoice([], on_change=lambda value, key=key: self.change(key, value),
                                                 label=tr(caption), width=120)
                    control.popup.setIdentifier_('overview-control-' + key)
                    control.view.setContentCompressionResistancePriority_forOrientation_(
                        AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationHorizontal)
                    # MenuChoice's 30 pt floor holds its popup at the top of a taller box, so the menu
                    # read about 5 pt above the row's caption. The row's own height suffices.
                    for constraint in control.view.constraints():
                        if (constraint.firstItem() is control.view and constraint.secondItem() is None
                                and constraint.firstAttribute() == AppKit.NSLayoutAttributeHeight
                                and constraint.relation() == AppKit.NSLayoutRelationGreaterThanOrEqual):
                            constraint.setActive_(False)
                    widgets.add(actions, control.view, full_width=False)
                else:
                    value = widgets.Label('', theme.TYPE['body'], ink='ink_2')
                    widgets.add(actions, widgets.hug(value.view), full_width=False)
                    self.values['mobile'] = value
                    control = widgets.action_button(tr('Pair a phone'), lambda: self.change('phones', True), scale='small')
                    control.view.setIdentifier_('overview-control-' + key)
                    widgets.add(actions, control.view, full_width=False)
            if control is not None:
                self.controls[key] = control
                explicit_link = SHORT_LINKS.get(key) or overview.QUICK_LINKS.get(key)
            else:
                explicit_link = None
            link = _Link(tr(explicit_link or caption), lambda key=key: self.open_key(key), weight=600)
            if key in SHORT_LINKS:
                link.view.setToolTip_(tr(overview.QUICK_LINKS[key]))
            link.view.setIdentifier_('overview-link-' + key)
            self.links[key] = link
            row = OptionRow(control=actions if control is not None else None, caption=link.view,
                            row_height=QUICK_ROW_HEIGHT, padding=2,
                            wrap_title=bool(explicit_link))
            row.view.setIdentifier_('overview-row-' + key)
            if explicit_link:
                # The setting wraps beside its menu rather than widening its card.
                row.title_wrap_width = 0
                row.title.set(tr(caption))
                row.title.view.setHidden_(False)
                detach(link.view)
                widgets.add(row.reading, link.view)
            section.add(row)
            self.captions[key] = row.title if explicit_link else link.words
            self.reasons[key] = row.description
            self.rows[key] = row.view
            self.options[key] = row
        if group == 'audio':
            self.audio_note = OptionRow(content=self.reasons['audio'].view, padding=2)
            section.add(self.audio_note)
        return section

    def reflow(self, width, height=None):
        self.column_width = width
        if height is not None:
            self.body_height = height
        self._fit_profiles(width)
        self._fit_node_caption(width)
        self.header.update_orientation(width)
        self.connection_header.update_orientation(width - 2 * tokens.CARD_PADDING)
        notice_height = 0 if self.save_fault.isHidden() else self.save_fault.frame().size.height
        layout_height = self.body_height + notice_height
        compact = width < 650 or 0 < layout_height < 490
        tight = 0 < layout_height < 700
        self.body.setSpacing_(4 if tight else overview.SECTION_GAP)
        self.panel.setSpacing_(4 if tight else 8)
        # Give the quick cards the spare space when the empty chart reaches its height cap.
        empty_chart = not self.spark.samples and 1020 <= width < 1700 and 740 <= layout_height < 950
        extra_gap = 2 if empty_chart and self.save_fault.isHidden() else int(empty_chart)
        self.quick.setSpacing_(8 if tight else overview.SECTION_GAP + extra_gap)
        for section in self.sections.values():
            section.view.setSpacing_(4 if tight else tokens.GROUPED['title_gap'])
        compact_rows = compact or tight or width >= 1180
        columns = overview.section_columns(width, compact=compact_rows)
        groups = overview.GROUPS
        if tight:
            order = ('crossing', 'features', 'mobile', 'app', 'design', 'transfers', 'audio', 'computers')
            groups = sorted(groups, key=lambda group: order.index(group[0]))
        elif columns >= 3:
            order = ('crossing', 'features', 'app', 'design', 'mobile', 'audio', 'transfers', 'computers')
            groups = sorted(groups, key=lambda group: order.index(group[0]))
        if self._fold_spacing_after is not None:
            self.quick.setCustomSpacing_afterView_(AppKit.NSStackViewSpacingUseDefault, self._fold_spacing_after)
            self._fold_spacing_after = None
        for view in (self.card, self.fields):
            self.panel.setCustomSpacing_afterView_(AppKit.NSStackViewSpacingUseDefault, view)
        keys = tuple(key for key, _title, _rows in groups if key != 'computers'
                     and (key != 'mobile' or feature_flags.PHONE_FEATURES)
                     and (key != 'audio' or self._audio_available))
        if (columns, keys) != self._section_keys:
            self._section_keys = (columns, keys)
            for key, _title, _rows in overview.GROUPS:
                if key != 'computers':
                    self.groups[key].setHidden_(key not in keys)
            self._replace_sections(self.quick, [self.groups[key] for key in keys], columns, natural_height=True)
        for key, row in self.options.items():
            if key in self.links:
                row.set_inset(tokens.CARD_PADDING if compact_rows else tokens.CARD_PADDING + 4)
                row.line.setSpacing_(6 if compact_rows else 12)
                row.reading_minimum = self.links[key].words.view.attributedStringValue().size().width + 2
        # A row stacks its menu under its setting once its card is too narrow for both, so a
        # column share below the side-by-side width stacks instead of widening the card.
        card_width = (width - 8 * (columns - 1)) / columns
        for key, row in self.options.items():
            if key in self.links:
                row.arrange(card_width)
        self.pair.set_title(tr('Pair another computer') if self._has_desktops and width >= 550
                            else tr('Pair a computer'))
        self._fit_connection_fields()
        self._fit_connection_actions()
        self._place_feedback(keys)
        if height is not None and height:
            scroll = self.owner.pages['overview']
            clip = scroll.contentView()
            origin = clip.bounds().origin
            self._fit_response(height)
            if tight and keys:
                self._fit_quick_viewport(scroll.documentView(), height)
            if origin.y:
                self.owner.window.contentView().layoutSubtreeIfNeeded()
                clip.scrollToPoint_(clip.constrainScrollPoint_(origin))
                scroll.reflectScrolledClipView_(clip)
        else:
            desired = chart_height_for_width(self.column_width - 2 * tokens.CARD_PADDING)
            if self.spark_height.constant() != desired:
                self.spark_height.setConstant_(desired)

    def _fit_response(self, height):
        content = self.owner.window.contentView()
        content.layoutSubtreeIfNeeded()
        natural = self.body.frame().size.height
        inset = 2 * overview.PAGE_PADDING
        facts = self.fields.fittingSize().height + overview.FACT_GAP if not self.fields.isHidden() else 0
        room = height - natural + self.spark_height.constant() + facts - inset - 5
        spacing = self.connection_body.spacing()
        wide_readouts = self.column_width >= 800
        measured = bool(self.spark.samples)
        needed = max((widgets.attributed(self.owner._shown(value), theme.TYPE['body'], 600).size().width
                      / (1 if key == 'input' else 2) for key, _, value in self._field_data), default=0)
        long_fact = needed + 2 * (tokens.CARD_PADDING + 2) > 218
        first_fact_row = overview.CHART_MIN + overview.FACT_HEIGHT + overview.FACT_GAP
        regular = ((self.metric_strip, measured and wide_readouts, spacing),
                   (self.readout_line.view, measured and not wide_readouts, spacing),
                   (self.events_legend.view, bool(self.spark.samples), spacing),
                   (self.node_note.view, bool(self.node_note.text), tokens.GROUPED['description_gap']))

        def cost(view, visible, gap):
            if visible == (not view.isHidden()):
                return 0
            return ((view.fittingSize().height if visible else -view.frame().size.height)
                    + (gap if visible else -gap))

        identity = self.identity_row
        # Budget the same full layout whether the last pass showed the strip or its compact line.
        spacious = room - sum(cost(*entry) for entry in regular) - cost(identity, True, spacing)
        minimum = overview.CHART_MIN
        if measured and long_fact and 1020 <= self.column_width < 1700 and height < 950:
            minimum = 200 + first_fact_row - overview.CHART_MIN
        short = spacious < minimum
        for view, visible, _gap in regular:
            if short:
                visible = measured and view == self.readout_line.view
            view.setHidden_(not visible)
        self.spark.show_events = not short
        content.layoutSubtreeIfNeeded()
        spare = room + natural - self.body.frame().size.height
        field_room = spare
        if long_fact and 650 <= self.column_width < 800 and height >= 530 and self.save_fault.isHidden():
            field_room = first_fact_row
        elif long_fact and 1020 <= self.column_width < 1700 and height >= 740:
            # Keep the first facts in view while the remaining quick controls can scroll.
            field_room = max(field_room, first_fact_row)
        field_chart = self._fit_fields(field_room, needed)
        self.endpoint.view.setHidden_(not self.endpoint.text or self.column_width < 650
                                      or 'address' in self._field_keys[1])
        desired = chart_height_for_width(self.column_width - 2 * tokens.CARD_PADDING)
        if long_fact and self.column_width >= 650:
            # Wrapped facts change the height of a complete row. Budget the plot against
            # the laid-out cards so quick controls stay in view and tall pages use the space.
            content.layoutSubtreeIfNeeded()
            used = self.fields.fittingSize().height + overview.FACT_GAP if not self.fields.isHidden() else 0
            available = spare - used
            if self.column_width >= 1700:
                desired = max(400, available + 3)
            elif self.column_width >= 1020:
                desired = max(200, min(field_chart, available)) if measured else max(64, min(96, available + 5))
            else:
                minimum = (96 if self.save_fault.isHidden() else 80) if measured else 52
                desired = max(minimum, min(field_chart, available))
        if self.spark_height.constant() != desired:
            self.spark_height.setConstant_(desired)

    def _fit_quick_viewport(self, document, height):
        self.owner.window.contentView().layoutSubtreeIfNeeded()
        rows = self.quick.arrangedSubviews()
        for previous, row in zip((None, *rows), rows):
            for key in self._section_keys[1]:
                section = self.sections[key]
                if not section.view.isDescendantOf_(row):
                    continue
                top = AppKit.NSMinY(section.heading.convertRect_toView_(section.heading.bounds(), document))
                first = section.rows[0].view
                bottom = AppKit.NSMaxY(first.convertRect_toView_(first.bounds(), document))
                if top < height < bottom + 1:
                    # Leave the title with its first control row when space runs out.
                    extra = height - top + 1
                    if previous is None:
                        preceding = self.card if self.fields.isHidden() else self.fields
                        self.panel.setCustomSpacing_afterView_(self.panel.spacing() + extra, preceding)
                    else:
                        self.quick.setCustomSpacing_afterView_(self.quick.spacing() + extra, previous)
                        self._fold_spacing_after = previous
                    return

    def _place_feedback(self, keys):
        # Keep routine audio hints inside the Audio card; only promote an audio fault when a save
        # fault is already pinned at the top and the Audio row itself is shown.
        reason = self.reasons['audio'].view
        audio_shown = ('audio' in keys and not self.groups['audio'].isHidden()
                       and not self.rows['audio'].isHidden())
        reason.setHidden_(not self.reasons['audio'].text or not audio_shown)
        top = audio_shown and not reason.isHidden() and self._audio_fault and not self.save_fault.isHidden()
        if top and not reason.isDescendantOf_(self.feedback):
            detach(reason)
            widgets.add(self.feedback, reason)
        elif not top and reason.isDescendantOf_(self.feedback):
            self.audio_note.add(reason)
        self.sections['audio'].refresh()
        shown = any(not view.isHidden() for view in self.feedback.arrangedSubviews())
        if self.feedback.isHidden() == shown:
            self.feedback.setHidden_(not shown)

    @staticmethod
    def _replace_sections(stack, views, columns, *, natural_height=False):
        for row in stack.arrangedSubviews():
            for item in row.arrangedSubviews():
                if natural_height:
                    for view in item.subviews():
                        view.removeFromSuperview()
                row.removeArrangedSubview_(item)
                item.removeFromSuperview()
            stack.removeArrangedSubview_(row)
            row.removeFromSuperview()
        for index in range(0, len(views), columns):
            row = widgets.stack(False, spacing=8)
            row.setAlignment_(AppKit.NSLayoutAttributeTop)
            band = views[index:index + columns]
            complete = len(band) == columns
            row.setDistribution_(AppKit.NSStackViewDistributionFillEqually if complete
                                 else AppKit.NSStackViewDistributionFill)
            for slot, view in enumerate(band, start=index):
                item = view
                if natural_height:
                    item = widgets.box()
                    item.addSubview_(view)
                    AppKit.NSLayoutConstraint.activateConstraints_([
                        view.topAnchor().constraintEqualToAnchor_(item.topAnchor()),
                        view.leadingAnchor().constraintEqualToAnchor_(item.leadingAnchor()),
                        view.trailingAnchor().constraintEqualToAnchor_(item.trailingAnchor()),
                        item.bottomAnchor().constraintGreaterThanOrEqualToAnchor_(view.bottomAnchor()),
                    ])
                row.addArrangedSubview_(item)
                if not complete:
                    share = overview.section_span(slot, len(views), columns) / columns
                    width = item.widthAnchor().constraintEqualToAnchor_multiplier_constant_(
                        row.widthAnchor(), share, (share - 1) * row.spacing())
                    width.setPriority_(480)
                    width.setActive_(True)
            widgets.add(stack, row)

    def _fit_fields(self, room, needed):
        inset = tokens.CARD_PADDING + 2
        columns, count, chart = overview.dashboard_space(self.column_width, room, needed + 2 * inset + 2,
                                                         len(self._field_data), bool(self.spark.samples))
        fields = self._field_data[:count]
        keys = tuple(key for key, _, _ in fields)
        for key, title, value in fields:
            if key not in self.live_fields:
                card = widgets.card()
                card.setIdentifier_('overview-field-' + key)
                card.heightAnchor().constraintGreaterThanOrEqualToConstant_(overview.FACT_HEIGHT).setActive_(True)
                content = widgets.stack(spacing=3)
                title_label = widgets.Label(title, theme.TYPE['small'], ink='ink_2')
                value_label = widgets.Label('', theme.TYPE['body'], weight=600, wrap=True)
                value_label.view.setContentCompressionResistancePriority_forOrientation_(
                    AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical)
                widgets.add(content, title_label.view)
                widgets.add(content, value_label.view)
                card.addSubview_(content)
                widgets.pin(content, card, (7, inset, 7, inset))
                self.live_fields[key] = (card, value_label)
            _, label = self.live_fields[key]
            shown = self.owner._shown(value)
            label.set(shown)
            label.view.setToolTip_(shown)
        if (columns, keys) != self._field_keys:
            self._field_keys = (columns, keys)
            self._replace_sections(self.fields, [self.live_fields[key][0] for key in keys], columns, natural_height=True)
        self.fields.setHidden_(not keys)
        return chart

    def _build_node(self, section):
        row = widgets.stack(False, spacing=12)
        row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.node_switch = widgets.Switch('', self.change_node)
        self.node_switch.view.setIdentifier_('overview-control-node')
        self.node_switch.set_enabled(False)
        self.node_switch.words.view.setHidden_(True)
        row.addArrangedSubview_(self.node_switch.view)
        self.node_policy = widgets.action_button(tr('Manage selected computer'),
            lambda: self.owner._open_node_parent_policy(self._node_peer), scale='small')
        self.node_policy.view.setIdentifier_('overview-node-policy')
        # Nothing to manage until the first refresh loads the Node state and its computer.
        self._node_peer = None
        self._node_state = node_overview.SwitchState(tr('Node mode'))
        self.node_policy.view.setHidden_(True)
        widgets.add(row, self.node_policy.view, full_width=False)
        self.node_link = _Link(tr('Node mode'), lambda: self.open('computers', 'paired'), weight=600)
        self.node_link.words.view.setIdentifier_('overview-node-caption')
        node = OptionRow(control=row, caption=self.node_link.view, row_height=QUICK_ROW_HEIGHT, padding=4)
        self.node_card = node.view
        self.node_note = widgets.Label('', theme.TYPE['small'], ink='ink_2', wrap=True)
        self.node_status = widgets.Label('', theme.TYPE['small'], ink='ink_2')
        self.node_status_detail = widgets.Label('', theme.TYPE['small'], ink='ink_2', wrap=True)
        self.node_status.view.setIdentifier_('overview-node-status')
        self.node_status_detail.view.setIdentifier_('overview-node-status')
        self.node_status_detail.view.setHidden_(True)
        row.insertArrangedSubview_atIndex_(self.node_status.view, 0)
        node.add(self.node_status_detail.view)
        node.add(self.node_note.view)
        section.add(node)

    def change_node(self, enabled):
        self._change_node(self._node_state, enabled)

    def _change_node(self, state, enabled):
        if state != self._node_state:
            self._set_save_fault()
            return
        session = getattr(self.owner.controller, 'node_session', None)
        try:
            if node_overview.change(session, state, enabled):
                self._set_save_fault()
                self.refresh()
                self.owner._restart_for_node_mode()
                return
        except (OSError, ValueError, RuntimeError):
            self._set_save_fault(tr('The change could not be saved. Try again here.'), lambda: self._change_node(state, enabled))
        self.refresh()

    def refresh_node(self, settings, peer_id):
        self._node_peer = peer_id or next((peer['id'] for peer in peerlist.desktops(settings.get('peers', []))), None)
        session = getattr(self.owner.controller, 'node_session', None)
        try:
            state = node_overview.snapshot(session, settings, self._node_peer)
        except (OSError, ValueError, RuntimeError):
            state = node_overview.SwitchState(tr('Node mode'), tr('Unavailable'))
        self._node_state = state
        caption, note = overview.node_copy(settings, self._node_peer, state)
        self._node_caption = self.owner._shown(caption)
        self.node_link.view.enabled = state.manage
        self.node_note.set(self.owner._shown(note))
        self.node_note.view.setHidden_(not note)
        self.node_switch.value = state.checked
        self.node_switch.set_enabled(state.enabled)
        if state.manage:
            self.node_policy.set_title(overview.node_policy_label(settings, self._node_peer))
        self.node_policy.view.setHidden_(not state.manage)
        status = self.owner._shown(state.status)
        self.node_status.set(status)
        self.node_status_detail.set(status)
        self._fit_node_caption(self.column_width)
        for link in self.links.values():
            link.view.enabled = not state.checked
        self.attention_link.view.enabled = not state.checked
        self.pair.set_enabled(not state.checked)
        self.controls['phones'].set_enabled(not state.checked)
        if state.checked:
            for control in self.controls.values():
                if isinstance(control, widgets.MenuChoice):
                    control.popup.setEnabled_(False)
                else:
                    control.set_enabled(False)

    def _fit_node_caption(self, width):
        caption = getattr(self, '_node_caption', tr('Node mode'))
        controls = 88 + (0 if self.node_policy.view.isHidden() else self.node_policy.view.fittingSize().width + 12)
        status_width = self.node_status.view.attributedStringValue().size().width + 4
        short_caption = tr('Node mode')
        minimum = widgets.attributed(short_caption, theme.TYPE['body'], 600).size().width
        below_controls = width < controls + minimum + status_width
        self.node_status.view.setHidden_(not self.node_status.text or below_controls)
        self.node_status_detail.view.setHidden_(not self.node_status.text or not below_controls)
        needed = (widgets.attributed(caption, theme.TYPE['body'], 600).size().width
                  + controls + (0 if below_controls else status_width))
        self.node_link.set_title(caption if width >= needed else short_caption)
        self.node_link.view.setAccessibilityLabel_(caption)
        self.node_link.view.setToolTip_(caption)
        self.node_switch.view.setAccessibilityLabel_(caption)

    def _connection(self, group, _name):
        # The title, its range and its ways out sit inside the chart's own card, so the card reads
        # as one unit instead of a heading stranded above a box.
        card = widgets.card(radius=tokens.RADIUS["section"])
        card.setIdentifier_('overview-group-' + group)
        content = widgets.stack(spacing=6)
        title = widgets.Label(tr('Response time'), theme.TYPE['body'], weight=700)
        title.view.setAccessibilityRole_(macos_compat.heading_role(AppKit))
        title.view.setIdentifier_('overview-heading-' + group)
        widgets.squeeze(title.view, AppKit.NSLayoutPriorityDefaultHigh)
        # The title takes the row's spare width so the range sits at the card's trailing edge.
        widgets.hug(title.view, 1)
        self.headings[group] = title
        body = widgets.stack(spacing=4)
        self.connection_body = body
        self.identity = widgets.Label('', theme.TYPE['body'])
        self.endpoint = widgets.Label('', theme.TYPE['body'], ink='ink_2')
        self.identity.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        widgets.squeeze(self.identity.view)
        widgets.squeeze(self.endpoint.view)
        self.identity.view.setIdentifier_('overview-identity')
        self.endpoint.view.setIdentifier_('overview-endpoint')
        self.identity_row = widgets.stack(False, spacing=12)
        self.identity_row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        widgets.add(self.identity_row, self.identity.view, full_width=False)
        widgets.add(self.identity_row, self.endpoint.view, full_width=False)
        self.identity_row.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self.identity_line = widgets.stack(False, spacing=4)
        self.identity_line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        widgets.add(self.identity_line, self.identity_row, full_width=False)
        widgets.add(body, self.identity_line)
        self.metric_strip = widgets.stack(False, spacing=8)
        self.metric_strip.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
        self.metric_strip.setDetachesHiddenViews_(True)
        self.metric_strip.setAlignment_(AppKit.NSLayoutAttributeTop)
        self.readout_cells, self.latency_fields = {}, {}
        for key, readout in overview.READOUTS:
            cell = widgets.stack(spacing=3)
            # Each reading sits centred in its equal column.
            cell.setAlignment_(AppKit.NSLayoutAttributeCenterX)
            label = widgets.Label(tr(readout), 11, 600, ink='ink_3', upper=True, tracking=.14)
            field = widgets.Label('', 26 if key == 'now' else 17, 600,
                                  ink='signal' if key == 'now' else 'ink', mono=True)
            field.view.setIdentifier_('overview-latency-' + key)
            widgets.add(cell, label.view, full_width=False)
            widgets.add(cell, field.view, full_width=False)
            self.metric_strip.addArrangedSubview_(cell)
            self.readout_cells[key], self.latency_fields[key] = cell, field
        self.timing = self.latency_fields['now']
        self._readout_parts = []
        self.readout_line = widgets.Label('', theme.TYPE['small'])
        self.readout_line.view.setHidden_(True)
        widgets.add(body, self.metric_strip)
        widgets.add(body, self.readout_line.view)
        self.spark = _LatencyHistory.alloc().init()
        self.spark.samples = []
        self.spark.ages = []
        self.spark.events = []
        self.spark.setIdentifier_('overview-latency-chart')
        self.spark.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.spark_height = self.spark.heightAnchor().constraintEqualToConstant_(CHART_MIN_HEIGHT)
        self.spark_height.setActive_(True)
        self.spark.setAccessibilityElement_(True)
        self.spark.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
        widgets.add(body, self.spark)
        self.events_legend = widgets.Label(tr('Crossings · Spikes over 20 ms · Reconnects'),
                                           theme.TYPE['small'], ink='ink_2', wrap=True)
        widgets.add(body, self.events_legend.view)
        self.connection_link = _Link(tr('Connection details'), lambda: self.open('computers', 'connection'),
                                     text_only=True)
        self.connection_link.words.set(size=theme.TYPE['note'], ink='ink_2')
        self.connection_link.view.setIdentifier_('overview-connection-link')
        self.range_action = widgets.Segmented([(seconds, tr(label)) for seconds, label in overview.HISTORY_RANGES],
                                              on_change=self._select_range)
        self.range_action.value = overview.LATENCY_SECONDS
        self.pair = widgets.action_button(tr('Pair another computer'), lambda: self.open('computers', 'pairing'),
                                          scale='small', single_line=True)
        self.pair.view.setIdentifier_('overview-control-pair')
        range_host = widgets.stack(spacing=0)
        widgets.add(range_host, self.range_action.view, full_width=False)
        widgets.hug(range_host)
        range_width = self.range_action.preference
        range_width.setActive_(False)
        range_width.setPriority_(AppKit.NSLayoutPriorityRequired)
        range_width.setActive_(True)
        title_width = math.ceil(title.view.attributedStringValue().size().width) + 4
        self.connection_header = widgets.SideBySide(title.view, range_host, title_width, self.range_action.cap,
                                                    gap=8, beside_alignment=AppKit.NSLayoutAttributeCenterY)
        details = widgets.stack(spacing=6)
        highlight_gutter = highlight_style.COMPACT_LINK_INSETS[1]
        details.setEdgeInsets_(AppKit.NSEdgeInsetsMake(0, highlight_gutter, 0, 0))
        widgets.add(details, self.connection_header.view)
        widgets.add(details, body)
        widgets.add(content, details)
        actions = widgets.stack(False, spacing=8)
        actions.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        # The native button title extends four points past its trailing alignment edge.
        actions.setEdgeInsets_(AppKit.NSEdgeInsetsMake(0, 0, 0, 4))
        actions.setIdentifier_('overview-response-actions')
        widgets.add(actions, self.connection_link.view, full_width=False)
        actions.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        widgets.add(actions, self.pair.view, full_width=False)
        widgets.add(content, actions)
        self.response_content, self.response_actions = content, actions
        card.addSubview_(content)
        inset = tokens.CARD_PADDING
        AppKit.NSLayoutConstraint.activateConstraints_([
            content.topAnchor().constraintEqualToAnchor_constant_(card.topAnchor(), 10),
            content.leadingAnchor().constraintEqualToAnchor_constant_(card.leadingAnchor(), inset - highlight_gutter),
            card.trailingAnchor().constraintEqualToAnchor_constant_(content.trailingAnchor(), inset),
            card.bottomAnchor().constraintEqualToAnchor_constant_(content.bottomAnchor(), 8),
        ])
        self.rows['computers'] = body
        self.values['computers'] = self.identity
        self.links['computers'] = self.connection_link
        return card

    def _fit_connection_fields(self):
        for key, cell in self.readout_cells.items():
            # Unmeasured statistics stay hidden: one Not measured, under Now, says it once.
            cell.setHidden_(self.column_width < 560 and key in ('range', 'jitter')
                            or key != 'now' and key not in self._measured)
        parts = self._readout_parts
        width = self.column_width - 2 * tokens.GROUPED['option_inset']
        count = len(parts)
        text = ' · '.join(parts)
        while count > 1 and widgets.attributed(text, self.readout_line.size).size().width > width:
            count -= 1
            text = ' · '.join(parts[:count])
        self.readout_line.set(text)

    def _fit_connection_actions(self):
        identity = self.identity.view.attributedStringValue().size().width
        if not self.endpoint.view.isHidden():
            identity += self.identity_row.spacing() + self.endpoint.view.attributedStringValue().size().width
        actions = sum(view.fittingSize().width for view in (self.connection_link.view, self.pair.view))
        # The compact run shares a line with the identity and does not need the footer's wider gaps.
        inline_spacing = 2
        spacing = self.identity_line.spacing() + 2 * inline_spacing
        insets = 2 * tokens.CARD_PADDING + self.response_actions.edgeInsets().right
        inline = self.body_height < 950 and self.column_width >= max(650, identity + actions + spacing + insets)
        action_spacing = inline_spacing if inline else 8
        if self.response_actions.spacing() != action_spacing:
            self.response_actions.setSpacing_(action_spacing)
        host = self.identity_line if inline else self.response_content
        if self.response_actions.superview() != host:
            window = self.response_actions.window()
            responder = window.firstResponder() if window is not None else None
            restore_focus = isinstance(responder, AppKit.NSView) and responder.isDescendantOf_(self.response_actions)
            detach(self.response_actions)
            widgets.add(host, self.response_actions, full_width=not inline)
            if restore_focus:
                window.makeFirstResponder_(responder)

    def _select_range(self, seconds):
        self.spark.seconds = seconds
        self.refresh()

    def _attention(self):
        card = widgets.box(fill='panel', stroke='fault', radius=8)
        card.setIdentifier_('overview-attention')
        self.attention_link = _Link('', lambda: self.open_key('readiness'))
        self.attention_link.view.setIdentifier_('overview-readiness')
        card.addSubview_(self.attention_link.view)
        widgets.pin(self.attention_link.view, card, (6, tokens.CARD_PADDING, 6, tokens.CARD_PADDING))
        self.rows['readiness'] = self.attention_link.view
        card.setHidden_(True)
        return card

    # Actions

    def _profile_menu(self):
        settings = self.owner.settings_store.current()
        choices, active = overview.profile_choices(settings)
        menu = AppKit.NSMenu.alloc().initWithTitle_(tr('Manage profiles'))
        menu.setAutoenablesItems_(False)
        self._profile_menu_targets = []

        def add(menu, title, callback):
            target = widgets.callback_target(callback)
            self._profile_menu_targets.append(target)
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, 'fire:', '')
            item.setTarget_(target)
            menu.addItem_(item)
            return item

        add(menu, tr('New profile…'), self.owner._profile_name)
        rename = add(menu, tr('Rename “{name}”…').format(name=dict(choices).get(active, '')),
                     lambda: self.owner._profile_name(active))
        rename.setEnabled_(any(entry['id'] == active for entry in profiles.profile_list(settings)))
        inactive = [(key, label) for key, label in choices if key != active]
        delete = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(tr('Delete…'), None, '')
        menu.addItem_(delete)
        if inactive:
            submenu = AppKit.NSMenu.alloc().initWithTitle_(tr('Delete…'))
            submenu.setAutoenablesItems_(False)
            for key, label in inactive:
                add(submenu, label, lambda key=key: self._profile_change(crossing_state.remove_profile, key))
            delete.setSubmenu_(submenu)
        else:
            delete.setEnabled_(False)
        return menu

    def _show_profile_menu(self):
        self.set_profile_error('')
        view = self.profile_manage.view
        self._profile_menu().popUpMenuPositioningItem_atLocation_inView_(
            None, AppKit.NSMakePoint(0, view.bounds().size.height + 4), view)

    def _more_profiles_menu(self):
        menu = AppKit.NSMenu.alloc().initWithTitle_(tr('More profiles'))
        targets = []
        for key, label in self.profile_choices[self._visible_profiles:]:
            target = widgets.callback_target(lambda key=key: self.change('profile', key))
            targets.append(target)
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label, 'fire:', '')
            item.setTarget_(target)
            item.setState_(AppKit.NSControlStateValueOn if key == self.active_profile else AppKit.NSControlStateValueOff)
            menu.addItem_(item)
        return menu, targets

    def _show_more_profiles(self):
        menu, targets = self._more_profiles_menu()
        view = self.profile_more.view
        menu.popUpMenuPositioningItem_atLocation_inView_(None, AppKit.NSMakePoint(0, view.bounds().size.height + 4), view)

    def _profile_change(self, event, profile_id):
        if node_mode.runtime_role(self.owner.settings_store.current()) != 'full':
            return
        self._set_save_fault()
        self.set_profile_error('')
        outcome = self.owner._profile_event(event, profile_id)
        if (outcome is None or not outcome.get('accepted', True)) and not self.profile_note.text:
            self.set_profile_error(tr('The setting could not be saved. Try again.'))
        self.refresh()

    def set_profile_error(self, message):
        self.profile_note.set(message)
        self.profile_note.view.setHidden_(not message)

    def open_key(self, key):
        page, section = _NATIVE.get(key) or overview.DESTINATIONS[key]
        self.open(page, section)

    def open(self, page, section=None):
        search = self.owner.settings_filter
        if hasattr(search, 'open_destination') and section is not None:
            context = {}
            if page == 'design' and section in ('on-screen', 'shuffle'):
                context['moment'] = 'crossing'
            if page == 'computers' and section == 'connection':
                peer = getattr(self, '_connection_peer_id', None)
                if peer is not None:
                    context['peer'] = peer
                elif not peerlist.desktops(self.owner.settings_store.current().get('peers', [])):
                    section = 'pairing'
            search.open_destination(page, section, **context)
            return
        entry = overview.target(search.entries(), page, section)
        if entry is not None:
            search.open_result(entry)
        else:
            self.owner._select_page(page)

    def change(self, key, value):
        if key == 'profile':
            if value:
                self._profile_change(crossing_state.switch_profile, value)
            return
        owner = self.owner
        # Keep a neutral footer so its flexible host cannot collapse the page.
        owner._say(pages.footer('overview'))
        error = ''
        try:
            if key == 'crossing':
                if bool(getattr(owner.controller, 'crossing_paused', False)) == bool(value):
                    owner.togglePause_(None)
            elif key in ('send', 'receive'):
                owner._ensure_page('transfers')
                owner._save_clipboard(**{key + '_enabled': bool(value)})
                error = owner._shown(owner.clipboard_feedback.text)
            elif key == 'files':
                owner._ensure_page('transfers')
                owner._files_receive_changed(bool(value))
                error = owner._shown(owner.files_feedback.text)
            elif key in ('audio', 'output'):
                owner._ensure_page('audio')
                owner.audio_page._change(**{'hear_controlled' if key == 'audio' else 'output': bool(value) if key == 'audio' else value})
                error = owner._shown(owner.audio_page.feedback.text)
            elif key == 'phones':
                owner._pair_mobile()
                return
            elif key == 'tray':
                owner._set_show_in_tray(value)
                if self._tray_state(owner.settings_store.current())[0] != bool(value):
                    error = tr('The setting could not be saved. Try again.')
            elif key == 'appearance':
                owner._appearance_chosen(value)
                owner._flush()
                if owner.settings_store.current().get('appearance', 'system') != value:
                    error = tr('The setting could not be saved. Try again.')
            else:
                owner._ensure_page('features' if key == 'input' else 'design')
                if key == 'shuffle':
                    owner.shuffle_styles_switch.value = bool(value)
                    owner._shuffle_styles_changed()
                else:
                    canonical = owner.input_mode_select if key == 'input' else owner.glow_box
                    canonical.value = value
                    owner._changed()
                owner._flush()
                raw = owner.settings_store.current()
                actual = (raw.get('input_mode', 'both') if key == 'input' else
                          overview.shuffled(raw.get('crossing', {})) if key == 'shuffle' else
                          raw.get('crossing', {}).get('glow', True))
                if key == 'shuffle':
                    owner.shuffle_styles_switch.value = actual
                else:
                    canonical.value = actual
                if actual != value:
                    error = tr('The setting could not be saved. Try again.')
        except (OSError, ValueError, RuntimeError) as exc:
            error = owner._shown(str(exc)) or tr('The setting could not be saved. Try again.')
        self._set_save_fault(error, (lambda: self.change(key, value)) if error else None)
        self.refresh()

    # State

    @staticmethod
    def _tray_state(settings):
        dock = settings.get('show_in_dock', True)
        return dock_visibility.menu_bar_visible(dock, settings.get('show_in_tray', True)), dock

    def _refresh_profile(self, settings):
        choices, active = overview.profile_choices(settings)
        if (choices, active) != (self.profile_choices, self.active_profile):
            for button in self.profile_buttons:
                self.profile_chips.removeArrangedSubview_(button.view)
                button.view.removeFromSuperview()
            self.profile_choices, self.active_profile = choices, active
            self.profile_buttons = []
            for key, label in choices:
                text = ('✓ ' if key == active else '') + label
                button = widgets.action_button(text, lambda key=key: self.change('profile', key),
                                               style='live' if key == active else 'plain',
                                               single_line=True, cap=600)
                button.view.setAccessibilityLabel_(label)
                button.view.setAccessibilityHelp_(tr('Active profile') if key == active else tr('Switch profile'))
                button.view.heightAnchor().constraintEqualToConstant_(30).setActive_(True)
                widgets.add(self.profile_chips, button.view, full_width=False)
                self.profile_buttons.append(button)
        full = node_mode.runtime_role(settings) == 'full'
        if self.groups['profile'].isHidden() == full:
            self.groups['profile'].setHidden_(not full)
            self.profile_scope.view.setHidden_(not full)
            self.sections['every-page'].refresh()
        editable = full and bool(choices)
        for button in (*self.profile_buttons, self.profile_new, self.profile_more, self.profile_manage):
            button.set_enabled(editable)
        self._fit_profiles(self.column_width)

    def _fit_profiles(self, width):
        fixed = (self.headings['profile'].view, self.profile_new.view, self.profile_manage.view)
        available = width - 32 - sum(view.fittingSize().width for view in fixed) - 30
        widths = [button.view.intrinsicContentSize().width for button in self.profile_buttons]
        self._visible_profiles = overview.profile_chip_count(widths, available,
                                                             self.profile_more.view.fittingSize().width)
        for index, button in enumerate(self.profile_buttons):
            button.view.setHidden_(index >= self._visible_profiles)
        self.profile_more.view.setHidden_(self._visible_profiles >= len(self.profile_buttons))
        self.profile_chips.setHidden_(self._visible_profiles == 0)

    def _switch(self, key, value, available, reason=''):
        control = self.controls[key]
        if control.value != bool(value):
            control.value = bool(value)
        if control.enabled != bool(available):
            control.set_enabled(bool(available))
        reason = '' if available else reason
        self.reasons[key].set(reason)
        self.reasons[key].view.setHidden_(not reason)
        control.view.setAccessibilityHelp_(reason or tr('This computer'))

    def _menu(self, key, choices, value, available, reason=''):
        control = self.controls[key]
        control.set_choices(choices)
        control.value = value
        compact = self.column_width < 650
        title = control.popup.titleOfSelectedItem() or ''
        needed = widgets.attributed(title, theme.TYPE['small'], 600).size().width + (32 if compact else 40)
        if control.set_width(max(64 if compact else 120, min(260, needed))):
            self.reflow(self.column_width)
        control.popup.setEnabled_(bool(available) and bool(choices))
        reason = '' if available else reason
        self.reasons[key].set(reason)
        self.reasons[key].view.setHidden_(not reason)

    def refresh(self):
        owner = self.owner
        from kvm_bridge_app import VERSION, accessibility_granted, input_monitoring_granted
        import link_state
        raw = owner.settings_store.current()
        grants = accessibility_granted() and input_monitoring_granted()
        response = owner._header_response_time()
        _label, milliseconds, connected = response
        peer_id = getattr(owner, '_response_peer_id', None)
        link = owner.controller._link_of(peer_id) if peer_id is not None else None
        endpoint = getattr(link, 'dialled', None) if link is not None and link.live() else None
        samples, ages = (owner.overview_latency.recent(self.spark.seconds)
                         if connected and milliseconds is not None else ([], []))
        card = overview.connection(raw, response, peer_id,
                                   tr(link_state.describe(owner.controller, peer=peer_id).word),
                                   samples, endpoint=endpoint)
        self._connection_peer_id = card['peer_id']
        for label, text in ((self.identity, card['identity']), (self.endpoint, card['endpoint'])):
            label.set(owner._shown(text))
        self.identity.view.setToolTip_('\n'.join(filter(None, (self.identity.text, self.endpoint.text))))
        stats = overview.latency_readouts(samples, milliseconds if connected else None)
        parts = []
        compact = []
        self._measured = {key for key, _caption in overview.READOUTS if stats.get(key) is not None}
        for key, caption in overview.READOUTS:
            value = stats.get(key)
            text = tr('{value} ms').format(value=value) if value is not None else tr('Not measured')
            accessible = tr(caption) + ': ' + text
            size = (26 if key == 'now' else 17) if value is not None else theme.TYPE['note']
            self.latency_fields[key].set(text, size=size)
            self.latency_fields[key].view.setAccessibilityLabel_(accessible)
            if value is not None or key == 'now':
                parts.append(accessible)
                if key != 'p95':
                    compact.append(tr(caption) + ' ' + text)
        self._readout_parts = compact
        self.readout_line.view.setToolTip_(' · '.join(parts))
        self._fit_connection_fields()
        self.spark.samples = samples or card['samples']
        self.spark.ages = ages or ([0] if card['samples'] else [])
        self.spark.events = owner.overview_latency.events(self.spark.seconds)
        self.spark.live = bool(self.spark.samples)
        self.spark.setAccessibilityLabel_(' · '.join((tr('Response history'),
                                                     *(parts if self._measured else [tr('Not measured')]))))
        self.spark.setNeedsDisplay_(True)
        self._has_desktops = bool(peerlist.desktops(raw.get('peers', [])))
        self.connection_link.view.setHidden_(not self._has_desktops)
        can_cross = grants and owner.granted_at_launch and owner.controller.input_ready and owner.controller.crossing.armed
        self._switch('crossing', not bool(getattr(owner.controller, 'crossing_paused', False)), can_cross)
        crossing_help = tr(overview.QUICK_HELP['crossing'])
        self.controls['crossing'].view.setToolTip_(crossing_help)
        self.controls['crossing'].view.setAccessibilityHelp_(
            crossing_help if can_cross else tr('See Readiness'))
        self._switch('send', raw.get('clipboard_send_enabled', True), True)
        self._switch('receive', raw.get('clipboard_receive_enabled', True), True)
        self._switch('files', raw.get('files_receive', True), True)
        self._refresh_profile(raw)
        self._menu('input', [(mode, tr(name)) for mode, name in overview.INPUT_MODES], raw.get('input_mode', 'both'), True)
        self._menu('appearance', [(mode, tr(name)) for mode, name in overview.APPEARANCES], raw.get('appearance', 'system'), True)
        self._switch('tray', *self._tray_state(raw))
        audio_state = {}
        self._audio_available = feature_flags.AUDIO_FOLLOW_ENABLED
        self._audio_fault = False
        if self._audio_available:
            from core.audio_page_model import audio_page_model, chooser_items
            audio = getattr(owner, 'audio_page', None)
            service = audio._service if audio is not None else getattr(owner.controller, 'audio_service', None)
            audio_raw, _peer, sound, _mic, _prompt, _incoming = audio_page_model(raw, service)
            audio_state = service.snapshot(discover=False) if service is not None else {}
            self._switch('audio', audio_raw['hear_controlled'], service is not None)
            self._audio_fault = sound.action == 'fix'
            self.reasons['audio'].set(sound.message)
            self.reasons['audio'].view.setHidden_(False)
            self.sections['audio'].refresh()
            self.controls['audio'].view.setAccessibilityHelp_(sound.message)
            choices = chooser_items(audio_state, audio_raw, 'macos')['output']
            self._menu('output', choices, audio_raw['output'], service is not None)
        else:
            self.reasons['audio'].set('')
            self.reasons['audio'].view.setHidden_(True)
            self.sections['audio'].refresh()
        phones = [peer for peer in raw.get('peers', []) if peerlist.is_phone(peer)]
        self.values['mobile'].set(trn('{count} paired phone', '{count} paired phones', len(phones)).format(count=len(phones)))
        self.controls['phones'].set_title(tr('Pair another phone') if phones else tr('Pair a phone'))
        reason = (tr('Check permissions in Readiness.') if not grants or not owner.granted_at_launch
                  else tr('Crossing is unavailable with the current input setup.') if not can_cross else '')
        self.attention_link.set_title(tr('Fix in Readiness') if reason else '')
        self.attention_link.view.setToolTip_(reason)
        self.attention_link.view.setAccessibilityHelp_(reason)
        if self.attention.isHidden() != (not reason):
            self.attention.setHidden_(not reason)
        self.controls['crossing'].view.setToolTip_(reason or None)
        self.message.view.setHidden_(not self.message.text)
        self._place_feedback(self._section_keys[1] if self._section_keys else ())
        self._field_data = tuple(overview.dashboard_facts(raw, card, owner.overview_latency,
            input_status=link_state.input_owner(owner.controller), version=VERSION))
        self.refresh_node(raw, card['peer_id'])
        if self.column_width and self.body_height:
            self.reflow(self.column_width, self.body_height)
