"""Implemented desktop routes and native limits, not qualification of a paired desk."""

from core import feature_flags
from core.i18n import N_

SYSTEMS = ("macOS", "Windows", N_("Linux X11"), N_("Linux Wayland"))
YES, NO, LIMITED, NATIVE = "yes", "no", "limited", "native"
LABELS = {YES: N_("Yes"), NO: N_("No"), LIMITED: N_("Limited"), NATIVE: N_("Native only")}

MATRIX = (
    (N_("Pair and name computers"), (YES, YES, YES, YES)),
    (N_("Share keyboard and mouse"), (YES, YES, YES, YES)),
    (N_("Cross at a screen edge"), (YES, YES, YES, YES)),
    (N_("Edge segments and corners"), (YES, YES, YES, YES)),
    (N_("Cross through the Mac notch"), (YES, NO, NO, NO)),
    (N_("Shared desk layouts and crossing ways"), (YES, YES, YES, YES)),
    (N_("Move between local screens"), (YES, YES, YES, YES)),
    (N_("VM screen hosting"), (YES, YES, YES, NO)),
    (N_("Virtual desktop actions and shortcuts"), (YES, YES, LIMITED, NO)),
    (N_("Wrap round local screen edges"), (YES, YES, YES, NO)),
    (N_("Shortcut sends input away"), (YES, YES, YES, NO)),
    (N_("Shortcut brings input home"), (YES, YES, YES, YES)),
    (N_("Shake and mouse button shortcuts"), (YES, YES, YES, LIMITED)),
    (N_("Edge resistance"), (YES, YES, YES, YES)),
    (N_("Protect local drags"), (YES, YES, YES, LIMITED)),
    (N_("Full-screen hold"), (YES, YES, YES, NO)),
    (N_("Send keyboard or mouse separately"), (YES, YES, YES, NO)),
    (N_("Independent input sources and key routing"), (YES, YES, YES, LIMITED)),
    (N_("Modifier mapping and local keys"), (YES, YES, YES, LIMITED)),
    (N_("Pointer speed, scrolling and idle pointer"), (YES, YES, YES, LIMITED)),
    (N_("Media key routing"), (YES, YES, YES, LIMITED)),
    (N_("Beam gestures, library and drafts"), (YES, YES, YES, NO)),
    (N_("Trackpad gestures"), (YES, LIMITED, NO, NO)),
    (N_("Trackpad haptic feedback"), (LIMITED, NO, NO, NO)),
    (N_("Clipboard text and images"), (YES, YES, YES, YES)),
    (N_("Clipboard privacy and exclusions"), (YES, YES, YES, YES)),
    (N_("File and folder transfers"), (YES, YES, YES, YES)),
    (N_("Pinned file drop target"), (YES, YES, YES, LIMITED)),
    (N_("Crossing animations"), (YES, YES, YES, NO)),
    (N_("Style, colour, timing and saved designs"), (YES, YES, YES, LIMITED)),
    (N_("Send selected app audio"), (LIMITED, LIMITED, NATIVE, NATIVE)),
    (N_("Receive audio on headphones"), (LIMITED, LIMITED, NATIVE, NATIVE)),
    (N_("Shared setting groups"), (YES, YES, YES, YES)),
    (N_("Appearance, language and window zoom"), (YES, YES, YES, YES)),
    (N_("Start at sign-in and menu bar or tray"), (YES, YES, YES, LIMITED)),
    (N_("Update checks and support reports"), (YES, YES, YES, YES)),
    (N_("Connection diagnostics and Wake-on-LAN"), (YES, YES, YES, YES)),
)

# Keep row numbers stable across builds. Each comparison page skips hidden rows.
ACTION_ROWS = ("Virtual desktop actions and shortcuts", "Wrap round local screen edges",
               "Beam gestures, library and drafts")


def is_shown(title):
    return feature_flags.BEAM_ENABLED or title not in ACTION_ROWS


PLATFORM_FEATURES = (
    N_("macOS: notch crossings require a notched screen. Trackpad ticks require a supported trackpad. Audio needs the native helper, Opus and your explicit capture permission."),
    N_("Windows: UAC prompts, the sign-in screen and the lock screen can be driven only when you select ‘Secure desktop’ in Readiness and an administrator approves the controlling computer. Trackpad gestures arrive from a Mac. Audio needs the native helper, Opus and explicit capture and receiving permissions."),
    N_("Linux: native audio needs PipeWire and Opus. Audio is unavailable in Flatpak. Virtual desktop actions depend on the desktop. No trackpad gestures.")
    if feature_flags.BEAM_ENABLED else N_("On Linux, audio needs PipeWire and Opus. Audio is unavailable in Flatpak. Beamer cannot use trackpad gestures on Linux."),
    N_("Wayland: the shortcut only returns input. No crossing animation, local desktop edge actions, full-screen detection, separate keyboard or mouse sending, or global Beam gesture capture. Input controls depend on the desktop portal. Tray support depends on the desktop.")
    if feature_flags.BEAM_ENABLED else N_("On Wayland, the shortcut only brings input home. Crossing animations, full-screen detection and sending the keyboard or mouse separately are unavailable. Input controls depend on the desktop portal. Tray support depends on the desktop."),
)

DEVICE_ONLY = (
    N_("Yes describes an implemented desktop feature, not a successful test of your current devices. Permissions and pairing still apply."),
    N_("Limited means the system, device or feature has extra requirements. Linux support remains experimental."),
) + ((N_("Beam drafts can be inspected and saved; draft execution is disabled."),)
     if feature_flags.BEAM_ENABLED else ()) + ((N_("Phone and tablet features are not included in this desktop operating system comparison."),)
     if feature_flags.PHONE_FEATURES else ())
