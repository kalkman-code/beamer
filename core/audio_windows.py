"""Selected-process capture and pinned-output WASAPI playback; no device fallback."""

from array import array
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import weakref

from core import feature_flags
from core.audio_devices import OutputMonitor, OUTPUT_MONITOR_RETRY_SECONDS, default_endpoint, without_frames
from core.audio_apps import ALL_APPS
from core.audio_mutes import SpeakerMutes

FRAME_BYTES = 1920
NO_WINDOW = 0x08000000
MAX_SOURCES = 4
MUTE_SECONDS = 1.5
# Process loopback leaves short holes in its capture clock where a render stream stops or
# starts. Fill holes up to this length with silence so each 10 ms frame still stands for
# 10 ms; anything longer is a clock reset and restarts the timeline.
MAX_CAPTURE_HOLE_NS = 100_000_000
VIRTUAL_MIC_TOKENS = (
    'vb-audio',
    'vb-cable',
    'cable input',
    'cable output',
    'voicemeeter',
    'virtual audio',
    'virtual cable',
    'virtual mic',
    'blackhole',
    'beamer virtual',
)
SYSTEM_IMAGES = frozenset(('system', 'secure system', 'registry', 'smss.exe', 'csrss.exe',
    'wininit.exe', 'services.exe', 'lsass.exe', 'svchost.exe', 'winlogon.exe', 'fontdrvhost.exe',
    'dwm.exe', 'audiodg.exe', 'sihost.exe', 'taskhostw.exe', 'runtimebroker.exe',
    'searchhost.exe', 'startmenuexperiencehost.exe', 'shellexperiencehost.exe', 'dllhost.exe',
    'applicationframehost.exe', 'textinputhost.exe', 'ctfmon.exe', 'lockapp.exe'))


def is_virtual_mic_device(name):
    if not isinstance(name, str):
        return False
    lowered = name.casefold()
    return any(token in lowered for token in VIRTUAL_MIC_TOKENS)


def _physical_endpoint(row):
    names = (row['name'], row.get('interface_name', ''))
    return not row.get('virtual') and all(
        not is_virtual_mic_device(name) and not any(
            word in name.casefold() for word in ('loopback', 'stereo mix', 'what u hear'))
        for name in names)


def _windows_default_output(outputs):
    """Return the Windows default physical render endpoint, or a deterministic
    physical fallback when Windows has promoted a virtual device (such as
    VB-Cable) to default while physical outputs are still connected."""
    chosen = default_endpoint(outputs, allowed=_physical_endpoint)
    if chosen:
        return chosen
    defaults = [row for row in outputs if row.get('available') is True and row.get('default') is True]
    if len(defaults) == 1 and not _physical_endpoint(defaults[0]):
        physical = [row for row in outputs if row.get('available') is True and _physical_endpoint(row)]
        if physical:
            return sorted(physical, key=lambda row: (row.get('name', '').casefold(), row['id']))[0]['id']
    return ''


def _cable_pair(outputs, inputs):
    def group(rows):
        devices = {}
        for row in rows:
            interface = row.get('interface_name', '').strip().casefold()
            if row.get('available') is True and re.fullmatch(r'vb-audio (?:virtual )?cable(?: [a-d])?', interface):
                key = interface, row.get('container_id', '').casefold()
                devices.setdefault(key, []).append(row)
        return devices

    renders, recordings = group(outputs), group(inputs)
    candidates = [key for key in renders if key in recordings]
    if len(candidates) == 1:
        key = candidates[0]
        if len(recordings[key]) == 1:
            recording = recordings[key][0]
            render = _cable_render(renders[key], recording)
            if render is not None and render['id'] != recording['id']:
                return render, recording
    return None


def _endpoint_channels(row):
    """The channel layout an endpoint advertises. The device helper publishes no format, so this
    reads the "<n>ch" marker VB-Cable puts on its multichannel endpoints (unmarked means stereo)."""
    marker = re.search(r'(?<![0-9a-z])(\d{1,2})\s*ch(?![0-9a-z])', row.get('name', '').casefold())
    return int(marker.group(1)) if marker else 2


def _cable_render(renders, recording):
    """One cable container can expose several render endpoints (VB-Cable ships "CABLE Input" and
    "CABLE In 16ch" feeding one "CABLE Output"). Keep the one whose layout matches the capture
    endpoint; anything still tied is ambiguous."""
    if len(renders) == 1:
        return renders[0]
    wanted = _endpoint_channels(recording)
    matching = [row for row in renders if _endpoint_channels(row) == wanted]
    return matching[0] if len(matching) == 1 else None


class _SpeakerMuteHold:

    def __init__(self, command, mutes, popen):
        self.muted = self.undone = False
        self._mark = mutes.new_mark()
        environment = {key: value for key, value in os.environ.items() if key != 'BEAMER_MUTE_MARK'}
        if self._mark is not None:
            environment['BEAMER_MUTE_MARK'] = mutes.mark_file(self._mark)
        self.claimed, self.ended = threading.Event(), threading.Event()
        self._mutes = mutes
        try:
            self._process = popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=NO_WINDOW, close_fds=True, env=environment)
        except OSError:
            mutes.drop_mark(self._mark)
            raise
        threading.Thread(target=self._watch, name='beamer-speaker-mute', daemon=True).start()

    def _read(self):
        value = json.loads(self._process.stdout.readline(4096) or b'{}')
        return value if isinstance(value, dict) else {}

    def _watch(self):
        device = None
        try:
            claim = self._read()
            if claim.get('muted') is True:
                identity, level = claim['id'], float(claim['level'])
                self._mutes.hold(identity, level, self._mark)
                device = identity
                self.muted = True
                self.claimed.set()
                self.undone = self._read().get('undone') is True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        finally:
            if device is not None:
                self._mutes.release(device, self.undone)
            else:
                self._mutes.drop_mark(self._mark)
            self.claimed.set()
            self.ended.set()
            self._process.stdout.close()
            self._process.wait()

    def let_go(self):
        try:
            self._process.stdin.close()
        except OSError:
            pass


