"""Desktop adapters for the signed group service; this module imports no native GUI code."""

import copy
import logging
import sys
import threading
import weakref

from core import peerlist, portable_runtime, protocol
from core import group_crypto
from core.group_store import GroupStore, PortableGroupStore, ProtectedIdentityError, portable_seed, protected_seed
from core.i18n import N_

LOGGER = logging.getLogger("Beamer")
CAPABILITY = "group_intro_v1"
MESSAGE_TYPES = frozenset(("group_identity", "group_setup", "group_intro", "group_exchange",
    "group_remove", "group_ack", "group_sync", "group_ready", "group_restore"))

RESEND_SECONDS = 5
UNLOCK_SECONDS = 15
_permission_stores = weakref.WeakValueDictionary()


GROUP_STORAGE_UNAVAILABLE = N_("Groups unavailable: protected identity storage or group journal could not be opened. Quit and reopen Beamer. If this continues, contact Beamer support. Keep your existing settings.")
MAC_IDENTITY_UNAVAILABLE = N_("Groups unavailable: macOS could not open Beamer's protected identity. Unlock your login keychain in Keychain Access, then quit and reopen Beamer. If this started after a test build, reinstall a Developer ID signed Beamer build. Keep your existing settings.")
GROUP_JOURNAL_UNAVAILABLE = N_("Groups unavailable: the saved group data could not be opened. Quit Beamer, check that its settings folder is writable, then reopen it. If this continues, contact Beamer support. Keep your existing settings.")


def remember_settings(path, settings, *, committed=False):
    """Keep only public recovery consent; never acquire a group-service lock during a settings write."""
    store = _permission_stores.get(str(path.parent.resolve()))
    if store is None:
        return
    with store.lock:
        try:
            saved = store.load()
        except ValueError:
            LOGGER.warning("Group permissions could not be read; writing them again from the settings")
            saved = {}
        for entry in settings.get("peers", []):
            if not entry.get("group_id") or not entry.get("group_key"):
                continue
            previous = saved.get(entry["id"], {})
            if not isinstance(previous, dict):
                previous = {}
            value = {"group": entry["group_id"], "key": entry["group_key"]}
            for right in ("send", "allow_drive"):
                allowed = entry.get(right) is True and entry.get("in_use", True) is True
                value[right] = allowed and (committed or previous.get(right) is True)
            saved[entry["id"]] = value
        store.save(saved)


def peer_text(peer):
    return protocol.id_text(peer) if isinstance(peer, bytes) else peer


def payload_allowed(entry, message, *, outgoing=False):
    if not isinstance(entry, dict):
        return False
    if peerlist.shares(entry):
        return True
    kind = message.get("type") if isinstance(message, dict) else None
    if kind in MESSAGE_TYPES or kind in protocol.INPUT_TYPES or kind in (
            protocol.MSG_FOCUS, protocol.MSG_ACCEPT, protocol.MSG_REFUSE, protocol.MSG_ACCEPTS,
            protocol.MSG_SWITCH, protocol.MSG_PING, protocol.MSG_ACK,
            protocol.MSG_CROSSING_HOLD, protocol.MSG_CROSSING_HOLD_RESULT):
        return True
    # Group enrolment never delegates clipboard, files, commands, settings, media or capture.
    return False


def pending(book, entry):
    ident = entry.get("id") or None
    if entry.get("group_id"):
        return not book.group_input_allowed(ident)
    runtime = getattr(book, "group_runtime", None)
    return ident is not None and runtime is not None and runtime.unreconciled(entry)


