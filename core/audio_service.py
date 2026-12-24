"""Opt-in desktop audio control. Attachment is made only after link admission.

UDP never authorises capture. Native starts run on a bounded control queue, away
from the keyboard reader. Epoch renewal keeps the same authorised native workers.
"""

from dataclasses import dataclass, field
import inspect
import json
import logging
import os
import queue
import socket
import sys
import threading
import time
import weakref

from core import feature_flags, peerlist, protocol
from core.audio_apps import ALL_APPS, app_sources
from core.audio_devices import current_device, same_device, without_frames
from core.audio_approval import AudioApprovals
from core.audio_mutes import SpeakerMutes
from core.audio_product import (
    AudioProduct,
    CAPABILITY,
    LOCAL_FULL,
    LOCAL_SILENT,
    REFUSAL_CAPABILITY,
    ROUTE_FOLLOW,
    ROUTE_LOCAL,
    ROUTE_PEER,
    SWITCH_FIELDS,
    SWITCH_CAPABILITY,
    UnavailableBackend,
    _peer_id,
    desktop_preferences,
    effective_peer_route,
    has_programme_routes,
    local_gain,
    local_route_undecided,
    normalise,
    output_mix,
    runtime_preferences,
    shared_here_edited,
    standalone_device_target,
    standalone_send_targets,
    standalone_receive_sources,
)
from core.audio_macos import UnsupportedTapFormatError, is_unsupported_tap_format_error
from core.audio_programmes import CAPTURE_FIELDS, ProgrammeCapture
from core.audio_runtime import PlaybackHub, SendStream
from core.audio_status_copy import BLOCKER_COPY, SYSTEM_LIMIT_COPY, route_problem
from core.audio_codec import library_path
from core.audio_wire import (STREAM_KIND_MIC, STREAM_KIND_PLAYBACK, endpoint,
                             make_stream_id, stream_kind)
from core.i18n import CONSENT_SECONDS, N_, tr

LOGGER = logging.getLogger(__name__)
DROP_TRACE_INTERVAL = 60.0
SEND_DROP_COUNTERS = ('dropped', 'bus_queue_drops', 'programme_queue_drops')

AUTOMATIC_DIRECTIONS = {'controller': {'sound': 'receive', 'mic': 'mic_send'},
                        'controlled': {'sound': 'send', 'mic': 'mic_receive'}}

CONTROL_TYPES = protocol.AUDIO_CONTROL_TYPES
OFFER_SECONDS = 6.0
RENEW_SECONDS = 45.
RECOVERY_DELAYS = (.5, 1., 2., 4., 8., 15., 30.)
RECOVERY_SETTLED_SECONDS = 10.
RECOVERY_QUIET_ATTEMPTS = 3
RECOVERABLE_HOLDS = frozenset(('worker_failed', 'sound_timeout', 'connection_timeout'))
PERMISSION_HOLDS = (('send', 'automatic_permission', 'sound_permission_denied'),
                    ('mic_send', 'mic_permission', 'mic_permission_denied'))
PROBLEM_NOTICE_SECONDS = 5.
RENEW_TYPES = frozenset(('audio_renew', 'audio_renew_accept'))
LISTENER_HOLD = N_('Receiving stopped. To listen again, select Resume audio on the sending computer.')
OUTPUT_LISTENER_HOLD = 'audio_output_unavailable_hold'
REFUSAL_STATUS = {
    'routing_off': N_('Sound is off on the destination computer. Check its Audio page, then select Resume audio here.'),
    'source_denied': N_('The destination computer does not allow audio from this computer. Allow it on the destination Audio page, then select Resume audio here.'),
    'muted': N_('Incoming audio is muted on the destination computer. Unmute it there, then select Resume audio here.'),
    'paused': N_('Audio is paused on the destination computer. Resume audio there, then select Resume audio here.'),
    'output_not_selected': N_('The destination computer cannot play audio because no output is selected. Choose an output there, then select Resume audio here.'),
    'output_unavailable': N_('The destination computer cannot play audio because its saved output is unavailable. Choose an output there. If Resume audio is shown there, select it first. Then select Resume audio here.'),
    'platform_unavailable': N_('This build cannot play audio on the destination computer. Choose another destination, then select Resume audio here.'),
    'permission_denied': N_('The destination computer cannot access audio playback. Review its audio permissions and select Resume audio there, then select Resume audio here.'),
    'device_unavailable': N_('The destination computer could not open its audio output. Choose an available output and select Resume audio there, then select Resume audio here.'),
    'busy': N_('The destination computer is sending audio and cannot receive at the same time. Stop sending there, then select Resume audio here.'),
}
REFUSAL_CODE_BY_STATUS = {status: code for code, status in REFUSAL_STATUS.items()}
GENERIC_REFUSAL_STATUS = N_('The destination computer did not accept audio. Check its Audio page, then select Resume audio here.')
OUTPUT_FALLBACK_STATUS = N_('{device} is unavailable. Audio is playing through the default output, {fallback}.')
OUTPUT_OPEN_FAILED = N_('Could not open audio output {device}. Check the device, then select Resume audio.')
OUTPUT_LOST_STATUS = N_('The saved Output device is unavailable. Choose an available output here. Audio will restart when the sending computer resumes.')
OUTPUT_LOST_PAUSED_STATUS = N_('The saved Output device is unavailable. Choose an available output here, then select Resume audio here.')
OUTPUT_UNAVAILABLE_REFUSAL = N_('Audio from this computer was refused because the saved Output device is unavailable. Choose an available output here.')
FLATPAK_AUDIO_UNAVAILABLE = N_('Audio sharing is unavailable in Flatpak. Access to the selected PipeWire source is not set up.')


@dataclass
class Attachment:
    session: object
    peer: str
    host: str
    post: object
    local_host: str = ''
    peer_caps: frozenset = field(default_factory=frozenset)
    streams: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    seen: set = field(default_factory=set)
    sequence: int = 0
    received: int = 0
    credit: float = 10
    updated: float = field(default_factory=time.monotonic)
    status_credit: float = 10
    status_updated: float = field(default_factory=time.monotonic)
    handles: dict = field(default_factory=dict)
    cancelled: set = field(default_factory=set)
    renewing: dict = field(default_factory=dict)
    # A refused or failed send to this peer waits for Resume. Only sending waits: receiving from
    # an allowed source and every other peer go on, and each refused offer would spend one of the
    # link's eight stream identities. The value is the reason shown until Resume, and it survives
    # local settings changes: a receiver unmuting must not start sending in its source's place.
    held: str = ''
    fault_hold: str = ''
    automatic_streams: set = field(default_factory=set)
    automatic_received: int = 0
    control_route: int = 0
    legacy_refusal: tuple = ()
    switch_streams: set = field(default_factory=set)
    switch_received: int = 0
    switch_route_sent: tuple = ()
    switch_blocker_sent: str = ''
    sender_refused: bool = False
    remote_switch_route: dict = field(default_factory=dict)
    remote_switch_states: dict = field(default_factory=dict)
    switch_holds: dict = field(default_factory=dict)
    switch_deadlines: dict = field(default_factory=dict)

    @property
    def refusal_capable(self):
        return REFUSAL_CAPABILITY in self.peer_caps

    @property
    def sound_limit(self):
        return 'windows_11_required' if protocol.WINDOWS_11_SOUND_CAPABILITY in self.peer_caps else ''

    @property
    def play_on_capable(self):
        return protocol.AUDIO_PLAY_ON_CAPABILITY in self.peer_caps

    @property
    def switch_capable(self):
        return feature_flags.AUDIO_SWITCH_ENABLED and SWITCH_CAPABILITY in self.peer_caps


@dataclass
class _Recovery:
    reason: str = ''
    attempts: int = 0
    due: float | None = None
    live_since: float | None = None
    error: str = ''


class _ManagedStream:
    def __init__(self, service, worker, *, automatic=False, switch=False):
        self.service, self.worker = service, worker
        self.channel = worker.channel
        self.automatic = automatic
        self.switch = switch

    def close(self):
        capture = getattr(self.worker, 'capture', None)
        if isinstance(capture, ProgrammeCapture):
            capture.cancel()
        if self.automatic:
            self.channel.revoke()
            hub = getattr(self.worker, 'hub', None)
            if hub is None:
                self.worker.stop.set()
            else:
                hub.stop.set()
                attr = 'automatic_mic_hub' if hub.kind == STREAM_KIND_MIC else 'automatic_hub'
                if getattr(self.service.backend, attr) is hub:
                    setattr(self.service.backend, attr, None)
        elif self.switch:
            hub = None
            self.worker.cancel()
        else:
            hub = None
            self.worker.cancel()
        self.service._retired.append(self.worker)
        if hub is not None:
            self.service._retired.append(hub)
        player = getattr(self.worker, 'hub', None)
        if player is not None and player.kind == STREAM_KIND_PLAYBACK and (self.automatic or not player.streams):
            self.service._apply_output_gains()


class _Backend:
    def __init__(self, service):
        self.service = service
        self.ready = {}
        self.hub = None
        self.mic_hub = None
        self.automatic_hub = None
        self.automatic_mic_hub = None
        self.switch_hub = None

    def snapshot(self):
        return self.service._state

    def request_permission(self):
        return self.service.adapter.request_permission()

    def request_mic_permission(self):
        request_mic = getattr(self.service.adapter, 'request_mic_permission', None)
        return request_mic() if request_mic is not None else 'unavailable'

    def start_send(self, peer):
        return self.ready.pop(('send', peer))

    def start_receive(self, peer, output):
        return self.ready.pop(('receive', peer))

    def start_mic_send(self, peer):
        return self.ready.pop(('mic_send', peer))

    def start_mic_receive(self, peer, output):
        return self.ready.pop(('mic_receive', peer))

    def tidy(self):
        for name in ('hub', 'mic_hub', 'automatic_hub', 'automatic_mic_hub', 'switch_hub'):
            hub = getattr(self, name)
            if hub is not None and not hub.streams:
                hub.stop.set()
                self.service._retired.append(hub)
                setattr(self, name, None)


# The Audio page reads the service every second while it is open; for this long after a read
# the outputs keep the active refresh rate.
OUTPUTS_VIEWED_SECONDS = 15.0


