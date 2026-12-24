"""The same audio controls, consent copy and status on every desktop."""

from dataclasses import dataclass
from functools import partial

from core import display_identity, feature_flags, peerlist
from core.audio_apps import ALL_APPS, capture_choices
from core.audio_devices import current_device
from core.audio_product import (
    LOCAL_FULL,
    LOCAL_SILENT,
    OTHER_APPS,
    ROUTE_FOLLOW,
    ROUTE_INHERIT,
    ROUTE_LOCAL,
    ROUTE_PEER,
    desktop_preferences,
    effective_app_route,
    effective_other_apps_route,
    effective_peer_route,
    has_programme_routes,
    output_mix,
    section_titles,
    set_peer_route,
    shared_here_muted,
    shared_here_volume,
)
from core.audio_status_copy import BLOCKER_COPY, LIVE_COPY, SYSTEM_LIMIT_COPY, route_problem
from core.i18n import N_, approval_countdown, tr
from core.tray_menu import desktop_labels

UPDATE_PAGE = 'https://kalkmancode.co.uk/beamer'

HEAR = N_('Hear the computer you control')
MIC = N_('Use my microphone there')
PENDING_AUDIO_CAPTION = N_('Audio · Waiting for your answer')
MUTE_SPEAKERS = N_("Mute this computer's speakers while I'm controlling the other one")
AUDIO_SWITCH_TITLE = N_('Audio switch')
OUTPUT_DEVICE_TITLE = N_('Output device')
SHARE_MICROPHONE_TITLE = N_('Share microphone')
APP_MIXER_TITLE = N_('App mixer')
PLAY_ON_LABEL = N_('Play on')
THIS_COMPUTER = N_('This computer')
FOLLOW_INPUT_LABEL = N_('Follow keyboard and mouse')
OTHER_APPS_LABEL = N_('Other apps')
SAME_AS_COMPUTER = N_('Same as computer')
RESET_OVERRIDE = N_('Reset')
MUTE_LABEL = N_('Mute')
UNMUTE_LABEL = N_('Unmute')
VOLUME_LABEL = N_('Volume')
VOLUME_HERE = N_('Volume here')
SHARED_APPS_ONLY = N_('Shared apps only')
LOCAL_PROBLEM = {
    LOCAL_SILENT: N_('Shared apps are silent here because this output cannot play them at a lower volume. Set Volume here to 100% or choose another output.'),
    LOCAL_FULL: N_('Shared apps are still playing here at their normal volume because Beamer could not change it.'),
}
METER_INTERVAL_MS = 80


