"""View-only app windows over a directly paired desktop's encrypted session.

One pull permits one bounded JPEG. Nothing persists a grant, captures a display,
or resumes a stream when the connection changes.
"""
import base64
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import feature_flags, protocol
from .beam_consent import ReceiverConfirmation
from .portal_wire import _jpeg_dimensions

CAPABILITY = 'app_beam_v1'
MESSAGE = 'app_beam'
DESKTOPS = frozenset(('macos', 'windows', 'linux'))
QUALITIES = {'low': (480, 300, 2), 'balanced': (960, 600, 5)}
MAX_BYTES = 46 * 1024


def capabilities(caps, platform, *, enabled):
    result = [cap for cap in caps if cap != CAPABILITY]
    return protocol.offer_capability(result, CAPABILITY) if enabled and platform in DESKTOPS else result


def message(kind, stream, **data):
    return {'type': MESSAGE, 'data': dict(kind=kind, stream=stream, **data)}


def dimensions(data):
    if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
        return None
    try:
        size = _jpeg_dimensions(data)
        if size and 0 < size[0] <= 960 and 0 < size[1] <= 600:
            return size
    except (ValueError, IndexError):
        pass
    return None


def read(value):
    if (not isinstance(value, dict) or getattr(value, 'malformed', False)
            or set(value) != {'type', 'data'} or value.get('type') != MESSAGE):
        return None
    data = value['data']
    if not isinstance(data, dict):
        return None
    kind = data.get('kind')
    fields = {'offer': {'label', 'quality'}, 'accept': set(), 'stop': set(),
              'pull': set(), 'frame': {'image', 'serial', 'width', 'height'}}.get(kind) if isinstance(kind, str) else None
    if (fields is None or set(data) != fields | {'kind', 'stream'}
            or not isinstance(data['stream'], str)
            or re.fullmatch('[0-9a-f]{32}', data['stream']) is None):
        return None
    if kind == 'offer':
        if (not isinstance(data['label'], str) or not 0 < len(data['label']) <= 160
                or any(ord(c) < 32 or ord(c) == 127 for c in data['label'])
                or not isinstance(data['quality'], str) or data['quality'] not in QUALITIES):
            return None
    if kind == 'frame':
        if (any(type(data[key]) is not int for key in ('serial', 'width', 'height'))
                or not 1 <= data['serial'] < 2**53
                or not isinstance(data['image'], str) or len(data['image']) > 4 * ((MAX_BYTES + 2) // 3)):
            return None
        try:
            raw = base64.b64decode(data['image'], validate=True)
        except (ValueError, TypeError):
            return None
        if dimensions(raw) != (data['width'], data['height']):
            return None
    return value


class Service:
    def __init__(self, capture, *, allowed, safe, enabled=None, clock=time.monotonic):
        self.enabled = feature_flags.APP_BEAM_ENABLED if enabled is None else enabled is True
        self.capture, self.allowed, self.safe, self.clock = capture, allowed, safe, clock
        self._lock = threading.RLock()
        self._links = {}
        self._active = None
        self._incoming = None
        self._choose = None
        self._image = None
        self._closed = False
        self._busy = False
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='AppBeam')
        self._cancel = threading.Event()
        self._confirmation = ReceiverConfirmation(self._present, self._dismiss)

    def _present(self, record, choose):
        with self._lock:
            if self._active is not None and record['stream'] == self._active['stream']:
                self._incoming = dict(record, expires_at=self._confirmation.deadline)
                self._choose = choose
            else:
                choose(False)

    def _dismiss(self, closed):
        with self._lock:
            self._incoming = self._choose = None
        closed()

    def decide(self, approved):
        with self._lock:
            if self._choose is not None:
                self._choose(approved is True and self.safe())

    def attach(self, key, peer, caps, post):
        with self._lock:
            if self.enabled and not self._closed and CAPABILITY in caps and self.allowed(peer):
                self._links[key] = dict(peer=peer, post=post)

    def detach(self, key):
        with self._lock:
            if self._active is not None and self._active['key'] == key:
                self.stop()
            self._links.pop(key, None)

    def _ready(self, key):
        try:
            return (self.enabled and not self._closed and key in self._links
                    and self.allowed(self._links[key]['peer']) and self.safe())
        except Exception:
            return False

    def offer(self, key, window, label, quality):
        with self._lock:
            offer = message('offer', secrets.token_hex(16), label=label, quality=quality)
            if (not self._ready(key) or self._active is not None or not read(offer)
                    or not isinstance(window, str) or not window):
                return False
            self._active = dict(key=key, stream=offer['data']['stream'], label=label, quality=quality,
                                window=window, state='offering', deadline=self.clock()+30,
                                serial=0, pull=False, last=0)
            if not self._post('offer', label=label, quality=quality):
                self.stop()
                return False
            return True

    def _post(self, kind, **data):
        active = self._active
        if active and kind != 'stop' and self.clock() >= active['deadline']:
            return False
        return bool(active and active['key'] in self._links and
                    self._links[active['key']]['post'](message(kind, active['stream'], **data)))

    def may_send(self, key, value):
        clean = read(value)
        with self._lock:
            active = self._active
            if clean is None or not self.enabled or self._closed or key not in self._links:
                return False
            if clean['data']['kind'] == 'stop':
                return True
            if clean['data']['kind'] == 'frame':
                try:
                    if self.capture.available() is not True:
                        return False
                except Exception:
                    return False
            return bool(active and active['key'] == key and self._ready(key)
                        and clean['data']['stream'] == active['stream']
                        and self.clock() < active['deadline']
                        and (clean['data']['kind'] != 'frame' or active['state'] == 'sending'))

    def handle(self, key, value):
        clean = read(value)
        with self._lock:
            if clean is None or not self._ready(key):
                return False
            data = clean['data']
            if data['kind'] == 'offer':
                if self._active is not None or self._confirmation.pending:
                    return False
                self._cancel = threading.Event()
                self._active = dict(key=key, stream=data['stream'], label=data['label'],
                    quality=data['quality'], state='pending', deadline=self.clock()+30, serial=0,
                    pull=False, last=0)
                threading.Thread(target=self._approve, args=(self._active, self._cancel),
                                 name='AppBeam-consent', daemon=True).start()
                return True
            active = self._active
            if active is None or key != active['key'] or data['stream'] != active['stream']:
                return False
            if self.clock() >= active['deadline']:
                self.stop()
                return False
            if data['kind'] == 'stop':
                self.stop(notify=False)
            elif data['kind'] == 'accept' and active['state'] == 'offering':
                active.update(state='sending', deadline=self.clock()+5)
            elif data['kind'] == 'pull' and active['state'] == 'sending':
                active.update(pull=True, deadline=self.clock()+5)
            elif data['kind'] == 'frame' and active['state'] == 'viewing' and active['pull']:
                if data['serial'] <= active['serial']:
                    return False
                width, height, _fps = QUALITIES[active['quality']]
                if data['width'] > width or data['height'] > height:
                    return False
                self._image = base64.b64decode(data['image'])
                active.update(pull=False, serial=data['serial'], deadline=self.clock()+5)
            else:
                return False
            return True

    def _approve(self, active, cancel):
        outcome = self._confirmation.wait(
            dict(stream=active['stream'], label=active['label'], peer=self._links.get(active['key'], {}).get('peer', '')),
            cancel, lambda: self._active is active and self._ready(active['key']))
        with self._lock:
            if self._active is not active:
                return
            if outcome == 'success' and self._ready(active['key']) and self.clock() < active['deadline']:
                active.update(state='viewing', deadline=self.clock()+5)
                if not self._post('accept'):
                    self.stop()
            else:
                self.stop()

    def tick(self):
        with self._lock:
            active = self._active
            if active is None:
                return
            now = self.clock()
            if not self._ready(active['key']) or now >= active['deadline']:
                self.stop()
                return
            if now - active['last'] < 1 / QUALITIES[active['quality']][2]:
                return
            if active['state'] == 'viewing' and not active['pull']:
                active.update(pull=True, last=now)
                if not self._post('pull'):
                    self.stop()
            elif active['state'] == 'sending' and active['pull'] and not self._busy:
                self._busy = True
                active.update(pull=False, last=now)
                self._pool.submit(self._capture, active)

    def _capture(self, active):
        try:
            raw = self.capture.capture(active['window'], active['quality'])
            size = dimensions(raw)
            with self._lock:
                if self._active is not active or not self._ready(active['key']):
                    return
                if size is None:
                    self.stop()
                    return
                active['serial'] += 1
                if not self._post('frame', serial=active['serial'], width=size[0], height=size[1],
                                  image=base64.b64encode(raw).decode('ascii')):
                    self.stop()
        except Exception:
            with self._lock:
                if self._active is active:
                    self.stop()
        finally:
            with self._lock:
                self._busy = False

    def stop(self, *, notify=True):
        with self._lock:
            if notify and self._active is not None:
                self._post('stop')
            self._active = self._incoming = self._choose = self._image = None
            self._cancel.set()
            self._confirmation.cancel()
            stop_capture = getattr(self.capture, 'stop', None)
            if stop_capture is not None:
                stop_capture()

    def snapshot(self):
        with self._lock:
            active = self._active or {}
            return dict(state=active.get('state', 'idle'), label=active.get('label', ''),
                        incoming=dict(self._incoming) if self._incoming else None,
                        image=self._image, links=[(key, item['peer']) for key, item in self._links.items()
                                                if self._ready(key)])

    def close(self):
        self.stop()
        with self._lock:
            self._closed = True
            self._links.clear()
        self._pool.shutdown(wait=True, cancel_futures=True)
