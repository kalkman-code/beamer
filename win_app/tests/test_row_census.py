"""Every settings row in the built window, opened repeatedly by a click, keeps its value.

Rows come from the real window's widget tree on every page, not from a list kept here: grouped
option rows, their disclosures (and the rows nested inside them), App property rows, rows of any
capability register, and the Crossing page's additional-features deck. A disclosable row is clicked
open and closed BEAMER_ROW_OPENS times; an inline row has its title clicked as many times. Then the
page is left and reopened. After every step the row's own control values and shown text and the
settings file must be unchanged. BEAMER_ROW_CENSUS_OUT, when set, receives one JSON record per
row. Offscreen only.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QAbstractButton, QComboBox, QDoubleSpinBox, QLabel,
                               QLineEdit, QPlainTextEdit, QScrollArea, QSlider, QSpinBox,
                               QTextEdit, QWidget)

import admin_mode
import app_config
import beam_native_win
import feature_ledger
from app_settings import PropertyRow
from crossing_ledger import LedgerRow
from grouped_settings import DisclosureRow, OptionRow
import kvm_bridge_win as kvm
import theme
import widgets
from core import feature_flags, keytable
from core.i18n import tr
from core.return_edge import Rect
from phone_features_fixture import phone_features
import test_settings_layout_acceptance as layout_fixture

OPENS = max(1, int(os.environ.get("BEAMER_ROW_OPENS", "5")))


def control_widgets(root):
    """Every control under one row with its value, in widget order; compound editors count once."""
    found = []
    for widget in (root, *root.findChildren(QWidget)):
        parent = widget.parentWidget()
        while parent is not None and parent is not root and not isinstance(
                parent, (QComboBox, QSpinBox, QDoubleSpinBox)):
            parent = parent.parentWidget()
        if isinstance(parent, (QComboBox, QSpinBox, QDoubleSpinBox)):
            continue
        name = widget.accessibleName() or type(widget).__name__
        if widget.property('settings_page'):
            continue
        if isinstance(widget, RECORDERS):
            # A recorder's value is the key it shows; its spoken name carries it after the colon.
            found.append((name.split(":")[0].split(",")[0], recorded(widget), widget))
        elif isinstance(widget, QAbstractButton) and widget.isCheckable():
            if widget.property("grouped") == "disclosure":
                # A disclosure's chevron is whether it is unfolded, not a setting.
                continue
            if widget.text() in ("Arrange computers", "Done arranging"):
        # Arrange mode is the Map's editing state, not a setting; its button is in the
                # Map card's heading, and selecting the Arrange screens row turns it on by design.
                continue
            found.append((name, widget.isChecked(), widget))
        elif isinstance(widget, (QSlider, QSpinBox, QDoubleSpinBox)):
            found.append((name, widget.value(), widget))
        elif isinstance(widget, QComboBox):
            found.append((name, widget.currentText(), widget))
        elif isinstance(widget, QLineEdit):
            found.append((name, widget.text(), widget))
        elif isinstance(widget, (QPlainTextEdit, QTextEdit)):
            found.append((name, widget.toPlainText(), widget))
    return found


RECORDERS = (widgets.InputRecorder, widgets.JumpKeyRecorder)
EVDEV_CODES = {name: code for code, name in keytable.EVDEV_NAMES.items()}

# Rows the default synthetic window never shows, and why. Anything else never shown fails.
NEVER_SHOWN = {
    "crossing/[capability] Read Linux desktop guidance": "Linux only",
    "crossing/Use a shortcut to send input on Wayland": "Linux only (the Super key shortcut)",
    "crossing/Wrap the pointer on this screen": "only with no paired computer; reached by BEAMER_ROW_SOLO=1",
    "crossing/Display": "only with no paired computer and two screens",
    "crossing/User": "SSH user, only once a paired SSH computer is picked; the sweep picks Other",
    "crossing/Zone start (%)": "drawn zone range, only while a drawn zone is selected",
    "crossing/Zone end (%)": "drawn zone range, only while a drawn zone is selected",
    "crossing/Crossing uses": "condition not traced",
    "crossing/Custom painted zones": "only when custom painted zones exist",
    "crossing/Edge segments": "Reset all is shown only with custom segments (test_crossing_easy_qt)",
    "crossing/Profile": "condition not traced",
    "overview/Profile": "only when at least two shared profiles are available for a paired desktop",
    "design/Gradient stops": "custom colour editor draft in Gradient mode; Apply saves it",
    "design/Angle": "custom colour editor draft in Gradient mode; Apply saves it",
    "design/Computer": "condition not traced",
    "features/Draft step editor": "only with a Beam draft open",
    "computers/Include in the switch shortcut cycle": "only when Shortcut goes to is Next among ticked (Crossing page)",
    "mobile/Enable": "condition not traced",
    "computers/Pending group requests": "only while a group request waits or its summary has text (8cb28a7a3)",
    "readiness/Keyboard and mouse": "retired duplicate module; Readiness links to Computers, whose peer actions retain Send input/Bring input back",
    "crossing/Check desktop destinations": "retired disclosure; Desktop actions owns the destination-check controls",
}
if not feature_flags.BEAM_ENABLED:
    # The destination checks sit in the Desktop actions section, which is not built while actions are off.
    NEVER_SHOWN.update({f"crossing/{title}": "Desktop actions are off for 1.6 (BEAM_ENABLED)" for title in (
        "Desktop number to configure", "How it works", "Next desktop shortcut", "Normal desktop shortcut",
        "Numbered desktop shortcuts", "OS shortcut", "Previous desktop shortcut")})


# Controls the changed-value pass may leave unsaved (NOSAVE) or unchanged (SKIP), and why; each was
# read in the app's source. Any other NOSAVE or SKIP fails: a shown change
# that never reaches the settings is the lost value this census exists to catch. Rows other run modes
# show (BEAMER_ROW_DISPLAYS=2) are not listed yet and fail until each is read.
_DRAFT = "a draft until its own button saves it"
_BROWSE = "a browsing or selector choice; it picks what the row shows, not a setting"
EXPECTED = {
    "features/Key to send|Advanced key": "key route editor selector; " + _DRAFT,
    "features/Key to allow|Advanced key to allow": "key route editor selector; " + _DRAFT,
    "features/Allow routed keys from|Allow routed keys from": "key route editor selector; " + _DRAFT,
    "design/[capability] Playback and placement|Preview at": "auditions a placement; " + _BROWSE,
    "design/[capability] Colours|Colour source, Custom colour": "custom colour editor; " + _DRAFT,
    "design/[capability] Colours|Colour packs": "colour pack browser; " + _BROWSE,
    "design/[capability] Colours|Colour wheel": "custom colour editor; " + _DRAFT,
    "design/[capability] Animation styles|All": "the All filter is already on; a click keeps it",
    "design/[capability] Animation styles|Select Glow": "Glow is already selected; a click keeps it",
    "crossing/advanced/Screen size on the map|Computer display size": "which computer Smaller and Larger resize; " + _BROWSE,
    "computers/[capability] Computer group|New group name": "computer group form; " + _DRAFT,
    "computers/[capability] Computer group|Member computer": "computer group form; " + _DRAFT,
    "computers/[capability] Computer group|Switch": "computer group form member tick; " + _DRAFT,
    "computers/Local listening port|Local listening port": "port field; " + _DRAFT,
    "crossing/main/[capability] Crossing ways|ActionButton": "Crossing ways explained shows or hides its help; " + _BROWSE,
    "crossing/advanced/Cross into a virtual machine|QCheckBox": "VM screen needs a VM display set up first",
    "crossing/main/Double-tap timing and switch order|Time between taps": "greyed at its turn though changeable when the page opened; why not traced (open in CROSSFIX status)",
    "crossing/main/[capability] Arrange screens|Paint": "greyed at its turn though changeable when the page opened; why not traced (open in CROSSFIX status)",
    "crossing/additional/Desktop number to configure|Desktop number to configure": "which slot the recorder below edits; " + _BROWSE,
    "crossing/additional/Apps excluded from fullscreen escape|Fullscreen escape excluded apps, separated by commas": "Save excluded apps; " + _DRAFT,
    "crossing/additional/Desktop action|Desktop action": "desktop action assignment; " + _DRAFT,
    "crossing/additional/Enable this action|Enable this action": "desktop action assignment; " + _DRAFT,
    "crossing/additional/Side|Side": "desktop action assignment; " + _DRAFT,
    "crossing/additional/Start of edge (%)|Start of edge (%)": "desktop action assignment; " + _DRAFT,
    "crossing/additional/End of edge (%)|End of edge (%)": "desktop action assignment; " + _DRAFT,
    "crossing/additional/Paired Mac|Mac computer": "headless viewer setup; " + _DRAFT,
    "crossing/additional/Edge on the paired Mac|Edge on the paired Mac": "headless viewer setup; " + _DRAFT,
    "crossing/additional/Visit video|Visit video": "headless viewer setup; " + _DRAFT,
    "crossing/additional/Allow fullscreen display visits from paired Macs|Allow fullscreen display visits from paired Macs":
        "needs a peer display set up first",
}


def unexpected(records):
    """NOSAVE and SKIP records not named in EXPECTED, as failure lines."""
    def edge_selection(record):
        # Selecting an edge moves the map focus. Only an edit should save.
        return (record["row"] == "crossing/main/[capability] Arrange screens"
                and record["control"] == "Edge" and record["result"] == "NOSAVE"
                and record["changed"] != record["value_before"] and record["opened"] == OPENS)

    return [f"{record['row']} / {record['control']}: {record['result']} ({record['problem']}), "
            f"and not named in EXPECTED" for record in records
            if record["result"] in ("NOSAVE", "SKIP") and not edge_selection(record)
            and f"{record['row']}|{record['control']}" not in EXPECTED]


def recorded(recorder):
    if isinstance(recorder, widgets.JumpKeyRecorder):
        return recorder.value
    return recorder.key.text() if not recorder.armed else ""


def control_values(root):
    return [(name, value) for name, value, _widget in control_widgets(root)]


# Controls a person would not flip to test a value: they act at once or throw work away.
TOOLS = {"clear", "reset", "redraw", "draw it", "select"}
ACTIONS = ("remove", "forget", "unpair", "delete")


MISSING = "<absent>"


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
    """What changing a value back did not put back. A default written out for the first time and
    a when-or-who-changed-it stamp are not values the person set."""
    return [path for path in differing_keys(original, restored)
            if f'"{MISSING}" ->' not in path and not STAMP.search(path.split(":")[0])]


# Sharing bookkeeping: when and by whom a value last changed.
STAMP = re.compile(r"(^|\.)(same_stamps|[a-z_]*set_at|[a-z_]*_by|stamp|updated_at|status)(\.|$)")


def exclusive(button):
    group = button.group()
    return button.autoExclusive() or (group is not None and group.exclusive())


def changeable(widget):
    if not widget.isEnabled() or not widget.isVisible():
        return False
    name = (widget.accessibleName() or getattr(widget, "text", lambda: "")() or "").lower()
    if isinstance(widget, RECORDERS):
        return True
    if isinstance(widget, QAbstractButton):
        return (name not in TOOLS and not any(word in name for word in ACTIONS)
                and not (exclusive(widget) and widget.isChecked()))
    if isinstance(widget, QComboBox):
        return any(alternative(widget, index) for index in range(widget.count()))
    if isinstance(widget, (QLineEdit, QPlainTextEdit)):
        return not widget.isReadOnly()
    return isinstance(widget, (QSlider, QSpinBox, QDoubleSpinBox))


def alternative(combo, index):
    """Another real choice: not the current one, not disabled, not a 'Choose …' prompt."""
    if index == combo.currentIndex():
        return False
    item = combo.model().index(index, 0)
    if not (combo.model().flags(item) & Qt.ItemFlag.ItemIsEnabled):
        return False
    text = combo.itemText(index).strip()
    return bool(text) and not text.lower().startswith("choose") and not text.endswith("…")


def summary(values):
    return "; ".join(f"{name}={value}" for name, value in values)


class Row:
    def __init__(self, page, kind, title, widget, owner=None):
        self.page, self.kind, self.title, self.widget = page, kind, title, widget
        self.owner = owner if owner is not None else widget
        self.id = ""
        self.parents = ()


class RowCensusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            raise RuntimeError("The row census runs offscreen only")
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.enterContext(patch.object(theme, "watch_system"))
        self.enterContext(patch.object(kvm, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(patch.object(kvm.platform_parts, "WAYLAND", False))
        desktop = kvm.platform_parts.desktop
        # BEAMER_ROW_DISPLAYS=2 adds a second screen, which brings the rows between this PC's screens.
        screens = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)][:int(os.environ.get("BEAMER_ROW_DISPLAYS", "1"))]
        self.enterContext(patch.object(desktop, "monitors", return_value=screens))
        self.enterContext(patch.object(desktop, "display_map",
                                       return_value={str(index): rect for index, rect in enumerate(screens)}))
        if hasattr(desktop, "local_display_map"):
            self.enterContext(patch.object(desktop, "local_display_map", return_value={}))
        self.enterContext(patch.object(kvm.autostart_win, "is_enabled", return_value=False))
        self.enterContext(patch.object(kvm.autostart_win, "can_run_for_current_user", return_value=False))
        # Changing a row's value must never reach the scheduler, update checks, the firewall,
        # administrator mode or the native Beam backend.
        # On Linux kvm.autostart_win and kvm.firewall_win are the X11 autostart module and a stand-in,
        # which have no scheduler or PowerShell helpers; patch what this platform's module has.
        for name in ("set_enabled", "_run", "migrate_legacy_task", "remove_legacy_task"):
            if hasattr(kvm.autostart_win, name):
                self.enterContext(patch.object(kvm.autostart_win, name))
        for name in ("start", "check_now", "check_once"):
            self.enterContext(patch.object(kvm.updates.Checker, name))
        for name in ("status", "repair", "trust_network", "_powershell"):
            if hasattr(kvm.firewall_win, name):
                self.enterContext(patch.object(kvm.firewall_win, name, side_effect=AssertionError("firewall forbidden")))
        self.enterContext(patch.object(admin_mode, "change", side_effect=AssertionError("admin mode forbidden")))
        self.enterContext(patch.object(beam_native_win, "create_backend",
                                       side_effect=AssertionError("native Beam backend forbidden")))
        # Windows can hide the idle pointer; a stand-in shows its rows without touching the real one.
        self.enterContext(patch.object(kvm.WindowsApplication, "_make_idle_pointer", return_value=Mock()))
        hooks = SimpleNamespace(start=Mock(side_effect=AssertionError("native capture forbidden")),
                                stop=Mock())
        self.enterContext(patch.object(kvm.capture_win, "Hooks", return_value=hooks))
        self.errors = []
        self.enterContext(patch.object(sys, "excepthook", lambda *error: self.errors.append(error)))
        self.folder = tempfile.TemporaryDirectory(prefix="row-census-", dir=os.environ.get("TEMP"))
        self.path = layout_fixture.write_synthetic_settings(Path(self.folder.name))
        settings = app_config.load_settings(self.path)
        settings["home_chord"] = "alt+shift+h"
        settings["peers"].append(layout_fixture.responder_harness.entry(
            layout_fixture.responder_harness.D, "Synthetic phone", platform="android", port=0))
        if os.environ.get("BEAMER_ROW_SOLO") == "1":
            # Nothing paired yet: the Crossing page shows the rows for this PC's own screens.
            settings["peers"], settings["zones"] = [], []
        app_config.write_settings(self.path, settings)
        self.open_window()
        self.before = self.path.read_bytes()

    def open_window(self):
        self.window = layout_fixture.SyntheticWindow(self.path, input_controller_available=False)
        for timer in self.window.findChildren(QTimer):
            if not timer.isSingleShot():
                timer.stop()
        self.window.settings_watcher.blockSignals(True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.resize(1000, 900)
        self.window.show()
        self.settle()
        QApplication.setActiveWindow(self.window)

    def close_window(self):
        self.window._closing = True
        self.window.design_picker.hide()
        self.window.server.stop()
        if self.window.audio_service is not None:
            self.window.audio_service.close()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def reopen_from(self, saved):
        """Start again from these settings bytes, as a restart would."""
        self.close_window()
        self.path.write_bytes(saved)
        self.open_window()
        self.before = self.path.read_bytes()

    def tearDown(self):
        self.close_window()
        self.folder.cleanup()
        self.assertEqual(self.errors, [])

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        deadline = time.monotonic() + 2
        while any(getattr(view, "_motion_runs", {}).get("shown")
                  for view in self.window.findChildren(QWidget)) and time.monotonic() < deadline:
            QTest.qWait(10)

    def page_widget(self, page):
        return self.window.stack.widget(self.window._page_indexes[page])

    def show_page(self, page, extras=None):
        self.window._select_page(page)
        self.settle()
        if extras == "advanced":
            self.window._page_ledgers["crossing"].show_advanced_edges(True)
            self.settle()
        elif extras is not None:
            self.window._page_ledgers["crossing"].show_advanced_edges(False)
            self.window._page_ledgers["crossing"].show_extras(bool(extras))
            self.settle()

    def reveal(self, widget):
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and parent.widget() is not None \
                    and parent.widget().isAncestorOf(widget):
                parent.ensureWidgetVisible(widget, 0, 12)
            parent = parent.parentWidget()
        self.settle()

    def click(self, widget, point=None):
        self.reveal(widget)
        QApplication.setActiveWindow(self.window)
        QTest.mouseClick(widget, Qt.MouseButton.LeftButton,
                         pos=point if point is not None else widget.rect().center())
        self.settle()

    def enumerate_rows(self, page, extras=None):
        """Rows on the current page as drawn, opening each disclosure to reach rows inside it."""
        root = self.page_widget(page)
        if page == 'crossing':
            checks = self.window.local_actions_module.shortcuts_module
            self.assertTrue(self.window.shortcut_verification.isHidden())
            if feature_flags.BEAM_ENABLED:
                self.assertTrue(self.window.settings_destinations['crossing', 'desktop-actions'][0].isAncestorOf(checks))
                self.assertFalse(self.window.shortcut_verification.isAncestorOf(checks))
            else:
                # Beam and the desktop actions are off for 1.6: no section holds their checks.
                self.assertNotIn(('crossing', 'desktop-actions'), self.window.settings_destinations)
                self.assertFalse(checks.isVisibleTo(root))
        found, seen, hidden = [], set(), []
        design = self.window._page_ledgers.get('design')
        retired = (getattr(design, 'legacy', None), getattr(design, 'legacy_ledger', None)) if page == 'design' else ()

        def visit(container, parents=()):
            nonlocal hidden
            candidates = [widget for widget in container.findChildren(QWidget)
                          if isinstance(widget, (OptionRow, PropertyRow, widgets.FormRow, LedgerRow))]
            for widget in candidates:
                if id(widget) in seen or not shiboken6.isValid(widget):
                    continue
                if any(owner is not None and owner.isAncestorOf(widget) for owner in retired):
                    self.assertFalse(widget.isVisible(), 'Retired Design rows must never be mounted')
                    continue
                seen.add(id(widget))
                if isinstance(widget, OptionRow):
                    title = widget.title.text()
                elif isinstance(widget, LedgerRow):
                    title = widget.name.full_text or widget.name.text()
                elif isinstance(widget, PropertyRow):
                    title = widget.heading.text()
                else:
                    title = widget.heading.text() if isinstance(widget.heading, QLabel) else ""
                if not title:
                    continue
                if not widget.isVisible():
                    hidden.append(f"{page}/{title}")
                    continue
                kind = ("peer" if isinstance(widget, LedgerRow) else
                        "disclosure" if isinstance(widget, DisclosureRow) else
                        "inline" if isinstance(widget, OptionRow) else
                        "property" if isinstance(widget, PropertyRow) else "field")
                found.append(Row(page, kind, title, widget))
                found[-1].parents = parents
                if isinstance(widget, DisclosureRow) and widget.has_content:
                    was_open = widget.is_open
                    widget.set_open(True)
                    self.settle()
                    visit(widget.well, (*parents, widget))
                    widget.set_open(was_open)
                    self.settle()

        visit(root)
        ledger = self.window.features_page if page == "features" else self.window._page_ledgers.get(page)
        if ledger is not None and hasattr(ledger, "register"):
            ledger.set_visible_keys(None)
            self.settle()
            for item, capability in ledger._records:
                if item is None or item.isHidden():
                    hidden.append(f"{page}/{item.text(0) if item is not None else capability.key}")
                    continue
                row = Row(page, "register" if item.childCount() else "register-inline",
                          item.text(0), capability.controls, (ledger, item, capability))
                found.append(row)
        if ledger is not None and not hasattr(ledger, "register"):
            # A grouped page's capabilities are always-open panels; a link opens one by selecting it.
            for _item, capability in ledger._records:
                title = f"[capability] {tr(capability.title) or capability.key}"
                parents = []
                parent = capability.controls.parentWidget()
                while parent is not None and parent is not root:
                    if isinstance(parent, DisclosureRow):
                        parents.append(parent)
                    parent = parent.parentWidget()
                parents.reverse()
                opened = [(parent, parent.is_open) for parent in parents]
                for parent in parents:
                    parent.set_open(True)
                if parents:
                    self.settle()
                if not feature_ledger.is_available(capability.controls) or not capability.controls.isVisible():
                    hidden.append(f"{page}/{title}")
                else:
                    found.append(Row(page, "capability", title, capability.controls, (ledger, None, capability)))
                    found[-1].parents = tuple(parents)
                for parent, was_open in reversed(opened):
                    parent.set_open(was_open)
                if parents:
                    self.settle()
        names = {}
        deck = "" if extras is None else ("advanced/" if extras == "advanced" else "additional/" if extras else "main/")
        for row in found:
            base = f"{page}/{deck}{row.title}"
            names[base] = names.get(base, 0) + 1
            row.id = base if names[base] == 1 else f"{base}#{names[base]}"
        return found, hidden

    def open_parents(self, row):
        """Unfold the disclosures a nested row sits in, as a person would before reaching it."""
        for parent in row.parents:
            if shiboken6.isValid(parent) and not parent.is_open:
                self.click(parent.button)

    def find_again(self, row, extras):
        self.open_parents(row)
        if shiboken6.isValid(row.widget) and row.widget.isVisible():
            return row
        for fresh in self.enumerate_rows(row.page, extras)[0]:
            if fresh.id == row.id:
                # A window started again holds new disclosures; unfold this row's own.
                self.open_parents(fresh)
                return fresh
        return None

    def shown_text(self, row):
        if row.kind == "capability":
            ledger, _item, capability = row.owner
            state = getattr(ledger, "_state_text", None)
            return state(capability) if state is not None else ""
        if row.kind.startswith("register"):
            ledger, _item, capability = row.owner
            return ledger._state_text(capability)
        header = getattr(row.widget, "header", row.widget)
        labels = [label for label in header.findChildren(QLabel) if label.isVisibleTo(header)]
        return " | ".join(label.text() for label in labels if label.text())

    def baseline(self, row):
        """What the row shows now, kept per control so two controls trading values is a change."""
        found = control_widgets(row.widget)
        row.before = [(name, value) for name, value, _widget in found]
        # Holding the wrappers keeps their ids stable for the life of the controls.
        row.controls = [widget for _name, _value, widget in found]
        row.by_control = {id(widget): value for _name, value, widget in found}
        row.shown_before = self.shown_text(row)

    def check(self, row):
        found = control_widgets(row.widget)
        now = [(name, value) for name, value, _widget in found]
        by_control = getattr(row, "by_control", None)
        if by_control is not None and set(by_control) == {id(widget) for *_rest, widget in found}:
            changed = [f"{name}: {by_control[id(widget)]!r} -> {value!r}" for name, value, widget in found
                       if by_control[id(widget)] != value]
            if changed:
                return "value " + "; ".join(changed)
        elif sorted(map(repr, now)) != sorted(map(repr, row.before)):
            # The row was built again: only a changed value counts, wherever its control now sits.
            return f"value {summary(row.before)!r} became {summary(now)!r}"
        shown = self.shown_text(row)
        if shown != row.shown_before:
            return f"shown text {row.shown_before!r} became {shown!r}"
        if self.path.read_bytes() != self.before:
            return "settings file changed"
        return None

    def click_register(self, ledger, item):
        point = ledger.register.visualItemRect(item).center()
        self.reveal(ledger.register)
        rect = ledger.register.visualItemRect(item)
        QTest.mouseClick(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(rect.left() + 40, rect.center().y() if rect.height() else point.y()))
        self.settle()

    def open_once(self, row):
        if row.kind == "disclosure":
            self.click(row.widget.button)
            if not row.widget.is_open:
                return "did not open on click"
            if not row.widget.well.isVisible():
                return "opened without showing its contents"
            problem = self.check(row)
            if problem:
                return f"after opening: {problem}"
            self.click(row.widget.button)
            if row.widget.is_open:
                return "did not close on click"
        elif row.kind == "register":
            ledger, item, _capability = row.owner
            self.click_register(ledger, item)
            opened = item.isExpanded()
            problem = self.check(row)
            if problem:
                return f"after first click: {problem}"
            self.click_register(ledger, item)
            if item.isExpanded() == opened and not getattr(ledger, "always_open", False):
                return "second click did not change the row"
        elif row.kind == "capability":
            ledger, _item, capability = row.owner
            ledger.select(capability.key)
            self.settle()
            if not capability.controls.isVisible():
                return "selecting the capability hid its controls"
        elif row.kind == "register-inline":
            ledger, item, _capability = row.owner
            self.click_register(ledger, item)
        else:
            title = (row.widget.title if isinstance(row.widget, OptionRow) else
                     row.widget.name if isinstance(row.widget, LedgerRow) else row.widget.heading)
            self.click(title, QPoint(4, title.height() // 2))
        problem = self.check(row)
        return f"after closing: {problem}" if problem else None

    def passes(self):
        """Each page once, the Crossing page's two decks apart; BEAMER_ROW_PAGES picks pages."""
        wanted = os.environ.get("BEAMER_ROW_PAGES", "").split(",")
        found = [(page, None) for page in self.window._page_indexes if page != "crossing"]
        found += [("crossing", False), ("crossing", True), ("crossing", "advanced")]
        return [(page, extras) for page, extras in found if wanted == [""] or page in wanted]

    def cycle(self, row, page, extras):
        """Open the row OPENS times, then leave the page and come back; the first problem, the
        number of opens done and the row as found again."""
        problem, opened = None, 0
        for _ in range(OPENS):
            if not shiboken6.isValid(row.widget):
                problem = "row was deleted"
                break
            try:
                problem = self.open_once(row)
            except Exception as error:
                problem = f"raised {type(error).__name__}: {error}"
            if problem:
                break
            opened += 1
        if problem is None:
            self.show_page("app" if page != "app" else "design")
            self.show_page(page, extras)
            fresh = self.find_again(row, extras)
            if fresh is None:
                problem = "row missing after leaving and reopening the page"
            else:
                if fresh is not row:
                    fresh.before, fresh.shown_before = row.before, row.shown_before
                    fresh.controls, fresh.by_control = row.controls, row.by_control
                problem = self.check(fresh)
                if problem:
                    problem = f"after returning to the page: {problem}"
                row = fresh
        return problem, opened, row

    def record(self, row, page, problem, opened):
        valid = shiboken6.isValid(row.widget)
        after = control_values(row.widget) if valid else []
        return dict(
            platform="qt", page=page, row=row.id, title=row.title, kind=row.kind,
            opened=opened, before=summary(row.before), after=summary(after),
            before_sha=hashlib.sha256(repr(row.before).encode()).hexdigest()[:12],
            after_sha=hashlib.sha256(repr(after).encode()).hexdigest()[:12],
            state_before=row.shown_before, state_after=self.shown_text(row) if valid else "",
            result="FAIL" if problem else "PASS", problem=problem or "")

    def test_every_row_keeps_its_value_when_opened_repeatedly(self):
        records = []
        hidden_seen = set()
        for page, extras in self.passes():
            self.show_page(page, extras)
            rows, hidden = self.enumerate_rows(page, extras)
            hidden_seen.update(hidden)
            for row in rows:
                self.show_page(page, extras)
                row = self.find_again(row, extras) or row
                self.baseline(row)
                problem, opened, row = self.cycle(row, page, extras)
                records.append(self.record(row, page, problem, opened))
                print("ROWCENSUS " + json.dumps(records[-1]), flush=True)
        shown_titles = {f"{record['page']}/{record['title']}" for record in records}
        never_shown = sorted(hidden_seen - shown_titles)
        output = os.environ.get("BEAMER_ROW_CENSUS_OUT")
        if output:
            with open(output, "w", encoding="utf-8") as stream:
                json.dump(dict(platform="qt", opens=OPENS, never_shown=never_shown, rows=records),
                          stream, ensure_ascii=False, indent=1)
        failures = [f"{record['row']}: {record['problem']}" for record in records
                    if record["result"] == "FAIL"]
        by_page = {}
        for record in records:
            by_page[record["page"]] = by_page.get(record["page"], 0) + 1
        print(f"ROWCENSUS_SUMMARY platform=qt rows={len(records)} failures={len(failures)} "
              f"never_shown={len(never_shown)} opens={OPENS} pages={json.dumps(by_page, sort_keys=True)}",
              flush=True)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(failures, [], "\n".join(failures))

    def wait_for_save(self, before, seconds=3.0, quiet=0.4):
        """The settings file once it has changed from `before` and then stayed the same for
        `quiet` seconds, or as it is when `seconds` run out."""
        deadline = time.monotonic() + seconds
        current = self.path.read_bytes()
        while current == before and time.monotonic() < deadline:
            QTest.qWait(50)
            current = self.path.read_bytes()
        if current == before:
            return current
        settled = time.monotonic()
        while time.monotonic() - settled < quiet and time.monotonic() < deadline + quiet:
            QTest.qWait(50)
            latest = self.path.read_bytes()
            if latest != current:
                current, settled = latest, time.monotonic()
        return current

    def change(self, widget, choice=None):
        """Give one control a different value as a person would (a list takes `choice`, else its
        first other choice); return how to put it back."""
        if isinstance(widget, RECORDERS):
            old = widget.value if isinstance(widget, widgets.JumpKeyRecorder) else None
            # Each recording gets its own key so two shortcuts never collide.
            self.recordings = getattr(self, "recordings", 0) + 1
            number = (self.recordings - 1) % 12 + 1
            self.click(widget)
            entry = getattr(widget, "entry", None)
            # On Linux the trigger and ignored-input recorders read the X keycode, which Qt gives
            # as the native scan code: the evdev code plus the capture module's offset.
            hook = getattr(widget, "hook_vk", None)
            x11 = sys.modules.get(getattr(hook, "__module__", "")) if getattr(
                hook, "__module__", "") == "capture_x11" else None
            if entry is not None and entry.kind == "trigger":
                # The switching key is one modifier alone.
                key = Qt.Key.Key_Shift if "alt" in str(old) else Qt.Key.Key_Alt
                modifiers, scan, native = Qt.KeyboardModifier.NoModifier, 0, 0
                if x11 is not None:
                    scan = EVDEV_CODES["shift" if key == Qt.Key.Key_Shift else "alt"] + x11.KEYCODE_OFFSET
            elif isinstance(widget, widgets.JumpKeyRecorder):
                # The shape of the default return key, Alt+Shift+H, with a letter of its own.
                modifiers = Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier
                key, scan, native = getattr(Qt.Key, f"Key_{'JKLMNOPRSTUV'[number - 1]}"), 0, 0
            else:
                # The trigger and ignored-input recorders read the Windows virtual key (F13 up).
                modifiers, key, scan, native = Qt.KeyboardModifier.NoModifier, getattr(
                    Qt.Key, f"Key_F{12 + number}"), 0, 0x7B + number
                if x11 is not None:
                    scan, native = EVDEV_CODES[f"f{12 + number}"] + x11.KEYCODE_OFFSET, 0
            press = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, scan, native, 0, "")
            QApplication.sendEvent(QApplication.focusWidget() or widget, press)
            self.settle()
            if widget.armed:
                widget.cancel()
                self.settle()
            return ("recorder", old, None)
        if isinstance(widget, QAbstractButton):
            if exclusive(widget):
                siblings = [button for button in widget.parentWidget().findChildren(QAbstractButton)
                            if button.isCheckable() and exclusive(button) and button.isChecked()
                            and (button.group() is widget.group() if widget.group() else
                                 button.parentWidget() is widget.parentWidget())]
                self.click(widget)
                return ("button", widget.accessibleName() or widget.text(),
                        siblings[0].accessibleName() or siblings[0].text() if siblings else None)
            self.click(widget)
            return ("toggle", widget.accessibleName() or widget.text(), None)
        self.reveal(widget)
        if isinstance(widget, QComboBox):
            old = widget.currentIndex()
            index = choice if choice is not None else next(
                index for index in range(widget.count()) if alternative(widget, index))
            widget.setCurrentIndex(index)
            widget.activated.emit(index)
            self.settle()
            return ("combo", old, None)
        if isinstance(widget, (QSlider, QSpinBox, QDoubleSpinBox)):
            old = widget.value()
            step = widget.singleStep() or 1
            widget.setValue(old + step if old + step <= widget.maximum() else old - step)
            (widget.sliderReleased if isinstance(widget, QSlider) else widget.editingFinished).emit()
            self.settle()
            return ("value", old, None)
        old = widget.text() if isinstance(widget, QLineEdit) else widget.toPlainText()
        new = str(int(old) + 1) if old.strip().isdigit() else (old + " census" if old else "census")
        widget.setFocus()
        if isinstance(widget, QLineEdit):
            widget.setText(new)
            widget.textEdited.emit(new)
            widget.editingFinished.emit()
        else:
            widget.setPlainText(new)
        widget.clearFocus()
        self.settle()
        return ("text", old, None)

    def undo(self, widgets_now, index, how):
        kind, old, other = how
        widget = widgets_now[index][2]
        if kind == "recorder":
            # Put the old chord back through the recorder's own callback, the path a recording takes.
            if old is not None:
                widget.set_value(old)
                widget.on_record(old)
        elif kind == "toggle":
            self.click(widget)
        elif kind == "button":
            parent = widget.parentWidget()
            back = next((button for button in parent.findChildren(QAbstractButton)
                         if (button.accessibleName() or button.text()) == other), None)
            if back is not None:
                self.click(back)
        elif kind == "combo":
            self.reveal(widget)
            widget.setCurrentIndex(old)
            widget.activated.emit(old)
        elif kind == "value":
            self.reveal(widget)
            widget.setValue(old)
            (widget.sliderReleased if isinstance(widget, QSlider) else widget.editingFinished).emit()
        else:
            widget.setFocus()
            if isinstance(widget, QLineEdit):
                widget.setText(old)
                widget.textEdited.emit(old)
                widget.editingFinished.emit()
            else:
                widget.setPlainText(old)
            widget.clearFocus()
        self.settle()

    def close_modals(self):
        modal = QApplication.activeModalWidget() or QApplication.activePopupWidget()
        if modal is not None:
            self.modals.append(f"{type(modal).__name__} {modal.windowTitle()!r}")
            modal.close()

    def census_revealed(self, page, extras, known, revealed, cause):
        """Open repeatedly every row now in view that the page did not show before; return them."""
        found = []
        for fresh in self.enumerate_rows(page, extras)[0]:
            if fresh.id in known:
                continue
            known.add(fresh.id)
            self.before = self.path.read_bytes()
            fresh = self.find_again(fresh, extras) or fresh
            self.baseline(fresh)
            problem, opened, fresh = self.cycle(fresh, page, extras)
            revealed.append(dict(self.record(fresh, page, problem, opened), revealed_by=cause))
            print("ROWREVEALED " + json.dumps(revealed[-1]), flush=True)
            found.append(fresh)
        return found

    def sweep(self, page, extras, rows, known, revealed, depth=2, swept=None):
        """Try every other choice of each list and segmented control on the page; a choice that
        brings rows into view has those rows opened repeatedly, then the choice is put back."""
        if swept is None:
            swept = set()
        for row in rows:
            self.show_page(page, extras)
            row = self.find_again(row, extras) or row
            if not shiboken6.isValid(row.widget):
                continue
            for index, (name, _value, widget) in enumerate(control_widgets(row.widget)):
                if id(widget) in swept:
                    continue
                if isinstance(widget, QComboBox) and 1 < widget.count() <= 12:
                    choices = [("combo", choice) for choice in range(widget.count()) if alternative(widget, choice)]
                elif isinstance(widget, QAbstractButton) and exclusive(widget) and not widget.isChecked():
                    choices = [("button", None)]
                else:
                    continue
                swept.add(id(widget))
                for kind, choice in choices:
                    self.show_page(page, extras)
                    row = self.find_again(row, extras) or row
                    controls = control_widgets(row.widget) if shiboken6.isValid(row.widget) else []
                    if index >= len(controls) or not changeable(controls[index][2]):
                        break
                    widget = controls[index][2]
                    shown_rows = self.visible_rows(page)
                    shown_controls = sum(control.isVisible() for *_rest, control in controls)
                    cause = f"{row.id} / {name}" + (f" = {widget.itemText(choice)}" if kind == "combo" else "")
                    how = self.change(widget, choice)
                    new_rows = []
                    if self.visible_rows(page) - shown_rows:
                        new_rows = self.census_revealed(page, extras, known, revealed, cause)
                    if depth > 1:
                        # A choice can bring a second choice into the same row (Custom colour,
                        # then Gradient); try that one too before putting this one back.
                        self.show_page(page, extras)
                        again = self.find_again(row, extras) or row
                        grown = (shiboken6.isValid(again.widget) and sum(
                            control.isVisible() for *_rest, control in control_widgets(again.widget))
                            > shown_controls)
                        if new_rows or grown:
                            self.sweep(page, extras, new_rows + ([again] if grown else []), known,
                                       revealed, depth - 1, swept)
                    self.show_page(page, extras)
                    row = self.find_again(row, extras) or row
                    if shiboken6.isValid(row.widget):
                        self.undo(control_widgets(row.widget), index, how)
                    if self.errors:
                        revealed.append(dict(platform="qt", page=page, row=row.id, title=row.title,
                                             kind="sweep", opened=0, result="FAIL", revealed_by=cause,
                                             problem=f"choosing it raised {self.errors[0][1]!r}"))
                        del self.errors[:]

    def visible_rows(self, page):
        return {id(widget) for widget in self.page_widget(page).findChildren(QWidget)
                if isinstance(widget, (OptionRow, PropertyRow, widgets.FormRow, LedgerRow)) and widget.isVisible()}

    def test_every_row_keeps_a_changed_value_when_opened_repeatedly(self):
        """Change each control of each row, open its row repeatedly, leave and return: the new
        value is still shown and still saved. Then change it back. Each control is tested in the
        smallest row that holds it. A row a change brings into view is opened repeatedly too."""
        self.modals = []
        watchdog = QTimer()
        watchdog.timeout.connect(self.close_modals)
        watchdog.start(200)
        records, revealed, done, hidden_seen, shown_titles = [], [], set(), set(), set()
        for page, extras in self.passes():
            self.show_page(page, extras)
            rows, hidden = self.enumerate_rows(page, extras)
            hidden_seen.update(hidden)
            known = {row.id for row in rows}
            shown_titles.update(f"{page}/{row.title}" for row in rows)
            rows = [row for row in rows if row.kind in ("inline", "field", "disclosure", "property", "peer",
                                                        "capability")]
            if os.environ.get("BEAMER_ROW_SWEEP", "1") == "1":
                self.sweep(page, extras, rows, known, revealed)
            owner, wanted = {}, set()
            for row in rows:
                self.open_parents(row)
                controls = control_widgets(row.widget)
                for index, (_name, _value, widget) in enumerate(controls):
                    if id(widget) not in owner or owner[id(widget)][0] > len(controls):
                        owner[id(widget)] = (len(controls), row.id, index)
                    if changeable(widget):
                        wanted.add((row.id, index))
            for row in rows:
                indexes = sorted(index for _size, row_id, index in owner.values() if row_id == row.id)
                for index in indexes:
                    self.show_page(page, extras)
                    row = self.find_again(row, extras) or row
                    if not shiboken6.isValid(row.widget):
                        break
                    if row.kind == "capability":
                        row.owner[0].select(row.owner[2].key)
                        self.settle()
                    controls = control_widgets(row.widget)
                    if index >= len(controls):
                        continue
                    name, value, widget = controls[index]
                    key = (row.id, index, name)
                    if key in done:
                        continue
                    if not changeable(widget):
                        if (row.id, index) in wanted:
                            done.add(key)
                            records.append(dict(platform="qt", page=page, row=row.id, kind=row.kind, control=name,
                                                value_before=str(value), changed="", opened=0, result="SKIP",
                                                problem="could be changed when the page opened, not at its turn"))
                            print("ROWCHANGE " + json.dumps(records[-1]), flush=True)
                        continue
                    done.add(key)
                    records.append(self.change_and_open(row, page, extras, index, name, value, widget, known,
                                                        revealed))
                    print("ROWCHANGE " + json.dumps(records[-1]), flush=True)
        watchdog.stop()
        reached = {f"{record['page']}/{record['title']}" for record in revealed} | shown_titles
        never_shown = sorted(hidden_seen - reached)
        output = os.environ.get("BEAMER_ROW_CENSUS_OUT")
        if output:
            with open(output.replace(".json", "-changed.json"), "w", encoding="utf-8") as stream:
                json.dump(dict(platform="qt", opens=OPENS, modals=self.modals, never_shown=never_shown,
                               controls=records, revealed=revealed), stream, ensure_ascii=False, indent=1)
        counts = {}
        for record in records:
            counts[record["result"]] = counts.get(record["result"], 0) + 1
        print(f"ROWCHANGE_SUMMARY platform=qt controls={len(records)} {json.dumps(counts, sort_keys=True)} "
              f"revealed={len(revealed)} never_shown={len(never_shown)} modals={len(self.modals)}", flush=True)
        failures = [f"{record['row']} / {record['control']}: {record['problem']}" for record in records
                    if record["result"] == "FAIL"]
        failures += unexpected(records)
        failures += [f"{record['row']} (shown by {record['revealed_by']}): {record['problem']}"
                     for record in revealed if record["result"] == "FAIL"]
        if os.environ.get("BEAMER_ROW_SOLO") != "1" and os.environ.get("BEAMER_ROW_DISPLAYS", "1") == "1":
            failures += [f"{title}: never shown, and not named in NEVER_SHOWN" for title in never_shown
                         if title not in NEVER_SHOWN]
        self.assertEqual(failures, [], "\n".join(failures))

    def change_and_open(self, row, page, extras, index, name, value, widget, known, revealed):
        """One control: change it, open its row repeatedly, come back, then change it back. A
        change back that leaves anything behind starts the window again from the earlier file,
        so the next control never runs on drifted settings."""
        errors, modals = len(self.errors), len(self.modals)
        original = self.path.read_bytes()
        original_values = control_values(row.widget)
        shown_rows = self.visible_rows(page)
        record = dict(platform="qt", page=page, row=row.id, kind=row.kind, control=name,
                      value_before=str(value), changed="", opened=0, result="PASS", problem="")
        how = None
        try:
            how = self.change(widget)
        except Exception as error:
            record["result"], record["problem"] = "FAIL", f"changing it raised {type(error).__name__}: {error}"
        saved = self.wait_for_save(original)
        self.before = saved
        if how is not None and self.visible_rows(page) - shown_rows:
            self.census_revealed(page, extras, known, revealed, f"{row.id} / {name}")
        self.show_page(page, extras)
        row = self.find_again(row, extras) or row
        changed_values = control_values(row.widget) if shiboken6.isValid(row.widget) else []
        if how is not None and index < len(changed_values):
            record["changed"] = str(changed_values[index][1])
        if how is None:
            pass
        elif changed_values == original_values:
            if isinstance(widget, RECORDERS):
                record["result"], record["problem"] = "FAIL", "the recorder did not take the key pressed"
            else:
                record["result"], record["problem"] = "SKIP", "control kept its value when changed"
        else:
            self.baseline(row)
            problem, record["opened"], row = self.cycle(row, page, extras)
            if saved == original:
                # A browsing choice or a draft that a button saves: it must still survive opening.
                record["result"] = "FAIL" if problem else "NOSAVE"
                record["problem"] = "not saved by itself; " + (
                    f"opening the row then: {problem}" if problem else "kept while the row was opened")
            elif problem:
                record["result"], record["problem"] = "FAIL", problem
        if len(self.errors) > errors:
            record["result"] = "FAIL"
            record["problem"] += f" raised {self.errors[errors][1]!r}"
        if len(self.modals) > modals:
            record["result"] = "FAIL"
            record["problem"] += f" a dialog appeared and was closed: {self.modals[modals:]}"
        restored = self.path.read_bytes()
        if how is not None and shiboken6.isValid(row.widget):
            try:
                self.undo(control_widgets(row.widget), index, how)
                # A choice the code keeps single (a colour swatch) goes back by clicking
                # whichever one was on before.
                for (_now_name, now_value, now_widget), (_old_name, old_value) in zip(
                        control_widgets(row.widget), original_values):
                    if (now_value != old_value and old_value is True and not isinstance(now_widget, RECORDERS)
                            and isinstance(now_widget, QAbstractButton)):
                        self.click(now_widget)
            except Exception as error:
                record["result"] = "FAIL"
                record["problem"] += f" changing it back raised {type(error).__name__}: {error}"
            restored = self.wait_for_save(saved) if saved != original else self.path.read_bytes()
        left = lost_on_restore(json.loads(original), json.loads(restored))
        back = shiboken6.isValid(row.widget) and control_values(row.widget) == original_values
        if left or not back or len(self.errors) > errors:
            record["restarted"] = left or ["the row did not show its earlier values"]
            self.reopen_from(original)
        del self.errors[errors:]
        self.before = self.path.read_bytes()
        return record


if __name__ == "__main__":
    unittest.main()
