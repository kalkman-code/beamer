"""Record and log the trigger behind every Beamer quit, once before teardown."""

from __future__ import annotations

import signal
import socket
import struct
import sys
import threading
from typing import Optional

_LOCK = threading.Lock()
_PENDING: Optional[tuple[str, Optional[str]]] = None

# macOS <sys/un.h> SOL_LOCAL = 0, LOCAL_PEERPID = 0x002.
_MAC_SOL_LOCAL = 0
_MAC_LOCAL_PEERPID = 0x002
# Linux <asm-generic/socket.h> SO_PEERCRED = 17.
_LINUX_SO_PEERCRED = getattr(socket, "SO_PEERCRED", 17)


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).replace("\r", " ").replace("\n", " ").split())
    return text or None


def normalise_reason(reason: Optional[str]) -> str:
    return _clean(reason) or "unknown"


def signal_reason(number: int) -> str:
    try:
        return f"signal:{signal.Signals(number).name}"
    except (TypeError, ValueError):
        return f"signal:{number}"


def peer_pid_source(pid: Optional[int], *, detail: Optional[str] = None) -> Optional[str]:
    parts = []
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        parts.append(f"pid={pid}")
    cleaned = _clean(detail)
    if cleaned:
        parts.append(cleaned)
    return ",".join(parts) if parts else None


def unix_peer_pid(sock_or_fd) -> Optional[int]:
    """Return the kernel-verified peer PID of a connected AF_UNIX socket or fd, if available."""
    if sock_or_fd is None or sys.platform == "win32":
        return None
    dup = None
    try:
        if isinstance(sock_or_fd, socket.socket):
            sock = sock_or_fd
        elif isinstance(sock_or_fd, int) and not isinstance(sock_or_fd, bool) and sock_or_fd >= 0:
            dup = socket.fromfd(sock_or_fd, socket.AF_UNIX, socket.SOCK_STREAM)
            sock = dup
        else:
            return None
        if sys.platform == "darwin":
            raw = sock.getsockopt(_MAC_SOL_LOCAL, _MAC_LOCAL_PEERPID, 4)
            pid = struct.unpack("i", raw)[0]
            return pid if pid > 0 else None
        if sys.platform.startswith("linux"):
            raw = sock.getsockopt(socket.SOL_SOCKET, _LINUX_SO_PEERCRED, struct.calcsize("3i"))
            pid, _uid, _gid = struct.unpack("3i", raw)
            return pid if pid > 0 else None
        return None
    except (OSError, ValueError, TypeError, struct.error, AttributeError):
        return None
    finally:
        if dup is not None:
            try:
                dup.close()
            except OSError:
                pass


def format_quit_log(reason: Optional[str], source: Optional[str] = None) -> str:
    clean_reason = normalise_reason(reason)
    clean_source = _clean(source)
    if clean_source:
        return f"quit requested: reason={clean_reason} source={clean_source}"
    return f"quit requested: reason={clean_reason}"


def record(reason: str, source: Optional[str] = None, *, overwrite: bool = True) -> tuple[str, Optional[str]]:
    global _PENDING
    entry = (normalise_reason(reason), _clean(source))
    with _LOCK:
        if overwrite or _PENDING is None:
            _PENDING = entry
        return _PENDING


def peek() -> Optional[tuple[str, Optional[str]]]:
    with _LOCK:
        return _PENDING


def consume(reason: Optional[str] = None, source: Optional[str] = None) -> tuple[str, Optional[str]]:
    global _PENDING
    with _LOCK:
        pending = _PENDING
        _PENDING = None
    clean_reason = _clean(reason)
    if clean_reason is not None:
        return (clean_reason, _clean(source))
    if pending is not None:
        return pending
    return ("unknown", _clean(source))


def clear() -> None:
    global _PENDING
    with _LOCK:
        _PENDING = None


def log_quit(logger, reason: Optional[str] = None, source: Optional[str] = None) -> str:
    final_reason, final_source = consume(reason=reason, source=source)
    line = format_quit_log(final_reason, final_source)
    logger.info("%s", line)
    return line
