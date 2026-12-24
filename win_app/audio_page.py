"""Standalone virtual audio switch, per-programme mixer, and device preferences for Qt (Windows & Linux)."""

import logging
from functools import partial

LOGGER = logging.getLogger(__name__)

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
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
    activate_audio_approval,
    audio_page_model,
    audio_switch_model,
    chooser_items,
    incoming_approval,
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

    def set_activity(self, level):
        if not self._muted:
            self.set_level(level)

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


def _reflect_slider(slider, value, enabled, *, maximum=100):
    old = slider.blockSignals(True)
    if slider.maximum() != maximum:
        slider.setMaximum(maximum)
    if slider.value() != value:
        slider.setValue(int(value))
    slider.setEnabled(bool(enabled and maximum))
    slider.blockSignals(old)


def _style_audio_rows(panel):
    visible = [row for row in panel.rows if not row.isHidden()]
    for row in visible:
        role = 'audio-row-last' if row is visible[-1] else 'audio-row'
        if row.property('grouped') != role:
            row.setProperty('grouped', role)
            theme.repolish(row)


class _VolumeSlider(QSlider):
    """Keep native keyboard and pointer behaviour, with the settings focus ring."""

    def __init__(self, on_change):
        super().__init__(Qt.Orientation.Horizontal)
        self.setProperty('vernier', 'plain')
        self.setRange(0, 100)
        self.setMinimumSize(48, 24)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.valueChanged.connect(on_change)
        self.refresh_colours()

    def refresh_colours(self):
        # A programme sits on the same colour as the default slider's empty track.
        self.setStyleSheet(
            f"QSlider::add-page:horizontal {{ background: {theme.colour('rule')}; }}"
            f'QSlider[quiet="true"]::sub-page:horizontal {{ background: {theme.colour("ink_3")}; }}'
            f"QSlider::sub-page:horizontal:disabled {{ background: {theme.colour('off')}; }}")

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        if widgets.focus_ring_visible(self):
            painter = QPainter(self)
            painter.setPen(QPen(QColor(theme.colour('signal')), 2))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)


def _percentage():
    reading = widgets.label('100%', 'audio-volume')
    reading.setFont(theme.mono_font(tokens.TYPE['small']))
    reading.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    theme.keep_width_floor(reading, lambda: max(40, reading.fontMetrics().horizontalAdvance('100%') + 2))
    return reading


def _reflect_percentage(reading, value, *, quiet):
    reading.setText(f'{value}%')
    role = 'audio-volume-muted' if quiet else 'audio-volume'
    if reading.property('vernier') != role:
        reading.setProperty('vernier', role)
        theme.repolish(reading)


def _set_quiet(slider, quiet):
    if bool(slider.property('quiet')) != quiet:
        slider.setProperty('quiet', quiet)
        theme.repolish(slider)


def _mix_button(on_toggle):
    button = widgets.ActionButton()
    button.setProperty('vernier', 'choice')
    button.setMaximumWidth(240)
    button.setCheckable(True)
    # QAccessible toggleAction (Windows UIA TogglePattern) calls toggle(),
    # which emits toggled without clicked.
    button.toggled.connect(on_toggle)
    return button


def _reflect_checked(button, checked):
    old = button.blockSignals(True)
    button.setChecked(bool(checked))
    button.blockSignals(old)


def _reflect_local_mute(button, name, muted, available, enabled):
    title = tr('Unmute here') if muted else tr('Mute here')
    button.setText(title)
    _reflect_checked(button, muted)
    button.setAccessibleName(f'{title} · {name}')
    button.setVisible(available)
    button.setEnabled(enabled and available)


