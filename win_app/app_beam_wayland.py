"""One explicitly chosen WINDOW stream. Monitor capture and restored consent are forbidden."""

import os
import secrets
import threading

from core.app_beam import QUALITIES
from core.i18n import N_, tr
from portal import JeepneyBus, Portal, PROPERTIES, SESSION, plain, unvariant
from portal_screencast import PipeWireConsumer, SCREENCAST


class WindowPortalCapture:
    requires_consent = True
    reason = N_('Choose an app window in the desktop sharing chooser.')
    _source_type = 2
    _qualities = QUALITIES

    def __init__(self, *, connect=None, consumer=None, safety=None):
        self._connect = connect or (lambda stopping: Portal(JeepneyBus(), stopping))
        self._consumer = consumer
        if safety is None:
            from portal_capture_qt import desktop_safe
            safety = desktop_safe
        self._safety = safety
        self._lock = threading.RLock()
        self._io = threading.Lock()
        self._closed = False
        self._cancel = threading.Event()
        self._portal = self._session = self._fd = self._stream = self._key = None

    def available(self):
        return not self._closed

    def _safe(self):
        try:
            return not self._closed and self._safety() is True
        except Exception:
            return False

    def prepare_selection(self):
        with self._lock:
            self.stop()
            self._cancel = threading.Event()
            if self._closed:
                self._cancel.set()
            return self._cancel

    def windows(self, selection=None):
        cancel = selection if selection is not None else self.prepare_selection()
        with self._io:
            portal = None
            try:
                if cancel.is_set():
                    return []
                if not self._safe():
                    self.reason = N_('Unlock this computer, then refresh.')
                    return []
                if cancel.is_set():
                    return []
                if self._consumer is None:
                    self._consumer = PipeWireConsumer()
                if cancel.is_set():
                    return []
                portal = self._connect(cancel.is_set)
                with self._lock:
                    if cancel.is_set() or self._closed:
                        portal.close()
                        return []
                    self._portal = portal
                # v3 identifies the returned source; never accept an untyped stream.
                version = portal.version(SCREENCAST)
                sources = unvariant(portal.call(PROPERTIES, 'Get', 'ss',
                                               (SCREENCAST, 'AvailableSourceTypes'))[0])
                if version < 3 or type(sources) is not int or not sources & self._source_type:
                    raise ValueError('Window sharing unavailable')
                session_token = portal.token()
                created = portal.request(SCREENCAST, 'CreateSession', 'a{sv}', lambda token: ({
                    'handle_token': ('s', token), 'session_handle_token': ('s', session_token)},))
                session = created['session_handle']
                if not isinstance(session, str) or not session.startswith('/'):
                    raise ValueError('Invalid session')
                options = {'types': ('u', self._source_type), 'multiple': ('b', False), 'cursor_mode': ('u', 1)}
                if version >= 4:
                    options['persist_mode'] = ('u', 0)
                portal.request(SCREENCAST, 'SelectSources', 'oa{sv}', lambda token: (
                    session, dict(options, handle_token=('s', token))), session=session)
                started = portal.request(SCREENCAST, 'Start', 'osa{sv}', lambda token: (
                    session, '', {'handle_token': ('s', token)}), session=session)
                streams = started.get('streams')
                if not isinstance(streams, (list, tuple)) or len(streams) != 1:
                    raise ValueError('Choose exactly one app window')
                node, properties = streams[0]
                properties = plain(properties)
                if (type(node) is not int or not 0 < node < 2**32 or not isinstance(properties, dict)
                        or type(properties.get('source_type')) is not int
                        or properties['source_type'] != self._source_type):
                    raise ValueError('Not a window stream')
                size = properties.get('size')
                if size is not None and (not isinstance(size, (tuple, list)) or len(size) != 2
                        or any(type(v) is not int or not 0 < v <= 16384 for v in size)):
                    raise ValueError('Invalid window size')
                with self._lock:
                    if cancel.is_set() or not self._safe():
                        raise ValueError('Selection cancelled')
                    self._fd = portal.call(SCREENCAST, 'OpenPipeWireRemote', 'oa{sv}', (session, {}))[0]
                    if type(self._fd) is not int or self._fd < 0:
                        self._fd = None
                        raise ValueError('Missing PipeWire remote')
                    self._session, self._stream = session, (node, properties)
                    self._key = secrets.token_hex(16)
                    self.reason = N_('Choose an app window to share.')
                    return [(self._key, tr('Selected app window'))]
            except Exception:
                self.reason = N_('Window sharing is unavailable or was cancelled. Refresh windows to choose again.')
                with self._lock:
                    if self._cancel is cancel:
                        self.stop()
                if portal is not None:
                    portal.close()
                return []

    def capture(self, window, quality):
        if quality not in self._qualities:
            return None
        return self._capture(window, quality)

    def _capture(self, window, quality):
        with self._io:
            fd = None
            try:
                with self._lock:
                    if not self._portal or window != self._key:
                        return None
                    portal, session, stream, cancel = self._portal, self._session, self._stream, self._cancel
                    if not self._safe() or any(path == session and interface == SESSION and member == 'Closed'
                            for path, interface, member, _ in portal.signals(0)):
                        self.stop()
                        return None
                    # A PipeWire remote socket has one protocol conversation. Reopen for each
                    # fresh pipeline; duplicating an already consumed socket cannot reconnect it.
                    fd, self._fd = self._fd, None
                    if fd is None:
                        fd = portal.call(SCREENCAST, 'OpenPipeWireRemote', 'oa{sv}', (session, {}))[0]
                    if type(fd) is not int or fd < 0:
                        fd = None
                        raise ValueError('Missing PipeWire remote')
                raw = self._consume(fd, stream, quality)
                with self._lock:
                    if cancel.is_set() or window != self._key or not self._safe():
                        return None
                    if any(path == session and interface == SESSION and member == 'Closed'
                           for path, interface, member, _ in portal.signals(0)):
                        self.stop()
                        return None
                    return raw
            except Exception:
                self.stop()
                return None
            finally:
                if fd is not None:
                    os.close(fd)

    def _consume(self, fd, stream, quality):
        return self._consumer.capture_window(fd, stream, quality)

    def stop(self):
        with self._lock:
            self._cancel.set()
            portal, fd = self._portal, self._fd
            self._portal = self._session = self._fd = self._stream = self._key = None
        if portal is not None:
            try:
                # Wake a pending chooser before closing its dedicated connection.
                abort = getattr(getattr(portal, 'bus', None), 'abort', None)
                if abort is not None:
                    abort()
                portal.close()
            except Exception:
                pass
        if fd is not None:
            os.close(fd)

    def close(self):
        self._closed = True
        self.stop()
