"""Native viewer orchestration over the existing authenticated media and input link."""

from collections import deque
import copy
import logging
import time
import threading
import socket
import select

from core.video_wire import _locked

from core import headless_media, headless_visit

LOGGER = logging.getLogger(__name__)


class MediaSender:
    """Bound one access unit and yield after a small datagram budget for input traffic."""

    def __init__(self, channel, sock, *, clock=time.monotonic, max_packets=32,
                 request_keyframe=lambda: None):
        if sock.gettimeout() != 0 or type(max_packets) is not int or not 1 <= max_packets <= 128:
            raise ValueError('headless sender requires non-blocking UDP and bounded packet budget')
        self.channel, self.socket, self.clock = channel, sock, clock
        self._lock = channel._lock
        self.max_packets, self.request_keyframe = max_packets, request_keyframe
        self._packets, self._bytes, self._deadline = deque(), 0, None
        self._revoked = False
        self._needs_keyframe = True
        self._wake = threading.Event()
        self._worker = None
        channel.attach_worker(self._clear, sending=True)

    @property
    @_locked
    def pending_bytes(self):
        return self._bytes

    @_locked
    def _clear(self):
        self._packets.clear()
        self._bytes = 0
        self._deadline = None
        self._revoked = True
        self._wake.set()

    @_locked
    def send_access_unit(self, frame_no, captured_ns, payload, *, keyframe):
        if self._revoked:
            return False
        if self._packets or (self._needs_keyframe and keyframe is not True):
            self._needs_keyframe = True
            self.request_keyframe()
            return False
        try:
            packets = self.channel.seal_frame(frame_no, captured_ns, payload, keyframe=keyframe)
        except ValueError:
            self._clear()
            return False
        self._packets.extend(packets)
        self._bytes = sum(map(len, packets))
        self._deadline = self.clock() + .15
        self._needs_keyframe = False
        self._wake.set()
        return True

    def start_worker(self):
        if self._worker is not None or self._revoked:
            return
        self._worker = threading.Thread(target=self._run, name='Beamer-headless-send', daemon=True)
        self._worker.start()

    def _run(self):
        while not self._revoked:
            self._wake.wait(.05)
            self._wake.clear()
            while self.pending_bytes and not self._revoked:
                self.tick()
                self._wake.wait(.001)
                self._wake.clear()

    @_locked
    def tick(self):
        if self._revoked:
            return 0
        try:
            self.channel.check_live()
        except ValueError:
            self._clear()
            return 0
        if self._deadline is not None and self.clock() >= self._deadline:
            self._packets.clear()
            self._bytes, self._deadline, self._needs_keyframe = 0, None, True
            self.request_keyframe()
            return 0
        sent = 0
        while self._packets and sent < self.max_packets:
            packet = self._packets[0]
            try:
                size = self.channel.send_packet(self.socket, packet)
            except BlockingIOError:
                break
            except (ValueError, OSError):
                self.stop()
                break
            if size != len(packet):
                self.stop()
                break
            self._packets.popleft()
            self._bytes -= len(packet)
            sent += 1
        return sent

    @_locked
    def stop(self):
        self._clear()
        self.channel.revoke()


class MediaReceiver:
    """Reassemble independently of UI ticks; decode/presentation stays on the app thread."""

    def __init__(self, channel, sock, *, request_keyframe=lambda: None):
        if sock.gettimeout() != 0:
            raise ValueError('headless receive requires non-blocking UDP')
        self.channel, self.socket, self.request_keyframe = channel, sock, request_keyframe
        self._frames, self._queue_lock = deque(), threading.Lock()
        self._stopped, self.ready = threading.Event(), threading.Event()
        self._worker = None
        self._needs_keyframe = True
        channel.attach_worker(self._clear, sending=False)

    def _clear(self):
        self._stopped.set()
        with self._queue_lock:
            self._frames.clear()
            self.ready.clear()

    def start_worker(self):
        if self._worker is not None:
            return
        self._worker = threading.Thread(target=self._run, name='Beamer-headless-receive', daemon=True)
        self._worker.start()

    def _run(self):
        while not self._stopped.is_set():
            try:
                readable = select.select([self.socket], [], [], .025)[0]
            except (OSError, ValueError):
                break
            if not readable:
                continue
            for _ in range(128):
                try:
                    frame = self.channel.receive(self.socket)
                except BlockingIOError:
                    break
                except ValueError:
                    continue
                except OSError:
                    self._clear()
                    break
                if frame is None:
                    continue
                dropped = False
                with self._queue_lock:
                    if self._stopped.is_set():
                        break
                    if len(self._frames) >= 4:
                        self._frames.clear()
                        self._needs_keyframe = True
                        dropped = True
                    if frame.keyframe:
                        self._needs_keyframe = False
                    if not self._needs_keyframe:
                        self._frames.append(frame)
                        self.ready.set()
                if dropped:
                    self.request_keyframe()

    def pop(self):
        with self._queue_lock:
            frame = self._frames.popleft() if self._frames else None
            if not self._frames:
                self.ready.clear()
            return frame

    def stop(self):
        self._clear()
        self.channel.revoke()


