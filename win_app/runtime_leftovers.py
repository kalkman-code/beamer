
import ctypes
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time

from core import portable_runtime

LOGGER = logging.getLogger(__name__)
START_DELAY = 60
FILE_PAUSE = 0.01
COPY_PAUSE = 1.0
NAME = re.compile(r"_MEI([0-9a-f]{8})[0-9]{1,5}", re.ASCII)

USER_SID = re.compile(r"S-1-(?:5-21|12-1)(?:-[0-9]{1,10}){4}", re.ASCII)
PROFILES = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
CLEARED, LEFT, REFUSED = 0, 1, 2

IDENTIFIERS = frozenset(("beamer.ico", "version"))

LIBRARY = "base_library.zip"
RELEASED_HELPERS = {
    "3f39d94b3e00ca9b9c937752925e2f095949980a002c0cb92773ef108dc44381":
        "e4ac99621eb24803d652dab9a1d0d09131503f126648721591afc23504055f2a",
    "691be00c96ce20d15cd14ed6bbd2bfea09eb3e373bb3c1c8fa0e55e375849eb5":
        "bbc723e95002f9b112a4631f1f55adec44da6e2a24bd9d966747b7dbf0683c54",
    "fb5a6b093a963ebe9ddd9375ce283d2ac36d85c4a52b5cd8f28add27b456971a":
        "23199da92db006d8efa7582c0bddbcf43dd43b122fd009b4ae327e3d64ccb115",
    "4c622596723206d73de01b1da03c606039d7c595cc53bf8e20b3ea27937936bf":
        "f9724485375d5e034b89c3aab44553ebb71ad0e05171c38ed8b42329a721646e",
    "92b86d25f784b9ab7ad492c80d3b8e1e9c182686041d8356ea36ccca2e4c5829":
        "497de9d14abc9a2da5ded84e67083b267b90bbcd5322cf73c06d6f5cd506f59f",
    "d23182db058232b6521d9c32bcccffc5bb37bede95528e5b0b49c85654271749":
        "25da7aa2e9288ea1c2e827dd5ead0c133b79f48777f851ac6f4f71e77dee645e",
    "bd3cc85fa8da8215432b1adf514655e174c7f061687d3efd89fd012dcb9f5571":
        "719c83f0ee50d54573e8446af4b8874d0a9e30f5aa1f17271d3b1d3649b456be",
    "eb549ae8564de9763aff6b2644d9a2654489aed630fd3180a747a4ff0578cfb3":
        "f7d063e312c81351a8764388000edf0980d2a445bb53640c4cc329b4c9a86e08",
    "435489308eaeea480b30e4bca1632dd476b5f8ee310679c23040f861a84c25d7":
        "c9dbee89176e1fe60b53d5daa8bcae8ffc04d5700431cf199aa1ba217119e74a",
    "a89e9246b60b1daf04123eb36885c8cb494404ac38b8d3626942c8c2f08247ed":
        "a21ed08655925a2351600b96f363b2d94ef359ec754f766e0925adaa79d091bf",
}

DIRECTORY, REPARSE_POINT = 0x10, 0x400
SHARE_READ_WRITE = 0x3
DELETE, READ_CONTROL, SYNCHRONIZE = 0x10000, 0x20000, 0x100000
READ_DATA, WRITE_DATA, READ_ATTRIBUTES = 0x1, 0x2, 0x80
IN_USE_STATUSES = {0xC0000043, 0xC0000121}
GONE_STATUSES = {0xC0000034, 0xC000003A, 0xC0000056}

