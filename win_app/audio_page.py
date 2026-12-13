"""Standalone virtual audio switch, per-programme mixer, and device preferences for Qt (Windows & Linux)."""

from functools import partial

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app_config import ConfigError
from automatic_audio import AudioChoice, AutomaticAudio, HearPrompt, TaskRow, reflect_switch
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
    VOLUME_LABEL,
    activate_audio_approval,
    audio_page_model,
    audio_switch_model,
    chooser_items,
    incoming_approval,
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
import theme
import tokens
import widgets


class StatusDot(QWidget):
    """Small circular status lamp painted in Vernier semantic tones."""

    def __init__(self, diameter=8):
        super().__init__()
        self._tone = 'off'
        self.setFixedSize(diameter, diameter)

    def set_tone(self, tone):
        if tone != self._tone:
            self._tone = tone
            self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.colour(self._tone)))
        painter.drawEllipse(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0))


class LevelMeter(QWidget):
    """Slim capsule audio activity meter painted in Vernier tones."""

    def __init__(self, width=64, height=6):
        super().__init__()
        self._level = 0.0
        self._muted = False
        self.setFixedSize(width, height)

    def set_level(self, level, *, muted=False):
        clamped = max(0.0, min(1.0, float(level)))
        if clamped != self._level or bool(muted) != self._muted:
            self._level = clamped
            self._muted = bool(muted)
            self.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        w, h = float(self.width()), float(self.height())
        r = h / 2.0
        painter.setBrush(QColor(theme.colour('rule')))
        painter.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)
        fraction = 0.0 if self._muted else self._level
        if fraction <= 0.01:
            return
        fill_w = min(w, max(h, w * fraction))
        tone = 'fault' if fraction >= 0.96 else 'amber' if fraction >= 0.82 else 'signal'
        painter.setBrush(QColor(theme.colour(tone)))
        painter.drawRoundedRect(QRectF(0.0, 0.0, fill_w, h), r, r)


def _route_choice(minimum):
    combo = AudioChoice()
    combo.setSizeAdjustPolicy(AudioChoice.SizeAdjustPolicy.AdjustToContents)
    combo.setMinimumWidth(minimum)
    # Give translated routes their natural width. Long computer names must
    # still elide instead of expanding the entire settings page.
    combo.setMaximumWidth(300)
    combo.setProperty('setting_caption', True)
    return combo


def _reflect_combo(combo, choices, selected, enabled):
    old = combo.blockSignals(True)
    pairs = list(choices)
    if [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())] != pairs:
        combo.clear()
        for value, label in pairs:
            combo.addItem(label, value)
    index = combo.findData(selected)
    if index >= 0:
        combo.setCurrentIndex(index)
    combo.setEnabled(bool(enabled))
    combo.blockSignals(old)


def _reflect_slider(slider, value, enabled):
    old = slider.blockSignals(True)
    if slider.value() != value:
        slider.setValue(int(value))
    slider.setEnabled(bool(enabled))
    slider.blockSignals(old)


def _style_audio_rows(panel):
    visible = [row for row in panel.rows if not row.isHidden()]
    for row in visible:
        role = 'audio-row-last' if row is visible[-1] else 'audio-row'
        if row.property('grouped') != role:
            row.setProperty('grouped', role)
            theme.repolish(row)


