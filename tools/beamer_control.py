"""Send one bounded command to an already running Beamer; never starts or activates it."""

import argparse
import json
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import local_control

COMMANDS = local_control.V1_COMMANDS
MAX_REQUEST_BYTES = local_control.MAX_REQUEST_BYTES
MAX_RESPONSE_BYTES = local_control.MAX_RESPONSE_BYTES


def build_payload(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("value", nargs="?")
    args = parser.parse_args(argv)
    payload = dict(version=1, op="control", command=args.command)
    if args.command == "switch":
        if not args.value or len(args.value) != 32 or any(c not in "0123456789abcdef" for c in args.value):
            parser.error("switch needs the paired machine's 32-character identifier")
        payload["peer"] = args.value
    elif args.command == "pause":
        if args.value is None:
            payload["enabled"] = True
        elif args.value in ("on", "off"):
            payload["enabled"] = args.value == "on"
        else:
            parser.error("pause takes on, off, or no value")
    elif args.command == "lens":
        if args.value not in ("on", "off"):
            parser.error("lens needs on or off")
        payload["enabled"] = args.value == "on"
    elif args.value is not None:
        parser.error("this command takes no value")
    return payload


def request(payload, *, socket_path=None, timeout=2.0):
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Local control request is too large")
    if sys.platform == "darwin" or socket_path is not None:
        path = Path(socket_path) if socket_path is not None else (
            Path.home() / "Library/Application Support/Beamer/Beamer.sock")
        local_control.verify_same_user_socket(path)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall(raw)
            with client.makefile("rb") as stream:
                response = stream.readline(MAX_RESPONSE_BYTES + 1)
    else:
        win_dir = str(ROOT / "win_app")
        if win_dir not in sys.path:
            sys.path.insert(0, win_dir)
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket
        from kvm_bridge_win import _instance_server_name
        _app = QCoreApplication.instance() or QCoreApplication([])
        client = QLocalSocket()
        client.connectToServer(_instance_server_name())
        wait_ms = int(timeout * 1000)
        if not client.waitForConnected(wait_ms):
            raise OSError("Beamer is not running")
        try:
            client.write(raw)
            if not client.waitForBytesWritten(wait_ms):
                raise OSError("Beamer did not accept the request")
            while not client.canReadLine():
                if client.bytesAvailable() > MAX_RESPONSE_BYTES or not client.waitForReadyRead(wait_ms):
                    raise OSError("Beamer did not answer")
            response = bytes(client.readLine(MAX_RESPONSE_BYTES + 1))
        finally:
            client.abort()
    if len(response) > MAX_RESPONSE_BYTES or not response.endswith(b"\n"):
        raise ValueError("Invalid Beamer response")
    decoded = json.loads(response)
    if not isinstance(decoded, dict):
        raise ValueError("Invalid Beamer response")
    return decoded


def main(argv=None):
    payload = build_payload(argv)
    try:
        response = request(payload)
    except (OSError, ValueError):
        response = dict(ok=False, error="The running Beamer did not answer")
    print(json.dumps(response, separators=(",", ":")))
    return 0 if response.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
