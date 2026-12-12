"""Read-only SSH target and known-host verification for authenticated server peers."""

import base64
import hashlib
import ipaddress
import os
import re
import shutil
import subprocess


# ssh-keygen is a console program: from Beamer on Windows it would flash a console window.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SSHError(ValueError):
    pass


_USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}\Z")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_PEER = re.compile(r"[A-Za-z0-9_-]{22}\Z")


def normalise_target(value):
    """Validate the target saved by a local SSH action."""
    if not isinstance(value, dict):
        raise SSHError("SSH target is invalid")
    peer = value.get("peer")
    if peer is not None:
        try:
            decoded_peer = base64.urlsafe_b64decode(peer + "==") if isinstance(peer, str) and _PEER.fullmatch(peer) else b""
        except (ValueError, TypeError):
            decoded_peer = b""
        if len(decoded_peer) != 16 or not any(decoded_peer) or base64.urlsafe_b64encode(decoded_peer).decode().rstrip("=") != peer:
            raise SSHError("SSH peer id is invalid")
    if "alias" in value:
        if set(value) - {"alias", "peer"}:
            raise SSHError("SSH alias target fields are invalid")
        alias = value.get("alias")
        if (not isinstance(alias, str) or not alias or len(alias) > 253
                or alias.startswith("-") or any(not _HOST_LABEL.fullmatch(label)
                                                 for label in alias.rstrip(".").split("."))):
            raise SSHError("SSH alias is invalid")
        result = {"alias": alias}
    else:
        if set(value) - {"host", "user", "port", "peer"}:
            raise SSHError("SSH address target fields are invalid")
        host, user, port = _target(value)
        result = {"host": host, "user": user, "port": port}
    if peer:
        result["peer"] = peer
    return result


def _authority_host(host):
    return f"[{host}]" if ":" in host else host


def format_entry(target):
    """The editor text for a saved target: an alias, or user@host:port with IPv6 in brackets."""
    target = normalise_target(target)
    if "alias" in target:
        return target["alias"]
    return f"{target['user']}@{_authority_host(target['host'])}:{target['port']}"


def parse_entry(value, user):
    """Parse an SSH alias or user@host[:port] entry from the local editor; IPv6 goes in brackets."""
    if not isinstance(value, str):
        raise SSHError("SSH entry is invalid")
    value = value.strip()
    if "@" not in value:
        return normalise_target({"alias": value})
    match = (re.fullmatch(r"([^@]+)@\[([0-9A-Fa-f:.]+)\](?::([0-9]{1,5}))?", value)
             or re.fullmatch(r"([^@]+)@([^@:\[\]]+)(?::([0-9]{1,5}))?", value))
    if not match:
        raise SSHError("SSH entry is invalid")
    entry_user, host, port = match.groups()
    return normalise_target({"host": host, "user": entry_user or user,
                             "port": int(port or 22)})


def _target(info):
    if not isinstance(info, dict):
        raise SSHError("server target is invalid")
    host, user, port = info.get("host"), info.get("user"), info.get("port")
    # ipaddress accepts any text after "%" as an IPv6 scope id, so "%" is refused outright.
    if not isinstance(host, str) or not host or len(host) > 253 or any(c in host for c in " \t\r\n/@\\%[]"):
        raise SSHError("server host is invalid")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if any(not _HOST_LABEL.fullmatch(label) for label in host.rstrip(".").split(".")):
            raise SSHError("server host is invalid") from None
    if not isinstance(user, str) or not _USER.fullmatch(user):
        raise SSHError("server user is invalid")
    if type(port) is not int or not 1 <= port <= 65535:
        raise SSHError("server port is invalid")
    return host, user, port


def ssh_arguments(info):
    host, user, port = _target(info)
    return ["ssh", "-p", str(port), f"{user}@{host}"]


def launch_argv(target, *, platform, flatpak=False, which=shutil.which):
    """Return (argv, creation flags) for a local SSH terminal, without a shell.

    Windows falls back to ssh.exe in a new console; callers pass creation_flags from this return
    to the medium-token launcher. Flatpak uses OpenURI and returns None when no handler exists for
    clipboard fallback.
    """
    target = normalise_target(target)
    if "alias" in target:
        destination = target["alias"]
        port = None
    else:
        destination = f"{target['user']}@{target['host']}"
        port = str(target["port"])
    uri = ("ssh://" + destination if port is None else
           f"ssh://{target['user']}@{_authority_host(target['host'])}:{target['port']}")
    ssh = ["ssh", destination] if port is None else ["ssh", "-p", port, destination]
    platform = {"macos": "mac", "darwin": "mac", "win": "windows", "win32": "windows"}.get(platform, platform)
    if flatpak:
        return (["xdg-open", uri] if which("xdg-open") else None), 0
    if platform == "mac":
        return ["/usr/bin/open", uri], 0
    if platform == "windows":
        # The medium-token launcher passes argv[0] as lpApplicationName, which is never searched on PATH.
        terminal = which("wt.exe")
        if terminal:
            label = target.get("alias") or destination
            return [terminal, "new-tab", "--title", label, *ssh], 0
        client = which("ssh.exe")
        return ([client, *ssh[1:]], 0x00000010) if client else (None, 0)
    if platform in ("linux", "linux_x11", "x11", "wayland", "linux_wayland"):
        for terminal, prefix in (("xdg-terminal-exec", []), ("kgx", ["--"]),
                                 ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                                 ("x-terminal-emulator", ["-e"])):
            if which(terminal):
                return [terminal, *prefix, *ssh], 0
        return None, 0
    raise SSHError("SSH platform is unsupported")


def known_host(target, known_hosts="~/.ssh/known_hosts"):
    """Return known/new for a saved endpoint; aliases are resolved by the user's SSH config."""
    target = normalise_target(target)
    if "alias" in target:
        return "alias"
    known_hosts = os.path.expanduser(str(known_hosts))
    if not os.path.isfile(known_hosts):
        return "new"
    lookup = target["host"] if target["port"] == 22 else f"[{target['host']}]:{target['port']}"
    try:
        result = subprocess.run(["ssh-keygen", "-F", lookup, "-f", known_hosts],
                                check=False, capture_output=True, text=True, timeout=2,
                                creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return "new"
    return "known" if result.returncode == 0 and result.stdout.strip() else "new"


def _key_fingerprint(line):
    fields = line.strip().split()
    if len(fields) < 3 or fields[0].startswith(("#", "@")):
        # Comments, and @revoked / @cert-authority entries, never vouch for a host key.
        return None
    try:
        blob = base64.b64decode(fields[2], validate=True)
    except (ValueError, TypeError):
        return None
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest}"


def host_key_status(info, known_hosts):
    host, _, port = _target(info)
    expected = info.get("host_key_fingerprints")
    if (not isinstance(expected, list) or any(not isinstance(item, str) for item in expected)):
        raise SSHError("server host fingerprints are invalid")
    lookup = host if port == 22 else f"[{host}]:{port}"
    command = ["ssh-keygen", "-F", lookup, "-f", str(known_hosts)]
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=2,
                                creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if result.returncode != 0:
        return "unknown"
    fingerprints = {
        fingerprint for line in result.stdout.splitlines()
        if (fingerprint := _key_fingerprint(line)) is not None
    }
    if not fingerprints:
        return "unknown"
    if not expected:
        return "unknown"
    return "verified" if fingerprints.intersection(expected) else "mismatch"
