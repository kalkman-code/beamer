"""Frozen entry point for administrator enrolment, SCM supervision and secure input."""

import argparse
import ctypes as c
from ctypes import wintypes as w
import json
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile

from core import protocol, feature_flags
from core.app_version import read_app_version
from core.secure_desktop import CachedSource, GrantPolicy, create_receiver
import secure_desktop_win as native

MAX_STORE_BYTES = 1024 * 1024
PROFILE_APP_VERSION = read_app_version()
crypt32 = c.WinDLL("crypt32", use_last_error=True)
shell32 = c.WinDLL("shell32", use_last_error=True)


class BLOB(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.POINTER(c.c_ubyte))]


native.signature(crypt32, "CryptProtectData", w.BOOL, c.POINTER(BLOB), w.LPCWSTR,
                 w.LPVOID, w.LPVOID, w.LPVOID, w.DWORD, c.POINTER(BLOB))
native.signature(crypt32, "CryptUnprotectData", w.BOOL, c.POINTER(BLOB), w.LPVOID,
                 w.LPVOID, w.LPVOID, w.LPVOID, w.DWORD, c.POINTER(BLOB))
native.signature(native.k32, "LocalFree", w.HANDLE, w.HANDLE)
native.signature(shell32, "SHGetFolderPathW", c.c_long, w.HWND, c.c_int, w.HANDLE, w.DWORD, w.LPWSTR)
native.signature(shell32, "IsUserAnAdmin", w.BOOL)


def _dpapi(value, encrypt):
    if not isinstance(value, bytes) or not 0 < len(value) <= MAX_STORE_BYTES:
        raise ValueError("Invalid secure trust data")
    memory = (c.c_ubyte * len(value)).from_buffer_copy(value)
    source, result = BLOB(len(value), memory), BLOB()
    function = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    try:
        if not function(c.byref(source), None, None, None, None, 5 if encrypt else 1, c.byref(result)):
            raise c.WinError(c.get_last_error())
        return c.string_at(result.data, result.size)
    finally:
        c.memset(memory, 0, len(value))
        if result.data:
            c.memset(result.data, 0, result.size)
            native.k32.LocalFree(result.data)


def protect(value):
    return _dpapi(value, True)


def unprotect(value):
    return _dpapi(value, False)


def known_folder(number):
    buffer = c.create_unicode_buffer(32768)
    if shell32.SHGetFolderPathW(None, number, None, 0, buffer) != 0:
        raise OSError("Windows folder is unavailable")
    return Path(buffer.value)


def state_directory():
    return known_folder(0x23) / "BeamerSecureDesktop"


def require_plain_path(path):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise PermissionError("Secure input requires a local absolute path")
    for part in (path, *path.parents):
        if part.exists() and part.lstat().st_file_attributes & 0x400:
            raise PermissionError("Secure input refuses reparse points")
    return path


def require_installed_binary():
    expected = known_folder(0x26) / "Beamer Secure Desktop" / "BeamerSecure.exe"
    if not getattr(sys, "frozen", False) or Path(sys.executable) != expected:
        raise PermissionError("Secure input must run from its protected installation")
    require_plain_path(expected)


def read_json(path):
    path = require_plain_path(path)
    with path.open("rb") as handle:
        value = handle.read(MAX_STORE_BYTES + 1)
    if len(value) > MAX_STORE_BYTES:
        raise ValueError("Secure input settings are too large")
    return json.loads(value)


def make_grant(settings, source_path, peer_ids):
    if (not isinstance(settings, dict) or protocol.read_id(settings.get("machine_id")) is None
            or not peer_ids or len(set(peer_ids)) != len(peer_ids)):
        raise ValueError("Select existing paired desktop peers")
    peers = settings.get("peers")
    if not isinstance(peers, list):
        raise ValueError("Invalid pairing settings")
    grants = []
    for ident in peer_ids:
        matches = [p for p in peers if isinstance(p, dict) and p.get("id") == ident]
        if len(matches) != 1:
            raise ValueError("Selected peer is not uniquely paired")
        peer = matches[0]
        if (protocol.read_id(ident) is None or ident == settings["machine_id"]
                or not protocol.is_paired_token(peer.get("token"))
                or peer.get("platform") not in ("windows", "macos", "linux")
                or peer.get("allow_drive") is not True or peer.get("in_use", True) is not True
                or peer.get("from_1_4") is True):
            raise ValueError("Selected peer is not eligible for secure input")
        grants.append({"id": ident, "token": peer["token"], "platform": peer["platform"],
                       "in_use": True, "allow_drive": True})
    payload = {"machine_id": settings["machine_id"], "name": own_name(settings),
               "source_settings": str(source_path), "peers": grants}
    GrantPolicy(payload, lambda: settings, app_version=PROFILE_APP_VERSION)
    return payload


