"""Native shared-row regression, with no ordered window and no input events."""

import os
import tempfile
import unittest
from unittest import mock

from tools.onerow_mac_inventory import AppKit, controls, run, settings_ledger, widgets


class SingleControlRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_switch_refresh_does_not_search_native_selectors_for_segmented_metadata(self):
        switch = widgets.Switch("A switch")
        content = widgets.stack()
        widgets.add(content, switch.view)
        section = settings_ledger.CapabilitySection("Switch", "A synthetic row.", "switch", content, lambda: "Off")
        original_parent = switch.view.superview()
        lookups = []
        native_getattr = getattr

        def tracked(value, name, *default):
            if value is switch.view and name == "segmented_owner":
                lookups.append(name)
            return native_getattr(value, name, *default)

        with mock.patch.object(settings_ledger, "getattr", side_effect=tracked, create=True):
            for _ in range(10):
                section.refresh()
        self.assertEqual(lookups, [], "A native switch has no segmented metadata to resolve")
        self.assertIs(section.inline_control, switch.view)
        self.assertEqual(switch.view.superview(), original_parent)

    def test_plain_field_container_refresh_has_no_segmented_metadata_search(self):
        editor, _control = widgets.field()
        content = widgets.stack()
        widgets.add(content, editor)
        section = settings_ledger.CapabilitySection("Text", "A synthetic row.", "text", content, lambda: "Set")
        original_parent = editor.superview()
        lookups = []
        native_getattr = getattr

        def tracked(value, name, *default):
            if value is editor and name == "segmented_owner":
                lookups.append(name)
            return native_getattr(value, name, *default)

        with mock.patch.object(settings_ledger, "getattr", side_effect=tracked, create=True):
            for _ in range(10):
                section.refresh()
        self.assertEqual(lookups, [])
        self.assertIsNone(editor.segmented_owner)
        self.assertIs(section.inline_control, editor)
        self.assertEqual(editor.superview(), original_parent)

    def test_segmented_choices_stay_in_the_body_after_repeated_refresh(self):
        for wrapped in (False, True):
            with self.subTest(wrapped=wrapped):
                selector = widgets.Segmented([("one", "One"), ("two", "Two")])
                selector.value = "two"
                content = widgets.stack()
                child = widgets.field_row("Choice", selector.view)[0] if wrapped else selector.view
                widgets.add(content, child)
                original_parent = selector.view.superview()
                section = settings_ledger.CapabilitySection("Choice", "A synthetic row.", "choice", content, lambda: "Two")
                for _ in range(10):
                    section.refresh()
                self.assertIsNone(section.inline_control)
                self.assertEqual(selector.view.superview(), original_parent)
                self.assertTrue(selector.view.isDescendantOf_(content))
                self.assertEqual(selector.value, "two")

    def test_field_row_refresh_reuses_its_cached_selector(self):
        editor, _control = widgets.field()
        row, _words = widgets.field_row("Name", editor)
        owner = row.owner
        content = widgets.stack()
        widgets.add(content, row)
        section = settings_ledger.CapabilitySection("Name", "A synthetic row.", "name", content, lambda: "Set")
        lookups = []
        native_getattr = getattr

        def tracked(value, name, *default):
            if (value is editor or value is row) and name == "segmented_owner":
                lookups.append(name)
            return native_getattr(value, name, *default)

        with mock.patch.object(settings_ledger, "getattr", side_effect=tracked, create=True):
            for _ in range(10):
                section.refresh()
        self.assertIsNone(owner.selector)
        self.assertEqual(lookups, [])

    def test_future_single_switch_never_opens_and_keeps_its_handler(self):
        calls = []
        switch = widgets.Switch("Future setting", calls.append)
        content = widgets.stack()
        widgets.add(content, switch.view)
        section = settings_ledger.CapabilitySection("Future setting", "A synthetic row.", "future",
                                                    content, lambda: "Off")
        section.set_open(True)
        self.assertFalse(section.is_open)
        self.assertEqual(section.inline_control, switch.view)
        self.assertTrue(section.row.disclosure.isHidden())
        switch.view.callback()
        self.assertEqual(calls, [True])

    def test_conditional_second_control_restores_disclosure_then_flattens_again(self):
        content = widgets.stack()
        one = widgets.Switch("One")
        two = widgets.Switch("Two")
        widgets.add(content, one.view)
        widgets.add(content, two.view)
        two.view.setHidden_(True)
        section = settings_ledger.CapabilitySection("Conditional", "A synthetic row.", "conditional",
                                                    content, lambda: "Off")
        section.set_open(True)
        self.assertFalse(section.is_open)
        self.assertEqual(section.inline_control, one.view)
        two.view.setHidden_(False)
        section.refresh()
        section.set_open(True)
        self.assertTrue(section.is_open)
        self.assertIsNone(section.inline_control)
        self.assertEqual(len(controls(section.content)), 2)
        two.view.setHidden_(True)
        section.refresh()
        section.set_open(True)
        self.assertFalse(section.is_open)
        self.assertEqual(section.inline_control, one.view)

    def test_bare_control_body_does_not_hide_the_inlined_control(self):
        for attached in (False, True):
            with self.subTest(attached=attached):
                switch = widgets.Switch("Bare switch")
                section = settings_ledger.CapabilitySection("Bare switch", "A synthetic row.", "bare",
                                                            switch.view, lambda: "Off", attached=attached)
                section.set_open(True)
                section.refresh()
                self.assertFalse(section.is_open)
                self.assertEqual(section.inline_control, switch.view)
                self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())

    def test_nested_single_control_disclosure_keeps_its_body_reachable(self):
        from feature_details import disclosure
        switch = widgets.Switch("Nested switch")
        content = disclosure("Nested details", switch.view)
        section = settings_ledger.CapabilitySection("Nested", "A synthetic row.", "nested",
                                                    content, lambda: "Off")
        section.set_open(True)
        self.assertFalse(section.is_open)
        self.assertEqual(section.inline_control, content)
        self.assertTrue(content.feature_button.view.isHidden())
        self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())

    def test_header_toggle_and_single_body_control_both_stay_reachable(self):
        content = widgets.stack()
        feature = widgets.Switch("Feature")
        extra = widgets.Switch("Extra")
        widgets.add(content, feature.view)
        widgets.add(content, extra.view)
        toggle = settings_ledger._CapabilityToggle("Feature", lambda: feature)
        section = settings_ledger.CapabilitySection("Feature", "A synthetic row.", "header",
                                                    content, lambda: "Off", toggle=toggle)
        section.set_open(True)
        self.assertFalse(section.is_open)
        self.assertEqual(section.inline_control, extra.view)
        self.assertFalse(extra.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(toggle.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(extra.words.view.isHidden())

    def test_input_source_switch_has_no_control_box_in_either_state(self):
        content = widgets.stack()
        feature = widgets.Switch("Input sources")
        widgets.add(content, feature.view)
        choices = [widgets.MenuChoice([("here", "This computer"), ("other", "Paired computer")])
                   for _ in range(2)]
        for choice in choices:
            widgets.add(content, choice.view)
        toggle = settings_ledger._CapabilityToggle("Input sources", lambda: feature)
        section = settings_ledger.CapabilitySection("Input sources", "Choose independent input sources here.",
                                                    "input-sources", content,
                                                    lambda: "On" if feature.value else "Off", toggle=toggle)
        for enabled in (False, True):
            feature.value = enabled
            section.refresh()
            self.assertTrue(section.row.state_well.isHidden())
            self.assertEqual(toggle.view.superview(), section.row.reading)
            self.assertFalse(toggle.view.isHiddenOrHasHiddenAncestor())
            self.assertEqual(toggle.view.layer().borderWidth(), 0)
            self.assertEqual(section.row.summary.text, "Separate keyboard and pointer sources.")

    def test_real_page_rows_use_balanced_boxes_and_short_descriptions(self):
        from tools.onerow_mac_inventory import capture, offscreen_control_window, phone_features, sections, settle
        from pathlib import Path
        with phone_features():
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
            try:
                for page in control.pages:
                    control._select_page(page)
                    settle(control.window)
                    for section in sections(control, page):
                        if section.key != "audio":
                            self.assertLessEqual(len(section.row.summary.text.split()), 6,
                                                 (page, section.key, section.row.summary.text))
                        # Grouped sections carry no header toggle.
                        if getattr(section.row, "toggle", None) is not None:
                            self.assertEqual(section.row.toggle.view.isDescendantOf_(section.row.state_well),
                                             bool(getattr(section.row, "balanced", False)))
                control._select_page("design")
                section = control.grouped_design_preview
                playback = control.grouped_design_anchors["playback"][1]
                self.assertTrue(playback.isDescendantOf_(section.view))
                for width in (640, 1100):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(control.window)
                    self.assertTrue(section.always_open)
                    state_well = getattr(section.row, "state_well", None)
                    self.assertTrue(state_well is None or state_well.isHidden())
                    if os.environ.get("ONEROW_PRESENTATION_RENDER"):
                        target = Path(os.environ["ONEROW_PRESENTATION_RENDER"])
                        target.mkdir(parents=True, exist_ok=True)
                        (target / f"mac-option-{width}.png").write_bytes(capture(section.row.view))
                    control._select_page("features")
                    # The grouped Features page mounts the source switch in its own option row; the
                    # superseded ledger section keeps only a detached header toggle.
                    control.feature_ledger.select("input-sources")
                    source = control.input_row_owners[0]
                    switch = control.independent_sources_switch
                    for enabled in (False, True):
                        control.settings_store._cache["independent_sources"] = enabled
                        control.independent_sources_switch.value = enabled
                        control._refresh_input_sources(control.settings_store.current())
                        control._reflect()
                        control.feature_ledger.refresh()
                        settle(control.window)
                        self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
                        self.assertTrue(switch.view.isDescendantOf_(source.view))
                        self.assertEqual(switch.value, enabled)
                        if os.environ.get("ONEROW_PRESENTATION_RENDER"):
                            (target / f"mac-input-sources-{width}-{enabled}.png").write_bytes(capture(source.view))
                    control._select_page("design")
            finally:
                control.window.close()

    def test_inline_native_options_fit_their_title_and_restore_their_body_constraints(self):
        content = widgets.stack()
        title = "A complete native option that needs more than the retired pill width"
        choice = widgets.MenuChoice([("one", title), ("two", "Second option")])
        widgets.add(content, choice.view)
        original = [constraint for constraint in content.constraints()
                    if constraint.isActive() and (constraint.firstItem() == choice.view
                                                 or constraint.secondItem() == choice.view)]
        self.assertTrue(original)
        section = settings_ledger.CapabilitySection("Options", "Choose the option used here.", "future-options",
                                                    content, lambda: "First option")
        self.assertEqual(section._inline_cap.constant(), 160)
        self.assertLess(section._inline_cap.priority(), choice.view.minimum_width.priority())
        self.assertFalse(choice.popup.isHiddenOrHasHiddenAncestor())
        self.assertEqual(choice.view.minimum_width.constant(), 160)
        self.assertEqual(choice.view.preferred_width.constant(), 320)
        face_limit = next(constraint for constraint in choice.view.constraints()
                          if constraint.firstItem() == choice.view and constraint.secondItem() is None
                          and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
                          and constraint.relation() == AppKit.NSLayoutRelationLessThanOrEqual)
        self.assertEqual(face_limit.constant(), 320)
        self.assertLess(face_limit.priority(), choice.view.minimum_width.priority())
        self.assertEqual(choice.popup.titleOfSelectedItem(), title)
        self.assertEqual(choice.popup.toolTip(), title)
        self.assertEqual(choice.popup.itemAtIndex_(0).toolTip(), title)
        self.assertTrue(all(not constraint.isActive() for constraint in original))
        extra = widgets.Switch("Extra")
        widgets.add(content, extra.view)
        section.refresh()
        self.assertIsNone(section._inline_cap)
        self.assertEqual(choice.view.superview(), content)
        self.assertTrue(all(constraint.isActive() for constraint in original))

    def test_single_option_choice_is_direct_and_can_gain_another_choice(self):
        calls = []
        choice = widgets.MenuChoice([("one", "Only choice")], on_change=calls.append)
        view = choice.view
        self.assertFalse(choice.popup.isHidden())
        self.assertTrue(view.options.isHidden())
        choice.popup.menu().performActionForItemAtIndex_(0)
        self.assertEqual(calls, ["one"])
        choice.set_choices([("one", "Only choice"), ("two", "Other choice")])
        self.assertFalse(choice.popup.isHidden())
        self.assertTrue(view.options.isHidden())
        self.assertEqual(choice.popup.numberOfItems(), 2)
        choice.popup.menu().performActionForItemAtIndex_(1)
        self.assertEqual(calls, ["one", "two"])

    def test_inlining_keeps_attributed_permission_and_status_notes_visible(self):
        content = widgets.stack()
        switch = widgets.Switch("Feature")
        note = widgets.note("")
        widgets.add(content, switch.view)
        widgets.add(content, note.view)
        section = settings_ledger.CapabilitySection("Feature", "A synthetic row.", "note",
                                                    content, lambda: "Off")
        self.assertEqual(note.view.superview(), section.row.content)
        self.assertTrue(note.view.isHidden())
        note.set("Permission is requested when this feature is enabled.")
        self.assertFalse(note.view.isHiddenOrHasHiddenAncestor())
        extra = widgets.Switch("Extra")
        widgets.add(content, extra.view)
        section.refresh()
        section.set_open(True)
        self.assertTrue(section.is_open)
        self.assertEqual(note.view.superview(), content)

    def test_no_page_or_design_tab_opens_to_one_control(self):
        with tempfile.TemporaryDirectory() as destination:
            report = run(os.environ.get("ONEROW_REPORT", destination), strict=True, renders=False,
                         cleanup=self.addCleanup)
        pages = set(report["pages_visited"])
        # Advanced was folded into Computers, so its destination now resolves there.
        import pages as page_table
        self.assertEqual(page_table.page_for_destination("advanced"), "computers")
        self.assertTrue({"crossing", "features", "design", "transfers", "computers",
                         "readiness", "app", "mobile"}.issubset(pages))
        self.assertGreater(report["summary"]["unique_rows"], 30)
        self.assertIn("parity", pages)

    def test_rebuilding_original_stack_retires_extracted_control_and_notes(self):
        content = widgets.stack()
        original = widgets.Switch("Original")
        old_note = widgets.note("Original status")
        widgets.add(content, original.view)
        widgets.add(content, old_note.view)
        section = settings_ledger.CapabilitySection("Rebuilt", "A synthetic row.", "rebuilt",
                                                    content, lambda: "Off")
        self.assertEqual(section.inline_control, original.view)
        for view in list(content.arrangedSubviews()):
            content.removeArrangedSubview_(view)
            view.removeFromSuperview()
        replacement = widgets.Switch("Replacement")
        new_note = widgets.note("Replacement status")
        widgets.add(content, replacement.view)
        widgets.add(content, new_note.view)
        section.refresh()
        self.assertEqual(section.inline_control, replacement.view)
        self.assertEqual(section.control_views(), [replacement.view])
        self.assertIsNone(original.view.superview())
        self.assertIsNone(old_note.view.superview())
        self.assertEqual(new_note.view.superview(), section.row.content)

    def test_detaching_original_parent_retires_its_extracted_control(self):
        content, host = widgets.stack(), widgets.stack()
        original = widgets.Switch("Original")
        widgets.add(host, original.view)
        widgets.add(content, host)
        section = settings_ledger.CapabilitySection("Detached", "A synthetic row.", "detached",
                                                    content, lambda: "Off")
        content.removeArrangedSubview_(host)
        host.removeFromSuperview()
        replacement = widgets.Switch("Replacement")
        widgets.add(content, replacement.view)
        section.refresh()
        self.assertEqual(section.inline_control, replacement.view)
        self.assertEqual(section.control_views(), [replacement.view])
        self.assertIsNone(original.view.superview())

    def test_rebuilding_note_slot_does_not_restore_a_retired_note(self):
        content, note_host = widgets.stack(), widgets.stack()
        control = widgets.Switch("Feature")
        old_note = widgets.note("Original status")
        widgets.add(content, control.view)
        widgets.add(content, note_host)
        widgets.add(note_host, old_note.view)
        section = settings_ledger.CapabilitySection("Notes", "A synthetic row.", "notes",
                                                    content, lambda: "Off")
        for view in list(note_host.arrangedSubviews()):
            note_host.removeArrangedSubview_(view)
            view.removeFromSuperview()
        new_note = widgets.note("Replacement status")
        widgets.add(note_host, new_note.view)
        section.refresh()
        self.assertIsNone(old_note.view.superview())
        self.assertEqual(new_note.view.superview(), section.row.content)
        extra = widgets.Switch("Extra")
        widgets.add(content, extra.view)
        section.refresh()
        self.assertIsNone(old_note.view.superview())
        self.assertEqual(new_note.view.superview(), note_host)

    def test_design_follow_menu_rebuild_replaces_its_extracted_selector(self):
        from tools.onerow_mac_inventory import offscreen_control_window, phone_features
        with phone_features():
            control = offscreen_control_window(cleanup=self.addCleanup)
            try:
                section = next(section for section in control.design_sections if section.key == "preview")
                original = control.follow_select.view
                # The grouped section holds the selector directly in its host, not as an extracted inline control.
                self.assertEqual(original.superview(), control.follow_host)
                self.assertTrue(original.isDescendantOf_(section.view))
                control._follow_menu_key = None
                control._refresh_design_follow()
                replacement = control.follow_select.view
                section.refresh()
                self.assertNotEqual(original, replacement)
                self.assertEqual(replacement.superview(), control.follow_host)
                self.assertTrue(replacement.isDescendantOf_(section.view))
                self.assertEqual([view for view in section.control_views() if view in (original, replacement)],
                                 [replacement])
                self.assertFalse(replacement.isHiddenOrHasHiddenAncestor())
                self.assertIsNone(original.superview())
            finally:
                control.window.close()


if __name__ == "__main__":
    unittest.main()
