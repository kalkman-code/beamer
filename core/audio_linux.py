"""Scoped PipeWire PCM adapters; importing this module does not contact PipeWire.

pw-cat targets an object serial, never the default device. WirePlumber's no-fallback
and no-reconnect properties accompany graph checks before accepting captured PCM.
Flatpak audio uses the host PipeWire socket (xdg-run/pipewire-0) when exposed and
fails closed when absent.
"""

from array import array
import codecs
import configparser
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import shlex
import select
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid

from core import feature_flags
from core.audio_apps import ALL_APPS
from core.audio_devices import OUTPUT_MONITOR_RETRY_SECONDS
from core.audio_mutes import SpeakerMutes
from core.audio_product import LOCAL_FULL
from core.i18n import tr

LOGGER = logging.getLogger(__name__)
FRAME_BYTES = 1920
MAX_SOURCES = 4
MAX_PROGRAMME_STREAMS = 16
_X11_WM_CLASS = 'WM_CLASS'
VIRTUAL_MIC_ID = 'pipewire:virtual-mic:beamer'
VIRTUAL_MIC_NAME = 'Beamer Virtual Microphone'
PIPEWIRE_TOOLS = ('pw-dump', 'pw-record', 'pw-play')
LOCAL_ROUTE_TOOLS = ('pw-loopback', 'pw-cli', 'pw-metadata')
LOCAL_ROUTE_PREFIX = 'beamer.audio.local.'
LOCAL_ROUTE_RETRY_SECONDS = 30.
PLAYBACK_STALL_SECONDS = 1.
PLAYBACK_CATCH_UP_BYTES = 2 * FRAME_BYTES
PLAYBACK_BEHIND_BYTES = 4 * FRAME_BYTES
PLAYBACK_BEHIND_SECONDS = .25
WINDOW_LIST_SECONDS = 5.
WINDOW_RETRY_SECONDS = 30.
# WirePlumber saves stream volumes by description and can put an old level back over a new one.
# Version 0.5 honours these. Version 0.4 does not, so the route also checks the level it got.
LOCAL_ROUTE_PROPS = {'node.description': 'Beamer', 'state.restore-props': False, 'state.restore-target': False}
# The loopback must never outlive Beamer: its sink would keep an app quiet with nothing to restore it.
# The shell ends it when this process closes the pipe, including by crashing.
OWNED_CHILD = ('exec 3<&0; self=$$; child=; watcher=; '
               'trap \'kill $child $watcher 2>/dev/null; [ -n "$child" ] && wait "$child" 2>/dev/null; exit 0\' TERM; '
               '"$@" </dev/null 3<&- & child=$!; '
               '(read -r _ <&3; kill -TERM "$self" 2>/dev/null) </dev/null & watcher=$!; '
               'wait "$child"; status=$?; kill "$watcher" 2>/dev/null; exit "$status"')


def is_flatpak():
    return bool(os.environ.get('FLATPAK_ID') or os.path.exists('/.flatpak-info'))


def pipewire_socket_path():
    remote = os.environ.get('PIPEWIRE_REMOTE', '').strip() or 'pipewire-0'
    candidate = Path(remote)
    if not candidate.is_absolute():
        runtime_dir = os.environ.get('PIPEWIRE_RUNTIME_DIR') or os.environ.get('XDG_RUNTIME_DIR') or ''
        if not runtime_dir:
            return None
        candidate = Path(runtime_dir) / remote
    try:
        info = candidate.stat()
    except OSError:
        return None
    return candidate if stat.S_ISSOCK(info.st_mode) else None


def flatpak_pipewire_available():
    if not is_flatpak():
        return True
    return pipewire_socket_path() is not None


class _LinuxLocalSpeakerMute:

    def __init__(self, document, *, mutes=None, runner=None, which=None):
        self._document = document
        self._mutes = mutes or SpeakerMutes()
        self._runner = runner or subprocess.run
        self._which = which or shutil.which
        self._held = None
        self._lock = threading.Lock()

    def _run(self, *command):
        return self._runner(list(command), capture_output=True, text=True, timeout=1.0, check=False)

    def _state(self, tool, target):
        if tool == 'wpctl':
            result = self._run('wpctl', 'get-volume', target)
            level = re.search(r'Volume:\s*([0-9.]+)', result.stdout or '')
            muted = '[MUTED]' in (result.stdout or '').upper()
        else:
            result = self._run('pactl', 'get-sink-mute', target)
            volume = self._run('pactl', 'get-sink-volume', target)
            level = re.search(r'([0-9]+)%', volume.stdout or '')
            muted = 'yes' in (result.stdout or '').lower()
        if result.returncode or level is None:
            return None
        return muted, float(level[1]) / (1 if tool == 'wpctl' else 100)

    def _set(self, tool, target, muted):
        command = ('wpctl', 'set-mute') if tool == 'wpctl' else ('pactl', 'set-sink-mute')
        return self._run(*command, target, '1' if muted else '0').returncode == 0

    def _tools(self, number, name):
        return [(tool, target) for tool, target in (('wpctl', str(number)), ('pactl', name)) if self._which(tool)]

    def acquire(self):
        with self._lock:
            if self._held is not None:
                return True
            try:
                self._mutes.undo(self.undo, now=True)
                number, props = _default_sink(self._document())
                name = props['node.name']
                for tool, target in self._tools(number, name):
                    state = self._state(tool, target)
                    if state is None:
                        continue
                    if state[0]:
                        return False
                    if self._set(tool, target, True):
                        self._held = name, state[1], _identity(props)
                        self._mutes.hold(name, state[1])
                        return True
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            return False

    def undo(self, name, level, identity=None):
        try:
            for number, props in _nodes(self._document()).items():
                if props.get('media.class') != 'Audio/Sink' or props.get('node.name') != name or not _identity(props):
                    continue
                for tool, target in self._tools(number, name):
                    state = self._state(tool, target)
                    if state is None:
                        continue
                    if not state[0] or _identity(props) != identity and abs(state[1] - level) >= .005:
                        return True
                    return self._set(tool, target, False)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return False

    def restore(self):
        with self._lock:
            if self._held is None:
                return False
            (name, level, identity), self._held = self._held, None
            undone = self.undo(name, level, identity)
            self._mutes.release(name, undone)
            return undone


