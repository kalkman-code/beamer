"""One isolated core copy for test_pair_stress; all desktop edges stay synthetic."""

import ctypes
import errno
import gc
import hashlib
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time
import traceback

from scripts.ui_audit.guarded_tests import protect_settings

protect_settings()

for _key, _suffix in (("HOME", "home"), ("USERPROFILE", "home"), ("APPDATA", "roaming"),
                      ("LOCALAPPDATA", "local"), ("TEMP", "temp"), ("TMP", "temp")):
    os.environ[_key] = str(Path(sys.argv[2]) / _suffix)

from core import clipboard, owner, protocol, receiver, return_edge
from core.file_transfer import FileTransfers
from core.link import OutboundLink
from core.tests.responder_harness import B, HERE, TOKENS, Machine, entry


CAPS = ["clipboard", "clipboard_image", "text", "files_v1", "files_v2",
        clipboard.CAPABILITY, "ping_rtt"]
DELTAS = {"left": (-40, 0), "right": (40, 0), "top": (0, -40), "bottom": (0, 40)}


def resources():
    gc.collect()
    result = {"threads": sorted(t.name for t in threading.enumerate())}
    if sys.platform == "win32":
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                    "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                    "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        process = kernel.GetCurrentProcess()
        handles = wintypes.DWORD()
        if not kernel.GetProcessHandleCount(process, ctypes.byref(handles)):
            raise ctypes.WinError(ctypes.get_last_error())
        memory = Counters()
        memory.cb = ctypes.sizeof(memory)
        get_memory = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        get_memory.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if not get_memory(process, ctypes.byref(memory), memory.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        result.update(handles=handles.value, private_bytes=memory.PrivateUsage,
                      working_set=memory.WorkingSetSize)
    return result


class Peer:
    def __init__(self, index, root):
        self.own, self.other = (HERE, B) if index == 0 else (B, HERE)
        self.peer = protocol.id_text(self.other)
        self.root = Path(root)
        self.lock = threading.RLock()
        self.owner = owner.Owner(protocol.id_text(self.own), time.monotonic)
        self.errors = []
        self.link = None
        self.bundle_hashes = {}
        self.applies = 0
        self.machine = Machine([entry(self.other, "Synthetic peer", token=TOKENS[B],
                                      host="127.0.0.1")], own=self.own, caps=CAPS,
                               away=lambda: self.owner.away)
        self.machine.clipboard.set_bundle = self.apply
        self.machine.clipboard.get_bundle = lambda **kwargs: {"representations": {}}
        self.files = FileTransfers(self.send, lambda: {
            "files_receive": True, "files_max_mib": 4,
            "files_destination": str(self.root / "received")})
        self.channel = clipboard.ClipboardChannel(self.send, lambda *args: True)
        self.machine.responder._callbacks["file"] = self.files.receive
        self.machine.responder._callbacks["link"] = self.incoming
        identity = lambda: {"id": self.own, "name": f"STRESS {index}", "platform": "windows",
                            "app": (Path(__file__).resolve().parents[2] / "VERSION").read_text().strip(),
                            "caps": CAPS, "port": self.machine.port or 0}
        self.machine.responder._identity = identity
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.machine.responder._prebound_listener = listener
        self.machine.start()
        self.identity = identity

    def apply(self, bundle):
        self.bundle_hashes = {mime: hashlib.sha256(raw).hexdigest()
                              for mime, raw in bundle["representations"].items()}
        self.applies += 1
        self.machine.clipboard.stamp += 1
        return True

    def send(self, peer, message):
        if self.link is not None and self.link.live():
            return self.link.post(message)
        return self.machine.responder.send(peer, message)

    def dial(self, address, timeout):
        if address != self.endpoint:
            raise OSError(errno.ECONNREFUSED, "STRESS forbids non-fixture endpoints")
        return socket.create_connection(address, timeout)

    def incoming(self, peer, up):
        if up:
            self.files.peer_up(peer, self.machine.responder.caps_of(peer) or ())
        else:
            self.files.peer_down(peer)

    def connected(self, link, fields):
        self.files.peer_up(self.other, fields["caps"])
        with self.lock:
            self.carry(self.owner.link_up(self.peer, fields["accepts"]))

    def changed(self, link, up, detail):
        if not up:
            self.files.peer_down(self.other)
            with self.lock:
                self.carry(self.owner.link_down(self.peer))

    def message(self, link, message):
        kind, data = message.get("type"), message.get("data", {})
        if kind == protocol.MSG_FILE:
            self.files.receive(self.other, message)
        elif kind == clipboard.MESSAGE:
            self.channel.receive(self.other, message)
        else:
            method = {protocol.MSG_ACCEPT: self.owner.accept,
                      protocol.MSG_REFUSE: self.owner.refuse,
                      protocol.MSG_SWITCH: self.owner.switch,
                      protocol.MSG_ACCEPTS: self.owner.accepts}.get(kind)
            if method:
                with self.lock:
                    self.carry(method(self.peer, data))

    def carry(self, actions):
        for action in actions:
            if isinstance(action, owner.Send):
                ok = (self.link.send_input(action.message)
                      if action.message["type"] in protocol.INPUT_TYPES else self.link.post(action.message))
                if not ok:
                    self.errors.append("Owner message refused by link")
            elif isinstance(action, (owner.Unreachable, owner.Drop)):
                self.errors.append(repr(action))
            # Clipboard cycles explicitly send rich bundles after the focus is accepted.

    def point(self, side, along=.5):
        rect = self.machine.desktop.monitors()[0]
        return {"left": (rect.x, int(rect.height * along)),
                "right": (rect.right, int(rect.height * along)),
                "top": (int(rect.width * along), rect.y),
                "bottom": (int(rect.width * along), rect.bottom)}[side]

    def command(self, command):
        op = command["op"]
        if op == "connect":
            self.machine.settings.data["peers"][0]["port"] = command["port"]
            self.endpoint = ("127.0.0.1", command["port"])
            self.link = OutboundLink(TOKENS[B], self.machine.book, self.identity,
                                     state=self.changed, up=self.connected, message=self.message,
                                     reconnect_seconds=.05, socket_factory=self.dial)
            self.link.start()
        elif op in ("go", "home", "cross", "move"):
            with self.lock:
                if op in ("go", "home"):
                    self.carry(self.owner.go(self.peer if op == "go" else None))
                elif op == "cross":
                    side = command["side"]
                    zone = {"peer": self.peer, "kind": "edge", "side": side}
                    models = receiver.zone_models([zone], self.machine.settings.data["peers"],
                                                  {self.other}, 120)
                    if len(models) != 1:
                        raise AssertionError("Source crossing zone was not armed")
                    for _ in range(16):
                        outcome = models[0][1].feed(self.machine.desktop.monitors(),
                                                   self.point(side, command["along"]), *DELTAS[side])
                        if outcome.action == return_edge.CROSS:
                            self.carry(self.owner.go(self.peer, outcome.edge, outcome.offset))
                            break
                    else:
                        raise AssertionError("Source crossing did not break through")
                else:
                    for _ in range(8):
                        self.carry(self.owner.input(protocol.mousemove_msg(*DELTAS[command["side"]])))
        elif op == "point":
            self.machine.desktop.cursor = self.point(command["side"], command["along"])
        elif op == "arm":
            self.machine.settings.data["peers"][0]["side"] = command["side"]
            self.machine.settings.data["zones"] = [
                {"peer": self.peer, "kind": "edge", "side": command["side"]}]
        elif op == "clipboard":
            reps = {mime: bytes.fromhex(raw) for mime, raw in command["reps"].items()}
            if not self.channel.send(self.other, {"representations": reps}, self.link.caps):
                raise AssertionError("Clipboard send refused")
        elif op == "offer":
            return self.files.offer(self.other, command["paths"])
        elif op == "accept":
            self.files.accept(command["id"])
        elif op == "clear":
            for values in (self.machine.events, self.machine.clipboard.set_calls,
                           self.machine.injector.calls, self.machine.injector.keys_us,
                           self.machine.desktop.placed, self.machine.statuses,
                           self.machine.owners, self.machine.arrivals, self.machine.pressures,
                           self.machine.links):
                values.clear()
        elif op == "sample":
            return resources()
        elif op == "status":
            with self.lock:
                self.carry(self.owner.tick())
                on = self.owner.on
            return {"on": on, "driven": self.machine.responder.owner is not None,
                    "cursor": list(self.machine.desktop.cursor), "arrivals": len(self.machine.arrivals),
                    "live": self.link is not None and self.link.live(),
                    "inbound": len(self.machine.responder.links()), "errors": self.errors,
                    "clipboard": self.channel.status(), "hashes": self.bundle_hashes,
                    "applies": self.applies, "files": self.files.snapshot(),
                    "records": {"states": len(self.files._states), "views": len(self.files._views),
                                "events": len(self.files._events),
                                "manifests": len(self.files._drag_manifests)},
                    "pending": self.link.pending() if self.link is not None else 0}
        elif op == "close":
            if self.link is not None:
                self.link.stop()
            self.machine.stop()
            self.channel.forget()
            self.files.close()
            deadline = time.monotonic() + 3
            while len(threading.enumerate()) > 1 and time.monotonic() < deadline:
                time.sleep(.01)
            return resources()
        else:
            raise ValueError(op)


def main():
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    peer = Peer(int(sys.argv[1]), sys.argv[2])
    threading.excepthook = lambda args: peer.errors.append(
        "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
    print(json.dumps({"ok": True, "value": {"port": peer.machine.port,
                                           "version": peer.identity()["app"]}}), flush=True)
    try:
        for line in sys.stdin:
            command = json.loads(line)
            try:
                value = peer.command(command)
                reply = {"ok": True, "value": value}
            except Exception:
                reply = {"ok": False, "error": traceback.format_exc()}
            print(json.dumps(reply), flush=True)
            if command["op"] == "close":
                break
    finally:
        peer.command({"op": "close"})


if __name__ == "__main__":
    main()
