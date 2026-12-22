"""Every settings row in the built window, opened repeatedly by a click, keeps its value.

Rows come from the real window's view tree on every page, not from a list kept here: grouped
option rows, their disclosures (and the rows nested inside them), capability sections, and the
Crossing page's additional-features deck. A disclosable row is clicked open and closed
BEAMER_ROW_OPENS times; an inline row has its title clicked as many times. Then the page is left
and reopened. After every step the row's own control values and shown state, the in-memory
settings, the settings file and the save calls must be unchanged. BEAMER_ROW_CENSUS_OUT, when
set, receives one JSON record per row; BEAMER_ROW_PAGES picks pages. Offscreen and unordered only.

The second test does the same with a value a person has just set: every settings control of
every row is changed by a click, pick, key or edit, through the real save to a real settings
file, then its row is opened, closed, left and returned to, and must still show and hold the new
value. Opening the Emergency return row once made the shortcut disappear. Then the
control is set back; anything the change leaves behind starts the window again from a fresh
fixture, so no later control runs on drifted settings. A change that reveals rows runs the census
on those rows too, before the value is set back. Its records go to BEAMER_ROW_CENSUS_OUT with
"-changed" before the extension.
"""

import contextlib
import faulthandler
import functools
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import AppKit
import objc

import kvm_bridge_app
import ledger
import login_item
import readiness_page
import settings_ledger
import settings_store
import widgets
from app_settings import PropertyRow
from grouped_settings import DisclosureRow, OptionRow, _OptionView
from inline_choice import InlineChoice
from key_codes import KEY_NAME_TO_CODE
from mac_app.tests.design_offscreen import offscreen_control_window, settle
from mac_app.tests.test_click_focus import mouse
from core.tests.audio_page_fixture import AudioFixture
from core.tests.phone_features import phone_features
from tools.onerow_mac_inventory import sections, walk

OPENS = max(1, int(os.environ.get("BEAMER_ROW_OPENS", "5")))
# Controls a person would not flip to see whether a row keeps its value: they remove or rebuild
# what is there, or change every row's words.
DESTRUCTIVE = ("clear", "reset", "erase", "remove", "forget", "unpair", "delete", "redraw", "draw it",
               "language")
RECORDERS = (widgets.KeyRecorder, widgets.JumpKeyRecorder)
GROUP_VIEW = {
    "enabled": True, "self_id": "census-self", "peers": [],
    "groups": [{"id": "census-group", "name": "Synthetic group", "pending_removals": 0, "members": [
        {"id": "census-self", "name": "This Mac", "platform": "mac"},
        {"id": "census-peer", "name": "Synthetic computer 1", "platform": "windows"}]}],
    "pending": [{"id": "census-request", "group": "Synthetic group", "name": "Synthetic laptop",
                 "detail": "asks to join", "kind": "join"}],
}
# Controls the changed-value pass may leave unsaved (NOSAVE) or unchanged (SKIP), and why, each read
# in the app's source. Any other NOSAVE or SKIP fails: a shown change that never reaches the settings
# is the lost value this census exists to catch. Keyed "row|control" as the records name them.
_DRAFT = "a draft the page keeps until its own button saves it"
_PICKER = "chooses what the rows below show or edit; not a setting"
_ONE = "has one choice in the synthetic window"
_ACTION = "the additional-action editor's draft, saved by its Save button"
EXPECTED = {
    "crossing/advanced/[untitled] Map tool|cells: Map tool": "the map's pointer tool; not a setting",
    "crossing/advanced/Action for new zones|popup: Action for the selected edge":
        "with no edge selected it picks the action for zones painted next; not a setting",
    "crossing/advanced/Host screen|popup: Host screen": _ONE,
    "crossing/advanced/Virtual machine|popup: Virtual machine": _ONE,
    "crossing/advanced/Guest screen|popup: Guest screen": _ONE,
    "crossing/advanced/Viewer setup checked|switch: Viewer setup checked":
        "a confirmation for this session only (display_peer_ui); not saved by design",
    "crossing/advanced/[untitled] Which sides|cells: Which sides":
        "Top and bottom hides the row when no wrap zone is set, so the census cannot read it back; "
        "not traced (open in CROSSFIX status)",
    "crossing/advanced/Display size|popup: Computer display size": _PICKER,
    "crossing/additional/[untitled] Saved action|popup: Saved action": _ONE,
    "crossing/additional/Saved action|popup: Saved action": _ONE,
    "crossing/additional/[untitled] Screen|popup: Screen": _ONE,
    "crossing/additional/Screen|popup: Screen": _ONE,
    "crossing/additional/Target computer|popup: Target computer": _ONE,
    "crossing/additional/[untitled] SSH target|popup: SSH target": _ONE,
    "crossing/additional/SSH target|popup: SSH target": _ONE,
    "crossing/additional/Escape target|popup: Escape target": _ACTION,
    "crossing/additional/[untitled] SSH address|text: SSH address": _ACTION,
    "crossing/additional/SSH address|text: SSH address": _ACTION,
    "crossing/additional/[untitled] User|text: User": _ACTION,
    "crossing/additional/User|text: User": _ACTION,
    "crossing/additional/[untitled] Desktop action|popup: Desktop action": _ACTION,
    "crossing/additional/Desktop action|popup: Desktop action": _ACTION,
    # Shown only once Desktop action is Desktop number; like its siblings it only previews until
    # Apply action (local_actions_ui since 81d3c9c0f), and Qt's editor waits for Save assignment.
    "crossing/additional/Desktop number|popup: Desktop number": _ACTION,
    "crossing/additional/Enable this action|switch: Enable this action": _ACTION,
    "crossing/additional/Corner|popup: Corner": _ACTION,
    "crossing/additional/Trigger shortcut|recorder: Jump straight here key": _ACTION,
    "crossing/additional/Rectangle left (%)|ruler: WinMac, Rectangle left (%), Nothing": _ACTION,
    "crossing/additional/Rectangle top (%)|ruler: WinMac, Rectangle top (%), Nothing": _ACTION,
    "crossing/additional/Rectangle width (%)|ruler: WinMac, Rectangle width (%), Nothing": _ACTION,
    "crossing/additional/Rectangle height (%)|ruler: WinMac, Rectangle height (%), Nothing": _ACTION,
    "crossing/additional/[untitled] Zone|popup: Zone": _ACTION,
    "crossing/additional/[untitled] Zone|popup: Side": _ACTION,
    "crossing/additional/[untitled] Zone|ruler: WinMac, Start of edge (%), Nothing": _ACTION,
    "crossing/additional/[untitled] Zone|ruler: WinMac, End of edge (%), Nothing": _ACTION,
    "crossing/additional/Zone|popup: Zone": _ACTION,
    "crossing/additional/Side|popup: Side": _ACTION,
    "crossing/additional/Start of edge (%)|ruler: WinMac, Start of edge (%), Nothing": _ACTION,
    "crossing/additional/End of edge (%)|ruler: WinMac, End of edge (%), Nothing": _ACTION,
    "crossing/additional/[untitled] Switch to Desktop shortcut|popup: Switch to Desktop shortcut": _ACTION,
    "crossing/additional/Switch to Desktop shortcut|popup: Switch to Desktop shortcut": _ACTION,
    "crossing/additional/[untitled] Excluded apps|text: Excluded apps": _ACTION,
    "crossing/additional/Excluded apps|text: Excluded apps": _ACTION,
    "features/Advanced key|popup: Advanced key": _PICKER,
    "features/Advanced key#2|popup: Advanced key": _PICKER,
    "features/Allow routed keys from|popup: From computer": _PICKER,
    "features/Allow routed keys from|popup: Advanced key": _PICKER,
    "design/[untitled] Show animations|cells: Show animations": "the All or Favourites filter of the tiles",
    "design/[untitled] Applies to|cells: Applies to": _PICKER,
    "design/[untitled] Show at|cells: Show at": "where the preview tiles play; not a setting",
    "design/Show at|cells: Show at": "where the preview tiles play; not a setting",
    **{f"design/Colour stop {n}|text: Colour stop {n}": _DRAFT + " (Apply custom colour)" for n in range(1, 9)},
    "design/Angle (degrees)|text: Gradient angle in degrees": _DRAFT + " (Apply custom colour)",
    "computers/Address|text: Address": _DRAFT + " (Connect)",
    "computers/First paired computer's port|text: First paired computer's port": _DRAFT + " (Connect)",
    "computers/First paired computer|text: Address": _DRAFT + " (Connect)",
    "computers/First paired computer|text: First paired computer's port": _DRAFT + " (Connect)",
    "computers/[untitled] Address|text: Address": _DRAFT + " (Connect)",
    "computers/[untitled] Address|text: First paired computer's port": _DRAFT + " (Connect)",
    "computers/[untitled] First paired computer's port|text: First paired computer's port": _DRAFT + " (Connect)",
    "transfers/[untitled] Drop target computer|popup: Screen": _ONE,
    "design/[untitled] Segmented|cells: Segmented": "switches between colour packs and custom colours",
    "design/[untitled] Segmented|cells: Colour pack": "switches between colour packs and custom colours",
    "design/[untitled] Match design with|popup: Match design with": _ONE,
    "mobile/Screen|popup: Screen": _ONE,
    "overview/[untitled] Profile|popup: Profile": _ONE,
    "transfers/Show a portal for dropping files|popup: Screen": _ONE,
    "transfers/Screen|popup: Screen": _ONE,
    # 1.6 wording (0f445df90, 6adf2e226): the same pickers and drafts under their new row titles.
    "features/Key to send|popup: Advanced key": _PICKER,
    "features/Key to allow|popup: Advanced key": _PICKER,
    "design/[untitled] Design applies to|cells: Design applies to": _PICKER,
    "design/[untitled] Design applies to|cells: Show animations": "the All or Favourites filter of the tiles",
    "design/[untitled] Design applies to|popup: Preview at": "where the preview tiles play; not a setting",
    "design/[untitled] Design applies to|cells: Segmented": "switches between colour packs and custom colours",
    "design/[untitled] Design applies to|cells: Colour source": "switches between colour packs and custom colours",
    "design/[untitled] Design applies to|cells: Colour pack": "switches between colour packs and custom colours",
    "design/[untitled] Design applies to|popup: Match design with": _ONE,
    "design/[untitled] Preview at|cells: Preview at": "where the preview tiles play; not a setting",
    "design/Preview at|cells: Preview at": "where the preview tiles play; not a setting",
    "transfers/Show a file drop target|popup: Screen": _ONE,
    "crossing/advanced/Screen size on the map|popup: Computer display size": _PICKER,
    "crossing/main/Screen size on the map|popup: Computer display size": _PICKER,
    "crossing/additional/[untitled] Desktop action assignment|popup: Desktop action assignment": _ONE,
    "crossing/additional/Desktop action assignment|popup: Desktop action assignment": _ONE,
    "crossing/additional/[untitled] Trigger screen|popup: Trigger screen": _ONE,
    "crossing/additional/Trigger screen|popup: Trigger screen": _ONE,
    "crossing/additional/Computer whose desktop changes|popup: Computer whose desktop changes": _ACTION,
    "crossing/additional/Desktop for fullscreen escape|popup: Desktop for fullscreen escape": _ACTION,
    "crossing/additional/[untitled] SSH user|text: SSH user": _ACTION,
    "crossing/additional/SSH user|text: SSH user": _ACTION,
    "crossing/additional/[untitled] Desktop number to configure|popup: Desktop number to configure": _ACTION,
    "crossing/additional/Desktop number to configure|popup: Desktop number to configure": _ACTION,
    "crossing/additional/[untitled] Apps excluded from fullscreen escape|text: Apps excluded from fullscreen escape": _ACTION,
    "crossing/additional/Apps excluded from fullscreen escape|text: Apps excluded from fullscreen escape": _ACTION,
}

