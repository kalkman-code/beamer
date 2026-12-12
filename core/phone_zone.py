"""Pure policy for the local Phone zone drop target."""

import base64
import math
import os
import stat
import time
from pathlib import Path

from .file_transfer import is_link, resolved_parent
from .i18n import N_, tr


DEFAULT_CONFIG = {
    "enabled": False,
    "screen_id": "primary",
    "position": "right",
    "size": "standard",
}
POSITIONS = {
    "left", "right", "top", "bottom",
    "top_left", "top_right", "bottom_left", "bottom_right",
}
SIZES = {"small": (144, 56), "standard": (192, 72), "large": (320, 128), "xlarge": (480, 192)}
SIZE_NAMES = {
    "small": N_("Small"),
    "standard": N_("Standard"),
    "large": N_("Large"),
    "xlarge": N_("Extra large"),
}
STRIP_NAMES = {
    "small": N_("small strip"),
    "standard": N_("standard strip"),
    "large": N_("large strip"),
    "xlarge": N_("extra large strip"),
}
POSITION_NAMES = {
    "left": N_("Left centre"),
    "right": N_("Right centre"),
    "top": N_("Top centre"),
    "bottom": N_("Bottom centre"),
    "top_left": N_("Top left"),
    "top_right": N_("Top right"),
    "bottom_left": N_("Bottom left"),
    "bottom_right": N_("Bottom right"),
}
POSITION_STATUS_NAMES = {
    "left": N_("left centre"),
    "right": N_("right centre"),
    "top": N_("top centre"),
    "bottom": N_("bottom centre"),
    "top_left": N_("top left"),
    "top_right": N_("top right"),
    "bottom_left": N_("bottom left"),
    "bottom_right": N_("bottom right"),
}
SUMMARY = N_("Drag files onto a strip at the edge of your screen to send them to your phone.")
PREVIEW_LABEL = N_("Where the strip sits on your screen")
DEFAULT_PREVIEW_RECT = (0, 0, 1440, 900)
INSET = 24
CHOOSER_SECONDS = 30
INVALID_PATHS = N_("Send files, or zip folders first.")
FULL_CAPACITY = N_("Four transfers are already active. Finish or cancel one, then try again.")


def normalise(config):
    """Return the local Phone zone settings with invalid values replaced by defaults."""
    config = config if isinstance(config, dict) else {}
    screen_id = config.get("screen_id")
    if not isinstance(screen_id, str) or not screen_id:
        screen_id = "primary"
    position = config.get("position")
    if not isinstance(position, str) or position not in POSITIONS:
        position = "right"
    size = config.get("size")
    if not isinstance(size, str) or size not in SIZES:
        size = "standard"
    return {
        "enabled": config.get("enabled") is True,
        "screen_id": screen_id,
        "position": position,
        "size": size,
    }


def _primary(displays):
    primaries = [display for display in displays if display.get("primary") is True]
    if len(primaries) == 1:
        return primaries[0], False
    if displays:
        return displays[0], True
    raise ValueError("at least one display is required")


def selection(config, displays):
    """Resolve a saved display identity, falling back to the primary if it is missing or ambiguous."""
    displays = list(displays or ())
    saved = normalise(config)["screen_id"]
    if saved == "primary":
        return _primary(displays)
    matches = [display for display in displays
               if display.get("id") == saved or display.get("hardware_id") == saved]
    if len(matches) == 1:
        return matches[0], False
    primary, _ = _primary(displays)
    return primary, True


def geometry(config, displays):
    """Return a clamped logical rectangle (x, y, width, height) for the target."""
    config = normalise(config)
    display, _fallback = selection(config, displays)
    try:
        left, top, available_width, available_height = display["rect"]
        left, top = float(left), float(top)
        available_width, available_height = float(available_width), float(available_height)
    except (KeyError, TypeError, ValueError):
        raise ValueError("display rect must be (x, y, width, height)") from None
    if (not math.isfinite(left) or not math.isfinite(top) or not math.isfinite(available_width)
            or not math.isfinite(available_height) or available_width <= 0 or available_height <= 0):
        raise ValueError("display rect must have positive width and height")

    width, height = SIZES[config["size"]]
    width = min(width, available_width)
    height = min(height, available_height)
    position = config["position"]
    if position in ("left", "top_left", "bottom_left"):
        x = left + INSET
    elif position in ("right", "top_right", "bottom_right"):
        x = left + available_width - INSET - width
    else:
        x = left + (available_width - width) / 2

    if position in ("top", "top_left", "top_right"):
        y = top + INSET
    elif position in ("bottom", "bottom_left", "bottom_right"):
        y = top + available_height - INSET - height
    else:
        y = top + (available_height - height) / 2

    max_x = left + max(0, available_width - width)
    max_y = top + max(0, available_height - height)
    x = min(max(x, left), max_x)
    y = min(max(y, top), max_y)
    if x.is_integer():
        x = int(x)
    if y.is_integer():
        y = int(y)
    return x, y, width, height


