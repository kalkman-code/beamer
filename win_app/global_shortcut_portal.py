"""Global shortcut session for Wayland desktops."""

import logging
import threading
from typing import Callable, Optional

import portal
from core.i18n import tr

LOGGER = logging.getLogger(__name__)

INTERFACE = "org.freedesktop.portal.GlobalShortcuts"
SHORTCUT_ID = "send-input"
PREFERRED_TRIGGER = "LOGO+SHIFT+b"
STOP_SECONDS = 0.5


class GlobalShortcut:
    def __init__(self, connect: Callable, on_activated: Callable[[], None], stopping: Callable[[], bool] = lambda: False) -> None:
        self._connect = connect
        self._on_activated = on_activated
        self._stopping = stopping
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._restart = False
        self._bus = None
        self._portal = None
        self._thread = None
        self.available: Optional[bool] = None
        self.refused = False
        self.trigger_description: Optional[str] = None
        self.session_handle: Optional[str] = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stop.is_set():
                    self._restart = True
                return
            self._stop.clear()
            self.refused = False
            self._thread = threading.Thread(target=self._run, name="Beamer-global-shortcut", daemon=True)
            try:
                self._thread.start()
            except (OSError, RuntimeError):
                self._thread = None
                self.available = False
                LOGGER.exception("The global shortcut portal session failed")

    def _is_stopping(self) -> bool:
        return self._stop.is_set() or self._stopping()

    def _set_trigger_description(self, shortcuts) -> None:
        for shortcut_id, details in shortcuts:
            if shortcut_id == SHORTCUT_ID:
                self.trigger_description = details.get("trigger_description")
                return

    def _run(self) -> None:
        while True:
            self._connection()
            with self._lock:
                if not self._restart:
                    if self._stop.is_set():
                        self._thread = None
                    return
                self._restart = False
                self._stop.clear()
                self.refused = False

    def _connection(self) -> None:
        try:
            bus = self._connect()
            with self._lock:
                self._bus = bus
            if self._is_stopping():
                return
            self._portal = portal.Portal(bus, self._is_stopping)
            version = self._portal.version(INTERFACE)
            self.available = version > 0
            if not self.available:
                LOGGER.info("The desktop does not provide the GlobalShortcuts portal")
                return
            for _attempt in range(2):
                self._serve()
                if self._is_stopping():
                    return
                self.session_handle = None
                self.trigger_description = None
                LOGGER.info("The desktop closed Beamer's global shortcut session")
            self.available = False
        except portal.Refused:
            self.refused = True
            LOGGER.info("The desktop declined Beamer's global shortcut")
        except Exception:
            if not self._is_stopping():
                self.available = False
                LOGGER.exception("The global shortcut portal session failed")
        finally:
            self._close_session()
            with self._lock:
                bus, self._bus = self._bus, None
                self._portal = self.session_handle = self.trigger_description = None
            if bus is not None:
                bus.close()

    def _close_session(self) -> None:
        if self.session_handle is None or not self._is_stopping():
            return
        try:
            self._portal.call(portal.SESSION, "Close", path=self.session_handle)
        except portal.PortalError:
            pass
        except Exception:
            LOGGER.debug("The global shortcut session was already gone", exc_info=True)

    def _serve(self) -> None:
        results = self._portal.request(INTERFACE, "CreateSession", "a{sv}", lambda token: ({
            "handle_token": ("s", token),
            "session_handle_token": ("s", self._portal.token()),
        },))
        self.session_handle = results["session_handle"]
        try:
            bound = self._portal.request(INTERFACE, "BindShortcuts", "oa(sa{sv})sa{sv}", lambda token: (
                self.session_handle,
                [(SHORTCUT_ID, {
                    "description": ("s", tr('Send input to another computer')),
                    "preferred_trigger": ("s", PREFERRED_TRIGGER),
                })],
                "",
                {"handle_token": ("s", token)},
            ), session=self.session_handle)
        except portal.SessionClosed:
            return
        self._set_trigger_description(bound.get("shortcuts", []))
        while not self._is_stopping():
            for path, interface, member, body in self._portal.signals(timeout=0.1):
                if self._is_stopping():
                    return
                if interface == portal.SESSION and member == "Closed" and path == self.session_handle:
                    return
                if interface != INTERFACE or not body or body[0] != self.session_handle:
                    continue
                if member == "Activated" and len(body) > 1 and body[1] == SHORTCUT_ID:
                    try:
                        self._on_activated()
                    except Exception:
                        LOGGER.exception("The global shortcut callback failed")
                elif member == "ShortcutsChanged" and len(body) > 1:
                    self._set_trigger_description(body[1])

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._restart = False
            thread, bus = self._thread, self._bus
        if thread is None or thread is threading.current_thread():
            return
        thread.join(timeout=STOP_SECONDS)
        if thread.is_alive() and bus is not None:
            abort = getattr(bus, "abort", None)
            if abort is not None:
                abort()
            thread.join(timeout=STOP_SECONDS)
