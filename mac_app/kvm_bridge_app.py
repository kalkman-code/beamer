import argparse
import collections
import copy
import fcntl
import functools
import json
import logging
import logging.handlers
import math
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import types
import uuid
import weakref
from dataclasses import replace
from pathlib import Path

# py2app runs this as __main__; lazy imports must reuse its Objective-C classes.
sys.modules.setdefault("kvm_bridge_app", sys.modules[__name__])

import AppKit
import ApplicationServices
import Quartz
import objc
import rumps
import tokens
from Foundation import NSAppleEventManager
from app_timer import AppTimer
from PyObjCTools import AppHelper

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import awdl_mac
import bridge
import closed_rows
from instance_signal import (
    InstanceSignalServer,
    instance_socket_path,
    request_running_instance,
    request_running_quit,
    wait_for_pid_exit,
)
import shell_send_mac
import config as config_module
import crossing
from core import crossing_gate, desk_zones, edge_segments, identify_screens, return_edge, feature_flags, overview, readiness, shell_targets
import desktop_mac
import local_actions_ui
import shortcut_customiser
import display_peer_ui
import beam_ui
from frame_clock import FrameClock, set_divisor
import dock_visibility
from core import alpha as core_alpha
from core import map_viewport
from core import crash_log
from core import log_repeat
from core import quit_reason
from core.tray_response import TrayResponseCounter
from tray_menu import TrayMenu
from core import shell_send
from core import effects
from core import input_sources
from core import key_routes
from core import media_key_policy
from core import custom_colours
from core.i18n import matches_translation, LANGUAGES, N_, tr, trc, trn, install
from core.row_descriptions import SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE
import effects_overlay
import draw_overlay
import identify_overlay
import pointer_style_overlay
import gestures
import hardware_mac
import ignored_titles
import keyboard_layout
import local_displays
import mac_permissions
import notch_beam
import previews
import crossing_page
import diagram
import ledger
import motion
from notch_beam import NotchBeam
from notch_island import NotchIsland
from bridge import _GestureEventView
from key_codes import KEY_NAME_TO_CODE
import link_state
import machines_panel
import mobile_page
import mobile_onboarding
from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore
from core.desktop_context import DesktopContextFeed
from core import mobile_access
from desktop_context_mac import DesktopContextAdapter
import login_item
import macos_compat
import machines
import notices
import page_deck
import pages
import settings_ledger
import feature_details
from core import updates, update_runtime
import update_install as update_install_module
from core import protocol
from core.file_transfer import byte_count, clipboard_status_suffix, send_status_text, transfer_name
from file_receive_prompt import make_prompt as make_file_receive_prompt
from core import pairing
from core import peerlist
from core import settings_sync, setup_once
from core import node_mode, node_runtime
from core import group_runtime
from core import ways as core_ways
from core import crossing_state
from core import profiles
from core import ui_font
from core import ui_zoom
from core.settings_catalogue import TASK_HELP, TASK_LABEL
from window_zoom import ZoomContentView
from home_pill import HomePill
import support_matrix
import support_page
from settings_store import (
    SettingsError,
    SettingsStore,
    config_to_raw,
    editable_default_config,
)
import theme
from support_export import DiagnosticSource, SupportExportPanel, packaged_build
from wake import WakingController
import widgets
from custom_colour_editor import CustomColourEditor
from effect_library import EffectLibrary, PaletteChoice
from windows_input import WindowsInput
from core.session_front import SessionFront
from core.receiver import ServerState


LOG_DIRECTORY = Path.home() / "Library" / "Logs" / "Beamer"
LOG_PATH = LOG_DIRECTORY / "Beamer.log"
CAPTURE_RETRY_INTERVAL_SECONDS = 5.0
GRANT_CHECK_SECONDS = 30.0
REMOTE_GRANT_CHECK_SECONDS = 2.0
PERMISSION_VIEWED_SECONDS = 2.0
PERMISSION_UNSEEN_SECONDS = 30.0
PERMISSION_PAGES = frozenset({"readiness", "audio"})
# The repo-root VERSION file is the one place the version is set; py2app copies it into Resources.
try:
    VERSION = (Path(os.environ.get("RESOURCEPATH") or Path(__file__).resolve().parent.parent) / "VERSION").read_text().strip()
except OSError:
    VERSION = "dev"
FULL_SCREEN_CHECK_INTERVAL_SECONDS = 1.0
# The pages switch between their two layouts at this width of the content pane, beside the sidebar.
WIDE_WIDTH = 600.0
CROSSING_STAGE_PINNED_TOP = 24
# Page warming works in 4 ms slices so input and frames are never held up. Crossing, the
# heaviest page, is warmed first.
IDLE_PAGE_SLICE = .004
WARM_FIRST = ("crossing",)
# Started hidden, Beamer builds Crossing in idle slices a few seconds after launch, one slice
# every 20 ms so a login stays light.
LAUNCH_PREWARM_DELAY = 3.0
LAUNCH_PREWARM_INTERVAL = .02
# After a switch, a resize or a zoom step, hidden pages are put away and brought up to the new size
# once nothing has moved for this long.
IDLE_TIDY_DELAY = .3
# What works where: the comparison table and the notes under it share one column width.
PARITY_WIDTH = theme.READING_WIDTH + 32
# Accessibility description per menu-bar state. "held" is input on this Mac with the pointer ways
# in off, by a pause or a full-screen app.
MENU_BAR_STATES = {
    "local": N_("Input on this Mac"),
    "held": N_("Input held on this Mac; crossing is off"),
    "windows": N_("Input on another computer"),
}
CORNER_NAMES = {
    "top_left": N_("top left"), "top_right": N_("top right"),
    "bottom_left": N_("bottom left"), "bottom_right": N_("bottom right"),
}


def set_response_title(button, milliseconds):
    text = "—" if milliseconds is None else f"{milliseconds} ms"
    button.setImage_(None)
    # The menu bar's own text size (13pt), so the value matches the clock and other titles.
    button.setFont_(AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(
        AppKit.NSFont.menuBarFontOfSize_(0).pointSize(), AppKit.NSFontWeightRegular))
    button.setTitle_(text)
    button.setAccessibilityLabel_(tr("Response time: {value} ms").format(value=milliseconds)
                                  if milliseconds is not None else tr("Response time: —"))
    return text


def response_slot_width(button, milliseconds):
    """A fixed width of at least two digits: a variable-length item resized each time the value
    gained or lost a digit (6 ms to 16 ms), which shifted every menu bar item to its left."""
    digits = 2 if milliseconds is None else max(2, len(str(milliseconds)))
    shown = button.title()
    button.setTitle_("0" * digits + " ms")
    # A variable-length item adds 8pt either side of the title's intrinsic width (measured on
    # macOS 27: 48pt around "6 ms", whose intrinsic width is 32); a fixed length must add it too.
    width = math.ceil(button.intrinsicContentSize().width) + 16
    button.setTitle_(shown)
    return width


def menu_bar_glyph(state):
    """Vernier's template glyph, 22 by 16pt: two screens, the filled one where input is, a chevron
    pointing at it for the way input went, and for crossing held a solid bar closing the gap
    between two outlines. Drawn in black and marked as a template, so macOS tints it for the bar."""

    def draw(_rect):
        AppKit.NSColor.blackColor().set()
        for x, filled in ((1.0, state == "local"), (13.0, state == "windows")):
            if filled:
                AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((x, 2), (8, 12)), 1.5, 1.5).fill()
            else:
                outline = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((x + 0.75, 2.75), (6.5, 10.5)), 1, 1)
                outline.setLineWidth_(1.5)
                outline.stroke()
        if state == "held":
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((10, 0), (2, 16)), 1, 1).fill()
            return True
        tip, tail = (10.0, 12.0) if state == "local" else (12.0, 10.0)
        chevron = AppKit.NSBezierPath.bezierPath()
        chevron.moveToPoint_((tail, 5.5))
        chevron.lineToPoint_((tip, 8.0))
        chevron.lineToPoint_((tail, 10.5))
        chevron.setLineWidth_(1.4)
        chevron.setLineCapStyle_(AppKit.NSLineCapStyleRound)
        chevron.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
        chevron.stroke()
        return True

    image = AppKit.NSImage.imageWithSize_flipped_drawingHandler_((22, 16), True, draw)
    image.setTemplate_(True)
    image.setAccessibilityDescription_(tr(MENU_BAR_STATES[state]))
    return image


def configure_logging():
    LOG_DIRECTORY.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(LOG_DIRECTORY, 0o700)
    except OSError:
        pass
    # The handlers go on the root logger, not "Beamer": the shared modules --
    # receiver, return_edge, pairing -- log under their own names, and with
    # the handlers on "Beamer" everything the PC's input did on this Mac would
    # go nowhere, leaving a stranded mouse with no record to diagnose it by.
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    logger = logging.getLogger("Beamer")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_PATH,
        maxBytes=2_000_000,
        backupCount=4,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)
    # One line per launch, so an install is proved by what is running, not by what is on disk.
    bundle = AppKit.NSBundle.mainBundle().infoDictionary() or {}
    try:
        source = (Path(os.environ.get("RESOURCEPATH", "")) / "SOURCE_SHA").read_text().strip()
    except OSError:
        source = "unknown"
    logger.info("Beamer %s build %s source %s started (pid %d)", VERSION,
                bundle.get("CFBundleVersion", "dev"), source, os.getpid())
    return logger


def accessibility_granted():
    return bool(
        ApplicationServices.AXIsProcessTrustedWithOptions(
            {ApplicationServices.kAXTrustedCheckOptionPrompt: False}
        )
    )


def post_event_granted():
    return macos_compat.post_event(Quartz)


def input_monitoring_granted():
    return macos_compat.input_monitoring(Quartz)


def acquire_instance_lock():
    lock_path = Path.home() / "Library" / "Application Support" / "Beamer" / "Beamer.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


class _GestureCaptureView(AppKit.NSView):
    """Content view for the invisible gesture-capture overlay panel (see
    GestureOverlay below).

    Bug 3: the CGEventTap-based gesture path (bridge.py's
    _handle_gesture_event, fed by private NSEventType 29-32) is best-effort
    and was observed to never fire at all on macOS 27 beta -- no "gesture
    capture active" log line ever appeared. macOS instead routes trackpad
    gestures to whichever window sits directly under the cursor through
    ordinary, fully-supported NSResponder methods. Since Bug 1's cursor pin
    keeps that location fixed while redirecting, placing this (otherwise
    invisible, input-transparent-looking but not actually
    ignoresMouseEvents) panel there lets it receive gestures the normal way
    -- and because this view consumes them, the local Mac gesture no longer
    fires either.

    NOTE: three/four-finger system gestures (Mission Control, Spaces,
    App Exposé) are consumed by the system compositor before any
    application-level responder -- including this one -- ever sees them.
    Nothing running as a normal app can capture those; they remain local to
    the Mac by OS design, regardless of this overlay.
    """

    def magnifyWithEvent_(self, event):
        self._forward(gestures.MAGNIFY_TYPE, event)

    def swipeWithEvent_(self, event):
        self._forward(gestures.SWIPE_TYPE, event)

    def smartMagnifyWithEvent_(self, event):
        # Reserved, like the tap path's SMART_MAGNIFY_TYPE -- overridden
        # only so this doesn't fall through to a default AppKit handler.
        pass

    @objc.python_method
    def _forward(self, event_type, event):
        controller = getattr(self, "controller", None)
        if controller is None:
            return
        try:
            controller.handle_overlay_gesture(event_type, _GestureEventView(event))
        except Exception:
            # handle_overlay_gesture already guards its own body; this is
            # one more layer of "never let a gesture crash the app".
            logging.getLogger("Beamer").exception("overlay gesture forwarding failed")


class GestureOverlay:
    """Owns the invisible NSPanel used to capture trackpad gestures while
    redirecting (see _GestureCaptureView above). Every method here touches
    AppKit and must only ever run on the main thread -- it is driven
    exclusively from TrayApp's periodic status-refresh timer (see
    refresh_status), which already runs there, so no locking is needed.

    Creation is attempted lazily, on first use, and any failure disables the
    overlay permanently for this run: gesture capture then simply falls back
    to whatever the (best-effort, possibly nonfunctional) event tap manages
    -- no crash, no regression versus today's behaviour.
    """

    SIZE = 400.0
    PANEL_ALPHA = 1.0 / 255.0

    def __init__(self, controller, logger):
        self.controller = controller
        self.logger = logger
        self.panel = None
        self.view = None
        self.visible = False
        self.disabled = False

    def sync(self):
        """Call on every status-refresh tick. Shows the panel, repositioned
        on the controller's current cursor pin point, while redirecting;
        hides it the rest of the time. A show can lag the redirect flip by
        up to one tick of that timer (currently 0.4s), which is acceptable."""
        if self.disabled:
            return
        try:
            if self.controller.pointer_redirecting:
                self._show()
            else:
                self._hide()
        except Exception:
            self.disabled = True
            self.logger.exception(
                "gesture-capture overlay failed; falling back to tap-only gesture capture"
            )

    def _ensure_panel(self):
        if self.panel is not None:
            return True
        style = (
            AppKit.NSWindowStyleMaskBorderless
            | AppKit.NSWindowStyleMaskNonactivatingPanel
        )
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, self.SIZE, self.SIZE),
            style,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setHasShadow_(False)
        # The faintest fill there is, one step in 255: a clear window lets events through to the app
        # beneath, and 0.02 darkened a 400-point square round the pointer enough to read as a grey box.
        panel.setBackgroundColor_(AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.0, self.PANEL_ALPHA))
        panel.setIgnoresMouseEvents_(False)
        panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces)
        view = _GestureCaptureView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, self.SIZE, self.SIZE)
        )
        view.controller = self.controller
        panel.setContentView_(view)
        self.panel = panel
        self.view = view
        return True

    def _show(self):
        self._ensure_panel()
        pin = self.controller.cursor_pin_point
        if pin is not None:
            pin_x, pin_y = (pin.x, pin.y) if hasattr(pin, "x") and hasattr(pin, "y") else pin
            half = self.SIZE / 2.0
            screen = AppKit.NSScreen.mainScreen()
            # CGEventGetLocation reports a top-left-origin Quartz point;
            # AppKit screen coordinates are bottom-left-origin. Flipping
            # against the main screen's height is only exactly right for an
            # un-rotated single-display setup, which is an acceptable
            # approximation for this best-effort overlay -- worst case it's
            # centered a bit off on an unusual multi-display arrangement,
            # not that gestures stop working.
            screen_height = screen.frame().size.height if screen is not None else pin_y * 2
            frame = AppKit.NSMakeRect(pin_x - half, screen_height - pin_y - half, self.SIZE, self.SIZE)
            self.panel.setFrame_display_(frame, False)
        # Never makeKey/makeMain -- this must not steal focus from whatever
        # the user is actually looking at.
        self.panel.orderFrontRegardless()
        self.visible = True

    def _hide(self):
        if self.panel is None or not self.visible:
            return
        self.panel.orderOut_(None)
        self.visible = False


def notch_x_range():
    """The notch's x-range in global points, or None on a Mac without one. Derived from the
    two auxiliary top areas rather than hard-coded, and only when the notched screen forms the
    top of the desktop, because the engine tests it against the top of the bounding box. Only x
    is read, and x is the one axis AppKit and Quartz agree on, so nothing is flipped."""
    screens = AppKit.NSScreen.screens()
    if not screens:
        return None
    desktop_top = max(screen.frame().origin.y + screen.frame().size.height for screen in screens)
    for screen in screens:
        frame = screen.frame()
        if frame.origin.y + frame.size.height != desktop_top:
            continue
        try:
            if screen.safeAreaInsets().top <= 0:
                continue
            left = screen.auxiliaryTopLeftArea()
            right = screen.auxiliaryTopRightArea()
        except AttributeError:
            continue
        if left is None or right is None or left.size.width <= 0 or right.size.width <= 0:
            continue
        return (left.origin.x + left.size.width, right.origin.x)
    return None


def notch_depth():
    """How far the notch reaches down from the top of the desktop, in points: the safe-area inset
    of the screen notch_x_range found it on."""
    return max((screen.safeAreaInsets().top for screen in AppKit.NSScreen.screens()
                if hasattr(screen, "safeAreaInsets")), default=0.0)


def menu_bar_height(display):
    """The height in points of the menu bar across the top of `display`, a Quartz (left, top,
    right, bottom), or 0 where it has none or hides itself: the gap between the screen's top and
    its visible frame's, which the Dock never takes."""
    screens = AppKit.NSScreen.screens()
    if not screens or display is None:
        return 0.0
    left, top, _right, _bottom = display
    primary_height = screens[0].frame().size.height
    for screen in screens:
        frame, visible = screen.frame(), screen.visibleFrame()
        screen_top = frame.origin.y + frame.size.height
        if abs(frame.origin.x - left) < 1 and abs(primary_height - screen_top - top) < 1:
            return max(0.0, screen_top - (visible.origin.y + visible.size.height))
    return 0.0


def full_screen_app(*, observation=False):
    """The frontmost app's name while it is full screen, else None.

    The signal that works is Accessibility's `AXFullScreen` on the frontmost app's focused
    window. Beamer already holds Accessibility for its event tap, so this costs no new
    permission. Verified against Chrome driven by the OS's own Enter Full Screen
    shortcut: False windowed, True full screen, False again on leaving.

    ⚠ Three plausible signals were measured and do NOT work, so nobody should try them again:
    `currentSystemPresentationOptions()` stays 0, because that bit is for apps that request
    full-screen presentation explicitly rather than the green button; `NSMenu.menuBarVisible()`
    stays True throughout; and the window server reports a full-screen app's windows as
    fragments (1728x33, 1728x41, 1728x962 ...) rather than one window the size of the display,
    so a bounds comparison never matches. The bounds test is kept only as a fallback for a
    borderless full-screen game, which really is one window sized to the display and may not
    expose AXFullScreen at all.

    ⚠ Also measured: Chrome's AppleScript `fullscreen` property does not enter full screen, and
    believing it does produces a confident wrong answer. Drive the OS shortcut when testing.

    Main thread, once a second."""
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if observation:
        if app is None:
            return {"fullscreen": "unknown", "locked": True}
        if app.processIdentifier() == os.getpid():
            return {"fullscreen": "windowed", "locked": False, "app": app.bundleIdentifier() or "Beamer"}
        return _ax_full_screen_observation(app)
    if app is None:
        return None
    pid = app.processIdentifier()
    if pid == os.getpid():
        return None
    name = app.localizedName() or tr("An app")
    if _ax_full_screen(pid):
        return name
    error, displays, count = Quartz.CGGetActiveDisplayList(16, None, None)
    if error != 0:
        raise RuntimeError(f"CGGetActiveDisplayList failed: {error}")
    display_frames = []
    for display in list(displays)[:count]:
        rect = Quartz.CGDisplayBounds(display)
        display_frames.append((rect.origin.x, rect.origin.y, rect.size.width, rect.size.height))
    windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
    if _covers_a_display(windows or (), pid, display_frames):
        return name
    return None


def _ax_full_screen_observation(app):
    """An AX error or a borderless bounds match cannot confirm an escape override."""
    bundle = app.bundleIdentifier() or ""
    result = {"fullscreen": "unknown", "app": bundle or app.localizedName() or "",
              "locked": bundle == "com.apple.loginwindow"}
    try:
        fullscreen, window = _ax_full_screen(app.processIdentifier(), details=True)
        if fullscreen is None:
            return result
        result["window"] = hash(window)
        values = []
        for attribute, kind in (("AXPosition", ApplicationServices.kAXValueCGPointType),
                                ("AXSize", ApplicationServices.kAXValueCGSizeType)):
            error, value = macos_compat.ax_copy_attribute_value(window, attribute)
            if error != 0 or value is None:
                return result
            success, point = ApplicationServices.AXValueGetValue(value, kind, None)
            if not success:
                return result
            values.append(point)
        position, size = values
        x, y = position
        width, height = size
        for key, rect in desktop_mac.stable_display_map().items():
            if (width > 0 and height > 0 and rect.x - 1 <= x and rect.y - 1 <= y
                    and x + width <= rect.right + 2 and y + height <= rect.bottom + 2):
                result.update(display=key, fullscreen="confirmed" if fullscreen else "windowed")
                break
    except Exception:
        return result
    return result


def _ax_full_screen(pid, *, details=False):
    """AXFullScreen on that process's focused window. False on any Accessibility error --
    a process with no focused window, or one that exposes no such attribute, is not full
    screen as far as crossing is concerned, and this must never raise into the tap's path.
    Escape uses the same detector's tri-state result and focused window to check its display."""
    unavailable = (None, None) if details else False
    try:
        element = ApplicationServices.AXUIElementCreateApplication(pid)
        error, window = macos_compat.ax_copy_attribute_value(element, "AXFocusedWindow")
        if error != 0 or window is None:
            return unavailable
        error, value = macos_compat.ax_copy_attribute_value(window, "AXFullScreen")
        if error != 0:
            return unavailable
        return (bool(value), window) if details else bool(value)
    except Exception:
        return unavailable


def _covers_a_display(windows, pid, display_frames):
    """Whether that process has an ordinary window sized to a whole display — the borderless
    full-screen game that exposes no AXFullScreen. Both halves of this are load-bearing.

    ⚠ Only layer 0. Finder's desktop window, WindowManager's wallpaper and the window server's
    backstop are all exactly display-sized, so without the layer test clicking the desktop put
    Finder frontmost and switched crossing off.

    ⚠ The window must start at the display's own top and match its full height. There used to be
    slack of the screen's safe-area inset here, for a game that sits under the menu bar; on a
    notched Mac that inset IS the menu bar height, so every ordinary zoomed window (0, 33,
    1728x1084 on this MacBook) matched it and crossing died the moment any other app came
    forward. A game that respects the safe area is indistinguishable from a zoomed window, and
    losing crossing daily is the worse of the two errors."""
    for info in windows:
        if info.get("kCGWindowOwnerPID") != pid or info.get("kCGWindowLayer") != 0:
            continue
        bounds = info.get("kCGWindowBounds") or {}
        for x, y, width, height in display_frames:
            if (
                abs((bounds.get("X") or 0) - x) <= 1
                and abs((bounds.get("Y") or 0) - y) <= 1
                and abs((bounds.get("Width") or 0) - width) <= 1
                and abs((bounds.get("Height") or 0) - height) <= 1
            ):
                return True
    return False


class Haptics:
    """Force Touch trackpad feedback for crossing. A Mac with a mouse or an older trackpad gets
    a performer that does nothing, and any failure switches haptics off for the run rather than
    ever reaching the crossing path."""

    def __init__(self, logger):
        self.logger = logger
        try:
            self.performer = AppKit.NSHapticFeedbackManager.defaultPerformer()
        except Exception:
            self.performer = None
            self.logger.exception("haptic feedback unavailable")

    def tick(self):
        """One click of the push. macOS offers three patterns that differ in meaning, not
        strength, and no intensity at all; level change is the one for discrete steps of pressure.
        Nothing is felt unless a finger is on the trackpad at that moment."""
        self._perform(AppKit.NSHapticFeedbackPatternLevelChange)

    def thud(self):
        """The breakthrough: two ticks close together, the one way to tell it from a step."""
        self._perform(AppKit.NSHapticFeedbackPatternLevelChange)
        AppHelper.callLater(0.06, self._perform, AppKit.NSHapticFeedbackPatternLevelChange)

    def _perform(self, pattern):
        if self.performer is None:
            return
        try:
            self.performer.performFeedbackPattern_performanceTime_(
                pattern, AppKit.NSHapticFeedbackPerformanceTimeNow
            )
        except Exception:
            self.performer = None
            self.logger.exception("haptic feedback failed; haptics off for this run")


class EdgeGlow:
    """A band along the edge being pushed, in `crossing.glow_colour`: the `glow` style's width and
    opacity track pressure, the `beam` style is a thin line with a comet travelling it that runs on
    off the end at breakthrough, and both flash when the push goes through. The same borderless non-activating panel
    as GestureOverlay, with two differences that matter: it ignores mouse events, or it would
    eat the very push it is drawing, and it joins full-screen spaces as an auxiliary window so
    it sits above a full-screen app.

    Main thread only, like GestureOverlay. Pressure changes arrive through `update`; a timer
    then redraws on each display refresh until both the pressure and the flash have faded, since nothing
    arrives from the tap once the push stops. Any failure disables the glow for the run."""

    dark_appearance = staticmethod(notch_beam.dark_appearance)

    FLASH_SECONDS = 0.18
    PREVIEW_SECONDS = 0.6
    # How far a corner's light reaches along each of its two walls.
    CORNER_ARM = 200.0
    # Over how much of its length a strip shorter than its display's edge, a third of it, fades in and
    # out at each end, rather than stopping dead where the strip does.
    TAPER = 72.0

    def __init__(self, controller, logger):
        self.controller = controller
        self.logger = logger
        self.panel = None
        self.fill = None
        self.comet = None
        # A corner's second wall, and each wall's fade along it, used only in a corner.
        self.side = None
        self.masks = None
        self.visible = False
        self.disabled = False
        self.mac_edge = None
        self.region = None
        self.flash_at = None
        self.finish = 0.0
        self.centre = -notch_beam.EDGE_COMET / 2.0
        self.drawn_at = None
        self.preview_level = 0.0
        self.preview_until = 0.0
        # The pressure of a push home while the PC drives, which the Mac's own engine never sees.
        self.level_now = None
        self.timer = FrameClock(None, lambda: self._tick(None))

    def update(self, kind, step):
        if self.disabled or not getattr(getattr(self.controller, "cfg", None), "crossing", {}).get("glow", True):
            return
        try:
            if kind == "cross":
                self.flash_at = time.monotonic()
                self.finish = 1.0
            elif kind not in ("pressure", "tick"):
                return
            elif not self.visible:
                self.centre = -notch_beam.EDGE_COMET / 2.0
            self.level_now = None
            self.mac_edge = step.mac_edge
            self.region = effects_overlay.strip_on_display(step.region, step.pin,
                                                          self.controller._current_desktop_bounds())
            self._draw()
        except Exception:
            self._fail()

    def driven(self, edge, pressure, crossed, cursor, corner=None):
        """The PC is driving this Mac and pushing at the way home through `edge`, or into `corner`,
        the pointer at `cursor`. The receiver reports pressure per movement, so it drains here at
        the engine's own rate, as the PC's glow drains the Mac's push through it."""
        if self.disabled or not getattr(getattr(self.controller, "cfg", None), "crossing", {}).get("glow", True):
            return
        try:
            now = time.monotonic()
            box = self.controller._current_desktop_bounds()
            if crossed:
                self.flash_at = now
                self.finish = 1.0
                self.level_now = lambda: 0.0
            else:
                if not self.visible:
                    self.centre = -notch_beam.EDGE_COMET / 2.0
                level = float(pressure)
                self.level_now = lambda: max(0.0, level - (time.monotonic() - now) / crossing.DECAY_S)
            self.mac_edge = edge
            display = effects_overlay.display_at(cursor, box)
            self.region = (effects_overlay.corner_box(corner, display) if corner is not None
                           else crossing.CrossingEngine._strip(edge, display))
            self._draw()
        except Exception:
            self._fail()

    def own_screen(self, edge, pressure, crossed, cursor, resistance_px, source_display=None):
        """Shows pressure on the display edge the local pointer is pushing against."""
        feel = getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if self.disabled or not (feel.get("glow", True) and feel.get("local_displays", False)):
            return
        try:
            now = time.monotonic()
            box = self.controller._current_desktop_bounds()
            if crossed:
                self.flash_at = now
                self.finish = 1.0
                self.level_now = lambda: 0.0
            else:
                if not self.visible:
                    self.centre = -notch_beam.EDGE_COMET / 2.0
                level = float(pressure)
                rate = crossing.DECAY_PX_PER_SECOND / max(1.0, float(resistance_px))
                self.level_now = lambda: max(0.0, level - (time.monotonic() - now) * rate)
            self.mac_edge = edge
            display = source_display or effects_overlay.display_at(cursor, box)
            self.region = crossing.CrossingEngine._strip(edge, display)
            self._draw()
        except Exception:
            self._fail()

    def preview(self, mac_edge, level):
        """Lights the configured edge at `level` for a moment, for the resistance slider."""
        if self.disabled:
            return
        try:
            bounds = self.controller._current_desktop_bounds()
            self.mac_edge = mac_edge
            self.region = crossing.CrossingEngine._strip(mac_edge, bounds)
            self.preview_level = level
            self.preview_until = time.monotonic() + self.PREVIEW_SECONDS
            self._draw()
        except Exception:
            self._fail()

    def _fail(self):
        self.disabled = True
        self.logger.exception("edge glow failed; glow off for this run")
        try:
            self._hide()
        except Exception:
            pass

    def _tick(self, _timer):
        if self.disabled:
            self.timer.stop()
            return
        try:
            self._draw()
        except Exception:
            self._fail()
            self.timer.stop()

    def _draw(self):
        now = time.monotonic()
        elapsed = 0.0 if self.drawn_at is None else min(0.1, now - self.drawn_at)
        self.drawn_at = now
        feel = self.controller.cfg.crossing
        beam = feel["glow_style"] == "beam"
        pace = feel.get("effect_pace", effects.pace(feel.get("effect_length")))
        level = (self.level_now or self.controller.crossing_pressure_now)()
        if now < self.preview_until:
            level = max(level, self.preview_level)
        flash = 0.0
        if self.flash_at is not None:
            flash = max(0.0, 1.0 - (now - self.flash_at) / (self.FLASH_SECONDS * pace))
            if flash <= 0.0:
                self.flash_at = None
        comet = notch_beam.EDGE_COMET
        if self.finish > 0.0:
            # Run on off the end of the edge instead of stopping, and never wrap back to the start.
            self.centre = min(1.0 + comet, self.centre + elapsed / (notch_beam.EDGE_FINISH_TRAVERSE_S * pace))
            self.finish = max(0.0, self.finish - elapsed / (notch_beam.EDGE_FINISH_S * pace))
        elif level > 0.0:
            self.centre += elapsed / notch_beam.edge_traverse_seconds(level)
            if self.centre > 1.0 + comet / 2.0:
                self.centre = -comet / 2.0
        lingering = self.finish if beam else 0.0
        if (level <= 0.0 and flash <= 0.0 and lingering <= 0.0) or self.region is None or self.mac_edge is None:
            self._hide()
            self.timer.stop()
            self.drawn_at = None
            return
        self._ensure_panel()
        strength = max(level, flash, lingering)
        box = self.controller._current_desktop_bounds()
        display = effects_overlay.display_at((self.region[0] + self.region[2] / 2.0,
                                              self.region[1] + self.region[3] / 2.0), box)
        full_depth = effects.edge_depth(display[2] - display[0], display[3] - display[1],
                                        feel.get("effect_size", "medium"), feel.get("effect_size_fraction"))
        band = full_depth if beam else full_depth * (0.35 + 0.65 * max(level, flash))
        if self._corner() is not None:
            self._draw_corner(feel, beam, band, full_depth, level, flash, strength)
            return
        if self.side is not None:
            self.side.setHidden_(True)
        if self.mac_edge == "top":
            band = self._top_band(band, beam, display, full_depth)
        self.panel.setFrame_display_(self._band_frame(band), False)
        # Colour runs along the edge: top to bottom on a side, left to right along the top or bottom.
        start, end = ((0.5, 1.0), (0.5, 0.0)) if self.mac_edge in ("left", "right") else ((0.0, 0.5), (1.0, 0.5))
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        try:
            bounds = self.panel.contentView().bounds()
            for layer in (self.fill, self.comet):
                layer.setFrame_(bounds)
                layer.setStartPoint_(start)
                layer.setEndPoint_(end)
            custom_points = notch_beam.custom_gradient_points(
                feel["glow_colour"], bounds.size.width, bounds.size.height)
            if custom_points is not None:
                self.fill.setStartPoint_(custom_points[0])
                self.fill.setEndPoint_(custom_points[1])
            self.fill.setColors_(notch_beam.palette_colours(feel["glow_colour"], dark=self.dark_appearance()))
            fade = self._taper()
            ends = (lambda at: 1.0) if fade is None else (lambda at: min(1.0, at / fade, (1.0 - at) / fade))
            notch_beam.mask_edge_falloff(self.comet, self.mac_edge, beam)
            if beam:
                stops = [index / 24 for index in range(25)]
                self.comet.setLocations_(stops)
                self.comet.setColors_([
                    AppKit.NSColor.colorWithWhite_alpha_(
                        1.0, notch_beam.edge_comet_alpha(at, self.centre, flash) * ends(at)).CGColor()
                    for at in stops
                ])
                self.fill.setMask_(self.comet)
                self.fill.setOpacity_(min(1.0, strength))
            else:
                self.comet.setLocations_([0.0, 1.0] if fade is None else [0.0, fade, 1.0 - fade, 1.0])
                self.comet.setColors_([AppKit.NSColor.colorWithWhite_alpha_(1.0, a).CGColor()
                                       for a in ((1.0, 1.0) if fade is None else (0.0, 1.0, 1.0, 0.0))])
                self.fill.setMask_(self.comet)
                self.fill.setOpacity_(min(1.0, 0.3 + 0.7 * level + 0.6 * flash))
        finally:
            Quartz.CATransaction.commit()
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True
        if not getattr(self.timer, "is_alive", lambda: False)():
            self.timer.start()

    def _taper(self):
        """The fraction of the strip each end fades over when it is shorter than its display's edge,
        as a third of it is, else None."""
        box = self.controller._current_desktop_bounds()
        if box is None or self.region is None:
            return None
        x, y, width, height = self.region
        left, top, right, bottom = effects_overlay.display_at((x + width / 2.0, y + height / 2.0), box)
        length, full = (height, bottom - top) if self.mac_edge in ("left", "right") else (width, right - left)
        if length <= 0 or length >= full - 2:
            return None
        return min(0.25, self.TAPER / length)

    def _corner(self):
        """(corner name, the display's (left, top, right, bottom)) for a push into a corner's box,
        else None."""
        x, y, width, height = self.region
        if width > crossing.CORNER_PX or height > crossing.CORNER_PX:
            return None
        box = self.controller._current_desktop_bounds()
        if box is None:
            return None
        display = effects_overlay.display_at((x + width / 2.0, y + height / 2.0), box)
        return effects_overlay.corner_name(self.region, display), display

    def _top_band(self, band, beam, display, full_depth):
        """How deep the glow reaches down from the top of `display`. Over a menu bar it is scaled
        to fill the bar at full strength: the bar is about twice the band, so at the band's own
        depth it lit only the bar's top half, under the status items and the clock, and a corner's
        top arm read as a faint stripe beside the full side arm. The beam is a line and stays one."""
        bar = menu_bar_height(display)
        if beam or bar <= 0:
            return band
        if bar >= full_depth:
            return min(full_depth, band)
        return min(bar, band * bar / full_depth)

    def _draw_corner(self, feel, beam, band, full_depth, level, flash, strength):
        """The band along both of the corner's walls, brightest where they meet and fading out along
        each, so it reads as the corner rather than two edges; the beam's comet runs in along the top
        or bottom wall and out along the side. One gradient layer per wall, each masked by its fade."""
        name, (left, top, right, bottom) = self._corner()
        vertical, horizontal = name.split("_")
        arm = min(self.CORNER_ARM, right - left, bottom - top)
        x = left if horizontal == "left" else right - arm
        y = top if vertical == "top" else bottom - arm
        primary_height = AppKit.NSScreen.screens()[0].frame().size.height
        self.panel.setFrame_display_(AppKit.NSMakeRect(x, primary_height - (y + arm), arm, arm), False)
        view = self.panel.contentView()
        if self.side is None:
            self.side = Quartz.CAGradientLayer.layer()
            view.layer().addSublayer_(self.side)
            self.masks = (Quartz.CAGradientLayer.layer(), Quartz.CAGradientLayer.layer())
        colours = notch_beam.palette_colours(feel["glow_colour"], dark=self.dark_appearance())
        stops = [index / 24 for index in range(25)]
        fade = lambda u: max(0.0, 1.0 - u) ** 1.4
        # AppKit's layer space runs up from the bottom; u runs from the corner outward.
        at_top = vertical == "top"
        across = self._top_band(band, beam, (left, top, right, bottom), full_depth) if at_top else band
        walls = (
            (self.fill, self.masks[0], ((0.0, arm - across) if at_top else (0.0, 0.0), (arm, across)),
             ((1.0, 0.5), (0.0, 0.5)) if horizontal == "right" else ((0.0, 0.5), (1.0, 0.5)),
             lambda u: 0.5 * (1.0 - u)),
            (self.side, self.masks[1], ((arm - band, 0.0) if horizontal == "right" else (0.0, 0.0), (band, arm)),
             ((0.5, 1.0), (0.5, 0.0)) if at_top else ((0.5, 0.0), (0.5, 1.0)),
             lambda u: 0.5 + 0.5 * u),
        )
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        try:
            for wall, (layer, mask, frame, (start, end), path) in zip((vertical, horizontal), walls):
                layer.setHidden_(False)
                layer.setFrame_(frame)
                layer.setStartPoint_(start)
                layer.setEndPoint_(end)
                layer.setColors_(colours)
                custom_points = notch_beam.custom_gradient_points(feel["glow_colour"], *frame[1])
                if custom_points is not None:
                    layer.setStartPoint_(custom_points[0])
                    layer.setEndPoint_(custom_points[1])
                mask.setFrame_(((0.0, 0.0), frame[1]))
                mask.setStartPoint_(start)
                mask.setEndPoint_(end)
                mask.setLocations_(stops)
                mask.setColors_([
                    AppKit.NSColor.colorWithWhite_alpha_(
                        1.0, fade(u) * (notch_beam.edge_comet_alpha(path(u), self.centre, flash) if beam else 1.0)
                    ).CGColor()
                    for u in stops
                ])
                notch_beam.mask_edge_falloff(mask, wall, beam)
                layer.setMask_(mask)
                layer.setOpacity_(min(1.0, strength) if beam else min(1.0, 0.3 + 0.7 * level + 0.6 * flash))
        finally:
            Quartz.CATransaction.commit()
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True
        if not getattr(self.timer, "is_alive", lambda: False)():
            self.timer.start()

    def _band_frame(self, band):
        """The band grows inward from the strip the engine reported. Quartz rects are top-left
        origin and AppKit frames bottom-left; the flip is about the primary screen's height,
        which is exact for every arrangement because every screen is placed relative to it."""
        x, y, width, height = self.region
        edge = self.mac_edge
        if edge == "right":
            x, width = x + width - band, band
        elif edge == "left":
            width = band
        elif edge == "top":
            height = band
        else:
            y, height = y + height - band, band
        primary_height = AppKit.NSScreen.screens()[0].frame().size.height
        return AppKit.NSMakeRect(x, primary_height - (y + height), width, height)

    def _ensure_panel(self):
        if self.panel is not None:
            return
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 1, 1),
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setHasShadow_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setIgnoresMouseEvents_(True)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
        )
        view = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 1, 1))
        view.setWantsLayer_(True)
        panel.setContentView_(view)
        self.fill = Quartz.CAGradientLayer.layer()
        view.layer().addSublayer_(self.fill)
        self.comet = Quartz.CAGradientLayer.layer()
        self.panel = panel

    def _hide(self):
        if self.panel is None or not self.visible:
            return
        self.panel.orderOut_(None)
        self.visible = False


BEAMER_SITE_URL = "https://kalkmancode.co.uk/beamer"


def show_about_panel():
    """The standard About panel, with a centred credits line linking to the project's page. The
    version is passed as the VERSION file's text: Info.plist's CFBundleShortVersionString holds only
    its numeric part (setup.py), which for an alpha or beta would hide which one this is. Activates
    the app first: without it, a panel asked for from the menu-bar item alone can open behind
    everything else."""
    AppKit.NSApp.activateIgnoringOtherApps_(True)
    paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
    paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
    credits = AppKit.NSAttributedString.alloc().initWithString_attributes_(
        tr("Pair only computers you trust. They can send keyboard, pointer and clipboard data. Connections are encrypted on your network. No input or clipboard data goes to an account or relay. Optional update checks contact GitHub.\n\nRequires macOS 13 or later, Windows 10 or 11, or experimental Linux for x86-64.\n\nkalkmancode.co.uk/beamer"),
        macos_compat.native_dictionary({
            AppKit.NSLinkAttributeName: AppKit.NSURL.URLWithString_(BEAMER_SITE_URL),
            AppKit.NSParagraphStyleAttributeName: paragraph,
        }),
    )
    AppKit.NSApp.orderFrontStandardAboutPanelWithOptions_(macos_compat.native_dictionary({
        AppKit.NSAboutPanelOptionCredits: credits,
        AppKit.NSAboutPanelOptionApplicationVersion: VERSION,
    }))


def install_main_menu(control_window):
    """rumps builds a status-bar menu and no main menu at all, and Beamer is not a status-bar-only
    app: it shows a real window with text fields in it. Cmd+Q is not built into AppKit — it is the
    key equivalent of the Quit item in the application menu — so with no main menu the app could
    not be quit from the keyboard, and Cmd+C/V/A in the token field did nothing either."""
    from core.shortcut_customiser import application_defaults
    bindings = application_defaults("mac")
    bindings.update(getattr(control_window.controller.cfg, "application_shortcuts", {}))

    def item(menu, title, action, key, modifiers=None, target=None, command=None):
        if command is not None:
            chord = bindings.get(command, "")
            parts = chord.split("+")
            key = parts[-1] if chord else ""
            modifiers = 0
            for name, mask in (("ctrl", AppKit.NSEventModifierFlagControl),
                               ("alt", AppKit.NSEventModifierFlagOption),
                               ("shift", AppKit.NSEventModifierFlagShift),
                               ("cmd", AppKit.NSEventModifierFlagCommand)):
                if name in parts[:-1]:
                    modifiers |= mask
            characters = {"plus": "+", "space": " ", "tab": "\t", "enter": "\r",
                          "esc": "\x1b", "backspace": "\x7f"}
            functions = {"left": "NSLeftArrowFunctionKey", "right": "NSRightArrowFunctionKey",
                         "up": "NSUpArrowFunctionKey", "down": "NSDownArrowFunctionKey",
                         "home": "NSHomeFunctionKey", "end": "NSEndFunctionKey",
                         "page_up": "NSPageUpFunctionKey", "page_down": "NSPageDownFunctionKey",
                         "insert": "NSInsertFunctionKey", "delete": "NSDeleteFunctionKey"}
            if key in functions:
                key = getattr(AppKit, functions[key])
            elif key.startswith("f") and key[1:].isdigit():
                key = getattr(AppKit, "NSF" + key[1:] + "FunctionKey")
            else:
                key = characters.get(key, key)
        entry = menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
        if modifiers is not None:
            entry.setKeyEquivalentModifierMask_(modifiers)
        if target is not None:
            entry.setTarget_(target)
        return entry

    main_menu = AppKit.NSMenu.alloc().init()

    application_item = main_menu.addItemWithTitle_action_keyEquivalent_("Beamer", None, "")
    application_menu = AppKit.NSMenu.alloc().initWithTitle_("Beamer")
    item(application_menu, tr("About Beamer"), "showAbout:", "", target=control_window)
    application_menu.addItem_(AppKit.NSMenuItem.separatorItem())
    item(application_menu, tr("Hide Beamer"), "hide:", "h", command="hide")
    item(
        application_menu,
        tr("Hide Others"),
        "hideOtherApplications:",
        "h",
        AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagOption,
        command="hide_others",
    )
    application_menu.addItem_(AppKit.NSMenuItem.separatorItem())
    item(application_menu, tr("Quit Beamer"), "quitApp:", "q", target=control_window, command="quit")
    main_menu.setSubmenu_forItem_(application_menu, application_item)

    edit_item = main_menu.addItemWithTitle_action_keyEquivalent_(tr("Edit"), None, "")
    edit_menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Edit"))
    item(edit_menu, tr("Undo"), "undo:", "z", command="undo")
    item(
        edit_menu,
        tr("Redo"),
        "redo:",
        "z",
        AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagShift,
        command="redo",
    )
    edit_menu.addItem_(AppKit.NSMenuItem.separatorItem())
    item(edit_menu, tr("Cut"), "cut:", "x", command="cut")
    item(edit_menu, tr("Copy"), "copy:", "c", command="copy")
    item(edit_menu, tr("Paste"), "paste:", "v", command="paste")
    item(edit_menu, tr("Select All"), "selectAll:", "a", command="select_all")
    main_menu.setSubmenu_forItem_(edit_menu, edit_item)

    view_item = main_menu.addItemWithTitle_action_keyEquivalent_(tr("View"), None, "")
    view_menu = AppKit.NSMenu.alloc().initWithTitle_(tr("View"))
    for index, page in enumerate(pages.PAGES):
        title = core_alpha.titled(tr(page[1])) if page[0] in core_alpha.PAGES else tr(page[1])
        command = "page:" + page[0] if "page:" + page[0] in bindings else None
        item(view_menu, title, "showPage:", "" if command is None else str(index + 1), target=control_window,
             command=command).setTag_(index)
    view_menu.addItem_(AppKit.NSMenuItem.separatorItem())
    item(view_menu, core_alpha.titled(tr("Zoom in")), "zoomIn:", "+", target=control_window, command="zoom_in")
    item(view_menu, core_alpha.titled(tr("Zoom out")), "zoomOut:", "-", target=control_window, command="zoom_out")
    item(view_menu, core_alpha.titled(tr("Actual size")), "resetZoom:", "0", target=control_window, command="zoom_reset")
    main_menu.setSubmenu_forItem_(view_menu, view_item)

    window_item = main_menu.addItemWithTitle_action_keyEquivalent_(tr("Window"), None, "")
    window_menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Window"))
    # No target, so these travel the responder chain to whichever window is key rather than
    # being bound to one. Closing is safe to offer because the control window is created with
    # setReleasedWhenClosed_(False) and the menu-bar item reopens it.
    item(window_menu, tr("Close"), "performClose:", "w", command="close")
    item(window_menu, tr("Minimise"), "performMiniaturize:", "m", command="minimise")
    main_menu.setSubmenu_forItem_(window_menu, window_item)
    AppKit.NSApp.setWindowsMenu_(window_menu)

    AppKit.NSApp.setMainMenu_(main_menu)


@macos_compat.native_flipped
class FlippedView(AppKit.NSView):
    # Not NSTableRowView (406d929b7): outside a table, AppKit leaves a row view's subviews out of
    # the window's key loop, so Tab could not reach any control on a Settings page.
    # Every coordinate conversion asks each ancestor, so a Python answer here ran about 80,000
    # times in one first visit to Crossing; native_flipped answers in Objective-C instead.
    def isFlipped(self):
        return True


def window_fill_frame(window):
    screen = window.screen() or AppKit.NSScreen.mainScreen()
    return screen.visibleFrame() if screen else AppKit.NSMakeRect(0, 0, 1728, 1084)


def page_column_width(free, grouped=False, maximum=tokens.PAGE_CONTENT_MAX):
    inset = 2 * (tokens.GROUPED["column_inset"] if grouped else
                 tokens.PAGE_INSET if free >= 640 else tokens.CARD_PADDING)
    return min(maximum, max(0, free - inset))


def settings_normal_frame(saved, work):
    import math
    try:
        x, y, width, height = map(float, saved)
        if not all(math.isfinite(value) for value in (x, y, width, height)):
            raise ValueError
    except (TypeError, ValueError):
        width, height = 900, 640
        x = work.origin.x + (work.size.width - min(width, work.size.width)) / 2
        y = work.origin.y + (work.size.height - min(height, work.size.height)) / 2
    width = min(work.size.width, max(320, width))
    height = min(work.size.height, max(300, height))
    x = min(max(x, work.origin.x), work.origin.x + work.size.width - width)
    y = min(max(y, work.origin.y), work.origin.y + work.size.height - height)
    return x, y, width, height


def ordinary_window_frame(window):
    if (not window.isVisible() or window.isZoomed()
            or window.styleMask() & AppKit.NSWindowStyleMaskFullScreen
            or '"tilingState"' in window.stringWithSavedFrame()):
        return None
    frame = window.frame()
    return [frame.origin.x, frame.origin.y, frame.size.width, frame.size.height]


def titlebar_action(setting):
    value = (setting or "").strip().casefold()
    if value in {"fill", "zoom", "maximize"}:
        return "fill"
    if value in {"minimise", "minimize"}:
        return "minimise"
    if value in {"none", "do nothing"}:
        return None
    return "fill"


def perform_titlebar_double_click(window, setting=None):
    if setting is None:
        domain = AppKit.NSUserDefaults.standardUserDefaults().persistentDomainForName_("NSGlobalDomain") or {}
        setting = domain.get("AppleActionOnDoubleClick")
    action = titlebar_action(setting)
    if action == "fill":
        window.zoom_(None)
    elif action == "minimise":
        window.miniaturize_(None)


def perform_titlebar_drag(window, event):
    window.performWindowDragWithEvent_(event)


class TitlebarStrip(AppKit.NSView):
    def mouseDown_(self, event):
        if event.clickCount() == 1:
            perform_titlebar_drag(self.window(), event)


class SettingsWindow(AppKit.NSWindow):
    key_loop_pending = False

    @objc.python_method
    def prepare_key_loop(self):
        if self.key_loop_pending:
            self.key_loop_pending = False
            self.recalculateKeyViewLoop()

    def performKeyEquivalent_(self, event):
        search = getattr(self.delegate(), "settings_filter", None)
        if search is not None and search.has_query() and event.keyCode() == 53:
            search.cancel()
            return True
        modifiers = event.modifierFlags() & (AppKit.NSEventModifierFlagCommand
                                            | AppKit.NSEventModifierFlagControl
                                            | AppKit.NSEventModifierFlagOption)
        if modifiers == AppKit.NSEventModifierFlagCommand:
            if search is not None and event.charactersIgnoringModifiers() == "[" and search.history:
                search.back()
                return True
            if event.charactersIgnoringModifiers() == "f" and hasattr(self.delegate(), "settings_filter"):
                self.delegate().settings_filter.focus()
                return True
            direction = {"+": 1, "=": 1, "-": -1, "0": 0}.get(event.charactersIgnoringModifiers())
            if direction is not None and self.delegate() is not None:
                self.delegate()._change_zoom(direction)
                return True
        return objc.super(SettingsWindow, self).performKeyEquivalent_(event)

    @objc.python_method
    def refresh_input_focus(self):
        responder = self.firstResponder()
        if isinstance(responder, (widgets.Pressable, widgets._WrappingButton)):
            responder._ring(True)
        elif isinstance(responder, (widgets._RulerView, diagram.PushStrip, diagram.AtlasCanvas)):
            responder.refresh_keyboard_focus()
        delegate = self.delegate()
        if delegate is not None and hasattr(delegate, 'sidebar'):
            delegate.sidebar.refresh_focus()

    @objc.python_method
    def navigate_key_view(self, backwards, sender):
        self.prepare_key_loop()
        self.keyboard_navigation = True
        sidebar = self.delegate().sidebar
        sidebar_rows = [values[1] for values in sidebar.rows.values()]
        previous = self.firstResponder()
        advance = (objc.super(SettingsWindow, self).selectPreviousKeyView_ if backwards
                   else objc.super(SettingsWindow, self).selectNextKeyView_)
        advance(sender)
        if sidebar.view.isHidden():
            self.refresh_input_focus()
            return
        current = self.firstResponder()
        if previous == self or (current in sidebar_rows and previous not in sidebar_rows):
            self.makeFirstResponder_(sidebar.rows[sidebar.selected][1])
        elif previous in sidebar_rows:
            for _ in sidebar_rows:
                if self.firstResponder() not in sidebar_rows:
                    break
                advance(sender)
        self.refresh_input_focus()

    def selectNextKeyView_(self, sender):
        self.navigate_key_view(False, sender)

    def selectPreviousKeyView_(self, sender):
        self.navigate_key_view(True, sender)

    @objc.python_method
    def titlebar_background(self, point):
        content = self.contentView()
        height = content.bounds().size.height
        logical_point = content.convertPoint_fromView_(point, None)
        in_top = (0 <= logical_point.x <= content.bounds().size.width
                  and height - 18 <= logical_point.y)
        delegate = self.delegate()
        header = getattr(getattr(delegate, "sidebar", None), "header", None)
        in_header = header is not None and AppKit.NSPointInRect(
            header.convertPoint_fromView_(point, None), header.bounds()
        )
        if not (in_top or in_header):
            return False
        # Title text is a non-editable NSTextField. Traffic lights and other controls keep
        # their own clicks even when they lie inside one of the draggable backgrounds.
        hit = content.superview().hitTest_(point)
        while hit is not None:
            if isinstance(hit, (AppKit.NSButton, widgets.Pressable)):
                return False
            if isinstance(hit, AppKit.NSTextField) and hit.isEditable():
                return False
            hit = hit.superview()
        return True

    def sendEvent_(self, event):
        if event.type() == AppKit.NSEventTypeKeyDown and widgets.is_navigation_key(event):
            self.prepare_key_loop()
            self.keyboard_navigation = True
        elif event.type() in (AppKit.NSEventTypeLeftMouseDown, AppKit.NSEventTypeRightMouseDown):
            self.keyboard_navigation = False
        self.refresh_input_focus()
        # Native titlebar and sidebar events never visit TitlebarStrip. All three
        # backgrounds must use the same preference fallback, once, on mouse-up.
        if (event.type() in (AppKit.NSEventTypeLeftMouseDown, AppKit.NSEventTypeLeftMouseUp)
                and event.clickCount() == 2
                and self.titlebar_background(event.locationInWindow())):
            # Consume the second down too: native tracking may otherwise handle the up itself
            # before it reaches sendEvent:, or apply its own action as well as this one.
            if event.type() == AppKit.NSEventTypeLeftMouseUp:
                perform_titlebar_double_click(self)
            return
        objc.super(SettingsWindow, self).sendEvent_(event)


def design_slider_key_value(key, current, minimum, maximum, step, page_step):
    movement = {123: -step, 124: step, 125: -step, 126: step,
                116: page_step, 121: -page_step, 115: minimum, 119: maximum}
    if key not in movement:
        return None
    if key in (115, 119):
        return movement[key]
    return min(maximum, max(minimum, current + movement[key]))


def design_readout():
    label = widgets.Label("", theme.TYPE["readout_key"], mono=False,
                          align=AppKit.NSTextAlignmentRight)
    label.width_constraint = label.view.widthAnchor().constraintEqualToConstant_(effects.DESIGN_READOUT_WIDTH)
    label.width_constraint.setActive_(True)
    return label


def design_slider_row(title, choice, readout):
    row = widgets.stack(False, spacing=10)
    caption = widgets.Label(title, theme.TYPE["note"], ink="ink_2", wrap=True)
    # At the column breakpoint, let the wrapping caption give up a few
    # points before the slider loses its usable track.
    label_width = caption.view.widthAnchor().constraintEqualToConstant_(tokens.DESIGN_EDITOR_LABEL_WIDTH)
    label_width.setPriority_(998)
    track = choice.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(64)
    track.setPriority_(999)
    AppKit.NSLayoutConstraint.activateConstraints_([label_width, track])
    widgets.hug(choice.view, AppKit.NSLayoutPriorityDefaultLow)
    for view in (caption.view, choice.view, readout.view):
        row.addArrangedSubview_(view)
    return row


class _DesignSlider(AppKit.NSSlider):
    def keyDown_(self, event):
        if not self.isEnabled():
            return
        value = design_slider_key_value(int(event.keyCode()), self.doubleValue(),
                                        self._design_minimum, self._design_maximum,
                                        self._design_step, self._design_page_step)
        if value is None:
            return objc.super(_DesignSlider, self).keyDown_(event)
        if self.window() is not None:
            self.window().keyboard_navigation = True
        self.setDoubleValue_(value)
        self.target().fire_(self)


class _DesignSliderChoice:
    def __init__(self, title, minimum, maximum, step, scale, stops, presets, callback, description):
        self.scale, self.stops, self.presets = scale, stops, presets
        self.description = description
        self.slider = _DesignSlider.alloc().initWithFrame_(((0, 0), (240, 26)))
        self.slider.setMinValue_(minimum)
        self.slider.setMaxValue_(maximum)
        self.slider.setDoubleValue_(stops[1] * scale)
        self.slider.setContinuous_(True)
        self.slider._design_step = step
        self.slider._design_page_step = step * 5
        self.slider._design_minimum = minimum
        self.slider._design_maximum = maximum
        self.slider.setAccessibilityLabel_(title)
        self.slider.setAccessibilityHelp_(description)
        self.target = widgets.callback_target(lambda: callback(self, self.slider))
        self.slider.setTarget_(self.target)
        self.slider.setAction_("fire:")
        widgets.squeeze(self.slider)
        self.view = self.slider
        self.focusable_views = (self.slider,)

    @property
    def enabled(self):
        return self.slider.isEnabled()

    @property
    def value(self):
        numeric = self.slider.doubleValue() / self.scale
        return effects.length_preset(numeric) if self.presets is effects.LENGTHS else effects.size_preset(numeric)

    @value.setter
    def value(self, preset):
        self.set_value(preset)

    def set_numeric(self, value):
        self.slider.setDoubleValue_(round(value * self.scale))

    def set_value(self, preset):
        index = next((i for i, (key, _name) in enumerate(self.presets) if key == preset), 1)
        self.set_numeric(self.stops[index])

    def numeric_value(self):
        return self.slider.doubleValue() / self.scale

    def set_enabled(self, enabled):
        self.slider.setEnabled_(bool(enabled))

    def set_accessible_value(self, value):
        self.slider.setAccessibilityValueDescription_(value)


def grab_window_png(window):
    if not window.isVisible() or window.isMiniaturized():
        raise RuntimeError("Beamer's window is not open")
    # The frame view contains the title bar as well as the application's content view.
    view = window.contentView().superview()
    view.layoutSubtreeIfNeeded()
    bounds = view.bounds()
    bitmap = view.bitmapImageRepForCachingDisplayInRect_(bounds)
    if bitmap is None:
        raise RuntimeError("Beamer's window could not be rendered")
    view.cacheDisplayInRect_toBitmapImageRep_(bounds, bitmap)
    png = bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    logical = (round(bounds.size.width), round(bounds.size.height))
    return bytes(png), logical, window.backingScaleFactor(), (bitmap.pixelsWide(), bitmap.pixelsHigh())


_CONTROL_EXTERNAL_ATTRS = frozenset({
    "controller",
    "settings_store",
    "logger",
    "windows_input",
    "haptics",
    "preview",
    "update_checker",
    "diagnostics",
    "activation_policy_handler",
    "refresh_activity_handler",
    "direction_handler",
    "left_out_handler",
    "desktop_context_handler",
    "desktop_context_access_handler",
    "update_handler",
    "update_notice_handler",
    "screen_ink_overlay",
})

_DISPOSE_SKIP_PY_TYPES = (
    type,
    types.ModuleType,
    logging.Logger,
    SettingsStore,
    str,
    int,
    float,
    bool,
    bytes,
)

_DISPOSE_SKIP_OBJC_TYPES = (
    AppKit.NSApplication,
    AppKit.NSScreen,
    AppKit.NSColor,
    AppKit.NSFont,
    AppKit.NSImage,
    AppKit.NSNotificationCenter,
    AppKit.NSWorkspace,
    AppKit.NSRunLoop,
    AppKit.NSThread,
    AppKit.NSBundle,
    AppKit.NSAppearance,
)

_OBJC_SYSTEM_MODULES = frozenset({"AppKit", "Foundation", "Quartz", "objc", "builtins"})
_EXTERNAL_WRAPPER_PREFIXES = (
    "unittest",
    "logging",
    "tempfile",
    "pathlib",
    "threading",
    "core.",
    "bridge",
    "wake",
    "settings_store",
)


@functools.lru_cache(maxsize=None)
def _is_python_objc_type(cls):
    return (
        cls not in weakref.ProxyTypes
        and issubclass(cls, AppKit.NSObject)
        and cls.__module__ not in _OBJC_SYSTEM_MODULES
        and bool(getattr(cls, "__hasdict__", False))
    )


@functools.lru_cache(maxsize=None)
def _is_dispose_skip_objc_type(cls):
    return issubclass(cls, _DISPOSE_SKIP_OBJC_TYPES)


@functools.lru_cache(maxsize=None)
def _view_teardown_caps(cls):
    return (
        issubclass(cls, AppKit.NSControl),
        bool(cls.instancesRespondToSelector_(b"delegate")),
        bool(cls.instancesRespondToSelector_(b"setDelegate:")),
        issubclass(cls, AppKit.NSScrollView),
        issubclass(cls, AppKit.NSStackView),
        issubclass(cls, AppKit.NSBox),
        _is_python_objc_type(cls),
    )


def _is_python_objc(obj):
    return _is_python_objc_type(type(obj))


def _clear_python_objc(obj, skip=()):
    if obj is None or obj in skip:
        return
    if _is_python_objc(obj):
        obj.__dict__.clear()


def _teardown_menu(menu, skip=()):
    if menu is None:
        return
    if hasattr(menu, "delegate"):
        _clear_python_objc(menu.delegate(), skip)
        menu.setDelegate_(None)
    for item in list(menu.itemArray() or ()):
        _clear_python_objc(item.target(), skip)
        item.setTarget_(None)
        item.setAction_(None)
        item.setRepresentedObject_(None)
        submenu = item.submenu()
        if submenu is not None:
            _teardown_menu(submenu, skip)


def _collect_owned_objc(control):
    """Gather NSViews, NSWindows, NSMenus, Python NSObject helpers and UI wrappers owned by `control`."""
    seen = {id(control)}
    views = []
    windows = []
    menus = []
    py_objc = []
    py_wrappers = []

    stack = [
        val for key, val in list(control.__dict__.items())
        if key not in _CONTROL_EXTERNAL_ATTRS and val is not None
    ]
    proxy_types = weakref.ProxyTypes
    ns_object = AppKit.NSObject
    ns_view = AppKit.NSView
    ns_window = AppKit.NSWindow
    ns_menu = AppKit.NSMenu
    ns_popover = AppKit.NSPopover
    while stack:
        obj = stack.pop()
        if obj is None:
            continue
        cls = type(obj)
        if cls in proxy_types or isinstance(obj, (weakref.ReferenceType, objc.WeakRef)):
            continue
        oid = id(obj)
        if oid in seen:
            continue
        seen.add(oid)

        if isinstance(obj, ns_object):
            if isinstance(obj, ns_view):
                views.append(obj)
                _is_ctrl, _hd, _hsd, is_scroll, is_stack, is_box, is_py = _view_teardown_caps(cls)
                for subview in list(obj.subviews() or ()):
                    stack.append(subview)
                if is_stack:
                    for arranged in list(obj.arrangedSubviews() or ()):
                        stack.append(arranged)
                    for piece in closed_rows._held(obj):
                        stack.append(piece.view)
                if is_scroll:
                    document = obj.documentView()
                    if document is not None:
                        stack.append(document)
                if is_box:
                    box_content = obj.contentView()
                    if box_content is not None:
                        stack.append(box_content)
                if is_py:
                    stack.extend(v for v in obj.__dict__.values() if v is not None)
                continue
            if _is_dispose_skip_objc_type(cls):
                continue
            if isinstance(obj, ns_window):
                windows.append(obj)
                content = obj.contentView()
                if content is not None:
                    stack.append(content)
                continue
            if isinstance(obj, ns_menu):
                menus.append(obj)
                continue
            if isinstance(obj, ns_popover):
                controller = obj.contentViewController()
                if controller is not None and controller.view() is not None:
                    stack.append(controller.view())
                obj.setDelegate_(None)
                obj.close()
                continue
            if _is_python_objc_type(cls):
                py_objc.append(obj)
                stack.extend(v for v in obj.__dict__.values() if v is not None)
            continue

        if isinstance(obj, _DISPOSE_SKIP_PY_TYPES):
            continue
        if isinstance(obj, dict):
            stack.extend(v for v in obj.values() if v is not None)
        elif isinstance(obj, (list, tuple, set, frozenset, collections.deque)):
            stack.extend(v for v in obj if v is not None)
        elif not isinstance(obj, (types.FunctionType, types.MethodType)) and hasattr(obj, "__dict__"):
            if not cls.__module__.startswith(_EXTERNAL_WRAPPER_PREFIXES):
                py_wrappers.append(obj)
                for key, val in list(obj.__dict__.items()):
                    if key not in _CONTROL_EXTERNAL_ATTRS and val is not None:
                        stack.append(val)

    return views, windows, menus, py_objc, py_wrappers


def _teardown_owned_objc(control, views, windows, menus, py_objc, py_wrappers):
    skip = (control,)
    for menu in menus:
        _teardown_menu(menu, skip)

    assoc_keys = ("widgets.action_target", motion._STATE, widgets.CONTENT_REFRESH_KEY,
                  closed_rows._HELD, closed_rows._OUT)
    for view in reversed(views):
        is_ctrl, has_delegate, has_set_delegate, is_scroll, is_stack, _is_box, is_py = _view_teardown_caps(type(view))
        if is_ctrl:
            _clear_python_objc(view.target(), skip)
            view.setTarget_(None)
            view.setAction_(None)
        if has_delegate:
            try:
                _clear_python_objc(view.delegate(), skip)
            except Exception:
                pass
        if has_set_delegate:
            try:
                view.setDelegate_(None)
            except Exception:
                pass
        menu = view.menu()
        if menu is not None:
            _teardown_menu(menu, skip)
            view.setMenu_(None)
        for key in assoc_keys:
            assoc = objc.getAssociatedObject(view, key)
            if assoc is not None:
                _clear_python_objc(assoc, skip)
                objc.setAssociatedObject(view, key, None)
        for area in list(view.trackingAreas() or ()):
            _clear_python_objc(area.owner(), skip)
            view.removeTrackingArea_(area)
        if is_scroll:
            view.setDocumentView_(None)
        if is_stack:
            for arranged in list(view.arrangedSubviews() or ()):
                view.removeArrangedSubview_(arranged)
        superview = view.superview()
        if superview is not None and not isinstance(superview, (AppKit.NSScrollView, AppKit.NSSplitView)):
            view.removeFromSuperview()
        if is_py:
            view.__dict__.clear()

    for helper in py_objc:
        AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_(helper)
        helper.__dict__.clear()

    proxy_types = weakref.ProxyTypes
    method_type = types.MethodType
    for wrapper in py_wrappers:
        for key, val in list(wrapper.__dict__.items()):
            if type(val) in proxy_types:
                continue
            if val is control or (isinstance(val, method_type) and val.__self__ is control):
                setattr(wrapper, key, None)

    for win in windows:
        win.setDelegate_(None)
        win.close()
        win.setContentView_(None)


class ControlWindow(AppKit.NSObject):
    SAME_EVERYTHING_TAG = 5
    _refresh_grants = None

    def initWithController_settingsStore_logger_(self, controller, settings_store, logger):
        self = objc.super(ControlWindow, self).init()
        if self is None:
            return None
        self.controller = controller
        self.settings_store = settings_store
        self.logger = logger
        self.activation_policy_handler = None
        self.refresh_activity_handler = None
        self._settings_session_suspended = False
        self._settings_screen_locked = False
        # Before anything is built: every control takes its colours from the palette in use.
        self._appearance_choice = controller.cfg.appearance
        theme.set_dark(theme.wants_dark(controller.cfg.appearance, theme.system_dark()))
        # Set by TrayApp once it exists: the listener for the PC's input, and
        # the second way an arrangement changed here can reach the PC.
        self.windows_input = None
        # Set by TrayApp: saves one machine's direction switch (token, send= or allow_drive=).
        self.direction_handler = None
        self.left_out_handler = None
        self.desktop_context_handler = None
        self.desktop_context_access_handler = None
        self.last_capture_attempt = None
        # macOS passes keys only to a process started after Input Monitoring is granted, so a grant
        # made during this run needs a relaunch before the keyboard crosses, however ready the tap looks.
        self._capture_grants = (accessibility_granted(), input_monitoring_granted())
        self._grants_read_at = time.monotonic()
        self._remote_grant = self._capture_grants[0]
        self._remote_grant_read_at = float("-inf")
        self.granted_at_launch = all(self._capture_grants)
        self._permission_confirm_key = None
        self._fresh_probe_results = {}
        self._fresh_probe_inflight = set()
        self._permission_probe_fn = None
        self._permission_reset_runner = None
        self.update_checker = None
        self.update_handler = None
        self.update_notice_handler = None
        self.diagnostics = DiagnosticSource(VERSION)
        self.support_panel = None
        self._update = None
        self.update_url = None
        self._update_check_state = None
        self._update_install_state = None
        self._previous_update_failed = False
        self._hide_addresses = controller.cfg.hide_addresses
        # The list of paired machines and the pairing sheet; TrayApp gives it the pairing service.
        self.panel = machines_panel.MachinesPanel(controller, settings_store, logger, self, lazy=True)
        self._machines_first = None
        self.latency = collections.deque(maxlen=widgets.Spark.SAMPLES)
        self.overview_latency = overview.LatencyLog()
        self.wide = None
        # Set by TrayApp: lights the chosen edge while the resistance ruler moves.
        self.preview = None
        self.has_notch = False
        # Set by TrayApp, for the Design page's Try it; the page builds its own preview loop.
        self.haptics = None
        self.previews = None
        self._apply_serial = 0
        self._save_pending = False
        self._design_states = {}
        self._followed_version = None
        self._design_path = []
        self.same_checks = {}
        self.same_markers = {}
        self.same_table_states = {}
        self._same_undo = settings_sync.UndoSlot()
        self._same_undo_generation = 0
        # The machine the Crossing page shows and writes the ways of: an id ("" is the entry
        # migrated from 1.4.x), None while nothing is paired.
        self.chosen_peer = None
        self.viewed_machine = self.own_id()
        self._picker_choices = None
        self.machine_select = None
        self.page = None
        self.opened = False
        self.side_by_side = []
        self.window = SettingsWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (900, 640)),
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable
            | AppKit.NSWindowStyleMaskResizable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_("Beamer")
        self.window.setReleasedWhenClosed_(False)
        self.window.setMinSize_((640, 540))
        self.window.keyboard_navigation = False
        # The window always carries the palette's own appearance, never nil: the title bar's
        # buttons and text then match the palette whatever the Mac is set to, and the transparent
        # title bar takes the window's ground.
        self.window.setAppearance_(theme.appearance_named(theme.is_dark()))
        self.window.setBackgroundColor_(theme.colour("ground"))
        self.window.setTitlebarAppearsTransparent_(True)
        screen = self.window.screen() or AppKit.NSScreen.mainScreen()
        x, y, width, height = settings_normal_frame(
            self.settings_store.current().get("settings_window_frame"),
            screen.visibleFrame() if screen else AppKit.NSMakeRect(0, 0, 1728, 1084))
        self.window.setFrame_display_(((x, y), (width, height)), False)
        self._normal_frame = [x, y, width, height]
        self._frame_transition = False
        self._ui_zoom = ui_zoom.normalise(self.settings_store.current().get(ui_zoom.SETTING))
        self._ui_font = ui_font.normalise(getattr(self.controller.cfg, "ui_font", ui_font.DEFAULT))
        theme.set_ui_font(self._ui_font)
        content = ZoomContentView.alloc().initWithFrame_(self.window.contentView().frame())
        self.window.setContentView_(content)
        self._fit_window_to_zoom()
        content.set_zoom(self._ui_zoom)
        host = content
        content = content.canvas_view()
        host.setWantsLayer_(True)
        theme.tint(host.layer(), background="ground")
        content.setWantsLayer_(True)
        theme.tint(content.layer(), background="ground")
        self.appearance_watch = theme.AppearanceWatch.alloc().initWithCallback_(lambda: self._apply_appearance())

        top = TitlebarStrip.alloc().initWithFrame_(((0, 0), (900, 18)))
        top.setTranslatesAutoresizingMaskIntoConstraints_(False)
        top.setWantsLayer_(True)
        theme.tint(top.layer(), background="ground")
        top_rule = widgets.box("rule")
        top.addSubview_(top_rule)
        build = packaged_build()
        footer_text = (tr("Beamer {version}\nBuild {build}").format(version=VERSION, build=build)
                       if build else tr("Beamer {version}").format(version=VERSION))
        website = tr("Beamer’s website")
        footer_text = website + "\n" + footer_text
        self.sidebar = widgets.Sidebar(
            pages.PAGES,
            self._sidebar_select,
            footer_text=footer_text,
            footer_label=website,
            on_footer=self._open_beamer_site,
        )
        self.sidebar.footer_icon.setImage_(menu_bar_glyph("local"))
        divider = widgets.box("rule")
        pane = widgets.stack(spacing=0)
        pane.setDetachesHiddenViews_(True)
        for view in (top, self.sidebar.view, divider, pane):
            content.addSubview_(view)
        self.sidebar_width = self.sidebar.view.widthAnchor().constraintEqualToConstant_(theme.SIDEBAR_WIDTH[1])
        self.pane_leading = pane.leadingAnchor().constraintEqualToAnchor_(divider.trailingAnchor())
        AppKit.NSLayoutConstraint.activateConstraints_([
            top.topAnchor().constraintEqualToAnchor_(content.topAnchor()),
            top.leadingAnchor().constraintEqualToAnchor_(content.leadingAnchor()),
            top.trailingAnchor().constraintEqualToAnchor_(content.trailingAnchor()),
            top.heightAnchor().constraintEqualToConstant_(18),
            top_rule.leadingAnchor().constraintEqualToAnchor_(top.leadingAnchor()),
            top_rule.trailingAnchor().constraintEqualToAnchor_(top.trailingAnchor()),
            top_rule.bottomAnchor().constraintEqualToAnchor_(top.bottomAnchor()),
            top_rule.heightAnchor().constraintEqualToConstant_(1),
            self.sidebar_width,
            self.sidebar.view.topAnchor().constraintEqualToAnchor_(top.bottomAnchor()),
            self.sidebar.view.bottomAnchor().constraintEqualToAnchor_(content.bottomAnchor()),
            self.sidebar.view.leadingAnchor().constraintEqualToAnchor_(content.leadingAnchor()),
            divider.widthAnchor().constraintEqualToConstant_(1),
            divider.topAnchor().constraintEqualToAnchor_(top.bottomAnchor()),
            divider.bottomAnchor().constraintEqualToAnchor_(content.bottomAnchor()),
            divider.leadingAnchor().constraintEqualToAnchor_(self.sidebar.view.trailingAnchor()),
            pane.topAnchor().constraintEqualToAnchor_(top.bottomAnchor()),
            pane.bottomAnchor().constraintEqualToAnchor_(content.bottomAnchor()),
            self.pane_leading,
            pane.trailingAnchor().constraintEqualToAnchor_(content.trailingAnchor()),
        ])
        self.page_choice = widgets.MenuChoice(
            [(key, tr(name)) for key, name, _symbol, _purpose in pages.PAGES], self._sidebar_select)
        self._reflect_sidebar_layout()
        self.page_choice.popup.setAccessibilityLabel_(tr("Settings page"))
        self.page_choice.view.setHidden_(True)
        widgets.add(pane, self.page_choice.view)
        self.update_notice = widgets.Module()
        self.update_notice_text = widgets.Label("", theme.TYPE["body"], wrap=True)
        self.update_notice.add(self.update_notice_text.view)
        actions = widgets.stack(vertical=False, spacing=12)
        self.update_action = widgets.Button(tr("Get update"), self, "downloadUpdate:", style="primary")
        widgets.add(actions, self.update_action.view, full_width=False)
        self.update_notes = widgets.Button(tr("What's new"), self, "openUpdate:")
        self.update_dismiss = widgets.Button(tr("Hide this update notice"), self, "dismissUpdate:")
        self.update_dismiss.view.setToolTip_(tr("Hides the notice for this version."))
        widgets.add(actions, self.update_notes.view, full_width=False)
        widgets.add(actions, self.update_dismiss.view, full_width=False)
        self.update_notice.add(actions)
        self.update_notice.view.setHidden_(True)
        pane.addArrangedSubview_(self.update_notice.view)
        self.update_notice_width = self.update_notice.view.widthAnchor().constraintEqualToAnchor_(pane.widthAnchor())
        self.update_notice_width.setPriority_(AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
        # The page host is the only part of the pane that gives way when the window is resized;
        # the commit bar keeps its height on every page.
        host = widgets.stack(spacing=0)
        host.setAlignment_(AppKit.NSLayoutAttributeCenterX)
        # A hidden arranged view, such as the settings search results, must not take height.
        # Pages leave the arrangement before they are hidden, so they stay attached.
        host.setDetachesHiddenViews_(True)
        host.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationVertical
        )
        host.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationVertical
        )
        widgets.add(pane, host)
        self.page_host = host
        self.page_deck = page_deck.PageDeck(self.window.contentView(), host)
        self.arriving_page = page_deck.ArrivingPage(host)
        widgets.add(pane, widgets.hairline())
        widgets.add(pane, self._commit())

        self.page_titles = {}
        self.page_heading_rows = {}
        self.profile_indicators = {}
        self.page_heading_layout_labels = {}
        # Same on all machines: each shared page's scope line, and the notes on this Mac's own rows.
        self.scope_labels = {}
        self.own_notes = []
        self.page_paddings = {}
        self.page_width_constraints = {}
        self._page_width_states = {}
        self.pages = {}
        self.page_bodies = {}
        self.feature_modules = {}
        self.capability_ledgers = {}
        self.page_sections = {}
        self.grouped_pages = set()
        self.grouped_disclosures = {}
        self._page_builders = {
            "overview": self._overview_page,
            "crossing": self._crossing_page,
            "features": self._features_page,
            "design": self._design_page,
            "mobile": self._mobile_page,
            "transfers": self._files_page,
            "audio": self._audio_page,
            "app-beam": self._app_beam_page,
            "computers": self._computers_page,
            "readiness": self._readiness_page,
            "app": self._app_page,
            "parity": self._parity_page,
        }
        self._page_text = {key: (name, purpose) for key, name, _symbol, purpose in pages.PAGES}
        self._page_text["parity"] = (N_("What works where"),
            N_("Compare desktop operating systems and the features they support."))
        self.page_disclosures = {}
        self._visited_pages = set()
        self._page_steps = {}
        self._page_paint_steps = {}
        self._prepared_pages = set()
        self._page_timer = None
        self._page_tidy = None
        self._pairs_due = False
        self._page_quiet_from = 0.0
        self._page_warming = False
        self._requested_page = None
        self._prewarm_timer = None
        self._prewarm_key = None
        from setup_card import setup_flow
        self.setup_flow = setup_flow(self)
        import settings_filter
        self.settings_filter = settings_filter.SettingsFilter(self, pane)
        self._select_page(self._opening_page(None))
        self.window.setDelegate_(self)
        # AppKit resets every scroll view to the preferred style when a mouse or "Show scroll bars: Always"
        # changes it; a legacy scroller would take a gutter the page column does not leave room for.
        control_ref = objc.WeakRef(self)

        def _scroller_style_changed(_note):
            control = control_ref()
            if control is not None:
                AppHelper.callAfter(control._keep_overlay_scrollers)

        self.scroller_style_observer = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSPreferredScrollerStyleDidChangeNotification, None, None, _scroller_style_changed)
        return self

    @objc.python_method
    def _ensure_page(self, key):
        while self._step_page(key):
            pass
        self.page_deck.finish_entering()

    @objc.python_method
    def _step_page(self, key):
        """Return true while the page still has construction work."""
        if key in self.pages:
            return False
        work = self._page_steps.get(key)
        if work is None:
            work = self._build_page(key)
            self._page_steps[key] = work
        try:
            next(work)
        except StopIteration:
            del self._page_steps[key]
            return False
        except Exception:
            # A failed build must not leave a finished generator behind: the next visit starts over.
            self._page_steps.pop(key, None)
            raise
        return True

    @objc.python_method
    def _build_page(self, key):
        title, purpose = self._page_text[key]
        scope = tr(pages.SCOPE[key]) if key in pages.SCOPE else None
        scroll, body = yield from self._page(tr(title), tr(purpose), scope, key)
        if self._page_warming and self._requested_page is None:
            width, height = self.page_host.bounds().size
            if width > 0 and height > 0:
                # Lay out the shell while it only contains the heading. Solving the full
                # document in one idle callback would block input on the larger pages.
                scroll.setFrameSize_((width, height))
                scroll.layoutSubtreeIfNeeded()
                yield
                heading = self.page_titles[key].view
                bounds = heading.bounds()
                if not AppKit.NSIsEmptyRect(bounds):
                    bitmap = heading.bitmapImageRepForCachingDisplayInRect_(bounds)
                    if bitmap is not None:
                        heading.cacheDisplayInRect_toBitmapImageRep_(bounds, bitmap)
                yield
        scroll.setHidden_(True)
        yield
        build = self._page_builders[key](body)
        if build is not None:
            yield from build
        if key not in ("overview", "crossing", "design", "parity"):
            body.setIdentifier_("balanced-setting-list")
            yield from widgets.balance_list_row_steps(body)
        self.page_bodies[key] = body
        yield
        import grouped_settings
        yield from grouped_settings.page_adapter_steps(self, key, scroll)
        self._mount_paired_setup(key, body)
        self._index_page_disclosures(key, scroll)
        yield
        self.pages[key] = scroll
        self._load(config_to_raw(self.controller.cfg), page=key)

    def windowDidUpdate_(self, _notification):
        if self.window.isVisible() and not self._page_warming:
            self._start_page_warming()

    @objc.python_method
    def prewarm_page(self, key, delay=LAUNCH_PREWARM_DELAY):
        """Build one page in idle slices while the window is closed. It stops as soon as the
        window's own warming or a page request takes over; both continue the same build steps."""
        if key not in self._page_text or key in self.pages or self._prewarm_timer is not None:
            return
        self._prewarm_key = key
        self._prewarm_timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
            delay, False, self._prewarm_step)

    @objc.python_method
    def _prewarm_step(self, _timer):
        if not self.__dict__:
            return
        if self._prewarm_timer is not None and self._prewarm_timer is not _timer:
            self._prewarm_timer.invalidate()
        self._prewarm_timer = None
        key = self._prewarm_key
        if key in self.pages or self._page_warming or self.window.isVisible():
            return
        try:
            pending = self._advance_page_slice(key)
        except Exception:
            # The window's own build will try again, and report it, when it opens.
            logging.getLogger("Beamer").exception("Could not prepare the %s page in the background", key)
            return
        if pending:
            self._prewarm_timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
                LAUNCH_PREWARM_INTERVAL, False, self._prewarm_step)

    @objc.python_method
    def _start_page_warming(self):
        self._page_warming = True
        self._schedule_page_step()

    @objc.python_method
    def _schedule_page_step(self):
        if self._page_timer is not None or not self._page_warming:
            return
        if self._requested_page is not None:
            delay = .0001
        elif len(self._prepared_pages) < len(self._page_text) or self._page_tidy is not None:
            delay = .002
        elif self.page_deck.left_behind() or self.page_deck.stale():
            delay = max(.002, self._page_quiet_from - time.perf_counter())
        else:
            return
        # Default mode gives live resizing and menu tracking the run loop until they finish.
        self._page_timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(delay, False, self._warm_page)

    @objc.python_method
    def _warm_page(self, _timer):
        if not self.__dict__:
            return
        if self._page_timer is not None and self._page_timer is not _timer:
            self._page_timer.invalidate()
        self._page_timer = None
        requested = self._requested_page
        if requested is not None:
            destination, complete = requested
            key = pages.page_for_destination(destination)
            try:
                pending = self._advance_page_slice(key)
            except Exception:
                # Back to the page that is still there; another click tries again.
                self._requested_page = None
                self.arriving_page.clear()
                self._select_sidebar_page(self.page)
                raise
            if not pending:
                self._select_page(destination)
                if complete is not None:
                    complete()
        elif not self.settings_filter.has_pending_query():
            # Crossing is the heaviest page to build, so it is warmed first after the opening page.
            key = next((key for key in (*WARM_FIRST, *self._page_text)
                        if key in self._page_text and key not in self._prepared_pages), None)
            if key is not None:
                self._advance_page_slice(key, prepare_paint=True)
            elif time.perf_counter() >= self._page_quiet_from:
                self._tidy_pages()
        self._schedule_page_step()

    @objc.python_method
    def _tidy_pages(self):
        """One slice of putting hidden pages away and laying them out for the current width and zoom."""
        deadline = time.perf_counter() + IDLE_PAGE_SLICE
        if self._page_tidy is None:
            self._page_tidy = self._tidy_steps()
        while next(self._page_tidy, False) is not False:
            if time.perf_counter() >= deadline:
                return
        self._page_tidy = None

    @objc.python_method
    def _tidy_steps(self):
        for key in self.page_deck.left_behind():
            self.page_deck.put_away(key)
            yield
        for key in self.page_deck.stale():
            yield from self._page_width_steps(key, self.wide)
            self._set_page_column_width(key, self.page_host.bounds().size.width)
            self.page_deck.catch_up(key)
            self.pages[key].layoutSubtreeIfNeeded()
            yield

    @objc.python_method
    def _pages_moved(self):
        """A switch, resize or zoom step starts the hidden pages' tidying over, after a pause."""
        self._page_tidy = None
        self._page_quiet_from = time.perf_counter() + IDLE_TIDY_DELAY
        self._schedule_page_step()

    @objc.python_method
    def _advance_page_slice(self, key, *, prepare_paint=False, slice_seconds=IDLE_PAGE_SLICE):
        deadline = time.perf_counter() + slice_seconds
        while self._step_page(key):
            if time.perf_counter() >= deadline:
                return True
        if prepare_paint and time.perf_counter() < deadline:
            work = self._page_paint_steps.get(key)
            if work is None:
                work = self._prepare_page_paint(key)
                self._page_paint_steps[key] = work
            while time.perf_counter() < deadline:
                if next(work, False) is False:
                    del self._page_paint_steps[key]
                    self._prepared_pages.add(key)
                    break
        return False

    @objc.python_method
    def _prepare_page_paint(self, key):
        scroll = self.pages[key]
        yield from self._page_width_steps(key, self.wide)
        self._set_page_column_width(key, self.page_host.bounds().size.width)
        yield
        # In the window already, the page's first visit has no constraints left to solve.
        # What works where is a long table one link away from App, and enters when it is opened.
        while key != "parity" and self.page_deck.enter(key, scroll):
            yield
        yield
        clip = scroll.contentView()
        visible = clip.bounds()
        pending = [scroll.documentView()]
        while pending:
            view = pending.pop()
            if view.isHidden() or AppKit.NSIsEmptyRect(AppKit.NSIntersectionRect(
                    view.convertRect_toView_(view.bounds(), clip), visible)):
                continue
            # Draw into the native backing layers so the live controls can use their contents.
            layer = view.layer()
            if layer is not None:
                layer.displayIfNeeded()
            pending.extend(view.subviews())
            yield

    @objc.python_method
    def _request_page(self, destination, complete=None):
        if pages.page_for_destination(destination) not in self._page_text:
            return
        if not self._page_warming and not self.window.isVisible():
            self._select_page(destination)
            if complete is not None:
                complete()
            return
        self._page_warming = True
        self.settings_filter.cancel_pending_query()
        self.settings_filter.clear_highlight()
        self._requested_page = (destination, complete)
        self._answer_page_request(pages.page_for_destination(destination))
        if self._page_timer is not None:
            self._page_timer.invalidate()
            self._page_timer = None
        self._schedule_page_step()

    @objc.python_method
    def _answer_page_request(self, key):
        """A page that still has to be built takes over the pane at once with its title."""
        if key in self.pages:
            self.arriving_page.clear()
            return
        width = self.page_host.bounds().size.width
        column = page_column_width(width, True, self._page_column_cap(key, width))
        self.arriving_page.show(tr(self._page_text[key][0]), (width - column) / 2, {
            "overview": overview.PAGE_PADDING, "crossing": CROSSING_STAGE_PINNED_TOP,
        }.get(key, tokens.GROUPED["page_top"]))
        self._select_sidebar_page(key)
        # Keys typed now are not for the page going out of sight.
        responder = self.window.firstResponder()
        if isinstance(responder, AppKit.NSView) and responder.isDescendantOf_(self.page_host):
            self.window.makeFirstResponder_(self.sidebar.rows[self.sidebar.selected][1])

    @objc.python_method
    def _select_sidebar_page(self, key):
        self.sidebar.select("app" if key == "parity" else key)
        self.page_choice.value = "app" if key == "parity" else key

    @objc.python_method
    def _index_page_disclosures(self, key, root):
        disclosures = self.page_disclosures.setdefault(key, [])
        pending = [root]
        while pending:
            view = pending.pop()
            if isinstance(view, feature_details._DisclosureStack):
                disclosures.append(view)
            pending.extend(view.subviews())

    @objc.python_method
    def _attach_page(self, key):
        target = self.pages[key]
        self._page_paint_steps.pop(key, None)
        self._prepared_pages.add(key)
        self.page_deck.mount(key, target)
        self._visited_pages.add(key)

    @objc.python_method
    def _keep_overlay_scrollers(self):
        for scroll in [self.sidebar.navigation_scroll, *self.pages.values()]:
            scroll.setScrollerStyle_(AppKit.NSScrollerStyleOverlay)

    def windowDidResize_(self, _notification):
        self._remember_normal_frame()
        self._resize_settings()

    @objc.python_method
    def _sidebar_width_at(self, width):
        return 56 if width < 680 and self.sidebar.symbols_available else 176

    @objc.python_method
    def _resize_settings(self, *, selecting_page=False):
        width = self.window.contentView().logical_size().width
        if hasattr(self, "settings_filter"):
            self.settings_filter.resize(width)
        width_changed = width != getattr(self, "_last_resize_width", None)
        if not width_changed and not selecting_page:
            self._fit_design_stage()
            self._fit_crossing_stage()
            if self.page == 'overview':
                self._fit_overview()
            return
        compact = width < 480
        if width_changed:
            self._last_resize_width = width
            sidebar = self._sidebar_width_at(width)
            self.sidebar.view.setHidden_(compact)
            self.page_choice.view.setHidden_(not compact)
            self.sidebar_width.setConstant_(sidebar)
            # Keep the hidden sidebar's required icon and inset constraints valid.
            self.pane_leading.setConstant_(-(sidebar + 1) if compact else 0)
            self.sidebar.set_collapsed(sidebar == 56)
            if not compact:
                self.sidebar.fit_alpha_marks(sidebar)
        page_width = width - (0 if compact else self.sidebar_width.constant() + 1)
        self._apply_width(page_width)
        self._apply_page_width(self.page, self.wide)
        body_width = self._set_page_column_width(self.page, page_width)
        self.commit_width.setConstant_(body_width if self.page in getattr(self, "grouped_pages", ())
                                       else max(0, page_width - 32))
        if self.page == "design" and hasattr(self, "design_stage_width"):
            self.design_stage_width.setConstant_(body_width)
        if self.page == "crossing":
            self.crossing_stage_width.setConstant_(body_width)
        self._fit_design_stage()
        # Crossing fits its stage once the destination's controls have been refreshed.
        if not selecting_page or self.page != "crossing":
            self._fit_crossing_stage()
            self.window.contentView().layoutSubtreeIfNeeded()
            if self.page == 'overview':
                self._fit_overview()
            elif self.page == 'computers':
                details = self.overview_page.connection_details
                self.overview_page.fit_connection_details(details.frame().size.width)
            self._reflow_nested_pairs()
        if self.page == "mobile":
            self.mobile_workbench.reflow()
        self._pages_moved()

    @objc.python_method
    def _page_column_cap(self, key, width):
        return {'crossing': tokens.CROSSING_CONTENT_MAX, 'overview': width}.get(key, tokens.PAGE_CONTENT_MAX)

    @objc.python_method
    def _set_page_column_width(self, key, width):
        body_width = page_column_width(width, key in self.grouped_pages, self._page_column_cap(key, width))
        constraint = self.page_width_constraints[key]
        if constraint.constant() != body_width:
            constraint.setConstant_(body_width)
        return body_width

    @objc.python_method
    def _fit_overview(self):
        scroll = self.pages['overview']
        clip = scroll.contentView()
        self.window.contentView().layoutSubtreeIfNeeded()
        size = clip.frame().size
        if not size.width or not size.height:
            return
        column = page_column_width(size.width, grouped=True, maximum=size.width)
        self.page_width_constraints['overview'].setConstant_(column)
        self.overview_page.reflow(column, size.height)

    @objc.python_method
    def _pin_crossing_stage(self, pinned):
        """Puts the Crossing stage over the deck (True), at the top of the scrolling deck (False),
        or out of the page (None). The fixed width left the stage on the pane's trailing edge, flush
        with the window and out of line with the settings column under it, hence the centring."""
        stage = self.crossing_stage_host
        align = getattr(self, "crossing_stage_align", None)
        if align is not None:
            align.setActive_(False)
            self.crossing_stage_align = None
        parent = stage.superview()
        if isinstance(parent, AppKit.NSStackView):
            parent.removeArrangedSubview_(stage)
        stage.removeFromSuperview()
        if pinned is None:
            return
        body = self.page_bodies["crossing"]
        # Over the deck the stage carries the page's top padding; inside it, the body already does.
        stage.setEdgeInsets_(AppKit.NSEdgeInsetsMake(CROSSING_STAGE_PINNED_TOP if pinned else 0, 0, 10, 0))
        if pinned:
            self.page_host.insertArrangedSubview_atIndex_(stage, 0)
            align = stage.centerXAnchor().constraintEqualToAnchor_(body.centerXAnchor())
            align.setPriority_(999)
            align.setActive_(True)
            self.crossing_stage_align = align
        else:
            body.insertArrangedSubview_atIndex_(stage, 0)

    @objc.python_method
    def _fit_crossing_stage(self):
        """The map takes 208 points while the deck keeps its room, less down to the floor in a
        short window, and below that the whole stage scrolls with the deck rather than crush it."""
        page = getattr(self, "crossing_page", None)
        if page is None or self.page != "crossing" or getattr(self, "_refreshing_page_selection", False):
            return
        stage = self.crossing_stage_host
        map_shown = not page.frame.isHidden()
        # At 640 wide the strip has room for the tools and Identify screens, not the legend too.
        self.atlas_legend.setHidden_(not map_shown or self.crossing_stage_width.constant() < 600)
        self.window.contentView().layoutSubtreeIfNeeded()
        available = self.page_host.bounds().size.height
        # Measure the room the pinned stage would use, including its extra top inset.
        rest = stage.fittingSize().height + CROSSING_STAGE_PINNED_TOP - stage.edgeInsets().top
        if map_shown:
            rest -= page.map_height.constant()
        room = available - rest
        wanted = max(crossing_page.MAP_FLOOR, min(crossing_page.MAP_HEIGHT, room - crossing_page.DECK_ROOM))
        pinned = room - (wanted if map_shown else 0) >= crossing_page.DECK_ROOM
        if not pinned:
            # Scrolling with the deck, the map has its full height back.
            wanted = crossing_page.MAP_HEIGHT
        if hasattr(page, "grouped_panels"):
            wanted = map_viewport.map_height(available)
        if map_shown and page.map_height.constant() != wanted:
            page.map_height.setConstant_(wanted)
        if map_shown:
            # Pinned over the deck the map must not set the window's smallest height; scrolling with
            # the deck it is held, so nothing squashes it to a strip.
            page.map_height.setPriority_(499 if pinned else 750)
        if pinned != (stage.superview() == self.page_host):
            self._pin_crossing_stage(pinned)
            self.window.contentView().layoutSubtreeIfNeeded()

    @objc.python_method
    def _fit_design_stage(self):
        if self.page != "design":
            return
        grouped = getattr(self, '_grouped_fit_design_preview', None)
        if grouped is not None:
            grouped()
            return
        if getattr(self, "design_studio", False):
            return
        if not hasattr(self, "design_stage_host"):
            return
        stage = self.design_preview_stage
        self.window.contentView().layoutSubtreeIfNeeded()
        available = self.page_host.bounds().size.height
        pinned = available - stage.fittingSize().height - 24 >= 200
        if pinned == (stage.superview() == self.design_stage_host):
            return
        self.design_stage_limit.setActive_(False)
        self.design_stage_inline_width.setActive_(False)
        self.design_top_width.setActive_(False)
        self.design_stage_width.setActive_(pinned)
        parent = stage.superview()
        parent.removeArrangedSubview_(stage)
        stage.removeFromSuperview()
        top_bar = self.design_top_bar
        top_parent = top_bar.superview()
        if top_parent is not None:
            top_parent.removeArrangedSubview_(top_bar)
            top_bar.removeFromSuperview()
        if pinned:
            self.design_stage_host.insertArrangedSubview_atIndex_(top_bar, 0)
            self.design_stage_host.addArrangedSubview_(stage)
            self.page_host.insertArrangedSubview_atIndex_(self.design_stage_host, 0)
            self.design_stage_limit.setActive_(True)
        else:
            self.page_host.removeArrangedSubview_(self.design_stage_host)
            self.design_stage_host.removeFromSuperview()
            self.design_browse.insertArrangedSubview_atIndex_(top_bar, 0)
            self.design_browse.insertArrangedSubview_atIndex_(stage, 1)
            self.design_stage_inline_width.setActive_(True)
        self.design_top_width.setActive_(True)
        self.window.contentView().layoutSubtreeIfNeeded()

    @objc.python_method
    def _reflow_nested_pairs(self):
        # Each pair decides from the width its held container offers, less the padding on both
        # sides, as 1.5 did from the page column. Its own width, or its parent's, would be circular:
        # laid out beside, a pair holds itself and any stack around it at its two minimums. A pair
        # inside another sees its new width only after the outer one turns, hence the passes.
        hosts = {ledger.detail_host for ledger in self.capability_ledgers.values()}
        for _pass in range(3):
            turned = False
            for pair in self.side_by_side:
                scroll = pair.view.enclosingScrollView()
                if (scroll is not None and pair.view.window() == self.window
                        and scroll.window() == self.window and not scroll.isHidden()
                        and not pair.view.isHidden()):
                    host = pair.view.superview()
                    while host not in hosts and host.superview() != scroll.documentView():
                        host = host.superview()
                    inset = max(0, pair.view.convertRect_toView_(pair.view.bounds(), host).origin.x)
                    beside = pair._beside
                    pair.update_orientation(host.bounds().size.width - 2 * inset)
                    turned = turned or pair._beside != beside
            self.window.contentView().layoutSubtreeIfNeeded()
            if not turned:
                break

    def zoomIn_(self, _sender):
        self._change_zoom(1)

    def zoomOut_(self, _sender):
        self._change_zoom(-1)

    def resetZoom_(self, _sender):
        self._change_zoom(0)

    @objc.python_method
    def _change_zoom(self, direction):
        self._set_zoom(ui_zoom.step(self._ui_zoom, direction) if direction else 1.0)

    @objc.python_method
    def _set_zoom(self, zoom):
        if zoom == self._ui_zoom:
            return
        try:
            with self.settings_store.lock:
                settings = dict(self.settings_store.current())
                settings[ui_zoom.SETTING] = zoom
                self.settings_store.save_settings(settings)
        except SettingsError as exc:
            self.logger.warning("Could not save window zoom: %s", exc)
            return
        self._ui_zoom = zoom
        self._fit_window_to_zoom()
        self.page_deck.clear_host()
        self.window.contentView().set_zoom(zoom)
        self.windowDidResize_(None)
        if hasattr(self, "zoom_select"):
            self.zoom_select.value = zoom

    @objc.python_method
    def _set_ui_font(self, choice):
        mode = ui_font.normalise(choice)
        if mode == getattr(self, "_ui_font", ui_font.DEFAULT):
            return
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, ui_font=mode)))
        except (SettingsError, config_module.ConfigError, OSError) as exc:
            self.logger.warning("Could not save interface font: %s", exc)
            if hasattr(self, "ui_font_select"):
                self.ui_font_select.value = getattr(self, "_ui_font", ui_font.DEFAULT)
            self._say(tr(str(exc)), "fault")
            return
        self.controller.update_config(cfg)
        self._ui_font = mode
        self.page_deck.finish_entering()
        theme.apply_ui_font(mode, view=self.window.contentView())
        for host in self._detached_page_hosts():
            theme.refresh_fonts(host)
        if hasattr(self, "ui_font_select"):
            self.ui_font_select.value = mode

    @objc.python_method
    def _detached_page_hosts(self):
        """Page parts _select_page takes out of the window while another page shows (the Crossing
        stage with its header, the Design stage, the Parity header). A live font switch walks the
        window's view tree, so these are refaced on their own or they come back in the old face."""
        hosts = []
        for name in ("crossing_stage_host", "design_stage_host", "parity_header"):
            host = getattr(self, name, None)
            if host is not None and host.window() is None:
                hosts.append(host)
        return hosts

    @objc.python_method
    def _fit_window_to_zoom(self):
        screen = self.window.screen() or AppKit.NSScreen.mainScreen()
        if screen is None:
            return
        work = screen.visibleFrame()
        frame = self.window.frame()
        chrome = frame.size.height - self.window.contentRectForFrameRect_(frame).size.height
        width, height = ui_zoom.window_size(frame.size.width, frame.size.height - chrome, self._ui_zoom,
                                            theme.MIN_WINDOW, (work.size.width, work.size.height - chrome))
        self.window.setMinSize_((min(theme.MIN_WINDOW[0] * self._ui_zoom, work.size.width),
                                 min(theme.MIN_WINDOW[1] * self._ui_zoom, work.size.height)))
        height += chrome
        top = frame.origin.y + frame.size.height
        x = min(max(frame.origin.x, work.origin.x), work.origin.x + work.size.width - width)
        y = max(min(top, work.origin.y + work.size.height) - height, work.origin.y)
        self.window.setFrame_display_(((x, y), (width, height)), False)

    @objc.python_method
    def _remember_normal_frame(self):
        if self._frame_transition:
            return
        frame = ordinary_window_frame(self.window)
        if frame is not None:
            self._normal_frame = frame

    def windowDidMove_(self, _notification):
        self._remember_normal_frame()

    def windowWillEnterFullScreen_(self, _notification):
        self._remember_normal_frame()
        self._frame_transition = True

    def windowWillExitFullScreen_(self, _notification):
        self._frame_transition = True

    def windowDidExitFullScreen_(self, _notification):
        screen = self.window.screen() or AppKit.NSScreen.mainScreen()
        x, y, width, height = settings_normal_frame(self._normal_frame, screen.visibleFrame())
        self.window.setFrame_display_(((x, y), (width, height)), False)
        self._frame_transition = False

    def windowDidFailToEnterFullScreen_(self, _window):
        self._frame_transition = False

    def windowDidFailToExitFullScreen_(self, _window):
        self._frame_transition = False

    def windowDidResignKey_(self, _notification):
        customiser = getattr(self, "shortcut_customiser", None)
        if customiser is not None:
            customiser.cancel()

    def windowDidBecomeKey_(self, _notification):
        self.sidebar.refresh_focus()
        self._show_login_state()

    def windowDidMiniaturize_(self, _notification):
        self._sync_window_activity()

    def windowDidDeminiaturize_(self, _notification):
        self._sync_window_activity()

    def windowDidChangeOcclusionState_(self, _notification):
        self._sync_window_activity()

    def settingsScreenLocked_(self, _notification):
        self._settings_screen_locked = True
        self.controller.session_left()
        self._sync_window_activity()

    def accessibilityChanged_(self, _notification):
        AppHelper.callLater(1, self._recheck_capture_grants)

    @objc.python_method
    def _recheck_capture_grants(self):
        self.retry_capture(accessibility_granted(), input_monitoring_granted())

    def settingsScreenUnlocked_(self, _notification):
        self._settings_screen_locked = False
        self._sync_window_activity()
        handler = getattr(self, "audio_session_unlocked_handler", None)
        if callable(handler):
            handler()

    @objc.python_method
    def _settings_window_active(self):
        if (not self.window.isVisible() or self.window.isMiniaturized()
                or not self.window.occlusionState() & AppKit.NSWindowOcclusionStateVisible
                or self._settings_session_suspended or self._settings_screen_locked):
            return False
        try:
            session = Quartz.CGSessionCopyCurrentDictionary()
            return bool(session and (session.get("kCGSessionOnConsoleKey")
                                     or session.get("kCGSSessionOnConsoleKey"))
                        and session.get("kCGSessionLoginDoneKey", True)
                        and not session.get("CGSSessionScreenIsLocked", False))
        except Exception:
            return False

    @objc.python_method
    def _sync_window_activity(self):
        if self.refresh_activity_handler is None:
            return
        active = self._settings_window_active()
        previous = getattr(self, "_settings_was_active", False)
        self._settings_was_active = active
        if active and not previous:
            self.refresh()
        self.refresh_activity_handler(visible=active)
        self._run_previews()

    def windowWillUseStandardFrame_defaultFrame_(self, window, _default_frame):
        return window_fill_frame(window)

    @objc.python_method
    def row_returned(self):
        """A closed row is back in its page: pairs inside it have not chosen a side by side layout.
        They do once, after whatever is opening the row. A layout from inside each return left
        AppKit's engine holding a constraint it had already dropped, and the next resize crashed."""
        if not self._pairs_due:
            self._pairs_due = True
            # Held weakly: a queued call must not keep a disposed window alive.
            owner = objc.WeakRef(self)

            def reflow():
                control = owner()
                if control is not None:
                    control._reflow_returned_rows()

            AppHelper.callAfter(reflow)

    @objc.python_method
    def _reflow_returned_rows(self):
        if not self.__dict__:
            return  # disposed since the row came back
        self._pairs_due = False
        # The window may have closed, and let go of its content, since the row came back.
        if self.window.contentView() is not None:
            self._reflow_nested_pairs()

    @objc.python_method
    def _apply_width(self, width):
        """Choose the wide or narrow settings layout with a buffer around the breakpoint."""
        threshold = WIDE_WIDTH if self.wide is None else WIDE_WIDTH + (-16 if self.wide else 16)
        wide = width >= threshold
        if wide == self.wide:
            return
        self.wide = wide
        self._apply_page_width(self.page, wide)

    @objc.python_method
    def _apply_page_width(self, key, wide):
        for _ in self._page_width_steps(key, wide):
            pass

    @objc.python_method
    def _page_width_steps(self, key, wide):
        state = (self.window.contentView().logical_size().width, wide)
        if self._page_width_states.get(key) == state:
            return
        narrow = not wide
        compact = self.window.contentView().logical_size().width < 480
        top, leading, bottom, trailing = ((tokens.CARD_PADDING,) * 4 if compact
                                          else (tokens.PAGE_INSET,) * 4)
        occupied = 0 if compact else self.sidebar_width.constant() + 1
        free = self.window.contentView().logical_size().width - occupied
        leading = trailing = tokens.CARD_PADDING if free < 640 else tokens.PAGE_INSET
        if key in getattr(self, "grouped_pages", ()):
            leading = trailing = tokens.GROUPED["column_inset"]
            top = tokens.GROUPED["page_top"]
            if key == 'crossing':
                top = tokens.GROUPED['title_gap']
            if key == 'overview':
                top = bottom = overview.PAGE_PADDING
        if key == "parity":
            self.parity_header_top.setConstant_(top)
            top = 0
        constraints = self.page_paddings[key]
        for constraint, constant in zip(constraints, (top, leading, bottom, trailing)):
            constraint.setConstant_(constant)
        constraints[-1].setConstant_(-(leading + trailing))
        self.page_titles[key].set(size=tokens.TYPE["page_title"] if key in getattr(self, "grouped_pages", ()) else
                                 theme.PAGE_TITLE_NARROW if narrow else theme.PAGE_TITLE)
        pending = [self.page_bodies[key]]
        while pending:
            view = pending.pop()
            # Missing Python attributes on native views trigger a full PyObjC selector search.
            field = view.owner if isinstance(view, widgets._ResponsiveView) else None
            if isinstance(field, widgets.FieldRow):
                # Hidden rows retain their constraints on every page, including Crossing.
                field.arrange(max(1, free - leading - trailing))
            pending.extend(closed_rows.subviews(view))
            yield
        if key == "readiness":
            self.state_word.set(size=tokens.TYPE["option"])
        if key == "computers":
            for readout in (self.round_trip, self.peer):
                readout.set_narrow(narrow)
            self._show_peer()
        if key in self.capability_ledgers:
            self.capability_ledgers[key].set_narrow(narrow)
        yield
        sections = getattr(self, "page_sections", None)
        for section in (sections.get(key, ()) if isinstance(sections, dict) else ()):
            section.row.set_narrow(narrow)
            yield
        if key == "mobile":
            self.mobile_workbench.reflow()
        if key == "design":
            for section in getattr(self, "design_sections", ()):
                section.row.set_narrow(narrow)
        # The phone rows on Mobile are the panel's, so its width mode follows that page too.
        if key in ("computers", "mobile"):
            panel = self.panel
            if panel.wide != wide:
                panel.wide = wide
                panel.refresh()
        elif key == "crossing":
            # A row figure beside the Resistance eyebrow, never the page's subject.
            self.resistance_numeral.set(size=theme.TYPE["numeral_row"])
            self.double_tap_numeral.set(size=theme.TYPE["numeral_narrow" if narrow else "numeral"])
        self._page_width_states[key] = state

    @objc.python_method
    def _sidebar_select(self, key):
        # Sidebar navigation leaves the previous link or search context.
        if hasattr(self, 'settings_filter'):
            self.settings_filter.forget_origins()
        self._request_page(key)

    @objc.python_method
    def _select_page(self, key):
        self._requested_page = None
        old_destination = key
        key = pages.page_for_destination(key)
        if key not in self._page_text:
            return
        previous = self.page
        arriving = previous != key
        if previous is not None and arriving:
            self._flush()
        self._ensure_page(key)
        first_visit = key not in self._visited_pages
        if arriving and self._same_undo.group is not None:
            self._same_undo.clear()
            if self.same_markers:
                self._show_same()
        if hasattr(self, "settings_filter"):
            if self.settings_filter.has_query():
                self.settings_filter.set_query("", restore_page=False)
            self.settings_filter.results.setHidden_(True)
        if self.page == "design" and key != "design":
            self.glow_style_select.cancel()
            self.switch_style_select.cancel()
            self.tile_hover.stop()
        if self.page == "features" and key != "features":
            self.ignored_recorder.cancel()
            selected = self.feature_ledger.selected
            if selected is not None:
                self._deactivate_capability("features", selected)
        if self.page == "crossing" and key != "crossing":
            # Every section is open, so every recorder on the page is let go when it leaves.
            for section in ("crossing-ways", "shortcut", "desktop-actions"):
                self._deactivate_capability("crossing", section)
        if self.page == "app" and key != "app" and hasattr(self, 'app_shortcut_customiser'):
            self.app_shortcut_customiser.cancel()
        if self.page == "mobile" and key != "mobile":
            self.mobile_workbench.deactivate()
        self.page = key
        if hasattr(self, 'settings_filter'):
            self.settings_filter.page_changed(key)
        detached_first_visit = first_visit and previous is not None and key not in ("mobile", "audio")
        self._say(self._page_footer(key))
        if detached_first_visit:
            self._refresh_first_page_visit()
        self.standard_commit_row.setHidden_(False)
        if "parity" in self.pages:
            AppKit.NSLayoutConstraint.deactivateConstraints_(self.parity_header_alignment)
        target = self.pages[key]
        appearance = self.window.appearance()
        # The selected page inherits the window palette. Hidden pages keep their native
        # appearance so AppKit does not invalidate their layouts on a theme change.
        target.setAppearance_(None)
        arranged = self.page_host.arrangedSubviews()
        for name, scroll in self.pages.items():
            if scroll != target and scroll in arranged:
                scroll.setAppearance_(appearance)
                self.page_deck.hide(name)
        if first_visit:
            self._attach_page(key)
        self.page_deck.show(key, target)
        if "overview" in self.pages:
            self.overview_page.sync_save_fault()
            self.overview_page.connection_link.view.set_hovered(False)
        if key == "design":
            for section in getattr(self, "design_sections", ()):
                section.collapse()
            if (self.design_preview_stage.superview() == self.design_stage_host
                    and self.design_stage_host.superview() is None):
                self.page_host.insertArrangedSubview_atIndex_(self.design_stage_host, 0)
        elif "design" in self.pages and self.design_stage_host.superview() is not None:
            self.page_host.removeArrangedSubview_(self.design_stage_host)
            self.design_stage_host.removeFromSuperview()
        if key == "parity":
            if self.parity_header.superview() is None:
                self.page_host.insertArrangedSubview_atIndex_(self.parity_header, 0)
                self.parity_header_width.setActive_(True)
            AppKit.NSLayoutConstraint.activateConstraints_(self.parity_header_alignment)
        elif "parity" in self.pages and self.parity_header.superview() is not None:
            self.parity_header_width.setActive_(False)
            self.page_host.removeArrangedSubview_(self.parity_header)
            self.parity_header.removeFromSuperview()
        if key == "crossing":
            if self.crossing_stage_host.superview() is None:
                self._pin_crossing_stage(True)
        elif "crossing" in self.pages and self.crossing_stage_host.superview() == self.page_host:
            self._pin_crossing_stage(None)
        if key in {"computers", "mobile"} and getattr(self.panel, "_rows_deferred", False):
            self.panel.refresh()
        if key == "mobile":
            self.mobile_workbench.activate()
        if first_visit:
            if key == "audio" and previous is not None and hasattr(self, "audio_page"):
                self.audio_page.refresh()
            elif not detached_first_visit:
                self._refresh_first_page_visit()
        elif key in ("overview", "computers"):
            self.overview_page.refresh()
        elif key == "mobile":
            self.mobile_workbench.refresh()
        elif key == "audio" and hasattr(self, "audio_page"):
            self.audio_page.refresh()
        elif key == "app-beam":
            self.app_beam_page.refresh()
        self._resize_settings(selecting_page=True)
        self._select_sidebar_page(key)
        self.arriving_page.clear()
        if key == 'app' and hasattr(self, 'app_shortcut_customiser'):
            self.app_shortcut_customiser.refresh()
        ledger = self.capability_ledgers.get(key)
        if ledger is not None:
            ledger.collapse_all()
            ledger.selected = ledger.capabilities[0][0]
            ledger.refresh()
            self._reflow_nested_pairs()
        sections = getattr(self, "page_sections", None)
        for section in (sections.get(key, ()) if isinstance(sections, dict) else ()):
            section.collapse()
        # A link to a capability on the page already open is not an opening; it keeps what is unfolded.
        if arriving:
            self._collapse_page_disclosures(key, previous)
        if key == "crossing" and hasattr(self, "crossing_page"):
            if detached_first_visit:
                self.local_actions_editor.refresh_status()
            self.crossing_page.refresh()
            self._fit_crossing_stage()
            if arriving:
                self.atlas_canvas.fit_map()
            self._reflow_nested_pairs()
            # Users with custom painted zones open straight inside the Advanced edges deck.
            if (arriving and old_destination == "crossing"
                    and profiles.opens_in_advanced_edges(self.settings_store.current())):
                self.crossing_page.show_advanced_edges(True)
        # Both recorders listen application-wide; left armed, they would take the first key typed on
        # another page.
        if key != "crossing" and "crossing" in self.pages:
            self.key_recorder.cancel()
            for row in self.crossing_ledger.rows.values():
                row.jump.cancel()
        if key != "features" and "features" in self.pages:
            self.ignored_recorder.cancel()
        self._run_previews()
        # A newly mounted page needs its controls in the key loop immediately.
        # Coalesce pointer visits to existing pages until the next navigation key.
        self.window.key_loop_pending = not first_visit and not self.window.keyboard_navigation
        if not self.window.key_loop_pending:
            self.window.recalculateKeyViewLoop()
        # A hidden control must never retain focus, even between pointer visits.
        responder = self.window.firstResponder()
        if (isinstance(responder, AppKit.NSView)
                and responder is not self.window.contentView()
                and (responder.window() != self.window or responder.isHiddenOrHasHiddenAncestor())):
            selected = self.sidebar.rows.get(self.sidebar.selected)
            if selected is not None:
                self.window.makeFirstResponder_(selected[1])
        if old_destination in ('advanced', 'connection', 'diagnostics', 'animation', 'frame-rate') and hasattr(self, 'settings_filter'):
            section = 'playback' if key == 'design' else 'connection'
            self.settings_filter.open_destination(key, section, remember=False)

    @objc.python_method
    def _refresh_first_page_visit(self):
        # Crossing fits once after selection has mounted its stage and applied the current width.
        self._refreshing_page_selection = True
        try:
            self.refresh()
        finally:
            self._refreshing_page_selection = False

    @objc.python_method
    def _collapse_page_disclosures(self, key, previous=None):
        for page in (key, previous, "pairing"):
            for disclosure in self.page_disclosures.get(page, ()):
                disclosure.close_disclosure()
        # A window reopen comes through here as well as a page arrival, so the page's grouped
        # details rows close on both.
        for disclosure in getattr(self, "grouped_disclosures", {}).get(key, ()):
            disclosure.set_open(False)
        if key == "readiness":
            for disclosure in getattr(self, "readiness_disclosures", ()):
                disclosure.set_open(False)
        if self.panel.directions_open:
            self.panel.directions_open.clear()
            self.panel.refresh()
        if self.panel.sheet is not None:
            self.panel.network_help.view.setHidden_(True)
            self.panel.network_help_button.view.setAccessibilityHelp_(tr("Network setup help is closed"))
        if "crossing" in self.pages:
            if not self.earlier_host.isHidden():
                self._toggle_earlier()
            crossing = self.crossing_page
            if getattr(crossing, "showing_advanced_edges", False):
                crossing.show_advanced_edges(False)
            if getattr(self, "_other_ways_open", False):
                crossing.toggle_other_ways()

    @objc.python_method
    def _deactivate_capability(self, page, key):
        if page not in self.pages:
            return
        if page == "mobile" and key == "phone-connection":
            self.mobile_workbench.cancel_pairing_codes()
        if page not in {"features", "crossing"} or not key:
            return
        if key.startswith("beam"):
            if feature_flags.BEAM_ENABLED:
                self.beam_workbench.cancel()
        elif key in ("crossing", "crossing-ways"):
            for row in self.crossing_ledger.rows.values():
                row.jump.cancel()
        elif key in ("shortcut", "home-shortcut"):
            self.key_recorder.cancel()
            self.home_chord.cancel()
        elif key == "local-keys":
            self.ignored_recorder.cancel()
        elif key in ("desktop-actions", "desktop-shortcuts"):
            self.local_actions_editor.cancel_recorders()
            self.shortcut_customiser.cancel()
        elif key in ("crossing-feedback", "arrival-feedback"):
            if "design" not in self.pages:
                return
            selector = self.glow_style_select if key == "crossing-feedback" else self.switch_style_select
            selector.cancel()
            self.tile_hover.stop()
            if self.previews is not None:
                self.previews.stop()

    @objc.python_method
    def _open_beamer_site(self):
        AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(BEAMER_SITE_URL))

    @objc.python_method
    def _run_previews(self):
        """Audition remains available when desktop crossing animation is switched off."""
        if "design" not in self.pages:
            return
        wanted = self.page == "design" and self._settings_window_active()
        for library in (self.glow_style_select, self.switch_style_select):
            library.set_active(wanted)
        if wanted:
            self.previews.start()
            self.tile_hover.sync_clock()
        else:
            self.tile_hover.stop()
            self.previews.stop()

    def showPage_(self, sender):
        self.opened = True
        self._select_page(pages.KEYS[sender.tag()])
        self.show()
    @objc.python_method
    def _load(self, raw, page=None):
        loaded = self.pages if page is None else (page,)
        if "computers" in loaded:
            self.host_field.setStringValue_(str(raw["host"]))
            self.host_secret.setStringValue_(str(raw["host"]))
            self.port_field.setStringValue_(str(raw["port"]))
            self.awdl_switch.value = raw.get("disable_awdl_while_linked", False)
            self.local_control_switch.value = raw.get("local_control_enabled", True)
            self._refresh_awdl_ui()
            self._refresh_local_control_status()
        if page is None or page == "computers":
            self._show_host_field()
        if "features" in loaded:
            self.ignored_entries = list(raw["ignored_inputs"])
            self.input_mode_select.value = raw.get("input_mode", "mouse" if raw.get("mouse_only", False) else "both")
            self.independent_sources_switch.value = raw.get("independent_sources", False)
            self._refresh_input_sources(raw)
            self._render_ignored()
            self.pointer_ruler.value = round(raw["pointer_speed"] * 100)
            self.scroll_ruler.value = round(raw["scroll_speed"] * 100)
            self.pointer_numeral.set(str(self.pointer_ruler.value))
            self.scroll_numeral.set(str(self.scroll_ruler.value))
            self.reverse_scroll_box.value = raw["reverse_scroll"]
            self.pointer_box.value = raw["hide_idle_pointer"]
            self.keyboard_sync_box.value = raw.get("keyboard_sync", False)
            self.shared_pointer_box.value = raw.get("shared_pointer_mode", False)
            self.modifier_select.value = raw["key_map"] if isinstance(raw["key_map"], str) else "custom"
        if "app" in loaded:
            self.language_select.value = raw["language"]
            self.updates_switch.value = raw["check_updates"]
            self._ui_font = ui_font.normalise(raw.get("ui_font", ui_font.DEFAULT))
            self.ui_font_select.value = self._ui_font
        if "crossing" in loaded:
            self.mouse_back_home_switch.value = raw.get("mouse_back_home", False)
            self.home_pill_switch.value = raw.get("home_pill", False)
            self.escape_home_switch.value = raw.get("escape_home", False)
            self.mouse_forward_cycle_switch.value = raw.get("mouse_forward_cycle", False)
            excluded = tuple(raw.get("crossing_excluded_apps", ()))
            self._crossing_exclusions_saved = excluded
            self.crossing_exclusions.setStringValue_(", ".join(excluded))
            self.crossing_exclusions.setToolTip_("\n".join(excluded))
            if page is None or self.local_actions_editor.config != raw.get("virtual_desktops"):
                self.local_actions_editor.load(raw.get("virtual_desktops"))
            self.display_peer_editor.refresh()
        self._load_profile_controls(raw, page)
        if "design" in loaded:
            self._refresh_design_follow()

    @objc.python_method
    def _load_profile_controls(self, raw, page=None):
        loaded = self.pages if page is None else (page,)
        if page is None or self.page is None:
            self._appearance_choice = raw["appearance"]
            self._apply_appearance(self._appearance_choice)
        if "app" in loaded:
            self.appearance_select.value = self._appearance_choice
        if "design" in loaded:
            self.design_appearance_select.value = self._appearance_choice
        crossing_raw = raw["crossing"]
        if "crossing" in loaded:
            self._load_ways(crossing_raw, refresh=False)
            self.hold_box.value = crossing_raw["hold_full_screen"]
            if getattr(self, "crossing_modifier_choice", None) is not None:
                self.crossing_modifier_choice.value = raw.get("crossing_modifier", "")
            self.own_screens_resistance_box.value = crossing_raw.get("own_screens_resistance", False)
            self.own_screens_drag_bypass_box.value = crossing_raw.get("own_screens_drag_bypass", True)
            self.local_displays_box.value = crossing_raw.get("local_displays", False)
            self._refresh_own_screens_note()
        if "design" in loaded:
            self.haptics_box.value = crossing_raw["haptics"]
            self.glow_box.value = crossing_raw["glow"]
            self.notch_style_select.value = crossing_raw["notch_style"]
            self.notch_after_select.value = crossing_raw["notch_after_ms"]
            self.tick_steps_select.value = crossing_raw["haptic_steps"]
            self.shake_animation.value = self.settings_store.current().get("shake_animation", "standard")
        self._load_shared(raw, page)

    @objc.python_method
    def _reflect_profile_preferences(self):
        privacy_changed = self._show_host_field()
        self._pcs_key = None
        self._load_profile_controls(config_to_raw(self.controller.cfg))
        self._refresh_profile_pages()
        if privacy_changed:
            self._refresh_privacy()

    @objc.python_method
    def _refresh_profile_pages(self):
        if "transfers" in self.pages:
            self._refresh_clipboard()
            self._refresh_files()
            # A native field editor may remain open during a menu bar or peer switch.
            for field in (self.clipboard_exclusions, self.files_limit, self.clipboard_file_paste_limit):
                editor = field.currentEditor()
                if editor is not None:
                    editor.setString_(field.stringValue())
        if "mobile" in self.pages:
            self.mobile_workbench.refresh()
        if hasattr(self, "audio_page"):
            self.audio_page.refresh()
        self.panel.refresh()

    @objc.python_method
    def _load_shared(self, raw, page=None):
        """Reload shared values without resetting connection fields or the selected peer."""
        loaded = self.pages if page is None else (page,)
        crossing_raw = raw["crossing"]
        set_divisor(effects.frame_divisor(crossing_raw.get("frame_rate", "display")))
        if "features" in loaded:
            self._refresh_key_routes(raw)
        if "crossing" in loaded:
            self.key_recorder.set_value(raw["trigger_key"])
            self.style_select.value = raw["trigger_style"]
            self.double_tap_ruler.value = raw["double_tap_ms"]
            self.double_tap_numeral.set(str(raw["double_tap_ms"]))
            self.shortcut_goes_to.value = crossing_raw.get("shortcut_goes_to", "last")
            self.home_chord.set_value(crossing_raw.get("home_chord", "ctrl+alt+shift+h"))
            self._show_shortcut_destination_note()
            self.method_boxes["shortcut"].value = "shortcut" in crossing_raw["methods"]
            self.resistance_ruler.value = crossing_raw["resistance_px"]
            self.dragging_box.value = crossing_raw["block_while_dragging"]
            self.cursor_centering_select.value = return_edge.normalise_cursor_centering(
                crossing_raw.get("cursor_centering"))
            self.centre_pointer_on_leave_switch.value = return_edge.normalise_centre_pointer_on_leave(
                crossing_raw.get("centre_pointer_on_leave"))
        if "design" in loaded:
            self.landing_box.value = crossing_raw["shortcut_arrival"]
            self.switch_style_select.value = crossing_raw["shortcut_arrival_style"]
            self.glow_style_select.value = crossing_raw["glow_style"]
            from core import effect_gallery
            favourites = effect_gallery.migrated_favourites(raw)
            self.glow_style_select.load_favourites(favourites["crossing"])
            self.switch_style_select.load_favourites(favourites["switch"])
            self.frame_rate_select.value = crossing_raw.get("frame_rate", "display")
            self.length_select.set_numeric(crossing_raw.get("effect_pace", 1.0))
            self.size_select.set_numeric(crossing_raw.get("effect_size_fraction", 0.045))
            self.shuffle_styles_switch.value = any(crossing_raw.get(key, False) for key in (
                "surprise_style", "surprise_colour", "surprise_size", "surprise_length"))
            self._playlist_shuffle_styles = (list(crossing_raw.get("surprise_styles", []))
                                            if crossing_raw.get("surprise_style_pool") == "selected" else None)
            self._refresh_design_readouts()
            self.glow_colour_select.value = crossing_raw["glow_colour"]
            from design_page_model import shortcut_colour
            self.shortcut_colour_select.value = shortcut_colour(crossing_raw)
            self.shortcut_colour_match.value = crossing_raw.get("shortcut_colour", "match") == "match"
            self.shortcut_custom_colour_editor.load(self.shortcut_colour_select.value)
            self.custom_colour_editor.load(crossing_raw["glow_colour"])
            self._colour_sources = {
                "crossing": "named" if self.glow_colour_select.value in self.glow_colour_select.grid_cells else "custom",
                "switch": "named" if self.shortcut_colour_select.value in self.shortcut_colour_select.grid_cells else "custom"}
            self._colour_drafts.clear()
            target = getattr(self, "_design_target", None)
            if target and target[0] is not None and self.style_for_select.value == "crossing":
                self._load_design_selection()
        if page is None:
            self._reflect()
        elif page == "crossing":
            self._reflect_crossing(self._methods())
        elif page == "features":
            self._reflect_features()
        elif page == "design":
            self._reflect_design(self._methods())

    @objc.python_method
    def _reflect(self, *_ignored):
        """Keep each loaded page in step with configuration and pending edits."""
        methods = self._methods()
        if "crossing" in self.pages:
            self._reflect_crossing(methods)
        if "features" in self.pages:
            self._reflect_features()
        if "design" in self.pages:
            self._reflect_design(methods)
        for section in self.page_sections.get(self.page, ()):
            section.refresh()

    @objc.python_method
    def _reflect_design(self, methods):
        haptics, glow = self.haptics_box.value, self.glow_box.value
        for control in (self.tick_steps_select, self.try_button):
            control.set_enabled(haptics)
        self.landing_box.set_enabled(glow and not getattr(self, "_design_locked", False))
        motion.set_hidden(self.landing_row, False)
        style = self.glow_style_select.value
        # Without the effects, today's glow and notch styles draw whatever is chosen.
        notch_applies = pages.notch_style_applies(style) or not self.effects_ready
        if not self._place_chosen:
            # Until a place is picked here, the tiles show where the pointer actually crosses.
            self.place = pages.preview_place(methods)
            self.effect_method_select.value = self.place
        place = self.place
        mode = self.style_for_select.value or "crossing"
        if mode != getattr(self, "_library_mode", None):
            self._library_mode = mode
            self.glow_style_select.preview_value = None
            self.switch_style_select.preview_value = None
            self.tile_hover.stop()
        if mode == "shake":
            motion.set_hidden(self.crossing_styles_box, True)
            motion.set_hidden(self.switch_styles_box, True)
        else:
            showing, leaving = ((self.switch_styles_box, self.crossing_styles_box)
                                if mode == "switch" else (self.crossing_styles_box, self.switch_styles_box))
            if not motion.heading(leaving):
                motion.set_hidden(leaving, True, done=lambda: motion.set_hidden(showing, False))
            elif not motion.moving(leaving):
                motion.set_hidden(showing, False)
        motion.set_hidden(self.effect_method_view, mode != "crossing")
        motion.set_hidden(getattr(self, "shake_animation_row", self.shake_animation.view), mode != "shake")
        motion.set_hidden(self.design_target_header, mode != "crossing")
        for view in getattr(self, "design_motion_controls", ()):
            motion.set_hidden(view, mode == "shake")
        place_note = self.place_note_text(style, place, methods)
        self.place_note.set(place_note)
        if mode == "crossing" and place_note:
            motion.set_hidden(self.place_note.view, False)
        else:
            self.place_note.view.setHidden_(True)
        self.place_note.set(ink="amber" if place == "notch" and "notch" not in methods else "ink_3")
        motion.set_hidden(self.notch_row, not (mode == "crossing" and place == "notch" and notch_applies))
        self._refresh_colour_role()
        colour = self._preview_colour()
        # Every still redraws, cross-fading, for a new colour, place or length.
        look = (colour, place, self.length_select.value)
        if self._look is not None and look != self._look:
            for still in self.effect_stills:
                motion.cross_fade(still)
        self._look = look
        if mode == "shake":
            names = {"standard": N_("Standard"), "cloud-dust": N_("Cloud dust"),
                     "firefly-flick": N_("Firefly flick")}
            self.effect_name.set(tr(names.get(self.shake_animation.value, N_("Standard"))))
            self.effect_blurb.set(tr("Plays when a shake brings input home.") if profiles.shake_on(self.settings_store.current()) else
                                  tr("Shake to come home is off, so this never plays. Turn it on in Crossing."))
            fx = None
        elif mode == "switch":
            choice = self.switch_style_select.preview_value or self.switch_style_select.value or "match"
            fx = self._displayed_effect()
            self.effect_name.set(tr("Same as crossing: {name}").format(name=tr(fx.name)) if choice == "match" else tr(fx.name))
        else:
            fx = self._displayed_effect()
            if fx is not None:
                self.effect_name.set(tr("{name}, {intensity}").format(
                    name=tr(fx.name), intensity=tr(pages.INTENSITIES.get(fx.intensity, fx.intensity.capitalize())).lower()))
        crossing_fx = effects.preview_effect(style) if self.effects_ready else effects.CLASSIC.get(style)
        if crossing_fx is not None:
            self.switch_style_select.set_detail("match", tr("Plays {name}").format(name=tr(crossing_fx.name)))
        motion.set_hidden(self.chosen_box, fx is None and mode != "shake")
        if fx is not None:
            self.effect_blurb.set(tr(fx.blurb))
            for label in (self.effect_name, self.effect_blurb):
                label.view.setAccessibilityLabel_(label.view.stringValue())
            self.design_preview.setAccessibilityLabel_(tr("{name} preview").format(name=tr(fx.name)))
        saved_crossing = crossing_fx or effects.CLASSIC["glow"]
        saved_shortcut = self.switch_style_select.value or "match"
        shortcut_fx = effects.switch_effect("locator" if saved_shortcut == "random" else saved_shortcut, self.glow_style_select.value or "glow")
        shortcut_name = (tr("Same as crossing: {name}").format(name=tr(saved_crossing.name))
                         if saved_shortcut == "match" else tr("Randomise") if saved_shortcut == "random" else tr(shortcut_fx.name))
        self.current_design_name.set(
            f"{tr('Crossing')}: {tr(saved_crossing.name)}\n{tr('Shortcut and menu')}: {shortcut_name}")
        self._refresh_design_readouts()
        for section in getattr(self, "design_sections", ()):
            section.refresh()
        # Drawing every still is tens of milliseconds, so only what they show redraws them: the
        # colour, the place, the length, the size, the palette, and for Same as crossing the crossing style.
        stills = (colour, style, mode, self.switch_style_select.value, place,
                  self.length_select.value, self.size_select.value,
                  self.notch_style_select.value, self.notch_after_select.value, theme.is_dark())
        if stills != self._stills:
            self._stills = stills
            for still in self.effect_stills:
                still.setNeedsDisplay_(True)
            self.previews.repaint()
        self.tick_note.set(
            ({
                "quarters": tr("A tick at a quarter, half and three quarters of the push, then a double tick as the pointer goes through. macOS plays them only while a finger is on the trackpad, so press and hold Test trackpad feedback."),
                "halves": tr("One tick halfway through the push, then a double tick as the pointer goes through. macOS plays them only while a finger is on the trackpad, so press and hold Test trackpad feedback."),
                "breakthrough": tr("Nothing on the way in, then a double tick as the pointer goes through. macOS plays them only while a finger is on the trackpad, so press and hold Test trackpad feedback."),
            }.get(self.tick_steps_select.value, tr(" macOS plays them only while a finger is on the trackpad, so press and hold Test trackpad feedback.")))
            if haptics else tr("Off: the trackpad stays still while you push.")
        )
        after = (self.notch_after_select.value or 1200) / 1000
        self.notch_note.set(
            tr("The notch keeps playing for {seconds} seconds after the pointer crosses.").format(seconds=f"{after:g}")
        )
        self._run_previews()
        look = (stills, self._design_target, self.design_custom_switch.value, self.shake_animation.value,
                self.frame_rate_select.value, glow, self.landing_box.value, self.shuffle_styles_switch.value)
        previous = getattr(self, "_editor_preview_look", None)
        self._editor_preview_look = look
        if previous is not None and look != previous and self.page == "design":
            self.replayDesign_(None)

    @objc.python_method
    def _reflect_crossing(self, methods):
        rows = pages.crossing_rows(methods)
        for key, view in (("resistance", self.resistance_module.view),
                          ("shortcut", self.shortcut_module.view)):
            visible = rows[key] or key == "shortcut" and bool(getattr(self, "_trigger_conflict", ""))
            motion.set_hidden(view, not visible)
        sharing = getattr(getattr(self, "crossing_page", None), "resistance_sharing_row", None)
        if sharing is not None:
            motion.set_hidden(sharing.view, not rows["resistance"])
        deck = getattr(self, "capability_ledgers", {}).get("crossing")
        if deck is not None:
            deck.close_emptied()
        self.dragging_box.set_enabled(bool(set(methods) & {"edge", "part", "corner", "notch"}))
        if not rows["shortcut"]:
            # Hidden, an armed recorder would still take the next key typed anywhere on the page.
            self.key_recorder.cancel()
        self._show_arrangement(methods)
        self._show_shortcut_destination_note()
        self.method_boxes["shortcut"].set_detail(core_ways.shortcut_detail(
            widgets.key_title(self.key_recorder.value), self.shortcut_goes_to.value or "last"))
        hold = self.style_select.value == "hold"
        motion.set_hidden(self.double_tap_head, hold)
        self.style_hint.set(
            getattr(self, "_trigger_conflict", "") or (tr("Input is on another computer for as long as the key is held. If you jump while holding the shortcut, releasing it brings input home.")
            if hold
            else tr("Tap twice to switch; tap twice again to come back.")),
            ink="amber" if getattr(self, "_trigger_conflict", "") else "ink_2",
        )
        resistance = self.resistance_ruler.value
        self.resistance_numeral.set(str(resistance))

    @objc.python_method
    def _reflect_features(self):
        trigger = self.key_recorder.value if "crossing" in self.pages else self.controller.cfg.trigger_key
        self.ignored_recorder.set_trigger_code(KEY_NAME_TO_CODE.get(trigger))
        self.modifier_note.set({
            "semantic": tr("On a PC, Command acts as Ctrl and Control acts as the Windows key."),
            "positional": tr("On a PC, Command acts as the Windows key and Control stays Ctrl."),
        }.get(self.modifier_select.value, tr("Custom key mapping is kept.")))

    @objc.python_method
    def _selected_ways(self):
        if self.chosen_peer is not None:
            return core_ways.ways(self._view_settings(), self.chosen_peer)
        flat = self.controller.cfg.crossing
        return dict(side=flat["edge"], methods=flat["methods"], parts=flat["edge_parts"], corner=flat["corner"])

    @objc.python_method
    def _methods(self):
        return self._methods_for(self._selected_ways()["methods"])

    @objc.python_method
    def _methods_for(self, configured):
        methods = [way for way in configured if way != "shortcut"]
        if (self.method_boxes["shortcut"].value if "crossing" in self.pages
                else "shortcut" in self.controller.cfg.crossing["methods"]):
            methods.append("shortcut")
        return methods

    @objc.python_method
    def _load_ways(self, flat=None, *, refresh=True):
        peers = peerlist.desktops(self._view_settings()["peers"])
        if self.chosen_peer not in {entry["id"] for entry in peers}:
            self.chosen_peer = peers[0]["id"] if peers else None
        if refresh:
            self._show_machines()
    @objc.python_method
    def _show_machines(self):
        self._refresh_design_targets()
        if "crossing" in self.pages:
            remote = self._editing_other()
            viewed = self._view_settings()
            self.crossing_ledger.refresh(viewed, self.chosen_peer, remote=remote,
                read_only=remote and "profiles" not in self._profile_caps().get(self.viewed_machine, ()),
                has_notch=(self.settings_store.current()["crossing_desk"].get("status", {}).get(
                           self.viewed_machine, {}).get("value", {}).get("platform") == "mac"
                           if remote else self.has_notch))
            self._show_computer_list()
    @objc.python_method
    def _machine_picked(self, peer):
        # A change still waiting out the pause belongs to the machine being left.
        self._flush()
        self.chosen_peer = peer
        self._load_ways()
        self._reflect()

    @objc.python_method
    def _flush(self):
        """Writes a change still waiting out _changed's pause now, and the pause then writes nothing."""
        if self._save_pending:
            self._apply_serial += 1
            self._apply_settings()

    @objc.python_method
    def _flush_profile_edits(self):
        self._flush()
        if "transfers" not in self.pages:
            return
        for field, save in ((self.clipboard_exclusions, self.clipboardExclusionsChanged_),
                            (self.files_limit, self.filesLimitChanged_)):
            editor = field.currentEditor()
            if editor is not None and editor.string() != field.stringValue():
                field.validateEditing()
                save(field)

    @objc.python_method
    def _chosen_label(self):
        """What the page calls the chosen machine; with nothing paired, what it always has."""
        peers = self.settings_store.current()["peers"]
        labels = peerlist.labels(peers, hide=self.controller.cfg.hide_addresses)
        found = next((labels[entry["token"]] for entry in peers if entry["id"] == self.chosen_peer), None)
        if found:
            return found
        cfg = self.controller.cfg
        return tr("the other computer") if cfg.hide_addresses else link_state.peer_name(cfg)

    @objc.python_method
    def _show_arrangement(self, methods=None):
        if "crossing" not in self.pages:
            self._show_profiles()
            return
        self._refresh_display_size()
        settings = self._view_settings()
        own = settings.get("machine_id", "")
        entries = {entry["id"]: entry for entry in peerlist.desktops(settings["peers"])}
        stored = self._atlas_layout_for(settings)
        excluded = {peer for peer, entry in entries.items() if entry.get("left_out")
                    or entry.get("dormant") or entry.get("in_use", True) is False}
        tiles = {key: dict(tile) for key, tile in stored.items() if key not in excluded}
        caps = self._design_peer_caps()
        capable = self._crossing_args()["capable"]
        if self._editing_other():
            capable = set(tiles)
        result = core_ways.compile_layout(settings, tiles, capable=capable,
            platform=profiles.view_platform(self.settings_store.current(), own) if self._editing_other() else "mac")
        states = result.get("tiles", {})
        names = {peer: self._peer_label(settings["peers"], peer) or tr(peerlist.UNNAMED)
                 for peer in entries}
        names[self.own_id()] = tr("This Mac")
        if self._editing_other():
            names[own] = self._peer_label(self.settings_store.current()["peers"], own) or tr("Another computer")
            if not self.controller.cfg.hide_addresses:
                names[own] = settings["name"]
        older = {peer for peer, values in caps.items() if "layout" not in values}
        for peer, entry in entries.items():
            held = core_ways.ways(settings, peer)
            picked = core_ways.picked_thirds(held["methods"], held["parts"])
            state = dict(states.get(peer, {"state": "gap", "thirds": []}))
            state.update(in_use=entry.get("in_use", True) is True, linked=self._live(peer),
                         platform={"macos": "macOS"}.get(entry.get("platform", ""), machines.platform_name(entry.get("platform", ""))),
                         version=entry.get("app", ""), crosses=core_ways.crosses_on_map(settings, peer),
                         picked_thirds=picked,
                         lit_thirds=[part for part in picked if part in state.get("thirds", picked)]
                         if "part" in held["methods"] else [],
                         edge_off=not bool(picked))
            wraps = [wrap["side"] for wrap in state.get("wraps", [])]
            state["wrap_sides"] = [side for side in core_ways.EDGES if side in wraps] if peer not in excluded else []
            state["corner_ways"] = ([corner for corner in core_ways.CORNERS if corner in state.get("corners", [])]
                                    if peer not in excluded else [])
            reach_corners = self._reach(peer, settings)["corners"] if peer not in excluded else {}
            state["corner_options"] = [corner for corner in core_ways.CORNERS
                                        if corner in state["corner_ways"]
                                        or reach_corners.get(corner, {}).get("state") == "free"]
            state["kept_sides"] = []
            if peer not in excluded and held["edges"]:
                sides = self._reach(peer, settings)["sides"]
                state["kept_sides"] = [side for side in core_ways.EDGES if sides[side]["state"] == "kept"]
            has_notch = (profiles.view_platform(self.settings_store.current(), own) == "mac"
                         if self._editing_other() else self.has_notch)
            state["notch_way"] = bool(peer not in excluded and has_notch and "notch" in held["methods"])
            states[peer] = state
        try:
            notch = diagram.notch_span(self.controller.notch_range, self.controller.crossing_display_map())
        except Exception:
            notch = None
        if self._editing_other():
            notch = None
        self.atlas_canvas.show_layout(
            tiles, {own: {"state": "this", "platform": ("macOS" if not self._editing_other()
                         or profiles.view_platform(self.settings_store.current(), own) == "mac" else "PC"), "notch_span": notch,
                         "machine_name": ("" if self.controller.cfg.hide_addresses else
                                          settings.get("name", "") or socket.gethostname().split(".")[0])}, **states},
            names, own, own if profiles.same_ways_on(self.settings_store.current()) else self.chosen_peer or own,
            cycle={peer: entry.get("shortcut_cycle") is not False for peer, entry in entries.items()},
            cycle_enabled=not self._editing_other() and (self.shortcut_goes_to.value or "last") == "ticked", older=older,
            animate=motion.live(self.atlas_canvas),
            tile_words={machine: profiles.tile_word(self.settings_store.current(), machine,
                linked=machine == self.own_id() or self._live(machine),
                caps=("profiles",) if machine == self.own_id() else self._profile_caps().get(machine, ()))
                for machine in tiles},
            machine_picker=profiles.same_ways_on(self.settings_store.current()),
            fixed_machine_id=self.own_id(),
            display_labels={self.own_id(): {display: self._peer_label(
                self.settings_store.current().get("peers", []), binding.get("peer"))
                for display, binding in self.settings_store.current().get("display_peers", {}).get("assignments", {}).items()
                if isinstance(binding, dict)}},
            read_only=self._editing_other() and "profiles" not in self._profile_caps().get(own, ()))
        authoritative = self.settings_store.current()
        from core import screen_names as core_screen_names
        self.atlas_canvas.set_screen_names(core_screen_names.display_name_map(authoritative, tiles))
        self.atlas_canvas.set_advanced_edges(
            profiles.advanced_edges_on(authoritative) and not self._editing_other()
        )
        crossing_page = getattr(self, "crossing_page", None)
        if hasattr(crossing_page, "segment_bar"):
            crossing_page.segment_bar.refresh(authoritative)
        if hasattr(crossing_page, "resistance_editor"):
            crossing_page.resistance_editor.refresh(authoritative)
        if hasattr(crossing_page, "screen_editor"):
            crossing_page.screen_editor.refresh(authoritative)
        if hasattr(crossing_page, "overlap_fix"):
            local = not self._editing_other()
            overlap = local and core_ways.overlap_snap(tiles, own) is not None
            crossing_page.overlap_fix.setHidden_(not overlap)
        zone_machine = (self.viewed_machine if profiles.same_ways_on(authoritative)
                        else self.own_id())
        self._refresh_zone_editor(authoritative, machine=zone_machine)
        self._show_machines()
        self._show_profiles()
    @objc.python_method
    def _atlas_default_layout(self, settings):
        return core_ways.derive_layout(settings, gap=0)

    @objc.python_method
    def _atlas_layout_for(self, settings):
        return self._atlas_default_layout(settings)

    @objc.python_method
    def _mount_zone_editor(self, module):
        self.zone_editor_module = widgets.Module()
        self.zone_editor_title = widgets.Label(tr("Paint zones"), theme.TYPE["body"], 600)
        self.zone_editor_module.add(self.zone_editor_title.view)
        self.zone_editor_module.add(widgets.Label(
            tr("Choose an action, then drag along a screen edge. Drawing over a zone replaces the covered part."),
            theme.TYPE["note"], ink="ink_2", wrap=True).view)
        self.zone_job_choice = widgets.MenuChoice([], label=tr("New zone action"))
        self.zone_editor_module.add(self.zone_job_choice.view)
        self.zone_desktop_choice = widgets.MenuChoice(
            [(str(number), tr("Switch to desktop {number}").format(number=number)) for number in range(1, 17)],
            label=tr("Desktop number"), on_change=self._edge_action_changed, width=180)
        self.zone_desktop_choice.value = "1"
        self.zone_desktop_choice.view.setHidden_(True)
        self.zone_editor_module.add(self.zone_desktop_choice.view)
        self.zone_list = widgets.stack(spacing=4)
        self.zone_editor_module.add(self.zone_list)
        self.zone_notch_label = widgets.Label(tr("Notch marker"), theme.TYPE["body"], 600)
        self.zone_notch_display = widgets.MenuChoice([], label=tr("Screen"))
        self.zone_notch_choice = widgets.MenuChoice([], label=tr("Notch action"),
                                                    on_change=self._notch_job_changed)
        self.zone_notch_note = widgets.Label(
            tr("The notch marker is separate from painted edge zones."), theme.TYPE["note"],
            ink="ink_2", wrap=True)
        self.zone_editor_module.add(self.zone_notch_label.view)
        self.zone_editor_module.add(self.zone_notch_display.view)
        self.zone_editor_module.add(self.zone_notch_choice.view)
        self.zone_editor_module.add(self.zone_notch_note.view)
        self.zone_notch_display.on_change = self._zone_notch_display_changed
        module.add(self.zone_editor_module.view)
        self._refresh_zone_editor()

    @objc.python_method
    def _zone_job_choices(self, settings, computer=None):
        choices = [("hold", tr("Keep pointer here"))]
        if feature_flags.BEAM_ENABLED:
            choices += [("wrap", tr("Wrap round")), ("next", tr("Next desktop")),
                        ("previous", tr("Previous desktop")), ("desktop:1", tr("Go to desktop…"))]
        computer = computer or settings.get("machine_id")
        own = settings.get("machine_id")
        # Window targets belong to Local actions. Selecting a saved shell zone below retains
        # its identity, but new zones must never inherit the live terminal-window inventory.
        if computer != own and own:
            choices.append((f"cross:{own}", tr("Cross to {name}").format(name=tr("This Mac"))))
        for entry in peerlist.desktops(settings.get("peers", [])):
            peer = entry.get("id")
            if peer and peer != computer and entry.get("left_out") is not True:
                name = self._peer_label(settings.get("peers", []), peer) or tr("Another computer")
                choices.append((f"cross:{peer}", tr("Cross to {name}").format(name=name)))
        return choices

    @objc.python_method
    def _zone_display_choices(self, settings, computer):
        tile = self._atlas_layout_for(settings).get(computer, {})
        displays = tile.get("displays", {}) if isinstance(tile, dict) else {}
        return [(str(display), tr("Screen {number}").format(number=index))
                for index, display in enumerate(displays, 1)] or [("0", tr("Screen 1"))]

    @objc.python_method
    def _clear_zone_rows(self):
        for view in list(self.zone_list.arrangedSubviews()):
            self.zone_list.removeArrangedSubview_(view)
            view.removeFromSuperview()

    @objc.python_method
    def _refresh_zone_editor(self, settings=None, machine=None):
        if not hasattr(self, "zone_list"):
            return
        settings = settings or self.settings_store.current()
        document = self._local_zone_document(settings)
        machine = machine or (self.viewed_machine if profiles.same_ways_on(settings)
                              else self.own_id())
        self.zone_job_choice.set_choices(self._zone_job_choices(settings, machine))
        target = self.chosen_peer if machine == self.own_id() else self.own_id()
        cross_jobs = [key for key, _label in self.zone_job_choice.choices if key.startswith("cross:")]
        preferred = f"cross:{target}"
        preferred = preferred if preferred in cross_jobs else next(iter(cross_jobs), "hold")
        context = (machine, preferred)
        if getattr(self, "_zone_job_context", None) != context:
            self.zone_job_choice.value = preferred
            self._zone_job_context = context
        labels = {entry.get("id"): self._peer_label(
            settings.get("peers", []), entry.get("id")) or tr("Another computer")
            for entry in peerlist.desktops(settings.get("peers", []))}
        labels[self.own_id()] = tr("This Mac")
        displays = self._zone_display_choices(settings, machine)
        display_ids = {key for key, _label in displays}
        selected = getattr(self, "_zone_display_id", "")
        self.zone_notch_display.set_choices(displays)
        selected = selected if selected in display_ids else displays[0][0]
        self.zone_notch_display.value = selected
        self._zone_display_id = selected
        self._clear_zone_rows()
        notch = next((row for row in document["notches"]
                      if row["computer"] == machine and row["display"] == selected), None)
        notch_job = notch.get("job") if notch else None
        notch_choices = [("off", tr("Off")), ("blocked", tr("Blocked"))]
        notch_choices.extend((f"cross:{peer}", tr("Cross to {name}").format(name=name))
                             for peer, name in labels.items() if peer != machine)
        self.zone_notch_choice.set_choices(notch_choices)
        value = ("off" if notch_job is None else "blocked" if notch_job.get("kind") == "blocked"
                 else f"cross:{notch_job.get('target')}")
        self.zone_notch_choice.value = value if value in {key for key, _label in notch_choices} else "off"
        platform_name = profiles.view_platform(settings, machine)
        has_notch = (machine == self.own_id() and self.has_notch) or platform_name == "mac"
        for view in (self.zone_notch_label.view, self.zone_notch_choice.view, self.zone_notch_note.view):
            view.setHidden_(not has_notch)
        self.zone_notch_display.view.setHidden_(hasattr(self, "edge_canvas") or len(displays) < 2)
        shortcut_only = getattr(self, "_shortcut_only", False)
        can_edit = not self.atlas_canvas.read_only
        self.zone_job_choice.popup.setEnabled_(can_edit)
        self.zone_notch_choice.popup.setEnabled_(can_edit)
        tool = getattr(self, "crossing_tool", None)
        tool = tool.value if tool is not None else "select"
        tool = "select" if tool == "edit" else tool
        easy = bool(getattr(self.atlas_canvas, "easy_mode", False))
        arranging = getattr(getattr(self, "crossing_page", None), "arranging", False) and not easy
        self.atlas_canvas.set_desk_zones(profiles.effective_zone_document(settings))
        if hasattr(self, "edge_canvas"):
            held = self._selected_ways()
            from core import drawn
            paths = []
            routes = []
            for zone in self._view_settings().get("zones", []):
                side = zone.get("side") or next((peer.get("side") for peer in
                    self._view_settings().get("peers", []) if peer.get("id") == zone.get("peer")), "")
                if (zone.get("off") or return_edge.is_hold_zone(zone) or side not in core_ways.EDGES
                        or zone.get("display") not in (None, selected)
                        or zone.get("kind") not in ("edge", "part")):
                    continue
                if "contact_span" in zone and return_edge.normalise_contact_span(zone.get("contact_span")) is None:
                    continue
                spans = ([drawn.third_span(part) for part in zone.get("parts", [])]
                         if zone.get("kind") == "part" and not zone.get("contact_span")
                         else [zone.get("contact_span", [0, 1])])
                spans = [list(checked) for span in spans
                         if (checked := return_edge.normalise_contact_span(span)) is not None]
                if not spans:
                    continue
                paths.extend({"side": side, "span": span} for span in spans)
                if zone.get("peer"):
                    routes.append(dict(job={"kind": "cross", "target": zone["peer"]},
                                       path=[{"side": side, "span": span} for span in spans]))
            self.edge_canvas.runtime_routes = routes
            self.edge_canvas.refresh(document, machine, selected, read_only=not can_edit,
                corners=held.get("corners", []), has_notch=has_notch,
                notch_on="notch" in held.get("methods", []), runtime_paths=paths,
                display_label=next((label for key, label in displays if key == selected), selected))
            self.edge_canvas.set_tool(tool)
            self.crossing_tool.set_enabled(can_edit and not shortcut_only)
            # Each screen has its own padlock: choosing another screen re-reads which tools it allows.
            if self.edge_canvas.locked and tool != "select":
                self._reset_crossing_tool()
                tool = "select"
            self._refresh_crossing_tool_visibility()
            self._show_edge_tool_note(tool)
            self._refresh_edge_selection(settings)
            self._refresh_edge_key(settings)

    @objc.python_method
    def _show_edge_tool_note(self, tool):
        empty_hint = self._empty_clear_hint() if tool == "clear" else None
        self.edge_tool_note.set({
            "select": tr("Choose an action, then drag along an edge."),
            "clear": empty_hint or tr("Clear: click a computer to remove its drawn crossing path."),
            "reset": tr("Reset: click a screen to return its saved zones to the default automatic crossings."),
            "draw": tr("Draw it: drag round the screen edge, including corners, to draw a zone."),
            "redraw": tr("Redraw: drag from a zone to draw its new shape; it keeps its job."),
        }[tool])

    @objc.python_method
    def _arrangement_tool_hint(self, tool):
        if getattr(self.atlas_canvas, "easy_mode", False):
            return tr(core_ways.MAP_HELP)
        if tool == "clear":
            return (self._empty_clear_hint()
                    or tr("Clear: click a computer to remove its drawn crossing path."))
        if tool == "reset":
            return tr("Reset: click a screen to return its saved zones to the default automatic crossings.")
        settings = self.settings_store.current()
        return (tr("Click a computer to set its ways · Tab and Return pick one from the keyboard")
                if profiles.same_ways_on(settings) else
                tr("Option-click a screen to split or group · drag to move · click a third of a lit edge to leave it out"))

    @objc.python_method
    def _empty_clear_hint(self):
        peer = getattr(self, "_clear_hint_peer", None)
        if not peer:
            return None
        entry = next((item for item in self.settings_store.current().get("peers", [])
                      if item.get("id") == peer), None)
        from core import drawn
        if entry and drawn.read(entry.get("drawn")):
            self._clear_hint_peer = None
            return None
        return tr("This computer has no drawn crossing path.")

    @objc.python_method
    def _edge_part_selected(self, zone, side, fraction):
        self._edge_selected_feature = None
        self.zone_job_choice.set_choices(self._zone_job_choices(self.settings_store.current(), self.edge_canvas.computer))
        if zone:
            job = pages.visible_job(zone.get("job"))
            value = ("hold" if job is None else f"cross:{job['target']}" if job["kind"] == "cross"
                     else f"desktop:{job['number']}" if job["kind"] == "desktop"
                     else shell_targets.option(job["shell"]) if job["kind"] == "shell" else job["kind"])
            if job and job["kind"] == "desktop":
                self.zone_desktop_choice.value = str(job["number"])
                value = "desktop:1"
            self.zone_job_choice.value = value
        else:
            route = next((route for route in self.edge_canvas.runtime_routes
                          if any(piece["side"] == side and piece["span"][0] <= fraction <= piece["span"][1]
                                 for piece in route["path"])), None)
            self.zone_job_choice.value = f"cross:{route['job']['target']}" if route else "hold"
        self._refresh_edge_selection(self.settings_store.current())

    @objc.python_method
    def _zone_action_label(self, job, settings):
        job = pages.visible_job(job)
        if job is None or job.get("kind") == "blocked":
            return tr("Keep pointer here")
        if job["kind"] == "cross":
            name = (tr("This Mac") if job["target"] == self.own_id() else
                    self._peer_label(settings.get("peers", []), job["target"]))
            return tr("Cross to {name}").format(name=name or tr("Unpaired computer"))
        if job["kind"] == "desktop":
            return tr("Switch to desktop {number}").format(number=job["number"])
        if job["kind"] == "shell":
            return tr("Existing terminal window")
        return {"wrap": tr("Wrap round"), "next": tr("Next desktop"),
                "previous": tr("Previous desktop")}.get(job["kind"], tr("Action"))

    @objc.python_method
    def _refresh_edge_key(self, settings):
        if not hasattr(self, "edge_key"):
            return
        groups = self.edge_canvas.visual_groups()
        self.edge_key.setHidden_(not bool(groups))
        stamp = repr(groups) + repr(settings.get("name"))
        stamp += repr([(entry.get("id"), entry.get("name")) for entry in settings.get("peers", [])])
        if getattr(self, "_edge_key_stamp", None) == stamp:
            return
        self._edge_key_stamp = stamp
        for view in list(self.edge_key.arrangedSubviews()):
            self.edge_key.removeArrangedSubview_(view)
            view.removeFromSuperview()
        self._edge_table_rows = []
        entries = [(tr("Area"), tr("Action"), tr("State"), True)]
        for group in groups:
            pieces = [tr("{edge} {start}–{end}%").format(
                edge=tr({"left": "Left", "right": "Right", "top": "Top", "bottom": "Bottom"}[part["side"]]),
                start=round(part["span"][0] * 100), end=round(part["span"][1] * 100))
                for part in group["path"]]
            pieces.extend(tr({"top_left": "Top-left corner", "top_right": "Top-right corner",
                              "bottom_left": "Bottom-left corner", "bottom_right": "Bottom-right corner"}[corner])
                          for corner in group["corners"])
            if group["notch"]:
                pieces.append(tr("Notch"))
            entries.append((", ".join(pieces), self._zone_action_label(group["job"], settings),
                            tr("Held") if pages.visible_job(group["job"]) is None or group["job"].get("kind") == "blocked"
                            else tr("On"), False))
        # The State column fits its widest word: "Состояние" and "Activado" overflowed a fixed 56.
        pill_width = max(56, max(math.ceil(widgets.attributed(state, theme.TYPE["note"], 600).size().width) + 10
                                 for _, _, state, _ in entries))
        for area, action, state, header in entries:
            row = widgets.stack(vertical=False, spacing=12)
            row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
            area_label = widgets.Label(area, theme.TYPE["note"], 600 if header else 400,
                                       ink="ink_2", wrap=True).view
            action_label = widgets.Label(action, theme.TYPE["note"], 600 if header else 400,
                                         ink="ink_2", wrap=True).view
            pill = widgets.box("well", radius=4)
            state_label = widgets.Label(state, theme.TYPE["note"], 600,
                                        ink="ink_2", align=AppKit.NSTextAlignmentCenter).view
            pill.addSubview_(state_label)
            widgets.pin(state_label, pill, (4, 4, 4, 4))
            pill.widthAnchor().constraintEqualToConstant_(pill_width).setActive_(True)
            pill.heightAnchor().constraintEqualToConstant_(28).setActive_(True)
            for view in (area_label, action_label, pill):
                row.addArrangedSubview_(view)
            widgets.add(self.edge_key, row)
            area_label.widthAnchor().constraintEqualToAnchor_multiplier_(
                self.edge_key.widthAnchor(), .32).setActive_(True)
            objc.getAssociatedObject(row, motion.STACK_FILL).setPriority_(settings_ledger.HOLD)
            action_label.widthAnchor().constraintEqualToAnchor_multiplier_constant_(
                self.edge_key.widthAnchor(), .68, -(pill_width + 24)).setActive_(True)
            self._edge_table_rows.append((area_label, action_label, pill))

    @objc.python_method
    def _refresh_edge_selection(self, settings):
        if not hasattr(self, "edge_selection_label"):
            return
        canvas = self.edge_canvas
        self.zone_job_choice.set_choices(self._zone_job_choices(settings, canvas.computer))
        context = (canvas.computer, canvas.display)
        if getattr(self, "_edge_selection_context", context) != context:
            self._edge_selected_feature = None
        self._edge_selection_context = context
        zone = next((zone for zone in canvas.document["zones"] if zone["id"] == canvas.selected_zone), None)
        feature = getattr(self, "_edge_selected_feature", None)
        label = tr("Action for new zones")
        removable = bool(zone or canvas.selected_part or feature)
        if feature:
            kind, value = feature
            label = tr("Notch") if kind == "notch" else tr(core_ways.CORNER_NAMES[value])
            automatic = next((row for row in self._view_settings().get("zones", [])
                if row.get("kind") == kind and not row.get("off")
                and (kind == "notch" or row.get("corner") == value)
                and row.get("display") in (None, canvas.display)), None)
            self.zone_job_choice.value = f"cross:{automatic['peer']}" if automatic else "hold"
            if kind == "notch":
                choices = [(key, text) for key, text in self._zone_job_choices(settings, canvas.computer)
                           if key == "hold" or key.startswith("cross:")]
                self.zone_job_choice.set_choices(choices)
                notch = next((row for row in canvas.document["notches"]
                              if row["computer"] == canvas.computer and row["display"] in (None, canvas.display)), None)
                if notch:
                    job = notch.get("job")
                    self.zone_job_choice.value = f"cross:{job['target']}" if job and job.get("kind") == "cross" else "hold"
        elif zone:
            sides = list(dict.fromkeys(tr(core_ways.EDGE_NAMES[piece["side"]]) for piece in zone["path"]))
            label = tr("{sides} edge").format(sides=", ".join(sides))
            label = label[:1].upper() + label[1:]
        if zone:
            job = pages.visible_job(zone.get("job"))
            value = ("hold" if job is None else f"cross:{job['target']}" if job["kind"] == "cross"
                     else f"desktop:{job['number']}" if job["kind"] == "desktop"
                     else shell_targets.option(job["shell"]) if job["kind"] == "shell" else job["kind"])
            if job and job["kind"] == "desktop":
                self.zone_desktop_choice.value = str(job["number"])
                value = "desktop:1"
            if value not in {key for key, _text in self.zone_job_choice.choices}:
                self.zone_job_choice.set_choices([*self.zone_job_choice.choices,
                    (value, self._zone_action_label(job, settings))])
            self.zone_job_choice.value = value
        elif canvas.selected_part and not feature:
            label = tr("{sides} edge").format(sides=tr(core_ways.EDGE_NAMES[canvas.selected_part["side"]]))
            label = label[:1].upper() + label[1:]
        self.edge_selection_label.set(label)
        if hasattr(getattr(self, "crossing_page", None), "zone_action_row"):
            self.crossing_page.zone_action_row.title.set(
                tr("Action for selected zone") if zone else tr("Action for new zones"))
        self.zone_desktop_choice.view.setHidden_(self.zone_job_choice.value != "desktop:1")
        self.zone_desktop_choice.popup.setEnabled_(not canvas.read_only)
        self.edge_remove_button.set_style("destructive" if zone or feature else "plain")
        self.edge_remove_button.set_title(tr("Remove zone") if zone or feature else tr("Block here"))
        self.edge_remove_button.view.setHidden_(not removable)
        self.edge_remove_button.view.setEnabled_(not canvas.read_only)
        self.edge_new_button.view.setHidden_(not removable)
        self.edge_tool_note.set(tr("Connect this computer to edit its edges.") if canvas.read_only else
                               tr("Choose an action for this part, or drag to add another zone.")
                               if removable else tr("Choose an action, then drag along an edge."))
        if not canvas.read_only and canvas.tool != "select":
            self._show_edge_tool_note(canvas.tool)

    @objc.python_method
    def _edge_action_changed(self, _value):
        canvas = self.edge_canvas
        self.zone_desktop_choice.view.setHidden_(self.zone_job_choice.value != "desktop:1")
        if canvas.read_only:
            return
        document = self._local_zone_document()
        selected = next((zone for zone in document["zones"] if zone["id"] == canvas.selected_zone), None)
        feature = getattr(self, "_edge_selected_feature", None)
        if feature and feature[0] == "notch":
            value = self.zone_job_choice.value
            self._notch_job_changed("blocked" if value == "hold" else value)
        elif selected:
            ids = canvas.selected_ids()
            for zone in document["zones"]:
                if zone["id"] in ids:
                    zone["job"] = self._selected_zone_job()
            self._profile_event(crossing_state.set_zone_document, document)
        elif feature and feature[0] == "corner":
            self._edge_feature_edited(feature[1], False)
        elif canvas.selected_part:
            self._edge_path_edited(canvas.computer, canvas.display, [canvas.selected_part], False)

    @objc.python_method
    def _edge_clear_selection(self):
        self.edge_canvas.reset_keyboard_draft()
        self.edge_canvas.selected_zone, self.edge_canvas.selected_part = None, None
        self._edge_selected_feature = None
        self._refresh_zone_editor()
        self.edge_canvas.setNeedsDisplay_(True)

    @objc.python_method
    def _remove_edge_selection(self):
        canvas = self.edge_canvas
        if canvas.read_only:
            return
        feature = getattr(self, "_edge_selected_feature", None)
        if feature and feature[0] == "notch":
            self._remove_notch_marker()
            if "notch" in self._selected_ways()["methods"]:
                self._ledger_notch(self.chosen_peer, False)
        elif canvas.selected_zone:
            ids = canvas.selected_ids()
            document = self._local_zone_document()
            document["zones"] = [zone for zone in document["zones"] if zone["id"] not in ids]
            self._profile_event(crossing_state.set_zone_document, document)
        elif feature and feature[0] == "corner":
            corner = feature[1]
            if corner in self._selected_ways()["corners"]:
                self._ledger_corner(self.chosen_peer, corner)
        elif canvas.selected_part:
            self._edge_path_edited(canvas.computer, canvas.display, [canvas.selected_part], True)
        canvas.selected_zone, canvas.selected_part = None, None
        self._edge_selected_feature = None
        self._refresh_zone_editor()

    @objc.python_method
    def _edge_corner_clicked(self, corner):
        self._edge_selected_feature = ("corner", corner)
        self.edge_canvas.selected_zone = next((zone["id"] for zone in self.edge_canvas.document["zones"]
            if zone["computer"] == self.edge_canvas.computer
            and zone["display"] in (None, self.edge_canvas.display) and zone.get("corner") == corner), None)
        self.edge_canvas.selected_part = None
        if not self.edge_canvas.selected_zone:
            horizontal, vertical = corner.split("_")
            touching = self.edge_canvas._zone_at(horizontal, 0 if vertical == "left" else 1)
            touching = touching or self.edge_canvas._zone_at(vertical, 0 if horizontal == "top" else 1)
            if touching:
                self.edge_canvas.selected_zone = touching["id"]
                self._edge_part_selected(touching, horizontal, 0 if vertical == "left" else 1)
                return
        self._refresh_edge_selection(self.settings_store.current())

    @objc.python_method
    def _edge_notch_clicked(self):
        self._edge_selected_feature = ("notch", "notch")
        self.edge_canvas.selected_zone, self.edge_canvas.selected_part = None, None
        self._refresh_edge_selection(self.settings_store.current())

    @objc.python_method
    def _edge_feature_edited(self, feature, erase):
        from core import desk_zones
        canvas = self.edge_canvas
        if canvas.read_only:
            return
        job = None if erase else self._selected_zone_job()
        document = self._local_zone_document()
        if feature == "notch":
            if job is not None and job.get("kind") != "cross":
                self._edge_notch_clicked()
                return
            document = desk_zones.set_notch(document, canvas.computer, canvas.display,
                                            job or {"kind": "blocked"})
        else:
            document = desk_zones.paint_corner(document, canvas.computer, canvas.display,
                                               feature, job, zone_id="paint-" + uuid.uuid4().hex)
        self._profile_event(crossing_state.set_zone_document, document)
        self._refresh_zone_editor()

    @objc.python_method
    def _edge_path_edited(self, computer, display, path, erase, replace_id=None, keep_replaced_job=False):
        try:
            original = self._local_zone_document()
            if replace_id is not None:
                replaced = next((zone for zone in original["zones"] if zone["id"] == replace_id), None)
                if replaced is None:
                    raise ValueError(tr("The selected zone changed. Select it again before saving."))
                computer, display = replaced["computer"], replaced["display"]
                job = replaced.get("job") if keep_replaced_job else self._selected_zone_job()
                original = {**original, "zones": [zone for zone in original["zones"] if zone["id"] != replace_id]}
            else:
                job = self._selected_zone_job()
            notch_span, width = self._zone_notch_exclusion(computer, display)
            # Hold geometry masks the automatic route too; deleting paint would revive that route.
            document = pages.paint_zone_document(original, computer, display,
                path, None if erase else job, zone_id=replace_id or "paint-" + uuid.uuid4().hex,
                notch_span=notch_span, display_width_px=width)
        except (TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "amber")
            return
        self._profile_event(crossing_state.set_zone_document, document)

    @objc.python_method
    def _selected_zone_job(self):
        value = self.zone_job_choice.value
        if value == "hold":
            return None
        if value.startswith("cross:"):
            return {"kind": "cross", "target": value.split(":", 1)[1]}
        if value.startswith("desktop:"):
            return {"kind": "desktop", "number": int(self.zone_desktop_choice.value)}
        if value.startswith("shell:"):
            from core import shell_targets
            target = self.local_actions_editor.shell_targets.get(value)
            if target is None:
                target = next((zone["job"]["shell"] for zone in self._local_zone_document()["zones"]
                    if zone.get("job", {}) and zone["job"].get("kind") == "shell"
                    and shell_targets.option(zone["job"]["shell"]) == value), None)
            return {"kind": "shell", "shell": target}
        return {"kind": value}

    @objc.python_method
    def _zone_notch_exclusion(self, computer, display):
        if computer != self.own_id():
            return None, None
        displays = self.controller.crossing_display_map()
        notch = diagram.notch_span(self.controller.notch_range, displays)
        span = (notch[1], notch[2]) if notch and notch[0] == display else None
        geometry = displays.get(display)
        return span, geometry.width if geometry is not None else None

    @objc.python_method
    def _notch_job_changed(self, value):
        machine = self.viewed_machine if profiles.same_ways_on(self.settings_store.current()) else \
            self.own_id()
        if value == "off":
            job = None
        elif value == "blocked":
            job = {"kind": "blocked"}
        else:
            job = {"kind": "cross", "target": value.split(":", 1)[1]}
        settings = self.settings_store.current()
        document = pages.notch_zone_document(self._local_zone_document(settings), machine,
                                             self._zone_display_id, job)
        self._profile_event(crossing_state.set_zone_document, document)
        self._refresh_zone_editor()

    @objc.python_method
    def _remove_notch_marker(self):
        settings = self.settings_store.current()
        document = self._local_zone_document(settings)
        computer = self.viewed_machine if profiles.same_ways_on(settings) else self.own_id()
        document["notches"] = [row for row in document["notches"]
                               if (row["computer"], row["display"]) != (computer, self._zone_display_id)]
        self._profile_event(crossing_state.set_zone_document, document)
        self._refresh_zone_editor()

    @objc.python_method
    def _atlas_selected(self, peer):
        if profiles.same_ways_on(self.settings_store.current()):
            self._flush()
            self.viewed_machine = peer
            self.chosen_peer = None
            self._load_ways()
            self._show_arrangement()
            return
        if peer == self.own_id():
            self.atlas_canvas.selected = self.chosen_peer or self.own_id()
            self.atlas_canvas._draw(False)
            return
        self._machine_picked(peer)

    @objc.python_method
    def _open_pairing(self):
        self.settings_filter.open_destination('computers', 'pairing', focus_pairing=True)

    @objc.python_method
    def _focus_pairing(self):
        target = (self.panel.nearby_method_button.view
                  if getattr(self.panel, "step", "choose") == "choose" and hasattr(self.panel, "nearby_method_button")
                  else self.panel.show_button.view)
        self.window.makeFirstResponder_(target)

    @objc.python_method
    def _open_computer_pairing(self):
        self._select_page("computers")
        self.window.contentView().layoutSubtreeIfNeeded()
        if self.panel.open:
            self._mount_pairing_sheet("computers")
            self._reveal_pairing_sheet()
        else:
            self.panel._toggle_sheet()

    @objc.python_method
    def _re_pair_peer(self, peer):
        entry = next((item for item in self.settings_store.current()["peers"] if item.get("id") == peer), None)
        if entry is not None:
            self._open_computer_pairing()
            self.panel.re_pair(entry["token"])


    @objc.python_method
    def _atlas_layout_changed(self, tiles, moved, snap=True):
        self._flush()
        held = self.settings_store.current()
        previous = self._atlas_layout_for(held)
        own = held.get("machine_id", "")
        local_state = {own: {"machine_name": ""}} if self.controller.cfg.hide_addresses else {}
        radius = 0
        if snap:
            _frames, scale = self.atlas_canvas._map()
            radius = self.atlas_canvas.snap_radius_for_scale(scale)
        try:
            outcome = self.controller.crossing_event(crossing_state.drop, tiles, moved,
                                                    snap_radius=radius, **self._crossing_args())
        except (SettingsError, OSError, TypeError, ValueError):
            self.logger.exception("could not save the desk layout")
            self._show_machines()
            return
        if not outcome["accepted"]:
            # The full refresh, not a bare layout: a bare one dropped the machine names and link states.
            self._show_machines()
            self._say(tr("Refused: that position is already occupied."), "fault")
            return
        self.crossing_page.show_match_note("")
        self._load_ways()
        self._reflect()
        if moved in outcome["settings"]["layout"]:
            tile_state = dict(outcome["tiles"].get(moved, {}))
            tile_state["crosses"] = core_ways.crosses_on_map(self.settings_store.current(), moved)
            before = previous.get(moved, {})
            after = outcome["settings"]["layout"][moved]
            if (before.get("w"), before.get("h")) != (after["w"], after["h"]):
                self.atlas_canvas.announce_resize(moved)
            else:
                self.atlas_canvas.announce_move(moved, after, tile_state)

    @objc.python_method
    def _match_real_sizes(self):
        self._flush()
        try:
            out = self.controller.crossing_event(crossing_state.match_real_sizes, **self._crossing_args())
        except (SettingsError, OSError, TypeError, ValueError):
            self.logger.exception("could not match physical screen sizes")
            self._say(tr("Screen sizes could not be saved. Try again."), "fault")
            return
        from core.physical_displays import match_message
        message = match_message(out, self.atlas_canvas.screen_caption)
        if out["accepted"]:
            self._load_ways()
            self._show_arrangement()
        self.crossing_page.show_match_note(message)
        self._say(message, "ink_2" if out["accepted"] else "fault")

    @objc.python_method
    def _begin_atlas_rename(self, peer):
        if self._editing_other():
            return
        if peer in self.crossing_ledger.rows:
            self.crossing_ledger.rows[peer].begin_rename()
    def control_textView_doCommandBySelector_(self, control, _text_view, selector):
        for row in self.crossing_ledger.rows.values():
            if control is row.name_field:
                if selector == "insertNewline:":
                    row.finish_rename(True)
                    return True
                if selector == "cancelOperation:":
                    row.finish_rename(False)
                    return True
        return False
    @objc.python_method
    def _set_atlas_left_out(self, peer, enabled):
        if self._editing_other():
            return
        self._flush()
        settings = self.settings_store.current()
        entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
        if entry is None:
            return
        if not enabled and entry.get("in_use", True) is False:
            self.direction_handler(entry.get("token"), in_use=True)
            settings = self.settings_store.current()
        try:
            self.controller.crossing_event(
                crossing_state.leave_out if enabled else crossing_state.put_back, peer, **self._crossing_args())
        except (SettingsError, OSError, TypeError, ValueError):
            self.logger.exception("could not save whether the machine is left out")
            return
        if enabled and self.chosen_peer == peer:
            self.chosen_peer = None
        self._load_ways()
        self._reflect()

    @objc.python_method
    def _set_shortcut_cycle(self, peer, enabled):
        if hasattr(self, "viewed_machine") and self._editing_other():
            return
        self._flush()
        try:
            with self.settings_store.lock:
                settings = copy.deepcopy(self.settings_store.current())
                entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
                if entry is None:
                    return
                entry["shortcut_cycle"] = bool(enabled)
                self.settings_store.save_settings(settings)
                self.controller.cfg = self.settings_store.load()
        except (SettingsError, OSError, TypeError, ValueError):
            self.logger.exception("could not save a shortcut cycle choice")
            return
        self._show_arrangement()

    @objc.python_method
    def _preview_resistance(self, value):
        # Applied to the live engine at once, so the edge can be felt mid-drag; the saved setting
        # follows a moment later, once the ruler stops moving.
        self.controller.crossing.resistance_px = float(value)
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["own_screens_resistance_px"] = int(value)
        self._changed()
        # A machine not placed yet has no edge to light, and the glow turns itself off for the run
        # on one it cannot draw.
        glow = self.glow_box.value if "design" in self.pages else self.controller.cfg.crossing["glow"]
        if self.preview is not None and glow and self._selected_ways()["side"]:
            self.preview(self._selected_ways()["side"], min(1.0, value / 500.0))

    @objc.python_method
    def _show_peer(self):
        """The machine the status speaks of (where input is, else where the shortcut would send it), else
        the first one paired: its name and address."""
        entry = self._focus_entry()
        if entry is None:
            self.peer.value.set("—")
            self.peer_footer.set(tr("Not paired"))
            return
        self.peer.value.set(self._machine_label())
        host, port = entry.get("host"), entry.get("port")
        if self.controller.cfg.hide_addresses:
            self.peer_footer.set("")
        elif not host:
            self.peer_footer.set(tr("No address"))
        else:
            # The port does not fit a third of the status module at the narrow grid.
            self.peer_footer.set(f"{host}:{port}" if self.wide else host)

    @objc.python_method
    def _first_label(self):
        if self.controller.cfg.hide_addresses:
            controller = self.controller
            return peerlist.label_for(controller.book.peers(), token=controller._primary_token, hide=True) or tr("the other computer")
        return self.controller.peer_label or tr("the other computer")

    @objc.python_method
    def _focus_entry(self):
        peers = self.controller.book.peers()
        wanted = self.controller._in_question()
        return next((peer for peer in peers if wanted is not None and peer.get("id") == wanted), peers[0] if peers else None)

    @objc.python_method
    def _machine_label(self):
        """What the window calls the machine its status is about: where input is, else the first."""
        controller = self.controller
        if controller.cfg.hide_addresses:
            entry = self._focus_entry()
            return (peerlist.label_for(controller.book.peers(), token=entry.get("token"), hide=True)
                    if entry else "") or tr("the other computer")
        return controller.on_label or controller.peer_label or link_state.peer_name(controller.cfg)

    @objc.python_method
    def _header_response_time(self):
        controller = self.controller
        server = self.windows_input.server if self.windows_input is not None else None
        incoming_by_text = {}
        if server is not None:
            for remote_id in server.links():
                text_id = remote_id if isinstance(remote_id, str) else protocol.id_text(remote_id)
                incoming_by_text[text_id] = remote_id
        incoming = set(incoming_by_text)
        with controller._owner_lock:
            outgoing_links = list(controller._peers_up.items())
        outgoing = {peer for peer, link in outgoing_links if link.live()}
        driver = server.owner if server is not None else None
        if driver is not None and not isinstance(driver, str):
            driver = protocol.id_text(driver)
        active = (controller.owner.on, driver)
        peer = next((candidate for candidate in active if candidate in outgoing or candidate in incoming), None)
        if peer is None:
            current = controller._status_link()
            if current is not None and current.live():
                peer = current.peer_id
        if peer is None:
            candidates = outgoing | incoming
            peer = min(candidates) if candidates else None
        if peer is None:
            self._response_peer_id = None
            return "—", None, False
        self._response_peer_id = peer
        link = controller._link_of(peer)
        response = getattr(link, "response_time_ms", None) if link is not None and link.live() else None
        if response is None and server is not None and peer in incoming:
            lookup = getattr(server, "response_time_ms", None)
            response = lookup(incoming_by_text[peer]) if lookup is not None else None
        if controller.cfg.hide_addresses:
            label = self._peer_label(controller.book.peers(), peer)
        else:
            label = controller._label(lambda entry: entry.get("id") == peer)
        label = label or tr("another computer")
        return label, response, True

    @objc.python_method
    def _refresh_response_time(self, state, *, measurement=True):
        response = self._header_response_time()
        peer, milliseconds, connected = response
        identity = getattr(self, '_response_peer_id', None)
        if connected and identity is not None and not getattr(self.controller, "connected", connected):
            state = link_state.describe(self.controller, peer=identity)
        # Unpaired there is no computer to name: the status word stands alone, as on Qt, rather
        # than over a lone dash.
        label = peer if connected else self._machine_label() if self._paired() else ""
        self.sidebar.set_link(replace(state, word=self._shown(state.word)),
                              label,
                              response_time_ms=None, connected=False)
        live = connected and milliseconds is not None
        if not live or (identity, peer) != getattr(self, "_response_peer", None):
            self.latency.clear()
        self._response_peer = (identity, peer)
        if measurement:
            server = self.windows_input.server if self.windows_input is not None else None
            self.overview_latency.observe(identity, connected, (self.controller.owner.on, getattr(server, 'owner', None)))
        if live:
            self.latency.append(milliseconds)
            if measurement:
                self.overview_latency.append(milliseconds)
        if "computers" in self.pages:
            self.round_trip.value.set(str(milliseconds) if live else "—", ink="signal" if live else "ink")
            self.spark.samples = list(self.latency)
            self.spark.live = live
            self.spark.setNeedsDisplay_(True)
        self._response_written_at = time.monotonic()
        self._response_write_count = getattr(self, "_response_write_count", 0) + 1
        return response

    @objc.python_method
    def _refresh_wifi_hint(self):
        """Wi-Fi pauses (AWDL) seen on a link's input (core/wifi_pauses.py), under the link state
        they explain. Above refresh's unchanged gate, so the hint goes as soon as the link clears it."""
        if "readiness" not in self.pages:
            return
        name = getattr(self.controller, "wifi_pause_peer", None)
        text = self._shown(tr(
            "Wi-Fi pauses are delaying input to {name}. AirDrop and AirPlay Receiver can share this Mac's Wi-Fi radio. "
            "Set AirDrop to Contacts Only or No One and turn off AirPlay Receiver in System Settings > General > "
            "AirDrop & Continuity, or use Ethernet. "
            # Across 600 pings per case, >50 ms replies were 4.33% with AirDrop Everyone,
            # 0.00% and 2.83% with AirDrop off, and 0.17% and 0.00% with AirDrop and AirPlay Receiver off.
            # Handoff stayed on and was not tested.
            "A router on 5 GHz channel 44 or 149 can reduce them.").format(name=name)) if name else ""
        if text != self.wifi_hint.text:
            self.wifi_hint.set(text)
        self.wifi_hint.view.setHidden_(not text)

    @objc.python_method
    def _live(self, peer):
        """Whether `peer` has a link up now, either way. One that has none gives way on the Crossing
        page and to an arrangement (core/ways.py give_way)."""
        if peer == self.own_id():
            return True
        link = self.controller._peers_up.get(peer)
        return (link is not None and link.live()) or peer in self.inbound_ids()

    @objc.python_method
    def _gone(self, peer):
        """Whether `peer` has removed this pairing: the link this Mac dials to it was closed unanswered
        for a minute (core/link.py). Its zones set aside by `give_way` then stay off for good."""
        entry = next((item for item in self.settings_store.current()["peers"] if item.get("id") == peer), None)
        link = self.controller.links.get(entry.get("token")) if entry else None
        return link is not None and link.kind == "forgotten"

    @objc.python_method
    def settle_presence(self):
        """Picture peers retain intent independently of presence."""
        return

    @objc.python_method
    def inbound_ids(self):
        """The ids of the machines that have a link up to this Mac."""
        windows_input = self.windows_input
        if windows_input is None:
            return set()
        return {protocol.id_text(peer) for peer in windows_input.server.links()}

    @objc.python_method
    def _follow_first_peer(self):
        """A pairing stored from the pairing service's thread can change which machine the flat
        settings read; until the controller has them, a save from this window would write the old
        first machine back over it."""
        peers = self.controller.book.read()
        desktop = peerlist.first_desktop(peers)
        first = desktop["token"] if desktop is not None else ""
        if first != (self.controller.cfg.auth_token or ""):
            self.peers_changed()

    @objc.python_method
    def peers_changed(self):
        """A machine was paired or removed: the controller reads the settings again (without
        `update_config`, which would bring input home), the links follow the peers, and the
        address fields show the first machine. A change still waiting out the pause is written
        first: the page reloads from the settings below, which would otherwise drop it."""
        self._flush()
        try:
            cfg = self.settings_store.load()
        except SettingsError as exc:
            self.logger.warning("settings not read after the peers changed: %s", exc)
            return
        peer_ids = {entry.get("id") for entry in self.settings_store.current()["peers"]}
        if cfg.design_follow_peer and cfg.design_follow_peer not in peer_ids:
            raw = config_to_raw(cfg)
            raw["design_follow_peer"] = ""
            cfg = self.settings_store.save(raw)
        self.controller.peers_changed()
        self.controller.apply_settings(cfg)
        setup = getattr(self.controller, "paired_setup", None)
        if setup:
            setup.migrate(self.settings_store.current().get("audio_follow"),
                          cfg.crossing["media_policy"], cfg.media_route_mode, cfg.key_routes)
            setup.poll()
        if self.windows_input is not None:
            self.windows_input.sync(cfg)
        self._load(config_to_raw(cfg))
        self.refresh()

    @objc.python_method
    def _shown(self, text):
        return link_state.shown(self.controller, text)

    @objc.python_method
    def _peer_label(self, peers, peer):
        if isinstance(peer, bytes):
            peer = protocol.id_text(peer)
        return peerlist.label_for(peers, peer_id=peer, hide=self.controller.cfg.hide_addresses)



    @objc.python_method
    def _double_tap_moved(self, value):
        self.double_tap_numeral.set(str(value))
        self._changed()

    @objc.python_method
    def _hold_changed(self, value):
        # The controller reads this at every crossing, so it must not wait out the debounce; the
        # controller's config is the one the pending save builds on.
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["hold_full_screen"] = value
            self.controller.cfg.crossing["own_screens_hold_full_screen"] = value
        self._changed()

    @objc.python_method
    def _set_crossing_modifier(self, value):
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, crossing_modifier=value)))
            self.controller.update_config(cfg)
        except (SettingsError, config_module.ConfigError, OSError) as exc:
            self.crossing_modifier_choice.value = self.controller.cfg.crossing_modifier
            self._say(tr(str(exc)), "fault")

    @objc.python_method
    def _save_crossing_exclusions(self, values):
        try:
            validated = crossing_gate.validate_exclusions(values)
            cfg = self.settings_store.save(
                config_to_raw(replace(self.controller.cfg, crossing_excluded_apps=validated))
            )
            self.controller.update_config(cfg)
            self._crossing_exclusions_saved = tuple(validated)
            self.crossing_exclusions.setStringValue_(", ".join(validated))
            self.crossing_exclusions.setToolTip_("\n".join(validated))
            self.crossing_exclusions_feedback.set("")
        except (SettingsError, config_module.ConfigError, OSError, ValueError) as exc:
            self.crossing_exclusions_feedback.set(tr(str(exc)), ink="fault")
            saved = tuple(self.controller.cfg.crossing_excluded_apps)
            self.crossing_exclusions.setStringValue_(", ".join(saved))

    def crossingExclusionsChanged_(self, _sender):
        values = [value.strip() for value in self.crossing_exclusions.stringValue().split(",") if value.strip()]
        self._save_crossing_exclusions(values)

    @objc.python_method
    def _own_screens_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Between this Mac’s screens"), theme.TYPE["body"], 600).view, "crossing-own-screens"))
        self.local_wrap_switch = widgets.Switch(tr("Wrap the pointer on this screen"), on_change=self._save_local_wrap_toggle)
        self.local_wrap_display = widgets.MenuChoice([], on_change=self._local_wrap_display_changed)
        self.local_wrap_display_row = widgets.field_row(tr("Screen"), self.local_wrap_display.view)[0]
        if feature_flags.BEAM_ENABLED:
            module.add(self.local_wrap_switch.view)
            module.add(self.local_wrap_display_row)
        self.local_wrap_sides = widgets.Segmented(
            [("horizontal", tr("Left and right")), ("vertical", tr("Top and bottom"))], columns=2,
            on_change=self._save_local_wrap_sides)
        self.local_wrap_sides.value = "horizontal"
        self.local_wrap_sides_row = widgets.field_row(tr("Which sides"), self.local_wrap_sides.view)[0]
        if feature_flags.BEAM_ENABLED:
            module.add(self.local_wrap_sides_row)
        self.own_screens_resistance_box = widgets.Switch(
            tr("Add resistance between this computer’s screens"), on_change=self._own_screens_resistance_changed)
        module.add(self.own_screens_resistance_box.view)
        self.own_screens_drag_bypass_box = widgets.Switch(
            tr("Skip local screen resistance while dragging"), on_change=self._own_screens_drag_bypass_changed)
        module.add(self.own_screens_drag_bypass_box.view)
        self.local_displays_box = widgets.Switch(
            tr("Animate crossings between this Mac’s screens"), on_change=self._local_displays_changed)
        module.add(self.local_displays_box.view)
        self.local_displays_note = widgets.note(tr(
            "Plays your chosen crossing style when the pointer slides between this Mac's displays, even with resistance off."
        ))
        module.add(self.local_displays_note.view)
        self.own_screens_note = widgets.note()
        module.add(self.own_screens_note.view)
        self._show_local_wrap()
        self._refresh_own_screens_note()
        return module

    @objc.python_method
    def _local_zone_document(self, settings=None):
        settings = settings or self.settings_store.current()
        desk = settings.get("crossing_desk", {})
        profile = desk.get("profiles", {}).get(desk.get("active", {}).get("value"), {})
        register = profile.get("zones", {}) if isinstance(profile, dict) else {}
        document = register.get("value") if isinstance(register, dict) else None
        return desk_zones.normalise(document)

    @objc.python_method
    def _local_wrap_displays(self):
        try:
            displays = desktop_mac.display_map()
        except Exception:
            displays = self.controller.crossing_display_map()
        screens = list(AppKit.NSScreen.screens() or ())
        choices = []
        for ident in sorted(displays, key=lambda value: int(value) if str(value).isdigit() else str(value)):
            index = int(ident) if str(ident).isdigit() else len(choices)
            name = screens[index].localizedName() if index < len(screens) else ""
            choices.append((str(ident), name or tr("Screen {number}").format(number=index + 1)))
        return choices

    @objc.python_method
    def _show_local_wrap(self):
        if not hasattr(self, "local_wrap_switch"):
            return
        choices = self._local_wrap_displays()
        multi = len(choices) >= 2
        self.own_screens_resistance_box.view.setHidden_(not multi)
        self.own_screens_drag_bypass_box.view.setHidden_(not multi)
        self.local_displays_box.view.setHidden_(not multi)
        self.local_displays_note.view.setHidden_(not multi)
        # Its grouped row hides with the switch only when the page refreshes.
        page = getattr(self, "crossing_page", None)
        if page is not None and hasattr(page, "grouped_panels"):
            page.refresh()
        prior = getattr(self, "_local_wrap_display_id", "")
        self.local_wrap_display.set_choices(choices)
        if not choices:
            self._local_wrap_display_id = ""
            self.local_wrap_switch.set_enabled(False)
            self.local_wrap_switch.value = False
            self.local_wrap_display_row.setHidden_(True)
            self.local_wrap_sides_row.setHidden_(True)
            self._local_wrap_reason = tr("Wrap round is unavailable because no screen was found.")
            self._refresh_own_screens_note()
            return
        selected = prior if prior in {key for key, _name in choices} else choices[0][0]
        self.local_wrap_display.value = selected
        self._local_wrap_display_id = selected
        self.local_wrap_display_row.setHidden_(len(choices) < 2)
        own = self.own_id()
        zones = [zone for zone in self._local_zone_document().get("zones", [])
                 if zone.get("computer") == own and zone.get("display") == selected]
        wrap_sides = {piece["side"] for zone in zones if zone.get("job") == {"kind": "wrap"}
                      for piece in zone.get("path", [])}
        self.local_wrap_switch.value = bool(wrap_sides)
        if wrap_sides:
            self.local_wrap_sides.value = ("horizontal" if wrap_sides.intersection(("left", "right"))
                                           else "vertical")
        notch_span, width = self._zone_notch_exclusion(own, selected)
        candidate = pages.local_wrap_document(self._local_zone_document(), own, selected,
            self.local_wrap_sides.value, True, zone_id="wrap-availability",
            notch_span=notch_span, display_width_px=width)
        available = bool(wrap_sides) or any(zone["computer"] == own and zone["display"] == selected
            and zone.get("job") == {"kind": "wrap"} for zone in candidate["zones"])
        self.local_wrap_switch.set_enabled(available)
        self._local_wrap_reason = ("" if available else tr(
            "Wrap round needs a free part of these sides. Remove a zone or choose different sides."))
        self.local_wrap_switch.view.setToolTip_(self._local_wrap_reason or None)
        self.local_wrap_sides_row.setHidden_(not bool(wrap_sides) and available)
        self._refresh_own_screens_note()

    @objc.python_method
    def _local_wrap_display_changed(self, display):
        self._local_wrap_display_id = display
        self._show_local_wrap()

    @objc.python_method
    def _save_local_wrap_toggle(self, enabled):
        self._save_local_wrap(enabled, self.local_wrap_sides.value)

    @objc.python_method
    def _save_local_wrap_sides(self, sides):
        if self.local_wrap_switch.value:
            self._save_local_wrap(True, sides)
        else:
            self._show_local_wrap()

    @objc.python_method
    def _save_local_wrap(self, enabled, sides):
        settings = self.settings_store.current()
        own, display = self.own_id(), self._local_wrap_display_id
        if not display:
            return
        document = self._local_zone_document(settings)
        displays = self.controller.crossing_display_map()
        notch = diagram.notch_span(self.controller.notch_range, displays)
        notch_span = ((notch[1], notch[2]) if notch and notch[0] == display else None)
        geometry = displays.get(display)
        document = pages.local_wrap_document(document, own, display, sides, enabled,
            zone_id="local-wrap-" + uuid.uuid4().hex,
            notch_span=notch_span, display_width_px=geometry.width if geometry is not None else None)
        if enabled and not any(zone["computer"] == own and zone["display"] == display
                and zone.get("job") == {"kind": "wrap"} for zone in document["zones"]):
            self._show_local_wrap()
            self._say(tr("Wrap round needs a free part of these sides. Remove a zone or choose different sides."), "amber")
            return
        event = getattr(crossing_state, "set_zone_document", None)
        if event is None:
            return
        self._profile_event(event, document)
        self._show_local_wrap()

    @objc.python_method
    def _refresh_own_screens_note(self):
        names = [screen.localizedName() for screen in (AppKit.NSScreen.screens() or ())
                 if screen.localizedName()]
        if names:
            self.own_screens_note.set(tr(
                "Screens: {names}. No pairing needed. Your full-screen settings apply even with resistance off."
            ).format(names=" · ".join(names)))
        else:
            self.own_screens_note.set(tr(
                "No pairing needed. Your full-screen settings apply even with resistance off."
            ))
        reason = getattr(self, "_local_wrap_reason", "") if feature_flags.BEAM_ENABLED else ""
        if reason:
            self.own_screens_note.set(reason + " " + self.own_screens_note.text)

    @objc.python_method
    def _own_screens_resistance_changed(self, value):
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["own_screens_resistance"] = bool(value)
        self._changed()

    @objc.python_method
    def _own_screens_drag_bypass_changed(self, value):
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["own_screens_drag_bypass"] = bool(value)
        self._changed()

    @objc.python_method
    def _local_displays_changed(self, value):
        # The passive display watcher reads this on movement, so like the hold it applies at once.
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["local_displays"] = bool(value)
        self._changed()

    @objc.python_method
    def _changed(self, *_ignored, reflect=True):
        """Every control outside the Connection page calls this. The settings are written and
        applied once the control has been still for a moment, so a ruler being dragged writes once
        at the end rather than on every step."""
        if reflect:
            self._reflect()
            if hasattr(self, "length_select"):
                self._refresh_design_readouts()
        self._save_pending = True
        self._apply_serial += 1
        serial = self._apply_serial
        AppHelper.callLater(0.3, lambda: serial == self._apply_serial and self._apply_settings())

    @objc.python_method
    def _design_slider_changed(self, control, sender):
        event = AppKit.NSApp.currentEvent()
        if event is not None and event.type() == AppKit.NSEventTypeLeftMouseDragged:
            stops = tuple(stop * control.scale for stop in control.stops)
            value = effects.snap_detent(sender.doubleValue(), sender.minValue(), sender.maxValue(), stops)
            sender.setDoubleValue_(value)
        self._refresh_design_readouts()
        # A still is the same frame of its effect at every Length, so only Size redraws the tiles.
        if control is not self.length_select:
            for preview in self.effect_stills:
                preview.setNeedsDisplay_(True)
        if control is self.size_select and hasattr(self, "depth_handle"):
            self.depth_handle.setDoubleValue_(sender.doubleValue())
            self.depth_handle.setAccessibilityValueDescription_(tr("{value}% depth").format(
                value=round(self.size_select.numeric_value() * 100, 1)))
        self._changed()


    @objc.python_method
    def _refresh_design_readouts(self):
        pace = self.length_select.numeric_value()
        fraction = self.size_select.numeric_value()
        style = self._displayed_effect().id
        main_screen = AppKit.NSScreen.mainScreen()
        screen = main_screen.frame().size if main_screen else AppKit.NSMakeSize(1728, 1084)
        length_text, size_text = effects.design_slider_readouts(style, pace, fraction, screen.width, screen.height)
        self.length_readout.set(length_text)
        self.size_readout.set(size_text)
        self.length_select.set_accessible_value(length_text)
        self.size_select.set_accessible_value(size_text)
        if hasattr(self, "depth_handle"):
            self.depth_handle.setDoubleValue_(self.size_select.slider.doubleValue())
            self.depth_handle.setAccessibilityValueDescription_(size_text)

    @objc.python_method
    def _invalidate_page_timers(self):
        timer = getattr(self, "_page_timer", None)
        if timer is not None:
            timer.invalidate()
            self._page_timer = None
        prewarm = getattr(self, "_prewarm_timer", None)
        if prewarm is not None:
            prewarm.invalidate()
            self._prewarm_timer = None
        self._prewarm_key = None

    @objc.python_method
    def dispose(self):
        """Release observers, timers, previews, views and native delegate references."""
        if not self.__dict__:
            return
        if getattr(self, "page_deck", None) is not None:
            self.page_deck.finish_entering()
        views, windows, menus, py_objc, py_wrappers = _collect_owned_objc(self)
        self._page_warming = False
        self._requested_page = None
        self._invalidate_page_timers()
        steps = getattr(self, "_page_steps", None)
        if steps is not None:
            steps.clear()
        paint_steps = getattr(self, "_page_paint_steps", None)
        if paint_steps is not None:
            paint_steps.clear()
        observer = getattr(self, "scroller_style_observer", None)
        if observer is not None:
            AppKit.NSNotificationCenter.defaultCenter().removeObserver_(observer)
            self.scroller_style_observer = None
        watch = getattr(self, "appearance_watch", None)
        if watch is not None:
            watch.stop()
            self.appearance_watch = None
        settings_filter = getattr(self, "settings_filter", None)
        if settings_filter is not None:
            settings_filter.cancel_pending_query()
            settings_filter.clear_highlight()
            for field in getattr(settings_filter, "fields", ()):
                field.setDelegate_(None)
            if getattr(settings_filter, "delegate", None) is not None:
                settings_filter.delegate.owner = None
        panel = getattr(self, "panel", None)
        if panel is not None:
            panel.stop_showing()
        for name in ("custom_colour_editor", "shortcut_custom_colour_editor"):
            editor = getattr(self, name, None)
            if editor is not None and hasattr(editor, "dispose"):
                editor.dispose()
        if getattr(self, "previews", None) is not None:
            tile_hover = getattr(self, "tile_hover", None)
            if tile_hover is not None:
                tile_hover.stop()
            self.previews.stop()
        window = getattr(self, "window", None)
        if window is not None:
            window.setDelegate_(None)
            window.close()
            window.setContentView_(None)
        _teardown_owned_objc(self, views, windows, menus, py_objc, py_wrappers)
        self.__dict__.clear()

    def windowWillClose_(self, _notification):
        self._page_warming = False
        self._requested_page = None
        self._invalidate_page_timers()
        self.settings_filter.cancel_pending_query()
        self.settings_filter.clear_highlight()
        self._same_undo.clear()
        self._flush()
        self.settings_filter.cancel_recorders()
        if "mobile" in self.pages and feature_flags.PHONE_FEATURES:
            self.mobile_workbench.deactivate()
        self._remember_normal_frame()
        if self.activation_policy_handler is not None:
            self.activation_policy_handler(window_open=False)
        try:
            with self.settings_store.lock:
                settings = dict(self.settings_store.current())
                settings["settings_window_frame"] = self._normal_frame
                self.settings_store.save_settings(settings)
        except SettingsError as exc:
            self.logger.warning("Could not save settings window frame: %s", exc)
        # A code that stays up with nobody watching would still accept a pairing.
        self.panel.stop_showing()
        if self.previews is not None:
            self.tile_hover.stop()
            self.previews.stop()
        if self.refresh_activity_handler is not None:
            self.refresh_activity_handler(visible=False)

    @objc.python_method
    def _head(self, title, figure, control=None):
        line = widgets.stack(vertical=control is None, spacing=12)
        widgets.add(line, widgets.eyebrow(title), full_width=control is None)
        if control is not None:
            widgets.add(line, control, full_width=False)
        widgets.add(line, figure, full_width=False)
        return line

    @objc.python_method
    def _numeral(self, unit, size="numeral"):
        """A big mono figure and its unit. Returns (view, Figure)."""
        figure = widgets.Figure("0", theme.TYPE[size], unit, tracking=theme.TIGHT["numeral"],
                                mono=size != "numeral_row")
        return widgets.hug(figure.view), figure

    @objc.python_method
    def _page(self, title, purpose, scope=None, key=None):
        """One page: a vertical scroller holding the title, the sentence saying what the page is
        for, `scope` saying whose settings they are where that needs saying, then the modules the
        builder adds to the returned body. Returns (scroll, body)."""
        scroll = AppKit.NSScrollView.alloc().init()
        scroll.setTranslatesAutoresizingMaskIntoConstraints_(False)
        scroll.setDrawsBackground_(False)
        scroll.setHasVerticalScroller_(True)
        # Nothing scrolls sideways, at any width.
        scroll.setHasHorizontalScroller_(False)
        scroll.setAutohidesScrollers_(True)
        scroll.setScrollerStyle_(AppKit.NSScrollerStyleOverlay)
        page = FlippedView.alloc().init()
        page.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        page.setAccessibilityLabel_(title)
        page.setTranslatesAutoresizingMaskIntoConstraints_(False)
        body = widgets.stack(spacing=20)
        page.addSubview_(body)
        top, leading, bottom, trailing = (24, 24, 24, 24)
        padding = [
            body.topAnchor().constraintEqualToAnchor_constant_(page.topAnchor(), top),
            body.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(page.leadingAnchor(), leading),
            page.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(body.bottomAnchor(), bottom),
            page.trailingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(body.trailingAnchor(), trailing),
        ]
        padding.append(body.centerXAnchor().constraintEqualToAnchor_(page.centerXAnchor()))
        available_width = body.widthAnchor().constraintLessThanOrEqualToAnchor_constant_(
            page.widthAnchor(), -(leading + trailing)
        )
        column_width = body.widthAnchor().constraintEqualToConstant_(640)
        # Keep the fill preference below WindowSizeStayPut so page contents cannot cap the window.
        # Stronger than child fills (490), below native frame preservation (500).
        column_width.setPriority_(499)
        if key != 'overview':
            body.widthAnchor().constraintLessThanOrEqualToConstant_(
                tokens.CROSSING_CONTENT_MAX if key == 'crossing' else tokens.PAGE_CONTENT_MAX).setActive_(True)
        self.page_width_constraints[key] = column_width
        padding.append(available_width)
        padding.append(column_width)
        # The page ends where its body does, unless motion props it up with the floor while a
        # module folds away, so the scroll offset eases down rather than snapping. Only the
        # page is pulled short; pulling the body would stretch a module into the held space.
        page.floor = page.heightAnchor().constraintGreaterThanOrEqualToConstant_(0.0)
        page.floor.setActive_(True)
        shrink = page.heightAnchor().constraintEqualToConstant_(0.0)
        shrink.setPriority_(1)
        shrink.setActive_(True)
        AppKit.NSLayoutConstraint.activateConstraints_(padding)
        self.page_paddings[key] = padding[:4] + [available_width]
        scroll.setDocumentView_(page)
        clip = scroll.contentView()
        document_bridge = [
            page.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
            page.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
            page.widthAnchor().constraintEqualToAnchor_(clip.widthAnchor()),
        ]
        for constraint in document_bridge:
            # A scrolling document must not contribute its fitting size to the outer window.
            constraint.setPriority_(490)
        AppKit.NSLayoutConstraint.activateConstraints_(document_bridge)
        yield
        inline_header = key == 'overview'
        header = widgets.stack(vertical=not inline_header, spacing=12 if inline_header else 6)
        heading = widgets.Label(title, theme.PAGE_TITLE, 700, tracking=-0.01)
        heading.view.setAccessibilityRole_(macos_compat.heading_role(AppKit))
        self.page_titles[key] = heading
        if key == "crossing":
            heading_row = widgets.stack(vertical=False, spacing=8)
            heading_row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
            widgets.add(heading_row, widgets.with_alpha(heading.view, core_alpha.page_mark(key)), full_width=False)
            widgets.add(heading_row, widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow), full_width=False)
            self.page_heading_rows[key] = heading_row
            widgets.add(header, heading_row)
        else:
            widgets.add(header, widgets.with_alpha(heading.view, core_alpha.page_mark(key)),
                        full_width=not inline_header)
        if purpose:
            purpose_label = widgets.Label(purpose, theme.TYPE["body"], ink="ink_2", wrap=True)
            purpose_label.view.widthAnchor().constraintLessThanOrEqualToConstant_(theme.READING_WIDTH).setActive_(True)
            widgets.add(header, purpose_label.view, full_width=not inline_header)
        if key in ("crossing", "design", "mobile", "transfers", "audio", "computers"):
            profile = widgets.note()
            self.profile_indicators[key] = profile
            widgets.add(header, profile.view)
        if inline_header:
            widgets.hug(heading.view)
            widgets.add(header, widgets.hug(widgets.box(), 1), full_width=False)
        if scope is not None:
            # Retained for callers that inspect or retranslate scope labels; card right-headers
            # now carry scope on the page surface instead of a second subtitle paragraph.
            scope_label = widgets.Label(scope, theme.TYPE["note"], ink="ink_3", wrap=True)
            scope_label.view.widthAnchor().constraintLessThanOrEqualToConstant_(theme.READING_WIDTH).setActive_(True)
            self.scope_labels[key] = scope_label
        if inline_header:
            self.page_heading_rows[key] = header
        else:
            widgets.add(body, header)
            body.setCustomSpacing_afterView_(32, header)
        return scroll, body

    @objc.python_method
    def _beam_page(self):
        self.beam_workbench = yield from beam_ui.Editor.prepare(self)
        self.beam_workbench.on_feedback = getattr(self, "beam_feedback_handler", None)
        self.feature_modules.update(self.beam_workbench.capability_modules())

    @objc.python_method
    def _mobile_page(self, body):
        # One open page, no capability ledger: the page arranges the stage and its sections itself.
        yield from self.panel.build_list_steps()
        yield
        self.mobile_workbench = yield from mobile_page.MobilePage.prepare(self)
        settings_ledger.hold(widgets.add(body, self.mobile_workbench.view))

    @objc.python_method
    def _phone_pairing_live(self):
        return feature_flags.PHONE_FEATURES and "mobile" in self.pages and self.mobile_workbench.pairing.live

    @objc.python_method
    def _mount_capability_page(self, body, page, modules):
        from importlib.util import find_spec

        adapter = "grouped_input_pages" if page == "features" else "grouped_remaining_pages"
        grouped_body = body if find_spec(adapter) is not None else None
        ledger = settings_ledger.CapabilityLedger(self, page, modules, grouped_body=grouped_body)
        self.capability_ledgers[page] = ledger
        if grouped_body is None:
            ledger.mount(body)
            return
        for key, title, _group, scope, summary, module_key in ledger.capabilities:
            module = modules[module_key]
            settings_ledger.prepare_capability_content(module, key, title, summary, scope, always_open=True)
            switch = ledger.card_switch(key)
            identifier = module.identifier()
            # The grouped adapter supplies the switch's own row and takes the balanced controls.
            if switch is not None:
                switch.view.setHidden_(True)
            module.setIdentifier_("balanced-setting-list")
            try:
                yield from widgets.balance_list_row_steps(module)
            finally:
                module.setIdentifier_(identifier)
                if switch is not None:
                    switch.view.setHidden_(False)
            yield

    @objc.python_method
    def _mobile_peers(self):
        if not feature_flags.PHONE_FEATURES:
            return []
        server = self.windows_input.server if self.windows_input is not None else None
        raw_live = server.links() if server is not None else set()
        live = raw_live if isinstance(raw_live, (set, frozenset, list, tuple)) else set()
        result = []
        for peer in self.settings_store.current()["peers"]:
            in_use = peer.get("in_use", True)
            if not in_use and not peerlist.is_phone(peer):
                continue
            known = server.caps_of(protocol.read_id(peer.get("id"))) if server is not None else ()
            caps = list(known) if isinstance(known, (set, frozenset, list, tuple)) else []
            result.append(dict(peer, connected=in_use and protocol.read_id(peer.get("id")) in live, caps=caps if in_use else []))
        return result

    @objc.python_method
    def _pair_mobile(self):
        if not feature_flags.PHONE_FEATURES:
            self._select_page("overview")
            return
        if self.page != "mobile":
            self._select_page("mobile")
        self.mobile_workbench.open_pairing()

    @objc.python_method
    def _mount_pairing_sheet(self, page):
        if page != "mobile":
            page = "computers"
        if self.page is not None:
            self._select_page(page)
        ledger = self.capability_ledgers.get(page)
        capability = "phone-connection" if page == "mobile" else "computers"
        if ledger is not None:
            ledger.select(capability)
        elif page == "computers" and self.panel.open:
            for section in self.page_sections.get(page, ()):
                if section.key == "computers":
                    section.set_open(True)
        if self.panel.sheet is None:
            self._index_page_disclosures("pairing", self.panel.build_sheet().view)
            self._show_host_field()
        view = self.panel.sheet.view
        parent = view.superview()
        if parent is not None:
            if isinstance(parent, AppKit.NSStackView):
                parent.removeArrangedSubview_(view)
            view.removeFromSuperview()
        target = (self.mobile_workbench.sheet_host if page == "mobile"
                  else self.panel.pairing_host)
        widgets.add(target, view)

    @objc.python_method
    def _reveal_pairing_sheet(self, page="computers"):
        view = self.panel.sheet.view
        self.window.contentView().layoutSubtreeIfNeeded()
        header = self.panel.pairing_header
        rect = header.convertRect_toView_(header.bounds(), view)
        view.scrollRectToVisible_(rect)

    @objc.python_method
    def _features_page(self, body):
        yield from self._keyboard_page(body)
        from grouped_settings import destination_link
        self.feature_modules["fullscreen-hold"] = destination_link(self,
            N_("Change crossing protection in Crossing"), "crossing", "protection").view
        self.feature_modules["media-keys"] = self.media_keys_module.view
        if feature_flags.BEAM_ENABLED:
            yield
            yield from self._beam_page()
        yield from self._mount_capability_page(body, "features", self.feature_modules)
        self.feature_ledger = self.capability_ledgers["features"]

    @objc.python_method
    def _design_page(self, body):
        yield from self._design_controls(body)
        self._mount_design_page(body)

    @objc.python_method
    def _feature_stack(self, *views):
        result = widgets.Module(spacing=12)
        for view in views:
            widgets.embed_card(view)
            settings_ledger.hold(result.add(view))
        return result.view

    @objc.python_method
    def _paired(self):
        return any(isinstance(entry, dict) for entry in self.controller.book.read())

    @objc.python_method
    def _readiness_page(self, body):
        self.overview_body = body
        import readiness_page
        yield from readiness_page.build(self, body)

    @objc.python_method
    def _overview_page(self, body):
        from overview_page import OverviewPage
        self.grouped_pages.add("overview")
        self.overview_page = yield from OverviewPage.prepare(self, body, self.page_heading_rows['overview'])

    @objc.python_method
    def _computers_page(self, body):
        # The live connection details share the Overview's connection snapshot.
        while self._step_page('overview'):
            yield
        yield from self.panel.build_list_steps()
        yield
        self.diagnostics_module = self._diagnostics_module()
        yield
        yield from self._same_module()
        yield
        settings_ledger.hold(widgets.add(body, self.panel.machines_module.view))
        settings_ledger.hold(widgets.add(body, self.panel.own_name_module().view))
        yield
        self.connection_settings_module = self._connection_module()
        yield
        sheet = (yield from self.panel.build_sheet_steps()).view
        sheet.setHidden_(not self.panel.open)
        widgets.add(self.panel.pairing_host, sheet)

    @objc.python_method
    def _mount_sections(self, body, page, descriptions, modules):
        sections = []
        for key, title, summary, scope in descriptions:
            section = settings_ledger.CapabilitySection(
                title, summary, key, modules[key], lambda scope=scope: tr(scope),
                identifier=page + "-capability-", attached=True, scope=scope, always_open=True,
                stack_reading_when_narrow=page == "app")
            settings_ledger.hold(widgets.add(body, section.view))
            sections.append(section)
        self.page_sections[page] = sections

    @objc.python_method
    def _open_node_parent_policy(self, peer_id):
        legacy = getattr(self, '_legacy_node_policy', None)
        if legacy is not None and legacy(peer_id):
            return
        from node_editor import NodeEditor
        session = getattr(self.controller, "node_session", None)
        if session is None:
            return
        if not hasattr(self, "node_editor"):
            self.node_editor = NodeEditor(session, parent_only=True)
        self.node_editor.refresh()
        self.node_editor.window.makeKeyAndOrderFront_(None)

    @objc.python_method
    def _restart_for_node_mode(self):
        from core.node_receiver_runtime import launch_again
        launch_again(self.settings_store.path)
        quit_reason.record("node-restart")
        self.quit_handler()

    @objc.python_method
    def _app_page(self, body):
        import app_settings

        self.app_appearance_module = self._appearance_module()
        yield
        self._language_module()
        yield
        self._login_module()
        yield
        self._dock_module()
        yield
        self._updates_module()
        self._refresh_app_update()
        yield
        self._support_module()
        yield
        self.app_setting_rows = {}

        def row(title, control, help_text=""):
            result = app_settings.PropertyRow(tr(title), control,
                help_text if isinstance(help_text, widgets.Label) else tr(help_text))
            self.app_setting_rows[title] = result
            return result

        def switch(title, control, help_text):
            control.words.view.setHidden_(True)
            control.view.widthAnchor().constraintEqualToConstant_(44).setActive_(True)
            return row(title, control.view, help_text)

        self.sidebar_task_switch = widgets.Switch(tr(TASK_LABEL), on_change=self._set_sidebar_by_task)
        self.sidebar_task_switch.value = self.sidebar.by_task
        appearance_width = max(208, math.ceil(self.appearance_select.single_line_width))
        self.appearance_select.set_cap(appearance_width)
        self.appearance_select.set_available_width(appearance_width)
        self.appearance_select.view.heightAnchor().constraintEqualToConstant_(32).setActive_(True)
        self.app_modules = {
            "appearance": app_settings.module([
                row(N_("Appearance"), self.appearance_select.view,
                    N_("System follows your Mac's light or dark setting.")),
                row(N_("Settings text and controls size"), self.zoom_select.view,
                    N_("Changes the scale of the contents in this window.")),
                switch(TASK_LABEL, self.sidebar_task_switch, TASK_HELP),
                row(N_("Interface font"), self.ui_font_select.view,
                    N_("Choose Beamer’s font, your system font or a font designed for easier reading."))]),
            "language": app_settings.module([
                row(N_("Language"), self.language_select.view,
                    N_("Read Beamer in the system language or choose a language by its native name."))],
                [self.language_note.view, self.language_relaunch_button.view]),
            "login": app_settings.module([
                switch(N_("Start Beamer when you log in"), self.login_switch, self.login_note)],
                [self.login_approval_button.view]),
            "dock": app_settings.module([
                switch(N_("Show in Dock"), self.dock_switch,
                       N_("Keep Beamer in the Dock when Settings is closed. Turn on Show in menu bar before switching this off.")),
                switch(N_("Show in menu bar"), self.tray_switch,
                       N_("Keep Beamer available in the menu bar when Settings closes. One of Dock or menu bar must stay on.")),
                switch(N_("Show response time in menu bar"), self.tray_response_switch,
                       N_("Replaces the menu bar icon with the live response time in ms."))]),
            "updates": app_settings.module([
                switch(N_("Automatically check for updates"), self.updates_switch,
                       N_("Checks once a day for a newer Beamer release.")),
                row(N_("Updates"), self.check_updates_button.view)],
                [self.update_status.view, self.update_button.view, self.update_page_notes.view]),
            "support": app_settings.module([
                row(N_("Support"), self.support_button.view,
                    N_("Previews a safe support report; nothing is sent automatically."))]),
        }
        sections = []
        self.app_setting_groups = []
        for title, keys in ((N_("This window"), ("appearance", "language")),
                            (N_("Startup and window"), ("login", "dock")),
                            (N_("Support"), ("updates", "support"))):
            group = widgets.stack(spacing=4)
            heading = widgets.Label(tr(title), theme.TYPE["body"], 700, wrap=True)
            widgets.add(group, heading.view)
            self.app_setting_groups.append(group)
            for key in keys:
                section_title, summary = {
                    "appearance": (N_("Appearance"), N_("Choose this window's appearance")),
                    "language": (N_("Language"), N_("Choose Beamer's language")),
                    "login": (N_("At login"), N_("Start Beamer when you sign in")),
                    "dock": (N_("Dock and menu bar"), N_("Show in Dock")),
                    "updates": (N_("Updates"), N_("Automatically check for updates")),
                    "support": (N_("Support"), N_("Preview and save support reports.")),
                }[key]
                section = app_settings.AppSection(
                    section_title, summary, key, self.app_modules[key], lambda: "",
                    identifier="app-capability-", attached=True, always_open=True)
                section.row.view.setHidden_(True)
                section.closing_rule.setHidden_(True)
                widgets.paint(section.body, "ground", radius=0)
                widgets.paint(section.content, "ground", radius=0)
                widgets.add(group, section.view)
                sections.append(section)
                yield
            settings_ledger.hold(widgets.add(body, group))
        self.page_sections["app"] = sections
        self.parity_button = widgets.action_button(tr("What works where"),
            lambda: self.settings_filter.open_destination('parity', 'comparison'))
        widgets.add(body, self.parity_button.view, full_width=False)

    @objc.python_method
    def _parity_page(self, parity_body):
        self.parity_back = widgets.action_button(tr("Back to App"),
            lambda: self.settings_filter.back() if self.settings_filter.history
                and self.settings_filter.history[-1]['page'] == 'app' else self._select_page('app'))
        heading = parity_body.arrangedSubviews()[0]
        parity_body.removeArrangedSubview_(heading)
        heading.removeFromSuperview()
        title = self.page_titles["parity"].view
        heading.removeArrangedSubview_(title)
        title.removeFromSuperview()
        self.page_titles["parity"] = widgets.Label(tr("What works where"), theme.PAGE_TITLE,
                                                  700, wrap=True, tracking=-0.01)
        title = self.page_titles["parity"].view
        title_row = widgets.stack(vertical=False, spacing=16)
        title_row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        widgets.add(title_row, title, full_width=False)
        widgets.add(title_row, widgets.squeeze(widgets.hug(widgets.box(), 1), 1), full_width=False)
        widgets.add(title_row, self.parity_back.view, full_width=False)
        heading.insertArrangedSubview_atIndex_(title_row, 0)
        title_row.widthAnchor().constraintEqualToAnchor_(heading.widthAnchor()).setActive_(True)
        yield
        self.systems_comparison = support_page.Comparison()
        self.systems_comparison.view.widthAnchor().constraintLessThanOrEqualToConstant_(
            PARITY_WIDTH).setActive_(True)
        self.parity_columns = support_page.ColumnHeader()
        fixed = widgets.stack(spacing=16)
        widgets.add(fixed, heading)
        widgets.add(fixed, self.parity_columns.view)
        self.parity_header = widgets.box()
        self.parity_header_width = self.parity_header.widthAnchor().constraintEqualToAnchor_(self.page_host.widthAnchor())
        self.parity_header.addSubview_(fixed)
        self.parity_header_top = fixed.topAnchor().constraintEqualToAnchor_constant_(
            self.parity_header.topAnchor(), 24)
        self.parity_header_alignment = [
            fixed.widthAnchor().constraintEqualToAnchor_(self.systems_comparison.view.widthAnchor()),
            fixed.leadingAnchor().constraintEqualToAnchor_(self.systems_comparison.view.leadingAnchor()),
        ]
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.parity_header_top,
            self.parity_header.bottomAnchor().constraintEqualToAnchor_(fixed.bottomAnchor()),
        ])
        widgets.add(parity_body, self.systems_comparison.view)
        yield
        platform_module = widgets.Module()
        platform_module.add(widgets.Label(tr("Platform-specific features"), theme.TYPE["body"], 600).view)
        for line in support_matrix.PLATFORM_FEATURES:
            platform_module.add(widgets.note(tr(line)).view)
        systems_module = self._systems_module()
        # The notes read as part of the table above them, so they stop at its width.
        for module in (platform_module, systems_module):
            module.view.widthAnchor().constraintLessThanOrEqualToConstant_(PARITY_WIDTH).setActive_(True)
            widgets.add(parity_body, module.view)

    @objc.python_method
    def _systems_module(self):
        module = widgets.Module()
        module.add(widgets.Label(tr("Requirements and limits"), theme.TYPE["body"], 600).view)
        for line in support_matrix.DEVICE_ONLY:
            module.add(widgets.note(tr(line)).view)
        return module

    @objc.python_method
    def _rename_own(self, text):
        raw = copy.deepcopy(self.settings_store.current())
        before_states = self._same_group_states()
        before_names = settings_sync.names_from_settings(raw)
        raw["name"] = text.strip()[:protocol.MAX_NAME_CHARS]
        raw["name_set_at"] = settings_sync.next_stamp(raw.get("name_set_at", 0), time.time())
        raw["name_by"] = self.own_id()
        try:
            saved = self.settings_store.save_settings(raw)
        except (SettingsError, TypeError, ValueError) as exc:
            self.logger.exception("This Mac's name could not be saved")
            self._say(tr("Could not save this Mac's name: {error}").format(error=exc), "fault")
            return
        cfg = self.settings_store._config(saved)
        self.controller.apply_settings(cfg)
        self.panel._refresh_own_name()
        if settings_sync.group_on(cfg, "names"):
            self._send_same()
            self._offer_same_undo(before_states, {"names": before_names},
                                  {"names": settings_sync.names_from_settings(saved)})

    @objc.python_method
    def _rename_peer(self, token, text):
        raw = copy.deepcopy(self.settings_store.current())
        before_states = self._same_group_states()
        before_names = settings_sync.names_from_settings(raw)
        entry = next((item for item in raw["peers"] if item.get("token") == token), None)
        if entry is None:
            return
        entry.update(settings_sync.rename_peer(entry, text, self.own_id(), time.time()))
        try:
            saved = self.settings_store.save_settings(raw)
        except (SettingsError, TypeError, ValueError) as exc:
            self.logger.exception("A machine's name could not be saved")
            self._say(tr("Could not save the computer's name: {error}").format(error=exc), "fault")
            return
        self.controller.apply_settings(self.settings_store._config(saved))
        self.panel.refresh()
        self._show_peer()
        self._show_same()
        if settings_sync.group_on(self.controller.cfg, "names"):
            self._send_same()
            self._offer_same_undo(before_states, {"names": before_names},
                                  {"names": settings_sync.names_from_settings(saved)})

    @objc.python_method
    def _make_same_switch(self, key, title=None):
        title = title or (settings_sync.NAMES_SWITCH if key == "names" else settings_sync.SAME_SWITCH)
        switch = widgets.Switch(tr(title),
                                on_change=lambda on, group=key: self._same_switch_changed(group, on))
        switch.view.setToolTip_(tr(settings_sync.switch_tooltip()))
        self.same_checks[key] = switch
        return switch

    @objc.python_method
    def _same_switch_changed(self, key, on):
        if key == "everything":
            selected = list(self.controller.cfg.same_groups)
            if profiles.same_ways_on(self.settings_store.current()):
                selected.append("ways")
            target = settings_sync.master_target(selected)
            groups = [group for group in target if group in settings_sync.ALL_GROUPS]
            self._set_same_groups(groups)
            ways_on = "ways" in target
            if ways_on != profiles.same_ways_on(self.settings_store.current()):
                self._profile_event(crossing_state.set_same_ways, ways_on)
            self._show_same()
            return
        if key == "ways":
            self._profile_event(crossing_state.set_same_ways, on)
            return
        groups = list(settings_sync.normalise_groups(self.controller.cfg.same_groups))
        if on and key not in groups:
            groups.append(key)
        elif not on and key in groups:
            groups.remove(key)
        self._set_same_groups(groups)

    @objc.python_method
    def _same_marker(self, key):
        marker = widgets.SameMarker(lambda group=key: self._undo_same(group))
        self.same_markers[key] = marker
        return marker

    @objc.python_method
    def _same_module(self):
        module = widgets.Module()
        module.add(widgets.Label(tr("Settings sharing"), theme.TYPE["body"], 600).view)
        self.same_master_switch = self._make_same_switch("everything", N_("Share settings across computers"))
        self.same_master_switch.words.set(weight=600)
        # Compact, as the Ways switch is, so the count sits beside it rather than at the far edge.
        widgets.hug(self.same_master_switch.view)
        widgets.hug(self.same_master_switch.words.view)
        widgets.hug(self.same_master_switch.view.subviews()[0], AppKit.NSLayoutPriorityDefaultHigh)
        self.same_count = widgets.Label("", theme.TYPE["body"], ink="ink_2")
        master_row = widgets.stack(vertical=False, spacing=12)
        widgets.add(master_row, self.same_master_switch.view, full_width=False)
        widgets.add(master_row, self.same_count.view, full_width=False)
        module.add(master_row)
        self.same_warning = widgets.card(("amber", 0.10), "amber")
        self.same_warning_text = widgets.Label("", theme.TYPE["body"], ink="ink", wrap=True)
        self.same_warning.addSubview_(self.same_warning_text.view)
        widgets.pin(self.same_warning_text.view, self.same_warning, (8, 10, 8, 10))
        module.add(self.same_warning)
        self.same_table = widgets.stack(spacing=1)
        self.same_table_states = {}
        for group in settings_sync.MASTER_GROUPS:
            row = widgets.box("well")
            contents = widgets.stack(vertical=False, spacing=12)
            heading = widgets.stack(spacing=3)
            heading.addArrangedSubview_(widgets.Label(tr(settings_sync.MASTER_LABELS[group]),
                                                       theme.TYPE["body"], 600).view)
            heading.addArrangedSubview_(widgets.note(tr(settings_sync.MASTER_DETAILS[group]), reading=False).view)
            destination = settings_sync.GROUP_HOMES[group]
            link = widgets.action_button(tr(destination[1]) + " →",
                lambda key=group: self._open_same_home(key), style="link", scale="small")
            state_dot = widgets.box("signal", radius=3)
            widgets.size(state_dot, 6, 6)
            state = widgets.Label("", theme.TYPE["body"], ink="ink_3", wrap=True)
            state_cell = widgets.stack(vertical=False, spacing=5)
            state_cell.setAlignment_(AppKit.NSLayoutAttributeCenterY)
            state_cell.addArrangedSubview_(state_dot)
            state_cell.addArrangedSubview_(state.view)
            widgets.squeeze(heading)
            widgets.squeeze(state.view)
            for view in (heading, link.view, state_cell):
                contents.addArrangedSubview_(view)
            row.addSubview_(contents)
            widgets.pin(contents, row, (8, 10, 8, 10))
            widgets.add(self.same_table, row)
            self.same_table_states[group] = (state_dot, state)
            yield
        module.add(self.same_table)
        self.same_old_note = widgets.note(tr("Older Beamer versions share known Crossing and Design settings without group choices."))
        module.add(self.same_old_note.view)
        self.same_revert = widgets.Button(tr("Restore previous shared settings"), self, "revertSame:", scale="small")
        module.add(self.same_revert.view)
        self.same_note = widgets.note()
        module.add(self.same_note.view)
        return module

    @objc.python_method
    def _open_same_home(self, group):
        page = settings_sync.GROUP_HOMES[group][0]
        self._request_page(page, lambda: self._reveal_same_home(page, group))

    @objc.python_method
    def _reveal_same_home(self, page, group):
        if page == "crossing" and hasattr(self, "crossing_page"):
            # Route sharing now lives under the map on the main Crossing page.
            self.crossing_page.show_extras(False)
            self.crossing_page.show_advanced_edges(False)
            self.window.contentView().layoutSubtreeIfNeeded()
        if group == "design":
            target = self.design_shared_heading
        elif group == "names":
            target = self.panel.own_name_module_view
        else:
            target = {"crossing": self.resistance_module.view, "shortcut": self.crossing_modules["shortcut"],
                      "ways": self.ways_switch.view}[group]
        target.scrollRectToVisible_(target.bounds())

    def displaySizeChoice_(self, _sender):
        self._display_size_context = None
        self._refresh_display_size()

    @objc.python_method
    def _refresh_display_size(self):
        if not hasattr(self, "display_size_select"):
            return
        settings = self.settings_store.current()
        tiles = self._atlas_layout_for(settings)
        own = self.own_id()
        peers = {entry.get("id"): entry for entry in peerlist.desktops(settings["peers"])}
        choices = [(key, tr("This Mac") if key == own else
                    self._peer_label(settings["peers"], key) or tr("Computer"))
            for key in tiles if key == own or key in peers and not any(
                peers[key].get(flag) for flag in ("left_out", "dormant")) and peers[key].get("in_use", True)]
        selected = self.display_size_select.indexOfSelectedItem()
        previous = getattr(self, "_display_size_ids", [])
        context = getattr(self, '_display_size_context', None)
        wanted = context or (previous[selected] if 0 <= selected < len(previous) else own)
        self._display_size_ids = [key for key, _label in choices]
        self.display_size_select.removeAllItems()
        self.display_size_select.addItemsWithTitles_([label for _key, label in choices])
        if wanted in self._display_size_ids:
            self.display_size_select.selectItemAtIndex_(self._display_size_ids.index(wanted))
        elif context is not None:
            self.display_size_select.selectItem_(None)
        index = self.display_size_select.indexOfSelectedItem()
        tile = tiles.get(self._display_size_ids[index]) if 0 <= index < len(choices) else None
        self.display_size_note.set(tr("{width} × {height} map units").format(width=tile["w"], height=tile["h"]) if tile else
            tr('That computer is unavailable. Choose a computer here.') if context is not None else '')
        long_side = max(tile["w"], tile["h"]) if tile else 0
        editable = not self._editing_other() and not node_mode.management_active(settings)
        self.display_size_select.setEnabled_(editable)
        self.display_smaller.set_enabled(editable and tile is not None and long_side > core_ways.RESIZE_MIN)
        self.display_larger.set_enabled(editable and tile is not None and long_side < core_ways.RESIZE_MAX)

    @objc.python_method
    def _resize_display(self, direction):
        if self._editing_other() or node_mode.management_active(self.settings_store.current()):
            return
        self._flush()
        index = self.display_size_select.indexOfSelectedItem()
        if not 0 <= index < len(self._display_size_ids):
            return
        key = self._display_size_ids[index]
        tiles = self._atlas_layout_for(self.settings_store.current())
        tile = tiles.get(key)
        if tile is None:
            return
        long_side = max(tile["w"], tile["h"])
        tiles[key] = core_ways.resize_tile(tile, long_side * (1 + direction / 8))
        if tiles[key] != tile:
            self._atlas_layout_changed(tiles, key, snap=False)
        self._refresh_display_size()

    @objc.python_method
    def _own_note(self):
        """A note on a row this Mac keeps to itself, shown only while the pages are kept in step."""
        note = widgets.note(tr(pages.OWN_ROW))
        note.view.setHidden_(True)
        self.own_notes.append(note)
        return note.view

    @objc.python_method
    def _peer_too_old(self):
        """Whether a connected peer predates group-aware settings messages."""
        return (getattr(self.controller, "peer_settings", None) is False
                or self.windows_input is not None and self.windows_input.state == ServerState.CONNECTED
                and self.windows_input.peer_settings is False
                or any("layout" not in caps for caps in self._design_peer_caps().values()))

    @objc.python_method
    def _show_same(self):
        cfg = self.controller.cfg
        old = self._peer_too_old()
        groups = settings_sync.normalise_groups(cfg.same_groups)
        ways_on = profiles.same_ways_on(self.settings_store.current())
        selected = tuple(groups) + (("ways",) if ways_on else ())
        labels, machines = self._same_machine_labels()
        if "computers" in self.pages:
            self.same_master_switch.value = settings_sync.master_level(selected) == "all"
            self.same_count.set(settings_sync.master_count(selected))
            self.same_master_switch.view.setToolTip_(tr("Turn off all sharing" if
                settings_sync.master_level(selected) == "all" else "Turn on all sharing"))
            self.same_warning_text.set(settings_sync.master_warning(selected, machines, "mac"))
            self.same_master_switch.set_enabled(self._paired())
            self.same_old_note.view.setHidden_(not old)
            snapshot = self.settings_store.current().get("same_before_sync")
            self.same_revert.view.setHidden_(not settings_sync.snapshot_available(snapshot))
            self.same_note.set(settings_sync.group_note(groups, cfg.same_on_both), ink="ink_2")
            self.same_note.view.setToolTip_(settings_sync.switch_detail("mac"))
        for key in settings_sync.ALL_GROUPS:
            switch = self.same_checks.get(key)
            if switch is not None:
                switch.value = key in groups
                switch.set_enabled(self._paired())
            marker = self.same_markers.get(key)
            table = self.same_table_states.get(key)
            if marker is None and table is None:
                continue
            source_by, _set_at = settings_sync.group_source(
                cfg.same_stamps, cfg.same_set_at, cfg.same_by, key,
                names=settings_sync.names_from_settings(self.settings_store.current()) if key == "names" else None,
            )
            state = settings_sync.group_state(cfg.same_on_both, groups, key, source_by, self.own_id())
            name = settings_sync.source_name(source_by, labels) if state == "following" else ""
            name = self._shown(name)
            if marker is not None:
                marker.set(state, key, name, machines, "mac", self._same_undo.live(key))
            if table is not None:
                dot, state_label = table
                state_label.set(settings_sync.table_state(state, name),
                                ink="ink" if state in ("following", "here") else "ink_3",
                                size=tokens.TYPE['child'], weight=500)
                dot.setHidden_(True)
        on = cfg.same_on_both
        ways_switch = self.same_checks.get("ways")
        if ways_switch is not None:
            ways_switch.value = ways_on
            ways_switch.set_enabled(self._paired())
        if "ways" in self.same_table_states:
            dot, state_label = self.same_table_states["ways"]
            state_label.set(settings_sync.table_state("here" if ways_on else "off"))
            state_label.set(ink="ink" if ways_on else "ink_3")
            dot.setHidden_(True)
        for key, label in self.scope_labels.items():
            who = settings_sync.who(list(labels.values()))
            text = settings_sync.scope(key, who, on, pages.SCOPE.get(key), "mac", groups=groups)
            if label.text != text:
                label.set(text)
        for note in self.own_notes:
            if note.view.isHidden() == on:
                motion.set_hidden(note.view, not on)
        self._refresh_design_follow()

    @objc.python_method
    def _same_machine_labels(self):
        peers = peerlist.desktops(self.controller.book.peers())
        by_id = {}
        for entry in peers:
            ident = entry.get("id")
            label = self._peer_label(peers, ident)
            if ident:
                by_id[ident] = label
        return by_id, settings_sync.machine_list(list(by_id.values()))

    @objc.python_method
    def _same_group_states(self, cfg=None):
        cfg = cfg or self.controller.cfg
        names = settings_sync.names_from_settings(self.settings_store.current())
        return {
            group: settings_sync.group_state(
                cfg.same_on_both, cfg.same_groups, group,
                settings_sync.group_source(cfg.same_stamps, cfg.same_set_at, cfg.same_by, group,
                                           names=names if group == "names" else None)[0],
                self.own_id(),
            )
            for group in settings_sync.ALL_GROUPS
        }

    @objc.python_method
    def _offer_same_undo(self, before_states, before, after):
        taken = settings_sync.taken_over(before_states, after, before, settings_sync.ALL_GROUPS)
        if not taken:
            return
        self._same_undo.offer(taken[-1], before)
        self._same_undo_generation += 1
        generation = self._same_undo_generation
        AppHelper.callLater(settings_sync.UNDO_SECONDS, lambda: self._expire_same_undo(generation))
        self._show_same()

    @objc.python_method
    def _expire_same_undo(self, generation):
        if generation != self._same_undo_generation or self._same_undo.group is None:
            return
        if not self._same_undo.live():
            self._show_same()

    @objc.python_method
    def _undo_same(self, group):
        values = self._same_undo.take() if self._same_undo.live(group) else None
        if not values:
            self._show_same()
            return
        if group == "names":
            raw = copy.deepcopy(self.settings_store.current())
            settings_sync.apply_names(raw, settings_sync.restamp_names(raw, values, self.own_id()))
            try:
                saved = self.settings_store.save_settings(raw)
            except (SettingsError, TypeError, ValueError):
                self.logger.exception("The previous names could not be restored")
                self._show_same()
                return
            self.controller.apply_settings(self.settings_store._config(saved))
            self.panel._refresh_own_name()
            self.panel.refresh()
            self._send_same()
            self._show_same()
            return
        self._flush()
        cfg = self.controller.cfg
        raw = config_to_raw(cfg)
        before = self._mac_values(raw)
        raw = self._apply_mac(raw, values)
        after = self._mac_values(raw)
        held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
        stamps, stamp = settings_sync.stamp_changes(held, before, after, self.own_id(),
                                                   floor=max(cfg.same_set_at, cfg.design_set_at))
        raw["same_stamps"] = settings_sync.stored_stamps(stamps)
        design_changed = any(before.get(key) != after.get(key) for key in settings_sync.FOLLOW_KEYS)
        if design_changed:
            raw["design_set_at"] = settings_sync.next_stamp(max(cfg.design_set_at, cfg.same_set_at), time.time())
            raw["design_by"] = self.own_id()
        if cfg.same_on_both and settings_sync.changed(before, after, cfg.same_groups):
            raw["same_set_at"] = max(stamp or 0, raw.get("design_set_at", 0),
                                     settings_sync.next_stamp(cfg.same_set_at, time.time()))
            raw["same_by"] = self.own_id()
        try:
            saved = self.settings_store.save(raw)
        except (SettingsError, TypeError, ValueError):
            self.logger.exception("The previous shared value could not be restored")
            self._show_same()
            return
        self.controller.apply_settings(saved)
        self._load_shared(config_to_raw(saved))
        self._send_same()
        self._show_same()

    @objc.python_method
    def _set_same(self, on):
        """Turning it on carries across each of this Mac's Crossing and Design values that was chosen
        more recently than the group's; off, each end keeps what it has. Either way the PC follows,
        now if a link is up, else when one next comes up. A change of policy stamps no value."""
        flush = getattr(self, "_flush", None)
        if callable(flush):
            flush()
        cfg = self.controller.cfg
        raw = config_to_raw(cfg)
        # Each value keeps the stamp it held before this change of policy, taken once and stored.
        raw["same_stamps"] = settings_sync.stored_stamps(
            settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by))
        raw["same_set_at"] = settings_sync.policy_stamp(
            raw["same_set_at"], time.time(),
            stamps=raw["same_stamps"], design_set_at=raw.get("design_set_at", 0))
        raw["same_by"] = self.own_id()
        raw["same_groups"] = list(settings_sync.ALL_GROUPS) if on else []
        raw["same_on_both"] = bool(on)
        try:
            cfg = self.settings_store.save(raw)
        except SettingsError as exc:
            self.logger.warning("Same on all machines not saved: %s", exc)
            return
        self.controller.apply_settings(cfg)
        self._send_same()
        if not on:
            self._apply_followed_design(force=True)
        self._show_same()

    @objc.python_method
    def _set_same_groups(self, groups):
        flush = getattr(self, "_flush", None)
        if callable(flush):
            flush()
        cfg = self.controller.cfg
        raw = config_to_raw(cfg)
        # Each value keeps the stamp it held before this change of policy, taken once and stored.
        raw["same_stamps"] = settings_sync.stored_stamps(
            settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by))
        raw["same_set_at"] = settings_sync.policy_stamp(
            raw["same_set_at"], time.time(),
            stamps=raw["same_stamps"], design_set_at=raw.get("design_set_at", 0))
        raw["same_by"] = self.own_id()
        raw["same_groups"] = list(settings_sync.normalise_groups(groups))
        raw["same_on_both"] = bool(raw["same_groups"])
        try:
            cfg = self.settings_store.save(raw)
        except SettingsError as exc:
            self.logger.warning("Same groups not saved: %s", exc)
            return
        self.controller.apply_settings(cfg)
        self._send_same()
        if not settings_sync.group_on(cfg, "design"):
            self._apply_followed_design(force=True)
        self._show_same()

    def revertSame_(self, _sender):
        stored = copy.deepcopy(self.settings_store.current())
        restored = settings_sync.restore_snapshot(stored.get("same_before_sync"))
        if restored is None:
            return
        values, conflict = core_ways.shared_trigger_values(stored, restored["values"])
        if conflict:
            self._show_trigger_conflict(conflict)
        cfg = self.controller.cfg
        raw = config_to_raw(cfg)
        before = self._mac_values(raw)
        design_stamp = settings_sync.design_change_stamp(before, values, cfg.design_set_at, None, self.own_id())
        raw = self._apply_mac(raw, values)
        if design_stamp is not None:
            raw["design_set_at"], raw["design_by"] = design_stamp["set_at"], design_stamp["by"]
        # The values put back are a choice made here now: each is stamped, the rest keep theirs.
        held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
        stamps, _stamp = settings_sync.stamp_changes(held, before, self._mac_values(raw), self.own_id(),
                                                     floor=max(cfg.same_set_at, cfg.design_set_at))
        raw["same_stamps"] = settings_sync.stored_stamps(stamps)
        names = settings_sync.restamp_names(stored, restored.get("names", {}), self.own_id())
        settings_sync.apply_names(stored, names)
        raw["same_groups"] = settings_sync.revert_groups(stored["same_before_sync"], cfg.same_groups)
        raw["same_on_both"] = bool(raw["same_groups"])
        raw["same_set_at"] = settings_sync.policy_stamp(
            raw["same_set_at"], time.time(),
            stamps=raw["same_stamps"], design_set_at=raw.get("design_set_at", 0))
        raw["same_by"] = self.own_id()
        try:
            cfg = self.settings_store.save(raw, settings_changes=stored,
                                           remove_settings=("same_before_sync",))
        except (SettingsError, TypeError, ValueError):
            self.logger.exception("Same settings could not be reverted")
            return
        self.controller.apply_settings(cfg)
        self._load_shared(config_to_raw(cfg))
        self.panel.refresh()
        self._send_same()
        self._show_same()

    @objc.python_method
    def same_state(self):
        """This Mac's settings message, for a change here and for announcing on a new link. Called
        from the links' threads as well, so it reads the settings once."""
        cfg = self.controller.cfg
        values = self._mac_values(config_to_raw(cfg))
        design_state = {
            "set_at": cfg.design_set_at,
            "by": cfg.design_by or self.own_id(),
            "values": {key: values[key] for key in settings_sync.FOLLOW_KEYS if key in values},
            "path": (self._design_path or [self.own_id()])
                    if cfg.design_follow_peer else [self.own_id()],
        }
        stored = self.settings_store.current()
        from core import crossing_follow
        design_state["crossing"] = crossing_follow.snapshot(stored)
        layout_tiles = copy.deepcopy(stored.get("layout", {}))
        for entry in peerlist.desktops(stored.get("peers", [])):
            tile = layout_tiles.get(entry.get("id"))
            name = entry.get("name", "")
            if isinstance(tile, dict) and isinstance(name, str) and name.strip():
                tile["name"] = name.strip()[:64]
        layout_state = {"set_at": stored.get("layout_set_at", 0),
                        "by": stored.get("layout_by") or self.own_id(),
                        "tiles": layout_tiles}
        return settings_sync.message_data(cfg.same_on_both, cfg.same_set_at,
                                          values, by=cfg.same_by or self.own_id(), design_state=design_state,
                                          names=settings_sync.names_from_settings(self.settings_store.current()),
                                          layout_state=layout_state, groups=cfg.same_groups,
                                          stamps=settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by))

    @objc.python_method
    def _apply_followed_design(self, force=False):
        cfg = self.controller.cfg
        peer = cfg.design_follow_peer
        state = self._design_states.get(peer)
        if not peer or state is None or (settings_sync.group_on(cfg, "design") and "crossing" not in state):
            return
        current = self._mac_values(config_to_raw(cfg))
        cursor = self._followed_version
        stamp, author = cursor[1:] if cursor and cursor[0] == peer else (-1, "")
        taken = settings_sync.followed_design(current, state, peer, peer, settings_sync.group_on(cfg, "design"),
                                              stamp, author, own_id=self.own_id(), force=force)
        if taken is None:
            return
        cycle = taken.get("cycle", False)
        if not cycle and "crossing" in taken:
            from core import crossing_follow
            candidate = crossing_follow.follow(self.settings_store.current(), peer, taken["crossing"],
                                               **self._crossing_args())
            if not candidate["accepted"]:
                self.logger.warning("Followed crossing was not adopted: %s", candidate["reason"])
                return
        path = [self.own_id()] if cycle else taken["path"]
        announce = cycle or taken["changed"] or path != self._design_path or force
        raw = config_to_raw(cfg) if cycle else self._apply_mac(config_to_raw(cfg), taken["values"])
        if cycle:
            raw["design_follow_peer"] = ""
        if announce:
            raw["design_set_at"] = settings_sync.next_stamp(cfg.design_set_at, time.time())
            raw["design_by"] = self.own_id()
        try:
            cfg = self.settings_store.save(raw)
        except (SettingsError, TypeError, ValueError):
            self.logger.exception("could not save followed Design from %s", peer)
            return
        self.controller.apply_settings(cfg)
        self._design_path = path
        self._followed_version = None if cycle else (peer, taken["set_at"], taken["by"])
        if not cycle and "crossing" in taken:
            from core import crossing_follow
            outcome = self.controller.crossing_event(crossing_follow.follow, peer, taken["crossing"],
                                                     **self._crossing_args())
            cfg = self.controller.cfg
            announce = announce or outcome["changed"]
        self._load_shared(config_to_raw(cfg))
        if announce:
            self._send_same()
        self._refresh_design_follow()

    @objc.python_method
    def _receive_design(self, data, peer, apply=True):
        if peer is None:
            return
        peer_id = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        if peer_id not in {entry.get("id") for entry in peerlist.desktops(self.controller.book.peers())}:
            return
        state = settings_sync.read_design_state(data, KEY_NAME_TO_CODE)
        if state is None:
            return
        held = self._design_states.get(peer_id)
        if held is None or settings_sync.design_arrived(state, held["set_at"], held["by"]):
            self._design_states[peer_id] = state
            self._refresh_design_follow()
        if apply and peer_id == self.controller.cfg.design_follow_peer:
            self._apply_followed_design()

    @objc.python_method
    def _mac_values(self, raw):
        """The Mac's shared values, its crossing designs keyed by this machine's own id, which the
        flat settings dict from `config_to_raw` does not carry."""
        return settings_sync.mac_values(raw, self.own_id())

    @objc.python_method
    def _apply_mac(self, raw, values):
        return settings_sync.apply_mac(raw, values, self.own_id())

    @objc.python_method
    def own_id(self):
        """This machine's id as a b64 text: who made a change to what is kept in step."""
        return self.settings_store.current()["machine_id"]

    @objc.python_method
    def _send_same(self, data=None, source=None):
        """This Mac's state to every machine that keeps it, or a newer state taken from `source`
        passed on, unchanged, to all the others."""
        data = data if data is not None else self.same_state()
        self.controller.send_settings(data, source=source)
        if self.windows_input is not None:
            self.windows_input.send_settings(data, source=source)

    @objc.python_method
    def apply_same(self, data, peer=None):
        """A peer's settings message, over either link, on the main thread. Its state stands only
        when it is newer than this Mac's; then its values replace the shared ones here, and it is
        sent on, unchanged, to every other machine that keeps it."""
        if node_mode.management_active(self.settings_store.current()):
            return
        peer_id = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        if peer_id is not None and peer_id not in {entry.get("id") for entry in peerlist.desktops(self.controller.book.peers())}:
            return
        if "desk" in data:
            self._receive_desk(data, peer_id)
            return
        settings = copy.deepcopy(self.settings_store.current())
        if settings_sync.settle_clock(settings, data, self.own_id()):
            try:
                saved = self.settings_store.save_settings(settings)
            except (SettingsError, TypeError, ValueError):
                self.logger.exception("could not save the corrected settings times")
                return
            self.controller.apply_settings(self.settings_store._config(saved))
            self._send_same()
            settings = copy.deepcopy(self.settings_store.current())
        cfg = self.controller.cfg
        taken = settings_sync.arrived(data, cfg.same_set_at, KEY_NAME_TO_CODE, by_here=cfg.same_by,
                                      current_groups=cfg.same_groups)
        policy_groups = settings_sync.arrival_groups(data, cfg.same_groups) if taken is not None else cfg.same_groups
        policy_on = taken[0] if taken is not None else cfg.same_on_both
        current_names = settings_sync.names_from_settings(settings)
        updates, own_name = settings_sync.names_arrived(
            data, current_names, self.own_id(),
            current_groups=cfg.same_groups, policy_groups=policy_groups if policy_on else (),
        )
        names_changed = settings_sync.apply_names(settings, updates)
        name_snapshot = None
        if names_changed:
            labels_changed = any(current_names.get(ident, {}).get("label", "") != entry["label"]
                                 for ident, entry in updates.items())
            name_snapshot = settings_sync.same_snapshot(
                self.controller.cfg.same_groups, self._mac_values(config_to_raw(self.controller.cfg)),
                value_groups=(), names=current_names,
            ) if labels_changed else None
            if name_snapshot is not None:
                settings["same_before_sync"] = name_snapshot
            try:
                saved = self.settings_store.save_settings(settings)
            except (SettingsError, TypeError, ValueError):
                self.logger.exception("could not save machine names sent by %s", peer)
                return
            self.controller.apply_settings(self.settings_store._config(saved))
            self.panel.refresh()
            if own_name is not None and hasattr(self.panel, "_own_rename_views"):
                self.panel._refresh_own_name()
        cfg = self.controller.cfg
        layout_applied = self._receive_layout(data, peer_id)
        was_design_on = settings_sync.group_on(cfg, "design")
        # Value by value: each shared value is taken when its own stamp is newer than the one held
        # here, whether or not the whole state is; the whole state decides only on, off and groups.
        merged = settings_sync.merge(data, cfg.same_stamps, cfg.same_set_at, KEY_NAME_TO_CODE, by_here=cfg.same_by,
                                     on_here=cfg.same_on_both, current_groups=cfg.same_groups,
                                     designs_here=cfg.crossing.get("crossing_designs", {}),
                                     own_id=self.own_id())
        policy = merged["policy"] if merged is not None else None
        values, taken = {}, False
        if merged is not None and merged["values"]:
            values, conflict = core_ways.shared_trigger_values(self.settings_store.current(), merged["values"])
            if conflict is not None:
                self._show_trigger_conflict(conflict)
            # A value kept here over a clash is not taken: counted, every copy of the message would be
            # taken again and sent on, round three machines for ever.
            taken = any(values.get(key) == value for key, value in merged["values"].items())
        if merged is not None and (policy is not None or taken):
            on = merged["on"]
            raw = config_to_raw(cfg)
            old_groups = settings_sync.normalise_groups(cfg.same_groups)
            before_values = self._mac_values(raw)
            snapshot = settings_sync.snapshot_for_arrival(
                data, cfg.same_set_at, KEY_NAME_TO_CODE, cfg.same_by, old_groups, before_values,
                applied_values=values, merged=merged,
            )
            if snapshot is not None:
                if name_snapshot is not None:
                    snapshot["names"] = name_snapshot["names"]
                    snapshot.pop("selection_only", None)
                raw["same_before_sync"] = snapshot
            # A value kept here on a clash keeps its own stamp, so it is not taken as the sender's.
            held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
            held.update({key: stamp for key, stamp in merged["stamps"].items()
                         if key in values and values[key] == merged["values"][key]})
            raw["same_stamps"] = settings_sync.stored_stamps(held)
            if policy is not None:
                raw["same_groups"] = list(merged["groups"])
                raw["same_on_both"] = on
                raw["same_set_at"] = policy[1]
                raw["same_by"] = data.get("by", "")
            design_stamp = None
            if values:
                design_stamp = settings_sync.design_change_stamp(
                    self._mac_values(raw), values, cfg.design_set_at,
                    settings_sync.read_design_state(data, KEY_NAME_TO_CODE), self.own_id(),
                )
                raw = self._apply_mac(raw, values)
                if design_stamp is not None:
                    raw["design_set_at"] = design_stamp["set_at"]
                    raw["design_by"] = design_stamp["by"]
            try:
                cfg = self.settings_store.save(
                    raw, settings_changes={"same_before_sync": snapshot} if snapshot is not None else None,
                )
            except (SettingsError, TypeError, ValueError):
                self.logger.exception("could not save the settings %s sent", peer)
                return
            self.controller.apply_settings(cfg)
            # Keep global settings' existing forwarding, but replace the optional direct state
            # with this machine's own state instead of relaying the sender's state.
            forwarded = dict(data)
            forwarded["design_sync"] = self.same_state()["design_sync"]
            self._send_same(forwarded, source=peer_id)
            if self.previews is not None:
                self.previews.repaint()
            self.logger.info("settings from %s applied (same on all machines %s)", peer, "on" if on else "off")
            self._load_shared(config_to_raw(cfg))
            self.refresh()
        elif names_changed:
            self._send_same(data, source=peer_id)
        if merged is not None and merged["answer"]:
            # This Mac holds a value newer than the sender's: its own state, so the sender learns it.
            self._send_same()
        resuming = policy is not None and was_design_on and not settings_sync.group_on(cfg, "design")
        self._receive_design(data, peer, apply=not resuming)
        if resuming:
            self._apply_followed_design(force=True)
        undo_group = self._same_undo.group
        if settings_sync.undo_ended_by(undo_group, merged, names_changed):
            self._same_undo.clear()
        if undo_group is not None and self._same_undo.group is None:
            self._show_same()

    @objc.python_method
    def _receive_layout(self, data, peer):
        if peer is None or "layout" not in self._design_peer_caps().get(peer, ()):
            return False
        state = settings_sync.read_layout_state(data)
        if state is None:
            return False
        outcome = self.controller.crossing_event(crossing_state.receive_picture, state, source=peer,
            arrived=data, own_displays=self.controller.crossing_display_map(), **self._crossing_args())
        if not outcome["changed"]:
            return False
        self._load_ways()
        self.refresh()
        return True

    @objc.python_method
    def _receive_desk(self, data, peer):
        if peer is None or "profiles" not in self._design_peer_caps().get(peer, ()):
            return False
        outcome = self.controller.receive_desk(data, peer, linked=self._live(peer),
            live=self._live, gone=self._gone, now=time.time(), before_select=self._flush_profile_edits)
        if outcome is None:
            return False
        if outcome.get("send_preferences"):
            self._reflect_profile_preferences()
            self._show_same()
        else:
            self._load_ways()
        self._show_arrangement()
        self.refresh()
        return outcome["changed"]

    @objc.python_method
    def _login_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("At login")))
        self.login_switch = widgets.Switch(tr("Start Beamer when you log in"), on_change=self._set_login)
        module.add(self.login_switch.view)
        self.login_note = widgets.note()
        module.add(self.login_note.view)
        self.login_approval_button = widgets.Button(
            tr("Open Login Items settings"), self, "openLoginItemsSettings:", full_width=True
        )
        self.login_approval_button.view.setHidden_(True)
        module.add(self.login_approval_button.view)
        self.login_bundle_path = AppKit.NSBundle.mainBundle().bundlePath()
        self._show_login_state()
        return module

    @objc.python_method
    def _dock_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Dock and menu bar")))
        self.dock_switch = widgets.Switch(tr("Show in Dock"), on_change=self._set_show_in_dock)
        self.tray_switch = widgets.Switch(tr("Show in menu bar"), on_change=self._set_show_in_tray)
        self.tray_response_switch = widgets.Switch(tr("Show response time in menu bar"), on_change=self._set_tray_response_time)
        self.tray_response_switch.value = self.settings_store.current().get("tray_response_time", False)
        module.add(self.dock_switch.view)
        module.add(self.tray_switch.view)
        module.add(self.tray_response_switch.view)
        module.add(widgets.note(tr(
            "Keep Beamer in the Dock when Settings is closed. Turn on Show in menu bar before switching this off."
        )).view)
        self._reflect_visibility()
        return module

    @objc.python_method
    def _reflect_visibility(self):
        """Both switches from the saved choice. The menu bar item shows whenever the Dock icon is
        hidden, so with the Dock off its switch reads on and is dimmed; with the menu bar off the
        Dock's is."""
        if not hasattr(self, "dock_switch"):
            return
        settings = self.settings_store.current()
        show_in_dock = settings.get("show_in_dock", True)
        show_in_menu_bar = dock_visibility.menu_bar_visible(show_in_dock, settings.get("show_in_tray", True))
        self.dock_switch.value = show_in_dock
        self.tray_switch.value = show_in_menu_bar
        self.dock_switch.set_enabled(show_in_menu_bar)
        self.tray_switch.set_enabled(show_in_dock)

    @objc.python_method
    def _reflect_sidebar_layout(self):
        enabled = self.settings_store.current().get("sidebar_by_task", False)
        if hasattr(self, "sidebar_task_switch"):
            self.sidebar_task_switch.value = enabled
        if self.sidebar.by_task == enabled:
            return
        self.sidebar.set_by_task(enabled)
        self.page_choice.set_choices([(key, self.sidebar.rows[key][0]) for key in self.sidebar.keys])

    @objc.python_method
    def _set_sidebar_by_task(self, enabled):
        try:
            with self.settings_store.lock:
                settings = copy.deepcopy(self.settings_store.current())
                settings["sidebar_by_task"] = bool(enabled)
                self.settings_store.save_settings(settings)
        except (SettingsError, OSError, TypeError, ValueError) as exc:
            self.logger.warning("Sidebar layout not saved: %s", exc)
        self._reflect_sidebar_layout()

    @objc.python_method
    def _reflect_app_visibility(self):
        """Reflect local window and visibility settings after a reload."""
        self._reflect_sidebar_layout()
        self._reflect_visibility()
        switch = getattr(self, "tray_response_switch", None)
        if switch is not None:
            switch.value = self.settings_store.current().get("tray_response_time", False)
        self._refresh_page_footer()

    @objc.python_method
    def _save_visibility(self, name, on):
        """Writes the Dock or menu bar choice, refusing the one that would hide both."""
        try:
            with self.settings_store.lock:
                settings = copy.deepcopy(self.settings_store.current())
                # A hand-edited file with both off already reads as the menu bar on.
                settings["show_in_tray"] = dock_visibility.menu_bar_visible(settings["show_in_dock"], settings["show_in_tray"])
                settings[name] = bool(on)
                if not settings["show_in_dock"] and not settings["show_in_tray"]:
                    self._reflect_visibility()
                    return
                self.settings_store.save_settings(settings)
        except (SettingsError, TypeError, ValueError) as exc:
            self.logger.warning("%s not saved: %s", name, exc)
        self._reflect_visibility()
        self._refresh_page_footer()
        if self.activation_policy_handler is not None:
            self.activation_policy_handler()

    @objc.python_method
    def _page_footer(self, key):
        settings = self.settings_store.current()
        return pages.footer(key, dock_visibility.menu_bar_visible(
            settings.get("show_in_dock", True), settings.get("show_in_tray", True)))

    @objc.python_method
    def _refresh_page_footer(self):
        """Keeps the footer true when the menu bar item is shown or hidden; a status line stays."""
        key = getattr(self, "page", None)
        if key is not None and self._footer_message in (pages.footer(key, True), pages.footer(key, False)):
            self._say(self._page_footer(key))

    @objc.python_method
    def _set_show_in_dock(self, on):
        self._save_visibility("show_in_dock", on)

    @objc.python_method
    def _set_show_in_tray(self, on):
        self._save_visibility("show_in_tray", on)

    @objc.python_method
    def _set_tray_response_time(self, on):
        try:
            with self.settings_store.lock:
                settings = copy.deepcopy(self.settings_store.current())
                settings["tray_response_time"] = bool(on)
                self.settings_store.save_settings(settings)
        except (SettingsError, TypeError, ValueError) as exc:
            self.logger.warning("Response time in menu bar not saved: %s", exc)
        self.tray_response_switch.value = self.settings_store.current().get("tray_response_time", False)
        callback = getattr(self, "tray_response_handler", None)
        if callback is not None:
            callback()

    @objc.python_method
    def _updates_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Updates")))
        self.updates_switch = widgets.Switch(tr("Automatically check for updates"), on_change=self._set_check_updates)
        self.updates_switch.value = self.controller.cfg.check_updates
        module.add(self.updates_switch.view)
        module.add(widgets.note(tr(
            "Checks GitHub at startup and once a day. Choose Update to download, verify and install, then restart Beamer."
            if getattr(sys, "frozen", False) else
            "Checks GitHub at startup and once a day. Updates are downloaded and installed by you."
        )).view)
        self.check_updates_button = widgets.Button(tr("Check for updates"), self, "checkForUpdates:", full_width=False)
        module.add(widgets.field_row(None, self.check_updates_button.view, compact=True)[0])
        from app_settings import UpdateStatus
        self.update_status = UpdateStatus()
        module.add(self.update_status.view)
        self.update_button = widgets.Button(tr("Download"), self, "downloadUpdate:", style="primary", full_width=True)
        self.update_button.view.setHidden_(True)
        module.add(self.update_button.view)
        self.update_page_notes = widgets.Button(tr("What's new"), self, "openUpdate:", full_width=True)
        self.update_page_notes.view.setHidden_(True)
        module.add(self.update_page_notes.view)
        return module

    @objc.python_method
    def _support_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.eyebrow(tr("Support")), "overview-support-report"))
        module.add(widgets.note(
            tr("Preview a safe report to save and attach to your feedback. Nothing is sent automatically.")).view)
        self.support_button = widgets.action_button(tr("Preview support report…"), self.show_support_export, full_width=False)
        module.add(widgets.field_row(None, self.support_button.view, compact=True)[0])
        return module

    @objc.python_method
    def note_connection(self):
        receiving = self.windows_input.state if self.windows_input is not None else None
        self.diagnostics.note(
            bool(self.controller.connected),
            "connected" if receiving == ServerState.CONNECTED else "error" if receiving == ServerState.ERROR else None)

    @objc.python_method
    def show_support_export(self):
        self.support_panel = SupportExportPanel.alloc().initWithSnapshot_(self.diagnostics.export(True))
        self.support_panel.show()

    @objc.python_method
    def _set_check_updates(self, on):
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, check_updates=bool(on))))
        except SettingsError as exc:
            self.logger.warning("update checking not saved: %s", exc)
            self.updates_switch.value = self.controller.cfg.check_updates
            return
        self.controller.update_config(cfg)
        if on and self.update_checker is not None:
            self.update_checker.check_now()
        if not on:
            if self.update_checker is not None:
                self.update_checker.on_result(None)
            else:
                (self.update_handler or self.show_update)(None)

    @objc.python_method
    def show_update(self, found, manual=False):
        """`found` is a core Release for a newer version, or None."""
        if not manual and not self.controller.cfg.check_updates:
            found = None
        self._manual_update = manual
        self._update = found
        self.update_url = found[1] if found else None
        self._update_check_state = None
        self._update_install_state = "failed" if found and not manual and self._previous_update_failed else None
        self._previous_update_failed = False
        if found:
            self.update_action.set_title(tr("Update Beamer {version}" if getattr(sys, "frozen", False)
                                            else "Open Beamer {version} downloads").format(version=found[0]))
        self._refresh_app_update()
        self._refresh_update_notice()

    @objc.python_method
    def show_previous_update_failure(self, found):
        self.show_update(found, manual=True)
        self._show_update_install("failed")
        self._previous_update_failed = True

    def checkForUpdates_(self, _sender):
        if self.update_checker is not None:
            self.show_update_check("checking", None)
            self.update_checker.check_now(manual=True)

    @objc.python_method
    def show_update_check(self, state, found):
        if state in ("available", "current"):
            (self.update_handler or self.show_update)(found, manual=True)
        self._update_check_state = state
        self._refresh_app_update()

    @objc.python_method
    def _refresh_app_update(self):
        if not hasattr(self, "update_status"):
            return
        found = self._update
        state = self._update_check_state
        text = {"checking": tr("Checking for updates…"),
                "current": tr("Beamer is up to date."),
                "available": tr("Update available."),
                "failed": tr("Could not check for updates. Check your connection and try again.")}.get(state, "")
        if found and state in (None, "available"):
            text = tr("Beamer {version} is available.").format(version=found[0])
            self.update_button.set_title(tr("Update Beamer {version}" if getattr(sys, "frozen", False)
                                            else "Download Beamer {version}").format(version=found[0]))
        if self._update_install_state is not None:
            text = update_runtime.status_text(self._update_install_state)
        self.update_status.set(text)
        self.check_updates_button.set_enabled(state != "checking")
        self.update_button.set_enabled(self._update_install_state in (None, "failed"))
        motion.set_hidden(self.update_button.view, found is None)
        motion.set_hidden(self.update_page_notes.view, found is None)

    @objc.python_method
    def _refresh_update_notice(self):
        found = updates.visible_notice(self._update, self.controller.cfg.check_updates,
                                       self.settings_store.current().get("dismissed_update_version", ""),
                                       requested=getattr(self, "_manual_update", False))
        if found:
            self.update_notice_text.set(tr("Beamer {version} is available.").format(version=found[0]))
        self.update_notice_width.setActive_(bool(found))
        self.update_notice.view.setHidden_(not bool(found))
        if self.update_notice_handler is not None:
            self.update_notice_handler(found)

    def dismissUpdate_(self, _sender):
        if not self._update:
            return
        try:
            cfg = self.settings_store.save(config_to_raw(self.controller.cfg),
                                           settings_changes={"dismissed_update_version": self._update[0]})
        except SettingsError as exc:
            self.logger.warning("Update dismissal could not be saved: %s", exc)
            return
        self._manual_update = False
        self.controller.update_config(cfg)
        # Not the tray's update handler: it would drop a release found by a manual check while
        # automatic checks are off. Dismissing only clears the notice, here and in the menu.
        self._refresh_update_notice()

    def downloadUpdate_(self, _sender):
        if not getattr(sys, "frozen", False) or not self._update:
            self.openUpdate_(None)
            return
        current = getattr(self, "_update_install_job", None)
        if current is not None and current.running:
            return
        self._update_install_job = update_runtime.InstallJob(self._update[0], "darwin",
            prepare=lambda asset: update_install_module.prepare_update(asset.path, asset.version,
                asset.sha256, AppKit.NSBundle.mainBundle().bundlePath()),
            dispatch=lambda callback: AppHelper.callAfter(callback),
            changed=self._show_update_install, quit=self.quit_handler)
        self._update_install_job.start()

    def openUpdate_(self, _sender):
        if self.update_url:
            AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(self.update_url))

    @objc.python_method
    def _show_update_install(self, state):
        self._update_install_state = state
        self._previous_update_failed = False
        self._refresh_app_update()
        self.update_action.set_enabled(state == "failed")

    @objc.python_method
    def _show_login_state(self, refused=None):
        if not hasattr(self, "login_switch"):
            return
        try:
            state = login_item.status()
        except Exception:
            self.logger.exception("could not read the login item")
            state = login_item.NOT_FOUND
        self.login_switch.value = state in (login_item.ENABLED, login_item.REQUIRES_APPROVAL)
        in_applications = login_item.installed_in_applications(self.login_bundle_path)
        self.login_switch.set_enabled(login_item.can_toggle(state, self.login_bundle_path))
        if refused:
            # Translators: {reason} is the system's reason for refusing the login item.
            self.login_note.set(tr("macOS refused: {reason}").format(reason=refused))
        elif state == login_item.UNAVAILABLE:
            self.login_note.set(tr("Start at login is not available on this macOS."))
        elif state == login_item.REQUIRES_APPROVAL:
            if in_applications:
                self.login_note.set(
                    tr("Login item status: Requires approval. Allow Beamer in System Settings, General, Login Items.")
                )
            else:
                self.login_note.set(
                    tr("Login item status: Requires approval. Move Beamer to Applications and reopen it before allowing it in Login Items.")
                )
        elif not in_applications:
            self.login_note.set(
                tr("Login item status: {status}. Move Beamer to Applications and open it there to start at login.").format(status=login_item.status_text(state))
            )
        elif state == login_item.NOT_FOUND:
            self.login_note.set(
                tr("Login item status: Not found. Check Beamer is installed in Applications, then turn it on again.")
            )
        elif state == login_item.ENABLED:
            self.login_note.set(tr("Login item status: Enabled. Beamer will start when you log in."))
        elif state == login_item.NOT_REGISTERED:
            self.login_note.set(
                tr("Login item status: Not registered. Turn on Start Beamer when you log in.")
            )
        else:
            self.login_note.set(tr("Login item status: {status}.").format(status=login_item.status_text(state)))
        self.login_approval_button.view.setHidden_(state != login_item.REQUIRES_APPROVAL)

    def openLoginItemsSettings_(self, _sender):
        try:
            login_item.open_system_settings()
        except Exception as exc:
            self.logger.warning("could not open Login Items settings: %s", exc)
            self.login_note.set(tr("Could not open Login Items settings: {reason}").format(reason=exc))

    @objc.python_method
    def _set_login(self, enabled):
        if enabled and not login_item.installed_in_applications(self.login_bundle_path):
            self._show_login_state()
            return
        try:
            login_item.set_enabled(enabled)
        except OSError as exc:
            self.logger.warning("could not change the login item: %s", exc)
            self._show_login_state(refused=exc)
            return
        self._show_login_state()

    @objc.python_method
    def _crossing_page(self, body):
        # The ledger's Keys cells use the global shortcut's recorder.
        self.keyboard_module = self._keyboard_module()
        yield
        self.shortcut_module = self._shortcut_module()
        yield
        self.resistance_module = self._resistance_module()
        yield
        self.own_screens_module = self._own_screens_module()
        yield
        self.display_peer_editor = display_peer_ui.Editor(self)
        yield
        self.local_actions_editor = yield from local_actions_ui.Editor.prepare(self)
        yield
        self.shortcut_customiser = shortcut_customiser.Editor(self, defer_refresh=True)
        yield from self.shortcut_customiser.refresh_steps()
        yield
        self.local_actions_editor.module.add(feature_details.disclosure(N_("Set and check system desktop shortcuts"),
            self.local_actions_editor.setup_module.view, on_close=self.local_actions_editor.cancel_recorders))
        machines = yield from self._ways_module_steps()
        yield
        self._mount_crossing_header_controls()
        yield
        self.pointer_module = self._pointer_module()
        full_screen = widgets.Module()
        full_screen.add(self.hold_box.view)
        full_screen.add(self.hold_note.view)
        self.crossing_modifier_choice = None
        if feature_flags.MODIFIER_CROSSING_ENABLED:
            self.crossing_modifier_choice = widgets.MenuChoice(
                [("", tr("Off")), ("shift", tr("Shift")), ("ctrl", tr("Control")),
                 ("alt", tr("Option")), ("cmd", tr("Command"))],
                on_change=self._set_crossing_modifier)
            self.crossing_modifier_choice.value = self.controller.cfg.crossing_modifier
            full_screen.add(widgets.field_row(tr("Hold a modifier to cross"), self.crossing_modifier_choice.view)[0])
            full_screen.add(widgets.note(tr("Only pointer departures require this key. Shortcuts and returning home still work.")).view)
        self.crossing_modules = {
            "crossing": machines.view,
            "crossing-profile": self._feature_stack(self.crossing_profile_module.view, self.own_ways_module.view),
            "crossing-ways": self.ways_ledger_module.view,
            "local-displays": self.own_screens_module.view,
            "vm-display": self.display_peer_editor.module.view,
            "desktop-actions": self.local_actions_editor.module.view,
            "desktop-shortcuts": self.shortcut_customiser.module.view,
            "desktop-permissions": self.local_actions_editor.permissions_module.view,
            "return-home": self._home_module().view,
            "mouse-shortcuts": self._mouse_shortcuts_module().view,
            "crossing-guard": self.pointer_module.view,
            "edge-resistance": self.resistance_module.view,
            "fullscreen-hold": full_screen.view,
            "shortcut": self.shortcut_module.view,
            "home-shortcut": self.home_shortcut_module.view,
        }
        if not feature_flags.BEAM_ENABLED:
            for key in ("desktop-actions", "desktop-permissions"):
                self.crossing_modules.pop(key)
        yield from self._mount_crossing_stage(body)
        if not feature_flags.VM_DISPLAY_ENABLED:
            unavailable = widgets.note(tr("VM display crossing is unavailable in this build."))
            widgets.add(self.display_peer_editor.module.body, unavailable.view)

    @objc.python_method
    def _mount_crossing_stage(self, body):
        """The title and the map stay on stage while the deck of crossing settings scrolls below."""
        self.atlas_canvas.on_tool_reset = self._reset_crossing_tool
        header = body.arrangedSubviews()[0]
        self.crossing_page = crossing_page.CrossingPage(self, body)
        yield from self.crossing_page.build(header)
        # Arrange computers sits in the Map section's heading (grouped_crossing_pages), not the page header.
        self.crossing_stage_host = self.crossing_page.stage
        # The deck keeps room to scroll in; the stage gives way first, down to the map's floor.
        deck_room = body.enclosingScrollView().heightAnchor().constraintGreaterThanOrEqualToConstant_(
            crossing_page.DECK_ROOM)
        deck_room.setPriority_(495)
        deck_room.setActive_(True)
        # The page column's width, set on every resize as the Design stage's is.
        self.crossing_stage_width = self.crossing_stage_host.widthAnchor().constraintEqualToConstant_(640)
        self.crossing_stage_width.setPriority_(750)
        self.crossing_stage_width.setActive_(True)


    @objc.python_method
    def _crossing_tool_changed(self, tool):
        if self._selected_screen_locked() and tool != "select":
            self.crossing_tool.value = "select"
            return
        page = getattr(self, "crossing_page", None)
        easy = bool(getattr(self.atlas_canvas, "easy_mode", False))
        if tool in ("draw", "redraw") and getattr(page, "arranging", False) and not easy:
            page.toggle_arrangement()
            return
        if hasattr(self, "edge_canvas"):
            arranging = getattr(page, "arranging", False) and not easy
            enabled = arranging and not getattr(self, "_shortcut_only", False)
            self.atlas_canvas.set_clear_mode(tool == "clear" and arranging)
            self.atlas_canvas.set_reset_mode(tool == "reset" and arranging)
            self.edge_canvas.set_tool(tool)
            self._show_edge_tool_note(tool)
            if getattr(getattr(self, "crossing_page", None), "arranging", False):
                self.atlas_canvas_hint.set(self._arrangement_tool_hint(tool))
            return
        if tool == "clear":
            self.atlas_canvas.set_clear_mode(True)
        elif tool == "reset":
            self.atlas_canvas.set_reset_mode(True)
        elif tool == "draw":
            self._ledger_draw(getattr(self, "_computer_selected", ""))
        else:
            self.atlas_canvas.set_clear_mode(False)

    @objc.python_method
    def _reset_crossing_tool(self):
        if not hasattr(self, "crossing_tool"):
            return
        self.crossing_tool.value = "select"
        self.atlas_canvas.set_clear_mode(False)
        self.atlas_canvas.set_reset_mode(False)
        if hasattr(self, "edge_canvas"):
            self.edge_canvas.set_tool("select")
            self._show_edge_tool_note("select")

    @objc.python_method
    def _clear_painted_zones(self):
        settings = self.settings_store.current()
        machine = self.viewed_machine if self._editing_other() else self.own_id()
        display = getattr(self, "_zone_display_id", "")
        document = self._local_zone_document(settings)
        reset = desk_zones.reset_display(document, machine, display,
            [key for key, _label in self._zone_display_choices(settings, machine)])
        if reset == document:
            return
        self._profile_event(crossing_state.set_zone_document, reset)
        self._refresh_zone_editor()

    @objc.python_method
    def _reset_zones_from_map(self, computer, display):
        settings = self.settings_store.current()
        own = self.own_id()
        if (self._screen_locked(computer, display) or not self.crossing_tool.enabled
                or (computer != own and not profiles.same_ways_on(settings))):
            return
        if profiles.same_ways_on(settings):
            self._atlas_selected(computer)
        self._zone_display_id = display
        self._clear_painted_zones()

    def toggleCrossingExtras_(self, _sender):
        page = getattr(self, "crossing_page", None)
        if page is None:
            return
        page.show_extras(not page.showing_extras)

    def toggleDesignExtras_(self, _sender):
        self._select_page("design")

    @objc.python_method
    def _mount_crossing_header_controls(self):
        row = self.page_heading_rows["crossing"]
        self.pause_row.removeArrangedSubview_(self.pause_button.view)
        self.pause_button.view.removeFromSuperview()
        self.pause_button.set_title(tr("Pause crossing"))
        self.pause_button.view.setAccessibilityLabel_(tr("Pause crossing"))
        self.pause_button.view.widthAnchor().constraintLessThanOrEqualToConstant_(180).setActive_(True)
        row.addArrangedSubview_(self.pause_button.view)

    @objc.python_method
    def _computer_list_items(self):
        settings = self.settings_store.current()
        own = settings.get("machine_id") or self.own_id()
        items = [{"id": own, "name": tr("This Mac"), "entry": None}]
        for entry in peerlist.desktops(settings.get("peers", [])):
            items.append({"id": entry["id"],
                          "name": self._peer_label(settings["peers"], entry["id"]) or tr(peerlist.UNNAMED),
                          "entry": entry})
        return settings, items

    @objc.python_method
    def _show_computer_list(self):
        """The map is the list: a computer is chosen there, by click or from the keyboard, and
        its ways row carries its name, state, Rename and Leave out. With one computer only, the
        page offers this Mac's own screens and pairing instead."""
        if not hasattr(self, "solo_pair_button"):
            return
        settings, items = self._computer_list_items()
        selected = (self.viewed_machine if profiles.same_ways_on(settings)
                    else self.chosen_peer or self.own_id())
        if len(items) == 1:
            self.own_screens_module.view.setHidden_(False)
            self.solo_pair_button.view.setHidden_(False)
            self._reflect_crossing_visibility(False)
            return
        self.own_screens_module.view.setHidden_(True)
        self.solo_pair_button.view.setHidden_(True)
        self._computer_selected = selected
        self._refresh_crossing_tool_visibility()
        self._reflect_crossing_visibility(pages.shortcut_only(settings))

    @objc.python_method
    def _reflect_crossing_visibility(self, shortcut_only=None):
        settings = self.settings_store.current()
        if shortcut_only is None:
            shortcut_only = pages.shortcut_only(settings)
        one_computer = not peerlist.desktops(settings.get("peers", []))
        hide_desktop = shortcut_only
        self._shortcut_only = shortcut_only
        self._show_crossing_mode()
        if hasattr(self, "zone_editor_module"):
            self.zone_editor_module.view.setHidden_(shortcut_only)
        if hasattr(self, "edge_editor"):
            self.edge_editor.setHidden_(hide_desktop)
        if hasattr(self, "pause_button"):
            self.pause_button.view.setHidden_(hide_desktop or not self.controller.crossing.armed)
        if hasattr(self, "atlas_canvas"):
            self.atlas_canvas.setHidden_(hide_desktop)
            self.crossing_tool.view.setHidden_(hide_desktop)
            self.atlas_legend.setHidden_(hide_desktop)
            self.atlas_canvas_hint.view.setHidden_(hide_desktop)
            self.identify_screens_button.view.setHidden_(hide_desktop)
            if hasattr(self, "fit_map_button"):
                self.fit_map_button.view.setHidden_(hide_desktop)
            if hasattr(self, "match_real_sizes_button"):
                self.match_real_sizes_button.view.setHidden_(hide_desktop)
            self.zone_job_choice.view.setHidden_(hide_desktop)
            self._refresh_crossing_tool_visibility(hide_desktop)
        page = getattr(self, "crossing_page", None)
        if page is not None:
            # With no map to show, the frame and its caption go too, not an empty strip.
            page.frame.setHidden_(hide_desktop)
            page.caption.setHidden_(hide_desktop)
        for key in ("crossing-ways", "local-displays", "edge-resistance", "crossing-guard"):
            hide_control = shortcut_only or (one_computer and key not in ("local-displays", "crossing-ways"))
            view = getattr(self, "crossing_modules", {}).get(key)
            if view is not None:
                view.setHidden_(hide_control)
            if key == "crossing-ways" and page is not None:
                # The selected machine's ways are the section's own controls, not one module.
                hide_ledger = hide_control or not getattr(self, "_other_ways_open", False)
                if hasattr(page, "other_ways_box"):
                    page.other_ways_box.setHidden_(hide_ledger)
                self.crossing_ledger.setHidden_(hide_ledger)
                self.ways_explained.setHidden_(hide_control)
        if page is not None:
            page.refresh()
            self._fit_crossing_stage()

    @objc.python_method
    def _refresh_crossing_tool_visibility(self, hidden=False):
        if not hasattr(self, "crossing_tool"):
            return
        _value, draw_cell, draw_words = next(row for row in self.crossing_tool.cells if row[0] == "draw")
        title = tr("Draw it")
        if draw_words.text != title:
            draw_words.set(text=title)
            draw_cell.setAccessibilityLabel_(title)
        if hasattr(self, "crossing_tool"):
            locked = self._selected_screen_locked()
            editable = not locked and not self._editing_other() and self.crossing_tool.enabled
            zones = self.edge_canvas.document["zones"]
            has_zones = any(zone["computer"] == self.edge_canvas.computer
                            and zone["display"] in (None, self.edge_canvas.display)
                            for zone in zones)
            for tool in ("clear", "reset", "draw"):
                self.crossing_tool.set_choice_enabled(tool, editable)
            self.crossing_tool.set_choice_enabled("redraw", editable and has_zones)
            self.edge_canvas.locked = locked
            self.edge_canvas.place_padlocks()

    @objc.python_method
    def _screen_locked(self, computer, display):
        return profiles.screen_locked(self.settings_store.current(), computer, display)

    @objc.python_method
    def _selected_screen_locked(self):
        canvas = getattr(self, "edge_canvas", None)
        return canvas is not None and self._screen_locked(canvas.computer, canvas.display)

    @objc.python_method
    def _toggle_screen_lock(self, computer, display):
        """A screen tile's padlock: lock or unlock that one screen in the active profile."""
        locked = not self._screen_locked(computer, display)
        outcome = self._profile_event(crossing_state.set_screen_lock, computer, display, locked)
        if outcome is None or not outcome.get("accepted", True):
            return
        canvas = getattr(self, "edge_canvas", None)
        if locked and canvas is not None and (computer, display) == (canvas.computer, canvas.display):
            self._reset_crossing_tool()
        self._refresh_crossing_tool_visibility()
        self._show_machines()
        if hasattr(self, "atlas_canvas"):
            self.atlas_canvas.setNeedsDisplay_(True)

    @objc.python_method
    def _show_crossing_mode(self):
        if not hasattr(self, "crossing_mode_choice"):
            return
        settings = self.settings_store.current()
        enabled = pages.crossing_mode_visible(settings)
        shortcut_only = pages.shortcut_only(settings)
        self.crossing_mode_choice.value = profiles.runtime_mode(settings)
        self.crossing_mode_choice.view.setHidden_(not enabled)
        self.crossing_mode_field.setHidden_(not enabled)
        jobs = pages.local_zone_job_kinds(self._local_zone_document(settings), self.own_id())
        extras = []
        if "wrap" in jobs:
            extras.append(tr("Wrap zones on this Mac remain active"))
        if jobs.intersection(("desktop", "next", "previous")):
            extras.append(tr("Desktop zones on this Mac remain active"))
        self.shortcut_mode_note.set(" · ".join(extras) if extras else tr("No screen-edge zones are active"))
        self.shortcut_mode_note.view.setHidden_(not shortcut_only)

    @objc.python_method
    def _set_crossing_mode(self, mode):
        if not profiles.same_ways_on(self.settings_store.current()):
            return
        target = pages.design_target_for_mode(mode, getattr(self, "_design_target", (None, None)))
        if target != getattr(self, "_design_target", (None, None)):
            self.design_target_select.value = "default"
            self._design_target_changed("default")
        self._profile_event(crossing_state.set_crossing_mode, mode)

    @objc.python_method
    def _zone_notch_display_changed(self, display):
        self._zone_display_id = display
        self._refresh_zone_editor()

    @objc.python_method
    def _design_controls(self, body):
        self.saved_designs_button = widgets.Button(tr("Saved designs…"), self, "openDesignLibrary:", scale="small")
        self.previews = previews.PreviewLoop(self.controller, body)
        self.tile_hover = previews.TileHover(self.previews)
        self.effect_stills = []
        self._stills = None
        # A bundle missing the effects' modules still gets a working Design page, with today's
        # styles and colours only; the overlay logs the failure and today's glow draws everything.
        self.effects_ready = pages.effects_load_error() is None
        self._look = None
        self._place_chosen = False
        yield
        self.style_module = yield from self._edge_module()
        self.on_screen_module = self._on_screen_module()
        self.trackpad_module = self._trackpad_module()
        yield
        self.follow_module = widgets.Module()
        self.follow_module.add(widgets.eyebrow(tr("Match design with")))
        self.follow_host = widgets.stack(spacing=0)
        self.follow_module.add(self.follow_host)
        self.follow_note = widgets.note()
        self.follow_module.add(self.follow_note.view)
        self._refresh_design_follow()

    @objc.python_method
    def _app_beam_page(self, body):
        from app_beam_page import AppBeamPage
        self.app_beam_page = AppBeamPage(self.settings_store.current,
            getattr(self.controller, 'app_beam_feature', None))
        settings_ledger.hold(widgets.add(body, self.app_beam_page.view))

    @objc.python_method
    def _audio_page(self, body):
        if feature_flags.AUDIO_FOLLOW_ENABLED:
            from audio_page import AudioPage
            yield
            self.audio_page = yield from AudioPage.prepare(
                self.settings_store.current, self._save_audio_follow, service=self.controller.audio_service,
                open_computers=lambda: self._select_page("computers"))
            self.audio_page.leave_paired_playback = lambda peer: (
                setup.leave_paired_playback(peer)
                if (setup := getattr(self.controller, "paired_setup", None)) is not None else None)
            self.audio_page.review_paired_playback = lambda peer: (
                setup.review_paired_playback(peer)
                if (setup := getattr(self.controller, "paired_setup", None)) is not None else None)
            settings_ledger.hold(widgets.add(body, self.audio_page.view))
        else:
            unavailable = widgets.Module()
            unavailable.add(widgets.Label(tr("Unavailable in this version"), theme.TYPE["body"], 600).view)
            unavailable.add(widgets.note(tr("Audio sharing is unavailable on this Mac. No audio is captured or sent.")).view)
            settings_ledger.hold(widgets.add(body, unavailable.view))

    @objc.python_method
    def _save_audio_follow(self, raw):
        result = self.settings_store.set_audio_follow(raw)
        setup = getattr(self.controller, "paired_setup", None)
        if setup:
            setup.audio_targets(result)
        self.controller.audio_settings_changed()
        return result

    @objc.python_method
    def _mount_design_page(self, body):
        self.design_studio = True
        self.design_top_bar = self.style_for_select.view
        self.design_stage_host = widgets.stack(spacing=0)
        self.design_preview_stage = self.design_preview_details
        choices, self._design_target_map = self._design_target_choices()
        self._design_target = (None, None)
        from design_studio import TargetChoice
        self.design_target_select = TargetChoice(choices, on_change=self._design_target_changed)
        self.design_target_select.value = "default"
        self.design_custom_switch = widgets.Switch(tr("Custom design for this crossing"),
                                                   self._custom_design_changed)
        self.design_reset_button = widgets.Button(tr("Use default design for this crossing"), self, "resetCrossingDesign:", scale="small")
        self.design_custom_row = widgets.stack(spacing=8)
        widgets.add(self.design_custom_row, self.design_custom_switch.view)
        self.design_custom_row.setHidden_(True)
        self.design_target_header = widgets.stack(spacing=4)
        widgets.add(self.design_target_header, widgets.Label(tr("Design applies to"), theme.TYPE["note"], 600).view)
        widgets.add(self.design_target_header, self.design_target_select.view)
        widgets.add(self.design_target_header, self.design_reset_button.view, full_width=False)
        self.design_preview_details.insertArrangedSubview_atIndex_(self.design_target_header, 0)
        self.design_inspector.removeArrangedSubview_(self.design_preview_details)
        self.design_preview_details.removeFromSuperview()
        widgets.add(self.design_browse, self.style_for_select.view)
        widgets.add(self.design_browse, self.design_preview_details)
        self.design_preview_details.widthAnchor().constraintEqualToAnchor_(
            self.design_browse.widthAnchor()).setActive_(True)
        widgets.add(self.design_browse, self.design_custom_row)
        widgets.add(body, self.style_module.view)
        self.design_preview_details.removeArrangedSubview_(self.shake_animation.view)
        self.shake_animation.view.removeFromSuperview()
        libraries = self.design_library
        # Crossing's shake link scrolls the moment bar away, so the menu names its moment itself.
        hidden = self.shake_animation.view.isHidden()
        self.shake_animation.view.setHidden_(False)
        self.shake_animation.view.setAlphaValue_(1.0)
        self.shake_animation_row = widgets.stack(spacing=6)
        widgets.add(self.shake_animation_row, self.shake_animation.view, full_width=False)
        self.shake_animation_row.setHidden_(hidden)
        widgets.add(libraries, self.shake_animation_row)
        self.saved_designs_row = widgets.stack(spacing=0)
        self.saved_designs_row.setIdentifier_("saved-designs-row")
        widgets.add(self.saved_designs_row, self.saved_designs_button.view, full_width=False)
        self.design_library_host = widgets.stack(spacing=12)
        widgets.add(self.saved_designs_row, self.design_library_host)
        self.design_same_switch = self._make_same_switch("design", tr("Share this design across computers"))
        self.design_same_marker = self._same_marker("design")
        self._appearance_module(design=True)
        self.design_catalogue_restore = None
        self.design_showing_extras = False
        self._refresh_design_target_header("default")
        self._update_design_override_enabled()

    @objc.python_method
    def _close_design_catalogue(self):
        # Kept for callers that cancel an audition when a page or trigger changes.
        self.glow_style_select.cancel()
        self.switch_style_select.cancel()

    @objc.python_method
    def _design_target_choices(self):
        return pages.design_target_choices(self.settings_store.current(), hide=self.controller.cfg.hide_addresses)

    @objc.python_method
    def _refresh_design_targets(self):
        """Keeps the selector in step with the machines and ways the Crossing page has now (the Qt
        window does the same in `_refresh_design_targets`): a way set, moved or removed there, or a
        machine added or forgotten, must not leave a stale choice that saves an override no
        crossing matches. A target that has gone falls back to the default."""
        if "design" not in self.pages:
            return
        choices, targets = self._design_target_choices()
        if choices == self.design_target_select.choices:
            return
        selected = self.design_target_select.value
        self._design_target_map = targets
        self._rebuild_design_target_select(choices)
        if selected in targets:
            self.design_target_select.value = selected
            self._refresh_design_target_header(selected)
            return
        self.design_target_select.value = "default"
        self._design_target_changed("default")

    @objc.python_method
    def _rebuild_design_target_select(self, choices):
        self.design_target_select.set_choices(choices)

    @objc.python_method
    def _design_target_changed(self, value):
        self._flush()
        self._design_target = self._design_target_map.get(value, (None, None))
        self._refresh_design_target_header(value)
        self._load_design_selection()
        self._update_design_override_enabled()

    @objc.python_method
    def _refresh_design_target_header(self, value):
        custom = self._design_target[0] is not None
        for view, hidden in ((self.design_custom_row, not custom),
                             (self.design_target_header, self.style_for_select.value != "crossing")):
            if view.isHidden() != hidden:
                view.setHidden_(hidden)
        from core import crossing_designs
        raw = self.settings_store.current().get("crossing", {})
        overridden = custom and crossing_designs.overridden(raw.get("crossing_designs"), *self._design_target)
        if self.design_reset_button.view.isHidden() == bool(overridden):
            self.design_reset_button.view.setHidden_(not overridden)
        if value == "default":
            chip = tr("All crossings without a custom design")
        else:
            _peer, way = self._design_target
            if way.startswith("edge:"):
                chip = tr("For {place} edge only").format(
                    place=tr(core_ways.EDGE_NAMES.get(way.split(":", 1)[1], "right")))
            elif way.startswith("part:"):
                _kind, side, part = way.split(":", 2)
                chip = tr("For {place} edge, {part} only").format(
                    place=tr(core_ways.EDGE_NAMES.get(side, side)), part=tr(part))
            elif way.startswith("corner:"):
                chip = tr("For {place} only").format(
                    place=tr(core_ways.CORNER_NAMES.get(way.split(":", 1)[1], way)))
            else:
                chip = tr("For the notch only")
        self.design_target_select.view.setAccessibilityHelp_(chip)
        if custom:
            self.design_custom_switch.value = overridden

    @objc.python_method
    def _design_moment_changed(self, value):
        self._close_design_catalogue()
        target = pages.design_target_for_mode(value, getattr(self, "_design_target", (None, None)))
        if target != getattr(self, "_design_target", (None, None)):
            self.design_target_select.value = "default"
            self._design_target_changed("default")
        # Re-hiding a view that is already hidden makes the stack stretch the moments row.
        if value != "crossing" and not self.design_custom_row.isHidden():
            self.design_custom_row.setHidden_(True)
        if self.design_target_header.isHidden() != (value != "crossing"):
            self.design_target_header.setHidden_(value != "crossing")
        self._reflect()

    @objc.python_method
    def _load_design_selection(self):
        from core import crossing_designs

        raw = self.settings_store.current().get("crossing", {})
        default = {key: raw.get(key) for key in crossing_designs.OVERRIDE_KEYS}
        values = crossing_designs.resolve(default, raw.get("crossing_designs"),
                                          *(self._design_target or (None, None)))
        self.glow_style_select.value = values.get("glow_style") or "glow"
        self.glow_colour_select.value = values.get("glow_colour") or "signal"
        self.custom_colour_editor.load(self.glow_colour_select.value)
        self._colour_sources["crossing"] = "named" if self.glow_colour_select.value in self.glow_colour_select.grid_cells else "custom"
        self._colour_drafts.pop("crossing", None)
        self.length_select.set_numeric(values.get("effect_pace") or 1.0)
        self.size_select.set_numeric(values.get("effect_size_fraction") or 0.045)
        self._refresh_design_readouts()
        self._reflect()

    def _custom_design_changed(self, enabled):
        if self._design_target is None:
            return
        if not enabled:
            self.resetCrossingDesign_(None)
        else:
            self._update_design_override_enabled()
            self._changed()

    @objc.python_method
    def _update_design_override_enabled(self):
        enabled = self._design_target is None or self._design_target[0] is None or self.design_custom_switch.value
        locked = getattr(self, "_design_locked", False)
        # A style picked for one crossing makes that crossing custom (_style_picked), as on Qt, so
        # the catalogue never sits dimmed and deaf while a crossing is selected.
        self.glow_style_select.set_enabled(not locked)
        for control in (self.glow_colour_select, self.custom_colour_editor,
                        self.length_select, self.size_select):
            control.set_enabled(enabled and not locked)
        if hasattr(self, "depth_handle"):
            self.depth_handle.setEnabled_(self.size_select.slider.isEnabled())
        self._refresh_colour_role()

    def resetCrossingDesign_(self, _sender):
        if self._design_target is None:
            return
        self._flush()
        from core import crossing_designs
        cfg = self.controller.cfg
        raw = config_to_raw(cfg)
        before = self._mac_values(raw)
        before_states = self._same_group_states(cfg)
        crossing = raw["crossing"]
        crossing["crossing_designs"] = crossing_designs.without_override(
            crossing.get("crossing_designs"), *self._design_target)
        after = self._mac_values(raw)
        # Stamped and sent like any other Design edit, or peers keep playing the reset design.
        held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
        stamps, stamp = settings_sync.stamp_changes(held, before, after, self.own_id(),
                                                    floor=max(cfg.same_set_at, cfg.design_set_at))
        raw["same_stamps"] = settings_sync.stored_stamps(stamps)
        raw["design_set_at"] = settings_sync.next_stamp(max(cfg.design_set_at, cfg.same_set_at), time.time())
        raw["design_by"] = self.own_id()
        if cfg.same_on_both and settings_sync.changed(before, after, cfg.same_groups):
            raw["same_set_at"] = max(raw["design_set_at"], stamp or 0)
            raw["same_by"] = self.own_id()
        try:
            saved = self.settings_store.save(raw)
        except (SettingsError, OSError, ValueError):
            return
        self.controller.apply_settings(saved)
        self._send_same()
        self._offer_same_undo(before_states, before, after)
        self.design_custom_switch.value = False
        self._refresh_design_target_header(self.design_target_select.value)
        self._load_design_selection()
        self._update_design_override_enabled()

    def openDesignLibrary_(self, _sender):
        from core.design_library_flow import Flow
        from core import design_presets
        from design_library import LibrarySheet

        def commit(values):
            cfg = self.controller.cfg
            raw = config_to_raw(cfg)
            before = self._mac_values(raw)
            before_states = self._same_group_states(cfg)
            raw = self._apply_mac(raw, {key: values[key] for key in design_presets.SETTING_KEYS})
            after = self._mac_values(raw)
            held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
            stamps, stamp = settings_sync.stamp_changes(held, before, after, self.own_id(),
                                                       floor=max(cfg.same_set_at, cfg.design_set_at))
            raw["same_stamps"] = settings_sync.stored_stamps(stamps)
            raw["design_set_at"] = settings_sync.next_stamp(max(cfg.same_set_at, cfg.design_set_at), time.time())
            raw["design_by"] = self.own_id()
            if cfg.same_on_both and settings_sync.changed(before, after, cfg.same_groups):
                raw["same_set_at"] = max(raw["design_set_at"], stamp or 0)
                raw["same_by"] = self.own_id()
            try:
                saved = self.settings_store.save(raw)
            except (SettingsError, OSError, ValueError):
                return False
            self.controller.apply_settings(saved)
            self._load_shared(config_to_raw(saved))
            self._send_same()
            self._offer_same_undo(before_states, before, after)
            self._refresh_design_follow()
            return True

        ready = self.effects_ready and getattr(self, "design_overlay_ready", lambda: False)()
        capability = (tr("Design effects work on this Mac. Animation and reduced-motion settings still apply. "
                         "Custom-colour artwork cannot appear across this Mac's screens.")
                      if ready else tr("This Mac cannot show design effects. You can still save and import designs."))
        try:
            if not hasattr(self, "_design_library_flow"):
                self._design_library_flow = Flow(self.settings_store.path.with_name("designs"),
                    lambda: self._mac_values(config_to_raw(self.controller.cfg)), commit,
                    lambda: bool(self.controller.cfg.design_follow_peer) and not settings_sync.group_on(self.controller.cfg, "design"),
                    effects_overlay.palette)
            if not hasattr(self, "_design_library_sheet"):
                self._design_library_sheet = LibrarySheet.alloc().initWithHost_flow_capability_embedded_(
                    self, self._design_library_flow, capability, True)
                widgets.add(self.design_library_host, self._design_library_sheet.body)
            self._design_library_sheet.refresh()
            self.design_library_host.setHidden_(False)
            self.window.key_loop_pending = True
            self.window.contentView().layoutSubtreeIfNeeded()
            self.design_library_host.scrollRectToVisible_(self.design_library_host.bounds())
            if getattr(self.window, "keyboard_navigation", False):
                self.window.prepare_key_loop()
                self.window.makeFirstResponder_(self._design_library_sheet.choice)
        except (OSError, ValueError) as error:
            self._say(tr(str(error)), "fault")

    @objc.python_method
    def _design_peer_caps(self):
        book = self.controller.book
        desktops = {entry.get("id") for entry in peerlist.desktops(book.read())} if book is not None else set()
        caps = {peer: link.caps for peer, link in list(self.controller._peers_up.items()) if peer in desktops and link.live()}
        if self.windows_input is not None:
            server = self.windows_input.server
            for peer in server.links():
                if protocol.id_text(peer) not in desktops:
                    continue
                known = server.caps_of(peer)
                if known is not None:
                    caps[protocol.id_text(peer)] = known
        return caps

    @objc.python_method
    def _refresh_design_follow(self):
        if not hasattr(self, "follow_host"):
            return
        peers = peerlist.desktops(self.settings_store.current()["peers"])
        labels = peerlist.labels(peers, hide=self.controller.cfg.hide_addresses)
        choices = [("", tr("None (use this computer’s design)"))]
        caps = self._design_peer_caps()
        rows = settings_sync.follow_rows(peers, caps, self._design_states, self.controller.cfg.design_follow_peer)
        unsupported = {entry["id"]: why_not for entry, why_not in rows if why_not is not None}
        for entry, why_not in rows:
            title = labels.get(entry.get("token", "")) or tr("Computer")
            if why_not == settings_sync.NEEDS_DESIGN_SYNC:
                title += f" — {tr(why_not)}"
            choices.append((entry["id"], title))
        menu_key = (tuple(choices), tuple(sorted(unsupported.items())))
        if menu_key != getattr(self, "_follow_menu_key", None):
            for view in self.follow_host.arrangedSubviews():
                self.follow_host.removeArrangedSubview_(view)
                view.removeFromSuperview()
            self.follow_select = widgets.MenuChoice(choices, on_change=self._set_design_follow,
                                                    label=tr("Match design with"), width=760)
            for value, cell in self.follow_select.items:
                cell.setEnabled_(value not in unsupported)
                cell.setToolTip_(tr(unsupported[value]) if value in unsupported else cell.title())
            widgets.add(self.follow_host, self.follow_select.view)
            self._follow_menu_key = menu_key
        if self.follow_select.value != self.controller.cfg.design_follow_peer:
            self.follow_select.value = self.controller.cfg.design_follow_peer
        peer = self.controller.cfg.design_follow_peer
        entry = next((item for item in peers if item.get("id") == peer), {}) if peer else {}
        name = labels.get(entry.get("token", "")) or tr("that computer")
        if peer:
            if settings_sync.group_on(self.controller.cfg, "design"):
                note = tr("Matching {name}, paused while Same on all computers is on.").format(name=name)
            elif peer not in caps:
                note = tr("Keeping the last design received from {name} until it reconnects.").format(name=name)
            else:
                note = ""
        else:
            note = settings_sync.follow_note(rows) or tr("None: this Mac keeps its own Design.")
        self.follow_note.set(note)
        self.follow_note.view.setHidden_(not note)
        self._lock_followed_design(settings_sync.follow_lock(peer, settings_sync.group_on(self.controller.cfg, "design"), peers), name)

    @objc.python_method
    def _set_design_follow(self, peer):
        raw = config_to_raw(self.controller.cfg)
        raw["design_follow_peer"] = peer or ""
        if not peer:
            raw["design_set_at"] = settings_sync.next_stamp(raw["design_set_at"], time.time())
            raw["design_by"] = self.own_id()
        try:
            cfg = self.settings_store.save(raw)
        except (SettingsError, TypeError, ValueError):
            self.logger.exception("could not save Match design with")
            return
        self.controller.apply_settings(cfg)
        self._followed_version = None
        if not peer:
            self._design_path = [self.own_id()]
            self._send_same()
        self._refresh_design_follow()
        self._apply_followed_design(force=True)

    @objc.python_method
    def _appearance_module(self, design=False):
        """The settings window's own palette. Last on the page: it is chosen once, and the modules
        above are what the page is for."""
        module = widgets.Module()
        if not design:
            module.add(widgets.eyebrow(tr("Appearance")))
            module.add(self._own_note())
        selector = widgets.Segmented(
            [("system", tr("System")), ("light", trc("appearance", "Light")), ("dark", tr("Dark"))], on_change=self._appearance_chosen
        )
        if design:
            self.design_appearance_select = selector
        else:
            self.appearance_select = selector
        if design:
            width = math.ceil(max(widgets.attributed(title, theme.TYPE["small"], 600).size().width
                                  for _value, title in selector.choices) + 24) * 3 + 4
            selector.set_cap(width)
            selector.view.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
            selector.view.heightAnchor().constraintEqualToConstant_(32).setActive_(True)
            widgets.add(module.body, selector.view, full_width=False)
        else:
            selector.set_cap(252)
            module.add(widgets.field_row(tr("Appearance"), selector.view, compact=True)[0])
        module.add(widgets.note(tr("System follows your Mac's light or dark setting.")).view)
        if not design:
            self.zoom_select = widgets.MenuChoice(
                [(level, f"{round(level * 100)}%") for level in ui_zoom.LEVELS],
                on_change=self._set_zoom, label=tr("Settings text and controls size"), width=120)
            self.zoom_select.value = self._ui_zoom
            module.add(widgets.field_row(tr("Settings text and controls size"), self.zoom_select.view, compact=True)[0])
            module.add(widgets.note(tr("Makes everything in this window larger or smaller. The window grows to fit, up to the size of your screen.")).view)
            self.ui_font_select = widgets.MenuChoice([
                ("default", tr("Beamer (Vernier)")),
                ("system", tr("System font")),
                ("readable", tr("High legibility")),
            ], on_change=self._set_ui_font, label=tr("Interface font"), width=160, fit_text=True)
            self.ui_font_select.value = getattr(self, "_ui_font", ui_font.DEFAULT)
            module.add(widgets.field_row(tr("Interface font"), self.ui_font_select.view, compact=True)[0])
        return module

    @objc.python_method
    def _appearance_chosen(self, value=None):
        # At once, not after _changed's pause for the settings to settle: the choice is the change.
        selectors = [getattr(self, attr, None) for attr in ("appearance_select", "design_appearance_select")]
        value = value or next((selector.value for selector in selectors if selector is not None), "system")
        self._appearance_choice = value
        for selector in selectors:
            if selector is not None:
                selector.value = value
        self._apply_appearance(value)
        self._changed(reflect=False)

    @objc.python_method
    def _apply_appearance(self, choice=None):
        """Brings the window to the palette the appearance setting and the Mac ask for, cross-faded
        while it is on screen. Called for the setting and whenever the Mac switches."""
        selector = self._loaded_appearance_selector()
        choice = choice or (selector.value if selector is not None else None) or self._appearance_choice
        dark = theme.wants_dark(choice, theme.system_dark())
        if dark == theme.is_dark():
            return
        started = time.perf_counter()
        content = self.window.contentView()
        motion.cross_fade(content)
        self.page_deck.finish_entering()
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        theme.set_dark(dark)
        self.window.setAppearance_(theme.appearance_named(dark))
        theme.repaint(content, visible_only=True)
        Quartz.CATransaction.commit()
        repainted = time.perf_counter()
        if self.previews is not None:
            # The renderers take the palette as they draw, which a held still does not do again.
            self.previews.repaint()
        for still in getattr(self, "effect_stills", ()):
            still.setNeedsDisplay_(True)
        finished = time.perf_counter()
        self.logger.info("theme timing dark=%s total_ms=%.1f repaint_ms=%.1f previews_ms=%.1f",
                         dark, (finished - started) * 1000, (repainted - started) * 1000,
                         (finished - repainted) * 1000)

    @objc.python_method
    def _loaded_appearance_selector(self):
        if "app" in self.pages:
            return self.appearance_select
        if "design" in self.pages:
            return self.design_appearance_select
        return None

    @objc.python_method
    def _keyboard_page(self, body):
        input_mode = self._input_mode_module()
        yield
        input_sources = self._input_sources_module()
        yield
        key_routes = self._key_routes_module()
        yield
        route_sources = self._key_route_sources_module()
        yield
        modifier = self._modifier_module()
        ignored = self._ignored_module()
        self.keyboard_sync_box = widgets.Switch(
            tr("Synchronise keyboard layouts"), on_change=self._changed)
        self.keyboard_sync_note = widgets.note(tr(
            "When controlling Windows, tap Fn or press Alt+Shift to switch between Russian and English."
        ))
        input_sources.add(self.keyboard_sync_box.view)
        input_sources.add(self.keyboard_sync_note.view)
        yield
        speed = self._speed_module()
        yield
        idle_pointer = widgets.Module()
        self.pointer_box = widgets.Switch(tr("Hide this pointer when idle"),
                                          on_change=self._set_hide_idle_pointer)
        self.pointer_box.value = self.controller.cfg.hide_idle_pointer
        self.pointer_note = widgets.note(tr(
            "It stays hidden after you return until you move this Mac’s mouse or trackpad."
        ))
        idle_pointer.add(self.pointer_box.view)
        idle_pointer.add(self.pointer_note.view)
        self.shared_pointer_box = widgets.Switch(
            tr("Let paired computers share control"), on_change=self._changed)
        self.shared_pointer_note = widgets.note(tr(
            "Use any paired keyboard or mouse on the computer with the pointer."
        ))
        input_sources.add(self.shared_pointer_box.view)
        input_sources.add(self.shared_pointer_note.view)
        yield
        self.media_receive = widgets.Switch(tr("Let other computers send media keys here"),
                                            on_change=self._media_receive_changed)
        self.media_keys_module = widgets.Module()
        self.media_keys_module.add(self.media_receive.view)
        yield
        self.feature_modules.update({
            "input-mode": input_mode.view,
            "input-sources": input_sources.view,
            "key-routes": key_routes.view,
            "key-source": route_sources.view,
            "modifiers": modifier.view,
            "local-keys": ignored.view,
            "pointer-feel": speed.view,
            "idle-pointer": idle_pointer.view,
        })

    @objc.python_method
    def _input_mode_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Input to send"), theme.TYPE["body"], 600).view, "keyboard-input-mode"))
        self.input_mode_select = widgets.Segmented(
            [("both", tr("Keyboard and mouse")), ("keyboard", tr("Keyboard only")),
             ("mouse", tr("Mouse only"))], on_change=self._changed
        )
        self.input_mode_select.view.setAccessibilityLabel_(tr("Input to send"))
        module.add(self.input_mode_select.view)
        module.add(feature_details.disclosure(N_("Input sending details"),
            widgets.note(tr("Choose the destination, then use Send input or your shortcut.")).view,
            widgets.note(tr("You can still use local devices. Moving the mouse here keeps the keyboard source.")).view))
        return module

    @objc.python_method
    def _input_sources_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Sources on this Mac"), theme.TYPE["body"], 600).view, "keyboard-input-sources"))
        self.independent_sources_switch = widgets.Switch(
            tr("Receive keyboard and mouse from separate computers"), on_change=self._input_sources_changed)
        module.add(self.independent_sources_switch.view)
        self.source_choices = {}
        for category, title in (("keyboard", tr("Keyboard source")), ("pointer", tr("Mouse source"))):
            module.add(widgets.Label(title, theme.TYPE["body"]).view)
            menu = widgets.MenuChoice(input_sources.choices([], [], local_label=tr("This Mac")),
                                      on_change=self._changed)
            menu.popup.setAccessibilityLabel_(title)
            self.source_choices[category] = menu
            module.add(menu.view, full_width=False)
        module.add(feature_details.disclosure(N_("Choose input sources"),
            widgets.note(tr("Choose Keyboard only or Mouse only on each sending computer.")).view,
            widgets.note(tr("Automatic accepts an available source. Changing the source ends sharing for that device.")).view))
        return module

    @objc.python_method
    def _refresh_input_sources(self, raw=None):
        if not hasattr(self, "source_choices"):
            return
        raw = raw if raw is not None else config_to_raw(self.controller.cfg)
        selected = [raw.get("keyboard_source", ""), raw.get("pointer_source", "")]
        peers = self.settings_store.current()["peers"]
        choices = input_sources.choices(peers, selected, local_label=tr("This Mac"),
                                        hide=self.controller.cfg.hide_addresses)
        for category, menu in self.source_choices.items():
            menu.set_choices(choices)
            menu.value = raw.get(f"{category}_source", "")
            menu.popup.setEnabled_(self.independent_sources_switch.value)

    @objc.python_method
    def _input_sources_changed(self, *_ignored):
        for menu in self.source_choices.values():
            menu.popup.setEnabled_(self.independent_sources_switch.value)
        self._changed()

    @objc.python_method
    def _key_routes_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Keys to another computer"), theme.TYPE["body"], 600).view, "keyboard-key-routes"))
        self.route_media_target = widgets.MenuChoice([("local", tr("This computer"))],
            on_change=lambda *_: self._key_route_target_changed("media"))
        self.route_key = widgets.MenuChoice([(key, tr(title)) for key, title in key_routes.KEY_CHOICES],
            on_change=lambda *_: self._refresh_key_routes())
        self.route_key.value = "f8"
        self.route_custom_target = widgets.MenuChoice([("", tr("Follow keyboard"))],
            on_change=lambda *_: self._key_route_target_changed("custom"))
        for title, menu in ((tr("Media keys go to"), self.route_media_target),
                            (tr("Advanced key"), self.route_key),
                            (tr("Send this key to"), self.route_custom_target)):
            menu.popup.setAccessibilityLabel_(title)
            module.add(widgets.field_row(title, menu.view)[0])
        self.route_summary = widgets.note("")
        module.add(self.route_summary.view)
        self.route_status = widgets.note("")
        module.add(self.route_status.view)
        module.add(widgets.note(tr("Without a connection or permission, the key works here. Mouse only keeps media and brightness keys here.")).view)
        return module

    @objc.python_method
    def _key_route_sources_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Allow routed keys here"), theme.TYPE["body"], 600).view, "keyboard-key-route-sources"))
        self.route_source = widgets.MenuChoice([("", tr("Choose a paired computer"))],
            on_change=lambda *_: self._refresh_key_routes())
        self.route_source.popup.setAccessibilityLabel_(tr("Allow routed keys from"))
        module.add(widgets.field_row(tr("From computer"), self.route_source.view)[0])
        self.route_media_allow = widgets.Switch(tr("Allow media keys"),
            on_change=lambda *_: self._key_route_source_changed("media"))
        module.add(self.route_media_allow.view)
        self.route_receive_key = widgets.MenuChoice([(key, tr(title)) for key, title in key_routes.KEY_CHOICES],
            on_change=lambda *_: self._refresh_key_routes())
        self.route_receive_key.value = "f8"
        self.route_receive_key.popup.setAccessibilityLabel_(tr("Advanced key to allow"))
        module.add(widgets.field_row(tr("Advanced key"), self.route_receive_key.view)[0])
        self.route_custom_allow = widgets.Switch(tr("Allow this key"),
            on_change=lambda *_: self._key_route_source_changed("custom"))
        module.add(self.route_custom_allow.view)
        module.add(widgets.note(tr("Only keys allowed here can arrive from the chosen computer.")).view)
        return module

    @objc.python_method
    def _refresh_key_routes(self, raw=None):
        if not hasattr(self, "route_media_allow"):
            return
        raw = raw if raw is not None else config_to_raw(self.controller.cfg)
        routes, sources = raw.get("key_routes", {}), raw.get("key_route_sources", {})
        saved = self.settings_store.current()["peers"]
        peers = {entry["id"]: (self._peer_label(saved, entry["id"]) if self.controller.cfg.hide_addresses
                               else entry.get("name")) or tr("Computer")
                 for entry in peerlist.desktops(saved)
                 if protocol.read_id(entry.get("id")) is not None}
        held = set(routes.values()) | {source for values in sources.values() for source in values}
        self._media_peers = tuple(peers)
        for peer in sorted(held - peers.keys()):
            peers[peer] = tr("Unavailable computer")
        self._key_route_peer_names = peers
        choices = [("", tr("Follow keyboard")), *peers.items()]
        policy = raw.get("crossing", {}).get("media_policy", "local")
        media_choices, media_target = key_routes.media_choices(policy, raw.get("media_route_mode", ""), routes, peers)
        setup = getattr(self.controller, "paired_setup", None)
        granted = setup.queue.active_grants("media_receive") if setup else ()
        self.media_receive.value = bool(granted) or media_key_policy.permits_receive(policy)
        if hasattr(self, "media_receive_note"):
            self.media_receive_note.set(key_routes.receive_note(policy, raw.get("media_route_mode", ""), sources, granted))
        self.route_media_target.set_choices(media_choices)
        self.route_media_target.value = media_target
        self.route_custom_target.set_choices(choices)
        self.route_custom_target.value = routes.get(self.route_key.value, "")
        self.route_source.set_choices([("", tr("Choose a paired computer")), *peers.items()])
        source = self.route_source.value
        self.route_media_allow.value = bool(source and (source in granted or any(
            source in sources.get(key, ()) for key in key_routes.MEDIA_KEYS)))
        self.route_custom_allow.value = bool(source and source in sources.get(self.route_receive_key.value, ()))
        self.route_media_allow.set_enabled(bool(source))
        self.route_custom_allow.set_enabled(bool(source))
        labels = dict(key_routes.KEY_CHOICES)
        custom = [tr("{key} to {machine}").format(key=tr(labels[key]), machine=peers.get(target, tr("Unavailable computer")))
                  for key, target in routes.items() if key not in key_routes.MEDIA_KEYS]
        self.route_summary.set(tr("Individual keys: {routes}").format(routes=", ".join(custom))
                               if custom else tr("Other keys follow the keyboard unless you choose a destination."))
        self._refresh_key_route_status()

    @objc.python_method
    def _refresh_key_route_status(self):
        if not hasattr(self, "route_status"):
            return
        responder = self.controller.responder
        statuses = responder.key_route_status() if responder is not None else {}
        self.route_status.set(key_routes.status_text(self.controller.cfg.key_routes, statuses,
            getattr(self, "_key_route_peer_names", {}), getattr(self.controller, "paired_setup", None)))

    @objc.python_method
    def _desktop_media_peers(self):
        peers = getattr(self, "_media_peers", None)
        if peers:
            return peers
        return tuple(entry["id"] for entry in peerlist.desktops(self.settings_store.current().get("peers", ()))
                     if protocol.read_id(entry.get("id")) is not None)

    @objc.python_method
    def _save_key_routes(self, routes=None, sources=None, media_direction=None, media_policy=None, revoke=None):
        if getattr(self, "_save_pending", False) and hasattr(self, "_flush"):
            self._flush()
        raw = config_to_raw(self.controller.cfg)
        if routes is not None:
            raw["key_routes"] = routes
        if sources is not None:
            raw["key_route_sources"] = sources
        if media_direction is not None or media_policy is not None:
            raw["crossing"]["media_policy"], raw["media_route_mode"] = key_routes.edit_media(
                raw["crossing"]["media_policy"], raw["media_route_mode"], media_direction, media_policy, raw["key_routes"])
        try:
            cfg = self.settings_store.save(raw)
        except (SettingsError, OSError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
            self._refresh_key_routes()
            return
        self.controller.apply_settings(cfg)
        setup = getattr(self.controller, "paired_setup", None)
        if setup is not None:
            if routes is not None:
                peers = getattr(self, "_media_peers", None) or getattr(self, "_desktop_media_peers", lambda: ())()
                setup.media_targets(key_routes.media_targets(
                    cfg.crossing["media_policy"], cfg.media_route_mode, cfg.key_routes, peers))
            elif media_direction == "receive" and not media_key_policy.permits_receive(cfg.crossing["media_policy"]):
                setup.revoke_media()
            elif revoke:
                setup.revoke_media(revoke)
        self._refresh_key_routes()
        ledger = getattr(self, "capability_ledgers", {}).get(getattr(self, "page", None))
        if ledger is not None:
            ledger.refresh()

    @objc.python_method
    def _key_route_target_changed(self, group):
        target = self.route_media_target.value if group == "media" else self.route_custom_target.value
        if target == "mixed":
            return
        routes = dict(self.controller.cfg.key_routes)
        if group == "media" and target in ("local", "follow"):
            for key in key_routes.MEDIA_KEYS:
                routes.pop(key, None)
            receiving = media_key_policy.permits_receive(self.controller.cfg.crossing["media_policy"])
            policy = ("follow" if receiving else "send") if target == "follow" else (
                "receive" if receiving else "local")
            self._save_key_routes(routes=routes, media_direction="send", media_policy=policy)
            return
        keys = key_routes.MEDIA_KEYS if group == "media" else (self.route_key.value,)
        for key in keys:
            if target:
                routes[key] = target
            else:
                routes.pop(key, None)
        media = any(key in key_routes.MEDIA_KEYS for key in keys)
        restore = None
        if media:
            restore, self._media_policy_before_target = media_key_policy.after_destination(
                self.controller.cfg.crossing.get("media_policy", media_key_policy.DEFAULT),
                getattr(self, "_media_policy_before_target", None), bool(target),
                any(key in routes for key in key_routes.MEDIA_KEYS))
        self._save_key_routes(routes=routes, media_direction="send" if target and media else None,
                              media_policy=restore)

    @objc.python_method
    def _key_route_source_changed(self, group):
        source = self.route_source.value
        if not source:
            return
        allow = self.route_media_allow.value if group == "media" else self.route_custom_allow.value
        sources = copy.deepcopy(self.controller.cfg.key_route_sources)
        keys = key_routes.MEDIA_KEYS if group == "media" else (self.route_receive_key.value,)
        for key in keys:
            values = [peer for peer in sources.get(key, []) if peer != source]
            if allow:
                values.append(source)
            if values:
                sources[key] = values
            else:
                sources.pop(key, None)
        if group == "media" and not allow:
            self._save_key_routes(sources=sources, revoke=source)
            return
        self._save_key_routes(sources=sources, media_direction="receive" if allow
                              and any(key in key_routes.MEDIA_KEYS for key in keys) else None)

    @objc.python_method
    def _speed_module(self):
        """How the other machine's mouse feels on this Mac: it sends what its own acceleration made of the
        hand's movement, and this Mac's settings decide the rest."""
        module = widgets.Module()
        figure, self.pointer_numeral = self._numeral("%", "numeral_row")
        module.add(self._head(tr("Another computer's pointer here"), figure))
        self.pointer_ruler = widgets.Ruler(
            25, 400, (25, 100, 200, 300, 400), step=5, minor=25, on_change=self._speed_moved,
            title=tr("Pointer speed"), arrow_step=25,
        )
        module.add(self.pointer_ruler.view)
        module.add(widgets.note(tr("Pointer speed for another computer's mouse or trackpad while it drives this Mac.")).view)
        figure, self.scroll_numeral = self._numeral("%", "numeral_row")
        module.add(self._head(tr("Scrolling"), figure))
        self.scroll_ruler = widgets.Ruler(
            25, 400, (25, 100, 200, 300, 400), step=5, minor=25, on_change=self._speed_moved,
            title=tr("Scroll speed"), arrow_step=25,
        )
        module.add(self.scroll_ruler.view)
        self.reverse_scroll_box = widgets.Switch(tr("Reverse other computers' scrolling"), on_change=self._changed)
        module.add(self.reverse_scroll_box.view)
        return module

    @objc.python_method
    def _speed_moved(self, _value=None):
        self.pointer_numeral.set(str(self.pointer_ruler.value))
        self.scroll_numeral.set(str(self.scroll_ruler.value))
        self._changed()

    @objc.python_method
    def _files_page(self, body):
        from pinned_portal_settings import PinnedPortalSettings
        self.pinned_portal_settings = PinnedPortalSettings.alloc().init().configure(
            self._pinned_portal_state, self._set_pinned_portal)
        self.transfers_modules = {"pinned-portal": self.pinned_portal_settings.view}
        transfers = widgets.Module()
        transfers.add(widgets.Label(tr("Transfers"), theme.TYPE["body"], 600).view)
        self.files_rows = widgets.stack(spacing=16)
        transfers.add(self.files_rows)
        self._files_row_views = {}
        self._files_row_slots = []
        self._files_empty_note = None
        self._files_structure = None
        self._files_prefs = None

        self.transfers_modules["clipboard"] = self._clipboard_module().view
        yield
        send = widgets.Module()
        self.files_peer = widgets.choice_state()
        self.files_peer.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.files_peer.setAccessibilityLabel_(tr("Destination computer"))
        widgets.squeeze(self.files_peer)
        send.add(widgets.themed_popup(self.files_peer), full_width=False)
        self._files_peer_choices = ()
        self.files_peer_note = widgets.note("")
        send.add(self.files_peer_note.view)
        self.files_phone_route = widgets.action_button(tr("Pair a phone to send files"), self._pair_mobile)
        # Every refresh hides it (phones send from Mobile). Hidden from the start, so the grouped
        # Send a copy card does not keep an empty row for it.
        self.files_phone_route.view.setHidden_(True)
        if feature_flags.PHONE_FEATURES:
            send.add(self.files_phone_route.view)
        self.files_send_buttons = []
        row = widgets.stack(vertical=False, spacing=8)
        for title, action in (("Send files…", "sendFiles:"), ("Send folder…", "sendFolder:")):
            button = widgets.Button(tr(title), self, action)
            self.files_send_buttons.append(button)
            row.addArrangedSubview_(button.view)
        send.add(row)
        paste = widgets.Button(tr("Send copied files"), self, "pasteFiles:")
        self.files_send_buttons.append(paste)
        send.add(paste.view, full_width=False)
        send.add(widgets.note(tr("To send copied files, copy them in your file manager first."), setting_note=True).view)
        self.files_feedback = widgets.note("")
        send.add(self.files_feedback.view)
        self.receive_feedback = widgets.note("")
        self.transfers_modules["sending"] = send.view
        yield

        receive = widgets.Module()
        self.files_receive = widgets.Switch(tr("Allow incoming file offers"), on_change=self._files_receive_changed)
        receive.add(self.files_receive.view)
        receive.add(widgets.note(tr("Accept file drops automatically and ask before saving other offers.")).view)
        self.receive_details = widgets.Module()
        self.files_receive_exceptions = widgets.Button(tr("Clear always-allowed computers"), self,
                                                      "clearFileReceiveExceptions:")
        self.files_receive_exceptions.view.setHidden_(True)
        self.receive_details.add(self.files_receive_exceptions.view)
        limit_box, self.files_limit = widgets.field(mono=False)
        widgets.cap_field_width(limit_box, 96)
        self.files_limit.setTarget_(self)
        self.files_limit.setAction_("filesLimitChanged:")
        self.files_limit.cell().setSendsActionOnEndEditing_(True)
        self.files_limit.setAccessibilityLabel_(tr("Maximum transfer size in MB"))
        self.receive_details.add(widgets.field_row(tr("Incoming size limit"), limit_box, label_max=None)[0])
        self.receive_details.add(widgets.note(tr("Set a limit of 1–65,536 MB per transfer, including copied files.")).view)
        self.clipboard_file_paste_switch = widgets.Switch(
            tr("Stage copied files for paste"), on_change=self._clipboard_file_paste_changed)
        self.receive_details.add(self.clipboard_file_paste_switch.view)
        self.receive_details.add(widgets.note(tr(
            "Download small copied files so you can paste them here."
        ), setting_note=True).view)
        paste_limit_box, self.clipboard_file_paste_limit = widgets.field(mono=False)
        widgets.cap_field_width(paste_limit_box, 96)
        self.clipboard_file_paste_limit.setTarget_(self)
        self.clipboard_file_paste_limit.setAction_("clipboardFilePasteLimitChanged:")
        self.clipboard_file_paste_limit.cell().setSendsActionOnEndEditing_(True)
        self.clipboard_file_paste_limit.setAccessibilityLabel_(tr("Staging size limit (MB)"))
        self.receive_details.add(widgets.field_row(tr("Staging size limit (MB)"), paste_limit_box, label_max=None)[0])
        self.receive_details.add(widgets.note(tr("With staging on, the lower of the two limits applies.")).view)
        receive.add(self.receive_feedback.view)
        self.files_destination = widgets.note("")
        receive.add(self.files_destination.view)
        receive.add(widgets.Button(tr("Choose save folder…"), self, "chooseFilesDestination:").view, full_width=False)
        # FIL-08: offers, Accept and Decline, and the transfer history belong to Receiving, the list
        # first so a waiting offer sits above the receiving settings.
        self.transfers_modules["receiving"] = self._feature_stack(transfers.view, receive.view)
        yield from self._mount_capability_page(body, "transfers", self.transfers_modules)

    @objc.python_method
    def _mount_paired_setup(self, key, body):
        features = {"computers": setup_once.COMPUTER_FEATURES, "features": setup_once.CONTROL_FEATURES,
                    "audio": setup_once.AUDIO_FEATURES, "transfers": setup_once.TRANSFER_FEATURES}.get(key)
        if features is None:
            return
        # The page adapters detach the original modules but retain the heading.
        heading = body.arrangedSubviews()[0]
        if key == "computers":
            self._paired_setup_screen_revokes = widgets.stack(spacing=6)
            self._paired_setup_screen_revokes.setHidden_(True)
            widgets.add(heading, self._paired_setup_screen_revokes)
        note = widgets.note("")
        note.view.setHidden_(True)
        widgets.add(heading, note.view)
        if not hasattr(self, "_paired_setup_notes"):
            self._paired_setup_notes = {}
        self._paired_setup_notes[features] = note
        setup = getattr(self.controller, "paired_setup", None)
        if setup is not None:
            self._reflect_paired_setup()

    @objc.python_method
    def _reflect_paired_setup(self):
        setup = self.controller.paired_setup
        for features, note in getattr(self, "_paired_setup_notes", {}).items():
            text = setup.status(features)
            note.set(text)
            note.view.setHidden_(not text)
        revokes = getattr(self, "_paired_setup_screen_revokes", None)
        if revokes is None:
            return
        peers = tuple((peer, "screen_view", tr("Turn off screen access for {computer}").format(
            computer=setup.label(peer))) for peer in setup.queue.grants("screen_view")) + tuple(setup.media_access())
        if peers == getattr(self, "_paired_setup_last_revokes", None):
            return
        self._paired_setup_last_revokes = peers
        revokes.setHidden_(not peers)
        for view in list(revokes.arrangedSubviews()):
            view.removeFromSuperview()
        for peer, feature, text in peers:
            if feature == "screen_view":
                action = lambda peer=peer: self._revoke_paired_screen(peer)
            else:
                action = lambda p=peer, f=feature: setup.edit_access(p, f)
            button = widgets.action_button(text, action)
            widgets.add(revokes, button.view, full_width=False)

    @objc.python_method
    def _revoke_paired_screen(self, peer):
        setup = self.controller.paired_setup
        if (setup.screen_access(self.controller.screen_view_feature.service, peer, revoke=True)
                and setup.queue.revoke(peer, "screen_view")):
            self._reflect_paired_setup()

    @objc.python_method
    def _paired_setup_satisfied(self, peer, feature):
        raw = self.settings_store.current()
        field = setup_once.LOCAL_FIELDS.get(feature)
        if feature.startswith("control_"):
            entry = setup_once.paired_entry(raw.get("peers", ()), peer)
            return bool(entry and entry.get(field))
        return raw.get(field, feature in ("clipboard_send", "clipboard_receive")) is True

    @objc.python_method
    def _paired_setup_apply(self, peer, feature, value):
        if feature in setup_once.MEDIA_FEATURES:
            if feature == "audio_switch_receive" and value:
                from core import audio_product
                try:
                    raw = self.settings_store.current().get("audio_follow")
                    if not audio_product.effective_peer_route(raw, peer)["muted"]:
                        return True
                    updated = audio_product.set_peer_route(raw, peer, muted=False)
                    self.settings_store.set_audio_follow(updated)
                except (SettingsError, OSError, ValueError):
                    return False
            return True  # The pairing journal is the permission store.
        if feature in setup_once.PREFERENCES:
            current = self._pinned_portal_config()
            if current["peer_id"] not in ("", peer) and current["enabled"]:
                return True
            if feature == "portal_arrival":
                return self._set_pinned_portal(author=False, receive_enabled=value)
            return self._set_pinned_portal(author=False, peer_id=peer, **value)
        if feature == "screen_view":
            return self.controller.paired_setup.screen_access(self.controller.screen_view_feature.service, peer)
        field = setup_once.LOCAL_FIELDS.get(feature)
        try:
            if feature.startswith("control_"):
                entry = setup_once.paired_entry(self.controller.book.peers(), peer)
                return bool(entry and self._setup_peer_direction(entry["token"], _setup_author=False, **{field: value}))
            if feature in ("files_receive", "file_staging"):
                return self._save_files(author=False, **{field: value})
            if feature.startswith("clipboard_"):
                return self._save_clipboard(author=False, **{field.removeprefix("clipboard_"): value})
            if feature in setup_once.CONTROL_FEATURES:
                self._flush()
                raw = config_to_raw(self.controller.cfg)
                raw[field] = value
                self.controller.apply_settings(self.settings_store.save(raw))
                if hasattr(self, "keyboard_sync_box"):
                    self.keyboard_sync_box.value = self.controller.cfg.keyboard_sync
                    self.shared_pointer_box.value = self.controller.cfg.shared_pointer_mode
                return True
        except (SettingsError, OSError, ValueError):
            return False
        return False

    @objc.python_method
    def _pinned_portal_config(self):
        from core import pinned_portal
        return pinned_portal.normalise(self.settings_store.current().get("pinned_portal"))

    @objc.python_method
    def _pinned_portal_peers(self):
        responder = self.controller.responder
        incoming = responder.links() if responder is not None else set()
        settings = self.settings_store.current()
        peers = settings.get("peers", ())
        hide = settings.get("hide_addresses", False)
        rows = []
        for entry in peers:
            peer = protocol.read_id(entry.get("id"))
            if peer is None:
                continue
            name = peerlist.label_for(peers, peer_id=entry["id"], hide=True) if hide else entry.get("name")
            link = self.controller._peers_up.get(protocol.id_text(peer))
            connected = peer in incoming or bool(link is not None and link.live())
            rows.append(dict(entry, id=peer, name=name, connected=connected,
                             caps=self.controller.file_channel_caps(peer)))
        return rows

    @objc.python_method
    def _pinned_portal_allowed(self, *, explain=False):
        controller = self.controller
        drag = getattr(controller, "file_drag", None)
        reason = None
        if controller.redirecting or controller.owner.away:
            name = getattr(controller, "on_label", None)
            if not name:
                on = getattr(controller.owner, "on", None)
                store = getattr(self, "settings_store", None)
                peers = (store.current().get("peers", ())
                         if store is not None and callable(getattr(store, "current", None)) else ())
                name = next((str(p["name"]) for p in peers if p.get("id") == on and p.get("name")), None)
            reason = (tr("Files cannot be sent while you are controlling {name}.").format(name=name)
                      if name else tr("Files cannot be sent while you are controlling another computer."))
        elif controller.receiving:
            name = getattr(controller, "driver_label", None)
            if not name:
                driver = getattr(controller, "driver", None)
                store = getattr(self, "settings_store", None)
                peers = (store.current().get("peers", ())
                         if store is not None and callable(getattr(store, "current", None)) else ())
                name = next((str(p["name"]) for p in peers if p.get("id") == driver and p.get("name")), None)
            reason = (tr("Files cannot be sent while {name} is controlling this screen.").format(name=name)
                      if name else tr("Files cannot be sent while another computer is controlling this screen."))
        elif controller.full_screen_app is not None:
            reason = tr("Files cannot be sent while a full-screen app is in front.")
        elif controller.crossing_paused:
            reason = tr("Files cannot be sent while crossing is paused.")
        elif controller.home_hold.blocks(controller.clock()):
            reason = tr("Files cannot be sent while a crossing is in progress.")
        elif drag is not None and drag.handing_off:
            reason = tr("Files cannot be sent while a file drag is in progress.")
        if reason is not None:
            return link_state.shown(controller, reason) if explain else False
        try:
            session = Quartz.CGSessionCopyCurrentDictionary()
            unlocked = bool(session and hasattr(session, "get")
                            and bool(session.get(getattr(Quartz, "kCGSessionOnConsoleKey", "kCGSSessionOnConsoleKey")))
                            and bool(session.get(getattr(Quartz, "kCGSessionLoginDoneKey", "kCGSessionLoginDoneKey"), True))
                            and not bool(session.get("CGSSessionScreenIsLocked", False)))
        except Exception:
            unlocked = False
        if not unlocked:
            return tr("Files cannot be sent while this screen is locked.") if explain else False
        return None if explain else True

    @objc.python_method
    def _pinned_portal_offer(self, peer, paths):
        from core import pinned_portal
        if not self._pinned_portal_allowed() or not any(
                row["id"] == peer and row["eligible"] for row in pinned_portal.desktops(self._pinned_portal_peers())):
            return None
        return self.controller.file_transfers.offer(peer, paths, regular_files_only=True)

    @objc.python_method
    def _pinned_portal_policy(self):
        from core import pinned_portal
        policy = getattr(self, "_pinned_policy", None)
        if policy is None:
            policy = pinned_portal.Controller(self._pinned_portal_offer, self._pinned_portal_peers,
                self._pinned_portal_config, allowed=self._pinned_portal_allowed,
                capacity=lambda: sum(item["state"] not in ("complete", "rejected", "cancelled", "error")
                    for item in self.controller.file_transfers.snapshot()) < 4)
            self._pinned_policy = policy
        return policy

    @objc.python_method
    def _pinned_portal_state(self):
        from core import pinned_portal
        from phone_zone_mac import displays
        return dict(config=self._pinned_portal_config(), peers=pinned_portal.desktops(self._pinned_portal_peers()),
                    displays=displays(), supported=True, reason="", text=self._pinned_portal_policy().status()["text"])

    @objc.python_method
    def _set_pinned_portal(self, *, author=True, **changes):
        from core import pinned_portal
        if set(changes) - set(pinned_portal.DEFAULT_CONFIG):
            return False
        before = self._pinned_portal_config()
        after = pinned_portal.normalise({**before, **changes})
        try:
            self.settings_store.set_pinned_portal(after)
        except (SettingsError, ValueError, OSError):
            return False
        setup = getattr(self.controller, "paired_setup", None)
        if author and setup is not None:
            setup.portal_changed(before, after)
        self._tick_pinned_portal()
        return True

    @objc.python_method
    def _tick_pinned_portal(self):
        from pinned_portal_mac import PinnedPortalTarget
        config = self._pinned_portal_config()
        target = getattr(self.controller, "pinned_portal_target", None)
        if target is None and (config["enabled"] or config["receive_enabled"]):
            target = PinnedPortalTarget.alloc().init().configure(self._pinned_portal_policy(),
                self._pinned_portal_config, lambda: self._set_pinned_portal(enabled=False, receive_enabled=False))
            self.controller.pinned_portal_target = target
        if target is not None:
            target.refresh()
            target.received(self.controller.file_transfers.snapshot())
        self._refresh_pinned_portal_settings()

    @objc.python_method
    def _refresh_pinned_portal_settings(self):
        if (hasattr(self, "pinned_portal_settings") and self._settings_window_active()
                and not self.pinned_portal_settings.view.isHiddenOrHasHiddenAncestor()):
            self.pinned_portal_settings.refresh()

    @objc.python_method
    def _clipboard_module(self):
        module = widgets.Module()
        module.add(widgets.Label(tr("Clipboard"), theme.TYPE["body"], 600).view)
        self.clipboard_send = widgets.Switch(tr("Send my clipboard"), on_change=lambda on: self._save_clipboard(send_enabled=bool(on)))
        self.clipboard_receive = widgets.Switch(tr("Accept shared clipboard"), on_change=lambda on: self._save_clipboard(receive_enabled=bool(on)))
        module.add(self.clipboard_send.view)
        module.add(widgets.note(tr("Take copied text and images with you when you cross."), setting_note=True).view)
        module.add(self.clipboard_receive.view)
        module.add(widgets.note(tr("Use text and images copied on the computer you crossed from."), setting_note=True).view)
        excluded_box, self.clipboard_exclusions = widgets.field(mono=False, cls=widgets._WrappingLabel)
        self.clipboard_exclusions.cell().setUsesSingleLineMode_(False)
        self.clipboard_exclusions.cell().setWraps_(True)
        self.clipboard_exclusions.cell().setScrollable_(False)
        self.clipboard_exclusions.cell().setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        self.clipboard_exclusions.setAccessibilityLabel_(tr("Excluded clipboard apps"))
        self.clipboard_exclusions.setTarget_(self)
        self.clipboard_exclusions.setAction_("clipboardExclusionsChanged:")
        self.clipboard_exclusions.cell().setSendsActionOnEndEditing_(True)
        excluded_row = widgets.stack(spacing=6)
        widgets.add(excluded_row, widgets.Label(tr("Clipboard exclusions"), theme.TYPE["body"], 500).view)
        widgets.add(excluded_row, excluded_box)
        self.clipboard_details = widgets.Module()
        self.clipboard_details.add(excluded_row)
        self.clipboard_details.add(widgets.note(tr("Separate app names with commas. Exclusions need an identifiable source app.")).view)
        self.clipboard_details.add(widgets.note(tr("Beamer also blocks recognised password managers and private clipboard content.")).view)
        self.clipboard_feedback = widgets.note("")
        module.add(self.clipboard_feedback.view)
        self.clipboard_status = widgets.note(tr("Clipboard ready"))
        self.clipboard_status.view.setAccessibilityLabel_(tr("Clipboard status"))
        module.add(self.clipboard_status.view)
        self.clipboard_progress = AppKit.NSProgressIndicator.alloc().init()
        self.clipboard_progress.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.clipboard_progress.setIndeterminate_(False)
        self.clipboard_progress.setMinValue_(0)
        self.clipboard_progress.setMaxValue_(1)
        self.clipboard_progress.setAccessibilityLabel_(tr("Clipboard transfer progress"))
        self.clipboard_progress.setHidden_(True)
        module.add(self.clipboard_progress)
        self._clipboard_prefs = None
        return module

    @objc.python_method
    def _save_clipboard(self, *, author=True, **changes):
        saved = False
        try:
            if self.controller.set_clipboard_settings(**changes) is False:
                raise SettingsError(tr("The clipboard setting could not be saved. Try again."))
            saved = True
            setup = getattr(self.controller, "paired_setup", None)
            if author and setup is not None:
                for field, feature in (("send_enabled", "clipboard_receive"), ("receive_enabled", "clipboard_send")):
                    if field in changes:
                        setup.change(feature, changes[field])
            if hasattr(self, "clipboard_feedback"):
                self.clipboard_feedback.set("")
        except (SettingsError, OSError, ValueError) as exc:
            if hasattr(self, "clipboard_feedback"):
                self.clipboard_feedback.set(tr(str(exc)), ink="fault")
        self._clipboard_prefs = None
        self._refresh_clipboard()
        return saved

    def clipboardExclusionsChanged_(self, _sender):
        values = [value.strip() for value in self.clipboard_exclusions.stringValue().split(",") if value.strip()]
        self._save_clipboard(excluded_apps=values)

    @objc.python_method
    def _refresh_clipboard(self):
        if not hasattr(self, "clipboard_send"):
            return
        prefs = self.settings_store.clipboard_settings()
        current = (prefs["send_enabled"], prefs["receive_enabled"], tuple(prefs["excluded_apps"]))
        if current != self._clipboard_prefs:
            self._clipboard_prefs = current
            self.clipboard_send.value = current[0]
            self.clipboard_receive.value = current[1]
            if current[2] != getattr(self, "_clipboard_exclusions_saved", None):
                self._clipboard_exclusions_saved = current[2]
                self.clipboard_exclusions.setStringValue_(", ".join(current[2]))
                self.clipboard_exclusions.setToolTip_("\n".join(current[2]))
        status = self.controller.clipboard_status()
        state = status.get("state", "idle")
        text = {"sending": N_("Sending clipboard"), "receiving": N_("Receiving clipboard"), "blocked": N_("Clipboard blocked"),
                "complete": N_("Clipboard sent") if status.get("direction") == "send" else N_("Clipboard received"),
                "error": N_("Clipboard could not be shared")}.get(state, N_("Clipboard ready"))
        if state == "idle" and not any(current[:2]):
            text = N_("Clipboard sharing is off")
        elif state == "idle" and not current[0]:
            text = N_("Clipboard ready · receiving only")
        elif state == "idle" and not current[1]:
            text = N_("Clipboard ready · sending only")
        text = tr(text)
        total, done = max(0, status.get("total", 0)), max(0, status.get("done", 0))
        if state in ("sending", "receiving") and total:
            text += f" · {self._file_size(min(done, total))} / {self._file_size(total)}"
        detail = status.get("detail")
        if detail and not (self.clipboard_feedback.text and detail == 'Clipboard settings saved.'):
            text += " · " + tr(detail)
        self.clipboard_status.set(text, ink="fault" if state == "error" else "amber" if state == "blocked" else "ink_2")
        busy = state in ("sending", "receiving")
        self.clipboard_progress.setHidden_(not busy)
        self.clipboard_progress.setIndeterminate_(busy and not total)
        self.clipboard_progress.setDoubleValue_(min(1, done / total) if total else 0)
        if busy and not total:
            self.clipboard_progress.startAnimation_(None)
        else:
            self.clipboard_progress.stopAnimation_(None)

    @objc.python_method
    def _files_receive_changed(self, on):
        self._save_files(files_receive=bool(on))

    def clearFileReceiveExceptions_(self, _sender):
        self._save_files(files_receive_peers=[])

    @objc.python_method
    def _clipboard_file_paste_changed(self, on):
        self._save_files(clipboard_file_paste=bool(on))

    @objc.python_method
    def _save_files(self, *, author=True, **values):
        saved = False
        try:
            self.settings_store.set_files(**values)
            self.controller.files_settings_changed()
            saved = True
            setup = getattr(self.controller, "paired_setup", None)
            if author and setup is not None:
                for field, feature in (("files_receive", "files_receive"), ("clipboard_file_paste", "file_staging")):
                    if field in values:
                        setup.change(feature, values[field])
            if hasattr(self, "receive_feedback"):
                self.receive_feedback.set("")
        except (SettingsError, OSError, ValueError) as exc:
            if hasattr(self, "receive_feedback"):
                self.receive_feedback.set(tr(str(exc)), ink="fault")
            self._files_prefs = None
        if hasattr(self, "files_receive"):
            self._refresh_files()
        return saved

    def filesLimitChanged_(self, _sender):
        try:
            limit = int(self.files_limit.stringValue().strip())
        except ValueError:
            self.receive_feedback.set(tr("Enter a whole number from 1 to 65,536 MB."), ink="fault")
            return
        if not 1 <= limit <= 65536:
            self.receive_feedback.set(tr("Enter a whole number from 1 to 65,536 MB."), ink="fault")
            self._files_prefs = None
            self._refresh_files()
            return
        self._save_files(files_max_mib=limit)

    def clipboardFilePasteLimitChanged_(self, _sender):
        try:
            limit = int(self.clipboard_file_paste_limit.stringValue().strip())
        except ValueError:
            self.receive_feedback.set(tr("Enter a whole number from 1 to 65,536 MB."), ink="fault")
            return
        if not 1 <= limit <= 65536:
            self.receive_feedback.set(tr("Enter a whole number from 1 to 65,536 MB."), ink="fault")
            self._files_prefs = None
            self._refresh_files()
            return
        self._save_files(clipboard_file_paste_max_mb=limit)

    @objc.python_method
    def _file_panel(self, folder, callback, *, title, prompt):
        panel = AppKit.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(not folder)
        panel.setCanChooseDirectories_(folder)
        panel.setAllowsMultipleSelection_(not folder)
        panel.setCanCreateDirectories_(folder)
        panel.setResolvesAliases_(False)
        panel.setTitle_(title)
        panel.setPrompt_(prompt)

        def finished(result):
            if result == AppKit.NSModalResponseOK:
                paths = [str(url.path()) for url in panel.URLs() if url.isFileURL()]
                if paths:
                    callback(paths)

        panel.beginSheetModalForWindow_completionHandler_(self.window, finished)

    def chooseFilesDestination_(self, _sender):
        self._file_panel(True, lambda paths: self._save_files(files_destination=paths[0]),
                         title=tr("Choose where to save files"), prompt=tr("Choose folder"))

    @objc.python_method
    def _selected_file_peer(self):
        index = self.files_peer.indexOfSelectedItem()
        choices = self._files_peer_choices
        return choices[index][0] if 0 <= index < len(choices) else None

    @objc.python_method
    def _offer_file_paths(self, paths, peer):
        if peer is None:
            raise ValueError(tr(N_("Connect a paired device with file transfer support first.")))
        peer_text = protocol.id_text(peer)
        target = next((item for item in self.settings_store.current().get("peers", [])
                       if item.get("id") == peer_text), {})
        phone = peerlist.is_phone(target)
        if phone and not mobile_onboarding.unlocked(self.settings_store.current()):
            self._pair_mobile()
            raise ValueError(tr(N_("Pair a phone once to enable this. Open Mobile.")))
        if peer not in {item[0] for item in self.controller.file_peers()}:
            raise ValueError(tr(N_("Connect a paired device with file transfer support first.")))
        if phone and any(not stat.S_ISREG(Path(path).lstat().st_mode) for path in paths):
            raise ValueError(tr(N_("Send files, or zip folders first.")))
        transfer = self.controller.file_transfers.offer(peer, paths, regular_files_only=True) if phone else \
            self.controller.file_transfers.offer(peer, paths)
        self.files_feedback.set(tr(N_("Preparing a copy. The recipient will be asked to accept it.")))
        return transfer

    @objc.python_method
    def _send_file_paths(self, paths, peer=None):
        peer = peer or self._selected_file_peer()
        if peer is None or peer not in {item[0] for item in self.controller.file_peers()}:
            self.files_feedback.set(tr(N_("Connect a paired device with file transfer support first.")), ink="amber")
            return
        try:
            self._offer_file_paths(paths, peer)
        except (OSError, ValueError) as exc:
            self.files_feedback.set(tr(str(exc)), ink="fault")

    @objc.python_method
    def _shell_peers(self):
        available = {peer for peer, _name in self.controller.file_peers()}
        peers = []
        for entry in self.settings_store.current().get("peers", []):
            peer = protocol.read_id(entry.get("id"))
            if peer is None:
                continue
            name = self.controller._name_of(entry["id"])
            name = "".join(char if char.isprintable() else " " for char in name)[:256].strip()
            peers.append(dict(id=peer.hex(), name=name or tr("Paired device"), available=peer in available))
        return peers

    @objc.python_method
    def shell_request(self, payload):
        is_control = isinstance(payload, dict) and (
            payload.get("op") == "control"
            or ("op" not in payload and "version" not in payload and isinstance(payload.get("command"), str))
        )
        if is_control:
            from core.i18n import tr
            from core.local_control import handle_request
            controller = getattr(self, "controller", None)
            cfg = getattr(controller, "cfg", None)
            if (cfg is not None and not getattr(cfg, "local_control_enabled", True)
                    and payload.get("command") != "capture_window"):
                return dict(ok=False, error=tr("Local control is unavailable"))
            return shell_send_mac.on_main_thread(
                lambda: handle_request(payload, self.research_control), AppHelper.callAfter)
        return shell_send_mac.on_main_thread(
            lambda: shell_send.handle_request(payload, self._shell_peers,
                                              lambda peer, paths: self._offer_file_paths(paths, peer)),
            AppHelper.callAfter)

    def sendFiles_(self, _sender):
        peer = self._selected_file_peer()
        if peer is not None:
            self._file_panel(False, lambda paths: self._send_file_paths(paths, peer),
                             title=tr("Send files to {computer}").format(computer=self.files_peer.titleOfSelectedItem()),
                             prompt=tr("Send"))

    def sendFolder_(self, _sender):
        peer = self._selected_file_peer()
        if peer is not None:
            self._file_panel(True, lambda paths: self._send_file_paths(paths, peer),
                             title=tr("Send folder to {computer}").format(computer=self.files_peer.titleOfSelectedItem()),
                             prompt=tr("Send folder"))

    def pasteFiles_(self, _sender):
        read = getattr(self.controller.clipboard, "get_file_paths", None)
        paths = read() if read is not None else []
        if not paths:
            self.files_feedback.set(tr("No local files are copied. Copy files or a folder in Finder first."), ink="amber")
            return
        self._send_file_paths(paths)

    @objc.python_method
    def _file_actions(self, item):
        state = item["state"]
        if item["direction"] == "receive" and state == "offered":
            if item.get("consent_required"):
                return ()
            return (("Accept", "accept"), ("Decline", "decline"))
        if item["direction"] == "receive" and state == "awaiting_accept":
            return (("Decline", "cancel"),)
        if state == "paused":
            return (("Resume", "resume"), ("Cancel", "cancel"))
        if state == "complete" and item["direction"] == "receive" and item.get("path"):
            return (("Show in folder", "show"), (N_("Copy files"), "copy"))
        if state in ("offered", "awaiting_accept", "transferring", "preparing"):
            return (("Cancel", "cancel"),)
        return ()

    @objc.python_method
    def _file_size(self, size):
        size = max(0, size)
        if size < 1000:
            return trn("{size} byte", "{size} bytes", int(size)).format(size=f"{int(size):,}")
        return byte_count(size)

    def fileTransferAction_(self, sender):
        ident, action = str(sender.identifier()).rsplit(":", 1)
        service = self.controller.file_transfers
        if action == "decline":
            service.respond_to_offer(ident, False)
            return
        if action in ("accept", "cancel", "resume"):
            getattr(service, action)(ident)
            return
        item = next((item for item in service.snapshot() if item["id"] == ident), None)
        if item is None or item["state"] != "complete" or item["direction"] != "receive" or not item.get("path"):
            return
        path = str(item["path"])
        if action == "show":
            AppKit.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([AppKit.NSURL.fileURLWithPath_(path)])
        elif action == "copy":
            paths = item.get("paths") or [path]
            copy_paths = getattr(self.controller.clipboard, "set_file_paths", None)
            if copy_paths is not None and copy_paths(paths):
                self.files_feedback.set(tr("Files copied. Paste them in your file manager."))
            else:
                message = (tr("These files are no longer in the save folder.")
                           if any(not Path(saved).exists() for saved in paths)
                           else tr("The received files could not be copied for paste."))
                self.files_feedback.set(message, ink="fault")

    @objc.python_method
    def _refresh_files(self):
        self._refresh_pinned_portal_settings()
        choices = tuple(self.controller.file_peers())
        if self.controller.cfg.hide_addresses:
            peers = self.controller.book.peers()
            choices = tuple((peer, self._peer_label(peers, peer) or tr("Paired device")) for peer, _name in choices)
        if choices != self._files_peer_choices or not self.files_peer.numberOfItems():
            selected = self._selected_file_peer()
            self._files_peer_choices = choices
            self.files_peer.removeAllItems()
            # A face too narrow for a long name or translation truncates it; the item keeps the
            # whole title as its tooltip, as MenuChoice items do.
            for _peer, name in choices:
                self.files_peer.addItemWithTitle_(name)
                self.files_peer.lastItem().setToolTip_(name)
            if selected in [peer for peer, _name in choices]:
                self.files_peer.selectItemAtIndex_([peer for peer, _name in choices].index(selected))
            if not choices:
                empty = tr(N_("No supported device connected"))
                self.files_peer.addItemWithTitle_(empty)
                self.files_peer.lastItem().setToolTip_(empty)
        self.files_peer.setEnabled_(bool(choices))
        for button in self.files_send_buttons:
            button.set_enabled(bool(choices))
        self.files_peer_note.set(tr("Paired and encrypted. Choose where to send.") if choices else
                                 tr(N_("Connect a paired device running a version of Beamer that supports files.")))
        prefs = self.settings_store.current()
        current = (prefs.get("files_receive", True), prefs.get("files_max_mib", 1024),
                   prefs.get("files_destination", str(Path.home() / "Downloads" / "Beamer")),
                   prefs.get("clipboard_file_paste", False),
                   prefs.get("clipboard_file_paste_max_mb", 50), tuple(prefs.get("files_receive_peers", ())))
        if current != self._files_prefs:
            self._files_prefs = current
            self.files_receive.value = current[0]
            self.files_receive_exceptions.view.setHidden_(not current[5])
            self.files_limit.setStringValue_(str(current[1]))
            self.clipboard_file_paste_switch.value = current[3]
            self.clipboard_file_paste_limit.setStringValue_(str(current[4]))
            home = str(Path.home())
            shown = "~" + current[2][len(home):] if current[2].startswith(home + "/") else current[2]
            self.files_destination.set(tr("Save received files to {folder}.").format(folder=shown))
            self.files_destination.view.setToolTip_(current[2])
        items = sorted(self.controller.file_transfers.snapshot()[::-1], key=lambda item: (
            item.get("direction") == "receive" and item.get("state") in ("offered", "awaiting_accept")
        ), reverse=True)
        structure = tuple((item["id"], item.get("path"), self._file_actions(item)) for item in items)
        if structure != self._files_structure:
            self._files_structure = structure
            for _row, _title, _detail, progress, _actions, _buttons in self._files_row_slots:
                progress.stopAnimation_(None)
            for view in list(self.files_rows.arrangedSubviews()):
                self.files_rows.removeArrangedSubview_(view)
                view.removeFromSuperview()
            self._files_row_views = {}
            if not items:
                if self._files_empty_note is None:
                    self._files_empty_note = widgets.note(tr("Your sent and received files appear here.")).view
                widgets.add(self.files_rows, self._files_empty_note)
            for index, item in enumerate(items):
                # AppKit's computed-appearance observers survive discarded native controls.
                # Rebind a slot per visible row; core history bounds the pool to MAX_RECORDS.
                if index == len(self._files_row_slots):
                    row = widgets.stack(spacing=6)
                    title = widgets.Label("", theme.TYPE["body"], 600, wrap=True)
                    detail = widgets.note("")
                    widgets.add(row, title.view)
                    widgets.add(row, detail.view)
                    progress = AppKit.NSProgressIndicator.alloc().init()
                    progress.setTranslatesAutoresizingMaskIntoConstraints_(False)
                    progress.setIndeterminate_(False)
                    progress.setMinValue_(0)
                    progress.setMaxValue_(1)
                    progress.setAccessibilityLabel_(tr("File transfer progress"))
                    widgets.add(row, progress)
                    actions = widgets.stack(vertical=False, spacing=8)
                    self._files_row_slots.append((row, title, detail, progress, actions, []))
                row, title, detail, progress, actions, buttons = self._files_row_slots[index]
                offered_actions = self._file_actions(item)
                for position, (label, action) in enumerate(offered_actions):
                    if position == len(buttons):
                        button = widgets.Button(tr(label), self, "fileTransferAction:", scale="small")
                        buttons.append(button)
                        actions.addArrangedSubview_(button.view)
                    button = buttons[position]
                    button.set_title(tr(label))
                    button.view.setIdentifier_(f"{item['id']}:{action}")
                for position, button in enumerate(buttons):
                    button.view.setHidden_(position >= len(offered_actions))
                if offered_actions and actions.superview() is None:
                    # Keep fixed-size buttons from setting the width of the progress bar and text.
                    widgets.add(row, actions, full_width=False)
                elif not offered_actions and actions.superview() is not None:
                    row.removeArrangedSubview_(actions)
                    actions.removeFromSuperview()
                widgets.add(self.files_rows, row)
                self._files_row_views[item["id"]] = (title, detail, progress)
        for item in items:
            title, detail, bar = self._files_row_views[item["id"]]
            direction = tr("Receiving") if item["direction"] == "receive" else tr("Sending")
            title.set(tr("{direction}: {name}").format(direction=direction, name=transfer_name(item) or tr("Preparing files…")))
            state = {"offered": N_("Waiting for acceptance"), "awaiting_accept": N_("Waiting for acceptance"),
                     "error": N_("Could not copy"), "preparing": N_("Preparing"), "transferring": N_("Transferring"),
                     "complete": N_("Complete"), "rejected": N_("Rejected"), "cancelled": N_("Cancelled"),
                     "paused": N_("Transfer paused. Reconnect the computers, then choose Resume if needed.")}.get(
                         item["state"], str(item["state"]).replace("_", " ").capitalize())
            if item["direction"] == "receive" and item["state"] == "awaiting_accept":
                state = N_("Preparing offer")
            total, done = item.get("total", 0), item.get("done", 0)
            progress = f"{self._file_size(done)} / {self._file_size(total)}"
            speed = item.get("speed", 0)
            status = tr(state)
            try:
                peer = protocol.id_text(bytes.fromhex(item["peer"]))
                peer_name = (self._peer_label(self.controller.book.peers(), peer) or tr("Paired device")
                             if self.controller.cfg.hide_addresses else self.controller._name_of(peer))
                send_status = (send_status_text(item["state"], peer_name, item.get("error", ""))
                               if item["direction"] == "send" else "")
                status = send_status or f"{peer_name} · {status}"
            except (KeyError, TypeError, ValueError):
                send_status = ""
            status += f" · {progress}" + (f" · {self._file_size(speed)}/s" if speed else "")
            status += clipboard_status_suffix(item)
            busy = item["state"] in ("preparing", "transferring") and not total
            bar.setHidden_(item["state"] not in ("preparing", "transferring", "paused", "complete"))
            bar.setIndeterminate_(busy)
            if busy:
                bar.startAnimation_(None)
            else:
                bar.stopAnimation_(None)
            bar.setDoubleValue_(max(0, min(1, done / total)) if total else int(item["state"] == "complete"))
            bar.setAccessibilityValueDescription_(tr("{done} of {total}").format(done=self._file_size(done), total=self._file_size(total)))
            if item["state"] == "error" and not send_status:
                status += "\n" + tr("Check the connection and destination folder, then send the files again.")
            if item.get("error") and not send_status:
                status += "\n" + tr(item["error"])
            if item["state"] == "complete" and item.get("path"):
                status += "\n" + tr("Saved to: {path}").format(path=item["path"])
            detail.set(status, ink="fault" if item["state"] == "error" else "ink_2")

    @objc.python_method
    def _status_module(self):
        module = widgets.Module()
        head = widgets.stack(vertical=False, spacing=7)
        head.addArrangedSubview_(widgets.hug(widgets.eyebrow(tr("Link")), AppKit.NSLayoutPriorityDefaultLow))
        self.link_led = widgets.LED()
        head.addArrangedSubview_(self.link_led.view)
        self.link_tag = widgets.Label("", theme.TYPE["eyebrow"], 700, "ink_3", tracking=theme.TRACKING["eyebrow"], upper=True)
        head.addArrangedSubview_(self.link_tag.view)
        module.add(head)
        self.state_word = widgets.Label("", theme.TYPE["status_word"], 700, tracking=theme.TIGHT["status_word"])
        widgets.squeeze(self.state_word.view)
        module.add(self.state_word.view)
        self.state_detail = widgets.Label("", theme.TYPE["body"], ink="ink_2", wrap=True)
        module.add(self.state_detail.view)
        self.wifi_hint = widgets.Label("", theme.TYPE["body"], ink="amber", wrap=True)
        self.wifi_hint.view.setHidden_(True)
        module.add(self.wifi_hint.view)
        return module

    @objc.python_method
    def _diagnostics_module(self):
        self.spark = widgets.size(widgets.flipped(widgets.Spark), height=14)
        # The time a move takes to reach the PC and be answered, while input is there.
        self.round_trip = widgets.Readout(tr("Delay"), "ms", self.spark)
        self.peer_footer = widgets.Label("", theme.TYPE["small"], mono=True, ink="ink_3")
        widgets.squeeze(self.peer_footer.view)
        self.peer = widgets.Readout(tr("Computer"), "", self.peer_footer.view, sizes=(theme.PEER_SIZE, theme.PEER_SIZE_NARROW))
        module = widgets.Module()
        module.add(widgets.Label(tr("Connection check"), theme.TYPE["body"], 600).view)
        module.add(widgets.grid([self.round_trip.view, self.peer.view], 2))
        return module

    @objc.python_method
    def _keyboard_module(self):
        """Sending input by hand and pausing the edge, together as on the PC. Where input is now is
        the status word above; a MAC / WINDOWS indicator here only said it twice."""
        module = widgets.Module(spacing=12)
        module.add(widgets.eyebrow(tr("Keyboard and pointer")))
        self.toggle_button = widgets.Button(
            tr("Send input"), self, "toggleRedirect:", style="primary", scale="big", full_width=True
        )
        module.add(self.toggle_button.view)
        self.pause_row = widgets.stack(spacing=8)
        self.pause_button = widgets.Button(tr("Pause crossing"), self, "togglePause:", full_width=True)
        widgets.add(self.pause_row, self.pause_button.view)
        self.crossing_state = widgets.note()
        widgets.add(self.pause_row, self.crossing_state.view)
        module.add(self.pause_row)
        module.body.setCustomSpacing_afterView_(14, self.toggle_button.view)
        self.hold_box = widgets.Switch(tr("Hold this Mac's edges while an app on it is full screen"), on_change=self._hold_changed)
        self.hold_note = widgets.note(tr(
            "When on, a full-screen app here stops pointer crossings, including from another computer. Shortcuts and jump keys still work."
        ))
        self.hold_box.view.setToolTip_(tr("This screen's setting applies to every pointer on it."))
        excluded_box, self.crossing_exclusions = widgets.field(mono=False)
        widgets.cap_field_width(excluded_box, 260)
        self.crossing_exclusions.setAccessibilityLabel_(tr("Apps that pause crossing"))
        self.crossing_exclusions.setPlaceholderString_(tr("e.g. Steam, OBS"))
        self.crossing_exclusions.setTarget_(self)
        self.crossing_exclusions.setAction_("crossingExclusionsChanged:")
        self.crossing_exclusions.cell().setSendsActionOnEndEditing_(True)
        self.crossing_exclusions_box = excluded_box
        self.crossing_exclusions_feedback = widgets.note("")
        self.crossing_exclusions_status = widgets.note("")
        self.crossing_exclusions_status.view.setHidden_(True)
        return module

    @objc.python_method
    def _set_hide_idle_pointer(self, on):
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, hide_idle_pointer=bool(on))))
        except SettingsError as exc:
            self.logger.warning("pointer hiding not saved: %s", exc)
            self._say(tr(str(exc)), "fault")
            self.pointer_box.value = self.controller.cfg.hide_idle_pointer
            return
        self.controller.update_config(cfg)
        if not on:
            self.controller.idle_pointer.cancel()

    @objc.python_method
    def _resistance_module(self):
        module = widgets.Module()
        figure, self.resistance_numeral = self._numeral("px", size="numeral_row")
        self.crossing_same_switch = self._make_same_switch("crossing", N_("Share crossing resistance and drag protection"))
        self.crossing_same_marker = self._same_marker("crossing")
        module.add(self._head(tr("Resistance"), figure, self.crossing_same_switch.view))
        module.add(self.crossing_same_marker.view)
        self.push_strip = diagram.PushStrip.alloc().init().setup()
        self.push_strip.on_change = self._preview_resistance
        self.resistance_ruler = self.push_strip
        module.add(self.push_strip)
        self.cursor_centering_select = widgets.MenuChoice([
            ("off", tr("At the edge")),
            ("shortcut", tr("Centre after a shortcut")),
            ("always", tr("Always centre")),
        ], on_change=self._changed, label=tr("Pointer landing"))
        self.centre_pointer_on_leave_switch = widgets.Switch(
            tr("Centre pointer when leaving"), on_change=self._changed)
        return module

    def identifyScreens_(self, sender):
        try:
            if not hasattr(self, "screen_identifier"):
                from identify_screens_mac import ScreenIdentifier
                self.screen_identifier = ScreenIdentifier()
            self.screen_identifier.show()
        except Exception:
            self.logger.exception("Could not identify screens")
            self.atlas_canvas_hint.set(tr("Could not identify screens. Try again after checking the connected screens."))

    @objc.python_method
    def _ways_module(self):
        steps = self._ways_module_steps()
        try:
            while True:
                next(steps)
        except StopIteration as complete:
            return complete.value

    @objc.python_method
    def _ways_module_steps(self):
        module = widgets.Module()
        self.crossing_intro = widgets.Label("", theme.TYPE["body"], ink="ink_2", wrap=True)
        self.crossing_intro.view.widthAnchor().constraintLessThanOrEqualToConstant_(theme.READING_WIDTH).setActive_(True)
        module.add(self.crossing_intro.view)
        self.crossing_mode_choice = widgets.Segmented(
            [("edges", tr("Edges and shortcut")), ("shortcut", tr("Shortcut only"))], columns=2,
            on_change=self._set_crossing_mode)
        self.crossing_mode_choice.view.setAccessibilityLabel_(tr("How you cross"))
        self.crossing_mode_field, caption = widgets.field_row(tr("How you cross"), self.crossing_mode_choice.view)
        # The section is headed How you cross; the row's own caption would say it twice.
        caption.view.setHidden_(True)
        module.add(self.crossing_mode_field)
        self.shortcut_mode_note = widgets.note()
        module.add(self.shortcut_mode_note.view)
        self.ways_switch = widgets.Switch(tr("Share crossing routes across computers"),
            on_change=lambda on: self._profile_event(crossing_state.set_same_ways, on))
        self.ways_switch.view.setToolTip_(tr(settings_sync.switch_tooltip()))
        self.same_checks["ways"] = self.ways_switch
        widgets.hug(self.ways_switch.view)
        widgets.hug(self.ways_switch.words.view)
        widgets.hug(self.ways_switch.view.subviews()[0], AppKit.NSLayoutPriorityDefaultHigh)
        self.ways_off_note = widgets.note(tr("Set each computer’s ways in Crossing. Turning on shared desk profiles keeps each computer’s own ways."))
        # The Ways group's own Same choice, beside the desk profiles it shares; the master on
        # Settings sharing counts it with the other groups.
        module.add(self.ways_switch.view, full_width=False)
        module.add(self.ways_off_note.view)
        self.older_ways_notice = widgets.note()
        if self.settings_store.take_profile_load_note("older_version"):
            self.older_ways_notice.set(tr("This computer kept its crossing settings from an older Beamer."))
        self.older_ways_notice.view.setHidden_(not bool(self.older_ways_notice.text))
        self.crossing_profile_module = module
        module = widgets.Module()
        self.atlas_canvas = diagram.AtlasCanvas.alloc().init().setup()
        self.arrangement_diagram = self.atlas_canvas
        self.atlas_canvas.on_layout_change = self._atlas_layout_changed
        self.atlas_canvas.on_select = self._atlas_selected
        self.atlas_canvas.on_clear_drawing = self._clear_drawing_from_map
        self.atlas_canvas.on_reset_zones = self._reset_zones_from_map
        self.atlas_canvas.locked_at = lambda machine, display: profiles.tile_locked(
            self.settings_store.current(), machine, self.atlas_canvas.tiles.get(machine), display)
        self.atlas_canvas.on_third = self._atlas_third
        self.atlas_canvas.on_rename = lambda peer: self.settings_filter.open_destination(
            'computers', 'paired', peer=peer, focus='rename')
        self.atlas_canvas.on_cycle_change = lambda peer, _on: self.settings_filter.open_destination(
            'computers', 'paired', peer=peer, focus='cycle')
        self.atlas_canvas.on_leave_out = lambda peer: self.settings_filter.open_destination(
            'computers', 'paired', peer=peer, focus='left_out')
        self.atlas_canvas.on_screen_lock = self._toggle_screen_lock
        self.atlas_canvas.on_screen_rename = self._begin_screen_rename
        self.atlas_canvas.on_easy_click = self._open_easy_edge_popover
        self.atlas_canvas.on_segment_click = self._open_segment_popover
        self.atlas_canvas.on_segment_split = self._split_edge_segment
        self.atlas_canvas.on_segment_resize = self._resize_edge_boundary
        self.atlas_canvas.on_segment_merge = self._merge_edge_boundary
        self.atlas_canvas.on_segment_focus = self._segment_focus_changed
        module.add(self.atlas_canvas)
        yield
        self._mount_zone_editor(module)
        yield
        self.solo_pair_button = widgets.action_button(
            tr("Pair a computer"), self._open_computer_pairing, style="primary", scale="small")
        self.solo_pair_button.view.setToolTip_(tr("Add a computer before setting up crossings to it."))
        module.add(self.solo_pair_button.view, full_width=False)
        self.identify_screens_button = widgets.action_button(
            tr("Identify screens"), self._identify_screens_clicked, scale="small")
        self.identify_screens_button.view.setToolTip_(
            tr("Show screen numbers for three seconds here and on connected computers that support it."))
        module.add(self.identify_screens_button.view, full_width=False)
        self.atlas_canvas_hint = widgets.note(
            tr(core_ways.MAP_HELP))
        module.body.setCustomSpacing_afterView_(8, self.atlas_canvas)
        crosses = widgets.Label(tr("● Crosses"), theme.TYPE["note"], 500, "signal").view
        offline = widgets.Label(tr("● Offline, ways kept"), theme.TYPE["note"], 500, "ink_3").view
        self.atlas_legend_pair = widgets.SideBySide(crosses, offline, 80, 125, gap=18)
        for view, width in ((crosses, 80), (offline, 125)):
            preferred = view.widthAnchor().constraintEqualToConstant_(width)
            preferred.setPriority_(490)
            preferred.setActive_(True)
        self.side_by_side.append(self.atlas_legend_pair)
        self.atlas_legend = self.atlas_legend_pair.view
        self.ways_ledger_module = widgets.Module()
        self.ledger_heading = widgets.Label(tr("Computers"), theme.TYPE["body"], 600)
        self.ways_ledger_module.add(self.ledger_heading.view)
        yield
        self.edit_header = widgets.stack(vertical=False, spacing=8)
        self.edit_notice = widgets.note(reading=False)
        widgets.hug(self.edit_notice.view, AppKit.NSLayoutPriorityDefaultLow)
        self.back_ways_button = widgets._autolayout(ledger.quiet_button(tr("Back to This Mac"), lambda: self._atlas_selected(self.own_id())))
        self.edit_header.addArrangedSubview_(self.edit_notice.view)
        self.edit_header.addArrangedSubview_(widgets.hug(self.back_ways_button))
        self.ways_ledger_module.add(self.edit_header, full_width=False)
        self.profile_status_row = widgets.stack(vertical=False, spacing=8)
        self.profile_status = widgets.note()
        self.profile_status_row.addArrangedSubview_(self.profile_status.view)
        self.profile_remove_unknown = widgets.action_button(
            tr("Remove"), self._remove_unknown_profile_peers, scale="small")
        self.profile_remove_unknown.view.setToolTip_(tr("Remove these unpaired computers from this profile."))
        self.profile_status_row.addArrangedSubview_(widgets._autolayout(self.profile_remove_unknown.view))
        self.ways_ledger_module.add(self.profile_status_row, full_width=False)
        self.remote_changes_note = widgets.note()
        self.ways_ledger_module.add(self.remote_changes_note.view)
        self.remote_permissions_note = widgets.note()
        self.ways_ledger_module.add(self.remote_permissions_note.view)
        yield
        self.own_ways_module = widgets.Module()
        self.saved_toggle = widgets._autolayout(ledger.quiet_button(tr("Earlier crossing routes ▾"), self._toggle_earlier))
        widgets.hug(self.saved_toggle)
        self.own_ways_module.add(self.saved_toggle)
        self.earlier_host = widgets.stack(spacing=8)
        self.earlier_host.setHidden_(True)
        self.earlier_buttons = {}
        self._earlier_pairs = []
        self._earlier_key = None
        self.own_ways_module.add(self.earlier_host)
        self.own_ways_module.add(self.older_ways_notice.view)
        self.crossing_ledger = ledger.Ledger.alloc().init().setup(self)
        self.ways_ledger_module.add(self.crossing_ledger)
        self.ways_explained = feature_details.disclosure(N_("How to edit edges"),
            widgets.note(edge_segments.editing_help()).view,
            reveal=True)
        self.ways_ledger_module.add(self.ways_explained)
        return module

    @objc.python_method
    def _pointer_module(self):
        module = widgets.Module()
        module.add(widgets.Label(tr("This computer's pointer"), theme.TYPE["body"], 600).view)
        self.dragging_box = widgets.Switch(tr("Don't cross while dragging with this Mac's pointer"), on_change=self._changed)
        module.add(self.dragging_box.view)
        module.add(widgets.note(tr("Applies when this physical pointer pushes through this screen's ways; visiting pointers are not protected by this switch.")).view)
        return module

    @objc.python_method
    def _mouse_shortcuts_module(self):
        module = widgets.Module()
        module.add(widgets.with_alpha(widgets.Label(tr("Mouse shortcuts"), theme.TYPE["body"], 600).view, "crossing-mouse-shortcuts"))
        self.mouse_back_home_switch = widgets.Switch(tr("Back button brings input home"), on_change=self._changed)
        self.mouse_forward_cycle_switch = widgets.Switch(tr("Forward button steps through connected computers"), on_change=self._changed)
        module.add(self.mouse_back_home_switch.view)
        module.add(self.mouse_forward_cycle_switch.view)
        module.add(widgets.note(tr("Enabled buttons are reserved while this mouse is away. They work normally at home or when sending keyboard only. Forward follows map order, then returns home.")).view)
        return module

    @objc.python_method
    def _editing_other(self):
        return (profiles.same_ways_on(self.settings_store.current())
                and getattr(self, "viewed_machine", self.own_id()) != self.own_id())

    @objc.python_method
    def _view_settings(self):
        settings = self.settings_store.current()
        machine = getattr(self, "viewed_machine", settings["machine_id"])
        if not profiles.same_ways_on(settings) or machine not in profiles.machines_on_desk(settings):
            machine = settings["machine_id"]
            self.viewed_machine = machine
        viewed = profiles.view_settings(settings, machine)
        if machine != settings["machine_id"]:
            for peer in viewed["peers"]:
                if peer["id"] == settings["machine_id"]:
                    peer["name"] = tr("This Mac")
                    peer["platform"] = "macos"
                else:
                    original = next((p for p in settings["peers"] if p["id"] == peer["id"]), {})
                    peer["platform"] = original.get("platform", "")
        return self.controller.reverse_crossing_settings(viewed) if machine == settings["machine_id"] else viewed

    @objc.python_method
    def _profile_caps(self):
        known = getattr(self, "_profile_known_caps", {})
        for machine in self.settings_store.current().get("crossing_desk", {}).get("status", {}):
            known.setdefault(machine, frozenset(("layout", "profiles")))
        known.update(getattr(self.controller, "_profiles_known_caps", {}))
        known.update(self._design_peer_caps())
        self._profile_known_caps = known
        return known

    @objc.python_method
    def _remove_unknown_profile_peers(self):
        machine = self.viewed_machine if self._editing_other() else self.own_id()
        if machine != self.own_id() and "profiles" not in self._profile_caps().get(machine, ()):
            return
        peers = list(getattr(self, "_profile_unknown_peers", ()))
        if peers:
            self._profile_event(crossing_state.remove_unpaired_peers, machine, peers)

    @objc.python_method
    def _profile_event(self, event, *args, **changes):
        if event in (crossing_state.new_profile, crossing_state.switch_profile):
            self._flush_profile_edits()
        else:
            self._flush()
        profile_events = (crossing_state.new_profile, crossing_state.rename_profile,
                          crossing_state.remove_profile, crossing_state.switch_profile)
        overview = getattr(self, "overview_page", None) if event in profile_events else None
        keywords = dict(platform="mac", now=time.time(), **changes)
        if event in (getattr(crossing_state, "set_crossing_mode", None),
                     getattr(crossing_state, "set_zone_document", None)):
            keywords.pop("platform", None)
        if event in (crossing_state.set_same_ways, crossing_state.set_own_ways,
                     crossing_state.switch_profile, crossing_state.restore_saved, crossing_state.repair_overlap,
                     crossing_state.set_screen_resolution):
            keywords.update(capable=self.controller.crossing_capable(), live=self._live, gone=self._gone)
        try:
            outcome = self.controller.crossing_event(event, *args, **keywords)
        except (SettingsError, OSError, KeyError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
            if overview is not None:
                overview.set_profile_error(tr("The setting could not be saved. Try again."))
            self._show_profiles()
            return None
        message = ""
        if outcome.get("reason") == "desk_full":
            message = tr("The desk is full. Remove an unused profile before adding more ways.")
        if outcome.get("reason") == "invalid_name":
            message = tr("Give the profile a name of 1 to 32 characters.")
        if overview is not None:
            overview.set_profile_error(message)
        if message and (overview is None or self.page != "overview"):
            self._say(message, "amber")
        # Home gestures change no peers, layout or zones. Refresh their readback without
        # rebuilding unchanged machine rows, the map and zone editor while handling the tap.
        if outcome.get("send_preferences"):
            self._reflect_profile_preferences()
            self._show_arrangement()
        elif event in (crossing_state.set_shake, crossing_state.set_shake_sensitivity):
            self._show_profiles()
        else:
            self._load_ways()
            self._show_arrangement()
        self._show_same()
        return outcome

    @objc.python_method
    def _shake_sensitivity_changed(self, value):
        self._profile_event(crossing_state.set_shake_sensitivity, value)

    @objc.python_method
    def _shake_animation_changed(self, value):
        try:
            with self.settings_store.lock:
                settings = copy.deepcopy(self.settings_store.current())
                settings["shake_animation"] = value
                self.settings_store.save_settings(settings)
        except SettingsError as exc:
            self.logger.warning("Could not save shake animation: %s", exc)
            self.shake_animation.value = self.settings_store.current().get("shake_animation", "standard")
        self._reflect_design(self._methods())

    @objc.python_method
    def _home_module(self):
        module = widgets.Module()
        module.add(widgets.Label(tr("Way home"), theme.TYPE["body"], 600).view)
        self.shake_switch = widgets.Switch(tr("Shake to come home"),
            on_change=lambda on: self._profile_event(crossing_state.set_shake, on))
        module.add(self.shake_switch.view)
        self.shake_sensitivity = widgets.MenuChoice(
            [(value, tr(title)) for value, title in profiles.SHAKE_SENSITIVITY_CHOICES],
            on_change=self._shake_sensitivity_changed, label=tr("Shake sensitivity"),
            width=100, fit_text=True,
        )
        module.add(self.shake_sensitivity.view, full_width=False)
        module.add(widgets.note(tr("Shake the mouse or trackpad left and right a few times while you drive another computer, and input comes straight back to the computer you are using.")).view)
        self.home_shortcut_row = widgets.stack(vertical=False, spacing=6)
        self.home_shortcut_note = widgets.note(reading=False)
        widgets.hug(self.home_shortcut_note.view, AppKit.NSLayoutPriorityDefaultLow)
        self.home_shortcut_button = widgets._autolayout(ledger.quiet_button(tr("Share shortcuts"), self._home_shortcut))
        self.home_shortcut_row.addArrangedSubview_(self.home_shortcut_note.view)
        self.home_shortcut_row.addArrangedSubview_(widgets.hug(self.home_shortcut_button))
        module.add(self.home_shortcut_row, full_width=False)
        module.add(widgets.note(tr("Push back the way you came: where an edge leads back to This Mac")).view)
        self.home_pill_switch = widgets.Switch(tr("Show a return button while this computer is controlled"), on_change=self._changed)
        module.add(self.home_pill_switch.view)
        module.add(widgets.note(tr("For a mouse with no side buttons. Click it to send input back to the computer it came from.")).view)
        self.escape_home_switch = widgets.Switch(tr("Press Esc three times to return input"), on_change=self._changed)
        module.add(self.escape_home_switch.view)
        self.home_warning = widgets.note(reading=False)
        self.home_warning_box = widgets.box(stroke="rule")
        self.home_warning_box.addSubview_(self.home_warning.view)
        widgets.pin(self.home_warning.view, self.home_warning_box, (8, 12, 8, 12))
        module.add(self.home_warning_box)
        return module

    @objc.python_method
    def _home_shortcut(self):
        # The shortcut is this Mac's own setting: its module is hidden while another machine's ways
        # are being viewed, so the button comes back to This Mac first.
        if self._editing_other():
            self._atlas_selected(self.own_id())
        self._select_page("crossing")
        self.window.contentView().layoutSubtreeIfNeeded()
        shortcut = self.same_checks["shortcut"].view
        shortcut.scrollRectToVisible_(shortcut.bounds())
        self.window.makeFirstResponder_(shortcut)

    @objc.python_method
    def _toggle_earlier(self):
        self.earlier_host.setHidden_(not self.earlier_host.isHidden())
        self._show_profiles()

    @objc.python_method
    def _profile_name(self, profile_id=None):
        settings = self.settings_store.current()
        held = next((p for p in profiles.profile_list(settings) if p["id"] == profile_id), None)
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr("Rename profile") if held else tr("New profile"))
        field = AppKit.NSTextField.alloc().initWithFrame_(((0, 0), (260, 24)))
        field.setStringValue_(held["name"] if held else "")
        field.setAccessibilityLabel_(tr("Profile name"))
        name_label = AppKit.NSTextField.labelWithString_(tr("Profile name"))
        name_label.setFrame_(((0, 28), (260, 22)))
        accessory = AppKit.NSView.alloc().initWithFrame_(((0, 0), (260, 50)))
        accessory.addSubview_(name_label)
        accessory.addSubview_(field)
        alert.setAccessoryView_(accessory)
        alert.window().setInitialFirstResponder_(field)
        alert.addButtonWithTitle_(tr("Save") if held else tr("Create profile"))
        alert.addButtonWithTitle_(tr("Cancel"))
        def finished(response):
            if response == AppKit.NSAlertFirstButtonReturn:
                name = field.stringValue().strip()
                if name:
                    if held:
                        self._profile_event(crossing_state.rename_profile, profile_id, name)
                    else:
                        self._profile_event(crossing_state.new_profile, name)
        alert.beginSheetModalForWindow_completionHandler_(self.window, finished)

    @objc.python_method
    def _show_profiles(self):
        settings = self.settings_store.current()
        active = profiles.active_id(settings)
        choice = next((profile for profile in profiles.profile_list(settings) if profile["id"] == active), None)
        text = tr("Active profile: {name}").format(name=self._shown(profiles.profile_label(choice)))
        for label in self.profile_indicators.values():
            if label.text != text:
                label.set(text)
        overview = getattr(self, "overview_page", None)
        if overview is not None:
            overview._refresh_profile(settings)
        if "crossing" not in self.pages:
            return
        on = profiles.same_ways_on(settings)
        remote = self._editing_other()
        machine = self.viewed_machine if remote else self.own_id()
        name = tr("This Mac") if machine == self.own_id() else profiles.view_settings(settings, machine)["name"]
        self.ways_switch.value = on
        sharing = getattr(getattr(self, "crossing_page", None), "crossing_sharing", None)
        if sharing is not None:
            title = profiles.crossing_sharing_title(settings, hide=self.controller.cfg.hide_addresses)
            sharing.title.set(title)
            self.ways_switch.view.setAccessibilityLabel_(title)
            sharing.view.setHidden_(not peerlist.desktops(settings.get("peers", [])))
        self.crossing_intro.set(
            tr("Click a computer on the map to set its ways. The ledger says how it reaches each other computer.") if on else
            tr("This Mac keeps its own crossing ways. To share desk profiles, turn on Ways under Settings sharing on Computers. Use the Map in Crossing to place computers and set how they connect."))
        self._show_crossing_mode()
        self._show_local_wrap()
        self.ways_off_note.view.setHidden_(on)
        arranging = getattr(getattr(self, "crossing_page", None), "arranging", False)
        selected_tool = self.crossing_tool.value if hasattr(self, "crossing_tool") else "select"
        self.atlas_canvas_hint.set(
            tr(core_ways.MAP_HELP)
            if getattr(self.atlas_canvas, "easy_mode", False) else
            self._arrangement_tool_hint(selected_tool) if arranging else
            tr("Click a computer to set its ways · Tab and Return pick one from the keyboard") if on else
            tr("Option-click a screen to split or group · drag to move · click a third of a lit edge to leave it out"))
        self.atlas_canvas_hint.view.setHidden_(self.atlas_canvas.isHidden())
        self.ledger_heading.set(tr("{name}'s edges").format(name=name) if hasattr(self, "edge_editor") else
                                tr("{name}'s ways").format(name=name) if on else tr("Computers"))
        if hasattr(self, "crossing_page"):
            # Shared, the ways belong to the desk; otherwise they are this Mac's own.
            self.crossing_page.sections["ways"].set_scope(crossing_page.SHARED if on else crossing_page.LOCAL)
        self.edit_notice.set(tr("Editing {name}'s ways").format(name=name) if remote else "")
        self.edit_header.setHidden_(not remote)
        self.edit_notice.view.setHidden_(not remote)
        self.back_ways_button.setHidden_(not remote)
        self.remote_permissions_note.set(tr("Jump keys and permissions are set on {name}.").format(name=name) if remote else "")
        self.remote_permissions_note.view.setHidden_(not remote)
        caps = self._profile_caps().get(machine, ()) if remote else ("profiles",)
        linked = self._live(machine) if remote else True
        link_times = getattr(self.controller, "desk_link_times", {})
        last_heard = None if getattr(self.controller, "desk_last_heard", {}).get(machine) else link_times.get(machine)
        status = profiles.machine_line(settings, machine, linked=linked, caps=caps, last_heard=last_heard)
        unknown_peers = profiles.waiting_for_active_row(settings, machine)
        self.profile_status.set(tr("Saved routes refer to an unpaired computer.") if unknown_peers else status)
        self.profile_remove_unknown.set_title(tr("Remove unavailable routes"))
        self._profile_unknown_peers = unknown_peers
        self.profile_status_row.setHidden_(not on or not status)
        self.profile_remove_unknown.view.setHidden_(not on or not unknown_peers or (remote and "profiles" not in caps))
        self.remote_changes_note.set(tr("Changes go to {name} at once.").format(name=name) if remote else "")
        self.remote_changes_note.view.setHidden_(not remote or not linked or "profiles" not in caps)
        self.own_ways_module.view.setHidden_(remote or not on and not bool(self.older_ways_notice.text))
        saved = profiles.saved_list(settings)
        self.saved_toggle.setHidden_(not on or remote or not saved)
        if not on or remote or not saved:
            self.earlier_host.setHidden_(True)
        earlier_title = tr("Earlier crossing routes ▾") if self.earlier_host.isHidden() else tr("Earlier crossing routes ▴")
        self.saved_toggle.setTitle_(earlier_title)
        self.saved_toggle.setAttributedTitle_(widgets.attributed(earlier_title, 12.5, 500, "ink_2"))
        self.saved_toggle.setAccessibilityLabel_(earlier_title)
        self.shake_switch.value = profiles.shake_on(settings)
        self.shake_sensitivity.value = profiles.shake_sensitivity_choice(settings)
        if "design" in self.pages:
            self.shake_animation.value = settings.get("shake_animation", "standard")
        warnings = profiles.no_way_back(settings, machine)
        self.home_warning.set("\n".join(tr("{name} has no way back to {machine} except the shortcut and a shake.").format(
            name=target, machine=name) for target in warnings))
        self.home_warning.view.setHidden_(not warnings)
        self.home_warning_box.setHidden_(not warnings)
        style = tr("hold") if self.controller.cfg.trigger_style == "hold" else tr("double-tap")
        key_title = widgets.key_title(self.controller.cfg.trigger_key)
        shortcut_template = tr("Shortcut: {style} {key}")
        shortcut_text = shortcut_template.format(style=style, key=key_title)
        self.home_shortcut_note.set(shortcut_text)
        before_key, _marker, after_key = shortcut_template.partition("{key}")
        shortcut_ink = AppKit.NSMutableAttributedString.alloc().initWithAttributedString_(
            widgets.attributed(before_key.format(style=style), theme.TYPE["note"], ink="ink_2", wrap=True))
        shortcut_ink.appendAttributedString_(widgets.attributed(key_title, theme.TYPE["note"], ink="ink_2", mono=True))
        if after_key:
            shortcut_ink.appendAttributedString_(widgets.attributed(after_key.format(style=style), theme.TYPE["note"], ink="ink_2", wrap=True))
        self.home_shortcut_note.view.setAttributedStringValue_(shortcut_ink)
        rows = pages.crossing_rows(self._methods())
        self.pointer_module.view.setHidden_(remote)
        # _reflect hides these through motion, which releases their fill; showing restores it.
        motion.set_hidden_now(self.resistance_module.view, remote or not rows["resistance"])
        motion.set_hidden_now(self.shortcut_module.view,
                              remote or not rows["shortcut"] and not bool(getattr(self, "_trigger_conflict", "")))
        if hasattr(self, "crossing_page"):
            self.crossing_page.refresh()
        deck = getattr(self, "capability_ledgers", {}).get("crossing")
        if deck is not None:
            deck.close_emptied()
        earlier_key = (repr(saved), self.controller.cfg.hide_addresses)
        if earlier_key != self._earlier_key:
            self._earlier_key = earlier_key
            self.side_by_side[:] = [pair for pair in self.side_by_side if pair not in self._earlier_pairs]
            self._earlier_pairs = []
            for view in list(self.earlier_host.arrangedSubviews()):
                self.earlier_host.removeArrangedSubview_(view)
                view.removeFromSuperview()
            self.earlier_buttons = {}
            reasons = {"upgrade": tr("Before Beamer 1.5.5"), "older_version": tr("From an older Beamer"),
                "sync_off": tr("When Same ways went off"), "seeded": tr("When Same ways went on"),
                "edited": tr("Before you changed it"), "restored": tr("Before a restore")}
            for entry in saved:
                sid = entry["id"]
                why = reasons.get(entry["why"], tr("Before you changed it"))
                if entry["why"] == "replaced_by":
                    changed_by = entry.get("by", "")
                    who = (tr("This Mac") if changed_by == self.own_id() else
                           self._peer_label(settings["peers"], changed_by) or tr("another computer"))
                    why = tr("Before {name} changed it").format(name=who)
                caption = widgets.note(tr("{date} · {reason}").format(
                    date=time.strftime("%d-%m-%Y", time.localtime(entry["at"])), reason=why), reading=False)
                widgets.hug(caption.view, AppKit.NSLayoutPriorityDefaultLow)
                restore = widgets._autolayout(ledger.quiet_button(tr("Restore"), lambda sid=sid: self._profile_event(crossing_state.restore_saved, sid)))
                delete = widgets._autolayout(ledger.quiet_button(tr("Delete"), lambda sid=sid: self._profile_event(crossing_state.delete_saved, sid)))
                actions = widgets.stack(vertical=False, spacing=8)
                widgets.hug(actions, AppKit.NSLayoutPriorityDefaultHigh)
                for button in (restore, delete):
                    actions.addArrangedSubview_(button)
                pair = widgets.SideBySide(caption.view, actions, 190, 150, gap=16)
                # A stack has no intrinsic width to hug: give spare row width to the caption.
                preferred = actions.widthAnchor().constraintEqualToConstant_(150)
                preferred.setPriority_(489)
                preferred.setActive_(True)
                self.side_by_side.append(pair)
                self._earlier_pairs.append(pair)
                widgets.add(self.earlier_host, pair.view)
                self.earlier_buttons[sid] = (restore, delete)
    @objc.python_method
    def _jump_arming(self, armed):
        self.controller.jump_recording = armed

    @objc.python_method
    def _record_jump_key(self, value):
        self._save_jump_key(value)

    @objc.python_method
    def _save_jump_key(self, value, peer=None):
        peer = peer or self.chosen_peer
        try:
            self.settings_store.set_jump_key(peer, value, self.controller.cfg.trigger_key)
            self.controller.cfg = self.settings_store.load()
        except SettingsError as exc:
            self._say(tr(str(exc)), "amber")
        self._show_machines()
    def clearJumpKey_(self, _sender):
        self._save_jump_key("")

    @objc.python_method
    def _way_toggled(self, way, on):
        if way == "shortcut":
            self.method_boxes["shortcut"].value = on
            self._changed()

    @objc.python_method
    def _ledger_edge(self, peer, part=None):
        settings = self._view_settings() if hasattr(self, "viewed_machine") else self.settings_store.current()
        entry = next((item for item in settings["peers"] if item["id"] == peer), None)
        held = core_ways.ways(settings, peer)
        own = settings.get("machine_id")
        tiles = core_ways.derive_layout(settings, gap=0)
        contact = core_ways._rect_contact(tiles[own], tiles[peer]) if own in tiles and peer in tiles else None
        if (entry is None or entry.get("left_out") or entry.get("in_use", True) is False
                or not contact or contact[0] == "corner"):
            return
        methods, parts = (core_ways.toggle_third(held["methods"], held["parts"], part) if part
                          else core_ways.toggle_edge(held["methods"], held["parts"]))
        self._write_ways(peer, edge=bool(set(methods) & {"edge", "part"}), thirds=parts)
        self._load_ways()
        self._reflect()

    @objc.python_method
    def _receive_screen_ink(self, drawing):
        from core import screen_ink
        from screen_ink_overlay import pixel_size, screen_for_display
        screen = screen_for_display(drawing["display"])
        width, height = pixel_size(screen) if screen is not None else (drawing["width"], drawing["height"])
        self.screen_ink_overlay.show(drawing)
        # A 6K render takes about a second: never on the GUI thread.
        screen_ink.save_drawing_in_background(drawing["strokes"], width, height, self.logger, drawing["peer"])

    @objc.python_method
    def _ledger_draw(self, peer):
        """Open the overlay to draw this Mac's crossing to `peer`. The edges are held while it is up
        and handed back however it ends, so a failed or abandoned drawing cannot leave them stuck."""
        entry = next((item for item in self.settings_store.current()["peers"] if item["id"] == peer), None)
        if (entry is None or self._editing_other() or entry.get("left_out")
                or entry.get("in_use", True) is False or self._selected_screen_locked()):
            self._reset_crossing_tool()
            return
        overlay = getattr(self, "draw_overlay", None)
        if overlay is None:
            overlay = self.draw_overlay = draw_overlay.DrawOverlay(self.logger)
        if overlay.active:
            return
        name = self._peer_label(self.settings_store.current()["peers"], peer) or tr(peerlist.UNNAMED)
        controller = self.controller

        def done(drawing):
            controller.drawing_hold = False
            self._reset_crossing_tool()
            if drawing is not None:
                self._write_drawing(peer, drawing)

        controller.drawing_hold = True
        try:
            overlay.show(name, done)
        except Exception:
            controller.drawing_hold = False
            self._reset_crossing_tool()
            self.logger.exception("could not draw the crossing to %s", peer)

    @objc.python_method
    def _ledger_clear_drawing(self, peer):
        if not self._editing_other() and not self._selected_screen_locked():
            entry = next((item for item in self.settings_store.current().get("peers", [])
                          if item.get("id") == peer), None)
            from core import drawn
            had_drawing = bool(entry and drawn.read(entry.get("drawn")))
            self._write_drawing(peer, None)
            return had_drawing
        return False

    @objc.python_method
    def _identify_screens_clicked(self, _sender=None):
        self._identify_badge_serial = getattr(self, "_identify_badge_serial", 0) + 1
        serial = self._identify_badge_serial
        if hasattr(self, "atlas_canvas"):
            self.atlas_canvas.set_identifying(True)
            AppHelper.callLater(3.0, lambda s=serial: (
                self.atlas_canvas.set_identifying(False)
                if getattr(self, "_identify_badge_serial", 0) == s else None))
        self.controller.identify_screens()

    @objc.python_method
    def _touching_peer_for_edge(self, display, side, scope="whole"):
        from core import drawn as core_drawn
        own_id = self.atlas_canvas.own_id
        own_tile = self.atlas_canvas.tiles.get(own_id)
        if not isinstance(own_tile, dict):
            return None
        target_span = desk_zones.EASY_SPANS.get(scope, [0.0, 1.0])
        best = None
        for peer, tile in self.atlas_canvas.tiles.items():
            if peer == own_id:
                continue
            state = self.atlas_canvas.states.get(peer, {})
            if (any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                    or tile.get("in_use") is False or state.get("in_use") is False):
                continue
            for screen, contact, _target in core_ways.display_contacts(own_tile, tile):
                if contact[0] != side:
                    continue
                if screen.get("display") is not None and display is not None and str(screen["display"]) != str(display):
                    continue
                axis_start = screen["y"] if side in ("left", "right") else screen["x"]
                axis_len = max(1.0, screen["h"] if side in ("left", "right") else screen["w"])
                c_low = max(0.0, min(1.0, (contact[1] - axis_start) / axis_len))
                c_high = max(0.0, min(1.0, (contact[2] - axis_start) / axis_len))
                if core_drawn.overlaps([c_low, c_high], target_span):
                    overlap = min(c_high, target_span[1]) - max(c_low, target_span[0])
                    if best is None or overlap > best[0]:
                        best = (overlap, peer)
        return best[1] if best is not None else None

    @objc.python_method
    def _easy_shell_options(self):
        if not feature_flags.edge_actions_enabled():
            return []
        try:
            import shell_windows_mac
            from core import shell_targets
            live = shell_windows_mac.windows()
            settings = self.settings_store.current()
            doc = profiles.effective_zone_document(settings)
            machine = self.own_id()
            saved = [{"action": "shell", "shell": z["job"]["shell"]}
                     for z in doc["zones"] if (z.get("job") or {}).get("kind") == "shell"
                     and z.get("computer") == machine]
            targets, choices = shell_targets.choices(live, saved)
            return [(label, targets[opt]) for opt, label in choices if opt in targets]
        except Exception:
            return []

    @objc.python_method
    def _open_easy_edge_popover(self, display, kind, target_id, part, anchor_rect):
        if self.atlas_canvas.read_only:
            return
        prev = getattr(self, "_easy_edge_popover", None)
        if prev is not None:
            prev.close()
        settings = self.settings_store.current()
        own_id = self.atlas_canvas.own_id or self.own_id()
        if not own_id:
            return
        doc = profiles.effective_zone_document(settings)
        own_tile = self.atlas_canvas.tiles.get(own_id, {})
        separate = len(own_tile.get("displays") or {}) > 1
        numbers = identify_screens.display_numbers(own_tile)
        custom_name = profiles.screen_name(settings, own_id, display, tile=own_tile)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        computer_label = self.atlas_canvas.labels.get(own_id, tr("This Mac"))
        peers = []
        for peer, tile in self.atlas_canvas.tiles.items():
            if peer == own_id:
                continue
            state = self.atlas_canvas.states.get(peer, {})
            if (any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                    or tile.get("in_use") is False or state.get("in_use") is False):
                continue
            peers.append((peer, self.atlas_canvas.labels.get(peer, tr("Another computer"))))
        notch = self.atlas_canvas.states.get(own_id, {}).get("notch_span")
        notch_span = (notch[1], notch[2]) if (notch and str(notch[0]) == str(display)) else None
        disp_info = (own_tile.get("displays") or {}).get(display, {})
        disp_width_px = disp_info.get("w") or disp_info.get("width_px") or 1920
        if kind == "edge":
            whole_state = desk_zones.easy_part_job(
                doc, own_id, display, target_id, "whole",
                notch_span=notch_span if target_id == "top" else None,
                display_width_px=disp_width_px if target_id == "top" and notch_span else None,
            )
            initial_scope = part if whole_state.get("status") == "mixed" else "whole"
        else:
            initial_scope = None

        def touching_for_scope(scope):
            if kind != "edge":
                return None
            return self._touching_peer_for_edge(display, target_id, scope or "whole")

        def current_for_scope(scope):
            fresh = profiles.effective_zone_document(self.settings_store.current())
            if kind == "edge":
                return desk_zones.easy_part_job(
                    fresh, own_id, display, target_id, scope or "whole",
                    notch_span=notch_span if target_id == "top" else None,
                    display_width_px=disp_width_px if target_id == "top" and notch_span else None,
                )
            if kind == "corner":
                return desk_zones.easy_corner_job(fresh, own_id, display, target_id)
            return desk_zones.easy_notch_job(fresh, own_id, display)

        def pick_automatic(scope):
            if kind == "edge":
                touching = touching_for_scope(scope)
                self._profile_event(
                    crossing_state.easy_set_edge, display, target_id, scope or "whole",
                    clear=True, touching_peer=touching,
                    notch_span=notch_span if target_id == "top" else None,
                    display_width_px=disp_width_px if target_id == "top" and notch_span else None,
                )
            elif kind == "corner":
                self._profile_event(crossing_state.easy_set_corner, display, target_id, clear=True)
            else:
                self._profile_event(crossing_state.easy_set_notch, display, clear=True)

        def pick_job(scope, job):
            if kind == "edge":
                self._profile_event(
                    crossing_state.easy_set_edge, display, target_id, scope or "whole", job,
                    notch_span=notch_span if target_id == "top" else None,
                    display_width_px=disp_width_px if target_id == "top" and notch_span else None,
                )
            elif kind == "corner":
                self._profile_event(crossing_state.easy_set_corner, display, target_id, job)
            else:
                self._profile_event(crossing_state.easy_set_notch, display, job)

        import easy_edge_popover
        self.atlas_canvas.set_active_edge((display, kind, target_id, initial_scope))
        popover = easy_edge_popover.EasyEdgePopover(
            kind=kind,
            target_id=target_id,
            display=display,
            display_label=screen_label,
            computer_label=computer_label,
            initial_scope=initial_scope or "whole",
            peers=peers,
            touching_for_scope=touching_for_scope,
            current_for_scope=current_for_scope,
            shell_options=self._easy_shell_options(),
            locked=self._screen_locked(own_id, display),
            multi_screen=separate,
            on_pick_automatic=pick_automatic,
            on_pick_job=pick_job,
            on_toggle_lock=lambda: self._toggle_screen_lock(own_id, display),
            on_scope_changed=lambda sc: self.atlas_canvas.set_active_edge((display, kind, target_id, sc)),
            on_closed=lambda: self.atlas_canvas.set_active_edge(None),
            zoom=self._ui_zoom,
        )
        self._easy_edge_popover = popover
        preferred = {
            "left": AppKit.NSRectEdgeMinX,
            "right": AppKit.NSRectEdgeMaxX,
            "top": AppKit.NSRectEdgeMinY,
            "bottom": AppKit.NSRectEdgeMaxY,
        }.get(target_id, AppKit.NSRectEdgeMaxX)
        popover.show_relative_to(anchor_rect, self.atlas_canvas, preferred)

    @objc.python_method
    def _begin_screen_rename(self, computer, display):
        page = getattr(self, "crossing_page", None)
        editor = getattr(page, "screen_editor", None)
        if editor is not None:
            editor.begin_rename(computer, display)

    @objc.python_method
    def _segment_focus_changed(self, focus):
        page = getattr(self, "crossing_page", None)
        bar = getattr(page, "segment_bar", None)
        if bar is not None:
            bar.sync_from_focus(focus)

    @objc.python_method
    def _segment_edge_context(self, display, side):
        from core import edge_segments
        own_id = self.atlas_canvas.own_id or self.own_id()
        excluded = self.atlas_canvas._excluded_peers()
        touching = edge_segments.touching_spans_for_edge(
            self.atlas_canvas.tiles, own_id, display, side, shelf_ids=excluded)
        notch_span, width_px = (self.atlas_canvas._notch_for_display(display)
                                if side == "top" else (None, None))
        return own_id, touching, notch_span, width_px

    @objc.python_method
    def _split_edge_segment(self, display, side, position=None, segment_index=None):
        if self.atlas_canvas.read_only or self._editing_other():
            return False
        _own_id, touching, notch_span, width_px = self._segment_edge_context(display, side)
        outcome = self._profile_event(
            crossing_state.split_edge_segment, display, side, position,
            segment_index=segment_index, touching=touching,
            notch_span=notch_span, display_width_px=width_px,
        )
        return outcome is not None and outcome["accepted"]

    @objc.python_method
    def _resize_edge_boundary(self, display, side, boundary_index, new_position):
        if self.atlas_canvas.read_only or self._editing_other():
            return False
        _own_id, touching, notch_span, width_px = self._segment_edge_context(display, side)
        outcome = self._profile_event(
            crossing_state.resize_edge_boundary, display, side, boundary_index, new_position,
            touching=touching, notch_span=notch_span, display_width_px=width_px,
        )
        return outcome is not None and outcome["accepted"]

    @objc.python_method
    def _merge_edge_boundary(self, display, side, boundary_index, *, keep="left"):
        if self.atlas_canvas.read_only or self._editing_other():
            return False
        _own_id, touching, notch_span, width_px = self._segment_edge_context(display, side)
        outcome = self._profile_event(
            crossing_state.merge_edge_boundary, display, side, boundary_index,
            keep=keep, touching=touching, notch_span=notch_span, display_width_px=width_px,
        )
        return outcome is not None and outcome["accepted"]

    @objc.python_method
    def _reset_edge_segments(self, display, side):
        if self.atlas_canvas.read_only or self._editing_other():
            return False
        _own_id, touching, _notch_span, _width_px = self._segment_edge_context(display, side)
        touching_peer = touching[0][1] if touching else None
        outcome = self._profile_event(
            crossing_state.reset_edge_segments, display, side, touching_peer=touching_peer)
        return outcome is not None and outcome["accepted"]

    @objc.python_method
    def _open_segment_popover(self, display, side, seg_index, seg, anchor_rect):
        if self.atlas_canvas.read_only or self._editing_other():
            return
        prev = getattr(self, "_easy_edge_popover", None)
        if prev is not None:
            prev.close()
        from core import edge_segments
        settings = self.settings_store.current()
        own_id, touching, notch_span, width_px = self._segment_edge_context(display, side)
        if not own_id:
            return
        own_tile = self.atlas_canvas.tiles.get(own_id, {})
        separate = len(own_tile.get("displays") or {}) > 1
        numbers = identify_screens.display_numbers(own_tile)
        custom_name = profiles.screen_name(settings, own_id, display, tile=own_tile)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        computer_label = self.atlas_canvas.labels.get(own_id, tr("This Mac"))
        peers = []
        for peer, tile in self.atlas_canvas.tiles.items():
            if peer == own_id:
                continue
            state = self.atlas_canvas.states.get(peer, {})
            if (any(tile.get(flag) or state.get(flag) for flag in ("left_out", "shelved", "dormant"))
                    or tile.get("in_use") is False or state.get("in_use") is False):
                continue
            peers.append((peer, self.atlas_canvas.labels.get(peer, tr("Another computer"))))
        segs = self.atlas_canvas._segments_for_edge(display, side)
        if not 0 <= seg_index < len(segs):
            return
        live_seg = segs[seg_index]
        touching_peer = edge_segments.touching_peer_for_span(touching, live_seg["span"])

        def current_state(_scope):
            return {"status": live_seg["status"], "job": live_seg["job"]}

        def pick_automatic(_scope):
            self._profile_event(
                crossing_state.set_edge_segment, display, side, seg_index,
                automatic=True, touching=touching, touching_peer=touching_peer,
                notch_span=notch_span, display_width_px=width_px,
            )

        def pick_job(_scope, job):
            self._profile_event(
                crossing_state.set_edge_segment, display, side, seg_index, job,
                automatic=False, touching=touching,
                notch_span=notch_span, display_width_px=width_px,
            )

        merge_idx = min(seg_index, len(segs) - 2) if len(segs) > 1 else None
        import easy_edge_popover
        self.atlas_canvas.set_active_edge((display, "segment", side, seg_index))
        popover = easy_edge_popover.EasyEdgePopover(
            kind="segment",
            target_id=side,
            display=display,
            display_label=screen_label,
            computer_label=computer_label,
            peers=peers,
            touching_for_scope=lambda _s: touching_peer,
            current_for_scope=current_state,
            shell_options=self._easy_shell_options(),
            locked=self._screen_locked(own_id, display),
            multi_screen=separate,
            segment_index=seg_index,
            segment_count=len(segs),
            segment_span=live_seg["span"],
            on_pick_automatic=pick_automatic,
            on_pick_job=pick_job,
            on_toggle_lock=lambda: self._toggle_screen_lock(own_id, display),
            on_split_segment=lambda: self._split_edge_segment(display, side, None, seg_index),
            on_merge_segment=(lambda b=merge_idx: self._merge_edge_boundary(display, side, b)) if merge_idx is not None else None,
            on_reset_edge=lambda: self._reset_edge_segments(display, side),
            on_closed=lambda: self.atlas_canvas.set_active_edge(None),
            zoom=self._ui_zoom,
        )
        self._easy_edge_popover = popover
        preferred = {
            "left": AppKit.NSRectEdgeMinX,
            "right": AppKit.NSRectEdgeMaxX,
            "top": AppKit.NSRectEdgeMinY,
            "bottom": AppKit.NSRectEdgeMaxY,
        }.get(side, AppKit.NSRectEdgeMaxX)
        popover.show_relative_to(anchor_rect, self.atlas_canvas, preferred)

    @objc.python_method
    def _toggle_advanced_edges(self, enabled, *, confirm=True):
        enabled = bool(enabled)
        settings = self.settings_store.current()
        if not enabled and confirm and profiles.has_own_custom_zones(settings):
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr("Switch off Advanced edges?"))
            alert.setInformativeText_(tr(
                "Your custom edge segments will be paused — not deleted. "
                "If you turn Advanced edges back on later, they will come straight back."))
            alert.addButtonWithTitle_(tr("Switch off Advanced edges"))
            alert.addButtonWithTitle_(tr("Keep Advanced edges"))
            def finish(response):
                if response == AppKit.NSAlertFirstButtonReturn:
                    self._apply_advanced_edges(False)
                else:
                    page = getattr(self, "crossing_page", None)
                    if page is not None and hasattr(page, "advanced_edges_switch"):
                        old_cb = page.advanced_edges_switch.on_change
                        page.advanced_edges_switch.on_change = None
                        try:
                            page.advanced_edges_switch.value = True
                        finally:
                            page.advanced_edges_switch.on_change = old_cb
            if self.window is not None:
                alert.beginSheetModalForWindow_completionHandler_(self.window, finish)
            else:
                finish(AppKit.NSAlertFirstButtonReturn)
            return
        self._apply_advanced_edges(enabled)

    @objc.python_method
    def _apply_advanced_edges(self, enabled):
        self._profile_event(crossing_state.set_advanced_edges, bool(enabled))

    @objc.python_method
    def _dismiss_advanced_upgrade_notice(self):
        self._profile_event(crossing_state.dismiss_advanced_upgrade_notice)

    @objc.python_method
    def _reset_custom_zones(self, *, confirm=True):
        if self.atlas_canvas.read_only:
            return
        if confirm and self.window is not None:
            alert = AppKit.NSAlert.alloc().init()
            alert.setAlertStyle_(AppKit.NSAlertStyleWarning)
            alert.setMessageText_(tr("Reset all custom edges?"))
            alert.setInformativeText_(tr(
                "This permanently removes your custom edge segments. "
                "Automatic touching edges and Easy overrides stay."))
            alert.addButtonWithTitle_(tr("Reset custom edges"))
            alert.addButtonWithTitle_(tr("Cancel"))
            def finish(response):
                if response == AppKit.NSAlertFirstButtonReturn:
                    self._reset_custom_zones(confirm=False)
            alert.beginSheetModalForWindow_completionHandler_(self.window, finish)
            return
        self._profile_event(crossing_state.reset_custom_zones)

    def _clear_drawing_from_map(self, computer):
        own = self.own_id()
        peer = (getattr(self, "_computer_selected", None) or self.chosen_peer) if computer == own else computer
        empty_hint = tr("This computer has no drawn crossing path.")
        hint = (self.atlas_canvas_hint
                if (getattr(getattr(self, "crossing_page", None), "arranging", False)
                    and not getattr(self.atlas_canvas, "easy_mode", False))
                else self.edge_tool_note)
        if not peer or peer == own:
            self._clear_hint_peer = None
            hint.set(empty_hint)
            return False
        entry = next((item for item in self.settings_store.current().get("peers", [])
                      if item.get("id") == peer), None)
        from core import drawn
        if not entry or not drawn.read(entry.get("drawn")):
            self._clear_hint_peer = peer
            hint.set(empty_hint)
            return False
        self._clear_hint_peer = None
        removed = self._ledger_clear_drawing(peer)
        if removed:
            hint.set(tr("Clear: click a computer to remove its drawn crossing path."))
        return removed

    @objc.python_method
    def _write_drawing(self, peer, drawing):
        try:
            self.controller.crossing_event(crossing_state.draw, peer, drawing, **self._crossing_args())
        except (SettingsError, OSError, KeyError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
        self._load_ways()
        self._reflect()

    @objc.python_method
    def _reach(self, peer, settings=None):
        """`core.ways.reach` for one machine, kept until the settings or who is live change: the status
        tick refreshes the ledger and the map every 0.4 s, and each answer is several compiles."""
        settings = settings or self._view_settings()
        args = self._crossing_args()
        if self._editing_other():
            args["platform"] = profiles.view_platform(self.settings_store.current(), self.viewed_machine)
            args["capable"] = set(settings.get("layout", {}))
        ids = [entry.get("id") for entry in settings.get("peers", [])]
        stamp = (repr(settings), args["platform"], frozenset(args["capable"] or ()),
                 tuple(bool(args["live"](ident)) for ident in ids), tuple(bool(args["gone"](ident)) for ident in ids))
        if getattr(self, "_reach_stamp", None) != stamp:
            self._reach_stamp, self._reach_held = stamp, {}
        if peer not in self._reach_held:
            self._reach_held[peer] = core_ways.reach(settings, peer, platform=args["platform"],
                                                     capable=args["capable"], live=args["live"], gone=args["gone"])
        return copy.deepcopy(self._reach_held[peer])

    @objc.python_method
    def _ledger_side(self, peer, side):
        """A side chip: the contact side toggles Edge as a whole; a free side is added (turning Edge on
        if it was off), one that wraps is removed, and a kept one turns Edge back on or is removed."""
        settings = self._view_settings()
        entry = next((item for item in settings["peers"] if item["id"] == peer), None)
        if entry is None or entry.get("left_out") or entry.get("in_use", True) is False:
            return
        state = self._reach(peer, settings)["sides"][side]["state"]
        if state == "contact":
            return self._ledger_edge(peer)
        held = core_ways.ways(settings, peer)
        edge_on = bool(set(held["methods"]) & {"edge", "part"})
        edges = [item for item in core_ways.EDGES if item in held["edges"] and item != side]
        if state == "kept" and not edge_on:
            self._write_ways(peer, edge=True)
        elif state == "free":
            self._write_ways(peer, edges=[item for item in core_ways.EDGES if item in edges + [side]],
                             **({} if edge_on else {"edge": True}))
        elif state in ("on", "kept"):
            self._write_ways(peer, edges=edges)

    @objc.python_method
    def _ledger_corner(self, peer, corner):
        """A corner button: several may be on; another machine's, or one with no side contact to leave
        from, is refused without a write (a corner already on can always be taken off)."""
        settings = self._view_settings() if hasattr(self, "viewed_machine") else self.settings_store.current()
        entry = next((item for item in settings["peers"] if item["id"] == peer), None)
        if entry is None or entry.get("left_out") or entry.get("in_use", True) is False:
            return
        held = core_ways.ways(settings, peer)
        if corner not in held["corners"]:
            if self._reach(peer, settings)["corners"][corner]["state"] != "free":
                return
        chosen = [item for item in core_ways.CORNERS if (item in held["corners"]) != (item == corner)]
        self._write_ways(peer, corners=chosen)

    @objc.python_method
    def _ledger_notch(self, peer, enabled):
        settings = self._view_settings() if hasattr(self, "viewed_machine") else self.settings_store.current()
        entry = next((item for item in settings["peers"] if item["id"] == peer), None)
        has_notch = (self.settings_store.current()["crossing_desk"].get("status", {}).get(
                     self.viewed_machine, {}).get("value", {}).get("platform") == "mac"
                     if hasattr(self, "viewed_machine") and self._editing_other() else self.has_notch)
        if (has_notch and entry and not entry.get("left_out")
                and entry.get("in_use", True) is not False):
            self._write_ways(peer, notch=enabled)
            self._reflect()
    @objc.python_method
    def _ledger_notch_return(self, peer, enabled):
        if self.has_notch or self._editing_other():
            self._write_ways(peer, notch_return=enabled)

    @objc.python_method
    def _atlas_third(self, peer, part):
        if part in core_ways.CORNERS:
            self._ledger_corner(peer, part)
        else:
            self._ledger_edge(peer, part)
    @objc.python_method
    def _shortcut_module(self):
        module = widgets.Module()
        self.shortcut_same_switch = self._make_same_switch("shortcut", N_("Share switching shortcuts across computers"))
        self.shortcut_same_marker = self._same_marker("shortcut")
        header = widgets.stack(vertical=False, spacing=12)
        header.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        eyebrow = widgets.eyebrow(tr("Shortcut"))
        widgets.squeeze(eyebrow, AppKit.NSLayoutPriorityRequired)
        widgets.add(header, eyebrow, full_width=False)
        widgets.add(header, widgets.squeeze(widgets.hug(widgets.box(), 1), 1), full_width=False)
        widgets.hug(self.shortcut_same_switch.view)
        widgets.add(header, self.shortcut_same_switch.view, full_width=False)
        module.add(header)
        module.add(self.shortcut_same_marker.view)
        self.method_boxes = {"shortcut": widgets.WayTile(tr("Enable the switching key"), on_change=lambda on: self._way_toggled("shortcut", on))}
        module.add(self.method_boxes["shortcut"].view)
        self.key_recorder = widgets.KeyRecorder(
            "alt_r", on_change=self._trigger_chosen, hint=tr(widgets.KeyRecorder.HINT),
            recording_title=tr(widgets.KeyRecorder.RECORDING_TITLE),
            recording_hint=tr(widgets.KeyRecorder.RECORDING_HINT),
        )
        module.add(self.key_recorder.view)
        self.style_select = widgets.Segmented([("double_tap", tr("Double-tap")), ("hold", tr("Hold"))], on_change=self._changed)
        module.add(widgets.field_row(tr("How you press it"), self.style_select.view)[0])
        self.shortcut_goes_to = widgets.Segmented(
            [("last", tr("Last computer")), ("next", tr("Next in order")), ("ticked", tr("Next among ticked"))],
            columns=3, on_change=self._shortcut_destination_changed,
        )
        self.shortcut_goes_to.cap = max(widgets.attributed(title, theme.TYPE["small"]).size().width + 24
                                       for _value, title in self.shortcut_goes_to.choices) * 3
        self.shortcut_goes_to.cap_constraint.setConstant_(self.shortcut_goes_to.cap)
        self.shortcut_goes_to.preference.setConstant_(self.shortcut_goes_to.cap)
        module.add(widgets.field_row(tr("Shortcut goes to"), self.shortcut_goes_to.view)[0])
        self.home_chord = widgets.JumpKeyRecorder(
            "ctrl+alt+shift+h", on_change=self._home_chord_changed,
            on_arm=self._jump_arming,
            hint=tr("Always return keyboard, media keys and pointer to This Mac"),
            recording_title=tr("Press a key combination…"),
            recording_hint=tr("Click again to cancel"),
        )
        self.home_shortcut_module = widgets.Module()
        # Beside Way home and Mouse shortcuts in the Getting back section, this panel names itself too.
        self.home_shortcut_module.add(widgets.Label(tr("Emergency return shortcut"), theme.TYPE["body"], 600).view)
        self.home_shortcut_module.add(self.home_chord.view)
        self.home_shortcut_module.add(widgets.note(tr("This keyboard shortcut is always local. Media-key combinations are not used because keyboards report them inconsistently.")).view)
        self.shortcut_cycle_note = widgets.note()
        # The figure sits on the ruler's own line, so it reads as the ruler's value rather than as
        # a heading for the whole module, and the two hide together under Hold.
        self.double_tap_head = widgets.stack(spacing=6)
        figure, self.double_tap_numeral = self._numeral("ms")
        caption, _ = widgets.field_row(tr("Time between taps"), figure)
        widgets.add(self.double_tap_head, caption)
        # The stored window runs 50 to 2000 ms, but only about 150 to 600 is useful, so the ruler
        # shows 50 to 1000 on a square-root scale; a stored value past 1000 pins the thumb.
        self.double_tap_ruler = widgets.Ruler(
            50, 1000, (50, 150, 300, 600, 1000), step=10, scale="sqrt", minor=20, on_change=self._double_tap_moved,
            title=tr("Time between taps"),
        )
        widgets.add(self.double_tap_head, self.double_tap_ruler.view)
        self.style_hint = widgets.note()
        module.add(feature_details.disclosure(N_("Timing and switching details"),
            self.double_tap_head, self.shortcut_cycle_note.view, self.style_hint.view))
        return module

    @objc.python_method
    def _media_receive_changed(self, enabled):
        cfg = self.controller.cfg
        peers = getattr(self, "_media_peers", None) or getattr(self, "_desktop_media_peers", lambda: ())()
        policy, sources = key_routes.receive_settings(
            cfg.crossing["media_policy"], cfg.key_route_sources, peers, enabled)
        self._save_key_routes(sources=sources, media_direction="receive", media_policy=policy)

    @objc.python_method
    def _shortcut_destination_changed(self, *_ignored):
        self._show_shortcut_destination_note()
        self._changed()

    @objc.python_method
    def _home_chord_changed(self, value):
        with self.controller._cfg_lock:
            self.controller.cfg.crossing["home_chord"] = value
        self._changed()

    @objc.python_method
    def _show_shortcut_destination_note(self):
        if not hasattr(self, "shortcut_cycle_note"):
            return
        mode = self.shortcut_goes_to.value or "last"
        hold = self.style_select.value == "hold"
        if mode == "last":
            note = tr("With Hold, input goes to the last computer.")
        elif hold and mode == "ticked":
            note = tr("With Hold, input goes to the first ready computer in order. Choose which computers join the cycle with the tick boxes on their tiles.")
        elif hold:
            note = tr("With Hold, input goes to the first ready computer in order.")
        elif mode == "ticked":
            note = tr("The order follows the tiles from top to bottom, then left to right. This Mac is always in the cycle. Choose which computers join the cycle with the tick boxes on their tiles.")
        else:
            note = tr("The order follows the tiles from top to bottom, then left to right. This Mac is always in the cycle.")
        self.shortcut_cycle_note.set(note)

    @objc.python_method
    def _show_trigger_conflict(self, note):
        self._trigger_conflict = note
        if note and "crossing" in self.pages:
            self.style_hint.set(note, ink="amber")

    @objc.python_method
    def _trigger_chosen(self, key):
        try:
            core_ways.check_trigger_key(self.settings_store.current(), key)
        except ValueError as exc:
            self.key_recorder.set_value(self.controller.cfg.trigger_key)
            self._show_trigger_conflict(tr(str(exc)))
            return
        self._show_trigger_conflict("")
        self._changed()

    @objc.python_method
    def _ignored_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Stays on this Mac")))
        self.ignored_entries = []
        self.ignored_list = widgets.stack(spacing=6)
        module.add(self.ignored_list)
        self.ignored_empty = widgets.note(tr("No exceptions. All keys and buttons follow input."))
        module.add(self.ignored_empty.view)
        self.ignored_recorder = widgets.IgnoredRecorder(
            KEY_NAME_TO_CODE.get(self.controller.cfg.trigger_key), on_recorded=self._add_ignored,
            title=tr(widgets.IgnoredRecorder.TITLE),
            recording_title=tr(widgets.IgnoredRecorder.RECORDING_TITLE),
            hint=tr(widgets.IgnoredRecorder.HINT),
            recording_hint=tr(widgets.IgnoredRecorder.RECORDING_HINT),
        )
        module.add(widgets.field_row(None, self.ignored_recorder.view, compact=True, balanced=False)[0])
        self.ignored_status = widgets.note()
        module.add(self.ignored_status.view)
        self.ignored_status.view.setHidden_(True)
        self._render_ignored()
        module.add(widgets.note(tr(
            "Keep a mouse's back button for the local browser, or a volume key for this computer's speakers."
        )).view)
        return module

    @objc.python_method
    def _render_ignored(self):
        self.ignored_list.setHidden_(not self.ignored_entries)
        for view in list(self.ignored_list.arrangedSubviews()):
            self.ignored_list.removeArrangedSubview_(view)
            view.removeFromSuperview()
        for entry in self.ignored_entries:
            # One quiet row per entry, as on Windows: the name, and a small Remove that does not
            # outweigh it.
            title = ignored_titles.entry_title(entry)
            chip = widgets.box("well", "rule", theme.RADIUS["field"])
            name = widgets.Label(title, theme.TYPE["small"], 600, mono=True)
            remove = widgets.pressable(lambda entry=entry: self._remove_ignored(entry), radius=theme.RADIUS["field"])
            # Translators: {name} is the machine name.
            remove.setAccessibilityLabel_(tr("Remove {name}").format(name=title))
            remove_word = widgets.Label(tr("Remove"), theme.TYPE["small"], ink="ink_2")
            remove.addSubview_(remove_word.view)
            widgets.pin(remove_word.view, remove, (7, 10, 7, 10))
            line = widgets.stack(vertical=False, spacing=10)
            line.addArrangedSubview_(name.view)
            line.addArrangedSubview_(remove)
            widgets.hug(name.view, AppKit.NSLayoutPriorityDefaultLow)
            chip.addSubview_(line)
            widgets.pin(line, chip, (2, 12, 2, 2))
            widgets.add(self.ignored_list, chip)
        self.ignored_empty.view.setHidden_(bool(self.ignored_entries))

    @objc.python_method
    def _ignored_said(self, message):
        self.ignored_status.set(message)
        motion.set_hidden(self.ignored_status.view, not message)

    @objc.python_method
    def _add_ignored(self, entry):
        if entry is None:
            self._ignored_said(tr("That key is the shortcut; it always stays with Beamer."))
            return
        if entry in self.ignored_entries:
            return
        self.ignored_entries.append(entry)
        self._ignored_said("")
        self._render_ignored()
        self._changed()

    @objc.python_method
    def _remove_ignored(self, entry):
        self.ignored_entries.remove(entry)
        self._ignored_said("")
        self._render_ignored()
        self._changed()

    @objc.python_method
    def _on_screen_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("On screen")))
        self.glow_box = widgets.Switch(tr("Animate crossings on this Mac"), on_change=self._changed)
        module.add(self.glow_box.view)
        module.add(self._own_note())
        module.add(widgets.note(tr(
            "Turns crossing and landing animations on or off on this screen. Saved style choices stay in place."
        )).view)
        self.landing_box = widgets.Switch(tr("Show an animation at shortcut arrivals"), on_change=self._changed)
        self.landing_row = widgets.stack(spacing=8)
        widgets.add(self.landing_row, self.landing_box.view)
        widgets.add(self.landing_row, widgets.note(tr(
            "For shortcut, menu and jump arrivals; requires Animate crossings on this Mac."
        )).view)
        module.add(self.landing_row)
        return module

    @objc.python_method
    def _notch_row(self):
        """The notch's own styles, which play at the notch in place of Glow and Beam: under Show at,
        shown while it is at the notch. Named apart from Classic Beam, which is the edge's line."""
        row = widgets.stack(spacing=12)
        widgets.add(row, widgets.label(tr("Notch style"), theme.TYPE["note"], 600, ink="ink_2"))
        self.notch_style_select = widgets.Segmented(
            [("beam", tr("Outline")), ("island", tr("Island"))], on_change=self._changed)
        self.notch_style_select.view.setAccessibilityLabel_(tr("Notch style"))
        widgets.add(row, self.notch_style_select.view)
        self.notch_after_select = widgets.Segmented(
            [(600, "0.6 s"), (1200, "1.2 s"), (2000, "2 s"), (3000, "3 s")], on_change=self._changed
        )
        widgets.add(row, widgets.field_row(tr("Notch afterglow"), self.notch_after_select.view)[0])
        widgets.add(row, widgets.note(tr("How long the notch keeps animating after the pointer crosses.")).view)
        widgets.add(row, self._own_note())
        self.notch_note = widgets.note()
        widgets.add(row, self.notch_note.view)
        return row

    @objc.python_method
    def _follow_banner(self):
        """Shown at the top of Style while this Mac follows another machine's design, whose
        followed controls are locked until Stop following (settings_sync.follow_lock)."""
        self.follow_banner = widgets.stack(spacing=8)
        self.follow_banner.setWantsLayer_(True)
        widgets.paint(self.follow_banner, "well", "rule", theme.RADIUS["button"])
        self.follow_banner.setEdgeInsets_(AppKit.NSEdgeInsetsMake(10, 12, 10, 12))
        self.follow_banner_label = widgets.Label("", theme.TYPE["body"], 600, wrap=True)
        widgets.add(self.follow_banner, self.follow_banner_label.view)
        self.stop_follow_button = widgets.Button(tr(settings_sync.STOP_FOLLOWING), self, "stopFollowing:", scale="small")
        widgets.add(self.follow_banner, self.stop_follow_button.view, full_width=False)
        self.follow_banner.setHidden_(True)
        return self.follow_banner

    def stopFollowing_(self, _sender):
        self._set_design_follow("")

    @objc.python_method
    def _lock_followed_design(self, entry, name):
        """Followed controls dimmed and deaf while `entry` is followed; the local ones stay live."""
        if not hasattr(self, "follow_banner"):
            return
        locked = entry is not None
        self._design_locked = locked
        for control in (self.glow_style_select, self.switch_style_select, self.glow_colour_select, self.custom_colour_editor,
                        self.length_select, self.size_select, self.frame_rate_select, self.landing_box):
            control.set_enabled(not locked)
        if hasattr(self, "depth_handle"):
            self.depth_handle.setEnabled_(self.size_select.slider.isEnabled())
        self.landing_box.set_enabled(self.glow_box.value and not locked)
        self.follow_banner_label.set(settings_sync.following_banner(name) if locked else "")
        self.follow_banner.setHidden_(not locked)
        if hasattr(self, "_design_library_sheet"):
            self._design_library_sheet.refresh()
        self._refresh_colour_role()

    @objc.python_method
    def _edge_module(self):
        """A live preview followed by one scrolling register of Design controls."""
        module = widgets.Module()
        from design_studio import StyleSheet, TriggerBar
        self.style_for_select = TriggerBar(self._design_moment_changed)
        self.current_design_name = widgets.Label("", theme.TYPE["body"], 600, wrap=True)
        self.style_preview_hint = widgets.note(tr("Choose an animation, then adjust its colour and timing."), ink="ink_2")
        self.design_browse = widgets.stack(spacing=12)
        libraries = widgets.stack(spacing=0)
        self.design_library = libraries
        details = widgets.stack(spacing=8)
        self.design_preview_details = details
        self.design_preview_stage = details
        yield
        self.design_preview = previews.library_still(self)
        self.effect_stills.append(self.design_preview)
        widgets.add(details, self.design_preview)
        replay = widgets.Button(tr("Replay preview"), self, "replayDesign:", scale="small")
        self._preview_hover = previews._HoverOwner.alloc().init()
        self._preview_hover.entered = lambda: self.tile_hover.enter(self.design_preview)
        self._preview_hover.exited = lambda: self.tile_hover.leave(self.design_preview)
        options = (AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveInActiveApp
                   | AppKit.NSTrackingInVisibleRect)
        self.design_preview.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            AppKit.NSZeroRect, options, self._preview_hover, None))
        yield
        self.glow_style_select = yield from StyleSheet.prepare(
            pages.style_groups(self.effects_ready), self._style_picked,
            lambda key: self._family_preview(key, False), on_favourites_change=self._changed)
        yield
        self.switch_style_select = yield from StyleSheet.prepare(
            pages.switch_style_groups(self.effects_ready), self._changed,
            lambda key: self._family_preview(key, True), on_favourites_change=self._changed)
        for library in (self.glow_style_select, self.switch_style_select):
            for key, (cell, _words) in library.cells.items():
                self.tile_hover.track(cell, library.previews[key])
        yield
        self.crossing_styles_box = closed_rows.keep_out(self.glow_style_select.view)
        self.switch_styles_box = closed_rows.keep_out(self.switch_style_select.view)
        widgets.add(libraries, self.crossing_styles_box)
        widgets.add(libraries, self.switch_styles_box)
        self.chosen_box = widgets.stack(spacing=6)
        self.effect_name = widgets.Label("", theme.TYPE["body"], 600, wrap=True)
        widgets.add(self.chosen_box, self.effect_name.view)
        self.effect_blurb = widgets.note()
        widgets.add(details, self.chosen_box)
        widgets.add(details, self.effect_blurb.view)
        widgets.add(details, replay.view, full_width=False)
        yield
        self.shake_animation = widgets.Segmented(
            (("standard", tr("Standard")), ("cloud-dust", tr("Cloud dust")),
             ("firefly-flick", tr("Firefly flick"))),
            on_change=self._shake_animation_changed,
        )
        self.shake_animation.view.setAccessibilityLabel_(tr("Shake animation"))
        widgets.add(details, self.shake_animation.view, full_width=False)
        self.design_inspector = widgets.stack(spacing=12)
        widgets.add(self.design_inspector, self._follow_banner())
        editor = self.design_inspector
        widgets.add(editor, details)
        self.effect_method_select = widgets.MenuChoice(
            [(key, tr(name)) for key, name in previews.STAGE_METHODS], on_change=self._place_picked,
            label=tr("Preview at"), width=124, fit_text=True)
        self.effect_method_select.value = self.place = "edge"
        self.effect_method_view = widgets.field_row(tr("Preview at"), self.effect_method_select.view)[0]
        widgets.add(editor, self.effect_method_view)
        yield
        self.place_note = widgets.note()
        self.notch_row = closed_rows.keep_out(self._notch_row())
        # Every style and every switch plays at this length, so it follows the tiles either way.
        self.length_select = _DesignSliderChoice(tr("Animation duration"), 25, 250, 5, 100, (0.5, 1.0, 2.0),
                                                 effects.LENGTHS, self._design_slider_changed,
                                                 tr("Changes how long the effect plays. 100% uses the style’s usual duration."))
        size_min = round(effects.MIN_EFFECT_SIZE_FRACTION * 1000)
        size_max = round(effects.MAX_EFFECT_SIZE_FRACTION * 1000)
        self.size_select = _DesignSliderChoice(tr("Animation depth"), size_min, size_max, 1, 1000,
                                               (0.03, 0.045, 0.06, 0.08,
                                                effects.MAX_EFFECT_SIZE_FRACTION),
                                               effects.SIZES, self._design_slider_changed,
                                               tr("Sets how far the artwork extends inward, as a percentage of the shorter screen edge."))
        self.length_readout = design_readout()
        self.size_readout = design_readout()
        self.length_row = design_slider_row(tr("Animation duration"), self.length_select, self.length_readout)
        self.size_row = design_slider_row(tr("Animation depth"), self.size_select, self.size_readout)
        self.frame_rate_select = widgets.MenuChoice(
            tuple((value, tr(name)) for value, name, _divisor in effects.FRAME_RATES),
            on_change=self._changed, label=tr("Animation frame rate"), width=124, fit_text=True,
        )
        yield
        self.colour_module = yield from self._colour_module()
        yield
        self._shuffle_module = self._surprise_module()
        timing = widgets.stack(spacing=10)
        widgets.add(timing, self.length_row)
        widgets.add(timing, self.size_row)
        widgets.add(editor, timing)
        widgets.add(editor, self.notch_row)
        widgets.add(editor, self.place_note.view)
        self.design_sections = []
        module.add(self.design_browse)
        self.design_browse.widthAnchor().constraintEqualToAnchor_(module.body.widthAnchor()).setActive_(True)
        return module

    @objc.python_method
    def _save_design_browser(self, scope, state):
        from core import design_browser
        try:
            with self.settings_store.lock:
                settings = dict(self.settings_store.current())
                saved = settings.get(design_browser.SETTING, {})
                saved = dict(saved) if isinstance(saved, dict) else {}
                saved[scope] = state
                settings[design_browser.SETTING] = saved
                self.settings_store.save_settings(settings)
        except (SettingsError, OSError) as exc:
            self.logger.warning("Could not save design catalogue preferences: %s", exc)

    @objc.python_method
    def _family_preview(self, key, switching):
        options = dict(pace=lambda: self.length_select.numeric_value(),
                       effect_size=lambda: self.size_select.value,
                       effect_size_fraction=lambda: self.size_select.numeric_value())
        if switching:
            sample = [None, None]
            def resolve():
                selected = key()
                crossing = self.glow_style_select.value or 'glow'
                if selected != 'random':
                    return effects.switch_effect(selected, crossing)
                if sample[0] != crossing:
                    sample[:] = [crossing, effects.switch_effect('random', crossing)]
                return sample[1]
            picture = previews.switch_still(
                resolve,
                lambda: self._preview_colour(True), self.logger, **options)
        else:
            picture = previews.effect_still(key, lambda: self.glow_colour_select.value,
                                            self.logger, place=lambda: self.place, notch_owner=self, **options)
        self.effect_stills.append(picture)
        return picture


    @objc.python_method
    def _displayed_effect(self):
        switching = self.style_for_select.value == "switch"
        library = self.switch_style_select if switching else self.glow_style_select
        choice = library.preview_value or library.value
        if switching:
            if choice == "random":
                key = (choice, self.glow_style_select.value)
                if key != getattr(self, "_random_preview_key", None):
                    self._random_preview_key = key
                    self._random_preview_effect = effects.switch_effect("random", self.glow_style_select.value or "glow")
                return self._random_preview_effect
            self._random_preview_key = None
            return effects.switch_effect(choice or "match", self.glow_style_select.value or "glow")
        return effects.preview_effect(choice or "glow") or effects.CLASSIC["glow"]

    def replayDesign_(self, _sender):
        self.glow_style_select.cancel()
        self.switch_style_select.cancel()
        self.tile_hover.stop()
        if previews.on_screen(self.design_preview):
            self.tile_hover.enter(self.design_preview, immediate=True)

    @objc.python_method
    def place_note_text(self, style, place, methods):
        return pages.place_note(style if self.effects_ready else "glow", place, methods, self.has_notch)

    @objc.python_method
    def _place_picked(self, place):
        """Every tile shows its style at `place`."""
        self._place_chosen = True
        self.place = place
        self._reflect()

    @objc.python_method
    def _colour_module(self):
        from design_page_model import shortcut_colour
        from colour_packs import ColourPacks
        body = widgets.stack(spacing=8)
        self._colour_sources = {"crossing": "named", "switch": "named"}
        self._colour_drafts = {}
        self.colour_title = widgets.Label(tr("Colour"), theme.TYPE["body"], 600, wrap=True)
        self.colour_role_note = widgets.note()
        widgets.add(body, self.colour_title.view)
        widgets.add(body, self.colour_role_note.view)
        self.colour_unlock_button = widgets.action_button(tr("Use a colourable animation"), self._unlock_colour, scale="small")
        widgets.add(body, self.colour_unlock_button.view, full_width=False)
        self.colour_source_select = widgets.Segmented(
            [("named", tr("Colour packs")), ("custom", tr("Custom colour"))],
            on_change=self._colour_source_changed)
        self.colour_source_select.view.setAccessibilityLabel_(tr("Colour source"))
        widgets.add(body, self.colour_source_select.view, full_width=False)
        self.glow_colour_select = yield from ColourPacks.prepare(self._preset_colour_chosen)
        self.shortcut_colour_select = yield from ColourPacks.prepare(
            lambda value: self._shortcut_colour_chosen(value, True))
        self.shortcut_colour_match = widgets.Switch(tr("Use Crossing colour"), self._shortcut_colour_match_changed)
        widgets.add(body, self.shortcut_colour_match.view)
        widgets.add(body, self.glow_colour_select.catalogue())
        widgets.add(body, self.shortcut_colour_select.catalogue())
        self.custom_colour_editor = CustomColourEditor(
            self._custom_colour_chosen, self._preview_custom_colour, self._revert_custom_colour)
        yield
        self.shortcut_custom_colour_editor = CustomColourEditor(
            self._shortcut_colour_chosen, self._preview_custom_colour, self._revert_shortcut_colour)
        widgets.add(body, closed_rows.keep_out(self.custom_colour_editor.view))
        widgets.add(body, closed_rows.keep_out(self.shortcut_custom_colour_editor.view))
        closed_rows.keep_out(self.shortcut_colour_select.view)
        self.shortcut_colour_select.value = shortcut_colour(self.controller.cfg.crossing)
        self.shortcut_colour_match.value = self.controller.cfg.crossing.get("shortcut_colour", "match") == "match"
        return body

    @objc.python_method
    def _colour_source_changed(self, value):
        moment = self.style_for_select.value
        self._colour_sources[moment] = value
        self._colour_drafts.pop(moment, None)
        self._refresh_colour_role()
        if value == "custom":
            editor = self.shortcut_custom_colour_editor if moment == "switch" else self.custom_colour_editor
            editor.preview()

    @objc.python_method
    def _preview_custom_colour(self, value):
        self._colour_drafts[self.style_for_select.value] = value
        self.design_preview.setNeedsDisplay_(True)
        self.replayDesign_(None)

    @objc.python_method
    def _unlock_colour(self):
        if getattr(self, "_design_locked", False):
            self.stopFollowing_(None)
            return
        target = getattr(self, "_design_target", None)
        if target and target[0] is not None and not self.design_custom_switch.value:
            self.design_custom_switch.value = True
            self._custom_design_changed(True)
            return
        moment = self.style_for_select.value
        if moment == "shake":
            self.style_for_select.value = "crossing"
            self._design_moment_changed("crossing")
            return
        if moment == "switch":
            if self.shortcut_colour_match.value:
                self.shortcut_colour_match.value = False
                self._shortcut_colour_match_changed(False)
                from design_page_model import colour_role
                if colour_role("switch", self.switch_style_select.value, self.glow_style_select.value)[0]:
                    self._reflect()
                    return
            self.switch_style_select.value = "locator"
            self._changed()
        else:
            self.glow_style_select.value = "glow"
            self._style_picked()
        self._reflect()

    @objc.python_method
    def _shortcut_colour_chosen(self, value, from_palette=False):
        if not self.shortcut_colour_select.enabled:
            return
        self.shortcut_colour_select.value = value
        self.shortcut_custom_colour_editor.load(value)
        self._colour_sources["switch"] = "custom" if custom_colours.valid(value) and not from_palette else "named"
        self._colour_drafts.pop("switch", None)
        self._changed()
        self.replayDesign_(None)

    @objc.python_method
    def _shortcut_colour_match_changed(self, enabled):
        if not enabled:
            self.shortcut_colour_select.value = self.glow_colour_select.value
        self._changed()

    @objc.python_method
    def _preview_colour(self, switching=None):
        switching = self.style_for_select.value == "switch" if switching is None else switching
        moment = "switch" if switching else "crossing"
        draft = getattr(self, "_colour_drafts", {}).get(moment)
        editor = self.shortcut_custom_colour_editor if switching else self.custom_colour_editor
        if draft and getattr(self, "_colour_sources", {}).get(moment) == "custom" and editor.enabled:
            return draft
        if switching and not self.shortcut_colour_match.value:
            return self.shortcut_colour_select.value
        return self.glow_colour_select.value

    @objc.python_method
    def _refresh_colour_role(self):
        from design_page_model import colour_role
        moment = self.style_for_select.value
        style = (self.shake_animation.value if moment == "shake" else
                 self.switch_style_select.value if moment == "switch" else self.glow_style_select.value)
        supported, note = colour_role(moment, style, self.glow_style_select.value)
        note = tr(note)
        target = getattr(self, "_design_target", None)
        override = not target or target[0] is None or self.design_custom_switch.value
        design_editable = not getattr(self, "_design_locked", False) and override
        editable = supported and design_editable
        if supported and not design_editable:
            note += " " + (tr("This design follows another computer. Choose None in Match design with to edit.") if override else
                           tr("Enable Custom design for this crossing to edit this default colour."))
        elif supported and moment == "switch" and self.shortcut_colour_match.value:
            note += " " + tr("Uses Crossing colour. Turn off Use Crossing colour to edit.")
        self.colour_title.set(text=tr("Colour") if editable else tr("Colour locked"))
        self.colour_role_note.set(text=note)
        switching = moment == "switch"
        inherited = switching and self.shortcut_colour_match.value
        custom = self._colour_sources.get(moment) == "custom"
        self.colour_source_select.value = "custom" if custom else "named"
        self.colour_source_select.set_enabled(editable and not inherited)
        self.colour_source_select.view.setHidden_(moment == "shake")
        self.glow_colour_select.view.setHidden_(switching or moment == "shake" or custom)
        motion.set_hidden_now(self.custom_colour_editor.view, switching or moment == "shake" or not custom)
        motion.set_hidden_now(self.shortcut_colour_select.view, not switching or custom)
        motion.set_hidden_now(self.shortcut_custom_colour_editor.view, not switching or not custom)
        self.shortcut_colour_match.view.setHidden_(not switching)
        locked = not editable or inherited
        self.colour_unlock_button.view.setHidden_(not locked)
        recovery = (tr("Stop following to edit colours") if getattr(self, "_design_locked", False) else
                    tr("Customise this crossing") if not override else
                    tr("Choose Crossing colours") if moment == "shake" else
                    tr("Edit shortcut colours") if inherited and supported else
                    tr("Switch to {style} to edit its colours").format(
                        style=tr("Ring") if moment == "switch" else tr("Glow")))
        self.colour_unlock_button.set_title(recovery)
        self.glow_colour_select.set_enabled(editable and moment == "crossing")
        self.custom_colour_editor.set_enabled(editable and moment == "crossing")
        self.shortcut_colour_match.set_enabled(editable and switching)
        self.shortcut_colour_select.set_enabled(editable and switching and not self.shortcut_colour_match.value)
        self.shortcut_custom_colour_editor.set_enabled(editable and switching and not self.shortcut_colour_match.value)
        if hasattr(self, "shuffle_styles_switch"):
            self._shuffle_module.setHidden_(moment != "crossing")
            self.shuffle_styles_switch.set_enabled(moment == "crossing" and design_editable)

    @objc.python_method
    def _surprise_module(self):
        crossing = self.controller.cfg.crossing
        self._playlist_shuffle_styles = (list(crossing.get("surprise_styles", []))
                                        if crossing.get("surprise_style_pool") == "selected" else None)
        section = widgets.stack(spacing=8)
        self.shuffle_styles_switch = widgets.Switch(
            tr("Shuffle crossing animations"), self._shuffle_styles_changed)
        widgets.add(section, self.shuffle_styles_switch.view)
        return section

    @objc.python_method
    def _shuffle_styles_changed(self, *_ignored):
        self._playlist_shuffle_styles = None
        self._changed()

    @objc.python_method
    def _style_picked(self, *_ignored):
        """A style chosen by hand is the design: shuffling on top of it would replace the pick at
        the next crossing, so the pick turns Shuffle styles off. Picked for one crossing, it makes
        that crossing's design custom."""
        target = getattr(self, "_design_target", None)
        if (target and target[0] is not None and not self.design_custom_switch.value
                and not getattr(self, "_design_locked", False)):
            self.design_custom_switch.value = True
            self._update_design_override_enabled()
            self.design_reset_button.view.setHidden_(False)
        if self.shuffle_styles_switch.value and not getattr(self, "_design_locked", False):
            self._playlist_shuffle_styles = None
            self.shuffle_styles_switch.value = False
        self._changed()

    @objc.python_method
    def _shuffle_favourites(self, styles):
        if getattr(self, "_design_locked", False):
            return
        if styles == []:
            self._playlist_shuffle_styles = None
            self.shuffle_styles_switch.value = False
        else:
            self._playlist_shuffle_styles = None if styles is None else list(styles)
            self.shuffle_styles_switch.value = True
            self.glow_box.value = True
        self._changed()

    @objc.python_method
    def _preset_colour_chosen(self, value):
        self.glow_colour_select.value = value
        self._colour_source_changed("named")
        self.custom_colour_editor.load(value)
        self._changed()
        self.replayDesign_(None)

    @objc.python_method
    def _revert_custom_colour(self, value):
        """Undo colour changes: back to the colour the editor opened on, a pack colour included."""
        if custom_colours.valid(value) and not self.glow_colour_select.holds(value):
            self._custom_colour_chosen(value)
        else:
            self._preset_colour_chosen(value)

    @objc.python_method
    def _revert_shortcut_colour(self, value):
        from_pack = not custom_colours.valid(value) or self.shortcut_colour_select.holds(value)
        self._shortcut_colour_chosen(value, from_pack)

    @objc.python_method
    def _custom_colour_chosen(self, value):
        self.glow_colour_select.value = value
        self.custom_colour_editor.load(value)
        self._colour_source_changed("custom")
        self._changed()
        self.replayDesign_(None)

    @objc.python_method
    def _trackpad_module(self):
        module = widgets.Module()
        self.haptics_box = widgets.Switch(tr("Feel trackpad ticks while pushing to cross"), on_change=self._changed)
        module.add(self.haptics_box.view)
        self.tick_steps_select = widgets.Segmented(
            [("quarters", tr("Every quarter")), ("halves", tr("Halfway")), ("breakthrough", tr("Only when through"))],
            on_change=self._changed,
        )
        ticks, _caption = widgets.field_row(tr("Ticks at"), self.tick_steps_select.view)
        self.tick_steps_pair = ticks
        module.add(ticks)
        # On the press, not the release: macOS plays nothing once the finger has left the trackpad.
        self.try_button = widgets.Button(tr("Test trackpad feedback"), self, "tryTick:", scale="small")
        self.try_button.view.sendActionOn_(AppKit.NSEventMaskLeftMouseDown)
        feel = widgets.stack(vertical=False, spacing=10)
        feel.addArrangedSubview_(self.try_button.view)
        feel.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        module.add(widgets.field_row(tr("Feel it"), feel)[0])
        self.tick_note = widgets.note()
        module.add(self.tick_note.view)
        return module

    def tryTick_(self, _sender):
        """A whole push in half a second, the ticks the chosen steps give and then the
        breakthrough, for as long as the finger stays on the trackpad."""
        if self.haptics is None:
            return
        ticks = {"quarters": 3, "halves": 1}.get(self.tick_steps_select.value, 0)
        for index in range(ticks):
            AppHelper.callLater(0.12 * index, self.haptics.tick)
        AppHelper.callLater(0.12 * ticks + 0.08, self.haptics.thud)

    @objc.python_method
    def _modifier_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Modifier keys")))
        self.modifier_select = widgets.Segmented(
            [("semantic", tr("Same shortcuts")), ("positional", tr("Same positions"))], on_change=self._changed
        )
        self.modifier_select.view.setAccessibilityLabel_(tr("Modifier keys"))
        module.add(self.modifier_select.view)
        self.modifier_note = widgets.note()
        module.add(self.modifier_note.view)
        return module

    @objc.python_method
    def _connection_module(self):
        module = widgets.Module()
        # The page edits the first machine paired; any other is changed by pairing it again.
        self.connection_note = widgets.note()
        module.add(self.connection_note.view)
        self.hide_switch = widgets.Switch(tr("Hide computer names and addresses"), on_change=self._set_hide_addresses)
        host_box, self.host_field = widgets.field(mono=False)
        secret_box, self.host_secret = widgets.field(secure=True, mono=False)
        secret_box.setHidden_(True)
        self.host_boxes = (host_box, secret_box)
        host_line = widgets.cap_field_width(widgets.stack(vertical=False, spacing=0), STATE_PILL_SIZE[0])
        for box in self.host_boxes:
            host_line.addArrangedSubview_(box)
            widgets.hug(box, AppKit.NSLayoutPriorityDefaultLow)
        module.add(widgets.field_row(tr("Address"), host_line, inline_padding=8)[0])
        for control in (self.host_field, self.host_secret):
            control.setAccessibilityLabel_(tr("Address"))
        port_box, self.port_field = widgets.field()
        widgets.cap_field_width(port_box, 112)
        module.add(widgets.field_row(tr("First paired computer's port"), port_box, label_max=None,
                                     inline_padding=8)[0])
        self.port_field.setAccessibilityLabel_(tr("First paired computer's port"))
        self.wake_state = widgets.Label("", theme.TYPE["small"])
        widgets.hug(self.wake_state.view, AppKit.NSLayoutPriorityDefaultHigh)
        module.add(widgets.field_row(tr("Wake-on-LAN"), self.wake_state.view)[0])
        self.wake_hint = widgets.note(setting_note=True)
        module.add(self.wake_hint.view)
        module.add(widgets.hairline())
        self.awdl_switch = widgets.Switch(
            tr("Pause AirDrop and Handoff discovery"), on_change=self._awdl_toggled)
        module.add(self.awdl_switch.view)
        module.add(widgets.note(
            tr("Reduce pointer stalls on Wi-Fi. Discovery resumes when Beamer disconnects or quits."),
            setting_note=True,
        ).view)
        self.awdl_status_label = widgets.Label("", theme.TYPE["small"], mono=True)
        widgets.hug(self.awdl_status_label.view, AppKit.NSLayoutPriorityDefaultHigh)
        module.add(widgets.field_row(tr("Wi-Fi AWDL status"), self.awdl_status_label.view)[0])
        self.awdl_setup_button = widgets.action_button(
            tr("Allow pausing AirDrop and Handoff…"), self._open_awdl_privilege_sheet, scale="small")
        self.awdl_revoke_button = widgets.action_button(
            tr("Revoke permission to pause AirDrop and Handoff…"), self._revoke_awdl_privilege, scale="small")
        widgets.hug(self.awdl_setup_button.view)
        widgets.hug(self.awdl_revoke_button.view)
        self.awdl_actions_row = widgets.stack(vertical=False, spacing=8)
        self.awdl_actions_row.addArrangedSubview_(self.awdl_setup_button.view)
        self.awdl_actions_row.addArrangedSubview_(self.awdl_revoke_button.view)
        module.add(self.awdl_actions_row, full_width=False)
        self.awdl_detail_note = widgets.note("")
        module.add(self.awdl_detail_note.view)
        module.add(widgets.hairline())
        self.local_control_switch = widgets.Switch(
            tr("Allow local control commands"), on_change=self._set_local_control_enabled)
        module.add(self.local_control_switch.view)
        self.local_control_status = widgets.note("", setting_note=True)
        module.add(self.local_control_status.view)
        module.add(widgets.hairline())
        line = widgets.stack(vertical=False, spacing=12)
        line.addArrangedSubview_(widgets.note(tr("A new address or port takes effect when you connect."), reading=False).view)
        line.addArrangedSubview_(widgets.Button(tr("Connect"), self, "connect:", style="primary").view)
        module.add(line)
        return module

    @objc.python_method
    def _awdl_toggled(self, on):
        enabled = bool(on)
        try:
            cfg = self.settings_store.save(
                config_to_raw(replace(self.controller.cfg, disable_awdl_while_linked=enabled))
            )
        except (SettingsError, config_module.ConfigError, OSError) as exc:
            self.logger.warning("Could not save AWDL setting: %s", exc)
            self.awdl_switch.value = bool(getattr(self.controller.cfg, "disable_awdl_while_linked", False))
            self._say(tr(str(exc)), "fault")
            return
        self.controller.update_config(cfg)
        awdl = getattr(self.controller, "awdl_controller", None)
        if enabled and awdl is not None and awdl.available:
            awdl.refresh_authorisation()
        self._refresh_awdl_ui()

    @objc.python_method
    def _open_awdl_privilege_sheet(self):
        awdl = getattr(self.controller, "awdl_controller", None)
        if awdl is None or not awdl.available:
            self._refresh_awdl_ui()
            return
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(tr("Allow Beamer to pause AirDrop and Handoff discovery?"))
        alert.setInformativeText_(tr(
            "macOS asks for administrator approval once. This allows Beamer to pause and restore AWDL while connected over Wi-Fi. You can revoke permission in Computers."
        ))
        alert.addButtonWithTitle_(tr("Continue to macOS approval…")).setKeyEquivalent_("")
        alert.addButtonWithTitle_(tr("Not now")).setKeyEquivalent_("\r")

        def finished(response):
            if response == AppKit.NSAlertFirstButtonReturn:
                self._run_awdl_privilege_action(awdl.grant_privilege)

        from setup_once_ui import show_alert
        show_alert(alert, AppKit.NSAlertSecondButtonReturn, finished)

    @objc.python_method
    def _revoke_awdl_privilege(self):
        awdl = getattr(self.controller, "awdl_controller", None)
        if awdl is None:
            return
        self._run_awdl_privilege_action(awdl.revoke_privilege)

    @objc.python_method
    def _run_awdl_privilege_action(self, action):
        def worker():
            result = action()
            AppHelper.callAfter(self._apply_awdl_privilege_result, result)

        threading.Thread(target=worker, name="BeamerAwdlAuth", daemon=True).start()

    @objc.python_method
    def _apply_awdl_privilege_result(self, result):
        if result.ok:
            self.awdl_detail_note.set("")
        elif not result.cancelled and result.error:
            self.awdl_detail_note.set(result.error, ink="fault")
        self._refresh_awdl_ui()

    @objc.python_method
    def _refresh_awdl_ui(self):
        if not hasattr(self, "awdl_switch"):
            return
        awdl = getattr(self.controller, "awdl_controller", None)
        enabled = bool(getattr(self.controller.cfg, "disable_awdl_while_linked", False))
        self.awdl_switch.value = enabled
        if awdl is None:
            self.awdl_switch.set_enabled(False)
            self.awdl_status_label.set(awdl_mac.status_text(awdl_mac.STATUS_UNAVAILABLE), ink="ink_3")
            self.awdl_setup_button.view.setHidden_(True)
            self.awdl_revoke_button.view.setHidden_(True)
            self.awdl_actions_row.setHidden_(True)
            self.awdl_detail_note.set("")
            return
        snap = awdl.snapshot(check_auth=False)
        available = snap.status != awdl_mac.STATUS_UNAVAILABLE
        self.awdl_switch.set_enabled(available)
        ink = ("signal" if snap.status == awdl_mac.STATUS_ACTIVE else
               "amber" if snap.status == awdl_mac.STATUS_NEEDS_PERMISSION else
               "fault" if snap.status == awdl_mac.STATUS_ERROR else "ink_3")
        self.awdl_status_label.set(awdl_mac.status_text(snap.status), ink=ink)
        has_rule = bool(snap.authorised or snap.rule_installed)
        show_setup = available and not snap.authorised
        show_revoke = available and has_rule
        self.awdl_setup_button.view.setHidden_(not show_setup)
        self.awdl_revoke_button.view.setHidden_(not show_revoke)
        self.awdl_actions_row.setHidden_(not (show_setup or show_revoke))
        if snap.last_error:
            self.awdl_detail_note.set(snap.last_error, ink="fault")
        else:
            self.awdl_detail_note.set("")

    @objc.python_method
    def _set_local_control_enabled(self, on):
        enabled = bool(on)
        try:
            cfg = self.settings_store.save(
                config_to_raw(replace(self.controller.cfg, local_control_enabled=enabled))
            )
        except (SettingsError, config_module.ConfigError, OSError) as exc:
            self.logger.warning("Could not save local control setting: %s", exc)
            self.local_control_switch.value = bool(getattr(self.controller.cfg, "local_control_enabled", True))
            self._say(tr(str(exc)), "fault")
            return
        self.controller.update_config(cfg)
        self._refresh_local_control_status()

    @objc.python_method
    def _refresh_local_control_status(self):
        if not hasattr(self, "local_control_switch"):
            return
        enabled = bool(getattr(self.controller.cfg, "local_control_enabled", True))
        self.local_control_switch.value = enabled
        if not feature_flags.LOCAL_CONTROL_ENABLED:
            self.local_control_status.set(tr("Local control is unavailable in this build."), ink="ink_3")
        elif enabled:
            self.local_control_status.set(tr(
                "Ready for local tools such as beamer_control and Stream Deck on this Mac."
            ), ink="ink_2")
        else:
            self.local_control_status.set(tr(
                "Local control commands are off. Local tools and Stream Deck cannot control this Mac."
            ), ink="ink_3")

    @objc.python_method
    def _language_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Language")))
        self.language_select = widgets.MenuChoice(
            [("auto", tr("Automatic")), *[(code, core_alpha.language_name(code, name))
                                          for code, name in LANGUAGES.items()]], on_change=self._set_language, width=240
        )
        self.language_select.popup.setAccessibilityLabel_(tr("Language"))
        module.add(widgets.field_row(tr("Language"), self.language_select.view, compact=True)[0])
        module.add(widgets.note(tr("Read Beamer in the system language or choose a language by its native name.")).view)
        self.language_note = widgets.note(tr("Beamer changes language when it next opens."))
        self.language_note.view.setHidden_(True)
        module.add(self.language_note.view)
        self.language_relaunch_button = widgets.Button(tr("Relaunch Beamer"), self, "relaunch:",
                                                       style="primary", full_width=True)
        self.language_relaunch_button.view.setHidden_(True)
        module.add(self.language_relaunch_button.view)
        return module

    @objc.python_method
    def _access_module(self):
        from setup_card import accessibility_pane_name, post_event_description
        module = widgets.Module()
        module.add(widgets.Label(tr("Access"), theme.TYPE["body"], 600).view)
        self.access_status, self.access_button = self._permission_row(
            module, accessibility_pane_name(), tr("Lets Beamer move this Mac's pointer and type on it when another computer drives."),
            "requestAccessibility:", tr("Request Accessibility access…"),
        )
        module.add(widgets.hairline())
        self.post_event_status, self.post_event_button = self._permission_row(
            module, tr("Control this Mac"), post_event_description(),
            "requestPostEvent:", tr("Request control access…"),
        )
        module.add(widgets.hairline())
        self.input_status, self.input_button = self._permission_row(
            module, tr("Input Monitoring"), tr("Lets Beamer read this keyboard and trackpad, to send them to another computer."),
            "requestInputMonitoring:", tr("Request Input Monitoring access…"),
        )
        module.add(widgets.hairline())
        self.system_audio_status, self.system_audio_button = self._permission_row(
            module, tr("System Audio Recording"), tr("Lets Beamer share this Mac's sound with a paired computer."),
            "requestSystemAudio:", tr("Request System Audio Recording access…"),
        )
        module.add(widgets.hairline())
        self.microphone_status, self.microphone_button = self._permission_row(
            module, tr("Microphone"), tr("Lets Beamer share your microphone when you turn on Share microphone."),
            "requestMicrophone:", tr("Request Microphone access…"),
        )
        module.add(widgets.hairline())
        module.add(widgets.eyebrow(tr("At login")))
        module.add(widgets.note(tr(
            "On the App page, turn on Start Beamer when you log in. If macOS needs approval, that page shows the status and opens Login Items settings."
        )).view)
        self.capture_status = widgets.note(reading=False)
        module.add(self.capture_status.view)
        self.relaunch_button = widgets.Button(tr("Relaunch Beamer"), self, "relaunch:", style="primary", full_width=True)
        self.relaunch_button.view.setHidden_(True)
        module.add(self.relaunch_button.view)
        return module

    @objc.python_method
    def _permission_row(self, module, name, purpose, action, button_title, beside=False):
        """`beside` puts the state on the name's line, for the setup card, where height is scarce."""
        line = widgets.stack(vertical=False, spacing=10)
        line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        words = widgets.stack(spacing=4)
        status = widgets.Label(tr("Required"), theme.TYPE["small"], mono=True, ink="amber", tracking=theme.STATE_TRACKING, upper=True)
        if beside:
            heading = widgets.stack(vertical=False, spacing=8)
            heading.addArrangedSubview_(widgets.Label(name, theme.TYPE["body"], 600).view)
            heading.addArrangedSubview_(status.view)
            heading.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
            widgets.add(words, heading)
            widgets.add(words, widgets.note(purpose).view)
        else:
            widgets.add(words, widgets.Label(name, theme.TYPE["body"], 600).view)
            widgets.add(words, widgets.note(purpose).view)
            widgets.add(words, status.view)
        line.addArrangedSubview_(widgets.hug(words, AppKit.NSLayoutPriorityDefaultLow))
        button = widgets.Button(button_title, self, action)
        line.addArrangedSubview_(button.view)
        module.add(line)
        return status, button

    @objc.python_method
    def _commit(self):
        bar = widgets.box("ground")
        self.commit_bar = bar
        self._footer_message = pages.footer(None)
        self._footer_ink = "ink_2"
        self.message_label = widgets.note(self._footer_message)
        line = widgets.stack(vertical=False, spacing=16)
        self.standard_commit_row = line
        line.addArrangedSubview_(self.message_label.view)
        # Without a slack view the line is as wide as the note (at most 560 pt), the bar and the
        # pane follow it, and the window can never be wider than the sidebar plus that: 773 pt.
        line.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        column = widgets.stack(spacing=0)
        widgets.add(column, line)
        bar.addSubview_(column)
        AppKit.NSLayoutConstraint.activateConstraints_([
            column.topAnchor().constraintEqualToAnchor_constant_(bar.topAnchor(), 12),
            bar.bottomAnchor().constraintEqualToAnchor_constant_(column.bottomAnchor(), 12),
            column.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(bar.leadingAnchor(), 16),
            bar.trailingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(column.trailingAnchor(), 16),
            column.centerXAnchor().constraintEqualToAnchor_(bar.centerXAnchor()),
        ])
        self.commit_width = column.widthAnchor().constraintEqualToConstant_(720)
        self.commit_width.setPriority_(499)
        self.commit_width.setActive_(True)
        return bar

    @objc.python_method
    def _say(self, message, ink="ink_2"):
        self._footer_message = message
        self._footer_ink = ink
        self.message_label.set(self._shown(message), ink=ink)
        self.commit_bar.setHidden_(not message)

    @objc.python_method
    def _setup_grants(self):
        return self._grant("accessibility"), self._grant("input_monitoring")

    @objc.python_method
    def _opening_page(self, last):
        from setup_card import setup_needs
        needs = setup_needs(self)
        if self.setup_flow.view(needs) is not None:
            return "readiness"
        return pages.opening_page(last, not needs["accessibility"], not needs["input_monitoring"],
                                  not needs["pair"], post_event=not needs["post_event"])

    @objc.python_method
    def show(self, page=None):
        self._refresh_update_notice()
        if self.activation_policy_handler is not None:
            self.activation_policy_handler(window_open=True)
        # Only the run's first open picks the page for setup; a reopen keeps the one it was on.
        if page is not None:
            self._sidebar_select(page)
        elif not self.opened:
            self._select_page(self._opening_page(None))
        else:
            self._select_page(self.page)
            self._collapse_page_disclosures(self.page)
        self.opened = True
        # Closed, the window stopped refreshing; bring it up to date before it is seen.
        self.refresh()
        self.window.makeKeyAndOrderFront_(None)
        if self.refresh_activity_handler is not None:
            self.refresh_activity_handler(visible=True)
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self._run_previews()

    @objc.python_method
    def _set_hide_addresses(self, on):
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, hide_addresses=bool(on))))
        except SettingsError as exc:
            self.logger.warning("Hide addresses not saved: %s", exc)
            return
        self.controller.update_config(cfg)
        self._show_host_field()
        self._pcs_key = None
        self._refresh_privacy()

    @objc.python_method
    def _refresh_privacy(self):
        self._refresh_design_targets()
        self._refresh_input_sources()
        self._refresh_key_routes()
        node_editor = getattr(self, "node_editor", None)
        if node_editor is not None:
            node_editor.refresh()
        if "crossing" in self.pages:
            self.local_actions_editor.refresh_machines()
            self.display_peer_editor.refresh()
        self.refresh()
        handler = getattr(self, "tray_privacy_handler", None)
        if handler is not None:
            handler()

    @objc.python_method
    def _set_language(self, language):
        try:
            cfg = self.settings_store.save(config_to_raw(replace(self.controller.cfg, language=language)))
        except SettingsError as exc:
            self.logger.warning("language setting not saved: %s", exc)
            return
        self.controller.update_config(cfg)
        self.language_note.view.setHidden_(False)
        self.language_relaunch_button.view.setHidden_(False)

    @objc.python_method
    def _show_host_field(self):
        """The address fields as dots while addresses are hidden, still editable."""
        hide = self.controller.cfg.hide_addresses
        changed = self._hide_addresses != hide
        self._hide_addresses = hide
        fields = []
        if "computers" in self.pages:
            fields.append((self.host_boxes, self.host_field, self.host_secret))
        if self.panel.sheet is not None:
            fields.append((self.panel.find_boxes, self.panel.find_field, self.panel.find_secret))
        for (plain_box, secret_box), plain, secret in fields:
            if hide == plain_box.isHidden():
                continue
            if hide:
                secret.setStringValue_(plain.stringValue())
            else:
                plain.setStringValue_(secret.stringValue())
            plain_box.setHidden_(hide)
            secret_box.setHidden_(not hide)
        if "computers" in self.pages and self.hide_switch.value != hide:
            self.hide_switch.value = hide
        if changed:
            if "crossing" in self.pages and self.atlas_canvas.last_announcement:
                self.atlas_canvas.last_announcement = ""
                self.atlas_canvas.setAccessibilityLabel_("")
            if hide and "computers" in self.pages:
                self.panel._cancel_rename(None)
                self.panel._own_rename_views[3].setStringValue_("")
        if "app" in self.pages:
            self.language_select.value = self.controller.cfg.language
        return changed

    @objc.python_method
    def _host_text(self):
        return (self.host_secret if self.controller.cfg.hide_addresses else self.host_field).stringValue()

    def connect_(self, _sender):
        """The Connection page's own commit: a new address, port or token has to reconnect, so it
        waits for the button rather than applying as it is typed."""
        if peerlist.first_desktop(self.settings_store.current()["peers"]) is None:
            self._say(tr("Pair a computer on Computers. Beamer connects automatically."), "fault")
            return
        raw = config_to_raw(self.controller.cfg)
        try:
            raw["host"] = self._host_text().strip()
            try:
                raw["port"] = int(self.port_field.stringValue().strip())
            except ValueError:
                raw["port"] = 0
            if not 1 <= raw["port"] <= 65535:
                self._say(tr("Enter a port number from 1 to 65535."), "fault")
                return
            if raw["host"] != self.controller.cfg.host:
                # What was learned belonged to the old address.
                raw["pc_name"] = ""
                raw["mac_address"] = ""
            cfg = self.settings_store.save(raw, pin_address=True)
        except (SettingsError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
            return
        self._say(tr("Saved. Connecting…"), "signal")
        self.controller.update_config(cfg)

    @objc.python_method
    def _apply_settings(self):
        """Writes every setting outside the Connection page and applies it without dropping the link:
        this Mac's own through the flat settings, the chosen machine's ways through `set_ways`."""
        self._save_pending = False
        from core import design_browser
        raw = config_to_raw(self.controller.cfg)
        before_setup = {field: raw.get(field) for field in ("keyboard_sync", "shared_pointer_mode")}
        try:
            crossing = raw["crossing"]
            if "features" in self.pages:
                raw["ignored_inputs"] = list(self.ignored_entries)
                raw["input_mode"] = self.input_mode_select.value
                raw["mouse_only"] = self.input_mode_select.value == "mouse"
                raw["independent_sources"] = self.independent_sources_switch.value
                raw["keyboard_source"] = self.source_choices["keyboard"].value
                raw["pointer_source"] = self.source_choices["pointer"].value
                raw["pointer_speed"] = self.pointer_ruler.value / 100
                raw["scroll_speed"] = self.scroll_ruler.value / 100
                raw["reverse_scroll"] = self.reverse_scroll_box.value
                raw["keyboard_sync"] = self.keyboard_sync_box.value
                raw["shared_pointer_mode"] = self.shared_pointer_box.value
                if self.modifier_select.value in config_module.KEY_MAP_STYLES:
                    raw["key_map"] = self.modifier_select.value
            if "crossing" in self.pages:
                raw["trigger_key"] = self.key_recorder.value
                raw["mouse_back_home"] = self.mouse_back_home_switch.value
                raw["home_pill"] = self.home_pill_switch.value
                raw["escape_home"] = self.escape_home_switch.value
                raw["mouse_forward_cycle"] = self.mouse_forward_cycle_switch.value
                raw["trigger_style"] = self.style_select.value
                raw["double_tap_ms"] = self.double_tap_ruler.value
                crossing.update({
                    "methods": self._methods_for(crossing["methods"]),
                    "resistance_px": self.resistance_ruler.value,
                    "block_while_dragging": self.dragging_box.value,
                    "cursor_centering": return_edge.normalise_cursor_centering(self.cursor_centering_select.value),
                    "centre_pointer_on_leave": bool(self.centre_pointer_on_leave_switch.value),
                    "shortcut_goes_to": self.shortcut_goes_to.value or "last",
                    "home_chord": self.home_chord.value,
                    "hold_full_screen": self.hold_box.value,
                    "own_screens_resistance": self.own_screens_resistance_box.value,
                    "own_screens_resistance_px": self.resistance_ruler.value,
                    "own_screens_hold_full_screen": self.hold_box.value,
                    "own_screens_drag_bypass": self.own_screens_drag_bypass_box.value,
                    "local_displays": self.local_displays_box.value,
                })
            appearance = self._loaded_appearance_selector()
            raw["appearance"] = (appearance.value if appearance is not None else self._appearance_choice) or "system"
            if "design" in self.pages:
                from design_page_model import DesignSelection
                design_values = DesignSelection(
                    self.glow_colour_select.value,
                    "match" if self.shortcut_colour_match.value else self.shortcut_colour_select.value,
                    self.style_for_select.value).save({})
                crossing.update({
                    "haptics": self.haptics_box.value,
                    "glow": self.glow_box.value,
                    "shortcut_arrival": self.landing_box.value,
                    "shortcut_arrival_style": self.switch_style_select.value or "match",
                    "notch_style": self.notch_style_select.value,
                    "notch_after_ms": self.notch_after_select.value,
                    "haptic_steps": self.tick_steps_select.value,
                    "glow_style": self.glow_style_select.value,
                    **design_values,
                    "effect_length": self.length_select.value or "normal",
                    "effect_size": self.size_select.value or "medium",
                    "effect_pace": self.length_select.numeric_value(),
                    "effect_size_fraction": self.size_select.numeric_value(),
                    "frame_rate": self.frame_rate_select.value or "display",
                    **design_browser.shuffle_values(self.shuffle_styles_switch.value,
                                                    getattr(self, "_playlist_shuffle_styles", None),
                                                    raw["crossing"].get("surprise_styles", [])),
                    "style_favourites": {"crossing": sorted(self.glow_style_select.favourites),
                                         "switch": sorted(self.switch_style_select.favourites)},
                })
                from core import crossing_designs
                if self._design_target and self._design_target[0] is not None:
                    for key in crossing_designs.OVERRIDE_KEYS:
                        raw["crossing"][key] = getattr(self.controller.cfg, "crossing", {}).get(key)
                    designs = raw["crossing"].get("crossing_designs", {})
                    if self.design_custom_switch.value:
                        values = {
                            "glow_style": self.glow_style_select.value,
                            "glow_colour": self.glow_colour_select.value,
                            "effect_pace": self.length_select.numeric_value(),
                            "effect_size_fraction": self.size_select.numeric_value(),
                            "effect_length": self.length_select.value or "normal",
                            "effect_size": self.size_select.value or "medium",
                        }
                        designs = crossing_designs.with_override(designs, *self._design_target, values)
                    else:
                        designs = crossing_designs.without_override(designs, *self._design_target)
                    raw["crossing"]["crossing_designs"] = designs
            cfg = self.controller.cfg
            before = self._mac_values(config_to_raw(cfg))
            after = self._mac_values(raw)
            before_states = self._same_group_states(cfg)
            # Each shared value a person changed here gets its own stamp, Same on or off, so the
            # latest real choice is the one that wins when it is on.
            held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
            stamps, stamp = settings_sync.stamp_changes(held, before, after, self.own_id(),
                                                        floor=max(cfg.same_set_at, cfg.design_set_at))
            shared = cfg.same_on_both and settings_sync.changed(before, after, cfg.same_groups)
            # Stored before the outer stamp can move, so no unstamped value takes the new one.
            if stamp is not None or shared:
                raw["same_stamps"] = settings_sync.stored_stamps(stamps)
            design_changed = any(before.get(key) != after.get(key) for key in settings_sync.FOLLOW_KEYS)
            if design_changed:
                raw["design_set_at"] = settings_sync.next_stamp(max(cfg.design_set_at, cfg.same_set_at), time.time())
                raw["design_by"] = self.own_id()
            if shared:
                raw["same_set_at"] = max(stamp or 0, raw.get("design_set_at", 0),
                                         settings_sync.next_stamp(cfg.same_set_at, time.time()))
                raw["same_by"] = self.own_id()
            cfg = self.settings_store.save(raw)
        except (SettingsError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
            return
        self.controller.apply_settings(cfg)
        setup = getattr(self.controller, "paired_setup", None)
        if setup is not None:
            for field, feature in (("keyboard_sync", "keyboard_layout"), ("shared_pointer_mode", "shared_pointer")):
                if before_setup[field] != raw.get(field):
                    setup.change(feature, raw[field])
        set_divisor(effects.frame_divisor(cfg.crossing.get("frame_rate", "display")))
        if self.previews is not None:
            # The tiles' renderers read the colour from the applied settings, which land only now.
            self.previews.repaint()
        if shared:
            self._send_same()
        elif design_changed:
            self._send_same()
        self._offer_same_undo(before_states, before, after)
        self._refresh_design_follow()
        self._refresh_key_routes()
        ledger = getattr(self, "capability_ledgers", {}).get(getattr(self, "page", None))
        if ledger is not None:
            ledger.refresh()
        if self._write_ways():
            self._say(tr("Saved. Changes apply as you make them."), "ink_2")

    @objc.python_method
    def _crossing_args(self):
        return dict(platform="mac", capable=self.controller.crossing_capable(),
                    live=self._live, gone=self._gone, now=time.time())

    @objc.python_method
    def _write_ways(self, peer=None, **changes):
        """Write an explicit ledger or map choice and apply its shared crossing outcome."""
        if not changes:
            return True
        peer = peer or self.chosen_peer
        current = self._view_settings()
        if peer not in {entry["id"] for entry in current["peers"]}:
            return True
        try:
            if self._editing_other():
                if "profiles" not in self._profile_caps().get(self.viewed_machine, ()):
                    return False
                outcome = self.controller.crossing_event(crossing_state.edit_other, self.viewed_machine, peer,
                    **changes, platform="mac", now=time.time())
                if not outcome.get("accepted", True):
                    if outcome.get("reason") == "desk_full":
                        self._say(tr("The desk is full. Remove an unused profile before adding more ways."), "amber")
                    return False
            else:
                self.controller.crossing_event(crossing_state.edit_ways, peer, **changes, **self._crossing_args())
        except (SettingsError, OSError, KeyError, TypeError, ValueError) as exc:
            self._say(tr(str(exc)), "fault")
            self._load_ways()
            self._reflect()
            return False
        self._load_ways()
        self._reflect()
        return True

    @objc.python_method
    def _tell(self, peer):
        """This Mac's side for `peer` as held, with whether a way leads there (WIRE.md section 8), over
        this Mac's link to it, else the one it opened here. Nothing while no side is set."""
        entry = next((item for item in self.settings_store.current()["peers"] if item["id"] == peer), None)
        if entry is None or entry.get("side") not in crossing.EDGES:
            return
        side, at, by = entry["side"], entry.get("side_set_at", 0), entry.get("side_by") or None
        if not self.controller.send_arrangement(peer, side, at, by) and self.windows_input is not None:
            self.windows_input.send_arrangement(peer, side, at, by)

    @objc.python_method
    def apply_arrangement(self, peer, edge, set_at, by, way_back=None, way_back_by=None):
        """Picture peers supply return status; old peers still settle a side by stamp."""
        if node_mode.management_active(self.settings_store.current()):
            return
        self._flush()
        try:
            outcome = self.controller.crossing_event(crossing_state.receive_arrangement, peer,
                dict(edge=edge, set_at=set_at, by=protocol.read_id(by), way_back=way_back,
                     way_back_by=protocol.read_id(way_back_by)), **self._crossing_args())
        except (SettingsError, TypeError, ValueError):
            self.logger.exception("could not save the arrangement %s sent", peer)
            return
        if not outcome["changed"]:
            return
        self._load(config_to_raw(self.controller.cfg))
        self.refresh()

    def quitApp_(self, sender):
        reason, source = _mac_quit_menu_reason(sender)
        quit_reason.record(reason, source=source)
        self.quit_handler()

    def showAbout_(self, _sender):
        show_about_panel()

    @objc.python_method
    def _audio_helper_path(self):
        service = getattr(self.controller, "audio_service", None)
        adapter = getattr(service, "adapter", None) if service is not None else None
        helper = getattr(adapter, "helper", None) if adapter is not None else None
        return helper if isinstance(helper, str) and helper else None

    @objc.python_method
    def _raw_permission_status(self, key):
        memo = self._refresh_grants
        cache_key = f"raw_perm:{key}"
        if memo is not None and cache_key in memo:
            return memo[cache_key]
        if key in ("system_audio", "microphone"):
            value = self._audio_permission_state(key)
        elif key == "accessibility":
            value = "granted" if self._grant("accessibility") else "not_determined"
        elif key == "post_event":
            if self._grant("post_event"):
                value = "granted"
            elif (getattr(post_event_granted, "__module__", "") == __name__
                  and self.window.isVisible()):
                iohid = macos_compat.iohid_access_state(0)
                value = "denied" if iohid == "denied" else "not_determined"
            else:
                value = "not_determined"
        elif key == "input_monitoring":
            if self._grant("input_monitoring"):
                value = "granted"
            elif (getattr(input_monitoring_granted, "__module__", "") == __name__
                  and self.window.isVisible()):
                iohid = macos_compat.iohid_access_state(1)
                value = "denied" if iohid == "denied" else "not_determined"
            else:
                value = "not_determined"
        else:
            value = "granted" if self._grant(key) else "not_determined"
        if memo is not None:
            memo[cache_key] = value
        return value

    @objc.python_method
    def _finish_fresh_probe(self, key, result):
        if not self.__dict__:
            return
        self._fresh_probe_inflight.discard(key)
        previous = self._fresh_probe_results.get(key, (0.0, None))[1]
        self._fresh_probe_results[key] = (time.monotonic(), result)
        if result != previous:
            self._refresh_key = None
            self.refresh()

    @objc.python_method
    def _fresh_probe_state(self, key, raw_status):
        record = self.setup_flow.record
        if not mac_permissions.needs_fresh_probe(
            key,
            raw_status,
            previously_asked=(key in record.asked),
            previously_granted=(key in record.granted or key in record.stale_claimed),
        ):
            self._fresh_probe_results.pop(key, None)
            return None
        probe_fn = getattr(self, "_permission_probe_fn", None)
        if callable(probe_fn):
            result = probe_fn(key)
            self._fresh_probe_results[key] = (time.monotonic(), result)
            return result
        now = time.monotonic()
        checked, cached = self._fresh_probe_results.get(key, (0.0, None))
        if not self.window.isVisible():
            return cached
        if now - checked >= self._permission_reuse_seconds() and key not in self._fresh_probe_inflight:
            self._fresh_probe_inflight.add(key)
            audio_helper = self._audio_helper_path()
            owner = objc.WeakRef(self)

            def worker():
                result = mac_permissions.probe_permission_fresh(key, audio_helper=audio_helper)

                def finish():
                    control = owner()
                    if control is not None:
                        control._finish_fresh_probe(key, result)

                AppHelper.callAfter(finish)

            threading.Thread(target=worker, name=f"readiness-{key}-probe", daemon=True).start()
        return cached

    @objc.python_method
    def _permission_state(self, key):
        memo = self._refresh_grants
        cache_key = f"perm_state:{key}"
        if memo is not None and cache_key in memo:
            return memo[cache_key]
        raw = self._raw_permission_status(key)
        record = self.setup_flow.record
        if mac_permissions.normalise_raw_status(raw) == mac_permissions.GRANTED:
            record.mark_granted(key)
            self._fresh_probe_results.pop(key, None)
            state = mac_permissions.GRANTED
        else:
            fresh = self._fresh_probe_state(key, raw)
            state = mac_permissions.classify_permission_state(
                key,
                raw,
                fresh_process_granted=fresh,
                previously_asked=(key in record.asked),
                previously_granted=(key in record.granted or key in record.stale_claimed),
            )
        if memo is not None:
            memo[cache_key] = state
        return state

    @objc.python_method
    def _invoke_permission_request(self, key):
        if key == "accessibility":
            ApplicationServices.AXIsProcessTrustedWithOptions(
                {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
            )
            self.setup_flow.record.mark_asked(key)
        elif key == "post_event":
            macos_compat.post_event(Quartz, request=True)
            self.setup_flow.record.mark_asked(key)
        elif key == "input_monitoring":
            macos_compat.input_monitoring(Quartz, request=True)
            self.setup_flow.record.mark_asked(key)
        elif key == "system_audio":
            service = getattr(self.controller, "audio_service", None)
            adapter = getattr(service, "adapter", None) if service is not None else None
            requester = getattr(adapter, "request_automatic_permission", None) if adapter is not None else None
            if callable(requester):
                self._start_audio_permission_request("system_audio", "send", requester)
            else:
                Quartz.CGRequestScreenCaptureAccess()
            self.setup_flow.record.mark_asked(key)
        elif key == "microphone":
            service = getattr(self.controller, "audio_service", None)
            adapter = getattr(service, "adapter", None) if service is not None else None
            requester = getattr(adapter, "request_automatic_permission", None) if adapter is not None else None
            if callable(requester):
                self._start_audio_permission_request("microphone", "mic_send", requester)
            else:
                from setup_card import MICROPHONE_URL, open_settings
                open_settings(MICROPHONE_URL)
            self.setup_flow.record.mark_asked(key)
        elif key == "screen_recording":
            Quartz.CGRequestScreenCaptureAccess()
            self.setup_flow.record.mark_asked(key)

    @objc.python_method
    def _setup_card_request(self, key):
        from setup_card import request_permission
        if key == "accessibility":
            request_permission(
                self.setup_flow.record, key,
                lambda: ApplicationServices.AXIsProcessTrustedWithOptions(
                    {ApplicationServices.kAXTrustedCheckOptionPrompt: True}),
            )
        elif key == "post_event":
            request_permission(
                self.setup_flow.record, key,
                lambda: macos_compat.post_event(Quartz, request=True),
            )
        elif key == "input_monitoring":
            request_permission(
                self.setup_flow.record, key,
                lambda: macos_compat.input_monitoring(Quartz, request=True),
            )
        self._refresh_key = None
        self.refresh()

    @objc.python_method
    def _open_permission_settings(self, key):
        from setup_card import PERMISSION_URLS, open_settings
        open_settings(PERMISSION_URLS[key])

    @objc.python_method
    def _handle_permission_primary(self, key):
        state = self._permission_state(key)
        plan = mac_permissions.primary_action_for_state(state)
        if plan.kind == "none":
            return
        if plan.kind == "relaunch":
            self._permission_confirm_key = None
            self.relaunch_(None)
            return
        if plan.kind == "confirm_reset":
            self._permission_confirm_key = key
            self._refresh_key = None
            self.refresh()
            return
        self._permission_confirm_key = None
        self._invoke_permission_request(key)
        self._refresh_key = None
        self.refresh()

    @objc.python_method
    def _confirm_reset_permission(self, key):
        self._permission_confirm_key = None
        runner = self._permission_reset_runner or subprocess.run

        def before_request():
            self.setup_flow.record.clear_asked(key)
            self._fresh_probe_results.pop(key, None)
            if key in ("system_audio", "microphone"):
                service = getattr(self.controller, "audio_service", None)
                adapter = getattr(service, "adapter", None) if service is not None else None
                invalidate = getattr(adapter, "invalidate_permission_cache", None) if adapter is not None else None
                if callable(invalidate):
                    invalidate(key)

        result = mac_permissions.reset_and_request(
            key,
            lambda: self._invoke_permission_request(key),
            reset_runner=runner,
            on_before_request=before_request,
        )
        if not result.ok:
            self.logger.warning(
                "tccutil reset %s %s failed (code=%s): %s",
                result.service, result.bundle_id, result.returncode, result.stderr,
            )
            self._say(
                tr("Could not reset the old permission automatically. Use Open settings to update it."),
                "amber",
            )
        self._refresh_key = None
        self.refresh()

    @objc.python_method
    def _cancel_reset_permission(self, key):
        if self._permission_confirm_key == key:
            self._permission_confirm_key = None
        self._refresh_key = None
        self.refresh()

    def requestAccessibility_(self, _sender):
        key = ("accessibility"
               if not macos_compat.post_event_shares_accessibility_pane()
               else getattr(self, "_accessibility_merged_key", "accessibility"))
        self._handle_permission_primary(key)

    def requestPostEvent_(self, _sender):
        self._handle_permission_primary("post_event")

    def requestInputMonitoring_(self, _sender):
        self._handle_permission_primary("input_monitoring")

    @objc.python_method
    def _audio_permissions_available(self):
        if not feature_flags.AUDIO_FOLLOW_ENABLED:
            return False
        service = getattr(self.controller, "audio_service", None)
        if service is None:
            return False
        adapter = getattr(service, "adapter", None)
        if adapter is None:
            return bool(getattr(service, "available", False))
        return bool(getattr(adapter, "supported", False)
                    and callable(getattr(adapter, "system_audio_permission", None)))

    @objc.python_method
    def recheck_permissions(self):
        self._fresh_probe_results = {key: (float("-inf"), result)
                                     for key, (_checked, result) in self._fresh_probe_results.items()}
        recheck = getattr(getattr(self.controller, "audio_service", None), "recheck_permissions", None)
        if callable(recheck):
            recheck()
        self._refresh_key = None
        self.refresh()

    @objc.python_method
    def _permission_reuse_seconds(self):
        return PERMISSION_VIEWED_SECONDS if self.page in PERMISSION_PAGES else PERMISSION_UNSEEN_SECONDS

    @objc.python_method
    def _audio_permission_state(self, name):
        memo = self._refresh_grants
        cache_key = f"audio_state:{name}"
        if memo is not None and cache_key in memo:
            return memo[cache_key]
        state = "unavailable"
        options = {} if self.page in PERMISSION_PAGES else {"background": True}
        if self._audio_permissions_available():
            service = getattr(self.controller, "audio_service", None)
            adapter = getattr(service, "adapter", None) if service is not None else None
            if name == "system_audio":
                check = getattr(adapter, "system_audio_permission", None)
                if callable(check):
                    state = check(**options)
            elif name == "microphone":
                check = getattr(adapter, "mic_permission_status", None)
                if callable(check):
                    state = check(**options)
        if memo is not None:
            memo[cache_key] = state
        return state

    @objc.python_method
    def _start_audio_permission_request(self, key, direction, requester):
        owner = objc.WeakRef(self)

        def worker():
            try:
                requester(direction, "")
            finally:
                def finish():
                    control = owner()
                    if control is not None:
                        control._audio_permission_finished()

                AppHelper.callAfter(finish)

        threading.Thread(target=worker, name=f"readiness-{key}-permission", daemon=True).start()

    @objc.python_method
    def _audio_permission_finished(self):
        if not self.__dict__:
            return
        self._refresh_key = None
        self.refresh()

    def requestSystemAudio_(self, _sender):
        self._handle_permission_primary("system_audio")

    def markSystemAudioAlreadyOn_(self, _sender):
        self.setup_flow.record.mark_stale("system_audio")
        service = getattr(self.controller, "audio_service", None)
        report = getattr(service, "report_sound_permission_already_on", None) if service is not None else None
        if callable(report):
            report()
        self._refresh_key = None
        self.refresh()

    def requestMicrophone_(self, _sender):
        self._handle_permission_primary("microphone")

    def relaunch_(self, _sender):
        """Opens this app again once this process has gone, which the single-instance lock needs,
        then quits. Run from source there is no bundle to reopen, so it only says what to do."""
        bundle = AppKit.NSBundle.mainBundle().bundlePath()
        if not bundle.endswith(".app"):
            self.capture_status.set(tr("Quit Beamer and start it again."), ink="amber")
            return
        subprocess.Popen(
            ["/bin/sh", "-c", 'while kill -0 "$0" 2>/dev/null; do sleep 0.2; done; exec /usr/bin/open "$1"', str(os.getpid()), bundle],
            start_new_session=True,
        )
        quit_reason.record("relaunch")
        self.quit_handler()

    @objc.python_method
    def _explain_capture(self):
        access, listening = self._setup_grants()
        if not access:
            message = tr("This Mac cannot send input. Allow Beamer in Accessibility.")
        elif not listening:
            message = tr("This Mac cannot send input. Allow Beamer in Input Monitoring.")
        else:
            message = tr("This Mac cannot send input yet. Relaunch Beamer to start capturing input.")
        self._sidebar_select("readiness")
        self._say(message, "fault")

    def toggleRedirect_(self, _sender):
        if not self.controller.redirecting and not self.controller.input_ready:
            self._explain_capture()
            return
        if not self.controller.redirecting and self.controller.can_wake:
            self.controller.wake()
            self._say(tr("Waking {name}. It connects on its own once it is up.").format(name=self._first_label()), "ink_2")
        elif not self.controller.set_redirecting(not self.controller.redirecting, reason="menu"):
            self._say(self.controller.connection_status, "fault")
        self.refresh()

    @objc.python_method
    def _send_input_to(self, peer):
        bring_back = self.controller.redirecting and self.controller.owner.on == peer
        if not bring_back and not self.controller.input_ready:
            self.controller.logger.info("crossing start method=menu edge=none")
            self.controller.logger.info("crossing result=refused reason=permissions_missing")
            self._explain_capture()
            return
        if not self.controller.set_redirecting(not bring_back, peer=peer, reason="menu"):
            self._say(self.controller.connection_status, "fault")
        self.refresh()

    def togglePause_(self, _sender):
        self.controller.toggle_pause()
        self.refresh()

    @objc.python_method
    def _persist_hardware(self, peer, mac):
        """A machine's hardware address, learnt from the ARP table when its link came up."""
        try:
            self.settings_store.set_hardware(peer, mac)
        except SettingsError as exc:
            self.logger.warning("hardware address not saved: %s", exc)

    @objc.python_method
    def _persist_mac(self, _mac):
        """The controller has already put the learned address on cfg; this writes it down."""
        try:
            self.settings_store.save(config_to_raw(self.controller.cfg))
        except SettingsError as exc:
            self.logger.warning("hardware address not saved: %s", exc)

    @objc.python_method
    def _crossing_state_args(self):
        controller = self.controller
        cfg = controller.cfg
        return (
            bool(cfg.host and cfg.auth_token), cfg.send_to_windows, controller.connected,
            controller.crossing.armed, controller.crossing_paused, controller.full_screen_app,
        )

    @objc.python_method
    def _crossing_state_sentence(self):
        return pages.crossing_state_sentence(*self._crossing_state_args())

    @objc.python_method
    def _current_chain_sentence(self):
        controller = self.controller
        identity = controller.identity()
        own_id = protocol.id_text(identity["id"])
        with controller._owner_lock:
            route = controller.owner.chain
        if len(route) <= 1:
            driver = self.windows_input.server.owner if self.windows_input is not None else None
            route = (protocol.id_text(driver), own_id) if driver is not None else ()
        if not route:
            return tr("Input route: idle")
        entries = controller.book.peers()
        hide = controller.cfg.hide_addresses
        labels = peerlist.labels(entries, hide=hide)
        names_by_id = {entry.get("id"): labels.get(entry.get("token", ""), tr("another computer"))
                       for entry in entries if entry.get("id")}
        names = [(tr("This Mac") if hide else identity["name"]) if ident == own_id
                 else names_by_id.get(ident, tr("another computer"))
                 for ident in route]
        return tr("Input route: {route}").format(route=" → ".join(names))

    @objc.python_method
    def _permission(self, status, button, granted, *, required=True):
        if granted:
            label = tr("Granted")
        elif required:
            label = tr("Required")
        else:
            label = tr("Optional")
        ink = "ink" if hasattr(status, "status_pill") else ("signal" if granted else "amber" if required else "ink_2")
        status.set(label, ink=ink)
        # Granted, the state says so; a dead "Granted" button beside it only said it twice.
        motion.set_hidden(button.view, granted)

    @objc.python_method
    def retry_capture(self, access=None, listening=None):
        """Start input capture once both grants are in. The one part of refresh that must run
        while the window is closed; the rest redraws what nobody can see."""
        controller = self.controller
        controller.check_capture()
        if access is None:
            if controller.input_ready and time.monotonic() - self._grants_read_at < GRANT_CHECK_SECONDS:
                return
            access, listening = accessibility_granted(), input_monitoring_granted()
        self._grants_read_at = time.monotonic()
        grants = (access, listening)
        if grants != self._capture_grants:
            before, self._capture_grants = self._capture_grants, grants
            if not listening:
                self.granted_at_launch = False
            controller.capture_permissions_changed()
            self.last_capture_attempt = None
            if before[0] != access:
                self._accessibility_changed(access)
        if controller.input_ready or not all(grants):
            return
        now = time.monotonic()
        if (self.last_capture_attempt is not None
                and now - self.last_capture_attempt < CAPTURE_RETRY_INTERVAL_SECONDS):
            return
        self.last_capture_attempt = now
        controller.start_input_capture()

    @objc.python_method
    def _accessibility_changed(self, granted):
        self._remote_grant = granted
        self._remote_grant_read_at = time.monotonic()
        self.controller.accessibility_changed(granted)
        if not granted and self.windows_input is not None:
            self.windows_input.server.input_permission_changed()

    @objc.python_method
    def receives_input(self):
        now = time.monotonic()
        if now - self._remote_grant_read_at >= REMOTE_GRANT_CHECK_SECONDS:
            self._remote_grant_read_at = now
            self._remote_grant = accessibility_granted()
            if self._remote_grant != self._capture_grants[0]:
                self._grants_read_at = float("-inf")
                AppHelper.callAfter(self.retry_capture)
        return self._remote_grant

    @objc.python_method
    def _refresh_inputs(self, state, rows, response, access, post_event, listening, capture, capturing):
        controller = self.controller
        audio_states = ((self._audio_permission_state("system_audio"),
                         self._audio_permission_state("microphone"))
                        if "readiness" in self.pages and self._audio_permissions_available()
                        else ())
        perm_states = (tuple(
            self._permission_state(name)
            for name in ("accessibility", "post_event", "input_monitoring")
        ) + (
            (self._permission_state("system_audio"), self._permission_state("microphone"))
            if self._audio_permissions_available() else ()
        ), self._permission_confirm_key) if "readiness" in self.pages else ()
        # Mutable settings need a value snapshot: a reference misses in-place edits.
        # The rows, state and Rect values are frozen dataclasses and can be retained.
        # RTT values and expiry refresh before this cache; only response identity belongs here.
        # A newly built page needs the same live state even when no settings changed.
        return (tuple(self.pages), json.dumps(vars(controller.cfg), sort_keys=True),
                json.dumps(self.settings_store.current(), sort_keys=True), state, tuple(rows),
                (response[0], response[2]),
                access, post_event, listening, capture, capturing, controller.redirecting, controller.waking,
                controller.can_wake, controller.windows_locked,
                controller.notch_range, self._crossing_state_args(), self.chosen_peer,
                self.viewed_machine, tuple(sorted(getattr(controller, "desk_last_heard", {}).items())),
                tuple(sorted(getattr(controller, "desk_link_times", {}).items())),
                self.wide, tuple(sorted((peer, frozenset(caps)) for peer, caps in self._design_peer_caps().items())),
                json.dumps(self._design_states, sort_keys=True),
                self._peer_too_old(), self.panel.shortcut_destination(),
                frozenset(controller.crossing_capable()), tuple(sorted(controller.crossing_display_map().items())),
                # First-launch setup's Screen Recording step follows a grant made in System Settings.
                self._grant("screen_recording"), audio_states, perm_states, self._listen_fault())

    @objc.python_method
    def _listen_fault(self):
        return getattr(self.windows_input, "listen_fault", "")

    @objc.python_method
    def _grant(self, name):
        """One privacy grant: "accessibility", "post_event", "input_monitoring",
        "screen_recording", "system_audio" or "microphone".

        Each read is a TCC round trip; Input Monitoring and Screen Recording take about 6 ms each,
        and one refresh asked for both twice (its own inputs, then the setup card). Inside one
        refresh each is read once. Every other call, the next timed refresh included, reads afresh,
        so a grant made in System Settings still shows on the next tick."""
        memo = self._refresh_grants
        if memo is not None and name in memo:
            return memo[name]
        if name == "accessibility":
            value = accessibility_granted()
        elif name == "post_event":
            value = post_event_granted()
        elif name == "input_monitoring":
            value = input_monitoring_granted()
        elif name in ("system_audio", "microphone"):
            value = self._audio_permission_state(name) == "ready"
        else:
            import setup_card
            value = setup_card.screen_recording_granted()
        if memo is not None:
            memo[name] = value
        return value

    @objc.python_method
    def refresh(self, *, timed=False):
        outer = self._refresh_grants is None
        if outer:
            self._refresh_grants = {}
        try:
            self._refresh(timed=timed)
        finally:
            if outer:
                self._refresh_grants = None

    @objc.python_method
    def _refresh(self, *, timed=False):
        controller = self.controller
        # Rows rebuilt below must all be in their page, not waiting to enter the window.
        self.page_deck.finish_entering()
        # Expiry must run before page work and its unchanged-input shortcut. A failed page
        # refresh must not leave a previous ping painted as a live measurement.
        state = link_state.describe(controller)
        response = self._refresh_response_time(state, measurement=timed)
        if self.page in ('overview', 'computers'):
            self.overview_page.refresh()
        self._refresh_wifi_hint()
        if self.page == "features":
            self._refresh_key_route_status()
        if self.page == "crossing":
            self.local_actions_editor.refresh_status()
            self.display_peer_editor.refresh()
        if self.page == "computers":
            self._refresh_awdl_ui()
            self._refresh_local_control_status()
        self.message_label.set(self._shown(self._footer_message), ink=self._footer_ink)
        if "transfers" in self.pages:
            self.files_phone_route.view.setHidden_(True)
            self._refresh_clipboard()
            self._refresh_files()
        if self.page == "audio" and hasattr(self, "audio_page"):
            self.audio_page.refresh()
        if self.page == "app-beam" and hasattr(self, "app_beam_page"):
            self.app_beam_page.refresh()
        self._follow_first_peer()
        access = self._grant("accessibility")
        post_event = self._grant("post_event")
        listening = self._grant("input_monitoring")
        self.retry_capture(access, listening)
        self._run_previews()
        # Pairing has its own inputs and countdown while this window is visible.
        self.panel.refresh()
        if self.page == "mobile":
            self.mobile_workbench.refresh()
        rows = self.panel.rows()
        capturing, failure = controller.input_capture_state()
        capture = readiness.input_capture(access and listening, self.granted_at_launch, capturing, failure,
                                          int(not access) + int(not listening))
        key = self._refresh_inputs(state, rows, response, access, post_event, listening, capture, capturing)
        unchanged = key == getattr(self, "_refresh_key", None) and not controller.redirecting
        status = getattr(self, "crossing_exclusions_status", None)
        if status is not None:
            name = getattr(controller, "excluded_crossing_app", None)
            status.set(crossing_gate.app_pause_status(name))
            status.view.setHidden_(name is None)
        # Keep live leaf statuses above this gate; only unchanged settings-row discovery can rest.
        if (not timed or not unchanged or self.panel.open
                or self.page in ("audio", "mobile", "app-beam", "crossing", "transfers")
                or self._phone_pairing_live()
                or any(item['state'] in ('preparing', 'awaiting_accept', 'transferring')
                       for item in controller.file_transfers.snapshot())):
            ledger = self.capability_ledgers.get(self.page)
            if ledger is not None:
                ledger.refresh()
        if unchanged:
            return
        self._refresh_key = key
        self._show_same()
        if "crossing" not in self.pages:
            self._show_machines()
        self._show_arrangement()
        refused = any(row.state.key == "token" for row in rows)
        dormant = any(peerlist.dormant_reason(entry) for entry in controller.book.peers())
        self.sidebar.set_dots(pages.dots(access, listening, "token" if refused else state.key, dormant,
                                        needs_relaunch=capture.needs_relaunch, post_event=post_event,
                                        listening_failed=bool(self._listen_fault())))
        if "readiness" in self.pages:
            self._refresh_readiness(state, access, post_event, listening, capture)
        if "computers" in self.pages:
            self._refresh_computers()
        if "crossing" in self.pages:
            self._refresh_crossing_status(capturing)
        has_notch = controller.notch_range is not None
        if has_notch != self.has_notch:
            self.has_notch = has_notch
            self._reflect()

    @objc.python_method
    def _refresh_readiness(self, state, access, post_event, listening, capture):
        if not hasattr(self, "readiness_permission_rows"):
            self._permission(self.access_status, self.access_button, access)
            self._permission(self.post_event_status, self.post_event_button, post_event)
            self._permission(self.input_status, self.input_button, listening)
            if self._audio_permissions_available():
                self._permission(self.system_audio_status, self.system_audio_button,
                                 self._grant("system_audio"), required=False)
                self._permission(self.microphone_status, self.microphone_button,
                                 self._grant("microphone"), required=False)
        self.relaunch_button.view.setHidden_(not capture.needs_relaunch)
        state = link_state.listening(state, self._listen_fault())
        capture_ink = {"neutral": "ink_2", "ready": "ink_2", "warning": "amber"}[capture.tone]
        self.capture_status.set(capture.text, ink=capture_ink)
        self.link_led.set(state.led, state.blink)
        self.link_tag.set(state.tag)
        if (self._shown(state.word), "ink") != (self.state_word.text, self.state_word.ink):
            motion.cross_fade(self.state_word.view)
        self.state_word.set(self._shown(state.word), ink="ink")
        self.state_detail.set(self._shown(state.detail))
        import readiness_page
        readiness_page.refresh(self)

    @objc.python_method
    def _refresh_computers(self):
        controller = self.controller
        cfg = controller.cfg
        self._show_peer()
        # The first machine by name, which the Connection page edits; peer_label follows the
        # machine in question instead.
        peers = peerlist.desktops(controller.book.peers())
        first = peerlist.labels(peers, hide=cfg.hide_addresses)[peers[0]["token"]] if peers else None
        self.connection_note.set(self._shown(
            tr("Edit the first pairing ({name}) here. Pair other computers again to change their address.").format(name=first)
            if first else tr("No desktop is paired yet. Pairing a desktop fills the address and port in.")))
        mac = cfg.mac_address
        self.wake_state.set(self._shown(mac) if mac else tr("Not yet learned"), ink="ink" if mac else "ink_3")
        self.wake_hint.set(
            self._shown(tr("Crossing to {name} while it sleeps sends a wake-up packet and waits for it.").format(name=first or tr("the other computer")))
            if mac
            else tr("Beamer learns the hardware address on the first local connection.")
        )
        self._refresh_awdl_ui()
        self._refresh_local_control_status()
        import readiness_page
        readiness_page.refresh_computers(self)

    @objc.python_method
    def _refresh_crossing_status(self, capturing):
        controller = self.controller
        self.pause_button.set_title(tr("Resume crossing") if controller.crossing_paused else tr("Pause crossing"))
        self.pause_button.set_style("primary" if controller.crossing_paused else "plain")
        # With only the shortcut on there is no edge to pause, so there is no button either.
        args = self._crossing_state_args()
        blocked = pages.crossing_state_blocked(*args[:3])
        self.pause_button.view.setHidden_(pages.shortcut_only(self.settings_store.current())
                                          or not peerlist.desktops(self.settings_store.current().get("peers", []))
                                          or not controller.crossing.armed)
        motion.set_hidden(self.pause_row, not (controller.crossing.armed or blocked))
        sentence = pages.crossing_state_sentence(*args)
        if sentence != self.crossing_state.text:
            motion.cross_fade(self.crossing_state.view)
        self.crossing_state.set(sentence)
        if controller.redirecting:
            self.toggle_button.set_title(tr("Bring input back"))
        elif controller.waking:
            self.toggle_button.set_title(self._shown(tr("Waking {name}…").format(name=self._first_label())))
        elif controller.can_wake:
            self.toggle_button.set_title(self._shown(tr("Wake {name}").format(name=self._first_label())))
        else:
            self.toggle_button.set_title(
                self._shown(tr("Send input to {name}").format(name=self._first_label())) if controller.peer_label else tr("Send input"))
        self.toggle_button.set_style("live" if controller.redirecting or controller.windows_locked else "primary")
        self.toggle_button.set_enabled(
            capturing
            and not controller.waking
            and (controller.connected or controller.can_wake)
        )


class StatusItemClick(AppKit.NSObject):
    """Splits the menu bar item's clicks: left opens the window, right opens the menu.

    An NSStatusItem with a menu attached hands it every click, and rumps attaches one, so the
    menu is detached at startup and put back for the moment a right click needs it."""

    def initWithTray_(self, tray):
        self = objc.super(StatusItemClick, self).init()
        if self is None:
            return None
        self.tray = tray
        return self

    def clicked_(self, _sender):
        item = self.tray.status_item_view
        event = AppKit.NSApp.currentEvent()
        right = event is not None and (
            event.type() == AppKit.NSEventTypeRightMouseUp
            or event.modifierFlags() & AppKit.NSEventModifierFlagControl
        )
        if not right:
            self.tray.control_window.show()
            return
        self.tray.tray_menu.refresh(prepare=True)
        item.setMenu_(self.tray.detached_menu)
        try:
            item.button().performClick_(None)
        finally:
            item.setMenu_(None)


def _mac_quit_menu_reason(sender=None, current_event=None):
    event = current_event
    if event is None:
        try:
            nsapp = getattr(AppKit, "NSApp", None)
            if nsapp is None:
                nsapp = AppKit.NSApplication.sharedApplication()
            event = nsapp.currentEvent() if nsapp is not None else None
        except Exception:
            event = None
    try:
        if event is not None and event.type() == AppKit.NSEventTypeKeyDown:
            return "shortcut", "app-menu"
    except Exception:
        pass
    return "app-menu", None


def _apple_event_quit_source(event):
    if event is not None:
        try:
            descriptor = event.attributeDescriptorForKeyword_(int.from_bytes(b"spid", "big"))
            if descriptor is not None:
                pid = int(descriptor.int32Value())
                if pid > 0:
                    return quit_reason.peer_pid_source(pid)
        except Exception:
            pass
    return "aevt/quit"


class _LaunchWatch(AppKit.NSObject):
    """Keeps non-default launches in the menu bar without opening a window."""

    def initWithTray_(self, tray):
        self = objc.super(_LaunchWatch, self).init()
        self.tray = tray
        AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
            self, "launched:", AppKit.NSApplicationDidFinishLaunchingNotification, None
        )
        return self

    def launched_(self, note):
        # AppKit vetoes a Quit Apple event before it reaches the delegate if
        # a sheet is attached. Use the same teardown as the menu and socket.
        NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
            self, "handleQuit:reply:", int.from_bytes(b"aevt", "big"), int.from_bytes(b"quit", "big"))
        self.tray.notices.ask()
        info = note.userInfo() or {}
        default_launch = info.get("NSApplicationLaunchIsDefaultLaunchKey")
        if login_item.is_background_launch(default_launch):
            self.tray.hidden = True
            self.tray.apply_activation_policy(window_open=False)

    @objc.typedSelector(b"v@:@@")
    def handleQuit_reply_(self, event, _reply):
        quit_reason.record("apple-event", source=_apple_event_quit_source(event))
        self.tray.quit_app()


# What a click on the Dock icon does while no window is open. With the menu bar item switched off
# the Dock is the only way back to Beamer, and rumps' delegate has no answer to the reopen event.
_reopen_window = None
_active_tray = None


def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, has_visible_windows):
    if not has_visible_windows and _reopen_window is not None:
        _reopen_window()
    return True


def applicationShouldTerminate_(self, _app):
    tray = _active_tray
    if tray is None or getattr(tray, "_quitting", False):
        return AppKit.NSTerminateNow
    quit_reason.record("application-terminate", overwrite=False)
    reply = tray.quit_app(_from_terminate=True)
    return AppKit.NSTerminateLater if reply == AppKit.NSTerminateLater else AppKit.NSTerminateNow


objc.classAddMethods(rumps.rumps.NSApp, [
    objc.selector(
        applicationShouldHandleReopen_hasVisibleWindows_,
        selector=b"applicationShouldHandleReopen:hasVisibleWindows:",
        signature=b"Z@:@Z"),
    objc.selector(
        applicationShouldTerminate_,
        selector=b"applicationShouldTerminate:",
        signature=b"Q@:@"),
])


class TrayApp(rumps.App):
    def __init__(self, controller, settings_store, logger, hidden=False):
        node_mode.require_full(settings_store.current())
        self.hidden = hidden
        self.notices = notices.Notices(logger)
        self._last_refusal = ""
        self._refusal_notices = peerlist.RefusalThrottle()
        self.launch_watch = _LaunchWatch.alloc().initWithTray_(self)
        self.controller = controller
        self.settings_store = settings_store
        self.logger = logger
        self.tray_response_counter = TrayResponseCounter(lambda: AppHelper.callAfter(self._refresh_tray_response))
        self.tray_response_counter.set_enabled(settings_store.current().get("tray_response_time", False))
        self.controller.on_response_time = self.tray_response_counter.request
        self.apply_activation_policy(window_open=False)
        # Before anything reads or posts a key: the table follows this Mac's layout from here on.
        self.layout_observer = keyboard_layout.watch()
        self.app_beam_feature = None
        if feature_flags.APP_BEAM_ENABLED:
            from app_beam_feature import AppBeamFeature
            self.app_beam_feature = AppBeamFeature(controller, settings_store.current)
        self.control_window = ControlWindow.alloc().initWithController_settingsStore_logger_(
            controller, settings_store, logger
        )
        from core.local_control import DesktopBackend
        self.research = None
        self.research_timer = None
        self.control_window.research_control = DesktopBackend(
            controller, controller.book.peers, mac=True,
            capture_window=lambda: grab_window_png(self.control_window.window))
        if (feature_flags.LOCK_ALL_ENABLED or feature_flags.PEER_AWAKE_ENABLED
                or feature_flags.PRESENTER_LENS_ENABLED):
            self._start_research_services()
        self.control_window.activation_policy_handler = self.apply_activation_policy
        self.control_window.tray_response_handler = lambda: self.refresh_status(None)
        self.control_window.tray_privacy_handler = self._refresh_tray_privacy
        self.control_window.refresh_activity_handler = self._sync_status_timer
        global _reopen_window, _active_tray
        _reopen_window = self.control_window.show
        _active_tray = self
        self.control_window.quit_handler = self.quit_app
        self.control_window.direction_handler = self._set_direction
        self.control_window.left_out_handler = self._set_left_out
        self.control_window.desktop_context_handler = self._set_desktop_context
        self.control_window.desktop_context_access_handler = self._allow_context_apps
        install_main_menu(self.control_window)
        self.gesture_overlay = GestureOverlay(controller, logger)
        self.home_pill = HomePill(controller)
        self.edge_glow = EdgeGlow(controller, logger)
        self.notch_island = NotchIsland(controller, logger)
        self.notch_beam = NotchBeam(controller, logger)
        self.effects_overlay = effects_overlay.EffectsOverlay(controller, logger)
        if controller.cfg.crossing.get("glow", True):
            AppHelper.callAfter(self.effects_overlay.prepare)
        self.local_displays = local_displays.LocalDisplayWatcher(
            self._local_crossing,
            lambda: self.effects_overlay.wanted_local(self.controller.cfg.crossing),
            logger,
            suppressed=lambda: bool(
                self.controller.redirecting
                or self.controller.receiving
                or self.controller.crossing_held
                or self.controller.beam_feedback_paused
            ),
        )
        self.local_displays.start()
        controller.on_shake = self._play_shake_animation
        from portal_feature_mac import PortalFeature
        self.portal_feature = PortalFeature(self)
        from screen_view_feature import ScreenViewFeature
        self.screen_view_feature = ScreenViewFeature(controller, settings_store.path)
        from screen_ink_overlay import ScreenInkOverlay
        self.control_window.screen_ink_overlay = ScreenInkOverlay()
        stream = getattr(controller, "screen_stream_service", None)
        if stream is not None:
            stream.set_ink_callback(lambda drawing: AppHelper.callAfter(
                self.control_window._receive_screen_ink, drawing))
        self.identify_overlay = identify_overlay.IdentifyOverlay(logger)
        self.controller.on_identify_screens = lambda labels: AppHelper.callAfter(self.identify_overlay.show, labels)
        self.control_window.design_overlay_ready = lambda: not self.effects_overlay.disabled
        self.haptics = Haptics(logger)
        self._resistance_pressure_timer = None
        self.control_window.preview = self.edge_glow.preview
        self.control_window.haptics = self.haptics
        self.controller.on_user_alert = self.notify_user
        self._file_receive_prompts = []
        self._file_receive_prompt_open = False
        self.controller.on_file_receive_consent = lambda row: AppHelper.callAfter(self._file_receive_prompt, row)
        audio = self.controller.audio_service
        if audio is not None:
            audio.approval_changed = lambda peer: AppHelper.callAfter(self._audio_approval_changed, peer)
            audio.fix_highlighted = lambda: AppHelper.callAfter(self._audio_fix_highlighted)
            if callable(getattr(audio, "set_setup_record", None)):
                audio.set_setup_record(self.control_window.setup_flow.record)
            if callable(getattr(audio, "set_prompt_visibility", None)):
                audio.set_prompt_visibility(self._audio_prompt_visibility)
        self.control_window.audio_session_unlocked_handler = self._retry_deferred_audio_approval
        self._unhide_observer = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidUnhideNotification, None, None,
            lambda _notice: AppHelper.callAfter(self._retry_deferred_audio_approval))
        self.controller.on_beam_action = self._beam_action
        if feature_flags.BEAM_ENABLED:
            self.control_window.beam_feedback_handler = lambda message: self.notices.post(tr('Beam'), message)
        self.controller.on_crossing = self.crossing_feedback
        self.controller.on_local_screens = self.local_screens_feedback
        self.controller.local_actions_backend.detector = lambda: full_screen_app(observation=True)
        self.controller.local_actions_backend.persist = self.control_window._changed
        self._create_local_action_clock()
        centre = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        self.local_action_observers = []
        for name, suspended in ((AppKit.NSWorkspaceWillSleepNotification, True),
                                (AppKit.NSWorkspaceScreensDidSleepNotification, True),
                                (AppKit.NSWorkspaceSessionDidResignActiveNotification, True),
                                (AppKit.NSWorkspaceDidWakeNotification, False),
                                (AppKit.NSWorkspaceScreensDidWakeNotification, False),
                                (AppKit.NSWorkspaceSessionDidBecomeActiveNotification, False)):
            observer = centre.addObserverForName_object_queue_usingBlock_(
                name, None, None,
                lambda _notice, suspended=suspended, notif=name: self._workspace_session_event(notif, suspended))
            self.local_action_observers.append(observer)
        self.settings_session_centre = AppKit.NSDistributedNotificationCenter.defaultCenter()
        for name, selector in (("com.apple.screenIsLocked", "settingsScreenLocked:"),
                               ("com.apple.screenIsUnlocked", "settingsScreenUnlocked:"),
                               ("com.apple.accessibility.api", "accessibilityChanged:")):
            self.settings_session_centre.addObserver_selector_name_object_suspensionBehavior_(
                self.control_window, selector, name, None,
                AppKit.NSNotificationSuspensionBehaviorDeliverImmediately)
        self.controller.on_arrangement = self._arrangement
        self.session_front = SessionFront(changed=lambda _front: AppHelper.callAfter(self._follow_session))
        self._session_in_front = True
        self.controller.on_mac_learned = lambda peer, mac: AppHelper.callAfter(self.control_window._persist_hardware, peer, mac)
        # The other direction, listening from the moment Beamer opens: the PC
        # may want to send its own keyboard here before this Mac has ever
        # crossed the other way.
        self.windows_input = WindowsInput(
            controller,
            logger,
            arrangement_callback=self._arrangement,
            pressure_callback=self._driven_pressure,
            arrival_peer_callback=lambda peer, edge, x, y, current: self._driven_arrival(edge, x, y, protocol.id_text(peer), current),
            response_time_callback=self.tray_response_counter.request,
            accessibility_granted=self.control_window.receives_input,
            session_front=self.session_front,
        )
        self.control_window.windows_input = self.windows_input
        identity = dict(controller.identity())
        try:
            identity["id"] = protocol.read_id(settings_store.current().get("machine_id")) or b""
        except SettingsError:
            # The controller has an in-memory fallback id when settings cannot be read; it must
            # not become a new protected group identity beside the unreadable settings file.
            identity["id"] = b""
        self.groups = group_runtime.GroupRuntime(
            group_runtime.descriptor(identity), settings_store.path.with_name("group-state.json"),
            controller.book, self._send_group,
            lambda: AppHelper.callAfter(self._groups_changed),
        )
        settings_store.group_runtime = self.groups
        self.control_window.panel.refresh_groups()
        # Same on all machines, over either link: applied on the main thread, and announced
        # with the arrangement the moment either link comes up.
        controller.announce = self._announce
        self.windows_input.settings_callback = self._settings
        self.windows_input.speeds_callback = self._share_node_preferences
        self.windows_input.phone_layout_callback = lambda peer, message: AppHelper.callAfter(self._mobile_received, peer, message)
        self.pointer_style_overlay = pointer_style_overlay.PointerStyleOverlay()
        self.windows_input.pointer_style_callback = lambda state: AppHelper.callAfter(self.pointer_style_overlay.update, state)
        controller.on_settings = self._settings
        self._quitting = False
        self._paired_setup_timer = AppTimer(lambda _timer: self.controller.paired_setup.poll(), 1.0)
        controller.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(settings_store.path), controller.book,
            protocol.id_text(bytes(controller.identity()["id"])),
            self._paired_setup_route, self._paired_setup_label,
            self.control_window._paired_setup_apply, self.control_window._paired_setup_satisfied,
            self._paired_setup_show, self._paired_setup_changed, lambda: controller.responder,
            notice=lambda message: self.notices.post(tr("Beamer"), message))
        controller.book.setup_once_received = lambda *args: AppHelper.callAfter(self._receive_paired_setup, *args)
        self.control_window._setup_peer_direction = self._switch_one_setup_direction
        cfg = controller.cfg
        controller.paired_setup.migrate(settings_store.current().get("audio_follow"),
                                        cfg.crossing["media_policy"], cfg.media_route_mode, cfg.key_routes)
        self._paired_setup_changed()
        self.windows_input.sync(controller.cfg)
        self.desktop_context = None
        # Pairing, both ways: this Mac shows a code or enters one. `peers` and `store` run on the
        # service's socket threads under its lock, so they read and write through the settings
        # store's own lock and never wait on the main thread.
        identity = controller.identity()
        self.pairing = pairing.PairingService(
            lambda: controller.identity()["name"], bytes(identity["id"]), identity["platform"], lambda: controller.own_port,
            controller.book.peers, settings_store.add_peer, on_paired=self._hosted_pairing, logger=logger,
            group_recovery=self.groups,
        )
        self.control_window.panel.service = self.pairing
        self.pairing.start()
        # A machine that changed address is followed by its beacon; bridge sets cfg.host, this saves it.
        controller.discovery = self.pairing
        controller.on_host_learned = lambda host: AppHelper.callAfter(self.control_window._persist_mac, None)
        self.update_checker = updates.Checker(
            VERSION, lambda: self.controller.cfg.check_updates,
            lambda found: AppHelper.callAfter(self._update_found, found), logger=logger,
            on_check=lambda state, found: AppHelper.callAfter(self.control_window.show_update_check, state, found),
        )
        self.control_window.update_checker = self.update_checker
        self.control_window.update_handler = self._update_found
        self._notch_failed = False
        self.display_watch = None
        try:
            self.display_watch = desktop_mac.watch_displays(
                lambda: AppHelper.callAfter(self._displays_changed))
        except Exception:
            self.logger.exception("display notifications unavailable; retaining screen polling")
        self.screen_observer = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidChangeScreenParametersNotification, None, None,
            lambda _note: self._displays_changed())
        self.front_observer = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidBecomeActiveNotification, None, None,
            lambda _note: self._came_to_front())
        self._displays_changed()
        self.update_notice = None
        self.update_url = None
        self.control_window.update_notice_handler = self._refresh_update_header
        self._symbol = None
        super().__init__("Beamer", title=tr("Beamer • Local"), quit_button=None)
        self.tray_menu = TrayMenu.alloc().initWithOwner_menu_(self, self.menu._menu)
        self._status_refresh_pending = False
        self.status_timer = AppTimer(self.refresh_status, 1.0)
        from file_drag_mac import NativeFileDrag
        self.controller.file_drag = NativeFileDrag.alloc().init().configure(self.controller)
        self._sync_mobile_services()
        if self.controller.responder is not None:
            self.controller.responder._callbacks["file_drag"] = self.controller.file_drag.service.receive
        self.startup_timer = AppTimer(self.show_on_startup, 0.2)
        # Its own timer, slower than the status tick: the window list is a window-server call,
        # and once a second is the cache the tap thread reads from.
        self.full_screen_timer = AppTimer(self._background_tick, FULL_SCREEN_CHECK_INTERVAL_SECONDS)
        self.startup_timer.start()
        if getattr(sys, "frozen", False):
            failed_update = update_install_module.take_failure(VERSION)
            if failed_update is not None:
                AppHelper.callAfter(self._show_previous_update_failure, failed_update)
        self.grant_timer = AppTimer(self._quiet_checks, GRANT_CHECK_SECONDS)
        self.grant_timer.start()
        self.update_checker.start()
        self.controller.on_status_change = self.request_status_refresh
        self.settings_store.on_change = self.request_status_refresh
        self.refresh_status(None)

    def _update_found(self, found, manual=False):
        """On the main thread. The version line in the menu becomes the way to the download."""
        if not manual and not self.controller.cfg.check_updates:
            found = None
        self.control_window.show_update(found, manual=manual)

    def _show_previous_update_failure(self, found):
        self.control_window.show_previous_update_failure(found)
        self.notices.post(tr("Beamer"), update_runtime.status_text("failed"),
                          open_settings=lambda: self.control_window.show("app"))

    def _start_research_services(self):
        from core.desk_power import CAPABILITY, Runtime
        from core.desk_power_native import NativePower
        from core.research_desktop import Services
        from desk_power_mac import lock_desktop, session_safe
        from presenter_lens_mac import PresenterLens

        def outbound(peer):
            channel = self.controller._peers_up.get(protocol.id_text(peer))
            return channel if channel is not None and channel.live() else None

        def caps(peer):
            channel = outbound(peer)
            if channel is not None and CAPABILITY in channel.caps:
                return channel.caps
            server = self.controller.responder
            return server.caps_of(peer) if server is not None else ()

        def send(peer, message):
            channel = outbound(peer)
            if channel is not None and channel.post(message):
                return True
            server = self.controller.responder
            return server is not None and server.send(peer, message)

        power = Runtime(self.controller.book.peers, send,
            current=lambda peer: bool(outbound(peer) is not None or
                self.controller.responder is not None and peer in self.controller.responder.links),
            capable=lambda peer: CAPABILITY in (caps(peer) or ())
                and CAPABILITY in self.controller.identity().get('caps', ()),
            group_allowed=self.controller.book.group_payload_allowed,
            native=NativePower(lock_callback=lock_desktop))
        self.research = Services(power, PresenterLens,
            lambda: (self.controller.owner.on, self.controller.responder.owner
                     if self.controller.responder is not None else None), session_safe)
        self.controller.research = self.research
        self.control_window.research_control.power = power
        self.control_window.research_control.presenter = self.research
        if self.controller.responder is not None:
            self.controller.responder._callbacks['desk_power'] = self.research.receive
        self.research_timer = AppTimer(lambda _timer: self.research.tick(), 1.0)
        self.research_timer.start()

    def _refresh_update_header(self, notice):
        self.update_notice = notice[:2] if notice else None
        self.update_url = notice[1] if notice else None
        self.tray_menu.refresh()

    def open_update(self, _sender):
        if self.update_url:
            AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(self.update_url))

    def open_log_folder(self, _sender):
        LOG_DIRECTORY.mkdir(parents=True, exist_ok=True, mode=0o700)
        AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.fileURLWithPath_(str(LOG_DIRECTORY)))

    def _announce(self):
        """What this Mac tells a machine on every new link beyond what the link itself announces
        (where the two sit, who else this Mac has): its settings state. On the link's own thread."""
        return [protocol.settings_msg(self.control_window.same_state())]

    def _mobile_received(self, peer, message):
        if not feature_flags.PHONE_FEATURES:
            return
        from core import phone_layout
        phone_layout.handle_legacy_message(peer, message)
        if (self.control_window.page == "mobile" and self.control_window.window.isVisible()
                and not self.control_window.window.isMiniaturized()):
            self.control_window.mobile_workbench.refresh()

    def _settings(self, data, peer=None):
        from core import node_receiver_runtime as node_mode
        if not hasattr(self, '_node_parent_state'):
            self._node_parent_state = node_mode.ParentState(protocol.id_text(self.controller.identity()['id']))
        if peer is not None and self._node_parent_state.receive(peer, data):
            if protocol.peer_id_text(peer) in self._node_parent_state.nodes:
                self._share_node_preferences(protocol.peer_id_text(peer))
            panel = getattr(self, '_node_management_window', None)
            if panel is not None:
                AppHelper.callAfter(panel.refresh)
            return
        AppHelper.callAfter(self.control_window.apply_same, data, peer)

    def _share_node_preferences(self, *peers):
        """A Node that follows this computer matches its pointer and scroll values, now and after each change."""
        from core import node_receiver_runtime as node_mode
        state = getattr(self, '_node_parent_state', None)
        targets = peers or (tuple(state.nodes) if state is not None else ())
        if not targets:
            return
        message = protocol.settings_msg(node_mode.parent_preferences(self.settings_store.current()))
        for target in targets:
            self._node_send(target, message)

    def _node_send(self, target, message):
        link = self.controller._peers_up.get(target)
        if link is not None and link.live() and not getattr(link, '_secure_endpoint', False) and link.post(message):
            return True
        return self.windows_input.server.send(protocol.read_id(target), message)

    def _node_management(self, peer):
        import node_shell_mac
        from core import node_receiver_runtime as node_mode
        if not hasattr(self, '_node_parent_state'):
            self._node_parent_state = node_mode.ParentState(protocol.id_text(self.controller.identity()['id']))
        self._node_management_window = node_shell_mac.ManagementWindow(
            self.settings_store.path, peer, self._node_parent_state, send=self._node_send)
        self._node_management_window.show()

    def _arrangement(self, peer, edge, set_at, by, way_back=None, way_back_by=None):
        """An arrangement from a machine, over either link, applied on the main
        thread -- it writes the settings file and redraws the window."""
        AppHelper.callAfter(self.control_window.apply_arrangement, peer, edge, set_at, by, way_back, way_back_by)

    def show_on_startup(self, _timer):
        try:
            self._show_on_startup(_timer)
        finally:
            indicator = getattr(self, '_launch_indicator', None)
            if indicator is not None:
                indicator.close()

    def _show_on_startup(self, _timer):
        self.startup_timer.stop()
        self._sync_background_timer()
        try:
            self.split_clicks()
        except BaseException:
            try:
                self.apply_activation_policy(window_open=False)
            except Exception:
                logging.getLogger("Beamer").exception("Could not restore activation policy after startup failure")
            raise
        if getattr(self, "response_diagnostics", False):
            # A diagnostic must expose the real window without becoming the key app.
            AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
            self.control_window.window.orderFrontRegardless()
            self.control_window._sync_window_activity()
            return
        if not self.hidden:
            self.control_window.show()
        else:
            self.apply_activation_policy(window_open=False)
            # Started hidden (at login): build Crossing in idle slices now, so its first visit
            # does not build the heaviest page inside the click.
            self.control_window.prewarm_page(WARM_FIRST[0])

    def split_clicks(self):
        """Runs once the status item exists, which is after rumps has started the app."""
        self.status_item_view = self._nsapp.nsstatusitem
        self.detached_menu = self.status_item_view.menu()
        self.status_item_view.setMenu_(None)
        self.click_handler = StatusItemClick.alloc().initWithTray_(self)
        button = self.status_item_view.button()
        button.setTarget_(self.click_handler)
        button.setAction_("clicked:")
        button.sendActionOn_(AppKit.NSEventMaskLeftMouseUp | AppKit.NSEventMaskRightMouseUp)
        if self.tray_response_counter.enabled:
            self._refresh_tray_response()

    def request_status_refresh(self):
        if self._quitting or self._status_refresh_pending:
            return
        self._status_refresh_pending = True
        AppHelper.callAfter(self._deliver_status_refresh)

    def _deliver_status_refresh(self):
        self._status_refresh_pending = False
        if not self._quitting:
            self.refresh_status(None)

    def _sync_status_timer(self, visible=None):
        if (getattr(self, '_resistance_pressure_timer', None) is not None
                and (visible is False or not self._resistance_strip_active())):
            self._stop_resistance_pressure()
        timer = getattr(self, 'status_timer', None)
        if timer is None:
            return
        window = self.control_window
        visible = visible is not False and window._settings_window_active()
        live = visible and not self._quitting and (
            window._header_response_time()[2]
            or window.panel.open or not self.controller.input_ready
            or window._phone_pairing_live()
            or (window.panel.service is not None and not self.controller.book.read())
            or any(item['state'] in ('preparing', 'awaiting_accept', 'transferring')
                   for item in self.controller.file_transfers.snapshot()))
        if live and not timer.is_alive():
            timer.start()
        elif not live and timer.is_alive():
            timer.stop()

    def _sync_mobile_services(self):
        enabled = mobile_access.paired(self.settings_store.current())
        if enabled:
            if self.desktop_context is None:
                self.desktop_context = DesktopContextFeed(self.windows_input.server, DesktopContextAdapter())
                self.desktop_context.start()
            if getattr(self.controller, "phone_zone", None) is None:
                from phone_zone_mac import PhoneZoneTarget
                self.controller.phone_zone = PhoneZoneTarget.alloc().init().configure(
                    self.controller, self.controller.file_drag, self.settings_store)
                self.controller.file_drag.phone_zone = self.controller.phone_zone
        else:
            if self.desktop_context is not None:
                self.desktop_context.stop()
                self.desktop_context = None
            target = getattr(self.controller, "phone_zone", None)
            if target is not None:
                target.close()
                self.controller.phone_zone = None
                self.controller.file_drag.phone_zone = None

    def refresh_status(self, _timer):
        if getattr(self, "_quitting", False):
            return
        if self.control_window._settings_window_active():
            try:
                if _timer is None:
                    self.control_window.refresh()
                else:
                    self.control_window.refresh(timed=True)
            except Exception:
                self.control_window._refresh_key = None
                self.logger.exception("Could not refresh Settings; live response measurements will retry")
        self._sync_mobile_services()
        self.control_window._tick_pinned_portal()
        if feature_flags.VM_DISPLAY_ENABLED:
            self.controller.refresh_display_peers(observe=True)
        self.windows_input.sync(self.controller.cfg)
        sync_setup = getattr(self, "_sync_paired_setup_peers", None)
        if sync_setup is not None:
            sync_setup()
        self.controller.audio_settings_changed()
        self.control_window.settle_presence()
        self.control_window.note_connection()
        if getattr(self, "display_watch", None) is None:
            self.measure_notch()
        if hasattr(self, "local_action_clock"):
            self._sync_local_action_clock()
        if not self.control_window._settings_window_active():
            self.control_window.retry_capture()
        self.gesture_overlay.sync()
        self.home_pill.sync()
        controller = self.controller
        held = controller.crossing.armed and (controller.crossing_paused or controller.full_screen_app is not None)
        self.set_menu_bar_symbol(
            "windows" if controller.redirecting or controller.receiving else "held" if held else "local"
        )
        self.tray_menu.refresh()
        self._refresh_tray_state()
        self._sync_status_timer()
        self._sync_background_timer()

    def set_menu_bar_symbol(self, state):
        """One template glyph per state instead of words. rumps only takes an icon as a file
        path, so the NSImage goes in by hand; _icon_nsimage is what it reads when the status
        item is first built, before nsstatusitem exists."""
        counter = getattr(self, "tray_response_counter", None)
        if counter is not None:
            counter.set_enabled(self.settings_store.current().get("tray_response_time", False))
            if counter.enabled:
                self._refresh_tray_response()
                return
        changed = state != self._symbol
        if changed:
            self._symbol = state
            self._icon_nsimage = menu_bar_glyph(state)
            self._title = ""
            try:
                self._nsapp.setStatusBarIcon()
            except AttributeError:
                pass
        # rumps decides the status item is empty by reading the deprecated
        # NSStatusItem.image(), which is nil even while the image is on screen,
        # so it keeps putting the app name back as the title. Clear it instead
        # of fighting it.
        try:
            item = self._nsapp.nsstatusitem
        except AttributeError:
            return
        if changed:
            # The response counter's fixed slot would otherwise outlive it around the glyph.
            item.setLength_(AppKit.NSVariableStatusItemLength)
        item.button().setAccessibilityLabel_(tr(MENU_BAR_STATES[state]))
        if item.title():
            item.setTitle_("")

    def _refresh_tray_response(self):
        if self._quitting or not self.tray_response_counter.enabled:
            return
        _peer, milliseconds, connected = self.control_window._header_response_time()
        milliseconds = self.tray_response_counter.sample(milliseconds, connected)
        text = "—" if milliseconds is None else f"{milliseconds} ms"
        self._symbol = None
        self._icon_nsimage = None
        self._title = text
        try:
            item = self._nsapp.nsstatusitem
        except AttributeError:
            return
        button = item.button()
        if button.title() != text or button.image() is not None:
            set_response_title(button, milliseconds)
            item.setLength_(response_slot_width(button, milliseconds))
        self._refresh_tray_state()

    def open_window(self, _sender):
        self.control_window.show()

    def open_tray_overview(self):
        self.control_window.show(self.control_window._opening_page(None))

    def open_tray_map(self):
        window = self.control_window
        window.show("crossing")
        window.settings_filter.open_destination("crossing", "map", remember=False)

    def open_tray_computer(self, peer):
        window = self.control_window
        window.show("computers")
        window.settings_filter.open_destination("computers", "paired", peer=peer, remember=False)

    def open_tray_pairing(self):
        window = self.control_window
        window.show("computers")
        window.settings_filter.open_destination("computers", "pairing", remember=False)

    def apply_activation_policy(self, window_open=None):
        if window_open is None:
            window_open = self.control_window.window.isVisible()
        settings = self.settings_store.current()
        show_in_dock = settings.get("show_in_dock", True)
        policy = dock_visibility.activation_policy(show_in_dock, window_open)
        AppKit.NSApp.setActivationPolicy_(
            AppKit.NSApplicationActivationPolicyRegular
            if policy == "regular" else AppKit.NSApplicationActivationPolicyAccessory
        )
        item = getattr(self, "status_item_view", None)
        if item is not None:
            item.setVisible_(dock_visibility.menu_bar_visible(show_in_dock, settings.get("show_in_tray", True)))

    def toggle_send_to_windows(self, _sender):
        """The menu's tick covers every machine: all on turns them all off, anything else all on."""
        peers = peerlist.desktops(self.controller.book.peers())
        self._switch([peer["token"] for peer in peers], send=not all(peer.get("send") is True for peer in peers))

    def toggle_windows_drives(self, _sender):
        peers = self.controller.book.peers()
        self._switch([peer["token"] for peer in peers], allow_drive=not all(peer.get("allow_drive") is True for peer in peers))

    def _set_direction(self, token, **change):
        """One machine's switch from its row on Overview."""
        self._switch([token], **change)

    def _set_desktop_context(self, token, **choices):
        peer = next((p for p in self.controller.book.peers() if p.get("token") == token), None)
        if peer is None:
            return
        try:
            self.settings_store.set_peer_desktop_context(peer["id"], **choices)
        except (SettingsError, OSError):
            self.notify_user("Beamer", tr("Could not save desktop context sharing"))
        self.windows_input.server.peers_changed()
        if self.desktop_context is not None:
            self.desktop_context.changed()
        self.control_window.panel.invalidate()
        self.control_window.peers_changed()

    def _allow_context_apps(self, token):
        from core.desktop_context_wire import permissions
        peer = next((p for p in self.controller.book.peers() if p.get("token") == token), None)
        grant = permissions(peer.get("desktop_context") if peer else None)
        if (not grant["enabled"] or self.desktop_context is None
                or getattr(self, "_context_access_pending", False)):
            return False
        self._context_access_pending = True

        def request():
            result = {"request": "unavailable"}
            try:
                result = self.desktop_context.adapter.request_access(include_media=grant["media"],
                                                                     include_presentation=grant["presentation"])
            except Exception:
                pass
            finally:
                AppHelper.callAfter(finished, result)

        def finished(result):
            self._context_access_pending = False
            if self.desktop_context is not None:
                self.desktop_context.changed()
            self.control_window.panel.context_access_result(token, result)

        threading.Thread(target=request, name="Beamer-context-permission", daemon=True).start()
        return True

    def _set_left_out(self, token, enabled):
        """Changes one desktop peer's local layout state and tells peers whose way back changed."""
        store = self.settings_store
        try:
            with store.lock:
                settings = copy.deepcopy(store.current())
                entry = next((item for item in settings["peers"] if item.get("token") == token), None)
                if entry is None or entry.get("port") == 0:
                    return
            self.controller.crossing_event(
                crossing_state.leave_out if enabled else crossing_state.put_back,
                entry["id"], **self.control_window._crossing_args())
        except (SettingsError, OSError, KeyError) as exc:
            self.logger.warning("layout state not saved: %s", exc)
            # Translators: {error} is the system error message.
            self.notify_user("Beamer", tr("Could not save the change: {error}").format(error=exc))
            self.control_window.panel.invalidate()
            self.control_window.peers_changed()
            return
        # Only the ways changed, and crossing_event has already saved and re-armed them, so the window
        # redraws its ways as the map's own Leave out does. peers_changed is for a pairing or removal:
        # it reads every setting again and reloads every control, which held the main thread for
        # ~150 ms per click. The Computers row redraws in MachinesPanel._left_out.
        self.control_window._load_ways()
        self.control_window._reflect()

    def _switch_one_setup_direction(self, token, **change):
        return self._switch([token], **change)

    def _switch(self, tokens, *, _setup_author=True, **change):
        controller = self.controller
        entries = []
        try:
            for token in tokens:
                entry = self.settings_store.set_peer(token, **change)
                if entry is not None:
                    entries.append(entry)
        except SettingsError as exc:
            self.logger.warning("direction not saved: %s", exc)
            # Translators: {error} is the system error message.
            self.notify_user("Beamer", tr("Could not save the change: {error}").format(error=exc))
            # Some machines may have been saved before this one failed, and a switch the person
            # flipped shows a state that is not saved: read it all again.
            self.control_window.panel.invalidate()
            self.control_window.peers_changed()
            return False
        if ((change.get("send") is False or change.get("in_use") is False)
                and any(entry.get("id") == controller.owner.on for entry in entries)):
            # Input comes home by this switch, and shows where the pointer is as any switch does.
            controller.set_redirecting(False)
        self.control_window.peers_changed()
        self.logger.info("directions: %s", ", ".join(
            f"{peerlist.label_for(self.controller.book.peers(), token=entry.get('token')) or 'Machine'} "
            f"send {'on' if entry['send'] else 'off'} drive {'on' if entry['allow_drive'] else 'off'}"
            for entry in entries))
        self.refresh_status(None)
        setup = getattr(controller, "paired_setup", None)
        if _setup_author and setup is not None:
            for entry in entries:
                setup.direction(entry, **change)
        return bool(entries)

    def _paired_setup_route(self, peer, cap=setup_once.CAPABILITY):
        controller = self.controller
        link = controller._peers_up.get(peer)
        if setup_once.outgoing_link(link, cap):
            return True, link.post
        responder = controller.responder
        ident = protocol.read_id(peer)
        if responder is not None and cap in responder.group_caps_of(ident):
            return True, lambda message: responder.send(ident, message)
        return bool((link is not None and link.live())
                    or (responder is not None and ident in responder.links())), None

    def _paired_setup_label(self, peer):
        settings = self.settings_store.current()
        return peerlist.label_for(settings.get("peers", ()), peer_id=peer,
                                  hide=settings.get("hide_addresses", False)) or tr("Paired computer")

    def _paired_setup_show(self, name, feature, answer):
        from setup_once_ui import show
        if self._quitting:
            return False
        window = self.control_window.window
        if not window.isVisible():
            if getattr(self, "_screen_request_notice", None) != name:
                self._screen_request_notice = name
                self.notices.post(tr("Beamer"), setup_once.prompt_text(name, feature),
                                  open_settings=lambda: self.control_window.show("computers"))
            return False
        self._screen_request_notice = None
        return show(window, name, feature, answer)

    def _paired_setup_changed(self):
        self.controller.paired_setup.refresh_access(self.controller.audio_settings_changed,
                                                    self.control_window._refresh_key_routes)
        self.control_window._reflect_paired_setup()
        timer = self._paired_setup_timer
        if self._quitting or not self.controller.paired_setup.needs_poll():
            if timer.is_alive():
                timer.stop()
        elif not timer.is_alive():
            timer.start()

    def _sync_paired_setup_peers(self):
        setup = getattr(self.controller, "paired_setup", None)
        drain = getattr(self.controller, "drain_setup_reconnects", None)
        if setup is None or drain is None:
            return
        reconnected, missing = drain()
        if not reconnected and not missing:
            return
        cfg = self.controller.cfg
        setup.migrate(self.settings_store.current().get("audio_follow"),
                      cfg.crossing["media_policy"], cfg.media_route_mode, cfg.key_routes)
        for peer in missing:
            setup.ensure_media_grant(peer)
        for peer in dict.fromkeys((*reconnected, *missing)):
            setup.peer_connected(peer)

    def _receive_paired_setup(self, *args):
        if not self._quitting:
            self.controller.paired_setup.receive(*args)

    def _hosted_pairing(self, entry):
        """A machine paired with the code this Mac showed. On the pairing thread, after the entry
        was stored: the rest happens on the main thread."""
        AppHelper.callAfter(self.control_window.panel.hosted_pairing, entry)
        AppHelper.callAfter(self._sync_mobile_services)

    def reload_config(self, _sender):
        """Re-reads settings.json, for the times it was edited outside the window."""
        try:
            cfg = self.settings_store.load()
        except SettingsError as exc:
            self.logger.warning("configuration not reloaded: %s", exc)
            self.notify_user(tr("Settings not reloaded"), tr("{error}").format(error=exc))
            return
        # The controller first: the window's address fields read Hide addresses from it.
        privacy_changed = self.controller.cfg.hide_addresses != getattr(cfg, "hide_addresses", False)
        self.controller.update_config(cfg)
        setup = getattr(self.controller, "paired_setup", None)
        if setup is not None:
            setup.migrate(self.settings_store.current().get("audio_follow"),
                          cfg.crossing["media_policy"], cfg.media_route_mode, cfg.key_routes)
            setup.peer_connected()
        self.controller.audio_settings_changed()
        self.control_window._load(config_to_raw(cfg))
        self.control_window._refresh_profile_pages()
        if privacy_changed:
            self.control_window._refresh_privacy()
        # Dock, menu bar and response-time choices are settings-only keys that _load never sees:
        # without this a hand-edited file kept the old Dock icon, menu bar item and switches.
        self.control_window._reflect_app_visibility()
        self.apply_activation_policy()
        self.request_status_refresh()
        self.notify_user(tr("Settings reloaded"), tr("Saved settings loaded."))

    def measure_notch(self):
        """Read after display changes; polling is only a registration-failure fallback."""
        if self._notch_failed:
            return
        try:
            self.controller.notch_range = notch_x_range()
            self.controller.notch_depth = notch_depth() if self.controller.notch_range is not None else 0.0
        except Exception:
            self._notch_failed = True
            self.controller.notch_range = None
            self.logger.exception("could not measure the notch; the notch method is off")

    def _came_to_front(self):
        if not getattr(self, "_quitting", False):
            self.control_window.recheck_permissions()

    def _displays_changed(self):
        if getattr(self, "_quitting", False):
            return
        if getattr(self, "display_watch", None) is not None:
            self.display_watch.invalidate()
        self._notch_failed = False
        self.measure_notch()
        self.controller.crossing_displays_changed()
        self.windows_input.sync(self.controller.cfg)

    def _create_local_action_clock(self):
        self.local_action_clock = FrameClock(None, self._local_action_tick, max_rate=30)
        self.controller.local_actions.on_activity = lambda: AppHelper.callAfter(self._sync_local_action_clock)
        self.controller.on_display_peer_changed = lambda: AppHelper.callAfter(self._sync_local_action_clock)
        self._sync_local_action_clock()

    def _sync_local_action_clock(self):
        if self.controller.local_actions.needs_clock() or self.controller._display_peer_confirmed:
            self.local_action_clock.start()
        else:
            self.local_action_clock.stop()

    def _quiet_checks(self, _timer):
        self.control_window.retry_capture()
        self._follow_session()

    def _background_tick(self, timer):
        if getattr(self, "response_diagnostics", False):
            self._log_response_diagnostic()
        self._sync_mobile_services()
        self.control_window._tick_pinned_portal()
        if getattr(self, 'display_watch', None) is None:
            self.measure_notch()
        if not self.controller.input_ready:
            self.control_window.retry_capture()
            self.request_status_refresh()
        previous = (self.controller.full_screen_app, getattr(self.controller, "excluded_crossing_app", None))
        self.check_full_screen(timer)
        if (self.controller.full_screen_app, getattr(self.controller, "excluded_crossing_app", None)) != previous:
            self.request_status_refresh()
        self._sync_background_timer()

    def _sync_background_timer(self):
        timer = getattr(self, "full_screen_timer", None)
        if timer is None:
            return
        controller = self.controller
        crossing = controller.cfg.crossing
        excluded_fn = getattr(controller, "crossing_excluded_apps", None)
        excluded = bool(excluded_fn() if callable(excluded_fn) else getattr(controller.cfg, "crossing_excluded_apps", ()))
        hold = crossing.get("hold_full_screen", False) or crossing.get("own_screens_hold_full_screen", False)
        if not hold and not excluded:
            previous = controller.full_screen_app
            self.check_full_screen(None)
            if controller.full_screen_app != previous:
                self.request_status_refresh()
        portal = self.control_window._pinned_portal_config()
        needed = not self._quitting and (
            getattr(self, "response_diagnostics", False) or not controller.input_ready or hold or excluded
            or (self.display_watch is None and not self._notch_failed)
            or portal["enabled"] or portal["receive_enabled"])
        if needed and not timer.is_alive():
            timer.start()
        elif not needed and timer.is_alive():
            timer.stop()

    def _log_response_diagnostic(self):
        now = time.monotonic()
        if now - getattr(self, "_response_logged_at", 0) < 5:
            return
        self._response_logged_at = now
        window = self.control_window
        if not getattr(self, "_paint_diagnostic_logged", False):
            import paint_diagnostics
            window.window.contentView().layoutSubtreeIfNeeded()
            self.logger.info("paint diagnostic %s", json.dumps(paint_diagnostics.snapshot(window)))
            self._paint_diagnostic_logged = True
        session = Quartz.CGSessionCopyCurrentDictionary() or {}
        self.logger.info(
            "response diagnostic model=%s sidebar=%r rail=%r delay=%r active=%s visible=%s "
            "occlusion=%s timer=%s writes=%s write_age=%.3f console=%s legacy_console=%s "
            "redirecting=%s key=%s app_active=%s",
            window._header_response_time()[1], window.sidebar.response_time.view.stringValue(),
            window.sidebar.response_rail.view.stringValue(),
            window.round_trip.value.view.stringValue() if "computers" in window.pages else None,
            window._settings_window_active(), window.window.isVisible(), window.window.occlusionState(),
            self.status_timer.is_alive(), getattr(window, "_response_write_count", 0),
            now - getattr(window, "_response_written_at", now),
            bool(session.get("kCGSSessionOnConsoleKey")), bool(session.get("kCGSessionOnConsoleKey")),
            self.controller.redirecting, window.window.isKeyWindow(), AppKit.NSApp.isActive())

    def check_full_screen(self, _timer):
        """Feeds the controller the name of a full-screen frontmost app, or None. A failure
        stops the check for the run rather than logging once a second; crossing then simply
        stays on, as it was before this existed."""
        controller = self.controller
        crossing = controller.cfg.crossing
        excluded_fn = getattr(controller, "crossing_excluded_apps", None)
        excluded = bool(excluded_fn() if callable(excluded_fn) else getattr(controller.cfg, "crossing_excluded_apps", ()))
        hold = crossing.get("hold_full_screen", False) or crossing.get("own_screens_hold_full_screen", False)
        if excluded or hold:
            # The bundle id goes in the "crossing held by app" log line (#76); one cheap call a second.
            try:
                front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                controller.front_app_bundle = str(front.bundleIdentifier() or "") or None if front is not None else None
            except Exception:
                controller.front_app_bundle = None
        else:
            controller.front_app_bundle = None
        if excluded:
            try:
                front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
                names = tuple(
                    value for value in (
                        str(front.bundleIdentifier() or "") if front is not None else "",
                        str(front.localizedName() or "") if front is not None else "",
                    ) if value
                )
                controller.foreground_app = names or None
            except Exception:
                controller.foreground_app = None
        elif hasattr(controller, "foreground_app"):
            controller.foreground_app = None
        if not hold or getattr(self, "_full_screen_failed", False):
            # Nothing reads full-screen state with both holds off, and the query is an Accessibility
            # call plus the window server's window list: 1 ms on the main thread every second.
            controller.full_screen_app = None
            controller._display_peer_fullscreen_display = None
            return
        try:
            self.controller.full_screen_app = full_screen_app()
            self.controller._display_peer_fullscreen_display = None
            if self.controller._display_peer_confirmed and self.controller.full_screen_app is not None:
                observation = full_screen_app(observation=True)
                if observation.get("fullscreen") == "confirmed":
                    focused = desktop_mac.stable_display_map().get(observation.get("display"))
                    self.controller._display_peer_fullscreen_display = next((
                        key for key, rect in self.controller.crossing_display_map().items() if rect == focused), None)
        except Exception:
            self.controller.full_screen_app = None
            self._full_screen_failed = True
            self.logger.exception("could not tell whether an app is full screen; crossing stays on")

    def _local_action_tick(self):
        if self.controller._display_peer_confirmed:
            if self.controller.clock() - self.controller._display_peer_observed_at >= .1:
                self.controller.refresh_display_peers(observe=True)
        runtime = self.controller.local_actions
        if runtime.enabled:
            try:
                backend = self.controller.local_actions_backend
                if time.monotonic() - backend.observed_at >= .1:
                    backend.refresh()
                runtime.tick()
            except Exception:
                runtime.cancel()
                self.controller.local_actions_backend.observation = {}
                self.logger.exception("local desktop observation unavailable")
        self._sync_local_action_clock()

    def _workspace_session_event(self, notification_name, suspended):
        if notification_name in (AppKit.NSWorkspaceWillSleepNotification,
                                 AppKit.NSWorkspaceSessionDidResignActiveNotification):
            self.controller.session_left()
        if notification_name == AppKit.NSWorkspaceWillSleepNotification:
            self.controller.on_sleep()
        elif notification_name == AppKit.NSWorkspaceDidWakeNotification:
            self.controller.on_wake()
        elif notification_name == AppKit.NSWorkspaceSessionDidResignActiveNotification:
            self.session_front.note(False)
        elif notification_name == AppKit.NSWorkspaceSessionDidBecomeActiveNotification:
            self.session_front.note(True)
        self._local_action_session(suspended)
        if not suspended:
            AppHelper.callAfter(self._retry_deferred_audio_approval)

    def _follow_session(self):
        front = self.session_front()
        if self._quitting or front == self._session_in_front:
            return
        self._session_in_front = front
        steps = [lambda: self.controller.session_changed(front),
                 lambda: self.windows_input.session_changed(front, self.controller.cfg),
                 self.pairing.start if front else self.pairing.stop]
        for step in steps:
            try:
                step()
            except Exception:
                self.logger.exception("Could not finish following a change of sign-in session")

    def _local_action_session(self, suspended):
        self.control_window._settings_session_suspended = suspended
        AppHelper.callAfter(self.control_window._sync_window_activity)
        if suspended:
            self.controller.deactivate_display_peer()
        endpoint = self.controller.beam_endpoint
        if endpoint is not None and endpoint.runtime is not None:
            endpoint.runtime.stop_all()
        self.controller.local_actions_backend.suspended = suspended
        self.controller.local_actions_backend.observation = {}
        self.controller.local_actions_backend.observed_at = 0
        self.controller._local_action_pointer = None
        self.controller.local_actions.cancel()

    def toggle_pause(self, _sender):
        self.controller.toggle_pause()
        self.refresh_status(None)

    def toggle_awdl(self, _sender=None):
        enabled = not bool(getattr(self.controller.cfg, "disable_awdl_while_linked", False))
        try:
            cfg = self.settings_store.save(
                config_to_raw(replace(self.controller.cfg, disable_awdl_while_linked=enabled))
            )
        except (SettingsError, config_module.ConfigError, OSError) as exc:
            self.logger.warning("Could not toggle AWDL mitigation: %s", exc)
            return
        self.controller.update_config(cfg)
        awdl = getattr(self.controller, "awdl_controller", None)
        if enabled and awdl is not None and awdl.available:
            awdl.refresh_authorisation()
        if "computers" in self.control_window.pages:
            self.control_window._refresh_awdl_ui()
        self.refresh_status(None)

    def crossing_feedback(self, kind, step):
        """Wired to controller.on_crossing, called off the event-tap and ack threads. Only the
        hop to the main thread happens here; haptics and the glow both touch AppKit."""
        AppHelper.callAfter(self._crossing_feedback_main, kind, step)

    def _play_shake_animation(self, point):
        style = self.settings_store.current().get("shake_animation", "standard")
        self.effects_overlay.play_shake(style, point)

    def local_screens_feedback(self, action, edge, pressure, cursor, resistance_px, source_display):
        if not self.controller.beam_feedback_paused:
            AppHelper.callAfter(self._local_screens_feedback_main, action, edge, pressure, cursor,
                                resistance_px, source_display)

    def _beam_action(self, action):
        from core.beam_runner import RunAbort
        if action == 'show_action_list':
            self.control_window._select_page('beam')
            self.open_window(None)
        elif action == 'pause_crossing_feedback':
            self.controller.beam_feedback_paused = True
        elif action == 'resume_crossing_feedback':
            self.controller.beam_feedback_paused = False
        elif action == 'return_home':
            if self.controller.redirecting or self.controller.receiving:
                raise RunAbort('unsupported_context')
        else:
            raise RunAbort('unsupported_context')

    def _local_crossing(self, exit_point, exit_edge, entry_point, entry_edge):
        """The pointer slid between two of this Mac's displays; the watcher calls on the main thread."""
        if (getattr(self.controller, "crossing_held", False)
                or getattr(self.controller, "beam_feedback_paused", False)
                or getattr(self.controller, "redirecting", False)
                or getattr(self.controller, "receiving", False)):
            return
        feel = dict(self.controller.cfg.crossing)
        if not self.effects_overlay.wanted_local(feel):
            return
        self.effects_overlay.local_crossing(exit_point, exit_edge, entry_point, entry_edge, feel=feel)

    def _local_screens_feedback_main(self, action, edge, pressure, cursor, resistance_px, source_display):
        watcher = getattr(self, "local_displays", None)
        if watcher is not None:
            watcher.note_active_crossing()
        if (getattr(self.controller, "crossing_held", False)
                or getattr(self.controller, "beam_feedback_paused", False)):
            return
        feel = dict(self.controller.cfg.crossing)
        if not (feel.get("glow", True) and feel.get("local_displays", False)):
            return
        crossed = action == return_edge.CROSS
        if self.effects_overlay.wanted_own_screen(feel):
            landing = desktop_mac.cursor_position() if crossed else None
            entry_edge = crossing.OPPOSITE.get(edge) if crossed else None
            self.effects_overlay.own_screen(
                edge, pressure, crossed, cursor, resistance_px, source_display,
                landing=landing, entry_edge=entry_edge, feel=feel,
            )
        elif not custom_colours.valid(feel.get("glow_colour", "")):
            self.edge_glow.own_screen(edge, pressure, crossed, cursor, resistance_px, source_display)

    def _crossing_feedback_main(self, kind, step):
        current = getattr(step, 'arrival_current', None)
        if kind == 'arrive' and current is not None and not current():
            return
        try:
            if self.controller.beam_feedback_paused:
                if kind in ('home', 'arrive'):
                    self.gesture_overlay.sync()
                return
            if kind in ("pressure", "tick", "cross"):
                update_strip = getattr(self, "_update_resistance_strip", None)
                if update_strip is not None:
                    try:
                        update_strip(kind, step)
                    except Exception:
                        self.logger.exception("Resistance strip feedback failed")
            if kind in ("home", "arrive"):
                watcher = getattr(self, "local_displays", None)
                if watcher is not None:
                    watcher.note_active_crossing()
                portal = getattr(self.controller, 'portal_feature', None)
                if portal:
                    portal.clear_arrival()
                # Input is home: the gesture panel goes now, not on the next status tick up to 0.4 s
                # later, when it would still sit over the landing animation and take the first click.
                self.gesture_overlay.sync()
            if kind == "home":
                self._show_landing(step.pin[0], step.pin[1])
                return
            base_feel = dict(self.controller.cfg.crossing)
            feel = dict(base_feel)
            if kind in ("pressure", "tick", "cross") and step.peer and step.way:
                from core import crossing_designs
                default = {key: feel.get(key) for key in crossing_designs.OVERRIDE_KEYS}
                feel.update(crossing_designs.resolve(default, feel.get("crossing_designs"),
                                                      step.peer, step.way))
            elif kind == "arrive" and step.peer and (step.way or step.mac_edge):
                from core import crossing_designs
                default = {key: feel.get(key) for key in crossing_designs.OVERRIDE_KEYS}
                identity_fn = getattr(self.controller, "identity", None)
                identity = identity_fn() if callable(identity_fn) else None
                own_id = protocol.id_text(identity["id"]) if isinstance(identity, dict) and "id" in identity else None
                ways = (step.way,) if step.way else crossing_designs.arrival_ways(
                    step.mac_edge, step.offset, notch=(step.via == "notch"))
                feel.update(crossing_designs.resolve_arrival(
                    default, feel.get("crossing_designs"), step.peer, own_id, ways))
            if kind == "arrive" and step.pin is not None and not self.effects_overlay.wanted(feel):
                self.effects_overlay.crossed_in()
            if feel["haptics"]:
                if kind == "tick":
                    if crossing.tick_fires(feel["haptic_steps"], step.pressure):
                        self.haptics.tick()
                elif kind in ("cross", "arrive"):
                    self.haptics.thud()
            if feel["glow"]:
                drawn = False
                if self.effects_overlay.wanted(feel):
                    # A crossing effect draws edge, corner and notch alike; the notch style is not used.
                    if kind == "arrive":
                        if step.pin is not None and step.mac_edge is not None:
                            portal = getattr(self.controller, 'portal_feature', None)
                            view = portal.arrival_view(step.peer, step.mac_edge, *step.pin, current=current) if portal else None
                            options = {'portal_view': view} if view is not None else {}
                            if feel != base_feel:
                                self.effects_overlay.arrival("edge", step.pin[0], step.pin[1], step.mac_edge, feel=feel, **options)
                            else:
                                self.effects_overlay.arrival("edge", step.pin[0], step.pin[1], step.mac_edge, **options)
                    elif feel != base_feel:
                        self.effects_overlay.departure(kind, step, feel=feel)
                    else:
                        self.effects_overlay.departure(kind, step)
                    # An effect that failed on this very event has turned itself off: today's glow
                    # draws it instead, so a breakthrough is never lost.
                    drawn = not self.effects_overlay.disabled
                if not drawn and custom_colours.valid(feel.get("glow_colour", "")):
                    return
                if not drawn and step.via == "notch":
                    notch = self.notch_beam if feel["notch_style"] == "beam" else self.notch_island
                    notch.update(kind)
                elif not drawn:
                    self.edge_glow.update(kind, step)
        except Exception:
            self.logger.exception("crossing feedback failed")

    def _stop_resistance_pressure(self):
        timer = getattr(self, '_resistance_pressure_timer', None)
        if timer is not None:
            timer.invalidate()
            self._resistance_pressure_timer = None
            self.control_window.push_strip.set_pressure(0)

    def _resistance_strip_active(self):
        control = getattr(self, "control_window", None)
        strip = getattr(control, "push_strip", None)
        return bool(strip is not None and control.page == 'crossing'
                    and control._settings_window_active() and not strip.isHiddenOrHasHiddenAncestor())

    def _update_resistance_strip(self, kind, step):
        if not self._resistance_strip_active():
            self._stop_resistance_pressure()
            return
        strip = self.control_window.push_strip
        resistance = strip.value
        edge = step.mac_edge or self.controller.cfg.crossing["edge"] or "right"
        if kind == "cross":
            self._stop_resistance_pressure()
            strip.set_pressure(resistance, edge, crossed=True)
            return
        pressure = step.pressure * resistance
        strip.set_pressure(pressure, edge)
        if pressure > 0 and self._resistance_pressure_timer is None:
            timer = AppKit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                1 / 30, self, "refreshResistancePressure:", None, True
            )
            AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(timer, AppKit.NSRunLoopCommonModes)
            self._resistance_pressure_timer = timer
        elif pressure <= 0 and self._resistance_pressure_timer is not None:
            self._stop_resistance_pressure()

    def refreshResistancePressure_(self, _timer):
        if not self._resistance_strip_active():
            self._stop_resistance_pressure()
            return
        strip = self.control_window.push_strip
        pressure = self.controller.crossing.pressure_at(time.monotonic()) * strip.value
        strip.set_pressure(pressure)
        if pressure <= 0 and self._resistance_pressure_timer is not None:
            self._stop_resistance_pressure()

    def _driven_pressure(self, edge, pressure, crossed, part=None):
        """The receiver's return edge while the PC drives this Mac, off its session thread: the push
        home plays the departure effect. Today's glow never drew this direction."""
        # Read here, beside the pressure it goes with: by the time the main thread runs, the
        # receiver may have warped the pointer again.
        try:
            cursor = desktop_mac.cursor_position()
        except Exception:
            self.logger.exception("could not read the pointer for the return edge")
            return
        AppHelper.callAfter(self._driven_pressure_main, edge, pressure, crossed, cursor, part)

    def _driven_pressure_main(self, edge, pressure, crossed, cursor, part=None):
        """`part` names the corner when the way home is one, so it plays its corner form."""
        if self.controller.beam_feedback_paused:
            return
        corner = part if part in return_edge.CORNERS else None
        try:
            base_feel = dict(self.controller.cfg.crossing)
            feel = dict(base_feel)
            peer_id = getattr(self.controller, "driver", None)
            if peer_id:
                from core import crossing_designs
                default = {key: feel.get(key) for key in crossing_designs.OVERRIDE_KEYS}
                if corner is not None:
                    way = f"corner:{corner}"
                elif part in return_edge.PARTS:
                    way = f"part:{edge}:{part}"
                else:
                    way = f"edge:{edge}"
                resolved = crossing_designs.resolve(default, feel.get("crossing_designs"), peer_id, way)
                if resolved == default:
                    identity_fn = getattr(self.controller, "identity", None)
                    identity = identity_fn() if callable(identity_fn) else None
                    own_id = protocol.id_text(identity["id"]) if isinstance(identity, dict) and "id" in identity else None
                    # The PC's seam is keyed by the way it left through, the opposite of this edge.
                    resolved = crossing_designs.resolve_arrival(
                        default, feel.get("crossing_designs"), peer_id, own_id, crossing_designs.arrival_ways(edge))
                feel.update(resolved)
            if self.effects_overlay.wanted(feel):
                if feel != base_feel:
                    self.effects_overlay.return_push(edge, pressure, crossed, cursor, corner, feel=feel)
                else:
                    self.effects_overlay.return_push(edge, pressure, crossed, cursor, corner)
            elif feel["glow"] and not custom_colours.valid(feel.get("glow_colour", "")):
                self.edge_glow.driven(edge, pressure, crossed, cursor, corner)
        except Exception:
            self.logger.exception("return edge feedback failed")

    def _driven_arrival(self, edge, x, y, peer_id=None, current=None):
        """The PC's input has just come to this Mac: placed at `edge` by a crossing, or left where
        it was by a switch, when `edge` is None."""
        AppHelper.callAfter(self._driven_arrival_main, edge, x, y, peer_id or '', current)

    def _driven_arrival_main(self, edge, x, y, peer_id=None, current=None):
        if current is not None and not current():
            return
        if self.controller.beam_feedback_paused:
            return
        try:
            watcher = getattr(self, "local_displays", None)
            if watcher is not None:
                watcher.note_active_crossing()
            portal = getattr(self.controller, 'portal_feature', None)
            if portal:
                portal.clear_arrival()
            if edge is None:
                self._show_landing(x, y)
                return
            base_feel = dict(self.controller.cfg.crossing)
            feel = dict(base_feel)
            if peer_id is None:
                peer_id = getattr(self.controller, "driver", None)
            if peer_id:
                from core import crossing_designs
                default = {key: feel.get(key) for key in crossing_designs.OVERRIDE_KEYS}
                identity_fn = getattr(self.controller, "identity", None)
                identity = identity_fn() if callable(identity_fn) else None
                own_id = protocol.id_text(identity["id"]) if isinstance(identity, dict) and "id" in identity else None
                bounds_fn = getattr(self.controller, "_current_desktop_bounds", None)
                displays_fn = getattr(self.controller, "_current_displays", None)
                offset = None
                if callable(bounds_fn):
                    try:
                        displays = displays_fn() if callable(displays_fn) else None
                        rects = ([return_edge.Rect(d[0], d[1], d[2] - d[0], d[3] - d[1]) for d in displays]
                                 if displays else None)
                        if not rects:
                            b = bounds_fn()
                            if b and len(b) == 4:
                                rects = [return_edge.Rect(b[0], b[1], b[2] - b[0], b[3] - b[1])]
                        if rects:
                            offset = return_edge.display_fraction(rects, edge, (int(round(x)), int(round(y))))
                    except Exception:
                        offset = None
                feel.update(crossing_designs.resolve_arrival(
                    default, feel.get("crossing_designs"), peer_id, own_id,
                    crossing_designs.arrival_ways(edge, offset)))
            if self.effects_overlay.wanted(feel):
                portal = getattr(self.controller, 'portal_feature', None)
                view = portal.arrival_view(peer_id, edge, x, y, current=current) if portal else None
                options = {'portal_view': view} if view is not None else {}
                if feel != base_feel:
                    self.effects_overlay.arrival("edge", x, y, edge, feel=feel, **options)
                else:
                    self.effects_overlay.arrival("edge", x, y, edge, **options)
            else:
                self.effects_overlay.crossed_in()
        except Exception:
            self.logger.exception("arrival feedback failed")

    def _show_landing(self, x, y):
        """Input came to this Mac by a switch rather than a crossing, and the pointer is at (x, y)
        in Quartz points: show where, if the Design page says to."""
        if self.controller.beam_feedback_paused:
            return
        try:
            if self.effects_overlay.wanted_switch(self.controller.cfg.crossing):
                self.effects_overlay.switched(x, y)
        except Exception:
            self.logger.exception("switch feedback failed")

    def open_audio_approval(self, peer=None):
        window = self.control_window
        window._select_page('audio')
        window.audio_page.automatic.approval_peer = peer
        window.show('audio')
        row = window.audio_page.automatic.incoming.view
        row.scrollRectToVisible_(row.bounds())

    def _audio_prompt_visibility(self):
        try:
            session = Quartz.CGSessionCopyCurrentDictionary()
        except Exception:
            session = None
        if session is None:
            return False, "no_window_server"
        if not (session.get("kCGSessionOnConsoleKey") or session.get("kCGSSessionOnConsoleKey")):
            return False, "session_off_console"
        if not session.get("kCGSessionLoginDoneKey", True):
            return False, "app_hidden_at_login"
        if session.get("CGSSessionScreenIsLocked", False):
            return False, "locked_session"
        window = getattr(self, "control_window", None)
        if window is not None and (getattr(window, "_settings_screen_locked", False)
                                   or getattr(window, "_settings_session_suspended", False)):
            return False, "locked_session"
        try:
            if AppKit.NSApp is not None and AppKit.NSApp.isHidden():
                return False, "app_hidden_at_login"
        except Exception:
            pass
        try:
            if not AppKit.NSScreen.screens():
                return False, "no_window_server"
        except Exception:
            return False, "no_window_server"
        return True, ""

    def _retry_deferred_audio_approval(self):
        service = getattr(self.controller, "audio_service", None)
        if service is None:
            return
        from core.audio_page_model import incoming_approval
        incoming = incoming_approval(self.settings_store.current(), service)
        if incoming is not None:
            self._audio_approval_changed(incoming[0])

    def _audio_approval_changed(self, changed_peer):
        from functools import partial
        from core.audio_page_model import activate_audio_approval, audio_page_model
        from automatic_audio import HearPrompt

        service = self.controller.audio_service
        setup = getattr(self.controller, "paired_setup", None)
        handled = setup and setup.follow_approval(service, changed_peer)
        window = self.control_window
        inline = (window.page == 'audio' and window._settings_window_active()
                  and window.window.isKeyWindow())
        settings = self.settings_store.current()
        _raw, _peer, _sound, _mic, offer, incoming = audio_page_model(settings, service)
        if incoming and inline and not handled:
            peer, request, _message = incoming
            service.approvals.mark_prompt_shown(peer, request)
            self.logger.info("Audio approval prompt shown: peer=%s request=%s surface=inline", peer, request)
        if inline and hasattr(window, 'audio_page'):
            window.audio_page.refresh()
        window.sidebar.set_audio_pending(incoming is not None)
        self.tray_menu.refresh()
        if handled:
            if hasattr(self, "_hear_prompt_panel"):
                self._hear_prompt_panel.hide()
            return
        if inline or not (offer or incoming):
            if hasattr(self, '_hear_prompt_panel'):
                self._hear_prompt_panel.hide()
            return
        if incoming:
            peer, request, message = incoming
            can_show, reason = self._audio_prompt_visibility()
            if not can_show:
                service.approvals.defer_incoming(
                    peer, request, reason=reason, expire_now=(reason == "no_window_server")
                )
                self.logger.info("Audio approval prompt failed to show: peer=%s request=%s reason=%s",
                                 peer, request, reason)
                if hasattr(self, '_hear_prompt_panel'):
                    self._hear_prompt_panel.hide()
                return
        if not hasattr(self, '_hear_prompt_panel'):
            self._hear_prompt_panel = HearPrompt()
        if incoming:
            peer, request, message = incoming
            open_audio = partial(activate_audio_approval, service, peer, request,
                                 lambda: self.open_audio_approval(peer))
            deadline = service.approvals.mark_prompt_shown(peer, request)
            try:
                shown = self._hear_prompt_panel.show(
                    message, (tr('Allow'), tr('Decline')),
                    partial(service.respond_to_audio_approval, peer, request),
                    open_audio=open_audio, deadline=deadline)
            except Exception:
                shown = False
                self.logger.info("Audio approval prompt failed to show: peer=%s request=%s reason=exception",
                                 peer, request, exc_info=True)
            if shown is False:
                service.approvals.defer_incoming(peer, request, reason="prompt_failed", expire_now=True)
                self.logger.info("Audio approval prompt failed to show: peer=%s request=%s reason=prompt_failed",
                                 peer, request)
            else:
                self.logger.info("Audio approval prompt shown: peer=%s request=%s surface=panel", peer, request)
        elif offer:
            ticket, message = offer
            self._hear_prompt_panel.show(message, (tr('Turn on'), tr('Not now')),
                                         partial(service.respond_to_hear_prompt, ticket),
                                         deadline=service.hear_prompt_deadline(ticket))

    def _audio_fix_highlighted(self):
        window = self.control_window
        if window._settings_window_active() and window.window.isKeyWindow():
            window._select_page('audio')
        else:
            self.notices.post(tr('Audio'), tr('Open Audio to see what needs attention.'))

    def notify_user(self, title, message):
        """Wired to controller.on_user_alert, which fires on the event-tap and
        connection threads. AppKit is main-thread only, so the work hops
        there like every other controller callback in this class."""
        AppHelper.callAfter(self._notify_user_main, title, message)

    def _file_receive_prompt(self, row):
        self._file_receive_prompts.append(row)
        self._next_file_receive_prompt()

    def _next_file_receive_prompt(self):
        from setup_once_ui import show_alert

        service = self.controller.file_transfers
        while not self._file_receive_prompt_open and self._file_receive_prompts:
            row = self._file_receive_prompts.pop(0)
            ident, peer = row["id"], row["peer"]
            if not service.receive_consent_pending(ident, peer):
                continue
            name = self.controller._name_of(protocol.id_text(bytes.fromhex(peer)))
            alert = make_file_receive_prompt(name, row["name"], self.control_window._file_size(row["total"]))

            def finished(response):
                try:
                    self._answer_file_receive(service, ident, peer, response)
                finally:
                    self._file_receive_prompt_open = False
                    self._next_file_receive_prompt()

            self._file_receive_prompt_open = True
            try:
                show_alert(alert, AppKit.NSAlertThirdButtonReturn, finished)
            except Exception:
                self._file_receive_prompt_open = False
                raise
            return

    def _answer_file_receive(self, service, ident, peer, response):
        if not service.receive_consent_pending(ident, peer):
            return
        if response == AppKit.NSAlertSecondButtonReturn:
            settings = self.settings_store.current()
            paired = {key.hex() for entry in settings["peers"] if (key := protocol.read_id(entry["id"]))}
            if peer not in paired:
                return
            allowed = sorted((set(settings.get("files_receive_peers", ())) & paired) | {peer})
            try:
                self.settings_store.set_files(files_receive_peers=allowed)
                self.controller.files_settings_changed()
            except (SettingsError, OSError, ValueError):
                self.notify_user(tr("Beamer"), tr("The setting could not be saved. This transfer was allowed once."))
        service.respond_to_offer(ident, response in (AppKit.NSAlertFirstButtonReturn, AppKit.NSAlertSecondButtonReturn))

    def _notify_user_main(self, title, message):
        if matches_translation(
                message, "Can't cross to {name}: it is being driven from {other}.",
                "Can't cross to {name}: another computer is driving it.",
                "Can't cross to {name}: it is driving {other}.",
                "Can't cross to {name}: it is driving another computer."):
            self._last_refusal = message
            refresh = getattr(self, "_refresh_tray_state", None)
            if refresh is not None:
                refresh()
        throttle = getattr(self, "_refusal_notices", None)
        if throttle is not None and not throttle.allow(message):
            return
        try:
            AppKit.NSBeep()
        except Exception:
            self.logger.exception("failed to beep for a user alert")
        try:
            page = peerlist.notice_page(message)
            window = getattr(self, "control_window", None)
            if window is not None and window.window.isVisible():
                window._say(message)
                AppHelper.callLater(15, lambda: window._footer_message == message
                                    and window._say(window._page_footer(window.page)))
            options = {"open_settings": lambda: self.control_window.show(page)} if page else {}
            self.notices.post(link_state.shown(self.controller, title), link_state.shown(self.controller, message), **options)
        except Exception:
            self.logger.exception("failed to show a user notification")

    def _send_group(self, peer, message):
        link = self.controller._peers_up.get(peer)
        if (link is not None and link.live() and not getattr(link, "_secure_endpoint", False)
                and group_runtime.CAPABILITY in link.caps and link.post(message)):
            return True
        return self.windows_input.server.send(protocol.read_id(peer), message)

    def _relink_groups(self):
        if not self.groups.take_relink():
            return
        with self.controller._links_lock:
            links = tuple(self.controller.links.values())
        for link in links:
            link.drop(tr("Settings saved; reconnecting"))
        server = self.controller.responder
        if server is not None:
            with server._lock:
                inbound = tuple(server._links.values())
            for link in inbound:
                link.close()

    def _groups_changed(self):
        self._relink_groups()
        self.control_window.peers_changed()
        self.windows_input.server.peers_changed()
        for entry in self.controller.book.peers():
            self.controller.file_link_changed(protocol.read_id(entry["id"]), True)
        self.control_window.panel.refresh_groups()

    def _drive_status(self):
        return link_state.input_owner(self.controller)

    def _refresh_tray_state(self):
        state = self._drive_status()
        previous = getattr(self, "_last_drive_status", None)
        if previous is not None and previous != state:
            self._last_refusal = ""
            self._refusal_notices.reset()
        self._last_drive_status = state
        tooltip = f"{state}\n{self._last_refusal}" if self._last_refusal else state
        item = getattr(self, "status_item_view", None)
        if item is not None:
            counter = getattr(self, "tray_response_counter", None)
            if counter is not None and counter.enabled:
                response = str(item.button().accessibilityLabel() or "").strip()
                if response:
                    tooltip = f"{tooltip}\n{response}"
            item.button().setToolTip_(link_state.shown(self.controller, tooltip))

    def _refresh_tray_privacy(self):
        self.tray_menu.refresh()
        self._refresh_tray_state()
        self.home_pill.sync()
        self.screen_view_feature.refresh_privacy()
        phone_zone = getattr(self.controller, "phone_zone", None)
        if phone_zone is not None:
            phone_zone.refresh_privacy()
        if getattr(self, "_node_management_window", None) is not None:
            self._node_management_window.refresh()

    def quit_app(self, _sender=None, *, reason=None, source=None, _from_terminate=False):
        if getattr(self, "_quitting", False):
            return AppKit.NSTerminateNow if _from_terminate else None
        quit_reason.log_quit(self.logger, reason=reason, source=source)
        update_job = getattr(self.control_window, "_update_install_job", None)
        self._quitting = True
        terminate_reply = AppKit.NSTerminateNow if _from_terminate else None

        def _safe(step, fn):
            try:
                fn()
            except Exception:
                self.logger.exception("quit teardown step failed: %s", step)

        try:
            if getattr(self, "control_window", None) is not None and hasattr(self.control_window, "_flush"):
                _safe("control_window._flush", self.control_window._flush)
            if update_job is not None:
                _safe("update_job.cancel", update_job.cancel)
            if self.research_timer is not None:
                _safe("research_timer.stop", self.research_timer.stop)
            if self.research is not None:
                _safe("research.close", self.research.close)
            if getattr(self, "pointer_style_overlay", None) is not None:
                _safe("pointer_style_overlay.close", self.pointer_style_overlay.close)
            if self.app_beam_feature is not None:
                _safe("app_beam_feature.close", self.app_beam_feature.close)
            if getattr(self, "portal_feature", None) is not None:
                _safe("portal_feature.close", self.portal_feature.close)
            if getattr(self.control_window, "screen_ink_overlay", None) is not None:
                _safe("screen_ink_overlay.hide", self.control_window.screen_ink_overlay.hide)
            if getattr(self, "_paired_setup_timer", None) is not None:
                _safe("paired_setup_timer.stop", self._paired_setup_timer.stop)
            if getattr(self, "screen_view_feature", None) is not None:
                _safe("screen_view_feature.close", self.screen_view_feature.close)
            watcher = getattr(self, "local_displays", None)
            if watcher is not None:
                _safe("local_displays.stop", watcher.stop)
            if getattr(self, "tray_menu", None) is not None:
                _safe("tray_menu.stop", self.tray_menu.stop)
            if getattr(self, "full_screen_timer", None) is not None:
                _safe("full_screen_timer.stop", self.full_screen_timer.stop)
            target = getattr(self.controller, "pinned_portal_target", None)
            if target is not None:
                _safe("pinned_portal_target.close", target.close)
            self.controller.on_status_change = None
            self.controller.on_response_time = None
            if getattr(self, "tray_response_counter", None) is not None:
                _safe("tray_response_counter", lambda: self.tray_response_counter.set_enabled(False))
            self.settings_store.on_change = None
            if getattr(self, "local_action_clock", None) is not None:
                _safe("local_action_clock.stop", self.local_action_clock.stop)
            if self.display_watch is not None:
                _safe("display_watch.stop", self.display_watch.stop)
            if getattr(self, "screen_observer", None) is not None:
                _safe("screen_observer", lambda: AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self.screen_observer))
            if getattr(self, "front_observer", None) is not None:
                _safe("front_observer", lambda: AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self.front_observer))
            centre = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
            for observer in getattr(self, "local_action_observers", ()):
                _safe("local_action_observer", lambda obs=observer: centre.removeObserver_(obs))
            if getattr(self, "settings_session_centre", None) is not None:
                _safe("settings_session_centre", lambda: self.settings_session_centre.removeObserver_(self.control_window))
            if self.desktop_context is not None:
                _safe("desktop_context.stop", self.desktop_context.stop)
            if getattr(self, "status_timer", None) is not None:
                _safe("status_timer.stop", self.status_timer.stop)
            if getattr(self, "grant_timer", None) is not None:
                _safe("grant_timer.stop", self.grant_timer.stop)
            if getattr(self, "update_checker", None) is not None:
                _safe("update_checker.stop", self.update_checker.stop)
            if getattr(self, "pairing", None) is not None:
                _safe("pairing.stop", self.pairing.stop)
            if getattr(self, "windows_input", None) is not None:
                _safe("windows_input.stop", self.windows_input.stop)
            _safe("controller.stop", self.controller.stop)
            log_repeat.flush_all()
        finally:
            # Keep the update helper's cleanup, then use the same exit path.
            deferred = False
            if update_job is not None:
                try:
                    if _from_terminate:
                        deferred = bool(update_job.defer_quit(
                            lambda: AppKit.NSApplication.sharedApplication().replyToApplicationShouldTerminate_(True)
                        ))
                        if deferred:
                            terminate_reply = AppKit.NSTerminateLater
                    else:
                        deferred = bool(update_job.defer_quit(lambda: _finish_quit(_safe)))
                except Exception:
                    self.logger.exception("could not defer quit for the update")
            if not deferred and not _from_terminate:
                _finish_quit(_safe)
        return terminate_reply


def _finish_quit(safe):
    nsapp = AppKit.NSApplication.sharedApplication()

    def dismiss(win):
        sheet = win.attachedSheet()
        if sheet is not None:
            win.endSheet_returnCode_(sheet, AppKit.NSModalResponseCancel)
        win.orderOut_(None)

    def dismiss_windows():
        if nsapp.modalWindow() is not None:
            safe("abort_modal", nsapp.abortModal)
        for win in list(nsapp.windows() or ()):
            safe("dismiss_window", lambda: dismiss(win))

    safe("dismiss_windows", dismiss_windows)
    safe("terminate", rumps.quit_application)
    # terminate: normally never returns. If a sheet is still animating out,
    # let app.run() unwind into main's finally.
    if nsapp is not None:
        nsapp.stop_(None)
        _wake_main_loop()


_PENDING_MAIN_WAKES = set()


class _MainThreadWake(AppKit.NSObject):
    """Run a callback on the main thread across common run-loop modes, even during menu tracking."""

    def invoke_(self, _arg):
        _PENDING_MAIN_WAKES.discard(self)
        fn = getattr(self, "_callback", None)
        self._callback = None
        if fn is not None:
            fn()


def _wake_main_loop():
    app = AppKit.NSApplication.sharedApplication()
    if app is None:
        return
    try:
        event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            AppKit.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
        app.postEvent_atStart_(event, True)
    except Exception:
        pass


def _call_on_main_common(callback):
    try:
        from Foundation import NSRunLoopCommonModes
        runner = _MainThreadWake.alloc().init()
        runner._callback = callback
        _PENDING_MAIN_WAKES.add(runner)
        runner.performSelectorOnMainThread_withObject_waitUntilDone_modes_(
            "invoke:", None, False, [NSRunLoopCommonModes])
        _wake_main_loop()
    except Exception:
        AppHelper.callAfter(callback)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Beamer macOS sender")
    parser.add_argument(
        "--config",
        default=None,
        help="settings path; defaults to ~/Library/Application Support/Beamer/settings.json",
    )
    parser.add_argument("--hidden", action="store_true", help="start in the menu bar without opening the window")
    parser.add_argument('--quit', action='store_true', help='quit the running Beamer cleanly without opening a window')
    parser.add_argument('--quit-pid', type=int, help='only quit the instance with this process id')
    parser.add_argument('--node-relaunch', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--node-qualify', type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--response-diagnostics", action="store_true",
                        help="log real response readouts and expose Settings without taking focus")
    return parser.parse_args(argv)


def stay_awake(process_info=None):
    """An activity that keeps macOS from napping Beamer or coalescing its timers, which made its
    links answer seconds late and drop (test_app_nap.py); idle system sleep is still allowed. The
    token returned must be kept for as long as Beamer runs."""
    process_info = process_info or AppKit.NSProcessInfo.processInfo()
    return process_info.beginActivityWithOptions_reason_(
        AppKit.NSActivityUserInitiatedAllowingIdleSystemSleep | AppKit.NSActivityLatencyCritical,
        "Beamer's links answer the other machines within two seconds",
    )


class LaunchIndicator:
    def __init__(self, hidden=False):
        self.window = None
        if hidden:
            return
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (360, 120)), AppKit.NSWindowStyleMaskTitled,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setTitle_("Beamer")
        label = AppKit.NSTextField.labelWithString_(tr("Starting Beamer…"))
        label.setFrame_(((24, 64), (312, 24)))
        self.window.contentView().addSubview_(label)
        self.progress = AppKit.NSProgressIndicator.alloc().initWithFrame_(((24, 32), (312, 16)))
        self.progress.setIndeterminate_(True)
        self.progress.setUsesThreadedAnimation_(True)
        self.window.contentView().addSubview_(self.progress)
        self.window.center()
        self.window.orderFront_(None)
        self.progress.startAnimation_(None)
        self.window.displayIfNeeded()

    def close(self):
        if self.window is not None:
            self.progress.stopAnimation_(None)
            self.window.orderOut_(None)
            self.window.close()
            self.window = None


def main(argv=None):
    args = parse_args(argv)
    if sys.platform != "darwin":
        raise SystemExit("Beamer must run on macOS")
    if args.quit:
        ok = request_running_quit(instance_socket_path(), pid=args.quit_pid)
        if ok and args.quit_pid is not None:
            ok = wait_for_pid_exit(args.quit_pid, timeout=5.0)
        raise SystemExit(0 if ok else 1)
    from core import node_receiver_runtime as node_mode
    role_path = Path(args.config).expanduser() if args.config else Path.home() / 'Library/Application Support/Beamer/settings.json'
    if role_path.name == 'config.json':
        role_path = role_path.with_name('settings.json')
    try:
        role = node_mode.startup_role(role_path)
    except node_mode.RecoveryRequired as exc:
        raise SystemExit(str(exc)) from exc
    if args.node_qualify:
        from core.node_qualification import qualify
        return qualify(role_path, 'macos', args.node_qualify)
    instance_lock = node_mode.wait_for_claim(acquire_instance_lock) if args.node_relaunch else acquire_instance_lock()
    if instance_lock is None:
        if not args.response_diagnostics:
            request_running_instance(instance_socket_path())
        return
    if role['role'] == 'node':
        import node_shell_mac
        def restart_node():
            node_mode.launch_again(role_path)
            rumps.quit_application()
        try:
            return node_shell_mac.run(role_path, app_version=VERSION, restart=restart_node, hidden=args.hidden)
        finally:
            instance_lock.close()
    AppKit.NSApplication.sharedApplication()
    theme.init_fonts()
    logger = configure_logging()
    crash_log.install(LOG_DIRECTORY, logger)
    from core import thread_cpu_log
    thread_cpu_log.start(logger)
    # Which faces actually carried the window: the only way to tell the bundled copies failed to
    # register is to say what was used instead.
    logger.info("type: %s / %s", theme.sans(), theme.mono())
    settings_store = SettingsStore(args.config)
    from node_window import run as run_node_window
    if node_runtime.dispatch(settings_store.path, platform='mac', run=run_node_window, hidden=args.hidden):
        instance_lock.close()
        return
    try:
        settings_store.usable()
    except ValueError as exc:
        logger.warning("settings cannot be used by this version: %s", exc)
        node_runtime.recover(settings_store.path, platform='mac', run=run_node_window,
                             read=settings_store.usable, hidden=args.hidden)
        instance_lock.close()
        return
    try:
        cfg = settings_store.load()
    except SettingsError as exc:
        if Path(settings_store.path).exists():
            logger.warning("settings not loaded: %s", exc)
        else:
            logger.info("first run: no settings yet, starting from the defaults")
        cfg = editable_default_config()
    install(cfg.language)
    theme.set_ui_font(cfg.ui_font)
    indicator = LaunchIndicator(hidden=args.hidden or args.response_diagnostics)
    try:
        controller = startup_controller(cfg, settings_store, logger)
        app = TrayApp(controller, settings_store, logger, hidden=args.hidden)
        app._launch_indicator = indicator
    except BaseException:
        indicator.close()
        raise
    def legacy_node_policy(peer):
        state = getattr(app, '_node_parent_state', None)
        if state is None or peer not in state.nodes:
            return False
        app._node_management(peer)
        return True
    app.control_window._legacy_node_policy = legacy_node_policy
    app.response_diagnostics = args.response_diagnostics
    shell_send_mac.register_service_in_background(AppKit.NSBundle.mainBundle().bundlePath(), logger)
    def _handle_remote_quit():
        pending = quit_reason.peek()
        reason, source = pending if pending is not None else ("instance-pipe", None)
        _call_on_main_common(lambda: app.quit_app(reason=reason, source=source))

    instance_server = InstanceSignalServer(
        instance_socket_path(), lambda: AppHelper.callAfter(app.open_window, None),
        app.control_window.shell_request,
        quit=_handle_remote_quit,
    )
    instance_thread = threading.Thread(target=instance_server.serve_forever, daemon=True)
    instance_thread.start()
    awake = stay_awake()  # noqa: F841  (held until Beamer quits)
    controller.start()
    if args.hidden or args.response_diagnostics:
        # rumps.run activates unconditionally; prohibited policy blocks that startup activation.
        # show_on_startup restores the configured policy after rumps has entered its event loop.
        AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    try:
        app.run()
    finally:
        global _active_tray
        if not getattr(app, "_quitting", False):
            quit_reason.record("event-loop-exit", overwrite=False)
            quit_reason.log_quit(logger)
        if _active_tray is app:
            _active_tray = None
        indicator.close()
        instance_server.close()
        instance_thread.join(timeout=1)
        try:
            controller.stop()
        finally:
            log_repeat.flush_all()
        instance_lock.close()


def startup_controller(cfg, settings_store, logger):
    """The controller main() hands TrayApp, with node management and Beam attached; also what
    tests/trayapp_startup_probe.py builds, so the startup gate imports what a launch imports."""
    from core.audio_approval import approval_store
    from core.audio_mutes import speaker_mute_store
    book, identity = bridge.links_from_store(settings_store, VERSION)
    controller = WakingController(cfg, logger=logger, book=book, identity=identity, hardware=hardware_mac.hardware_address_towards,
                                  wifi_check=hardware_mac.wifi_with_awdl_at,
                                  audio_approvals_store=approval_store(settings_store.path),
                                  speaker_mute_store=speaker_mute_store(settings_store.path),
                                  awdl_marker=Path(settings_store.path).with_name("awdl-lowered"))
    if book is not None:
        from node_management import attach as attach_node_management
        attach_node_management(controller, settings_store)
    if feature_flags.BEAM_ENABLED:
        try:
            from core.beam_source import preferences
            source = preferences(settings_store.current().get('beam_source'))
            controller.configure_beam_capture(source['trigger_kind'], source['trigger_id'], enabled=source['enabled'])
        except ValueError:
            logger.warning('Beam trigger unavailable; capture stays disabled')
        try:
            controller.beam_endpoint = BeamEndpoint(BeamStore(
                settings_store.path.with_name('beam-library.json'), protocol.id_text(controller.identity()['id'])))
            from core.beam_runtime import BeamRuntime
            from beam_native_mac import Backend
            from beam_consent_ui import Prompt
            controller.beam_prompt = Prompt()
            controller.beam_endpoint.runtime = BeamRuntime(controller.beam_endpoint.store,
                lambda: Backend(controller, lambda action: controller.on_beam_action(action)),
                local_context=lambda: not controller.redirecting and not controller.receiving,
                confirmation=controller.beam_prompt.confirmation)
            controller.beam_prompt.runtime = controller.beam_endpoint.runtime
            controller.beam_endpoint.runtime.local_set_id = ''
        except (ValueError, OSError):
            logger.warning('Beam library unavailable; Beam transport stays disabled')
    return controller


if __name__ == "__main__":
    main()