class _WindowsLocalSpeakerMute:

    def __init__(self, helper, *, mutes=None, popen=None, runner=None):
        self._helper = helper
        self._mutes = mutes or SpeakerMutes()
        self._popen = popen or subprocess.Popen
        self._runner = runner or subprocess.run
        self._hold = None
        self._lock = threading.Lock()

    def undo(self, device, level):
        try:
            result = self._runner([self._helper, 'mute-undo', device, f'{level:.6f}'], capture_output=True, text=True,
                                  timeout=MUTE_SECONDS, check=False, creationflags=NO_WINDOW)
            return result.returncode == 0 and json.loads(result.stdout or '{}').get('undone') is True
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            return False

    def acquire(self):
        with self._lock:
            if self._hold is not None:
                return True
            self._mutes.undo(self.undo, now=True)
            try:
                hold = _SpeakerMuteHold([self._helper, 'mute-hold'], self._mutes, self._popen)
            except OSError:
                return False
            hold.claimed.wait(MUTE_SECONDS)
            if not hold.muted:
                hold.let_go()
                return False
            self._hold = hold
            return True

    def restore(self):
        with self._lock:
            hold, self._hold = self._hold, None
        if hold is None:
            return False
        hold.let_go()
        return hold.ended.wait(MUTE_SECONDS) and hold.undone


class WindowsAudioTask:
    """An MMCSS registration owned and released by the calling audio thread."""

    def __init__(self):
        self.handle = None
        self.active = False
        if sys.platform != 'win32':
            return
        self.api = ctypes.WinDLL('avrt', use_last_error=True)
        self.api.AvSetMmThreadCharacteristicsW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD)]
        self.api.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
        self.api.AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
        self.api.AvRevertMmThreadCharacteristics.restype = wintypes.BOOL
        index = wintypes.DWORD(0)
        self.handle = self.api.AvSetMmThreadCharacteristicsW('Pro Audio', ctypes.byref(index))
        if not self.handle:
            raise OSError('Windows audio scheduling request failed')
        self.active = True

    def close(self):
        if self.handle:
            handle, self.handle = self.handle, None
            self.active = False
            if not self.api.AvRevertMmThreadCharacteristics(handle):
                raise OSError('Windows audio scheduling release failed')


def _window_pids():
    user = ctypes.WinDLL('user32', use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    get_style = user.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.GetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    dwm = ctypes.WinDLL('dwmapi')
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    result = set()
    def inspect(hwnd, _):
        if user.IsWindowVisible(hwnd) and user.GetWindowTextLengthW(hwnd):
            window_class = ctypes.create_unicode_buffer(256)
            user.GetClassNameW(hwnd, window_class, len(window_class))
            if window_class.value in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
                return True
            if get_style(hwnd, -20) & 0x80:
                return True
            cloaked = wintypes.DWORD()
            if dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return True
            pid = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if window_class.value == 'ApplicationFrameWindow':
                def child(child_hwnd, _data):
                    child_pid = wintypes.DWORD()
                    user.GetWindowThreadProcessId(child_hwnd, ctypes.byref(child_pid))
                    if child_pid.value != pid.value and user.IsWindowVisible(child_hwnd):
                        result.add(child_pid.value)
                    return True
                user.EnumChildWindows(hwnd, callback_type(child), 0)
            else:
                result.add(pid.value)
        return True
    user.EnumWindows(callback_type(inspect), 0)
    return result


def _audio_pids(*, active_only=False):
    from comtypes import CoInitialize, CoUninitialize, COMError
    from pycaw.api.audiopolicy import IAudioSessionControl2
    from pycaw.pycaw import AudioUtilities
    CoInitialize()
    try:
        pids = set()
        for device in AudioUtilities.GetAllDevices(data_flow=0, device_state=1):
            try:
                sessions = device.AudioSessionManager.GetSessionEnumerator()
                for index in range(sessions.GetCount()):
                    session = sessions.GetSession(index).QueryInterface(IAudioSessionControl2)
                    pid = session.GetProcessId()
                    # Keep paused sessions in the picker, but never wait for
                    # frames from them alongside a playing sibling.
                    state = session.GetState()
                    if pid and (state == 1 if active_only else state != 2):
                        pids.add(pid)
            except COMError as error:
                # A partial mixer snapshot could omit an excluded descendant.
                if active_only:
                    raise OSError('Incomplete render session list') from error
                continue
        return pids
    except COMError as error:
        if active_only:
            raise OSError('Cannot enumerate render sessions') from error
        return set()
    finally:
        CoUninitialize()


def _process_parents():
    """One process snapshot to detect overlapping WASAPI inclusion trees."""
    class Entry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                    ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                    ('image', wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    for function in (kernel.Process32FirstW, kernel.Process32NextW):
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        function.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        raise OSError('Cannot verify process tree')
    try:
        entry = Entry(size=ctypes.sizeof(Entry))
        parents = {}
        if not kernel.Process32FirstW(snapshot, ctypes.byref(entry)):
            raise OSError('Cannot read process tree')
        while True:
            parents[entry.pid] = entry.parent
            if not kernel.Process32NextW(snapshot, ctypes.byref(entry)):
                if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise OSError('Incomplete process tree')
                return parents
    finally:
        kernel.CloseHandle(snapshot)


def _process_app(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        path, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return None
        executable = path.value
    finally:
        kernel.CloseHandle(handle)
    from win32api import GetFileVersionInfo
    from pywintypes import error as WindowsAPIError
    name = Path(executable).stem
    try:
        for language, codepage in GetFileVersionInfo(executable, r'\VarFileInfo\Translation'):
            description = GetFileVersionInfo(executable,
                f'\\StringFileInfo\\{language:04x}{codepage:04x}\\FileDescription').strip()
            if description:
                name = description
                break
    except (OSError, WindowsAPIError):
        pass
    return executable, name


class PCMResampler:
    """The AUDWIN-proven interpolation, kept in core so production never imports probes."""

    def __init__(self, rate):
        if type(rate) is not int or rate not in (8000, 16000, 22050, 32000, 44100, 48000, 96000):
            raise ValueError('Unsupported input sample rate')
        self.rate, self.samples, self.position = rate, array('h'), 0

    def feed(self, pcm):
        if len(pcm) % 4:
            raise ValueError('Partial stereo PCM frame')
        if self.rate == 48000:
            # Lookahead would hold an entire 10 ms packet for one more sample.
            return pcm
        incoming = array('h', pcm)
        if sys.byteorder != 'little':
            incoming.byteswap()
        self.samples.extend(incoming)
        result = array('h')
        frames = len(self.samples) // 2
        while self.position // 48000 + 1 < frames:
            index, fraction = divmod(self.position, 48000)
            for channel in range(2):
                a, b = self.samples[index * 2 + channel], self.samples[(index + 1) * 2 + channel]
                result.append(round(a + (b - a) * fraction / 48000))
            self.position += self.rate
        consumed = min(self.position // 48000, frames)
        del self.samples[:consumed * 2]
        self.position -= consumed * 48000
        if sys.byteorder != 'little':
            result.byteswap()
        return result.tobytes()

    def finish(self):
        """Finish this capture interval without interpolating into the next one."""
        # Hold the last stereo pair for the interpolator's one-sample lookahead.
        # This also covers the final fractional position at 44.1 kHz.
        tail = self.feed(struct.pack('<hh', *self.samples[-2:])) if self.samples else b''
        del self.samples[:]
        self.position = 0
        return tail


def _exact(stream, size):
    data = bytearray()
    while len(data) < size:
        block = stream.read(size - len(data))
        if not block:
            raise EOFError('Windows capture session ended; choose the source again to resume')
        data.extend(block)
    return bytes(data)


def _read_record(stream, rate, expected):
    stamp, count, flags = struct.unpack('<QII', _exact(stream, 16))
    if not 0 < count <= rate or not stamp or flags & ~7:
        raise ValueError('Invalid native capture record')
    if flags & 4:
        raise ValueError('WASAPI timestamp error')
    # Process loopback flags a discontinuity (and jumps its clock) when a quiet source starts
    # playing; the reader resyncs its timeline instead of failing the stream (windows-23-30-69).
    jump = expected is not None and (bool(flags & 1) or abs(stamp - expected) > 1_000_000)
    return stamp, count, _exact(stream, count * 4), jump


class _ProcessGuard:
    def __init__(self, pid):
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.OpenProcess(0x00100000, False, pid)
        if not self.handle:
            raise OSError('Selected source process cannot be monitored')

    def alive(self):
        return bool(self.handle) and self.kernel.WaitForSingleObject(self.handle, 0) == 258

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=.25)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=.25)


class _LocalPlayback:
    """A separate helper owns restoration even if the capture pipe stalls."""

    def __init__(self, helper, capture_pid, source_pid, *, level=0):
        command = [helper, 'local-playback', str(capture_pid), str(source_pid)]
        if level:
            command.append(str(level))
        self.level = level
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=NO_WINDOW, bufsize=0, close_fds=True)
        self._stderr = bytearray()
        self._stderr_reader = threading.Thread(
            target=self._drain_stderr, name='beamer-audio-win-mute-errors', daemon=True)
        self._stderr_reader.start()

    def _drain_stderr(self):
        try:
            pipe = getattr(self.process, 'stderr', None)
            if pipe is None:
                return
            while True:
                block = pipe.read(1024)
                if not block or not isinstance(block, (bytes, bytearray)):
                    return
                self._stderr.extend(block)
                del self._stderr[:-4096]
        except (OSError, ValueError):
            pass

    def set_level(self, level):
        if level != self.level:
            # One byte per change. The helper polls, so an unread level never fills the pipe in practice,
            # and read_frame already stops the capture if the helper has gone.
            try:
                self.process.stdin.write(bytes([level]))
                self.level = level
            except (OSError, ValueError):
                pass

    def error_detail(self):
        return bytes(self._stderr).decode('utf-8', 'replace').strip()[:512]

    def close(self):
        # EOF asks the native owner to restore before leaving. Never terminate it.
        if self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=1.)
        except subprocess.TimeoutExpired:
            pass
        if (self._stderr_reader is not None and threading.current_thread() is not self._stderr_reader
                and self.process.poll() is not None):
            self._stderr_reader.join(timeout=.25)
        pipe = getattr(self.process, 'stderr', None)
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass
        if self._stderr_reader is not None and threading.current_thread() is not self._stderr_reader:
            self._stderr_reader.join(timeout=.25)


