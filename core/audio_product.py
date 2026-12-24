"""Local audio consent and stream ownership. Importing this module never captures sound.

Native adapters must return fresh, authenticated stream handles, with ``channel.revoke``
and a bounded ``close`` that discards queued PCM and stops the native worker. No adapter
is installed by default: the standalone capture probes are not desktop services.
"""

import base64
import logging
import math
import threading
from typing import NamedTuple

from core import feature_flags
from core.audio_apps import ALL_APPS
from core.audio_devices import current_device, same_device
from core.i18n import N_, tr

LOGGER = logging.getLogger(__name__)


CAPABILITY = 'audio_follow_v1'
REFUSAL_CAPABILITY = 'audio_refusal_v1'
SWITCH_CAPABILITY = 'audio_switch_v1'
ROUTE_LOCAL = 'local'
ROUTE_PEER = 'peer'
ROUTE_FOLLOW = 'follow'
ROUTE_INHERIT = 'inherit'
ROUTE_DEFAULT = 'default'
ROUTE_CHOSEN = 'chosen'
OTHER_APPS = 'other'
VOLUME_MIN = 0
VOLUME_MAX = 100
MAX_APP_ROUTES = 64
MAX_OUTPUT_LEVELS = 32
# What is heard here when a local level cannot be applied. The forwarded stream carries on either way.
LOCAL_SILENT, LOCAL_FULL = 'silent', 'full'
RECOVERABLE_PAUSES = frozenset((
    'accept_post_failed', 'capture_unavailable', 'control_event_failed', 'control_queue_full',
    'control_queue_overflow', 'device_lost', 'device_unavailable', 'output_lost', 'renewal_control_failed',
    'renewal_failed', 'snapshot_invalid', 'start_receive_failed', 'start_send_failed', 'stream_failed'))
_OUTPUT_PROMPT = N_('Choose connected headphones. Audio will not fall back to speakers.')
_ACTIVE_STATUS = N_('Audio forwarding is active.')
USAGE_DESCRIPTION = N_("Beamer captures this computer's playback only when you allow it, to send audio to your chosen paired computer. Beamer captures your microphone only when you turn on microphone sharing.")
CONSENT_EXPLANATION = N_("Allow this computer to send its playback to the paired computer you choose. On a Mac, macOS may then ask for System Audio Recording permission. Microphone audio is captured only when you turn on microphone sharing. You can stop sharing at any time.")
_UNAVAILABLE = {
    'macos': N_("Audio sharing is unavailable on this Mac in this build."),
    'windows': N_("Audio sharing is unavailable on this PC in this build."),
    'linux': N_("Audio sharing is unavailable on this Linux computer in this build."),
}

_SECTION_TITLES = {
    'macos': (N_("Send from this Mac"), N_("Listen on this Mac")),
    'windows': (N_("Send from this PC"), N_("Listen on this PC")),
    'linux': (N_("Send from this computer"), N_("Listen on this computer")),
}


def _recoverable(pause):
    return pause.partition(':')[0] in RECOVERABLE_PAUSES


def platform_status(platform):
    return tr(_UNAVAILABLE.get(platform, N_('Audio forwarding is unavailable on this platform.')))


def section_titles(platform):
    send, listen = _SECTION_TITLES.get(platform, _SECTION_TITLES['linux'])
    return tr(send), tr(listen)


def capture_hint(platform, selected, live_ids, selected_name=None):
    if selected not in live_ids:
        if selected:
            return tr("{name} is unavailable. Open it and play audio to make it available here.").format(
                name=selected_name or selected)
        return tr("Open an app and play audio to make it available here.")
    if platform == 'macos':
        return (tr("Allow audio from all apps except Beamer. macOS may ask for recording access. Microphone audio is shared only when you turn on microphone sharing.")
                if selected == ALL_APPS else
                tr("Choose an app, then allow its audio. macOS may ask for recording access. Microphone audio is shared only when you turn on microphone sharing."))
    return (tr("Allow audio from all apps except Beamer. Microphone audio is shared only when you turn on microphone sharing.")
            if selected == ALL_APPS else
            tr("Choose an app, then allow its audio. Microphone audio is shared only when you turn on microphone sharing."))


class RoutingState(NamedTuple):
    available: bool
    on: bool
    status: str


def routing_state(configured, snapshot, platform, *, available=False):
    available = snapshot.get('available', available)
    reason = snapshot.get('unavailable_reason')
    if reason or not available:
        return RoutingState(False, False, reason or platform_status(platform))
    if not configured:
        return RoutingState(True, False, tr('Audio forwarding is off.'))
    status = snapshot.get('status')
    if not status or status == platform_status(platform):
        status = tr('Choose an output') if snapshot.get('output_fallback_available') else tr(_OUTPUT_PROMPT)
    return RoutingState(True, True, status)


def page_status(routing, snapshot, output, available_outputs):
    """Keep the visible audio state consistent with the selected output and pause state."""
    if not routing.available:
        status = routing.status
        if "codec is missing" in status:
            return tr("Audio forwarding is unavailable: codec is missing.")
        if "could not prepare the requested recording session" in status or "could not open the conference device" in status:
            return tr("Audio forwarding is unavailable. Reconnect the audio device and try again.")
        return routing.status
    if not routing.on:
        return routing.status
    if snapshot.get('output_status'):
        return routing.status
    output_prompt = tr(_OUTPUT_PROMPT)
    if snapshot.get('paused'):
        reason = snapshot.get('status')
        if reason and reason not in (output_prompt, tr(_ACTIVE_STATUS)):
            return reason
        return tr('Audio is paused.')
    if output and output not in available_outputs and not snapshot.get('output_fallback_available'):
        return tr('Saved output unavailable. Choose another output. Speakers stay off.')
    if output and routing.status == output_prompt:
        return tr('Audio is ready. Speakers are not used automatically.')
    return routing.status


def mic_status(platform, snapshot, mic_output, available_mic_outputs):
    """Describe virtual microphone readiness or explain which virtual driver is needed."""
    permission_denied = snapshot.get('mic_permission') == 'denied'
    if platform == 'macos' and permission_denied:
        return tr('Microphone permission was not granted. Allow microphone access in system settings and try again.')
    available_mic_outputs = set(available_mic_outputs or ())
    if mic_output and mic_output not in available_mic_outputs:
        return tr('Saved virtual microphone output is unavailable. Choose another virtual device.')
    if not available_mic_outputs:
        if platform == 'macos':
            return tr('No virtual microphone device found. Install BlackHole to receive a remote microphone on this Mac.')
        if platform == 'windows':
            return tr('No virtual microphone device found. Install VB-CABLE to receive a remote microphone on this PC.')
        return tr('PipeWire will create a virtual microphone input automatically when receiving microphone audio.')
    if permission_denied:
        return tr('Microphone permission was not granted. Allow microphone access in system settings and try again.')
    if mic_output:
        return tr('Virtual microphone output is ready.')
    return tr('Choose a virtual microphone device to receive microphone audio from another computer.')


def _safe_device_id(value):
    if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
        return ''
    return value


def _peer_list(values):
    items = values[:32] if isinstance(values, list) else []
    return list(dict.fromkeys(value for value in items if _peer_id(value)))


def _peer_id(value):
    if not isinstance(value, str) or len(value) != 22:
        return ''
    try:
        raw = base64.b64decode(value + '==', altchars=b'-_', validate=True)
    except ValueError:
        return ''
    return value if len(raw) == 16 and any(raw) and base64.urlsafe_b64encode(raw).decode().rstrip('=') == value else ''