def enrol(source, peers):
    require_enabled()
    require_installed_binary()
    if not shell32.IsUserAnAdmin():
        raise PermissionError("Administrator approval is required")
    source = require_plain_path(source)
    payload = make_grant(read_json(source), source, peers)
    write_grant(payload)


def update_grants(previous, settings, source_path, peer_ids, *, approve):
    """Change only selected pins; unrelated pins never refresh from user settings."""
    if (not peer_ids or len(set(peer_ids)) != len(peer_ids)
            or any(protocol.read_id(ident) is None for ident in peer_ids)):
        raise ValueError("Select existing paired desktop peers")
    if previous is not None:
        GrantPolicy(previous, lambda: settings, app_version=PROFILE_APP_VERSION)
    if approve:
        selected = make_grant(settings, source_path, peer_ids)
        if previous is None:
            return selected
        if (previous["machine_id"] != selected["machine_id"]
                or Path(previous["source_settings"]) != Path(selected["source_settings"])):
            raise ValueError("Remove existing grants before changing the pairing source")
        remaining = [p for p in previous["peers"] if p["id"] not in peer_ids]
        payload = {**previous, "peers": remaining + selected["peers"]}
    else:
        if previous is None or not set(peer_ids).issubset({p["id"] for p in previous["peers"]}):
            raise ValueError("Selected peer has no secure input grant")
        payload = {**previous, "peers": [p for p in previous["peers"] if p["id"] not in peer_ids]}
        if not payload["peers"]:
            return None
    GrantPolicy(payload, lambda: settings, app_version=PROFILE_APP_VERSION)
    return payload


def write_grant(payload):
    folder = require_plain_path(state_directory())
    if not folder.is_dir():
        raise PermissionError("Install the protected service storage first")
    from secure_store_acl import protect_file, require_protected_acl
    require_protected_acl(folder)
    if payload is None:
        (folder / "grants.dat").unlink()
        return
    encrypted = protect(json.dumps(payload, separators=(",", ":")).encode())
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        protect_file(temporary)
        os.replace(temporary, folder / "grants.dat")
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def read_grant():
    from secure_store_acl import require_protected_acl
    folder = require_plain_path(state_directory())
    require_protected_acl(folder)
    path = require_plain_path(folder / "grants.dat")
    require_protected_acl(path)
    with path.open("rb") as handle:
        encrypted = handle.read(MAX_STORE_BYTES + 1)
    payload = json.loads(unprotect(encrypted))
    GrantPolicy(payload, lambda: {}, app_version=PROFILE_APP_VERSION)
    return payload


def change_grants(source, peers, *, approve):
    if approve:
        require_enabled()
    require_installed_binary()
    if not shell32.IsUserAnAdmin():
        raise PermissionError("Administrator approval is required")
    try:
        previous = read_grant()
    except FileNotFoundError:
        previous = None
    if approve:
        source = require_plain_path(source)
    payload = update_grants(previous, read_json(source) if approve else None, source, peers, approve=approve)
    write_grant(payload)
    return [p["id"] for p in payload["peers"]] if payload else []


def source_stamp(source):
    """What identifies the settings file as it is now, after the same path checks as a read."""
    found = require_plain_path(source).stat()
    return found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns


def own_name(settings):
    """The name the ordinary app gives this PC: its saved name, otherwise the computer name. Grants
    made before 1.6.0 stored "Windows" here, so a Mac showed the sign-in screen as another machine."""
    name = settings.get("name") if isinstance(settings, dict) else None
    if protocol.valid_name(name):
        return name
    host = socket.gethostname().split(".", 1)[0][:protocol.MAX_NAME_CHARS]
    return host if protocol.valid_name(host) else "Windows"