class _MixStrip(QWidget):
    """One set of columns for outgoing, incoming and programme levels."""

    def __init__(self, on_volume, on_mute, *, programme=False):
        super().__init__()
        self.setProperty('vernier', 'plain')
        # A wide layout's minimum must allow the resize that stacks its button.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        self._line = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._line.setContentsMargins(0, 0, 0, 0)
        self._level = QHBoxLayout()
        self._line.addLayout(self._level, 1)
        self._wide_meter = 52 if programme else 64
        self.meter = LevelMeter(self._wide_meter, 5 if programme else 6)
        self.slider = _VolumeSlider(on_volume)
        self.volume_label = _percentage()
        self._level.addWidget(self.slider, 1)
        self._level.addWidget(self.volume_label)
        if feature_flags.audio_mixer_enabled():
            self._level.insertWidget(0, self.meter)
            self.mute_button = _mix_button(on_mute)
            self._line.addWidget(self.mute_button)
        else:
            # Keep the switch-only build's full-width slider and labelled meter.
            self._line.setDirection(QBoxLayout.Direction.TopToBottom)
            self._line.setSpacing(10)
            self._level.setSpacing(10)
            self.mute_button = widgets.ActionButton(tr(MUTE_LABEL))
            self.mute_button.clicked.connect(lambda _checked=False: on_mute(not self._muted))
            controls = QHBoxLayout()
            controls.setSpacing(10)
            controls.addWidget(self.mute_button)
            controls.addWidget(widgets.label(tr('Audio level'), 'grouped-fine'))
            controls.addWidget(self.meter)
            controls.addStretch(1)
            self._line.addLayout(controls)

    def _reflow(self):
        if not self.mute_button.isCheckable():
            return
        # Reserve the longest translated action, even when another row is muted.
        narrow = self.width() < 370
        captions = (tr('Mute send'), tr('Unmute send'), tr(MUTE_LABEL), tr('Muted'),
                    tr('Mute all'), tr('Unmute all'))
        font = self.mute_button.font()
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        button = max(94 if narrow else 106, max(map(metrics.horizontalAdvance, captions)) + 28)
        gap = 6 if narrow else (8 if self._wide_meter == 52 else 10)
        meter = 34 if narrow else self._wide_meter
        stack = self.width() < meter + 60 + self.volume_label.minimumWidth() + 3 * gap + button
        self._line.setDirection(QBoxLayout.Direction.TopToBottom if stack else QBoxLayout.Direction.LeftToRight)
        self._line.setSpacing(gap)
        self._level.setSpacing(gap)
        self.meter.setFixedWidth(meter)
        self.mute_button.setFixedWidth(min(button, self.width()))
        self._line.setAlignment(self.mute_button, Qt.AlignmentFlag.AlignRight if stack else Qt.AlignmentFlag.AlignVCenter)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    def reflect(self, model, enabled, *, name, title, mute_name, volume_name, quiet=False, maximum=100):
        self._muted = model.muted
        quiet = quiet or model.muted
        self.meter.set_level(model.level, muted=quiet)
        self.meter.setAccessibleName(f"{tr('Audio level')} · {name}")
        _set_quiet(self.slider, quiet)
        _reflect_slider(self.slider, model.volume, enabled, maximum=maximum)
        self.slider.setAccessibleName(volume_name)
        _reflect_percentage(self.volume_label, model.volume, quiet=quiet)
        self.mute_button.setText(title)
        _reflect_checked(self.mute_button, model.muted)
        self.mute_button.setEnabled(enabled)
        self.mute_button.setAccessibleName(mute_name)


