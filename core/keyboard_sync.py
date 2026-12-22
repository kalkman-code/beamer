"""Opt-in keyboard input-source synchronisation, independent of UI translation.

Only peers advertising ``input_language`` receive the extension. No native layout
IDs cross the network: each endpoint normalises to ISO 639-1 language codes and
chooses from its own installed input sources.

Actual OS layout switches run off the receiver's main lock via
:class:`AsyncLayoutSwitcher` (a coalescing, latest-wins daemon worker) so a slow
or unresponsive foreground application can never stall keyboard or mouse frames.
"""

import logging
import re
import threading
import time
from typing import Callable, Collection, Dict, Iterable, Optional

LOGGER = logging.getLogger(__name__)

LANGUAGES = frozenset({"ru", "en"})
CAPABILITY = "input_language"
MESSAGE = "input_language"

# Windows primary LANGID (low 10 bits of HKL / LANGID) to ISO 639-1 code.
HKL_PRIMARY_LANGUAGES: Dict[int, str] = {
    0x01: "ar",
    0x04: "zh",
    0x05: "cs",
    0x06: "da",
    0x07: "de",
    0x08: "el",
    0x09: "en",
    0x0A: "es",
    0x0B: "fi",
    0x0C: "fr",
    0x0D: "he",
    0x0E: "hu",
    0x10: "it",
    0x11: "ja",
    0x12: "ko",
    0x13: "nl",
    0x14: "nb",
    0x15: "pl",
    0x16: "pt",
    0x18: "ro",
    0x19: "ru",
    0x1D: "sv",
    0x1F: "tr",
    0x22: "uk",
}

# Fallback token hints for macOS kTISPropertyInputSourceID when a source omits
# kTISPropertyInputSourceLanguages.
_TIS_ID_TOKENS: Dict[str, str] = {
    "abc": "en",
    "australian": "en",
    "british": "en",
    "canadian": "en",
    "colemak": "en",
    "dvorak": "en",
    "english": "en",
    "irish": "en",
    "us": "en",
    "usextended": "en",
    "usinternational": "en",
    "russian": "ru",
    "russianwin": "ru",
    "russianphonetic": "ru",
    "german": "de",
    "austrian": "de",
    "swissgerman": "de",
    "french": "fr",
    "belgian": "fr",
    "swissfrench": "fr",
    "spanish": "es",
    "italian": "it",
    "portuguese": "pt",
    "brazilian": "pt",
    "turkish": "tr",
    "turkishq": "tr",
    "turkishf": "tr",
    "ukrainian": "uk",
    "polish": "pl",
    "dutch": "nl",
    "swedish": "sv",
    "czech": "cs",
    "greek": "el",
    "hebrew": "he",
    "arabic": "ar",
    "japanese": "ja",
    "korean": "ko",
    "hangul": "ko",
    "chinese": "zh",
    "pinyin": "zh",
}

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_SPLIT = re.compile(r"[._\-\s/]+")


