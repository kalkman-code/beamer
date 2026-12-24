import base64
import hmac
import threading
import time

from nacl.exceptions import CryptoError
from nacl.secret import Aead

from . import easy_pair, pairing, protocol
from .secure_desktop import SECURE_PORT
from .secure_grants import Grant


_OFFER = "secure_input_offer_v2"


class EnrolmentError(ValueError):
    pass


class _Approval:
    def __init__(self, pair, *, on_pc, clock):
        self._lock = threading.RLock()
        self._pair = pair
        own = pair.pc if on_pc else pair.driver
        self._peer = pair.driver if on_pc else pair.pc
        self._peer_platform = pair.platform if on_pc else "windows"
        self._window = easy_pair.EasyPairWindow(
            own, protocol.read_id(own), "windows" if on_pc else pair.platform, SECURE_PORT,
            context=pair.context() + b"/", clock=clock)
        self._pending = None

    def cancel(self):
        with self._lock:
            self._pending = None
            self._window.cancel()

    def _refuse(self):
        self.cancel()
        raise EnrolmentError("secure input enrolment failed") from None

    def offer(self):
        with self._lock:
            if self._window.state != "searching":
                self._refuse()
            return pairing.encode({"type": _OFFER, "nearby": self._window.window})

    def select(self, offer):
        with self._lock:
            data = pairing.decode(offer) if isinstance(offer, bytes) else None
            if (not data or set(data) != {"beamy", "type", "nearby"} or data["type"] != _OFFER
                    or not easy_pair.window_ok(data["nearby"])):
                self._refuse()
            try:
                self._window.select({
                    "id": self._peer, "name": self._peer, "platform": self._peer_platform,
                    "nearby": data["nearby"], "pair_modes": easy_pair.PAIR_MODES.copy(),
                    "port": SECURE_PORT, "address": self._peer, "reply_port": SECURE_PORT,
                })
            except pairing.PairingError:
                self._refuse()

    def messages(self):
        with self._lock:
            if not self._window.active:
                self._pending = None
            return [pairing.encode(message) for message in self._window.messages()]

    def receive(self, packet):
        with self._lock:
            data = pairing.decode(packet) if isinstance(packet, bytes) else None
            if (not data or not isinstance(data.get("type"), str)
                    or data["type"] not in easy_pair.EASY_TYPES):
                self._refuse()
            self._window.receive(data, self._peer)
            if not self._window.active:
                self._refuse()

    @property
    def active(self):
        with self._lock:
            return self._window.active

    @property
    def comparison(self):
        with self._lock:
            if self._window.state == "confirm":
                return self._window.sas, self._window.attempt
            return None

    def confirm(self, digits, attempt):
        with self._lock:
            try:
                self._window.approve(digits, attempt)
            except pairing.PairingError:
                self._refuse()

    @property
    def ready(self):
        with self._lock:
            if not self._window.active:
                self._pending = None
            return self._window.ready

    def _box(self):
        if not self.ready:
            self._refuse()
        return Aead(base64.urlsafe_b64decode(self._window.token + "="))

    def _aad(self, purpose):
        return self._pair.context() + b"/" + self._window.attempt.encode("ascii") + b"/" + purpose

    def _open(self, packet, purpose, size):
        if not isinstance(packet, bytes) or len(packet) != Aead.NONCE_SIZE + size + Aead.MACBYTES:
            self._refuse()
        try:
            return self._box().decrypt(packet, self._aad(purpose))
        except CryptoError:
            self._refuse()


class ServiceApproval(_Approval):
    def __init__(self, pair, *, clock=time.monotonic):
        super().__init__(pair, on_pc=True, clock=clock)

    def issue(self):
        with self._lock:
            if self._pending is not None:
                self._refuse()
            box = self._box()
            self._pending = Grant.issue(self._pair)
            return bytes(box.encrypt(self._pending.key, self._aad(b"grant")))

    def finish(self, receipt, commit):
        with self._lock:
            grant = self._pending
            if grant is None:
                self._refuse()
            saved = self._open(receipt, b"saved", protocol.KEY_ID_SIZE)
            if not hmac.compare_digest(saved, protocol.key_id(grant.token)):
                self._refuse()
            active = bytes(self._box().encrypt(protocol.key_id(grant.token), self._aad(b"active")))
            self.cancel()
            commit(grant)
            return active


class DriverApproval(_Approval):
    def __init__(self, pair, *, clock=time.monotonic):
        super().__init__(pair, on_pc=False, clock=clock)
        self._received = False

    def _keep(self, grant, store, *, waiting):
        store.save(grant, waiting=waiting)
        stored = store.load(self._pair, waiting=waiting)
        if (stored is None or stored.pair != self._pair
                or not hmac.compare_digest(stored.key, grant.key)):
            self._refuse()

    def accept(self, packet, store):
        with self._lock:
            if self._pending is not None:
                self._refuse()
            grant = Grant(self._pair, self._open(packet, b"grant", protocol.TOKEN_SIZE))
            self._received = True
            try:
                self._keep(grant, store, waiting=True)
                receipt = bytes(self._box().encrypt(protocol.key_id(grant.token), self._aad(b"saved")))
            except BaseException:
                self.abandon(store)
                raise
            self._pending = grant
            return receipt

    def complete(self, packet, store):
        with self._lock:
            grant = self._pending
            if grant is None:
                self._refuse()
            active = self._open(packet, b"active", protocol.KEY_ID_SIZE)
            if not hmac.compare_digest(active, protocol.key_id(grant.token)):
                self._refuse()
            self._keep(grant, store, waiting=False)
            self.cancel()

    def abandon(self, store):
        with self._lock:
            self.cancel()
            if self._received:
                store.forget_waiting(self._pair)
