"""Core Audio helper adapter. Import and device snapshots never request permission."""

import json
import os
from pathlib import Path
import platform
import select
import struct
import subprocess
import sys
import threading
import time

from core import feature_flags
from core.audio_devices import OutputMonitor, OUTPUT_MONITOR_RETRY_SECONDS, default_endpoint
from core.audio_apps import ALL_APPS
from core.i18n import tr

FRAME_BYTES = 1920
VIRTUAL_MIC_TOKENS = (
    'blackhole',
    'loopback',
    'soundflower',
    'vb-cable',
    'vb-audio',
    'cable input',
    'virtual audio',
    'virtual mic',
    'existential audio',
    'beamer virtual',
)


def is_virtual_mic_device(name):
    if not isinstance(name, str):
        return False
    lowered = name.casefold()
    return any(token in lowered for token in VIRTUAL_MIC_TOKENS)


def child_identity(process):
    if type(process.pid) is not int or process.pid <= 0:
        return None
    result = subprocess.run(['/bin/ps', '-p', str(process.pid), '-o', 'pid=,ppid=,lstart='],
                            capture_output=True, text=True, timeout=1, check=False)
    fields = result.stdout.strip().split(None, 2)
    if (result.returncode == 0 and len(fields) == 3
            and fields[0] == str(process.pid) and fields[1] == str(os.getpid())):
        return tuple(fields)
    return None


def signal_owned_child(process, identity, signal_child):
    if process.poll() is not None:
        return
    if identity is None or child_identity(process) != identity:
        raise OSError('Native audio child ownership could not be verified; no signal sent')
    signal_child()


