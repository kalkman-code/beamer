"""Pair-bound automatic-audio consent on authenticated desktop links."""

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from secrets import token_bytes
from threading import RLock
from time import monotonic

from core import protocol
from core.group_store import GroupStore, PortableGroupStore
from core.i18n import CONSENT_SECONDS

MAX_REQUESTS_PER_LINK = 64
APPROVAL_TIMEOUT = 60
LOGGER = logging.getLogger(__name__)


def approval_store(settings_path, vault=None):
    path = Path(settings_path)
    journal = path.with_name(path.name + ".audio-approvals.json")
    if vault is not None:
        return PortableGroupStore(journal, vault, "audio-approvals")
    return GroupStore(journal)


@dataclass(frozen=True)
class ApprovalState:
    state: str = 'off'
    request: str | None = None
    grant: str | None = None
    mode: str = 'manual'
    save_pending: bool = False
    revoked: bool = False
    expires_at: float | None = None
    hear: bool = False


@dataclass(frozen=True)
class _Record:
    own: str
    pairing: str
    grant: str
    state: str
    mode: str

    def encode(self):
        return dict(own=self.own, pairing=self.pairing, grant=self.grant,
                    state=self.state, mode=self.mode)

    @classmethod
    def decode(cls, peer, raw):
        if (not isinstance(raw, dict)
                or set(raw) != {'own', 'pairing', 'grant', 'state', 'mode'}
                or any(protocol.read_id(ident) is None
                       for ident in (peer, raw['own'], raw['pairing'], raw['grant']))
                or raw['own'] == peer
                or raw['state'] not in ('provisional', 'approved', 'revoked', 'dismissed', 'declined')
                or raw['mode'] not in ('automatic', 'manual')
                or (raw['state'] in ('revoked', 'dismissed', 'declined') and raw['mode'] != 'manual')):
            return None
        return cls(**raw)


@dataclass
class _Link:
    session: protocol.LinkSession
    own: str
    peer: str
    post: object
    pairing: str
    names_purpose: bool = False
    seen_requests: set = field(default_factory=set)
    remote_grant: str | None = None
    advertised: tuple | None = None


@dataclass
class _Pending:
    link: _Link
    request: str
    state: str
    local_request: str | None = None
    expires_at: float | None = field(default_factory=lambda: monotonic() + APPROVAL_TIMEOUT)
    deferred_since: float | None = None
    expiry_reason: str = ''
    purpose: str = ''
    sound: bool = False

    def expired(self):
        if self.state == 'expired':
            return True
        if self.state in ('waiting', 'incoming'):
            now = monotonic()
            if self.expires_at is not None and now >= self.expires_at:
                return True
            if self.deferred_since is not None and now >= self.deferred_since + APPROVAL_TIMEOUT:
                return True
        return False


