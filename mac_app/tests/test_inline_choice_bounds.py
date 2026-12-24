"""Long native window titles cannot enlarge the settings page."""
import unittest

import AppKit
import theme
import widgets


class InlineChoiceBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def test_grouped_choice_yields_to_live_body_width_and_restores_its_bound(self):
        from grouped_settings import OptionRow
        from row_controls import detach
        title = 'Synthetic terminal window ' + 'x' * 512
        choice = widgets.MenuChoice([('long', title)], label='Action')
        row = OptionRow('Action', content=choice.view)
        host = AppKit.NSView.alloc().initWithFrame_(((0, 0), (360, 200)))
        host.addSubview_(row.view)
        width = row.view.widthAnchor().constraintEqualToConstant_(360)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()), width])
        for available in (360, 180, 360):
            width.setConstant_(available)
            host.layoutSubtreeIfNeeded()
            choice.view.refresh()
            host.layoutSubtreeIfNeeded()
            self.assertGreaterEqual(choice.popup.bounds().size.width, 80)
            self.assertLessEqual(choice.view.bounds().size.width, row.body.bounds().size.width + 1)
            self.assertEqual(choice.popup.toolTip(), title)
        detach(choice.view)
        widgets.add(row.body, choice.view)
        choice.view.refresh()
        host.layoutSubtreeIfNeeded()
        self.assertTrue(choice.view.grouped_limit.isActive())
        self.assertGreaterEqual(choice.popup.bounds().size.width, 80)
        self.assertLessEqual(choice.view.bounds().size.width, row.body.bounds().size.width + 1)

    def test_the_menu_is_centred_in_its_row(self):
        choice = widgets.MenuChoice([('one', 'One'), ('two', 'Two')], label='Scope')
        host = AppKit.NSView.alloc().initWithFrame_(((0, 0), (300, 30)))
        host.addSubview_(choice.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            getattr(choice.view, edge)().constraintEqualToAnchor_(getattr(host, edge)())
            for edge in ('leadingAnchor', 'topAnchor', 'bottomAnchor')])
        host.layoutSubtreeIfNeeded()
        self.assertLess(choice.popup.frame().size.height, 30)
        aligned = choice.popup.alignmentRectForFrame_(choice.popup.frame())
        self.assertAlmostEqual(AppKit.NSMidY(aligned), 15, delta=.5)

    def test_short_titles_stay_whole_in_a_row_narrower_than_them(self):
        # polish3 #2: in zh_Hans nothing else widens the App page at 300% in a 640 pt window, and
        # the Language and Design pop-ups truncated 'Português (Brasil)' and 'Beamer (Vernier)'.
        import inline_choice
        from grouped_settings import OptionRow
        choice = widgets.MenuChoice([('zh', '简体中文'), ('pt_BR', 'Português (Brasil)')], label='Language')
        row = OptionRow('Language', content=choice.view)
        host = AppKit.NSView.alloc().initWithFrame_(((0, 0), (120, 200)))
        host.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor())])
        # As the page holds a row to its column (settings_ledger.HOLD): the page may scroll sideways.
        width = row.view.widthAnchor().constraintEqualToConstant_(120)
        width.setPriority_(499)
        width.setActive_(True)
        self.assertLessEqual(choice.view._natural_width, inline_choice.MENU_FLOOR)
        for key in ('zh', 'pt_BR'):
            choice.value = key
            host.layoutSubtreeIfNeeded()
            choice.view.refresh()
            host.layoutSubtreeIfNeeded()
            with self.subTest(selected=key):
                drawn = choice.popup.cell().drawingRectForBounds_(choice.popup.bounds()).size.width
                self.assertGreaterEqual(drawn + 1, choice.popup.attributedTitle().size().width)

    def test_long_unselected_and_selected_titles_yield_to_the_page_width(self):
        title = 'Synthetic terminal window ' + 'x' * 512
        choice = widgets.MenuChoice([('short', 'No action'), ('long', title)], label='Action')
        row = widgets.FieldRow('Action', choice.view)
        host = AppKit.NSView.alloc().initWithFrame_(((0, 0), (360, 200)))
        host.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
        ])
        width = row.view.widthAnchor().constraintEqualToConstant_(360)
        width.setPriority_(499)
        width.setActive_(True)
        for key in ('short', 'long'):
            choice.value = key
            host.layoutSubtreeIfNeeded()
            with self.subTest(selected=key):
                self.assertLessEqual(row.view.frame().size.width, 361)
                self.assertLessEqual(choice.view.frame().size.width, 361)
                self.assertEqual(choice.popup.itemAtIndex_(1).title(), title)
                self.assertEqual(choice.popup.itemAtIndex_(1).toolTip(), title)
                self.assertEqual(choice.popup.toolTip(), 'No action' if key == 'short' else title)

    def test_translated_choices_keep_full_metadata_inside_the_allocated_row(self):
        labels = ('No action', 'Fenêtre de terminal : Synthetic terminal',
                  'Passa a un altro computer (ultimo passaggio; non disponibile)')
        choice = widgets.MenuChoice(list(enumerate(labels)), label='Action')
        row = widgets.FieldRow('Action', choice.view)
        host = AppKit.NSView.alloc().initWithFrame_(((0, 0), (463, 200)))
        host.addSubview_(row.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            row.view.leadingAnchor().constraintEqualToAnchor_(host.leadingAnchor()),
            row.view.topAnchor().constraintEqualToAnchor_(host.topAnchor()),
        ])
        width = row.view.widthAnchor().constraintEqualToConstant_(463)
        width.setPriority_(499)
        width.setActive_(True)
        for index in range(len(labels)):
            choice.value = index
            host.layoutSubtreeIfNeeded()
            with self.subTest(label=labels[index]):
                self.assertLessEqual(row.view.frame().size.width, 464)
                self.assertLessEqual(choice.view.frame().size.width, row.view.frame().size.width + 1)
                self.assertEqual(choice.popup.titleOfSelectedItem(), labels[index])
                self.assertEqual(choice.popup.toolTip(), labels[index])
                self.assertEqual(choice.popup.accessibilityValue(), labels[index])
                self.assertEqual(choice.popup.cell().lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)
                for item, label in zip(choice.popup.itemArray(), labels):
                    self.assertEqual(item.title(), label)
                    self.assertEqual(item.toolTip(), label)


if __name__ == '__main__':
    unittest.main()
