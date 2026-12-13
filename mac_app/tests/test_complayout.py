"""Native regression coverage for compact single-control wells and settings-page layout."""

import json
import os
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests import design_offscreen as fixture
from mac_app.tests.test_window_geometry import offscreen_control_window
from core import pairing
from core.tests.phone_features import phone_features
from core.row_descriptions import STATE_PILL_SIZE

AppKit = fixture.AppKit
widgets = fixture.kvm_bridge_app.widgets


def walk(view):
    yield view
    for child in view.subviews():
        yield from walk(child)


def simple_well_controls(well):
    """Return simple interactive controls; summary wells for rich editors are excluded."""
    found = []
    stack = list(well.subviews())
    while stack:
        view = stack.pop()
        if view.isHiddenOrHasHiddenAncestor():
            continue
        if isinstance(view, widgets.Pressable):
            found.append(view)
            continue
        if isinstance(view, AppKit.NSButton):
            found.append(view)
            continue
        stack.extend(view.subviews())
    return found


def page_wells(document):
    """Collect real row wells from property rows, capability rows and machine rows."""
    found, state_wells = set(), set()
    for view in walk(document):
        try:
            metadata = vars(view)
        except TypeError:
            metadata = {}
        row_ref = metadata.get("row_ref")
        row = row_ref() if callable(row_ref) else None
        state_well = getattr(row, "state_well", None)
        if state_well is not None:
            found.add(state_well)
            state_wells.add(state_well)
        owner = metadata.get("property_owner")
        pill = getattr(owner, "value_pill", None)
        if pill is not None:
            found.add(pill)
        owner = metadata.get("field_owner")
        pill = getattr(owner, "value_pill", None)
        if pill is not None and getattr(owner, "summary_editor", None) is None:
            found.add(pill)
        owner = metadata.get("list_row_owner")
        pill = getattr(owner, "value_pill", None)
        if pill is not None:
            found.add(pill)
    return found, state_wells


def set_size(window, width, height):
    window.window.setFrame_display_(((100000, 100000), (width, height)), False)
    fixture.settle(window.window)


def click(view):
    if isinstance(view, AppKit.NSButton):
        view.performClick_(None)
        return
    point = view.convertPoint_toView_((view.bounds().size.width / 2, view.bounds().size.height / 2), None)
    event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        AppKit.NSLeftMouseUp, point, 0, 0, view.window().windowNumber(), None, 1, 1, 0)
    view.mouseDown_(event)
    view.mouseUp_(event)


