import hmac
import socket
import time

from . import protocol
from .i18n import tr
from .link import LinkEnded, OutboundLink
from .secure_desktop import SECURE_PORT
from .secure_grants import Grant, Pair
from .secure_key_store import DriverStore


class SecureInputOff(LinkEnded):
    outranks_ordinary = True


class ServiceKeyLink(OutboundLink):
    uses_secure_service = True

    def __init__(self, *args, service_keys=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._service_keys = DriverStore() if service_keys is None else service_keys
        self._service_pair = None

    def _grant(self, identity, entry, host):
        try:
            target = self._target(entry) if entry else None
            if not target or target[0] != host or target[1] == SECURE_PORT or entry["token"] != self.token:
                raise ValueError()
            pair = Pair.at_driver(identity, entry)
            grant = self._service_keys.load(pair)
            if grant is None:
                raise KeyError()
            if not isinstance(grant, Grant) or grant.pair != pair:
                raise ValueError()
            return grant
        except KeyError:
            raise SecureInputOff(tr("{name} is locked or asking for permission, or Beamer is closed there. To control it while it is locked, update both computers and approve secure input again.").format(name=self._name(entry)), "stopped") from None
        except Exception:
            raise protocol.AuthenticationError() from None

    def _current_grant(self, host):
        try:
            return self._grant(self._identity(), self.entry(), host)
        except (Exception, LinkEnded):
            raise protocol.AuthenticationError() from None

    def _tick(self, now):
        checked = self._checked_at
        super()._tick(now)
        if self._secure_endpoint and self._checked_at != checked:
            current = self._current_grant(self._dialled_to)
            if (current.pair != self._service_pair or self._session is None
                    or not hmac.compare_digest(protocol.key_id(current.token), self._session.key_id)):
                raise protocol.AuthenticationError()

    def _handshake(self, sock, entry, host, deadline, direct, port=None):
        self._service_pair = None
        if not self._secure_endpoint:
            if port == SECURE_PORT:
                raise protocol.AuthenticationError()
            return super()._handshake(sock, entry, host, deadline, direct, port)
        if direct or self.via_tunnel or port != SECURE_PORT:
            raise protocol.AuthenticationError()
        identity = self._identity()
        grant = self._grant(identity, entry, host)
        session = protocol.LinkSession(grant.token, protocol.ROLE_INITIATOR)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.sendall(session.preamble())
        session.accept_preamble(protocol.recv_link_preamble(sock, deadline))
        self._own_caps = frozenset()
        hello = protocol.hello_v6(protocol.read_id(grant.pair.driver), identity["name"], grant.pair.platform,
                                  identity["app"], [], int(identity.get("port") or 0), ping_rtt=True)
        sock.settimeout(max(0.001, deadline - time.monotonic()))
        protocol.send_msg(sock, session, hello)
        welcome = protocol.read_welcome(protocol.recv_first_msg(sock, session, deadline))
        if (welcome["id"] != protocol.read_id(grant.pair.pc) or welcome["platform"] != "windows"
                or welcome["caps"] or not welcome["accepts"]):
            raise protocol.AuthenticationError()
        current = self._current_grant(host)
        if current.pair != grant.pair or not hmac.compare_digest(current.key, grant.key):
            raise protocol.AuthenticationError()
        self._service_pair = grant.pair
        return dict(welcome, session=session, own_caps=())
