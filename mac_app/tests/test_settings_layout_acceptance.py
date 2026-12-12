"""The Settings ledger layout, exercised without ordering a window."""
import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from core.tests.phone_features import phone_features

widgets = kvm_bridge_app.widgets
theme = kvm_bridge_app.theme
WIDTHS = (640, 720, 900, 1100, 1440, 1920)


def walk(view):
    yield view
    if isinstance(view, (AppKit.NSTextField, AppKit.NSButton)):
        return
    # The colour strip deliberately clips a horizontal catalogue; its viewport must fit the page.
    if isinstance(view, AppKit.NSScrollView) and view.identifier() == "colour-swatches":
        return
    for child in view.subviews():
        if not child.isHidden():
            yield from walk(child)


def frame_in(view, parent):
    rect = (view.alignmentRectForFrame_(view.bounds())
            if isinstance(view, (AppKit.NSTextField, AppKit.NSSlider)) else view.bounds())
    return view.convertRect_toView_(rect, parent)


def clipping_content(view, body):
    parent = view.superview()
    while parent is not None and parent is not body:
        if isinstance(parent, AppKit.NSClipView):
            document = parent.documentView()
            if document is not None and (view is document or view.isDescendantOf_(document)):
                return document
        parent = parent.superview()
    return body


def open_design_sections(control):
    for section in control.design_sections:
        if section.content.isHidden():
            section.toggle()


class SettingsLayoutAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        kvm_bridge_app.theme.init_fonts()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)

    def assert_native_label_fits(self, label, context):
        available = label.cell().drawingRectForBounds_(label.bounds()).size.width
        measured = label.attributedStringValue().boundingRectWithSize_options_(
            (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
        if str(label.stringValue()):
            self.assertGreater(available, 0, context)
            self.assertGreater(label.bounds().size.height, 0, context)
        self.assertGreaterEqual(label.bounds().size.height + 1, measured.size.height, context)
        self.assertLessEqual(measured.size.width, available + 1, context)

    def assert_balanced_field_fits(self, field):
        header = getattr(field, "value_header", field.view)
        if header.isHiddenOrHasHiddenAncestor():
            body = field.option_body
            self.assertFalse(body.isHiddenOrHasHiddenAncestor(), field.caption)
            self.assertFalse(field.control.isHiddenOrHasHiddenAncestor(), field.caption)
            body_rect = frame_in(body, field.view)
            self.assertGreaterEqual(body_rect.origin.x, -.5, field.caption)
            self.assertGreaterEqual(body_rect.origin.y, -.5, field.caption)
            self.assertLessEqual(AppKit.NSMaxX(body_rect), field.view.bounds().size.width + .5, field.caption)
            self.assertLessEqual(AppKit.NSMaxY(body_rect), field.view.bounds().size.height + .5, field.caption)
            editor = frame_in(field.control, body)
            intrinsic = field.control.intrinsicContentSize()
            self.assertGreater(editor.size.width, 0, field.caption)
            self.assertGreater(editor.size.height, 0, field.caption)
            self.assertGreaterEqual(editor.size.width + .5, max(0, intrinsic.width), field.caption)
            self.assertGreaterEqual(editor.size.height + .5, max(0, intrinsic.height), field.caption)
            self.assertGreaterEqual(editor.origin.x, -.5, field.caption)
            self.assertGreaterEqual(editor.origin.y, -.5, field.caption)
            self.assertLessEqual(AppKit.NSMaxX(editor), body.bounds().size.width + .5, field.caption)
            self.assertLessEqual(AppKit.NSMaxY(editor), body.bounds().size.height + .5, field.caption)
            return
        pill = frame_in(field.value_pill, header)
        minimum = 24 if field.summary_editor is not None else widgets.SETTINGS_ROW_HEIGHT
        self.assertGreaterEqual(header.bounds().size.height, minimum - .5, field.caption)
        self.assertGreater(pill.size.width, 0, field.caption)
        self.assertGreater(pill.size.height, 0, field.caption)
        for child in field.value_pill.subviews():
            if child.isHidden():
                continue
            intrinsic = child.intrinsicContentSize()
            self.assertGreaterEqual(child.bounds().size.width + .5, max(0, intrinsic.width), field.caption)
            self.assertGreaterEqual(child.bounds().size.height + .5, max(0, intrinsic.height), field.caption)
            content = frame_in(child, field.value_pill)
            self.assertGreaterEqual(content.origin.x, -.5, field.caption)
            self.assertGreaterEqual(content.origin.y, -.5, field.caption)
            self.assertLessEqual(AppKit.NSMaxX(content), pill.size.width + .5, field.caption)
            self.assertLessEqual(AppKit.NSMaxY(content), pill.size.height + .5, field.caption)
        self.assertGreaterEqual(pill.origin.x, -.5, field.caption)
        self.assertLessEqual(AppKit.NSMaxX(pill), header.bounds().size.width + .5, field.caption)
        self.assertGreaterEqual(pill.origin.y, -.5, field.caption)
        self.assertLessEqual(AppKit.NSMaxY(pill), header.bounds().size.height + .5, field.caption)
        label = field.words.view
        if not label.isHiddenOrHasHiddenAncestor():
            self.assert_native_label_fits(label, field.caption)
            words = frame_in(label, header)
            self.assertGreaterEqual(words.origin.x, -.5, field.caption)
            self.assertLessEqual(AppKit.NSMaxX(words), header.bounds().size.width + .5, field.caption)
            self.assertGreaterEqual(words.origin.y, -.5, field.caption)
            self.assertLessEqual(AppKit.NSMaxY(words), header.bounds().size.height + .5, field.caption)
            if field.stacked:
                gap = (pill.origin.y - AppKit.NSMaxY(words) if header.isFlipped()
                       else words.origin.y - AppKit.NSMaxY(pill))
                self.assertAlmostEqual(gap, 8, delta=1, msg=field.caption)
            else:
                self.assertLessEqual(AppKit.NSMaxX(words) + 16, pill.origin.x + 1, field.caption)
        body = getattr(field, "option_body", None)
        if body is not None and not body.isHidden():
            top, bottom = frame_in(header, field.view), frame_in(body, field.view)
            self.assertAlmostEqual(top.origin.x, bottom.origin.x, delta=1, msg=field.caption)
            self.assertAlmostEqual(top.size.width, bottom.size.width, delta=1, msg=field.caption)
            gap = (bottom.origin.y - AppKit.NSMaxY(top) if field.view.isFlipped()
                   else top.origin.y - AppKit.NSMaxY(bottom))
            self.assertAlmostEqual(gap, 0, delta=1, msg=field.caption)
            editor = frame_in(field.control, body)
            self.assertGreaterEqual(editor.origin.x, -1, field.caption)
            self.assertGreaterEqual(editor.origin.y, -1, field.caption)
            self.assertLessEqual(AppKit.NSMaxX(editor), body.bounds().size.width + 1, field.caption)
            self.assertLessEqual(AppKit.NSMaxY(editor), body.bounds().size.height + 1, field.caption)

    def test_earlier_ways_toggle_fits_the_additional_features_deck(self):
        control = self.control
        control._select_page("crossing")
        control.crossing_page.show_extras(True)
        for width in (640, 720, 900, 720):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            control._reflow_nested_pairs()
            body = control.crossing_page.extras
            module = control.ways_ledger_module.view
            with self.subTest(width=width):
                self.assertLessEqual(module.frame().size.width, body.bounds().size.width + 1)
                self.assertFalse(module.hasAmbiguousLayout())
                self.assertLessEqual(control.saved_toggle.frame().size.width, 240 + 1)
        self.assertFalse(control.window.isVisible())

    def test_page_width_and_insets_at_every_width_and_density(self):
        from mac_app.tests.settings_layout_offscreen import render
        control = self.control
        for density in (1, 2):
            for width in WIDTHS:
                sidebar = 56 if width < 680 else 176
                for key, scroll in control.pages.items():
                    with self.subTest(page=key, width=width, density=density):
                        control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                        control._select_page(key)
                        if key == 'design':
                            open_design_sections(control)
                        if key in control.capability_ledgers:
                            control.capability_ledgers[key].select(control.capability_ledgers[key].capabilities[0][0])
                        settle(control.window)
                        viewport = scroll.contentView().bounds().size.width
                        inset = (kvm_bridge_app.tokens.GROUPED['column_inset']
                                 if key in control.grouped_pages else
                                 kvm_bridge_app.tokens.PAGE_INSET if viewport >= 640 else
                                 kvm_bridge_app.tokens.CARD_PADDING)
                        maximum = {'crossing': kvm_bridge_app.tokens.CROSSING_CONTENT_MAX,
                                   'overview': viewport}.get(key, kvm_bridge_app.tokens.PAGE_CONTENT_MAX)
                        expected = min(maximum, viewport - 2 * inset)
                        self.assertFalse(control.window.isVisible())
                        self.assertAlmostEqual(control.window.frame().size.width, width, delta=1)
                        self.assertAlmostEqual(control.sidebar.view.frame().size.width, sidebar, delta=1)
                        page = scroll.documentView()
                        body = page.subviews()[0]
                        mobile_layout = (getattr(control, 'mobile_workbench', None)
                                         if key == 'mobile' else None)
                        mobile_children = ([
                            (child.identifier(), child.frame().size.width, child.isHidden())
                            for child in mobile_layout.view.arrangedSubviews()
                        ] if mobile_layout is not None else [])
                        self.assertAlmostEqual(
                            body.frame().size.width, expected, delta=1,
                            msg=(f"mobile={mobile_layout.view.bounds().size.width}, "
                                 f"download={mobile_layout.download_layout.view.bounds().size.width}, "
                                 f"axis={mobile_layout.download_layout.orientation()}, "
                                 f"vertical={AppKit.NSUserInterfaceLayoutOrientationVertical}, "
                                 f"needed={mobile_layout.download_layout.needed()}, "
                                 f"children={mobile_children}"
                                 if mobile_layout is not None else None))
                        self.assertAlmostEqual(body.frame().origin.x, (viewport - expected) / 2, delta=1)
                        for index, section in enumerate(body.arrangedSubviews()):
                            if section.isHidden():
                                continue
                            rect = frame_in(section, body)
                            label = f"section[{index}] {type(section).__name__} {section.identifier()}"
                            with self.subTest(section=label):
                                self.assertAlmostEqual(rect.origin.x, 0, delta=1, msg=label)
                                if isinstance(section, AppKit.NSButton):
                                    self.assertLessEqual(rect.size.width, min(expected, 240) + 1, label)
                                    self.assertGreaterEqual(rect.size.width + 1,
                                                            section.attributedTitle().size().width + 16, label)
                                elif key == 'parity' and key not in control.grouped_pages:
                                    self.assertAlmostEqual(rect.size.width,
                                                           min(expected, kvm_bridge_app.PARITY_WIDTH),
                                                           delta=1, msg=label)
                                else:
                                    self.assertAlmostEqual(rect.size.width, expected, delta=1, msg=label)
                        self.assertLessEqual(page.frame().size.width, scroll.contentView().bounds().size.width + 1)
                        self.assertFalse(scroll.hasHorizontalScroller())
                        bitmap = render(control.window.contentView(), density)
                        self.assertEqual(bitmap.pixelsWide(), width * density)
                        self.assertEqual(bitmap.pixelsHigh(), round(control.window.contentView().bounds().size.height * density))

    def test_controls_labels_and_children_fit_all_pages(self):
        control = self.control
        for width in WIDTHS:
            for key, scroll in control.pages.items():
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                control._select_page(key)
                if key == 'design':
                    open_design_sections(control)
                if key in control.capability_ledgers:
                    control.capability_ledgers[key].select(control.capability_ledgers[key].capabilities[0][0])
                settle(control.window)
                body = scroll.documentView().subviews()[0]
                with self.subTest(page=key, width=width):
                    for child in walk(body):
                        content = clipping_content(child, body)
                        rect = frame_in(child, content)
                        self.assertGreaterEqual(rect.origin.x, -2.1, type(child).__name__)
                        self.assertLessEqual(rect.origin.x + rect.size.width, content.bounds().size.width + 1,
                                             type(child).__name__)
                        selector = getattr(child, 'segmented_owner', None)
                        if selector is not None:
                            self.assertLessEqual(child.bounds().size.width, selector.cap + 1)
                            for value, cell, _ in selector.cells:
                                self.assertLessEqual(cell.bounds().size.width, widgets.SEGMENT_MAX,
                                                     f"{child.accessibilityLabel()}: {value}")
                                self.assertGreaterEqual(cell.bounds().size.height, 30)
                        if isinstance(child, AppKit.NSButton) and not isinstance(child, AppKit.NSPopUpButton):
                            cap = widgets._width_cap(child)
                            if cap is not None:
                                self.assertLessEqual(child.bounds().size.width, cap + 1, str(child.title()))
                            title = child.attributedTitle()
                            if title.length():
                                title_rect = child.cell().titleRectForBounds_(child.bounds())
                                self.assertGreater(title_rect.size.width, 0, str(child.title()))
                                self.assertGreater(title_rect.size.height, 0, str(child.title()))
                                glyph = title.boundingRectWithSize_options_(
                                    (title_rect.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                self.assertLessEqual(glyph.size.width, title_rect.size.width + 1, str(child.title()))
                                self.assertLessEqual(glyph.size.height, title_rect.size.height + 1, str(child.title()))
                        field = getattr(child, 'field_owner', None)
                        if (field is not None and field.caption is not None
                                and (field.stacked or child.bounds().size.width >= widgets.FIELD_ROW_STACK_BELOW)):
                            if hasattr(field, "value_pill"):
                                self.assert_balanced_field_fits(field)
                                continue
                            caption_width = field.words.view.intrinsicContentSize().width + 2
                            expected_label_width = max(widgets.SETTINGS_CAPTION_MINIMUM, caption_width)
                            if field.label_max is not None:
                                expected_label_width = min(expected_label_width, field.label_max)
                            if field.stacked:
                                expected_label_width = child.bounds().size.width
                            else:
                                editor = frame_in(field.control, child)
                                self.assertGreaterEqual(editor.origin.x + 1,
                                                        expected_label_width + widgets.SETTINGS_CONTROL_GAP,
                                                        field.caption)
                            self.assertAlmostEqual(frame_in(field.words.view, child).size.width,
                                                   expected_label_width, delta=1,
                                                   msg=f"{field.caption}: row={child.bounds().size.width}, "
                                                       f"available={widgets.available_column_width(child, child.bounds().size.width)}, "
                                                       f"stacked={field.stacked}, compact={field.compact}")
                            if not field.stacked:
                                self.assertLessEqual(field.words.view.bounds().size.height, 20)
                            if field.stacked:
                                self.assertAlmostEqual(frame_in(field.words.view, child).origin.y -
                                                       AppKit.NSMaxY(frame_in(field.control, child)), 8, delta=1)
                            label = field.words.view
                            if not label.isHiddenOrHasHiddenAncestor():
                                alignment = label.alignmentRectForFrame_(label.frame())
                                self.assertGreater(alignment.size.width, 0)
                                available = label.cell().drawingRectForBounds_(label.bounds()).size.width
                                measured = label.attributedStringValue().boundingRectWithSize_options_(
                                    (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                self.assertGreaterEqual(label.bounds().size.height + 1, measured.size.height)
                                if not field.stacked:
                                    words = frame_in(label, child)
                                    control_rect = frame_in(field.control, child)
                                    self.assertLessEqual(words.origin.x + words.size.width,
                                                         control_rect.origin.x - 15
                                                         if field.compact and field.selector is not None
                                                         else control_rect.origin.x + 1)

    def test_property_controls_keep_text_and_rows_readable_at_minimum_and_default(self):
        control = self.control
        for width, height in ((640, 540), (900, 640)):
            control.window.setFrame_display_(((100000, 100000), (width, height)), False)
            for key, scroll in control.pages.items():
                control._select_page(key)
                if key == 'design':
                    appearance = next(section for section in control.design_sections
                                      if section.key == 'appearance')
                    trackpad = next(section for section in control.design_sections
                                     if section.key == 'trackpad')
                    settle(control.window)
                    control.design_appearance_link.view.performClick_(None)
                    self.assertEqual(control.page, 'app')
                    settle(control.window)
                    selector = control.appearance_select
                    appearance_body = control.app_setting_rows['Appearance'].line
                    self.assertIs(selector.view.superview(), appearance_body)
                    self.assertFalse(selector.view.isHiddenOrHasHiddenAncestor())
                    selector_rect = frame_in(selector.view, appearance_body)
                    self.assertGreaterEqual(selector_rect.origin.x, -.5)
                    self.assertLessEqual(AppKit.NSMaxX(selector_rect), appearance_body.bounds().size.width + .5)
                    self.assertGreaterEqual(selector_rect.origin.y, -.5)
                    self.assertLessEqual(AppKit.NSMaxY(selector_rect), appearance_body.bounds().size.height + .5)
                    for _value, _cell, words in selector.cells:
                        self.assert_native_label_fits(words.view, f"App appearance: {words.text}")
                    control.sidebar.rows['design'][1].accessibilityPerformPress()
                    self.assertEqual(control.page, 'design')
                    settle(control.window)
                    haptics_row = next(row for row in trackpad.rows
                                       if row.control is control.haptics_box.view)
                    self.assertTrue(trackpad.always_open)
                    self.assertIs(control.haptics_box.view.superview(), haptics_row.line)
                    self.assertFalse(haptics_row.line.isHiddenOrHasHiddenAncestor())
                    self.assertFalse(control.haptics_box.view.isHiddenOrHasHiddenAncestor())
                    self.assertTrue(control.haptics_box.words.view.isHidden())
                    appearance.set_open(True)
                settle(control.window)
                body = scroll.documentView().subviews()[0]
                with self.subTest(page=key, size=(width, height)):
                    for child in walk(body):
                        field = getattr(child, 'field_owner', None)
                        if field is None or field.caption is None:
                            continue
                        row_height = child.bounds().size.height
                        self.assertGreater(row_height, 0, field.caption)
                        if hasattr(field, "value_pill"):
                            self.assert_balanced_field_fits(field)
                        else:
                            self.assertLessEqual(row_height, 180, field.caption)
                        self.assertGreater(field.control.bounds().size.width, 0, field.caption)
                        selector = getattr(field.control, 'segmented_owner', None)
                        if selector is not None:
                            if field.caption == 'This window':
                                self.assertGreaterEqual(field.control.bounds().size.width,
                                                        selector.cap - 1)
                                self.assertEqual(selector.layout_columns, 3)
                            for value, cell, words in selector.cells:
                                available = words.view.bounds().size.width
                                longest_word = max(
                                    (widgets.attributed(word, theme.TYPE['small'], 600).size().width
                                     for word in cell.accessibilityLabel().split()), default=0)
                                self.assertGreaterEqual(available + 1, longest_word,
                                                        f'{field.caption}: {cell.accessibilityLabel()}')
                        if isinstance(field.control, AppKit.NSButton):
                            title_width = field.control.attributedTitle().size().width
                            self.assertGreaterEqual(field.control.bounds().size.width + 1,
                                                    title_width + 16, field.caption)

    def test_native_library_palette_and_preview_fit_the_column(self):
        control = self.control
        for width in WIDTHS:
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control._select_page('design')
            open_design_sections(control)
            settle(control.window)
            column = control.pages['design'].documentView().bounds().size.width
            body = control.pages['design'].documentView()
            with self.subTest(width=width):
                library = control.glow_style_select
                self.assertGreater(len(library.entries), 1)
                self.assertGreater(len(control.glow_colour_select.grid_cells), 6)
                for view in (library.view, control.design_preview, control.glow_colour_select.view):
                    owner = control.design_browse if view.isDescendantOf_(control.design_browse) else body
                    rect = frame_in(view, owner)
                    self.assertGreaterEqual(rect.origin.x, -1)
                    self.assertLessEqual(rect.origin.x + rect.size.width,
                                         (column if owner is body else owner.bounds().size.width) + 1)
                    self.assertGreater(rect.size.width, 0)

    def test_window_minimum_and_resize_constraints_cannot_drive_native_frame(self):
        control = self.control
        self.assertEqual(tuple(control.window.minSize()), (640, 540))
        for key in control.pages:
            control._select_page(key)
            if key == 'design':
                open_design_sections(control)
            if key in control.capability_ledgers:
                control.capability_ledgers[key].select(control.capability_ledgers[key].capabilities[0][0])
            self.assertLess(control.page_width_constraints[key].priority(), 500)
            with self.subTest(page=key):
                control.window.setFrame_display_(((100000, 100000), (320, 300)), False)
                settle(control.window)
                # minSize governs user resizing only; a programmatic frame must not be driven
                # larger by the content's constraints.
                self.assertEqual(tuple(control.window.frame().size), (320, 300))

    def test_section_padding_and_ordinary_row_spacing_are_shared(self):
        control = self.control
        for key, scroll in control.pages.items():
            control._select_page(key)
            if key == 'design':
                open_design_sections(control)
            if key in control.capability_ledgers:
                control.capability_ledgers[key].select(control.capability_ledgers[key].capabilities[0][0])
            control.window.setFrame_display_(((100000, 100000), (1440, 900)), False)
            settle(control.window)
            ledger = control.capability_ledgers.get(key)
            if ledger is None:
                continue
            with self.subTest(page=key):
                self.assertGreater(ledger.detail_host.bounds().size.width, 0)
        self.assertEqual(control.design_browse.spacing(), 12)

    def test_computer_pair_action_fits_at_the_minimum_width(self):
        control = self.control
        control._select_page('computers')
        for size in ((900, 600), (640, 540)):
            control.window.setFrame_display_(((100000, 100000), size), False)
            settle(control.window)
            self.assertEqual(list(control.panel.pair_actions.arrangedSubviews()), [control.panel.pair_button.view])
            button = control.panel.pair_button.view
            self.assertFalse(button.isHiddenOrHasHiddenAncestor())
            self.assertGreater(button.bounds().size.width, 0)
            self.assertLessEqual(button.frame().size.width, control.panel.machines_module.body.bounds().size.width + 1)

    def test_atlas_canvas_tiles_fit_the_narrow_column(self):
        control = self.control
        control._select_page('crossing')
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        settle(control.window)
        canvas = control.atlas_canvas
        canvas.setFrame_(((0, 0), (canvas.superview().bounds().size.width, canvas.HEIGHT)))
        frames, _scale = canvas._map()
        for rect in frames.values():
            self.assertGreaterEqual(rect[0], 0)
            self.assertGreaterEqual(rect[1], 0)
            self.assertLessEqual(rect[0] + rect[2], canvas.bounds().size.width)
            self.assertLessEqual(rect[1] + rect[3], canvas.bounds().size.height)

    def test_key_recorders_keep_their_titles_readable_in_the_narrow_column(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        for capability, recorder, label in (('shortcut', control.key_recorder, control.key_recorder.key),
                                            ('local-keys', control.ignored_recorder, control.ignored_recorder.title)):
            page = 'crossing' if capability == 'shortcut' else 'features'
            control._select_page(page)
            if page in control.capability_ledgers:
                control.capability_ledgers[page].select(capability)
            settle(control.window)
            string = label.view.attributedStringValue()
            available = label.view.cell().drawingRectForBounds_(label.view.bounds()).size.width
            if string.size().width > available:
                self.assertTrue(label.wrap)
            full = string.boundingRectWithSize_options_((available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
            self.assertGreaterEqual(label.view.bounds().size.height + 1, full.size.height)

    def test_sidebar_selection_and_focus_never_diverge(self):
        control = self.control
        sidebar = control.sidebar
        control.window.keyboard_navigation = False
        control.window.makeFirstResponder_(sidebar.rows['features'][1])
        sidebar._choose('mobile')
        for _, row, *_ in sidebar.rows.values():
            self.assertTrue(row.ring is None or row.ring.isHidden())
        for action in (lambda: sidebar.step(1), lambda: sidebar.step(-1),
                       lambda: control.windowDidBecomeKey_(None)):
            action()
            selected = [key for key, (_, row, *_) in sidebar.rows.items() if row.accessibilityValue() == 1]
            self.assertEqual(selected, [control.page])
            rings = [key for key, (_, row, *_) in sidebar.rows.items() if row.ring and not row.ring.isHidden()]
            self.assertEqual(rings, [control.page])

    def test_normal_frames_are_clamped_and_tiled_frames_are_not_persisted(self):
        from unittest import mock
        work = AppKit.NSMakeRect(20, 40, 640, 480)
        self.assertEqual(kvm_bridge_app.settings_normal_frame(None, work), (20, 40, 640, 480))
        self.assertEqual(kvm_bridge_app.settings_normal_frame([1000, -200, 500, 400], work), (160, 40, 500, 400))
        self.assertEqual(kvm_bridge_app.settings_normal_frame(['bad'], work), (20, 40, 640, 480))
        window = mock.Mock()
        window.isVisible.return_value = True
        window.isZoomed.return_value = False
        window.styleMask.return_value = 0
        window.frame.return_value = AppKit.NSMakeRect(30, 50, 500, 400)
        window.stringWithSavedFrame.return_value = '30 50 500 400 0 0 640 480'
        self.assertEqual(kvm_bridge_app.ordinary_window_frame(window), [30, 50, 500, 400])
        window.stringWithSavedFrame.return_value += ' {"tilingState":{}}'
        self.assertIsNone(kvm_bridge_app.ordinary_window_frame(window))
        window.stringWithSavedFrame.return_value = ''
        window.styleMask.return_value = AppKit.NSWindowStyleMaskFullScreen
        self.assertIsNone(kvm_bridge_app.ordinary_window_frame(window))
        control = self.control
        held = list(control._normal_frame)
        control._frame_transition = True
        with mock.patch.object(kvm_bridge_app, 'ordinary_window_frame') as ordinary:
            control._remember_normal_frame()
            ordinary.assert_not_called()
        self.assertEqual(control._normal_frame, held)
        control._frame_transition = False

    def test_tab_enters_the_selected_page_and_pointer_input_clears_all_focus(self):
        control = self.control
        control._select_page('design')
        open_design_sections(control)
        control.window.makeFirstResponder_(control.window)
        control.window.selectNextKeyView_(None)
        self.assertEqual(control.window.firstResponder(), control.sidebar.rows['design'][1])
        slider = control.length_select.focusable_views[0]
        self.assertTrue(slider.acceptsFirstResponder())
        # The Length slider is part of the Design page's single scroll.
        slider.window().makeFirstResponder_(slider)
        self.assertIs(slider.window().firstResponder(), slider)
        control.window.keyboard_navigation = False
        control.window.refresh_input_focus()
        self.assertFalse(control.window.keyboard_navigation)

    def test_length_size_stay_vertical_and_toggle_targets_remain_usable(self):
        control = self.control
        for width in WIDTHS:
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control._select_page('design')
            open_design_sections(control)
            settle(control.window)
            playback = control.grouped_design_panels['playback']
            module = playback.body
            length_row = next(row for row in playback.rows if row.content_only is control.length_row)
            size_row = next(row for row in playback.rows if row.content_only is control.size_row)
            self.assertIs(control.length_row.superview(), length_row.body)
            self.assertIs(control.size_row.superview(), size_row.body)
            self.assertIs(length_row.view.superview(), module)
            self.assertIs(size_row.view.superview(), module)
            length_index = playback.rows.index(length_row)
            self.assertEqual(playback.rows.index(size_row), length_index + 1)
            length = frame_in(control.length_select.view, module)
            size = frame_in(control.size_select.view, module)
            rows = sorted((frame_in(length_row.view, module), frame_in(size_row.view, module)),
                          key=lambda rect: rect.origin.y)
            gap = rows[1].origin.y - rows[0].origin.y - rows[0].size.height
            separator = playback.separators[length_index]
            self.assertAlmostEqual(gap, separator.bounds().size.height + 2 * module.spacing(), delta=1)
            self.assertGreater(length.size.height, 0)
            self.assertGreater(size.size.height, 0)
            self.assertFalse(AppKit.NSIntersectsRect(length, size))
            for switch in (control.glow_box, control.landing_box, control.haptics_box):
                self.assertGreaterEqual(switch.view.bounds().size.height, 30)

    def test_rail_targets_and_selected_marks_are_explicit(self):
        control = self.control
        control.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        control._select_page('design')
        control.sidebar.set_dots({'readiness': 'fault', 'app': 'amber'})
        settle(control.window)
        self.assertTrue(control.sidebar.footer_icon.image().isTemplate())
        for key, (_, row, icon, words, bar, dot) in control.sidebar.rows.items():
            self.assertEqual(tuple(row.bounds().size), (44, 32))
            self.assertTrue(words.view.isHidden())
            self.assertTrue(row.toolTip())
            dimensions = {(constraint.firstAttribute(), constraint.constant()) for constraint in icon.constraints()
                          if constraint.firstItem() == icon and constraint.secondItem() is None}
            self.assertIn((AppKit.NSLayoutAttributeWidth, 16), dimensions)
            self.assertIn((AppKit.NSLayoutAttributeHeight, 16), dimensions)
            glyph = icon.alignmentRectForFrame_(icon.bounds())
            glyph_in_row = icon.convertRect_toView_(glyph, row)
            self.assertTrue(AppKit.NSContainsRect(row.bounds(), glyph_in_row), (key, glyph_in_row))
            self.assertGreaterEqual(min(glyph.size), 14)
            self.assertLessEqual(max(glyph.size), 18)
            self.assertEqual(tuple(bar.bounds().size), (2, 32))
            self.assertEqual(row.accessibilityValue(), int(key == 'design'))
            if not dot.isHidden():
                dot_rect = frame_in(dot, row)
                self.assertEqual(tuple(dot_rect.size), (6, 6))
                self.assertGreaterEqual(dot_rect.origin.x, AppKit.NSMaxX(glyph_in_row) + 2)
        library = control.glow_style_select
        library.value = 'flint'
        self.assertEqual(library.value, 'flint')
        control.glow_colour_select.value = 'ocean'
        self.assertEqual(control.glow_colour_select.grid_cells['ocean'].accessibilityValue(), 1)
        self.assertFalse(control.glow_colour_select.grid_cells['ocean'].isHidden())
        self.assertEqual(control.glow_colour_select.value, 'ocean')

    def test_native_machine_menu_fills_its_grouped_card(self):
        control = self.control
        for width in WIDTHS:
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            control._select_page('design')
            open_design_sections(control)
            settle(control.window)
            panel = control.grouped_design_panels['follow-design']
            menu = control.follow_select.view
            bounds = frame_in(menu, panel.body)
            self.assertTrue(AppKit.NSContainsRect(panel.body.bounds(), bounds), (width, bounds))
            self.assertAlmostEqual(bounds.size.width, control.follow_host.bounds().size.width, delta=1)
            self.assertGreaterEqual(bounds.size.width, panel.body.bounds().size.width * .8)

    def test_pairing_notch_and_switch_states_fit_at_every_width(self):
        control = self.control
        control.panel.open = True
        control.panel.refresh()
        control.glow_box.value = True
        control.landing_box.value = True
        control.has_notch = True
        control._place_chosen = True
        control.place = 'notch'
        control.glow_style_select.value = 'glow'
        for mode in ('crossing', 'switch'):
            control.style_for_select.value = mode
            control._reflect()
            for width in WIDTHS:
                for key, capability in (('computers', None), ('design', None)):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    control._select_page(key)
                    if key == 'design':
                        open_design_sections(control)
                    if capability is not None:
                        control.capability_ledgers[key].select(capability)
                    settle(control.window)
                    body = control.pages[key].documentView().subviews()[0]
                    with self.subTest(page=key, mode=mode, width=width):
                        for child in walk(body):
                            content = clipping_content(child, body)
                            rect = frame_in(child, content)
                            self.assertGreaterEqual(rect.origin.x, -1, type(child).__name__)
                            self.assertLessEqual(rect.origin.x + rect.size.width, content.bounds().size.width + 1,
                                                 type(child).__name__)

    def test_breakpoints_reflow_in_both_directions_without_waiting_for_another_resize(self):
        control = self.control
        for dark in (False, True):
            kvm_bridge_app.theme.set_dark(dark)
            widths = (639, 640, 641, 719, 720, 721, 799, 800, 801, 839, 840, 841, 920, 960, 1440)
            for width in widths + widths[::-1]:
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                control._select_page('design')
                open_design_sections(control)
                settle(control.window)
                with self.subTest(dark=dark, width=width):
                    length = control.length_select.view.frame()
                    depth = control.size_select.view.frame()
                    self.assertAlmostEqual(length.origin.x, depth.origin.x, delta=1)
                    self.assertAlmostEqual(length.size.width, depth.size.width, delta=1)
                    self.assertGreaterEqual(length.size.width, 64)
                    preview = frame_in(control.design_preview, control.design_browse)
                    self.assertGreater(preview.size.width, 0)
                    self.assertLessEqual(preview.origin.x + preview.size.width,
                                         control.design_browse.bounds().size.width + 1)
                    self.assertFalse(control.pages['design'].isHidden())

    def test_design_rows_ignore_the_settings_sidebar_width_change(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._select_page("design")
        open_design_sections(control)
        settle(control.window)
        # The settings window's sidebar change at 800 pt must leave the rows exactly as they were
        # (1.5.15 pinned 820 as side by side).
        rows = ((control.length_row, control.length_select.view), (control.size_row, control.size_select.view))
        for width in (760, 780, 800, 820, 800, 780, 760):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            self.assertAlmostEqual(control.window.frame().size.width, width, delta=.5)
            self.assertFalse(control.window.isVisible())
            for row, slider in rows:
                self.assertEqual(row.orientation(), AppKit.NSUserInterfaceLayoutOrientationHorizontal)
                frame = slider.frame()
                self.assertGreater(frame.size.width, 0)
                self.assertGreaterEqual(frame.origin.x, -.5)
                self.assertLessEqual(frame.origin.x + frame.size.width, row.bounds().size.width + 1)

    def test_long_buttons_grow_in_height_and_machine_names_remain_available(self):
        button = widgets.Button('A longer action whose full label needs several lines in this column', None, None)
        host = widgets.box()
        host.setFrame_(((0, 0), (180, 200)))
        host.addSubview_(button.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            button.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            button.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
            button.view.widthAnchor().constraintEqualToConstant_(180),
        ])
        host.layoutSubtreeIfNeeded()
        ink = button.view.attributedTitle().boundingRectWithSize_options_(
            (156, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
        self.assertGreater(ink.size.height, 30)
        self.assertGreaterEqual(button.view.bounds().size.height, ink.size.height + 10)
        self.assertAlmostEqual(button.view.bounds().size.height, button.view.intrinsicContentSize().height, delta=1)
        name = 'A very long machine name kept in full in the native menu'
        menu = widgets.MenuChoice([(None, 'None'), ('synthetic', name)])
        menu.value = 'synthetic'
        self.assertEqual(menu.items[1][1].title(), name)
        self.assertEqual(menu.popup.accessibilityValue(), name)


if __name__ == '__main__':
    unittest.main()
