"""The same audio controls, consent copy and status on every desktop."""

from dataclasses import dataclass
from functools import partial
from math import ceil
from time import monotonic

from core import feature_flags
from core.audio_apps import ALL_APPS, capture_choices
from core.audio_product import (
    OTHER_APPS,
    ROUTE_FOLLOW,
    ROUTE_INHERIT,
    ROUTE_LOCAL,
    ROUTE_PEER,
    desktop_preferences,
    effective_app_route,
    effective_other_apps_route,
    effective_peer_route,
)
from core.audio_status_copy import BLOCKER_COPY, LIVE_COPY, REMOTE_CAUSE
from core.i18n import N_, tr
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

    @property
    def needs_attention(self):
        """A halted route needs a visible remedy even when More is closed."""
        return self.action in ('fix', 'choose', 'resume')


@dataclass(frozen=True)
class ComputerRowModel:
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


@dataclass(frozen=True)
class ProgrammeRowModel:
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
    # A device-only service can populate the choosers before the automatic
    # routing and approval services are connected.
    if not callable(getattr(service, 'automatic_status', None)):
        service = None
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
    if getattr(service, 'approvals', None) is None:
        return None
    if names is None:
        names = desktop_labels(settings)
    return next(((candidate, state.request, approval_message(name))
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


def _destination_label(dest, names):
    if dest == ROUTE_LOCAL:
        return tr(THIS_COMPUTER)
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
    if selected and not any(isinstance(item, dict) and item.get('available') is True
                            and item.get('id') == selected for item in state.get('outputs', ())):
        return tr('Saved output unavailable. Choose another output.')
    return ''


def _programme_rows(raw, names, sw, caps, state):
    can_route_apps = bool(caps.get('supports_per_app_routing', False))
    app_choices = [(ROUTE_INHERIT, tr(SAME_AS_COMPUTER)), (ROUTE_LOCAL, tr(THIS_COMPUTER))]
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
        return tr('Playing on {name}').format(name=_destination_label(dest, names))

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
            level=0.0,
            overridden=True,
            status=_programme_status(entry, waiting=True),
        ))
    return programme_rows


