"""Spec section 6: a click never leaves a focus ring; Tab and the arrows show one. Offscreen only."""
import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle

widgets = kvm_bridge_app.widgets


def mouse(window, view, kind):
    bounds = view.bounds()
    point = view.convertPoint_toView_((bounds.size.width / 2, bounds.size.height / 2), None)
    return AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        kind, point, 0, 0, window.windowNumber(), None, 0, 1, 1.0)


def key(window, characters, code):
    return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
        AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, window.windowNumber(), None, characters, characters, False, code)


def ring_shown(view):
    while view is not None and not isinstance(view, (widgets.Pressable, widgets._RulerView,
                                                       kvm_bridge_app._DesignSlider)):
        view = view.superview()
    if isinstance(view, widgets._RulerView):
        return widgets.keyboard_focus_visible(view)
    if isinstance(view, kvm_bridge_app._DesignSlider):
        window = view.window()
        return (window is not None and window.keyboard_navigation
                and window.firstResponder() == view)
    return view.ring is not None and not view.ring.isHidden()


def visible_pressables(view, excluded=()):
    if view.isHidden() or view in excluded:
        return
    if isinstance(view, widgets.Pressable):
        yield view
    for child in view.subviews():
        yield from visible_pressables(child, excluded)


class ClickFocusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kvm_bridge_app.theme.init_fonts()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        cls.window.setFrame_display_(((100000, 100000), (1100, 900)), False)

    def show(self, page, capability=None):
        self.control._select_page(page)
        if capability is not None and page in self.control.capability_ledgers:
            self.control.capability_ledgers[page].select(capability)
        settle(self.window)

    def click(self, view):
        window = self.window
        window.keyboard_navigation = True
        view.scrollRectToVisible_(view.bounds())
        # The nested strip handles its own request without revealing it in the outer page.
        ancestor = view.superview()
        while ancestor is not None:
            if isinstance(ancestor, AppKit.NSScrollView):
                document = ancestor.documentView()
                document.scrollRectToVisible_(view.convertRect_toView_(view.bounds(), document))
            ancestor = ancestor.superview()
        settle(window)
        down = mouse(window, view, AppKit.NSEventTypeLeftMouseDown)
        up = mouse(window, view, AppKit.NSEventTypeLeftMouseUp)
        hit = window.contentView().superview().hitTest_(down.locationInWindow())
        self.assertIsNotNone(hit)
        target = hit
        if isinstance(view, kvm_bridge_app._DesignSlider):
            # NSSlider can hit its native hosted child; the slider owns keyboard focus.
            self.assertTrue(hit is view or hit.isDescendantOf_(view))
            target = view
        window.sendEvent_(down)
        # An offscreen window is never key, so AppKit stops short of what it does for a real
        # click: the hit view takes first responder if it accepts it, then gets the click.
        if target.acceptsFirstResponder():
            window.makeFirstResponder_(target)
        hit.mouseDown_(down)
        window.sendEvent_(up)
        hit.mouseUp_(up)
        settle(window)
        return target

    def press_key(self, characters, code):
        window = self.window
        window.sendEvent_(key(window, characters, code))
        # Unkeyed, the window never runs its own Tab handling; this is what Tab calls.
        if characters == '\t':
            window.selectNextKeyView_(None)
        settle(window)

    def assert_no_ring_after_click(self, view, name):
        with self.subTest(control=name):
            self.click(view)
            self.assertFalse(self.window.keyboard_navigation)
            self.assertFalse(ring_shown(view), name)
            responder = self.window.firstResponder()
            self.assertNotIsInstance(responder, AppKit.NSTextView, f"{name}: a click opened the field editor")
            if isinstance(responder, widgets.Pressable):
                self.assertFalse(ring_shown(responder), name)

    def test_wrapping_labels_are_not_selectable(self):
        label = widgets.Label("Corner", wrap=True)
        self.assertFalse(label.view.isSelectable())
        self.assertFalse(label.view.acceptsFirstResponder())
        self.assertFalse(widgets.note("A note").view.isSelectable())

    def test_click_on_each_control_type_draws_no_ring(self):
        control = self.control
        self.show('design')
        for section in control.design_sections:
            if section.content.isHidden():
                section.toggle()
        settle(self.window)
        slider = control.length_select.slider
        self.assert_no_ring_after_click(slider, 'design slider')
        self.assert_no_ring_after_click(control.glow_box.view, 'switch')
        self.assert_no_ring_after_click(control.glow_box.words.view, 'switch label')
        for _value, segment, _name in control.notch_style_select.cells:
            if not segment.isHiddenOrHasHiddenAncestor():
                self.assert_no_ring_after_click(segment, 'notch style')
        self.assertTrue(control.glow_colour_select.enabled)
        library = control.glow_style_select
        self.assertEqual(set(library.cells), {entries[0][0] for _family, entries in library.groups})
        self.assertEqual(library.entries, [entry for _family, entries in library.groups for entry in entries])
        sheets = (library.view, control.switch_style_select.view)
        for view in visible_pressables(control.pages['design'].documentView(), excluded=sheets):
            if view.accessibilityRole() == AppKit.NSAccessibilityRadioButtonRole:
                self.assert_no_ring_after_click(view, view.accessibilityLabel())
        control.style_for_select.value = 'crossing'
        control._design_moment_changed('crossing')
        library.value = 'glow'
        settle(self.window)
        for _name, entries in library.groups:
            for effect, _title, _detail in entries:
                library.value = effect
                settle(self.window)
                view = library.cells[entries[0][0]][0]
                self.assertIs(library.radio_cells[effect], view)
                self.assert_no_ring_after_click(view, view.accessibilityLabel())
                self.assertEqual(library.value, effect)
                self.assertEqual(view.accessibilityValue(), 1)
        self.assert_no_ring_after_click(control.sidebar.rows['design'][1], 'sidebar row')

    def test_click_on_ruler_does_not_light_its_thumb(self):
        control = self.control
        self.show('features', 'pointer-feel')
        views = [v for v in self._rulers(control.pages['features'].documentView()) if v.owner.enabled]
        self.assertTrue(views, 'Pointer speed inspector must mount its ruler')
        self.assert_no_ring_after_click(views[0], 'ruler')
        self.assertIs(self.window.firstResponder(), views[0])
        self.press_key(AppKit.NSRightArrowFunctionKey, 124)
        self.assertTrue(ring_shown(views[0]))

    def test_keyboard_focus_invalidates_the_resistance_thumb(self):
        from unittest import mock

        control = self.control
        self.show('crossing', 'edge-resistance')
        strip = control.push_strip
        self.window.makeFirstResponder_(strip)
        self.window.keyboard_navigation = True
        strip.drawn_focus = False

        with mock.patch.object(strip, 'setNeedsDisplay_', wraps=strip.setNeedsDisplay_) as redraw:
            self.window.refresh_input_focus()

        redraw.assert_called_once_with(True)

    def test_resistance_thumb_redraws_on_responder_transitions(self):
        from unittest import mock

        self.show('crossing', 'edge-resistance')
        strip = self.control.push_strip
        with mock.patch.object(strip, 'setNeedsDisplay_', wraps=strip.setNeedsDisplay_) as redraw:
            self.assertTrue(strip.becomeFirstResponder())
            redraw.assert_called_once_with(True)
            redraw.reset_mock()
            self.assertTrue(strip.resignFirstResponder())
            redraw.assert_called_once_with(True)

    def test_mouse_focus_does_not_highlight_the_resistance_thumb(self):
        self.show('crossing', 'edge-resistance')
        strip = self.control.push_strip
        self.click(strip)
        self.assertFalse(widgets.keyboard_focus_visible(strip))

    def _rulers(self, view):
        if view.isHidden():
            return
        if isinstance(view, widgets._RulerView):
            yield view
        for child in view.subviews():
            yield from self._rulers(child)

    def test_other_keys_after_a_click_leave_the_ring_off(self):
        self.show('design')
        playback = self.control.grouped_design_anchors['playback'][1]
        self.assertTrue(self.control.length_row.isDescendantOf_(playback))
        settle(self.window)
        slider = self.control.length_select.slider
        self.click(slider)
        self.press_key('a', 0)
        self.assertFalse(self.window.keyboard_navigation)
        self.assertFalse(ring_shown(slider))

    def test_tab_shows_a_ring_and_the_next_click_clears_it(self):
        self.show('design')
        playback = self.control.grouped_design_anchors['playback'][1]
        self.assertTrue(self.control.length_row.isDescendantOf_(playback))
        settle(self.window)
        slider = self.control.length_select.slider
        self.assertIs(self.click(slider), slider)
        self.assertIs(self.window.firstResponder(), slider)
        # The next page control in the window's own key loop: which one depends on the sections the
        # page has open (Shuffle styles when it is open, else Depth or Colour packs), so the test
        # follows the loop and the checks below hold it to a visible control on this page.
        self.window.recalculateKeyViewLoop()
        expected = slider.nextValidKeyView()
        self.assertIsNotNone(expected)
        self.press_key('\t', 48)
        self.assertTrue(self.window.keyboard_navigation)
        responder = self.window.firstResponder()
        self.assertIs(responder, expected)
        self.assertTrue(responder.canBecomeKeyView())
        self.assertTrue(responder.acceptsFirstResponder())
        self.assertIs(responder.window(), self.window)
        self.assertFalse(responder.isHiddenOrHasHiddenAncestor())
        self.assertTrue(responder.isDescendantOf_(self.control.pages['design'].documentView()))
        self.assertGreater(responder.visibleRect().size.width, 0)
        self.assertGreater(responder.visibleRect().size.height, 0)
        self.assertTrue(ring_shown(responder))
        self.assertIs(self.click(slider), slider)
        self.assertFalse(ring_shown(responder))
        self.assertFalse(ring_shown(slider))


if __name__ == '__main__':
    unittest.main()
