"""X11 pointer and monitor geometry, the Linux twin of desktop_win.

Monitors come from RandR 1.5 rather than Qt's screens: the sender asks from the capture thread,
where Qt's screen list is not safe to read, and RandR reports X root pixels, the pointer's own
space, which effect_overlay.logical_point already maps to Qt's. There is no work area here
because nothing reads one.

python-xlib is imported inside _connect, never at module import, so this module imports on the
Mac and on Windows, where the test suite loads every test module without it installed. One X
connection serves the module, opened on first use from $DISPLAY and guarded by one lock: the
capture and link threads call in alongside the GUI thread's full_screen_app, and a python-xlib
connection is not safe to share across threads."""

import hashlib
import os
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import List, Optional, Tuple

from core.i18n import tr
from core.return_edge import Rect

CAN_HIDE_POINTER = True
_lock = threading.Lock()
_conn = None
_monitor_cache = None
_monitors_at = float("-inf")
_randr_monitors = None
_lock_observation = None
_lock_observed_at = float("-inf")
_lock_bus = None
_lock_query = threading.Lock()
_GET_ACTIVE_METHOD = "GetActive"
# The reasons the pointer is hidden for, each one XFixes hide on _conn.
_pointer_hidden_for = set()

# Core pointer-state mask bits; X has none for the back and forward buttons.
_BUTTON_MASKS = {"left": 1 << 8, "middle": 1 << 9, "right": 1 << 10}
# Xlib.X.AnyPropertyType, spelled out so the property reads need no import.
_ANY_PROPERTY_TYPE = 0
_MAP_STATE_VIEWABLE = 2
_MWM_HINTS_DECORATIONS = 1 << 1
_IGNORED_WINDOW_TYPES = (
    "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_SPLASH",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_TOOLTIP",
)


def _connect():
    from Xlib import display, error

    opened = display.Display()
    return SimpleNamespace(
        display=opened,
        root=opened.screen().root,
        x_error=error.XError,
        closed=(error.ConnectionClosedError, OSError),
    )


def _drop() -> None:
    global _conn, _monitor_cache, _monitors_at, _randr_monitors
    dead, _conn = _conn, None
    _monitor_cache, _monitors_at, _randr_monitors = None, float("-inf"), None
    # The server gave back this connection's hides with it.
    _pointer_hidden_for.clear()
    try:
        dead.display.close()
    except Exception:
        pass


def _reset() -> None:
    with _lock:
        _drop()


@contextmanager
def _session():
    global _conn
    with _lock:
        if _conn is None:
            _conn = _connect()
        conn = _conn
        try:
            yield conn
        except conn.closed:
            # A dead socket never recovers, so the next call reconnects; this one reports it.
            _drop()
            raise


def _monitors_locked(conn) -> List[Rect]:
    global _monitor_cache, _monitors_at, _randr_monitors
    now = time.monotonic()
    if _monitor_cache is not None and now - _monitors_at < 1.0:
        return list(_monitor_cache)
    found = []
    try:
        if _randr_monitors is None:
            _randr_monitors = False
            if conn.display.has_extension("RANDR"):
                version = conn.display.xrandr_query_version()
                _randr_monitors = (version.major_version, version.minor_version) >= (1, 5)
        if _randr_monitors:
            found = [
                Rect(m.x, m.y, m.width_in_pixels, m.height_in_pixels)
                for m in conn.root.xrandr_get_monitors(is_active=True).monitors
            ]
    except conn.x_error:
        pass
    if not found:
        geometry = conn.root.get_geometry()
        found = [Rect(0, 0, geometry.width, geometry.height)]
    _monitor_cache, _monitors_at = found, now
    return list(found)


def monitors() -> List[Rect]:
    with _session() as conn:
        return _monitors_locked(conn)


def display_map() -> dict:
    return {str(index): rect for index, rect in enumerate(monitors())}