class _LinuxLocalRoute:
    """Play one programme here at its own level, through a private loopback.

    PipeWire applies a stream's own volume before pw-record can read it, so turning the app down
    would also turn down the forwarded copy. Moving the app to a Beamer sink leaves its stream alone.
    """

    def __init__(self, document, identities, level, *, runner=None, popen=None):
        self._document, self._identities = document, tuple(identities)
        self._runner, self._popen = runner or subprocess.run, popen or subprocess.Popen
        self._lock = threading.RLock()
        self._process = None
        self._sink = None
        self._name = ''
        self._moved = {}
        self._level, self._applied = level, None
        self._closed = False
        self._retry_at = 0.
        self._level_failed = None, 0.
        self._open()

    def _run(self, command):
        result = self._runner(command, capture_output=True, text=True, timeout=1.0, check=False)
        if result.returncode:
            raise OSError(f'{command[0]} could not change the local audio route')

    def _set_level(self, level):
        share = f'{level / 100:.2f}'
        self._run(['pw-cli', 'set-param', str(self._sink), 'Props',
                   f'{{ mute: {"false" if level else "true"}, channelVolumes: [ {share}, {share} ] }}'])
        self._applied = level

    def _open(self):
        self._retry_at = time.monotonic() + LOCAL_ROUTE_RETRY_SECONDS
        # A fresh name each time: WirePlumber can remember where an app was last sent by node name.
        self._name = LOCAL_ROUTE_PREFIX + uuid.uuid4().hex
        try:
            self._process = self._popen(
                ['/bin/sh', '-c', OWNED_CHILD, 'beamer-local-audio', 'pw-loopback', '-c', '2', '-m', '[ FL FR ]',
                 '--capture-props', json.dumps({**LOCAL_ROUTE_PROPS, 'media.class': 'Audio/Sink',
                                                'node.name': self._name + '.sink', 'priority.session': 0}),
                 '--playback-props', json.dumps({**LOCAL_ROUTE_PROPS, 'node.name': self._name + '.out'})],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 1.5
            while True:
                nodes = _nodes(self._document())
                self._sink = next((number for number, props in nodes.items()
                                   if props.get('node.name') == self._name + '.sink' and _identity(props)), None)
                if self._sink is not None:
                    break
                if time.monotonic() >= deadline or self._process.poll() is not None:
                    raise OSError('PipeWire did not create the local audio route')
                time.sleep(.025)
            # Set the level before anything plays through it.
            self._set_level(self._level)
            for number, props in nodes.items():
                if _identity(props) in self._identities:
                    self._moved[number] = _explicit_target(self._document(), number)
                    self._run(['pw-metadata', str(number), 'target.object',
                               str(nodes[self._sink]['object.serial']), 'Spa:Id'])
        except (OSError, ValueError, subprocess.SubprocessError):
            LOGGER.warning('Linux local audio level is unavailable', exc_info=True)
            self._release()

    def set_level(self, level):
        with self._lock:
            if self._closed:
                return
            self._level = level
            if self._process is None or self._process.poll() is not None:
                if time.monotonic() >= self._retry_at:
                    self._release()
                    self._open()
            elif level != self._applied or self._overridden():
                failed, retry_at = self._level_failed
                if level == failed and time.monotonic() < retry_at:
                    return
                try:
                    self._set_level(level)
                except (OSError, subprocess.SubprocessError):
                    self._level_failed = level, time.monotonic() + LOCAL_ROUTE_RETRY_SECONDS
                    LOGGER.warning('Linux local audio level did not change', exc_info=True)

    def _overridden(self):
        """Whether something else has changed the sink since the level was set."""
        try:
            item = next(item for item in self._document() if item.get('id') == self._sink)
            heard = item['info']['params']['Props'][0]
            return heard['mute'] is (self._applied > 0) or any(
                abs(volume - self._applied / 100) > .005 for volume in heard['channelVolumes'])
        except (OSError, ValueError, subprocess.SubprocessError, StopIteration, LookupError, TypeError):
            return False  # PipeWire has not described the sink yet.

    def problem(self):
        with self._lock:
            if self._process is None or self._process.poll() is not None or self._applied != self._level:
                return LOCAL_FULL
            try:
                document = self._document()
            except (OSError, ValueError, subprocess.SubprocessError):
                return ''
            nodes = _nodes(document)
            # An app can refuse to move, or be moved back by the user in their sound settings.
            return LOCAL_FULL if any(
                link.get('output-node-id') in self._moved and link.get('input-node-id') != self._sink
                and nodes.get(link.get('input-node-id'), {}).get('media.class') == 'Audio/Sink'
                for link in _links(document)) else ''

    def _release(self):
        moved, self._moved = self._moved, {}
        for number, (target, kind) in moved.items():
            try:
                if target is None:
                    self._run(['pw-metadata', '-d', str(number), 'target.object'])
                else:
                    self._run(['pw-metadata', str(number), 'target.object', target, kind])
            except (OSError, subprocess.SubprocessError):
                pass  # Without its sink the app returns to the default output anyway.
        process, self._process = self._process, None
        self._sink = self._applied = None
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=.5)
        except (OSError, subprocess.TimeoutExpired):
            _stop_process(process)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._release()


class _LocalRouteCapture:
    """A programme capture that also owns how the programme plays here."""

    def __init__(self, capture, route):
        self._capture, self._route = capture, route
        self.read_frame = capture.read_frame

    def set_local_level(self, level):
        self._route.set_level(level)

    def local_playback_problem(self):
        return self._route.problem()

    def close(self):
        try:
            self._capture.close()
        finally:
            self._route.close()


