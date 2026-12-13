"""Standalone virtual audio switch, per-programme mixer, and device preferences for AppKit."""

from functools import partial
import weakref

import AppKit
import objc

from automatic_audio import AutomaticAudio, TaskRow, switch
from core import feature_flags
from core.audio_page_model import (
    APP_MIXER_TITLE,
    AUDIO_SWITCH_TITLE,
    MUTE_LABEL,
    MUTE_SPEAKERS,
    OTHER_APPS,
    OUTPUT_DEVICE_TITLE,
    PLAY_ON_LABEL,
    RESET_OVERRIDE,
    SHARE_MICROPHONE_TITLE,
    THIS_COMPUTER,
    UNMUTE_LABEL,
    VOLUME_LABEL,
    audio_switch_model,
    chooser_items,
    output_device_note,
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
    set_peer_route,
)
from core.i18n import N_, tr
from grouped_settings import ChildWell, DisclosureRow, OptionRow, SectionPanel
import settings_ledger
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
            self.list_row_owner.arrange(self.bounds().size.width)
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


def _slider(title, callback, targets, *, min_width=96.0):
    control = AppKit.NSSlider.sliderWithValue_minValue_maxValue_target_action_(100.0, 0.0, 100.0, None, None)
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
    widgets.hug(control, AppKit.NSLayoutPriorityDefaultLow)
    widgets.squeeze(control, AppKit.NSLayoutPriorityDefaultLow)
    return control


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
    popup.setEnabled_(bool(enabled))
    return choices_list


