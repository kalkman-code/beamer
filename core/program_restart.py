import logging
import os
from pathlib import Path
import re
import sys
import time


LOGGER = logging.getLogger(__name__)
SETTLE_SECONDS = 5
POLL_MS = 1000
_UNFINISHED = re.compile(r"(?:\.dpkg-(?:new|tmp)|;[0-9a-f]{8})\Z")


def packaged():
    return sys.platform.startswith("linux") and bool(getattr(sys, "frozen", False))


class Program:
    def __init__(self, path):
        self.path = Path(path)
        self._started = self._identity()

    def _identity(self):
        try:
            found = os.stat(self.path)
        except OSError:
            return None
        return found.st_dev, found.st_ino

    def replaced(self):
        current = self._identity()
        return None not in (self._started, current) and current != self._started

    def settled(self):
        newest = 0
        try:
            for folder, _folders, names in os.walk(self.path.parent):
                for name in names:
                    if _UNFINISHED.search(name):
                        return False
                    newest = max(newest, os.lstat(os.path.join(folder, name)).st_ctime)
        except OSError:
            return False
        return not 0 <= time.time() - newest < SETTLE_SECONDS


RUNNING = Program(sys.executable)


class RestartWhenFree:
    def __init__(self, *, busy, restart, later, program=RUNNING):
        self.program, self._busy, self._restart, self._later = program, busy, restart, later
        self._waiting = False

    def opened(self):
        if packaged() and not self._waiting and self.program.replaced():
            LOGGER.info("Beamer's program files were replaced; restarting when free")
            self._waiting = True
            self._later(0, self._check)

    def _check(self):
        if not self.program.replaced():
            self._waiting = False
        elif self._busy() or not self.program.settled():
            self._later(POLL_MS, self._check)
        else:
            self._waiting = False
            self._restart()