def local_display_map() -> dict:
    with _session() as conn:
        rows = []
        if not conn.display.has_extension("RANDR"):
            return {}
        resources = conn.root.xrandr_get_screen_resources_current()
        for monitor in conn.root.xrandr_get_monitors(is_active=True).monitors:
            identities = []
            for output in monitor.outputs:
                info = conn.display.xrandr_get_output_info(output, resources.config_timestamp)
                edid = conn.display.xrandr_get_output_property(
                    output, conn.display.intern_atom("EDID"), _ANY_PROPERTY_TYPE, 0, 256, False, False)
                if edid is None or not len(edid.value):
                    identities = []
                    break
                identities.append(str(info.name) + ":" + hashlib.sha256(bytes(edid.value)).hexdigest())
            if identities:
                key = "x11:" + hashlib.sha256("|".join(sorted(identities)).encode()).hexdigest()
                rows.append((key, Rect(monitor.x, monitor.y, monitor.width_in_pixels, monitor.height_in_pixels)))
        return {key: rect for key, rect in rows if sum(other == key for other, _ in rows) == 1}


def stable_display_ids(rectangles=None) -> dict:
    """Map protocol display keys to hardware stable IDs by matching monitor geometry."""
    rects = display_map() if rectangles is None else rectangles
    try:
        hardware = local_display_map()
    except Exception:
        return {}
    by_geom = {}
    for ident, rect in hardware.items():
        by_geom.setdefault((rect.x, rect.y, rect.width, rect.height), []).append(ident)
    found = {}
    for key, rect in rects.items():
        matches = by_geom.get((rect.x, rect.y, rect.width, rect.height), ())
        if len(matches) == 1:
            found[str(key)] = matches[0]
    return found


def _property(conn, window, name):
    prop = window.get_full_property(conn.display.intern_atom(name), _ANY_PROPERTY_TYPE)
    return list(prop.value) if prop is not None else None


def _workspace_state(conn):
    supported = _property(conn, conn.root, "_NET_SUPPORTED") or []
    required = ("_NET_CURRENT_DESKTOP", "_NET_NUMBER_OF_DESKTOPS")
    if not all(conn.display.intern_atom(name) in supported for name in required):
        return None
    current = _property(conn, conn.root, required[0])
    count = _property(conn, conn.root, required[1])
    if not current or not count or not 0 <= current[0] < count[0]:
        return None
    return int(current[0]), int(count[0])


def local_action_state() -> dict:
    with _session() as conn:
        workspace = _workspace_state(conn)
        active = _property(conn, conn.root, "_NET_ACTIVE_WINDOW")
        result = dict(fullscreen="unknown", app="", window=active[0] if active else None,
                      locked=_lock_observation is not False or time.monotonic()-_lock_observed_at > 1,
                      workspace=workspace, modifiers=bool(conn.root.query_pointer().mask & 0xcd))
        supported = _property(conn, conn.root, "_NET_SUPPORTED") or []
        if active and active[0] and all(conn.display.intern_atom(name) in supported for name in (
                "_NET_ACTIVE_WINDOW", "_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN")):
            window = conn.display.create_resource_object("window", active[0])
            state = _property(conn, window, "_NET_WM_STATE")
            if state is not None:
                result["fullscreen"] = "confirmed" if conn.display.intern_atom("_NET_WM_STATE_FULLSCREEN") in state else "windowed"
            if result["fullscreen"] == "confirmed":
                geometry = window.get_geometry()
                origin = conn.root.translate_coords(window, 0, 0)
                result["fullscreen_rect"] = Rect(origin.x, origin.y, geometry.width, geometry.height)
                monitors = conn.root.xrandr_get_monitors(is_active=True).monitors
                primary = next((m for m in monitors if m.primary), None)
                # EWMH does not identify primary-only workspace policy. Only the primary
                # monitor is safe under either primary-only or all-monitor policy.
                result["escape_supported"] = len(monitors) == 1 or bool(primary and
                    result["fullscreen_rect"] == Rect(primary.x, primary.y, primary.width_in_pixels, primary.height_in_pixels))
            wm_class = window.get_wm_class()
            result["app"] = wm_class[1] if wm_class else ""
        result["buttons"] = any(button_down_mask & conn.root.query_pointer().mask for button_down_mask in _BUTTON_MASKS.values())
        return result