class ViewerRuntime:
    """One departure-output overlay; native callbacks never grant input ownership."""

    def __init__(self, owner, media_session, channel, viewer, *, dispatch, restore,
                 clock=time.monotonic, sock=None, schedule_native=lambda callback:callback()):
        self.owner, self.media, self.channel, self.viewer = owner, media_session, channel, viewer
        self.dispatch, self.restore = dispatch, restore
        self.schedule_native = schedule_native
        self.visit = headless_visit.Visit(clock=clock)
        if sock is not None and sock.gettimeout() != 0:
            raise ValueError('headless receive requires non-blocking UDP')
        self.socket = sock
        self.receiver = None
        self.request_keyframe = lambda: None
        self._reciprocal = False
        self._decoded_idr = False
        self._closing = False
        self._native_prepared = False
        self._native_prepare_pending = False
        self._native_release_pending = False
        self._native_closed = True

    @property
    def callback_token(self):
        return self.visit.callback_token

    @property
    def local_input_suppressed(self):
        return self.visit.local_input_suppressed and not self._closing

    def begin(self, route, offer, *, lease, edge_offset, reciprocal_accepted, output=None):
        if self.visit.state != headless_visit.LOCAL or self._native_release_pending or not self._native_closed:
            return False
        try:
            offer = headless_media.validate(offer)
        except (TypeError, ValueError):
            return False
        if reciprocal_accepted is not True or offer['type'] != 'headless_offer':
            return False
        self.visit.start_owner(self.owner, route, visit_id=offer['visit'], output_id=offer['output'],
                               mode=offer['mode'], generation=offer['mode_generation'],
                               lease=lease, edge_offset=edge_offset)
        if self.visit.state != headless_visit.PREPARING:
            return False
        if self.visit.media_binding['display_id'] != offer['display']:
            self.emergency('display_mismatch')
            return False
        self._reciprocal, self._decoded_idr, self._closing = True, False, False
        self._native_prepared, self._native_prepare_pending, self._native_closed = False, True, False
        kwargs = {'decoded_stream': self.callback_token}
        if output is not None:
            kwargs['output'] = output
        token = self.callback_token
        def prepare_native():
            if (self.callback_token != token or self.visit.state != headless_visit.PREPARING
                    or self._closing):
                return
            self._native_prepare_pending = False
            try:
                ready = self.viewer.prepare(copy.deepcopy(offer['mode']),
                    route['overlay_lease']['viewer_output'], route['zone']['side'], **kwargs)
            except Exception:
                self.emergency('prepare_failed')
                return
            if ready is not True:
                self.emergency('prepare_failed')
                return
            self._native_prepared = True
            self.request_keyframe()
        try:
            self.schedule_native(prepare_native)
        except Exception:
            self.emergency('prepare_failed')
            return False
        return self.visit.state == headless_visit.PREPARING

    def receive_frame(self, frame, *, callback_token):
        if (self.visit.state not in (headless_visit.PREPARING, headless_visit.READY,
                headless_visit.ENTERING, headless_visit.REMOTE)
                or callback_token != self.callback_token or frame is None
                or not self._native_prepared):
            return False
        try:
            self.channel.check_live()
            result = self.viewer.submit_access_unit(frame.payload, keyframe=frame.keyframe,
                         timestamp=frame.captured_ns, binding_token=callback_token)
        except Exception:
            self.emergency('decode_failed')
            return False
        self._decoded_idr = self._decoded_idr or (result is True and frame.keyframe is True)
        return result is True

    def input(self, message):
        actions = self.owner.input(message)
        self.dispatch(actions)
        return actions

    def tick(self):
        if self.visit.state == headless_visit.LOCAL:
            self.visit.tick()
            return
        if self.visit.observe_owner_actions():
            self.close('return')
        lease = self.visit.tick()
        if lease is not None:
            self._release_native()
            self.restore(lease)
            self.dispatch(self.visit.take_owner_actions())
            return
        try:
            self.channel.check_live()
        except ValueError:
            if self.visit.state == headless_visit.PREPARING:
                try:
                    self.channel.check_pending()
                    return
                except ValueError:
                    pass
            self.emergency('media_expired')
            return
        if self.socket is not None:
            if self.receiver is None:
                self.receiver = MediaReceiver(self.channel, self.socket,
                                               request_keyframe=self.request_keyframe)
                self.receiver.start_worker()
            self.pump()
        ready = self._decoded_idr and self.viewer.first_frame_ready is True
        if self.visit.state == headless_visit.PREPARING and not ready and self._native_prepared:
            self.request_keyframe()
        if self.visit.state == headless_visit.PREPARING and ready:
            self.visit.media_ready(self.media, **self.visit.media_binding,
                     callback_token=self.callback_token, decoded_idr=True,
                     reciprocal_accepted=self._reciprocal)
        if self.visit.state == headless_visit.READY:
            if self.viewer.open() is True and self.visit.enter():
                self.dispatch(self.visit.take_owner_actions())
            else:
                self.emergency('open_failed')
        if (self.visit.state == headless_visit.ENTERING
                and self.viewer.transition_complete is True):
            self.dispatch(self.visit.release_owner(self.media, decoded_idr=ready,
                                                  reciprocal_accepted=self._reciprocal))
        if (self.visit.state == headless_visit.LEAVING and self._native_closed
                and self.viewer.transition_complete is True):
            closed_visit = self.visit.binding['visit_id']
            lease = self.visit.close_fence()
            self.visit.teardown_ack(closed_visit)
            if lease is not None:
                self.restore(lease)

    def close(self, reason='return'):
        if not self.visit.begin_leave():
            self.emergency(reason)
            return
        self._closing = True
        self.dispatch(self.visit.take_owner_actions())
        def close_native():
            try:
                self.viewer.close(reason)
            except Exception:
                self.emergency('close_failed')
            finally:
                self._native_closed = True
        try:
            self.schedule_native(close_native)
        except Exception:
            self.emergency('close_failed')

    def emergency(self, reason):
        lease = self.visit.invalidate(reason)
        self._closing, self._decoded_idr, self._reciprocal = True, False, False
        self._native_prepared = False
        self.dispatch(self.visit.take_owner_actions())
        self.media.stop()
        self._release_native()
        if lease is not None:
            self.restore(lease)

    def _release_native(self):
        if self._native_release_pending:
            return
        self._native_release_pending = True
        def release():
            try:
                self.viewer.emergency_release()
            finally:
                self._native_closed = True
                self._native_release_pending = False
        try:
            self.schedule_native(release)
        except Exception:
            LOGGER.exception('Could not queue headless native release')

    def replace_channel(self, channel, sock):
        if self.receiver is not None:
            self.receiver.stop()
        self.channel, self.socket, self.receiver = channel, sock, None
        self._decoded_idr = False
        return True

    def start_receiving(self):
        if self.receiver is None and self.socket is not None:
            self.receiver = MediaReceiver(self.channel, self.socket,
                                           request_keyframe=self.request_keyframe)
            self.receiver.start_worker()

    def pump(self, max_packets=64):
        """Bound each app tick; the authenticated channel owns reassembly and replay checks."""
        if self.socket is None or self.callback_token is None:
            return 0
        if self.receiver is not None:
            received = 0
            for _ in range(4):
                frame = self.receiver.pop()
                if frame is None:
                    break
                received += int(self.receive_frame(frame, callback_token=self.callback_token))
            return received
        received = 0
        for _ in range(max_packets):
            try:
                frame = self.channel.receive(self.socket)
            except BlockingIOError:
                break
            except ValueError:
                continue
            except OSError:
                self.emergency('transport_lost')
                break
            if frame is not None:
                received += int(self.receive_frame(frame, callback_token=self.callback_token))
        return received


