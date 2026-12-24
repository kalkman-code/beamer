
import logging
import re
import threading
import time
import uuid

LOGGER = logging.getLogger(__name__)
MAX_SAVED = 32
MAX_ID = 512
RETRY_SECONDS = 5.
MAX_RETRY_SECONDS = 300.


def speaker_mute_store(settings_path, vault=None):
    from pathlib import Path

    from core.group_store import GroupStore, PortableGroupStore

    path = Path(settings_path)
    journal = path.with_name(path.name + '.speaker-mutes.json')
    return GroupStore(journal) if vault is None else PortableGroupStore(journal, vault, 'speaker-mutes')


def _saved(value):
    devices = value.get('devices') if isinstance(value, dict) else None
    if not isinstance(devices, dict):
        return {}
    return {device: float(level) for device, level in devices.items()
            if device and len(device) <= MAX_ID and all(ord(char) >= 32 for char in device)
            and type(level) in (int, float) and 0 <= level <= 100}


def _saved_marks(value, devices):
    marks = value.get('marks') if isinstance(value, dict) else None
    if not isinstance(marks, dict):
        return {}
    return {device: mark for device, mark in marks.items()
            if device in devices and isinstance(mark, str) and re.fullmatch(r'[0-9a-f]{32}', mark)}


class SpeakerMutes:
    def __init__(self, store=None, *, clock=time.monotonic):
        self._store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._undoing = threading.Lock()
        self._held = set()
        self._retries = {}
        self._pending = {}
        self._marks = {}
        self._present = None
        if store is not None:
            try:
                value = store.load()
                self._pending = _saved(value)
                self._marks = _saved_marks(value, self._pending)
            except (OSError, ValueError):
                LOGGER.warning('Could not read the speaker mutes left to undo', exc_info=True)
            else:
                self._clear_stray_marks()

    def _mark_path(self, mark):
        return self._store.path.with_name(f'{self._store.path.name}.{mark}.mark')

    def _clear_stray_marks(self):
        kept = {self._mark_path(mark).name for mark in self._marks.values()}
        name = re.compile(re.escape(self._store.path.name) + r'\.[0-9a-f]{32}\.mark')
        try:
            for path in list(self._store.path.parent.iterdir()):
                if name.fullmatch(path.name) and path.name not in kept:
                    path.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning('Could not clear old speaker mute marks', exc_info=True)

    def new_mark(self):
        if self._store is None:
            return None
        mark = uuid.uuid4().hex
        try:
            self._mark_path(mark).touch(exist_ok=False)
        except OSError:
            LOGGER.warning('Could not mark a speaker mute', exc_info=True)
            return None
        return mark

    def mark_file(self, mark):
        return str(self._mark_path(mark).absolute())

    def drop_mark(self, mark):
        if mark is not None:
            try:
                self._mark_path(mark).unlink(missing_ok=True)
            except OSError:
                LOGGER.warning('Could not clear a speaker mute mark', exc_info=True)

    def _forget(self, device):
        self.drop_mark(self._marks.pop(device, None))
        return self._pending.pop(device, None) is not None

    def _already_undone(self, device):
        mark = self._marks.get(device)
        if mark is None:
            return False
        try:
            path = self._mark_path(mark)
            return path.parent.is_dir() and not path.exists()
        except OSError:
            return False

    def _save(self):
        if self._store is None:
            return
        try:
            self._store.save({'devices': dict(self._pending)} | ({'marks': dict(self._marks)} if self._marks else {}))
        except (OSError, ValueError):
            LOGGER.warning('Could not save the speaker mutes left to undo', exc_info=True)

    def hold(self, device, level, mark=None):
        with self._lock:
            self._forget(device)
            while len(self._pending) >= MAX_SAVED:
                self._forget(next(iter(self._pending)))
            self._pending[device] = level
            if mark is not None:
                self._marks[device] = mark
            self._held.add(device)
            self._retries.pop(device, None)
            self._save()

    def release(self, device, undone):
        with self._lock:
            self._held.discard(device)
            if undone and self._forget(device):
                self._save()

    def undo(self, undo, *, now=False):
        with self._undoing:
            moment = self._clock()
            with self._lock:
                due = [(device, level) for device, level in self._pending.items()
                       if (self._present is None or device in self._present) and device not in self._held
                       and (now or moment >= self._retries.get(device, (0., 0))[0])]
            for device, level in due:
                with self._lock:
                    undone = self._already_undone(device)
                undone = undone or undo(device, level)
                with self._lock:
                    if undone:
                        self._retries.pop(device, None)
                    else:
                        attempts = self._retries.get(device, (0., 0))[1]
                        self._retries[device] = (
                            moment + min(MAX_RETRY_SECONDS, RETRY_SECONDS * 2 ** min(attempts, 8)), attempts + 1)
                    if undone and device not in self._held and self._forget(device):
                        self._save()

    def devices_changed(self, present, undo):
        present = frozenset(present)
        with self._lock:
            self._present = present
            for device in self._retries.keys() - present:
                del self._retries[device]
            moment = self._clock()
            due = any(device in present and device not in self._held
                      and moment >= self._retries.get(device, (0., 0))[0] for device in self._pending)
        if not due or self._undoing.locked():
            return None
        thread = threading.Thread(target=self.undo, args=(undo,), name='beamer-speaker-mute-undo', daemon=True)
        thread.start()
        return thread