class AudioApprovals:
    """Hold consent records and require fresh peer confirmation on every link."""

    def __init__(self, store=None, *, local_permission_check=None, prompt_visibility=None):
        self._lock = RLock()
        self._store = store
        self._local_permission_check = local_permission_check
        self._prompt_visibility = prompt_visibility
        self._links = {}
        self._pending = {}
        self._records = {}
        self._sound = {}
        self._dirty = False
        self._retry_save_at = 0.0
        self._ack_links = {}
        self._pairs = None
        if store is not None:
            try:
                document = store.load()
                pairs = document.get('pairs')
                if (type(document.get('version')) is int and document['version'] == 1
                        and document.get('scope') == protocol.AUDIO_APPROVAL_SCOPE
                        and isinstance(pairs, dict)):
                    for peer, raw in pairs.items():
                        record = _Record.decode(peer, raw)
                        if record is not None:
                            self._records[peer] = record
                    sound = document.get('sound')
                    self._sound = {peer: grant for peer, grant in
                                   (sound.items() if isinstance(sound, dict) else ())
                                   if peer in self._records and self._records[peer].grant == grant}
            except (OSError, ValueError):
                LOGGER.warning('Could not read automatic audio approvals')

    def _save(self):
        if self._store is not None:
            try:
                sound = {peer: grant for peer, grant in self._sound.items()
                         if peer in self._records and self._records[peer].grant == grant}
                self._store.save(dict(version=1, scope=protocol.AUDIO_APPROVAL_SCOPE,
                                      pairs={peer: record.encode()
                                             for peer, record in self._records.items()},
                                      **({'sound': sound} if sound else {})))
            except (OSError, ValueError):
                if not self._dirty:
                    LOGGER.warning('Could not save automatic audio approvals')
                self._retry_save_at = monotonic() + 1.0
                return False
        self._dirty = False
        return True

    def _replace(self, peer, record, *, fail_closed=False):
        previous = self._records.get(peer)
        self._records[peer] = record
        if self._save():
            return True
        if fail_closed:
            self._dirty = True
            return True
        if previous is None:
            self._records.pop(peer, None)
        else:
            self._records[peer] = previous
        return False

    def retain_pairs(self, own, peers):
        """Discard removed/replaced pairings, including their mode and tombstones."""
        pairs = {entry['id']: protocol.id_text(protocol.key_id(entry['token']))
                 for entry in peers if protocol.linkable(entry)
                 and protocol.read_id(entry.get('id')) is not None}
        with self._lock:
            self._pairs = own, pairs
            affected = set()
            for key, link in tuple(self._links.items()):
                if not self._paired(link.own, link.peer, link.pairing):
                    self.detach(key)
                    affected.add(link.peer)
            removed = [peer for peer, record in self._records.items()
                       if not self._paired(record.own, peer, record.pairing)]
            if removed:
                for peer in removed:
                    self._records.pop(peer)
                self._dirty = not self._save()
            return affected.union(removed)

    def _paired(self, own, peer, pairing):
        return self._pairs is None or (self._pairs[0] == own and self._pairs[1].get(peer) == pairing)

    def attach(self, key, session, post, *, names_purpose=False):
        if session._media_peer is None or session._media_revoked:
            return False
        own, peer = map(protocol.id_text, session._media_peer)
        pairing = protocol.id_text(session.key_id)
        with self._lock:
            if not self._paired(own, peer, pairing):
                return False
            link = _Link(session, own, peer, post, pairing, names_purpose)
            self._links[key] = link
            self._advertise(link)
        return True

    def detach(self, key):
        with self._lock:
            link = self._links.pop(key, None)
            if link is not None:
                pending = self._pending.get(link.peer)
                if pending is not None and pending.link is link:
                    self._pending.pop(link.peer)
                if self._ack_links.get(link.peer) is link:
                    self._ack_links.pop(link.peer)

    def _live_link(self, peer):
        return next((link for link in self._links.values()
                     if link.peer == peer and not link.session._media_revoked), None)

    def _record(self, link):
        record = self._records.get(link.peer)
        if record is not None and (record.own, record.pairing) == (link.own, link.pairing):
            return record
        return None

    def _peer_record(self, peer):
        link = self._live_link(peer)
        return self._record(link) if link else self._records.get(peer)

    def attached(self, session):
        with self._lock:
            return any(link.session is session and not session._media_revoked
                       for link in self._links.values())

    def supports(self, peer):
        with self._lock:
            return self._live_link(peer) is not None

    def snapshot(self, peer):
        with self._lock:
            pending = self._pending.get(peer)
            if pending is not None and not pending.link.session._media_revoked:
                if pending.state == 'permission_needed':
                    return ApprovalState('permission_needed', request=pending.local_request or pending.request)
                if pending.expired():
                    return ApprovalState('expired', request=pending.local_request or pending.request)
                if pending.local_request is not None:
                    return ApprovalState('waiting', request=pending.local_request, expires_at=pending.expires_at)
                return ApprovalState(pending.state, request=pending.request, expires_at=pending.expires_at,
                                     hear=pending.purpose == 'hear')
            record = self._peer_record(peer)
            if record is not None:
                if record.state == 'approved':
                    return ApprovalState('approved', grant=record.grant, mode=record.mode,
                                         save_pending=self._dirty)
                if record.state == 'provisional':
                    return ApprovalState('confirming', request=record.grant, mode=record.mode,
                                         save_pending=self._dirty)
            if record is not None and record.state in ('dismissed', 'declined'):
                return ApprovalState(record.state, save_pending=self._dirty)
            revoked = record is not None and record.state == 'revoked'
            return ApprovalState(save_pending=self._dirty, revoked=revoked)

    def active_grant(self, key):
        """A durable grant with automatic mode enabled at both ends of this live link."""
        with self._lock:
            link = self._links.get(key)
            if link is not None and not link.session._media_revoked:
                record = self._record(link)
                if (record is not None and record.state == 'approved' and record.mode == 'automatic'
                        and link.remote_grant == record.grant):
                    return record.grant
            return None

    def request_purpose(self, peer, request):
        with self._lock:
            pending = self._pending.get(peer)
            return pending.purpose if pending is not None and pending.request == request else None

    def sound_allowed(self, peer):
        with self._lock:
            record = self._peer_record(peer)
            return (record is not None and record.state == 'approved'
                    and self._sound.get(peer) == record.grant)

    def allow_sound(self, peer):
        with self._lock:
            record = self._peer_record(peer)
            if record is None or record.state != 'approved':
                return False
            previous = self._sound.get(peer)
            self._sound[peer] = record.grant
            if self._save():
                return True
            if previous is None:
                self._sound.pop(peer)
            else:
                self._sound[peer] = previous
            return False

    @staticmethod
    def _send(link, kind, request, **fields):
        if link.session._media_revoked:
            return False
        return bool(link.post({
            'type': 'audio_approval_' + kind,
            'version': 1,
            'scope': protocol.AUDIO_APPROVAL_SCOPE,
            'source': link.own,
            'destination': link.peer,
            'request': request,
            **fields,
        }))

    def _advertise(self, link, *, force=False):
        record = self._record(link)
        if (record is None or record.state in ('dismissed', 'declined')
                or (record.state == 'provisional' and link.peer in self._ack_links)):
            return
        kind = {'approved': 'sync' if record.mode == 'automatic' else 'disabled',
                'provisional': 'check', 'revoked': 'revoke'}[record.state]
        advert = kind, record.grant
        if (force or link.advertised != advert) and self._send(link, *advert):
            link.advertised = advert

    def defer_incoming(self, peer, request, *, reason, expire_now=False):
        """Hold an incoming prompt without starting the 20 s consent timer until shown."""
        with self._lock:
            pending = self._pending.get(peer)
            if (pending is None or pending.state != 'incoming'
                    or pending.request != request or pending.link.session._media_revoked):
                return False
            now = monotonic()
            pending.expiry_reason = reason or 'prompt_unavailable'
            if expire_now:
                pending.expires_at = now
                pending.deferred_since = pending.deferred_since or now
            else:
                pending.expires_at = None
                pending.deferred_since = pending.deferred_since or now
            LOGGER.info('Audio approval prompt deferred: peer=%s request=%s reason=%s expire_now=%s',
                        peer, request, pending.expiry_reason, expire_now)
            return True

    def mark_prompt_shown(self, peer, request):
        """Start the 20 s consent timer once a deferred incoming prompt is visible."""
        with self._lock:
            pending = self._pending.get(peer)
            if (pending is None or pending.state != 'incoming' or pending.expired()
                    or pending.request != request or pending.link.session._media_revoked):
                return None
            if pending.expires_at is None:
                pending.expires_at = monotonic() + CONSENT_SECONDS
                pending.deferred_since = None
                pending.expiry_reason = ''
            return pending.expires_at

    def refresh(self):
        """Retry consent state advertisements that could not enter the link queue."""
        with self._lock:
            if self._dirty and monotonic() >= self._retry_save_at:
                self._save()
            expired = []
            for peer, pending in tuple(self._pending.items()):
                if pending.state == 'incoming' and pending.expired():
                    if self._send(pending.link, 'expired', pending.request):
                        LOGGER.info('Audio approval expired: peer=%s request=%s reason=%s',
                                    peer, pending.request, pending.expiry_reason or 'timeout')
                        del self._pending[peer]
                        expired.append(peer)
                elif pending.state not in ('expired', 'permission_needed') and pending.expired():
                    pending.state = 'expired'
                    LOGGER.info('Audio approval expired: peer=%s request=%s reason=local_timeout',
                                peer, pending.local_request or pending.request)
                    expired.append(peer)
            for link in self._links.values():
                self._advertise(link)
            return expired

    def post_failed(self, session, message):
        """Drop knowledge of a failed advertisement and retry on the next pass."""
        kind, _source, peer, request = protocol.read_audio_approval(message)
        with self._lock:
            for link in self._links.values():
                if link.session is not session:
                    continue
                if link.advertised == (kind, request):
                    link.advertised = None
                if kind == 'ack' and self._ack_links.get(peer) is link:
                    self._ack_links.pop(peer)
                    record = self._record(link)
                    if record is not None and record.state == 'provisional' and record.grant == request:
                        self._forget(peer, record)

    def request(self, peer, *, expired_request=None, purpose='other'):
        with self._lock:
            link = self._live_link(peer)
            pending = self._pending.get(peer)
            if link is None or (pending is not None and not pending.expired()
                                and pending.state != 'permission_needed'):
                return False
            if expired_request is not None:
                state = self.snapshot(peer)
                if (state.state, state.request) != ('expired', expired_request):
                    return False
                purpose = pending.purpose
            record = self._record(link)
            if record is not None and record.state not in ('revoked', 'dismissed', 'declined'):
                return False
            self._advertise(link)
            request = protocol.id_text(token_bytes(16))
            fields = dict(purpose=purpose) if link.names_purpose else {}
            if not self._send(link, 'request', request, **fields):
                LOGGER.info('Audio approval request failed to send: peer=%s request=%s', peer, request)
                return False
            self._pending[peer] = _Pending(link, request, 'waiting', local_request=request, purpose=purpose)
            LOGGER.info('Audio approval request sent: peer=%s request=%s', peer, request)
            return True

    def dismiss_first_visit(self, peer):
        with self._lock:
            link = self._live_link(peer)
            if link is None or self.snapshot(peer).state != 'off' or self._record(link) is not None:
                return False
            record = _Record(link.own, link.pairing, protocol.id_text(token_bytes(16)),
                             'dismissed', 'manual')
            return self._replace(peer, record, fail_closed=True)

    def respond(self, peer, request, *, allow, sound=False):
        with self._lock:
            pending = self._pending.get(peer)
            if (pending is None or pending.state != 'incoming' or pending.expired()
                    or pending.request != request or type(allow) is not bool):
                return False
            if not self._send(pending.link, 'accept' if allow else 'decline', request):
                return False
            if allow:
                pending.state = 'confirming'
                pending.sound = sound and pending.purpose == 'hear'
            else:
                self._pending.pop(peer)
            LOGGER.info('Audio approval answered: peer=%s request=%s decision=%s',
                        peer, request, 'allow' if allow else 'decline')
            return True

    def cancel(self, peer, request):
        with self._lock:
            pending = self._pending.get(peer)
            if pending is not None and pending.local_request == request:
                self._pending.pop(peer)
                self._send(pending.link, 'cancel', pending.request)
                return True
            record = self._peer_record(peer)
            return (record is not None and record.state == 'provisional'
                    and record.grant == request and self.revoke(peer))

    def set_mode(self, peer, mode):
        if mode not in ('automatic', 'manual'):
            raise ValueError('invalid audio mode')
        with self._lock:
            record = self._peer_record(peer)
            if record is None or record.state == 'revoked':
                pending = self._pending.get(peer)
                if mode == 'manual' and pending is not None:
                    if pending.local_request is not None:
                        return self.cancel(peer, pending.local_request)
                    if pending.state == 'confirming':
                        self._pending.pop(peer)
                        self._send(pending.link, 'revoke', pending.request)
                        return True
                return False
            if record.mode == mode:
                return True
            if not self._replace(peer, replace(record, mode=mode), fail_closed=mode == 'manual'):
                return False
            self._advertise_peer(peer)
            return True

    def revoke(self, peer):
        with self._lock:
            record = self._peer_record(peer)
            if record is None or record.state == 'revoked':
                return False
            return self._forget(peer, record)

    def _advertise_peer(self, peer):
        for link in self._links.values():
            if link.peer == peer:
                self._advertise(link)

    def _forget(self, peer, record):
        self._replace(peer, replace(record, state='revoked', mode='manual'), fail_closed=True)
        self._ack_links.pop(peer, None)
        for link in self._links.values():
            if link.peer == peer:
                link.remote_grant = None
        self._advertise_peer(peer)
        return True

    def handle(self, key, message):
        with self._lock:
            link = self._links.get(key)
            if link is None or link.session._media_revoked:
                return False
            read = protocol.read_audio_approval(message)
            if read is None:
                return False
            kind, source, destination, request = read
            if (source, destination) != (link.peer, link.own):
                return False
            peer = link.peer
            record = self._record(link)
            if kind == 'request':
                return self._receive_request(link, request, message.get('purpose', ''))
            if kind in ('sync', 'disabled', 'check', 'missing'):
                return self._reconcile(link, kind, request, record)
            if kind in ('cancel', 'revoke') and record is not None and record.grant == request:
                if record.state == 'revoked':
                    return True
                return self._forget(peer, record)
            pending = self._pending.get(peer)
            if pending is None or pending.expired() or request != pending.request:
                return False
            if kind == 'revoke' and pending.state == 'confirming':
                self._pending.pop(peer)
                return True
            if pending.link is not link:
                return False
            if kind == 'accept' and pending.state == 'waiting':
                new = _Record(link.own, link.pairing, request, 'provisional', 'automatic')
                if not self._replace(peer, new):
                    return False
                self._pending.pop(peer)
                if self._send(link, 'ack', request):
                    self._ack_links[peer] = link
                    LOGGER.info('Audio approval answer received: peer=%s request=%s decision=allow',
                                peer, request)
                else:
                    return self._forget(peer, new)
            elif kind == 'ack' and pending.state == 'confirming':
                new = _Record(link.own, link.pairing, request, 'approved', 'automatic')
                if pending.sound:
                    self._sound[peer] = request
                if not self._replace(peer, new):
                    return False
                self._pending.pop(peer)
                self._advertise_peer(peer)
            elif kind == 'decline' and pending.state == 'waiting':
                self._pending.pop(peer)
                self._replace(peer, _Record(link.own, link.pairing, request, 'declined', 'manual'),
                              fail_closed=True)
                LOGGER.info('Audio approval answer received: peer=%s request=%s decision=decline',
                            peer, request)
            elif kind == 'expired' and pending.state == 'waiting':
                pending.state = 'expired'
                pending.expires_at = None
                LOGGER.info('Audio approval expired by peer: peer=%s request=%s', peer, request)
            elif kind == 'permission_needed' and pending.state == 'waiting':
                pending.state = 'permission_needed'
                pending.expires_at = None
                LOGGER.info('Audio approval needs permission on peer: peer=%s request=%s', peer, request)
            elif kind == 'cancel' and pending.state in ('incoming', 'confirming'):
                self._pending.pop(peer)
            else:
                return False
            return True

    def _reconcile(self, link, kind, request, record):
        peer = link.peer
        if kind == 'missing':
            # A reply can retire only the exact grant advertised on this link.
            if (record is not None and record.state != 'revoked' and record.grant == request
                    and link.advertised is not None and link.advertised[1] == request
                    and link.advertised[0] in ('check', 'sync', 'disabled')):
                return self._forget(peer, record)
            return False
        if record is None or record.state in ('dismissed', 'declined') or record.grant != request:
            self._send(link, 'missing', request)
            return False
        if record.state == 'revoked':
            self._advertise(link, force=True)
            return True
        if kind == 'check':
            if record.state == 'approved':
                self._advertise(link, force=True)
                return True
            return False
        if record.state == 'provisional':
            if not self._replace(peer, replace(record, state='approved')):
                return False
            self._ack_links.pop(peer, None)
        link.remote_grant = request if kind == 'sync' else None
        self._advertise_peer(peer)
        return True

    def _receive_request(self, link, request, purpose=''):
        if request in link.seen_requests or len(link.seen_requests) >= MAX_REQUESTS_PER_LINK:
            return False
        link.seen_requests.add(request)
        peer = link.peer
        pending = self._pending.get(peer)
        record = self._record(link)
        if record is not None and (record.state not in ('revoked', 'dismissed', 'declined') or record.grant == request):
            return False
        if pending is not None and (pending.expired() or pending.state == 'permission_needed'):
            pending = None
        if pending is not None:
            # Both local opt-ins cover the same scope. The smaller identity keeps its request.
            if pending.state != 'waiting' or link.own < peer:
                return False
            if not self._send(link, 'accept', request):
                return False
            state = 'confirming'
            LOGGER.info('Audio approval request received: peer=%s request=%s state=%s', peer, request, state)
        else:
            perm = self._local_permission_check() if callable(self._local_permission_check) else None
            if perm == 'not_determined':
                sent = self._send(link, 'permission_needed', request)
                LOGGER.info('Audio approval request received: peer=%s request=%s action=permission_needed sent=%s',
                            peer, request, sent)
                return bool(sent)
            state = 'incoming'
        expires_at = monotonic() + (CONSENT_SECONDS if state == 'incoming' else APPROVAL_TIMEOUT)
        deferred_since = None
        expiry_reason = ''
        if state == 'incoming' and callable(self._prompt_visibility):
            try:
                can_show, reason = self._prompt_visibility()
            except Exception:
                can_show, reason = False, 'prompt_check_failed'
            if not can_show:
                now = monotonic()
                expiry_reason = reason or 'prompt_unavailable'
                deferred_since = now
                expires_at = now if expiry_reason == 'no_window_server' else None
                LOGGER.info('Audio approval request received: peer=%s request=%s state=incoming deferred_reason=%s',
                            peer, request, expiry_reason)
            else:
                LOGGER.info('Audio approval request received: peer=%s request=%s state=incoming', peer, request)
        elif state == 'incoming':
            LOGGER.info('Audio approval request received: peer=%s request=%s state=incoming', peer, request)
        self._pending[peer] = _Pending(
            link, request, state, local_request=pending.local_request if pending else None,
            expires_at=expires_at, deferred_since=deferred_since, expiry_reason=expiry_reason, purpose=purpose)
        return True
