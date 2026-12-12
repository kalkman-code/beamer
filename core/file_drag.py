"""Native drag lifetime, independent of the GUI and the file worker.

A drag is a copy. Letting go over this machine is consent: for a manifest with
files, the first promise read, which only this machine's own native drop triggers, accepts a
drag-originated offer from the peer that began this drag. A successful native drop of a nonempty
directory-only manifest accepts automatically because it has no content stream. Every other offer
waits for Accept. Promises wait off the GUI thread for verified completion.

A drag also comes home: the machine being driven carries a file dragged under its owner's
press back when that owner takes its input home. Its begin is taken by a receiver that is not
driven by it, only when that owner's `came_home` says it just left that peer holding the button.
The receiver's own release is the drop, so the source never sees one.
"""
from pathlib import Path
from collections import deque
import logging
import threading
import time

from . import protocol
from .file_transfer import TERMINAL

# files_v2 is the sliding-window transport, a speed, not a drag feature: the drag rides the offer
# in either mode. Requiring it let the 16-cap budget switch the drag off.
CAPABILITIES = frozenset(protocol.FILE_DRAG_REQUIRED)
# A target that takes the drop reads the promise at once (Explorer does so inside Drop); one that
# never reads would otherwise hold this machine's drag session, and the peer's, for good.
DROP_UNREAD_S = 15
LOGGER = logging.getLogger("Beamer.file_drag")


