"""Core Audio helper adapter. Import and device snapshots never request permission."""

import json
import logging
import os
from pathlib import Path
import platform
import plistlib
import select
import struct
import subprocess
import sys
import threading
import time

from core import feature_flags
from core.audio_devices import OutputMonitor, OUTPUT_MONITOR_RETRY_SECONDS, default_endpoint
from core.audio_apps import ALL_APPS
from core.audio_mutes import SpeakerMutes
from core.audio_product import LOCAL_SILENT
from core.i18n import tr

LOGGER = logging.getLogger(__name__)
FRAME_BYTES = 1920
WRITE_STALL_TIMEOUT_SECONDS = 1.0
SOURCE_REUSE_SECONDS = 2.0
SOURCE_REQUEST_TIMEOUT_SECONDS = 2.0
CAPTURE_END_REASON_SECONDS = .5
PERMISSION_REUSE_SECONDS = 2.0
PERMISSION_BACKGROUND_REUSE_SECONDS = 30.0
PREFLIGHTS = ('system-audio-preflight', 'mic-preflight')
UNSUPPORTED_TAP_FORMAT_PREFIXES = (
    'Tap format is not stereo float PCM',
    'Capture format is not 48 kHz stereo float PCM',
)


class UnsupportedTapFormatError(OSError):
    """Raised when macOS audio capture or process tap is not stereo float PCM."""


