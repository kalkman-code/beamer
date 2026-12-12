"""Signal only a live direct Linux child with its recorded process birth."""

import os
import json
from pathlib import Path
import signal
import subprocess
import time


def identity(pid):
    fields = (Path("/proc") / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()
    return int(fields[1]), int(fields[19])


class OwnedProcess(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        environment = dict(kwargs.get("env") if kwargs.get("env") is not None else os.environ)
        for name in ("BEAMER_LINUX_PROOF_SCOPE", "BEAMER_LINUX_PROOF_REGISTRY"):
            if os.environ.get(name):
                environment[name] = os.environ[name]
        kwargs["env"] = environment
        self._scope = environment.get("BEAMER_LINUX_PROOF_SCOPE")
        self._registry = environment.get("BEAMER_LINUX_PROOF_REGISTRY")
        creator = (os.getpid(), identity(os.getpid())[1])
        super().__init__(*args, **kwargs)
        try:
            self._launch_identity = identity(self.pid)
        except (FileNotFoundError, ProcessLookupError):
            self._launch_identity = None
        if self._launch_identity is not None and self._launch_identity[0] != os.getpid():
            raise RuntimeError("Proof child has an unexpected parent")
        if self._scope and self._registry and self._launch_identity is not None:
            record = {"scope": self._scope, "pid": self.pid, "birth": self._launch_identity[1],
                      "creator": list(creator)}
            fd = os.open(self._registry, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, (json.dumps(record) + "\n").encode())
            finally:
                os.close(fd)

    def send_signal(self, sig):
        if self.poll() is not None:
            return
        try:
            fd = os.pidfd_open(self.pid)
        except (FileNotFoundError, ProcessLookupError):
            if self.poll() is not None:
                return
            raise RuntimeError("Proof child identity is unavailable; left untouched") from None
        try:
            current = identity(self.pid)
            if current != self._launch_identity or current[0] != os.getpid():
                raise RuntimeError("Proof child ancestry/birth changed; left untouched")
            signal.pidfd_send_signal(fd, sig)
        except (ProcessLookupError, FileNotFoundError):
            pass
        finally:
            os.close(fd)


def _descendants(child):
    if not child._scope or not child._registry or child._launch_identity is None:
        return []
    path = Path(child._registry)
    if not path.exists():
        return []
    if path.stat().st_size > 1024 * 1024:
        raise RuntimeError("Proof launch registry is unbounded; no descendant signals sent")
    records = [json.loads(line) for line in path.read_text().splitlines()]
    parents = {(child.pid, child._launch_identity[1])}
    found = []
    for record in records:
        if record.get("scope") == child._scope and tuple(record.get("creator", ())) in parents:
            parents.add((record["pid"], record["birth"]))
            found.append(record)
    return list(reversed(found))


def _running(record):
    try:
        fields = (Path("/proc") / str(record["pid"]) / "stat").read_text().rsplit(") ", 1)[1].split()
    except FileNotFoundError:
        return False
    if int(fields[19]) != record["birth"]:
        return False
    return fields[0] not in ("Z", "X")


def finish(child):
    if child.poll() is None:
        child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)
    # Matching launch scope, creator birth and current child birth remain evidence
    # after a timed-out parent exits and its children are reparented by the kernel.
    records = _descendants(child)
    for sig, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        for record in records:
            try:
                fd = os.pidfd_open(record["pid"])
            except ProcessLookupError:
                continue
            try:
                if _running(record):
                    signal.pidfd_send_signal(fd, sig)
            finally:
                os.close(fd)
        deadline = time.monotonic() + seconds
        while any(_running(record) for record in records) and time.monotonic() < deadline:
            time.sleep(0.05)
    if any(_running(record) for record in records):
        raise RuntimeError("Recorded proof descendants did not exit")
