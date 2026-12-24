"""Acknowledged setup for a directly paired desktop.

The journal is local to this installation and bound to the pairing key. A request
is acknowledged only after its receipt is durable. The desktop applies two-sided edits on the app thread.
A duplicate delivery can repeat a receipt, never an edit or a success notice.
"""

import copy
import logging
import time
from pathlib import Path

from . import feature_flags, pinned_portal, protocol
from .group_store import GroupStore, PortableGroupStore
from .i18n import N_, tr

CAPABILITY = protocol.SETUP_ONCE_CAPABILITY
MEDIA_CAPABILITY = protocol.MEDIA_SETUP_CAPABILITY
AUDIO_FEATURES = frozenset(("audio_receive", "audio_switch_receive", "mic_playback"))
MEDIA_FEATURES = AUDIO_FEATURES | {"media_receive"}
MESSAGE = "setup_once"
DESKTOPS = frozenset(("macos", "windows", "linux"))
PREFERENCES = frozenset(("portal", "portal_arrival"))
FEATURES = {
    "audio_receive": N_("audio playback"),
    "audio_switch_receive": N_("audio playback"),
    "mic_playback": N_("microphone playback"),
    "media_receive": N_("media keys"),
    "files_receive": N_("file receiving"),
    "file_staging": N_("copied-file staging"),
    "clipboard_send": N_("clipboard sharing"),
    "clipboard_receive": N_("clipboard receiving"),
    "screen_view": N_("screen viewing"),
    "keyboard_layout": N_("keyboard layout sync"),
    "shared_pointer": N_("shared pointer"),
    "control_send": N_("control from this computer"),
    "control_receive": N_("incoming control"),
}
# Direction names in an offer describe the recipient's setting.
RECIPROCAL = {
    "control_send": "control_receive", "control_receive": "control_send",
    "clipboard_send": "clipboard_receive", "clipboard_receive": "clipboard_send",
}
PORTAL_FIELDS = ("enabled", "size", "position", "idle_opacity")
RETRY_SECONDS = 3
LOGGER = logging.getLogger(__name__)


def capability(message):
    data = read(message)
    return MEDIA_CAPABILITY if data and data["feature"] in MEDIA_FEATURES else CAPABILITY


def outgoing_link(link, cap=CAPABILITY):
    """Older links can be live without supporting acknowledged setup."""
    allowed = getattr(link, "_setup_allowed", None)
    return ((cap == MEDIA_CAPABILITY or feature_flags.PAIRED_SETUP_ENABLED)
            and callable(allowed) and link.live() and allowed(outgoing=True, capability=cap))


def journal(settings_path, vault=None):
    path = Path(settings_path)
    path = path.with_name(path.name + ".setup-once.json")
    return (PortableGroupStore(path, vault, "setup-once") if vault is not None
            else GroupStore(path))


def pairing(entry):
    if (not protocol.linkable(entry) or entry.get("in_use", True) is not True
            or entry.get("platform") not in DESKTOPS or not protocol.read_id(entry.get("id"))
            or entry.get("group_only") is True
            or (entry.get("group_id") and entry.get("group_existing") is not True)):
        return None
    return protocol.key_id(entry["token"])


def transport_allowed(book, peer, key_id, platform, own_caps, peer_caps, *, outgoing=False, capability=CAPABILITY):
    if ((capability != MEDIA_CAPABILITY and not feature_flags.PAIRED_SETUP_ENABLED)
            or key_id is None or platform not in DESKTOPS
            or capability not in own_caps or capability not in peer_caps):
        return False
    text = protocol.peer_id_text(peer)
    entry = next((item for item in book.read() if item.get("id") == text), None)
    return (key_id == pairing(entry)
            and book.group_payload_allowed(peer, {"type": MESSAGE}, outgoing=outgoing))


def portal_preferences(config):
    normalised = pinned_portal.normalise(config)
    return {field: normalised[field] for field in PORTAL_FIELDS}


