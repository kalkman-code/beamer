"""Per-computer secure input approval through the protected administrator manager."""

from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys

from core import first_setup, protocol, feature_flags
from core.i18n import tr


@dataclass(frozen=True)
class Status:
    installed: bool = False
    running: bool = False
    approved: tuple = ()
    error: bool = False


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
                approved, kind = winreg.QueryValueEx(key, "ApprovedPeers")
                if (kind != winreg.REG_MULTI_SZ or not isinstance(approved, list)
                        or len(approved) > protocol.MAX_PEERS
                        or any(protocol.read_id(ident) is None for ident in approved)):
                    raise ValueError("Invalid approval metadata")
        except FileNotFoundError:
            approved = []
        return Status(installed=manager_path().is_file(), running=running, approved=tuple(approved))
    except Exception:
        return Status(error=True)
    finally:
        for handle in (service, manager):
            if handle is not None:
                win32service.CloseServiceHandle(handle)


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
    if not script.is_file():
        raise OSError(tr(first_setup.TEXTS["secure_desktop"]))
    args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-Action", action, "-PeerIds", peer_id]
    if action == "Approve":
        args.extend(("-SettingsPath", str(Path(config_path).absolute())))
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        result = shell.ShellExecuteEx(fMask=0x40 | 0x100, lpVerb="runas",
            lpFile=str(Path(win32api.GetSystemDirectory()) / "WindowsPowerShell/v1.0/powershell.exe"),
            lpParameters=subprocess.list2cmdline(args), lpDirectory=str(script.parent), nShow=0)
        process = result.get("hProcess")
        if process is None:
            raise OSError(tr("Windows could not start the permission change."))
        try:
            win32event.WaitForSingleObject(process, win32event.INFINITE)
            if win32process.GetExitCodeProcess(process) != 0:
                raise OSError(tr("Secure input permission could not be changed. Check its status and try again."))
        finally:
            win32api.CloseHandle(process)
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1223:
            raise OSError(tr("Administrator permission was cancelled. No permission was changed.")) from exc
        if isinstance(exc, OSError):
            raise
        raise OSError(tr("Windows could not change secure input permission.")) from exc
    finally:
        pythoncom.CoUninitialize()
