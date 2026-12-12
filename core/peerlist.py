"""What a desktop's window does to the peers list, and the words it uses for pairing.

Pure, and shared by both desktops so a machine pairing with either reads the same sentences. The
settings layer calls `add_peer` from `PairingService`'s `store` and `remove_peer` from the Remove
button, each under its own settings lock; neither touches a file.
"""

import copy
import time
from typing import Optional
from unicodedata import category

from core import display_identity, feature_flags, mobile_access, pairing, protocol
from core.i18n import N_, tr


PAIRING_HOST_INSTRUCTIONS = N_(
    "On the other computer, choose Pairing code and select this computer. "
    "If it does not appear, go back and choose Enter an address. Enter the code shown here."
)
PAIRING_DISCOVERY_EMPTY = N_(
    "Open Beamer on the other computer to find it here. Show a code there first."
)
PAIRING_ADDRESS_INSTRUCTIONS = N_(
    "Enter the other computer's reachable IPv4 address or hostname. "
    "On the other computer, choose Pairing code and show a code."
)

_NEARBY_PAIRING_MESSAGES = {
    "searching": N_("Press Pair nearby on the other computer."),
    "choosing": N_("Choose a computer to pair nearby."),
    "exchanging": N_("Connecting to the selected computer…"),
    "confirm": N_("Compare the digits on both computers. Choose Numbers match on each only if all digits match. Do not enter these digits in a code field."),
    "waiting": N_("Waiting for confirmation on the other computer."),
    "paired": N_("Nearby pairing complete."),
    "expired": N_("Nearby pairing expired. Choose Back to select another method."),
    "refused": N_("Nearby pairing was refused. Choose Back to select another method."),
    "not_saved": N_("The paired computer could not be saved. Choose Back to try again."),
}
_NEARBY_PAIRING_FALLBACK = N_("Nearby pairing could not continue.")


INPUT_DIRECTION_HELP = {
    3: N_("This computer allows control both ways. The other computer must also allow the direction you use."),
    1: N_("This computer can send input to the other computer if it allows it."),
    2: N_("The other computer can send input here if sending is enabled there."),
    0: N_("This computer blocks control both ways."),
}


def keep_final_words_together(text: str) -> str:
    parts = text.rsplit(" ", 2)
    if len(parts) != 3 or "\n" in parts[-1]:
        return text
    return f"{parts[0]} {parts[1]}\u00a0{parts[2]}"


def nearby_pairing_message(state: str) -> str:
    return keep_final_words_together(tr(_NEARBY_PAIRING_MESSAGES.get(state, _NEARBY_PAIRING_FALLBACK)))


class RefusalThrottle:
    """One native notice per identical refusal during a sustained crossing attempt."""

    interval = 30.0

    def __init__(self):
        self._last: dict[str, float] = {}

    def allow(self, message: str, now: Optional[float] = None) -> bool:
        if not message:
            return False
        now = time.monotonic() if now is None else now
        previous = self._last.get(message)
        self._last = {text: stamp for text, stamp in self._last.items() if now - stamp < self.interval}
        if previous is not None and now - previous < self.interval:
            return False
        self._last[message] = now
        return True

    def reset(self) -> None:
        self._last.clear()

UNNAMED = "Unnamed computer"
UNKNOWN_COMPUTER = "an unknown computer"


def desktops(peers: list) -> list:
    return [entry for entry in peers if isinstance(entry, dict) and entry.get("port") != 0]


def first_desktop(peers: list) -> Optional[dict]:
    return next(iter(desktops(peers)), None)


def crossing_peers(peers: list, ready: dict) -> list:
    """Disposable crossing view; never pass these entries to storage or a dialler.

    Port -1 marks a duplex target without inventing a phone listener. Only the
    responder's connection-bound ready geometry may supply `ready`.
    """
    from core.reverse_input import ReverseGeometry
    result = []
    for entry in peers:
        if not isinstance(entry, dict):
            continue
        if entry.get("port") != 0:
            result.append(copy.deepcopy(entry))
            continue
        geometry = ready.get(entry.get("id"))
        if (entry.get("platform") == "android" and entry.get("in_use", True) is True
                and dormant_reason(entry) is None and ReverseGeometry.from_dict(geometry) is not None):
            target = copy.deepcopy(entry)
            left, top, right, bottom = geometry["insets"]
            target.update(send=True, port=-1, displays={"0": dict(x=0, y=0,
                w=geometry["width"] - left - right, h=geometry["height"] - top - bottom)})
            result.append(target)
    return result