def valid_value(feature, value):
    if feature == "portal":
        return (type(value) is dict and set(value) == set(PORTAL_FIELDS)
                and type(value["enabled"]) is bool and type(value["idle_opacity"]) is int
                and portal_preferences(value) == value)
    return (feature in FEATURES or feature == "portal_arrival") and type(value) is bool


def read(message):
    if (not isinstance(message, dict) or getattr(message, "malformed", False)
            or set(message) != {"type", "data"} or message["type"] != MESSAGE
            or type(message["data"]) is not dict):
        return None
    data = message["data"]
    kind, feature, revision = (data.get(key) for key in ("kind", "feature", "revision"))
    if (type(feature) is not str or (feature not in FEATURES and feature not in PREFERENCES)
            or type(revision) is not int or not 1 <= revision <= protocol.MAX_SAFE_INTEGER):
        return None
    fields = {"kind", "feature", "revision"}
    if kind == "ack" and feature in PREFERENCES and set(data) == fields:
        return data
    if (kind == "ack" and feature in FEATURES and set(data) == fields | {"decision"}
            and data["decision"] in ("ask", "allowed", "declined", "withdrawn")):
        return data
    if kind == "set" and set(data) == fields | {"value"} and valid_value(feature, data["value"]):
        return data
    return None


def prompt_text(name, feature):
    return tr("{computer} set up {feature}. Turn it on here too?").format(
        computer=name, feature=tr(FEATURES[feature]))


def pending_text(name, connected, supported):
    if not connected:
        return tr("Will set up on {computer} when it's connected").format(computer=name)
    if not supported:
        return tr("Update Beamer on {computer} to finish setup").format(computer=name)
    return tr("Setting up on {computer}…").format(computer=name)


