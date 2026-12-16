"""Production desktop sockets with an isolated peer book and recording OS boundary.

The loopback HTTP controller is for simulator/emulator tests only. It never reads
installed Beamer settings or injects input into the user's desktop.
"""

import argparse
import json
import os
import queue
import signal
import socket
import sys
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--desktop-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--control-port", type=int, default=47861)
    parser.add_argument("--phone-host", default="127.0.0.1")
    parser.add_argument("--platform", choices=("macos", "windows", "linux"), default="windows")
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--file-root", type=Path)
    # Fixed ports let a phone on another machine reach this one through an SSH loopback tunnel.
    parser.add_argument("--link-port", type=int, default=0)
    parser.add_argument("--pair-port", type=int, default=0)
    args = parser.parse_args()
    source_head = subprocess.check_output(["git", "-C", str(args.desktop_root), "rev-parse", "HEAD"], text=True).strip()
    version = (args.desktop_root / "VERSION").read_text().strip()
    if args.legacy and version != "1.5.5":
        parser.error("--legacy requires an actual desktop 1.5.5 source tree")
    sys.path.insert(0, str(args.desktop_root.resolve()))

    # Opt only this isolated phone test process into the invited build.
    if not args.legacy:
        from core import feature_flags
        feature_flags.PHONE_FEATURES = True
        feature_flags.PAIRING_QR_VISIBLE = True

    from core import protocol, receiver
    from core.pairing import PairingService
    from core.tests.responder_harness import FakeClipboard, FakeDesktop, FakeInjector, Settings, ident, wait_for

    own = ident(211)
    settings = Settings([], own=own)
    injector = FakeInjector()
    inbox = queue.Queue()
    files = None
    caps = ["clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings"]
    if not args.legacy:
        from core.desktop_context import DesktopContextFeed
        from core import phone_layout
        caps += ["phone_layout_v1", "desktop_context_v1"]
        if args.file_root:
            caps += ["files_v1", "files_v2"]

    class LoopbackResponder(receiver.LinkResponder):
        def _bind(self, port, stop_event):
            return socket.create_server(("127.0.0.1", port))

    extra = {} if args.legacy else {
        "phone_layout_callback": lambda peer, message: inbox.put((protocol.id_text(peer), message))}
    if args.file_root and not args.legacy:
        extra.update(file_callback=lambda peer, message: files.receive(peer, message),
                     link_callback=lambda peer, up: files.link(peer, responder.caps_of(peer) or [] if up else None))
    responder = LoopbackResponder(
        receiver.PeerBook(settings.load, settings.save),
        lambda: dict(id=own, name="E2E desktop", platform=args.platform, port=responder.listening_port,
                     app=version, caps=caps),
        status_callback=lambda *_: None, injector=injector, desktop=FakeDesktop(), clipboard=FakeClipboard(), **extra)
    responder.start(args.link_port)
    if not wait_for(lambda: responder.listening_port is not None):
        raise RuntimeError("Desktop responder did not listen")
    link_port = responder.listening_port

    def store(peer, replaces):
        settings.data["peers"] = [p for p in settings.data["peers"] if p["id"] != peer["id"]]
        settings.data["peers"].append(dict(peer))

    pairing = PairingService("E2E desktop", own, args.platform, lambda: link_port,
                             lambda: settings.data["peers"], store, bind_port=0, tcp_port=args.pair_port,
                             announce_to=("127.0.0.1", 0), tcp_bind="127.0.0.1")

    def peers():
        result = []
        for peer in settings.data["peers"]:
            peer_id = protocol.read_id(peer["id"])
            result.append({k: peer[k] for k in ("id", "name", "platform", "port")} | {
                "connected": peer_id in responder.links(), "caps": sorted(responder.caps_of(peer_id) or [])})
        return result

    if args.file_root and not args.legacy:
        from tools.e2e.files import FileHarness
        files = FileHarness(args.file_root, responder.send, peers, protocol.read_id)

    class Context:
        def snapshot(self, **_):
            return dict(app=dict(id="e2e.editor", name="E2E Editor", window_title="E2E document"),
                        audio=dict(volume=0.5, muted=False),
                        media=dict(app_id="e2e.player", title="E2E song", artist="E2E artist", state="playing"),
                        presentation=dict(app_id="e2e.slides", slide=2, total=8, notes="E2E notes"))

    feed = None if args.legacy else DesktopContextFeed(responder, Context())

    def pump():
        while not inbox.empty():
            peer, message = inbox.get_nowait()
            if not args.legacy:
                phone_layout.handle_legacy_message(peer, message)
        if feed:
            feed.poll()

    class Control(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Pair codes and QR secrets must never reach the transcript or logs.

        def reply(self, value, status=200):
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            pump()
            path = urlsplit(self.path)
            if path.path == "/state":
                self.reply(dict(pid=os.getpid(), source_head=source_head, version=version, platform=args.platform, events=injector.seen(),
                                owner=protocol.id_text(responder.owner) if responder.owner else None,
                                peers=peers(), mobile=None,
                                files=files.snapshot() if files else [],
                                legacy=args.legacy))
            elif path.path == "/pair":
                query = parse_qs(path.query)
                if query.get("method", ["code"])[0] not in {"code", "qr"}:
                    return self.reply({"error": "Unknown pairing method"}, 400)
                # keep=1 leaves the trusted phones in place, as a second code on the Mobile tab does.
                if query.get("keep", ["0"])[0] != "1":
                    if files:
                        for peer in settings.data["peers"]:
                            files.transfers.forget_peer(protocol.read_id(peer["id"]))
                    settings.data["peers"] = []
                    responder.peers_changed()
                pairing.cancel_pairing()
                code = pairing.begin_pairing()
                # pocket_qr is the exact text the Mobile tab draws (mac_app/mobile_onboarding.py).
                self.reply(dict(host=args.phone_host, port=pairing.tcp_port, code=code,
                                qr=pairing.qr_text(args.phone_host), desktop_id=protocol.id_text(own),
                                pocket_qr={} if args.legacy else pairing.pocket_qr_texts(args.phone_host),
                                link_port=link_port, legacy=args.legacy))
            else:
                self.reply({"error": "Unknown endpoint"}, 404)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 65536:
                    return self.reply({"error": "Request too large"}, 413)
                body = json.loads(self.rfile.read(length) or b"{}")
                pump()
                if self.path == "/files/offer" and files:
                    return self.reply(files.offer(body))
                elif self.path == "/files/cancel" and files:
                    files.transfers.cancel(body['id'])
                elif self.path == "/files/resume" and files:
                    files.transfers.resume(body['id'])
                elif self.path == "/files/release" and files:
                    files.release(body['id'])
                elif self.path == "/pair/cancel":
                    pairing.cancel_pairing()
                elif self.path == "/untrust" and not args.legacy:
                    # The Machines page's Remove: settings_store.remove_peer, then peers_changed.
                    # Its group_runtime.forget_pair step is left out: no runtime here, and its
                    # blocked set has no caller on the link path, so it cannot stop a re-pair.
                    from core import peerlist
                    for peer in [p for p in settings.data["peers"] if p["id"] == body["id"]]:
                        if files:
                            files.transfers.forget_peer(protocol.read_id(peer["id"]))
                        if peerlist.remove_peer(settings.data, peer["token"]) is None:
                            raise KeyError("id")
                    responder.peers_changed()
                elif self.path == "/reset":
                    with injector._lock:
                        injector.calls.clear()
                elif self.path == "/disconnect":
                    responder.stop()
                    responder.start(link_port)
                    if not wait_for(lambda: responder.listening_port is not None):
                        raise RuntimeError("Desktop restart failed")
                elif self.path == "/context" and feed:
                    for peer in settings.data["peers"]:
                        peer["desktop_context"] = dict.fromkeys(
                            ("enabled", "window_titles", "media", "presentation", "notes"), body.get("enabled") is True)
                    responder.peers_changed()
                    feed.poll()
                else:
                    return self.reply({"error": "Unknown endpoint"}, 404)
                pump()
                self.reply({"ok": True})
            except (ValueError, KeyError, TypeError) as error:
                self.reply({"error": type(error).__name__}, 400)

    server = HTTPServer(("127.0.0.1", args.control_port), Control)
    server.timeout = 0.1
    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    print(json.dumps(dict(ready=True, control_port=args.control_port, legacy=args.legacy, version=version)), flush=True)
    try:
        while True:
            server.handle_request()
            pump()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if feed:
            feed.stop()
        pairing.stop()
        responder.stop()
        if files:
            files.close()


if __name__ == "__main__":
    main()
