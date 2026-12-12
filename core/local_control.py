"""Constrained commands on the existing same-user instance IPC, never a network API."""

import os
from pathlib import Path
import re
import stat
import sys

from core import app_version, feature_flags, protocol
from core.i18n import tr

MAX_PEERS = 64
MAX_REQUEST_BYTES = 65536
MAX_RESPONSE_BYTES = 65536
_PEER = re.compile(r"[0-9a-f]{32}\Z")
_BASE = {"version", "op", "command"}
_SHORTHAND_BASE = {"command"}
_CAPTURE_PATHS = {"directory", "path"}
V1_COMMANDS = (
    "status", "home", "come_home", "center_home", "switch",
    "pause", "resume", "toggle_pause", "lock_all", "lens",
)
SHORTHAND_COMMANDS = (
    "status", "home", "come_home", "center_home", "switch",
    "pause", "resume", "toggle_pause",
)


def is_control_request(payload) -> bool:
    """Whether a decoded same-user IPC payload targets local control (v1 or PR #27 shorthand)."""
    if not isinstance(payload, dict):
        return False
    if payload.get("op") == "control":
        return True
    return "op" not in payload and "version" not in payload and "command" in payload


def verify_same_user_socket(path) -> Path:
    """Verify a POSIX Unix socket exists, is not a symlink, and is accessible only to this user."""
    target = Path(path)
    info = os.lstat(target)
    if not stat.S_ISSOCK(info.st_mode):
        raise PermissionError("Local control path is not a Unix socket")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise PermissionError("Local control socket belongs to another user")
    if (info.st_mode & 0o077) != 0:
        raise PermissionError("Local control socket permissions are too broad")
    return target