# Rows the changed-value pass never shows in the synthetic window, and why. Anything else fails.
NEVER_SHOWN = {
    "computers/Shared desk": "holds only Approve and Refuse for a group request; the open pass opens it",
    "crossing/Crossing uses": "only for a shared desk with a paired desktop; the synthetic settings have none",
    "crossing/Custom painted zones": "only when custom painted zones exist",
    "crossing/Edge segments": "only when custom edge segments exist",
    "crossing/User": "only with an SSH target; the synthetic window has no SSH computer",
    "crossing/SSH user": "the same SSH-target row, now reached through the Crossing page's Additional deck; "
                         "the synthetic window has no SSH computer",
    "crossing/Desktop number": "only once an action is Desktop number, which one change of those draft "
                               "popups does not pick",
    "crossing/Which sides": "hidden until a wrap zone is set; its control is changed as [untitled] Which sides",
    "overview/Profile": "only in Same ways mode with a paired desktop and at least two shared profiles",
    # readiness_page.refresh_actions hides both while the setup card is on a step (ce7918507);
    # a test host whose Python has no Accessibility grant keeps the card on that step.
    "readiness/Accessibility": "hidden while the setup card asks for Accessibility, as it does on "
                               "a test host without that grant",
    "readiness/Control this Mac": "merged into Accessibility on macOS 15+ where post-event shares that pane",
    "readiness/Set up Beamer": "hidden while the setup card still has a step to show",
    # readiness_page.refresh_actions hides both when _audio_permissions_available() is False
    # (2a0e1947f); the synthetic window has no macOS audio permission adapter on controller.audio_service.
    "readiness/Microphone": "hidden in the synthetic window without a macOS audio permission adapter",
    "readiness/System Audio Recording": "hidden in the synthetic window without a macOS audio permission adapter",
    # The one-switch audio merge (1e35793a4) leaves these hidden while audio follows control.
    "audio/Computer": "hidden while audio follows the Mac in the synthetic window",
    "audio/Listen on this Mac": "hidden while audio follows the Mac in the synthetic window",
    "audio/Microphone": "hidden while audio follows the Mac in the synthetic window",
    "audio/Sound": "hidden while audio follows the Mac in the synthetic window",
    "audio/Routing status": "hidden while audio follows the Mac in the synthetic window",
    "audio/Send from this Mac": "hidden while audio follows the Mac in the synthetic window",
    "computers/Pending group requests": "holds only Approve and Refuse for a group request; the open pass opens it",
    "crossing/Screen": "only beside a wrap zone or notch target; the changed pass reaches it as a revealed row",
}
MISSING = "<absent>"
# Sharing bookkeeping: when and by whom a value last changed, and each machine's reported version.
STAMP = re.compile(r"(^|\.)(same_stamps|[a-z_]*set_at|[a-z_]*_by)(\.|$)|^crossing_desk\.status\.")


def control_values(root):
    """Every control value under one row, keyed by its order among the row's value-bearing views.
    Not by its place among all views: AppKit builds a button's own subviews when it first draws,
    which moved every later control on Crossing's first open without any value changing."""
    found = []
    index = 0
    for view in walk(root, include_hidden=True):
        if found and found[-1][0] == index:
            index += 1
        if isinstance(view, settings_ledger._CapabilityHeader):
            found.append((index, "state", view.row_ref().state.text))
        if isinstance(view, (widgets._Track, widgets._Tick)):
            found.append((index, type(view).__name__, bool(vars(view).get("on", False))))
        if (isinstance(view, widgets.Pressable)
                and view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole):
            found.append((index, str(view.accessibilityLabel()), str(view.accessibilityValue())))
        if isinstance(view, widgets.Pressable) and isinstance(vars(view).get("owner"), RECORDERS):
            found.append((index, "recorded key", repr(vars(view)["owner"].value)))
        attributes = (vars(view) if isinstance(view, (widgets._ControlBox, widgets._ResponsiveView,
                                                      widgets._RulerView, InlineChoice)) else {})
        owner = attributes.get("segmented_owner") or attributes.get("owner")
        if owner is not None and hasattr(owner, "value"):
            found.append((index, str(view.accessibilityLabel() or type(view).__name__), repr(owner.value)))
        elif isinstance(view, AppKit.NSPopUpButton):
            found.append((index, str(view.accessibilityLabel() or "choice"), str(view.titleOfSelectedItem())))
        elif isinstance(view, AppKit.NSTextField) and view.isEditable():
            found.append((index, str(view.accessibilityLabel() or "text"), str(view.stringValue())))
        elif isinstance(view, AppKit.NSSlider):
            found.append((index, str(view.accessibilityLabel() or "slider"), view.doubleValue()))
    return found