@lru_cache(maxsize=1)
def _desktop_apps():
    roots = [Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))]
    roots += [Path(root) for root in os.environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share').split(':')]
    apps = {}
    for root in roots:
        for path in (root / 'applications').glob('*.desktop'):
            try:
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                parser.read(path, encoding='utf-8')
                entry = parser['Desktop Entry']
                if entry.get('Type') != 'Application' or entry.get('Hidden') == 'true':
                    continue
                name = entry.get('Name', path.stem)
                command = shlex.split(entry.get('Exec', ''))
                keys = [path.stem, entry.get('StartupWMClass', '')]
                if command:
                    keys.append(Path(command[0]).name)
                for key in keys:
                    if key:
                        apps.setdefault(key.casefold(), (path.stem, name))
            except (OSError, ValueError, KeyError, configparser.Error):
                continue
    return apps


def _app_identity(props):
    binary = props.get('application.process.binary')
    app_id = props.get('application.id')
    for value in (app_id, binary):
        if value and str(value).casefold() in _desktop_apps():
            return 'linux:' + _desktop_apps()[str(value).casefold()][0]
    return 'linux:' + str(app_id or binary or props['node.name'])


def _process_binary(pid):
    return Path('/proc', pid, 'exe').resolve(strict=True).name


class _WindowApps:
    def __init__(self):
        self._lock = threading.Lock()
        self._windows = ()
        self._list_due = float('-inf')
        self._known = {}

    def query(self, *args):
        return subprocess.run(['xprop', *args], capture_output=True, timeout=.5,
                              check=True, text=True).stdout[:65536]

    def _describe(self, window):
        props = self.query('-id', window, '_NET_WM_PID', _X11_WM_CLASS)
        pid = re.search(r'_NET_WM_PID\(CARDINAL\) = (\d+)', props)
        classes = re.findall(r'"([^"]+)"', props)
        if not pid or not classes:
            return None
        binary = _process_binary(pid[1])
        if binary.casefold().startswith('beamer'):
            return None
        desktop = next((_desktop_apps()[key.casefold()] for key in [*classes, binary]
                        if key.casefold() in _desktop_apps()), (binary, classes[-1]))
        identity, name = desktop
        return pid[1], binary, dict(id='window:' + pid[1], app_id='linux:' + identity,
                                    name=name, audio=False, window=True, capture=False, available=True)

    @staticmethod
    def _current(found):
        try:
            return _process_binary(found[0]) == found[1]
        except OSError:
            return False

    def rows(self):
        if not os.environ.get('DISPLAY') or not shutil.which('xprop'):
            return []
        with self._lock:
            now = time.monotonic()
            if now >= self._list_due:
                self._list_due = now + WINDOW_LIST_SECONDS
                try:
                    self._windows = tuple(dict.fromkeys(re.findall(
                        r'0x[0-9a-fA-F]+', self.query('-root', '_NET_CLIENT_LIST'))))[:256]
                    self._known = {window: self._known[window] for window in self._windows if window in self._known}
                except (OSError, subprocess.SubprocessError):
                    self._windows = ()
            result, closed = [], set()
            for window in self._windows:
                found, retry_at = self._known.get(window, (None, float('-inf')))
                lost = found is not None and not self._current(found)
                if lost:
                    found, retry_at = None, float('-inf')
                    self._known.pop(window)
                if found is None and now >= retry_at and time.monotonic() < now + 2:
                    try:
                        found = self._describe(window)
                    except (OSError, subprocess.SubprocessError) as error:
                        if lost or isinstance(error, subprocess.CalledProcessError):
                            closed.add(window)
                            continue
                        found = None
                    self._known[window] = found, now + WINDOW_RETRY_SECONDS
                if found is not None:
                    result.append(dict(found[2]))
            if closed:
                self._windows = tuple(window for window in self._windows if window not in closed)
            return result


@lru_cache(maxsize=1)
def _recorder_help():
    return subprocess.run(['pw-record', '--help'], capture_output=True, text=True, timeout=2).stdout


def _raw_options():
    """PipeWire 1.0 (Ubuntu 24.04) always streams raw PCM and refuses --raw. Later releases require it."""
    try:
        text = _recorder_help()
    except (OSError, subprocess.SubprocessError):
        return ('--raw',)
    return ('--raw',) if '--raw' in text else ()


def _stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=.15)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=.15)
            except subprocess.TimeoutExpired:
                pass


def _queued_bytes(pipe):
    try:
        import fcntl
        import termios
        count = array('i', [0])
        fcntl.ioctl(pipe.fileno(), termios.FIONREAD, count)
        return count[0]
    except (ImportError, OSError):
        return 0


def _nodes(document):
    return {item['id']: (item.get('info') or {}).get('props') or {}
            for item in document if item.get('type', '').endswith(':Node')}


def _identity(props):
    name, serial = props.get('node.name'), props.get('object.serial')
    if (not isinstance(name, str) or not name or len(name) > 400
            or any(ord(char) < 32 for char in name)
            or not str(serial).isdigit()):
        return None
    return f'pipewire:{serial}:{name}'


def _capture_node(props):
    name = str(props.get('node.name', ''))
    app_id = str(props.get('application.id', '')).lower()
    binary = os.path.basename(str(props.get('application.process.binary', ''))).lower()
    return (props.get('media.class') == 'Stream/Output/Audio'
            and not name.startswith('beamer.audio.')
            and not app_id.startswith('uk.co.kalkman.beamer')
            and binary not in ('beamer', 'beamer.exe', 'beamer-preview', 'beamer-preview.exe'))


def _default_metadata_node(document, keys):
    for item in document:
        if not item.get('type', '').endswith(':Metadata'):
            continue
        entries = item.get('metadata') or ()
        if not isinstance(entries, list):
            continue
        for wanted in keys:
            for entry in entries:
                if not isinstance(entry, dict) or entry.get('key') != wanted:
                    continue
                value = entry.get('value')
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        continue
                if isinstance(value, dict) and isinstance(value.get('name'), str) and value['name']:
                    return value['name']
    return None


def _explicit_target(document, number):
    """Where the user has sent this stream, if anywhere, so a local route can put it back."""
    for item in document:
        entries = item.get('metadata') if item.get('type', '').endswith(':Metadata') else None
        for entry in entries if isinstance(entries, list) else ():
            if (isinstance(entry, dict) and entry.get('subject') == number
                    and entry.get('key') == 'target.object' and entry.get('value') not in (None, '', -1)):
                return str(entry['value']), str(entry.get('type') or 'Spa:Id')
    return None, ''


def _default_sink(document):
    sinks = [(number, props) for number, props in _nodes(document).items()
             if props.get('media.class') == 'Audio/Sink' and _identity(props)
             and not str(props.get('node.name', '')).startswith('beamer.audio.')]
    if not sinks:
        raise ValueError('No PipeWire audio sink is available for All apps capture')
    preferred = _default_metadata_node(document, ('default.audio.sink', 'default.configured.audio.sink'))
    if preferred:
        for number, props in sinks:
            if props.get('node.name') == preferred:
                return number, props
    return sinks[0]


def _default_source(document):
    sources = [(number, props) for number, props in _nodes(document).items()
               if props.get('media.class') == 'Audio/Source' and _identity(props)
               and not str(props.get('node.name', '')).startswith('beamer.audio.')]
    if not sources:
        raise ValueError('No PipeWire microphone input is available')
    preferred = _default_metadata_node(document, ('default.audio.source', 'default.configured.audio.source'))
    if preferred:
        for number, props in sources:
            if props.get('node.name') == preferred:
                return number, props
    return sources[0]


