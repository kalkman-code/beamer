"""The same audio controls, consent copy and status on every desktop."""

from dataclasses import dataclass
from functools import partial
from math import ceil
from time import monotonic

from core.audio_apps import capture_choices
from core.audio_product import desktop_preferences
from core.audio_status_copy import BLOCKER_COPY, LIVE_COPY, REMOTE_CAUSE
from core.i18n import N_, tr
from core.tray_menu import desktop_labels

UPDATE_PAGE = 'https://kalkmancode.co.uk/beamer'

HEAR = N_('Hear the computer you control')
MIC = N_('Use my microphone there')
PENDING_AUDIO_CAPTION = N_('Audio · Waiting for your answer')
MUTE_SPEAKERS = N_("Mute this computer's speakers while I'm controlling the other one")


LEGACY_CAUSE = {
    'routing_off': N_('Audio routing is off.'),
    'source_denied': N_('The receiving computer has not allowed this audio source.'),
    'muted': N_('Incoming audio is muted.'),
    'paused': N_('Audio is paused on the receiving computer.'),
    'output_not_selected': N_('The receiving computer has no output selected.'),
    'output_unavailable': N_('The saved output is unavailable.'),
    'platform_unavailable': N_('The receiving computer cannot play this audio.'),
    'permission_denied': N_('The receiving computer needs playback permission.'),
    'busy': N_('The receiving computer is already sending audio.'),
}


@dataclass(frozen=True)

class Status:
    message: str
    action: str = ''
    label: str = ''
    owner: str = ''
    reason: str = ''
    detail: str = ''


def sound_location(settings, peer):
    names = desktop_labels(settings)
    rule = tr('Sound plays where your keyboard and mouse are.')
    name = names.get(peer) or next(iter(names.values()), '')
    if name:
        return tr('Sound plays where your keyboard and mouse are. Controlling {name} from here? You hear {name} here.').format(name=name)
    return rule


def hear_question(name):
    return tr('Hear {name} here?').format(name=name)


def approval_message(name):
    return tr('{name} wants to share sound with this computer. Allow or decline in Beamer.').format(name=name)


def chooser_items(state, raw, platform):
    choices = {'capture_app': capture_choices(state.get('sources', ()), platform)}
    for field, key in (('output', 'outputs'), ('mic_input', 'mic_inputs')):
        choices[field] = [('', tr('System default'))]
        choices[field].extend(
            (device['id'], device['name']) for device in state.get(key, ())
            if device.get('available') is True and not device.get('virtual')
            and device.get('id') and device.get('name')
        )
    for key, items in choices.items():
        if raw[key] not in dict(items):
            items.append((raw[key], tr('Saved choice (unavailable)')))
    return choices


def set_hearing(settings, save, enabled):
    raw = desktop_preferences(settings.get('audio_follow'))
    return save(dict(raw, hear_controlled=enabled)) is not False


def audio_page_model(settings, service):
    raw = desktop_preferences(settings.get('audio_follow'))
    names = desktop_labels(settings)
    if service is None:
        model = {}
        prompt = incoming = None
    else:
        model = service.automatic_status()
        offer = service.hear_prompt()
        prompt = (offer, hear_question(names[offer[0]])) if offer and offer[0] in names else None
        incoming = incoming_approval(settings, service, names=names)
    peer = model.get('peer', '')
    name = names.get(peer, tr('the other computer'))
    if prompt:
        sound = Status(prompt[1])
    elif incoming:
        sound = Status(incoming[2])
    else:
        sound = _status('sound', model, raw, name, names, service)
    mic = _status('mic', model, raw, name, names, service)
    return raw, peer, sound, mic, prompt, incoming


def incoming_approval(settings, service, *, names=None, peer=None):
    if service is None:
        return None
    if names is None:
        names = desktop_labels(settings)
    return next(((candidate, state.request, approval_message(name))
                 for candidate, name in names.items()
                 if (peer is None or candidate == peer)
                 and (state := service.approvals.snapshot(candidate)).state == 'incoming'), None)


def approval_row(settings, service, preferred_peer=None):
    """Select the clicked request, then a pending request, then an expired one."""
    if service is None:
        return None
    entries = [(peer, name, service.approvals.snapshot(peer))
               for peer, name in desktop_labels(settings).items()]
    ordered = sorted(entries, key=lambda entry: entry[0] != preferred_peer)
    for phase in ('incoming', 'expired'):
        for peer, name, state in ordered:
            if state.state == phase:
                return peer, name, state
    return None