class NativeAudioWorker:
    """A bounded pipe transport; terminating the child releases native device ownership."""

    def __init__(self, command, *, startup_timeout=5.0):
        self._process_lock = threading.RLock()
        command = list(command)
        self.capture_started = False
        self.capture_gated = len(command) > 1 and command[1] in ('tap-live', 'tap-all-live', 'synthetic-pcm', 'synthetic-silence')
        if self.capture_gated:
            command.append('await-sender')
        self.command = tuple(command)
        self.closed = False
        self._pending = bytearray()
        # PEP 446 makes Python-created descriptors non-inheritable, so posix_spawn is safe here.
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0, close_fds=False)
        self.process_identity = None
        try:
            self.process_identity = child_identity(self.process)
            os.set_blocking(self.process.stdout.fileno(), False)
            os.set_blocking(self.process.stdin.fileno(), False)
            os.set_blocking(self.process.stderr.fileno(), False)
            deadline = time.monotonic() + startup_timeout
            ready = bytearray()
            while ready != b'ready\n':
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(ready) >= 6:
                    raise TimeoutError('Native audio helper did not become ready')
                if not select.select([self.process.stdout], [], [], remaining)[0]:
                    raise TimeoutError('Native audio helper startup timed out')
                value = os.read(self.process.stdout.fileno(), 1)
                if not value:
                    raise OSError(self._error_message(tr("Audio access was refused")))
                ready.extend(value)
        except BaseException:
            self.close()
            raise

    def _error_message(self, fallback):
        try:
            if self.process.stderr is not None:
                message = json.loads(os.read(self.process.stderr.fileno(), 4096))
                if isinstance(message, dict) and isinstance(message.get('error'), str):
                    return message['error'][:512]
        except (OSError, ValueError):
            pass
        return fallback

    def read_frame(self, timeout):
        self.start_capture()
        deadline = time.monotonic() + max(0, min(float(timeout), 5))
        while len(self._pending) < FRAME_BYTES + 8:
            if self.closed:
                raise EOFError('Capture is stopped')
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                raise TimeoutError('No native audio frame')
            value = os.read(self.process.stdout.fileno(), FRAME_BYTES + 8 - len(self._pending))
            if not value:
                raise EOFError(self._error_message(tr("Audio source disconnected")))
            self._pending.extend(value)
        record = bytes(self._pending)
        self._pending.clear()
        captured_ns = struct.unpack_from('<Q', record)[0]
        if not captured_ns:
            raise EOFError('Native capture stopped')
        return captured_ns, record[8:]

    def start_capture(self):
        if getattr(self, 'capture_gated', False):
            with self._process_lock:
                if not self.capture_started:
                    if self.closed or os.write(self.process.stdin.fileno(), b'S') != 1:
                        raise EOFError('Native capture could not start')
                    self.capture_started = True

    def write_frame(self, pcm, deadline):
        with self._process_lock:
            return self._write_frame(pcm, deadline)

    def _write_frame(self, pcm, deadline):
        if self.closed or self.process.poll() is not None:
            raise EOFError(self._error_message(tr("Audio output disconnected")))
        if not isinstance(pcm, bytes) or len(pcm) != FRAME_BYTES:
            raise ValueError('Expected one 10 ms stereo signed-16 frame')
        if not isinstance(deadline, int) or not 0 < deadline < 2**64:
            raise ValueError('Expected monotonic nanosecond playback deadline')
        now = time.monotonic_ns()
        if deadline <= now:
            return False
        if deadline - now > 120_000_000:
            raise ValueError('Playback deadline exceeds native queue limit')
        # A partial record must stop the stream; retrying it later could miss its deadline.
        try:
            written = os.write(self.process.stdin.fileno(), struct.pack('<Q', deadline) + pcm)
        except BlockingIOError:
            return False
        except BrokenPipeError as error:
            raise EOFError('Output device was lost') from error
        if written != FRAME_BYTES + 8:
            self.close()
            raise OSError('Partial native audio record')
        return True

    def close(self):
        with self._process_lock:
            if getattr(self, '_cleanup_complete', False):
                return
            self.closed = True
            self._pending.clear()
            try:
                if self.process.stdin is not None:
                    self.process.stdin.close()
                if self.process.poll() is None:
                    try:
                        self.process.wait(timeout=.5)
                    except subprocess.TimeoutExpired:
                        signal_owned_child(self.process, self.process_identity, self.process.terminate)
                        try:
                            self.process.wait(timeout=.5)
                        except subprocess.TimeoutExpired:
                            signal_owned_child(self.process, self.process_identity, self.process.kill)
                            self.process.wait(timeout=.5)
                self._cleanup_complete = True
            finally:
                for pipe in (self.process.stdout, self.process.stderr):
                    if pipe is not None:
                        pipe.close()


class _MacSpeakerMute:
    def __init__(self, helper):
        self.helper = helper
        self.device = ''

    def _run(self, *args):
        if not self.helper:
            return ''
        try:
            result = subprocess.run([self.helper, *args], capture_output=True, text=True, timeout=1.0)
            return result.stdout.strip() if result.returncode == 0 else ''
        except (OSError, subprocess.SubprocessError):
            return ''

    def acquire(self):
        self.device = self.device or self._run('mute-built-in-speakers')
        return bool(self.device)

    def restore(self):
        if self.device:
            device, self.device = self.device, ''
            self._run('restore-speaker-mute', device)


