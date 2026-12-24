import time

PROCESS_STARTED = time.perf_counter()

import argparse
import ctypes
import ctypes.util
import copy
from dataclasses import replace
import functools
import html
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import platform
import random
import socket
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
from typing import Optional

_X11_THREADS_READY = False
if sys.platform.startswith("linux"):
    try:
        _x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        _x11.XInitThreads.restype = ctypes.c_int
        _X11_THREADS_READY = bool(_x11.XInitThreads())
    except OSError:
        pass

from PySide6.QtCore import QCoreApplication, QFileSystemWatcher, QEvent, QObject, QPoint, QPointF, QRectF, QSignalBlocker, QSize, QStandardPaths, QTimer, Qt, QUrl, Signal, QProcess, QProcessEnvironment, Slot
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QDesktopServices, QIcon, QKeySequence, QPainter, QPixmap, QResizeEvent, QShortcut, QStandardItem, QStandardItemModel, QWindow
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QLayout,
    QMenu,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

# From source, core/ sits beside this folder; the built app bundles it. Behind this folder, not
# before it: the root also holds the Mac's theme.py, which must not stand in for this app's.
sys.path.append(str(Path(__file__).resolve().parent.parent))

import secure_settings
import update_install as update_install_module
from core import update_runtime

import app_config
from core.feature_panels import PANELS, SETTING_ROWS
from feature_details import fold_notes
import action_gate
import beam_page
from core import alpha as core_alpha
from core import desk_zones, edge_segments
from core import crossing_gate, ui_font, ui_text_size, ui_zoom
from core.settings_catalogue import TASK_HELP, TASK_LABEL
from core import disk_usage
from window_zoom import ZoomView
import files_view
import clipboard_view
from core import clipboard as clipboard_sync
from core import custom_colours
from core.local_actions import Runtime as LocalActionRuntime
from virtual_desktop_actions import Backend as LocalActionBackend
from app_config import (
    Config,
    ConfigError,
    SettingsFileError,
    TRIGGER_KEYS,
    TRIGGER_VKS,
    UNRECORDABLE_TRIGGER_VKS,
    default_config,
    default_config_path,
    load_config,
    save_config,
)
from core import crash_log
from core import log_repeat
from core import quit_reason
from core import shell_send
from core import portable_runtime
from core import program_restart
from core import first_setup
from core import readiness
from core.portable_store import PortableStore, PortableStoreError
from core.capture_types import DeadKey, TextInput
from core.i18n import tr
from core import effects
from core import input_sources
from core import key_routes
from core import phone_zone
from core.file_transfer import FileTransfers, TERMINAL, send_status_text
from core.diagnostics import DiagnosticBuffer
from diagram import AtlasCanvas, PushStrip
from edge_glow import EdgeGlow, PreviewLoop
from frame_clock import set_divisor
from effect_overlay import EffectOverlay, desktop_box, logical_point
from effect_overlay_x11 import EffectOverlayX11Proxy, available as xwayland_available
from draw_overlay import DrawCrossing
from identify_overlay import IdentifyScreens
import pointer_style_overlay
from effect_previews import DesignPreviewFrame, LibraryPreview, ShakeStill, TileHover
from effect_library import EffectLibrary, PaletteChoice
from core import idle_pointer
from core import ignored
import motion
from core import pairing
from core import key_names, keytable
from core import peerlist
from core import display_identity
from core.pairing import PairingService, local_address_towards
import machines_win
import grouped_settings
import linux_desktop
import mobile_page
import feature_ledger
import pages_win
from design_scope import TargetChoice
import hardware_win
import peers_view
import platform_parts
import blocked_input
import blocked_release
import qr_code
import quit_signals as quit_signals_module
import runtime_leftovers
import global_shortcut_portal
import portal
from core import protocol
from core import media_key_policy
from core import settings_sync
from core import group_runtime
from core import input_blocked
from core import i18n
from core.i18n import matches_translation, N_, joined, tr, trc
from core import receiver, setup_once
from core.receive_awake import ReceiveAwake
from core.receiver import LinkResponder, ServerState
from core import return_edge
from core import return_edge as crossing
from core import settings_sync
from core import ways, crossing_state, profiles
from core import feature_flags
from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore
from core.beam_gestures import CaptureContext
from beam_capture import BeamCaptureController
from core.desktop_context import DesktopContextFeed
from core import mobile_access
from core.receive_awake import ReceiveAwake

from core.identify_screens import display_numbers
from sender import OWN_PLATFORM, LinkSender
from shake_stroke import shake_stroke
import theme
import tray_glyph
from tray_menu_qt import AudioActions, add_tray_action, add_tray_submenu, pending_audio_icon, set_menu_caption
from core.session_front import SessionFront
from core.tray_audio import apply_audio_action, audio_menu
from core.tray_menu import DesktopPresence, desktop_labels
from core.tray_response import TrayResponseCounter
import tokens
from core import updates
import widgets
from support_export import SupportExportDialog

_NATIVE_PLATFORM = sys.platform

if _NATIVE_PLATFORM == "win32":
    import secure_desktop_win

QPushButton = widgets.ActionButton

LOGGER = logging.getLogger(__name__)
VEIL_SIZE = 16


def update_checks_enabled(config):
    """Settings that could not be read confer nothing: a user who switched the check off keeps it
    off while the file is locked or half-written, rather than making the request anyway."""
    return config is not None and bool(config.check_updates)

# The repo-root VERSION file is the one place the version is set; build.spec bundles it.
try:
    VERSION = (Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent.parent) / "VERSION").read_text().strip()
except OSError:
    VERSION = "dev"

HOME_PAGE = "https://kalkmancode.co.uk/beamer"
HOME_PAGE_TEXT = N_("Beamer’s website")

STATUS_TITLES = {
    ServerState.STOPPED: N_("Receiver stopped"),
    ServerState.WAITING: N_("Waiting for a computer"),
    ServerState.CONNECTED: N_("Computer connected"),
    ServerState.ERROR: N_("Receiver needs attention"),
}

# The short word beside the sidebar's link dot -- STATUS_TITLES is a sentence, this is one word.
SIDEBAR_LINK_WORDS = {
    ServerState.STOPPED: N_("Stopped"),
    ServerState.WAITING: N_("Waiting"),
    ServerState.CONNECTED: N_("Connected"),
    ServerState.ERROR: N_("Error"),
}

HEADING_ROLE = {
    "signal": "heading",
    "off": "heading",
    "amber": "heading",
    "fault": "heading-fault",
}

EDGE_CHOICES = pages_win.SIDE_CHOICES
CORNER_CHOICES = (
    ("top_left", N_("Top-left")),
    ("top_right", N_("Top-right")),
    ("bottom_left", N_("Bottom-left")),
    ("bottom_right", N_("Bottom-right")),
)
TRIGGER_STYLE_CHOICES = (("double_tap", N_("Double-tap")), ("hold", N_("Hold")))
MODIFIER_STYLE_CHOICES = (
    ("semantic", N_("Same shortcuts")),
    ("positional", N_("Same positions")),
    ("mac_layout", N_("Mac keyboard layout")),
)
MODIFIER_NOTES = {
    "semantic": N_("On a Mac, Ctrl acts as Command and the Windows key acts as Control."),
    "positional": N_("On a Mac, Ctrl stays Control and the Windows key acts as Command."),
    "mac_layout": N_("On a Mac, Alt acts as Command, the Windows key as Option and Ctrl as Control."),
}
IGNORED_NOTES = {
    "filled": N_("These keys and buttons still work here when you control another computer."),
    "empty": N_("Add a key or button to keep here, such as volume up or the mouse back button."),
}
FULL_SCREEN_CHECK_MS = 1000
LATE_TRAY_CHECK_SECONDS = 5.0
# How long a dragged slider waits, still, before the value it settled on is written to disk.
SETTLE_MS = 300


def asset_path(name: str) -> Path:
    """Locate a bundled asset, honouring PyInstaller's onefile extraction dir."""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent
    return base / name


def xwayland_effects_available() -> bool:
    return xwayland_available(platform_parts.WAYLAND, os.environ)


ICON_PATH = asset_path("Beamer.ico")

# The OS parts keep their Windows names so the code and its tests read as before; on Linux they are
# the X11 or the portal back ends (platform_parts).
autostart_win = platform_parts.autostart
capture_win = platform_parts.capture
desktop_win = platform_parts.desktop
firewall_win = platform_parts.firewall


# Where configure_logging put the log, for the tray's Open log folder.
LOG_PATH: Optional[Path] = None


def linux_guidance_applies() -> bool:
    """The desktop notes cover KDE Plasma and GNOME; on any other desktop there is nothing to read."""
    return sys.platform.startswith("linux") and linux_desktop.desktop() in ("kde", "gnome")


def _host_name():
    # platform.node() can start a shell to query the Windows version.
    try:
        return socket.gethostname()
    except OSError:
        return ""


def machine_name(name=""):
    if name:
        return name[:protocol.MAX_NAME_CHARS]
    suffix = " (Portable)" if portable_runtime.enabled() else ""
    return pairing.machine_name()[:protocol.MAX_NAME_CHARS - len(suffix)] + suffix


class _LockScreenOnly:
    """Portable never signals an unlock provider, but it still sees the lock screen, so a locked
    portable PC sends its owner home like an installed one (GitHub #5)."""

    def __init__(self, unlock):
        self.is_locked = unlock.is_locked

    @staticmethod
    def ensure_unlocked() -> bool:
        return False


def responder_unlock(unlock, portable: bool):
    return _LockScreenOnly(unlock) if portable and unlock is not None else unlock


def _source_receipt() -> dict:
    if hasattr(sys, "_MEIPASS"):
        receipt_path = Path(sys._MEIPASS) / "SOURCE_SHA.json"
    else:
        receipt_path = Path(__file__).resolve().parent.parent / "SOURCE_SHA.json"
    try:
        return json.loads(receipt_path.read_text())
    except (OSError, ValueError):
        return {}


def packaged_build() -> Optional[str]:
    """Numeric build stamped into a packaged build's SOURCE_SHA.json, or None in a source run."""
    raw = _source_receipt().get("build_count")
    if isinstance(raw, bool) or raw is None:
        return None
    text = str(raw).strip()
    return text if text.isdigit() and int(text) > 0 else None


def configure_logging() -> Optional[Path]:
    global LOG_PATH
    candidates = [default_config_path().parent]
    if not portable_runtime.enabled():
        candidates.append(Path(tempfile.gettempdir()) / "Beamer")
    for directory in candidates:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            log_path = directory / "Beamer.log"
            handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=4, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
            root_logger = logging.getLogger()
            # BEAMER_DEBUG=1 logs every injected key by name, which is the only
            # way to tell a key the Mac never sent from one Windows swallowed.
            root_logger.setLevel(logging.DEBUG if os.environ.get("BEAMER_DEBUG") else logging.INFO)
            root_logger.addHandler(handler)
            LOG_PATH = log_path
            # One line per launch, so an install is proved by what is running, not by what is on disk.
            receipt = _source_receipt()
            logging.getLogger("Beamer").info("Beamer %s build %s source %s started (pid %d)", VERSION,
                receipt.get("build_count", "dev"), receipt.get("source_sha", "unknown"), os.getpid())
            return log_path
        except OSError:
            if portable_runtime.enabled():
                raise
            continue
    logging.basicConfig(level=logging.INFO)
    return None


def arrival_method(edge: Optional[str], driver_platform: str) -> str:
    """How input arriving at `edge` came: a Mac's notch crossing lands on this PC's bottom edge,
    and that is the only arrival an effect draws differently. No edge is a peer's shortcut or menu."""
    if edge is None:
        return "switch"
    return "notch" if edge == "bottom" and keytable.is_mac(driver_platform) else "edge"


def _arrival_offset(owner, edge: str, x: float, y: float) -> Optional[float]:
    if edge not in crossing.EDGES:
        return None
    try:
        sender = getattr(owner, "sender", None)
        monitors = (sender._cached_monitors()
                    if sender is not None and hasattr(sender, "_cached_monitors") else None)
        if not monitors:
            box = desktop_box()
            if box.width() > 0 and box.height() > 0:
                monitors = [crossing.Rect(box.x(), box.y(), box.width(), box.height())]
        if monitors:
            return crossing.display_fraction(monitors, edge, (int(round(x)), int(round(y))))
    except Exception:
        return None
    return None


def page_column_width(free: float, grouped=False, maximum=tokens.PAGE_CONTENT_MAX, inset=None) -> float:
    """Keep normal widths; cap wide windows at the shared settings measure."""
    side_inset = (tokens.GROUPED["column_inset"] if grouped else
                  tokens.PAGE_INSET if free >= 640 else tokens.CARD_PADDING) if inset is None else inset
    return min(maximum, max(1, free - 2 * side_inset))


def _ancestors(widget: QWidget):
    parent = widget.parentWidget()
    while parent is not None:
        yield parent
        parent = parent.parentWidget()


def _deliver_geometry(root: QWidget, *, relayout: bool) -> bool:
    """Run a hidden subtree's layouts and hand each widget the resize event Qt is deferring.

    Scroll areas, item views and nested layouts place their contents only in that event, so
    without it a hidden page measures its rows at Qt's default 100 px. A delivered event is
    recorded per size, so repeated settling sends nothing new. `relayout` also runs every layout
    again at its widget's current size: one already run at an older size keeps that geometry
    until a resize event that, hidden, never came. Returns whether anything moved."""
    moved = False
    for _round in range(6):
        tree = [root, *root.findChildren(QWidget)]
        for widget in tree:
            if widget.layout() is not None:
                if relayout:
                    widget.layout().invalidate()
                widget.layout().activate()
        delivered = False
        for widget in tree:
            size = widget.size()
            if widget.property("_beamer_delivered_size") == size:
                continue
            widget.setProperty("_beamer_delivered_size", size)
            QApplication.sendEvent(widget, QResizeEvent(size, QSize()))
            delivered = moved = True
        if not delivered:
            break
    return moved




class ColumnFit(QObject):
    """Keeps a page's column at page_column_width() of the free width, on every resize of its scroll
    area. The free width is the scroll area less a scrollbar's width whether or not one shows: the
    viewport's own width would move with the column, since a column's wrapped text sets whether the
    page needs a scrollbar, so the column would chase its own tail."""

    # The column moved or resized; a window's footer follows the shown page's column with it.
    placed = Signal()

    def __init__(self, scroll: QScrollArea, column: QWidget, *, retain_plain_fit: bool = False) -> None:
        super().__init__(scroll)
        self.scroll = scroll
        self.column = column
        self._fitting = False
        self._settling = False
        self.settled_in = None
        self.settle_trace = []
        self._ledger_fit = None
        self._plain_fit = None
        self._retain_plain_fit = retain_plain_fit
        self._overview_tab_layout = None
        self._crossing_bare_height = None
        # What the column showed when the two-width loop last decided its width, and when any fit
        # last measured it; see _fit_impl.
        self._decided_content = None
        self._fitted_content = None
        self._content_expired = True
        self._remeasure = True
        self._slide_base = None
        self._slide_from = {}
        self._slide_heights = None
        self._last_fit_size = None
        self._fitted_size = None
        self._fitted_once = False
        self._revisiting = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.ensure_fit)
        motion.watch_slides(self._slide_started)
        scroll.installEventFilter(self)
        scroll.viewport().installEventFilter(self)
        column.installEventFilter(self)

    def _available_size(self):
        return self.scroll.contentsRect().width(), self.scroll.viewport().height()

    def ensure_fit(self) -> None:
        available = self._available_size()
        slides = (motion.slides_within(self.column)
                  if self._last_fit_size is None and self._fitted_size == available else ())
        if slides:
            # Content changed under a row sliding open or shut: fit once it lands. Fitted now, the
            # page takes a height the row is only passing through and fits again at the end, and
            # the fit holds back the slide's first frame (435 ms against a 250 ms budget). The
            # timer covers a slide replaced by one that never asks for layout.
            unawaited = False
            for widget, animation in slides:
                if self._await_slide(widget, animation):
                    unawaited = True
            if unawaited or (self._ledger() is not None and self._slide_base is None):
                self._follow_slides(slides)
            self.timer.start(motion.DURATION)
            return
        self._slide_base = None
        self._slide_heights = None
        if (self._retain_plain_fit and self._last_fit_size is None and self._fitted_size == available
                and not self._remeasure and self._plain_fit == (
                    self.column.width(), self._content_signature(),
                    self._plain_height(self.column.layout(), self.column.width()))):
            # A propagated request with unchanged content and height would repeat the same fit
            # and post a new request on the way back up from the Overview document.
            self._last_fit_size = available
        elif (self._last_fit_size is not None and self._ledger_fit is None and not self._retain_plain_fit
                and self._last_fit_size[0] == available[0]):
            # Other plain pages only need to rewrap when their width changes.
            self._last_fit_size = available
        elif self._last_fit_size != available:
            self.fit(remeasure=False)
        self._revisiting = False

    def _await_slide(self, widget, animation) -> bool:
        # Each frame's layout request lands in ensure_fit again; one connection per slide.
        awaiting = animation.__dict__.setdefault("_column_fits", [])
        if self in awaiting:
            return False
        awaiting.append(self)
        animation.finished.connect(self._slide_landed)
        # Each frame moves the page in the same call as the row's own height (the slide's apply is
        # connected first). Followed from the frame's layout request instead, a layout pass in
        # between squeezed the sections against the old page height: Crossing's VM screen fold drew
        # Getting back up to 135 px over the section below for a frame.
        animation.valueChanged.connect(self._slide_frame)
        if motion.target_shown(widget):
            # The opening row's own wrapped labels take their height now, a few ms; unfitted,
            # they show cut to one line until it lands.
            widgets.fit_height_for_width(widget)
        return True

    def _slide_started(self, widget, animation) -> None:
        """Follows a slide in this page from its first frame. Heard of only from the layout request
        that climbs to the column a pass per level, a busy machine drew frames before the fit saw
        the slide (Windows: Getting back 74 px over the section below)."""
        if (self._fitting or not self.scroll.isVisible() or not self.column.isAncestorOf(widget)
                or self._fitted_size != self._available_size()):
            return
        self._await_slide(widget, animation)
        self._follow_slides(motion.slides_within(self.column))

    def _follow_slides(self, slides) -> None:
        """Moves the page's height with the rows sliding open or shut, without measuring the page.
        The fit waits for the landing, and until then the ledger and column keep their old height:
        an opening row squeezed the sections together so that it drew over the one above, and a
        closing row left the spare height to be shared out, stretching its own title."""
        heights = tuple((widget, widget.maximumHeight()) for widget, _animation in slides)
        ledger = self._ledger()
        if ledger is None:
            # A plain page's height comes from its layouts and the scroll area; laid out now, the
            # sliding section and the page grow together. Left to one posted layout request per
            # level, the page lagged a pass behind its first section and squeezed the next ones
            # For example, the Keyboard section drew 22 px over Pointer.
            if heights == self._slide_heights:
                return
            self._slide_heights = heights
            document = self.scroll.widget()
            if document is not None:
                self._activate_above(slides, document)
                QApplication.sendEvent(self.scroll, QEvent(QEvent.Type.LayoutRequest))
            return
        if self._slide_base is None:
            self._slide_base = (ledger.height(), self.column.height())
            self._slide_from = {}
            self._slide_heights = None
        if heights == self._slide_heights:
            return
        self._slide_heights = heights
        moved = 0
        for widget, animation in slides:
            # The height the row had when the page was last fitted: where its first slide in this
            # run started, not the height first seen here, which on a busy machine is a frame or
            # more in (Fedora: the VM screen fold drew Getting back 78 px over the section below).
            # A slide that replaces another keeps the first one's start.
            base = self._slide_from.setdefault(widget, getattr(animation, "slide_from", widget.maximumHeight()))
            reach = widget.minimumSizeHint().height()
            moved += min(widget.maximumHeight(), reach) - min(base, reach)
        ledger_height, column_height = self._slide_base
        column_now = max(column_height + moved, self.scroll.viewport().height())
        moved = column_now - column_height
        # The rows between the slide and the ledger take its new height now, not one posted layout
        # request per level later; until then the row lagged a frame behind the page, and the
        # spare height stretched the next control (Crossing's Key box, 67 to 230 px).
        self._activate_above(slides, ledger)
        if ledger.height() != ledger_height + moved:
            ledger.setFixedHeight(ledger_height + moved)
            self.column.setFixedHeight(column_now)
            self.column.layout().activate()

    @staticmethod
    def _activate_above(slides, top) -> None:
        """Activates the layouts from each sliding row's parent up to `top`, inclusive, bottom up."""
        for widget, _animation in slides:
            owner = widget.parentWidget()
            while owner is not None and (owner is top or top.isAncestorOf(owner)):
                if owner.layout() is not None:
                    owner.layout().activate()
                if owner is top:
                    break
                owner = owner.parentWidget()

    def _slide_frame(self, _value=None) -> None:
        if self._fitting:
            return
        slides = motion.slides_within(self.column)
        # A ledger page follows only once ensure_fit has taken the run's base.
        if slides and (self._slide_base is not None or self._ledger() is None):
            self._follow_slides(slides)

    def _slide_landed(self) -> None:
        # The slide's own finish has run (connected first), so its layout requests are posted;
        # the fit activates its layouts directly rather than waiting for them to climb to the column,
        # and runs now rather than after the event loop's next pass (about 3 ms on the PC).
        if self.scroll.isVisible() and (self._last_fit_size is None or self._slide_base is not None):
            # A run followed from its start may land before any layout request reached the column.
            self._last_fit_size = None
            self.ensure_fit()

    def invalidate(self, *, shown_only: bool = False) -> None:
        """Fit the column again. `shown_only` says the caller only showed or hid widgets, which the
        fit's content signature sees; anything else (a height set in code) is measured again."""
        if self._fitting:
            return
        self._last_fit_size = None
        self._content_expired = True
        if not shown_only:
            self._remeasure = True
            self._plain_fit = None
        if self.scroll.isVisible():
            self.timer.start(0)

    def settle_hidden(self, prepare=None) -> None:
        """Fit a page that is not showing, so its first show finds the layout settled.

        A hidden page keeps the geometry its layouts compute, but Qt defers every resize event
        until the page shows, so the scroll area and the tree views inside it would still carry
        their default sizes. Those events are delivered here at the current size; the deferred
        copies that arrive on show repeat the same sizes. `prepare` runs what the page otherwise
        does from a zero-delay timer after a resize (Design pins or unpins its stage), so the
        measurement does not change again once this returns."""
        if self._fitting or self.scroll.isVisible():
            return
        stack = next((widget for widget in _ancestors(self.scroll) if isinstance(widget, QStackedWidget)), None)
        if stack is None:
            return
        embedded = next((widget for widget in (self.scroll, *_ancestors(self.scroll))
                         if widget.graphicsProxyWidget() is not None), None)
        proxy = embedded.graphicsProxyWidget() if embedded is not None else None
        scene = proxy.scene() if proxy is not None else None
        if scene is not None:
            # At non-100% zoom the settings content is embedded in a graphics proxy. Its QWidget
            # parent chain ends at the content, so settle the owning view and window explicitly.
            for view in scene.views():
                for widget in reversed([view, *_ancestors(view)]):
                    if widget.testAttribute(Qt.WidgetAttribute.WA_PendingResizeEvent):
                        QApplication.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                        widget.setAttribute(Qt.WidgetAttribute.WA_PendingResizeEvent, False)
                    if widget.layout() is not None:
                        widget.layout().invalidate()
                        widget.layout().activate()
                fit_content = getattr(view, "_fit_content", None)
                if fit_content is not None:
                    fit_content()
        # The stack's page may wrap this scroll area (Design); the page takes the showing page's
        # geometry, as the stack would give it on show, and the rest follows from its layouts.
        page = self.scroll
        while page.parentWidget() is not stack:
            page = page.parentWidget()
        for widget in reversed([stack, *_ancestors(stack)]):
            # A window never shown (a tray start) still has its zoom view's viewport at Qt's default
            # 100x30, and an activated layout runs again only on its widget's resize event, which Qt
            # defers while hidden. Settled from there, the content was 98x28 and the first open kept
            # that split: the bottom third blank and the Map cut off. Each ancestor gets its
            # deferred event first, so the zoom view fits its content to the window. Clearing the
            # flag marks it delivered; Qt sets it again on the next hidden geometry change.
            if widget.testAttribute(Qt.WidgetAttribute.WA_PendingResizeEvent):
                QApplication.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                widget.setAttribute(Qt.WidgetAttribute.WA_PendingResizeEvent, False)
            if widget.layout() is not None:
                widget.layout().activate()
        current = stack.currentWidget()
        page.setGeometry(current.geometry() if current is not None and current is not page
                         else stack.contentsRect())
        self._settling = True
        widgets.measure_hidden(True)
        try:
            # Real resize events are not recorded, so a page shown and resized since its last
            # settle starts afresh: every widget is told its size once more.
            for widget in (page, *page.findChildren(QWidget)):
                widget.setProperty("_beamer_delivered_size", None)
            _deliver_geometry(page, relayout=True)
            self._preset_width()
            ledgers = self.column.findChildren(feature_ledger.CapabilityLedgerPage)
            self.settled_in = None
            self.settle_trace = []
            for passes in range(1, 7):
                if prepare is not None:
                    prepare()
                # Layouts run again at their current sizes; the requests that posts are read now,
                # against the last snapshot, rather than on the first visit.
                _deliver_geometry(page, relayout=True)
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                for ledger in ledgers:
                    if passes == 1 or ledger._adapt_dirty:
                        ledger.settle_hidden()
                if self._last_fit_size != self._available_size():
                    self.fit(remeasure=False)
                # A changed hint or a widget still moving earns one more pass; the closing fit
                # above is the cheap cached one a visible page runs once its requests settle.
                moved = _deliver_geometry(page, relayout=False)
                if not moved:
                    # The requests that delivery posted are read now; a visible page would answer
                    # them with its cheap cached fit, which also keeps the fitted size on record.
                    # Without it the first visit compares viewport heights, and a page whose
                    # footer wraps differently is 2 px shorter, as measured on the Transfers page.
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    if self._last_fit_size != self._available_size():
                        self.fit(remeasure=False)
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                dirty = [ledger for ledger in ledgers if ledger._adapt_dirty]
                self.settle_trace.append((passes, moved, len(dirty), self._last_fit_size, self._available_size()))
                if not moved and not dirty and self._last_fit_size == self._available_size():
                    self.settled_in = passes
                    break
        finally:
            widgets.measure_hidden(False)
            self._settling = False

    def fit(self, *, remeasure=True) -> None:
        if self._fitting:
            return
        self.timer.stop()
        self._slide_heights = None
        if not (self.scroll.isVisible() or self._settling):
            if remeasure:
                self._last_fit_size = None
            return
        if remeasure:
            self._last_fit_size = None
            self._plain_fit = None
        content_changed = self._last_fit_size is None
        revisiting = self._revisiting and not remeasure
        self._revisiting = False
        self._fitting = True
        available = self._available_size()
        try:
            retained_tab_order = self._fit_impl(revisiting=revisiting)
            overview = self.column.__dict__.get('overview_controller')
            if overview is not None:
                tab_layout = overview.tab_layout()
                if tab_layout != self._overview_tab_layout:
                    widgets.order_tab_groups([self.scroll], child_order=overview.tab_child_order())
                    self._overview_tab_layout = tab_layout
            elif content_changed and not retained_tab_order:
                widgets.order_tab_groups([self.scroll])
            # Consume requests caused by the fit's own minimum-height constraints while
            # the transaction is still active. Hidden content requests remain dirty.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self._last_fit_size = self._fitted_size = available
            self._fitted_once = True
        finally:
            self._fitting = False
        if self._last_fit_size != self._available_size():
            self.timer.start(0)

    @staticmethod
    def _register_stale(ledger) -> bool:
        """Whether the ledger's register (its table of rows, sized from its model) must refit."""
        register = getattr(ledger, "register", None)
        return callable(getattr(ledger, "_fit_register", None)) and (
            register is None or getattr(ledger, "_register_layout_dirty", True)
            or getattr(ledger, "_register_fit_width", None) != max(1, register.viewport().width()))

    @classmethod
    def _ledger_overhead(cls, ledger, layout, width) -> int:
        """The column's height outside the ledger at this width, after the ledger refits to it."""
        if cls._register_stale(ledger):
            ledger._fit_register()
        # Attached rows and their controls share the page's one scroll range.
        margins = layout.contentsMargins()
        overhead = margins.top() + margins.bottom()
        visible = 0
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is None or widget.isHidden():
                continue
            visible += 1
            if widget is ledger:
                continue
            overhead += max(widget.minimumHeight(), widget.minimumSizeHint().height(),
                            widget.heightForWidth(width) if widget.hasHeightForWidth()
                            else widget.sizeHint().height())
        return overhead + max(0, visible - 1) * layout.spacing()

    def _content_signature(self):
        """What decides the column's wrapped height besides its width: the app's style and font,
        which widgets show, and the role and text or choices of each. Anything else that sets a
        height reaches the fit as a plain invalidate, or as the register's own dirty mark."""
        column = self.column
        app = QApplication.instance()
        signature = [app.styleSheet(), app.font().key()]
        for widget in widgets.shown_tree(column, QWidget.isVisible if column.isVisible()
                                         else lambda widget: widget.isVisibleTo(column))[1:]:
            role = widget.property("vernier")
            if isinstance(widget, (QLabel, QAbstractButton, QLineEdit)):
                signature.append((widget, role, widget.text()))
            elif isinstance(widget, QComboBox):
                signature.append((widget, role, tuple(widget.itemText(index) for index in range(widget.count()))))
            else:
                signature.append((widget, role))
        return signature

    def _ledger(self):
        from crossing_page_qt import CrossingPage
        layout = self.column.layout()
        return next((layout.itemAt(index).widget() for index in range(layout.count())
                     if isinstance(layout.itemAt(index).widget(),
                                   (feature_ledger.CapabilityLedgerPage, CrossingPage))),
                    None) if layout is not None else None

    def _preset_width(self) -> None:
        """Give a page that has never been fitted its column width before it first shows.

        Its rows adapt when they first show; at Qt's default 100 px width that adaptation is
        thrown away by the fit that follows, which then adapts every row again."""
        if self._fitted_once or self._fitting:
            return
        layout = self.column.layout()
        if layout is None:
            return
        free = (self.scroll.contentsRect().width() if self._ledger() is not None
                else self.scroll.width() - 16)
        if free <= 1:
            return
        width = round(page_column_width(free, bool(self.column.property('grouped_page')),
                                        self.column.property('content_max') or tokens.PAGE_CONTENT_MAX,
                                        self.column.property('content_inset')))
        if width != self.column.width():
            self.column.setFixedWidth(width)
            layout.activate()

    @staticmethod
    def _plain_height(layout, width) -> int:
        if layout is None:
            return 0
        if layout.hasHeightForWidth() and width > 0:
            return layout.totalHeightForWidth(width)
        return layout.sizeHint().height()

    def _fit_impl(self, *, revisiting) -> bool:
        from crossing_page_qt import CrossingPage
        scroll_bar = self.scroll.verticalScrollBar()
        saved_scroll = scroll_bar.value()
        layout = self.column.layout()
        ledger = self._ledger()
        if ledger is None:
            width = round(page_column_width(self.scroll.width() - 16, bool(self.column.property('grouped_page')),
                                            self.column.property('content_max') or tokens.PAGE_CONTENT_MAX,
                                            self.column.property('content_inset')))
            if width != self.column.width():
                self.column.setFixedWidth(width)
                if layout is not None:
                    widgets.activate_layouts(self.column)
            overview = getattr(self.column, 'overview_controller', None)
            if overview is not None:
                overview.fit(width, self.scroll.viewport().height())
            height = self._plain_height(layout, width) if self._retain_plain_fit else None
            if self._remeasure or self._plain_fit != (width, self._content_signature(), height):
                widgets.fit_height_for_width(self.column)
                if self._retain_plain_fit:
                    height = self._plain_height(layout, width)
                self._plain_fit = (width, self._content_signature(), height)
            self._remeasure = False
        else:
            self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            # Whether the page needs its scrollbar comes from the content's own height, never from
            # the viewport's width: the viewport lags a pass behind. A column sized to fill a viewport
            # that then shrinks shows a bar until the page is resized, and reading that bar left the
            # column a bar's width narrow once it went, as on the App page at 480 and 512.
            bare = self.scroll.contentsRect().width()
            viewport_height = self.scroll.viewport().height()
            width = self.column.width()
            # Content layout requests invalidate the width decision, including text that
            # unwraps only at the wider width. A hide/show cycle does not expire it.
            last = self._ledger_fit
            expired = self._content_expired
            cached = False
            retained_tab_order = False
            content = None
            mid_slide = bool(motion.slides_within(self.column))
            if (last is not None and last[0] == bare and last[2] == width
                    and self._last_fit_size is not None and not expired
                    and (not isinstance(ledger, CrossingPage) or last[1] == viewport_height)):
                overhead, natural_height = last[3:]
                content = self._fitted_content
                cached = True
            elif last is not None and last[0] == bare and last[2] == width:
                content = self._content_signature()
                height_only = last[1] != viewport_height
                if (height_only and isinstance(ledger, CrossingPage) and not mid_slide
                        and not self._remeasure and not self._register_stale(ledger)
                        and content == self._fitted_content == self._decided_content
                        and self._crossing_bare_height is not None
                        and (self._crossing_bare_height > last[1])
                        == (self._crossing_bare_height > viewport_height)):
                    # A footer can change the viewport height on first show. Keep the measured
                    # widths only while the full-width candidate makes the same scrollbar decision.
                    overhead, natural_height = last[3:]
                    cached = True
                elif (not height_only and expired and not self._remeasure and not self._register_stale(ledger)
                        and content == self._fitted_content == self._decided_content):
                    # Only shown or hidden since, and back to exactly what the last fit measured and
                    # the two-width loop decided on (a disclosure opened and shut again, its slide
                    # landed): every minimum and height is already the one this content takes.
                    # Measuring Crossing again costs 10 to 35 ms on the PC after its 200 ms slide;
                    # the budget is 250. The landed row's layouts still run now, or
                    # their requests reach the column after this fit and start another.
                    widgets.activate_layouts(ledger)
                    overhead, natural_height = last[3:]
                    cached = True
                elif (revisiting and not height_only and not self._remeasure and not mid_slide
                      and isinstance(ledger, CrossingPage) and not expired
                      and content == self._fitted_content == self._decided_content):
                    # The stacked widget posts layout requests when it shows an already fitted deck.
                    # Reuse the measurement if the visible controls and viewport stayed the same.
                    overhead, natural_height = last[3:]
                    cached = True
                    retained_tab_order = True
                elif not height_only and (not expired or (content == self._decided_content and not self._remeasure)):
                    # Each width of the loop costs a full measurement. A plain invalidate still
                    # runs the loop: its change may show only at the other width (a word that
                    # moves up a line only when wider; test_settings_inspector).
                    overhead = self._ledger_overhead(ledger, layout, width)
                    natural_height = ledger.natural_height()
                    cached = (overhead, natural_height) == last[3:]
                    if (not cached and isinstance(ledger, CrossingPage) and not mid_slide
                            and not expired and not self._remeasure
                            and content == self._fitted_content == self._decided_content
                            and self._crossing_bare_height is not None
                            and self._crossing_bare_height > viewport_height
                            and overhead + max(80, natural_height) > viewport_height):
                        # Deferred resize requests can refine the measured height after a fold.
                        # With identical content and the bar still needed, probing both widths
                        # again posts the same resize requests indefinitely.
                        cached = True
            # A fit while a row slides (a resize, a direct fit) measures a height the row is only
            # passing through, under a signature that already reads as landed: never skip on it.
            if cached:
                self._content_expired = False
                self._remeasure = mid_slide
                self._fitted_content = content
            else:
                self._crossing_bare_height = None
                for free in (bare, bare - scroll_bar.width()):
                    width = round(page_column_width(free, bool(self.column.property('grouped_page')),
                                                    self.column.property('content_max') or tokens.PAGE_CONTENT_MAX,
                                                    self.column.property('content_inset')))
                    if width != self.column.width():
                        self.column.setFixedWidth(width)
                        layout.activate()
                    overhead = self._ledger_overhead(ledger, layout, width)
                    natural_height = ledger.natural_height()
                    if isinstance(ledger, CrossingPage) and free == bare:
                        self._crossing_bare_height = overhead + max(80, natural_height)
                    if overhead + max(80, natural_height) <= viewport_height:
                        break
                self._decided_content = self._fitted_content = self._content_signature()
                self._content_expired = False
                self._remeasure = mid_slide
            self._ledger_fit = (bare, viewport_height, width, overhead, natural_height)
            ledger_height = max(80, viewport_height - overhead, natural_height)
            height = max(viewport_height, overhead + ledger_height)
            size_changed = False
            if (ledger.height() != ledger_height
                    or ledger.minimumHeight() != ledger_height
                    or ledger.maximumHeight() != ledger_height):
                ledger.setFixedHeight(ledger_height)
                size_changed = True
            if (self.column.height() != height
                    or self.column.minimumHeight() != height
                    or self.column.maximumHeight() != height):
                self.column.setFixedHeight(height)
                size_changed = True
            layout.activate()
            # The scroll area takes the column's new height through a posted layout request, a loop
            # pass after the fit, one 15 ms timer tick on Windows; since rows19's slides move the
            # column every frame, that late resize ran past the 250 ms fold settle budget (RIGSUITE).
            document = self.scroll.widget()
            if document is not None and document.layout() is not None:
                # Activating sets the document's new minimum; the scroll area applies it only when
                # its viewport's layout request is delivered (probed: activate alone left it a pass late).
                document.layout().activate()
                QCoreApplication.sendPostedEvents(self.scroll.viewport(), QEvent.Type.LayoutRequest)
            scroll_bar.setValue(min(saved_scroll, scroll_bar.maximum()))
            if size_changed and isinstance(ledger, CrossingPage) and ledger.showing_extras:
                focused = QApplication.focusWidget()
                if focused is not None and ledger.extras.isAncestorOf(focused):
                    self.scroll.ensureWidgetVisible(focused, 0, 12)
            return retained_tab_order
        if layout is not None:
            if height is None:
                height = self._plain_height(layout, width)
            self.column.setMinimumHeight(height)
            document = self.scroll.widget()
            viewport = self.scroll.viewport()
            # Lowering the column floor leaves the old document allocation after filtering.
            size = QSize(viewport.width(), max(height, viewport.height()))
            if document.size() != size:
                document.resize(size)
                document.updateGeometry()
        scroll_bar.setValue(min(saved_scroll, scroll_bar.maximum()))
        return False

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        column = getattr(self, "column", None)
        if column is None:
            return False
        if watched is column and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self.placed.emit()
        if self._fitting:
            return False
        if watched is column and event.type() == QEvent.Type.LayoutRequest:
            self._last_fit_size = None
            # Overview has no animated layout. Its revisit only reposts the same geometry.
            if not self._retain_plain_fit:
                self._plain_fit = None
            if self.scroll.isVisible():
                self.timer.start(0)
        elif watched is self.scroll and event.type() == QEvent.Type.Hide:
            self.timer.stop()
            self._revisiting = False
            # A slide that lands while the page is hidden is not followed to its end; the next run
            # takes a fresh base.
            self._slide_base = None
            self._slide_from = {}
            self._slide_heights = None
        elif watched is self.scroll and event.type() == QEvent.Type.Resize and not self._fitted_once:
            # Pending resizes reach the scroll area before its children's show events.
            self._preset_width()
            if self.scroll.isVisible() and self._last_fit_size != self._available_size():
                self.timer.start(0)
        elif event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            if watched is self.scroll and event.type() == QEvent.Type.Show:
                self._revisiting = self._fitted_once
            if self.scroll.isVisible() and (self._revisiting or self._last_fit_size != self._available_size()):
                # QScrollArea must finish resizing its document before constraints change.
                self.timer.start(0)
        return False


class _PurposeLabel(QLabel):
    def __init__(self, text: str):
        super().__init__(text)
        self.full_text = text
        self.elided = False
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("vernier", "note")
        self.setWordWrap(True)
        self.setMaximumWidth(tokens.READING_WIDTH)
        self.setMinimumWidth(0)
        # No floor yet: measured here, before the window's style sheet reaches the label, it was a
        # line of the body face, not the note face it shows, and the column fit kept it as the
        # label's base. sizeHint holds the height until the first show fits it (windows-82).

    def set_elided(self, elided: bool) -> None:
        self.elided = elided
        self.setWordWrap(not elided)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored if elided else QSizePolicy.Policy.Preferred,
                             QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(not elided)
        self.setSizePolicy(policy)
        self._refresh_text()
        self._fit_height()

    @theme.qt_override
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_text()
        self._fit_height()

    @theme.qt_override
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_text()
        self._fit_height()

    @theme.qt_override
    def sizeHint(self):
        # QLabel guesses a wrapped label's preferred height from a shape it might take, not from
        # the width it has: one line of "Choose how Beamer starts up." hinted 30-32 px against a
        # 17 px height for its width. Whether the page header then grew to the guess depended on
        # whether a column fit had pinned it, so a fresh start and a live font switch spaced the
        # same page differently (#82, windows-82). The hint is the height for the width it gets.
        hint = super().sizeHint()
        if self.wordWrap():
            width = self.width() if self.width() > 0 else self.maximumWidth()
            hint.setHeight(max(0, self.heightForWidth(min(width, self.maximumWidth()))))
        return hint

    def refresh_fonts(self) -> None:
        # theme font hook. The column fit's remembered base was measured in the old face, and
        # pinned the label at the old height after a live switch (windows-82).
        self.__dict__.pop("_column_fit_base_height", None)
        self.__dict__.pop("_column_fit_applied_height", None)
        self._refresh_text()
        self._fit_height()

    def _fit_height(self) -> None:
        if self.wordWrap() and self.width() > 0:
            key = (self.text(), self.width(), self.font().key())
            if key == self.__dict__.get("_fitted_height_key"):
                return
            self._fitted_height_key = key
            # QLabel's height for a width includes its current floor, so a floor from an older face
            # or a narrower width kept itself: the header held a blank line under a purpose that
            # had wrapped while the page was being built. Measure without it.
            if self.minimumHeight():
                self.setMinimumHeight(0)
            height = max(0, self.heightForWidth(self.width()))
        else:
            self.__dict__.pop("_fitted_height_key", None)
            height = max(0, QLabel.sizeHint(self).height())
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)
        self.updateGeometry()

    def _refresh_text(self) -> None:
        text = self.full_text
        if self.elided:
            elided = self.fontMetrics().elidedText(
                self.full_text, Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width())
            )
            text = pages_win.complete_word_elision(self.full_text, elided)
        if self.text() != text:
            QLabel.setText(self, text)


class StatusBridge(QObject):
    """Marshals receiver-thread status callbacks onto the GUI thread."""

    changed = Signal(object, str)
    response_time = Signal()
    # The fourth names which third of the edge a Part of the edge push is in, else None.
    pressure = Signal(str, float, bool, object)
    local_pressure = Signal(str, float, bool, object)
    own_screens_pressure = Signal(str, float, bool, object, object)
    local_actions_changed = Signal(object)
    local_zone_runtime_changed = Signal()
    portal_displays_changed = Signal()
    beam_call = Signal(object)
    # The authenticated peer travels with the queued arrival, since ownership can change first.
    arrived = Signal(str, str, float, float, object, object)
    firewall = Signal(object)
    admin_changed = Signal(object)
    # A pairing this PC hosted finished and was stored: the new peer entry.
    paired = Signal(object)
    # A pairing this PC requested ended: (the entry stored or None, the error or None).
    pair_finished = Signal(object, object)
    # The other direction: this PC's own input going to the Mac.
    sending = Signal(bool, str)
    redirecting = Signal(bool)
    veil = Signal(bool)
    # A peer began or stopped driving this PC: its id as base64, "" when none does.
    owner = Signal(str)
    # A link learnt something about a peer and saved it, or came up or went down.
    peers_changed = Signal()
    key_routes_changed = Signal()
    audio_approval_changed = Signal(str)
    audio_portal_activated = Signal(object, str, object)
    notice_activated = Signal(str, object)
    audio_fix_highlighted = Signal()
    groups_changed = Signal()
    # A phone that offers control changed its Mobile row (offered, accepted, stopped).
    reverse_offers_changed = Signal()
    # Either link, telling us a peer's side changed: peer, edge, stamp, author, way_back, way_back_by.
    arrangement = Signal(str, str, int, str, object, object)
    # Either link, carrying a peer's Same on all machines state: (peer id, data).
    settings = Signal(str, object)
    paired_setup = Signal(str, object, object)
    identify = Signal(object)
    shook_home = Signal(object)
    escaped_home = Signal(object)
    phone_layout = Signal(str, object)
    pointer_style = Signal(object)
    alert = Signal(str, str)
    file_receive_consent = Signal(object)
    # Windows refused input from the peer driving this PC because of the foreground: (blocker, kind).
    input_blocked = Signal(object, str)
    crossing_blocked = Signal(object)
    session_front = Signal()
    ssh_copy = Signal(str)
    beam_feedback = Signal(str)
    beam_armed = Signal()
    # (version, url) when a newer Beamer is out, else None.
    update = Signal(object)
    update_check = Signal(str, object)
    update_install_callback = Signal(object)
    permission = Signal(str, str, str, bool)
    headless_callback = Signal(object)
    screen_ink = Signal(object)


def _admin_setting_offered() -> bool:
    """A saved preference is no proof that this process can control admin windows."""
    import admin_mode
    return not platform_parts.firewall.is_elevated() and not admin_mode.unavailable_reason()


def _instance_server_name() -> str:
    if sys.platform == "win32":
        kernel32 = _windows_kernel32()
        session = ctypes.c_ulong()
        if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session)):
            raise OSError("Beamer could not identify its Windows session")
        return f"Beamer.Receiver.{session.value}{portable_runtime.instance_suffix()}"
    suffix = f"Beamer.Receiver.{os.getuid()}"
    if sys.platform.startswith("linux"):
        runtime_location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)
        directory = Path(runtime_location) if runtime_location else Path(tempfile.gettempdir())
        directory.mkdir(parents=True, exist_ok=True)
        return str(directory / f"{suffix}.sock")
    return suffix


def send_instance_activation(name: Optional[str] = None, activation_token: Optional[str] = None,
                             timeout_ms: int = 2000) -> bool:
    name = name or _instance_server_name()
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        socket = QLocalSocket()
        socket.connectToServer(name)
        if socket.waitForConnected(100):
            payload = json.dumps({"activation_token": activation_token or ""}).encode("utf-8") + b"\n"
            socket.write(payload)
            return socket.waitForBytesWritten(max(1, int((deadline - time.monotonic()) * 1000)))
        socket.abort()
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def send_instance_quit(name: Optional[str] = None, timeout_ms: int = 5000, *, pid=None) -> bool:
    """Windows requires an acknowledgement, including when no listener was found."""
    from PySide6.QtNetwork import QLocalSocket
    app = QCoreApplication.instance() or QCoreApplication([])
    deadline = time.monotonic() + timeout_ms / 1000
    windows = sys.platform == 'win32'
    if windows:
        from shell_send_windows import connection_scope, quit_listeners, report_quit_failure
    reason = tr('No matching Beamer listener was found')
    try:
        local = name or _instance_server_name()
        names = quit_listeners(local, portable_runtime.instance_suffix()) if windows and not name else [local]
        payload = dict(version=1, op='quit')
        if pid is not None:
            payload['pid'] = pid
        request = shell_send.encode_response(payload)
        for listener in names:
            socket = QLocalSocket()
            try:
                socket.connectToServer(listener)
                if not socket.waitForConnected(max(0, int((deadline - time.monotonic()) * 1000))):
                    if not windows:
                        return socket.error() in (QLocalSocket.LocalSocketError.ServerNotFoundError,
                                                  QLocalSocket.LocalSocketError.ConnectionRefusedError)
                    reason = tr('Windows could not connect to the listener ({error})').format(error=socket.errorString())
                    continue
                if windows and not connection_scope(socket.socketDescriptor(), server=True, pid=pid):
                    reason = tr('Windows could not verify a matching listener for this account')
                    continue
                # Once sent, never redirect an unacknowledged quit to a different instance.
                if socket.write(request) != len(request):
                    reason = tr('The quit request could not be written ({error})').format(error=socket.errorString())
                    break
                while not socket.canReadLine():
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    if not remaining or not socket.waitForReadyRead(remaining):
                        reason = tr('The listener did not acknowledge the request in time')
                        break
                else:
                    if shell_send.read_request(bytes(socket.readLine())).get('ok') is True:
                        return True
                    reason = tr('The listener refused the quit request')
                break
            finally:
                socket.abort()
    except (OSError, ValueError) as exc:
        reason = str(exc)
    if windows:
        if pid is not None:
            reason = tr('{reason} (PID {pid})').format(reason=reason, pid=pid)
        report_quit_failure(reason)
    return False


def _connection_peer_pid(connection) -> Optional[int]:
    getter = getattr(connection, "socketDescriptor", None)
    if not callable(getter):
        return None
    try:
        descriptor = getter()
    except Exception:
        return None
    if sys.platform == "win32":
        try:
            from drop_helper_ipc import pipe_pid
            pid = pipe_pid(descriptor, True)
            return pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None
        except Exception:
            return None
    return quit_reason.unix_peer_pid(descriptor)


class InstanceSignal(QObject):
    def __init__(self, activate, name: Optional[str] = None, parent=None, *, peers=None, send=None, control=None, quit=None, control_enabled=None):
        super().__init__(parent)
        from core import local_control  # noqa: F401
        self.name = name or _instance_server_name()
        self.activate = activate
        self.peers = peers or (lambda: [])
        self.send = send
        self.control = control
        self.control_enabled = control_enabled
        self.quit = quit
        QLocalServer.removeServer(self.name)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._accept)
        self.listening = self.server.listen(self.name)

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            connection = self.server.nextPendingConnection()
            quit_only = False
            if sys.platform == "win32":
                from shell_send_windows import connection_scope
                scope = connection_scope(connection.socketDescriptor())
                if scope is None:
                    connection.abort()
                    connection.deleteLater()
                    continue
                quit_only = scope == 'quit'
            peer_pid = _connection_peer_pid(connection)
            connection.setReadBufferSize(shell_send.MAX_FRAME + 1)
            connection.disconnected.connect(connection.deleteLater)
            timer = QTimer(connection)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda socket=connection: socket.abort())
            timer.start(5000)
            connection.readyRead.connect(
                lambda socket=connection, restricted=quit_only, pid=peer_pid: self._read(socket, restricted, pid))
            if connection.bytesAvailable():
                self._read(connection, quit_only, peer_pid)

    def _read(self, connection, quit_only=False, peer_pid=None) -> None:
        if connection.bytesAvailable() > shell_send.MAX_FRAME:
            connection.abort()
            return
        if not connection.canReadLine():
            return
        quit_callback = None
        quit_source = None
        try:
            request = shell_send.read_request(bytes(connection.readLine()))
            if request.get('op') == 'quit':
                allowed = self.quit is not None and request.get('pid', os.getpid()) == os.getpid()
                response = {'ok': allowed}
                if allowed:
                    quit_callback = self.quit
                    resolved_pid = peer_pid if peer_pid is not None else _connection_peer_pid(connection)
                    if resolved_pid is None:
                        caller = request.get('caller_pid')
                        if isinstance(caller, int) and not isinstance(caller, bool) and caller > 0:
                            resolved_pid = caller
                    quit_source = quit_reason.peer_pid_source(
                        resolved_pid, detail="cross-session" if quit_only else None)
            elif quit_only:
                connection.abort()
                return
            elif _is_local_control_request(request):
                from core.local_control import handle_request
                backend = getattr(self, "control", None)
                enabled = getattr(self, "control_enabled", None)
                if callable(enabled) and not enabled():
                    backend = None
                response = handle_request(request, backend)
            elif "op" in request:
                response = shell_send.handle_request(request, self.peers, self.send)
            elif set(request) == {"activation_token"} and isinstance(request["activation_token"], str):
                self.activate(request["activation_token"] or None)
                response = {"ok": True}
            else:
                response = {"ok": False, "error": tr("Unknown local request")}
        except ValueError as exc:
            response = {"ok": False, "error": str(exc)}
        written = connection.write(shell_send.encode_response(response))
        if quit_callback is not None and written >= 0:
            scheduled = [False]
            def after_written(_count=0):
                if not scheduled[0] and connection.bytesToWrite() == 0:
                    scheduled[0] = True
                    def _run_quit(callback=quit_callback, source=quit_source):
                        quit_reason.record("instance-pipe", source=source)
                        callback()
                    QTimer.singleShot(0, self, _run_quit)
            connection.bytesWritten.connect(after_written)
            connection.flush()
            after_written()
        connection.disconnectFromServer()

    def close(self) -> None:
        # A connection that already disconnected has its deleteLater queued. Destroying the server
        # first leaves that delete to run against a freed child and crashes the next event
        # delivery on Windows (access violation, PySide6), so settle every connection while the
        # server is still alive.
        for connection in self.server.findChildren(QLocalSocket):
            connection.blockSignals(True)
            connection.abort()
            QCoreApplication.sendPostedEvents(connection, QEvent.Type.DeferredDelete)
        self.server.close()
        QLocalServer.removeServer(self.name)


def _is_local_control_request(request) -> bool:
    from core.local_control import is_control_request
    return is_control_request(request)


def first_notice(config_path: Path, key: str) -> bool:
    """Whether a way home's notice is still among its first three, counting this one. A count that
    cannot be read or saved (settings.json locked or damaged) still shows the notice rather than
    raising out of the Qt slot that asked."""
    with app_config.SETTINGS_LOCK:
        try:
            settings = app_config.load_settings(config_path)
            count = settings.get(key, 0)
            count = count if type(count) is int and count >= 0 else 0
            if count >= 3:
                return False
            settings[key] = count + 1
            app_config.write_settings(config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Could not count the %s notice", key)
    return True


def ways_summary_for_label(label: QLabel, *args) -> str:
    """Build the Crossing sentence with its peer name elided to the label's line width."""
    summary_args = list(args)
    width = label.contentsRect().width()
    # Before the first layout the label has no width yet; the resize that follows elides it.
    if width > 0:
        summary_args[6] = label.fontMetrics().elidedText(summary_args[6], Qt.TextElideMode.ElideRight, width)
    return pages_win.ways_summary(*summary_args)


def _crossing_refresh(method):
    @functools.wraps(method)
    def refresh(self, *args, **kwargs):
        document = getattr(self, "crossing_document", None)
        depth = getattr(self, "_crossing_update_depth", 0)
        enabled = document.updatesEnabled() if document is not None else False
        if document is not None and depth == 0:
            document.setUpdatesEnabled(False)
        self._crossing_update_depth = depth + 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._crossing_update_depth = depth
            if document is not None and depth == 0:
                document.setUpdatesEnabled(enabled)
    return refresh


# The page height, in px, the Design preview stage must leave below itself to stay pinned.
# Keep the preview with the page until the settings scroll area can show a complete row group.
STAGE_PIN_ROOM = 450


class _OnResize(QObject):
    def __init__(self, widget, callback) -> None:
        super().__init__(widget)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(callback)
        widget.installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            # Stage fitting can reparent children; Qt must finish iterating their old layout first.
            self._timer.start(0)
        return False


def design_readout():
    label = widgets.label("", "key")
    label.setFixedWidth(effects.DESIGN_READOUT_WIDTH)
    label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return label


class _DesignMenuChoice:
    def __init__(self, items, current, title, on_change):
        self.view = QComboBox()
        self.view.setAccessibleName(title)
        self.view.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.view.setMinimumWidth(124)
        for key, label in items:
            self.view.addItem(label, key)
        self.set_value(current)
        self.view.activated.connect(lambda _index: on_change(self.value))

    @property
    def value(self):
        return self.view.currentData()

    def set_value(self, value):
        index = self.view.findData(value)
        self.view.setCurrentIndex(index if index >= 0 else 0)

    def set_enabled(self, enabled):
        self.view.setEnabled(enabled)


class _DesignChoiceSlider:
    def __init__(self, name, minimum, maximum, step, scale, stops, preset_names):
        self.is_length = name.lower() == "length"
        self.scale = scale
        self.stops = stops
        self.preset_names = preset_names
        self.description_template = (N_("Changes how long the effect plays. 100% uses the style’s usual duration.") if self.is_length
                                     else N_("Sets effect depth relative to the shorter screen edge."))
        self.value_description_template = (N_("Changes how long the effect plays. 100% uses the style’s usual duration. Current value: {value}.") if self.is_length
                                           else N_("Sets effect depth relative to the shorter screen edge. Current value: {value}."))
        self.description = tr(self.description_template)
        self.slider = widgets.Ruler(tr("Length") if self.is_length else tr("Size"), maximum, minimum, step=step, page_step=step * 5)
        self.slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.slider.setMaximumWidth(240)
        widgets.prepare_dim(self.slider)  # set_dimmed later runs in click slots
        self.view = self.slider
        self.slider.setAccessibleDescription(self.description)
        self.slider.sliderMoved.connect(self._snap)

    @property
    def value(self):
        numeric = self.slider.value() / self.scale
        return effects.length_preset(numeric) if self.is_length else effects.size_preset(numeric)

    def set_value(self, preset):
        index = next((i for i, (key, _name) in enumerate(self.preset_names) if key == preset), 1)
        self.set_numeric(self.stops[index])

    def numeric_value(self):
        return self.slider.value() / self.scale

    def set_numeric(self, value):
        # Like the choice controls, only the user's own move reaches the change path: a value shown
        # from the config or a followed design must not save back and announce itself.
        blocked = self.slider.blockSignals(True)
        try:
            self.slider.setValue(round(value * self.scale))
        finally:
            self.slider.blockSignals(blocked)

    def set_accessible_value(self, value):
        self.slider.setAccessibleDescription(tr(self.value_description_template).format(value=value))

    def set_enabled(self, enabled: bool) -> None:
        self.slider.setEnabled(bool(enabled))
        widgets.set_dimmed(self.slider, not enabled)

    def _snap(self, value):
        snapped = effects.snap_detent(value, self.slider.minimum(), self.slider.maximum(),
                                      tuple(round(stop * self.scale) for stop in self.stops))
        if snapped != value:
            self.slider.setValue(round(snapped))


def _keeps_running_on_close(tray) -> bool:
    return bool(getattr(tray, "isVisible", lambda: False)()) and QSystemTrayIcon.isSystemTrayAvailable()


def grab_window_png(window):
    from PySide6.QtCore import QBuffer, QIODevice

    if not window.isVisible() or window.isMinimized():
        raise RuntimeError("Beamer's window is not open")
    pixmap = window.grab()
    if pixmap.isNull():
        raise RuntimeError("Beamer's window could not be rendered")
    logical = (window.width(), window.height())
    ratio = pixmap.devicePixelRatio()
    pixels = tuple(round(dimension * ratio) for dimension in logical)
    if (pixmap.width(), pixmap.height()) != pixels:
        # At a half-pixel boundary Qt can allocate one extra pixel. Keep the original scale.
        pixmap = pixmap.copy(0, 0, *pixels)
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not pixmap.save(buffer, "PNG"):
        raise RuntimeError("Beamer's window could not be encoded")
    return bytes(buffer.data()), logical, ratio, (pixmap.width(), pixmap.height())


class WindowsApplication(QWidget):
    _opened_once = False
    # What the tray icon was last drawn from (drive state, receiver state, taskbar ink); unset until the first draw.
    _tray_icon_key = None

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is getattr(self, "setup_admin", None) and event.type() == QEvent.Type.Show:
            if self._setup_view is not None and self._setup_view.key == first_setup.ADMIN_WINDOWS:
                self._setup_flow.admin_shown()
        if watched is getattr(self, "_settings_window_handle", None) and event.type() == QEvent.Type.Expose:
            QTimer.singleShot(0, self, self._sync_window_activity)
        if watched is getattr(self, "effect_browser", None) and event.type() == QEvent.Type.Wheel:
            self._audition_effect(None)
            self.tile_hover.stop()
        if watched is getattr(self, "profile_override_row", None) and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            narrow = watched.width() < 420
            watched.layout().setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        return super().eventFilter(watched, event)

    @theme.qt_override
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._start_after_first_paint and not self._startup_painted:
            self._startup_painted = True
            LOGGER.info("Window painted %.3f seconds after process start", time.perf_counter() - PROCESS_STARTED)
            QTimer.singleShot(0, self.start)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._content_resized(self.width() / getattr(self, "_ui_zoom", 1.0))

    def _content_resized(self, width):
        narrow = round(width) < 640
        if hasattr(self, "settings_filter"):
            self.settings_filter.resize(width)
        zoom_view = getattr(self, "_zoom_view", None)
        if zoom_view is not None:
            minimum_width, minimum_height = tokens.MIN_WINDOW["windows"]
            self.setMinimumSize(max(minimum_width, round(minimum_width * zoom_view.zoom)),
                                max(minimum_height, round(minimum_height * zoom_view.zoom)))
        if hasattr(self, "sidebar"):
            self.sidebar.set_window_width(round(width))
            self.sidebar.set_window_height(round(self.height() / (zoom_view.zoom if zoom_view else 1.0)))
            self.sidebar.setVisible(True)
            self._sidebar_rule.setVisible(True)
        if hasattr(self, "_fixed_footer_note"):
            layout = self._fixed_footer_note.parentWidget().layout()
            margins = layout.contentsMargins()
            vertical = 6 if narrow else 10
            layout.setContentsMargins(margins.left(), vertical, margins.right(), vertical)
        if hasattr(self, "same_grid"):
            self.same_grid.adapt_to_width(self.same_grid.width())
        for layout, purpose in getattr(self, "_responsive_pages", ()):
            if not layout.parentWidget().property('overview_page'):
                inset = round(tokens.PAGE_NARROW_INSET if narrow else tokens.PAGE_INSET)
                spacing = round(tokens.PAGE_NARROW_SECTION_GAP if narrow else tokens.PAGE_SECTION_GAP)
                if layout.parentWidget().property('grouped_page'):
                    inset = round(tokens.GROUPED['page_top'])
                    spacing = round(tokens.GROUPED['section_gap'])
                layout.setContentsMargins(0, inset, 0, inset)
                layout.setSpacing(spacing)
            if purpose is not None:
                purpose.set_elided(False)
                purpose.setMaximumHeight(16777215)
        current_scroll = self.stack.currentWidget() if hasattr(self, "stack") else None
        if hasattr(current_scroll, "column_fit"):
            current_scroll.column_fit.fit()
        if hasattr(self, "footer_note"):
            QTimer.singleShot(0, self, self._align_grouped_footer)

    def _align_grouped_footer(self):
        footer = self.footer_note.parentWidget()
        margins = footer.layout().contentsMargins()
        if self._page == 'overview':
            footer.layout().setContentsMargins(0, 2, 0, 2)
            self.footer_note.setMaximumWidth(tokens.PAGE_CONTENT_MAX)
            return
        scroll = self.stack.currentWidget()
        column = scroll.column_fit.column if hasattr(scroll, 'column_fit') else None
        # Measured only on resize and page change, the footer kept the column of whichever page
        # settled first; a column settles later (wrapping, a scrollbar), so follow it.
        followed = self.__dict__.setdefault("_footer_followed", set())
        if column is not None and id(scroll.column_fit) not in followed:
            followed.add(id(scroll.column_fit))
            scroll.column_fit.placed.connect(lambda: QTimer.singleShot(0, self, self._align_grouped_footer))
        if column is not None and column.property('grouped_page'):
            origin = column.mapTo(self._zoom_content, QPoint())
            edge = footer.mapTo(self._zoom_content, QPoint())
            left = max(0, origin.x() - edge.x())
            right = max(0, footer.width() - left - column.width())
            footer.layout().setContentsMargins(left, margins.top(), right, margins.bottom())
            self.footer_note.setMaximumWidth(tokens.PAGE_CONTENT_MAX)
        else:
            footer.layout().setContentsMargins(16, margins.top(), 16, margins.bottom())
            self.footer_note.setMaximumWidth(560)

    def __init__(self, config_path: Path, start_after_first_paint: bool = False,
                 input_controller_available: bool = True, *, touchpad_source_factory=None) -> None:
        # Building thousands of widgets sends the app-wide Python event filter about 130,000 events
        # that none of its branches use: 0.35 s of start-up on the PC (WEIGHT171b).
        with widgets.keyboard_navigation_deferred():
            self._construct(config_path, start_after_first_paint, input_controller_available,
                            touchpad_source_factory=touchpad_source_factory)

    def _construct(self, config_path: Path, start_after_first_paint: bool,
                   input_controller_available: bool, *, touchpad_source_factory) -> None:
        if not portable_runtime.enabled() and app_config.node_storage.startup_role(config_path) != 'full':
            raise app_config.node_mode.RecoveryRequired('Open the local Node or recovery window instead')
        super().__init__()
        feature_ledger.install_accessibility()
        self.pause_button = QPushButton(tr("Pause crossing"))
        self.pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.crossing_layout_button = QPushButton(tr("Layout"))
        self.crossing_layout_button.setAccessibleName(tr("Arrange screen layout"))
        self.crossing_layout_button.clicked.connect(self._focus_crossing_layout)
        self._input_controller_blocked = not input_controller_available
        self._input_controller_release = None
        self.config_path = config_path
        self._status_lock = threading.RLock()
        self._diagnostics = DiagnosticBuffer()
        self._diagnostic_outcome = "never_attempted"
        self._diagnostic_sending = None
        self._diagnostic_connection = "disconnected"
        self._status = ServerState.STOPPED
        self._status_detail = "Initialising"
        self._last_refusal = ""
        self._refusal_notices = peerlist.RefusalThrottle()
        self._config = None
        self._beam_capture: Optional[BeamCaptureController] = None
        self._closing = False
        self._program_restart = program_restart.RestartWhenFree(
            busy=self._in_use, restart=self._restart_replaced_program, later=QTimer.singleShot)
        self._receive_awake = ReceiveAwake()
        self._same_settings_signature = object()
        self._same_before_sync = None
        self._settings_ui_dirty = False
        self._display_ui_dirty = False
        self._profile_last_heard = {}
        self._shake_enabled = None
        self._escape_enabled = None
        self._shake_sensitivity = None
        self._displays_signature = object()
        self._design_follow_signature = object()
        self.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self._tray_check_at = float("-inf")
        self._start_after_first_paint = start_after_first_paint
        self._startup_painted = False
        self._page = "overview"
        self._inspector_source = "overview"
        self._active_inspector = None
        self._apply_serial = 0
        self._save_pending = False
        self.bridge = StatusBridge()
        self.permission_state = None
        if pages_win.linux_permissions_visible(sys.platform, platform_parts.WAYLAND):
            self.permission_state = pages_win.LinuxPermissionState()
            self.permission_state.on_change = self.bridge.permission.emit
        self.bridge.changed.connect(self._on_status)
        self.tray_response_counter = TrayResponseCounter(self.bridge.response_time.emit)
        self.bridge.response_time.connect(self._refresh_tray_icon, Qt.ConnectionType.QueuedConnection)
        self.bridge.screen_ink.connect(self._show_screen_ink)
        self.bridge.pressure.connect(self._on_pressure)
        self.bridge.local_pressure.connect(self._on_local_pressure)
        self.bridge.own_screens_pressure.connect(self._on_own_screens_pressure)
        self.bridge.arrived.connect(self._on_arrival)
        self.bridge.firewall.connect(self._on_firewall)
        self.bridge.admin_changed.connect(self._on_admin_mode_changed)
        self.bridge.paired.connect(self._on_paired)
        self.bridge.pair_finished.connect(self._on_pair_finished)
        self.bridge.sending.connect(self._on_sending)
        self.bridge.redirecting.connect(self._on_redirecting)
        self.bridge.owner.connect(self._on_owner)
        self.bridge.veil.connect(self._show_veil)
        self._veil = None
        self._veil_hwnd = 0
        self._driven = False
        self._receive_awake = ReceiveAwake()
        self._cursor_overlay = None
        self._idle_pointer = self._make_idle_pointer()
        self.bridge.peers_changed.connect(self._on_peers_changed)
        self.bridge.key_routes_changed.connect(self._refresh_key_route_status)
        self.bridge.reverse_offers_changed.connect(self._on_reverse_offers_changed)
        self.bridge.groups_changed.connect(self._groups_changed)
        self.bridge.arrangement.connect(self._on_arrangement)
        self.bridge.settings.connect(self._on_settings)
        self.bridge.identify.connect(self._on_identify_screens)
        self.identify_screens = IdentifyScreens(self)
        self.pointer_style_overlay = pointer_style_overlay.PointerStyleOverlay()
        self.bridge.shook_home.connect(self._on_shake)
        self.bridge.escaped_home.connect(self._on_escape_home)
        self.bridge.phone_layout.connect(self._on_phone_layout)
        self.bridge.pointer_style.connect(self.pointer_style_overlay.update)
        self.bridge.update.connect(self._on_update)
        self.bridge.update_check.connect(self._on_update_check)
        self.bridge.update_install_callback.connect(self._run_headless_callback, Qt.ConnectionType.QueuedConnection)
        self.bridge.permission.connect(self._on_permission)
        self._session_in_front = True
        self.session_front = SessionFront(changed=lambda _front: self.bridge.session_front.emit())
        self.bridge.session_front.connect(self._follow_session, Qt.ConnectionType.QueuedConnection)
        self._connect_headless_callback()
        self._update = None
        self._effects_failed = False
        self._code_shown = False
        self._code_address = ""
        self._qr_cache = (None, None)
        self._pairing_open = False
        self._pairing_owner = "computer"
        self._pairing_machine = None
        self._pairing_target = ""
        self._peer_entries: list = []
        self._peers_loaded: bool = False
        self._zone_entries: list = []
        self._setup_peers_lock = threading.Lock()
        self._reconnected_setup_peers: set = set()
        self._missing_media_grant_peers: set = set()
        # The machine the Crossing page shows and edits, by id; the first paired one until a choice.
        self._chosen: Optional[str] = None
        self._crossing_seen = None
        self._selected_design_crossing = None
        self._labels_by_id: dict = {}
        self._peers_tick = 0
        self._firewall_advice: Optional[firewall_win.Advice] = None
        self._firewall_status: Optional[firewall_win.FirewallStatus] = None
        self._firewall_tone: Optional[str] = None
        self._firewall_busy = False
        self._firewall_again = False
        self._host = default_config().host
        self._last_seen_state: Optional[ServerState] = None
        self._receiver_port: Optional[int] = None
        self.glow: Optional[EdgeGlow] = None
        self.effects: Optional[EffectOverlay] = None
        # The peers as the link layer reads and writes them, over settings.json and its lock.
        self.book = app_config.ReadFallbackPeerBook(
            lambda: app_config.load_settings(self.config_path),
            lambda settings: app_config.write_settings(self.config_path, settings),
            app_config.SETTINGS_LOCK,
        )
        if not portable_runtime.enabled():
            from node_management import attach as attach_node_management
            attach_node_management(self)
        downloads = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        self._files_default_destination = str(Path(downloads) / "Beamer") if downloads else ""
        self._files_sandboxed = bool(os.environ.get("FLATPAK_ID")) or Path("/.flatpak-info").exists()
        self._files_link_lock = threading.RLock()
        self._files_peer_caps = {}
        self._files_allowed_peers = set()
        self.phone_zone = None
        from portal_feature import PortalFeature
        self.portal_feature = PortalFeature(self)
        self.pinned_portal_target = None
        self._pinned_policy = None
        self._pinned_session_safety = None
        self._phone_zone_session_ids = {}
        self._phone_zone_session_screen_refs = {}
        self.clipboard_file_paste = clipboard_sync.ClipboardFilePaste(
            platform_parts.clipboard,
            allowed=self._clipboard_file_paste_allowed,
        )
        self.files = FileTransfers(
            self._send_file_to,
            self._files_settings,
            offered=self._file_offered,
            receive_consent=self.bridge.file_receive_consent.emit,
            send_notice=self._file_send_notice,
            clipboard_ready=self._clipboard_file_ready,
            trusted_peer=self._clipboard_paste_trusted,
        )
        self.audio_service = None
        self.video_service = None
        from core.screen_view_platform import compose_for
        from core.screen_view_service import ScreenViewService
        source, decoder = compose_for(OWN_PLATFORM)
        self.screen_stream_service = ScreenViewService(source=source, decoder=decoder,
            start_worker=source is not None or decoder is not None)
        from screen_ink_overlay import ScreenInkOverlay
        self.screen_ink_overlay = ScreenInkOverlay(self)
        self.screen_stream_service.set_ink_callback(self.bridge.screen_ink.emit)
        self._app_beam_session_safety = None
        if feature_flags.APP_BEAM_ENABLED:
            from pinned_portal_safety import SessionSafety
            from portal_capture_qt import desktop_safe
            self._app_beam_session_safety = SessionSafety(check=desktop_safe)
            self._app_beam_session_safety.start()
        from app_beam_feature import create_feature
        self.app_beam_feature = create_feature(self, lambda: app_config.load_settings(self.config_path),
            safe=lambda: not self._closing and not self.sender.redirecting and not self.server.driven
                         and self._app_beam_session_safety.safe())
        self.app_beam_service = self.app_beam_feature.service if self.app_beam_feature is not None else None
        if feature_flags.AUDIO_FOLLOW_ENABLED:
            from core.audio_approval import approval_store
            from core.audio_mutes import speaker_mute_store
            from core.audio_service import AudioService
            self.audio_service = AudioService(platform=OWN_PLATFORM, approvals_store=
                                              approval_store(self.config_path, portable_runtime.store),
                                              mute_store=speaker_mute_store(self.config_path, portable_runtime.store),
                                              notice=lambda message: self.bridge.alert.emit("Beamer", message),
                                              approval_changed=self.bridge.audio_approval_changed.emit,
                                              fix_highlighted=self.bridge.audio_fix_highlighted.emit,
                                              prompt_visibility=self._audio_prompt_visibility)
            self._deferred_audio_timer = QTimer(self)
            self._deferred_audio_timer.setInterval(1000)
            self._deferred_audio_timer.timeout.connect(self._retry_deferred_audio_approval)
            self.bridge.audio_approval_changed.connect(self._on_audio_approval, Qt.ConnectionType.QueuedConnection)
            self.bridge.audio_portal_activated.connect(self._open_audio_portal_notice, Qt.ConnectionType.QueuedConnection)
            self.bridge.audio_fix_highlighted.connect(self._on_audio_fix, Qt.ConnectionType.QueuedConnection)
        self._clipboard_status = {}
        self._transfer_notices = peerlist.RefusalThrottle()
        from screen_view_feature import ScreenViewFeature
        self.screen_view_feature = ScreenViewFeature(self)
        self.server = LinkResponder(
            self.book,
            self._identity,
            cursor_concealment=lambda: getattr(self._config, 'cursor_concealment', False),
            reverse_enabled=getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and not platform_parts.WAYLAND,
            reverse_changed=lambda link, ready: self.sender.reverse_changed(link, ready),
            reverse_message=lambda link, message: self.sender.reverse_message(link, message),
            reverse_status=lambda link: self.bridge.reverse_offers_changed.emit(),
            audio_service=self.audio_service,
            portal_peek_service=self.portal_feature.runtime,
            screen_view_service=self.screen_view_feature.service,
            app_beam_service=self.app_beam_service,
            shortcuts_provider=self.mobile_shortcuts,
            video_service=self.video_service,
            screen_stream_service=self.screen_stream_service,
            status_callback=self._set_status,
            response_time_callback=self.tray_response_counter.request,
            media_keys_allowed=lambda: media_key_policy.permits_receive(
                getattr(self._config, "media_policy", media_key_policy.DEFAULT)),
            media_setup=lambda: getattr(self, "paired_setup", None),
            media_keys_send_allowed=lambda: media_key_policy.permits_send(
                getattr(self._config, "media_policy", media_key_policy.DEFAULT)),
            media_keys_follow_pointer=lambda: media_key_policy.follows_pointer(
                getattr(self._config, "media_policy", None), getattr(self._config, "media_route_mode", "")),
            media_grants_allowed=lambda: media_key_policy.grants_allowed(
                getattr(self._config, "media_policy", None), getattr(self._config, "media_route_mode", "")),
            pressure_callback=lambda edge, pressure, crossed, part=None: self.bridge.pressure.emit(edge, pressure, crossed, part),
            arrival_peer_callback=self._receiver_arrival,
            owner_callback=lambda peer: self.bridge.owner.emit(protocol.id_text(peer) if peer else ""),
            independent_sources=lambda: self._config is not None and self._config.independent_sources,
            input_sources=lambda: {"keyboard": self._config.keyboard_source, "mouse": self._config.pointer_source}
            if self._config is not None else {},
            key_routes=lambda: getattr(self._config, "key_routes", {}),
            key_route_sources=lambda: getattr(self._config, "key_route_sources", {}),
            key_route_links=lambda: self.sender.links.key_route_links() if hasattr(self, "sender") else (),
            key_notice=lambda peer, key, reason: self.bridge.alert.emit(
                "Beamer", key_routes.refusal_text(key, reason, self.sender._name(protocol.read_id(peer)))),
            arrangement_callback=lambda peer, read: self.bridge.arrangement.emit(
                protocol.id_text(peer), read["edge"], read["set_at"], protocol.id_text(read["by"]), read.get("way_back"),
                protocol.id_text(read["way_back_by"]) if read.get("way_back_by") else None
            ),
            settings_callback=lambda peer, data: self.bridge.settings.emit(protocol.id_text(peer), data),
            group_callback=lambda peer, message: getattr(self, "groups", None) and self.groups.handle(peer, message),
            desktop_action_callback=self._receive_desktop_action,
            phone_layout_callback=lambda peer, message: self.bridge.phone_layout.emit(protocol.id_text(peer), message),
            pointer_style_callback=lambda state: self.bridge.pointer_style.emit(state)
            if pointer_style_overlay.supported() else False,

            identify_callback=self._receive_identify_screens,
            paired_callback=self._store_paired,
            link_callback=lambda peer, up: self._files_link(peer, up, group_route="inbound"),
            file_callback=self.files.receive,
            announce=self._announce,
            away=lambda: self.sender.owner,
            zones=self._zones,
            clipboard=platform_parts.clipboard,
            clipboard_settings=self.clipboard_settings,
            clipboard_progress=self._clipboard_progress,
            clipboard_files=self.clipboard_files,
            unlock=responder_unlock(platform_parts.unlock, portable_runtime.enabled()),
            listener=portable_runtime.listener if portable_runtime.enabled() else None,
            hardware=hardware_win.hardware_address_towards,
            desktop=platform_parts.desktop,
            injector=platform_parts.injector,
            available=secure_desktop_win.normal_desktop_available if _NATIVE_PLATFORM == "win32" else None,
            session_front=self.session_front,
            secure_handover=secure_desktop_win.hands_over_to_service if _NATIVE_PLATFORM == "win32" else None,
            input_blocked=blocked_input.foreground_blocks if _NATIVE_PLATFORM == "win32" else None,
            blocked_take_callback=self.bridge.crossing_blocked.emit,
            keyboard_sync=lambda: bool(getattr(self._config, "sync_keyboard_layout", False)),
            shared_pointer=lambda: bool(getattr(self._config, "shared_pointer_mode", False)),
            shared_focus_callback=self._on_responder_shared_focus,
            cursor_centering=lambda: getattr(self._config, "cursor_centering", return_edge.CURSOR_CENTERING_DEFAULT),
            centre_pointer_on_leave=lambda: bool(
                getattr(self._config, "centre_pointer_on_leave", return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT)
            ),
        )
        self.server._screen_landing_provider = lambda: getattr(self._config, "screen_landing", None)
        self.server._crossing_resistance_provider = lambda: getattr(self._config, "crossing_resistance", None)
        self.desktop_context = None
        # The links outwards: this PC's keyboard and mouse on its peers.
        self.sender = LinkSender(
            self.book,
            self._identity,
            audio_service=self.audio_service,
            portal_peek_service=self.portal_feature.runtime,
            screen_view_service=self.screen_view_feature.service,
            app_beam_service=self.app_beam_service,
            video_service=self.video_service,
            screen_stream_service=self.screen_stream_service,
            hardware=hardware_win.hardware_address_towards,
            zones=self._zones,
            status_callback=self.bridge.sending.emit,
            redirect_callback=self._on_sender_redirecting,
            pressure_callback=self._relay_sender_pressure,
            own_screens_pressure_callback=lambda edge, pressure, crossed, display, position:
                self.bridge.own_screens_pressure.emit(
                edge, pressure, crossed, display, position
            ),
            arrival_peer_callback=lambda peer, edge, x, y, current: self.bridge.arrived.emit(
                "switch" if edge is None else "edge", edge or "", float(x), float(y), peer or '', current
            ),
            desktop=platform_parts.desktop,
            clipboard=platform_parts.clipboard,
            clipboard_settings=self.clipboard_settings,
            clipboard_progress=self._clipboard_progress,
            clipboard_files=self.clipboard_files,
            mouse_only_supported=not platform_parts.WAYLAND,
        )
        self.local_action_backend = LocalActionBackend(self, platform_parts)
        from core.local_control import DesktopBackend
        self.research = None
        self.research_timer = None
        self.research_control = DesktopBackend(
            self.sender, self.book.peers, capture_window=lambda: grab_window_png(self),
            center_pointer=self._center_local_pointer,
        )
        if (feature_flags.LOCK_ALL_ENABLED or feature_flags.PEER_AWAKE_ENABLED
                or feature_flags.PRESENTER_LENS_ENABLED):
            self._start_research_services()
        self.sender.reverse_responder = self.server
        self.sender.key_route_changed = self._on_key_route_link_changed
        flatpak = False
        if sys.platform.startswith("linux"):
            try:
                import portal
                flatpak = portal.sandboxed()
            except ImportError:
                pass

        def launch_ssh(argv, flags):
            if os.name == "nt":
                from drop_helper_ipc import launch, medium_token, private_job

                token = medium_token()
                job = private_job()
                try:
                    process = launch(token, argv, job, creation_flags=flags)
                    process.Close()
                finally:
                    token.Close()
                    job.Close()
                return "accepted"
            subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=(os.name == "posix"),
                             creationflags=flags)
            return "accepted"

        def ssh_notice(kind, detail):
            if kind == "copied":
                self.bridge.ssh_copy.emit(detail)
            else:
                self.bridge.alert.emit(tr("Beamer"), tr("Could not open a terminal for {target}").format(target=detail))

        self.local_actions = LocalActionRuntime(self.local_action_backend, platform=OWN_PLATFORM,
                                                ssh_launcher=launch_ssh, ssh_flatpak=flatpak,
                                                ssh_notice=ssh_notice)
        self.local_action_backend.runtime = self.local_actions
        self.sender.local_actions = None if platform_parts.WAYLAND else self.local_actions
        self.server.local_motion = self.local_actions.motion
        self.server.local_motion_enabled = lambda: self.local_actions.enabled and not platform_parts.WAYLAND
        self.bridge.local_actions_changed.connect(self._save_local_action_conflicts)
        self.bridge.local_zone_runtime_changed.connect(self._refresh_local_zone_runtime)
        self._create_local_action_timer()
        self._own_display_map = {}
        app = QApplication.instance()
        for screen in app.screens():
            screen.geometryChanged.connect(self._displays_changed)
        app.screenAdded.connect(self._screen_added)
        app.screenRemoved.connect(self._displays_changed)
        self.bridge.portal_displays_changed.connect(self._portal_displays_changed)
        if platform_parts.WAYLAND:
            platform_parts.desktop.on_geometry = self.bridge.portal_displays_changed.emit
        self._refresh_own_displays()
        self._headless_topology = None
        self._headless_topology_generation = 0
        self.sender.headless_begin = self._begin_headless_viewer
        self.sender.headless_output_descriptor = self._headless_output_descriptor
        self._headless_coordinator = None
        self.headless_timer = QTimer(self)
        self.headless_timer.setInterval(8)
        self.headless_timer.timeout.connect(self._tick_headless)
        self.sender.driven = lambda: self.server.driven
        self.sender.exclusive_driven = lambda: self.server.exclusive_driven
        self.resistance_pressure_timer = QTimer(self)
        self.resistance_pressure_timer.setInterval(33)
        self.resistance_pressure_timer.timeout.connect(self._refresh_local_pressure)
        self.own_screens_pressure_timer = QTimer(self)
        self.own_screens_pressure_timer.setInterval(33)
        self.own_screens_pressure_timer.timeout.connect(self._refresh_own_screens_pressure)
        self._own_screens_pressure_px = 0.0
        self._own_screens_pressure_at = 0.0
        self.sender.send_peer_home = self.server.send_home
        self.sender.receiving_split = lambda: self.server.split_inputs
        self.sender.split_send_available = not platform_parts.WAYLAND
        # Same on all machines, over either link: applied on the GUI thread, and announced with
        # this PC's own arrangement the moment a link comes up.
        self.sender.settings_callback = lambda peer, data: self.bridge.settings.emit(protocol.id_text(peer), data)
        self.sender.desktop_action_callback = lambda peer, message: self._receive_desktop_action(
            peer, message, outbound=True)

        self.sender.identify_callback = self._receive_identify_screens
        self.sender.arrangement_callback = lambda peer, read: self.bridge.arrangement.emit(
            protocol.id_text(peer), read["edge"], read["set_at"], protocol.id_text(read["by"]), read.get("way_back"),
            protocol.id_text(read["way_back_by"]) if read.get("way_back_by") else None
        )
        self.sender.link_callback = lambda peer, up: self._files_link(peer, up, group_route="outbound")
        self.sender.file_callback = self.files.receive
        self.file_drag = None
        if _NATIVE_PLATFORM == "win32":
            from file_drag_win import NativeFileDrag, DragInjector
            self.file_drag = NativeFileDrag(self)
        elif _NATIVE_PLATFORM.startswith("linux"):
            from file_drag_linux import NativeFileDrag, DragInjector
            self.file_drag = NativeFileDrag(self)
        if self.file_drag is not None:
            self.sender.file_drag = self.file_drag
            self.server._callbacks["file_drag"] = self.file_drag.service.receive
            self.server._injector = DragInjector(self.server._injector, self.file_drag)
        self.sender.paired_callback = self._store_paired
        self.sender.hw_learned = self._learn_peer_hardware
        self.sender.announce = self._announce
        self.scope_labels: dict = {}
        self.own_notes: list = []
        self.same_checks = {}
        self.same_switches = {}
        self.same_markers = {}
        self.same_undo = settings_sync.UndoSlot()
        self.same_undo_timer = QTimer(self)
        self.same_undo_timer.setSingleShot(True)
        self.same_undo_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.same_undo_timer.timeout.connect(self._same_undo_expired)
        self._same_seen = None
        self._design_states = {}
        self._followed_version = None
        self._design_path = []
        # Pause crossing and the full-screen hold are about this screen: a peer's pointer does
        # not go home through a held edge either.
        self.server.edges_held = lambda: self.sender.edges_held
        self.server.local_motion_cancel = self.local_actions.cancel
        self.sender.crossing_hold_changed = self.server.crossing_hold_changed
        self.sender.incoming_crossing_held = lambda: self.server.crossing_held
        self.server.local_crossing_paused = lambda: self.sender.crossing_paused
        self.sender.on_alert = self.bridge.alert.emit
        self.bridge.alert.connect(self._on_alert)
        self.bridge.notice_activated.connect(self._open_notice_page)
        self._file_receive_prompts = {}
        self.bridge.file_receive_consent.connect(self._show_file_receive_prompt)
        self.bridge.ssh_copy.connect(self._copy_ssh_command)
        self.bridge.beam_feedback.connect(self._set_beam_feedback)
        self.bridge.beam_armed.connect(self._show_beam_armed)
        self.sender.beam_result_callback = self._beam_execution_status
        hook_callbacks = (self._on_hook_key, self._on_hook_mouse, self._on_hook_motion)
        self._precision_touchpad_source = None
        if sys.platform.startswith("win"):
            if touchpad_source_factory is not None:
                self._precision_touchpad_source = touchpad_source_factory(
                    lambda event: self.sender.on_scroll(event.dy, event.dx, phase=event.phase,
                                                        momentum=event.momentum),
                    self.sender.scroll_phases_ready)
            self.hooks = capture_win.Hooks(
                *hook_callbacks, on_seam=self._beam_seam,
                on_own_motion=self._beam_own_motion,
                **({"touchpad": self._precision_touchpad_source} if self._precision_touchpad_source is not None else {}),
            )
        elif not platform_parts.WAYLAND:
            self.hooks = capture_win.Hooks(*hook_callbacks, on_own_motion=self._beam_own_motion)
            if hasattr(self.hooks, "_on_absolute_motion"):
                self.hooks._on_absolute_motion = self.local_actions.note_activity
        else:
            self.hooks = capture_win.Hooks(*hook_callbacks)
        self.sender.display_peer_capture_ready = lambda: (
            not platform_parts.WAYLAND and (OWN_PLATFORM == "windows"
                or bool(getattr(self.hooks, "display_peer_ready", False))))
        if self.permission_state is not None and hasattr(self.hooks, "on_permission"):
            self.hooks.on_permission = lambda status, detail="", retryable=False: self.permission_state.report(
                "capture", status, detail, retryable,
            )
            self.permission_state.bind_requester("capture", self.hooks.request_again)
        # X11 cannot swallow one event, only grab the devices; the capture thread holds the grab
        # for as long as input is away.
        grab_devices_while = getattr(self.hooks, "grab_devices_while", None)
        grab_while = getattr(self.hooks, "grab_while", None)
        self.hooks.on_failure = self._capture_stopped
        configure_key_routes = getattr(self.hooks, "configure_key_routes", None)
        if configure_key_routes is not None:
            configure_key_routes(lambda: {} if self.sender.jump_recording or self._beam_input_fenced()
                                 else self._config.key_routes,
                                 self.server.route_key, self.server.cancel_key_routes)
        if grab_devices_while is not None:
            grab_devices_while(lambda: self.sender.keyboard_redirecting,
                               lambda: self.sender.pointer_redirecting)
        elif grab_while is not None:
            grab_while(lambda: self.sender.redirecting)
        if hasattr(self.hooks, "hold_for_crossing"):
            self.sender.hold_input = self.hooks.hold_for_crossing
            self.hooks.on_hold_lost = self.sender.hold_lost
            self.hooks.on_desktop_lock = lambda: self.sender.set_redirecting(False)
        if hasattr(self.hooks, "follow_caps_lock"):
            self.sender.caps_case = self.hooks.follow_caps_lock
        if hasattr(self.hooks, "caps_lock_sent"):
            self.sender.caps_lock_sent = self.hooks.caps_lock_sent
        if hasattr(self.hooks, "rearm_for_mode"):
            self.sender.rearm_hooks = self.hooks.rearm_for_mode
        if hasattr(self.hooks, "sync_pointer_position"):
            self.sender.sync_pointer_position = self.hooks.sync_pointer_position
        if hasattr(self.hooks, "notify_away"):
            self.sender.capture_away_notify = self.hooks.notify_away
        if hasattr(self.hooks, "shared_pointer_from"):
            self.hooks.shared_pointer_from(lambda: self.sender.shared_pointer_mode)
        # Wayland: only the desktop captures input, at barriers on this machine's zones, and it
        # may end a capture itself, which brings input home.
        if hasattr(self.hooks, "barriers_from"):
            self.hooks.barriers_from(self.sender.zone_models)
            self.hooks.on_home = lambda: self.sender.set_redirecting(False)
            self.hooks.on_desktop_lock = lambda: self.sender.set_redirecting(False)
            self.sender.session_away = self.hooks.session_away
            self.sender.input_held = lambda: self.hooks.holding
            self.sender.push_out = lambda peer, on_captured, on_failed: self.hooks.push_through(
                self.sender.models_toward(peer), on_captured, on_failed,
            )
            self.global_shortcut = global_shortcut_portal.GlobalShortcut(
                portal.JeepneyBus,
                lambda: self.sender.toggle_shortcut() if not self.sender.redirecting else None,
            )
        if hasattr(platform_parts.injector, "on_problem"):
            platform_parts.injector.on_problem = lambda sentence: self.bridge.alert.emit("Beamer", sentence)
        if hasattr(platform_parts.injector, "on_blocked"):
            self.blocked_input = blocked_input.BlockedInputGuard(
                driver=lambda: self.server.owner, caps_of=self.server.caps_of, send=self.server.send,
                send_home=self.server.send_home_blocked, admin_setting=_admin_setting_offered,
                app_title=blocked_input.app_title,
            )
            # The injector reports on the link thread; the send-home takes the receiver's lock.
            self.bridge.input_blocked.connect(self._on_input_blocked)
            self.bridge.crossing_blocked.connect(self._on_crossing_blocked)
            platform_parts.injector.on_blocked = self.bridge.input_blocked.emit
            import input_blocker
            self._foreground_watch = blocked_input.ForegroundWatch(
                foreground_hwnd=lambda: int(input_blocker.user32.GetForegroundWindow() or 0),
                read_blocker=input_blocker.foreground_blocker, elevated=platform_parts.firewall.is_elevated,
            )
            self._block_release = blocked_release.BlockRelease(
                blocks=blocked_input.foreground_blocks, previous=lambda: self._foreground_watch.ordinary,
            )
            self._foreground_timer = QTimer(self)
            self._foreground_timer.setInterval(250)
            self._foreground_timer.timeout.connect(self._check_foreground_during_control)
        if self.permission_state is not None and hasattr(platform_parts.injector, "on_permission"):
            platform_parts.injector.on_permission = lambda status, detail="", retryable=False: self.permission_state.report(
                "remote", status, detail, retryable,
            )
            self.permission_state.bind_requester("remote", platform_parts.injector.request_again)
        self._trigger = capture_win.Trigger()
        self._sending_detail = "Not connected"
        self.update_checker = updates.Checker(
            VERSION, lambda: update_checks_enabled(self._config), self.bridge.update.emit,
            logger=LOGGER, portable=portable_runtime.enabled(),
            on_check=self.bridge.update_check.emit,
        )
        self._paired = False
        try:
            # With nothing paired the window still has this PC's own settings to show and keep.
            self._config = load_config(config_path, unpaired_ok=True)
            self._beam_capture = BeamCaptureController(
                self._config.beam_trigger,
                context=self._beam_context,
                held_inputs=self._beam_held_inputs,
                input_epoch=self._beam_capture_epoch,
                on_result=self._beam_result,
                on_feedback=self._beam_result,
                on_armed=self.bridge.beam_armed.emit,
                enabled=(feature_flags.BEAM_ENABLED and self._config.beam_capture_enabled
                         and platform_parts.BEAM_GESTURE_CAPTURE_AVAILABLE),
            )
            if (feature_flags.BEAM_ENABLED and self._config.beam_capture_enabled
                    and not platform_parts.BEAM_GESTURE_CAPTURE_AVAILABLE):
                LOGGER.warning("Local Beam gesture capture unavailable: %s",
                               platform_parts.BEAM_GESTURE_CAPTURE_UNAVAILABLE_REASON)
            configure_beam = getattr(self.hooks, "configure_beam_trigger", None)
            if callable(configure_beam):
                configure_beam(
                    self._config.beam_trigger if self._beam_capture.enabled else None,
                    controller=self._beam_capture,
                )
            self.local_actions.replace(self._config.virtual_desktops)
            set_divisor(effects.frame_divisor(self._config.frame_rate))
            self._same_seen = self._same_fields()
            self._design_seen = self._design_fields()
            self._apply_input_scale(self._config)
            self._host = self._config.host
            self._configure_headless_session(self._config)
            if self._config.home_shortcut and getattr(self, "global_shortcut", None) is not None:
                self.global_shortcut.start()
            self._paired = bool(self.book.peers())
            if self._paired:
                self._status = ServerState.WAITING
                self._status_detail = tr("Ready on TCP port {port}").format(port=self._config.port)
            else:
                self._status = ServerState.WAITING
                self._status_detail = tr("Not paired yet: choose Pair a computer in Computers")
        except ConfigError as exc:
            LOGGER.info("Configuration is not ready: %s", exc)
            self._status = ServerState.ERROR
            if isinstance(exc, SettingsFileError):
                # _config stays None: that is what every page reads as "no settings to show".
                self._status_detail = tr(
                    "Settings could not be read. The file may be from a newer Beamer; it is left as it is. "
                    "Install the newer Beamer, or move settings.json aside to start fresh."
                )
            else:
                self._status_detail = tr("Settings need attention. Open Readiness to review this PC's settings.")
        self._sync_local_action_timer()

        # Announces this PC from launch, configured or not: pairing is how a fresh install gets its
        # first peer, so it cannot wait for the receiver to be listening. Without a readable
        # settings file there is no machine id to pair under, and so no service.
        self._settings_port, self._kept_hide = self._read_kept()
        self.pairing = self._make_pairing()
        self.groups = group_runtime.GroupRuntime(
            group_runtime.descriptor(self._identity()), self.config_path.with_name("group-state.json"),
            self.book, self._send_group, self.bridge.groups_changed.emit,
        )
        if self.pairing is not None:
            self.pairing.group_recovery = self.groups
        self.sender.machines = self.pairing.machines if self.pairing is not None else (lambda: [])
        self._paired_setup_timer = QTimer(self)
        self._paired_setup_timer.setInterval(1000)
        self.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(self.config_path, portable_runtime.store), self.book,
            protocol.id_text(self._identity()["id"]) if self._config else "",
            self._paired_setup_route, self._paired_setup_label, self._paired_setup_apply,
            self._paired_setup_satisfied, self._paired_setup_show, self._paired_setup_changed, lambda: self.server,
            notice=lambda message: self.bridge.alert.emit("Beamer", message))
        self._paired_setup_timer.timeout.connect(self.paired_setup.poll)
        self.bridge.paired_setup.connect(self._receive_paired_setup)
        self.book.setup_once_received = self.bridge.paired_setup.emit
        if self._config:
            cfg = self._config
            self.paired_setup.migrate(self._window_settings().get("audio_follow"),
                                      cfg.media_policy, cfg.media_route_mode, cfg.key_routes)
        self._paired_setup_changed()

        # Before any widget is built: every control takes its colours from the palette in use.
        appearance = self._config.appearance if self._config is not None else "system"
        theme.set_dark(theme.wants_dark(appearance, theme.system_dark()))
        # main() set the application font before the saved choice was read, in the default face and
        # size. Widgets without a font of their own (every ActionButton) inherit it, so a fresh
        # start with "readable" or "system" left them in Hanken Grotesk. The live switch resets it
        # too, and reaches the buttons built at the top of _construct, before the choice was read.
        theme.apply_ui_text(self._config.ui_font if self._config is not None else ui_font.DEFAULT,
                            self._config.ui_text_size if self._config is not None else ui_text_size.DEFAULT)
        # Before the event loop runs, QApplication.setFont does not reach widgets that already
        # exist, and this window was made before the saved choice was read. Every widget built
        # below inherits the window's font, so containers and the widgets that paint their own
        # text (badges, swatches, family tiles) kept the default face on a fresh start, while a
        # live switch gave them the chosen one (windows-82). Set explicitly, a live switch
        # retargets it.
        self.setFont(theme.font(theme.TYPE["body"]))

        self.setWindowTitle(tr("Beamer"))
        self.resize(900, 640)
        self.setMinimumSize(*tokens.MIN_WINDOW["windows"])
        self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.preview_loop = PreviewLoop(self)
        self.tile_hover = TileHover(self.preview_loop, self)
        self.beam_endpoint = None
        self.beam_feedback_paused = False
        self.bridge.beam_call.connect(lambda operation: operation())
        if feature_flags.BEAM_ENABLED:
            try:
                self.beam_endpoint = BeamEndpoint(BeamStore(
                    self.config_path.with_name('beam-library.json'), protocol.id_text(self._identity()['id'])))
                from core.beam_runtime import BeamRuntime
                from beam_native_win import create_backend
                from beam_consent_ui import Prompt
                self.beam_prompt = Prompt(self, platform_parts)
                self.beam_endpoint.runtime = BeamRuntime(self.beam_endpoint.store,
                    lambda: create_backend(self, platform_parts, self._beam_native_action),
                    local_context=lambda: not self.sender.redirecting and not self.server.driven,
                    confirmation=self.beam_prompt.confirmation)
                self.beam_prompt.runtime = self.beam_endpoint.runtime
                self.beam_endpoint.runtime.local_set_id = ''
            except (ValueError, OSError):
                LOGGER.warning('Beam library unavailable; Beam transport stays disabled')
        self.server.beam_endpoint = self.beam_endpoint
        self.sender.beam_endpoint = self.beam_endpoint
        from home_pill import HomePill
        self.home_pill = HomePill(self.server.send_home)
        self._build_window()
        self._apply_theme()
        # Controls the stylesheet resolved in the old face (Switch, plain QPushButton, WayTile) take
        # the saved choice now; apply_ui_text keeps them current on a live switch.
        roots = self._font_roots()
        if self._zoom_content.parentWidget() is None:
            # Saved zoomed, the pages are held by the zoom view's scene and are no children of this
            # window: they need the same steps, with their own style sheet first.
            theme.apply_parentless_window_appearance(self._zoom_content)
        for root in roots:
            theme.adopt_ui_font(root)
        # What was measured from text while the window was built (subtitle floors, Rename's
        # width, segmented caps) measured the body face before the window's style sheet reached
        # it; measure again in the faces now showing, as a live switch does (windows-82).
        for root in roots:
            theme.run_font_hooks(root)
        self._build_tray()
        theme.watch_system(self._apply_appearance)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self._refresh_window_tick)
        for signal in (self.bridge.changed, self.bridge.sending, self.bridge.redirecting,
                       self.bridge.owner, self.bridge.peers_changed, self.bridge.arrangement,
                       self.bridge.settings, self.bridge.paired, self.bridge.pair_finished,
                       self.bridge.permission, self.bridge.update, self.bridge.firewall):
            signal.connect(self._request_window_refresh)
        self.settings_watcher = QFileSystemWatcher(self)
        self.settings_watcher.directoryChanged.connect(self._refresh_settings_from_disk)
        self.settings_watcher.fileChanged.connect(self._refresh_settings_from_disk)
        if self.config_path.parent.is_dir():
            self.settings_watcher.addPath(str(self.config_path.parent))
        self._watch_settings_file()
        self._sync_mobile_services()
        self.full_screen_timer = QTimer(self)
        self.full_screen_timer.setInterval(FULL_SCREEN_CHECK_MS)
        self.full_screen_timer.timeout.connect(self._check_full_screen)
        self.full_screen_timer.start()
        if self._config is not None and feature_flags.live_portals_enabled(self._config.portal_peek_enabled):
            self.portal_feature.timer.start()
        self.input_controller_timer = QTimer(self)
        self.input_controller_timer.setInterval(250)
        self.input_controller_timer.timeout.connect(self._check_input_controller)
        if portable_runtime.enabled():
            self.input_controller_timer.start()
        # The window's widgets live as long as the app. Every full collection rescanned all of
        # them, a 50-186 ms pause that could land inside a click and push a disclosure past its
        # 250 ms response. Collection in the release handler took 119.5 ms. Freezing
        # them leaves later collections only newer objects; collection itself stays on.
        import gc
        gc.collect()
        gc.freeze()

    # -- window and pages -----------------------------------------------------------------

    def _connect_headless_callback(self) -> None:
        self.bridge.headless_callback.connect(
            self._run_headless_callback, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _run_headless_callback(self, callback) -> None:
        callback()

    @Slot(object)
    def _show_screen_ink(self, drawing) -> None:
        from core import screen_ink
        from screen_ink_overlay import native_size, resolve_screen
        screen = resolve_screen(drawing["display"])
        width, height = native_size(screen, (drawing["width"], drawing["height"]))
        self.screen_ink_overlay.show(drawing)
        # A 6K render takes about a second: never on the GUI thread.
        screen_ink.save_drawing_in_background(drawing["strokes"], width, height, LOGGER, drawing["peer"])

    def _build_window(self) -> None:
        self._zoom_content = QWidget()
        outer = QVBoxLayout(self._zoom_content)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        row = QWidget()
        # The cross-fade's own widget when the appearance changes: sidebar and pages, everything
        # below the native title bar and above the footer, which is thin enough to just flip.
        self._body = row
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        build = packaged_build()
        footer_version = (tr("Beamer {version}\nBuild {build}").format(version=VERSION, build=build)
                          if build else tr("Beamer {version}").format(version=VERSION))
        self.sidebar = widgets.Sidebar(
            pages_win.PAGES, self._sidebar_select, foot=f"{footer_version}\n{tr(HOME_PAGE_TEXT)}", on_foot=self.open_home_page,
            foot_tip=HOME_PAGE,
            rail_foot=(tr("About Beamer"), self.show_about),
        )
        self.sidebar.setFixedWidth(theme.SIDEBAR_WIDTH)
        self.sidebar.set_window_width(self.width())
        row_layout.addWidget(self.sidebar)
        self._sidebar_rule = widgets.rule()
        row_layout.addWidget(self._sidebar_rule)

        self.stack = QStackedWidget()
        pane = QWidget()
        pane_layout = QVBoxLayout(pane)
        pane_layout.setContentsMargins(0, 0, 0, 0)
        pane_layout.setSpacing(0)
        self.update_notice = widgets.Module("", heading=True)
        self.update_notice_text = self.update_notice.eyebrow
        actions = QHBoxLayout()
        self.update_action = QPushButton(tr("Get update"))
        self.update_action.setProperty("vernier", "primary")
        self.update_action.clicked.connect(
            lambda: self.open_update() if portal.sandboxed() else self.download_update())
        actions.addWidget(self.update_action)
        self.update_notes = QPushButton(tr("What's new"))
        self.update_notes.clicked.connect(self.open_update)
        actions.addWidget(self.update_notes)
        self.update_dismiss = QPushButton(tr("Hide this update notice"))
        self.update_dismiss.setToolTip(tr("Hides the notice for this version."))
        self.update_dismiss.clicked.connect(self._dismiss_update)
        actions.addWidget(self.update_dismiss)
        actions.addStretch(1)
        self.update_notice.body.addLayout(actions)
        self.update_notice.hide()
        pane_layout.addWidget(self.update_notice)
        pane_layout.addWidget(self.stack, 1)
        row_layout.addWidget(pane, 1)
        outer.addWidget(row, 1)

        self._fixed_footer_note = self._add_close_footer(outer, (16, 10, 16, 10))
        self.footer_note = self._fixed_footer_note

        current = self._config or default_config()
        self._app_modules = []
        self._ledger_hosts = []
        self._capability_ledgers = []
        self._page_ledgers = {}
        self._pending_page_groups = {}
        self.page_subtitles = {}
        self.profile_indicators = {}
        self._page_indexes: dict = {}
        features_page = self._features_page(current)
        for key, name, purpose in pages_win.PAGES:
            if key == "overview":
                from overview_page import OverviewPage
                page, layout = self._page_shell(tr(name), tr(purpose), None, key)
                self.overview_page = OverviewPage(self, layout)
                self._overview_footer_note = self._add_close_footer(layout, (0, 2, 0, 2))
            elif key == "crossing":
                page = self.crossing_scroll
            elif key == "features":
                page = features_page
            elif key == "design":
                page = self._design_ledger_page()
            elif key == "mobile":
                self.mobile_page = mobile_page.MobilePage(
                    self._zoom_content, phone_zone_state=self.phone_zone_state,
                    update_phone_zone=self.set_phone_zone,
                    mobile_shortcuts=self.mobile_shortcuts,
                    update_mobile_shortcuts=self.set_mobile_shortcuts,
                    has_paired=self._mobile_unlocked,
                    pair=self._pair_mobile,
                    reverse_offers=self.server.reverse_offers,
                    reverse_action=self.sender.reverse_action,
                )
                self.mobile_page.hide()
                page = self._mobile_settings_page(name, purpose)
            elif key == "audio":
                self._audio_controls()
                scroll, layout = self._page_shell(
                    tr(name), tr(purpose), tr(pages_win.SCOPE["audio"]), "audio")
                if hasattr(self, "audio_page"):
                    layout.addWidget(self.audio_page)
                layout.addStretch(1)
                page = scroll
            elif key == "app-beam" and self.app_beam_feature is not None:
                scroll, layout = self._page_shell(tr(name), tr(purpose), None, key)
                self.app_beam_page = self.app_beam_feature.page(self)
                layout.addWidget(self.app_beam_page)
                layout.addStretch(1)
                page = scroll
            elif key == "computers":
                scroll, layout = self._page_shell(tr(name), tr(purpose), None, "computers")
                self._computers_page(layout, current)
                scroll.column_fit.fit()
                self.sheet.layout_changed.connect(self._fit_pairing_sheet)
                self.sheet.settled.connect(self._queue_pairing_span)
                page = scroll
            elif key in {"transfers", "readiness", "app"}:
                scroll, layout = self._page_shell(tr(name), tr(purpose),
                    None, key)
                if key == "transfers":
                    groups = self._transfer_capabilities(current)
                elif key == "readiness":
                    groups = self._readiness_capabilities(current)
                else:
                    groups = self._app_capabilities()
                if key == "readiness":
                    from readiness_page import ReadinessPage
                    ledger = ReadinessPage(self, groups,
                        lambda capability_key: self._ledger_page_selected("readiness", capability_key))
                    self._capability_ledgers.append(ledger)
                    self._page_ledgers[key] = ledger
                    self.setup_card = self._setup_card()
                    layout.addWidget(self.setup_card)
                    self._refresh_setup_card()
                    layout.addWidget(ledger, 1)
                else:
                    self._pending_page_groups[key] = groups
                    if key == "app":
                        if self._setup_platform() == "windows":
                            self.app_setup_again_button = QPushButton(tr(first_setup.RUN_AGAIN))
                            self.app_setup_again_button.clicked.connect(self._run_setup_again)
                            layout.addWidget(self.app_setup_again_button, 0, Qt.AlignmentFlag.AlignLeft)
                        self._mount_parity_page(layout)
                page = scroll
            else:
                continue
            self._page_indexes[key] = self.stack.addWidget(page)

        from grouped_settings import apply_page_adapters
        apply_page_adapters(self)
        from page_homes import apply as apply_page_homes
        apply_page_homes(self)
        # The grouped pages replace the original controls. Mount live feedback
        # below the final page heading so it stays visible outside disclosures.
        for page, features in (("computers", setup_once.COMPUTER_FEATURES),
                               ("features", setup_once.CONTROL_FEATURES),
                               ("audio", setup_once.AUDIO_FEATURES),
                               ("transfers", setup_once.TRANSFER_FEATURES)):
            column = self.stack.widget(self._page_indexes[page]).column_fit.column.layout()
            if page == "computers":
                self._paired_setup_screen_revokes = QVBoxLayout()
                column.insertLayout(1, self._paired_setup_screen_revokes)
            column.insertWidget(1, self._paired_setup_note(features))
        from list_rows import balance_switches
        for index in dict.fromkeys(self._page_indexes.values()):
            if index not in {self._page_indexes[key] for key in ("crossing", "design")}:
                balance_switches(self.stack.widget(index))

        import settings_filter
        self.settings_filter = settings_filter.SettingsFilter(self, pane_layout)
        self._select_page(self._opening_page(None))
        self._refresh_profile_indicators(self._profile_settings())

        self._zoom_view = ZoomView(self._zoom_content, self)
        self._zoom_view.contentResized.connect(self._content_resized)
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.addWidget(self._zoom_view)
        try:
            window_settings = self._window_settings()
            self._ui_zoom = ui_zoom.normalise(window_settings.get(ui_zoom.SETTING))
        except (ConfigError, OSError):
            self._ui_zoom = 1.0
        self._zoom_view.set_zoom(self._ui_zoom)
        self._application_shortcuts = []
        self._refresh_application_shortcuts()

    def _refresh_application_shortcuts(self) -> None:
        from core.shortcut_customiser import application_defaults
        for shortcut in getattr(self, "_application_shortcuts", ()):
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._application_shortcuts = []
        self._zoom_shortcuts = []
        defaults = application_defaults("windows")
        bindings = {**defaults, **getattr(self._config, "application_shortcuts", {})}

        def sequence(chord):
            names = {"ctrl": "Ctrl", "cmd": "Meta", "alt": "Alt", "shift": "Shift",
                     "plus": "+", "page_up": "PgUp", "page_down": "PgDown",
                     "backspace": "Backspace", "esc": "Esc", "enter": "Return"}
            return "+".join(names.get(part, part) for part in chord.split("+")) if chord else ""

        def bind(command, callback, chord=None):
            value = sequence(bindings.get(command, "")) if chord is None else chord
            shortcut = QShortcut(QKeySequence(value), self._zoom_content)
            shortcut.setEnabled(bool(value))
            shortcut.activated.connect(callback)
            self._application_shortcuts.append(shortcut)
            if command.startswith("zoom_"):
                self._zoom_shortcuts.append(shortcut)
            return shortcut

        back = sequence(bindings.get("back", ""))
        for ledger in getattr(self, "_capability_ledgers", ()):
            ledger.back_shortcut.setKey(QKeySequence(back))
            ledger.back_shortcut.setEnabled(bool(back) and not hasattr(self, 'settings_filter'))
        if hasattr(self, 'settings_filter'):
            self.settings_filter.back_shortcut.setKey(QKeySequence(back))
            self.settings_filter.back_shortcut.setEnabled(bool(back))
        self.quit_shortcut = bind("quit", lambda: (quit_reason.record("shortcut"), self.quit()))
        bind("close", self.close)
        for index, key in enumerate(pages_win.KEYS):
            command = "page:" + key
            if command in bindings:
                bind(command, lambda k=key: self._select_page(k))
        for command, direction in (("zoom_in", 1), ("zoom_out", -1), ("zoom_reset", 0)):
            bind(command, lambda d=direction: self._change_zoom(d))
        # Shift forms are explicit because offscreen and some keyboard layouts lack Qt's aliases.
        if bindings.get("zoom_in") == defaults["zoom_in"]:
            for alias in ("Ctrl+Shift++", "Ctrl+=", "Ctrl+Shift+="):
                bind("zoom_in", lambda: self._change_zoom(1), alias)

    @staticmethod
    def _take_layout_controls(layout):
        controls = []
        while layout.count():
            item = layout.itemAt(0)
            widget = item.widget()
            if widget is not None:
                # Parked, not parentless: a refresh that shows a retained control before its ledger
                # adopts it must not open it as a window.
                widget = widgets.take_widget(layout)
                widget.setParent(None)
                controls.append(widgets.park(widget))
            elif item.layout() is not None:
                nested = widgets.take_layout(layout)
                container = QWidget()
                container.setLayout(nested)
                controls.append(widgets.park(container))
            else:
                widgets.delete_layout_item(layout.takeAt(0))
        return controls

    @staticmethod
    def _combine_controls(*controls):
        controls = tuple(control for control in controls if control is not None)
        if len(controls) == 1:
            return controls[0]
        container = QWidget()
        container.setProperty("vernier", "plain")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.PAGE_SECTION_GAP))
        for control in controls:
            layout.addWidget(widgets.detach_widget(control))
        return container

    def _capability(self, key, title, controls, state, scope, outcome, specimen, sample, specimen_values=None,
                    *, localised_state=False):
        toggle_path = {
            "own-screens": "own_screens_switch", "headless-screen": "headless_viewer_switch",
            "desktop-actions": "local_actions_module.enabled",
            "return-home": "shake_home_switch", "drag-protection": "dragging_switch",
            "fullscreen-hold": "hold_switch",
            "desktop-permissions": "local_actions_module.accept_remote",
            "input-sources": "independent_sources_switch", "idle-pointer": "pointer_switch",
            "shortcut-arrival": "landing_toggle",
            "on-screen-rate": "glow_toggle", "file-receiving": "files_page.receive",
            "pinned-portal": "pinned_portal_settings.enabled", "startup": "logon_switch",
            "tray": "tray_switch", "updates": "updates_switch",
            "beam": "beam_settings_page.capture_toggle", "phone-zone": "mobile_page.phone_zone_enabled",
        }.get(key)
        if key == "startup" and getattr(self, "_flatpak_startup", None) is not None:
            toggle_path = None
        toggle = self if toggle_path else None
        for part in toggle_path.split(".") if toggle_path else ():
            toggle = getattr(toggle, part)
        return feature_ledger.Capability(key, title, controls, state, scope, outcome, specimen, sample,
                                         specimen_values or (lambda: {}), toggle, localised_state)

    def _build_controls(self, builder, current):
        root = QWidget(self._zoom_content)
        root.hide()
        source = QWidget(root)
        layout = QVBoxLayout(source)
        layout.setContentsMargins(0, 0, 0, 0)
        builder(layout, current)
        self._ledger_hosts.append(root)
        return self._take_layout_controls(layout)

    def _make_ledger(self, page_title, purpose, groups, legacy_key, on_select=None):
        scroll, layout = self._page_shell(tr(page_title), tr(purpose), None, legacy_key)
        if legacy_key == "crossing":
            from crossing_page_qt import CrossingPage
            ledger = CrossingPage(self, groups, scroll, on_select)
            self._page_ledgers[legacy_key] = ledger
            layout.addWidget(ledger)
            page = QWidget()
            page.setProperty("vernier", "plain")
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, round(tokens.PAGE_INSET), 0, 0)
            page_layout.setSpacing(8)
            shell_page = scroll.widget()
            content = shell_page.findChild(QWidget, "page_column")
            content_layout = content.layout() if content is not None else None
            title_row = widgets.take_widget(content_layout) if content_layout and content_layout.count() else None
            if title_row is not None:
                page_layout.addWidget(title_row, 0, Qt.AlignmentFlag.AlignHCenter)
            purpose_label = self.page_subtitles["crossing"]
            content_layout.removeWidget(purpose_label)
            page_layout.addWidget(purpose_label, 0, Qt.AlignmentFlag.AlignHCenter)
            indicator = self.profile_indicators["crossing"]
            content_layout.removeWidget(indicator)
            page_layout.addWidget(indicator, 0, Qt.AlignmentFlag.AlignHCenter)
            stage = widgets.Card("well")
            stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            stage_layout = stage.body
            stage_layout.setSpacing(6)
            from crossing_ledger import _Flow
            map_controls = QWidget()
            map_controls.setProperty("vernier", "plain")
            toolbar = _Flow(map_controls, gap=8)
            self.crossing_tool_group = QButtonGroup(stage)
            self.crossing_tool_group.setExclusive(True)
            self.crossing_tool_buttons = {}
            for tool, title in (("select", N_("Select")), ("clear", N_("Clear")),
                                ("reset", N_("Reset a screen")), ("draw", N_("Draw it")), ("redraw", N_("Redraw"))):
                button = QPushButton(tr(title))
                button.setProperty("vernier", "choice")
                button.setCheckable(True)
                button.setAccessibleName(tr(title))
                self.crossing_tool_group.addButton(button)
                button.clicked.connect(lambda _checked=False, value=tool: self._set_crossing_tool(value))
                toolbar.addWidget(button)
                self.crossing_tool_buttons[tool] = button
            self.crossing_tool_buttons["select"].setChecked(True)
            clear_help = tr("Clear: click a computer to remove its drawn crossing path.")
            self.crossing_tool_buttons["clear"].setToolTip(clear_help)
            self.crossing_tool_buttons["clear"].setAccessibleDescription(clear_help)
            reset_help = tr("Click a screen to restore its automatic crossings and remove its custom zones.")
            self.crossing_tool_buttons["reset"].setToolTip(reset_help)
            self.crossing_tool_buttons["reset"].setAccessibleDescription(reset_help)
            redraw_help = tr("Redraw: drag from a zone to draw its new shape; it keeps its job.")
            self.crossing_tool_buttons["redraw"].setToolTip(redraw_help)
            self.crossing_tool_buttons["redraw"].setAccessibleDescription(redraw_help)
            toolbar.addWidget(widgets.detach_widget(self.atlas_legend))
            toolbar.addWidget(widgets.detach_widget(self.identify_button))
            toolbar.addWidget(widgets.detach_widget(self.fit_map_button))
            toolbar.addWidget(widgets.detach_widget(self.match_real_sizes_button))
            stage_layout.addWidget(map_controls)
            self.crossing_zone_editor.refreshed.connect(self._refresh_crossing_tools)
            if hasattr(self, "arrangement_module"):
                self.arrangement_module.body.removeWidget(self.atlas_canvas)
                self.arrangement_module.body.removeWidget(self.atlas_canvas_hint)
            self.atlas_canvas.ledger_height = False
            self.atlas_canvas._height_timer.stop()
            self.atlas_canvas.setFixedHeight(208)
            stage_layout.addWidget(self.atlas_canvas)
            self.arrangement_module.setParent(self.crossing_document)
            self.crossing_stage = stage
            page_layout.addWidget(stage, 0, Qt.AlignmentFlag.AlignHCenter)
            page_layout.addWidget(self.atlas_canvas_hint, 0, Qt.AlignmentFlag.AlignHCenter)
            page_layout.addWidget(scroll, 1)
            self.crossing_deck_scroll = scroll
            page.compact_stage = False
            page._stage_refit_pending = False
            def fit_stage():
                width = min(int(tokens.PAGE_CONTENT_MAX), round(page_column_width(page.width())))
                parts = (title_row, purpose_label, stage, self.atlas_canvas_hint)
                def column_state():
                    return tuple((layout.indexOf(control), control.isHidden(), control.width(),
                                  control.minimumHeight(), control.maximumHeight())
                                 for control in parts if control is not None)
                before = column_state()
                # At the minimum height the map joins the document, leaving one usable scroll range.
                header_height = sum(control.heightForWidth(width) if control.hasHeightForWidth()
                                    else control.sizeHint().height()
                                    for control in (title_row, purpose_label, self.atlas_canvas_hint)
                                    if control is not None and not control.isHidden())
                compact = page.height() < max(520, header_height + toolbar.heightForWidth(max(1, width - 24))
                                               + 22 + round(tokens.PAGE_INSET) + page_layout.spacing() * 4 + 150 + 200)
                if compact != page.compact_stage:
                    page.compact_stage = compact
                    source, target = (page_layout, layout) if compact else (layout, page_layout)
                    for index, control in enumerate(parts):
                        if control is not None:
                            source.removeWidget(control)
                            target.insertWidget(index, control, 0,
                                                Qt.AlignmentFlag(0) if compact else Qt.AlignmentFlag.AlignHCenter)
                            control.setVisible(ledger.arranging if control in (stage, self.atlas_canvas_hint) else True)
                    page_layout.setContentsMargins(0, 0 if compact else round(tokens.PAGE_INSET), 0, 0)
                if compact:
                    width = content.width()
                for control in parts:
                    if control is not None:
                        control.setFixedWidth(width)
                margins = stage_layout.contentsMargins()
                frame = stage.frameWidth() * 2
                inner_width = max(1, width - margins.left() - margins.right() - frame)
                toolbar_height = toolbar.heightForWidth(inner_width)
                tools_layout = ledger.mapping_tools.layout()
                tools_height = tools_layout.heightForWidth(inner_width) if ledger.arranging else 0
                if ledger.arranging:
                    ledger.mapping_tools.setFixedWidth(inner_width)
                    ledger.mapping_tools.setFixedHeight(tools_height)
                else:
                    ledger.mapping_tools.setMinimumWidth(0)
                    ledger.mapping_tools.setMaximumWidth(16777215)
                    ledger.mapping_tools.setMinimumHeight(0)
                    ledger.mapping_tools.setMaximumHeight(16777215)
                map_controls.setFixedHeight(toolbar_height)
                fixed = sum(control.heightForWidth(width) if control.hasHeightForWidth()
                            else control.sizeHint().height()
                            for control in (title_row, purpose_label, self.atlas_canvas_hint)
                            if control is not None)
                visible_items = sum(not stage_layout.itemAt(index).isEmpty()
                                    for index in range(stage_layout.count()))
                stage_chrome = (margins.top() + margins.bottom() + frame
                                + stage_layout.spacing() * max(0, visible_items - 1))
                fixed += tools_height + toolbar_height + stage_chrome + round(tokens.PAGE_INSET) + page_layout.spacing() * 4
                # Keep 200 pixels for the open deck before shrinking the map to its floor.
                self.atlas_canvas.setFixedHeight(150 if compact else max(150, min(208, page.height() - fixed - 200)))
                stage.setFixedHeight(tools_height + toolbar_height + self.atlas_canvas.height() + stage_chrome)
                if column_state() != before and not page._stage_refit_pending:
                    page._stage_refit_pending = True
                    def invalidate_changed_stage():
                        page._stage_refit_pending = False
                        # ColumnFit probes two widths; only the final geometry can change its overhead.
                        if column_state() != before:
                            scroll.column_fit.invalidate()
                    # Compact reparenting can occur while ColumnFit suppresses layout invalidation.
                    QTimer.singleShot(0, scroll.column_fit, invalidate_changed_stage)
            ledger._fit_map_stage = fit_stage
            _OnResize(content, fit_stage)
            _OnResize(page, fit_stage)
            ledger.attach_map(stage, map_controls)
            fit_stage()
            self._refresh_crossing_tools()
            return page, ledger
        ledger = feature_ledger.CapabilityLedgerPage(None, groups, on_select, always_open=True)
        self._capability_ledgers.append(ledger)
        self._page_ledgers[legacy_key] = ledger
        layout.addWidget(ledger, 1)
        return scroll, ledger

    def _toggle_crossing_extras(self) -> None:
        ledger = self._page_ledgers.get("crossing")
        if ledger is None:
            return
        ledger.show_extras(not ledger.showing_extras)

    def _ledger_page_selected(self, page_key, capability_key=None):
        ledger = self._page_ledgers.get(page_key)
        outgoing = getattr(ledger, "_active_capability", None)
        if (page_key == "mobile" and outgoing is not None and outgoing.key == "phone-connection"
                and capability_key != "phone-connection"):
            self._close_phone_pairing()
        self._cancel_outgoing_capability_recorders(ledger, capability_key or page_key)
        self._set_inspector_source(
            {"transfers": "files", "readiness": "overview", "advanced": "connection",
             "app": "app"}.get(page_key, page_key),
            capability_key or page_key,
        )
        self._run_previews()

    @staticmethod
    def _cancel_outgoing_capability_recorders(ledger, next_key):
        from crossing_page_qt import CrossingPage
        if isinstance(ledger, CrossingPage):
            ledger.cancel_recorders()
            return
        outgoing = getattr(ledger, "_active_capability", None)
        if outgoing is None or outgoing.key == next_key:
            return
        controls = outgoing.controls
        for recorder_type in (widgets.InputRecorder, widgets.JumpKeyRecorder):
            if isinstance(controls, recorder_type):
                controls.cancel()
            for recorder in controls.findChildren(recorder_type):
                recorder.cancel()

    def _set_inspector_source(self, source: str, identity: str | None = None) -> None:
        identity = identity or source
        if source == self._inspector_source and identity == getattr(self, "_active_inspector", None):
            return
        self._inspector_source = source
        self._active_inspector = identity
        self.ignored_recorder.cancel()
        self.trigger_recorder.cancel()
        self.crossing_ledger.cancel_recording()

    def _features_page(self, current: Config) -> QWidget:
        self._ledger_config = current
        self._pointer_feature_modules(current)
        self._build_controls(self._crossing_page, current)
        control = self._build_controls(self._keyboard_page, current)
        see = self._build_controls(self._design_page, current)
        move_names = tuple(PANELS[key][0] if key in PANELS else title for key, title in (
            ("crossing-overview", ""), ("own-screens", ""), ("vm-display", ""),
            ("headless-screen", N_("Host a headless screen")), ("desktop-actions", ""),
            ("crossing-ways", ""), ("crossing-profile", ""), ("return-home", ""),
            ("mouse-shortcuts", ""), ("drag-protection", ""),
            ("linux-guidance", N_("Read Linux desktop guidance")),
            ("edge-resistance", ""), ("keyboard-shortcut", "")))
        values = self._ledger_config
        config_now = lambda: self._config or values
        def on(field): return lambda: N_("On") if getattr(config_now(), field, False) else N_("Off")
        def sample(label, state, localised=False):
            return lambda: tr("{feature} · {state}").format(
                feature=tr(label), state=feature_ledger.state_text(state, localised))
        move_specs = [
            ("crossing-overview", move_names[0], lambda: N_("Paired") if peerlist.desktops(self._peer_entries) else N_("No paired computer"), N_("For the selected computer."), N_("Shows the selected route and current destination."), "network"),
            ("own-screens", move_names[1], on("own_screens_resistance"), N_("This PC only."), N_("Keeps movement available across this PC's connected displays."), "network"),
            ("vm-display", move_names[2], lambda: N_("Available") if feature_flags.VM_DISPLAY_ENABLED else N_("Unavailable"), N_("This PC only."), N_("Places a paired guest display on a host display for this session."), "device"),
            ("headless-screen", move_names[3], lambda: (N_("Unavailable") if not feature_flags.HEADLESS_ENABLED else
                N_("On") if self.headless_viewer_switch.isChecked() else N_("Off")), N_("This PC only."), N_("Adds a headless screen to the local crossing map."), "network"),
            ("desktop-actions", move_names[4], lambda: N_("On") if self.local_actions_module.enabled.isChecked() else N_("Off"), N_("This PC's virtual desktops and configured edge zones."), N_("Runs the selected desktop action when its configured edge or zone is crossed."), "gesture"),
            ("crossing-ways", move_names[5], lambda: N_("On") if self._ways_in() else N_("Off"), N_("Rules belong to the selected computer and are shared with it."), N_("Chooses which edge, corner or shortcut moves input."), "network"),
            ("crossing-profile", move_names[6], lambda: N_("On") if "crossing" in config_now().same_groups else N_("Off"), N_("This PC or the selected shared crossing group."), N_("Keep local ways, use the shared desk profile or restore saved ways."), "network"),
            ("return-home", move_names[7], lambda: N_("On") if self.shake_home_switch.isChecked() else N_("Off"),
             N_("This PC only."), N_("Returns input to this PC when shake-to-come-home is enabled."), "return"),
            ("mouse-shortcuts", move_names[8], lambda: N_("On") if config_now().mouse_back_home or config_now().mouse_forward_cycle else N_("Off"), N_("This PC only."), N_("Reserves the enabled mouse buttons while this PC's mouse is away."), "gesture"),
            ("drag-protection", move_names[9], lambda: N_("On") if config_now().block_while_dragging else N_("Off"), N_("This PC's physical pointer only."), N_("Stops a held-button drag from crossing this PC's configured ways."), "gesture"),
            ("linux-guidance", move_names[10], lambda: N_("Available") if linux_guidance_applies() else N_("Not applicable"), N_("This PC only."), N_("Explains the desktop-specific integration available here."), "app"),
            ("edge-resistance", move_names[11], lambda: N_("On") if config_now().crossing_resistance_px > 0 else N_("Off"), N_("This PC's input."), N_("Holds an edge until the configured resistance is crossed."), "gesture"),
            ("keyboard-shortcut", move_names[12], lambda: N_("On") if "shortcut" in config_now().crossing_methods else N_("Off"), N_("This PC only."), N_("Switches input with the configured key and timing."), "gesture"),
        ]
        move_controls = (
            self.arrangement_module, self.own_screens_module, self.display_peer_module,
            self.headless_viewer_module, self.local_actions_module, self.profile_ledger_module,
            self.profile_controls, self.way_home_module,
            self.mouse_shortcuts_module, self.pointer_module, self.linux_tray_note,
            self.resistance_module, self.shortcut_module,
        )
        if len(move_controls) != len(move_specs):
            raise RuntimeError("Move controls no longer match the explicit capability mapping")
        move_caps = [self._capability(key, title, widget, state, scope, outcome, kind,
            sample(title, state), (lambda: {"shake": self.shake_home_switch.isChecked()})
            if key == "return-home" else None)
            for widget, (key, title, state, scope, outcome, kind)
            in zip(move_controls, move_specs)]
        move_caps = [capability for capability in move_caps
                     if (capability.key != "desktop-actions" or feature_flags.BEAM_ENABLED)
                     and (capability.key != "vm-display" or
                         feature_flags.VM_DISPLAY_ENABLED and feature_flags.HEADLESS_ENABLED)
                     and (capability.key != "headless-screen" or feature_flags.HEADLESS_ENABLED)]
        keyboard_names = (
            N_("Choose what input this PC sends"), N_("Choose keyboard and mouse sources"),
            N_("Route keys to another computer"), N_("Choose a key source"),
            N_("Set modifier key behaviour"), N_("Keep selected keys and buttons local"),
            N_("Set pointer speed and scrolling"),
        )
        if len(control) != len(keyboard_names):
            raise RuntimeError("Keyboard capability mapping no longer matches its controls")
        keyboard_specs = [
            ("input-mode", lambda: (tr("Unavailable") + " · " if platform_parts.WAYLAND and config_now().input_mode != "both" else "") + config_now().input_mode.replace("_", " ").capitalize(), N_("This PC only."), N_("Chooses whether this PC sends keyboard, mouse or both.")),
            ("input-sources", lambda: N_("On") if config_now().independent_sources else N_("Off"), N_("This PC only."), N_("Selects the local keyboard and pointer sources.")),
            ("key-routes", lambda: N_("On") if config_now().key_routes else N_("Off"), N_("This PC's outgoing key routing."), N_("Routes selected keys to their configured destination.")),
            ("key-source", lambda: N_("On") if config_now().key_route_sources else N_("Off"), N_("This PC's incoming key routing."), N_("Chooses which computer supplies routed keys.")),
            ("modifiers", lambda: config_now().modifier_style.replace("_", " ").capitalize(), N_("This PC only."), N_("Applies the selected modifier-key behaviour.")),
            ("ignored-inputs", lambda: N_("On") if config_now().ignored_inputs else N_("Off"), N_("This PC's local input while sharing."), N_("Keeps selected keys and buttons on this PC while input is shared.")),
            ("pointer-speed", lambda: tr("Pointer {pointer}% · scroll {scroll}%").format(
                pointer=round(config_now().pointer_speed * 100), scroll=round(config_now().scroll_speed * 100)),
             N_("This PC's display when another computer drives it."), N_("Adjusts pointer speed and scrolling for incoming remote input.")),
        ]
        control_controls = (self.input_mode_module, self.input_sources_module, self.key_routes_module,
                            self.key_route_sources_module, self.modifier_module, self.ignored_module,
                            self.speed_module)
        if len(control) != len(control_controls):
            raise RuntimeError("Control controls no longer match the explicit capability mapping")
        control_caps = []
        for widget, title, (key, state, scope, outcome) in zip(control_controls, keyboard_names, keyboard_specs):
            localised = key == "pointer-speed"
            control_caps.append(self._capability(key, title, widget, state, scope, outcome, "gesture",
                sample(title, state, localised), localised_state=localised))
        for key, widget, state in (
                ("fullscreen-hold", self.fullscreen_hold_module, on("hold_full_screen")),
                ("home-shortcut", self.home_chord_module,
                 lambda: self.home_chord_recorder.chord_title(config_now().home_chord))):
            title, _group, outcome = PANELS[key]
            (control_caps if key == "fullscreen-hold" else move_caps).append(self._capability(key, title, widget, state,
                N_("This computer only."), outcome, "gesture", sample(title, state, key == "home-shortcut"),
                localised_state=key == "home-shortcut"))
        for key, widget, state in (
                ("media-keys", self.media_policy_module,
                 lambda: self.route_media_target.currentText()),
                ("idle-pointer", self.idle_pointer_module, on("hide_idle_pointer"))):
            title, _group, outcome = PANELS[key]
            control_caps.append(self._capability(key, title, widget, state,
                N_("This computer only."), outcome, "gesture", sample(title, state, key == "media-keys"),
                localised_state=key == "media-keys"))
        import shortcut_customiser
        from feature_details import details
        self.shortcut_customiser = shortcut_customiser.Editor(self)
        verification, verification_body = details(tr("Check desktop destinations"))
        self.shortcut_verification = verification
        verification_body.addWidget(self.local_actions_module.shortcuts_module)
        self.shortcut_customiser.body.addWidget(verification)
        verification.setVisible(feature_flags.BEAM_ENABLED)
        title, _group, outcome = PANELS["desktop-shortcuts"]
        move_caps.append(self._capability("desktop-shortcuts", title,
            self.shortcut_customiser, lambda: N_("Available"),
            N_("This computer only."), outcome, "gesture", lambda: tr("Desktop shortcut setup")))
        title, _group, outcome = PANELS["desktop-permissions"]
        if feature_flags.BEAM_ENABLED:
            move_caps.append(self._capability("desktop-permissions", title,
                self.local_actions_module.permissions_module,
                lambda: N_("On") if self.local_actions_module.accept_remote.isChecked() else N_("Off"),
                N_("This computer only."), outcome, "gesture", lambda: tr("Desktop action permissions")))
        feature_ledger.set_available(self.fullscreen_hold_module, not platform_parts.WAYLAND)
        feature_ledger.set_available(self.idle_pointer_module, self._idle_pointer is not None)
        for capability in move_caps + control_caps:
            if capability.key in PANELS:
                capability.title, _group, capability.outcome = PANELS[capability.key]
            if capability in control_caps:
                fold_notes(capability.controls, vars(self).values())
        panel_order = {key: index for index, key in enumerate(PANELS)}
        move_caps.sort(key=lambda capability: panel_order.get(capability.key, len(PANELS)))
        control_caps.sort(key=lambda capability: panel_order.get(capability.key, len(PANELS)))
        crossing_keys = {
            "crossing-overview", "own-screens", "vm-display", "headless-screen",
            "desktop-actions", "crossing-ways", "crossing-profile", "return-home",
            "mouse-shortcuts", "drag-protection", "linux-guidance", "edge-resistance",
            "keyboard-shortcut", "home-shortcut", "desktop-shortcuts",
            "desktop-permissions",
        }
        crossing_caps = [capability for capability in move_caps if capability.key in crossing_keys]
        move_caps = [capability for capability in move_caps if capability.key not in crossing_keys]
        self.crossing_scroll, self.crossing_page = self._make_ledger(
            N_("Crossing"), N_("Arrange computers and choose how input moves between them."),
            [(N_("Crossing"), crossing_caps)], "crossing",
            lambda capability: self._ledger_page_selected("crossing", capability))
        self.crossing_page.retire_observers()
        if len(see) != 1:
            raise RuntimeError("Design capability mapping no longer matches its controls")
        self.saved_designs_button = QPushButton(tr("Saved designs…"))
        self.saved_designs_button.clicked.connect(self._open_design_library)
        screen_rate_controls = QWidget()
        screen_rate_controls.setProperty("vernier", "plain")
        screen_rate_layout = QVBoxLayout(screen_rate_controls)
        screen_rate_layout.setContentsMargins(0, 0, 0, 0)
        screen_rate_layout.setSpacing(10)
        screen_rate_layout.addWidget(self.on_screen_module)
        frame_rate_controls = self.frame_rate_controls = QWidget()
        frame_rate_controls.setProperty("vernier", "plain")
        frame_rate_controls.setProperty("balanced_setting_rows", False)
        frame_rate_layout = QVBoxLayout(frame_rate_controls)
        frame_rate_layout.setContentsMargins(0, 0, 0, 0)
        frame_rate_layout.addWidget(self.frame_rate_choice.view)
        beam = self._beam_capability(values)
        self.design_capability_groups = [
            (N_("Colour and timing"), [
                self._capability("colour-palette", SETTING_ROWS["colour-palette"]["title"], self.colour_module,
                    lambda: self._selected_glow_colour_name(), N_("This PC's design; may follow another computer."),
                    N_("Choose a palette or edit a solid colour or gradient."), "design",
                    lambda: tr("Palette · {value}").format(value=self._selected_glow_colour_name()),
                    localised_state=True),
                self._capability("effect-depth", N_("Effect depth"), self.size_module,
                    lambda: "{value}%".format(value=round((self._config or values).effect_size_fraction * 100, 1)),
                    N_("This PC's design; may be customised per crossing."), N_("Set how far the effect reaches across the screen."), "design",
                    lambda: tr("Depth · {value}%").format(value=round((self._config or values).effect_size_fraction * 100, 1))),
                self._capability("effect-pace", N_("Length & playback pace"), self.length_module,
                    lambda: "{value}×".format(value=effects.format_pace((self._config or values).effect_pace)),
                    N_("This PC's design; may be customised per crossing."), N_("Set the effect's duration and playback pace."), "design",
                    lambda: tr("Pace · {value}×").format(value=effects.format_pace((self._config or values).effect_pace))),
            ]),
            (N_("Styles"), [
                self._capability("shortcut-arrival", N_("Shortcut & menu arrival"), self.landing_toggle,
                    lambda: N_("On") if (self._config or values).shortcut_arrival else N_("Off"),
                    N_("This PC's screen only."), N_("Show an arrival effect when a shortcut or menu brings input here."), "design",
                    sample(N_("Shortcut arrival"), lambda: N_("On") if self.landing_toggle.isChecked() else N_("Off"))),
            ]),
            (N_("This PC only"), [
                self._capability("on-screen-rate", N_("On-screen animation"), screen_rate_controls,
                    lambda: N_("On") if (self._config or values).edge_glow else N_("Off"),
                    N_("This PC only."), N_("Choose whether this screen animates crossings."), "design",
                    sample(N_("Screen animation"), lambda: N_("On") if (self._config or values).edge_glow else N_("Off"))),
            ]),
        ]
        beam_caps = [] if beam is None else [beam] + self.beam_extra_capabilities
        for capability in beam_caps:
            capability.title, _group, capability.outcome = PANELS[capability.key]
            fold_notes(capability.controls)
        scroll, _layout = self._page_shell(
            tr(pages_win.PAGE_TITLES["features"]),
            tr(N_("Choose keyboard and mouse settings for this computer.")),
            None, "features",
        )
        self._features_groups = (
            [(N_("Move"), move_caps), (N_("Control"), control_caps)]
            + ([(N_("Extras"), beam_caps)] if beam_caps else [])
        )
        self.crossing_document = self.crossing_scroll
        return scroll

    def _design_ledger_page(self):
        scroll, layout = self._page_shell(
            tr("Design"), tr("Choose animations for crossings, shortcuts and shaking. Adjust their colour and timing."),
            pages_win.SCOPE["design"], "design")
        self.design_target_choice = TargetChoice()
        self.design_target_choice.setAccessibleName(tr("Design applies to"))
        self.design_target_choice.set_choices([("default", tr("All crossings without a custom design"))])
        self.design_target_choice.changed.connect(self._design_target_changed)
        self.design_custom_toggle = widgets.Switch(tr("Custom design for this crossing"))
        self.design_custom_toggle.toggled.connect(self._design_custom_changed)
        self.design_custom_toggle.hide()
        self.design_reset_button = QPushButton(tr("Use default design for this crossing"))
        self.design_reset_button.clicked.connect(self._reset_crossing_design)
        self.design_reset_button.hide()
        self._refresh_design_targets()
        stage = widgets.Card("well")
        stage.setMinimumHeight(220)
        self.design_preview_stage = stage
        stage_layout = stage.body
        stage_layout.setSpacing(6)
        screens = QVBoxLayout()
        screens.setContentsMargins(0, 0, 0, 0)
        screens.setSpacing(12)
        self.preview_frame.layout().removeWidget(self.style_preview_hint)
        self.style_preview_hint.hide()
        screens.addWidget(self.preview_frame)
        details = QWidget()
        details.setProperty("vernier", "plain")
        details.setMinimumWidth(0)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        details_layout.setSpacing(8)
        target_header = QVBoxLayout()
        target_header.setContentsMargins(0, 0, 0, 0)
        target_header.setSpacing(6)
        target_header.addWidget(self.design_target_choice)
        target_header.addWidget(self.design_reset_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.design_target_header = QWidget()
        self.design_target_header.setProperty("vernier", "plain")
        self.design_target_header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        target_body = QVBoxLayout(self.design_target_header)
        target_body.setContentsMargins(0, 0, 0, 0)
        target_body.setSpacing(4)
        target_body.addWidget(widgets.label(tr("Design applies to"), "key"))
        target_body.addLayout(target_header)
        details_layout.addWidget(self.design_custom_toggle)
        details_layout.addWidget(widgets.detach_widget(self.effect_name))
        details_layout.addWidget(widgets.detach_widget(self.effect_note))
        details_layout.addWidget(self.replay_preview, 0, Qt.AlignmentFlag.AlignLeft)
        self.design_preview_details = details
        screens.addWidget(details)
        self.design_moment_choice = widgets.Choice(
            (("crossing", tr("Crossing")), ("switch", tr("Shortcut")), ("shake", tr("Shake"))),
            columns=3, current="crossing", on_change=self._design_moment_changed)
        self.design_moment_choice.view.setAccessibleName(tr("Animation moment"))
        top_bar = QGridLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        saved_designs = widgets.with_alpha(self.saved_designs_button, "design-saved-designs")
        theme.keep_width_floor(saved_designs, lambda: saved_designs.sizeHint().width())
        saved_policy = saved_designs.sizePolicy()
        saved_policy.setHorizontalPolicy(QSizePolicy.Policy.Minimum)
        saved_designs.setSizePolicy(saved_policy)
        top_bar.addWidget(self.design_moment_choice.view, 0, 0, 1, 2)
        top_bar.addWidget(saved_designs, 0, 2, 1, 2, Qt.AlignmentFlag.AlignRight)
        top_bar.addWidget(self.design_target_header, 1, 0)
        top_bar.setColumnStretch(0, 1)
        header_stacked = True
        self.design_extra_button = QPushButton(tr("Additional features"))
        self.design_extra_button.setAccessibleName(tr("Additional design features"))
        self.design_extra_button.clicked.connect(self._toggle_design_extras)
        top_bar.addWidget(self.design_extra_button, 1, 1, 1, 3, Qt.AlignmentFlag.AlignRight)
        stage_layout.addLayout(top_bar)
        stage_layout.addLayout(screens)
        style_capability = self._capability(
            "animation-styles", N_("Animation styles"), self.design_picker,
            lambda: self.effect_name.text(), N_("Selected animation"),
            N_("Choose a named effect, grouped by type."), "design",
            lambda: self.effect_name.text(), localised_state=True)
        existing = {capability.key: capability for _group, capabilities in self.design_capability_groups
                    for capability in capabilities}
        playback = self._capability(
            "effect-pace", N_("Playback and placement"),
            self._combine_controls(self.length_module, self.size_module, self.preview_at_row,
                                   self.place_note),
            lambda: tr("{pace}× pace").format(pace=effects.format_pace((self._config or self._ledger_config).effect_pace)),
            N_("Shared desk"), N_("Tune the effect's length, depth and crossing position."), "design",
            lambda: self.length_readout.text(), localised_state=True)
        shuffle = self._capability(
            "shuffle", N_("Shuffle crossing animations"), self.shuffle_styles_toggle,
            lambda: N_("On") if self.shuffle_styles_toggle.isChecked() else N_("Off"),
            N_("Shared desk"), N_("Choose whether crossings use a different style each time."), "design",
            lambda: tr("On") if self.shuffle_styles_toggle.isChecked() else tr("Off"))
        saved_button = widgets.ActionButton(tr("Saved designs…"))
        saved_button.clicked.connect(self._open_design_library)
        saved = self._capability(
            "saved-designs", N_("Saved designs"), saved_button, lambda: N_("Design library"),
            N_("Shared desk"), N_("Save, import or apply a complete design."), "design", lambda: tr("Design library"))
        follow = self._capability(
            "follow-design", N_("Match design with"), self.design_follow_module,
            lambda: self.design_follow_choice.currentText(), N_("This PC"),
            N_("Keep this PC's design in step with a paired computer."), "design",
            lambda: self.design_follow_choice.currentText(), localised_state=True)
        app_appearance = self.appearance_choice
        design_appearance = self._appearance_module(self._config or self._ledger_config)
        self.design_appearance_choice = self.appearance_choice
        self.design_appearance_choice.view.setProperty("design_appearance", True)
        self.appearance_choice = app_appearance
        appearance = self._capability(
            "appearance", N_("Window appearance"), design_appearance,
            lambda: (self._config or self._ledger_config).appearance, N_("This window"),
            N_("Choose the look of this window."), "app", lambda: tr("This window"))
        shared_heading = N_("Artwork, colour & timing")
        local_heading = N_("This screen & following")
        window_heading = N_("Window")
        design_groups = [(shared_heading, [style_capability, playback, existing["colour-palette"], shuffle, saved]),
                         (local_heading, [existing["on-screen-rate"], existing["shortcut-arrival"], follow]),
                         (window_heading, [appearance])]
        self._same_module_switch("design")
        self._design_groups = design_groups
        self.design_extra_keys = set()
        self.design_main_keys = {
            capability.key for _group, items in design_groups for capability in items
        } - self.design_extra_keys
        self.design_extra_button.hide()
        saved_designs.hide()
        self.saved_designs_button = saved_button
        page = QWidget()
        page.setProperty("vernier", "plain")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 12, 0, 0)
        page_layout.setSpacing(12)
        header = QWidget()
        header.setProperty("vernier", "plain")
        header.setMaximumWidth(round(tokens.PAGE_CONTENT_MAX) + 48)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(24, 0, 24, 0)
        header_layout.setSpacing(round(tokens.PAGE_SECTION_GAP))
        while layout.count():
            header_layout.addWidget(widgets.take_widget(layout))
        page_layout.addWidget(header)
        page_layout.setAlignment(header, Qt.AlignmentFlag.AlignHCenter)
        stage.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        stage.setMaximumWidth(round(tokens.PAGE_CONTENT_MAX))
        stage_row = QHBoxLayout()
        stage_row.setContentsMargins(24, 0, 24, 0)
        stage_row.addWidget(stage)
        stage.installEventFilter(self)
        page_layout.addLayout(stage_row)
        page_layout.addWidget(scroll, 1)

        def pin_stage():
            nonlocal header_stacked
            header.setFixedWidth(min(page.width(), scroll.column_fit.column.width() + 48))
            moment_width = self.design_moment_choice.view.sizeHint().width()
            target_width = self.design_target_header.sizeHint().width() if not self.design_target_header.isHidden() else 0
            required = (moment_width + target_width + saved_designs.minimumWidth()
                        + self.design_extra_button.sizeHint().width() + 3 * top_bar.horizontalSpacing())
            margins = stage_layout.contentsMargins()
            available = stage.contentsRect().width() - margins.left() - margins.right()
            stacked = available < required
            self.design_moment_choice.view.setMinimumWidth(0 if stacked else moment_width)
            if stacked != header_stacked:
                header_stacked = stacked
                for widget in (self.design_moment_choice.view, self.design_target_header,
                               self.design_extra_button, saved_designs):
                    top_bar.removeWidget(widget)
                top_bar.addWidget(self.design_moment_choice.view, 0, 0, 1, 2 if stacked else 1)
                top_bar.addWidget(self.design_target_header, 1 if stacked else 0, 0 if stacked else 1)
                top_bar.addWidget(self.design_extra_button, 1 if stacked else 0, 1 if stacked else 2,
                                  1, 3 if stacked else 1, Qt.AlignmentFlag.AlignRight)
                top_bar.addWidget(saved_designs, 0, 2 if stacked else 3, 1, 2 if stacked else 1,
                                  Qt.AlignmentFlag.AlignRight)
            stage.setMinimumHeight(max(220, stage_layout.totalHeightForWidth(stage.width())))
            # Pinned above the scroll area, the stage would also span the scroll bar's column and
            # end past the right edge of every section below it.
            bar = scroll.verticalScrollBar()
            stage_row.setContentsMargins(24, 0, 24 + (bar.width() if bar.isVisible() else 0), 0)
            # Pinned, the stage stays in view while tuning; in a short window it would leave the page
            # a sliver to scroll every control through (68 px at the 480 x 300 minimum), so it
            # scrolls with them instead.
            pinned = (page.height() - header.sizeHint().height() - 2 * page_layout.spacing()
                      - max(stage.minimumHeight(), stage.sizeHint().height()) >= STAGE_PIN_ROOM)
            if pinned == (stage.parentWidget() is page):
                return
            widgets.detach_widget(stage)
            if pinned:
                stage_row.addWidget(stage)
            else:
                layout.insertWidget(0, stage)
            scroll.column_fit.fit()
        # Reparent the stage after Qt finishes allocating the current layout.
        stage_fit = QTimer(page)
        stage_fit.setSingleShot(True)
        stage_fit.timeout.connect(pin_stage)
        _OnResize(page, lambda: stage_fit.start(0))
        _OnResize(stage, lambda: stage_fit.start(0))
        scroll.verticalScrollBar().rangeChanged.connect(lambda *_range: stage_fit.start(0))
        self._prepare_design_stage = pin_stage
        self._fit_design_stage = lambda: stage_fit.start(0)
        return page

    def _toggle_design_extras(self) -> None:
        ledger = self._page_ledgers.get("design")
        if ledger is None:
            return
        showing = self.design_extra_button.text() != tr("Back to controls")
        ledger.set_visible_keys(self.design_extra_keys if showing else self.design_main_keys)
        self.design_extra_button.setText(
            tr("Back to controls") if showing else tr("Additional features"))

    def _design_target_changed(self, _index):
        if not hasattr(self, "_design_scope"):
            return
        target = self.design_target_choice.value
        self._selected_design_crossing = target if isinstance(target, tuple) else None
        specific = self._selected_design_crossing is not None
        designs = getattr(self._config, "crossing_designs", {}) if self._config is not None else {}
        from core import crossing_designs
        peer, way = self._selected_design_crossing or (None, None)
        custom = bool(peer and crossing_designs.overridden(designs, peer, way))
        self.design_custom_toggle.blockSignals(True)
        self.design_custom_toggle.setChecked(custom)
        self.design_custom_toggle.blockSignals(False)
        self.design_custom_toggle.setVisible(specific)
        self.design_reset_button.setVisible(specific and custom)
        if specific and self._config is not None:
            values = crossing_designs.resolve(
                settings_sync.pc_values(self._config), designs, peer, way)
            self.glow_style_choice.set_value(values.get("glow_style", self._config.glow_style))
            colour = values.get("glow_colour", self._config.glow_colour)
            self.glow_colour_choice.set_value(colour)
            self._custom_colour_spec = colour if custom_colours.valid(colour) else None
            if self._custom_colour_spec:
                self._reflect_custom_colour(colour)
            self.length_choice.set_numeric(values.get("effect_pace", self._config.effect_pace))
            self.size_choice.set_numeric(values.get("effect_size_fraction", self._config.effect_size_fraction))
        elif self._config is not None and target == "default":
            self.glow_style_choice.set_value(self._config.glow_style)
            self.glow_colour_choice.set_value(self._config.glow_colour)
            self._custom_colour_spec = self._config.glow_colour if custom_colours.valid(self._config.glow_colour) else None
            if self._custom_colour_spec:
                self._reflect_custom_colour(self._custom_colour_spec)
            self.length_choice.set_numeric(self._config.effect_pace)
            self.size_choice.set_numeric(self._config.effect_size_fraction)
        self._reflect_look()

    def _design_moment_changed(self, value: str) -> None:
        self.tile_hover.stop()
        if hasattr(self, "_colour_values"):
            previous = "switch" if self._design_scope == "switch" else "crossing"
            self._colour_values[previous] = self.glow_colour_choice.value
        self._design_scope = value
        crossing = value == "crossing"
        self.design_target_header.setVisible(crossing)
        self._custom_colour_spec = None
        if crossing:
            self._design_target_changed(self.design_target_choice.value)
        else:
            self.design_custom_toggle.setVisible(False)
        if value in {"switch", "shake"} and self._config is not None:
            self.glow_style_choice.set_value(self._config.glow_style)
            self.length_choice.set_numeric(self._config.effect_pace)
            self.size_choice.set_numeric(self._config.effect_size_fraction)
        self.design_preview_details.layout().invalidate()
        self._reflect_look()

    def _refresh_design_targets(self):
        if not hasattr(self, "design_target_choice"):
            return
        choices = [("default", tr("All crossings without a custom design"))]
        for peer_id, label in self._crossing_machines():
            intent = ways.ways(self._crossing_settings(), peer_id)
            side = intent.get("side") or "right"
            crossings = []
            if "edge" in intent["methods"]:
                crossings.append((f"edge:{side}", tr("{side} edge → {name}").format(name=label, side=tr(ways.EDGE_NAMES[side]))))
            if "part" in intent["methods"]:
                crossings.extend((f"part:{side}:{part}", tr("{side} edge · {part} → {name}").format(
                    name=label, side=tr(ways.EDGE_NAMES[side]), part=tr(part))) for part in intent["parts"])
            if "corner" in intent["methods"]:
                crossings.extend((f"corner:{corner}", tr("{corner} → {name}").format(
                    name=label, corner=tr(ways.CORNER_NAMES[corner]))) for corner in intent["corners"])
            if "notch" in intent["methods"]:
                crossings.append(("notch", tr("Top notch → {name}").format(name=label)))
            for way, title in crossings:
                choices.append(((peer_id, way), title))
        self.design_target_choice.set_choices(choices)
        selected = self.design_target_choice.value
        self._selected_design_crossing = selected if isinstance(selected, tuple) else None
        if getattr(self, "_design_scope", "crossing") == "crossing":
            self._design_target_changed(selected)
        else:
            self.design_target_header.setVisible(False)

    def _design_custom_changed(self, enabled):
        selected = getattr(self, "_selected_design_crossing", None)
        if selected is None or self._config is None:
            return
        from core import crossing_designs
        peer, way = selected
        if enabled:
            default = settings_sync.pc_values(self._config)
            self._config.crossing_designs = crossing_designs.with_override(
                self._config.crossing_designs, peer, way, default)
        else:
            self._config.crossing_designs = crossing_designs.without_override(
                self._config.crossing_designs, peer, way)
        self.design_reset_button.setVisible(bool(enabled))
        self._persist()
        self._design_target_changed(self.design_target_choice.value)

    def _reset_crossing_design(self):
        self.design_custom_toggle.setChecked(False)

    def _mobile_settings_page(self, page_title, purpose):
        from pocket_pairing import PocketPairing
        self.pocket_pairing = PocketPairing(self._refresh_phone_offer, self._close_phone_pairing)
        self.mobile_page.pairing_cards = self.pocket_pairing
        self.mobile_page.connection_module.layout().addWidget(self.pocket_pairing)
        self.mobile_page.set_pairing_open(False)
        self.phone_machines = machines_win.MachinesModule(
            self._set_peer_send, self._set_peer_allow, self._set_peer_in_use, self._set_peer_left_out,
            self._remove_peer, self._pair_mobile,
            on_desktop_context=self._set_desktop_context if globals().get("OWN_PLATFORM") == "windows" else None,
            on_desk_power=self._set_desk_power,
            on_rename=self._rename_peer, on_repair=self._re_pair, peer_kind="phone",
        )
        self.mobile_page.connection_module.layout().insertWidget(1, self.phone_machines)
        self.phone_machines.eyebrow.hide()
        scroll, layout = self._page_shell(tr(page_title), tr(purpose), None, "mobile")
        self.mobile_access_page = mobile_page.MobileAccessPage(self.mobile_page, self._mobile_unlocked)
        self.mobile_page.show()
        self.phone_machines.setVisible(self._mobile_unlocked())
        layout.addWidget(self.mobile_access_page)
        self.phone_video_feature = None
        if feature_flags.PHONE_VIDEO_ENABLED:
            from phone_video_ui import PhoneVideoFeature
            self.phone_video_feature = PhoneVideoFeature(self)
            layout.addWidget(self.phone_video_feature.view)
            self.phone_video_feature.view.setVisible(self._mobile_unlocked())
        layout.addStretch(1)
        return scroll

    def _beam_capability(self, current):
        if not feature_flags.BEAM_ENABLED:
            return None
        self._ledger_config = current
        holder = QWidget(self._zoom_content)
        holder.hide()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        self._beam_page(layout, current)
        widgets.detach_widget(self.beam_settings_page).setParent(self._zoom_content)
        self.beam_settings_page.hide()
        self._ledger_hosts.append(holder)
        self.beam_settings_page.split_features(
            lambda: self.features_page.select("beam-draft"),
            lambda: self.features_page.select("beam-library"))
        state = lambda: N_("Unavailable") if not self.beam_settings_page.capture_available else \
            N_("On") if (self._config or current).beam_capture_enabled else N_("Off")
        beam_rows = [self._capability(
            key, PANELS[key][0], controls, lambda: N_("Available"), N_("This computer only."),
            PANELS[key][2], "gesture", lambda key=key: tr(PANELS[key][0]))
            for key, controls in (("beam-library", self.beam_settings_page.library_feature),
                                  ("beam-draft", self.beam_settings_page.draft_feature))]
        self.beam_extra_capabilities = (beam_rows if self.beam_settings_page.actions_available
                                        and feature_flags.BEAM_ENABLED else [])
        return self._capability(
            "beam", N_("Beam"), self.beam_settings_page, state, N_("This PC only."),
            N_("Hold a key and draw a gesture to trigger a shortcut."), "gesture",
            lambda: tr("Beam · {state}").format(state=tr(state())))

    def _transfer_capabilities(self, current):
        self._ledger_config = current
        holder = QWidget(self._zoom_content)
        holder.hide()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        self._files_page(layout, current)
        self._ledger_hosts.append(holder)
        file_layout = self.files_page.layout()
        for control in (self.clipboard_privacy, self.files_page.send_module, self.files_page.receive_module,
                        self.files_page.transfers):
            file_layout.removeWidget(control)
            control.setParent(None)
        widgets.detach_widget(self.pinned_portal_settings).setParent(None)
        file_page = self.files_page
        destination = self._capability(
            "file-sending", SETTING_ROWS["file-sending"]["title"], file_page.send_module,
            lambda: N_("Ready") if file_page.peer.currentData() else N_("Choose a destination"),
            N_("Sending starts on this PC and targets the paired computer you choose."),
            N_("Send files, folders or clipboard files to the selected destination."), "transfer",
            lambda: tr("To {machine}").format(machine=file_page.peer.currentText() or tr("a paired computer")))
        receiving = self._capability(
            "file-receiving", SETTING_ROWS["file-receiving"]["title"], file_page.receive_module,
            lambda: N_("On") if file_page.receive.isChecked() else N_("Off"),
            N_("This PC's incoming offers and destination folder."),
            N_("Incoming files wait for acceptance and use the selected local folder."), "transfer",
            lambda: tr("Receiving {state}").format(state=tr("On" if file_page.receive.isChecked() else N_("Off"))))
        activity = self._capability(
            "file-activity", N_("Transfer activity"), file_page.transfers,
            lambda: N_("Active") if any(row.item.get("state") in {"preparing", "offered", "awaiting_accept", "transferring", "paused"}
                                      for row in file_page._rows.values()) else N_("No active transfers"),
            N_("Transfers sent or received on this PC."),
            N_("Shows progress, completion and actions for current transfers."), "transfer",
            lambda: tr("File transfers on this PC"))
        clipboard = self._capability(
            "clipboard", N_("Clipboard"), self.clipboard_privacy,
            lambda: (N_("Sending and receiving") if (self._config or current).clipboard_send_enabled and
                     (self._config or current).clipboard_receive_enabled else
                     N_("Sending") if (self._config or current).clipboard_send_enabled else
                     N_("Receiving") if (self._config or current).clipboard_receive_enabled else N_("Off")),
            N_("This PC's clipboard sharing and exclusions."),
            N_("Controls sending, receiving and excluded application names."), "transfer",
            lambda: tr("Clipboard exclusions · {count}").format(
                count=len((self._config or current).clipboard_excluded_apps)))
        pinned = self._capability(
            "pinned-portal", N_("Pinned portal"), self.pinned_portal_settings,
            lambda: N_("On") if (self._config or current).pinned_portal.get("enabled") else N_("Off"),
            N_("This PC's selected display and paired destination."),
            N_("Shows a separate pinned drop target and verified arrivals from this PC."), "transfer",
            lambda: tr("Pinned portal {state}").format(
                state=tr("On" if (self._config or current).pinned_portal.get("enabled") else N_("Off"))))
        return [(N_("Transfers"), [clipboard, destination, receiving, activity]),
                (N_("Advanced"), [pinned])]

    def _readiness_capabilities(self, current):
        self._ledger_config = current
        holder = QWidget(self._zoom_content)
        holder.hide()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        self._overview_page(layout, current)
        self._connection_page(layout, current)
        self._ledger_hosts.append(holder)
        access_controls = self._combine_controls(self.firewall_module, self.permissions_module,
                                                self.address_privacy_module, self.secure_input_settings)
        access = self._capability(
            "access", N_("Check input permissions and network access"), access_controls,
            self._firewall_readiness_label,
            N_("Permissions and firewall rules apply to this PC."),
            N_("Shows which input permissions and network rules Beamer can use here."), "network",
            lambda: tr("Network access · {state}").format(
                state=tr(self._firewall_readiness_label())))
        groups = self._capability(
            "groups", N_("Choose groups and input sharing"), self._combine_controls(self.link_module,
                                                                                     self.input_module),
            lambda: N_("On") if self._status != ServerState.STOPPED else N_("Off"),
            N_("The link joins this PC to its paired computers."),
            N_("Shows link state and controls the direction of keyboard and mouse sharing."), "network",
            lambda: tr("Link · {state}").format(state=self.status_heading.text() or tr("Connecting")))
        sharing = self._capability(
            "settings-sharing", N_("Choose which settings stay the same"), self.same_module,
            lambda: N_("On") if any(check.isChecked() for key, check in self.same_checks.items() if key != "everything") else N_("Off"),
            N_("Selected setting groups sync between this PC and paired computers."),
            N_("Choose Crossing, Design, Ways, Shortcut or Names, or revert the shared values."), "network",
            lambda: tr("{count} settings groups shared").format(
                count=sum(check.isChecked() for key, check in self.same_checks.items() if key != "everything")))
        return [(N_("Readiness"), [access, groups, sharing])]

    def _open_node_parent_policy(self, peer_id):
        state = getattr(self, '_node_parent_state', None)
        if state is not None and peer_id in state.nodes:
            self._node_management(peer_id)
            return
        from node_editor import NodeEditor
        session = getattr(self, "node_session", None)
        if session is None:
            return
        if not hasattr(self, "node_editor"):
            self.node_editor = NodeEditor(session, self, parent_only=True)
        self.node_editor.refresh()
        self.node_editor.show()

    def _restart_for_node_mode(self):
        from core.node_receiver_runtime import launch_again
        launch_again(self.config_path)
        quit_reason.record("node-restart")
        self.quit()
        QApplication.instance().quit()

    def _app_capabilities(self):
        appearance = self._capability(
            "appearance", N_("Appearance"), self.appearance_module,
            lambda: (self._config or self._ledger_config).appearance,
            N_("This computer only."), N_("Changes the Settings window palette."), "app",
            lambda: tr("Appearance · {value}").format(value=tr((self._config or self._ledger_config).appearance.capitalize())))
        startup = self._capability(
            "startup", N_("Start Beamer when you sign in"), self.sign_in_module,
            self._startup_state,
            N_("This Windows account only.") if sys.platform == "win32" else N_("This PC only."),
            N_("Creates or removes Beamer's sign-in launch task.") if sys.platform == "win32"
            else N_("Adds or removes Beamer's sign-in launcher."), "app",
            lambda: tr("Start at sign-in · {state}").format(state=tr(self._startup_state())))
        tray = self._capability(
            "tray", N_("Keep Beamer in the system tray"), self.tray_module,
            lambda: N_("On") if self.tray_switch.isChecked() else N_("Off"), N_("This PC only."),
            N_("Controls whether closing this window keeps Beamer running."), "app",
            lambda: tr("System tray · {state}").format(state=tr("On" if self.tray_switch.isChecked() else N_("Off"))))
        updates = self._capability(
            "updates", N_("Updates"), self.updates_module,
            lambda: N_("On") if self.updates_switch.isChecked() else N_("Off"), N_("This PC only."),
            N_("Checks once a day for a newer Beamer release."), "app",
            lambda: tr("Daily update check · {state}").format(state=tr("On" if self.updates_switch.isChecked() else N_("Off"))))
        support = self._capability(
            "support", N_("Support"), self.support_module,
            lambda: N_("Available"), N_("A report is saved locally on this PC."),
            N_("Previews a safe support report; nothing is sent automatically."), "app",
            lambda: tr("Preview, then save locally"))
        language = self._capability(
            "language", N_("Language"), self.language_module,
            lambda: (self._config or self._ledger_config).language, N_("This PC only."),
            N_("Takes effect after Beamer next opens."), "app",
            lambda: tr("Language · {value}").format(value=tr((self._config or self._ledger_config).language)))
        module = widgets.Module(tr("Settings text and controls size"))
        self.window_size_choice = QComboBox()
        self.window_size_choice.setAccessibleName(tr("Settings text and controls size"))
        zoom = ui_zoom.normalise(self._profile_settings().get(ui_zoom.SETTING))
        for level in ui_zoom.LEVELS:
            self.window_size_choice.addItem(f"{round(level * 100)}%", level)
        self.window_size_choice.setCurrentIndex(min(range(len(ui_zoom.LEVELS)),
                                                    key=lambda index: abs(ui_zoom.LEVELS[index] - zoom)))
        self.window_size_choice.currentIndexChanged.connect(
            lambda _index: self._set_zoom(self.window_size_choice.currentData()))
        module.body.addWidget(self.window_size_choice, 0, Qt.AlignmentFlag.AlignRight)
        module.body.addWidget(widgets.label(tr("Changes the scale of the contents in this window."), "note", wrap=True))
        window_size = self._capability(
            "window-size", N_("Settings text and controls size"), module,
            lambda: self.window_size_choice.currentText(), N_("This window only."),
            N_("Resize this window's contents."), "app",
            lambda: self.window_size_choice.currentText(), localised_state=True)
        from app_settings import PropertyRow, block

        self.app_setting_rows = {}

        def row(title, control, help_text=""):
            result = PropertyRow(title, control, help_text)
            self.app_setting_rows[title] = result
            return result

        self.ui_font_choice = QComboBox()
        self.ui_font_choice.setAccessibleName(tr("Interface font"))
        self.ui_font_choice.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for key, label in (("default", N_("Beamer")), ("system", N_("System font")),
                           ("readable", N_("High legibility"))):
            self.ui_font_choice.addItem(tr(label), key)
        current_font = ui_font.normalise((self._config or self._ledger_config).ui_font)
        font_index = self.ui_font_choice.findData(current_font)
        self.ui_font_choice.setCurrentIndex(max(0, font_index))
        self.ui_font_choice.currentIndexChanged.connect(
            lambda _index: self._ui_font_chosen(self.ui_font_choice.currentData()))
        self.ui_text_size_choice = None
        if feature_flags.UI_TEXT_SIZE_ENABLED:
            self.ui_text_size_choice = QComboBox()
            self.ui_text_size_choice.setAccessibleName(tr("Text size"))
            self.ui_text_size_choice.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            for key, label in (("standard", N_("Standard")), ("large", N_("Large")),
                               ("larger", N_("Extra large"))):
                self.ui_text_size_choice.addItem(tr(label), key)
            self._show_text_choice(self.ui_text_size_choice, ui_text_size.normalise(
                (self._config or self._ledger_config).ui_text_size))
            self.ui_text_size_choice.currentIndexChanged.connect(
                lambda _index: self._ui_text_size_chosen(self.ui_text_size_choice.currentData()))
        self.sidebar_task_switch = widgets.Switch(tr(TASK_LABEL))
        self._reflect_sidebar_layout((self._config or self._ledger_config).sidebar_by_task)
        self.sidebar_task_switch.toggled.connect(self._set_sidebar_by_task)
        self.appearance_choice.set_width(208)
        appearance.controls = block([
            row(N_("Appearance"), self.appearance_choice.view,
                N_("System follows your Linux desktop's light or dark setting.")
                if sys.platform.startswith("linux") else N_("System follows Windows' light or dark setting.")),
            row(TASK_LABEL, self.sidebar_task_switch, TASK_HELP),
            row(N_("Interface font"), self.ui_font_choice,
                N_("Choose Beamer’s font, your system font or a font designed for easier reading.")),
            *([row(N_("Text size"), self.ui_text_size_choice,
                   N_("Makes the words in Beamer larger without zooming the whole window."))]
              if self.ui_text_size_choice is not None else []),
        ])
        window_size.controls = block([row(N_("Settings text and controls size"), self.window_size_choice,
                                         N_("Changes the scale of the contents in this window."))])
        language.controls = block([row(N_("Language"), self.language_choice,
                                      N_("Read Beamer in the system language or choose a language by its native name."))],
                                  [self.language_note, self.language_relaunch])
        startup.controls = block([row(N_("Start Beamer when you sign in"), self.logon_switch,
                                     self.logon_hint)]) if not hasattr(self, "_flatpak_startup") else self.sign_in_module
        tray.controls = block([row(N_("Show in tray"), self.tray_switch,
            N_("With the tray hidden, closing Settings quits Beamer.")
            if self.tray_available else N_("This desktop has no tray. Closing Settings quits Beamer.")),
            row(N_("Show response time in tray"), self.tray_response_switch,
                N_("Replaces the tray icon with the live response time in ms."))])
        updates.controls = block([
            row(N_("Automatically check for updates"), self.updates_switch,
                N_("Checks once a day for a newer Beamer release.")),
            row(N_("Updates"), self.check_updates_button)],
            [self.update_status, self.update_button, self.update_page_notes])
        support.controls = block([row(N_("Support"), self.support_export_button,
                                     N_("Previews a safe support report; nothing is sent automatically."))])
        return [(N_("This window"), [appearance, window_size, language]),
                (N_("Startup and window"), [startup, tray]),
                (N_("Support"), [updates, support])]

    def _feature_page_selected(self, source: str | None) -> None:
        self._cancel_outgoing_capability_recorders(self.features_page, source)
        if source is None:
            self._set_inspector_source("", "features")
        elif source.startswith("beam"):
            self._set_inspector_source("beam", source)
        elif source.startswith(("input-", "key-", "modifiers", "ignored-", "pointer-speed", "idle-pointer", "media-keys")):
            self._set_inspector_source("keyboard", source)
        elif source == "crossing-design":
            self._set_inspector_source("design", source)
        else:
            self._set_inspector_source("crossing", source)
        self._run_previews()

    def _app_page(self, layout) -> None:
        for module in self._app_modules:
            layout.addWidget(module)

    def _mount_parity_page(self, app_layout):
        from support_page import SupportPage
        page = SupportPage(lambda: self._select_page("app"))
        self.parity_back = page.back
        self._page_indexes["parity"] = self.stack.addWidget(page)
        self.parity_button = widgets.ActionButton(tr("What works where"))
        self.parity_button.clicked.connect(lambda: self._select_page("parity"))
        app_layout.addWidget(self.parity_button, 0, Qt.AlignmentFlag.AlignLeft)

    def _reflect_sidebar_layout(self, enabled: bool) -> None:
        with QSignalBlocker(self.sidebar_task_switch):
            self.sidebar_task_switch.setChecked(enabled)
        if self.sidebar.by_task == enabled:
            return
        self.sidebar.set_by_task(enabled)

    def _set_sidebar_by_task(self, enabled: bool) -> None:
        try:
            app_config.set_own(self.config_path, sidebar_by_task=enabled)
        except (ConfigError, OSError):
            LOGGER.exception("Sidebar layout could not be saved")
            self._reflect_sidebar_layout(self.sidebar.by_task)
            return
        (self._config or self._ledger_config).sidebar_by_task = enabled
        self._reflect_sidebar_layout(enabled)

    def _change_zoom(self, direction):
        zoom = ui_zoom.step(self._ui_zoom, direction) if direction else 1.0
        self._set_zoom(zoom)

    def _set_zoom(self, zoom):
        zoom = ui_zoom.normalise(zoom)
        if zoom == self._ui_zoom:
            return
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                settings[ui_zoom.SETTING] = zoom
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Could not save window zoom")
            return
        self._ui_zoom = zoom
        self._zoom_view.set_zoom(zoom)
        if hasattr(self, "window_size_choice"):
            with QSignalBlocker(self.window_size_choice):
                self.window_size_choice.setCurrentIndex(self.window_size_choice.findData(zoom))

    def _page_shell(self, title: str, purpose: str, scope: Optional[str] = None, key: Optional[str] = None,
                    show_alpha: bool = True):
        scroll = QScrollArea()
        scroll.setAccessibleName(title)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # A scrolled row can cross the viewport edge. Keep that edge clear of the fixed chrome.
        clearance = round(tokens.GROUPED['title_gap'])
        scroll.setViewportMargins(0, clearance, 0, clearance)
        # Nothing scrolls sideways, at any width.
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if key == "audio":
            from PySide6.QtWidgets import QScrollBar
            scroll.setVerticalScrollBar(QScrollBar(Qt.Orientation.Vertical, scroll))
        else:
            from list_rows import QuietScrollBar
            scroll.setVerticalScrollBar(QuietScrollBar(scroll))
        scroll.verticalScrollBar().setAccessibleName(title)
        scroll.verticalScrollBar().setFixedWidth(16)
        scroll.verticalScrollBar().setProperty("visible_at_rest", key == "computers")
        scroll.verticalScrollBar().setProperty("overview_scroll_cue", key == "overview")
        page = QWidget()
        page.setProperty("vernier", "plain")
        # Let the viewport set the document width when a scrollbar changes its available space.
        policy = page.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        page.setSizePolicy(policy)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        page_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        centred = QHBoxLayout()
        centred.setContentsMargins(0, 0, 0, 0)
        if key != "crossing":
            centred.addStretch(1)
        content = QWidget()
        content.setObjectName("page_column")
        if key == "crossing":
            content.setProperty("content_max", tokens.CROSSING_CONTENT_MAX)
        content.setProperty("balanced_setting_rows", key not in ("crossing", "design"))
        content.setProperty("vernier", "plain")
        # Its width is set by ColumnFit on every resize; the stretches either side only centre it.
        scroll.column_fit = ColumnFit(scroll, content, retain_plain_fit=key == "overview")
        centred.addWidget(content)
        centred.addStretch(1)
        if key in pages_win.KEYS:
            bar = scroll.verticalScrollBar()

            def align_reading_column(minimum, maximum):
                # Keep the same reading edge when this page has no scrollbar.
                leading = round(tokens.GROUPED["column_inset"]) if key == "crossing" else 0
                centred.setContentsMargins(leading, 0, 0 if maximum > minimum else bar.width(), 0)

            align_reading_column(bar.minimum(), bar.maximum())
            bar.rangeChanged.connect(align_reading_column)
        page_layout.addLayout(centred)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, round(tokens.PAGE_INSET), 0, round(tokens.PAGE_INSET))
        layout.setSpacing(round(tokens.PAGE_SECTION_GAP * 0.6) if key == "audio"
                          else round(tokens.PAGE_SECTION_GAP))
        heading = widgets.label(title, "heading")
        heading.setFont(theme.font(theme.HEADING, 700))
        alpha_surface = core_alpha.page_mark(key) if show_alpha else None
        if key in ("readiness", "overview"):
            heading.setProperty("vernier", "grouped-page-title")
            heading.setFont(theme.font(tokens.TYPE["page_title"], 600))
        if key == "crossing":
            title_row = QWidget()
            title_row.setProperty("vernier", "plain")
            from crossing_ledger import _Flow
            title_layout = _Flow(title_row, gap=8)
            title_layout.addWidget(widgets.with_alpha(heading, alpha_surface))
            title_controls = QWidget()
            title_controls.setProperty("vernier", "plain")
            controls_layout = QHBoxLayout(title_controls)
            controls_layout.setContentsMargins(0, 0, 0, 0)
            controls_layout.setSpacing(8)
            controls_layout.addWidget(self.crossing_layout_button)
            controls_layout.addWidget(self.pause_button)
            self.crossing_title_controls = title_controls
            title_layout.addWidget(title_controls)
            self.crossing_title_row = title_row
            layout.addWidget(title_row)
            view = pages_win.crossing_view_state(1 + len(peerlist.desktops(self._peer_entries)),
                                                   profiles.runtime_mode(self._profile_settings()))
            self.crossing_layout_button.setVisible(view["layout"])
            self.pause_button.setVisible(view["pause"] and self._crossing_state_args()[4])
            if hasattr(self, "pause_row"):
                self.pause_row.hide()
        elif key != 'overview':
            layout.addWidget(widgets.with_alpha(heading, alpha_surface))
        purpose_label = _PurposeLabel(purpose)
        purpose_label.setToolTip(purpose)
        purpose_label.setAccessibleDescription(purpose)
        self.page_subtitles[key] = purpose_label
        if key == 'overview':
            header = QWidget()
            header.setProperty('vernier', 'plain')
            title_row = QHBoxLayout(header)
            title_row.setContentsMargins(0, 0, 0, 0)
            title_row.setSpacing(12)
            title_row.addWidget(widgets.with_alpha(heading, alpha_surface))
            title_row.addWidget(purpose_label)
            title_row.addStretch()
            layout.addWidget(header)
        else:
            layout.addWidget(purpose_label)
            purpose_label.setVisible(bool(purpose))
        if key in ("crossing", "design", "mobile", "transfers", "audio", "computers"):
            profile = widgets.label("", "note", wrap=True)
            self.profile_indicators[key] = profile
            layout.addWidget(profile)
        if scope is not None and key != "crossing":
            # Retained for callers that inspect or retranslate scope labels; card right-headers
            # now carry scope on the page surface instead of a second subtitle paragraph.
            self.scope_labels[key] = widgets.label(scope, "note-quiet", wrap=True)
        scroll.setWidget(page)
        if not hasattr(self, "_responsive_pages"):
            self._responsive_pages = []
        self._responsive_pages.append((layout, purpose_label))
        return scroll, layout

    def _sidebar_select(self, key: str) -> None:
        if hasattr(self, "settings_filter"):
            self.settings_filter.forget_origins()
        self._select_page(key)

    @staticmethod
    def _add_close_footer(parent, margins):
        footer = QFrame()
        footer.setProperty("vernier", "commit")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(*margins)
        layout.setSpacing(12)
        note = widgets.label("", "note", wrap=True)
        layout.addWidget(note, 1)
        # Spare width stays to the right of the capped note, keeping it aligned with the page.
        layout.addStretch(0)
        footer.hide()
        parent.addWidget(footer)
        return note

    def _select_page(self, key: str) -> None:
        if (hasattr(self, "settings_filter") and self.settings_filter.query
                and not self.settings_filter._navigating):
            self.settings_filter.set_query("")
        requested = key
        key = pages_win.page_for_destination(key)
        arriving = self._page != key
        if arriving and hasattr(self, "same_undo") and self.same_undo.group is not None:
            self.same_undo.clear()
            self.same_undo_timer.stop()
            self._same_controls_seen = None
        index = self._page_indexes.get(key)
        if index is None:
            return
        if self._page is not None and self._page != key:
            self._collapse_page_sections(self.stack.currentWidget())
            if self._page == "mobile":
                self._close_phone_pairing()
            outgoing = self.features_page if self._page == "features" else self._page_ledgers.get(self._page)
            self._cancel_outgoing_capability_recorders(outgoing, None)
        self._page = key
        if hasattr(self, 'settings_filter'):
            self.settings_filter.page_changed(key)
        # The Overview footer shares its scroll range. Keep both footer widgets mounted so
        # changing pages does not reparent a polished widget and invalidate both layouts.
        footer_note = self._overview_footer_note if key == 'overview' else self._fixed_footer_note
        footer_changed = self.footer_note is not footer_note
        if footer_changed:
            self.footer_note.parentWidget().hide()
            self.footer_note = footer_note
        self._refresh_close_footer()
        if footer_changed:
            # Show the incoming page at the final viewport height after the footer changes.
            self._zoom_content.layout().activate()
        self.stack.setCurrentIndex(index)
        if arriving and key == "crossing":
            self.atlas_canvas.fit_map()
        response = None
        if hasattr(self, "sidebar") and hasattr(self, "status_heading"):
            response = self._refresh_response_time()
        current_scroll = self.stack.currentWidget()
        fit_after_footer = key == 'overview' and (arriving or footer_changed)
        if key in ('overview', 'computers'):
            self.overview_page.refresh(refit=key == 'overview' and not (fit_after_footer and current_scroll.isVisible()),
                                       response=response)
        if arriving and hasattr(current_scroll, "verticalScrollBar"):
            current_scroll.verticalScrollBar().setValue(0)
        ledger = self.features_page if key == "features" else self._page_ledgers.get(key)
        if ledger is not None:
            ledger.refresh_states()
        if key not in ("crossing", "design"):
            from list_rows import balance_switches
            balance_switches(current_scroll)
        self.sidebar.select("app" if key == "parity" else key)
        if fit_after_footer:
            # Fit with the updated footer and viewport before the returning page is used.
            self.footer_note.parentWidget().layout().activate()
            self._zoom_content.layout().activate()
            fit = current_scroll.column_fit
            QCoreApplication.sendPostedEvents(fit.column, QEvent.Type.LayoutRequest)
            fit.ensure_fit()
            # Scrollbar visibility follows range changes through a queued Qt connection.
            QCoreApplication.sendPostedEvents(current_scroll, QEvent.Type.MetaCall)
        else:
            QTimer.singleShot(0, self, self._align_grouped_footer)
        ledger = self.features_page if key == "features" else self._page_ledgers.get(key)
        if ledger is not None and key != "crossing":
            ledger.collapse_all()
        if key == "audio" and not arriving and hasattr(self, "audio_page"):
            self.audio_page.refresh()
        if key == "features" and requested != "features":
            if requested == "crossing":
                self.features_page.select("crossing-ways", reveal=False)
            else:
                source_keys = {"keyboard": "input-mode", "design": "crossing-design"}
                self.features_page.select(source_keys.get(requested, requested), reveal=False)
        elif requested != key:
            route_keys = {
                "beam": ("features", "beam"),
                "files": ("transfers", "file-sending"),
                "connection": ("computers", "connection"),
                "advanced": ("computers", "connection"),
                "diagnostics": ("computers", "connection"),
                "frame-rate": ("design", "frame-rate"),
            }
            route = route_keys.get(requested)
            if route is not None:
                target_page, capability = route
                target = self._page_ledgers.get(target_page)
                if target is not None:
                    target.select(capability, reveal=False)
        ledger = self.features_page if key == "features" else self._page_ledgers.get(key)
        if (ledger is not None and ledger._active_capability is None
                and (key != "mobile" or self._mobile_unlocked())):
            ledger.select(ledger._records[0][1].key, reveal=False)
        if key == "features":
            active = self.features_page._active_capability
            if active is None:
                self._set_inspector_source("", "features")
            else:
                self._feature_page_selected(active.key)
        else:
            ledger = self._page_ledgers.get(key)
            active = ledger._active_capability if ledger is not None else None
            if active is not None:
                if key == "crossing" and arriving:
                    # Leaving the page already cancelled its recorders. Restoring the active
                    # inspector on entry does not switch capabilities within its deck.
                    self._set_inspector_source(key, active.key)
                else:
                    self._ledger_page_selected(key, active.key)
            else:
                source = {"transfers": "files", "readiness": "overview",
                          "app": "app", "mobile": "mobile"}.get(key, key)
                self._set_inspector_source(source, key)
        if key == "mobile":
            self._refresh_mobile_connection_order(refresh_settings=False)
            if not self._mobile_unlocked():
                self._set_inspector_source("", "mobile-download")
        if requested != "keyboard":
            self.ignored_recorder.cancel()
        if requested != "crossing":
            self.trigger_recorder.cancel()
            self.crossing_ledger.cancel_recording()
        self._run_previews()
        # A link to a capability on the page already open is not an opening; it keeps what is unfolded.
        if requested in ('advanced', 'connection', 'diagnostics', 'frame-rate') and hasattr(self, 'reveal_settings_destination'):
            section = 'frame-rate' if requested == 'frame-rate' else 'connection'
            target = self.reveal_settings_destination(key, section, {})
            if target is not None and isinstance(current_scroll, QScrollArea):
                QTimer.singleShot(0, self, lambda: current_scroll.ensureWidgetVisible(target))
        if arriving:
            if (hasattr(self, "same_master_switch")
                    and getattr(self, "_same_controls_seen", None) is None):
                self._show_same()
            # Users with custom painted zones open straight inside the Advanced edges deck.
            if (key == "crossing" and requested == "crossing"
                    and profiles.opens_in_advanced_edges(self._profile_settings())):
                self.crossing_page.show_advanced_edges(True)

    def _collapse_page_sections(self, current=None) -> None:
        from feature_details import _Details

        current = current if current is not None else self.stack.currentWidget()
        audio = getattr(self, 'audio_page', None)
        if audio is not None and current.isAncestorOf(audio):
            audio.more.set_open(False)
        for disclosure in current.findChildren(_Details):
            if disclosure.toggle.isChecked():
                disclosure.toggle.setChecked(False)
        crossing = self.crossing_page
        if getattr(crossing, "showing_advanced_edges", False):
            crossing.show_advanced_edges(False)
        for button in (crossing.arrange_button,
                       crossing.other_ways_button, crossing.ways_help_button,
                       self.profile_archive_toggle):
            if button.isChecked():
                button.setChecked(False)
        for library in (self.glow_style_choice, self.switch_style_choice):
            if any(group.isExpanded() for group in library._groups):
                library.list.collapseAll()
        for machines in current.findChildren(machines_win.MachinesModule):
            if machines.isAncestorOf(machines.groups) and not machines.groups.isHidden():
                machines._toggle_groups()
        for row in current.findChildren(machines_win.PeerRow):
            if row.directions.isChecked():
                row.directions.setChecked(False)
        if not self.sheet.network_help.isHidden():
            self.sheet.network_help.hide()
            self.sheet.network_help_button.setAccessibleDescription(tr("Network setup help is closed"))

    def _select_feature_capability(self, capability: str) -> None:
        if capability in ("fullscreen-hold", "crossing-profile") and hasattr(self, "settings_filter"):
            self.settings_filter.navigate("crossing", {"fullscreen-hold": "protection", "crossing-profile": "profiles"}[capability])
            return
        crossing = self._page_ledgers.get("crossing")
        if crossing is not None and any(record[1].key == capability for record in crossing._records):
            self._select_page("crossing")
            if crossing._visible_keys is not None and capability not in crossing._visible_keys:
                self._toggle_crossing_extras()
            crossing.select(capability)
        else:
            self._select_page("features")
            self.features_page.select(capability)

    # -- Overview ---------------------------------------------------------------------------

    def _computers_page(self, layout, current) -> None:
        self.machines = machines_win.MachinesModule(
            self._set_peer_send, self._set_peer_allow, self._set_peer_in_use, self._set_peer_left_out,
            self._remove_peer, self._toggle_pairing_sheet,
            on_desktop_context=self._set_desktop_context if globals().get("OWN_PLATFORM") == "windows" else None,
            on_desk_power=self._set_desk_power,
            on_rename=self._rename_peer,
            on_cycle=self._set_shortcut_cycle,
            on_repair=self._re_pair,
            on_pair_nearby=self._start_nearby,
            on_connect=self._connect_computer,
            on_secure_input=self._open_secure_input,
            group_runtime=self.groups,
            peer_kind="computer",
            on_pin=self._set_peer_pin,
            on_screen_view=self.screen_view_feature.toggle,
            screen_view_info=lambda peer: (self.screen_view_feature.can_toggle(peer, peers=self._peer_entries),
                                          self.screen_view_feature.service.viewing(peer),
                                          self.screen_view_feature.caption(peer, peers=self._peer_entries)),
            on_send_input=(None if platform_parts.WAYLAND else
                           lambda ident: self._send_to_from_tray(protocol.read_id(ident))),
        )
        self.machines.groups.shown = self._shown
        self.machines.section_title = tr("Paired computers")
        layout.addWidget(self.machines)
        if not peerlist.desktops(self._peer_entries):
            self.single_machine_module = widgets.Module(tr("Use Beamer on this PC"), alpha="overview-use-on-this-pc")
            self.single_machine_module.body.addWidget(widgets.label(
                tr("Set resistance between this PC's own screens in Crossing. It works without pairing another computer."),
                "note", wrap=True,
            ))
            configure = QPushButton(tr("Set up own screens"))
            configure.setProperty("vernier", "small")
            configure.clicked.connect(lambda: self._select_feature_capability("own-screens"))
            self.single_machine_module.body.addWidget(configure, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(self.single_machine_module)
        self.machine_name_module = self._name_module(current)
        layout.addWidget(self.machine_name_module)
        self.sheet = machines_win.PairingSheet(
            self._show_code, self._cancel_code, self._pair_clicked, self._pick_machine,
            on_choose_nearby=self._choose_nearby,
            on_confirm_nearby=self._confirm_nearby,
            on_cancel_nearby=self._cancel_nearby,
            on_start_nearby=self._start_nearby,
            shown=self._shown,
            hide_addresses=self._hide_addresses,
            network_help_text=lambda: peerlist.network_pairing_help(
                self.pairing.tcp_port if self.pairing is not None else pairing.PAIRING_PORT, self._settings_port),
            on_close=self._toggle_pairing_sheet,
        )
        self.sheet.setVisible(False)
        layout.addWidget(self.sheet)
        layout.addStretch(1)
        self._computer_pairing_layout = self.machines.body

    def _overview_page(self, layout, current) -> None:
        self.link_module = self._link_module()
        layout.addWidget(self.link_module)
        self.input_module = self._input_module()
        layout.addWidget(self.input_module)
        self.same_module = self._same_module(current)
        layout.addWidget(self.same_module)
        self.permissions_module = None
        if pages_win.linux_permissions_visible(sys.platform, platform_parts.WAYLAND):
            self.permissions_module = self._permissions_module()
            layout.addWidget(self.permissions_module)
        self.secure_input_settings = None
        # The portable build has no installer, so Readiness says the service is not in it.
        if (self._setup_platform() == "windows" and feature_flags.SECURE_DESKTOP_SERVICE_ENABLED
                and not portable_runtime.enabled()):
            from secure_settings_ui import SecureInputSettings
            self.secure_input_settings = SecureInputSettings(
                self.config_path, lambda: app_config.load_settings(self.config_path))
            layout.addWidget(self.secure_input_settings)
        self.sign_in_module = self._sign_in_module()
        self._app_modules.append(self.sign_in_module)
        self.tray_module = self._tray_module(current)
        self._app_modules.append(self.tray_module)
        self.updates_module = self._updates_module(current)
        self._app_modules.append(self.updates_module)
        support = widgets.Module(tr("Support"), alpha="overview-support-report")
        support.body.addWidget(widgets.label(
            tr("Preview a safe report to save and attach to your feedback. Nothing is sent automatically."),
            "note", wrap=True))
        self.support_export_button = QPushButton(tr("Preview support report…"))
        self.support_export_button.clicked.connect(self.show_support_export)
        support.body.addWidget(self.support_export_button)
        self.support_module = support
        self._app_modules.append(support)
        self._refresh_peers()

    def _name_module(self, current: Config) -> QWidget:
        from app_settings import PropertyRow
        names_switch = self._same_module_switch("names")
        # As on the Mac: the card is titled, this computer's name and Rename lead, its facts are
        # fine print under the name, and the Same names switch is its own row after a rule.
        module = widgets.Module(tr("This computer" if sys.platform.startswith("linux") else "This PC"))
        module.eyebrow.hide()
        line = QHBoxLayout()
        self.own_name_label = widgets.label(self._own_display_name(current.name), "readout", wrap=True)
        self.own_name_label.setMinimumWidth(0)
        self.own_name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(self.own_name_label, 1)
        self.own_name_rename = widgets.ActionButton(tr("Rename"))
        self.own_name_rename.setProperty("vernier", "small")
        theme.keep_width_floor(self.own_name_rename, lambda: self.own_name_rename.sizeHint().width())
        self.own_name_rename.clicked.connect(self._begin_own_rename)
        line.addWidget(self.own_name_rename)
        module.body.addLayout(line)
        self.own_name_edit = machines_win.RenameEdit()
        self.own_name_edit.setAccessibleName(tr("This computer’s name"))
        self.own_name_edit.setMaxLength(protocol.MAX_NAME_CHARS)
        self.own_name_edit.setText(current.name)
        self.own_name_edit.saved.connect(self._save_own_rename)
        self.own_name_edit.cancelled.connect(self._cancel_own_rename)
        self.own_name_edit.setVisible(False)
        module.body.addWidget(self.own_name_edit)
        self.own_name_note = widgets.label("", "note-quiet", wrap=True)
        self.own_name_note.setVisible(False)
        module.body.addWidget(self.own_name_note)
        disk = widgets.detach_widget(self.machines.local_disk)
        disk.setProperty("vernier", "grouped-fine")
        module.body.addWidget(disk)
        module.body.addWidget(widgets.rule(vertical=False))
        self.names_setting_row = PropertyRow(settings_sync.NAMES_SWITCH, names_switch, self.same_markers['names'])
        module.body.addWidget(self.names_setting_row)
        return module

    def _begin_own_rename(self) -> None:
        self.own_name_edit.setEchoMode(
            QLineEdit.EchoMode.Password if self._hide_addresses() else QLineEdit.EchoMode.Normal)
        self.own_name_edit.setText(self._config.name)
        self.own_name_label.setVisible(False)
        self.own_name_rename.setVisible(False)
        self.own_name_edit.setVisible(True)
        self.own_name_note.setText(peerlist.rename_help(settings_sync.group_on(self._config, "names")))
        self.own_name_note.show()
        self.own_name_edit.setFocus()
        self.own_name_edit.selectAll()

    def _save_own_rename(self, text: str) -> None:
        label = text.strip()[:protocol.MAX_NAME_CHARS]
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError) as exc:
            LOGGER.exception("This PC's name could not be saved")
            self.footer_note.setText(tr("Could not save this PC's name: {error}").format(error=exc))
            self._cancel_own_rename()
            return
        before_names = settings_sync.names_from_settings(settings)
        settings["name"] = label
        settings["name_set_at"] = settings_sync.next_stamp(settings.get("name_set_at", 0), time.time())
        settings["name_by"] = settings["machine_id"]
        try:
            app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError) as exc:
            LOGGER.exception("This PC's name could not be saved")
            self.footer_note.setText(tr("Could not save this PC's name: {error}").format(error=exc))
            self._cancel_own_rename()
            return
        self._config = replace(self._config, name=label)
        self.own_name_label.setText(self._own_display_name(label))
        if settings_sync.group_on(self._config, "names"):
            self._offer_names_takeover(before_names, settings_sync.names_from_settings(settings))
            self._send_same()
        self._show_same()
        self._cancel_own_rename()

    def _cancel_own_rename(self) -> None:
        self.own_name_edit.setVisible(False)
        self.own_name_note.setVisible(False)
        self.own_name_label.setVisible(True)
        self.own_name_rename.setVisible(True)

    def _rename_peer(self, token: str, text: str) -> None:
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError) as exc:
            LOGGER.exception("A machine's name could not be saved")
            self.footer_note.setText(tr("Could not save the computer's name: {error}").format(error=exc))
            return
        before_names = settings_sync.names_from_settings(settings)
        entry = next((item for item in settings["peers"] if item.get("token") == token), None)
        if entry is None:
            return
        entry.update(settings_sync.rename_peer(entry, text, settings["machine_id"], time.time()))
        try:
            app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError) as exc:
            LOGGER.exception("A machine's name could not be saved")
            self.footer_note.setText(tr("Could not save the computer's name: {error}").format(error=exc))
            return
        self._refresh_peers()
        if settings_sync.group_on(self._config, "names"):
            self._offer_names_takeover(before_names, settings_sync.names_from_settings(settings))
            self._send_same()
            self._show_same()

    def _offer_names_takeover(self, before_names, after_names) -> None:
        config = self._config
        if config is None:
            return
        source_by, _set_at = settings_sync.group_source(
            {}, config.same_set_at, config.same_by, "names", before_names)
        state = settings_sync.group_state(True, config.same_groups, "names", source_by, config.machine_id)
        if settings_sync.taken_over({"names": state}, {"names": after_names},
                                    {"names": before_names}, ["names"]):
            self.same_undo.offer("names", {"names": before_names})
            self._sync_same_undo_timer()
            self._same_controls_seen = None

    def _permissions_module(self) -> QWidget:
        module = widgets.Module(tr("Linux permissions"))
        module.body.addWidget(widgets.label(
            tr("Beamer requests keyboard and pointer access when each Wayland session starts."), "note", wrap=True,
        ))
        self.permission_rows = {}
        for direction, (title, action) in pages_win.PERMISSION_ROWS.items():
            row = QVBoxLayout()
            line = QHBoxLayout()
            line.setSpacing(10)
            name = widgets.label(tr(title), "body", wrap=True)
            name.setMinimumWidth(0)
            line.addWidget(name, 1)
            status = widgets.label(tr("Not requested"), "note")
            # As wide as the longest status in this language, so a change of state never moves the button.
            theme.keep_width_floor(status, lambda status=status: max(
                status.fontMetrics().horizontalAdvance(tr(word))
                for word in pages_win.PERMISSION_STATUS_LABELS.values()))
            line.addWidget(status)
            retry = QPushButton(tr(action))
            retry.clicked.connect(lambda _checked=False, key=direction: self._ask_permission_again(key))
            row.addLayout(line)
            detail = widgets.label("", "note", wrap=True)
            detail.setVisible(False)
            row.addWidget(detail)
            row.addWidget(retry, alignment=Qt.AlignmentFlag.AlignRight)
            module.body.addLayout(row)
            self.permission_rows[direction] = (status, detail, retry)
            self._on_permission(direction, *self.permission_state.status(direction),
                                self.permission_state.can_ask_again(direction))
        return module

    def _on_permission(self, direction: str, status: str, detail: str, retryable: bool) -> None:
        if direction == "capture" and status == "ready" and getattr(self, "crossing_page", None) is not None:
            self._reflect_ways()
        card = getattr(self, "setup_permission_rows", {}).get(direction)
        if card is not None:
            card[0].setText(tr(pages_win.PERMISSION_STATUS_LABELS[status]))
            widgets.set_role(card[0], "note" if status == "ready" else "note-amber")
            card[1].setVisible(retryable)
            self._refresh_setup_card()
        rows = getattr(self, "permission_rows", {})
        if direction not in rows:
            return
        status_label, detail_label, retry = rows[direction]
        status_label.setText(tr(pages_win.PERMISSION_STATUS_LABELS[status]))
        detail_label.setText(detail)
        detail_label.setVisible(bool(detail))
        retry.setVisible(retryable)

    def _setup_platform(self) -> str:
        return "windows" if sys.platform == "win32" else "linux"

    def _setup_card(self) -> QWidget:
        """First-launch setup, above the ledger: one needed step at a time, each
        skippable. Each step's button does what its twin on the page below does."""
        card = widgets.Module(tr(pages_win.SETUP_TITLE))
        card.setProperty("grouped", "card")
        card.setObjectName("setup_card")
        self._setup_flow = first_setup.SetupFlow(
            self._setup_platform(), first_setup.SetupRecord(first_setup.record_path(self.config_path)))
        self._setup_view = None
        self.setup_count = widgets.label("", "note-quiet")
        card.body.addWidget(self.setup_count)
        self.setup_step_title = widgets.label("", "body", wrap=True)
        self.setup_step_title.setFont(theme.font(theme.TYPE["body"], 700))
        card.body.addWidget(self.setup_step_title)
        self.setup_step_text = widgets.label("", "note", wrap=True)
        card.body.addWidget(self.setup_step_text)

        def step_box(key):
            box = QWidget()
            box.setProperty("vernier", "plain")
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(8)
            card.body.addWidget(box)
            self.setup_steps[key] = box
            return box_layout

        def button_line(layout, *buttons):
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            for button in buttons:
                line.addWidget(button)
            line.addStretch(1)
            layout.addLayout(line)

        self.setup_steps = {}
        portal = step_box("portal")
        self.setup_permission_rows = {}
        if self.permission_state is not None and pages_win.linux_permissions_visible(sys.platform, platform_parts.WAYLAND):
            for direction, (title, _action) in pages_win.PERMISSION_ROWS.items():
                line = QHBoxLayout()
                line.setSpacing(10)
                name = widgets.label(tr(title), "body", wrap=True)
                name.setMinimumWidth(0)
                line.addWidget(name, 1)
                status = widgets.label(tr("Not requested"), "note")
                theme.keep_width_floor(status, lambda status=status: max(
                    status.fontMetrics().horizontalAdvance(tr(word))
                    for word in pages_win.PERMISSION_STATUS_LABELS.values()))
                line.addWidget(status)
                retry = QPushButton(tr("Ask again"))
                retry.clicked.connect(lambda _checked=False, key=direction: self._ask_permission_again(key))
                line.addWidget(retry)
                portal.addLayout(line)
                self.setup_permission_rows[direction] = (status, retry)
        firewall = step_box("firewall")
        self.setup_firewall_check = QPushButton(tr("Check again"))
        self.setup_firewall_check.clicked.connect(lambda: self._check_firewall())
        self.setup_network = QPushButton(tr("Open network settings"))
        self.setup_network.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("ms-settings:network-status")))
        button_line(firewall, self.setup_firewall_check, self.setup_network)
        admin = step_box("admin_windows")
        self.setup_admin = QPushButton(tr("Run Beamer as administrator…"))
        self.setup_admin.installEventFilter(self)
        self.setup_admin.setProperty("vernier", "primary")
        self.setup_admin.clicked.connect(lambda: self._set_admin_mode(True))
        self.setup_admin_later = QPushButton(tr("Not now"))
        self.setup_admin_later.clicked.connect(self._defer_admin_setup)
        button_line(admin, self.setup_admin, self.setup_admin_later)
        step_box("secure_desktop")
        pair = step_box("pair")
        self.setup_pair = QPushButton(tr("Pair a computer"))
        self.setup_pair.setProperty("vernier", "primary")
        self.setup_pair.clicked.connect(lambda: self._open_pairing_sheet())
        self.setup_nearby = QPushButton(tr("Pair nearby"))
        self.setup_nearby.clicked.connect(lambda: self._start_nearby())
        self.setup_pair_row = QWidget()
        self.setup_pair_row.setProperty("vernier", "plain")
        buttons = QHBoxLayout(self.setup_pair_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.setup_pair)
        buttons.addWidget(self.setup_nearby)
        buttons.addStretch(1)
        pair.addWidget(self.setup_pair_row)
        pair.addWidget(widgets.label(tr(pages_win.SETUP_CROSS), "note", wrap=True))
        card.body.addWidget(widgets.rule(vertical=False))
        self.setup_skip = QPushButton(tr(first_setup.SKIP))
        self.setup_skip.clicked.connect(self._skip_setup_step)
        self.setup_skip_all = QPushButton(tr(first_setup.SKIP_ALL))
        self.setup_skip_all.clicked.connect(self._skip_setup)
        self.setup_skip.setToolTip(tr(first_setup.SKIP_HELP))
        self.setup_skip_all.setToolTip(tr(first_setup.SKIP_ALL_HELP))
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self.setup_skip)
        footer.addWidget(self.setup_skip_all)
        footer.addStretch(1)
        card.body.addLayout(footer)
        card.body.addWidget(widgets.label(tr(first_setup.SKIP_HELP) + " " +
                                          tr(first_setup.SKIP_ALL_HELP), "note", wrap=True))
        for direction in self.setup_permission_rows:
            self._on_permission(direction, *self.permission_state.status(direction),
                                self.permission_state.can_ask_again(direction))
        return card

    def _setup_needs(self, paired: Optional[bool] = None) -> dict:
        """Which setup steps this computer still needs, from the checks its pages already run."""
        if paired is None:
            paired = any(isinstance(entry, dict) for entry in self._peer_entries)
        needs = {"pair": not paired}
        if self._setup_platform() == "linux":
            needs["portal"] = not self._grants_in()
            return needs
        needs["firewall"] = ((self._firewall_busy or self._firewall_tone in ("note-amber", "note-fault"))
                             and not portable_runtime.enabled())
        needs["admin_windows"] = self._admin_setup_needed()
        secure = getattr(self, "secure_input_settings", None)
        if secure is not None and feature_flags.SECURE_DESKTOP_SERVICE_ENABLED:
            status = secure.backend.status()
            needs["secure_desktop"] = not status.error and not status.installed
        return needs

    def _admin_setup_needed(self) -> bool:
        return (getattr(self, "_admin_mode_enabled", True) is False
                and not getattr(self, "_admin_reason", "unknown"))

    def _setup_open(self, paired: Optional[bool] = None) -> bool:
        flow = getattr(self, "_setup_flow", None)
        return flow is not None and flow.view(self._setup_needs(paired)) is not None

    def _defer_admin_setup(self) -> None:
        self._setup_flow.defer_admin()
        self._refresh_setup_card()

    def _skip_setup_step(self) -> None:
        if self._setup_view is not None:
            self._setup_flow.skip(self._setup_view.key)
        self._refresh_setup_card()

    def _skip_setup(self) -> None:
        self._setup_flow.skip_all(self._setup_needs())
        self._refresh_setup_card()

    def _run_setup_again(self) -> None:
        if self._page != "readiness":
            self._select_page("readiness")
        self._setup_flow.reopen()
        self._refresh_setup_card()
        done = self._setup_view is None
        self.setup_again_note.setText(tr(first_setup.NOTHING_LEFT) if done else "")
        self.setup_again_note.setVisible(done)
        if not done:
            # The card is the first thing on Readiness, where this button sits.
            self.stack.currentWidget().ensureWidgetVisible(self.setup_card, 0, 0)

    def _grants_in(self) -> bool:
        if self.permission_state is None or not getattr(self, "setup_permission_rows", None):
            return True
        return pages_win.grants_in({direction: self.permission_state.status(direction)[0]
                                    for direction in self.setup_permission_rows})

    def _refresh_setup_card(self) -> None:
        card = getattr(self, "setup_card", None)
        if card is None:
            return
        view = self._setup_flow.view(self._setup_needs())
        self._setup_view = view
        card.setVisible(view is not None)
        readiness = getattr(self, "_page_ledgers", {}).get("readiness")
        if readiness is not None:
            readiness.refresh_states()
        if view is None:
            return
        admin_step = view.key == first_setup.ADMIN_WINDOWS
        self.setup_skip.setText(tr("Don't show again") if admin_step else tr(first_setup.SKIP))
        self.setup_skip_all.setVisible(not admin_step)
        self.setup_count.setText(tr(first_setup.STEP_COUNT).format(number=view.number, total=view.total))
        self.setup_step_title.setText(tr(first_setup.TITLES[view.key]))
        if view.key == "firewall":
            text = self.firewall_note.text()
            self.setup_firewall_check.setEnabled(not self._firewall_busy)
            self.setup_network.setVisible(not self._firewall_busy
                                          and bool(getattr(self._firewall_status, "public_interfaces", ())))
        elif view.key == "admin_windows":
            text = self.admin_note.text()
            self.setup_admin.setEnabled(self.admin_switch.isEnabled())
        elif view.key == "secure_desktop":
            text = ""
        else:
            text = tr(first_setup.TEXTS[view.key]) if view.key in first_setup.TEXTS else ""
        self.setup_step_text.setText(text)
        self.setup_step_text.setVisible(bool(text))
        for key, box in self.setup_steps.items():
            box.setVisible(key == view.key)

    def _ask_permission_again(self, direction: str) -> None:
        try:
            self.permission_state.ask_again(direction)
        except Exception as exc:
            self.permission_state.report(direction, "unavailable", str(exc), retryable=True)

    def _tray_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Tray"))
        self.tray_switch = widgets.Switch(tr("Show in tray"))
        self.tray_switch.setFont(theme.font(theme.TYPE["body"]))
        self.tray_switch.setChecked(current.show_in_tray)
        self.tray_switch.setEnabled(self.tray_available)
        self.tray_switch.toggled.connect(self._set_show_in_tray)
        module.body.addWidget(self.tray_switch)
        self.tray_response_switch = widgets.Switch(tr("Show response time in tray"))
        self.tray_response_switch.setChecked(current.tray_response_time)
        self.tray_response_switch.setEnabled(self.tray_available)
        self.tray_response_counter.set_enabled(current.tray_response_time)
        self.sender.response_time_callback = self.tray_response_counter.request
        self.tray_response_switch.toggled.connect(self._set_tray_response_time)
        module.body.addWidget(self.tray_response_switch)
        self.tray_note = widgets.label(
            tr("With the tray hidden, closing Settings quits Beamer.")
            if self.tray_available else tr("This desktop has no tray. Closing Settings quits Beamer."),
            "note", wrap=True)
        module.body.addWidget(self.tray_note)
        return module

    def _find_late_tray(self) -> None:
        now = time.monotonic()
        if self.tray_available or not sys.platform.startswith("linux") or now < self._tray_check_at:
            return
        self._tray_check_at = now + LATE_TRAY_CHECK_SECONDS
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_available = True
        previous = self.tray
        previous.setContextMenu(None)
        self._attach_tray()
        previous.deleteLater()
        for switch in (self.tray_switch, self.tray_response_switch):
            switch.setEnabled(True)
        text = tr("With the tray hidden, closing Settings quits Beamer.")
        self.tray_note.setText(text)
        row = getattr(self, "app_setting_rows", {}).get("Show in tray")
        if row is not None:
            row.help.setText(text)
        self.tray.setVisible(self.tray_shown())
        self._refresh_close_footer()
        self._refresh_tray_state()

    def _set_show_in_tray(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.show_in_tray = bool(enabled)
        self._persist()
        self.tray.setVisible(self.tray_shown())
        self._refresh_close_footer()

    def _set_tray_response_time(self, enabled: bool) -> None:
        if self._config is None:
            try:
                app_config.set_own(self.config_path, tray_response_time=bool(enabled))
            except (ConfigError, OSError):
                LOGGER.exception("Response time in tray could not be saved")
                with QSignalBlocker(self.tray_response_switch):
                    self.tray_response_switch.setChecked(self.tray_response_counter.enabled)
                return
        else:
            previous = self._config.tray_response_time
            self._config.tray_response_time = bool(enabled)
            if not self._persist():
                self._config.tray_response_time = previous
                with QSignalBlocker(self.tray_response_switch):
                    self.tray_response_switch.setChecked(previous)
                return
        self.tray_response_counter.set_enabled(enabled)
        self._refresh_tray_state()

    def _updates_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Updates"))
        self.updates_switch = widgets.Switch(tr("Automatically check for updates"))
        self.updates_switch.setFont(theme.font(theme.TYPE["body"]))
        self.updates_switch.setChecked(current.check_updates)
        self.updates_switch.toggled.connect(self._set_check_updates)
        module.body.addWidget(self.updates_switch)
        module.body.addWidget(widgets.label(
            tr("Checks GitHub at startup and once a day. Choose Update to download, verify and install, then restart Beamer."
               if sys.platform == "win32" and getattr(sys, "frozen", False) and not portable_runtime.enabled()
               else "Checks GitHub at startup and once a day. Updates are downloaded and installed by you."),
            "note",
            wrap=True,
        ))
        self.check_updates_button = QPushButton(tr("Check for updates"))
        self.check_updates_button.clicked.connect(self.check_for_updates)
        module.body.addWidget(self.check_updates_button)
        from app_settings import UpdateStatus
        self.update_status = UpdateStatus()
        module.body.addWidget(self.update_status)
        self.update_button = QPushButton(tr("Download"))
        self.update_button.setProperty("vernier", "primary")
        self.update_button.clicked.connect(self.download_update)
        self.update_button.setVisible(False)
        module.body.addWidget(self.update_button)
        self.update_page_notes = QPushButton(tr("What's new"))
        self.update_page_notes.clicked.connect(self.open_update)
        self.update_page_notes.setVisible(False)
        module.body.addWidget(self.update_page_notes)
        return module

    def _set_check_updates(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.check_updates = bool(enabled)
        self._persist()
        if enabled:
            self.update_checker.check_now()
        else:
            self._on_update(None)

    def check_for_updates(self) -> None:
        self._on_update_check("checking", None)
        self.update_checker.check_now(manual=True)

    def _on_update_check(self, state, found) -> None:
        self.check_updates_button.setEnabled(state != "checking")
        text = {"checking": tr("Checking for updates…"),
                "current": tr("Beamer is up to date."),
                "available": tr("Update available."),
                "failed": tr("Could not check for updates. Check your connection and try again.")}[state]
        self.update_status.setText(text)
        if state in ("available", "current"):
            self._failed_update = None
            self._on_update(found, manual=True)
            if state == "current":
                self.update_status.setText(text)

    def _on_update(self, found, manual=False) -> None:
        """A core Release or None; on the GUI thread."""
        if self._config is None or (not manual and not self._config.check_updates):
            found = None
        self._manual_update = manual
        self._update = found
        self.update_status.setText(tr("Beamer {version} is available.").format(version=found[0]) if found else "")
        if found and portal.sandboxed():
            self.update_status.setText(self.update_status.text() + " " + tr(
                "Update through your software store, or download the Flatpak from the release page and open it."))
        elif found and portable_runtime.enabled() and not self.update_checker.download_url:
            self.update_status.setText(self.update_status.text() + " " + tr(
                "No portable download is available for this release. See What's new."))
        if found and found[0] == getattr(self, "_failed_update", None):
            self.update_status.setText(update_runtime.status_text("failed"))
        self.update_page_notes.setVisible(found is not None)
        self.update_button.setText(tr("Download Beamer {version}").format(version=found[0]) if found else tr("Download"))
        if found and sys.platform == "win32" and getattr(sys, "frozen", False) and not portable_runtime.enabled():
            self.update_button.setText(tr("Update Beamer {version}").format(version=found[0]))
        if portable_runtime.enabled() and found:
            self.update_button.setText(tr("Download portable zip"))
        if found:
            if portal.sandboxed():
                caption = tr("Open release page")
            elif portable_runtime.enabled():
                caption = tr("Download portable zip")
            elif sys.platform == "win32" and getattr(sys, "frozen", False):
                caption = tr("Update Beamer {version}").format(version=found[0])
            else:
                caption = tr("Open Beamer {version} downloads").format(version=found[0])
            self.update_action.setText(caption)
        can_download = found is not None and not portal.sandboxed() and (
            not portable_runtime.enabled() or bool(self.update_checker.download_url))
        motion.set_shown(self.update_button, can_download)
        self.update_action.setVisible(found is not None and (portal.sandboxed() or can_download))
        self._refresh_update_notice()

    def show_failed_update(self, version) -> None:
        found = updates.newer_release(VERSION, {"tag_name": version})
        if found is None or self._config is None:
            return
        self._failed_update = found.version
        self._on_update(found, manual=True)
        self.show_window(page="app")

    def _refresh_update_notice(self) -> None:
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            LOGGER.exception("Update notice settings could not be read")
            found = None
        else:
            found = updates.visible_notice(self._update, self._config is not None and self._config.check_updates,
                                           settings.get("dismissed_update_version", ""),
                                           requested=getattr(self, "_manual_update", False))
        failed = self._update is not None and self._update[0] == getattr(self, "_failed_update", None)
        if failed:
            found = self._update
        self.header_action.setText(tr("Beamer {version} is available…").format(version=found[0])
                                   if found else tr("Beamer {version}").format(version=VERSION))
        self.header_action.setVisible(bool(found))
        self.header_action.setEnabled(bool(found) and not portal.sandboxed())
        if found:
            text = tr("Beamer {version} is available.").format(version=found[0])
            if portal.sandboxed():
                text += " " + tr("Update through your software store, or download the Flatpak from the release page and open it.")
            elif portable_runtime.enabled() and not self.update_checker.download_url:
                text += " " + tr("No portable download is available for this release. See What's new.")
            if failed:
                text = update_runtime.status_text("failed")
            self.update_notice_text.setText(text)
        self.update_notice.setVisible(bool(found))

    def _dismiss_update(self) -> None:
        if not self._update:
            return
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                settings["dismissed_update_version"] = self._update[0]
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Update dismissal could not be saved")
            return
        self._manual_update = False
        self._failed_update = None
        self._refresh_update_notice()

    def open_update(self) -> None:
        if self._update:
            QDesktopServices.openUrl(QUrl(self._update[1]))

    def download_update(self) -> None:
        if portal.sandboxed():
            return
        if portable_runtime.enabled():
            if self._update and self.update_checker.download_url:
                QDesktopServices.openUrl(QUrl(self.update_checker.download_url))
        elif sys.platform != "win32" or not getattr(sys, "frozen", False) or not self._update:
            self.open_update()
        else:
            current = getattr(self, "_update_install_job", None)
            if current is not None and current.running:
                return
            if secure_settings.update_ends_approvals() and not self._confirm_approvals_end(tr(secure_settings.APPROVE_AGAIN)):
                return
            self._failed_update = None
            self._refresh_update_notice()
            self._update_install_job = update_runtime.InstallJob(self._update[0], "win32",
                prepare=lambda asset: update_install_module.prepare_update(asset.path, asset.version,
                    asset.sha256, sys.executable, running_version=VERSION),
                dispatch=self.bridge.update_install_callback.emit,
                changed=self._show_update_install, quit=self.quit)
            self._update_install_job.start()

    def _confirm_approvals_end(self, text) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("Beamer"))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        go_on = box.addButton(tr("Get update"), QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        try:
            box.exec()
            return box.clickedButton() is go_on
        finally:
            box.deleteLater()

    def _show_update_install(self, state):
        self.update_status.setText(update_runtime.status_text(state))
        self.update_button.setEnabled(state == "failed")
        self.update_action.setEnabled(state == "failed")
        if state == "failed" and self._update:
            self._failed_update = self._update[0]
            self._refresh_update_notice()

    def open_log_folder(self) -> None:
        folder = LOG_PATH.parent if LOG_PATH is not None else default_config_path().parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _diagnostic_export(self, include_diagnostics=False):
        # Linux's kernel suffix can contain a host/build label; only the numeric release belongs here.
        os_version = platform.release().split("-")[0]
        if sys.platform == "win32":
            os_version = platform.win32_ver()[1]
        with self._status_lock:
            return self._diagnostics.export(
                platform="linux" if sys.platform.startswith("linux") else "windows",
                app_version=VERSION, app_build=packaged_build(), os_version=os_version,
                wire_version=protocol.LINK_VERSION,
                feature="connection", last_connection_outcome=self._diagnostic_outcome,
                include_diagnostics=include_diagnostics)

    def _record_diagnostic_connection(self):
        # Incoming and outgoing links are independent; either one can keep this desktop connected.
        state = ("connected" if self._status is ServerState.CONNECTED or self._diagnostic_sending
                 else "unknown" if self._status is ServerState.ERROR else "disconnected")
        if state == self._diagnostic_connection:
            return
        self._diagnostics.record(
            code="connection_transition", feature="connection",
            from_state=self._diagnostic_connection, to_state=state,
            error="unknown" if state == "unknown" else "none")
        self._diagnostic_connection = state
        self._diagnostic_outcome = "failed" if state == "unknown" else state

    def show_support_export(self) -> None:
        dialog = SupportExportDialog(self._diagnostic_export(True), self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _link_module(self) -> QWidget:
        module = widgets.Module(tr("Link"))
        heading_row = QHBoxLayout()
        heading_row.setSpacing(10)
        self.led = widgets.Led()
        heading_row.addWidget(self.led, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_heading = widgets.label("", "heading", wrap=True)
        self.status_heading.setProperty('hide_empty_note', True)
        self.status_heading.hide()
        self.status_heading.setFont(theme.font(theme.HEADING, 700))
        heading_row.addWidget(self.status_heading, 1)
        module.body.addLayout(heading_row)
        self.status_detail = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.status_detail)
        where_row = QHBoxLayout()
        where_row.setSpacing(6)
        where_row.addWidget(widgets.label(tr("Input:"), "note"))
        self.location_readout = widgets.label("", "readout", wrap=True)
        self.location_readout.setProperty('hide_empty_note', True)
        self.location_readout.hide()
        where_row.addWidget(self.location_readout, 1)
        module.body.addLayout(where_row)
        # Shown only while there is a figure: the trip is measured while input is on the Mac.
        self.round_trip_row = QWidget()
        self.round_trip_row.setProperty("vernier", "plain")
        trip_row = QHBoxLayout(self.round_trip_row)
        trip_row.setContentsMargins(0, 0, 0, 0)
        trip_row.setSpacing(6)
        trip_row.addWidget(widgets.label(tr("Delay:"), "note"))
        self.round_trip_readout = widgets.label("", "readout", wrap=True)
        trip_row.addWidget(self.round_trip_readout, 1)
        self.round_trip_row.setVisible(False)
        return module

    def _input_module(self) -> QWidget:
        """The everyday buttons: send input across without the shortcut or an edge, and hold the
        edges for a while."""
        module = widgets.Module(tr("Keyboard and mouse"))
        self.redirect_button = widgets.ElidingActionButton(tr("Send input"))
        self.redirect_button.setProperty("vernier", "primary")
        self.redirect_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.redirect_button.clicked.connect(self.toggle_redirect)
        module.body.addWidget(self.redirect_button)
        # Why the button above is dimmed, while it is.
        self.redirect_note = widgets.label(tr("Switch on This PC drives it for a computer above to send input from here."),
                                           "note", wrap=True)
        self.redirect_note.setVisible(False)
        module.body.addWidget(self.redirect_note)
        self.wayland_send_note = widgets.label(
            tr("On Wayland the desktop lets input go to another computer only when the pointer pushes through an "
            "edge, so this button cannot send it."), "note", wrap=True)
        self.wayland_send_note.setVisible(False)
        module.body.addWidget(self.wayland_send_note)
        self.send_hint = widgets.label("", "note", wrap=True)
        self.send_hint.setVisible(False)
        module.body.addWidget(self.send_hint)
        self.crossing_state = widgets.label("", "note", wrap=True)
        self.pause_row = self._row(self.crossing_state)
        module.body.addWidget(self.pause_row)
        self.wayland_crossing_note = widgets.label(
            tr("On Wayland Beamer cannot see a full-screen app, or a mouse button held before the pointer reaches an "
            "edge, so the edges are never held for one and a drag can cross."), "note", wrap=True)
        module.body.addWidget(self.wayland_crossing_note)
        if sys.platform == "win32":
            self._admin_control(module)
        self.wayland_crossing_note.setVisible(platform_parts.WAYLAND)
        return module

    def _pointer_feature_modules(self, current):
        self.fullscreen_hold_module = widgets.Module(tr("Full-screen crossing"))
        self.hold_switch = widgets.Switch(tr("Hold this computer’s edges while an app is full screen"))
        self.hold_switch.setChecked(current.hold_full_screen)
        self.hold_switch.toggled.connect(self._set_hold_full_screen)
        self.fullscreen_hold_module.body.addWidget(self.hold_switch)
        self.fullscreen_hold_note = widgets.label(
            tr("When on, a full-screen app here stops pointer crossings, including from another computer. Shortcuts and jump keys still work."),
            "small", wrap=True)
        self.fullscreen_hold_module.body.addWidget(self.fullscreen_hold_note)
        self.crossing_modifier_choice = None
        if feature_flags.MODIFIER_CROSSING_ENABLED and not platform_parts.WAYLAND:
            self.crossing_modifier_choice = widgets.Choice(
                (("", tr("Off")), ("shift", tr("Shift")), ("ctrl", tr("Control")),
                 ("alt", tr("Alt")), ("cmd", tr("Win"))), columns=3,
                current=current.crossing_modifier, on_change=self._set_crossing_modifier)
            self.crossing_modifier_choice.set_names(tr("Hold a modifier to cross"))
            self.crossing_modifier_label = widgets.label(tr("Hold a modifier to cross"), "key", wrap=True)
            self.fullscreen_hold_module.body.addWidget(self.crossing_modifier_label)
            self.fullscreen_hold_module.body.addWidget(self.crossing_modifier_choice.view)
            self.crossing_modifier_note = widgets.label(
                tr("Only pointer departures require this key. Shortcuts and returning home still work."), "note", wrap=True)
            self.fullscreen_hold_module.body.addWidget(self.crossing_modifier_note)
        self.idle_pointer_module = widgets.Module(tr("Hide the idle pointer"))
        self.pointer_switch = widgets.Switch(tr("Hide this pointer when idle"))
        self.pointer_switch.setChecked(current.hide_idle_pointer)
        self.pointer_switch.toggled.connect(self._set_hide_idle_pointer)
        self.idle_pointer_module.body.addWidget(self.pointer_switch)
        self.pointer_switch.setVisible(not platform_parts.WAYLAND)
        pointer_note = widgets.label(
            tr("This computer’s pointer hides while it drives another computer, and after remote control stops, until its own mouse moves."),
            "note", wrap=True)
        self.idle_pointer_module.body.addWidget(pointer_note)
        pointer_note.setVisible(not platform_parts.WAYLAND)
        wayland_note = widgets.label(
            tr("On Wayland your desktop controls pointer hiding while this PC drives another computer. "
               "Beamer cannot hide the pointer after another computer stops driving this PC."), "note", wrap=True)
        self.idle_pointer_module.body.addWidget(wayland_note)
        wayland_note.setVisible(platform_parts.WAYLAND)

    def _set_crossing_modifier(self, value: str) -> None:
        if self._config is None:
            return
        self._config.crossing_modifier = value
        self._persist()
        self.sender.update_config(self._config)

    def _admin_control(self, module) -> None:
        self.admin_switch = widgets.Switch(tr("Run Beamer as administrator"))
        self.admin_switch.setFont(theme.font(theme.TYPE["body"]))
        self.admin_switch.toggled.connect(self._set_admin_mode)
        module.body.addWidget(self.admin_switch)
        self.admin_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.admin_note)
        self.admin_restart = QPushButton(tr("Restart with admin"))
        self.admin_restart.clicked.connect(lambda: self._set_admin_mode(True, restart=True))
        module.body.addWidget(self.admin_restart)
        module.body.addWidget(widgets.label(
            tr("Use Windows permission prompts locally."), "note", wrap=True))
        self._refresh_admin_mode()

    def _refresh_admin_mode(self) -> None:
        import admin_mode
        self._admin_once = False
        elevated_session = False
        try:
            self._admin_mode_enabled = admin_mode.enabled()
            reason = admin_mode.unavailable_reason()
            self._admin_once = not reason and admin_mode.session_only()
            elevated_session = bool(reason) and admin_mode.running_as_another_administrator()
        except Exception:
            self._admin_mode_enabled = False
            reason = tr("Beamer could not read this PC's administrator setting. Restart Beamer to try again.")
        self._admin_limited = (bool(getattr(sys, "frozen", False))
                               and not platform_parts.firewall.is_elevated())
        self.admin_restart.setVisible(self._admin_limited and not reason)
        self.admin_restart.setEnabled(not reason)
        self.admin_switch.blockSignals(True)
        self.admin_switch.setChecked(elevated_session or (self._admin_mode_enabled and not reason))
        self.admin_switch.blockSignals(False)
        self.admin_switch.setEnabled(not reason)
        if reason and self._admin_mode_enabled:
            reason = f"{tr('The saved setting is on.')} {reason}"
        if elevated_session:
            self.admin_note.setText(tr(
                "Beamer is running as administrator for this session. Quit and reopen Beamer to return to your account."))
        elif self._admin_once:
            self.admin_note.setText(tr(
                "Windows will ask for administrator credentials. Beamer will restart for this session with the administrator’s settings. You may need to pair again."))
        else:
            self.admin_note.setText(reason or tr(
                "Lets Beamer control administrator windows. Changing this restarts Beamer and may require Windows approval."))
        self._admin_reason = reason
        if self._admin_limited:
            detail = self.admin_note.text() if reason or self._admin_once else ""
            self.admin_note.setText((self._admin_warning() + " " + detail).strip())
        self._refresh_setup_card()

    def _admin_warning(self) -> str:
        message = tr("Beamer started without admin rights. Windows blocks control of admin windows, so input can stop.")
        if self._admin_reason:
            return message
        return message + " " + tr("In Readiness, choose Restart with admin.")

    def _admin_notice(self, message: str) -> None:
        self._on_alert(tr("Beamer"), message)
        self._notice_page = "readiness"

    def _set_admin_mode(self, enabled: bool, *, restart=False) -> None:
        import admin_mode
        self.admin_switch.blockSignals(True)
        self.admin_switch.setChecked(self._admin_mode_enabled)
        self.admin_switch.blockSignals(False)
        self.admin_switch.setEnabled(False)
        self.admin_restart.setEnabled(False)
        self.admin_note.setText(tr("Waiting for Windows permission…"))
        # The setup card's Turn on follows the switch, so a second press cannot ask twice.
        self._refresh_setup_card()

        def work():
            result = None
            try:
                if restart and admin_mode.enabled():
                    started = admin_mode.relaunch_if_required(self.config_path, hidden=False)
                else:
                    started = admin_mode.change(enabled, config_path=self.config_path)
                if not started:
                    result = False
            except Exception as exc:
                LOGGER.exception("Could not change administrator mode")
                result = exc
            self.bridge.admin_changed.emit(result)

        threading.Thread(target=work, name="Beamer-administrator", daemon=True).start()

    def _on_admin_mode_changed(self, error) -> None:
        if error is False:
            self._refresh_admin_mode()
            return
        if error is None:
            quit_reason.record("admin-switch")
            self.quit()
            return
        self.admin_switch.blockSignals(True)
        self.admin_switch.setChecked(self._admin_mode_enabled)
        self.admin_switch.blockSignals(False)
        self.admin_switch.setEnabled(not self._admin_reason)
        self.admin_restart.setEnabled(not self._admin_reason)
        message = str(error)
        if self._admin_limited:
            message = f"{message} {self._admin_warning()}"
            self._admin_notice(message)
        self.admin_note.setText(message)
        self._refresh_setup_card()

    def _redirect_text(self) -> str:
        """Names the machine the button sends input to, which is the one the shortcut would pick."""
        target = self.sender.shortcut_target()
        if target is not None and target in self._labels_by_id:
            return tr("Send input to {name}").format(name=self._labels_by_id[target])
        sendable = [entry for entry in peerlist.desktops(self._peer_entries)
                    if entry.get("in_use", True) is True and entry.get("send")]
        # The entry migrated from 1.4.x has no id to pick it by until its first link.
        return tr("Send input to {name}").format(name=self._shown(peerlist.labels(self._peer_entries)[sendable[0]['token']])) if len(sendable) == 1 else tr("Send input")

    def toggle_redirect(self) -> None:
        self.sender.toggle()

    def _can_send(self) -> bool:
        """Whether the Send button and the tray can move input now. On Wayland they can only
        bring it back because the desktop does not start capture for an app's button."""
        if self._config is None or not self._any_send():
            return False
        return not platform_parts.WAYLAND or self.sender.redirecting

    def toggle_pause(self) -> None:
        self.sender.toggle_pause()
        self._refresh_tray_state()
        self._refresh_pause_controls()
        self._refresh_window()

    def _refresh_pause_controls(self) -> None:
        if not hasattr(self, "pause_action"):
            return
        text = tr("Resume crossing" if self.sender.crossing_paused else "Pause crossing")
        if self.pause_action.text() != text:
            self.pause_action.setText(text)
        if (self.isVisible() and not self.isMinimized() and hasattr(self, "pause_button")
                and self.pause_button.text() != text):
            self.pause_button.setText(text)
            widgets.set_role(self.pause_button, "primary" if self.sender.crossing_paused else "")

    def _refresh_redirect_controls(self) -> None:
        if not hasattr(self, "redirect_action"):
            return
        text = tr("Bring input back") if self.sender.redirecting else self._redirect_text()
        window_active = self.isVisible() and not self.isMinimized()
        if (window_active and hasattr(self, "redirect_button")
                and self.redirect_button.full_text != text):
            self.redirect_button.set_full_text(text)
        if window_active and hasattr(self, "redirect_button"):
            self.redirect_button.setEnabled(self._can_send())

    def _watch_settings_file(self) -> None:
        for config in (self.config_path, app_config.legacy_config_path(self.config_path)):
            path = str(config)
            if config.is_file() and path not in self.settings_watcher.files():
                self.settings_watcher.addPath(path)

    def _refresh_settings_from_disk(self, *_args) -> None:
        app_config.settings_changed()
        if self._closing:
            return
        self._watch_settings_file()
        try:
            saved = self._window_settings(force=not _args, check_disk=True)
        except (ConfigError, OSError):
            self._sync_mobile_services()
            return
        if not self._window_settings_stale:
            # This read is the one _show_same would otherwise repeat on the next tick.
            self._same_settings_signature = self._window_settings_version
        if (_args and not self._window_settings_stale
                and saved is getattr(self, "_tick_settings", None)
                and not self._settings_ui_dirty and not self._display_ui_dirty):
            return
        self._sync_mobile_services()
        if saved is not getattr(self, "_tick_settings", None):
            self._tick_settings = saved
            if self.isVisible() and not self.isMinimized():
                self._refresh_peers()
                self._show_same()
                self._settings_ui_dirty = False
            else:
                self._refresh_peers(refresh_ui=False)
                self._settings_ui_dirty = True
            self._refresh_tray_directions()
            self._refresh_tray_machines()
        elif self._settings_ui_dirty and self.isVisible() and not self.isMinimized():
            self._pull_peer_fields()
            if hasattr(self, "own_name_label"):
                self.own_name_label.setText(self._own_display_name(self._config.name))
            self._refresh_peers()
            if hasattr(self, "local_actions_module"):
                self.local_actions_module.refresh_peers()
            self._settings_ui_dirty = False
        if self._display_ui_dirty and self.isVisible() and not self.isMinimized():
            if hasattr(self, "local_actions_module"):
                self.local_actions_module.refresh_displays()
            self._display_ui_dirty = False
        self._refresh_pause_controls()
        self._refresh_redirect_controls()
        self._reconcile_displays()
        self._request_window_refresh()

    def _crossing_state_args(self) -> tuple:
        entries = peerlist.desktops(self._peer_entries)
        return (
            bool(entries), any(entry.get("host") for entry in entries), self._any_send(),
            bool(self.sender.peers_up()), bool(self._ways_in()),
            self.sender.crossing_paused, self.sender.full_screen_app, self._machines_name(),
        )

    def _machines_name(self) -> str:
        entries = peerlist.desktops(self._peer_entries)
        return self._shown(peerlist.labels(entries)[entries[0]["token"]]) if len(entries) == 1 else tr("your computers")

    def _crossing_state_sentence(self) -> str:
        return pages_win.crossing_state_sentence(*self._crossing_state_args())

    def _sync_mobile_services(self):
        try:
            with app_config.SETTINGS_LOCK:
                enabled = mobile_access.paired(app_config.load_settings(self.config_path))
            self._mobile_services_retry = False
        except (ConfigError, OSError, ValueError):
            enabled = False
            self._mobile_services_retry = True
        if enabled:
            if self.desktop_context is None and OWN_PLATFORM == "windows" and _NATIVE_PLATFORM == "win32":
                from desktop_context_win import DesktopContextAdapter
                self.desktop_context = DesktopContextFeed(self.server, DesktopContextAdapter())
                self.desktop_context.start()
            if self.file_drag is not None and self.phone_zone is None:
                from phone_zone_qt import PhoneZoneQt
                self.phone_zone = PhoneZoneQt(self)
                self.file_drag.phone_zone = self.phone_zone
                self.file_drag.wake()
        else:
            if self.desktop_context is not None:
                self.desktop_context.stop()
                self.desktop_context = None
            if self.phone_zone is not None:
                self.phone_zone.close()
                # Its drop target and chooser are parented to this window, not to the zone, so they
                # go with it here; otherwise each unpair left a hidden widget holding a deleted zone.
                for widget in (self.phone_zone.target, self.phone_zone.chooser):
                    if widget is not None:
                        widget.deleteLater()
                self.phone_zone.deleteLater()
                self.phone_zone = None
                if self.file_drag is not None:
                    self.file_drag.phone_zone = None

    @Slot()
    def _follow_session(self) -> None:
        front = self.session_front()
        if self._closing or front == self._session_in_front:
            return
        self._session_in_front = front
        steps = [self._listen] if front else [
            self.server.session_left, self.sender.stop,
            self.pairing.stop if self.pairing is not None else lambda: None]
        for step in steps:
            try:
                step()
            except Exception:
                LOGGER.exception("Could not finish following a change of sign-in session")

    def _check_full_screen(self) -> None:
        """Read desktop full-screen state for the independent local and peer edge holds."""
        self._follow_session()
        self._find_late_tray()
        watcher = getattr(self, "settings_watcher", None)
        if (getattr(self, "_mobile_services_retry", False) or watcher is None
                or (str(self.config_path) not in watcher.files()
                    and str(self.config_path.parent) not in watcher.directories())):
            self._sync_mobile_services()
        self._sync_window_activity()
        self._tick_pinned_portal()
        previous = (self.sender.full_screen_app, getattr(self.sender, "excluded_crossing_app", None))

        if feature_flags.VM_DISPLAY_ENABLED:
            self.sender.check_display_peer_viewers()
            if (self._settings_window_active() and hasattr(self, "display_peer_module")
                    and self.display_peer_module.isVisible()):
                self.display_peer_module.refresh()
        if self._config is None:
            self.sender.full_screen_app = None
            self.sender.set_local_full_screen(False)
            self._refresh_tray_state()
            return
        refresh_fg = getattr(self.sender, "refresh_foreground_app", None)
        if callable(refresh_fg):
            refresh_fg()
        local_supported = _NATIVE_PLATFORM == "win32" or (
            _NATIVE_PLATFORM.startswith("linux") and not platform_parts.WAYLAND
        )
        if self._config is None or (not self._config.hold_full_screen and not (
            self._config.own_screens_hold_full_screen and local_supported
        )):
            self.sender.full_screen_app = None
            self.sender.set_local_full_screen(False)
        else:
            try:
                if _NATIVE_PLATFORM == "win32":
                    full_screen = desktop_win.full_screen_app()
                elif _NATIVE_PLATFORM.startswith("linux") and not platform_parts.WAYLAND:
                    full_screen = platform_parts.desktop.full_screen_app()
                else:
                    full_screen = None
                self.sender.full_screen_app = full_screen
                self.sender.set_local_full_screen(full_screen is not None)
            except Exception:
                self.sender.full_screen_app = None
                self.sender.set_local_full_screen(False)
                LOGGER.exception("Could not tell whether an app is full screen")
        self._refresh_crossing_exclusion_status()
        self._refresh_tray_state()
        if (self.sender.full_screen_app, getattr(self.sender, "excluded_crossing_app", None)) != previous:
            self._request_window_refresh()

    def _refresh_crossing_exclusion_status(self):
        status = getattr(self, "crossing_exclusions_status", None)
        if status is not None:
            name = getattr(self.sender, "excluded_crossing_app", None)
            status.setText(crossing_gate.app_pause_status(name))
            status.setVisible(name is not None)

    def _on_input_blocked(self, blocker, kind: str) -> None:
        if self._closing:
            return
        # Queued from the link thread: a stalled GUI thread can deliver it after the window closed.
        if not blocked_input.still_blocking(blocker, kind):
            return
        if self.server.owner is not None and self._block_release.release(blocker, kind):
            return
        platform_parts.injector.notify_input_problem(blocker)
        sent = self.blocked_input.blocked(blocker, kind)
        if sent:
            self._blocked_crossings = True
            self._foreground_timer.start()
        if sent and kind == "admin":
            if self._admin_limited:
                self._admin_notice(self._admin_warning())
            elif self._admin_setup_needed():
                self._show_admin_input_offer()

    def _on_crossing_blocked(self, peer) -> None:
        if self._closing or not hasattr(self, "_foreground_timer"):
            return
        self._blocked_crossings = True
        self._foreground_watch.reset()
        self._foreground_timer.start()
        found = self._foreground_watch.check()
        if found is None:
            return
        if self._block_release.release(*found):
            self._foreground_watch.reset()
            self._blocked_crossings = False
            self.blocked_input.cleared(self.server.input_unblocked())
            return
        self.blocked_input.refused(peer, *found)

    def _offer_admin_on_launch(self, release: str) -> None:
        if self._closing or self._setup_platform() != "windows":
            return
        if self._admin_limited:
            self._admin_notice(self._admin_warning())
        if not self._admin_setup_needed():
            return
        record = self._setup_flow.record
        if record.admin_prompt_disabled or record.admin_prompt_release == release:
            return
        if platform_parts.firewall.is_elevated():
            return
        self._show_admin_input_offer(startup_release=release)

    def _show_admin_input_offer(self, *, startup_release: str = "") -> None:
        if getattr(self, "_admin_input_offer", None) is not None or not self.admin_switch.isEnabled():
            return
        offer = QMessageBox(self)
        offer.setWindowTitle(tr("Beamer"))
        remember = None
        if startup_release:
            offer.setText(tr("Run Beamer as administrator"))
            offer.setInformativeText("\n".join((
                tr("Let Beamer control admin windows too?"),
                tr("Windows stops apps from controlling programs that run as administrator, such as Task Manager or installers."),
            )))
            remember = QCheckBox(tr("Don't ask again"))
            offer.setCheckBox(remember)
            self._setup_flow.record.admin_prompt_release = startup_release
            self._defer_admin_setup()
        else:
            offer.setText(tr("This window needs administrator control"))
            offer.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if getattr(self, "_admin_once", False):
            offer.setInformativeText(self.admin_note.text())
        offer.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        turn_on = offer.addButton(tr("Turn on"), QMessageBox.ButtonRole.AcceptRole)
        later = offer.addButton(tr("Not now"), QMessageBox.ButtonRole.RejectRole)
        offer.setDefaultButton(later)
        offer.setEscapeButton(later)
        self._admin_input_offer = offer

        def finished(_result):
            self._admin_input_offer = None
            if remember is not None and remember.isChecked():
                record = self._setup_flow.record
                record.admin_prompt_disabled = True
                record.save(record.skipped, record.reopened)
            if (offer.clickedButton() is turn_on and self.admin_switch.isEnabled()
                    and self._admin_setup_needed() and not self._closing):
                self._set_admin_mode(True)

        from setup_once_ui import time_dialog
        offer.finished.connect(finished)
        time_dialog(offer)
        offer.show()

    def _on_alert(self, title: str, message: str) -> None:
        if self._closing:
            return
        if matches_translation(
                message, "Can't cross to {name}: it is being driven from {other}.",
                "Can't cross to {name}: another computer is driving it.",
                "Can't cross to {name}: it is driving {other}.",
                "Can't cross to {name}: it is driving another computer."):
            self._last_refusal = message
            self._refresh_tray_state()
        if not self._refusal_notices.allow(message):
            return
        if matches_translation(
                message, "Cannot switch — {status}", "Cannot switch — {reason}",
                "Cannot switch — {name} could not be reached while this PC is being driven",
                "Cannot switch — {name} could not be reached",
                "Cannot switch — on this desktop input goes to another machine only by pushing the pointer through an edge"):
            QApplication.beep()
        self._audio_notification = None
        page = peerlist.notice_page(message)
        self._notice_page = page
        if self.isVisible():
            self._footer_notice = (self._page, message, time.monotonic() + 15)
            self._refresh_close_footer()
            QTimer.singleShot(15100, self, self._refresh_close_footer)
        if sys.platform.startswith("linux"):
            import portal

            if portal.sandboxed():
                if page:
                    expires = time.monotonic() + 60
                    portal.notify(title, self._shown(message),
                                  activate=lambda action, token: self.bridge.notice_activated.emit(page, token),
                                  current=lambda: not self._closing and time.monotonic() < expires)
                else:
                    portal.notify(title, self._shown(message))
                return
        self.tray.showMessage(title, self._shown(message), QIcon(str(ICON_PATH)), 4000)

    def _copy_ssh_command(self, command: str) -> None:
        QApplication.clipboard().setText(command)
        self._on_alert(tr("Beamer"), tr("SSH command copied"))

    def _same_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Settings"))
        module.body.addWidget(widgets.label(tr('Display size'), 'key'))
        self.display_size_machine = QComboBox()
        self.display_size_machine.setMinimumWidth(0)
        self.display_size_machine.setMaximumWidth(320)
        self.display_size_machine.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.display_size_machine.setAccessibleName(tr('Computer display size'))
        module.body.addWidget(self.display_size_machine)
        resize_actions = QHBoxLayout()
        self.display_size_smaller = widgets.ActionButton(tr('Smaller'))
        self.display_size_larger = widgets.ActionButton(tr('Larger'))
        self.display_size_smaller.clicked.connect(lambda: self._resize_display(-1))
        self.display_size_larger.clicked.connect(lambda: self._resize_display(1))
        resize_actions.addWidget(self.display_size_smaller)
        resize_actions.addWidget(self.display_size_larger)
        resize_actions.addStretch(1)
        module.body.addLayout(resize_actions)
        module.body.addWidget(widgets.label(tr("Changes its size on the Crossing map. The display's real resolution stays the same."), 'note', wrap=True))
        self.display_size_machine.currentIndexChanged.connect(self._display_size_selected)
        self.same_checks = dict(self.same_switches)
        self.same_group_notes = {}
        self.same_checks.update(self.same_switches)
        self.same_checks["ways"] = self.same_ways_switch
        for key, detail_text in settings_sync.MASTER_DETAILS.items():
            detail = widgets.label(tr(detail_text), "note", wrap=True)
            self.same_group_notes[key] = detail
        self.same_master_switch = widgets.Switch(tr("Share settings across computers"))
        self.same_master_switch.setChecked(settings_sync.master_level(
            (*current.same_groups, *(('ways',) if profiles.same_ways_on(self._window_settings()) else ()))) == "all")
        self.same_master_switch.setToolTip(settings_sync.switch_tooltip())
        self.same_master_switch.setFont(theme.font(theme.TYPE["body"], 600))
        self.same_master_switch.toggled.connect(lambda on: self._same_group_toggled("everything", on))
        self.same_checks["everything"] = self.same_master_switch
        self.same_count = widgets.label("", "note", wrap=True)
        self.same_count.setWordWrap(False)
        master_row = QHBoxLayout()
        master_row.setSpacing(12)
        master_row.addWidget(self.same_master_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        master_row.addWidget(self.same_count, 0, Qt.AlignmentFlag.AlignVCenter)
        master_row.addStretch(1)
        module.body.addLayout(master_row)
        self.same_warning_frame = QFrame()
        self.same_warning_frame.setObjectName("sameWarning")
        self.same_warning_frame.setProperty("vernier", "same-warning")
        warning_layout = QVBoxLayout(self.same_warning_frame)
        warning_layout.setContentsMargins(12, 8, 12, 8)
        self.same_warning = widgets.label("", "body", wrap=True)
        warning_layout.addWidget(self.same_warning)
        module.body.addWidget(self.same_warning_frame)
        self.same_table = QFrame()
        self.same_table.setProperty("vernier", "same-table")
        self.same_table_layout = QVBoxLayout(self.same_table)
        self.same_table_layout.setContentsMargins(0, 0, 0, 0)
        self.same_table_layout.setSpacing(0)
        self.same_state_labels = {}
        self.same_state_dots = {}
        self.same_home_buttons = {}
        for index, group in enumerate(settings_sync.MASTER_GROUPS):
            if index:
                self.same_table_layout.addWidget(widgets.rule(vertical=False))
            row = QWidget(self.same_table)
            row.setProperty("vernier", "same-row")
            grid = QGridLayout(row)
            grid.setContentsMargins(12, 8, 12, 8)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(2)
            grid.setColumnStretch(0, 3)
            grid.setColumnStretch(1, 2)
            grid.setColumnStretch(2, 2)
            title = widgets.label(tr(settings_sync.MASTER_LABELS[group]), "body", wrap=True)
            title.setFont(theme.font(theme.TYPE["body"], 600))
            grid.addWidget(title, 0, 0)
            grid.addWidget(self.same_group_notes[group], 1, 0)
            text = settings_sync.GROUP_HOMES[group][1]
            link_text = tr(text) + " →"
            link = QPushButton()
            link.setAccessibleName(link_text)
            link.setMinimumWidth(0)
            link.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            link_layout = QHBoxLayout(link)
            link_layout.setContentsMargins(0, 0, 0, 0)
            # The empty button caption has no minimum word width; its wrapping label does.
            link_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            link_label = widgets.label(link_text, "note", wrap=True)
            link_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            link_label.setStyleSheet(f"color: {theme.colour('signal')}; text-decoration: underline;")
            link_layout.addWidget(link_label)
            link.setProperty("vernier", "link")
            link.setFlat(True)
            link.setStyleSheet(
                f"QPushButton {{ color: {theme.colour('signal')}; border: none; background: transparent; text-align: left; }} "
                f"QPushButton:focus {{ border: 1px solid {theme.colour('signal')}; }}")
            link.clicked.connect(lambda _checked=False, key=group: self._open_same_home(key))
            grid.addWidget(link, 0, 1, 2, 1, Qt.AlignmentFlag.AlignVCenter)
            state_cell = QWidget(row)
            state_cell.setProperty("vernier", "plain")
            state_row = QHBoxLayout(state_cell)
            state_row.setContentsMargins(0, 0, 0, 0)
            state_row.setSpacing(6)
            dot = widgets.SameDot("signal", state_cell)
            state = widgets.label("", "note", wrap=True)
            state.setMinimumWidth(0)
            state_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            state_row.addWidget(state, 1)
            grid.addWidget(state_cell, 0, 2, 2, 1, Qt.AlignmentFlag.AlignVCenter)
            self.same_state_labels[group] = state
            self.same_state_dots[group] = dot
            self.same_home_buttons[group] = link
            self.same_table_layout.addWidget(row)
        module.body.addWidget(self.same_table)
        self.same_old_note = widgets.label(
            tr("Older Beamer versions share known Crossing and Design settings without group choices."), "note-amber", wrap=True)
        module.body.addWidget(self.same_old_note)
        self.same_revert = QPushButton(tr("Restore previous shared settings"))
        self.same_revert.setProperty("vernier", "small")
        self.same_revert.clicked.connect(self._revert_same)
        module.body.addWidget(self.same_revert)
        self.same_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.same_note)
        return module

    def _same_module_switch(self, group: str) -> QWidget:
        titles = {
            "design": N_("Share this design across computers"),
            "names": settings_sync.NAMES_SWITCH,
            "crossing": N_("Share crossing resistance and drag protection"),
            "shortcut": N_("Share switching shortcuts across computers"),
        }
        switch = widgets.Switch(tr(titles.get(group, settings_sync.SAME_SWITCH)))
        switch.setToolTip(settings_sync.switch_tooltip())
        switch.setChecked(group in (self._config.same_groups if self._config else ()))
        switch.toggled.connect(lambda on, key=group: self._same_group_toggled(key, on))
        self.same_switches[group] = switch
        self.same_checks[group] = switch
        marker = widgets.SameMarker()
        marker.setObjectName(f"same-marker-{group}")
        self.same_markers[group] = marker
        return switch

    def _open_same_home(self, group: str) -> None:
        page = settings_sync.GROUP_HOMES[group][0]
        self._select_page(page)
        if page == "crossing":
            capability = {"crossing": "drag-protection", "shortcut": "keyboard-shortcut",
                          "ways": "crossing-profile"}.get(group)
            if capability is not None:
                self.crossing_page.select(capability)
        elif group == "design":
            ledger = self._page_ledgers.get("design")
            if ledger is not None and hasattr(ledger, "sharing"):
                ledger.scroll.ensureWidgetVisible(ledger.sharing)
            elif ledger is not None and ledger._group_roots:
                ledger.register.scrollToItem(ledger._group_roots[0][0])

    def _refresh_display_sizes(self) -> None:
        choice = getattr(self, "display_size_machine", None)
        canvas = getattr(self, "atlas_canvas", None)
        if choice is None or canvas is None:
            return
        held = getattr(self, '_display_size_target', choice.currentData())
        initialised = getattr(self, '_display_sizes_initialised', False)
        choice.blockSignals(True)
        choice.clear()
        for peer in canvas.tiles:
            if peer not in canvas.shelf_ids:
                choice.addItem(canvas.labels.get(peer, tr('Computer')), peer)
        index = choice.findData(held)
        # Model insertion can fit a temporary selection; the final value must refit its row.
        choice.blockSignals(False)
        choice.setCurrentIndex(index if index >= 0 else -1 if initialised else 0)
        self._display_sizes_initialised = True
        choice.setEnabled(not canvas.read_only and not canvas.remote and choice.count() > 0)
        self._display_size_selected()
        layout = choice.parentWidget().layout()
        if layout is not None:
            layout.activate()

    def _display_size_selected(self, *_args) -> None:
        canvas = getattr(self, "atlas_canvas", None)
        peer = self.display_size_machine.currentData()
        if peer is not None:
            self._display_size_target = peer
        tile = canvas.tiles.get(peer) if canvas is not None else None
        enabled = bool(tile) and self.display_size_machine.isEnabled()
        size = max(tile["w"], tile["h"]) if tile else 0
        self.display_size_smaller.setEnabled(enabled and size > ways.RESIZE_MIN)
        self.display_size_larger.setEnabled(enabled and size < ways.RESIZE_MAX)

    def _select_display_size_target(self, peer) -> None:
        self._display_size_target = peer
        self.display_size_machine.setCurrentIndex(self.display_size_machine.findData(peer))
        self._display_size_selected()

    def _resize_display(self, direction: int) -> None:
        if not self.display_size_machine.isEnabled():
            return
        peer = self.display_size_machine.currentData()
        tile = self.atlas_canvas.tiles.get(peer)
        if tile is None:
            return
        layout = copy.deepcopy(self.atlas_canvas.tiles)
        long_side = max(tile["w"], tile["h"])
        layout[peer] = ways.resize_tile(tile, long_side * (1 + direction / 8))
        if layout[peer] != tile:
            self._layout_dropped(layout, peer, snap=False)
        self._refresh_display_sizes()

    def _same_group_toggled(self, group: str, on: bool) -> None:
        groups = set(self._config.same_groups)
        if group == "everything":
            target = settings_sync.master_target(self._selected_same_groups()) if on else ()
            groups = set(target) - {"ways"}
            ways_on = "ways" in target
        elif on:
            groups.add(group)
        else:
            groups.discard(group)
        self._set_same_groups(groups)
        if group == "everything":
            if ways_on != profiles.same_ways_on(self._window_settings()):
                self._profile_event(crossing_state.set_same_ways, ways_on)
            self._show_same()

    def _selected_same_groups(self):
        return (*settings_sync.normalise_groups(self._config.same_groups),
                *(('ways',) if profiles.same_ways_on(self._window_settings()) else ()))

    def _undo_same_group(self, group: str) -> None:
        values = self.same_undo.take() if self.same_undo.live(group) else None
        if values is None or self._config is None:
            return
        if group == "names":
            try:
                settings = app_config.load_settings(self.config_path)
            except (ConfigError, OSError):
                LOGGER.exception("Names could not be restored")
                return
            restored = settings_sync.restamp_names(settings, values, self._config.machine_id)
            settings_sync.apply_names(settings, restored)
            try:
                app_config.write_settings(self.config_path, settings)
            except (ConfigError, OSError):
                LOGGER.exception("Names could not be restored")
                return
            own_name = settings.get("name", self._config.name)
            self._config = replace(self._config, name=own_name)
            self.own_name_label.setText(self._own_display_name(own_name))
            self.same_undo_timer.stop()
            self._refresh_peers()
            self._send_same()
            self._show_same()
            return
        config = self._config
        before = self._same_fields()
        settings_sync.apply_pc(config, values)
        self._same_seen = before
        self.same_undo_timer.stop()
        if self._persist():
            self._apply_config(config)
            self._reflect_config(config)
        self._show_same()

    def _sync_same_undo_timer(self) -> None:
        timer = getattr(self, "same_undo_timer", None)
        if timer is None:
            return
        if self._closing or not self._settings_window_active() or not self.same_undo.live():
            timer.stop()
            return
        deadline = self.same_undo.until
        if timer.isActive() and deadline == getattr(self, "_same_undo_deadline", None):
            return
        self._same_undo_deadline = deadline
        timer.start(max(1, math.ceil((deadline - self.same_undo.clock()) * 1000)))

    def _same_undo_expired(self) -> None:
        if self._closing or not self._settings_window_active():
            self.same_undo_timer.stop()
            return
        if not self.same_undo.live():
            self.same_undo_timer.stop()
            self._show_same()
        else:
            self._sync_same_undo_timer()

    def _own_note(self) -> QWidget:
        """A note on a row this PC keeps to itself, shown only while the pages are kept in step."""
        note = widgets.label(tr(pages_win.OWN_ROW), "note", wrap=True)
        note.setVisible(False)
        self.own_notes.append(note)
        return note

    def _show_same(self) -> None:
        self._sync_same_undo_timer()
        if self._config is None:
            return
        old = any("layout" not in caps for caps in self._peer_caps().values())
        groups = settings_sync.normalise_groups(self._config.same_groups)
        signature = self._settings_file_signature()
        if signature != self._same_settings_signature:
            stored = self._window_settings(force=True)
            if not getattr(self, "_window_settings_stale", False):
                self._same_settings_signature = signature
        else:
            stored = self._window_settings()
        ways_on = profiles.same_ways_on(stored)
        self._same_before_sync = stored.get("same_before_sync")
        revert = settings_sync.snapshot_available(self._same_before_sync)
        desktops = peerlist.desktops(self._peer_entries)
        on = self._config.same_on_both
        who = settings_sync.who([self._shown(label) for label in peerlist.labels(desktops).values()])
        self._refresh_design_follow()
        source_signature = tuple(sorted((key, tuple(value)) for key, value in self._config.same_stamps.items()))
        # Stamps name a machine by id; peerlist.labels is keyed by pairing token.
        by_token = peerlist.labels(desktops)
        peer_labels = {entry["id"]: self._shown(by_token[entry["token"]]) for entry in desktops
                       if entry.get("id") and entry.get("token") in by_token}
        machines = settings_sync.machine_list(list(peer_labels.values()))
        selected = (*groups, *(('ways',) if ways_on else ()))
        undo_group = self.same_undo.group if self.same_undo.live() else None
        name_stamps = tuple(sorted((ident, entry.get("set_at"), entry.get("by"))
                                   for ident, entry in settings_sync.names_from_settings(stored).items()))
        seen = (tuple(groups), ways_on, old, revert, on, who, self._paired, source_signature,
                tuple(sorted(peer_labels.items())), undo_group, name_stamps)
        if seen == getattr(self, "_same_controls_seen", None):
            return
        self._same_controls_seen = seen
        for key in settings_sync.ALL_GROUPS:
            switch = self.same_checks[key]
            switch.blockSignals(True)
            switch.setChecked(key in groups)
            switch.blockSignals(False)
            switch.setEnabled(self._paired)
        self.same_checks["ways"].blockSignals(True)
        self.same_checks["ways"].setChecked(ways_on)
        self.same_checks["ways"].blockSignals(False)
        self.same_checks["ways"].setEnabled(self._paired)
        self.same_checks["everything"].blockSignals(True)
        everything = settings_sync.master_level(selected) == "all"
        self.same_checks["everything"].setChecked(everything)
        self.same_checks["everything"].blockSignals(False)
        self.same_checks["everything"].setEnabled(self._paired)
        self.same_count.setText(settings_sync.master_count(selected))
        self.same_checks["everything"].setToolTip(tr("Turn off all sharing" if everything else "Turn on all sharing"))
        self.same_warning.setText(settings_sync.master_warning(selected, machines))
        amber = QColor(theme.colour("amber"))
        self.same_warning_frame.setStyleSheet(
            f"QFrame#sameWarning {{ border: 1px solid {amber.name()}; border-radius: 6px; "
            f"background: rgba({amber.red()}, {amber.green()}, {amber.blue()}, 26); }}")
        self.same_warning.setStyleSheet("background: transparent; border: none;")
        for group in settings_sync.MASTER_GROUPS:
            source_by, _set_at = settings_sync.group_source(
                self._config.same_stamps, self._config.same_set_at, self._config.same_by, group,
                names=settings_sync.names_from_settings(stored) if group == "names" else None)
            state = settings_sync.group_state(on, selected, group, source_by, self._config.machine_id)
            name = settings_sync.source_name(source_by, peer_labels) if state == "following" else ""
            if group == "ways":
                text = tr("Set here") if ways_on else tr("Off")
                role = "body" if ways_on else "note-quiet"
                following = False
            else:
                text = settings_sync.table_state(state, name)
                role = "signal" if state == "following" else "body" if state == "here" else "note-quiet"
                following = state == "following"
            state_label = self.same_state_labels[group]
            state_label.setText(text)
            widgets.set_role(state_label, 'grouped-child-muted' if state == 'off' else 'grouped-child')
            self.same_state_dots[group].hide()
            state_label.setStyleSheet('')
        for group, marker_widget in self.same_markers.items():
            source_by, _set_at = settings_sync.group_source(
                self._config.same_stamps, self._config.same_set_at, self._config.same_by, group,
                names=settings_sync.names_from_settings(stored) if group == "names" else None)
            state = settings_sync.group_state(on, selected, group, source_by, self._config.machine_id)
            name = settings_sync.source_name(source_by, peer_labels) if state == "following" else ""
            chip, detail = settings_sync.marker(
                state, group, name=name, machines=machines, just_now=self.same_undo.live(group))
            undo = (lambda key=group: self._undo_same_group(key)) if self.same_undo.live(group) else None
            marker_widget.undo.setText(tr("Undo shared name changes" if group == "names" else "Undo"))
            marker_widget.set_state(chip, detail, state, undo)
            # A theme change re-shows every marker; only a changed marker can move the register.
            markers_seen = self.__dict__.setdefault("_same_markers_seen", {})
            marker_seen = (chip, detail, state, undo is not None)
            design_ledger = getattr(self, "_page_ledgers", {}).get("design") if group == "design" else None
            if design_ledger is not None and markers_seen.get(group) != marker_seen:
                design_ledger.refit()
            markers_seen[group] = marker_seen
            switch = self.same_switches[group]
            switch.blockSignals(True)
            switch.setChecked(group in groups)
            switch.blockSignals(False)
            switch.setEnabled(self._paired)
        self.same_old_note.setVisible(old)
        self.same_revert.setVisible(settings_sync.snapshot_available(self._same_before_sync))
        desktops = peerlist.desktops(self._peer_entries)
        on = self._config.same_on_both
        who = settings_sync.who([self._shown(label) for label in peerlist.labels(desktops).values()])
        self.same_note.setText(settings_sync.group_note(groups, on))
        self.same_note.setToolTip(settings_sync.switch_detail())
        widgets.set_role(self.same_note, "note")
        for key, label in self.scope_labels.items():
            text = settings_sync.scope(key, who, on, pages_win.SCOPE.get(key), groups=groups)
            if label.text() != text:
                label.setText(text)
        for note in self.own_notes:
            if motion.target_shown(note) != on:
                motion.set_shown(note, on)

    def _set_same_groups(self, groups) -> None:
        if self._config is None:
            return
        if getattr(self, "_save_pending", False):
            self._persist()
        groups = list(settings_sync.normalise_groups(groups))
        config = self._config
        # Each value keeps the stamp it held, never the new one: a choice of groups changes no value.
        held = settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by)
        config.same_stamps = settings_sync.stored_stamps(held)
        config.same_groups = groups
        config.same_on_both = bool(groups)
        config.same_set_at = settings_sync.policy_stamp(
            config.same_set_at, time.time(),
            stamps=config.same_stamps, design_set_at=config.design_set_at)
        config.same_by = config.machine_id
        if self._persist():
            self._send_same()
            if not settings_sync.group_on(self._config, "design"):
                self._apply_followed_design(force=True)
            self._show_same()

    def _revert_same(self) -> None:
        settings = app_config.load_settings(self.config_path)
        restored = settings_sync.restore_snapshot(settings.get("same_before_sync"))
        if restored is None:
            return
        config = replace(self._config)
        values, conflict = ways.shared_trigger_values(settings, restored["values"])
        if conflict:
            self._show_trigger_conflict(conflict)
        held = settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by)
        before = settings_sync.pc_values(config)
        design_stamp = settings_sync.design_change_stamp(before, values,
                                                         config.design_set_at, None, config.machine_id)
        settings_sync.apply_pc(config, values)
        if design_stamp is not None:
            config.design_set_at, config.design_by = design_stamp["set_at"], design_stamp["by"]
        # The values put back are a change made here: each is stamped, and nothing else is.
        held, _stamp = settings_sync.stamp_changes(held, before, settings_sync.pc_values(config), config.machine_id,
                                                   floor=max(config.same_set_at, config.design_set_at))
        config.same_stamps = settings_sync.stored_stamps(held)
        names = settings_sync.restamp_names(settings, restored.get("names", {}), config.machine_id)
        settings_sync.apply_names(settings, names)
        config.name = settings.get("name", config.name)
        config.same_groups = settings_sync.revert_groups(settings["same_before_sync"], config.same_groups)
        config.same_on_both = bool(config.same_groups)
        config.same_set_at = settings_sync.policy_stamp(
            config.same_set_at, time.time(),
            stamps=config.same_stamps, design_set_at=config.design_set_at)
        config.same_by = config.machine_id
        settings.pop("same_before_sync", None)
        settings.update(app_config.config_to_dict(config))
        try:
            app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Same settings could not be reverted")
            return
        self._config = config
        self._apply_config(config)
        self._reflect_config(config)
        self.own_name_label.setText(self._own_display_name(config.name))
        self._send_same()
        self._show_same()

    def _same_fields(self) -> dict:
        return settings_sync.pc_values(self._config)

    def _design_fields(self) -> tuple:
        values = settings_sync.pc_values(self._config)
        return tuple(values.get(key) for key in settings_sync.FOLLOW_KEYS)

    def _same_state(self) -> dict:
        import sys

        config = self._config
        settings = app_config.load_settings(self.config_path)
        configure_seams = getattr(self, "_configure_capture_seams", None)
        if callable(configure_seams):
            configure_seams(config)
        values = settings_sync.pc_values(config)
        design_state = {
            "set_at": config.design_set_at,
            "by": config.design_by or config.machine_id,
            "values": {key: values[key] for key in settings_sync.FOLLOW_KEYS if key in values},
            "path": (self._design_path or [config.machine_id])
                    if config.design_follow_peer else [config.machine_id],
        }
        current_settings = app_config.load_settings(self.config_path)
        from core import crossing_follow
        design_state["crossing"] = crossing_follow.snapshot(current_settings)
        layout_tiles = copy.deepcopy(config.layout)
        for entry in peerlist.desktops(current_settings.get("peers", [])):
            tile = layout_tiles.get(entry.get("id"))
            name = entry.get("name", "")
            if isinstance(tile, dict) and isinstance(name, str) and name.strip():
                tile["name"] = name.strip()[:64]
        layout_state = {"set_at": config.layout_set_at, "by": config.layout_by or config.machine_id,
                        "tiles": layout_tiles}
        return settings_sync.message_data(
            config.same_on_both, config.same_set_at, values, by=config.same_by, design_state=design_state,
            names=settings_sync.names_from_settings(current_settings),
            layout_state=layout_state,
            groups=config.same_groups,
            stamps=settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by),
        )

    def _live(self, peer: str) -> bool:
        """Whether `peer` has a link up now, either way. One that has none gives way on the Crossing
        page and to an arrangement (core/ways.py give_way)."""
        ident = protocol.read_id(peer)
        return ident is not None and (self.sender.links.up(ident) or ident in self.server.links())

    def _gone(self, peer: str) -> bool:
        """Whether `peer` has removed this pairing: the link this PC dials to it was closed unanswered
        for a minute (core/link.py). Its zones set aside by `give_way` then stay off for good."""
        entry = next((item for item in self._peer_entries if item.get("id") == peer), None)
        return entry is not None and self.sender.links.kind(entry.get("token")) == "forgotten"

    def _settle_presence(self) -> None:
        return

    def _design_peer_caps(self) -> dict:
        desktops = {entry.get("id") for entry in peerlist.desktops(self._peer_entries)}
        caps = {protocol.id_text(peer): self.sender.links.caps(peer) for peer in self.sender.peers_up()}
        for peer in self.server.links():
            known = self.server.caps_of(peer)
            if known is not None:
                caps[protocol.id_text(peer)] = known
        return {peer: known for peer, known in caps.items() if peer in desktops}

    def _settings_file_signature(self):
        version = []
        for path in (self.config_path, app_config.legacy_config_path(self.config_path)):
            try:
                stat = path.stat()
                version.append((stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino))
            except OSError:
                version.append(None)
        return tuple(version)

    def _refresh_design_follow(self) -> None:
        if not hasattr(self, "design_follow_choice") or self._config is None:
            return
        choice = self.design_follow_choice
        caps = self._design_peer_caps()
        desktops = [entry for entry in peerlist.desktops(self._peer_entries) if protocol.read_id(entry.get("id")) is not None]
        choice.setEnabled(bool(desktops))
        rows = settings_sync.follow_rows(desktops, caps, self._design_states, self._config.design_follow_peer)
        signature = (repr(desktops), repr(caps), repr(self._design_states), self._config.design_follow_peer,
                     settings_sync.group_on(self._config, "design"), self._hide_addresses())
        if signature == self._design_follow_signature:
            return
        choice.blockSignals(True)
        model = getattr(self, "_design_follow_model", None)
        if model is None:
            model = QStandardItemModel(choice)
            self._design_follow_model = model
            choice.setModel(model)
        model.clear()
        none = QStandardItem(tr("None (use this computer’s design)"))
        none.setData("", Qt.ItemDataRole.UserRole)
        model.appendRow(none)
        for entry, why_not in rows:
            name = (peerlist.label_for(desktops, peer_id=entry["id"], hide=self._hide_addresses())
                    or tr("Paired computer"))
            item = QStandardItem(f"{name} — {tr(why_not)}" if why_not == settings_sync.NEEDS_DESIGN_SYNC else name)
            item.setData(entry["id"], Qt.ItemDataRole.UserRole)
            if why_not is not None:
                item.setEnabled(False)
                item.setToolTip(tr(why_not))
            model.appendRow(item)
        selected = choice.findData(self._config.design_follow_peer, Qt.ItemDataRole.UserRole)
        choice.setCurrentIndex(max(0, selected))
        choice.blockSignals(False)
        self._design_follow_signature = signature
        peer = next((item for item in desktops if item.get("id") == self._config.design_follow_peer), None)
        name = (peerlist.label_for(desktops, peer_id=peer["id"], hide=self._hide_addresses())
                or tr("Paired computer")) if peer else ""
        if peer:
            if settings_sync.group_on(self._config, "design"):
                note = tr("Matching {name}, paused while Same on all computers is on.").format(name=name)
            elif self._config.design_follow_peer not in caps:
                note = tr("Keeping the last design received from {name} until it reconnects.").format(name=name)
            else:
                note = ""
        else:
            note = settings_sync.follow_note(rows) or tr("None: this PC keeps its own Design.")
        self.design_follow_note.setText(note)
        self.design_follow_note.setVisible(bool(note))
        self._lock_followed_design(
            settings_sync.follow_lock(self._config.design_follow_peer, settings_sync.group_on(self._config, "design"), desktops), name)

    def _lock_followed_design(self, entry, name: str) -> None:
        """Followed controls dimmed and deaf while `entry` is followed; the local ones stay live."""
        if not hasattr(self, "follow_banner"):
            return
        locked = entry is not None
        # The colour picker is not in this list: _reflect_look below enables it from the lock and the
        # animation's colour role together, so a lock refresh cannot light it for an uncolourable style.
        for control in (self.glow_style_choice, self.switch_style_choice,
                        self.length_choice, self.size_choice, self.frame_rate_choice):
            control.set_enabled(not locked)
        self.custom_colour_editor.setEnabled(not locked)
        widgets.set_dimmed(self.custom_colour_editor, locked)
        self.landing_toggle.setEnabled(not locked and self.glow_toggle.isChecked())
        widgets.set_dimmed(self.landing_toggle, locked or not self.glow_toggle.isChecked())
        self.follow_banner_label.setText(settings_sync.following_banner(name) if locked else "")
        self.follow_banner.setVisible(locked)
        self._reflect_look()

    def _follow_banner(self) -> QWidget:
        """Shown at the top of Style while this PC follows another machine's design, whose followed
        controls are locked until Stop following (settings_sync.follow_lock)."""
        self.follow_banner = QFrame()
        self.follow_banner.setProperty("vernier", "banner")
        row = QVBoxLayout(self.follow_banner)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(8)
        self.follow_banner_label = widgets.label("", "heading", wrap=True)
        row.addWidget(self.follow_banner_label)
        self.stop_follow_button = widgets.ActionButton(tr(settings_sync.STOP_FOLLOWING))
        self.stop_follow_button.setProperty("vernier", "small")
        self.stop_follow_button.clicked.connect(self._stop_following)
        row.addWidget(self.stop_follow_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.follow_banner.setVisible(False)
        return self.follow_banner

    def _stop_following(self) -> None:
        self.design_follow_choice.setCurrentIndex(0)

    def _design_follow_chosen(self, _index: int) -> None:
        if self._config is None:
            return
        self._config.design_follow_peer = self.design_follow_choice.currentData(Qt.ItemDataRole.UserRole) or ""
        self._followed_version = None
        if not self._config.design_follow_peer:
            self._design_path = [self._config.machine_id]
            self._config.design_set_at = settings_sync.next_stamp(self._config.design_set_at, time.time())
            self._config.design_by = self._config.machine_id
        if not self._persist():
            return
        if not self._config.design_follow_peer:
            self._send_same()
        self._refresh_design_follow()
        self._apply_followed_design(force=True)

    def _apply_followed_design(self, force=False) -> None:
        config = self._config
        peer = config.design_follow_peer
        state = self._design_states.get(peer)
        if not peer or state is None or (settings_sync.group_on(config, "design") and "crossing" not in state):
            return
        current = settings_sync.pc_values(config)
        cursor = self._followed_version
        stamp, author = cursor[1:] if cursor and cursor[0] == peer else (-1, "")
        taken = settings_sync.followed_design(
            current, state, peer, peer, settings_sync.group_on(config, "design"), stamp,
            author, own_id=config.machine_id, force=force,
        )
        if taken is None:
            return
        cycle = taken.get("cycle", False)
        if not cycle and "crossing" in taken:
            from core import crossing_follow
            candidate = crossing_follow.follow(app_config.load_settings(self.config_path), peer,
                                               taken["crossing"], **self._crossing_event_args())
            if not candidate["accepted"]:
                LOGGER.warning("Followed crossing was not adopted: %s", candidate["reason"])
                return
        path = [config.machine_id] if cycle else taken["path"]
        announce = cycle or taken["changed"] or path != self._design_path or force
        if cycle:
            config.design_follow_peer = ""
        else:
            settings_sync.apply_pc(config, taken["values"])
        if announce:
            config.design_set_at = settings_sync.next_stamp(config.design_set_at, time.time())
            config.design_by = config.machine_id
        self._design_seen = self._design_fields()
        # A followed design is not a choice made here: no value of it is stamped, as on the Mac.
        self._same_seen = self._same_fields()
        self._reflect_config(config)
        if not self._persist():
            return
        self._design_path = path
        self._followed_version = None if cycle else (peer, taken["set_at"], taken["by"])
        if not cycle and "crossing" in taken:
            from core import crossing_follow
            outcome = crossing_follow.follow(app_config.load_settings(self.config_path), peer,
                                              taken["crossing"], **self._crossing_event_args())
            self._carry_crossing(outcome)
            announce = announce or outcome["changed"]
        if announce:
            self._send_same()
        self._refresh_design_follow()

    def _send_same(self, source: Optional[bytes] = None, data: Optional[dict] = None, *, layout_only=False) -> None:
        """This PC's state, or `data` unchanged when a newer one arrived and goes on (section 10), to
        every peer that takes it but the one it came from: on the link this PC opened when that is
        up, else on the one the peer opened."""
        state = data if data is not None else self._same_state()
        for peer, caps in self._peer_caps().items():
            if peer != source and ("layout" if layout_only else "settings") in caps:
                self._send_to(peer, protocol.settings_msg(settings_sync.for_capabilities(
                    state, caps, own_id=self._config.machine_id)))

    def _peer_caps(self) -> dict:
        """{peer id: capabilities} for every peer with a link up, in either direction."""
        desktops = {protocol.read_id(entry.get("id")) for entry in peerlist.desktops(self._peer_entries)}
        caps = {peer: self.sender.links.caps(peer) for peer in self.sender.peers_up()}
        for peer in self.server.links():
            caps.setdefault(peer, self.server.caps_of(peer) or frozenset())
        return {peer: known for peer, known in caps.items() if peer in desktops}

    def _file_peer_caps(self, *, peers=None, require_files=True) -> dict:
        """Capabilities on the channel Files will use, including port-zero phone responders."""
        peers = {protocol.read_id(entry.get("id")) for entry in (self.book.peers() if peers is None else peers)
                 if entry.get("in_use", True) is True}
        peers.discard(None)
        outbound = {peer: self.sender.links.caps(peer) for peer in self.sender.peers_up() if peer in peers}
        incoming = {}
        for peer in self.server.links():
            if peer in peers:
                incoming[peer] = self.server.caps_of(peer) or frozenset()
        caps = {}
        for peer in peers:
            out_caps, in_caps = outbound.get(peer), incoming.get(peer)
            if not require_files and (out_caps is not None or in_caps is not None):
                caps[peer] = (out_caps or frozenset()) | (in_caps or frozenset())
            elif out_caps and "files_v1" in out_caps:
                caps[peer] = out_caps
            elif in_caps and "files_v1" in in_caps:
                caps[peer] = in_caps
        return caps

    def _files_phone_target(self, peer_hex):
        try:
            peer = bytes.fromhex(peer_hex)
        except (TypeError, ValueError):
            return False
        return any(protocol.read_id(entry.get("id")) == peer and entry.get("port") == 0
                   and entry.get("platform") in ("ios", "android") for entry in self.book.peers())

    def _files_settings(self) -> dict:
        config = self._config or default_config()
        destination = config.files_destination
        if not destination and not self._files_sandboxed:
            destination = self._files_default_destination
        return {
            "files_receive": config.files_receive,
            "files_receive_peers": getattr(config, "files_receive_peers", ()),
            "files_receive_available": bool(destination),
            "files_max_mib": config.files_max_mib,
            "files_destination": destination,
            "clipboard_file_paste": bool(config.clipboard_file_paste and destination),
            "clipboard_file_paste_max_mb": int(config.clipboard_file_paste_max_mb),
        }

    def _files_link(self, peer: bytes, up: bool, *, group_route="outbound", update_group=True) -> None:
        if self._closing:
            return
        groups = getattr(self, "groups", None)
        if groups is not None and update_group:
            link = self.sender.links._link(peer) if group_route == "outbound" else None
            caps = (self.sender.links.caps(peer).intersection(getattr(link, "_own_caps", ()))
                    if link is not None else self.server.group_caps_of(peer))
            if not (link is not None and getattr(link, "_secure_endpoint", False)):
                groups.connection(peer, up, caps, route=group_route)
        try:
            peers = self.book.peers()
            self._files_peers_changed(peers)
        except (ConfigError, OSError):
            LOGGER.exception("The file transfer permissions could not be read")
            self.bridge.peers_changed.emit()
            return
        if up:
            lock = self.__dict__.get("_setup_peers_lock")
            peer_text = protocol.id_text(peer)
            if lock is not None:
                with lock:
                    self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer_text)
            else:
                self.__dict__.setdefault("_reconnected_setup_peers", set()).add(peer_text)
        with self._files_link_lock:
            caps = frozenset(self._file_peer_caps().get(peer, ()))
            entry = next((entry for entry in peers if entry.get("id") == protocol.id_text(peer)), {})
            capable = (peer in self._files_allowed_peers and "files_v1" in caps
                and (not entry.get("group_id") or self.book.group_payload_allowed(peer, {"type": protocol.MSG_FILE})))
            previous = self._files_peer_caps.get(peer)
            if capable and previous != caps:
                LOGGER.info("File channel capabilities: %s", ", ".join(sorted(caps)))
                self._files_peer_caps[peer] = caps
                self.files.peer_up(peer, caps)
                if getattr(self, "file_drag", None) is not None:
                    self.file_drag.wake()
            elif not capable and previous is not None:
                self._files_peer_caps.pop(peer, None)
                self.files.peer_down(peer)
                if getattr(self, "file_drag", None) is not None:
                    self.file_drag.service.peer_down(peer)
        self.bridge.peers_changed.emit()

    def _files_peers_changed(self, peers: list) -> None:
        allowed = {protocol.read_id(entry.get("id")) for entry in peers
                   if entry.get("in_use", True) is True and (not entry.get("group_id")
                       or entry.get("group_existing") is True)}
        allowed.discard(None)
        with self._files_link_lock:
            for peer in self._files_allowed_peers - allowed:
                self.files.forget_peer(peer)
                self._files_peer_caps.pop(peer, None)
            self._files_allowed_peers = allowed

    def _files_page(self, layout, current: Config) -> None:
        self.clipboard_privacy = clipboard_view.ClipboardPrivacy(self, current)
        self.files_page = files_view.FilesPage(
            self.files, current, self._save_files_setting, self._files_default_destination, self._files_sandboxed,
            regular_files_only=self._files_phone_target,
            phone_allowed=self._mobile_unlocked, open_mobile=self._pair_mobile,
        )
        self.files_page.layout().insertWidget(1, self.clipboard_privacy)
        layout.addWidget(self.files_page)
        from pinned_portal_settings import PinnedPortalSettings
        self.pinned_portal_settings = PinnedPortalSettings(self._pinned_portal_state, self._set_pinned_portal)
        layout.addWidget(self.pinned_portal_settings)

    def _beam_page(self, layout, current: Config) -> None:
        endpoint = self.beam_endpoint
        self.beam_settings_page = beam_page.BeamSettingsPage(
            endpoint.store if endpoint is not None else None,
            runtime=endpoint.runtime if endpoint is not None else None,
            capture_available=platform_parts.BEAM_GESTURE_CAPTURE_AVAILABLE,
            capture_reason=platform_parts.BEAM_GESTURE_CAPTURE_UNAVAILABLE_REASON,
            preferences={
                "beam_capture_enabled": current.beam_capture_enabled,
                "beam_trigger": current.beam_trigger,
                "beam_show_feedback": current.beam_show_feedback,
            },
            on_preferences=self._save_beam_preferences,
            on_cancel_capture=self._cancel_beam_capture,
        )
        layout.addWidget(self.beam_settings_page)

    def _cancel_beam_capture(self) -> None:
        endpoint = self.beam_endpoint
        if endpoint is not None and endpoint.runtime is not None:
            endpoint.runtime.stop_all()
        capture = self._beam_capture
        if capture is not None:
            capture.cancel("escape")

    def _show_beam_armed(self) -> None:
        page = getattr(self, "beam_settings_page", None)
        if page is not None:
            page.capture_armed()

    def _set_beam_feedback(self, message: str) -> None:
        page = getattr(self, "beam_settings_page", None)
        if page is not None:
            page.set_feedback(message)
        if not self.isVisible() or self._inspector_source != 'beam':
            self._on_alert(tr('Beam'), message)

    def _save_beam_preferences(self, changes: dict) -> bool:
        if self._config is None or set(changes) - {
            "beam_capture_enabled", "beam_trigger", "beam_show_feedback",
        }:
            return False
        previous = {key: getattr(self._config, key) for key in changes}
        for key, value in changes.items():
            setattr(self._config, key, value)
        if not self._persist():
            for key, value in previous.items():
                setattr(self._config, key, value)
            return False
        if {"beam_capture_enabled", "beam_trigger"} & changes.keys():
            if self._beam_capture is not None:
                self._beam_capture.close()
            self._beam_capture = BeamCaptureController(
                self._config.beam_trigger,
                context=self._beam_context,
                held_inputs=self._beam_held_inputs,
                input_epoch=self._beam_capture_epoch,
                on_result=self._beam_result,
                on_feedback=self._beam_result,
                on_armed=self.bridge.beam_armed.emit,
                enabled=(feature_flags.BEAM_ENABLED and self._config.beam_capture_enabled
                         and platform_parts.BEAM_GESTURE_CAPTURE_AVAILABLE),
            )
            configure_beam = getattr(self.hooks, "configure_beam_trigger", None)
            if callable(configure_beam):
                configure_beam(self._config.beam_trigger if self._beam_capture.enabled else None,
                               controller=self._beam_capture)
        return True

    def clipboard_settings(self):
        config = self._config or default_config()
        return {'send_enabled': config.clipboard_send_enabled,
                'receive_enabled': config.clipboard_receive_enabled,
                'excluded_apps': list(config.clipboard_excluded_apps)}

    def set_clipboard_settings(self, *, author=True, **changes):
        if self._config is None:
            return False
        if set(changes) - {'send_enabled', 'receive_enabled', 'excluded_apps'}:
            raise ValueError('Unknown clipboard setting')
        if 'excluded_apps' in changes:
            changes['excluded_apps'] = clipboard_sync.validate_exclusions(changes['excluded_apps'])
        if any(type(value) is not bool for key, value in changes.items() if key != 'excluded_apps'):
            raise ValueError('Clipboard switches must be on or off')
        previous = self.clipboard_settings()
        for key, value in changes.items():
            setattr(self._config, 'clipboard_' + key, value)
        if not self._persist():
            for key, value in previous.items():
                setattr(self._config, 'clipboard_' + key, value)
            return False
        self._clipboard_settings_changed()
        setup = getattr(self, "paired_setup", None)
        if author and setup is not None:
            for field, feature in (("send_enabled", "clipboard_receive"), ("receive_enabled", "clipboard_send")):
                if field in changes:
                    setup.change(feature, changes[field])
        return self.clipboard_settings()

    def _clipboard_settings_changed(self):
        if hasattr(self, "clipboard_file_paste"):
            self.clipboard_file_paste.forget()
        send_enabled = bool(self.clipboard_settings().get("send_enabled", True))
        sender_changed = getattr(self.sender, "clipboard_settings_changed", None)
        if callable(sender_changed):
            sender_changed(send_enabled=send_enabled)
        else:
            self.sender.clipboard_channel.forget()
            with self.sender._lock:
                if self.sender._owner is not None:
                    self.sender._owner.clipboard_changed()
        server_changed = getattr(self.server, "clipboard_settings_changed", None)
        if callable(server_changed):
            server_changed()
        else:
            self.server.clipboard_channel.forget()
        self._clipboard_progress({'state': 'idle', 'direction': '', 'done': 0, 'total': 0, 'detail': N_('Clipboard settings saved.')})

    def _clipboard_progress(self, status):
        if 'peer' in status:
            message = clipboard_sync.send_problem_text(status['detail'], self._label_of(status['peer']))
            status = {**status, 'detail': message}
            if self._transfer_notices.allow(message):
                self.bridge.alert.emit(core_alpha.titled("Beamer"), message)
        self._clipboard_status = dict(status)

    def clipboard_status(self):
        self.sender.clipboard_channel.status()
        self.server.clipboard_channel.status()
        return dict(self._clipboard_status)

    def _clipboard_stamp_now(self):
        reader = getattr(platform_parts.clipboard, "change_stamp", None)
        return reader() if callable(reader) else None

    def _clipboard_paste_trusted(self, peer) -> bool:
        text = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        if not isinstance(text, str) or not text:
            return False
        return any(
            entry.get("id") == text
            and entry.get("in_use", True) is True
            and entry.get("platform") in ("macos", "windows", "linux")
            and (entry.get("send") is True or entry.get("allow_drive") is True)
            for entry in self.book.peers()
        )

    def _clipboard_file_paste_allowed(self, peer) -> bool:
        return (
            bool(self.clipboard_settings().get("receive_enabled", True))
            and bool(self._files_settings().get("clipboard_file_paste", False))
            and self._clipboard_paste_trusted(peer)
        )

    def _clipboard_file_ready(self, peer, paths, row) -> bool:
        return self.clipboard_file_paste.populate(
            peer, paths, row, expected_stamp=self._clipboard_stamp_now()
        )

    def clipboard_files(self, peer, paths):
        if not (self.clipboard_settings()['send_enabled'] and paths and self._mobile_file_allowed(peer)):
            return
        peer_text = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        peer_bytes = protocol.read_id(peer) if isinstance(peer, str) else peer
        if peer_bytes is None:
            return
        if hasattr(self, "clipboard_file_paste") and not self.clipboard_file_paste.should_offer(
            peer_text, paths, stamp=self._clipboard_stamp_now()
        ):
            return
        paste_enabled = bool(self._files_settings().get("clipboard_file_paste", False))
        caps = self._file_peer_caps().get(peer_bytes, ())
        if paste_enabled and protocol.CLIPBOARD_FILE_PASTE_CAPABILITY in caps:
            self.files.offer_clipboard(peer_bytes, paths)
        else:
            self.files.offer(peer_bytes, paths)

    def shell_peers(self):
        caps = self._file_peer_caps()
        return [{"id": peer.hex(), "name": "".join(
                    c if ord(c) >= 32 and ord(c) != 127 else " "
                    for c in self._label_of(peer))[:256].strip() or tr("Computer"),
                 "available": "files_v1" in caps.get(peer, ())}
                for entry in self.book.peers()
                if (peer := protocol.read_id(entry.get("id"))) is not None]

    def shell_send(self, peer, paths):
        if not self._mobile_file_allowed(peer):
            raise ValueError(tr("Pair a phone once to enable this. Open Mobile."))
        if self._closing or "files_v1" not in self._file_peer_caps().get(peer, ()):
            raise ValueError(tr("This computer is no longer connected"))
        options = {"regular_files_only": self._files_phone_target(peer.hex())}
        if sys.platform == "win32":
            from shell_send_windows import source_context
            options["source_context"] = source_context
        return self.files.offer(peer, paths, **options)

    def _file_offered(self, row) -> None:
        message = (tr("{peer} dropped {name}. Open Transfers to check progress or accept the transfer.")
                   if row.get("dropped") else
                   tr("{peer} wants to send {name}. Accept it on the Transfers page."))
        self.bridge.alert.emit(core_alpha.titled("Beamer"), message.format(
            peer=self._label_of(bytes.fromhex(row["peer"])), name=row["name"]))

    def _file_send_notice(self, row) -> None:
        peer = self._label_of(bytes.fromhex(row["peer"]))
        message = send_status_text(row["state"], peer, row["error"])
        if self._transfer_notices.allow(message):
            self.bridge.alert.emit(core_alpha.titled("Beamer"), message)

    def _show_file_receive_prompt(self, row) -> None:
        ident, peer = row["id"], row["peer"]
        if (self._closing or ident in self._file_receive_prompts
                or not self.files.receive_consent_pending(ident, peer)):
            return
        prompt, once, always = files_view.make_receive_prompt(
            self, self._label_of(bytes.fromhex(peer)), row["name"], row["total"])
        prompt.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._file_receive_prompts[ident] = prompt

        def finished(_result):
            self._file_receive_prompts.pop(ident, None)
            if self._closing or not self.files.receive_consent_pending(ident, peer):
                return
            clicked = prompt.clickedButton()
            if clicked is always:
                paired = {key.hex() for entry in self.book.peers() if (key := protocol.read_id(entry["id"]))}
                if peer not in paired:
                    return
                allowed = sorted((set(self._config.files_receive_peers) & paired) | {peer})
                if not self._save_files_setting("files_receive_peers", allowed):
                    self._on_alert(tr("Beamer"), tr("The setting could not be saved. This transfer was allowed once."))
                elif hasattr(self, "files_page"):
                    self.files_page.reflect_settings(self._config)
            self.files.respond_to_offer(ident, clicked in (once, always))

        from setup_once_ui import time_dialog
        prompt.finished.connect(finished)
        time_dialog(prompt)
        prompt.show()

    def _save_files_setting(self, key: str, value, *, author=True) -> bool:
        if self._config is None:
            return False
        previous = getattr(self._config, key)
        previous_peers = self._config.files_receive_peers
        setattr(self._config, key, value)
        if key == "files_receive" and value is False:
            self._config.files_receive_peers = []
        if self._persist():
            self.files.settings_changed()
            if key in ("clipboard_file_paste", "clipboard_file_paste_max_mb") and hasattr(self, "clipboard_file_paste"):
                self.clipboard_file_paste.forget()
            setup = getattr(self, "paired_setup", None)
            feature = {"files_receive": "files_receive", "clipboard_file_paste": "file_staging"}.get(key)
            if author and setup is not None and feature:
                setup.change(feature, value)
            return True
        setattr(self._config, key, previous)
        self._config.files_receive_peers = previous_peers
        return False

    def _send_to(self, peer: bytes, message: dict) -> bool:
        return self.sender.send_to(peer, message) or self.server.send(peer, message)

    def _paired_setup_route(self, peer, cap=setup_once.CAPABILITY):
        ident = protocol.read_id(peer)
        link = self.sender.links._link(ident)
        if setup_once.outgoing_link(link, cap):
            return True, link.post
        if cap in self.server.group_caps_of(ident):
            return True, lambda message: self.server.send(ident, message)
        return bool((link is not None and link.live()) or ident in self.server.links()), None

    def _paired_setup_label(self, peer):
        return self._label_of(protocol.read_id(peer)) or tr("Paired computer")

    def _paired_setup_show(self, name, feature, answer):
        from setup_once_ui import show
        return not self._closing and show(self, name, feature, answer)

    def _paired_setup_note(self, features):
        note = files_view.plain_note()
        if not hasattr(self, "_paired_setup_notes"):
            self._paired_setup_notes = {}
        self._paired_setup_notes[features] = note
        self._paired_setup_changed()
        return note

    def _paired_setup_changed(self):
        setup = getattr(self, "paired_setup", None)
        if setup is None:
            return
        setup.refresh_access(self._audio_settings_changed, self._refresh_key_routes)
        timer = self._paired_setup_timer
        if self._closing or not setup.needs_poll():
            timer.stop()
        elif not timer.isActive():
            timer.start()
        for features, note in getattr(self, "_paired_setup_notes", {}).items():
            text = setup.status(features)
            note.setText(text)
            note.setVisible(bool(text))
        revokes = getattr(self, "_paired_setup_screen_revokes", None)
        peers = tuple((peer, "screen_view", tr("Turn off screen access for {computer}").format(
            computer=setup.label(peer))) for peer in setup.queue.grants("screen_view")) + tuple(setup.media_access())
        if revokes is not None and peers != getattr(self, "_paired_setup_last_revokes", None):
            self._paired_setup_last_revokes = peers
            while revokes.count():
                revokes.takeAt(0).widget().deleteLater()
            for peer, feature, text in peers:
                button = widgets.ActionButton(text)
                if feature == "screen_view":
                    button.clicked.connect(lambda _checked=False, peer=peer: self._revoke_paired_screen(peer))
                else:
                    button.clicked.connect(lambda _checked=False, p=peer, f=feature: setup.edit_access(p, f))
                revokes.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)

    def _revoke_paired_screen(self, peer):
        setup = self.paired_setup
        if (setup.screen_access(self.screen_view_feature.service, peer, revoke=True)
                and setup.queue.revoke(peer, "screen_view")):
            self._paired_setup_changed()

    def _receive_paired_setup(self, *args):
        if not self._closing:
            self.paired_setup.receive(*args)
            if hasattr(self, "machines") and self._page == "computers":
                self._refresh_window()

    def _author_paired_direction(self, token, **changes):
        setup = getattr(self, "paired_setup", None)
        if setup is not None:
            entry = next((entry for entry in self.book.peers() if entry.get("token") == token), None)
            setup.direction(entry, **changes)

    def _paired_setup_satisfied(self, peer, feature):
        field = setup_once.LOCAL_FIELDS.get(feature)
        if feature.startswith("control_"):
            entry = setup_once.paired_entry(self.book.peers(), peer)
            return bool(entry and entry.get(field))
        if feature == "keyboard_layout":
            field = "sync_keyboard_layout"
        return field is not None and getattr(self._config, field, False) is True

    def _paired_setup_apply(self, peer, feature, value):
        if feature in setup_once.MEDIA_FEATURES:
            if feature == "audio_switch_receive" and value:
                from core import audio_product
                try:
                    raw = self._window_settings(force=True).get("audio_follow")
                    if not audio_product.effective_peer_route(raw, peer)["muted"]:
                        return True
                    updated = audio_product.set_peer_route(raw, peer, muted=False)
                    app_config.set_audio_follow(self.config_path, updated)
                    self._window_settings(force=True)
                except (ConfigError, OSError, ValueError):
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
            return self.paired_setup.screen_access(self.screen_view_feature.service, peer)
        field = setup_once.LOCAL_FIELDS.get(feature)
        try:
            if feature.startswith("control_"):
                entry = setup_once.paired_entry(self.book.peers(), peer)
                save = self._set_peer_send if field == "send" else self._set_peer_allow
                return bool(entry and save(entry["token"], value, author=False))
            if feature in ("files_receive", "file_staging"):
                saved = self._save_files_setting(field, value, author=False)
                if saved and hasattr(self, "files_page"):
                    self.files_page.reflect_settings(self._config)
                return saved
            if feature.startswith("clipboard_"):
                return self.set_clipboard_settings(author=False, **{field.removeprefix("clipboard_"): value}) is not False
            if feature in setup_once.CONTROL_FEATURES:
                field = "sync_keyboard_layout" if feature == "keyboard_layout" else field
                saved = self._save_paired_control(field, feature, value, author=False)
                switch = getattr(self, "keyboard_sync_switch" if feature == "keyboard_layout" else "shared_pointer_switch", None)
                if saved and switch is not None:
                    with QSignalBlocker(switch):
                        switch.setChecked(value)
                return saved
        except (ConfigError, OSError, ValueError):
            return False
        return False

    def _start_research_services(self):
        from core.desk_power import CAPABILITY, Runtime
        from core.research_desktop import Services
        from presenter_lens_qt import PresenterLens
        from portal_capture_qt import desktop_safe

        def caps(peer):
            held = self.sender.links.caps(peer)
            return held if CAPABILITY in held else self.server.caps_of(peer) or ()

        power = Runtime(self.book.peers, self._send_to,
            current=lambda peer: bool(self.sender.links.up(peer) or peer in self.server.links),
            capable=lambda peer: CAPABILITY in caps(peer) and CAPABILITY in self._identity().get('caps', ()),
            group_allowed=self.book.group_payload_allowed)
        self.research = Services(power, PresenterLens,
            lambda: (self.sender.owner, self.server.owner),
            lambda: not self._closing and desktop_safe())
        self.sender.research = self.research
        self.server._callbacks['desk_power'] = self.research.receive
        self.research_control.power = power
        self.research_control.presenter = self.research
        self.research_timer = QTimer(self)
        self.research_timer.setInterval(1000)
        self.research_timer.timeout.connect(self.research.tick)
        self.research_timer.start()

    def _send_group(self, peer, message):
        ident = protocol.read_id(peer)
        link = self.sender.links._link(ident)
        if (link is not None and link.live() and not getattr(link, "_secure_endpoint", False)
                and group_runtime.CAPABILITY in link.caps and link.post(message)):
            return True
        return self.server.send(ident, message)

    def _relink_groups(self):
        if not self.groups.take_relink():
            return
        for link in self.sender.links.key_route_links():
            link.drop(tr("Settings saved; reconnecting"))
        with self.server._lock:
            inbound = tuple(self.server._links.values())
        for link in inbound:
            link.close()

    def _groups_changed(self):
        if not self._closing:
            self._relink_groups()
            self._after_peers_edit()
            for entry in self.book.peers():
                self._files_link(protocol.read_id(entry["id"]), True, update_group=False)
            if hasattr(self, "machines"):
                self.machines.groups.refresh()

    def _desktop_peer_allowed(self, peer, *, receive=False):
        if receive and self._beam_input_fenced():
            return False
        if platform_parts.WAYLAND or peer is None:
            return False
        entry = next((item for item in self.book.peers() if item.get("id") == protocol.id_text(peer)), None)
        if (entry is None or entry.get("in_use", True) is not True or entry.get("port") == 0
                or entry.get("platform") in ("ios", "android")
                or (not receive and entry.get("send") is not True)
                or (receive and entry.get("allow_drive") is not True)):
            return False
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        return bool((self.sender.links.up(peer) and cap in self.sender.links.caps(peer))
                    or cap in (self.server.caps_of(peer) or ()))

    def send_desktop_action(self, peer, action, desktop=None):
        peer = protocol.read_id(peer)
        if not feature_flags.BEAM_ENABLED or not self._desktop_peer_allowed(peer):
            return False
        message = protocol.desktop_action_msg(action, desktop)
        cap = protocol.DESKTOP_ACTION_CAPABILITY
        if self.sender.links.up(peer) and cap in self.sender.links.caps(peer):
            return self.sender.send_to(peer, message)
        if cap in (self.server.caps_of(peer) or ()):
            return self.server.send(peer, message)
        return False

    def _receive_desktop_action(self, peer, message, *, outbound=False):
        data = protocol.read_desktop_action(message)
        if (data is None or not feature_flags.BEAM_ENABLED
                or not self._desktop_peer_allowed(peer, receive=True)):
            return False

        def session():
            if outbound:
                link = self.sender.links._link(peer)
                return link.desktop_action_session() if link is not None else None
            return self.server.desktop_action_session(peer)

        original = session()
        return original is not None and self.local_actions.command(
            data["action"], data.get("desktop"),
            allowed=lambda: session() is original and self._desktop_peer_allowed(peer, receive=True))

    def _send_file_to(self, peer: bytes, message: dict) -> bool:
        if message.get("data", {}).get("kind") == "offer" and not self._mobile_file_allowed(peer):
            return False
        selected = self._file_peer_caps().get(peer, frozenset())
        if "files_v1" not in selected:
            return False
        outbound = self.sender.links.caps(peer) if peer in self.sender.peers_up() else frozenset()
        if "files_v1" in outbound and selected == outbound:
            return self.sender.send_to(peer, message)
        inbound = self.server.caps_of(peer) if peer in self.server.links() else frozenset()
        if "files_v1" in inbound and selected == inbound:
            return self.server.send(peer, message)
        return False

    def mobile_shortcuts(self):
        config = self._config or default_config()
        return copy.deepcopy(config.mobile_shortcuts)

    def set_mobile_shortcuts(self, items):
        if not self._mobile_unlocked():
            raise ConfigError("Pair a phone once to enable this. Open Mobile.")
        stored = app_config.set_mobile_shortcuts(self.config_path, items)
        if self._config is not None:
            self._config.mobile_shortcuts = copy.deepcopy(stored)
        self.server.send_shortcuts()
        return stored

    def phone_zone_config(self):
        config = self._config or default_config()
        return copy.deepcopy(config.phone_zone)

    def _pinned_portal_config(self):
        from core import pinned_portal
        return pinned_portal.normalise(getattr(self._config, "pinned_portal", {}))

    def _pinned_portal_peers(self):
        if self._config is None:
            return []
        caps = self._file_peer_caps()
        incoming, outgoing = set(self.server.links()), set(self.sender.peers_up())
        peers = self.book.peers()
        hide = getattr(self._config, "hide_addresses", False)
        rows = []
        for entry in peers:
            peer = protocol.read_id(entry.get("id"))
            if peer is not None:
                name = peerlist.label_for(peers, peer_id=entry["id"], hide=True) if hide else entry.get("name")
                rows.append(dict(entry, id=peer, name=name, connected=peer in incoming or peer in outgoing,
                                 caps=caps.get(peer, ())))
        return rows

    def _pinned_portal_allowed(self, *, explain=False):
        try:
            reason = self._phone_zone_allowed(explain=True)
        except TypeError:
            reason = None if self._phone_zone_allowed() else tr("Files cannot be sent while input is in use.")
        if reason is not None:
            return reason if explain else False
        try:
            if _NATIVE_PLATFORM == "win32":
                safe = bool(desktop_win._on_default_desktop())
                return (None if safe else tr("Files cannot be sent while this screen is locked.")) if explain else safe
            if sys.platform.startswith("linux"):
                if platform_parts.WAYLAND:
                    from pinned_portal_qt import placement_available
                    if not placement_available():
                        return tr("Pinned portals are unavailable on this Wayland desktop.") if explain else False
                safety = getattr(self, "_pinned_session_safety", None)
                if safety is None and not getattr(self, "_closing", False):
                    from pinned_portal_safety import SessionSafety
                    safety = self._pinned_session_safety = SessionSafety()
                    safety.start()
                if safety is not None and getattr(safety, "_observation", None) == (False, float("-inf")):
                    deadline = time.monotonic() + 0.35
                    while getattr(safety, "_observation", None) == (False, float("-inf")) and time.monotonic() < deadline:
                        time.sleep(0.01)
                safe = bool(safety is not None and safety.safe())
                return (None if safe else tr("Files cannot be sent while this screen is locked.")) if explain else safe
        except Exception:
            return tr("Files cannot be sent while this screen is locked.") if explain else False
        return tr("Files cannot be sent while this screen is locked.") if explain else False

    def _pinned_portal_offer(self, peer, paths):
        from core import pinned_portal
        if not self._pinned_portal_allowed() or not any(
                row["id"] == peer and row["eligible"] for row in pinned_portal.desktops(self._pinned_portal_peers())):
            return None
        return self.files.offer(peer, paths, regular_files_only=True)

    def _pinned_portal_policy(self):
        from core import pinned_portal
        if getattr(self, "_pinned_policy", None) is None:
            self._pinned_policy = pinned_portal.Controller(self._pinned_portal_offer, self._pinned_portal_peers,
                self._pinned_portal_config, allowed=self._pinned_portal_allowed, capacity=self._phone_zone_capacity)
        return self._pinned_policy

    def _pinned_portal_state(self):
        from core import pinned_portal
        from pinned_portal_qt import placement_available, xwayland_candidate
        from phone_zone_qt import displays
        config = self._pinned_portal_config()
        supported = placement_available()
        target = getattr(self, "pinned_portal_target", None)
        reason = getattr(target, "unavailable_reason", "")
        if not supported and not reason:
            reason = (tr("Checking pinned portal placement on this Wayland desktop…") if xwayland_candidate()
                      else tr("Pinned portals are unavailable on this Wayland desktop."))
        return dict(config=config, peers=pinned_portal.desktops(self._pinned_portal_peers()),
                    displays=displays(self._phone_zone_session_ids, self._phone_zone_session_screen_refs),
                    supported=supported, reason="" if supported else reason,
                    text=self._pinned_portal_policy().status()["text"])

    def _set_pinned_portal(self, *, author=True, **changes):
        from core import pinned_portal
        if self._config is None or set(changes) - set(pinned_portal.DEFAULT_CONFIG):
            return False
        previous = self._config.pinned_portal
        self._config.pinned_portal = pinned_portal.normalise({**previous, **changes})
        if not self._persist():
            self._config.pinned_portal = previous
            return False
        setup = getattr(self, "paired_setup", None)
        if author and setup is not None:
            setup.portal_changed(pinned_portal.normalise(previous), self._config.pinned_portal)
        self._tick_pinned_portal()
        return True

    def _tick_pinned_portal(self):
        from pinned_portal_qt import create_target, xwayland_candidate
        config = self._pinned_portal_config()
        if self._closing:
            return
        if sys.platform.startswith("linux"):
            safety = getattr(self, "_pinned_session_safety", None)
            if config["enabled"] or config["receive_enabled"]:
                if safety is None:
                    from pinned_portal_safety import SessionSafety
                    safety = self._pinned_session_safety = SessionSafety()
                safety.start()
            elif safety is not None:
                safety.stop()
        if getattr(self, "pinned_portal_target", None) is None and (config["enabled"] or config["receive_enabled"]
                                                                 or xwayland_candidate()):
            self.pinned_portal_target = create_target(self._pinned_portal_policy(), self._pinned_portal_config,
                lambda: self._set_pinned_portal(enabled=False, receive_enabled=False))
        if getattr(self, "pinned_portal_target", None) is not None:
            self.pinned_portal_target.refresh()
            self.pinned_portal_target.received(self.files.snapshot())
        if (self._settings_window_active() and hasattr(self, "pinned_portal_settings")
                and self.pinned_portal_settings.isVisible()):
            self.pinned_portal_settings.refresh()

    def phone_zone_state(self):
        from phone_zone_qt import displays
        config = self.phone_zone_config()
        screens = displays(self._phone_zone_session_ids, self._phone_zone_session_screen_refs)
        _chosen, fallback = phone_zone.selection(config, screens)
        return {"config": config, "displays": screens, "fallback": fallback,
                "supported": OWN_PLATFORM == "windows" and _NATIVE_PLATFORM == "win32"}

    def set_phone_zone(self, **changes):
        if not self._mobile_unlocked():
            return False
        if self._config is None or set(changes) - {"enabled", "screen_id", "position", "size"}:
            return False
        previous = self._config.phone_zone
        self._config.phone_zone = phone_zone.normalise({**previous, **changes})
        if not self._persist():
            self._config.phone_zone = previous
            return False
        return True

    def _phone_zone_peers(self):
        outgoing = set(self.sender.peers_up())
        incoming = set(self.server.links())
        live_caps = self._file_peer_caps()
        entries = []
        for entry in self.book.peers():
            if entry.get("in_use", True) is not True:
                continue
            peer = protocol.read_id(entry.get("id"))
            if peer is None:
                continue
            caps = live_caps.get(peer, frozenset())
            entries.append({"id": peer, "name": entry.get("name") or tr("Phone"),
                            "platform": entry.get("platform", ""), "port": entry.get("port"),
                            "connected": peer in outgoing or peer in incoming, "caps": caps})
        return entries

    def _phone_zone_allowed(self, *, explain=False):
        reason = None
        if self._closing:
            reason = ""
        elif self.sender.redirecting or self.sender.owner is not None:
            reason = "controlling"
        elif self.server.owner is not None:
            reason = "controlled"
        elif self.sender.full_screen_app:
            reason = "full_screen"
        elif self.sender.crossing_paused:
            reason = "paused"
        elif self.sender.edges_held:
            reason = "crossing"
        elif self.file_drag is not None and (self.file_drag.handing_off or self.file_drag.native_running.is_set()):
            reason = "drag"
        if not explain:
            return reason is None
        if reason is None:
            return None
        from core.i18n import tr
        def peer_name(ident):
            if isinstance(ident, str) and ident:
                return ident
            label_of = getattr(self, "_label_of", None)
            if callable(label_of):
                label = label_of(ident)
                if label and label != tr("another computer"):
                    return label
            labels = getattr(self, "_labels_by_id", None)
            if isinstance(labels, dict) and ident in labels:
                return labels[ident]
            book = getattr(self, "book", None)
            if book is not None and callable(getattr(book, "peers", None)):
                from core import protocol
                for entry in book.peers():
                    if entry.get("id") == ident or protocol.read_id(entry.get("id")) == ident:
                        if entry.get("name"):
                            return str(entry["name"])
            return ""
        if reason == "controlling":
            name = peer_name(self.sender.owner)
            return (tr("Files cannot be sent while you are controlling {name}.").format(name=name)
                    if name else tr("Files cannot be sent while you are controlling another computer."))
        if reason == "controlled":
            name = peer_name(self.server.owner)
            return (tr("Files cannot be sent while {name} is controlling this screen.").format(name=name)
                    if name else tr("Files cannot be sent while another computer is controlling this screen."))
        if reason == "full_screen":
            return tr("Files cannot be sent while a full-screen app is in front.")
        if reason == "paused":
            return tr("Files cannot be sent while crossing is paused.")
        if reason == "crossing":
            return tr("Files cannot be sent while a crossing is in progress.")
        if reason == "drag":
            return tr("Files cannot be sent while a file drag is in progress.")
        return tr("Files cannot be sent while input is in use.")

    def _phone_zone_capacity(self):
        return sum(item.get("state") not in TERMINAL for item in self.files.snapshot()) < 4

    def _phone_zone_offer(self, peer, paths):
        if not self._mobile_unlocked() or not self._phone_zone_allowed() or not any(
                entry.get("id") == peer and entry.get("platform") in ("ios", "android")
                and entry.get("port") == 0 and entry.get("connected")
                and "files_v1" in entry.get("caps", ()) for entry in self._phone_zone_peers()):
            raise RuntimeError(tr("Pair a phone and connect it to send files. Open Mobile."))
        caps = self._file_peer_caps().get(peer, frozenset())
        if "files_v1" not in caps:
            raise RuntimeError("This phone is no longer available for file transfer")
        return self.files.offer(peer, paths, regular_files_only=True)

    def _phone_zone_receipt(self, decision):
        if getattr(self, "files_page", None) is not None and decision.get("state") == "sent":
            self.files_page.send_note.setText(tr(decision.get("text", "")))

    def _identify_screens(self) -> None:
        self._displays_changed()
        tiles = {**self._config.layout, **ways.derive_layout(self._crossing_view_settings(), gap=0),
                 **self.atlas_canvas.tiles}
        self._on_identify_screens(display_numbers(tiles.get(self._config.machine_id)))
        self._identify_badge_serial = getattr(self, "_identify_badge_serial", 0) + 1
        serial = self._identify_badge_serial
        self.atlas_canvas.set_identifying(True)
        QTimer.singleShot(3000, self, lambda s=serial: (
            self.atlas_canvas.set_identifying(False)
            if getattr(self, "_identify_badge_serial", 0) == s else None))
        for peer, caps in self._peer_caps().items():
            if "identify_screens" in caps:
                self._send_to(peer, protocol.identify_screens_msg(display_numbers(tiles.get(protocol.id_text(peer)))))

    def _receive_identify_screens(self, peer, labels) -> None:
        if isinstance(peer, bytes):
            peer = protocol.id_text(peer)
        if peer in {entry.get("id") for entry in peerlist.desktops(self.book.peers())}:
            self.bridge.identify.emit(labels)

    def _on_identify_screens(self, labels) -> None:
        self._refresh_own_displays()
        displays = self._own_displays()
        if displays and set(labels) != set(displays):
            physical = {key: ({"x": rect.x, "y": rect.y, "w": rect.width, "h": rect.height}
                              if not isinstance(rect, dict) else rect) for key, rect in displays.items()}
            labels = display_numbers({"x": 0, "y": 0, "w": 160, "h": 100, "displays": physical})
        self.identify_screens.show_numbers(labels, displays)

    def _desk_messages(self, desk: dict, caps) -> list:
        if "profiles" not in caps:
            return []
        envelope = self._same_state()
        return [protocol.settings_msg(settings_sync.for_capabilities(
            settings_sync.desk_message_data(envelope, frame), caps)) for frame in profiles.frames(desk)]

    def _carry_desk(self, outcome, *, source=None) -> None:
        source_id = protocol.read_id(source) if isinstance(source, str) else source
        self._publish_desk(outcome["settings"])
        for peer, caps in self._peer_caps().items():
            desk = outcome["forward"] if peer != source_id else outcome["answer"]
            if desk:
                for message in self._desk_messages(desk, caps):
                    self._send_to(peer, message)

    def _publish_desk(self, settings=None) -> None:
        """Send every desk register changed since the last publish, whatever changed it: a crossing
        event, a pairing, a peer removed, a load that reconciled. Receivers ignore one they hold."""
        if settings is None:
            try:
                with app_config.SETTINGS_LOCK:
                    settings = app_config.load_settings(self.config_path)
            except (OSError, ValueError, app_config.SettingsFileError):
                LOGGER.exception("could not read the settings to publish the desk")
                return
        desk = profiles.desk_message(settings)
        # The first publish sends the whole desk: it is what any linked peer was last told.
        held, self._desk_published = getattr(self, "_desk_published", {}), desk
        paths = profiles.changed_paths(held, desk)
        if paths:
            changed = profiles.desk_message({"crossing_desk": desk}, paths)
            for peer, caps in self._peer_caps().items():
                for message in self._desk_messages(changed, caps):
                    self._send_to(peer, message)

    def _announce(self, peer: bytes) -> list:
        """What this PC tells a peer on every new link (section 3): the side it holds for the peer,
        once one has been set; the peers it may send to, when it may send to this one; and its
        Same on all machines state. On the link's thread."""
        if self._config is None:
            return []
        if any(protocol.read_id(item.get("id")) == peer and item.get("port") == 0 for item in self.book.peers()):
            return []
        self._profile_last_heard[protocol.id_text(peer)] = time.time()
        known_caps = self._peer_caps()
        capable = self._layout_capable()
        with app_config.SETTINGS_LOCK:
            settings = app_config.load_settings(self.config_path)
            held_settings = copy.deepcopy(settings)
            for entry in settings["peers"]:
                known = known_caps.get(protocol.read_id(entry.get("id")))
                if known is not None:
                    entry["caps"] = sorted(known)
            outcome = crossing_state.link_up(
                settings, protocol.id_text(peer), platform=app_config.CROSSING_PLATFORM, own_displays=self._own_displays(),
                now=time.time(), capable=capable)
            outcome["changed"] = outcome["settings"] != held_settings
            # The opening link sends the returned list after this callback; sending its
            # picture here would overtake the arrangement, especially for a gap peer.
            carry = dict(outcome, tell=[ident for ident in outcome["tell"] if ident != protocol.id_text(peer)],
                         send_picture=False)
            self._carry_crossing(carry, source=protocol.id_text(peer), redraw=False, phase="persist")
        # The sends take the responder's lock, so they leave the settings lock first.
        self._carry_crossing(carry, source=protocol.id_text(peer), redraw=False, phase="notify")
        if outcome["send_picture"]:
            self._send_same(source=peer, layout_only=True)
        peers = outcome["settings"]["peers"]
        entry = next((item for item in peers if protocol.read_id(item.get("id")) == peer), None)
        if entry is None:
            return []
        messages = []
        author = protocol.read_id(entry.get("side_by")) or protocol.read_id(self._config.machine_id)
        if (entry["id"] in outcome["tell"] or entry["id"] in self._layout_capable()) and author is not None:
            messages.append(protocol.arrangement_v6(
                entry.get("side") or "right", int(entry.get("side_set_at", 0)), author,
                way_back=ways.has_way(outcome["settings"], entry["id"]),
                way_back_by=protocol.read_id(ways.way_back_by(outcome["settings"], entry["id"]))))
        if entry.get("in_use", True) is True and entry.get("send"):
            others = [protocol.read_id(ident) for ident in peerlist.paired_ids(
                peers, exclude=protocol.id_text(peer))]
            messages.append(protocol.paired_msg(others))
        if entry.get("port") != 0 and set(self._peer_caps().get(peer, ())) & {"settings", "layout"}:
            messages.append(protocol.settings_msg(settings_sync.for_capabilities(
                self._same_state(), self._peer_caps().get(peer, ()), own_id=self._config.machine_id)))
        messages.extend(self._desk_messages(profiles.desk_message(outcome["settings"]),
                                            self._peer_caps().get(peer, ())))
        return messages

    def _receiver_arrival(self, peer, edge, x, y, current):
        self.bridge.arrived.emit(arrival_method(edge, self._driver_platform(peer)),
                                 edge or '', float(x), float(y), peer or '', current)

    def _driver_platform(self, peer) -> str:
        """Use the arrival's authenticated peer: current ownership may already have changed."""
        if peer is None:
            return ""
        text = protocol.id_text(peer) if isinstance(peer, bytes) else peer
        return next((peer.get("platform") or "" for peer in self._peer_entries if peer.get("id") == text), "")

    def _identity(self) -> dict:
        """This machine as a `hello` and a `welcome` say it (section 2)."""
        config = self._config or default_config()
        name = machine_name(config.name)
        caps = [cap for cap in ("clipboard", "clipboard_image", "clipboard_v2", "gestures", "media_keys", "text", "settings", "design_sync", "layout", "profiles", "desk_zone_registers_v1", "displays", "display_peer_v1", "file_drag_v1" if getattr(self, "file_drag", None) else "ping_rtt", "phone_layout_v1", "files_v1", "files_v2", "desktop_context_v1", protocol.DESKTOP_ACTION_CAPABILITY, "identify_screens", "motion_path")
                if not (cap in ("gestures", "desktop_context_v1") and OWN_PLATFORM == "linux")
                and not (cap in ("text", protocol.DESKTOP_ACTION_CAPABILITY) and platform_parts.WAYLAND)]
        if (getattr(config, "headless_viewer_enabled", False)
                and isinstance(getattr(config, "headless_session", None), dict)
                and config.headless_session
                and (not sys.platform.startswith("linux") or platform_parts.WAYLAND or _X11_THREADS_READY)):
            caps.append(protocol.HEADLESS_DISPLAY_CAPABILITY)
        if getattr(self, "audio_service", None) is not None and self.audio_service.offered:
            caps.extend(("audio_follow_v1", "audio_refusal_v1",
                         protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY,
                         protocol.AUDIO_PLAY_ON_CAPABILITY))
            if getattr(self.audio_service, 'sound_limit', '') == 'windows_11_required':
                caps.append(protocol.WINDOWS_11_SOUND_CAPABILITY)
        if getattr(self, 'video_service', None) is not None:
            caps.append('video-v1')
        stream = getattr(self, 'screen_stream_service', None)
        if stream is not None and (stream.can_source() or stream.can_view()):
            caps = stream.capabilities(caps)
        if pointer_style_overlay.supported():
            caps.append("pointer_style")
        caps.append(protocol.CROSSING_HOLD_CAPABILITY)
        touchpad = getattr(self, "_precision_touchpad_source", None)
        if touchpad is not None and touchpad.qualified and touchpad.promoted is not None:
            caps.append(protocol.SCROLL_PHASES_CAPABILITY)
        caps.append("physical_display_v1")
        caps.append(input_blocked.CAPABILITY)
        caps.append(protocol.CAPS_CASE_CAPABILITY)
        caps.append(protocol.INPUT_LANGUAGE_CAPABILITY)
        caps.append(protocol.CLIPBOARD_FILE_PASTE_CAPABILITY)
        caps.append(protocol.SHARED_POINTER_CAPABILITY)
        caps.append(protocol.WIDE_RESISTANCE_CAPABILITY)
        caps.extend((protocol.SETUP_ONCE_CAPABILITY, protocol.MEDIA_SETUP_CAPABILITY))
        if getattr(getattr(self, "groups", None), "capability_available", False):
            caps.append(group_runtime.CAPABILITY)
        if getattr(getattr(self, 'book', None), 'node_session', None) is not None:
            caps.append(app_config.node_mode.CAPABILITY)
        return {
            "id": protocol.read_id(config.machine_id) or b"",
            "name": name,
            "platform": OWN_PLATFORM,
            "app": VERSION[:32] if VERSION.isascii() and VERSION.isprintable() else "dev",
            # A swipe has no shortcut every Linux desktop shares, so Linux does not offer gestures.
            # The portal keymap cannot type Unicode absent from the active layout.
            "caps": feature_flags.headless_capabilities(caps),
            "port": self._settings_port,
        }

    def _zones(self) -> list:
        try:
            return self.book.zones()
        except (ConfigError, OSError):
            return []

    def _set_same(self, on: bool) -> None:
        """Turning it on carries this PC's Crossing and Design across, each value under its own
        stamp, so the latest choice of each wins wherever it was made; off, each end keeps what it
        has. Either way the Mac follows, now if a link is up, else when one next comes up."""
        if self._config is None:
            return
        if getattr(self, "_save_pending", False):
            self._persist()
        config = self._config
        # Each value keeps the stamp it held, never the new one: turning it on or off changes no value.
        held = settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by)
        config.same_stamps = settings_sync.stored_stamps(held)
        if on and not config.same_groups:
            config.same_groups = list(settings_sync.ALL_GROUPS)
        if not on:
            config.same_groups = []
        config.same_on_both = bool(on)
        config.same_set_at = settings_sync.policy_stamp(
            config.same_set_at, time.time(),
            stamps=config.same_stamps, design_set_at=config.design_set_at)
        config.same_by = config.machine_id
        self._persist()
        self._send_same()
        if not on:
            self._apply_followed_design(force=True)
        self._show_same()

    def _mobile_peers(self):
        if not feature_flags.PHONE_FEATURES:
            return []
        if self._config is None:
            return []
        raw_live = self.server.links() if self.server is not None else set()
        live = raw_live if isinstance(raw_live, (set, frozenset, list, tuple)) else set()
        result = []
        for peer in self.book.peers():
            if not peer.get("in_use", True) and not peerlist.is_phone(peer):
                continue
            known = self.server.caps_of(protocol.read_id(peer.get("id"))) if self.server is not None else ()
            caps = list(known) if isinstance(known, (set, frozenset, list, tuple)) else []
            result.append(dict(peer, connected=peer.get("in_use", True) is True and protocol.read_id(peer.get("id")) in live, caps=caps))
        return result

    def _mobile_unlocked(self):
        from core import mobile_access
        try:
            settings = self._window_settings()
            return not getattr(self, "_window_settings_stale", False) and mobile_access.paired(settings)
        except (OSError, ValueError, app_config.SettingsFileError):
            return False

    def _mobile_file_allowed(self, peer):
        return not self._files_phone_target(peer.hex()) or self._mobile_unlocked()

    def _mobile_status(self):
        phones = [row for row in self._mobile_peers() if row.get("platform") in ("ios", "android") and row.get("port") == 0]
        if not phones:
            return N_("Pair a phone to use this") if self._mobile_unlocked() else N_("Not paired")
        if not any(row.get("connected") for row in phones):
            return N_("Paired · offline")
        return N_("Paired")

    def _pair_mobile(self):
        if not feature_flags.PHONE_FEATURES:
            self._select_page("overview")
            return
        if self._pairing_open and getattr(self, "_pairing_owner", "computer") == "phone":
            if self._page != "mobile":
                self._select_page("mobile")
            self.pocket_pairing.refresh_button.setFocus()
            return
        if self._pairing_open and self.pairing is not None:
            self.pairing.cancel_pairing()
            self.pairing.cancel_nearby()
        self._pairing_owner = "phone"
        self._pairing_open = True
        self._select_page("mobile")
        self.sheet.hide()
        self.machines.set_pairing_open(False)
        self.mobile_page.set_pairing_open(True)
        label = tr("Pair another phone" if self._mobile_unlocked() else "Pair a phone")
        self.mobile_page.pair_button.setText(label)
        self.mobile_page.pair_button.setAccessibleName(label)
        self._refresh_phone_offer()

    def _refresh_phone_offer(self):
        if not feature_flags.phone_qr_enabled():
            self.pocket_pairing.set_offer(None, note=tr("Phone pairing codes are unavailable."))
            return
        service = self.pairing
        if service is None or service.error:
            self.pocket_pairing.set_offer(None, note=tr("Pairing is unavailable. Check Readiness, then refresh pairing codes."))
            return
        self._pairing_owner = "phone"
        self._pairing_open = True
        service.cancel_nearby()
        service.cancel_pairing()
        try:
            service.begin_pairing()
        except pairing.PairingError:
            self.pocket_pairing.set_offer(None, note=tr("Pairing could not start. Check Readiness, then refresh pairing codes."))
            return
        self._code_address = self._pairing_address()
        self._refresh_pairing()

    def _refresh_phone_codes(self):
        if not feature_flags.phone_qr_enabled():
            self.pocket_pairing.set_offer(None, note=tr("Phone pairing codes are unavailable."))
            return
        service = self.pairing
        if service is None or service.error:
            self.pocket_pairing.set_offer(None, note=tr("Pairing is unavailable. Check Readiness, then refresh pairing codes."))
            return
        address = getattr(self, "_code_address", "")
        hidden = self._hide_addresses()
        code = service.code if service is not None else None
        inner = service.qr_text(address) if code and address and not hidden else None
        note = tr("Computer names and addresses are hidden. Change address privacy in Computers → Connection to show live pairing codes.") if hidden else ''
        if not code and service.outcome == "known":
            note = tr("This computer still remembers the phone. Remove the pairing on both devices, then scan a new code.")
        elif not code and service.outcome == "known_there":
            note = tr("Pocket may still remember this computer. Remove the pairing on both devices, then scan a new code.")
        elif not code and service.outcome not in (None, "expired", "paired"):
            note = tr("Pairing ended. Refresh pairing codes to try again.")
        self.pocket_pairing.set_offer(inner, service.seconds_left if code else 0,
                                     code if code and not hidden else '', address if not hidden else '', note)

    def _close_phone_pairing(self) -> None:
        if not self._pairing_open or getattr(self, "_pairing_owner", "computer") != "phone":
            return
        self._pairing_open = False
        if self.pairing is not None:
            self.pairing.cancel_pairing()
            self._cancel_nearby()
        self._cancel_code()
        self.sheet.setVisible(False)
        self.machines.set_pairing_open(False)
        label = tr("Pair another phone" if self._mobile_unlocked() else "Pair a phone")
        self.mobile_page.pair_button.setText(label)
        self.mobile_page.pair_button.setAccessibleName(label)
        self.pocket_pairing.set_offer(None)
        self.mobile_page.set_pairing_open(False)

    def _on_phone_layout(self, peer, message):
        if not feature_flags.PHONE_FEATURES:
            return
        self.mobile_page.handle_legacy_message(peer, message)
        self._refresh_mobile_page_if_visible()

    def _on_reverse_offers_changed(self) -> None:
        """A phone offered control, or its offer was accepted or ended: the open Mobile page's
        row follows at once, not at the next timed refresh."""
        if (getattr(self, "_page", None) == "mobile" and self.isVisible() and not self.isMinimized()
                and hasattr(self, "mobile_page")):
            self.mobile_page.refresh_reverse_controls()

    def _refresh_mobile_page_if_visible(self) -> None:
        if (getattr(self, "_page", None) == "mobile" and self.isVisible() and not self.isMinimized()
                and hasattr(self, "mobile_page")):
            self._refresh_mobile_connection_order()

    def _refresh_mobile_connection_order(self, *, refresh_settings=True):
        self._window_settings(force=refresh_settings)
        unlocked = self._mobile_unlocked()
        was_paired = self.mobile_access_page._paired
        self.mobile_access_page.refresh()
        self.phone_machines.setVisible(unlocked)
        if getattr(self, 'phone_video_feature', None) is not None:
            self.phone_video_feature.view.setVisible(unlocked)
        if not unlocked:
            if was_paired or getattr(self, '_mobile_was_unlocked', False):
                self._close_phone_pairing()
            if self._page == "mobile":
                self._set_inspector_source("", "mobile-download")
        self._mobile_was_unlocked = unlocked
        label = tr("Pair another phone" if unlocked else "Pair a phone")
        self.mobile_page.pair_button.setText(label)
        self.mobile_page.pair_button.setAccessibleName(label)

    def _node_management(self, peer):
        import node_shell_qt
        from core import node_receiver_runtime as node_mode
        if self._config is None or portable_runtime.enabled():
            return
        previous = getattr(self, '_node_management_window', None)
        if previous is not None:
            previous.close()
        if not hasattr(self, '_node_parent_state'):
            self._node_parent_state = node_mode.ParentState(self._config.machine_id)
        self._node_management_window = node_shell_qt.ManagementWindow(
            self.config_path, peer, self._node_parent_state,
            send=lambda target, message: self._send_to(protocol.read_id(target), message), parent=self)
        window = self._node_management_window
        def released(*_args):
            if getattr(self, '_node_management_window', None) is window:
                self._node_management_window = None
        window.destroyed.connect(released)
        self._node_management_window.show()

    def _on_settings(self, peer: str, data) -> None:
        """A peer's settings message, over either link. Its state stands only when it is newer than
        this PC's; then its values replace the shared ones here, and it goes on to every other peer
        that takes it, which stops the first time it meets a copy it already holds."""
        if self._config is None or any(entry.get("id") == peer and entry.get("port") == 0 for entry in self.book.peers()):
            return
        from core import node_receiver_runtime as node_mode
        if not hasattr(self, '_node_parent_state'):
            self._node_parent_state = node_mode.ParentState(self._config.machine_id)
        if self._node_parent_state.receive(peer, data):
            if protocol.peer_id_text(peer) in self._node_parent_state.nodes:
                self._share_node_preferences(protocol.peer_id_text(peer))
            panel = getattr(self, '_node_management_window', None)
            if panel is not None:
                panel.refresh()
            return
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            LOGGER.exception("Settings from a peer could not be applied")
            return
        if app_config.node_mode.management_active(settings):
            return
        if settings_sync.settle_clock(settings, data, self._config.machine_id):
            try:
                app_config.write_settings(self.config_path, settings)
            except (ConfigError, OSError):
                LOGGER.exception("The corrected settings times could not be saved")
                return
            held = app_config.config_from_dict(app_config._flat_from_settings(settings))
            self._config = replace(self._config, same_set_at=held.same_set_at, same_stamps=held.same_stamps,
                                   design_set_at=held.design_set_at)
            self._send_same()
        config = self._config
        taken = settings_sync.arrived(data, config.same_set_at, TRIGGER_KEYS, by_here=config.same_by,
                                      current_groups=config.same_groups)
        policy_groups = settings_sync.arrival_groups(data, config.same_groups) if taken is not None else config.same_groups
        policy_on = taken[0] if taken is not None else config.same_on_both
        current_names = settings_sync.names_from_settings(settings)
        updates, own_name = settings_sync.names_arrived(
            data, current_names, self._config.machine_id,
            current_groups=config.same_groups, policy_groups=policy_groups if policy_on else (),
        )
        names_changed = settings_sync.apply_names(settings, updates)
        if names_changed and self.same_undo.live("names"):
            self.same_undo.clear()
            self.same_undo_timer.stop()
        name_snapshot = None
        if names_changed:
            labels_changed = any(current_names.get(ident, {}).get("label", "") != entry["label"]
                                 for ident, entry in updates.items())
            name_snapshot = settings_sync.same_snapshot(
                self._config.same_groups, settings_sync.pc_values(self._config), value_groups=(), names=current_names,
            ) if labels_changed else None
            if name_snapshot is not None:
                settings["same_before_sync"] = name_snapshot
            try:
                app_config.write_settings(self.config_path, settings)
            except (ConfigError, OSError):
                LOGGER.exception("Names from a peer could not be saved")
                return
            if own_name is not None:
                self._config = replace(self._config, name=own_name)
                if self.isVisible() and not self.isMinimized():
                    self.own_name_label.setText(self._own_display_name(own_name))
                else:
                    self._settings_ui_dirty = True
            visible = self.isVisible() and not self.isMinimized()
            self._refresh_peers(refresh_ui=visible)
            if not visible:
                self._settings_ui_dirty = True
            self._refresh_tray_directions()
            self._refresh_tray_machines()
        source_id = protocol.read_id(peer)
        if source_id is not None and "profiles" in self._peer_caps().get(source_id, ()):
            desk_state = profiles.read_desk_state(
                data, capabilities=self._peer_caps().get(source_id, ()))
            if desk_state is not None:
                event_args = self._crossing_event_args()
                linked = event_args["live"](peer)
                active = desk_state.get("active")
                entry = ways._entry(settings, peer)
                held = settings.get("crossing_desk", {}).get("active")
                if (linked and entry is not None and entry.get("allow_drive") is True and active is not None
                        and active["value"] != profiles.active_id(settings) and profiles._pair(active) > profiles._pair(held)):
                    self._flush_profile_edits()
                with app_config.SETTINGS_LOCK:
                    outcome = crossing_state.desk_arrived(
                        app_config.load_settings(self.config_path), desk_state, source=peer,
                        linked=linked, **event_args)
                    self._profile_last_heard[peer] = None
                    self._carry_crossing(outcome, source=peer, phase="persist")
                self._carry_crossing(outcome, source=peer, phase="notify")
        if isinstance(data, dict) and "desk" in data:
            data = {key: value for key, value in data.items() if key != "desk"}
            if not any(key in data for key in ("crossing", "design", "names", "layout", "design_sync")):
                return
        if source_id is not None and "layout" in self._peer_caps().get(source_id, ()):
            layout_state = settings_sync.read_layout_state(data)
            if layout_state is not None:
                event_args = self._crossing_event_args()
                with app_config.SETTINGS_LOCK:
                    outcome = crossing_state.receive_picture(
                        app_config.load_settings(self.config_path), layout_state, source=peer,
                        own_displays=self._own_displays(), **event_args)
                    self._carry_crossing(outcome, source=peer, arrived=data, phase="persist")
                self._carry_crossing(outcome, source=peer, arrived=data, phase="notify")
        was_design_on = settings_sync.group_on(self._config, "design")
        state = settings_sync.read_design_state(data, TRIGGER_KEYS)
        if state is not None:
            held = self._design_states.get(peer)
            if held is None or settings_sync.design_arrived(state, held["set_at"], held["by"]):
                self._design_states[peer] = state
        source = protocol.read_id(peer)
        # Key by key, a value is taken only when its own stamp is newer than the
        # one held here, and the whole state, newer or not, decides only on, off and the groups.
        merged = settings_sync.merge(
            data, self._config.same_stamps, self._config.same_set_at, TRIGGER_KEYS, by_here=self._config.same_by,
            on_here=self._config.same_on_both, current_groups=self._config.same_groups,
            designs_here=self._config.crossing_designs, own_id=self._config.machine_id,
        )
        policy = merged["policy"] if merged is not None else None
        values, taken = {}, False
        if merged is not None and merged["values"]:
            values, conflict = ways.shared_trigger_values({"peers": self.book.peers()}, merged["values"])
            if conflict is not None:
                self._show_trigger_conflict(conflict)
            # A value kept here over a clash is not taken: counted, every copy of the message would be
            # taken again and sent on, round three machines for ever.
            taken = any(values.get(key) == value for key, value in merged["values"].items())
        if merged is not None and (policy is not None or taken):
            old_groups = settings_sync.normalise_groups(self._config.same_groups)
            before_values = settings_sync.pc_values(self._config)
            if self.same_undo.live() and settings_sync.undo_ended_by(self.same_undo.group, merged):
                self.same_undo.clear()
                self.same_undo_timer.stop()
            snapshot = settings_sync.snapshot_for_arrival(
                data, self._config.same_set_at, TRIGGER_KEYS, self._config.same_by,
                old_groups, before_values, applied_values=values, merged=merged,
            )
            if snapshot is not None:
                if name_snapshot is not None:
                    snapshot["names"] = name_snapshot["names"]
                    snapshot.pop("selection_only", None)
                try:
                    settings = app_config.load_settings(self.config_path)
                    settings["same_before_sync"] = snapshot
                    app_config.write_settings(self.config_path, settings)
                except (ConfigError, OSError):
                    LOGGER.exception("Settings from a peer could not be applied")
                    return
            config = replace(self._config, crossing_methods=list(self._config.crossing_methods),
                             crossing_edge_parts=list(self._config.crossing_edge_parts))
            # Every key's stamp is fixed before the whole state's moves; a value taken brings its own,
            # unless the local trigger was kept over it.
            held = settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by)
            held.update({key: stamp for key, stamp in merged["stamps"].items()
                         if key in values and values[key] == merged["values"][key]})
            config.same_stamps = settings_sync.stored_stamps(held)
            if policy is not None:
                config.same_groups = list(merged["groups"])
                config.same_on_both = merged["on"]
                config.same_set_at = policy[1]
                config.same_by = data.get("by", "") if isinstance(data.get("by"), str) else ""
            if values:
                design_stamp = settings_sync.design_change_stamp(
                    settings_sync.pc_values(config), values, config.design_set_at,
                    state, config.machine_id,
                )
                settings_sync.apply_pc(config, values)
                if design_stamp is not None:
                    config.design_set_at = design_stamp["set_at"]
                    config.design_by = design_stamp["by"]
            try:
                app_config.validate_config(config)
            except ConfigError:
                LOGGER.exception("Settings from a peer could not be applied")
                return
            self._config = config
            self._same_seen = self._same_fields()
            self._design_seen = self._design_fields()
            if not self._persist():
                return
            LOGGER.info("Settings from a peer applied (same on all machines %s)", "on" if config.same_on_both else "off")
            self.sender.update_config(config)
            self._configure_trigger(config)
            self._reflect_config(config)
            self._show_same()
            forwarded = dict(data)
            forwarded["design_sync"] = self._same_state()["design_sync"]
            self._send_same(source=source, data=forwarded)
        elif names_changed:
            self._send_same(source=source, data=data)
        if merged is not None and merged["answer"]:
            # This PC holds a value newer than the sender's: its own state is how the sender learns it.
            self._send_same()
        if policy is not None and was_design_on and not settings_sync.group_on(self._config, "design"):
            self._apply_followed_design(force=True)
        elif state is not None:
            self._apply_followed_design()
        if state is not None:
            self._refresh_design_follow()

    def _sign_in_module(self) -> QWidget:
        if sys.platform.startswith("linux") and portal.sandboxed():
            from flatpak_startup_qt import FlatpakStartupModule
            self._flatpak_startup = FlatpakStartupModule()
            return self._flatpak_startup
        module = widgets.Module(tr("At sign-in"))
        self.logon_switch = widgets.Switch(tr("Start Beamer when you sign in"))
        self.logon_switch.setFont(theme.font(theme.TYPE["body"]))
        exe = autostart_win.installed_exe()
        account_known = True
        try:
            can_start = exe is not None and autostart_win.can_run_for_current_user()
        except OSError:
            LOGGER.exception("Could not identify the signed-in account")
            can_start = False
            account_known = False
        import admin_mode
        try:
            admin_on = admin_mode.enabled()
        except OSError:
            admin_on = False
        enabled = False
        try:
            enabled = exe is not None and autostart_win.is_enabled()
        except OSError:
            LOGGER.exception("Could not read the logon task")
        self.logon_switch.setChecked(enabled)
        self.logon_switch.setEnabled(exe is not None and (can_start or enabled))
        self.logon_switch.toggled.connect(self._set_start_at_logon)
        module.body.addWidget(self.logon_switch)
        if exe and not account_known:
            hint = tr("Windows could not identify the signed-in account, so start at sign-in is unavailable.")
        elif exe and not can_start:
            hint = tr("Start at sign-in needs Beamer to run as the signed-in account.")
        elif enabled:
            hint = (tr("Starts in the tray when you sign in, as administrator.") if admin_on
                    else tr("Starts in the tray when you sign in, without an administrator prompt."))
        elif exe:
            hint = (tr("When enabled, Beamer starts in the tray as administrator.") if admin_on
                    else tr("When enabled, Beamer starts in the tray with your normal permissions."))
        else:
            hint = tr("Only the installed app can start at sign-in.")
        self.logon_hint = widgets.label(hint, "note", wrap=True)
        module.body.addWidget(self.logon_hint)
        return module

    def _startup_state(self):
        startup = getattr(self, "_flatpak_startup", None)
        if startup is not None:
            return N_("Unknown") if startup.confirmed is None else N_("On") if startup.confirmed else N_("Off")
        return N_("On") if self.logon_switch.isChecked() else N_("Off")

    def _set_start_at_logon(self, enabled: bool) -> None:
        exe = autostart_win.installed_exe()
        if exe is None:
            return
        try:
            autostart_win.set_enabled(enabled, exe)
        except OSError as exc:
            LOGGER.warning("Could not change the logon task: %s", exc)
            self.logon_switch.blockSignals(True)
            self.logon_switch.setChecked(not enabled)
            self.logon_switch.blockSignals(False)
            self.logon_hint.setText(tr("Windows refused: {error}").format(error=tr(str(exc))))
            return
        import admin_mode
        try:
            admin_on = admin_mode.enabled()
        except OSError:
            admin_on = False
        if enabled:
            hint = (tr("Starts in the tray when you sign in, as administrator.") if admin_on
                    else tr("Starts in the tray when you sign in, without an administrator prompt."))
        else:
            hint = (tr("When enabled, Beamer starts in the tray as administrator.") if admin_on
                    else tr("When enabled, Beamer starts in the tray with your normal permissions."))
        self.logon_hint.setText(hint)

    # -- Crossing -----------------------------------------------------------------------------

    def _crossing_page(self, layout, current: Config) -> None:
        self.crossing_document = layout.parentWidget().parentWidget()
        self.crossing_computers = widgets.Module(tr("Computers"), heading=True)
        self.crossing_computers.setObjectName("crossing_computers")
        self.crossing_computer_rows = QVBoxLayout()
        self.crossing_computer_rows.setContentsMargins(0, 0, 0, 0)
        self.crossing_computer_rows.setSpacing(4)
        self.crossing_computer_list = QWidget()
        self.crossing_computer_list.setProperty("vernier", "plain")
        self.crossing_computer_list.setLayout(self.crossing_computer_rows)
        self.crossing_computer_scroll = QScrollArea()
        self.crossing_computer_scroll.setAccessibleName(tr("Crossing computers"))
        self.crossing_computer_scroll.setWidgetResizable(True)
        self.crossing_computer_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.crossing_computer_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.crossing_computer_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.crossing_computer_scroll.setMaximumHeight(270)
        self.crossing_computer_scroll.setWidget(self.crossing_computer_list)
        self.crossing_computers.body.addWidget(self.crossing_computer_scroll)
        self.crossing_computer_detail = widgets.label("", "note", wrap=True)
        self.crossing_computers.body.addWidget(self.crossing_computer_detail)
        self.crossing_detail_actions = QWidget()
        self.crossing_detail_actions.setProperty("vernier", "plain")
        detail_actions = QHBoxLayout(self.crossing_detail_actions)
        detail_actions.setContentsMargins(0, 0, 0, 0)
        self.crossing_rename = QPushButton(tr("Rename"))
        self.crossing_leave = QPushButton(tr("Leave out"))
        self.crossing_rename.clicked.connect(self._rename_selected_crossing)
        self.crossing_leave.clicked.connect(self._toggle_selected_crossing)
        detail_actions.addWidget(self.crossing_rename)
        detail_actions.addWidget(self.crossing_leave)
        detail_actions.addStretch(1)
        self.crossing_computers.body.addWidget(self.crossing_detail_actions)
        self.crossing_pair_button = QPushButton(tr("Pair a computer"))
        self.crossing_pair_button.setToolTip(tr("Add a computer before setting up crossings to it."))
        self.crossing_pair_button.clicked.connect(lambda: self._select_page("computers"))
        self.crossing_computers.body.addWidget(self.crossing_pair_button)
        self.crossing_computer_hint = widgets.label(
            tr("Select a computer to see its displays and crossing settings."), "note-quiet", wrap=True)
        self.crossing_computers.body.addWidget(self.crossing_computer_hint)
        layout.addWidget(self.crossing_computers)
        self.crossing_mode_module = widgets.Module(tr("Switch between computers using"), heading=True)
        self.crossing_mode_buttons = {}
        self.crossing_mode_group = QButtonGroup(self.crossing_mode_module)
        self.crossing_mode_group.setExclusive(True)
        mode_row = QHBoxLayout()
        for mode, label in (("edges", N_("Edges and shortcut")),
                            ("shortcut", N_("Shortcut only"))):
            button = QPushButton(tr(label))
            button.setProperty("vernier", "choice")
            button.setCheckable(True)
            self.crossing_mode_group.addButton(button)
            button.clicked.connect(lambda _checked=False, value=mode: self._set_crossing_mode(value))
            mode_row.addWidget(button)
            self.crossing_mode_buttons[mode] = button
        self.crossing_mode_module.body.addLayout(mode_row)
        if feature_flags.BEAM_ENABLED:
            self.crossing_mode_module.body.addWidget(widgets.label(
                tr("Local wrap and desktop actions can still use screen edges."), "note", wrap=True))
        layout.addWidget(self.crossing_mode_module)
        self.crossing_wrap_module = widgets.Module(tr("This PC's own screen"), heading=True)
        self.crossing_wrap_switch = widgets.Switch(tr("Wrap the pointer on this screen"))
        self.crossing_wrap_switch.toggled.connect(self._set_local_wrap)
        self.crossing_wrap_module.body.addWidget(self.crossing_wrap_switch)
        self.crossing_wrap_display = QComboBox()
        self.crossing_wrap_display.setAccessibleName(tr("Display for wrap round"))
        self.crossing_wrap_display.currentIndexChanged.connect(
            lambda _index: self._reflect_local_wrap(self._profile_settings(),
                pages_win.crossing_view_state(1 + len(peerlist.desktops(self._peer_entries)),
                    profiles.runtime_mode(self._profile_settings()))))
        self.crossing_wrap_display_row = widgets.FormRow(
            widgets.label(tr("Display"), "key"), self.crossing_wrap_display)
        self.crossing_wrap_module.body.addWidget(self.crossing_wrap_display_row)
        self.crossing_wrap_module.body.addWidget(widgets.label(
            tr("Leave one side and come back in on the opposite side of this display."), "note", wrap=True))
        self.crossing_wrap_sides_row = QWidget()
        self.crossing_wrap_sides_row.setProperty("vernier", "plain")
        wrap_sides = QHBoxLayout(self.crossing_wrap_sides_row)
        wrap_sides.setContentsMargins(0, 0, 0, 0)
        self.crossing_wrap_sides = {}
        self.crossing_wrap_group = QButtonGroup(self.crossing_wrap_module)
        self.crossing_wrap_group.setExclusive(True)
        for key, label in (("horizontal", N_("Left and right")), ("vertical", N_("Top and bottom"))):
            button = QPushButton(tr(label))
            button.setCheckable(True)
            self.crossing_wrap_group.addButton(button)
            button.clicked.connect(lambda _checked=False, value=key: self._set_local_wrap_sides(value))
            wrap_sides.addWidget(button)
            self.crossing_wrap_sides[key] = button
        self.crossing_wrap_module.body.addWidget(self.crossing_wrap_sides_row)
        self.crossing_wrap_note = widgets.label("", "note", wrap=True)
        self.crossing_wrap_module.body.addWidget(self.crossing_wrap_note)
        layout.addWidget(self.crossing_wrap_module)
        self.crossing_wrap_summary = widgets.label("", "note-quiet", wrap=True)
        layout.addWidget(self.crossing_wrap_summary)
        from zone_painter import PaintedZoneEditor
        self.crossing_zone_module = widgets.Module(tr("Painted zones"), heading=True)
        self.crossing_zone_editor = PaintedZoneEditor(
            self, self._zone_editor_context, self._save_zone_document)
        self.crossing_zone_editor.canvas.on_tool_reset = lambda: self._set_crossing_tool("select")
        self.crossing_zone_editor.canvas.padlockToggled.connect(self._toggle_screen_lock)
        self.crossing_zone_module.body.addWidget(self.crossing_zone_editor)
        layout.addWidget(self.crossing_zone_module)
        intro = widgets.label("", "note", wrap=True)
        self.profile_intro = intro
        intro.setMaximumWidth(560)
        # A VBox measures capped labels at the full column width, losing a wrapped line.
        intro_module = QWidget()
        intro_module.setProperty("vernier", "plain")
        self.crossing_intro_module = intro_module
        intro_line = QHBoxLayout(intro_module)
        intro_line.setContentsMargins(0, 0, 0, 0)
        intro_line.addWidget(intro, 1)
        intro_line.addStretch()
        layout.addWidget(intro_module)
        self.own_screens_module = self._own_screens_module(current)
        layout.addWidget(self.own_screens_module)
        from display_peer_controls import DisplayPeerModule
        self.display_peer_module = DisplayPeerModule(self)
        layout.addWidget(self.display_peer_module)
        feature_ledger.set_available(self.display_peer_module, feature_flags.VM_DISPLAY_ENABLED)
        self.headless_viewer_module = self._headless_viewer_module(current)
        layout.addWidget(self.headless_viewer_module)
        feature_ledger.set_available(self.headless_viewer_module, feature_flags.HEADLESS_ENABLED)
        from virtual_desktop_controls import LocalActionsModule
        self.local_actions_module = LocalActionsModule(self, current.virtual_desktops)
        for choice in (self.local_actions_module.selection, self.local_actions_module.display,
                       self.local_actions_module.action, self.local_actions_module.destination):
            choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        layout.addWidget(self.local_actions_module)
        if not feature_flags.BEAM_ENABLED:
            # Kept built for its saved state; no screen offers it or its permissions while actions are off.
            self.local_actions_module.hide()
        self.ways_module = self._ways_module(current)
        layout.addWidget(self.ways_module)
        self.profile_override_module = self._profile_override_module()
        layout.addWidget(self.profile_override_module)
        self.profile_controls = QWidget()
        self.profile_controls.setProperty("vernier", "plain")
        profile_body = QVBoxLayout(self.profile_controls)
        profile_body.setContentsMargins(0, 0, 0, 0)
        profile_body.setSpacing(10)
        shared_settings = QPushButton(tr("Choose shared crossing settings…"))
        shared_settings.clicked.connect(lambda: (
            self._select_page("readiness"), self._page_ledgers["readiness"].select("settings-sharing")))
        profile_body.addWidget(shared_settings)
        for module in (self.ways_module, self.profile_override_module):
            layout.removeWidget(module)
            profile_body.addWidget(module)
        layout.addWidget(self.profile_controls)
        self.profile_ledger_module = self._profile_ledger_module()
        layout.addWidget(self.profile_ledger_module)
        self.way_home_module = self._way_home_module()
        layout.addWidget(self.way_home_module)
        self.mouse_shortcuts_module = self._mouse_shortcuts_module(current)
        layout.addWidget(self.mouse_shortcuts_module)
        self.pointer_module = self._pointer_module(current)
        layout.addWidget(self.pointer_module)
        desktop = linux_desktop.desktop() if sys.platform.startswith("linux") else ""
        note = (tr("On KDE Plasma, the tray uses the system tray. KWin virtual desktop shortcuts are separate "
                   "from Beamer's shortcut; check their bindings in System Settings → Shortcuts.")
                if desktop == "kde" else tr("On GNOME, the tray needs the AppIndicator extension."))
        self.linux_tray_note = widgets.label(note, "note", wrap=True)
        feature_ledger.set_available(self.linux_tray_note, desktop in ("kde", "gnome"))
        layout.addWidget(self.linux_tray_note)
        self.resistance_module = self._resistance_module(current)
        layout.addWidget(self.resistance_module)
        self.shortcut_module = self._shortcut_module(current)
        layout.addWidget(self.shortcut_module)
        self._reflect_ways()

    def _select_crossing_computer(self, machine: str) -> None:
        self._crossing_selected = machine
        settings = self._profile_settings()
        if profiles.same_ways_on(settings):
            self._edit_profile_machine(machine)
            for peer, button in self._crossing_computer_buttons.items():
                button.setChecked(peer == machine)
            self._reflect_look()
            self._refresh_crossing_computer_detail()
        elif machine != settings.get("machine_id"):
            self._choose_machine(machine)
        else:
            self.atlas_canvas.selected = machine
            for peer, button in self._crossing_computer_buttons.items():
                button.setChecked(peer == machine)
            self._reflect_ways()
            self._reflect_look()
            self._refresh_crossing_computer_detail()

    def _focus_crossing_layout(self) -> None:
        self.crossing_page.select("crossing-overview", reveal=False)
        self.atlas_canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def _rename_selected_crossing(self) -> None:
        row = getattr(getattr(self, "crossing_ledger", None), "rows", {}).get(
            getattr(self, "_crossing_selected", None))
        if row is not None:
            row.begin_rename()

    def _toggle_selected_crossing(self) -> None:
        row = getattr(getattr(self, "crossing_ledger", None), "rows", {}).get(
            getattr(self, "_crossing_selected", None))
        if row is not None:
            row.leave.click()

    def _zone_editor_context(self):
        settings = self._profile_settings()
        local = settings.get("machine_id", "")
        computer = self._profile_machine()
        viewed = profiles.view_settings(settings, computer) if computer != local else settings
        labels = {local: tr("This PC")}
        entries = peerlist.desktops(settings.get("peers", []))
        labels.update({entry["id"]: peerlist.label_for(entries, peer_id=entry["id"], hide=self._hide_addresses())
                       or tr("Another computer")
                       for entry in entries if entry.get("id")})
        targets = ([entry["id"] for entry in entries if entry.get("id") != computer]
                   if computer == local else [local] + [entry["id"] for entry in entries
                                                          if entry.get("id") != computer])
        displays = []
        if computer == local:
            for index, (display, rect) in enumerate(sorted(self._own_displays().items(), key=lambda item:
                    (0, int(item[0])) if str(item[0]).isdigit() else (1, str(item[0]))), start=1):
                width, height = rect.width, rect.height
                screen = next((screen for screen in QApplication.instance().screens()
                    if screen.geometry().getRect() == (rect.x, rect.y, rect.width, rect.height)), None)
                ratio = float(screen.devicePixelRatio()) if screen is not None else 1.0
                width_px, height_px = round(width * ratio), round(height * ratio)
                displays.append((str(display), screen.name() if screen else
                    tr("Display {number}").format(number=index), width_px, height_px, None))
        else:
            tile = ways.derive_layout(viewed, gap=0).get(computer, {})
            display_map = tile.get("displays", {})
            for index, (display, data) in enumerate(sorted(display_map.items(), key=lambda item:
                    (0, int(item[0])) if str(item[0]).isdigit() else (1, str(item[0]))), start=1):
                if not isinstance(data, dict):
                    continue
                width = data.get("width_px", data.get("w", 0))
                height = data.get("height_px", data.get("h", 0))
                displays.append((str(display), data.get("name") or
                    tr("Display {number}").format(number=index), width, height,
                    data.get("notch_span")))
        from core import desk_zones, edge_segments
        automatic = []
        for zone in viewed.get("zones", []):
            side = zone.get("side") or next((entry.get("side") for entry in viewed.get("peers", [])
                                             if entry.get("id") == zone.get("peer")), "")
            automatic.append(dict(zone, side=side))
        editor = getattr(self, "crossing_zone_editor", None)
        document = editor._document(settings) if editor is not None else desk_zones.normalise(None)
        automatic = desk_zones.mask_automatic_zones(automatic, document, computer)
        # Identify screens' numbers come from the arranged geometry, which the override below drops.
        atlas = {peer: dict(tile, display_numbers=display_numbers(tile)) if tile.get("displays") else dict(tile)
                 for peer, tile in getattr(getattr(self, "atlas_canvas", None), "tiles", {}).items()}
        atlas[computer] = dict(atlas.get(computer, {}), displays={ident: {"width_px": width,
            "height_px": height, "notch_span": notch} for ident, _label, width, height, notch in displays})
        atlas = {peer: dict(tile, linked=peer == local or self._live(peer)) for peer, tile in atlas.items()}
        return {"settings": settings, "computer": computer, "displays": displays,
                "targets": targets, "labels": labels,
                "atlas": atlas, "select_computer": self._select_crossing_computer,
                "screen_locked": self._screen_locked,
                "runtime_zones": automatic,
                "clear_drawing_from_map": self._clear_drawing_from_map,
                "read_only": self._profile_read_only()}

    def _save_zone_document(self, document):
        return self._profile_event(crossing_state.set_zone_document, document)

    def _set_crossing_tool(self, tool):
        if self._selected_screen_locked() and tool != "select":
            tool = "select"
        if tool != "clear":
            self._clear_hint_peer = None
        self.crossing_tool_buttons[tool].setChecked(True)
        easy = bool(getattr(self.atlas_canvas, "easy_mode", False))
        arranging = getattr(self.crossing_page, "arranging", False) and not easy
        if tool in ("draw", "redraw") and arranging:
            self.crossing_page.arrange_button.setChecked(False)
            return
        self.atlas_canvas.set_clear_mode(tool == "clear" and arranging)
        self.atlas_canvas.set_reset_mode(tool == "reset" and arranging)
        self.crossing_zone_editor._set_mode("clear-drawing" if tool == "clear" and not arranging else
                                            "clear" if tool == "reset" else
                                            tool if tool in ("select", "draw", "redraw") else "select")
        if getattr(self.crossing_page, "showing_advanced_edges", False):
            self.crossing_zone_editor.canvas.setFocus(Qt.FocusReason.OtherFocusReason)
        if tool == "clear":
            hint = (self._empty_clear_hint()
                    or tr("Clear: click a computer to remove its drawn crossing path."))
            self.crossing_zone_editor.heading.setText(hint)
        elif tool != "redraw":
            # Redraw keeps the editor's own heading, which says how to redraw.
            self.crossing_zone_editor.heading.setText(tr("Choose an action, then drag along an edge."))
        if hasattr(self, "atlas_canvas_hint"):
            self.atlas_canvas_hint.setText(
                tr(ways.MAP_HELP))

    def _screen_locked(self, computer, display):
        return profiles.screen_locked(self._profile_settings(), computer, display)

    def _selected_screen_locked(self):
        editor = getattr(self, "crossing_zone_editor", None)
        canvas = getattr(editor, "canvas", None)
        return canvas is not None and self._screen_locked(canvas.computer, canvas.display)

    def _toggle_screen_lock(self, computer, display):
        """A screen tile's padlock: lock or unlock that one screen in the active profile."""
        locked = not self._screen_locked(computer, display)
        if not self._profile_event(crossing_state.set_screen_lock, computer, display, locked):
            return
        self.crossing_zone_editor.refresh_context()
        canvas = self.crossing_zone_editor.canvas
        if locked and (computer, display) == (canvas.computer, canvas.display):
            self._set_crossing_tool("select")
        self._refresh_crossing_tools()
        self._reflect_ways()

    def _touching_peer_for_edge(self, display, side, scope="whole"):
        """Return the active peer touching `(display, side, scope)` on this machine's Easy map, if any."""
        from core import drawn as core_drawn
        own_id = self.atlas_canvas._own_id()
        own_tile = self.atlas_canvas.tiles.get(own_id)
        if not isinstance(own_tile, dict):
            return None
        target_span = desk_zones.EASY_SPANS.get(scope, [0.0, 1.0])
        best = None
        for peer, tile in self.atlas_canvas.tiles.items():
            if peer == own_id or peer in self.atlas_canvas.shelf_ids:
                continue
            for screen, contact, _target in ways.display_contacts(own_tile, tile):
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

    def _easy_shell_options(self):
        if platform_parts.WAYLAND or not feature_flags.edge_actions_enabled():
            return []
        try:
            import shell_windows
            from core import shell_targets
            live = shell_windows.windows(wayland=False)
            settings = self._profile_settings()
            doc = profiles.effective_zone_document(settings)
            machine = settings.get("machine_id", "")
            saved = [{"action": "shell", "shell": z["job"]["shell"]}
                     for z in doc["zones"] if (z.get("job") or {}).get("kind") == "shell"
                     and z.get("computer") == machine]
            targets, choices = shell_targets.choices(live, saved)
            return [(label, targets[opt]) for opt, label in choices if opt in targets]
        except Exception:
            return []

    def _desktop_edges(self):
        if not platform_parts.WAYLAND or self._profile_remote():
            return None
        import portal_edges
        return portal_edges.current()

    def _corner_crosses(self, edges, corner, display=None) -> bool:
        return edges is None or any(edges.corner_crosses(key, corner)
                                    for key in ([display] if display is not None else self._own_displays() or {"0": None}))

    def _open_easy_edge_popover(self, display, kind, target_id, part, global_point):
        if self._profile_read_only():
            return
        prev = getattr(self, "_easy_edge_popover", None)
        if prev is not None:
            prev.close()
        settings = self._profile_settings()
        own_id = self.atlas_canvas._own_id() or settings.get("machine_id", "")
        if not own_id:
            return
        doc = profiles.effective_zone_document(settings)
        own_tile = self.atlas_canvas.tiles.get(own_id, {})
        separate = self.atlas_canvas._separate_screens(own_tile)
        numbers = display_numbers(own_tile)
        custom_name = profiles.screen_name(settings, own_id, display, tile=own_tile)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        computer_label = self.atlas_canvas.labels.get(own_id, tr("This PC"))
        peers = [(peer, self.atlas_canvas.labels.get(peer, tr("Another computer")))
                 for peer in self.atlas_canvas.tiles
                 if peer != own_id and peer not in self.atlas_canvas.shelf_ids]
        if kind == "edge":
            whole_state = desk_zones.easy_part_job(doc, own_id, display, target_id, "whole")
            initial_scope = part if whole_state.get("status") == "mixed" else "whole"
        else:
            initial_scope = None

        def can_cross(scope):
            edges = self._desktop_edges()
            if edges is None:
                return True
            if kind == "corner":
                return edges.corner_crosses(display, target_id)
            return kind != "edge" or edges.crosses(display, target_id, desk_zones.EASY_SPANS[scope or "whole"])

        def touching_for_scope(scope):
            if kind != "edge":
                return None
            return self._touching_peer_for_edge(display, target_id, scope or "whole")

        def current_for_scope(scope):
            fresh = profiles.effective_zone_document(self._profile_settings())
            if kind == "edge":
                state = desk_zones.easy_part_job(fresh, own_id, display, target_id, scope or "whole")
            elif kind == "corner":
                state = desk_zones.easy_corner_job(fresh, own_id, display, target_id)
            else:
                state = desk_zones.easy_notch_job(fresh, own_id, display)
            # A saved action job reads as Blocked while actions are off; the saved zone is not touched.
            return dict(state, job=action_gate.shown_job(state["job"])) if "job" in state else state

        def pick_automatic(scope):
            if kind == "edge":
                touching = touching_for_scope(scope)
                self._profile_event(crossing_state.easy_set_edge, display, target_id,
                                    scope or "whole", clear=True, touching_peer=touching)
            elif kind == "corner":
                self._profile_event(crossing_state.easy_set_corner, display, target_id, clear=True)
            else:
                self._profile_event(crossing_state.easy_set_notch, display, clear=True)

        def pick_job(scope, job):
            if kind == "edge":
                self._profile_event(crossing_state.easy_set_edge, display, target_id,
                                    scope or "whole", job)
            elif kind == "corner":
                self._profile_event(crossing_state.easy_set_corner, display, target_id, job)
            else:
                self._profile_event(crossing_state.easy_set_notch, display, job)

        def clear_active_edge():
            try:
                self.atlas_canvas.set_active_edge(None)
            except RuntimeError:
                pass

        import easy_edge_popover
        self.atlas_canvas.set_active_edge((display, kind, target_id, initial_scope))
        popover = easy_edge_popover.EasyEdgePopover(
            self,
            kind=kind,
            target_id=target_id,
            display=display,
            display_label=screen_label,
            computer_label=computer_label,
            initial_scope=initial_scope or "whole",
            peers=peers,
            can_cross=can_cross,
            touching_for_scope=touching_for_scope,
            current_for_scope=current_for_scope,
            shell_options=self._easy_shell_options(),
            locked=self._screen_locked(own_id, display),
            multi_screen=separate,
            on_pick_automatic=pick_automatic,
            on_pick_job=pick_job,
            on_toggle_lock=lambda: self._toggle_screen_lock(own_id, display),
            on_scope_changed=lambda sc: self.atlas_canvas.set_active_edge((display, kind, target_id, sc)),
            on_closed=clear_active_edge,
            zoom=self._ui_zoom,
        )
        self._easy_edge_popover = popover
        popover.show_beside(global_point)

    def _begin_screen_rename(self, machine, display) -> None:
        cp = getattr(self, "crossing_page", None)
        if cp is not None and hasattr(cp, "begin_rename"):
            cp.begin_rename(machine, display)

    def _segment_focus_changed(self, focus) -> None:
        cp = getattr(self, "crossing_page", None)
        if cp is not None and hasattr(cp, "segment_bar"):
            cp.segment_bar.sync_from_focus(focus)

    def _segment_edge_context(self, display, side):
        return self.atlas_canvas._touching_spans(display, side)

    def _split_edge_segment(self, display, side, position=None, segment_index=None) -> bool:
        if self._profile_read_only():
            return False
        touching = self._segment_edge_context(display, side)
        ok = self._profile_event(
            crossing_state.split_edge_segment,
            display, side, position,
            segment_index=segment_index, touching=touching,
        )
        if ok:
            self._reflect_ways()
        return bool(ok)

    def _resize_edge_boundary(self, display, side, boundary_index, position) -> bool:
        if self._profile_read_only():
            return False
        touching = self._segment_edge_context(display, side)
        ok = self._profile_event(
            crossing_state.resize_edge_boundary,
            display, side, boundary_index, position,
            touching=touching,
        )
        if ok:
            self._reflect_ways()
        return bool(ok)

    def _merge_edge_boundary(self, display, side, boundary_index) -> bool:
        if self._profile_read_only():
            return False
        touching = self._segment_edge_context(display, side)
        ok = self._profile_event(
            crossing_state.merge_edge_boundary,
            display, side, boundary_index,
            touching=touching,
        )
        if ok:
            self._reflect_ways()
        return bool(ok)

    def _reset_edge_segments(self, display, side) -> bool:
        if self._profile_read_only():
            return False
        ok = self._profile_event(crossing_state.reset_edge_segments, display, side)
        if ok:
            self._reflect_ways()
        return bool(ok)

    def _open_segment_popover(self, display, side, segment_index, global_point):
        if self._profile_read_only():
            return
        prev = getattr(self, "_easy_edge_popover", None)
        if prev is not None:
            prev.close()
        settings = self._profile_settings()
        own_id = self.atlas_canvas._own_id() or settings.get("machine_id", "")
        if not own_id:
            return
        own_tile = self.atlas_canvas.tiles.get(own_id, {})
        separate = self.atlas_canvas._separate_screens(own_tile)
        numbers = display_numbers(own_tile)
        custom_name = profiles.screen_name(settings, own_id, display, tile=own_tile)
        screen_label = custom_name or (tr("Screen {number}").format(number=numbers.get(display, 1)) if separate else "")
        computer_label = self.atlas_canvas.labels.get(own_id, tr("This PC"))
        peers = [(peer, self.atlas_canvas.labels.get(peer, tr("Another computer")))
                 for peer in self.atlas_canvas.tiles
                 if peer != own_id and peer not in self.atlas_canvas.shelf_ids]
        touching = self._segment_edge_context(display, side)
        doc = profiles.effective_zone_document(settings)
        segs = edge_segments.segments_for_edge(
            doc, own_id, display, side,
            touching=touching,
        )
        if not (0 <= segment_index < len(segs)):
            return
        seg = segs[segment_index]
        span = list(seg["span"])

        def touching_for_scope(_scope):
            return edge_segments.touching_peer_for_span(touching, span)

        def current_for_scope(_scope):
            fresh = profiles.effective_zone_document(self._profile_settings())
            fresh_segs = edge_segments.segments_for_edge(
                fresh, own_id, display, side,
                touching=touching,
            )
            if 0 <= segment_index < len(fresh_segs):
                cur = fresh_segs[segment_index]
                if cur.get("automatic"):
                    return {"status": "automatic"}
                return {"status": "override", "job": cur.get("job")}
            return {"status": "automatic"}

        def pick_automatic(_scope):
            touching_peer = edge_segments.touching_peer_for_span(touching, span)
            if len(segs) <= 1 and touching_peer is not None:
                self._reset_edge_segments(display, side)
            else:
                ok = self._profile_event(
                    crossing_state.set_edge_segment,
                    display, side, segment_index, None,
                    automatic=True, touching=touching,
                )
                if ok:
                    self._reflect_ways()

        def pick_job(_scope, job):
            ok = self._profile_event(
                crossing_state.set_edge_segment,
                display, side, segment_index, job,
                automatic=False, touching=touching,
            )
            if ok:
                self._reflect_ways()

        def do_split():
            mid = edge_segments.snap_position((span[0] + span[1]) / 2.0)
            self._split_edge_segment(display, side, mid)

        def do_merge():
            if len(segs) > 1:
                self._merge_edge_boundary(display, side, min(segment_index, len(segs) - 2))

        import easy_edge_popover
        popover = easy_edge_popover.EasyEdgePopover(
            self,
            kind="segment",
            target_id=side,
            display=display,
            display_label=screen_label,
            computer_label=computer_label,
            peers=peers,
            can_cross=lambda _: self.atlas_canvas.segment_crosses(display, side, span),
            touching_for_scope=touching_for_scope,
            current_for_scope=current_for_scope,
            shell_options=self._easy_shell_options(),
            locked=self._screen_locked(own_id, display),
            multi_screen=separate,
            on_pick_automatic=pick_automatic,
            on_pick_job=pick_job,
            on_toggle_lock=lambda: self._toggle_screen_lock(own_id, display),
            on_closed=lambda: None,
            segment_index=segment_index,
            segment_count=len(segs),
            segment_span=span,
            on_split_segment=do_split,
            on_merge_segment=do_merge if len(segs) > 1 else None,
            on_reset_edge=lambda: self._reset_edge_segments(display, side),
            zoom=self._ui_zoom,
        )
        self._easy_edge_popover = popover
        popover.show_beside(global_point)

    def _toggle_advanced_edges(self, enabled: bool, *, confirm: bool = True) -> bool:
        enabled = bool(enabled)
        settings = self._profile_settings()
        if not enabled and confirm and profiles.has_own_custom_zones(settings):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle(tr("Switch back to Easy mode?"))
            box.setText(tr("Switch back to Easy mode?"))
            box.setInformativeText(tr(
                "Your custom edge segments will be paused — not deleted. "
                "If you turn Advanced edges back on later, they will come straight back."))
            proceed = box.addButton(tr("Switch to Easy mode"), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(tr("Keep Advanced edges"), QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is not proceed:
                cp = getattr(self, "crossing_page", None)
                if cp is not None and hasattr(cp, "advanced_edges_switch"):
                    cp.advanced_edges_switch.blockSignals(True)
                    cp.advanced_edges_switch.setChecked(True)
                    cp.advanced_edges_switch.blockSignals(False)
                return False
        ok = self._profile_event(crossing_state.set_advanced_edges, enabled)
        if ok:
            self._reflect_ways()
        return ok

    def _dismiss_advanced_upgrade_notice(self) -> None:
        if self._profile_event(crossing_state.dismiss_advanced_upgrade_notice):
            self._reflect_ways()

    def _reset_custom_zones(self, *, confirm: bool = True) -> bool:
        if self._profile_read_only():
            return False
        if confirm:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(tr("Reset all custom edges?"))
            box.setText(tr("Reset all custom edges?"))
            box.setInformativeText(tr(
                "This permanently resets your custom edge segments. "
                "Automatic touching edges and Easy overrides stay."))
            confirm_btn = box.addButton(tr("Reset custom edges"), QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is not confirm_btn:
                return False
        ok = self._profile_event(crossing_state.reset_custom_zones)
        if ok:
            self._reflect_ways()
        return ok

    def _refresh_crossing_tools(self):
        if not hasattr(self, "crossing_tool_buttons"):
            return
        self.atlas_canvas.refresh_padlocks()
        settings = self._crossing_view_settings()
        full = self._profile_settings()
        view = pages_win.crossing_view_state(1 + len(peerlist.desktops(full.get("peers", []))),
                                             profiles.runtime_mode(full))
        edge_tools = view["one_computer"] or not view["shortcut_only"]
        title = tr("Draw it")
        self.crossing_tool_buttons["draw"].setText(title)
        self.crossing_tool_buttons["draw"].setAccessibleName(title)
        read_only = self._profile_read_only()
        clear_read_only = read_only or self._profile_remote()
        locked = self._selected_screen_locked()
        drawable = edge_tools and not read_only and not locked and bool(self.crossing_zone_editor.display.count())
        self.crossing_tool_buttons["draw"].setEnabled(drawable)
        self.crossing_tool_buttons["redraw"].setEnabled(drawable and bool(self.crossing_zone_editor.canvas.zones))
        editor = self.crossing_zone_editor
        document = profiles.effective_zone_document(full)
        self.crossing_tool_buttons["reset"].setEnabled(
            edge_tools and not read_only and not locked and bool(editor.display.count()))
        self.crossing_tool_buttons["clear"].setEnabled(
            not clear_read_only and not locked and bool(settings.get("peers")))
        # Measure current native chrome after the theme has styled both toolbar groups.
        buttons = tuple(self.crossing_tool_buttons.values())
        for button in buttons:
            button.ensurePolished()
        height = max(button.sizeHint().height() for button in buttons)
        for button in buttons:
            button.setMinimumHeight(height)
        editor.canvas.locked = locked
        self.atlas_canvas.set_desk_zones(document)
        tool = next((key for key, button in self.crossing_tool_buttons.items() if button.isChecked()), "select")
        if tool != "select" and ((not edge_tools and tool != "clear") or read_only
                                  or (tool == "clear" and clear_read_only)
                                  or (tool == "redraw" and not self.crossing_zone_editor.canvas.zones)):
            self._set_crossing_tool("select")
            tool = "select"
        if locked and tool != "select":
            self._set_crossing_tool("select")
            tool = "select"
        if tool == "clear":
            self.crossing_zone_editor.heading.setText(
                self._empty_clear_hint()
                or tr("Clear: click a computer to remove its drawn crossing path."))
        easy = bool(getattr(self.atlas_canvas, "easy_mode", False))
        arranging = getattr(getattr(self, "crossing_page", None), "arranging", False) and not easy
        self.atlas_canvas.set_reset_mode(tool == "reset" and drawable and arranging)

    def _reset_zones_from_map(self, computer: str, display: str) -> None:
        settings = self._profile_settings()
        own = settings.get("machine_id")
        if (self._profile_read_only() or self._screen_locked(computer, display)
                or (computer != own and not profiles.same_ways_on(settings))):
            return
        self._select_crossing_computer(computer)
        editor = self.crossing_zone_editor
        index = next((index for index in range(editor.display.count())
                      if editor.display.itemData(index)[0] == display), -1)
        if index >= 0:
            editor.display.setCurrentIndex(index)
            editor.clear_display()

    @Slot()
    def _refresh_local_zone_runtime(self) -> None:
        if self._config is None:
            return
        config = self._config.virtual_desktops
        if hasattr(self, "local_actions_module") and self.local_actions_module.config != config:
            self.local_actions_module.load_external(config)
        self._sync_local_action_timer()

    def _set_crossing_mode(self, mode: str) -> None:
        if not profiles.same_ways_on(self._profile_settings()):
            return
        self._profile_event(crossing_state.set_crossing_mode, mode)

    def _reflect_crossing_mode(self, settings, view):
        mode = profiles.runtime_mode(settings)
        for value, button in self.crossing_mode_buttons.items():
            button.blockSignals(True)
            button.setChecked(value == mode)
            button.blockSignals(False)
        self.crossing_mode_module.setVisible(not view["one_computer"] and profiles.same_ways_on(settings))

    def _wrap_document(self, settings):
        desk = settings.get("crossing_desk", {})
        profile = desk.get("profiles", {}).get(desk.get("active", {}).get("value"), {})
        register = profile.get("zones", {}) if isinstance(profile, dict) else {}
        return desk_zones.normalise(register.get("value") if isinstance(register, dict) else None)

    def _set_local_wrap(self, enabled: bool) -> None:
        self._write_local_wrap(bool(enabled), getattr(self, "_wrap_side_choice", "horizontal"))

    def _set_local_wrap_sides(self, choice: str) -> None:
        self._wrap_side_choice = choice if choice in ("horizontal", "vertical") else "horizontal"
        if self.crossing_wrap_switch.isChecked():
            self._write_local_wrap(True, self._wrap_side_choice)
        else:
            self._reflect_local_wrap(self._profile_settings(),
                pages_win.crossing_view_state(1 + len(peerlist.desktops(self._peer_entries)),
                    profiles.runtime_mode(self._profile_settings())))

    def _write_local_wrap(self, enabled: bool, choice: str) -> None:
        if self._config is None:
            return
        settings = self._profile_settings()
        computer = settings.get("machine_id", "")
        display = self.crossing_wrap_display.currentData()
        if not display:
            return
        document = self._wrap_document(settings)
        display_data = settings.get("layout", {}).get(computer, {}).get("displays", {}).get(str(display), {})
        updated = desk_zones.local_wrap_document(document, computer, str(display), choice, enabled,
            zone_id=f"wrap-{computer[-24:]}-{display}", notch_span=display_data.get("notch_span"),
            display_width_px=display_data.get("width_px"))
        has_wrap = any(zone["computer"] == computer and zone["display"] == str(display)
                       and (zone.get("job") or {}).get("kind") == "wrap" for zone in updated["zones"])
        if desk_zones.validate(updated) and (not enabled or has_wrap):
            self._save_zone_document(updated)
        else:
            self.profile_note.setText(tr("Wrap round needs a free part of these sides. Remove a zone or choose different sides."))
            self.profile_note.show()
            self.crossing_wrap_switch.blockSignals(True)
            self.crossing_wrap_switch.setChecked(any(
                zone["computer"] == computer and (zone.get("job") or {}).get("kind") == "wrap"
                for zone in document["zones"]))
            self.crossing_wrap_switch.blockSignals(False)

    def _reflect_local_wrap(self, settings, view):
        document = self._wrap_document(settings)
        computer = settings.get("machine_id", "")
        displays = self._own_displays()
        choices = []
        screens = QApplication.screens()
        for display in sorted(displays, key=lambda value: (0, int(value)) if str(value).isdigit()
                              else (1, str(value))):
            index = int(display) if str(display).isdigit() else len(choices)
            rect = displays[display]
            match = next((screen for screen in screens
                          if (screen.geometry().x(), screen.geometry().y(), screen.geometry().width(),
                              screen.geometry().height()) == (rect.x, rect.y, rect.width, rect.height)), None)
            screen = match or (screens[index] if index < len(screens) else None)
            screen_name = screen.name() if screen is not None else ""
            choices.append((str(display), screen_name or tr("Display {number}").format(number=index + 1)))
        prior = self.crossing_wrap_display.currentData() or getattr(self, "_crossing_wrap_display_id", "")
        self.crossing_wrap_display.blockSignals(True)
        self.crossing_wrap_display.clear()
        for display, name in choices:
            self.crossing_wrap_display.addItem(name, display)
        selected = prior if prior in {key for key, _name in choices} else choices[0][0] if choices else ""
        if selected:
            self.crossing_wrap_display.setCurrentIndex(self.crossing_wrap_display.findData(selected))
        self.crossing_wrap_display.blockSignals(False)
        self._crossing_wrap_display_id = selected
        self.crossing_wrap_display_row.setVisible(len(choices) > 1)
        self.crossing_wrap_switch.setEnabled(bool(choices))
        if not selected:
            self.crossing_wrap_switch.blockSignals(True)
            self.crossing_wrap_switch.setChecked(False)
            self.crossing_wrap_switch.blockSignals(False)
            self.crossing_wrap_module.setVisible(view["one_computer"] and feature_flags.BEAM_ENABLED)
            self.crossing_wrap_module.setEnabled(False)
            self.crossing_wrap_sides_row.setVisible(False)
            self.crossing_wrap_summary.setText("")
            self.crossing_wrap_summary.setVisible(False)
            return
        wrap_zones = [zone for zone in document["zones"]
                      if zone["computer"] == computer and zone["display"] == selected
                      and (zone.get("job") or {}).get("kind") == "wrap"]
        wrapped_sides = {piece["side"] for zone in wrap_zones for piece in zone.get("path", [])}
        choice = "vertical" if wrapped_sides and wrapped_sides <= {"top", "bottom"} else "horizontal"
        if wrapped_sides:
            self._wrap_side_choice = choice
        self.crossing_wrap_switch.blockSignals(True)
        self.crossing_wrap_switch.setChecked(bool(wrapped_sides))
        self.crossing_wrap_switch.blockSignals(False)
        display_data = settings.get("layout", {}).get(computer, {}).get("displays", {}).get(str(selected), {})
        choice = getattr(self, "_wrap_side_choice", choice)
        candidate = desk_zones.local_wrap_document(document, computer, str(selected), choice, True,
            zone_id=f"wrap-{computer[-24:]}-{selected}", notch_span=display_data.get("notch_span"),
            display_width_px=display_data.get("width_px"))
        available = any(zone["computer"] == computer and zone["display"] == str(selected)
                        and (zone.get("job") or {}).get("kind") == "wrap" for zone in candidate["zones"])
        note = tr("Wrap round needs a free part of these sides. Remove a zone or choose different sides.")
        self.crossing_wrap_switch.setEnabled(bool(wrapped_sides) or available)
        self.crossing_wrap_switch.setToolTip("" if available else note)
        self.crossing_wrap_note.setText("" if available else note)
        self.crossing_wrap_note.setVisible(not available)
        self.crossing_wrap_sides_row.setVisible(True)
        for value, button in self.crossing_wrap_sides.items():
            button.blockSignals(True)
            button.setChecked(value == choice)
            button.blockSignals(False)
            button.setEnabled(True)
        self.crossing_wrap_module.setVisible(view["one_computer"] and feature_flags.BEAM_ENABLED)
        self.crossing_wrap_module.setEnabled(bool(displays))
        local_zones = [zone for zone in document["zones"] if zone["computer"] == computer]
        extras = []
        if any((zone.get("job") or {}).get("kind") == "wrap" for zone in local_zones):
            extras.append(tr("Wrap zones on this PC remain active"))
        if any((zone.get("job") or {}).get("kind") in ("desktop", "next", "previous")
               for zone in local_zones):
            extras.append(tr("Desktop zones on this PC remain active"))
        self.crossing_wrap_summary.setText(" · ".join(extras) if extras else
                                           tr("No screen-edge zones are active"))
        self.crossing_wrap_summary.setVisible(view["shortcut_only"] and not view["one_computer"]
                                              and feature_flags.BEAM_ENABLED)

    def _refresh_crossing_computers(self, settings, entries):
        local = settings.get("machine_id", "")
        selected = getattr(self, "_crossing_selected", None)
        valid = {local, *(entry.get("id") for entry in entries)}
        if selected not in valid:
            selected = self._chosen_machine() or local
            self._crossing_selected = selected
        while self.crossing_computer_rows.count():
            widget = widgets.take_widget(self.crossing_computer_rows)
            if widget is not None:
                widget.deleteLater()
        self._crossing_computer_buttons = {}
        local_config = self._config or default_config()
        local_uses = tr("Uses Desk") if self._crossing_uses(settings, local) else tr("Uses its own edges")
        rows = [(local, tr("This PC"), tr("This computer"), tr("Input is here"), local_uses,
                 local_config.send_to_mac, local_config.allow_mac_to_drive)]
        for entry in entries:
            ident = entry.get("id")
            if not ident:
                continue
            label = self._shown(peerlist.label_for(entries, peer_id=ident) or tr("Another computer"))
            platform_name = {"windows": tr("Windows"), "macos": tr("macOS"),
                             "linux": tr("Linux")}.get(entry.get("platform"), tr("Computer"))
            status = tr("Connected") if self._profile_live(ident) else tr("Offline, ways kept")
            uses = tr("Uses Desk") if self._crossing_uses(settings, ident) else tr("Uses its own edges")
            rows.append((ident, label, platform_name, status, uses,
                         entry.get("allow_drive", True) is True, entry.get("send", True) is True))
        for ident, label, platform_name, status, uses, drives, driven in rows:
            drives_text = tr("Drives others: On") if drives else tr("Drives others: Off")
            driven_text = tr("Can be driven: On") if driven else tr("Can be driven: Off")
            full_text = f"{label} · {platform_name} · {status} · {uses}"
            tooltip = f"{full_text}. {drives_text}. {driven_text}."
            button = widgets.ElidingActionButton(full_text, tooltip=tooltip)
            button.setProperty("vernier", "choice")
            button.setMaximumWidth(16777215)
            button.setCheckable(True)
            button.setChecked(ident == selected)
            button.setProperty("computer_id", ident)
            button.setAccessibleName(label)
            button.setAccessibleDescription(f"{status}. {uses}. {drives_text}. {driven_text}.")
            button.setToolTip(tooltip)
            button.clicked.connect(lambda _checked=False, machine=ident:
                                    self._select_crossing_computer(machine))
            self.crossing_computer_rows.addWidget(button)
            self._crossing_computer_buttons[ident] = button
        self.crossing_computer_rows.addStretch(1)
        row_height = max((button.sizeHint().height() for button in self._crossing_computer_buttons.values()),
                         default=40)
        list_height = pages_win.crossing_computer_list_height(len(rows), row_height,
                                                               self.crossing_computer_rows.spacing()) + 6
        self.crossing_computer_scroll.setMinimumHeight(list_height)
        self.crossing_computer_scroll.setMaximumHeight(list_height)
        self.crossing_computer_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if len(rows) > 5 else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view = pages_win.crossing_view_state(len(rows), profiles.runtime_mode(settings))
        self.crossing_computers.hide()
        self.crossing_computer_scroll.setVisible(view["computer_list"])
        self.crossing_computer_hint.setVisible(view["computer_list"])
        self.crossing_pair_button.setVisible(view["one_computer"])
        self._refresh_crossing_computer_detail(settings, entries)

    @staticmethod
    def _crossing_uses(settings, machine):
        if not profiles.same_ways_on(settings):
            return False
        status = settings.get("crossing_desk", {}).get("status", {}).get(machine, {}).get("value", {})
        return status.get("in_force") != "own"

    def _refresh_crossing_computer_detail(self, settings=None, entries=None):
        settings = settings or self._profile_settings()
        entries = entries if entries is not None else peerlist.desktops(self._peer_entries)
        machine = getattr(self, "_crossing_selected", None) or settings.get("machine_id", "")
        row = next((entry for entry in entries if entry.get("id") == machine), {})
        if machine == settings.get("machine_id"):
            name = tr("This PC")
            displays = self._own_displays()
            sizes = [f"{display.width} × {display.height}"
                     for display in displays.values() if hasattr(display, "width")]
            platform_name = tr("This computer")
        else:
            entry = next((item for item in entries if item.get("id") == machine), {})
            name = self._shown(peerlist.label_for(entries, peer_id=machine) or tr("Another computer"))
            platform_name = {"windows": tr("Windows"), "macos": tr("macOS"),
                             "linux": tr("Linux")}.get(entry.get("platform"), tr("Computer"))
            tile = ways.derive_layout(settings, gap=0).get(machine, {})
            display_map = tile.get("displays", {})
            sizes = [f"{screen.get('w', 0)} × {screen.get('h', 0)}"
                     for screen in display_map.values() if isinstance(screen, dict)]
        display_text = tr("1 display") if len(sizes) == 1 else tr("{count} displays").format(count=len(sizes))
        if sizes:
            display_text += ": " + ", ".join(sizes)
        use_text = tr("Uses Desk") if self._crossing_uses(settings, machine) else tr("Uses its own edges")
        key_text = row.get("jump_key") or tr("Not set")
        order_text = tr("In switch order") if row.get("shortcut_cycle", True) else tr("Outside switch order")
        active = settings.get("crossing_desk", {}).get("active", {}).get("value")
        metadata = settings.get("crossing_desk", {}).get("profiles", {}).get(active, {}).get(
            "rows", {}).get(machine, {}) or {}
        changed_at = metadata.get("set_at")
        changed_by = metadata.get("by")
        changed = ""
        if changed_at:
            labels = {settings.get("machine_id"): tr("This PC")}
            labels.update({entry.get("id"): peerlist.label_for(entries, peer_id=entry.get("id")) or
                           tr("another computer")
                           for entry in entries})
            author = labels.get(changed_by, tr("another computer"))
            changed = tr("Edges last changed {time} on {computer}").format(
                time=time.strftime("%H:%M", time.localtime(changed_at)), computer=author)
        self.crossing_computer_detail.setText(
            tr("{name} · {platform} · {displays} · {uses}\nJump key: {key} · {order}{changed}").format(
                name=name, platform=platform_name, displays=display_text, uses=use_text,
                key=key_text, order=order_text,
                changed=(" · " + changed) if changed else ""))
        ledger_row = getattr(getattr(self, "crossing_ledger", None), "rows", {}).get(machine)
        actions_visible = machine != settings.get("machine_id") and ledger_row is not None
        self.crossing_detail_actions.setVisible(actions_visible)
        if actions_visible:
            self.crossing_leave.setText(tr("Put back" if ledger_row.left_out else "Leave out"))

    def _own_screens_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Between this PC's own screens"), alpha="crossing-own-screens")
        self.own_screens_switch = widgets.Switch(tr("Add resistance between this computer’s screens"))
        self.own_screens_switch.setChecked(current.own_screens_resistance)
        self.own_screens_switch.toggled.connect(self._set_own_screens_resistance)
        module.body.addWidget(self.own_screens_switch)
        self.own_screens_readout = widgets.label(
            tr("Shared resistance: {value} px").format(value=current.crossing_resistance_px), "note")
        self.own_screens_strip = PushStrip()
        self.own_screens_strip.set_edge("right")
        self.own_screens_strip.set_value(current.crossing_resistance_px)
        self.own_screens_strip.setEnabled(False)
        self.own_screens_switch.toggled.connect(self.own_screens_strip.setVisible)
        self.own_screens_switch.toggled.connect(self.own_screens_readout.setVisible)
        resistance_row = QHBoxLayout()
        resistance_row.setSpacing(12)
        resistance_row.addWidget(self.own_screens_strip, 1)
        resistance_row.addWidget(self.own_screens_readout)
        module.body.addLayout(resistance_row)
        # Shown only once in the module because parentless calls opened a window at launch.
        self.own_screens_readout.setVisible(bool(current.own_screens_resistance))
        self.own_screens_strip.setVisible(bool(current.own_screens_resistance))
        self.own_screens_note = widgets.label(
            tr("No pairing needed. Your full-screen settings apply even with resistance off."),
            "note", wrap=True,
        )
        module.body.addWidget(self.own_screens_note)
        self.own_screens_platform_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.own_screens_platform_note)
        unsupported = bool(platform_parts.WAYLAND)
        if unsupported:
            self.own_screens_platform_note.setText(tr(
                "Local screen seams are unavailable on Wayland because Beamer cannot control pointer movement there. Use an X11 session."
            ))
        else:
            self.own_screens_platform_note.setText(tr("These settings apply only to this computer."))
        for control in (self.own_screens_switch,):
            control.setEnabled(not unsupported)
        self.own_screens_drag_bypass_switch = widgets.Switch(tr("Skip local screen resistance while dragging"))
        self.own_screens_drag_bypass_switch.setChecked(bool(current.own_screens_drag_bypass))
        self.own_screens_drag_bypass_switch.setEnabled(not unsupported)
        self.own_screens_drag_bypass_switch.toggled.connect(self._set_own_screens_drag_bypass)
        module.body.addWidget(self.own_screens_drag_bypass_switch)
        self.own_screens_drag_bypass_note = widgets.label(
            tr("Lets a dragged window slide across this computer's own displays without stopping at the seam."),
            "note", wrap=True,
        )
        module.body.addWidget(self.own_screens_drag_bypass_note)
        return module

    def _headless_viewer_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Fullscreen visits"), alpha="crossing-fullscreen-visits")
        self.headless_viewer_peer = QComboBox()
        self.headless_viewer_output = QComboBox()
        self.headless_viewer_side = QComboBox()
        self.headless_viewer_codec = QComboBox()
        for choice in (self.headless_viewer_peer, self.headless_viewer_output,
                       self.headless_viewer_side, self.headless_viewer_codec):
            choice.setMinimumContentsLength(12)
            choice.setMaximumWidth(320)
        self.headless_viewer_peer.setAccessibleName(tr("Mac computer"))
        self.headless_viewer_output.setAccessibleName(tr("Display the visit on"))
        self.headless_viewer_side.setAccessibleName(tr("Edge on the paired Mac"))
        self.headless_viewer_side.setToolTip(tr("Choose which edge starts the display visit."))
        self.headless_viewer_codec.setAccessibleName(tr("Visit video"))
        self.headless_viewer_codec.addItem(tr("Smooth · HEVC, 60 fps"), "hevc")
        self.headless_viewer_codec.addItem(tr("Compatibility · H.264, 30 fps"), "h264")
        self._refresh_own_displays()
        for side, title in EDGE_CHOICES:
            self.headless_viewer_side.addItem(tr(title), side)
        saved = current.headless_session if isinstance(current.headless_session, dict) else {}
        for choice, key in ((self.headless_viewer_peer, "peer_id"),
                            (self.headless_viewer_output, "source_display"),
                            (self.headless_viewer_side, "side")):
            index = choice.findData(saved.get(key))
            if index >= 0:
                choice.setCurrentIndex(index)
        mode = saved.get("mode")
        codec = mode.get("codec") if isinstance(mode, dict) else None
        index = self.headless_viewer_codec.findData(codec)
        if index >= 0:
            self.headless_viewer_codec.setCurrentIndex(index)
        module.body.addWidget(self._row(widgets.label(tr("Paired Mac"), "key"), self.headless_viewer_peer))
        module.body.addWidget(self._row(widgets.label(tr("Display the visit on"), "key"), self.headless_viewer_output))
        module.body.addWidget(self._row(widgets.label(tr("Edge on the paired Mac"), "key"), self.headless_viewer_side))
        module.body.addWidget(self._row(widgets.label(tr("Visit video"), "key"), self.headless_viewer_codec))
        self.headless_viewer_configure = QPushButton(tr("Set up fullscreen visit"))
        self.headless_viewer_configure.clicked.connect(self._configure_headless_from_controls)
        for choice in (self.headless_viewer_peer, self.headless_viewer_output):
            choice.currentIndexChanged.connect(self._headless_viewer_availability)
        module.body.addWidget(self.headless_viewer_configure)
        self.headless_viewer_switch = widgets.Switch(tr("Allow fullscreen display visits from paired Macs"))
        self.headless_viewer_switch.setChecked(current.headless_viewer_enabled)
        self.headless_viewer_switch.toggled.connect(self._set_headless_viewer_enabled)
        module.body.addWidget(self.headless_viewer_switch)
        module.body.addWidget(widgets.label(tr(
            "HEVC uses GPU decoding at 60 frames per second. H.264 compatibility uses 30 frames per second and may use software decoding on Linux. Both use this display's exact pixels. A visit starts only from an accepted route from the selected paired Mac. Reconnect it after setup."
        ), "note", wrap=True))
        self._refresh_headless_viewer_controls()
        return module

    def _headless_viewer_availability(self, *_args) -> None:
        self.headless_viewer_configure.setEnabled(
            self.headless_viewer_peer.currentData() is not None
            and self.headless_viewer_output.currentData() is not None)

    def _refresh_headless_viewer_controls(self) -> None:
        if not hasattr(self, "headless_viewer_configure"):
            return
        current = self._config or default_config()
        profile = {"machine_id": current.machine_id, "peers": self._peer_entries,
                   "layout": current.layout}
        peers = [(peer["id"], self._profile_machine_name(profile, peer["id"]))
                 for peer in peerlist.desktops(self._peer_entries)
                 if peer.get("platform") == "macos" and protocol.read_id(peer.get("id")) is not None]
        outputs = [(display, tr("Display {number}").format(number=index + 1))
                   for index, display in enumerate(self._own_display_map)]
        saved = current.headless_session if isinstance(current.headless_session, dict) else {}
        for choice, rows, field in ((self.headless_viewer_peer, peers, "peer_id"),
                                    (self.headless_viewer_output, outputs, "source_display")):
            keys = [key for key, _title in rows]
            selected = choice.currentData()
            if selected not in keys:
                selected = saved.get(field)
            if selected not in keys:
                selected = keys[0] if keys else None
            held = [(choice.itemData(index), choice.itemText(index)) for index in range(choice.count())]
            blocked = choice.blockSignals(True)
            try:
                if held != rows:
                    choice.clear()
                    for key, title in rows:
                        choice.addItem(title, key)
                choice.setCurrentIndex(choice.findData(selected))
            finally:
                choice.blockSignals(blocked)
        self._headless_viewer_availability()

    @staticmethod
    def _headless_mode(width, height, codec="hevc"):
        pixels = width * height
        if codec == "h264":
            cadence, profile, rate_bps = 30, "high", 10_000_000
            limits = (("4.2", 2_228_224, 133_693_440), ("5.1", 9_437_184, 251_658_240))
            macroblocks = ((width + 15) // 16) * ((height + 15) // 16)
            macroblock_limits = {"4.2": (8_704, 522_240), "5.1": (36_864, 983_040)}
        elif codec == "hevc":
            cadence, profile, rate_bps = 60, "main", 20_000_000
            limits = (("4.1", 2_228_224, 133_693_440), ("5.1", 8_912_896, 267_386_880),
                      ("5.2", 8_912_896, 534_773_760), ("6.1", 35_651_584, 1_069_547_520),
                      ("6.2", 35_651_584, 2_139_095_040))
            macroblocks = macroblock_limits = None
        else:
            return None
        for level, max_pixels, max_rate in limits:
            if pixels <= max_pixels and pixels * cadence <= max_rate:
                if macroblocks is None or (macroblocks <= macroblock_limits[level][0]
                                           and macroblocks * cadence <= macroblock_limits[level][1]):
                    break
        else:
            return None
        scale = 2 if width % 2 == 0 and height % 2 == 0 else 1
        return {
            "width": width, "height": height,
            "visible": {"x": 0, "y": 0, "width": width, "height": height},
            "scale": scale, "codec": codec, "profile": profile, "level": level,
            "cadence": cadence, "rate_bps": rate_bps,
            "max_access_unit": 4 * 1024 * 1024, "colour": "bt709-sdr420-8",
        }

    def _configure_headless_from_controls(self):
        display = self.headless_viewer_output.currentData()
        expected = self._own_display_map.get(display)
        if expected is None:
            return False
        screens = QApplication.instance().screens()
        matching = []
        for screen in screens:
            geometry = screen.geometry()
            if (geometry.x(), geometry.y(), geometry.width(), geometry.height()) == (
                    expected.x, expected.y, expected.width, expected.height):
                ratio = float(screen.devicePixelRatio())
                matching.append((round(geometry.width() * ratio), round(geometry.height() * ratio)))
        if len(matching) != 1:
            return False
        codec = getattr(self, "headless_viewer_codec", None)
        codec = codec.currentData() if codec is not None else "hevc"
        mode = self._headless_mode(*matching[0], codec=codec)
        if mode is None:
            return False
        config = {
            "role": "viewer", "peer_id": self.headless_viewer_peer.currentData(), "mode": mode,
            "source_display": display, "side": self.headless_viewer_side.currentData(),
            "contact_span": [0, 1], "target_span": [0, 1],
        }
        result = self.install_headless_session(config)
        self.headless_viewer_switch.blockSignals(True)
        self.headless_viewer_switch.setChecked(bool(result))
        self.headless_viewer_switch.blockSignals(False)
        return result

    @staticmethod
    def _row(*items) -> QWidget:
        """Widgets and layouts that show and hide as one row of a module."""
        if len(items) >= 2 and isinstance(items[0], QLabel) and items[0].property("vernier") == "key":
            controls = [item for item in items[1:]
                        if isinstance(item, QLayout) or isinstance(item, QWidget) and not isinstance(item, QLabel)]
            if len(controls) == 1:
                control = controls[0]
                if isinstance(control, QLayout):
                    holder = QWidget()
                    control.setContentsMargins(0, 0, 0, 0)
                    holder.setLayout(control)
                    holder.setMaximumWidth(360)
                    control = holder
                notes = [item for item in items[1:] if isinstance(item, QLabel)]
                return widgets.FormRow(items[0], control, notes)
        row = QWidget()
        row.setProperty("vernier", "plain")
        column = QVBoxLayout(row)
        column.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        for item in items:
            (column.addLayout if isinstance(item, QHBoxLayout) else column.addWidget)(item)
        return row

    def _ways_module(self, current: Config) -> QWidget:
        module = widgets.Module("", heading=True)
        module.eyebrow.hide()
        self.ways_module = module
        self.same_ways_switch = widgets.Switch(tr("Share crossing routes across computers"))
        self.same_ways_switch.toggled.connect(lambda on: self._profile_event(crossing_state.set_same_ways, on))
        # Settings sharing counts Ways with the other groups.
        self.same_ways_switch.setToolTip(settings_sync.switch_tooltip())
        module.body.addWidget(self.same_ways_switch)
        self.profile_off_note = widgets.label(tr("Set every computer's ways from this screen. Turning it on changes nothing until you do; each computer's own ways are kept."), "note", wrap=True)
        module.body.addWidget(self.profile_off_note)
        self.profile_note = widgets.label("", "note-amber", wrap=True)
        self.profile_note.hide()
        module.body.addWidget(self.profile_note)
        self.atlas_canvas = AtlasCanvas(
            on_drop=self._layout_dropped, on_rename=self._rename_canvas_peer,
            on_leave_out=self._canvas_left_out, on_cycle=self._set_shortcut_cycle,
            on_select=self._choose_machine, on_third=self._canvas_third,
            on_edit_machine=self._open_profile_machine)
        self.atlas_canvas.on_hint = self.atlas_canvas.announce
        self.atlas_canvas.on_clear_drawing = self._clear_drawing_from_map
        self.atlas_canvas.on_reset_zones = self._reset_zones_from_map
        self.atlas_canvas.on_tool_reset = lambda: self._set_crossing_tool("select")
        self.atlas_canvas.locked_at = lambda machine, display: profiles.tile_locked(
            self._profile_settings(), machine, self.atlas_canvas.tiles.get(machine), display)
        self.atlas_canvas.on_toggle_lock = self._toggle_screen_lock
        self.atlas_canvas.desktop_edges = lambda: self._desktop_edges()
        self.atlas_canvas.on_easy_click = self._open_easy_edge_popover
        self.atlas_canvas.on_screen_rename = self._begin_screen_rename
        self.atlas_canvas.on_segment_click = self._open_segment_popover
        self.atlas_canvas.on_segment_split = self._split_edge_segment
        self.atlas_canvas.on_segment_resize = self._resize_edge_boundary
        self.atlas_canvas.on_segment_merge = self._merge_edge_boundary
        self.atlas_canvas.on_segment_focus = self._segment_focus_changed
        self.atlas_canvas.setMinimumHeight(260)
        self.atlas_canvas.setMaximumHeight(260)
        self.atlas_canvas.ledger_height = True
        module.body.addWidget(self.atlas_canvas)
        self.atlas_canvas_hint = widgets.label(
            tr(ways.MAP_HELP),
            "note", wrap=True)
        module.body.addWidget(self.atlas_canvas_hint)
        if sys.platform.startswith("linux"):
            module.body.addWidget(widgets.label(tr("Seam crossings need X11 on Linux."), "note", wrap=True))
        self.atlas_legend = QWidget()
        self.atlas_legend.setProperty("vernier", "plain")
        from crossing_ledger import _Flow
        line = _Flow(self.atlas_legend, gap=12)
        for tone, text in (("signal", N_("Crosses")), ("ink_3", N_("Offline, ways kept"))):
            line.addWidget(widgets.label(tr(text), "note-live" if tone == "signal" else "note-quiet"))
        self.identify_button = widgets.ActionButton(tr("Identify screens"))
        self.identify_button.setProperty("vernier", "small")
        self.identify_button.setToolTip(tr("Show screen numbers here and on linked computers that support identification for 3 seconds."))
        self.identify_button.clicked.connect(self._identify_screens)
        self.identify_screens_button = self.identify_button
        self.fit_map_button = widgets.ActionButton(tr("Fit"))
        self.fit_map_button.setProperty("vernier", "small")
        self.fit_map_button.clicked.connect(self.atlas_canvas.fit_map)
        self.match_real_sizes_button = widgets.ActionButton(tr("Match reported screen sizes"))
        self.match_real_sizes_button.setProperty("vernier", "small")
        self.match_real_sizes_button.setToolTip(tr("Sets each screen to its real size. This replaces sizes you typed in."))
        self.match_real_sizes_button.clicked.connect(self._match_real_sizes)
        module.body.insertWidget(module.body.indexOf(self.atlas_canvas) + 1,
                                 self.identify_button, 0, Qt.AlignmentFlag.AlignRight)
        module.body.insertWidget(module.body.indexOf(self.atlas_canvas_hint), self.atlas_legend)
        self.arrangement_module = widgets.Module(tr("Arrange screens"), heading=True)
        for control in (self.crossing_intro_module, self.atlas_canvas, self.identify_button,
                        self.atlas_legend, self.atlas_canvas_hint):
            module.body.removeWidget(control)
            self.arrangement_module.body.addWidget(widgets.detach_widget(control))
        return module

    def _profile_ledger_module(self) -> QWidget:
        from crossing_ledger import CrossingLedger
        module = widgets.Module("", heading=True)
        self.profile_ledger_module = module
        module.eyebrow.setProperty("profile_heading", True)
        self.profile_editing_row = QWidget()
        self.profile_editing_row.setProperty("vernier", "plain")
        editing = QHBoxLayout(self.profile_editing_row)
        editing.setContentsMargins(0, 0, 0, 0)
        editing.setSpacing(6)
        self.profile_editing = widgets.ElidingLabel("")
        self.profile_editing.setProperty("vernier", "body")
        editing.addWidget(self.profile_editing)
        self.profile_back = QPushButton(tr("Back to This PC"))
        self.profile_back.setProperty("vernier", "small")
        self.profile_back.setFlat(True)
        self.profile_back.clicked.connect(lambda: self._edit_profile_machine(self._config.machine_id))
        editing.addWidget(self.profile_back)
        editing.addStretch()
        module.body.addWidget(self.profile_editing_row)
        self.profile_machine_status_row = QWidget()
        self.profile_machine_status_row.setProperty("vernier", "plain")
        machine_status_line = QHBoxLayout(self.profile_machine_status_row)
        machine_status_line.setContentsMargins(0, 0, 0, 0)
        self.profile_machine_status = widgets.label("", "note", wrap=True)
        machine_status_line.addWidget(self.profile_machine_status, 1, Qt.AlignmentFlag.AlignLeft)
        self.profile_remove_unknown = widgets.ActionButton(tr("Remove unavailable routes"))
        self.profile_remove_unknown.setProperty("vernier", "small")
        self.profile_remove_unknown.setToolTip(tr("Remove these unpaired computers from this profile."))
        self.profile_remove_unknown.clicked.connect(self._remove_unknown_profile_peers)
        machine_status_line.addWidget(self.profile_remove_unknown)
        module.body.addWidget(self.profile_machine_status_row)
        self.profile_remote_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.profile_remote_note)
        self.profile_permissions_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.profile_permissions_note)
        self.crossing_ledger = CrossingLedger(self)
        module.body.addWidget(self.crossing_ledger)
        self.ways_explained = widgets.label(edge_segments.editing_help(), "note", wrap=True)
        module.body.addWidget(self.ways_explained)
        return module

    def _profile_override_module(self) -> QWidget:
        module = widgets.Module("", heading=True)
        self.profile_override = module
        self.profile_override_row = QWidget()
        self.profile_override_row.setProperty("vernier", "plain")
        own_line = QHBoxLayout(self.profile_override_row)
        own_line.setContentsMargins(0, 0, 0, 0)
        self.profile_archive_toggle = widgets.ActionButton(tr("Earlier crossing routes"))
        self.profile_archive_toggle.setProperty("vernier", "small")
        self.profile_archive_toggle.setCheckable(True)
        own_line.addWidget(self.profile_archive_toggle)
        own_line.addStretch()
        self.profile_override_row.installEventFilter(self)
        module.body.addWidget(self.profile_override_row)
        self.profile_archive = QWidget()
        self.profile_archive.setProperty("vernier", "plain")
        self.profile_archive_rows = QVBoxLayout(self.profile_archive)
        self.profile_archive_rows.setContentsMargins(0, 0, 0, 0)
        self.profile_archive_toggle.toggled.connect(self._profile_show_archive)
        self.profile_archive.hide()
        module.body.addWidget(self.profile_archive)
        self.profile_load_note = widgets.label(tr("This PC kept the ways set while it ran an older Beamer."), "note-amber", wrap=True)
        self.profile_load_note.hide()
        module.body.addWidget(self.profile_load_note)
        return module

    def _profile_show_archive(self, opened):
        self.profile_archive.setVisible(opened)
        self.profile_archive_toggle.setText(tr("Earlier crossing routes ▴") if opened else tr("Earlier crossing routes ▾"))

    def _way_home_module(self) -> QWidget:
        module = widgets.Module(tr("Way home"), heading=True)
        self.way_home_module = module
        module.eyebrow.setProperty("profile_heading", True)
        self.shake_home_switch = widgets.Switch(tr("Shake to come home"))
        self.shake_home_switch.toggled.connect(lambda on: self._profile_event(crossing_state.set_shake, on))
        module.body.addWidget(self.shake_home_switch)
        from home_pill import support_reason, placement_hint
        self.home_pill_switch = widgets.Switch(tr("Show a return button while this computer is controlled"))
        self.home_pill_switch.setChecked(bool(getattr(self._config, "home_pill", False)))
        reason = support_reason()
        self.home_pill_switch.setEnabled(not reason)
        self.home_pill_switch.setToolTip(reason or placement_hint())
        self.home_pill_switch.toggled.connect(self._set_home_pill)
        module.body.addWidget(self.home_pill_switch)
        if reason:
            module.body.addWidget(widgets.label(reason, "note", wrap=True))
        self.escape_home_switch = widgets.Switch(tr("Press Esc three times to return input"))
        self.escape_home_switch.setChecked(bool(getattr(self._config, "escape_home", False)))
        self.escape_home_switch.toggled.connect(self._set_escape_home)
        module.body.addWidget(self.escape_home_switch)
        self.escape_home_note = widgets.label(
            tr("The first two presses still reach the computer you are controlling. The third brings input home."),
            "note", wrap=True,
        )
        module.body.addWidget(self.escape_home_note)
        self.cursor_centering_label = widgets.label(tr("Pointer landing"), "key", wrap=True)
        self.cursor_centering_choice = widgets.Choice(
            (("off", tr("At the edge")), ("shortcut", tr("Centre after a shortcut")), ("always", tr("Always centre"))),
            columns=3,
            current=getattr(self._config, "cursor_centering", return_edge.CURSOR_CENTERING_DEFAULT),
            on_change=self._set_cursor_centering,
        )
        self.cursor_centering_choice.set_names(tr("Pointer landing"))
        self.cursor_centering_note = widgets.label(
            tr("Place the pointer at the crossed edge, centre it after shortcut switches, or centre it on every arrival."),
            "note", wrap=True,
        )
        module.body.addWidget(self.cursor_centering_label)
        module.body.addWidget(self.cursor_centering_choice.view)
        module.body.addWidget(self.cursor_centering_note)
        self.centre_pointer_on_leave_switch = widgets.Switch(tr("Centre pointer when leaving"))
        self.centre_pointer_on_leave_switch.setChecked(
            bool(getattr(self._config, "centre_pointer_on_leave", return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT))
        )
        self.centre_pointer_on_leave_switch.toggled.connect(self._set_centre_pointer_on_leave)
        self.centre_pointer_on_leave_note = widgets.label(
            tr(
                "Park this computer's pointer in the middle of the screen it left from when control moves away. "
                "Applies only to this computer."
            ),
            "note", wrap=True,
        )
        module.body.addWidget(self.centre_pointer_on_leave_switch)
        module.body.addWidget(self.centre_pointer_on_leave_note)
        self.shake_sensitivity = QComboBox()
        self.shake_sensitivity.setAccessibleName(tr("Shake sensitivity"))
        self.shake_sensitivity.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for value, title in profiles.SHAKE_SENSITIVITY_CHOICES:
            self.shake_sensitivity.addItem(tr(title), value)
        self.shake_sensitivity.activated.connect(self._shake_sensitivity_changed)
        module.body.addWidget(self.shake_sensitivity)
        settings = self._profile_settings()
        self.shake_animation_choice = widgets.Choice(
            (("standard", tr("Standard")), ("cloud-dust", tr("Cloud dust")),
             ("firefly-flick", tr("Firefly flick"))),
            columns=3, current=settings.get("shake_animation", "standard"),
            on_change=self._set_shake_animation,
        )
        module.body.addWidget(widgets.label(tr("Shake the mouse or trackpad left and right a few times while you drive another computer, and input comes straight back to the computer you are using."), "note", wrap=True))
        self.profile_shortcut = widgets.label("", "note", wrap=True)
        self.profile_shortcut.setTextFormat(Qt.TextFormat.RichText)
        self.profile_shortcut.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.profile_shortcut.linkActivated.connect(self._profile_open_shortcut)
        module.body.addWidget(self.profile_shortcut)
        module.body.addWidget(widgets.label(tr("Push back the way you came: where an edge leads back to This PC"), "note", wrap=True))
        self.profile_no_return = widgets.label("", "note", wrap=True)
        self.profile_no_return.setProperty("profile_warning", True)
        module.body.addWidget(self.profile_no_return)
        return module

    def _profile_open_shortcut(self) -> None:
        # The shortcut is this PC's own setting: its module is unavailable while another machine's
        # ways are being viewed, so the link comes back to this PC first.
        if self._config is not None and getattr(self, "_profile_viewed", None) not in (None, self._config.machine_id):
            self._edit_profile_machine(self._config.machine_id)
        self._select_page("crossing")
        self.crossing_page.select("keyboard-shortcut")
        shortcut = self.same_checks["shortcut"]
        shortcut.setFocus()
        area = shortcut.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            area.ensureWidgetVisible(shortcut)

    def _set_shake_animation(self, value: str) -> None:
        if value not in ("standard", "cloud-dust", "firefly-flick") or self._config is None:
            return
        previous = self._config.shake_animation
        self._config.shake_animation = value
        if not self._persist():
            self._config.shake_animation = previous
            self.shake_animation_choice.set_value(previous)
        self._reflect_look()

    def _mouse_shortcuts_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Mouse shortcuts"), heading=True, alpha="crossing-mouse-shortcuts")
        self.mouse_back_home_switch = widgets.Switch(tr("Back button brings input home"))
        self.mouse_forward_cycle_switch = widgets.Switch(tr("Forward button steps through connected computers"))
        for key, switch in (("mouse_back_home", self.mouse_back_home_switch),
                            ("mouse_forward_cycle", self.mouse_forward_cycle_switch)):
            switch.setChecked(getattr(current, key))
            switch.toggled.connect(lambda on, key=key: self._set_mouse_shortcut(key, on))
            module.body.addWidget(switch)
        module.body.addWidget(widgets.label(tr("This PC only. While its mouse is away, enabled buttons are reserved for Beamer. At Home, or when sending keyboard only, they work normally. Forward follows the map order, then returns Home; it does not change your keyboard shortcut."), "note", wrap=True))
        if platform_parts.WAYLAND:
            module.body.addWidget(widgets.label(tr("On Wayland, mouse shortcuts work only while portal capture is active."), "note", wrap=True))
        return module

    def _set_mouse_shortcut(self, key: str, on: bool) -> None:
        if self._config is None:
            return
        setattr(self._config, key, on)
        self._persist()
        self.sender.update_config(self._config)

    def _profile_settings(self) -> dict:
        try:
            settings = self._window_settings()
            if settings or not getattr(self, "_window_settings_stale", False):
                return settings
        except (ConfigError, OSError):
            pass
        # Keep the settings-error window usable without touching the unreadable file.
        if not hasattr(self, "_profile_empty_settings"):
            config = self._config or default_config()
            empty = app_config.migrate(None, machine_id=config.machine_id)
            self._profile_empty_settings, _ = profiles.before_load(empty)
        return self._profile_empty_settings

    def _profile_machine(self) -> str:
        settings = self._profile_settings()
        chosen = getattr(self, "_profile_viewed", None)
        if not profiles.same_ways_on(settings) or chosen not in profiles.machines_on_desk(settings):
            return settings["machine_id"]
        return chosen

    def _profile_remote(self) -> bool:
        return self._profile_machine() != self._profile_settings()["machine_id"]

    def _profile_caps(self, machine, settings=None) -> set:
        settings = settings or self._profile_settings()
        if machine == settings["machine_id"]:
            return {"layout", "profiles"}
        known = self._design_peer_caps()
        if machine in known:
            return set(known[machine])
        entry = ways._entry(settings, machine) or {}
        if "caps" in entry:
            return set(entry["caps"])
        # Relayed machines have no local handshake; their own status proves profiles support.
        return {"layout", "profiles"} if machine in settings["crossing_desk"].get("status", {}) else set()

    def _profile_read_only(self) -> bool:
        return self._profile_remote() and "profiles" not in self._profile_caps(self._profile_machine())

    def _crossing_view_settings(self) -> dict:
        settings = self._profile_settings()
        if profiles.same_ways_on(settings):
            viewed = profiles.view_settings(settings, self._profile_machine())
            platforms = {entry["id"]: entry.get("platform") for entry in settings["peers"]}
            platforms[settings["machine_id"]] = "linux" if sys.platform.startswith("linux") else "windows"
            for entry in viewed["peers"]:
                if platforms.get(entry["id"]):
                    entry["platform"] = platforms[entry["id"]]
            if viewed["machine_id"] == settings["machine_id"]:
                viewed = {**viewed, "peers": self._crossing_peers(viewed["peers"])}
            return viewed
        return self._crossing_settings()

    @_crossing_refresh
    def _edit_profile_machine(self, machine) -> None:
        self._profile_viewed = machine
        self._chosen = None
        self.atlas_canvas.selected = machine
        self._reflect_ways()

    def _open_profile_machine(self, machine):
        self._edit_profile_machine(machine)
        self._select_page("crossing")
        self.crossing_page.show_extras(False)
        self.crossing_page.select("crossing-ways")

    def _remove_unknown_profile_peers(self) -> None:
        if self._profile_read_only():
            return
        peers = list(getattr(self, "_profile_unknown_peers", ()))
        if peers:
            self._profile_event(crossing_state.remove_unpaired_peers, self._profile_machine(), peers)

    @_crossing_refresh
    def _profile_event(self, event, *args, **kwargs) -> bool:
        if self._config is None:
            return False
        profile_events = (crossing_state.new_profile, crossing_state.rename_profile,
                          crossing_state.remove_profile, crossing_state.switch_profile)
        overview = getattr(self, "overview_page", None) if event in profile_events else None
        if event in (crossing_state.new_profile, crossing_state.switch_profile):
            if not self._flush_profile_edits():
                if overview is not None:
                    overview.set_profile_error(tr("The setting could not be saved. Try again."))
                return False
        full_args = (crossing_state.set_same_ways, crossing_state.set_own_ways,
                     crossing_state.switch_profile, crossing_state.restore_saved, crossing_state.repair_overlap,
                     crossing_state.set_screen_resolution)
        if event in full_args:
            options = self._crossing_event_args()
        elif event in (crossing_state.set_crossing_mode, crossing_state.set_zone_document):
            options = dict(now=time.time())
        else:
            options = dict(platform=app_config.CROSSING_PLATFORM, now=time.time())
        options.update(kwargs)
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                outcome = event(settings, *args, **options)
                if outcome.get("accepted", True):
                    self._carry_crossing(outcome, phase="persist")
            self._last_profile_event_reason = outcome.get("reason", "")
            if not outcome.get("accepted", True):
                if event is crossing_state.set_screen_name and outcome.get("reason") == "profile_changed":
                    self.crossing_page._cancel_screen_rename()
                    return False
                reason = outcome.get("reason")
                if reason in ("size_arrangement", "invalid_resolution", "resolution_range", "resolution_too_large"):
                    from core import screen_sizes
                    message = screen_sizes.feedback_message(reason)
                else:
                    message = {"desk_full": tr("This desk is full. Remove an unused profile before adding more ways."),
                               "invalid_name": tr("Give the profile a name of 1 to 32 characters.")}.get(
                                   reason, tr("These ways could not be changed."))
                if overview is not None:
                    overview.set_profile_error(message)
                elif event is not crossing_state.set_screen_resolution:
                    self.profile_note.setText(message)
                    self.profile_note.show()
                return False
            if overview is not None:
                overview.set_profile_error("")
            else:
                self.profile_note.hide()
            self._carry_crossing(outcome, phase="notify")
            self._show_same()
            if hasattr(self, "profile_menu"):
                self._refresh_tray_profiles()
            return True
        except (ConfigError, OSError):
            LOGGER.exception("The profile could not be saved")
            if overview is not None:
                overview.set_profile_error(tr("The setting could not be saved. Try again."))
            else:
                self.profile_note.setText(tr("These ways could not be saved. Try again."))
                self.profile_note.show()
            return False

    def _refresh_profile_indicators(self, settings) -> None:
        active = profiles.active_id(settings)
        choice = next((profile for profile in profiles.profile_list(settings) if profile["id"] == active), None)
        caption = tr("Active profile: {name}").format(name=self._shown(profiles.profile_label(choice)))
        for label in self.profile_indicators.values():
            self._crossing_text(label, caption)
        overview = getattr(self, "overview_page", None)
        if overview is not None:
            overview._refresh_profile(settings)

    def _reflect_profiles(self, settings) -> None:
        self._refresh_profile_indicators(settings)
        config = self._config or default_config()
        on = profiles.same_ways_on(settings)
        remote = self._profile_remote()
        machine = self._profile_machine()
        name = self._profile_machine_name(settings, machine)
        self.profile_intro.setText(tr("Click a computer on the map to set its ways. The ledger says how it reaches each other computer.") if on else
                                   tr("Drag a computer on the map to where it sits. The ledger says how each one is reached; click a row to pick it on the map."))
        self.same_ways_switch.blockSignals(True)
        self.same_ways_switch.setChecked(on)
        self.same_ways_switch.blockSignals(False)
        self.same_ways_switch.setEnabled(self._config is not None)
        sharing = getattr(getattr(self, "crossing_page", None), "crossing_sharing", None)
        if sharing is not None:
            title = profiles.crossing_sharing_title(settings, hide=self._hide_addresses())
            sharing.title.setText(title)
            self.same_ways_switch.setAccessibleName(title)
            sharing.setVisible(bool(peerlist.desktops(settings.get("peers", []))))
        self.atlas_canvas_hint.setText(
            tr(ways.MAP_HELP))
        self.atlas_canvas_hint.setVisible(bool(getattr(getattr(self, "crossing_page", None), "arranging", True)))
        self.profile_off_note.setVisible(not on)
        saved = profiles.saved_list(settings)
        notes = app_config.load_notes(self.config_path)
        self._profile_older_note = getattr(self, "_profile_older_note", False) or "older_version" in notes
        self.profile_override.setVisible(not remote and (on or self._profile_older_note))
        self.profile_archive_toggle.setVisible(on and bool(saved))
        self.profile_archive_toggle.setText(tr("Earlier crossing routes ▴") if self.profile_archive_toggle.isChecked() else tr("Earlier crossing routes ▾"))
        self.profile_override_row.setVisible(on and bool(saved))
        hide = self._hide_addresses()
        labels = tuple(pages_win.saved_ways_label(item, settings, hide=hide) for item in saved)
        signature = (repr(saved), labels)
        if signature != getattr(self, "_profile_saved_seen", None):
            self._profile_saved_seen = signature
            while self.profile_archive_rows.count():
                widgets.take_widget(self.profile_archive_rows).deleteLater()
            for item, label in zip(saved, labels):
                row = QWidget()
                row.setProperty("vernier", "plain")
                line = QHBoxLayout(row)
                line.setContentsMargins(0, 0, 0, 0)
                line.addWidget(widgets.label(label, "note", wrap=True), 1)
                for title, event in ((tr("Restore"), crossing_state.restore_saved), (tr("Delete"), crossing_state.delete_saved)):
                    button = QPushButton(title)
                    button.setProperty("vernier", "small")
                    button.clicked.connect(lambda _checked=False, e=event, ident=item["id"]: self._profile_event(e, ident))
                    line.addWidget(button)
                self.profile_archive_rows.addWidget(row)
        self.profile_archive.setVisible(on and bool(saved) and self.profile_archive_toggle.isChecked())
        self.profile_load_note.setVisible(self._profile_older_note)
        self.profile_ledger_module.eyebrow.setText(tr("Computers"))
        self.profile_editing.setText(tr("Editing {name}'s ways").format(name=name))
        self.profile_editing_row.setVisible(remote)
        self.profile_editing.setVisible(remote)
        self.profile_back.setVisible(remote)
        self.profile_remote_note.setText(tr("Changes go to {name} at once.").format(name=name))
        self.profile_remote_note.setVisible(remote and not self._profile_read_only())
        self.profile_permissions_note.setText(tr("Jump keys and permissions are set on {name}.").format(name=name))
        self.profile_permissions_note.setVisible(remote)
        if "crossing" in self.scope_labels:
            self.scope_labels["crossing"].setVisible(not on)
        status = profiles.machine_line(settings, machine,
            linked=machine == settings["machine_id"] or self._live(machine),
            caps=self._profile_caps(machine, settings), last_heard=getattr(self, "_profile_last_heard", {}).get(machine))
        self.profile_machine_status.setText(status)
        unknown_peers = profiles.waiting_for_active_row(settings, machine)
        self._profile_unknown_peers = unknown_peers
        self.profile_machine_status_row.setVisible(on and bool(status))
        self.profile_remove_unknown.setVisible(on and bool(unknown_peers) and not self._profile_read_only())
        self.shake_home_switch.blockSignals(True)
        self.shake_home_switch.setChecked(profiles.shake_on(settings))
        self.shake_home_switch.blockSignals(False)
        self.shake_home_switch.setEnabled(self._config is not None)
        with QSignalBlocker(self.home_pill_switch):
            self.home_pill_switch.setChecked(bool(getattr(self._config, "home_pill", False)))
        self._sync_home_pill()
        if hasattr(self, "escape_home_switch"):
            with QSignalBlocker(self.escape_home_switch):
                self.escape_home_switch.setChecked(bool(getattr(self._config, "escape_home", False)))
            self.escape_home_switch.setEnabled(self._config is not None)
        if hasattr(self, "centre_pointer_on_leave_switch"):
            with QSignalBlocker(self.centre_pointer_on_leave_switch):
                self.centre_pointer_on_leave_switch.setChecked(
                    bool(getattr(self._config, "centre_pointer_on_leave", return_edge.CENTRE_POINTER_ON_LEAVE_DEFAULT))
                )
            self.centre_pointer_on_leave_switch.setEnabled(self._config is not None)
        with QSignalBlocker(self.shake_sensitivity):
            self.shake_sensitivity.setCurrentIndex(
                self.shake_sensitivity.findData(profiles.shake_sensitivity_choice(settings)))
        self.shake_sensitivity.setEnabled(self._config is not None)
        self.shake_animation_choice.set_value(settings.get("shake_animation", "standard"))
        self.shake_animation_choice.set_enabled(self._config is not None)
        key = key_names.shown(TRIGGER_KEYS.get(config.trigger_key, config.trigger_key))
        style = tr("hold {key}") if config.trigger_style == "hold" else tr("double-tap {key}")
        keycap = '<span style="font-family: {}">{}</span>'.format(html.escape(theme.mono_font(theme.TYPE["note"]).family(), quote=True), html.escape(key))
        link = '<a href="shortcut" style="color: {}">{}</a>'.format(theme.colour("ink_2"), html.escape(tr("Crossing → Switch with a shortcut")))
        self.profile_shortcut.setText(tr("Shortcut: {shortcut} (set in {link})").format(shortcut=style.format(key=keycap), link=link))
        names = profiles.no_way_back(settings, machine)
        self.profile_no_return.setText("\n".join(tr("{name} has no way back to {machine} except the shortcut and a shake.").format(name=other, machine=name) for other in names))
        self.profile_no_return.setVisible(bool(names))

    def _profile_machine_name(self, settings, machine) -> str:
        if machine == settings["machine_id"]:
            return tr("This PC")
        hide = self._hide_addresses()
        label = peerlist.label_for(settings["peers"], peer_id=machine, hide=hide)
        if not label and not hide:
            label = settings.get("layout", {}).get(machine, {}).get("name")
        return label or tr("Computer")

    def _pointer_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("This PC's pointer"), heading=True)
        self.dragging_switch = widgets.Switch(tr("Don't cross while dragging with this PC's pointer"))
        note = tr("Applies when this physical pointer pushes through this screen's ways; visiting pointers are not protected by this switch.")
        self.dragging_switch.setToolTip(note)
        self.dragging_switch.setFont(theme.font(theme.TYPE["body"]))
        self.dragging_switch.setChecked(current.block_while_dragging)
        self.dragging_switch.toggled.connect(self._set_block_while_dragging)
        module.body.addWidget(self.dragging_switch)
        module.body.addWidget(widgets.label(note, "note", wrap=True))
        self._crossing_exclusions_timer = QTimer(self)
        self._crossing_exclusions_timer.setSingleShot(True)
        self._crossing_exclusions_timer.setInterval(400)
        self._crossing_exclusions_timer.timeout.connect(self._save_crossing_excluded_apps)
        self.crossing_exclusions_block = QWidget()
        self.crossing_exclusions_block.setProperty("vernier", "plain")
        exclusions_layout = QVBoxLayout(self.crossing_exclusions_block)
        exclusions_layout.setContentsMargins(0, 0, 0, 0)
        exclusions_layout.setSpacing(6)
        self.crossing_exclusions = QLineEdit()
        self.crossing_exclusions.setMinimumWidth(0)
        self.crossing_exclusions.setProperty("form_row_fill", True)
        self.crossing_exclusions.setAccessibleName(tr("Pause edge crossing for these apps"))
        self.crossing_exclusions.setPlaceholderText(tr("For example: Steam, Overwatch"))
        self.crossing_exclusions.setText(", ".join(current.crossing_excluded_apps))
        self.crossing_exclusions.setCursorPosition(0)
        self.crossing_exclusions.textChanged.connect(self._crossing_exclusions_timer.start)
        exclusions_layout.addWidget(self.crossing_exclusions)
        self.crossing_exclusions_note = widgets.label(
            tr("Enter app names separated by commas. Switching shortcuts still work."),
            "note", wrap=True,
        )
        exclusions_layout.addWidget(self.crossing_exclusions_note)
        self.crossing_exclusions_feedback = widgets.label("", "note-fault", wrap=True)
        self.crossing_exclusions_feedback.hide()
        exclusions_layout.addWidget(self.crossing_exclusions_feedback)
        self.crossing_exclusions_status = widgets.label("", "note", wrap=True)
        self.crossing_exclusions_status.setTextFormat(Qt.TextFormat.PlainText)
        self.crossing_exclusions_status.hide()
        exclusions_layout.addWidget(self.crossing_exclusions_status)
        module.body.addWidget(self.crossing_exclusions_block)
        return module

    # -- the machine the Crossing page shows --

    def _crossing_settings(self) -> dict:
        config = self._config or default_config()
        desktops = peerlist.desktops(self._crossing_peers(self._peer_entries))
        ids = {entry.get("id") for entry in desktops}
        return {"machine_id": config.machine_id, "peers": desktops,
                "zones": [zone for zone in self._zone_entries if zone.get("peer") in ids],
                "layout": config.layout, "layout_set_at": config.layout_set_at, "layout_by": config.layout_by}

    @_crossing_refresh
    def _read_crossing(self) -> None:
        try:
            self._peer_entries, self._zone_entries = self.book.peers(), self.book.zones()
            if self._config is not None:
                saved = self._window_settings(force=True)
                self._config.layout = saved.get("layout", {})
                self._config.layout_set_at = saved.get("layout_set_at", 0)
                self._config.layout_by = saved.get("layout_by", "")
            self._refresh_design_targets()
        except (ConfigError, OSError):
            LOGGER.exception("The peers could not be read")

    def _crossing_machines(self) -> list:
        return pages_win.crossing_machines(self._crossing_peers(self._peer_entries), hide=self._hide_addresses())

    def _crossing_peers(self, entries):
        """A phone joins the crossings only once the sender's reverse responder says it is ready;
        before the sender exists the saved peers are the crossings."""
        sender = getattr(self, "sender", None)
        return sender.crossing_peers(entries) if sender is not None else entries

    def _chosen_machine(self) -> Optional[str]:
        entries = self._crossing_view_settings()["peers"]
        ids = [entry.get("id") for entry in entries]
        return self._chosen if self._chosen in ids else (ids[0] if ids else None)

    def _ways_in(self) -> set:
        """The kinds of zone in use towards any machine: what Pause holds and the Design page previews."""
        settings = self._crossing_settings()
        found = set()
        for ident, _label in self._crossing_machines():
            if ways.has_way(settings, ident):
                found.update(ways.ways(settings, ident)["methods"])
        return found

    @_crossing_refresh
    def _choose_machine(self, peer: str) -> None:
        self._chosen = peer
        self._crossing_selected = peer
        self.atlas_canvas.selected = peer
        self._reflect_ways()
        self._reflect_look()

    @_crossing_refresh
    def _layout_dropped(self, layout: dict, moved: str, *, snap=True) -> bool:
        if not self._config or moved not in layout:
            self._reflect_ways()
            return False
        options = self._crossing_event_args()
        with app_config.SETTINGS_LOCK:
            settings = app_config.load_settings(self.config_path)
            if moved == self._config.machine_id:
                held = ways.derive_layout(settings)[moved]
                if (not isinstance(layout[moved], dict)
                        or any(layout[moved].get(axis) != held[axis] for axis in ("x", "y"))):
                    outcome = None
                else:
                    outcome = self._local_crossing_event(settings, crossing_state.drop, layout, moved,
                        snap_radius=12 / max(self.atlas_canvas._scale, 0.001) if snap else 0, **options)
            else:
                outcome = self._local_crossing_event(settings, crossing_state.drop, layout, moved,
                    snap_radius=12 / max(self.atlas_canvas._scale, 0.001) if snap else 0, **options)
            if outcome is not None and outcome["accepted"]:
                self._carry_crossing(outcome, phase="persist")
        if outcome is None or not outcome["accepted"]:
            self._reflect_ways()
            if outcome is not None:
                self.atlas_canvas.announce(tr('That position cannot connect this computer.'))
            return False
        self._carry_crossing(outcome, phase="notify")
        self.crossing_page.show_match_note("")
        return True

    def _crossing_event_args(self) -> dict:
        peers = {entry.get("id") for entry in self._peer_entries if entry.get("id")}
        live = frozenset(peer for peer in peers if self._live(peer))
        gone = frozenset(peer for peer in peers if self._gone(peer))
        return dict(platform=app_config.CROSSING_PLATFORM, capable=self._layout_capable(),
                    live=live.__contains__, gone=gone.__contains__, now=time.time())

    @_crossing_refresh
    def _match_real_sizes(self) -> None:
        if self._config is None:
            return
        options = self._crossing_event_args()
        with app_config.SETTINGS_LOCK:
            settings = app_config.load_settings(self.config_path)
            outcome = crossing_state.match_real_sizes(settings, **options)
            if outcome["accepted"]:
                self._carry_crossing(outcome, phase="persist")
        from core.physical_displays import match_message
        message = match_message(outcome, self.atlas_canvas.screen_caption)
        if outcome["accepted"]:
            self._carry_crossing(outcome, phase="notify")
        self.crossing_page.show_match_note(message)
        self.atlas_canvas.announce(message)

    def _local_crossing_event(self, settings, handler, *args, **kwargs):
        viewed = ({**settings, "peers": self._crossing_peers(settings["peers"])}
                  if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) else settings)
        outcome = handler(viewed, *args, **kwargs)
        if viewed is not settings:
            outcome["settings"] = peerlist.crossing_saved(settings, outcome["settings"])
            outcome["changed"] = outcome["settings"] != settings
        return outcome

    def _layout_capable(self) -> set:
        if self._config is None:
            return set()
        held = {entry.get("id") for entry in self._peer_entries
                if "layout" in entry.get("caps", ()) or "caps" not in entry}
        known = self._design_peer_caps()
        return {self._config.machine_id} | (held - set(known)) | {
            ident for ident, caps in known.items() if "layout" in caps}

    def _own_displays(self) -> dict:
        return copy.deepcopy(self._own_display_map)

    def install_phone_video_source(self, source, *, indicator) -> bool:
        if (not feature_flags.PHONE_VIDEO_ENABLED or getattr(self, 'video_service', None) is not None
                or not callable(indicator) or getattr(source, 'supported', source.available()) is not True):
            return False
        runtime = getattr(getattr(self.sender, 'beam_endpoint', None), 'runtime', None)
        if runtime is None:
            return False
        from core.video_source_service import VideoSourceService
        self.video_service = VideoSourceService(source,
            local_approval=lambda serial: not self.sender.redirecting and not self.server.driven
                and runtime.local_approval(serial),
            safe=lambda: not self._closing, indicator=indicator, background=True,
            available=lambda: not self.screen_stream_service.busy(), lock=self.screen_stream_service.lock)
        self.server._video_service = self.video_service
        self.sender.video_service = self.video_service
        return True

    def install_headless_service(self, service) -> bool:
        """Enable an explicitly constructed and consent-configured headless link service."""
        if not feature_flags.HEADLESS_ENABLED:
            return False
        if self.server.listening or self.sender._threads:
            return False
        self.server._headless_service = service
        self.sender.headless_service = service
        return True

    def _configure_headless_session(self, config):
        if not feature_flags.HEADLESS_ENABLED:
            return False
        saved = getattr(config, "headless_session", None)
        if (not getattr(config, "headless_viewer_enabled", False) or not isinstance(saved, dict)
                or not saved or (sys.platform.startswith("linux") and not platform_parts.WAYLAND
                                and not _X11_THREADS_READY)):
            return False
        try:
            from core.headless_runtime import SessionCoordinator
            from core import headless_routes
            peer_id = saved["peer_id"]
            mode = saved["mode"]
            service = SessionCoordinator(
                self._identity()["caps"], role="viewer", peer_id=peer_id, mode=mode,
                viewer_factory=self.create_headless_viewer_runtime,
                install_viewer=self.install_headless_viewer,
                route_factory=lambda offer: self._headless_route(headless_routes, saved, offer),
                schedule=self.bridge.headless_callback.emit,
            )
        except (KeyError, TypeError, ValueError):
            LOGGER.exception("The configured headless viewer session is invalid")
            return False
        self._headless_coordinator = service
        self.server._headless_service = service
        self.sender.headless_service = service
        self.sender._queue([])
        self.headless_timer.start()
        return True

    def _headless_route(self, routes, saved, offer):
        config = self._config
        peer = protocol.read_id(saved.get("peer_id"))
        if (config is None or not config.headless_viewer_enabled
                or offer.get("mode") != saved.get("mode")
                or peer is None or offer.get("source") != peer.hex()):
            return None
        displays = self.sender._cached_display_map()
        local = {key: {"x": rect.x, "y": rect.y, "w": rect.width, "h": rect.height}
                 for key, rect in displays.items()}
        compiled = routes.compile_route(
            displays=local, machine_id=config.machine_id, peer=saved["peer_id"],
            source_display=saved["source_display"], output_display=offer["display"],
            side=saved["side"], contact_span=saved["contact_span"],
            target_span=saved["target_span"],
            live=self.sender._display_peer_live(protocol.read_id(saved["peer_id"])),
            authorised=(self.sender.display_peer_input_reason() == ""),
            paused=self.sender.crossing_paused or self.sender.full_screen_app is not None,
        )
        return compiled.get("route")

    def _tick_headless(self):
        coordinator = self._headless_coordinator
        if coordinator is not None:
            try:
                coordinator.tick()
            except Exception:
                LOGGER.exception("The headless viewer session tick failed")
                self.sender._headless_emergency("viewer_tick_failed")

    def install_headless_viewer(self, runtime, *, route=None, offer=None, reciprocal_accepted=False) -> bool:
        return self.sender.install_headless_viewer(
            runtime, route=route, offer=offer, reciprocal_accepted=reciprocal_accepted)

    def install_headless_session(self, saved) -> bool:
        if not feature_flags.HEADLESS_ENABLED:
            return False
        if self._config is None or self.sender._headless_runtime is not None:
            return False
        required = {"role", "peer_id", "mode", "source_display", "side", "contact_span", "target_span"}
        if not isinstance(saved, dict) or set(saved) != required or saved.get("role") != "viewer":
            return False
        peer = protocol.read_id(saved.get("peer_id"))
        peer_entry = next((entry for entry in peerlist.desktops(self._peer_entries)
                           if peer is not None and protocol.read_id(entry.get("id")) == peer), None)
        if (peer_entry is None or peer_entry.get("platform") != "macos"
                or saved.get("source_display") not in self._own_display_map
                or saved.get("side") not in return_edge.EDGES):
            return False
        try:
            if protocol.id_text(peer) != saved["peer_id"]:
                return False
            from core import headless_media, headless_routes
            mode = headless_media.validate_mode(saved["mode"])
            if (headless_routes._span(saved["contact_span"]) is None
                    or headless_routes._span(saved["target_span"]) is None):
                return False
            candidate = copy.deepcopy(saved)
            candidate["mode"] = mode
            app_config.validate_config(replace(
                self._config, headless_viewer_enabled=True, headless_session=candidate))
        except (TypeError, ValueError, app_config.ConfigError):
            return False
        old_enabled, old_saved = self._config.headless_viewer_enabled, self._config.headless_session
        self._config.headless_viewer_enabled = True
        self._config.headless_session = candidate
        if not self._persist():
            self._config.headless_viewer_enabled, self._config.headless_session = old_enabled, old_saved
            return False
        self.sender.update_config(self._config)
        if not self._configure_headless_session(self._config):
            self._config.headless_viewer_enabled, self._config.headless_session = old_enabled, old_saved
            self._persist()
            self.sender.update_config(self._config)
            return False
        return True

    def create_headless_viewer_runtime(self, media_session, channel, sock=None):
        if not feature_flags.HEADLESS_ENABLED:
            return None
        if self.sender._owner is None:
            return None
        from core.headless_runtime import ViewerRuntime
        from headless_viewer import HeadlessViewer

        release_input = getattr(platform_parts.injector, "release_all", None)
        if not callable(release_input):
            return None
        return ViewerRuntime(
            self.sender._owner, media_session, channel,
            HeadlessViewer(release_input=release_input),
            dispatch=self.sender._queue,
            restore=self._restore_headless_lease,
            sock=sock,
            schedule_native=self.bridge.headless_callback.emit,
        )

    def _headless_output_descriptor(self, display, mode):
        if ((sys.platform.startswith("linux") and not platform_parts.WAYLAND and not _X11_THREADS_READY)
                or type(mode) is not dict):
            return None
        try:
            if not isinstance(display, str) or not display.isascii() or not display.isdigit():
                return None
            expected = self._own_display_map.get(display)
            if expected is None:
                return None
            screens = QApplication.instance().screens()
            matches = []
            for screen in screens:
                geometry = screen.geometry()
                ratio = float(screen.devicePixelRatio())
                px_width, px_height = round(geometry.width() * ratio), round(geometry.height() * ratio)
                if (geometry.x(), geometry.y(), geometry.width(), geometry.height()) == (
                        expected.x, expected.y, expected.width, expected.height):
                    matches.append((screen, px_width, px_height))
            if len(matches) != 1:
                return None
            screen, width, height = matches[0]
            if (width, height) != (mode.get("width"), mode.get("height")):
                return None
            native_name = str(screen.name())
            if not native_name or len(native_name.encode("utf-8")) > 128:
                return None
            topology = tuple(sorted((str(item.name()), item.geometry().x(), item.geometry().y(),
                                     item.geometry().width(), item.geometry().height(),
                                     float(item.devicePixelRatio()))
                                    for item in screens))
        except Exception:
            return None
        if topology != self._headless_topology:
            self._headless_topology = topology
            self._headless_topology_generation += 1
        return {"display_id": int(display), "native_name": native_name, "width": width,
                "height": height, "generation": self._headless_topology_generation,
                "bounds": (geometry.x(), geometry.y(), geometry.width(), geometry.height())}

    def _begin_headless_viewer(self, route, offer, *, edge_offset, pin):
        runtime = self.sender._headless_runtime
        if runtime is None:
            return False
        display = route.get("overlay_lease", {}).get("viewer_output")
        output = self._headless_output_descriptor(display, offer.get("mode"))
        if output is None:
            self.sender._headless_emergency("output_unavailable")
            return False
        lease = {"cursor": tuple(pin) if pin is not None else None,
                 "departure_display": display, "output": copy.deepcopy(output),
                 "overlay_lease": copy.deepcopy(route["overlay_lease"])}
        return runtime.begin(route, offer, lease=lease, edge_offset=edge_offset,
                             reciprocal_accepted=True, output=output) is True

    def _restore_headless_lease(self, lease):
        if isinstance(lease, dict) and lease.get("cursor") is not None:
            try:
                self.sender._desktop_module().set_cursor_position(*lease["cursor"])
            except Exception:
                LOGGER.exception("Could not restore the headless viewer cursor")
        self.sender._headless_runtime = self.sender._headless_pending = self.sender._headless_route = None
        self.sender._headless_model = None
        self.sender._headless_model_signature = None
        self.sender._display_peer_signature = None
        self.sender._local_screens.reset()

    def _refresh_own_displays(self) -> None:
        if hasattr(self.sender, "_desktop_module") and (
            _NATIVE_PLATFORM == "win32" or _NATIVE_PLATFORM.startswith("linux")
        ):
            desktop = self.sender._desktop_module()
            refresh = getattr(desktop, "refresh_qt_screens", None)
            if callable(refresh):
                refresh()
            from physical_sizes import measure
            rects = desktop.display_map()
            stable_reader = getattr(desktop, "stable_display_ids", None)
            stable_ids = None
            if callable(stable_reader):
                try:
                    stable_ids = stable_reader(rects)
                except Exception:
                    stable_ids = None
            self._own_display_map = measure(rects, wayland=platform_parts.WAYLAND, stable_ids=stable_ids)
        self._refresh_headless_viewer_controls()

    def _screen_added(self, screen) -> None:
        screen.geometryChanged.connect(self._displays_changed)
        self._displays_changed()

    def _carry_crossing(self, outcome, *, source=None, arrived=None, redraw=True, phase="all") -> None:
        """Persist under the settings lock; rebuild, notify and redraw only after releasing it.
        A caller already holding that lock must split persistence and notification explicitly."""
        if phase != "notify" and outcome["changed"]:
            from core import virtual_desktops
            with app_config.SETTINGS_LOCK:
                saved = outcome["settings"]
                if outcome.get("send_preferences"):
                    updated = app_config.config_from_dict(app_config._flat_from_settings(saved))
                    updated = replace(updated, host=self._config.host)
                    outcome["previous_config"] = self._config
                else:
                    from core import crossing_resistance, screen_options
                    local_config = virtual_desktops.normalise(saved.get("virtual_desktops"), platform=OWN_PLATFORM)
                    design_at = saved.get("design_set_at", 0)
                    updated = replace(
                        self._config, layout=saved.get("layout", {}),
                        design_set_at=max(self._config.design_set_at, design_at),
                        design_by=saved.get("design_by", self._config.design_by)
                        if design_at >= self._config.design_set_at else self._config.design_by,
                        layout_set_at=saved.get("layout_set_at", 0), layout_by=saved.get("layout_by", ""),
                        screen_landing=screen_options.normalise_landing(saved.get(screen_options.LANDING)),
                        crossing_resistance=crossing_resistance.normalise(saved.get(crossing_resistance.KEY)),
                        display_peers=copy.deepcopy(saved.get("display_peers", {})), virtual_desktops=local_config)
                app_config.write_settings(self.config_path, saved)
                self._window_settings_cache = saved
                self._config = updated
                self._peer_entries, self._zone_entries = saved["peers"], saved["zones"]
        if phase == "persist":
            return
        if outcome["changed"]:
            current = self._config
            if current.virtual_desktops != self.local_actions.config:
                self.local_actions.replace(current.virtual_desktops)
                self.bridge.local_zone_runtime_changed.emit()
            self.sender.update_config(current)
            self.sender.refresh()
            self.server.peers_changed()
            self.server.rearm()
            self._configure_shake(self._window_settings_cache)
            configure_escape = getattr(self, "_configure_escape_home", None)
            if callable(configure_escape):
                configure_escape()
            if outcome.get("send_preferences"):
                self._apply_profile_preferences(outcome["previous_config"])
        self._carry_desk(outcome, source=source)
        if outcome.get("send_design"):
            self._send_same()
        for peer in outcome["tell"]:
            self._tell(peer)
        if outcome["send_picture"]:
            self._send_same(layout_only=True)
        if outcome["forward_picture"] and arrived is not None:
            self._send_same(source=protocol.read_id(source), data=arrived, layout_only=True)
        if redraw and outcome["changed"]:
            if outcome.get("send_preferences"):
                self._reflect_config(self._config, profile_only=True)
                self._show_same()
            elif self.isVisible() and not self.isMinimized():
                self._reflect_ways()
                self._reflect_look()
            else:
                self._settings_ui_dirty = True
            self._refresh_tray_profiles(outcome["settings"])

    def _apply_profile_preferences(self, previous) -> None:
        current = self._config
        self._same_seen = self._same_fields()
        self._design_seen = self._design_fields()
        self._configure_trigger(current)
        self._configure_capture_seams(current)
        if not current.edge_glow:
            self._hide_crossing()
        if any(getattr(previous, key) != getattr(current, key) for key in
               ("clipboard_send_enabled", "clipboard_receive_enabled", "clipboard_excluded_apps")):
            self._clipboard_settings_changed()
        if any(getattr(previous, key) != getattr(current, key) for key in
               ("files_receive", "files_receive_peers", "files_max_mib", "files_destination",
                "clipboard_file_paste", "clipboard_file_paste_max_mb")):
            self.files.settings_changed()
            if hasattr(self, "clipboard_file_paste"):
                self.clipboard_file_paste.forget()
        self._audio_settings_changed()

    def _configure_shake(self, settings=None) -> None:
        settings = app_config.load_settings(self.config_path) if settings is None else settings
        enabled = profiles.shake_on(settings)
        sensitivity = profiles.shake_sensitivity(settings)
        if (enabled, sensitivity) != (self._shake_enabled, self._shake_sensitivity):
            self.sender.set_shake(enabled, shake_stroke(capture_win, sensitivity), on_shake=self.bridge.shook_home.emit)
            self._shake_enabled = enabled
            self._shake_sensitivity = sensitivity

    def _configure_escape_home(self) -> None:
        enabled = bool(getattr(self._config, "escape_home", False))
        if enabled != self._escape_enabled:
            self.sender.set_escape_home(enabled, on_escape=self.bridge.escaped_home.emit)
            self._escape_enabled = enabled

    def _set_escape_home(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.escape_home = bool(enabled)
        self._persist()
        self._configure_escape_home()

    def _on_escape_home(self, peer) -> None:
        if not first_notice(self.config_path, "escape_home_notices"):
            return
        self._on_alert(tr("Beamer"), tr("Escaped home from {name}. Turn this off in Crossing.").format(
            name=self._label_of(peer)))

    def local_control_enabled(self) -> bool:
        return bool(getattr(self._config, "local_control_enabled", True))

    def _center_local_pointer(self) -> None:
        from core.local_control import main_display_center
        monitors = platform_parts.desktop.monitors()
        centre = main_display_center(monitors)
        if centre is not None:
            platform_parts.desktop.set_cursor_position(*centre)

    def _shake_sensitivity_changed(self, index: int) -> None:
        self._profile_event(crossing_state.set_shake_sensitivity, self.shake_sensitivity.itemData(index))

    def _on_shake(self, peer) -> None:
        self._play_shake_animation()
        if not first_notice(self.config_path, "shake_notices"):
            return
        self._on_alert(tr("Beamer"), tr("Shook home from {name}. Turn this off in Crossing.").format(
            name=self._label_of(peer)))

    def _play_shake_animation(self) -> None:
        try:
            style = self._config.shake_animation if self._config is not None else "standard"
            if style == "standard" or self._closing or self._config is None:
                return
            overlay = self.effects
            if overlay is None:
                overlay = (EffectOverlayX11Proxy(on_failure=self._on_effects_failed)
                           if xwayland_effects_available() else EffectOverlay(on_failure=self._on_effects_failed))
                self.effects = overlay
            point = QCursor.pos()
            if isinstance(overlay, EffectOverlayX11Proxy):
                box = desktop_box()
                overlay.play_shake(style, point.x(), point.y(),
                                   [box.x(), box.y(), box.width(), box.height()])
            else:
                overlay.play_shake(style, point)
        except (ConfigError, OSError, RuntimeError):
            LOGGER.exception("Shake animation could not be started")

    def _portal_displays_changed(self) -> None:
        before = self._own_display_map
        self._refresh_own_displays()
        if not self._closing and self._own_display_map != before:
            self._displays_changed()

    def _displays_changed(self) -> None:
        self.local_actions.cancel()
        self._refresh_own_displays()
        if hasattr(self, "local_actions_module"):
            if self.isVisible() and not self.isMinimized():
                self.local_actions_module.refresh_displays()
            else:
                self._display_ui_dirty = True
        self._reconcile_displays()
        if self._config is not None:
            if self._needs_capture():
                self._start_sending(self._config)
            else:
                self._stop_sending()

    def _reconcile_displays(self) -> None:
        if self._config is None:
            return
        file_signature = self._settings_file_signature()
        signature = (file_signature, self._own_display_map)
        if signature == self._displays_signature:
            return
        displays = self._own_displays()
        capable = self._layout_capable()
        with app_config.SETTINGS_LOCK:
            settings = self._window_settings(force=True)
            if self._window_settings_stale:
                return
            outcome = crossing_state.displays_changed(
                settings, platform=app_config.CROSSING_PLATFORM, own_displays=displays,
                # Match load_settings: live capabilities can otherwise alternate the saved zones.
                now=time.time())
            self._carry_crossing(outcome, phase="persist")
            self._displays_signature = (file_signature, copy.copy(self._own_display_map))
        self._carry_crossing(outcome, phase="notify")



    def _rename_canvas_peer(self, peer: str, text: str) -> None:
        entry = next((item for item in self._peer_entries if item.get("id") == peer), None)
        if entry:
            self._rename_peer(entry.get("token"), text)




    @_crossing_refresh
    def _canvas_left_out(self, peer: str, left_out: bool) -> None:
        entry = next((item for item in self._peer_entries if item.get("id") == peer), None)
        if entry:
            self._set_peer_left_out(entry.get("token"), left_out)



    @_crossing_refresh
    def _set_shortcut_goes_to(self, mode: str) -> None:
        if not self._config or mode not in ("last", "next", "ticked"):
            return
        self._config.shortcut_goes_to = mode
        self._persist()
        self._refresh_peers()
        self._reflect_ways()

    @_crossing_refresh
    def _set_shortcut_cycle(self, peer: str, enabled: bool) -> None:
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
                if entry is None:
                    self._on_alert("Beamer", tr("This computer is no longer paired."))
                    return
                entry["shortcut_cycle"] = bool(enabled)
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Shortcut cycle setting could not be saved")
            self._on_alert("Beamer", tr("Could not save the computer setting. Check the pairing and try again."))
            return
        self._read_crossing()
        self.sender.refresh()
        self._refresh_peers()
        self._reflect_ways()


    @_crossing_refresh
    def _write_ways(self, peer=None, **changes) -> bool:
        peer = peer or self._chosen_machine()
        if self._config is None or peer is None:
            return False
        if self._profile_read_only():
            return False
        remote = self._profile_remote()
        machine = self._profile_machine()
        options = self._crossing_event_args()
        failed = False
        with app_config.SETTINGS_LOCK:
            settings = app_config.load_settings(self.config_path)
            viewed = profiles.view_settings(settings, machine) if remote else settings
            entry = ways._entry(viewed, peer)
            if entry is None or entry.get("left_out") is True:
                return False
            if "methods" in changes:
                methods = changes.pop("methods")
                changes.update(edge=bool(set(methods) & {"edge", "part"}))
                # Corner only when its on/off changes, so an Edge write leaves several corners as they are.
                if ("corner" in methods) != bool(ways.ways(viewed, peer)["corners"]):
                    changes["corner"] = "corner" in methods
                if "edge" in methods:
                    changes["thirds"] = list(ways.PARTS)
            if "parts" in changes:
                changes["thirds"] = changes.pop("parts")
            if isinstance(changes.get("corner"), str):
                changes["corner_at"] = changes.pop("corner")
            changes.pop("side", None)
            try:
                if remote:
                    outcome = crossing_state.edit_other(settings, machine, peer,
                                                        **changes, platform=app_config.CROSSING_PLATFORM, now=time.time())
                else:
                    outcome = self._local_crossing_event(settings, crossing_state.edit_ways, peer, **changes, **options)
                self._carry_crossing(outcome, phase="persist")
            except (ConfigError, OSError):
                LOGGER.exception("A machine's ways could not be saved")
                failed = True
        if failed:
            self._reflect_ways()
            return False
        self._carry_crossing(outcome, phase="notify")
        if outcome.get("reason") == "desk_full":
            self.profile_note.setText(tr("This desk is full. Remove an unused profile before adding more ways."))
            self.profile_note.show()
        return outcome.get("accepted", True)

    def _ledger_edge(self, peer):
        held = ways.ways(self._crossing_view_settings(), peer)
        methods, parts = ways.toggle_edge(held["methods"], held["parts"])
        self._write_ways(peer=peer, methods=methods, parts=parts)

    def _ledger_third(self, peer, third):
        held = ways.ways(self._crossing_view_settings(), peer)
        if held["side"] not in ways.EDGES:
            return
        methods, parts = ways.toggle_third(held["methods"], held["parts"], third)
        self._write_ways(peer=peer, methods=methods, parts=parts)

    def _ledger_draw(self, peer):
        """Draw it, or Redraw: the overlay over every display, with this PC's edges held until it
        closes, and the line drawn becomes the way to `peer`."""
        if (self._config is None or self._profile_remote() or self._profile_read_only()
                or self._selected_screen_locked()):
            return
        entry = next((item for item in self._peer_entries if item.get("id") == peer), None)
        if entry is None or entry.get("left_out") is True or getattr(self, "_drawing", None) is not None:
            return
        self._refresh_own_displays()
        name = self._shown(peerlist.label_for(self._peer_entries, peer_id=peer) or tr("that computer"))

        def done(drawing):
            self._drawing = None
            self.sender.drawing_hold = False
            if drawing is not None:
                self._save_drawing(peer, drawing)
            if hasattr(self, "crossing_tool_buttons"):
                self._set_crossing_tool("select")

        self.sender.drawing_hold = True
        try:
            self._drawing = DrawCrossing(self._own_displays(), name, done, parent=self)
            opened = self._drawing.open()
        except Exception:
            # An overlay that cannot open must not leave every edge held until a restart.
            LOGGER.exception("Draw the crossing: the overlay could not open")
            drawing, self._drawing = getattr(self, "_drawing", None), None
            if drawing is not None:
                drawing.finish(None)
            done(None)
            return
        if not opened:
            LOGGER.warning("Draw the crossing: no display could be matched to draw on")
            done(None)

    def _ledger_clear_drawing(self, peer):
        if (self._config is not None and not self._profile_remote() and not self._profile_read_only()
                and not self._selected_screen_locked()):
            entry = next((item for item in self._profile_settings().get("peers", [])
                          if item.get("id") == peer), None)
            from core import drawn
            had_drawing = bool(entry and drawn.read(entry.get("drawn")))
            self._save_drawing(peer, None)
            return had_drawing
        return False

    def _clear_drawing_from_map(self, computer):
        own = self._config.machine_id if self._config is not None else ""
        peer = self._chosen_machine() if computer == own else computer
        if not peer or peer == own:
            self._clear_hint_peer = None
            self._set_clear_empty_hint()
            return False
        entry = next((item for item in self._profile_settings().get("peers", [])
                      if item.get("id") == peer), None)
        from core import drawn
        if not entry or not drawn.read(entry.get("drawn")):
            self._clear_hint_peer = peer
            self._set_clear_empty_hint()
            return False
        self._clear_hint_peer = None
        removed = self._ledger_clear_drawing(peer)
        if removed:
            hint = tr("Clear: click a computer to remove its drawn crossing path.")
            self.crossing_zone_editor.heading.setText(hint)
            if (getattr(getattr(self, "crossing_page", None), "arranging", False)
                    and not getattr(self.atlas_canvas, "easy_mode", False)):
                self.atlas_canvas_hint.setText(hint)
        return removed

    def _set_clear_empty_hint(self):
        hint = tr("This computer has no drawn crossing path.")
        self.crossing_zone_editor.heading.setText(hint)
        if (getattr(getattr(self, "crossing_page", None), "arranging", False)
                and not getattr(self.atlas_canvas, "easy_mode", False)):
            self.atlas_canvas_hint.setText(hint)

    def _empty_clear_hint(self):
        peer = getattr(self, "_clear_hint_peer", None)
        if not peer:
            return None
        entry = next((item for item in self._profile_settings().get("peers", [])
                      if item.get("id") == peer), None)
        from core import drawn
        if entry and drawn.read(entry.get("drawn")):
            self._clear_hint_peer = None
            return None
        return tr("This computer has no drawn crossing path.")

    def _save_drawing(self, peer, drawing):
        options = self._crossing_event_args()
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                outcome = self._local_crossing_event(settings, crossing_state.draw, peer, drawing, **options)
                self._carry_crossing(outcome, phase="persist")
            self._carry_crossing(outcome, phase="notify")
        except (ConfigError, OSError, KeyError, ValueError):
            LOGGER.exception("A drawn crossing could not be saved")
            self._reflect_ways()

    def _reach(self, settings: dict, peer: str) -> dict:
        options = {k: v for k, v in self._crossing_event_args().items() if k != "now"}
        if settings.get("machine_id") != self._profile_settings()["machine_id"]:
            options.update(platform=profiles.view_platform(self._profile_settings(), settings["machine_id"]),
                           capable=set(settings.get("layout", {})), live=self._profile_live, gone=lambda _peer: False)
        reached = ways.reach(settings, peer, **options)
        edges = self._desktop_edges()
        if edges is not None:
            displays = self._own_displays() or {"0": None}
            for corner, state in reached["corners"].items():
                if state["state"] == "free" and not self._corner_crosses(edges, corner):
                    state["state"] = "blocked"
            for side, state in reached["sides"].items():
                if state["state"] == "free" and not any(edges.crosses(key, side) for key in displays):
                    state["state"] = "unavailable"
        return reached

    def _profile_live(self, peer):
        return peer == self._profile_settings()["machine_id"] or self._live(peer)

    def _ledger_side(self, peer, side):
        """A wrap-around chip: free adds the side (turning Edge on), on removes it, kept with Edge
        off turns Edge on and otherwise removes it. Held and unavailable sides change nothing."""
        settings = self._crossing_view_settings()
        if self._reach(settings, peer)["sides"][side]["state"] not in ("free", "on", "kept"):
            return
        held = ways.ways(settings, peer)
        edge_on = bool(ways.picked_thirds(held["methods"], held["parts"]))
        edges = list(held["edges"])
        if side not in edges:
            self._write_ways(peer=peer, edges=edges + [side], edge=True)
        elif not edge_on:
            self._write_ways(peer=peer, edge=True)
        else:
            self._write_ways(peer=peer, edges=[kept for kept in edges if kept != side])

    def _ledger_corner(self, peer, corner):
        settings = self._crossing_view_settings()
        corners = list(ways.ways(settings, peer)["corners"])
        # A corner already on can always be taken off; a new one needs a side contact and nobody else holding it.
        if corner not in corners and self._reach(settings, peer)["corners"][corner]["state"] != "free":
            return
        self._write_ways(peer=peer, corners=[kept for kept in corners if kept != corner] if corner in corners
                         else corners + [corner])

    def _ledger_jump(self, peer, value):
        if self._config is None or self._profile_remote():
            return
        try:
            app_config.set_jump_key(self.config_path, peer, value, self._config.trigger_key)
        except ConfigError as exc:
            self.atlas_canvas.announce(self._shown(tr(str(exc))))
        self._read_crossing()
        self.sender.refresh()
        self._reflect_ways()

    @_crossing_refresh
    def _ways_changed(self, way: str, on: bool) -> None:
        if self._config is None:
            return
        if way == "shortcut":
            self._config.crossing_methods = pages_win.toggle_way(self._config.crossing_methods, way, on)
            self._persist()
            self.sender.update_config(self._config)
            self._reflect_ways()
            self._reflect_look()
            return
        held = ways.ways(self._crossing_settings(), self._chosen_machine())["methods"]
        methods = pages_win.toggle_way(held, way, on)
        if way == "edge" and not on:
            methods = [kind for kind in methods if kind != "part"]
        self._write_ways(methods=[kind for kind in methods if kind != "shortcut"])

    @staticmethod
    def _crossing_text(widget, text):
        if widget.text() != text:
            widget.setText(text)


    @_crossing_refresh
    def _canvas_third(self, peer: str, third: str) -> None:
        if third in ways.CORNERS:
            self._ledger_corner(peer, third)
        else:
            self._ledger_third(peer, third)

    @_crossing_refresh
    def _reflect_ways(self) -> None:
        """Refresh the map and existing ledger cells without replacing the page."""
        config = self._config or default_config()
        if hasattr(self, "display_peer_module"):
            self.display_peer_module.refresh()
        self.atlas_canvas.display_peer_labels = {
            display: self._profile_machine_name(self._crossing_settings(), binding.get("peer"))
            for display, binding in (config.display_peers.get("assignments", {}).items()
                if isinstance(config.display_peers.get("assignments"), dict) else ())
            if isinstance(binding, dict)}
        full = self._profile_settings()
        self._reflect_profiles(full)
        settings = self._crossing_view_settings()
        remote = self._profile_remote()
        viewed_id = settings["machine_id"]
        chosen = self._chosen_machine()
        # Another machine's row lists its peers from its view; this machine's own, the cached entries.
        entries = peerlist.desktops(settings["peers"])
        labels = {config.machine_id: tr("This PC")}
        hide = self._hide_addresses()
        labels.update({entry["id"]: peerlist.label_for(entries, peer_id=entry["id"], hide=hide)
                       or tr("an unknown computer")
                       for entry in entries})
        all_layout = ways.derive_layout(settings, gap=0)
        labels.update({peer: (None if hide else tile.get("name")) or tr("an unknown computer")
                       for peer, tile in all_layout.items() if peer not in labels})
        if profiles.same_ways_on(full):
            labels.update({peer: self._profile_machine_name(full, peer) for peer in all_layout})
        left_out = {entry["id"] for entry in entries if entry.get("left_out")}
        dormant = {entry["id"] for entry in entries if peerlist.dormant_reason(entry) is not None or self._gone(entry["id"])}
        in_use = {entry["id"]: entry.get("in_use", True) for entry in entries}
        shelved = left_out | dormant | {peer for peer, enabled in in_use.items() if not enabled}
        layout = {peer: tile for peer, tile in all_layout.items() if peer not in shelved}
        known_caps = self._design_peer_caps()
        capable = {peer for peer, caps in known_caps.items() if "layout" in caps}
        active = {**settings, "peers": [entry for entry in entries if entry["id"] not in shelved]}
        if remote:
            capable = set(layout)
        result = ways.compile_layout(active, layout, capable=capable,
                                     platform=profiles.view_platform(full, viewed_id))
        tile_states = result.get("tiles", {})
        tile_states[viewed_id] = {"state": "this", "detail": self._profile_machine_name(full, viewed_id)}
        legacy = {}
        edges = self._desktop_edges()
        ledger_reach = {entry["id"]: self._reach(settings, entry["id"]) for entry in entries}
        for entry in entries:
            peer = entry["id"]
            state = tile_states.setdefault(peer, {})
            held = ways.ways(settings, peer)
            picked = ways.picked_thirds(held["methods"], held["parts"])
            touched = state.get("thirds")
            own, tile = layout.get(viewed_id), layout.get(peer)
            contact = ways._rect_contact(own, tile) if own and tile else None
            edge_on = bool(set(held["methods"]) & {"edge", "part"})
            # Pads for the corners that cross now, from the compile, never the saved intent alone.
            corners = [corner for corner in state.get("corners", [])
                       if self._corner_crosses(edges, corner, state.get("corner_displays", {}).get(corner))
                       ] if peer not in shelved else []
            reached = ledger_reach[peer]["sides"]
            corner_options = ([corner for corner in ways.CORNERS
                               if corner in corners or ledger_reach[peer]["corners"][corner]["state"] == "free"]
                              if peer not in shelved else [])
            lit = [part for part in picked if touched is None or part in touched]
            crossing = edge_on and state.get("state") in ("edge", "part")
            configured = bool(crossing or state.get("wraps") or state.get("corners"))
            if edges is not None and (crossing or state.get("wraps")):
                wrapped = {(wrap.get("display"), wrap["side"]) for wrap in state.get("wraps", ())}
                by_edge = {}
                for zone in result["settings"]["zones"]:
                    if zone.get("peer") != peer or zone.get("kind") not in ("edge", "part"):
                        continue
                    key = zone.get("display"), zone.get("side", held["side"])
                    if key not in wrapped:
                        by_edge.setdefault(key, set()).update(edges.crossing_parts(zone, held["side"]))
                state["lit_edges"] = by_edge
                available = set().union(*by_edge.values())
                state["wraps"] = [wrap for wrap in state.get("wraps", []) if edges.crossing_parts(wrap)]
                lit = [part for part in lit if part in available]
                crossing = crossing and bool(available)
            reachable = bool(crossing or state.get("wraps") or corners)
            state.update(methods=held["methods"], side=held["side"], corner=held["corner"], corners=corners,
                         corner_options=corner_options,
                         kept_wraps=[side for side in ways.EDGES if reached[side]["state"] == "kept"],
                         thirds=picked, lit=lit, crosses=reachable,
                         blocked=edges is not None and configured and not reachable,
                         edge_off=not edge_on and not corners and bool(contact and contact[0] != "corner"),
                         linked=self._profile_live(peer))
            if state["edge_off"]:
                state["state"] = "gap"
            platform_name = {"windows": tr("Windows"), "macos": tr("macOS"), "linux": tr("Linux")}.get(
                entry.get("platform"), tr("Computer"))
            state["detail"] = f"{platform_name} · {tr('Linked') if state['linked'] else tr('Offline')}"
            version = entry.get("app", "")
            if peer in known_caps and peer not in capable and version:
                version = version if version.startswith("Beamer ") else f"Beamer {version}"
                legacy[peer] = tr("{version} · only sees which side").format(version=version)
                state.update(legacy=True, legacy_label=legacy[peer])
        on = profiles.same_ways_on(full)
        for peer in layout:
            tile_states.setdefault(peer, {})["profile_word"] = profiles.tile_word(
                full, peer, linked=self._profile_live(peer), caps=self._profile_caps(peer, full))
        self.atlas_canvas.profile_mode = on
        self.atlas_canvas.remote = remote
        self.atlas_canvas.read_only = self._profile_read_only()
        canvas_chosen = self.atlas_canvas.selected if self.atlas_canvas.selected in layout else chosen
        name_map = {}
        for peer_key, peer_tile in layout.items():
            for disp_key in (peer_tile.get("displays") or {"0": {}}):
                custom = profiles.screen_name(full, peer_key, str(disp_key), tile=peer_tile)
                if custom:
                    name_map[(peer_key, str(disp_key))] = custom
        self.atlas_canvas.set_tiles(layout, labels, tile_states, canvas_chosen, config.shortcut_goes_to,
                                    {entry["id"]: entry.get("shortcut_cycle", True) for entry in entries},
                                    capable, own_id=viewed_id,
                                    rename_values={entry["id"]: self._shown(entry.get("label") or entry.get("name") or "")
                                                   for entry in entries},
                                    desk_zones=profiles.effective_zone_document(full),
                                    advanced_edges=profiles.advanced_edges_on(full), screen_names=name_map)
        self.atlas_canvas.set_left_out(left_out, in_use, dormant)
        refresh_map_fixes = getattr(getattr(self, "crossing_page", None), "refresh_map_fixes", None)
        if refresh_map_fixes is not None:
            refresh_map_fixes()
        self._refresh_display_sizes()
        key = key_names.shown(TRIGGER_KEYS.get(config.trigger_key, config.trigger_key))
        self.crossing_ledger.reflect(settings, all_layout, labels, chosen, self._profile_live, key, legacy, ledger_reach)
        self.dragging_switch.setEnabled(bool(self._ways_in() & {"edge", "part", "corner"}))
        feature_ledger.set_available(self.pointer_module, not remote and not platform_parts.WAYLAND)
        feature_ledger.set_available(self.resistance_module, not remote)
        feature_ledger.set_available(self.shortcut_module, not remote)
        self.shortcut_tile.blockSignals(True)
        try:
            self.shortcut_tile.setChecked("shortcut" in config.crossing_methods)
        finally:
            self.shortcut_tile.blockSignals(False)
        self.shortcut_tile.set_detail(ways.shortcut_detail(key, config.shortcut_goes_to))
        self.shortcut_target_choice.set_value(config.shortcut_goes_to)
        self._crossing_text(self.shortcut_target_note, pages_win.shortcut_destination_note(
            config.shortcut_goes_to, config.trigger_style == "hold"))
        held = ways.ways(settings, chosen)
        self.resistance_strip.set_edge(held["side"] or "right")
        view = pages_win.crossing_view_state(1 + len(entries), profiles.runtime_mode(full))
        self._refresh_crossing_computers(full, entries)
        self._reflect_crossing_mode(full, view)
        self._reflect_local_wrap(full, view)
        self.crossing_zone_editor.refresh_context()
        zones_available = view["one_computer"] or not view["shortcut_only"]
        widgets.set_visible(self.crossing_zone_module, zones_available)
        self.crossing_computers.eyebrow.setText(tr("This PC") if view["one_computer"] else tr("Computers"))
        self.crossing_layout_button.hide()
        if hasattr(self, "pause_button"):
            self.pause_button.setVisible(view["pause"] and self._crossing_state_args()[4])
        if hasattr(self, "pause_row"):
            self.pause_row.hide()
        self.ways_module.setVisible(view["layout"])
        feature_ledger.set_available(self.arrangement_module, view["layout"] or view["one_computer"])
        if view["one_computer"]:
            for module in (self.display_peer_module, self.headless_viewer_module,
                           self.local_actions_module, self.way_home_module,
                           self.mouse_shortcuts_module, self.linux_tray_note, self.shortcut_module):
                feature_ledger.set_available(module, False)
            feature_ledger.set_available(self.own_screens_module, len(self._own_displays()) > 1)
        else:
            feature_ledger.set_available(self.own_screens_module, True)
            for module in (self.display_peer_module, self.local_actions_module,
                           self.way_home_module, self.mouse_shortcuts_module):
                feature_ledger.set_available(module, module is not self.local_actions_module
                                             or feature_flags.BEAM_ENABLED)
            feature_ledger.set_available(self.headless_viewer_module, feature_flags.HEADLESS_ENABLED)
        feature_ledger.set_available(self.linux_tray_note, not view["one_computer"] and linux_guidance_applies())
        feature_ledger.set_available(self.profile_controls, not view["one_computer"])
        feature_ledger.set_available(self.profile_ledger_module, not view["one_computer"])
        feature_ledger.set_available(self.resistance_module, view["resistance"] and not remote)
        feature_ledger.set_available(self.pointer_module,
                                     view["drag_protection"] and not remote and not platform_parts.WAYLAND)
        feature_ledger.set_available(self.fullscreen_hold_module, view["layout"] and not platform_parts.WAYLAND)
        if hasattr(self, "crossing_ledger"):
            for row in self.crossing_ledger.rows.values():
                row.edge.setVisible(view["joins"])
                row.corner_cell.setVisible(view["joins"])
            for index in (1, 2):
                header = self.crossing_ledger.header.layout().itemAtPosition(0, index)
                if header is not None:
                    header.widget().setVisible(view["joins"])
        if hasattr(self, "crossing_page"):
            self.crossing_page.refresh_states()

    def _jump_arming(self, armed: bool) -> None:
        self.sender.jump_recording = armed

    def _record_jump_key(self, value: str) -> None:
        self._ledger_jump(self._chosen_machine(), value)

    def _set_hold_full_screen(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.hold_full_screen = bool(enabled)
        self._config.own_screens_hold_full_screen = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)
        if self._needs_capture():
            self._start_sending(self._config)
        else:
            self._stop_sending()

    def _set_own_screens_resistance(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.own_screens_resistance = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)
        if self._needs_capture():
            self._start_sending(self._config)
        else:
            self._stop_sending()

    def _set_own_screens_drag_bypass(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.own_screens_drag_bypass = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)

    def _set_cursor_centering(self, value: str) -> None:
        if self._config is None or not return_edge.valid_cursor_centering(value):
            return
        self._config.cursor_centering = value
        self._persist()
        self.sender.update_config(self._config)

    def _set_centre_pointer_on_leave(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.centre_pointer_on_leave = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)

    def _save_crossing_excluded_apps(self) -> bool:
        timer = getattr(self, "_crossing_exclusions_timer", None)
        if timer is not None:
            timer.stop()
        if self._config is None or not hasattr(self, "crossing_exclusions"):
            return False
        # Stays set until the typed list is saved, so a failed or invalid one is retried by the next
        # flush (a profile switch) and not replaced by the old list when the page refreshes.
        self._crossing_exclusions_unsaved = True
        raw = [part.strip() for part in self.crossing_exclusions.text().split(",") if part.strip()]
        try:
            validated = crossing_gate.validate_exclusions(raw)
        except ValueError:
            if hasattr(self, "crossing_exclusions_feedback"):
                self.crossing_exclusions_feedback.setText(
                    tr("Could not save excluded apps. Check the list and try again.")
                )
                self.crossing_exclusions_feedback.show()
            return False
        previous = list(self._config.crossing_excluded_apps)
        self._config.crossing_excluded_apps = validated
        if not self._persist():
            self._config.crossing_excluded_apps = previous
            return False
        self._crossing_exclusions_unsaved = False
        if hasattr(self, "crossing_exclusions_feedback"):
            self.crossing_exclusions_feedback.setText("")
            self.crossing_exclusions_feedback.hide()
        self.sender.update_config(self._config)
        return True

    def _flush_crossing_exclusions(self) -> bool:
        timer = getattr(self, "_crossing_exclusions_timer", None)
        pending = getattr(self, "_crossing_exclusions_unsaved", False)
        return (timer is None or not timer.isActive()) and not pending or self._save_crossing_excluded_apps()

    def _set_headless_viewer_enabled(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.headless_viewer_enabled = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)
        if not enabled:
            self.sender._headless_emergency("viewer_disabled")
            coordinator, self._headless_coordinator = self._headless_coordinator, None
            self.headless_timer.stop()
            if coordinator is not None:
                coordinator.stop()
            self.server._headless_service = None
            self.sender.headless_service = None
        elif not self._configure_headless_session(self._config):
            self.headless_viewer_switch.blockSignals(True)
            self.headless_viewer_switch.setChecked(False)
            self.headless_viewer_switch.blockSignals(False)
            self._config.headless_viewer_enabled = False
            self._persist()
            self.sender.update_config(self._config)

    def _needs_capture(self) -> bool:
        if getattr(self, '_node_mode_stopped', False):
            return False
        config = self._config
        local_capture = bool(config and not platform_parts.WAYLAND and (
            config.own_screens_hold_full_screen
            or len(QApplication.screens()) > 1
            or any(row.get("enabled") and feature_flags.action_runs(row.get("action"))
                   for row in config.virtual_desktops.get("actions", []))
        ))
        return bool(self._any_send() or local_capture)

    def _save_local_actions(self, config) -> None:
        if self._config is None:
            return
        self._config.virtual_desktops = config
        self.local_actions.replace(config)
        self._sync_local_action_timer()
        if hasattr(self, "local_actions_module") and self.local_actions_module.config != config:
            self.local_actions_module.load_external(config)
        self._persist()
        if self._needs_capture():
            self._start_sending(self._config)
        else:
            self._stop_sending()

    def _create_local_action_timer(self) -> None:
        self.local_action_timer = QTimer(self)
        self.local_action_timer.setInterval(33)
        self.local_action_timer.timeout.connect(self._tick_local_actions)
        self.local_actions.on_activity = lambda: self.bridge.headless_callback.emit(self._sync_local_action_timer)

    def _sync_local_action_timer(self) -> None:
        enabled = (self._config is not None and not platform_parts.WAYLAND
                   and self.local_actions.needs_clock())
        if enabled and not self.local_action_timer.isActive():
            self.local_action_timer.start()
        elif not enabled and self.local_action_timer.isActive():
            self.local_action_timer.stop()

    def _save_local_action_conflicts(self, config) -> None:
        if config == self.local_actions.config:
            self._save_local_actions(config)

    def _tick_local_actions(self) -> None:
        if self._closing or self._config is None or platform_parts.WAYLAND or not self.local_actions.enabled:
            self.local_action_timer.stop()
            return
        try:
            self.local_action_backend.poll()
            self.local_actions.tick()
        except Exception:
            self.local_actions.cancel()
            LOGGER.exception("Local desktop state is unavailable")
        finally:
            self._sync_local_action_timer()

    def _set_hide_idle_pointer(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.hide_idle_pointer = bool(enabled)
        self._persist()
        if not enabled and self._idle_pointer is not None:
            self._idle_pointer.cancel()
        self._set_driving_pointer(bool(enabled) and self.sender.pointer_redirecting)

    def _set_home_shortcut(self, enabled: bool) -> None:
        """Wayland only: binding the shortcut asks the desktop, so it starts only when chosen."""
        shortcut = getattr(self, "global_shortcut", None)
        if self._config is None or shortcut is None:
            return
        self._config.home_shortcut = bool(enabled)
        self._persist()
        if enabled:
            shortcut.start()
        else:
            shortcut.stop()

    def _media_receive_changed(self, enabled):
        cfg = self._config
        peers = getattr(self, "_media_peers", None) or getattr(self, "_desktop_media_peers", lambda: ())()
        policy, sources = key_routes.receive_settings(
            cfg.media_policy, cfg.key_route_sources, peers, enabled)
        self._save_key_routes(sources=sources, media_direction="receive", media_policy=policy)

    def _record_home_chord(self, value: str) -> None:
        if self._config is None or not ways.valid_jump_key(value):
            return
        if ways._trigger_in_chord(self._config.trigger_key, value):
            self.atlas_canvas.announce(tr("That key conflicts with the input shortcut; choose another combination."))
            self.home_chord_recorder.set_value(self._config.home_chord)
            return
        self._config.home_chord = value
        self._persist()
        self.sender.update_config(self._config)

    def _hiding_pointer(self) -> bool:
        return self._idle_pointer is not None and (self._config is None or self._config.hide_idle_pointer)

    def _set_block_while_dragging(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.block_while_dragging = bool(enabled)
        self._persist()
        self.sender.update_config(self._config)


    def _tell(self, peer: str) -> None:
        """This PC's side for `peer` as held, stamped as held, with whether a way leads there (WIRE.md
        section 8), over whichever link is up. Nothing while no side is set."""
        settings = self._crossing_settings()
        entry = next((item for item in settings["peers"] if item.get("id") == peer), None)
        if entry is None:
            return
        edge = entry.get("side")
        if edge not in return_edge.EDGES:
            if peer not in self._layout_capable():
                return
            # Picture peers ignore the wire edge; a gap must still report its return-way status.
            edge = "right"
        author = protocol.read_id(entry.get("side_by")) or protocol.read_id(self._config.machine_id)
        target = protocol.read_id(peer)
        if author is None or target is None:
            return
        self._send_to(target, protocol.arrangement_v6(
            edge, int(entry.get("side_set_at", 0)), author, way_back=ways.has_way(settings, peer),
            way_back_by=protocol.read_id(ways.way_back_by(settings, peer)),
        ))

    def _on_arrangement(self, peer: str, edge: str, set_at: int, by: str, way_back=None, way_back_by=None) -> None:
        if self._config is None:
            return
        if app_config.node_mode.management_active(app_config.load_settings(self.config_path)):
            return
        options = self._crossing_event_args()
        with app_config.SETTINGS_LOCK:
            outcome = crossing_state.receive_arrangement(
                app_config.load_settings(self.config_path), peer,
                {"edge": edge, "set_at": set_at, "by": protocol.read_id(by),
                 "way_back": way_back, "way_back_by": protocol.read_id(way_back_by)},
                **options)
            self._carry_crossing(outcome, phase="persist")
        self._carry_crossing(outcome, phase="notify")

    def _pull_peer_fields(self, *, refresh_ui=True) -> None:
        """What links wrote into the first peer, into the window's flat view, and every machine's side
        and zones as links and arrangements left them, into the Crossing page."""
        if self._config is None:
            return
        try:
            learned = app_config.learned_fields(self.config_path)
        except (ConfigError, OSError):
            LOGGER.exception("The peers could not be read")
            return
        for name, value in learned.items():
            setattr(self._config, name, value)
        self.sender.update_config(self._config)
        self._read_crossing()
        if refresh_ui:
            self._reflect_look()
            self._reflect_ways()

    def _resistance_module(self, current: Config) -> QWidget:
        self.resistance_readout = widgets.label(f"{current.crossing_resistance_px} px", "body")
        trailing = QWidget()
        trailing.setProperty("vernier", "plain")
        trailing_layout = QHBoxLayout(trailing)
        trailing_layout.setContentsMargins(0, 0, 0, 0)
        trailing_layout.setSpacing(12)
        trailing_layout.addWidget(self._same_module_switch("crossing"))
        trailing_layout.addWidget(self.resistance_readout)
        module = widgets.Module(tr("Resistance"), trailing=trailing)
        module.body.addWidget(self.same_markers["crossing"])
        self.resistance_strip = PushStrip()
        self.resistance_strip.set_edge("right")
        self.resistance_strip.set_value(current.crossing_resistance_px)
        self.resistance_slider = self.resistance_strip
        self.resistance_strip.valueChanged.connect(self._resistance_changed)
        module.body.addWidget(self.resistance_strip)
        return module

    def _resistance_changed(self, value: int) -> None:
        self.resistance_readout.setText(tr("{value} px").format(value=value))
        if self._config is None:
            return
        self._config.crossing_resistance_px = int(value)
        self._config.own_screens_resistance_px = int(value)
        self.sender.update_config(self._config)
        configure_seams = getattr(self, "_configure_capture_seams", None)
        if callable(configure_seams):
            configure_seams(self._config)
        self._debounce_save()

    def _on_local_pressure(self, edge: str, pressure: float, crossed: bool, _part=None) -> None:
        if self._closing or not hasattr(self, "resistance_strip"):
            return
        resistance = self.resistance_strip.value()
        if crossed:
            self.resistance_pressure_timer.stop()
            self.resistance_strip.set_pressure(resistance, edge, crossed=True)
            return
        self.resistance_strip.set_pressure(pressure * resistance, edge)
        if pressure > 0:
            self.resistance_pressure_timer.start()
        else:
            self.resistance_pressure_timer.stop()

    def _on_own_screens_pressure(self, edge: str, pressure: float, crossed: bool, display=None, position=None) -> None:
        if self.beam_feedback_paused:
            return
        if self._closing or not hasattr(self, "own_screens_strip"):
            return
        resistance = self.own_screens_strip.value()
        if crossed:
            self.own_screens_pressure_timer.stop()
            self._own_screens_pressure_px = 0.0
            self.own_screens_strip.set_pressure(resistance, edge, crossed=True)
        else:
            self._own_screens_pressure_px = max(0.0, pressure * resistance)
            self._own_screens_pressure_at = time.monotonic()
            self.own_screens_strip.set_pressure(self._own_screens_pressure_px, edge)
            if self._own_screens_pressure_px > 0:
                self.own_screens_pressure_timer.start()
            else:
                self.own_screens_pressure_timer.stop()

    def _refresh_own_screens_pressure(self) -> None:
        elapsed = max(0.0, time.monotonic() - self._own_screens_pressure_at)
        pressure = max(0.0, self._own_screens_pressure_px - elapsed * 300.0)
        self.own_screens_strip.set_pressure(pressure, self.own_screens_strip._active_edge)
        if pressure <= 0:
            self.own_screens_pressure_timer.stop()

    def _relay_sender_pressure(self, edge: str, pressure: float, crossed: bool, part=None) -> None:
        self.bridge.pressure.emit(edge, pressure, crossed, part)
        self.bridge.local_pressure.emit(edge, pressure, crossed, part)

    def _refresh_local_pressure(self) -> None:
        pressure = self.sender.pressure_at(time.monotonic())
        resistance = self.resistance_strip.value()
        self.resistance_strip.set_pressure(pressure * resistance)
        if pressure <= 0:
            self.resistance_pressure_timer.stop()

    # -- Keyboard -----------------------------------------------------------------------------

    def _keyboard_page(self, layout, current: Config) -> None:
        self.input_mode_module = self._input_mode_module(current)
        layout.addWidget(self.input_mode_module)
        self.input_sources_module = self._input_sources_module(current)
        layout.addWidget(self.input_sources_module)
        self.key_routes_module = self._key_routes_module()
        layout.addWidget(self.key_routes_module)
        self.key_route_sources_module = self._key_route_sources_module()
        layout.addWidget(self.key_route_sources_module)
        self.modifier_module = self._modifier_module(current)
        layout.addWidget(self.modifier_module)
        self.ignored_module = self._ignored_module(current)
        layout.addWidget(self.ignored_module)
        self.speed_module = self._speed_module(current)
        layout.addWidget(self.speed_module)

    def _input_mode_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Input to send"), alpha="keyboard-input-mode")
        self.input_mode_choice = widgets.Choice(
            (("both", tr("Keyboard and mouse")), ("keyboard", tr("Keyboard only")),
             ("mouse", tr("Mouse only"))),
            columns=3, current=current.input_mode, on_change=self._set_input_mode
        )
        self.input_mode_choice.set_names(tr("Input to send"))
        if platform_parts.WAYLAND:
            for mode, title in (("mouse", tr("Mouse only")), ("keyboard", tr("Keyboard only"))):
                button = self.input_mode_choice._buttons[mode]
                button.setEnabled(False)
                button.setToolTip(tr("Wayland sends keyboard and mouse together; the saved preference is retained."))
                button.setAccessibleName(tr("{mode}, unavailable on Wayland").format(mode=title))
        module.body.addWidget(self.input_mode_choice.view)
        if platform_parts.WAYLAND:
            module.body.addWidget(widgets.label(tr("Wayland can send keyboard and mouse together only. Choose Keyboard and mouse to send from this PC."), "note", wrap=True))
        module.body.addWidget(widgets.label(tr("Choose a computer, then use Send input or your shortcut. The unselected device stays here."), "note", wrap=True))
        module.body.addWidget(widgets.label(tr("For separate sources, choose Keyboard only or Mouse only on each sending computer."), "note", wrap=True))
        return module

    def _input_sources_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Sources on this computer"), alpha="keyboard-input-sources")
        self.independent_sources_switch = widgets.Switch(tr("Receive keyboard and mouse from separate computers"))
        self.independent_sources_switch.setFont(theme.font(theme.TYPE["body"]))
        self.independent_sources_switch.setChecked(current.independent_sources)
        module.body.addWidget(self.independent_sources_switch)
        self.source_choices = {}
        for category, title in (("keyboard", tr("Keyboard source")), ("pointer", tr("Mouse source"))):
            module.body.addWidget(widgets.label(title, "body"))
            menu = QComboBox()
            menu.setAccessibleName(title)
            menu.setMaximumWidth(320)
            menu.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            if category == "keyboard":
                menu.setToolTip(tr("On each source computer, set Send from this computer to Keyboard only or Mouse only, then send input to this computer. Moving this computer's own mouse keeps the keyboard source in place."))
            self.source_choices[category] = menu
            module.body.addWidget(menu)
        self._refresh_input_sources()
        self.independent_sources_switch.toggled.connect(self._set_input_sources)
        for menu in self.source_choices.values():
            menu.currentIndexChanged.connect(self._set_input_sources)
        self.independent_sources_switch.setToolTip(tr("Automatic accepts an available source. This computer keeps that device local. Local devices remain usable for recovery. Changing a source ends its current sharing. These choices apply only here."))
        module.body.addWidget(widgets.label(tr("Changing a source ends sharing for that device. You can still use local devices."), "note", wrap=True))
        self.shared_pointer_switch = widgets.Switch(tr("Let paired computers share control"))
        self.shared_pointer_switch.setFont(theme.font(theme.TYPE["body"]))
        self.shared_pointer_switch.setChecked(bool(current.shared_pointer_mode))
        self.shared_pointer_switch.toggled.connect(self._set_shared_pointer_mode)
        module.body.addWidget(self.shared_pointer_switch)
        self.shared_pointer_note = widgets.label(
            tr("Use any paired keyboard or mouse on the computer with the pointer."),
            "note", wrap=True,
        )
        module.body.addWidget(self.shared_pointer_note)
        return module

    def _set_shared_pointer_mode(self, enabled: bool) -> None:
        self._save_paired_control("shared_pointer_mode", "shared_pointer", enabled)

    def _refresh_input_sources(self) -> None:
        if not hasattr(self, "source_choices") or self._config is None:
            return
        selected = [self._config.keyboard_source, self._config.pointer_source]
        choices = input_sources.choices(self._peer_entries, selected, hide=self._hide_addresses())
        key = (tuple(choices), tuple(selected), self._config.independent_sources)
        if key == getattr(self, "_source_choices_key", None):
            return
        self._source_choices_key = key
        switch = self.independent_sources_switch
        blocked = switch.blockSignals(True)
        switch.setChecked(self._config.independent_sources)
        switch.blockSignals(blocked)
        for category, menu in self.source_choices.items():
            blocked = menu.blockSignals(True)
            menu.clear()
            for value, title in choices:
                menu.addItem(title, value)
            menu.setCurrentIndex(max(0, menu.findData(getattr(self._config, f"{category}_source"))))
            menu.setEnabled(self._config.independent_sources)
            menu.blockSignals(blocked)

    def _set_input_sources(self, *_ignored) -> None:
        if self._config is None:
            return
        cfg = self._config
        before = (cfg.independent_sources, cfg.keyboard_source, cfg.pointer_source)
        cfg.independent_sources = self.independent_sources_switch.isChecked()
        cfg.keyboard_source = self.source_choices["keyboard"].currentData()
        cfg.pointer_source = self.source_choices["pointer"].currentData()
        if self._persist():
            self.server.input_sources_changed()
        else:
            cfg.independent_sources, cfg.keyboard_source, cfg.pointer_source = before
            self._source_choices_key = None
        self._refresh_input_sources()

    def _key_routes_module(self) -> QWidget:
        module = widgets.Module(tr("Keys to another computer"), alpha="keyboard-key-routes")
        self.route_media_target = QComboBox()
        self.route_key = QComboBox()
        self.route_custom_target = QComboBox()
        for key, title in key_routes.KEY_CHOICES:
            self.route_key.addItem(tr(title), key)
        self.route_key.setCurrentIndex(max(0, self.route_key.findData("f8")))
        for title, menu in ((tr("Media keys go to"), self.route_media_target),
                            (tr("Advanced key"), self.route_key),
                            (tr("Send this key to"), self.route_custom_target)):
            module.body.addWidget(widgets.label(title, "body"))
            menu.setAccessibleName(title)
            menu.setMaximumWidth(320)
            menu.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            menu.setMaximumWidth(320)
            module.body.addWidget(menu)
            menu.setEnabled(not platform_parts.WAYLAND)
        self.route_summary = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.route_summary)
        self.route_status = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.route_status)
        if platform_parts.WAYLAND:
            module.body.addWidget(widgets.label(tr("Always sending chosen keys is not available on Wayland. You can allow routed keys from another computer below."), "note", wrap=True))
        module.body.addWidget(widgets.label(tr("Without a connection or permission, the key works here. Mouse only keeps media and brightness keys here."), "note", wrap=True))
        self.route_media_target.currentIndexChanged.connect(lambda *_: self._key_route_target_changed("media"))
        self.route_custom_target.currentIndexChanged.connect(lambda *_: self._key_route_target_changed("custom"))
        self.route_key.currentIndexChanged.connect(self._refresh_key_routes)
        return module

    def _key_route_sources_module(self) -> QWidget:
        module = widgets.Module(tr("Allow routed keys here"), alpha="keyboard-key-route-sources")
        self.media_policy_module = widgets.Module(tr("Media keys"))
        self.media_receive = widgets.Switch(tr("Let other computers send media keys here"))
        self.media_policy_module.body.addWidget(self.media_receive)
        self.media_receive.toggled.connect(self._media_receive_changed)
        self.route_source = QComboBox()
        self.route_source.setAccessibleName(tr("Allow routed keys from"))
        self.route_source.setMaximumWidth(320)
        self.route_source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.route_source.setMaximumWidth(320)
        module.body.addWidget(widgets.label(tr("From computer"), "body"))
        module.body.addWidget(self.route_source)
        self.route_media_allow = widgets.Switch(tr("Allow media keys"))
        self.route_media_allow.setFont(theme.font(theme.TYPE["body"]))
        module.body.addWidget(self.route_media_allow)
        self.route_receive_key = QComboBox()
        self.route_receive_key.setAccessibleName(tr("Advanced key to allow"))
        self.route_receive_key.setMaximumWidth(320)
        self.route_receive_key.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.route_receive_key.setMaximumWidth(320)
        for key, title in key_routes.KEY_CHOICES:
            self.route_receive_key.addItem(tr(title), key)
        self.route_receive_key.setCurrentIndex(max(0, self.route_receive_key.findData("f8")))
        module.body.addWidget(widgets.label(tr("Advanced key"), "body"))
        module.body.addWidget(self.route_receive_key)
        self.route_custom_allow = widgets.Switch(tr("Allow this key"))
        self.route_custom_allow.setFont(theme.font(theme.TYPE["body"]))
        module.body.addWidget(self.route_custom_allow)
        module.body.addWidget(widgets.label(tr("Only keys allowed here can arrive from the chosen computer."), "note", wrap=True))
        self._refresh_key_routes()
        self.route_source.currentIndexChanged.connect(self._refresh_key_routes)
        self.route_receive_key.currentIndexChanged.connect(self._refresh_key_routes)
        self.route_media_allow.toggled.connect(lambda *_: self._key_route_source_changed("media"))
        self.route_custom_allow.toggled.connect(lambda *_: self._key_route_source_changed("custom"))
        return module

    def _cached_peers(self):
        if getattr(self, "_peers_loaded", False) or self._peer_entries:
            return self._peer_entries
        return self.book.peers() if hasattr(self, "book") else ()

    def _desktop_media_peers(self) -> tuple:
        peers = getattr(self, "_media_peers", None)
        if peers:
            return peers
        entries = self._cached_peers()
        return tuple(entry["id"] for entry in peerlist.desktops(entries)
                     if protocol.read_id(entry.get("id")) is not None)

    def _on_key_route_link_changed(self, link=None) -> None:
        self.server.key_route_link_changed(link)
        session = getattr(link, "_session", None)
        if (link is not None and session is not None and link.live()
                and getattr(link, "accepts_input", False) and link._paired_media_capable()
                and not media_key_policy.MEDIA_KEYS.issubset(link.key_route_grants)
                and getattr(link, "_checked_media_session", None) is not session):
            link._checked_media_session = session
            lock = self.__dict__.get("_setup_peers_lock")
            if lock is not None:
                with lock:
                    self.__dict__.setdefault("_missing_media_grant_peers", set()).add(link.peer_id)
            else:
                self.__dict__.setdefault("_missing_media_grant_peers", set()).add(link.peer_id)
            self.bridge.peers_changed.emit()
        self.bridge.key_routes_changed.emit()

    def _sync_paired_setup_peers(self) -> None:
        setup = getattr(self, "paired_setup", None)
        cfg = getattr(self, "_config", None)
        if setup is None or cfg is None:
            return
        lock = self.__dict__.get("_setup_peers_lock")
        if lock is not None:
            with lock:
                reconnected = tuple(self.__dict__.get("_reconnected_setup_peers", ()))
                missing = tuple(self.__dict__.get("_missing_media_grant_peers", ()))
                self.__dict__.setdefault("_reconnected_setup_peers", set()).clear()
                self.__dict__.setdefault("_missing_media_grant_peers", set()).clear()
        else:
            reconnected = tuple(self.__dict__.get("_reconnected_setup_peers", ()))
            missing = tuple(self.__dict__.get("_missing_media_grant_peers", ()))
            self.__dict__.setdefault("_reconnected_setup_peers", set()).clear()
            self.__dict__.setdefault("_missing_media_grant_peers", set()).clear()
        if not reconnected and not missing:
            return
        setup.migrate(self._window_settings().get("audio_follow"),
                      cfg.media_policy, cfg.media_route_mode, cfg.key_routes)
        for peer in missing:
            setup.ensure_media_grant(peer)
        for peer in dict.fromkeys((*reconnected, *missing)):
            setup.peer_connected(peer)

    def _refresh_key_routes(self, *_ignored, config=None) -> None:
        cfg = config or self._config
        if not hasattr(self, "route_custom_allow") or cfg is None:
            return
        routes, sources = cfg.key_routes, cfg.key_route_sources
        entries = peerlist.desktops(self._cached_peers())
        hide = self._hide_addresses()
        peers = {entry["id"]: peerlist.label_for(entries, peer_id=entry["id"], hide=hide) or tr("Computer")
                 for entry in entries
                 if protocol.read_id(entry.get("id")) is not None}
        held = set(routes.values()) | {source for values in sources.values() for source in values}
        self._media_peers = tuple(peers)
        for peer in sorted(held - peers.keys()):
            peers[peer] = tr("Unavailable computer")
        self._key_route_peer_names = peers
        choices = [("", tr("Follow keyboard")), *peers.items()]
        media_choices, media_target = key_routes.media_choices(cfg.media_policy, cfg.media_route_mode, routes, peers)
        setup = getattr(self, "paired_setup", None)
        granted = setup.queue.active_grants("media_receive") if setup else ()
        blocked = self.media_receive.blockSignals(True)
        self.media_receive.setChecked(bool(granted) or media_key_policy.permits_receive(cfg.media_policy))
        self.media_receive.blockSignals(blocked)
        if hasattr(self, "media_receive_note"):
            self.media_receive_note.setText(key_routes.receive_note(cfg.media_policy, cfg.media_route_mode, sources, granted))
        selected = self.route_source.currentData() or ""
        for menu, items, value in (
                (self.route_media_target, media_choices, media_target),
                (self.route_custom_target, choices, routes.get(self.route_key.currentData(), "")),
                (self.route_source, [("", tr("Choose a paired computer")), *peers.items()], selected)):
            blocked = menu.blockSignals(True)
            menu.clear()
            for key, title in items:
                menu.addItem(title, key)
            menu.setCurrentIndex(max(0, menu.findData(value)))
            menu.blockSignals(blocked)
        source = self.route_source.currentData()
        for switch, keys in ((self.route_media_allow, key_routes.MEDIA_KEYS),
                             (self.route_custom_allow, (self.route_receive_key.currentData(),))):
            blocked = switch.blockSignals(True)
            switch.setChecked(bool(source and (switch is self.route_media_allow and source in granted
                                               or any(source in sources.get(key, ()) for key in keys))))
            switch.setEnabled(bool(source))
            switch.blockSignals(blocked)
        labels = dict(key_routes.KEY_CHOICES)
        custom = [tr("{key} to {machine}").format(key=tr(labels[key]), machine=peers.get(target, tr("Unavailable computer")))
                  for key, target in routes.items() if key not in key_routes.MEDIA_KEYS]
        self.route_summary.setText(tr("Individual keys: {routes}").format(routes=", ".join(custom))
                                  if custom else tr("Other keys follow the keyboard unless you choose a destination."))
        self._refresh_key_route_status()

    def _refresh_key_route_status(self) -> None:
        if not hasattr(self, "route_status") or self._config is None:
            return
        server = getattr(self, "server", None)
        statuses = server.key_route_status() if server is not None else {}
        self.route_status.setText(key_routes.status_text(self._config.key_routes, statuses,
            getattr(self, "_key_route_peer_names", {}), getattr(self, "paired_setup", None)))

    def _save_key_routes(self, routes=None, sources=None, media_direction=None, media_policy=None, revoke=None) -> None:
        cfg = self._config
        before = (cfg.key_routes, cfg.key_route_sources, cfg.media_policy, cfg.media_route_mode)
        if routes is not None:
            cfg.key_routes = routes
        if sources is not None:
            cfg.key_route_sources = sources
        if media_direction is not None or media_policy is not None:
            cfg.media_policy, cfg.media_route_mode = key_routes.edit_media(
                cfg.media_policy, cfg.media_route_mode, media_direction, media_policy, cfg.key_routes)
        if self._persist():
            self.sender.update_config(cfg)
            setup = getattr(self, "paired_setup", None)
            if setup is not None:
                if routes is not None:
                    peers = getattr(self, "_media_peers", None) or getattr(self, "_desktop_media_peers", lambda: ())()
                    setup.media_targets(key_routes.media_targets(
                        cfg.media_policy, cfg.media_route_mode, cfg.key_routes, peers))
                elif media_direction == "receive" and not media_key_policy.permits_receive(cfg.media_policy):
                    setup.revoke_media()
                elif revoke:
                    setup.revoke_media(revoke)
            self.server.key_routes_changed()
        else:
            cfg.key_routes, cfg.key_route_sources, cfg.media_policy, cfg.media_route_mode = before
        self._refresh_key_routes()

    def _key_route_target_changed(self, group) -> None:
        if self._config is None or platform_parts.WAYLAND:
            return
        target = self.route_media_target.currentData() if group == "media" else self.route_custom_target.currentData()
        if target == "mixed":
            return
        routes = dict(self._config.key_routes)
        if group == "media" and target in ("local", "follow"):
            for key in key_routes.MEDIA_KEYS:
                routes.pop(key, None)
            receiving = media_key_policy.permits_receive(self._config.media_policy)
            policy = ("follow" if receiving else "send") if target == "follow" else (
                "receive" if receiving else "local")
            self._save_key_routes(routes=routes, media_direction="send", media_policy=policy)
            return
        keys = key_routes.MEDIA_KEYS if group == "media" else (self.route_key.currentData(),)
        for key in keys:
            if target:
                routes[key] = target
            else:
                routes.pop(key, None)
        media = any(key in key_routes.MEDIA_KEYS for key in keys)
        restore = None
        if media:
            restore, self._media_policy_before_target = media_key_policy.after_destination(
                self._config.media_policy, getattr(self, "_media_policy_before_target", None),
                bool(target), any(key in routes for key in key_routes.MEDIA_KEYS))
        self._save_key_routes(routes=routes, media_direction="send" if target and media else None,
                              media_policy=restore)

    def _key_route_source_changed(self, group) -> None:
        source = self.route_source.currentData()
        if not source or self._config is None:
            return
        allow = self.route_media_allow.isChecked() if group == "media" else self.route_custom_allow.isChecked()
        sources = copy.deepcopy(self._config.key_route_sources)
        keys = key_routes.MEDIA_KEYS if group == "media" else (self.route_receive_key.currentData(),)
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

    def _set_input_mode(self, value: str) -> None:
        if self._config is None:
            return
        if platform_parts.WAYLAND and value in ("mouse", "keyboard"):
            return
        previous = self._config.input_mode, self._config.mouse_only
        self._config.input_mode = value
        self._config.mouse_only = value == "mouse"
        if not self._persist():
            self._config.input_mode, self._config.mouse_only = previous
            self.input_mode_choice.set_value(previous[0])
            return
        self.sender.update_config(self._config)

    def _speed_module(self, current: Config) -> QWidget:
        """How a driving machine's pointer feels on this PC: it sends what its own acceleration made of
        the hand's movement, and this PC's settings decide the rest."""
        module = widgets.Module(tr("Another computer's pointer here"))
        self.speed_sliders = {}
        self.speed_readouts = {}
        for key, name, value in (("pointer_speed", N_("Pointer speed"), current.pointer_speed),
                                 ("scroll_speed", N_("Scroll speed"), current.scroll_speed)):
            module.body.addWidget(widgets.label(tr(name), "body"))
            row = QHBoxLayout()
            row.setSpacing(10)
            slider = widgets.Ruler(tr(name), 400, minimum=25)
            slider.setValue(round(value * 100))
            slider.valueChanged.connect(lambda percent, key=key: self._speed_changed(key, percent))
            row.addWidget(slider, 1)
            readout = widgets.label(f"{round(value * 100)}%", "readout")
            row.addWidget(readout)
            module.body.addLayout(row)
            self.speed_sliders[key], self.speed_readouts[key] = slider, readout
        module.body.addWidget(widgets.label(
            tr("For the trackpad or mouse of whichever computer drives this PC."), "note", wrap=True
        ))
        self.reverse_scroll_switch = widgets.Switch(tr("Reverse scrolling from other computers"))
        self.reverse_scroll_switch.setFont(theme.font(theme.TYPE["body"]))
        self.reverse_scroll_switch.setChecked(current.reverse_scroll)
        self.reverse_scroll_switch.toggled.connect(self._reverse_scroll_changed)
        module.body.addWidget(self.reverse_scroll_switch)
        return module

    def _speed_changed(self, key: str, percent: int) -> None:
        self.speed_readouts[key].setText(f"{percent}%")
        if self._config is None:
            return
        setattr(self._config, key, percent / 100)
        self._apply_input_scale(self._config)
        self._debounce_save()

    def _reverse_scroll_changed(self, enabled: bool) -> None:
        if self._config is None:
            return
        self._config.reverse_scroll = bool(enabled)
        self._apply_input_scale(self._config)
        self._debounce_save()

    def _apply_input_scale(self, config: Config) -> None:
        self.server.input_scale = receiver.InputScale(config.pointer_speed, config.scroll_speed, config.reverse_scroll)
        self._share_node_preferences()

    def _share_node_preferences(self, *peers) -> None:
        """A Node that follows this PC matches its pointer and scroll values, now and after each change."""
        from core import node_receiver_runtime as node_mode
        state = getattr(self, '_node_parent_state', None)
        targets = peers or (tuple(state.nodes) if state is not None else ())
        config = self._config
        if not targets or config is None:
            return
        message = protocol.settings_msg(
            node_mode.parent_preferences({key: getattr(config, key) for key in node_mode.LOCAL_DEFAULTS}))
        for target in targets:
            self._send_to(protocol.read_id(target), message)

    def _modifier_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Modifier keys"))
        self.modifier_choice = widgets.Choice(
            tuple((value, tr(title)) for value, title in MODIFIER_STYLE_CHOICES),
            columns=3, current=current.modifier_style, on_change=self._set_modifier_style
        )
        self.modifier_choice.set_names(tr("Modifier keys"))
        module.body.addWidget(self.modifier_choice.view)
        self.modifier_note = widgets.label(tr(MODIFIER_NOTES[current.modifier_style]), "note", wrap=True)
        module.body.addWidget(self.modifier_note)
        self.keyboard_sync_switch = widgets.Switch(tr("Synchronise keyboard layouts"))
        self.keyboard_sync_switch.setFont(theme.font(theme.TYPE["body"]))
        self.keyboard_sync_switch.setChecked(bool(current.sync_keyboard_layout))
        self.keyboard_sync_switch.toggled.connect(self._set_keyboard_sync)
        module.body.addWidget(self.keyboard_sync_switch)
        self.keyboard_sync_note = widgets.label(
            tr("Match the active input language with paired computers."),
            "note", wrap=True,
        )
        module.body.addWidget(self.keyboard_sync_note)
        return module

    def _set_keyboard_sync(self, enabled: bool) -> None:
        self._save_paired_control("sync_keyboard_layout", "keyboard_layout", enabled)

    def _save_paired_control(self, field, feature, enabled, *, author=True) -> bool:
        if self._config is None:
            return False
        previous = getattr(self._config, field)
        setattr(self._config, field, bool(enabled))
        if not self._persist():
            setattr(self._config, field, previous)
            return False
        self.sender.update_config(self._config)
        if field == "sync_keyboard_layout":
            sync_changed = getattr(getattr(self, "server", None), "keyboard_sync_changed", None)
            if sync_changed is not None:
                sync_changed()
        setup = getattr(self, "paired_setup", None)
        if author and setup is not None:
            setup.change(feature, bool(enabled))
        return True

    def _set_modifier_style(self, value: str) -> None:
        self.modifier_note.setText(tr(MODIFIER_NOTES[value]))
        if self._config is None:
            return
        self._config.modifier_style = value
        self._persist()
        self.sender.update_config(self._config)

    def _ignored_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Stays on this PC"))
        self.ignored_note = widgets.label("", "note", wrap=True)
        module.body.addWidget(self.ignored_note)
        self.ignored_list = QVBoxLayout()
        self.ignored_list.setSpacing(4)
        module.body.addLayout(self.ignored_list)
        self.ignored_recorder = widgets.InputRecorder(
            tr("Add a key or button"), self._record_ignored, capture_win.hook_vk,
            mono=False, hint=tr("Click, then press it"), recording_hint=tr("Click again to cancel"),
        )
        module.body.addWidget(self.ignored_recorder)
        self._show_ignored(list(current.ignored_inputs))
        return module

    def _show_ignored(self, entries: list, refused: str = "") -> None:
        while self.ignored_list.count():
            widget = widgets.take_widget(self.ignored_list)
            if widget is not None:
                widget.deleteLater()
        for entry in entries:
            row = QFrame()
            row.setProperty("vernier", "entry")
            row_layout = QHBoxLayout(row)
            row_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            row_layout.setContentsMargins(12, 2, 4, 2)
            name = widgets.label(capture_win.input_title(entry), "readout")
            row_layout.addWidget(name, 1)
            remove = QPushButton(tr("Remove"))
            remove.setProperty("vernier", "remove")
            remove.setMinimumHeight(widgets.MIN_TARGET)
            remove.setCursor(Qt.CursorShape.PointingHandCursor)
            remove.setAccessibleName(tr("Remove {key}").format(key=capture_win.input_title(entry)))
            remove.clicked.connect(lambda _checked=False, e=entry: self._remove_ignored(e))
            row_layout.addWidget(remove)
            self.ignored_list.addWidget(row)
        text = refused or tr(IGNORED_NOTES["filled" if entries else "empty"])
        self.ignored_note.setText(text)
        widgets.set_role(self.ignored_note, "note-amber" if refused else "note")

    def _record_ignored(self, kind: str, value) -> None:
        if self._config is None:
            return
        entries = list(self._config.ignored_inputs)
        if kind == "key" and value == TRIGGER_VKS.get(self._config.trigger_key):
            self._show_ignored(entries, tr("That key is the shortcut; it always stays with Beamer."))
            return
        entry = ignored.key(value) if kind == "key" else ignored.button(value)
        if entry not in entries:
            entries.append(entry)
        self._set_ignored(entries)

    def _remove_ignored(self, entry: str) -> None:
        if self._config is None:
            return
        self._set_ignored([candidate for candidate in self._config.ignored_inputs if candidate != entry])

    def _set_ignored(self, entries: list) -> None:
        previous = self._config.ignored_inputs
        self._config.ignored_inputs = entries
        if not self._persist():
            # A list the file refuses, past ignored.MAX_ENTRIES, or a disk that would not take it:
            # the running app keeps what is saved, so the list shown is the one the next start uses.
            self._config.ignored_inputs = previous
            self._show_ignored(list(previous), tr("That could not be saved, so the list is unchanged."))
            return
        self.sender.update_config(self._config)
        self._show_ignored(entries)

    def _shortcut_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Shortcut"), trailing=self._same_module_switch("shortcut"))
        module.body.addWidget(self.same_markers["shortcut"])
        key = key_names.shown(TRIGGER_KEYS.get(current.trigger_key, current.trigger_key))
        self.shortcut_tile = widgets.WayTile(tr("Enable the switching key"), ways.shortcut_detail(key, current.shortcut_goes_to))
        self.shortcut_tile.setChecked("shortcut" in current.crossing_methods)
        self.shortcut_tile.toggled.connect(lambda on: self._ways_changed("shortcut", on))
        module.body.addWidget(self.shortcut_tile)
        self.home_chord_recorder = widgets.JumpKeyRecorder(
            self._record_home_chord, on_arm=lambda armed: setattr(self.sender, "jump_recording", armed),
        )
        self.home_chord_recorder.set_value(current.home_chord)
        self.home_chord_module = widgets.Module(tr("Always return home"))
        self.home_chord_module.body.addWidget(self.home_chord_recorder)
        self.home_chord_module.body.addWidget(widgets.label(
            tr("This shortcut always brings keyboard and pointer input back to this computer. Choose a keyboard chord without media keys."),
            "note", wrap=True))
        self.wayland_shortcut_note = widgets.label(
            tr("On Wayland the shortcut only brings input back: the desktop lets input go to another computer only "
            "when the pointer pushes through an edge, and keys listed under Keep keys and mouse buttons on this "
            "computer cannot stay here while input is away."), "note", wrap=True)
        self.wayland_shortcut_note.setVisible(platform_parts.WAYLAND)
        module.body.addWidget(self.wayland_shortcut_note)
        self.home_shortcut_switch = widgets.Switch(tr("Use a shortcut to send input on Wayland"))
        self.home_shortcut_switch.setChecked(current.home_shortcut)
        self.home_shortcut_switch.toggled.connect(self._set_home_shortcut)
        self.home_shortcut_note = widgets.label(
            tr("The default is Super+Shift+B. Your desktop may ask permission and can change the keys."), "note", wrap=True)
        for widget in (self.home_shortcut_switch, self.home_shortcut_note):
            widget.setVisible(platform_parts.WAYLAND)
            module.body.addWidget(widget)
        self.shortcut_target_choice = widgets.Choice(
            (("last", tr("Last computer")), ("next", tr("Next in order")), ("ticked", tr("Next among ticked"))),
            3, current.shortcut_goes_to, on_change=self._set_shortcut_goes_to,
        )
        self.shortcut_target_choice.set_names(tr("Shortcut goes to"))
        self.shortcut_target_row = self._row(widgets.label(tr("Shortcut goes to"), "key"), self.shortcut_target_choice.view)
        self.shortcut_target_note = widgets.label("", "note", wrap=True)
        note_policy = self.shortcut_target_note.sizePolicy()
        note_policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        self.shortcut_target_note.setSizePolicy(note_policy)
        self.trigger_recorder = widgets.InputRecorder(
            key_names.shown(TRIGGER_KEYS.get(current.trigger_key, current.trigger_key)),
            self._record_trigger,
            capture_win.hook_vk,
            keys_only=True,
            name=tr("Shortcut key"),
            hint=tr("Click, then press the key"), recording_hint=tr("Click again to cancel"),
        )
        self.trigger_recorder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.trigger_recorder.key.setFont(theme.mono_font(theme.TYPE["keycap"]))
        self.trigger_recorder.hint.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.trigger_recorder._content.setSpacing(6)
        module.body.addWidget(self.trigger_recorder)
        self.trigger_note = widgets.label("", "note-amber", wrap=True)
        self.trigger_note.setVisible(False)
        module.body.addWidget(self.trigger_note)
        self.trigger_style_choice = widgets.Choice(
            tuple((value, tr(title)) for value, title in TRIGGER_STYLE_CHOICES),
            columns=2, current=current.trigger_style, on_change=self._set_trigger_style
        )
        self.trigger_style_choice.set_names(tr("How you press it"))
        self.trigger_style_row = self._row(widgets.label(tr("How you press it"), "key"), self.trigger_style_choice.view)
        module.body.addWidget(self.trigger_style_row)
        module.body.addWidget(self.shortcut_target_row)
        module.body.addWidget(self.shortcut_target_note)
        self.style_hint = widgets.label("", "note", wrap=True)
        self.double_tap_readout = widgets.Figure(f"{current.double_tap_ms} ms")
        head = widgets.FormRow(widgets.label(tr("Time between taps"), "key"), self.double_tap_readout)
        # The Mac's range: the store takes 50 to 2000 ms, but only about 150 to 600 is useful.
        self.double_tap_slider = widgets.Ruler(tr("Time between taps"), 1000, minimum=50,
                                              ticks=(50, 150, 300, 600, 1000), scale="sqrt")
        self.double_tap_slider.setValue(current.double_tap_ms)
        self.double_tap_slider.valueChanged.connect(self._double_tap_changed)
        self.double_tap_row = self._row(head, self.double_tap_slider)
        module.body.addWidget(self.double_tap_row)
        module.body.addWidget(self.style_hint)
        self.double_tap_row.setVisible(current.trigger_style != "hold")
        self._update_style_hint(current.trigger_style)
        return module

    def _record_trigger(self, kind: str, value) -> None:
        """Any key that types nothing, as on the Mac: a modifier, a function key, a navigation
        key. A key that types a character would stop typing it, so it is refused, and said so."""
        name = None
        if kind == "key" and value not in UNRECORDABLE_TRIGGER_VKS:
            name = next((n for n, vk in TRIGGER_VKS.items() if vk == value), None)
        if name is None:
            self.trigger_note.setText(
                tr("That key cannot be the shortcut. Choose a modifier such as Right Ctrl, a function "
                "key, or a key like Insert or Scroll Lock.")
            )
            self.trigger_note.setVisible(True)
            return
        if self._config is None:
            return
        try:
            ways.check_trigger_key({"peers": self.book.peers()}, name)
        except ValueError as exc:
            self._show_trigger_conflict(str(exc))
            return
        self._show_trigger_conflict("")
        self.trigger_recorder.set_title(key_names.shown(TRIGGER_KEYS[name]))
        self._config.trigger_key = name
        self._persist()
        self._configure_trigger(self._config)
        self._reflect_ways()
        if ignored.key(value) in self._config.ignored_inputs:
            # The shortcut always stays with Beamer, so it cannot also be on the stays-here list.
            self._set_ignored([entry for entry in self._config.ignored_inputs if entry != ignored.key(value)])

    def _show_trigger_conflict(self, note) -> None:
        self._trigger_conflict = note
        self.trigger_note.setText(note)
        self.trigger_note.setVisible(bool(note))

    @_crossing_refresh
    def _set_trigger_style(self, value: str) -> None:
        if self._config is None:
            return
        self._config.trigger_style = value
        self._persist()
        self._configure_trigger(self._config)
        motion.set_shown(self.double_tap_row, value != "hold", fade=False)
        self._update_style_hint(value)
        self._reflect_ways()

    def _update_style_hint(self, style: str) -> None:
        text = tr(
            "Input is on another computer for as long as the key is held. If you jump while holding the shortcut, releasing it brings input home."
            if style == "hold"
            else "Tap twice to switch; tap twice again to come back."
        )
        if text != self.style_hint.text():
            self.style_hint.setText(text)

    def _double_tap_changed(self, value: int) -> None:
        self.double_tap_readout.setText(tr("{value} ms").format(value=value))
        if self._config is None:
            return
        self._config.double_tap_ms = int(value)
        self._configure_trigger(self._config)
        self._debounce_save()

    # -- Design -------------------------------------------------------------------------------

    def _design_page(self, layout, current: Config) -> None:
        on_screen = self._on_screen_module(current)
        self.on_screen_module = on_screen
        self.look_module = self._edge_look_module(current)
        layout.addWidget(self.look_module)
        self.appearance_module = self._appearance_module(current)
        self._app_modules.append(self.appearance_module)
        follow = widgets.Module(tr("Match design with"))
        self.design_follow_module = follow
        self.design_follow_choice = QComboBox()
        self.design_follow_choice.setMaximumWidth(320)
        self.design_follow_choice.currentIndexChanged.connect(self._design_follow_chosen)
        follow.body.addWidget(self._row(widgets.label(tr("Computer"), "key"), self.design_follow_choice))
        self.design_follow_note = widgets.label(tr("None: this PC keeps its own Design."), "note", wrap=True)
        follow.body.addWidget(self.design_follow_note)
        self._refresh_design_follow()
        self._reflect_look()

    def _open_design_library(self) -> None:
        from core import design_presets
        from design_library import Flow, LibraryDialog

        def commit(values):
            previous = copy.deepcopy(self._config)
            same_seen, design_seen = self._same_seen, self._design_seen
            settings_sync.apply_pc(self._config, {key: values[key] for key in
                design_presets.SETTING_KEYS})
            if not self._persist():
                self._config = previous
                self._same_seen, self._design_seen = same_seen, design_seen
                self._reflect_config(previous)
                return False
            self._reflect_config(self._config)
            self._hide_crossing()
            return True

        available = not self._effects_failed and (not platform_parts.WAYLAND or xwayland_effects_available())
        capability = (tr("Design effects work on this computer. Animation and reduced-motion settings still apply.")
                      if available else tr("This computer cannot show design effects. You can still save and import designs."))
        try:
            if not hasattr(self, "_design_library_flow"):
                self._design_library_flow = Flow(self.config_path.with_name("designs"),
                    lambda: settings_sync.pc_values(self._config), commit,
                    lambda: bool(self._config.design_follow_peer) and not settings_sync.group_on(self._config, "design"),
                    app_config.palette_colours)
            with widgets.transient(LibraryDialog(self, self._design_library_flow, capability)) as dialog:
                dialog.exec()
        except (OSError, ValueError) as error:
            self._on_alert(tr("Saved designs"), tr(str(error)))

    def _appearance_module(self, current: Config) -> QWidget:
        """The settings window's own palette. Last on the page, and never hidden with the
        crossing animations above it: it is chosen once, not part of what they show."""
        module = widgets.Module(tr("Appearance"))
        module.body.addWidget(self._own_note())
        self.appearance_choice = widgets.Choice(
            (("system", tr("System")), ("light", trc("appearance", "Light")), ("dark", tr("Dark"))), 3, current.appearance,
            on_change=self._appearance_chosen,
        )
        self.appearance_choice.set_width(252)
        module.body.addWidget(self._row(widgets.label(tr("This window"), "key"), self.appearance_choice.view))
        if sys.platform.startswith("linux"):
            appearance_note = tr("System follows your Linux desktop's light or dark setting.")
        else:
            appearance_note = tr("System follows Windows' light or dark setting.")
        module.body.addWidget(widgets.label(appearance_note, "note", wrap=True))
        return module

    def _appearance_chosen(self, choice: str) -> None:
        # Applies the moment it is chosen, not after _debounce_save's pause: the choice is the change.
        self._apply_appearance(choice)
        self.appearance_choice.set_value(choice)
        if hasattr(self, "design_appearance_choice"):
            self.design_appearance_choice.set_value(choice)
        if self._config is None:
            return
        self._config.appearance = choice
        self._persist()

    def _font_roots(self) -> tuple[QWidget, ...]:
        zoom_content = getattr(self, "_zoom_content", None)
        if zoom_content is not None and zoom_content.parentWidget() is None:
            return (self, zoom_content)
        return (self,)

    def _apply_ui_text(self, font_choice: Optional[str] = None, text_size: Optional[str] = None) -> bool:
        """Show the interface font and text size given, or keep the one left out."""
        if ((font_choice is None or ui_font.normalise(font_choice) == theme.ui_font_choice())
                and (text_size is None or ui_text_size.active(text_size) == theme.ui_text_size_choice())):
            return False
        changed = theme.apply_ui_text(font_choice, text_size)
        if changed:
            self._apply_theme()
            # The profile card's shortcut line names the mono face inside its rich text, so it
            # kept the old keycap face until a fresh start built it again (windows-82).
            if hasattr(self, "profile_shortcut"):
                self._reflect_profiles(self._profile_settings())
        return changed

    @staticmethod
    def _show_text_choice(control, value) -> None:
        """Select `value` in a font or text size menu without choosing it again."""
        if control is None:
            return
        index = control.findData(value)
        if index >= 0 and control.currentIndex() != index:
            with QSignalBlocker(control):
                control.setCurrentIndex(index)

    def _ui_font_chosen(self, choice: str) -> None:
        mode = ui_font.normalise(choice)
        self._apply_ui_text(font_choice=mode)
        self._show_text_choice(getattr(self, "ui_font_choice", None), mode)
        if self._config is None:
            return
        self._config.ui_font = mode
        self._persist()

    def _ui_text_size_chosen(self, choice: str) -> None:
        size = ui_text_size.normalise(choice)
        self._apply_ui_text(text_size=size)
        self._show_text_choice(getattr(self, "ui_text_size_choice", None), size)
        if self._config is None:
            return
        self._config.ui_text_size = size
        self._persist()

    def _on_screen_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("On screen"))
        self.glow_toggle = widgets.Switch(tr("Animate crossings on this PC"))
        self.glow_toggle.setFont(theme.font(theme.TYPE["body"]))
        self.glow_toggle.setChecked(current.edge_glow)
        self.glow_toggle.toggled.connect(self._apply_look)
        module.body.addWidget(self.glow_toggle)
        module.body.addWidget(self._own_note())
        module.body.addWidget(
            widgets.label(
                tr("Turns crossing and landing animations on or off on this screen. Saved style choices stay in place."),
                "note",
                wrap=True,
            )
        )
        self.landing_toggle = widgets.Switch(tr("Show an animation at shortcut arrivals"))
        self.landing_toggle.setFont(theme.font(theme.TYPE["body"]))
        widgets.prepare_dim(self.landing_toggle)  # set_dimmed later runs in click slots
        self.landing_toggle.setChecked(current.shortcut_arrival)
        self.landing_toggle.toggled.connect(self._apply_look)
        # The landing plays through the same animations, so it goes with them when they are off.
        self.landing_row = self._row(
            self.landing_toggle,
            widgets.label(
                tr("For shortcut, menu and jump arrivals; requires Animate crossings on this screen."),
                "note",
                wrap=True,
            ),
        )
        self.landing_row.layout().setSpacing(12)
        module.body.addWidget(self.landing_row)
        self.landing_toggle.setToolTip(tr("Jump arrivals use this screen's landing animation too."))
        return module

    def _edge_look_module(self, current: Config) -> QWidget:
        module = widgets.Module(tr("Style"))
        colours = app_config.palette_colours(current.glow_colour)
        self.style_preview_hint = widgets.label(tr("Hover to preview"), "preview-hint", wrap=True)
        # Scope is local browsing state; each scope retains its own saved choice.
        self._design_scope = "crossing"
        # Notch is an audition only: it never adds a crossing region on this PC.
        self.effect_method_choice = _DesignMenuChoice(
            (("edge", tr("Edge")), ("corner", tr("Corner")), ("notch", tr("Notch"))),
            "edge", tr("Preview at"), self._place_picked,
        )
        self.effect_method_choice.view.setToolTip(tr(
            "Shows the animation at an edge, corner or notch. Use Crossing to change where you actually cross."))
        self._place_chosen = False
        self.place_note = widgets.label("", "small", wrap=True)
        self.current_design = widgets.label("", "key", wrap=True)
        module.body.addWidget(self.current_design)
        self.design_picker = QWidget()
        self.design_picker.setProperty("vernier", "plain")
        design_body = QVBoxLayout(self.design_picker)
        design_body.setContentsMargins(0, 0, 0, 0)
        design_body.setSpacing(12)
        design_body.addWidget(self._follow_banner())
        self.design_scope = widgets.label("", "key")
        design_body.addWidget(self.design_scope)
        self.effect_browser = QWidget()
        self.effect_browser.setProperty("vernier", "plain")
        browser = QVBoxLayout(self.effect_browser)
        browser.setContentsMargins(0, 0, 0, 0)
        browser.setSpacing(16)
        library = QWidget()
        library.setProperty("vernier", "plain")
        self.effect_library_column = library
        library.setMinimumWidth(240)
        library_body = QVBoxLayout(library)
        library_body.setContentsMargins(0, 0, 0, 0)
        library_body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._auditioned_effect = None
        translated = lambda groups: [(tr(title), [(key, tr(name), tr(detail)) for key, name, detail in items])
                                     for title, items in groups]
        def specimen(key):
            return LibraryPreview(key, colours, specimen=True)
        from core import design_browser
        browser_settings = self._profile_settings()
        self.glow_style_choice = EffectLibrary(translated(pages_win.style_groups()), current.glow_style,
                                              on_change=lambda: self._shuffle_favourites([]), on_audition=self._audition_effect,
                                              preview_factory=specimen,
                                              browser_state={**design_browser.read(browser_settings, "crossing"), "expanded": False},
                                              favourites=current.style_favourites["crossing"],
                                              on_favourites_change=lambda ids: self._save_style_favourites("crossing", ids),
                                              on_browser_change=lambda state: self._save_design_browser("crossing", state),
                                              on_shuffle=self._shuffle_favourites,
                                              all_styles_label=tr("All {count} styles").format(
                                                  count=sum(len(styles) for _name, styles in translated(pages_win.style_groups()))),
                                              featured_recent=("circuit_run", "shadow_handoff"), compact_cards=True)
        self.switch_style_choice = EffectLibrary(translated(pages_win.switch_groups()), current.shortcut_arrival_style,
                                                on_change=self._apply_look, on_audition=self._audition_effect,
                                                preview_factory=specimen,
                                                browser_state={**design_browser.read(browser_settings, "switch"), "expanded": False},
                                                favourites=current.style_favourites["switch"],
                                                on_favourites_change=lambda ids: self._save_style_favourites("switch", ids),
                                                on_browser_change=lambda state: self._save_design_browser("switch", state),
                                                all_styles_label=tr("All {count} styles").format(
                                                    count=sum(len(styles) for _name, styles in translated(pages_win.switch_groups()))),
                                                featured_recent=("home_fold", "key_imprint"), compact_cards=True)
        self.switch_style_choice.view.setToolTip(tr("For shortcut, menu and jump arrivals. Same as crossing uses this screen's crossing style."))
        library_body.addWidget(self.glow_style_choice.view)
        library_body.addWidget(self.switch_style_choice.view)
        for choice in (self.glow_style_choice, self.switch_style_choice):
            choice.list.setMaximumHeight(16777215)
        browser.addWidget(library, 1)
        self.effect_inspector = QWidget()
        self.effect_inspector.setParent(self.effect_browser)
        self.effect_inspector.setProperty("vernier", "plain")
        self.effect_inspector.setMinimumWidth(0)
        inspector = QVBoxLayout(self.effect_inspector)
        inspector.setContentsMargins(0, 0, 0, 0)
        inspector.setSpacing(10)
        inspector.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.effect_inspector.hide()
        self.effect_preview = LibraryPreview(current.glow_style, colours)
        self.effect_preview.setAccessibleName(tr("Effect preview"))
        self.shake_animation_row = self.shake_animation_choice.view
        self.shake_animation_row.hide()
        self.shake_preview = ShakeStill(current.shake_animation)
        self.shake_preview.setAccessibleName(tr("Shake animation preview"))
        self.shake_preview.hide()
        preview_frame = DesignPreviewFrame(self.effect_preview, self.shake_preview)
        preview_frame.setProperty("vernier", "plain")
        preview_layout = QVBoxLayout(preview_frame)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(self.style_preview_hint)
        preview_layout.addWidget(self.effect_preview)
        preview_layout.addWidget(self.shake_preview)
        self.preview_frame = preview_frame
        self.tile_hover.track(preview_frame, self.effect_preview)
        self.replay_preview = widgets.ActionButton(tr("Replay preview"))
        self.replay_preview.clicked.connect(self._replay_effect_preview)
        self.effect_name = widgets.label("", "key")
        self.effect_name.setWordWrap(True)
        self.effect_note = widgets.label("", "note", wrap=True)
        inspector.addWidget(self.effect_name)
        inspector.addWidget(self.effect_note)
        self.effect_controls = QWidget()
        controls_body = QVBoxLayout(self.effect_controls)
        controls_body.setContentsMargins(0, 0, 0, 0)
        controls_body.setSpacing(10)
        controls_scroll = QScrollArea()
        controls_scroll.setAccessibleName(tr("Effect controls"))
        controls_scroll.setWidgetResizable(True)
        controls_scroll.setFrameShape(QFrame.Shape.NoFrame)
        controls_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        controls_scroll.setWidget(self.effect_controls)
        inspector.addWidget(controls_scroll, 1)
        inspector = controls_body
        self.preview_at_row = self._design_menu_row(tr("Preview at"), self.effect_method_choice)
        inspector.addWidget(self.place_note)
        design_body.addWidget(self.effect_browser, 1)
        module.body.addWidget(self.design_picker, 1)
        tuning_body = controls_body
        # Playback settings remain shared by both scopes.
        self.length_choice = _DesignChoiceSlider(
            "length", 25, 250, 5, 100, (0.5, 1.0, 2.0), effects.LENGTHS)
        self.size_choice = _DesignChoiceSlider(
            "size", round(effects.MIN_EFFECT_SIZE_FRACTION * 1000),
            round(effects.MAX_EFFECT_SIZE_FRACTION * 1000), 1, 1000,
            (0.03, 0.045, 0.06), effects.SIZES)
        self.frame_rate_choice = _DesignMenuChoice(
            tuple((value, tr(name)) for value, name, _divisor in effects.FRAME_RATES),
            current.frame_rate, tr("Animation frame rate"), self._apply_look)
        self.length_readout = design_readout()
        self.size_readout = design_readout()
        for title, control, readout, description in (
                (N_("Animation duration"), self.length_choice, self.length_readout, N_("Changes how long the effect plays. 100% uses the style’s usual duration.")),
                (N_("Animation depth"), self.size_choice, self.size_readout,
                 N_("Sets how far the artwork extends inward, as a percentage of the shorter screen edge."))):
            title, description = tr(title), tr(description)
            section = QWidget()
            section.setProperty("vernier", "plain")
            controls = QHBoxLayout(section)
            controls.setContentsMargins(0, 0, 0, 0)
            controls.setSpacing(10)
            caption = widgets.label(title, "key", wrap=True)
            caption.setFixedWidth(tokens.DESIGN_EDITOR_LABEL_WIDTH)
            controls.addWidget(caption)
            controls.addWidget(control.view, 1, Qt.AlignmentFlag.AlignVCenter)
            controls.addWidget(readout, 0, Qt.AlignmentFlag.AlignVCenter)
            control.view.setMaximumWidth(16777215)
            control.view.setAccessibleName(title)
            control.view.setToolTip(description)
            setattr(self, "length_module" if control is self.length_choice else "size_module", section)
            tuning_body.addWidget(section)
        self.length_choice.slider.valueChanged.connect(self._apply_look)
        self.size_choice.slider.valueChanged.connect(self._apply_look)
        self.length_choice.slider.sliderReleased.connect(self._apply_look)
        self.size_choice.slider.sliderReleased.connect(self._apply_look)
        self.colour_module = QWidget()
        self.colour_module.setProperty("vernier", "plain")
        self.colour_module.body = QVBoxLayout(self.colour_module)
        self.colour_module.body.setSpacing(10)
        self.colour_title = widgets.label(tr("Colour"), "key")
        self.colour_module.body.addWidget(self.colour_title)
        self.colour_note = widgets.label(tr("For the crossing and the shortcut alike"), "small", wrap=True)
        self.colour_module.body.addWidget(self.colour_note)
        self.colour_unlock_button = widgets.ActionButton(tr("Switch to {style} to edit its colours").format(
                        style=tr("Glow")))
        self.colour_unlock_button.clicked.connect(self._unlock_colour)
        self.colour_module.body.addWidget(self.colour_unlock_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.shortcut_colour_match = widgets.Switch(tr("Use Crossing colour"))
        self.shortcut_colour_match.setChecked(current.shortcut_colour == "match")
        self.shortcut_colour_match.toggled.connect(self._shortcut_colour_match_changed)
        self.colour_module.body.addWidget(self.shortcut_colour_match)
        self._colour_values = {"crossing": current.glow_colour,
                               "switch": current.glow_colour if current.shortcut_colour == "match" else current.shortcut_colour}
        self._colour_editor_scope = "crossing"
        self._colour_modes = {scope: "packs" for scope in ("crossing", "switch")}
        self._custom_colour_draft = None
        self.glow_colour_choice = PaletteChoice(
            [(tr(title), [(value, tr(name)) for value, name in items])
             for title, items in pages_win.colour_groups()],
            current.glow_colour,
            on_change=self._preset_colour_chosen,
            on_custom=self._open_custom_colour,
            on_packs=self._close_custom_colour,
        )
        self.colour_module.body.addWidget(self.glow_colour_choice.view)
        self._colour_modes = {scope: "custom" if custom_colours.valid(value) and value not in self.glow_colour_choice.values else "packs"
                              for scope, value in self._colour_values.items()}
        tuning_body.addWidget(self.colour_module)
        self._custom_colour_spec = None
        self._build_custom_colour_editor()
        self.surprise_module = self._surprise_module(current)
        if custom_colours.valid(current.glow_colour):
            self._reflect_custom_colour(current.glow_colour)
        else:
            self._update_custom_colour_preview(app_config.palette_colours(current.glow_colour)[0])
        self.custom_colour_editor.setVisible(custom_colours.valid(current.glow_colour))
        self._look = None
        self.effect_browser.installEventFilter(self)
        return module

    def _save_style_favourites(self, scope, ids):
        self._config.style_favourites = {**self._config.style_favourites, scope: ids}
        self._persist()

    def _save_design_browser(self, scope, state):
        from core import design_browser
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                saved = settings.get(design_browser.SETTING, {})
                saved = dict(saved) if isinstance(saved, dict) else {}
                saved[scope] = state
                settings[design_browser.SETTING] = saved
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("Could not save design catalogue preferences")

    def _open_design_picker(self):
        self._select_page("design")
        self._page_ledgers["design"].select("animation-styles")
        choice = self.switch_style_choice if self._design_scope == "switch" else self.glow_style_choice
        choice.disclosure.setChecked(True)
        choice.search.setFocus()

    @staticmethod
    def _design_menu_row(title, choice):
        row = QWidget()
        row.setProperty("vernier", "plain")
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(10)
        caption = widgets.label(title, "key", wrap=True)
        caption.setFixedWidth(tokens.DESIGN_EDITOR_LABEL_WIDTH)
        line.addWidget(caption)
        line.addWidget(widgets.detach_widget(choice.view), 0, Qt.AlignmentFlag.AlignLeft)
        line.addStretch()
        return row

    def _surprise_module(self, current: Config) -> QWidget:
        self._playlist_shuffle_styles = (list(current.surprise_styles)
                                        if current.surprise_style_pool == "selected" else None)
        section = QWidget()
        section.setProperty("vernier", "plain")
        body = QVBoxLayout(section)
        body.setContentsMargins(0, 8, 0, 0)
        body.setSpacing(8)
        heading = widgets.label(tr("Shuffle styles"), "key")
        body.addWidget(widgets.with_alpha(heading, "design-surprise"))
        self.shuffle_styles_toggle = widgets.Switch(tr("Shuffle crossing animations"))
        self.shuffle_styles_toggle.setChecked(any((current.surprise_style, current.surprise_colour,
                                                   current.surprise_size, current.surprise_length)))
        self.shuffle_styles_toggle.toggled.connect(self._shuffle_styles_changed)
        body.addWidget(self.shuffle_styles_toggle)
        return section

    def _shuffle_styles_changed(self, *_ignored):
        self._playlist_shuffle_styles = None
        self._apply_look()

    def _shuffle_favourites(self, styles):
        if not self.glow_style_choice._enabled:
            return
        if styles == []:
            self._playlist_shuffle_styles = None
            blocked = self.shuffle_styles_toggle.blockSignals(True)
            self.shuffle_styles_toggle.setChecked(False)
            self.shuffle_styles_toggle.blockSignals(blocked)
        else:
            self._playlist_shuffle_styles = None if styles is None else list(styles)
            for toggle in (self.shuffle_styles_toggle, self.glow_toggle):
                blocked = toggle.blockSignals(True)
                toggle.setChecked(True)
                toggle.blockSignals(blocked)
        self._apply_look()

    def _build_custom_colour_editor(self) -> None:
        """Custom colour, laid out around a large live preview. Like the rest of Design, a valid
        colour applies as you make it; Undo colour changes goes back to the colour you started from."""
        from colour_choice import AngleDial, ColourBand, FittedSpinBox, GradientShapeRow, StopSwatch
        self._custom_colour_loading = True
        self._custom_colour_picking = False
        self._custom_colour_baseline = None
        self._custom_colour_timer = QTimer(self)
        self._custom_colour_timer.setSingleShot(True)
        self._custom_colour_timer.setInterval(350)
        self._custom_colour_timer.timeout.connect(self._commit_custom_colour)
        editor = QWidget()
        editor.setProperty("vernier", "plain")
        self.custom_colour_editor = editor
        widgets.prepare_dim(self.custom_colour_editor)  # set_dimmed later runs in click slots
        editor_body = QVBoxLayout(editor)
        editor_body.setContentsMargins(0, 0, 0, 0)
        editor_body.setSpacing(10)
        self.custom_colour_mode = widgets.Choice(
            (("solid", tr("Solid colour")), ("gradient", tr("Gradient"))), 2, "solid",
            on_change=self._custom_colour_mode_changed,
        )
        self.custom_colour_mode.set_names(tr("Custom colour mode"))
        editor_body.addWidget(self.custom_colour_mode.view)

        self.custom_colour_preview = ColourBand()
        editor_body.addWidget(self.custom_colour_preview)

        # Stop count and angle sit directly under the preview they shape.
        self.custom_colour_count = FittedSpinBox()
        self.custom_colour_count.setRange(2, 8)
        self.custom_colour_count.setValue(2)
        self.custom_colour_count.setAccessibleName(tr("Gradient stop count"))
        if self.custom_colour_count.lineEdit() is not None:
            self.custom_colour_count.lineEdit().setAccessibleName(tr("Gradient stop count"))
        self.custom_colour_count.valueChanged.connect(self._custom_colour_count_changed)
        self.custom_colour_angle = FittedSpinBox()
        self.custom_colour_angle.setRange(0, 359)
        self.custom_colour_angle.setWrapping(True)
        self.custom_colour_angle.setSingleStep(5)
        self.custom_colour_angle.setSuffix("°")
        self.custom_colour_angle.setAccessibleName(tr("Gradient angle in degrees"))
        if self.custom_colour_angle.lineEdit() is not None:
            self.custom_colour_angle.lineEdit().setAccessibleName(tr("Gradient angle in degrees"))
        self.custom_colour_angle.valueChanged.connect(self._custom_colour_draft_changed)
        self.custom_colour_dial = AngleDial(self.custom_colour_angle)
        count_label = widgets.label(tr("Stops"), "key")
        count_label.setBuddy(self.custom_colour_count)
        angle_label = widgets.label(tr("Angle"), "key")
        angle_label.setBuddy(self.custom_colour_angle)
        self.custom_colour_count_row = QWidget()
        self.custom_colour_count_row.setProperty("vernier", "plain")
        count_layout = QHBoxLayout(self.custom_colour_count_row)
        count_layout.setContentsMargins(0, 0, 0, 0)
        count_layout.setSpacing(8)
        count_layout.addWidget(count_label)
        count_layout.addWidget(self.custom_colour_count)
        self.custom_colour_angle_row = QWidget()
        self.custom_colour_angle_row.setProperty("vernier", "plain")
        angle_layout = QHBoxLayout(self.custom_colour_angle_row)
        angle_layout.setContentsMargins(0, 0, 0, 0)
        angle_layout.setSpacing(8)
        angle_layout.addWidget(angle_label)
        angle_layout.addWidget(self.custom_colour_dial)
        angle_layout.addWidget(self.custom_colour_angle)
        shape = GradientShapeRow(self.custom_colour_count_row, self.custom_colour_angle_row)
        self.custom_colour_shape_row = shape
        editor_body.addWidget(shape)

        self.custom_colour_stops = []
        self.custom_colour_stop_rows = []
        self.custom_colour_stop_labels = []
        self.custom_colour_samples = []
        stop_grid = QGridLayout()
        stop_grid.setContentsMargins(0, 0, 0, 0)
        stop_grid.setHorizontalSpacing(12)
        stop_grid.setVerticalSpacing(6)
        for index in range(8):
            row = QWidget()
            row.setProperty("vernier", "plain")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            caption = widgets.label(tr("Stop {number}").format(number=index + 1), "key")
            caption.setMinimumWidth(64)
            sample = StopSwatch(lambda _checked=False, number=index: self._pick_custom_colour(number))
            entry = QLineEdit()
            entry.setProperty("vernier", "code")
            entry.setFont(theme.mono_font(theme.TYPE["field_mono"]))
            entry.setPlaceholderText(tr("#rrggbb"))
            entry.setToolTip(tr("Hex #RRGGBB or RGB 0, 128, 255"))
            entry.setAccessibleName(tr("Stop {number} hex colour").format(number=index + 1))
            entry.setMinimumWidth(0)
            entry.setMaximumWidth(160)
            entry.textChanged.connect(self._custom_colour_draft_changed)
            entry.returnPressed.connect(self._commit_custom_colour)
            caption.setBuddy(entry)
            row_layout.addWidget(caption)
            row_layout.addWidget(sample)
            row_layout.addWidget(entry, 1)
            row_layout.addStretch(1)
            stop_grid.addWidget(row, index, 0)
            self.custom_colour_stops.append(entry)
            self.custom_colour_stop_rows.append(row)
            self.custom_colour_stop_labels.append(caption)
            self.custom_colour_samples.append(sample)
        editor_body.addLayout(stop_grid)
        self.custom_colour_first_stop_preview = self.custom_colour_samples[0]

        self.custom_colour_error = widgets.label("", "note-fault", wrap=True)
        self.custom_colour_error.setAccessibleName(tr("Custom colour validation"))
        self.custom_colour_error.hide()
        editor_body.addWidget(self.custom_colour_error)
        editor_body.addWidget(widgets.label(
            tr("Click a swatch to pick a colour, or type hex #RRGGBB or RGB 0, 128, 255. Changes apply as you make them."),
            "small", wrap=True))
        self.custom_colour_revert = widgets.ActionButton(tr("Undo colour changes"))
        self.custom_colour_revert.setAccessibleName(tr("Undo colour changes"))
        self.custom_colour_revert.setToolTip(tr("Go back to the colour you had before these changes"))
        self.custom_colour_revert.clicked.connect(self._revert_custom_colour)
        self.custom_colour_revert.setEnabled(False)
        editor_body.addWidget(self.custom_colour_revert, 0, Qt.AlignmentFlag.AlignLeft)
        self.colour_module.body.addWidget(editor)
        self.custom_colour_stops[0].setText(app_config.palette_colours("signal")[0])
        self._custom_colour_mode_changed("solid")
        self._custom_colour_loading = False

    def _custom_colour_mode_changed(self, mode: str) -> None:
        gradient = mode == "gradient"
        self.custom_colour_stop_labels[0].setText(tr("Stop {number}").format(number=1) if gradient else tr("Colour"))
        self.custom_colour_stops[0].setAccessibleName(tr("Stop {number} hex colour").format(number=1) if gradient else tr("Hex colour"))
        self.custom_colour_shape_row.setVisible(gradient)
        self.custom_colour_count_row.setVisible(gradient)
        self.custom_colour_angle_row.setVisible(gradient)
        if gradient:
            self._fill_new_custom_stops()
        self._custom_colour_draft_changed()

    def _custom_colour_count_changed(self, *_ignored) -> None:
        self._fill_new_custom_stops()
        self._custom_colour_draft_changed()

    def _fill_new_custom_stops(self) -> None:
        """A stop the count reveals starts as its neighbour, so the gradient stays valid."""
        for previous, entry in zip(self.custom_colour_stops, self.custom_colour_stops[1:self.custom_colour_count.value()]):
            if not entry.text().strip():
                with QSignalBlocker(entry):
                    entry.setText(previous.text())

    def _custom_colour_stop_count(self) -> int:
        return self.custom_colour_count.value() if self.custom_colour_mode.value == "gradient" else 1

    def _custom_colour_draft_changed(self, *_ignored) -> None:
        count = self._custom_colour_stop_count()
        for index, row in enumerate(self.custom_colour_stop_rows):
            row.setVisible(index < count)
        for index, (sample, entry) in enumerate(zip(self.custom_colour_samples, self.custom_colour_stops)):
            stop = entry.text().strip() or tr("empty")
            name = (tr("Pick colour") if count == 1 else
                    tr("Pick colour for stop {number}").format(number=index + 1))
            sample.setAccessibleName(name)
            sample.setAccessibleDescription(tr("Current colour {colour}").format(colour=stop))
        self._update_custom_colour_preview()
        if self._custom_colour_loading or self._custom_colour_picking:
            return
        if self.custom_colour_editor.isEnabled() and self.glow_colour_choice._mode == "custom":
            self._custom_colour_timer.start()

    def _update_custom_colour_preview(self, fallback: str | None = None) -> None:
        for entry, sample in zip(self.custom_colour_stops, self.custom_colour_samples):
            try:
                sample.set_colour(custom_colours.input_colour(entry.text()))
            except ValueError:
                sample.set_colour(None)
        count = self._custom_colour_stop_count()
        stops = [entry.text().strip() for entry in self.custom_colour_stops[:count]]
        self._custom_colour_draft = None
        try:
            custom = custom_colours.parse(custom_colours.make(
                [custom_colours.input_colour(stop) for stop in stops],
                self.custom_colour_angle.value() if self.custom_colour_mode.value == "gradient" else 0))
            self._custom_colour_draft = custom_colours.make(custom["stops"], custom["angle"])
        except (TypeError, ValueError):
            first = stops[0] if stops and stops[0] else fallback
            if first is None:
                return
            try:
                custom = custom_colours.parse(custom_colours.make([custom_colours.input_colour(first)]))
            except (TypeError, ValueError):
                return
        self.custom_colour_preview.set_colour(custom["stops"], custom["angle"])
        if self._custom_colour_draft and self.glow_colour_choice._mode == "custom" and self.custom_colour_editor.isEnabled():
            colours = app_config.palette_colours(self._custom_colour_draft)
            if colours != self.effect_preview.palette:
                self.effect_preview.set_palette(colours)
                if self._page == "design":
                    self._replay_effect_preview()

    def _pick_custom_colour(self, index: int) -> None:
        """Open the colour picker from a stop's swatch. The hex field and preview follow the picker
        live; OK applies the colour, Cancel puts the stop back."""
        from colour_choice import pick_colour
        if not self.custom_colour_editor.isEnabled():
            return
        entry = self.custom_colour_stops[index]
        before = entry.text()
        try:
            initial = custom_colours.input_colour(before)
        except ValueError:
            initial = "#ffffff"
        count = self._custom_colour_stop_count()
        title = tr("Pick a colour") if count == 1 else tr("Pick a colour for stop {number}").format(number=index + 1)
        self._custom_colour_timer.stop()
        self._custom_colour_picking = True
        try:
            chosen = pick_colour(self, initial, title, entry.setText)
        finally:
            self._custom_colour_picking = False
        entry.setText(chosen if chosen else before)
        if chosen:
            self._commit_custom_colour()
        else:
            self._custom_colour_timer.stop()
        self.custom_colour_samples[index].setFocus(Qt.FocusReason.OtherFocusReason)

    def _commit_custom_colour(self) -> None:
        """Apply the draft as it stands: a valid colour saves, an incomplete one explains why not."""
        self._custom_colour_timer.stop()
        if not self.custom_colour_editor.isEnabled() or self.glow_colour_choice._mode != "custom":
            return
        self._apply_custom_colour(focus=False)

    def _revert_custom_colour(self, *_ignored) -> None:
        baseline = self._custom_colour_baseline
        self._custom_colour_timer.stop()
        if baseline is None or not self.custom_colour_editor.isEnabled():
            return
        if custom_colours.valid(baseline) and baseline not in self.glow_colour_choice.values:
            self._reflect_custom_colour(baseline)
            self._apply_custom_colour(focus=False)
            self.custom_colour_stops[0].setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.glow_colour_choice.set_mode("packs")
            self._preset_colour_chosen(baseline)
            self.glow_colour_choice.mode._buttons["packs"].setFocus(Qt.FocusReason.OtherFocusReason)
        self._custom_colour_baseline = baseline
        self._update_custom_colour_revert()

    def _update_custom_colour_revert(self) -> None:
        scope = "switch" if self._design_scope == "switch" else "crossing"
        baseline = self._custom_colour_baseline
        self.custom_colour_revert.setEnabled(baseline is not None and self._colour_values.get(scope) != baseline)

    def _reflect_custom_colour(self, value: str) -> None:
        self._custom_colour_timer.stop()
        self._custom_colour_loading = True
        try:
            self._load_custom_colour(value)
        finally:
            self._custom_colour_loading = False
        self._custom_colour_baseline = value
        self._update_custom_colour_revert()

    def _load_custom_colour(self, value: str) -> None:
        parsed = custom_colours.parse(value)
        if parsed is None:
            self._custom_colour_spec = None
            self.glow_colour_choice.set_value(value)
            self.custom_colour_editor.setVisible(self.glow_colour_choice._mode == "custom")
            stops = list(app_config.palette_colours(value))
            self.custom_colour_mode.set_value("solid" if len(stops) == 1 else "gradient")
            if len(stops) > 1:
                self.custom_colour_count.setValue(len(stops))
            for index, entry in enumerate(self.custom_colour_stops):
                entry.setText(stops[index] if index < len(stops) else "")
            self.custom_colour_angle.setValue(0)
            self._custom_colour_mode_changed(self.custom_colour_mode.value)
            return
        stops, angle = parsed["stops"], parsed["angle"]
        self._custom_colour_spec = value
        self.glow_colour_choice.set_value(value)
        self.custom_colour_editor.setVisible(self.glow_colour_choice._mode == "custom")
        self.custom_colour_mode.set_value("solid" if len(stops) == 1 else "gradient")
        if len(stops) > 1:
            self.custom_colour_count.setValue(len(stops))
        for index, entry in enumerate(self.custom_colour_stops):
            entry.setText(stops[index] if index < len(stops) else "")
        self.custom_colour_angle.setValue(angle)
        self.custom_colour_error.clear()
        self.custom_colour_error.hide()
        self._custom_colour_mode_changed(self.custom_colour_mode.value)

    def _preset_colour_chosen(self, value: str) -> None:
        scope = "switch" if self._design_scope == "switch" else "crossing"
        self._colour_values[scope] = value
        self._colour_modes[scope] = "packs"
        self.glow_colour_choice._mode = "packs"
        self._custom_colour_draft = None
        self._reflect_custom_colour(value)
        self._apply_look()

    def _open_custom_colour(self) -> None:
        scope = "switch" if self._design_scope == "switch" else "crossing"
        self._colour_modes[scope] = "custom"
        self.glow_colour_choice._mode = "custom"
        self.glow_colour_choice.set_value(self.glow_colour_choice.value)
        self.custom_colour_editor.show()
        self._custom_colour_baseline = self._colour_values[scope]
        self._update_custom_colour_revert()
        self._update_custom_colour_preview()
        self._reflect_look()

    def _close_custom_colour(self) -> None:
        scope = "switch" if self._design_scope == "switch" else "crossing"
        self._colour_modes[scope] = "packs"
        self.glow_colour_choice._mode = "packs"
        self._custom_colour_draft = None
        self._custom_colour_timer.stop()
        self.custom_colour_editor.hide()
        self._reflect_look()

    def _shortcut_colour_match_changed(self, _checked=False) -> None:
        self._apply_look()

    def _unlock_colour(self) -> None:
        from core.colour_catalogue import colour_role
        if not self.glow_style_choice._enabled:
            self._stop_following()
        elif self._selected_design_crossing is not None and not self.design_custom_toggle.isChecked():
            self.design_custom_toggle.setChecked(True)
        elif self._design_scope == "shake":
            self.design_moment_choice.set_value("crossing")
            self._design_moment_changed("crossing")
        elif self._design_scope == "switch":
            self.shortcut_colour_match.setChecked(False)
            supported, _note = colour_role("switch", self.switch_style_choice.value, self.glow_style_choice.value)
            if not supported:
                self.switch_style_choice._select_card_effect("locator")
        else:
            self.glow_style_choice._select_card_effect("glow")
        self._reflect_look()

    def _apply_custom_colour(self, *_ignored, focus: bool = True) -> None:
        self._custom_colour_timer.stop()
        mode = self.custom_colour_mode.value or "solid"
        count = 1 if mode == "solid" else self.custom_colour_count.value()
        stops = [entry.text().strip() for entry in self.custom_colour_stops[:count]]
        if any(not stop for stop in stops):
            self.custom_colour_error.setText(tr("Enter a hex colour for every visible stop, such as #336699."))
            self.custom_colour_error.show()
            if focus:
                self.custom_colour_stops[stops.index("")].setFocus()
            return
        try:
            value = custom_colours.make([custom_colours.input_colour(stop) for stop in stops],
                                       self.custom_colour_angle.value() if mode == "gradient" else 0)
        except (TypeError, ValueError):
            value = None
        if value is None or not custom_colours.valid(value):
            self.custom_colour_error.setText(tr("Enter hex #RRGGBB or three RGB numbers from 0 to 255, and an angle from 0 to 359."))
            self.custom_colour_error.show()
            for entry in self.custom_colour_stops[:count] if focus else ():
                try:
                    custom_colours.input_colour(entry.text())
                except (TypeError, ValueError):
                    entry.setFocus()
                    break
            return
        self.custom_colour_error.clear()
        self.custom_colour_error.hide()
        scope = "switch" if self._design_scope == "switch" else "crossing"
        if value == self._colour_values.get(scope) and value == self.glow_colour_choice.value:
            self._update_custom_colour_revert()
            return
        self._custom_colour_spec = value
        self.glow_colour_choice.set_value(value)
        self._colour_values[scope] = value
        self.custom_colour_editor.show()
        self._update_custom_colour_preview()
        self._apply_look()
        self._update_custom_colour_revert()


    def _place_picked(self, _place) -> None:
        self._place_chosen = True
        self._reflect_look()

    def _apply_look(self, *_ignored) -> None:
        """The switch, style and colour save and apply the moment they change. They only decide
        how crossing is drawn on this PC, so the receiver has no reason to restart for them."""
        self._reflect_look()
        if self._config is None:
            return
        previous = replace(self._config)
        if self.length_choice.slider.isSliderDown() or self.size_choice.slider.isSliderDown():
            return
        self._config.edge_glow = self.glow_toggle.isChecked()
        self._config.shortcut_arrival = self.landing_toggle.isChecked()
        self._config.shortcut_arrival_style = self.switch_style_choice.value or "match"
        if self._design_scope == "switch":
            self._config.shortcut_colour = ("match" if self.shortcut_colour_match.isChecked()
                                            else self.glow_colour_choice.value)
        design_values = {
            "glow_style": self.glow_style_choice.value,
            "glow_colour": self._selected_glow_colour(),
            "effect_length": self.length_choice.value or "normal",
            "effect_size": self.size_choice.value or "medium",
            "effect_pace": self.length_choice.numeric_value(),
            "effect_size_fraction": self.size_choice.numeric_value(),
        }
        selected = getattr(self, "_selected_design_crossing", None)
        if selected is not None and self._design_scope == "crossing":
            from core import crossing_designs
            changed_from_default = any(
                getattr(self._config, key, None) != value for key, value in design_values.items()
            )
            if not self.design_custom_toggle.isChecked() and changed_from_default:
                self.design_custom_toggle.blockSignals(True)
                self.design_custom_toggle.setChecked(True)
                self.design_custom_toggle.blockSignals(False)
                self.design_reset_button.setVisible(True)
            if self.design_custom_toggle.isChecked():
                self._config.crossing_designs = crossing_designs.with_override(
                    self._config.crossing_designs, selected[0], selected[1], design_values)
        else:
            for key, value in design_values.items():
                setattr(self._config, key, value)
        self._config.frame_rate = self.frame_rate_choice.value or "display"
        from core import design_browser
        for key, value in design_browser.shuffle_values(self.shuffle_styles_toggle.isChecked(),
                getattr(self, "_playlist_shuffle_styles", None), self._config.surprise_styles).items():
            setattr(self._config, key, value)
        set_divisor(effects.frame_divisor(self._config.frame_rate))
        if not self._persist():
            self._config = previous
            with QSignalBlocker(self.glow_toggle):
                self.glow_toggle.setChecked(previous.edge_glow)
            self._reflect_look()
            set_divisor(effects.frame_divisor(previous.frame_rate))
        self._hide_crossing()

    def _reflect_look(self) -> None:
        on = self.glow_toggle.isChecked()
        landing = self.landing_toggle.isChecked()
        locked = not self.glow_style_choice._enabled
        self.landing_toggle.setEnabled(on and not locked)
        widgets.set_dimmed(self.landing_toggle, not on or locked)
        self.colour_note.setVisible(landing)
        switching = self._design_scope == "switch"
        shaking = self._design_scope == "shake"
        editor_scope = "switch" if switching else "crossing"
        if self._colour_editor_scope != editor_scope:
            self._colour_editor_scope = editor_scope
            self._custom_colour_draft = None
            self.glow_colour_choice._mode = self._colour_modes[editor_scope]
            self._reflect_custom_colour(self._colour_values[editor_scope])
        if switching:
            scope_title = tr("Shortcut")
        elif shaking:
            scope_title = tr("Shake")
        elif self._selected_design_crossing is not None:
            scope_title = tr("Crossing · {join}").format(join=dict(
                self.design_target_choice.choices)[self.design_target_choice.value])
        else:
            scope_title = tr("Crossing")
        self.design_scope.setText(scope_title)
        style = self.glow_style_choice.value
        crossing_fx = (effects.preview_effect(style) if pages_win.effects_load_error() is None
                       else effects.CLASSIC.get(style))
        fx = crossing_fx or effects.CLASSIC["glow"]
        if crossing_fx is not None:
            self.switch_style_choice.set_detail("match", tr("Plays {name}").format(name=tr(crossing_fx.name)))
        edge = ways.ways(self._crossing_settings(), self._chosen_machine())["side"] or "right"
        colour = (self.glow_colour_choice.value if switching and not self.shortcut_colour_match.isChecked()
                  else self._selected_glow_colour())
        if (self.glow_colour_choice._mode == "custom" and self._custom_colour_draft
                and not (switching and self.shortcut_colour_match.isChecked())):
            colour = self._custom_colour_draft
        from core.colour_catalogue import colour_role
        colour_style = self.shake_animation_choice.value if shaking else self.switch_style_choice.value if switching else style
        supported, role_note = colour_role(self._design_scope, colour_style, style)
        role_note = tr(role_note)
        own = self._selected_design_crossing is None or self.design_custom_toggle.isChecked() or switching
        inherited = switching and self.shortcut_colour_match.isChecked()
        editable = supported and not locked and own
        self.colour_title.setText(tr("Colour") if editable and not inherited else tr("Colour locked"))
        if locked:
            role_note += " " + tr("This design follows another computer. Choose None in Match design with to edit.")
        elif not own:
            role_note += " " + tr("Enable Custom design for this crossing to edit this default colour.")
        elif inherited:
            role_note += " " + tr("Uses Crossing colour. Turn off Use Crossing colour to edit.")
        self.colour_note.setText(role_note)
        self.colour_note.show()
        self.glow_colour_choice.set_enabled(editable and not inherited)
        self.custom_colour_editor.setEnabled(editable and not inherited)
        self.shortcut_colour_match.setVisible(switching)
        self.shortcut_colour_match.setEnabled(editable)
        self.colour_unlock_button.setVisible(not editable or inherited)
        self.colour_unlock_button.setText(tr("Stop following to edit colours") if locked else
                                          tr("Customise this crossing") if not own else
                                          tr("Choose Crossing colours") if shaking else
                                          tr("Edit shortcut colours") if inherited and supported else
                                          tr("Switch to {style} to edit its colours").format(
                        style=tr("Ring") if switching else tr("Glow")))
        self.glow_colour_choice.view.setVisible(not shaking)
        self.custom_colour_editor.setVisible(not shaking and self.glow_colour_choice._mode == "custom")
        methods = sorted(self._ways_in())
        if not self._place_chosen:
            # Until a place is picked here, the preview opens where the pointer actually crosses.
            self.effect_method_choice.set_value(pages_win.preview_place(methods))
        method = self.effect_method_choice.value or "edge"
        switch_style = (self.switch_style_choice.value or "match") if switching else None
        audition = self._auditioned_effect
        preview_style = audition if audition is not None and not switching else style
        if audition is not None and switching:
            switch_style = audition
        length = self.length_choice.numeric_value()
        size = self.size_choice.numeric_value()
        look = (style, colour, switching, switch_style, method, edge, length, size)
        self._look = look
        self.glow_style_choice.view.setVisible(not switching and not shaking)
        self.switch_style_choice.view.setVisible(switching)
        self.shake_animation_row.setVisible(shaking)
        self.shake_preview.set_style(self.shake_animation_choice.value or "standard")
        self.effect_preview.setVisible(not shaking)
        self.shake_preview.setVisible(shaking)
        self.tile_hover.track(self.preview_frame, self.shake_preview if shaking else self.effect_preview)
        motion.set_shown(self.preview_at_row, not switching and not shaking)
        note = (tr("Notch is a preview only on this PC.") if method == "notch" else
                pages_win.place_note(preview_style, method, methods)) if not switching else ""
        self.place_note.setText(note)
        self.place_note.setVisible(bool(note))
        self.effect_preview.set_effect(switch_style if switching else preview_style, style, switching)
        if shaking:
            names = {"standard": tr("Standard"), "cloud-dust": tr("Cloud dust"),
                     "firefly-flick": tr("Firefly flick")}
            self.effect_name.setText(names.get(self.shake_animation_choice.value, tr("Standard")))
            self.effect_note.setText(
                tr("Plays when a shake brings input home.") if self.shake_home_switch.isChecked()
                else tr("Shake to come home is off, so this never plays. Turn it on in Crossing."))
        elif switching and pages_win.effects_load_error() is None:
            fx = self.effect_preview._resolved_switch_effect()
            self.effect_name.setText(tr("Same as crossing: {name}").format(name=tr(fx.name)) if switch_style == "match" else tr(fx.name))
        else:
            fx = (effects.preview_effect(preview_style) if pages_win.effects_load_error() is None
                  else effects.CLASSIC.get(preview_style)) or effects.CLASSIC["glow"]
            # The intensity is a key ("quiet"); its words, as the Mac's Design page shows them.
            self.effect_name.setText(tr("{name}, {intensity}").format(
                name=tr(fx.name), intensity=tr(effects.INTENSITY_NAMES.get(fx.intensity, fx.intensity)).lower()))
        wayland_effects_unavailable = platform_parts.WAYLAND and (
            not os.environ.get("DISPLAY") or self._effects_failed
        )
        self.effect_note.setText(
            tr("On Wayland the desktop does not let Beamer draw at the edges of the screen, so crossings show no "
            "effect on this PC. The other computers still show theirs.")
            if wayland_effects_unavailable
            else tr("The effects stopped working and are off until Beamer restarts, so crossings show Glow in "
            "the same colours. The log says why.")
            if self._effects_failed
            else tr("Plays when a shake brings input home.") if shaking and self.shake_home_switch.isChecked()
            else tr("Shake to come home is off, so this never plays. Turn it on in Crossing.") if shaking
            else tr("{blurb} It plays around the pointer when the shortcut or a menu brings input to this PC.").format(blurb=tr(fx.blurb))
            if switching
            else tr(fx.blurb)
        )
        if hasattr(self, "_fit_design_stage"):
            self._fit_design_stage()
        self.style_preview_hint.setText(
            tr("Preview only: {name}").format(name=self.effect_name.text())
            if self._auditioned_effect is not None else tr("Hover to preview")
        )
        colours = app_config.palette_colours(colour)
        self.effect_preview.set_palette(colours)
        self.effect_preview.setAccessibleDescription(self.effect_name.text())
        pace = length
        screen = QApplication.primaryScreen()
        geometry = screen.availableGeometry() if screen is not None else None
        width, height = (geometry.width(), geometry.height()) if geometry is not None else (1920, 1080)
        readout_style = fx.id
        length_text, size_text = effects.design_slider_readouts(readout_style, pace, size, width, height)
        seconds = effects.play_through_seconds(readout_style, pace)
        if 0 < seconds < 0.1:
            length_text = f"{seconds:.2f} s"
        self.length_readout.setText(length_text)
        self.size_readout.setText(size_text)
        self.length_choice.set_accessible_value(length_text)
        self.size_choice.set_accessible_value(size_text)
        self.effect_preview.set_pace(pace)
        self.effect_preview.set_effect_size(self.size_choice.value, size)
        self.effect_preview.set_place(method)
        def selected_name(groups, value):
            return next((tr(name) for _group, entries in groups
                         for key, name, _detail in entries if key == value), value)
        crossing_name = selected_name(pages_win.style_groups(), style)
        switch_name = selected_name(pages_win.switch_groups(), self.switch_style_choice.value or "match")
        self.current_design.setText(f"{tr('Crossing')}: {crossing_name}\n{tr('Shortcut and menu')}: {switch_name}")
        for choice, is_switch in ((self.glow_style_choice, False), (self.switch_style_choice, True)):
            for picture in (*choice.group_previews.values(), *choice._featured_previews.values()):
                picture.set_effect(picture.effect_id, style, is_switch)
                picture.set_palette(colours)
                picture.set_pace(pace)
                picture.set_effect_size(self.size_choice.value, size)
                picture.set_place(method)
        self._run_previews()
        preview_look = (look, self._design_scope, self._selected_design_crossing,
                        bool(self._selected_design_crossing is not None and self.design_custom_toggle.isChecked()), audition,
                        self.shake_animation_choice.value, self.frame_rate_choice.value,
                        on, landing, self.shuffle_styles_toggle.isChecked())
        previous = getattr(self, "_editor_preview_look", None)
        self._editor_preview_look = preview_look
        if previous is not None and preview_look != previous and self._page == "design" and audition is None:
            self._replay_effect_preview()

    def _audition_effect(self, effect_id) -> None:
        if self._auditioned_effect == effect_id:
            return
        self._auditioned_effect = effect_id
        self.tile_hover.stop()
        self._reflect_look()
        if effect_id is not None and self._page == "design":
            self.tile_hover.enter(self.effect_preview)

    def _replay_effect_preview(self) -> None:
        self.tile_hover.stop()
        preview = self.shake_preview if self._design_scope == "shake" else self.effect_preview
        self.tile_hover.enter(preview, immediate=True)

    def _selected_glow_colour(self) -> str:
        if self._design_scope != "crossing":
            return self._config.glow_colour
        return self._custom_colour_spec or self.glow_colour_choice.value or "signal"

    def _selected_glow_colour_name(self) -> str:
        value = (self.glow_colour_choice.value if self._design_scope == "switch" and not self.shortcut_colour_match.isChecked()
                 else self._selected_glow_colour())
        swatch = self.glow_colour_choice._swatches.get(value)
        if swatch is not None:
            return swatch.title
        return next((tr(name) for _group, choices in pages_win.colour_groups()
                     for key, name in choices if key == value), tr("Custom"))

    def _frame_rate_name(self) -> str:
        return next((tr(name) for value, name, _divisor in effects.FRAME_RATES
                     if value == self.frame_rate_choice.value), tr("Match display"))

    def _run_previews(self) -> None:
        """Audition remains available when live crossing animations are switched off."""
        wanted = self._settings_window_active() and self._inspector_source == "design"
        wanted = wanted and self._page == "design"
        if not wanted:
            self.tile_hover.stop()
            for choice in (getattr(self, "glow_style_choice", None), getattr(self, "switch_style_choice", None)):
                if choice is not None:
                    choice.stop_showcase()
        self.preview_loop.run(wanted)

    def _debounce_save(self) -> None:
        """A ruler being dragged writes once at the end rather than on every step."""
        self._apply_serial += 1
        self._save_pending = True
        serial = self._apply_serial
        QTimer.singleShot(SETTLE_MS, lambda: self._settle(serial))

    def _settle(self, serial: int) -> None:
        if self._save_pending and serial == self._apply_serial:
            self._persist()

    def _flush_profile_edits(self) -> bool:
        if getattr(self, "_save_pending", False) and not self._persist():
            return False
        flush_crossing = getattr(self, "_flush_crossing_exclusions", None)
        if callable(flush_crossing) and not flush_crossing():
            return False
        clipboard = getattr(self, "clipboard_privacy", None)
        return clipboard is None or clipboard.flush_exclusions()

    def _show_save_problem(self, failed: bool) -> None:
        message = tr("The setting could not be saved. Try again.")
        notice = getattr(self, "_footer_notice", None)
        if failed and self.isVisible():
            self._footer_notice = (self._page, message, time.monotonic() + 15)
            QTimer.singleShot(15100, self, self._refresh_close_footer)
        elif not failed and notice and notice[1] == message:
            self._footer_notice = None
        else:
            return
        self._refresh_close_footer()

    def _persist(self) -> bool:
        if self._config is None:
            return False
        self._save_pending = False
        # A change to a shared setting while Same on all machines is on is stamped here, where
        # every page's changes are saved, and sent once saved.
        fields = self._same_fields()
        seen = self._same_seen
        undo_group = None
        if seen is not None and self._config.same_on_both:
            states = {}
            for group in settings_sync.ALL_GROUPS:
                source_by, _set_at = settings_sync.group_source(
                    self._config.same_stamps, self._config.same_set_at, self._config.same_by, group)
                states[group] = settings_sync.group_state(
                    True, self._config.same_groups, group, source_by, self._config.machine_id)
            taken = settings_sync.taken_over(states, fields, seen, self._config.same_groups)
            if taken:
                undo_group = taken[-1]
                self.same_undo.offer(undo_group, seen)
                self._sync_same_undo_timer()
        shared = (seen is not None and self._config.same_on_both
                  and settings_sync.changed(seen, fields, self._config.same_groups))
        self._same_seen = fields
        design_fields = self._design_fields()
        design_seen = self._design_seen
        design_changed = design_seen is not None and design_fields != design_seen
        self._design_seen = design_fields
        if design_changed:
            self._config.design_set_at = settings_sync.next_stamp(
                max(self._config.design_set_at, self._config.same_set_at), time.time())
            self._config.design_by = self._config.machine_id
        # Each shared value changed here gets its own stamp, with Same on or off, so the latest
        # choice of each wins when it is turned on later; the values left alone keep theirs.
        stamp = None
        if seen is not None:
            config = self._config
            held = settings_sync.held_stamps(config.same_stamps, config.same_set_at, config.same_by)
            held, stamp = settings_sync.stamp_changes(held, seen, fields, config.machine_id,
                                                      floor=max(config.same_set_at, config.design_set_at))
            if stamp is not None or shared:
                config.same_stamps = settings_sync.stored_stamps(held)
        if shared:
            self._config.same_set_at = max(stamp or 0, self._config.design_set_at,
                                           settings_sync.next_stamp(self._config.same_set_at, time.time()))
            self._config.same_by = self._config.machine_id
        try:
            with app_config.SETTINGS_LOCK:
                # What links wrote since this was loaded (an address, a hardware address, a name)
                # is not this window's to overwrite with what it last read.
                learned = app_config.learned_fields(self.config_path)
                # A fold or a new pairing made another entry the first: the flat view follows it
                # whole, or this save would put the old one back.
                names = app_config.LEARNED if learned["auth_token"] != self._config.auth_token else app_config.LINK_WRITTEN
                for name in names:
                    setattr(self._config, name, learned[name])
                save_config(self.config_path, self._config)
                self._window_settings(force=True)
            # A change on the Crossing page reaches a peer's pointer while it is here, not at its
            # next crossing: its way on is built from these settings when it arrives.
            self.server.peers_changed()
            self.sender.refresh()
            self._configure_shake()
            configure_escape = getattr(self, "_configure_escape_home", None)
            if callable(configure_escape):
                configure_escape()
            if shared or design_changed:
                self._send_same()
            if undo_group is not None:
                self._same_controls_seen = None
                self._show_same()
            self._refresh_design_follow()
            say = getattr(self, "_show_save_problem", None)
            if callable(say):
                say(False)
            return True
        except (ConfigError, OSError):
            LOGGER.exception("Setting could not be saved")
            say = getattr(self, "_show_save_problem", None)
            if callable(say):
                say(True)
            # The edit is still only in memory: keep it pending so a profile switch refuses rather
            # than dropping it, and keep the last saved view so the retry still sends and stamps it.
            self._save_pending = True
            self._same_seen = seen
            self._design_seen = design_seen
            self._footer_notice = (self._page or "overview", tr("The setting could not be saved. Try again."),
                                   time.monotonic() + 15)
            self._refresh_close_footer()
            return False

    # -- Machines and pairing ---------------------------------------------------------------

    def _read_kept(self) -> tuple:
        """This PC's port and Hide addresses as settings.json keeps them, which hold with no machine paired."""
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            return default_config().port, False
        return settings["port"], bool(settings.get("hide_addresses"))

    def _hide_addresses(self) -> bool:
        return self._config.hide_addresses if self._config is not None else self._kept_hide

    def _make_pairing(self) -> Optional[PairingService]:
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            LOGGER.exception("Pairing is unavailable: the settings could not be read")
            return None
        identity = protocol.read_id(settings["machine_id"])
        if identity is None:
            return None
        saved_name = settings.get("name")
        service = PairingService(
            lambda: machine_name(self._config.name if self._config is not None else saved_name), identity, OWN_PLATFORM, self._announced_port, self.book.peers, self._store_peer,
            on_paired=self.bridge.paired.emit, logger=LOGGER,
            group_recovery=getattr(self, 'groups', None),
            **({"bind_port": 0, "tcp_port": 0} if portable_runtime.enabled() else {}),
        )
        service.active_discovery = portable_runtime.enabled()
        return service

    def _store_peer(self, entry: dict, replaced) -> None:
        """PairingService's write, on a socket thread with the service's lock held: the new peer takes
        the place of the entry it replaces (WIRE.md section 6, item 5). It must never wait on the GUI
        thread, and nothing here may call the service."""
        capable = self._layout_capable()
        with app_config.SETTINGS_LOCK:
            settings = app_config.load_settings(self.config_path)
            if replaced is not None:
                # `replaced` was read before this lock: it may have changed or gone since
                # (WIRE.md section 6, item 4).
                held = next((peer for peer in settings["peers"] if peer.get("token") == replaced.get("token")), None)
                if held is None or held.get("id") != replaced.get("id") or held.get("linked") != replaced.get("linked"):
                    raise ConfigError("the machine being replaced changed while pairing")
            if replaced is not None and (held.get("id") == entry.get("id") or (
                    not held.get("id") and held.get("from_1_4")
                    and held.get("host") == entry.get("host")
                    and held.get("platform") == entry.get("platform"))):
                for field in ("ways", "shortcut_cycle", "jump_key"):
                    if field in held:
                        entry[field] = copy.deepcopy(held[field])
            peerlist.add_peer(settings, entry, replaced)
            settings["layout"] = ways.derive_layout(settings, gap=0)
            outcome = crossing_state.paired(settings, platform=app_config.CROSSING_PLATFORM, own_displays=self._own_displays(),
                                             now=time.time(), capable=capable | {entry["id"]})
            outcome["changed"] = True
            self._carry_crossing(outcome, redraw=False, phase="persist")
        self._carry_crossing(outcome, redraw=False, phase="notify")

    def _peer_items(self, peers: list) -> list:
        """(entry, label, state, where) for every paired machine, from what the links know of it now."""
        hide = self._hide_addresses()
        labels = peerlist.labels(peers, hide=hide)
        driver, here, live = self.server.owner, self.sender.owner, self.server.links()
        items = []
        self._labels_by_id = {}
        for entry in peers:
            peer = protocol.read_id(entry.get("id"))
            token = entry["token"]
            if peer is not None:
                self._labels_by_id[peer] = labels[token]
            state = peers_view.describe(
                entry, labels[token],
                up=peer is not None and (self.sender.links.up(peer) or peer in live),
                driving=peer is not None and peer == driver,
                input_there=peer is not None and peer == here,
                kind=self.sender.links.kind(token), status=self.sender.links.status(token),
                waking=peer is not None and self.sender.is_waking(peer),
            )
            if group_runtime.pending(self.book, entry):
                state = peers_view.PeerState("amber", tr("Group pending"),
                    tr("Group membership must be reconciled before input can move."))
            state = replace(state, detail=self._shown(state.detail))
            where = peers_view.platform_name(entry)
            if entry.get("port") != 0 and entry.get("host"):
                where += f" · {'•••' if hide else entry['host']}"
            items.append((entry, labels[token], state, where))
        return items

    def _window_settings(self, *, force: bool = False, check_disk: bool = False) -> dict:
        """GUI-only snapshot; link read/modify/write paths continue to read under their lock."""
        if not (force or check_disk) and hasattr(self, "_window_settings_cache"):
            return self._window_settings_cache
        with app_config.SETTINGS_LOCK:
            version = []
            for path in (self.config_path, app_config.legacy_config_path(self.config_path)):
                try:
                    stat = path.stat()
                    version.append((stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino))
                except FileNotFoundError:
                    version.append(None)
            version = tuple(version)
            if (force or getattr(self, "_window_settings_stale", False)
                    or version != getattr(self, "_window_settings_version", None)):
                try:
                    saved = app_config.load_settings(self.config_path)
                    self._window_settings_stale = False
                except (ConfigError, OSError):
                    self._window_settings_stale = True
                    if hasattr(self, "_window_settings_cache"):
                        return self._window_settings_cache
                    self._window_settings_cache = {}
                    return self._window_settings_cache
                # Folder and file watches can report the same save repeatedly. Preserve
                # snapshot identity so those notifications do not reload every peer page.
                if saved != getattr(self, "_window_settings_cache", None):
                    self._window_settings_cache = saved
                # Keep the pre-read version so a concurrent replacement is seen next tick.
                self._window_settings_version = version
            return self._window_settings_cache

    def _refresh_peers(self, *, refresh_ui=True) -> None:
        try:
            snapshot = getattr(self.book, "snapshot", None)
            peers, zones = snapshot() if callable(snapshot) else (self.book.peers(), self.book.zones())
        except (ConfigError, OSError):
            LOGGER.exception("The peers could not be read")
            peers, zones = [], []
        else:
            self._files_peers_changed(peers)
        self._peer_entries, self._zone_entries = peers, zones
        self._peers_loaded = True
        self._refresh_headless_viewer_controls()
        self._refresh_setup_card()
        self._audio_settings_changed()
        if self._config is not None and self._config.design_follow_peer not in {p.get("id") for p in peerlist.desktops(peers)}:
            if self._config.design_follow_peer:
                self._config.design_follow_peer = ""
                self._persist()
        self._peer_items(peers)
        if refresh_ui:
            self._refresh_design_follow()
            self._refresh_input_sources()
            self._refresh_key_routes()
            node_editor = getattr(self, "node_editor", None)
            if node_editor is not None:
                node_editor.refresh()
            self._set_machine_peers(peers)
            secure = getattr(self, "secure_input_settings", None)
            if secure is not None and secure.isVisible():
                secure.refresh()
            if hasattr(self, "audio_page"):
                self.audio_page.refresh()
        if refresh_ui and hasattr(self, "atlas_canvas"):
            # A machine paired, removed or renamed, or a side or zone a link wrote: the Crossing page follows.
            seen = repr((peers, zones, self._hide_addresses()))
            if seen != self._crossing_seen:
                self._crossing_seen = seen
                self._refresh_design_targets()
                self._reflect_ways()

    def _refresh_peer_states(self) -> None:
        """The rows' states again from the peers last read: the links move faster than the file does."""
        self._set_machine_peers(self._peer_entries)

    def _set_machine_peers(self, peers: list) -> None:
        group_on = settings_sync.group_on(self._config, "names") if self._config else False
        shortcut_goes_to = self._config.shortcut_goes_to if self._config else "last"
        items = self._peer_items(peers)
        self.machines.set_peers(items, same_on=group_on, cycle_mode=shortcut_goes_to)
        # The label now sits in this computer's own card, under its name.
        self.machines.local_disk.setText(disk_usage.describe(disk_usage.local_usage()))
        for entry in peerlist.desktops(peers):
            row = self.machines.rows.get(entry["token"])
            if row is None:
                continue
            peer = protocol.read_id(entry.get("id"))
            link = self.sender.links._link(peer) if peer is not None else None
            response, peer_response, jitter = None, None, None
            if link is not None and link.live():
                response = getattr(link, "response_time_ms", None)
                peer_response = getattr(link, "peer_response_time_ms", None)
                if response is not None:
                    jitter = getattr(link, "response_jitter_ms", None)
            if response is None and peer is not None:
                response = self.server.response_time_ms(peer)
                peer_response = getattr(self.server, "peer_response_time_ms", lambda _peer: None)(peer)
                if response is not None:
                    jitter = self.server.response_jitter_ms(peer)
            row.set_response_metrics(response, peer_response, jitter)
            usage = getattr(link, 'disk_usage', None) if link is not None and link.live() else None
            if usage is None and peer is not None:
                incoming_usage = getattr(self.server, 'disk_usage_of', lambda _peer: None)
                usage = incoming_usage(peer)
            row.set_disk_usage(disk_usage.describe(usage))
        if hasattr(self, "phone_machines"):
            self.phone_machines.set_peers(items, same_on=group_on, cycle_mode=shortcut_goes_to)

    def _any_send(self) -> bool:
        return any(entry.get("in_use", True) is True and entry.get("send") and protocol.linkable(entry)
                   for entry in peerlist.desktops(self._peer_entries))

    def _label_of(self, peer: Optional[bytes]) -> str:
        return self._labels_by_id.get(peer, tr("another computer")) if peer is not None else ""

    def _header_response_time(self):
        outgoing = {peer for entry in self._peer_entries
                    if (peer := protocol.read_id(entry.get("id"))) is not None and self.sender.links.up(peer)}
        incoming = self.server.links()
        peer = self.sender.owner if self.sender.owner in outgoing else None
        if peer is None and self.server.owner in incoming:
            peer = self.server.owner
        if peer is None:
            candidates = outgoing | incoming
            peer = min(candidates) if candidates else None
        self._response_peer_id = peer
        if peer is None:
            return "", None, False
        link = self.sender.links._link(peer)
        response = getattr(link, "response_time_ms", None) if link is not None and link.live() else None
        if response is None and peer in incoming:
            lookup = getattr(self.server, "response_time_ms", None)
            response = lookup(peer) if lookup is not None else None
        return self._label_of(peer), response, True

    def _refresh_response_time(self, state=None, tone=None, detail=None):
        if state is None:
            with self._status_lock:
                state, detail = self._status, self._status_detail
        response = self._header_response_time()
        peer, milliseconds, connected = response
        # The receiver state only tracks inbound links. The header covers either direction.
        link_state = state
        if connected and state is not ServerState.ERROR:
            link_state = ServerState.CONNECTED
        elif state is ServerState.CONNECTED:
            link_state = ServerState.WAITING
        if link_state is not state or tone is None:
            tone = theme.state_tone(link_state.value.lower())
        if link_state is ServerState.ERROR and not detail and self._page == "readiness":
            link_state, tone = ServerState.WAITING, "off"
        self.sidebar.set_link(tone, tr(SIDEBAR_LINK_WORDS.get(link_state, N_("Unknown"))), peer,
                              None, False, self._shown(detail) if link_state is ServerState.ERROR else "")
        text = f"{milliseconds} ms" if milliseconds is not None else "— ms"
        if text != self.round_trip_readout.text():
            self.round_trip_readout.setText(text)
        self.round_trip_row.setVisible(connected)
        return response

    def _drive_status(self) -> str:
        if self.sender.redirecting:
            if self.sender.input_mode == "keyboard":
                return tr("Keyboard on {name}").format(name=self._label_of(self.sender.owner))
            if self.sender.input_mode == "mouse":
                return tr("Mouse on {name}").format(name=self._label_of(self.sender.owner))
            return tr("Driving {name}").format(name=self._label_of(self.sender.owner))
        driver = self.server.owner
        if driver is not None and getattr(self._config, "independent_sources", False):
            return input_sources.summary(self.server.keyboard_owner, self.server.pointer_owner, self._label_of)
        return tr("Driven by {name}").format(name=self._label_of(driver)) if driver is not None else tr("Input on this PC")

    def _refresh_tray_state(self) -> None:
        if self._closing:
            return
        state = self._shown(self._drive_status())
        previous = getattr(self, "_last_drive_status", None)
        if previous is not None and previous != state:
            self._last_refusal = ""
            self._refusal_notices.reset()
        self._last_drive_status = state
        tooltip = f"{state}\n{self._shown(self._last_refusal)}" if self._last_refusal else state
        if hasattr(self, "tray"):
            self.tray.setToolTip(tooltip)
            if hasattr(self, "status_action"):
                set_menu_caption(self.tray_menu, self.status_action, state)
            self._refresh_tray_icon()

    def tray_shown(self) -> bool:
        """Whether the tray icon is up: there is a tray and this PC's Show in tray is on."""
        return self.tray_available and (self._config is None or self._config.show_in_tray)

    def _refresh_close_footer(self) -> None:
        page = self._page or "overview"
        keeps_running = page != "overview" and _keeps_running_on_close(getattr(self, "tray", None))
        footer = pages_win.footer(page, keeps_running)
        notice = getattr(self, "_footer_notice", None)
        if notice and notice[0] == page and time.monotonic() < notice[2]:
            footer = self._shown(notice[1])
        if self.footer_note.text() != footer:
            self.footer_note.setText(footer)
        frame = self.footer_note.parentWidget()
        if frame.isHidden() == bool(footer):
            frame.setVisible(bool(footer))

    def _drive_glyph(self) -> str:
        held = self.sender.edges_held and bool(self._ways_in())
        return tray_glyph.drive_state(self.sender.redirecting, self.server.owner is not None, held)

    def _refresh_tray_icon(self) -> None:
        """The tray's glyph for who holds input, with the receiver's state as its badge, set only
        when one of the three things it draws from changes."""
        if not hasattr(self, "tray"):
            return
        counter = self.tray_response_counter
        if counter.enabled:
            _peer, milliseconds, connected = self._header_response_time()
            milliseconds = counter.sample(milliseconds, connected)
            dark = tray_glyph.taskbar_is_dark(theme.system_dark())
            key = ("response", tray_glyph.response_text(milliseconds), dark)
            detail = tr("Response time: {value} ms").format(value=milliseconds) if milliseconds is not None else tr("Response time: —")
            status = self._shown(self._drive_status())
            refusal = f"\n{self._shown(self._last_refusal)}" if self._last_refusal else ""
            self.tray.setToolTip(f"{status}\n{detail}{refusal}")
            if key != self._tray_icon_key:
                self._tray_icon_key = key
                self.tray.setIcon(tray_glyph.response_icon(milliseconds, dark))
            return
        with self._status_lock:
            status = self._status.value.lower()
        dark = tray_glyph.taskbar_is_dark(theme.system_dark())
        drive = self._drive_glyph()
        key = (drive, status, dark)
        if key == self._tray_icon_key:
            return
        self._tray_icon_key = key
        self.tray.setIcon(tray_glyph.icon(drive, status, dark))

    def _current_chain_sentence(self) -> str:
        route = self.sender.route_chain
        if len(route) <= 1:
            driver = self.server.owner
            route = (driver, self._identity()["id"]) if driver is not None else ()
        if not route:
            return tr("Current chain: Idle")
        identity = self._identity()
        own_id = protocol.id_text(identity["id"])
        names = []
        for ident in route:
            key = ident if isinstance(ident, str) else protocol.id_text(ident)
            if key == own_id:
                names.append(identity["name"])
            else:
                names.append(self._labels_by_id.get(protocol.read_id(key), tr("another computer")))
        return tr("Current chain: {names}").format(names=" → ".join(names))

    def _edit_peer(self, token: str, **fields) -> bool:
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                entry = next((item for item in settings["peers"] if item.get("token") == token), None)
                if entry is None:
                    self._on_alert("Beamer", tr("This computer is no longer paired."))
                    return False
                entry.update(fields)
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("A machine's setting could not be saved")
            self._on_alert("Beamer", tr("Could not save the computer setting. Check the pairing and try again."))
            row = self.machines.rows.get(token)
            if row is not None:
                row._refresh_seen = None
                self._refresh_peers()
            return False
        return True

    def _set_peer_send(self, token: str, enabled: bool, *, author=True) -> bool:
        """This PC's input may go to that machine or not. Takes effect at once: the hooks that watch this
        PC's own keyboard are in only while some machine can be sent to."""
        # Home before the save: the links read `send` from the settings themselves, and one that read
        # it first would end with input still on its machine. Home after a failed save is harmless.
        if not enabled and self._input_is_on(token):
            self.sender.set_redirecting(False)
        if self._edit_peer(token, send=bool(enabled)):
            self._after_peers_edit()
            if author:
                self._author_paired_direction(token, send=bool(enabled))
            return True
        return False

    def _input_is_on(self, token: str) -> bool:
        """Whether this PC's input is on the machine paired under `token`."""
        on = self.sender.owner
        return on is not None and any(
            protocol.read_id(entry.get("id")) == on for entry in self._peer_entries if entry.get("token") == token
        )

    def _set_peer_allow(self, token: str, enabled: bool, *, author=True) -> bool:
        """That machine may drive this PC or not. The listener stays up either way, since arrangements and
        settings still travel on its link; off ends its ownership and tells it (section 4)."""
        if self._edit_peer(token, allow_drive=bool(enabled)):
            self._after_peers_edit()
            if author:
                self._author_paired_direction(token, allow_drive=bool(enabled))
            return True
        return False

    def _set_peer_pin(self, token: str, enabled: bool) -> None:
        if self._edit_peer(token, host_pinned=bool(enabled)):
            self._after_peers_edit()

    def _connect_computer(self, token, *, wake=False):
        entry = next((item for item in self._peer_entries if item["token"] == token), None)
        if entry is None:
            message = tr("This computer is no longer paired.")
        elif not wake and not entry.get("in_use", True):
            self._set_peer_in_use(token, True)
            return
        else:
            problem = self.sender.links.try_connection(entry, wake=wake)
            message = problem or (tr("Sending a wake request…") if wake else tr("Connecting…"))
        self._footer_notice = (self._page, message, time.monotonic() + 15)
        self._refresh_close_footer()

    def _set_peer_in_use(self, token: str, enabled: bool) -> None:
        """Takes input home before closing this machine's links when it leaves use."""
        if not enabled and self._input_is_on(token):
            self.sender.set_redirecting(False)
        if self._edit_peer(token, in_use=bool(enabled)):
            self._after_peers_edit()

    def _set_peer_left_out(self, token: str, enabled: bool) -> None:
        options = self._crossing_event_args()
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                entry = next((item for item in peerlist.desktops(self._crossing_peers(settings["peers"]))
                              if item.get("token") == token), None)
                if entry is None:
                    self._on_alert("Beamer", tr("This computer is no longer paired."))
                    return
                event = crossing_state.leave_out if enabled else crossing_state.put_back
                outcome = self._local_crossing_event(settings, event, entry["id"], **options)
                self._carry_crossing(outcome, phase="persist")
            self._carry_crossing(outcome, phase="notify")
        except (ConfigError, OSError):
            LOGGER.exception("A machine's layout state could not be saved")
            self._on_alert("Beamer", tr("Could not save the computer setting. Check the pairing and try again."))
            return
        self._refresh_peers()

    def _set_desktop_context(self, token, field, enabled):
        peer = next((p for p in self.book.peers() if p.get("token") == token), None)
        if peer is None:
            return
        if peerlist.is_phone(peer) and not self._mobile_unlocked() and enabled:
            return
        try:
            app_config.set_peer_desktop_context(self.config_path, peer["id"], **{field: enabled})
        except (ConfigError, OSError):
            self.tray.showMessage("Beamer", tr("Could not save desktop context sharing"))
        self.server.peers_changed()
        if self.desktop_context is not None:
            self.desktop_context.changed()
        self._refresh_peers()
        self._refresh_tray_directions()
        self._refresh_tray_machines()

    def _set_desk_power(self, token, key, enabled):
        try:
            app_config.set_peer_desk_power(self.config_path, token, key, enabled)
        except (ConfigError, OSError, ValueError):
            LOGGER.warning("Could not save desk power permission")
            self._refresh_peers()
            return False
        if self.research is not None:
            self.research.tick()
        self._refresh_peers()

        return True

    def _set_every_peer(self, field: str, enabled: bool) -> None:
        """The tray's two ticks: one direction for every paired machine at once."""
        if field == "send" and not enabled and self.sender.owner is not None:
            # Home first, as _set_peer_send does: before the save the links read `send` from.
            self.sender.set_redirecting(False)
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                for entry in peerlist.desktops(settings["peers"]) if field == "send" else settings["peers"]:
                    entry[field] = bool(enabled)
                app_config.write_settings(self.config_path, settings)
        except (ConfigError, OSError):
            LOGGER.exception("The machines' settings could not be saved")
            return
        self._after_peers_edit()
        setup = getattr(self, "paired_setup", None)
        if setup is not None:
            for entry in self.book.peers():
                setup.direction(entry, **{field: bool(enabled)})

    def _refresh_tray_directions(self, *, peers=None) -> None:
        """Name each direction's scope and distinguish none, some and all machines being enabled."""
        if self._closing:
            return
        peers = self._peer_entries if peers is None else peers
        for action, field in ((self.send_action, "send"), (self.drive_action, "allow_drive")):
            entries = peerlist.desktops(peers) if field == "send" else peers
            action.setEnabled(bool(entries))
            allowed = sum(entry.get(field) is True for entry in entries)
            on = bool(allowed) and allowed == len(entries)
            state = 1 if on else -1 if allowed else 0
            set_menu_caption(self.input_menu, action, peerlist.tray_permission_caption(field, state))
            if action.isChecked() != on:
                action.setChecked(on)

    def _tray_input_targets(self, settings, labels):
        owner = self.sender.owner if self.sender.redirecting else None
        return {entry["id"]: labels[entry["id"]] for entry in settings.get("peers", ())
                if entry.get("id") in labels and entry.get("send") is True
                and entry.get("in_use", True) is True and protocol.linkable(entry)
                and peerlist.dormant_reason(entry) is None and protocol.read_id(entry["id"]) != owner}

    def _tray_input_live(self, ident):
        return self.sender._cycle_ready(ident) and self.book.group_input_allowed(protocol.read_id(ident))

    def _tray_online(self):
        return set(self.sender.peers_up()).union(self.server.links())

    def _refresh_tray_machines(self, settings=None, *, rebuild=False) -> None:
        if self._closing or not hasattr(self, "_tray_presence"):
            return
        if settings is None:
            settings = dict(self._window_settings(), peers=self._peer_entries)
        labels = {key: self._shown(name) for key, name in desktop_labels(settings).items()}
        online = self._tray_online()
        connection = self._tray_presence.refresh(labels, online)
        set_menu_caption(self.tray_menu, self.connection_action, connection)
        self._refresh_tray_computers(labels, online, rebuild)

        away = self.sender.redirecting
        self.bring_back_action.setVisible(away)
        self.bring_back_action.setEnabled(away)
        targets = self._tray_input_targets(settings, labels)
        live = {ident for ident in targets if self._tray_input_live(ident)}
        can_start = not platform_parts.WAYLAND and not self._input_controller_blocked
        if rebuild or not self._tray_refresh_timer.isActive():
            single = next(iter(targets)) if len(targets) == 1 else None
            if self.redirect_action.data() != single:
                previous = self.redirect_action
                self.redirect_action = QAction(tr("Send input"), self.tray_menu)
                self.redirect_action.setData(single)
                self.redirect_action.triggered.connect(lambda _checked=False, key=single: self._send_tray_input(key))
                self.tray_menu.insertAction(self.send_input_menu.menuAction(), self.redirect_action)
                self.tray_menu.removeAction(previous)
                previous.deleteLater()
            items = list(targets) if len(targets) > 1 else []
            if list(self.machine_actions) != items:
                for action in self.machine_actions.values():
                    self.send_input_menu.removeAction(action)
                    action.deleteLater()
                self.machine_actions = {}
                for ident in items:
                    action = add_tray_action(self.send_input_menu)
                    action.triggered.connect(lambda _checked=False, key=ident: self._send_tray_input(key))
                    self.machine_actions[ident] = action
        single = self.redirect_action.data()
        self.redirect_action.setVisible(single in live)
        self.redirect_action.setEnabled(can_start and single in live)
        if single in targets:
            set_menu_caption(self.tray_menu, self.redirect_action,
                             tr("Send input to {name}").format(name=targets[single]))
        any_live = bool(live.intersection(self.machine_actions))
        self.send_input_menu.menuAction().setVisible(any_live)
        self.send_input_menu.setEnabled(can_start and any_live)
        for ident, action in self.machine_actions.items():
            if ident in targets:
                label = targets[ident]
                caption = tr("Send input to {name}") if ident in live else tr("{name} is unavailable")
                set_menu_caption(self.send_input_menu, action, caption.format(name=label))
            action.setEnabled(can_start and ident in live)

    def _send_tray_input(self, ident):
        if platform_parts.WAYLAND or self._input_controller_blocked:
            return
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            return
        if ident in self._tray_input_targets(settings, desktop_labels(settings)) and self._tray_input_live(ident):
            self.sender.go(protocol.read_id(ident))

    def _bring_input_back(self):
        if self.sender.redirecting:
            self.sender.set_redirecting(False)

    def _send_to_from_tray(self, peer: bytes) -> None:
        """Return input when its active target is chosen; otherwise switch to that machine."""
        if self.sender.redirecting and self.sender.owner == peer:
            self.sender.set_redirecting(False)
        else:
            self.sender.go(peer)

    def _after_peers_edit(self) -> None:
        """Whatever changed the peers list: the flat view and the links follow, and the machines are listed again."""
        self._sync_mobile_services()
        if self._config is not None and not self._paired:
            try:
                config = load_config(self.config_path)
            except (ConfigError, OSError):
                config = None
            if config is not None:
                self._paired = True
                self._host = config.host
                self._apply_config(config)
                self._configure_trigger(config)
                self._reflect_config(config)
        elif self._config is not None:
            self._pull_peer_fields()
        self.sender.refresh()
        self.server.peers_changed()
        setup = getattr(self, "paired_setup", None)
        if setup and self._config:
            cfg = self._config
            setup.migrate(self._window_settings(force=True).get("audio_follow"),
                          cfg.media_policy, cfg.media_route_mode, cfg.key_routes)
            setup.poll()
        self._send_paired()
        self._refresh_peers()
        self._refresh_mobile_page_if_visible()
        self._refresh_tray_directions()
        self._refresh_tray_machines()
        self._refresh_redirect_controls()
        self._sync_sending()
        # A pairing or a removal changes this machine's status ("waiting"): every linked peer hears.
        self._publish_desk()

    def _sync_sending(self) -> None:
        """The links and the hooks that feed them run while some machine can be sent to, whatever changed the list."""
        if self._config is None:
            return
        if self._needs_capture():
            self._start_sending(self._config)
        else:
            self.sender.set_redirecting(False)
            self._stop_sending()

    def _open_secure_input(self, token: str) -> None:
        from core import secure_driver
        from secure_driver_ui import open_dialog
        entry = next((peer for peer in self._peer_entries if peer.get("token") == token), None)
        if entry is None or not secure_driver.offered(entry):
            return
        held = getattr(self, "_secure_input_dialog", None)
        if held is not None:
            held.close()
        dialog = self._secure_input_dialog = open_dialog(
            self, self._identity(), entry, self._labels_by_id.get(protocol.read_id(entry["id"])) or entry.get("name", ""))

        def ended(_result):
            if self._secure_input_dialog is dialog:
                self._secure_input_dialog = None

        dialog.finished.connect(ended)

    def _remove_peer(self, token: str) -> None:
        try:
            groups = getattr(self, "groups", None)
            if groups is not None:
                groups.forget_pair(token)
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                before = ways.way_back_state(settings)
                removed = peerlist.remove_peer(settings, token)
                if removed is None:
                    return
                if settings.get("design_follow_peer") == removed.get("id"):
                    settings["design_follow_peer"] = ""
                after = ways.way_back_state(settings)
                app_config.write_settings(self.config_path, settings)
                remaining = bool(settings["peers"])
        except (ConfigError, OSError, ValueError):
            LOGGER.exception("A machine could not be removed")
            self._on_alert("Beamer", tr("Beamer could not save the removal. Try again in a moment."))
            return
        if removed.get("platform") == "windows":
            from core import secure_driver
            secure_driver.forget_later(self._identity(), removed)
        LOGGER.info("Removed %s from the paired machines",
                    peerlist.label_for([removed], token=token) or "a machine")
        self._sync_mobile_services()
        if remaining:
            self._after_peers_edit()
            for peer, state in after.items():
                if before.get(peer) != state:
                    self._tell(peer)
            return
        self.sender.set_redirecting(False)
        self._stop_sending()
        self._paired = False
        try:
            self._config = load_config(self.config_path, unpaired_ok=True)
        except (ConfigError, OSError):
            self._config = None
        self._same_seen = self._same_fields() if self._config is not None else None
        self._design_seen = self._design_fields() if self._config is not None else None
        self.sender.update_config(self._config)
        if self._config is not None:
            self._reflect_config(self._config)
        self.server.peers_changed()
        self.sender.refresh()
        for check in self.same_checks.values():
            check.setEnabled(False)
        self._refresh_peers()
        self._refresh_tray_directions()
        self._refresh_tray_machines()
        self._refresh_redirect_controls()

    def _toggle_pairing_sheet(self) -> None:
        self._select_page("computers")
        was_open = self._pairing_open and self._pairing_owner == "computer"
        if self._pairing_open and self._pairing_owner != "computer" and self.pairing is not None:
            self.pairing.cancel_pairing()
            self._cancel_nearby()
            self._cancel_code()
        self._mount_pairing_sheet("computer")
        self._pairing_owner = "computer"
        self._pairing_open = not was_open
        select_step = getattr(self.sheet, "select_step", None)
        if callable(select_step):
            select_step("choose")
        if not self._pairing_open:
            if self.pairing is not None:
                self.pairing.cancel_pairing()
                self._cancel_nearby()
        self.sheet.setVisible(self._pairing_open)
        self.machines.set_pairing_open(self._pairing_open)
        if feature_flags.PHONE_FEATURES:
            self.mobile_page.pair_button.setText(tr("Pair a phone"))
            self.mobile_page.pair_button.setAccessibleName(tr("Pair a phone"))
        self._refresh_pairing()
        if self._pairing_open:
            self._reveal_pairing_sheet()

    def _reveal_pairing_sheet(self) -> None:
        self._select_page("computers")
        self._fit_pairing_sheet(self.sheet.choose_box)

    def _fit_pairing_sheet(self, reveal=None) -> None:
        scroll = self.stack.widget(self._page_indexes["computers"])
        scroll.column_fit.fit()
        self.sheet.fit_qr(scroll.viewport().height())
        scroll.column_fit.fit()
        if reveal is not None:
            def show_target():
                target = reveal() if callable(reveal) else reveal
                if (target is not None and self._page == "computers"
                        and self._pairing_owner == "computer" and self.sheet.isVisible()
                        and target.isVisibleTo(self.sheet)):
                    scroll.column_fit.fit()
                    widgets.reveal(target)
            # Pairing can replace its result buttons before the document layout settles.
            QTimer.singleShot(1, self, show_target)

    def _queue_pairing_span(self) -> None:
        if not getattr(self, "_pairing_span_queued", False):
            self._pairing_span_queued = True
            QTimer.singleShot(1, self, self._reveal_pairing_span)

    def _reveal_pairing_span(self) -> None:
        """Keep the open step's Back control and current action together in the viewport."""
        self._pairing_span_queued = False
        sheet = self.sheet
        if not (self._page == "computers" and self._pairing_open and self._pairing_owner == "computer"
                and sheet.isVisible()):
            return
        scroll = self.stack.widget(self._page_indexes["computers"])
        scroll.column_fit.fit()
        view = scroll.viewport().height()
        document = scroll.widget()
        document.layout().activate()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        # The page title, column gutter and the step's own margins also use viewport height.
        sheet.fit_qr(max(0, view - 24))
        document.layout().activate()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)

        def edges(widget):
            top = widget.mapTo(document, QPoint()).y()
            return top, top + widget.height()

        margin = 8
        def fits(first, last):
            return edges(last)[1] - edges(first)[0] + 2 * margin <= view

        first, last = sheet.step_span(fits)
        top, bottom = edges(first)[0] - margin, edges(last)[1] + margin
        bar = scroll.verticalScrollBar()
        value = bar.value()
        lowest = bottom - view
        value = top if lowest > top else min(max(value, lowest), top)
        title = scroll.column_fit.column.layout().itemAt(0).widget()
        if title is not None:
            title_top, title_bottom = edges(title)
            if title_top < value < title_bottom:
                value = title_bottom if title_bottom <= top and bottom - title_bottom <= view else \
                    (title_top if title_top >= lowest else value)
        bar.setValue(max(0, value))

    def _mount_pairing_sheet(self, owner: str) -> None:
        old_parent = self.sheet.parentWidget()
        old_layout = old_parent.layout() if old_parent is not None else None
        if old_layout is not None:
            old_layout.removeWidget(self.sheet)
        widgets.detach_widget(self.sheet).setParent(None)
        if owner == "phone":
            parent = self.mobile_page.connection_module
            layout = parent.layout()
        else:
            layout = self._computer_pairing_layout
            parent = layout.parentWidget()
        panel = self.machines.parentWidget()
        while panel is not None and not isinstance(panel, grouped_settings.SectionPanel):
            panel = panel.parentWidget()
        page = panel.parentWidget() if owner == "computer" and panel is not None else None
        if page is not None and page.layout() is not None and page.layout().indexOf(panel) >= 0:
            self.sheet.setParent(page)
            page.layout().insertWidget(page.layout().indexOf(panel), self.sheet)
            return
        self.sheet.setParent(parent)
        if owner == "phone":
            layout.addWidget(self.sheet)
        else:
            index = next(index for index in range(layout.count())
                         if layout.itemAt(index).layout() is self.machines.rows_layout)
            layout.insertWidget(index, self.sheet)

    def _open_pairing_sheet(self) -> None:
        self._select_page("computers")
        self._close_phone_pairing()
        self._mount_pairing_sheet("computer")
        self._pairing_owner = "computer"
        self._pairing_open = True
        self.sheet.setVisible(True)
        self.machines.set_pairing_open(True)
        self._reveal_pairing_sheet()

    def _pair_phone(self) -> None:
        self._pair_mobile()

    def _start_nearby(self) -> None:
        self._open_pairing_sheet()
        select_step = getattr(self.sheet, "select_step", None)
        if callable(select_step):
            select_step("nearby")
        service = self.pairing
        if service is None:
            self.sheet.say_host(tr("Pairing is not available: this PC's settings could not be read."), "note-fault")
            return
        if service.error:
            self.sheet.say_host(tr("Pairing is not available: {error}").format(error=service.error), "note-fault")
            return
        self._cancel_code()
        self.sheet.say_host("", "note")
        try:
            service.begin_nearby()
        except pairing.PairingError as exc:
            self.sheet.say_host(tr("Nearby pairing is not available: {error}").format(error=exc), "note-fault")
        self._refresh_pairing()

    def _choose_nearby(self, machine: dict) -> None:
        service = self.pairing
        if service is None:
            return
        try:
            service.choose_nearby(machine)
        except pairing.PairingError as exc:
            self.sheet.say_host(tr("Nearby pairing could not continue: {error}").format(error=exc), "note-fault")
        self._refresh_pairing()

    def _confirm_nearby(self, sas: str, attempt: str) -> None:
        service = self.pairing
        if service is None:
            return
        try:
            service.confirm_nearby(sas, attempt)
        except pairing.PairingError as exc:
            self.sheet.say_host(tr("Nearby pairing could not continue: {error}").format(error=exc), "note-fault")
        self._refresh_pairing()

    def _cancel_nearby(self) -> None:
        service = self.pairing
        if service is not None:
            service.cancel_nearby()
            if getattr(self, "sheet", None) is not None:
                self._refresh_pairing()

    def _re_pair(self, token: str) -> None:
        entry = next((item for item in self._peer_entries if item.get("token") == token), None)
        if entry is None:
            return
        if entry.get("port") == 0 and entry.get("platform") in ("ios", "android"):
            self._close_phone_pairing()
            self._pair_mobile()
            return
        self._cancel_nearby()
        self._cancel_code()
        self._open_pairing_sheet()
        address = entry.get("host") or ""
        if self._hide_addresses():
            self.sheet.address.clear()
            self._refresh_pairing()
        discovered = (
            self._hide_addresses()
            and self.pairing is not None
            and hasattr(self.pairing, "machines")
            and any(item.get("address") == address for item in self.pairing.machines())
        )
        select_step = getattr(self.sheet, "select_step", None)
        if callable(select_step):
            select_step("code" if discovered else "address")
        if discovered:
            self.sheet._pick(address)
        else:
            self.sheet.address.setText(address)
        self.sheet.setVisible(True)
        self.machines.set_pairing_open(True)
        self._refresh_pairing()

    def _show_code(self) -> None:
        if self.pairing is None:
            self.sheet.say_host(tr("Pairing is not available: this PC's settings could not be read."), "note-fault")
            return
        if self.pairing.error:
            self.sheet.say_host(
                tr("This PC could not open a pairing connection. Go back to choose another pairing method."),
                "note-fault",
            )
            return
        self.sheet.say_host("", "note")
        self.pairing.cancel_nearby()
        try:
            self.pairing.begin_pairing()
        except pairing.PairingError as exc:
            text = (peerlist.host_outcome_text("full", None) if str(exc) == pairing.ERROR_FULL else
                    tr("Pairing could not start on this PC. Choose Back and try another method."))
            self.sheet.say_host(text, "note-fault")
            return
        self._code_address = self._pairing_address()
        self._refresh_pairing()

    def _cancel_code(self) -> None:
        if self.pairing is not None:
            self.pairing.cancel_pairing()
        self._refresh_pairing()

    def _pairing_address(self) -> str:
        """The one address worth typing on another machine: this PC's on the network that reaches the
        machine it last knew, else on the default route (WIRE.md section 6)."""
        for peer in self._peer_entries:
            try:
                address = local_address_towards(peer.get("host") or "192.0.2.1")
            except OSError:
                continue
            if address and not address.startswith(("127.", "0.")):
                return address
        return pairing.pairing_address() or ""

    def _refresh_pairing(self) -> None:
        self._sync_refresh_timer()
        if getattr(self, "_pairing_owner", "computer") == "phone":
            self._refresh_phone_codes()
            self._refresh_mobile_page_if_visible()
            return
        self.sheet.refresh_privacy()
        service = self.pairing
        if service is None:
            return
        self.sheet.set_nearby(service.nearby_status, self._shown)
        if self._pairing_open:
            self.sheet.set_machines(service.machines(), self._shown)
        code = service.code
        if code is not None:
            hide = self._hide_addresses()
            address = getattr(self, "_code_address", "") if self._code_shown else self._pairing_address()
            self._code_address = address
            rows, note = None, ""
            if hide:
                note = tr("The QR code contains this computer’s address and stays hidden while address privacy is on.")
            elif feature_flags.PAIRING_QR_VISIBLE and self._mobile_unlocked():
                text = service.qr_text(address) if address else None
                if text is not None:
                    if self._qr_cache[0] != text:
                        self._qr_cache = (text, qr_code.modules(text))
                    rows = self._qr_cache[1]
            others = () if hide else tuple(item for item in pairing.pairing_addresses() if item != address)
            where = peerlist.host_pairing_addresses(address, others, service.tcp_port, hide=hide)
            self.sheet.show_code(code, service.seconds_left, where, rows, note)
            self._code_shown = True
            return
        if not self._code_shown:
            return
        self._code_shown = False
        self.sheet.hide_code()
        outcome = service.outcome
        if outcome == "paired":
            return
        text = peerlist.host_outcome_text(outcome, service.known)
        self.sheet.say_host(text, "note-amber" if outcome == "expired" else "note-fault")

    def _pick_machine(self, machine: Optional[dict]) -> None:
        self._pairing_machine = machine
        if machine is not None and machine.get("pairing") != pairing.PAIRING_V3:
            self.sheet.say_pair(peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_VERSION), machine["name"]), "note-fault")
        else:
            self.sheet.say_pair("", "note")

    def _pair_clicked(self, machine: Optional[dict], address: str, code: str) -> None:
        service = self.pairing
        if service is None:
            self.sheet.say_pair(tr("Pairing is not available: this PC's settings could not be read."), "note-fault")
            return
        service.cancel_nearby()
        self._pairing_target = machine["name"] if machine is not None else address
        self.sheet.say_pair("", "note")
        self.sheet.busy(True)

        def work() -> None:
            try:
                entry = service.pair(machine, code) if machine is not None else service.pair_by_address(address, code)
            except Exception as exc:
                if not isinstance(exc, pairing.PairingError):
                    LOGGER.exception("Pairing failed")
                self.bridge.pair_finished.emit(None, exc)
                return
            self.bridge.pair_finished.emit(entry, None)

        threading.Thread(target=work, name="Beamer-pair", daemon=True).start()

    def _on_pair_finished(self, entry, error) -> None:
        if self._closing:
            return
        self.sheet.busy(False)
        if error is not None:
            self.sheet.say_pair(peerlist.pairing_error_text(error, self._pairing_target or tr("That computer")), "note-fault")
            return
        self.sheet.clear_code()
        label = peerlist.label_for(self.book.peers(), token=entry.get("token")) or tr("that computer")
        self.sheet.say_pair(self._shown(tr("Paired with {name}.").format(name=label)), "note-live")
        LOGGER.info("Paired with %s", label)
        self._after_peers_edit()

    def _on_paired(self, entry) -> None:
        """A machine paired with the code this PC was showing, and its entry is stored."""
        if self._closing:
            return
        self.sheet.say_host(peerlist.host_outcome_text("paired", entry), "note-live")
        self._after_peers_edit()
        if feature_flags.PHONE_FEATURES and peerlist.is_phone(entry):
            self._close_phone_pairing()
            self.pocket_pairing.hide()
            self.mobile_page.refresh()

    # -- Connection -------------------------------------------------------------------------

    def _connection_page(self, layout, current: Config) -> None:
        self._firewall_module(layout)
        privacy = widgets.Module(tr("Addresses"))
        self.address_privacy_module = privacy
        self.hide_switch = widgets.Switch(tr("Hide computer names and addresses"))
        self.hide_switch.setFont(theme.font(theme.TYPE["body"]))
        self.hide_switch.setChecked(self._hide_addresses())
        self.hide_switch.toggled.connect(self._set_hide_addresses)
        privacy.body.addWidget(self.hide_switch)
        privacy.body.addWidget(widgets.label(
            tr("Hides computer names, IP addresses and hardware addresses in Beamer and its tray or menu-bar menu."),
            "note",
            wrap=True,
        ))
        layout.addWidget(privacy)
        language = widgets.Module(tr("Language"))
        language_choice = QComboBox()
        language_choice.setAccessibleName(tr("Language"))
        language_choice.setMaximumWidth(208)
        language_choice.addItem(tr("Automatic"), "auto")
        for code, name in i18n.LANGUAGES.items():
            language_choice.addItem(core_alpha.language_name(code, name), code)
        language_choice.setCurrentIndex(language_choice.findData(current.language))
        language_choice.currentIndexChanged.connect(
            lambda index: self._set_language(language_choice.itemData(index)))
        self.language_choice = language_choice
        language.body.addWidget(widgets.FormRow(widgets.label(tr("Language"), "key"), language_choice))
        self.language_note = widgets.label(tr("Beamer changes language when it next opens."), "note", wrap=True)
        self.language_note.setVisible(False)
        language.body.addWidget(self.language_note)
        self.language_relaunch = QPushButton(tr("Relaunch Beamer"))
        self.language_relaunch.clicked.connect(self.relaunch)
        self.language_relaunch.setVisible(False)
        language.body.addWidget(self.language_relaunch, 0, Qt.AlignmentFlag.AlignLeft)
        self.language_module = language
        self._app_modules.append(language)
        module = widgets.Module(tr("This PC"))
        self.connection_module = module
        def field(caption, entry, *, balanced=True):
            # The caption is the field's buddy and its accessible name, so a screen reader and
            # Alt+letter both reach the field by what it is called.
            key = widgets.label(caption, "key")
            key.setBuddy(entry)
            entry.setAccessibleName(caption)
            row = widgets.FormRow(key, entry)
            if isinstance(entry, QLineEdit):
                row.layout().setContentsMargins(0, 8, 0, 8)
            if not balanced:
                row.setProperty("balanced_setting_rows", False)
            module.body.addWidget(row)

        # Read-only: the address that faces the machines this PC knows, which is what another machine
        # types to pair by address.
        self.host_readout = widgets.ElidingLabel(self._address_readout(self._host))
        self.host_readout.setProperty("vernier", "readout")
        self.host_readout.setAccessibleName(tr("This PC's address"))
        field(tr("This PC's address"), self.host_readout, balanced=False)
        self.port_entry = QLineEdit(str(current.port))
        self.port_entry.setReadOnly(portable_runtime.enabled())
        self.port_entry.setObjectName("listening_port")
        theme.keep_width_floor(
            self.port_entry,
            lambda: max(112, widgets.field_text_width(self.port_entry, "0123456789", 5)),
            fixed=True,
        )
        field(tr("Local listening port"), self.port_entry)
        module.body.addWidget(widgets.label(
            tr("Port 1–65535 used by this computer. Default: 24820. The port is fixed in portable mode."),
            "note", wrap=True))
        self.save_message = widgets.label("", "note", wrap=True)
        self.save_message.setVisible(False)
        module.body.addWidget(self.save_message)
        self.save_button = QPushButton(tr("Save port and reconnect"))
        self.save_button.setToolTip(tr("Saves this computer’s listening port. Portable mode uses its fixed port."))
        self.save_button.setProperty("vernier", "primary")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self.save)
        self.port_entry.returnPressed.connect(lambda: self.save_button.click() if not self.port_entry.isReadOnly() else None)
        module.body.addWidget(self.save_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(module)

    def _audio_controls(self):
        if feature_flags.AUDIO_FOLLOW_ENABLED:
            from audio_page import AudioPage
            self.audio_page = AudioPage(
                lambda: app_config.load_settings(self.config_path),
                self._save_audio_follow,
                OWN_PLATFORM,
                service=self.audio_service,
                open_computers=lambda: self._select_page('computers'),
            )
            self.audio_page.leave_paired_playback = lambda peer: self.paired_setup.leave_paired_playback(peer)
            self.audio_page.review_paired_playback = lambda peer: self.paired_setup.review_paired_playback(peer)

    def _audio_prompt_visibility(self):
        app = QApplication.instance()
        if app is None or not app.screens():
            return False, "no_window_server"
        if OWN_PLATFORM == "windows":
            try:
                if platform_parts.unlock.is_locked() is True:
                    return False, "locked_session"
            except Exception:
                pass
        return True, ""

    def _retry_deferred_audio_approval(self):
        if self._closing or self.audio_service is None:
            if hasattr(self, "_deferred_audio_timer"):
                self._deferred_audio_timer.stop()
            return
        page = getattr(self, 'audio_page', None)
        request = page.notification_request() if page is not None else None
        if request is None:
            if hasattr(self, "_deferred_audio_timer"):
                self._deferred_audio_timer.stop()
            return
        can_show, _reason = self._audio_prompt_visibility()
        if can_show:
            if hasattr(self, "_deferred_audio_timer"):
                self._deferred_audio_timer.stop()
            self._on_audio_approval(request[0])

    def _on_audio_approval(self, peer):
        if self._closing:
            return
        setup = getattr(self, "paired_setup", None)
        handled = setup and setup.follow_approval(self.audio_service, peer)
        page = getattr(self, 'audio_page', None)
        if page is not None:
            self._refresh_audio_pending()
            if handled:
                page.show_audio_prompt(self, inline=True)
                if page.isVisible():
                    page.refresh()
                return
            inline = page.isVisible() and self.isActiveWindow()
            shown = page.show_audio_prompt(self, inline=inline, visibility=self._audio_prompt_visibility)
            if inline:
                page.refresh()
            request = page.notification_request(peer=peer)
            deferred_timer = getattr(self, "_deferred_audio_timer", None)
            if request is not None and not inline and not shown:
                if deferred_timer is not None and not deferred_timer.isActive():
                    deferred_timer.start()
            elif deferred_timer is not None and deferred_timer.isActive():
                deferred_timer.stop()
            if request is None:
                if getattr(self, '_audio_notification', None) and self._audio_notification[0] == peer:
                    self._audio_notification = None
            elif shown and not inline and request[:2] != getattr(self, '_audio_notification', None):
                self._notice_page = None
                self._audio_notification = request[:2]
                self.tray.showMessage(tr('Audio'), request[2], QIcon(str(ICON_PATH)), 4000)

    def _open_audio_notification(self):
        request, self._audio_notification = self._audio_notification, None
        if request:
            self._open_audio_portal_notice(request, 'open', None)
        elif getattr(self, "_notice_page", None):
            page, self._notice_page = self._notice_page, None
            self._open_notice_page(page, None)

    def _open_notice_page(self, page, token):
        if not self._closing:
            self.show_window(page=page, activation_token=token)
            if page == "readiness" and page in self._page_ledgers:
                self._page_ledgers[page].select("access")

    def _open_audio_portal_notice(self, request, action, token):
        from core.audio_page_model import activate_audio_approval

        if self._closing or action not in ('open', 'allow', 'decline'):
            return
        allow = {'allow': True, 'decline': False}.get(action)
        if activate_audio_approval(self.audio_service, *request,
                                   lambda: self._open_audio_page(token, request[0]), allow=allow):
            self.audio_page.show_audio_prompt(self, inline=True)
            self.audio_page.refresh()

    def _on_audio_fix(self):
        page = getattr(self, 'audio_page', None)
        if self._closing or page is None:
            return
        if not self._settings_window_active() or not self.isActiveWindow():
            self._on_alert(tr('Audio'), tr('Open Audio to see what needs attention.'))
            return
        self._select_page('audio')
        page.refresh()

    def _save_audio_follow(self, raw):
        result = app_config.set_audio_follow(self.config_path, raw)
        self._window_settings(force=True)
        setup = getattr(self, "paired_setup", None)
        if setup:
            setup.audio_targets(result)
        self._audio_settings_changed()
        return result

    def _audio_settings_changed(self):
        service = getattr(self, "audio_service", None)
        if service is None or self._config is None:
            return
        settings = self._window_settings()
        caps = self._file_peer_caps(peers=settings.get("peers", []), require_files=False)
        records = [dict(entry, connected=protocol.read_id(entry.get("id")) in caps,
                        caps=caps.get(protocol.read_id(entry.get("id")), ()))
                   for entry in settings.get("peers", [])]
        setup = getattr(self, "paired_setup", None)
        service.configure(settings.get("audio_follow"), records, own_id=settings.get("machine_id"),
                          setup=setup.queue if setup else None,
                          hide_addresses=settings.get("hide_addresses", False))

    def _shown(self, text: str) -> str:
        """`text` as the window may show it: with Hide addresses on, no address in it."""
        if not self._hide_addresses():
            return text
        config = getattr(self, "_config", None)
        names = [_host_name(), getattr(config, "name", None), getattr(self, "_host", None),
                 getattr(self, "_pairing_target", None)]
        for peer in [*getattr(self, "_peer_entries", ()), getattr(self, "_pairing_machine", None) or {}]:
            names.extend(peer.get(key) for key in ("name", "label", "host", "address"))
        return pages_win.redact(text, True, names)

    def _own_display_name(self, name: str) -> str:
        return display_identity.present(name or _host_name(), "", hide=self._hide_addresses(),
                                        neutral=tr("Name hidden"))[0]

    def _address_readout(self, address: str) -> str:
        if self._hide_addresses():
            return tr("Addresses hidden")
        return address or tr("Not known yet")

    def _set_hide_addresses(self, enabled: bool) -> None:
        previous = self._hide_addresses()
        if self._config is None:
            self._kept_hide = bool(enabled)
            try:
                app_config.set_own(self.config_path, hide_addresses=self._kept_hide)
            except (ConfigError, OSError):
                LOGGER.exception("Hide addresses could not be saved")
                self._kept_hide = previous
        else:
            self._config.hide_addresses = bool(enabled)
            if not self._persist():
                self._config.hide_addresses = previous
        with QSignalBlocker(self.hide_switch):
            self.hide_switch.setChecked(self._hide_addresses())
        if self.own_name_edit.isVisible():
            self._cancel_own_rename()
        self.own_name_edit.clear()
        self.own_name_label.setText(self._own_display_name(getattr(self._config, "name", "")))
        self.host_readout.setText(self._address_readout(self._host))
        self._refresh_peers()
        self._refresh_pairing()
        self._refresh_window()
        self._refresh_tray_state()

    def _set_language(self, language: str) -> None:
        if language != "auto" and language not in i18n.LANGUAGES:
            return
        if self._config is None:
            try:
                app_config.set_own(self.config_path, language=language)
            except (ConfigError, OSError):
                LOGGER.exception("Language setting could not be saved")
                return
            self._kept_language = language
        else:
            self._config.language = language
            self._persist()
        self.language_note.setVisible(True)
        self.language_relaunch.setVisible(True)
        ledger = self._page_ledgers.get("app")
        if ledger is not None:
            ledger.refresh_states()
            ledger.select("language", reveal=False)
            ledger._open_sheet()

    def _in_use(self) -> bool:
        return bool(self.sender.redirecting or self.sender.owner is not None or self.server.driven
                    or self.file_drag is not None
                    and (self.file_drag.handing_off or self.file_drag.native_running.is_set())
                    or any(item["state"] in ("preparing", "transferring") for item in self.files.snapshot()))

    def _restart_replaced_program(self) -> None:
        if self._closing:
            return
        try:
            self.relaunch(hidden=not self.isVisible())
        except Exception:
            LOGGER.exception("Could not close cleanly for the replaced program")
            if self._closing:
                _run_exit_step("server.stop", lambda: self.server.stop())
                _run_exit_step("stop_sending", lambda: self._stop_sending())
                QApplication.quit()

    def relaunch(self, *, hidden: Optional[bool] = None) -> None:
        executable = sys.executable
        arguments = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
        if hidden is not None:
            arguments = [item for item in arguments if item != "--hidden"] + ["--hidden"] * hidden
        if "--relaunched" not in arguments:
            arguments = [*arguments, "--relaunched"]
        process = QProcess()
        process.setProgram(executable)
        process.setArguments(arguments)
        environment = QProcessEnvironment.systemEnvironment()
        if getattr(sys, "frozen", False):
            # A replacement must outlive the one-file parent's temporary extraction.
            environment.insert("PYINSTALLER_RESET_ENVIRONMENT", "1")
        process.setProcessEnvironment(environment)
        started = process.startDetached()
        if started:
            quit_reason.record("relaunch")
            self.quit()

    def save(self) -> None:
        """The Connection page's one setting is this PC's own port. It never touches a peer's entry, whose
        port is that machine's own, and it works with nothing paired."""
        try:
            port = int(self.port_entry.text().strip())
            if not 1 <= port <= 65535:
                raise ValueError
            app_config.set_own(self.config_path, port=port)
        except (TypeError, ValueError):
            self.save_message.setText(tr("port must be an integer from 1 to 65535"))
            self.save_message.setVisible(True)
            widgets.set_role(self.save_message, "note-fault")
            return
        except (ConfigError, OSError) as exc:
            LOGGER.exception("Configuration could not be saved")
            QMessageBox.critical(self, tr("Save failed"), tr(str(exc)))
            return
        self._settings_port = port
        if self._config is not None:
            config = replace(self._config, port=port)
            if self._paired:
                self._apply_config(config)
            else:
                self._config = config
        self.save_message.setText(tr("Saved."))
        self.save_message.setVisible(True)
        widgets.set_role(self.save_message, "note-live")

    @_crossing_refresh
    def _apply_config(self, config: Config) -> None:
        application_shortcuts_changed = (getattr(self._config, "application_shortcuts", {})
                                         != config.application_shortcuts)
        self._config = config
        if application_shortcuts_changed and hasattr(self, "_zoom_content"):
            self._refresh_application_shortcuts()
        set_divisor(effects.frame_divisor(config.frame_rate))
        self._settings_port = config.port
        self._same_seen = self._same_fields()
        self._design_seen = self._design_fields()
        self._apply_input_scale(config)
        if not config.edge_glow:
            self._hide_crossing()
        for check in self.same_checks.values():
            check.setEnabled(self._paired)
        if self._paired:
            self._start_receiver(config)
        self.server.peers_changed()
        self._send_paired()
        self.sender.update_config(config)
        self._configure_shake()
        configure_seams = getattr(self, "_configure_capture_seams", None)
        if callable(configure_seams):
            configure_seams(config)
        self._refresh_peers()
        setup = getattr(self, "paired_setup", None)
        if setup is not None:
            setup.migrate(self._window_settings().get("audio_follow"),
                          config.media_policy, config.media_route_mode, config.key_routes)
            setup.peer_connected()
        self.server.key_routes_changed()
        self._refresh_tray_directions()
        self._refresh_tray_machines()
        self._refresh_redirect_controls()
        if self._needs_capture():
            self._start_sending(config)
        else:
            self._stop_sending()
        self.host_readout.setText(self._address_readout(config.host))

    def _configure_capture_seams(self, config: Config) -> None:
        configure = getattr(getattr(self, "hooks", None), "configure_seams", None)
        if not callable(configure):
            return
        try:
            configure(self.sender._cached_monitors, config.crossing_resistance_px,
                      display_map=self.sender._cached_display_map, models=self.sender.zone_models)
        except Exception:
            LOGGER.exception("Could not configure X11 display seam holds")

    # -- Firewall, on Connection --------------------------------------------------------------

    def _firewall_readiness_label(self):
        if portable_runtime.enabled():
            return N_("Unavailable")
        if self._firewall_busy or self._firewall_tone is None:
            return N_("Checking")
        return N_("Ready") if self._firewall_tone == "note" else N_("Review")

    def _firewall_module(self, layout) -> None:
        title = tr("Linux firewall") if sys.platform.startswith("linux") else tr("Windows Firewall")
        module = widgets.Module(title)
        self.firewall_module = module
        self.firewall_note = widgets.label(readiness.firewall_checking(sys.platform), "note", wrap=True)
        module.body.addWidget(self.firewall_note)
        self.firewall_button = QPushButton()
        self.firewall_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.firewall_button.setEnabled(False)
        self.firewall_button.hide()
        self.firewall_button.clicked.connect(self._firewall_action)
        module.body.addWidget(self.firewall_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(module)

    def _firewall_target(self) -> tuple:
        port = self._config.port if self._config is not None else protocol.DEFAULT_PORT
        return str(Path(sys.executable).resolve()), port

    def _check_firewall(self) -> None:
        if portable_runtime.enabled():
            self.firewall_note.setText(tr(
                "Portable mode leaves Windows Firewall unchanged. Ask IT to allow this copy of Beamer.exe "
                "to send and receive TCP and UDP traffic with your trusted computers on this network. "
                "If outgoing connections are allowed, this PC can drive a reachable paired computer. "
                "Control in the other direction still needs incoming TCP connections."))
            self.firewall_button.hide()
            return
        self._run_firewall(firewall_win.status)

    def _firewall_action(self) -> None:
        if portable_runtime.enabled():
            return
        self._check_firewall()

    def _run_firewall(self, job) -> None:
        """One PowerShell at a time, off the GUI thread. A request arriving mid-run is folded
        into one further status read once the current one finishes."""
        if self._closing:
            return
        if self._firewall_busy:
            self._firewall_again = True
            return
        self._firewall_busy = True
        self.firewall_note.setText(readiness.firewall_checking(sys.platform))
        widgets.set_role(self.firewall_note, "note")
        self.firewall_button.setEnabled(False)
        self.firewall_button.hide()
        self._refresh_setup_card()
        self._request_window_refresh()
        exe, port = self._firewall_target()

        def work():
            try:
                result = job(exe, port)
            except Exception as exc:
                LOGGER.exception("Firewall job failed")
                result = firewall_win.FirewallStatus(port, False, False, (), (), False, (), firewall_win.is_elevated(), error=tr("the change failed: {error}").format(error=exc))
            self.bridge.firewall.emit(result)

        threading.Thread(target=work, name="Beamer-firewall", daemon=True).start()

    def _on_firewall(self, status) -> None:
        if portable_runtime.enabled():
            return
        self._firewall_busy = False
        if self._closing:
            return
        self._firewall_status = status
        advice = firewall_win.advise(status)
        self._firewall_advice = advice
        self.firewall_note.setText(advice.sentence)
        if status.error:
            tone = "note-fault"
        elif (not status.blocked and status.allowed and status.covered
              and status.pairing_allowed and status.pairing_covered
              and status.pairing_tcp_allowed and status.pairing_tcp_covered):
            tone = "note"
        else:
            tone = "note-amber"
        # Every action now rechecks; the sidebar reflects rule coverage, not button wording.
        self._firewall_tone = tone
        widgets.set_role(self.firewall_note, tone)
        self.firewall_button.setText(advice.button)
        self.firewall_button.setEnabled(advice.action is not None)
        # Advice with no action (Linux, which Beamer cannot check) has nothing to retry: a
        # permanently disabled "Check again" read as a check that might yet run.
        self.firewall_button.setVisible(advice.action is not None)
        self._refresh_setup_card()
        if hasattr(self, "_refresh_tray_state"):
            self._refresh_tray_state()
        if self._firewall_again:
            self._firewall_again = False
            self._check_firewall()
            return

    # -- theming, tray, lifecycle ------------------------------------------------------------

    def _apply_theme(self) -> None:
        theme.apply_window_appearance(self)
        theme.watch_parentless_windows(self)
        if getattr(self, "_theme_prewarm_armed", False):
            self._schedule_theme_prewarm()
        for window in QApplication.topLevelWidgets():
            if window is self or not window.isVisible():
                continue
            if window.parentWidget() is None and window.property("beamer_theme_window"):
                theme.apply_parentless_window_appearance(window)
            elif window.parentWidget() is self:
                theme.apply_window_appearance(window)
        self._apply_title_bar()
        if hasattr(self, "same_master_switch"):
            self._same_controls_seen = None
            self._show_same()

    def _schedule_theme_prewarm(self) -> None:
        """Theme the pages not yet shown while the app is idle, a few milliseconds at a time.

        A colour change reaches only visible widgets; a hidden page's widgets are restyled on its
        first show, 55-80 ms of a cold switch. Restyling is stamped per
        widget, so pages already shown are skipped and the timer stops once every page is done."""
        timer = getattr(self, "_theme_prewarm_timer", None)
        if timer is None:
            timer = self._theme_prewarm_timer = QTimer(self)
            timer.setInterval(15)
            timer.timeout.connect(self._theme_prewarm_step)
            delay = self._theme_prewarm_delay = QTimer(self)
            delay.setSingleShot(True)
            delay.setInterval(2000)
            delay.timeout.connect(self._begin_theme_prewarm)
        timer.stop()
        self._theme_prewarm_queue = None
        self._theme_prewarm_delay.start()

    def _begin_theme_prewarm(self) -> None:
        # Begun by hand (the harness, tests), the pending delay must not begin it a second time.
        delay = getattr(self, "_theme_prewarm_delay", None)
        if delay is not None:
            delay.stop()
        stack = getattr(self, "stack", None)
        if stack is None or getattr(self, "_beamer_appearance", None) is None:
            return
        # Pages not showing include the current one while the window is closed to the tray.
        self._theme_prewarm_queue = [
            [page, [page, *page.findChildren(QWidget)]]
            for page in (stack.widget(index) for index in range(stack.count()))
            if not page.isVisible()]
        self._theme_prewarm_timer.start()

    def _settle_prewarmed_page(self, page) -> None:
        """Do once, idle and hidden, what a page's first visit does anyway.

        A first visit balances the page's switch rows and selects the first record, then
        measures the register, drawer and column several times over, taking 270-560 ms.
        The selection runs without the window's callback; _select_page sets the inspector from
        the active record when the page is visited, as it does for a page already selected."""
        column_fits = [widget.column_fit for widget in (page, *page.findChildren(QScrollArea))
                       if hasattr(widget, "column_fit")]
        if not column_fits or page.isVisible():
            return
        key = next((key for key, index in self._page_indexes.items() if self.stack.widget(index) is page), None)
        if key not in ("crossing", "design"):
            from list_rows import balance_switches
            balance_switches(page)
        ledger = self.features_page if key == "features" else self._page_ledgers.get(key)
        if isinstance(ledger, feature_ledger.CapabilityLedgerPage) or (key == "crossing" and ledger is not None):
            callback = "on_select" if key == "crossing" else "_on_select"
            on_select = getattr(ledger, callback)
            setattr(ledger, callback, lambda _key: None)
            try:
                ledger.refresh_states()
                if key != "crossing":
                    ledger.collapse_all()
                if (ledger._active_capability is None and ledger._records
                        and (key != "mobile" or self._mobile_unlocked())):
                    ledger.select(ledger._records[0][1].key, reveal=False)
            finally:
                setattr(ledger, callback, on_select)
        prepare = getattr(self, "_prepare_design_stage", None) if key == "design" else None
        for column_fit in column_fits:
            column_fit.settle_hidden(prepare)

    def _theme_prewarm_step(self) -> None:
        import shiboken6
        queue = self._theme_prewarm_queue or []
        appearance = self._beamer_appearance
        deadline = time.perf_counter() + 0.008
        while queue and time.perf_counter() < deadline:
            page, remaining = queue[-1]
            if not remaining:
                queue.pop()
                if shiboken6.isValid(page):
                    self._settle_prewarmed_page(page)
                break
            widget = remaining.pop()
            if shiboken6.isValid(widget):
                appearance.refresh(widget)
        if not queue:
            self._theme_prewarm_timer.stop()
            self._theme_prewarm_queue = None

    def _apply_title_bar(self) -> None:
        """Paint the native title bar in the Vernier ground instead of the user's Windows accent
        colour. Cosmetic only: any failure (older Windows without the attributes, missing dwmapi,
        etc.) is swallowed so the window still opens."""
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
        except Exception:
            LOGGER.debug("Title bar styling failed", exc_info=True)
            return
        theme.apply_titlebar(hwnd)

    def _apply_appearance(self, choice: Optional[str] = None) -> None:
        """Brings the window to the palette the appearance setting and Windows ask for.
        Called for the control's own choice, on load, and by
        theme.watch_system whenever Windows' own light or dark setting changes while open."""
        if choice is None:
            choice = self.appearance_choice.value if hasattr(self, "appearance_choice") else None
        if choice is None:
            choice = self._config.appearance if self._config is not None else "system"
        dark = theme.wants_dark(choice, theme.system_dark())
        if not theme.set_dark(dark):
            return
        self._apply_theme()

    def _attach_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        self._tray_icon_key = None
        self.tray.messageClicked.connect(self._open_audio_notification)
        self._refresh_tray_icon()
        self.tray.setToolTip(self._drive_status())
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self._on_tray_activated)

    def _build_tray(self) -> None:
        self._audio_notification = None
        self.tray_menu = menu = QMenu(self)
        self._tray_presence = DesktopPresence()
        self.connection_action = add_tray_action(menu)
        self.connection_action.setEnabled(False)
        self.status_action = add_tray_action(menu)
        self.status_action.setEnabled(False)
        self.audio_status_action = add_tray_action(menu)
        self.audio_status_action.setEnabled(False)
        self.audio_status_action.setVisible(feature_flags.AUDIO_FOLLOW_ENABLED)
        from core.audio_page_model import PENDING_AUDIO_CAPTION
        self.audio_request_action = add_tray_action(
            menu, tr(PENDING_AUDIO_CAPTION), lambda _checked: self._open_audio_page())
        self.audio_request_action.setIcon(pending_audio_icon())
        self.audio_request_action.setIconVisibleInMenu(True)
        self.audio_request_action.setVisible(False)
        self.header_action = add_tray_action(menu, tr("Beamer {version}").format(version=VERSION), self.open_update)
        self.header_action.setVisible(False)
        self.header_action.setEnabled(False)
        add_tray_action(menu, separator=True)
        audio_end = add_tray_action(menu, separator=True)
        audio_end.setVisible(feature_flags.AUDIO_FOLLOW_ENABLED)
        self._tray_audio_actions = AudioActions(menu, audio_end, self._apply_tray_audio, self._shown)

        self.bring_back_action = add_tray_action(menu, tr("Bring input back"), self._bring_input_back)
        self.redirect_action = add_tray_action(menu, tr("Send input"))
        self.send_input_menu = add_tray_submenu(menu, tr("Send input"))
        self.machine_actions = {}
        self.pause_action = add_tray_action(menu, tr("Pause crossing"), self.toggle_pause)
        if feature_flags.LOCK_ALL_ENABLED:
            add_tray_action(menu, tr("Lock all computers"),
                lambda _checked=False: self.research_control.lock_all())
        if feature_flags.PRESENTER_LENS_ENABLED:
            self.lens_action = QAction(tr("Magnify the pointer"), menu)
            menu.addAction(self.lens_action)
            self.lens_action.triggered.connect(lambda _checked=False: self.research.set_enabled(
                not bool(self.research._presenter and self.research._presenter.active)))
        self.profile_menu = add_tray_submenu(menu, tr("Profile"))
        self._tray_profile_actions = {}
        self._tray_profile_group = QActionGroup(self.profile_menu)
        self._tray_profile_group.setExclusive(True)
        self.input_menu = add_tray_submenu(menu, tr("Input permissions"))
        # One tick per direction, each the same switch the Overview page shows, so either
        # direction can be turned off while the other keeps working and the two never disagree.
        self.send_action = add_tray_action(self.input_menu, peerlist.tray_permission_caption("send", 0),
                                           lambda on: self._set_every_peer("send", on))
        self.send_action.setCheckable(True)
        self.drive_action = add_tray_action(self.input_menu, peerlist.tray_permission_caption("allow_drive", 0),
                                            lambda on: self._set_every_peer("allow_drive", on))
        self.drive_action.setCheckable(True)
        add_tray_action(menu, separator=True)
        self.open_action = add_tray_action(menu, tr("Open Overview"), self._open_tray_overview)
        add_tray_action(menu, tr("Open Crossing Map"), self._open_tray_map)
        self.computers_menu = add_tray_submenu(menu, tr("Computers"))
        self._tray_computer_actions = {}
        self._tray_computer_separator = add_tray_action(self.computers_menu, separator=True)
        add_tray_action(self.computers_menu, tr("Open Computers"),
            lambda _checked=False: self.show_window(page="computers"))
        add_tray_action(self.computers_menu, tr("Pair a computer…"), self._pair_from_tray)
        if feature_flags.PHONE_FEATURES:
            add_tray_action(menu, tr("Open Mobile"), lambda _checked=False: self.show_window(page="mobile"))
        support_menu = self.support_menu = add_tray_submenu(menu, tr("Support"))
        add_tray_action(support_menu, tr("Open log folder"), self.open_log_folder)
        add_tray_action(support_menu, tr("Reload settings from disk"), self.reload_config)
        add_tray_action(support_menu, tr("About Beamer"), self.show_about)
        add_tray_action(menu, separator=True)
        add_tray_action(menu, tr("Quit Beamer"), lambda _checked=False: (quit_reason.record("tray"), self.quit()))
        self._attach_tray()
        self._tray_refresh_timer = QTimer(menu)
        self._tray_refresh_timer.setInterval(250)
        self._tray_refresh_timer.timeout.connect(self._refresh_tray_menu)
        menu.aboutToShow.connect(self._open_tray_menu)
        menu.aboutToHide.connect(self._tray_refresh_timer.stop)
        self._refresh_tray_menu(rebuild=True)
        self._refresh_redirect_controls()
        self.tray.setVisible(self.tray_shown())
        self._refresh_close_footer()
        self._refresh_tray_state()

    def _open_tray_menu(self) -> None:
        if self._closing:
            return
        self._window_settings(check_disk=True)
        self._refresh_tray_menu(rebuild=True)
        self._tray_refresh_timer.start()

    def _refresh_tray_menu(self, *, rebuild=False) -> None:
        if self._closing:
            return
        settings = self._window_settings()
        self._refresh_tray_directions(peers=settings.get("peers", ()))
        self._refresh_tray_machines(settings, rebuild=rebuild)
        self._refresh_tray_profiles(settings, rebuild=rebuild)
        self._refresh_pause_controls()
        if rebuild:
            self.open_action.setText(tr("Set up Beamer…") if self._setup_open() else tr("Open Overview"))
        if feature_flags.AUDIO_FOLLOW_ENABLED:
            self._refresh_audio_pending()
            status, rows = audio_menu(settings, self.audio_service, self._tray_online())
            set_menu_caption(self.tray_menu, self.audio_status_action, self._shown(status))
            if rebuild:
                self._tray_audio_actions.rebuild(rows)
            else:
                self._tray_audio_actions.refresh(rows)

    def _refresh_audio_pending(self):
        page = getattr(self, 'audio_page', None)
        pending = page is not None and page.notification_request() is not None
        self.sidebar.set_audio_pending(pending)
        if hasattr(self, 'audio_request_action'):
            self.audio_request_action.setVisible(pending)

    def _open_audio_page(self, token=None, peer=None):
        self.audio_page.automatic.approval_peer = peer
        self.show_window(activation_token=token, page='audio')
        self.stack.currentWidget().verticalScrollBar().setValue(0)

    def _apply_tray_audio(self, action, value):
        if action == "audio_settings":
            self.show_window(page="audio")
            return
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.config_path)
                apply_audio_action(settings, self.audio_service, self._tray_online(), action, value,
                                   self._save_audio_follow)
        except (ConfigError, OSError):
            LOGGER.exception("The audio setting could not be saved")
        self._refresh_tray_menu()
        if hasattr(self, "audio_page") and self.audio_page.isVisible():
            self.audio_page.refresh()

    def _refresh_tray_computers(self, labels, online, rebuild) -> None:
        if rebuild or not self._tray_refresh_timer.isActive():
            if list(self._tray_computer_actions) != list(labels):
                for action in self._tray_computer_actions.values():
                    self.computers_menu.removeAction(action)
                    action.deleteLater()
                self._tray_computer_actions = {}
                for ident in labels:
                    action = QAction(self.computers_menu)
                    action.triggered.connect(lambda _checked=False, key=ident: self._open_tray_computer(key))
                    self.computers_menu.insertAction(self._tray_computer_separator, action)
                    self._tray_computer_actions[ident] = action
            self._tray_computer_separator.setVisible(bool(labels))
        for ident, action in self._tray_computer_actions.items():
            action.setEnabled(ident in labels)
            if ident in labels:
                state = tr("Connected") if protocol.read_id(ident) in online else tr("Offline")
                set_menu_caption(self.computers_menu, action,
                                 tr("{name} · {state}").format(name=labels[ident], state=state))

    def _open_tray_overview(self):
        self.show_window(page=self._opening_page("overview"))

    def _open_tray_map(self):
        self.show_window(page="crossing")
        self._focus_crossing_layout()

    def _open_tray_computer(self, ident):
        try:
            settings = app_config.load_settings(self.config_path)
        except (ConfigError, OSError):
            return
        if ident not in desktop_labels(settings):
            return
        token = next(entry["token"] for entry in settings["peers"] if entry.get("id") == ident)
        self.show_window(page="computers")
        row = self.machines.rows.get(token)
        if row is not None:
            widgets.reveal(row)

    def _pair_from_tray(self):
        self.show_window(page="computers")
        self._open_pairing_sheet()

    def _refresh_tray_profiles(self, settings=None, *, rebuild=False) -> None:
        if self._closing or not hasattr(self, "profile_menu"):
            return
        entries = []
        active = None
        try:
            if self._config is not None:
                settings = app_config.load_settings(self.config_path) if settings is None else settings
                entries = profiles.profile_list(settings)
                active = profiles.active_id(settings)
        except (ConfigError, OSError):
            pass
        labels = {entry["id"]: self._shown(profiles.profile_label(entry)) for entry in entries} if len(entries) >= 2 else {}
        if rebuild or not self._tray_refresh_timer.isActive():
            self.profile_menu.menuAction().setVisible(bool(labels))
            if list(self._tray_profile_actions) != list(labels):
                for action in self._tray_profile_actions.values():
                    self._tray_profile_group.removeAction(action)
                    self.profile_menu.removeAction(action)
                    action.deleteLater()
                self._tray_profile_actions = {}
                for ident in labels:
                    action = add_tray_action(self.profile_menu)
                    action.setCheckable(True)
                    self._tray_profile_group.addAction(action)
                    action.triggered.connect(lambda _checked=False, key=ident: self._switch_tray_profile(key))
                    self._tray_profile_actions[ident] = action
        if labels:
            set_menu_caption(self.tray_menu, self.profile_menu.menuAction(),
                             tr("Active profile: {name}").format(name=labels.get(active, profiles.profile_label(None))))
        self.profile_menu.setEnabled(bool(labels))
        for ident, action in self._tray_profile_actions.items():
            action.setEnabled(ident in labels)
            if ident in labels:
                set_menu_caption(self.profile_menu, action, labels[ident])
            action.setChecked(ident == active)

    def _switch_tray_profile(self, profile_id: str) -> None:
        self._profile_event(crossing_state.switch_profile, profile_id)

    def reload_config(self) -> None:
        """Re-reads settings.json, for the times it was edited outside the window, and shows it."""
        try:
            config = load_config(self.config_path, unpaired_ok=True)
        except (ConfigError, OSError) as exc:
            LOGGER.warning("Configuration not reloaded: %s", exc)
            self._on_alert("Beamer", tr("Could not reload the configuration: {error}").format(error=exc))
            return
        self._host = config.host
        self._paired = bool(self.book.peers())
        self._apply_config(config)
        self._configure_trigger(config)
        self._reflect_config(config)
        LOGGER.info("Configuration reloaded from %s", self.config_path)

    @_crossing_refresh
    def _reflect_config(self, config: Config, *, profile_only=False) -> None:
        """Every control on every page set from `config`, without any of them saving back."""
        self._reflect_sidebar_layout(config.sidebar_by_task)
        set_divisor(effects.frame_divisor(config.frame_rate))
        for box in (self.dragging_switch, self.hold_switch, self.glow_toggle,
                    self.landing_toggle, self.tray_switch, self.tray_response_switch, self.pointer_switch,
                    self.resistance_slider, self.double_tap_slider,
                    self.own_screens_switch, self.own_screens_strip,
                    self.own_screens_drag_bypass_switch,
                    self.headless_viewer_switch, self.escape_home_switch,
                    self.keyboard_sync_switch, self.shared_pointer_switch):
            box.blockSignals(True)
        try:
            self.tray_switch.setChecked(config.show_in_tray)
            self.tray_response_switch.setChecked(config.tray_response_time)
            self.tray_response_counter.set_enabled(config.tray_response_time)
            self._refresh_tray_state()
            self.tray.setVisible(self.tray_shown())
            self._refresh_close_footer()
            self.pointer_switch.setChecked(config.hide_idle_pointer)
            self.dragging_switch.setChecked(config.block_while_dragging)
            self.hold_switch.setChecked(config.hold_full_screen)
            self.glow_toggle.setChecked(config.edge_glow)
            self.landing_toggle.setChecked(config.shortcut_arrival)
            self.switch_style_choice.set_value(config.shortcut_arrival_style)
            self.resistance_slider.setValue(config.crossing_resistance_px)
            self.double_tap_slider.setValue(config.double_tap_ms)
            self.own_screens_switch.setChecked(config.own_screens_resistance)
            self.own_screens_strip.setValue(config.crossing_resistance_px)
            self.own_screens_drag_bypass_switch.setChecked(config.own_screens_drag_bypass)
            self.headless_viewer_switch.setChecked(config.headless_viewer_enabled)
            self.escape_home_switch.setChecked(config.escape_home)
            self.keyboard_sync_switch.setChecked(config.sync_keyboard_layout)
            self.shared_pointer_switch.setChecked(config.shared_pointer_mode)
        finally:
            for box in (self.dragging_switch, self.hold_switch, self.glow_toggle,
                        self.landing_toggle, self.tray_switch, self.tray_response_switch, self.pointer_switch,
                        self.resistance_slider, self.double_tap_slider,
                        self.own_screens_switch, self.own_screens_strip,
                        self.own_screens_drag_bypass_switch,
                        self.headless_viewer_switch, self.escape_home_switch,
                        self.keyboard_sync_switch, self.shared_pointer_switch):
                box.blockSignals(False)
        self._crossing_text(self.resistance_readout, f"{config.crossing_resistance_px} px")
        self._crossing_text(self.double_tap_readout, f"{config.double_tap_ms} ms")
        self.resistance_strip.set_value(config.crossing_resistance_px)
        self.own_screens_readout.setText(
            tr("Shared resistance: {value} px").format(value=config.crossing_resistance_px))
        self.own_screens_strip.setVisible(bool(config.own_screens_resistance))
        self.own_screens_readout.setVisible(bool(config.own_screens_resistance))
        motion.set_shown(self.double_tap_row, config.trigger_style != "hold", fade=False)
        self.trigger_recorder.set_title(key_names.shown(TRIGGER_KEYS.get(config.trigger_key, config.trigger_key)))
        self.trigger_style_choice.set_value(config.trigger_style)
        if hasattr(self, "home_chord_recorder"):
            self.home_chord_recorder.set_value(config.home_chord)
        self._update_style_hint(config.trigger_style)
        self.modifier_choice.set_value(config.modifier_style)
        if getattr(self, "crossing_modifier_choice", None) is not None:
            self.crossing_modifier_choice.set_value(config.crossing_modifier)
        self.input_mode_choice.set_value(config.input_mode)
        self.modifier_note.setText(tr(MODIFIER_NOTES[config.modifier_style]))
        self.glow_style_choice.set_value(config.glow_style)
        self.glow_style_choice.set_favourites(config.style_favourites["crossing"])
        self.switch_style_choice.set_favourites(config.style_favourites["switch"])
        incoming_colours = {"crossing": config.glow_colour,
                            "switch": config.glow_colour if config.shortcut_colour == "match" else config.shortcut_colour}
        for scope, value in incoming_colours.items():
            if value != self._colour_values[scope]:
                self._colour_modes[scope] = "custom" if custom_colours.valid(value) and value not in self.glow_colour_choice.values else "packs"
        self._colour_values.update(incoming_colours)
        self.glow_colour_choice._mode = self._colour_modes["switch" if self._design_scope == "switch" else "crossing"]
        self.shortcut_colour_match.blockSignals(True)
        self.shortcut_colour_match.setChecked(config.shortcut_colour == "match")
        self.shortcut_colour_match.blockSignals(False)
        self._reflect_custom_colour(self._colour_values["switch" if self._design_scope == "switch" else "crossing"])
        self.length_choice.set_numeric(config.effect_pace)
        self.size_choice.set_numeric(config.effect_size_fraction)
        self.frame_rate_choice.set_value(config.frame_rate)
        self.shuffle_styles_toggle.blockSignals(True)
        self.shuffle_styles_toggle.setChecked(any((config.surprise_style, config.surprise_colour,
                                                   config.surprise_size, config.surprise_length)))
        self.shuffle_styles_toggle.blockSignals(False)
        self._playlist_shuffle_styles = (list(config.surprise_styles)
                                        if config.surprise_style_pool == "selected" else None)
        self._auditioned_effect = None
        self._reflect_look()
        if hasattr(self, "cursor_centering_choice"):
            self.cursor_centering_choice.set_value(config.cursor_centering)
        if hasattr(self, "centre_pointer_on_leave_switch"):
            with QSignalBlocker(self.centre_pointer_on_leave_switch):
                self.centre_pointer_on_leave_switch.setChecked(config.centre_pointer_on_leave)
        if hasattr(self, "crossing_exclusions"):
            exclusions_timer = getattr(self, "_crossing_exclusions_timer", None)
            if (not self.crossing_exclusions.hasFocus() and not getattr(self, "_crossing_exclusions_unsaved", False)
                    and (exclusions_timer is None or not exclusions_timer.isActive())):
                with QSignalBlocker(self.crossing_exclusions):
                    self.crossing_exclusions.setText(", ".join(config.crossing_excluded_apps))
                    self.crossing_exclusions.setCursorPosition(0)
        if hasattr(self, "ui_font_choice"):
            self._show_text_choice(self.ui_font_choice, ui_font.normalise(config.ui_font))
            self._show_text_choice(self.ui_text_size_choice, ui_text_size.normalise(config.ui_text_size))
            self._apply_ui_text(config.ui_font, config.ui_text_size)
        self.appearance_choice.set_value(config.appearance)
        self.design_appearance_choice.set_value(config.appearance)
        self._apply_appearance(config.appearance)
        self._reflect_ways()
        self._show_ignored(list(config.ignored_inputs))
        for key, slider in self.speed_sliders.items():
            slider.blockSignals(True)
            slider.setValue(round(getattr(config, key) * 100))
            slider.blockSignals(False)
            self.speed_readouts[key].setText(f"{slider.value()}%")
        for switch, value in ((self.reverse_scroll_switch, config.reverse_scroll),
                              (self.updates_switch, config.check_updates),
                              (self.hide_switch, config.hide_addresses)):
            switch.blockSignals(True)
            switch.setChecked(value)
            switch.blockSignals(False)
        self.host_readout.setText(self._address_readout(config.host))
        if not profile_only:
            self.port_entry.setText(str(config.port))
        if hasattr(self, "clipboard_privacy"):
            if profile_only:
                self.clipboard_privacy.reflect_profile(config)
            else:
                self.clipboard_privacy.refresh(config)
            self.files_page.reflect_settings(config)
        if hasattr(self, "mobile_page"):
            self.mobile_page.refresh()
        self._refresh_peers()
        if config is not self._config:
            self._refresh_key_routes(config=config)
        if self._design_scope == "crossing" and self._selected_design_crossing is not None:
            self._design_target_changed(None)

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def start(self) -> None:
        self._theme_prewarm_armed = True
        self._schedule_theme_prewarm()
        self.update_checker.start()
        self._listen()
        self._sync_mobile_services()

    def _listen(self) -> None:
        if self._closing or not self._session_in_front:
            return
        if self.pairing is not None:
            self.pairing.start()
        if sys.platform == "win32" and self._input_controller_blocked:
            self._input_controller_release = _claim_input_controller()
            if self._input_controller_release is None:
                self._set_status(ServerState.ERROR, tr("Another Beamer copy controls input on this PC. Quit it to use input in this copy."))
                QTimer.singleShot(1000, self._listen)
                return
            self._input_controller_blocked = False
            self._idle_pointer = self._make_idle_pointer()
        if self._config is not None and self._paired:
            self._start_receiver(self._config)
            self._start_sending(self._config)
            # Wayland's remote control session, opened now so the desktop asks while someone is at
            # this machine; the clipboard rides on it.
            start_injector = getattr(platform_parts.injector, "start", None)
            if start_injector is not None:
                start_injector()
        elif self._config is not None and self._needs_capture():
            self._start_sending(self._config)
        # After the rules, so the firewall module reads what start() just wrote, and with no config
        # the receiver never starts, so nothing else would ever read it.
        self._check_firewall()

    def _check_input_controller(self):
        if (self._closing or not portable_runtime.enabled()
                or not self._input_controller_release or not _installed_instance_running()):
            return
        # A legacy installed copy does not know the shared lease. Yield before the next
        # refresh rather than letting its hooks and this copy's hooks keep running together.
        self._input_controller_blocked = True
        self.server.stop()
        self._stop_sending()
        release, self._input_controller_release = self._input_controller_release, None
        release()
        self._listen()

    def _configure_trigger(self, config: Config) -> None:
        self._trigger.configure(config.trigger_key, config.trigger_style, config.double_tap_ms)

    def _start_receiver(self, config: Config) -> None:
        self.portal_feature.runtime.set_enabled(feature_flags.live_portals_enabled(config.portal_peek_enabled))
        if getattr(self, "_input_controller_blocked", False) or not getattr(self, "_session_in_front", True):
            return
        if self.server.listening and self._receiver_port != config.port:
            self.server.stop()
        self._receiver_port = config.port
        self.server.start(config.port)

    def _start_sending(self, config: Config) -> None:
        """Start the hooks for peer sending or local-screen seam control."""
        self.portal_feature.runtime.set_enabled(feature_flags.live_portals_enabled(config.portal_peek_enabled))
        if getattr(self, "_input_controller_blocked", False) or not getattr(self, "_session_in_front", True):
            return
        if not self._needs_capture():
            return
        self._configure_trigger(config)
        self._configure_shake()
        configure_escape = getattr(self, "_configure_escape_home", None)
        if callable(configure_escape):
            configure_escape()
        try:
            self.hooks.start()
        except Exception:
            LOGGER.exception("The input hooks could not be installed")
            self._sending_detail = tr("Beamer could not access this keyboard and mouse. Restart Beamer to try again.")
            self.bridge.alert.emit("Beamer", self._sending_detail)
            return
        self.sender.start(config)

    def _capture_stopped(self, error: BaseException) -> None:
        """On the capture thread, when capture ended on its own (the X server gone, a stalled
        thread's connection ended, the desktop refusing or ending a portal session): nothing holds
        this machine's keyboard any more, so input comes home rather than staying on a peer no key
        can reach. A portal's error carries the whole sentence."""
        self.server.cancel_key_routes()
        self.sender.set_redirecting(False)
        sentence = getattr(error, "sentence", None)
        if sentence not in (tr(peerlist.CAPTURE_CLOSED), tr(peerlist.CAPTURE_REFUSED)):
            sentence = tr("Beamer lost access to this keyboard and mouse. Restart Beamer to try again.")
        self.bridge.alert.emit("Beamer", sentence)

    def _beam_context(self) -> Optional[CaptureContext]:
        identity = self._identity()
        source = identity.get("id") if identity else None
        if source is None:
            return None
        source_id = protocol.id_text(source)
        owner = self.sender.owner
        destination_id = protocol.id_text(owner) if owner is not None else source_id
        pointer = getattr(self.hooks, "pointer_position", lambda: None)()
        if pointer is None:
            return None
        route = int(self.sender._owner.route) if self.sender._owner is not None else 0
        revision = 0
        if owner is None:
            endpoint = getattr(self, "beam_endpoint", None)
            if endpoint is not None:
                revision = int(endpoint.store.collection_revision)
        else:
            link = self.sender.links._link(owner)
            client = getattr(link, "beam_client", None)
            menu = client.menu if client is not None else None
            if menu is None:
                return None
            revision = int(menu["collection_revision"])
        return CaptureContext(source_id, destination_id, route, revision,
                              (float(pointer[0]), float(pointer[1])))

    def _beam_held_inputs(self):
        return tuple(self.sender._keys_down) + tuple(self.sender._buttons_held)

    def _beam_result(self, result) -> None:
        endpoint = self.beam_endpoint
        if self._config is not None and not self._config.beam_show_feedback:
            self._dispatch_beam_result(result)
            return
        destination = tr('On this computer')
        if result.context is not None and result.context.destination_id != (self._config.machine_id if self._config else None):
            destination = next((entry.get('name') or tr('Current remote computer') for entry in self._peer_entries
                                if entry.get('id') == result.context.destination_id), tr('Current remote computer'))
        if result.shape:
            if endpoint is not None and endpoint.runtime is not None:
                text = tr('Gesture recognised: {shape}.').format(shape=result.shape)
                if (result.context is not None and result.context.destination_id == endpoint.store.owner_id
                        and not endpoint.runtime.local_set_id):
                    text += ' ' + tr('Choose a set in Settings → Beam to use local gestures.')
            else:
                text = tr('Gesture recognised: {shape}; execution is unavailable in this build.').format(shape=result.shape)
            self.bridge.beam_feedback.emit(destination + ': ' + text)
        elif result.event.value == "no_match":
            self.bridge.beam_feedback.emit(tr("No Beam gesture recognised."))
        elif result.event.value == 'armed':
            self.bridge.beam_feedback.emit(destination + ': ' + tr('Beam armed. Draw, then release; Cancel stops capture.'))
        elif result.event.value == 'cancelled':
            self.bridge.beam_feedback.emit(tr('Beam cancelled. No action ran.'))
        LOGGER.info("Beam capture %s%s", result.event.value,
                    f" ({result.shape})" if result.shape else "")
        self._dispatch_beam_result(result)

    def _beam_execution_status(self, status):
        if self._config is None or self._config.beam_show_feedback:
            from core.beam_source import run_feedback
            self.bridge.beam_feedback.emit(tr(run_feedback(status)))

    def _dispatch_beam_result(self, result):
        endpoint = self.beam_endpoint
        if result.shape and endpoint is not None and endpoint.runtime is not None:
            status = endpoint.runtime.dispatch_capture(result, self._beam_context, send_remote=self._send_beam_capture,
                complete=lambda completed: self._beam_execution_status(completed.status))
            if status != 'accepted': self._beam_execution_status(status)

    def _send_beam_capture(self, result):
        peer = protocol.read_id(result.context.destination_id)
        link = self.sender.links._link(peer)
        client = getattr(link, 'beam_client', None)
        message = self.beam_endpoint.runtime.remote_request(result, client.menu if client is not None else None,
            capability=client.capability if client is not None else None)
        return 'accepted' if message is not None and self.sender.send_to(peer, message) else 'unsupported_context'

    def _beam_native_action(self, action):
        from core.beam_runner import RunAbort
        if action == 'show_action_list':
            self._select_page('beam')
            self.show_window()
        elif action == 'pause_crossing_feedback':
            self.beam_feedback_paused = True
        elif action == 'resume_crossing_feedback':
            self.beam_feedback_paused = False
        elif action == 'return_home':
            if self.sender.redirecting or self.server.driven:
                raise RunAbort('unsupported_context')
        else:
            raise RunAbort('unsupported_context')

    def _beam_capture_epoch(self):
        endpoint = getattr(self, 'beam_endpoint', None)
        return endpoint.runtime.capture_epoch() if endpoint is not None and endpoint.runtime is not None else None

    def _beam_physical(self, kind=None, name=None, down=None):
        endpoint = self.beam_endpoint
        if endpoint is not None and endpoint.runtime is not None:
            endpoint.runtime.physical_input(kind, name, down)

    def _beam_input_fenced(self):
        endpoint = getattr(self, 'beam_endpoint', None)
        return bool(endpoint is not None and endpoint.runtime is not None and endpoint.runtime.input_fenced)

    def _beam_own_motion(self, dx, dy, before):
        return False if self._beam_input_fenced() else self.sender.on_own_screen_motion(dx, dy, before)

    def _beam_seam(self, x, y, before=None):
        return None if self._beam_input_fenced() else self.sender.seam_clip_position(x, y, before=before)

    def _on_hook_motion(self, dx: int, dy: int) -> None:
        self._beam_physical()
        if self._beam_input_fenced(): return
        capture = self._beam_capture
        if capture is not None and capture.motion(dx, dy):
            return
        self.sender.on_motion(dx, dy)

    def _on_hook_mouse(self, message: int, x: int, y: int, mouse_data: int) -> bool:
        """Every mouse message, on the hook thread: what Windows said becomes the sender's neutral
        call. True when the event belongs to a peer and Windows must not see it."""
        event = capture_win.mouse_event(message, mouse_data)
        if event is None:
            return False
        if event[0] == "button":
            self._beam_physical('button', event[1], event[2])
            if self._beam_input_fenced(): return False
            capture = self._beam_capture
            if capture is not None and capture.button_event(event[1], event[2]):
                return True
            return self.sender.on_button(event[1], event[2])
        if event[0] == "wheel":
            self._beam_physical()
            if self._beam_input_fenced(): return False
            capture = self._beam_capture
            if capture is not None and capture.blocking:
                capture.cancel("second_input")
            return self.sender.on_wheel(event[1], event[2])
        if self._beam_input_fenced(): return False
        capture = self._beam_capture
        if capture is not None and capture.blocking:
            anchor = capture.anchor
            if anchor is not None:
                platform_parts.desktop.set_cursor_position(round(anchor[0]), round(anchor[1]))
            return True
        return self.sender.on_pointer_move()

    def _on_hook_key(self, name: str, down: bool, vk: Optional[int] = None, us: Optional[str] = None) -> bool:
        """Every key, on the hook thread. The trigger is swallowed as it
        switches; everything else goes to the Mac only while the Mac has
        input, and a key on the ignored list not even then."""
        self._beam_physical('key', name if isinstance(name, str) else None, down)
        if self._beam_input_fenced() and down:
            return False
        revision = getattr(self.sender, "recording_generation", 0)
        if revision != getattr(self._trigger, "recording_generation", 0):
            if (self._trigger.key not in self.sender._recording_keys.values()
                    and (self._trigger._held or self._trigger._release_owed
                         or self._trigger._down and self.sender.redirecting)):
                self.sender._recording_claimed_names.add(self._trigger.key)
            self._trigger.configure(self._trigger.key, self._trigger.style, self._trigger.window_ms)
            self._trigger.recording_generation = revision
        recording_input = getattr(self.sender, "recording_input", None)
        held = (name if isinstance(name, str) and name.startswith("numpad_")
                else vk if vk is not None else name)
        recorded_here = held in getattr(self.sender, "_recording_keys", {})
        prior_route = (OWN_PLATFORM == "windows" and isinstance(name, str)
                       and self.sender.jump_recording and not recorded_here
                       and name not in self.sender._recording_claimed_names
                       and name in getattr(self.server, "_key_route_presses", {}))
        if prior_route:
            decision = self.server.route_key(name, down, us)
            if decision is not None:
                return decision
        recording = (recording_input(name, down, vk, us, preserve_existing=prior_route)
                     if recording_input is not None else None)
        if recording is not None:
            if isinstance(name, str):
                self._trigger.disarmed(name, down)
                if not down and not recorded_here and not recording and OWN_PLATFORM == "windows":
                    decision = self.server.route_key(name, down, us)
                    if decision is not None:
                        return decision
            return recording
        if isinstance(name, str) and OWN_PLATFORM == "windows":
            decision = self.server.route_key(name, down, us)
            if decision is not None:
                return decision
        capture = self._beam_capture
        if capture is not None and isinstance(name, str) and capture.key_event(name, down):
            return True
        if isinstance(name, TextInput):
            return self.sender.on_text(name.text, vk, down)
        if isinstance(name, DeadKey):
            return self.sender.on_dead_key(vk, down)
        if self.sender.handle_jump_key(name, down, vk):
            return True
        if not self.sender.shortcut_armed:
            self._trigger.disarmed(name, down)
            return self.sender.on_key(name, down, vk, us)
        action = self._trigger.feed(name, down, time.monotonic())
        if action is not None:
            if action == capture_win.TOGGLE:
                self.sender.toggle_shortcut()
            else:
                self.sender.hold_shortcut(action == capture_win.REDIRECT)
            return True
        if self._trigger.claims(name, down, self.sender.redirecting):
            return True
        return self.sender.on_key(name, down, vk, us)

    def _store_paired(self, peer: bytes, ids: list) -> None:
        """The machines a peer says it is paired with, for the Crossing page, on the link's thread."""
        try:
            self.book.store_paired(protocol.id_text(peer), [protocol.id_text(item) for item in ids])
        except (ConfigError, OSError):
            LOGGER.exception("The peers a peer is paired with could not be saved")

    def _send_paired(self) -> None:
        """Every peer this PC may send to is told the others it has, when the list changes."""
        try:
            peers = self.book.peers()
        except Exception:
            return
        available = [item for item in peers if item.get("in_use", True) is True]
        for item in available:
            peer = protocol.read_id(item.get("id"))
            if peer is not None and item.get("in_use", True) is True and item.get("send"):
                ids = [protocol.read_id(ident) for ident in peerlist.paired_ids(
                    peers, exclude=protocol.id_text(peer))]
                self._send_to(peer, protocol.paired_msg(ids))

    def _learn_peer_hardware(self, peer: bytes, address: str) -> None:
        """A peer's hardware address from the ARP table, off the GUI thread."""
        try:
            changed = app_config.set_peer_hardware_address(self.config_path, protocol.id_text(peer), address)
        except (ConfigError, OSError):
            LOGGER.exception("A hardware address could not be saved")
            return
        if changed:
            self.bridge.peers_changed.emit()

    def _set_home_pill(self, enabled):
        try:
            app_config.set_own(self.config_path, home_pill=bool(enabled))
        except OSError:
            LOGGER.exception("Could not save the Home control setting")
            with QSignalBlocker(self.home_pill_switch):
                self.home_pill_switch.setChecked(bool(getattr(self._config, "home_pill", False)))
            return
        if self._config is not None:
            self._config.home_pill = bool(enabled)
        self._sync_home_pill()

    def _sync_home_pill(self):
        driver = getattr(self, "_active_peer_id", None)
        self.home_pill.sync(bool(getattr(self._config, "home_pill", False)), self._label_of(driver) if driver else "")

    def _notify_audio_focus(self, peer_id) -> None:
        audio = getattr(self, "audio_service", None)
        notify = getattr(audio, "on_focus_changed", None)
        if callable(notify):
            try:
                notify(peer_id)
            except Exception:
                LOGGER.debug("audio_service.on_focus_changed failed", exc_info=True)

    def _on_responder_shared_focus(self, peer_bytes, read) -> None:
        sender = getattr(self, "sender", None)
        handler = getattr(sender, "on_shared_focus", None)
        if callable(handler):
            handler(peer_bytes, read)

    def _on_owner(self, peer: str) -> None:
        """A peer took input on this PC, or gave it back. Either way the outward edge follows:
        this PC's input is never here and elsewhere at once."""
        self._receive_awake.update(bool(peer) and not self._closing)
        self._active_peer_id = peer or None
        self._sync_home_pill()
        self.sender.set_receiving(bool(peer))
        if peer and not self.sender.redirecting:
            notify_audio = getattr(self, "_notify_audio_focus", None)
            if callable(notify_audio):
                notify_audio(None)
        was_driven, self._driven = self._driven, bool(peer)
        if self._driven and hasattr(self, "_foreground_timer"):
            self._foreground_watch.reset()
            self._foreground_timer.start()
        if self._idle_pointer is not None:
            if self._driven:
                self._idle_pointer.cancel()
            elif was_driven and not self._closing and self._hiding_pointer():
                self._idle_pointer.driver_left()
        if sys.platform == "win32":
            overlay = getattr(self, "_cursor_overlay", None)
            if overlay is None and self._driven and not self._input_controller_blocked:
                from cursor_overlay import CursorOverlay
                overlay = self._cursor_overlay = CursorOverlay(
                    platform_parts.injector.cursor_moved,
                    lambda: getattr(self.server, "pointer_owner", self.server.owner) is not None,
                )
            if overlay is not None:
                overlay.set_active(self._driven)
        self._refresh_tray_state()
        self._refresh_tray_machines()
        self._refresh_redirect_controls()

    def _on_peers_changed(self) -> None:
        """A link learnt something about a peer (an address, an id, a name, a hardware address) and
        saved it, or came up or went down: the window's flat view follows, and so do the links."""
        if self._config is None or self._closing:
            return
        self._refresh_mobile_page_if_visible()
        visible = self.isVisible() and not self.isMinimized()
        self._pull_peer_fields(refresh_ui=visible)
        linked = {protocol.id_text(peer) for peer in self._peer_caps()}
        self._profile_last_heard = {peer: heard for peer, heard in self._profile_last_heard.items() if peer in linked}
        for peer in linked:
            self._profile_last_heard.setdefault(peer, time.time())
        self.sender.refresh()
        self._refresh_peers(refresh_ui=visible)
        if not visible:
            self._settings_ui_dirty = True
        self._refresh_tray_directions()
        self._refresh_tray_machines()
        self._refresh_tray_state()
        self._refresh_redirect_controls()
        if visible and hasattr(self, "local_actions_module"):
            self.local_actions_module.refresh_peers()
        elif not visible and hasattr(self, "local_actions_module"):
            self._settings_ui_dirty = True
        sync_setup = getattr(self, "_sync_paired_setup_peers", None)
        if sync_setup is not None:
            sync_setup()
        self._publish_desk()

    def _on_sending(self, connected: bool, detail: str) -> None:
        self._sending_detail = detail
        self._refresh_redirect_controls()
        with self._status_lock:
            self._diagnostic_sending = connected
            self._record_diagnostic_connection()

    def _make_idle_pointer(self):
        """The pointer hiding of this desktop, or None where it cannot hide another app's pointer
        (Wayland). A run that died with the pointer hidden is undone first."""
        if portable_runtime.enabled() or self._input_controller_blocked or not getattr(desktop_win, "CAN_HIDE_POINTER", False):
            return None
        try:
            desktop_win.restore_pointer()
        except Exception:
            LOGGER.exception("Could not give back a pointer an earlier run left hidden")
        return idle_pointer.IdlePointer(
            hide=lambda: desktop_win.hide_pointer("idle"),
            show=lambda: desktop_win.show_pointer("idle"),
            position=desktop_win.cursor_position,
            logger=LOGGER,
        )

    def _set_driving_pointer(self, redirecting: bool) -> None:
        """While this PC drives another machine, its pointer is pinned and hidden at the edge
        it left by so only the active machine shows a pointer. The Mac does the same."""
        if self._idle_pointer is None:
            return
        hide = redirecting and self._hiding_pointer()
        try:
            if hide:
                desktop_win.hide_pointer("driving")
            else:
                desktop_win.show_pointer("driving")
        except Exception:
            LOGGER.exception("Could not %s the pointer", "hide" if redirecting else "show")
        if sys.platform == "win32":
            veil = self._veil_hwnd
            if not hide and veil:
                # Input is local from this moment, on this thread; the queued hide below may run
                # later, so the veil stops taking clicks now.
                try:
                    desktop_win.set_click_through(veil, True)
                except Exception:
                    LOGGER.exception("Could not let clicks through the pointer veil")
            self.bridge.veil.emit(hide)

    def _show_veil(self, shown: bool) -> None:
        """Blanking the system cursors leaves an app's own cursor (a browser's `cursor: url()`, a
        game's) showing where the pointer was pinned. A tiny window under the pin owns the cursor
        there instead; the sender's warp back to the pin on every move makes Windows ask it."""
        if not shown:
            if self._veil is not None:
                self._veil.hide()
            return
        if self._veil is None:
            self._veil = QWidget(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                                 | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
            self._veil.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            # Nearly invisible, not invisible: a fully transparent layered window is hit-test
            # transparent, and the cursor would come from the window beneath after all.
            self._veil.setWindowOpacity(0.01)
            self._veil.setCursor(Qt.CursorShape.BlankCursor)
            self._veil.resize(VEIL_SIZE, VEIL_SIZE)
        point = QCursor.pos()
        self._veil.move(point.x() - VEIL_SIZE // 2, point.y() - VEIL_SIZE // 2)
        self._veil.show()
        self._veil.raise_()
        if sys.platform == "win32":
            self._veil_hwnd = int(self._veil.winId())
            try:
                desktop_win.set_click_through(self._veil_hwnd, False)
            except Exception:
                LOGGER.exception("Could not make the pointer veil take the cursor")

    def _on_sender_redirecting(self, redirecting: bool) -> None:
        # On the sender's thread, not through the window's: input coming home must show the pointer
        # even while the window is busy.
        endpoint = self.beam_endpoint
        if endpoint is not None and endpoint.runtime is not None:
            endpoint.runtime.stop_all()
        if redirecting:
            hooks = getattr(self, "hooks", None)
            rearm_for_mode = getattr(hooks, "rearm_for_mode", None)
            if callable(rearm_for_mode):
                rearm_for_mode(True, getattr(self.sender, "input_mode", "both"))
            else:
                rearm = getattr(hooks, "rearm", None)
                if callable(rearm):
                    rearm()
        owner = getattr(self.sender, "owner", None)
        notify_audio = getattr(self, "_notify_audio_focus", None)
        if callable(notify_audio):
            notify_audio(protocol.id_text(owner) if redirecting and owner else None)
        self._set_driving_pointer(redirecting and self.sender.pointer_redirecting)
        self.bridge.redirecting.emit(redirecting)

    def _on_redirecting(self, redirecting: bool) -> None:
        mode = self.sender.input_mode
        sentence = {
            "keyboard": tr("This PC's keyboard is on {name}"),
            "mouse": tr("This PC's mouse is on {name}"),
            "both": tr("This PC's keyboard and mouse are on {name}"),
        }[mode]
        self._sending_detail = (
            sentence.format(name=self._label_of(self.sender.owner)) if redirecting else self.sender.status
        )
        self._refresh_tray_state()
        self._refresh_tray_machines()
        self._refresh_redirect_controls()
        timer = getattr(self, "_foreground_timer", None)
        if timer is not None:
            if redirecting or self._driven or getattr(self, "_blocked_crossings", False):
                self._foreground_watch.reset()
                timer.start()
            else:
                timer.stop()

    def _check_foreground_during_control(self) -> None:
        """Windows can silently drop both captured and injected input."""
        waiting = getattr(self, "_blocked_crossings", False) is True
        if self._closing or not (self.sender.redirecting or self._driven or waiting):
            self._foreground_timer.stop()
            return
        try:
            found = self._foreground_watch.check()
        except Exception:
            LOGGER.exception("Could not read the foreground window during remote control")
            return
        if found is None:
            if waiting:
                self._blocked_crossings = False
                self.blocked_input.cleared(self.server.input_unblocked())
            return
        blocker, kind = found
        if self._driven:
            self._on_input_blocked(blocker, kind)
            return
        if not self.sender.redirecting:
            return
        self._foreground_timer.stop()
        LOGGER.warning("%r (%s, %s) took the foreground while input was on %s: Windows stops Beamer's hooks "
                       "there, so input comes home", blocker.window_class, blocker.process_name or "unknown process",
                       kind, self._label_of(self.sender.owner))
        if not self.sender.set_redirecting(False):
            return
        try:
            admin = kind == "admin" and _admin_setting_offered()
        except Exception:
            admin = False
        self._on_alert("Beamer", input_blocked.home_text(kind, blocked_input.app_title(blocker), admin_setting=admin))

    def _announced_port(self) -> int:
        return self._settings_port

    def _opening_page(self, last) -> str:
        try:
            paired = any(isinstance(entry, dict) for entry in self.book.read())
        except Exception:
            # An unreadable book cannot show a pairing, and Readiness is where it gets looked at.
            paired = False
        return pages_win.opening_page(last, self._setup_open(paired))

    def show_window(self, activation_token: Optional[str] = None, *, page=None) -> None:
        self._program_restart.opened()
        use_activation_token = bool(
            activation_token and sys.platform.startswith("linux") and platform_parts.WAYLAND
        )
        if use_activation_token:
            os.environ["XDG_ACTIVATION_TOKEN"] = activation_token
        # Only the run's first open picks the page for setup; a restore keeps the page it was on
        # (a phone pairing in progress would otherwise be cancelled by leaving Mobile).
        if page is not None:
            self._opened_once = True
            self._select_page(page)
        elif not self._opened_once:
            self._opened_once = True
            self._select_page(self._opening_page(self._page))
        else:
            self._select_page(self._page)
            self._collapse_page_sections()
        self.showNormal()
        self.raise_()
        try:
            self.activateWindow()
        finally:
            if use_activation_token and os.environ.get("XDG_ACTIVATION_TOKEN") == activation_token:
                os.environ.pop("XDG_ACTIVATION_TOKEN", None)

    def open_home_page(self) -> None:
        QDesktopServices.openUrl(QUrl(HOME_PAGE))

    def show_about(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(tr("About Beamer"))
        box.setIconPixmap(QIcon(str(ICON_PATH)).pixmap(QSize(64, 64), 1.0))
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(tr(
            '<b>Beamer {version}</b><br>Pair only computers you trust. A paired computer can send keystrokes, pointer and clipboard data. Input and clipboard data move only between paired computers on your network. Connections are encrypted; Beamer sends no input or clipboard data to an account or relay. Update checks contact GitHub separately and can be switched off.<br><br>Compatible with macOS 13 or later, Windows 10 and 11, and experimental Linux for x86-64.<br><br><a href="{url}" style="color: {colour};">{link}</a>'
        ).format(version=VERSION, url=HOME_PAGE, colour=theme.colour("signal"), link=tr(HOME_PAGE_TEXT)))
        if portable_runtime.enabled():
            box.setInformativeText(tr("Portable — settings and pairing keys stay in this folder, protected by your passphrase. Administrator apps cannot be controlled."))
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        for text in box.findChildren(QLabel):
            text.setOpenExternalLinks(True)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    @theme.qt_override
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self, "_page", None) is not None:
            self._select_page(self._page)
            # The window system's own show (restoring from minimised) is not a reopen.
            if not event.spontaneous():
                self._collapse_page_sections()
        self._settings_was_active = None
        handle = self.windowHandle()
        if isinstance(handle, QWindow) and handle is not getattr(self, "_settings_window_handle", None):
            self._settings_window_handle = handle
            handle.installEventFilter(self)
        if hasattr(self, "update_notice"):
            self._refresh_update_notice()
        if hasattr(self, "refresh_timer"):
            if not self.isMinimized():
                self._refresh_settings_from_disk()
                self._refresh_window(before_expose=True)
                self._refresh_mobile_page_if_visible()
        self._run_previews()


    @theme.qt_override
    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._settings_was_active = False
        self._sync_same_undo_timer()
        if hasattr(self, "refresh_timer"):
            self.refresh_timer.stop()
        if self.pairing is not None and self.pairing.code is not None:
            self._cancel_code()
        self.ignored_recorder.cancel()
        self.trigger_recorder.cancel()
        self.crossing_ledger.cancel_recording()
        service = getattr(self, "pairing", None)
        if service is not None and not getattr(self, "_closing", False):
            service.cancel_nearby()
            if getattr(self, "sheet", None) is not None:
                self._refresh_pairing()
        self._run_previews()

    @theme.qt_override
    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if hasattr(self, "refresh_timer") and self.isMinimized():
                self._settings_was_active = False
                self.refresh_timer.stop()
            elif hasattr(self, "refresh_timer") and self.isVisible():
                self._settings_was_active = None
                self._refresh_settings_from_disk()
                self._refresh_window(before_expose=True)
            self._sync_same_undo_timer()
            self._run_previews()
        elif event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            recheck = getattr(getattr(self, "audio_service", None), "recheck_permissions", None)
            if callable(recheck):
                recheck()
            secure = getattr(self, "secure_input_settings", None)
            if secure is not None and secure.isVisible():
                secure.refresh()

    def quit(self, *, reason=None, source=None) -> None:
        if not getattr(self, "_closing", False) and not getattr(self, "_quit_logged", False):
            self._quit_logged = True
            quit_reason.log_quit(LOGGER, reason=reason, source=source)
        if getattr(self, "_save_pending", False) and self._config is not None:
            try:
                self._persist()
            except Exception:
                LOGGER.exception("Could not flush pending settings before quit")
        update_job = getattr(self, "_update_install_job", None)
        if update_job is not None:
            update_job.cancel()
        if self.research_timer is not None:
            self.research_timer.stop()
        if self.research is not None:
            self.research.close()
        self.portal_feature.close()
        if getattr(self, "screen_ink_overlay", None) is not None:
            self.screen_ink_overlay.hide()
        self.screen_view_feature.close()
        if self._closing:
            return
        self._closing = True
        if hasattr(self, '_tray_refresh_timer'):
            self._tray_refresh_timer.stop()
            self.tray.setContextMenu(None)
            self.tray_menu.close()
        self.tray_response_counter.set_enabled(False)
        self._receive_awake.close()
        if getattr(self, 'phone_video_feature', None) is not None:
            self.phone_video_feature.close()
        if getattr(self, 'video_service', None) is not None:
            self.video_service.close()
            self.video_service = None
        if getattr(self, 'screen_stream_service', None) is not None:
            self.screen_stream_service.close()
        self.home_pill.shutdown()
        startup = getattr(self, "_flatpak_startup", None)
        if startup is not None:
            startup.shutdown()
        if self.app_beam_feature is not None:
            self.app_beam_feature.close()
        if self._app_beam_session_safety is not None:
            self._app_beam_session_safety.close()
        if getattr(self, "pinned_portal_target", None) is not None:
            self.pinned_portal_target.close()
        safety = getattr(self, "_pinned_session_safety", None)
        if safety is not None:
            safety.close()
        if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.close()
        if self.audio_service is not None:
            self.audio_service.close()

        self.identify_screens.stop()
        if getattr(self, "pointer_style_overlay", None) is not None:
            self.pointer_style_overlay.close()
        self.refresh_timer.stop()
        self.headless_timer.stop()
        self.same_undo_timer.stop()
        if self._headless_coordinator is not None:
            self._headless_coordinator.stop()
            self._headless_coordinator = None
        self.input_controller_timer.stop()
        if self.file_drag is not None:
            self.file_drag.close()
        self.files.close()
        self.update_checker.stop()
        if self.pairing is not None:
            if self.pairing.code is not None:
                self._cancel_code()
            self.pairing.cancel_nearby()
            self.pairing.stop()
        if getattr(self, "desktop_context", None) is not None:
            self.desktop_context.stop()
        self.server.stop()
        self._stop_sending()
        shortcut = getattr(self, "global_shortcut", None)
        if shortcut is not None:
            shortcut.stop()
        stop_injector = getattr(platform_parts.injector, "stop", None)
        if stop_injector is not None:
            stop_injector()
        overlay = getattr(self, "_cursor_overlay", None)
        if overlay is not None:
            overlay.close()
        self._hide_crossing()
        idle_pointer = getattr(self, "_idle_pointer", None)
        if idle_pointer is not None:
            idle_pointer.cancel()
            try:
                desktop_win.restore_pointer()
            except Exception:
                LOGGER.exception("Could not show the pointer on the way out")
        if hasattr(self, "tray"):
            self.tray.hide()
        release = getattr(self, "_input_controller_release", None)
        if release is not None:
            self._input_controller_release = None
            release()
        if update_job is not None and update_job.defer_quit(QApplication.quit):
            return
        QApplication.quit()

    @theme.qt_override
    def closeEvent(self, event) -> None:
        if self._closing:
            super().closeEvent(event)
            return
        if not _keeps_running_on_close(getattr(self, "tray", None)):
            quit_reason.record("window-close", source="close-event")
            self.quit()
            event.accept()
            return
        event.ignore()
        self.hide()

    @theme.qt_override
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            buttons = getattr(self, "crossing_tool_buttons", {})
            if self._page == "crossing" and any(button.isChecked() for tool, button in buttons.items() if tool != "select"):
                self._set_crossing_tool("select")
                event.accept()
                return
            if QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible():
                self.hide()
            else:
                quit_reason.record("window-close", source="escape")
                self.quit()
            return
        super().keyPressEvent(event)

    def _stop_sending(self) -> None:
        self.server.cancel_key_routes()
        self.local_actions.cancel()
        self.sender.stop()
        self.hooks.stop()
        if self._beam_capture is not None:
            self._beam_capture.close()
            self._beam_capture = None
        self.sender.reset_local_screens()
        self._sending_detail = "Off"

    def _effect_overlay(self, peer_id=None, way=None, arrival=False) -> Optional[EffectOverlay]:
        """Shared replay for effect styles and custom colours; failed custom artwork stays off."""
        config = self._config
        if config is None:
            return None
        defaults = {key: getattr(config, key, default) for key, default in (
            ("glow_style", "glow"), ("glow_colour", "signal"), ("effect_length", "normal"),
            ("effect_size", "medium"), ("effect_pace", 1.0), ("effect_size_fraction", 0.045))}
        designs = getattr(config, "crossing_designs", {})
        from core import crossing_designs
        if arrival and peer_id:
            own_id = getattr(config, "machine_id", None)
            selected = crossing_designs.resolve_arrival(defaults, designs, peer_id, own_id, way)
        else:
            selected = crossing_designs.resolve(defaults, designs, peer_id, way)
        if (self._closing or config is None or not config.edge_glow
                or not (pages_win.is_effect(selected.get("glow_style", config.glow_style))
                        or custom_colours.valid(selected.get("glow_colour", config.glow_colour))
                        or any((config.surprise_style, config.surprise_colour,
                                config.surprise_size, config.surprise_length)))):
            return None
        if self.effects is None:
            self.effects = (EffectOverlayX11Proxy(on_failure=self._on_effects_failed)
                            if xwayland_effects_available() else EffectOverlay(on_failure=self._on_effects_failed))
            if isinstance(self.effects, EffectOverlayX11Proxy):
                self.glow = self.effects
        if self.effects.failed:
            return None
        self.effects.configure(selected.get("glow_style", config.glow_style),
                               selected.get("glow_colour", config.glow_colour),
                               selected.get("effect_length", config.effect_length),
                               selected.get("effect_size", config.effect_size),
                               selected.get("effect_pace", config.effect_pace),
                               selected.get("effect_size_fraction", config.effect_size_fraction),
                               surprise_settings={
                                   "surprise_style": config.surprise_style,
                                   "surprise_style_pool": config.surprise_style_pool,
                                   "surprise_styles": config.surprise_styles,
                                   "surprise_colour": config.surprise_colour,
                                   "surprise_size": config.surprise_size,
                                   "surprise_length": config.surprise_length,
                               }, surprise_crossing=True)
        ready = (self.effects.effect_ready if isinstance(self.effects, EffectOverlayX11Proxy)
                 else self.effects._fx is not None)
        if self.effects.failed or not ready:
            return None
        return self.effects

    def _on_pressure(self, edge: str, pressure: float, crossed: bool, part=None, monitor=None, cursor=None) -> None:
        if self.beam_feedback_paused:
            return
        if (self._closing or self._config is None or not self._config.edge_glow
                or (platform_parts.WAYLAND and not os.environ.get("DISPLAY"))):
            return
        raw_peer = getattr(getattr(self, "sender", None), "owner", None) or getattr(self, "_active_peer_id", None)
        peer_id = (protocol.id_text(raw_peer) if isinstance(raw_peer, bytes)
                   else protocol.peer_id_text(raw_peer) if isinstance(raw_peer, dict)
                   else raw_peer if isinstance(raw_peer, str) else None)
        if part in crossing.CORNERS:
            way = f"corner:{part}"
        elif part:
            way = f"part:{edge}:{part}"
        else:
            way = f"edge:{edge}"
        overlay = self._effect_overlay(peer_id, way)
        if overlay is not None:
            if cursor is not None:
                if isinstance(overlay, EffectOverlayX11Proxy):
                    box = desktop_box()
                    overlay.push(edge, pressure, crossed, cursor=cursor, part=part, desk=box)
                else:
                    overlay.push(edge, pressure, crossed, cursor=cursor, part=part)
            elif monitor is not None:
                x = monitor.x if edge == "left" else monitor.right if edge == "right" else monitor.x + monitor.width // 2
                y = monitor.y if edge == "top" else monitor.bottom if edge == "bottom" else monitor.y + monitor.height // 2
                overlay.push(edge, pressure, crossed, cursor=QPointF(x, y), part=part)
            elif platform_parts.WAYLAND:
                # InputCapture keeps the authoritative pointer pinned at the edge.
                x, y = platform_parts.desktop.cursor_position()
                point = QPointF(x, y)
                if isinstance(overlay, EffectOverlayX11Proxy):
                    box = desktop_box()
                    overlay.push(edge, pressure, crossed, cursor=point, part=part, desk=box)
                else:
                    overlay.push(edge, pressure, crossed, cursor=point, part=part)
            else:
                overlay.push(edge, pressure, crossed, part=part)
            return
        if custom_colours.valid(self._config.glow_colour):
            return
        defaults = {key: getattr(self._config, key, default) for key, default in (
            ("glow_style", "glow"), ("glow_colour", "signal"), ("effect_length", "normal"),
            ("effect_size", "medium"), ("effect_pace", 1.0), ("effect_size_fraction", 0.045))}
        from core import crossing_designs
        selected = crossing_designs.resolve(defaults, getattr(self._config, "crossing_designs", {}), peer_id, way)
        style = selected.get("glow_style", self._config.glow_style)
        if self.glow is None:
            self.glow = (EffectOverlayX11Proxy(on_failure=self._on_effects_failed)
                         if xwayland_effects_available() else EdgeGlow())
            if isinstance(self.glow, EffectOverlayX11Proxy):
                self.effects = self.glow
        # An effect that failed earlier in the run falls back to the plain glow, in its colour.
        glow_style = style if style in ("glow", "beam") else "glow"
        if isinstance(self.glow, EffectOverlayX11Proxy):
            self.glow.configure_glow(glow_style, selected.get("glow_colour", self._config.glow_colour),
                                     selected.get("effect_length", self._config.effect_length),
                                     selected.get("effect_size", self._config.effect_size),
                                     selected.get("effect_pace", self._config.effect_pace),
                                     selected.get("effect_size_fraction", self._config.effect_size_fraction))
        else:
            self.glow.configure(glow_style, selected.get("glow_colour", self._config.glow_colour),
                                 selected.get("effect_length", self._config.effect_length),
                                 selected.get("effect_size", self._config.effect_size),
                                 selected.get("effect_pace", self._config.effect_pace),
                                 selected.get("effect_size_fraction", self._config.effect_size_fraction))
        self.glow.set_pressure(edge, pressure, crossed, part, owner=monitor)

    def _on_arrival(self, method: str, edge: str, x: float, y: float, peer_id=None, current=None) -> None:
        if current is not None and not current():
            return
        if self.beam_feedback_paused:
            return
        """A crossing landed the pointer on `edge`, or with method "switch" input came here by a
        switch and the pointer is wherever it was left."""
        if platform_parts.WAYLAND and not os.environ.get("DISPLAY"):
            return
        portal = getattr(self, 'portal_feature', None)
        if portal:
            portal.clear_arrival()
        if method == "switch":
            overlay = self._switch_overlay()
            if overlay is not None:
                choice = self._config.shortcut_arrival_style
                if self._config.surprise_style and self._config.surprise_style_pool == "selected":
                    pool = tuple(style for style in self._config.surprise_styles
                                 if style in effects.SWITCH_STYLES)
                    if pool:
                        choice = random.choice(pool)
                if isinstance(overlay, EffectOverlayX11Proxy):
                    box = desktop_box()
                    overlay.switched(x, y, [box.x(), box.y(), box.width(), box.height()],
                                     choice)
                else:
                    overlay.switched(logical_point(x, y), choice)
            return
        if peer_id is None:
            peer_id = getattr(self, "_active_peer_id", None) or getattr(getattr(self, "sender", None), "_last_on", None)
        if isinstance(peer_id, bytes):
            peer_id = protocol.id_text(peer_id)
        opposite = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}.get(edge)
        if method.startswith(("corner:", "part:", "edge:")):
            way = method
            method = "edge"
        elif method in crossing.CORNERS:
            way = f"corner:{method}"
            method = "edge"
        elif method in crossing.PARTS and opposite:
            way = f"part:{opposite}:{method}"
            method = "edge"
        else:
            config = getattr(self, "_config", None)
            designs = getattr(config, "crossing_designs", None)
            own_id = getattr(config, "machine_id", None)
            from core import crossing_designs
            way = crossing_designs.arrival_way(
                designs, peer_id, own_id, edge, _arrival_offset(self, edge, x, y), notch=(method == "notch"))
        overlay = self._effect_overlay(peer_id, way, arrival=bool(peer_id))
        if overlay is not None:
            portal = getattr(self, 'portal_feature', None)
            view = portal.arrival_view(peer_id, edge, x, y, current=current) if portal else None
            options = {'portal_view': view} if view is not None else {}
            if isinstance(overlay, EffectOverlayX11Proxy):
                box = desktop_box()
                overlay.arrive(method, edge, x, y, [box.x(), box.y(), box.width(), box.height()], **options)
            else:
                overlay.arrive(method, edge, logical_point(x, y), **options)
        elif self.effects is not None:
            self.effects.crossed_in()

    def _switch_overlay(self) -> Optional[EffectOverlay]:
        """The effects' window for a switch into this PC, when the Design page asks to show where
        the pointer lands: the chosen effect's arrival, or the locator with Glow and Beam."""
        config = self._config
        if self._closing or config is None or not config.edge_glow or not config.shortcut_arrival:
            return None
        if self.effects is None:
            self.effects = (EffectOverlayX11Proxy(on_failure=self._on_effects_failed)
                            if xwayland_effects_available() else EffectOverlay(on_failure=self._on_effects_failed))
            if isinstance(self.effects, EffectOverlayX11Proxy):
                self.glow = self.effects
        if self.effects.failed:
            return None
        colour = config.glow_colour if config.shortcut_colour == "match" else config.shortcut_colour
        self.effects.configure(config.glow_style, colour, config.effect_length, config.effect_size,
                               config.effect_pace, config.effect_size_fraction)
        ready = (self.effects.effect_ready if isinstance(self.effects, EffectOverlayX11Proxy)
                 else self.effects._fx is not None)
        if self.effects.failed or not ready:
            return None
        return self.effects

    def _on_effects_failed(self) -> None:
        """The overlay turned the effects off for the run; the Design page says so."""
        self._effects_failed = True
        self._reflect_look()

    def _hide_crossing(self) -> None:
        if self.glow is not None:
            self.glow.hide()
        if self.effects is not None:
            self.effects.stop()

    def _set_status(self, state: ServerState, detail: str) -> None:
        """Called from the receiver's thread — hand off to the GUI thread."""
        with self._status_lock:
            self._status = state
            self._record_diagnostic_connection()
            self._status_detail = detail
        self.bridge.changed.emit(state, detail)

    def _on_status(self, state, _detail: str) -> None:
        if self._closing:
            return
        if state in (ServerState.STOPPED, ServerState.WAITING, ServerState.ERROR):
            self._hide_crossing()
        try:
            self._refresh_tray_state()
        except Exception:
            LOGGER.exception("Tray status update failed")
        # Re-read the firewall each time the receiver starts listening, never on a timer: a
        # Mac dropping and reconnecting flips WAITING <-> CONNECTED and must not trigger it.
        if state is ServerState.WAITING and self._last_seen_state not in (ServerState.WAITING, ServerState.CONNECTED):
            self._check_firewall()
        self._last_seen_state = state

    def _settings_window_active(self, *, require_exposed=True) -> bool:
        if not self.isVisible() or self.isMinimized():
            return False
        handle = self.windowHandle()
        # Offscreen PySide can return a layout item while the native window is being shown.
        if not isinstance(handle, QWindow) or (require_exposed and not handle.isExposed()):
            return False
        if _NATIVE_PLATFORM == "win32":
            try:
                return secure_desktop_win.input_desktop_name() == "Default"
            except OSError:
                return False
        return True

    def _sync_window_activity(self) -> None:
        if self._closing or not hasattr(self, "refresh_timer"):
            return
        active = self._settings_window_active()
        if active == getattr(self, "_settings_was_active", None):
            return
        self._settings_was_active = active
        if active:
            self._refresh_settings_from_disk()
            self._refresh_window()
        else:
            self.refresh_timer.stop()
        self._sync_same_undo_timer()
        self._run_previews()

    def _request_window_refresh(self, *_args) -> None:
        if (self._closing or not self._settings_window_active()
                or not hasattr(self, "refresh_timer")):
            return
        if not self.refresh_timer.isActive() or self.refresh_timer.interval() != 0:
            self.refresh_timer.start(0)

    def _sync_refresh_timer(self) -> None:
        timer = getattr(self, "refresh_timer", None)
        if timer is None:
            return
        if self._closing or not self._settings_window_active():
            timer.stop()
            return
        # RTT, discovery/countdowns and unfinished copies have no change notifications.
        # A dormant settings window needs none of this polling.
        live = (self._pairing_open or self._header_response_time()[2]
                or any(item['state'] in ('preparing', 'awaiting_accept', 'transferring')
                       for item in self.files.snapshot()))
        if live:
            if not timer.isActive():
                timer.start(1000)
        elif timer.interval() != 0:
            timer.stop()

    def _refresh_window_tick(self) -> None:
        try:
            if self.refresh_timer.interval() > 0:
                self._refresh_window(timed=True)
            else:
                self._refresh_window()
        except Exception:
            self._clock_state = None
            LOGGER.exception("Could not refresh Settings; live response measurements will retry")
        finally:
            # This timer is single-shot. A page failure must not cancel all later expiry ticks.
            self._sync_refresh_timer()

    def _refresh_window(self, *, skip_hidden=False, before_expose=False, timed=False) -> None:
        # Show/restore must reconcile before the first paint; periodic work still requires exposure.
        if self._closing or not self._settings_window_active(require_exposed=not before_expose):
            return
        with self._status_lock:
            state = self._status
            detail = self._status_detail
        clock_state = (state, detail)
        tone = theme.state_tone(state.value.lower())
        response = self._refresh_response_time(state, tone, detail)
        overview_page = getattr(self, 'overview_page', None)
        if overview_page is not None:
            if self._page in ('overview', 'computers'):
                overview_page.refresh(measurement=timed, refit=self._page == 'overview', response=response)
            elif timed:
                overview_page.record_response(response)
        self._refresh_crossing_exclusion_status()
        self.clipboard_privacy.refresh(self._config)
        file_labels = ({peer.hex(): label for peer, label in self._labels_by_id.items()}
                       if self._hide_addresses() else None)
        file_peers = ((peer.hex(), self._label_of(peer))
                      for peer, caps in self._file_peer_caps(peers=self._peer_entries).items()
                      if "files_v1" in caps)
        self.files_page.refresh(file_peers, private_labels=file_labels)
        refresh_routes = getattr(self, "_refresh_key_route_status", None)
        if refresh_routes is not None:
            refresh_routes()
        if (timed and clock_state == getattr(self, "_clock_state", None)
                and not self._pairing_open
                and self._page not in ("audio", "mobile", "app-beam", "crossing", "transfers")
                and not any(item['state'] in ('preparing', 'awaiting_accept', 'transferring')
                            for item in self.files.snapshot())):
            self._refresh_peer_states()
            self._refresh_pairing()
            return
        self._show_same()
        self.led.set_tone(tone)
        # The machines' names go in the detail, not the heading: a long name wrapped the heading onto
        # two lines at 640 wide and made the window scroll.
        detail = self._shown(detail)
        heading = tr(STATUS_TITLES[state])
        if heading != self.status_heading.text():
            first = not self.status_heading.text()
            shot = None if first else motion.snapshot(self.status_heading)
            self.status_heading.setText(heading)
            self.status_heading.setVisible(bool(heading))
            widgets.set_role(self.status_heading, "body")
            motion.fade_from(self.status_heading, shot, fade_in=True)
        widgets.set_role(self.status_heading, "body")
        if detail != self.status_detail.text():
            self.status_detail.setText(detail)
        widgets.set_role(self.status_detail, "note-fault" if state is ServerState.ERROR else "note")
        location = tr("On {name}").format(name=self._label_of(self.sender.owner)) if self.sender.redirecting else tr("On this PC")
        if location != self.location_readout.text():
            self.location_readout.setText(location)
            self.location_readout.setVisible(bool(location))
        redirect_text = tr("Bring input back") if self.sender.redirecting else self._redirect_text()
        if redirect_text != self.redirect_button.full_text:
            self.redirect_button.set_full_text(redirect_text)
        sending = self._can_send()
        self.redirect_button.setEnabled(sending)
        allowed = self._config is not None and self._any_send()
        self.redirect_note.setVisible(not allowed and self._paired)
        self.wayland_send_note.setVisible(allowed and not sending)
        pause_text = tr("Resume crossing" if self.sender.crossing_paused else "Pause crossing")
        if pause_text != self.pause_button.text():
            self.pause_button.setText(pause_text)
            self.pause_action.setText(pause_text)
            widgets.set_role(self.pause_button, "primary" if self.sender.crossing_paused else "")
        args = self._crossing_state_args()
        sentence = pages_win.crossing_state_sentence(*args)
        if sentence != self.crossing_state.text():
            shot = motion.snapshot(self.crossing_state)
            self.crossing_state.setText(sentence)
            motion.fade_from(self.crossing_state, shot)
        armed = args[4]
        self._refresh_tray_state()
        view = pages_win.crossing_view_state(1 + len(peerlist.desktops(self._peer_entries)),
                                               profiles.runtime_mode(self._profile_settings()))
        self.pause_button.setVisible(armed and view["pause"])
        if hasattr(self, "pause_row"):
            self.pause_row.hide()
        # "On <machine>" above already says this while redirecting; the hint is for the rest --
        # not connected, or the hooks failing to install -- and stays quiet in the boring case.
        send_hint = "" if self.sender.redirecting or self._sending_detail in (
            "Off", "Not connected"
        ) else self._shown(self._sending_detail)
        if send_hint != self.send_hint.text():
            self.send_hint.setText(send_hint)
            # Hidden while empty, or its spacing leaves a gap between the two switches.
            self.send_hint.setVisible(bool(send_hint))
        dormant = any(peerlist.dormant_reason(entry) for entry in self._peer_entries)
        firewall_tone = None if self._firewall_busy else self._firewall_tone
        dots = pages_win.dots(self._config is None, firewall_tone, dormant)
        self.sidebar.set_dots(dots)
        self._peers_tick += 1
        self._refresh_peer_states()
        self._refresh_tray_directions()
        self._refresh_tray_machines()
        self._refresh_pairing()
        self._clock_state = clock_state
        readiness = self._page_ledgers.get("readiness")
        if readiness is not None:
            readiness.refresh_states()
        self._sync_refresh_timer()

    def _title(self) -> str:
        with self._status_lock:
            return self._shown(tr("Beamer — {status}: {detail}").format(
                status=tr(SIDEBAR_LINK_WORDS[self._status]), detail=self._status_detail))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Beamer Windows receiver")
    parser.add_argument("--config", type=Path, default=default_config_path(), help="path to settings.json")
    parser.add_argument("--hidden", action="store_true", help="start in the tray without showing the window")
    parser.add_argument('--quit', action='store_true', help='quit the running Beamer cleanly without opening a window')
    parser.add_argument('--quit-pid', type=int, help='only quit the instance with this process id')
    parser.add_argument('--node-relaunch', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--node-qualify', type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--relaunched", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--task-start", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--update-failed", metavar="VERSION", help=argparse.SUPPRESS)
    parser.add_argument("--identify-x11", help=argparse.SUPPRESS)
    return parser.parse_args()


@functools.lru_cache(maxsize=None)
def _windows_kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.OpenMutexW.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetCurrentProcessId.restype = ctypes.c_ulong
    kernel32.ProcessIdToSessionId.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    return kernel32


def _stay_unthrottled(kernel32) -> None:
    """Opts out of Windows' power throttling (EcoQoS), the counterpart of the Mac's App Nap
    activity. Beamer sits in the tray with no window in front, which is what Windows' heuristics
    throttle, and a throttled Beamer sends its pings and acks late enough for the far side to give
    the link up. ProcessPowerThrottling (4) with execution speed in the control mask and not in
    the state mask: never throttled, whatever the power plan."""
    state = (ctypes.c_uint32 * 3)(1, 0x1, 0)  # Version, ControlMask, StateMask
    if not kernel32.SetProcessInformation(kernel32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)):
        LOGGER.warning("Could not opt Beamer out of power throttling: %s", ctypes.WinError(ctypes.get_last_error()))


def _claim_instance():
    """The single-instance lock: the function that gives it back, or None when another Beamer
    already holds it."""
    if sys.platform == "win32":
        # use_last_error, then ctypes.get_last_error(): a plain GetLastError() call
        # through windll can read an error ctypes' own marshalling set in between,
        # and 183 (already exists) is the whole single-instance check.
        kernel32 = _windows_kernel32()
        mutex = kernel32.CreateMutexW(None, False, "Local\\Beamer.Receiver" + portable_runtime.instance_suffix())
        error = ctypes.get_last_error()
        already_running = error == 183
        if not mutex:
            # A medium replacement cannot open the high instance's mutex with all-access.
            # Treat it as occupied so --relaunched waits until the old process has quit.
            if error == 5:
                return None
            raise OSError("Beamer could not create its single-instance lock")
        if already_running:
            kernel32.CloseHandle(mutex)
            return None
        return lambda: kernel32.CloseHandle(mutex)
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(Path(tempfile.gettempdir()) / f"Beamer.Receiver.{os.getuid()}.lock"))
    lock.setStaleLockTime(0)
    return lock.unlock if lock.tryLock(0) else None


def _claim_input_controller():
    """App windows may coexist; session-wide hooks and injected input have one owner."""
    kernel32 = _windows_kernel32()
    if portable_runtime.enabled() and _installed_instance_running():
        # Older installed versions predate this lease. Their instance marker is enough to
        # keep portable input inactive, without activating or stopping the installed app.
        return None
    mutex = kernel32.CreateMutexW(None, False, "Local\\Beamer.InputController")
    already_running = ctypes.get_last_error() == 183
    if not mutex:
        return None
    if already_running:
        kernel32.CloseHandle(mutex)
        return None
    return lambda: kernel32.CloseHandle(mutex)


def _installed_instance_running():
    kernel32 = _windows_kernel32()
    installed = kernel32.OpenMutexW(0x00100000, False, "Local\\Beamer.Receiver")
    error = ctypes.get_last_error()
    if installed:
        kernel32.CloseHandle(installed)
        return True
    return error == 5


# A relaunched Beamer starts while the one it replaces still holds the lock, and waits this long
# for it to quit rather than handing over to it.
RELAUNCH_WAIT_SECONDS = 15
CLOSING_WAIT_SECONDS = 5


def _claim_instance_waiting(seconds, claim=_claim_instance, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + seconds
    while True:
        release = claim()
        if release is not None:
            return release
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        sleep(min(0.1, remaining))


def activate_existing_instance(hidden: bool, activation_token: Optional[str] = None) -> bool:
    if hidden:
        return False
    return send_instance_activation(activation_token=activation_token)


def prepare_windows_startup() -> None:
    if (sys.platform == "win32" and not portable_runtime.enabled()
            and autostart_win.can_run_for_current_user()):
        autostart_win.migrate_legacy_task()


def _portable_passphrase(parent, title, prompt, accept_label):
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(prompt)
    dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
    dialog.setOkButtonText(accept_label)
    accepted = bool(dialog.exec())
    value = dialog.textValue() if accepted else ""
    dialog.setTextValue("")
    dialog.deleteLater()
    return value, accepted


def unlock_portable(parent=None) -> bool:
    vault = PortableStore(portable_runtime.settings_path())
    creating = not vault.exists
    while True:
        title = tr("Protect Beamer Portable") if creating else tr("Unlock Beamer Portable")
        prompt = (tr("Choose a passphrase") + "\n" +
                  tr("Use at least 12 characters. You’ll need it whenever Beamer Portable starts. "
                     "A forgotten passphrase cannot be recovered.")
                  if creating else tr("Enter the passphrase for this portable folder."))
        action = tr("Continue") if creating else tr("Unlock Beamer")
        password, accepted = _portable_passphrase(parent, title, prompt, action)
        if not accepted:
            vault.lock()
            return False
        if creating:
            if len(password) < 12:
                password = ""
                QMessageBox.warning(parent, title, tr("Use at least 12 characters for the passphrase."))
                continue
            confirmation, accepted = _portable_passphrase(
                parent, title, tr("Enter the passphrase again."), tr("Create protected settings"))
            if not accepted:
                password = ""
                vault.lock()
                return False
            if password != confirmation:
                password = confirmation = ""
                QMessageBox.warning(parent, title, tr("The passphrases do not match. Try again."))
                continue
            confirmation = ""
        try:
            vault.unlock(password)
        except (PortableStoreError, OSError, ValueError):
            QMessageBox.warning(parent, title, tr("The portable settings could not be unlocked or saved. "
                                                 "Check the passphrase and that the folder is writable. Existing pairing keys have been kept."))
        else:
            portable_runtime.store = vault
            return True
        finally:
            password = ""


def _require_full_portable(store):
    from core import node_mode
    try:
        role = node_mode.load_record(store.read())
    except node_mode.RecoveryRequired as exc:
        raise SystemExit(str(exc)) from exc
    if role['role'] != 'full':
        raise SystemExit('Node mode is unavailable for encrypted portable settings')


class LaunchIndicator(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Beamer")
        self.setFixedSize(360, 120)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        self.label = QLabel(tr("Starting Beamer…"))
        layout.addWidget(self.label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)
        self.show()
        self.repaint()
        LOGGER.info("Launch indicator painted %.3f seconds after process start", time.perf_counter() - PROCESS_STARTED)


def _delete_top_level_widgets() -> None:
    """Delete every top-level widget while the QApplication still exists. Left to interpreter
    shutdown they die after it, in no fixed order, and on Linux Qt's accessibility cache then
    calls into a freed interface (core backtrace: QAccessibleCache::deleteInterface): SIGSEGV, exit
    139, on every close (Fedora Flatpak 1.6.0). The finally must still reach release()."""
    app = QApplication.instance()
    if app is None or not sys.platform.startswith("linux"):
        return
    try:
        for widget in app.topLevelWidgets():
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    except Exception:
        LOGGER.exception("Could not delete the windows on the way out")


def _run_exit_step(label: str, action) -> None:
    """Run one exit cleanup step without letting a failure hide a clean exit behind a traceback dialog."""
    try:
        action()
    except Exception:
        try:
            LOGGER.exception("Exit cleanup step %s failed", label)
            seen = set()
            for logger in (LOGGER, logging.getLogger()):
                for handler in logger.handlers:
                    if id(handler) in seen:
                        continue
                    seen.add(id(handler))
                    try:
                        handler.flush()
                    except Exception:
                        pass
        except Exception:
            pass


def main() -> None:
    from app_beam_capture import dispatch_native_worker
    if dispatch_native_worker():
        return
    if sys.argv[1:] == ['--pinned-portal-helper']:
        from pinned_portal_x11 import run_helper
        raise SystemExit(run_helper())
    arguments = parse_args()
    if getattr(arguments, 'quit', False):
        raise SystemExit(0 if send_instance_quit(pid=arguments.quit_pid) else 1)
    if arguments.identify_x11 is not None:
        from identify_overlay import run_x11_helper
        sys.exit(run_x11_helper(arguments.identify_x11))
    from core import node_receiver_runtime as node_mode
    role_path = arguments.config.expanduser().resolve()
    if role_path.name == 'config.json':
        role_path = role_path.with_name('settings.json')
    try:
        role = (node_mode.FULL_RECORD if portable_runtime.enabled() else node_mode.startup_role(role_path))
    except node_mode.RecoveryRequired as exc:
        raise SystemExit(str(exc)) from exc
    if arguments.node_qualify:
        from core.node_qualification import qualify
        return qualify(role_path, 'windows' if sys.platform == 'win32' else 'linux', arguments.node_qualify)
    if role['role'] == 'node':
        node_release = node_mode.wait_for_claim(_claim_instance) if arguments.node_relaunch else _claim_instance()
        if node_release is None:
            return
        input_release = _claim_input_controller() if sys.platform == 'win32' else None
        if sys.platform == 'win32' and input_release is None:
            _run_exit_step("node_instance_release", lambda: node_release())
            return
        import node_shell_qt
        runtime_leftovers.start()
        def restart_node():
            node_mode.launch_again(role_path)
            QApplication.instance().quit()
        try:
            return node_shell_qt.run(role_path, app_version=VERSION, restart=restart_node, hidden=arguments.hidden,
                signal_factory=lambda activate, quit: InstanceSignal(activate, quit=quit))
        finally:
            if input_release is not None:
                _run_exit_step("node_input_release", lambda: input_release())
            _run_exit_step("node_instance_release", lambda: node_release())
    portable_runtime.initialise()
    if portable_runtime.enabled() and arguments.config.resolve() != portable_runtime.settings_path().resolve():
        raise ConfigError("Portable mode cannot use a settings file outside its folder")
    from core import node_storage
    full_startup = not portable_runtime.enabled() and node_storage.startup_role(role_path) == 'full'
    task_child = False
    if sys.platform == "win32" and full_startup:
        import admin_mode
        task_child = admin_mode.accept_task_start(arguments)
    if full_startup:
        try:
            prepare_windows_startup()
        except OSError:
            LOGGER.exception("Could not migrate the previous Windows sign-in task; keeping it for another attempt")
    instance_release = _claim_instance()
    if instance_release is None and (arguments.relaunched or arguments.node_relaunch):
        instance_release = _claim_instance_waiting(RELAUNCH_WAIT_SECONDS, claim=_claim_instance)
    if instance_release is None:
        shown = activate_existing_instance(arguments.hidden, os.environ.get("XDG_ACTIVATION_TOKEN"))
        if shown or arguments.hidden:
            return
        instance_release = _claim_instance_waiting(CLOSING_WAIT_SECONDS, claim=_claim_instance)
        if instance_release is None:
            raise SystemExit(1)
    startup_admin_error = None
    if sys.platform == "win32" and full_startup and not task_child:
        try:
            relaunched_as_admin = admin_mode.relaunch_if_required(
                arguments.config.expanduser().resolve(), hidden=arguments.hidden,
                task_start=arguments.task_start or arguments.relaunched or arguments.node_relaunch)
        except OSError as exc:
            startup_admin_error = exc
        else:
            if relaunched_as_admin:
                _run_exit_step("instance_release", lambda: instance_release())
                return
    log_path = configure_logging()
    if log_path is not None:
        crash_log.install(log_path.parent, LOGGER)
    from core import thread_cpu_log
    thread_cpu_log.start(LOGGER)
    LOGGER.info("Starting Beamer Windows receiver")
    if log_path is not None:
        LOGGER.info("Logging to %s", log_path)
    runtime_leftovers.start()
    if sys.platform == "win32":
        # Above normal, so a busy machine cannot starve the hooks: Windows removes a
        # low-level hook whose callback misses its timeout, silently and for good,
        # and every Beamer thread must win the CPU for the hook thread to get the
        # GIL. Beamer idles near 0%, so the class costs the rest of the machine
        # nothing (for example, a video pipeline holding half the CPU once left
        # the PC's mouse stranded on the Mac).
        kernel32 = _windows_kernel32()
        if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x8000):  # ABOVE_NORMAL_PRIORITY_CLASS
            LOGGER.warning("Could not raise Beamer's priority: %s", ctypes.WinError(ctypes.get_last_error()))
        _stay_unthrottled(kernel32)
        if not kernel32.SetProcessShutdownParameters(0x300, 0):
            LOGGER.warning("Could not ask Windows to close Beamer first: %s", ctypes.WinError(ctypes.get_last_error()))
        from core import process_priority
        process_priority.restore()
    instance_signal = quit_signals = application = controller_release = indicator = None
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication(sys.argv)
        app.setApplicationName("Beamer")
        app.setDesktopFileName("uk.co.kalkman.beamer")
        app.setQuitOnLastWindowClosed(False)
        from core import quit_reason as _quit_reason
        commit_data = getattr(app, "commitDataRequest", None)
        if commit_data is not None:
            commit_data.connect(lambda _manager=None: _quit_reason.record("session-end", source="commit-data"))
        theme.init_fonts()
        app.setFont(theme.font(theme.TYPE["body"]))
        if sys.platform.startswith("linux") and not arguments.hidden:
            indicator = LaunchIndicator()
        if portable_runtime.enabled():
            if not unlock_portable():
                return
            _require_full_portable(portable_runtime.store)
        else:
            from core import node_runtime
            from node_window import run as node_window_run
            def run_node_window(session, hidden=False):
                if indicator is not None:
                    indicator.close()
                return node_window_run(session, hidden=hidden,
                    signal_factory=lambda activate, quit: InstanceSignal(activate, quit=quit))
            if node_runtime.dispatch(role_path, platform='pc',
                                     run=run_node_window, hidden=arguments.hidden):
                return
        try:
            startup_config = app_config.load_config(arguments.config.expanduser().resolve(), unpaired_ok=True)
            i18n.install(startup_config.language)
        except ConfigError:
            i18n.install("auto")
        if sys.platform == "win32":
            controller_release = _claim_input_controller()
        application = WindowsApplication(
            arguments.config.expanduser().resolve(), start_after_first_paint=not arguments.hidden,
            input_controller_available=sys.platform != "win32" or controller_release is not None,
        )
        application._input_controller_release = controller_release
        controller_release = None
        if sys.platform == "win32":
            def close_before_session_ends():
                if not getattr(application, "_closing", False):
                    _quit_reason.record("event-loop-exit", overwrite=False)
                    application.quit()
                    helper = getattr(getattr(application, "file_drag", None), "drop_helper", None)
                    finishing = getattr(helper, "finishing", None)
                    if finishing is not None:
                        finishing.join(5)
            app.aboutToQuit.connect(close_before_session_ends)
        if startup_admin_error is not None:
            application._on_admin_mode_changed(startup_admin_error)
        quit_signals = quit_signals_module.QuitSignals(application.quit, parent=app)
        instance_signal = InstanceSignal(application.show_window, parent=app,
                                         peers=application.shell_peers, send=application.shell_send,
                                         control=application.research_control, quit=application.quit,
                                         control_enabled=application.local_control_enabled)
        if not instance_signal.listening:
            LOGGER.warning("Could not start the second-launch listener: %s", instance_signal.server.errorString())
        if not arguments.hidden or not application.tray_shown():
            application.show()
        if arguments.update_failed:
            application.show_failed_update(arguments.update_failed)
        if indicator is not None:
            indicator.close()
        if arguments.hidden:
            QTimer.singleShot(0, application.start)
        if sys.platform == "win32":
            admin_prompt_release = f"{VERSION}/{_source_receipt().get('build_count', 'dev')}"
            QTimer.singleShot(0, application, lambda: application._offer_admin_on_launch(admin_prompt_release))
        sys.exit(app.exec())
    finally:
        if indicator is not None:
            _run_exit_step("indicator.close", lambda: indicator.close())
        if quit_signals is not None:
            _run_exit_step("quit_signals.close", lambda: quit_signals.close())
        if instance_signal is not None:
            _run_exit_step("instance_signal.close", lambda: instance_signal.close())
        if application is not None:
            if not getattr(application, "_closing", False):
                from core import quit_reason as _quit_reason
                _quit_reason.record("event-loop-exit", overwrite=False)
            _run_exit_step("application.quit", lambda: application.quit())
        _run_exit_step("log_repeat.flush_all", log_repeat.flush_all)
        _run_exit_step("delete_top_level_widgets", _delete_top_level_widgets)
        if controller_release is not None:
            _run_exit_step("controller_release", lambda: controller_release())
        _run_exit_step("instance_release", lambda: instance_release())
        _run_exit_step("portable_runtime.close", lambda: portable_runtime.close())


def import_probe(out_path: str, names: list) -> int:
    """tools/import_probe.py's way into the built exe, which has no interpreter of its own to lend:
    import each named module from inside the build, write each outcome to out_path (a windowed
    exe has no console), and stop at the first that fails. Touches no config, lock or window."""
    import importlib
    import traceback

    with open(out_path, "w", encoding="utf-8") as out:
        for name in names:
            try:
                module = importlib.import_module(name)
            except BaseException:
                out.write(f"FAIL {name}\n{traceback.format_exc()}")
                return 1
            out.write(f"ok {name} {getattr(module, '__file__', None) or 'built in'}\n")
    return 0


def register_autostart_for_setup() -> int:
    if portable_runtime.enabled():
        return 1
    try:
        exe = autostart_win.installed_exe()
        if exe is None:
            raise OSError("Only the installed Beamer app can start at sign-in")
        autostart_win.set_enabled(True, exe)
    except OSError as exc:
        LOGGER.warning("Could not enable start at sign-in from setup: %s", exc)
        return 1
    return 0


def cleanup_for_uninstall() -> int:
    if portable_runtime.enabled():
        return 1
    failed = False
    exe = autostart_win.installed_exe()
    if exe is None:
        LOGGER.warning("Could not remove start-at-sign-in tasks outside the installed app")
        failed = True
    else:
        try:
            autostart_win.set_enabled(False, exe)
        except OSError as exc:
            LOGGER.warning("Could not remove the per-user logon task: %s", exc)
            failed = True
    try:
        autostart_win.remove_legacy_task()
    except OSError as exc:
        LOGGER.warning("Could not remove the legacy logon task: %s", exc)
        failed = True
    for rule in (
        "Beamer Receiver (TCP-In)",
        "Beamer Pairing (UDP-In)",
        "Beamer Pairing (TCP-In)",
    ):
        try:
            result = autostart_win._run(
                ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule}"]
            )
            if result.returncode != 0:
                LOGGER.warning("Could not remove firewall rule %s: %s", rule, result.stderr or result.stdout)
                failed = True
        except OSError as exc:
            LOGGER.warning("Could not remove firewall rule %s: %s", rule, exc)
            failed = True
    return int(failed)


def clear_unpacked_copies(arguments=()) -> int:
    if arguments:
        return runtime_leftovers.clear_for_uninstall(arguments)
    return 0 if runtime_leftovers.clear(runtime_leftovers.roots()) else 1


if __name__ == "__main__":
    if sys.platform == "win32" and sys.argv[1:2] in (["--set-admin-mode"], ["--set-admin-startup"]):
        import admin_mode
        sys.exit(admin_mode.run_helper(sys.argv[1:]))
    # Before the single-instance lock, so a Beamer already running does not turn the probe away.
    if sys.argv[1:2] == ["--import-probe"]:
        sys.exit(import_probe(sys.argv[2], sys.argv[3:]))
    if sys.argv[1:2] == ["--enable-autostart"]:
        sys.exit(register_autostart_for_setup())
    if sys.argv[1:2] == ["--clear-unpacked-copies"]:
        sys.exit(clear_unpacked_copies(sys.argv[2:]))
    if sys.argv[1:2] == ["--uninstall-cleanup"]:
        sys.exit(cleanup_for_uninstall())
    main()
