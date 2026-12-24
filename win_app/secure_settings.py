"""Per-computer secure input approval through the protected administrator manager."""

from dataclasses import dataclass
import hmac
import ipaddress
import logging
from pathlib import Path
import subprocess
import sys

from core import first_setup, protocol, feature_flags
from core.i18n import N_, tr

KEY_SCHEME = 2
SCHEME_VALUE, PAIRINGS_VALUE, REAPPROVE_VALUE = "KeyScheme", "ApprovedPairings", "ReapprovePeers"
LOGGER = logging.getLogger(__name__)
OUTDATED = N_("Secure input needs an update. Run Beamer Setup again and choose Secure desktop.")
APPROVE_AGAIN = N_("Secure desktop must be approved again after this update. You need a keyboard or mouse plugged into this PC.")
RULE_NAME = "Beamer Secure Desktop (TCP-In)"
RULES_KEY = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"


@dataclass(frozen=True)
class Status:
    installed: bool = False
    running: bool = False
    approved: tuple = ()
    error: bool = False
    pairings: tuple = ()
    addresses: tuple | None = None
    reapprove: tuple = ()
    outdated: bool = False


def _pairings(value):
    found = []
    for entry in value if isinstance(value, list) else ():
        parts = entry.split()
        if len(parts) == 2 and protocol.read_id(parts[0]) is not None and len(parts[1]) == 2 * protocol.KEY_ID_SIZE:
            found.append(tuple(parts))
    return tuple(found)


def rule_addresses(rules):
    found = None
    for rule in rules:
        fields = [field.partition("=")[::2] for field in rule.split("|")]
        values = dict(fields)
        if values.get("Name") != RULE_NAME or values.get("Dir") != "In":
            continue
        found = found or ()
        if values.get("Active") == "TRUE" and values.get("Action") == "Allow":
            found += tuple(value for name, value in fields if name in ("RA4", "RA6"))
    return found


def _ids(value):
    found = [ident for entry in value for ident in entry.split()]
    if len(found) > protocol.MAX_PEERS or any(protocol.read_id(ident) is None for ident in found):
        raise ValueError("Invalid approval metadata")
    return found


def _optional(winreg, key, name, kind):
    try:
        value, found = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value if found == kind else None


def _read_rules(winreg):
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, RULES_KEY, 0, winreg.KEY_READ) as key:
        for index in range(winreg.QueryInfoKey(key)[1]):
            value = winreg.EnumValue(key, index)[1]
            if isinstance(value, str) and RULE_NAME in value:
                yield value


def _covers(allowed, address):
    first, separator, last = allowed.partition("-")
    try:
        if separator:
            low, high = ipaddress.ip_address(first), ipaddress.ip_address(last)
            return low.version == address.version and low <= address <= high
        network = ipaddress.ip_network(allowed, strict=False)
        return network.version == address.version and address in network
    except ValueError:
        return False


def still_approved(status, ident, peer):
    if ident not in status.approved:
        return False
    token = peer.get("token")
    recorded = dict(status.pairings).get(ident)
    if (recorded is not None and protocol.is_paired_token(token)
            and not hmac.compare_digest(protocol.key_id(token).hex(), recorded)):
        return False
    if not status.running or status.addresses is None:
        return True
    try:
        address = ipaddress.ip_address(str(peer.get("host") or "").strip().partition("%")[0])
    except ValueError:
        return True
    address = getattr(address, "ipv4_mapped", None) or address
    return any(_covers(allowed, address) for allowed in status.addresses)


def manager_path():
    from win32com.shell import shell, shellcon
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, None, 0)) / "Beamer Secure Desktop" / "Manage-SecureDesktop.ps1"


def status():
    if sys.platform != "win32":
        return Status()
    import win32service
    import winreg
    manager = service = None
    try:
        manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            service = win32service.OpenService(manager, "BeamerSecureDesktop", win32service.SERVICE_QUERY_STATUS)
        except Exception as exc:
            if getattr(exc, "winerror", None) == 1060:
                return Status()
            raise
        running = win32service.QueryServiceStatus(service)[1] == win32service.SERVICE_RUNNING
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Beamer\SecureDesktop", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                scheme = _optional(winreg, key, SCHEME_VALUE, winreg.REG_DWORD)
                pairings = _pairings(_optional(winreg, key, PAIRINGS_VALUE, winreg.REG_MULTI_SZ))
                reapprove = _ids(_optional(winreg, key, REAPPROVE_VALUE, winreg.REG_MULTI_SZ) or [])
                try:
                    approved, kind = winreg.QueryValueEx(key, "ApprovedPeers")
                except FileNotFoundError:
                    approved, kind = [], winreg.REG_MULTI_SZ
                if kind != winreg.REG_MULTI_SZ or not isinstance(approved, list):
                    raise ValueError("Invalid approval metadata")
                approved = _ids(approved)
        except FileNotFoundError:
            scheme, approved, pairings, reapprove = None, [], (), []
        try:
            addresses = rule_addresses(_read_rules(winreg)) if running else None
        except Exception:
            addresses = None
        return Status(installed=True, running=running, approved=tuple(approved),
                      pairings=pairings, addresses=addresses, reapprove=tuple(reapprove),
                      outdated=scheme != KEY_SCHEME)
    except Exception:
        return Status(error=True)
    finally:
        for handle in (service, manager):
            if handle is not None:
                win32service.CloseServiceHandle(handle)


def update_ends_approvals():
    current = status()
    return current.outdated and (current.running or bool(current.approved))


def change(action, peer_id, config_path):
    if action not in ("Approve", "Revoke") or protocol.read_id(peer_id) is None:
        raise ValueError("Invalid secure input permission change")
    if not feature_flags.SECURE_DESKTOP_SERVICE_ENABLED:
        raise OSError(tr("Secure input approval is not available in this build."))
    if sys.platform != "win32":
        raise OSError(tr("Secure input is only available on Windows."))
    import pythoncom
    import win32api
    import win32event
    import win32process
    from win32com.shell import shell
    script = manager_path()
    system = Path(win32api.GetSystemDirectory())
    current = status()
    if not current.installed and not current.error:
        raise OSError(tr(first_setup.TEXTS["secure_desktop"]))
    if action == "Approve" and current.outdated:
        raise OSError(tr(OUTDATED))
    args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-Action", action, "-PeerIds", peer_id]
    if action == "Approve":
        args.extend(("-SettingsPath", str(Path(config_path).absolute())))
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        result = shell.ShellExecuteEx(fMask=0x40 | 0x100, lpVerb="runas",
            lpFile=str(system / "WindowsPowerShell/v1.0/powershell.exe"),
            lpParameters=subprocess.list2cmdline(args), lpDirectory=str(system), nShow=0)
        process = result.get("hProcess")
        if process is None:
            raise OSError(tr("Windows could not start the permission change."))
        try:
            win32event.WaitForSingleObject(process, win32event.INFINITE)
            exit_code = win32process.GetExitCodeProcess(process)
            if exit_code != 0:
                LOGGER.warning("Secure input %s manager exited with code %s", action, exit_code)
                raise OSError(tr("Secure input permission could not be changed. Check its status and try again."))
        finally:
            win32api.CloseHandle(process)
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1223:
            LOGGER.info("Secure input %s cancelled at administrator prompt", action)
            raise OSError(tr("Administrator permission was cancelled. No permission was changed.")) from exc
        if isinstance(exc, OSError):
            raise
        LOGGER.warning("Secure input %s failed to start (%s)", action, type(exc).__name__)
        raise OSError(tr("Windows could not change secure input permission.")) from exc
    finally:
        pythoncom.CoUninitialize()
