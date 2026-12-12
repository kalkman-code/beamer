"""The one switch between the OS parts the shell drives: capture, injection, clipboard, desktop
geometry, autostart, firewall and unlock, which also carry the touchpad injector and GameInputSvc
(input_injector and desktop_win reach them). Chosen once, at import.

Linux on X11 gets the X11 back ends for capture, injection, the clipboard, desktop geometry and
autostart; Linux on Wayland gets the portal back ends (InputCapture, RemoteDesktop and its
clipboard, over libei) and the same XDG autostart; both get linux_stand_ins for the firewall and
unlock, and no Windows module beyond the pure pieces capture_x11 and inject_x11 borrow. Every other platform keeps the Windows
modules, including the Mac, where the win_app tests import them on purpose. The callers keep
their old names (`capture_win` and so on) bound to these, so a test that patches
`kvm_bridge_win.firewall_win` still patches the part in use."""

import logging
import os
import sys
import threading
from types import SimpleNamespace
from typing import Callable, Dict, NamedTuple, Optional

from beam_capture import beam_gesture_capability
from core.i18n import N_

LOGGER = logging.getLogger(__name__)

PARTS = ("capture", "desktop", "clipboard", "autostart", "firewall", "unlock", "injector")
FLATPAK_INFO_PATH = "/.flatpak-info"

WAYLAND_CLIPBOARD_UNAVAILABLE_SUMMARY = N_(
    "Clipboard sharing is unavailable on this Wayland desktop."
)
WAYLAND_CLIPBOARD_COSMIC_FLATPAK_DETAIL = N_(
    "Pop!_OS COSMIC's desktop portal does not yet support clipboard access inside Flatpak. "
    "Install the native Linux .deb package for clipboard sharing until COSMIC adds portal "
    "clipboard support."
)
WAYLAND_CLIPBOARD_FLATPAK_DETAIL = N_(
    "This Wayland desktop's portal does not offer clipboard access inside Flatpak. "
    "Install the native Linux .deb package for clipboard sharing until the desktop portal "
    "supports clipboard."
)
WAYLAND_CLIPBOARD_NO_BACKEND_DETAIL = N_(
    "This Wayland desktop does not offer portal clipboard, and no Wayland data-control "
    "backend (ext-data-control-v1, zwlr-data-control-v1 or wl-clipboard) is available."
)


class ReadinessDiagnostic(NamedTuple):
    key: str
    status: str
    code: str
    summary: str
    detail: str
    recommendation: str = ""


_readiness_lock = threading.Lock()
_readiness_diagnostics: Dict[str, ReadinessDiagnostic] = {}
on_readiness_diagnostic: Optional[Callable[[str, Optional[ReadinessDiagnostic]], None]] = None


def is_flatpak_sandbox(environ=None, flatpak_info: str = FLATPAK_INFO_PATH) -> bool:
    """Whether Beamer is running inside a Flatpak sandbox."""
    if os.path.exists(flatpak_info):
        return True
    values = os.environ if environ is None else environ
    return bool(values.get("FLATPAK_ID"))


def is_cosmic_desktop(environ=None) -> bool:
    """Whether the active Linux desktop identifies itself as Pop!_OS COSMIC."""
    values = os.environ if environ is None else environ
    raw = values.get("XDG_CURRENT_DESKTOP") or values.get("XDG_SESSION_DESKTOP", "")
    names = {name.strip().lower() for name in raw.split(":") if name.strip()}
    return "cosmic" in names


def wayland_clipboard_diagnostic(
    portal_clipboard_enabled: bool,
    *,
    sandboxed: Optional[bool] = None,
    data_control_available: bool = False,
    environ=None,
) -> Optional[ReadinessDiagnostic]:
    """Return an actionable Readiness diagnostic when Wayland clipboard sharing cannot run."""
    if portal_clipboard_enabled:
        return None
    in_flatpak = is_flatpak_sandbox(environ) if sandboxed is None else bool(sandboxed)
    if in_flatpak:
        detail = (
            WAYLAND_CLIPBOARD_COSMIC_FLATPAK_DETAIL
            if is_cosmic_desktop(environ)
            else WAYLAND_CLIPBOARD_FLATPAK_DETAIL
        )
        return ReadinessDiagnostic(
            key="clipboard",
            status="unavailable",
            code="flatpak_no_portal_clipboard",
            summary=WAYLAND_CLIPBOARD_UNAVAILABLE_SUMMARY,
            detail=detail,
            recommendation="install_native_deb",
        )
    if data_control_available:
        return None
    return ReadinessDiagnostic(
        key="clipboard",
        status="unavailable",
        code="wayland_no_clipboard_backend",
        summary=WAYLAND_CLIPBOARD_UNAVAILABLE_SUMMARY,
        detail=WAYLAND_CLIPBOARD_NO_BACKEND_DETAIL,
        recommendation="install_wl_clipboard",
    )


