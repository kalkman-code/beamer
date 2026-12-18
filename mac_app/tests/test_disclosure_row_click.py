"""Full-row disclosure hit area, hover, pointer cursor, keyboard focus and accessibility on AppKit."""
import unittest

import AppKit

import feature_details
import grouped_settings
import theme
import widgets


def _mouse_event(window, point, kind):
    return AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        kind, point, 0, 0, window.windowNumber(), None, 0, 1, 1.0,
    )


def _key_event(window, characters, code):
    return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
        AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, window.windowNumber(), None,
        characters, characters, False, code,
    )


def _click_at(window, view, local_point):
    point = view.convertPoint_toView_(local_point, None)
    down = _mouse_event(window, point, AppKit.NSEventTypeLeftMouseDown)
    up = _mouse_event(window, point, AppKit.NSEventTypeLeftMouseUp)
    hit = window.contentView().hitTest_(point)
    if hit is None:
        return None
    hit.mouseDown_(down)
    hit.mouseUp_(up)
    return hit


class _TestWindow(AppKit.NSWindow):
    keyboard_navigation = False


class DisclosureRowClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def _host(self, content=None, title="More"):
        window = _TestWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (640, 480)),
            AppKit.NSWindowStyleMaskTitled,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        window.keyboard_navigation = False
        self.addCleanup(window.close)
        panel = grouped_settings.SectionPanel("Options")
        if content is None:
            content = widgets.Label("Hidden detail", theme.TYPE["body"]).view
        row = panel.add(grouped_settings.DisclosureRow(title, content))
        root = window.contentView()
        root.addSubview_(panel.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            panel.view.topAnchor().constraintEqualToAnchor_constant_(root.topAnchor(), 16),
            panel.view.leadingAnchor().constraintEqualToAnchor_constant_(root.leadingAnchor(), 16),
            root.trailingAnchor().constraintEqualToAnchor_constant_(panel.view.trailingAnchor(), 16),
        ])
        root.layoutSubtreeIfNeeded()
        return window, panel, row

    def test_click_near_right_edge_and_across_header_toggles_row(self):
        window, _panel, row = self._host()
        header = row.header
        bounds = header.bounds()
        self.assertGreater(bounds.size.width, 400)
        self.assertGreaterEqual(bounds.size.height, 56)
        self.assertFalse(row.is_open)
        self.assertFalse(row.chevron.opened)

        # Click near the far right edge (well beyond the word "More" and chevron).
        right_edge = (bounds.size.width - 4, bounds.size.height / 2)
        hit = _click_at(window, header, right_edge)
        self.assertIs(hit, header)
        self.assertTrue(row.is_open)
        self.assertTrue(row.chevron.opened)

        # Click near the right edge again to collapse.
        hit = _click_at(window, header, right_edge)
        self.assertIs(hit, header)
        self.assertFalse(row.is_open)
        self.assertFalse(row.chevron.opened)

        # Click on the word "More", on the chevron, and near the top-left corner.
        for label, point in (
            ("title", (24, bounds.size.height / 2)),
            ("chevron", row.chevron.convertPoint_toView_((6, 6), header)),
            ("top-left", (4, bounds.size.height - 4)),
            ("bottom-right", (bounds.size.width - 4, 4)),
        ):
            with self.subTest(point=label):
                was_open = row.is_open
                hit = _click_at(window, header, point)
                self.assertIs(hit, header)
                self.assertEqual(row.is_open, not was_open)

    def test_clicking_inside_expanded_well_does_not_toggle_row(self):
        toggled = []
        child_button = widgets.pressable(lambda: toggled.append(True))
        widgets.size(child_button, 120, 28)
        window, _panel, row = self._host(content=child_button)
        row.set_open(True)
        window.contentView().layoutSubtreeIfNeeded()
        self.assertTrue(row.is_open)

        center = (child_button.bounds().size.width / 2, child_button.bounds().size.height / 2)
        hit = _click_at(window, child_button, center)
        self.assertIs(hit, child_button)
        self.assertEqual(toggled, [True])
        self.assertTrue(row.is_open)

    def test_hover_highlight_pointer_cursor_keyboard_and_accessibility(self):
        window, _panel, row = self._host()
        header = row.header

        # Pointer cursor across the full header rect.
        rects = []
        header.addCursorRect_cursor_ = lambda rect, cursor: rects.append((rect, cursor))
        header.resetCursorRects()
        self.assertEqual(len(rects), 1)
        self.assertEqual(rects[0][0].size.width, header.bounds().size.width)
        self.assertEqual(rects[0][0].size.height, header.bounds().size.height)
        self.assertIs(rects[0][1], AppKit.NSCursor.pointingHandCursor())

        # Hover highlight across the whole row.
        was_dark = theme.is_dark()
        self.addCleanup(theme.set_dark, was_dark)
        theme.set_dark(False)
        header.mouseEntered_(None)
        self.assertTrue(header.hovered)
        self.assertTrue(row.chevron.hovered)
        self.assertIsNotNone(header.layer().backgroundColor())
        header.mouseExited_(None)
        self.assertFalse(header.hovered)
        self.assertFalse(row.chevron.hovered)

        # Single keyboard focus stop on the row; Space and Enter toggle it.
        self.assertTrue(header.acceptsFirstResponder())
        self.assertTrue(header.canBecomeKeyView())
        self.assertTrue(row.button.view.refusesFirstResponder())
        window.keyboard_navigation = True
        self.assertTrue(window.makeFirstResponder_(header))
        self.assertIsNotNone(header.ring)
        self.assertFalse(header.ring.isHidden())

        header.keyDown_(_key_event(window, " ", 49))
        self.assertTrue(row.is_open)
        self.assertTrue(row.chevron.opened)

        header.keyDown_(_key_event(window, "\r", 36))
        self.assertFalse(row.is_open)
        self.assertFalse(row.chevron.opened)

        header.keyDown_(_key_event(window, "\x03", 76))
        self.assertTrue(row.is_open)

        # Accessibility role, label sync, expanded state and press action.
        self.assertTrue(header.isAccessibilityElement())
        self.assertFalse(row.button.view.isAccessibilityElement())
        self.assertEqual(header.accessibilityRole(), AppKit.NSAccessibilityButtonRole)
        self.assertTrue(header.isAccessibilityExpanded())
        self.assertEqual(header.accessibilityValue(), "1")

        row.button.view.setAccessibilityLabel_("More about Sharing")
        self.assertEqual(header.accessibilityLabel(), "More about Sharing")

        self.assertTrue(header.accessibilityPerformPress())
        self.assertFalse(row.is_open)
        self.assertFalse(header.isAccessibilityExpanded())
        self.assertEqual(header.accessibilityValue(), "0")

    def test_feature_details_disclosure_honours_custom_callback_on_right_edge_click(self):
        window = _TestWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (640, 480)),
            AppKit.NSWindowStyleMaskTitled,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.addCleanup(window.close)
        closed = []
        first = widgets.action_button("First", lambda: None)
        second = widgets.action_button("Second", lambda: None)
        stack = feature_details.disclosure("Details", first.view, second.view, on_close=lambda: closed.append(True))
        root = window.contentView()
        root.addSubview_(stack)
        AppKit.NSLayoutConstraint.activateConstraints_([
            stack.topAnchor().constraintEqualToAnchor_constant_(root.topAnchor(), 16),
            stack.leadingAnchor().constraintEqualToAnchor_constant_(root.leadingAnchor(), 16),
            root.trailingAnchor().constraintEqualToAnchor_constant_(stack.trailingAnchor(), 16),
        ])
        root.layoutSubtreeIfNeeded()
        row = stack.grouped_row
        header = row.header
        right_edge = (header.bounds().size.width - 4, header.bounds().size.height / 2)

        _click_at(window, header, right_edge)
        self.assertTrue(row.is_open)
        self.assertFalse(stack.feature_body.isHidden())

        _click_at(window, header, right_edge)
        self.assertFalse(row.is_open)
        self.assertEqual(closed, [True])


if __name__ == "__main__":
    unittest.main()
