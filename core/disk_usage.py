"""Home-volume totals, sampled off the UI and carried on authenticated desktop pings."""

import math
import shutil
import threading
import time
from pathlib import Path

from core.i18n import tr


INTERVAL = 30.0
MAX_AGE = 90.0
DESKTOPS = frozenset(("macos", "windows", "linux"))


def validate(value):
    if not isinstance(value, dict) or set(value) != {"total", "used", "free"}:
        return None
    if any(type(number) is not int or not 0 <= number <= 2**63 - 1 for number in value.values()):
        return None
    # Unix reserves blocks unavailable to this user, so used + available can be below total.
    if value["total"] == 0 or value["used"] + value["free"] > value["total"]:
        return None
    return dict(value)


class PeerUsage:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._sample = (None, float("-inf"))

    def update(self, value, *, age_ms=0):
        valid_age = type(age_ms) is int and 0 <= age_ms <= MAX_AGE * 1000
        self._sample = (validate(value) if valid_age else None,
                        self._clock() - age_ms / 1000 if valid_age else self._clock())

    def sample(self):
        value, sampled = self._sample
        if value is None:
            return None, None
        age = max(0, math.ceil((self._clock() - sampled) * 1000))
        return (dict(value), age) if age <= MAX_AGE * 1000 else (None, None)

    def snapshot(self):
        return self.sample()[0]


class Sampler(PeerUsage):
    def __init__(self, collect=shutil.disk_usage, clock=time.monotonic):
        super().__init__(clock)
        self._collect = collect
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def snapshot(self):
        with self._lock:
            now = self._clock()
            if ((self._thread is None or not self._thread.is_alive())
                    and now - self._sample[1] >= INTERVAL):
                self._thread = threading.Thread(target=self._run, name="Beamer-disk-usage", daemon=True)
                self._thread.start()
        return super().snapshot()

    def _run(self):
        if self._stop.is_set():
            return
        try:
            usage = self._collect(Path.home())
            self.update({field: getattr(usage, field) for field in ("total", "used", "free")})
        except (OSError, ValueError):
            self.update(None)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


_sampler = Sampler()


def local_usage():
    return _sampler.sample()[0]


def local_sample():
    _sampler.snapshot()
    return _sampler.sample()


def attach(message):
    usage, age_ms = local_sample()
    if usage is None:
        return message
    return dict(message, data=dict(message["data"], disk_usage=usage, disk_usage_age_ms=age_ms))


def describe(usage):
    usage = validate(usage)
    if usage is None:
        return tr("Home disk usage unavailable")
    return tr("Home disk · {used} GB used · {free} GB free").format(
        used=f"{usage['used'] / 1_000_000_000:.1f}", free=f"{usage['free'] / 1_000_000_000:.1f}")
