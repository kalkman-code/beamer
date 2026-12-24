"""Stage a signed Mac update; replacement starts only after the caller requests launch."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time

from core import updates


TEAM_ID = "YNL35YT683"
_TEAM_LINE = f"TeamIdentifier={TEAM_ID}"
BUNDLE_ID = "uk.co.kalkman.beamer"
_DEVELOPER_ID_REQUIREMENT = (
    f'anchor apple generic and identifier "{BUNDLE_ID}" '
    f'and certificate leaf[subject.OU] = "{TEAM_ID}" '
    f'and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
)
MAX_DMG_BYTES = 150 * 1024 * 1024
READY_TIMEOUT_SECONDS = 30
STALE_RECOVERY_SECONDS = 7 * 24 * 60 * 60
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-(?:alpha|beta|rc)\.[0-9]{1,4})?\Z")
_MACOS_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,2}\Z")
_MARKER = ".beamer-update-owned"
_MARKER_CONTENT = "Beamer updater\n"
_FAILURE_NOTE = "last-update-failed"
_EXCHANGE = (
    'ObjC.bindFunction("renamex_np", ["int", ["char *", "char *", "unsigned int"]]); '
    'function run(paths) { if ($.renamex_np(paths[0], paths[1], 2) !== 0) throw new Error("exchange failed") }'
)


class UpdateInstallError(OSError):
    pass


def _run(command, runner):
    result = runner(command, capture_output=True, text=True, check=False, timeout=45)
    if result.returncode:
        raise UpdateInstallError((result.stderr or result.stdout or "Update command failed").strip())
    return result


def _parse_macos_version(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _MACOS_VERSION.fullmatch(text):
        return None
    parts = tuple(int(part) for part in text.split("."))
    return parts + (0,) * (3 - len(parts))


def _format_macos_version(version):
    if version[2] == 0:
        return f"{version[0]}.{version[1]}"
    return f"{version[0]}.{version[1]}.{version[2]}"


def _required_macos_version(metadata, arch):
    by_arch = metadata.get("LSMinimumSystemVersionByArchitecture")
    if by_arch is not None:
        if not isinstance(by_arch, dict):
            raise UpdateInstallError("The update bundle has an invalid minimum macOS version")
        if arch in by_arch:
            parsed = _parse_macos_version(by_arch[arch])
            if parsed is None:
                raise UpdateInstallError("The update bundle has an invalid minimum macOS version")
            return parsed
    minimum = metadata.get("LSMinimumSystemVersion")
    if minimum is None:
        return None
    parsed = _parse_macos_version(minimum)
    if parsed is None:
        raise UpdateInstallError("The update bundle has an invalid minimum macOS version")
    return parsed


def _check_minimum_os(metadata, host_os=None, arch=None):
    current_raw = platform.mac_ver()[0] if host_os is None else host_os
    current = _parse_macos_version(current_raw)
    if current is None:
        return
    required = _required_macos_version(metadata, platform.machine() if arch is None else arch)
    if required is not None and current < required:
        raise UpdateInstallError(
            f"This update requires macOS {_format_macos_version(required)} or later"
        )


def _verify_bundle(bundle, runner, version=None):
    resolved = bundle.resolve(strict=True)
    if bundle.is_symlink() or resolved != bundle:
        raise UpdateInstallError("The update bundle must not be a symlink")
    for path in bundle.rglob("*"):
        if path.is_symlink() and not path.resolve(strict=True).is_relative_to(resolved):
            raise UpdateInstallError("The update bundle contains an escaping symlink")
    _run(["/usr/bin/codesign", "--verify", "--deep", "--strict",
          f"-R={_DEVELOPER_ID_REQUIREMENT}", str(bundle)], runner)
    details = _run(["/usr/bin/codesign", "-dv", "--verbose=4", str(bundle)], runner)
    detail_lines = ((details.stdout or "") + "\n" + (details.stderr or "")).splitlines()
    if (
        _TEAM_LINE not in detail_lines
        or "Signature=adhoc" in detail_lines
        or not any(line.startswith("Authority=Developer ID Application: ") for line in detail_lines)
    ):
        raise UpdateInstallError("The app is not signed by the expected Developer ID team")
    with (bundle / "Contents" / "Info.plist").open("rb") as stream:
        metadata = plistlib.load(stream)
    actual = (bundle / "Contents" / "Resources" / "VERSION").read_text(encoding="utf-8").strip()
    if (not _VERSION.fullmatch(actual) or metadata.get("CFBundleIdentifier") != BUNDLE_ID
            or metadata.get("CFBundleShortVersionString") != actual.split("-")[0]
            or version is not None and actual != version):
        raise UpdateInstallError("The app version or identity does not match the offered release")
    if version is not None:
        _check_minimum_os(metadata)
    return actual


def _remove_owned(directory, parent):
    if not directory.exists():
        return
    marker = directory / _MARKER
    try:
        owned = marker.is_file() and not marker.is_symlink() and marker.read_text(encoding="utf-8") == _MARKER_CONTENT
    except OSError:
        owned = False
    if directory.is_symlink() or directory.parent != parent or not owned:
        raise UpdateInstallError("Refusing to remove an unrecognised update directory")
    shutil.rmtree(directory)


def _recovery_folder():
    return Path.home() / "Library" / "Application Support" / "Beamer" / "UpdateRecovery"


def take_failure(current):
    note = _recovery_folder() / _FAILURE_NOTE
    try:
        if note.is_symlink() or not note.is_file():
            return None
        version = note.read_text(encoding="utf-8").strip()
        note.unlink()
    except (OSError, UnicodeError):
        return None
    return updates.newer_release(current, {"tag_name": version, "prerelease": "-" in version})


def _sweep_stale(parent, pattern):
    cutoff = time.time() - STALE_RECOVERY_SECONDS
    for directory in parent.glob(pattern):
        try:
            if directory.lstat().st_mtime < cutoff and not os.path.ismount(directory / "mount.noindex"):
                _remove_owned(directory, parent)
        except OSError:
            continue


def _copy_verified_asset(source, destination, digest):
    if source.is_symlink() or not source.is_file():
        raise UpdateInstallError("The downloaded update is not a regular file")
    hashed = hashlib.sha256()
    size = 0
    with source.open("rb") as incoming, destination.open("xb") as output:
        if not stat.S_ISREG(os.fstat(incoming.fileno()).st_mode):
            raise UpdateInstallError("The downloaded update is not a regular file")
        while chunk := incoming.read(256 * 1024):
            size += len(chunk)
            if size > MAX_DMG_BYTES:
                raise UpdateInstallError("The update disk image exceeds its size limit")
            hashed.update(chunk)
            output.write(chunk)
    if not size or hashed.hexdigest() != digest:
        raise UpdateInstallError("The downloaded update checksum does not match")


def _replacement_script(target, staged, stage, workdir, pid, version, old_version, identity):
    quote = shlex.quote
    return "\n".join((
        "#!/bin/sh", "set -eu", "umask 077",
        f"target={quote(str(target))}", f"staged={quote(str(staged))}",
        f"stage={quote(str(stage))}", f"workdir={quote(str(workdir))}",
        f"version={quote(version)}", f"old_version={quote(old_version)}",
        f"identity={quote(identity)}", f"pid={pid}",
        f"note={quote(str(workdir.parent / _FAILURE_NOTE))}",
        'previous="$stage/previous/Beamer.app"', 'archive="$workdir/Beamer-before.zip"',
        f"log={quote(str(Path.home() / 'Library' / 'Logs' / 'Beamer' / 'Beamer.log'))}",
        'executable="$target/Contents/MacOS/Beamer"',
        'exec >>"$workdir/helper.log" 2>&1', "launching=0", "installed=0",
        'test -f "$stage/.beamer-update-owned"',
        'test "$(cat "$stage/.beamer-update-owned")" = "Beamer updater"',
        "verify() {",
        f'  /usr/bin/codesign --verify --deep --strict -R={quote(_DEVELOPER_ID_REQUIREMENT)} "$1" || return 1',
        '  details=$(/usr/bin/codesign -dv --verbose=4 "$1" 2>&1) || return 1',
        f"  printf '%s\\n' \"$details\" | /usr/bin/grep -Fxq {quote(_TEAM_LINE)} || return 1",
        '  printf \'%s\\n\' "$details" | /usr/bin/grep -Eq \'^Authority=Developer ID Application: .+\' || return 1',
        '  if printf \'%s\\n\' "$details" | /usr/bin/grep -Fxq \'Signature=adhoc\'; then return 1; fi',
        '  test "$(cat "$1/Contents/Resources/VERSION")" = "$2" || return 1',
        f"  test \"$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' \"$1/Contents/Info.plist\")\" = {quote(BUNDLE_ID)} || return 1",
        "}",
        "original() {",
        '  test "$(/usr/bin/stat -f \'%d:%i\' "$1" 2>/dev/null)" = "$identity"',
        "}",
        "exchange() {",
        f'  /usr/bin/osascript -l JavaScript -e {quote(_EXCHANGE)} "$1" "$2"',
        "}",
        "running() {",
        '  names=$(LC_ALL=en_US.UTF-8 /bin/ps -xwwo comm=) || return 0',
        '  if printf \'%s\\n\' "$names" | /usr/bin/grep -Fxq "$executable"; then return 0; fi',
        "  if printf '%s\\n' \"$names\" | /usr/bin/grep -Eq '/AppTranslocation/.+/Beamer[.]app/Contents/MacOS/Beamer$'; then return 0; fi",
        '  /usr/sbin/lsof -t -a -u "$(/usr/bin/id -u)" -d txt "$executable" >/dev/null 2>&1',
        "}",
        "quits() {",
        "  /usr/bin/grep -F 'quit requested: reason=' \"$log\" 2>/dev/null | /usr/bin/grep -Fvc 'reason=event-loop-exit' || :",
        "}",
        "start_new() {",
        '  before=$(quits)', "  launching=1", "  limit=60", "  alive=0", "  missing=0",
        '  /usr/bin/open -a "$target" || limit=10',
        "  while :; do",
        "    if running; then",
        "      limit=10; missing=0; alive=$((alive + 1))",
        '      [ "$alive" -lt 16 ] || return 0',
        "    else",
        "      alive=0; missing=$((missing + 1))",
        '      [ "$(quits)" -le "$before" ] || return 0',
        '      [ "$missing" -lt "$limit" ] || return 1',
        "    fi",
        "    /bin/sleep 0.5",
        "  done",
        "}",
        "restore() {",
        '  if original "$target"; then return 0; fi',
        '  if original "$staged"; then kept="$staged"; elif original "$previous"; then kept="$previous"; else return 1; fi',
        '  if [ -e "$target" ]; then',
        '    if exchange "$kept" "$target"; then return 0; fi',
        '    /bin/mv "$target" "$stage/failed.app" || return 1',
        "  fi",
        '  if /bin/mv "$kept" "$target"; then return 0; fi',
        '  if [ -e "$stage/failed.app" ]; then /bin/mv "$stage/failed.app" "$target"; fi',
        "  return 1",
        "}",
        "cleanup() {",
        "  result=$?", "  trap - EXIT", "  trap '' HUP INT TERM", "  set +e",
        '  if [ "$installed" -eq 0 ] && [ "$launching" -eq 1 ] && running; then installed=1; fi',
        '  if [ "$installed" -eq 1 ]; then',
        '    /bin/rm -f "$note"',
        '  elif [ -f "$workdir/ready" ]; then',
        '    if original "$target" || original "$staged" || original "$previous"; then /bin/rm -f "$archive"; fi',
        '    [ -f "$note" ] || /bin/ln "$workdir/failure" "$note" || /bin/mv -f "$workdir/failure" "$note"',
        '    restore || exit "$result"',
        '    if ! /bin/kill -0 "$pid" 2>/dev/null && verify "$target" "$old_version" && original "$target"; then',
        '      /usr/bin/open -a "$target"',
        "    fi",
        "  fi",
        '  if [ -f "$stage/.beamer-update-owned" ] && [ "$(cat "$stage/.beamer-update-owned")" = "Beamer updater" ]; then',
        '    /bin/rm -rf "${stage:?}"',
        "  fi", '  exit "$result"', "}", "trap cleanup EXIT", "trap 'exit 1' HUP INT TERM",
        'verify "$staged" "$version"', 'verify "$target" "$old_version"',
        'original "$target"',
        '/bin/ln -f "$workdir/failure" "$note" || :',
        'printf \'ready\\n\' >"$workdir/ready.new"', '/bin/mv "$workdir/ready.new" "$workdir/ready"', "attempt=0",
        'while /bin/kill -0 "$pid" 2>/dev/null; do',
        '  attempt=$((attempt + 1)); [ "$attempt" -lt 1500 ] || exit 1',
        "  /bin/sleep 0.2", "done",
        'verify "$staged" "$version"', 'verify "$target" "$old_version"',
        'original "$target"',
        '/usr/bin/ditto -c -k --keepParent "$target" "$archive"',
        '/usr/bin/unzip -tq "$archive"',
        'if ! exchange "$staged" "$target"; then',
        '  mkdir "$stage/previous"', '  /bin/mv "$target" "$previous"', '  /bin/mv "$staged" "$target"',
        "fi",
        'verify "$target" "$version"',
        "start_new", "installed=1", "",
    ))


class PreparedUpdate:
    def __init__(self, target, stage, workdir, popen):
        self.target, self.stage, self._workdir, self._popen = target, stage, workdir, popen
        self.helper = workdir / "replace.sh"
        self._launched = False
        self._child = None

    def launch(self):
        if self._launched:
            return False
        child = None
        try:
            child = self._popen(["/bin/sh", str(self.helper)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True)
            self._child = child
            deadline = time.monotonic() + READY_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if (self._workdir / "ready").is_file():
                    if child.poll() is not None:
                        raise UpdateInstallError("The update helper exited before shutdown")
                    self._launched = True
                    return True
                if child.poll() is not None:
                    raise UpdateInstallError("The update helper could not prepare replacement")
                time.sleep(.02)
            raise UpdateInstallError("The update helper did not become ready")
        except Exception:
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
            (self._workdir.parent / _FAILURE_NOTE).unlink(missing_ok=True)
            self.cleanup()
            raise

    def cleanup(self):
        if self._launched:
            return
        if self._child is not None and self._child.poll() is None:
            raise UpdateInstallError("The update helper is still running; its files must be retained")
        _remove_owned(self.stage, self.target.parent)
        _remove_owned(self._workdir, self._workdir.parent)


def prepare_update(asset_path, version, digest, running_bundle, pid=None, *, runner=None, popen=None):
    target = Path(os.path.abspath(running_bundle))
    if target.suffix != ".app" or not target.is_dir():
        return None
    if target.is_symlink() or target.resolve(strict=True) != target:
        raise UpdateInstallError("The installed app must not be a symlink")
    if target.name != "Beamer.app" or not all(os.access(path, os.W_OK) for path in (target.parent, target)):
        raise UpdateInstallError("The installed app cannot be replaced in this folder")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise UpdateInstallError("The offered update version is invalid")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateInstallError("The offered update checksum is invalid")
    pid = os.getpid() if pid is None else pid
    if type(pid) is not int or pid < 1:
        raise UpdateInstallError("The requesting process identity is invalid")
    runner, popen = runner or subprocess.run, popen or subprocess.Popen
    recovery = _recovery_folder()
    recovery.mkdir(mode=0o700, parents=True, exist_ok=True)
    if recovery.resolve(strict=True) != recovery:
        raise UpdateInstallError("The update recovery folder must not be a symlink")
    recovery_stat = recovery.stat()
    if recovery_stat.st_uid != os.geteuid() or recovery_stat.st_mode & 0o022:
        raise UpdateInstallError("The update recovery folder is not private to this user")
    _sweep_stale(recovery, "update-*")
    workdir = Path(tempfile.mkdtemp(prefix="update-", dir=recovery))
    (workdir / _MARKER).write_text(_MARKER_CONTENT, encoding="utf-8")
    stage = None
    attached = detached = False
    mount = workdir / "mount.noindex"
    try:
        dmg = workdir / "update.dmg"
        _copy_verified_asset(Path(asset_path), dmg, digest)
        old_version = _verify_bundle(target, runner)
        _sweep_stale(target.parent, ".Beamer-update-*.noindex")
        if updates.newer_release(old_version, {"tag_name": version, "prerelease": "-" in version}) is None:
            raise UpdateInstallError("The offered release is not an allowed upgrade for this installation")
        original = target.stat()
        identity = f"{original.st_dev}:{original.st_ino}"
        mount.mkdir()
        _run(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
              "-mountpoint", str(mount), str(dmg)], runner)
        attached = True
        try:
            bundles = list(mount.rglob("Beamer.app"))
            if len(bundles) != 1 or bundles[0].parent != mount:
                raise UpdateInstallError("The disk image must contain exactly one root Beamer.app")
            source = bundles[0]
            _verify_bundle(source, runner, version)
            stage = Path(tempfile.mkdtemp(prefix=".Beamer-update-", suffix=".noindex", dir=target.parent))
            (stage / _MARKER).write_text(_MARKER_CONTENT, encoding="utf-8")
            staged = stage / "Beamer.app"
            _run(["/usr/bin/ditto", str(source), str(staged)], runner)
            _verify_bundle(staged, runner, version)
        finally:
            _run(["/usr/bin/hdiutil", "detach", str(mount)], runner)
            detached = True
        dmg.unlink()
        (workdir / "failure").write_text(version + "\n", encoding="utf-8")
        helper = workdir / "replace.sh"
        helper.write_text(_replacement_script(target, staged, stage, workdir,
            pid, version, old_version, identity), encoding="utf-8")
        helper.chmod(0o700)
        return PreparedUpdate(target, stage, workdir, popen)
    except Exception as error:
        if not attached and os.path.ismount(mount):
            attached = True
        if stage is not None:
            _remove_owned(stage, target.parent)
        # A failed detach leaves a real filesystem mounted at this path. Keep its owner intact.
        if not attached or detached:
            _remove_owned(workdir, recovery)
        if isinstance(error, UpdateInstallError):
            raise
        raise UpdateInstallError(str(error)) from error