def _volume(value, default=VOLUME_MAX):
    if type(value) is bool or not isinstance(value, (int, float)):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    return max(VOLUME_MIN, min(VOLUME_MAX, int(round(value))))


def _local_route(value):
    if value in (ROUTE_LOCAL, ROUTE_FOLLOW):
        return value
    return _peer_id(value) or ROUTE_LOCAL


def _peer_play_on(value):
    return value if value in (ROUTE_PEER, ROUTE_LOCAL, ROUTE_FOLLOW) else ROUTE_PEER


def _app_play_on(value):
    if value in (ROUTE_INHERIT, ROUTE_LOCAL, ROUTE_FOLLOW):
        return value
    return _peer_id(value) or ROUTE_INHERIT


def _safe_app_id(value):
    cleaned = _safe_device_id(value)
    if not cleaned or cleaned in (ALL_APPS, OTHER_APPS):
        return ''
    return cleaned


def _safe_label(value):
    if not isinstance(value, str) or len(value) > 128 or any(ord(c) < 32 for c in value):
        return ''
    return value.strip()


def _normalise_peer_routes(raw):
    if not isinstance(raw, dict):
        return {}
    routes = {}
    for key, entry in raw.items():
        peer = _peer_id(key)
        if not peer or not isinstance(entry, dict) or len(routes) >= 32:
            continue
        routes[peer] = dict(
            **({'play_on': _peer_play_on(entry['play_on'])} if 'play_on' in entry else {}),
            volume=_volume(entry.get('volume'), VOLUME_MAX),
            muted=entry.get('muted') is True,
        )
    return routes


def _normalise_app_routes(raw):
    if not isinstance(raw, dict):
        return {}
    routes = {}
    for key, entry in raw.items():
        app_id = _safe_app_id(key)
        if not app_id or not isinstance(entry, dict) or len(routes) >= MAX_APP_ROUTES:
            continue
        routes[app_id] = dict(
            name=_safe_label(entry.get('name', '')),
            play_on=_app_play_on(entry.get('play_on')),
            volume=_volume(entry.get('volume'), VOLUME_MAX),
            muted=entry.get('muted') is True,
        )
        if entry.get('local_muted') is True:
            routes[app_id]['local_muted'] = True
    return routes


def _normalise_other_apps(raw):
    entry = raw if isinstance(raw, dict) else {}
    return dict(
        play_on=_app_play_on(entry.get('play_on')),
        volume=_volume(entry.get('volume'), VOLUME_MAX),
        muted=entry.get('muted') is True,
    )


def _normalise_output_levels(raw, output):
    """Keep a bounded set of local choices, including the active output and System default ('')."""
    if not isinstance(raw, dict):
        return {}
    levels = {}
    for device, entry in raw.items():
        if (device != '' and not _safe_device_id(device)) or not isinstance(entry, dict):
            continue
        if len(levels) >= MAX_OUTPUT_LEVELS:
            if device not in ('', output):
                continue
            levels.pop(next(key for key in levels if key not in ('', output)))
        limit = _volume(entry.get('limit'))
        levels[device] = dict(volume=min(limit, _volume(entry.get('volume'))), limit=limit)
    return levels


def normalise(raw):
    raw = raw if isinstance(raw, dict) else {}
    output = _safe_device_id(raw.get('output', ''))
    sources = _peer_list(raw.get('sources', []))
    legacy_mute = raw.get('muted', False) is not False
    send_muted = raw.get('send_muted', legacy_mute) is not False
    playback_muted = raw.get('playback_muted', legacy_mute) is not False
    result = dict(enabled=raw.get('enabled', True) is True,
                capture_consent=raw.get('capture_consent') is True,
                destination=_peer_id(raw.get('destination')), output=output,
                send_muted=send_muted, playback_muted=playback_muted,
                # Older desktop builds read only this field. Downgrading may mute more,
                # but must never turn an existing mute off. New fields take precedence.
                muted=send_muted or playback_muted,
                sources=sources)
    # A saved choice is a preference, never permission to capture a new process.
    choice = raw.get('capture_app')
    if isinstance(choice, str) and len(choice) <= 512 and not any(ord(c) < 32 for c in choice):
        result['capture_app'] = choice
    # Optional 1.6 audio extensions stay omitted until explicitly configured so existing
    # saved settings and downgrade paths stay minimal and fail-closed.
    if 'follow_input' in raw:
        result['follow_input'] = raw.get('follow_input') is True
    if 'full_duplex' in raw:
        result['full_duplex'] = raw.get('full_duplex') is True
    if 'mute_local_speaker' in raw:
        result['mute_local_speaker'] = raw.get('mute_local_speaker') is True
    if 'mic_enabled' in raw:
        result['mic_enabled'] = raw.get('mic_enabled') is True
    if 'mic_muted' in raw:
        result['mic_muted'] = raw.get('mic_muted', False) is not False
    if 'mic_destination' in raw:
        result['mic_destination'] = _peer_id(raw.get('mic_destination'))
    if 'mic_output' in raw:
        result['mic_output'] = _safe_device_id(raw.get('mic_output'))
    if 'mic_sources' in raw:
        result['mic_sources'] = _peer_list(raw.get('mic_sources'))
    if 'hear_controlled' in raw:
        result['hear_controlled'] = raw['hear_controlled'] is True
        result['mic_input'] = _safe_device_id(raw.get('mic_input', ''))
    if 'local_route' in raw:
        result['local_route'] = _local_route(raw.get('local_route'))
        if raw.get('local_route_origin') in (ROUTE_DEFAULT, ROUTE_CHOSEN):
            result['local_route_origin'] = raw['local_route_origin']
    if 'local_volume' in raw:
        result['local_volume'] = _volume(raw.get('local_volume'), VOLUME_MAX)
    if 'local_muted' in raw:
        result['local_muted'] = raw.get('local_muted') is True
    if type(raw.get('mute_shared_here')) is bool:
        result['mute_shared_here'] = raw['mute_shared_here']
    if raw.get('shared_here_volume') is not None:
        result['shared_here_volume'] = _volume(raw['shared_here_volume'])
    if 'incoming_muted' in raw:
        result['incoming_muted'] = raw.get('incoming_muted') is True
    if 'listen_only' in raw:
        result['listen_only'] = _peer_id(raw.get('listen_only'))
    if 'output_levels' in raw:
        result['output_levels'] = _normalise_output_levels(raw.get('output_levels'), output)
    if 'peer_routes' in raw:
        result['peer_routes'] = _normalise_peer_routes(raw.get('peer_routes'))
    if 'app_routes' in raw:
        result['app_routes'] = _normalise_app_routes(raw.get('app_routes'))
    if 'other_apps' in raw:
        result['other_apps'] = _normalise_other_apps(raw.get('other_apps'))
    return result


LOCAL_LEVEL_FIELDS = frozenset(('shared_here_volume',))
MIX_FIELDS = LOCAL_LEVEL_FIELDS | frozenset(('mute_shared_here', 'incoming_muted', 'listen_only', 'output_levels'))
SWITCH_FIELDS = MIX_FIELDS | frozenset((
    'local_route', 'local_route_origin', 'local_volume', 'local_muted', 'peer_routes', 'app_routes', 'other_apps'))


def runtime_preferences(raw):
    """Leave dormant routes on disk without letting them change ordinary Audio Follow."""
    prefs = normalise(raw)
    if not feature_flags.AUDIO_SWITCH_ENABLED:
        for key in SWITCH_FIELDS:
            prefs.pop(key, None)
    elif not feature_flags.audio_mixer_enabled():
        for key in MIX_FIELDS:
            prefs.pop(key, None)
    elif not feature_flags.audio_local_level_enabled():
        for key in LOCAL_LEVEL_FIELDS:
            prefs.pop(key, None)
    return prefs