class _ProgrammeMixerRow(QFrame):
    """One programme row (or Other apps) inside This computer's expandable App mixer."""

    def __init__(self, app_id, is_other, *, on_route, on_volume, on_mute, on_reset):
        super().__init__()
        self.app_id = app_id
        self.is_other = is_other
        self._current_muted = False
        self._current_name = ''
        self._on_route = on_route
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_reset = on_reset

        self.setProperty('vernier', 'plain')
        self.setProperty('balanced_value_well', True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        body = QVBoxLayout(self)
        body.setContentsMargins(12, 9, 12, 9)
        body.setSpacing(6)

        # Top row: activity dot + name/status on left, destination combo + Reset on right
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)

        reading = QVBoxLayout()
        reading.setContentsMargins(0, 0, 0, 0)
        reading.setSpacing(1)
        title_line = QHBoxLayout()
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(6)
        self.dot = StatusDot(6)
        self.name_label = widgets.label('', 'grouped-child', wrap=False)
        self.name_label.setFont(theme.font(tokens.TYPE['child'], 500))
        title_line.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addWidget(self.name_label, 1)
        reading.addLayout(title_line)
        self.status_label = widgets.label('', 'grouped-fine', wrap=True)
        reading.addWidget(self.status_label)
        top.addLayout(reading, 1)

        self.dest_combo = _route_choice(220)
        self.dest_combo.currentIndexChanged.connect(self._picked_dest)
        top.addWidget(self.dest_combo, 0, Qt.AlignmentFlag.AlignVCenter)

        self.reset_button = widgets.ActionButton(tr(RESET_OVERRIDE))
        self.reset_button.clicked.connect(lambda _checked=False: self._on_reset(self.app_id))
        top.addWidget(self.reset_button, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(top)

        # Control strip: Mute + slim level meter + volume slider + monospace %
        strip = QHBoxLayout()
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(8)
        self.mute_button = widgets.ActionButton(tr(MUTE_LABEL))
        self.mute_button.setMinimumWidth(62)
        self.mute_button.clicked.connect(self._clicked_mute)
        strip.addWidget(self.mute_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.meter = LevelMeter(52, 5)
        strip.addWidget(self.meter, 0, Qt.AlignmentFlag.AlignVCenter)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(100)
        self.slider.setMinimumWidth(84)
        self.slider.setAccessibleName(tr(VOLUME_LABEL))
        self.slider.valueChanged.connect(self._slid_volume)
        strip.addWidget(self.slider, 1, Qt.AlignmentFlag.AlignVCenter)
        self.volume_label = widgets.label('100%', 'audio-volume')
        self.volume_label.setFont(theme.mono_font(tokens.TYPE['small']))
        self.volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.volume_label.setFixedWidth(38)
        strip.addWidget(self.volume_label, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(strip)

    def _picked_dest(self, _index):
        data = self.dest_combo.currentData()
        if data is not None:
            self._on_route(self.app_id, self._current_name, data)

    def _slid_volume(self, value):
        self.volume_label.setText(f'{value}%')
        self._on_volume(self.app_id, self._current_name, value)

    def _clicked_mute(self, _checked=False):
        self._on_mute(self.app_id, self._current_name, not self._current_muted)

    def update_model(self, model, *, enabled):
        self._current_muted = model.muted
        self._current_name = model.name
        self.name_label.setText(model.name)
        name_role = 'grouped-child-muted' if model.waiting else 'grouped-child'
        if self.name_label.property('vernier') != name_role:
            self.name_label.setProperty('vernier', name_role)
            theme.repolish(self.name_label)
        self.status_label.setText(model.status)
        status_role = 'audio-status-warn' if model.waiting else 'grouped-fine'
        if self.status_label.property('vernier') != status_role:
            self.status_label.setProperty('vernier', status_role)
            theme.repolish(self.status_label)
        self.dot.set_tone('off' if (model.muted or model.waiting) else 'signal' if model.level > 0.02 else 'off')
        self.meter.set_level(model.level, muted=model.muted or model.waiting)
        _reflect_combo(self.dest_combo, model.play_on_choices, model.play_on, enabled)
        self.dest_combo.setAccessibleName(tr('{name}, play on').format(name=model.name))
        _reflect_slider(self.slider, model.volume, enabled)
        self.slider.setAccessibleName(tr('Volume for {name}').format(name=model.name))
        self.volume_label.setText(f'{model.volume}%')
        vol_role = 'audio-volume-muted' if model.muted else 'audio-volume'
        if self.volume_label.property('vernier') != vol_role:
            self.volume_label.setProperty('vernier', vol_role)
            theme.repolish(self.volume_label)
        self.mute_button.setText(tr('Muted') if model.muted else tr(MUTE_LABEL))
        self.mute_button.setEnabled(bool(enabled))
        self.mute_button.setAccessibleName(
            (tr('Unmute {name}') if model.muted else tr('Mute {name}')).format(name=model.name))
        self.reset_button.setEnabled(bool(enabled))
        self.reset_button.setVisible(bool(model.overridden))


class _ComputerSwitchRow(QFrame):
    """One computer row (This computer or a paired computer) in the Qt Audio switch section."""

    def __init__(self, row_id, *, is_local, on_play_on, on_volume, on_mute, on_action, on_toggle_mixer=None):
        super().__init__()
        self.row_id = row_id
        self.is_local = is_local
        self._current_muted = False
        self._action_state = ('', '', '')
        self._on_play_on = on_play_on
        self._on_volume = on_volume
        self._on_mute = on_mute
        self._on_action = on_action

        self.setProperty('vernier', 'plain')
        self.setProperty('grouped', 'audio-row')
        self.setProperty('balanced_value_well', True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 13, 16, 13)
        self.body.setSpacing(10)

        # Responsive header: name + status on left, Play on + combo on right
        self.header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.header.setContentsMargins(0, 0, 0, 0)
        self.header.setSpacing(12)

        reading = QVBoxLayout()
        reading.setContentsMargins(0, 0, 0, 0)
        reading.setSpacing(2)
        title_line = QHBoxLayout()
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(8)
        self.dot = StatusDot(8)
        self.name_label = widgets.label('', 'grouped-option', wrap=False)
        self.name_label.setFont(theme.font(tokens.TYPE['option'], 600))
        title_line.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addWidget(self.name_label, 0, Qt.AlignmentFlag.AlignVCenter)
        if is_local:
            self.local_badge = QFrame()
            self.local_badge.setProperty('grouped', 'scope')
            badge_layout = QHBoxLayout(self.local_badge)
            badge_layout.setContentsMargins(6, 2, 6, 2)
            self.local_badge_text = widgets.label(tr(THIS_COMPUTER), 'grouped-scope')
            self.local_badge_text.setFont(theme.font(tokens.TYPE['small']))
            widgets.centre_badge_text(self.local_badge_text)
            badge_layout.addWidget(self.local_badge_text)
            title_line.addWidget(self.local_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.local_badge = None
        title_line.addStretch(1)
        reading.addLayout(title_line)
        self.status_label = widgets.label('', 'grouped-description', wrap=True)
        reading.addWidget(self.status_label)
        self.header.addLayout(reading, 1)

        route_host = QWidget()
        route_host.setProperty('vernier', 'plain')
        route_host.setProperty('balanced_value_well', True)
        route_line = QHBoxLayout(route_host)
        route_line.setContentsMargins(0, 0, 0, 0)
        route_line.setSpacing(8)
        self.play_on_caption = widgets.label(tr(PLAY_ON_LABEL), 'grouped-fine')
        route_line.addWidget(self.play_on_caption, 0, Qt.AlignmentFlag.AlignVCenter)
        self.play_on_combo = _route_choice(236)
        self.play_on_combo.currentIndexChanged.connect(self._picked_play_on)
        route_line.addWidget(self.play_on_combo, 0, Qt.AlignmentFlag.AlignVCenter)
        self.header.addWidget(route_host, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(self.header)

        # Control strip: Mute + slim level meter + volume slider + mono % + optional App mixer toggle
        strip = QHBoxLayout()
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(10)
        self.mute_button = widgets.ActionButton(tr(MUTE_LABEL))
        self.mute_button.setMinimumWidth(64)
        self.mute_button.clicked.connect(self._clicked_mute)
        strip.addWidget(self.mute_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.meter = LevelMeter(64, 6)
        strip.addWidget(self.meter, 0, Qt.AlignmentFlag.AlignVCenter)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(100)
        self.slider.setMinimumWidth(100)
        self.slider.setAccessibleName(tr(VOLUME_LABEL))
        self.slider.valueChanged.connect(self._slid_volume)
        strip.addWidget(self.slider, 1, Qt.AlignmentFlag.AlignVCenter)
        self.volume_label = widgets.label('100%', 'audio-volume')
        self.volume_label.setFont(theme.mono_font(tokens.TYPE['small']))
        self.volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.volume_label.setFixedWidth(40)
        strip.addWidget(self.volume_label, 0, Qt.AlignmentFlag.AlignVCenter)
        if is_local and on_toggle_mixer is not None:
            self.mixer_button = widgets.ActionButton(tr(APP_MIXER_TITLE))
            self.mixer_button.clicked.connect(lambda _checked=False: on_toggle_mixer())
            strip.addWidget(self.mixer_button, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.mixer_button = None
        self.body.addLayout(strip)

        # Inline action row (hidden unless attention needed)
        self.action_host = QWidget()
        self.action_host.setProperty('vernier', 'plain')
        action_bar = QHBoxLayout(self.action_host)
        action_bar.setContentsMargins(0, 0, 0, 0)
        action_bar.setSpacing(8)
        self.action_button = widgets.ActionButton('')
        self.action_button.clicked.connect(self._clicked_action)
        action_bar.addWidget(self.action_button)
        action_bar.addStretch(1)
        self.action_host.hide()
        self.body.addWidget(self.action_host)

        # Expandable per-programme mixer well on This computer
        self.mixer_well = None
        if self.mixer_button is not None:
            self.mixer_well = ChildWell()
            self.mixer_well.body.setContentsMargins(0, 4, 0, 4)
            self.mixer_well.hide()
            self.body.addWidget(self.mixer_well)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        stacked = 0 < self.width() < 540
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self.header.direction() != direction:
            self.header.setDirection(direction)
            self.header.setSpacing(8 if stacked else 12)

    def _picked_play_on(self, _index):
        data = self.play_on_combo.currentData()
        if data is not None:
            self._on_play_on(self.row_id, data)

    def _slid_volume(self, value):
        self.volume_label.setText(f'{value}%')
        self._on_volume(self.row_id, value)

    def _clicked_mute(self, _checked=False):
        self._on_mute(self.row_id, not self._current_muted)

    def _clicked_action(self, _checked=False):
        action, reason, owner = self._action_state
        if action:
            self._on_action(self.row_id, action, reason, owner)

    def update_model(self, model, *, enabled, mixer_open=False, overridden_count=0):
        self._current_muted = model.muted
        self.name_label.setText(model.name)
        if self.local_badge is not None:
            self.local_badge.setVisible(model.name != tr(THIS_COMPUTER))
        self.status_label.setText(model.status)
        status_role = 'audio-status-warn' if model.action else 'grouped-description'
        if self.status_label.property('vernier') != status_role:
            self.status_label.setProperty('vernier', status_role)
            theme.repolish(self.status_label)
        self.dot.set_tone('signal' if model.live and not model.muted else 'amber' if model.action else 'off')
        self.meter.set_level(model.level, muted=model.muted)
        _reflect_combo(self.play_on_combo, model.play_on_choices, model.play_on, enabled)
        self.play_on_combo.setAccessibleName(tr('{name}, play on').format(name=model.name))
        _reflect_slider(self.slider, model.volume, enabled)
        self.slider.setAccessibleName(tr('Volume for {name}').format(name=model.name))
        self.volume_label.setText(f'{model.volume}%')
        vol_role = 'audio-volume-muted' if model.muted else 'audio-volume'
        if self.volume_label.property('vernier') != vol_role:
            self.volume_label.setProperty('vernier', vol_role)
            theme.repolish(self.volume_label)
        self.mute_button.setText(tr('Muted') if model.muted else tr(MUTE_LABEL))
        self.mute_button.setEnabled(bool(enabled))
        self.mute_button.setAccessibleName(
            (tr('Unmute {name}') if model.muted else tr('Mute {name}')).format(name=model.name))
        self._action_state = (model.action, model.action_reason, model.action_owner)
        if model.action and model.action_label:
            self.action_button.setText(model.action_label)
            self.action_button.setEnabled(bool(enabled))
            self.action_button.setAccessibleName(model.action_label)
            self.action_host.show()
        else:
            self.action_host.hide()
        if self.mixer_button is not None:
            arrow = '▾' if mixer_open else '▸'
            if overridden_count:
                label = tr('App mixer ({count}) {arrow}').format(count=overridden_count, arrow=arrow)
            else:
                label = tr('App mixer {arrow}').format(arrow=arrow)
            self.mixer_button.setText(label)


def _audio_section_panel(title):
    panel = SectionPanel(title)
    panel.body.setSpacing(0)
    card = QFrame()
    card.setProperty('grouped', 'audio-section')
    card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    card_layout = QVBoxLayout(card)
    card_layout.setContentsMargins(0, 0, 0, 0)
    card_layout.setSpacing(0)
    panel.body.addWidget(card)
    panel._card = card
    panel._card_layout = card_layout
    panel.rows = []

    def add_row(widget):
        widgets.detach_widget(widget)
        card_layout.addWidget(widget)
        panel.rows.append(widget)
        return widget

    panel.add = add_row
    return panel


class AudioPage(QWidget):
    def __init__(self, settings, save, platform, *, service=None, open_computers=None, open_url=None):
        super().__init__()
        self.setProperty('balanced_value_well', True)
        self._settings, self._save, self._platform = settings, save, platform
        self._service = service
        self._open_computers = open_computers or (lambda: None)
        self.error = ''
        self._heard_notice = None
        self._mixer_open = False
        self._peer_rows = {}
        self._peer_order = ()
        self._programme_rows = {}
        self._programme_order = ()
        self._choices = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Build dedicated sections so AutomaticAudio mounts mic & legacy Crossing controls in place.
        self.switch_panel = _audio_section_panel(tr(AUDIO_SWITCH_TITLE)) if feature_flags.AUDIO_SWITCH_ENABLED else None
        self.output_panel = _audio_section_panel(tr(OUTPUT_DEVICE_TITLE))
        self.mic_panel = _audio_section_panel(tr(SHARE_MICROPHONE_TITLE))
        self.preferences = SectionPanel('')
        self.preferences.title.hide()
        self.preferences.layout().setSpacing(0)
        self.preferences.body.setSpacing(0)

        self.automatic = AutomaticAudio(
            self, service, self._open_computers, open_url,
            mic_panel=self.mic_panel, more_panel=self.preferences,
        )
        layout.addWidget(self.automatic)
        self.feedback = self.automatic.feedback.description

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
            self._peers_container = QWidget()
            self._peers_container.setProperty('vernier', 'plain')
            self._peers_layout = QVBoxLayout(self._peers_container)
            self._peers_layout.setContentsMargins(0, 0, 0, 0)
            self._peers_layout.setSpacing(0)
            self.switch_panel.add(self._peers_container)
            self._empty_peers = self.switch_panel.add(TaskRow(actions=1))
            layout.addWidget(self.switch_panel)

        # Section 2: Output device (directly visible in the default view)
        self.output = self._make_choice('output', N_('Output device'))
        self.output_row = self._add_labeled_row(self.output_panel, tr('Choose a device'), self.output, with_note=True)
        layout.addWidget(self.output_panel)

        # Section 3: Share microphone (isolated; virtual mic note shown only when needed)
        mic_combo = self._make_choice('mic_input', N_('Microphone'))
        self._add_labeled_row(self.mic_panel, tr('Microphone'), mic_combo)
        layout.addWidget(self.mic_panel)

        # Section 4: More disclosure (Crossing options & media keys link)
        app_combo = self._make_choice('capture_app', N_('App to share'))
        self._add_preference(tr('App to share'), app_combo)
        self.mute_local_speaker = widgets.Switch('')
        self.mute_local_speaker.setFixedWidth(44)
        self.mute_local_speaker.setAccessibleName(tr(MUTE_SPEAKERS))
        self.mute_local_speaker.toggled.connect(lambda enabled: self._change(mute_local_speaker=enabled))
        self._add_preference(tr(MUTE_SPEAKERS), self.mute_local_speaker)
        self.more = DisclosureRow(tr('More'), self.preferences, nested=True)
        # The preference rows already supply the same trailing inset as the
        # output and microphone rows. Keep just the disclosure's leading indent.
        holder = self.preferences.parentWidget().layout()
        margins = holder.contentsMargins()
        margins.setRight(0)
        holder.setContentsMargins(margins)
        self.more.button.toggled.connect(lambda _: self.refresh())
        layout.addWidget(self.more)

        self._refresh_timer = QTimer(self, interval=500)
        self._refresh_timer.timeout.connect(self.refresh)
        self._settings_loaded = False
        self.setEnabled(False)
        self.refresh()

    def _make_choice(self, field, title):
        control = AudioChoice()
        control.setAccessibleName(tr(title))
        control.setFixedWidth(236)
        control.setProperty('setting_caption', True)
        control.currentIndexChanged.connect(
            lambda _, field=field, control=control: self._change(**{field: control.currentData()})
        )
        self._choices[field] = control
        return control

    def _add_labeled_row(self, panel, title, control, *, with_note=False):
        row = QFrame()
        row.setProperty('grouped', 'audio-row')
        row.setProperty('balanced_value_well', True)
        outer = QVBoxLayout(row)
        outer.setContentsMargins(16, 11, 16, 11)
        outer.setSpacing(4)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        label = widgets.label(title, 'grouped-option', wrap=True)
        label.setFont(theme.font(tokens.TYPE['option'], 600))
        label.setBuddy(control)
        line.addWidget(label, 1)
        line.addWidget(control)
        outer.addLayout(line)
        if with_note:
            row.description = widgets.label('', 'grouped-description', wrap=True)
            row.description.hide()
            outer.addWidget(row.description)
        panel.add(row)
        return row

    def _add_preference(self, title, control):
        row = QFrame()
        row.setProperty('grouped', 'audio-row')
        row.setProperty('balanced_value_well', True)
        line = QHBoxLayout(row)
        line.setContentsMargins(16, 10, 16, 10)
        line.setSpacing(8)
        label = widgets.label(title, 'grouped-option', wrap=True)
        label.setBuddy(control)
        line.addWidget(label, 1)
        line.addWidget(control)
        self.preferences.add(row)

    @property
    def is_mixer_open(self):
        return self._mixer_open

    def set_mixer_open(self, opened):
        if self.local_row is None or self.local_row.mixer_well is None:
            return False
        self._mixer_open = bool(opened)
        if self.local_row.mixer_well is not None:
            self.local_row.mixer_well.setVisible(self._mixer_open)
        self.refresh()

    def toggle_mixer(self):
        self.set_mixer_open(not self._mixer_open)

    def focus_output(self):
        self.output.setFocus()
        widgets.reveal(self.output_row)

    def show_audio_prompt(self, owner, *, inline):
        try:
            settings = self._settings()
        except (ConfigError, OSError):
            return
        _raw, _peer, _sound, _mic, offer, incoming = audio_page_model(settings, self._service)
        if inline or not (offer or incoming):
            if self._heard_notice is not None:
                self._heard_notice.hide()
            return
        if self._heard_notice is None:
            self._heard_notice = HearPrompt(owner)
        if incoming:
            peer, request, message = incoming
            open_audio = partial(activate_audio_approval, self._service, peer, request,
                                 lambda: owner._open_audio_page(peer=peer))
            self._heard_notice.present(message, (tr('Allow'), tr('Decline')),
                                       partial(self._service.respond_to_audio_approval, peer, request),
                                       open_audio=open_audio)
        elif offer:
            ticket, message = offer
            self._heard_notice.present(message, (tr('Turn on'), tr('Not now')),
                                       partial(self._service.respond_to_hear_prompt, ticket))

    def notification_request(self, *, peer=None):
        try:
            return incoming_approval(self._settings(), self._service, peer=peer)
        except (ConfigError, OSError):
            return None

    def add_media_link(self, link):
        self.preferences.add(OptionRow(content=link)).setProperty('grouped', 'audio-row-last')

    def open_more(self):
        self.more.set_open(True)
        self.refresh()
        self.more.button.setFocus()

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        if self._heard_notice is not None and self.window().isActiveWindow():
            self._heard_notice.hide()
        self.refresh()
        self._refresh_timer.start()

    @theme.qt_override
    def hideEvent(self, event):
        self._refresh_timer.stop()
        super().hideEvent(event)

    def set_error(self, error):
        self.error = error

    def _persist(self, save):
        try:
            if save() is False:
                raise ConfigError(tr('The audio setting could not be saved. Try again.'))
        except (ConfigError, OSError) as exc:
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
        while self._peers_layout.count():
            item = self._peers_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._peer_rows = {}
        for index, row_model in enumerate(peer_models):
            row = _ComputerSwitchRow(
                row_model.id,
                is_local=False,
                on_play_on=lambda peer_id, play_on: self.set_peer_route(peer_id, play_on=play_on),
                on_volume=lambda peer_id, value: self.set_peer_route(peer_id, volume=value),
                on_mute=lambda peer_id, muted: self.set_peer_route(peer_id, muted=muted),
                on_action=self._row_action,
            )
            role = 'audio-row-last' if index == len(peer_models) - 1 else 'audio-row'
            row.setProperty('grouped', role)
            self._peers_layout.addWidget(row)
            self._peer_rows[row_model.id] = row

    def _rebuild_programme_rows(self, programme_models, mixer_note):
        well = self.local_row.mixer_well
        if well is None:
            return
        order = (tuple(row.id for row in programme_models), mixer_note)
        if order == self._programme_order:
            return
        self._programme_order = order
        while well.body.count():
            item = well.body.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        well.rows.clear()
        self._programme_rows = {}
        if mixer_note:
            note_frame = QFrame()
            note_frame.setProperty('vernier', 'plain')
            note_layout = QVBoxLayout(note_frame)
            note_layout.setContentsMargins(12, 6, 12, 4)
            note_label = widgets.label(mixer_note, 'grouped-fine', wrap=True)
            note_layout.addWidget(note_label)
            well.add(note_frame)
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
        self.local_row.update_model(
            model.local_row,
            enabled=enabled,
            mixer_open=self._mixer_open,
            overridden_count=model.overridden_app_count,
        )
        self._rebuild_programme_rows(model.programme_rows, model.mixer_note)
        for prog in model.programme_rows:
            row = self._programme_rows.get(prog.id)
            if row is not None:
                row.update_model(prog, enabled=enabled)
        if self.local_row.mixer_well is not None:
            self.local_row.mixer_well.setVisible(self._mixer_open)

        # Update paired computers or unpaired state
        self._rebuild_peer_rows(model.peer_rows)
        for peer_model in model.peer_rows:
            row = self._peer_rows.get(peer_model.id)
            if row is not None:
                row.update_model(peer_model, enabled=enabled)
        self._peers_container.setVisible(bool(model.peer_rows))
        if not model.has_peers:
            self._empty_peers.set_status(
                tr('Pair a computer to route and mix sound between computers.'),
                (tr('Open Computers'), self._open_computers),
            )
        else:
            self._empty_peers.set_status()
        _style_audio_rows(self.switch_panel)

    def refresh(self):
        try:
            settings = self._settings()
        except (ConfigError, OSError) as exc:
            self.automatic.feedback.set_status(str(exc))
            self.automatic.show()
            return
        if not self._settings_loaded:
            self._settings_loaded = True
            self.setEnabled(True)
        self.automatic.refresh(settings)
        discover = self._mixer_open or self.more.is_open
        enabled = self._service is not None
        state = (self._service.snapshot(discover=discover) if enabled else {}) or {}
        if self.switch_panel is not None:
            model = audio_switch_model(settings, self._service, self._platform, state=state)
            self._refresh_switch(model, enabled)
            raw, note = model.raw, model.output_note
        else:
            raw = desktop_preferences(settings.get('audio_follow'))
            note = output_device_note(state, raw['output']) if enabled else ''
        self.output_row.description.setText(note)
        self.output_row.description.setVisible(bool(note))
        _style_audio_rows(self.output_panel)
        for field, choices in chooser_items(state, raw, self._platform).items():
            _reflect_combo(self._choices[field], choices, raw[field], enabled)
        reflect_switch(self.mute_local_speaker, raw['mute_local_speaker'], enabled)
        _style_audio_rows(self.mic_panel)
        _style_audio_rows(self.preferences)
