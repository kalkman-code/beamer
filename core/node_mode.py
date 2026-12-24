"""Pure Node membership transitions; callers persist one complete result atomically.

Authenticated peer identities come from the paired transport, never from message fields.
Local-consent transitions must only be called by local UI actions. No transition grants
pairing trust, OS permission or permission to send input to a third computer.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import secrets

from core import settings_sync, ways
from core.i18n import N_


FULL_RECORD = {"schema": 1, "role": "full"}
CAPABILITY = "node_mode_v1"
MAX_COUNTER = 2 ** 53 - 2
DEFAULT_TRIGGER_KEYS = frozenset(
    {f"f{i}" for i in range(1, 25)}
    | {f"{name}_{side}" for name in ("alt", "cmd", "ctrl", "shift") for side in ("l", "r")}
    | {"caps_lock", "insert", "delete", "home", "end", "page_up", "page_down", "pause",
       "num_lock", "scroll_lock", "menu", "left", "right", "up", "down"})
PERMISSIONS = frozenset(("input", "screen_capture", "clipboard", "files"))
AUTHORITY_FIELDS = ("node_mode", "node_children", "node_proposals", "node_revocations", "node_child_revocations", "node_revoked_permissions",
                    "node_parent_snapshot")
PREFERENCE_FIELDS = frozenset(settings_sync.STAMPED_KEYS) | frozenset(settings_sync.PC_FIELDS.values()) | {
    "crossing", "shortcut", "crossing_methods", "crossing_edge_parts", "crossing_corner",
    "pointer_speed", "scroll_speed", "reverse_scroll", "mouse_only",
    "same_on_both", "same_groups", "same_set_at", "same_by", "same_stamps", "design_follow_peer",
    "crossing_desk", "crossing_own", "layout", "layout_by", "layout_set_at", "zones",
}
SNAPSHOT_FIELDS = PREFERENCE_FIELDS - {"crossing_desk", "crossing_own", "layout", "layout_by",
                                    "layout_set_at", "zones"}
_RECORD_FIELDS = {"schema", "role", "parent_id", "node_id", "generation", "revision", "status",
                  "consent", "paused", "policy", "digest", "snapshot"}
_ACK_FIELDS = {"parent_id", "node_id", "generation", "revision", "digest"}


class RecoveryRequired(ValueError):
    """Saved authority cannot safely start either Full or managed input services."""


class PolicyRejected(ValueError):
    """No state should be written for this rejected transition."""


def _machine_id(value):
    if not isinstance(value, str) or len(value) != 22:
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "==")
    except (ValueError, binascii.Error):
        return False
    return bool(len(raw) == 16 and any(raw)
                and base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == value)


def _counter(value, minimum=1):
    return type(value) is int and minimum <= value <= MAX_COUNTER


def _names(value, *, allowed=None, limit=128):
    if (not isinstance(value, list) or len(value) > limit
            or any(not isinstance(name, str) or not name or len(name) > 256 for name in value)
            or len(value) != len(set(value))
            or allowed is not None and not set(value) <= set(allowed)):
        raise PolicyRejected(N_("The policy contains invalid or duplicate names"))
    return sorted(value)


def normalise_policy(policy, supported=None, *, trigger_keys=DEFAULT_TRIGGER_KEYS):
    if not isinstance(policy, dict) or set(policy) != {"capabilities", "values", "targets", "permissions", "displays"}:
        raise PolicyRejected("The parent policy is incomplete")
    capabilities = _names(policy["capabilities"], allowed=supported)
    if CAPABILITY not in capabilities:
        raise PolicyRejected(N_("Both computers must support Node mode"))
    values = policy["values"]
    if not isinstance(values, dict) or set(values) != set(settings_sync.STAMPED_KEYS):
        raise PolicyRejected("The policy must contain every managed preference")
    try:
        valid = all(settings_sync._valid(key, value, trigger_keys) for key, value in values.items())
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PolicyRejected(N_("A managed preference is invalid or unsupported"))
    targets = policy["targets"]
    if not isinstance(targets, list) or len(targets) > 64:
        raise PolicyRejected("The target list is invalid")
    seen, routes = set(), []
    for target in targets:
        if not isinstance(target, dict) or set(target) != {"peer", "display", "side", "methods", "parts", "corner"}:
            raise PolicyRejected(N_("A target is incomplete"))
        if (not _machine_id(target["peer"]) or not isinstance(target["display"], str)
                or not target["display"] or len(target["display"]) > 256
                or target["side"] not in ways.EDGES or target["corner"] not in ways.CORNERS):
            raise PolicyRejected(N_("A target identity or physical side is invalid"))
        _names(target["methods"], allowed=("edge", "part", "corner", "shortcut"))
        _names(target["parts"], allowed=ways.PARTS)
        if "part" in target["methods"] and not target["parts"]:
            raise PolicyRejected(N_("A partial edge must name its parts"))
        identity = (target["peer"], target["display"])
        if identity in seen:
            raise PolicyRejected(N_("A target is duplicated"))
        seen.add(identity)
        canonical = copy.deepcopy(target)
        canonical["methods"] = [name for name in ("edge", "part", "corner", "shortcut") if name in target["methods"]]
        canonical["parts"] = [name for name in ways.PARTS if name in target["parts"]]
        routes.append(canonical)
    return {"capabilities": capabilities, "values": copy.deepcopy(values), "targets": routes,
            "permissions": _names(policy["permissions"], allowed=PERMISSIONS),
            "displays": _names(policy["displays"])}


def policy_digest(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def policy_from_settings(settings, platform, *, capabilities=(CAPABILITY,), permissions=(), displays=(),
                         targets=(), trigger_keys=DEFAULT_TRIGGER_KEYS):
    """Build a complete proposal without identity, pairing secrets or local grants."""
    if platform == "mac":
        values = settings_sync.mac_values(settings)
        values["media_policy"] = settings.get("crossing", {}).get("media_policy")
    else:
        values = {key: settings.get(settings_sync.PC_FIELDS.get(key, key))
                  for key in settings_sync.STAMPED_KEYS}
        values["shortcut"] = bool(settings.get("shortcut", False))
        values["shortcut_colour"] = settings.get("shortcut_colour", "match")
        pace, fraction, length, size = settings_sync.effects.design_values(
            values.get("effect_pace"), values.get("effect_size_fraction"),
            values.get("effect_length"), values.get("effect_size"))
        values.update(effect_pace=pace, effect_size_fraction=fraction, effect_length=length, effect_size=size)
    return normalise_policy({"capabilities": list(capabilities), "values": values,
                             "targets": list(targets), "permissions": list(permissions),
                             "displays": list(displays)}, trigger_keys=trigger_keys)


def _record(record):
    if not isinstance(record, dict) or set(record) != _RECORD_FIELDS:
        raise RecoveryRequired("The saved Node membership is incomplete")
    if (type(record["schema"]) is not int or record["schema"] != 1 or record["role"] != "node"
            or not _machine_id(record["parent_id"]) or not _machine_id(record["node_id"])
            or record["parent_id"] == record["node_id"]
            or not _counter(record["generation"]) or not _counter(record["revision"])
            or record["status"] not in ("pending", "active") or record["consent"] is not True
            or type(record["paused"]) is not bool
            or record["status"] == "pending" and not record["paused"]):
        raise RecoveryRequired("The saved Node membership cannot be trusted")
    try:
        policy = normalise_policy(record["policy"])
        if record["digest"] != policy_digest(policy):
            raise PolicyRejected("The saved policy digest differs")
    except (TypeError, ValueError) as exc:
        raise RecoveryRequired("The saved Node policy is invalid") from exc
    return {**copy.deepcopy(record), "policy": policy}


def _revocations(settings):
    value = settings.get("node_revocations", {})
    if not isinstance(value, dict) or any(not _machine_id(key) or not _counter(generation)
                                          for key, generation in value.items()):
        raise RecoveryRequired("The saved membership revocations are invalid")
    return dict(value)


def load_record(settings):
    record = _checked(settings)
    return copy.deepcopy(record) if record is FULL_RECORD or record is settings.get("node_mode") else record


def _checked(settings):
    """load_record's validation, returning the saved record itself where load_record copies it.
    Hot-path role checks validate without copying the saved record."""
    if not isinstance(settings, dict):
        raise RecoveryRequired("The settings document is invalid")
    _revocations(settings)
    try:
        _names(settings.get("node_revoked_permissions", []), allowed=PERMISSIONS)
    except PolicyRejected as exc:
        raise RecoveryRequired("The local permission revocations are invalid") from exc
    children = settings.get("node_children", {})
    child_revocations = settings.get("node_child_revocations", {})
    if not isinstance(child_revocations, dict) or any(not _machine_id(key) or not _counter(value)
                                                      for key, value in child_revocations.items()):
        raise RecoveryRequired("The saved child revocations are invalid")
    if not isinstance(children, dict) or len(children) > 32:
        raise RecoveryRequired("The saved child memberships are invalid")
    for child_id, child in children.items():
        checked = _record(child)
        if checked["node_id"] != child_id or checked["parent_id"] != settings.get("machine_id"):
            raise RecoveryRequired("A child membership belongs to another computer")
        if checked["generation"] <= child_revocations.get(child_id, 0):
            raise RecoveryRequired("A child membership was revoked locally")
    proposals = settings.get("node_proposals", {})
    if not isinstance(proposals, dict) or not set(proposals) <= set(children):
        raise RecoveryRequired("The saved child policy proposals are invalid")
    for child_id, proposal in proposals.items():
        child = children[child_id]
        if (not isinstance(proposal, dict) or set(proposal) != _ACK_FIELDS | {"policy"}
                or any(proposal[key] != child[key] for key in ("parent_id", "node_id", "generation"))
                or not _counter(proposal["revision"]) or proposal["revision"] <= child["revision"]):
            raise RecoveryRequired("A child proposal belongs to another membership or is stale")
        try:
            proposed = normalise_policy(proposal["policy"])
            if proposal["digest"] != policy_digest(proposed):
                raise PolicyRejected("The desired policy digest differs")
        except (ValueError, TypeError) as exc:
            raise RecoveryRequired("A desired child policy is invalid") from exc
    record = settings.get("node_mode", FULL_RECORD)
    if record == FULL_RECORD and type(record.get("schema")) is int:
        return FULL_RECORD
    if isinstance(record, dict) and set(record) == {"schema", "role", "reason"}:
        if (type(record["schema"]) is int and record["schema"] == 1 and record["role"] == "recovery"
                and isinstance(record["reason"], str)):
            return record
    checked = _record(record)
    if children or checked["generation"] <= _revocations(settings).get(checked["parent_id"], 0):
        raise RecoveryRequired("The Node membership is revoked or forms a chain")
    if settings.get("machine_id") != checked["node_id"]:
        raise RecoveryRequired("The Node membership belongs to another computer")
    return checked


def runtime_role(settings):
    try:
        return _checked(settings)["role"]
    except RecoveryRequired:
        return "recovery"


def management_active(settings):
    return runtime_role(settings) != "full" or bool(settings.get("node_children"))


def runtime_status(settings, *, supported, permissions=(), displays=(), connected=False):
    """A disconnected or newly unsupported node retains policy but cannot arm input."""
    try:
        record = load_record(settings)
        if record["role"] != "node":
            return {"role": record["role"], "can_arm": record["role"] == "full", "reason": ""}
        if record["status"] != "active" or record["paused"]:
            return {"role": "node", "can_arm": False, "reason": N_("Node mode is paused locally")}
        normalise_policy(record["policy"], supported)
        _facts(record["policy"], settings, permissions, displays)
        if not connected:
            return {"role": "node", "can_arm": False, "reason": N_("Parent offline; keeping the last acknowledged revision")}
        return {"role": "node", "can_arm": True, "reason": ""}
    except (RecoveryRequired, PolicyRejected) as exc:
        return {"role": runtime_role(settings), "can_arm": False, "reason": str(exc)}


def require_full(settings):
    if runtime_role(settings) != "full":
        raise RecoveryRequired("Open the local Node or recovery window instead of Full Beamer")


def ensure_writable(before, after):
    """Generic preference writers cannot modify authority or race a managed revision."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise PolicyRejected("Settings must remain a complete document")
    if any(before.get(key) != after.get(key) for key in AUTHORITY_FIELDS):
        raise PolicyRejected("Membership can only change through a local Node transaction")
    if runtime_role(before) == "recovery" or runtime_role(after) == "recovery":
        raise PolicyRejected("Recovery settings can only change through an explicit local recovery")
    if management_active(before) or management_active(after):
        if any(before.get(key) != after.get(key) for key in ("machine_id", "port")):
            raise PolicyRejected("The managed computer identity cannot change")
        def peer_authority(settings):
            return [{key: peer.get(key) for key in ("id", "token", "port", "send", "allow_drive", "in_use",
                                                    "left_out", "ways", "drawn", "desktop_context")}
                    for peer in settings.get("peers", [])]
        if peer_authority(before) != peer_authority(after):
            raise PolicyRejected("Pairing and local control grants require a local Node transaction")
        if any(before.get(key) != after.get(key) for key in PREFERENCE_FIELDS):
            raise PolicyRejected("Managed preferences cannot be changed by a legacy writer")


