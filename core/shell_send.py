"""Bounded, same-user shell IPC. The running app supplies pairs and makes ordinary offers."""
import json
import ntpath
import posixpath
import re

from core.i18n import tr


MAX_FRAME = 1_048_576
MAX_PATHS = 256
MAX_PEERS = 64
_ID = re.compile(r"[0-9a-f]{32}\Z")


def _unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate request field")
        result[key] = value
    return result


def read_request(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_FRAME:
        raise ValueError("Shell request is too large")
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid shell request") from exc
    if not isinstance(payload, dict):
        raise ValueError("Shell request must be an object")
    return payload


def encode_response(payload):
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(raw) > MAX_FRAME:
        raise ValueError("Shell response is too large")
    return raw


def _snapshot(peers):
    if not isinstance(peers, (list, tuple)) or len(peers) > MAX_PEERS:
        raise ValueError("Invalid paired machine list")
    result, seen = [], set()
    for peer in peers:
        if not isinstance(peer, dict):
            raise ValueError("Invalid paired machine")
        ident, name, available = peer.get("id"), peer.get("name"), peer.get("available")
        if (not isinstance(ident, str) or not _ID.fullmatch(ident) or ident in seen
                or not isinstance(name, str) or not name.strip() or len(name) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in name)
                or type(available) is not bool):
            raise ValueError("Invalid paired machine")
        result.append(dict(id=ident, name=name, available=available))
        seen.add(ident)
    return result


def _paths(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_PATHS:
        raise ValueError(tr("Choose between 1 and 256 files or folders."))
    for path in paths:
        if (not isinstance(path, str) or not path or len(path) > 32767 or "\0" in path
                or not (posixpath.isabs(path) or (ntpath.isabs(path) and ntpath.splitdrive(path)[0]))):
            raise ValueError(tr("Choose local files or folders using absolute paths."))
    return list(dict.fromkeys(paths))


def handle_request(payload, peers_callback, send_callback):
    """Call on the GUI thread. Never read settings or grant receiver acceptance here."""
    if (not isinstance(payload, dict) or type(payload.get("version")) is not int
            or payload["version"] != 1):
        return dict(ok=False, error=tr("Unsupported Beam to request."))
    op = payload.get("op")
    if op not in ("peers", "send") or set(payload) != (
            {"version", "op"} if op == "peers" else {"version", "op", "peer", "paths"}):
        return dict(ok=False, error=tr("Invalid Beam to request."))
    try:
        peers = _snapshot(peers_callback())
    except Exception:
        return dict(ok=False, error=tr("Paired computers are unavailable. Try again in Beamer."))
    if op == "peers":
        return dict(ok=True, peers=peers)
    peer = payload["peer"]
    if not isinstance(peer, str) or not _ID.fullmatch(peer):
        return dict(ok=False, error=tr("Invalid paired computer."))
    if not any(item["id"] == peer and item["available"] for item in peers):
        return dict(ok=False, error=tr("Open Computers and connect a paired computer, then try again."))
    try:
        paths = _paths(payload["paths"])
    except ValueError as exc:
        return dict(ok=False, error=str(exc))
    try:
        transfer = send_callback(bytes.fromhex(peer), paths)
        if not isinstance(transfer, str) or not transfer or len(transfer) > 256:
            raise ValueError("File service did not accept the request")
    except Exception:
        return dict(ok=False, error=tr("Could not prepare these files. Check Beamer's Transfers page."))
    return dict(ok=True, transfer=transfer)