class _RouteRow(QFrame):
    """Shared, responsive heading and level controls for sources with a Play on menu."""

    def _build_heading(self, *, programme=False):
        self.setProperty('vernier', 'plain')
        self.setProperty('balanced_value_well', True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        self.body = QVBoxLayout(self)
        margins = (12, 9, 12, 9) if programme else (16, 13, 16, 13)
        self.body.setContentsMargins(*margins)
        self.body.setSpacing(6 if programme else 10)
        self.header = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.header.setSpacing(8)
        self.body.addLayout(self.header)
        reading = QVBoxLayout()
        reading.setSpacing(1 if programme else 2)
        self.header.addLayout(reading, 1)
        title_line = QHBoxLayout()
        title_line.setSpacing(6 if programme else 8)
        self.dot = StatusDot(6 if programme else 8)
        self.name_label = widgets.ElidingLabel()
        self.name_label.setProperty('vernier', 'grouped-child' if programme else 'grouped-option')
        self.name_label.setFont(theme.font(tokens.TYPE['child' if programme else 'option'], 500 if programme else 600))
        title_line.addWidget(self.dot)
        title_line.addWidget(self.name_label)
        self.local_badge = None
        if not programme and (self.is_local or feature_flags.audio_mixer_enabled()):
            self.local_badge = QFrame()
            self.local_badge.setProperty('grouped', 'scope')
            badge_layout = QHBoxLayout(self.local_badge)
            badge_layout.setContentsMargins(6, 2, 6, 2)
            self.local_badge_text = widgets.label(tr(THIS_COMPUTER), 'grouped-scope')
            self.local_badge_text.setFont(theme.font(tokens.TYPE['small']))
            widgets.centre_badge_text(self.local_badge_text)
            badge_layout.addWidget(self.local_badge_text)
            title_line.addWidget(self.local_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addStretch(1)
        reading.addLayout(title_line)
        self.status_label = widgets.label('', 'grouped-fine' if programme else 'grouped-description', wrap=True)
        reading.addWidget(self.status_label)

        self._route = QHBoxLayout()
        self._route.setSpacing(8)
        self.play_on_caption = widgets.label(tr(PLAY_ON_LABEL), 'grouped-fine', wrap=True)
        self.play_on_caption.one_line_hint = True
        self._route_width = 220 if programme else 236
        self.play_on_combo = _route_choice(self._route_width)
        self.play_on_caption.setBuddy(self.play_on_combo)
        self._route.addWidget(self.play_on_caption)
        self._route.addWidget(self.play_on_combo)
        self.header.addLayout(self._route)

    def _reflow(self):
        margins = self.body.contentsMargins()
        room = self.width() - margins.left() - margins.right()
        menu_room = max(60, room - self.play_on_caption.sizeHint().width() - self._route.spacing())
        self.play_on_combo.setMinimumWidth(min(menu_room, theme.widen_with_text(self._route_width)))
        self.play_on_combo.setMaximumWidth(min(menu_room, theme.widen_with_text(300)))
        badge = self.local_badge.sizeHint().width() if self.local_badge is not None else 0
        stacked = self.width() < 540 or room < self._route.sizeHint().width() + badge + 140
        self.header.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        self.header.setSpacing(8 if stacked else 12)
        self._route.setAlignment(Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignVCenter)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    def _build_mix(self, on_volume, on_mute, *, programme=False):
        self.mix = _MixStrip(on_volume, on_mute, programme=programme)
        self.body.addWidget(self.mix)
        self.meter, self.slider = self.mix.meter, self.mix.slider
        self.volume_label, self.mute_button = self.mix.volume_label, self.mix.mute_button

    def _reflect_route(self, model, enabled, *, quiet):
        self.name_label.setText(model.name)
        self.status_label.setText(model.status)
        _reflect_combo(self.play_on_combo, model.play_on_choices, model.play_on, enabled)
        self.play_on_combo.setAccessibleName(tr('{name}, play on').format(name=model.name))
        self.mix.reflect(model, enabled, name=model.name, title=model.mute_title,
                         mute_name=model.mute_accessibility, volume_name=model.volume_accessibility, quiet=quiet)
        self.slider.setAccessibleDescription(model.status)


class _ProgrammeMixerRow(_RouteRow):
    """One programme (or Other apps) inside the expandable App mixer."""

    def __init__(self, app_id, is_other, *, on_route, on_volume, on_mute, on_local_mute, on_reset):
        super().__init__()
        self.app_id = app_id
        self.is_other = is_other
        self._current_name = ''
        self._on_route = on_route
        self._build_heading(programme=True)
        self.dest_combo = self.play_on_combo
        self.dest_combo.currentIndexChanged.connect(self._picked_dest)
        self._build_mix(lambda value: on_volume(app_id, self._current_name, value),
                        lambda muted: on_mute(app_id, self._current_name, muted), programme=True)

        self.tail = QWidget()
        self.tail.setProperty('vernier', 'plain')
        line = QHBoxLayout(self.tail)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        self.local_mute_button = _mix_button(lambda muted: on_local_mute(app_id, self._current_name, muted))
        line.addWidget(self.local_mute_button)
        line.addStretch(1)
        self.reset_button = widgets.ActionButton(tr(RESET_OVERRIDE))
        self.reset_button.clicked.connect(lambda _checked=False: on_reset(app_id))
        line.addWidget(self.reset_button)
        self.body.addWidget(self.tail)

    def _picked_dest(self, _index):
        data = self.dest_combo.currentData()
        if data is not None:
            self._on_route(self.app_id, self._current_name, data)

    def update_model(self, model, *, enabled):
        self._current_name = model.name
        self._reflect_route(model, enabled, quiet=model.waiting)
        name_role = 'grouped-child-muted' if model.waiting else 'grouped-child'
        if self.name_label.property('vernier') != name_role:
            self.name_label.setProperty('vernier', name_role)
            theme.repolish(self.name_label)
        status_role = 'audio-status-warn' if model.waiting else 'grouped-fine'
        if self.status_label.property('vernier') != status_role:
            self.status_label.setProperty('vernier', status_role)
            theme.repolish(self.status_label)
        active = model.level > 0.02 and not (model.muted or model.waiting)
        self.dot.set_tone('signal' if active else 'off')
        _reflect_local_mute(self.local_mute_button, model.name, model.local_muted, model.can_mute_local, enabled)
        self.reset_button.setEnabled(enabled and model.overridden)
        self.reset_button.setVisible(model.overridden)
        self.reset_button.setAccessibleName(f'{tr(RESET_OVERRIDE)} · {model.name}')
        self.tail.setVisible(model.can_mute_local or model.overridden)


class _ComputerSwitchRow(_RouteRow):
    """A send row for this computer or a listening row for a paired computer."""

    def __init__(self, row_id, *, is_local, on_play_on, on_volume, on_mute, on_action,
                 on_toggle_mixer=None, on_local_mute=None, on_local_volume=None, on_solo=None):
        super().__init__()
        self.row_id = row_id
        self.is_local = is_local
        self._action_state = ('', '', '')
        self._on_play_on = on_play_on
        self._on_action = on_action
        self.setProperty('grouped', 'audio-row')
        self._build_heading()
        self.play_on_combo.currentIndexChanged.connect(self._picked_play_on)
        # PySide drops the optional clicked(bool) argument for a functools.partial.
        self._build_mix(lambda value: on_volume(row_id, value), lambda muted: on_mute(row_id, muted))

        self.mixer_button = self.local_mute_button = self.solo_button = self.here_slider = None
        if is_local and on_toggle_mixer is not None:
            self._extras = QBoxLayout(QBoxLayout.Direction.LeftToRight)
            self._extras.setSpacing(8)
            quiet = QHBoxLayout()
            quiet.setSpacing(10)
            self.local_mute_button = _mix_button(on_local_mute)
            self.shared_label = widgets.label(tr(SHARED_APPS_ONLY), 'grouped-fine', wrap=True)
            self.local_mute_button.setAccessibleDescription(self.shared_label.text())
            quiet.addWidget(self.local_mute_button)
            quiet.addWidget(self.shared_label, 1)
            self._extras.addLayout(quiet, 1)
            self.mixer_button = widgets.ActionButton(tr(APP_MIXER_TITLE))
            self.mixer_button.clicked.connect(lambda _checked=False: on_toggle_mixer())
            self._extras.addWidget(self.mixer_button, 0, Qt.AlignmentFlag.AlignRight)
            self.body.addLayout(self._extras)
            if feature_flags.audio_local_level_enabled():
                self._build_level_here(on_local_volume)
        elif on_solo is not None:
            self.solo_button = _mix_button(lambda checked: on_solo(row_id if checked else ''))
            self.body.addWidget(self.solo_button, 0, Qt.AlignmentFlag.AlignRight)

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

        self.mixer_well = None
        if self.mixer_button is not None:
            self.mixer_well = ChildWell()
            self.mixer_well.body.setContentsMargins(0, 4, 0, 4)
            self.mixer_well.hide()
            self.body.addWidget(self.mixer_well)

    def _build_level_here(self, on_local_volume):
        self.here_row = QWidget()
        self.here_row.setProperty('vernier', 'plain')
        line = QHBoxLayout(self.here_row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        self.here_slider = _VolumeSlider(on_local_volume)
        self.here_slider.setAccessibleDescription(tr(SHARED_APPS_ONLY))
        title = widgets.label(tr(VOLUME_HERE), 'grouped-fine')
        title.setBuddy(self.here_slider)
        self.here_label = _percentage()
        line.addWidget(title)
        line.addWidget(self.here_slider, 1)
        line.addWidget(self.here_label)
        self.body.addWidget(self.here_row)
        self.here_note = widgets.label('', 'audio-status-warn', wrap=True)
        self.body.addWidget(self.here_note)

    def _reflow(self):
        super()._reflow()
        if self.mixer_button is not None:
            needed = (self.local_mute_button.sizeHint().width() + self.shared_label.sizeHint().width()
                      + self.mixer_button.sizeHint().width() + 54)
            stacked = not self.local_mute_button.isHidden() and self.width() < max(400, needed)
            self._extras.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
            self._extras.setAlignment(self.mixer_button, Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
            self._extras.invalidate()

    def _picked_play_on(self, _index):
        data = self.play_on_combo.currentData()
        if data is not None:
            self._on_play_on(self.row_id, data)

    def _clicked_action(self, _checked=False):
        action, reason, owner = self._action_state
        if action:
            self._on_action(self.row_id, action, reason, owner)

    def update_model(self, model, *, enabled, mixer_open=False, overridden_count=0, only=''):
        self._reflect_route(model, enabled, quiet=model.silenced)
        if self.local_badge is not None:
            self.local_badge_text.setText(model.scope or tr(THIS_COMPUTER))
            self.local_badge.setVisible(bool(model.scope) or model.name != tr(THIS_COMPUTER))
        status_role = 'audio-status-warn' if model.action else 'grouped-description'
        if self.status_label.property('vernier') != status_role:
            self.status_label.setProperty('vernier', status_role)
            theme.repolish(self.status_label)
        live = model.live and not (model.muted or model.silenced)
        self.dot.set_tone('signal' if live else 'amber' if model.action else 'off')
        self._action_state = (model.action, model.action_reason, model.action_owner)
        if model.action and model.action_label:
            self.action_button.setText(model.action_label)
            self.action_button.setEnabled(enabled)
            self.action_button.setAccessibleName(model.action_label)
            self.action_host.show()
        else:
            self.action_host.hide()
        if self.solo_button is not None:
            self.solo_button.setText(model.solo_label)
            _reflect_checked(self.solo_button, only == model.id)
            self.solo_button.setAccessibleName(f'{model.solo_label} · {model.name}')
            self.solo_button.setVisible(bool(model.solo_label))
            self.solo_button.setEnabled(enabled and bool(model.solo_label))
        if self.mixer_button is not None:
            _reflect_local_mute(self.local_mute_button, model.name, model.muted_here, model.can_mute_here, enabled)
            self.shared_label.setVisible(model.can_mute_here)
            if self.here_slider is not None:
                _set_quiet(self.here_slider, model.muted_here)
                _reflect_slider(self.here_slider, model.volume_here, enabled and model.can_set_level_here)
                self.here_slider.setAccessibleName(model.volume_here_accessibility)
                _reflect_percentage(self.here_label, model.volume_here, quiet=model.muted_here)
                self.here_row.setVisible(model.can_set_level_here)
                self.here_note.setText(model.here_note)
                self.here_note.setVisible(bool(model.here_note))
            arrow = '▾' if mixer_open else '▸'
            if overridden_count:
                label = tr('App mixer ({count}) {arrow}').format(count=overridden_count, arrow=arrow)
            else:
                label = tr('App mixer {arrow}').format(arrow=arrow)
            self.mixer_button.setText(label)
            self.mixer_button.setEnabled(enabled)
            self.mixer_button.setAccessibleName(tr(APP_MIXER_TITLE))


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


class _DeviceRow(QFrame):
    """Below the compact breakpoint, give a device or app name the full width."""

    def __init__(self, title, control, *, preference=False):
        super().__init__()
        self.setProperty('grouped', 'audio-row')
        self.setProperty('balanced_value_well', True)
        self._can_stack = feature_flags.audio_mixer_enabled()
        if self._can_stack:
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        self.control = control
        self.body = QVBoxLayout(self)
        inset = 10 if preference else 11
        self.body.setContentsMargins(16, inset, 16, inset)
        self.body.setSpacing(4)
        self.line = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.line.setSpacing(8)
        self.label = widgets.label(title, 'grouped-option', wrap=True)
        if not preference:
            self.label.setFont(theme.font(tokens.TYPE['option'], 600))
        self.label.setBuddy(control)
        self.line.addWidget(self.label, 1)
        self.line.addWidget(control)
        self.body.addLayout(self.line)

    def _reflow(self):
        if self._can_stack:
            stacked = self.width() < 540
            self.line.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
            self.control.setFixedWidth(max(1, self.width() - 32) if stacked else 236)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()


class AudioPage(QWidget):
    def __init__(self, settings, save, platform, *, service=None, open_computers=None, open_url=None):
        super().__init__()
        self.setProperty('balanced_value_well', True)
        self._settings, self._save, self._platform = settings, save, platform
        self._service = service
        self._open_computers = open_computers or (lambda: None)
        self.leave_paired_playback = None
        self.review_paired_playback = None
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
        self.master_slider = self.master_mute_button = self.limit_slider = None
        if feature_flags.audio_mixer_enabled():
            self._add_limit()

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
                on_local_mute=lambda muted: self.set_local_mix(mute_shared_here=muted),
                on_local_volume=lambda value: self.set_local_mix(shared_here_volume=value),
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
        self.output_row = self.output_panel.add(_DeviceRow(tr('Choose a device'), self.output))
        self.output_row.description = widgets.label('', 'grouped-description', wrap=True)
        self.output_row.description.hide()
        self.output_row.body.addWidget(self.output_row.description)
        if feature_flags.audio_mixer_enabled():
            self._add_master()
        layout.addWidget(self.output_panel)

        # Section 3: Share microphone (isolated; virtual mic note shown only when needed)
        mic_combo = self._make_choice('mic_input', N_('Microphone'))
        self.mic_panel.add(_DeviceRow(tr('Microphone'), mic_combo))
        layout.addWidget(self.mic_panel)

        # Section 4: More disclosure (Crossing options & media keys link)
        app_combo = self._make_choice('capture_app', N_('App to share'))
        self.preferences.add(_DeviceRow(tr('App to share'), app_combo, preference=True))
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
        self._meter_timer = QTimer(self, interval=METER_INTERVAL_MS)
        self._meter_timer.timeout.connect(self._tick_meters)
        self._settings_loaded = False
        self.setEnabled(False)
        self.refresh()

    def _add_limit(self):
        controls = QWidget()
        controls.setProperty('vernier', 'plain')
        line = QHBoxLayout(controls)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        self.limit_slider = _VolumeSlider(lambda value: self.set_output_mix(limit=value))
        self.limit_slider.setMinimumWidth(140)
        self.limit_slider.setAccessibleName(tr('Volume limit'))
        self.limit_label = _percentage()
        line.addWidget(self.limit_slider, 1)
        line.addWidget(self.limit_label)
        row = self.preferences.add(OptionRow(tr('Volume limit'), controls, padding=10))
        row.title.setWordWrap(True)
        row.title.setBuddy(self.limit_slider)

    def _add_master(self):
        row = self.output_panel.add(QFrame())
        row.setProperty('balanced_value_well', True)
        body = QVBoxLayout(row)
        body.setContentsMargins(16, 13, 16, 13)
        body.setSpacing(10)
        heading = QHBoxLayout()
        heading.setSpacing(10)
        title = widgets.label(tr('Incoming sound'), 'grouped-option', wrap=True)
        title.setFont(theme.font(tokens.TYPE['option'], 600))
        self.master_note = widgets.label('', 'grouped-fine', wrap=True)
        self.master_note.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        heading.addWidget(title)
        heading.addWidget(self.master_note, 1)
        body.addLayout(heading)
        self._master = _MixStrip(lambda value: self.set_output_mix(volume=value),
                                 lambda muted: self.set_output_mix(muted=muted))
        body.addWidget(self._master)
        self.master_slider = self._master.slider
        title.setBuddy(self.master_slider)
        self.master_mute_button = self._master.mute_button
        self.master_meter = self._master.meter
        self.master_label = self._master.volume_label
        self.hear_all_button = widgets.ActionButton(tr('Hear all'))
        self.hear_all_button.clicked.connect(lambda _checked=False: self.set_output_mix(only=''))
        body.addWidget(self.hear_all_button, 0, Qt.AlignmentFlag.AlignRight)

    def _reflect_master(self, mix, enabled):
        name = tr('Incoming sound')
        title = tr('Unmute all') if mix.muted else tr('Mute all')
        self._master.reflect(mix, enabled, name=name, title=title, mute_name=f'{title} · {name}',
                             volume_name=tr('Volume for {name}').format(name=name), maximum=mix.limit)
        self.master_note.setText(mix.note)
        self.master_note.setVisible(bool(mix.note))
        self.master_slider.setAccessibleDescription(mix.note)
        self.hear_all_button.setVisible(mix.missing_solo)
        self.hear_all_button.setEnabled(enabled and mix.missing_solo)
        self.hear_all_button.setAccessibleDescription(mix.note)
        _reflect_slider(self.limit_slider, mix.configured_limit, enabled)
        self.limit_label.setText(f'{mix.configured_limit}%')
        self.limit_slider.setAccessibleDescription(mix.note)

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

    def _add_preference(self, title, control):
        row = OptionRow(title, control, padding=10)
        row.setProperty('grouped', 'audio-row')
        row.title.setWordWrap(True)
        row.title.setBuddy(control)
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

    def focus_choice(self, field):
        if field == 'output':
            self.focus_output()
        else:
            self._choices[field].setFocus()
            widgets.reveal(self._choices[field])

    def show_audio_prompt(self, owner, *, inline, visibility=None):
        try:
            settings = self._settings()
        except (ConfigError, OSError):
            return False
        _raw, _peer, _sound, _mic, offer, incoming = audio_page_model(settings, self._service)
        if incoming and inline:
            peer, request, _message = incoming
            if callable(getattr(getattr(self._service, 'approvals', None), 'mark_prompt_shown', None)):
                self._service.approvals.mark_prompt_shown(peer, request)
            LOGGER.info('Audio approval prompt shown: peer=%s request=%s surface=inline platform=%s',
                        peer, request, self._platform)
        if inline or not (offer or incoming):
            if self._heard_notice is not None:
                self._heard_notice.hide()
            return bool(incoming and inline)
        if incoming and callable(visibility):
            can_show, reason = visibility()
            if not can_show:
                peer, request, _message = incoming
                if callable(getattr(getattr(self._service, 'approvals', None), 'defer_incoming', None)):
                    self._service.approvals.defer_incoming(
                        peer, request, reason=reason, expire_now=(reason == 'no_window_server'))
                LOGGER.info('Audio approval prompt failed to show: peer=%s request=%s reason=%s platform=%s',
                            peer, request, reason, self._platform)
                if self._heard_notice is not None:
                    self._heard_notice.hide()
                return False
        if self._heard_notice is None:
            self._heard_notice = HearPrompt(owner)
        if incoming:
            peer, request, message = incoming
            open_audio = partial(activate_audio_approval, self._service, peer, request,
                                 lambda: owner._open_audio_page(peer=peer))
            approvals = getattr(self._service, 'approvals', None)
            deadline = (approvals.mark_prompt_shown(peer, request)
                        if callable(getattr(approvals, 'mark_prompt_shown', None))
                        else approvals.snapshot(peer).expires_at)
            try:
                shown = self._heard_notice.present(
                    message, (tr('Allow'), tr('Decline')),
                    partial(self._service.respond_to_audio_approval, peer, request),
                    open_audio=open_audio, deadline=deadline)
            except Exception:
                shown = False
                LOGGER.info('Audio approval prompt failed to show: peer=%s request=%s reason=exception platform=%s',
                            peer, request, self._platform, exc_info=True)
            if shown is False:
                if callable(getattr(approvals, 'defer_incoming', None)):
                    approvals.defer_incoming(peer, request, reason='prompt_failed', expire_now=True)
                LOGGER.info('Audio approval prompt failed to show: peer=%s request=%s reason=prompt_failed platform=%s',
                            peer, request, self._platform)
                return False
            LOGGER.info('Audio approval prompt shown: peer=%s request=%s surface=panel platform=%s',
                        peer, request, self._platform)
            return True
        elif offer:
            ticket, message = offer
            self._heard_notice.present(message, (tr('Turn on'), tr('Not now')),
                                       partial(self._service.respond_to_hear_prompt, ticket),
                                       deadline=self._service.hear_prompt_deadline(ticket))
            return True
        return False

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
        self._meter_timer.stop()
        self._refresh_timer.stop()
        super().hideEvent(event)

    def _tick_meters(self):
        if not self.isVisible() or self.window().isMinimized() or not refresh_meters(
                self._service, self.local_row.meter, self.master_meter,
                self._peer_rows, self._programme_rows if self._mixer_open else {}):
            self._meter_timer.stop()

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
                dict(prefs, **changes), device, current_limit=self.master_slider.maximum()))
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
                on_solo=(lambda peer_id: self.set_output_mix(only=peer_id)) if feature_flags.audio_mixer_enabled() else None,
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
                on_local_mute=lambda app_id, name, value: self.set_app_route(app_id, name=name, local_muted=value),
                on_reset=self.reset_app_route,
            )
            well.add(row)
            self._programme_rows[item.id] = row

    def _refresh_switch(self, model, enabled):
        if self.master_slider is not None:
            self._reflect_master(model.mix, enabled)
            if self.isVisible() and not self.window().isMinimized() and meters_active(model, self._service):
                if not self._meter_timer.isActive():
                    self._meter_timer.start()
            else:
                self._meter_timer.stop()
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
                row.update_model(peer_model, enabled=enabled and peer_model.available, only=model.mix.only)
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
