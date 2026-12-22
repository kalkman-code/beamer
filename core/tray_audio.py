"""Audio first menu rows built from saved choices and the service's live route."""

from dataclasses import dataclass

from core import feature_flags
from core.audio_page_model import HEAR, audio_page_model, set_hearing
from core.audio_product import ROUTE_LOCAL, effective_peer_route, standalone_send_targets
from core.i18n import tr
from core.tray_menu import desktop_labels


@dataclass(frozen=True)
class AudioRow:
    title: str = ''
    action: str | None = None
    value: str | bool | None = None
    checked: bool | None = None
    enabled: bool = True
    children: tuple = ()


def _paused_switch_route(settings, raw, service):
    if not feature_flags.AUDIO_SWITCH_ENABLED or service is None:
        return False
    getter = getattr(service, 'switch_status', None)
    if not callable(getter):
        return False
    sw = getter()
    if not isinstance(sw, dict) or not sw.get('available') or not sw.get('paused'):
        return False
    names = desktop_labels(settings)
    if not names:
        return False
    if standalone_send_targets(raw, names):
        return True
    if raw.get('playback_muted'):
        return False
    peer_links = sw.get('peer_links') or {}
    for peer_id in names:
        route = effective_peer_route(raw, peer_id)
        if route['muted']:
            continue
        info = peer_links.get(peer_id) or {}
        if info.get('setup_receive') or route['play_on'] == ROUTE_LOCAL:
            return True
    return False


def _legacy_resume(service):
    if service is None:
        return False
    getter = getattr(service, 'tray_snapshot', None)
    if not callable(getter):
        return False
    raw = getattr(service, 'raw', None)
    if isinstance(raw, dict) and 'hear_controlled' in raw and feature_flags.AUDIO_SWITCH_ENABLED:
        return False
    snapshot = getter()
    return bool(isinstance(snapshot, dict) and snapshot.get('resume'))


def audio_menu(settings, service, _online):
    raw, _peer, sound, mic, prompt, incoming = audio_page_model(settings, service)
    switch_paused = _paused_switch_route(settings, raw, service)
    follow_paused = sound.action == 'resume' or mic.action == 'resume'
    can_resume = callable(getattr(service, 'resume', None)) and (
        switch_paused or follow_paused or _legacy_resume(service)
    )
    if prompt:
        status = prompt[1]
    elif incoming:
        status = incoming[2]
    elif sound.needs_attention:
        status = sound.message
    elif switch_paused:
        status = tr('Audio is paused')
    elif mic.needs_attention:
        status = mic.message
    elif can_resume:
        status = tr('Audio is paused')
    else:
        status = sound.message
    rows = [AudioRow(tr(HEAR), 'hear_controlled', not raw['hear_controlled'],
                     raw['hear_controlled'], service is not None)]
    if can_resume:
        rows.insert(0, AudioRow(tr('Resume audio'), 'resume'))
    return status, tuple(rows)


def apply_audio_action(settings, service, online, action, value, save):
    _, rows = audio_menu(settings, service, online)
    selected = next((row for row in rows if row.action == action), None)
    if selected is None or not selected.enabled:
        return False
    if action == 'resume':
        if value is not None or not callable(getattr(service, 'resume', None)):
            return False
        service.resume()
        return True
    if type(value) is not bool or value != selected.value:
        return False
    return set_hearing(settings, save, value)
