"""Fail-closed state for the local macOS login and screen-lock session."""

import hashlib
import os


SCREEN_LOCKED = "com.apple.screenIsLocked"
SCREEN_UNLOCKED = "com.apple.screenIsUnlocked"


class HeadlessSessionState:
    """Track screen-lock notifications without inferring unlock from login state."""

    def __init__(self, *, read_session, subscribe, on_locked=None):
        if not callable(read_session) or not callable(subscribe):
            raise TypeError("read_session and subscribe must be callable")
        self._read_session = read_session
        self._subscribe = subscribe
        self._on_locked = on_locked if callable(on_locked) else lambda _reason: None
        self._remove_observers = None
        self._active = False
        self._uid = 0
        self._session_key = ""
        self._session_id = ""
        self._unlocked = False

    def start(self):
        if self._remove_observers is not None:
            return
        self._remove_observers = self._subscribe(self._notification)
        self._refresh_session()

    def stop(self):
        remove, self._remove_observers = self._remove_observers, None
        if callable(remove):
            remove()
        self._set_locked("observer_stopped")

    def context(self, *, paused=False):
        self._refresh_session()
        return {
            "logged_in": self._active,
            "unlocked": self._active and self._unlocked,
            "paused": bool(paused),
            "session_id": self._session_id if self._active else "",
        }

    def _refresh_session(self):
        try:
            current = self._read_session()
        except Exception:
            current = None
        active = bool(isinstance(current, dict) and current.get("active") is True
                      and type(current.get("uid")) is int and current["uid"] > 0
                      and isinstance(current.get("session_id"), str) and current["session_id"])
        uid = current["uid"] if active else 0
        session_key = current["session_id"] if active else ""
        if not active or (self._active and (uid != self._uid or session_key != self._session_key)):
            self._set_locked("session_changed")
        self._active = active
        self._uid = uid
        self._session_key = session_key
        self._session_id = hashlib.sha256(session_key.encode("utf-8")).digest()[:16].hex() if active else ""

    def _notification(self, event):
        if event in ("screen_locked", "screens_sleep", "session_changed"):
            self._set_locked(event)
        elif event == "screen_unlocked":
            self._refresh_session()
            self._unlocked = self._active

    def _set_locked(self, reason):
        was_unlocked = self._unlocked
        self._unlocked = False
        if was_unlocked:
            try:
                self._on_locked(reason)
            except Exception:
                pass


class MacHeadlessSessionState(HeadlessSessionState):
    """Observe WindowServer login state and the system screen-lock notifications."""

    def __init__(self, on_locked=None):
        import AppKit
        import Foundation
        import Quartz

        self._appkit = AppKit
        self._foundation = Foundation
        self._quartz = Quartz
        self._observer_tokens = []
        self._distributed_observer = None
        super().__init__(read_session=self._read_mac_session, subscribe=self._subscribe_mac,
                         on_locked=on_locked)

    def _read_mac_session(self):
        try:
            session = self._quartz.CGSessionCopyCurrentDictionary()
        except Exception:
            session = None
        uid = session.get(getattr(self._quartz, "kCGSessionUserIDKey", "kCGSSessionUserIDKey")) if hasattr(session, "get") else None
        active = (hasattr(session, "get") and bool(session.get(getattr(self._quartz, "kCGSessionLoginDoneKey", "kCGSessionLoginDoneKey")))
                  and bool(session.get(getattr(self._quartz, "kCGSessionOnConsoleKey", "kCGSSessionOnConsoleKey")))
                  and not bool(session.get("CGSSessionScreenIsLocked", False))
                  and isinstance(uid, int) and not isinstance(uid, bool) and uid > 0)
        if not active:
            return {"active": False}
        return {"active": True, "uid": int(uid), "session_id": f"{int(uid)}:{os.getsid(os.getpid())}"}

    def _subscribe_mac(self, callback):
        appkit = self._appkit
        foundation = self._foundation
        distributed = appkit.NSDistributedNotificationCenter.defaultCenter()
        workspace = appkit.NSWorkspace.sharedWorkspace().notificationCenter()
        observer = _ScreenLockObserver.alloc().init()
        observer.callback = callback
        self._distributed_observer = observer
        suspension = foundation.NSNotificationSuspensionBehaviorDeliverImmediately
        distributed.addObserver_selector_name_object_suspensionBehavior_(
            observer, "screenLocked:", SCREEN_LOCKED, None, suspension)
        distributed.addObserver_selector_name_object_suspensionBehavior_(
            observer, "screenUnlocked:", SCREEN_UNLOCKED, None, suspension)
        registrations = (
            ("NSWorkspaceSessionDidResignActiveNotification", "session_changed"),
            ("NSWorkspaceSessionDidBecomeActiveNotification", "session_changed"),
            ("NSWorkspaceScreensDidSleepNotification", "screens_sleep"),
        )
        for name, event in registrations:
            token = workspace.addObserverForName_object_queue_usingBlock_(
                name, None, None, lambda _notification, event=event: callback(event))
            self._observer_tokens.append((workspace, token))

        def remove():
            tokens, self._observer_tokens = self._observer_tokens, []
            for centre, token in tokens:
                centre.removeObserver_(token)
            distributed.removeObserver_name_object_(observer, None, None)
            self._distributed_observer = None

        return remove


try:
    import Foundation
except ImportError:  # pragma: no cover - non-Mac test hosts
    Foundation = None
else:
    class _ScreenLockObserver(Foundation.NSObject):
        def screenLocked_(self, _notification):
            self.callback("screen_locked")

        def screenUnlocked_(self, _notification):
            self.callback("screen_unlocked")
