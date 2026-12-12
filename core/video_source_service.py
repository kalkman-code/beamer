"""Locally approved encoded display source on an admitted video-v1 connection.

The native source owns display identity, permission, protection checks and H.264
validation. Installing this service never grants capture or advertises video-v1.
Its owner calls tick at least every 50 ms, with packet-cadence ticks while sending.
"""

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from core import video_contract as contract
from core import screen_view_request
from core.video_congestion import VideoBudget, VideoSender
from core.video_wire import MAX_FRAME

REQUEST_SECONDS = 30.0


class VideoSourceService:
    def __init__(self, source, *, local_approval, safe, indicator,
                 clock=time.monotonic, socket_factory=socket.socket, background=False,
                 available=lambda: True, lock=None,
                 export_still=None, export_allowed=None, ink_enabled=False):
        self.source, self.local_approval = source, local_approval
        self.safe, self.indicator, self.clock = safe, indicator, clock
        self.available = available
        self.export_still, self.export_allowed = export_still, export_allowed
        self._ink_enabled = ink_enabled is True
        self._socket_factory = socket_factory
        self._lock = lock if lock is not None else threading.RLock()
        self._links, self._active = {}, None
        self._request = None
        self._last_request_result = None
        self._last_stop = None
        self._budget = VideoBudget()
        self._closed = False
        self._starting = None
        self._native = ThreadPoolExecutor(max_workers=1, thread_name_prefix='Beamer-video-source')
        self._wake, self._ending = threading.Event(), threading.Event()
        self._worker = None
        if background:
            self._worker = threading.Thread(target=self._run, name='Beamer-video-send', daemon=True)
            self._worker.start()

    def _run(self):
        while not self._ending.is_set():
            self._wake.wait()
            while not self._ending.is_set():
                self._wake.clear()
                with self._lock:
                    active = self._active is not None
                    request = self._request
                    wait = max(0.0, request['expires'] - self.clock()) if request is not None else None
                if not active and request is None:
                    break
                self.tick()
                if active:
                    self._ending.wait(.005)
                else:
                    self._wake.wait(wait)

    def attach(self, key, session, peer_id, peer_host, peer_caps, post, *, allowed=lambda: True):
        if contract.CAPABILITY not in peer_caps or self._closed:
            return False
        video = session.video_session(list(peer_caps), list(peer_caps), clock=self.clock)
        with self._lock:
            if key in self._links:
                self.detach(key)
            self._links[key] = dict(session=video, peer=peer_id, host=peer_host, post=post,
                                   caps=frozenset(peer_caps), allowed=allowed, parent=session)
        return True

    def detach(self, key):
        with self._lock:
            if self._request is not None and self._request['key'] == key:
                self._request = None
            active = self._active
            if active is not None and active['key'] == key:
                self.stop(notify=False)
            self._links.pop(key, None)
            if self._last_stop is not None and self._last_stop[0] == key:
                self._last_stop = None

    def may_send(self, key, message):
        if screen_view_request.valid_result(message):
            with self._lock:
                return self._last_request_result == (key, message)
        try:
            message = contract.validate(message)
        except (TypeError, ValueError):
            return False
        with self._lock:
            if key not in self._links:
                return False
            if self._last_stop == (key, message):
                return True
            active = self._active
            if active is None or active['key'] != key or not self._safe():
                return False
            if message['type'] == 'video_offer':
                return message == active['offer']
            return bool(message['type'] == 'video_state' and message['safe'] is True
                and message['serial'] <= active['serial'] and active['channel'] is not None
                and all(message[field] == active['offer'][field] for field in contract.COMMON - {'type'}))

    def _safe(self):
        try:
            return (not self._closed and self.available() is True
                and self.safe() is True and self.source.available() is True
                and (self._active is None or self._active['link']['allowed']() is True))
        except Exception:
            return False

    def busy(self):
        return self._active is not None or self._starting is not None

    def start(self, key, display, profile, *, local_serial, channel_request=None):
        """Only an explicit negotiated request selects TCP; capabilities alone retain UDP."""
        with self._lock:
            self._expire_request()
            request = self._request
            if request is not None and (request['key'] != key or request['message']['profile'] != profile):
                return False
            if (self._active is not None or self._starting is not None
                    or key not in self._links or not self._safe()):
                return False
            link, ticket = self._links[key], object()
            if channel_request is not None:
                from core.screen_channel import valid_request
                if 'phone_screen_v1' not in link['caps'] or not valid_request(channel_request):
                    return False
                channel_request = dict(channel_request)
            try:
                if link['allowed']() is not True or self.local_approval(local_serial) is not True:
                    return False
            except Exception:
                return False
            self._starting = ticket
        try:
            prepared = self._native.submit(self.source.prepare, display, profile).result()
            with self._lock:
                if (prepared is not True or self._starting is not ticket or not self._safe()
                        or self._links.get(key) is not link):
                    self._native.submit(self.source.stop)
                    return False
                if channel_request is None:
                    sock = self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
                else:
                    from core.pairing import local_address_towards
                    from core.screen_channel import ScreenPacketListener
                    def channel_alive():
                        try:
                            return (self._links.get(key) is link and not link['parent']._media_revoked
                                and link['allowed']() is True and self._safe()
                                and (self._starting is ticket or self._active is not None
                                     and self._active['socket'] is sock))
                        except Exception:
                            return False
                    sock = ScreenPacketListener(local_address_towards(link['host']), link['host'],
                        link['parent']._token, channel_request['stream'], channel_alive,
                        on_ink=lambda value: self._native.submit(self.handle_ink, key, value))
                try:
                    if channel_request is None:
                        sock.bind(('0.0.0.0', 0))
                        sock.setblocking(False)
                    offer = link['session'].offer(display, profile, sock.getsockname()[1],
                                                   approved=True, safe=True)
                except Exception:
                    sock.close()
                    raise
                self._active = dict(key=key, link=link, socket=sock, offer=offer,
                    channel=None, sender=None, serial=0, frame=0, pending=None,
                    heartbeat=0., renewed=self.clock(), deadline=self.clock()+30,
                    started=False, indicating=False, request=channel_request,
                    frozen=None, ink_serial=0, ink_seen=set(),
                    screen_request=request['message'] if request is not None else None)
                if request is not None:
                    self._request = None
                self._wake.set()
                if not link['post'](offer):
                    self.stop(notify=False)
                    return False
                return True
        except Exception:
            with self._lock:
                self.stop(notify=False)
                self._native.submit(self.source.stop)
            return False
        finally:
            with self._lock:
                if self._starting is ticket:
                    self._starting = None

    def _state(self, active, safe, reason):
        active['serial'] += 1
        return dict({key: active['offer'][key] for key in contract.COMMON - {'type'}},
                    type='video_state', serial=active['serial'],
                    state='live' if safe else 'stopped', safe=safe, reason=reason)

    def _heartbeat(self, active):
        state = self._state(active, True, 'approved')
        active['channel'].observe(state)
        if not active['link']['post'](state):
            raise ValueError('video control link closed')
        active['heartbeat'] = self.clock()

    def handle(self, key, message):
        control = screen_view_request.read(message)
        if control is not None:
            return self._handle_screen_request(key, control)
        try:
            message = contract.validate(message)
        except (TypeError, ValueError):
            return False
        start_capture = False
        with self._lock:
            active = self._active
            if active is None or active['key'] != key or key not in self._links:
                return False
            try:
                if getattr(active['socket'], 'closed', False):
                    self.stop(reason='capture-error')
                    return False
                if not self._safe():
                    self.stop(reason='unsafe')
                    return False
                if message['type'] == 'video_accept' and active['channel'] is None:
                    channel = active['link']['session'].finish(message, peer_host=active['link']['host'])
                    active['channel'] = channel
                    self._heartbeat(active)
                    active['sender'] = VideoSender(channel, self._budget, clock=self.clock)
                    if not active['started']:
                        active['indicating'] = True
                        active['started'] = True
                        start_capture = True
                    else:
                        return True
                elif message['type'] == 'video_feedback' and active['sender'] is not None:
                    active['sender'].feedback(message)
                    return True
                else:
                    return False
            except Exception:
                self.stop(reason='capture-error')
                return False
        if start_capture:
            try:
                # The native UI may read snapshot while acknowledging visibility.
                # Never make its synchronous dispatch wait behind this service lock.
                self.indicator(True)
                with self._lock:
                    if self._active is not active or not self._safe():
                        raise ValueError('source became unsafe before capture')
                    self._native.submit(self._start_capture, active)
                return True
            except Exception:
                self.stop(reason='capture-error')
                self.indicator(False)
        return False

    def _send_screen_result(self, key, request, status):
        message = screen_view_request.result(request, status)
        self._last_request_result = (key, message)
        link = self._links.get(key)
        try:
            return bool(link and link['post'](message))
        except Exception:
            return False

    def _handle_screen_request(self, key, message):
        if message['type'] == screen_view_request.CANCEL:
            with self._lock:
                request = self._request
                if request is not None and request['key'] == key and request['message']['request'] == message['request']:
                    self._request = None
                    self._wake.set()
                    return True
                active = self._active
                if (active is not None and active['key'] == key and active['screen_request'] is not None
                        and active['screen_request']['request'] == message['request']):
                    self.stop(notify=False)
                    return True
            return False
        with self._lock:
            self._expire_request()
            link = self._links.get(key)
            if link is None or screen_view_request.CAPABILITY not in link['caps']:
                return False
            if self._request is not None and self._request['message']['request'] == message['request']:
                if self._request['key'] == key:
                    return self._send_screen_result(key, message['request'], 'pending')
                status = 'busy'
            elif self._active is not None or self._request is not None:
                status = 'busy'
            elif not self._safe() or link['allowed']() is not True:
                status = 'unavailable'
            else:
                self._request = dict(key=key, message=message, expires=self.clock() + REQUEST_SECONDS)
                self._wake.set()
                status = 'pending'
            if status != 'pending':
                return self._send_screen_result(key, message['request'], status)
            return self._send_screen_result(key, message['request'], status)

    def _expire_request(self):
        request = self._request
        if request is None or self.clock() < request['expires']:
            return False
        self._request = None
        self._send_screen_result(request['key'], request['message']['request'], 'unavailable')
        return True

    def request_snapshot(self):
        with self._lock:
            self._expire_request()
            request = self._request
            if request is not None:
                link = self._links.get(request['key'])
                return dict(peer=link['peer'] if link is not None else None,
                            profile=request['message']['profile'])
            active = self._active
            if active is not None and active['screen_request'] is not None:
                return dict(peer=active['link']['peer'],
                            profile=active['screen_request']['profile'])
            return None

    def decline_request(self, peer, *, status='declined'):
        with self._lock:
            self._expire_request()
            request = self._request
            if request is None:
                return False
            link = self._links.get(request['key'])
            if link is None or link['peer'] != peer:
                return False
            self._request = None
            self._wake.set()
            return self._send_screen_result(request['key'], request['message']['request'], status)

    def _start_capture(self, active):
        with self._lock:
            if self._active is not active:
                return
        try:
            self.source.start(lambda payload, captured_ns, keyframe:
                self._frame(active, payload, captured_ns, keyframe))
        except Exception:
            with self._lock:
                if self._active is active:
                    self.stop(reason='capture-error')

    def _ink_current(self, active, data):
        from core import pocket_ink
        return bool(self._ink_enabled and self._active is active and active['started'] and active['channel'] is not None
            and active['request'] is not None and active['request']['stream'] == data['stream']
            and self._links.get(active['key']) is active['link']
            and pocket_ink.CAPABILITY in active['link']['caps']
            and not active['link']['parent']._media_revoked
            and not getattr(active['socket'], 'closed', False) and self._safe()
            and all(data['video'][field] == active['offer'][field] for field in pocket_ink.BINDING))

    def handle_ink(self, key, message):
        """Only the authenticated, request-bound screen channel calls this endpoint.

        Export needs its own permission callback. The exporter must check the supplied
        current guard at staging and each file send; a screen grant never grants files.
        Native sources without a full-resolution snapshot ABI refuse freeze explicitly.
        """
        from core import pocket_ink
        data = pocket_ink.read(message)
        if data is None:
            return False
        def reply(status, **fields):
            return active['socket'].ink_state(data['still'], status, video=data['video'],
                current=lambda: self._active is active and active['ink_serial'] == serial
                    and all(data['video'][field] == active['offer'][field] for field in pocket_ink.BINDING),
                **fields)
        with self._lock:
            active = self._active
            if active is None or active['key'] != key or not self._ink_current(active, data):
                return False
            if data['kind'] == 'ink_freeze':
                # One frozen still per active grant, never an unbounded capture queue.
                if (active['frozen'] is not None or data['still'] in active['ink_seen']
                        or len(active['ink_seen']) >= 128):
                    return False
                active['ink_seen'].add(data['still'])
                active['ink_serial'] += 1
                serial = active['ink_serial']
                operation = getattr(self.source, 'capture_still', None)
            else:
                retained = active['frozen']
                if retained is None or retained[0] != data['still']:
                    return False
                serial, frame = active['ink_serial'], retained[1]
                if not self._export_allowed(active):
                    reply('export-unavailable')
                    return False
                operation = getattr(self.source, 'composite_still', None)
                active['frozen'] = None
        def current():
            with self._lock:
                return (self._ink_current(active, data) and active['ink_serial'] == serial
                        and (data['kind'] == 'ink_freeze' or self._export_allowed(active)))
        try:
            result = operation() if callable(operation) and data['kind'] == 'ink_freeze' else (
                operation(frame, data['strokes']) if callable(operation) else None)
        except Exception:
            result = None
        with self._lock:
            if not current():
                return False
            if not pocket_ink.valid_still(result):
                reply('snapshot-unavailable' if data['kind'] == 'ink_freeze' else 'export-unavailable')
                return False
            if data['kind'] == 'ink_freeze':
                active['frozen'] = (data['still'], result)
                reply('frozen', width=result.width, height=result.height)
                return True
            if (result.width, result.height) != (frame.width, frame.height):
                return False
        try:
            exported = current() and self.export_still(active['link']['peer'], result, current) is True
        except Exception:
            exported = False
        with self._lock:
            if not current():
                return False
            reply('exported' if exported else 'export-unavailable')
        return exported

    def _export_allowed(self, active):
        try:
            return (callable(self.export_still) and callable(self.export_allowed)
                and self.export_allowed(active['key'], active['link']['peer']) is True)
        except Exception:
            return False

    def _frame(self, active, payload, captured_ns, keyframe):
        with self._lock:
            if self._active is not active or active['channel'] is None:
                return
            if not self._safe():
                self.stop(reason='unsafe')
                return
            if (type(payload) is not bytes or not 0 < len(payload) <= MAX_FRAME
                    or type(captured_ns) is not int or not 0 <= captured_ns < 2**64
                    or type(keyframe) is not bool):
                self.stop(reason='capture-error')
                return
            # Keep at most one encoded access unit; a superseding non-IDR must wait
            # for a new dependency boundary rather than use the dropped frame.
            if active['pending'] is not None and not keyframe:
                active['pending'] = None
                active['sender'].needs_keyframe = True
                return
            active['pending'] = (payload, captured_ns, keyframe)

    def tick(self):
        with self._lock:
            self._expire_request()
            active = self._active
            if active is None:
                return
            try:
                if getattr(active['socket'], 'closed', False):
                    self.stop(reason='capture-error')
                    return
                if not self._safe():
                    self.stop(reason='unsafe')
                    return
                now = self.clock()
                if active['channel'] is None:
                    if now >= active['deadline']:
                        self.stop(reason='timeout')
                    return
                if now - active['heartbeat'] >= .25:
                    self._heartbeat(active)
                if now - active['renewed'] >= 45:
                    offer = active['link']['session'].renew(active['socket'].getsockname()[1])
                    active.update(offer=offer, channel=None, sender=None, pending=None,
                                  serial=0, renewed=now, deadline=now+.75, frozen=None,
                                  ink_serial=active['ink_serial'] + 1)
                    if not active['link']['post'](offer):
                        self.stop(notify=False)
                    return
                sender = active['sender']
                sender.tick()
                if sender._closed:
                    self.stop(reason='timeout')
                    return
                pending, active['pending'] = active['pending'], None
                if pending is not None:
                    active['frame'] += 1
                    payload, captured_ns, keyframe = pending
                    sender.queue(active['frame'], captured_ns, payload, keyframe=keyframe)
                for _ in range(64):
                    if not self._safe():
                        self.stop(reason='unsafe')
                        return
                    if not sender.step(active['socket']):
                        break
            except Exception:
                self.stop(reason='capture-error')

    def stop(self, *, notify=True, reason='stopped'):
        with self._lock:
            self._starting = None
            active, self._active = self._active, None
            if active is None:
                return
            active['pending'] = None
            active['frozen'] = None
            active['ink_serial'] += 1
            active['link']['session'].stop()
            active['socket'].close()
            try:
                if notify:
                    message = self._state(active, False, reason)
                    self._last_stop = (active['key'], message)
                    active['link']['post'](message)
                    request = active['screen_request']
                    if request is not None:
                        self._send_screen_result(active['key'], request['request'], 'stopped')
            finally:
                self._native.submit(self.source.stop)
                if active['indicating']:
                    self.indicator(False)

    def snapshot(self):
        with self._lock:
            active = self._active
            return dict(sharing=bool(active and active['started']),
                        peer=active['link']['peer'] if active else None,
                        display=active['offer']['display'] if active else None,
                        request=self.request_snapshot())

    def targets(self):
        with self._lock:
            return [(key, link['peer']) for key, link in self._links.items()]

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._ending.set()
        self._wake.set()
        self.stop()
        self._links.clear()
        if self._worker is not None and self._worker is not threading.current_thread():
            self._worker.join()
        self._native.shutdown(wait=True, cancel_futures=False)
