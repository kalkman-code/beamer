
import logging
import threading
import weakref

LOGGER = logging.getLogger("Beamer")
_lock = threading.Lock()
_flushers = []


def register(flush):
    reference = weakref.WeakMethod(flush) if hasattr(flush, "__self__") else weakref.ref(flush)
    with _lock:
        _flushers[:] = [item for item in _flushers if item() is not None]
        _flushers.append(reference)


def flush_all():
    with _lock:
        live = [flush for flush in (item() for item in _flushers) if flush is not None]
    for flush in live:
        try:
            flush()
        except Exception:
            LOGGER.exception("could not write a held log summary")