def _physical_node(document, props):
    name = str(props.get('node.name', '')).casefold()
    if (str(props.get('node.virtual', '')).casefold() in ('true', '1')
            or any(word in name for word in (
                'beamer.', 'loopback', 'monitor', 'virtual', 'null', 'blackhole', 'snd_aloop', 'snd-aloop'))
            or str(props.get('device.profile.name', '')).casefold() == 'pro-audio-loopback'):
        return False
    device_id = str(props.get('device.id'))
    device = next(((item.get('info') or {}).get('props') or {} for item in document
                   if item.get('type', '').endswith(':Device') and str(item.get('id')) == device_id), {})
    api = props.get('device.api') or device.get('device.api')
    return api in ('alsa', 'bluez5', 'v4l2') or name.startswith(
        ('alsa_input.', 'alsa_output.', 'bluez_input.', 'bluez_output.'))


def _physical_default(document, *, mic=False):
    medium, key = ('Audio/Source', 'source') if mic else ('Audio/Sink', 'sink')
    preferred = _default_metadata_node(document, (f'default.audio.{key}',))
    matches = [(number, props) for number, props in _nodes(document).items()
               if props.get('media.class') == medium and _identity(props)
               and preferred and props.get('node.name') == preferred
               and _physical_node(document, props)]
    if len(matches) != 1:
        raise ValueError('The PipeWire default is missing or is not a physical audio endpoint')
    return matches[0]


def _links(document):
    return [(item.get('info') or {}) for item in document if item.get('type', '').endswith(':Link')]


def _monitor_has_feedback(document, sink):
    """Trace upstream from the sink to catch Beamer playback and indirect graph routes."""
    nodes = _nodes(document)
    links = _links(document)
    pending = [sink]
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        name = str(nodes.get(current, {}).get('node.name', ''))
        if name.startswith(LOCAL_ROUTE_PREFIX):
            # An app's own sound on its way to the speakers. Keep following it through the loopback.
            pending.extend(number for number, props in nodes.items()
                           if props.get('node.name') == name.removesuffix('.out') + '.sink')
        elif name.startswith('beamer.audio.'):
            return True
        pending.extend(link.get('output-node-id') for link in links
                       if link.get('input-node-id') == current and 'output-node-id' in link)
    return False


def _selected(document, identity, capture, *, monitor=False, mic=False):
    if mic:
        required = 'Audio/Source'
    elif monitor or not capture:
        required = 'Audio/Sink'
    else:
        required = 'Stream/Output/Audio'
    matches = [(number, props) for number, props in _nodes(document).items()
               if _identity(props) == identity and props.get('media.class') == required
               and (not capture or monitor or mic or _capture_node(props))
               and not (mic and str(props.get('node.name', '')).startswith('beamer.audio.'))]
    if len(matches) != 1:
        raise ValueError('The selected PipeWire node is unavailable or outside the allowed scope')
    return matches[0]


def verify_graph(document, worker_name, identity, capture, *, monitor=False, mic=False, automatic=False,
                 selected=False):
    target, target_props = _selected(document, identity, capture, monitor=monitor, mic=mic)
    if automatic and capture:
        if (not _physical_node(document, target_props)
                or not selected and target != _physical_default(document, mic=mic)[0]):
            raise ValueError('The default PipeWire capture endpoint changed')
    if monitor and _monitor_has_feedback(document, target):
        raise ValueError('Beamer playback feeds the PipeWire sink monitor')
    workers = [(number, props) for number, props in _nodes(document).items()
               if props.get('node.name') == worker_name]
    if len(workers) != 1:
        return False
    worker, props = workers[0]
    if str(props.get('target.object')) != str(target_props['object.serial']):
        raise ValueError('PipeWire changed the explicit audio target')
    links = _links(document)
    linked = [link for link in links if link.get(
        'input-node-id' if capture else 'output-node-id') == worker]
    if any(link.get('output-node-id' if capture else 'input-node-id') != target
           for link in linked):
        raise ValueError('PipeWire linked audio outside the selected node')
    return any(link.get('state') == 'active' for link in linked)


def verify_virtual_mic_graph(document, worker_name):
    nodes = _nodes(document)
    workers = [number for number, props in nodes.items()
               if props.get('node.name') == worker_name
               and props.get('media.class') == 'Audio/Source/Virtual' and _identity(props)]
    if len(workers) != 1:
        return False
    worker = workers[0]
    for link in _links(document):
        if link.get('output-node-id') == worker:
            target = nodes.get(link.get('input-node-id'), {})
            if (target.get('media.class') != 'Stream/Input/Audio'
                    or str(target.get('node.name', '')).startswith('beamer.audio.')):
                raise ValueError('The PipeWire virtual microphone feeds an unsafe endpoint')
    return True


def _merge_metadata(previous, update):
    if not update:
        return [entry for entry in previous if isinstance(entry, dict) and entry.get('subject') == 0]
    entries = {}
    for entry in (*previous, *update):
        if isinstance(entry, dict):
            entries[entry.get('subject'), entry.get('key')] = entry
    return list(entries.values())


