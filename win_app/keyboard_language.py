"""Select only installed keyboard layouts for the foreground Windows application."""

import ctypes
import logging
import sys
import time
from typing import Callable, Collection, List, Optional, Tuple

from core import keyboard_sync

LOGGER = logging.getLogger(__name__)

WM_INPUTLANGCHANGEREQUEST = 0x0050
MAX_KEYBOARD_LAYOUTS = 256
DEFAULT_CONFIRM_TIMEOUT = 0.25
DEFAULT_POLL_INTERVAL = 0.005

user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None

if user32 is not None:
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    user32.GetKeyboardLayout.argtypes = [ctypes.c_ulong]
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    user32.GetKeyboardLayoutList.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    user32.GetKeyboardLayoutList.restype = ctypes.c_int
    # lParam carries an HKL handle, which on 64-bit Windows may have bit 63 set;
    # c_void_p avoids OverflowError from signed c_ssize_t conversion.
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    user32.PostMessageW.restype = ctypes.c_int


def foreground_layout():
    """Return the HKL of the current foreground window's thread, or ``None``."""
    if user32 is None:
        return None
    window = user32.GetForegroundWindow()
    thread = user32.GetWindowThreadProcessId(window, None) if window else 0
    return user32.GetKeyboardLayout(thread)


def language_of(layout, *, allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES) -> Optional[str]:
    """Return the normalised ISO 639-1 language code for a Windows HKL."""
    return keyboard_sync.language_from_hkl(layout, allowed=allowed)


def current_language(*, allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES) -> Optional[str]:
    """Return the normalised language of the foreground Windows application."""
    return language_of(foreground_layout(), allowed=allowed)


def installed_layouts() -> List[int]:
    """Return all currently installed HKL handles without loading new layouts."""
    if user32 is None:
        return []
    count = user32.GetKeyboardLayoutList(0, None)
    if count <= 0 or count > MAX_KEYBOARD_LAYOUTS:
        return []
    values = (ctypes.c_void_p * count)()
    actual = user32.GetKeyboardLayoutList(count, values)
    if actual <= 0:
        return []
    limit = min(actual, count)
    return [int(value) for value in values[:limit] if value]


def installed_languages(*, allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES) -> Tuple[str, ...]:
    """Return the unique normalised languages among installed Windows layouts."""
    seen = []
    for hkl in installed_layouts():
        lang = language_of(hkl, allowed=allowed)
        if lang is not None and lang not in seen:
            seen.append(lang)
    return tuple(seen)


def select_language(
    language: str,
    *,
    allowed: Optional[Collection[str]] = keyboard_sync.LANGUAGES,
    timeout: float = DEFAULT_CONFIRM_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Request an already-installed layout on the foreground Windows application."""
    target = keyboard_sync.normalise_language(language, allowed=allowed)
    if user32 is None or target is None:
        return False
    window = user32.GetForegroundWindow()
    if not window:
        return False
    thread = user32.GetWindowThreadProcessId(window, None)
    if not thread:
        return False
    if language_of(user32.GetKeyboardLayout(thread), allowed=allowed) == target:
        return True
    matches = [value for value in installed_layouts() if language_of(value, allowed=allowed) == target]
    if not matches:
        LOGGER.warning("No installed keyboard layout for %s; leaving the active layout unchanged", target)
        return False
    # WM_INPUTLANGCHANGEREQUEST is posted to the focused application, not to
    # Beamer's worker thread. Applications may refuse the request.
    if not user32.PostMessageW(window, WM_INPUTLANGCHANGEREQUEST, 0, matches[0]):
        return False
    deadline = clock() + max(0.0, float(timeout))
    while True:
        if user32.GetForegroundWindow() != window:
            return False
        if language_of(user32.GetKeyboardLayout(thread), allowed=allowed) == target:
            return True
        if clock() >= deadline:
            break
        if poll_interval > 0:
            sleep(poll_interval)
    LOGGER.warning("The foreground application did not accept the keyboard language %s", target)
    return False


def sync_keyboard_language(language: str) -> bool:
    """Receiver-facing entry point for switching the active Windows keyboard layout."""
    return select_language(language)