class AudioService:
    def __init__(self, platform='macos', adapter=None, feature_enabled=None, *, wifi_check=None, approvals_store=None,
                 approval_changed=None, fix_highlighted=None, notice=None,
                 setup_record=None, prompt_visibility=None, mute_store=None):
        self.platform = platform
        self._wifi_check = wifi_check
        self._setup_record = setup_record
        self._prompt_visibility = prompt_visibility
        self._sound_permission_was_granted = False
        self._sound_permission_claimed_on = False
        self.enabled = (feature_flags.AUDIO_FOLLOW_ENABLED if feature_enabled is None
                        else feature_enabled is True)
        self._codec_available = self.enabled and bool(library_path())
        self._unavailable_reason = (N_('Beamer is missing a part it needs to share sound. Reinstall Beamer on this computer.')
                                    if self.enabled and not self._codec_available else '')
        self.adapter = adapter or UnavailableBackend()
        if self.enabled and self._codec_available and adapter is None:
            try:
                if platform == 'macos':
                    from core.audio_macos import MacAudioAdapter
                    self.adapter = MacAudioAdapter(mutes=SpeakerMutes(mute_store))
                elif platform == 'linux':
                    from core.audio_linux import PipeWireAdapter
                    self.adapter = PipeWireAdapter(defer_setup=True, mutes=SpeakerMutes(mute_store))
                elif platform == 'windows':
                    from core.audio_windows import WindowsAudioAdapter
                    self.adapter = WindowsAudioAdapter(mutes=SpeakerMutes(mute_store))
            except Exception:
                LOGGER.warning('Audio sharing could not start', exc_info=True)
                self.adapter = UnavailableBackend()
                self._unavailable_reason = (FLATPAK_AUDIO_UNAVAILABLE
                                            if platform == 'linux' and os.environ.get('FLATPAK_ID') else
                                            N_("Audio sharing could not start. Restart Beamer and try again."))
        self.lock = threading.RLock()
        self.admission_lock = threading.Lock()
        self.selected = ()
        self.links = {}
        self._soundless_links = {}
        self._permissions = {}
        self.approvals = AudioApprovals(
            approvals_store,
            local_permission_check=self._local_sound_permission,
            prompt_visibility=self._check_prompt_visibility,
        )
        self._approval_outbox = queue.Queue(maxsize=128)
        self.approval_changed = approval_changed
        self.fix_highlighted = fix_highlighted
        self.notice = notice
        self._notices = peerlist.RefusalThrottle()
        self._last_problem = None
        self._seen_problem = None, 0.
        self._names = {}
        self._excluded_peers = set()
        self._setup_pairs = {}
        self._setup_in = {}
        self._setup_out = {}
        self._playback_decisions = {}
        self._switch_links = set()
        self._control_visit = None
        self._hear_prompt = None
        self._sound_question = None
        self._sound_trial = None
        self._control_speaker_guard = None
        self._control_speaker_output = ''
        self._automatic = None
        self._automatic_snapshot_visit = None
        self._automatic_endpoints = {}
        self._automatic_holds = {}
        self._automatic_status_sent = {}
        self._automatic_status_refresh_at = 0.
        self._automatic_status_remote = {}
        self._sound_deadline = None
        self._automatic_highlight = None
        self._automatic_permission_pending = False
        self._sound_permission_viewed_at = float('-inf')
        self._mic_permission_viewed_at = float('-inf')
        self._automatic_retry_at = 0.0
        self._recoveries = {}
        self._permission_starts = frozenset()
        self._automatic_stops = []
        self._switch_route_counter = 0
        self._switch_retry_at = 0.0
        self._generation = 0
        self._selecting = None
        self._peer_holds = {}
        self._mic_holds = {}
        self._opening = {}
        self._retired = []
        self._overflow = threading.Event()
        self._state = {}
        self._sources = []
        self._sources_at = float('-inf')
        self._outputs_viewed_at = float('-inf')
        self._sources_thread = None
        if self.enabled and self._codec_available:
            try:
                self._state = self.adapter.snapshot()
            except Exception:
                pass
        self.backend = _Backend(self)
        self.product = AudioProduct(self.backend, platform=platform,
                                    feature_enabled=self.enabled and self._codec_available)
        self.events = queue.Queue(maxsize=32)
        self.stop = threading.Event()
        self.thread = None
        self.raw = normalise(None)
        self._error = ''
        self._output_label = ('', '')
        self._output_open_error = ''
        self._resume_output_until = 0.
        self._fallback_output = None
        self._last_snapshot = 0
        self._drop_trace_hub = None
        self._drop_trace_counts = {}
        self._drop_trace_source_counts = {}
        self._drop_trace_at = 0.0
        self._drop_trace_pending = None
        self._send_traces = {}
        self._trace_lock = threading.Lock()
        if self.enabled and self._codec_available:
            set_changed = getattr(self.adapter, 'set_outputs_changed', None)
            if set_changed is not None:
                set_changed(self._outputs_changed)
            self.thread = threading.Thread(target=self._run, daemon=True, name='audio-control')
            self.thread.start()

    def recheck_permissions(self):
        recheck = getattr(self.adapter, 'recheck_permissions', None)
        if callable(recheck):
            recheck()
            self._outputs_changed()
        elif self.platform == 'windows':
            with self.lock:
                if self._automatic_holds.get('mic_send') == 'mic_permission_denied':
                    del self._automatic_holds['mic_send']
                    self._outputs_changed()

    def _sound_starts(self):
        if not self.enabled or self.product._paused:
            return frozenset()
        starts = {('send', peer) for peer in self.product.standalone_send_peers}
        if self._automatic is not None:
            key, _session, route, role = self._automatic[0]
            starts.add(('visit', key, route, role))
        if self.raw.get('mic_enabled'):
            starts.add(('mic',))
        return frozenset(starts)

    def _outputs_changed(self):
        if not self.stop.is_set():
            try:
                self.events.put_nowait(('refresh',))
            except queue.Full:
                pass

    @property
    def available(self):
        if not self.enabled or not self._codec_available or self.stop.is_set():
            return False
        with self.lock:
            return bool(self._state.get('capture_available') or self._state.get('playback_available'))

    @property
    def sound_limit(self):
        return getattr(self.adapter, 'sound_limit', '')

    @property
    def offered(self):
        if self.available:
            return True
        if not self.enabled or not self._codec_available or self.stop.is_set():
            return False
        installed = getattr(self.adapter, 'installed', None)
        return callable(installed) and installed()

    def _status_snapshot(self):
        held = next((link.held for link in self.links.values()
                     if link.held and link.peer == self.raw['destination']), '')
        output_listener_hold = held == OUTPUT_LISTENER_HOLD
        listening = held in (LISTENER_HOLD, OUTPUT_LISTENER_HOLD)
        # Let local blockers name themselves before a held send route.
        held = LISTENER_HOLD if output_listener_hold else held
        held = held if output_listener_hold or held == self._error or self.product.waiting else ''
        if listening and not self.product._allowed('receive', self.raw['destination']):
            held = listening = ''
        diagnostic = self._unavailable_reason or (
            FLATPAK_AUDIO_UNAVAILABLE if self._state.get('pipewire_flatpak_blocked') else '') or self._error or held
        receive_opening = any(direction == 'receive' for _, _, direction in self._opening.values())
        if (not self._unavailable_reason and self._resume_output_until
                and (receive_opening or time.monotonic() < self._resume_output_until)):
            return tr('Starting…'), '', False, True
        if self._output_open_error and self._error == OUTPUT_OPEN_FAILED:
            diagnostic = tr(OUTPUT_OPEN_FAILED).format(device=self._output_open_error)
            return diagnostic, held, bool(self.product._paused), True
        follow_playing = self.backend.automatic_hub is not None and self._windows_follow_output()
        if not diagnostic and self.raw['output'] and (self.backend.switch_hub is not None or follow_playing):
            actual = self.product.standalone_output(self._state)
            if actual and actual != current_device(self.raw['output'], self._state.get('outputs')):
                name = next(row['name'] for row in self._state['outputs'] if row['id'] == actual)
                return tr(OUTPUT_FALLBACK_STATUS).format(
                    device=self._output_label[1] or tr('Saved choice (unavailable)'), fallback=name), held, False, True
        fallback = self._fallback_output
        if (not diagnostic and fallback is not None and self.backend.hub is not None
                and any(direction == 'receive' and peer not in self.product.automatic_peers
                        for direction, peer in self.product.streams)):
            return tr(OUTPUT_FALLBACK_STATUS).format(device=fallback[0], fallback=fallback[1]), held, False, True
        return (tr(diagnostic) if diagnostic else self.product.status, held,
                bool(self.product._paused or (held and not listening)), False)

    def tray_snapshot(self):
        """Read the route and published device state without registering a discovery request."""
        with self.lock:
            available = self.available
            status, held, paused, _ = self._status_snapshot()
            destinations = {entry['id'] for entry in self._peers()}
            output = self.raw['output']
            outputs = tuple(dict(device) for device in self._state.get('outputs') or ()
                            if isinstance(device, dict))
            output_ready = self._state.get('playback_available') is True and bool(current_device(output, outputs))
            hub = self.backend.hub
            mic_hub = self.backend.mic_hub
            streams = self.product.streams
            receiving = tuple(peer for peer in hub.playing_sources() if ('receive', peer) in streams) if hub else ()
            sending = next((peer for direction, peer in streams if direction == 'send'), '')
            mic_receiving = (tuple(peer for peer in mic_hub.playing_sources()
                                   if ('mic_receive', peer) in streams) if mic_hub else ())
            mic_sending = next((peer for direction, peer in streams if direction == 'mic_send'), '')
            send_ready = (self.raw['destination'] in destinations and not self.raw['send_muted']
                          and self.raw['capture_consent'] and bool(self.selected)
                          and self._state.get('capture_available') is True
                          and self._state.get('permission') == 'ready')
            receive_ready = (self.product._paused and self.product._output_ready() and not self.raw['playback_muted']
                             and bool(self.raw['sources']))
            switch_paused = (self.product._paused and feature_flags.AUDIO_SWITCH_ENABLED
                             and 'hear_controlled' in self.raw)
            switch_send_ready = (
                switch_paused
                and self._state.get('automatic_capture_available', self._state.get('capture_available')) is True
                and (
                    any(self.product.standalone_blocker('send', peer) == 'paused'
                        for peer in self.product.standalone_send_peers)
                    or bool(standalone_send_targets(self.raw) - self._excluded_peers)
                )
            )
            switch_receive_ready = (
                switch_paused
                and self._state.get('playback_available') is True
                and (
                    any(self.product.standalone_blocker('receive', peer) == 'paused'
                        for peer in self.product.standalone_receive_peers)
                    or (not self.raw['playback_muted'] and any(
                        route.get('play_on') == ROUTE_LOCAL and not route.get('muted')
                        for peer, route in self.raw.get('peer_routes', {}).items()
                        if peer not in self._excluded_peers))
                )
            )
            automatic_ready = (
                self.product._paused and self._automatic is not None
                and self._automatic[0][0] in self.links
                and any(self.product.automatic_blocker(direction, self.links[self._automatic[0][0]].peer) == 'paused'
                        for direction in AUTOMATIC_DIRECTIONS[self._automatic[0][3]].values())
            )
            refusal_reason = REFUSAL_CODE_BY_STATUS.get(held, '')
            return dict(available=available, status=status, paused=paused,
                        resume=paused and available and ((self.raw['enabled'] and (send_ready or receive_ready))
                                                         or switch_send_ready or switch_receive_ready
                                                         or automatic_ready),
                        destinations=destinations, sending=sending, receiving=receiving,
                        mic_sending=mic_sending, mic_receiving=mic_receiving,
                        follow_input=bool(self.raw.get('follow_input', False)),
                        focused_peer=self.product.focused_peer,
                        refused=self.raw['destination'] if refusal_reason or held == GENERIC_REFUSAL_STATUS else '',
                        refusal_reason=refusal_reason,
                        fault=bool(self._error or self._unavailable_reason),
                        output_unavailable=bool(output and not output_ready), outputs=outputs,
                        output_name=self._output_label[1] if output == self._output_label[0] else '')

    def snapshot(self, *, discover=True):
        with self.lock:
            status, _, paused, output_status = self._status_snapshot()
            available = self.available
            reason = status if not available and (self._unavailable_reason or self._state.get('pipewire_flatpak_blocked')) else ''
            if (not available and not reason and self.enabled and self._codec_available
                    and not self.stop.is_set() and self.sound_limit == 'macos_14_2_required'):
                reason = tr(SYSTEM_LIMIT_COPY[self.sound_limit])
            elif (not available and not reason and self.enabled and self._codec_available
                    and not self.stop.is_set() and getattr(self.adapter, 'helper', None)):
                reason = tr('Beamer cannot record sound with this version of the app. Update Beamer on this computer.')
            result = dict(status=status, outputs=[], sources=[], permission='unavailable', paused=paused,
                          output_status=output_status, output_fallback_available=bool(
                              self.product.windows_default_output(self._state)),
                          available=available, unavailable_reason=reason,
                          mic_outputs=[], mic_inputs=[], mic_permission='unavailable',
                          mic_capture_available=False, mic_playback_available=False,
                          follow_input=bool(self.raw.get('follow_input', False)),
                          focused_peer=self.product.focused_peer)
            if not self.enabled or not self._codec_available:
                return result
            if (discover and not self.stop.is_set() and self._sources_thread is None
                    and time.monotonic() - self._sources_at >= .5):
                self._sources_thread = threading.Thread(target=self._refresh_sources,
                                                        daemon=True, name='audio-sources')
                self._sources_thread.start()
            result['sources'] = [dict(source) for source in self._sources]
            # The page reads this every second on the main thread: it only marks the outputs as
            # wanted, and the control thread, which polls twice a second, refreshes them at the
            # active rate while the page is open. The helper never runs here or under the lock.
            if discover:
                self._outputs_viewed_at = time.monotonic()
            if discover and self.thread is not None and not self.stop.is_set():
                try:
                    self.events.put_nowait(('refresh',))
                except queue.Full:
                    pass
            result.update(outputs=self._state.get('outputs', []), permission=self._state.get('permission'),
                          mic_outputs=self._state.get('mic_outputs', []),
                          mic_inputs=self._state.get('mic_inputs', []),
                          mic_permission=self._state.get('mic_permission', 'unavailable'),
                          mic_capture_available=bool(self._state.get('mic_capture_available')),
                          mic_playback_available=bool(self._state.get('mic_playback_available')))
            hub = self._active_playback_hub()
            if hub is not None:
                result['playback'] = hub.observation()['sources']
                result['quality'] = ('degraded' if any(state['quality'] == 'degraded'
                    for state in result['playback'].values()) else 'ok')
                if result['quality'] == 'degraded' and not (output_status or self._unavailable_reason or self._error):
                    result['status'] = tr("Audio is breaking up. Check the connection.")
        self._trace_drop_counts()
        return result

    def _active_playback_hub(self):
        hubs = (self.backend.switch_hub, self.backend.automatic_hub, self.backend.hub)
        return next((hub for hub in hubs if hub is not None and getattr(hub, 'streams', None)),
                    next((hub for hub in hubs if hub is not None), None))

    def _refresh_sources(self):
        # Native discovery can wait for another process; neither UI reads nor audio controls
        # may wait behind it. Only one bounded query runs, and closed services discard it.
        try:
            enumerate_sources = (getattr(self.adapter, 'poll_sources', None)
                                 or getattr(self.adapter, 'enumerate_sources', None))
            sources = app_sources(enumerate_sources()) if enumerate_sources else []
        except Exception:
            sources = []
        with self.lock:
            if not self.stop.is_set():
                self._sources = sources
                self._sources_at = time.monotonic()
            self._sources_thread = None

    def _trace_send_counts(self, now):
        live = set()
        for key, managed in list(self.product.streams.items()):
            worker = getattr(managed, 'worker', None)
            counters = getattr(worker, 'counters', None)
            if not callable(counters):
                continue
            live.add(key)
            counts = counters()
            dropped = tuple(counts.get(name, 0) for name in SEND_DROP_COUNTERS)
            trace = self._send_traces.get(key)
            if trace is None or trace['worker'] is not worker:
                if trace is not None:
                    self._write_send_trace(trace, now)
                trace = self._send_traces[key] = dict(
                    worker=worker, dropped=(0,) * len(SEND_DROP_COUNTERS), at=None, pending=None, collapsed=0)
            due = trace['at'] is None or now - trace['at'] >= DROP_TRACE_INTERVAL
            if dropped != trace['dropped']:
                trace['dropped'] = dropped
                trace['pending'] = counts
                if not due:
                    trace['collapsed'] += 1
            if due and trace['pending'] is not None:
                trace['pending'] = counts
                self._write_send_trace(trace, now)
        for key in set(self._send_traces) - live:
            self._write_send_trace(self._send_traces.pop(key), now)

    def _write_send_trace(self, trace, now):
        if trace['pending'] is None:
            return
        payload = dict(trace['pending'])
        if trace['collapsed']:
            payload['collapsed_updates'] = trace['collapsed']
        trace.update(at=now, pending=None, collapsed=0)
        LOGGER.warning('audio_send_trace %s', json.dumps(payload, sort_keys=True, separators=(',', ':')))

    def _flush_traces(self):
        with self._trace_lock:
            now = time.monotonic()
            self._flush_drop_trace(now)
            for trace in self._send_traces.values():
                self._write_send_trace(trace, now)
            self._send_traces.clear()

    def _flush_drop_trace(self, now=None):
        pending = self._drop_trace_pending
        if pending is None:
            return
        payload = dict(pending['values'])
        payload['max_iteration_ms'] = pending['max_iteration_ms']
        payload['max_render_late_ms'] = pending['max_render_late_ms']
        payload['collapsed_updates'] = pending['count']
        self._drop_trace_pending = None
        if now is not None:
            self._drop_trace_at = now
        LOGGER.warning('audio_drop_trace %s', json.dumps(payload, sort_keys=True, separators=(',', ':')))

    def _trace_drop_counts(self):
        with self._trace_lock:
            self._trace_send_counts(time.monotonic())
            self._trace_playback_counts()

    def _trace_playback_counts(self):
        hub = self._active_playback_hub()
        if hub is None:
            self._flush_drop_trace(time.monotonic())
            self._drop_trace_hub = None
            return
        observation = hub.observation()
        source_stats = observation['sources']
        stats = tuple(source_stats.values())
        values = dict(
            native_submission_drops=observation['dropped'],
            native_deadline_trims=observation.get('native_deadline_trims', 0),
            native_trimmed_frames=observation.get('native_trimmed_frames', 0),
            native_resyncs=observation.get('native_resyncs', 0),
            late_frames=sum(item.get('late', 0) for item in stats),
            lost_frames=sum(item.get('lost', 0) for item in stats),
            missing_frames=sum(item.get('missing', 0) for item in stats),
            stalled_frames=sum(item.get('stalled', 0) for item in stats),
            sequence_gap_frames=sum(item.get('sequence_gaps', 0) for item in stats),
            rejected_packets=sum(item.get('rejected', 0) for item in stats),
            concealed_frames=sum(item.get('plc', 0) for item in stats),
            buffer_holds=sum(item.get('buffer_holds', 0) for item in stats),
            shed_frames=sum(item.get('shed', 0) for item in stats),
            silence_frames=sum(item.get('silence', 0) for item in stats),
            resets=sum(item.get('resets', 0) for item in stats),
            max_iteration_ms=round(observation['max_iteration_ms'], 3),
            max_render_late_ms=round(max(observation['render_late_ms'], default=0.0), 3),
        )
        resync_reasons = observation.get('native_resync_reasons')
        if isinstance(resync_reasons, dict) and resync_reasons:
            values['native_resync_reasons'] = dict(resync_reasons)
        native = observation.get('native_detail') or {}
        values['native_expired_frames'] = native.get('expired', 0) + native.get('native_expired', 0)
        if native:
            values['native_output'] = dict(native)
        now = time.monotonic()
        if hub is not self._drop_trace_hub:
            self._flush_drop_trace(now)
            self._drop_trace_hub = hub
            self._drop_trace_counts = {key: 0 for key in values
                                       if key.endswith('_drops') or key.endswith('_frames')
                                       or key in ('resets', 'buffer_holds',
                                                  'native_deadline_trims', 'native_resyncs')}
            self._drop_trace_source_counts = {}
            self._drop_trace_at = 0.0
            self._drop_trace_pending = None
        counters = tuple(self._drop_trace_counts)
        source_counters = ('late', 'lost', 'missing', 'stalled', 'sequence_gaps', 'plc', 'buffer_holds',
                           'shed', 'silence', 'resets')
        current_sources = {
            source_id: {key: item.get(key, 0) for key in source_counters}
            for source_id, item in source_stats.items()
        }
        changed = (set(current_sources) != set(self._drop_trace_source_counts)
                   or any(current_sources[source_id][key] != self._drop_trace_source_counts.get(source_id, {}).get(key, 0)
                          for source_id in current_sources for key in source_counters)
                   or any(values[key] != self._drop_trace_counts.get(key, 0) for key in counters))
        if not changed:
            if self._drop_trace_pending is not None and now - self._drop_trace_at >= DROP_TRACE_INTERVAL:
                self._flush_drop_trace(now)
            return
        if (any(current_sources.get(source_id, {}).get(key, 0) < count
                for source_id, counts in self._drop_trace_source_counts.items()
                for key, count in counts.items() if key != 'sequence_gaps')
                or any(values[key] < self._drop_trace_counts.get(key, 0)
                       for key in counters if key != 'sequence_gap_frames')):
            self._flush_drop_trace(now)
        self._drop_trace_counts = {key: values[key] for key in self._drop_trace_counts}
        self._drop_trace_source_counts = current_sources
        if self._drop_trace_at > 0.0 and now - self._drop_trace_at < DROP_TRACE_INTERVAL:
            pending = self._drop_trace_pending
            if pending is None:
                self._drop_trace_pending = dict(
                    count=1,
                    values=dict(values),
                    max_iteration_ms=values['max_iteration_ms'],
                    max_render_late_ms=values['max_render_late_ms'],
                )
            else:
                pending['count'] += 1
                pending['values'] = dict(values)
                pending['max_iteration_ms'] = max(pending['max_iteration_ms'], values['max_iteration_ms'])
                pending['max_render_late_ms'] = max(pending['max_render_late_ms'], values['max_render_late_ms'])
            return
        pending = self._drop_trace_pending
        self._drop_trace_pending = None
        if pending is not None:
            values['max_iteration_ms'] = max(values['max_iteration_ms'], pending['max_iteration_ms'])
            values['max_render_late_ms'] = max(values['max_render_late_ms'], pending['max_render_late_ms'])
            values['collapsed_updates'] = pending['count']
        self._drop_trace_at = now
        LOGGER.warning('audio_drop_trace %s', json.dumps(values, sort_keys=True, separators=(',', ':')))

    def _peers(self):
        return [dict(id=link.peer, connected=True, in_use=True, platform='desktop',
                     caps=[CAPABILITY]) for link in self.links.values()
                if link.peer not in self._excluded_peers and not link.session._media_revoked]

    def _setup_link(self, link):
        return (link.peer in self._setup_pairs
                and protocol.MEDIA_SETUP_CAPABILITY in link.peer_caps
                and not link.session._media_revoked
                and self._setup_pairs[link.peer] == (link.session._media_peer[0], link.session.key_id))

    def _refresh_setup(self):
        peers = {link.peer for link in self.links.values() if self._setup_link(link)}
        self.product.setup_sources = {peer for peer in peers if 'audio_receive' in self._setup_in[peer]}
        self.product.setup_mic_sources = {peer for peer in peers if 'mic_playback' in self._setup_in[peer]}
        self.product.setup_waiting = {
            (direction, peer) for peer in peers
            for direction, feature in (('send', 'audio_receive'), ('mic_send', 'mic_playback'))
            if self._setup_out[peer].get(feature, 'allowed') != 'allowed'}

    def configure(self, raw_settings, peer_records=(), *, own_id=None, setup=None, hide_addresses=False):
        withdrawn = None
        offered = None
        own = protocol.read_id(own_id)
        if own is not None:
            for peer in self.approvals.retain_pairs(own_id, peer_records):
                self._approval_changed(peer)
        with self.lock:
            self._setup_pairs, self._setup_in, self._setup_out = {}, {}, {}
            self._playback_decisions = {}
            if setup is not None and own is not None:
                for peer, key, incoming, outgoing, playback in setup.audio_routes():
                    self._setup_pairs[peer] = own, key
                    self._setup_in[peer] = incoming
                    self._setup_out[peer] = outgoing
                    self._playback_decisions[peer] = playback
            self._refresh_setup()
            if self.notice:
                from core.tray_menu import desktop_labels
                self._names = desktop_labels(dict(peers=peer_records, machine_id=own_id, hide_addresses=hide_addresses))
            self._excluded_peers = {peer.get('id') for peer in peer_records
                                    if isinstance(peer, dict) and _peer_id(peer.get('id'))
                                    and (peer.get('in_use') is False or not peerlist.shares(peer))}
            raw = runtime_preferences(raw_settings)
            if self._hear_prompt is not None and not self._wants_visit_audio(raw):
                withdrawn = self.hear_prompt()
                self._hear_prompt = None
            for link in self.links.values():
                if (link.held == OUTPUT_LISTENER_HOLD
                        and (link.peer not in raw['sources'] or raw['destination'] != link.peer)):
                    link.held = ''
            # _invalidate empties the product's streams, so whether audio was live is read first.
            live = any(peer not in self.product.automatic_peers and peer not in self.product.standalone_peers
                       for _direction, peer in self.product.streams)
            rerouted = only_receiving = False
            mute_only = False
            switch_only = False
            kind = 'audio_stop'
            if raw != self.raw:
                self._error = ''
                self._resume_output_until = 0.
                changed = {field for field in raw.keys() | self.raw.keys()
                           if raw.get(field) != self.raw.get(field)}
                mute_only = changed <= {'muted', 'send_muted', 'playback_muted', 'mic_muted'}
                mic_only = changed <= {'mic_enabled', 'mic_muted', 'mic_destination', 'mic_output', 'mic_sources', 'mic_input'}
                switch_only = bool(changed) and changed <= SWITCH_FIELDS
                if self._automatic is not None and 'hear_controlled' in raw:
                    affected = set()
                    if changed & {'hear_controlled', 'output'}:
                        affected.add('receive')
                    if changed & {'mic_enabled', 'mic_input'}:
                        affected.add('mic_send')
                    if 'capture_app' in changed:
                        affected.add('send')
                    key = self._automatic[0][0]
                    active = self.links[key]
                    # A fixed route needs the slot even if the visit is still active.
                    if 'peer_routes' in changed and (
                            effective_peer_route(raw, active.peer)['play_on']
                            != effective_peer_route(self.raw, active.peer)['play_on']):
                        affected.add('receive')
                    if active.switch_capable and changed & {'local_route', 'local_route_origin'}:
                        affected.add('send')
                    directions = AUTOMATIC_DIRECTIONS[self._automatic[0][3]]
                    for row, direction in directions.items():
                        if direction in affected:
                            self._automatic_holds.pop(direction, None)
                            self._automatic_status_sent.pop(row, None)
                    for ident in tuple(active.automatic_streams):
                        row = 'mic' if stream_kind(ident) == STREAM_KIND_MIC else 'sound'
                        if directions[row] in affected:
                            self._stop_stream(active, ident, notify=True, kind='audio_device_change')
                if raw.get('capture_app') != self.raw.get('capture_app'):
                    self.selected = ()
                    self._state = dict(self._state, permission='not_determined')
                disabled = ((self.raw['enabled'] and not raw['enabled'])
                            or (self.raw['capture_consent'] and not raw['capture_consent']))
                kind = ('audio_stop' if disabled else
                        'audio_mute' if any(raw.get(field, False) and not self.raw.get(field, False)
                                            for field in ('send_muted', 'playback_muted', 'mic_muted')) else
                        'audio_route' if any(raw.get(field) != self.raw.get(field)
                                             for field in ('destination', 'output', 'sources', 'follow_input',
                                                           'full_duplex', 'mute_local_speaker',
                                                           'mic_destination', 'mic_output', 'mic_sources')) else 'audio_stop')
                receiving = [link for link in self.links.values()
                             if ('receive', link.peer) in self.product.streams
                             and link.peer == self.raw['destination']
                             and (not mute_only or raw['playback_muted']) and not mic_only and not switch_only]
                only_receiving = bool(receiving) and all(key[0] == 'receive' for key in self.product.streams)
                if switch_only:
                    # Only a new routing choice retries a failed stream. Moving an
                    # incoming fader must never start a failed outgoing capture.
                    self._reset_changed_routes(raw, changed)
                elif mute_only:
                    # Do not retire the other direction or its pending native start. A muted
                    # opening is revoked now, even if its adapter is blocked outside the lock.
                    mute_field_map = {'send': 'send_muted', 'receive': 'playback_muted',
                                      'mic_send': 'mic_muted', 'mic_receive': 'playback_muted'}
                    for (key, ident), (channel, _sock, direction) in self._opening.items():
                        field = mute_field_map.get(direction, 'playback_muted')
                        if raw.get(field, False) and not self.raw.get(field, False):
                            channel.revoke()
                            link = self.links.get(key)
                            if link is not None:
                                link.cancelled.add(ident)
                                self._notify(link, ident, 'audio_mute')
                elif mic_only:
                    self._mic_holds.clear()
                    for (key, ident), (channel, _sock, direction) in self._opening.items():
                        link = self.links.get(key)
                        if (direction in ('mic_send', 'mic_receive')
                                and link is not None and ident not in link.automatic_streams):
                            channel.revoke()
                            link.cancelled.add(ident)
                            self._notify(link, ident, kind)
                else:
                    self._invalidate(kind, preserve_automatic=True)
                # This computer ended its own receiving, from a peer it may also send to. Sending
                # waits for Resume, so unmuting does not start sending in the source's place. The
                # reason is not an error: local states such as mute still name themselves first.
                for link in receiving:
                    link.held = LISTENER_HOLD
                rerouted = 'hear_controlled' not in raw and any(
                    raw.get(field) != self.raw.get(field) for field in ('destination', 'output', 'sources'))
                if 'output' in changed and 'hear_controlled' in raw:
                    self._reset_switch_output()
            if feature_flags.AUDIO_SWITCH_ENABLED and raw != self.raw:
                # Never let an old device capture outlive a new exclusion.
                for link in self.links.values():
                    stream = self.product.streams.get(('send', link.peer))
                    if stream is None or not (stream.switch or stream.automatic):
                        continue
                    mixed = isinstance(stream.worker.capture, ProgrammeCapture)
                    if (mixed == self._needs_programmes(raw, stream.switch)
                            and raw.get('capture_app') == self.raw.get('capture_app')):
                        continue
                    for ident in tuple(link.switch_streams | link.automatic_streams):
                        if link.streams.get(ident, ('',))[0] == 'send':
                            self._stop_stream(link, ident, notify=True, kind='audio_route')
            was_hearing = self._wants_visit_audio(self.raw)
            self.raw = raw
            if not was_hearing and self._wants_visit_audio(raw) and self._control_visit is not None:
                self._hear_prompt = self._offer_hearing(self._control_visit)
                offered = self.hear_prompt()
            self._apply_live_gains()
            self._refresh_automatic()
            self._refresh_switch()
            self._remember_output(self._state)
            self.product.configure(raw, self._peers())
            # The hold already stops this receiver taking the direction, so a pause here would
            # only make it refuse its source's Resume.
            if rerouted and live and not only_receiving:
                # A live stream whose output, destination or sources changed waits for Resume.
                self._pause('route_changed')
                self.product._update_status()
            self._sync_stopped(kind=kind if mute_only else 'audio_stop')
        prompt = offered or withdrawn
        if prompt is not None and self.approval_changed is not None:
            self.approval_changed(prompt[0])
        self._enqueue(('refresh',))

    def on_focus_changed(self, peer_id):
        """Update follow-input routing when keyboard/mouse control moves to peer_id (None = local)."""
        with self.lock:
            changed = self.product.set_focused_peer(peer_id)
            if not changed:
                return False
            if not self.raw.get('follow_input', False):
                return True
            for (key, ident), (channel, _sock, direction) in list(self._opening.items()):
                link = self.links.get(key)
                if link is not None and not self.product._allowed(direction, link.peer):
                    channel.revoke()
                    link.cancelled.add(ident)
                    self._notify(link, ident, 'audio_route')
            for link in self.links.values():
                if link.held == LISTENER_HOLD:
                    link.held = ''
            self._mic_holds.clear()
            self._sync_stopped('audio_route')
            self.product.configure(self.raw, self._peers())
        self._enqueue(('start',))
        return True

    def select_app(self, identity):
        if identity == ALL_APPS:
            return self.select_sources(all_apps=True)
        # Resolve single-app targets only on the explicit permission action.
        sources = app_sources(self.adapter.enumerate_sources())
        source = next((source for source in sources if source['id'] == identity), None)
        if source is None:
            raise ValueError('The selected app is unavailable. Open it and choose it again.')
        targets = source.get('targets', [source['id']])[:4]
        if not targets:
            raise ValueError('Play audio in the selected app, then allow its audio again.')
        if self.platform == 'linux':
            return self.select_sources(nodes=tuple(targets))
        return self.select_sources(pids=tuple(int(target) for target in targets))

    def select_sources(self, *, pids=(), nodes=(), all_apps=False):
        if all_apps and (self.platform not in ('macos', 'windows', 'linux') or pids or nodes):
            raise ValueError('All apps capture is unavailable for this selection')
        selected = (ALL_APPS,) if all_apps else tuple(pids or nodes)
        if pids and nodes or not 1 <= len(selected) <= 4:
            raise ValueError('choose one to four source apps')
        if pids and any(type(pid) is not int or pid <= 0 for pid in pids):
            raise ValueError('invalid process selection')
        if nodes and any(not isinstance(node, str) or not 0 < len(node) <= 512 for node in nodes):
            raise ValueError('invalid node selection')
        with self.lock:
            if not self.enabled or not self._codec_available:
                return False
            self._invalidate('audio_route')
            self.product._stop_all()
            self._sync_stopped()
            generation = self._generation
            self._selecting = generation
            self.selected = ()
            self._state = dict(self._state, permission='not_determined')
        try:
            self.adapter.set_sources(selected)
            state = self.adapter.snapshot()
            with self.lock:
                if generation != self._generation or self.stop.is_set():
                    return False
                self.selected = selected
                self._state = state
            return True
        finally:
            with self.lock:
                if self._selecting == generation:
                    self._selecting = None

    def request_capture_permission(self, *, confirmed=False):
        with self.lock:
            if (not self.selected or not confirmed or not self.enabled or not self._codec_available or self.stop.is_set()
                    or not self.raw['enabled'] or not self.raw['capture_consent']
                    or self._state.get('capture_available') is not True or self._selecting is not None):
                return False
            self._invalidate('audio_route')
            generation = self._generation
            self._selecting = generation
            selected = self.selected
        try:
            raised_error = None
            try:
                granted = self.adapter.request_permission() == 'ready'
                state = self.adapter.snapshot()
            except Exception as error:
                raised_error = error
                granted = False
                state = (dict(self._state) if self._is_unsupported_format_error(error)
                         else dict(self._state, permission='denied'))
            with self.lock:
                if generation != self._generation or selected != self.selected or self.stop.is_set():
                    return False
                self._state = state
                if not granted:
                    detail = getattr(self.adapter, 'last_error', '')
                    if self._is_unsupported_format_error(raised_error or detail):
                        self._error = BLOCKER_COPY['unsupported_sound_format']
                    else:
                        self._state = dict(state, permission='denied')
                        if 'no Core Audio process object' in detail or 'source process is unavailable' in detail:
                            self._error = N_('The selected app is not playing audio yet. Play audio in the selected app, then select Try again.')
                        elif 'microphone capture is refused' in detail or 'capture clock' in detail.lower():
                            self._error = N_('The current sound output exposes a microphone input, so Beamer refused capture. Choose speakers or output-only headphones, then select Try again.')
                        else:
                            self._error = N_('System audio permission was not granted. Audio sharing is stopped. Select Try again.')
                    LOGGER.warning('Audio capture authorisation failed; no stream started')
                    self._invalidate('audio_device_change')
                    self.product._stop_all()
                else:
                    self._error = ''
                self.product.configure(self.raw, self._peers())
                if granted:
                    self.product.resume()
                    self._peer_holds.clear()
                    for link in self.links.values():
                        if link.held != OUTPUT_LISTENER_HOLD:
                            link.held = ''
        finally:
            with self.lock:
                if self._selecting == generation:
                    self._selecting = None
        if granted:
            self._enqueue(('start',))
        return granted

    def request_mic_permission(self, *, confirmed=False):
        with self.lock:
            if (not confirmed or not self.enabled or not self._codec_available or self.stop.is_set()
                    or not self.raw['enabled'] or not self.raw.get('mic_enabled', False)
                    or self._state.get('mic_capture_available') is not True):
                return False
            request_mic = getattr(self.adapter, 'request_mic_permission', None)
            if request_mic is None:
                return False
            generation = self._generation
        try:
            try:
                granted = request_mic() == 'ready'
                state = self.adapter.snapshot()
            except Exception:
                granted, state = False, dict(self._state, mic_permission='denied')
            with self.lock:
                if generation != self._generation or self.stop.is_set():
                    return False
                self._state = state if granted else dict(state, mic_permission='denied')
                if not granted:
                    self._error = N_('Microphone permission was not granted. Microphone sharing is stopped.')
                    for key in list(self.product.streams):
                        if key[0] == 'mic_send':
                            self.product._stop(key)
                    self._sync_stopped('audio_device_change')
                else:
                    self._mic_holds.clear()
                    if self._error == N_('Microphone permission was not granted. Microphone sharing is stopped.'):
                        self._error = ''
                self.product.configure(self.raw, self._peers())
        except Exception:
            return False
        if granted:
            self._enqueue(('start',))
        return granted

    def resume(self):
        with self.lock:
            if self._error == OUTPUT_OPEN_FAILED:
                self._resume_output_until = time.monotonic() + OFFER_SECONDS
            else:
                self._error = ''
            self._overflow.clear()
            self._peer_holds.clear()
            self._mic_holds.clear()
            self._automatic_holds.clear()
            self._recoveries.clear()
            self._sound_deadline = None
            for link in self.links.values():
                link.switch_holds.clear()
                link.switch_deadlines.clear()
                link.switch_route_sent = ()
                link.sender_refused = False
                if link.held != OUTPUT_LISTENER_HOLD:
                    link.held = ''
            self.product.resume()
            self._refresh_switch()
            self.product.configure(self.raw, self._peers())
        self._enqueue(('start',))

    def _pause(self, reason):
        if not self.product._paused:
            LOGGER.warning('Audio paused: %s', reason)
        self.product._set_paused(reason)

    def _fault_streams(self, now):
        faults, streams = {}, {}
        if self._automatic is not None and self._automatic[0][0] in self.links:
            peer = self.links[self._automatic[0][0]].peer
            for direction in AUTOMATIC_DIRECTIONS[self._automatic[0][3]].values():
                streams['automatic', direction] = direction, peer
            faults.update((('automatic', direction), reason)
                          for direction, reason in self._automatic_holds.items())
        for key, link in self.links.items():
            for direction in ('send', 'receive'):
                streams['switch', key, direction] = direction, link.peer
            if not link.sender_refused and now >= link.switch_deadlines.get('receive', float('inf')):
                faults['switch', key, 'receive'] = 'sound_timeout'
            faults.update((('switch', key, direction), reason)
                          for direction, reason in link.switch_holds.items())
        return {name: reason for name, reason in faults.items() if reason in RECOVERABLE_HOLDS}, streams

    def _recover_faults(self, now):
        faults, streams = self._fault_streams(now)
        pause = self.product.recoverable_pause
        if pause:
            faults['pause',] = pause
        for name, reason in faults.items():
            fault = self._recoveries.setdefault(name, _Recovery())
            if fault.due is None:
                fault.due = now + RECOVERY_DELAYS[min(fault.attempts, len(RECOVERY_DELAYS) - 1)]
                fault.attempts += 1
                fault.reason, fault.live_since, fault.error = reason, None, self._error
            elif now >= fault.due:
                if name[0] == 'pause' and not self._can_end_pause(reason):
                    fault.due = now + RECOVERY_DELAYS[0]
                    continue
                fault.due = None
                self._retry_fault(name, fault)
        for name, fault in list(self._recoveries.items()):
            if name in faults:
                continue
            stream = streams.get(name)
            live = name[0] == 'pause' or stream in self.product.streams
            fault.due = None
            fault.live_since = (fault.live_since or now) if live else None
            if (name[0] != 'pause' and stream is None
                    or live and now - fault.live_since >= RECOVERY_SETTLED_SECONDS
                    or not live and self._recovery_blocked(name, stream)):
                del self._recoveries[name]

    def _recovery_blocked(self, name, stream):
        if self.product._paused:
            return False
        blocker = (self.product.automatic_blocker if name[0] == 'automatic' else self.product.standalone_blocker)
        return blocker(*stream) in ('muted', 'approval_required', 'unsupported')

    def _can_end_pause(self, reason):
        return (isinstance(self._state.get('outputs'), (list, tuple))
                and (reason != 'capture_unavailable' or self._state.get('permission') == 'ready'))

    def _retry_fault(self, name, fault):
        LOGGER.info('Audio starts again after %s: attempt %d', fault.reason, fault.attempts)
        if name[0] == 'automatic':
            self._automatic_holds.pop(name[1], None)
            self._sound_deadline = None
        elif name[0] == 'switch':
            link = self.links[name[1]]
            self._reset_switch_direction(link, name[2])
            if name[2] == 'receive':
                link.switch_route_sent = ()
                link.switch_blocker_sent = None
        else:
            self._overflow.clear()
            for link in self.links.values():
                if link.fault_hold and link.held == link.fault_hold:
                    link.held = ''
                link.fault_hold = ''
            if self._error == OUTPUT_LOST_PAUSED_STATUS:
                self._error = OUTPUT_LOST_STATUS
            elif self._error == fault.error and not any(
                    link.held == fault.error for link in self.links.values()):
                self._error = ''
            self.product.resume()
            self._refresh_switch()

    def _permissions_seen(self, state):
        for direction, field, reason in PERMISSION_HOLDS:
            permission = state.get(field)
            if permission is None:
                continue
            previous, self._permissions[direction] = self._permissions.get(direction), permission
            if permission != 'ready' or previous in (None, 'ready'):
                continue
            for holds in (self._automatic_holds, *(link.switch_holds for link in self.links.values())):
                if holds.get(direction) == reason:
                    del holds[direction]

    def _shown_blocker(self, name, blocker):
        fault = self._recoveries.get(name)
        if fault is None:
            return blocker
        if blocker == 'worker_failed' and fault.attempts <= RECOVERY_QUIET_ATTEMPTS:
            return ''
        if not blocker and fault.attempts > RECOVERY_QUIET_ATTEMPTS:
            return fault.reason
        return blocker

    def attach(self, key, session, peer_id_text, peer_host, peer_caps, post, *, local_host=''):
        peer_caps = frozenset(peer_caps)
        if not self.enabled:
            LOGGER.warning('Audio attach refused: audio disabled')
            return False
        if not self._codec_available:
            LOGGER.warning('Audio attach refused: codec unavailable')
            return False
        if CAPABILITY not in peer_caps:
            LOGGER.warning('Audio attach refused: peer lacks %s capability', CAPABILITY)
            with self.lock:
                if self.offered and _peer_id(peer_id_text) and not self.stop.is_set():
                    self._soundless_links[key] = peer_id_text
            return False
        if not _peer_id(peer_id_text):
            LOGGER.warning('Audio attach refused: invalid peer id')
            return False
        if not callable(post):
            LOGGER.warning('Audio attach refused: post callback is not callable')
            return False
        endpoint((peer_host, 1))
        # A caller cannot attach an unadmitted or differently bound LinkSession.
        bound = session._media_peer
        if bound is None:
            LOGGER.warning('Audio attach refused: session has no bound peer')
            return False
        if protocol.id_text(bound[1]) != peer_id_text:
            LOGGER.warning('Audio attach refused: session peer mismatch')
            return False
        if session._media_revoked:
            LOGGER.warning('Audio attach refused: session media revoked')
            return False
        with self.lock:
            if self.stop.is_set():
                LOGGER.warning('Audio attach refused: audio service stopped')
                return False
            if key in self.links:
                LOGGER.warning('Audio attach refused: link key already attached')
                return False
            if len(self.links) >= 32:
                LOGGER.warning('Audio attach refused: link limit reached')
                return False
            held = self._peer_holds.get(peer_id_text, '') or next(
                (link.held for link in self.links.values()
                 if link.peer == peer_id_text and link.held == OUTPUT_LISTENER_HOLD), '')
            self.links[key] = Attachment(session, peer_id_text, peer_host, post,
                                         local_host=local_host, peer_caps=peer_caps, held=held)
            if protocol.AUDIO_APPROVAL_CAPABILITY in peer_caps:
                self.approvals.attach(key, session,
                                      lambda message: self._queue_approval(session, post, message),
                                      names_purpose=protocol.AUDIO_PLAY_ON_CAPABILITY in peer_caps)
            self._refresh_setup()
            self._refresh_switch()
            self.product.configure(self.raw, self._peers())
        self._enqueue(('start',))
        return True

    def ensure_hear_approval(self, peer, *, sending=False):
        """Retry a declined request or enable a previously approved manual pairing."""
        with self.lock:
            hears = (not sending and self.raw.get('hear_controlled')
                     and effective_peer_route(self.raw, peer)['play_on'] != ROUTE_PEER)
            state = self.approvals.snapshot(peer)
            if state.state == 'approved':
                return self.set_approval_mode(peer, 'automatic')
            changed = self.approvals.request(peer, purpose='hear' if hears else 'other')
        if changed:
            self._approval_changed(peer)
        return changed

    def confirm_control(self, key, session, route, *, role):
        """Start a visit only after ownership was accepted on this authenticated link."""
        if (role not in ('controller', 'controlled')
                or not protocol._int(route, 1, protocol.MAX_SAFE_INTEGER)):
            return False
        with self.lock:
            link = self.links.get(key)
            if link is None or link.session is not session or session._media_revoked:
                return False
            visit = (key, session, route, role)
            if visit == self._control_visit:
                return True
            if route <= link.control_route:
                return False
            link.control_route = route
            self._control_visit = visit
            previous_prompt = self._hear_prompt
            self._hear_prompt = self._offer_hearing(visit)
            prompt_changed = previous_prompt is not self._hear_prompt
            self._refresh_automatic()
            self._refresh_switch()
        if prompt_changed and self.approval_changed is not None:
            self.approval_changed(link.peer)
        self._enqueue(('refresh',))
        return True

    @staticmethod
    def _wants_visit_audio(raw):
        return 'hear_controlled' in raw and (raw['hear_controlled'] or raw.get('mic_enabled', False))

    def _offer_hearing(self, visit):
        key, session, _route, role = visit
        link = self.links.get(key)
        if (role != 'controller' or link is None or link.session is not session or session._media_revoked
                or not self._wants_visit_audio(self.raw) or link.peer in self._excluded_peers
                or not self.approvals.supports(link.peer)):
            return None
        approval = self.approvals.snapshot(link.peer)
        if approval.state != 'off' or approval.revoked:
            return None
        if self._hear_prompt is not None and self._hear_prompt[:2] == visit[:2]:
            return self._hear_prompt
        return (*visit, object(), time.monotonic() + CONSENT_SECONDS)

    def hear_prompt(self):
        """Return an opaque offer for the last initial crossing, once it is actionable."""
        with self.lock:
            offer = self._hear_prompt
            link = self.links.get(offer[0]) if offer is not None else None
            if (link is None or link.session is not offer[1] or link.session._media_revoked
                    or not self._wants_visit_audio(self.raw) or link.peer in self._excluded_peers
                    or not self.approvals.supports(link.peer)):
                return None
            state = self.approvals.snapshot(link.peer)
            if state.state != 'off' or state.revoked:
                return None
            return link.peer, offer

    @staticmethod
    def hear_prompt_deadline(offer):
        return offer[1][-1]

    def set_setup_record(self, record):
        with self.lock:
            self._setup_record = record

    def set_prompt_visibility(self, check):
        with self.lock:
            self._prompt_visibility = check

    def _check_prompt_visibility(self):
        check = self._prompt_visibility
        if not callable(check):
            return True, ''
        return check()

    def _record_sound_permission_granted(self):
        with self.lock:
            self._sound_permission_was_granted = True
            self._sound_permission_claimed_on = False
            record = self._setup_record
        if record is not None:
            record.mark_granted('system_audio')

    def _local_sound_permission(self):
        if self.platform != 'macos':
            return None
        check = getattr(self.adapter, 'system_audio_permission', None)
        if not callable(check):
            return None
        try:
            state = check()
        except Exception:
            return None
        if state == 'ready':
            self._record_sound_permission_granted()
        return state

    def sound_permission_stale(self, state=None):
        with self.lock:
            if self.platform != 'macos':
                return False
            if state is None:
                state = (self._state.get('sound_setup_permission')
                         or self._state.get('automatic_permission'))
            if state == 'ready':
                self._record_sound_permission_granted()
                return False
            if state not in ('not_determined', 'denied'):
                return False
            if self._setup_record is not None and self._setup_record.is_stale('system_audio', granted=False):
                return True
            return bool(self._sound_permission_was_granted or self._sound_permission_claimed_on)

    def report_sound_permission_already_on(self):
        with self.lock:
            self._sound_permission_claimed_on = True
            self._state = dict(self._state, sound_permission_stale=True)
            record = self._setup_record
        if record is not None:
            record.mark_stale('system_audio')
        return True

    def respond_to_hear_prompt(self, offer, *, allow):
        with self.lock:
            if offer is None or self.hear_prompt() != offer:
                return False
            peer, _visit = offer
            expired = time.monotonic() >= self.hear_prompt_deadline(offer)
            allow = allow and not expired
            changed = (self.approvals.request(peer, purpose='hear' if self.raw['hear_controlled'] else 'other') if allow
                       else self.approvals.dismiss_first_visit(peer))
            if changed:
                self._hear_prompt = None
        if changed:
            if expired:
                LOGGER.info('Audio hear offer expired: peer=%s', peer)
            else:
                LOGGER.info('Audio hear offer answered: peer=%s decision=%s', peer, 'allow' if allow else 'decline')
            self._approval_changed(peer)
        return changed

    def end_control(self, key, session, *, before=None):
        """Close the current visit on this attachment, optionally before a newer focus route."""
        with self.lock:
            visit = self._control_visit
            if (visit is None or visit[:2] != (key, session)
                    or (before is not None and visit[2] >= before)):
                return False
            self._control_visit = None
            self._refresh_automatic()
        self._enqueue(('start',))
        return True

    def _refresh_automatic(self):
        visit = self._control_visit
        grant = self.approvals.active_grant(visit[0]) if visit is not None else None
        link = self.links.get(visit[0]) if grant else None
        current = ((visit, grant) if link is not None and link.session is visit[1]
                   and not link.session._media_revoked
                   and link.peer not in self._excluded_peers else None)
        automatic_peers = {item.peer for item in self.links.values()
                           if self.approvals.snapshot(item.peer).mode == 'automatic'}
        if self._sound_trial is not None and self._sound_trial[1] != visit:
            self._sound_trial = None
        sound_peers = {item.peer for item in self.links.values() if self.approvals.sound_allowed(item.peer)}
        if self._sound_trial is not None and (grant is None or grant == self._sound_trial[0]):
            sound_peers.add(self.links[visit[0]].peer)
        sound_changed = sound_peers != self.product.sound_peers
        self.product.sound_peers = sound_peers
        if current == self._automatic and automatic_peers == self.product.automatic_peers and not sound_changed:
            return
        # These modes own routing for the pair even while awaiting the peer's confirmation.
        for item in self.links.values():
            if (item.peer in automatic_peers
                    and item.peer not in self.product.automatic_peers):
                self._stop_link(item)
        if current != self._automatic:
            if self._automatic is not None:
                old = self.links.get(self._automatic[0][0])
                if old is not None:
                    for ident in tuple(old.automatic_streams):
                        if ident in old.pending or ident in old.handles:
                            self._automatic_stops.append((self._automatic[0][0], old, ident))
                        self._stop_stream(old, ident)
                if current is None and self._control_visit == self._automatic[0]:
                    # Re-enabling may keep the approval. It takes a fresh crossing to resume
                    # after agreement loss, so a delayed offer cannot reuse this visit.
                    self._control_visit = None
            self._automatic = current
            self._automatic_snapshot_visit = None
            self._automatic_holds.clear()
            self._automatic_status_sent.clear()
            self._automatic_status_refresh_at = 0.
            self._automatic_status_remote.clear()
            self._sound_deadline = None
            self._automatic_highlight = None
            self._automatic_retry_at = 0.0
            self.product.automatic = (link.peer, visit[3]) if current is not None else None
        self.product.automatic_peers = automatic_peers
        self.product.configure(self.raw, self._peers())
        # An approved visit can start or end while a fixed send owns the same
        # stereo stream. Withdraw Follow inputs now, before the next discovery.
        for (direction, peer), managed in self.product.streams.items():
            if direction == 'send' and (managed.switch or sound_changed):
                self._configure_programmes(managed.worker, peer)

    def _configure_programmes(self, worker, peer):
        capture = getattr(worker, 'capture', None)
        if isinstance(capture, ProgrammeCapture):
            capture.configure(self.product.visit_preferences(peer, self.raw),
                              follow_during_control=self.product.automatic == (peer, 'controlled'))

    def _apply_output_gains(self):
        """Share an explicit ceiling across independent players feeding one physical device."""
        if not feature_flags.AUDIO_SWITCH_ENABLED or 'hear_controlled' not in self.raw:
            return
        hubs = [hub for hub in (self.backend.hub, self.backend.automatic_hub, self.backend.switch_hub)
                if hub is not None and hub.streams]
        for hub in hubs:
            mix = output_mix(self.raw, endpoint=hub.output_id)
            level = mix.volume
            if mix.limit < 100:
                players = sum(other.output_id == hub.output_id for other in hubs)
                level = min(level, mix.limit / players)
            hub.set_mix(gain=level / 100., muted=mix.muted,
                        sources={peer: mix.source(self.raw, peer) for peer in tuple(hub.streams)})

    def _apply_live_gains(self):
        """Apply per-computer and master volumes/mutes immediately without restarting streams."""
        if not feature_flags.AUDIO_SWITCH_ENABLED or 'hear_controlled' not in self.raw:
            return
        self._apply_output_gains()
        prefs = desktop_preferences(self.raw)
        send_gain = local_gain(prefs)
        send_muted = bool(prefs.get('local_muted', False))
        for (direction, peer), managed in list(self.product.streams.items()):
            if direction == 'send':
                worker = getattr(managed, 'worker', None)
                if worker is not None and callable(getattr(worker, 'set_gain', None)):
                    worker.set_gain(send_gain)
                    worker.set_muted(send_muted)
                self._configure_programmes(worker, peer)

    def _can_mix(self):
        return (feature_flags.audio_mixer_enabled()
                and self._state.get('supports_per_app_routing')
                and self._state.get('supports_other_apps_exclusion')
                and callable(getattr(self.adapter, 'capture_program', None)))

    def _needs_programmes(self, prefs, switch):
        # A plain Follow visit keeps its existing capture until the user changes
        # local monitoring. Never mute the whole system to silence the shared apps.
        monitor = (shared_here_edited(prefs)
                   and (self.platform in ('macos', 'windows') or feature_flags.audio_local_level_enabled())
                   and self._state.get('supports_per_app_remote_only'))
        return bool(has_programme_routes(prefs) or ((switch or monitor) and self._can_mix()))

    def _refresh_programmes(self):
        with self.lock:
            streams = [(peer, stream)
                       for (direction, peer), stream in self.product.streams.items()
                       if direction == 'send']
        # A PID can move from one still-live mix to another. Restore the old
        # session guard first, even if discovery fails on the new destination.
        for _, stream in streams:
            capture = getattr(getattr(stream, 'worker', None), 'capture', None)
            if isinstance(capture, ProgrammeCapture):
                capture.release_withdrawn()
        for peer, stream in streams:
            worker = getattr(stream, 'worker', None)
            capture = getattr(worker, 'capture', None)
            if isinstance(capture, ProgrammeCapture):
                try:
                    capture.refresh()
                    capture.apply_local_levels()
                except (PermissionError, UnsupportedTapFormatError) as error:
                    if worker is not None:
                        worker.error = str(error)
                        worker.error_cause = without_frames(error)
                    capture.bus.close()
                    key = None
                    with self.lock:
                        for link_key, link in self.links.items():
                            if link.peer == peer and any(
                                    link.handles.get(ident) is stream.channel
                                    for ident in link.handles):
                                key = link_key
                                break
                    if key is not None:
                        self._failure(key, peer, stream.channel)

    def _apply_local_levels(self):
        """Follow the local level between discovery passes. Run on the control thread only."""
        if not feature_flags.audio_local_level_enabled():
            return
        with self.lock:
            captures = [getattr(stream.worker, 'capture', None)
                        for (direction, _), stream in self.product.streams.items() if direction == 'send']
        for capture in captures:
            if isinstance(capture, ProgrammeCapture):
                capture.apply_local_levels()

    def _local_playback_problem(self):
        problems = {capture.local_playback_problem()
                    for (direction, _), stream in self.product.streams.items() if direction == 'send'
                    and isinstance(capture := getattr(stream.worker, 'capture', None), ProgrammeCapture)}
        return next((problem for problem in (LOCAL_FULL, LOCAL_SILENT) if problem in problems), '')

    def _reset_switch_output(self):
        for link in self.links.values():
            link.switch_holds.pop('receive', None)
            for ident in tuple(link.switch_streams):
                if link.streams.get(ident, ('',))[0] == 'receive':
                    self._stop_stream(link, ident, notify=True, kind='audio_device_change')

    @staticmethod
    def _reset_switch_direction(link, direction):
        link.switch_holds.pop(direction, None)
        link.switch_deadlines.pop(direction, None)
        if direction == 'receive':
            link.sender_refused = False

    def _reset_changed_routes(self, raw, changed):
        send_changes = set()
        if changed & {'local_route', 'local_muted', 'app_routes', 'other_apps'}:
            send_changes = standalone_send_targets(self.raw) ^ standalone_send_targets(raw)
        for link in self.links.values():
            if link.peer in send_changes:
                self._reset_switch_direction(link, 'send')
            if 'peer_routes' in changed:
                old = effective_peer_route(self.raw, link.peer)
                new = effective_peer_route(raw, link.peer)
                if old['play_on'] != new['play_on'] or old['muted'] != new['muted']:
                    self._reset_switch_direction(link, 'receive')

    def _fixed_send_agreed(self, link):
        return (link.peer in self.product.standalone_send_peers
                and link.remote_switch_route.get('want_receive') is True)

    def _refresh_switch(self):
        """Reconcile standalone virtual audio switch peers, routes, and peer advertisements."""
        self._switch_links = set()
        self.product.setup_switch_sources = set()
        if not feature_flags.AUDIO_SWITCH_ENABLED or 'hear_controlled' not in self.raw:
            self.product.standalone_peers = set()
            self.product.standalone_send_peers = set()
            self.product.standalone_receive_peers = set()
            return
        prefs = desktop_preferences(self.raw)
        approved_links = {}
        send_allowed, mutual = set(), set()
        for key, link in self.links.items():
            if not link.switch_capable or link.session._media_revoked or link.peer in self._excluded_peers:
                continue
            peer = link.peer
            agreed = self.approvals.active_grant(key) is not None
            paired = self._setup_link(link)
            outgoing = self._setup_out.get(peer, {})
            # A playback grant never authorises capture in the opposite direction.
            send = (paired and outgoing['audio_switch_receive'] == 'allowed'
                    if 'audio_switch_receive' in outgoing else agreed)
            receive = paired and 'audio_switch_receive' in self._setup_in[peer]
            if agreed:
                mutual.add(peer)
            if send:
                send_allowed.add(peer)
            if receive:
                self.product.setup_switch_sources.add(peer)
            if agreed or send or receive:
                approved_links[key] = link
                self._switch_links.add(key)
        approved_peers = {link.peer for link in approved_links.values()}
        # Approval alone never authorises a remote pull or a wider capture.
        if self._can_mix():
            send_peers = standalone_send_targets(prefs, send_allowed)
        else:
            target = standalone_device_target(prefs)
            send_peers = {target} if target in send_allowed else set()
        receive_peers = standalone_receive_sources(prefs, mutual) | self.product.setup_switch_sources

        self.product.standalone_peers = approved_peers
        self.product.standalone_send_peers = send_peers
        self.product.standalone_receive_peers = receive_peers

        # Stop any active standalone switch streams that are no longer desired or approved.
        for key, link in self.links.items():
            if key not in approved_links:
                link.switch_blocker_sent = ''
                link.remote_switch_states.clear()
                link.switch_deadlines.clear()
            elif (self._fixed_send_agreed(link) and self._automatic_visit(key) is not None
                  and self.product.automatic == (link.peer, 'controlled')):
                # One stereo slot per direction. A newly agreed fixed mix can
                # carry Follow inputs, but a visit alone cannot carry fixed ones.
                for ident in tuple(link.automatic_streams):
                    if stream_kind(ident) == STREAM_KIND_PLAYBACK:
                        self._stop_stream(link, ident, notify=True, kind='audio_route')
            for ident in tuple(link.switch_streams):
                entry = link.streams.get(ident)
                pending = link.pending.get(ident)
                opening = self._opening.get((key, ident))
                # The pending offer has been consumed while a device opens.
                # A gain edit must not look like a withdrawn route in this gap.
                direction = (entry[0] if entry is not None else
                             opening[2] if opening is not None else
                             'send' if pending is not None else '')
                keep = (key in approved_links and (
                    (direction == 'send' and link.peer in send_peers)
                    or (direction == 'receive' and link.peer in receive_peers)))
                if not keep:
                    self._stop_stream(link, ident, notify=True, kind='audio_route')

        # Advertise our standalone route intent to every switch-capable approved peer when changed.
        duplex = bool(self._state.get('supports_duplex_all_apps', False))
        per_app = feature_flags.audio_mixer_enabled() and bool(self._state.get('supports_per_app_routing'))
        for link in approved_links.values():
            peer = link.peer
            listening = (peer in receive_peers and not self.raw['playback_muted']
                         and not effective_peer_route(prefs, peer)['muted'])
            payload_key = (listening, peer in send_peers, duplex, per_app)
            if link.switch_route_sent != payload_key:
                # Route, status and stop messages share the peer's replay counter.
                link.sequence += 1
                msg = dict(
                    type='audio_switch_route',
                    version=1,
                    sequence=link.sequence,
                    want_receive=payload_key[0],
                    want_send=payload_key[1],
                    duplex=payload_key[2],
                    per_app=payload_key[3],
                )
                if link.post(msg):
                    link.switch_route_sent = payload_key
            # Share only a listening computer's fixed refusal code, never device names or native errors.
            blocker = ((link.switch_holds.get('receive') or self.product.standalone_blocker('receive', peer))
                       if listening and link.remote_switch_route.get('want_send') else '')
            # Keep detailed local-only blockers local. Older peers only accept fixed blocker codes.
            blocker = self._wire_blocker(blocker)
            for direction, wanted in (
                    ('receive', listening and link.remote_switch_route.get('want_send') is not False),
                    ('send', peer in send_peers and link.remote_switch_route.get('want_receive') is not False
                     and not link.remote_switch_states.get('sound', {}).get('reason'))):
                if (not wanted or (direction, peer) in self.product.streams
                        or self.product.standalone_blocker(direction, peer)):
                    link.switch_deadlines.pop(direction, None)
                else:
                    link.switch_deadlines.setdefault(direction, time.monotonic() + OFFER_SECONDS)
            if ('receive', peer) in self.product.streams:
                link.sender_refused = False
            if blocker != link.switch_blocker_sent:
                link.sequence += 1
                status = dict(type='audio_switch_state', version=1, sequence=link.sequence, row='sound', state='idle')
                if blocker:
                    status.update(state='blocked', reason=blocker)
                if link.post(status):
                    link.switch_blocker_sent = blocker

    def _start_switch(self):
        if (not feature_flags.AUDIO_SWITCH_ENABLED or 'hear_controlled' not in self.raw
                or time.monotonic() < self._switch_retry_at):
            return
        for key, link in self.links.items():
            if (not link.switch_capable or link.peer not in self.product.standalone_peers
                    or key not in self._switch_links
                    or link.peer not in self.product.standalone_send_peers
                    or link.remote_switch_route.get('want_receive') is False
                    or link.remote_switch_states.get('sound', {}).get('reason')
                    or 'send' in link.switch_holds
                    or self.product.standalone_blocker('send', link.peer)
                    or any(self._has_pending_kind(other, STREAM_KIND_PLAYBACK)
                           for other in self.links.values() if other.peer == link.peer)
                    or ('send', link.peer) in self.product.streams):
                continue
            if time.monotonic() >= link.switch_deadlines.get('send', float('inf')):
                link.switch_holds['send'] = 'connection_timeout'
                continue
            sock = self._socket()
            ident = None
            try:
                self._switch_route_counter += 1
                route_id = self._switch_route_counter
                offer = link.session.audio_offer(
                    make_stream_id(STREAM_KIND_PLAYBACK),
                    sock.getsockname()[1],
                    switch_route=route_id,
                )
                ident = offer['stream']
                link.switch_streams.add(ident)
                link.pending[ident] = sock, offer, time.monotonic()
                if link.post(offer):
                    continue
            except (OSError, ValueError, protocol.ProtocolError):
                LOGGER.debug('Standalone switch audio offer failed', exc_info=True)
            if ident is not None:
                self._stop_stream(link, ident)
            else:
                sock.close()
            link.switch_holds['send'] = 'worker_failed'

    @staticmethod
    def _forget_switch(link, ident):
        if ident in link.switch_streams:
            link.switch_streams.discard(ident)
            link.handles.pop(ident, None)
            link.cancelled.discard(ident)
            link.session.retire_switch_audio(ident)

    def _mixer_levels_locked(self, include_programmes):
        peer_levels = {}
        master_level = local_level = 0.0
        for hub in (self.backend.switch_hub, self.backend.automatic_hub, self.backend.hub):
            if hub is not None:
                for peer, level in hub.source_levels().items():
                    peer_levels[peer] = max(peer_levels.get(peer, 0.0), level)
                master_level = max(master_level, hub.master_level())
        sending, receiving = [], []
        programme_levels = {}
        for (direction, peer), managed in self.product.streams.items():
            if direction == 'receive':
                receiving.append(peer)
            elif direction == 'send':
                sending.append(peer)
                # App meters are upstream of the send fader, so an app can be
                # active while the outgoing mix is silent.
                local_level = max(local_level, getattr(managed.worker, 'level', 0.0))
                capture = getattr(managed.worker, 'capture', None)
                if include_programmes and isinstance(capture, ProgrammeCapture):
                    for name, level in capture.programme_levels().items():
                        programme_levels[name] = max(level, programme_levels.get(name, 0.0))
        return dict(local_level=round(local_level, 3), master_level=round(master_level, 3),
                    peer_levels=peer_levels, programme_levels=programme_levels,
                    active_send_peers=sorted(sending), active_receive_peers=sorted(receiving))

    def mixer_levels(self, *, include_programmes=False):
        """Read published meters only. Skip a tick if routing owns the lock."""
        if not feature_flags.audio_mixer_enabled() or not self.lock.acquire(blocking=False):
            return None
        try:
            return self._mixer_levels_locked(include_programmes)
        finally:
            self.lock.release()

    def switch_status(self):
        """Return live standalone audio switch, mixer levels, and capability state for the UI."""
        if not feature_flags.AUDIO_SWITCH_ENABLED:
            return {}
        with self.lock:
            prefs = desktop_preferences(self.raw)
            links_by_peer = {peer: dict(connected=True, switch_capable=False)
                             for peer in self._soundless_links.values()}
            for key, link in self.links.items():
                if link.session._media_revoked:
                    continue
                send_live = ('send', link.peer) in self.product.streams
                recv_live = ('receive', link.peer) in self.product.streams
                send_starting = any(stream_kind(ident) == STREAM_KIND_PLAYBACK for ident in link.pending)
                send_blocker = ('' if send_live else
                                self._shown_blocker(('switch', key, 'send'), link.switch_holds.get('send', ''))
                                or (self.product.standalone_blocker('send', link.peer)
                                    if link.peer in self.product.standalone_send_peers else ''))
                recv_blocker = ('' if recv_live else
                                self._shown_blocker(('switch', key, 'receive'), link.switch_holds.get('receive', ''))
                                or (self.product.standalone_blocker('receive', link.peer)
                                    if link.peer in self.product.standalone_receive_peers else ''))
                if (not recv_live and not recv_blocker
                        and time.monotonic() >= link.switch_deadlines.get('receive', float('inf'))):
                    recv_blocker = 'sound_timeout'
                outgoing = self._setup_out.get(link.peer, {})
                links_by_peer[link.peer] = dict(
                    connected=True,
                    switch_capable=link.switch_capable,
                    approval_capable=protocol.AUDIO_APPROVAL_CAPABILITY in link.peer_caps,
                    approved=key in self._switch_links,
                    receive_approved=key in self._switch_links and link.peer in self.product.standalone_receive_peers,
                    setup_decision=(outgoing['audio_switch_receive'] or 'ask'
                                    if 'audio_switch_receive' in outgoing and self._setup_link(link) else None),
                    setup_receive=link.peer in self.product.setup_switch_sources,
                    playback_decision=(self._playback_decisions.get(link.peer) if self._setup_link(link) else None),
                    approval=self.approvals.snapshot(link.peer),
                    remote_route=dict(link.remote_switch_route),
                    remote_blocker=link.remote_switch_states.get('sound', {}).get('reason', ''),
                    sound_limit=link.sound_limit,
                    send_live=send_live,
                    receive_live=recv_live,
                    send_starting=send_starting and not send_live,
                    send_blocker=send_blocker,
                    receive_blocker=recv_blocker,
                )
            mixer = feature_flags.audio_mixer_enabled()
            caps = dict(
                mac_tap_no_blackhole=bool(self._state.get('mac_tap_no_blackhole')),
                tap_only_clock_available=bool(self._state.get('tap_only_clock_available')),
                supports_duplex_all_apps=bool(self._state.get('supports_duplex_all_apps')),
                supports_per_app_routing=mixer and bool(self._state.get('supports_per_app_routing')),
                supports_per_app_remote_only=mixer and bool(self._state.get('supports_per_app_remote_only')),
                supports_other_apps_exclusion=mixer and bool(self._state.get('supports_other_apps_exclusion')),
                supports_local_level=(feature_flags.audio_local_level_enabled()
                                      and bool(self._state.get('supports_local_level'))),
            )
            local_send_blocker = ''
            for peer in self.product.standalone_send_peers:
                blocker = self.product.standalone_blocker('send', peer)
                if blocker and blocker != 'muted':
                    local_send_blocker = blocker
                    break
            local_receive_blocker = ''
            for peer in self.product.standalone_receive_peers:
                blocker = self.product.standalone_blocker('receive', peer)
                if blocker and blocker != 'muted':
                    local_receive_blocker = blocker
                    break
            return dict(
                available=self.available,
                platform=self.platform,
                capabilities=caps,
                resolved_output=self.product.standalone_output(self._state),
                local_playback_problem=self._local_playback_problem(),
                **self._mixer_levels_locked(include_programmes=True),
                peer_links=links_by_peer,
                focused_peer=(self.product.focused_peer
                              or (self.links[self._automatic[0][0]].peer
                                  if self._automatic is not None and self._automatic[0][0] in self.links else '')),
                local_send_blocker=local_send_blocker,
                local_receive_blocker=local_receive_blocker,
                paused=bool(self.product._paused),
                visit_follows=(self.product.automatic is not None
                               and self.product.visit_preferences(self.product.automatic[0], self.raw).get('local_route')
                               == ROUTE_FOLLOW),
                prefs=prefs,
            )

    @staticmethod
    def _wire_blocker(reason, link=None):
        if not reason:
            return ''
        if reason == 'windows_11_required':
            return 'backend_unavailable'
        if reason == 'play_on_here' and link is not None and not link.play_on_capable:
            return 'muted'
        return reason if reason in protocol.AUDIO_BLOCKERS else 'worker_failed'

    def _is_unsupported_format_error(self, error):
        return self.platform == 'macos' and is_unsupported_tap_format_error(error)

    def _start_error_blocker(self, direction, error):
        if isinstance(error, PermissionError):
            return {
                'send': 'sound_permission_denied',
                'mic_send': 'mic_permission_denied',
                'receive': 'playback_permission_denied',
            }.get(direction, 'worker_failed')
        if direction == 'send' and self._is_unsupported_format_error(error):
            return 'unsupported_sound_format'
        return 'worker_failed'

    def _automatic_visit(self, key):
        current = self._automatic
        return current if current is not None and current[0][0] == key else None

    def _automatic_local_status(self, link, row):
        visit = self._automatic
        direction = AUTOMATIC_DIRECTIONS[visit[0][3]][row]
        if self._automatic_snapshot_visit is not visit:
            return ('starting', '')
        blocker = self.product.automatic_blocker(direction, link.peer) or self._automatic_holds.get(direction)
        if blocker:
            return ('blocked', blocker)
        for ident, (stream_direction, _) in link.streams.items():
            if stream_direction != direction or ident not in link.automatic_streams or ident in link.cancelled:
                continue
            managed = self.product.streams.get((direction, link.peer))
            if managed is not None and (getattr(managed.worker, 'sent', 0)
                                        or getattr(managed.worker, 'delivered', False)):
                return ('started', ident)
        return ('starting', '')

    def automatic_status(self, peer=None, *, peer_connected=False, peer_caps=()):
        """Read the Audio page model without discovering devices or requesting permissions."""
        with self.lock:
            if not self.enabled or not self._codec_available:
                reason = tr(self._unavailable_reason) if self._unavailable_reason else ''
                return dict(peer='', state='unavailable', role=None, rows={}, virtual_mic_name='', reason=reason)
            if self.sound_limit == 'macos_14_2_required':
                return dict(peer='', state='unavailable', role=None, rows={}, virtual_mic_name='',
                            reason='', limit=self.sound_limit)
            visit = self._automatic
            link = self.links.get(visit[0][0]) if visit else None
            if link is None or link.session._media_revoked or (peer is not None and peer != link.peer):
                control = self._control_visit
                controlling = self.links.get(control[0]) if control is not None else None
                peer = peer or (controlling.peer if controlling is not None else '')
                approval = self.approvals.snapshot(peer)
                attached = next((item for item in self.links.values() if item.peer == peer
                                 and not item.session._media_revoked), None)
                caps = attached.peer_caps if attached else peer_caps
                if (attached or peer_connected) and protocol.AUDIO_APPROVAL_CAPABILITY not in caps:
                    state = 'manual_only' if CAPABILITY in caps else 'unsupported'
                elif approval.mode == 'automatic' and approval.state == 'approved':
                    state = 'ready' if attached else 'disconnected'
                else:
                    state = 'revoked' if approval.revoked else approval.state
                role = control[3] if controlling is not None and controlling.peer == peer else None
                refusal = attached.legacy_refusal if attached else ()
                if not peer:
                    attached = next((item for item in self.links.values()
                                     if item.legacy_refusal and not item.session._media_revoked), None)
                    if attached is not None:
                        peer, refusal = attached.peer, attached.legacy_refusal
                return dict(peer=peer, state=state, role=role, rows={}, virtual_mic_name='',
                            legacy_refusal=refusal)
            rows = {}
            role = visit[0][3]
            for row in protocol.AUDIO_ROWS:
                local = self._automatic_local_status(link, row)
                if local[0] != 'started':
                    shown = self._shown_blocker(('automatic', AUTOMATIC_DIRECTIONS[role][row]), local[1])
                    local = ('blocked', shown) if shown else ('starting', '')
                remote = self._automatic_status_remote.get(row, ('starting', ''))
                blockers = [(value, owner) for (state, value), owner in ((local, 'local'), (remote, 'remote'))
                            if state == 'blocked']
                if blockers:
                    reason, owner = min(blockers, key=lambda item: protocol.AUDIO_BLOCKERS.index(
                        'play_on_here' if item[0] == 'approval_required' else self._wire_blocker(item[0])))
                    if (row == 'sound' and role == 'controller' and owner == 'remote'
                            and reason == 'backend_unavailable' and link.sound_limit):
                        reason = link.sound_limit
                    state = 'muted' if reason == 'muted' else 'paused' if reason == 'paused' else 'blocked'
                    rows[row] = dict(state=state, reason=reason, owner=owner)
                else:
                    state = 'live' if local[0] == 'started' and local == remote else 'starting'
                    rows[row] = dict(state=state, reason='', owner='')
                    if (row == 'sound' and state == 'starting' and self._sound_deadline is not None
                            and time.monotonic() >= self._sound_deadline):
                        rows[row] = dict(state='blocked', reason='connection_timeout', owner='local')
            endpoint = self.product.automatic_output('mic_receive') if role == 'controlled' else ''
            name = self._state.get('virtual_mic_input_name', '')
            if endpoint and not name:
                name = next((row.get('name', '') for row in self._state.get('mic_outputs', ())
                             if row.get('id') == endpoint), endpoint)
            return dict(peer=link.peer, state='active', role=role, rows=rows,
                        names_play_on=link.play_on_capable and not link.remote_switch_route.get('want_send'),
                        virtual_mic_name=name if endpoint else '')

    def report_audio_problem(self, peer, reason, owner='remote'):
        if self.notice is None:
            return
        with self.lock:
            if (peer not in self._names or peer in self._excluded_peers
                    or not (self.raw.get('hear_controlled') or self.raw.get('mic_enabled'))):
                return
            message = route_problem(self._names[peer], reason, owner, notice=True)
            if not self._notices.allow(message):
                return
        try:
            self.notice(message)
        except Exception:
            LOGGER.debug('Could not show audio notice', exc_info=True)

    def _report_problem(self):
        """Alert the controller once when a requested route becomes blocked during a visit."""
        with self.lock:
            visit = self._control_visit
            if not visit or visit[3] != 'controller' or 'hear_controlled' not in self.raw:
                self._last_problem = None
                return
            status = self.automatic_status()
            peer = status['peer']
            problem = None
            for row, setting in (('sound', 'hear_controlled'), ('mic', 'mic_enabled')):
                if not self.raw.get(setting):
                    continue
                task = status['rows'].get(row, {})
                if task.get('state') in ('blocked', 'paused') or (
                        task.get('state') == 'muted' and task['owner'] == 'remote'):
                    reason = task['reason']
                    if row == 'sound' and reason == 'muted':
                        reason = 'sound_muted' if status.get('names_play_on') else 'sound_kept'
                    problem = peer, reason, task['owner']
                    break
                if status['state'] == 'manual_only':
                    problem = peer, 'unsupported', 'remote'
                    break
            now = time.monotonic()
            if problem != self._seen_problem[0]:
                self._seen_problem = problem, now
            if problem is None:
                if any(task.get('state') == 'starting' for task in status['rows'].values()):
                    return
            elif (problem[1] in ('paused', 'worker_failed')
                    and now - self._seen_problem[1] < PROBLEM_NOTICE_SECONDS):
                return
            if problem == self._last_problem:
                return
            self._last_problem = problem
        if problem:
            self.report_audio_problem(*problem)

    def _post_automatic_status(self, link, kind, row, **fields):
        if link.session._media_revoked:
            return False
        link.sequence += 1
        try:
            return bool(link.post(dict(type=kind, version=1, control_route=self._automatic[0][2],
                                       sequence=link.sequence, row=row, **fields)))
        except (OSError, ValueError, protocol.ProtocolError):
            LOGGER.debug('Automatic audio status could not reach its peer', exc_info=True)
            return False

    def _publish_automatic_status(self):
        if self._automatic is None:
            return
        link = self.links[self._automatic[0][0]]
        now = time.monotonic()
        # The peer can confirm its visit just after the first publication.
        if now >= self._automatic_status_refresh_at:
            self._automatic_status_sent.clear()
            self._automatic_status_refresh_at = now + 2.
        for row in protocol.AUDIO_ROWS:
            status = state, value = self._automatic_local_status(link, row)
            if row == 'sound':
                remote = self._automatic_status_remote.get(row, ('starting', ''))
                if state == 'blocked' or remote[0] == 'blocked' or (state == 'started' and status == remote):
                    self._sound_deadline = None
                elif self._sound_deadline is None:
                    self._sound_deadline = now + OFFER_SECONDS
            wire_value = self._wire_blocker(value, link) if state == 'blocked' else value
            wire_status = state, wire_value
            if self._automatic_status_sent.get(row) == wire_status:
                continue
            fields = dict(state=state)
            if state != 'starting':
                fields['reason' if state == 'blocked' else 'stream'] = wire_value
            if self._post_automatic_status(link, 'audio_follows_status', row, **fields):
                self._automatic_status_sent[row] = wire_status

    def retry_automatic(self, row):
        """Retry just this row's local readiness, with silent discovery only."""
        with self.lock:
            if self._automatic is None or row not in protocol.AUDIO_ROWS:
                return False
            direction = AUTOMATIC_DIRECTIONS[self._automatic[0][3]][row]
            self._automatic_holds.pop(direction, None)
            if row == 'sound':
                self._sound_deadline = None
            self._automatic_retry_at = 0.
            return self._enqueue(('retry_automatic', self._automatic))

    def sound_capture_setup(self):
        """Expose the Mac's capture permission while Audio is open, even before a visit."""
        with self.lock:
            if (not self.enabled or not self._codec_available or self.stop.is_set()
                    or not callable(getattr(self.adapter, 'system_audio_permission', None))):
                return None
            self._sound_permission_viewed_at = time.monotonic()
            state = self._state.get('sound_setup_permission')
            if state == 'ready':
                self._record_sound_permission_granted()
                return None
            if state in ('not_determined', 'denied'):
                reason = 'sound_permission_required' if state == 'not_determined' else 'sound_permission_denied'
                snapshot = dict(self._state, sound_permission_stale=self.sound_permission_stale(state))
                return self.product.local_automatic_fix(reason, snapshot)
            return None

    def request_sound_capture_setup(self, *, confirmed=False):
        with self.lock:
            if (not confirmed or not self.enabled or not self._codec_available or self.stop.is_set()
                    or self._automatic_permission_pending
                    or self._state.get('sound_setup_permission') != 'not_determined'):
                return False
            self._automatic_permission_pending = True
        try:
            return self.adapter.request_automatic_permission('send', '')
        finally:
            with self.lock:
                self._automatic_permission_pending = False
                if self._automatic is not None and self._automatic[0][3] == 'controlled':
                    self.retry_automatic('sound')
                else:
                    self._outputs_changed()

    def mic_capture_setup(self):
        """Expose the Mac's microphone permission when Share microphone is on, even before a visit."""
        with self.lock:
            if (not self.enabled or not self._codec_available or self.stop.is_set()
                    or not self.product.settings.get('mic_enabled')
                    or not callable(getattr(self.adapter, 'mic_permission_status', None))):
                return None
            self._mic_permission_viewed_at = time.monotonic()
            state = self._state.get('mic_setup_permission')
            if state in ('not_determined', 'denied'):
                reason = 'mic_permission_required' if state == 'not_determined' else 'mic_permission_denied'
                return self.product.local_automatic_fix(reason, self._state)
            return None

    def request_mic_capture_setup(self, *, confirmed=False):
        with self.lock:
            if (not confirmed or not self.enabled or not self._codec_available or self.stop.is_set()
                    or self._automatic_permission_pending
                    or self._state.get('mic_setup_permission') != 'not_determined'):
                return False
            self._automatic_permission_pending = True
        try:
            return self.adapter.request_automatic_permission('mic_send', '')
        finally:
            with self.lock:
                self._automatic_permission_pending = False
                if self._automatic is not None and self._automatic[0][3] == 'controller':
                    self.retry_automatic('mic')
                else:
                    self._outputs_changed()

    def request_automatic_permission(self, row, peer, reason, *, confirmed=False):
        """Only a confirmed local task may open a native capture permission prompt."""
        with self.lock:
            request = getattr(self.adapter, 'request_automatic_permission', None)
            if (not confirmed or request is None or self.stop.is_set()
                    or self._automatic_permission_pending or self._automatic is None):
                return False
            model = self.automatic_status()
            task = model['rows'].get(row, {})
            if (model['peer'], task.get('reason'), task.get('owner'), task.get('state')) != (
                    peer, reason, 'local', 'blocked') or reason not in (
                    'mic_permission_required', 'sound_permission_required'):
                return False
            visit = self._automatic
            direction = AUTOMATIC_DIRECTIONS[visit[0][3]][row]
            endpoint = self.product.automatic_endpoint(direction, self._state)
            self._automatic_permission_pending = True
        try:
            return request(direction, endpoint)
        finally:
            with self.lock:
                self._automatic_permission_pending = False
                if self._automatic is visit:
                    self.retry_automatic(row)
                elif not self.stop.is_set():
                    self._outputs_changed()

    def local_automatic_fix(self, row):
        """Describe a current local repair for a user-initiated UI action."""
        with self.lock:
            task = self.automatic_status()['rows'].get(row)
            if not task or task['owner'] != 'local' or task['state'] != 'blocked':
                return None
            snapshot = (dict(self._state, sound_permission_stale=self.sound_permission_stale())
                        if row == 'sound' else self._state)
            return self.product.local_automatic_fix(task['reason'], snapshot)

    def show_remote_audio_fix(self, row):
        """Ask the peer to highlight its existing Audio task. Never invoke a fix here."""
        with self.lock:
            task = self.automatic_status()['rows'].get(row)
            if not task or task['owner'] != 'remote' or task['state'] not in ('blocked', 'paused'):
                return False
            link = self.links[self._automatic[0][0]]
            return self._post_automatic_status(link, 'audio_follows_highlight', row,
                                               reason=self._wire_blocker(task['reason'], link))

    def take_audio_fix_highlight(self):
        """Consume a current-visit request as (peer, row, reason) on the UI thread."""
        with self.lock:
            task, self._automatic_highlight = self._automatic_highlight, None
            if task is not None and self._automatic is not None:
                link = self.links[self._automatic[0][0]]
                peer, row, reason = task
                if (link.peer == peer and not link.session._media_revoked
                        and self._automatic_local_status(link, row) == ('blocked', reason)):
                    return task
            return None

    def _receive_automatic_status(self, link, message):
        row = message['row']
        if message['type'] == 'audio_follows_highlight':
            reason = message['reason']
            local_state, local_reason = self._automatic_local_status(link, row)
            if local_state == 'blocked' and (local_reason == reason or self._wire_blocker(local_reason, link) == reason):
                self._automatic_highlight = link.peer, row, local_reason
                if self.fix_highlighted is not None:
                    self.fix_highlighted()
            return
        state = message['state']
        self._automatic_status_remote[row] = state, message.get('reason', message.get('stream', ''))
        if row == 'sound' and self._sound_trial is not None and self._automatic_status_remote[row] == ('blocked', 'muted'):
            self._sound_trial = None
            self._refresh_automatic()

    def detach(self, key):
        with self.lock:
            self._soundless_links.pop(key, None)
            link = self.links.get(key)
            if link is None:
                return
            if self._hear_prompt is not None and self._hear_prompt[:2] == (key, link.session):
                self._hear_prompt = None
            self.end_control(key, link.session)
            self._generation += 1
            self._revoke(link)
            self._stop_link(link)
            self.links.pop(key, None)
            self.approvals.detach(key)
            self._refresh_setup()
            if not any(other.peer == link.peer for other in self.links.values()):
                self._peer_holds.pop(link.peer, None)
            self._refresh_switch()
            self.product.configure(self.raw, self._peers())
        self._approval_changed(link.peer)

    def _approval_changed(self, peer):
        with self.lock:
            self._refresh_automatic()
            self._refresh_switch()
        self._enqueue(('refresh',))
        if self.approval_changed is not None:
            self.approval_changed(peer)

    def needs_sound_answer(self, peer):
        with self.lock:
            state = self.approvals.snapshot(peer)
            return (state.state == 'incoming' and local_route_undecided(self.raw)
                    and (self.raw.get('local_route') == ROUTE_FOLLOW
                         or any(link.peer == peer and link.switch_capable for link in self.links.values()))
                    and self.approvals.request_purpose(peer, state.request) != 'other')

    def allow_visit_sound(self, peer):
        with self.lock:
            changed = (self.product.automatic == (peer, 'controlled')
                       and self.product.automatic_blocker('send', peer) == 'approval_required'
                       and self.approvals.allow_sound(peer))
        if changed:
            self._approval_changed(peer)
        return changed

    def respond_to_audio_approval(self, peer, request, *, allow, automatic=False):
        with self.lock:
            question, visit = self._sound_question, self._control_visit
            unnamed = self.approvals.request_purpose(peer, request) == ''
            changed = self.approvals.respond(peer, request, allow=allow, sound=not automatic)
            if (changed and allow and not automatic and unnamed and visit is not None
                    and question == (request, visit) and visit[3] == 'controlled'):
                self._sound_trial = request, visit
        if changed:
            self._approval_changed(peer)
        return changed

    def retry_expired_audio_approval(self, peer, request):
        changed = self.approvals.request(peer, expired_request=request)
        if changed:
            self._approval_changed(peer)
        return changed

    def set_approval_mode(self, peer, mode):
        changed = self.approvals.set_mode(peer, mode)
        if changed:
            self._approval_changed(peer)
        return changed

    def revoke_audio_approval(self, peer):
        changed = self.approvals.revoke(peer)
        if changed:
            self._approval_changed(peer)
        return changed

    def _queue_approval(self, session, post, message):
        if self.stop.is_set():
            return False
        try:
            self._approval_outbox.put_nowait((session, post, message))
        except queue.Full:
            return False
        try:
            if threading.current_thread() is not self.thread:
                self.events.put_nowait(("approval",))
        except queue.Full:
            pass
        return True

    def _send_approvals(self):
        offer = self.hear_prompt()
        if offer and time.monotonic() >= self.hear_prompt_deadline(offer):
            self.respond_to_hear_prompt(offer, allow=False)
        for peer in self.approvals.refresh():
            self._approval_changed(peer)
        for _ in range(self._approval_outbox.qsize()):
            try:
                session, post, message = self._approval_outbox.get_nowait()
            except queue.Empty:
                break
            if not self.approvals.attached(session):
                continue
            try:
                sent = post(message)
            except (OSError, ValueError):
                sent = False
            if not sent:
                self.approvals.post_failed(session, message)
        with self.lock:
            self._refresh_automatic()
            self._refresh_switch()

    @staticmethod
    def _valid(message):
        if (not isinstance(message, dict) or getattr(message, 'malformed', False)
                or not isinstance(message.get('type'), str)
                or message.get('type') not in CONTROL_TYPES):
            return False
        kind = message['type']
        if kind in protocol.AUDIO_STATUS_TYPES:
            return protocol.read_audio_status(message)
        if kind == 'audio_switch_route':
            return protocol.read_audio_switch_route(message) is not None
        if kind == 'audio_switch_state':
            return protocol.read_audio_switch_state(message) is not None
        if kind in RENEW_TYPES:
            try:
                protocol.read_audio_renew(message, kind)
                return True
            except (ValueError, protocol.ProtocolError):
                return False
        if kind in ('audio_offer', 'audio_accept'):
            try:
                protocol._read_audio_control(message, kind)
                return True
            except (ValueError, protocol.ProtocolError):
                return False
        if kind == 'audio_stop':
            try:
                protocol.read_audio_stop(message)
                return True
            except (ValueError, protocol.ProtocolError):
                return False
        return (set(message) == {'type', 'version', 'stream', 'sequence'}
                and type(message['version']) is int and message['version'] == 1
                and protocol.read_id(message['stream']) is not None
                and type(message['sequence']) is int and 1 <= message['sequence'] <= 2**32)

    def handle(self, key, message):
        if (isinstance(message, dict) and isinstance(message.get('type'), str)
                and message['type'] in protocol.AUDIO_APPROVAL_TYPES):
            if self.stop.is_set() or not self.approvals.handle(key, message):
                return False
            if message['type'] == 'audio_approval_request':
                with self.lock:
                    self._sound_question = message['request'], self._control_visit
            self._approval_changed(message["source"])
            if message['type'] == 'audio_approval_decline':
                self.report_audio_problem(message['source'], 'declined')
            elif message['type'] == 'audio_approval_expired':
                self.report_audio_problem(message['source'], 'expired')
            elif message['type'] == 'audio_approval_permission_needed':
                self.report_audio_problem(message['source'], 'permission_needed')
            return True
        if not self.enabled or not self._valid(message):
            return False
        # Native starts never own this lock, and a competing reader is dropped rather
        # than waiting on the keyboard path. The worker rechecks the attachment later.
        # A renewal is the exception: dropping one ends the live stream once its reply is due,
        # and it arrives once per 45 s, so its reader may wait briefly for the other reader.
        admitted = (self.admission_lock.acquire(timeout=1.) if message['type'] in RENEW_TYPES
                    else self.admission_lock.acquire(blocking=False))
        if not admitted:
            return False
        try:
            link = self.links.get(key)
            if link is None or link.session._media_revoked:
                return False
            visit = self._automatic_visit(key)
            route = message.get('control_route')
            if route is not None and (visit is None or route != visit[0][2]):
                return False
            if message['type'] == 'audio_stop' and 'reason' in message and not link.refusal_capable:
                return False
            now = time.monotonic()
            if message['type'] in protocol.AUDIO_STATUS_TYPES or message['type'] in protocol.AUDIO_SWITCH_TYPES:
                # Readiness churn on a crossing or switch must leave the offer/accept budget intact.
                if message['type'] in protocol.AUDIO_SWITCH_TYPES and not link.switch_capable:
                    return False
                link.status_credit = min(10., link.status_credit + (now - link.status_updated) * 20)
                link.status_updated = now
                if link.status_credit < 1 or message['sequence'] <= link.received:
                    return False
                link.status_credit -= 1
                link.received = message['sequence']
                return self._enqueue(('control', key, dict(message), link, visit))
            link.credit = min(10., link.credit + (now - link.updated) * 20)
            link.updated = now
            if link.credit < 1:
                return False
            link.credit -= 1
            switch_route = message.get('switch_route')
            if switch_route is not None and (not link.switch_capable
                                             or stream_kind(message['stream']) != STREAM_KIND_PLAYBACK):
                return False
            if message['type'] in RENEW_TYPES:
                if message['stream'] not in link.streams or message['stream'] in link.cancelled:
                    return False
            elif message['type'] not in ('audio_offer', 'audio_accept'):
                if message['sequence'] <= link.received:
                    return False
                link.received = message['sequence']
            elif message['type'] == 'audio_offer':
                if route is not None:
                    serial = protocol._automatic_audio_serial(protocol.read_id(message['stream']))
                    own, peer = link.session._media_peer
                    if serial <= link.automatic_received or serial % 2 != int(peer > own):
                        return False
                    link.automatic_received = serial
                elif switch_route is not None:
                    serial = protocol._switch_audio_serial(protocol.read_id(message['stream']))
                    own, peer = link.session._media_peer
                    if serial <= link.switch_received or serial % 2 != int(peer > own):
                        return False
                    link.switch_received = serial
                else:
                    if message['stream'] in link.seen or len(link.seen) >= 8:
                        return False
                    link.seen.add(message['stream'])
            if message['type'] not in ('audio_offer', 'audio_accept') and message['type'] not in RENEW_TYPES:
                ident = message['stream']
                if ident in link.handles or ident in link.pending:
                    link.cancelled.add(ident)
                    channel = link.handles.get(ident)
                    if channel is not None:
                        channel.revoke()
            return self._enqueue(('control', key, dict(message), link, visit))
        finally:
            self.admission_lock.release()

    def _enqueue(self, event):
        if not self.enabled or not self._codec_available or self.stop.is_set():
            return False
        try:
            self.events.put_nowait(event)
            return True
        except queue.Full:
            self._overflow.set()
            for link in tuple(self.links.values()):
                self._revoke(link)
            self._error = N_("Audio is busy. Resume audio to try again.")
            self._pause('control_queue_full')
            return False

    @staticmethod
    def _revoke(link):
        for ident, channel in tuple(link.handles.items()):
            link.cancelled.add(ident)
            channel.revoke()

    def _invalidate(self, kind='audio_stop', *, reason=None, preserve_automatic=False):
        self._generation += 1
        for key, link in self.links.items():
            if preserve_automatic and (self._automatic_visit(key) is not None or link.switch_streams):
                continue
            self._stop_link(link, kind=kind, reason=reason)
        for (key, ident), (channel, _sock, _direction) in self._opening.items():
            link = self.links.get(key)
            if not preserve_automatic or link is None or (
                    ident not in link.automatic_streams and ident not in link.switch_streams):
                channel.revoke()

    def _drain_retired(self):
        with self.lock:
            retired, self._retired = self._retired, []
        for worker in retired:
            try:
                worker.close()
            except Exception:
                pass

    def _failure(self, key, peer, channel=None):
        self._enqueue(('failure', key, peer, channel))

    def _switch_hub_failure(self, hub, peer):
        self._enqueue(('switch_hub_failure', hub, peer))

    def _make_switch_hub(self, native):
        hub = PlaybackHub(native, None, start=False, kind=STREAM_KIND_PLAYBACK)
        hub_ref = weakref.ref(hub)
        hub.failed = lambda peer: self._switch_hub_failure(hub_ref(), peer)
        return hub

    def _socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if sys.platform == 'darwin':
            try:
                # SO_NET_SERVICE_TYPE / NET_SERVICE_TYPE_VO select the Wi-Fi voice queue.
                sock.setsockopt(socket.SOL_SOCKET, 0x1116, 4)
            except OSError as error:
                LOGGER.warning('Audio socket voice priority could not be set: %s', error)
        sock.setblocking(False)
        sock.bind(('0.0.0.0', 0))
        return sock

    def _notify(self, link, stream, kind='audio_stop', *, reason=None):
        if link.session._media_revoked:
            return False
        link.sequence += 1
        try:
            message = dict(type=kind, version=1, stream=stream, sequence=link.sequence)
            if reason in REFUSAL_STATUS and link.refusal_capable:
                message['type'] = 'audio_stop'
                message['reason'] = reason
            return link.post(message)
        except Exception:
            LOGGER.debug('Audio stop notification could not reach its peer', exc_info=True)
            return False

    def _receive_refusal(self, link, *, mic=False):
        product = self.product
        if mic:
            if self._unavailable_reason or getattr(self.adapter, 'supported', True) is False:
                code = 'platform_unavailable'
            elif not product.settings['enabled'] and link.peer not in product.setup_mic_sources:
                code = 'routing_off'
            elif product.settings['playback_muted']:
                code = 'muted'
            elif link.peer not in product.settings.get('mic_sources', ()) and link.peer not in product.setup_mic_sources:
                code = 'source_denied'
            elif not product.manual_output('mic_receive', link.peer):
                code = 'output_not_selected'
            elif not product._mic_output_ready(link.peer):
                code = 'output_unavailable'
            elif product._paused:
                code = 'paused'
            else:
                code = 'device_unavailable'
            return tr(REFUSAL_STATUS[code]), code
        permission = self._state.get('playback_permission')
        if permission == 'denied':
            code = 'permission_denied'
        elif (self._unavailable_reason or permission == 'unavailable'
              or getattr(self.adapter, 'supported', True) is False):
            code = 'platform_unavailable'
        elif not product.settings['enabled'] and link.peer not in product.setup_sources:
            code = 'routing_off'
        elif product.settings['playback_muted']:
            code = 'muted'
        elif link.peer not in product.settings['sources'] and link.peer not in product.setup_sources:
            code = 'source_denied'
        elif not product.manual_output('receive', link.peer):
            code = 'output_not_selected'
        elif not product._output_ready(link.peer):
            code = 'output_unavailable'
        elif product._paused:
            code = 'paused'
        elif (not product.settings.get('full_duplex', False)
              and any(key[0] == 'send' for key in product.streams)):
            code = 'busy'
        else:
            code = 'device_unavailable'
        local = {
            'routing_off': N_('Audio from this computer was refused because sound is off here. Check the Audio page.'),
            'source_denied': N_('Audio from this computer was refused because it is not allowed here. Ask to share sound again from that computer.'),
            'muted': N_('Audio from this computer was refused because incoming audio is muted here. Unmute it in Audio.'),
            'paused': N_('Audio from this computer was refused because audio is paused here. Select Resume audio to receive it.'),
            'output_not_selected': N_('Audio from this computer was refused because no Output device is chosen. Choose an output to receive audio.'),
            'output_unavailable': OUTPUT_UNAVAILABLE_REFUSAL,
            'platform_unavailable': N_('Receiving audio is unavailable on this computer in this build.'),
            'permission_denied': N_('Audio playback permission was denied on this computer. Allow it, then select Resume audio here.'),
            'device_unavailable': N_('The selected audio output could not be opened. Choose another available output, select Resume audio here, then resume audio on the sending computer.'),
            'busy': N_('Audio from this computer was refused because this computer is sending audio and cannot send and receive at once. Set Play on to {here} to receive audio.'),
        }[code]
        here = {'macos': N_('This Mac'), 'windows': N_('This PC')}.get(self.platform, N_('This computer'))
        return tr(local).format(here=tr(here)), code

    def _sync_stopped(self, kind='audio_stop'):
        for (key, ident), (_channel, _sock, direction) in self._opening.items():
            link = self.links.get(key)
            if (link is not None and ident in link.automatic_streams
                    and not self.product._allowed(direction, link.peer)):
                self._stop_stream(link, ident, notify=True, kind=kind)
        for link in self.links.values():
            for stream, (direction, _began) in list(link.streams.items()):
                if (direction, link.peer) not in self.product.streams:
                    link.streams.pop(stream)
                    link.renewing.pop(stream, None)
                    link.cancelled.add(stream)
                    self._notify(link, stream, kind)
                    self._forget_automatic(link, stream)
                    self._forget_switch(link, stream)
            for stream, (sock, _offer, _began) in list(link.pending.items()):
                pending_dir = 'mic_send' if stream_kind(stream) == STREAM_KIND_MIC else 'send'
                if not self.product._allowed(pending_dir, link.peer):
                    sock.close()
                    link.pending.pop(stream)
                    link.cancelled.add(stream)
                    self._notify(link, stream, kind)
                    self._forget_automatic(link, stream)
                    self._forget_switch(link, stream)
        self.backend.tidy()

    def _capture_playback(self, selected, *, automatic_endpoint=None, app=ALL_APPS, tap_only_clock=False):
        mute_local = bool(self.raw.get('mute_local_speaker', False) and 'hear_controlled' not in self.raw)
        if automatic_endpoint is not None and app != ALL_APPS:
            apps = app_sources(self.adapter.enumerate_sources())
            source = next((item for item in apps if item['id'] == app), {})
            targets = source.get('targets', [source['id']] if 'id' in source else [])[:4]
            if not targets:
                raise OSError('The selected app has no available audio source')
            targets = tuple(targets if self.platform == 'linux' else map(int, targets))
            if tap_only_clock:
                return self.adapter.capture_approved_app(targets, automatic_endpoint, tap_only_clock=True)
            return self.adapter.capture_approved_app(targets, automatic_endpoint)
        if automatic_endpoint is not None:
            capture_automatic = getattr(self.adapter, 'capture_automatic', None)
            if capture_automatic is not None:
                if tap_only_clock:
                    try:
                        params = inspect.signature(capture_automatic).parameters
                        if 'tap_only_clock' in params:
                            return capture_automatic(automatic_endpoint, mute_local_speaker=mute_local,
                                                     tap_only_clock=True)
                    except (TypeError, ValueError):
                        pass
                return capture_automatic(automatic_endpoint, mute_local_speaker=mute_local)
        capture = self.adapter.capture
        if mute_local:
            try:
                params = inspect.signature(capture).parameters
                if 'mute_local_speaker' in params or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                    return capture(selected, mute_local_speaker=True)
            except (TypeError, ValueError):
                pass
        return capture(selected)

    @staticmethod
    def _has_pending_kind(link, kind):
        return any(stream_kind(ident) == kind for ident in link.pending)

    def _start(self):
        if self._overflow.is_set():
            return
        self._start_automatic()
        self._start_switch()
        if self.selected:
            for link in self.links.values():
                if (link.peer in self.product.automatic_peers or link.peer in self.product.standalone_peers
                        or link.held or not self.product._allowed('send', link.peer)
                        or self._has_pending_kind(link, STREAM_KIND_PLAYBACK)
                        or ('send', link.peer) in self.product.streams
                        or any(self._has_pending_kind(other, STREAM_KIND_PLAYBACK)
                               for other in self.links.values() if other.peer == link.peer)):
                    continue
                sock = self._socket()
                try:
                    stream = make_stream_id(STREAM_KIND_PLAYBACK)
                    offer = link.session.audio_offer(stream, sock.getsockname()[1])
                    ident = offer['stream']
                    link.pending[ident] = sock, offer, time.monotonic()
                    if not link.post(offer):
                        link.pending.pop(ident)
                        sock.close()
                        self._hold(link, N_('The destination did not answer the audio request. Check its Audio page and the connection, then resume audio.'))
                except Exception:
                    sock.close()
                    self._hold(link, N_("Audio session limit reached. Reconnect this computer, then resume audio."))
        for link in self.links.values():
            if (link.peer in self.product.automatic_peers or link.peer in self._mic_holds or not self.product._allowed('mic_send', link.peer)
                    or self._has_pending_kind(link, STREAM_KIND_MIC)
                    or ('mic_send', link.peer) in self.product.streams
                    or any(self._has_pending_kind(other, STREAM_KIND_MIC)
                           for other in self.links.values() if other.peer == link.peer)):
                continue
            sock = self._socket()
            try:
                stream = make_stream_id(STREAM_KIND_MIC)
                offer = link.session.audio_offer(stream, sock.getsockname()[1])
                ident = offer['stream']
                link.pending[ident] = sock, offer, time.monotonic()
                if not link.post(offer):
                    link.pending.pop(ident)
                    sock.close()
                    self._mic_holds[link.peer] = N_('The destination did not answer the microphone audio request.')
            except Exception:
                sock.close()
                self._mic_holds[link.peer] = N_("Audio session limit reached. Reconnect this computer, then resume audio.")

    def _start_automatic(self):
        if (self._automatic is None or self._automatic_snapshot_visit is not self._automatic
                or time.monotonic() < self._automatic_retry_at):
            return
        (key, _, route, role), _ = self._automatic
        link = self.links[key]
        direction, kind = (('mic_send', STREAM_KIND_MIC) if role == 'controller'
                           else ('send', STREAM_KIND_PLAYBACK))
        row = 'mic' if kind == STREAM_KIND_MIC else 'sound'
        if ((direction == 'send' and self._fixed_send_agreed(link))
                or self._automatic_local_status(link, row)[0] == 'blocked'
                or self._automatic_status_remote.get(row, ('',))[0] == 'blocked'
                or link.pending or (direction, link.peer) in self.product.streams):
            return
        sock = self._socket()
        ident = None
        try:
            offer = link.session.audio_offer(make_stream_id(kind), sock.getsockname()[1],
                                             control_route=route)
            ident = offer['stream']
            link.automatic_streams.add(ident)
            link.pending[ident] = sock, offer, time.monotonic()
            if link.post(offer):
                return
        except (OSError, ValueError, protocol.ProtocolError):
            LOGGER.debug('Automatic audio offer failed', exc_info=True)
        if ident is not None:
            self._stop_stream(link, ident)
        else:
            sock.close()
        self._automatic_holds[direction] = 'worker_failed'

    def _stream_output(self, direction, automatic, peer, *, switch=False):
        if switch and direction == 'receive':
            return self.product.standalone_output(self._state)
        if automatic or switch:
            return self.product.automatic_output(direction)
        return self.product.manual_output(direction, peer)

    @staticmethod
    def _hub_attr(mic, automatic, *, switch=False):
        if switch and not mic:
            return 'switch_hub'
        attr = 'mic_hub' if mic else 'hub'
        return 'automatic_' + attr if automatic else attr

    @staticmethod
    def _forget_automatic(link, ident):
        if ident in link.automatic_streams:
            link.automatic_streams.discard(ident)
            link.handles.pop(ident, None)
            link.cancelled.discard(ident)
            link.session.retire_automatic_audio(ident)

    def _hold(self, link, reason):
        # Sending to this peer waits for Resume; the reason stays visible after other changes.
        link.held = self._error = reason

    @staticmethod
    def _mark_fault_hold(link, reason):
        link.fault_hold = reason if link.held in ('', link.fault_hold) else ''

    def _hold_peer(self, peer, reason):
        self._error = reason
        self._peer_holds[peer] = reason
        for link in self.links.values():
            if link.peer == peer:
                link.held = reason

    def _clear_peer_hold(self, peer):
        reason = self._peer_holds.pop(peer, None)
        if reason is None:
            return
        for link in self.links.values():
            if link.peer == peer and link.held == reason:
                link.held = ''

    def _clear_output_listener_holds(self, peer):
        for link in self.links.values():
            if link.peer == peer and link.held == OUTPUT_LISTENER_HOLD:
                link.held = ''

    def _stop_stream(self, link, ident, *, notify=False, kind='audio_stop', reason=None):
        channel = link.handles.get(ident)
        if channel is not None:
            link.cancelled.add(ident)
            channel.revoke()
        link.renewing.pop(ident, None)
        entry = link.streams.pop(ident, None)
        if entry is not None:
            direction = entry[0]
            if (direction, link.peer) in self.product.streams:
                self.product._stop((direction, link.peer))
            if notify:
                self._notify(link, ident, kind, reason=reason if direction in ('receive', 'mic_receive') else None)
        pending = link.pending.pop(ident, None)
        if pending is not None:
            pending[0].close()
            if notify:
                self._notify(link, ident, kind)
        elif entry is None and channel is not None and notify and (
                ident in link.automatic_streams or ident in link.switch_streams):
            self._notify(link, ident, kind)
        self._forget_automatic(link, ident)
        self._forget_switch(link, ident)
        self.backend.tidy()

    def _control(self, key, message, attachment=None, admitted_visit=None):
        with self.lock:
            link = self.links.get(key)
            if link is None or link.session._media_revoked or self._overflow.is_set():
                return
            if attachment is not None and attachment is not link:
                return
            kind = message['type']
            if kind in protocol.AUDIO_STATUS_TYPES:
                visit = self._automatic_visit(key)
                if visit is not None and visit is admitted_visit and visit[0][2] == message['control_route']:
                    self._receive_automatic_status(link, message)
                return
            if kind == 'audio_switch_route':
                parsed = protocol.read_audio_switch_route(message)
                if parsed is not None and link.switch_capable:
                    # Resume re-advertises the same intent with a fresh sequence.
                    previous = link.remote_switch_route
                    retry = all(previous.get(k) == parsed[k]
                                for k in ('want_receive', 'want_send', 'duplex', 'per_app'))
                    for direction, field in (('send', 'want_receive'), ('receive', 'want_send')):
                        if previous.get(field) != parsed[field] or (retry and parsed[field]):
                            self._reset_switch_direction(link, direction)
                    link.remote_switch_route = parsed
                    self._refresh_switch()
                    self.product.configure(self.raw, self._peers())
                return
            if kind == 'audio_switch_state':
                parsed = protocol.read_audio_switch_state(message)
                if parsed is not None and link.switch_capable and key in self._switch_links:
                    link.remote_switch_states[parsed['row']] = parsed
                return
            ident = message['stream']
            route = message.get('control_route')
            switch_route = message.get('switch_route')
            visit = self._automatic_visit(key)
            is_negotiation = kind in ('audio_offer', 'audio_accept')
            automatic = route is not None or (not is_negotiation and ident in link.automatic_streams)
            switch = switch_route is not None or (not is_negotiation and ident in link.switch_streams)
            if automatic and (visit is None
                              or (attachment is not None and admitted_visit is not visit)
                              or (is_negotiation and route != visit[0][2])):
                return
            if switch and (not link.switch_capable or key not in self._switch_links):
                if kind == 'audio_offer':
                    self._notify(link, ident, 'audio_device_change')
                    self._forget_switch(link, ident)
                return
            if (is_negotiation and not automatic and not switch
                    and (link.peer in self.product.automatic_peers or link.peer in self.product.standalone_peers
                         or (link.peer in (self.product.setup_sources | self.product.setup_mic_sources)
                             and not self._setup_link(link)))):
                if kind == 'audio_offer':
                    self._notify(link, ident, reason='source_denied')
                return
            if automatic and not is_negotiation and kind not in RENEW_TYPES:
                self._automatic_retry_at = time.monotonic() + .5
                self._stop_stream(link, ident)
                return
            if switch and not is_negotiation and kind not in RENEW_TYPES:
                self._switch_retry_at = time.monotonic() + .5
                if (message.get('reason') == 'permission_denied' and ident not in link.pending
                        and link.streams.get(ident, ('receive',))[0] == 'receive'):
                    link.sender_refused = True
                self._stop_stream(link, ident)
                return
            skind = stream_kind(ident)
            is_mic = skind == STREAM_KIND_MIC
            if kind in RENEW_TYPES:
                self._renew_control(link, message)
                return
            if kind not in ('audio_offer', 'audio_accept'):
                refusal = message.get('reason')
                refusal_status = REFUSAL_STATUS.get(refusal, GENERIC_REFUSAL_STATUS)
                if ident in link.pending and 'hear_controlled' in self.raw:
                    link.legacy_refusal = ('mic' if is_mic else 'sound', refusal or 'device_unavailable', 'remote')
                if is_mic:
                    if ident in link.pending:
                        link.pending.pop(ident)[0].close()
                        self._mic_holds[link.peer] = refusal_status
                        LOGGER.warning('Microphone audio offer refused by the paired computer')
                    elif ident in link.streams or (key, ident) in self._opening:
                        self._stop_stream(link, ident, notify=False)
                        self._mic_holds[link.peer] = refusal_status if refusal else N_('The other computer stopped microphone audio.')
                    return
                if ident in link.pending:
                    link.pending.pop(ident)[0].close()
                    self._hold_peer(link.peer, refusal_status)
                    LOGGER.warning('Audio offer refused by the paired computer')
                elif ident in link.streams or (key, ident) in self._opening:
                    # Handles of ended streams stay registered, so only a live or opening stream
                    # counts. Either side stopping holds this computer's sending to the peer until
                    # Resume: a receiver re-offering at once would take the direction from a source
                    # that is only renewing its app. Receiving from an allowed source stays open.
                    receiving = link.streams.get(ident, ('',))[0] == 'receive'
                    if receiving and kind == 'audio_route' and self.raw.get('follow_input', False):
                        self._stop_stream(link, ident, notify=False)
                        return
                    if any(stream_kind(s) == STREAM_KIND_MIC for s in link.streams):
                        self._stop_stream(link, ident, notify=False)
                    else:
                        self._stop_link(link, notify=False)
                    self._hold_peer(link.peer, refusal_status if refusal and not receiving else
                                    N_('The other computer stopped sending audio. Select Resume audio to send audio to it.')
                                    if receiving and self.raw['destination'] == link.peer else
                                    N_('The other computer stopped sending audio.') if receiving else
                                    N_('The other computer stopped audio. Check its Audio page before resuming audio.'))
                return
            if is_mic:
                direction = 'mic_receive' if kind == 'audio_offer' else 'mic_send'
            else:
                direction = 'receive' if kind == 'audio_offer' else 'send'
            is_send = direction in ('send', 'mic_send')
            is_receive = direction in ('receive', 'mic_receive')
            full_duplex = self.product.settings.get('full_duplex', False) or (
                switch and self._state.get('supports_duplex_all_apps', True))
            if (not automatic and not switch and direction == 'receive' and not full_duplex
                    and self._has_pending_kind(link, STREAM_KIND_PLAYBACK)):
                # Both computers offered at once. Accepting both would end in each refusing the
                # other's acceptance when half-duplex is active. The offer from the lower
                # computer id goes first, on both sides.
                own = link.session._media_peer[0]
                if own < link.session._media_peer[1]:
                    LOGGER.info('Crossing audio offers: this computer sends first')
                    self._notify(link, ident)
                    return
                for withdrawn, (sock, _offer, _began) in list(link.pending.items()):
                    if stream_kind(withdrawn) != STREAM_KIND_PLAYBACK:
                        continue
                    sock.close()
                    link.pending.pop(withdrawn)
                    self._notify(link, withdrawn)
                LOGGER.info('Crossing audio offers: this computer receives first')
            offer = link.pending.get(ident) if is_send else None
            if offer is not None and (offer[1].get('control_route') != route
                                      or offer[1].get('switch_route') != switch_route):
                return
            pending = link.pending.pop(ident, None) if is_send else None
            selected = (ALL_APPS,) if (automatic or switch) else self.selected
            capture_app = self.raw.get('capture_app', ALL_APPS) if (automatic or switch) else ALL_APPS
            explicit_mic = bool(automatic and self.raw.get('mic_input'))
            if (automatic or switch) and is_send and pending is None:
                return
            if is_send and pending is None:
                # An acceptance of an offer this computer already dropped: tell the receiver,
                # or it would wait for media that never comes.
                if ident not in link.streams and ident not in link.handles:
                    self._notify(link, ident)
                return
            if (ident in link.cancelled or not self.product._allowed(direction, link.peer)
                    or (switch and self.product.standalone_blocker(direction, link.peer))
                    or (automatic and (direction in self._automatic_holds
                                       or self.product.automatic_blocker(direction, link.peer)))
                    or (automatic and self._automatic_snapshot_visit is not visit)
                    or (switch and direction in link.switch_holds)
                    or (direction, link.peer) in self.product.streams
                    or (direction == 'send' and (not selected or time.monotonic() - pending[2] > OFFER_SECONDS))
                    or (direction == 'mic_send' and time.monotonic() - pending[2] > OFFER_SECONDS)):
                if pending:
                    pending[0].close()
                refusal = None
                if is_receive:
                    if not automatic and not switch:
                        error_text, refusal = self._receive_refusal(link, mic=is_mic)
                        if 'hear_controlled' in self.raw:
                            link.legacy_refusal = ('mic' if is_mic else 'sound', refusal, 'local')
                        if not is_mic:
                            self._error = error_text
                    elif automatic:
                        self._publish_automatic_status()
                    LOGGER.warning('Audio receive request refused by local route or consent policy: %s',
                                   refusal or (self.product.standalone_blocker(direction, link.peer) if switch else
                                               self.product.automatic_blocker(direction, link.peer))
                                   or self._automatic_holds.get(direction) or 'route changed')
                self._notify(link, ident, 'audio_device_change' if (automatic or switch) else 'audio_stop',
                             reason=refusal)
                self._forget_automatic(link, ident)
                self._forget_switch(link, ident)
                return
            sock = pending[0] if pending else self._socket()
            try:
                if is_receive:
                    channel, accepted = link.session.accept_audio_offer(
                        message, peer_host=link.host, port=sock.getsockname()[1])
                else:
                    channel = link.session.finish_audio_offer(pending[1], message, peer_host=link.host)
                    accepted = None
            except Exception:
                sock.close()
                self._notify(link, ident)
                self._forget_automatic(link, ident)
                self._forget_switch(link, ident)
                if automatic:
                    self._automatic_holds[direction] = 'worker_failed'
                    self._publish_automatic_status()
                elif switch:
                    link.switch_holds[direction] = 'worker_failed'
                return
            link.legacy_refusal = ()
            if automatic and direction == 'send' and self._sound_trial == (visit[1], visit[0]):
                self._sound_trial = None
                if not self.approvals.allow_sound(link.peer):
                    self._refresh_automatic()
                    self._notify(link, ident, 'audio_device_change')
                    self._forget_automatic(link, ident)
                    sock.close()
                    channel.revoke()
                    return
            generation = self._generation
            negotiated_at = pending[2] if pending else time.monotonic()
            output = self._stream_output(direction, automatic, link.peer, switch=switch)
            endpoint = (self.product.automatic_endpoint(direction, self._state)
                        or ('tap-only' if switch and self._state.get('tap_only_clock_available') else '')
                        if (automatic or switch) else None)
            hub_attr = self._hub_attr(is_mic, automatic, switch=switch)
            hub = getattr(self.backend, hub_attr)
            if automatic:
                link.automatic_streams.add(ident)
            if switch:
                link.switch_streams.add(ident)
            link.handles[ident] = channel
            self._opening[(key, ident)] = channel, sock, direction
            tap_only_clock = bool(switch and self._state.get('tap_only_clock_available'))
            use_mix = feature_flags.AUDIO_SWITCH_ENABLED and 'hear_controlled' in self.raw
            send_prefs = self.product.visit_preferences(link.peer, self.raw)
            needs_programmes = use_mix and (switch or automatic) and self._needs_programmes(send_prefs, switch)
            can_mix = self._can_mix()

        worker = new_hub = native = fallback_label = None
        installed = False
        terminal_kind = 'audio_stop'
        terminal_reason = None
        try:
            wifi_with_awdl = (is_receive and self._wifi_check is not None
                             and self._wifi_check(link.local_host))
            # Native permission/device work may block. No service or product lock is
            # held, and the registered channel is already synchronously revocable.
            if direction == 'receive':
                self._sync_control_speakers()
            if direction == 'send':
                if needs_programmes:
                    if not can_mix:
                        raise OSError('Programme exclusions are unavailable')
                    native = ProgrammeCapture(self.adapter, self.platform, link.peer, send_prefs, following=automatic)
                else:
                    native = self._capture_playback(selected, automatic_endpoint=endpoint, app=capture_app,
                                                    tap_only_clock=tap_only_clock)
                worker = SendStream(channel, sock, native, lambda: self._failure(key, link.peer, channel),
                                    start=False, kind=STREAM_KIND_PLAYBACK,
                                    live_gain=use_mix)
            elif direction == 'mic_send':
                capture_automatic_mic = getattr(self.adapter, 'capture_automatic_mic', None)
                if automatic and capture_automatic_mic:
                    native = (capture_automatic_mic(endpoint, selected=True) if explicit_mic
                              else capture_automatic_mic(endpoint))
                else:
                    native = self.adapter.capture_mic()
                worker = SendStream(channel, sock, native, lambda: self._failure(key, link.peer, channel),
                                    start=False, kind=STREAM_KIND_MIC)
            elif hub is None:
                if is_mic:
                    play_automatic_mic = getattr(self.adapter, 'playback_automatic_mic', None)
                    native = (play_automatic_mic(output) if automatic and play_automatic_mic
                              else self.adapter.playback_mic(output))
                    new_hub = PlaybackHub(native, lambda peer: self._failure(key, peer, channel if automatic else None),
                                          start=False, kind=STREAM_KIND_MIC)
                else:
                    actual_output = output
                    if not automatic and not switch and self.product.platform == 'windows':
                        try:
                            native = self.adapter.playback(output)
                        except PermissionError:
                            raise
                        except (OSError, ValueError):
                            state = self._adapter_snapshot(active=True)
                            fallback = self.product.windows_default_output(state)
                            if not fallback or fallback == output:
                                raise
                            native = self.adapter.playback(fallback)
                            actual_output = fallback
                            fallback_label = next((item['name'] for item in state.get('outputs', ())
                                                   if item.get('id') == fallback), fallback)
                    else:
                        native = self.adapter.playback(output)
                    if switch:
                        new_hub = self._make_switch_hub(native)
                    else:
                        new_hub = PlaybackHub(native, lambda peer: self._failure(key, peer, channel if automatic else None),
                                              start=False, kind=STREAM_KIND_PLAYBACK)
                    new_hub.output_id = actual_output

            if automatic:
                self._refresh_snapshot(active=True)
            with self.lock:
                current_output = self._stream_output(direction, automatic, link.peer, switch=switch)
                current_hub = getattr(self.backend, hub_attr)
                if ((not automatic and not switch and generation != self._generation)
                        or self.links.get(key) is not link
                        or (automatic and (self._automatic_visit(key) is not visit
                                           or link.handles.get(ident) is not channel
                                           or self.product.automatic_endpoint(direction, self._state) != endpoint))
                        or (switch and (link.handles.get(ident) is not channel
                                        or self.product.standalone_blocker(direction, link.peer)))
                        or (direction == 'send' and use_mix and any(
                            send_prefs.get(field) != self.product.visit_preferences(link.peer, self.raw).get(field)
                            for field in CAPTURE_FIELDS))
                        or self.stop.is_set() or self._overflow.is_set() or link.session._media_revoked
                        or ident in link.cancelled or not self.product._allowed(direction, link.peer)
                        or (not automatic and not switch and direction == 'send' and selected != self.selected)
                        or (is_receive and output != current_output)
                        or (direction, link.peer) in self.product.streams):
                    return
                if direction == 'send' and use_mix:
                    worker.set_gain(local_gain(self.raw))
                    worker.set_muted(self.raw.get('local_muted', False))
                    self._configure_programmes(worker, link.peer)
                if is_receive:
                    if current_hub is not hub:
                        return
                    if self.platform == 'windows':
                        # Sound and microphone each need a return path from their own UDP socket
                        # before audio_accept lets the peer start sending.
                        sock.sendto(b'', (link.host, message['port']))
                    hub = hub or new_hub
                    # Device opening releases the service lock. Apply the latest settings
                    # before admitting a single frame. Microphone audio has its own controls.
                    recv_gain, recv_muted = 1.0, False
                    if use_mix and direction == 'receive':
                        mix = output_mix(self.raw, endpoint=hub.output_id)
                        recv_gain, recv_muted = mix.source(self.raw, link.peer)
                    worker = hub.add(link.peer, channel, sock, wifi_with_awdl=wifi_with_awdl,
                                     gain=recv_gain, muted=recv_muted)
                managed = _ManagedStream(self, worker, automatic=automatic, switch=switch)
                self.backend.ready[(direction, link.peer)] = managed
                if direction == 'send':
                    started = self.product.start_send(link.peer)
                elif direction == 'receive':
                    started = self.product.start_receive(link.peer)
                elif direction == 'mic_send':
                    started = self.product.start_mic_send(link.peer)
                else:
                    started = self.product.start_mic_receive(link.peer)
                self.backend.ready.pop((direction, link.peer), None)
                if not started:
                    return
                installed = True
                if is_receive:
                    setattr(self.backend, hub_attr, hub)
                    if direction == 'receive' and new_hub is not None:
                        # The player is registered but has not yet been started or accepted.
                        self._apply_output_gains()
                link.streams[ident] = direction, negotiated_at
                if accepted is not None and not link.post(accepted):
                    if is_mic or automatic or switch:
                        self._stop_stream(link, ident)
                    else:
                        self._stop_link(link)
                        self._pause('accept_post_failed')
                    return
                # A stream that starts settles the earlier refusal. While this computer receives
                # from this peer it cannot send to it (unless full_duplex), so its held send no longer asks for Resume.
                if not is_mic and not automatic and not switch and (direction == 'receive' or self._error != OUTPUT_OPEN_FAILED):
                    self._error = ''
                if not automatic and not switch and direction == 'receive':
                    self._resume_output_until = 0.
                    if fallback_label is not None:
                        self._fallback_output = self._output_label[1] or output, fallback_label
                    else:
                        self._fallback_output = None
                if direction == 'receive':
                    link.held = ''
                    self._clear_peer_hold(link.peer)
                    self._clear_output_listener_holds(link.peer)
                elif direction == 'mic_receive':
                    self._mic_holds.pop(link.peer, None)
                if is_send:
                    worker.start()
                else:
                    hub.start()
        except Exception as error:
            with self.lock:
                cancelled = (self.links.get(key) is not link
                             or self.stop.is_set()
                             or self._overflow.is_set()
                             or link.session._media_revoked
                             or ident in link.cancelled
                             or not self.product._allowed(direction, link.peer))
                if (not cancelled and automatic and self._automatic_visit(key) is visit
                        and link.handles.get(ident) is channel):
                    terminal_kind = 'audio_device_change'
                    self._automatic_holds[direction] = self._start_error_blocker(direction, error)
                    terminal_reason = ('permission_denied' if isinstance(error, PermissionError)
                                       else 'device_unavailable')
                elif not cancelled and switch and link.handles.get(ident) is channel:
                    terminal_kind = 'audio_device_change'
                    link.switch_holds[direction] = self._start_error_blocker(direction, error)
                    terminal_reason = ('permission_denied' if isinstance(error, PermissionError)
                                       else 'device_unavailable')
                elif (not cancelled and not automatic and not switch
                        and generation == self._generation
                        and link.handles.get(ident) is channel):
                    terminal_kind = 'audio_device_change'
                    if is_mic:
                        terminal_reason = ('permission_denied'
                                           if isinstance(error, PermissionError)
                                           else 'device_unavailable')
                        self._mic_holds[link.peer] = N_('Microphone audio stopped. Check your microphone and virtual device settings.')
                    elif direction == 'receive':
                        terminal_reason = ('permission_denied'
                                           if isinstance(error, PermissionError)
                                           or self._state.get('playback_permission') == 'denied'
                                           else 'device_unavailable')
                        local = (N_('Audio playback permission was denied on this computer. Allow it, then select Resume audio here.')
                                 if terminal_reason == 'permission_denied' else
                                 N_('The selected audio output could not be opened. Choose another available output, then select Resume audio here.'))
                        self._resume_output_until = 0.
                        if self.product.platform == 'windows' and terminal_reason == 'device_unavailable':
                            self._output_open_error = self._output_label[1] or output
                            local = OUTPUT_OPEN_FAILED
                        self._hold_or_pause(link, direction, local, pause_reason=terminal_reason)
                    else:
                        local = (BLOCKER_COPY['unsupported_sound_format']
                                 if self._is_unsupported_format_error(error)
                                 else N_('Audio stopped. Check the selected apps and headphones, then resume audio.'))
                        self._hold_or_pause(link, direction, local)
        finally:
            with self.lock:
                self._opening.pop((key, ident), None)
                if not installed:
                    if (not self.stop.is_set() and ident not in link.cancelled
                            and (not automatic or (self._automatic_visit(key) is visit
                                                   and link.handles.get(ident) is channel))
                            and (not switch or link.handles.get(ident) is channel)):
                        self._notify(link, ident, terminal_kind, reason=terminal_reason)
                    self._forget_automatic(link, ident)
                    self._forget_switch(link, ident)
            if not installed:
                channel.revoke()
                sock.close()
                try:
                    if worker is not None:
                        worker.close()
                    if new_hub is not None:
                        new_hub.close()
                    elif worker is None and native is not None:
                        native.close()
                except Exception:
                    pass

    def _renew_control(self, link, message):
        ident, kind = message['stream'], message['type']
        is_mic = stream_kind(ident) == STREAM_KIND_MIC
        if is_mic:
            direction = 'mic_receive' if kind == 'audio_renew' else 'mic_send'
        else:
            direction = 'receive' if kind == 'audio_renew' else 'send'
        current = link.streams.get(ident)
        if (current is None or current[0] != direction or ident in link.cancelled
                or not self.product._allowed(direction, link.peer)):
            return
        try:
            if kind == 'audio_renew':
                reply = link.session.accept_audio_renew(message)
                if not link.post(reply):
                    raise ValueError('audio renewal reply failed')
            else:
                if ident not in link.renewing:
                    return
                link.session.finish_audio_renew(message)
                link.renewing.pop(ident)
            link.streams[ident] = direction, time.monotonic()
        except (ValueError, protocol.ProtocolError):
            if ident in link.automatic_streams:
                self._automatic_holds[direction] = 'worker_failed'
                self._stop_stream(link, ident, notify=True)
            elif ident in link.switch_streams:
                link.switch_holds[direction] = 'worker_failed'
                self._stop_stream(link, ident, notify=True)
            elif is_mic:
                self._stop_stream(link, ident, notify=True)
                self._mic_holds[link.peer] = N_("Audio session ended. Resume audio to try again.")
            else:
                self._stop_link(link)
                self._hold_or_pause(link, direction, N_("Audio session ended. Resume audio to try again."),
                                    pause_reason='renewal_control_failed')

    def _hold_or_pause(self, link, direction, reason, *, pause_reason=None):
        # A failed send waits for Resume without closing this computer to its allowed sources.
        if direction != 'send':
            self._mark_fault_hold(link, reason)
        self._hold(link, reason)
        if direction != 'send':
            self._pause(pause_reason or f'{direction}_failed')

    def _renew(self, link, now):
        from core import audio_wire
        for ident, (direction, began) in list(link.streams.items()):
            if ident in link.cancelled:
                # A received stop revokes the channel at once, before its control is handled.
                # That control ends the stream with the peer's reason; a revoked channel here
                # is not an ended session.
                continue
            try:
                link.handles[ident].live()
                if ident in link.renewing:
                    if now - link.renewing[ident] >= audio_wire.RENEW_REPLY_SECONDS:
                        raise ValueError('audio renewal timed out')
                elif direction in ('send', 'mic_send') and now - began >= RENEW_SECONDS:
                    offer = link.session.audio_renew(protocol.read_id(ident))
                    link.renewing[ident] = now
                    if not link.post(offer):
                        raise ValueError('audio renewal offer failed')
                if now - began >= 55:
                    raise ValueError('audio epoch was not renewed')
            except (ValueError, protocol.ProtocolError):
                if ident in link.automatic_streams:
                    self._automatic_holds[direction] = 'worker_failed'
                    self._stop_stream(link, ident, notify=True)
                elif ident in link.switch_streams:
                    link.switch_holds[direction] = 'worker_failed'
                    self._stop_stream(link, ident, notify=True)
                elif stream_kind(ident) == STREAM_KIND_MIC:
                    self._stop_stream(link, ident, notify=True)
                    self._mic_holds[link.peer] = N_("Audio session ended. Resume audio to try again.")
                else:
                    self._stop_link(link)
                    self._hold_or_pause(link, direction, N_("Audio session ended. Resume audio to try again."),
                                        pause_reason='renewal_failed')
                break

    def _stop_link(self, link, notify=True, kind='audio_stop', reason=None):
        self._revoke(link)
        link.renewing.clear()
        notified = set()
        for ident, (direction, _) in list(link.streams.items()):
            if (direction, link.peer) in self.product.streams:
                self.product._stop((direction, link.peer))
            link.streams.pop(ident)
            if notify:
                self._notify(link, ident, kind, reason=reason if direction == 'receive' else None)
                notified.add(ident)
        for ident, (sock, _, _) in list(link.pending.items()):
            sock.close()
            link.pending.pop(ident)
            if notify:
                self._notify(link, ident, kind)
                notified.add(ident)
        if notify:
            for key, ident in tuple(self._opening):
                if self.links.get(key) is link and ident not in notified:
                    direction = self._opening[(key, ident)][2]
                    self._notify(link, ident, kind, reason=reason if direction == 'receive' else None)
        for ident in tuple(link.automatic_streams):
            self._forget_automatic(link, ident)
        for ident in tuple(link.switch_streams):
            self._forget_switch(link, ident)
        self.backend.tidy()

    def _restore_control_speakers(self):
        guard, self._control_speaker_guard = self._control_speaker_guard, None
        if guard is not None:
            guard.restore()

    def _hears_on(self, target):
        incoming = [(link, ident) for link in self.links.values()
                    for ident, (direction, _began) in link.streams.items() if direction == 'receive']
        incoming += [(self.links[key], ident) for (key, ident), (_channel, _sock, direction) in self._opening.items()
                     if direction == 'receive' and key in self.links]
        for link, ident in incoming:
            if ident in link.cancelled:
                continue
            managed = self.product.streams.get(('receive', link.peer))
            output = (managed.worker.hub.output_id if managed is not None else '') or self._stream_output(
                'receive', ident in link.automatic_streams, link.peer, switch=ident in link.switch_streams)
            mix = output_mix(self.raw, endpoint=output)
            gain, muted = mix.source(self.raw, link.peer)
            if (mix.volume and gain and not mix.muted and not muted
                    and (not output or not target or same_device(output, target))):
                return True
        return False

    def _sync_control_speakers(self):
        with self.lock:
            visit = self._control_visit
            output = next((row['id'] for row in self._state.get('outputs') or () if row.get('default')),
                          '') or self._state.get('default_output') or ''
            wanted = (visit is not None and visit[3] == 'controller'
                      and 'hear_controlled' in self.raw and self.raw.get('mute_local_speaker', False)
                      and not self.stop.is_set() and not self._hears_on(output))
        if wanted and output:
            if self._control_speaker_output and output != self._control_speaker_output:
                self._restore_control_speakers()
            self._control_speaker_output = output
        elif not wanted:
            self._control_speaker_output = ''
        if wanted and self._control_speaker_guard is None:
            factory = getattr(self.adapter, 'control_speaker_mute', None)
            if factory is not None:
                guard = factory()
                self._control_speaker_guard = guard
                guard.acquire()
        elif not wanted:
            self._restore_control_speakers()

    def _run(self):
        try:
            self._run_media()
        finally:
            self._restore_control_speakers()

    def _run_media(self):
        while not self.stop.is_set():
            with self.lock:
                active = (self._automatic is not None or self.product.streams or self._retired or self._opening or any(
                    link.pending or link.streams or link.renewing for link in self.links.values()))
                viewed = time.monotonic() - self._outputs_viewed_at < OUTPUTS_VIEWED_SECONDS
                # Live media and negotiation keep their 50 ms pass; dormant, the pass is only the
                # device snapshot, every 0.5 s while the Audio page is open and 2 s otherwise.
                # Queued controls wake it at once either way.
                interval = .5 if active or viewed else 2.0
                timeout = .05 if active else max(0, interval - (time.monotonic() - self._last_snapshot))
                due = [fault.due for fault in self._recoveries.values() if fault.due is not None]
                if due:
                    timeout = min(timeout, max(.05, min(due) - time.monotonic()))
            event = None
            try:
                event = self.events.get(timeout=timeout)
            except queue.Empty:
                event = ('tick',)
            if self.stop.is_set():
                break
            try:
                self._sync_control_speakers()
                self._send_approvals()
                self._drain_retired()
                with self.lock:
                    for key, link, ident in self._automatic_stops:
                        if self.links.get(key) is link:
                            self._notify(link, ident)
                    self._automatic_stops.clear()
                if (event[0] == 'control' and event[2].get('type') in ('audio_offer', 'audio_accept')
                        and (event[2].get('control_route') is not None
                             or (event[2]['type'] == 'audio_offer'
                                 and time.monotonic() - self._last_snapshot > .5))):
                    with self.lock:
                        active = (self._automatic is not None or self.product.streams or self._retired or self._opening or any(
                            link.pending or link.streams or link.renewing for link in self.links.values()))
                        viewed = time.monotonic() - self._outputs_viewed_at < OUTPUTS_VIEWED_SECONDS
                    self._refresh_snapshot(active=active or viewed)
                if event[0] == 'control':
                    self._control(*event[1:])
                with self.lock:
                    retry_automatic = event[0] == 'retry_automatic' and self._automatic is event[1]
                if retry_automatic:
                    retry_discovery = getattr(self.adapter, 'retry_automatic_discovery', None)
                    if retry_discovery is not None:
                        retry_discovery()
                now = time.monotonic()
                with self.lock:
                    active = (self._automatic is not None or self.product.streams or self._retired or self._opening or any(
                        link.pending or link.streams or link.renewing for link in self.links.values()))
                    viewed = time.monotonic() - self._outputs_viewed_at < OUTPUTS_VIEWED_SECONDS
                    interval = .5 if active or viewed else 2.0
                    snapshot_due = (event[0] == 'refresh' or retry_automatic
                                    or now - self._last_snapshot >= interval)
                if snapshot_due:
                    self._refresh_snapshot(active=active or viewed)
                if snapshot_due or event[0] == 'control' and event[2].get('type') == 'audio_accept':
                    self._refresh_programmes()
                else:
                    self._apply_local_levels()
                with self.lock:
                    if self._overflow.is_set():
                        self.product._stop_all()
                        self._pause('control_queue_overflow')
                    if event[0] == 'switch_hub_failure':
                        self._switch_hub_failed(event[1], event[2])
                    elif event[0] == 'failure':
                        self._stream_failed(*event[1:])
                    self._recover_faults(now)
                    self.product.configure(self.raw, self._peers())
                    for link in self.links.values():
                        if link.session._media_revoked:
                            self._stop_link(link)
                        self._renew(link, now)
                        for ident, (sock, _, began) in list(link.pending.items()):
                            if now - began > OFFER_SECONDS:
                                if ident in link.automatic_streams:
                                    direction = 'mic_send' if stream_kind(ident) == STREAM_KIND_MIC else 'send'
                                    self._automatic_holds[direction] = 'worker_failed'
                                    self._stop_stream(link, ident, notify=True)
                                    continue
                                if ident in link.switch_streams:
                                    link.switch_holds['send'] = 'connection_timeout'
                                    self._stop_stream(link, ident, notify=True)
                                    continue
                                sock.close()
                                link.pending.pop(ident)
                                self._notify(link, ident)
                                self._hold(link, N_('The destination did not answer the audio request. Check its Audio page and the connection, then resume audio.'))
                                LOGGER.warning('Audio offer timed out before acceptance')
                    self._refresh_switch()
                    self._sync_stopped()
                    self._publish_automatic_status()
                    self._start()
            except Exception:
                LOGGER.warning('Audio control event failed', exc_info=True)
                with self.lock:
                    self.product._stop_all()
                    self._pause('control_event_failed')
                    self._error = N_('Audio stopped. Check the selected apps and headphones, then resume audio.')
            self._drain_retired()
            if self.notice:
                self._report_problem()
            self._trace_drop_counts()

    def _switch_hub_failed(self, failed_hub, failed_peer):
        if failed_hub is not self.backend.switch_hub:
            LOGGER.info('Audio failure from an already stopped switch hub ignored')
        else:
            targets = []
            for link in list(self.links.values()):
                if failed_peer is not None and link.peer != failed_peer:
                    continue
                for ident in tuple(link.switch_streams):
                    if ident in link.cancelled:
                        continue
                    entry = link.streams.get(ident)
                    if entry is None or entry[0] != 'receive':
                        continue
                    managed = self.product.streams.get(('receive', link.peer))
                    worker = getattr(managed, 'worker', None)
                    if (managed is not None
                            and getattr(managed, 'channel', None) is link.handles.get(ident)
                            and getattr(worker, 'hub', None) is failed_hub):
                        targets.append((link, ident, worker))
            if not targets:
                LOGGER.info('Audio failure from an already stopped switch stream ignored')
                if failed_peer is None:
                    self.backend.tidy()
            else:
                for link, ident, worker in targets:
                    no_sound = (failed_peer is not None and worker is not None
                                and not worker.received
                                and time.monotonic() >= worker.startup_deadline)
                    link.switch_holds['receive'] = 'sound_timeout' if no_sound else 'worker_failed'
                    self._stop_stream(link, ident, notify=True, kind='audio_device_change')

    def _stream_failed(self, key, peer, channel):
        stale = (channel is not None and (not any(
            getattr(managed, 'channel', None) is channel
            for managed in self.product.streams.values()) or any(
            link.handles.get(ident) is channel
            for link in list(self.links.values()) for ident in tuple(link.cancelled))))
        if stale:
            LOGGER.info('Audio failure from an already stopped sender ignored')
        if not stale:
            failed_link = self.links.get(key)
            if failed_link is not None and channel is not None:
                failed_auto = next((ident for ident in failed_link.automatic_streams
                                    if failed_link.handles.get(ident) is channel), None)
                if failed_auto is not None:
                    entry = failed_link.streams.get(failed_auto)
                    if entry is not None:
                        direction = entry[0]
                        managed = self.product.streams.get((direction, failed_link.peer))
                        worker = getattr(managed, 'worker', None)
                        error_cause = getattr(worker, 'error_cause', None)
                        worker_error = getattr(worker, 'error', '')
                        self._automatic_holds[direction] = self._start_error_blocker(
                            direction, error_cause if error_cause is not None else worker_error)
                    self._stop_stream(failed_link, failed_auto, notify=True, kind='audio_device_change')
                    stale = True
                else:
                    failed_switch = next((ident for ident in failed_link.switch_streams
                                          if failed_link.handles.get(ident) is channel), None)
                    if failed_switch is not None:
                        entry = failed_link.streams.get(failed_switch)
                        if entry is not None:
                            direction = entry[0]
                            managed = self.product.streams.get((direction, failed_link.peer))
                            worker = getattr(managed, 'worker', None)
                            no_sound = (direction == 'receive' and worker is not None
                                        and not worker.received
                                        and time.monotonic() >= worker.startup_deadline)
                            error_cause = getattr(worker, 'error_cause', None)
                            worker_error = getattr(worker, 'error', '')
                            failed_link.switch_holds[direction] = (
                                'sound_timeout' if no_sound else
                                self._start_error_blocker(
                                    direction, error_cause if error_cause is not None else worker_error))
                        self._stop_stream(failed_link, failed_switch, notify=True,
                                          kind='audio_device_change')
                        stale = True
        if not stale:
            worker_error = ''
            directions = set()
            for (direction, stream_peer), managed in list(self.product.streams.items()):
                if peer is None or stream_peer == peer:
                    directions.add(direction)
                    worker_error = worker_error or getattr(getattr(managed, 'worker', None), 'error', '')
            failed = [link for link in self.links.values()
                      if peer is None or link.peer == peer]
            for link in failed:
                self._stop_link(link, kind='audio_device_change')
            if directions != {'send'}:
                self._pause('stream_failed:' + ','.join(sorted(directions)) if directions else 'stream_failed')
            if self._is_unsupported_format_error(worker_error):
                self._error = BLOCKER_COPY['unsupported_sound_format']
            elif 'timed out' in worker_error or 'No native audio frame' in worker_error:
                self._error = N_('The selected app stopped playing audio or did not start in time. Play audio in the selected app, then select Resume audio.')
            elif 'process exited' in worker_error:
                self._error = N_('The selected app closed. Open the app, choose it in App to share and allow its audio again.')
            elif 'capture session ended' in worker_error:
                self._error = N_('The Windows capture session ended. Select Resume audio to continue sharing.')
            elif 'sendto: No route to host (errno 65)' in worker_error:
                self._error = N_("The audio connection cannot reach the other computer. Check the network and Beamer's Local Network access in System Settings, then select Resume audio.")
            else:
                self._error = N_('Audio stopped because capture, playback or the audio connection failed. Check the selected app and output, then resume audio.')
            for link in failed:
                if directions != {'send'}:
                    self._mark_fault_hold(link, self._error)
                self._hold(link, self._error)
            LOGGER.warning('Audio stream failed; native workers stopped: %s',
                           worker_error or 'no worker error recorded')

    def _adapter_snapshot(self, *, active):
        if self.platform == 'macos' and getattr(self.adapter, 'supports_activity_refresh', False):
            snapshot = self.adapter.snapshot
            if getattr(self.adapter, 'request_automatic_permission', None) is not None:
                return snapshot(active=active, probe_mic=self.raw['enabled'] and self.raw.get('mic_enabled', False))
            return snapshot(active=active)
        return self.adapter.snapshot()

    def _windows_follow_output(self):
        return self.product.platform == 'windows' and 'hear_controlled' in self.raw

    def _remember_output(self, state):
        chosen = self.raw['output']
        if self._output_label[0] != chosen:
            self._output_label = (chosen, '')
        current = current_device(chosen, state.get('outputs'))
        for device in state.get('outputs') or ():
            if current and isinstance(device, dict) and device.get('id') == current and device.get('name'):
                self._output_label = (chosen, device['name'])
                break

    def _refresh_snapshot(self, *, active):
        with self.lock:
            generation = self._generation
            selecting = self._selecting
            visit = self._automatic
            has_standalone = bool(self.product.standalone_send_peers or self.product.standalone_receive_peers)
            view_sound_setup = time.monotonic() - self._sound_permission_viewed_at < OUTPUTS_VIEWED_SECONDS
            view_mic_setup = (bool(self.product.settings.get('mic_enabled'))
                              and time.monotonic() - self._mic_permission_viewed_at < OUTPUTS_VIEWED_SECONDS)
            starts = self._sound_starts()
            started, self._permission_starts = starts - self._permission_starts, starts
        try:
            recheck = getattr(self.adapter, 'recheck_permissions', None)
            if started and callable(recheck):
                recheck()
            automatic_snapshot = getattr(self.adapter, 'snapshot_automatic', None)
            standalone_snapshot = getattr(self.adapter, 'snapshot_standalone', None)
            if has_standalone and visit is None and standalone_snapshot:
                state = standalone_snapshot()
            elif has_standalone and automatic_snapshot:
                recv_state = automatic_snapshot('controller')
                send_state = automatic_snapshot('controlled')
                state = dict(send_state)
                for key in ('default_output', 'default_mic', 'mic_inputs'):
                    if key in recv_state:
                        state[key] = recv_state[key]
                blockers = dict(send_state.get('automatic_blockers') or {})
                for key, val in (recv_state.get('automatic_blockers') or {}).items():
                    blockers.setdefault(key, val)
                state['automatic_blockers'] = blockers
            elif visit is not None and automatic_snapshot:
                state = automatic_snapshot(visit[0][3])
            else:
                state = self._adapter_snapshot(active=active)
            if view_sound_setup:
                perm = self.adapter.system_audio_permission()
                if perm == 'ready':
                    self._record_sound_permission_granted()
                state = dict(state, sound_setup_permission=perm)
            if self.platform == 'macos':
                perm = state.get('sound_setup_permission') or state.get('automatic_permission')
                if perm == 'ready':
                    self._record_sound_permission_granted()
                state = dict(state, sound_permission_stale=self.sound_permission_stale(perm))
            if view_mic_setup and callable(getattr(self.adapter, 'mic_permission_status', None)):
                state = dict(state, mic_setup_permission=self.adapter.mic_permission_status())
        except Exception:
            state = {}
        now = time.monotonic()
        need_refresh = False
        with self.lock:
            current_standalone = bool(self.product.standalone_send_peers or self.product.standalone_receive_peers)
            # Selection publishes its own snapshot. The temporary permission state must not be
            # mistaken for an external device change.
            if (generation == self._generation and selecting is None
                    and self._selecting is None and self._automatic is visit
                    and has_standalone == current_standalone):
                # Streams use the chosen output's explicit id: only its own availability or the
                # capture permission matters. Unrelated devices coming and going stop nothing.
                chosen = self.product.settings['output']
                def ready(values):
                    return bool(current_device(chosen, values.get('outputs')))
                # A standalone route follows the physical default while its saved
                # device is absent. Retire only playback, including an old worker
                # which failed just before the device notification arrived.
                if (has_standalone and self.product.standalone_output(self._state)
                        != self.product.standalone_output(state)):
                    self._reset_switch_output()
                # Audio Follow resolves a new endpoint below. A manual output-loss
                # hold would mask the live fallback and pause the next visit.
                lost = (not self.product.standalone_receive_peers and not self._windows_follow_output()
                        and ready(self._state) and not ready(state))
                receiving = [link for link in self.links.values()
                             if any(direction == 'receive' for direction, _began in link.streams.values())]
                receiving_peers = {link.peer for link in receiving}
                only_receiving = bool(receiving) and all(
                    direction == 'receive' for direction, _peer in self.product.streams)
                if lost or state.get('permission') != self._state.get('permission'):
                    self._invalidate('audio_device_change', reason='output_unavailable' if lost else None,
                                     preserve_automatic=True)
                    if lost:
                        for link in self.links.values():
                            if link.peer in receiving_peers:
                                link.held = OUTPUT_LISTENER_HOLD
                    if self._automatic is None and ((lost and not only_receiving)
                            or (self._state.get('permission') == 'ready'
                                and state.get('permission') != 'ready')):
                        self._pause('output_lost' if lost and not only_receiving else
                                    'permission_lost' if state.get('permission') in ('denied', 'not_determined') else
                                    'capture_unavailable')
                if lost:
                    self._error = OUTPUT_LOST_PAUSED_STATUS if self.product._paused else OUTPUT_LOST_STATUS
                elif self._error in (OUTPUT_LOST_STATUS, OUTPUT_LOST_PAUSED_STATUS,
                                     tr(OUTPUT_UNAVAILABLE_REFUSAL)) and ready(state):
                    self._error = ''
                self._state = state
                self._permissions_seen(state)
                self._remember_output(state)
                self.product.snapshot = state
                if visit is not None:
                    self._refresh_automatic_endpoints(visit)
                self._last_snapshot = now
            elif has_standalone != current_standalone:
                need_refresh = True
            else:
                self._last_snapshot = now
        if need_refresh:
            self._outputs_changed()

    def _refresh_automatic_endpoints(self, visit):
        key, _, _, role = visit[0]
        link = self.links[key]
        previous = self._automatic_endpoints if self._automatic_snapshot_visit is visit else {}
        directions = (('receive', 'mic_send') if role == 'controller' else ('send', 'mic_receive'))
        current = {}
        for direction in directions:
            output = self.product.automatic_endpoint(direction, self._state)
            if not self.product._allowed(direction, link.peer):
                output = ''
            recording = self._state.get('virtual_mic_input', '') if output and direction == 'mic_receive' else ''
            current[direction] = (output, recording)
        self._automatic_endpoints = current
        self._automatic_snapshot_visit = visit
        changed = {direction for direction in previous if previous[direction] != current[direction]}
        if not changed:
            return
        for direction in changed:
            self._automatic_holds.pop(direction, None)
        for ident in tuple(link.automatic_streams):
            direction = directions[stream_kind(ident) == STREAM_KIND_MIC]
            if direction in changed:
                self._stop_stream(link, ident, notify=True, kind='audio_device_change')

    def close(self):
        self.stop.set()
        try:
            self.events.put_nowait(('stop',))
        except queue.Full:
            pass
        try:
            with self.lock:
                sources_thread = self._sources_thread
                self._invalidate()
                self.product.close()
                for key, link in self.links.items():
                    self.approvals.detach(key)
                    self._stop_link(link)
                self.links.clear()
                self._automatic_stops.clear()
                self.backend.tidy()
            self._drain_retired()
            if self.thread and threading.current_thread() is not self.thread:
                self.thread.join(2)
        finally:
            self._flush_traces()
        if sources_thread and threading.current_thread() is not sources_thread:
            sources_thread.join()
        close_adapter = getattr(self.adapter, 'close', None)
        if close_adapter is not None:
            close_adapter()
