import copy
from dataclasses import dataclass, field
import hmac
import secrets

from . import protocol, secure_desktop


VERSION = 2


def _pairing_id(token):
    return protocol.id_text(protocol.key_id(token))


@dataclass(frozen=True)
class Pair:
    pc: str
    driver: str
    platform: str
    pairing_id: str

    def __post_init__(self):
        if (protocol.read_id(self.pc) is None or protocol.read_id(self.driver) is None
                or self.pc == self.driver or not isinstance(self.platform, str)
                or self.platform not in secure_desktop.DESKTOP_PLATFORMS
                or protocol.read_id(self.pairing_id) is None):
            raise ValueError("invalid secure input pairing")

    @classmethod
    def at_pc(cls, settings, driver):
        if not isinstance(settings, dict) or not isinstance(settings.get("peers"), list):
            raise ValueError("invalid pairing settings")
        matches = [p for p in settings["peers"] if isinstance(p, dict) and p.get("id") == driver]
        if (len(matches) != 1 or not protocol.linkable(matches[0])
                or matches[0].get("in_use", True) is not True or matches[0].get("allow_drive") is not True):
            raise ValueError("ineligible secure input driver")
        peer = matches[0]
        return cls(settings.get("machine_id"), driver, peer.get("platform"), _pairing_id(peer["token"]))

    @classmethod
    def at_driver(cls, identity, entry):
        if (not protocol.linkable(entry) or entry.get("in_use", True) is not True
                or entry.get("send") is not True or entry.get("platform") != "windows"):
            raise ValueError("ineligible secure input target")
        return cls(entry.get("id"), protocol.peer_id_text(identity["id"]), identity.get("platform"),
                   _pairing_id(entry["token"]))

    def context(self):
        return f"beamer-secure-input-v2/{self.pc}/{self.driver}/{self.platform}/{self.pairing_id}".encode("ascii")


@dataclass(frozen=True)
class Grant:
    pair: Pair
    key: bytes = field(repr=False)

    def __post_init__(self):
        if (not isinstance(self.pair, Pair) or not isinstance(self.key, bytes)
                or len(self.key) != protocol.TOKEN_SIZE or not any(self.key)
                or hmac.compare_digest(self.pair.pairing_id, _pairing_id(self.token))):
            raise ValueError("invalid service key")

    @property
    def token(self):
        return protocol.id_text(self.key)

    @classmethod
    def issue(cls, pair):
        return cls(pair, secrets.token_bytes(protocol.TOKEN_SIZE))


class ServiceGrantPolicy(secure_desktop.GrantPolicy):
    def __init__(self, payload, source_load, *, app_version):
        if (not isinstance(payload, dict) or type(payload.get("version")) is not int
                or payload["version"] != VERSION or not isinstance(payload.get("peers"), list)
                or not 1 <= len(payload["peers"]) <= protocol.MAX_PEERS):
            raise ValueError("invalid service snapshot")
        grants, pairings, keys = [], {}, set()
        for record in payload["peers"]:
            if (not isinstance(record, dict) or set(record) != {"id", "platform", "pairing_id", "service_key"}
                    or not protocol.is_paired_token(record["service_key"])):
                raise ValueError("invalid service grant")
            pair = Pair(payload.get("machine_id"), record["id"], record["platform"], record["pairing_id"])
            key = record["service_key"]
            key_id = _pairing_id(key)
            if (key == protocol.id_text(bytes(protocol.TOKEN_SIZE))
                    or key_id in keys or pair.pairing_id in pairings.values()):
                raise ValueError("invalid service key")
            keys.add(key_id)
            pairings[pair.driver] = pair.pairing_id
            grants.append({"id": pair.driver, "platform": pair.platform, "token": key,
                           "allow_drive": True, "in_use": True})
        if keys.intersection(pairings.values()):
            raise ValueError("overlapping service and pairing keys")
        snapshot = dict(payload, peers=grants)
        del snapshot["version"]
        super().__init__(snapshot, source_load, app_version=app_version)
        self._pairings = pairings

    def _matches_pairing(self, peer, grant):
        return hmac.compare_digest(_pairing_id(peer["token"]), self._pairings[grant["id"]])


def _validate(payload):
    ServiceGrantPolicy(payload, lambda: {}, app_version="")


def approve(previous, settings, source_path, name, grant):
    pair = grant.pair
    if Pair.at_pc(settings, pair.driver) != pair:
        raise ValueError("pairing changed during approval")
    peers = []
    if previous is not None:
        _validate(previous)
        if previous["machine_id"] != pair.pc or previous["source_settings"] != str(source_path):
            raise ValueError("grant source changed")
        for peer in previous["peers"]:
            if hmac.compare_digest(peer["service_key"], grant.token):
                raise ValueError("service key already granted")
            if peer["id"] != pair.driver:
                peers.append(peer.copy())
    if any(protocol.linkable(p) and hmac.compare_digest(p["token"], grant.token) for p in settings["peers"]):
        raise ValueError("overlapping service and pairing keys")
    peers.append({"id": pair.driver, "platform": pair.platform, "pairing_id": pair.pairing_id,
                  "service_key": grant.token})
    payload = {"version": VERSION, "machine_id": pair.pc, "source_settings": str(source_path),
               "name": name, "peers": peers}
    policy = ServiceGrantPolicy(payload, lambda: settings, app_version="")
    if not policy.permits(protocol.read_id(pair.driver), protocol.key_id(grant.token), pair.platform):
        raise ValueError("ineligible secure input driver")
    return payload


def revoke(previous, driver):
    _validate(previous)
    payload = copy.deepcopy(previous)
    payload["peers"] = [p for p in payload["peers"] if p["id"] != driver]
    if len(payload["peers"]) == len(previous["peers"]):
        raise ValueError("unknown secure input driver")
    return payload if payload["peers"] else None