def load_policy():
    payload = read_grant()
    source = require_plain_path(Path(payload["source_settings"]))
    settings = CachedSource(lambda: read_json(source), lambda: source_stamp(source))
    try:
        payload = dict(payload, name=own_name(settings()))
    except Exception:
        pass  # An unreadable source confers no authority anyway; the stored name stays.
    return GrantPolicy(payload, settings, app_version=PROFILE_APP_VERSION)


def firewall_scope():
    payload = read_grant()
    source = require_plain_path(Path(payload["source_settings"]))
    policy = GrantPolicy(payload, lambda: read_json(source), app_version=PROFILE_APP_VERSION)
    return {"source_settings": str(source), "peer_ids": [p["id"] for p in policy.peers()],
            "granted_ids": [p["id"] for p in payload["peers"]]}


def require_enabled():
    # Elevated manager/SCM entry points must not bypass the unqualified UI gate.
    if feature_flags.SECURE_DESKTOP_SERVICE_ENABLED is not True:
        raise PermissionError("Secure input is not available in this build")


def run_worker(stop_name):
    require_enabled()
    from secure_service_host import is_system, open_worker_stop_event
    if not is_system():
        raise PermissionError("Secure input requires the service identity")
    require_installed_binary()
    session = native.current_session()
    if session == 0 or session != native.active_console_session():
        raise PermissionError("Secure input requires the active console session")
    if native.desktop_name(native.u32.GetThreadDesktop(native.k32.GetCurrentThreadId())) != "Winlogon":
        raise PermissionError("Secure input requires the Winlogon desktop")
    policy = load_policy()
    stop = open_worker_stop_event(stop_name)
    injector = native.SecureInjector()
    responder = create_receiver(policy, injector=injector, desktop=native,
                                available=native.secure_desktop_available,
                                status_callback=lambda *_: None)
    try:
        responder.start(native.SECURE_PORT)
        while not stop.is_set() and session == native.active_console_session():
            # A listener with no authenticated links must still notice grant removal.
            responder.peers_changed()
            import time
            time.sleep(0.2)
    finally:
        responder.stop()
        injector.release_all()
        stop.close()
    return 0


def main(argv=None):
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Beamer secure desktop administrator utility")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--service", action="store_true")
    mode.add_argument("--worker", action="store_true")
    mode.add_argument("--enrol", action="store_true")
    mode.add_argument("--approve", action="store_true")
    mode.add_argument("--revoke", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--can-start", action="store_true")
    mode.add_argument("--firewall-scope", action="store_true")
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--peer-id", nargs="+")
    parser.add_argument("--stop-event")
    args = parser.parse_args(argv)
    try:
        if args.firewall_scope:
            require_enabled()
            require_installed_binary()
            if not shell32.IsUserAnAdmin():
                raise PermissionError("Administrator approval is required")
            # The manager needs the protected source and selected IDs, never pairing tokens.
            print(json.dumps(firewall_scope()))
            return 0
        if args.can_start:
            return 0 if feature_flags.SECURE_DESKTOP_SERVICE_ENABLED is True else 1
        if args.check:
            print("Secure desktop executable loaded; no service or input started")
            return 0
        if args.enrol:
            if args.settings is None or not args.peer_id:
                raise ValueError("Select paired desktop peers and their settings file")
            enrol(args.settings, args.peer_id)
            print("Secure input grants replaced")
            return 0
        if args.approve or args.revoke:
            if not args.peer_id or (args.approve and args.settings is None):
                raise ValueError("Select paired desktop peers")
            approved = change_grants(args.settings, args.peer_id, approve=args.approve)
            # IDs alone are public metadata for the administrator manager, never tokens.
            print(json.dumps(approved))
            return 0
        if args.worker:
            return run_worker(args.stop_event)
        require_enabled()
        require_installed_binary()
        from secure_service_host import run_service
        return run_service(Path(sys.executable))
    except Exception:
        # No exception text: a parser, key planner or failed backend can include input.
        print("Secure desktop operation refused or failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
