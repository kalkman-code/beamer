"""Stage Finder file promises beside their destination, then publish them atomically."""
import ctypes
import errno
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise OSError("The file promise was cancelled")


def _copy_file(source, destination, cancelled):
    source, destination = Path(source), Path(destination)
    if not stat.S_ISREG(source.lstat().st_mode):
        raise ValueError("Only regular received files can be promised")
    created = False
    try:
        with source.open("rb") as reader, destination.open("xb") as writer:
            created = True
            while True:
                _check_cancelled(cancelled)
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        shutil.copystat(source, destination, follow_symlinks=False)
        _copy_quarantine(source, destination)
        _check_cancelled(cancelled)
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise


def _copy_quarantine(source, destination):
    if sys.platform != "darwin":
        return
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    getter = libc.getxattr
    getter.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                       ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int)
    getter.restype = ctypes.c_ssize_t
    setter = libc.setxattr
    setter.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                       ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int)
    setter.restype = ctypes.c_int
    source_path, name = os.fsencode(source), b"com.apple.quarantine"
    length = getter(source_path, name, None, 0, 0, 0)
    if length < 0:
        code = ctypes.get_errno()
        if code == getattr(errno, "ENOATTR", 93):
            return
        raise OSError(code, os.strerror(code), str(source))
    value = ctypes.create_string_buffer(max(1, length))
    length = getter(source_path, name, value, len(value), 0, 0)
    if length < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source))
    if setter(os.fsencode(destination), name, value, length, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _copy_tree(source, destination, cancelled):
    source, destination = Path(source), Path(destination)
    if not stat.S_ISDIR(source.lstat().st_mode):
        raise ValueError("Only received folders can be promised as folders")
    _check_cancelled(cancelled)
    shutil.copytree(source, destination,
                    copy_function=lambda source_file, destination_file:
                    _copy_file(source_file, destination_file, cancelled))
    _check_cancelled(cancelled)


def _rename_exclusive(source, destination):
    if sys.platform != "darwin":
        raise OSError("Exclusive file promise publication requires macOS")
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    rename = libc.renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(destination), 0x00000004) != 0:
        code = ctypes.get_errno() or errno.EIO
        raise OSError(code, os.strerror(code), str(destination))


def copy_promise(source, destination, cancelled=None):
    """Copy a received file or folder without exposing partial output or replacing a target."""
    source, destination = Path(source), Path(destination)
    parent = destination.parent
    if not parent.is_dir():
        raise FileNotFoundError(str(parent))
    _check_cancelled(cancelled)
    with tempfile.TemporaryDirectory(prefix=".beamer-promise-", dir=parent) as temporary:
        staged = Path(temporary) / destination.name
        info = source.lstat()
        if stat.S_ISREG(info.st_mode):
            _copy_file(source, staged, cancelled)
        elif stat.S_ISDIR(info.st_mode):
            _copy_tree(source, staged, cancelled)
        else:
            raise ValueError("Only regular received files and folders can be promised")
        _check_cancelled(cancelled)
        _rename_exclusive(staged, destination)
