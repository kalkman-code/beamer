"""macOS permission state machine, fresh-process probe, and single-service TCC reset.

Pure Python with no AppKit import so unit tests run without GUI frameworks or real TCC calls.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import subprocess
import sys

BUNDLE_ID = "uk.co.kalkman.beamer"

# Permission states shown by the Permissions card.
NOT_DETERMINED = "not_determined"
DENIED = "denied"
STALE = "stale"
GRANTED_NEEDS_RELAUNCH = "granted_needs_relaunch"
GRANTED = "granted"

ALL_STATES = (NOT_DETERMINED, DENIED, STALE, GRANTED_NEEDS_RELAUNCH, GRANTED)

# Exact single-service mapping for `tccutil reset <Service> uk.co.kalkman.beamer`.
# Never includes "All" or any other bundle identifier.
TCC_SERVICES = {
    "accessibility": "Accessibility",
    "post_event": "Accessibility",
    "input_monitoring": "ListenEvent",
    "system_audio": "AudioCapture",
    "screen_recording": "ScreenCapture",
    "microphone": "Microphone",
}

# Services whose macOS preflight is cached per-process and only takes effect after a relaunch.
RELAUNCH_REQUIRED_SERVICES = frozenset({
    "input_monitoring",
    "screen_recording",
    "system_audio",
})

# Short stdlib-only ctypes probes executed in a fresh subprocess so macOS reads live TCC state.
_FRESH_PROBE_SCRIPTS = {
    "input_monitoring": (
        "import ctypes, sys\n"
        "lib = ctypes.CDLL('/System/Library/Frameworks/IOKit.framework/IOKit')\n"
        "fn = lib.IOHIDCheckAccess\n"
        "fn.argtypes = [ctypes.c_uint32]\n"
        "fn.restype = ctypes.c_uint32\n"
        "sys.exit(0 if fn(1) == 0 else 1)\n"
    ),
    "screen_recording": (
        "import ctypes, sys\n"
        "lib = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')\n"
        "fn = lib.CGPreflightScreenCaptureAccess\n"
        "fn.argtypes = []\n"
        "fn.restype = ctypes.c_bool\n"
        "sys.exit(0 if fn() else 1)\n"
    ),
    "accessibility": (
        "import ctypes, sys\n"
        "lib = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')\n"
        "fn = lib.AXIsProcessTrusted\n"
        "fn.argtypes = []\n"
        "fn.restype = ctypes.c_bool\n"
        "sys.exit(0 if fn() else 1)\n"
    ),
    "post_event": (
        "import ctypes, sys\n"
        "cg = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')\n"
        "ax = ctypes.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')\n"
        "cg_fn = cg.CGPreflightPostEventAccess\n"
        "cg_fn.argtypes = []\n"
        "cg_fn.restype = ctypes.c_bool\n"
        "ax_fn = ax.AXIsProcessTrusted\n"
        "ax_fn.argtypes = []\n"
        "ax_fn.restype = ctypes.c_bool\n"
        "sys.exit(0 if (cg_fn() and ax_fn()) else 1)\n"
    ),
}


@dataclass(frozen=True)
class ResetResult:
    ok: bool
    service: str
    bundle_id: str
    returncode: int
    stderr: str = ""


@dataclass(frozen=True)
class PrimaryActionPlan:
    """What clicking a permission row's primary button should do."""

    kind: str  # "request" | "confirm_reset" | "relaunch" | "none"


def normalise_raw_status(value) -> str:
    """Normalise a preflight result (bool or status string) to granted/denied/not_determined."""
    if value is True or value in ("ready", "granted"):
        return GRANTED
    if value == "denied":
        return DENIED
    return NOT_DETERMINED


def classify_permission_state(
    key: str,
    in_process_status,
    *,
    fresh_process_granted: bool | None = None,
    previously_asked: bool = False,
    previously_granted: bool = False,
) -> str:
    """Classify one macOS permission row into one of the five display states.

    - GRANTED: in-process preflight succeeds.
    - GRANTED_NEEDS_RELAUNCH: in-process preflight fails, but a fresh helper subprocess
      observes the grant (typical after granting Input Monitoring or Screen Recording).
    - STALE: preflight fails in-process and in a fresh probe, and Beamer has previously
      observed a grant or already asked macOS for this permission.
    - DENIED: macOS explicitly reports a denied entry and a fresh probe still fails.
    - NOT_DETERMINED: no grant, no denial, and never asked yet.
    """
    if key not in TCC_SERVICES:
        raise ValueError(f"Unknown macOS permission key: {key!r}")
    status = normalise_raw_status(in_process_status)
    if status == GRANTED:
        return GRANTED
    if fresh_process_granted is True:
        return GRANTED_NEEDS_RELAUNCH
    if previously_granted:
        return STALE
    if status == DENIED:
        return DENIED
    if previously_asked:
        return STALE
    return NOT_DETERMINED