class SourceRuntime:
    """Connect an already locally prepared source to its accepted paired media channel."""

    def __init__(self, source, service, key, channel, sock, *, clock=time.monotonic):
        self.source, self.service, self.key, self.clock = source, service, key, clock
        self.channel, self.socket, self.sender = channel, sock, None
        self._last_state = None
        self._started_at = None
        self._stopped = False
        self._heartbeat_stop = threading.Event()
        self._heartbeat_worker = None

    def start_worker(self):
        if self.sender is not None:
            self.sender.start_worker()

    def start(self):
        if self._stopped or self._started_at is not None:
            return False
        try:
            self.service.source_state(self.key, safe=True, reason='starting')
            self.sender = MediaSender(self.channel, self.socket, clock=self.clock,
                     request_keyframe=getattr(self.source, 'request_keyframe', lambda: None))
            self._heartbeat_worker = threading.Thread(target=self._heartbeat,
                                  name='Beamer-headless-heartbeat', daemon=True)
            self._heartbeat_worker.start()
            if self.source.start(self.sender) is not True:
                self.stop('capture_failed')
                return False
        except Exception:
            self.stop('capture_failed')
            return False
        self._started_at = self._last_state = self.clock()
        return True

    def _heartbeat(self):
        while not self._heartbeat_stop.wait(.25):
            if self._stopped:
                return
            try:
                at = self.clock()
                if self._last_state is not None and at - self._last_state < .2:
                    continue
                safe = (self.source.safety_state['safe'] is True
                        or (self._started_at is None
                            and getattr(self.source, 'prepared_binding', None) is not None))
                self.service.source_state(self.key, safe=safe,
                    reason=('starting' if self._started_at is None else 'ready') if safe else 'stopped')
                self._last_state = at
            except (KeyError, ValueError):
                self.stop('link_lost')
                return

    def tick(self):
        if self._stopped or self._started_at is None:
            return 0
        state = self.source.safety_state
        if state['safe'] is not True:
            self.stop(state['state'])
            return 0
        now = self.clock()
        if now < self._last_state or now - self._started_at >= 55:
            self.stop('renewal_required')
            return 0
        if now - self._last_state >= .25:
            try:
                self.service.source_state(self.key, safe=True, reason='ready')
            except Exception:
                self.stop('link_lost')
                return 0
            self._last_state = now
        return self.sender.tick()

    def stop(self, reason='stopped'):
        if self._stopped:
            return
        self._stopped = True
        self._heartbeat_stop.set()
        try:
            self.service.source_state(self.key, safe=False,
                      reason=reason if reason in ('locked', 'paused', 'revoked') else 'stopped')
        except (KeyError, ValueError):
            pass
        finally:
            if self.sender is not None:
                self.sender.stop()
            else:
                self.channel.revoke()
            try:
                self.source.stop(reason)
            finally:
                self.service.stop(self.key)

    def replace_channel(self, channel, sock):
        self.service.source_state(self.key, safe=True, reason='ready')
        sender = MediaSender(channel, sock, clock=self.clock,
                  request_keyframe=self.source.request_keyframe)
        if self.source.replace_channel(sender) is not True:
            sender.stop()
            return False
        old = self.sender
        self.channel, self.socket, self.sender = channel, sock, sender
        if old is not None:
            old.stop()
        self._started_at = self._last_state = self.clock()
        sender.start_worker()
        self.source.request_keyframe()
        return True


