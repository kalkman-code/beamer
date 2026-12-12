"""Explorer has no authority to read files with Beamer's elevated identity."""
from contextlib import contextmanager
import os

import pywintypes
import win32api
import win32con
import win32security

from drop_helper_ipc import medium_token, pipe_pid, token_identity


def connection_allowed(handle):
    try:
        process = win32api.OpenProcess(0x1000, False, pipe_pid(handle, True))
        try:
            client = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
        finally:
            process.Close()
        try:
            own = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
            try:
                identity = token_identity(client)
                return identity[:2] == token_identity(own)[:2] and identity[2] >= 0x2000
            finally:
                own.Close()
        finally:
            client.Close()
    except (OSError, pywintypes.error):
        return False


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