def approval_countdown(expires_at, *, now=None):
    now = monotonic() if now is None else now
    seconds = max(0, ceil(expires_at - now))
    return tr('Expires in {minutes}:{seconds}').format(minutes=seconds // 60, seconds=f'{seconds % 60:02d}')


def approval_row_content(entry, service):
    peer, name, state = entry
    if state.state == 'expired':
        return (tr('Request expired. Ask again'), name, '',
                [(tr('Ask again'), partial(service.retry_expired_audio_approval, peer, state.request))])
    return (tr('Waiting for your answer'),
            tr('{name} wants to share sound with this computer.').format(name=name),
            approval_countdown(state.expires_at) if state.expires_at is not None else '',
            [(tr(label), partial(service.respond_to_audio_approval, peer, state.request, allow=allow))
             for label, allow in ((N_('Allow'), True), (N_('Decline'), False))])


def activate_audio_approval(service, peer, request, open_audio, *, allow=None):
    """A delayed click can open only the request it originally described."""
    state = service.approvals.snapshot(peer)
    if state.state != 'incoming' or state.request != request:
        return False
    open_audio()
    return allow is None or service.respond_to_audio_approval(peer, request, allow=allow)


def _status(key,
 model, raw, name, names, service):
    role, state = model.get('role'), model.get('state')
    task = model.get('rows', {}).get(key)
    if task is not None:
        # A visit can still report its previous route while the local switch is settling.
        if role == 'controller':
            if key == 'mic' and not raw['mic_enabled']:
                return Status(tr('Your microphone stays here'))
            if key == 'sound' and not raw['hear_controlled']:
                return Status(tr('Sound from other computers is off'))
        return _route_status(key, role, name, task, model, raw, service)
    refusal = model.get('legacy_refusal', ())
    if refusal and refusal[0] == key:
        _row, reason, owner = refusal
        cause = tr(LEGACY_CAUSE.get(reason, N_('The audio device could not be opened.')))
        return Status(tr('Older audio route with {name} was refused. {reason}').format(
            name=name, reason=cause), 'update', tr('Check for updates'), owner, reason)
    if key == 'mic':
        return Status(tr('Your mic is ready when you take control') if raw['mic_enabled']
                      else tr('Your microphone stays here'))
    if service is None or state in ('unsupported', 'unavailable'):
        return Status(model.get('reason') or tr('Automatic audio is unavailable.'))
    if not raw['hear_controlled']:
        return Status(tr('Sound from other computers is off'))
    if not names:
        return Status(tr('Pair a computer to hear its sound'), 'computers', tr('Open Computers'))
    if state == 'manual_only':
        return Status(tr('Update Beamer on {name} for automatic audio').format(name=name))
    if state == 'waiting':
        return Status(tr('Waiting for {name} to allow audio').format(name=name), 'cancel', tr('Cancel request'))
    if state == 'confirming':
        return Status(tr('Confirming audio approval…'))
    if role == 'controller' and state in ('dismissed', 'revoked', 'declined', 'approved'):
        message = tr('Audio approval is needed.') if state != 'declined' else tr('{name} declined audio').format(name=name)
        return Status(message, 'ask', tr('Ask to hear {name}').format(name=name))
    if state == 'ready':
        return Status(tr('Connecting audio with {name}…').format(name=name))
    return Status(tr('Take control of a paired computer to hear its sound'))


def _route_status(key, role, name, task, model, raw, service):
    state, reason, owner = task['state'], task['reason'], task['owner']
    if state == 'live':
        detail = model['virtual_mic_name'] if key == 'mic' and role == 'controlled' else ''
        return Status(tr(LIVE_COPY[role][key]).format(name=name),
                      detail=tr('Microphone in call apps: {name}').format(name=detail) if detail else '')
    if state == 'starting':
        return Status(tr('Connecting sound…') if key == 'sound' else tr('Connecting microphone…'))
    if state == 'muted':
        if key == 'mic':
            message = (tr('Your microphone stays here') if role == 'controller'
                       else tr('{name} is keeping their microphone off').format(name=name))
        else:
            message = (tr('Sound from other computers is off') if role == 'controller'
                       else tr('{name} has turned off incoming sound').format(name=name))
        return Status(message)
    if state == 'paused':
        return Status(tr('Audio is paused'), 'resume' if owner == 'local' else 'fix',
                      tr('Resume audio') if owner == 'local' else tr('Show fix on {name}').format(name=name),
                      owner, reason)
    if owner == 'local' and ((reason == 'output_missing' and raw['output'])
                             or (reason == 'mic_missing' and raw['mic_input'])):
        message = tr(BLOCKER_COPY[reason])
        return Status(message, 'choose', tr('Choose a device'), owner, reason)
    fix = service.local_automatic_fix(key) if owner == 'local' else None
    message = fix['message'] if fix else tr(BLOCKER_COPY.get(reason, N_('Beamer couldn’t start audio.')))
    if owner == 'remote':
        cause = tr(REMOTE_CAUSE[reason]) if reason in REMOTE_CAUSE else message
        message = (tr('{name} needs a virtual microphone.').format(name=name)
                   if reason == 'virtual_mic_missing' else
                   tr('{name} needs attention. {reason}').format(name=name, reason=cause))
    label = (tr('Show fix on {name}').format(name=name) if owner == 'remote' else
             fix['label'] if fix else tr('Try again'))
    return Status(message, 'fix', label, owner, reason)