class Setup:
    """Run from the app thread. Socket callbacks must dispatch here on that thread."""

    def __init__(self, store, peers, send, apply, satisfied, *, own_id, clock=time.monotonic):
        self._store = store
        self._peers = peers
        self._send = send
        self._apply = apply
        self._satisfied = satisfied
        self._own_id = own_id
        self._clock = clock
        self._last_sent = {}
        try:
            self._state = store.load()
        except (OSError, ValueError):
            LOGGER.warning("Could not open the paired setup journal")
            self._state = None

    def _save(self, updated):
        try:
            self._store.save(updated)
        except (OSError, ValueError):
            LOGGER.warning("Could not save the paired setup journal")
            return False
        self._state = updated
        return True

    def _pairs(self):
        return {entry["id"]: key.hex() for entry in self._peers()
                if (key := pairing(entry)) is not None}

    def _row(self, state, peer, key):
        row = state.get(peer)
        if type(row) is not dict or row.get("key") != key:
            row = state[peer] = {"key": key, "out": {}, "in": {}}
        return row

    def change(self, feature, value, *, peer=None):
        """Queue an explicit local edit. Do not echo edits applied from a peer."""
        return self.change_many(((peer, feature, value),))

    def change_many(self, changes, *, portal=False):
        """Commit related edits together before any older queued value can be sent."""
        if self._state is None:
            return False
        updated = copy.deepcopy(self._state)
        pairs = self._pairs()
        for peer, feature, value in changes:
            if not valid_value(feature, value):
                raise ValueError("Invalid paired setup value")
            if feature not in MEDIA_FEATURES and not feature_flags.PAIRED_SETUP_ENABLED:
                continue
            for target, key in pairs.items():
                if peer is None or target == peer:
                    row = self._row(updated, target, key)
                    self._queue_edit(row, feature, value, portal)
        if updated == self._state:
            return True
        if not self._save(updated):
            return False
        self.tick()
        return True

    @staticmethod
    def _queue_edit(row, feature, value, portal):
        outgoing = row["out"].get(feature, {})
        received = row["in"].get(RECIPROCAL.get(feature, feature), {})
        if not portal and value is False and feature in LOCAL_FIELDS:
            # Local switches also override earlier grants and unanswered offers.
            # A portal retarget only withdraws its own outgoing file request.
            if received.get("decision") in ("ask", "allowed"):
                received.update(decision="declined", notify=True)
        # A portal must not withdraw a separate request from the file switch.
        if portal and feature == "files_receive" and not value and not outgoing.get("portal"):
            return
        if outgoing.get("value") == value and outgoing.get("decision") != "declined" and (
                (feature not in PREFERENCES and feature not in LOCAL_FIELDS)
                or received.get("revision", 0) < outgoing["revision"]):
            if not portal:
                outgoing.pop("portal", None)
            return
        # A first explicit Off must travel too. A portal only withdraws its own offer.
        if feature in FEATURES and feature not in LOCAL_FIELDS and value is False and not outgoing:
            return
        if received and feature in PREFERENCES:
            received["decision"] = "superseded"
        elif received.get("decision") == "apply":
            received.update(decision="declined", notify=True)
        revision = 1 + max(outgoing.get("revision", 0), received.get("revision", 0))
        row["out"][feature] = dict(revision=revision, value=value, pending=True)
        if portal and feature == "files_receive":
            row["out"][feature]["portal"] = True

    def receive(self, peer, key_id, message):
        data = read(message)
        if self._state is None or data is None or key_id is None:
            return
        key = self._pairs().get(peer)
        if key is None or key_id.hex() != key:
            return
        feature, revision = data["feature"], data["revision"]
        if feature not in MEDIA_FEATURES and not feature_flags.PAIRED_SETUP_ENABLED:
            return
        updated = copy.deepcopy(self._state)
        row = self._row(updated, peer, key)
        outgoing = row["out"].get(feature, {})
        if data["kind"] == "ack":
            decision = data.get("decision")
            if (feature in MEDIA_FEATURES and decision == "ask" and outgoing.get("decision") == "declined"
                    and revision < protocol.MAX_SAFE_INTEGER
                    and outgoing.get("revision") == revision and outgoing["value"]):
                # A recipient reopening consent needs a fresh offer, never a replayed approval.
                outgoing.update(revision=revision + 1, pending=True, decision=None)
                self._save(updated)
                return
            if (outgoing.get("revision") == revision
                    and (outgoing.get("pending") or outgoing.get("decision") == "ask"
                         or decision == "declined")):
                outgoing["pending"] = False
                outgoing["decision"] = decision
                if updated != self._state and self._save(updated):
                    return (feature in PREFERENCES or
                            decision == ("allowed" if outgoing["value"] else "withdrawn"))
            return
        incoming = row["in"].get(feature, {})
        if revision > incoming.get("revision", 0):
            value = data["value"]
            opposite = row["out"].get(RECIPROCAL.get(feature, feature), {})
            if feature in PREFERENCES or feature in LOCAL_FIELDS:
                if (revision, peer) <= (opposite.get("revision", 0), self._own_id):
                    decision = "superseded" if feature in PREFERENCES else "declined"
                elif feature in PREFERENCES or not value:
                    decision = "apply"
                else:
                    decision = "allowed" if self._satisfied(peer, feature) else "ask"
            elif not value:
                decision = "withdrawn"
            elif feature == "screen_view" and incoming.get("decision") in ("allowed", "declined"):
                decision = incoming["decision"]
            else:
                decision = "ask"
            row["in"][feature] = dict(revision=revision, value=value, decision=decision)
            if not self._save(updated):
                return
        saved = self._state[peer]["in"][feature]
        if saved["decision"] != "apply":
            self._receipt(peer, feature, saved)
        self.tick()
        # An older retransmission cannot confirm a different saved prompt.
        if saved["revision"] == revision and saved["value"] == data["value"]:
            return self.prompt_id(peer, feature)

    def _receipt(self, peer, feature, incoming):
        decision = {"decision": incoming["decision"]} if feature in FEATURES else {}
        return self._send(peer, self._message("ack", feature, incoming["revision"], **decision))

    @staticmethod
    def _message(kind, feature, revision, **fields):
        return dict(type=MESSAGE, data=dict(kind=kind, feature=feature, revision=revision, **fields))

    def _current(self):
        if self._state:
            for peer, key in self._pairs().items():
                row = self._state.get(peer)
                if row is not None and row.get("key") == key:
                    if not feature_flags.PAIRED_SETUP_ENABLED:
                        row = dict(row, **{side: {f: v for f, v in row[side].items() if f in MEDIA_FEATURES}
                                          for side in ("in", "out")})
                    yield peer, row

    def tick(self):
        now = self._clock()
        for peer, row in tuple(self._current()):
            for feature, outgoing in row["out"].items():
                if not outgoing["pending"] and outgoing.get("decision") != "ask":
                    continue
                revision = outgoing["revision"]
                retry_key = (peer, row["key"], feature)
                sent_revision, sent_time = self._last_sent.get(retry_key, (0, 0))
                interval = RETRY_SECONDS if outgoing["pending"] else 15
                if sent_revision != revision or now - sent_time >= interval:
                    if self._send(peer, self._message("set", feature, revision, value=outgoing["value"])):
                        self._last_sent[retry_key] = (revision, now)
            for feature, incoming in row["in"].items():
                if incoming["decision"] == "apply":
                    self._finish(peer, feature, incoming, "applied" if feature in PREFERENCES else "withdrawn")
                elif incoming.get("notify") and self._receipt(peer, feature, incoming):
                    updated = copy.deepcopy(self._state)
                    updated[peer]["in"][feature].pop("notify", None)
                    self._save(updated)

    def _finish(self, peer, feature, incoming, decision):
        if (decision != "declined" and feature != "screen_view"
                and not self._apply(peer, feature, incoming["value"])):
            return False
        updated = copy.deepcopy(self._state)
        updated[peer]["in"][feature]["decision"] = decision
        if not self._save(updated):
            return False
        # Record consent before touching a second settings store. In particular
        # a saved display grant must always have a visible revoke control.
        if feature == "screen_view" and decision == "allowed" and not self._apply(peer, feature, incoming["value"]):
            retry = copy.deepcopy(self._state)
            retry[peer]["in"][feature]["decision"] = "ask"
            self._save(retry)
            return False
        self._receipt(peer, feature, updated[peer]["in"][feature])
        return True

    def prompt_id(self, peer, feature):
        for target, row in self._current():
            if target == peer:
                incoming = row["in"].get(feature, {})
                if incoming.get("decision") == "ask":
                    return peer, feature, row["key"], incoming["revision"]
        return None

    def prompts(self):
        return tuple((peer, feature) for peer, row in self._current()
                     for feature, incoming in row["in"].items() if incoming["decision"] == "ask")

    def answer(self, peer, feature, allow):
        for target, row in self._current():
            if target != peer:
                continue
            incoming = row["in"].get(feature)
            if incoming and incoming["decision"] == "ask" and incoming["value"] is True:
                return self._finish(peer, feature, incoming, "allowed" if allow is True else "declined")
        return False

    def pending(self, features):
        return tuple(peer for peer, row in self._current()
                     if any(value["pending"] and feature in features
                            for feature, value in row["out"].items()))

    def requested(self, peer, feature):
        return any(target == peer and row["out"].get(feature, {}).get("value") is True
                   for target, row in self._current())

    def decision(self, peer, feature):
        return next((row["out"].get(feature, {}).get("decision") for target, row in self._current()
                     if target == peer), None)

    def granted(self, peer, feature):
        return any(target == peer and row["in"].get(feature, {}).get("decision") == "allowed"
                   for target, row in self._current())

    def audio_routes(self):
        for peer, row in self._current():
            incoming = frozenset(f for f, r in row["in"].items()
                                 if f in AUDIO_FEATURES and r["value"] and r["decision"] == "allowed")
            outgoing = {f: r.get("decision") for f, r in row["out"].items()
                        if f in AUDIO_FEATURES and r["value"]}
            # Keep refusals visible to the receiver without adding them to its grants.
            playback = row["in"].get("audio_switch_receive", {})
            decision = playback.get("decision") if playback.get("value") else None
            if incoming or outgoing or decision:
                yield peer, bytes.fromhex(row["key"]), incoming, outgoing, decision

    def active_grants(self, feature):
        return tuple(peer for peer, row in self._current()
                     if row["in"].get(feature, {}).get("decision") == "allowed"
                     and row["in"][feature]["value"] is True)

    def grants(self, feature):
        return tuple(peer for peer, row in self._current()
                     if row["in"].get(feature, {}).get("decision") == "allowed")

    def needs_poll(self):
        return any(any(record["pending"] or record.get("decision") == "ask" for record in row["out"].values())
                   or any(record["decision"] in ("apply", "ask") or record.get("notify")
                          for record in row["in"].values())
                   for _, row in self._current())

    def review(self, peer, feature):
        for target, row in self._current():
            record = row["in"].get(feature, {})
            if target == peer and record.get("decision") == "declined" and record["value"]:
                updated = copy.deepcopy(self._state)
                updated[peer]["in"][feature].update(decision="ask", notify=True)
                return self._save(updated)
        return False

    def revoke(self, peer, feature):
        if not self.granted(peer, feature):
            return False
        updated = copy.deepcopy(self._state)
        updated[peer]["in"][feature].update(decision="declined", notify=True)
        if not self._save(updated):
            return False
        self.tick()
        return True

    def clear_retry(self, peer=None):
        if peer is None:
            self._last_sent.clear()
            return
        for key in [item for item in self._last_sent if item[0] == peer]:
            del self._last_sent[key]

    def ensure_media_grant(self, peer):
        """Re-send an agreed media grant at the same revision when a connected peer lacks it."""
        if self._state is None:
            return False
        for target, row in tuple(self._current()):
            if target != peer:
                continue
            outgoing = row["out"].get("media_receive", {})
            if (not outgoing.get("value") or outgoing.get("pending")
                    or outgoing.get("decision") == "declined"):
                return False
            updated = copy.deepcopy(self._state)
            updated[peer]["out"]["media_receive"]["pending"] = True
            if not self._save(updated):
                return False
            self.clear_retry(peer)
            return True
        return False