def status_text(config, displays=()):
    """Plain status for the Phone zone footer."""
    cfg = normalise(config)
    displays = list(displays or ())
    selected, fallback = selection(cfg, displays) if displays else (None, True)
    state = tr(N_("On")) if cfg["enabled"] else tr(N_("Off"))
    strip = tr(STRIP_NAMES[cfg["size"]])
    position = tr(POSITION_STATUS_NAMES[cfg["position"]])
    if (selected is not None and not fallback and cfg["screen_id"] != "primary"
            and not selected.get("primary") and selected.get("name")):
        return tr(N_("{state} · {strip}, {position} of {screen}")).format(
            state=state, strip=strip, position=position, screen=selected["name"])
    return tr(N_("{state} · {strip}, {position} of the primary screen")).format(
        state=state, strip=strip, position=position)


def _preview_display(config, displays):
    try:
        display, _fallback = selection(config, displays)
    except ValueError:
        display = {"id": "primary", "name": "Primary screen", "rect": DEFAULT_PREVIEW_RECT, "primary": True}
    try:
        left, top, available_width, available_height = display["rect"]
        left, top = float(left), float(top)
        available_width, available_height = float(available_width), float(available_height)
        if (not math.isfinite(left) or not math.isfinite(top)
                or not math.isfinite(available_width) or not math.isfinite(available_height)
                or available_width <= 0 or available_height <= 0):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        display = {**display, "rect": DEFAULT_PREVIEW_RECT}
        available_width, available_height = DEFAULT_PREVIEW_RECT[2:]
    return display, available_width, available_height


def preview_aspect_ratio(config, displays):
    """Return the selected preview screen's width divided by its height."""
    _display, width, height = _preview_display(config, displays)
    return width / height


def preview_geometry(config, displays, bounds, *, inset=8):
    """Return (screen_rect, zone_rect) in top-down preview coordinates matching the chosen display's aspect ratio."""
    cfg = normalise(config)
    display, available_width, available_height = _preview_display(cfg, displays)

    bx, by, bw, bh = (float(value) for value in bounds)
    bw = max(1.0, bw)
    bh = max(1.0, bh)
    pad_x = min(float(inset), max(0.0, (bw - 1.0) / 2.0))
    pad_y = min(float(inset), max(0.0, (bh - 1.0) / 2.0))
    area_x = bx + pad_x
    area_y = by + pad_y
    area_w = max(1.0, bw - 2.0 * pad_x)
    area_h = max(1.0, bh - 2.0 * pad_y)

    scale = min(area_w / available_width, area_h / available_height)
    screen_w = max(1.0, available_width * scale)
    screen_h = max(1.0, available_height * scale)
    screen_x = area_x + (area_w - screen_w) / 2.0
    screen_y = area_y + (area_h - screen_h) / 2.0

    _x, _y, width, height = geometry(cfg, [display])
    max_zone_w = min(screen_w, max(1.0, bw - 24.0)) if bw > 24.0 else screen_w
    zone_w = min(max_zone_w, max(min(14.0, max_zone_w), width * scale))
    zone_h = min(screen_h, max(min(8.0, screen_h), height * scale))

    inset_x = min(max(2.0, INSET * scale), max(0.0, (screen_w - zone_w) / 2.0))
    inset_y = min(max(2.0, INSET * scale), max(0.0, (screen_h - zone_h) / 2.0))
    position = cfg["position"]
    if position in ("left", "top_left", "bottom_left"):
        zone_x = screen_x + inset_x
    elif position in ("right", "top_right", "bottom_right"):
        zone_x = screen_x + screen_w - inset_x - zone_w
    else:
        zone_x = screen_x + (screen_w - zone_w) / 2.0

    if position in ("top", "top_left", "top_right"):
        zone_y = screen_y + inset_y
    elif position in ("bottom", "bottom_left", "bottom_right"):
        zone_y = screen_y + screen_h - inset_y - zone_h
    else:
        zone_y = screen_y + (screen_h - zone_h) / 2.0

    zone_x = min(max(zone_x, screen_x), screen_x + max(0.0, screen_w - zone_w))
    zone_y = min(max(zone_y, screen_y), screen_y + max(0.0, screen_h - zone_h))
    return (screen_x, screen_y, screen_w, screen_h), (zone_x, zone_y, zone_w, zone_h)


