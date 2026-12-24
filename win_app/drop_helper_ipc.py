"""Local same-user pipe and a shell-token process, never a network or shell command.

The job contains PyInstaller's bootloader AND child, so authentication and cleanup also work
for one-file builds. File access uses the captured Medium token on every worker operation.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as wt
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import uuid

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32job
import win32pipe
import win32process
import win32security

from core.drop_helper_protocol import MAX_FRAME, decode, encode

KERNEL = ctypes.WinDLL('kernel32', use_last_error=True)
HELPER_EXIT_SECONDS = 3
for _name in ('GetNamedPipeClientProcessId', 'GetNamedPipeServerProcessId'):
    _function = getattr(KERNEL, _name)
    _function.argtypes = [wt.HANDLE, ctypes.POINTER(wt.ULONG)]
    _function.restype = wt.BOOL

KERNEL.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
KERNEL.CreateJobObjectW.restype = wt.HANDLE
KERNEL.CancelIoEx.argtypes = [wt.HANDLE, wt.LPVOID]
KERNEL.CancelIoEx.restype = wt.BOOL


def cancel_pipe(pipe):
    if not KERNEL.CancelIoEx(int(pipe), None):
        error = ctypes.get_last_error()
        if error != 1168:  # ERROR_NOT_FOUND: no operation remains pending.
            raise ctypes.WinError(error)


def private_job():
    # Pywin32's WCHAR typemap rejects None; the native API accepts a nameless job.
    handle = KERNEL.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return pywintypes.HANDLE(handle)


def pipe_pid(pipe, client):
    pid = wt.ULONG()
    function = KERNEL.GetNamedPipeClientProcessId if client else KERNEL.GetNamedPipeServerProcessId
    if not function(int(pipe), ctypes.byref(pid)):
        raise ctypes.WinError(ctypes.get_last_error())
    return pid.value


def token_identity(token):
    sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    integrity = win32security.GetTokenInformation(token, win32security.TokenIntegrityLevel)
    # Pywin32 returns the mandatory-label SID, not TOKEN_MANDATORY_LABEL's tuple.
    if isinstance(integrity, tuple):
        integrity = integrity[0]
    return (win32security.ConvertSidToStringSid(sid),
            win32security.GetTokenInformation(token, win32security.TokenSessionId),
            integrity.GetSubAuthority(integrity.GetSubAuthorityCount() - 1))


def medium_token():
    current = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        own = token_identity(current)
        if own[2] == 0x2000:
            return win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE | win32con.TOKEN_ASSIGN_PRIMARY)
        # Never use an arbitrary explorer.exe (another account/session may own it).
        get_shell = ctypes.WinDLL('user32', use_last_error=True).GetShellWindow
        get_shell.argtypes, get_shell.restype = [], wt.HWND
        shell = get_shell()
        if not shell:
            raise OSError('No interactive shell for the drop helper')
        _, pid = win32process.GetWindowThreadProcessId(shell)
        process = win32api.OpenProcess(0x1000, False, pid)
        try:
            token = win32security.OpenProcessToken(process,
                win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE | win32con.TOKEN_ASSIGN_PRIMARY)
        finally:
            process.Close()
        identity = token_identity(token)
        if identity[:2] != own[:2] or identity[2] != 0x2000:
            token.Close()
            raise OSError('Drop helper shell must be the same user/session at Medium integrity')
        try:
            # Secondary Logon also needs adjustment rights on its private primary-token copy.
            return win32security.DuplicateTokenEx(token, win32security.SecurityImpersonation,
                win32con.TOKEN_QUERY | win32con.TOKEN_DUPLICATE | win32con.TOKEN_ASSIGN_PRIMARY |
                win32con.TOKEN_ADJUST_DEFAULT | win32con.TOKEN_ADJUST_SESSIONID,
                win32security.TokenPrimary)
        finally:
            token.Close()
    finally:
        current.Close()


def desktop_name():
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetThreadDesktop.argtypes = [wt.DWORD]
    user32.GetThreadDesktop.restype = wt.HANDLE
    user32.GetUserObjectInformationW.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD,
                                                 ctypes.POINTER(wt.DWORD)]
    name, needed = ctypes.create_unicode_buffer(256), wt.DWORD()
    desktop = user32.GetThreadDesktop(win32api.GetCurrentThreadId())
    if not user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    return 'winsta0\\' + name.value


def launch(token, command, job, creation_flags=0):
    own_token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        already_medium = token_identity(own_token)[2] == 0x2000
    finally:
        own_token.Close()
    if already_medium:
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = desktop_name()
        flags = 0x4 | creation_flags | (0 if creation_flags & 0x10 else 0x08000000)
        handle, thread, _, _ = win32process.CreateProcess(command[0], subprocess.list2cmdline(command),
            None, None, False, flags | 0x400,
            dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1'), str(Path(command[0]).parent), startup)
        try:
            win32job.AssignProcessToJobObject(job, handle)
            win32process.ResumeThread(thread)
        except BaseException:
            win32api.TerminateProcess(handle, 1)
            handle.Close()
            raise
        finally:
            thread.Close()
        return handle
    class Startup(ctypes.Structure):
        _fields_ = [('cb', wt.DWORD), ('reserved', wt.LPWSTR), ('desktop', wt.LPWSTR),
                    ('title', wt.LPWSTR), ('x', wt.DWORD), ('y', wt.DWORD), ('w', wt.DWORD),
                    ('h', wt.DWORD), ('xc', wt.DWORD), ('yc', wt.DWORD), ('fill', wt.DWORD),
                    ('flags', wt.DWORD), ('show', wt.WORD), ('reserved2size', wt.WORD),
                    ('reserved2', ctypes.c_void_p), ('stdin', wt.HANDLE), ('stdout', wt.HANDLE),
                    ('stderr', wt.HANDLE)]
    class Process(ctypes.Structure):
        _fields_ = [('process', wt.HANDLE), ('thread', wt.HANDLE), ('pid', wt.DWORD), ('tid', wt.DWORD)]
    startup, process = Startup(), Process()
    startup.cb, startup.desktop = ctypes.sizeof(startup), desktop_name()
    environment = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1')
    block = ctypes.create_unicode_buffer('\0'.join(f'{key}={value}' for key, value in
        sorted(environment.items(), key=lambda item: item[0].upper())) + '\0\0')
    create = ctypes.WinDLL('advapi32', use_last_error=True).CreateProcessWithTokenW
    create.argtypes = [wt.HANDLE, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, wt.LPVOID,
                       wt.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(Process)]
    create.restype = wt.BOOL
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    flags = 0x4 | creation_flags | (0 if creation_flags & 0x10 else 0x08000000)
    if not create(int(token), 0, command[0], line, flags | 0x400, block,
                  str(Path(command[0]).parent), ctypes.byref(startup), ctypes.byref(process)):
        raise ctypes.WinError(ctypes.get_last_error())
    handle = pywintypes.HANDLE(process.process)
    thread = pywintypes.HANDLE(process.thread)
    try:
        win32job.AssignProcessToJobObject(job, handle)
        win32process.ResumeThread(thread)
    except BaseException:
        win32api.TerminateProcess(handle, 1)
        handle.Close()
        raise
    finally:
        thread.Close()
    return handle


class Channel:
    def __init__(self, pipe):
        self.pipe = pipe
        self.lock, self.operation_lock = threading.Lock(), threading.Lock()
        self.pending, self.closed = [], False

    def perform(self, function, *args):
        operation = pywintypes.OVERLAPPED()
        operation.hEvent = win32event.CreateEvent(None, True, False, None)
        started = False
        try:
            with self.operation_lock:
                if self.closed:
                    raise OSError('Drop helper pipe is closed')
                result = function(self.pipe, *args, operation)
                status = result if isinstance(result, int) else result[0]
                if status == 535:  # ConnectNamedPipe: client connected before the call.
                    return result, 0
                if status == 234:
                    raise ValueError('Drop helper frame exceeds the message limit')
                self.pending.append(operation)
                started = True
            win32event.WaitForSingleObject(operation.hEvent, win32event.INFINITE)
            return result, win32file.GetOverlappedResult(self.pipe, operation, False)
        finally:
            with self.operation_lock:
                if started:
                    self.pending.remove(operation)
                operation.hEvent.Close()

    def send(self, message):
        with self.lock:
            raw = encode(message)
            self.perform(win32file.WriteFile, raw)

    def read(self):
        # Message-mode reads refuse oversize frames (ERROR_MORE_DATA), never concatenate them.
        raw = win32file.AllocateReadBuffer(MAX_FRAME)
        _, count = self.perform(win32file.ReadFile, raw)
        return decode(bytes(raw[:count]))

    def close(self):
        with self.operation_lock:
            if self.closed:
                return
            self.closed = True
            cancel_pipe(self.pipe)
            # Cancellation is asynchronous: buffers/events remain owned until completion.
            for operation in self.pending:
                win32event.WaitForSingleObject(operation.hEvent, win32event.INFINITE)
            self.pipe.Close()


def end_job(job):
    deadline = time.monotonic() + HELPER_EXIT_SECONDS
    try:
        while (win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)['ActiveProcesses']
               and time.monotonic() < deadline):
            time.sleep(0.05)
    except (OSError, pywintypes.error):
        pass
    finally:
        job.Close()


class DropHelper:
    def __init__(self):
        self.token = medium_token()
        self.job = self.process = self.channel = self.pipe = None
        self.events = queue.Queue(maxsize=32)
        self.closed = threading.Event()
        self.ready = threading.Event()
        self.close_lock = threading.Lock()
        self.outgoing = queue.Queue(maxsize=1)
        self.stop = win32event.CreateEvent(None, True, False, None)
        self.error = None
        self.started = time.monotonic()
        try:
            self.job = private_job()
            info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
            info['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)
            name = r'\\.\pipe\BeamerDrop-' + uuid.uuid4().hex
            sid, _, _ = token_identity(self.token)
            attributes = pywintypes.SECURITY_ATTRIBUTES()
            attributes.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                f'D:P(A;;GA;;;{sid})S:(ML;;NW;;;ME)', 1)
            self.pipe = win32pipe.CreateNamedPipe(name, win32pipe.PIPE_ACCESS_DUPLEX | 0x00080000 |
                win32file.FILE_FLAG_OVERLAPPED,
                win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT | 0x8,
                1, MAX_FRAME, MAX_FRAME, 0, attributes)
            self.channel = Channel(self.pipe)
            if getattr(sys, 'frozen', False):
                command = [str(Path(sys.executable).with_name('BeamerDropHelper.exe'))]
            else:
                python = Path(sys.executable)
                windowless = python.with_name('pythonw.exe')
                command = [str(windowless if windowless.exists() else python),
                           str(Path(__file__).with_name('drop_helper_main.py'))]
            command += [name, str(os.getpid())]
            self.process = launch(self.token, command, self.job)
            threading.Thread(target=self._connect, name='Beamer-drop-pipe', daemon=True).start()
            threading.Thread(target=self._watch, name='Beamer-drop-lifetime', daemon=True).start()
        except BaseException:
            self.close()
            raise

    @contextmanager
    def source_context(self):
        # Never fall back to the elevated identity if the helper or token is unavailable.
        if self.closed.is_set():
            raise OSError('Drop helper is closed')
        win32security.ImpersonateLoggedOnUser(self.token)
        try:
            yield
        finally:
            try:
                win32security.RevertToSelf()
            except pywintypes.error:
                os._exit(1)

    def _watch(self):
        # Blocks on the helper's exit or close(); wakes on its own only at the connection deadline.
        process = None
        try:
            with self.close_lock:
                if self.closed.is_set():
                    return
                current = win32api.GetCurrentProcess()
                process = win32api.DuplicateHandle(current, self.process, current, 0, False,
                                                   win32con.DUPLICATE_SAME_ACCESS)
            while not self.closed.is_set():
                if self.ready.is_set():
                    wait = win32event.INFINITE
                else:
                    wait = max(0, round((self.started + 10 - time.monotonic()) * 1000) + 1)
                signalled = win32event.WaitForMultipleObjects([process, self.stop], False, wait)
                if signalled == win32event.WAIT_OBJECT_0:
                    self.error = 'Drop helper exited'
                    break
                if signalled == win32event.WAIT_OBJECT_0 + 1:
                    break
                if not self.ready.is_set() and time.monotonic() - self.started > 10:
                    self.error = 'Drop helper did not connect within ten seconds'
                    break
        except (OSError, pywintypes.error):
            self.error = 'Drop helper process became unavailable'
        finally:
            if process is not None:
                process.Close()
            self.close()

    def _connect(self):
        try:
            self.channel.perform(win32pipe.ConnectNamedPipe)
            with self.close_lock:
                if self.closed.is_set():
                    return
                pid = pipe_pid(self.pipe, True)
                process = win32api.OpenProcess(0x1000, False, pid)
                try:
                    token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
                    try:
                        if not win32job.IsProcessInJob(process, self.job) or token_identity(token) != token_identity(self.token):
                            raise OSError('Untrusted drop helper pipe client')
                    finally:
                        token.Close()
                finally:
                    process.Close()
                threading.Thread(target=self._write, name='Beamer-drop-state', daemon=True).start()
                self.ready.set()
            while not self.closed.is_set():
                self.events.put_nowait(self.channel.read())
        except (OSError, pywintypes.error, RuntimeError, ValueError, queue.Full) as error:
            self.error = str(error)
            self._wake()

    def _write(self):
        try:
            while not self.closed.is_set():
                message = self.outgoing.get()
                if message is not None:
                    self.channel.send(message)
        except (OSError, pywintypes.error, ValueError) as error:
            self.error = str(error)
            self._wake()

    def state(self, message):
        if not self.ready.is_set() and time.monotonic() - self.started > 10:
            self.error = 'Drop helper did not connect within ten seconds'
            self._wake()
        if self.closed.is_set():
            raise OSError(self.error or 'Drop helper is closed')
        try:
            self.outgoing.put_nowait(message)
        except queue.Full:
            try:
                self.outgoing.get_nowait()
            except queue.Empty:
                pass
            self.outgoing.put_nowait(message)

    def _wake(self):
        # Nothing polls `closed`: wake the lifetime watcher and the writer blocked on an empty queue.
        self.closed.set()
        win32event.SetEvent(self.stop)
        try:
            self.outgoing.put_nowait(None)
        except queue.Full:
            pass

    def close(self):
        self._wake()
        # Closing the job kills every helper descendant even if its event loop is stuck in OLE.
        with self.close_lock:
            job, self.job = self.job, None
            for name in ('process', 'pipe', 'token'):
                handle = getattr(self, name, None)
                if handle is not None:
                    try:
                        if name == 'pipe':
                            self.channel.close()
                        else:
                            handle.Close()
                    except (OSError, pywintypes.error):
                        pass
                    setattr(self, name, None)
            if job is not None:
                self.finishing = threading.Thread(target=end_job, args=(job,), name='Beamer-drop-exit', daemon=False)
                try:
                    self.finishing.start()
                except RuntimeError:
                    end_job(job)
