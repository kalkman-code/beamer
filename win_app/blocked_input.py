"""A driven PC that Windows will not let Beamer control sends its driver home and says why.

While a window of a higher integrity holds the foreground, Windows drops every move, click and key
Beamer injects and refuses SetCursorPos: an app running as administrator, or a system window such
as the NVIDIA tray menu. blocked_release clears a system window; when that fails, return the pointer
to the driving computer at once and identify the window.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from core import input_blocked


LOGGER = logging.getLogger(__name__)
# One notice per driver and blocking window this often: each crossing back while the window stays
# bounces again, and says so again only after this.
NOTICE_SECONDS = 20.0
# A send-home already on its way is not sent again for every move still in flight. Well above the
# receiver's FORCED_END_SECONDS (1.0), since each send-home restarts that timer.
HOME_SECONDS = 2.5


class BlockedInputGuard:
    def __init__(self, *, driver: Callable[[], Optional[bytes]], caps_of: Callable[[bytes], object],
                 send: Callable[[bytes, dict], bool], send_home: Callable[[], bool],
                 admin_setting: Callable[[], bool] = lambda: False,
                 app_title: Callable[[object], str] = lambda blocker: blocker.process_name,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._driver = driver
        self._caps_of = caps_of
        self._send = send
        self._send_home = send_home
        self._admin_setting = admin_setting
        self._app_title = app_title
        self._clock = clock
        self._lock = threading.Lock()
        self._noticed = {}
        self._homed = {}

    def blocked(self, blocker, kind: str) -> bool:
        """Windows refused Beamer's input because of `blocker`, a foreground of `kind`. True when a
        driver was sent home."""
        if kind not in input_blocked.KINDS:
            return False
        peer = self._driver()
        if peer is None:
            return False
        now = self._clock()
        with self._lock:
            home = now - self._homed.get(peer, float("-inf")) >= HOME_SECONDS
            if not home:
                return False
            self._homed[peer] = now
            notice = now - self._noticed.get((peer, blocker.key), float("-inf")) >= NOTICE_SECONDS
            if notice:
                self._noticed[(peer, blocker.key)] = now
        if notice:
            try:
                self._notify(peer, blocker, kind)
            except Exception:
                LOGGER.exception("Could not notify the driver before returning input")
        sent = bool(self._send_home())
        LOGGER.warning("Windows blocks Beamer's input while %r (%s, %s) has the foreground; %s",
                       blocker.window_class, blocker.process_name or "unknown process", kind,
                       "sent the driver home" if sent else "no driver to send home")
        return sent

    def refused(self, peer, blocker, kind: str) -> None:
        if kind not in input_blocked.KINDS:
            return
        now = self._clock()
        with self._lock:
            if now - self._noticed.get((peer, blocker.key), float("-inf")) < NOTICE_SECONDS:
                return
            self._noticed[(peer, blocker.key)] = now
        self._notify(peer, blocker, kind)

    def cleared(self, peers) -> None:
        with self._lock:
            for peer in peers:
                self._homed.pop(peer, None)
        for peer in peers:
            if input_blocked.CAPABILITY in (self._caps_of(peer) or ()):
                self._send(peer, input_blocked.clear_message())

    def _notify(self, peer, blocker, kind) -> None:
        caps = self._caps_of(peer) or ()
        if input_blocked.CAPABILITY not in caps:
            LOGGER.info("The driver cannot show why its input came back (no %s)", input_blocked.CAPABILITY)
            return
        try:
            app = self._app_title(blocker) or blocker.process_name or ""
        except Exception:
            LOGGER.exception("Could not name the blocking app")
            app = blocker.process_name or ""
        try:
            admin = kind == "admin" and bool(self._admin_setting())
        except Exception:
            admin = False
        # Before the send-home, so the driver has the reason when its pointer arrives.
        if not self._send(peer, input_blocked.message(kind, app, admin_setting=admin)):
            LOGGER.info("Could not tell the driver why its input came back")


class ForegroundWatch:
    """During remote control in either direction, whether the foreground now outranks Beamer.

    With an elevated window in front, an unelevated Beamer's low-level mouse and keyboard
    hooks and its Raw Input sink received none of 44 events. SetCursorPos was refused.
    Nothing is swallowed or sent on, the shortcut is dead, the far pointer
    freezes and the hand moves this PC's blanked cursor. So the watch looks at the foreground on a
    timer, never from the hooks, which have gone quiet. One GetForegroundWindow a tick; the token is
    read only when the window changes."""

    def __init__(self, *, foreground_hwnd: Callable[[], int], read_blocker: Callable[[], object],
                 elevated: Callable[[], bool]) -> None:
        self._foreground_hwnd = foreground_hwnd
        self._read_blocker = read_blocker
        self._elevated = elevated
        self._hwnd = None
        self._found = None
        self.ordinary = 0

    def reset(self) -> None:
        self._hwnd = None
        self._found = None
        self.ordinary = 0

    def check(self):
        """(blocker, kind) while a proven blocker holds the foreground, else None."""
        hwnd = self._foreground_hwnd()
        if hwnd != self._hwnd:
            self._hwnd = hwnd
            self._found = None
            if hwnd:
                self._hwnd = None
                blocker = self._read_blocker()
                if blocker.hwnd != hwnd:
                    return None
                kind = blocker.blocking(receiver_elevated=self._elevated())
                if kind is not None or blocker.query_error is None:
                    self._hwnd = hwnd
                if kind is not None:
                    self._found = (blocker, kind)
                elif blocker.query_error is None:
                    self.ordinary = hwnd
        return self._found


def still_blocking(blocker, kind, *, current=None, elevated=None) -> bool:
    """The same window still holds the foreground and still keeps Beamer's input out."""
    if current is None:
        from input_blocker import foreground_blocker
        current = foreground_blocker()
    if elevated is None:
        from firewall_win import is_elevated
        elevated = is_elevated()
    return current.key == blocker.key and current.blocking(receiver_elevated=elevated) == kind


def foreground_blocks() -> bool:
    from firewall_win import is_elevated
    from input_blocker import foreground_blocker
    return foreground_blocker().blocking(receiver_elevated=is_elevated()) is not None


def app_title(blocker) -> str:
    """The blocking app's own description, "NVIDIA Container" rather than NVDisplay.Container.exe."""
    if not blocker.pid:
        return blocker.process_name
    try:
        from core.audio_windows import _process_app
        found = _process_app(blocker.pid)
    except Exception:
        LOGGER.debug("Could not read the blocking app's description", exc_info=True)
        return blocker.process_name
    return found[1] if found else blocker.process_name
