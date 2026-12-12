"""Every settings section in an unordered, synthetic two-computer window."""

import copy
import json
import os
from pathlib import Path
import unittest

from tools.onerow_mac_inventory import (
    offscreen_control_window, sections, settle, walk,
)
from mac_app.tests.test_uibuild import click
from mac_app.tests.render_gate5 import opaque_capture
import widgets
from feature_details import _DisclosureStack
from row_controls import logical_controls
from core.feature_panels import is_repeated_row_label
from core.tests.phone_features import phone_features


def grouped_panel(section):
    """The grouped SectionPanel behind a section: itself, or the one a remaining-pages section wraps."""
    return section if hasattr(section, "scope_chip") else getattr(section, "panel", None)


def scope_label(section):
    """The scope chip text: a ledger row's own label, or the grouped panel's heading chip."""
    label = getattr(section.row, "scope_label", None)
    panel = grouped_panel(section)
    if label is None and panel is not None and not panel.scope_chip.isHidden():
        label = panel.scope.view
    return label


def owner_hidden(section):
    return section._owner_hidden() if hasattr(section, "_owner_hidden") else False


def section_body(section):
    panel = grouped_panel(section)
    return section.body if hasattr(section, "body") else panel.body


def row_scope_controls(section):
    controls = []
    inline = section.inline_control
    if inline is not None and not inline.isHiddenOrHasHiddenAncestor():
        controls.append(inline)
    toggle = getattr(section.row, "toggle", None)
    if (toggle is not None and not toggle.view.isHiddenOrHasHiddenAncestor()
            and toggle.view not in controls):
        controls.append(toggle.view)
    return controls


class SettingsRowsHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        cls.records = []

    @classmethod
    def tearDownClass(cls):
        destination = os.environ.get("ROWS_RENDER_DIR")
        if destination:
            Path(destination).mkdir(parents=True, exist_ok=True)
            (Path(destination) / "rows.json").write_text(json.dumps(cls.records, indent=2) + "\n")
        cls.control.previews.stop()
        cls.control.tile_hover.stop()
        cls.control.appearance_watch.stop()
        cls.window.close()

    def test_every_card_and_retained_disclosure_keeps_its_controls(self):
        control = self.control
        before = copy.deepcopy(control.settings_store.current())
        for page in control.pages:
            control._select_page(page)
            for section in sections(control, page):
                if owner_hidden(section):
                    section.set_open(True)
                    self.assertFalse(section.is_open, (page, section.key))
                    continue
                for _ in range(3):
                    section.set_open(False)
                    section.set_open(True)
                    section.refresh()
                    settle(self.window)
                    # A grouped section's set_open is a no-op: its panel never collapses.
                    self.assertTrue(getattr(section, "always_open", True), (page, section.key))
                    self.assertFalse(section.row.view.accessibilityPerformPress())
                    slot = getattr(section.row, "disclosure_slot", None)
                    if slot is not None:
                        self.assertTrue(slot.isHidden())
                    else:
                        # A grouped panel has no header to press, so it has no disclosure slot to hide.
                        self.assertFalse(isinstance(section.row.view, widgets.Pressable), (page, section.key))
                    if section.inline_control is not None:
                        self.assertFalse(section.inline_control.isHiddenOrHasHiddenAncestor(), (page, section.key))
                    else:
                        self.assertFalse(section_body(section).isHidden(), (page, section.key))
                        self.assertTrue(logical_controls(section.content) or list(section.content.subviews()))
                self.records.append(dict(page=page, key=section.key, flat=True,
                                         inline=section.inline_control is not None))
            for view in list(walk(control.pages[page])):
                if not isinstance(view, _DisclosureStack) or view.feature_button.view.isHidden():
                    continue
                button, body = view.feature_button.view, view.feature_body
                original = body.isHidden()
                if not original:
                    click(self.window, button)
                for _ in range(3):
                    click(self.window, button)
                    self.assertFalse(body.isHidden(), (page, button.accessibilityLabel()))
                    self.assertNotEqual(len(logical_controls(body)), 1,
                                        (page, button.accessibilityLabel()))
                    shown = [child for child in walk(body) if not child.isHiddenOrHasHiddenAncestor()]
                    self.assertTrue(shown)
                    settle(self.window)
                    self.assertFalse(body.isHidden())
                    click(self.window, button)
                    self.assertTrue(body.isHidden())
                if not original:
                    click(self.window, button)
                self.records.append(dict(page=page, disclosure=str(button.accessibilityLabel())))
        self.assertEqual(before, control.settings_store.current())

    def test_open_rows_hide_body_labels_that_repeat_their_title_or_description(self):
        from tools.onerow_mac_inventory import AppKit
        from grouped_settings import OptionRow

        control = self.control
        named = set()
        for page in control.pages:
            if page == 'parity':
                control.sidebar.rows['app'][1].accessibilityPerformPress()
                self.assertEqual(control.page, 'app')
                click(self.window, control.parity_button.view)
            else:
                control.sidebar.rows[page][1].accessibilityPerformPress()
            self.assertEqual(control.page, page)
            if page == 'features':
                for key in ('media-keys', 'key-source'):
                    control.feature_ledger.select(key)
                    root = control.feature_ledger.module_views[key]
                    owners = [(vars(view) if type(view).__hasdict__ else {}).get('list_row_owner')
                              for view in walk(root, include_hidden=True)]
                    self.assertTrue(any(isinstance(owner, OptionRow) for owner in owners), key)
                    self.assertFalse(root.isHiddenOrHasHiddenAncestor(), key)
                    self.assertIs(root.window(), self.window)
                    named.add(key)
            settle(self.window)
            for view in walk(control.pages[page], include_hidden=True):
                metadata = vars(view) if type(view).__hasdict__ else {}
                row = metadata.get('list_row_owner')
                if not isinstance(row, OptionRow) or view.isHiddenOrHasHiddenAncestor():
                    continue
                for label in walk(view, include_hidden=True):
                    if (not isinstance(label, AppKit.NSTextField) or label.isEditable()
                            or label in (row.title.view, row.description.view)):
                        continue
                    if is_repeated_row_label(label.stringValue(), row.title.text, row.description.text):
                        self.assertTrue(label.isHiddenOrHasHiddenAncestor(),
                                        (page, row.title.text, label.stringValue()))
        self.assertEqual(named, {"media-keys", "key-source"})

    def test_mac_row_titles_match_the_shared_names(self):
        transfer_titles = {section.key: section.row.title.text for section in sections(self.control, "transfers")}
        self.assertEqual(transfer_titles["sending"], "Sending")
        self.assertEqual(transfer_titles["receiving"], "Receiving")
        colours = next(section for section in self.control.design_sections if section.key == "colours")
        # The grouped Design page names the section for what it holds.
        self.assertEqual(colours.row.title.text, "Colour palette")

    def test_emergency_return_stays_visible_after_refresh_and_page_changes(self):
        control = self.control
        for width in (640, 1100):
            self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for _ in range(3):
                control._select_page("crossing")
                control.crossing_page.show_extras(False)
                control._reflect()
                settle(self.window)
                recorder = control.home_chord.view
                self.assertTrue(recorder.isDescendantOf_(control.crossing_page.sections["back"].view))
                self.assertFalse(recorder.isHiddenOrHasHiddenAncestor())
                self.assertGreater(recorder.bounds().size.width, 20)
                self.assertGreater(recorder.bounds().size.height, 20)
                control._select_page("features")

    def test_shuffle_controls_follow_the_selected_design_moment(self):
        control = self.control
        control._select_page("design")
        section = next(section for section in control.design_sections if section.key == "shuffle")
        for moment in ("crossing", "switch", "shake", "crossing"):
            control.style_for_select.value = moment
            control._design_moment_changed(moment)
            settle(self.window)
            self.assertEqual(control._shuffle_module.isHidden(), moment != "crossing")
            self.assertEqual(control.shuffle_styles_switch.view.isHiddenOrHasHiddenAncestor(), moment != "crossing")

    def test_flat_cards_scope_and_property_geometry_in_both_appearances(self):
        from tools.onerow_mac_inventory import AppKit

        control = self.control
        destination = os.environ.get("ROWS_RENDER_DIR")
        for appearance in ("dark", "light"):
            control._apply_appearance(appearance)
            for width in (640, 1100):
                self.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                # The Advanced page is gone: its connection sections moved into the task pages.
                for page in ("features", "transfers", "app", "audio", "mobile", "readiness", "design", "crossing"):
                    control._select_page(page)
                    settle(self.window)
                    for section in sections(control, page):
                        if section.view.isHiddenOrHasHiddenAncestor():
                            continue
                        viewport = control.pages[page].contentView().bounds().size.width
                        self.assertLessEqual(section.view.bounds().size.width, viewport + .5,
                                             (page, section.key, width, viewport,
                                              scope_label(section).bounds().size.width if scope_label(section) else 0))
                        self.assertFalse(hasattr(section.row, "mark"))
                        self.assertTrue(getattr(section, "always_open", True))
                        summary_view = getattr(section.row.summary, "view", None)
                        # A grouped panel keeps its summary only as search text and never draws it.
                        if summary_view is not None and not summary_view.isDescendantOf_(section.row.view):
                            summary_view = None
                        if summary_view is not None:
                            self.assertLessEqual(len(section.row.summary.text.split()), 6,
                                                 (page, section.key, section.row.summary.text))
                        label = scope_label(section)
                        if label is not None and not label.isHidden():
                            scope = label.convertRect_toView_(label.bounds(), section.row.view)
                            scope = label.alignmentRectForFrame_(scope)
                            title = section.row.title.view.convertRect_toView_(section.row.title.view.bounds(), section.row.view)
                            title = section.row.title.view.alignmentRectForFrame_(title)
                            same_line = abs((scope.origin.y + scope.size.height / 2)
                                            - (title.origin.y + title.size.height / 2)) <= 2
                            if same_line:
                                self.assertGreaterEqual(scope.origin.x, title.origin.x + title.size.width - .5)
                            else:
                                self.assertFalse(AppKit.NSIntersectsRect(scope, title),
                                                 (page, section.key, width, appearance, title, scope))
                                if summary_view is not None:
                                    summary = summary_view.convertRect_toView_(
                                        summary_view.bounds(), section.row.view)
                                    summary = summary_view.alignmentRectForFrame_(summary)
                                    self.assertFalse(AppKit.NSIntersectsRect(scope, summary),
                                                     (page, section.key, width, appearance, summary, scope))
                            controls = row_scope_controls(section)
                            if controls:
                                for scoped in controls:
                                    rect = scoped.convertRect_toView_(scoped.bounds(), section.row.view)
                                    if same_line:
                                        self.assertLessEqual(scope.origin.x + scope.size.width,
                                                             rect.origin.x + .5)
                                        self.assertAlmostEqual(scope.origin.y + scope.size.height / 2,
                                                               rect.origin.y + rect.size.height / 2,
                                                               delta=2)
                                    else:
                                        self.assertFalse(AppKit.NSIntersectsRect(scope, rect),
                                                         (page, section.key, width, appearance, scope, rect))
                            elif hasattr(section.row, "reading"):
                                reading = section.row.reading.convertRect_toView_(
                                    section.row.reading.bounds(), section.row.view)
                                if same_line:
                                    self.assertAlmostEqual(scope.origin.x + scope.size.width,
                                                           reading.origin.x + reading.size.width, delta=1)
                        toggle = getattr(section.row, "toggle", None)
                        if toggle is not None and not toggle.view.isHiddenOrHasHiddenAncestor():
                            self.assertEqual(toggle.view.layer().borderWidth(), 0)
                            balanced = getattr(section.row, "balanced", False)
                            self.assertEqual(section.row.state_well.isHidden(), not balanced,
                                             (page, section.key, section.row.title.text,
                                              width, appearance, section.row.view.frame()))
                            if balanced:
                                self.assertEqual(tuple(section.row.state_well.bounds().size), (264, 48))
                    for view in walk(control.pages[page]):
                        field = getattr(view, "field_owner", None)
                        if (field is not None and field.caption and not field.stacked
                                and not hasattr(field, "value_pill")):
                            rect = field.control.convertRect_toView_(field.control.bounds(), view)
                            rect = field.control.alignmentRectForFrame_(rect)
                            self.assertAlmostEqual(rect.origin.x + rect.size.width, view.bounds().size.width, delta=1,
                                                   msg=(page, field.caption, appearance, width,
                                                        type(field.control).__name__))
                    if destination:
                        scroll = control.pages[page]
                        scroll.contentView().scrollToPoint_((0, 0))
                        settle(self.window)
                        path = Path(destination)
                        path.mkdir(parents=True, exist_ok=True)
                        (path / f"{page}-{appearance}-{width}.png").write_bytes(opaque_capture(scroll))
                self.assertFalse(self.window.isVisible())


if __name__ == "__main__":
    unittest.main()
