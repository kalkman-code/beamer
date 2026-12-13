"""Regressions for live appearance, desktop presence and readable settings states."""

import copy
import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from core import protocol


class MacLoopRound2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kvm_bridge_app.theme.init_fonts()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)

    @classmethod
    def tearDownClass(cls):
        cls.control.appearance_watch.stop()
        cls.control.window.close()

    def test_detached_design_buttons_follow_live_appearance_in_both_directions(self):
        control = self.control
        for height in (640, 300):
            control.window.setContentSize_((900, height))
            control.windowDidResize_(None)
            for before, after in (("dark", "light"), ("light", "dark")):
                with self.subTest(height=height, before=before, after=after):
                    control._select_page("design")
                    control._apply_appearance(before)
                    settle(control.window)
                    control._select_page("app")
                    control._apply_appearance(after)
                    control._select_page("design")
                    settle(control.window)
                    button = control.saved_designs_button.view
                    self.assertTrue(kvm_bridge_app.Quartz.CGColorEqualToColor(
                        button.layer().backgroundColor(), kvm_bridge_app.theme.cg("well")))
                    pending = [control.design_top_bar, control.design_preview_stage]
                    while pending:
                        view = pending.pop()
                        layer = view.layer()
                        spec = layer.valueForKey_("beamerTint_background") if layer is not None else None
                        if spec:
                            self.assertTrue(kvm_bridge_app.Quartz.CGColorEqualToColor(
                                layer.backgroundColor(), kvm_bridge_app.theme._cg_spec(str(spec))))
                        pending.extend(view.subviews())
                    self.assertFalse(control.window.isVisible())

    def test_cold_saved_designs_open_shows_controls_at_minimum_width(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        window = control.window
        self.addCleanup(window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        window.setFrame_display_(((100000, 100000), (640, 900)), False)
        control.windowDidResize_(None)
        control.settings_store.path = control.settings_store.path.resolve()
        settle(window)
        button = control.saved_designs_button.view
        button.scrollRectToVisible_(button.bounds())
        settle(window)
        self.assertFalse(hasattr(control, '_design_library_sheet'))
        button.accessibilityPerformPress()
        settle(window)
        sheet = control._design_library_sheet
        for view in (sheet.metadata.view, sheet.buttons['Save current'].view):
            self.assertGreater(view.bounds().size.height, 0)
            # NSTextField's frame extends two points past the text on each side.
            content = view.alignmentRectForFrame_(view.bounds()) if view == sheet.metadata.view else view.bounds()
            self.assertGreater(content.size.width, 0)
            self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(view.visibleRect(), -1, -1), content),
                            (content, view.visibleRect()))
        control.settings_store.save.assert_not_called()
        control.settings_store.save_settings.assert_not_called()

    def test_readiness_counts_incoming_and_outgoing_desktops_without_phone_features(self):
        control = self.control
        raw = control.settings_store.current()
        peer = raw["peers"][0]
        peer_id = peer["id"]
        incoming = set()
        server = SimpleNamespace(links=lambda: incoming)
        old_input = control.windows_input
        control.windows_input = SimpleNamespace(server=server)
        try:
            with mock.patch.object(kvm_bridge_app.feature_flags, "PHONE_FEATURES", False):
                for outgoing, inbound, expected in ((False, False, 0), (True, False, 1),
                                                     (False, True, 1), (True, True, 1)):
                    with self.subTest(outgoing=outgoing, inbound=inbound):
                        incoming.clear()
                        if inbound:
                            incoming.add(protocol.read_id(peer_id))
                        with mock.patch.dict(control.controller._peers_up,
                                             {peer_id: SimpleNamespace(live=lambda: outgoing)}, clear=True):
                            self.assertEqual(control._live(peer_id), bool(expected))
                # This fixture's controller has a separate in-memory PeerBook, as a Config-only caller.
                # Patch its reader; editing the settings-store peer cannot change those rows.
                entries = [dict(entry) for entry in control.controller.book.read()]
                for in_use in (False, True):
                    entries[0]["in_use"] = in_use
                    with mock.patch.object(control.controller.book, "read", return_value=entries):
                        control.panel.refresh()
                        self.assertEqual(control.panel.rows()[0].in_use, in_use)
                        self.assertEqual(control.panel.rows()[0].state.key == "not_in_use", not in_use)
        finally:
            control.windows_input = old_input

    def test_flat_headers_keep_readable_summaries_and_retained_states_at_all_sizes(self):
        control = self.control
        before = copy.deepcopy(control.settings_store.current())

        def assert_label_fits(label, row):
            self.assertFalse(label.isHiddenOrHasHiddenAncestor())
            text_bounds = label.cell().drawingRectForBounds_(label.bounds())
            needed = label.attributedStringValue().boundingRectWithSize_options_(
                (text_bounds.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
            if label.cell().wraps():
                self.assertGreaterEqual(label.bounds().size.height + 1, needed.size.height)
            else:
                # Since 46caa3a05 a row caption keeps to one line in the aligned caption column,
                # so it is readable only if the whole line fits, untruncated.
                line = label.attributedStringValue().size()
                self.assertGreaterEqual(text_bounds.size.width + 1, line.width, str(label.stringValue()))
                self.assertGreaterEqual(label.bounds().size.height + 1, line.height, str(label.stringValue()))
            frame = label.convertRect_toView_(label.bounds(), row.view)
            self.assertGreaterEqual(frame.origin.x, -1)
            self.assertLessEqual(frame.origin.x + frame.size.width, row.view.bounds().size.width + 1)

        def text_fields(view):
            found = [view] if isinstance(view, AppKit.NSTextField) else []
            for child in view.subviews():
                found.extend(text_fields(child))
            return found

        # Grouped pages show each setting's state in its own control, so the rows that held the
        # retained states are measured in place of the old header summary and state pill.
        for width in (640, 900, 1728):
            control.window.setContentSize_((width, 640))
            control.windowDidResize_(None)
            for page, key in (("transfers", "receiving"), ("app", "login")):
                with self.subTest(width=width, page=page, key=key):
                    control._select_page(page)
                    settle(control.window)
                    section = next(item for item in control.page_sections[page] if item.key == key)
                    self.assertFalse(section.view.isHiddenOrHasHiddenAncestor())
                    self.assertIsNone(getattr(section.row, "state", None))
                    title = section.panel.title.view
                    self.assertTrue(section.panel.title.text)
                    self.assertFalse(title.isHiddenOrHasHiddenAncestor())
                    self.assertGreaterEqual(title.bounds().size.width + 1,
                                            title.attributedStringValue().size().width)
                    measured = 0
                    for row in section.panel.rows:
                        if not getattr(row, "title", None) or not row.title.text or row.view.isHiddenOrHasHiddenAncestor():
                            continue
                        measured += 1
                        for label in (row.title, row.description):
                            if label.text:
                                assert_label_fits(label.view, row)
                        self.assertFalse(row.view.hasAmbiguousLayout())
                    self.assertGreater(measured + len(text_fields(section.content)), 0)
                    # Rows made of a bare content block carry their words in static wrapping labels.
                    for label in text_fields(section.content):
                        if (label.isEditable() or label.isHiddenOrHasHiddenAncestor()
                                or not str(label.stringValue()).strip() or not label.cell().wraps()):
                            continue
                        bounds = label.cell().drawingRectForBounds_(label.bounds())
                        needed = label.attributedStringValue().boundingRectWithSize_options_(
                            (bounds.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                        self.assertGreaterEqual(label.bounds().size.height + 1, needed.size.height,
                                                str(label.stringValue()))
                        frame = label.convertRect_toView_(label.bounds(), section.content)
                        self.assertGreaterEqual(frame.origin.x, -1)
                        self.assertLessEqual(frame.origin.x + frame.size.width,
                                             section.content.bounds().size.width + 1)
                    if page == 'app':
                        for name in ('Start Beamer when you log in', 'Show in Dock', 'Show in menu bar'):
                            property_row = control.app_setting_rows[name]
                            self.assertFalse(property_row.view.isHiddenOrHasHiddenAncestor())
                            for label in (property_row.words.view, property_row.help.view):
                                assert_label_fits(label, property_row)
                    self.assertEqual(control.window.contentView().bounds().size.width, width)
        self.assertEqual(control.settings_store.current(), before)

    def test_always_open_sections_hide_redundant_summary_pills_at_all_widths(self):
        control = self.control
        before = copy.deepcopy(control.settings_store.current())
        for width in (640, 900, 1728):
            control.window.setContentSize_((width, 640))
            control.windowDidResize_(None)
            for page, sections in (("app", control.page_sections["app"]),
                                   ("design", control.design_sections)):
                with self.subTest(width=width, page=page):
                    control._select_page(page)
                    settle(control.window)
                    visible_rows = [section for section in sections
                                    if not section.view.isHiddenOrHasHiddenAncestor()]
                    self.assertTrue(visible_rows)
                    for section in visible_rows:
                        row = section.row
                        title = row.title
                        with self.subTest(title=title.text):
                            self.assertFalse(section.content.isHiddenOrHasHiddenAncestor())
                            # A Grouped section is always open and carries no summary or state pill.
                            self.assertIsNone(getattr(row, "state", None))
                            self.assertIsNone(getattr(row, "state_well", None))
                            self.assertEqual(title.view.accessibilityRole(), "AXHeading")
                            self.assertGreaterEqual(title.view.bounds().size.width + 1,
                                                    title.view.attributedStringValue().size().width)
                            self.assertFalse(section.view.hasAmbiguousLayout())
                    self.assertEqual(control.window.contentView().bounds().size.width, width)
