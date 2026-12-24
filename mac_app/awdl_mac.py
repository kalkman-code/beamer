"""Opt-in macOS AWDL mitigation while linked over Wi-Fi (GitHub #79).

AWDL (`awdl0`, used by AirDrop, Handoff and AirPlay discovery) shares a Mac's Wi-Fi radio and can
introduce 50-100 ms periodic stalls on Wi-Fi links. When explicitly enabled by the user and backed
by a narrowly scoped, visudo-validated sudoers rule (`/etc/sudoers.d/beamer-awdl`), `AwdlController`
lowers `awdl0` while at least one peer link is active over Wi-Fi, watches interface state so
`airportd` or `sharingd` cannot silently re-enable it mid-session, and restores `awdl0` on unlink,
toggle-off, sleep, privilege revoke, or app quit — ONLY when Beamer itself lowered it.
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import threading
import time
from typing import Callable, Mapping

from core.i18n import N_, tr

import hardware_mac


LOGGER = logging.getLogger("beamer.awdl")

IFCONFIG_PATH = "/sbin/ifconfig"
SUDO_PATH = "/usr/bin/sudo"
VISUDO_PATH = "/usr/sbin/visudo"
OSASCRIPT_PATH = "/usr/bin/osascript"

AWDL_INTERFACE = hardware_mac.AWDL_INTERFACE
SUDOERS_DIR = "/etc/sudoers.d"
SUDOERS_FILENAME = "beamer-awdl"
SUDOERS_PATH = f"{SUDOERS_DIR}/{SUDOERS_FILENAME}"

CMD_DOWN = (IFCONFIG_PATH, AWDL_INTERFACE, "down")
CMD_UP = (IFCONFIG_PATH, AWDL_INTERFACE, "up")

DEFAULT_WATCH_INTERVAL = 1.5
COMMAND_TIMEOUT_SECONDS = 5.0
AUTH_TIMEOUT_SECONDS = 120.0
MAX_TRANSIENT_BACKOFF = 30.0
QUICK_RELOWERS = 5

_USERNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,62}$")
_RULE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

STATUS_UNAVAILABLE = "unavailable"
STATUS_OFF = "off"
STATUS_NEEDS_PERMISSION = "needs_permission"
STATUS_IDLE = "idle"
STATUS_ACTIVE = "active"
STATUS_ALREADY_DOWN = "already_down"
STATUS_ERROR = "error"

STATUS_TEXT = {
    STATUS_UNAVAILABLE: N_("Not available on this Mac"),
    STATUS_OFF: N_("Off"),
    STATUS_NEEDS_PERMISSION: N_("Administrator permission required"),
    STATUS_IDLE: N_("Ready"),
    STATUS_ACTIVE: N_("AWDL paused while linked"),
    STATUS_ALREADY_DOWN: N_("AWDL was already off"),
    STATUS_ERROR: N_("Could not change AWDL"),
}

_PERMISSION_MARKERS = (
    "a password is required",
    "password is required",
    "not allowed to execute",
    "not in the sudoers file",
    "operation not permitted",
    "permission denied",
)


def status_text(value: str) -> str:
    """Translated short label for an `AwdlController` status code."""
    return tr(STATUS_TEXT.get(value, N_("Unknown")))


@dataclass(frozen=True)
class PrivilegeResult:
    """Outcome of an administrator privilege install or revoke request."""

    ok: bool
    cancelled: bool = False
    error: str = ""
    rule_path: str = SUDOERS_PATH


@dataclass(frozen=True)
class AwdlSnapshot:
    """Point-in-time summary of the controller for UI and diagnostics."""

    status: str
    enabled: bool
    authorised: bool
    rule_installed: bool | None
    awdl_active: bool
    wifi_linked: bool
    lowered_by_beamer: bool
    suspended: bool
    relower_count: int
    last_error: str


def _default_euid() -> int:
    getter = getattr(os, "geteuid", None)
    return getter() if getter is not None else -1


def validate_username(username: str) -> str:
    """Validate a local macOS account name before placing it in a sudoers rule."""
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username) or username == "root":
        raise ValueError(f"invalid macOS username for sudoers rule: {username!r}")
    return username


def current_username() -> str:
    """The current process's real macOS login name from the passwd database (never $USER)."""
    return validate_username(pwd.getpwuid(os.getuid()).pw_name)