def desktop_preferences(raw):
    """Migrate desktop audio without turning legacy routes into a consent grant."""
    raw = normalise(raw)
    return normalise(dict(
        hear_controlled=raw.get('hear_controlled', raw['enabled'] and not raw['playback_muted']),
        mic_enabled=raw['enabled'] and raw.get('mic_enabled', False) and not raw.get('mic_muted', False),
        mic_input=raw.get('mic_input', ''),
        capture_app=raw.get('capture_app') or ALL_APPS,
        output=raw['output'],
        mute_local_speaker=raw.get('mute_local_speaker', False),
        local_route=raw.get('local_route', ROUTE_LOCAL),
        local_route_origin=raw.get('local_route_origin'),
        local_volume=raw.get('local_volume', VOLUME_MAX),
        local_muted=raw.get('local_muted', False),
        mute_shared_here=raw.get('mute_shared_here'),
        shared_here_volume=raw.get('shared_here_volume'),
        incoming_muted=raw.get('incoming_muted', False),
        listen_only=raw.get('listen_only', ''),
        output_levels=raw.get('output_levels', {}),
        peer_routes=raw.get('peer_routes', {}),
        app_routes=raw.get('app_routes', {}),
        other_apps=raw.get('other_apps', {}),
    ))


def new_install_preferences():
    return desktop_preferences(dict(local_route=ROUTE_FOLLOW, local_route_origin=ROUTE_DEFAULT))


def local_route_undecided(prefs):
    origin, route = prefs.get('local_route_origin'), prefs.get('local_route', ROUTE_LOCAL)
    return origin == ROUTE_DEFAULT or (origin is None and route == ROUTE_LOCAL)


def effective_peer_route(prefs, peer_id):
    """Return the effective route, volume and mute for one paired computer."""
    prefs = desktop_preferences(prefs)
    peer = _peer_id(peer_id)
    saved = prefs['peer_routes'].get(peer) if peer else None
    default_mode = ROUTE_FOLLOW if prefs.get('hear_controlled', False) else ROUTE_PEER
    return dict(play_on=default_mode, volume=VOLUME_MAX, muted=False) | (saved or {})


def effective_other_apps_route(prefs):
    """Return the effective route, gain and override state for Other apps."""
    prefs = desktop_preferences(prefs)
    entry = prefs['other_apps']
    play_on = entry['play_on']
    destination = prefs['local_route'] if play_on == ROUTE_INHERIT else play_on
    overridden = play_on != ROUTE_INHERIT or entry['volume'] != VOLUME_MAX or entry['muted']
    return dict(
        id=OTHER_APPS,
        play_on=play_on,
        destination=destination,
        inherited=play_on == ROUTE_INHERIT,
        volume=entry['volume'],
        muted=entry['muted'],
        overridden=overridden,
    )


def effective_app_route(prefs, app_id, *, name=''):
    """Return the effective route, volume, mute and override state for one programme."""
    prefs = desktop_preferences(prefs)
    cleaned = _safe_app_id(app_id)
    saved = prefs['app_routes'].get(cleaned) if cleaned else None
    # The capture bus uses Other apps until a programme has its own route.
    # Display that exact route so a fader or local mute never moves an app.
    effective = saved if saved is not None else prefs['other_apps']
    play_on, volume, muted = effective['play_on'], effective['volume'], effective['muted']
    label = _safe_label(name) or (saved['name'] if saved is not None else '') or cleaned
    destination = prefs['local_route'] if play_on == ROUTE_INHERIT else play_on
    local_muted = bool(saved and saved.get('local_muted'))
    overridden = saved is not None
    return dict(
        id=cleaned,
        name=label,
        play_on=play_on,
        destination=destination,
        inherited=play_on == ROUTE_INHERIT,
        volume=volume,
        muted=muted,
        local_muted=local_muted,
        overridden=overridden,
    )


def has_programme_routes(prefs):
    return bool(prefs.get('app_routes') or effective_other_apps_route(prefs)['overridden'])


def standalone_device_target(prefs):
    """Only an explicit local choice can start a device stream.

    A programme route needs its own capture bus. Never widen a saved exception
    to a device stream, even when the mixer controls are unavailable.
    """
    if (not feature_flags.AUDIO_SWITCH_ENABLED or prefs.get('local_muted')
            or has_programme_routes(prefs)):
        return ''
    return _peer_id(prefs.get('local_route'))


def standalone_send_targets(prefs, connected_peers=None, *, include_muted=False):
    """Desired destinations. Include silent routes only to retain existing playback consent."""
    if not feature_flags.audio_mixer_enabled():
        target = standalone_device_target(dict(prefs, local_muted=False) if include_muted else prefs)
        return {target} if target and (connected_peers is None or target in connected_peers) else set()
    prefs = desktop_preferences(prefs)
    targets = set()
    if include_muted or not prefs['local_muted']:
        local_dest = prefs['local_route']
        other = effective_other_apps_route(prefs)
        if (include_muted or not other['muted']) and _peer_id(other['destination']):
            targets.add(other['destination'])
        for entry in prefs['app_routes'].values():
            if not include_muted and entry['muted']:
                continue
            dest = local_dest if entry['play_on'] == ROUTE_INHERIT else entry['play_on']
            if _peer_id(dest):
                targets.add(dest)
    if connected_peers is not None:
        targets &= set(connected_peers)
    return targets


def standalone_receive_sources(prefs, peers):
    """Peer IDs set to play permanently on this computer, without Crossing."""
    if not feature_flags.AUDIO_SWITCH_ENABLED:
        return set()
    prefs = desktop_preferences(prefs)
    return {peer for peer in peers
            if _peer_id(peer) and effective_peer_route(prefs, peer)['play_on'] == ROUTE_LOCAL}


def audio_setup_changes(before, after, *, peer=None):
    """Request playback only for explicit destinations. A Follow visit has its own consent."""
    def targets(raw):
        prefs = runtime_preferences(raw)
        result = set()
        if not prefs['enabled']:
            return result
        if prefs['destination'] and prefs['capture_consent'] and not prefs['send_muted']:
            result.add((prefs['destination'], 'audio_receive'))
        mic = prefs.get('mic_destination') or (prefs.get('follow_input') and _peer_id(peer))
        if mic and prefs.get('mic_enabled') and not prefs.get('mic_muted'):
            result.add((mic, 'mic_playback'))
        if 'hear_controlled' in prefs:
            result.update((dest, 'audio_switch_receive') for dest in standalone_send_targets(prefs))
        return result

    previous, current = targets(before), targets(after)
    return tuple((dest, feature, (dest, feature) in current)
                 for dest, feature in sorted(previous ^ current))


def follow_receive_sources(prefs, peers):
    """Peer IDs set to play on this computer when following keyboard and mouse."""
    prefs = desktop_preferences(prefs)
    return {peer for peer in peers
            if _peer_id(peer) and effective_peer_route(prefs, peer)['play_on'] == ROUTE_FOLLOW}


def local_follows_input(prefs):
    """Whether this computer or any programme route follows keyboard and mouse."""
    prefs = desktop_preferences(prefs)
    if prefs['local_route'] == ROUTE_FOLLOW:
        return True
    if prefs['other_apps']['play_on'] == ROUTE_FOLLOW:
        return True
    return any(entry['play_on'] == ROUTE_FOLLOW for entry in prefs['app_routes'].values())


