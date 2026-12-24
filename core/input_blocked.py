"""The notice a driven machine sends its driver when Windows stops Beamer's input reaching it.

Windows drops every move, click and key an ordinary program injects while a window of a higher
integrity has the foreground: an app running as administrator, or a system window such as the
NVIDIA tray menu. The driven PC sends its driver home and this message says
why, so the person at the driver reads the cause and the way out instead of a dead pointer.
"""

from __future__ import annotations

from typing import Optional

from core.i18n import tr
from core.protocol import INPUT_BLOCKED_CAPABILITY as CAPABILITY


MESSAGE = "input_blocked"
# Who holds the foreground: a system-level window, or an app running as administrator.
KINDS = ("system", "admin")
CLEAR = "clear"
APP_LIMIT = 64


def message(kind: str, app: str = "", *, admin_setting: bool = False) -> dict:
    if kind not in KINDS:
        raise ValueError(f"not a blocking kind: {kind!r}")
    data = {"kind": kind, "app": _clean_app(app)}
    if kind == "admin" and admin_setting:
        data["admin_setting"] = True
    return {"type": MESSAGE, "data": data}


def clear_message() -> dict:
    return {"type": MESSAGE, "data": {"kind": CLEAR}}


def is_clear(payload) -> bool:
    return isinstance(payload, dict) and payload.get("type") == MESSAGE and payload.get("data") == {"kind": CLEAR}


def read(payload) -> Optional[dict]:
    if not isinstance(payload, dict) or payload.get("type") != MESSAGE:
        return None
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        return None
    app = data.get("app", "")
    if not isinstance(app, str) or len(app) > APP_LIMIT:
        return None
    admin_setting = data.get("admin_setting", False)
    if type(admin_setting) is not bool:
        return None
    return {"kind": data["kind"], "app": _clean_app(app), "admin_setting": admin_setting and data["kind"] == "admin"}


def text(read_message: dict, name: str) -> str:
    """The sentence the driver shows, naming the machine the pointer came back from."""
    app = read_message.get("app") or tr("A window")
    if read_message.get("kind") == "system":
        return tr("Your pointer came back from {name}. {app} on {name} is a system window that Beamer "
                  "cannot control. Close it with that computer's own mouse or keyboard. Esc closes a "
                  "menu.").format(name=name, app=app)
    if read_message.get("admin_setting"):
        return tr("Your pointer came back from {name}. Windows blocked input to an administrator window. "
                  "On {name}, choose Restart with admin in Readiness.").format(name=name)
    return tr("Your pointer came back from {name}. {app} on {name} runs as administrator, so Windows "
              "blocks Beamer. Close it with that computer's own mouse or keyboard. Esc closes a "
              "menu.").format(name=name, app=app)


def home_text(kind: str, app: str, *, admin_setting: bool = False) -> str:
    """The other direction: this PC drove another machine, and a window that outranks Beamer took
    the PC's own mouse and keyboard away from its hooks, so Beamer brought input home."""
    app = _clean_app(app) or tr("A window")
    if kind == "system":
        return tr("{app} is a system window and took this PC's mouse and keyboard, so Beamer brought them "
                  "back here. Close it, then cross again. Esc closes a menu.").format(app=app)
    if admin_setting:
        return tr("{app} runs as administrator and took this PC's mouse and keyboard, so Beamer brought them "
                  "back here. Close it, then cross again, or choose Restart with admin in Readiness.").format(app=app)
    return tr("{app} runs as administrator and took this PC's mouse and keyboard, so Beamer brought them "
              "back here. Close it, then cross again.").format(app=app)


class DriverNotices:
    """The driver's side: only the machine it is on, or last left, may say its pointer came back,
    and one peer at most this often, so a looping peer cannot fill the screen with notices."""

    interval = 10.0

    def __init__(self) -> None:
        self._shown = {}
        self._admin_offers = set()

    def allow(self, peer, visited, now: float, *, admin_offer: bool = False) -> bool:
        peer = _id(peer)
        if peer is None or peer != _id(visited):
            return False
        if admin_offer:
            if peer in self._admin_offers:
                return False
            self._admin_offers.add(peer)
            return True
        if now - self._shown.get(peer, float("-inf")) < self.interval:
            return False
        self._shown[peer] = now
        return True


def _id(peer):
    if isinstance(peer, (bytes, bytearray)):
        from core.protocol import id_text
        return id_text(bytes(peer))
    return peer if isinstance(peer, str) and peer else None


def _clean_app(app) -> str:
    if not isinstance(app, str):
        return ""
    app = "".join(ch for ch in app if ch.isprintable()).strip()
    if app.lower().endswith(".exe"):
        app = app[:-4]
    return app[:APP_LIMIT]
