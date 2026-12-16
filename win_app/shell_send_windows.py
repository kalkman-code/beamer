"""Explorer has no authority to read files with Beamer's elevated identity."""
from contextlib import contextmanager
import os
import re
import sys

import pywintypes
import win32api
import win32con
import win32security

from core.i18n import tr
from drop_helper_ipc import medium_token, pipe_pid, token_identity


def connection_scope(handle, *, server=False, pid=None):
    """Only quit may cross sessions. Check the other end before sending or dispatching."""
    try:
        peer_pid = pipe_pid(handle, not server)
        if pid is not None and peer_pid != pid:
            return None
        process = win32api.OpenProcess(0x1000, False, peer_pid)
        try:
            peer = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        finally:
            process.Close()
        try:
            own = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
            try:
                identity = token_identity(peer)
                current = token_identity(own)
                if identity[0] != current[0] or identity[2] < 0x2000:
                    return None
                return 'session' if identity[1] == current[1] else 'quit'
            finally:
                own.Close()
        finally:
            peer.Close()
    except (OSError, pywintypes.error):
        return None


def quit_listeners(local_name, suffix):
    # Windows named pipes are machine-wide. Keep installed and portable copies separate.
    pattern = re.compile(r'Beamer\.Receiver\.[0-9]+' + re.escape(suffix))
    names = [name for name in os.listdir(r'\\.\pipe') if pattern.fullmatch(name)]
    return sorted(names, key=lambda name: name != local_name)


def report_quit_failure(reason):
    message = tr('Beamer could not confirm quit. {reason}. '
                 'Choose Quit from the Beamer tray menu in its Windows session.').format(reason=reason)
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)
        return
    # PyInstaller windowed builds have no Python stderr, even with a redirected handle.
    import win32console
    import win32file
    try:
        handle = win32api.GetStdHandle(-12)  # STD_ERROR_HANDLE
        if handle:
            win32file.WriteFile(handle, (message + '\r\n').encode('utf-8'))
            return
    except (OSError, pywintypes.error):
        pass
    try:
        win32console.AttachConsole(-1)
        with open('CONOUT$', 'w') as console:
            print(message, file=console)
    except (OSError, pywintypes.error):
        pass


@contextmanager
def source_context():
    token = medium_token()
    try:
        win32security.ImpersonateLoggedOnUser(token)
        try:
            yield
        finally:
            try:
                win32security.RevertToSelf()
            except (OSError, pywintypes.error):
                os._exit(1)
    finally:
        token.Close()