def peer_gain(prefs, peer_id):
    """Linear gain (0.0..1.0) applied to one paired computer's incoming mix."""
    route = effective_peer_route(prefs, peer_id)
    return 0.0 if route['muted'] else route['volume'] / float(VOLUME_MAX)


def local_gain(prefs):
    """Linear gain (0.0..1.0) applied to this computer's master mixer bus."""
    prefs = desktop_preferences(prefs)
    return 0.0 if prefs['local_muted'] else prefs['local_volume'] / float(VOLUME_MAX)


class OutputMix(NamedTuple):
    volume: int
    limit: int
    muted: bool
    only: str

    def silences(self, peer):
        return bool(self.only and self.only != peer)

    def source(self, prefs, peer):
        route = effective_peer_route(prefs, peer)
        return route['volume'] / VOLUME_MAX, route['muted'] or self.silences(peer)


def shared_here_muted(prefs, platform, *, following=False):
    """Ordinary Mac Follow already suppresses local playback. Keep that default until edited."""
    if 'mute_shared_here' in prefs:
        return prefs['mute_shared_here']
    return platform == 'macos' and following and not has_programme_routes(prefs)


def shared_here_volume(prefs):
    """The saved level of shared apps on this computer. It stays put while Mute here is on."""
    if not feature_flags.audio_local_level_enabled():
        return VOLUME_MAX
    return prefs.get('shared_here_volume', VOLUME_MAX)


def shared_here_edited(prefs):
    """Whether the user has chosen how shared apps play here, instead of the platform's default."""
    return 'mute_shared_here' in prefs or (
        feature_flags.audio_local_level_enabled() and 'shared_here_volume' in prefs)


def output_mix(prefs, *, endpoint=''):
    """Respect the physical device's ceiling even through System default or a missing output."""
    selected = prefs.get('output', '')
    history = prefs.get('output_levels', {})
    levels = history.get(selected, {})
    limit = levels.get('limit', VOLUME_MAX)
    if endpoint and endpoint != selected:
        limit = min(limit, history.get('', {}).get('limit', VOLUME_MAX),
                    *(entry.get('limit', VOLUME_MAX) for device, entry in history.items()
                      if same_device(device, endpoint)))
    return OutputMix(min(limit, levels.get('volume', VOLUME_MAX)), limit,
                     prefs.get('incoming_muted', False), prefs.get('listen_only', ''))


def set_output_mix(prefs, *, volume=None, limit=None, muted=None, only=None):
    prefs = desktop_preferences(prefs)
    if volume is not None or limit is not None:
        mix = output_mix(prefs)
        ceiling = _volume(limit, mix.limit)
        # Lowering the ceiling also lowers the saved level. Lifting it never turns the sound up.
        level = min(ceiling, _volume(volume, mix.volume))
        prefs['output_levels'][prefs['output']] = dict(volume=level, limit=ceiling)
    if muted is not None:
        prefs['incoming_muted'] = muted is True
    if only == '' or _peer_id(only):
        prefs['listen_only'] = only
    return desktop_preferences(prefs)


def set_output_device(prefs, device, *, current_limit=None):
    """A new output inherits the level in use, including a quieter fallback's limit."""
    prefs = desktop_preferences(prefs)
    if device != '' and not _safe_device_id(device):
        return prefs
    levels = prefs['output_levels']
    if device not in levels:
        previous = output_mix(prefs)
        limit = min(previous.limit, _volume(current_limit))
        if prefs['output'] in levels or limit < VOLUME_MAX:
            levels[device] = dict(volume=min(previous.volume, limit), limit=limit)
    return desktop_preferences(dict(prefs, output=device))


def set_local_route(prefs, target):
    prefs = desktop_preferences(prefs)
    return desktop_preferences(dict(prefs, local_route=_local_route(target), local_route_origin=ROUTE_CHOSEN))


def set_local_mix(prefs, *, volume=None, muted=None, mute_shared_here=None, shared_here_volume=None):
    prefs = desktop_preferences(prefs)
    updated = dict(prefs)
    if volume is not None:
        updated['local_volume'] = _volume(volume, prefs['local_volume'])
    if muted is not None:
        updated['local_muted'] = muted is True
    if mute_shared_here is not None:
        updated['mute_shared_here'] = mute_shared_here is True
    if shared_here_volume is not None:
        updated['shared_here_volume'] = _volume(shared_here_volume, prefs.get('shared_here_volume', VOLUME_MAX))
    return desktop_preferences(updated)


def set_peer_route(prefs, peer_id, *, play_on=None, volume=None, muted=None):
    prefs = desktop_preferences(prefs)
    peer = _peer_id(peer_id)
    if not peer:
        return prefs
    routes = {k: dict(v) for k, v in prefs['peer_routes'].items()}
    current = effective_peer_route(prefs, peer)
    if play_on is not None:
        current['play_on'] = _peer_play_on(play_on)
    elif 'play_on' not in routes.get(peer, {}) and not prefs['hear_controlled']:
        del current['play_on']
    if volume is not None:
        current['volume'] = _volume(volume, current['volume'])
    if muted is not None:
        current['muted'] = muted is True
    routes[peer] = current
    updated = dict(prefs, peer_routes=routes)
    if play_on == ROUTE_FOLLOW:
        updated['hear_controlled'] = True
    return desktop_preferences(updated)


def set_app_route(prefs, app_id, *, name=None, play_on=None, volume=None, muted=None, local_muted=None):
    prefs = desktop_preferences(prefs)
    cleaned = _safe_app_id(app_id)
    if not cleaned:
        return prefs
    routes = {k: dict(v) for k, v in prefs['app_routes'].items()}
    existing = routes.get(cleaned, dict(prefs['other_apps'], name=''))
    if name is not None:
        existing['name'] = _safe_label(name) or existing['name']
    if play_on is not None:
        existing['play_on'] = _app_play_on(play_on)
    if volume is not None:
        existing['volume'] = _volume(volume, existing['volume'])
    if muted is not None:
        existing['muted'] = muted is True
    if local_muted is not None:
        existing['local_muted'] = local_muted is True
    if not existing.get('local_muted') and all(existing[k] == v for k, v in prefs['other_apps'].items()):
        routes.pop(cleaned, None)
    else:
        routes[cleaned] = existing
    return desktop_preferences(dict(prefs, app_routes=routes))


def reset_app_route(prefs, app_id):
    prefs = desktop_preferences(prefs)
    cleaned = _safe_app_id(app_id)
    if not cleaned or cleaned not in prefs['app_routes']:
        return prefs
    routes = {k: dict(v) for k, v in prefs['app_routes'].items() if k != cleaned}
    return desktop_preferences(dict(prefs, app_routes=routes))


def set_other_apps_route(prefs, *, play_on=None, volume=None, muted=None):
    prefs = desktop_preferences(prefs)
    current = dict(prefs['other_apps'])
    if play_on is not None:
        current['play_on'] = _app_play_on(play_on)
    if volume is not None:
        current['volume'] = _volume(volume, current['volume'])
    if muted is not None:
        current['muted'] = muted is True
    return desktop_preferences(dict(prefs, other_apps=current))


def reset_other_apps_route(prefs):
    prefs = desktop_preferences(prefs)
    return desktop_preferences(dict(prefs, other_apps=dict(
        play_on=ROUTE_INHERIT, volume=VOLUME_MAX, muted=False)))


