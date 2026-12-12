"""Audio controls and the optional device preferences on Windows and Linux."""

from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from app_config import ConfigError
from automatic_audio import AudioChoice, AutomaticAudio, HearPrompt, reflect_switch
from core.audio_page_model import MUTE_SPEAKERS, activate_audio_approval, audio_page_model, chooser_items, incoming_approval, set_hearing
from core.audio_product import desktop_preferences
from core.i18n import N_, tr
from grouped_settings import DisclosureRow, OptionRow, SectionPanel
import theme
import tokens
import widgets


class AudioPage(QWidget):
    def __init__(self, settings, save, platform, *, service=None, open_computers=None, open_url=None):
        super().__init__()
        self._settings, self._save, self._platform = settings, save, platform
        self._service = service
        self.error = ''
        self._heard_notice = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.automatic = AutomaticAudio(self, service, open_computers or (lambda: None), open_url)
        layout.addWidget(self.automatic)
        self.feedback = self.automatic.feedback.description

        self.preferences = SectionPanel('')
        self.preferences.title.hide()
        self.preferences.layout().setSpacing(0)
        self.preferences.body.setSpacing(0)
        self._choices = {}
        for field, title in (('output', N_('Output device')), ('mic_input', N_('Microphone')),
                             ('capture_app', N_('App to share'))):
            control = AudioChoice()
            control.setAccessibleName(tr(title))
            control.setFixedWidth(148)
            control.setProperty('setting_caption', True)
            control.currentIndexChanged.connect(lambda _, field=field, control=control:
                                                self._change(**{field: control.currentData()}))
            self._choices[field] = control
            self._add_preference(tr(title), control)
        self.output = self._choices['output']
        self.mute_local_speaker = widgets.Switch('')
        self.mute_local_speaker.setFixedWidth(44)
        self.mute_local_speaker.setAccessibleName(tr(MUTE_SPEAKERS))
        self.mute_local_speaker.toggled.connect(lambda enabled: self._change(mute_local_speaker=enabled))
        self._add_preference(tr(MUTE_SPEAKERS), self.mute_local_speaker)
        self.more = DisclosureRow(tr('More'), self.preferences, nested=True)
        self.more.button.toggled.connect(lambda _: self.refresh())
        layout.addWidget(self.more)
        self._refresh_timer = QTimer(self, interval=500)
        self._refresh_timer.timeout.connect(self.refresh)
        self._settings_loaded = False
        self.setEnabled(False)
        self.refresh()

    def _add_preference(self, title, control):
        row = QFrame()
        row.setProperty('grouped', 'audio-row')
        line = QHBoxLayout(row)
        line.setContentsMargins(16, 10, 16, 10)
        line.setSpacing(8)
        label = widgets.label(title, 'grouped-option', wrap=True)
        label.setBuddy(control)
        line.addWidget(label, 1)
        line.addWidget(control)
        self.preferences.add(row)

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

    @staticmethod
    def _reflect_combo(combo, choices, selected, enabled):
        old = combo.blockSignals(True)
        if [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())] != choices:
            combo.clear()
            for value, label in choices:
                combo.addItem(label, value)
        combo.setCurrentIndex(combo.findData(selected))
        combo.setEnabled(enabled)
        combo.blockSignals(old)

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

    def set_hearing(self, enabled):
        return self._persist(lambda: set_hearing(self._settings(), self._save, enabled))

    def _change(self, **changes):
        if 'hear_controlled' in changes:
            return self.set_hearing(changes.pop('hear_controlled'))
        return self._persist(lambda: self._save(desktop_preferences(dict(
            desktop_preferences(self._settings().get('audio_follow')), **changes))))

    def _resume(self):
        if self._service is not None:
            self._service.resume()
        self.refresh()

    def refresh(self):
        try:
            settings = self._settings()
        except (ConfigError, OSError) as exc:
            self.automatic.feedback.set_status(str(exc))
            return
        if not self._settings_loaded:
            self._settings_loaded = True
            self.setEnabled(True)
        self.automatic.refresh(settings)
        raw = desktop_preferences(settings.get('audio_follow'))
        state = self._service.snapshot(discover=self.more.is_open) if self._service is not None else {}
        for field, choices in chooser_items(state, raw, self._platform).items():
            self._reflect_combo(self._choices[field], choices, raw[field], self._service is not None)
        reflect_switch(self.mute_local_speaker, raw['mute_local_speaker'], self._service is not None)
