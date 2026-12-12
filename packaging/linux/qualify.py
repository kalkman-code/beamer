"""Private-build runtime hook: normal app startup plus loopback scripted pairing.

This hook is omitted from ordinary builds. Private source-package launchers run
it with their selected interpreter. Every persistent write stays in a marked HOME.
"""

import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time


def install():
    raw = os.environ.get("BEAMER_LINUX_QUALIFICATION_OUTPUT")
    if not raw:
        return
    home = Path.home().resolve()
    output = Path(raw).resolve()
    if (not output.is_relative_to(home)
            or (home / ".beamer-linux-package-fixture").read_text() != "synthetic-package-test\n"
            or os.environ.get("QT_QPA_PLATFORM") != "offscreen"):
        raise ValueError("Package qualification requires an isolated marked HOME and offscreen Qt")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    original_exec = QApplication.exec
    result = {"passed": False, "startup": False, "pairing": False}
    deadline = time.monotonic() + 40
    worker = []

    def exchange(window):
        try:
            from core import pairing, protocol
            service = window.pairing
            code = service.begin_pairing()
            peer = bytes(range(17, 33))
            def read_frame(sock):
                def take(size):
                    data = b""
                    while len(data) < size:
                        chunk = sock.recv(size - len(data))
                        if not chunk:
                            raise OSError("Pairing peer closed")
                        data += chunk
                    return data
                size = struct.unpack(">I", take(4))[0]
                if not 0 < size <= 65536:
                    raise ValueError("Unbounded pairing frame")
                return pairing.decode(take(size))
            def send_frame(sock, message):
                data = pairing.encode(message)
                sock.sendall(struct.pack(">I", len(data)) + data)
            with socket.create_connection(("127.0.0.1", service.tcp_port), timeout=5) as sock:
                sock.settimeout(5)
                beacon = read_frame(sock)
                client = pairing.PairingClient(beacon["pair"], code, "Synthetic package peer", peer,
                                               version=3, platform="macos", port=24820)
                send_frame(sock, client.start())
                send_frame(sock, client.accept(read_frame(sock)))
                token = client.finish(read_frame(sock))
            entries = window.book.peers()
            result["pairing"] = any(entry.get("id") == protocol.id_text(peer)
                                    and entry.get("token") == token for entry in entries)
            result["peerCount"] = len(entries)
        except Exception as error:
            # Do not print parser/input exception text or pairing material.
            result["errorType"] = type(error).__name__

    def poll():
        app = QApplication.instance()
        windows = [window for window in app.topLevelWidgets()
                   if type(window).__name__ == "WindowsApplication"]
        if windows and not worker and getattr(windows[0], "pairing", None) is not None:
            window = windows[0]
            result["startup"] = True
            result["platform"] = app.platformName()
            worker.append(threading.Thread(target=exchange, args=(window,), name="package-scripted-peer"))
            worker[0].start()
        finished = worker and not worker[0].is_alive()
        if finished or time.monotonic() >= deadline:
            result["passed"] = bool(finished and result["startup"] and result["pairing"])
            output.write_text(json.dumps(result, indent=2) + "\n")
            app.quit()
        else:
            QTimer.singleShot(100, poll)

    def event_loop():
        QTimer.singleShot(100, poll)
        original_exec()
        if worker:
            worker[0].join(timeout=6)
        return 0 if result["passed"] and not (worker and worker[0].is_alive()) else 1

    QApplication.exec = staticmethod(event_loop)


install()