class GroupRuntime:
    def __init__(self, descriptor, path, book, send, changed, *, seed_provider=None, service_factory=None):
        self.book, self._send, self._changed = book, send, changed
        self.service = None
        self._activation_ready = False
        self._seed_pending = False
        self.reason = GROUP_STORAGE_UNAVAILABLE
        self._lock = threading.RLock()
        self._allowed = frozenset()
        self._blocked = frozenset()
        self._caps = {}
        self._routes = {}
        self._timer = None
        self._records = None
        self._locked = self._relink = False
        self._arguments = descriptor, path, book, service_factory
        self._seed_provider = seed_provider or protected_seed
        self._view = {"enabled": False, "reason": self.reason, "groups": [], "pending": [], "peers": []}
        self.store = GroupStore(path)
        self.permissions = GroupStore(path.with_name("group-permissions.json"))
        if not descriptor.get("id"):
            # No machine id means settings.json could not be read: no identity is minted and no
            # journal written beside a file the user may be about to restore.
            book.group_runtime = self
            return
        if sys.platform.startswith("linux") and seed_provider is None:
            # A private session bus may never receive the Secret Service activation reply.
            # Keep that wait off the GUI thread; the runtime remains disabled until setup ends.
            book.group_runtime = self
            self._seed_pending = True
            threading.Thread(target=self._initialize_async, args=(descriptor, path, book, service_factory),
                             name="Beamer-groups", daemon=True).start()
            return
        self._initialize(descriptor, path, book, seed_provider, service_factory)

    def _initialize_async(self, descriptor, path, book, service_factory):
        try:
            self._unlock()
        finally:
            with self._lock:
                self._seed_pending = False
                for peer, routes in self._routes.items():
                    if not routes:
                        continue
                    caps = frozenset().union(*routes.values())
                    if CAPABILITY in caps:
                        self.on_link(peer)
                        self._caps[peer] = caps
        if self.enabled:
            self._changed()

    @staticmethod
    def _identity(state, descriptor):
        previous = state.get("identity", {})
        if not previous and not state.get("protected_id"):
            candidates = {member.get("id"): member for group in state.get("groups", {}).values()
                          for member in group.get("members", {}).values()
                          if member.get("id") not in state.get("pins", {})}
            if len(candidates) == 1:
                previous = next(iter(candidates.values()))
        return state.get("protected_id", previous.get("id", descriptor["id"])), state.get("protected_key", previous.get("key"))

    def _unlock(self):
        descriptor, path, book, service_factory = self._arguments

        def provider(*arguments):
            return seed
        try:
            if portable_runtime.enabled():
                provider = self._seed_provider
            else:
                identity_id, _ = self._identity(GroupStore(path).load(), descriptor)
                if protocol.read_id(identity_id) is not None:
                    seed = self._seed_provider(identity_id, path)
        except Exception as error:
            failure = error

            def provider(*arguments):
                raise failure
        with self._lock:
            self._initialize(descriptor, path, book, provider, service_factory)

    def _initialize(self, descriptor, path, book, seed_provider, service_factory):
        store = GroupStore(path)
        permissions = GroupStore(path.with_name("group-permissions.json"))
        stage = 'startup'
        vault = None
        try:
            if portable_runtime.enabled():
                vault = portable_runtime.store
                if vault is None or not vault.is_unlocked:
                    raise ValueError('Portable settings are locked')
                store = PortableGroupStore(path, vault, 'journal')
                permissions = PortableGroupStore(path.with_name('group-permissions.json'), vault, 'permissions')
            stage = 'journal'
            state = store.load()
            seed_provider = seed_provider or protected_seed
            identity_id, expected_key = self._identity(state, descriptor)
            if protocol.read_id(identity_id) is None:
                raise ValueError("Protected identity reference is invalid")
            stage = 'identity'
            seed = (portable_seed(vault, identity_id, path, expected_key, seed_provider)
                    if vault is not None else seed_provider(identity_id, path))
            public_key = group_crypto.public_key(seed)
            if expected_key and public_key != expected_key:
                raise ValueError("The retained signing identity is unavailable")
            state["protected_id"] = identity_id
            state["protected_key"] = public_key
            stage = 'journal'
            store.save(state)
            stage = 'startup'
            service_choices = {}
            if service_factory is None:
                from core.group_pairing import GroupService
                service_factory = GroupService
                service_choices["recovery_permissions"] = permissions.load
            self.permissions = permissions
            service = service_factory(descriptor, seed, store.load, store.save,
                book.peers, self._install, self._forget, self._send, **service_choices)
            service.recovery_permissions = permissions.load
            with self._lock:
                _permission_stores[str(path.parent.resolve())] = permissions
                remember_settings(path, {"peers": book.peers()}, committed=True)
                self.store, self.permissions = store, permissions
                self._refresh(service)
                self.reason = ""
                self.service = service
                self._records = None
                self._relink = self._relink or self._locked
                self._locked = False
                self._activation_ready = True
        except Exception as error:
            with self._lock:
                self.service = None
                self._activation_ready = False
                self.reason = (MAC_IDENTITY_UNAVAILABLE if isinstance(error, ProtectedIdentityError)
                               else GROUP_JOURNAL_UNAVAILABLE if stage == 'journal'
                               else GROUP_STORAGE_UNAVAILABLE)
                self._allowed = frozenset()
                self._blocked = frozenset()
                self._view = {"enabled": False, "reason": self.reason, "groups": [], "pending": [], "peers": []}
                self._locked = (stage == 'identity' and vault is None
                                and not isinstance(error, (ValueError, ImportError)))
                self._records = self._journal(state) if self._locked else None
                if self._locked:
                    self._start_timer(UNLOCK_SECONDS)
        book.group_runtime = self

    @staticmethod
    def _journal(state):
        from core.group_pairing import GroupRecords
        try:
            return GroupRecords(state)
        except ValueError:
            return None

    @property
    def enabled(self):
        return self._activation_ready

    @property
    def capability_available(self):
        # Offer on links opened during the lookup; existing handshakes cannot gain capabilities later.
        return self._activation_ready or self._seed_pending

    def _held(self, peer, check):
        records, ident = self._records, peer_text(peer)
        if records is None:
            return False
        entry = next((item for item in self.book.read() if item.get("id") == ident), None)
        return entry is not None and getattr(records, check)(entry)

    def allowed(self, peer):
        if not self.enabled:
            return self._held(peer, "made_by_hand")
        return peer_text(peer) in self._allowed

    def take_relink(self):
        with self._lock:
            relink, self._relink = self._relink, False
            return relink

    def blocked(self, peer):
        if not self.enabled:
            return self._held(peer, "held_back")
        ident = peer_text(peer)
        if ident in self._blocked:
            return True
        service = self.service
        if not getattr(service, 'state', {}).get('groups'):
            return False
        entry = next((item for item in self.book.peers() if item['id'] == ident), None)
        if entry is not None and service.recovering_pair(entry):
            return True
        if entry is None or entry.get('group_id'):
            return False
        if service.recovery_candidate(ident):
            return True
        routes = self._routes.get(ident, {})
        if routes and not any(CAPABILITY in caps for caps in routes.values()):
            return False
        return service._verified_tokens.get(ident) != group_crypto.digest(entry.get('token', ''))

    def unreconciled(self, entry):
        if not self.enabled or entry.get("group_id") or not getattr(self.service, "state", {}).get("groups"):
            return False
        return self.service.recovery_candidate(entry["id"]) or self.service.recovering_pair(entry)

    def view(self):
        if not self.enabled:
            return {"enabled": False, "reason": self.reason, "groups": [], "pending": [], "peers": []}
        return copy.deepcopy(self._view)

    def _start_timer(self, seconds):
        if self._timer is None:
            self._timer = threading.Timer(seconds, self._timed)
            self._timer.name = "Beamer-groups"
            self._timer.daemon = True
            self._timer.start()

    def _timed(self):
        with self._lock:
            self._timer = None
        self.tick()

    def tick(self):
        if not self.enabled:
            if self._locked:
                self._unlock()
                if self.enabled:
                    self._changed()
            return
        try:
            self.call("flush")
        except Exception:
            LOGGER.warning("A waiting group request could not be sent again", exc_info=True)

    def _refresh(self, service=None):
        service = service or self.service
        entries = self.book.peers()
        self._blocked = frozenset(entry["id"] for entry in entries if service.locally_forgotten(entry))
        self._blocked = self._blocked | frozenset(entry['id'] for entry in entries
            if getattr(service, 'recovering_pair', lambda _: False)(entry))
        self._allowed = frozenset(entry["id"] for entry in entries if service.allowed(entry["id"])
            and (not entry.get("group_id") or CAPABILITY in self._caps.get(entry["id"], ())))
        self._view = {"enabled": True, "reason": "", "self_id": getattr(service, 'id', None), "groups": service.status(),
            "pending": service.pending(),
            "peers": [{"id": entry["id"], "name": peerlist.label_for(entries, token=entry.get("token")) or entry.get("name", ""),
                       "available": CAPABILITY in self._caps[entry["id"]] if entry["id"] in self._caps else None}
                      for entry in entries if entry.get("in_use", True) is True]}
        if getattr(service, "waiting", lambda: False)():
            self._start_timer(RESEND_SECONDS)

    def call(self, name, *arguments, **choices):
        with self._lock:
            if not self._activation_ready:
                raise ValueError(self.reason)
            try:
                result = getattr(self.service, name)(*arguments, **choices)
            finally:
                try:
                    self._refresh()
                except Exception:
                    self._allowed = frozenset()
                    raise
                finally:
                    self._changed()
            return result

    def on_link(self, peer):
        if self.enabled:
            ident = peer_text(peer)
            self._caps[ident] = frozenset((CAPABILITY,))
            self._allowed = self._allowed - {ident}
            try:
                self.call("on_link", ident)
            except Exception:
                self._allowed = self._allowed - {ident}

    def connection(self, peer, up, caps=(), *, route="outbound"):
        ident = peer_text(peer)
        with self._lock:
            routes = self._routes.setdefault(ident, {})
            if up:
                routes[route] = frozenset(caps)
            else:
                routes.pop(route, None)
            aggregate = frozenset().union(*routes.values())
            if up and CAPABILITY in caps:
                self.on_link(ident)
                self._caps[ident] = aggregate
                return
            if aggregate:
                self._caps[ident] = aggregate
            else:
                self._caps.pop(ident, None)
            if CAPABILITY not in aggregate:
                self._allowed = self._allowed - {ident}
                if self.enabled:
                    self.call('on_unlink', ident)
                    return
            if self.enabled:
                self._refresh()
                self._changed()

    def handle(self, peer, message):
        if (not self.enabled or not isinstance(message, dict) or not isinstance(message.get("type"), str)
                or message["type"] not in MESSAGE_TYPES):
            return False
        try:
            return bool(self.call("handle", peer_text(peer), message))
        except Exception:
            return False

    def recovery_messages(self):
        if not self.enabled:
            return []
        return self.service.recovery.messages()

    def recovery_receive(self, message, address):
        if not self.enabled:
            return False
        with self._lock:
            result = self.service.recovery.receive(message, address)
            self._refresh()
            if result:
                self._changed()
            return result

    def forget_pair(self, token):
        entry = next((peer for peer in self.book.peers() if peer.get("token") == token), None)
        if entry is None:
            return
        if self.enabled:
            try:
                self.call("forget_pair", entry["id"])
            finally:
                if self.service.locally_forgotten(entry):
                    self._blocked = self._blocked | {entry["id"]}
        elif self._records is not None:
            with self._lock:
                if self.enabled:
                    return self.forget_pair(token)
                records = self._journal(self.store.load())
                if records is None:
                    raise ValueError("Open the group journal before forgetting a group member")
                records.withdraw(records.state, entry["id"], group_crypto.digest(token))
                self.store.save(records.state)
                self._records = records
        elif entry.get("group_id"):
            raise ValueError("Open the group journal before forgetting a group member")

    def _install(self, entry):
        with self.book.lock:
            settings = copy.deepcopy(self.book._load())
            entry = copy.deepcopy(entry)
            recovery = entry.pop('group_recovery_consent', None)
            if recovery is not None:
                current = next((peer for peer in settings['peers'] if peer.get('id') == entry['id']), None)
                if (recovery.get('current_token') is not None and (current is None
                        or group_crypto.digest(current['token']) != recovery['current_token'])):
                    raise ValueError('The pairing changed during recovery')
                previous = next((peer for peer in settings['peers'] if peer.get('id') == recovery['previous']), None)
                expected = recovery['old_token']
                if not isinstance(expected, str):
                    raise ValueError('Recovery expected pairing state is invalid')
                if previous is None and expected and (current is None or current.get('token') != entry['token']):
                    raise ValueError('The pairing changed during recovery')
                saved = self.permissions.load().get(recovery['previous'], {})
                valid = (isinstance(saved, dict) and saved.get('group') == entry['group_id']
                         and saved.get('key') == entry['group_key'])
                for right in ('send', 'allow_drive'):
                    entry[right] = entry.get(right) is True and valid and saved.get(right) is True
                    if previous is not None:
                        entry[right] = (entry[right] and previous.get(right) is True
                                        and previous.get('in_use', True) is True)
                if previous is not None and previous.get('token') != entry['token']:
                    if group_crypto.digest(previous['token']) != expected:
                        raise ValueError('The pairing changed during recovery')
                    peerlist.remove_peer(settings, previous['token'])
                if entry.get('group_existing') is True:
                    entry['group_restore_permissions'] = {right: entry.get(right) is True
                                                          for right in ('send', 'allow_drive')}
            existing = next((peer for peer in settings["peers"] if peer.get("id") == entry.get("id")), None)
            if existing is not None:
                if existing.get("token") == entry.get("token"):
                    if entry.get("group_existing") is True:
                        for field in ("group_id", "group_key", "group_sponsor", "group_generation", "group_existing"):
                            existing[field] = copy.deepcopy(entry[field])
                        if "group_restore_permissions" in entry:
                            for right in ("send", "allow_drive"):
                                existing[right] = (existing.get(right) is True
                                    and entry["group_restore_permissions"].get(right) is True)
                        self.book._save(settings)
                    return
                raise ValueError("That machine is already paired")
            if len(settings["peers"]) >= protocol.MAX_PEERS:
                raise ValueError("The paired machines list is full")
            saved = dict(entry, clipboard_send=False, clipboard_receive=False, files=False, side="",
                side_set_at=0, side_by="", paired_at=int(entry.get("paired_at", 0)), linked=False,
                from_1_4=False, hw="", paired_with=[], in_use=True, jump_key="",
                ways={"edge": False, "thirds": [], "edges": [], "corner": False, "corners": [], "notch": False})
            saved.setdefault("name", "")
            saved.setdefault("host", "")
            saved.setdefault("send", False)
            saved.setdefault("allow_drive", False)
            settings["peers"].append(saved)
            settings["zones"] = [zone for zone in settings["zones"] if zone.get("peer") != saved["id"]]
            self.book._save(settings)

    def _forget(self, peer_id):
        with self.book.lock:
            settings = copy.deepcopy(self.book._load())
            peer = next((entry for entry in settings["peers"] if entry.get("id") == peer_id), None)
            if peer is not None:
                peerlist.remove_peer(settings, peer["token"])
                self.book._save(settings)


def descriptor(identity):
    return {"id": peer_text(identity["id"]), "name": identity["name"],
            "platform": identity["platform"], "port": identity["port"]}
