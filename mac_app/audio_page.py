"""Standalone virtual audio switch, per-programme mixer, and device preferences for AppKit."""

import math
import weakref

import AppKit
import objc

from automatic_audio import AutomaticAudio, TaskRow, switch
from core import feature_flags
from core.audio_page_model import (
    APP_MIXER_TITLE,
    AUDIO_SWITCH_TITLE,
    METER_INTERVAL_MS,
    MUTE_LABEL,
    MUTE_SPEAKERS,
    OTHER_APPS,
    OUTPUT_DEVICE_TITLE,
    PLAY_ON_LABEL,
    RESET_OVERRIDE,
    SHARE_MICROPHONE_TITLE,
    SHARED_APPS_ONLY,
    THIS_COMPUTER,
    VOLUME_HERE,
    VOLUME_LABEL,
    audio_switch_model,
    chooser_items,
    meters_active,
    output_device_note,
    refresh_meters,
    save_peer_route,
    set_hearing,
)
from core.audio_product import (
    SWITCH_FIELDS,
    desktop_preferences,
    reset_app_route,
    reset_other_apps_route,
    set_app_route,
    set_local_mix,
    set_local_route,
    set_other_apps_route,
    set_output_device,
    set_output_mix,
)
from core.i18n import N_, tr
from grouped_settings import ChildWell, DisclosureRow, OptionRow, SectionPanel
from settings_store import SettingsError
import theme
import tokens
import widgets


class _AudioPopupTarget(AppKit.NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_AudioPopupTarget, self).init()
        if self is not None:
            self.callback = callback
        return self

    def fire_(self, sender):
        self.callback(sender.indexOfSelectedItem())


class _ResponsiveRowView(AppKit.NSView):
    """Reflows a row's header between horizontal and stacked when narrow."""

    list_row_owner = None

    def layout(self):
        objc.super(_ResponsiveRowView, self).layout()
        if self.list_row_owner is not None:
            try:
                self.list_row_owner.arrange(self.bounds().size.width)
            except ReferenceError:
                # A removed peer or app can have a final layout pass after discovery.
                self.list_row_owner = None


class _AudioSliderTarget(AppKit.NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(_AudioSliderTarget, self).init()
        if self is not None:
            self.callback = callback
        return self

    def fire_(self, sender):
        self.callback(int(round(sender.doubleValue())))


class _StatusDotView(AppKit.NSView):
    """Small circular status lamp painted in Vernier semantic tones."""

    tone = 'off'

    def drawRect_(self, _dirty):
        bounds = self.bounds()
        inset = 0.5
        rect = ((inset, inset), (max(1.0, bounds.size.width - 2 * inset), max(1.0, bounds.size.height - 2 * inset)))
        theme.colour(self.tone).setFill()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(rect).fill()


class _LevelMeterView(AppKit.NSView):
    """Slim capsule audio activity meter painted in Vernier tones."""

    level = 0.0
    muted = False

    @objc.python_method
    def set_activity(self, level):
        if not self.muted and level != self.level:
            self.level = level
            self.setNeedsDisplay_(True)

    def drawRect_(self, _dirty):
        bounds = self.bounds()
        width, height = bounds.size.width, bounds.size.height
        if width <= 1.0 or height <= 1.0:
            return
        radius = height / 2.0
        theme.colour('rule').setFill()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, radius, radius).fill()
        fraction = 0.0 if self.muted else max(0.0, min(1.0, float(self.level)))
        if fraction <= 0.01:
            return
        fill_w = max(height, width * fraction)
        tone = 'fault' if fraction >= 0.96 else 'amber' if fraction >= 0.82 else 'signal'
        theme.colour(tone).setFill()
        fill_rect = ((0.0, 0.0), (min(width, fill_w), height))
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(fill_rect, radius, radius).fill()


def _dot(diameter=8.0):
    view = widgets.size(_StatusDotView.alloc().init(), diameter, diameter)
    view.setAccessibilityElement_(False)
    return view


def _meter(width=64.0, height=6.0):
    view = widgets.size(_LevelMeterView.alloc().init(), width, height)
    view.setAccessibilityElement_(False)
    return view


class _AudioSliderCell(AppKit.NSSliderCell):
    """Lightweight Vernier slider cell avoiding Tahoe's SwiftUI hosting raster stall."""

    quiet = False

    def drawBarInside_flipped_(self, rect, _flipped):
        height = 4.0
        y = rect.origin.y + (rect.size.height - height) / 2.0
        track = ((rect.origin.x, y), (max(1.0, rect.size.width), height))
        theme.colour('rule').setFill()
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(track, 2.0, 2.0).fill()
        min_v, max_v = self.minValue(), self.maxValue()
        span = max_v - min_v
        fraction = 0.0 if span <= 0 else max(0.0, min(1.0, (self.doubleValue() - min_v) / span))
        fill_w = rect.size.width * fraction
        if fill_w > 0.5:
            tone = 'off' if not self.isEnabled() else ('ink_3' if self.quiet else 'signal')
            theme.colour(tone).setFill()
            fill = ((rect.origin.x, y), (fill_w, height))
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(fill, 2.0, 2.0).fill()

    def drawKnob_(self, knob_rect):
        diameter = min(14.0, knob_rect.size.width, knob_rect.size.height)
        x = knob_rect.origin.x + (knob_rect.size.width - diameter) / 2.0
        y = knob_rect.origin.y + (knob_rect.size.height - diameter) / 2.0
        circle = AppKit.NSBezierPath.bezierPathWithOvalInRect_(((x, y), (diameter, diameter)))
        theme.colour('well' if self.isEnabled() else 'panel').setFill()
        circle.fill()
        theme.colour('edge' if not self.isEnabled() else ('ink_3' if self.quiet else 'ink_2')).setStroke()
        circle.setLineWidth_(1.0)
        circle.stroke()


class _AudioSlider(AppKit.NSSlider):
    @classmethod
    def cellClass(cls):
        return _AudioSliderCell

    def intrinsicContentSize(self):
        return AppKit.NSMakeSize(AppKit.NSViewNoIntrinsicMetric, 20.0)


