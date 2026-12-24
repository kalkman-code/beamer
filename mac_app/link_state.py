"""What the status module says about the link: a tone, a state word, the LED tag and one sentence.

Pure, so every status the controller can report is tested against a word. The controller's
booleans decide the broad state; its status string only picks the flavour of a fault, and a string
nobody has seen before still lands on a word with the controller's own sentence as the detail.
"""

from __future__ import annotations

from dataclasses import dataclass
import socket

from core.i18n import matches_translation, tr
from core import display_identity, input_sources, peerlist, protocol

SIGNAL = "signal"
AMBER = "amber"
FAULT = "fault"
INK = "ink"

@dataclass(frozen=True)
class LinkState:
    key: str
    tone: str
    word: str
    tag: str
    detail: str
    led: str
    blink: bool = False


def peer_name(cfg) -> str:
    return cfg.pc_name or cfg.host or tr("the other computer")


def shown(controller, text, names=()):
    """Redact addresses and the known connection identities in status text."""
    cfg = getattr(controller, "cfg", None)
    if not getattr(cfg, "hide_addresses", False) or not text:
        return text
    book = getattr(controller, "book", None)
    read = getattr(book, "read", None) or getattr(book, "peers", lambda: ())
    peers = read()
    known = [getattr(cfg, field, "") for field in ("name", "pc_name", "host")]
    hostname = socket.gethostname()
    known.extend((hostname, hostname.partition(".")[0]))
    if isinstance(peers, (list, tuple)):
        known.extend(entry.get(field) for entry in peers for field in ("name", "label", "host"))
    return display_identity.redact(text, True, (*known, *names))


def incoming_summary(controller):
    responder = controller.responder
    peers = controller.book.read()
    hide = getattr(controller.cfg, "hide_addresses", False)
    return input_sources.summary(responder.keyboard_owner, responder.pointer_owner,
        lambda peer: peerlist.label_for(peers, peer_id=protocol.id_text(peer), hide=hide) or tr("another computer"))


def input_owner(controller):
    if controller.redirecting:
        peer = controller.on_label or tr("another computer")
        if controller.cfg.input_mode == "keyboard":
            return tr("Keyboard on {name}").format(name=peer)
        if controller.cfg.input_mode == "mouse":
            return tr("Mouse on {name}").format(name=peer)
        return tr("Driving {name}").format(name=peer)
    if controller.driver is not None:
        if getattr(controller.cfg, "independent_sources", False):
            return incoming_summary(controller)
        return tr("Driven by {name}").format(name=controller.driver_label or tr("another computer"))
    return tr("Input on this Mac")


def _inbound_ids(controller):
    responder = getattr(controller, "responder", None)
    if responder is None:
        return set()
    links_attr = getattr(responder, "links", None)
    raw = links_attr() if callable(links_attr) else links_attr
    if not raw:
        return set()
    ids = set()
    for ident in raw:
        if isinstance(ident, bytes):
            ids.add(protocol.id_text(ident))
        elif isinstance(ident, str) and ident:
            ids.add(ident)
    return ids


def _peer_connected(controller, peer=None) -> bool:
    if peer is not None:
        if isinstance(peer, bytes):
            peer = protocol.id_text(peer)
        check = getattr(controller, "peer_connected", None)
        if callable(check):
            return bool(check(peer))
        link_of = getattr(controller, "_link_of", None)
        link = link_of(peer) if callable(link_of) else None
        if link is not None and link.live():
            return True
        return peer in _inbound_ids(controller)
    if getattr(controller, "connected", False):
        return True
    status_peer_fn = getattr(controller, "_status_peer_id", None)
    target = status_peer_fn() if callable(status_peer_fn) else getattr(controller, "peer_id", None)
    if isinstance(target, bytes):
        target = protocol.id_text(target)
    if target:
        return target in _inbound_ids(controller)
    return False