def normalise_language(
    value,
    *,
    allowed: Optional[Collection[str]] = None,
) -> Optional[str]:
    """Normalise a BCP-47 or POSIX language tag to its lowercase primary subtag.

    Returns ``None`` for non-strings, malformed tags, or codes outside ``allowed``
    (when ``allowed`` is given).
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 35:
        return None
    parts = text.replace("_", "-").split("-")
    primary = parts[0].lower()
    if not (2 <= len(primary) <= 3 and primary.isascii() and primary.isalpha()):
        return None
    for subtag in parts[1:]:
        if not (subtag and subtag.isascii() and subtag.isalnum()):
            return None
    if allowed is not None and primary not in allowed:
        return None
    return primary


def language_from_tis(
    languages: Optional[Iterable[str]] = None,
    source_id: Optional[str] = None,
    *,
    allowed: Optional[Collection[str]] = None,
) -> Optional[str]:
    """Map macOS TIS input-source metadata to a normalised primary language code."""
    if languages:
        for code in languages:
            normalised = normalise_language(code, allowed=allowed)
            if normalised is not None:
                return normalised
    if isinstance(source_id, str) and source_id.strip():
        tail = source_id.strip().rsplit(".", 1)[-1]
        compact = re.sub(r"[^a-zA-Z0-9]", "", tail).lower()
        if compact in _TIS_ID_TOKENS:
            code = _TIS_ID_TOKENS[compact]
            if allowed is None or code in allowed:
                return code
        expanded = _CAMEL_BOUNDARY.sub(" ", tail)
        for token in _TOKEN_SPLIT.split(expanded):
            low = token.lower()
            if low in _TIS_ID_TOKENS:
                code = _TIS_ID_TOKENS[low]
                if allowed is None or code in allowed:
                    return code
    return None


def language_from_hkl(
    hkl,
    *,
    allowed: Optional[Collection[str]] = None,
) -> Optional[str]:
    """Map a Windows HKL handle or LANGID integer to a normalised language code."""
    if hkl is None or isinstance(hkl, bool) or not isinstance(hkl, int):
        return None
    primary = hkl & 0x3FF
    if primary == 0:
        return None
    code = HKL_PRIMARY_LANGUAGES.get(primary)
    if code is None:
        return None
    if allowed is not None and code not in allowed:
        return None
    return code


class EchoSuppressor:
    """Suppress local-change echoes immediately following a remote layout switch.

    When a remote peer requests language X and this machine selects X via OS APIs,
    the OS raises an input-source change notification shortly afterwards. Any
    matching notification within ``window_s`` is treated as an echo; a notification
    for a different language immediately clears the window and counts as local.
    """

    def __init__(self, *, window_s: float = 0.35, clock: Callable[[], float] = time.monotonic):
        self._window_s = max(0.0, float(window_s))
        self._clock = clock
        self._lock = threading.Lock()
        self._language: Optional[str] = None
        self._applied_at: float = float("-inf")

    def record_remote_apply(self, language: str) -> None:
        code = normalise_language(language)
        if code is None:
            return
        with self._lock:
            self._language = code
            self._applied_at = self._clock()

    def is_echo(self, language: str) -> bool:
        code = normalise_language(language)
        if code is None:
            return False
        with self._lock:
            if self._language is None:
                return False
            if self._clock() - self._applied_at > self._window_s:
                self._language = None
                self._applied_at = float("-inf")
                return False
            if code == self._language:
                return True
            self._language = None
            self._applied_at = float("-inf")
            return False

    def reset(self) -> None:
        with self._lock:
            self._language = None
            self._applied_at = float("-inf")


class Shortcut:
    """Buffer a bare Alt+Shift chord so neither OS toggles a second time.

    Any other key or mouse action flushes the modifiers unchanged. AltGr+Shift
    typing and Alt+mouse gestures therefore keep their ordinary behaviour.
    """

    def __init__(self):
        self.held = set()
        self.pending = []
        self.chord = False
        self.used = False
        self.other = set()

    def reset(self) -> None:
        self.held.clear()
        self.pending.clear()
        self.chord = False
        self.used = False
        self.other.clear()

    def feed(self, message):
        kind, data = message.get("type"), message.get("data", {})
        key = data.get("key")
        modifier = key in {"alt", "alt_r", "shift", "shift_r"}
        if kind == "keydown" and not modifier:
            self.other.add(key)
        elif kind == "keyup" and not modifier:
            self.other.discard(key)
        if kind not in {"keydown", "keyup"} or not modifier:
            self.used = bool(self.held)
            self.chord = False
            result, self.pending = self.pending + [message], []
            return result, False
        if kind == "keydown":
            self.held.add(key)
        else:
            self.held.discard(key)
        if self.used or self.other:
            result, self.pending = self.pending + [message], []
            self.chord = False
            if not self.held:
                self.used = False
            return result, False
        self.pending.append(message)
        self.chord |= (bool(self.held & {"alt", "alt_r"})
                       and bool(self.held & {"shift", "shift_r"}))
        if self.held:
            return [], False
        result = self.pending
        toggle = self.chord
        self.pending, self.chord = [], False
        return result, toggle


class Outbound:
    def __init__(
        self,
        backend,
        *,
        languages: Collection[str] = LANGUAGES,
        echo_suppressor: Optional[EchoSuppressor] = None,
    ):
        self.backend = backend
        self.languages = frozenset(languages)
        self.echo_suppressor = echo_suppressor if echo_suppressor is not None else EchoSuppressor()
        self.shortcuts = {}

    def forget(self, peer):
        self.shortcuts.pop(peer, None)

    def note_remote_applied(self, language: str) -> None:
        self.echo_suppressor.record_remote_apply(language)

    def is_remote_echo(self, language: str) -> bool:
        return self.echo_suppressor.is_echo(language)

    def toggle_language(self, *, select=None):
        """Select the other local RU/EN source and return its wire command."""
        current = normalise_language(self.backend.current_language(), allowed=self.languages)
        if current == "ru" and "en" in self.languages:
            desired = "en"
        elif current == "en" and "ru" in self.languages:
            desired = "ru"
        elif current is not None and len(self.languages) >= 2:
            ordered = sorted(self.languages)
            desired = ordered[(ordered.index(current) + 1) % len(ordered)]
        else:
            desired = None
        if desired and (select or self.backend.select_language)(desired):
            return {"type": MESSAGE, "data": {"language": desired}}
        return None

    def messages(self, peer, message, *, enabled, caps):
        if not enabled or CAPABILITY not in caps:
            self.forget(peer)
            return [message]
        if message.get("type") in {"keydown", "keyup", "mousemove", "mousedown", "mouseup", "scroll"}:
            messages, toggle = self.shortcuts.setdefault(peer, Shortcut()).feed(message)
            if toggle:
                changed = self.toggle_language()
                if changed:
                    return [changed]
                # No matching installed input source: preserve the original chord.
                return messages
        else:
            messages = [message]
        language = normalise_language(self.backend.current_language(), allowed=self.languages)
        if language is None:
            return messages
        return [dict(part, data=dict(part.get("data", {}), input_language=language))
                if part.get("type") in {"focus", "keydown", "keyup"} else part
                for part in messages]


class AsyncLayoutSwitcher:
    """Coalescing latest-wins worker for non-blocking OS keyboard layout switches.

    Calling :meth:`request` never invokes OS APIs on the caller's thread; it updates
    the pending target and wakes a dedicated daemon worker thread. Intermediate
    requests arriving while a switch is in flight are coalesced so only the newest
    desired language is applied.
    """

    def __init__(
        self,
        select_language: Callable[[str], bool],
        *,
        current_language: Optional[Callable[[], Optional[str]]] = None,
        echo_suppressor: Optional[EchoSuppressor] = None,
        on_result: Optional[Callable[[str, bool], None]] = None,
        allowed: Optional[Collection[str]] = LANGUAGES,
        retry_after_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        thread_name: str = "beamer-keyboard-sync",
    ):
        self._select_language = select_language
        self._current_language = current_language
        self._echo_suppressor = echo_suppressor
        self._on_result = on_result
        self._allowed = frozenset(allowed) if allowed is not None else None
        self._retry_after_s = max(0.0, float(retry_after_s))
        self._clock = clock
        self._thread_name = thread_name

        self._cond = threading.Condition()
        self._pending: Optional[str] = None
        self._in_flight: Optional[str] = None
        self._last_applied: Optional[str] = None
        self._failed_at: Dict[str, float] = {}
        self._closed = False
        self._thread: Optional[threading.Thread] = None

    @property
    def pending(self) -> Optional[str]:
        with self._cond:
            return self._pending

    @property
    def in_flight(self) -> Optional[str]:
        with self._cond:
            return self._in_flight

    @property
    def last_applied(self) -> Optional[str]:
        with self._cond:
            return self._last_applied

    @property
    def is_alive(self) -> bool:
        with self._cond:
            return self._thread is not None and self._thread.is_alive()

    def _in_backoff_locked(self, language: str) -> bool:
        failed = self._failed_at.get(language)
        if failed is None:
            return False
        return (self._clock() - failed) < self._retry_after_s

    def request(self, language: str) -> bool:
        """Schedule a switch to ``language`` without blocking on OS calls.

        Returns ``True`` if queued (or already in flight for ``language``), or
        ``False`` if rejected (invalid code, closed switcher, or in failure backoff).
        """
        code = normalise_language(language, allowed=self._allowed)
        if code is None:
            return False
        with self._cond:
            if self._closed:
                return False
            if self._in_backoff_locked(code):
                return False
            if self._in_flight == code and self._pending is None:
                return True
            self._pending = code
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run,
                    name=self._thread_name,
                    daemon=True,
                )
                self._thread.start()
            self._cond.notify_all()
            return True

    def cancel_pending(self) -> None:
        """Discard any queued switch that has not started yet."""
        with self._cond:
            self._pending = None
            self._cond.notify_all()

    def clear_failures(self, language: Optional[str] = None) -> None:
        """Reset failure backoff for one language or for all languages."""
        with self._cond:
            if language is None:
                self._failed_at.clear()
            else:
                code = normalise_language(language, allowed=self._allowed)
                if code is not None:
                    self._failed_at.pop(code, None)

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait until no switch is pending or in flight. Returns ``True`` when idle."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while not self._closed and (self._pending is not None or self._in_flight is not None):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    def close(self, timeout: float = 2.0) -> None:
        """Stop the worker thread and wait up to ``timeout`` seconds for it to exit."""
        with self._cond:
            self._closed = True
            self._pending = None
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, float(timeout)))

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._closed:
                    self._in_flight = None
                    self._cond.notify_all()
                    return
                code = self._pending
                self._pending = None
                if self._in_backoff_locked(code):
                    if self._pending is None:
                        self._cond.notify_all()
                    continue
                self._in_flight = code

            ok = False
            already = False
            try:
                if self._current_language is not None:
                    current = normalise_language(self._current_language(), allowed=self._allowed)
                    if current == code:
                        ok = True
                        already = True
                if not already:
                    if self._echo_suppressor is not None:
                        self._echo_suppressor.record_remote_apply(code)
                    ok = bool(self._select_language(code))
            except Exception:
                LOGGER.exception("Could not synchronise the keyboard input language")
                ok = False

            with self._cond:
                if ok:
                    self._failed_at.pop(code, None)
                    self._last_applied = code
                    if self._echo_suppressor is not None and not already:
                        self._echo_suppressor.record_remote_apply(code)
                else:
                    self._failed_at[code] = self._clock()

            try:
                if not already and self._on_result is not None:
                    self._on_result(code, ok)
            except Exception:
                LOGGER.exception("Keyboard sync result callback failed")
            finally:
                with self._cond:
                    self._in_flight = None
                    if self._pending is None or self._closed:
                        self._cond.notify_all()
