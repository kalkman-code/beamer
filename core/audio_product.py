"""Local audio consent and stream ownership. Importing this module never captures sound.

Native adapters must return fresh, authenticated stream handles, with ``channel.revoke``
and a bounded ``close`` that discards queued PCM and stops the native worker. No adapter
is installed by default: the standalone capture probes are not desktop services.
"""

import base64
import threading
from typing import NamedTuple

from core import feature_flags
from core.audio_apps import ALL_APPS
from core.i18n import N_, tr


CAPABILITY = 'audio_follow_v1'
REFUSAL_CAPABILITY = 'audio_refusal_v1'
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
    return result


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
    ))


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
        self._route = None
        self._have_route = False
        self._mic_route = None
        self._have_mic_route = False
        self._paused = False
        self._closed = False

    def configure(self, settings, peers):
        with self.lock:
            self.settings = normalise(settings)
            if self._closed or not self.feature_enabled or (not self.settings['enabled'] and not self.automatic):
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
                self._paused = True
                self.waiting = False
                self.status = tr('Audio stopped. Check your headphones and choose the output again.')
                return
            # Only a live stream needs an explicit Resume after its route changes. Idle changes,
            # including the saved settings that follow the defaults at every start, apply directly.
            playback_streams = [key for key in self.streams
                                if key[0] in ('send', 'receive') and key[1] not in self.automatic_peers]
            if self._have_route and route != self._route and playback_streams:
                self._stop_all()
                self._paused = True
            self._route, self._have_route = route, True
            mic_route = (self.settings.get('mic_output', ''), self.settings.get('mic_destination', ''))
            mic_streams = [key for key in self.streams
                           if key[0] in ('mic_send', 'mic_receive') and key[1] not in self.automatic_peers]
            if self._have_mic_route and mic_route != self._mic_route and mic_streams:
                for key in list(mic_streams):
                    if key in self.streams:
                        self._stop(key)
            self._mic_route, self._have_mic_route = mic_route, True
            device_lost = any(
                (direction == 'receive' and (not self._output_ready()
                 or self.snapshot.get('playback_available') is not True))
                or (direction == 'send' and (self.snapshot.get('capture_available') is not True
                    or self.snapshot.get('permission') != 'ready'))
                for direction, peer in self.streams if peer not in self.automatic_peers)
            if device_lost:
                self._stop_all()
                self._paused = True
            for direction, peer in list(self.streams):
                if peer in self.automatic_peers:
                    continue
                if (direction == 'mic_receive' and (not self._mic_output_ready()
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

    def _output_ready(self):
        chosen = self.settings['output']
        return bool(chosen) and (bool(self.windows_default_output(self.snapshot)) or any(
            device.get('id') == chosen and device.get('available') is True
            for device in self.snapshot.get('outputs', ()) if isinstance(device, dict)))

    def _mic_output_ready(self):
        chosen = self.settings.get('mic_output', '')
        if not chosen:
            return False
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

    def local_automatic_fix(self, reason, snapshot):
        action, url, details = 'retry', '', ''
        if self.platform == 'macos' and reason in ('sound_permission_required', 'sound_permission_denied',
                                                     'mic_permission_required', 'mic_permission_denied'):
            mic = reason.startswith('mic_')
            message = (tr('Allow Beamer to use your microphone.') if mic
                       else tr('Allow system audio recording.'))
            if reason.endswith('_required'):
                label = tr('Allow microphone') if mic else tr('Allow system audio')
                action = 'request_permission'
            else:
                label = tr('Open Microphone Settings') if mic else tr('Open Privacy Settings')
                pane = 'Privacy_Microphone' if mic else 'Privacy_AudioCapture'
                action, url = 'open_url', f'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?{pane}'
                details = tr('If macOS asks, quit and reopen Beamer after changing access.')
        elif self.platform == 'macos' and reason in ('mic_missing', 'output_missing', 'unsafe_sound_capture'):
            message = {
                'mic_missing': tr('Choose a microphone in Sound settings.'),
                'output_missing': tr('Connect speakers or headphones.'),
                'unsafe_sound_capture': tr('Choose speakers or output-only headphones.'),
            }[reason]
            label, action, url = tr('Open Sound Settings'), 'open_url', 'x-apple.systempreferences:com.apple.Sound-Settings.extension'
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
            label, action, url = tr('Open Microphone Settings'), 'open_url', 'ms-settings:privacy-microphone'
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
                       else tr('Connect speakers or headphones.'))
            label, action, url = tr('Open Sound Settings'), 'open_url', 'ms-settings:sound'
        elif reason in ('worker_failed', 'backend_unavailable') and self.platform in ('macos', 'windows', 'linux'):
            message, label = tr('Beamer couldn’t start audio.'), tr('Try again')
        else:
            return None
        return dict(action=action, label=label, message=message, details=details, url=url)

    def automatic_endpoint(self, direction, snapshot):
        if 'hear_controlled' in self.settings:
            selected = {'receive': ('output', 'outputs'),
                        'mic_send': ('mic_input', 'mic_inputs')}.get(direction)
            if selected and (device := self.settings.get(selected[0])):
                if any(row.get('id') == device and row.get('available') is True
                       and not row.get('virtual') for row in (snapshot.get(selected[1]) or ())):
                    return device
                return ''
        field = {'send': 'sound_capture_endpoint', 'receive': 'default_output',
                 'mic_send': 'default_mic', 'mic_receive': 'virtual_mic_output'}[direction]
        return _safe_device_id(snapshot.get(field))

    def automatic_blocker(self, direction, peer):
        role = 'controller' if direction in ('receive', 'mic_send') else 'controlled'
        if self.automatic != (peer, role):
            return 'approval_required'
        if self._closed or not self.feature_enabled or peer not in self.peers:
            return 'unsupported'
        if 'hear_controlled' in self.settings:
            if direction == 'receive' and not self.settings['hear_controlled']:
                return 'muted'
            if direction == 'mic_send' and not self.settings.get('mic_enabled', False):
                return 'muted'
        mute = {'send': 'send_muted', 'mic_send': 'mic_muted'}.get(direction, 'playback_muted')
        if self.settings.get(mute, False):
            return 'muted'
        if self._paused:
            return 'paused'
        snapshot = self.snapshot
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

    def _allowed(self, direction, peer):
        if self._closed or not self.feature_enabled or self._paused or peer not in self.peers:
            return False
        if peer in self.automatic_peers:
            return self._automatic_allowed(direction, peer)
        if not self.settings['enabled']:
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
                    and peer in self.settings['sources'] and self._output_ready()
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
                    and peer in self.settings.get('mic_sources', ())
                    and self._mic_output_ready()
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
                    output = (self.automatic_output(direction) if peer in self.automatic_peers
                              else self.settings['output'])
                    stream = self.backend.start_receive(peer, output)
                elif direction == 'mic_send':
                    stream = self.backend.start_mic_send(peer)
                elif direction == 'mic_receive':
                    output = (self.automatic_output(direction) if peer in self.automatic_peers
                              else self.settings.get('mic_output', ''))
                    stream = self.backend.start_mic_receive(peer, output)
                else:
                    return False
                self.streams[key] = stream
            except Exception:
                if direction in ('mic_send', 'mic_receive'):
                    self.status = tr('Microphone audio stopped. Check your microphone and virtual device settings.')
                    return False
                self._stop_all()
                self._paused = True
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

    def resume(self):
        with self.lock:
            if not self._closed:
                self._paused = False
                self._update_status()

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
        if self._closed or not self.feature_enabled or not self.settings['enabled']:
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
                self.status = tr('Allow this computer to send audio, then choose an app and select Allow app audio.')
            elif self.snapshot.get('permission') == 'denied':
                self.status = tr('System audio permission was not granted. Allow audio recording, then select Allow app audio again.')
            elif self.snapshot.get('permission') != 'ready':
                self.status = tr('Choose an app and select Allow app audio. App authorisation must be renewed after Beamer restarts.')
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
            self.status = tr('Choose a paired computer in Destination computer, then allow app audio.')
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