class GraphMonitor:
    """Drain every published graph delta before PCM IO; never reuse a partial update.

    A transient foreign link is latched even if a later delta restores the target.
    pw-dump line-buffers its JSON change arrays; object info fields are incremental.
    """

    def __init__(self, process, verify, *, update_seconds=.05):
        self.process, self.verify = process, verify
        self._update_seconds = update_seconds
        os.set_blocking(process.stdout.fileno(), False)
        self._objects = {}
        self._text = ''
        self._decoder = codecs.getincrementaldecoder('utf-8')()
        self._json = json.JSONDecoder()
        self._lock = threading.Lock()
        self._initial = False
        self._valid = False
        self._revoked = False
        self._closed = False

    def _forget(self, number):
        self._objects.pop(number, None)
        for item in self._objects.values():
            if isinstance(item.get('metadata'), list):
                item['metadata'] = [entry for entry in item['metadata']
                                    if not isinstance(entry, dict) or entry.get('subject') != number]

    def _apply(self, update):
        if not isinstance(update, list):
            raise ValueError('Invalid PipeWire graph delta')
        for item in update:
            if not isinstance(item, dict) or type(item.get('id')) is not int:
                raise ValueError('Invalid PipeWire graph object')
            number = item['id']
            if ('info' in item and item['info'] is None) or ('props' in item and item['props'] is None):
                self._forget(number)
                continue
            previous = self._objects.get(number, {})
            kind = item.get('type', previous.get('type', ''))
            if not kind.endswith((':Node', ':Link', ':Metadata', ':Device')):
                continue
            merged = dict(previous)
            merged.update(item)
            if 'info' in item:
                info = dict(previous.get('info') or {})
                info.update(item['info'])
                merged['info'] = info
            if isinstance(item.get('metadata'), list) and isinstance(previous.get('metadata'), list):
                merged['metadata'] = _merge_metadata(previous['metadata'], item['metadata'])
            self._objects[number] = merged
        if (len(self._objects) > 4096 or
                sum(len(json.dumps(item)) for item in self._objects.values()) > 4 * 1024 * 1024):
            raise ValueError('PipeWire graph exceeds the supported size')
        valid = self.verify(list(self._objects.values()))
        if self._valid and not valid:
            self._revoked = True
        self._valid = valid
        self._initial = True

    def validate(self):
        try:
            return self._validate()
        except Exception:
            self._revoked = True
            raise

    def _validate(self):
        with self._lock:
            if self._closed or self._revoked or self.process.poll() is not None:
                raise ValueError('PipeWire graph monitor stopped or route was revoked')
            deadline = time.monotonic() + (self._update_seconds if self._initial else .5)
            while True:
                while self._text.lstrip():
                    self._text = self._text.lstrip()
                    try:
                        update, end = self._json.raw_decode(self._text)
                    except json.JSONDecodeError:
                        break
                    self._text = self._text[end:]
                    self._apply(update)
                    if self._revoked:
                        raise ValueError('PipeWire briefly linked outside the selected route')
                pending = bool(self._text.strip()) or not self._initial
                timeout = max(0, deadline - time.monotonic()) if pending else 0
                if not select.select([self.process.stdout], [], [], timeout)[0]:
                    if pending:
                        raise ValueError('PipeWire graph update is incomplete')
                    break
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise ValueError('PipeWire graph monitor ended')
                self._text += self._decoder.decode(chunk)
                if len(self._text) > 4 * 1024 * 1024:
                    raise ValueError('PipeWire graph update exceeds the supported size')
                if time.monotonic() > deadline:
                    raise ValueError('PipeWire graph updates exceeded the time bound')
            if self.process.poll() is not None:
                raise ValueError('PipeWire graph monitor ended')
            return self._valid

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            _stop_process(self.process)
            self.process.stdout.close()
            self._objects.clear()
            self._text = ''


class PipeWorker:
    """One nonblocking PCM pipe, with bounded IO and a graph-loss revocation hook."""

    def __init__(self, process, *, capture, validate, on_device_lost=None, close_graph=None, on_close=None):
        self.process, self.capture = process, capture
        self.validate, self.on_device_lost = validate, on_device_lost
        self.close_graph = close_graph
        self.on_close = on_close
        self.pipe = process.stdout if capture else process.stdin
        os.set_blocking(self.pipe.fileno(), False)
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._lost_once = threading.Event()
        self._partial = bytearray()
        self._stalled_at = None
        self._backlog = 0
        self._least_queued, self._least_until = 0, 0.
        self._watcher = threading.Thread(target=self._watch, name='beamer-pipewire-watch', daemon=True)
        self._watcher.start()

    def _watch(self):
        while not self._closed.wait(.1):
            try:
                self._check()
            except (RuntimeError, OSError, ValueError):
                return

    def _check(self):
        if self._closed.is_set():
            raise RuntimeError('PipeWire audio is stopped')
        try:
            valid = self.validate()
        except Exception:
            valid = False
        if not valid:
            self._lost()
            raise RuntimeError('The selected PipeWire audio route was lost')

    def _lost(self):
        with self._close_lock:
            if self._lost_once.is_set():
                return
            self._lost_once.set()
        self.close()
        if self.on_device_lost:
            self.on_device_lost()

    def read_frame(self, timeout):
        if not self.capture or not 0 < timeout <= 5:
            raise ValueError('Capture requires a timeout of at most five seconds')
        deadline = time.monotonic() + timeout
        self._check()
        try:
            while len(self._partial) < FRAME_BYTES:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('PipeWire capture timed out')
                if not select.select([self.pipe], [], [], min(remaining, .05))[0]:
                    self._check()
                    continue
                chunk = os.read(self.pipe.fileno(), FRAME_BYTES - len(self._partial))
                if not chunk:
                    self._lost()
                    raise RuntimeError('PipeWire capture ended')
                self._partial.extend(chunk)
            captured_ns = time.monotonic_ns()
            self._check()
            pcm = bytes(self._partial)
            self._partial.clear()
            return captured_ns, pcm
        except TimeoutError:
            raise
        except (OSError, ValueError):
            self._lost()
            raise RuntimeError('PipeWire capture stopped') from None

    def write_frame(self, pcm, deadline):
        if self.capture or not isinstance(pcm, bytes) or len(pcm) != FRAME_BYTES:
            raise ValueError('Playback requires one 10 ms stereo s16 frame')
        if type(deadline) is not int or not 0 < deadline <= time.monotonic_ns() + 2_000_000_000:
            raise TimeoutError('PipeWire playback deadline is unbounded')
        self._check()
        if deadline <= time.monotonic_ns():
            return False
        try:
            if self._backlog or self._behind():
                if not self._caught_up():
                    return False
            if not self._write(bytes(self._partial) + pcm, len(self._partial), deadline):
                return False
            self._stalled_at = None
            self._check()
            return True
        except TimeoutError:
            raise
        except (OSError, ValueError):
            self._lost()
            raise RuntimeError('PipeWire playback stopped') from None

    def _write(self, data, tail, deadline):
        view = memoryview(data)
        while view:
            remaining = (deadline - time.monotonic_ns()) / 1e9
            if remaining <= 0:
                written = len(data) - len(view)
                self._partial[:] = data[written:tail] if written < tail else view if written > tail else b''
                self._note_stall()
                self._backlog = _queued_bytes(self.pipe)
                return False
            if not select.select([], [self.pipe], [], min(remaining, .05))[1]:
                self._check()
                continue
            try:
                count = os.write(self.pipe.fileno(), view)
            except BlockingIOError:
                time.sleep(.001)
                continue
            if count <= 0:
                raise OSError('PipeWire playback ended')
            view = view[count:]
        self._partial.clear()
        return True

    def _note_stall(self):
        now = time.monotonic()
        if self._stalled_at is None:
            self._stalled_at = now
        elif now - self._stalled_at >= PLAYBACK_STALL_SECONDS:
            self._lost()
            raise TimeoutError('PipeWire playback timed out')

    def _behind(self):
        now, queued = time.monotonic(), _queued_bytes(self.pipe)
        self._least_queued = min(self._least_queued, queued)
        if now < self._least_until:
            return False
        behind = self._least_queued > PLAYBACK_BEHIND_BYTES
        self._least_queued, self._least_until = queued, now + PLAYBACK_BEHIND_SECONDS
        if behind:
            self._backlog = queued
        return behind

    def _caught_up(self):
        queued = _queued_bytes(self.pipe)
        if queued < self._backlog:
            self._stalled_at = time.monotonic()
        else:
            self._note_stall()
        self._backlog = queued if queued > PLAYBACK_CATCH_UP_BYTES else 0
        return not self._backlog

    def close(self):
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._partial.clear()
            try:
                _stop_process(self.process)
                self.pipe.close()
                if self.close_graph:
                    self.close_graph()
            finally:
                if self.on_close:
                    self.on_close()