class LinkService:
    """Explicit local admission; network offers notify the UI and never start capture."""

    def __init__(self, own_caps, *, on_offer, on_channel, on_stop, clock=time.monotonic):
        self.own_caps = list(own_caps)
        self.on_offer, self.on_channel, self.on_stop = on_offer, on_channel, on_stop
        self.clock, self._links, self._lock = clock, {}, threading.RLock()

    def attach(self, key, session, peer_id, peer_host, peer_caps, post):
        from core.audio_wire import endpoint
        from core.protocol import id_text
        endpoint((peer_host, 1))
        with self._lock:
            if key in self._links:
                raise ValueError('headless link already attached')
            media = session.headless_media_session(self.own_caps, list(peer_caps), clock=self.clock)
            if session._media_peer is None or id_text(session._media_peer[1]) != peer_id:
                raise ValueError('headless peer does not match authenticated session')
            self._links[key] = dict(session=session, media=media, host=peer_host, post=post,
                                    offers={}, channels={}, sockets={}, serial=0, pending=None,
                                    feedback_serial=0, feedback_at=float('-inf'), input_renewal=None)

    def media_session(self, key):
        with self._lock:
            return self._links[key]['media']

    def socket_for(self, key, sending):
        if type(sending) is not bool:
            raise ValueError('headless socket direction must be explicit')
        with self._lock:
            return self._links[key]['sockets'][sending]

    def source_input_ready(self, key, offer):
        with self._lock:
            slot = self._links.get(key)
            if slot is None or slot['offers'].get(True) != offer:
                return False
            channel = slot['channels'].get(True)
            if channel is None:
                return False
            if channel.binding != offer:
                return self._pending_input_renewal(slot, offer)
            try:
                channel.check_live()
            except ValueError:
                return False
            return True

    def _pending_input_renewal(self, slot, offer):
        renewal = slot['input_renewal']
        media = slot['media']
        pending = media._slots.get(True)
        return (renewal is not None and self.clock() < renewal[1]
                and not media._revoked and not media._link._media_revoked
                and pending is not None and pending['pending'] is True
                and pending['offer'] == offer and slot['offers'].get(True) == offer
                and slot['channels'].get(True) is renewal[0])

    @staticmethod
    def _socket(slot, sending, port):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('invalid local headless port')
        old = slot['sockets'].get(sending)
        if old is not None:
            if port not in (0, old.getsockname()[1]):
                raise ValueError('cannot silently replace a live headless socket')
            return old
        ipv6 = ':' in slot['host']
        sock = socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            sock.bind(('::' if ipv6 else '', port))
        except Exception:
            sock.close()
            raise
        slot['sockets'][sending] = sock
        return sock

    def source_offer(self, key, display, output, mode, visit, generation, port, *, approved, safe):
        with self._lock:
            slot = self._links[key]
            sock = self._socket(slot, True, port)
            old_channel = slot['channels'].get(True)
            old_offer = slot['offers'].get(True)
            live = False
            if old_channel is not None and old_offer is not None and old_channel.binding == old_offer:
                try:
                    old_channel.check_live()
                    live = True
                except ValueError:
                    pass
            offer = slot['media'].offer(display, output, mode, visit, generation, sock.getsockname()[1],
                                        approved=approved, safe=safe)
            slot['offers'][True] = copy.deepcopy(offer)
            scope = ('source', 'destination', 'stream', 'session', 'visit', 'output',
                     'display', 'mode', 'mode_generation')
            slot['input_renewal'] = (old_channel, self.clock() + 3.) if (
                live and all(old_offer[field] == offer[field] for field in scope)
                and offer['epoch'] == old_offer['epoch'] + 1) else None
            if slot['post'](offer) is False:
                slot['media'].stop()
                slot['input_renewal'] = None
                raise ValueError('headless offer could not reach paired peer')
            return offer

    def accept_offer(self, key, offer, *, port):
        with self._lock:
            slot = self._links[key]
            if offer != slot['pending']:
                raise ValueError('headless offer was not received on this link')
            sock = self._socket(slot, False, port)
            channel, accepted = slot['media'].accept(offer, peer_host=slot['host'],
                                                     port=sock.getsockname()[1])
            slot['channels'][False], slot['offers'][False] = channel, copy.deepcopy(offer)
            slot['pending'] = None
            if slot['post'](accepted) is False:
                slot['media'].stop()
                raise ValueError('headless acceptance could not reach paired peer')
        self.on_channel(key, channel, copy.deepcopy(offer), False)
        return channel

    def handle(self, key, message):
        with self._lock:
            slot = self._links.get(key)
            if slot is None:
                return False
            kind = message.get('type') if isinstance(message, dict) else None
            try:
                message = slot['session'].read_headless_media_control(message, kind)
                if kind == 'headless_offer':
                    own, peer = slot['session']._media_peer
                    if (message['source'], message['destination']) != (peer.hex(), own.hex()):
                        return False
                    slot['pending'] = copy.deepcopy(message)
                    callback = (self.on_offer, (key, copy.deepcopy(message)))
                elif kind == 'headless_accept':
                    channel = slot['media'].finish(message, peer_host=slot['host'])
                    offer = slot['offers'][True]
                    slot['channels'][True] = channel
                    slot['input_renewal'] = None
                    callback = (self.on_channel, (key, channel, copy.deepcopy(offer), True))
                elif kind == 'headless_state':
                    channel = slot['channels'].get(False)
                    if channel is None:
                        return False
                    channel.observe(message)
                    return True
                elif kind == 'headless_feedback':
                    channel = slot['channels'].get(True)
                    if channel is None:
                        return False
                    channel.feedback(message)
                    return True
                else:
                    return False
            except (KeyError, TypeError, ValueError):
                return False
        callback[0](*callback[1])
        return True

    def source_state(self, key, *, safe, reason):
        with self._lock:
            slot = self._links[key]
            if safe and self._pending_input_renewal(slot, slot['offers'].get(True)):
                return None
            slot['serial'] += 1
            message = headless_media.state_message(slot['offers'][True], slot['serial'],
                                                    safe=safe, reason=reason)
            channel = slot['channels'].get(True)
            if channel is None:
                raise ValueError('headless source has no accepted channel')
            try:
                channel.observe(message)
            except ValueError:
                if safe:
                    raise
            if slot['post'](message) is False:
                slot['media'].stop()
                raise ValueError('headless source safety heartbeat could not be delivered')
            return message

    def feedback(self, key, *, keyframe):
        with self._lock:
            slot = self._links.get(key)
            if slot is None or False not in slot['offers'] or self.clock() - slot['feedback_at'] < .25:
                return False
            offer = slot['offers'][False]
            slot['feedback_serial'] += 1
            message = dict({field:offer[field] for field in headless_media.COMMON - {'type'}},
                type='headless_feedback', serial=slot['feedback_serial'], received=0,
                lost=0, delay_ms=0, keyframe=keyframe)
            message = headless_media.validate(message)
            slot['feedback_at'] = self.clock()
            return slot['post'](message) is not False

    def stop(self, key):
        with self._lock:
            slot = self._links.get(key)
            if slot is None:
                return
            slot['media'].stop()
            slot['channels'].clear()
            slot['offers'].clear()
            slot['input_renewal'] = None
            slot['pending'] = None
            for sock in slot['sockets'].values():
                sock.close()
            slot['sockets'].clear()
        self.on_stop(key)

    def detach(self, key):
        with self._lock:
            slot = self._links.pop(key, None)
            if slot is None:
                return
            slot['media'].revoke()
            for sock in slot['sockets'].values():
                sock.close()
        self.on_stop(key)