TRANSFER_FEATURES = frozenset(("files_receive", "file_staging", "clipboard_send",
                               "clipboard_receive", *PREFERENCES))
CONTROL_FEATURES = frozenset(("keyboard_layout", "shared_pointer", "media_receive"))
COMPUTER_FEATURES = frozenset(("screen_view", "control_send", "control_receive"))
LOCAL_FIELDS = {
    "files_receive": "files_receive",
    "file_staging": "clipboard_file_paste",
    "clipboard_send": "clipboard_send_enabled",
    "clipboard_receive": "clipboard_receive_enabled",
    "keyboard_layout": "keyboard_sync",
    "shared_pointer": "shared_pointer_mode",
    "control_send": "send",
    "control_receive": "allow_drive",
}


def paired_entry(peers, peer):
    return next((entry for entry in peers if entry.get("id") == peer and pairing(entry)), None)


def portal_changes(before, after):
    peer = after["peer_id"]
    old = before["peer_id"]
    retargeted = peer != old
    previous, current = portal_preferences(before), portal_preferences(after)
    changes = []
    if old and retargeted and (before["enabled"] or before["receive_enabled"]):
        changes.extend(((old, "portal", dict(previous, enabled=False)),
                        (old, "portal_arrival", False), (old, "files_receive", False)))
    if not peer:
        return changes
    if retargeted or previous != current:
        changes.append((peer, "portal", current))
    if retargeted or before["receive_enabled"] != after["receive_enabled"]:
        changes.append((peer, "portal_arrival", after["receive_enabled"]))
    if retargeted or before["enabled"] != after["enabled"]:
        changes.append((peer, "files_receive", after["enabled"]))
    return changes


