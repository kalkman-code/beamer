import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grouped_settings
from core.row_descriptions import SETTINGS_ROW_HEIGHT
import widgets
import theme
import tokens
from design_offscreen import offscreen_control_window, settle, AppKit
from mac_app.tests.test_settings_layout_acceptance import walk


class GroupedReadiness(unittest.TestCase):
    @staticmethod
    def rendered_ink_left(view, colour):
        image = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), image)
        if colour is None:
            # A borderless link is drawn on nothing, and the system tints its title, so its ink is
            # whatever is opaque.
            hits = [x for x in range(image.pixelsWide()) for y in range(image.pixelsHigh())
                    if image.colorAtX_y_(x, y).alphaComponent() > .5]
            if not hits:
                raise AssertionError("Rendered text ink was not found")
            return min(hits) / (image.pixelsWide() / view.bounds().size.width)
        target = colour.colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
        target_rgb = (target.redComponent(), target.greenComponent(), target.blueComponent())
        hits = []
        for x in range(image.pixelsWide()):
            for y in range(image.pixelsHigh()):
                pixel = image.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
                if max(abs(value - wanted) for value, wanted in zip(
                        (pixel.redComponent(), pixel.greenComponent(), pixel.blueComponent()), target_rgb)) < .08:
                    hits.append(x)
        if not hits:
            raise AssertionError("Rendered text ink was not found")
        return min(hits) / (image.pixelsWide() / view.bounds().size.width)

    @staticmethod
    def rendered_ink_right(view, colour):
        image = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), image)
        target = colour.colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
        target_rgb = (target.redComponent(), target.greenComponent(), target.blueComponent())
        hits = []
        for x in range(image.pixelsWide()):
            for y in range(image.pixelsHigh()):
                pixel = image.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
                if max(abs(value - wanted) for value, wanted in zip(
                        (pixel.redComponent(), pixel.greenComponent(), pixel.blueComponent()), target_rgb)) < .08:
                    hits.append(x)
        if not hits:
            raise AssertionError("Rendered text ink was not found")
        return max(hits) / (image.pixelsWide() / view.bounds().size.width)

    @staticmethod
    def rendered_ink_count(view, colour):
        image = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), image)
        target = colour.colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
        target_rgb = (target.redComponent(), target.greenComponent(), target.blueComponent())
        count = 0
        for x in range(image.pixelsWide()):
            for y in range(image.pixelsHigh()):
                pixel = image.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.deviceRGBColorSpace())
                if max(abs(value - wanted) for value, wanted in zip(
                        (pixel.redComponent(), pixel.greenComponent(), pixel.blueComponent()), target_rgb)) < .08:
                    count += 1
        return count

    def test_readiness_sidebar_label_stays_on_one_line_at_the_minimum_width(self):
        control = self.control
        for width, height, sidebar_width in ((1227, 1333, 176), (640, 540, 176)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.sidebar.arrange(sidebar_width)
            settle(control.window)
            label = control.sidebar.rows["features"][3]
            with self.subTest(width=width):
                self.assertEqual(label.text, "Keys & mouse")
                self.assertLessEqual(label.view.frame().size.height, theme.TYPE["body"] * 1.5)
                self.assertGreaterEqual(label.view.frame().size.width,
                                        label.view.intrinsicContentSize().width - 1)

    def test_readiness_sidebar_label_renders_without_truncation_at_compact_width(self):
        control = self.control
        control._apply_appearance("light")
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        control.windowDidResize_(None)
        settle(control.window)
        _name, row, icon, label, *_ = control.sidebar.rows["features"]
        self.assertTrue(control.sidebar.collapsed)
        self.assertFalse(icon.isHidden())
        self.assertTrue(label.view.isHidden())
        self.assertEqual(row.accessibilityLabel(), label.text)
        control.window.setFrame_display_(((100000, 100000), (680, 540)), False)
        control.windowDidResize_(None)
        settle(control.window)
        reference = widgets.Label(label.text, label.size, label.weight, ink=label.ink,
                                  wrap=False, mono=label.mono, tracking=label.tracking,
                                  upper=label.upper, align=label.align)
        reference.view.setFrameSize_(AppKit.NSMakeSize(label.view.bounds().size.width + 32,
                                                       label.view.bounds().size.height))
        settle(control.window)
        colour = theme.colour("ink_2")
        self.assertGreaterEqual(self.rendered_ink_count(label.view, colour),
                                self.rendered_ink_count(reference.view, colour) * .97,
                                "the complete sidebar label must render at compact width")

    def test_required_status_pill_uses_the_outline_treatment(self):
        required = grouped_settings.StatusPill(widgets.Label("Required", theme.TYPE["small"]))
        granted = grouped_settings.StatusPill(widgets.Label("Granted", theme.TYPE["small"]))
        self.assertEqual(required.variant, "required")
        self.assertEqual(granted.variant, "status")
        self.assertNotEqual(required.view.layer().backgroundColor(), granted.view.layer().backgroundColor())

    def test_status_pill_changes_treatment_when_permission_state_changes(self):
        label = widgets.Label("Required", theme.TYPE["small"])
        pill = grouped_settings.StatusPill(label)
        required_colour = pill.view.layer().backgroundColor()
        label.set(text="Granted")
        settle(self.control.window)
        self.assertEqual(pill.variant, "status")
        self.assertNotEqual(pill.view.layer().backgroundColor(), required_colour)

    def test_permission_pills_keep_intrinsic_width_at_minimum_size(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        control.sidebar.arrange(176)
        settle(control.window)
        for key in ("accessibility", "post_event", "input_monitoring"):
            row = control.readiness_permission_rows[key][0]
            pill = row.status_pill
            self.assertLessEqual(pill.view.frame().size.width,
                                 pill.label.view.intrinsicContentSize().width + 16)

    def test_setup_check_links_align_with_rendered_status_text_at_reference_and_minimum_sizes(self):
        control = self.control
        control._select_page("readiness")
        panel = control.readiness_panels["link"]
        control.state_detail.set("Synthetic status", ink="ink_2")
        for width, height in ((1227, 1333), (640, 540)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            control.sidebar.arrange(176)
            settle(control.window)
            status_left = control.state_detail.view.convertPoint_toView_(
                (self.rendered_ink_left(control.state_detail.view, theme.colour("ink_2")), 0), panel.view).x
            for row in panel.rows[1:]:
                link = row.content_only.arrangedSubviews()[0]
                link_left = link.convertPoint_toView_(
                    (self.rendered_ink_left(link, None), 0), panel.view).x
                with self.subTest(width=width, link=link.title()):
                    self.assertAlmostEqual(link_left, status_left, delta=1.5,
                                           msg=f"ink={link_left:g}, status={status_left:g}, "
                                               f"button={link.frame()}, row={row.view.frame()}, "
                                               f"content={row.content_only.frame()}")

    def test_capture_status_tracks_the_input_capture_reading_column(self):
        control = self.control
        control._select_page("readiness")
        capture = next(row for row in control.readiness_panels["access"].rows
                       if row.title.text == "Input capture")
        control.capture_status.set(
            "Retrying input capture because the display list could not be read; restart Beamer after granting permission.")
        control.window.setFrame_display_(((100000, 100000), (1227, 1333)), False)
        control.sidebar.arrange(176)
        settle(control.window)
        title = capture.title.view.frame()
        note = control.capture_status.view.frame()
        gap = max(0, max(title.origin.y - note.origin.y - note.size.height,
                         note.origin.y - title.origin.y - title.size.height))
        self.assertLessEqual(gap, tokens.GROUPED["subtitle_gap"] + 2)
        self.assertGreater(note.size.width, 560)

    def test_permission_pill_pixels_change_when_the_same_label_changes_state(self):
        label = widgets.Label("Required", theme.TYPE["small"])
        pill = grouped_settings.StatusPill(label)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (120, 36)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        window.setContentView_(pill.view)
        settle(window)
        first = pill.view.bitmapImageRepForCachingDisplayInRect_(pill.view.bounds())
        pill.view.cacheDisplayInRect_toBitmapImageRep_(pill.view.bounds(), first)
        required_pixels = bytes(first.bitmapData())
        label.set("Granted", ink="ink")
        settle(window)
        second = pill.view.bitmapImageRepForCachingDisplayInRect_(pill.view.bounds())
        pill.view.cacheDisplayInRect_toBitmapImageRep_(pill.view.bounds(), second)
        self.assertNotEqual(required_pixels, bytes(second.bitmapData()))
        font = label.view.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSFontAttributeName, 0, None)[0]
        self.assertNotIn("Mono", font.fontName())

    def test_stacked_option_rows_keep_balanced_padding_after_width_round_trips(self):
        control = self.control
        checked = set()
        for width in (490, 1100, 320, 1100):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page in ('app', 'computers'):
                control._select_page(page)
                settle(control.window)
                for view in walk(control.pages[page]):
                    row = getattr(view, 'list_row_owner', None)
                    if (not isinstance(row, grouped_settings.OptionRow) or row.control is None
                            or row.line.orientation() != AppKit.NSUserInterfaceLayoutOrientationVertical
                            or row.view.isHiddenOrHasHiddenAncestor()):
                        continue
                    # Include fine print below the header, and each control's complete layout
                    # footprint. Internal native-control gutters are not the row's padding.
                    children = [item for item in row.line.arrangedSubviews()
                                if not item.isHiddenOrHasHiddenAncestor()]
                    children.extend(item for item in row.body.arrangedSubviews()
                                    if item is not row.line and not item.isHiddenOrHasHiddenAncestor())
                    frames = [item.convertRect_toView_(item.bounds(), row.view) for item in children]
                    low = min(frame.origin.y for frame in frames)
                    high = max(AppKit.NSMaxY(frame) for frame in frames)
                    with self.subTest(width=width, page=page, row=row.title.text):
                        self.assertGreaterEqual(low, 8)
                        self.assertGreaterEqual(row.view.bounds().size.height - high, 8)
                        self.assertAlmostEqual(low, row.view.bounds().size.height - high, delta=1)
                    checked.add(row.title.text)
        self.assertTrue(checked, 'The fixture must exercise an actual stacked OptionRow')

    def test_small_switch_keeps_reading_space_beside_fixed_state_pill(self):
        switch = widgets.Switch('Synthetic setting')
        switch.words.view.setHidden_(True)
        row = grouped_settings.OptionRow('Synthetic setting', switch.view, 'Synthetic explanation')
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (300, 500)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        window.setContentView_(row.view)
        for width in (300, 360, 640):
            with self.subTest(width=width):
                window.setContentSize_((width, 500))
                settle(window)
                self.assertGreaterEqual(row.reading.bounds().size.width, 120)
                rect = row.control.convertRect_toView_(row.control.bounds(), row.view)
                self.assertGreaterEqual(rect.origin.x, -.5)
                self.assertLessEqual(AppKit.NSMaxX(rect), width + .5)

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_adapted_page_titles_keep_the_grouped_size_when_width_changes(self):
        control = self.control
        control.grouped_pages.update(('features', 'app'))
        for width, wide in ((640, False), (900, True)):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            for key in ('readiness', 'features', 'app'):
                with self.subTest(width=width, page=key):
                    control._page_width_states.pop(key, None)
                    control._apply_page_width(key, wide)
                    text = control.page_titles[key].view.attributedStringValue()
                    font = text.attribute_atIndex_effectiveRange_(AppKit.NSFontAttributeName, 0, None)[0]
                    self.assertEqual(font.pointSize(), 24)

    def test_reference_geometry_and_disclosure_events(self):
        control = self.control
        control._select_page('computers')
        self.assertEqual(tuple(control.readiness_panels), ('access', 'link'))
        self.assertEqual(tuple(control.computer_settings_panels), ('groups', 'settings-sharing'))
        disclosure = control.computer_pending_disclosure
        for width in (640, 900, 1800):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            self.assertLessEqual(control.page_bodies['computers'].bounds().size.width, tokens.PAGE_CONTENT_MAX)
            free = control.pages['computers'].documentView().bounds().size.width
            self.assertAlmostEqual(control.page_bodies['computers'].bounds().size.width, min(tokens.PAGE_CONTENT_MAX, free - 56), delta=1)
            title = control.page_titles['computers'].view
            title_edge = title.convertPoint_toView_((0, 0), control.window.contentView()).x
            footer_edge = control.message_label.view.convertPoint_toView_((0, 0), control.window.contentView()).x
            self.assertAlmostEqual(footer_edge, title_edge, delta=1)
            for panel in control.computer_settings_panels.values():
                title = panel.title.view
                rect = title.superview().convertRect_toView_(title.alignmentRectForFrame_(title.frame()), panel.view)
                self.assertAlmostEqual(rect.origin.x, 0, delta=1)
            disclosure.button.view.performClick_(None)
            settle(control.window)
            self.assertTrue(disclosure.is_open)
            disclosure.button.view.performClick_(None)
            settle(control.window)
            self.assertFalse(disclosure.is_open)
        self.assertFalse(control.window.isVisible())
        grouped_settings.register_disclosures(control, 'app', disclosure)
        disclosure.button.view.performClick_(None)
        control._select_page('app')
        self.assertFalse(disclosure.is_open)
        control._select_page('readiness')
        self.assertFalse(disclosure.is_open)

    def test_grouped_page_title_keeps_its_type_after_width_changes(self):
        control = self.control
        for width in (640, 900):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            settle(control.window)
            for key in control.grouped_pages:
                control._select_page(key)
                settle(control.window)
                with self.subTest(width=width, page=key):
                    self.assertEqual(control.page_titles[key].size, tokens.TYPE['page_title'])

    def test_child_labels_and_home_links_have_positive_geometry(self):
        control = self.control
        control._select_page('computers')
        self.assertFalse(control.sharing_more.is_open)
        control.sharing_more.set_open(True)
        settle(control.window)
        well = control.same_table
        self.assertEqual(len(control.same_well.rows), 5)
        for row in control.same_well.rows:
            self.assertEqual(row.title.size, 12.5)
            self.assertEqual(row.description.size, 11.5)
            title = row.title.view
            rect = title.superview().convertRect_toView_(title.alignmentRectForFrame_(title.frame()), well)
            self.assertAlmostEqual(rect.origin.x, 12, delta=1)
            self.assertGreater(rect.size.height, 0)
            link = row.home_link.view
            rect = link.convertRect_toView_(link.bounds(), well)
            self.assertGreaterEqual(rect.origin.y, 12)
            self.assertGreaterEqual(well.bounds().size.height - AppKit.NSMaxY(rect), 12)

    def test_grouped_rows_and_state_pills_match_the_shared_contract(self):
        from grouped_settings import DisclosureRow, OptionRow, _OptionView
        # Overview quick-control rows are compact (32 pt), unlike the 56 pt settings rows.
        from overview_page import QUICK_ROW_HEIGHT as OVERVIEW_ROW_HEIGHT

        control = self.control
        deviations = []
        preview = control.grouped_design_preview
        inline = (preview.shuffle_row, preview.activation_row, preview.landing_row)
        for width in (640, 900, 1100):
            control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
            for page_key in control.grouped_pages:
                page = control.pages[page_key]
                control._select_page(page_key)
                for disclosure in control.grouped_disclosures.get(page_key, ()):
                    if isinstance(disclosure, DisclosureRow):
                        disclosure.set_open(True)
                settle(control.window)
                pending = [page]
                seen = set()
                while pending:
                    view = pending.pop()
                    pending.extend(view.subviews())
                    if not isinstance(view, _OptionView):
                        continue
                    row = getattr(view, "list_row_owner", None)
                    if not isinstance(row, OptionRow) or id(row) in seen:
                        continue
                    seen.add(id(row))
                    if (row.view.isHiddenOrHasHiddenAncestor() or row.view.superview() is None
                            or not row.view.isDescendantOf_(page)):
                        continue
                    row.view.layoutSubtreeIfNeeded()
                    if row.line.superview() is not None:
                        row.line.layoutSubtreeIfNeeded()
                        height = row.view.frame().size.height
                        minimum = OVERVIEW_ROW_HEIGHT if page_key == 'overview' else SETTINGS_ROW_HEIGHT
                        if row in inline:
                            # These three switches share the padding of the Design card.
                            minimum = 42
                        tolerance = 1 if page_key == 'overview' else .5
                        if height < minimum - tolerance:
                            deviations.append(f"{page_key}/{row.title.text or row.view.identifier()} "
                                              f"{type(row).__name__}: header={height:g} at {width}")
                    if row.control is not None:
        # A single control sits bare in its row, not in a box,
                        # at its own height rather than stretched to the 120 pt row floor.
                        if row.control.superview() != row.line:
                            deviations.append(f"{page_key}/{row.title.text} {type(row.control).__name__}: "
                                              f"control wrapped in {type(row.control.superview()).__name__}")
                        # Alignment rects: a label's frame carries a couple of points of drawing outset.
                        control_rect = row.control.superview().convertRect_toView_(
                            row.control.alignmentRectForFrame_(row.control.frame()), row.line)
                        line = row.line.bounds()
                        if (control_rect.origin.x < -.5 or control_rect.origin.y < -.5
                                or AppKit.NSMaxX(control_rect) > line.size.width + .5
                                or AppKit.NSMaxY(control_rect) > line.size.height + .5):
                            deviations.append(f"{page_key}/{row.title.text} {type(row.control).__name__}: "
                                              f"control outside its row at {width}")
                        if control_rect.size.height > 100:
                            deviations.append(f"{page_key}/{row.title.text} {type(row.control).__name__}: "
                                              f"control stretched to {control_rect.size.height:g} at {width}")
                for disclosure in control.grouped_disclosures.get(page_key, ()):
                    if isinstance(disclosure, DisclosureRow):
                        disclosure.set_open(False)
        self.assertFalse(deviations, "Grouped geometry deviations:\n" + "\n".join(deviations))

    def test_status_ink_survives_refresh_and_empty_rows_collapse(self):
        control = self.control
        control._select_page('readiness')
        control.refresh()
        self.assertEqual(control.access_status.ink, 'ink')
        self.assertEqual(control.state_word.ink, 'ink')
        self.assertEqual(control.panel.groups.actions[0].style, 'neutral-primary')
        panel = control.readiness_panels['access']
        control.relaunch_button.view.setHidden_(True)
        panel.refresh()
        row = next(row for row in panel.rows if row.title.text == 'Input capture')
        self.assertTrue(control.relaunch_button.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(row.view.isHidden())

    def test_group_availability_hides_and_restores_summary_and_pending_rows(self):
        import readiness_page
        from test_group_controls import Runtime
        control = self.control
        control._select_page('computers')
        groups = control.panel.groups
        runtime = Runtime()
        groups.runtime = runtime
        for enabled in (True, False, True):
            runtime.data['enabled'] = enabled
            groups.refresh(force=True)
            readiness_page.refresh_computers(control)
            settle(control.window)
            self.assertEqual(control.groups_more.view.isHidden(), not enabled)
            self.assertEqual(groups.summary.view.isHiddenOrHasHiddenAncestor(), not enabled)
            disclosure = control.computer_pending_disclosure
            self.assertEqual(disclosure.button.title, 'Pending group requests')
            self.assertEqual(disclosure.view.isHiddenOrHasHiddenAncestor(), not enabled)
            if enabled:
                disclosure.button.view.performClick_(None)
                settle(control.window)
                self.assertTrue(disclosure.is_open)
                self.assertGreater(groups.pending.bounds().size.height, 0)
                disclosure.button.view.performClick_(None)

    def test_child_well_disables_custom_controls_and_cancels_recorders(self):
        well = grouped_settings.ChildWell()
        ruler = widgets.Ruler(0, 100, (0, 100), step=1)
        segments = widgets.Segmented((('a', 'A'), ('b', 'B')))
        recorder = widgets.KeyRecorder('a')
        jump_recorder = widgets.JumpKeyRecorder('ctrl+alt+h')
        self.addCleanup(recorder.cancel)
        self.addCleanup(jump_recorder.cancel)
        for control in (ruler, segments, recorder, jump_recorder):
            well.add(grouped_settings.OptionRow(content=control.view, child=True))
        recorder._clicked()
        jump_recorder._clicked()
        self.assertIsNotNone(recorder.monitor)
        self.assertIsNotNone(jump_recorder.monitor)
        well.set_enabled(False)
        self.assertFalse(ruler.enabled)
        self.assertFalse(segments.enabled)
        self.assertEqual(well.view.alphaValue(), 0.65)
        self.assertEqual(ruler.view.alphaValue(), 1.0)
        self.assertEqual(segments.view.alphaValue(), 1.0)
        self.assertFalse(recorder.view.enabled)
        self.assertIsNone(recorder.monitor)
        self.assertFalse(jump_recorder.enabled)
        self.assertIsNone(jump_recorder.monitor)

    def test_permissions_section_has_no_highlight_when_granted_and_jump_highlight_fits_and_clears(self):
        from unittest import mock
        from design_offscreen import kvm_bridge_app
        import setup_card

        control = self.control
        control.window.setFrame_display_(((100000, 100000), (900, 1100)), False)
        control.windowDidResize_(None)
        with mock.patch.object(kvm_bridge_app, 'accessibility_granted', return_value=True), \
             mock.patch.object(kvm_bridge_app, 'post_event_granted', return_value=True), \
             mock.patch.object(kvm_bridge_app, 'input_monitoring_granted', return_value=True), \
             mock.patch.object(setup_card, 'screen_recording_granted', return_value=True):
            control._select_page('readiness')
            control._refresh_key = None
            control.refresh()
            settle(control.window)
            panel = control.readiness_panels['access']
            startup = next(row for row in panel.rows if row.title.text == 'Startup').control
            self.assertEqual(control.access_status.text, 'Granted')
            self.assertEqual(control.post_event_status.text, 'Granted')
            self.assertEqual(control.input_status.text, 'Granted')
            self.assertEqual(control.access_button.title,
                             setup_card.permission_title(control.setup_flow.record, 'accessibility'))
            self.assertEqual(control.post_event_button.title, "Request control access…")
            self.assertEqual(control.input_button.title, "Request Input Monitoring access…")
            self.assertTrue(control.access_button.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(control.post_event_button.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(control.input_button.view.isHiddenOrHasHiddenAncestor())
            self.assertIsNone(control.settings_filter.highlighted)
            base_sublayers = len(panel.panel.layer().sublayers() or ())
            self.assertIsNot(control.window.firstResponder(), startup)

            control._select_page('overview')
            settle(control.window)
            control.settings_filter.open_destination('readiness', 'permissions')
            settle(control.window)
            self.assertEqual(control.page, 'readiness')
            self.assertIsNot(control.window.firstResponder(), startup)
            self.assertIsNotNone(control.settings_filter.highlighted)
            target, ring, timer = control.settings_filter.highlighted
            self.assertIs(target, panel.panel)
            self.assertEqual(ring.frame().origin.x, 0.0)
            self.assertEqual(ring.frame().origin.y, 0.0)
            self.assertAlmostEqual(ring.frame().size.width, panel.panel.bounds().size.width, delta=0.5)
            self.assertAlmostEqual(ring.frame().size.height, panel.panel.bounds().size.height, delta=0.5)
            self.assertAlmostEqual(ring.cornerRadius(), tokens.RADIUS['section'], delta=0.5)
            self.assertIsNotNone(timer)
            timer.fire()
            settle(control.window)
            self.assertIsNone(control.settings_filter.highlighted)
            self.assertIsNone(ring.superlayer())
            self.assertEqual(len(panel.panel.layer().sublayers() or ()), base_sublayers)

    def test_startup_link_is_not_first_responder_on_open_fits_its_text_and_shows_rounded_focus_ring(self):
        from unittest import mock
        from design_offscreen import kvm_bridge_app

        control = self.control
        control.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        control.windowDidResize_(None)
        with mock.patch.object(kvm_bridge_app, 'accessibility_granted', return_value=True), \
             mock.patch.object(kvm_bridge_app, 'post_event_granted', return_value=True), \
             mock.patch.object(kvm_bridge_app, 'input_monitoring_granted', return_value=True):
            control._select_page('readiness')
            control._refresh_key = None
            control.refresh()
            settle(control.window)
        panel = control.readiness_panels['access']
        startup_row = next(row for row in panel.rows if row.title.text == 'Startup')
        link = startup_row.control
        self.assertIsNot(control.window.firstResponder(), link)
        self.assertEqual(link.focusRingType(), AppKit.NSFocusRingTypeNone)
        text_size = link.attributedTitle().size()
        self.assertGreaterEqual(link.frame().size.width, text_size.width)
        self.assertGreaterEqual(link.frame().size.height, text_size.height)
        ink_left = self.rendered_ink_left(link, theme.colour('signal'))
        ink_right = self.rendered_ink_right(link, theme.colour('signal'))
        self.assertGreaterEqual(ink_left, 0.0)
        self.assertLessEqual(ink_right, link.bounds().size.width)

        control.window.keyboard_navigation = True
        control.window.makeFirstResponder_(link)
        settle(control.window)
        self.assertIsNotNone(link.ring)
        self.assertFalse(link.ring.isHidden())
        self.assertGreater(link.ring.cornerRadius(), 0.0)
        ring_frame = link.ring.frame()
        self.assertLess(ring_frame.origin.x, ink_left - 4.0)
        self.assertGreater(ring_frame.origin.x + ring_frame.size.width, ink_right + 4.0)
        self.assertGreater(ring_frame.size.height, text_size.height)

        control.window.keyboard_navigation = False
        control.window.refresh_input_focus()
        self.assertTrue(link.ring.isHidden())

    def test_not_paired_row_fits_its_content_and_setup_checks_rows_match(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (900, 1000)), False)
        control.windowDidResize_(None)
        control._select_page('readiness')
        control.state_word.set('Not paired', ink='ink')
        control.state_detail.set('Pair a computer on Computers. Beamer connects automatically.', ink='ink_2')
        control.wifi_hint.view.setHidden_(True)
        settle(control.window)

        access_panel = control.readiness_panels['access']
        link_panel = control.readiness_panels['link']
        status_row = link_panel.rows[0]
        detail = control.state_detail.view
        self.assertLessEqual(detail.frame().size.height, detail.intrinsicContentSize().height + 2.0)
        row_frame = status_row.view.frame()
        body_frame = status_row.body.frame()
        top_pad = row_frame.size.height - (body_frame.origin.y + body_frame.size.height)
        bottom_pad = body_frame.origin.y
        self.assertAlmostEqual(top_pad, tokens.GROUPED['option_padding_mac'], delta=0.5)
        self.assertAlmostEqual(bottom_pad, tokens.GROUPED['option_padding_mac'], delta=0.5)
        self.assertLessEqual(row_frame.size.height, 62.0)

        check_row, review_row = link_panel.rows[1], link_panel.rows[2]
        self.assertAlmostEqual(check_row.view.frame().size.height, review_row.view.frame().size.height, delta=0.5)
        self.assertAlmostEqual(check_row.body.frame().size.height, 28.0, delta=0.5)
        self.assertAlmostEqual(review_row.body.frame().size.height, 28.0, delta=0.5)
        self.assertAlmostEqual(access_panel.panel.frame().size.width, link_panel.panel.frame().size.width, delta=0.5)
        self.assertAlmostEqual(control.setup_card.view.layer().cornerRadius(), tokens.RADIUS['section'], delta=0.5)
