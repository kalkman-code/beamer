"""Opt-in delegated enrolment over existing authenticated Beamer links.

The relay authenticates grants, never transports pair secrets. Native adapters own
protected key storage and durable writes; no discovery or anonymous listener is used.
"""

import base64
import copy
import hmac
import hashlib
import ipaddress
import secrets
import threading
import time

from core import group_crypto as crypto, pairing, protocol
from core.i18n import tr

CAPABILITY = "group_intro_v1"
CLOCK_SKEW_SECONDS = 120
TYPES = frozenset("group_" + name for name in (
    "identity", "setup", "intro", "exchange", "remove", "ack", "sync", "ready", "restore"))


class GroupError(ValueError):
    pass


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _bytes(value, length):
    if not isinstance(value, str):
        raise GroupError("Invalid group encoding")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise GroupError("Invalid group encoding") from None
    if len(raw) != length or _b64(raw) != value:
        raise GroupError("Invalid group encoding")
    return raw


def _identifier(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def _desktop(desc):
    return desc["platform"] in ("macos", "windows", "linux")


def _descriptor(value):
    if not isinstance(value, dict) or set(value) != {"id", "name", "platform", "port", "key"}:
        raise GroupError("Invalid group descriptor")
    if protocol.read_id(value["id"]) is None:
        raise GroupError("Invalid machine identity")
    _bytes(value["key"], 32)
    if (not isinstance(value["name"], str) or not value["name"].strip() or len(value["name"]) > 64
            or value["platform"] not in ("macos", "windows", "linux", "android", "ios")
            or type(value["port"]) is not int):
        raise GroupError("Invalid group descriptor")
    if (_desktop(value) and not 1 <= value["port"] <= 65535) or (not _desktop(value) and value["port"] != 0):
        raise GroupError("Invalid group role")
    return copy.deepcopy(value)


class GroupRecords:
    def __init__(self, state):
        if not isinstance(state, dict) or state.get("v", 1) != 1:
            raise GroupError("Group journal is unavailable")
        self.state = copy.deepcopy(state)
        self.state["v"] = 1
        for key in ("pins", "groups", "transactions", "offers", "revocations", "acks", "receipts", "used", "setup_receipts", "setup_history", "forgotten", "restorations", "bootstraps", "joins"):
            self.state.setdefault(key, {})
            if not isinstance(self.state[key], dict):
                raise GroupError("Invalid group journal")

    def _denied(self, gid, key):
        return any(e["body"]["group"] == gid and e["body"]["key"] == key
                   for e in self.state["revocations"].values())

    def recovering_pair(self, entry):
        digest = crypto.digest(entry.get('token', ''))
        for restore in self.state['restorations'].values():
            if restore.get('outgoing'):
                continue
            if (entry['id'] == restore.get('replace') and digest == restore.get('old_token')
                    or entry['id'] == restore.get('owner_previous') and digest == restore.get('owner_old_token')):
                return True
        for tx in self.state['bootstraps'].values():
            if (not tx.get('outgoing') and tx['previous']['id'] == entry['id']
                    and tx.get('committed') and not tx.get('stored') and digest == tx.get('old_token')):
                return True
        return False

    def locally_forgotten(self, entry):
        forgotten = self.state["forgotten"].get(entry["id"])
        return bool(forgotten and (entry.get("group_id") or forgotten == crypto.digest(entry.get("token", ""))))

    def _sponsor_denied(self, gid, sponsor):
        g = self.state["groups"].get(gid, {})
        desc = g.get("members", {}).get(sponsor, g.get("former_members", {}).get(sponsor, {}))
        return self._denied(gid, desc.get("key"))

    @staticmethod
    def _cancel_join(state, request_id):
        join = state['joins'][request_id]
        join['cancelled'] = True
        for setup in join.get('setups', [join['setup']]):
            if setup is None:
                continue
            state['used'][setup] = 'refused'
            state['offers'].pop(setup, None)
        for iid in join['started'].values():
            tx = state['transactions'].get(iid)
            if tx is not None and not tx.get('stored'):
                state['used'][iid] = 'refused'
                del state['transactions'][iid]

    @staticmethod
    def withdraw(s, peer_id, digest):
        s["forgotten"][peer_id] = digest
        for rid, join in s['joins'].items():
            if peer_id == join['member']['id'] or peer_id in join['targets']:
                GroupRecords._cancel_join(s, rid)
        for rid, endpoints in list(s["setup_history"].items()):
            if peer_id in endpoints:
                s["used"][rid] = "forgotten"
                del s["setup_history"][rid]
        for iid, tx in list(s["transactions"].items()):
            if any(tx["grant"][role]["id"] == peer_id for role in ("issuer", "member", "target")):
                s["used"][iid] = "forgotten"
                del s["transactions"][iid]
        for field in ("offers", "setup_receipts"):
            for rid, offer in list(s[field].items()):
                body = offer["event"]["body"]
                if peer_id in (body["owner"]["id"], body["member"]["id"]):
                    s["used"][rid] = "forgotten"
                    del s[field][rid]

    def held_back(self, entry):
        ident = entry["id"]
        return (self.locally_forgotten(entry) or self.recovering_pair(entry)
                or not entry.get("group_id") and any(
                    ident in group["members"] and self._denied(gid, group["members"][ident]["key"])
                    for gid, group in self.state["groups"].items()))

    def made_by_hand(self, entry):
        gid, key = entry.get("group_id"), entry.get("group_key")
        member = self.state["groups"].get(gid, {}).get("members", {}).get(entry["id"], {})
        return (entry.get("group_existing") is True and key is not None and member.get("key") == key
                and entry["id"] not in self.state["forgotten"] and not self.held_back(entry)
                and not self._denied(gid, key) and not self._denied(gid, self.state.get("protected_key"))
                and not self._sponsor_denied(gid, entry.get("group_sponsor")))


class GroupService(GroupRecords):
    def __init__(self, descriptor, seed, load, save, peers, install, forget, send, clock=time.time, recovery_permissions=None):
        self.identity = _descriptor(dict(descriptor, key=crypto.public_key(seed)))
        self.id, self.seed = self.identity["id"], seed
        self._save, self._peers, self._install, self._forget, self._send, self.clock = save, peers, install, forget, send, clock
        self.lock = threading.RLock()
        super().__init__(load())
        self._challenges, self._verified, self._ready = {}, {}, set()
        self._verified_tokens = {}
        self._checkpoints = set()
        self._echoes = {}
        self._answered = {}
        self.enabled = True
        self.recovery_permissions = recovery_permissions or (lambda: self.state.get("permissions", {}))
        def remember_identity(s):
            for gid, group in s["groups"].items():
                owner = group["members"].get(group["owner"], {})
                if (owner.get("key") == self.identity["key"] and owner.get("id") != self.id
                        and owner.get("id") not in s["forgotten"] and not self._denied(gid, owner.get("key"))):
                    old_id = group["owner"]
                    group.setdefault("former_members", {})[old_id] = owner
                    group["members"].pop(old_id, None)
                    group["members"][self.id] = self.identity
                    group["owner"] = self.id
                    group["authorities"][self.id] = copy.deepcopy(group["authorities"][old_id])
            s["identity"] = self.identity
        self._commit(remember_identity)
        # A durable denial must survive a crash between journal and settings writes.
        self._enforce()
        self._expire_pending()
        from core.group_recovery import OwnerRecovery
        self.recovery = OwnerRecovery(self)
        self.recovery.resume()

    def _commit(self, change):
        before = self.state
        updated = copy.deepcopy(before)
        change(updated)
        self._save(updated)
        self.state = updated

    def _peer(self, peer):
        return next((p for p in self._peers() if p.get("id") == peer and p.get("in_use", True)), None)

    def _check_identity(self, peer_id, key):
        if (protocol.read_id(peer_id) is None
                or (peer_id == self.id and key != self.identity['key'])):
            raise GroupError('The identity conflicts with this installation')
        retained = [self.state['pins'].get(peer_id)]
        for group in self.state['groups'].values():
            retained.extend(group.get(field, {}).get(peer_id) for field in ('members', 'former_members'))
        if any(descriptor is not None and descriptor.get('key') != key for descriptor in retained):
            raise GroupError('The identity conflicts with a retained key')

    def _pin(self, peer):
        desc = self.state["pins"].get(peer)
        if desc is None or peer not in self._verified:
            raise GroupError("The device has not proved its group identity")
        if self._verified[peer] != desc["key"]:
            raise GroupError("The device identity changed")
        return desc

    def _desktop(self):
        if not _desktop(self.identity):
            raise GroupError("Only a desktop can manage a group")

    def _group(self, gid):
        value = self.state["groups"].get(gid)
        if value is None:
            raise GroupError("Unknown group")
        return value

    def _authority(self, gid, issuer, key, right):
        g = self._group(gid)
        authority = g["authorities"].get(issuer, {})
        return (issuer not in self.state["forgotten"] and authority.get("key") == key and authority.get(right) is True
                and not self._denied(gid, key))

    def _emit(self, peer, kind, data):
        message = {"type": "group_" + kind, "data": copy.deepcopy(data)}
        if len(crypto.encode(message)) > 16384:
            raise GroupError("Group message is too large")
        if self._peer(peer) is None:
            return False
        return bool(self._send(peer, message))

    def on_link(self, peer_id):
        with self.lock:
            if self._peer(peer_id) is None:
                return
            self._verified.pop(peer_id, None)
            self._verified_tokens.pop(peer_id, None)
            self._ready.discard(peer_id)
            self._challenges[peer_id] = _b64(secrets.token_bytes(32))
            self._emit(peer_id, "identity", {"phase": "challenge", "nonce": self._challenges[peer_id]})

    def on_unlink(self, peer_id):
        with self.lock:
            self._verified.pop(peer_id, None)
            self._verified_tokens.pop(peer_id, None)
            self._ready.discard(peer_id)
            self._challenges.pop(peer_id, None)
            self._echoes.pop(peer_id, None)
            self._answered.pop(peer_id, None)

    def allowed(self, peer_id):
        with self.lock:
            p = self._peer(peer_id)
            if p is None:
                return False
            gid = p.get("group_id")
            if self.locally_forgotten(p):
                return False
            if self.recovering_pair(p):
                return False
            if not gid:
                return not self.recovery_candidate(peer_id)
            return (peer_id not in self.state["forgotten"] and peer_id in self._ready and gid in self.state["groups"]
                    and (self._group(gid)["owner"] == self.id or gid in self._checkpoints)
                    and not self._denied(gid, p.get("group_key"))
                    and not self._denied(gid, self.identity["key"])
                    and not self._sponsor_denied(gid, p.get("group_sponsor")))

    def recovery_candidate(self, peer_id):
        entry = self._peer(peer_id)
        if (peer_id in self.state['forgotten'] and entry is not None
                and not self.locally_forgotten(entry)):
            return False
        key = self._verified.get(peer_id)
        return any(peer_id in group['members'] or (key is not None and any(
            descriptor['key'] == key for descriptor in group['members'].values()))
            for group in self.state['groups'].values())

    def handle(self, peer_id, message):
        with self.lock:
            try:
                if (self._peer(peer_id) is None or not isinstance(message, dict)
                        or getattr(message, 'malformed', False)
                        or set(message) != {"type", "data"} or message["type"] not in TYPES
                        or not isinstance(message["data"], dict)):
                    return False
                crypto.encode(dict(message))
                kind, data = message["type"][6:], message["data"]
                if kind != "identity":
                    self._pin(peer_id)
                getattr(self, "_receive_" + kind)(peer_id, data)
                self._advance_joins()
                return True
            except (ValueError, KeyError, TypeError, OverflowError):
                return False

    def _prove(self, peer, nonce):
        body = {"from": self.identity, "to": peer, "challenge": nonce, "nonce": self._challenges[peer]}
        self._answered[peer] = nonce
        self._emit(peer, "identity", {"phase": "proof", "body": body,
                   "signature": crypto.sign(self.seed, "identity", body)})

    def _receive_identity(self, peer, data):
        phase = data.get("phase")
        if phase == "challenge" and set(data) == {"phase", "nonce"}:
            _bytes(data["nonce"], 32)
            if peer not in self._challenges:
                self.on_link(peer)
            self._prove(peer, data["nonce"])
        elif phase == "proof" and set(data) == {"phase", "body", "signature"}:
            body = data["body"]
            if set(body) != {"from", "to", "challenge", "nonce"}:
                raise GroupError("Invalid identity proof")
            desc = _descriptor(body["from"])
            _bytes(body["nonce"], 32)
            if (desc["id"] != peer or body["to"] != self.id
                    or peer not in self._challenges or body["challenge"] != self._challenges[peer]
                    or not crypto.verify(desc["key"], "identity", body, data["signature"])):
                raise GroupError("Invalid identity proof")
            held = self.state["pins"].get(peer)
            if held is not None and held["key"] != desc["key"]:
                self._verified.pop(peer, None)
                self._ready.discard(peer)
                raise GroupError("Pinned identity changed")
            self._commit(lambda s: s["pins"].__setitem__(peer, desc))
            self._verified[peer] = desc["key"]
            self._verified_tokens[peer] = crypto.digest(self._peer(peer).get('token', ''))
            self._echoes[peer] = body["nonce"]
            if self._answered.get(peer) != body["nonce"]:
                self._prove(peer, body["nonce"])
            self._sync(peer, body["nonce"])
            entry = self._peer(peer)
            if entry is not None and not entry.get("group_id"):
                for gid, group in list(self.state["groups"].items()):
                    if (group["owner"] == self.id and any(d["key"] == desc["key"]
                            for d in group["members"].values())):
                        try:
                            self.restore_member(gid, peer)
                        except GroupError:
                            pass
                    if self.state["groups"][gid]["members"].get(peer, {}).get("key") == desc["key"]:
                        self._enrol_initial(gid, peer)

    def _sync(self, peer, echo):
        for eid, event in list(self.state["revocations"].items()):
            g = self.state["groups"].get(event["body"]["group"], {})
            member = g.get("members", {}).get(peer)
            surviving_phone = (member is not None and not _desktop(member)
                               and not self._denied(event["body"]["group"], member["key"]))
            if peer in self._removal_routes(event) or surviving_phone:
                self._emit(peer, "sync", {"event": event})
                for receipt in self.state["receipts"].get(eid, {}).values():
                    self._emit(peer, "ack", receipt)
        self._emit_ready(peer, echo)
        self.flush(peer)

    def _inventory(self, peer):
        result = {}
        for gid, g in self.state["groups"].items():
            if peer not in g["members"]:
                continue
            digest = hashlib.sha256()
            for eid, event in sorted(self.state["revocations"].items()):
                if event["body"]["group"] == gid:
                    digest.update(eid.encode("ascii"))
                    digest.update(crypto.digest(event).encode("ascii"))
            result[gid] = digest.hexdigest()
        return result

    def _emit_ready(self, peer, echo=None):
        echo = self._echoes.get(peer) if echo is None else echo
        if echo is not None:
            self._emit(peer, "ready", {"echo": echo, "groups": self._inventory(peer)})

    def _receive_ready(self, peer, data):
        if (set(data) != {"echo", "groups"} or data["echo"] != self._challenges.get(peer)
                or data["groups"] != self._inventory(peer)):
            raise GroupError("Stale group reconciliation")
        self._ready.add(peer)
        for gid, g in self.state["groups"].items():
            if self._authority(gid, peer, self._pin(peer)["key"], "remove"):
                self._checkpoints.add(gid)

    def create_group(self, name):
        with self.lock:
            self._desktop()
            if not isinstance(name, str) or not name.strip() or len(name) > 64:
                raise GroupError("Choose a group name")
            if len(self.state["groups"]) >= 16:
                raise GroupError("Too many groups")
            gid = secrets.token_hex(16)
            value = {"name": name.strip(), "owner": self.id, "members": {self.id: self.identity},
                     "authorities": {self.id: {"key": self.identity["key"], "introduce": True, "remove": True}}}
            self._commit(lambda s: s["groups"].__setitem__(gid, value))
            return gid

    def restore_member(self, group_id, peer_id):
        """Approve one known signing identity's recovery over a newly paired desktop link."""
        with self.lock:
            self._desktop()
            g, member = self._group(group_id), self._pin(peer_id)
            previous = [d for d in g["members"].values() if d["key"] == member["key"]]
            if (g["owner"] != self.id or not self._authority(group_id, self.id, self.identity["key"], "introduce")
                    or len(previous) != 1 or previous[0]["id"] == self.id
                    or self._denied(group_id, member["key"]) or previous[0]["id"] in self.state["forgotten"]):
                raise GroupError("This desktop cannot restore that identity")
            old = previous[0]
            self._expire_pending()
            for rid, restore in self.state["restorations"].items():
                rb = restore["event"]["body"]
                if (restore.get("outgoing") and not restore.get("cancelled") and rb["group"] == group_id and rb["member"] == member
                        and rb["expires"] >= self.clock()):
                    self.recovery.approve_owner(group_id, approval=rid)
                    self.flush(peer_id)
                    return rid
                if (restore.get("outgoing") and not restore.get("cancelled") and rb["group"] == group_id
                        and rb["member"]["key"] == member["key"] and rb["expires"] < self.clock()):
                    self.reject(rid)
            referenced = {tx['grant'].get('recovery') for tx in self.state['transactions'].values()}
            referenced.update(tx.get('approval') for tx in self.state['bootstraps'].values())
            retired = [rid for rid, restore in self.state['restorations'].items()
                       if restore.get('outgoing') and rid not in referenced
                       and restore['event']['body']['group'] == group_id
                       and restore['event']['body']['member']['key'] == member['key']
                       and restore['event']['body']['expires'] < self.clock()]
            if retired:
                # Incoming records fence old tokens; referenced records authenticate late
                # persisted exchanges. Only this explicitly renewed attempt can be retired.
                self._commit(lambda s: [s['restorations'].pop(rid) for rid in retired])
            targets = {}
            ceilings = {}
            for tx in self.state["transactions"].values():
                grant = tx["grant"]
                if grant["group"] != group_id or not tx.get("relay") or not tx.get("stored"):
                    continue
                endpoints = (grant["member"], grant["target"])
                if not any(endpoint["key"] == old["key"] for endpoint in endpoints):
                    continue
                first = endpoints[0]["key"] == old["key"]
                other = endpoints[1] if first else endpoints[0]
                if (g["members"].get(other["id"]) == other and not self._denied(group_id, other["key"])
                        and other["id"] not in self.state["forgotten"]):
                    targets[other["id"]] = other
                    forward, reverse = grant['forward'], grant['reverse']
                    if tx.get('existing_receipts'):
                        member_receipt, target_receipt = [tx['existing_receipts'][d['id']]
                                                         for d in (grant['member'], grant['target'])]
                        for desc, receipt in zip((grant['member'], grant['target']), (member_receipt, target_receipt)):
                            self._existing_proof(grant, receipt, desc, 'existing_saved')
                        mp, tp = member_receipt['permissions'], target_receipt['permissions']
                        forward = mp['send'] and tp['allow_drive']
                        reverse = mp['allow_drive'] and tp['send']
                    ceilings[other["id"]] = {"forward": forward if first else reverse,
                                             "reverse": reverse if first else forward}
            active = sum(restore.get('outgoing') and not restore.get('cancelled')
                         and restore['event']['body']['expires'] >= self.clock()
                         for restore in self.state['restorations'].values())
            if len(targets) > 30 or active >= 64:
                raise GroupError("Too many group restorations")
            rid = secrets.token_hex(16)
            body = {"id": rid, "group": group_id, "issuer": self.identity, "previous": old,
                    "member": member, "targets": targets, "ceilings": ceilings, "issued": int(self.clock()),
                    "expires": int(self.clock()) + 60,
                    "revocations": {eid: event for eid, event in self.state["revocations"].items()
                                    if event["body"]["group"] == group_id}}
            event = {"phase": "offer", "body": body, "signature": crypto.sign(self.seed, "restore", body)}
            if len(crypto.encode({"type": "group_restore", "data": event})) > 16384:
                raise GroupError("Group restoration is too large")
            self._commit(lambda s: s["restorations"].__setitem__(rid, {"event": event, "outgoing": True,
                "acks": {}, "started": {}}))
            self.recovery.approve_owner(group_id, approval=rid)
            self._emit(peer_id, "restore", event)
            return rid

    def _receive_restore(self, peer, data):
        phase = data.get("phase")
        if phase == "ack" and set(data) == {"phase", "id", "member", "permissions", "signature"}:
            held = self.state["restorations"].get(data["id"])
            if not held or not held.get("outgoing") or held.get("cancelled"):
                raise GroupError("Unknown group restoration")
            body = held["event"]["body"]
            desc = body["member"] if peer == body["member"]["id"] else body["targets"].get(peer)
            proof = {"id": data["id"], "member": data["member"], "permissions": data["permissions"]}
            if (desc is None or data["member"] != desc or self._pin(peer)["key"] != desc["key"]
                    or not crypto.verify(desc["key"], "restore-ack", proof, data["signature"])):
                raise GroupError("Invalid restore receipt")
            self._commit(lambda s: s["restorations"][data["id"]]["acks"].__setitem__(peer, data))
            self._advance_restore(data["id"])
            return
        if phase != "offer" or set(data) != {"phase", "body", "signature"}:
            raise GroupError("Invalid group restoration")
        b = data["body"]
        if set(b) != {"id", "group", "issuer", "previous", "member", "targets", "ceilings", "issued", "expires", "revocations"}:
            raise GroupError("Invalid group restoration")
        issuer, old, member = [_descriptor(b[k]) for k in ("issuer", "previous", "member")]
        g = self._group(b["group"])
        previous_owner = g["members"].get(g["owner"], {})
        owner_alias = (issuer["id"] != g["owner"] and previous_owner.get("key") == issuer["key"]
                       and self._authority(b["group"], g["owner"], issuer["key"], "introduce"))
        if (not _identifier(b["id"]) or not _identifier(b["group"]) or not isinstance(b["targets"], dict)
                or len(b["targets"]) > 30 or not isinstance(b["revocations"], dict)
                or peer != issuer["id"] or self._pin(peer)["key"] != issuer["key"]
                or not (owner_alias or self._authority(b["group"], peer, issuer["key"], "introduce"))
                or (issuer["id"] != g["owner"] and not owner_alias) or old["key"] != member["key"]
                or old["id"] == issuer["id"] or self._denied(b["group"], member["key"])
                or self._denied(b["group"], self.identity["key"])
                or old["id"] in self.state["forgotten"]
                or not crypto.verify(issuer["key"], "restore", b, data["signature"])):
            raise GroupError("Restoration is not authorised")
        self._check_identity(member['id'], member['key'])
        existing = self.state["restorations"].get(b["id"])
        if existing is not None:
            if existing["event"] != data:
                raise GroupError("Changed group restoration")
        else:
            self._fresh(b)
            known = [descriptor for descriptor in g["members"].values() if descriptor["key"] == old["key"]]
            if len(known) != 1:
                raise GroupError("The previous group membership changed")
            local_previous = known[0]
            if local_previous["id"] in self.state["forgotten"]:
                raise GroupError("Local pairing consent was withdrawn")
            if self.identity["key"] == member["key"]:
                if self.identity != member:
                    raise GroupError("Restore proof belongs to another installation")
            elif b["targets"].get(self.id) != self.identity:
                raise GroupError("Wrong restoration destination")
            for target, descriptor in b["targets"].items():
                known_target = g['members'].get(target)
                # A receiving desktop knows its own pair, not the member's other pairs.
                # Unrecognised siblings confer no local membership, key pin or input rights.
                if (target != _descriptor(descriptor)['id']
                        or (known_target is not None and known_target != descriptor)
                        or (self.identity['key'] == member['key'] and known_target is None)):
                    raise GroupError("Restoration changed the group roster")
            if (not isinstance(b["ceilings"], dict) or set(b["ceilings"]) != set(b["targets"])
                    or any(set(value) != {"forward", "reverse"} or any(type(v) is not bool for v in value.values())
                           for value in b["ceilings"].values())):
                raise GroupError("Invalid restoration directions")
            local_events = {eid: event for eid, event in self.state["revocations"].items()
                            if event["body"]["group"] == b["group"]}
            if any(b["revocations"].get(eid) != event for eid, event in local_events.items()):
                raise GroupError("Restore requires current revocation state")
            for event in b["revocations"].values():
                self._apply_removal(event)
            if self._denied(b["group"], member["key"]) or self._denied(b["group"], self.identity["key"]):
                raise GroupError("Removed members cannot be restored")
            replace = local_previous["id"] if self.identity["key"] != member["key"] else None
            entry = self._peer(replace) if replace else None
            owner_entry = self._peer(g["owner"]) if owner_alias else None
            if entry and entry.get("paired_at", 0) > b["issued"]:
                raise GroupError("The pairing changed after restore approval")
            def accept(s):
                s["restorations"][b["id"]] = {"event": data, "outgoing": False,
                    "old_token": crypto.digest(entry["token"]) if entry else "", "replace": replace,
                    "previous_local": local_previous["id"],
                    "owner_previous": g["owner"] if owner_alias else peer,
                    "owner_old_token": crypto.digest(owner_entry["token"]) if owner_entry else "",
                    "rights": {right: entry.get(right) is True and entry.get("in_use", True) is True
                               for right in ("send", "allow_drive")} if entry else None}
                group = s["groups"][b["group"]]
                if owner_alias:
                    old_owner = group["owner"]
                    group.setdefault("former_members", {})[old_owner] = group["members"].pop(old_owner)
                    group["members"][peer] = issuer
                    group["owner"] = peer
                    group["authorities"][peer] = copy.deepcopy(group["authorities"][old_owner])
                group["members"].pop(local_previous["id"], None)
                group["members"][member["id"]] = member
                s["pins"][member["id"]] = member
            self._commit(accept)
            self._ready.discard(old["id"])
            self._enforce()
        self._checkpoints.add(b["group"])
        if self.identity == member:
            self._enrol_initial(b["group"], peer,
                recovery=self.state["restorations"][b["id"]].get("owner_previous", peer))
        permissions = {}
        own_permissions = self.recovery_permissions()
        relationships = b["targets"] if self.identity == member else {old["id"]: old}
        for other_id, other in relationships.items():
            local_id = other_id if self.identity == member else self.state["restorations"][b["id"]]["previous_local"]
            local = own_permissions.get(local_id, {})
            if not isinstance(local, dict):
                local = {}
            valid = local.get("group") == b["group"] and local.get("key") == other["key"]
            permissions[other_id] = {right: valid and local.get(right) is True for right in ("send", "allow_drive")}
            retained = self.state["restorations"][b["id"]].get("rights")
            if self.identity != member and retained is not None:
                for right in ("send", "allow_drive"):
                    permissions[other_id][right] = permissions[other_id][right] and retained[right]
        proof = {"id": b["id"], "member": self.identity, "permissions": permissions}
        self._emit(peer, "restore", dict(proof, phase="ack", signature=crypto.sign(self.seed, "restore-ack", proof)))
        self._emit_ready(peer)

    def _advance_restore(self, request_id):
        held = self.state["restorations"][request_id]
        if held.get("cancelled"):
            raise GroupError("Restoration was cancelled")
        b = held["event"]["body"]
        self._fresh(b)
        if b["member"]["id"] not in held["acks"]:
            return
        def update(s):
            g = s["groups"][b["group"]]
            g["members"].pop(b["previous"]["id"], None)
            g["members"][b["member"]["id"]] = b["member"]
        self._commit(update)
        self._enrol_initial(b["group"], b["member"]["id"], recovery=b["previous"]["id"])
        if not held.get("announced"):
            self._commit(lambda s: s["restorations"][request_id].__setitem__("announced", True))
            for target in b["targets"]:
                self._emit(target, "restore", held["event"])
        for target in b["targets"]:
            current = self.state["restorations"][request_id]
            if target not in current["acks"] or target in current["started"]:
                continue
            forward, reverse = self._restore_directions(b, current["acks"][b["member"]["id"]], current["acks"][target], target)
            iid = self.introduce(b["group"], b["member"]["id"], target,
                                 forward=forward, reverse=reverse, recovery=request_id)
            self._commit(lambda s: s["restorations"][request_id]["started"].__setitem__(target, iid))
        self._emit_ready(b["member"]["id"])

    @staticmethod
    def _restore_directions(body, member_ack, target_ack, target):
        for ack, descriptor in ((member_ack, body["member"]), (target_ack, body["targets"][target])):
            proof = {key: ack[key] for key in ("id", "member", "permissions")}
            if (ack.get("id") != body["id"] or ack.get("member") != descriptor
                    or not isinstance(ack.get("permissions"), dict)
                    or not crypto.verify(descriptor["key"], "restore-ack", proof, ack.get("signature"))):
                raise GroupError("Invalid restoration consent proof")
        member = member_ack["permissions"].get(target, {})
        receiving = target_ack["permissions"].get(body["previous"]["id"], {})
        forward = (body["ceilings"][target]["forward"] and member.get("send") is True
                   and receiving.get("allow_drive") is True)
        reverse = (body["ceilings"][target]["reverse"] and member.get("allow_drive") is True
                   and receiving.get("send") is True)
        return forward, reverse

    def join_group(self, group_id, peer_id, forward=True, reverse=False):
        """Snapshot one local approval; endpoints still approve each exact signed grant."""
        with self.lock:
            self._desktop()
            g, member = self._group(group_id), self._pin(peer_id)
            if (g['owner'] != self.id or peer_id == self.id
                    or not self._authority(group_id, self.id, self.identity['key'], 'introduce')
                    or self._denied(group_id, member['key']) or peer_id in self.state['forgotten']
                    or type(forward) is not bool or type(reverse) is not bool
                    or (reverse and not _desktop(member))):
                raise GroupError('This desktop cannot join that member')
            for rid, join in self.state['joins'].items():
                if (join['group'] == group_id and join['member']['id'] == peer_id
                        and not join.get('cancelled') and not self._join_complete(join)):
                    if (join['member'] != member or (join['forward'], join['reverse']) != (forward, reverse)):
                        raise GroupError('Cancel the previous group invitation before changing it')
                    return rid
            if (len(self.state['joins']) >= 4096 or sum(not j.get('cancelled') and not self._join_complete(j)
                    for j in self.state['joins'].values()) >= 32):
                raise GroupError('Too many group invitations')
            targets = {ident: copy.deepcopy(desc) for ident, desc in g['members'].items()
                       if ident not in (self.id, peer_id) and _desktop(desc)
                       and not self._denied(group_id, desc['key'])}
            rid = secrets.token_hex(16)
            started = {}
            for iid, tx in self.state['transactions'].items():
                b = tx['grant']
                if (tx.get('relay') and tx.get('stored') and b['group'] == group_id and b['member'] == member
                        and targets.get(b['target']['id']) == b['target']):
                    started[b['target']['id']] = iid
            join = {'group': group_id, 'member': copy.deepcopy(member), 'targets': targets,
                    'forward': forward, 'reverse': reverse, 'setup': None, 'started': started}
            if g['members'].get(peer_id) == member:
                self._commit(lambda s: s['joins'].__setitem__(rid, join))
            else:
                self.offer_group(group_id, peer_id, _join=(rid, join))
            self._advance_joins()
            return rid

    def _join_complete(self, join):
        if join.get('completed'):
            return True
        g = self.state['groups'].get(join['group'], {})
        return (g.get('members', {}).get(join['member']['id']) == join['member']
                and all(self.state['transactions'].get(join['started'].get(target), {}).get('stored')
                        for target in join['targets']))

    def _advance_joins(self):
        for rid, join in list(self.state['joins'].items()):
            if join.get('cancelled') or join.get('completed'):
                continue
            if self._join_complete(join):
                self._commit(lambda s: s['joins'][rid].__setitem__('completed', True))
                continue
            gid, member = join['group'], join['member']
            g = self._group(gid)
            if (g['owner'] != self.id or g['members'].get(member['id']) != member
                    or not self._authority(gid, self.id, self.identity['key'], 'introduce')
                    or member['id'] in self.state['forgotten'] or self._denied(gid, member['key'])):
                continue
            for target, desc in join['targets'].items():
                if target in join['started']:
                    continue
                if (g['members'].get(target) != desc or target in self.state['forgotten']
                        or self._denied(gid, desc['key'])):
                    continue
                try:
                    if self._pin(member['id']) != member or self._pin(target) != desc:
                        continue
                    self.introduce(gid, member['id'], target, forward=join['forward'],
                                   reverse=join['reverse'], join_request=rid)
                except GroupError:
                    continue
                # The existing protocol permits one active introduction per joining identity.
                break

    def offer_group(self, group_id, peer_id, *, _join=None):
        with self.lock:
            self._desktop()
            g, desc = self._group(group_id), self._pin(peer_id)
            if g["owner"] != self.id or self._denied(group_id, desc["key"]):
                raise GroupError("This desktop cannot add that member")
            rid = secrets.token_hex(16)
            body = {"id": rid, "group": group_id, "name": g["name"], "owner": self.identity,
                    "member": desc, "issued": int(self.clock()), "expires": int(self.clock()) + 60}
            event = {"phase": "offer", "body": body, "signature": crypto.sign(self.seed, "setup", body)}
            self._bound_pending()
            def record(s):
                s["offers"][rid] = {"outgoing": True, "event": event}
                s["setup_history"][rid] = [self.id, peer_id]
                if _join is not None:
                    ident, join = _join
                    s['joins'][ident] = dict(join, setup=rid, setups=join.get('setups', []) + [rid])
            self._commit(record)
            self._emit(peer_id, "setup", event)
            return rid

    def _expired(self, body):
        return body["expires"] + CLOCK_SKEW_SECONDS < self.clock()

    def _fresh(self, body):
        if (type(body["issued"]) is not int or type(body["expires"]) is not int
                or not body["issued"] - CLOCK_SKEW_SECONDS <= self.clock()
                or self._expired(body)
                or not 0 < body["expires"] - body["issued"] <= 60):
            raise GroupError("Group invitation expired")

    def _expire_pending(self):
        expired_offers = [rid for rid, offer in self.state["offers"].items()
                          if self._expired(offer["event"]["body"])]
        # A stored receipt may still need delivery after expiry; its transaction retains no
        # ephemeral secret, but must survive until the other endpoint can finish pairing.
        expired_transactions = [iid for iid, tx in self.state["transactions"].items()
                                if self._expired(tx["grant"]) and not self._finishing(tx)]
        expired_used = [rid for rid, value in self.state["used"].items()
                        if isinstance(value, dict) and type(value.get("expires")) is int
                        and self._expired(value)]
        stored_secrets = [iid for iid, tx in self.state["transactions"].items()
                          if tx.get("stored") and "secret" in tx]
        if not expired_offers and not expired_transactions and not expired_used and not stored_secrets:
            return

        def expire(s):
            for rid in expired_used:
                del s["used"][rid]
            for rid in expired_offers:
                offer = s["offers"].pop(rid)
                body = offer["event"]["body"]
                value = crypto.digest(body)
                if not offer["outgoing"]:
                    value = {"digest": value, "expires": body["expires"]}
                    s["setup_history"].pop(rid, None)
                s["used"].setdefault(rid, value)
            for iid in expired_transactions:
                tx = s["transactions"].pop(iid)
                s["used"].setdefault(iid, {"digest": crypto.digest(tx["grant"]), "expires": tx["grant"]["expires"]})
            for iid in stored_secrets:
                tx = s["transactions"][iid]
                # Older journals need their retry receipt saved before the secret can go.
                if self.id == tx["grant"]["target"]["id"] and tx.get("receipt") is None:
                    transcript = tx["transcript"]
                    _, _, key = crypto.derive(_bytes(tx["secret"], 32), transcript["start"]["share"], transcript)
                    tx["receipt"] = {"signature": crypto.sign(self.seed, "stored", transcript),
                                     "tag": crypto.confirm(key, "responder", transcript)}
                del tx["secret"]
        self._commit(expire)

    def _bound_pending(self, joining=None):
        self._expire_pending()
        active = [tx for tx in self.state["transactions"].values() if not tx.get("stored")]
        if joining is not None and any(tx["grant"]["member"]["id"] == joining for tx in active):
            raise GroupError("An introduction is already pending")
        count = len(active)
        offers = sum(not o.get("accepted") for o in self.state["offers"].values())
        if count + offers >= 32 or len(self.state["used"]) >= 4096:
            raise GroupError("Too many group transactions")

    def _receive_setup(self, peer, data):
        if set(data) != {"phase", "body", "signature"}:
            raise GroupError("Invalid setup")
        body, phase = data["body"], data["phase"]
        if set(body) != {"id", "group", "name", "owner", "member", "issued", "expires"}:
            raise GroupError("Invalid setup")
        owner, member = _descriptor(body["owner"]), _descriptor(body["member"])
        if not _identifier(body["id"]) or not _identifier(body["group"]) or not _desktop(owner):
            raise GroupError("Invalid setup")
        if phase == "offer":
            if (owner["id"] != peer or owner["key"] != self._pin(peer)["key"] or member != self.identity
                    or not crypto.verify(owner["key"], "setup", body, data["signature"])):
                raise GroupError("Invalid setup authority")
            if body["id"] in self.state["used"]:
                return
            self._fresh(body)
            self._bound_pending()
            held = {rid: o["event"]["body"] for rid, o in self.state["offers"].items()
                    if not o["outgoing"] and o["event"]["body"]["owner"]["id"] == peer}
            if any(offer["expires"] >= body["issued"] for offer in held.values()):
                return
            def record(s):
                for rid, offer in held.items():
                    del s["offers"][rid]
                    s["setup_history"].pop(rid, None)
                    s["used"].setdefault(rid, {"digest": crypto.digest(offer), "expires": offer["expires"]})
                s["offers"].setdefault(body["id"], {"outgoing": False, "event": data})
                s["setup_history"].setdefault(body["id"], [owner["id"], member["id"]])
            self._commit(record)
        elif phase == "accepted":
            held = self.state["offers"].get(body["id"])
            issued = (held is not None and held["outgoing"] and held["event"]["body"] == body)
            completed = (self.state["used"].get(body["id"]) == crypto.digest(body)
                and self.state["setup_history"].get(body["id"]) == [owner["id"], member["id"]])
            if (not (issued or completed) or member["id"] != peer
                    or owner["id"] != self.id or owner["key"] != self.identity["key"]
                    or self._group(body["group"])["owner"] != self.id
                    or member["key"] != self._pin(peer)["key"] or self._denied(body["group"], member["key"])
                    or not crypto.verify(member["key"], "setup-accepted", body, data["signature"])):
                raise GroupError("Invalid setup receipt")
            def accept(s):
                s["forgotten"].pop(peer, None)
                s["groups"][body["group"]]["members"][peer] = member
                s["used"][body["id"]] = crypto.digest(body)
                s["offers"].pop(body["id"], None)
            self._commit(accept)
            self._enrol_initial(body["group"], peer)
            self._emit_ready(peer)
        else:
            raise GroupError("Invalid setup phase")

    def _offer_open(self, request_id):
        offer = self.state["offers"].get(request_id)
        return offer is not None and not self._expired(offer["event"]["body"])

    def waiting(self):
        with self.lock:
            return (any(offer["outgoing"] for offer in self.state["offers"].values())
                    or any(tx.get("relay") and not tx.get("stored") and not self._expired(tx["grant"])
                           for tx in self.state["transactions"].values()))

    def pending(self):
        with self.lock:
            result = []
            for rid, join in self.state['joins'].items():
                if join.get('cancelled') or self._join_complete(join):
                    continue
                g = self._group(join['group'])
                enrolled = g['members'].get(join['member']['id']) == join['member']
                ready = sum(bool(self.state['transactions'].get(join['started'].get(target), {}).get('stored'))
                            for target in join['targets'])
                result.append({'id': rid, 'kind': 'progress', 'name': join['member']['name'], 'group': g['name'],
                    'detail': (tr('Waiting for group approval on the new device.') if not enrolled and self._offer_open(join['setup']) else
                        tr('Request expired. Ask again') if not enrolled else
                        tr('{ready} of {total} desktop introductions saved. Offline or unavailable desktops wait for a compatible connection. '
                           'Each new pair needs approval on both devices. Retry expired requests explicitly; clipboard and files stay off.')
                        .format(ready=ready, total=len(join['targets'])))})
            for rid, restore in self.state["restorations"].items():
                if not restore.get("outgoing") or restore.get("cancelled"):
                    continue
                b = restore["event"]["body"]
                awaiting = [target for target in b["targets"]
                            if target not in restore["started"] or not self.state["transactions"].get(restore["started"][target], {}).get("stored")]
                if b["member"]["id"] not in restore["acks"] or awaiting:
                    waiting = len(awaiting) + (b["member"]["id"] not in restore["acks"])
                    detail = (tr("Restore expired. Pair again or choose Restore group links.") if b["expires"] < self.clock()
                              else tr("Restore is pending on {count} computers. Input remains blocked until signed consent and revocation reconciliation complete. Missing permission records stay off.").format(count=waiting))
                    result.append({"id": rid, "kind": "progress", "name": b["member"]["name"],
                                   "group": self._group(b["group"])["name"], "detail": detail})
            for rid, offer in self.state["offers"].items():
                if not offer["outgoing"] and not offer.get("accepted") and self._offer_open(rid):
                    b = offer["event"]["body"]
                    result.append({"id": rid, "kind": "setup", "name": b["owner"]["name"], "group": b["name"],
                        "detail": tr("Allow this desktop to introduce devices and remove group members. Each new pair still needs approval here.")})
            for iid, tx in self.state["transactions"].items():
                if not tx.get("stored") and (tx.get("relay") or tx.get("approved")):
                    b = tx["grant"]
                    result.append({"id": iid, "kind": "progress", "name": b["member"]["name"] + " / " + b["target"]["name"],
                        "group": self._group(b["group"])["name"], "detail":
                        tr("Enrolment is pending. Retry this request repeats this attempt. Cancelling stops local retries; a peer may already have saved. Use Remove member to revoke access.")})
                    continue
                if not tx.get("relay") and not tx.get("approved") and not tx.get("stored"):
                    b = tx["grant"]
                    other = b["target"] if self.id == b["member"]["id"] else b["member"]
                    directions = []
                    if b["forward"]:
                        directions.append(tr("{name} can control {target}.").format(name=b["member"]["name"], target=b["target"]["name"]))
                    if b["reverse"]:
                        directions.append(tr("{name} can control {target}.").format(name=b["target"]["name"], target=b["member"]["name"]))
                    result.append({"id": iid, "kind": "intro", "name": other["name"], "group": self._group(b["group"])["name"],
                        "detail": (tr("Add the existing pair to this group. Keep its current permissions and pairing token. "
                                      "Both devices must approve. Group removal will revoke this pair.")
                                   if tx.get('existing') else
                                   " ".join([*(directions or [tr("No input direction is enabled.")]), tr("Clipboard, files and crossings start off.")]))})
            return result

    def approve(self, request_id):
        with self.lock:
            offer = self.state["offers"].get(request_id)
            if offer and not offer["outgoing"]:
                b = offer["event"]["body"]
                self._fresh(b)
                owner = b["owner"]
                held = self.state["groups"].get(b["group"])
                rejoining = (held and owner["id"] in self.state["forgotten"] and held["owner"] == owner["id"]
                    and held["members"].get(owner["id"], {}).get("key") == owner["key"])
                if ((held and not rejoining) or b["id"] in self.state["used"]
                        or self._pin(owner["id"])["key"] != owner["key"]):
                    raise GroupError("Group setup changed")
                value = {"name": b["name"], "owner": owner["id"], "members": {self.id: self.identity, owner["id"]: owner},
                         "authorities": {owner["id"]: {"key": owner["key"], "introduce": True, "remove": True}}}
                if rejoining:
                    value = copy.deepcopy(held)
                    value["members"][owner["id"]] = owner
                receipt = {"phase": "accepted", "body": b, "signature": crypto.sign(self.seed, "setup-accepted", b)}
                def accept(s):
                    s["forgotten"].pop(owner["id"], None)
                    s["groups"][b["group"]] = value
                    s["used"][request_id] = crypto.digest(b)
                    s["offers"].pop(request_id, None)
                    s["setup_receipts"][request_id] = {"outgoing": False, "accepted": True, "event": receipt}
                self._commit(accept)
                self._checkpoints.add(b["group"])
                self._enrol_initial(b["group"], owner["id"])
                self._emit(owner["id"], "setup", receipt)
                return
            tx = self.state["transactions"].get(request_id)
            if tx is None or tx.get("relay") or tx.get("stored"):
                raise GroupError("Unknown group request")
            self._check_grant(tx["grant"], tx["signature"])
            if tx.get('existing'):
                self._approve_existing(request_id)
                return
            other = tx["grant"]["target"] if self.id == tx["grant"]["member"]["id"] else tx["grant"]["member"]
            def approve(s):
                s["forgotten"].pop(other["id"], None)
                s["transactions"][request_id]["approved"] = True
            self._commit(approve)
            if self.id == tx["grant"]["member"]["id"]:
                self._start(request_id)
            elif tx.get("start"):
                self._answer(request_id)

    def reject(self, request_id):
        with self.lock:
            joins = [rid for rid, join in self.state['joins'].items() if not join.get('cancelled')
                     and (request_id == rid or request_id == join['setup'] or request_id in join['started'].values())]
            if joins:
                def cancel_joins(s):
                    for rid in joins:
                        self._cancel_join(s, rid)
                self._commit(cancel_joins)
                return
            if request_id in self.state["restorations"]:
                def cancel(s):
                    s["restorations"][request_id]["cancelled"] = True
                    for iid, tx in list(s["transactions"].items()):
                        if tx["grant"].get("recovery") == request_id and not tx.get("stored"):
                            s["used"][iid] = "refused"
                            del s["transactions"][iid]
                    for tx in s["bootstraps"].values():
                        if tx.get('approval') == request_id and not tx.get('stored'):
                            tx['cancelled'] = True
                            tx.pop('secret', None)
                self._commit(cancel)
            elif request_id in self.state["offers"]:
                self._commit(lambda s: (s["used"].__setitem__(request_id, "refused"), s["offers"].pop(request_id)))
            elif request_id in self.state["transactions"]:
                self._commit(lambda s: (s["used"].__setitem__(request_id, "refused"), s["transactions"].pop(request_id)))

    def forget_pair(self, peer_id):
        """Withdraw local consent before deleting credentials; this sends no group revocation."""
        with self.lock:
            entry = self._peer(peer_id)
            self._commit(lambda s: self.withdraw(s, peer_id, crypto.digest(entry["token"]) if entry else True))
            self._ready.discard(peer_id)
            self._verified.pop(peer_id, None)

    def retry(self, request_id):
        with self.lock:
            if request_id in self.state['joins']:
                join = self.state['joins'][request_id]
                if join.get('cancelled') or self._pin(join['member']['id']) != join['member']:
                    raise GroupError('Group invitation is no longer available')
                g = self._group(join['group'])
                if (g['owner'] != self.id or self._denied(join['group'], join['member']['key'])
                        or join['member']['id'] in self.state['forgotten']):
                    raise GroupError('Group invitation is no longer permitted')
                self._expire_pending()
                if g['members'].get(join['member']['id']) != join['member']:
                    if join['setup'] not in self.state['offers']:
                        self.offer_group(join['group'], join['member']['id'], _join=(request_id, join))
                # Let the next eligible target start before dropping expired attempt bookkeeping.
                self._advance_joins()
                missing = [target for target, iid in join['started'].items() if iid not in self.state['transactions']]
                def reset(s):
                    for target in missing:
                        s['joins'][request_id]['started'].pop(target)
                if missing:
                    self._commit(reset)
                self.flush()
                return
            if request_id in self.state["restorations"]:
                self._fresh(self.state["restorations"][request_id]["event"]["body"])
                self.flush()
                return
            tx = self.state["transactions"].get(request_id)
            if tx is None or tx.get("stored") or not (tx.get("relay") or tx.get("approved")):
                raise GroupError("Unknown pending enrolment")
            self.flush()

    def _route_hint(self, peer):
        host = self._peer(peer).get("host", "")
        if host:
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                return ""
            if (not address.is_private or address.is_multicast or address.is_unspecified
                    or address.is_loopback or address.is_reserved):
                return ""
        return host

    def introduce(self, group_id, member_id, target_id, forward=True, reverse=False, recovery=None, *, join_request=None):
        with self.lock:
            self._desktop()
            g = self._group(group_id)
            member, target = self._pin(member_id), self._pin(target_id)
            if (member_id == target_id or self.id in (member_id, target_id)
                    or member_id not in g["members"] or target_id not in g["members"]
                    or not self._authority(group_id, self.id, self.identity["key"], "introduce")
                    or type(forward) is not bool or type(reverse) is not bool
                    or (forward and not _desktop(target)) or (reverse and not _desktop(member))
                    or self._denied(group_id, member["key"]) or self._denied(group_id, target["key"])):
                raise GroupError("Introduction is not permitted")
            self._bound_pending(None if recovery else member_id)
            iid = secrets.token_hex(16)
            grant = {"v": 1, "id": iid, "group": group_id, "issuer": self.identity,
                     "member": member, "target": target, "member_host": self._route_hint(member_id),
                     "target_host": self._route_hint(target_id), "generation": 1,
                     "forward": forward, "reverse": reverse, "issued": int(self.clock()), "expires": int(self.clock()) + 60}
            if recovery is not None:
                held = self.state["restorations"].get(recovery, {})
                rb = held.get("event", {}).get("body", {})
                if (not held.get("outgoing") or rb.get("group") != group_id or rb.get("member") != member
                        or rb.get("targets", {}).get(target_id) != target
                        or not {member_id, target_id} <= set(held.get("acks", {}))):
                    raise GroupError("Recovery approval is missing")
                grant["recovery"] = recovery
                grant["recovery_evidence"] = {"member": held["acks"][member_id], "target": held["acks"][target_id]}
                if (forward, reverse) != self._restore_directions(rb, held["acks"][member_id], held["acks"][target_id], target_id):
                    raise GroupError("Restoration cannot increase input rights")
            signature = crypto.sign(self.seed, "grant", grant)
            def record(s):
                s['transactions'][iid] = {'relay': True, 'grant': grant, 'signature': signature}
                if join_request is not None:
                    join = s['joins'][join_request]
                    if (join.get('cancelled') or join['group'] != group_id or join['member'] != member
                            or join['targets'].get(target_id) != target
                            or (join['forward'], join['reverse']) != (forward, reverse)):
                        raise GroupError('Group invitation changed')
                    join['started'][target_id] = iid
            self._commit(record)
            for peer in (member_id, target_id):
                self._emit(peer, "intro", {"grant": grant, "signature": signature})
            return iid

    def _check_grant(self, b, signature, fresh=True):
        expected = {"v", "id", "group", "issuer", "member", "target", "member_host", "target_host",
                    "generation", "forward", "reverse", "issued", "expires"}
        if set(b) != expected | ({"recovery", "recovery_evidence"} if "recovery" in b else set()):
            raise GroupError("Invalid grant")
        issuer, member, target = [_descriptor(b[k]) for k in ("issuer", "member", "target")]
        for desc in (issuer, member, target):
            self._check_identity(desc['id'], desc['key'])
        if (type(b["v"]) is not int or b["v"] != 1 or type(b["generation"]) is not int or b["generation"] != 1
                or not _identifier(b["id"]) or not _identifier(b["group"])
                or len({issuer["id"], member["id"], target["id"]}) != 3 or not _desktop(issuer)
                or type(b["forward"]) is not bool or type(b["reverse"]) is not bool
                or (b["forward"] and not _desktop(target)) or (b["reverse"] and not _desktop(member))
                or not self._authority(b["group"], issuer["id"], issuer["key"], "introduce")
                or self._denied(b["group"], member["key"]) or self._denied(b["group"], target["key"])
                or self._denied(b["group"], self.identity["key"])
                or not crypto.verify(issuer["key"], "grant", b, signature)):
            raise GroupError("Invalid introduction authority")
        for key in ("member_host", "target_host"):
            if not isinstance(b[key], str):
                raise GroupError("Invalid route hint")
            if b[key]:
                ip = ipaddress.ip_address(b[key])
                if (not ip.is_private or ip.is_multicast or ip.is_unspecified
                        or ip.is_loopback or ip.is_reserved):
                    raise GroupError("Invalid route hint")
        if fresh:
            self._fresh(b)
        if "recovery" in b:
            held = self.state["restorations"].get(b["recovery"], {})
            rb = held.get("event", {}).get("body", {})
            if (rb.get("group") != b["group"] or rb.get("issuer") != issuer
                    or rb.get("member") != member or rb.get("targets", {}).get(target["id"]) != target
                    or not isinstance(b.get("recovery_evidence"), dict)
                    or set(b["recovery_evidence"]) != {"member", "target"}):
                raise GroupError("Recovery approval is missing")
            evidence = b["recovery_evidence"]
            if (b["forward"], b["reverse"]) != self._restore_directions(rb, evidence["member"], evidence["target"], target["id"]):
                raise GroupError("Restoration cannot increase input rights")

    def _receive_intro(self, peer, data):
        if set(data) != {"grant", "signature"}:
            raise GroupError("Invalid introduction")
        b = data["grant"]
        self._check_grant(b, data["signature"])
        if peer != b["issuer"]["id"] or self.identity not in (b["member"], b["target"]):
            raise GroupError("Wrong introduction destination")
        iid = b["id"]
        if iid in self.state["used"]:
            return
        held = self.state["transactions"].get(iid)
        if held:
            if held["grant"] != b or held["signature"] != data["signature"]:
                raise GroupError("Changed introduction")
            return
        other = b["target"] if self.id == b["member"]["id"] else b["member"]
        existing = self._peer(other['id'])
        replacing = 'recovery' in b and existing is not None and self.recovering_pair(existing)
        enrolling = existing is not None and not replacing and 'recovery' not in b
        if enrolling:
            self._existing_entry(b)
        if ((existing is not None and not (enrolling or replacing))
                or (existing is None and len(self._peers()) >= protocol.MAX_PEERS)):
            raise GroupError("Already paired or peer list full")
        self._expire_pending()
        superseded = [ident for ident, tx in self.state['transactions'].items()
                      if tx.get('existing') and not tx.get('stored') and tx['grant']['expires'] < max(self.clock(), b['issued'])
                      and all(tx['grant'][role] == b[role] for role in ('issuer', 'member'))]
        if superseded:
            # A fresh signed invitation needs fresh consent; an abandoned approval cannot block it forever.
            def discard(s):
                for ident in superseded:
                    s['transactions'].pop(ident)
                    s['used'][ident] = 'superseded'
            self._commit(discard)
        if any(not t.get("stored") and not t.get("relay") and t["grant"]["member"]["id"] == b["member"]["id"]
               and ("recovery" not in b or t["grant"]["target"]["id"] == b["target"]["id"])
               for t in self.state["transactions"].values()):
            raise GroupError("An introduction is already pending")
        self._bound_pending()
        self._commit(lambda s: s["transactions"].__setitem__(iid,
            {"grant": b, "signature": data["signature"], **({'existing': True} if enrolling else {})}))
        if "recovery" in b:
            self.approve(iid)

    def _exchange(self, iid, phase, body):
        tx = self.state["transactions"][iid]
        b = tx["grant"]
        other = b["target"]["id"] if self.id == b["member"]["id"] else b["member"]["id"]
        message = {"id": iid, "from": self.id, "to": other, "phase": phase, "body": body}
        self._emit(b["issuer"]["id"], "exchange", message)

    def _existing_entry(self, grant):
        other = grant['target'] if self.id == grant['member']['id'] else grant['member']
        entry = self._peer(other['id'])
        if (entry is None or not isinstance(entry.get('token'), str) or not entry['token']
                or other['id'] in self.state['forgotten'] or self._pin(other['id']) != other
                or self._verified_tokens.get(other['id']) != crypto.digest(entry['token'])
                or entry.get('group_id') not in (None, '', grant['group'])
                or (entry.get('group_id') and (entry.get('group_key') != other['key']
                    or entry.get('group_existing') is not True))):
            raise GroupError('The existing pairing changed or is unavailable')
        return entry, other

    @staticmethod
    def _existing_tag(entry, grant):
        # A fresh grant-bound HMAC proves a shared token without revealing a reusable token hash.
        return _b64(hmac.new(entry['token'].encode('utf-8'),
            b'beamer-group-existing-v1/' + crypto.encode(grant), hashlib.sha256).digest())

    def _existing_proof(self, grant, body, sender, phase):
        if (not isinstance(body, dict) or set(body) != {'grant', 'tag', 'permissions', 'signature'}
                or body['grant'] != crypto.digest(grant)
                or not isinstance(body['permissions'], dict) or set(body['permissions']) != {'send', 'allow_drive'}
                or any(type(v) is not bool for v in body['permissions'].values())
                or not crypto.verify(sender['key'], phase,
                    {k: body[k] for k in ('grant', 'tag', 'permissions')}, body['signature'])):
            raise GroupError('Invalid existing-pair receipt')
        _bytes(body['tag'], 32)

    def _approve_existing(self, iid):
        tx = self.state['transactions'][iid]
        entry, _ = self._existing_entry(tx['grant'])
        proof = {'grant': crypto.digest(tx['grant']), 'tag': self._existing_tag(entry, tx['grant']),
                 'permissions': {right: entry.get(right) is True for right in ('send', 'allow_drive')}}
        receipt = dict(proof, signature=crypto.sign(self.seed, 'existing', proof))
        def record(s):
            held = s['transactions'][iid]
            held['approved'] = True
            held.setdefault('existing_consents', {})[self.id] = receipt
        self._commit(record)
        self._exchange(iid, 'existing', receipt)
        self._finish_existing(iid)

    def _finish_existing(self, iid):
        tx = self.state['transactions'][iid]
        grant = tx['grant']
        endpoints = (grant['member'], grant['target'])
        proofs = tx.get('existing_consents', {})
        if not tx.get('approved') or set(proofs) != {d['id'] for d in endpoints}:
            return
        entry, other = self._existing_entry(grant)
        tag = self._existing_tag(entry, grant)
        for desc in endpoints:
            self._existing_proof(grant, proofs[desc['id']], desc, 'existing')
            if not hmac.compare_digest(tag, proofs[desc['id']]['tag']):
                raise GroupError('Existing pair credentials do not match')
        if tx.get('existing_saved') is None:
            enrolled = dict(entry, group_id=grant['group'], group_key=other['key'],
                group_generation=grant['generation'], group_sponsor=grant['issuer']['id'], group_existing=True)
            self._install(enrolled)
            proof = {'grant': crypto.digest(grant), 'tag': tag,
                     'permissions': {right: entry.get(right) is True and proofs[self.id]['permissions'][right]
                                     for right in ('send', 'allow_drive')}}
            receipt = dict(proof, signature=crypto.sign(self.seed, 'existing_saved', proof))
            def record(s):
                held = s['transactions'][iid]
                held['stored'] = True
                held['existing_saved'] = receipt
                s['used'][iid] = crypto.digest(grant)
                s['groups'][grant['group']]['members'][other['id']] = other
            self._commit(record)
        self._exchange(iid, 'existing_saved', self.state['transactions'][iid]['existing_saved'])
        self._emit_ready(other['id'])

    def _start(self, iid):
        tx = self.state["transactions"][iid]
        if "start" not in tx:
            secret, share, nonce = crypto.new_ephemeral()
            start = {"grant": crypto.digest(tx["grant"]), "share": share, "nonce": nonce}
            proof = crypto.sign(self.seed, "start", start)
            self._commit(lambda s: s["transactions"][iid].update(secret=_b64(secret), start=start, start_signature=proof))
        tx = self.state["transactions"][iid]
        self._exchange(iid, "start", {"start": tx["start"], "signature": tx["start_signature"]})

    def _answer(self, iid):
        tx = self.state["transactions"][iid]
        if "transcript" not in tx:
            secret, share, nonce = crypto.new_ephemeral()
            transcript = {"grant": tx["grant"], "start": tx["start"], "answer": {"share": share, "nonce": nonce}}
            proof = crypto.sign(self.seed, "answer", transcript)
            crypto.derive(secret, tx["start"]["share"], transcript)
            self._commit(lambda s: s["transactions"][iid].update(secret=_b64(secret), transcript=transcript, answer_signature=proof))
        tx = self.state["transactions"][iid]
        self._exchange(iid, "answer", {"transcript": tx["transcript"], "signature": tx["answer_signature"]})

    def _receive_exchange(self, peer, data):
        if set(data) != {"id", "from", "to", "phase", "body"}:
            raise GroupError("Invalid exchange")
        tx = self.state["transactions"].get(data["id"])
        if not tx:
            raise GroupError("Unknown exchange")
        b, iid = tx["grant"], data["id"]
        endpoints = (b["member"]["id"], b["target"]["id"])
        if data["from"] not in endpoints or data["to"] not in endpoints or data["from"] == data["to"]:
            raise GroupError("Wrong exchange endpoint")
        if tx.get("relay"):
            self._check_grant(b, tx["signature"], fresh=not self._finishing(tx))
            if peer != data["from"]:
                raise GroupError("Wrong exchange source")
            if data['phase'] in ('existing', 'existing_saved'):
                self._receive_existing(iid, data, relay=True)
                self._emit(data['to'], 'exchange', data)
                return
            self._relay_exchange(iid, data)
            self._emit(data["to"], "exchange", data)
            return
        if peer != b["issuer"]["id"] or data["to"] != self.id:
            raise GroupError("Wrong exchange destination")
        self._check_grant(b, tx["signature"], fresh=not self._finishing(tx))
        phase, body = data["phase"], data["body"]
        if phase in ('existing', 'existing_saved'):
            self._receive_existing(iid, data, relay=False)
            return
        if tx.get('existing'):
            raise GroupError('An existing pair cannot replace its credentials')
        if phase == "start" and self.id == endpoints[1] and set(body) == {"start", "signature"}:
            start = body["start"]
            if set(start) != {"grant", "share", "nonce"} or start["grant"] != crypto.digest(b):
                raise GroupError("Invalid start")
            _bytes(start["nonce"], 32)
            _bytes(start["share"], 32)
            if not crypto.verify(b["member"]["key"], "start", start, body["signature"]):
                raise GroupError("Forged start")
            if tx.get("start", start) != start:
                raise GroupError("Changed start")
            self._commit(lambda s: s["transactions"][iid].update(start=start))
            if tx.get("approved"):
                self._answer(iid)
        elif phase == "answer" and self.id == endpoints[0] and tx.get("approved"):
            if set(body) != {"transcript", "signature"}:
                raise GroupError("Invalid answer")
            transcript = body["transcript"]
            if (set(transcript) != {"grant", "start", "answer"} or transcript["grant"] != b
                    or transcript["start"] != tx["start"] or set(transcript["answer"]) != {"share", "nonce"}
                    or not crypto.verify(b["target"]["key"], "answer", transcript, body["signature"])):
                raise GroupError("Forged answer")
            _bytes(transcript["answer"]["nonce"], 32)
            if tx.get("transcript", transcript) != transcript:
                raise GroupError("Changed answer")
            _, key, _ = crypto.derive(_bytes(tx["secret"], 32), transcript["answer"]["share"], transcript)
            confirmation = {"signature": crypto.sign(self.seed, "confirm", transcript),
                            "tag": crypto.confirm(key, "initiator", transcript)}
            self._commit(lambda s: s["transactions"][iid].update(transcript=transcript, confirmation=confirmation))
            self._exchange(iid, "confirm", confirmation)
        elif phase == "confirm" and self.id == endpoints[1] and tx.get("approved"):
            if tx.get("stored"):
                # Already installed and the secret gone: the initiator repeats its confirm only
                # because our receipt was lost, so send that receipt again.
                if tx.get("receipt") is not None:
                    self._exchange(iid, "stored", tx["receipt"])
                return
            transcript = tx["transcript"]
            token, key, reply_key = crypto.derive(_bytes(tx["secret"], 32), transcript["start"]["share"], transcript)
            if (set(body) != {"signature", "tag"} or not crypto.verify(b["member"]["key"], "confirm", transcript, body["signature"])
                    or not hmac.compare_digest(crypto.confirm(key, "initiator", transcript), body["tag"])):
                raise GroupError("Invalid confirmation")
            receipt = {"signature": crypto.sign(self.seed, "stored", transcript),
                       "tag": crypto.confirm(reply_key, "responder", transcript)}
            self._store(iid, token, receipt)
            self._exchange(iid, "stored", receipt)
        elif phase == "stored" and self.id == endpoints[0] and tx.get("approved"):
            if tx.get("stored"):
                return
            transcript = tx["transcript"]
            token, _, key = crypto.derive(_bytes(tx["secret"], 32), transcript["answer"]["share"], transcript)
            if (set(body) != {"signature", "tag"} or not crypto.verify(b["target"]["key"], "stored", transcript, body["signature"])
                    or not hmac.compare_digest(crypto.confirm(key, "responder", transcript), body["tag"])):
                raise GroupError("Invalid stored receipt")
            self._store(iid, token)
        else:
            raise GroupError("Unexpected exchange phase")

    def _relay_exchange(self, iid, data):
        tx = self.state["transactions"][iid]
        grant, phase, body = tx["grant"], data["phase"], data["body"]
        member, target = grant["member"], grant["target"]
        sender = member if phase in ("start", "confirm") else target
        if data["from"] != sender["id"]:
            raise GroupError("Wrong exchange phase sender")
        if phase == "start":
            if set(body) != {"start", "signature"}:
                raise GroupError("Invalid relayed start")
            start = body["start"]
            if set(start) != {"grant", "share", "nonce"} or start["grant"] != crypto.digest(grant):
                raise GroupError("Invalid relayed start")
            _bytes(start["share"], 32)
            _bytes(start["nonce"], 32)
            if (not crypto.verify(member["key"], "start", start, body["signature"])
                    or tx.get("start", start) != start):
                raise GroupError("Changed relayed start")
            update = {"start": start}
        elif phase == "answer":
            if set(body) != {"transcript", "signature"}:
                raise GroupError("Invalid relayed answer")
            transcript = body["transcript"]
            if (set(transcript) != {"grant", "start", "answer"} or transcript["grant"] != grant
                    or transcript["start"] != tx.get("start") or set(transcript["answer"]) != {"share", "nonce"}
                    or not crypto.verify(target["key"], "answer", transcript, body["signature"])
                    or tx.get("transcript", transcript) != transcript):
                raise GroupError("Changed relayed answer")
            _bytes(transcript["answer"]["share"], 32)
            _bytes(transcript["answer"]["nonce"], 32)
            update = {"transcript": transcript}
        elif phase in ("confirm", "stored"):
            transcript = tx.get("transcript")
            label = "confirm" if phase == "confirm" else "stored"
            if (transcript is None or set(body) != {"signature", "tag"}
                    or not crypto.verify(sender["key"], label, transcript, body["signature"])):
                raise GroupError("Invalid relayed confirmation")
            _bytes(body["tag"], 32)
            field = "confirmation" if phase == "confirm" else "receipt"
            if tx.get(field, body) != body:
                raise GroupError("Changed relayed confirmation")
            if phase == "stored" and "confirmation" not in tx:
                raise GroupError("Missing relayed initiator confirmation")
            update = {field: body}
            if phase == "stored":
                update["stored"] = True
        else:
            raise GroupError("Unexpected relayed phase")

        def record(s):
            s["transactions"][iid].update(update)
            if phase == "stored":
                s["used"][iid] = crypto.digest(grant)
        self._commit(record)

    def _receive_existing(self, iid, data, *, relay):
        tx = self.state['transactions'][iid]
        grant, phase, body = tx['grant'], data['phase'], data['body']
        if 'recovery' in grant or (not relay and not tx.get('existing')) or tx.get('start'):
            raise GroupError('Unexpected existing-pair receipt')
        sender = next(d for d in (grant['member'], grant['target']) if d['id'] == data['from'])
        self._existing_proof(grant, body, sender, phase)
        consents = tx.get('existing_consents', {})
        if any(not hmac.compare_digest(proof['tag'], body['tag']) for proof in consents.values()):
            raise GroupError('Existing pair credentials do not match')
        if phase == 'existing_saved' and set(consents) != {grant['member']['id'], grant['target']['id']}:
            raise GroupError('Both existing-pair approvals are required')
        if phase == 'existing_saved' and any(value and not consents[sender['id']]['permissions'][right]
                                            for right, value in body['permissions'].items()):
            raise GroupError('Existing-pair receipt increased permissions')
        field = 'existing_consents' if phase == 'existing' else 'existing_receipts'
        previous = tx.get(field, {}).get(sender['id'])
        if previous is not None and previous != body:
            raise GroupError('Changed existing-pair receipt')
        def record(s):
            held = s['transactions'][iid]
            held.setdefault(field, {})[sender['id']] = body
            if relay and len(held.get('existing_receipts', {})) == 2:
                held['stored'] = True
                s['used'][iid] = crypto.digest(grant)
        if previous is None:
            self._commit(record)
        if not relay and phase == 'existing' and previous is None:
            self._finish_existing(iid)

    def _store(self, iid, token, receipt=None):
        tx = self.state["transactions"][iid]
        b = tx["grant"]
        self._check_grant(b, tx["signature"], fresh=not self._finishing(tx))
        if not tx.get("approved"):
            raise GroupError("Local approval is missing")
        initiator = self.id == b["member"]["id"]
        other = b["target"] if initiator else b["member"]
        if other["id"] in self.state["forgotten"]:
            raise GroupError("Local pairing consent was withdrawn")
        existing = self._peer(other["id"])
        if existing and existing.get("token") != token and 'recovery' not in b:
            raise GroupError("The pairing changed")
        if existing is None and len(self._peers()) >= protocol.MAX_PEERS:
            raise GroupError("Peer list is full")
        entry = pairing.peer_entry(protocol.read_id(other["id"]), other["name"], other["platform"], other["port"], token,
                                   b["target_host"] if initiator else b["member_host"], int(self.clock()))
        entry.update(send=b["forward"] if initiator else b["reverse"],
                     allow_drive=b["reverse"] if initiator else b["forward"], group_id=b["group"],
                     group_key=other["key"], group_generation=b["generation"], group_sponsor=b["issuer"]["id"],
                     clipboard_send=False, clipboard_receive=False, files_receive=False, files_send=False)
        if 'recovery' in b:
            restoration = self.state['restorations'][b['recovery']]
            previous = other['id'] if initiator else restoration['previous_local']
            entry['group_recovery_consent'] = {'previous': previous,
                'old_token': restoration.get('old_token', '') if not initiator else ''}
        def prepare(s):
            s["used"][iid] = crypto.digest(b)
            s["transactions"][iid]["committed"] = True
            s["groups"][b["group"]]["members"][other["id"]] = other
            s["pins"][other["id"]] = other
        self._commit(prepare)
        if existing is None or 'recovery' in b:
            self._install(entry)

        def finish(s):
            # The ephemeral secret and the transcript re-derive the token, so once the peer is
            # installed the journal must stop being a second plaintext copy of it. The receipt
            # stays so a confirm the initiator repeats, because ours was lost, is answered.
            tx = s["transactions"][iid]
            tx["stored"] = True
            tx.pop("secret", None)
            if receipt is not None:
                tx["receipt"] = receipt
        self._commit(finish)

    @staticmethod
    def _finishing(tx):
        # A signed answer freezes both shares. Expiry can prevent starting a new
        # exchange, but cannot prevent confirmation of this persisted transcript.
        return bool(tx.get("transcript") or tx.get("stored") or tx.get("committed") or tx.get("confirmation")
                    or len(tx.get('existing_consents', {})) == 2 or (tx.get('existing') and tx.get('approved')))

    def remove(self, group_id, member_id):
        with self.lock:
            self._desktop()
            g = self._group(group_id)
            desc = g["members"].get(member_id)
            if (desc is None or member_id == self.id
                    or not self._authority(group_id, self.id, self.identity["key"], "remove")):
                raise GroupError("Removal is not permitted")
            body = {"v": 1, "id": secrets.token_hex(16), "group": group_id,
                    "issuer": self.identity, "member": member_id, "key": desc["key"], "generation": 1,
                    "recipients": sorted(p for p, d in g["members"].items() if _desktop(d) and p not in (member_id, self.id))}
            body["recipient_keys"] = {p: g["members"][p]["key"] for p in body["recipients"]}
            event = {"body": body, "signature": crypto.sign(self.seed, "remove", body)}
            self._apply_removal(event)
            self.flush()

    def _apply_removal(self, event):
        if set(event) != {"body", "signature"}:
            raise GroupError("Invalid removal")
        b = event["body"]
        if set(b) != {"v", "id", "group", "issuer", "member", "key", "generation", "recipients", "recipient_keys"}:
            raise GroupError("Invalid removal")
        issuer = _descriptor(b["issuer"])
        if protocol.read_id(b["member"]) is None:
            raise GroupError("Invalid removal member")
        _bytes(b["key"], 32)
        if (type(b["v"]) is not int or b["v"] != 1 or type(b["generation"]) is not int or b["generation"] != 1
                or not _identifier(b["id"]) or not _desktop(issuer)
                or not isinstance(b["recipients"], list) or len(b["recipients"]) > 32
                or any(protocol.read_id(p) is None for p in b["recipients"])
                or b["recipients"] != sorted(set(b["recipients"]))
                or not isinstance(b["recipient_keys"], dict) or set(b["recipient_keys"]) != set(b["recipients"])
                or not self._authority(b["group"], issuer["id"], issuer["key"], "remove")
                or not crypto.verify(issuer["key"], "remove", b, event["signature"])):
            raise GroupError("Invalid removal authority")
        for recipient, key in b["recipient_keys"].items():
            _bytes(key, 32)
            held_pin = self.state["pins"].get(recipient)
            if ((recipient == self.id and key != self.identity["key"])
                    or (held_pin is not None and held_pin["key"] != key)):
                raise GroupError("Removal roster changed a pinned identity")
        held = self.state["revocations"].get(b["id"])
        if held is not None:
            if held != event:
                raise GroupError("Changed removal")
            self._enforce()
            return False
        if len(self.state["revocations"]) >= 4096:
            raise GroupError("Group journal is full")
        self._commit(lambda s: s["revocations"].__setitem__(b["id"], event))
        self._enforce()
        return True

    def _enforce(self):
        for entry in list(self._peers()):
            gid = entry.get("group_id")
            if self.locally_forgotten(entry):
                self._forget(entry["id"])
                continue
            if gid and (self._denied(gid, entry.get("group_key")) or self._sponsor_denied(gid, entry.get("group_sponsor"))
                        or self._denied(gid, self.identity["key"])):
                self._forget(entry["id"])
        # The owner's original paired link is also revoked, without affecting unrelated legacy pairs.
        for event in self.state["revocations"].values():
            b = event["body"]
            entry = self._peer(b["member"])
            pin = self.state["pins"].get(b["member"], {})
            membership = self.state["groups"].get(b["group"], {}).get("members", {}).get(b["member"], {})
            if (entry and pin.get("key") == b["key"] and
                    (entry.get("group_id") == b["group"] or (not entry.get("group_id") and membership.get("key") == b["key"]))):
                self._forget(b["member"])
        for gid, g in self.state["groups"].items():
            if self.id == g["owner"]:
                for peer in g["members"]:
                    if peer != self.id:
                        self._enrol_initial(gid, peer)
            else:
                self._enrol_initial(gid, g["owner"])

    def _enrol_initial(self, gid, peer, recovery=None):
        entry = self._peer(peer)
        desc = self._group(gid)["members"].get(peer)
        if entry is None or desc is None or peer in self.state["forgotten"] or self._denied(gid, desc["key"]):
            return
        if entry.get("group_id") and recovery is None:
            return
        enrolled = dict(entry, group_id=gid, group_key=desc["key"], group_sponsor=self._group(gid)["owner"],
                        group_generation=1, group_existing=True)
        saved = self.recovery_permissions().get(recovery or peer, {})
        if not isinstance(saved, dict):
            saved = {}
        valid = saved.get("group") == gid and saved.get("key") == desc["key"]
        if recovery is not None or valid:
            enrolled["group_restore_permissions"] = {right: valid and saved.get(right) is True
                                                     for right in ("send", "allow_drive")}
        if recovery is not None:
            previous = self._peer(recovery)
            enrolled['group_recovery_consent'] = {'previous': recovery,
                'old_token': crypto.digest(previous['token']) if previous is not None else '',
                'current_token': crypto.digest(entry['token'])}
        self._install(enrolled)

    def _removal_routes(self, event):
        b = event["body"]
        if self._denied(b["group"], self.identity["key"]):
            return []
        keys = {**b["recipient_keys"], b["issuer"]["id"]: b["issuer"]["key"]}
        owner = self._group(b["group"])["owner"]
        descriptor = self._group(b["group"])["members"].get(owner, {})
        if descriptor.get("key") in keys.values():
            keys[owner] = descriptor["key"]
        return [peer for peer, key in keys.items() if peer != self.id and self._peer(peer) is not None
                and peer in self._verified and self._verified[peer] == key
                and self.state["pins"].get(peer, {}).get("key") == key
                and _desktop(self.state["pins"][peer]) and not self._denied(b["group"], key)]

    def _phone_routes(self, gid):
        if not _desktop(self.identity) or self._denied(gid, self.identity["key"]):
            return []
        return [peer for peer, desc in self._group(gid)["members"].items()
                if not _desktop(desc) and self._peer(peer) is not None
                and self._verified.get(peer) == desc["key"]
                and not self._denied(gid, desc["key"])]

    def _record_receipt(self, event, receipt):
        if set(receipt) != {"body", "signature"} or set(receipt["body"]) != {"event", "peer", "digest"}:
            raise GroupError("Invalid removal receipt")
        b, removal = receipt["body"], event["body"]
        key = removal["recipient_keys"].get(b["peer"])
        pin = self.state["pins"].get(b["peer"])
        if (key is None or b["event"] != removal["id"] or b["digest"] != crypto.digest(event)
                or (pin is not None and pin["key"] != key)
                or not crypto.verify(key, "ack", b, receipt["signature"])):
            raise GroupError("Invalid removal receipt")
        held = self.state["receipts"].get(b["event"], {}).get(b["peer"])
        if held is not None:
            if held != receipt:
                raise GroupError("Changed removal receipt")
            return False

        def acknowledge(s):
            s["receipts"].setdefault(b["event"], {})[b["peer"]] = receipt
            values = s["acks"].setdefault(b["event"], [])
            if b["peer"] not in values:
                values.append(b["peer"])
        self._commit(acknowledge)
        return True

    def _receive_remove(self, peer, data):
        if peer not in self._removal_routes(data):
            raise GroupError("Removal requires a surviving desktop route")
        fresh = self._apply_removal(data)
        b = data["body"]
        if fresh:
            for target in self._removal_routes(data):
                if target != peer:
                    self._emit(target, "remove", data)
            for target in self._phone_routes(b["group"]):
                self._emit(target, "sync", {"event": data})
        own_recipient = self.id if self.id in b["recipients"] else next((peer for peer, key in b["recipient_keys"].items()
            if key == self.identity["key"]), None)
        if own_recipient is not None:
            ack = {"event": b["id"], "peer": own_recipient, "digest": crypto.digest(data)}
            receipt = {"body": ack, "signature": crypto.sign(self.seed, "ack", ack)}
            new_receipt = self._record_receipt(data, receipt)
            self._emit(peer, "ack", receipt)
            if new_receipt:
                for target in self._removal_routes(data):
                    if target != peer:
                        self._emit(target, "ack", receipt)

    def _receive_sync(self, peer, data):
        if set(data) != {"event"}:
            raise GroupError("Invalid group sync")
        self._receive_remove(peer, data["event"])
        self._emit_ready(peer)

    def _receive_ack(self, peer, data):
        if set(data) != {"body", "signature"} or set(data["body"]) != {"event", "peer", "digest"}:
            raise GroupError("Invalid removal receipt")
        event = self.state["revocations"].get(data["body"]["event"])
        if event is None or peer not in self._removal_routes(event):
            raise GroupError("Invalid removal receipt")
        if self._record_receipt(event, data):
            for target in self._removal_routes(event):
                if target != peer:
                    self._emit(target, "ack", data)

    def flush(self, peer_id=None):
        with self.lock:
            self._expire_pending()
            self._advance_joins()
            for rid, recovery in list(self.state["restorations"].items()):
                if not recovery.get("outgoing") or recovery.get("cancelled"):
                    continue
                b = recovery["event"]["body"]
                if b["expires"] < self.clock():
                    continue
                targets = b["targets"] if b["member"]["id"] in recovery["acks"] else ()
                for target in (b["member"]["id"], *targets):
                    if target not in recovery["acks"] and (peer_id is None or target == peer_id):
                        self._emit(target, "restore", recovery["event"])
                self._advance_restore(rid)
            for event in list(self.state["revocations"].values()):
                eid = event["body"]["id"]
                for target in self._phone_routes(event["body"]["group"]):
                    if peer_id is None or target == peer_id:
                        self._emit(target, "sync", {"event": event})
                pending = set(event["body"]["recipients"]) - set(self.state["acks"].get(eid, [])) - {self.id}
                for target in self._removal_routes(event):
                    if peer_id is None or target == peer_id:
                        if pending or peer_id is not None:
                            self._emit(target, "remove", event)
                        for receipt in self.state["receipts"].get(eid, {}).values():
                            self._emit(target, "ack", receipt)
            for offer in list(self.state["offers"].values()) + list(self.state["setup_receipts"].values()):
                b = offer["event"]["body"]
                target = b["member"]["id"] if offer["outgoing"] else b["owner"]["id"]
                if ((peer_id is None or target == peer_id) and (not self._expired(b) or offer.get("accepted"))
                        and not self._denied(b["group"], b["member"]["key"])):
                    if offer["outgoing"] or offer.get("accepted"):
                        self._emit(target, "setup", offer["event"])
            for iid, tx in list(self.state["transactions"].items()):
                b = tx["grant"]
                if tx.get('existing') or tx.get('existing_consents'):
                    try:
                        self._check_grant(b, tx['signature'], fresh=not self._finishing(tx))
                        if tx.get('relay'):
                            for phase, field in (('existing', 'existing_consents'), ('existing_saved', 'existing_receipts')):
                                for source, body in tx.get(field, {}).items():
                                    target = b['target']['id'] if source == b['member']['id'] else b['member']['id']
                                    if peer_id is None or peer_id == target:
                                        self._emit(target, 'exchange', {'id': iid, 'from': source,
                                            'to': target, 'phase': phase, 'body': body})
                            if not self._expired(b) and not tx.get('stored'):
                                for target in (b['member']['id'], b['target']['id']):
                                    if peer_id is None or peer_id == target:
                                        self._emit(target, 'intro', {'grant': b, 'signature': tx['signature']})
                        elif tx.get('approved'):
                            if peer_id is None or peer_id == b['issuer']['id']:
                                self._exchange(iid, 'existing', tx['existing_consents'][self.id])
                            self._finish_existing(iid)
                    except GroupError:
                        pass
                    continue
                if tx.get("relay"):
                    try:
                        self._check_grant(b, tx["signature"], fresh=not self._finishing(tx))
                    except GroupError:
                        continue
                    if tx.get("receipt"):
                        if peer_id is None or peer_id == b["member"]["id"]:
                            self._emit(b["member"]["id"], "exchange", {"id": iid, "from": b["target"]["id"],
                                "to": b["member"]["id"], "phase": "stored", "body": tx["receipt"]})
                    elif not self._expired(b):
                        for target in (b["member"]["id"], b["target"]["id"]):
                            if peer_id is None or peer_id == target:
                                self._emit(target, "intro", {"grant": b, "signature": tx["signature"]})
                elif tx.get("approved") and (peer_id is None or peer_id == b["issuer"]["id"]):
                    try:
                        self._check_grant(b, tx["signature"], fresh=not self._finishing(tx))
                        if self.id == b["member"]["id"]:
                            if "confirmation" in tx:
                                self._exchange(iid, "confirm", tx["confirmation"])
                            else:
                                self._start(iid)
                        elif "transcript" in tx:
                            self._answer(iid)
                    except GroupError:
                        continue

    def status(self):
        with self.lock:
            result = []
            for gid, g in self.state["groups"].items():
                pending = set()
                for eid, event in self.state["revocations"].items():
                    if event["body"]["group"] == gid:
                        pending.update(set(event["body"]["recipients"]) - set(self.state["acks"].get(eid, [])) - {self.id})
                result.append({"id": gid, "name": g["name"],
                    "members": [copy.deepcopy(d) for d in g["members"].values() if not self._denied(gid, d["key"])],
                    "pending_introductions": sum(tx["grant"]["group"] == gid and not tx.get("stored", False)
                                                 for tx in self.state["transactions"].values()),
                    "pending_removals": len(pending),
                    "pending_reconnections": sum(peer != self.id and self._peer(peer) is None
                        and not self._denied(gid, descriptor["key"]) for peer, descriptor in g["members"].items())})
            return result
