"""First-launch setup: the steps this computer still needs, one at a time.

Pure. Each platform reports which steps it still needs from its existing checks; this module
orders them, keeps skipped steps in a small file beside the settings, and keeps the step count
stable while setup is open. It grants nothing: each step's button uses the platform's own control.

Setup opens by itself for required steps or the one-time Windows administrator offer. Run setup again shows every needed step, skipped ones included.
The record is never synced: it describes this computer only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from core.i18n import N_


STEPS = {
    "macos": ("accessibility", "post_event", "input_monitoring", "local_network", "screen_recording", "pair"),
    "windows": ("firewall", "admin_windows", "secure_desktop", "pair"),
    "linux": ("portal", "pair"),
}
REQUIRED = frozenset({"accessibility", "post_event", "input_monitoring", "portal", "pair"})

TITLES = {
    "accessibility": N_("Accessibility"),
    "post_event": N_("Control this Mac"),
    "input_monitoring": N_("Input Monitoring"),
    "local_network": N_("Local Network"),
    "screen_recording": N_("Screen Recording"),
    "firewall": N_("Windows Firewall"),
    "admin_windows": N_("Run Beamer as administrator"),
    "secure_desktop": N_("Secure input"),
    "portal": N_("Allow"),
    "pair": N_("Pair"),
}
# Steps without text here show the text of the control they reuse.
TEXTS = {
    "accessibility": N_("Follow the macOS prompt to grant this permission, then return to Beamer."),
    "post_event": N_("Follow the macOS prompt so another computer can click and type on this Mac, then return to Beamer."),
    "input_monitoring": N_("Follow the macOS prompt to grant this permission, then return to Beamer."),
    "local_network": N_("Check that Beamer is allowed to access the local network. If macOS asks, choose Allow, then return to Beamer. Beamer cannot check this permission itself."),
    "screen_recording": N_("Lets another paired computer view a display you choose to share. Skip this step if you do not use Screen View."),
    "secure_desktop": N_("Allow a paired computer to control permission prompts and the lock screen. Sign-in typing has not been verified in this version."),
    "pair": N_("Pair with another computer that runs Beamer."),
}
TITLE = N_("Set up Beamer")
CROSS = N_("Move the pointer off the edge of this screen to try it.")
STEP_COUNT = N_("Step {number} of {total}")
SKIP = N_("Skip this step")
SKIP_ALL = N_("Finish setup later")
SKIP_HELP = N_("Continue to any remaining setup steps.")
SKIP_ALL_HELP = N_("Open Readiness and choose Run setup again when you’re ready.")
RUN_AGAIN = N_("Run setup again")
NOTHING_LEFT = N_("This computer is set up.")
ADMIN_WINDOWS = "admin_windows"
RECORD_NAME = "setup.json"


def record_path(settings_path) -> Path:
    return Path(settings_path).with_name(RECORD_NAME)


class SetupRecord:
    """Skipped steps and whether setup was reopened, in setup.json beside the settings file."""

    def __init__(self, path):
        self.path = Path(path)
        self.skipped = frozenset()
        self.reopened = False
        # Steps whose one-time system request was made; later presses open System Settings.
        self.asked = frozenset()
        # Permissions this machine previously observed as granted, or the user reported already on.
        self.granted = frozenset()
        self.stale_claimed = frozenset()
        self.admin_prompt_release = ""
        self.admin_prompt_disabled = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for name in ("skipped", "asked", "granted", "stale_claimed"):
            keys = data.get(name)
            if isinstance(keys, list) and all(isinstance(key, str) for key in keys):
                setattr(self, name, frozenset(keys))
        self.reopened = data.get("reopened") is True
        release = data.get("admin_prompt_release")
        if isinstance(release, str):
            self.admin_prompt_release = release
        self.admin_prompt_disabled = data.get("admin_prompt_disabled") is True

    def mark_asked(self, key) -> None:
        self.asked = self.asked | {key}
        self.save(self.skipped, self.reopened)

    def mark_granted(self, key) -> None:
        if key not in self.granted or key in self.stale_claimed:
            self.granted = self.granted | {key}
            self.stale_claimed = self.stale_claimed - {key}
            self.save(self.skipped, self.reopened)

    def mark_stale(self, key) -> None:
        if key not in self.stale_claimed:
            self.stale_claimed = self.stale_claimed | {key}
            self.save(self.skipped, self.reopened)

    def is_stale(self, key, *, granted: bool) -> bool:
        if granted:
            return False
        return key in self.granted or key in self.stale_claimed

    def clear_asked(self, key) -> None:
        if key in self.asked or key in self.granted or key in self.stale_claimed:
            self.asked = self.asked - {key}
            self.granted = self.granted - {key}
            self.stale_claimed = self.stale_claimed - {key}
            self.save(self.skipped, self.reopened)

    def save(self, skipped, reopened) -> None:
        self.skipped, self.reopened = frozenset(skipped), bool(reopened)
        data = {"version": 1, "skipped": sorted(self.skipped), "reopened": self.reopened,
                "asked": sorted(self.asked)}
        if self.granted:
            data["granted"] = sorted(self.granted)
        if self.stale_claimed:
            data["stale_claimed"] = sorted(self.stale_claimed)
        if self.admin_prompt_release:
            data["admin_prompt_release"] = self.admin_prompt_release
        if self.admin_prompt_disabled:
            data["admin_prompt_disabled"] = True
        temporary = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(data), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            # Setup still works for this run; it only forgets the skip next launch.
            pass


@dataclass(frozen=True)
class StepView:
    key: str
    number: int
    total: int
    required: bool


class SetupFlow:
    def __init__(self, platform: str, record: SetupRecord):
        self.order = STEPS.get(platform, ())
        self.record = record
        self._session = []
        self._admin_shown = False
        self._admin_deferred = False

    def _pending(self, needs) -> list:
        return [key for key in self.order if needs.get(key) is True and (
            (key == ADMIN_WINDOWS and not self._admin_deferred
             and (key not in self.record.skipped or key not in self.record.asked))
            or (key != ADMIN_WINDOWS and key not in self.record.skipped)
        )]

    def view(self, needs):
        """The current step, or None when setup is not showing."""
        pending = self._pending(needs)
        if not self.record.reopened and not any(key in REQUIRED for key in pending):
            self._session = []
            if ADMIN_WINDOWS in pending and (self._admin_shown or ADMIN_WINDOWS not in self.record.asked):
                return StepView(ADMIN_WINDOWS, 1, 1, False)
            return None
        if not pending:
            if self.record.reopened:
                self.record.save(self.record.skipped, False)
            self._session = []
            return None
        # A step that becomes needed joins in platform order; done steps keep their place.
        self._session = [key for key in self.order if key in self._session or key in pending]
        current = pending[0]
        return StepView(current, self._session.index(current) + 1, len(self._session), current in REQUIRED)

    def admin_shown(self) -> None:
        self._admin_shown = True
        if ADMIN_WINDOWS not in self.record.asked:
            self.record.skipped -= {ADMIN_WINDOWS}
            self.record.mark_asked(ADMIN_WINDOWS)

    def defer_admin(self) -> None:
        self.record.mark_asked(ADMIN_WINDOWS)
        self._admin_shown = False
        self._admin_deferred = True

    def skip(self, key) -> None:
        if key == ADMIN_WINDOWS:
            self.record.asked |= {key}
        self.record.save(self.record.skipped | {key}, self.record.reopened)

    def skip_all(self, needs) -> None:
        pending = set(self._pending(needs))
        self.record.asked |= pending & {ADMIN_WINDOWS}
        self.record.save(self.record.skipped | pending, False)

    def reopen(self) -> None:
        self._admin_deferred = False
        self._session = []
        self.record.save((), True)