def status_text(setup, features, label, connection):
    lines = [pending_text(label(peer), *connection(peer)) for peer in setup.pending(features)]
    for peer, row in setup._current():
        for feature in sorted(features & MEDIA_FEATURES):
            outgoing = row["out"].get(feature, {})
            if not outgoing.get("value"):
                continue
            decision = outgoing.get("decision")
            if decision == "ask":
                text = tr("Waiting for {computer} to allow {feature}.")
            elif decision == "declined":
                text = tr("{computer} declined or turned off {feature}. Review access in Computers there.")
            else:
                continue
            lines.append(text.format(computer=label(peer), feature=tr(FEATURES[feature])))
    if "screen_view" in features:
        for peer, row in setup._current():
            decision = row["out"].get("screen_view", {}).get("decision")
            if decision == "ask":
                lines.append(tr("Waiting for {computer} to approve screen viewing").format(computer=label(peer)))
            elif decision == "declined":
                lines.append(tr("{computer} left screen viewing off").format(computer=label(peer)))
    return "\n".join(lines)


def prompt_detail(feature):
    return tr("This computer can request your main screen. You can turn off access in Computers.")


class DesktopSetup:
    """Apply paired edits on the app thread. Screen capture needs separate local permission."""

    def __init__(self, store, book, own_id, route, label, apply, satisfied, show, changed, responder, *, notice=None):
        self._book = book
        self._responder = responder
        self._route = route
        self.label = label
        self._show = show
        self._changed = changed
        self._save_error = ""
        self._prompt = None
        self._dismiss = None
        self._confirmed = set()
        self._notice = notice
        self._follow_requests = {}
        self.queue = Setup(store, book.peers, self._send, apply, satisfied, own_id=own_id)

    def _send(self, peer, message):
        _connected, post = self._route(peer, MEDIA_CAPABILITY) if capability(message) == MEDIA_CAPABILITY else self._route(peer)
        return bool(post and post(message))

    def connection(self, peer, media=False):
        connected, post = self._route(peer, MEDIA_CAPABILITY) if media else self._route(peer)
        return connected, post is not None

    def change(self, feature, value, *, peer=None):
        result = self.queue.change(feature, value, peer=peer)
        if self._prompt is not None:
            self.poll()
        else:
            self._changed()
        return result

    def portal_changed(self, before, after):
        result = self.queue.change_many(portal_changes(before, after), portal=True)
        self._changed()
        return result

    def direction(self, entry, **changes):
        if pairing(entry) is None:
            return
        for field, feature in (("send", "control_receive"), ("allow_drive", "control_send")):
            if field in changes:
                self.change(feature, changes[field], peer=entry["id"])

    def _pending_connection(self, peer, features):
        pending = tuple(feature for target, row in self.queue._current() if target == peer
                        for feature, record in row["out"].items()
                        if record["pending"] and feature in features)
        if not pending:
            return self.connection(peer, bool(features & MEDIA_FEATURES))
        connected = False
        supported = True
        for media in {feature in MEDIA_FEATURES for feature in pending}:
            is_connected, is_supported = self.connection(peer, media)
            connected = connected or is_connected
            supported = supported and is_supported
        return connected, supported

    def status(self, features):
        if self._save_error and (features & MEDIA_FEATURES or features == COMPUTER_FEATURES):
            return self._save_error
        return status_text(self.queue, features, self.label,
                           lambda peer: self._pending_connection(peer, features))

    def migrate(self, audio, policy, mode, routes):
        """Reconcile saved sender choices without copying receive permissions."""
        from . import key_routes
        self.media_targets(key_routes.media_targets(policy, mode, routes, self.queue._pairs()))
        self.audio_targets(audio)

    def refresh_access(self, audio_changed, keys_changed):
        # Never reconfigure active streams on a timer tick or an unrelated setup edit.
        audio = tuple(self.queue.audio_routes())
        if audio != getattr(self, "_audio_state", ()):
            self._audio_state = audio
            audio_changed()
        keys = self.queue.active_grants("media_receive")
        if keys != getattr(self, "_keys", ()):
            self._keys = keys
            responder = self._responder()
            if responder is not None:
                responder.key_routes_changed()
            keys_changed()

    def media_allowed(self, peer, key_id):
        return any(target == peer and bytes.fromhex(row["key"]) == key_id
                   and row["in"].get("media_receive", {}).get("decision") == "allowed"
                   and row["in"]["media_receive"]["value"] is True
                   for target, row in self.queue._current())

    def media_targets(self, peers):
        self._targets({"media_receive"}, {(peer, "media_receive") for peer in peers})

    def audio_targets(self, raw):
        from .audio_product import audio_setup_changes, runtime_preferences, standalone_send_targets
        targets = {(peer, feature) for peer, feature, _ in audio_setup_changes({}, raw)}
        # Mute stops the stream. Keep an already agreed route so unmuting does not ask
        # again or clear the listener's own mute. A silent route cannot request access.
        prefs = runtime_preferences(raw)
        if prefs['enabled'] and 'hear_controlled' in prefs:
            for peer in standalone_send_targets(prefs, include_muted=True):
                if self.queue.decision(peer, 'audio_switch_receive') == 'allowed':
                    targets.add((peer, 'audio_switch_receive'))
        self._targets(AUDIO_FEATURES, targets)

    def _targets(self, features, targets):
        current = {(peer, feature) for peer, row in self.queue._current()
                   for feature, record in row["out"].items() if feature in features and record["value"]}
        if targets == current:
            return
        changes = [(peer, feature, (peer, feature) in targets) for peer, feature in sorted(current ^ targets)]
        self._saved(self.queue.change_many(changes))
        self._changed()

    def _saved(self, ok):
        self._save_error = "" if ok else tr("Beamer could not save paired access. Check disk space and try again.")

    def review_paired_playback(self, peer):
        # Never use the toggle here. A stale Review click must not revoke a new grant.
        if not any(target == peer and decision == "declined"
                   for target, _, _, _, decision in self.queue.audio_routes()):
            return True
        if not self.queue.review(peer, "audio_switch_receive"):
            return False
        self.poll()
        return True

    def leave_paired_playback(self, peer):
        if not self.queue.granted(peer, "audio_switch_receive"):
            return True
        self.edit_access(peer, "audio_switch_receive")
        return not self.queue.granted(peer, "audio_switch_receive")

    def revoke_media(self, peer=None):
        for target in self.queue.grants("media_receive"):
            if peer is None or peer == target:
                self._saved(self.queue.revoke(target, "media_receive"))
        self.poll()

    def media_access(self):
        for peer, row in self.queue._current():
            for feature, record in row["in"].items():
                if feature not in MEDIA_FEATURES:
                    continue
                if record["decision"] == "allowed":
                    text = tr("Turn off {feature} from {computer}")
                elif record["decision"] == "declined" and record["value"]:
                    text = tr("Review {feature} from {computer}")
                else:
                    continue
                yield peer, feature, text.format(feature=tr(FEATURES[feature]), computer=self.label(peer))

    def edit_access(self, peer, feature):
        if self.queue.granted(peer, feature):
            self._saved(self.queue.revoke(peer, feature))
        else:
            self._saved(self.queue.review(peer, feature))
        self.poll()

    def _also_changed(self, peer):
        if self._notice is not None:
            self._notice(tr("Also changed on {computer}").format(computer=self.label(peer)))

    def follow_approval(self, service, peer):
        state = service.approvals.snapshot(peer)
        key = self.queue._pairs().get(peer)
        if key is None:
            self._follow_requests.pop(peer, None)
            return False
        # The first crossing can offer an already enabled Follow setting locally.
        offer = service.hear_prompt() if state.state == "off" and not state.revoked else None
        if state.state == "incoming" and service.needs_sound_answer(peer) is True:
            return False
        if state.state == "incoming" or (offer and offer[0] == peer):
            sent = (service.respond_to_hear_prompt(offer, allow=True) if offer
                    else service.respond_to_audio_approval(peer, state.request, allow=True, automatic=True))
            if not sent:
                self._save_error = tr("Audio approval could not reach the other computer. Reconnect and try again.")
                self._changed()
            elif self._save_error:
                self._save_error = ""
                self._changed()
            return True
        if state.state == "waiting":
            self._follow_requests[peer] = key, state.request
        elif state.state != "confirming":
            pending = self._follow_requests.pop(peer, None)
            if state.state == "approved":
                if self._save_error:
                    self._save_error = ""
                    self._changed()
                if not state.save_pending and pending == (key, state.grant):
                    self._also_changed(peer)
        return False

    def needs_poll(self):
        return self.queue.needs_poll() or bool(self._confirmed)

    def ensure_media_grant(self, peer):
        peer = protocol.peer_id_text(peer)
        changed = self.queue.ensure_media_grant(peer)
        if changed or (self.queue.requested(peer, "media_receive")
                       and self.queue.decision(peer, "media_receive") != "declined"):
            self.peer_connected(peer)
            return True
        return False

    def peer_connected(self, peer=None):
        if peer is not None:
            peer = protocol.peer_id_text(peer)
        self.queue.clear_retry(peer)
        if self.needs_poll():
            self.poll()
        else:
            self._changed()

    def poll(self):
        self.queue.tick()
        # After a restart or disconnect wait for the sender to repeat the
        # current request. It may have changed target while we were away.
        self._confirmed = {prompt for prompt in self._confirmed if self._current_prompt(prompt)}
        self._changed()
        if self._prompt is not None:
            if not self._book.setup_consent_active:
                self._confirmed.discard(self._prompt)
            if self._prompt in self._confirmed or self._dismiss is None:
                return
            dismiss, self._dismiss = self._dismiss, None
            dismiss()
            if self._prompt is not None:
                return
        for prompt in tuple(self._confirmed):
            peer, feature = prompt[:2]
            self._prompt = prompt
            # A paired computer must never be able to press Turn on for the user.
            self._book.setup_consent_active = True
            visible = False
            try:
                responder = self._responder()
                if responder is not None and not responder.screen_consent_available():
                    return
                visible = self._show(self.label(peer), feature, lambda allow: self._answer(prompt, allow))
                if callable(visible) and self._prompt is prompt:
                    self._dismiss = visible
            except RuntimeError:
                LOGGER.warning("Could not present paired setup consent")
            finally:
                if not visible:
                    self._book.setup_consent_active = False
                    self._prompt = None
            return

    def _current_prompt(self, prompt):
        peer, feature = prompt[:2]
        return (self.queue.prompt_id(peer, feature) == prompt
                and self.connection(peer) == (True, True))

    def _answer(self, prompt, allow):
        if self._prompt is not prompt:
            return
        self._prompt = None
        self._dismiss = None
        peer, feature = prompt[:2]
        try:
            if self._book.setup_consent_active and prompt in self._confirmed and self._current_prompt(prompt):
                self._saved(self.queue.answer(peer, feature, allow))
            self._confirmed.discard(prompt)
        finally:
            self._book.setup_consent_active = False
        self._changed()

    def receive(self, peer, key, message):
        if self.connection(peer, capability(message) == MEDIA_CAPABILITY) == (True, True):
            result = self.queue.receive(peer, key, message)
            if result is True:
                self._also_changed(peer)
            elif result:
                _, feature, _, _ = result
                if feature == "screen_view":
                    self._confirmed.add(result)
                elif self.queue.prompt_id(peer, feature) == result:
                    self._saved(self.queue.answer(peer, feature, True))
        self.poll()

    def screen_access(self, service, peer, *, revoke=False):
        entry = paired_entry(self._book.peers(), peer)
        return bool(entry and service.setup_display(peer, pairing(entry), revoke=revoke))

    def setup_screen(self, peer):
        if not feature_flags.PAIRED_SETUP_ENABLED:
            return False
        entry = paired_entry(self._book.peers(), peer)
        if entry is None:
            return False
        connected, supported = self.connection(peer)
        if connected and not supported:
            return False
        if self.queue.requested(peer, "screen_view"):
            # A declined persistent grant leaves the original attended viewer available.
            return not connected or self.queue.decision(peer, "screen_view") in (None, "ask")
        return self.change("screen_view", True, peer=peer)

    def screen_caption(self, peer):
        return tr("Set up screen viewing") if not self.queue.requested(peer, "screen_view") else tr("View screen")

    def can_set_up_screen(self, peer, *, peers=None):
        if not feature_flags.PAIRED_SETUP_ENABLED:
            return False
        if not paired_entry(self._book.peers() if peers is None else peers, peer) or self.queue.requested(peer, "screen_view"):
            return False
        connected, supported = self.connection(peer)
        return not connected or supported