def listening(state, fault) -> LinkState:
    if not fault or state.key in ("receiving", "windows", "waking", "unlocking"):
        return state
    return LinkState("port", FAULT, tr("Not listening"), tr("No receiver"), fault, FAULT)


def describe(controller, *, peer=None) -> LinkState:
    """The controller may name each machine (`peer_label` the first, `on_label` the one input is
    on, `driver_label` the one driving this Mac), which tells two of one name apart; without, the
    first machine's saved name stands in."""
    cfg = controller.cfg
    target_peer = protocol.id_text(peer) if isinstance(peer, bytes) else peer
    target_link = None
    peer_text = None
    if target_peer is not None:
        link_of = getattr(controller, "_link_of", None)
        if callable(link_of):
            target_link = link_of(target_peer)
        label_fn = getattr(controller, "_label", None)
        if callable(label_fn):
            peer_text = label_fn(lambda entry: entry.get("id") == target_peer)
    peer = peer_text or getattr(controller, "peer_label", None) or peer_name(cfg)
    on = getattr(controller, "on_label", None) or peer
    driver = getattr(controller, "driver_label", None) or peer
    if target_link is not None:
        status = getattr(target_link, "status", "") or ""
        tunnel = bool(getattr(target_link, "via_tunnel", False) and target_link.live())
        kind = getattr(target_link, "kind", "none")
        locked = bool(getattr(target_link, "peer_locked", False))
    else:
        status = controller.connection_status or ""
        tunnel = bool(getattr(controller, "via_tunnel", False))
        kind = getattr(controller, "status_kind", "none")
        locked = bool(getattr(controller, "windows_locked", False))
    if getattr(controller, "receiving", False):
        if getattr(cfg, "independent_sources", False):
            detail = incoming_summary(controller)
            return LinkState("receiving", SIGNAL, tr("Separate sources"), tr("Live"), detail, SIGNAL)
        mode = getattr(getattr(controller, "responder", None), "input_mode", "both")
        if mode in ("keyboard", "mouse"):
            detail = (tr("{name}'s keyboard is on this Mac. Its mouse stays local. Use Bring input back to end sharing.")
                      if mode == "keyboard" else
                      tr("{name}'s mouse is on this Mac. Its keyboard stays local. Use Bring input back to end sharing."))
            return LinkState("receiving", SIGNAL, tr("From {name}").format(name=driver), tr("Live"),
                             detail.format(name=driver), SIGNAL)
        return LinkState(
            "receiving", SIGNAL, tr("From {name}").format(name=driver), tr("Live"),
            tr("{name}'s keyboard and pointer are on this Mac. Push its pointer back through the edge it arrived by to send them home.").format(name=driver),
            SIGNAL,
        )
    if getattr(controller, "waking", False):
        return LinkState("waking", AMBER, tr("Waking"), tr("Waking"), tr("Waking {name}. It connects on its own once it is up.").format(name=peer), AMBER, True)
    if _peer_connected(controller, peer=target_peer):
        linked = tr("Tunnel") if tunnel else tr("Linked")
        if locked:
            return LinkState(
                "unlocking", AMBER, tr("Unlocking"), tr("Unlocking"),
                tr("{name} is at its lock screen and is unlocking itself; input follows once the desktop is back.").format(name=peer),
                AMBER, True,
            )
        if controller.redirecting:
            mode = getattr(cfg, "input_mode", "both")
            if mode in ("keyboard", "mouse"):
                detail = (tr("Keyboard is on {name}. The mouse stays here. Use Bring input back to end sharing.")
                          if mode == "keyboard" else
                          tr("Mouse is on {name}. The keyboard stays here. Use Bring input back to end sharing."))
                return LinkState("windows", SIGNAL, tr("On {name}").format(name=on), tr("Live"),
                                 detail.format(name=on), SIGNAL)
            return LinkState(
                "windows", SIGNAL, tr("On {name}").format(name=on), tr("Live"),
                tr("Keyboard and pointer are on {name}. Do the same again to bring them home.").format(name=on), SIGNAL,
            )
        armed = controller.crossing.armed
        if armed and controller.crossing_paused:
            return LinkState(
                "paused", INK, tr("Paused"), tr("Held"),
                tr("Connected to {name}. Crossing is held, so you can lean on an edge.").format(name=peer), "ink_3",
            )
        if armed and controller.full_screen_app is not None:
            return LinkState(
                "full_screen", INK, tr("Held"), tr("Held"),
                tr("Held: an app is full screen."), SIGNAL,
            )
        detail = tr("Connected to {name} through the macOS 27 tunnel.").format(name=peer) if tunnel else tr("Connected to {name}.").format(name=peer)
        return LinkState("mac", INK, tr("On Mac"), linked, detail, SIGNAL)
    if not (cfg.host and cfg.auth_token):
        return LinkState("unpaired", AMBER, tr("Not paired"), tr("Setup"), tr("Pair a computer on Computers. Beamer connects automatically."), AMBER)
    # Translators: a machine's address and port, as in "192.0.2.20 port 24820".
    address = tr("{host} port {port}").format(host=cfg.host, port=cfg.port)
    if kind == "forgotten":
        return LinkState("forgotten", FAULT, tr("Pairing removed"), tr("Refused"), tr("{name} no longer has this pairing: remove {name} here and pair the two again.").format(name=peer), FAULT)
    if kind == "different" and status:
        return LinkState("token", FAULT, tr("Pairing mismatch"), tr("Refused"), status, FAULT)
    if kind in ("unauthenticated", "wrong_id", "different", "unreadable"):
        return LinkState("token", FAULT, tr("Pairing mismatch"), tr("Refused"), tr("{name} refused this pairing. Remove it, then pair again.").format(name=peer), FAULT)
    if kind in ("older", "newer", "not_beamer"):
        return LinkState("version", FAULT, tr("Version mismatch"), tr("Refused"), tr("{name} runs a different Beamer from this Mac. Update both to the same version." ).format(name=peer), FAULT)
    if matches_translation(status, "{name} did not wake"):
        return LinkState("not_woken", FAULT, tr("Did not wake"), tr("No reply"), tr("{name} did not answer within a minute of the wake-up packet.").format(name=peer), FAULT)
    if kind == "blocked":
        return LinkState("blocked", FAULT, tr("Blocked"), tr("Tunnel"), tr("macOS 27 blocked direct LAN access. Open Beamer Tunnel from Applications."), FAULT)
    if kind in ("unreachable", "timeout"):
        return LinkState("unreachable", FAULT, tr("Unreachable"), tr("No reply"), tr("{address} is not answering. {name} may be asleep or off this network.").format(address=address, name=peer), FAULT)
    if kind == "refused":
        return LinkState("not_listening", FAULT, tr("Not listening"), tr("No receiver"), tr("{name} answers, but Beamer is not listening on port {port}. Open Beamer on {name}.").format(name=peer, port=cfg.port), FAULT)
    if kind in ("stopped", "closed"):
        return LinkState("stopped", FAULT, tr("No reply"), tr("Dropped"), tr("{name} stopped responding. Beamer keeps trying to reconnect.").format(name=peer), FAULT)
    if kind == "off" or matches_translation(status, "Connecting to {host}:{port}", "Waiting to connect", "Settings saved; reconnecting"):
        return LinkState("waiting", AMBER, tr("Waiting"), tr("Looking"), tr("Looking for {name}. It connects on its own once Beamer is open there.").format(name=peer), AMBER, True)
    detail = tr("{status}. Beamer keeps trying to reconnect.").format(status=status.rstrip(".")) if status else tr("Beamer keeps trying to reconnect.")
    return LinkState("dropped", FAULT, tr("Disconnected"), tr("Dropped"), detail, FAULT)