def summary(values):
    return "; ".join(f"{name}={value}" for _index, name, *rest in values
                     for value in [rest[-1] if rest else ""])


def by_id(value):
    """A list of entries with ids (peers, saved profiles) as a mapping, so entries compare by id."""
    if isinstance(value, list) and value and all(isinstance(item, dict) and "id" in item for item in value):
        return {str(item["id"])[:8]: item for item in value}
    return value


def differing_keys(before, after, prefix=""):
    """Setting paths whose leaf values differ, as 'path: old -> new'."""
    before, after = by_id(before), by_id(after)
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return [f"{prefix.rstrip('.')}: {json.dumps(before)[:60]} -> {json.dumps(after)[:60]}"]
    found = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key, MISSING), after.get(key, MISSING)
        if old != new:
            if old is MISSING or new is MISSING or not isinstance(old, (dict, list)):
                found.append(f"{prefix}{key}: {json.dumps(old)[:60]} -> {json.dumps(new)[:60]}")
            else:
                found += differing_keys(old, new, f"{prefix}{key}.")
    return found


def lost_on_restore(original, restored):
    """What setting a value back did not put back. A default written out for the first time and
    a when-or-who-changed-it stamp are not values the person set."""
    return [path for path in differing_keys(original, restored)
            if f'"{MISSING}" ->' not in path and not STAMP.search(path.split(":")[0])]


class Row:
    """One row found in the built window and how a person opens it."""

    def __init__(self, page, kind, title, view, owner):
        self.page, self.kind, self.title, self.view, self.owner = page, kind, title, view, owner
        self.id = ""
        self.parents = ()
        self.path = ()

    def shown(self):
        return not self.view.isHiddenOrHasHiddenAncestor() and self.view.window() is not None


class Control:
    """One settings control inside a row, as the changed-value pass finds it."""

    def __init__(self, kind, label, view, owner=None):
        self.kind, self.label, self.view, self.owner = kind, label, view, owner
        self.key = (kind, label, 0)
        self.enabled = True


def settings_controls(root):
    """The settings controls a person can change inside one row, shown ones in drawn order."""
    found, claimed, seen = [], set(), set()
    for view in walk(root):
        if id(view) in claimed or view.isHiddenOrHasHiddenAncestor():
            continue
        attributes = vars(view) if isinstance(view, (widgets.Pressable, widgets._ControlBox,
                                                    widgets._ResponsiveView, widgets._RulerView)) else {}
        owner = attributes.get("segmented_owner") or attributes.get("owner")
        label = str(view.accessibilityLabel() or "")
        control = None
        if (isinstance(view, widgets.Pressable) and isinstance(owner, RECORDERS)
                and not isinstance(owner, ledger._ShortcutLink)):
            # A recorder's label ends with the keys it holds ("Record Zoom out: ⌘ + -", "Shortcut
            # key, F13"); name it without them, or recording a key loses track of the very control
            # being checked. Qt's census names its recorders the same way.
            entry = getattr(owner, "entry", None)
            name = f"Record {entry.title}" if entry is not None else label.split(":")[0].split(",")[0]
            control = Control("recorder", name or "shortcut", view, owner)
        elif isinstance(view, InlineChoice):
            control = Control("popup", label or str(view.state.accessibilityLabel() or "choice"),
                              view, view.state)
        elif isinstance(view, widgets._RulerView):
            control = Control("ruler", str(owner.title or "ruler"), view, owner)
        elif (isinstance(view, (widgets._ControlBox, widgets._ResponsiveView)) and owner is not None
              and hasattr(owner, "value") and not isinstance(owner, RECORDERS)
              and id(owner) not in seen):
            seen.add(id(owner))
            control = Control("cells", label or type(owner).__name__, view, owner)
        elif (isinstance(view, widgets.Pressable)
              and view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole
              and getattr(view, "callback", None) is not None):
            control = Control("switch", label or "switch", view)
        elif isinstance(view, AppKit.NSPopUpButton):
            control = Control("popup", label or "choice", None, view)
        elif isinstance(view, AppKit.NSSlider):
            control = Control("slider", label or "slider", view)
        elif (isinstance(view, AppKit.NSTextField) and view.isEditable()
              and not isinstance(view, AppKit.NSSecureTextField)):
            control = Control("text", label or str(view.placeholderString() or "text"), view)
        if control is None:
            continue
        if control.kind == "popup":
            control.enabled = bool(control.owner.isEnabled())
        elif control.kind in ("switch", "recorder"):
            control.enabled = bool(getattr(view, "enabled", True))
        elif control.kind in ("cells", "ruler"):
            control.enabled = bool(getattr(owner, "enabled", True))
        else:
            control.enabled = bool(view.isEnabled())
        if control.kind in ("recorder", "popup", "cells", "ruler"):
            claimed.update(id(child) for child in walk(view, include_hidden=True))
        ordinal = sum(1 for other in found if other.key[:2] == (control.kind, control.label))
        control.key = (control.kind, control.label, ordinal)
        found.append(control)
    return found


def single_key(recorder):
    """A recorder that takes one key alone: a key recorder, or the switching key's."""
    entry = getattr(recorder, "entry", None)
    return isinstance(recorder, widgets.KeyRecorder) or (entry is not None and entry.kind == "trigger")


def option_title(row):
    if isinstance(row, DisclosureRow):
        return str(row.button.view.title())
    if isinstance(row, OptionRow):
        return row.title.text or ""
    if isinstance(row, PropertyRow):
        return row.words.text or ""
    if isinstance(row, ledger.Row):
        return row.name.text or ""
    return row.caption or ""


def title_view(row):
    if isinstance(row, OptionRow):
        return row.title.view
    if isinstance(row, (PropertyRow, widgets.FieldRow)):
        return row.words.view
    if isinstance(row, ledger.Row):
        return row.name.view
    return row.row.title.view


class _ModalGuard(AppKit.NSObject):
    """Ends any modal session at once, so an alert or panel cannot hang the run; each is noted."""

    def check_(self, _timer):
        window = AppKit.NSApp.modalWindow()
        if window is not None:
            self.sink.append(f"a modal window opened ({window.title() or type(window).__name__}) and was ended")
            AppKit.NSApp.abortModal()


class _Errors(logging.Handler):
    def __init__(self, sink):
        super().__init__(logging.ERROR)
        self.sink = sink

    def emit(self, record):
        self.sink.append(f"logged {record.levelname}: {record.getMessage()[:160]}")


class CensusBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        cls.enterClassContext(phone_features())

    def setUp(self):
        # Nothing here reaches the person's own Mac: a home of its own (ssh-keygen reads its
        # known_hosts from there) and no login item registered or opened.
        home = tempfile.TemporaryDirectory(prefix="row-census-home-")
        self.addCleanup(home.cleanup)
        self.enterContext(patch.dict(os.environ, HOME=home.name))
        self.enterContext(patch.object(login_item, "status", return_value=login_item.NOT_FOUND))
        self.enterContext(patch.object(login_item, "is_enabled", return_value=False))
        for name in ("set_enabled", "open_system_settings"):
            self.enterContext(patch.object(login_item, name, side_effect=AssertionError("login item forbidden")))
        # Every exception, logged error, modal window, sheet and app notice is an event; any event
        # during a row's or control's check fails it.
        self.events = []
        handler = _Errors(self.events)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.enterContext(patch.object(sys, "excepthook", lambda kind, error, _trace: self.events.append(
            f"raised {kind.__name__}: {error}")))
        self.enterContext(patch.object(sys, "unraisablehook", lambda unraisable: self.events.append(
            f"raised {type(unraisable.exc_value).__name__}: {unraisable.exc_value}")))
        guard = _ModalGuard.alloc().init()
        guard.sink = self.events
        timer = AppKit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.25, guard, "check:", None, True)
        AppKit.NSRunLoop.currentRunLoop().addTimer_forMode_(timer, AppKit.NSModalPanelRunLoopMode)
        self.addCleanup(timer.invalidate)
        self.windows = contextlib.ExitStack()
        self.addCleanup(lambda: self.windows.close())
        self.build()

    def build(self):
        """A fresh synthetic window and settings store, cleaned up with `self.windows`."""
        windows = self.windows
        control = offscreen_control_window(paired=True, cleanup=windows.callback)
        self.control = control
        windows.callback(control.window.close)
        windows.callback(control.previews.stop)
        windows.callback(control.appearance_watch.stop)
        self.builds = getattr(self, "builds", 0) + 1
        control.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
        store = control.settings_store
        from core import pairing
        store._cache["peers"].append(pairing.peer_entry(
            bytes([2]) * 16, "Synthetic phone", "ios", 0, pairing._b64(bytes([3]) * 32), "", 100))
        # As a real pairing records it; otherwise the first save writes it and every change back
        # would look like a lost value.
        store._cache["mobile_ever_paired"] = True
        book = control.controller.book
        windows.enter_context(patch.object(book, "read", side_effect=lambda: store._cache["peers"]))
        windows.enter_context(patch.object(book, "peers", side_effect=lambda: store._cache["peers"]))
        control.panel.refresh()
        control.mobile_workbench.refresh()
        # A computer group with a request waiting, which is when Readiness shows its Shared desk row.
        control.panel.groups.runtime = SimpleNamespace(view=lambda: GROUP_VIEW)
        control.panel.groups.refresh(force=True)
        readiness_page.refresh(control)
        say = control._say

        def said(message, ink="ink_2"):
            if ink in ("amber", "fault", "danger", "red"):
                self.events.append(f"the window said ({ink}): {message}")
            return say(message, ink)

        control._say = said
        store.path.write_bytes(json.dumps(store.current(), sort_keys=True).encode("utf-8"))
        self.store = store
        self.rebase()

    def rebuild(self):
        """Start again from a fresh synthetic window, as a restart from the earlier settings would."""
        with objc.autorelease_pool():
            self.windows.close()
            self.windows = contextlib.ExitStack()
            self.build()

    def rebase(self):
        """What every later check compares with: the settings as they are now."""
        self.file_before = self.store.path.read_bytes()
        self.memory_before = json.dumps(self.store.current(), sort_keys=True)
        self.saves_before = self.saves()

    def saves(self):
        return len(self.store.save.mock_calls), len(self.store.save_settings.mock_calls)

    def settings_problem(self):
        if json.dumps(self.store.current(), sort_keys=True) != self.memory_before:
            return "in-memory settings changed"
        if self.store.path.read_bytes() != self.file_before:
            return "settings file changed"
        if self.saves() != self.saves_before:
            return "a save was requested"
        return None

    def click(self, view):
        """A left click at the view's centre, through the window like a person's."""
        window = self.control.window
        ancestor = view.superview()
        while ancestor is not None:
            if isinstance(ancestor, AppKit.NSScrollView):
                document = ancestor.documentView()
                document.scrollRectToVisible_(view.convertRect_toView_(view.bounds(), document))
            ancestor = ancestor.superview()
        settle(window)
        down = mouse(window, view, AppKit.NSEventTypeLeftMouseDown)
        up = mouse(window, view, AppKit.NSEventTypeLeftMouseUp)
        hit = window.contentView().superview().hitTest_(down.locationInWindow())
        button = hit
        while button is not None and not isinstance(button, AppKit.NSButton):
            button = button.superview()
        if button is not None:
            # NSButton.mouseDown_ tracks until a button-up that never arrives offscreen.
            button.performClick_(None)
        else:
            window.sendEvent_(down)
            if hit is not None:
                hit.mouseDown_(down)
            window.sendEvent_(up)
            if hit is not None:
                hit.mouseUp_(up)
        settle(window)
        return hit

    def show_page(self, page, extras=None):
        self.control._select_page(page)
        if extras == "advanced":
            self.control.crossing_page.show_advanced_edges(True)
        elif extras is not None:
            self.control.crossing_page.show_advanced_edges(False)
            self.control.crossing_page.show_extras(bool(extras))
        settle(self.control.window)

    def enumerate_rows(self, page, extras=None):
        """Rows on the page as it is drawn, opening each disclosure to reach the rows inside.
        A row without words that holds settings controls is named by its first control; one
        without words or controls is counted in `self.untitled`, as nothing in it can change."""
        found, seen = [], set()
        hidden = []

        def visit(root, parents=()):
            nonlocal hidden
            for view in walk(root, include_hidden=True):
                metadata = widgets.view_metadata(view)
                owner = metadata.get("list_row_owner") if isinstance(view, _OptionView) else None
                if isinstance(view, ledger.Row):
                    owner = view
                elif not isinstance(owner, OptionRow):
                    owner = metadata.get("property_owner") or metadata.get("field_owner")
                if owner is None or id(view) in seen:
                    continue
                seen.add(id(view))
                title = option_title(owner)
                kind = None
                if not title and isinstance(owner, OptionRow):
                    held = settings_controls(view)
                    if len(held) == 1 and held[0].kind == "switch":
                        # A row that is just a switch carries its words on the switch (Same ways
                        # on every computer, Wrap round): name it by them.
                        title, kind = held[0].label, "switch-row"
                    elif held:
                        title, kind = f"[untitled] {held[0].label}", "untitled"
                    elif not view.isHiddenOrHasHiddenAncestor():
                        self.untitled.add(f"{page}/{type(owner).__name__}#{len(self.untitled)}")
                if not title:
                    continue
                if view.isHiddenOrHasHiddenAncestor():
                    hidden.append(f"{page}/{title}")
                    continue
                kind = kind or ("peer" if owner is view else
                                "disclosure" if isinstance(owner, DisclosureRow) else
                                "inline" if isinstance(owner, OptionRow) else
                                "property" if isinstance(owner, PropertyRow) else "field")
                found.append(Row(page, kind, title, view, owner))
                found[-1].parents = parents
                found[-1].path = (*(option_title(parent) for parent in parents), kind, title)
                if isinstance(owner, DisclosureRow):
                    # Through the button's own action, as a click: some disclosures show their
                    # contents from that action (Other crossing controls shows the machine list).
                    was_open = owner.is_open
                    if not was_open:
                        owner.button.view.performClick_(None)
                        if not owner.is_open:
                            owner.set_open(True)
                    settle(self.control.window)
                    visit(owner.well.view, (*parents, owner))
                    if not was_open and owner.is_open:
                        owner.button.view.performClick_(None)
                        if owner.is_open:
                            owner.set_open(False)
                    settle(self.control.window)

        self.untitled = getattr(self, "untitled", set())
        visit(self.control.pages[page])
        for section in sections(self.control, page):
            title = section.row.title.text or section.key
            if not isinstance(section, settings_ledger.CapabilitySection):
                # A grouped page's section is an always-open panel; its rows are found above, and
                # the panel itself is checked as a whole.
                if section.view.isHiddenOrHasHiddenAncestor():
                    hidden.append(f"{page}/{title}")
                else:
                    found.append(Row(page, "panel", f"[panel] {title}", section.view, section))
                continue
            if section.view.isHiddenOrHasHiddenAncestor():
                hidden.append(f"{page}/{title}")
                continue
            if section.row.view.isHidden():
                # Shown without its header: there is nothing to click, so its values are checked
                # as they stand and after leaving the page.
                found.append(Row(page, "section-headless", f"[headless] {title}", section.view, section))
                continue
            disclosable = not section.always_open and section.inline_control is None
            found.append(Row(page, "section" if disclosable else "section-inline", title,
                             section.row.view, section))
            found[-1].key = section.key
        names = {}
        deck = "" if extras is None else ("advanced/" if extras == "advanced" else "additional/" if extras else "main/")
        for row in found:
            row.path = row.path or (row.kind, row.title)
            base = f"{page}/{deck}{row.title}"
            names[base] = names.get(base, 0) + 1
            row.id = base if names[base] == 1 else f"{base}#{names[base]}"
        return found, hidden

    def open_parents(self, row):
        """Unfold the disclosures a nested row sits in, as a person would before reaching it."""
        for parent in row.parents:
            if parent.button.view.window() is self.control.window and not parent.is_open:
                self.click(parent.button.view)

    def find_again(self, row, extras):
        """The row as the window draws it now: the same view while it is there, else the row
        with the same place among its disclosures and the same count among rows of that place,
        so an earlier row of the same title hiding cannot stand in for it."""
        if row.view.window() is self.control.window:
            self.open_parents(row)
            if row.shown():
                return row
        rows = self.enumerate_rows(row.page, extras)[0]
        fresh = next((other for other in rows if other.view is row.view), None)
        if fresh is None:
            same = [other for other in rows if other.path == row.path]
            ordinal = getattr(row, "ordinal", None)
            if ordinal is None:
                fresh = next((other for other in rows if other.id == row.id), None)
            elif ordinal < len(same):
                fresh = same[ordinal]
        if fresh is not None:
            fresh.ordinal = getattr(row, "ordinal", None)
            self.open_parents(fresh)
        return fresh

    def number(self, rows):
        """Each row's count among rows with the same place, for find_again."""
        counts = {}
        for row in rows:
            row.ordinal = counts.get(row.path, 0)
            counts[row.path] = row.ordinal + 1
        return rows

    def open_once(self, row):
        """Open then close a disclosable row by clicks; click an inline row's title."""
        if row.kind == "disclosure":
            target = row.owner.button.view
            self.click(target)
            if not row.owner.is_open:
                return "did not open on click"
            if row.owner.well.view.isHidden():
                return "opened without showing its contents"
            problem = self.check(row)
            if problem:
                return f"after opening: {problem}"
            self.click(target)
            if row.owner.is_open:
                return "did not close on click"
        elif row.kind == "section":
            self.click(row.owner.row.view)
            if not row.owner.is_open:
                return "did not open on click"
            problem = self.check(row)
            if problem:
                return f"after opening: {problem}"
            self.click(row.owner.row.view)
            if row.owner.is_open:
                return "did not close on click"
        elif row.kind == "panel":
            self.click(row.owner.row.title.view)
        elif row.kind in ("switch-row", "untitled", "section-headless"):
            # No words to click apart from a control (a click would change it): the values are
            # checked as they stand, and again after leaving the page.
            pass
        else:
            self.click(title_view(row.owner))
        problem = self.check(row)
        return f"after closing: {problem}" if problem else None

    def check(self, row):
        now = control_values(row.view)
        if now != row.before:
            return f"value {summary(row.before)!r} became {summary(now)!r}"
        state = self.state(row)
        if state != row.state_before:
            return f"shown state {row.state_before!r} became {state!r}"
        return self.settings_problem()

    @staticmethod
    def state(row):
        if row.kind == "panel":
            return row.owner.row.title.text
        if row.kind.startswith("section"):
            state = getattr(row.owner.row, "state", None)
            return state.text if state is not None else row.owner.row.summary.text
        return option_title(row.owner)

    def open_repeatedly(self, row, extras):
        """Open and close the row OPENS times, leave the page and come back. Returns the row as it
        is now, how many opens passed and the first problem; an event on the way is a problem."""
        page = row.page
        leave = "app" if page != "app" else "design"
        row.before = control_values(row.view)
        row.state_before = self.state(row)
        events = len(self.events)
        problem = None
        opened = 0
        for _ in range(OPENS):
            if not row.shown():
                problem = "row disappeared"
                break
            try:
                problem = self.open_once(row)
            except Exception as error:
                problem = f"raised {type(error).__name__}: {error}"
            if problem:
                break
            opened += 1
        if problem is None:
            self.show_page(leave)
            self.show_page(page, extras)
            fresh = self.find_again(row, extras)
            if fresh is None:
                problem = "row missing after leaving and reopening the page"
            else:
                fresh.before, fresh.state_before = row.before, row.state_before
                problem = self.check(fresh)
                if problem:
                    problem = f"after returning to the page: {problem}"
                row = fresh
        if problem is None and len(self.events) > events:
            problem = "; ".join(self.events[events:])
        return row, opened, problem

    def census_row(self, row, extras):
        self.show_page(row.page, extras)
        row = self.find_again(row, extras) or row
        row, opened, problem = self.open_repeatedly(row, extras)
        after = control_values(row.view) if row.view.window() is not None else []
        return dict(
            platform="mac", page=row.page, row=row.id, title=row.title, kind=row.kind,
            opened=opened, before=summary(row.before), after=summary(after),
            before_sha=hashlib.sha256(repr(row.before).encode()).hexdigest()[:12],
            after_sha=hashlib.sha256(repr(after).encode()).hexdigest()[:12],
            state_before=row.state_before, state_after=self.state(row),
            result="FAIL" if problem else "PASS", problem=problem or "")

    def passes(self):
        """Each page once, the Crossing page's two decks apart; BEAMER_ROW_PAGES picks pages, and
        crossing:main or crossing:additional one deck."""
        wanted = os.environ.get("BEAMER_ROW_PAGES", "").split(",")
        result = [(page, None) for page in self.control.pages if page != "crossing"]
        result += [("crossing", False), ("crossing", True), ("crossing", "advanced")]
        decks = {None: None, False: "crossing:main", True: "crossing:additional", "advanced": "crossing:advanced"}
        return [(page, extras) for page, extras in result
                if wanted == [""] or page in wanted or decks[extras] in wanted]

    def finish(self, records, hidden_seen, suffix=""):
        shown_titles = {f"{record['page']}/{record['title']}" for record in records}
        never_shown = sorted(hidden_seen - shown_titles)
        output = os.environ.get("BEAMER_ROW_CENSUS_OUT")
        if output:
            stem, extension = os.path.splitext(output)
            with open(f"{stem}{suffix}{extension or '.json'}", "w", encoding="utf-8") as stream:
                json.dump(dict(platform="mac", opens=OPENS, never_shown=never_shown,
                               untitled_without_controls=sorted(self.untitled), rows=records),
                          stream, ensure_ascii=False, indent=1)
        failures = [f"{record['row']}{' / ' + record['control'] if record.get('control') else ''}: "
                    f"{record['problem']}" for record in records if record["result"] == "FAIL"]
        counts, by_page = {}, {}
        for record in records:
            by_page[record["page"]] = by_page.get(record["page"], 0) + 1
            counts[record["result"]] = counts.get(record["result"], 0) + 1
        restarts = sum(1 for record in records if record.get("restarted"))
        print(f"ROWCENSUS_SUMMARY{suffix.replace('-', '_').upper()} platform=mac records={len(records)} "
              f"{json.dumps(counts, sort_keys=True)} restarts={restarts} never_shown={len(never_shown)} "
              f"untitled_without_controls={len(self.untitled)} opens={OPENS} "
              f"pages={json.dumps(by_page, sort_keys=True)} never_shown_rows={json.dumps(never_shown)}",
              flush=True)
        return by_page, failures, never_shown


