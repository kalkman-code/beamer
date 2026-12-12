"""Clock-free triple-Escape-to-come-home detection, the way hardware KVM switches do it: three
taps of Escape in quick succession while this machine drives another bring input straight back.
Only fresh presses count, never auto-repeat, and any other key in between starts the count again."""

TAPS = 3
# The longest wait between one tap and the next that still counts as the same run.
_GAP = 0.500
GAP = _GAP
# Off by default so Vim, modal editor and game users opt in explicitly.
DEFAULT_ENABLED = False


def escape_home_enabled(settings) -> bool:
    """Whether this machine has opted in to triple-Esc come-home (off by default)."""
    return isinstance(settings, dict) and settings.get("escape_home") is True


class EscapeTaps:
    def __init__(self, taps=TAPS, gap=_GAP, *, enabled=True):
        taps = int(taps)
        gap = float(gap)
        if taps < 1:
            raise ValueError("taps must be at least 1")
        if gap < 0:
            raise ValueError("gap must be non-negative")
        self.taps = taps
        self.gap = gap
        self.enabled = bool(enabled)
        self.reset()

    def reset(self):
        self._count = 0
        self._last = None

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.reset()

    def press(self, t):
        """One fresh press of Escape at time t: True on the press that completes the run."""
        if not self.enabled:
            self.reset()
            return False
        t = float(t)
        self._count = self._count + 1 if self._last is not None and 0.0 <= t - self._last <= self.gap else 1
        self._last = t
        if self._count >= self.taps:
            self.reset()
            return True
        return False

    def other_key(self):
        """Any fresh non-Escape key resets an in-progress run."""
        self.reset()
        return False

    def on_key(self, t, *, is_escape, is_repeat=False):
        """Process one key-down event at time t. Auto-repeats are ignored; any other key resets."""
        if not self.enabled or is_repeat:
            return False
        if not is_escape:
            self.reset()
            return False
        return self.press(t)


class EscapeHome(EscapeTaps):
    """Configurable triple-Escape detector, off by default so Vim/game users are unaffected."""

    def __init__(self, *, enabled=DEFAULT_ENABLED, taps=TAPS, gap=_GAP):
        super().__init__(taps=taps, gap=gap, enabled=enabled)
