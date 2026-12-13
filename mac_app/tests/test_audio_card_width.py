"""The mounted Audio cards fill the page column in an unordered synthetic AppKit window."""

import unittest

TWO_LINES = 40


class AudioCardWidthTests(unittest.TestCase):
    def labels(self, view):
        import AppKit

        if view.isHidden():
            return
        if isinstance(view, AppKit.NSTextField):
            if str(view.stringValue()).strip():
                yield view
            return
        for child in view.subviews():
            yield from self.labels(child)

    def test_cards_fill_the_column(self):
        from mac_app.tests import design_offscreen as fixture
        from core.audio_approval import ApprovalState
        from core.tests.audio_page_fixture import AudioFixture, PEER, switch_on_for
        switch_on_for(self)

        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._select_page('audio')
        page = control.audio_page

        for state in ('live', 'incoming-approval'):
            service = AudioFixture()
            if state == 'live':
                service.active()
            else:
                service.states[PEER] = ApprovalState('incoming', request='their-request')
            page._settings = lambda: service.settings
            page._save = service.save
            page._service = page.automatic.service = service
            for width in (640, 900, 1200):
                with self.subTest(state=state, width=width):
                    control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                    page.refresh()
                    fixture.settle(control.window)
                    self.assertEqual(page.automatic.incoming.view.isHidden(), state == 'live')
                    column = page.view.superview().frame().size.width
                    # A collapsed column must not pass by matching a collapsed card.
                    self.assertGreater(column, 500)
                    cards = [page.switch_panel.panel, page.output_panel.panel,
                             page.mic_panel.panel, page._more_panel.panel]
                    if state == 'incoming-approval':
                        cards.append(page.automatic.panel)
                    for card in cards:
                        self.assertAlmostEqual(card.frame().size.width, column, delta=2)
                    for label in self.labels(page.switch_panel.panel):
                        self.assertLessEqual(label.frame().size.height, TWO_LINES, str(label.stringValue()))
                    right = page.automatic.mic.view.convertRect_toView_(
                        page.automatic.mic.view.bounds(), page.mic_panel.panel)
                    self.assertLess(column - (right.origin.x + right.size.width), 24)


if __name__ == '__main__':
    unittest.main()