def crossing_saved(raw: dict, computed: dict) -> dict:
    """Keep map intent, restoring saved roles before a runtime view reaches storage."""
    saved = copy.deepcopy(computed)
    intent = ("side", "side_set_at", "side_by", "ways", "left_out", "left_out_ways",
              "drawn", "notch_return", "jump_key", "shortcut_cycle")
    projected = {entry.get("id"): entry for entry in computed.get("peers", [])}
    saved["peers"] = copy.deepcopy(raw.get("peers", []))
    missing = set()
    for entry in saved["peers"]:
        other = projected.get(entry.get("id"))
        if other is None or (entry.get("platform") == "android" and other.get("port") == 0):
            if is_phone(entry):
                missing.add(entry.get("id"))
            continue
        for key in intent:
            if key in other:
                entry[key] = copy.deepcopy(other[key])
            else:
                entry.pop(key, None)
    for ident in missing:
        tile = raw.get("layout", {}).get(ident)
        if tile is not None:
            saved.setdefault("layout", {})[ident] = copy.deepcopy(tile)
    saved.setdefault("zones", []).extend(copy.deepcopy(zone) for zone in raw.get("zones", [])
        if isinstance(zone, dict) and zone.get("peer") in missing
        and zone not in saved.get("zones", []))
    return saved


def is_phone(entry) -> bool:
    return (isinstance(entry, dict) and type(entry.get("port")) is int and entry["port"] == 0
            and entry.get("platform") in ("ios", "android"))


def normalise_mobile_pairing(settings: dict) -> bool:
    """Keep the legacy flag aligned with current phone trust, including the final removal."""
    paired = mobile_access.paired(settings)
    changed = type(settings.get("mobile_ever_paired")) is not bool or settings["mobile_ever_paired"] != paired
    settings["mobile_ever_paired"] = paired
    return changed


def normalise_phones(settings: dict) -> bool:
    """Discard receiving-only fields for zero-port senders; keep their trust and permissions."""
    if not feature_flags.PHONE_FEATURES:
        return False
    changed = normalise_mobile_pairing(settings)
    phones = set()
    all_phones = set()
    for entry in settings.get("peers", []):
        if not isinstance(entry, dict) or entry.get("port") != 0:
            continue
        reverse_intent = feature_flags.ANDROID_REVERSE_ENABLED and entry.get("platform") == "android"
        if isinstance(entry.get("id"), str):
            all_phones.add(entry["id"])
        if isinstance(entry.get("id"), str) and not reverse_intent:
            phones.add(entry["id"])
        for key, value in (("send", False), ("host", ""), ("hw", ""), ("side", ""),
                           ("side_set_at", 0), ("side_by", ""), ("jump_key", "")):
            if reverse_intent and key in ("side", "side_set_at", "side_by", "jump_key"):
                continue
            if entry.get(key, value) != value:
                changed = True
            if key in entry or key == "send":
                entry[key] = value
        for key in ("way_back", "way_back_by"):
            if key in entry:
                del entry[key]
                changed = True
    if isinstance(settings.get("zones"), list):
        zones = [zone for zone in settings["zones"] if not isinstance(zone, dict)
                 or not isinstance(zone.get("peer"), str) or zone["peer"] not in phones]
        if zones != settings["zones"]:
            settings["zones"] = zones
            changed = True
    if isinstance(settings.get("design_follow_peer"), str) and settings["design_follow_peer"] in all_phones:
        settings["design_follow_peer"] = ""
        changed = True
    return changed


def _name(entry: dict) -> str:
    label = entry.get("label")
    label = label.strip()[:64] if isinstance(label, str) else ""
    name = entry.get("name")
    return label or (name.strip() if isinstance(name, str) else "")


def _display_labels(peers, hide):
    desktop, phone = 1, 0
    for entry in peers:
        if not isinstance(entry, dict):
            continue
        name = _name(entry) or tr(UNKNOWN_COMPUTER)
        if hide:
            if entry.get("port") == 0:
                phone += 1
                neutral = tr("Phone {number}").format(number=phone)
            else:
                desktop += 1
                neutral = tr("Computer {number}").format(number=desktop)
            name, _ = display_identity.present(name, "", hide=hide, neutral=neutral)
        yield entry, name


def labels(peers: list, *, hide=False) -> dict:
    """token -> machine name. Unknown names never fall back to an address or peer id."""
    return {entry["token"]: name for entry, name in _display_labels(peers, hide) if "token" in entry}


def sharing_a_name(machines: list) -> list:
    """For each machine heard, in order, whether another in the list has its name (as `labels()`
    compares them): one machine heard on two interfaces is two rows, told apart by address."""
    counts = {}
    for machine in machines:
        key = _name(machine).casefold()
        counts[key] = counts.get(key, 0) + 1
    return [counts[_name(machine).casefold()] > 1 for machine in machines]