LEGACY_CAUSE = {
    'routing_off': N_('Sound is off on the receiving computer.'),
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

    @property
    def needs_attention(self):
        """A halted route needs a visible remedy even when More is closed."""
        return self.action in ('fix', 'allow', 'choose', 'resume', 'ask', 'update', 'computers')


class _MixerLabels:
    """Use the same verbs on both desktops, with the source included for screen readers."""

    @property
    def mute_title(self):
        if self.sending and feature_flags.audio_mixer_enabled():
            return tr('Unmute send') if self.muted else tr('Mute send')
        return tr('Muted') if self.muted else tr(MUTE_LABEL)

    @property
    def mute_accessibility(self):
        if self.sending and feature_flags.audio_mixer_enabled():
            return tr('{name}, {status}').format(name=self.name, status=self.mute_title)
        return (tr('Unmute {name}') if self.muted else tr('Mute {name}')).format(name=self.name)

    @property
    def volume_accessibility(self):
        if not feature_flags.audio_mixer_enabled():
            return tr('Volume for {name}').format(name=self.name)
        return (tr('Send volume for {name}') if self.sending else
                tr('Incoming volume from {name}')).format(name=self.name)


@dataclass(frozen=True)
class ComputerRowModel(_MixerLabels):
    id: str
    name: str
    is_local: bool
    connected: bool
    play_on: str
    play_on_choices: tuple
    volume: int
    muted: bool
    level: float
    status: str
    action: str = ''
    action_label: str = ''
    action_reason: str = ''
    action_owner: str = ''
    live: bool = False
    scope: str = ''
    can_mute_here: bool = False
    muted_here: bool = False
    can_set_level_here: bool = False
    volume_here: int = 100
    here_note: str = ''
    solo_label: str = ''
    available: bool = True
    silenced: bool = False

    @property
    def sending(self):
        return self.is_local

    @property
    def volume_here_accessibility(self):
        return tr('{name}, {status}').format(name=self.name, status=tr(VOLUME_HERE))


@dataclass(frozen=True)
class ProgrammeRowModel(_MixerLabels):
    sending = True
    id: str
    name: str
    is_other: bool
    active: bool
    waiting: bool
    play_on: str
    destination: str
    play_on_choices: tuple
    volume: int
    muted: bool
    level: float
    overridden: bool
    status: str
    local_muted: bool = False
    can_mute_local: bool = False


@dataclass(frozen=True)
class OutputMixModel:
    volume: int
    limit: int
    configured_limit: int
    muted: bool
    only: str
    level: float
    note: str
    missing_solo: bool


@dataclass(frozen=True)
class AudioSwitchModel:
    raw: dict
    local_row: ComputerRowModel
    peer_rows: tuple
    programme_rows: tuple
    output_choices: tuple
    output_selected: str
    output_note: str
    mic_input_choices: tuple
    mic_input_selected: str
    mic_status: Status
    sound_status: Status
    prompt: object
    incoming: object
    peer: str
    capabilities: dict
    mixer_note: str
    has_peers: bool
    overridden_app_count: int
    mix: OutputMixModel


def meters_active(model, service):
    return (callable(getattr(service, 'mixer_levels', None))
            and (model.local_row.live or any(row.live for row in model.peer_rows)))


def refresh_meters(service, outgoing, incoming, peers, programmes):
    """Refresh only meter fills between page reads. Keep the last levels while routing is busy."""
    read = getattr(service, 'mixer_levels', None)
    if not callable(read):
        return False
    levels = read(include_programmes=bool(programmes))
    if levels is None:
        return True
    outgoing.set_activity(levels['local_level'])
    incoming.set_activity(levels['master_level'])
    for peer, row in peers.items():
        row.meter.set_activity(levels['peer_levels'].get(peer, 0.0))
    for name, row in programmes.items():
        row.meter.set_activity(levels['programme_levels'].get(name, 0.0))
    return bool(levels['active_send_peers'] or levels['active_receive_peers'])


def sound_location(settings, peer):
    names = desktop_labels(settings)
    rule = tr('Sound plays where your keyboard and mouse are.')
    name = names.get(peer) or next(iter(names.values()), '')
    if name:
        return tr('Sound plays where your keyboard and mouse are. Controlling {name} from here? You hear {name} here.').format(name=name)
    return rule


def hear_question(name):
    return tr('Hear {name} here?').format(name=name)


def approval_message(name, *, hear=False):
    if hear:
        return tr('{name} wants to hear this computer’s sound. Allow or decline in Beamer.').format(name=name)
    return tr('{name} wants to share sound with this computer. Allow or decline in Beamer.').format(name=name)


def chooser_items(state, raw, platform):
    choices = {'capture_app': capture_choices(state.get('sources', ()), platform)}
    for field, key in (('output', 'outputs'), ('mic_input', 'mic_inputs')):
        choices[field] = [('', tr('System default'))]
        devices = [device for device in state.get(key, ())
                   if device.get('available') is True and not device.get('virtual')
                   and device.get('id') and device.get('name')]
        current = current_device(raw[field], devices)
        choices[field].extend((raw[field] if device['id'] == current else device['id'], device['name'])
                              for device in devices)
    for key, items in choices.items():
        if raw[key] not in dict(items):
            items.append((raw[key], tr('Saved choice (unavailable)')))
    return choices


def set_hearing(settings, save, enabled):
    raw = desktop_preferences(settings.get('audio_follow'))
    return save(dict(raw, hear_controlled=enabled)) is not False


def save_peer_route(settings, save, peer, *, play_on, volume, muted, leave, review):
    """Only an explicit local listening choice can reopen a declined request."""
    if play_on not in (None, ROUTE_LOCAL) and leave and leave(peer) is False:
        return False
    prefs = set_peer_route(settings.get('audio_follow'), peer, play_on=play_on, volume=volume, muted=muted)
    if save(prefs) is False:
        return False
    if review and (play_on == ROUTE_LOCAL or muted is False):
        route = effective_peer_route(prefs, peer)
        if route['play_on'] == ROUTE_LOCAL and not route['muted']:
            return review(peer) is not False
    return True


def audio_page_model(settings, service):
    raw = desktop_preferences(settings.get('audio_follow'))
    names = desktop_labels(settings)
    # A device-only service can populate the choosers before the automatic
    # routing and approval services are connected.
    if not callable(getattr(service, 'automatic_status', None)):
        service = None
        model = {}
        prompt = incoming = None
    else:
        model = service.automatic_status()
        offer = service.hear_prompt()
        prompt = None
        if offer and offer[0] in names:
            name = names[offer[0]]
            question = (hear_question(name) if raw['hear_controlled'] else
                        tr('Share your microphone with {name} when you take control?').format(name=name))
            prompt = offer, question
        incoming = incoming_approval(settings, service, names=names)
    peer = model.get('peer', '')
    name = names.get(peer, tr('the other computer'))
    if prompt and raw['hear_controlled']:
        sound = Status(prompt[1])
    elif incoming:
        sound = Status(incoming[2])
    else:
        sound = _status('sound', model, raw, name, names, service)
    mic = _status('mic', model, raw, name, names, service)
    return raw, peer, sound, mic, prompt, incoming


def incoming_approval(settings, service, *, names=None, peer=None):
    if getattr(service, 'approvals', None) is None:
        return None
    if names is None:
        names = desktop_labels(settings)
    return next(((candidate, state.request, approval_message(name, hear=state.hear))
                 for candidate, name in names.items()
                 if (peer is None or candidate == peer)
                 and (state := service.approvals.snapshot(candidate)).state == 'incoming'), None)


def approval_row(settings, service, preferred_peer=None):
    """Select the clicked request, then a pending request, then an expired one."""
    if getattr(service, 'approvals', None) is None:
        return None
    entries = [(peer, name, service.approvals.snapshot(peer))
               for peer, name in desktop_labels(settings).items()]
    ordered = sorted(entries, key=lambda entry: entry[0] != preferred_peer)
    for phase in ('incoming', 'expired'):
        for peer, name, state in ordered:
            if state.state == phase:
                return peer, name, state
    return None


def hear_countdown(service, offer):
    deadline = getattr(service, 'hear_prompt_deadline', None)
    return approval_countdown(deadline(offer)) if deadline is not None else ''


def approval_row_content(entry, service):
    peer, name, state = entry
    if state.state == 'expired':
        return (tr('Request expired. Ask again'),
                tr('{name} didn’t answer. Try again from Audio.').format(name=name), '',
                [(tr('Ask again'), partial(service.retry_expired_audio_approval, peer, state.request))])
    return (tr('Waiting for your answer'),
            (tr('{name} wants to hear this computer’s sound.') if state.hear else
             tr('{name} wants to share sound with this computer.')).format(name=name),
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
    if key == 'mic' and not raw['mic_enabled']:
        return Status(tr('Your microphone stays here'))
    if (limit := model.get('limit')) in SYSTEM_LIMIT_COPY:
        return Status(tr(SYSTEM_LIMIT_COPY[limit]))
    if service is None or state in ('unsupported', 'unavailable'):
        return Status(model.get('reason') or tr(BLOCKER_COPY['unsupported']), 'update', tr('Check for updates'))
    if key == 'sound' and not raw['hear_controlled']:
        return Status(tr('Sound from other computers is off'))
    if key == 'mic' and role != 'controller':
        return Status(tr('Your mic is ready when you take control'))
    if not names:
        return Status(tr('Pair a computer to hear its sound'), 'computers', tr('Open Computers'))
    if state == 'manual_only':
        return Status(tr('Update Beamer on {name} for automatic audio').format(name=name),
                      'update', tr('Check for updates'))
    if state == 'waiting':
        return Status(tr('Waiting for {name} to allow audio').format(name=name), 'cancel', tr('Cancel request'))
    if state == 'confirming':
        return Status(tr('Confirming audio approval…'))
    if role == 'controller' and state in ('off', 'dismissed', 'revoked', 'declined', 'approved', 'permission_needed'):
        if state == 'declined':
            message = tr('{name} declined audio').format(name=name)
        elif state == 'permission_needed':
            message = tr('Permission needed on {name}').format(name=name)
        else:
            message = tr('Audio approval is needed for {name}').format(name=name)
        return Status(message, 'ask', tr('Ask {name} to allow audio').format(name=name))
    if state == 'permission_needed':
        return Status(tr('Permission needed on {name}').format(name=name))
    if state == 'expired':
        return Status(tr('{name} didn’t answer. Try again from Audio.').format(name=name))
    if state == 'ready':
        return Status(tr('Waiting for {name}. Check automatic audio in Beamer on {name}.').format(name=name))
    if key == 'mic':
        return Status(tr('Allow audio to share your microphone with {name}').format(name=name))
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
        if role == 'controller' and owner == 'remote':
            if key == 'sound':
                reason = 'sound_muted' if model.get('names_play_on') else 'sound_kept'
            return Status(route_problem(name, reason, owner))
        if role == 'controlled' and owner == 'local' and key == 'sound':
            return Status(tr('Muted') if raw['local_muted'] or raw['local_route'] != model.get('peer') else
                          tr('Ready to play on {name}').format(name=name))
        if key == 'mic':
            message = (tr('Your microphone stays here') if role == 'controller'
                       else tr('{name} is keeping their microphone off').format(name=name))
        else:
            message = (tr('Sound from other computers is off') if role == 'controller'
                       else tr('{name} has turned off incoming sound').format(name=name))
        return Status(message)
    if state == 'paused':
        return Status(route_problem(name, reason, owner) if owner == 'remote' else tr('Audio is paused'),
                      'resume' if owner == 'local' else 'fix',
                      tr('Resume audio') if owner == 'local' else tr('Show fix on {name}').format(name=name),
                      owner, reason)
    if reason in SYSTEM_LIMIT_COPY:
        return Status(route_problem(name, reason, owner), owner=owner, reason=reason)
    if owner == 'local' and ((reason == 'output_missing' and raw['output'])
                             or (reason == 'mic_missing' and raw['mic_input'])):
        message = (tr('Your saved output is unavailable. Choose another Output device.')
                   if key == 'sound' else tr('Your saved microphone is unavailable. Choose another microphone.'))
        return Status(message, 'choose', tr('Choose a device'), owner, reason)
    if role == 'controlled' and owner == 'local' and key == 'sound':
        if reason == 'play_on_here':
            return Status(route_problem(name, reason, owner), owner=owner, reason=reason)
        if reason == 'approval_required':
            return Status(tr('{name} wants to hear this computer’s sound.').format(name=name),
                          'allow', tr('Allow'), owner, reason)
    fix = service.local_automatic_fix(key) if owner == 'local' else None
    message = (fix['message'] if fix and reason not in ('worker_failed', 'backend_unavailable', 'pipewire_access')
               else route_problem(name, reason, owner))
    label = (tr('Show fix on {name}').format(name=name) if owner == 'remote' else
             fix['label'] if fix else tr('Try again'))
    return Status(message, 'fix', label, owner, reason)


def _destination_label(dest, names):
    if dest == ROUTE_FOLLOW:
        return tr(FOLLOW_INPUT_LABEL)
    if dest in names:
        return names[dest]
    return tr('Saved computer (unavailable)')


def _switch_status_from_service(service, platform):
    getter = getattr(service, 'switch_status', None) if service is not None else None
    if callable(getter):
        data = getter()
        if isinstance(data, dict):
            return data
    return dict(
        available=bool(getattr(service, 'available', False)) if service is not None else False,
        platform=platform,
        capabilities={},
        local_level=0.0,
        master_level=0.0,
        peer_levels={},
        programme_levels={},
        active_send_peers=[],
        active_receive_peers=[],
        peer_links={},
        focused_peer='',
        local_send_blocker='',
        local_receive_blocker='',
        paused=False,
    )


def output_device_note(state, selected):
    if selected and not current_device(selected, state.get('outputs')):
        if state.get('output_status') and state.get('status'):
            return state['status']
        if state.get('output_fallback_available'):
            return tr('System default')
        return tr('Saved output unavailable. Choose another output.')
    return ''


def _programme_rows(raw, names, sw, caps, state, local_choice):
    can_route_apps = bool(caps.get('supports_per_app_routing', False))
    app_choices = [(ROUTE_INHERIT, tr(SAME_AS_COMPUTER)), local_choice]
    if can_route_apps:
        for peer_id, peer_name in names.items():
            app_choices.append((peer_id, peer_name))
        app_choices.append((ROUTE_FOLLOW, tr(FOLLOW_INPUT_LABEL)))

    def _app_choices_for(selected_value):
        items = list(app_choices)
        if selected_value not in dict(items):
            items.append((selected_value, tr('Saved computer (unavailable)')))
        return tuple(items)

    def _programme_status(entry, *, waiting=False):
        if waiting:
            return tr('Waiting for app to open')
        if entry['muted']:
            return tr('Muted')
        if entry['inherited']:
            return tr('Same as computer')
        dest = entry['destination']
        if dest == ROUTE_LOCAL:
            return tr('Playing here')
        if dest == ROUTE_FOLLOW:
            return tr('Follows keyboard and mouse')
        if dest not in names:
            return tr('The saved computer is unavailable. Choose another computer under Play on.')
        name = names[dest]
        info = (sw.get('peer_links') or {}).get(dest, {})
        if not info.get('connected'):
            return tr('{name} is offline. Open Beamer on {name}.').format(name=name)
        if not info.get('switch_capable'):
            return tr('Update Beamer on {name} to route audio directly').format(name=name)
        if setup_status := _setup_status(info, name):
            return setup_status
        if not info.get('approved'):
            return tr('Audio approval is needed for {name}').format(name=name)
        if info.get('remote_route', {}).get('want_receive') is False:
            return tr('{name} is not listening. Check Play on in Audio on {name}.').format(name=name)
        if info.get('remote_blocker'):
            return route_problem(name, info['remote_blocker'], 'remote')
        if info.get('send_blocker'):
            return route_problem(name, info['send_blocker'], 'local')
        if dest not in sw.get('active_send_peers', ()):
            return tr('Connecting to {name}…').format(name=name)
        return tr('Playing on {name}').format(name=name)

    prog_levels = sw.get('programme_levels') or {}
    other_entry = effective_other_apps_route(raw)
    programme_rows = [
        ProgrammeRowModel(
            id=OTHER_APPS,
            name=tr(OTHER_APPS_LABEL),
            is_other=True,
            active=True,
            waiting=False,
            play_on=other_entry['play_on'],
            destination=other_entry['destination'],
            play_on_choices=_app_choices_for(other_entry['play_on']),
            volume=other_entry['volume'],
            muted=other_entry['muted'],
            level=float(prog_levels.get(OTHER_APPS, 0.0)),
            overridden=other_entry['overridden'],
            status=_programme_status(other_entry),
        )
    ]
    live_ids = set()
    for item in state.get('sources') or ():
        if not isinstance(item, dict):
            continue
        app_id = str(item.get('id') or '')
        app_name = str(item.get('name') or '')
        if not app_id or app_id in (ALL_APPS, OTHER_APPS) or not app_name:
            continue
        live_ids.add(app_id)
        entry = effective_app_route(raw, app_id, name=app_name)
        programme_rows.append(ProgrammeRowModel(
            id=app_id,
            name=entry['name'],
            is_other=False,
            active=True,
            waiting=False,
            play_on=entry['play_on'],
            destination=entry['destination'],
            play_on_choices=_app_choices_for(entry['play_on']),
            volume=entry['volume'],
            muted=entry['muted'],
            local_muted=entry['local_muted'],
            can_mute_local=bool(caps.get('supports_per_app_remote_only')) and entry['destination'] in names,
            level=float(prog_levels.get(app_id, 0.0)),
            overridden=entry['overridden'],
            status=_programme_status(entry),
        ))
    for app_id, saved in raw.get('app_routes', {}).items():
        if app_id in live_ids:
            continue
        entry = effective_app_route(raw, app_id, name=saved.get('name', ''))
        programme_rows.append(ProgrammeRowModel(
            id=app_id,
            name=entry['name'],
            is_other=False,
            active=False,
            waiting=True,
            play_on=entry['play_on'],
            destination=entry['destination'],
            play_on_choices=_app_choices_for(entry['play_on']),
            volume=entry['volume'],
            muted=entry['muted'],
            local_muted=entry['local_muted'],
            can_mute_local=bool(caps.get('supports_per_app_remote_only')) and entry['destination'] in names,
            level=0.0,
            overridden=True,
            status=_programme_status(entry, waiting=True),
        ))
    return programme_rows


def _setup_status(info, name):
    if info.get('setup_decision') == 'ask':
        return tr('Waiting for {name} to allow audio').format(name=name)
    if info.get('setup_decision') == 'declined':
        return tr('{name} declined audio').format(name=name)
    if info.get('setup_decision') == 'allowed' and info.get('remote_route', {}).get('want_receive') is False:
        return tr('{name} has turned off incoming sound').format(name=name)
    return ''


def audio_switch_model(settings, service, platform, *, discover=False, state=None):
    """Build the optional switch without probing for hidden routes or programmes."""
    if not feature_flags.AUDIO_SWITCH_ENABLED:
        return None
    raw, active_peer, sound, mic, prompt, incoming = audio_page_model(settings, service)
    names = desktop_labels(settings)
    sw = _switch_status_from_service(service, platform)
    caps = dict(sw.get('capabilities') or {})
    if platform == 'linux' and not feature_flags.audio_local_level_enabled():
        caps['supports_per_app_remote_only'] = False
    if not feature_flags.audio_mixer_enabled():
        for key in ('supports_per_app_routing', 'supports_per_app_remote_only', 'supports_other_apps_exclusion',
                    'supports_local_level'):
            caps[key] = False
    if state is None:
        state = (service.snapshot(discover=discover) if service is not None else {}) or {}
    menus = chooser_items(state, raw, platform)
    peer_links = sw.get('peer_links') or {}
    peer_levels = sw.get('peer_levels') or {}
    active_send = set(sw.get('active_send_peers') or ())
    active_recv = set(sw.get('active_receive_peers') or ())
    focused_peer = sw.get('focused_peer') or active_peer or ''
    hide = bool(settings.get('hide_addresses', False))
    local_name, _ = display_identity.present(
        str(settings.get('name') or '').strip() or tr(THIS_COMPUTER),
        '',
        hide=hide,
        neutral=tr(THIS_COMPUTER),
    )

    here = {'macos': N_('This Mac'), 'windows': N_('This PC')}.get(platform, THIS_COMPUTER)
    local_choice = (ROUTE_LOCAL, tr(here))
    local_choices = [local_choice]
    sharing = {entry.get('id') for entry in settings.get('peers', ()) if peerlist.shares(entry)}
    sharing_names = {peer_id: name for peer_id, name in names.items() if peer_id in sharing}
    for peer_id, peer_name in sharing_names.items():
        local_choices.append((peer_id, peer_name))
    local_choices.append((ROUTE_FOLLOW, tr(FOLLOW_INPUT_LABEL)))
    local_play_on = raw['local_route']
    if sw.get('visit_follows') and local_play_on == ROUTE_LOCAL:
        local_play_on = ROUTE_FOLLOW
    if local_play_on not in dict(local_choices):
        local_choices.append((local_play_on, tr('Saved computer (unavailable)')))

    programme_rows = (_programme_rows(raw, sharing_names, sw, caps, state, local_choice)
                      if feature_flags.audio_mixer_enabled() else ())
    overridden_count = sum(1 for row in programme_rows if row.overridden)
    mixing = feature_flags.audio_mixer_enabled()
    send_title, listen_title = section_titles(platform) if mixing else ('', '')
    endpoint = sw.get('resolved_output', '')
    configured = output_mix(raw if mixing else {})
    mix = output_mix(raw, endpoint=endpoint) if mixing and endpoint else configured
    missing_solo = bool(mix.only and mix.only not in names)
    solo_note = ''
    if mix.only:
        solo_note = (tr('Saved computer (unavailable)') if missing_solo else
                     tr('Only {name}').format(name=names[mix.only]))
    limit_note = tr('Volume limit {value}%').format(value=mix.limit) if mix.limit < 100 else ''
    if mix.limit < configured.limit:
        actual = dict(menus['output']).get(endpoint, tr('System default'))
        limit_note = tr('{name}, {status}').format(name=actual, status=limit_note)
    output = OutputMixModel(
        volume=mix.volume, limit=mix.limit, configured_limit=configured.limit, muted=mix.muted, only=mix.only,
        level=0.0 if mix.muted or not mix.volume else float(sw.get('master_level', 0.0)),
        note=' · '.join(filter(None, (solo_note, limit_note))), missing_solo=missing_solo)

    # Local computer status & inline action
    local_action = local_action_label = local_action_reason = local_action_owner = ''
    local_live = bool(active_send)
    limit = getattr(service, 'sound_limit', '')
    following = (local_play_on == ROUTE_FOLLOW or
                 (local_live and local_play_on == ROUTE_LOCAL and not has_programme_routes(raw)))
    can_mute_here = bool(caps.get('supports_per_app_remote_only') and (
        local_live or local_play_on != ROUTE_LOCAL or raw.get('mute_shared_here')
        or any(row.destination not in (ROUTE_LOCAL, ROUTE_INHERIT) for row in programme_rows)))
    if raw['local_muted']:
        local_status = tr('Muted')
    elif not sw.get('available', False) and service is not None:
        local_status = sound.message
    elif local_live:
        dest_names = ', '.join(names.get(p, tr('the other computer')) for p in sorted(active_send))
        if following:
            local_status = tr('Following keyboard and mouse · Playing on {name}').format(name=dest_names)
        else:
            local_status = tr('Playing on {name}').format(name=dest_names)
    elif local_play_on == ROUTE_LOCAL:
        if overridden_count and any(row.destination not in (ROUTE_LOCAL, ROUTE_INHERIT) for row in programme_rows):
            local_status = tr('Playing here · Custom app routing')
        else:
            local_status = tr('Playing on this computer')
    elif limit == 'windows_11_required':
        local_status = tr(SYSTEM_LIMIT_COPY[limit])
    elif local_play_on == ROUTE_FOLLOW:
        if focused_peer and focused_peer in names and focused_peer in active_send:
            local_status = tr('Following keyboard and mouse · Playing on {name}').format(name=names[focused_peer])
        else:
            local_status = tr('Following keyboard and mouse · Playing here')
    else:
        target_name = _destination_label(local_play_on, names)
        info = peer_links.get(local_play_on) or {}
        local_blocker = info.get('send_blocker') or sw.get('local_send_blocker', '')
        if sw.get('paused'):
            local_status = tr('Audio is paused')
            local_action, local_action_label = 'resume', tr('Resume audio')
        elif local_play_on not in names:
            local_status = tr('The saved computer is unavailable. Choose another computer under Play on.')
        elif not info.get('connected'):
            local_status = tr('{name} is offline. Open Beamer on {name}.').format(name=target_name)
            local_action, local_action_label = 'computers', tr('Open Computers')
        elif not info.get('switch_capable'):
            local_status = tr('Update Beamer on {name} to route audio directly').format(name=target_name)
            local_action, local_action_label = 'update', tr('Check for updates')
        elif setup_status := _setup_status(info, target_name):
            local_status = setup_status
        elif not info.get('approved'):
            approval = info.get('approval')
            if approval is not None and approval.state == 'waiting':
                local_status = tr('Waiting for {name} to allow audio').format(name=target_name)
                local_action, local_action_label = 'cancel', tr('Cancel request')
            elif approval is not None and approval.state == 'expired':
                local_status = tr('{name} didn’t answer. Try again from Audio.').format(name=target_name)
                local_action = 'ask'
                local_action_label = tr('Ask {name} to allow audio').format(name=target_name)
            elif approval is not None and approval.state == 'permission_needed':
                local_status = tr('Permission needed on {name}').format(name=target_name)
                local_action = 'ask'
                local_action_label = tr('Ask {name} to allow audio').format(name=target_name)
            elif approval is not None and approval.state == 'confirming':
                local_status = tr('Confirming audio approval…')
            elif approval is not None and approval.state == 'incoming':
                local_status = tr('Audio approval is needed for {name}').format(name=target_name)
            else:
                local_status = tr('Audio approval is needed for {name}').format(name=target_name)
                local_action = 'ask'
                local_action_label = tr('Ask {name} to allow audio').format(name=target_name)
        elif not feature_flags.audio_mixer_enabled() and has_programme_routes(raw):
            local_status = tr('Saved app routes prevent sharing all sound.')
            local_action, local_action_label = 'reset_routes', tr('Reset app routes and share')
        elif info.get('remote_route', {}).get('want_receive') is False:
            local_status = tr('{name} is not listening. On {name}, set Play on for {source} to This computer and unmute it.').format(
                name=target_name, source=local_name)
        elif info.get('remote_blocker'):
            local_status = route_problem(target_name, info['remote_blocker'], 'remote')
        elif local_blocker and local_blocker != 'muted':
            fix = (service.product.local_automatic_fix(local_blocker, state)
                   if service is not None and hasattr(service, 'product') else None)
            local_status = route_problem(target_name, local_blocker, 'local')
            local_action = 'fix'
            local_action_label = fix['label'] if fix else tr('Try again')
            local_action_reason = local_blocker
            local_action_owner = 'local'
        elif info.get('send_starting'):
            local_status = tr('Connecting to {name}…').format(name=target_name)
        else:
            local_status = tr('Ready to play on {name}').format(name=target_name)

    local_row = ComputerRowModel(
        id=ROUTE_LOCAL,
        name=local_name,
        is_local=True,
        connected=True,
        play_on=local_play_on,
        play_on_choices=tuple(local_choices),
        volume=raw['local_volume'],
        muted=raw['local_muted'],
        level=float(sw.get('local_level', 0.0)),
        status=local_status,
        action=local_action,
        action_label=local_action_label,
        action_reason=local_action_reason,
        action_owner=local_action_owner,
        live=local_live,
        scope=send_title,
        can_mute_here=can_mute_here,
        muted_here=can_mute_here and shared_here_muted(raw, platform, following=following),
        can_set_level_here=can_mute_here and bool(caps.get('supports_local_level')),
        volume_here=shared_here_volume(raw),
        here_note=tr(LOCAL_PROBLEM[problem]) if (problem := sw.get('local_playback_problem')) in LOCAL_PROBLEM else '',
    )

    # Paired computer rows
    peer_rows = []
    for peer_id, peer_name in names.items():
        route_cfg = effective_peer_route(raw, peer_id)
        info = peer_links.get(peer_id) or {}
        connected = bool(info.get('connected', False))
        recv_live = peer_id in active_recv or bool(info.get('receive_live', False))
        choices = (
            local_choice,
            (ROUTE_PEER, peer_name),
            (ROUTE_FOLLOW, tr(FOLLOW_INPUT_LABEL)),
        )
        p_action = p_label = p_reason = p_owner = ''
        mode = ROUTE_LOCAL if info.get('setup_receive') else route_cfg['play_on']
        playback = info.get('playback_decision') if mode == ROUTE_LOCAL and connected else None
        if route_cfg['muted']:
            if playback == 'declined':
                p_status = tr('Sound from {name} is muted on {target}. Unmute to review access.').format(
                    name=peer_name, target=local_name)
            else:
                p_status = tr('Sound from {name} is muted on {target}.').format(name=peer_name, target=local_name)
        elif recv_live:
            if mix.muted:
                p_status = tr('Incoming audio is muted.')
            elif mix.silences(peer_id):
                p_status = solo_note
            elif not mix.volume or not route_cfg['volume']:
                p_status = tr('Volume is at 0%')
            elif mode == ROUTE_FOLLOW:
                p_status = tr('Following keyboard and mouse · Playing here')
            else:
                p_status = tr('Playing here')
        elif mode != ROUTE_PEER and limit == 'macos_14_2_required':
            p_status = tr(SYSTEM_LIMIT_COPY[limit])
        elif mode != ROUTE_PEER and connected and info.get('sound_limit'):
            p_status = route_problem(peer_name, info['sound_limit'], 'remote')
        elif (mode == ROUTE_PEER and connected and info.get('switch_capable') and not info.get('approved')
              and not info.get('setup_decision')
              and any(row.destination == peer_id and not row.muted for row in programme_rows)):
            p_status = tr('Audio approval is needed.')
            if getattr(info.get('approval'), 'state', '') == 'waiting':
                p_action, p_label = 'cancel', tr('Cancel request')
            else:
                p_action, p_label = 'ask', tr('Ask {name} to allow audio').format(name=peer_name)
        elif mode == ROUTE_PEER:
            p_status = tr('Playing on {name}').format(name=peer_name)
        elif mode == ROUTE_LOCAL:
            if sw.get('paused'):
                p_status = tr('Audio is paused')
                p_action, p_label = 'resume', tr('Resume audio')
            elif not connected:
                p_status = tr('{name} is offline. Open Beamer on {name}.').format(name=peer_name)
                p_action, p_label = 'computers', tr('Open Computers')
            elif not info.get('switch_capable'):
                p_status = tr('Update Beamer on {name} to route audio directly').format(name=peer_name)
                p_action, p_label = 'update', tr('Check for updates')
            elif playback == 'declined':
                p_status = tr('{target} has not allowed sound from {name}.').format(name=peer_name, target=local_name)
                p_action, p_label = 'review_playback', tr('Review audio')
            elif playback == 'ask':
                p_status = tr('Waiting for approval on {target} to play sound from {name}.').format(
                    name=peer_name, target=local_name)
            elif not info.get('receive_approved', info.get('approved')):
                approval = info.get('approval')
                if approval is not None and approval.state == 'waiting':
                    p_status = tr('Waiting for {name} to allow audio').format(name=peer_name)
                    p_action, p_label = 'cancel', tr('Cancel request')
                elif approval is not None and approval.state == 'declined':
                    p_status = tr('{name} declined audio').format(name=peer_name)
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
                elif approval is not None and approval.state == 'expired':
                    p_status = tr('{name} didn’t answer. Try again from Audio.').format(name=peer_name)
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
                elif approval is not None and approval.state == 'permission_needed':
                    p_status = tr('Permission needed on {name}').format(name=peer_name)
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
                elif approval is not None and approval.state == 'confirming':
                    p_status = tr('Confirming audio approval…')
                elif approval is not None and approval.state == 'incoming':
                    p_status = tr('Audio approval is needed.')
                else:
                    p_status = tr('Audio approval is needed.')
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
            elif info.get('remote_route', {}).get('want_send') is False:
                p_status = tr('{name} is not sending sound. On {name}, set Play on to {target} and unmute it.').format(
                    name=peer_name, target=local_name)
            elif info.get('receive_blocker') == 'muted':
                p_status = tr('Muted here')
            elif info.get('receive_blocker'):
                blocker = info['receive_blocker']
                fix = (service.product.local_automatic_fix(blocker, state)
                       if service is not None and hasattr(service, 'product') else None)
                p_status = tr(BLOCKER_COPY.get(blocker, BLOCKER_COPY['worker_failed']))
                p_action = 'choose' if blocker == 'output_missing' else 'fix'
                p_label = (tr('Choose a device') if blocker == 'output_missing'
                           else fix['label'] if fix else tr('Try again'))
                p_reason = blocker
                p_owner = 'local'
            else:
                p_status = tr('Connecting sound…')
        else:  # ROUTE_FOLLOW
            if not connected and callable(getattr(service, 'switch_status', None)):
                p_status = tr('{name} is offline. Open Beamer on {name}.').format(name=peer_name)
                p_action, p_label = 'computers', tr('Open Computers')
            elif peer_id == active_peer and sound.action and not prompt and not incoming:
                p_status = sound.message
                p_action, p_label = sound.action, sound.label
                p_reason, p_owner = sound.reason, sound.owner
            elif peer_id == active_peer and sound.message and not prompt and not incoming:
                p_status = sound.message
            else:
                p_status = tr('Follows keyboard and mouse · Playing on {name}').format(name=peer_name)

        solo_label = ''
        if mix.only == peer_id:
            solo_label = tr('Hear all')
        elif mixing and len(names) > 1:
            solo_label = tr('Only this one')
        peer_rows.append(ComputerRowModel(
            id=peer_id,
            name=peer_name,
            is_local=False,
            connected=connected,
            play_on=mode,
            play_on_choices=choices,
            volume=route_cfg['volume'],
            muted=route_cfg['muted'],
            level=float(peer_levels.get(peer_id, 0.0)),
            status=p_status,
            action=p_action,
            action_label=p_label,
            action_reason=p_reason,
            action_owner=p_owner,
            live=recv_live,
            scope=listen_title,
            solo_label=solo_label,
            silenced=mix.silences(peer_id),
            available=peer_id in sharing,
        ))

    # Output device note
    output_choices = tuple(menus['output'])
    output_selected = raw['output']
    output_note = output_device_note(state, output_selected) if service is not None else ''
    if not output_note and platform == 'macos' and caps.get('mac_tap_no_blackhole', service is None):
        output_note = tr('Uses built-in macOS audio capture. No extra driver needed to hear sound.')

    # Mixer capability note (honest per-platform note when Windows remote-only suppression is gated)
    if feature_flags.audio_mixer_enabled() and platform == 'windows' and not caps.get('supports_per_app_remote_only'):
        mixer_note = tr('Local programme mute is unavailable on this version of Windows.')
    else:
        mixer_note = ''

    return AudioSwitchModel(
        raw=raw,
        local_row=local_row,
        peer_rows=tuple(peer_rows),
        programme_rows=tuple(programme_rows),
        output_choices=output_choices,
        output_selected=output_selected,
        output_note=output_note,
        mic_input_choices=tuple(menus['mic_input']),
        mic_input_selected=raw['mic_input'],
        mic_status=mic,
        sound_status=sound,
        prompt=prompt,
        incoming=incoming,
        peer=active_peer,
        capabilities=caps,
        mixer_note=mixer_note,
        has_peers=bool(names),
        overridden_app_count=overridden_count,
        mix=output,
    )