def _slider(title, callback, targets, *, min_width=96.0):
    control = _AudioSlider.alloc().initWithFrame_(((0.0, 0.0), (min_width, 20.0)))
    control.setMinValue_(0.0)
    control.setMaxValue_(100.0)
    control.setDoubleValue_(100.0)
    control.setTranslatesAutoresizingMaskIntoConstraints_(False)
    control.setContinuous_(True)
    control.setAccessibilityLabel_(title)
    if hasattr(control, 'setControlSize_'):
        control.setControlSize_(AppKit.NSControlSizeSmall)
    target = _AudioSliderTarget.alloc().initWithCallback_(callback)
    control.setTarget_(target)
    control.setAction_('fire:')
    targets.append(target)
    control.widthAnchor().constraintGreaterThanOrEqualToConstant_(min_width).setActive_(True)
    control.heightAnchor().constraintEqualToConstant_(20.0).setActive_(True)
    widgets.hug(control, AppKit.NSLayoutPriorityDefaultLow)
    widgets.squeeze(control, AppKit.NSLayoutPriorityDefaultLow)
    return control


def _percentage(width=40):
    label = widgets.Label('100%', tokens.TYPE['small'], ink='ink_2', mono=True,
                          align=AppKit.NSTextAlignmentRight)
    widgets.size(label.view, width=width)
    # The slider already speaks this value, including the percent sign.
    label.view.setAccessibilityElement_(False)
    return label


def _sync_volume(slider, label, value, enabled, *, limit=100, quiet=False):
    if slider.maxValue() != limit:
        slider.setMaxValue_(float(limit))
    is_enabled = bool(enabled and limit)
    if bool(slider.isEnabled()) != is_enabled:
        slider.setEnabled_(is_enabled)
    if int(round(slider.doubleValue())) != value:
        slider.setDoubleValue_(float(value))
    cell = slider.cell()
    if hasattr(cell, 'quiet') and cell.quiet != bool(quiet):
        cell.quiet = bool(quiet)
        slider.setNeedsDisplay_(True)
    text = f'{value}%'
    ink = 'ink_3' if quiet else 'ink_2'
    if label.text != text or label.ink != ink:
        label.set(text, ink=ink)
    if slider.accessibilityValueDescription() != text:
        slider.setAccessibilityValueDescription_(text)


def _toggle_state(button, title, selected, enabled, *, label=None):
    state = (title, bool(selected), bool(enabled), label or title)
    previous = getattr(button, '_toggle_state', None)
    if previous == state:
        return
    button._toggle_state = state
    prev_selected = previous[1] if previous is not None else False
    button.set_title(title)
    button.set_enabled(bool(enabled))
    if button.view.accessibilityLabel() != state[3]:
        button.view.setAccessibilityLabel_(state[3])
    if button.view.accessibilityValue() != int(selected):
        button.view.setAccessibilityValue_(int(selected))
    if selected and enabled:
        widgets.paint(button.view, 'signal_dim', 'signal')
    elif prev_selected:
        button._restyle()


def _source_label(name, status):
    return tr('{name}, {status}').format(name=name, status=status)


def _actions():
    row = widgets.ResponsiveRow.alloc().init()
    row.setTranslatesAutoresizingMaskIntoConstraints_(False)
    row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
    row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
    row.setSpacing_(8)
    return row


def _sync_popup(popup, cached_items, choices, selected, enabled):
    choices_list = list(choices)
    if cached_items != choices_list:
        popup.removeAllItems()
        for _value, label in choices_list:
            popup.menu().addItemWithTitle_action_keyEquivalent_(label, None, '')
            popup.lastItem().setToolTip_(label)
    selected_index = next((idx for idx, item in enumerate(choices_list) if item[0] == selected), 0)
    if choices_list and popup.indexOfSelectedItem() != selected_index:
        popup.selectItemAtIndex_(selected_index)
    is_enabled = bool(enabled)
    if bool(popup.isEnabled()) != is_enabled:
        popup.setEnabled_(is_enabled)
    return choices_list


class _MixStrip:
    """A common meter, volume, readout and mute column for every source and the output."""

    _column_widths = {}

    def __init__(self, on_volume, on_mute, *, programme=False, legacy=False):
        self._targets = []
        self.view = strip = widgets.stack(False, spacing=8 if programme else 10)
        self.meter = _meter(52.0, 5.0) if programme else _meter()
        self.slider = _slider(tr(VOLUME_LABEL), on_volume, self._targets,
                              min_width=84 if programme else 100)
        self.volume_label = _percentage(38 if programme else 40)
        if not legacy:
            self.meter.setAccessibilityElement_(True)
            self.meter.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
            strip.addArrangedSubview_(self.meter)
        strip.addArrangedSubview_(self.slider)
        strip.addArrangedSubview_(self.volume_label.view)
        if legacy:
            self.mute_button = widgets.action_button(tr(MUTE_LABEL), on_mute, single_line=True)
            return

        # Reserve the widest translated action column so sliders stay aligned across rows,
        # while keeping each mute button at its own natural width inside the trailing slot.
        actions = (tr('Mute send'), tr('Unmute send'), tr(MUTE_LABEL), tr('Muted'),
                   tr('Mute all'), tr('Unmute all'))
        column_width = _MixStrip._column_widths.get(actions)
        if column_width is None:
            width = max(math.ceil(widgets.text_width(title, tokens.TYPE['small'], 600)) for title in actions) + 24
            column_width = min(196, max(106, width))
            _MixStrip._column_widths[actions] = column_width
        self.mute_button = widgets.action_button(
            tr(MUTE_LABEL), on_mute, single_line=True,
            cap=196, style='quiet' if programme else 'plain')
        slot = widgets.box()
        slot.addSubview_(self.mute_button.view)
        slot.widthAnchor().constraintEqualToConstant_(column_width).setActive_(True)
        self.mute_button.view.trailingAnchor().constraintEqualToAnchor_(slot.trailingAnchor()).setActive_(True)
        self.mute_button.view.leadingAnchor().constraintGreaterThanOrEqualToAnchor_(slot.leadingAnchor()).setActive_(True)
        self.mute_button.view.topAnchor().constraintEqualToAnchor_(slot.topAnchor()).setActive_(True)
        self.mute_button.view.bottomAnchor().constraintEqualToAnchor_(slot.bottomAnchor()).setActive_(True)
        strip.addArrangedSubview_(widgets.hug(slot))

    def update(self, model, enabled, *, source, volume_label, mute_title, mute_label,
               silent=False, limit=100):
        quiet = bool(model.muted or silent)
        if self.meter.level != model.level or self.meter.muted != quiet:
            self.meter.level = model.level
            self.meter.muted = quiet
            self.meter.setNeedsDisplay_(True)
        if self.meter.isAccessibilityElement():
            meter_label = _source_label(source, tr('Audio level'))
            meter_value = f'{0 if quiet else model.level:.0%}'
            if self.meter.accessibilityLabel() != meter_label:
                self.meter.setAccessibilityLabel_(meter_label)
            if self.meter.accessibilityValueDescription() != meter_value:
                self.meter.setAccessibilityValueDescription_(meter_value)
        _sync_volume(self.slider, self.volume_label, model.volume, enabled, limit=limit, quiet=quiet)
        if self.slider.accessibilityLabel() != volume_label:
            self.slider.setAccessibilityLabel_(volume_label)
        _toggle_state(self.mute_button, mute_title, model.muted, enabled, label=mute_label)