class MixedCapture:
    def __init__(self, workers, *, on_close=None):
        self.workers = workers
        self._on_close = on_close
        self._closed = False

    def read_frame(self, timeout):
        if not 0 < timeout <= 5:
            raise ValueError('Capture requires a bounded timeout')
        deadline = time.monotonic() + timeout
        frames = []
        try:
            for worker in self.workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('PipeWire source mixing timed out')
                frames.append(worker.read_frame(remaining))
        except BaseException:
            self.close()
            raise
        samples = [array('h', pcm) for _, pcm in frames]
        if sys.byteorder != 'little':
            for values in samples:
                values.byteswap()
        mixed = array('h', (max(-32768, min(32767, sum(values))) for values in zip(*samples)))
        if sys.byteorder != 'little':
            mixed.byteswap()
        return max(stamp for stamp, _ in frames), mixed.tobytes()

    def close(self):
        try:
            for worker in self.workers:
                worker.close()
        finally:
            if not self._closed:
                self._closed = True
                if self._on_close:
                    self._on_close()


class PipeWireAdapter:
    def __init__(self, *, on_device_lost=None, graph_provider=None, local_mute_factory=None, defer_setup=False,
                 local_route_factory=None, mutes=None):
        if not defer_setup and not flatpak_pipewire_available():
            raise RuntimeError('Flatpak audio requires PipeWire socket access (xdg-run/pipewire-0)')
        self.on_device_lost = on_device_lost
        self._graph_provider = graph_provider
        self._mutes = mutes or SpeakerMutes()
        self._local_mute_factory = local_mute_factory or (
            lambda: _LinuxLocalSpeakerMute(self._document, mutes=self._mutes))
        self._local_route_factory = local_route_factory
        self._sources = ()
        self._window_apps = _WindowApps()
        self._graph_monitor = None
        self._monitor_retry_at = 0.0
        self._monitor_failures = 0
        self._monitor_started_at = 0.0
        self._lock = threading.RLock()
        self._closed = False

    def _document(self):
        if not flatpak_pipewire_available():
            raise OSError('Flatpak cannot access the PipeWire socket')
        if self._graph_provider:
            return self._graph_provider()
        with self._lock:
            if self._closed:
                raise OSError('PipeWire adapter is closed')
            if self._graph_monitor is None and time.monotonic() >= self._monitor_retry_at:
                self._monitor_started_at = time.monotonic()
                self._monitor_retry_at = self._monitor_started_at + min(
                    OUTPUT_MONITOR_RETRY_SECONDS, 2. ** self._monitor_failures)
                self._monitor_failures = min(self._monitor_failures + 1, 5)
                process = subprocess.Popen(['pw-dump', '--monitor', '--no-colors'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                try:
                    # Discovery accepts every valid graph, including a temporarily empty one.
                    # Stream-specific monitors retain their strict route-revocation latch and time bound.
                    # A busy computer must not lose the list of apps and outputs over one slow update.
                    self._graph_monitor = GraphMonitor(process, lambda _document: True, update_seconds=.5)
                except BaseException:
                    _stop_process(process)
                    process.stdout.close()
                    raise
            if self._graph_monitor is None:
                raise OSError('PipeWire graph monitor could not start')
            try:
                self._graph_monitor.validate()
            except BaseException:
                self._graph_monitor.close()
                self._graph_monitor = None
                raise
            if time.monotonic() - self._monitor_started_at >= OUTPUT_MONITOR_RETRY_SECONDS:
                self._monitor_failures = 0
                self._monitor_retry_at = 0.
            with self._graph_monitor._lock:
                return list(self._graph_monitor._objects.values())

    def _enumerate(self, capture, document=None):
        required = 'Stream/Output/Audio' if capture else 'Audio/Sink'
        return [{'id': _identity(props),
                 'name': str(props.get('node.description') or props.get('application.name')
                             or props['node.name'])[:512], 'available': True}
                for props in _nodes(self._document() if document is None else document).values()
                if props.get('media.class') == required and _identity(props)
                and not str(props['node.name']).startswith(LOCAL_ROUTE_PREFIX)
                and (not capture or _capture_node(props))]

    def mixer_sources(self):
        sources = []
        for props in _nodes(self._document()).values():
            if not _capture_node(props) or not _identity(props):
                continue
            source = dict(id=_identity(props), name=str(props.get('application.name')
                          or props.get('node.description') or props['node.name'])[:512], available=True)
            identity = _app_identity(props)
            if identity:
                source.update(app_id=identity, audio=True)
            sources.append(source)
        return sources

    def enumerate_sources(self):
        sources = self.mixer_sources()
        # A supplied graph defines the source scope; do not mix in host windows.
        if not self._graph_provider:
            sources.extend(self._window_apps.rows())
        return sources

    def enumerate_outputs(self):
        return self._enumerate(False)

    def enumerate_mic_outputs(self, document=None):
        doc = self._document() if document is None else document
        items = [dict(id=VIRTUAL_MIC_ID, name=tr('Beamer Virtual Microphone (PipeWire)'),
                      available=True, virtual=True)]
        for props in _nodes(doc).values():
            ident = _identity(props)
            name = str(props.get('node.name', ''))
            media_class = props.get('media.class', '')
            if not ident:
                continue
            if (media_class == 'Audio/Sink'
                    and ('virtual' in name.casefold() or 'null' in name.casefold()
                         or name.startswith('beamer.virtual_mic'))):
                items.append(dict(id=ident,
                                  name=str(props.get('node.description') or props.get('node.name'))[:512],
                                  available=True, virtual=True))
        return items

    def set_sources(self, nodes):
        if isinstance(nodes, (tuple, list)) and tuple(nodes) == (ALL_APPS,):
            _default_sink(self._document())
            self._sources = (ALL_APPS,)
            return
        if (not isinstance(nodes, (tuple, list)) or len(nodes) > MAX_SOURCES
                or any(not isinstance(value, str) for value in nodes)
                or len(set(nodes)) != len(nodes)):
            raise ValueError('Choose up to four playback application nodes')
        document = self._document()
        for identity in nodes:
            _selected(document, identity, True)
        self._sources = tuple(nodes)

    def request_permission(self):
        return 'ready' if flatpak_pipewire_available() and (self._graph_provider or (
            sys.platform == 'linux' and all(shutil.which(tool) for tool in PIPEWIRE_TOOLS))) else 'unavailable'

    def installed(self):
        return self.request_permission() == 'ready'

    def _setup_problem(self):
        if not flatpak_pipewire_available():
            return 'socket'
        if self._graph_provider:
            return ''
        if sys.platform != 'linux' or not all(shutil.which(tool) for tool in PIPEWIRE_TOOLS):
            return 'tools'
        return '' if pipewire_socket_path() else 'socket'

    def _supports_local_level(self):
        return feature_flags.audio_local_level_enabled() and bool(
            self._local_route_factory or (not self._graph_provider
                                          and all(shutil.which(tool) for tool in LOCAL_ROUTE_TOOLS)))

    def request_mic_permission(self):
        if self.request_permission() != 'ready':
            return 'unavailable'
        try:
            _default_source(self._document())
        except (OSError, ValueError, subprocess.SubprocessError):
            return 'unavailable'
        return 'ready'

    def snapshot(self, *, automatic_role=None):
        flatpak_blocked = not flatpak_pipewire_available()
        problem = 'socket' if flatpak_blocked else self._setup_problem() if automatic_role is not None else ''
        try:
            if problem:
                raise OSError('PipeWire prerequisites are unavailable')
            document = self._document()
            if automatic_role is not None and not _nodes(document):
                raise ValueError('PipeWire did not expose audio graph nodes')
            outputs = self._enumerate(False, document)
            self._mutes.devices_changed(
                (props['node.name'] for props in _nodes(document).values()
                 if props.get('media.class') == 'Audio/Sink' and _identity(props)),
                _LinuxLocalSpeakerMute(self._document).undo)
            capture = bool(self._sources)
            try:
                if self._sources == (ALL_APPS,):
                    _default_sink(document)
                else:
                    for identity in self._sources:
                        _selected(document, identity, True)
            except ValueError:
                if automatic_role is None:
                    raise
                capture = False
            mic_outputs = self.enumerate_mic_outputs(document)
            try:
                _default_source(document)
                has_mic = True
            except ValueError:
                has_mic = False
        except (OSError, ValueError, subprocess.SubprocessError):
            state = dict(capture_available=False, playback_available=False,
                         permission='unavailable', route=None, outputs=(),
                         mic_capture_available=False, mic_playback_available=False,
                         mic_permission='unavailable', mic_outputs=())
            if flatpak_blocked:
                state['pipewire_flatpak_blocked'] = True
            if automatic_role is not None:
                directions = ('receive', 'mic_send') if automatic_role == 'controller' else ('send', 'mic_receive')
                state.update(pipewire_problem=problem or 'graph',
                             pipewire_package='flatpak' if is_flatpak() else 'system',
                             automatic_blockers=dict.fromkeys(directions, 'pipewire_access'))
            return state
        ready = self.request_permission() == 'ready'
        state = dict(capture_available=ready and capture, playback_available=ready and bool(outputs),
                    permission='ready' if ready else 'unavailable',
                    route=(self._sources, tuple(item['id'] for item in outputs)), outputs=outputs,
                    mic_capture_available=ready and has_mic,
                    mic_playback_available=ready and bool(mic_outputs),
                    mic_permission='ready' if ready and has_mic else 'unavailable',
                    mic_outputs=mic_outputs,
                    mic_inputs=[dict(id=_identity(props), name=props.get('node.description') or props['node.name'],
                                     available=True)
                                for props in _nodes(document).values()
                                if props.get('media.class') == 'Audio/Source'
                                and _identity(props) and _physical_node(document, props)],
                    supports_duplex_all_apps=feature_flags.AUDIO_SWITCH_ENABLED and ready,
                    supports_per_app_routing=feature_flags.audio_mixer_enabled() and ready,
                    supports_per_app_remote_only=feature_flags.audio_mixer_enabled() and ready,
                    supports_other_apps_exclusion=feature_flags.audio_mixer_enabled() and ready)
        if feature_flags.audio_local_level_enabled():
            # Without the tools this computer can still forward apps. It just cannot quieten them here.
            local = ready and self._supports_local_level()
            state.update(supports_per_app_remote_only=local, supports_local_level=local)
        if automatic_role == 'controller':
            state.update(default_output=self._automatic_default(document),
                         default_mic=self._automatic_default(document, mic=True))
        elif automatic_role == 'controlled':
            monitor = self._automatic_default(document)
            safe_monitor = self._automatic_default(document, monitor=True)
            state.update(virtual_mic_output=VIRTUAL_MIC_ID if ready else '',
                         virtual_mic_input_name=VIRTUAL_MIC_NAME,
                         sound_capture_endpoint=safe_monitor,
                         automatic_capture_available=ready)
            if monitor and not safe_monitor:
                state['automatic_blockers'] = {'send': 'unsafe_sound_capture'}
        return state

    def snapshot_automatic(self, role):
        return self.snapshot(automatic_role=role)

    def control_speaker_mute(self):
        return self._local_mute_factory()

    def retry_automatic_discovery(self):
        with self._lock:
            self._monitor_retry_at = 0.
            self._monitor_failures = 0

    @staticmethod
    def _automatic_default(document, *, mic=False, monitor=False):
        try:
            number, props = _physical_default(document, mic=mic)
        except ValueError:
            return ''
        return '' if monitor and _monitor_has_feedback(document, number) else _identity(props)

    def _start(self, identity, capture, *, monitor=False, mic=False, on_close=None, automatic=False, selected=False):
        document = self._document()
        number, target = _selected(document, identity, capture, monitor=monitor, mic=mic)
        if monitor and _monitor_has_feedback(document, number):
            raise ValueError('Beamer playback feeds the PipeWire sink monitor')
        if automatic and (not _physical_node(document, target)
                          or not selected and identity != self._automatic_default(document, mic=mic, monitor=monitor)):
            raise ValueError('The PipeWire capture endpoint changed')
        name = 'beamer.audio.' + uuid.uuid4().hex
        properties = json.dumps({'node.name': name, 'node.dont-fallback': True,
                                 'node.dont-reconnect': True, 'stream.capture.sink': bool(monitor)})
        command = ['pw-record' if capture else 'pw-play', '--target', str(target['object.serial']),
                   '--properties', properties, '--latency=480', *_raw_options(), '--rate=48000', '--channels=2',
                   '--format=s16', '-']
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL if capture else subprocess.PIPE,
                                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        monitor_proc = None
        if self._graph_provider:
            def validate():
                return verify_graph(self._document(), name, identity, capture, monitor=monitor, mic=mic,
                                    automatic=automatic, selected=selected)
        else:
            try:
                graph_process = subprocess.Popen(['pw-dump', '--monitor', '--no-colors'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                monitor_proc = GraphMonitor(graph_process, lambda document: verify_graph(
                    document, name, identity, capture, monitor=monitor, mic=mic, automatic=automatic, selected=selected))
                validate = monitor_proc.validate
            except BaseException:
                _stop_process(process)
                (process.stdout if capture else process.stdin).close()
                raise

        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and process.poll() is None:
                if validate():
                    return PipeWorker(process, capture=capture, validate=validate,
                                      on_device_lost=self.on_device_lost,
                                      close_graph=monitor_proc.close if monitor_proc else None,
                                      on_close=on_close)
                time.sleep(.025)
            raise RuntimeError('PipeWire did not link to the selected audio node')
        except BaseException:
            _stop_process(process)
            pipe = process.stdout if capture else process.stdin
            pipe.close()
            if monitor_proc:
                monitor_proc.close()
            raise

    def capture(self, source_nodes, *, mute_local_speaker=False):
        self.set_sources(source_nodes)
        if not self._sources:
            raise ValueError('Choose at least one playback application node')
        mute_guard = self._local_mute_factory() if mute_local_speaker else None
        if mute_guard is not None:
            mute_guard.acquire()
        workers = []
        try:
            if self._sources == (ALL_APPS,):
                _, sink_props = _default_sink(self._document())
                sink_id = _identity(sink_props)
                return self._start(sink_id, True, monitor=True,
                                   on_close=mute_guard.restore if mute_guard else None)
            if len(self._sources) == 1:
                return self._start(self._sources[0], True,
                                   on_close=mute_guard.restore if mute_guard else None)
            for identity in self._sources:
                workers.append(self._start(identity, True))
        except BaseException:
            for worker in workers:
                worker.close()
            if mute_guard is not None:
                mute_guard.restore()
            raise
        return MixedCapture(workers, on_close=mute_guard.restore if mute_guard else None)

    def capture_mic(self):
        _, source_props = _default_source(self._document())
        source_id = _identity(source_props)
        return self._start(source_id, True, mic=True)

    def capture_automatic(self, endpoint, *, mute_local_speaker=False):
        mute_guard = self._local_mute_factory() if mute_local_speaker else None
        if mute_guard is not None:
            mute_guard.acquire()
        try:
            return self._start(endpoint, True, monitor=True, automatic=True,
                               on_close=mute_guard.restore if mute_guard else None)
        except BaseException:
            if mute_guard is not None:
                mute_guard.restore()
            raise

    def capture_approved_app(self, nodes, _endpoint):
        return self.capture(nodes)

    def capture_program(self, nodes, *, mute_local=False, local_level=0):
        """Capture one programme's PipeWire stream nodes independently."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        clean = tuple(dict.fromkeys(nodes))[:MAX_PROGRAMME_STREAMS]
        if not clean:
            raise ValueError('Choose at least one PipeWire playback node')
        workers = []
        # Move the app first, so the capture only ever links to a stream that has settled.
        route = ((self._local_route_factory or _LinuxLocalRoute)(self._document, clean, local_level)
                 if mute_local and self._supports_local_level() else None)
        try:
            for identity in clean:
                workers.append(self._start(identity, True))
        except BaseException:
            for worker in workers:
                worker.close()
            if route is not None:
                route.close()
            raise
        capture = workers[0] if len(workers) == 1 else MixedCapture(workers)
        return _LocalRouteCapture(capture, route) if route is not None else capture

    def capture_other_apps(self, excluded_nodes=(), *, mute_local=False):
        """Capture eligible non-Beamer stream nodes excluding overridden programmes (feedback-safe)."""
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio capture is disabled')
        document = self._document()
        excluded = set(excluded_nodes)
        eligible = []
        for props in _nodes(document).values():
            if not _capture_node(props):
                continue
            identity = _identity(props)
            if identity and identity not in excluded:
                eligible.append(identity)
        if not eligible:
            raise ValueError('No eligible other-app PipeWire streams are playing')
        return self.capture_program(eligible[:MAX_SOURCES], mute_local=mute_local)

    def capture_automatic_mic(self, endpoint, *, selected=False):
        return self._start(endpoint, True, mic=True, automatic=True, selected=selected)

    def playback(self, output_id):
        return self._start(output_id, False)

    def playback_mic(self, output_id):
        if output_id != VIRTUAL_MIC_ID:
            return self._start(output_id, False)
        name = 'beamer.audio.mic.' + uuid.uuid4().hex
        properties = json.dumps({
            'node.name': name,
            'node.description': VIRTUAL_MIC_NAME,
            'node.always-process': True,
            'media.class': 'Audio/Source/Virtual',
            'audio.position': 'FL,FR',
            'node.dont-fallback': True,
            'node.dont-reconnect': True,
        })
        command = ['pw-play', '--target', '0', '--properties', properties, '--latency=480',
                   *_raw_options(), '--rate=48000', '--channels=2', '--format=s16', '-']
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        monitor_proc = None
        if self._graph_provider:
            def validate():
                return verify_virtual_mic_graph(self._document(), name)
        else:
            try:
                graph_process = subprocess.Popen(['pw-dump', '--monitor', '--no-colors'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                monitor_proc = GraphMonitor(graph_process,
                                            lambda document: verify_virtual_mic_graph(document, name))
                validate = monitor_proc.validate
            except BaseException:
                _stop_process(process)
                process.stdin.close()
                raise
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and process.poll() is None:
                if validate():
                    return PipeWorker(process, capture=False, validate=validate,
                                      on_device_lost=self.on_device_lost,
                                      close_graph=monitor_proc.close if monitor_proc else None)
                time.sleep(.025)
            raise RuntimeError('PipeWire did not publish the virtual microphone node')
        except BaseException:
            _stop_process(process)
            process.stdin.close()
            if monitor_proc:
                monitor_proc.close()
            raise

    def close(self):
        with self._lock:
            self._closed = True
            if self._graph_monitor is not None:
                self._graph_monitor.close()