def is_unsupported_tap_format_error(error):
    if isinstance(error, UnsupportedTapFormatError):
        return True
    text = str(error) if isinstance(error, BaseException) else error if isinstance(error, str) else ''
    return any(prefix in text for prefix in UNSUPPORTED_TAP_FORMAT_PREFIXES)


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
        # The helper reads the first level straight after the start byte, then one byte per change.
        self._local_level = self._sent_local_level = None
        if '--local-level' in command:
            index = command.index('--local-level')
            self._local_level = self._sent_local_level = int(command[index + 1])
        self._local_problem = ''
        if self.capture_gated:
            command.append('await-sender')
        self.command = tuple(command)
        self.closed = False
        self._pending = bytearray()
        self._write_pending = bytearray()
        self._write_pending_since = None
        self._stderr_pending = bytearray()
        self._last_stderr_error = None
        self._playback_counters = {
            'deadline_trims': 0,
            'trimmed_frames': 0,
            'resyncs': 0,
            'dropped_for_latency': 0,
            'resync_reasons': {},
        }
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
                    message = self._error_message(tr("Audio access was refused"))
                    if is_unsupported_tap_format_error(message):
                        raise UnsupportedTapFormatError(message)
                    raise OSError(message)
                ready.extend(value)
        except BaseException:
            self.close()
            raise

    def source_list(self):
        with self._process_lock:
            if self.closed or os.write(self.process.stdin.fileno(), b'S') != 1:
                raise OSError('Source helper is unavailable')
            deadline = time.monotonic() + SOURCE_REQUEST_TIMEOUT_SECONDS
            data = bytearray()
            while True:
                self._drain_stderr()
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                    raise TimeoutError('Native source list timed out')
                chunk = os.read(self.process.stdout.fileno(), 65537 - len(data))
                if not chunk:
                    raise OSError('Incomplete native source list')
                data.extend(chunk)
                if len(data) > 65536:
                    raise ValueError('Oversized native source list')
                if b'\n' in chunk:
                    if chunk.index(b'\n') != len(chunk) - 1:
                        raise ValueError('Unexpected native source data')
                    return bytes(data)

    def _consume_stderr_line(self, line):
        try:
            message = json.loads(line)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        if isinstance(message.get('error'), str):
            self._last_stderr_error = message['error'][:512]
        if message.get('local_playback') in ('silent', 'ok'):
            problem = LOCAL_SILENT if message['local_playback'] == 'silent' else ''
            if problem and problem != getattr(self, '_local_problem', ''):
                LOGGER.warning('Mac local playback is silent: %s', str(message.get('reason', ''))[:512])
            self._local_problem = problem
        counters = getattr(self, '_playback_counters', None)
        if counters is None:
            counters = {
                'deadline_trims': 0,
                'trimmed_frames': 0,
                'resyncs': 0,
                'dropped_for_latency': 0,
                'resync_reasons': {},
            }
            self._playback_counters = counters
        for source_key, dest_key in (
            ('deadline_trims', 'deadline_trims'),
            ('trimmed_samples', 'trimmed_frames'),
            ('trimmed_frames', 'trimmed_frames'),
            ('resyncs', 'resyncs'),
            ('dropped_for_latency', 'dropped_for_latency'),
        ):
            value = message.get(source_key)
            if type(value) is int and value >= 0:
                counters[dest_key] = max(counters.get(dest_key, 0), value)
        reasons = message.get('resync_reasons')
        if isinstance(reasons, dict):
            clean = {
                key[:32]: value for key, value in reasons.items()
                if isinstance(key, str) and key and type(value) is int and value >= 0
            }
            if clean:
                counters['resync_reasons'] = clean

    def _drain_stderr(self, *, consume_partial=False):
        stderr = getattr(getattr(self, 'process', None), 'stderr', None)
        if stderr is None or getattr(stderr, 'closed', False):
            return
        try:
            fd = stderr.fileno()
        except (OSError, ValueError, AttributeError):
            return
        if type(fd) is not int or fd < 0:
            return
        pending = getattr(self, '_stderr_pending', None)
        if pending is None:
            pending = bytearray()
            self._stderr_pending = pending
        for _ in range(16):
            try:
                chunk = os.read(fd, 4096)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            pending.extend(chunk)
            if len(chunk) < 4096:
                break
        if len(pending) > 65_536:
            del pending[:-65_536]
        while True:
            newline = pending.find(b'\n')
            if newline < 0:
                break
            line = bytes(pending[:newline]).strip()
            del pending[:newline + 1]
            if line:
                self._consume_stderr_line(line)
        if consume_partial and pending:
            tail = bytes(pending).strip()
            pending.clear()
            if tail:
                self._consume_stderr_line(tail)

    def playback_counters(self):
        lock = getattr(self, '_process_lock', None)
        if lock is not None:
            with lock:
                self._drain_stderr()
                counters = getattr(self, '_playback_counters', None) or {}
                return {
                    'deadline_trims': counters.get('deadline_trims', 0),
                    'trimmed_frames': counters.get('trimmed_frames', 0),
                    'resyncs': counters.get('resyncs', 0),
                    'dropped_for_latency': counters.get('dropped_for_latency', 0),
                    'resync_reasons': dict(counters.get('resync_reasons', {})),
                }
        self._drain_stderr()
        counters = getattr(self, '_playback_counters', None) or {}
        return {
            'deadline_trims': counters.get('deadline_trims', 0),
            'trimmed_frames': counters.get('trimmed_frames', 0),
            'resyncs': counters.get('resyncs', 0),
            'dropped_for_latency': counters.get('dropped_for_latency', 0),
            'resync_reasons': dict(counters.get('resync_reasons', {})),
        }

    def _error_message(self, fallback):
        self._drain_stderr(consume_partial=True)
        error = getattr(self, '_last_stderr_error', None)
        if error:
            self._last_stderr_error = None
            return error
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
                message = self._error_message(tr("Audio source disconnected"))
                if is_unsupported_tap_format_error(message):
                    raise UnsupportedTapFormatError(message)
                raise EOFError(message)
            self._pending.extend(value)
        record = bytes(self._pending)
        self._pending.clear()
        captured_ns = struct.unpack_from('<Q', record)[0]
        if not captured_ns:
            reason_due = time.monotonic() + CAPTURE_END_REASON_SECONDS
            while (not self._last_stderr_error and not self.closed and self.process.poll() is None
                   and time.monotonic() < reason_due):
                self._drain_stderr()
                time.sleep(.01)
            message = self._error_message(tr("Audio source disconnected"))
            if is_unsupported_tap_format_error(message):
                raise UnsupportedTapFormatError(message)
            raise EOFError(message)
        return captured_ns, record[8:]

    def start_capture(self):
        if getattr(self, 'capture_gated', False):
            with self._process_lock:
                if not self.capture_started:
                    if self.closed or os.write(self.process.stdin.fileno(), b'S') != 1:
                        raise EOFError('Native capture could not start')
                    self.capture_started = True
                    level = getattr(self, '_local_level', None)
                    if level is not None and level != getattr(self, '_sent_local_level', None):
                        try:
                            if os.write(self.process.stdin.fileno(), bytes([level])) == 1:
                                self._sent_local_level = level
                        except OSError:
                            pass

    def set_local_level(self, level):
        if getattr(self, '_local_level', None) is None:
            return
        with self._process_lock:
            self._local_level = level
            # The start byte must reach the helper first. Its command line holds the opening level.
            if self.closed or not self.capture_started or level == self._sent_local_level:
                return
            try:
                if os.write(self.process.stdin.fileno(), bytes([level])) == 1:
                    self._sent_local_level = level
            except OSError:
                pass  # A full pipe keeps the level for the next pass. A lost helper ends read_frame.

    def local_playback_problem(self):
        if getattr(self, '_local_level', None) is None:
            return ''
        with self._process_lock:
            if not self.closed:
                self._drain_stderr()
            return self._local_problem if self._local_level else ''

    def write_frame(self, pcm, deadline):
        with self._process_lock:
            return self._write_frame(pcm, deadline)

    def _flush_pending_write(self, fd):
        pending = getattr(self, '_write_pending', None)
        if not pending:
            return True
        while pending:
            try:
                written = os.write(fd, pending)
            except BlockingIOError:
                since = getattr(self, '_write_pending_since', None)
                if since is not None and time.monotonic() - since >= WRITE_STALL_TIMEOUT_SECONDS:
                    pending.clear()
                    self._write_pending_since = None
                    self.close()
                    raise EOFError('Audio output stalled')
                return False
            except InterruptedError:
                continue
            except BrokenPipeError as error:
                pending.clear()
                self._write_pending_since = None
                raise EOFError('Output device was lost') from error
            if written <= 0:
                return False
            del pending[:written]
            self._write_pending_since = time.monotonic() if pending else None
        return True

    def _stash_pending_write(self, tail):
        pending = getattr(self, '_write_pending', None)
        if pending is None:
            pending = bytearray()
            self._write_pending = pending
        pending[:] = tail
        self._write_pending_since = time.monotonic()

    def _write_frame(self, pcm, deadline):
        if self.closed or self.process.poll() is not None:
            raise EOFError(self._error_message(tr("Audio output disconnected")))
        if not isinstance(pcm, bytes) or len(pcm) != FRAME_BYTES:
            raise ValueError('Expected one 10 ms stereo signed-16 frame')
        if not isinstance(deadline, int) or not 0 < deadline < 2**64:
            raise ValueError('Expected monotonic nanosecond playback deadline')
        now = time.monotonic_ns()
        if deadline - now > 120_000_000:
            raise ValueError('Playback deadline exceeds native queue limit')
        fd = self.process.stdin.fileno()
        if not self._flush_pending_write(fd):
            self._drain_stderr()
            return False
        if deadline <= now:
            return False
        # Preserve 1928-byte framing across non-blocking partial pipe writes; any record
        # completed after its deadline is discarded cleanly by the native helper.
        record = struct.pack('<Q', deadline) + pcm
        offset = 0
        while offset < len(record):
            try:
                written = os.write(fd, record[offset:] if offset else record)
            except BlockingIOError:
                if offset:
                    self._stash_pending_write(record[offset:])
                    self._drain_stderr()
                return False
            except InterruptedError:
                continue
            except BrokenPipeError as error:
                raise EOFError('Output device was lost') from error
            if written <= 0:
                if offset:
                    self._stash_pending_write(record[offset:])
                    self._drain_stderr()
                return False
            offset += written
        self._drain_stderr()
        return True

    def close(self):
        with self._process_lock:
            if getattr(self, '_cleanup_complete', False):
                return
            self.closed = True
            self._pending.clear()
            write_pending = getattr(self, '_write_pending', None)
            if write_pending is not None:
                write_pending.clear()
            self._write_pending_since = None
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
                self._drain_stderr(consume_partial=True)
                self._cleanup_complete = True
            finally:
                for pipe in (self.process.stdout, self.process.stderr):
                    if pipe is not None:
                        pipe.close()


