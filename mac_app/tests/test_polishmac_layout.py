"""Long synthetic names must not widen the page or crush inline explanations."""
import unittest
from unittest import mock

from scripts.ui_audit.mac_render import AppKit, fixture, peers, settle
import shell_windows_mac
import widgets
import theme


SYNTHETIC_SHELL = dict(platform='mac', app='com.apple.Terminal', pid=123,
                       started='1', window='synthetic-window', session='synthetic-session',
                       title='Synthetic terminal task ' * 20)


class PolishMacLayoutTests(unittest.TestCase):
    def setUp(self):
        if self._testMethodName == 'test_short_crossing_action_titles_keep_their_natural_width':
            self.enterContext(mock.patch('core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED', True))
        from mac_app.tests import tcc_guard
        tcc_guard.stub_mac_permissions(cleanup=self.addCleanup, shell_windows=[SYNTHETIC_SHELL])
        shells = mock.patch.object(shell_windows_mac, 'windows', return_value=[SYNTHETIC_SHELL])
        shells.start()
        self.addCleanup(shells.stop)
        self.control = fixture(peers(5), True, 'light', cleanup=self.addCleanup)
        self.control.settings_store.on_change = None
        # Settings pages build lazily; these tests inspect every page's controls directly, so build
        # them all first, as the window did at construction when this fixture was written. Building
        # Design starts real previews, which the fixture stands in for once they are stopped.
        from test_window_geometry import preload_pages
        preload_pages(self.control)
        self.control.tile_hover.stop()
        self.control.previews.stop()
        self.control.previews = mock.Mock()
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.appearance_watch.stop)
        self.addCleanup(self.control.previews.stop)

    def test_every_page_fits_after_wide_narrow_wide_resizing_with_long_peer_names(self):
        control = self.control
        for width in (1440, 640, 1440):
            control.window.setContentSize_((width, 800))
            control.windowDidResize_(None)
            for page, scroll in control.pages.items():
                control._select_page(page)
                settle(control)
                with self.subTest(width=width, page=page):
                    self.assertLessEqual(scroll.documentView().bounds().size.width,
                                         scroll.contentView().bounds().size.width + 1)
                    self.assertFalse(control.window.isVisible())

    def test_inline_actions_give_their_explanation_full_width_at_narrow_sizes(self):
        control = self.control
        control._select_page('app')
        for width in (640, 1440, 640):
            control.window.setContentSize_((width, 800))
            control.windowDidResize_(None)
            settle(control)
            for title in ('Language', 'Support'):
                with self.subTest(width=width, title=title):
                    row = control.app_setting_rows[title]
                    summary = row.help.view
                    self.assertFalse(summary.isHiddenOrHasHiddenAncestor())
                    self.assertEqual(summary.superview(), row.body)
                    self.assertAlmostEqual(summary.bounds().size.width,
                                           row.body.bounds().size.width + 4, delta=1)
                    self.assertGreater(summary.bounds().size.height, 0)
                    reading = row.reading.convertRect_toView_(row.reading.bounds(), row.view)
                    action = row.control.convertRect_toView_(row.control.bounds(), row.view)
                    # The grouped row's 12 pt gap (8061b798c): the 264 pt well that padded controls by 10 more went in 4cca7969e (bare controls).
                    self.assertGreaterEqual(action.origin.x - AppKit.NSMaxX(reading), 12 - 0.5)
                    self.assertLessEqual(AppKit.NSMaxX(action), row.view.bounds().size.width + 1)

    def test_colour_pack_rows_are_complete_and_keyboard_columns_match_geometry(self):
        picker = self.control.glow_colour_select
        for width, columns in ((440, 2), (640, 5), (1200, 10)):
            picker.arrange(width)
            cells = [picker.grid_cells[value] for value in picker.visible_values()]
            rows = {}
            for cell in cells:
                rows.setdefault(cell.frame().origin.y, []).append(cell)
                self.assertLessEqual(AppKit.NSMaxX(cell.frame()), width + 1)
            self.assertEqual(picker.columns, columns)
            self.assertTrue(all(len(row) == columns for row in rows.values()))

    def test_narrow_computer_names_have_room_before_their_actions(self):
        from scripts.ui_audit.mac_render import walk
        control = self.control
        control.window.setContentSize_((640, 800))
        control.windowDidResize_(None)
        control._select_page('computers')
        settle(control)
        name = next(view for view in walk(control.pages['computers'])
                    if isinstance(view, AppKit.NSTextField)
                    and str(view.stringValue()).startswith('A very long workstation'))
        header = name.superview()
        # Keep the status and Rename beside the name. Check the text itself at the
        # resulting width, rather than restoring the earlier header's arbitrary 200-point floor.
        available = name.cell().drawingRectForBounds_(name.bounds()).size.width
        ink = name.attributedStringValue().boundingRectWithSize_options_(
            (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
        self.assertGreater(available, 0)
        self.assertLessEqual(ink.size.width, available + 1)
        self.assertLessEqual(ink.size.height, name.bounds().size.height + 1)
        self.assertLessEqual(name.bounds().size.height, 35)
        siblings = [view for view in header.arrangedSubviews() if not view.isHidden()]
        for previous, following in zip(siblings, siblings[1:]):
            previous_rect = previous.alignmentRectForFrame_(previous.frame())
            following_rect = following.alignmentRectForFrame_(following.frame())
            self.assertGreaterEqual(following_rect.origin.x - AppKit.NSMaxX(previous_rect), 7.5)
        self.assertGreaterEqual(name.frame().origin.x, 0)
        self.assertLessEqual(AppKit.NSMaxX(siblings[-1].frame()), header.bounds().size.width + 1)

    def test_long_native_picker_selections_do_not_resize_the_page(self):
        from scripts.ui_audit.mac_render import walk
        control = self.control
        control.window.setContentSize_((640, 800))
        control.windowDidResize_(None)
        control._select_page('features')
        scroll = control.pages['features']
        for picker in list(walk(scroll.documentView())):
            if not isinstance(picker, AppKit.NSPopUpButton) or not picker.numberOfItems():
                continue
            original = picker.indexOfSelectedItem()
            longest = max(range(picker.numberOfItems()), key=lambda i: len(picker.itemTitleAtIndex_(i)))
            picker.selectItemAtIndex_(longest)
            settle(control)
            with self.subTest(picker=picker.accessibilityLabel()):
                self.assertLessEqual(scroll.documentView().bounds().size.width,
                                     scroll.contentView().bounds().size.width + 1)
            picker.selectItemAtIndex_(original)

    def test_short_crossing_action_titles_keep_their_natural_width(self):
        self.control.window.setContentSize_((640, 800))
        self.control.windowDidResize_(None)
        self.control._select_page('crossing')
        self.control.crossing_page.show_advanced_edges(True)
        settle(self.control)
        popup = self.control.zone_job_choice.popup
        self.assertFalse(popup.isHiddenOrHasHiddenAncestor())
        ink = popup.attributedTitle().size().width
        available = popup.cell().titleRectForBounds_(popup.bounds()).size.width
        self.assertGreaterEqual(available + 1, ink)

    def test_long_shell_title_keeps_full_menu_and_accessibility_without_widening_page(self):
        control = self.control
        control._select_page('crossing')
        control.crossing_page.show_extras(True)
        choice = control.local_actions_editor.action
        original = list(choice.choices)
        row = choice.view.superview()
        self.assertIs(row.owner.control, choice.view)
        parent = row.superview()
        position = list(parent.arrangedSubviews()).index(row)
        retained = [constraint for constraint in parent.constraints()
                    if constraint.isActive() and (constraint.firstItem() == row or constraint.secondItem() == row)]
        AppKit.NSLayoutConstraint.deactivateConstraints_(retained)
        parent.removeArrangedSubview_(row)
        row.removeFromSuperview()
        column = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (300, 200)))
        column.setHasHorizontalScroller_(False)
        document = widgets.box()
        holder = widgets.stack(spacing=0)
        document.addSubview_(holder)
        widgets.pin(holder, document)
        holder.addArrangedSubview_(row)
        fill = row.widthAnchor().constraintEqualToAnchor_(holder.widthAnchor())
        fill.setPriority_(490)
        fill.setActive_(True)
        column.setDocumentView_(document)
        clip = column.contentView()
        bridge = [document.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
                  document.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
                  document.widthAnchor().constraintEqualToAnchor_(clip.widthAnchor())]
        for constraint in bridge:
            constraint.setPriority_(490)
        AppKit.NSLayoutConstraint.activateConstraints_(bridge)
        original_font = choice.popup.font()
        with mock.patch.object(theme, '_sans', 'SF Pro Text'):
            choice.popup.setFont_(theme.font(theme.TYPE['small'], 600))
            choice.set_choices([('translated-static', 'Changer d’ordinateur (dernière étape ; indisponible)')])
            choice.value = 'translated-static'
        face_widths = []
        for width in (300, 432, 300):
            column.setFrameSize_((width, 200))
            column.layoutSubtreeIfNeeded()
            settle(control)
            column.layoutSubtreeIfNeeded()
            self.assertLessEqual(document.bounds().size.width, clip.bounds().size.width + 1)
            ink = choice.popup.attributedTitle().size().width
            available = choice.popup.cell().drawingRectForBounds_(choice.popup.bounds()).size.width
            face_widths.append(choice.view.bounds().size.width)
            print('CHOICE GEOMETRY', width, 'face', face_widths[-1], 'slot', available,
                  'ink', ink, 'clip', clip.bounds().size.width, flush=True)
            if width == 432:
                self.assertGreater(choice.view.bounds().size.width, 320)
                self.assertGreaterEqual(available + 1, ink)
            else:
                self.assertLess(available, ink)
        self.assertGreater(face_widths[1], face_widths[0])
        self.assertGreater(face_widths[1], face_widths[2])
        fill.setActive_(False)
        holder.removeArrangedSubview_(row)
        row.removeFromSuperview()
        parent.insertArrangedSubview_atIndex_(row, position)
        AppKit.NSLayoutConstraint.activateConstraints_(retained)
        choice.popup.setFont_(original_font)
        choice.set_choices(original)
        control.window.setContentSize_((640, 800))
        control.windowDidResize_(None)
        value, title = next((value, title) for value, title in choice.choices
                            if value.startswith('shell:'))
        choice.value = value
        settle(control)
        scroll = control.pages['crossing']
        self.assertLessEqual(scroll.documentView().bounds().size.width,
                             scroll.contentView().bounds().size.width + 1)
        self.assertLessEqual(choice.view.bounds().size.width,
                             choice.view.superview().bounds().size.width)
        self.assertLessEqual(choice.view.minimum_width.constant(),
                             scroll.contentView().bounds().size.width)
        self.assertEqual(choice.popup.titleOfSelectedItem(), title)
        self.assertEqual(choice.popup.toolTip(), title)
        self.assertEqual(choice.popup.accessibilityValue(), title)
        self.assertIn(SYNTHETIC_SHELL['title'], title)
        self.assertFalse(choice.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.window.isVisible())

    def test_crossing_column_heading_fits_with_and_without_a_notch(self):
        control = self.control
        # Crossing sits beside its map, so the ledger stays under its narrow width, where the column
        # headings give way to stacked rows, until the window is about this wide.
        control.window.setContentSize_((1840, 1000))
        control.windowDidResize_(None)
        control._select_page('crossing')
        control.crossing_page.show_advanced_edges(True)
        if not control.crossing_page.grouped_other.is_open:
            control.crossing_page.toggle_other_ways()
        ledger = control.crossing_ledger
        for has_notch in (False, True, False):
            ledger.refresh(control.settings_store.current(), control.chosen_peer,
                           has_notch=has_notch)
            settle(control)
            label = ledger.headers[2].view
            with self.subTest(has_notch=has_notch):
                self.assertFalse(label.isHiddenOrHasHiddenAncestor())
                self.assertGreaterEqual(label.bounds().size.width + 1,
                                        label.attributedStringValue().size().width)
                self.assertEqual(ledger.headers[2].text,
                                 'Corners & notch' if has_notch else 'Corners')

if __name__ == '__main__':
    unittest.main()