def validate_rule_path(rule_path: str) -> str:
    """Ensure the sudoers drop-in path stays strictly under `/etc/sudoers.d` with no dots."""
    if not isinstance(rule_path, str):
        raise ValueError("sudoers rule path must be a string")
    prefix = SUDOERS_DIR + "/"
    if not rule_path.startswith(prefix):
        raise ValueError(f"sudoers rule path must be inside {SUDOERS_DIR}: {rule_path!r}")
    name = rule_path[len(prefix):]
    if not _RULE_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid sudoers drop-in filename: {name!r}")
    return rule_path


def sudoers_rule_text(username: str) -> str:
    """Generate the narrowly scoped `/etc/sudoers.d/beamer-awdl` content for `username`.

    Grants passwordless `sudo` strictly for `/sbin/ifconfig awdl0 down` and
    `/sbin/ifconfig awdl0 up` — no wildcards, no other interfaces, and no other commands.
    """
    user = validate_username(username)
    lines = (
        "# Managed by Beamer: opt-in Wi-Fi AWDL mitigation (GitHub #79).",
        "# Allows Beamer to lower and restore awdl0 only; no other commands or arguments.",
        f"{user} ALL=(root) NOPASSWD: {IFCONFIG_PATH} {AWDL_INTERFACE} down, "
        f"{IFCONFIG_PATH} {AWDL_INTERFACE} up",
    )
    return "\n".join(lines) + "\n"


def _applescript_quote(text: str) -> str:
    if "\x00" in text or "\r" in text or "\n" in text:
        raise ValueError("AppleScript shell command must be a single line without control characters")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def install_script(username: str, rule_path: str = SUDOERS_PATH) -> str:
    """Build the single-line root shell script that validates with `visudo -cf` and atomically
    installs the sudoers rule."""
    path = validate_rule_path(rule_path)
    lines = sudoers_rule_text(username).splitlines()
    quoted_lines = " ".join(f"'{line}'" for line in lines)
    temp_template = f"{SUDOERS_DIR}/.{SUDOERS_FILENAME}.XXXXXXXXXX"
    return (
        f"set -eu; umask 077; "
        f"[ -d {SUDOERS_DIR} ] || /bin/mkdir -m 0755 {SUDOERS_DIR}; "
        f"tmp=$(/usr/bin/mktemp {temp_template}); "
        f"trap '/bin/rm -f \"$tmp\"' EXIT; "
        f"/usr/bin/printf '%s\\n' {quoted_lines} > \"$tmp\"; "
        f"/bin/chmod 0440 \"$tmp\"; "
        f"/usr/sbin/chown root:wheel \"$tmp\"; "
        f"{VISUDO_PATH} -cf \"$tmp\" >/dev/null; "
        f"/bin/mv -f \"$tmp\" {path}; "
        f"trap - EXIT"
    )


def uninstall_script(rule_path: str = SUDOERS_PATH) -> str:
    """Build the root shell script that cleanly removes `/etc/sudoers.d/beamer-awdl`."""
    path = validate_rule_path(rule_path)
    return f"/bin/rm -f {path}"


def rule_file_installed(rule_path: str = SUDOERS_PATH, *, platform: str | None = None) -> bool | None:
    """Return True if the sudoers rule file exists, False if absent, or None if unreadable."""
    if (platform or sys.platform) != "darwin":
        return False
    try:
        path = validate_rule_path(rule_path)
    except ValueError:
        return False
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False
    except PermissionError:
        return None
    except OSError:
        return None


def _is_permission_error(returncode: int, stderr: str) -> bool:
    if returncode == 0:
        return False
    lower = (stderr or "").lower()
    return any(marker in lower for marker in _PERMISSION_MARKERS)


def _is_user_cancelled(stderr: str) -> bool:
    lower = (stderr or "").lower()
    return "user canceled" in lower or "user cancelled" in lower or "(-128)" in lower