class _MacSpeakerMute:
    def __init__(self, helper, *, mutes=None, outputs=None):
        self.helper = helper
        self.device = ''
        self._mutes = mutes or SpeakerMutes()
        self._outputs = outputs or (lambda: [])

    def _run(self, *args):
        result = subprocess.run([self.helper, *args], capture_output=True, text=True, timeout=1.0)
        if result.returncode != 0:
            raise OSError('Mac speaker mute helper failed')
        return result.stdout.strip()

    def undo(self, device, _level):
        if not any(row['id'] == device for row in self._outputs()):
            return False
        try:
            self._run('restore-speaker-mute', device)
        except (OSError, subprocess.SubprocessError):
            return False
        return True

    def acquire(self):
        if self.device or not self.helper:
            return bool(self.device)
        still_muted = set()

        def undo(device, level):
            undone = self.undo(device, level)
            if not undone:
                still_muted.add(device)
            return undone

        self._mutes.undo(undo, now=True)
        expected = next((row['id'] for row in self._outputs() if row.get('default')), '')
        if expected in still_muted:
            return False
        if expected:
            self._mutes.hold(expected, 0.)
        try:
            device = self._run('mute-built-in-speakers')
        except (OSError, subprocess.SubprocessError) as error:
            if expected:
                self._mutes.release(expected, not isinstance(error, subprocess.TimeoutExpired))
            return False
        if expected and device != expected:
            self._mutes.release(expected, True)
        if device and device != expected:
            self._mutes.hold(device, 0.)
        self.device = device
        return bool(device)

    def restore(self):
        if self.device:
            device, self.device = self.device, ''
            self._mutes.release(device, self.undo(device, 0.))