def main_display_center(monitors):
    """Return integer (x, y) centre of the display containing (0, 0), or the first valid display."""
    rects = []
    for item in monitors or ():
        if isinstance(item, dict):
            x, y, w, h = item.get("x"), item.get("y"), item.get("width"), item.get("height")
        else:
            x = getattr(item, "x", None)
            y = getattr(item, "y", None)
            w = getattr(item, "width", None)
            h = getattr(item, "height", None)
        if (all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y, w, h))
                and w > 0 and h > 0):
            rects.append((x, y, w, h))
    if not rects:
        return None
    main = next((r for r in rects if r[0] <= 0 < r[0] + r[2] and r[1] <= 0 < r[1] + r[3]), rects[0])
    return (int(main[0] + main[2] // 2), int(main[1] + main[3] // 2))


def _clean_name(value):
    if not isinstance(value, str):
        return None
    cleaned = "".join(char if char.isprintable() else " " for char in value)[:256].strip()
    return cleaned or None


def _clean_peer_id(value):
    if isinstance(value, str):
        if _PEER.fullmatch(value):
            return value
        raw = protocol.read_id(value)
        return raw.hex() if raw is not None else None
    if isinstance(value, (bytes, bytearray)) and len(value) == protocol.MACHINE_ID_SIZE:
        raw = bytes(value)
        return None if raw == bytes(protocol.MACHINE_ID_SIZE) else raw.hex()
    return None


def _clean_version(value):
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if (not cleaned or len(cleaned) > 64 or not cleaned.isascii()
            or any(ord(char) < 32 or ord(char) == 127 for char in cleaned)):
        return None
    return cleaned


def _clean_linked_peers(peers):
    if not isinstance(peers, (list, tuple)):
        return []
    result, seen = [], set()
    for item in peers:
        if len(result) >= MAX_PEERS:
            break
        if isinstance(item, dict):
            ident = _clean_peer_id(item.get("id"))
            if ident is None or ident in seen:
                continue
            name = _clean_name(item.get("name")) or ident
            result.append(dict(id=ident, name=name))
            seen.add(ident)
        else:
            ident = _clean_peer_id(item)
            if ident is None or ident in seen:
                continue
            result.append(dict(id=ident, name=ident))
            seen.add(ident)
    return result


def _status_response(status):
    if not isinstance(status, dict):
        status = {}
    away = (status.get("away") is True or status.get("driving") is True
            or status.get("redirecting") is True)
    paused = status.get("paused") is True
    active_peer = _clean_peer_id(status.get("active_peer")) if away else None
    on = _clean_name(status.get("on")) if away else None
    linked_peers = _clean_linked_peers(status.get("linked_peers"))
    version = _clean_version(status.get("version"))
    response = dict(
        ok=True,
        away=away,
        driving=away,
        redirecting=away,
        paused=paused,
        active_peer=active_peer,
        on=on,
        linked_peers=linked_peers,
    )
    if version is not None:
        response["version"] = version
    return response


def _action_response(backend, accepted, *, include_status=False):
    if accepted is not True:
        return dict(ok=False)
    if include_status:
        status_fn = getattr(backend, "status", None)
        if callable(status_fn):
            return _status_response(status_fn())
    return dict(ok=True)


def handle_request(payload, backend):
    unavailable = dict(ok=False, error=tr("Local control is unavailable"))
    invalid = dict(ok=False, error=tr("Invalid local control request"))
    if not isinstance(payload, dict):
        return invalid if feature_flags.LOCAL_CONTROL_ENABLED else unavailable
    if "version" in payload or "op" in payload:
        if (type(payload.get("version")) is not int or payload["version"] != 1
                or payload.get("op") != "control" or not isinstance(payload.get("command"), str)):
            return invalid if feature_flags.LOCAL_CONTROL_ENABLED else unavailable
        shorthand, base = False, _BASE
    elif isinstance(payload.get("command"), str):
        shorthand, base = True, _SHORTHAND_BASE
    else:
        return invalid if feature_flags.LOCAL_CONTROL_ENABLED else unavailable

    command = payload["command"]
    if not shorthand and command == "capture_window":
        capture = getattr(backend, "capture_window", None)
        if capture is None:
            return unavailable
        if (set(payload) != _BASE | _CAPTURE_PATHS or
                not all(isinstance(payload[key], str) and payload[key] for key in _CAPTURE_PATHS)):
            return invalid
        try:
            return _save_capture(payload["directory"], payload["path"], capture)
        except Exception:
            # A developer request can contain private paths or fail inside a native renderer.
            return dict(ok=False, error=tr("Beamer could not accept this command"))

    if not feature_flags.LOCAL_CONTROL_ENABLED:
        return unavailable

    allowed = SHORTHAND_COMMANDS if shorthand else V1_COMMANDS
    if command not in allowed:
        return invalid

    keys = set(payload)
    if command == "switch":
        if (keys != base | {"peer"} or not isinstance(payload["peer"], str)
                or _PEER.fullmatch(payload["peer"]) is None):
            return invalid
    elif command == "lens":
        if keys != base | {"enabled"} or type(payload["enabled"]) is not bool:
            return invalid
    elif command == "pause":
        if keys == base | {"enabled"}:
            if type(payload["enabled"]) is not bool:
                return invalid
        elif keys != base:
            return invalid
    elif keys != base:
        return invalid

    if backend is None:
        return unavailable

    try:
        if command == "status":
            return _status_response(backend.status())
        if command == "lock_all":
            if not feature_flags.LOCK_ALL_ENABLED:
                return unavailable
            return dict(ok=True, result=backend.lock_all())
        if command == "lens":
            if not feature_flags.PRESENTER_LENS_ENABLED:
                return unavailable
            return dict(ok=backend.lens(payload["enabled"]) is True)
        if command == "switch":
            return dict(ok=backend.switch(bytes.fromhex(payload["peer"])) is True)
        if command == "home":
            return _action_response(backend, backend.home(), include_status=shorthand)
        if command == "come_home":
            action = getattr(backend, "come_home", None) or getattr(backend, "home", None)
            if not callable(action):
                return unavailable
            return _action_response(backend, action(), include_status=True)
        if command == "center_home":
            action = getattr(backend, "center_home", None)
            if not callable(action):
                return unavailable
            return _action_response(backend, action(), include_status=True)
        if command == "pause":
            has_enabled = "enabled" in payload
            enabled = payload["enabled"] if has_enabled else True
            accepted = backend.pause(enabled)
            return _action_response(backend, accepted, include_status=(shorthand or not has_enabled))
        if command == "resume":
            action = getattr(backend, "resume", None)
            accepted = action() if callable(action) else backend.pause(False)
            return _action_response(backend, accepted, include_status=True)
        if command == "toggle_pause":
            action = getattr(backend, "toggle_pause", None)
            if callable(action):
                accepted = action()
            else:
                paused = backend.status().get("paused") is True
                accepted = backend.pause(not paused)
            return _action_response(backend, accepted, include_status=True)
        return invalid
    except Exception:
        # Exceptions can contain a settings path or credential; the local client needs no detail.
        return dict(ok=False, error=tr("Beamer could not accept this command"))


def _is_reserved(candidate: Path) -> bool:
    is_reserved = getattr(os.path, "isreserved", None)
    if callable(is_reserved):
        return bool(is_reserved(candidate))
    method = getattr(candidate, "is_reserved", None)
    return bool(method()) if callable(method) else False


def _save_capture(directory, path, capture):
    root = Path(directory).resolve(strict=True)
    candidate = root / path
    parent = candidate.parent.resolve(strict=True)
    if not root.is_dir() or not parent.is_relative_to(root):
        raise ValueError("Capture path must stay inside its output directory")
    # Windows treats colon as an alternate data stream and trims some trailing characters.
    name = candidate.name
    if candidate.suffix.lower() != ".png" or ":" in name or _is_reserved(candidate):
        raise ValueError("Capture path must end in .png")
    destination = parent / name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    png, logical_size, ratio, pixel_size = capture()
    # An exclusive create also rejects a file, symlink or hard link inserted during rendering.
    with open(destination, "xb", opener=lambda file, flags: os.open(file, flags, 0o600)) as output:
        output.write(png)
    return dict(ok=True, path=str(destination), logical_size=list(logical_size),
                device_pixel_ratio=ratio, pixel_size=list(pixel_size))


class DesktopBackend:
    """Adapt native apps' existing input-owner methods, with fresh paired/live policy."""

    def __init__(self, controller, peers, *, mac=False, power=None, lens=None,
                 capture_window=None, center_pointer=None, version=None):
        self.controller, self.peers, self.mac = controller, peers, mac
        self.power, self.presenter = power, lens
        self._center_pointer = center_pointer
        self._version = version
        # py2app and PyInstaller set sys.frozen in the shipped applications.
        self.capture_window = (capture_window if not getattr(sys, "frozen", False)
                               and os.environ.get("BEAMER_DEV_SELF_CAPTURE") == "1" else None)

    def _peer_rows(self):
        return list(self.peers()) if callable(self.peers) else []

    def _active_peer_id(self):
        if not getattr(self.controller, "redirecting", False):
            return None
        owner = getattr(self.controller, "owner", None)
        raw = getattr(owner, "on", owner)
        return _clean_peer_id(raw)

    def _peer_name(self, active_hex, rows):
        if active_hex is None:
            return None
        for row in rows:
            if isinstance(row, dict) and _clean_peer_id(row.get("id")) == active_hex:
                name = _clean_name(row.get("name"))
                if name is not None:
                    return name
        raw = bytes.fromhex(active_hex)
        wire_id = protocol.id_text(raw)
        name_of = getattr(self.controller, "_name_of", None)
        if callable(name_of):
            name = _clean_name(name_of(wire_id))
            if name is not None:
                return name
        label_of = getattr(self.controller, "_label_of", None)
        if callable(label_of):
            name = _clean_name(label_of(raw))
            if name is not None:
                return name
        return None

    def _linked_peers(self, rows):
        if self.controller is None:
            return []
        if self.mac:
            peers_up = getattr(self.controller, "_peers_up", None)
            ready = getattr(self.controller, "_ready", None)
            def is_linked(wire_id, _raw):
                if isinstance(peers_up, dict):
                    link = peers_up.get(wire_id)
                    if link is None:
                        return False
                    live = getattr(link, "live", None)
                    return live() if callable(live) else True
                return bool(callable(ready) and ready(wire_id))
        else:
            links = getattr(self.controller, "links", None)
            up = getattr(links, "up", None)
            def is_linked(_wire_id, raw):
                return bool(callable(up) and up(raw))

        linked, seen = [], set()
        for row in rows:
            if len(linked) >= MAX_PEERS:
                break
            if not isinstance(row, dict):
                continue
            wire_id = row.get("id")
            raw = protocol.read_id(wire_id) if isinstance(wire_id, str) else None
            if raw is None:
                continue
            hex_id = raw.hex()
            if hex_id in seen or not is_linked(wire_id, raw):
                continue
            name = _clean_name(row.get("name"))
            if name is None and callable(getattr(self.controller, "_name_of", None)):
                name = _clean_name(self.controller._name_of(wire_id))
            linked.append(dict(id=hex_id, name=name or hex_id))
            seen.add(hex_id)
        return linked

    def _pause_pending(self):
        owner = getattr(self.controller, "owner", None)
        if getattr(owner, "crossing_hold_pending", False):
            return True
        inner = getattr(self.controller, "_owner", None)
        return bool(getattr(inner, "crossing_hold_pending", False))

    def status(self):
        rows = self._peer_rows()
        away = bool(getattr(self.controller, "redirecting", False))
        paused = bool(getattr(self.controller, "crossing_paused", False))
        active_peer = self._active_peer_id() if away else None
        on = self._peer_name(active_peer, rows) if away else None
        version = self._version if self._version is not None else app_version.read_app_version()
        return dict(
            away=away,
            driving=away,
            redirecting=away,
            paused=paused,
            active_peer=active_peer,
            on=on,
            linked_peers=self._linked_peers(rows),
            version=version,
        )

    def home(self):
        self.controller.set_redirecting(False)
        return not self.controller.redirecting

    def come_home(self):
        return self.home()

    def center_home(self):
        if not self.home():
            return False
        if self._center_pointer is not None:
            self._center_pointer()
            return True
        controller_center = getattr(self.controller, "center_pointer", None)
        if callable(controller_center):
            controller_center()
            return True
        desktop = getattr(self.controller, "desktop", None) or getattr(self.controller, "_desktop", None)
        monitors_fn = getattr(desktop, "monitors", None)
        move_fn = getattr(desktop, "set_cursor_position", None)
        if callable(monitors_fn) and callable(move_fn):
            centre = main_display_center(monitors_fn())
            if centre is not None:
                move_fn(*centre)
        return True

    def switch(self, peer):
        ident = protocol.id_text(peer)
        eligible = any(isinstance(row, dict) and row.get("id") == ident
                       and row.get("platform") not in ("ios", "android")
                       and row.get("port", 0) != 0 and row.get("send_enabled", True) is not False
                       and row.get("send", True) is not False
                       and row.get("in_use", True) is not False and row.get("left_out") is not True
                       for row in self._peer_rows())
        if not eligible:
            return False
        if self.mac:
            if not self.controller._ready(ident):
                return False
            return self.controller.set_redirecting(True, peer=ident, reason="local control") is True
        return self.controller.go(peer) is True

    def pause(self, enabled=True):
        enabled = bool(enabled)
        if bool(self.controller.crossing_paused) != enabled:
            self.controller.toggle_pause()
        return bool(self.controller.crossing_paused) == enabled or self._pause_pending()

    def resume(self):
        return self.pause(False)

    def toggle_pause(self):
        before = bool(self.controller.crossing_paused)
        self.controller.toggle_pause()
        return bool(self.controller.crossing_paused) != before or self._pause_pending()

    def lock_all(self):
        if self.power is None:
            raise RuntimeError("Desk power is unavailable")
        return self.power.lock_all()

    def lens(self, enabled):
        return self.presenter is not None and self.presenter.set_enabled(enabled) is True
