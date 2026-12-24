
import time

HANG_SECONDS = 120


def until(predicate, message="the awaited event never came"):
    guard = time.monotonic() + HANG_SECONDS
    while not predicate():
        if time.monotonic() > guard:
            raise AssertionError(message)
        time.sleep(0.005)
    return True


def happened(event):
    if not event.wait(HANG_SECONDS):
        raise AssertionError("the awaited event never came")
    return True


def ended(worker):
    if hasattr(worker, "poll"):
        return worker.wait(HANG_SECONDS)
    worker.join(HANG_SECONDS)
    if worker.is_alive():
        raise AssertionError("the thread never ended")