class MacAudioAdapter:
    supports_activity_refresh = True

    def __init__(self, helper=None, *, supported=None, mac_version=None):
        self.helper = str(helper or Path(sys.executable).parent / 'beamer-audio')
        if mac_version is None:
            try:
                mac_version = (tuple(map(int, platform.mac_ver()[0].split('.')[:2]))
                               if sys.platform == 'darwin' else (0, 0))
            except ValueError:
                mac_version = (0, 0)
        self.mac_version = tuple(mac_version)
        if supported is None:
            supported = (sys.platform == 'darwin' and self.mac_version >= (14, 2)
                         and os.path.isfile(self.helper) and os.access(self.helper, os.X_OK))
        self.supported = bool(supported)
        self.sources = ()
        self._all_captures = set()
        self._tap_only_captures = set()
        self._players = set()
        self._mic_captures = set()
        self._mic_players = set()
        self._output_monitor = None
        self._monitor_retry_at = 0.0
        self._outputs_changed = None
        self._lock = threading.RLock()
        self._closed = False
        self.last_error = ''
        self.permission = 'not_determined' if self.supported else 'unavailable'
        self.mic_permission = 'not_determined' if self.supported else 'unavailable'
        self._permission_checks = {}

    def set_sources(self, pids):
        all_apps = isinstance(pids, (tuple, list)) and tuple(pids) == (ALL_APPS,)
        if not all_apps and (not isinstance(pids, (tuple, list)) or not 1 <= len(pids) <= 32
                or any(type(pid) is not int or not 0 < pid <= 2**31 - 1 for pid in pids)):
            raise ValueError('Select between one and 32 source process IDs')
        sources = (ALL_APPS,) if all_apps else tuple(sorted(set(pids)))
        if self.sources != sources:
            self.last_error = ''
            self.permission = 'not_determined' if self.supported else 'unavailable'
        self.sources = sources

    def _worker(self, arguments, **options):
        if not self.supported:
            raise OSError('Native Mac audio helper is unavailable')
        return NativeAudioWorker([self.helper, *arguments], **options)

    def _preflight(self, command):
        now = time.monotonic()
        with self._lock:
            checked, state = self._permission_checks.get(command, (float('-inf'), 'unavailable'))
            if not self.supported or self._closed:
                return 'unavailable'
            if now - checked < 2.0:
                return state
        try:
            result = subprocess.run([self.helper, command], capture_output=True, timeout=1,
                                    check=True, close_fds=False)
            state = result.stdout.decode('ascii').strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            state = 'unavailable'
        if state not in ('ready', 'denied', 'not_determined', 'unavailable', 'mic_entitlement'):
            state = 'unavailable'
        with self._lock:
            self._permission_checks[command] = now, state
        return state

    def system_audio_permission(self):
        return self._preflight('system-audio-preflight')

    def request_automatic_permission(self, direction, _endpoint):
        if direction == 'mic_send':
            arguments = ['mic-permission']
            probe = 'mic-preflight'
        elif direction == 'send':
            arguments = ['system-audio-permission']
            probe = 'system-audio-preflight'
        else:
            return False
        with self._lock:
            if self._closed:
                return False
        try:
            worker = self._worker(arguments, startup_timeout=60.0)
            worker.close()
        except (OSError, TimeoutError):
            return False
        finally:
            with self._lock:
                self._permission_checks.pop(probe, None)
        return True

    def enumerate_outputs(self):
        with self._lock:
            if self._closed or not self.supported:
                return []
            now = time.monotonic()
            if (self._output_monitor is not None and self._output_monitor.failed
                    and now >= self._monitor_retry_at):
                self._output_monitor.close()
                self._output_monitor = None
            if self._output_monitor is None:
                self._monitor_retry_at = now + OUTPUT_MONITOR_RETRY_SECONDS
                self._output_monitor = OutputMonitor([self.helper, 'outputs-watch'],
                    on_change=self._outputs_changed, close_fds=False)
            return self._output_monitor.snapshot()

    def set_outputs_changed(self, callback):
        self._outputs_changed = callback
        if self._output_monitor is not None:
            self._output_monitor.on_change = callback

    def enumerate_sources(self):
        if not self.supported:
            return []
        result = subprocess.run([self.helper, 'sources'], capture_output=True, timeout=2, check=True,
                                close_fds=False)
        if len(result.stdout) > 65_536:
            raise ValueError('Oversized native source list')
        values = json.loads(result.stdout)
        if not isinstance(values, list) or len(values) > 256:
            raise ValueError('Invalid native source list')
        return [dict(id=value['id'], name=value['name'], available=True,
                     **({key: value[key] for key in ('app_id', 'audio', 'window', 'capture') if key in value}
                        if value.get('app_id') else {})) for value in values
                if isinstance(value, dict) and isinstance(value.get('id'), str)
                and len(value['id']) <= 10 and value['id'].isascii() and value['id'].isdecimal()
                and 0 < int(value['id']) <= 2**31 - 1
                and int(value['id']) not in (os.getpid(), os.getppid())
                and isinstance(value.get('name'), str) and len(value['name']) <= 512
                and value.get('available') is True]

    def enumerate_mic_outputs(self, outputs=None):
        devices = self.enumerate_outputs() if outputs is None else outputs
        return [dict(item, virtual=True) for item in devices
                if isinstance(item, dict) and item.get('available') is True
                and isinstance(item.get('id'), str) and item['id']
                and is_virtual_mic_device(item.get('name', ''))]

    def _tap_only_clock_supported(self):
        return self.supported and self.mac_version >= (14, 4)

    def snapshot(self, *, active=True, probe_mic=False):
        outputs = self.enumerate_outputs()
        mic_outputs = self.enumerate_mic_outputs(outputs)
        available = self.supported and not self._closed
        tap_only = feature_flags.AUDIO_SWITCH_ENABLED and available and self._tap_only_clock_supported()
        blockers = {}
        if available and probe_mic:
            permission = self._preflight('mic-preflight')
            if permission == 'mic_entitlement':
                blockers['mic_send'] = permission
                permission = 'unavailable'
            self.mic_permission = permission
        with self._lock:
            _, inputs = self._output_monitor.device_snapshot() if self._output_monitor else ([], [])
        inputs = [row for row in inputs if not row.get('virtual') and not is_virtual_mic_device(row['name'])]
        return dict(automatic_blockers=blockers, capture_available=available, playback_available=available and bool(outputs),
                    permission=self.permission, route=tuple(sorted(value['id'] for value in outputs)),
                    outputs=outputs,
                    mic_capture_available=available,
                    mic_playback_available=available and bool(mic_outputs),
                    mic_permission=self.mic_permission if available else 'unavailable',
                    mic_outputs=mic_outputs, mic_inputs=inputs,
                    mac_tap_no_blackhole=feature_flags.AUDIO_SWITCH_ENABLED and available,
                    tap_only_clock_available=tap_only,
                    supports_duplex_all_apps=tap_only,
                    supports_per_app_routing=feature_flags.audio_mixer_enabled() and available,
                    supports_per_app_remote_only=feature_flags.audio_mixer_enabled() and available,
                    supports_other_apps_exclusion=feature_flags.audio_mixer_enabled() and available)

    def snapshot_automatic(self, role):
        state = self.snapshot(probe_mic=role == 'controller')
        physical = lambda row: not row.get('virtual') and not is_virtual_mic_device(row['name'])
        outputs = state['outputs']
        if role == 'controller':
            state.update(default_output=default_endpoint(outputs, allowed=physical),
                         default_mic=default_endpoint(state['mic_inputs'], allowed=physical))
        else:
            # A usable loopback must expose input streams on the same device UID.
            targets = [row for row in outputs
                       if row.get('available') is True and row.get('virtual') is True
                       and row.get('input_streams', -1) > 0 and 'blackhole' in row['name'].casefold()]
            target = targets[0] if len(targets) == 1 else {}
            clock = default_endpoint(outputs, allowed=lambda row: physical(row) and row.get('input_streams') == 0)
            if not clock and default_endpoint(outputs, allowed=lambda row: True):
                state['automatic_blockers']['send'] = 'unsafe_sound_capture'
            state.update(virtual_mic_output=target.get('id', ''),
                         virtual_mic_input_name=target.get('name', ''),
                         sound_capture_endpoint=clock,
                         automatic_permission=self.system_audio_permission() if clock else 'unavailable')
        return state

    def capture_automatic(self, endpoint, *, mute_local_speaker=False, tap_only_clock=False):
        if tap_only_clock and not feature_flags.AUDIO_SWITCH_ENABLED:
            raise OSError('Standalone audio capture is disabled')
        with self._lock:
            if self._closed or self.system_audio_permission() != 'ready':
                raise PermissionError('System audio permission is not granted')
            if tap_only_clock and self._tap_only_clock_supported():
                self._has_live_workers(self._tap_only_captures)
                worker = self._worker(['tap-all-live', str(os.getpid()), '--clock-mode', 'tap-only',
                                       '--mute-behavior', 'muted'])
                self._tap_only_captures.add(worker)
                return worker
            if self._has_live_workers(self._players):
                raise OSError('Stop Beamer playback before capturing all apps')
            self._has_live_workers(self._all_captures)
            worker = self._worker(['tap-all-live', str(os.getpid()), '--capture-clock', endpoint])
            self._all_captures.add(worker)
            return worker

    def control_speaker_mute(self):
        return _MacSpeakerMute(self.helper)

    def capture_approved_app(self, pids, endpoint):
        with self._lock:
            if self._closed or self.system_audio_permission() != 'ready':
                raise PermissionError('System audio permission is not granted')
            return self._worker(['tap-live', ','.join(map(str, pids)), '--capture-clock', endpoint])

    def capture_program(self, pids, *, mute_local=True, endpoint=None, tap_only_clock=None):
        """Capture one programme's PID set via Core Audio process tap without BlackHole."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        with self._lock:
            if self._closed or self.system_audio_permission() != 'ready':
                raise PermissionError('System audio permission is not granted')
            if not pids or len(pids) > 32 or any(type(pid) is not int or pid <= 0 for pid in pids):
                raise ValueError('Choose between one and 32 source process IDs')
            use_tap_only = self._tap_only_clock_supported() if tap_only_clock is None else bool(tap_only_clock)
            args = ['tap-live', ','.join(map(str, sorted(set(pids))))]
            if use_tap_only:
                args.extend(['--clock-mode', 'tap-only'])
            elif endpoint:
                args.extend(['--capture-clock', endpoint])
            args.extend(['--mute-behavior', 'muted' if mute_local else 'unmuted'])
            return self._worker(args)

    def capture_other_apps(self, excluded_pids=(), *, mute_local=True, endpoint=None, tap_only_clock=None):
        """Capture all apps except Beamer and explicitly overridden programme PIDs."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        with self._lock:
            if self._closed or self.system_audio_permission() != 'ready':
                raise PermissionError('System audio permission is not granted')
            use_tap_only = self._tap_only_clock_supported() if tap_only_clock is None else bool(tap_only_clock)
            if not use_tap_only and self._has_live_workers(self._players):
                raise OSError('Stop Beamer playback before capturing all apps')
            args = ['tap-all-live', str(os.getpid())]
            if use_tap_only:
                args.extend(['--clock-mode', 'tap-only'])
            elif endpoint:
                args.extend(['--capture-clock', endpoint])
            args.extend(['--mute-behavior', 'muted' if mute_local else 'unmuted'])
            clean_excluded = sorted({pid for pid in excluded_pids if type(pid) is int and pid > 0})
            if clean_excluded:
                args.extend(['--exclude-pids', ','.join(map(str, clean_excluded[:64]))])
            worker = self._worker(args)
            (self._tap_only_captures if use_tap_only else self._all_captures).add(worker)
            return worker

    def capture_automatic_mic(self, endpoint, *, selected=False):
        with self._lock:
            if self._closed or self.mic_permission != 'ready':
                raise PermissionError('Microphone permission is not granted')
            self._has_live_workers(self._mic_captures)
            arguments = ['mic-live', endpoint]
            if selected:
                arguments.append('--selected')
            worker = self._worker(arguments)
            self._mic_captures.add(worker)
            return worker

    def request_mic_permission(self):
        with self._lock:
            if self._closed or not self.supported:
                return 'unavailable'
            try:
                worker = self._worker(['mic-permission'])
                worker.close()
            except (OSError, TimeoutError) as error:
                self.last_error = str(error)
                self.mic_permission = 'denied'
            else:
                self.last_error = ''
                self.mic_permission = 'ready'
            self._permission_checks.pop('mic-preflight', None)
            return self.mic_permission

    def request_permission(self):
        with self._lock:
            if self._closed or not self.sources or not self.supported:
                return 'unavailable'
            try:
                all_apps = self.sources == (ALL_APPS,)
                if all_apps and self._has_live_workers(self._players):
                    raise OSError('Stop Beamer playback before capturing all apps')
                self._has_live_workers(self._all_captures)
                worker = self._worker(self._capture_arguments(permission=True))
                if all_apps:
                    self._all_captures.add(worker)
                worker.close()
            except (OSError, TimeoutError) as error:
                self.last_error = str(error)
                self.permission = 'denied'
            else:
                self.last_error = ''
                self.permission = 'ready'
            return self.permission

    def capture(self, pids, *, mute_local_speaker=False):
        with self._lock:
            if (self._closed or not self.sources or self.permission != 'ready'
                    or tuple(sorted(set(pids))) != self.sources):
                raise PermissionError('Select and explicitly authorise these source processes first')
            try:
                all_apps = self.sources == (ALL_APPS,)
                if all_apps and self._has_live_workers(self._players):
                    raise OSError('Stop Beamer playback before capturing all apps')
                self._has_live_workers(self._all_captures)
                worker = self._worker(self._capture_arguments())
                if all_apps:
                    self._all_captures.add(worker)
                return worker
            except (OSError, TimeoutError) as error:
                self.last_error = str(error)
                self.permission = 'denied'
                raise

    def capture_mic(self):
        with self._lock:
            if self._closed or not self.supported or self.mic_permission != 'ready':
                raise PermissionError('Authorise microphone access before sharing microphone audio')
            self._has_live_workers(self._mic_captures)
            try:
                worker = self._worker(['mic-live'])
                self._mic_captures.add(worker)
                return worker
            except (OSError, TimeoutError) as error:
                self.last_error = str(error)
                self.mic_permission = 'denied'
                raise

    @staticmethod
    def _worker_live(worker):
        # A failed close can leave a native process alive after its Python closed flag is set.
        return not worker.closed or worker.process.poll() is None

    def _has_live_workers(self, workers):
        for worker in list(workers):
            if not self._worker_live(worker):
                workers.remove(worker)
        return bool(workers)

    def _capture_arguments(self, *, permission=False):
        if self.sources == (ALL_APPS,):
            return ['tap-all-permission' if permission else 'tap-all-live', str(os.getpid())]
        return ['tap-permission' if permission else 'tap-live', ','.join(map(str, self.sources))]

    def playback(self, output_id):
        with self._lock:
            if self._closed or self._has_live_workers(self._all_captures):
                raise OSError('Stop all-app capture before starting Beamer playback')
            self._has_live_workers(self._players)
            if (not isinstance(output_id, str) or not output_id or len(output_id) > 512
                    or any(ord(char) < 32 for char in output_id)
                    or not any(value['id'] == output_id and value['available'] is True
                               for value in self.enumerate_outputs())):
                raise ValueError('Selected output device is unavailable')
            worker = self._worker(['playback-device', output_id])
            self._players.add(worker)
            return worker

    def playback_mic(self, output_id):
        with self._lock:
            if self._closed or not self.supported:
                raise OSError('Native Mac audio helper is unavailable')
            self._has_live_workers(self._mic_players)
            if (not isinstance(output_id, str) or not output_id or len(output_id) > 512
                    or any(ord(char) < 32 for char in output_id)
                    or not any(value['id'] == output_id and value['available'] is True
                               for value in self.enumerate_outputs())):
                raise ValueError('Selected virtual microphone device is unavailable')
            worker = self._worker(['playback-device', output_id])
            self._mic_players.add(worker)
            return worker

    def close(self):
        with self._lock:
            self._closed = True
            for worker in (list(self._all_captures) + list(self._tap_only_captures) + list(self._players)
                           + list(self._mic_captures) + list(self._mic_players)):
                worker.close()
            if self._output_monitor is not None:
                self._output_monitor.close()