def _read_app_build():
    resource_path = os.environ.get('RESOURCEPATH')
    if not resource_path:
        return 'dev'
    plist_path = Path(resource_path).parent / 'Info.plist'
    try:
        with plist_path.open('rb') as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return 'dev'
    if not isinstance(info, dict):
        return 'dev'
    raw = info.get('CFBundleVersion')
    build = '' if raw is None else ''.join(str(raw).split())
    return build or 'dev'


class MacAudioAdapter:
    supports_activity_refresh = True

    def __init__(self, helper=None, *, supported=None, mac_version=None, app_build=None, mutes=None):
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
        self.app_build = (
            _read_app_build() if app_build is None
            else (''.join(str(app_build).split()) or 'dev')
        )
        self._mutes = mutes or SpeakerMutes()
        self.sources = ()
        self._all_captures = set()
        self._tap_only_captures = set()
        self._players = set()
        self._mic_captures = set()
        self._mic_players = set()
        self._output_monitor = None
        self._monitor_retry_at = 0.0
        self._outputs_changed = None
        self._source_lock = threading.Lock()
        self._source_worker = None
        self._source_retry_at = 0.0
        self._source_cache = float('-inf'), []
        self._lock = threading.RLock()
        self._closed = False
        self.last_error = ''
        self.permission = 'not_determined' if self.supported else 'unavailable'
        self.mic_permission = 'not_determined' if self.supported else 'unavailable'
        self._permission_checks = {}
        self._permission_rechecks = frozenset()
        self._permission_check_failed = set()
        self._permission_generation = {}
        self._logged_system_audio_state = None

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

    def installed(self):
        return self.supported

    @property
    def sound_limit(self):
        too_old = (0, 0) < self.mac_version < (14, 2)
        return 'macos_14_2_required' if too_old and not self.supported else ''

    def _worker(self, arguments, **options):
        if not self.supported:
            raise OSError('Native Mac audio helper is unavailable')
        return NativeAudioWorker([self.helper, *arguments], **options)

    def _invalidate_permission_cache(self, command):
        self._permission_generation[command] = self._permission_generation.get(command, 0) + 1
        self._permission_checks.pop(command, None)

    def invalidate_permission_cache(self, key=None):
        """Drop cached preflight results so the next check queries macOS afresh."""
        commands = {
            'system_audio': ('system-audio-preflight',),
            'microphone': ('mic-preflight',),
            None: PREFLIGHTS,
        }.get(key, ())
        with self._lock:
            for command in commands:
                self._invalidate_permission_cache(command)

    def recheck_permissions(self):
        self._permission_rechecks = frozenset(PREFLIGHTS)

    def _preflight(self, command, *, background=False):
        now = time.monotonic()
        with self._lock:
            checked, state, hold = self._permission_checks.get(
                command, (float('-inf'), None, PERMISSION_REUSE_SECONDS))
            if not self.supported or self._closed:
                return 'unavailable'
            relaxed = background and command not in self._permission_rechecks
            if now - checked < (hold if relaxed else PERMISSION_REUSE_SECONDS):
                return state
            self._permission_rechecks -= {command}
            previous = state
            generation = self._permission_generation.get(command, 0)
        try:
            result = subprocess.run([self.helper, command], capture_output=True, timeout=1,
                                    check=True, close_fds=False)
            state = result.stdout.decode('ascii').strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            state = 'unavailable'
            failed = True
        else:
            failed = False
        if state not in ('ready', 'denied', 'not_determined', 'unavailable', 'mic_entitlement'):
            state = 'unavailable'
        should_log = False
        with self._lock:
            if not self._closed and self._permission_generation.get(command, 0) == generation:
                if failed and previous == 'ready' and command not in self._permission_check_failed:
                    self._permission_check_failed.add(command)
                    self._permission_checks[command] = now, previous, PERMISSION_REUSE_SECONDS
                    return previous
                if not failed:
                    self._permission_check_failed.discard(command)
                hold = (min(hold * 2, PERMISSION_BACKGROUND_REUSE_SECONDS) if state == previous
                        else PERMISSION_REUSE_SECONDS)
                self._permission_checks[command] = now, state, hold
                if command == 'system-audio-preflight' and self._logged_system_audio_state != state:
                    self._logged_system_audio_state = state
                    should_log = True
        if should_log:
            LOGGER.info(
                'Mac system-audio-preflight: state=%s app=Beamer build=%s pid=%d',
                state, self.app_build, os.getpid(),
            )
        return state

    def system_audio_permission(self, *, background=False):
        return self._preflight('system-audio-preflight', background=background)

    def _require_system_audio(self):
        permission = 'denied' if self._closed else self.system_audio_permission()
        if permission in ('denied', 'not_determined'):
            raise PermissionError('System audio permission is not granted')
        if permission != 'ready':
            raise OSError('System audio permission could not be checked')

    def mic_permission_status(self, *, background=False):
        return self._preflight('mic-preflight', background=background)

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
                self._invalidate_permission_cache(probe)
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
            outputs = self._output_monitor.snapshot()
            self._mutes.devices_changed((row['id'] for row in outputs),
                                        _MacSpeakerMute(self.helper, outputs=lambda: outputs).undo)
            return outputs

    def set_outputs_changed(self, callback):
        self._outputs_changed = callback
        if self._output_monitor is not None:
            self._output_monitor.on_change = callback

    def poll_sources(self):
        return self._source_rows(wait=True)

    def mixer_sources(self):
        return self._source_rows(wait=False)

    enumerate_sources = poll_sources

    def _source_rows(self, *, wait):
        if not self._source_lock.acquire(blocking=wait):
            with self._lock:
                cached_at, rows = self._source_cache
            if time.monotonic() - cached_at < SOURCE_REUSE_SECONDS:
                return [dict(row) for row in rows]
            raise OSError('Source discovery is busy')
        try:
            if self._closed or not self.supported:
                return []
            if time.monotonic() < self._source_retry_at:
                raise OSError('Source helper is recovering')
            try:
                if self._source_worker is None:
                    self._source_worker = self._worker(['sources-watch'], startup_timeout=2)
                rows = self._parse_sources(self._source_worker.source_list())
            except (OSError, ValueError, subprocess.SubprocessError):
                self._source_retry_at = time.monotonic() + OUTPUT_MONITOR_RETRY_SECONDS
                self._close_source_worker()
                raise
            with self._lock:
                self._source_cache = time.monotonic(), rows
            return [dict(row) for row in rows]
        finally:
            self._source_lock.release()

    def _close_source_worker(self):
        if self._source_worker is not None:
            self._source_worker.close()
            self._source_worker = None

    @staticmethod
    def _parse_sources(data):
        if len(data) > 65_536:
            raise ValueError('Oversized native source list')
        values = json.loads(data)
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
            permission = self._preflight('mic-preflight', background=True)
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
                    supports_other_apps_exclusion=feature_flags.audio_mixer_enabled() and available,
                    supports_local_level=feature_flags.audio_local_level_enabled() and available)

    def snapshot_standalone(self):
        """Resolve both sound endpoints without preflighting microphone access."""
        return self.snapshot_automatic('standalone')

    def snapshot_automatic(self, role):
        state = self.snapshot(probe_mic=role == 'controller')
        physical = lambda row: not row.get('virtual') and not is_virtual_mic_device(row['name'])
        outputs = state['outputs']
        if role in ('controller', 'standalone'):
            state.update(default_output=default_endpoint(outputs, allowed=physical),
                         default_mic=default_endpoint(state['mic_inputs'], allowed=physical))
        if role != 'controller':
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
                         automatic_permission=(self.system_audio_permission(background=True)
                                               if clock or state['tap_only_clock_available'] else 'unavailable'))
        return state

    def capture_automatic(self, endpoint, *, mute_local_speaker=False, tap_only_clock=False):
        if tap_only_clock and not feature_flags.AUDIO_SWITCH_ENABLED:
            raise OSError('Standalone audio capture is disabled')
        with self._lock:
            self._require_system_audio()
            if tap_only_clock:
                if not self._tap_only_clock_supported():
                    raise OSError('Tap-only capture requires macOS 14.4')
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
        return _MacSpeakerMute(self.helper, mutes=self._mutes, outputs=self.enumerate_outputs)

    def capture_approved_app(self, pids, endpoint, *, tap_only_clock=False):
        with self._lock:
            self._require_system_audio()
            if tap_only_clock and (not feature_flags.AUDIO_SWITCH_ENABLED or not self._tap_only_clock_supported()):
                raise OSError('Tap-only capture is unavailable')
            clock = ['--clock-mode', 'tap-only'] if tap_only_clock else ['--capture-clock', endpoint]
            return self._worker(['tap-live', ','.join(map(str, pids)), *clock])

    def capture_program(self, pids, *, mute_local=True, endpoint=None, tap_only_clock=None, local_level=None):
        """Capture one programme's PID set via Core Audio process tap without BlackHole."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        with self._lock:
            self._require_system_audio()
            if not pids or len(pids) > 32 or any(type(pid) is not int or pid <= 0 for pid in pids):
                raise ValueError('Choose between one and 32 source process IDs')
            use_tap_only = self._tap_only_clock_supported() if tap_only_clock is None else bool(tap_only_clock)
            args = ['tap-live', ','.join(map(str, sorted(set(pids))))]
            if use_tap_only:
                args.extend(['--clock-mode', 'tap-only'])
            elif endpoint:
                args.extend(['--capture-clock', endpoint])
            args.extend(['--mute-behavior', 'muted' if mute_local else 'unmuted'])
            if mute_local and local_level is not None:
                # The tap silences the app itself. The helper plays the quieter copy.
                args.extend(['--local-level', str(local_level)])
            return self._worker(args)

    def capture_other_apps(self, excluded_pids=(), *, mute_local=True, endpoint=None, tap_only_clock=None):
        """Capture all apps except Beamer and explicitly overridden programme PIDs."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        with self._lock:
            self._require_system_audio()
            use_tap_only = self._tap_only_clock_supported() if tap_only_clock is None else bool(tap_only_clock)
            if not use_tap_only and self._has_live_workers(self._players):
                raise OSError('Stop Beamer playback before capturing all apps')
            args = ['tap-all-live', str(os.getpid())]
            if use_tap_only:
                args.extend(['--clock-mode', 'tap-only'])
            elif endpoint:
                args.extend(['--capture-clock', endpoint])
            args.extend(['--mute-behavior', 'muted' if mute_local else 'unmuted'])
            excluded_pids = tuple(excluded_pids)
            if len(excluded_pids) > 64 or any(type(pid) is not int or not 0 < pid <= 2**31 - 1
                                               for pid in excluded_pids):
                raise ValueError('Cannot safely exclude all selected programmes')
            clean_excluded = sorted(set(excluded_pids))
            if clean_excluded:
                args.extend(['--exclude-pids', ','.join(map(str, clean_excluded))])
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
            self._invalidate_permission_cache('mic-preflight')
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
                if is_unsupported_tap_format_error(error):
                    return 'unavailable' if self.permission == 'ready' else self.permission
                self.permission = 'denied'
            else:
                self.last_error = ''
                self.permission = 'ready'
            finally:
                self._invalidate_permission_cache('system-audio-preflight')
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
                if not is_unsupported_tap_format_error(error):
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
        worker = self._source_worker
        if not self._source_lock.acquire(blocking=False):
            process = getattr(worker, 'process', None)
            if process is not None:
                try:
                    signal_owned_child(process, worker.process_identity, process.kill)
                except OSError:
                    pass
            self._source_lock.acquire()
        try:
            self._close_source_worker()
            self._source_cache = float('-inf'), []
        finally:
            self._source_lock.release()