def report_readiness_diagnostic(key: str, diagnostic: Optional[ReadinessDiagnostic]) -> None:
    """Store or clear a platform Readiness diagnostic and notify any listener."""
    with _readiness_lock:
        previous = _readiness_diagnostics.get(key)
        if diagnostic is None:
            _readiness_diagnostics.pop(key, None)
        else:
            _readiness_diagnostics[key] = diagnostic
        listener = on_readiness_diagnostic
    if listener is not None and previous != diagnostic:
        try:
            listener(key, diagnostic)
        except Exception:
            LOGGER.exception("Could not deliver Readiness diagnostic for %s", key)


def readiness_diagnostic(key: str) -> Optional[ReadinessDiagnostic]:
    with _readiness_lock:
        return _readiness_diagnostics.get(key)


def readiness_diagnostics() -> Dict[str, ReadinessDiagnostic]:
    with _readiness_lock:
        return dict(_readiness_diagnostics)


def clipboard_readiness() -> Optional[ReadinessDiagnostic]:
    return readiness_diagnostic("clipboard")


def clear_readiness_diagnostics() -> None:
    with _readiness_lock:
        keys = list(_readiness_diagnostics)
        _readiness_diagnostics.clear()
        listener = on_readiness_diagnostic
    if listener is not None:
        for key in keys:
            try:
                listener(key, None)
            except Exception:
                LOGGER.exception("Could not clear Readiness diagnostic for %s", key)


def session(environ) -> str:
    """"x11" or "wayland": which display server a Linux desktop runs. XDG_SESSION_TYPE says when it
    says either; `startx` from a console leaves it "tty", so then an X display with no Wayland one
    is X11. Under Wayland, DISPLAY is XWayland's, which cannot capture or inject for other apps."""
    kind = environ.get("XDG_SESSION_TYPE", "").lower()
    if kind in ("x11", "wayland"):
        return kind
    if environ.get("DISPLAY") and not environ.get("WAYLAND_DISPLAY"):
        return "x11"
    return "wayland"


def load(platform: str, environ=os.environ) -> SimpleNamespace:
    # Plain imports, not importlib: PyInstaller finds modules by reading import statements.
    if platform.startswith("linux"):
        import linux_stand_ins

        stand_ins = {"firewall": linux_stand_ins.firewall, "unlock": linux_stand_ins.unlock}
        if session(environ) != "x11":
            import autostart_x11
            import capture_portal
            import clipboard_portal
            import desktop_portal
            import inject_portal
            import linux_desktop

            injector = inject_portal
            if linux_desktop.desktop(environ) == 'hyprland':
                import inject_hyprland
                injector = inject_hyprland

            return SimpleNamespace(**dict(
                stand_ins, capture=capture_portal, desktop=desktop_portal, clipboard=clipboard_portal,
                autostart=autostart_x11, injector=injector,
            ))
        import autostart_x11
        import capture_x11
        import clipboard_x11
        import desktop_x11
        import inject_x11

        return SimpleNamespace(**dict(
            stand_ins, capture=capture_x11, desktop=desktop_x11, clipboard=clipboard_x11, autostart=autostart_x11,
            injector=inject_x11,
        ))
    import autostart_win
    import capture_win
    import clipboard_win
    import desktop_win
    import firewall_win
    import input_injector
    import unlock_win

    return SimpleNamespace(
        capture=capture_win, desktop=desktop_win, clipboard=clipboard_win, autostart=autostart_win,
        firewall=firewall_win, unlock=unlock_win, injector=input_injector,
    )


_parts = load(sys.platform)

# Wayland lets no app draw at the screen's edges, see a full-screen app or a button held before
# the pointer met a barrier, and lets input leave only across an edge: the app says so where it applies.
WAYLAND = sys.platform.startswith("linux") and session(os.environ) != "x11"
BEAM_GESTURE_CAPTURE_AVAILABLE, BEAM_GESTURE_CAPTURE_UNAVAILABLE_REASON = beam_gesture_capability(
    sys.platform, os.environ,
)

capture = _parts.capture
desktop = _parts.desktop
clipboard = _parts.clipboard
autostart = _parts.autostart
firewall = _parts.firewall
unlock = _parts.unlock
injector = _parts.injector
