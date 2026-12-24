"""Low frequency per-thread CPU and page-fault logging for desktop diagnostics."""

import ctypes
import ctypes.util
import logging
import os
import platform
import threading
import time

from core import log_repeat

if os.name != "nt":
    import resource

_mach_libc = None
_handle = None
_handle_lock = threading.Lock()


class _Extended(ctypes.Structure):
    _fields_ = [("user", ctypes.c_uint64), ("system", ctypes.c_uint64), ("cpu_usage", ctypes.c_int32),
                ("policy", ctypes.c_int32), ("run_state", ctypes.c_int32), ("flags", ctypes.c_int32),
                ("sleep_time", ctypes.c_int32), ("curpri", ctypes.c_int32), ("priority", ctypes.c_int32),
                ("maxpriority", ctypes.c_int32), ("name", ctypes.c_char * 64)]


class _Identifier(ctypes.Structure):
    _fields_ = [("thread_id", ctypes.c_uint64), ("handle", ctypes.c_uint64), ("dispatch", ctypes.c_uint64)]


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


def _windows_faults():
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_ulong]
    psapi.GetProcessMemoryInfo.restype = ctypes.c_int
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.PageFaultCount


def _faults():
    if os.name == "nt":
        return _windows_faults()
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_minflt + usage.ru_majflt


def _thread_times_windows():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenThread.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenThread.restype = ctypes.c_void_p
    kernel.GetThreadTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4
    kernel.GetThreadTimes.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    result = {}
    for thread in threading.enumerate():
        if thread.native_id is None:
            continue
        handle = kernel.OpenThread(0x0800, False, thread.native_id)
        if not handle:
            continue
        try:
            created, exited, kernel_time, user_time = (ctypes.c_ulonglong() for _ in range(4))
            if kernel.GetThreadTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                     ctypes.byref(kernel_time), ctypes.byref(user_time)):
                result[thread.native_id] = dict(name=thread.name or f"tid{thread.native_id}",
                                                cpu_ns=(kernel_time.value + user_time.value) * 100)
        finally:
            kernel.CloseHandle(handle)
    return result


def _linux_threads():
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    result = {}
    for entry in os.scandir("/proc/self/task"):
        if not entry.name.isdecimal():
            continue
        tid = int(entry.name)
        try:
            with open(os.path.join(entry.path, "stat"), encoding="ascii") as stream:
                stat = stream.read()
            fields = stat[stat.rfind(")") + 2:].split()
            ticks = int(fields[11]) + int(fields[12])
            with open(os.path.join(entry.path, "comm"), encoding="utf-8") as stream:
                name = stream.read().strip()
        except FileNotFoundError:
            continue
        result[tid] = dict(name=name or f"tid{tid}", cpu_ns=ticks * 1_000_000_000 // ticks_per_second)
    python_names = {thread.native_id: thread.name for thread in threading.enumerate()}
    for tid, value in result.items():
        value["name"] = python_names.get(tid) or value["name"] or f"tid{tid}"
    return result


def _get_mach_libc():
    global _mach_libc
    if _mach_libc is None:
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        libc.task_threads.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.POINTER(ctypes.c_uint)),
                                      ctypes.POINTER(ctypes.c_uint)]
        libc.thread_info.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
        libc.mach_port_deallocate.argtypes = [ctypes.c_uint, ctypes.c_uint]
        libc.vm_deallocate.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t]
        _mach_libc = libc
    return _mach_libc


def _mac_threads():
    libc = _get_mach_libc()
    task = ctypes.c_uint.in_dll(libc, "mach_task_self_").value
    array, count = ctypes.POINTER(ctypes.c_uint)(), ctypes.c_uint()
    if libc.task_threads(task, ctypes.byref(array), ctypes.byref(count)):
        raise OSError("task_threads failed")
    python_names = {thread.native_id: thread.name for thread in threading.enumerate()}
    result = {}
    try:
        for index in range(count.value):
            port = array[index]
            try:
                extended, identifier = _Extended(), _Identifier()
                size = ctypes.c_uint(ctypes.sizeof(extended) // 4)
                ok = not libc.thread_info(port, 5, ctypes.byref(extended), ctypes.byref(size))
                size = ctypes.c_uint(ctypes.sizeof(identifier) // 4)
                ok = ok and not libc.thread_info(port, 4, ctypes.byref(identifier), ctypes.byref(size))
                if ok:
                    tid = identifier.thread_id
                    os_name = extended.name.decode(errors="replace")
                    result[tid] = dict(name=python_names.get(tid) or os_name or f"tid{tid}",
                                       cpu_ns=extended.user + extended.system)
            finally:
                libc.mach_port_deallocate(task, port)
    finally:
        libc.vm_deallocate(task, ctypes.cast(array, ctypes.c_void_p), count.value * ctypes.sizeof(ctypes.c_uint))
    return result


def _sample():
    process_ns = time.process_time_ns()
    faults = _faults()
    if os.name == "nt":
        threads = _thread_times_windows()
    elif platform.system() == "Darwin":
        threads = _mac_threads()
    else:
        threads = _linux_threads()
    return time.monotonic(), process_ns, faults, threads


def _percent(delta, wall):
    return 100 * max(0, delta) / (wall * 1_000_000_000)


def _format_line(interval, previous, current):
    wall = max(current[0] - previous[0], 1e-9)
    process = _percent(current[1] - previous[1], wall)
    faults = max(0, current[2] - previous[2])
    values = []
    for tid, now in current[3].items():
        before = previous[3].get(tid, {}).get("cpu_ns", 0)
        cpu = _percent(now["cpu_ns"] - before, wall)
        if cpu >= .001:
            values.append((cpu, now["name"]))
    values.sort(key=lambda item: item[0], reverse=True)
    suffix = "".join(f" | {name} {cpu:.3f}%" for cpu, name in values)
    shown_interval = f"{interval:g}s"
    return f"thread cpu {shown_interval}: process {process:.3f}% faults {faults}{suffix}"


class Handle:
    def __init__(self, thread, stop_event):
        self._thread = thread
        self._stop_event = stop_event

    def stop(self):
        self._stop_event.set()
        if threading.current_thread() is not self._thread:
            self._thread.join()


def start(logger: logging.Logger, interval=600.0):
    global _handle
    with _handle_lock:
        if _handle is not None and _handle._thread.is_alive():
            return _handle
        stop_event = threading.Event()

        def run():
            def sample():
                try:
                    return _sample()
                except Exception as error:
                    logger.info("thread cpu sampler stopped: %s", error)
                    return None

            previous = sample()
            while not stop_event.wait(interval):
                log_repeat.flush_all()
                if previous is None:
                    continue
                current = sample()
                if current is not None:
                    logger.info(_format_line(interval, previous, current))
                previous = current

        thread = threading.Thread(target=run, name="Beamer-thread-cpu", daemon=True)
        _handle = Handle(thread, stop_event)
        thread.start()
        return _handle
