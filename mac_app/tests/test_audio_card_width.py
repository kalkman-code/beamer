"""The mounted Audio cards fill the page column in an unordered synthetic AppKit window."""

import unittest
from unittest.mock import patch

TWO_LINES = 40


class AudioCardWidthTests(unittest.TestCase):
    def test_mixer_controls_fit_long_titles_at_minimum_width_and_after_resize(self):
        from mac_app.tests import design_offscreen as fixture
        from core.tests.audio_page_fixture import AudioFixture, PEER, PEER_TWO, switch_on_for
        from core.i18n import tr

        switch_on_for(self)
        translations = {
            'Unmute send': 'Stummschaltung der Übertragung aufheben',
            'Unmute all': 'Stummschaltung aller Computer aufheben',
            'Unmute here': 'Stummschaltung hier aufheben',
            'Shared apps only': 'Nur freigegebene Anwendungen',
        }

        def translate(message):
            return translations.get(message, tr(message))

        self.enterContext(patch('audio_page.tr', translate))
        self.enterContext(patch('core.audio_page_model.tr', translate))
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        control._select_page('audio')
        page = control.audio_page
        service = AudioFixture()
        service.settings['peers'].append(dict(id=PEER_TWO, name='Office PC', platform='windows', in_use=True))
        page._settings = lambda: service.settings
        page._save = service.save
        page._service = page.automatic.service = service
        page.set_local_route(PEER)
        page.set_local_mix(muted=True, mute_shared_here=True)
        page.set_app_route('music', name='Music', play_on=PEER, muted=True, local_muted=True)
        page.set_output_mix(muted=True, limit=80, only=PEER)
        page.set_mixer_open(True)
        page.open_more()

        for width in (640, 900, 640):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                fixture.settle(control.window)
                self.assertFalse(control.window.isVisible())
                local = page.local_row
                music = page._programme_rows['music']
                self.assertEqual(local.mute_button.view.title(), translations['Unmute send'])
                for row in (local, *page._peer_rows.values(), page._master, music):
                    views = (row.meter, row.slider, row.volume_label.view, row.mute_button.view)
                    rects = [view.convertRect_toView_(view.bounds(), page.view) for view in views]
                    for view, rect in zip(views, rects):
                        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                        self.assertGreater(rect.size.width, 0)
                        self.assertGreaterEqual(rect.origin.x, 0)
                        self.assertLessEqual(fixture.AppKit.NSMaxX(rect), page.view.bounds().size.width)
                    for left, right in zip(rects, rects[1:]):
                        self.assertLessEqual(fixture.AppKit.NSMaxX(left), right.origin.x)
                    if row is not music:
                        self.assertAlmostEqual(row.slider.frame().size.width, local.slider.frame().size.width,
                                               delta=1)
                for button in (local.mute_button, local.local_mute_button, local.mixer_button,
                               music.mute_button, music.local_mute_button, page.master_mute_button):
                    view = button.view
                    box = view.cell().drawingRectForBounds_(view.bounds())
                    ink = view.attributedTitle().boundingRectWithSize_options_(
                        (box.size.width, 10000), fixture.AppKit.NSStringDrawingUsesLineFragmentOrigin)
                    self.assertLessEqual(ink.size.height, box.size.height + 1, button.title)
                    self.assertLessEqual(ink.size.width, box.size.width + 1, button.title)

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