class UnavailableBackend:
    def snapshot(self):
        return dict(capture_available=False, playback_available=False,
                    permission='unavailable', route=None, outputs=())


class AudioProduct:
    """Fail-closed policy for the future native/control adapters, with one owner per stream.

    ``configure`` runs after settings, peer or device events. A native adapter must also
    stop its device IO immediately on loss; queued GUI refreshes cannot be a privacy
    boundary. ``start_*`` is called only by an authenticated control dispatcher, never
    by a UDP packet. It does not trust the saved per-source list as proof of pairing.
    """

    def __init__(self, backend=None, *, platform='macos', feature_enabled=None):
        self.backend = backend or UnavailableBackend()
        self.platform = platform
        self.feature_enabled = (feature_flags.AUDIO_FOLLOW_ENABLED if feature_enabled is None
                                else feature_enabled is True)
        self.lock = threading.RLock()
        self.settings = normalise(None)
        self.peers = set()
        self.streams = {}
        self.snapshot = {}
        self.status = platform_status(platform)
        self.waiting = False
        self.focused_peer = None
        self.automatic = None
        self.automatic_peers = set()
        self.sound_peers = set()
        self.standalone_peers = set()
        self.standalone_send_peers = set()
        self.standalone_receive_peers = set()
        self.setup_sources = set()
        self.setup_mic_sources = set()
        self.setup_switch_sources = set()
        self.setup_waiting = set()
        self._route = None
        self._have_route = False
        self._mic_route = None
        self._have_mic_route = False
        self._paused = False
        self._pause_reason = ''
        self._closed = False

    def configure(self, settings, peers):
        with self.lock:
            self.settings = runtime_preferences(settings)
            if self._closed or not self.feature_enabled or (
                    not self.settings['enabled'] and not self.automatic and not self.standalone_peers
                    and not self.setup_sources and not self.setup_mic_sources):
                self.peers = set()
                self._stop_all()
                self._update_status()
                return
            self.peers = {_peer_id(peer.get('id')) for peer in peers
                          if isinstance(peer, dict) and peer.get('connected') is True
                          and peer.get('in_use', True) is True
                          and peer.get('platform') not in ('ios', 'android')
                          and isinstance(peer.get('caps'), (list, tuple, set, frozenset))
                          and CAPABILITY in peer.get('caps', ())}
            self.peers.discard('')
            try:
                self.snapshot = self.backend.snapshot()
                if (not isinstance(self.snapshot, dict)
                        or not isinstance(self.snapshot.get('outputs'), (tuple, list))):
                    raise ValueError('invalid native device snapshot')
                # Playback uses the chosen output's explicit id, so other devices coming and going
                # (a TV asleep, a controller) cannot move audio; their loss is handled below.
                route = (self.settings['output'], self.settings['destination'])
            except Exception:
                self.snapshot = {}
                self._stop_all()
                self._pause('snapshot_invalid', exc_info=True)
                self.waiting = False
                self.status = tr('Audio stopped. Check your headphones and choose the output again.')
                return
            # Only a live stream needs an explicit Resume after its route changes. Idle changes,
            # including the saved settings that follow the defaults at every start, apply directly.
            playback_streams = [key for key in self.streams
                                if key[0] in ('send', 'receive')
                                and key[1] not in self.automatic_peers
                                and key[1] not in self.standalone_peers]
            if self._have_route and route != self._route and playback_streams:
                self._stop_all()
                self._pause('route_changed')
            self._route, self._have_route = route, True
            mic_route = (self.settings.get('mic_output', ''), self.settings.get('mic_destination', ''))
            mic_streams = [key for key in self.streams
                           if key[0] in ('mic_send', 'mic_receive')
                           and key[1] not in self.automatic_peers
                           and key[1] not in self.standalone_peers]
            if self._have_mic_route and mic_route != self._mic_route and mic_streams:
                for key in list(mic_streams):
                    if key in self.streams:
                        self._stop(key)
            self._mic_route, self._have_mic_route = mic_route, True
            device_lost = any(
                (direction == 'receive' and (peer in self.settings['sources'] or peer in self.setup_sources)
                 and (not self._output_ready(peer)
                 or self.snapshot.get('playback_available') is not True))
                or (direction == 'send' and (self.snapshot.get('capture_available') is not True
                    or self.snapshot.get('permission') != 'ready'))
                for direction, peer in self.streams
                if peer not in self.automatic_peers and peer not in self.standalone_peers)
            if device_lost:
                self._stop_all()
                self._pause('device_lost')
            for direction, peer in list(self.streams):
                if peer in self.automatic_peers or peer in self.standalone_peers:
                    continue
                if (direction == 'mic_receive' and (not self._mic_output_ready(peer)
                        or self.snapshot.get('mic_playback_available') is not True)):
                    self._stop((direction, peer))
                elif (direction == 'mic_send' and (self.snapshot.get('mic_capture_available') is not True
                        or self.snapshot.get('mic_permission') != 'ready')):
                    self._stop((direction, peer))
            for direction, peer in list(self.streams):
                if not self._allowed(direction, peer):
                    self._stop((direction, peer))
            self._update_status()

    def set_focused_peer(self, peer_id):
        """Record which peer currently holds input focus (None = this computer)."""
        if peer_id in (None, '', 'local'):
            target = None
        else:
            target = _peer_id(peer_id)
            if not target:
                return False
        with self.lock:
            if target == self.focused_peer:
                return False
            self.focused_peer = target
            if self.settings.get('follow_input', False):
                for key in list(self.streams):
                    if not self._allowed(*key):
                        self._stop(key)
                self._update_status()
            return True

    def windows_default_output(self, snapshot):
        return _safe_device_id(snapshot.get('default_output')) if self.platform == 'windows' else ''

    def manual_output(self, direction, peer):
        if direction == 'mic_receive':
            return self.settings.get('mic_output') or (
                self.automatic_output(direction) if peer in self.setup_mic_sources else '')
        chosen = self.settings['output']
        return (current_device(chosen, self.snapshot.get('outputs')) or chosen) if chosen else (
            self.automatic_output('receive') if peer in self.setup_sources else '')

    def _output_ready(self, peer=None):
        if not self.settings['output'] and peer in self.setup_sources:
            return bool(self.automatic_output('receive'))
        chosen = self.settings['output']
        return bool(chosen) and bool(self.windows_default_output(self.snapshot)
                                     or current_device(chosen, self.snapshot.get('outputs')))

    def _mic_output_ready(self, peer=None):
        chosen = self.settings.get('mic_output', '')
        if not chosen:
            return peer in self.setup_mic_sources and bool(self.automatic_output('mic_receive'))
        return any(device.get('id') == chosen and device.get('available') is True
                   for device in self.snapshot.get('mic_outputs', ()) if isinstance(device, dict))

    def _effective_mic_destination(self):
        explicit = self.settings.get('mic_destination', '')
        if explicit:
            return explicit
        if self.settings.get('follow_input', False) and self.focused_peer:
            return self.focused_peer
        return ''

    def automatic_output(self, direction):
        """Read a resolved endpoint from the adapter snapshot without changing manual settings."""
        return self.automatic_endpoint(direction, self.snapshot)

    def standalone_output(self, snapshot):
        """Keep a missing choice saved while using the adapter's physical default."""
        chosen = self.automatic_endpoint('receive', snapshot)
        if chosen or self.platform not in ('macos', 'windows'):
            return chosen
        return self._physical_default_output(snapshot)

    @staticmethod
    def _physical_default_output(snapshot):
        fallback = _safe_device_id(snapshot.get('default_output'))
        if fallback and any(row.get('id') == fallback and row.get('available') is True
                            and not row.get('virtual') for row in snapshot.get('outputs') or ()):
            return fallback
        return ''

    def local_automatic_fix(self, reason, snapshot):
        action, url, details, stale = 'retry', '', '', False
        if self.platform == 'macos' and reason in ('sound_permission_required', 'sound_permission_denied',
                                                     'mic_permission_required', 'mic_permission_denied'):
            mic = reason.startswith('mic_')
            stale = not mic and bool(snapshot.get('sound_permission_stale'))
            if stale:
                message = tr('macOS is holding an old permission for Beamer. Remove Beamer from Screen & System Audio Recording with the minus button, then add it again.')
                label = tr('Open Screen & System Audio Recording')
                action, url = 'open_url', 'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AudioCapture'
                details = tr('If macOS asks, quit and reopen Beamer after changing access.')
            else:
                message = (tr('Allow Beamer to use your microphone.') if mic
                           else tr('Allow system audio recording.'))
                if reason.endswith('_required'):
                    label = tr('Allow microphone') if mic else tr('Allow system audio')
                    action = 'request_permission'
                else:
                    label = tr('Open microphone settings') if mic else tr('Open privacy settings')
                    pane = 'Privacy_Microphone' if mic else 'Privacy_AudioCapture'
                    action, url = 'open_url', f'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?{pane}'
                    details = tr('If macOS asks, quit and reopen Beamer after changing access.')
        elif self.platform == 'macos' and reason in ('mic_missing', 'output_missing', 'unsafe_sound_capture'):
            message = {
                'mic_missing': tr('Choose a microphone in Sound settings.'),
                'output_missing': tr('Sound can’t play because no speakers or headphones are connected. Connect speakers or headphones.'),
                'unsafe_sound_capture': tr('Choose speakers or output-only headphones.'),
            }[reason]
            label, action, url = tr('Open sound settings'), 'open_url', 'x-apple.systempreferences:com.apple.Sound-Settings.extension'
        elif self.platform == 'macos' and reason == 'virtual_mic_missing':
            message = tr('This computer needs a virtual microphone.')
            label, action, url = tr('Get BlackHole'), 'open_url', 'https://existential.audio/blackhole/'
        elif self.platform == 'macos' and reason == 'mic_entitlement':
            message = tr('Update Beamer to fix microphone access.')
            label, action, url = tr('View update'), 'open_url', 'https://kalkmancode.co.uk/beamer'
        elif self.platform == 'windows' and reason == 'virtual_mic_missing':
            message = tr('This computer needs a virtual microphone.')
            label, action, url = tr('Get VB-CABLE'), 'open_url', 'https://vb-audio.com/Cable/'
        elif self.platform == 'windows' and reason == 'mic_permission_denied':
            message = tr('Allow Beamer to use your microphone.')
            label, action, url = tr('Open microphone settings'), 'open_url', 'ms-settings:privacy-microphone'
            details = tr('Turn on microphone access and allow desktop apps to use your microphone.')
        elif self.platform == 'linux' and reason == 'pipewire_access':
            message = tr('Beamer needs PipeWire access.')
            label, action = tr('View Linux audio setup'), 'show_info'
            problem = snapshot.get('pipewire_problem')
            if snapshot.get('pipewire_package') == 'flatpak':
                if problem == 'tools':
                    details = tr('Update the Beamer Flatpak to restore its PipeWire tools.')
                else:
                    details = tr('Start PipeWire and WirePlumber on the host and allow the Beamer Flatpak to access xdg-run/pipewire-0. Reopen Beamer after changing Flatpak permissions.')
            elif problem == 'tools':
                details = tr('Install the PipeWire tools (pw-dump, pw-record and pw-play) and WirePlumber using your distribution’s package manager.')
            elif problem == 'socket':
                details = tr('Start PipeWire and WirePlumber in your desktop session to make the PipeWire socket available.')
            else:
                details = tr('Check that your desktop session can read the PipeWire graph with pw-dump and that WirePlumber is running.')
        elif self.platform == 'windows' and reason in ('mic_missing', 'output_missing'):
            message = (tr('Choose a microphone in Sound settings.') if reason == 'mic_missing'
                       else tr('Sound can’t play because no speakers or headphones are connected. Connect speakers or headphones.'))
            label, action, url = tr('Open sound settings'), 'open_url', 'ms-settings:sound'
        elif reason in ('worker_failed', 'backend_unavailable') and self.platform in ('macos', 'windows', 'linux'):
            message, label = tr('Beamer couldn’t start audio.'), tr('Try again')
        else:
            return None
        result = dict(action=action, label=label, message=message, details=details, url=url)
        if stale:
            result['stale'] = True
        return result

    def automatic_endpoint(self, direction, snapshot):
        if 'hear_controlled' in self.settings:
            selected = {'receive': ('output', 'outputs'),
                        'mic_send': ('mic_input', 'mic_inputs')}.get(direction)
            if selected and (device := self.settings.get(selected[0])):
                rows = [row for row in snapshot.get(selected[1]) or () if not row.get('virtual')]
                if current := current_device(device, rows):
                    return current
                # Windows Audio Follow can use the current physical default without
                # overwriting the saved output or substituting a different microphone.
                if direction == 'receive' and self.platform == 'windows':
                    return self._physical_default_output(snapshot)
                return ''
        field = {'send': 'sound_capture_endpoint', 'receive': 'default_output',
                 'mic_send': 'default_mic', 'mic_receive': 'virtual_mic_output'}[direction]
        return _safe_device_id(snapshot.get(field))

    def _asks_for_sound(self, peer, settings):
        return ('hear_controlled' in settings and local_route_undecided(settings)
                and (settings.get('local_route') == ROUTE_FOLLOW or peer in self.standalone_peers))

    def visit_preferences(self, peer, settings):
        if self.automatic != (peer, 'controlled') or not self._asks_for_sound(peer, settings):
            return settings
        return dict(settings, local_route=ROUTE_FOLLOW if peer in self.sound_peers else ROUTE_LOCAL)

    def _visit_send_blocker(self, peer):
        if peer not in self.standalone_peers and not self._asks_for_sound(peer, self.settings):
            return ''
        if local_follows_input(self.visit_preferences(peer, self.settings)):
            return ''
        if self.settings.get('local_route') == peer:
            return 'muted'
        return 'approval_required' if self.settings.get('local_route') == ROUTE_FOLLOW else 'play_on_here'

    def automatic_blocker(self, direction, peer):
        role = 'controller' if direction in ('receive', 'mic_send') else 'controlled'
        if self.automatic != (peer, role):
            return 'approval_required'
        if self._closed or not self.feature_enabled or peer not in self.peers:
            return 'unsupported'
        if 'hear_controlled' in self.settings:
            if direction == 'receive':
                route = effective_peer_route(self.settings, peer)
                if (not self.settings['hear_controlled'] or route['muted']
                        or route['play_on'] != ROUTE_FOLLOW):
                    return 'muted'
            if direction == 'send':
                if self.settings.get('local_muted', False):
                    return 'muted'
                if self.snapshot.get('sound_limit') == 'windows_11_required':
                    return 'windows_11_required'
                if blocker := self._visit_send_blocker(peer):
                    return blocker
            if direction == 'mic_send' and not self.settings.get('mic_enabled', False):
                return 'muted'
        mute = {'send': 'send_muted', 'mic_send': 'mic_muted'}.get(direction, 'playback_muted')
        if self.settings.get(mute, False):
            return 'muted'
        snapshot = self.snapshot
        if direction == 'send' and snapshot.get('sound_limit') == 'windows_11_required':
            return 'windows_11_required'
        if self._paused:
            return 'paused'
        platform_blocker = snapshot.get('automatic_blockers', {}).get(direction)
        if platform_blocker in ('pipewire_access', 'unsafe_sound_capture', 'backend_unavailable'):
            return platform_blocker
        if direction == 'send':
            available = snapshot.get('automatic_capture_available', snapshot.get('capture_available'))
            permission = snapshot.get('automatic_permission', snapshot.get('permission'))
            prefix, missing = 'sound', 'backend_unavailable'
        elif direction == 'mic_send':
            available, permission = snapshot.get('mic_capture_available'), snapshot.get('mic_permission')
            prefix, missing = 'mic', 'mic_missing'
        elif direction == 'mic_receive':
            available, permission = snapshot.get('mic_playback_available'), 'ready'
            missing = 'virtual_mic_missing'
        else:
            available, permission = snapshot.get('playback_available'), 'ready'
            missing = 'output_missing'
        if not self.automatic_endpoint(direction, snapshot):
            return missing
        if direction == 'mic_send' and platform_blocker == 'mic_entitlement':
            return platform_blocker
        if direction == 'receive' and snapshot.get('playback_permission') == 'denied':
            return 'playback_permission_denied'
        if permission != 'ready':
            status = {'not_determined': 'required', 'denied': 'denied'}.get(permission, 'unavailable')
            return f'{prefix}_permission_{status}'
        if available is not True:
            return 'backend_unavailable'
        return ''

    def _automatic_allowed(self, direction, peer):
        return not self.automatic_blocker(direction, peer)

    def standalone_blocker(self, direction, peer):
        """Return the first actionable blocker for a standalone switch route, or ''."""
        if (not feature_flags.AUDIO_SWITCH_ENABLED or self._closed
                or not self.feature_enabled or peer not in self.peers):
            return 'unsupported'
        if peer not in self.standalone_peers:
            return 'approval_required'
        if direction == 'send' and (peer not in self.standalone_send_peers
                                    or peer not in standalone_send_targets(self.settings)):
            return 'muted'
        if direction == 'receive' and peer not in self.standalone_receive_peers:
            return 'muted'
        if direction == 'send' and self.settings.get('local_muted', False):
            return 'muted'
        if direction == 'receive':
            route = effective_peer_route(self.settings, peer)
            if (route['muted'] or self.settings['playback_muted']
                    or (route['play_on'] != ROUTE_LOCAL and peer not in self.setup_switch_sources)):
                return 'muted'
        if direction == 'mic_send' and not self.settings.get('mic_enabled', False):
            return 'muted'
        snapshot = self.snapshot
        if direction == 'send' and snapshot.get('sound_limit') == 'windows_11_required':
            return 'windows_11_required'
        if self._paused:
            return 'paused'
        platform_blocker = snapshot.get('automatic_blockers', {}).get(direction)
        by_programme = (direction == 'send' and self.platform == 'linux' and feature_flags.audio_mixer_enabled()
                        and bool(snapshot.get('supports_per_app_routing'))
                        and bool(snapshot.get('supports_other_apps_exclusion')))
        if by_programme and platform_blocker == 'unsafe_sound_capture':
            platform_blocker = None
        if platform_blocker in ('pipewire_access', 'unsafe_sound_capture', 'backend_unavailable'):
            # When macOS supports tap-only clocking for standalone switch routes, duplex headsets
            # do not expose physical microphone inputs to the tap IOProc.
            if not (direction == 'send' and platform_blocker == 'unsafe_sound_capture'
                    and snapshot.get('tap_only_clock_available') is True):
                return platform_blocker
        if direction == 'send':
            available = snapshot.get('automatic_capture_available', snapshot.get('capture_available'))
            permission = snapshot.get('automatic_permission', snapshot.get('permission'))
            prefix, missing = 'sound', 'backend_unavailable'
            if (any(key[0] == 'receive' for key in self.streams)
                    and snapshot.get('supports_duplex_all_apps', True) is False):
                return 'unsafe_sound_capture'
        elif direction == 'mic_send':
            available, permission = snapshot.get('mic_capture_available'), snapshot.get('mic_permission')
            prefix, missing = 'mic', 'mic_missing'
        elif direction == 'mic_receive':
            available, permission = snapshot.get('mic_playback_available'), 'ready'
            missing = 'virtual_mic_missing'
        else:
            available, permission = snapshot.get('playback_available'), 'ready'
            missing = 'output_missing'
            if (any(key[0] == 'send' for key in self.streams)
                    and snapshot.get('supports_duplex_all_apps', True) is False):
                return 'unsafe_sound_capture'
        if direction == 'send' and snapshot.get('tap_only_clock_available') is True:
            endpoint = self.automatic_endpoint(direction, snapshot) or 'tap-only'
        elif by_programme:
            endpoint = self.automatic_endpoint(direction, snapshot) or 'programmes'
        elif direction == 'receive':
            endpoint = self.standalone_output(snapshot)
        else:
            endpoint = self.automatic_endpoint(direction, snapshot)
        if not endpoint:
            return missing
        if direction == 'mic_send' and platform_blocker == 'mic_entitlement':
            return platform_blocker
        if direction == 'receive' and snapshot.get('playback_permission') == 'denied':
            return 'playback_permission_denied'
        if permission != 'ready':
            status = {'not_determined': 'required', 'denied': 'denied'}.get(permission, 'unavailable')
            return f'{prefix}_permission_{status}'
        if available is not True:
            return 'backend_unavailable'
        return ''

    def _standalone_allowed(self, direction, peer):
        return not self.standalone_blocker(direction, peer)

    def _allowed(self, direction, peer):
        if self._closed or not self.feature_enabled or self._paused or peer not in self.peers:
            return False
        if peer in self.standalone_peers and (
                (direction == 'send' and peer in self.standalone_send_peers)
                or (direction == 'receive' and peer in self.standalone_receive_peers)):
            return self._standalone_allowed(direction, peer)
        if peer in self.automatic_peers:
            return self._automatic_allowed(direction, peer)
        if peer in self.standalone_peers:
            return False
        setup = ((direction == 'receive' and peer in self.setup_sources)
                 or (direction == 'mic_receive' and peer in self.setup_mic_sources))
        if (not self.settings['enabled'] and not setup) or (direction, peer) in self.setup_waiting:
            return False
        follow_input = self.settings.get('follow_input', False)
        full_duplex = self.settings.get('full_duplex', False)
        if direction == 'send':
            if follow_input and self.focused_peer is not None:
                return False
            return (not self.settings['send_muted']
                    and self.settings['capture_consent'] and self.settings['destination'] == peer
                    and self.snapshot.get('capture_available') is True
                    and self.snapshot.get('permission') == 'ready'
                    and (full_duplex or not any(key[0] == 'receive' for key in self.streams)))
        if direction == 'receive':
            if follow_input and self.focused_peer != peer:
                return False
            return (not self.settings['playback_muted']
                    and (setup or peer in self.settings['sources']) and self._output_ready(peer)
                    and self.snapshot.get('playback_available') is True
                    and (full_duplex or not any(key[0] == 'send' for key in self.streams)))
        if direction == 'mic_send':
            return (self.settings.get('mic_enabled', False)
                    and not self.settings.get('mic_muted', False)
                    and self._effective_mic_destination() == peer
                    and self.snapshot.get('mic_capture_available') is True
                    and self.snapshot.get('mic_permission') == 'ready')
        if direction == 'mic_receive':
            return (not self.settings['playback_muted']
                    and (setup or peer in self.settings.get('mic_sources', ()))
                    and self._mic_output_ready(peer)
                    and self.snapshot.get('mic_playback_available') is True)
        return False

    def start_send(self, peer):
        return self._start('send', peer)

    def start_receive(self, peer):
        return self._start('receive', peer)

    def start_mic_send(self, peer):
        return self._start('mic_send', peer)

    def start_mic_receive(self, peer):
        return self._start('mic_receive', peer)

    def _start(self, direction, peer):
        with self.lock:
            key = (direction, peer)
            if key in self.streams or not self._allowed(direction, peer):
                return False
            try:
                if direction == 'send':
                    stream = self.backend.start_send(peer)
                elif direction == 'receive':
                    output = (self.standalone_output(self.snapshot) if peer in self.standalone_receive_peers else
                              self.automatic_output(direction)
                              if peer in self.automatic_peers or peer in self.standalone_peers
                              else self.manual_output(direction, peer))
                    stream = self.backend.start_receive(peer, output)
                elif direction == 'mic_send':
                    stream = self.backend.start_mic_send(peer)
                elif direction == 'mic_receive':
                    output = (self.automatic_output(direction)
                              if peer in self.automatic_peers or peer in self.standalone_peers
                              else self.manual_output(direction, peer))
                    stream = self.backend.start_mic_receive(peer, output)
                else:
                    return False
                self.streams[key] = stream
            except Exception:
                if direction in ('mic_send', 'mic_receive'):
                    self.status = tr('Microphone audio stopped. Check your microphone and virtual device settings.')
                    return False
                self._stop_all()
                self._pause(f'start_{direction}_failed', exc_info=True)
                self.waiting = False
                self.status = tr('Audio stopped. Check your headphones and choose the output again.')
                return False
            self._update_status()
            return True

    def request_mic_permission(self, *, confirmed=False):
        with self.lock:
            if (not confirmed or self._closed or not self.feature_enabled
                    or not self.settings['enabled'] or not self.settings.get('mic_enabled', False)
                    or self.snapshot.get('mic_capture_available') is not True):
                return False
            request_mic = getattr(self.backend, 'request_mic_permission', None)
            if request_mic is None:
                return False
            try:
                granted = request_mic() == 'ready'
            except Exception:
                granted = False
            if not granted:
                self.snapshot['mic_permission'] = 'denied'
                for key in list(self.streams):
                    if key[0] == 'mic_send':
                        self._stop(key)
                self.status = tr('Microphone permission was not granted. Microphone sharing is stopped.')
            return granted

    def request_capture_permission(self, *, confirmed=False):
        with self.lock:
            if (not confirmed or self._closed or not self.feature_enabled
                    or not self.settings['enabled'] or not self.settings['capture_consent']
                    or self.snapshot.get('capture_available') is not True):
                return False
            try:
                granted = self.backend.request_permission() == 'ready'
            except Exception:
                granted = False
            if not granted:
                self.snapshot['permission'] = 'denied'
                self._stop_all()
                self.status = tr('System audio permission was not granted. Audio sharing is stopped.')
            # A later device/permission snapshot, not this return value, authorises capture.
            return granted

    def _pause(self, reason, *, exc_info=False):
        if not self._paused:
            LOGGER.warning('Audio paused: %s', reason, exc_info=exc_info)
        self._set_paused(reason)

    def _set_paused(self, reason):
        if not self._paused or not _recoverable(reason):
            self._pause_reason = reason
        self._paused = True

    @property
    def recoverable_pause(self):
        reason = self._pause_reason if self._paused else ''
        return reason if _recoverable(reason) else ''

    def resume(self):
        with self.lock:
            if not self._closed:
                was_paused = self._paused
                self._paused = False
                self._pause_reason = ''
                self._update_status()
                if was_paused:
                    LOGGER.info('Audio resumed')

    def _stop(self, key):
        stream = self.streams.pop(key)
        try:
            stream.channel.revoke()
        except Exception:
            self.status = tr("Audio stopped. Restart Beamer before sharing again.")
        finally:
            try:
                stream.close()
            except Exception:
                self.status = tr('Audio stopped. The output device is unavailable.')

    def _stop_all(self):
        for key in list(self.streams):
            self._stop(key)

    def _update_status(self):
        # True only when nothing on this computer stops sending, so a reason the service holds
        # for its destination may stand in for the plain waiting line.
        self.waiting = False
        if self._closed or not self.feature_enabled or (not self.settings['enabled'] and not self.streams):
            self.status = tr('Audio forwarding is off.')
        elif not (self.snapshot.get('capture_available') or self.snapshot.get('playback_available')):
            self.status = platform_status(self.platform)
        elif self.settings['send_muted'] and self.settings['playback_muted']:
            self.status = tr('Audio is muted. All audio streams are stopped.')
        elif self._paused:
            self.status = tr('The audio route changed. Choose your headphones again and resume audio.')
        elif self.streams:
            self.status = tr(_ACTIVE_STATUS)
        elif self.settings['send_muted']:
            self.status = tr('Sending is muted. Audio from allowed computers can still play here.')
        elif self.settings['playback_muted']:
            self.status = tr('Incoming audio is muted. This computer can still send audio.')
        elif (self.settings.get('follow_input', False) and self.focused_peer is None
              and self.settings['sources'] and self._output_ready() and not self.settings['destination']):
            self.status = tr('Follow input is on. Audio will switch when input moves to an allowed computer.')
        elif (self.settings.get('follow_input', False) and self.focused_peer is not None
              and self.settings['destination'] and not self.settings['sources']):
            self.status = tr('Follow input is on. Sending pauses while another computer has input.')
        elif self.settings['destination']:
            if self.settings['destination'] not in self.peers:
                self.status = tr('The audio destination is not connected or does not support audio. Reconnect it and resume audio.')
            elif self.snapshot.get('capture_available') is not True:
                self.status = tr('Sending selected app audio is unavailable on this computer in this build.')
            elif not self.settings['capture_consent']:
                self.status = tr('In Audio, choose where this computer’s sound plays under Play on.')
            elif self.snapshot.get('permission') == 'denied':
                self.status = tr('System audio permission was not granted. Allow audio recording, then try again in Audio.')
            elif self.snapshot.get('permission') != 'ready':
                self.status = tr('Choose an app under App to share in Audio. You must allow it again after Beamer restarts.')
            elif (self.settings['sources'] and self.snapshot.get('playback_available') is True
                    and not self._output_ready()):
                # Both directions are set up here; receiving still lacks its output.
                self.status = tr('Audio is stopped. Waiting for the destination to accept audio. To receive audio here, choose an Output device.')
                self.waiting = True
            else:
                self.status = tr('Audio is stopped. Waiting for the destination to accept audio.')
                self.waiting = True
        elif self.settings['sources'] and self.snapshot.get('playback_available') is not True:
            self.status = tr('Receiving audio is unavailable on this computer in this build. This computer can only send selected app audio.')
        elif self.settings['capture_consent'] and not self.settings['sources']:
            self.status = tr('Choose a paired computer under Play on in Audio.')
        elif not self._output_ready():
            self.status = (tr('Choose an output') if self.windows_default_output(self.snapshot)
                           else tr(_OUTPUT_PROMPT))
        else:
            self.status = tr('Audio is stopped. Waiting for an allowed source or destination.')

    def close(self):
        with self.lock:
            self._closed = True
            self._stop_all()
            self._update_status()
