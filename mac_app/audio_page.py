"""Audio controls and optional device preferences for AppKit."""

import AppKit
import objc

from automatic_audio import AutomaticAudio, switch
from core.audio_page_model import MUTE_SPEAKERS, chooser_items, set_hearing
from core.audio_product import desktop_preferences
from core.i18n import N_, tr
from grouped_settings import DisclosureRow, OptionRow, SectionPanel
from settings_store import SettingsError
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
        self._targets, self._choices, self._items = [], {}, {}
        self.error = ''
        self.view = widgets.stack(spacing=tokens.GROUPED['section_gap'])
        self.automatic = AutomaticAudio(self, service, open_computers or (lambda: None), open_url)
        self.feedback = self.automatic.feedback.description
        widgets.add(self.view, self.automatic.view)
        yield

        self.preferences = SectionPanel('')
        self.preferences.heading.setHidden_(True)
        for field, title in (('output', N_('Output device')), ('mic_input', N_('Microphone')),
                             ('capture_app', N_('App to share'))):
            popup = widgets.choice_state()
            popup.setAccessibilityLabel_(tr(title))
            popup.setTranslatesAutoresizingMaskIntoConstraints_(False)
            target = _AudioPopupTarget.alloc().initWithCallback_(lambda index, field=field: self._choose(field, index))
            popup.setTarget_(target)
            popup.setAction_("fire:")
            self._targets.append(target)
            self._choices[field] = popup
            self.preferences.add(OptionRow(tr(title), widgets.compact_popup(popup), fill_control=True))
        self.output = self._choices['output']
        self.mute_local_speaker = switch(self.preferences, MUTE_SPEAKERS,
                                         lambda enabled: self._change(mute_local_speaker=enabled))
        self._more_panel = SectionPanel('')
        self._more_panel.heading.setHidden_(True)
        self.more = self._more_panel.add(DisclosureRow(tr('More'), self.preferences.view))
        widgets.add(self.view, self._more_panel.view)
        yield
        self.refresh()

    def add_media_link(self, link):
        self.preferences.add(OptionRow(content=link))
        self.preferences.refresh()

    def open_more(self):
        self.more.set_open(True)
        self.refresh()
        self.more.view.scrollRectToVisible_(self.more.view.bounds())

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
        except (SettingsError, OSError) as exc:
            self.automatic.feedback.render(str(exc))
            return
        self.automatic.refresh(settings)
        raw = desktop_preferences(settings.get('audio_follow'))
        state = self._service.snapshot(discover=self.more.is_open) if self._service is not None else {}
        for field, choices in chooser_items(state, raw, 'macos').items():
            popup = self._choices[field]
            if self._items.get(field) != choices:
                popup.removeAllItems()
                for _value, label in choices:
                    popup.addItemWithTitle_(label)
                self._items[field] = choices
            popup.selectItemAtIndex_(next(index for index, item in enumerate(choices) if item[0] == raw[field]))
            popup.setEnabled_(self._service is not None)
        self.mute_local_speaker.value = raw['mute_local_speaker']
        self.mute_local_speaker.set_enabled(self._service is not None)