if sys.platform == "win32":
    from ctypes import wintypes as w

    KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
    NATIVE = ctypes.WinDLL("ntdll")

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", w.USHORT), ("MaximumLength", w.USHORT), ("Buffer", w.LPWSTR)]

    class ObjectAttributes(ctypes.Structure):
        _fields_ = [("Length", w.ULONG), ("RootDirectory", w.HANDLE), ("ObjectName", ctypes.POINTER(UnicodeString)),
                    ("Attributes", w.ULONG), ("SecurityDescriptor", w.LPVOID), ("SecurityQualityOfService", w.LPVOID)]

    class IoStatusBlock(ctypes.Structure):
        _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_void_p)]

    for _library, _name, _result, *_arguments in (
            (KERNEL, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE),
            (KERNEL, "CloseHandle", w.BOOL, w.HANDLE),
            (KERNEL, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD),
            (KERNEL, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD),
            (KERNEL, "GetProcessTimes", w.BOOL, w.HANDLE, *[ctypes.POINTER(ctypes.c_uint64)] * 4),
            (KERNEL, "GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD),
            (KERNEL, "GetLongPathNameW", w.DWORD, w.LPCWSTR, w.LPWSTR, w.DWORD),
            (KERNEL, "ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID),
            (KERNEL, "GetFileInformationByHandleEx", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD),
            (KERNEL, "SetFileInformationByHandle", w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD),
            (NATIVE, "RtlNtStatusToDosError", w.ULONG, ctypes.c_uint32),
            (NATIVE, "NtCreateFile", ctypes.c_uint32, ctypes.POINTER(w.HANDLE), w.DWORD,
             ctypes.POINTER(ObjectAttributes), ctypes.POINTER(IoStatusBlock), w.LPVOID, w.ULONG, w.ULONG, w.ULONG,
             w.ULONG, w.LPVOID, w.ULONG)):
        _function = getattr(_library, _name)
        _function.restype, _function.argtypes = _result, _arguments


class InUse(Exception):
    pass


class SkipCopy(Exception):
    pass


@dataclass
class Result:
    removed: list = field(default_factory=list)
    in_use: list = field(default_factory=list)
    failed: dict = field(default_factory=dict)
    freed: int = 0


@dataclass
class Entry:
    name: str
    attributes: int
    size: int
    created: int


def _last_error():
    return ctypes.WinError(ctypes.get_last_error())


def _long_path(path):
    buffer = ctypes.create_unicode_buffer(32768)
    if not KERNEL.GetLongPathNameW(path, buffer, len(buffer)):
        raise _last_error()
    return buffer.value


def _final_path(handle):
    buffer = ctypes.create_unicode_buffer(32768)
    if not KERNEL.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0):
        raise _last_error()
    path = buffer.value
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def _open_root(root):
    path = os.path.abspath(root)
    handle = KERNEL.CreateFileW(path, READ_DATA | READ_ATTRIBUTES, SHARE_READ_WRITE, None, 3, 0x02200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise _last_error()
    try:
        if _final_path(handle).casefold() != _long_path(path).casefold():
            raise OSError(f"{path} is redirected to another folder")
        if _basic_info(handle)[1] & REPARSE_POINT:
            raise OSError(f"{path} is a link")
    except BaseException:
        KERNEL.CloseHandle(handle)
        raise
    return handle


def _basic_info(handle):
    buffer = ctypes.create_string_buffer(40)
    if not KERNEL.GetFileInformationByHandleEx(handle, 0, buffer, len(buffer)):
        raise _last_error()
    return struct.unpack_from("<Q24xI", buffer)


def _open_child(parent, name, top):
    text = ctypes.create_unicode_buffer(name)
    length = len(name.encode("utf-16-le"))
    unicode_name = UnicodeString(length, length + 2, ctypes.cast(text, w.LPWSTR))
    attributes = ObjectAttributes(ctypes.sizeof(ObjectAttributes), parent, ctypes.pointer(unicode_name), 0x1000, None, None)
    handle, status = w.HANDLE(), IoStatusBlock()
    access = DELETE | READ_CONTROL | SYNCHRONIZE | READ_DATA | WRITE_DATA | READ_ATTRIBUTES
    code = NATIVE.NtCreateFile(
        ctypes.byref(handle), access,
        ctypes.byref(attributes), ctypes.byref(status), None, 0, SHARE_READ_WRITE if top else 0, 1, 0x200020, None, 0)
    if code in IN_USE_STATUSES:
        raise InUse(name)
    if code in GONE_STATUSES:
        raise SkipCopy(name)
    if code & 0x80000000:
        raise ctypes.WinError(NATIVE.RtlNtStatusToDosError(code), f"{name}: status {code:#010x}")
    return handle.value


def _entries(handle):
    buffer = ctypes.create_string_buffer(65536)
    found, query = [], 15
    while KERNEL.GetFileInformationByHandleEx(handle, query, buffer, len(buffer)):
        query, offset = 14, 0
        while True:
            following, created = struct.unpack_from("<I4xQ", buffer, offset)
            size, = struct.unpack_from("<Q", buffer, offset + 40)
            attributes, length = struct.unpack_from("<II", buffer, offset + 56)
            name = buffer.raw[offset + 68:offset + 68 + length].decode("utf-16-le", "surrogatepass")
            if name not in (".", ".."):
                found.append(Entry(name, attributes, size, created))
            if not following:
                break
            offset += following
    if ctypes.get_last_error() != 18:
        raise _last_error()
    return found


def _owner_running(pid, created):
    process = KERNEL.OpenProcess(0x101000, False, pid)
    if not process:
        return ctypes.get_last_error() != 87
    try:
        if KERNEL.WaitForSingleObject(process, 0) == 0:
            return False
        times = [ctypes.c_uint64() for _ in range(4)]
        if not KERNEL.GetProcessTimes(process, *map(ctypes.byref, times)):
            return True
        return times[0].value <= created
    finally:
        KERNEL.CloseHandle(process)


def _order(entry):
    name = entry.name.casefold()
    return (bool(entry.attributes & DIRECTORY), not (name.startswith("python") and name.endswith(".dll")),
            name not in IDENTIFIERS, not name.endswith((".dll", ".pyd", ".exe")), name)


def _own_sids():
    import pywintypes
    import win32api
    import win32con
    import win32security

    try:
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            return (win32security.GetTokenInformation(token, win32security.TokenUser)[0],
                    win32security.GetTokenInformation(token, win32security.TokenOwner))
        finally:
            token.Close()
    except (OSError, pywintypes.error):
        return ()


def _owner(handle):
    import pywintypes
    import win32security

    try:
        security = win32security.GetSecurityInfo(handle, win32security.SE_FILE_OBJECT,
                                                win32security.OWNER_SECURITY_INFORMATION)
        return security.GetSecurityDescriptorOwner()
    except (OSError, pywintypes.error):
        return None


def _beamer_files(children):
    files = {item.name.casefold() for item in children if not item.attributes & (DIRECTORY | REPARSE_POINT)}
    return IDENTIFIERS <= files and any(re.fullmatch(r"python[0-9]+t?\.dll", name) for name in files)


def _digest(handle):
    digest, buffer, count = hashlib.sha256(), ctypes.create_string_buffer(1 << 20), w.DWORD()
    while True:
        if not KERNEL.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
            raise _last_error()
        if not count.value:
            return digest.hexdigest()
        digest.update(memoryview(buffer)[:count.value])


def fingerprint(files):
    lines = sorted(f"{path.casefold()}\0{digest}\n" for path, digest in files.items())
    return hashlib.sha256("".join(lines).encode("utf-8", "surrogatepass")).hexdigest()


def _released_library(folder, children):
    library = next((item for item in children if item.name.casefold() == LIBRARY
                    and not item.attributes & (DIRECTORY | REPARSE_POINT)), None)
    if library is None:
        return False
    handle = _open_child(folder, library.name, False)
    try:
        return not _basic_info(handle)[1] & REPARSE_POINT and _digest(handle) in RELEASED_HELPERS
    finally:
        KERNEL.CloseHandle(handle)


def _claim(parent, entry, held, rest, owners, files=None, path=""):
    top = not held
    handle = _open_child(parent, entry.name, top)
    held.append(handle)
    created, attributes = _basic_info(handle)
    if attributes & REPARSE_POINT:
        raise OSError(f"{entry.name} is a link")
    if created != entry.created or (attributes ^ entry.attributes) & DIRECTORY:
        raise SkipCopy(entry.name)
    owner = _owner(handle)
    if owner is None or owner not in owners:
        raise SkipCopy(entry.name)
    size = 0
    if attributes & DIRECTORY:
        children = _entries(handle)
        if top and not (_beamer_files(children) if files is None else _released_library(handle, children)):
            raise SkipCopy(entry.name)
        for child in sorted(children, key=_order):
            rest()
            size += child.size + _claim(handle, child, held, rest, (owner,), files, f"{path}{child.name}/")
    elif files is not None:
        files[path[:-1]] = _digest(handle)
    return size


def _remove(root, entry, rest, released):
    owners = _own_sids()
    if not owners:
        raise SkipCopy(entry.name)
    held = []
    try:
        files = {} if released else None
        size = _claim(root, entry, held, rest, owners, files)
        if released and fingerprint(files) != RELEASED_HELPERS.get(files.get(LIBRARY)):
            raise SkipCopy(entry.name)
        while held:
            rest()
            if not KERNEL.SetFileInformationByHandle(held[-1], 4, ctypes.byref(ctypes.c_ubyte(1)), 1):
                raise _last_error()
            KERNEL.CloseHandle(held.pop())
        return size
    finally:
        while held:
            KERNEL.CloseHandle(held.pop())


def sweep(root, keep=(), pause=0, copy_pause=0, sleep=time.sleep, released=False):
    result = Result()
    keep = {name.casefold() for name in keep}
    try:
        folder = _open_root(root)
    except FileNotFoundError:
        return result
    except OSError as error:
        result.failed[str(root)] = str(error)
        return result
    try:
        for entry in _entries(folder):
            match = NAME.fullmatch(entry.name)
            if match is None or not entry.attributes & DIRECTORY or entry.name.casefold() in keep:
                continue
            try:
                if _owner_running(int(match[1], 16), entry.created):
                    raise InUse(entry.name)
                result.freed += _remove(folder, entry, lambda: sleep(pause) if pause else None, released)
                result.removed.append(entry.name)
            except InUse:
                result.in_use.append(entry.name)
            except SkipCopy:
                continue
            except OSError as error:
                if not released:
                    result.failed[entry.name] = str(error)
            if copy_pause:
                sleep(copy_pause)
    except OSError as error:
        result.failed[str(root)] = str(error)
    finally:
        KERNEL.CloseHandle(folder)
    return result


def roots():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return []
    if portable_runtime.enabled():
        return [portable_runtime.data_path() / "tmp"]
    base = os.environ.get("LOCALAPPDATA", "")
    return [Path(base) / "Beamer" / "Runtime"] if os.path.isabs(base) else []


def helper_roots():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return []
    if portable_runtime.enabled():
        return [portable_runtime.data_path() / "tmp"]
    import win32api

    return [Path(win32api.GetTempPath())]


def _clear(folders, **options):
    keep = [Path(getattr(sys, "_MEIPASS", "")).name]
    total = Result()
    for folder in folders:
        result = sweep(folder, keep=keep, **options)
        total.removed += result.removed
        total.in_use += result.in_use
        total.failed.update(result.failed)
        total.freed += result.freed
    if total.removed:
        LOGGER.info("Removed %d unused unpacked copies of Beamer (%d MB)", len(total.removed), total.freed // 1_000_000)
    if total.failed:
        LOGGER.warning("Could not remove %d unpacked copies of Beamer; trying again next time: %s", len(total.failed),
                       "; ".join(f"{name}: {reason}" for name, reason in list(total.failed.items())[:3]))
    return total


def clear(folders, **options):
    return not _clear(folders, **options).failed


def _is_elevated():
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
    finally:
        token.Close()


def _profile(sid):
    import win32api
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PROFILES + "\\" + sid, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        value = str(winreg.QueryValueEx(key, "ProfileImagePath")[0])
    if value[:13].casefold() == "%systemdrive%":
        value = win32api.GetWindowsDirectory()[:2] + value[13:]
    if "%" in value or not re.match(r"[A-Za-z]:\\[^\\]", value) or ".." in value.split("\\"):
        raise OSError(f"{value} is not a local profile folder")
    return Path(value)


def clear_for_uninstall(arguments):
    try:
        if len(arguments) != 2 or arguments[0] != "--user-sid" or not USER_SID.fullmatch(arguments[1]):
            LOGGER.error("Unpacked copies were kept: the uninstaller did not name one user")
            return REFUSED
        if not _is_elevated():
            LOGGER.error("Unpacked copies were kept: this step needs administrator permission")
            return REFUSED
        root = _profile(arguments[1]) / "AppData" / "Local" / "Beamer" / "Runtime"
    except Exception:
        LOGGER.exception("Unpacked copies were kept: the user's folder could not be found")
        return REFUSED
    try:
        result = _clear([root])
    except Exception:
        LOGGER.exception("Could not clear unpacked copies of Beamer")
        return LEFT
    return LEFT if result.failed or result.in_use else CLEARED


def start(delay=START_DELAY, wait=time.sleep):
    def run():
        try:
            wait(delay)
            clear(folders, pause=FILE_PAUSE, copy_pause=COPY_PAUSE)
            clear(helper_roots(), pause=FILE_PAUSE, copy_pause=COPY_PAUSE, released=True)
        except Exception:
            LOGGER.exception("Could not look for unpacked copies of Beamer")

    try:
        folders = roots()
        if not folders:
            return None
        thread = threading.Thread(target=run, name="Beamer-runtime-leftovers", daemon=True)
        thread.start()
        return thread
    except (OSError, RuntimeError):
        LOGGER.exception("Could not look for unpacked copies of Beamer")
        return None
