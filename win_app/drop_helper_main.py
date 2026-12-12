"""Medium-integrity drop surfaces only. No settings, network, transfer or injection authority."""
import os
from pathlib import Path
import queue
import sys
import threading

if not getattr(sys, 'frozen', False):
    # After this folder, not before it: the repository root holds the Mac app's theme.py.
    sys.path.append(str(Path(__file__).resolve().parent.parent))

import win32api
import pywintypes
import win32con
import win32event
import win32file
import win32pipe
import win32security
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

from core.drop_helper_protocol import encode, paths_message, state_message
from file_drag_selection import windows_drag_paths
from drop_helper_ipc import Channel, pipe_pid, token_identity
import theme


class Target(QWidget):
    def __init__(self, owner):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.owner = owner
        self.entered = []
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowOpacity(.01)
        self.setAcceptDrops(True)

    @theme.qt_override
    def dragEnterEvent(self, event):
        paths = windows_drag_paths(event.mimeData())
        if paths:
            try:
                if not self.owner.paths(paths):
                    return
            except ValueError:
                return
            self.entered = paths
            event.setDropAction(Qt.CopyAction)
            event.accept()

    @theme.qt_override
    def dragMoveEvent(self, event):
        event.setDropAction(Qt.CopyAction)
        event.accept()

    @theme.qt_override
    def dragLeaveEvent(self, event):
        self.entered = []
        self.owner.paths([])

    @theme.qt_override
    def dropEvent(self, event):
        self.entered = []
        self.owner.paths([])
        event.ignore()


class Surfaces(QObject):
    changed = Signal()

    def __init__(self, app, channel, parent):
        super().__init__()
        self.app, self.channel, self.parent = app, channel, parent
        self.generation, self.targets = 0, []
        self.incoming, self.outgoing = queue.Queue(maxsize=32), queue.Queue(maxsize=32)
        self.failed = threading.Event()
        self.changed.connect(self.tick, Qt.QueuedConnection)
        threading.Thread(target=self.read, daemon=True).start()
        threading.Thread(target=self.write, daemon=True).start()
        threading.Thread(target=self.watch_parent, daemon=True).start()

    def fail(self):
        # Nothing polls the failure flag: wake the writer and the Qt thread, which quits in tick().
        self.failed.set()
        try:
            self.outgoing.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.changed.emit()
        except RuntimeError:
            pass

    def watch_parent(self):
        win32event.WaitForSingleObject(self.parent, win32event.INFINITE)
        self.fail()

    def paths(self, paths):
        message = dict(kind='paths', generation=self.generation, paths=paths)
        paths_message(message, self.generation)
        try:
            encode(message)
        except ValueError:
            notice = dict(kind='notice', generation=self.generation, reason='selection_too_large')
            while True:
                try:
                    self.outgoing.put_nowait(notice)
                    break
                except queue.Full:
                    try:
                        self.outgoing.get_nowait()
                    except queue.Empty:
                        continue
            return False
        try:
            self.outgoing.put_nowait(message)
        except queue.Full:
            self.fail()
            return False
        return True

    def read(self):
        try:
            while not self.failed.is_set():
                self.incoming.put_nowait(state_message(self.channel.read()))
                self.changed.emit()
        except (OSError, pywintypes.error, ValueError, queue.Full):
            self.fail()

    def write(self):
        try:
            while not self.failed.is_set():
                message = self.outgoing.get()
                if message is not None:
                    self.channel.send(message)
        except (OSError, pywintypes.error, ValueError):
            self.fail()

    def tick(self):
        if self.failed.is_set() or win32event.WaitForSingleObject(self.parent, 0) != win32con.WAIT_TIMEOUT:
            self.app.quit()
            return
        latest = None
        while True:
            try:
                latest = self.incoming.get_nowait()
            except queue.Empty:
                break
        if latest is None:
            return
        rectangles = latest['rects'] + ([latest['probe']] if latest['probe'] is not None else [])
        while len(self.targets) < len(rectangles):
            self.targets.append(Target(self))
        for index, target in enumerate(self.targets):
            if index < len(rectangles):
                target.setGeometry(*rectangles[index])
                target.show()
            else:
                target.entered = []
                target.hide()
        if latest['generation'] != self.generation:
            self.generation = latest['generation']
            # The carry home turns the edge target OLE is already inside into the probe.
            # Same window, so OLE never enters again; resend what it entered with under the new generation.
            point = QCursor.pos()
            self.paths(next((target.entered for target in self.targets
                             if target.entered and target.isVisible() and target.geometry().contains(point)), []))


def main():
    if len(sys.argv) != 3 or not sys.argv[1].startswith(r'\\.\pipe\BeamerDrop-'):
        return 2
    parent = win32api.OpenProcess(0x1000 | win32con.SYNCHRONIZE, False, int(sys.argv[2]))
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    parent_token = win32security.OpenProcessToken(parent, win32con.TOKEN_QUERY)
    pipe = channel = None
    try:
        own = token_identity(token)
        if own[2] != 0x2000 or own[:2] != token_identity(parent_token)[:2]:
            raise OSError('The drop helper requires Medium integrity and its own user/session')
        win32pipe.WaitNamedPipe(sys.argv[1], 5000)
        pipe = win32file.CreateFile(sys.argv[1], win32con.GENERIC_READ | win32con.GENERIC_WRITE,
            0, None, win32con.OPEN_EXISTING, win32file.FILE_FLAG_OVERLAPPED, None)
        if pipe_pid(pipe, False) != int(sys.argv[2]):
            raise OSError('Unexpected drop helper pipe server')
        win32pipe.SetNamedPipeHandleState(pipe, win32pipe.PIPE_READMODE_MESSAGE, None, None)
        app = QApplication([])
        app.setQuitOnLastWindowClosed(False)
        channel = Channel(pipe)
        surfaces = Surfaces(app, channel, parent)
        result = app.exec()
        surfaces.failed.set()
        return result
    finally:
        if channel is not None:
            channel.close()
            pipe = None
        for handle in (pipe, parent_token, token, parent):
            if handle is not None:
                handle.Close()


if __name__ == '__main__':
    sys.exit(main())
