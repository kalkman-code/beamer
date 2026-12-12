"""Local desktop portal policy; the file service retains all receiver consent."""
import math

from . import phone_zone, protocol
from .i18n import tr


DEFAULT_IDLE_OPACITY = 30
MIN_IDLE_OPACITY = 10
MAX_IDLE_OPACITY = 100
APPROACH_DISTANCE = 72.0
SPINE_WIDTH = 4
ACTION_WELL_WIDTH = 48
CORNER_RADIUS = 6
LONG_NAME_THRESHOLD = 22
LONG_NAME_MIN_SIZE = (262, 52)
SIZES = {
    "small": (220, 44),
    "standard": (244, 46),
    "large": (262, 50),
    "xlarge": (292, 54),
}

DEFAULT_CONFIG = dict(
    phone_zone.DEFAULT_CONFIG,
    peer_id="",
    receive_enabled=False,
    idle_opacity=DEFAULT_IDLE_OPACITY,
)


def normalise_idle_opacity(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_IDLE_OPACITY
    if not math.isfinite(value):
        return DEFAULT_IDLE_OPACITY
    return max(MIN_IDLE_OPACITY, min(MAX_IDLE_OPACITY, int(round(value))))


def normalise(config):
    source = config if isinstance(config, dict) else {}
    result = phone_zone.normalise(source)
    peer = source.get("peer_id")
    result.update(
        peer_id=peer if isinstance(peer, str) and protocol.read_id(peer) else "",
        receive_enabled=source.get("receive_enabled") is True,
        idle_opacity=normalise_idle_opacity(source.get("idle_opacity")),
    )
    return result


def edge_of(position):
    if position in ("left", "top_left", "bottom_left"):
        return "left"
    if position == "top":
        return "top"
    if position == "bottom":
        return "bottom"
    return "right"


def geometry(config, displays, name=""):
    """Return a clamped logical rectangle (x, y, width, height) flush with the docked screen edge."""
    config = normalise(config)
    display, _fallback = phone_zone.selection(config, displays)
    try:
        left, top, available_width, available_height = display["rect"]
        left, top = float(left), float(top)
        available_width, available_height = float(available_width), float(available_height)
    except (KeyError, TypeError, ValueError):
        raise ValueError("display rect must be (x, y, width, height)") from None
    if (not math.isfinite(left) or not math.isfinite(top) or not math.isfinite(available_width)
            or not math.isfinite(available_height) or available_width <= 0 or available_height <= 0):
        raise ValueError("display rect must have positive width and height")

    width, height = SIZES.get(config["size"], SIZES["standard"])
    if len(str(name or "").strip()) > LONG_NAME_THRESHOLD:
        width = max(width, LONG_NAME_MIN_SIZE[0])
        height = max(height, LONG_NAME_MIN_SIZE[1])
    width = min(width, available_width)
    height = min(height, available_height)
    position = config["position"]
    if position in ("left", "top_left", "bottom_left"):
        x = left
    elif position in ("right", "top_right", "bottom_right"):
        x = left + available_width - width
    else:
        x = left + (available_width - width) / 2

    if position == "top":
        y = top
    elif position == "bottom":
        y = top + available_height - height
    elif position in ("top_left", "top_right"):
        y = top + phone_zone.INSET
    elif position in ("bottom_left", "bottom_right"):
        y = top + available_height - phone_zone.INSET - height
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
    if isinstance(width, float) and width.is_integer():
        width = int(width)
    if isinstance(height, float) and height.is_integer():
        height = int(height)
    return x, y, width, height


def distance_to_rect(point, rect):
    if (not isinstance(point, (tuple, list)) or len(point) != 2
            or not isinstance(rect, (tuple, list)) or len(rect) != 4):
        return math.inf
    try:
        px, py = float(point[0]), float(point[1])
        rx, ry, rw, rh = [float(v) for v in rect]
    except (TypeError, ValueError):
        return math.inf
    if not all(math.isfinite(v) for v in (px, py, rx, ry, rw, rh)) or rw <= 0 or rh <= 0:
        return math.inf
    dx = max(rx - px, 0.0, px - (rx + rw))
    dy = max(ry - py, 0.0, py - (ry + rh))
    return math.hypot(dx, dy)


def proximity_opacity(config, rect=None, pointer=None, *, active=False, approach=APPROACH_DISTANCE):
    idle = normalise(config)["idle_opacity"] / 100.0
    if active:
        return 1.0
    dist = distance_to_rect(pointer, rect)
    if not math.isfinite(dist) or approach <= 0 or dist >= approach:
        return idle
    if dist <= 0.0:
        return 1.0
    t = 1.0 - (dist / float(approach))
    smooth = t * t * (3.0 - 2.0 * t)
    return round(idle + (1.0 - idle) * smooth, 4)


def desktops(peers):
    result = []
    for peer in peers or ():
        if not isinstance(peer, dict):
            continue
        ident = peer.get("id")
        ident = ident if isinstance(ident, bytes) and len(ident) == 16 else protocol.read_id(ident)
        if (ident is None or ident == bytes(16) or peer.get("platform") not in ("macos", "windows", "linux")
                or type(peer.get("port")) is not int or not 0 < peer["port"] <= 65535
                or peer.get("group_only") is True
                or (peer.get("group_id") and peer.get("group_existing") is not True)
                or any(peer.get(key, True) is False for key in ("in_use", "paired", "is_paired", "authenticated"))):
            continue
        caps = peer.get("caps", ())
        eligible = peer.get("connected") is True and isinstance(caps, (list, tuple, set, frozenset)) and "files_v1" in caps
        result.append(dict(id=ident, name=str(peer.get("name") or tr("Paired computer")), eligible=eligible))
    return result


class Controller:
    def __init__(self, offer, peers, config, allowed=lambda: True, capacity=lambda: True):
        self._offer, self._peers, self._config = offer, peers, config
        self._allowed, self._capacity = allowed, capacity
        self._candidate = None
        self._seen_receipts = set()

    def config(self):
        return normalise(self._config() if callable(self._config) else self._config)

    def _rows(self):
        return desktops(self._peers() if callable(self._peers) else self._peers)

    def _selected(self):
        ident = protocol.read_id(self.config()["peer_id"])
        matches = [peer for peer in self._rows() if peer["id"] == ident]
        return matches[0] if len(matches) == 1 else None

    def _blocked_reason(self):
        try:
            reason = self._allowed(explain=True)
        except TypeError:
            return None if self._allowed() else tr("Files cannot be sent while input is in use.")
        if reason is None or reason is True:
            return None
        if isinstance(reason, str) and reason:
            return reason
        return tr("Files cannot be sent while input is in use.")

    def status(self):
        config = self.config()
        peer = self._selected()
        name = peer["name"] if peer else tr("Paired computer")
        if not config["enabled"]:
            return dict(state="hidden", text=tr("Pinned portal is hidden."), name=name)
        if peer is None:
            return dict(state="unavailable", text=tr("Choose a directly paired desktop in Transfers."), name=name)
        if not peer["eligible"]:
            return dict(state="unavailable", text=tr("{name} is unavailable.").format(name=name), name=name)
        blocked = self._blocked_reason()
        if blocked is not None:
            return dict(state="unavailable", text=blocked, name=name)
        if not self._capacity():
            return dict(state="unavailable", text=tr(phone_zone.FULL_CAPACITY), name=name)
        return dict(state="ready", text=tr("Drop files to {name}").format(name=name), name=name, peer_id=peer["id"])

    def enter(self, copy=True):
        self.invalidate()
        state = self.status()
        if state["state"] == "ready" and copy:
            self._candidate = self.config()
            return dict(state, state="candidate")
        return state

    def invalidate(self):
        self._candidate = None

    def leave(self):
        self.invalidate()
        return self.status()

    def drop(self, paths, copy=True):
        candidate, self._candidate = self._candidate, None
        status = self.status()
        if not copy or candidate is None or candidate != self.config() or status["state"] != "ready":
            return dict(state="refused", text=tr("Drop the files again when the destination computer is ready."))
        paths = phone_zone._validated_paths(paths)
        if paths is None:
            return dict(state="refused", text=tr(phone_zone.INVALID_PATHS))
        # Recheck after filesystem validation: it can race a lock, unpair or disconnect.
        latest = self.status()
        if candidate != self.config() or latest.get("peer_id") != status["peer_id"] or latest["state"] != "ready":
            return dict(state="refused", text=tr("Drop the files again when the destination computer is ready."))
        try:
            transfer = self._offer(status["peer_id"], paths)
        except Exception:
            transfer = None
        if not isinstance(transfer, str) or not transfer:
            return dict(state="refused", text=tr("Could not prepare these files. Check Transfers in Beamer."))
        return dict(state="sent", name=status["name"], transfer_id=transfer,
                    text=tr("Offer sent. Acceptance and progress are in Transfers."))

    def received(self, snapshots):
        """Consume trusted FileTransfers snapshots, whose complete state follows verification."""
        arrival = None
        for item in snapshots or ():
            if (not isinstance(item, dict) or item.get("direction") != "receive"
                    or item.get("state") != "complete" or not item.get("paths")
                    or not isinstance(item.get("id"), str) or item["id"] in self._seen_receipts):
                continue
            self._seen_receipts.add(item["id"])
            config = self.config()
            peer = self._selected()
            if (not config["receive_enabled"] or not self._allowed() or peer is None
                    or item.get("peer") != peer["id"].hex()):
                continue
            arrival = dict(state="arrival", name=peer["name"], transfer_id=item["id"],
                           text=tr("Files received from {name}").format(name=peer["name"]))
        return arrival
