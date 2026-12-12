"""Gives Beamer back normal memory and disk priority on Windows.

Beamer starts at sign-in from a scheduled task. A task at Task Scheduler's default priority (7)
starts its program as a background job: below-normal CPU, low disk priority and low memory
priority, and the children inherit all three.

Low memory priority means Windows takes Beamer's pages first when the PC is short of memory. Low
disk priority means the pages then come back behind every other program's reads. They come back
with the GIL held, so every thread stalls for one to three seconds, and the far side refuses the
switch, resets the link and sends the pointer home.

`win_app/autostart_win.py` registers the task at normal priority, but a task written by an earlier
version keeps priority 7, so the running process corrects itself here as well. Threads already
running follow the process. A hard minimum working set does not prevent the cut.
"""

import ctypes
import logging
import sys

LOGGER = logging.getLogger("Beamer")
MEMORY_PRIORITY_NORMAL = 5
IO_PRIORITY_NORMAL = 2
_PROCESS_MEMORY_PRIORITY = 0  # PROCESS_INFORMATION_CLASS.ProcessMemoryPriority
_PROCESS_IO_PRIORITY = 33     # PROCESSINFOCLASS.ProcessIoPriority; the Win32 API has no call for it


def _libraries():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    ntdll.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
                                                ctypes.c_void_p]
    ntdll.NtSetInformationProcess.restype = ctypes.c_long
    ntdll.NtSetInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    return kernel32, ntdll


def read():
    """This process's (memory priority, disk priority). Raises OSError when Windows refuses."""
    kernel32, ntdll = _libraries()
    process = kernel32.GetCurrentProcess()
    memory, disk = ctypes.c_uint32(), ctypes.c_uint32()
    if not kernel32.GetProcessInformation(process, _PROCESS_MEMORY_PRIORITY, ctypes.byref(memory), 4):
        raise ctypes.WinError(ctypes.get_last_error())
    status = ntdll.NtQueryInformationProcess(process, _PROCESS_IO_PRIORITY, ctypes.byref(disk), 4, None)
    if status < 0:
        raise OSError(f"Windows would not report the disk priority (status {status & 0xFFFFFFFF:#x})")
    return memory.value, disk.value


def raise_to_normal():
    """Raises whichever of the two is below normal and returns what they were. Never lowers one."""
    kernel32, ntdll = _libraries()
    process = kernel32.GetCurrentProcess()
    memory, disk = read()
    if memory < MEMORY_PRIORITY_NORMAL:
        value = ctypes.c_uint32(MEMORY_PRIORITY_NORMAL)
        if not kernel32.SetProcessInformation(process, _PROCESS_MEMORY_PRIORITY, ctypes.byref(value), 4):
            raise ctypes.WinError(ctypes.get_last_error())
    if disk < IO_PRIORITY_NORMAL:
        value = ctypes.c_uint32(IO_PRIORITY_NORMAL)
        status = ntdll.NtSetInformationProcess(process, _PROCESS_IO_PRIORITY, ctypes.byref(value), 4)
        if status < 0:
            raise OSError(f"Windows would not raise the disk priority (status {status & 0xFFFFFFFF:#x})")
    return memory, disk


def restore() -> None:
    """Called once at start. A refusal costs the protection, never the start."""
    if sys.platform != "win32":
        return
    try:
        memory, disk = raise_to_normal()
    except Exception as exc:  # Nothing here is worth a Beamer that does not start.
        LOGGER.warning("Could not give Beamer normal memory and disk priority; "
                       "a busy PC may answer late: %s", exc)
        return
    if memory < MEMORY_PRIORITY_NORMAL or disk < IO_PRIORITY_NORMAL:
        LOGGER.info("Beamer started as a background job (memory priority %d, disk priority %d); "
                    "raised to normal (%d, %d)", memory, disk, MEMORY_PRIORITY_NORMAL, IO_PRIORITY_NORMAL)
