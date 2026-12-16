"""Text, control grouping and preview geometry in unordered settings windows."""
import copy
import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle
from mac_app.tests.test_settings_layout_acceptance import frame_in, walk
from core.row_descriptions import SETTINGS_CONTROL_GAP

widgets = kvm_bridge_app.widgets
theme = kvm_bridge_app.theme


def luminance(colour):
    colour = colour.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    values = [colour.redComponent(), colour.greenComponent(), colour.blueComponent()]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
    return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))


class SettingsPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        theme.init_fonts()
        cls.control = offscreen_control_window(cleanup=cls.addClassCleanup)

    @classmethod
    def tearDownClass(cls):
        cls.control.previews.stop()
        cls.control.tile_hover.stop()
        cls.control.appearance_watch.stop()
        cls.control.window.close()

    def _add_machine_row(self):
        state = SimpleNamespace(key="linked", word="Connected", led="signal", blink=False,
                                tone="signal", detail="")
        row = SimpleNamespace(label="Windows PC", state=state, token="synthetic", platform="Windows",
                              address="192.0.2.20", in_use=True, drives=True, driven=True,
                              phone=False, left_out=False)
        self.control.panel._rows_key = None
        self.control.panel._build_rows([row])

    def test_all_segment_labels_fit_in_both_appearances(self):
        control = self.control
        self.addCleanup(theme.set_dark, theme.is_dark())
        for dark in (False, True):
            theme.set_dark(dark)
            for width in (320, 640, 900, 1440, 1920):
                for page in control.pages:
                    control._select_page(page)
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(control.window)
                    for view in walk(control.pages[page]):
                        selector = getattr(view, 'segmented_owner', None)
                        if selector is None:
                            continue
                        original = selector.value
                        try:
                            for value, cell, words in selector.cells:
                                selector.value = value
                                settle(control.window)
                                with self.subTest(page=page, width=width, label=words.text, dark=dark):
                                    text = words.view.attributedStringValue()
                                    bounds = words.view.bounds()
                                    ink = text.boundingRectWithSize_options_(
                                        (bounds.size.width, 10000),
                                        AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                    self.assertGreater(bounds.size.width, 0)
                                    if width >= theme.MIN_WINDOW[0]:
                                        self.assertGreaterEqual(bounds.size.width + .5, text.size().width)
                                    else:
                                        self.assertGreaterEqual(bounds.size.height + .5, ink.size.height)
                                    self.assertGreaterEqual(bounds.size.height + 1, ink.size.height)
                                    self.assertGreaterEqual(cell.bounds().size.height + 1, ink.size.height + 12)
                                    available = words.view.cell().drawingRectForBounds_(bounds).size.width
                                    measured = text.boundingRectWithSize_options_(
                                        (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                                    self.assertTrue(words.view.cell().wraps())
                                    self.assertGreaterEqual(bounds.size.height + 1, measured.size.height)
                                    attributes = text.attributesAtIndex_effectiveRange_(0, None)[0]
                                    for word in words.text.split():
                                        word_ink = AppKit.NSAttributedString.alloc().initWithString_attributes_(word, attributes)
                                        self.assertGreaterEqual(available + 1, word_ink.size().width)
                                    if not selector.enabled:
                                        # A dimmed picker (Corner while Corner is off) drops the ink fill
                                        # on purpose; the contrast bar is for live choices only.
                                        continue
                                    foreground = text.attribute_atIndex_effectiveRange_(AppKit.NSForegroundColorAttributeName, 0, None)[0]
                                    a, b = sorted((luminance(foreground), luminance(theme.colour('ink'))))
                                    self.assertGreaterEqual((b + .05) / (a + .05), 4.5)
                        finally:
                            selector.value = original

    def test_grouped_segmented_rows_stay_whole_after_a_narrow_window(self):
        # Appearance used to stay collapsed after a narrow window stacked the row.
        # Design now uses a native menu for Animation frame rate.
        control = self.control
        checked = set()
        for width in (1100, 490, 1100, 320, 1100):
            # 1.6 moved Frame rate from the retired Advanced page to Design.
            for page in ("app", "design"):
                control._select_page(page)
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                if page == "design":
                    menu = control.frame_rate_select.popup
                    with self.subTest(width=width, page=page, row="Animation frame rate"):
                        self.assertTrue(menu.isDescendantOf_(control.frame_rate_row))
                        self.assertFalse(menu.isHiddenOrHasHiddenAncestor())
                        self.assertGreaterEqual(menu.bounds().size.width + .5, menu.intrinsicContentSize().width)
                    checked.add("Animation frame rate")
                for view in walk(control.pages[page]):
                    selector = getattr(view, 'segmented_owner', None)
                    row = getattr(selector, 'width_owner', None)
                    if row is None:
                        continue
                    checked.add(row.title.text)
                    with self.subTest(width=width, page=page, row=row.title.text):
                        line = row.line.frame().size.width
                        self.assertGreaterEqual(line + 1, row.body.frame().size.width)
                        self.assertGreaterEqual(view.frame().size.width + 1, min(selector.single_line_width, line))
                        # Nor may a row's natural width push the page wider than its scroll view.
                        scroll = row.view.enclosingScrollView()
                        self.assertLessEqual(scroll.documentView().frame().size.width,
                                             scroll.contentView().frame().size.width + .5)
        self.assertLessEqual({"Appearance", "Animation frame rate"}, checked)

    def test_sidebar_peer_name_stays_on_one_line_after_a_narrow_window(self):
        control = self.control
        sidebar = control.sidebar
        peer_name = "Windows PC"
        state = SimpleNamespace(led="signal", blink=False, word="Connected", tone="ink")
        sidebar.set_link(state, peer_name, connected=False)

        for width in (490, 1100):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            if width == 490:
                self.assertTrue(sidebar.collapsed)
                self.assertTrue(sidebar.peer.view.isHiddenOrHasHiddenAncestor())
                for _name, _row, icon, words, _bar, _dot in sidebar.rows.values():
                    self.assertTrue(words.view.isHiddenOrHasHiddenAncestor())
                    self.assertFalse(icon.isHiddenOrHasHiddenAncestor())

        self.assertFalse(sidebar.collapsed)
        self.assertFalse(sidebar.peer.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(sidebar.peer.text, peer_name)
        view = sidebar.peer.view
        line_height = view.cell().cellSize().height
        measured = view.cell().cellSizeForBounds_(AppKit.NSMakeRect(
            0, 0, view.bounds().size.width, 1000)).height
        self.assertLessEqual(measured, line_height + 1)

    def test_field_controls_start_immediately_after_the_label_track(self):
        control = self.control
        for page in control.pages:
            control._select_page(page)
            control.window.setFrame_display_(((100000, 100000), (1440, 900)), False)
            settle(control.window)
            for view in walk(control.pages[page]):
                field = getattr(view, 'field_owner', None)
                if field is not None and field.caption and not field.stacked:
                    with self.subTest(page=page, caption=field.caption):
                        target = getattr(field, 'value_pill', field.control)
                        header = getattr(field, 'value_header', view)
                        rect = frame_in(target, header)
                        caption = frame_in(field.words.view, header)
                        self.assertGreaterEqual(rect.origin.x,
                                                AppKit.NSMaxX(caption) + SETTINGS_CONTROL_GAP - 1)
                        if field.label_max is not None:
                            self.assertLessEqual(caption.size.width, field.label_max + 1)
                        if field.caption == "Length":
                            self.assertEqual(field.label_max, 128)
                        self.assertAlmostEqual(rect.origin.x + rect.size.width, header.bounds().size.width, delta=1)
                        minimum = (widgets.SETTINGS_ROW_HEIGHT if hasattr(field, 'value_pill')
                                   and field.summary_editor is None else 24)
                        self.assertGreaterEqual(view.bounds().size.height, minimum)
                        intrinsic = target.intrinsicContentSize()
                        self.assertGreaterEqual(target.bounds().size.height + .5, max(0, intrinsic.height))
                        body = getattr(field, 'option_body', None)
                        if body is not None and not body.isHidden():
                            editor = frame_in(field.control, body)
                            self.assertGreaterEqual(editor.origin.x, -.5)
                            self.assertGreaterEqual(editor.origin.y, -.5)
                            self.assertLessEqual(AppKit.NSMaxX(editor), body.bounds().size.width + .5)
                            self.assertLessEqual(AppKit.NSMaxY(editor), body.bounds().size.height + .5)

    def test_preview_hint_has_no_disclosure_triangle(self):
        control = self.control
        original = control.style_for_select.value
        self.addCleanup(control._reflect)
        self.addCleanup(setattr, control.style_for_select, "value", original)
        control._select_page("design")
        for scope, choices in (("crossing", control.glow_style_select), ("switch", control.switch_style_select)):
            control.style_for_select.value = scope
            control._reflect()
            settle(control.window)
            self.assertEqual(choices.view.accessibilityLabel(), "Animation styles")
            self.assertEqual(choices.view.accessibilityRole(), AppKit.NSAccessibilityRadioGroupRole)
            self.assertTrue(choices.view.isDescendantOf_(self.control.pages['design'].documentView()))
            self.assertEqual(set(choices.cells), {entries[0][0] for _title, entries in choices.groups})
            for key, (cell, words) in choices.cells.items():
                self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                self.assertTrue(cell.accessibilityLabel().startswith("Choose "))
                self.assertTrue(words.text)
                self.assertNotIsInstance(words.view, widgets.Pressable)
                self.assertIs(choices.previews[key].superview(), cell)

    def test_animation_galleries_have_named_native_radio_choices(self):
        self.control._select_page('design')
        choices = self.control.glow_style_select
        self.assertEqual(choices.view.accessibilityRole(), AppKit.NSAccessibilityRadioGroupRole)
        self.assertEqual(choices.view.accessibilityLabel(), 'Animation styles')
        for choices in (self.control.glow_style_select, self.control.switch_style_select):
            self.assertTrue(choices.entries)
            self.assertTrue(choices.cells)
            for cell, words in choices.cells.values():
                self.assertEqual(cell.accessibilityRole(), AppKit.NSAccessibilityRadioButtonRole)
                self.assertTrue(cell.accessibilityLabel())
                self.assertTrue(words.text)
                self.assertTrue(cell.isDescendantOf_(self.control.pages['design'].documentView()))

    def test_time_between_taps_value_fits_in_both_appearances_at_every_width(self):
        control = self.control
        control._select_page('crossing')
        figure = control.double_tap_numeral
        original = figure.text
        original_style = control.style_select.value
        original_shortcut = control.method_boxes['shortcut'].value
        original_dark = theme.is_dark()
        timing = next(row for row in control.crossing_page.grouped_disclosures
                      if control.double_tap_head.isDescendantOf_(row.well.view))
        disclosure = timing.button.view
        was_collapsed = not timing.is_open
        try:
            control.method_boxes['shortcut'].value = True
            control.style_select.value = 'double_tap'
            control._reflect()
            if was_collapsed:
                disclosure.performClick_(None)
            for dark in (False, True):
                theme.set_dark(dark)
                for width in (320, 640, 900, 1440, 1920):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    for value in ('300', '2000'):
                        figure.set(value)
                        settle(control.window)
                        with self.subTest(dark=dark, width=width, value=value):
                            self.assertFalse(control.double_tap_head.isHiddenOrHasHiddenAncestor())
                            self.assertFalse(figure.view.isHiddenOrHasHiddenAncestor())
                            self.assertGreaterEqual(figure.view.bounds().size.width + .5,
                                                    figure.view.attributedStringValue().size().width)
                            self.assertTrue(AppKit.NSContainsRect(control.double_tap_head.bounds(),
                                                                 frame_in(figure.view, control.double_tap_head)))
        finally:
            figure.set(original)
            control.style_select.value = original_style
            control.method_boxes['shortcut'].value = original_shortcut
            theme.set_dark(original_dark)
            if was_collapsed:
                disclosure.performClick_(None)
            control._reflect()
            settle(control.window)

    def test_computer_header_settings_and_actions_have_separate_rows(self):
        control = self.control
        control._select_page('computers')
        self._add_machine_row()
        control.panel.computer_more['synthetic'].set_open(True)
        control.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        settle(control.window)
        row = control.panel.list.arrangedSubviews()[0]
        controls = [v for v in walk(row) if isinstance(v, widgets.Pressable) and v.accessibilityLabel()]
        in_use = next(v for v in controls if v.accessibilityLabel() == 'Windows PC: Allow connection')
        directions = next(v for v in walk(row) if (getattr(v, 'focus_id', None) or (None, None))[1] == 'directions')
        left_out = next(v for v in controls if v.accessibilityLabel() == 'Windows PC: Exclude from pointer crossings')
        remove = next(v for v in walk(row) if str(v.accessibilityLabel()).startswith('Forget '))
        pin = next(v for v in controls if (getattr(v, 'focus_id', None) or (None, None))[1] == 'host_pinned')
        send = next(v for v in walk(row) if (getattr(v, 'focus_id', None) or (None, None))[1] == 'send_input')
        actions = send.superview()
        rename = next(v for v in controls if v.accessibilityLabel() == 'Rename Windows PC')
        # Each setting has an OptionRow inside the shared ChildWell.
        well = control.panel._computer_wells['synthetic']
        setting_rows = [next(component for component in well.rows
                             if component.control is view) for view in (in_use, pin, left_out, directions)]
        self.assertTrue(well.view.isDescendantOf_(row))
        for component in setting_rows:
            self.assertEqual(component.view.superview(), well.body)
            self.assertFalse(component.view.isHiddenOrHasHiddenAncestor())
            self.assertTrue(component.control.isDescendantOf_(component.view))
        self.assertEqual(remove.superview(), rename.superview())
        self.assertGreaterEqual(AppKit.NSMinX(frame_in(remove, row)),
                                AppKit.NSMaxX(frame_in(rename, row)))
        self.assertEqual(actions.orientation(), AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        frames = [frame_in(v, row) for v in (in_use, send, directions, pin, left_out, remove)]
        for frame in frames:
            self.assertTrue(AppKit.NSContainsRect(row.bounds(), frame))
        for index, frame in enumerate(frames):
            for other in frames[index + 1:]:
                self.assertFalse(AppKit.NSIntersectsRect(frame, other))
        from mac_app.tests.test_complayout import click
        with mock.patch.object(control.panel, '_left_out') as changed:
            click(left_out)
            changed.assert_called_once_with('synthetic', True)
            self.assertEqual(left_out.accessibilityValue(), 1)
            changed.reset_mock()
            click(left_out)
            changed.assert_called_once_with('synthetic', False)
            self.assertEqual(left_out.accessibilityValue(), 0)

    def test_machine_names_fit_both_crossing_drawings_at_minimum_width(self):
        control = self.control
        self._add_machine_row()
        control._select_page('crossing')
        for width in (320, 640, 900, 1440, 1920):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            control.push_strip.set_other_name("Studio Windows gaming machine")
            canvas = control.atlas_canvas
            own = control.settings_store.current()["machine_id"]
            canvas.show_layout(
                {own: {"x": 0, "y": 0, "w": 160, "h": 100},
                 "synthetic": {"x": 160, "y": 0, "w": 160, "h": 100}},
                {}, {own: "This Mac", "synthetic": "Studio Windows gaming machine"}, own, "synthetic")
            title = canvas.label_for_tile["synthetic"]
            with self.subTest(width=width):
                self.assertEqual(title.string(), "Studio Windows gaming machine")
                self.assertGreater(title.frame().size.width, 0)
            settle(control.window)
            label = control.push_strip.peer_label_text(width)
            attributes = {AppKit.NSFontAttributeName: theme.font(theme.TYPE['eyebrow'], 600),
                          AppKit.NSKernAttributeName: 1.45}
            ink = AppKit.NSString.stringWithString_(label).sizeWithAttributes_(attributes).width
            with self.subTest(width=width, label=label):
                self.assertLessEqual(ink, width / 2 - 16)
                # The single resistance slider replaced the two-machine drawing.
                # Its labels finish at y=40 with four points of bottom padding.
                self.assertAlmostEqual(control.push_strip.bounds().size.height, 44, delta=.5)

    def test_narrow_resistance_push_always_moves_towards_the_other_machine(self):
        control = self.control
        control._select_page('crossing')
        control.window.setFrame_display_(((100000, 100000), (320, 900)), False)
        settle(control.window)
        strip = control.push_strip
        configured = strip.value
        strip.set_pressure(500)
        from core.resistance_strip import resistance_x
        self.assertEqual(resistance_x(strip.bounds().size.width, strip._pressure),
                         resistance_x(strip.bounds().size.width, 500))
        self.assertEqual(strip.value, configured)

    def test_decay_refresh_keeps_the_active_edge_in_its_accessible_description(self):
        strip = self.control.push_strip
        strip.set_pressure(60, "top")
        strip.set_pressure(30)
        self.assertEqual(strip._active_edge, "top")
        self.assertIn("top edge", strip._accessibility_description)

    def test_narrow_machine_card_preserves_its_name_and_address(self):
        control = self.control
        control._select_page('computers')
        control.window.setFrame_display_(((100000, 100000), (control.window.minSize().width, 900)), False)
        control.panel.refresh(force_rows=True)
        next(iter(control.panel.computer_more.values())).set_open(True)
        settle(control.window)
        row = control.panel.list.arrangedSubviews()[0]
        facts = next(label.view for label in control.panel._facts_labels.values()
                     if label.view.isDescendantOf_(row))
        self.assertIn('Windows', str(facts.stringValue()))
        self.assertIn('192.0.2.20', str(facts.stringValue()))
        self.assertIn('24820', str(facts.stringValue()))
        names = [v for v in walk(row) if isinstance(v, AppKit.NSTextField) and
                 (v.stringValue() == 'Windows PC' or v is facts)]
        self.assertEqual(len(names), 2)
        for label in names:
            text = label.attributedStringValue()
            width = label.cell().drawingRectForBounds_(label.bounds()).size.width
            height = text.boundingRectWithSize_options_((width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height
            self.assertGreaterEqual(label.bounds().size.height + 1, height)
            if not label.cell().wraps():
                self.assertGreaterEqual(width + 1, text.size().width)

    def test_crossing_ledger_elides_machine_names_with_complete_tooltips(self):
        control = self.control
        control._select_page('crossing')
        previous = control.settings_store._cache
        settings = copy.deepcopy(previous)
        peer = '0123456789abcdef0123456789abcdef'
        text = 'Studio Windows gaming machine with two monitors'
        settings['peers'] = [{'id': peer, 'name': text, 'token': 'synthetic-render-only',
                              'platform': 'windows', 'port': 24820, 'in_use': True,
                              'send': True, 'recv': True, 'side': 'right'}]
        control.settings_store._cache = settings
        try:
            control.crossing_ledger.refresh(settings, peer)
            for width in (640, 900, 1440, 1920):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                control.crossing_ledger.reflow()
                row = control.crossing_ledger.rows[peer]
                with self.subTest(width=width):
                    self.assertEqual(row.name.view.stringValue(), text)
                    self.assertEqual(row.name.view.toolTip(), text)
                    self.assertEqual(row.name.view.accessibilityLabel(), text)
                    self.assertEqual(row.name.view.lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
                    self.assertTrue(AppKit.NSContainsRect(row.cells['machine'].bounds(), row.name.view.frame()))
        finally:
            control.settings_store._cache = previous
            control.crossing_ledger.refresh(previous, control.chosen_peer)

    def test_shared_preview_captions_and_native_colour_names_remain_accessible(self):
        control = self.control
        control._select_page('design')
        control.has_notch = True
        control.place = 'notch'
        control._reflect()
        for width in (320, 640, 900, 1440, 1920):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            for library in (control.glow_style_select, control.switch_style_select):
                self.assertTrue(library.entries)
                for value, title, detail in library.entries:
                    with self.subTest(width=width, style=value):
                        self.assertTrue(title)
                        self.assertTrue(detail)
            for label in (control.effect_name, control.effect_blurb):
                bounds = label.view.bounds()
                required = label.view.attributedStringValue().boundingRectWithSize_options_(
                    (bounds.size.width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height
                self.assertGreaterEqual(bounds.size.height + .5, required)
                self.assertEqual(label.view.accessibilityLabel(), label.view.attributedStringValue().string())
            editor = control.design_preview.superview()
            picture = control.design_preview.convertRect_toView_(control.design_preview.bounds(), editor)
            caption = control.chosen_box.convertRect_toView_(control.chosen_box.bounds(), editor)
            self.assertAlmostEqual(caption.origin.x, picture.origin.x, delta=1)
            self.assertAlmostEqual(caption.size.width, picture.size.width, delta=1)
            if editor.isFlipped():
                self.assertGreaterEqual(caption.origin.y, picture.origin.y + picture.size.height)
            else:
                self.assertLessEqual(caption.origin.y + caption.size.height, picture.origin.y)
            self.assertFalse(AppKit.NSIntersectsRect(caption, picture))
            self.assertTrue(AppKit.NSContainsRect(editor.bounds(), caption))
            self.assertTrue(AppKit.NSContainsRect(editor.bounds(), picture))
            self.assertGreater(control.design_preview.bounds().size.height, 10)
            self.assertTrue(control.glow_colour_select.grid_cells)
            titles = dict(control.glow_colour_select.choices)
            for value, item in control.glow_colour_select.grid_cells.items():
                with self.subTest(width=width, colour=value):
                    self.assertTrue(item.title)
                    expected = titles[value]
                    self.assertEqual(item.title, expected)
                    self.assertEqual(item.accessibilityLabel(), expected)
                    self.assertEqual(item.toolTip(), expected)

    def test_only_the_active_page_is_visible_and_each_document_scrolls_to_its_end(self):
        control = self.control
        for width in (320, 1920):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for key, scroll in control.pages.items():
                control._select_page(key)
                settle(control.window)
                # Grouped Design pins its Selected animation panel, rather than the retired
                # design_preview_stage; a short window may put either preview in the document.
                design_preview = control.grouped_design_preview.view
                design_stage = (key == 'design'
                                and design_preview.superview() == control.design_stage_host)
                crossing_stage = (key == 'crossing'
                                  and control.crossing_stage_host.superview() == control.page_host)
                expected = ([control.design_stage_host, scroll] if design_stage
                            else [control.crossing_stage_host, scroll] if crossing_stage
                            else [control.parity_header, scroll] if key == 'parity'
                            else [scroll])
                self.assertEqual([view for view in control.page_host.arrangedSubviews() if not view.isHidden()], expected)
                self.assertEqual(control.page, key)
                self.assertTrue(control.settings_filter.results.isHidden())
                self.assertNotIn(control.settings_filter.results, control.pages.values())
                visible = [name for name, candidate in control.pages.items()
                           if not candidate.isHiddenOrHasHiddenAncestor()]
                self.assertEqual(visible, [key], f"visible pages while selecting {key}")
                self.assertEqual(scroll.superview(), control.page_host)
                self.assertEqual(control.design_stage_host.superview() == control.page_host, design_stage)
                if key == 'design':
                    self.assertFalse(design_preview.isHiddenOrHasHiddenAncestor())
                    self.assertTrue(design_preview.isDescendantOf_(
                        control.design_stage_host if design_stage else scroll.documentView()))
                if key == 'crossing':
                    self.assertTrue(control.crossing_stage_host.isDescendantOf_(
                        control.page_host if crossing_stage else scroll.documentView()))
                else:
                    self.assertIsNone(control.crossing_stage_host.superview())
                page, clip = scroll.documentView(), scroll.contentView()
                self.assertTrue(page.isFlipped())
                maximum = max(0, page.frame().size.height - clip.bounds().size.height)
                clip.scrollToPoint_((0, maximum))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                self.assertAlmostEqual(clip.bounds().origin.y, maximum, delta=1)
                clip.scrollToPoint_((0, 0))

    def test_hidden_stacked_preview_children_wait_until_they_are_shown(self):
        from previews import TileStack
        children = [AppKit.NSView.alloc().init() for _ in range(3)]
        view = TileStack.alloc().init().setup(children)
        view.setFrame_(((0, 0), (200, 100)))
        view.layout()
        self.assertEqual(children[0].frame().size.width, 200)
        self.assertEqual(children[1].frame().size.width, 0)
        view.show(children[1])
        view.layout()
        self.assertEqual(children[1].frame().size.width, 200)

    def test_narrow_computer_controls_keep_the_actions_row_inside_the_card(self):
        control = self.control
        control._select_page('computers')
        control.window.setFrame_display_(((100000, 100000), (320, 900)), False)
        settle(control.window)
        self._add_machine_row()
        control.panel.computer_more['synthetic'].set_open(True)
        settle(control.window)
        row = control.panel.list.arrangedSubviews()[0]
        controls = [v for v in walk(row) if isinstance(v, widgets.Pressable) and v.accessibilityLabel()]
        chosen = [next(v for v in controls if v.accessibilityLabel() == 'Windows PC: Allow connection'),
                  next(v for v in controls if v.accessibilityLabel() == 'Windows PC: Exclude from pointer crossings'),
                  next(v for v in walk(row) if (getattr(v, 'focus_id', None) or (None, None))[1] == 'directions'),
                  next(v for v in walk(row) if str(v.accessibilityLabel()).startswith('Forget '))]
        frames = [frame_in(v, row) for v in chosen]
        for frame in frames:
            self.assertTrue(AppKit.NSContainsRect(row.bounds(), frame))
        component = next(component for component in control.panel._toggle_components
                         if component.control is chosen[1])
        # Page refresh can rebuild the fixture with its real token. Resolve the well by the
        # displayed component's retained body, rather than the earlier synthetic row's token.
        wells = [well for well in control.panel._computer_wells.values()
                 if component.view.superview() == well.body and well.view.isDescendantOf_(row)]
        self.assertEqual(len(wells), 1)
        well = wells[0]
        self.assertEqual(component.view.superview(), well.body)
        # The action body keeps a 20-point card inset; the child row adds its reading inset.
        self.assertAlmostEqual(frame_in(well.view, row).origin.x,
                               20, delta=1)
        self.assertAlmostEqual(frame_in(component.body, row).origin.x,
                               20
                               + kvm_bridge_app.tokens.GROUPED['child_inset_mac'], delta=1)
        self.assertEqual(well.body.orientation(), AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.assertFalse(component.view.isHiddenOrHasHiddenAncestor())
        # Remove sits in the card header beside Rename (4c197a443), not in the actions row.
        rename = next(v for v in controls if v.accessibilityLabel() == 'Rename Windows PC')
        self.assertEqual(chosen[3].superview(), rename.superview())
        self.assertAlmostEqual(AppKit.NSMaxX(frame_in(chosen[3], chosen[3].superview())),
                               chosen[3].superview().bounds().size.width, delta=1)
        self.assertFalse(AppKit.NSIntersectsRect(frames[1], frames[3]))
        for index, frame in enumerate(frames):
            for other in frames[index + 1:]:
                self.assertFalse(AppKit.NSIntersectsRect(frame, other))

    def test_long_machine_names_stay_inside_the_crossing_visual_slots(self):
        control = self.control
        control._select_page('crossing')
        control.window.setFrame_display_(((100000, 100000), (320, 900)), False)
        settle(control.window)
        canvas = control.atlas_canvas
        own = control.settings_store.current()["machine_id"]
        canvas.show_layout(
            {own: {"x": 0, "y": 0, "w": 160, "h": 100},
             "synthetic": {"x": 160, "y": 0, "w": 160, "h": 100}},
            {}, {own: "This Mac", "synthetic": "Studio Windows gaming machine"}, own, "synthetic")
        control.push_strip.set_other_name('Studio Windows gaming machine')
        settle(control.window)
        self.assertEqual(canvas.label_for_tile["synthetic"].string(), 'Studio Windows gaming machine')
        self.assertGreater(canvas.label_for_tile["synthetic"].frame().size.width, 0)
        settle(control.window)
        control.push_strip.set_other_name('Studio Windows gaming machine')
        peer_label = control.push_strip.peer_label_text(320)
        attributes = {AppKit.NSFontAttributeName: theme.font(theme.TYPE['eyebrow'], 600),
                      AppKit.NSKernAttributeName: 1.45}
        width = AppKit.NSString.stringWithString_(peer_label).sizeWithAttributes_(attributes).width
        self.assertLessEqual(width, 144)
        self.assertTrue(peer_label.endswith('…'))


if __name__ == '__main__':
    unittest.main()