def label_for(peers: list, *, token: Optional[str] = None, peer_id: Optional[str] = None,
              host: Optional[str] = None, hide=False) -> str:
    """`labels()` for one machine, found by its token, its id (`b64`) or its address, in that order
    of preference; "" when none matches. What a status or notice calls a machine."""
    displayed = list(_display_labels(peers, hide))
    shown = {entry["token"]: name for entry, name in displayed if "token" in entry}
    for key, value in (("token", token), ("id", peer_id), ("host", host)):
        if value:
            for entry, name in displayed:
                if entry.get(key) != value:
                    continue
                if entry.get("port") == 0:
                    return ""
                return shown.get(entry.get("token"), name)
    return ""


def dormant_reason(entry: dict) -> Optional[str]:
    """Why a saved peer needs pairing again, or None when the link has not proved that it is stale."""
    if entry.get("dormant") is not True:
        return None
    reason = entry.get("dormant_reason")
    return {
        "wrong_id": tr("The saved pairing now identifies a different computer."),
        "forgotten": tr("The other computer no longer has this pairing."),
    }.get(reason, tr("This pairing needs to be set up again."))


def paired_ids(peers: list, exclude: Optional[str] = None) -> list:
    """The valid, live desktop ids listed in a `paired` message, less its receiver."""
    ids = []
    for entry in peers:
        if (not isinstance(entry, dict) or entry.get("port") == 0
                or entry.get("in_use", True) is False or dormant_reason(entry) is not None):
            continue
        ident = entry.get("id")
        if ident != exclude and protocol.read_id(ident) is not None:
            ids.append(ident)
            if len(ids) == protocol.MAX_PEERS:
                break
    return ids


def add_peer(settings: dict, entry: dict, replaced: Optional[dict] = None) -> None:
    """Puts a newly paired `entry` in `settings` (WIRE.md section 6, item 5). `replaced`, an entry
    as `peers()` gave it, is dropped by its token and the new one takes its place: the first desktop
    is the one the flat settings read, so its replacement must not slip behind. Zones that name
    an id no entry has any more go with it; a machine paired again under its own id keeps its zones.
    The entry migrated from 1.4.x (`id` empty) gives its side and zones to a pairing with the machine
    at its saved host on its platform (section 6, item 4): that is the machine the user meant to pair
    again, and a match by name alone takes nothing, a name being anyone's to claim."""
    peers = settings["peers"]
    at = next((index for index, held in enumerate(peers) if replaced is not None and held.get("token") == replaced.get("token")), None)
    if at is None:
        peers.append(entry)
    else:
        old = peers[at]
        peers[at] = entry
        if old.get("id") and old.get("id") == entry.get("id"):
            for field in ("label", "left_out", "left_out_ways", "side", "side_set_at", "side_by", "drawn"):
                if field in old:
                    entry[field] = copy.deepcopy(old[field])
            # A re-pair may authenticate over another interface without changing the chosen one.
            # A newly typed pairing address is an explicit replacement of that choice.
            if old.get("host") and old.get("host_pinned") is not False and entry.get("host_pinned") is not True:
                entry.update(host=old["host"], port=old["port"], host_pinned=True)
    if (replaced is not None and replaced.get("from_1_4") is True and replaced.get("id") == "" and entry.get("id")
            and replaced.get("host") and replaced.get("host") == entry.get("host")
            and replaced.get("platform") == entry.get("platform")):
        entry.update({field: replaced.get(field, default) for field, default in
                      (("side", ""), ("side_set_at", 0), ("side_by", ""))})
        if replaced.get("host_pinned") is not False:
            entry["host_pinned"] = True
        for zone in settings["zones"]:
            if zone.get("peer") == "":
                zone["peer"] = entry["id"]
    _drop_orphan_zones(settings)
    # Imported here: ways names machines by this module's labels.
    from core import ways
    ways.ensure_zones(settings)
    normalise_mobile_pairing(settings)


def remove_peer(settings: dict, token: str) -> Optional[dict]:
    """Takes the entry holding `token` out of `settings` with its zones, and returns it; None when
    there is none."""
    peers = settings["peers"]
    at = next((index for index, held in enumerate(peers) if held.get("token") == token), None)
    if at is None:
        return None
    removed = peers.pop(at)
    from core import crossing_designs
    for section in (settings, settings.get("crossing")):
        if isinstance(section, dict) and "crossing_designs" in section:
            section["crossing_designs"] = crossing_designs.prune_peer(
                section["crossing_designs"], removed.get("id"))
    normalise_mobile_pairing(settings)
    _drop_orphan_zones(settings)
    layout = settings.get("layout")
    if isinstance(layout, dict):
        from core import ways
        ways.prune_layout(settings)
    return removed