def audio_switch_model(settings, service, platform, *, discover=False, state=None):
    """Build the optional switch without probing for hidden routes or programmes."""
    if not feature_flags.AUDIO_SWITCH_ENABLED:
        return None
    raw, active_peer, sound, mic, prompt, incoming = audio_page_model(settings, service)
    names = desktop_labels(settings)
    sw = _switch_status_from_service(service, platform)
    caps = dict(sw.get('capabilities') or {})
    if not feature_flags.audio_mixer_enabled():
        for key in ('supports_per_app_routing', 'supports_per_app_remote_only', 'supports_other_apps_exclusion'):
            caps[key] = False
    if state is None:
        state = (service.snapshot(discover=discover) if service is not None else {}) or {}
    menus = chooser_items(state, raw, platform)
    peer_links = sw.get('peer_links') or {}
    peer_levels = sw.get('peer_levels') or {}
    active_send = set(sw.get('active_send_peers') or ())
    active_recv = set(sw.get('active_receive_peers') or ())
    focused_peer = sw.get('focused_peer') or active_peer or ''
    local_name = str(settings.get('name') or '').strip() or tr(THIS_COMPUTER)

    # Local computer ("This computer") Play-on choices
    local_choices = [(ROUTE_LOCAL, tr(THIS_COMPUTER))]
    for peer_id, peer_name in names.items():
        local_choices.append((peer_id, peer_name))
    local_choices.append((ROUTE_FOLLOW, tr(FOLLOW_INPUT_LABEL)))
    local_play_on = raw['local_route']
    if local_play_on not in dict(local_choices):
        local_choices.append((local_play_on, tr('Saved computer (unavailable)')))

    programme_rows = _programme_rows(raw, names, sw, caps, state) if feature_flags.audio_mixer_enabled() else ()
    overridden_count = sum(1 for row in programme_rows if row.overridden)

    # Local computer status & inline action
    local_action = local_action_label = local_action_reason = local_action_owner = ''
    local_live = bool(active_send)
    local_blocker = sw.get('local_send_blocker', '')
    if raw['local_muted']:
        local_status = tr('Muted')
    elif not sw.get('available', False) and service is not None:
        local_status = sound.message
    elif local_live:
        dest_names = ', '.join(names.get(p, tr('the other computer')) for p in sorted(active_send))
        if local_play_on == ROUTE_LOCAL:
            local_status = tr('Playing here · Custom app routing')
        elif local_play_on == ROUTE_FOLLOW:
            local_status = tr('Following keyboard and mouse · Playing on {name}').format(name=dest_names)
        else:
            local_status = tr('Playing on {name}').format(name=dest_names)
    elif local_play_on == ROUTE_LOCAL:
        if overridden_count and any(row.destination not in (ROUTE_LOCAL, ROUTE_INHERIT) for row in programme_rows):
            local_status = tr('Playing here · Custom app routing')
        else:
            local_status = tr('Playing on this computer')
    elif local_play_on == ROUTE_FOLLOW:
        if focused_peer and focused_peer in names and focused_peer in active_send:
            local_status = tr('Following keyboard and mouse · Playing on {name}').format(name=names[focused_peer])
        else:
            local_status = tr('Following keyboard and mouse · Playing here')
    else:
        target_name = _destination_label(local_play_on, names)
        info = peer_links.get(local_play_on)
        if sw.get('paused'):
            local_status = tr('Audio is paused')
            local_action, local_action_label = 'resume', tr('Resume audio')
        elif not info or not info.get('connected'):
            local_status = tr('Waiting for {name} to connect').format(name=target_name)
        elif not info.get('switch_capable'):
            local_status = tr('Update Beamer on {name} to route audio directly').format(name=target_name)
            local_action, local_action_label = 'update', tr('Check for updates')
        elif not info.get('approved'):
            approval = info.get('approval')
            if approval is not None and approval.state == 'waiting':
                local_status = tr('Waiting for {name} to allow audio').format(name=target_name)
                local_action, local_action_label = 'cancel', tr('Cancel request')
            else:
                local_status = tr('Audio approval is needed for {name}').format(name=target_name)
                local_action = 'ask'
                local_action_label = tr('Ask {name} to allow audio').format(name=target_name)
        elif local_blocker and local_blocker != 'muted':
            fix = (service.product.local_automatic_fix(local_blocker, state)
                   if service is not None and hasattr(service, 'product') else None)
            local_status = fix['message'] if fix else tr(BLOCKER_COPY.get(local_blocker, N_('Beamer couldn’t start audio.')))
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
    )

    # Paired computer rows
    peer_rows = []
    for peer_id, peer_name in names.items():
        route_cfg = effective_peer_route(raw, peer_id)
        info = peer_links.get(peer_id) or {}
        connected = bool(info.get('connected', False))
        recv_live = peer_id in active_recv or bool(info.get('receive_live', False))
        choices = (
            (ROUTE_PEER, peer_name),
            (ROUTE_LOCAL, tr(THIS_COMPUTER)),
            (ROUTE_FOLLOW, tr(FOLLOW_INPUT_LABEL)),
        )
        p_action = p_label = p_reason = p_owner = ''
        mode = route_cfg['play_on']
        if route_cfg['muted']:
            p_status = tr('Muted here')
        elif recv_live:
            if mode == ROUTE_FOLLOW:
                p_status = tr('Following keyboard and mouse · Playing here')
            else:
                p_status = tr('Playing here')
        elif mode == ROUTE_PEER:
            p_status = tr('Playing on {name}').format(name=peer_name)
        elif mode == ROUTE_LOCAL:
            if sw.get('paused'):
                p_status = tr('Audio is paused')
                p_action, p_label = 'resume', tr('Resume audio')
            elif not connected:
                p_status = tr('Waiting for {name} to connect').format(name=peer_name)
            elif not info.get('switch_capable'):
                p_status = tr('Update Beamer on {name} to route audio directly').format(name=peer_name)
                p_action, p_label = 'update', tr('Check for updates')
            elif not info.get('approved'):
                approval = info.get('approval')
                if approval is not None and approval.state == 'waiting':
                    p_status = tr('Waiting for {name} to allow audio').format(name=peer_name)
                    p_action, p_label = 'cancel', tr('Cancel request')
                elif approval is not None and approval.state == 'declined':
                    p_status = tr('{name} declined audio').format(name=peer_name)
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
                else:
                    p_status = tr('Audio approval is needed.')
                    p_action, p_label = 'ask', tr('Ask to hear {name}').format(name=peer_name)
            elif info.get('receive_blocker') and info['receive_blocker'] != 'muted':
                blocker = info['receive_blocker']
                p_status = tr(BLOCKER_COPY.get(blocker, N_('Beamer couldn’t start audio.')))
                p_action = 'choose' if blocker == 'output_missing' else 'fix'
                p_label = tr('Choose a device') if blocker == 'output_missing' else tr('Try again')
                p_reason = blocker
                p_owner = 'local'
            else:
                p_status = tr('Connecting sound…')
        else:  # ROUTE_FOLLOW
            if peer_id == active_peer and sound.action and not prompt and not incoming:
                p_status = sound.message
                p_action, p_label = sound.action, sound.label
                p_reason, p_owner = sound.reason, sound.owner
            elif peer_id == active_peer and sound.message and not prompt and not incoming:
                p_status = sound.message
            else:
                p_status = tr('Follows keyboard and mouse · Playing on {name}').format(name=peer_name)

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
        ))

    # Output device note
    output_choices = tuple(menus['output'])
    output_selected = raw['output']
    output_note = output_device_note(state, output_selected) if service is not None else ''
    if not output_note and platform == 'macos' and caps.get('mac_tap_no_blackhole', service is None):
        output_note = tr('Uses built-in macOS audio capture. No extra driver needed to hear sound.')

    # Mixer capability note (honest per-platform note when Windows remote-only suppression is gated)
    if feature_flags.audio_mixer_enabled() and platform == 'windows' and not caps.get('supports_per_app_remote_only'):
        mixer_note = tr('Per-app routing captures each app cleanly. Original speaker mute per app is coming after Windows verification.')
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
    )
