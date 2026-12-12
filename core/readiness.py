"""Readiness messages and their status tones."""

from typing import NamedTuple

from core.i18n import tr


class CaptureStatus(NamedTuple):
    text: str
    tone: str = "neutral"
    needs_relaunch: bool = False


def input_capture(grants_ready, launch_ready, capturing, failure, missing_permissions=2):
    if not grants_ready:
        if missing_permissions == 1:
            return CaptureStatus(tr("Grant the remaining permission, then relaunch Beamer so macOS can control this Mac."))
        return CaptureStatus(tr("Grant both permissions separately, then relaunch Beamer so macOS lets it read the keyboard."))
    if not launch_ready:
        return CaptureStatus(tr("Both granted. Relaunch Beamer to use the keyboard."), "warning", True)
    if capturing:
        return CaptureStatus(tr("Ready to share input."), "ready")
    if failure:
        # Translators: {detail} is a diagnostic reason supplied by macOS.
        return CaptureStatus(tr("Retrying input capture… {detail}").format(detail=failure))
    return CaptureStatus(tr("Waiting for input capture to start."))


def firewall_checking(platform):
    if platform.startswith("linux"):
        return tr("Beamer's firewall check is not yet on Linux.")
    return tr("Reading Windows Firewall rules for Beamer…")