def _drop_orphan_zones(settings: dict) -> None:
    ids = {held.get("id") for held in settings["peers"]}
    settings["zones"] = [zone for zone in settings["zones"] if zone.get("peer") in ids]


def day(paired_at) -> str:
    """The day an entry was paired, DD-MM-YYYY in this machine's local time; "" when unknown."""
    if not isinstance(paired_at, int) or isinstance(paired_at, bool) or paired_at <= 0:
        return ""
    return time.strftime("%d-%m-%Y", time.localtime(paired_at))


def pairing_error_text(error: Exception, name: str, *, hide=False) -> str:
    """A requester's failure, said to its user; `name` is how the machine is shown (its label, or
    "That machine" when it is not known yet, which starts a sentence)."""
    name, _ = display_identity.present(name, "", hide=hide, neutral=tr("That computer"))
    present = keep_final_words_together
    if isinstance(error, pairing.AlreadyPaired):
        entry = error.entry
        if entry is None:
            return present(tr("That is this computer, not another one."))
        label, _ = display_identity.present(_name(entry) or name, "", hide=hide, neutral=name)
        when = day(entry.get("paired_at"))
        if when:
            return present(tr("{name} is already paired with this computer, since {when}. Remove it from the list first to pair again.").format(name=label, when=when))
        return present(tr("{name} is already paired with this computer. Remove it from the list first to pair again.").format(name=label))
    reason = str(error)
    if reason == pairing.ERROR_NOT_PAIRING:
        return present(tr("{name} is not showing a code. Show one in Beamer on it, then try again.").format(name=name))
    if reason == pairing.ERROR_REFUSED:
        return present(tr("That code was not accepted, and {name} has cancelled it. Show a new one there to try again.").format(name=name))
    if reason == pairing.ERROR_VERSION:
        return present(tr("{name} runs an older Beamer. Update it, then pair again.").format(name=name))
    if reason == "no_answer":
        return present(tr("{name} could not be reached for pairing. Check the address, show a fresh code there, and check the network route and both firewalls. A hotspot may block traffic between its clients.").format(name=name))
    if reason == pairing.ERROR_FULL:
        return present(tr("Either this computer or {name} already has {n} computers paired, the most Beamer keeps. Remove one, then try again.").format(name=name, n=pairing.MAX_PEERS))
    if reason == pairing.ERROR_KNOWN:
        return present(tr("{name} already has this computer paired. Remove this computer from its list there, then pair again.").format(name=name))
    if reason == "not_saved":
        return present(tr("Pairing finished, but Beamer could not save it on this computer. Choose Back to try again."))
    if reason == "busy":
        return present(tr("Another pairing is still finishing. Try again in a moment."))
    return present(tr("Pairing failed.") if hide else tr("Pairing failed: {reason}.").format(reason=reason))


def network_pairing_help(pairing_port: int, link_port: int) -> str:
    return "\n\n".join(filter(None, (
        tr("Type an IPv4 address or hostname reachable from this computer, then the code shown in Beamer on the other computer. Choose its address on the network you are using; other addresses are listed beside its code."),
        tr("Direct Ethernet: connect the computers with an Ethernet cable and adapters if needed. Let the operating systems assign link-local addresses, or set two different unused IPv4 addresses on the same subnet. A direct cable needs no gateway or internet connection."),
        tr("Phone hotspot: join both computers to the same phone's Wi-Fi hotspot. If discovery fails, type the other computer's hotspot address. Client isolation on some hotspots blocks pairing; try Ethernet or another network.").replace("its clients", "its\u00a0clients") if feature_flags.PHONE_FEATURES else None,
        tr("Routed network or VPN: automatic discovery may not cross routers, so type the reachable address. Both computers still need a network route and permitted firewall traffic. A static IP address does not cross NAT or open a firewall."),
        tr("On this computer, allow Beamer's TCP pairing port {pairing_port} and TCP connection port {link_port}. Automatic discovery uses UDP {pairing_port}. Check the other computer's ports too; manual entry uses its default pairing port. Allow Beamer through the firewalls without disabling them or exposing ports to the internet.").format(pairing_port=pairing_port, link_port=link_port),
    )))