def primary_action_for_state(state: str) -> PrimaryActionPlan:
    """Choose the primary button action for a classified permission state."""
    if state == GRANTED:
        return PrimaryActionPlan("none")
    if state == GRANTED_NEEDS_RELAUNCH:
        return PrimaryActionPlan("relaunch")
    if state in (DENIED, STALE):
        return PrimaryActionPlan("confirm_reset")
    if state == NOT_DETERMINED:
        return PrimaryActionPlan("request")
    raise ValueError(f"Unknown permission state: {state!r}")


def combined_accessibility_state(access_state: str, post_event_state: str) -> tuple[str, str]:
    """Combine Accessibility and PostEvent states for the merged macOS 27+ permission row.

    Both grants are required before the merged row displays as granted.
    Returns (active_key, displayed_state) so primary actions target whichever grant is missing.
    """
    if access_state == GRANTED and post_event_state == GRANTED:
        return "accessibility", GRANTED
    if access_state == GRANTED:
        return "post_event", post_event_state
    if (access_state == GRANTED_NEEDS_RELAUNCH
            and post_event_state not in (GRANTED, GRANTED_NEEDS_RELAUNCH)):
        return "post_event", post_event_state
    return "accessibility", access_state


def needs_fresh_probe(
    key: str,
    in_process_status,
    *,
    previously_asked: bool = False,
    previously_granted: bool = False,
) -> bool:
    """True when a fresh-process preflight probe can distinguish relaunch-needed from stale."""
    status = normalise_raw_status(in_process_status)
    if status == GRANTED:
        return False
    if key in RELAUNCH_REQUIRED_SERVICES:
        return True
    return status == DENIED or previously_asked or previously_granted


def tcc_service_for(key: str) -> str:
    if key not in TCC_SERVICES:
        raise ValueError(f"Unsupported TCC permission key: {key!r}")
    return TCC_SERVICES[key]


def reset_tcc_permission(
    key: str,
    *,
    bundle_id: str = BUNDLE_ID,
    runner=subprocess.run,
    timeout: float = 5.0,
) -> ResetResult:
    """Reset one TCC service for Beamer's own bundle identifier only.

    Never resets 'All', multiple services, or any other app.
    """
    service = tcc_service_for(key)
    if bundle_id != BUNDLE_ID:
        raise ValueError(f"Refusing to reset TCC for foreign bundle id: {bundle_id!r}")
    command = ["/usr/bin/tccutil", "reset", service, BUNDLE_ID]
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ResetResult(False, service, BUNDLE_ID, -1, str(exc))
    return ResetResult(
        ok=(completed.returncode == 0),
        service=service,
        bundle_id=BUNDLE_ID,
        returncode=int(completed.returncode),
        stderr=(completed.stderr or "").strip(),
    )


def probe_permission_fresh(
    key: str,
    *,
    python_executable: str | None = None,
    audio_helper: str | None = None,
    runner=subprocess.run,
    timeout: float = 2.0,
) -> bool | None:
    """Run a short fresh-process preflight probe to detect grants awaiting relaunch.

    Returns True if the fresh subprocess observes the permission as granted, False if it
    still fails preflight, or None if the probe could not run.
    """
    if key not in TCC_SERVICES:
        raise ValueError(f"Unknown macOS permission key: {key!r}")

    if key == "microphone":
        if not audio_helper or not (os.path.isfile(audio_helper) and os.access(audio_helper, os.X_OK)):
            return None
        return _run_audio_helper_probe(audio_helper, "mic-preflight", runner=runner, timeout=timeout)

    if key == "system_audio":
        if audio_helper and os.path.isfile(audio_helper) and os.access(audio_helper, os.X_OK):
            return _run_audio_helper_probe(
                audio_helper, "system-audio-preflight", runner=runner, timeout=timeout
            )
        script = _FRESH_PROBE_SCRIPTS["screen_recording"]
    else:
        script = _FRESH_PROBE_SCRIPTS[key]

    executable = python_executable or sys.executable
    if not executable:
        return None
    try:
        completed = runner(
            [executable, "-c", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode == 0:
        return True
    if completed.returncode == 1:
        return False
    return None


def _run_audio_helper_probe(helper_path: str, subcommand: str, *, runner, timeout: float) -> bool | None:
    try:
        completed = runner(
            [helper_path, subcommand],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    output = (completed.stdout or "").strip()
    if output == "ready":
        return True
    if output in ("denied", "not_determined"):
        return False
    return None


def reset_and_request(
    key: str,
    requester,
    *,
    bundle_id: str = BUNDLE_ID,
    reset_runner=subprocess.run,
    on_before_request=None,
) -> ResetResult:
    """Reset one service for Beamer, invalidate caches if needed, and trigger the system prompt."""
    result = reset_tcc_permission(key, bundle_id=bundle_id, runner=reset_runner)
    if not result.ok:
        return result
    if callable(on_before_request):
        on_before_request()
    requester()
    return result
