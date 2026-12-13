import gc
import sys
import unittest
import weakref
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import objc

AppKit.NSApplication.sharedApplication()

import theme
import widgets


class WidthTests(unittest.TestCase):
    def test_balancing_the_tree_also_balances_existing_field_rows(self):
        stack = widgets.stack()
        row = widgets._ResponsiveView.alloc().init()
        row.field_owner = mock.Mock(use_balanced_row=True)
        stack.addArrangedSubview_(row)

        widgets.balance_list_rows(stack)

        row.field_owner.set_balanced.assert_called_once_with()

    def test_balancing_plain_stack_contents_does_not_scan_parent_constraints(self):
        class CountingStack(AppKit.NSStackView):
            constraint_reads = 0

            def constraints(self):
                self.constraint_reads += 1
                return objc.super(CountingStack, self).constraints()

        stack = CountingStack.alloc().init()
        stack.setIdentifier_('balanced-setting-list')
        labels = [widgets.label('A setting description'), widgets.label('Another description')]
        for label in labels:
            widgets.add(stack, label)
        stack.constraint_reads = 0

        widgets.balance_list_rows(stack)

        self.assertEqual(stack.constraint_reads, 0)
        self.assertEqual(list(stack.arrangedSubviews()), labels)

    def test_balancing_native_views_does_not_search_for_python_metadata_as_selectors(self):
        import builtins
        parent = widgets.stack()
        view = AppKit.NSView.alloc().init()
        metadata_keys = {'choice_popup', 'owner', 'callback'}

        def checked_getattr(obj, key, *default):
            if obj is view and key in metadata_keys:
                self.fail('Python metadata searched through Objective-C: ' + key)
            return builtins.getattr(obj, key, *default)

        with mock.patch.object(widgets, 'getattr', checked_getattr, create=True):
            self.assertIs(widgets.balanced_setting_view(parent, view), view)

    def test_balanced_ancestor_keeps_native_stacks_transparent_and_row_boundaries(self):
        root = AppKit.NSStackView.alloc().init()
        root.setIdentifier_("balanced-setting-list")
        boundary = widgets._ResponsiveView.alloc().init()
        native = AppKit.NSView.alloc().init()
        root.addSubview_(boundary)
        boundary.addSubview_(native)
        self.assertTrue(widgets.balanced_list_parent(native))
        for key in ("property_owner", "field_owner", "list_row_owner", "row_ref"):
            with self.subTest(owner=key):
                setattr(boundary, key, object())
                self.assertFalse(widgets.balanced_list_parent(native))
                setattr(boundary, key, None)
                self.assertTrue(widgets.balanced_list_parent(native))

    def test_action_buttons_keep_their_natural_width_inside_a_wide_stack(self):
        host = widgets.stack(spacing=8)
        host.setFrame_(((0, 0), (640, 160)))
        compact = widgets.Button("Ordinary compact action", None, None)
        title = widgets.Button("A complete full-width disclosure title", None, None, full_width=True)
        widgets.add(host, compact.view)
        widgets.add(host, title.view)
        host.layoutSubtreeIfNeeded()
        for button in (compact, title):
            with self.subTest(title=button.title):
                self.assertLessEqual(button.view.bounds().size.width, button.width.constant() + 1)
                self.assertIsNotNone(widgets._width_cap(button.view))
                rectangle = button.view.cell().titleRectForBounds_(button.view.bounds())
                glyph = button.view.attributedTitle().boundingRectWithSize_options_(
                    (rectangle.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                self.assertLessEqual(glyph.size.width, rectangle.size.width + 1)
                self.assertLessEqual(glyph.size.height, rectangle.size.height + 1)

    def test_responsive_actions_follow_the_viewport_and_hidden_controls(self):
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (700, 300)))
        document = AppKit.NSView.alloc().initWithFrame_(((0, 0), (900, 300)))
        scroll.setDocumentView_(document)
        row = widgets._autolayout(widgets.ResponsiveRow.alloc().init())
        row.setSpacing_(8)
        row.setDetachesHiddenViews_(True)
        document.addSubview_(row)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.leadingAnchor().constraintEqualToAnchor_(document.leadingAnchor()),
            row.topAnchor().constraintEqualToAnchor_(document.topAnchor()),
            row.widthAnchor().constraintEqualToConstant_(600),
        ])
        buttons = [widgets.action_button(title, lambda: None).view
                   for title in ('First action', 'Second action', 'Third action')]
        for button in buttons:
            button.widthAnchor().constraintEqualToConstant_(120).setActive_(True)
            row.addArrangedSubview_(button)
        horizontal = AppKit.NSUserInterfaceLayoutOrientationHorizontal
        vertical = AppKit.NSUserInterfaceLayoutOrientationVertical
        for width, hidden, expected in ((700, False, horizontal), (300, False, vertical),
                                         (300, True, horizontal), (300, False, vertical),
                                         (700, False, horizontal)):
            with self.subTest(width=width, hidden=hidden):
                buttons[-1].setHidden_(hidden)
                scroll.setFrameSize_((width, 300))
                scroll.tile()
                document.layoutSubtreeIfNeeded()
                self.assertEqual(row.bounds().size.width, 600)
                self.assertEqual(row.orientation(), expected)
                visible = [button for button in buttons if not button.isHidden()]
                for index, button in enumerate(visible):
                    self.assertGreaterEqual(AppKit.NSMinX(button.frame()), -1)
                    self.assertLessEqual(AppKit.NSMaxX(button.frame()),
                                         scroll.contentView().bounds().size.width + 1)
                    for other in visible[index + 1:]:
                        self.assertFalse(AppKit.NSIntersectsRect(button.frame(), other.frame()))

    def test_pairing_editor_restores_native_selection_attributes_without_focus(self):
        boxes = widgets.CodeBoxes(1, lambda: None)
        control = boxes.fields[0]
        editor = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (48, 48)))
        editor.setFieldEditor_(True)
        control.cell().setUpFieldEditorAttributes_(editor)
        original = control.pair_selected_attributes.copy()
        self.assertEqual(editor.selectedTextAttributes()[AppKit.NSForegroundColorAttributeName],
                         AppKit.NSColor.clearColor())
        boxes.end_editing(control)
        self.assertEqual(dict(editor.selectedTextAttributes()), original)
        self.assertIsNone(control.pair_editor)

    def test_capped_note_reparenting_does_not_accumulate_width_constraints(self):
        import objc
        hosts = [widgets.stack(), widgets.stack()]
        note = widgets.note('No transfers yet')
        widgets.add(hosts[0], note.view)
        before = len(note.view.constraints())
        for index in range(50):
            with objc.autorelease_pool():
                parent = note.view.superview()
                parent.removeArrangedSubview_(note.view)
                note.view.removeFromSuperview()
                widgets.add(hosts[index % 2], note.view)
        self.assertLessEqual(len(note.view.constraints()), before)

    def test_long_native_menu_titles_do_not_expand_the_settings_column(self):
        title = 'Shell window: ' + 'A long document title ' * 30
        choice = widgets.MenuChoice([('window', title), ('local', 'Keep pointer here')], label='Shell window')
        host = widgets.stack()
        widgets.add(host, choice.view)
        host.widthAnchor().constraintEqualToConstant_(300).setActive_(True)
        host.layoutSubtreeIfNeeded()
        self.assertLessEqual(choice.view.frame().size.width, 300)
        self.assertLessEqual(choice.view.preferred_width.constant(), 320)
        self.assertLessEqual(choice.view.minimum_width.constant(), 160)
        self.assertEqual(choice.popup.titleOfSelectedItem(), title)
        self.assertEqual(choice.popup.toolTip(), title)
        self.assertEqual(choice.popup.itemAtIndex_(0).toolTip(), title)
        self.assertEqual(choice.popup.accessibilityLabel(), 'Shell window')
        self.assertEqual(choice.popup.accessibilityValue(), title)
        self.assertEqual(choice.popup.cell().lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
        choice.popup.selectItemAtIndex_(1)
        self.assertEqual(choice.popup.accessibilityValue(), 'Keep pointer here')
        choice.popup.selectItemAtIndex_(0)
        self.assertEqual(choice.popup.accessibilityValue(), title)

    def test_disabled_native_menu_value_keeps_disabled_ink(self):
        # A disabled popup's value reads in the shared disabled ink (ink_3), as Windows'
        # disabled controls do; the custom cell draws it undimmed so it stays legible.
        choice = widgets.MenuChoice([("none", "No supported device connected")])
        choice.popup.setEnabled_(False)
        foreground = choice.popup.attributedTitle().attribute_atIndex_effectiveRange_(
            AppKit.NSForegroundColorAttributeName, 0, None)[0]
        self.assertTrue(foreground.isEqual_(theme.colour("ink_3")))
        choice.popup.setEnabled_(True)
        self.assertIsNone(choice.popup.selectedItem().attributedTitle())

    def test_native_menu_rows_use_the_minimum_width_when_the_preference_cannot_fit(self):
        choice = widgets.MenuChoice([('window', 'A much longer native window title ' * 20)])
        row = widgets.FieldRow('Action', choice.view)
        host = widgets.box()
        host.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
            row.view.widthAnchor().constraintEqualToAnchor_(host.widthAnchor()),
        ])
        for width in (487, 300, 487):
            host.setFrame_(((0, 0), (width, 500)))
            host.layoutSubtreeIfNeeded()
            row.arrange(width)
            host.layoutSubtreeIfNeeded()
            self.assertEqual(row.stacked, width < widgets.FIELD_ROW_STACK_BELOW)
            label_width = row.words.view.alignmentRectForFrame_(row.words.view.frame()).size.width
            # A short caption keeps the shared caption column (its own width, at least the
            # minimum, at most label_max), so the control column still lines up across rows.
            caption_width = row.words.view.intrinsicContentSize().width + 2
            expected = min(row.label_max, max(widgets.SETTINGS_CAPTION_MINIMUM, caption_width))
            self.assertEqual(label_width, width if row.stacked else expected)
            self.assertLessEqual(AppKit.NSMaxX(choice.view.frame()), width)

    def test_long_field_captions_keep_all_lines_when_the_row_reflows(self):
        caption = 'Keyboard routing for the workstation with a much longer display name'
        control = widgets.MenuChoice([('local', 'This computer')], width=120)
        row = widgets.FieldRow(caption, control.view)
        host = widgets.box()
        host.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
            row.view.widthAnchor().constraintEqualToAnchor_(host.widthAnchor()),
        ])
        for width in (640, 300, 900):
            host.setFrame_(((0, 0), (width, 500)))
            host.layoutSubtreeIfNeeded()
            row.arrange(width)
            host.layoutSubtreeIfNeeded()
            with self.subTest(width=width):
                label = row.words.view
                ink = label.attributedStringValue().boundingRectWithSize_options_(
                    (label.bounds().size.width - 4, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                self.assertEqual(label.stringValue(), caption)
                self.assertGreaterEqual(label.bounds().size.height + 1, ink.size.height)
                self.assertLessEqual(AppKit.NSMaxX(control.view.frame()), width + 1)
                self.assertEqual(row.stacked, width < widgets.FIELD_ROW_STACK_BELOW)

    def test_accessibility_press_reports_whether_the_control_can_act(self):
        calls = []
        view = widgets.pressable(lambda: calls.append("pressed"))
        view.enabled = False
        self.assertFalse(view.accessibilityPerformPress())
        self.assertEqual(calls, [])
        view.enabled = True
        self.assertTrue(view.accessibilityPerformPress())
        self.assertEqual(calls, ["pressed"])
        view.callback = None
        self.assertFalse(view.accessibilityPerformPress())
        self.assertEqual(calls, ["pressed"])

    def test_action_survives_when_only_the_native_button_is_retained(self):
        import objc

        calls = []
        with objc.autorelease_pool():
            button = widgets.action_button("Send input", lambda: calls.append("sent"))
            view = button.view
            target = objc.WeakRef(button.target)
            del button
        gc.collect()
        with objc.autorelease_pool():
            self.assertIsNotNone(target())
            self.assertTrue(view.sendAction_to_(view.action(), view.target()))
        self.assertEqual(calls, ["sent"])
        with objc.autorelease_pool():
            del view
        gc.collect()
        with objc.autorelease_pool():
            self.assertIsNone(target())

    def test_zero_width_layout_does_not_turn_segment_labels_into_vertical_text(self):
        choice = widgets.Segmented([("named", "Colour packs"), ("custom", "Custom colour")])
        widths = [label.view.preferredMaxLayoutWidth() for _, _, label in choice.cells]
        choice.arrange(0)
        self.assertEqual([label.view.preferredMaxLayoutWidth() for _, _, label in choice.cells], widths)

    def test_segment_labels_keep_every_line_inside_their_cells(self):
        choice = widgets.Segmented([("both", "Keyboard and mouse"),
                                    ("keyboard", "Keyboard only"), ("mouse", "Mouse only")])
        choice.set_cap(360)
        choice.value = "both"
        host = widgets.box()
        host.setFrame_(((0, 0), (360, 400)))
        host.addSubview_(choice.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            choice.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            choice.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
            choice.view.widthAnchor().constraintLessThanOrEqualToAnchor_(host.widthAnchor()),
        ])
        for width in (360, 110, 360):
            choice.set_available_width(width)
            host.setFrameSize_((width, 400))
            host.layoutSubtreeIfNeeded()
            for _value, cell, words in choice.cells:
                with self.subTest(width=width, text=words.text):
                    ink = words.view.attributedStringValue().boundingRectWithSize_options_(
                        (words.view.bounds().size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    self.assertGreater(words.view.bounds().size.width, 0)
                    self.assertGreaterEqual(words.view.bounds().size.height + 1, ink.size.height)
                    self.assertGreaterEqual(cell.bounds().size.height + 1, ink.size.height + 12)

    def test_idle_design_lock_does_not_redraw_unchanged_choices(self):
        import objc

        for choice in (widgets.ChoiceTiles([("one", "One", "Detail", widgets.box())]),
                       widgets.Swatches([("one", "One", ["#112233", "#445566"])])):
            choice.value = "one"
            with mock.patch.object(choice.ring, "show", wraps=choice.ring.show) as show:
                for _ in range(500):
                    with objc.autorelease_pool():
                        choice.set_enabled(True)
                self.assertEqual(show.call_count, 0)
                choice.set_enabled(False)
                self.assertEqual(show.call_count, 1)
                choice.set_enabled(False)
                self.assertEqual(show.call_count, 1)
                choice.set_enabled(True)
                self.assertEqual(show.call_count, 2)

    def test_menu_choices_update_without_replacing_the_popup(self):
        choice = widgets.MenuChoice([("", "None"), ("peer", "Peer")])
        popup = choice.popup
        item = choice.items[1][1]
        choice.value = "peer"
        choice.set_choices([("", "None"), ("peer", "Peer")])
        self.assertEqual(choice.items[1][1], item)
        choice.set_choices([("", "None"), ("peer", "Renamed"), ("other", "Other")])
        self.assertIs(choice.popup, popup)
        self.assertEqual(choice.value, "peer")
        self.assertEqual(choice.popup.titleOfSelectedItem(), "Renamed")
        choice.set_choices([("", "None")])
        self.assertEqual(choice.value, "")

    def test_replaced_menu_choices_release_their_native_targets(self):
        import objc

        host = widgets.stack()
        owners = []
        for _ in range(500):
            with objc.autorelease_pool():
                for view in host.arrangedSubviews():
                    host.removeArrangedSubview_(view)
                    view.removeFromSuperview()
                choice = widgets.MenuChoice([("", "None"), ("peer", "Peer")])
                owners.append(weakref.ref(choice))
                widgets.add(host, choice.view, full_width=False)
        gc.collect()
        self.assertEqual(sum(owner() is not None for owner in owners), 1)

    def test_menu_choice_action_still_reaches_its_live_owner(self):
        calls = []
        choice = widgets.MenuChoice([("", "None"), ("peer", "Peer")], calls.append)
        choice.value = "peer"
        choice.target.fire_(choice.popup)
        self.assertEqual(calls, ["peer"])
        target = choice.target
        owner = weakref.ref(choice)
        del choice
        gc.collect()
        self.assertIsNone(owner())
        target.fire_(None)
        self.assertEqual(calls, ["peer"])

    def test_figure_renders_its_unit_once(self):
        figure = widgets.Figure('120', theme.TYPE['numeral'], 'px')
        self.assertEqual(figure.view.attributedStringValue().string(), '120 px')
        self.assertEqual(figure.view.accessibilityLabel(), '120 px')

    def test_row_figure_uses_body_type(self):
        figure = widgets.Figure('120', theme.TYPE['numeral_row'], 'px', mono=False)
        font = figure.view.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSFontAttributeName, 0, None
        )[0]
        self.assertEqual(font.pointSize(), theme.TYPE['body'])
        self.assertNotIn('Mono', font.fontName())

    def test_authored_us_text_reaches_rendered_text_and_accessibility(self):
        from core import i18n, locale

        with mock.patch.object(locale, "is_us_region", return_value=True):
            label = widgets.Label(i18n.tr("Colourful behaviour"))
            button = widgets.Button(i18n.tr("Minimise"), None, None)

        self.assertEqual(label.view.stringValue(), "Colorful behavior")
        self.assertEqual(label.view.accessibilityLabel(), "Colorful behavior")
        self.assertEqual(label.text, "Colorful behavior")
        self.assertEqual(button.view.title(), "Minimize")
        self.assertEqual(button.title, "Minimize")

    def test_us_region_preserves_direct_and_interpolated_user_data(self):
        from core import i18n, locale

        with mock.patch.object(locale, "is_us_region", return_value=True):
            for value in ("Colourful", "Favourite centre", "colour.example"):
                with self.subTest(value=value):
                    label = widgets.Label(value)
                    self.assertEqual(label.view.stringValue(), value)
                    self.assertEqual(label.view.accessibilityLabel(), value)
                    label.set(i18n.tr("Favourite: {name}").format(name=value))
                    self.assertEqual(label.view.stringValue(), "Favorite: " + value)

    def test_nonwrapping_label_updates_full_text_metadata(self):
        label = widgets.Label("Short name")
        full_name = "A very long workstation name with translated length"
        label.view.setFrameSize_((100, 20))

        label.set(full_name)

        paragraph = label.view.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        visible_width = label.view.cell().drawingRectForBounds_(label.view.bounds()).size.width
        self.assertGreater(label.view.attributedStringValue().size().width, visible_width)
        self.assertEqual(paragraph.lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
        self.assertEqual(label.view.toolTip(), full_name)
        self.assertEqual(label.view.accessibilityLabel(), full_name)

    def test_nonwrapping_label_update_preserves_explicit_tooltip(self):
        label = widgets.Label("Short name")
        label.view.setToolTip_("Use this explanatory tooltip")

        label.set("A longer machine name")

        self.assertEqual(label.view.toolTip(), "Use this explanatory tooltip")

    def test_nonwrapping_figure_update_keeps_full_text_metadata_when_elided(self):
        figure = widgets.Figure("Short", theme.TYPE["readout"])
        full_name = "A very long workstation name with translated length"
        figure.view.setFrameSize_((100, 30))

        figure.set(full_name)

        paragraph = figure.view.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        visible_width = figure.view.cell().drawingRectForBounds_(figure.view.bounds()).size.width
        self.assertGreater(figure.view.attributedStringValue().size().width, visible_width)
        self.assertEqual(paragraph.lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
        self.assertEqual(figure.view.toolTip(), full_name)
        self.assertEqual(figure.view.accessibilityLabel(), full_name)

    def test_ring_overlay_does_not_retain_its_owner(self):
        host = widgets.box()
        ring = widgets.Ring(host, 4)
        overlay = ring.overlay
        owner = weakref.ref(ring)
        del ring
        gc.collect()
        self.assertIsNone(owner())
        overlay.ringPositionChanged_(None)

    def test_reading_note_stays_capped_inside_a_wider_stack(self):
        parent = widgets.stack()
        note = widgets.note("A note that can wrap.")

        widgets.add(parent, note.view)

        constraints = list(note.view.constraints())
        cap = next(c for c in constraints if c.firstAttribute() == AppKit.NSLayoutAttributeWidth
                   and c.relation() == AppKit.NSLayoutRelationLessThanOrEqual)
        reach = next(c for c in parent.constraints() if c.firstItem() == note.view
                     and c.secondItem() == parent and c.firstAttribute() == AppKit.NSLayoutAttributeWidth)
        fill_to_cap = next(c for c in note.view.constraints() if c.firstItem() == note.view
                           and c.secondItem() is None and c.firstAttribute() == AppKit.NSLayoutAttributeWidth
                           and c.relation() == AppKit.NSLayoutRelationEqual)
        self.assertEqual(cap.constant(), theme.READING_WIDTH)
        self.assertEqual(reach.relation(), AppKit.NSLayoutRelationLessThanOrEqual)
        self.assertEqual(fill_to_cap.priority(), 255)

    def test_segmented_never_reserves_more_columns_than_it_has_choices(self):
        choice = widgets.Segmented([("default", "All crossings"), ("shortcut", "Shortcut")], columns=3)

        self.assertEqual(choice.columns, 2)
        self.assertEqual(len(choice.cells), 2)

    def test_menu_choice_names_itself_only_when_given_a_label(self):
        unnamed = widgets.MenuChoice([("a", "A")])
        named = widgets.MenuChoice([("a", "A")], label="Match design with")

        self.assertNotEqual(unnamed.popup.accessibilityLabel(), "Match design with")
        self.assertEqual(named.popup.accessibilityLabel(), "Match design with")

    def test_choice_button_row_keeps_sibling_buttons_equal_sized_and_single_line(self):
        import math

        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 720, 260),
            AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        try:
            buttons = [
                widgets.action_button("IP", lambda: None, style="primary"),
                widgets.action_button("Código de emparejamiento o QR", lambda: None),
                widgets.action_button("Pair nearby", lambda: None),
            ]
            row = widgets.choice_button_row(buttons, spacing=8)
            content = window.contentView()
            content.addSubview_(row)
            width_constraint = row.widthAnchor().constraintEqualToConstant_(680)
            AppKit.NSLayoutConstraint.activateConstraints_([
                row.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 20),
                row.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 20),
                width_constraint,
            ])
            content.layoutSubtreeIfNeeded()

            expected_min = max(button.single_line_width() for button in buttons)
            widths = [button.view.frame().size.width for button in buttons]
            heights = [button.view.frame().size.height for button in buttons]
            self.assertEqual(row.orientation(), AppKit.NSUserInterfaceLayoutOrientationHorizontal)
            self.assertLess(max(widths) - min(widths), 1, widths)
            self.assertLess(max(heights) - min(heights), 1, heights)
            self.assertGreaterEqual(min(widths), expected_min)
            for button in buttons:
                title = button.view.attributedTitle()
                self.assertTrue(button.view.cell().usesSingleLineMode())
                self.assertFalse(button.view.cell().wraps())
                wrapped = title.boundingRectWithSize_options_(
                    (max(1, button.view.frame().size.width - 24), 10000),
                    AppKit.NSStringDrawingUsesLineFragmentOrigin,
                )
                self.assertLessEqual(math.ceil(wrapped.size.height), math.ceil(title.size().height) + 1)

            # Restyling a sibling must preserve the shared equal width and height.
            buttons[0].set_style("plain")
            buttons[1].set_enabled(False)
            content.layoutSubtreeIfNeeded()
            restyle_widths = [button.view.frame().size.width for button in buttons]
            restyle_heights = [button.view.frame().size.height for button in buttons]
            self.assertLess(max(restyle_widths) - min(restyle_widths), 1, restyle_widths)
            self.assertLess(max(restyle_heights) - min(restyle_heights), 1, restyle_heights)
            self.assertGreaterEqual(min(restyle_widths), expected_min)

            # A narrow container stacks the row without shrinking or wrapping any choice.
            width_constraint.setConstant_(320)
            content.layoutSubtreeIfNeeded()
            self.assertEqual(row.orientation(), AppKit.NSUserInterfaceLayoutOrientationVertical)
            narrow_widths = [button.view.frame().size.width for button in buttons]
            narrow_heights = [button.view.frame().size.height for button in buttons]
            self.assertLess(max(narrow_widths) - min(narrow_widths), 1, narrow_widths)
            self.assertLess(max(narrow_heights) - min(narrow_heights), 1, narrow_heights)
            self.assertGreaterEqual(min(narrow_widths), expected_min)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