def refusal_text(why: str, name: str, other: Optional[str]) -> Optional[str]:
    """The alert for an `owned` or `busy` refusal, naming the machine in the way when known."""
    if why == "split_unsupported":
        return tr("Update Beamer on {name} to send keyboard and mouse separately.").format(name=name)
    if why == "owned":
        return (tr("Can't cross to {name}: it is being driven from {other}.").format(name=name, other=other) if other else
                tr("Can't cross to {name}: another computer is driving it.").format(name=name))
    if why == "busy":
        return (tr("Can't cross to {name}: it is driving {other}.").format(name=name, other=other) if other else
                tr("Can't cross to {name}: it is driving another computer.").format(name=name))
    return None


def host_pairing_addresses(address, others, port, *, hide):
    hidden, primary = display_identity.present("", address, hide=hide, neutral=tr("Addresses hidden"))
    if hidden:
        return hidden
    lines = []
    if primary:
        lines.append(tr("This computer's address: {address} · port {port}").format(address=primary, port=port))
    if others:
        lines.append(tr("Other addresses: {addresses} · port {port}").format(addresses=", ".join(others), port=port))
    return "\n".join(lines)


def host_outcome_text(outcome: Optional[str], entry: Optional[dict], *, hide=False) -> str:
    """How the code on screen ended, said to the person at this machine (`PairingService.outcome`,
    with `entry` the machine that paired or, for `known`, the entry it was found to be); "" while
    a code is live or after a deliberate cancel."""
    neutral = tr("A computer")
    name, _ = display_identity.present(_name(entry or {}) or neutral, "", hide=hide, neutral=neutral)
    if outcome == "paired":
        if hide:
            return tr("Paired with another computer.")
        return tr("Paired with {name}.").format(name=name)
    if outcome == "refused":
        return tr("A wrong code was tried, so this code was cancelled. Show a new one to try again.")
    if outcome == "version":
        return tr("A computer with an older Beamer tried to pair. Update it, then show a new code.")
    if outcome == "expired":
        return tr("The code expired. Show a new one.")
    if outcome == "known":
        if entry is None:
            return tr("That computer gave this computer's own identity, so nothing was paired. Show a new code to try again.")
        if day(entry.get("paired_at")):
            return tr("{name} is already paired here, since {when}. Remove it from the list first to pair again.").format(name=name, when=day(entry.get("paired_at")))
        return tr("{name} is already paired here. Remove it from the list first to pair again.").format(name=name)
    if outcome == "known_there":
        return tr("That computer may already be paired here, or the code was wrong. Show a new code to try again.")
    if outcome == "full":
        return tr("This computer already has {n} computers paired, the most Beamer keeps. Remove one, then show a new code.").format(n=pairing.MAX_PEERS)
    if outcome == "not_saved":
        return tr("Beamer could not save the pairing on this computer, so it did not complete. Show a new code to try again.")
    return ""


def wrap_peer_name(text: str, max_width: float, measure) -> str:
    """Insert measured line breaks without discarding any part of a computer name."""
    if not text or max_width <= 0 or measure(text) <= max_width:
        return text
    lines = []
    remaining = text
    while remaining and measure(remaining) > max_width:
        split = 1
        # A space that ends a line is not drawn, so it never pushes a word that fits onto the next line.
        while split < len(remaining) and measure(remaining[:split + 1].rstrip()) <= max_width:
            split += 1
        boundaries = [index for index in range(1, split + 1)
                      if remaining[index - 1].isspace()
                      or index < len(remaining) and remaining[index] in "([{"
                      or (remaining[index - 1] in ")]}"
                          and (index == len(remaining) or not category(remaining[index]).startswith("P")))]
        if boundaries:
            split = boundaries[-1]
        lines.append(remaining[:split])
        remaining = remaining[split:]
    if remaining:
        lines.append(remaining)
    return "\n".join(lines)


def elide_peer_name(text: str, max_width: float, measure) -> str:
    """Keep sidebar peer labels on one line while preserving the readable prefix."""
    if not text or max_width <= 0 or measure(text) <= max_width:
        return text
    marker = "…"
    if measure(marker) > max_width:
        return ""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if measure(text[:middle] + marker) <= max_width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + marker


def tray_permission_caption(direction: str, state: int) -> str:
    title = (tr("Allow this computer to drive paired computers") if direction == "send"
             else tr("Allow paired computers to drive this computer"))
    status = tr("Some computers allowed") if state < 0 else (
        tr("All computers allowed") if state else tr("No computers allowed"))
    return tr("{title} · {status}").format(title=title, status=status)


def rename_help(shared: bool) -> str:
    instructions = tr("Press Enter to save or Esc to cancel.")
    return instructions if shared else instructions + "\n" + tr("Only on this computer when name sharing is off.")
