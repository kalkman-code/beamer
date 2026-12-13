"""Requested state-pill geometry, with synthetic native actions and unordered windows."""

import hashlib
import json
import os
import time
import unittest
from unittest.mock import patch

import AppKit
from Foundation import NSDate, NSRunLoop

import settings_ledger
import widgets
from core.row_descriptions import SETTINGS_ROW_HEIGHT


class RoomyRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def mount(self, row, width):
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (width, 300)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        root = window.contentView()
        root.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(root.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(root.topAnchor()),
            row.view.widthAnchor().constraintEqualToConstant_(width),
        ])
        row.set_narrow(width < 640)
        root.layoutSubtreeIfNeeded()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        root.layoutSubtreeIfNeeded()
        return window

    def test_state_pills_keep_one_size_and_clear_text_at_narrow_and_wide_widths(self):
        for width in (360, 640, 1100):
            for state in ('On', '1.79× pace', 'Automatic checks on'):
                with self.subTest(width=width, state=state):
                    row = settings_ledger.CapabilityRow('Playback and placement',
                        'Adjust animation timing and placement.', lambda: None, 'playback')
                    row.set_state(state)
                    window = self.mount(row, width)
                    pill = row.state_well.convertRect_toView_(row.state_well.bounds(), row.view)
                    title = row.title.view.convertRect_toView_(row.title.view.bounds(), row.view)
                    self.assertEqual((pill.size.width, pill.size.height), (264, 48))
                    self.assertGreaterEqual(row.view.frame().size.height, SETTINGS_ROW_HEIGHT)
                    self.assertTrue(AppKit.NSContainsRect(row.view.bounds(), pill))
                    self.assertTrue(AppKit.NSContainsRect(row.view.bounds(), title))
                    self.assertFalse(AppKit.NSIntersectsRect(title, pill))
                    self.assertFalse(window.isVisible())
                    row.set_state('Off')
                    window.contentView().layoutSubtreeIfNeeded()
                    self.assertEqual(row.state.text, 'Off')
                    self.assertEqual(row.state_well.bounds().size.width, 264)
        print("ROWSIZE_MAC_SAMPLE_PILLS", json.dumps(
            {"widths": [360, 640, 1100], "states": ["On", "1.79× pace", "Automatic checks on"],
             "pill_bounds": [264, 48]}, ensure_ascii=False, sort_keys=True), flush=True)

    def test_single_switch_stays_unboxed_and_uses_its_own_action(self):
        changes = []
        switch = widgets.Switch('Separate input sources', changes.append)
        content = widgets.stack()
        widgets.add(content, switch.view)
        section = settings_ledger.CapabilitySection('Input sources',
            'Separate keyboard and pointer sources.', 'input-sources', content, lambda: 'Off')
        self.mount(section.row, 360)
        self.assertGreaterEqual(section.row.view.bounds().size.height, SETTINGS_ROW_HEIGHT)
        switch.view.accessibilityPerformPress()
        self.assertEqual(changes, [True])
        self.assertFalse(section.is_open)
        self.assertIs(section.inline_control, switch.view)
        self.assertTrue(section.row.state_well.isHidden())
        self.assertTrue(section.row.disclosure.isHidden())

    def test_current_single_control_rows_keep_the_requested_height(self):
        from grouped_settings import DisclosureRow, OptionRow, _OptionView
        from mac_app.tests.design_offscreen import offscreen_control_window, settle
        # Overview quick-control rows are compact (32 pt) since 5fc5bd93b, as in test_grouped_settings.
        from overview_page import QUICK_ROW_HEIGHT as OVERVIEW_ROW_HEIGHT
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        # Like Qt, Selected animation has three compact inline switches.
        # These are 42 pt with a 30 pt switch, growing for wrapped captions.
        editor = control.grouped_design_preview
        inline_switches = (editor.shuffle_row.view, editor.activation_row.view, editor.landing_row.view)
        measurements = []
        counts = {}
        for width in (360, 640, 1400):
            measured = 0
            measured_switches = 0
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page_key in control.grouped_pages:
                page = control.pages[page_key]
                control._select_page(page_key)
                for disclosure in control.grouped_disclosures.get(page_key, ()):
                    if isinstance(disclosure, DisclosureRow):
                        disclosure.set_open(True)
                settle(control.window)
                minimum = OVERVIEW_ROW_HEIGHT if page_key == 'overview' else SETTINGS_ROW_HEIGHT
                tolerance = 1 if page_key == 'overview' else .5
                pending, seen = [page], set()
                while pending:
                    view = pending.pop()
                    pending.extend(view.subviews())
                    row = getattr(view, "list_row_owner", None) if isinstance(view, _OptionView) else None
                    if (not isinstance(row, OptionRow) or id(row) in seen or row.control is None
                            or row.view.isHiddenOrHasHiddenAncestor() or row.view.superview() is None
                            or not row.view.isDescendantOf_(page)):
                        continue
                    seen.add(id(row))
                    row.view.layoutSubtreeIfNeeded()
                    if row.line.superview() is None:
                        continue
                    row.line.layoutSubtreeIfNeeded()
                    height = row.view.frame().size.height
                    inline = row.control.superview().convertRect_toView_(
                        row.control.alignmentRectForFrame_(row.control.frame()), row.line)
                    measurements.append({"width": width, "page": page_key,
                                         "title": row.title.text or str(row.view.identifier()),
                                         "row_height": height, "control_bounds": [
                                             inline.origin.x, inline.origin.y,
                                             inline.size.width, inline.size.height]})
                    with self.subTest(width=width, page=page_key, title=row.title.text):
                        if page_key == 'design' and row.view in inline_switches:
                            measured_switches += 1
                            self.assertGreaterEqual(height, 42 - tolerance)
                            self.assertGreaterEqual(inline.size.height, 30 - tolerance)
                            reading = row.reading.convertRect_toView_(row.reading.bounds(), row.line)
                            self.assertFalse(AppKit.NSIntersectsRect(reading, inline))
                        else:
                            self.assertGreaterEqual(height, minimum - tolerance)
                        self.assertIs(row.control.superview(), row.line)
                        # Edge checks: NSContainsRect never contains an empty rect, and Input capture's
                        # control is empty while its Relaunch button is hidden.
                        line = AppKit.NSInsetRect(row.line.bounds(), -.5, -.5)
                        self.assertTrue(AppKit.NSMinX(line) <= AppKit.NSMinX(inline)
                                        and AppKit.NSMinY(line) <= AppKit.NSMinY(inline)
                                        and AppKit.NSMaxX(inline) <= AppKit.NSMaxX(line)
                                        and AppKit.NSMaxY(inline) <= AppKit.NSMaxY(line),
                                        (tuple(inline.origin), tuple(inline.size), tuple(line.size)))
                    measured += 1
            counts[width] = measured
            self.assertGreater(measured, 0)
            self.assertEqual(measured_switches, len(inline_switches))
        self.assertTrue(measurements)
        print("ROWSIZE_MAC_INLINE_COUNTS", json.dumps(counts, sort_keys=True), flush=True)
        print("ROWSIZE_MAC_SETTINGS_LISTS", json.dumps(measurements, sort_keys=True), flush=True)

    def test_every_disclosable_row_repeatedly_keeps_values(self):
        from mac_app.tests.design_offscreen import offscreen_control_window, settle
        from tools.onerow_mac_inventory import sections, walk
        from feature_details import _DisclosureStack
        from inline_choice import InlineChoice
        from core.tests.phone_features import phone_features

        self.enterContext(phone_features())
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        store = control.settings_store
        from core import pairing
        store._cache["peers"].append(pairing.peer_entry(
            bytes([2]) * 16, "Synthetic phone", "ios", 0,
            pairing._b64(bytes([3]) * 32), "", 100))
        book = control.controller.book
        self.enterContext(patch.object(book, "read", side_effect=lambda: store._cache["peers"]))
        self.enterContext(patch.object(book, "peers", side_effect=lambda: store._cache["peers"]))
        control.panel.refresh()
        control.mobile_workbench.refresh()
        store.path.write_bytes(json.dumps(store.current(), sort_keys=True).encode("utf-8"))
        before = store.path.read_bytes()
        raw_before = json.dumps(store.current(), sort_keys=True)
        saves_before = (len(store.save.mock_calls), len(store.save_settings.mock_calls))

        def values(root):
            found = []
            for index, view in enumerate(walk(root, include_hidden=True)):
                if isinstance(view, settings_ledger._CapabilityHeader):
                    found.append((index, "shown-state", view.row_ref().state.text))
                if isinstance(view, (widgets._Track, widgets._Tick)):
                    found.append((index, "drawn-toggle", type(view).__name__,
                                  bool(vars(view).get("on", False))))
                if isinstance(view, widgets.Pressable) and view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole:
                    found.append((index, "accessible-toggle", str(view.accessibilityLabel()),
                                  str(view.accessibilityValue())))
                attributes = (vars(view) if isinstance(view, (widgets._ControlBox,
                              widgets._ResponsiveView, widgets._RulerView, InlineChoice)) else {})
                owner = attributes.get("segmented_owner") or attributes.get("owner")
                if owner is not None and hasattr(owner, "value"):
                    found.append((index, str(view.accessibilityLabel() or type(view).__name__),
                                  repr(owner.value)))
                elif isinstance(view, AppKit.NSPopUpButton):
                    found.append((index, str(view.accessibilityLabel() or "choice"),
                                  str(view.titleOfSelectedItem())))
                elif isinstance(view, AppKit.NSTextField) and view.isEditable():
                    found.append((index, str(view.accessibilityLabel() or "text"), str(view.stringValue())))
                elif isinstance(view, AppKit.NSSlider):
                    found.append((index, str(view.accessibilityLabel() or "slider"), view.doubleValue()))
                popup = attributes.get("choice_popup")
                if popup is not None:
                    found.append((index, "inline-choice", str(popup.titleOfSelectedItem())))
            found.append(("home-shortcut", "Emergency return shortcut", control.home_chord.value))
            found.append(("home-shortcut-shown", "Emergency return shortcut", control.home_chord.key.text))
            for name, value in vars(control).items():
                if isinstance(value, (widgets.KeyRecorder, widgets.JumpKeyRecorder)):
                    found.append((name, "shortcut", value.value, value.key.text))
            for machine, row in control.crossing_ledger.rows.items():
                found.append((f"peer-shortcut/{machine}", "shortcut", row.jump.value, row.jump.key.text))
            return found

        retained = {}
        fixed_controls = {}
        row_keys = {}
        inventory_before = None

        def unchanged(page, key, root, expected):
            label = f"{page}/{key}"
            self.assertEqual(values(root), expected, f"{label}: control value changed (after versus before)")
            self.assertEqual(json.dumps(store.current(), sort_keys=True), raw_before,
                             f"{label}: in-memory saved values changed (after versus before)")
            self.assertEqual(store.path.read_bytes(), before,
                             f"{label}: settings bytes changed (after versus before)")
            self.assertEqual((len(store.save.mock_calls), len(store.save_settings.mock_calls)), saves_before,
                             f"{label}: opening a row requested a save")

        def shown_value(section):
            state = getattr(section.row, "state", None)
            if state is not None:
                return state.text
            return section.row.summary.text

        soak_seconds = float(os.environ.get("BEAMER_ROW_SOAK_SECONDS", "0"))
        cycles = max(2, int(os.environ.get("BEAMER_ROW_CYCLES", "20")))
        deadline = time.monotonic() + soak_seconds
        pages = {}
        transitions = {}
        started = time.monotonic()
        cycle = 0
        print("ASKS3_COVERAGE drawn_toggles=1 accessible_toggles=1 paired_phone=1", flush=True)
        while cycle < cycles or (soak_seconds > 0 and time.monotonic() < deadline):
            for page in control.pages:
                if cycle == 0:
                    print(f"ASKS3_PAGE {page}", flush=True)
                control._select_page(page)
                settle(control.window)
                root = control.pages[page]
                current = values(root)
                expected = retained.setdefault(page, current)
                self.assertEqual(current, expected, f"{page}: values changed between cycles")
                fixed_controls[page] = len(current)
                page_sections = sections(control, page)
                pages[page] = len(page_sections)
                row_keys[page] = [section.key for section in page_sections]
                grouped_names = {}
                for view in walk(root, include_hidden=True):
                    row = getattr(view, "list_row_owner", None)
                    if row is None:
                        continue
                    title = getattr(getattr(row, "title", None), "text", "") or type(row).__name__
                    grouped_names[title] = grouped_names.get(title, 0) + 1
                    row_keys[page].append(f"grouped/{title}/{grouped_names[title]}")
                for section in page_sections:
                    row = section.row
                    always_open = getattr(section, "always_open", True)
                    inline_control = getattr(section, "inline_control", None)
                    if row.view.isHidden() or always_open or inline_control is not None:
                        visible_before = not section.view.isHidden()
                        shown = shown_value(section)
                        for opened in (True, False):
                            section.set_open(opened)
                            settle(control.window)
                            self.assertEqual(not section.view.isHidden(), visible_before,
                                             f"{page}/{section.key}: non-disclosure row visibility changed")
                            self.assertEqual(shown_value(section), shown,
                                             f"{page}/{section.key}: shown value changed on a non-disclosure row")
                            unchanged(page, section.key, root, expected)
                        continue
                    with self.subTest(cycle=cycle, page=page, key=section.key):
                        self.assertFalse(section.is_open,
                                         f"{page}/{section.key}: row was not closed before opening")
                        shown = row.state.text
                        section.set_open(True)
                        settle(control.window)
                        self.assertFalse(section.view.isHidden(),
                                         f"{page}/{section.key}: row disappeared after opening")
                        self.assertTrue(section.is_open, f"{page}/{section.key}: row did not open")
                        self.assertEqual(row.state.text, shown,
                                         f"{page}/{section.key}: shown value changed after opening")
                        self.assertEqual(store.path.read_bytes(), before,
                                         f"{page}/{section.key}: settings bytes changed after opening")
                        unchanged(page, section.key, root, expected)
                        transitions[page] = transitions.get(page, 0) + 1
                        section.set_open(False)
                        settle(control.window)
                        self.assertFalse(section.view.isHidden(),
                                         f"{page}/{section.key}: row disappeared after closing")
                        self.assertFalse(section.is_open, f"{page}/{section.key}: row did not close")
                        self.assertEqual(row.state.text, shown,
                                         f"{page}/{section.key}: shown value changed after closing")
                        self.assertEqual(store.path.read_bytes(), before,
                                         f"{page}/{section.key}: settings bytes changed after closing")
                        unchanged(page, section.key, root, expected)
                        transitions[page] += 1
                if page == "crossing":
                    deck = control.crossing_page
                    for extras in (True, False):
                        deck.show_extras(extras)
                        settle(control.window)
                        unchanged(page, "additional-features", root, expected)
                        transitions[page] = transitions.get(page, 0) + 1
                    row_keys[page] += list(deck.sections)
                    pages[page] += len(deck.sections)
                for view in walk(root, include_hidden=True):
                    if not isinstance(view, _DisclosureStack) or view.feature_button is None:
                        continue
                    if view.feature_button.view.isHidden():
                        continue
                    key = f"details/{view.feature_button.view.accessibilityLabel()}"
                    row_keys[page].append(key)
                    was_hidden = view.feature_body.isHidden()
                    for hidden in (not was_hidden, was_hidden):
                        view.feature_button.target.fire_(view.feature_button.view)
                        settle(control.window)
                        self.assertEqual(view.feature_body.isHidden(), hidden,
                                         f"{page}/{key}: disclosure body did not toggle")
                        unchanged(page, key, root, expected)
                        transitions[page] = transitions.get(page, 0) + 1
                    self.assertEqual(view.feature_body.isHidden(), was_hidden,
                                     f"{page}/{key}: disclosure did not return to its initial state")
                if page == "design":
                    for disclosure in control.grouped_design_disclosures:
                        key = f"details/{disclosure.button.view.accessibilityLabel()}"
                        row_keys[page].append(key)
                        was_open = disclosure.is_open
                        for opened in (not was_open, was_open):
                            disclosure.set_open(opened)
                            settle(control.window)
                            self.assertEqual(disclosure.is_open, opened,
                                             f"{page}/{key}: grouped disclosure did not toggle")
                            unchanged(page, key, root, expected)
                            transitions[page] = transitions.get(page, 0) + 1
                        self.assertEqual(disclosure.is_open, was_open,
                                         f"{page}/{key}: grouped disclosure did not return to its initial state")
                for index, disclosure in enumerate(control.grouped_disclosures.get(page, ())):
                    key = f"grouped-disclosure/{index}/{disclosure.button.view.accessibilityLabel()}"
                    was_open = disclosure.is_open
                    for opened in (not was_open, was_open):
                        disclosure.set_open(opened)
                        settle(control.window)
                        self.assertEqual(disclosure.is_open, opened,
                                         f"{page}/{key}: grouped disclosure did not toggle")
                        unchanged(page, key, root, expected)
                        transitions[page] = transitions.get(page, 0) + 1
                    self.assertEqual(disclosure.is_open, was_open,
                                     f"{page}/{key}: grouped disclosure did not return to its initial state")
                pages[page] = len(row_keys[page])
                unchanged(page, "fixed-controls", root, expected)
            cycle += 1
            if cycle == 1:
                inventory_before = json.loads(json.dumps(row_keys))
                print("ASKS3_INVENTORY " + json.dumps(dict(rows=row_keys, controls=fixed_controls)), flush=True)
            self.assertEqual(row_keys, inventory_before, "Page/row inventory changed between cycles")
            print(f"ASKS3_CYCLE {cycle} transitions={transitions}", flush=True)
        self.assertGreater(pages.get("crossing", 0), 0, "Crossing row list was not covered")
        self.assertGreater(pages.get("design", 0), 0, "Design row list was not covered")
        print(f"ASKS3_RETAINED platform=mac cycles={cycle} pages={pages} transitions={transitions} "
              f"rows={sum(map(len, row_keys.values()))} controls={sum(fixed_controls.values())} "
              f"fixed_controls={fixed_controls} "
              f"soak_seconds={soak_seconds:.1f} seconds={time.monotonic() - started:.2f} "
              f"settings_bytes={len(before)} settings_sha256={hashlib.sha256(before).hexdigest()} "
              f"final_settings_sha256={hashlib.sha256(store.path.read_bytes()).hexdigest()}", flush=True)


if __name__ == '__main__':
    unittest.main()