class ComplayoutTests(unittest.TestCase):
    def make_window(self, *, cleanup=None):
        self.enterContext(phone_features())
        control = offscreen_control_window(paired=True, cleanup=cleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        # The shared CARDINSET fixture had computers but no phone. Keep the Mobile permission
        # controls present with a synthetic peer and never open a real settings file.
        state = control.settings_store.current()
        peers = state.setdefault("peers", [])
        if not any(peer.get("platform") in ("ios", "android") for peer in peers):
            peers.append(pairing.peer_entry(bytes([71]) * 16, "Synthetic Android phone", "android",
                                           0, "synthetic-phone-token", "192.0.2.71", 0))
            control.settings_store._cache["peers"] = peers
        control.controller.book = control.settings_store.book()
        control.controller.screen_view_feature = SimpleNamespace(
            service=SimpleNamespace(available=lambda _peer: True, viewing=lambda _peer: False),
            toggle=lambda _peer: None)
        control.panel._rows_key = None
        control.panel.refresh()
        self.assertEqual(len(control.panel.phone_list.arrangedSubviews()), 1)
        permissions = [view for view in walk(control.panel.phone_list)
                       if (vars(view) if type(view).__hasdict__ else {}).get('focus_id', ('', ''))[1].startswith('context_')]
        self.assertEqual(len(permissions), 5)
        return control

    def test_simple_setting_value_pills_fit_their_switch_or_action(self):
        callbacks = []
        for make_control in (
            lambda: widgets.Switch("Synthetic setting", callbacks.append),
            lambda: widgets.action_button("Synthetic action", lambda: callbacks.append("action")),
        ):
            control = make_control()
            view = getattr(control, "view", control)
            well = widgets.setting_value_pill(view)
            host = fixture.kvm_bridge_app.SettingsWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                ((100000, 100000), (420, 140)), AppKit.NSWindowStyleMaskBorderless,
                AppKit.NSBackingStoreBuffered, False)
            host.setReleasedWhenClosed_(False)
            try:
                host.contentView().addSubview_(well)
                AppKit.NSLayoutConstraint.activateConstraints_([
                    well.centerXAnchor().constraintEqualToAnchor_(host.contentView().centerXAnchor()),
                    well.centerYAnchor().constraintEqualToAnchor_(host.contentView().centerYAnchor()),
                ])
                host.contentView().layoutSubtreeIfNeeded()
                fixture.settle(host)
                control_rect = view.convertRect_toView_(view.bounds(), well)
                surplus_x = well.bounds().size.width - control_rect.size.width
                surplus_y = well.bounds().size.height - control_rect.size.height
                self.assertLessEqual(surplus_x, 21, (type(control).__name__, surplus_x, surplus_y))
                self.assertLessEqual(surplus_y, 13, (type(control).__name__, surplus_x, surplus_y))
                if isinstance(control, widgets.Switch):
                    click(view)
                    self.assertTrue(control.value)
                    self.assertEqual(callbacks[-1], True)
                else:
                    click(view)
                    self.assertEqual(callbacks[-1], "action")
                self.assertFalse(host.isVisible())
            finally:
                host.close()

    def test_every_settings_page_has_compact_simple_wells_and_full_page_renders(self):
        control = self.make_window(cleanup=self.addCleanup)
        self.assertEqual(set(control.pages), {*fixture.kvm_bridge_app.pages.KEYS, "parity"})
        output = os.environ.get("COMPLAYOUT_OUT")
        capture_enabled = os.environ.get("COMPLAYOUT_CAPTURE") == "1"
        destination = Path(output) if output and capture_enabled else None
        if destination:
            destination.mkdir(parents=True, exist_ok=True)
        records, failures = [], []
        for appearance in ("light", "dark"):
            control._apply_appearance(appearance)
            for width in (640, 900):
                set_size(control, width, 640)
                for page_key in control.pages:
                    control._select_page(page_key)
                    fixture.settle(control.window)
                    scroll = control.pages[page_key]
                    document = scroll.documentView()
                    measured = []
                    # Keys & mouse and Audio now mount controls directly on grouped rows.
                    # Check a live control in each at both widths and appearances.
                    if page_key in ('features', 'audio'):
                        editor = (control.input_mode_select.view if page_key == 'features'
                                  else control.audio_page.output_row.control)
                        with self.subTest(page=page_key, width=width, appearance=appearance):
                            self.assertTrue(editor.isDescendantOf_(document))
                            self.assertFalse(editor.isHiddenOrHasHiddenAncestor())
                            self.assertGreater(editor.bounds().size.width, 0)
                            self.assertGreater(editor.bounds().size.height, 0)
                            self.assertTrue(AppKit.NSContainsRect(
                                AppKit.NSInsetRect(document.bounds(), -1, -1),
                                editor.convertRect_toView_(editor.bounds(), document)))
                    wells, state_wells = page_wells(document)
                    for well in wells:
                        if well.isHiddenOrHasHiddenAncestor():
                            continue
                        prescribed_state = well in state_wells
                        if prescribed_state:
                            self.assertAlmostEqual(well.bounds().size.width, STATE_PILL_SIZE[0], delta=.5)
                            self.assertAlmostEqual(well.bounds().size.height, STATE_PILL_SIZE[1], delta=.5)
                        children = simple_well_controls(well)
                        # A choice editor or several actions is a group, not a lone control.
                        if len(children) != 1 or isinstance(children[0], AppKit.NSPopUpButton):
                            continue
                        for child in children:
                            rect = child.convertRect_toView_(child.bounds(), well)
                            for words in walk(well):
                                if (isinstance(words, AppKit.NSTextField) and words.stringValue()
                                        and not words.isHiddenOrHasHiddenAncestor()):
                                    rect = AppKit.NSUnionRect(rect, words.convertRect_toView_(words.bounds(), well))
                            surplus = [well.bounds().size.width - rect.size.width,
                                       well.bounds().size.height - rect.size.height]
                            if prescribed_state:
                                self.assertGreaterEqual(rect.origin.x, -.5)
                                self.assertGreaterEqual(rect.origin.y, -.5)
                                self.assertLessEqual(AppKit.NSMaxX(rect), well.bounds().size.width + .5)
                                self.assertLessEqual(AppKit.NSMaxY(rect), well.bounds().size.height + .5)
                            elif surplus[0] > 21 or surplus[1] > 13:
                                issue = dict(page=page_key, appearance=appearance, width=width,
                                             well=type(well).__name__, control=type(child).__name__,
                                             surplus=surplus, text=str(child.accessibilityLabel() or ''),
                                             ancestors=[type(child.superview()).__name__,
                                                        type(well.superview()).__name__],
                                             contents=[type(item).__name__ for item in well.subviews()])
                                failures.append(issue)
                            measured.append(dict(control=type(child).__name__, surplus=surplus))
                    record = dict(page=page_key, appearance=appearance, width=width,
                                  document=[document.frame().size.width, document.frame().size.height],
                                  simple_controls=measured)
                    records.append(record)
                    if destination:
                        stem = f"mac-{page_key}-{appearance}-{width}"
                        (destination / f"{stem}-page.png").write_bytes(fixture.capture(document))
                        (destination / f"{stem}-viewport.png").write_bytes(
                            fixture.capture(control.window.contentView()))
        if output:
            Path(output).mkdir(parents=True, exist_ok=True)
            Path(output, "mac-geometry.json").write_text(json.dumps(
                dict(pages=sorted(control.pages), records=records, failures=failures), indent=2) + "\n")
        self.assertEqual([], failures, json.dumps(failures[:20], indent=2))
        self.assertEqual(len(control.pages) * 4, len(records))
        # Legacy value wells remain on Computers. Measure every remaining well on
        # all pages above and ensure the Computers controls survive every layout.
        counts = [len(row['simple_controls']) for row in records if row['page'] == 'computers']
        self.assertEqual(len(counts), 4)
        self.assertGreater(min(counts), 0)
        self.assertEqual(len(set(counts)), 1, counts)

    def test_computer_header_and_actions_stay_in_bounds_and_rename_callback_fires(self):
        control = self.make_window(cleanup=self.addCleanup)
        control._select_page("computers")
        row = control.panel.list.arrangedSubviews()[0]
        callback = mock.Mock()
        original = control.panel._begin_rename
        control.panel._begin_rename = callback
        try:
            for width in (640, 900):
                set_size(control, width, 640)
                control.panel.refresh()
                fixture.settle(control.window)
                row = control.panel.list.arrangedSubviews()[0]
                interactive = [view for view in walk(row)
                               if isinstance(view, (widgets.Pressable, AppKit.NSButton))
                               and not view.isHiddenOrHasHiddenAncestor()]
                self.assertGreaterEqual(len(interactive), 3)
                rects = []
                for view in interactive:
                    rect = view.convertRect_toView_(view.bounds(), row)
                    self.assertGreaterEqual(rect.origin.x, -1, (width, rect))
                    self.assertLessEqual(rect.origin.x + rect.size.width, row.bounds().size.width + 1,
                                         (width, rect, row.bounds().size.width))
                    rects.append((view, rect))
                rename = next(view for view in interactive
                              if "Rename" in str(view.accessibilityLabel() or ""))
                click(rename)
                callback.assert_called_once()
                callback.reset_mock()
        finally:
            control.panel._begin_rename = original

    def test_one_and_five_computers_keep_all_actions_inside_each_card(self):
        control = self.make_window(cleanup=self.addCleanup)
        state = control.settings_store.current()
        phones = [peer for peer in state['peers'] if peer['port'] == 0]
        for count in (1, 5):
            state['peers'] = phones + [pairing.peer_entry(bytes([90 + index]) * 16,
                f'Synthetic workstation {index + 1} with a long name', 'windows', 24820,
                f'synthetic-complayout-{index}', '192.0.2.20', 0) for index in range(count)]
            control.panel.refresh()
            control._select_page('computers')
            self.assertEqual(len(control.panel.list.arrangedSubviews()), count)
            for width in (640, 900):
                set_size(control, width, 640)
                for row in control.panel.list.arrangedSubviews():
                    for view in walk(row):
                        if (not isinstance(view, (widgets.Pressable, AppKit.NSButton))
                                or view.isHiddenOrHasHiddenAncestor()):
                            continue
                        rect = view.convertRect_toView_(view.bounds(), row)
                        self.assertGreaterEqual(rect.origin.x, -1)
                        self.assertLessEqual(AppKit.NSMaxX(rect), row.bounds().size.width + 1)


if __name__ == "__main__":
    unittest.main()