def is_authorised(
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    platform: str | None = None,
    euid: int | None = None,
) -> bool:
    """Non-interactively check whether this process can run both `ifconfig awdl0 down` and `up`."""
    if (platform or sys.platform) != "darwin":
        return False
    effective_uid = _default_euid() if euid is None else euid
    if effective_uid == 0:
        return True
    for cmd in (CMD_DOWN, CMD_UP):
        argv = [SUDO_PATH, "-n", "-l", *cmd]
        try:
            result = runner(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=COMMAND_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if result.returncode != 0:
            return False
    return True


def _run_admin_script(
    script: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess],
    rule_path: str,
) -> PrivilegeResult:
    expr = f"do shell script {_applescript_quote(script)} with administrator privileges"
    argv = [OSASCRIPT_PATH, "-e", expr]
    try:
        result = runner(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=AUTH_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return PrivilegeResult(
            ok=False,
            cancelled=False,
            error=tr("Administrator approval timed out."),
            rule_path=rule_path,
        )
    except OSError as exc:
        return PrivilegeResult(
            ok=False,
            cancelled=False,
            error=str(exc),
            rule_path=rule_path,
        )
    if result.returncode == 0:
        return PrivilegeResult(ok=True, rule_path=rule_path)
    stderr = (result.stderr or "").strip()
    if _is_user_cancelled(stderr):
        return PrivilegeResult(
            ok=False,
            cancelled=True,
            error=tr("Administrator approval was cancelled."),
            rule_path=rule_path,
        )
    return PrivilegeResult(
        ok=False,
        cancelled=False,
        error=stderr or tr("macOS refused the administrator request."),
        rule_path=rule_path,
    )


def install_privilege(
    username: str | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    platform: str | None = None,
    rule_path: str = SUDOERS_PATH,
) -> PrivilegeResult:
    """Install the visudo-validated `/etc/sudoers.d/beamer-awdl` rule via one macOS admin prompt."""
    if (platform or sys.platform) != "darwin":
        return PrivilegeResult(
            ok=False,
            error=tr("AWDL control is only available on macOS."),
            rule_path=rule_path,
        )
    try:
        user = current_username() if username is None else validate_username(username)
        script = install_script(user, rule_path=rule_path)
    except (KeyError, ValueError) as exc:
        return PrivilegeResult(ok=False, error=str(exc), rule_path=rule_path)
    return _run_admin_script(script, runner=runner, rule_path=rule_path)


def uninstall_privilege(
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    platform: str | None = None,
    rule_path: str = SUDOERS_PATH,
) -> PrivilegeResult:
    """Remove `/etc/sudoers.d/beamer-awdl` cleanly via a macOS administrator prompt."""
    if (platform or sys.platform) != "darwin":
        return PrivilegeResult(
            ok=False,
            error=tr("AWDL control is only available on macOS."),
            rule_path=rule_path,
        )
    try:
        script = uninstall_script(rule_path=rule_path)
    except ValueError as exc:
        return PrivilegeResult(ok=False, error=str(exc), rule_path=rule_path)
    return _run_admin_script(script, runner=runner, rule_path=rule_path)


class AwdlController:
    """Controls `awdl0` on macOS while enabled and at least one Wi-Fi peer link is active.

    Invariants:
    - Opt-in: off by default (`enabled=False`) and does nothing until explicitly enabled.
    - Non-blocking: every `ifconfig` / `sudo` / interface error is caught and recorded without
      raising into link callbacks or blocking peer connections.
    - Ownership: tracks `_lowered_by_beamer` so `awdl0` is brought back up on unlink, toggle-off,
      sleep, privilege revoke, or quit ONLY when Beamer itself lowered it. If `awdl0` was already
      down when the Wi-Fi link began and stayed down, Beamer performs no `down` or `up` commands.
    """

    def __init__(
        self,
        *,
        enabled: bool = False,
        watch_interval: float = DEFAULT_WATCH_INTERVAL,
        awdl_active_check: Callable[[], bool] | None = None,
        awdl_exists_check: Callable[[], bool] | None = None,
        wifi_check: Callable[[str], bool] | None = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        logger: logging.Logger | None = None,
        on_status_change: Callable[[AwdlSnapshot], None] | None = None,
        platform: str | None = None,
        euid: Callable[[], int] | None = None,
        clock: Callable[[], float] = time.monotonic,
        register_atexit: bool = False,
        rule_path: str = SUDOERS_PATH,
        marker_path: str | os.PathLike | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._cmd_lock = threading.Lock()

        self._platform = sys.platform if platform is None else platform
        self._euid = _default_euid if euid is None else euid
        self._clock = clock
        self._runner = runner
        self._logger = LOGGER if logger is None else logger
        self._on_status_change = on_status_change
        self._rule_path = rule_path
        self._marker = None if marker_path is None else Path(marker_path)

        self._awdl_active_check = (
            hardware_mac.awdl_active if awdl_active_check is None else awdl_active_check
        )
        self._awdl_exists_check = (
            hardware_mac.awdl_exists if awdl_exists_check is None else awdl_exists_check
        )
        self._wifi_check = hardware_mac.is_wifi_at if wifi_check is None else wifi_check
        self._watch_interval = max(0.01, float(watch_interval))

        self._enabled = bool(enabled)
        self._links: dict[str, tuple[str, bool | None]] = {}
        self._wifi_linked_override = False
        self._suspended = False
        self._stopped = False

        self._lowered_by_beamer = False
        self._authorised = False
        self._permission_denied = False
        self._transient_failures = 0
        self._next_retry_at = 0.0
        self._relower_count = 0
        self._relower_streak = 0
        self._last_error = ""
        self._status = STATUS_OFF
        self._last_notified: AwdlSnapshot | None = None

        self._watcher_thread: threading.Thread | None = None
        self._watcher_stop: threading.Event | None = None
        self._atexit_registered = False
        if register_atexit:
            atexit.register(self.stop)
            self._atexit_registered = True

        self._left_down = self._find_left_down()
        with self._lock:
            self._lowered_by_beamer = self._left_down
            self._status = self._derive_idle_status_locked()

    def _find_left_down(self) -> bool:
        if self._marker is None or not self._marker.exists() or not self._is_available():
            return False
        if self._check_awdl_active():
            self._set_marker(False)
            return False
        return True

    def _set_marker(self, present: bool) -> None:
        if self._marker is None:
            return
        try:
            if present:
                self._marker.touch()
            else:
                self._marker.unlink(missing_ok=True)
        except OSError:
            self._logger.warning("Could not update %s", self._marker.name, exc_info=True)

    def recover(self) -> threading.Thread | None:
        with self._lock:
            left_down, self._left_down = self._left_down, False
            if not left_down or not self._lowered_by_beamer:
                return None
        worker = threading.Thread(target=self._reconcile, name="beamer-awdl-recover", daemon=True)
        worker.start()
        return worker

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def available(self) -> bool:
        return self._is_available()

    @property
    def lowered_by_beamer(self) -> bool:
        with self._lock:
            return self._lowered_by_beamer

    @property
    def wifi_linked(self) -> bool:
        return self._has_wifi_link()

    @property
    def suspended(self) -> bool:
        with self._lock:
            return self._suspended

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def relower_count(self) -> int:
        with self._lock:
            return self._relower_count

    @property
    def watching(self) -> bool:
        with self._lock:
            return self._watcher_thread is not None and self._watcher_thread.is_alive()

    def _is_available(self) -> bool:
        if self._platform != "darwin":
            return False
        try:
            return bool(self._awdl_exists_check())
        except Exception:
            return False

    def _check_awdl_active(self) -> bool:
        if self._platform != "darwin":
            return False
        try:
            return bool(self._awdl_active_check())
        except Exception:
            self._logger.debug("Could not read awdl0 state", exc_info=True)
            return False

    def _check_wifi_address(self, local_address: str) -> bool:
        if self._platform != "darwin" or not local_address:
            return False
        try:
            return bool(self._wifi_check(local_address))
        except Exception:
            self._logger.debug("Could not check Wi-Fi interface for %s", local_address, exc_info=True)
            return False

    def _has_wifi_link(self) -> bool:
        with self._lock:
            if self._wifi_linked_override:
                return True
            entries = list(self._links.values())
        for local_address, explicit_wifi in entries:
            if explicit_wifi is True:
                return True
            if explicit_wifi is False:
                continue
            if local_address and self._check_wifi_address(local_address):
                return True
        return False

    def _derive_idle_status_locked(self) -> str:
        if not self._is_available():
            return STATUS_UNAVAILABLE
        if not self._enabled or self._stopped:
            return STATUS_OFF
        if self._permission_denied:
            return STATUS_NEEDS_PERMISSION
        return STATUS_IDLE

    def is_authorised(self) -> bool:
        """Check whether non-interactive `sudo` permits both `ifconfig awdl0 down` and `up`."""
        ok = is_authorised(runner=self._runner, platform=self._platform, euid=self._euid())
        with self._lock:
            self._authorised = ok
            if ok:
                self._permission_denied = False
        return ok

    def rule_installed(self) -> bool | None:
        """Whether `/etc/sudoers.d/beamer-awdl` exists (or None if `/etc/sudoers.d` is unreadable)."""
        return rule_file_installed(self._rule_path, platform=self._platform)

    def refresh_authorisation(self) -> bool:
        """Re-check sudo authorisation and reconcile immediately if now authorised."""
        ok = self.is_authorised()
        if ok:
            self._reconcile()
        else:
            with self._lock:
                if self._enabled and not self._stopped and self._is_available():
                    self._status = STATUS_NEEDS_PERMISSION
            self._notify_if_changed()
        return ok

    def grant_privilege(self, username: str | None = None) -> PrivilegeResult:
        """Prompt once via macOS administrator auth to install `/etc/sudoers.d/beamer-awdl`."""
        result = install_privilege(
            username=username,
            runner=self._runner,
            platform=self._platform,
            rule_path=self._rule_path,
        )
        if result.ok:
            authorised = self.is_authorised()
            with self._lock:
                self._authorised = authorised or True
                self._permission_denied = False
                self._transient_failures = 0
                self._next_retry_at = 0.0
                self._last_error = ""
            self._logger.info("Installed AWDL sudoers rule at %s", self._rule_path)
            self._reconcile()
        else:
            with self._lock:
                self._last_error = result.error
                if self._enabled and not result.cancelled:
                    self._status = STATUS_NEEDS_PERMISSION
            self._logger.warning("AWDL administrator setup did not complete: %s", result.error)
            self._notify_if_changed()
        return result

    def revoke_privilege(self) -> PrivilegeResult:
        """Restore `awdl0` first if Beamer lowered it, then remove `/etc/sudoers.d/beamer-awdl`."""
        self._stop_watcher_thread()
        with self._cmd_lock:
            self._restore_if_lowered(reason="privilege_revoke")
        if self.rule_installed() is False and not self.is_authorised():
            with self._lock:
                self._authorised = False
                self._permission_denied = False
                self._last_error = ""
                if self._enabled and self._is_available():
                    self._status = STATUS_NEEDS_PERMISSION
            self._notify_if_changed()
            return PrivilegeResult(ok=True, rule_path=self._rule_path)
        result = uninstall_privilege(
            runner=self._runner,
            platform=self._platform,
            rule_path=self._rule_path,
        )
        if result.ok:
            with self._lock:
                self._authorised = False
                self._permission_denied = False
                self._last_error = ""
                if self._enabled and not self._stopped and self._is_available():
                    self._status = STATUS_NEEDS_PERMISSION
                else:
                    self._status = self._derive_idle_status_locked()
            self._logger.info("Removed AWDL sudoers rule at %s", self._rule_path)
        else:
            with self._lock:
                self._last_error = result.error
            self._logger.warning("Could not remove AWDL sudoers rule: %s", result.error)
            # If the user cancelled revocation while still enabled and linked, resume watching.
            if self._should_suppress():
                self._reconcile()
        self._notify_if_changed()
        return result

    def set_enabled(self, enabled: bool) -> None:
        """Turn AWDL mitigation on or off (off by default)."""
        flag = bool(enabled)
        with self._lock:
            if self._stopped:
                return
            self._enabled = flag
            if flag:
                self._permission_denied = False
                self._transient_failures = 0
                self._next_retry_at = 0.0
                self._last_error = ""
        if not flag:
            self._stop_watcher_thread()
        self._reconcile()

    def on_link_up(
        self,
        peer_id: str,
        local_address: str | None = None,
        *,
        on_wifi: bool | None = None,
    ) -> None:
        """Record an active peer link and reconcile `awdl0` state."""
        with self._lock:
            if self._stopped:
                return
            self._links[str(peer_id)] = (local_address or "", on_wifi)
        self._reconcile()

    def on_link_down(self, peer_id: str) -> None:
        """Remove a disconnected peer link and restore `awdl0` if no Wi-Fi links remain."""
        with self._lock:
            if self._stopped:
                return
            self._links.pop(str(peer_id), None)
        self._reconcile()

    def set_links(self, links: Mapping[str, str | bool | None]) -> None:
        """Replace the active peer link map atomically (`peer_id -> local_ip` or `bool`)."""
        parsed: dict[str, tuple[str, bool | None]] = {}
        for peer_id, value in links.items():
            if isinstance(value, bool):
                parsed[str(peer_id)] = ("", value)
            elif value is None:
                parsed[str(peer_id)] = ("", None)
            else:
                parsed[str(peer_id)] = (str(value), None)
        with self._lock:
            if self._stopped:
                return
            self._links = parsed
        self._reconcile()

    def set_wifi_linked(self, active: bool) -> None:
        """Set the aggregate Wi-Fi-link flag (for callers without per-peer addresses)."""
        with self._lock:
            if self._stopped:
                return
            self._wifi_linked_override = bool(active)
        self._reconcile()

    def set_suspended(self, suspended: bool) -> None:
        """Handle macOS sleep (`True`) and wake (`False`)."""
        flag = bool(suspended)
        with self._lock:
            if self._stopped:
                return
            if self._suspended == flag:
                return
            self._suspended = flag
            if not flag:
                self._transient_failures = 0
                self._next_retry_at = 0.0
        if flag:
            self._stop_watcher_thread()
        self._reconcile()

    def on_sleep(self) -> None:
        """Restore `awdl0` before macOS sleeps (only if Beamer lowered it)."""
        self.set_suspended(True)

    def on_wake(self) -> None:
        """Resume AWDL mitigation after macOS wakes if still enabled and linked over Wi-Fi."""
        self.set_suspended(False)

    def poll_once(self) -> None:
        """Run one synchronous interface-state check and reconciliation pass."""
        self._reconcile()

    def stop(self) -> None:
        """Stop watching and restore `awdl0` if Beamer lowered it. Safe to call repeatedly."""
        with self._lock:
            self._stopped = True
        if self._atexit_registered:
            atexit.unregister(self.stop)
            self._atexit_registered = False
        self._stop_watcher_thread()
        with self._cmd_lock:
            self._restore_if_lowered(reason="shutdown")
        with self._lock:
            self._status = STATUS_OFF if self._is_available() else STATUS_UNAVAILABLE
        self._notify_if_changed()

    shutdown = stop
    close = stop

    def snapshot(self, *, check_auth: bool = False) -> AwdlSnapshot:
        """Return a thread-safe snapshot of the controller's state."""
        if check_auth:
            self.is_authorised()
        wifi = self._has_wifi_link()
        active = self._check_awdl_active()
        rule = self.rule_installed()
        with self._lock:
            return AwdlSnapshot(
                status=self._status,
                enabled=self._enabled,
                authorised=self._authorised,
                rule_installed=rule,
                awdl_active=active,
                wifi_linked=wifi,
                lowered_by_beamer=self._lowered_by_beamer,
                suspended=self._suspended,
                relower_count=self._relower_count,
                last_error=self._last_error,
            )

    def _should_suppress(self) -> bool:
        with self._lock:
            if not self._enabled or self._suspended or self._stopped or self._permission_denied:
                return False
        if not self._is_available():
            return False
        return self._has_wifi_link()

    def _ifconfig_argv(self, action: str) -> list[str]:
        cmd = CMD_DOWN if action == "down" else CMD_UP
        if self._euid() == 0:
            return list(cmd)
        return [SUDO_PATH, "-n", *cmd]

    def _run_ifconfig(self, action: str) -> tuple[bool, bool, str]:
        """Run `ifconfig awdl0 down` or `up`.

        Returns `(ok, permission_error, error_detail)`. Never raises.
        """
        if action not in ("down", "up"):
            return False, False, f"unsupported action: {action}"
        argv = self._ifconfig_argv(action)
        try:
            result = self._runner(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=COMMAND_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return False, False, f"timed out running ifconfig {AWDL_INTERFACE} {action}"
        except OSError as exc:
            return False, False, str(exc)
        except Exception as exc:
            return False, False, str(exc)
        if result.returncode == 0:
            return True, False, ""
        stderr = (result.stderr or result.stdout or "").strip()
        perm = _is_permission_error(result.returncode, stderr)
        detail = stderr or f"ifconfig {AWDL_INTERFACE} {action} exited with code {result.returncode}"
        return False, perm, detail

    def _restore_if_lowered(self, *, reason: str) -> bool:
        """Caller must hold `_cmd_lock`. Restores `awdl0` ONLY when `_lowered_by_beamer` is True.

        Returns True if a restore was attempted and failed while `awdl0` remained down.
        """
        with self._lock:
            if not self._lowered_by_beamer:
                return False
        ok, perm, detail = self._run_ifconfig("up")
        if ok:
            self._set_marker(False)
            with self._lock:
                self._lowered_by_beamer = False
                self._authorised = True
                self._last_error = ""
            self._logger.info("Restored %s to up (%s)", AWDL_INTERFACE, reason)
            return False
        # Check whether macOS already brought awdl0 back up anyway.
        if self._check_awdl_active():
            self._set_marker(False)
            with self._lock:
                self._lowered_by_beamer = False
                self._last_error = ""
            self._logger.info("%s was already up on %s", AWDL_INTERFACE, reason)
            return False
        with self._lock:
            self._lowered_by_beamer = False
            self._last_error = detail
            if perm:
                self._permission_denied = True
                self._authorised = False
        self._logger.warning(
            "Could not restore %s on %s: %s (run 'sudo /sbin/ifconfig %s up' to restore manually)",
            AWDL_INTERFACE,
            reason,
            detail,
            AWDL_INTERFACE,
        )
        return True

    def _reconcile(self) -> None:
        start_watcher = False
        stop_watcher = False
        with self._cmd_lock:
            # Loop up to twice so if desired state flips while an ifconfig command is in flight
            # (e.g. link disconnects mid-down), we settle into the final state immediately.
            for _ in range(2):
                if not self._is_available():
                    with self._lock:
                        self._status = STATUS_UNAVAILABLE
                    stop_watcher = True
                    break

                should_suppress = self._should_suppress()
                if not should_suppress:
                    with self._lock:
                        reason = (
                            "shutdown" if self._stopped
                            else "sleep" if self._suspended
                            else "toggle_off" if not self._enabled
                            else "permission_lost" if self._permission_denied
                            else "unlink"
                        )
                    restore_failed = self._restore_if_lowered(reason=reason)
                    with self._lock:
                        if not restore_failed and not self._permission_denied:
                            self._transient_failures = 0
                            self._next_retry_at = 0.0
                            self._last_error = ""
                        if self._stopped or not self._enabled:
                            self._status = STATUS_OFF
                        elif self._permission_denied:
                            self._status = STATUS_NEEDS_PERMISSION
                        elif restore_failed:
                            self._status = STATUS_ERROR
                        else:
                            self._status = STATUS_IDLE
                    stop_watcher = True
                    break

                # Suppression is wanted: enabled, Wi-Fi link active, not suspended/stopped.
                now = self._clock()
                with self._lock:
                    wait_until = self._next_retry_at
                    already_lowered = self._lowered_by_beamer

                if wait_until > now:
                    start_watcher = True
                    break

                awdl_is_up = self._check_awdl_active()
                if not awdl_is_up:
                    with self._lock:
                        self._relower_streak = 0
                        self._transient_failures = 0
                        self._next_retry_at = 0.0
                        self._last_error = ""
                        self._status = STATUS_ACTIVE if self._lowered_by_beamer else STATUS_ALREADY_DOWN
                    start_watcher = True
                    break

                self._set_marker(True)
                ok, perm, detail = self._run_ifconfig("down")
                if not ok and not already_lowered:
                    self._set_marker(False)
                if ok:
                    with self._lock:
                        was_lowered = self._lowered_by_beamer
                        self._lowered_by_beamer = True
                        self._authorised = True
                        self._permission_denied = False
                        self._transient_failures = 0
                        self._next_retry_at = 0.0
                        self._last_error = ""
                        self._status = STATUS_ACTIVE
                        if was_lowered:
                            self._relower_count += 1
                            self._relower_streak += 1
                            extra = self._relower_streak - QUICK_RELOWERS
                            if extra > 0:
                                self._next_retry_at = self._clock() + min(
                                    self._watch_interval * (2 ** min(extra, 5)), MAX_TRANSIENT_BACKOFF)
                        else:
                            self._relower_streak = 0
                    if was_lowered:
                        self._logger.info(
                            "%s became active again while linked; brought it back down",
                            AWDL_INTERFACE,
                        )
                    else:
                        self._logger.info("Brought %s down while linked over Wi-Fi", AWDL_INTERFACE)
                    # Re-check whether state changed while `down` was running.
                    if not self._should_suppress():
                        continue
                    start_watcher = True
                    break

                if perm:
                    with self._lock:
                        first_notice = not self._permission_denied
                        self._permission_denied = True
                        self._authorised = False
                        self._last_error = detail
                        self._status = STATUS_NEEDS_PERMISSION
                    if first_notice:
                        self._logger.warning(
                            "AWDL mitigation needs one-time administrator permission: %s",
                            detail,
                        )
                    stop_watcher = True
                    break

                with self._lock:
                    self._transient_failures += 1
                    failures = self._transient_failures
                    delay = min(self._watch_interval * (2 ** min(failures, 5)), MAX_TRANSIENT_BACKOFF)
                    self._next_retry_at = self._clock() + delay
                    self._last_error = detail
                    self._status = STATUS_ERROR
                if failures == 1:
                    self._logger.warning(
                        "Could not lower %s (link unaffected; retrying in %.1fs): %s",
                        AWDL_INTERFACE,
                        delay,
                        detail,
                    )
                else:
                    self._logger.debug(
                        "Still could not lower %s (attempt %d, retrying in %.1fs): %s",
                        AWDL_INTERFACE,
                        failures,
                        delay,
                        detail,
                    )
                start_watcher = True
                break

        if stop_watcher:
            self._stop_watcher_thread()
        elif start_watcher:
            self._ensure_watcher_thread()
        self._notify_if_changed()

    def _ensure_watcher_thread(self) -> None:
        with self._lock:
            if self._stopped:
                return
            if (
                self._watcher_thread is not None
                and self._watcher_thread.is_alive()
                and self._watcher_stop is not None
                and not self._watcher_stop.is_set()
            ):
                return
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._watcher_loop,
                args=(stop_event,),
                name="beamer-awdl-watch",
                daemon=True,
            )
            self._watcher_stop = stop_event
            self._watcher_thread = thread
            thread.start()

    def _stop_watcher_thread(self) -> None:
        with self._lock:
            thread = self._watcher_thread
            stop_event = self._watcher_stop
            if stop_event is not None:
                stop_event.set()
        if thread is None or thread is threading.current_thread():
            return
        if thread.is_alive():
            thread.join(timeout=COMMAND_TIMEOUT_SECONDS + 1.0)
        with self._lock:
            if self._watcher_thread is thread and not thread.is_alive():
                self._watcher_thread = None
                if self._watcher_stop is stop_event:
                    self._watcher_stop = None

    def _watcher_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            if not self._should_suppress():
                break
            wait_seconds = self._watch_interval
            with self._lock:
                remaining = self._next_retry_at - self._clock()
                if remaining > 0:
                    wait_seconds = max(wait_seconds, remaining)
            if stop_event.wait(timeout=wait_seconds):
                break
            if not self._should_suppress():
                break
            try:
                self._reconcile()
            except Exception:
                self._logger.exception("Unexpected error in AWDL watcher")
                break
        with self._lock:
            if self._watcher_thread is threading.current_thread():
                self._watcher_thread = None
                if self._watcher_stop is stop_event:
                    self._watcher_stop = None

    def _notify_if_changed(self) -> None:
        callback = self._on_status_change
        if callback is None:
            return
        snap = self.snapshot()
        with self._lock:
            if snap == self._last_notified:
                return
            self._last_notified = snap
        try:
            callback(snap)
        except Exception:
            self._logger.debug("AWDL status callback raised", exc_info=True)
