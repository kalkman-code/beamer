"""Acknowledged setup for a directly paired desktop.

The journal is local to this installation and bound to the pairing key. A request
is acknowledged only after its receipt is durable. Consent and application of
preferences are separate from delivery, so reconnecting cannot duplicate a prompt.
"""

import copy
import logging
import time
from pathlib import Path

from . import feature_flags, pinned_portal, protocol
from .group_store import GroupStore, PortableGroupStore
from .i18n import N_, tr

CAPABILITY = protocol.SETUP_ONCE_CAPABILITY
MESSAGE = "setup_once"
DESKTOPS = frozenset(("macos", "windows", "linux"))
PREFERENCES = frozenset(("portal", "portal_arrival"))
FEATURES = {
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
PORTAL_FIELDS = ("enabled", "size", "position", "idle_opacity")
RETRY_SECONDS = 3
LOGGER = logging.getLogger(__name__)


def outgoing_link(link):
    """Older links can be live without supporting acknowledged setup."""
    allowed = getattr(link, "_setup_allowed", None)
    return feature_flags.PAIRED_SETUP_ENABLED and callable(allowed) and link.live() and allowed(outgoing=True)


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


def transport_allowed(book, peer, key_id, platform, own_caps, peer_caps, *, outgoing=False):
    if (not feature_flags.PAIRED_SETUP_ENABLED or key_id is None or platform not in DESKTOPS
            or CAPABILITY not in own_caps or CAPABILITY not in peer_caps):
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
        received = row["in"].get(feature, {})
        # A portal must not withdraw a separate request from the file switch.
        if portal and feature == "files_receive" and not value and not outgoing.get("portal"):
            return
        if outgoing.get("value") == value and (
                feature not in PREFERENCES or received.get("decision") not in ("apply", "applied")):
            if not portal:
                outgoing.pop("portal", None)
            return
        # False withdraws a queued request. It cannot disable permission on a peer.
        if feature in FEATURES and value is False and not outgoing:
            return
        if feature in PREFERENCES and received:
            received["decision"] = "superseded"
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
        updated = copy.deepcopy(self._state)
        row = self._row(updated, peer, key)
        outgoing = row["out"].get(feature, {})
        if data["kind"] == "ack":
            decision = data.get("decision")
            if (outgoing.get("revision") == revision
                    and (outgoing.get("pending") or outgoing.get("decision") == "ask"
                         or (feature == "screen_view" and decision == "declined"))):
                outgoing["pending"] = False
                outgoing["decision"] = decision
                if updated != self._state:
                    self._save(updated)
            return
        incoming = row["in"].get(feature, {})
        if revision > incoming.get("revision", 0):
            value = data["value"]
            decision = incoming.get("decision")
            if feature in PREFERENCES:
                decision = ("apply" if (revision, peer) > (outgoing.get("revision", 0), self._own_id)
                            else "superseded")
            elif decision not in ("allowed", "declined"):
                if not value:
                    decision = "withdrawn"
                else:
                    decision = "allowed" if self._satisfied(peer, feature) else "ask"
            row["in"][feature] = dict(revision=revision, value=value, decision=decision)
            if not self._save(updated):
                return
        saved = self._state[peer]["in"][feature]
        self._receipt(peer, feature, saved)
        self.tick()

    def _receipt(self, peer, feature, incoming):
        decision = {"decision": incoming["decision"]} if feature in FEATURES else {}
        self._send(peer, self._message("ack", feature, incoming["revision"], **decision))

    @staticmethod
    def _message(kind, feature, revision, **fields):
        return dict(type=MESSAGE, data=dict(kind=kind, feature=feature, revision=revision, **fields))

    def _current(self):
        if self._state:
            for peer, key in self._pairs().items():
                row = self._state.get(peer)
                if row is not None and row.get("key") == key:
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
                    self._last_sent[retry_key] = (revision, now)
                    self._send(peer, self._message("set", feature, revision, value=outgoing["value"]))
            for feature, incoming in row["in"].items():
                if incoming["decision"] == "apply":
                    self._finish(peer, feature, incoming, "applied")

    def _finish(self, peer, feature, incoming, decision):
        if decision in ("allowed", "applied") and not self._apply(peer, feature, incoming["value"]):
            return False
        updated = copy.deepcopy(self._state)
        updated[peer]["in"][feature]["decision"] = decision
        if not self._save(updated):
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
            if incoming and incoming["decision"] == "ask":
                return self._finish(peer, feature, incoming, "allowed" if allow else "declined")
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

    def grants(self, feature):
        return tuple(peer for peer, row in self._current()
                     if row["in"].get(feature, {}).get("decision") == "allowed")

    def needs_poll(self):
        return any(any(record["pending"] or record.get("decision") == "ask" for record in row["out"].values())
                   or any(record["decision"] in ("apply", "ask") for record in row["in"].values())
                   for _, row in self._current())

    def revoke(self, peer, feature):
        if not self.granted(peer, feature):
            return False
        updated = copy.deepcopy(self._state)
        updated[peer]["in"][feature]["decision"] = "declined"
        if not self._save(updated):
            return False
        self._receipt(peer, feature, updated[peer]["in"][feature])
        return True


TRANSFER_FEATURES = frozenset(("files_receive", "file_staging", "clipboard_send",
                               "clipboard_receive", *PREFERENCES))
CONTROL_FEATURES = frozenset(("keyboard_layout", "shared_pointer"))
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
    if "screen_view" in features:
        for peer, row in setup._current():
            decision = row["out"].get("screen_view", {}).get("decision")
            if decision == "ask":
                lines.append(tr("Waiting for {computer} to approve screen viewing").format(computer=label(peer)))
            elif decision == "declined":
                lines.append(tr("{computer} left screen viewing off").format(computer=label(peer)))
    return "\n".join(lines)


def prompt_detail(feature):
    if feature == "screen_view":
        return tr("This computer can request your main screen. You can turn off access in Computers.")
    if feature in TRANSFER_FEATURES or feature in CONTROL_FEATURES:
        return tr("This setting applies to this computer and its paired computers.")
    return ""


class DesktopSetup:
    """Connect the shared queue to a desktop's existing settings and main-thread prompt."""

    def __init__(self, store, book, own_id, route, label, apply, satisfied, show, changed, responder):
        self._book = book
        self._responder = responder
        self._route = route
        self.label = label
        self._show = show
        self._changed = changed
        self._prompt = None
        self.queue = Setup(store, book.peers, self._send, apply, satisfied, own_id=own_id)

    def _send(self, peer, message):
        _connected, post = self._route(peer)
        return bool(post and post(message))

    def connection(self, peer):
        connected, post = self._route(peer)
        return connected, post is not None

    def change(self, feature, value, *, peer=None):
        result = self.queue.change(feature, value, peer=peer)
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

    def status(self, features):
        return status_text(self.queue, features, self.label, self.connection)

    def poll(self):
        self.queue.tick()
        self._changed()
        if self._prompt is not None:
            return
        for peer, feature in self.queue.prompts():
            prompt = self.queue.prompt_id(peer, feature)
            if prompt is None:
                continue
            self._prompt = prompt
            # A paired computer must never be able to press Turn on for the user.
            self._book.setup_consent_active = True
            visible = False
            try:
                responder = self._responder()
                if responder is not None:
                    responder.release_for_consent()
                visible = self._show(self.label(peer), feature, lambda allow: self._answer(prompt, allow))
            except RuntimeError:
                LOGGER.warning("Could not present paired setup consent")
            finally:
                if not visible:
                    self._book.setup_consent_active = False
                    self._prompt = None
            return

    def _answer(self, prompt, allow):
        if self._prompt is not prompt:
            return
        self._book.setup_consent_active = False
        self._prompt = None
        peer, feature = prompt[:2]
        if self.queue.prompt_id(peer, feature) == prompt:
            self.queue.answer(peer, feature, allow)
        self._changed()

    def receive(self, peer, key, message):
        self.queue.receive(peer, key, message)
        self.poll()

    def screen_access(self, service, peer, *, revoke=False):
        entry = paired_entry(self._book.peers(), peer)
        return bool(entry and service.setup_display(peer, pairing(entry), revoke=revoke))

    def setup_screen(self, peer):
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

    def can_set_up_screen(self, peer):
        if not paired_entry(self._book.peers(), peer) or self.queue.requested(peer, "screen_view"):
            return False
        connected, supported = self.connection(peer)
        return not connected or supported