def eligible_phones(peers):
    """Return paired phone peers, including offline and older-capability rows."""
    result = []
    for peer in peers or ():
        if not isinstance(peer, dict):
            continue
        platform = peer.get("platform")
        port = peer.get("port")
        if (platform not in ("ios", "android") or type(port) is not int or port != 0
                or not _valid_peer_id(peer.get("id")) or peer.get("in_use", True) is False
                or peer.get("paired", True) is False or peer.get("is_paired", True) is False
                or peer.get("authenticated", True) is False):
            continue
        connected = peer.get("connected") is True
        caps = peer.get("caps", ())
        caps = list(caps) if isinstance(caps, (list, tuple, set, frozenset)) else []
        supports_files = "files_v1" in caps
        eligible = connected and supports_files
        row = dict(
            id=peer["id"],
            name=peer.get("name") or N_("Phone"),
            platform=platform,
            port=port,
            connected=connected,
            caps=caps,
            state=N_("Connected") if eligible else N_("Unavailable") if connected else N_("Offline"),
            eligible=eligible,
        )
        result.append(row)
    return result


def _valid_peer_id(value):
    if isinstance(value, bytes):
        return len(value) == 16 and value != bytes(16)
    if not isinstance(value, str) or not value.isascii():
        return False
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError):
        return False
    return (len(decoded) == 16 and decoded != bytes(16)
            and base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") == value)


def _validated_paths(paths):
    """Snapshot a whole selection of ordinary files, rejecting links and directories."""
    try:
        paths = tuple(resolved_parent(path) for path in paths)
    except (TypeError, ValueError, OSError):
        return None
    if not paths:
        return None
    for path in paths:
        try:
            info = path.lstat()
        except (OSError, ValueError):
            return None
        if not stat.S_ISREG(info.st_mode) or is_link(info):
            return None
    return paths


class Controller:
    """Candidate and recipient policy; transfer preparation remains with the caller."""

    def __init__(self, offer, peers, allowed=lambda: True, capacity=lambda: True, clock=time.monotonic):
        self._offer = offer
        self._peers_source = peers
        self._allowed = allowed
        self._capacity = capacity
        self._clock = clock
        self.state = "idle"
        self.paths = ()
        self._chooser_deadline = None
        self._chooser_peer_ids = ()

    def _peers(self):
        source = self._peers_source() if callable(self._peers_source) else self._peers_source
        return eligible_phones(source)

    @staticmethod
    def _decision(state, text="", **extra):
        result = {"state": state, "text": text}
        result.update(extra)
        return result

    def _set_idle(self):
        self.state = "idle"
        self.paths = ()
        self._chooser_deadline = None
        self._chooser_peer_ids = ()
        return self._decision("idle")

    def _refuse(self, text, peers=None):
        self.state = "refused"
        self.paths = ()
        self._chooser_deadline = None
        self._chooser_peer_ids = ()
        extra = {"peers": peers} if peers is not None else {}
        return self._decision("refused", text, **extra)

    def _availability_reason(self):
        try:
            reason = self._allowed(explain=True)
        except TypeError:
            try:
                reason = None if self._allowed() else False
            except Exception:
                reason = False
        except Exception:
            reason = False
        if reason is not None and reason is not True:
            if isinstance(reason, str) and reason:
                return reason
            return N_("Files cannot be sent while input is in use. Drop the files again.")
        try:
            capacity = self._capacity()
        except Exception:
            capacity = False
        if not capacity:
            return FULL_CAPACITY
        return ""

    @staticmethod
    def _recipient_reason(peers):
        if not peers:
            return N_("Pair a phone in Mobile")
        if not any(peer["connected"] for peer in peers):
            return N_("Open Beamer Pocket on a paired phone, then drop again")
        if not any(peer["eligible"] for peer in peers):
            return N_("No connected phone can receive files. Check Files in Beamer Pocket's settings.")
        return ""

    @staticmethod
    def _drop_reason(peers):
        if len(peers) == 1:
            peer = peers[0]
            if not peer["connected"]:
                return tr(N_("Open Beamer Pocket on {name}, then drop the files again.")).format(name=peer["name"])
            if "files_v1" not in peer["caps"]:
                return N_("This version of Beamer Pocket cannot receive files. Check Files in the phone's settings.")
        return Controller._recipient_reason(peers)

    def enter(self, paths):
        if self.state == "choose":
            return self._refuse(N_("Another drop cancelled the phone choice. Drop the files again."))
        snapshot = _validated_paths(paths)
        if snapshot is None:
            return self._refuse(INVALID_PATHS)
        peers = self._peers()
        reason = self._recipient_reason(peers)
        if reason:
            return self._refuse(reason, peers)
        reason = self._availability_reason()
        if reason:
            return self._refuse(reason, peers)
        self.state = "candidate"
        self.paths = snapshot
        self._chooser_deadline = None
        self._chooser_peer_ids = ()
        return self._decision("candidate", self._candidate_text(peers), peers=peers)

    @staticmethod
    def _candidate_text(peers):
        paired = len(peers)
        if paired == 1:
            return tr(N_("Send to {name}")).format(name=str(peers[0]["name"]))
        return N_("Send to phone…")

    def leave(self):
        if self.state == "choose":
            return self._decision("choose", N_("Send to phone…"), peers=self._peers())
        return self._set_idle()

    def _gates(self, peer, peers):
        current = next((row for row in peers if row.get("id") == peer.get("id")), None)
        if current is None:
            return N_("This phone is no longer paired. Drop the files again.")
        if not current["connected"]:
            return tr(N_("Open Beamer Pocket on {name}, then drop the files again.")).format(name=current["name"])
        if "files_v1" not in current["caps"]:
            return N_("This version of Beamer Pocket cannot receive files. Check Files in the phone's settings.")
        return self._availability_reason()

    def _send(self, peer, peers):
        reason = self._gates(peer, peers)
        if reason:
            return self._refuse(reason, peers)
        try:
            transfer_id = self._offer(peer["id"], self.paths)
        except Exception:
            return self._refuse(N_("Could not start the transfer. Drop the files again."), peers)
        if not transfer_id:
            return self._refuse(N_("Could not start the transfer. Drop the files again."), peers)
        self.state = "sent"
        self.paths = ()
        self._chooser_deadline = None
        self._chooser_peer_ids = ()
        return self._decision("sent", N_("Preparing files…"), transfer_id=transfer_id)

    def drop(self, paths):
        if self.state == "choose":
            return self._refuse(N_("Another drop cancelled the phone choice. Drop the files again."))
        if self.state != "candidate":
            return self._refuse(N_("Drop files onto Phone zone."))
        snapshot = _validated_paths(paths)
        if snapshot is None:
            return self._refuse(INVALID_PATHS)
        self.paths = snapshot
        peers = self._peers()
        reason = self._drop_reason(peers)
        if reason:
            return self._refuse(reason, peers)
        reason = self._availability_reason()
        if reason:
            return self._refuse(reason, peers)
        if len(peers) == 1:
            return self._send(peers[0], peers)
        self.state = "choose"
        self._chooser_deadline = self._clock() + CHOOSER_SECONDS
        self._chooser_peer_ids = tuple(peer.get("id") for peer in peers)
        return self._decision("choose", N_("Send to phone…"), peers=peers)

    def choose(self, peer_id):
        if self.state != "choose":
            return self._refuse(N_("Drop files onto Phone zone."))
        if self._chooser_deadline is not None and self._clock() >= self._chooser_deadline:
            return self._set_idle()
        peers = self._peers()
        current_ids = tuple(peer.get("id") for peer in peers)
        if any(ident not in current_ids for ident in self._chooser_peer_ids):
            return self._set_idle()
        peer = next((row for row in peers if row.get("id") == peer_id), None)
        if peer is None:
            return self._refuse(N_("This phone is no longer paired. Drop the files again."), peers)
        return self._send(peer, peers)

    def cancel_candidate(self):
        return self._set_idle()

    def tick(self, now=None):
        if self.state != "choose":
            return self._decision(self.state)
        if now is None:
            now = self._clock()
        if self._chooser_deadline is not None and now >= self._chooser_deadline:
            return self._set_idle()
        peers = self._peers()
        current_ids = tuple(peer.get("id") for peer in peers)
        if any(ident not in current_ids for ident in self._chooser_peer_ids):
            return self._set_idle()
        return self._decision("choose", N_("Send to phone…"), peers=peers)
