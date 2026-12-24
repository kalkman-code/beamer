
from __future__ import annotations

import faulthandler
import logging
import sys
import threading

from core import log_repeat

# Held for the life of the process: faulthandler writes to the descriptor, not the object.
_fault_file = None


def install(directory, logger=None, fatal_signals=None) -> None:
    global _fault_file
    logger = logger or logging.getLogger("Beamer")

    def log_thread_exception(args):
        if issubclass(args.exc_type, SystemExit):
            return
        name = args.thread.name if args.thread is not None else "unknown"
        logger.critical("thread %s ended on an uncaught exception", name,
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    previous_hook = sys.excepthook

    def log_main_exception(exc_type, exc_value, exc_traceback):
        # Logged first, and the earlier hook still runs, so the launcher's own report is unchanged.
        if not issubclass(exc_type, (SystemExit, KeyboardInterrupt)):
            try:
                logger.critical("the main thread ended on an uncaught exception",
                                exc_info=(exc_type, exc_value, exc_traceback))
                log_repeat.flush_all()
                for handler in logger.handlers:
                    handler.flush()
            except Exception:
                pass
        previous_hook(exc_type, exc_value, exc_traceback)

    threading.excepthook = log_thread_exception
    sys.excepthook = log_main_exception
    if fatal_signals is None:
        fatal_signals = sys.platform != "win32"
    if not fatal_signals:
        return
    try:
        _fault_file = open(f"{directory}/crash.log", "a", encoding="utf-8")
        faulthandler.enable(file=_fault_file, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        logger.exception("could not set up crash.log")