class SessionCoordinator:
    """App-owned opt-in setup for one configured, enrolled source/viewer pair."""

    def __init__(self, own_caps, *, role, peer_id, mode, source_factory=None,
                 viewer_factory=None, install_viewer=None, route_factory=None,
                 local_context=None, schedule=lambda fn: fn(), clock=time.monotonic,
                 on_source_unsafe=None):
        from core.protocol import read_id
        if role not in ('source', 'viewer') or read_id(peer_id) is None:
            raise ValueError('invalid configured headless role or peer')
        self.role, self.peer_id, self.mode = role, peer_id, headless_media.validate_mode(mode)
        self.source_factory, self.viewer_factory, self.install_viewer = source_factory, viewer_factory, install_viewer
        self.route_factory, self.local_context = route_factory, local_context
        self.schedule, self.clock = schedule, clock
        self.on_source_unsafe = on_source_unsafe
        self._sessions = {}
        self.service = LinkService(own_caps, on_offer=self._offer, on_channel=self._channel,
                                   on_stop=self._stopped, clock=clock)

    def attach(self, key, session, peer_id, peer_host, peer_caps, post):
        if peer_id != self.peer_id:
            return
        if key in self._sessions or (self.role == 'source' and self._sessions):
            return
        self.service.attach(key, session, peer_id, peer_host, peer_caps, post)
        self._sessions[key] = dict(source=None, source_binding=None, runtime=None, offer=None, renewal=None, route=None,
                                  source_ready=False, awaiting_channel=False, installed=False,
                                  visited=False, viewer_tick_pending=False, generation=0)
        if self.role == 'source':
            self.schedule(lambda: self._prepare_source(key))

    def _prepare_source(self, key):
        from core.protocol import read_id
        import os
        state = self._sessions.get(key)
        if state is None or not callable(self.source_factory) or not callable(self.local_context):
            return
        try:
            context = self.local_context()
            state['context'] = copy.deepcopy(context)
            source = self.source_factory()
            state['source'] = source
            callback = getattr(source, 'set_state_callback', None)
            if callable(callback):
                callback(lambda value:self._source_state(key, value))
            if not source.prepare(self.mode, read_id(self.peer_id).hex(), locally_approved=True,
                                  authorisation_context=context):
                self.service.stop(key)
                return
            binding = source.prepared_binding
            generation = max(binding['generation'], state['generation'] + 1)
            state['source_binding'] = copy.deepcopy(binding)
            state['offer'] = self.service.source_offer(key, binding['display_id'], os.urandom(16).hex(),
                    self.mode, os.urandom(16).hex(), generation, 0, approved=True, safe=True)
            state['generation'] = generation
            state['renewal'] = self.clock() + 45
        except Exception:
            self.service.stop(key)

    def _offer(self, key, offer):
        self.schedule(lambda: self._accept(key, offer))

    def _accept(self, key, offer):
        state = self._sessions.get(key)
        if (self.role != 'viewer' or state is None or offer['mode'] != self.mode
                or not callable(self.route_factory) or not callable(self.viewer_factory)
                or not callable(self.install_viewer)):
            return
        previous = state['offer']
        if previous is not None and any(previous[field] != offer[field] for field in
                ('source','destination','session','visit','display','output','mode','mode_generation')):
            self.service.stop(key)
            return
        route = self.route_factory(copy.deepcopy(offer))
        if not isinstance(route, dict) or not isinstance(route.get('return_zone'), dict):
            return
        state['route'], state['offer'] = route, copy.deepcopy(offer)
        state['source_ready'], state['awaiting_channel'] = False, True
        self.service.accept_offer(key, offer, port=0)

    def _channel(self, key, channel, offer, sending):
        self.schedule(lambda: self._admitted(key, channel, offer, sending))

    def _admitted(self, key, channel, offer, sending):
        state = self._sessions.get(key)
        if state is None:
            channel.revoke()
            return
        sock = self.service.socket_for(key, sending)
        if state['runtime'] is not None:
            if state['runtime'].replace_channel(channel, sock) is not True:
                self.service.stop(key)
                return
            state['awaiting_channel'] = False
            if not sending and state['source_ready']:
                state['runtime'].start_receiving()
            return
        if sending:
            if self.role != 'source' or state['source'] is None:
                channel.revoke()
                return
            value = SourceRuntime(state['source'], self.service, key, channel, sock, clock=self.clock)
            state['runtime'] = value
            if not value.start():
                self.service.stop(key)
                return
            value.start_worker()
        else:
            try:
                value = self.viewer_factory(self.service.media_session(key), channel, sock)
            except Exception:
                self.service.stop(key)
                return
            value.request_keyframe = lambda:self.service.feedback(key, keyframe=True)
            state['runtime'] = value
            state['awaiting_channel'] = False
            if state['source_ready']:
                value.start_receiving()

    def _source_state(self, key, value):
        if value.get('safe') is False:
            self._source_unsafe()
        state = self._sessions.get(key)
        if state is None or state['runtime'] is None:
            return
        try:
            self.service.source_state(key, safe=value['safe'] is True,
                   reason='ready' if value['safe'] else value['state'])
        except (KeyError, ValueError):
            if value['safe'] is True:
                state['runtime'].stop('state_delivery_failed')

    def handle(self, key, message):
        handled = self.service.handle(key, message)
        if handled and self.role == 'viewer' and message.get('type') == 'headless_state':
            def state_changed():
                state = self._sessions.get(key)
                if state is None:
                    return
                state['source_ready'] = message['safe'] and message['reason'] != 'starting'
                if (state['source_ready'] and state['runtime'] is not None
                        and not state['awaiting_channel']):
                    state['runtime'].start_receiving()
                elif not message['safe']:
                    self.service.stop(key)
            self.schedule(state_changed)
        if handled and message.get('type') == 'headless_feedback' and message.get('keyframe') is True:
            state = self._sessions.get(key)
            if state is not None and state['source'] is not None:
                state['source'].request_keyframe()
        return handled

    def tick(self):
        for key, state in list(self._sessions.items()):
            if (self.role == 'viewer' and state['runtime'] is not None
                    and not state['viewer_tick_pending']):
                state['viewer_tick_pending'] = True
                try:
                    self.schedule(lambda key=key:self._viewer_tick(key))
                except Exception:
                    state['viewer_tick_pending'] = False
                    self.service.stop(key)
            if (self.role == 'source' and state['source'] is None
                    and state['offer'] is None and callable(self.local_context)):
                context = self.local_context()
                changed = context != state.get('context')
                if changed:
                    state['context'] = copy.deepcopy(context)
                if (changed and context.get('unlocked') is True
                        and context.get('logged_in') is True and context.get('paused') is False):
                    self.schedule(lambda key=key:self._prepare_source(key))
            if state['runtime'] is not None and self.role == 'source':
                state['runtime'].tick()
            if (self.role == 'source' and state['offer'] is not None and state['renewal'] is not None
                    and self.clock() >= state['renewal']):
                old = state['offer']
                try:
                    state['offer'] = self.service.source_offer(key, old['display'], old['output'],
                        old['mode'], old['visit'], old['mode_generation'], 0, approved=True,
                        safe=state['source'].safety_state['safe'] is True)
                    state['renewal'] = self.clock() + 45
                except (KeyError, ValueError):
                    self.service.stop(key)

    def _viewer_tick(self, key):
        state = self._sessions.get(key)
        if state is None:
            return
        try:
            value = state['runtime']
            if value is None:
                return
            if (not state['installed'] and state['source_ready']
                    and value.channel.received_keyframe):
                if self.install_viewer(value, route=state['route'], offer=copy.deepcopy(state['offer']),
                        reciprocal_accepted=True) is False:
                    self.service.stop(key)
                    return
                state['installed'] = True
            if value.visit.state != headless_visit.LOCAL:
                state['visited'] = True
            elif state.get('visited') and state['offer'] is not None:
                if self.install_viewer(value, route=state['route'],
                       offer=copy.deepcopy(state['offer']), reciprocal_accepted=True) is not False:
                    state['visited'] = False
            if (state['installed'] and not state['awaiting_channel']
                    and state['source_ready'] and state['runtime'] is value):
                value.tick()
        except Exception:
            LOGGER.exception('Headless viewer tick failed')
            self.service.stop(key)
        finally:
            state['viewer_tick_pending'] = False

    def _stopped(self, key):
        state = self._sessions.get(key)
        if state is None:
            return
        source, value = state['source'], state['runtime']
        state.update(source=None, source_binding=None, runtime=None, offer=None, renewal=None, route=None,
                     installed=False, visited=False, source_ready=False, awaiting_channel=False)
        if self.role == 'source':
            self._source_unsafe()
        def stop_local():
            if isinstance(value, SourceRuntime):
                value.stop('link_lost')
            if source is not None:
                source.stop('link_lost')
            elif value is not None:
                value.emergency('link_lost')
        self.schedule(stop_local)

    def _source_unsafe(self):
        if callable(self.on_source_unsafe):
            try:
                self.on_source_unsafe()
            except Exception:
                LOGGER.exception('Could not release receiver input after headless source became unsafe')

    def detach(self, key):
        self.service.detach(key)
        self._sessions.pop(key, None)

    def authorised_input_binding(self, peer_id, binding):
        if self.role != 'source' or peer_id != self.peer_id or not isinstance(binding, dict):
            return False
        for key, state in tuple(self._sessions.items()):
            source, runtime, offer = state['source'], state['runtime'], state['offer']
            if (source is None or not isinstance(runtime, SourceRuntime) or offer is None
                    or runtime._stopped or source.prepared_binding != state['source_binding']
                    or source.safety_state.get('safe') is not True):
                continue
            expected = dict(visit_id=offer['visit'], output_id=offer['output'],
                            display_id=offer['display'], mode=offer['mode'],
                            generation=offer['mode_generation'])
            if binding == expected and self.service.source_input_ready(key, offer):
                return True
        return False

    def suspend(self):
        for key, state in list(self._sessions.items()):
            self.service.stop(key)
            state['context'] = None

    def stop(self):
        for key in list(self._sessions):
            self.detach(key)