def _snapshot(settings):
    snapshot = {key: copy.deepcopy(settings[key]) for key in SNAPSHOT_FIELDS if key in settings}
    if isinstance(snapshot.get("crossing"), dict):
        snapshot["crossing"] = {key: value for key, value in snapshot["crossing"].items()
                                if key in settings_sync.STAMPED_KEYS or key == "methods"}
    return snapshot


def _valid_snapshot(snapshot):
    if not isinstance(snapshot, dict) or not snapshot or not set(snapshot) <= SNAPSHOT_FIELDS:
        return False
    try:
        crossing = snapshot.get("crossing", {})
        if not isinstance(crossing, dict) or not set(crossing) <= set(settings_sync.STAMPED_KEYS) | {"methods"}:
            return False
        for key, value in crossing.items():
            if key == "methods":
                _names(value, allowed=("edge", "part", "corner", "shortcut", "notch"))
            elif not settings_sync._valid(key, value, DEFAULT_TRIGGER_KEYS):
                return False
        reverse = {value: key for key, value in settings_sync.PC_FIELDS.items()}
        for key, value in snapshot.items():
            canonical = reverse.get(key, key)
            if canonical in settings_sync.STAMPED_KEYS and not settings_sync._valid(canonical, value, DEFAULT_TRIGGER_KEYS):
                return False
            if key in ("pointer_speed", "scroll_speed") and (type(value) not in (int, float) or not .05 <= value <= 20):
                return False
            if key in ("mouse_only", "reverse_scroll", "same_on_both") and type(value) is not bool:
                return False
        json.dumps(snapshot, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _suspend(settings):
    settings.update(same_on_both=False, same_groups=[], design_follow_peer="")
    return settings


def _paired(settings, peer_id):
    return next((peer for peer in settings.get("peers", []) if isinstance(peer, dict)
                 and peer.get("id") == peer_id and isinstance(peer.get("token"), str)
                 and peer["token"] and peer.get("port") != 0
                 and peer.get("platform") not in ("ios", "android", "phone")), None)


def _facts(policy, settings, permissions, displays):
    revoked = set(settings.get("node_revoked_permissions", []))
    required = set(policy["permissions"]) | (set(policy["capabilities"]) & PERMISSIONS)
    if policy["targets"]:
        required.add("input")
    if not required <= set(permissions) - revoked:
        raise PolicyRejected(N_("A required permission must be granted locally"))
    if not set(policy["displays"]) <= set(displays):
        raise PolicyRejected(N_("A required physical display is unavailable"))
    for target in policy["targets"]:
        peer = _paired(settings, target["peer"])
        if (peer is None or peer.get("send") is not True or peer.get("in_use") is not True
                or target["display"] not in displays):
            raise PolicyRejected(N_("A target needs an existing local pairing, route permission and display"))


def _new_record(settings, parent_id, node_id, generation, policy, snapshot):
    if not _counter(generation) or generation <= _revocations(settings).get(parent_id, 0):
        raise PolicyRejected("This membership generation is revoked or invalid")
    return {"schema": 1, "role": "node", "parent_id": parent_id, "node_id": node_id,
            "generation": generation, "revision": 1, "status": "pending", "consent": True,
            "paused": True, "policy": copy.deepcopy(policy), "digest": policy_digest(policy),
            "snapshot": copy.deepcopy(snapshot)}


def begin_enrolment(settings, parent_id, generation, policy, *, local_consent, supported,
                    parent_role="full", parent_children=(), node_has_children=False,
                    permissions=(), displays=(), trigger_keys=DEFAULT_TRIGGER_KEYS):
    """Peer role/children must be authenticated discovery state, not fields of the offer."""
    if runtime_role(settings) != "full":
        raise PolicyRejected(N_("Leave the existing membership before choosing a parent"))
    if (local_consent is not True or not _machine_id(settings.get("machine_id"))
            or not _machine_id(parent_id) or parent_id == settings["machine_id"]
            or parent_role != "full" or settings.get("node_children") or node_has_children
            or settings["machine_id"] in parent_children or _paired(settings, parent_id) is None):
        raise PolicyRejected(N_("This computer cannot accept the proposed parent"))
    proposed = normalise_policy(policy, supported, trigger_keys=trigger_keys)
    _facts(proposed, settings, permissions, displays)
    saved = copy.deepcopy(settings)
    saved["node_mode"] = _new_record(settings, parent_id, settings["machine_id"], generation,
                                     proposed, _snapshot(settings))
    return _suspend(saved)


def acknowledgement(settings):
    record = load_record(settings)
    if record["role"] != "node":
        raise PolicyRejected("There is no Node membership to acknowledge")
    return {key: copy.deepcopy(record[key]) for key in _ACK_FIELDS}


def _ack_matches(record, authenticated_peer, expected_peer, envelope):
    if (authenticated_peer != expected_peer or not isinstance(envelope, dict)
            or set(envelope) != _ACK_FIELDS
            or any(type(envelope[key]) is not type(record[key]) or envelope[key] != record[key]
                   for key in _ACK_FIELDS)):
        raise PolicyRejected("The acknowledgement does not match the complete membership revision")


def acknowledge(settings, authenticated_peer, envelope, *, permissions=(), displays=(), platform=None):
    record = load_record(settings)
    if record["role"] != "node" or record["status"] != "pending":
        raise PolicyRejected("There is no pending enrolment")
    _ack_matches(record, authenticated_peer, record["parent_id"], envelope)
    _facts(record["policy"], settings, permissions, displays)
    record.update(status="active", paused=False)
    saved = copy.deepcopy(settings)
    saved["node_mode"] = record
    return materialise(saved, record, platform=platform) if platform else saved


def policy_envelope(record, policy, revision):
    current = _record(record)
    proposed = normalise_policy(policy)
    if not _counter(revision) or revision <= current["revision"]:
        raise PolicyRejected("The revision must increase")
    return {"parent_id": current["parent_id"], "node_id": current["node_id"],
            "generation": current["generation"], "revision": revision,
            "policy": proposed, "digest": policy_digest(proposed)}


def accept_policy(record, envelope, supported, *, authenticated_peer, permissions=(), displays=(),
                  trigger_keys=DEFAULT_TRIGGER_KEYS):
    try:
        current = _record(record)
    except RecoveryRequired as exc:
        raise PolicyRejected("The local membership requires recovery") from exc
    if current["paused"] or current["status"] != "active":
        raise PolicyRejected(N_("Node mode is paused locally or awaits acknowledgement"))
    if (not isinstance(envelope, dict) or set(envelope) != _ACK_FIELDS | {"policy"}
            or authenticated_peer != current["parent_id"]
            or any(envelope[key] != current[key] for key in ("parent_id", "node_id", "generation"))
            or not _counter(envelope["generation"]) or not _counter(envelope["revision"])
            or envelope["revision"] <= current["revision"]):
        raise PolicyRejected("The policy is stale or belongs to another membership")
    proposed = normalise_policy(envelope["policy"], supported, trigger_keys=trigger_keys)
    if envelope["digest"] != policy_digest(proposed):
        raise PolicyRejected("The complete policy digest differs")
    if not set(proposed["permissions"]) <= set(permissions) or not set(proposed["displays"]) <= set(displays):
        raise PolicyRejected("A required local permission or display is unavailable")
    current.update(policy=proposed, revision=envelope["revision"], digest=envelope["digest"])
    return current


def apply_policy(settings, authenticated_peer, envelope, supported, *, permissions=(), displays=(),
                 platform=None, trigger_keys=DEFAULT_TRIGGER_KEYS):
    current = load_record(settings)
    if current["role"] != "node":
        raise PolicyRejected("There is no active Node membership")
    staged = accept_policy(current, envelope, supported, authenticated_peer=authenticated_peer,
                           permissions=permissions, displays=displays, trigger_keys=trigger_keys)
    _facts(staged["policy"], settings, permissions, displays)
    saved = copy.deepcopy(settings)
    saved["node_mode"] = staged
    return materialise(saved, staged, platform=platform) if platform else saved


def materialise(settings, record, *, platform):
    """Apply a complete policy after all checks, retaining local identity and grant fields."""
    checked = _record(record)
    if checked["node_id"] != settings.get("machine_id"):
        raise PolicyRejected("The policy belongs to another computer")
    if checked["status"] != "active" or checked["paused"]:
        raise PolicyRejected("A paused or unacknowledged policy cannot be materialised")
    saved = copy.deepcopy(settings)
    values = checked["policy"]["values"]
    if platform == "mac":
        saved = settings_sync.apply_mac(saved, values)
        saved["crossing"]["media_policy"] = values["media_policy"]
        saved["shortcut"] = values["shortcut"]
    elif platform in ("pc", "windows", "linux"):
        for key in settings_sync.STAMPED_KEYS:
            saved[settings_sync.PC_FIELDS.get(key, key)] = copy.deepcopy(values[key])
    else:
        raise PolicyRejected("The local preference platform is unknown")
    targets = checked["policy"]["targets"]
    groups = {}
    for target in targets:
        peer = _paired(saved, target["peer"])
        if peer is None or peer.get("send") is not True or peer.get("in_use") is not True:
            raise PolicyRejected(N_("The target no longer has local route permission"))
        groups.setdefault(target["peer"], []).append(target)
    for peer in saved.get("peers", []):
        wanted = groups.get(peer.get("id"), [])
        parts = {part for target in wanted for part in (ways.PARTS if "edge" in target["methods"] else target["parts"])}
        corners = {target["corner"] for target in wanted if "corner" in target["methods"]}
        peer["ways"] = {"edge": any(set(target["methods"]) & {"edge", "part"} for target in wanted),
                        "thirds": [part for part in ways.PARTS if part in parts] or list(ways.PARTS),
                        "edges": [side for side in ways.EDGES if any(target["side"] == side for target in wanted)],
                        "corner": bool(corners), "corner_at": next(iter(sorted(corners)), "top_left"),
                        "corners": sorted(corners), "notch": False}
        peer.pop("drawn", None)
    if targets:
        compiled = ways.compile_layout(saved, saved.get("layout", {}), platform=platform,
                                       live=lambda _peer: True, gone=lambda _peer: False)
        if not compiled.get("accepted"):
            raise PolicyRejected(N_("The complete target layout cannot be compiled"))
        routes = []
        for target in targets:
            for method in target["methods"]:
                if method == "shortcut":
                    continue
                matches = [zone for zone in compiled["settings"]["zones"]
                           if zone.get("peer") == target["peer"] and zone.get("display") == target["display"]
                           and zone.get("side") == target["side"] and zone.get("kind") == method
                           and (method != "part" or zone.get("parts") == target["parts"])
                           and (method != "corner" or zone.get("corner") == target["corner"])]
                if not matches:
                    raise PolicyRejected(N_("A requested target is unavailable on the physical layout"))
                routes.extend(copy.deepcopy(matches))
        saved["zones"] = routes
    else:
        saved["zones"] = []
    return _suspend(saved)


def set_paused(settings, paused, *, permissions=(), displays=()):
    record = load_record(settings)
    if record["role"] != "node" or type(paused) is not bool:
        raise PolicyRejected(N_("There is no Node membership to pause"))
    if not paused:
        if record["status"] != "active":
            raise PolicyRejected(N_("Enrolment is not acknowledged"))
        _facts(record["policy"], settings, permissions, displays)
    saved = copy.deepcopy(settings)
    saved["node_mode"]["paused"] = paused
    return saved


def emergency_release(settings):
    return set_paused(settings, True)


def revoke_permissions(settings, permissions):
    names = _names(list(permissions), allowed=PERMISSIONS)
    saved = emergency_release(settings)
    saved["node_revoked_permissions"] = sorted(set(saved.get("node_revoked_permissions", [])) | set(names))
    return saved




def _disable_remote(settings):
    peers = settings.get("peers", [])
    peers = [peer for peer in peers if isinstance(peer, dict)] if isinstance(peers, list) else []
    settings["peers"] = peers
    for peer in peers:
        peer.update(send=False, allow_drive=False, in_use=False, linked=False)
    settings["zones"] = []
    settings["layout"] = {}
    settings.pop("crossing_desk", None)
    settings.pop("crossing_own", None)
    return _suspend(settings)


def _revoke_membership(settings):
    saved = copy.deepcopy(settings) if isinstance(settings, dict) else {}
    record = saved.get("node_mode", {})
    revocations = saved.get("node_revocations", {})
    revocations = {key: value for key, value in revocations.items() if _machine_id(key) and _counter(value)} if isinstance(revocations, dict) else {}
    if isinstance(record, dict) and _machine_id(record.get("parent_id")) and _counter(record.get("generation")):
        parent = record["parent_id"]
        revocations[parent] = max(revocations.get(parent, 0), record["generation"])
    saved["node_revocations"] = revocations
    saved["node_mode"] = copy.deepcopy(FULL_RECORD)
    return _disable_remote(saved)


def leave(settings, choice="keep", *, forget_parent=False):
    if choice not in ("keep", "restore") or type(forget_parent) is not bool:
        raise PolicyRejected(N_("Choose Keep current or Restore before leaving"))
    role = runtime_role(settings)
    if role == "full":
        raise PolicyRejected(N_("This computer is already Full"))
    original = settings.get("node_mode", {})
    saved = _revoke_membership(settings)
    if role == "recovery" and choice == "keep":
        saved["node_mode"] = {"schema": 1, "role": "recovery", "reason": "The current preferences need local recovery"}
    if forget_parent and isinstance(original, dict):
        saved["peers"] = [peer for peer in saved.get("peers", []) if peer.get("id") != original.get("parent_id")]
    if choice == "restore":
        snapshot = original.get("snapshot") if isinstance(original, dict) else None
        if not _valid_snapshot(snapshot):
            saved["node_mode"] = {"schema": 1, "role": "recovery", "reason": "The saved preferences cannot be restored"}
            return saved
        for key in SNAPSHOT_FIELDS:
            saved.pop(key, None)
        saved.update(copy.deepcopy(snapshot))
        _disable_remote(saved)
    return saved


def recover_full(settings, *, local_consent):
    if local_consent is not True:
        raise PolicyRejected("Safe Full recovery requires an explicit local choice")
    revoked = _revoke_membership(settings)
    children = revoked.get('node_children', {})
    existing_children = revoked.get('node_child_revocations', {})
    child_revocations = ({key: value for key, value in existing_children.items()
                          if _machine_id(key) and _counter(value)}
                         if isinstance(existing_children, dict) else {})
    if isinstance(children, dict):
        for child_id, child in children.items():
            if (_machine_id(child_id) and isinstance(child, dict) and _counter(child.get('generation'))):
                child_revocations[child_id] = max(child_revocations.get(child_id, 0), child['generation'])
    machine_id = revoked.get("machine_id")
    if not _machine_id(machine_id):
        machine_id = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    saved = {"schema": 6, "machine_id": machine_id, "name": "", "port": 24820,
             "peers": [], "zones": [], "layout": {}, "layout_set_at": 0, "layout_by": "",
             "crossing": {}, "shortcut": False, "migrated_token_sha256": "",
             "mobile_ever_paired": False, "node_mode": copy.deepcopy(FULL_RECORD), "node_children": {},
             "node_revocations": revoked["node_revocations"], "node_revoked_permissions": sorted(PERMISSIONS)}
    saved['node_child_revocations'] = child_revocations
    return _suspend(saved)


def begin_parent(settings, node_id, generation, policy, *, local_consent, supported,
                 node_role="full", node_children=(), trigger_keys=DEFAULT_TRIGGER_KEYS):
    require_full(settings)
    if (local_consent is not True or not _machine_id(settings.get("machine_id"))
            or not _machine_id(node_id) or node_id == settings.get("machine_id")
            or node_role != "full" or node_children or _paired(settings, node_id) is None
            or node_id in settings.get("node_children", {})):
        raise PolicyRejected(N_("This computer cannot manage the proposed node"))
    proposed = normalise_policy(policy, supported, trigger_keys=trigger_keys)
    if not _counter(generation) or generation <= settings.get("node_child_revocations", {}).get(node_id, 0):
        raise PolicyRejected(N_("This child membership generation is revoked"))
    saved = copy.deepcopy(settings)
    children = saved.setdefault("node_children", {})
    if len(children) >= 32:
        raise PolicyRejected(N_("This parent already manages the maximum number of nodes"))
    if not children:
        saved["node_parent_snapshot"] = _snapshot(settings)
    children[node_id] = _new_record(settings, settings["machine_id"], node_id, generation,
                                     proposed, {})
    return _suspend(saved)


def acknowledge_parent(settings, authenticated_peer, envelope):
    require_full(settings)
    child = settings.get("node_children", {}).get(authenticated_peer)
    if child is None:
        raise PolicyRejected("There is no pending child membership")
    child = _record(child)
    desired = settings.get("node_proposals", {}).get(authenticated_peer)
    _ack_matches(desired or child, authenticated_peer, child["node_id"], envelope)
    saved = copy.deepcopy(settings)
    if desired:
        saved["node_children"][authenticated_peer].update(
            policy=copy.deepcopy(desired["policy"]), revision=desired["revision"], digest=desired["digest"])
        saved["node_proposals"].pop(authenticated_peer)
    saved["node_children"][authenticated_peer].update(status="active", paused=False)
    return saved


def propose_policy(settings, node_id, policy, revision, *, local_consent, supported,
                   trigger_keys=DEFAULT_TRIGGER_KEYS):
    """Keep desired and acknowledged policies separate while a node is offline or rejects one."""
    require_full(settings)
    child = settings.get("node_children", {}).get(node_id)
    if local_consent is not True or child is None or child["status"] != "active":
        raise PolicyRejected(N_("Choose a connected, enrolled node locally before proposing policy"))
    proposed = normalise_policy(policy, supported, trigger_keys=trigger_keys)
    floor = settings.get("node_proposals", {}).get(node_id, child)["revision"]
    if not _counter(revision) or revision <= floor:
        raise PolicyRejected("A desired policy revision must increase monotonically")
    saved = copy.deepcopy(settings)
    saved.setdefault("node_proposals", {})[node_id] = policy_envelope(child, proposed, revision)
    return saved


def desired_envelope(settings, node_id):
    require_full(settings)
    child = settings.get("node_children", {}).get(node_id)
    if child is None:
        raise PolicyRejected(N_("This computer does not manage that node"))
    desired = settings.get("node_proposals", {}).get(node_id)
    return copy.deepcopy(desired if desired is not None else
                         {key: child[key] for key in _ACK_FIELDS | {"policy"}})


def release_child(settings, node_id):
    require_full(settings)
    if node_id not in settings.get("node_children", {}):
        raise PolicyRejected(N_("This computer does not manage that node"))
    saved = copy.deepcopy(settings)
    child = saved["node_children"].pop(node_id)
    saved.get("node_proposals", {}).pop(node_id, None)
    saved.setdefault("node_child_revocations", {})[node_id] = max(
        child["generation"], saved.get("node_child_revocations", {}).get(node_id, 0))
    return _suspend(saved)