class _ProgrammeMixerRow:
    """One app row (or Other apps) inside This computer's expandable App mixer well."""

    def __init__(self, app_id, is_other, *, on_route, on_volume, on_mute, on_reset):
        self.app_id = app_id
        self.is_other = is_other
        self._targets = []
        self._choices = []
        self._current_muted = False
        self._current_name = ''
        self._on_route = on_route
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_reset = on_reset

        self.view = widgets.box(cls=_ResponsiveRowView)
        self.view.list_row_owner = weakref.proxy(self)
        self.body = body = widgets.stack(spacing=6)
        self.view.addSubview_(body)
        widgets.pin(body, self.view, (9, 12, 9, 12))

        # Top row: activity dot + name/status on left, destination popup + Reset on right
        top = widgets.stack(False, spacing=8)
        top.setAlignment_(AppKit.NSLayoutAttributeCenterY)

        reading = widgets.stack(spacing=1)
        title_line = widgets.stack(False, spacing=6)
        title_line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.dot = _dot(6.0)
        self.name_label = widgets.Label('', tokens.TYPE['child'], 500, wrap=False)
        self.name_label.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        self.name_label.view.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationHorizontal)
        title_line.addArrangedSubview_(self.dot)
        title_line.addArrangedSubview_(self.name_label.view)
        widgets.add(reading, title_line)
        self.status_label = widgets.Label('', tokens.TYPE['small'], ink='ink_3', wrap=True)
        widgets.add(reading, self.status_label.view)
        widgets.hug(reading, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(reading, AppKit.NSLayoutPriorityDefaultLow)
        top.addArrangedSubview_(reading)

        right = widgets.stack(False, spacing=6)
        right.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.dest_popup = widgets.choice_state()
        self.dest_popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
        target = _AudioPopupTarget.alloc().initWithCallback_(self._picked_dest)
        self.dest_popup.setTarget_(target)
        self.dest_popup.setAction_('fire:')
        self._targets.append(target)
        self.dest_wrapper = widgets.compact_popup(self.dest_popup)
        self.dest_wrapper.widthAnchor().constraintEqualToConstant_(206).setActive_(True)
        widgets.hug(self.dest_wrapper, AppKit.NSLayoutPriorityRequired)
        right.addArrangedSubview_(self.dest_wrapper)

        self.reset_button = widgets.action_button(tr(RESET_OVERRIDE), self._clicked_reset, single_line=True)
        right.addArrangedSubview_(widgets.hug(self.reset_button.view))
        widgets.hug(right, AppKit.NSLayoutPriorityRequired)
        top.addArrangedSubview_(right)
        widgets.add(body, top)

        # Control strip: Mute + slim level meter + volume slider + mono percentage
        strip = widgets.stack(False, spacing=8)
        strip.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.mute_button = widgets.action_button(tr(MUTE_LABEL), self._clicked_mute, single_line=True)
        self.mute_button.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(62).setActive_(True)
        strip.addArrangedSubview_(widgets.hug(self.mute_button.view))
        self.meter = _meter(52.0, 5.0)
        strip.addArrangedSubview_(self.meter)
        self.slider = _slider(tr(VOLUME_LABEL), self._slid_volume, self._targets, min_width=84.0)
        strip.addArrangedSubview_(self.slider)
        self.volume_label = widgets.Label('100%', tokens.TYPE['small'], ink='ink_2', mono=True,
                                          align=AppKit.NSTextAlignmentRight)
        self.volume_label.view.widthAnchor().constraintEqualToConstant_(38).setActive_(True)
        strip.addArrangedSubview_(widgets.hug(self.volume_label.view))
        widgets.add(body, strip)

    def arrange(self, _width):
        return None

    def _picked_dest(self, index):
        if 0 <= index < len(self._choices):
            self._on_route(self.app_id, self._current_name, self._choices[index][0])

    def _slid_volume(self, value):
        self.volume_label.set(f'{value}%')
        self._on_volume(self.app_id, self._current_name, value)

    def _clicked_mute(self):
        self._on_mute(self.app_id, self._current_name, not self._current_muted)

    def _clicked_reset(self):
        self._on_reset(self.app_id)

    def update(self, model, *, enabled):
        self._current_muted = model.muted
        self._current_name = model.name
        self.name_label.set(model.name, ink='ink_2' if model.waiting else 'ink')
        self.status_label.set(model.status, ink='amber' if model.waiting else 'ink_3')
        self.dot.tone = 'off' if (model.muted or model.waiting) else 'signal' if model.level > 0.02 else 'off'
        self.dot.setNeedsDisplay_(True)
        self.meter.level = model.level
        self.meter.muted = model.muted or model.waiting
        self.meter.setNeedsDisplay_(True)
        self._choices = _sync_popup(self.dest_popup, self._choices, model.play_on_choices, model.play_on, enabled)
        self.dest_popup.setAccessibilityLabel_(tr('{name}, play on').format(name=model.name))
        self.slider.setEnabled_(bool(enabled))
        if int(round(self.slider.doubleValue())) != model.volume:
            self.slider.setDoubleValue_(float(model.volume))
        self.slider.setAccessibilityLabel_(tr('Volume for {name}').format(name=model.name))
        self.volume_label.set(f'{model.volume}%', ink='ink_3' if model.muted else 'ink_2')
        mute_title = tr('Muted') if model.muted else tr(MUTE_LABEL)
        self.mute_button.set_title(mute_title)
        self.mute_button.set_enabled(bool(enabled))
        self.mute_button.view.setAccessibilityLabel_(
            (tr('Unmute {name}') if model.muted else tr('Mute {name}')).format(name=model.name))
        self.reset_button.set_enabled(bool(enabled))
        self.reset_button.view.setHidden_(not model.overridden)


class _ComputerSwitchRow:
    """One computer row (This computer or a paired computer) in the Audio switch panel."""

    def __init__(self, row_id, *, is_local, on_play_on, on_volume, on_mute, on_action, on_toggle_mixer=None):
        self.row_id = row_id
        self.is_local = is_local
        self._targets = []
        self._choices = []
        self._current_muted = False
        self._action_state = ('', '', '')
        self._on_play_on = on_play_on
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_action = on_action
        self._on_toggle_mixer = on_toggle_mixer

        self.view = widgets.box(cls=_ResponsiveRowView)
        self.view.list_row_owner = weakref.proxy(self)
        self.body = widgets.stack(spacing=10)
        self.view.addSubview_(self.body)
        widgets.pin(self.body, self.view, (14, 16, 14, 16))

        # Top header: activity dot + computer name + status on left; Play on + popup on right
        self.header = header = widgets.stack(False, spacing=12)
        header.setAlignment_(AppKit.NSLayoutAttributeCenterY)

        self.reading = reading = widgets.stack(spacing=2)
        title_line = widgets.stack(False, spacing=8)
        title_line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.dot = _dot(8.0)
        self.name_label = widgets.Label('', tokens.TYPE['option'], 600, wrap=False)
        self.name_label.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        widgets.hug(self.name_label.view, AppKit.NSLayoutPriorityDefaultHigh)
        self.name_label.view.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationHorizontal)
        title_line.addArrangedSubview_(self.dot)
        title_line.addArrangedSubview_(self.name_label.view)
        if is_local:
            self.local_badge_text = widgets.Label(tr(THIS_COMPUTER), tokens.TYPE['small'], ink='ink_3')
            widgets.centre_badge_text(self.local_badge_text)
            self.local_badge = widgets.box('well', 'rule', radius=4)
            self.local_badge.addSubview_(self.local_badge_text.view)
            widgets.pin(self.local_badge_text.view, self.local_badge, (2, 6, 2, 6))
            title_line.addArrangedSubview_(widgets.hug(self.local_badge))
        else:
            self.local_badge = None
        spacer = widgets.box()
        widgets.hug(spacer, 1)
        widgets.squeeze(spacer, 1)
        title_line.addArrangedSubview_(spacer)
        widgets.add(reading, title_line)
        self.status_label = widgets.Label('', tokens.TYPE['note'], ink='ink_2', wrap=True)
        widgets.add(reading, self.status_label.view)
        widgets.hug(reading, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(reading, AppKit.NSLayoutPriorityDefaultLow)
        header.addArrangedSubview_(reading)
        self._reading_width = reading.widthAnchor().constraintEqualToAnchor_(header.widthAnchor())
        self._reading_width.setPriority_(AppKit.NSLayoutPriorityRequired - 1)

        route_group = widgets.stack(False, spacing=8)
        route_group.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.play_on_caption = widgets.Label(tr(PLAY_ON_LABEL), tokens.TYPE['small'], ink='ink_3')
        route_group.addArrangedSubview_(widgets.hug(self.play_on_caption.view))
        self.play_on_popup = widgets.choice_state()
        self.play_on_popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
        target = _AudioPopupTarget.alloc().initWithCallback_(self._picked_play_on)
        self.play_on_popup.setTarget_(target)
        self.play_on_popup.setAction_('fire:')
        self._targets.append(target)
        self.play_on_wrapper = widgets.compact_popup(self.play_on_popup)
        self.play_on_wrapper.widthAnchor().constraintEqualToConstant_(218).setActive_(True)
        widgets.hug(self.play_on_wrapper, AppKit.NSLayoutPriorityRequired)
        route_group.addArrangedSubview_(self.play_on_wrapper)
        widgets.hug(route_group, AppKit.NSLayoutPriorityRequired)
        header.addArrangedSubview_(route_group)
        widgets.add(self.body, header)

        # Mixer control strip: Mute + slim level meter + volume slider + percentage + optional App mixer toggle
        strip = widgets.stack(False, spacing=10)
        strip.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.mute_button = widgets.action_button(tr(MUTE_LABEL), self._clicked_mute, single_line=True)
        self.mute_button.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(64).setActive_(True)
        strip.addArrangedSubview_(widgets.hug(self.mute_button.view))
        self.meter = _meter(64.0, 6.0)
        strip.addArrangedSubview_(self.meter)
        self.slider = _slider(tr(VOLUME_LABEL), self._slid_volume, self._targets, min_width=100.0)
        strip.addArrangedSubview_(self.slider)
        self.volume_label = widgets.Label('100%', tokens.TYPE['small'], ink='ink_2', mono=True,
                                          align=AppKit.NSTextAlignmentRight)
        self.volume_label.view.widthAnchor().constraintEqualToConstant_(40).setActive_(True)
        strip.addArrangedSubview_(widgets.hug(self.volume_label.view))
        if is_local and on_toggle_mixer is not None:
            self.mixer_button = widgets.action_button(tr(APP_MIXER_TITLE), on_toggle_mixer, single_line=True)
            strip.addArrangedSubview_(widgets.hug(self.mixer_button.view))
        else:
            self.mixer_button = None
        widgets.add(self.body, strip)

        # Inline action row (hidden unless the row needs approval/permission/recovery attention)
        self.action_bar = widgets.stack(False, spacing=8)
        self.action_button = widgets.action_button('', self._clicked_action, single_line=True)
        self.action_bar.addArrangedSubview_(widgets.hug(self.action_button.view))
        self.action_bar.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        self.action_bar.setHidden_(True)
        widgets.add(self.body, self.action_bar)

        # Expandable per-programme mixer well on This computer
        self.mixer_well = None
        if self.mixer_button is not None:
            self.mixer_well = ChildWell()
            self.mixer_well.view.setHidden_(True)
            widgets.add(self.body, self.mixer_well.view)

    def arrange(self, width):
        stacked = width > 0 and width < 540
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
            self._on_play_on(self.row_id, self._choices[index][0])

    def _slid_volume(self, value):
        self.volume_label.set(f'{value}%')
        self._on_volume(self.row_id, value)

    def _clicked_mute(self):
        self._on_mute(self.row_id, not self._current_muted)

    def _clicked_action(self):
        action, reason, owner = self._action_state
        if action:
            self._on_action(self.row_id, action, reason, owner)

    def update(self, model, *, enabled, mixer_open=False, overridden_count=0):
        self._current_muted = model.muted
        self.name_label.set(model.name)
        if self.local_badge is not None:
            self.local_badge.setHidden_(model.name == tr(THIS_COMPUTER))
        self.status_label.set(model.status, ink='amber' if model.action else 'ink_2')
        self.dot.tone = ('signal' if model.live and not model.muted else
                         'amber' if model.action else
                         'off')
        self.dot.setNeedsDisplay_(True)
        self.meter.level = model.level
        self.meter.muted = model.muted
        self.meter.setNeedsDisplay_(True)
        self._choices = _sync_popup(self.play_on_popup, self._choices, model.play_on_choices, model.play_on, enabled)
        self.play_on_popup.setAccessibilityLabel_(tr('{name}, play on').format(name=model.name))
        self.slider.setEnabled_(bool(enabled))
        if int(round(self.slider.doubleValue())) != model.volume:
            self.slider.setDoubleValue_(float(model.volume))
        self.slider.setAccessibilityLabel_(tr('Volume for {name}').format(name=model.name))
        self.volume_label.set(f'{model.volume}%', ink='ink_3' if model.muted else 'ink_2')
        self.mute_button.set_title(tr('Muted') if model.muted else tr(MUTE_LABEL))
        self.mute_button.set_enabled(bool(enabled))
        self.mute_button.view.setAccessibilityLabel_(
            (tr('Unmute {name}') if model.muted else tr('Mute {name}')).format(name=model.name))
        self._action_state = (model.action, model.action_reason, model.action_owner)
        if model.action and model.action_label:
            self.action_button.set_title(model.action_label)
            self.action_button.set_enabled(bool(enabled))
            self.action_button.view.setAccessibilityLabel_(model.action_label)
            self.action_bar.setHidden_(False)
        else:
            self.action_bar.setHidden_(True)
        if self.mixer_button is not None:
            arrow = '▾' if mixer_open else '▸'
            if overridden_count:
                label = tr('App mixer ({count}) {arrow}').format(count=overridden_count, arrow=arrow)
            else:
                label = tr('App mixer {arrow}').format(arrow=arrow)
            self.mixer_button.set_title(label)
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
        self._targets, self._choices, self._items = [], {}, {}
        self.error = ''
        self._mixer_open = False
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
            )
            self.switch_panel.add(self.local_row)
            self._peers_container = widgets.stack(spacing=0)
            self._peers_row = OptionRow(content=self._peers_container, padding=0)
            self._peers_row.set_inset(0)
            self.switch_panel.add(self._peers_row)
            self._empty_peers = self.switch_panel.add(TaskRow(actions=1))
            widgets.add(self.view, self.switch_panel.view)

        # Section 2: Output device (visible in the default view)
        output_popup = self._make_choice('output', N_('Output device'))
        self.output = output_popup
        output_wrap = widgets.compact_popup(output_popup)
        output_wrap.widthAnchor().constraintEqualToConstant_(236).setActive_(True)
        self.output_row = self.output_panel.add(
            OptionRow(tr('Choose a device'), output_wrap, description=' ')
        )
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
        self.output.scrollRectToVisible_(self.output.bounds())
        if self.output.window() is not None and self.output.window().isKeyWindow():
            self.output.window().makeFirstResponder_(self.output)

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

    def set_local_mix(self, *, volume=None, muted=None):
        return self._update_prefs(lambda prefs: set_local_mix(prefs, volume=volume, muted=muted))

    def set_peer_route(self, peer_id, *, play_on=None, volume=None, muted=None):
        return self._update_prefs(lambda prefs: set_peer_route(prefs, peer_id, play_on=play_on,
                                                               volume=volume, muted=muted))

    def set_app_route(self, app_id, *, name=None, play_on=None, volume=None, muted=None):
        if not feature_flags.audio_mixer_enabled():
            return False
        if app_id == OTHER_APPS:
            return self._update_prefs(lambda prefs: set_other_apps_route(prefs, play_on=play_on,
                                                                         volume=volume, muted=muted))
        return self._update_prefs(lambda prefs: set_app_route(prefs, app_id, name=name, play_on=play_on,
                                                              volume=volume, muted=muted))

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
        return self._persist(lambda: self._save(desktop_preferences(dict(
            desktop_preferences(self._settings().get('audio_follow')), **changes))))

    def _resume(self):
        if self._service is not None:
            self._service.resume()
        self.refresh()

    def _row_action(self, row_id, action, reason, owner):
        if self.switch_panel is None:
            return False
        peer_id = (desktop_preferences(self._settings().get('audio_follow'))['local_route']
                   if row_id == 'local' else row_id)
        self.automatic.perform_switch_action(peer_id, action, reason, owner)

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
                on_reset=self.reset_app_route,
            )
            well.add(row)
            self._programme_rows[item.id] = row

    def _refresh_switch(self, model, enabled):
        self.local_row.update(
            model.local_row,
            enabled=enabled,
            mixer_open=self._mixer_open,
            overridden_count=model.overridden_app_count,
        )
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
                row.update(peer_model, enabled=enabled)
        self._peers_row.view.setHidden_(not model.peer_rows)
        if not model.has_peers:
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