class _SourceRow:
    """A named source with a destination and a mix. Keep the menu below long headings."""

    def __init__(self, *, is_local=False, programme=False):
        self._targets = []
        self._choices = []
        self._current_muted = False
        self._mixer_enabled = feature_flags.audio_mixer_enabled()
        self.view = widgets.box(cls=_ResponsiveRowView)
        self.view.list_row_owner = weakref.proxy(self)
        self.body = widgets.stack(spacing=6 if programme else 10)
        self.view.addSubview_(self.body)
        widgets.pin(self.body, self.view, (9, 12, 9, 12) if programme else (14, 16, 14, 16))

        self.header = header = widgets.stack(False, spacing=12)
        self.reading = reading = widgets.stack(spacing=1 if programme else 2)
        title_line = widgets.stack(False, spacing=6 if programme else 8)
        self.dot = _dot(6 if programme else 8)
        self.name_label = widgets.Label('', tokens.TYPE['child' if programme else 'option'],
                                        500 if programme else 600)
        self.name_label.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        widgets.squeeze(self.name_label.view, AppKit.NSLayoutPriorityDefaultLow)
        title_line.addArrangedSubview_(self.dot)
        title_line.addArrangedSubview_(widgets.hug(self.name_label.view))
        self.local_badge = None
        if not programme and (is_local or self._mixer_enabled):
            self.local_badge_text = widgets.Label(tr(THIS_COMPUTER), tokens.TYPE['small'], ink='ink_3')
            widgets.centre_badge_text(self.local_badge_text)
            self.local_badge = widgets.box('well', 'rule', radius=4)
            self.local_badge.addSubview_(self.local_badge_text.view)
            widgets.pin(self.local_badge_text.view, self.local_badge, (2, 6, 2, 6))
            title_line.addArrangedSubview_(widgets.hug(self.local_badge))
        title_line.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        widgets.add(reading, title_line)
        self.status_label = widgets.Label('', tokens.TYPE['small' if programme else 'note'],
                                          ink='ink_3' if programme else 'ink_2', wrap=True)
        widgets.add(reading, self.status_label.view)
        widgets.hug(reading, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(reading, AppKit.NSLayoutPriorityDefaultLow)
        header.addArrangedSubview_(reading)
        self._reading_width = reading.widthAnchor().constraintEqualToAnchor_(header.widthAnchor())
        self._reading_width.setPriority_(AppKit.NSLayoutPriorityRequired - 1)

        self._route_width = 206 if programme else 218
        self._route_group = widgets.stack(False, spacing=8)
        self.play_on_caption = widgets.Label(tr(PLAY_ON_LABEL), tokens.TYPE['small'], ink='ink_3')
        self._route_caption_width = math.ceil(widgets.text_width(tr(PLAY_ON_LABEL), tokens.TYPE['small'], 400))
        self._route_group.addArrangedSubview_(widgets.hug(self.play_on_caption.view))
        self.play_on_popup = widgets.choice_state()
        target = _AudioPopupTarget.alloc().initWithCallback_(self._picked_play_on)
        self.play_on_popup.setTarget_(target)
        self.play_on_popup.setAction_('fire:')
        self._targets.append(target)
        self.play_on_wrapper = widgets.compact_popup(self.play_on_popup)
        widgets.size(self.play_on_wrapper, width=self._route_width)
        self._route_group.addArrangedSubview_(widgets.hug(self.play_on_wrapper))
        header.addArrangedSubview_(widgets.hug(self._route_group))
        widgets.add(self.body, header)
        self._arranged_key = None

        self._strip = _MixStrip(self._slid_volume, self._clicked_mute, programme=programme,
                                legacy=not self._mixer_enabled)
        self.meter, self.slider = self._strip.meter, self._strip.slider
        self.volume_label, self.mute_button = self._strip.volume_label, self._strip.mute_button
        widgets.add(self.body, self._strip.view)

    def arrange(self, width):
        if width <= 0:
            return
        badge_hidden = self.local_badge is None or self.local_badge.isHidden()
        badge_text = '' if badge_hidden else self.local_badge_text.text
        key = (round(width), self.name_label.text, badge_text, badge_hidden)
        if key == self._arranged_key:
            return
        self._arranged_key = key
        # Account for longer translations and custom machine names as well as narrow windows.
        needed = self.name_label.view.intrinsicContentSize().width + 16
        if not badge_hidden:
            needed += self.local_badge_text.view.intrinsicContentSize().width + 20
        route_width = self._route_caption_width + 8 + self._route_width
        stacked = width < max(540, needed + route_width + 44)
        orientation = (AppKit.NSUserInterfaceLayoutOrientationVertical if stacked
                       else AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        if self.header.orientation() != orientation:
            self._reading_width.setActive_(False)
            self.header.setOrientation_(orientation)
            self.header.setAlignment_(AppKit.NSLayoutAttributeLeading if stacked
                                      else AppKit.NSLayoutAttributeCenterY)
            self.header.setSpacing_(8 if stacked else 12)
            self._reading_width.setActive_(stacked)

    def _picked_play_on(self, index):
        if 0 <= index < len(self._choices):
            self._on_play_on(self._choices[index][0])

    def _update_source(self, model, enabled, *, status_ink, live, silent=False, attention=False):
        self._current_muted = model.muted
        name_ink = 'ink_2' if getattr(model, 'waiting', False) else 'ink'
        if self.name_label.text != model.name or self.name_label.ink != name_ink:
            self.name_label.set(model.name, ink=name_ink)
        if self.status_label.text != model.status or self.status_label.ink != status_ink:
            self.status_label.set(model.status, ink=status_ink)
        tone = ('signal' if live and not model.muted and not silent else
                'amber' if attention else 'off')
        if self.dot.tone != tone:
            self.dot.tone = tone
            self.dot.setNeedsDisplay_(True)
        self._choices = _sync_popup(self.play_on_popup, self._choices, model.play_on_choices,
                                    model.play_on, enabled)
        play_on_label = tr('{name}, play on').format(name=model.name)
        if self.play_on_popup.accessibilityLabel() != play_on_label:
            self.play_on_popup.setAccessibilityLabel_(play_on_label)
        self._strip.update(model, enabled, source=model.name, silent=silent,
                           volume_label=model.volume_accessibility, mute_title=model.mute_title,
                           mute_label=model.mute_accessibility)
        if self.slider.accessibilityHelp() != model.status:
            self.slider.setAccessibilityHelp_(model.status)


class _ProgrammeMixerRow(_SourceRow):
    """One app row (or Other apps) inside This computer's expandable App mixer well."""

    def __init__(self, app_id, is_other, *, on_route, on_volume, on_mute, on_local_mute, on_reset):
        self.app_id = app_id
        self.is_other = is_other
        self._current_name = ''
        self._local_muted = False
        self._on_route = on_route
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_local_mute = on_local_mute
        self._on_reset = on_reset
        super().__init__(programme=True)
        self.dest_popup, self.dest_wrapper = self.play_on_popup, self.play_on_wrapper
        self._tail = _actions()
        self.local_mute_button = widgets.action_button(
            tr('Mute here'), self._clicked_local_mute, single_line=True, style='quiet')
        self.reset_button = widgets.action_button(
            tr(RESET_OVERRIDE), self._clicked_reset, single_line=True, style='quiet')
        self._tail.addArrangedSubview_(widgets.hug(self.local_mute_button.view))
        self._tail.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self._tail.addArrangedSubview_(widgets.hug(self.reset_button.view))
        widgets.add(self.body, self._tail)

    def _on_play_on(self, dest):
        self._on_route(self.app_id, self._current_name, dest)

    def _slid_volume(self, value):
        self._on_volume(self.app_id, self._current_name, value)

    def _clicked_local_mute(self, _checked=False):
        self._on_local_mute(self.app_id, self._current_name, not self._local_muted)

    def _clicked_mute(self):
        self._on_mute(self.app_id, self._current_name, not self._current_muted)

    def _clicked_reset(self):
        self._on_reset(self.app_id)

    def update(self, model, *, enabled):
        self._current_name = model.name
        self._local_muted = model.local_muted
        self._update_source(model, enabled, status_ink='amber' if model.waiting else 'ink_3',
                            live=model.level > 0.02, silent=model.waiting)
        local_title = tr('Unmute here') if model.local_muted else tr('Mute here')
        _toggle_state(self.local_mute_button, local_title, model.local_muted,
                      enabled and model.can_mute_local, label=_source_label(model.name, local_title))
        self.local_mute_button.view.setHidden_(not model.can_mute_local)
        self.reset_button.set_enabled(bool(enabled and model.overridden))
        self.reset_button.view.setAccessibilityLabel_(_source_label(model.name, self.reset_button.title))
        self.reset_button.view.setHidden_(not model.overridden)
        self._tail.setHidden_(not (model.can_mute_local or model.overridden))


class _ComputerSwitchRow(_SourceRow):
    """One computer row (This computer or a paired computer) in the Audio switch panel."""

    def __init__(self, row_id, *, is_local, on_play_on, on_volume, on_mute, on_action,
                 on_toggle_mixer=None, on_local_mute=None, on_local_volume=None, on_solo=None):
        self.row_id = row_id
        self.is_local = is_local
        self._action_state = ('', '', '')
        self._on_route = on_play_on
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_action = on_action
        self._on_local_mute = on_local_mute
        self._on_solo = on_solo
        self._muted_here = self._solo = False
        super().__init__(is_local=is_local)

        self.mixer_button = self.local_mute_button = self.solo_button = self.here_slider = None
        if not self._mixer_enabled:
            controls = widgets.stack(False, spacing=10)
            controls.addArrangedSubview_(widgets.hug(self.mute_button.view))
            level_label = widgets.Label(tr('Audio level'), tokens.TYPE['small'], ink='ink_3')
            controls.addArrangedSubview_(widgets.hug(level_label.view))
            controls.addArrangedSubview_(self.meter)
            controls.addArrangedSubview_(widgets.hug(widgets.box(), 1))
            widgets.add(self.body, controls)
        elif is_local:
            controls = _actions()
            self.local_mute_button = widgets.action_button(tr('Mute here'), self._clicked_local_mute,
                                                          single_line=True)
            self.local_mute_note = widgets.Label(tr(SHARED_APPS_ONLY), tokens.TYPE['small'],
                                                 ink='ink_3', wrap=True)
            self.local_mute_button.view.setAccessibilityHelp_(self.local_mute_note.text)
            self.mixer_button = widgets.action_button(tr(APP_MIXER_TITLE), on_toggle_mixer,
                                                     single_line=True)
            controls.addArrangedSubview_(widgets.hug(self.local_mute_button.view))
            controls.addArrangedSubview_(self.local_mute_note.view)
            controls.addArrangedSubview_(widgets.hug(widgets.box(), 1))
            controls.addArrangedSubview_(widgets.hug(self.mixer_button.view))
            widgets.add(self.body, controls)
            if feature_flags.audio_local_level_enabled():
                self._build_level_here(on_local_volume)
        else:
            self.solo_bar = widgets.stack(False, spacing=8)
            self.solo_button = widgets.action_button('', self._clicked_solo, single_line=True)
            self.solo_bar.addArrangedSubview_(widgets.hug(widgets.box(), 1))
            self.solo_bar.addArrangedSubview_(widgets.hug(self.solo_button.view))
            widgets.add(self.body, self.solo_bar)

        # Preserve the existing approval, permission and recovery actions.
        self.action_bar = widgets.stack(False, spacing=8)
        self.action_button = widgets.action_button('', self._clicked_action, single_line=True)
        self.action_bar.addArrangedSubview_(widgets.hug(self.action_button.view))
        self.action_bar.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self.action_bar.setHidden_(True)
        widgets.add(self.body, self.action_bar)
        self.mixer_well = None
        if self.mixer_button is not None:
            self.mixer_well = ChildWell()
            self.mixer_well.view.setHidden_(True)
            widgets.add(self.body, self.mixer_well.view)

    def _build_level_here(self, on_local_volume):
        self.here_row = widgets.stack(False, spacing=10)
        title = widgets.Label(tr(VOLUME_HERE), tokens.TYPE['small'], ink='ink_3')
        self.here_slider = _slider(tr(VOLUME_HERE), on_local_volume, self._targets)
        self.here_slider.setAccessibilityHelp_(tr(SHARED_APPS_ONLY))
        self.here_label = _percentage()
        self.here_row.addArrangedSubview_(widgets.hug(title.view))
        self.here_row.addArrangedSubview_(self.here_slider)
        self.here_row.addArrangedSubview_(self.here_label.view)
        widgets.add(self.body, self.here_row)
        self.here_note = widgets.Label('', tokens.TYPE['small'], ink='amber', wrap=True)
        widgets.add(self.body, self.here_note.view)

    def _on_play_on(self, dest):
        self._on_route(self.row_id, dest)

    def _slid_volume(self, value):
        self._on_volume(self.row_id, value)

    def _clicked_mute(self):
        self._on_mute(self.row_id, not self._current_muted)

    def _clicked_local_mute(self):
        self._on_local_mute(not self._muted_here)

    def _clicked_solo(self):
        self._on_solo('' if self._solo else self.row_id)

    def _clicked_action(self):
        action, reason, owner = self._action_state
        if action:
            self._on_action(self.row_id, action, reason, owner)

    def update(self, model, *, enabled, mixer_open=False, overridden_count=0, only=''):
        self._update_source(model, enabled, status_ink='amber' if model.action else 'ink_2',
                            live=model.live, silent=model.silenced, attention=bool(model.action))
        if self._mixer_enabled:
            self.local_badge_text.set(model.scope)
        elif self.local_badge is not None:
            self.local_badge.setHidden_(model.name == tr(THIS_COMPUTER))
        if self.solo_button is not None:
            self._solo = only == model.id
            _toggle_state(self.solo_button, model.solo_label, self._solo,
                          enabled and bool(model.solo_label), label=_source_label(model.name, model.solo_label))
            self.solo_button.view.setHidden_(not model.solo_label)
            self.solo_bar.setHidden_(not model.solo_label)
        self._action_state = (model.action, model.action_reason, model.action_owner)
        if model.action and model.action_label:
            self.action_button.set_title(model.action_label)
            self.action_button.set_enabled(bool(enabled))
            self.action_button.view.setAccessibilityLabel_(model.action_label)
            self.action_bar.setHidden_(False)
        else:
            self.action_bar.setHidden_(True)
        if self.mixer_button is not None:
            self._muted_here = model.muted_here
            local_title = tr('Unmute here') if model.muted_here else tr('Mute here')
            _toggle_state(self.local_mute_button, local_title, model.muted_here,
                          enabled and model.can_mute_here, label=_source_label(model.name, local_title))
            self.local_mute_button.view.setHidden_(not model.can_mute_here)
            self.local_mute_note.view.setHidden_(not model.can_mute_here)
            if self.here_slider is not None:
                _sync_volume(self.here_slider, self.here_label, model.volume_here,
                             enabled and model.can_set_level_here, quiet=model.muted_here)
                self.here_slider.setAccessibilityLabel_(model.volume_here_accessibility)
                self.here_row.setHidden_(not model.can_set_level_here)
                self.here_note.set(model.here_note)
                self.here_note.view.setHidden_(not model.here_note)
            arrow = '▾' if mixer_open else '▸'
            if overridden_count:
                label = tr('App mixer ({count}) {arrow}').format(count=overridden_count, arrow=arrow)
            else:
                label = tr('App mixer {arrow}').format(arrow=arrow)
            self.mixer_button.set_title(label)
            self.mixer_button.set_enabled(bool(enabled))
            self.mixer_button.view.setAccessibilityLabel_(tr(APP_MIXER_TITLE))
            self.mixer_button.view.setAccessibilityValue_('1' if mixer_open else '0')


class AudioPage:
    def __init__(self, settings, save, *, service=None, open_computers=None, open_url=None):
        for _ in self._build(settings, save, service, open_computers, open_url):
            pass

    @classmethod
    def prepare(cls, settings, save, *, service=None, open_computers=None):
        page = cls.__new__(cls)
        yield from page._build(settings, save, service, open_computers, None)
        return page

    def _build(self, settings, save, service, open_computers, open_url):
        self._settings, self._save, self._service = settings, save, service
        self._open_computers = open_computers or (lambda: None)
        self.leave_paired_playback = None
        self.review_paired_playback = None
        self._targets, self._choices, self._items = [], {}, {}
        self.error = ''
        self._mixer_open = False
        self._meter_timer = None
        self._peer_rows = {}
        self._peer_order = ()
        self._programme_rows = {}
        self._programme_order = ()
        self._mixer_note_row = None

        self.view = widgets.stack(spacing=tokens.GROUPED['section_gap'])

        # Build the sections first so AutomaticAudio can mount mic & legacy Crossing controls
        # directly inside their dedicated panels while owning urgent banners at the top.
        self.switch_panel = SectionPanel(tr(AUDIO_SWITCH_TITLE)) if feature_flags.AUDIO_SWITCH_ENABLED else None
        self.output_panel = SectionPanel(tr(OUTPUT_DEVICE_TITLE))
        self.mic_panel = SectionPanel(tr(SHARE_MICROPHONE_TITLE))
        self.preferences = SectionPanel('')
        self.preferences.heading.setHidden_(True)
        self.master_slider = self.master_mute_button = self.limit_slider = None
        if feature_flags.audio_mixer_enabled():
            self._build_limit()

        self.automatic = AutomaticAudio(
            self, service, self._open_computers, open_url,
            mic_panel=self.mic_panel, more_panel=self.preferences,
        )
        self.feedback = self.automatic.feedback.description
        widgets.add(self.view, self.automatic.view)
        yield

        self.local_row = None
        if self.switch_panel is not None:
            self.local_row = _ComputerSwitchRow(
                'local',
                is_local=True,
                on_play_on=lambda _id, target: self.set_local_route(target),
                on_volume=lambda _id, value: self.set_local_mix(volume=value),
                on_mute=lambda _id, muted: self.set_local_mix(muted=muted),
                on_action=self._row_action,
                on_toggle_mixer=self.toggle_mixer if feature_flags.audio_mixer_enabled() else None,
                on_local_mute=lambda muted: self.set_local_mix(mute_shared_here=muted),
                on_local_volume=lambda value: self.set_local_mix(shared_here_volume=value),
            )
            self.switch_panel.add(self.local_row)
            self._peers_container = widgets.stack(spacing=0)
            self._peers_row = OptionRow(content=self._peers_container, padding=0)
            self._peers_row.set_inset(0)
            self.switch_panel.add(self._peers_row)
            self._empty_peers = self.switch_panel.add(TaskRow(actions=1))
            self._empty_peers_shown = None
            widgets.add(self.view, self.switch_panel.view)
            yield

        # Section 2: Output device (visible in the default view)
        output_popup = self._make_choice('output', N_('Output device'))
        self.output = output_popup
        output_wrap = widgets.compact_popup(output_popup)
        output_wrap.widthAnchor().constraintEqualToConstant_(236).setActive_(True)
        self.output_row = self.output_panel.add(OptionRow(tr('Choose a device'), output_wrap, description=' '))
        if feature_flags.audio_mixer_enabled():
            self.output_row.reading_minimum = 260
            self.output_row.stacked_alignment = AppKit.NSLayoutAttributeLeading
            self._build_master()
        widgets.add(self.view, self.output_panel.view)
        yield

        # Section 3: Share microphone (isolated from sound hearing; virtual mic only when needed)
        mic_popup = self._make_choice('mic_input', N_('Microphone'))
        mic_wrap = widgets.compact_popup(mic_popup)
        mic_wrap.widthAnchor().constraintEqualToConstant_(236).setActive_(True)
        self.mic_panel.add(OptionRow(tr('Microphone'), mic_wrap))
        widgets.add(self.view, self.mic_panel.view)

        # Section 4: More disclosure (Crossing-specific options & media keys link)
        app_popup = self._make_choice('capture_app', N_('App to share'))
        app_wrap = widgets.compact_popup(app_popup)
        app_wrap.widthAnchor().constraintEqualToConstant_(236).setActive_(True)
        self.preferences.add(OptionRow(tr('App to share'), app_wrap))
        self.mute_local_speaker = switch(self.preferences, MUTE_SPEAKERS,
                                         lambda enabled: self._change(mute_local_speaker=enabled))
        self._more_panel = SectionPanel('')
        self._more_panel.heading.setHidden_(True)
        self.more = self._more_panel.add(DisclosureRow(tr('More'), self.preferences.view))
        widgets.add(self.view, self._more_panel.view)
        yield
        self.refresh()

    def _build_limit(self):
        # Add this before AutomaticAudio mounts its existing controls in More.
        title = tr('Volume limit')
        line = widgets.stack(False, spacing=10)
        self.limit_slider = _slider(title, lambda value: self.set_output_mix(limit=value), self._targets)
        self.limit_label = _percentage()
        line.addArrangedSubview_(self.limit_slider)
        line.addArrangedSubview_(self.limit_label.view)
        self.preferences.add(OptionRow(title, line, fill_control=True, wrap_title=True))

    def _build_master(self):
        body = widgets.stack(spacing=10)
        header = widgets.stack(False, spacing=12)
        self.master_title = widgets.Label(tr('Incoming sound'), tokens.TYPE['option'], 600)
        self.master_note = widgets.Label('', tokens.TYPE['small'], ink='ink_3', wrap=True,
                                         align=AppKit.NSTextAlignmentRight)
        header.addArrangedSubview_(widgets.hug(self.master_title.view))
        header.addArrangedSubview_(widgets.hug(self.master_note.view, 1))
        widgets.add(body, header)
        self._master_muted = False
        self._master = _MixStrip(lambda value: self.set_output_mix(volume=value),
                                 lambda: self.set_output_mix(muted=not self._master_muted))
        self.master_slider = self._master.slider
        self.master_mute_button = self._master.mute_button
        self.master_meter = self._master.meter
        self.master_volume_label = self._master.volume_label
        widgets.add(body, self._master.view)
        self.hear_all_button = widgets.action_button(tr('Hear all'), lambda: self.set_output_mix(only=''),
                                                     single_line=True)
        self._recovery = widgets.stack(False, spacing=8)
        self._recovery.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self._recovery.addArrangedSubview_(widgets.hug(self.hear_all_button.view))
        widgets.add(body, self._recovery)
        self.master_row = self.output_panel.add(OptionRow(content=body, padding=14))

    def _refresh_master(self, mix, enabled):
        self._master_muted = mix.muted
        self.master_note.set(mix.note, ink='amber' if mix.missing_solo else 'ink_3')
        title = tr('Unmute all') if mix.muted else tr('Mute all')
        self._master.update(
            mix, enabled, source=self.master_title.text, limit=mix.limit,
            volume_label=tr('Volume for {name}').format(name=self.master_title.text),
            mute_title=title, mute_label=_source_label(self.master_title.text, title))
        self.master_slider.setAccessibilityHelp_(mix.note)
        self.hear_all_button.view.setAccessibilityHelp_(mix.note)
        self.hear_all_button.set_enabled(bool(enabled and mix.missing_solo))
        self.hear_all_button.view.setHidden_(not mix.missing_solo)
        self._recovery.setHidden_(not mix.missing_solo)
        _sync_volume(self.limit_slider, self.limit_label, mix.configured_limit, enabled)
        self.limit_slider.setAccessibilityHelp_(mix.note)

    def _make_choice(self, field, title):
        popup = widgets.choice_state()
        popup.setAccessibilityLabel_(tr(title))
        popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
        target = _AudioPopupTarget.alloc().initWithCallback_(lambda index, field=field: self._choose(field, index))
        popup.setTarget_(target)
        popup.setAction_('fire:')
        self._targets.append(target)
        self._choices[field] = popup
        return popup

    @property
    def is_mixer_open(self):
        return self._mixer_open

    def set_mixer_open(self, opened):
        if self.local_row is None or self.local_row.mixer_well is None:
            return False
        self._mixer_open = bool(opened)
        if self.local_row.mixer_well is not None:
            self.local_row.mixer_well.view.setHidden_(not self._mixer_open)
        self.refresh()

    def toggle_mixer(self):
        self.set_mixer_open(not self._mixer_open)

    def add_media_link(self, link):
        self.preferences.add(OptionRow(content=link))
        self.preferences.refresh()

    def open_more(self):
        self.more.set_open(True)
        self.refresh()
        self.more.view.scrollRectToVisible_(self.more.view.bounds())

    def focus_output(self):
        self.focus_choice('output')

    def focus_choice(self, field):
        control = self._choices[field]
        control.scrollRectToVisible_(control.bounds())
        if control.window() is not None and control.window().isKeyWindow():
            control.window().makeFirstResponder_(control)

    def _choose(self, field, index):
        if 0 <= index < len(self._items[field]):
            self._change(**{field: self._items[field][index][0]})

    def set_error(self, error):
        self.error = error

    def _persist(self, save):
        try:
            if save() is False:
                raise SettingsError(tr('The audio setting could not be saved. Try again.'))
        except (SettingsError, OSError) as exc:
            self.set_error(str(exc))
            self.refresh()
            return False
        self.set_error('')
        self.refresh()
        return True

    def _update_prefs(self, transform):
        if self.switch_panel is None:
            return False
        return self._persist(lambda: self._save(transform(desktop_preferences(
            self._settings().get('audio_follow')))))

    def set_hearing(self, enabled):
        return self._persist(lambda: set_hearing(self._settings(), self._save, enabled))

    def set_local_route(self, target):
        return self._update_prefs(lambda prefs: set_local_route(prefs, target))

    def set_local_mix(self, *, volume=None, muted=None, mute_shared_here=None, shared_here_volume=None):
        if mute_shared_here is not None and not feature_flags.audio_mixer_enabled():
            return False
        if shared_here_volume is not None and not feature_flags.audio_local_level_enabled():
            return False
        return self._update_prefs(lambda prefs: set_local_mix(
            prefs, volume=volume, muted=muted, mute_shared_here=mute_shared_here,
            shared_here_volume=shared_here_volume))

    def set_output_mix(self, *, volume=None, limit=None, muted=None, only=None):
        if not feature_flags.audio_mixer_enabled():
            return False
        return self._update_prefs(lambda prefs: set_output_mix(
            prefs, volume=volume, limit=limit, muted=muted, only=only))

    def set_peer_route(self, peer_id, *, play_on=None, volume=None, muted=None):
        if self.switch_panel is None:
            return False
        return self._persist(lambda: save_peer_route(
            self._settings(), self._save, peer_id, play_on=play_on, volume=volume, muted=muted,
            leave=self.leave_paired_playback, review=self.review_paired_playback))

    def set_app_route(self, app_id, *, name=None, play_on=None, volume=None, muted=None, local_muted=None):
        if not feature_flags.audio_mixer_enabled():
            return False
        if app_id == OTHER_APPS:
            return self._update_prefs(lambda prefs: set_other_apps_route(prefs, play_on=play_on,
                                                                         volume=volume, muted=muted))
        return self._update_prefs(lambda prefs: set_app_route(prefs, app_id, name=name, play_on=play_on,
                                                              volume=volume, muted=muted, local_muted=local_muted))

    def reset_app_route(self, app_id):
        if not feature_flags.audio_mixer_enabled():
            return False
        if app_id == OTHER_APPS:
            return self._update_prefs(reset_other_apps_route)
        return self._update_prefs(lambda prefs: reset_app_route(prefs, app_id))

    def _change(self, **changes):
        if not SWITCH_FIELDS.isdisjoint(changes):
            return False
        if 'hear_controlled' in changes:
            return self.set_hearing(changes.pop('hear_controlled'))
        if 'output' in changes and feature_flags.audio_mixer_enabled():
            device = changes.pop('output')
            return self._update_prefs(lambda prefs: set_output_device(
                dict(prefs, **changes), device, current_limit=self.master_slider.maxValue()))
        return self._persist(lambda: self._save(desktop_preferences(dict(
            desktop_preferences(self._settings().get('audio_follow')), **changes))))

    def _resume(self):
        if self._service is not None:
            self._service.resume()
        self.refresh()

    def _row_action(self, row_id, action, reason, owner):
        if self.switch_panel is None:
            return False
        if action == 'review_playback' and self.review_paired_playback:
            return self._persist(lambda: self.review_paired_playback(row_id))
        if action == 'reset_routes' and row_id == 'local' and not feature_flags.audio_mixer_enabled():
            return self._update_prefs(lambda prefs: desktop_preferences(dict(prefs, app_routes={}, other_apps={})))
        peer_id = (desktop_preferences(self._settings().get('audio_follow'))['local_route']
                   if row_id == 'local' else row_id)
        self.automatic.perform_switch_action(
            peer_id, action, reason, owner, **({'sending': True} if row_id == 'local' else {}))

    def _rebuild_peer_rows(self, peer_models):
        order = tuple(row.id for row in peer_models)
        if order == self._peer_order:
            return
        self._peer_order = order
        for view in list(self._peers_container.arrangedSubviews()):
            self._peers_container.removeArrangedSubview_(view)
            view.removeFromSuperview()
        self._peer_rows = {}
        for index, row_model in enumerate(peer_models):
            if index:
                holder = widgets.box()
                rule = widgets.hairline()
                holder.addSubview_(rule)
                widgets.pin(rule, holder, (0, 16, 0, 16))
                widgets.add(self._peers_container, holder)
            row = _ComputerSwitchRow(
                row_model.id,
                is_local=False,
                on_play_on=lambda peer_id, play_on: self.set_peer_route(peer_id, play_on=play_on),
                on_volume=lambda peer_id, value: self.set_peer_route(peer_id, volume=value),
                on_mute=lambda peer_id, muted: self.set_peer_route(peer_id, muted=muted),
                on_action=self._row_action,
                on_solo=lambda peer_id: self.set_output_mix(only=peer_id),
            )
            widgets.add(self._peers_container, row.view)
            self._peer_rows[row_model.id] = row

    def _rebuild_programme_rows(self, programme_models, mixer_note):
        well = self.local_row.mixer_well
        if well is None:
            return
        order = (tuple(row.id for row in programme_models), mixer_note)
        if order == self._programme_order:
            return
        self._programme_order = order
        for view in list(well.body.arrangedSubviews()):
            well.body.removeArrangedSubview_(view)
            view.removeFromSuperview()
        well.rows.clear()
        self._programme_rows = {}
        if mixer_note:
            note_label = widgets.Label(mixer_note, tokens.TYPE['small'], ink='ink_3', wrap=True)
            note_holder = widgets.box()
            note_holder.addSubview_(note_label.view)
            widgets.pin(note_label.view, note_holder, (6, 12, 6, 12))
            self._mixer_note_row = OptionRow(content=note_holder, child=True, padding=0)
            self._mixer_note_row.set_inset(0)
            well.add(self._mixer_note_row)
        for item in programme_models:
            row = _ProgrammeMixerRow(
                item.id,
                item.is_other,
                on_route=lambda app_id, name, dest: self.set_app_route(app_id, name=name, play_on=dest),
                on_volume=lambda app_id, name, value: self.set_app_route(app_id, name=name, volume=value),
                on_mute=lambda app_id, name, muted: self.set_app_route(app_id, name=name, muted=muted),
                on_local_mute=lambda app_id, name, value: self.set_app_route(app_id, name=name, local_muted=value),
                on_reset=self.reset_app_route,
            )
            well.add(row)
            self._programme_rows[item.id] = row

    def _meters_visible(self):
        window = self.view.window()
        return (window is not None and window.isVisible() and not window.isMiniaturized()
                and not self.view.isHiddenOrHasHiddenAncestor())

    def _tick_meters(self):
        return self._meters_visible() and refresh_meters(
            self._service, self.local_row.meter, self.master_meter,
            self._peer_rows, self._programme_rows if self._mixer_open else {})

    def _sync_meter_timer(self, model):
        if not meters_active(model, self._service) or not self._meters_visible():
            if self._meter_timer is not None:
                self._meter_timer.invalidate()
                self._meter_timer = None
            return
        if self._meter_timer is not None:
            return
        owner = weakref.ref(self)

        def tick(timer):
            page = owner()
            if page is None or not page._tick_meters():
                timer.invalidate()
                if page is not None:
                    page._meter_timer = None

        self._meter_timer = AppKit.NSTimer.timerWithTimeInterval_repeats_block_(
            METER_INTERVAL_MS / 1000, True, tick)
        AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(self._meter_timer, AppKit.NSRunLoopCommonModes)

    def _refresh_switch(self, model, enabled):
        if self.master_slider is not None:
            self._refresh_master(model.mix, enabled)
            self._sync_meter_timer(model)
        self.local_row.update(
            model.local_row,
            enabled=enabled,
            mixer_open=self._mixer_open,
            overridden_count=model.overridden_app_count,
        )
        if self._mixer_open:
            self._rebuild_programme_rows(model.programme_rows, model.mixer_note)
            for prog in model.programme_rows:
                row = self._programme_rows.get(prog.id)
                if row is not None:
                    row.update(prog, enabled=enabled)
        if self.local_row.mixer_well is not None:
            self.local_row.mixer_well.view.setHidden_(not self._mixer_open)

        # Update paired computers or empty state
        self._rebuild_peer_rows(model.peer_rows)
        for peer_model in model.peer_rows:
            row = self._peer_rows.get(peer_model.id)
            if row is not None:
                row.update(peer_model, enabled=enabled and peer_model.available, only=model.mix.only)
        self._peers_row.view.setHidden_(not model.peer_rows)
        show_empty = not model.has_peers
        if self._empty_peers_shown is not show_empty:
            self._empty_peers_shown = show_empty
            if show_empty:
                self._empty_peers.render(
                    tr('Pair a computer to route and mix sound between computers.'),
                    (tr('Open Computers'), self._open_computers),
                )
            else:
                self._empty_peers.render()
        self.switch_panel.refresh()

    def refresh(self):
        try:
            settings = self._settings()
        except (SettingsError, OSError) as exc:
            self.automatic.feedback.render(str(exc))
            self.automatic.view.setHidden_(False)
            return
        self.automatic.refresh(settings)
        discover = self._mixer_open or self.more.is_open
        enabled = self._service is not None
        state = (self._service.snapshot(discover=discover) if enabled else {}) or {}
        if self.switch_panel is not None:
            model = audio_switch_model(settings, self._service, 'macos', state=state)
            self._refresh_switch(model, enabled)
            raw, note = model.raw, model.output_note
        else:
            raw = desktop_preferences(settings.get('audio_follow'))
            note = output_device_note(state, raw['output']) if enabled else ''
        self.output_row.description.set(note)
        self.output_row.description.view.setHidden_(not note)
        self.output_panel.refresh()
        for field, choices in chooser_items(state, raw, 'macos').items():
            popup = self._choices[field]
            self._items[field] = _sync_popup(popup, self._items.get(field), choices, raw[field], enabled)
        self.mute_local_speaker.value = raw['mute_local_speaker']
        self.mute_local_speaker.set_enabled(enabled)
        self.mic_panel.refresh()
        self.preferences.refresh()
        self._more_panel.refresh()
