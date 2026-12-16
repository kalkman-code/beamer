"""Audio first menu rows built from saved choices and the service's live route."""

from dataclasses import dataclass

from core.audio_page_model import HEAR, audio_page_model, set_hearing
from core.i18n import tr


@dataclass(frozen=True)
class AudioRow:
    title: str = ''
    action: str | None = None
    value: str | bool | None = None
    checked: bool | None = None
    enabled: bool = True
    children: tuple = ()


def audio_menu(settings, service, _online):
    raw, _peer, sound, mic, prompt, incoming = audio_page_model(settings, service)
    status = (prompt[1] if prompt else incoming[2] if incoming else
              sound.message if sound.needs_attention or not mic.needs_attention else mic.message)
    return status, (AudioRow(tr(HEAR), 'hear_controlled', not raw['hear_controlled'],
                             raw['hear_controlled'], service is not None),)


def apply_audio_action(settings, service, online, action, value, save):
    _, (row,) = audio_menu(settings, service, online)
    if action != row.action or type(value) is not bool or value != row.value or not row.enabled:
        return False
    return set_hearing(settings, save, value)