class WindowsCaptureWorker:
    def _initialise_state(self):
        self.closed = threading.Event()
        self.records = queue.Queue(maxsize=32)
        self._error = None
        self._fatal = False
        self._stderr = bytearray()
        self._close_lock = threading.Lock()
        self._owns_guard = True
        self._on_close = None
        self._mic_start = None
        self._mic_ready = False
        self._mic_denied = False
        self._local_playback = None

    def __init__(self, helper, pid, *, rate=48000, guard=None, owns_guard=True,
                 exclude_tree=False, mic=False, mic_endpoint=None, mic_selected=False, on_close=None):
        if type(rate) is not int or rate not in (44100, 48000):
            raise ValueError('Native Windows capture supports 44.1 or 48 kHz')
        self._initialise_state()
        if mic_endpoint is not None:
            self._mic_start = threading.Event()
        self._on_close = on_close
        self._owns_guard = owns_guard or guard is None
        self.guard = guard or _ProcessGuard(pid)
        try:
            if not self.guard.alive():
                raise OSError('Selected source process exited')
            if mic:
                command = [helper, 'capture-mic-live', str(rate), str(os.getpid())]
                if mic_endpoint is not None:
                    command.append(mic_endpoint)
                    if mic_selected:
                        command.append('--selected')
            else:
                if exclude_tree and pid != os.getpid():
                    raise ValueError('All apps must exclude Beamer itself')
                mode = 'capture-all-live' if exclude_tree else 'capture-live'
                command = [helper, mode, str(pid), str(rate), str(os.getpid())]
            self.process = subprocess.Popen(command,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=NO_WINDOW, bufsize=0, close_fds=True)
        except BaseException:
            if self._owns_guard:
                self.guard.close()
            raise
        self.stderr_reader = threading.Thread(target=self._drain_stderr, name='beamer-audio-win-errors', daemon=True)
        self.reader = threading.Thread(target=lambda: self._read(rate), name='beamer-audio-win-capture', daemon=True)
        self.stderr_reader.start()
        self.reader.start()

    def mute_programme(self, helper, pid, *, level=0):
        self._local_playback = _LocalPlayback(helper, self.process.pid, pid, level=level)

    def set_local_level(self, level):
        if self._local_playback is not None and not self.closed.is_set():
            self._local_playback.set_level(level)

    def local_playback_problem(self):
        return ''  # A helper that cannot hold the level stops the capture in read_frame.

    def _drain_stderr(self):
        try:
            while not self.closed.is_set():
                block = self.process.stderr.readline(1024) if self._mic_start else self.process.stderr.read(1024)
                if not block:
                    return
                self._stderr.extend(block)
                del self._stderr[:-4096]
                if self._mic_start and not self._mic_start.is_set():
                    try:
                        report = json.loads(block)
                    except (UnicodeError, ValueError):
                        continue
                    if isinstance(report, dict):
                        if report.get('activation') == 'mic-capture':
                            self._mic_ready = True
                            self._mic_start.set()
                        elif (report.get('stage') in ('mic capture endpoint', 'mic capture Activate',
                                                      'mic capture Initialize', 'mic capture Start')
                              and str(report.get('hresult', '')).upper() == '0X80070005'):
                            self._mic_denied = True
                            self._mic_start.set()
        except (OSError, ValueError):
            pass
        finally:
            if self._mic_start:
                self._mic_start.set()

    def wait_mic_ready(self):
        if self._mic_start.wait(2) and self._mic_ready and self.process.poll() is None:
            return
        self.close()
        if self._mic_denied:
            raise PermissionError('Windows denied desktop microphone access')
        raise OSError('Windows microphone worker did not start')

    def _read(self, rate):
        expected, origin, produced = None, None, 0
        resampler, pending = PCMResampler(rate), bytearray()

        def emit(data):
            nonlocal produced
            pending.extend(data)
            while len(pending) >= FRAME_BYTES:
                block = bytes(pending[:FRAME_BYTES])
                del pending[:FRAME_BYTES]
                try:
                    self.records.put_nowait((origin + produced * 1_000_000_000 // 48000, block))
                except queue.Full:
                    raise OSError('Windows capture queue exceeded 32 frames') from None
                produced += 480

        try:
            while not self.closed.is_set():
                stamp, count, pcm, jump = _read_record(self.process.stdout, rate, expected)
                if not self.guard.alive():
                    raise OSError('Selected source process exited')
                hole = stamp - expected if jump else 0
                expected = stamp + count * 1_000_000_000 // rate
                if origin is None:
                    origin = stamp
                elif jump and -1_000_000 <= hole <= MAX_CAPTURE_HOLE_NS:
                    # The sender numbers frames by captured audio and the receiver plays
                    # them on a fixed clock. A hole left unfilled would cost the receiver
                    # its jitter margin for good, one edge at a time, until every sound
                    # starting or stopping forced a held slot (live run 8, 15-12-2026).
                    # Keep the timeline and any partial frame; fill the hole with silence.
                    emit(resampler.feed(bytes((max(hole, 0) * rate + 500_000_000) // 1_000_000_000 * 4)))
                elif jump:
                    # The last sample can complete a 10 ms frame. Keep its old
                    # timestamp, then discard any partial frame before resuming.
                    emit(resampler.finish())
                    pending.clear()
                    origin = max(stamp, origin + produced * 1_000_000_000 // 48000)
                    produced = 0
                emit(resampler.feed(pcm))
        except (EOFError, OSError, ValueError) as error:
            self._error = without_frames(error)
            self._fatal = not isinstance(error, EOFError)
            if self._fatal:
                try:
                    _stop_process(self.process)
                except (OSError, subprocess.SubprocessError):
                    pass

    def read_frame(self, timeout):
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 5:
            raise ValueError('Capture requires a bounded timeout')
        end = time.monotonic() + timeout
        while True:
            if self.closed.is_set():
                raise EOFError('Windows capture is stopped')
            if self._local_playback is not None and self._local_playback.process.poll() is not None:
                local_playback = self._local_playback
                self.close()
                details = local_playback.error_detail() if hasattr(local_playback, 'error_detail') else ''
                raise EOFError('Programme mute helper stopped' + (': ' + details if details else ''))
            if self._fatal or (self._error is not None and self.records.empty()):
                error = self._error
                if self.stderr_reader is not None:
                    self.stderr_reader.join(HELPER_REASON_SECONDS)
                details = bytes(self._stderr).decode('utf-8', 'replace').strip()[:512]
                self.close()
                raise EOFError(str(error) + (': ' + details if details else ''))
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Windows capture frame timed out')
            try:
                return self.records.get(timeout=min(remaining, .025))
            except queue.Empty:
                continue

    def close(self):
        with self._close_lock:
            if self.closed.is_set():
                return
            self.closed.set()
            try:
                _stop_process(self.process)
            finally:
                if self._local_playback is not None:
                    self._local_playback.close()
                if self._owns_guard:
                    self.guard.close()
                for pipe in (self.process.stdout, self.process.stderr):
                    pipe.close()
                for thread in (self.reader, self.stderr_reader):
                    if thread is not None and thread is not threading.current_thread():
                        thread.join(timeout=.25)
                while not self.records.empty():
                    try:
                        self.records.get_nowait()
                    except queue.Empty:
                        break
                if getattr(self, '_on_close', None) is not None:
                    self._on_close()


class _MixedCapture:
    def __init__(self, workers, *, on_close=None):
        self.workers = workers
        self._on_close = on_close
        self._closed = False

    def set_local_level(self, level):
        for worker in self.workers:
            worker.set_local_level(level)

    def local_playback_problem(self):
        return next(filter(None, (worker.local_playback_problem() for worker in self.workers)), '')

    def read_frame(self, timeout):
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 5:
            raise ValueError('Capture requires a bounded timeout')
        end = time.monotonic() + timeout
        def read(index):
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Windows source mixing timed out')
            return self.workers[index].read_frame(remaining)
        try:
            blocks = [read(index) for index in range(len(self.workers))]
            # Sources start independently; discard older whole frames before mixing their timelines.
            for _ in range(32):
                newest = max(stamp for stamp, _ in blocks)
                lagging = [index for index, (stamp, _) in enumerate(blocks) if newest - stamp >= 10_000_000]
                if not lagging:
                    break
                for index in lagging:
                    blocks[index] = read(index)
            if max(stamp for stamp, _ in blocks) - min(stamp for stamp, _ in blocks) >= 10_000_000:
                raise OSError('Windows source timelines cannot be aligned')
            samples = [array('h', pcm) for _, pcm in blocks]
            if sys.byteorder != 'little':
                for values in samples:
                    values.byteswap()
            result = array('h', (max(-32768, min(32767, sum(values))) for values in zip(*samples)))
            if sys.byteorder != 'little':
                result.byteswap()
            return max(stamp for stamp, _ in blocks), result.tobytes()
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            for worker in self.workers:
                worker.close()
        finally:
            if not getattr(self, '_closed', False):
                self._closed = True
                if getattr(self, '_on_close', None) is not None:
                    self._on_close()


class OutputInvalidatedError(EOFError):
    pass


STATUS_FIELDS = ('endpoint_capacity', 'endpoint_padding', 'native_expired', 'native_underruns',
                 'max_hold_ms', 'max_loop_ms')

PLAYBACK_LIMIT_NS = 60_000_000
HELPER_REASON_SECONDS = 2.0
PLAYBACK_QUEUE_RECORDS = PLAYBACK_LIMIT_NS // 10_000_000


class WindowsPlaybackWorker:
    """Bounded PCM transport; a blocked Windows pipe never stalls the audio mixer."""

    def __init__(self, helper, output_id, *, startup_timeout=5.0):
        self.closed = threading.Event()
        self.ready = threading.Event()
        self.records = queue.Queue(maxsize=PLAYBACK_QUEUE_RECORDS)
        self.expired = self.written = 0
        self.queue_full = self.past_deadline = 0
        self._status = {}
        self._last_drop = {}
        self._error = None
        self._stderr = bytearray()
        self._close_lock = threading.Lock()
        self.process = subprocess.Popen([helper, 'playback', output_id, '--consent'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=NO_WINDOW, bufsize=0, close_fds=True)
        self.reader = threading.Thread(target=self._watch, name='beamer-audio-win-output', daemon=True)
        self.errors = threading.Thread(target=self._drain_stderr, name='beamer-audio-win-output-errors', daemon=True)
        self.writer = threading.Thread(target=self._write, name='beamer-audio-win-playback', daemon=True)
        self.reader.start()
        self.errors.start()
        try:
            if not self.ready.wait(startup_timeout):
                raise TimeoutError('Windows audio output startup timed out')
            self._check_alive()
            self.writer.start()
        except BaseException:
            self.close()
            raise

    def _watch(self):
        try:
            if _exact(self.process.stdout, 6) != b'ready\n':
                raise OSError('Windows audio output refused the selected endpoint')
            self.ready.set()
            while line := self.process.stdout.readline(256):
                self._read_status(line)
            if not self.closed.is_set():
                self._error = OSError('Windows audio output device was lost')
        except (EOFError, OSError, ValueError) as error:
            if not self.closed.is_set():
                self._error = without_frames(error)
        finally:
            self.ready.set()

    def _read_status(self, line):
        name, *values = line.split()
        if name == b'status' and len(values) == len(STATUS_FIELDS) and all(value.isdigit() for value in values):
            self._status = dict(zip(STATUS_FIELDS, map(int, values)))

    def playback_counters(self):
        return dict(detail=dict(self._status, queue_full=self.queue_full, past_deadline=self.past_deadline,
                                expired=self.expired, **self._last_drop))

    def _record_drop(self):
        status = self._status
        self._last_drop = dict(drop_expired=self.expired,
                               drop_endpoint_capacity=status.get('endpoint_capacity', 0),
                               drop_endpoint_padding=status.get('endpoint_padding', 0))

    def _drain_stderr(self):
        try:
            while block := self.process.stderr.read(1024):
                self._stderr.extend(block)
                del self._stderr[:-4096]
        except (OSError, ValueError):
            pass

    def _check_alive(self):
        if self.closed.is_set() or self._error is not None or self.process.poll() is not None:
            if self.errors.ident is not None:
                self.errors.join(.1 if self.process.poll() is None else HELPER_REASON_SECONDS)
            details = bytes(self._stderr).decode('utf-8', 'replace').strip()[:512]
            if '"hresult":"0x88890004"' in details:
                raise OutputInvalidatedError('Windows audio output device was invalidated')
            raise EOFError('Windows audio output device was lost' + (': ' + details if details else ''))

    def _write(self):
        scheduling = None
        try:
            scheduling = WindowsAudioTask()
            self.audio_scheduling = scheduling.active
            while not self.closed.is_set():
                try:
                    deadline, pcm = self.records.get(timeout=.025)
                except queue.Empty:
                    continue
                self._check_alive()
                remaining = deadline - time.monotonic_ns()
                if remaining <= 0:
                    self.expired += 1
                    continue
                # Python 3.12 monotonic uses GetTickCount64; the helper schedules against QPC.
                native_deadline = time.perf_counter_ns() + remaining
                record = struct.pack('<Q', native_deadline) + pcm
                if self.process.stdin.write(record) != len(record):
                    raise OSError('Partial Windows playback record')
                self.written += 1
        except (EOFError, OSError, ValueError) as error:
            self._error = without_frames(error)
            if not self.closed.is_set():
                self.close()
        finally:
            if scheduling is not None:
                try:
                    scheduling.close()
                    self.audio_scheduling_released = True
                except OSError as error:
                    self.audio_scheduling_released = False
                    self._error = without_frames(error)
                    if not self.closed.is_set():
                        self.close()

    def write_frame(self, pcm, deadline):
        self._check_alive()
        if not isinstance(pcm, bytes) or len(pcm) != FRAME_BYTES:
            raise ValueError('Expected one 10 ms stereo signed-16 frame')
        if type(deadline) is not int or not 0 < deadline < 2**64:
            raise ValueError('Expected monotonic nanosecond playback deadline')
        now = time.monotonic_ns()
        if deadline <= now:
            self.past_deadline += 1
            self._record_drop()
            return False
        if deadline - now > PLAYBACK_LIMIT_NS:
            raise ValueError('Playback deadline exceeds native queue limit')
        try:
            self.records.put_nowait((deadline, pcm))
        except queue.Full:
            self.queue_full += 1
            self._record_drop()
            return False
        return True

    def close(self):
        with self._close_lock:
            if self.closed.is_set():
                return
            self.closed.set()
            # Terminate before closing stdin: Windows pipe writes can block in the writer.
            try:
                _stop_process(self.process)
            finally:
                for thread in (self.writer, self.reader, self.errors):
                    if thread.ident is not None and thread is not threading.current_thread():
                        thread.join(timeout=.25)
                for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                    pipe.close()
                while not self.records.empty():
                    try:
                        self.records.get_nowait()
                    except queue.Empty:
                        break


PROCESS_LOOPBACK_MIN_BUILD = 20348
PROCESS_LOOPBACK_EXCLUDE_BUILD = 20438
WINDOWS_11_BUILD = 22000


def windows_build_number():
    """Return the Windows OS build number, or None off Windows."""
    if sys.platform != 'win32':
        return None
    version = getattr(sys, 'getwindowsversion', None)
    if callable(version):
        try:
            return int(version().build)
        except (AttributeError, OSError, TypeError, ValueError):
            return None
    return None


def windows_process_loopback_capability(build=None):
    """Report WASAPI process-loopback availability and include/exclude build distinction."""
    number = windows_build_number() if build is None else build
    if number is None:
        return dict(build=None, supported=False, exclude_verified=False)
    return dict(
        build=int(number),
        supported=int(number) >= PROCESS_LOOPBACK_MIN_BUILD,
        exclude_verified=int(number) >= PROCESS_LOOPBACK_EXCLUDE_BUILD,
    )


def windows_sound_limit(build=None):
    cap = windows_process_loopback_capability(build)
    too_old = cap['build'] is not None and cap['build'] < WINDOWS_11_BUILD and not cap['exclude_verified']
    return 'windows_11_required' if too_old else ''


class WindowsAudioAdapter:
    def __init__(self, helper=None, *, local_mute_factory=None, mutes=None):
        self.helper = str(helper or Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent)) / 'windows_audio.exe')
        self._mutes = mutes or SpeakerMutes()
        self._local_mute_factory = local_mute_factory or (
            lambda: _WindowsLocalSpeakerMute(self.helper, mutes=self._mutes))
        self.sources = ()
        self._names = {}
        self._consented = False
        # A retained process object, rather than its recyclable PID/name, owns the approval.
        self._guards = {}
        self._workers = weakref.WeakSet()
        self._automatic_workers = weakref.WeakSet()
        self._players = weakref.WeakSet()
        self._mic_workers = weakref.WeakSet()
        self._mic_players = weakref.WeakSet()
        self._output_monitor = None
        self._monitor_retry_at = 0.0
        self._outputs_changed = None
        self._lock = threading.RLock()
        self._closed = False

    def _available(self):
        return sys.platform == 'win32' and os.path.isfile(self.helper)

    def installed(self):
        return self._available()

    def _helper_images(self):
        return frozenset(('windows_audio.exe', Path(self.helper).name.casefold()))

    def enumerate_sources(self):
        if sys.platform != 'win32':
            return []
        helper_images = self._helper_images()
        groups = {}
        for row in self._application_processes():
            pid, identity = int(row['id']), row['app_id'].replace('\\', '/').casefold()
            image = identity.rsplit('/', 1)[-1]
            if (pid in (0, 4, os.getpid(), os.getppid()) or image in SYSTEM_IMAGES
                    or image in helper_images or image.startswith('beamer')
                    or not (row.get('audio') or row.get('window'))):
                continue
            key = 'windows:' + identity
            if key not in groups:
                groups[key] = dict(row, app_id=key, available=True)
            else:
                group = groups[key]
                # WASAPI process loopback includes descendants of the window-owning app.
                if row.get('window') and not group.get('window'):
                    group['id'] = row['id']
                group['audio'] = bool(group.get('audio') or row.get('audio'))
                group['window'] = bool(group.get('window') or row.get('window'))
        return sorted(groups.values(), key=lambda row: (not row.get('audio', False),
                                                        row['name'].casefold(), row['app_id']))

    def mixer_sources(self):
        """Use audio-session PIDs, never a browser's whole window tree.

        A WASAPI include request also includes descendants. Omit any root
        containing a second audio session or Beamer, and any descendant of
        Beamer (such as windows_audio.exe capture or playback helpers).
        """
        audio = _audio_pids(active_only=True)
        parents = _process_parents()
        self_pid = os.getpid()
        helper_images = self._helper_images()
        unsafe = {0, 4, self_pid, os.getppid()}
        for pid in audio | {self_pid}:
            child = pid
            visited = set()
            while child in parents and child not in visited:
                visited.add(child)
                parent = parents[child]
                unsafe.add(parent)
                if parent == self_pid:
                    unsafe.add(pid)
                child = parent
        rows = []
        for pid in sorted(audio - unsafe):
            if pid not in parents:
                continue
            process = _process_app(pid)
            if process is None:
                continue
            path, name = process
            path = path.replace('\\', '/').casefold()
            image = path.rsplit('/', 1)[-1]
            if image in SYSTEM_IMAGES or image in helper_images or image.startswith('beamer'):
                continue
            rows.append(dict(id=str(pid), app_id='windows:' + path, name=name[:512],
                             audio=True, available=True))
        return rows

    def _application_processes(self):
        windows = _window_pids()
        try:
            audio = _audio_pids()
        except (ImportError, OSError):
            audio = set()
        result = []
        for pid in sorted(windows | audio):
            app = _process_app(pid)
            if app:
                path, name = app
                result.append(dict(id=str(pid), app_id=path, name=name[:512],
                                   audio=pid in audio, window=pid in windows))
        return result

    def enumerate_outputs(self):
        if self._closed or not self._available():
            return []
        with self._lock:
            now = time.monotonic()
            if (self._output_monitor is not None and self._output_monitor.failed
                    and now >= self._monitor_retry_at):
                self._output_monitor.close()
                self._output_monitor = None
            if self._output_monitor is None:
                self._monitor_retry_at = now + OUTPUT_MONITOR_RETRY_SECONDS
                self._output_monitor = OutputMonitor([self.helper, 'outputs-watch'],
                    on_change=self._outputs_changed, creationflags=NO_WINDOW)
            outputs = self._output_monitor.snapshot()
            self._mutes.devices_changed((row['id'] for row in outputs),
                                        _WindowsLocalSpeakerMute(self.helper).undo)
            return outputs

    def set_outputs_changed(self, callback):
        self._outputs_changed = callback
        if self._output_monitor is not None:
            self._output_monitor.on_change = callback

    def _selected_live(self):
        # The retained handle owns consent. Picker visibility is not process liveness.
        return (not self._closed and bool(self.sources) and set(self._guards) == set(self.sources)
                and all(guard.alive() for guard in self._guards.values()))

    def _release_selection(self):
        self._consented = False
        error = None
        try:
            for worker in list(self._workers):
                try:
                    worker.close()
                except Exception as failure:
                    error = error or failure
        finally:
            self._workers.clear()
            for guard in self._guards.values():
                guard.close()
            self._guards.clear()
        if error is not None:
            raise error

    def set_sources(self, pids):
        if isinstance(pids, (tuple, list)) and tuple(pids) == (ALL_APPS,):
            with self._lock:
                if self._closed:
                    raise OSError('Windows audio adapter is closed')
                if self.sources == (ALL_APPS,) and self._selected_live():
                    return
                self._release_selection()
                self.sources, self._names = (), {}
                guard = _ProcessGuard(os.getpid())
                if not guard.alive():
                    guard.close()
                    raise OSError('Beamer process exited')
                self._guards = {ALL_APPS: guard}
                self.sources = (ALL_APPS,)
            return
        if (not isinstance(pids, (tuple, list)) or not 1 <= len(pids) <= MAX_SOURCES
                or any(type(pid) is not int or not 0 < pid <= 2**32 - 1
                       or pid in (os.getpid(), os.getppid()) for pid in pids)
                or len(set(pids)) != len(pids)):
            raise ValueError('Choose between one and four source process IDs')
        sources = tuple(sorted(pids))
        live = {int(value['id']): value['name'] for value in self.enumerate_sources()}
        if any(pid not in live for pid in sources):
            raise ValueError('Selected source process is unavailable')
        names = {pid: live[pid] for pid in sources}
        with self._lock:
            if self._closed:
                raise OSError('Windows audio adapter is closed')
            if (sources == self.sources and names == self._names
                    and self._selected_live()):
                return
            self._release_selection()
            guards = {}
            try:
                for pid in sources:
                    guards[pid] = _ProcessGuard(pid)
                    if not guards[pid].alive():
                        raise OSError('Selected source process exited')
            except BaseException:
                for guard in guards.values():
                    guard.close()
                self.sources, self._names = (), {}
                raise
            self.sources, self._names, self._guards = sources, names, guards

    def enumerate_mic_outputs(self, outputs=None):
        devices = self.enumerate_outputs() if outputs is None else outputs
        return [dict(item, virtual=True) for item in devices
                if isinstance(item, dict) and item.get('available') is True
                and isinstance(item.get('id'), str) and item['id']
                and is_virtual_mic_device(item.get('name', ''))]

    def enumerate_mic_inputs(self):
        self.enumerate_outputs()
        with self._lock:
            _, inputs = self._output_monitor.device_snapshot() if self._output_monitor else ([], [])
            return inputs

    def request_permission(self):
        with self._lock:
            self._consented = self._available() and self._selected_live()
            return 'ready' if self._consented else 'unavailable'

    def request_mic_permission(self):
        with self._lock:
            return 'ready' if (not self._closed and self._available()) else 'unavailable'

    @property
    def sound_limit(self):
        return windows_sound_limit() if feature_flags.AUDIO_SWITCH_ENABLED else ''

    def snapshot(self):
        with self._lock:
            available = not self._closed and self._available()
            outputs = self.enumerate_outputs() if available else []
            mic_outputs = self.enumerate_mic_outputs(outputs) if available else []
            try:
                ready = available and self._consented and self._selected_live()
            except (OSError, ValueError, subprocess.SubprocessError):
                ready = False
            if not ready:
                self._consented = False
            cap = windows_process_loopback_capability()
            loopback_ok = available and (not feature_flags.AUDIO_SWITCH_ENABLED or cap['supported'])
            mixer_ok = feature_flags.audio_mixer_enabled() and loopback_ok and cap['exclude_verified']
            return dict(capture_available=loopback_ok, playback_available=available and bool(outputs),
                        outputs=outputs, route=self.sources,
                        default_output=_windows_default_output(outputs),
                        permission='ready' if ready else 'not_determined' if loopback_ok else 'unavailable',
                        mic_capture_available=available,
                        mic_playback_available=available and bool(mic_outputs),
                        mic_permission='ready' if available else 'unavailable',
                        mic_outputs=mic_outputs,
                        mic_inputs=[row for row in self.enumerate_mic_inputs() if _physical_endpoint(row)] if available else [],
                        windows_build=cap['build'],
                        sound_limit=self.sound_limit,
                        windows_exclude_verified=cap['exclude_verified'],
                        supports_duplex_all_apps=(feature_flags.AUDIO_SWITCH_ENABLED and loopback_ok
                                                  and cap['exclude_verified']),
                        supports_per_app_routing=mixer_ok,
                        supports_per_app_remote_only=mixer_ok,
                        supports_other_apps_exclusion=mixer_ok,
                        supports_local_level=mixer_ok and feature_flags.audio_local_level_enabled())

    def snapshot_automatic(self, role):
        with self._lock:
            state = self.snapshot()
            # All-app capture must exclude Beamer's process tree. Playback can still
            # use the device monitor when this host cannot safely send.
            available = state['capture_available'] and (
                not feature_flags.AUDIO_SWITCH_ENABLED or bool(state.get('windows_exclude_verified')))
            # A single native publication contains both sides of the current cable pair.
            if self._output_monitor is not None:
                state['outputs'], inputs = self._output_monitor.device_snapshot()
                discovery_failed = self._output_monitor.failed
            else:
                inputs, discovery_failed = [], True
        if role == 'controller':
            state.update(default_output=_windows_default_output(state['outputs']),
                         default_mic=default_endpoint(inputs, allowed=_physical_endpoint),
                         mic_inputs=[row for row in inputs if _physical_endpoint(row)])
            if discovery_failed:
                state['automatic_blockers'] = dict.fromkeys(('receive', 'mic_send'), 'backend_unavailable')
        else:
            pair = _cable_pair(state['outputs'], inputs)
            state.update(sound_capture_endpoint='wasapi-all-apps' if available else '',
                         automatic_capture_available=available,
                         automatic_permission='ready' if available else 'unavailable',
                         mic_playback_available=bool(pair),
                         virtual_mic_output=pair[0]['id'] if pair else '',
                         virtual_mic_input=pair[1]['id'] if pair else '',
                         virtual_mic_input_name=pair[1]['name'] if pair else '')
            if discovery_failed:
                state['automatic_blockers'] = {'mic_receive': 'backend_unavailable'}
            if not available:
                state.setdefault('automatic_blockers', {})['send'] = 'backend_unavailable'
        return state

    def capture_automatic(self, endpoint, *, mute_local_speaker=False):
        with self._lock:
            if feature_flags.AUDIO_SWITCH_ENABLED and not windows_process_loopback_capability()['exclude_verified']:
                raise OSError('Windows process loopback exclusion is unavailable')
            if self._closed or not self._available() or endpoint != 'wasapi-all-apps':
                raise OSError('Windows All apps capture is unavailable')
            mute_guard = self._local_mute_factory() if mute_local_speaker else None
            if mute_guard is not None:
                mute_guard.acquire()
            try:
                worker = WindowsCaptureWorker(self.helper, os.getpid(), exclude_tree=True,
                                              on_close=mute_guard.restore if mute_guard else None)
            except BaseException:
                if mute_guard is not None:
                    mute_guard.restore()
                raise
            self._automatic_workers.add(worker)
            return worker

    def capture_program(self, pids, *, mute_local=False, local_level=0):
        """Capture one programme's PID set via WASAPI process loopback."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        with self._lock:
            if self._closed or not self._available() or not windows_process_loopback_capability()['exclude_verified']:
                raise OSError('Windows process loopback capture is unavailable')
            clean = tuple(sorted({pid for pid in pids
                                  if type(pid) is int and 0 < pid <= 2**32 - 1
                                  and pid not in (os.getpid(), os.getppid())}))
            if not 1 <= len(clean) <= MAX_SOURCES:
                raise ValueError('Choose between one and four source process IDs')
            workers = []
            try:
                for pid in clean:
                    workers.append(WindowsCaptureWorker(self.helper, pid))
                    if mute_local:
                        workers[-1].mute_programme(self.helper, pid, level=local_level)
            except BaseException:
                for worker in workers:
                    worker.close()
                raise
            if len(workers) == 1:
                self._automatic_workers.add(workers[0])
                return workers[0]
            mixed = _MixedCapture(workers)
            self._automatic_workers.add(mixed)
            return mixed

    def control_speaker_mute(self):
        return self._local_mute_factory()

    def retry_automatic_discovery(self):
        with self._lock:
            self._monitor_retry_at = 0.

    def capture_approved_app(self, pids, endpoint):
        with self._lock:
            if not self._available() or self._closed or endpoint != 'wasapi-all-apps':
                raise OSError('Windows application audio capture is unavailable')
            workers = []
            try:
                for pid in pids:
                    worker = WindowsCaptureWorker(self.helper, pid)
                    self._automatic_workers.add(worker)
                    workers.append(worker)
            except BaseException:
                for worker in workers:
                    worker.close()
                raise
            return workers[0] if len(workers) == 1 else _MixedCapture(workers)

    def capture_automatic_mic(self, endpoint, *, selected=False):
        return self._capture_mic(mic_endpoint=endpoint, selected=selected)

    def capture(self, pids, *, mute_local_speaker=False):
        with self._lock:
            all_apps = isinstance(pids, (tuple, list)) and tuple(pids) == (ALL_APPS,)
            if (not isinstance(pids, (tuple, list)) or (not all_apps and any(type(pid) is not int for pid in pids))
                    or tuple(sorted(pids)) != self.sources or not self._consented or not self._available()
                    or not self._selected_live()):
                self._consented = False
                raise PermissionError('Select and explicitly authorise these source processes first')
            mute_guard = self._local_mute_factory() if mute_local_speaker else None
            if mute_guard is not None:
                mute_guard.acquire()
            workers = []
            try:
                if all_apps:
                    kwargs = dict(guard=self._guards[ALL_APPS], owns_guard=False, exclude_tree=True)
                    if mute_guard is not None:
                        kwargs['on_close'] = mute_guard.restore
                    worker = WindowsCaptureWorker(self.helper, os.getpid(), **kwargs)
                    self._workers.add(worker)
                    return worker
                if len(self.sources) == 1:
                    kwargs = dict(guard=self._guards[self.sources[0]], owns_guard=False)
                    if mute_guard is not None:
                        kwargs['on_close'] = mute_guard.restore
                    worker = WindowsCaptureWorker(self.helper, self.sources[0], **kwargs)
                    self._workers.add(worker)
                    return worker
                for pid in self.sources:
                    worker = WindowsCaptureWorker(self.helper, pid, guard=self._guards[pid], owns_guard=False)
                    workers.append(worker)
                    self._workers.add(worker)
            except BaseException:
                for worker in workers:
                    worker.close()
                if mute_guard is not None:
                    mute_guard.restore()
                raise
            return (_MixedCapture(workers, on_close=mute_guard.restore)
                    if mute_guard is not None else _MixedCapture(workers))

    def capture_mic(self):
        return self._capture_mic()

    def _capture_mic(self, *, mic_endpoint=None, selected=False):
        with self._lock:
            if self._closed or not self._available():
                raise OSError('Windows microphone capture is unavailable')
            options = {} if mic_endpoint is None else {'mic_endpoint': mic_endpoint}
            if selected:
                options['mic_selected'] = True
            worker = WindowsCaptureWorker(self.helper, os.getpid(), mic=True, **options)
            self._mic_workers.add(worker)
        if mic_endpoint is not None:
            worker.wait_mic_ready()
        return worker

    def playback(self, output_id):
        # The service calls this only after authenticated peer/source/output consent checks.
        with self._lock:
            if self._closed or not self._available():
                raise OSError('Windows audio output is unavailable')
            if (not isinstance(output_id, str) or not any(value['id'] == output_id
                    and value['available'] is True for value in self.enumerate_outputs())):
                raise ValueError('Selected output device is unavailable')
            worker = WindowsPlaybackWorker(self.helper, output_id)
            self._players.add(worker)
            return worker

    def playback_mic(self, output_id):
        with self._lock:
            if self._closed or not self._available():
                raise OSError('Windows virtual microphone output is unavailable')
            if (not isinstance(output_id, str) or not any(value['id'] == output_id
                    and value['available'] is True for value in self.enumerate_outputs())):
                raise ValueError('Selected virtual microphone device is unavailable')
            worker = WindowsPlaybackWorker(self.helper, output_id)
            self._mic_players.add(worker)
            return worker

    def playback_automatic_mic(self, output_id):
        with self._lock:
            state = self.snapshot_automatic('controlled')
            if not output_id or state['virtual_mic_output'] != output_id:
                raise ValueError('The paired Windows virtual microphone changed')
            return self.playback_mic(output_id)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._release_selection()
                finally:
                    for worker in list(self._automatic_workers) + list(self._mic_workers):
                        worker.close()
                    self._automatic_workers.clear()
                    self._mic_workers.clear()
                    for player in list(self._players) + list(self._mic_players):
                        player.close()
                    self._players.clear()
                    self._mic_players.clear()
                    if self._output_monitor is not None:
                        self._output_monitor.close()
