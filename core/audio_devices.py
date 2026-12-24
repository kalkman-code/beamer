"""An adapter-owned device notification pipe; adapters bound retries after failure."""

import json
import subprocess
import threading

OUTPUT_MONITOR_RETRY_SECONDS = 30.0


def default_endpoint(devices, *, allowed):
    defaults = [row for row in devices if row.get('available') is True and row.get('default') is True]
    if len(defaults) == 1 and allowed(defaults[0]):
        return defaults[0]['id']
    return ''


def without_frames(error):
    seen = set()
    chain = [error]
    while chain:
        item = chain.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        item.__traceback__ = None
        chain += (item.__cause__, item.__context__)
    return error


def _pipewire_name(ident):
    prefix, _, rest = str(ident).partition(':')
    serial, _, name = rest.partition(':')
    return name if prefix == 'pipewire' and serial.isdigit() else ''


def same_device(first, second):
    name = _pipewire_name(first)
    return first == second or bool(name) and name == _pipewire_name(second)


def current_device(chosen, rows):
    idents = [row['id'] for row in rows or () if isinstance(row, dict) and row.get('id')
              and row.get('available') is True]
    if chosen in idents:
        return chosen
    name = _pipewire_name(chosen)
    matches = [ident for ident in idents if name and _pipewire_name(ident) == name]
    return matches[0] if len(matches) == 1 else ''


def output_list(values):
    if not isinstance(values, list) or len(values) > 256:
        raise ValueError('Invalid audio output list')
    outputs, seen = [], set()
    for value in values:
        if not isinstance(value, dict) or value.get('available') is not True:
            raise ValueError('Invalid audio output')
        ident, name = value.get('id'), value.get('name')
        if (not isinstance(ident, str) or not 0 < len(ident) <= 512
                or any(ord(char) < 32 for char in ident) or ident in seen
                or not isinstance(name, str) or not 0 < len(name) <= 512):
            raise ValueError('Invalid audio output identity')
        seen.add(ident)
        row = dict(id=ident, name=name, available=True)
        if 'input_streams' in value:
            streams = value['input_streams']
            row['input_streams'] = streams if type(streams) is int and -1 <= streams <= 256 else -1
        if 'default' in value:
            row['default'] = value['default'] is True
        if 'virtual' in value:
            row['virtual'] = value['virtual'] is True
        for key in ('interface_name', 'container_id'):
            text = value.get(key)
            if isinstance(text, str) and 0 < len(text) <= 512:
                row[key] = text
        outputs.append(row)
    return outputs


class OutputMonitor:
    def __init__(self, command, *, on_change=None, **options):
        self._lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._ready = threading.Event()
        self._outputs = []
        self._inputs = []
        self._closed = False
        self.on_change = on_change
        self.error = ''
        self.process = None
        self.thread = None
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, **options)
        except OSError as error:
            self.error = str(error)
            self._ready.set()
            return
        self.thread = threading.Thread(target=self._read, name='audio-output-devices', daemon=True)
        try:
            self.thread.start()
        except RuntimeError as error:
            self.error = str(error)
            self.close()

    def _publish(self, outputs, inputs=()):
        with self._lock:
            changed = outputs != self._outputs or inputs != self._inputs
            self._outputs = outputs
            self._inputs = inputs
        self._ready.set()
        if changed and self.on_change is not None:
            self.on_change()

    def _read(self):
        try:
            while not self._closed:
                line = self.process.stdout.readline(4 * 1024 * 1024 + 1)
                if not line:
                    raise OSError('Audio output monitor disconnected')
                if len(line) > 4 * 1024 * 1024 or not line.endswith(b'\n'):
                    raise ValueError('Oversized or incomplete audio output list')
                values = json.loads(line)
                if isinstance(values, dict):
                    self._publish(output_list(values.get('outputs')), output_list(values.get('inputs')))
                else:
                    # An older helper publishes render endpoints only.
                    self._publish(output_list(values))
        except (OSError, ValueError) as error:
            if not self._closed:
                self.error = str(error)
        finally:
            self._publish([])

    def snapshot(self):
        return self.device_snapshot()[0]

    def device_snapshot(self):
        if not self._ready.wait(2):
            self.error = 'Audio output monitor startup timed out'
            self.close()
        with self._lock:
            alive = self.process is not None and self.process.poll() is None
            if self._closed or not alive:
                return [], []
            return [dict(row) for row in self._outputs], [dict(row) for row in self._inputs]

    @property
    def failed(self):
        return bool(self.error) or self._closed or self.process is None or self.process.poll() is not None

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if self.process is not None:
                # This Popen owns the child. EOF lets native listeners unregister before exit.
                self.process.stdin.close()
                try:
                    self.process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=.5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=.5)
                if self.thread.ident is not None and self.thread is not threading.current_thread():
                    self.thread.join(.5)
                self.process.stdout.close()
            self._publish([])
