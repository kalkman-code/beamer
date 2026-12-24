from dataclasses import dataclass
import threading

from . import feature_flags, protocol, secure_approval as approval, secure_approval_text as wording
from .i18n import tr
from .secure_grants import Pair
from .secure_key_store import DriverStore


APPROVE, REMOVE, MATCH, LEAVE = "approve", "remove", "match", "leave"


def offered(entry):
    return (feature_flags.SECURE_DESKTOP_SERVICE_ENABLED is True and isinstance(entry, dict)
            and entry.get("platform") == "windows" and entry.get("send") is True
            and entry.get("in_use", True) is True and bool(entry.get("host")) and protocol.linkable(entry))


def _held_pair(identity, entry):
    return Pair.at_driver(identity, {**entry, "send": True, "in_use": True})


def forget(identity, entry, store=None):
    try:
        (store or DriverStore()).forget(_held_pair(identity, entry))
        return True
    except Exception:
        return False


def forget_later(identity, entry, store=None):
    if entry.get("platform") != "windows":
        return None
    worker = threading.Thread(target=forget, args=(identity, dict(entry), store),
                              name="Beamer-secure-forget", daemon=True)
    worker.start()
    return worker


@dataclass(frozen=True)
class Screen:
    text: str
    digits: str
    actions: tuple


class DriverApprovalScreen:
    def __init__(self, identity, entry, name, *, store=None, side=approval.DriverSide):
        self.name = name
        self._pair = Pair.at_driver(identity, entry)
        self._host = entry["host"]
        self._store = store or DriverStore()
        self._make = side
        self._side = None
        self._held = None
        self._notice = ""
        self.closed = False
        self._work(self._look)

    def _work(self, task):
        self._worker = threading.Thread(target=task, name="Beamer-secure-status", daemon=True)
        self._worker.start()

    def _look(self):
        try:
            self._held = self._store.load(self._pair) is not None
        except OSError:
            self._held = OSError

    def _remove(self):
        try:
            self._store.forget(self._pair)
        except OSError:
            self._held = OSError
        else:
            self._held = False
            self._notice = tr("Permission removed on this computer. Remove it in Readiness on {name} too.").format(name=self.name)

    def screen(self):
        if self._side is not None:
            view = self._side.view()
            text = wording.on_driver(view, self.name)
            if view.state == approval.COMPARE:
                return Screen(text, wording.digits(view), ((MATCH, tr("Numbers match")), (LEAVE, tr("Numbers differ"))))
            ended = view.state in (approval.DONE, approval.FAILED)
            return Screen(text, wording.digits(view), ((LEAVE, tr("Close") if ended else tr("Cancel")),))
        if self._worker.is_alive():
            return Screen(tr("Checking"), "", ((LEAVE, tr("Close")),))
        if self._held is OSError:
            return Screen(tr("The key store on this computer is locked or unavailable. Unlock it, then approve again."),
                          "", ((LEAVE, tr("Close")),))
        if self._held:
            return Screen(tr("This computer can control permission prompts and the lock screen on {name}.").format(name=self.name),
                          "", ((APPROVE, tr("Renew permission")), (REMOVE, tr("Remove permission")), (LEAVE, tr("Close"))))
        return Screen(self._notice or tr("This computer is not approved for secure input on {name}.").format(name=self.name),
                      "", ((APPROVE, tr("Approve secure input")), (LEAVE, tr("Close"))))

    def act(self, action, shown):
        if action not in dict(shown.actions) or shown != self.screen():
            return
        if action == LEAVE:
            self.close()
        elif action == APPROVE:
            self._notice = ""
            self._side = self._make(self._pair, self._host, self._store)
            self._side.start()
        elif action == REMOVE:
            self._work(self._remove)
        elif action == MATCH:
            self._side.approve(self._side.view())

    def close(self):
        self.closed = True
        if self._side is not None:
            self._side.cancel()