class RowCensusTests(CensusBase):
    def test_every_row_keeps_its_value_when_opened_repeatedly(self):
        records = []
        hidden_seen = set()
        for page, extras in self.passes():
            self.show_page(page, extras)
            rows, hidden = self.enumerate_rows(page, extras)
            hidden_seen.update(hidden)
            for row in self.number(rows):
                records.append(self.census_row(row, extras))
                print("ROWCENSUS " + json.dumps(records[-1]), flush=True)
        by_page, failures, _never_shown = self.finish(records, hidden_seen)
        if not os.environ.get("BEAMER_ROW_PAGES"):
            # Overview now owns editable quick controls as well as navigation and summaries.
            self.assertEqual(set(by_page), set(self.control.pages),
                             "An editable settings page had no rows")
        self.assertEqual(failures, [], "\n".join(failures))


class ChangedRowCensusTests(CensusBase):
    """Each control with a value a person has just set, saved through the real store."""

    def setUp(self):
        super().setUp()
        # A hang guard, not an acceptance limit: the Crossing additional deck needs longer on a loaded Mac.
        faulthandler.dump_traceback_later(int(os.environ.get("BEAMER_CENSUS_WATCHDOG", "3000")), exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)

    def build(self):
        super().build()
        store = self.store
        store.legacy_path = store.path.with_name(settings_store.LEGACY_FILE)
        store._loaded_files = store._file_state()
        # The fixture's saves are inert mocks; these write the real file and keep the call count.
        store.save = Mock(wraps=functools.partial(settings_store.SettingsStore.save, store))
        store.save_settings = Mock(wraps=functools.partial(settings_store.SettingsStore.save_settings, store))
        control = self.control
        control.audio_page._service = AudioFixture()
        control.audio_page.automatic.service = control.audio_page._service
        control._apply_settings = lambda: type(control)._apply_settings(control)
        # As the app wires it: the link's peers, clipboard and per-machine switches go through
        # the same store, not the fixture's in-memory book.
        control.controller.book = store.book()
        # The menu bar app wires a machine row's switches; this is its own code over a stand-in
        # for the parts of it these handlers touch.
        tray_class = kvm_bridge_app.TrayApp
        tray = SimpleNamespace(
            settings_store=store, controller=control.controller, control_window=control,
            logger=logging.getLogger("row-census"),
            notify_user=lambda *words: self.events.append(f"the app said: {' — '.join(map(str, words))}"),
            desktop_context=None,
            windows_input=SimpleNamespace(server=SimpleNamespace(peers_changed=lambda: None)),
            refresh_status=lambda _sender: None)
        tray._switch = functools.partial(tray_class._switch, tray)
        control.direction_handler = functools.partial(tray_class._set_direction, tray)
        control.left_out_handler = functools.partial(tray_class._set_left_out, tray)
        control.desktop_context_handler = functools.partial(tray_class._set_desktop_context, tray)
        self.rebase()

    # Controls --------------------------------------------------------------------------------

    def controls(self, root, disabled=False):
        """The settings controls a person can change inside one row, in drawn order; with
        `disabled`, only those shown but greyed out."""
        return [control for control in settings_controls(root) if control.enabled != disabled]

    def locate(self, row, key):
        return next((control for control in self.controls(row.view) if control.key == key), None)

    @staticmethod
    def value(control):
        if control.kind == "recorder":
            return control.owner.value
        if control.kind == "switch":
            return str(int(bool(control.view.accessibilityValue())))
        if control.kind == "popup":
            return str(control.owner.titleOfSelectedItem())
        if control.kind in ("cells", "ruler"):
            return repr(control.owner.value)
        if control.kind == "slider":
            return control.view.doubleValue()
        return str(control.view.stringValue())

    def press(self, view, before):
        """A click, and VoiceOver's press if the click did not reach it."""
        self.click(view)
        if before() is not None:
            return "click"
        view.accessibilityPerformPress()
        settle(self.control.window)
        return "accessibility press after a click changed nothing"

    def key_event(self, code, flags=0):
        return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), flags, 0, self.control.window.windowNumber(), None,
            "j", "j", False, code)

    def record(self, control, value):
        """Arm the recorder by a click and press `value` on it; False if it cannot be typed."""
        owner = control.owner
        if single_key(owner):
            if value not in KEY_NAME_TO_CODE:
                return False
            event = self.key_event(KEY_NAME_TO_CODE[value])
        else:
            parts = (value or "").split("+")
            codes = {"j": 38, "k": 40}
            if len(parts) < 2 or parts[-1] not in codes:
                return False
            flags = 0
            for name, flag in (("ctrl", AppKit.NSEventModifierFlagControl), ("alt", AppKit.NSEventModifierFlagOption),
                               ("shift", AppKit.NSEventModifierFlagShift), ("cmd", AppKit.NSEventModifierFlagCommand)):
                if name in parts[:-1]:
                    flags |= flag
            event = self.key_event(codes[parts[-1]], flags)
        self.click(control.view)
        if owner.monitor is None:
            control.view.accessibilityPerformPress()
        owner._recorded(event)
        return True

    def change(self, control, option=None):
        """Change the control the way a person would (a list or choice takes `option`, else its
        first other one); returns how, or None if it has no other value."""
        old = self.value(control)
        changed = lambda: None if self.value(control) == old else True
        if control.kind == "recorder":
            if single_key(control.owner):
                target = next(name for name in ("f8", "f9", "f7") if name != old)
            else:
                # Without Option: the default switching key is Right Option, and a jump chord
                # holding the switching key's modifier is refused (core ways.check_jump_key).
                target = "ctrl+shift+k" if old == "ctrl+shift+j" else "ctrl+shift+j"
            if not self.record(control, target):
                return None
            return f"recorded {target}"
        if control.kind == "switch":
            return self.press(control.view, changed)
        if control.kind == "popup":
            popup = control.owner
            current = popup.indexOfSelectedItem()
            index = option if option is not None else next(
                (i for i in range(popup.numberOfItems()) if i != current
                 and popup.itemAtIndex_(i).isEnabled() and not popup.itemAtIndex_(i).isSeparatorItem()), None)
            if index is None or index == current:
                return None
            if control.view is not None:
                control.view.choose(index)
            else:
                popup.selectItemAtIndex_(index)
                popup.sendAction_to_(popup.action(), popup.target())
            return f"picked {popup.itemAtIndex_(index).title()}"
        if control.kind == "cells":
            # Found again each time: a choice may rebuild its cells.
            cells = self.cells(control)
            for number, cell in enumerate(cells):
                if (option is None or number == option) and str(cell.accessibilityValue()) != "1":
                    how = self.press(cell, changed)
                    if changed():
                        return f"{how} on {cell.accessibilityLabel() or 'a choice'}"
            return None
        if control.kind == "ruler":
            control.view.accessibilityPerformIncrement()
            if not changed():
                control.view.accessibilityPerformDecrement()
            return "VoiceOver increment" if changed() else None
        if control.kind == "slider":
            slider = control.view
            step = (slider.maxValue() - slider.minValue()) / 10 or 1
            value = slider.doubleValue() + step
            if value > slider.maxValue():
                value = slider.doubleValue() - step
            slider.setDoubleValue_(value)
            slider.sendAction_to_(slider.action(), slider.target())
            return f"slid to {value:g}"
        text = old.strip()
        self.type_text(control.view, str(int(text) + 1) if text.isdigit() else (f"{text} 2" if text else "Census"))
        return "typed and left the field"

    def type_text(self, field, text):
        field.setStringValue_(text)
        delegate = field.delegate()
        for name, selector in ((AppKit.NSControlTextDidChangeNotification, "controlTextDidChange:"),
                               (AppKit.NSControlTextDidEndEditingNotification, "controlTextDidEndEditing:")):
            if delegate is not None and delegate.respondsToSelector_(selector):
                getattr(delegate, selector.replace(":", "_"))(
                    AppKit.NSNotification.notificationWithName_object_(name, field))
        if field.action() is not None:
            field.sendAction_to_(field.action(), field.target())

    def restore(self, control, old):
        """Set the control back the way it was changed."""
        if self.value(control) == old:
            return "already"
        if control.kind == "recorder":
            if self.record(control, old):
                return "recorded back"
            control.owner.set_value(old)
            control.owner.on_change(old)
            return "set back directly (the old value cannot be typed)"
        if control.kind == "switch":
            return self.press(control.view, lambda: None if self.value(control) != old else True)
        if control.kind == "popup":
            popup = control.owner
            index = popup.indexOfItemWithTitle_(old)
            if control.view is not None:
                control.view.choose(index)
            else:
                popup.selectItemAtIndex_(index)
                popup.sendAction_to_(popup.action(), popup.target())
            return "picked back"
        if control.kind == "cells":
            for cell in self.cells(control):
                self.press(cell, lambda: None if self.value(control) != old else True)
                if self.value(control) == old:
                    return "pressed back"
            return "no choice gives the old value"
        if control.kind == "ruler":
            control.view.accessibilityPerformDecrement()
            if self.value(control) != old:
                control.view.accessibilityPerformIncrement()
                control.view.accessibilityPerformIncrement()
            return "VoiceOver back"
        if control.kind == "slider":
            control.view.setDoubleValue_(float(old))
            control.view.sendAction_to_(control.view.action(), control.view.target())
            return "slid back"
        self.type_text(control.view, old)
        return "typed back"

    def after_change(self):
        """Let the change land; a sheet is an event, and is dismissed."""
        self.control._flush()
        window = self.control.window
        settle(window)
        sheet = window.attachedSheet()
        if sheet is not None:
            self.events.append(f"a sheet opened ({sheet.title() or type(sheet).__name__}) and was dismissed")
            window.endSheet_(sheet)
            settle(window)

    def snapshot(self):
        return json.dumps(self.store.current(), sort_keys=True), self.saves(), self.store.path.read_bytes()

    def put_back(self, row, extras, key, old, start):
        """Set the control back, then check the settings came back too. Anything left behind
        starts the window again, so no later control runs on drifted settings. Returns the row as
        it is now (None after a restart), the problem setting it back raised, and what was left."""
        problem = None
        fresh = self.find_again(row, extras)
        back = self.locate(fresh, key) if fresh is not None else None
        if back is not None and self.value(back) != old:
            try:
                self.restore(back, old)
            except Exception as error:
                problem = f"setting it back raised {type(error).__name__}: {error}"
            self.after_change()
            fresh = self.find_again(row, extras)
            back = self.locate(fresh, key) if fresh is not None else None
        left = lost_on_restore(json.loads(start[0]), self.store.current())
        if back is None or self.value(back) != old:
            left = left or [f"the control shows {self.value(back) if back else 'nothing'!r}, not {old!r}"]
        if left:
            self.rebuild()
            return None, problem, left
        self.rebase()
        return fresh, problem, left

    # The pass --------------------------------------------------------------------------------

    def shown_rows(self, page, extras):
        """The rows the page draws now, without opening anything: a quick test for a reveal."""
        decks = [extras] + ([not extras] if page == "crossing" and extras is not None else [])
        shown = set()
        for deck in decks:
            if deck != extras:
                self.show_page(page, deck)
            for view in walk(self.control.pages[page]):
                metadata = widgets.view_metadata(view)
                owner = (metadata.get("list_row_owner") or metadata.get("property_owner")
                         or metadata.get("field_owner") or (view if isinstance(view, ledger.Row) else None))
                if owner is not None and not view.isHiddenOrHasHiddenAncestor():
                    shown.add(id(view))
        if len(decks) > 1:
            self.show_page(page, extras)
        return shown

    def reveal(self, row, extras, covered, records, depth, how):
        """Census every row a change has just shown, while it is shown; on Crossing, on both its
        decks (the Ways switch among the extras shows Crossing uses on the main deck)."""
        decks = [extras] + ([not extras] if row.page == "crossing" and extras is not None else [])
        builds = self.builds
        for deck in decks:
            if deck != extras:
                self.show_page(row.page, deck)
            for shown_row in self.number(self.enumerate_rows(row.page, deck)[0]):
                if self.builds != builds:
                    # A revealed row's control left something behind and the window started
                    # again, which also undid the change that showed these rows.
                    break
                name = f"{shown_row.page}/{shown_row.title}"
                if name in covered:
                    continue
                covered.add(name)
                self.rebase()
                revealed = self.census_row(shown_row, deck)
                revealed.update(revealed_by=f"{row.id}: {how}", control="", note="open census of a revealed row")
                records.append(revealed)
                print("ROWCENSUS_CHANGED " + json.dumps(revealed), flush=True)
                self.changed_row(shown_row, deck, covered, records, depth + 1, revealed_by=f"{row.id}: {how}")
                self.show_page(row.page, deck)
        self.show_page(row.page, extras)

    def orphans(self, panel, tried):
        """A panel's own choices and switches that sit in no titled row (Design's colour source,
        the custom colour's Solid or Gradient): only the panel reaches them."""
        titled = [row.view for row in self.enumerate_rows(panel.page)[0] if row.kind != "panel"]
        found = []
        for control in self.controls(panel.view):
            view = control.view if control.view is not None else control.owner
            if control.key not in tried and not any(view.isDescendantOf_(other) for other in titled):
                found.append(control)
        return found

    def options(self, control):
        if control.kind == "popup":
            return [i for i in range(control.owner.numberOfItems())
                    if control.owner.itemAtIndex_(i).isEnabled()
                    and not control.owner.itemAtIndex_(i).isSeparatorItem()
                    and i != control.owner.indexOfSelectedItem()]
        if control.kind == "cells":
            return list(range(len(self.cells(control))))
        return [None]

    def explore(self, row, extras, covered, records, depth, tried=None):
        """Try every choice and switch in the row, saved or draft, for rows it shows; then set it
        back. Two levels: a choice that shows a count, and the count that shows its items. A
        reveal is looked for only when the page draws more rows than before, which keeps every
        option affordable."""
        panel = row.kind == "panel"
        tried = set() if tried is None else tried
        candidates = self.orphans(row, tried) if panel else self.controls(row.view)
        tried.update(control.key for control in candidates)
        for candidate in candidates:
            if candidate.kind not in ("popup", "cells", "switch") or any(
                    word in candidate.label.lower() for word in DESTRUCTIVE):
                continue
            # An earlier candidate may have rebuilt and disposed the window; re-locate before reading options.
            fresh = self.find_again(row, extras)
            current = self.locate(fresh, candidate.key) if fresh is not None else None
            if current is None:
                continue
            row = fresh
            for option in self.options(current):
                with objc.autorelease_pool():
                    fresh = self.find_again(row, extras)
                    control = self.locate(fresh, candidate.key) if fresh is not None else None
                    if control is None:
                        break
                    row = fresh
                    start = self.snapshot()
                    old = self.value(control)
                    before = self.shown_rows(row.page, extras)
                    events = len(self.events)
                    try:
                        how = self.change(control, option)
                    except Exception as error:
                        records.append(self.failure(row, control, f"choosing it raised {type(error).__name__}: {error}"))
                        how = None
                    if how is None:
                        continue
                    self.after_change()
                    if self.shown_rows(row.page, extras) - before:
                        self.reveal(row, extras, covered, records, depth, f"{control.label} {how}")
                    if panel and depth < 1:
                        # A choice this one shows that again sits in no row (Custom shows Gradient).
                        self.show_page(row.page, extras)
                        self.explore(self.find_again(row, extras) or row, extras, covered, records,
                                     depth + 1, tried)
                    if len(self.events) > events:
                        records.append(self.failure(row, control, f"{how}: " + "; ".join(self.events[events:])))
                    fresh, problem, left = self.put_back(row, extras, control.key, old, start)
                    if problem:
                        records.append(self.failure(row, control, problem))
                    if fresh is None:
                        # Started again: the row is found afresh for its next choice.
                        self.show_page(row.page, extras)
                        row = self.find_again(row, extras) or row

    def failure(self, row, control, problem):
        record = dict(platform="mac", page=row.page, row=row.id, title=row.title, kind=row.kind,
                      revealed_by="", control=f"{control.kind}: {control.label}", how="explore",
                      value_before="", value_changed="", opened=0, result="FAIL", problem=problem, note="")
        print("ROWCENSUS_CHANGED " + json.dumps(record), flush=True)
        return record

    @staticmethod
    def cells(control):
        return [cell for cell in walk(control.view) if isinstance(cell, widgets.Pressable)
                and getattr(cell, "callback", None) is not None and getattr(cell, "enabled", True)
                and not cell.isHiddenOrHasHiddenAncestor()
                and not any(word in str(cell.accessibilityLabel() or "").lower() for word in DESTRUCTIVE)]

    def change_and_open(self, row, extras, key, revealed_by):
        """One control: change it, open its row repeatedly, come back, then set it back."""
        self.show_page(row.page, extras)
        row = self.find_again(row, extras) or row
        control = self.locate(row, key)
        if control is None:
            return dict(platform="mac", page=row.page, row=row.id, title=row.title, kind=row.kind,
                        revealed_by=revealed_by, control=f"{key[0]}: {key[1]}", how="", value_before="",
                        value_changed="", opened=0, result="SKIP", problem="",
                        note="not found again at its turn")
        start = self.snapshot()
        events = len(self.events)
        old = self.value(control)
        record = dict(platform="mac", page=row.page, row=row.id, title=row.title, kind=row.kind,
                      revealed_by=revealed_by, control=f"{control.kind}: {control.label}", how="",
                      value_before=str(old), value_changed="", opened=0, result="PASS", problem="", note="")
        try:
            how = self.change(control)
        except Exception as error:
            how = None
            record.update(result="FAIL", problem=f"changing it raised {type(error).__name__}: {error}")
        if how is None and record["result"] == "PASS":
            record.update(result="SKIP", note="has no other value")
            return record
        self.after_change()
        record["how"] = how or ""
        saved = self.snapshot()[:2] != start[:2]
        fresh = self.find_again(row, extras)
        now = self.locate(fresh, key) if fresh is not None else None
        problem = None
        if record["result"] == "FAIL":
            pass
        elif now is None:
            record["note"] = f"{how} hid its own control"
            if fresh is not None and saved:
                self.rebase()
                fresh, record["opened"], problem = self.open_repeatedly(fresh, extras)
        elif self.value(now) == old:
            if control.kind == "recorder":
                problem = "the recorder did not take the key pressed"
            elif saved:
                problem = "the shown value went back while the settings changed"
            else:
                record.update(result="SKIP", note=f"{how} left the value as it was")
        else:
            new = self.value(now)
            record["value_changed"] = str(new)
            if saved and self.store.path.read_bytes() == start[2]:
                problem = "the change reached the in-memory settings but not the settings file"
            else:
                self.rebase()
                fresh, record["opened"], problem = self.open_repeatedly(fresh, extras)
                if problem is None:
                    shown = self.locate(fresh, key)
                    if shown is None or self.value(shown) != new:
                        problem = (f"changed value {new!r} became "
                                   f"{self.value(shown) if shown is not None else 'no control'!r}")
            if not saved and record["result"] == "PASS":
                # A draft until its own button (Connect, Save excluded apps, a zone's Save): what
                # was typed or picked must still survive opening the row.
                record["result"] = "NOSAVE"
                record["note"] = "a draft until its own button; kept while the row was opened"
        if not problem and record["result"] == "PASS" and record["opened"] == 0:
            # Its row went away or the control hid itself unsaved: nothing checked the value, so
            # it is a SKIP that EXPECTED must name, never a PASS.
            record.update(result="SKIP", note=f"{record['note'] or how}; the row was never opened")
        if problem:
            record.update(result="FAIL", problem=problem)
        if len(self.events) > events and record["result"] != "FAIL":
            record.update(result="FAIL", problem="; ".join(self.events[events:]))
        events = len(self.events)
        _fresh, back_problem, left = self.put_back(fresh or row, extras, key, old, start)
        if back_problem or len(self.events) > events:
            record.update(result="FAIL", problem="; ".join(filter(None, (
                record["problem"], back_problem, *self.events[events:]))))
        if left:
            record["restarted"] = left
        return record

    def changed_row(self, row, extras, covered, records, depth=0, revealed_by=""):
        self.show_page(row.page, extras)
        row = self.find_again(row, extras) or row
        if depth < 2:
            self.explore(row, extras, covered, records, depth)
            self.show_page(row.page, extras)
            row = self.find_again(row, extras) or row
        base = dict(platform="mac", page=row.page, row=row.id, title=row.title, kind=row.kind,
                    revealed_by=revealed_by, control="", how="", value_before="", value_changed="",
                    opened=0, result="SKIP", problem="", note="")
        if row.kind == "panel":
            base["note"] = "a panel; each of its rows is changed on its own"
            records.append(base)
            return
        keys = [control.key for control in self.controls(row.view)
                if not any(word in control.label.lower() for word in DESTRUCTIVE)]
        if not keys:
            greyed = len(self.controls(row.view, disabled=True))
            if greyed:
                self.waiting[row.id] = greyed
                base["note"] = "its controls are greyed out here; tried again with the page's switches"
            else:
                base["note"] = "no settings control in this row"
            records.append(base)
            return
        for key in keys:
            with objc.autorelease_pool():
                record = self.change_and_open(row, extras, key, revealed_by)
            records.append(record)
            print("ROWCENSUS_CHANGED " + json.dumps(record), flush=True)

    def enable_waiting(self, page, extras, rows, covered, records):
        """Rows whose controls were greyed out: flip each switch on the page, as a person turning a
        feature on would, and change those rows while they can be changed."""
        for row in rows:
            if not self.waiting:
                return
            self.show_page(page, extras)
            row = self.find_again(row, extras)
            if row is None:
                continue
            for candidate in self.controls(row.view):
                if candidate.kind != "switch" or any(word in candidate.label.lower() for word in DESTRUCTIVE):
                    continue
                fresh = self.find_again(row, extras)
                control = self.locate(fresh, candidate.key) if fresh is not None else None
                if control is None:
                    break
                row = fresh
                start = self.snapshot()
                old = self.value(control)
                self.press(control.view, lambda: None if self.value(control) == old else True)
                self.after_change()
                for shown in self.number(self.enumerate_rows(page, extras)[0]):
                    if (shown.id in self.waiting
                            and len(self.controls(shown.view, disabled=True)) < self.waiting[shown.id]):
                        del self.waiting[shown.id]
                        self.changed_row(shown, extras, covered, records, 1,
                                         revealed_by=f"{row.id}: {control.label} switched")
                        self.show_page(page, extras)
                fresh, problem, _left = self.put_back(row, extras, control.key, old, start)
                if problem:
                    records.append(self.failure(row, control, problem))
                if fresh is None:
                    self.show_page(page, extras)
                    row = self.find_again(row, extras) or row

    def test_every_row_keeps_a_value_just_set_when_opened_repeatedly(self):
        records = []
        hidden_seen = set()
        # Every row each pass starts with, so a reveal only counts rows no pass shows anyway.
        covered = set()
        for page, extras in self.passes():
            self.show_page(page, extras)
            covered.update(f"{row.page}/{row.title}" for row in self.enumerate_rows(page, extras)[0])
        for page, extras in self.passes():
            self.show_page(page, extras)
            rows, hidden = self.enumerate_rows(page, extras)
            hidden_seen.update(hidden)
            self.waiting = {}
            for row in self.number(rows):
                with objc.autorelease_pool():
                    self.changed_row(row, extras, covered, records)
            self.enable_waiting(page, extras, rows, covered, records)
        _by_page, failures, never_shown = self.finish(records, hidden_seen, "-changed")
        failures += [f"{record['row']} / {record['control']}: {record['result']} "
                     f"({record['note'] or record['problem']}), and not named in EXPECTED" for record in records
                     if record.get("control") and record["result"] in ("NOSAVE", "SKIP")
                     # A ruler is titled with its host's screen name; EXPECTED keeps the first recording host's, "WinMac".
                     and f"{record['row']}|{re.sub(r'^ruler: [^,]+,', 'ruler: WinMac,', record['control'])}"
                     not in EXPECTED]
        # A row hidden on one deck can show on the other, so a run of some pages leaves its
        # never_shown list in the JSON to be read with the other parts'.
        if not os.environ.get("BEAMER_ROW_PAGES"):
            failures += [f"{title}: never shown, and not named in NEVER_SHOWN" for title in never_shown
                         if title not in NEVER_SHOWN]
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