def refresh_lock_state():
    """Query the session's existing ScreenSaver service; absence never means unlocked.

    Each service is asked on its own, and only if it already runs (no D-Bus activation): where
    gnome-shell is installed but the session is not GNOME, asking org.gnome.ScreenSaver started an
    activation that outlived the 0.1 s wait, and that one failure skipped the freedesktop service
    the session really has, so Beam's review never opened on Linux (beam-linux, 09-12-2026)."""
    global _lock_bus, _lock_observation, _lock_observed_at
    from jeepney import DBusAddress, MessageType, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.low_level import MessageFlag
    with _lock_query:
        observation = None
        for service, path in (("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"),
                              ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver")):
            try:
                if _lock_bus is None:
                    _lock_bus = open_dbus_connection(bus="SESSION")
                message = new_method_call(DBusAddress(path, service, service), _GET_ACTIVE_METHOD)
                message.header.flags |= MessageFlag.no_auto_start
                reply = _lock_bus.send_and_get_reply(message, timeout=.1)
            except Exception:
                if _lock_bus is not None:
                    _lock_bus.close()
                    _lock_bus = None
                continue
            if reply.header.message_type != MessageType.error and len(reply.body) == 1 and type(reply.body[0]) is bool:
                observation = reply.body[0]
                break
        _lock_observation, _lock_observed_at = observation, time.monotonic()
        return observation


def local_lock_available():
    return _lock_observation is not None and time.monotonic()-_lock_observed_at <= 1


def switch_workspace(direction, *, escape=False):
    """EWMH 3.6 activation request; only a matching subsequent property read proves arrival."""
    from Xlib.protocol.event import ClientMessage
    with _session() as conn:
        before = _workspace_state(conn)
        if before is None or (direction not in ("next", "previous")
                              and not (type(direction) is int and 1 <= direction <= 16)):
            return "unsupported", None
        current, count = before
        target = (direction - 1 if type(direction) is int else
                  current + (1 if direction == "next" else -1))
        if not 0 <= target < count:
            return "boundary", None
        if escape:
            supported = _property(conn, conn.root, "_NET_SUPPORTED") or []
            if not all(conn.display.intern_atom(name) in supported for name in (
                    "_NET_CLIENT_LIST", "_NET_WM_DESKTOP", "_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN")):
                return "unsupported", None
            clients = _property(conn, conn.root, "_NET_CLIENT_LIST")
            if clients is None:
                return "failed_unknown", None
            for identity in clients:
                window = conn.display.create_resource_object("window", identity)
                membership = _property(conn, window, "_NET_WM_DESKTOP")
                state = _property(conn, window, "_NET_WM_STATE")
                if membership is None or state is None:
                    return "failed_unknown", None
                if membership[0] in (target, 0xffffffff) and conn.display.intern_atom("_NET_WM_STATE_FULLSCREEN") in state:
                    return "unsupported", None
        if _workspace_state(conn) != before:
            return "failed_unknown", None
        conn.root.send_event(ClientMessage(window=conn.root, client_type=conn.display.intern_atom("_NET_CURRENT_DESKTOP"),
                                           data=(32, [target, 0, 0, 0, 0])), event_mask=(1 << 19) | (1 << 20))
        conn.display.flush()
        return "accepted", (target, count)


def workspace_observed(target):
    with _session() as conn:
        return _workspace_state(conn) == target


def cursor_position() -> Tuple[int, int]:
    with _session() as conn:
        pointer = conn.root.query_pointer()
        return pointer.root_x, pointer.root_y


def set_cursor_position(x: int, y: int) -> None:
    """Called on every pointer move while input is away, so one warp and one flush, no round trip.
    XWarpPointer produces no XInput2 raw motion, which is what keeps the sender's pin from
    feeding itself back."""
    with _session() as conn:
        conn.root.warp_pointer(int(x), int(y))
        conn.display.flush()


def capture_pointer():
    """Copy XFixes' current premultiplied ARGB cursor into straight RGBA pixels."""
    from core.cursor_dissolve import Snapshot

    with _session() as conn:
        conn.display.xfixes_query_version()
        image = conn.display.xfixes_get_cursor_image(conn.root)
        width, height = image.width, image.height
        if not 0 < width <= 1024 or not 0 < height <= 1024 or len(image.cursor_image) != width * height:
            return None
        rgba = bytearray()
        for pixel in image.cursor_image:
            alpha = (pixel >> 24) & 255
            for shift in (16, 8, 0):
                value = (pixel >> shift) & 255
                rgba.append(min(255, (value * 255 + alpha // 2) // alpha) if alpha else 0)
            rgba.append(alpha)
        scale = 1.0
        from PySide6.QtGui import QCursor, QGuiApplication
        if QGuiApplication.instance() is not None:
            # Both queries use Qt coordinates, including the origins of offset HiDPI screens.
            screen = QGuiApplication.screenAt(QCursor.pos())
            if screen is not None:
                scale = screen.devicePixelRatio() or 1.0
        return Snapshot(width, height, bytes(rgba), (image.xhot, image.yhot), scale)


def hide_pointer(reason: str) -> None:
    """Hide the pointer everywhere until show_pointer(reason) and every other reason is shown again.
    XFixes counts hides per client and gives them all back when the connection closes, so a Beamer
    that dies hidden leaves nothing behind; each reason here is one hide and one show."""
    with _session() as conn:
        if _pointer_hidden_for:
            _pointer_hidden_for.add(reason)
            return
        conn.display.xfixes_query_version()
        conn.root.xfixes_hide_cursor()
        conn.display.flush()
        _pointer_hidden_for.add(reason)


def show_pointer(reason: str) -> None:
    with _session() as conn:
        if reason not in _pointer_hidden_for:
            return
        if len(_pointer_hidden_for) == 1:
            conn.root.xfixes_show_cursor()
            conn.display.flush()
        _pointer_hidden_for.discard(reason)


def restore_pointer() -> None:
    """Nothing outlives the connection on X11; this shows whatever this run still has hidden."""
    for reason in list(_pointer_hidden_for):
        show_pointer(reason)


def button_down(name: str) -> bool:
    mask = _BUTTON_MASKS.get(name)
    if mask is None:
        return False
    with _session() as conn:
        return bool(conn.root.query_pointer().mask & mask)


def _intern(display, name):
    try:
        return display.intern_atom(name)
    except KeyError:
        return None


def _optional_property(conn, window, name):
    atom = _intern(conn.display, name)
    if atom is None:
        return None
    prop = window.get_full_property(atom, _ANY_PROPERTY_TYPE)
    return list(prop.value) if prop is not None else None


def _is_own_window(conn, window) -> bool:
    pid = _optional_property(conn, window, "_NET_WM_PID")
    return bool(pid and pid[0] == os.getpid())


def _is_ignored_window_type(conn, window) -> bool:
    types = _optional_property(conn, window, "_NET_WM_WINDOW_TYPE")
    if not types:
        return False
    ignored = {atom for name in _IGNORED_WINDOW_TYPES if (atom := _intern(conn.display, name)) is not None}
    return bool(ignored.intersection(types))


def _is_undecorated_motif(conn, window) -> bool:
    hints = _optional_property(conn, window, "_MOTIF_WM_HINTS")
    return bool(hints and len(hints) >= 3 and (hints[0] & _MWM_HINTS_DECORATIONS) and hints[2] == 0)


def _window_covers_a_monitor(conn, window, screens: List[Rect]) -> bool:
    if not screens or not hasattr(window, "get_geometry") or not hasattr(conn.root, "translate_coords"):
        return False
    geometry = window.get_geometry()
    origin = conn.root.translate_coords(window, 0, 0)
    left, top = origin.x, origin.y
    right, bottom = left + geometry.width, top + geometry.height
    return any(
        left <= screen.x and top <= screen.y
        and right >= screen.x + screen.width and bottom >= screen.y + screen.height
        for screen in screens
        if screen.width > 0 and screen.height > 0
    )


def _window_is_borderless_fullscreen(conn, window, screens: List[Rect], *, require_override_redirect: bool = False) -> bool:
    if _is_own_window(conn, window) or _is_ignored_window_type(conn, window):
        return False
    if not hasattr(window, "get_attributes"):
        return False
    attrs = window.get_attributes()
    if getattr(attrs, "map_state", None) != _MAP_STATE_VIEWABLE:
        return False
    override_redirect = bool(getattr(attrs, "override_redirect", False))
    if require_override_redirect:
        if not override_redirect:
            return False
    elif not override_redirect and not _is_undecorated_motif(conn, window):
        return False
    return _window_covers_a_monitor(conn, window, screens)


def _override_redirect_focus_window(conn, active_id=None):
    if not hasattr(conn.display, "get_input_focus"):
        return None
    reply = conn.display.get_input_focus()
    focus = getattr(reply, "focus", None)
    if focus is None or isinstance(focus, int) or focus == conn.root:
        return None
    candidate = focus
    root_id = getattr(conn.root, "id", None)
    seen = set()
    while candidate is not None and candidate != conn.root:
        cid = getattr(candidate, "id", id(candidate))
        if cid in seen:
            break
        seen.add(cid)
        if active_id and cid == active_id:
            return None
        if hasattr(candidate, "get_attributes") and getattr(candidate.get_attributes(), "override_redirect", False):
            return candidate
        if not hasattr(candidate, "query_tree"):
            break
        parent = getattr(candidate.query_tree(), "parent", None)
        if parent is None or isinstance(parent, int) or parent == conn.root or (root_id is not None and getattr(parent, "id", None) == root_id):
            break
        candidate = parent
    return None


def _fullscreen_label(window) -> str:
    wm_class = window.get_wm_class()
    return (wm_class[1] if wm_class else "") or tr("An app")


def full_screen_app() -> Optional[str]:
    """The name of the foreground app while it is full screen, else None. GUI thread, once a
    second, as the Mac checks."""
    with _session() as conn:
        display = conn.display
        try:
            active = conn.root.get_full_property(display.intern_atom("_NET_ACTIVE_WINDOW"), _ANY_PROPERTY_TYPE)
            active_id = active.value[0] if active is not None and len(active.value) and active.value[0] else None
            screens = None
            if active_id:
                window = display.create_resource_object("window", active_id)
                if not _is_own_window(conn, window):
                    state = window.get_full_property(display.intern_atom("_NET_WM_STATE"), _ANY_PROPERTY_TYPE)
                    if state is not None and display.intern_atom("_NET_WM_STATE_FULLSCREEN") in state.value:
                        return _fullscreen_label(window)
                    screens = _monitors_locked(conn)
                    if _window_is_borderless_fullscreen(conn, window, screens):
                        return _fullscreen_label(window)
            override = _override_redirect_focus_window(conn, active_id=active_id)
            if override is not None:
                if screens is None:
                    screens = _monitors_locked(conn)
                if _window_is_borderless_fullscreen(conn, override, screens, require_override_redirect=True):
                    return _fullscreen_label(override)
        except conn.x_error:
            # The window can vanish between the two reads.
            return None
        return None


def foreground_app_ids() -> Tuple[str, ...]:
    """Non-empty WM_CLASS identifiers (instance, class) for the foreground X11 window."""
    with _session() as conn:
        display = conn.display
        try:
            active = conn.root.get_full_property(display.intern_atom("_NET_ACTIVE_WINDOW"), _ANY_PROPERTY_TYPE)
            active_id = active.value[0] if active is not None and len(active.value) and active.value[0] else None
            window = display.create_resource_object("window", active_id) if active_id else None
            if window is None:
                window = _override_redirect_focus_window(conn)
            if window is None or _is_own_window(conn, window) or _is_ignored_window_type(conn, window):
                return ()
            wm_class = window.get_wm_class()
            if not wm_class:
                return ()
            found = []
            for part in wm_class:
                if isinstance(part, str) and part.strip() and part.strip() not in found:
                    found.append(part.strip())
            return tuple(found)
        except conn.x_error:
            return ()


def foreground_app() -> Optional[str]:
    """Primary display name (WM_CLASS class, falling back to instance) of the foreground app."""
    ids = foreground_app_ids()
    if not ids:
        return None
    return ids[-1]


def display_viewer(display):
    """Return the visible topmost fullscreen client's identity, or fail closed."""
    if refresh_lock_state() is not False:
        return None
    screen = display_map().get(display)
    if screen is None:
        return None
    with _session() as conn:
        clients = _property(conn, conn.root, "_NET_CLIENT_LIST_STACKING")
        workspace = _property(conn, conn.root, "_NET_CURRENT_DESKTOP")
        if clients is None or not workspace:
            return None
        try:
            for identity in reversed(clients):
                window = conn.display.create_resource_object("window", identity)
                membership = _property(conn, window, "_NET_WM_DESKTOP")
                if not membership or membership[0] not in (workspace[0], 0xffffffff):
                    continue
                if window.get_attributes().map_state != 2:
                    continue
                geometry = window.get_geometry()
                origin = conn.root.translate_coords(window, 0, 0)
                if (origin.x + geometry.width <= screen.x or origin.x >= screen.x + screen.width
                        or origin.y + geometry.height <= screen.y or origin.y >= screen.y + screen.height):
                    continue
                state = _property(conn, window, "_NET_WM_STATE") or []
                if (conn.display.intern_atom("_NET_WM_STATE_FULLSCREEN") in state
                        and Rect(origin.x, origin.y, geometry.width, geometry.height) == screen):
                    pid = _property(conn, window, "_NET_WM_PID")
                    return (int(identity), int(pid[0]) if pid else 0)
                return None
        except conn.x_error:
            return None
    return None