class FileDrag:
    def __init__(self, files, send, caps, owner, native, clock=time.monotonic, source_ready=lambda peer: True,
                 came_home=lambda peer: False, source_context=None, on_activity=lambda: None):
        self.files, self.send, self.caps = files, send, caps
        self.on_activity = on_activity
        self.owner, self.native, self.clock = owner, native, clock
        self.source_ready, self.came_home = source_ready, came_home
        self.source_context = source_context
        self._lock = threading.RLock()
        self._session = None
        self._closed = False
        self._seen = deque(maxlen=64)

    def capable(self, peer):
        return bool(peer and CAPABILITIES.issubset(self.caps(peer)))

    def _ready(self, session):
        # Home: the owner must have let go first, so its begin finds it at home.
        return self.owner() != session["peer"] if session["home"] else self.source_ready(session["peer"])

    def active(self):
        with self._lock:
            return self._session is not None

    def begin(self, peer, paths, home=False):
        self.on_activity()
        with self._lock:
            current = self._session
            reason = ("closed" if self._closed else "busy" if current else
                      "capability" if not self.capable(peer) else "empty" if not paths else None)
            if reason is not None:
                LOGGER.info("source begin refused id=%s direction=send phase=%s reason=%s",
                            current["id"] if current else "-", current["phase"] if current else "idle", reason)
                return False
            options = {"source_context": self.source_context} if self.source_context is not None else {}
            ident = self.files.offer(peer, paths, drag=True, **options)
            self._seen.append((peer, ident))
            session = dict(id=ident, peer=peer, direction="send", home=home, since=self.clock(),
                           cancelled=threading.Event())
            ready = self._ready(session)
            session["phase"] = "preparing" if ready else "focusing"
            self._session = session
            LOGGER.info("source begin id=%s direction=send phase=%s%s", ident, session["phase"], " home" if home else "")
            if ready and not self.send(peer, protocol.file_drag_msg("begin", ident)):
                self._cancel_locked("begin_send_failed")
                return False
            return True

    def receive(self, peer, message):
        self.on_activity()
        data = protocol.read_file_drag(message)
        if data is None:
            return
        if not self.capable(peer):
            if data["kind"] == "begin":
                LOGGER.info("incoming begin refused id=%s direction=receive phase=idle reason=capability", data["id"])
            return
        with self._lock:
            if self._closed:
                if data["kind"] == "begin":
                    LOGGER.info("incoming begin refused id=%s direction=receive phase=closed reason=closed", data["id"])
                return
            current = self._session
            ident, kind = data["id"], data["kind"]
            if kind == "begin":
                if current or (peer, ident) in self._seen:
                    reason = "busy" if current else "duplicate"
                    LOGGER.info("incoming begin refused id=%s direction=receive phase=%s reason=%s",
                                ident, current["phase"] if current else "idle", reason)
                    return
                home = self.owner() != peer
                if home and not self.came_home(peer):
                    LOGGER.info("incoming begin refused id=%s direction=receive phase=idle reason=owner_mismatch", ident)
                    self.send(peer, protocol.file_drag_msg("cancel", ident))
                    return
                self._seen.append((peer, ident))
                self._session = dict(id=ident, peer=peer, direction="receive", phase="preparing", home=home,
                                     since=self.clock(), cancelled=threading.Event())
                LOGGER.info("incoming begin id=%s direction=receive phase=preparing%s", ident, " home" if home else "")
            elif current and (current["id"], current["peer"]) == (ident, peer):
                if kind == "cancel":
                    self._cancel_locked("remote_cancel", notify=False)
                elif kind == "ready" and current["direction"] == "send" and current["phase"] == "preparing":
                    current["phase"] = "dragging"
                    LOGGER.info("source ready id=%s direction=send phase=dragging", ident)
                elif kind == "drop" and current["direction"] == "send" and (
                        current["phase"] == "released" or current["home"] and current["phase"] == "dragging"):
                    current["phase"] = "dropped"
                    if current["home"]:
                        self.files.commit_drag(peer, ident)
                    LOGGER.info("source drop acknowledged id=%s direction=send phase=dropped", ident)

    def tick(self):
        """Called on the native UI thread; never waits for disk or network."""
        with self._lock:
            current = self._session
            if current is None:
                return
            row = self._row(current["id"])
            if row and (row["peer"] != current["peer"].hex() or row["direction"] != current["direction"]):
                self._cancel_locked("transfer_mismatch")
                return
            reason = ("capability_lost" if not self.capable(current["peer"])
                      else "transfer_terminal" if row.get("state") in TERMINAL - {"complete"}
                      else "timeout" if current["phase"] in ("focusing", "preparing", "starting")
                      and self.clock() - current["since"] > 30
                      else "drop_timeout" if current["phase"] == "released"
                      and self.clock() - current["since"] > 5
                      else "drop_unread" if current["direction"] == "receive" and current["phase"] == "dropped"
                      and not current.get("read") and self.clock() - current["since"] > DROP_UNREAD_S
                      else None)
            if reason is not None:
                self._cancel_locked(reason)
                return
            if current["phase"] == "focusing" and self._ready(current):
                current["phase"] = "preparing"
                if not self.send(current["peer"], protocol.file_drag_msg("begin", current["id"])):
                    self._cancel_locked("begin_send_failed")
                return
            if (current["direction"] == "receive" and current["phase"] != "dropped" and not current["home"]
                    and self.owner() != current["peer"]):
                self._cancel_locked("owner_changed")
                return
            if current["phase"] == "dropped" and row.get("state") == "complete":
                self._session = None
                return
            if current["direction"] == "receive" and current["phase"] == "preparing":
                manifest = self.files.drag_manifest(current["id"])
                if not manifest or row.get("state") not in ("offered", "transferring", "complete"):
                    return
                current["phase"] = "starting"
                ident = current["id"]
                LOGGER.info("native start requested id=%s direction=receive phase=starting", ident)
                try:
                    self.native.start(ident, manifest, current["cancelled"],
                                      lambda: self.started(ident),
                                      lambda dropped: self.ended(ident, dropped),
                                      lambda path: self.wait_file(ident, path, current))
                except Exception:
                    LOGGER.exception("native start failed id=%s direction=receive phase=starting", ident)
                    self._cancel_locked("native_start_failed")

    def started(self, ident):
        with self._lock:
            current = self._session
            if current and current["id"] == ident and current["phase"] == "starting":
                current["phase"] = "dragging"
                LOGGER.info("native ready id=%s direction=receive phase=dragging", ident)
                if not self.send(current["peer"], protocol.file_drag_msg("ready", ident)):
                    self._cancel_locked("ready_send_failed")

    def ended(self, ident, dropped):
        """Finish a native drop; only successful directories-only drops need no promise read."""
        with self._lock:
            current = self._session
            if current is None or current["id"] != ident:
                return
            if dropped and current["phase"] == "dropped":
                return
            if not dropped or current["phase"] not in ("starting", "dragging"):
                self._cancel_locked("native_drop_failed" if not dropped else "native_drop_unexpected_phase")
                return
            current.update(phase="dropped", since=self.clock())
            manifest = self.files.drag_manifest(ident)
            if manifest and all(entry.get("kind") == "dir" for entry in manifest):
                current["read"] = True
                self.files.accept_drop(current["peer"], ident)
            self.files.notify_drop(current["peer"], ident)
            LOGGER.info("native drop id=%s direction=receive phase=dropped", ident)
            if not self.send(current["peer"], protocol.file_drag_msg("drop", ident)):
                LOGGER.info("drop acknowledgement send failed id=%s direction=receive phase=dropped", ident)

    def source_input(self, message):
        with self._lock:
            current = self._session
            if current is None or current["direction"] != "send":
                return
            data = message.get("data", {})
            if message.get("type") == "keydown" and data.get("key") == "esc":
                self._cancel_locked("escape")
            elif message.get("type") == "mouseup" and data.get("button") == "left":
                if current["phase"] in ("focusing", "preparing"):
                    self._cancel_locked("released_before_ready")
                elif current["phase"] == "dragging":
                    current.update(phase="released", since=self.clock())
                    self.files.commit_drag(current["peer"], current["id"])
                    LOGGER.info("source released id=%s direction=send phase=released", current["id"])

    def source_home(self):
        with self._lock:
            if self._session and self._session["direction"] == "send" and self._session["phase"] not in ("released", "dropped"):
                self._cancel_locked("returned_home")

    def peer_down(self, peer):
        with self._lock:
            if self._session and self._session["peer"] == peer:
                self._cancel_locked("peer_disconnected", notify=False)

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel_locked("closed")

    def _cancel_locked(self, reason, notify=True):
        current, self._session = self._session, None
        if current is None:
            return
        LOGGER.info("cancel id=%s direction=%s phase=%s reason=%s",
                    current["id"], current["direction"], current["phase"], reason)
        current["cancelled"].set()
        self.files.cancel_drag(current["peer"], current["id"])
        if notify:
            self.send(current["peer"], protocol.file_drag_msg("cancel", current["id"]))

    def _row(self, ident):
        return next((row for row in self.files.snapshot() if row["id"] == ident), {})

    def wait_file(self, ident, relative, session):
        """Native promise worker only. Never disclose a partial or unverified payload."""
        entries = {entry["path"] for entry in self.files.drag_manifest(ident)}
        if relative not in entries:
            raise ValueError("The promised file is not in the validated manifest")
        # The row stays offered while the destination is prepared, so a read is what disarms drop_unread.
        session["read"] = True
        deadline = self.clock() + 600
        received = 0
        accepted = False
        while not session["cancelled"].is_set():
            if not accepted:
                # A target may read while still hovering: consent waits for the release itself.
                with self._lock:
                    if (session is self._session and session["id"] == ident and session["direction"] == "receive"
                            and session["phase"] == "dropped"):
                        self.files.accept_drop(session["peer"], ident)
                        accepted = True
            row = self._row(ident)
            if row.get("state") == "complete":
                return Path(row["path"]).joinpath(*relative.split("/"))
            if row.get("done", 0) > received:
                received = row["done"]
                deadline = self.clock() + 600
            if row.get("state") in TERMINAL or self.clock() >= deadline:
                break
            session["cancelled"].wait(.05)
        raise OSError("The file transfer was cancelled, refused or timed out")
