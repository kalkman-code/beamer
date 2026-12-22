"""Finder requests are dispatched onto AppKit's thread before touching app state."""
import subprocess
import threading
from pathlib import Path


def on_main_thread(callback, schedule, timeout=2.0):
    if threading.current_thread() is threading.main_thread():
        return callback()
    completed = threading.Event()
    lock = threading.Lock()
    state = {"cancelled": False}
    result = []

    def run():
        with lock:
            if state["cancelled"]:
                return
        try:
            result.append((True, callback()))
        except Exception as exc:
            result.append((False, exc))
        finally:
            completed.set()

    schedule(run)
    if not completed.wait(timeout):
        with lock:
            state["cancelled"] = True
        raise RuntimeError("Beamer's main thread is busy")
    succeeded, value = result[0]
    if not succeeded:
        raise value
    return value


def register_service(bundle_path, logger):
    helper = Path(bundle_path) / "Contents/MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder"
    if not helper.is_file():
        return
    try:
        result = subprocess.run([str(helper), "--register-services"],
                                capture_output=True, timeout=5, check=False)
        if result.returncode:
            logger.warning("Finder service registration failed (%s)", result.returncode)
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Finder service registration was unavailable")


def register_service_in_background(bundle_path, logger):
    worker = threading.Thread(target=register_service, args=(bundle_path, logger),
                              name="Beamer-finder-service", daemon=True)
    worker.start()
    return worker
