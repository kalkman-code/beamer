"""Audio preferences and controls through the normal offscreen Qt page."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

from app_config import ConfigError
from audio_page import AudioPage
from core.tests.audio_page_fixture import AudioFixture, switch_on_for
import pages_win
import theme
import widgets


class AudioPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        cls.app.setStyleSheet(theme.stylesheet())

    def make_page(self, platform):
        fixture = AudioFixture()
        page = AudioPage(lambda: fixture.settings, fixture.save, platform, service=fixture)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        page.add_media_link(widgets.ActionButton('Route media keys'))
        page.resize(640, 560)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.close)
        return page, fixture

    def test_both_desktop_pages_have_only_the_requested_controls(self):
        switch_on_for(self)
        self.assertEqual(next(row[2] for row in pages_win.PAGES if row[0] == 'audio'), '')
        for platform in ('windows', 'linux'):
            with self.subTest(platform=platform):
                page, fixture = self.make_page(platform)
                main = page.automatic
                self.assertEqual(main.toggle.accessibleName(), 'Hear the computer you control')
                self.assertEqual(main.mic.accessibleName(), 'Use my microphone there')
                self.assertFalse(page.more.is_open)
                self.assertFalse(page.is_mixer_open)
                self.assertTrue(page.switch_panel.isVisible() and page.output_panel.isVisible())
                self.assertTrue(main.mic.isVisible())
                page.open_more()
                self.app.processEvents()
                self.assertTrue(main.toggle.isVisible())
                self.assertEqual(set(page._choices), {'output', 'mic_input', 'capture_app'})
                self.assertEqual(page.output.currentText(), 'System default')
                self.assertEqual(page._choices['mic_input'].currentText(), 'System default')
                self.assertEqual(page._choices['capture_app'].currentText(), 'All apps')
                self.assertTrue(page.mute_local_speaker.isVisible())
                texts = {label.text() for label in page.findChildren(QLabel)}
                for old in ('Audio mode', 'Audio routing', 'Allow sending', 'Destination computer',
                            'Follow input', 'Send and receive at once', 'Allow audio from', 'Allow app audio'):
                    self.assertNotIn(old, texts)
                self.assertFalse(fixture.calls)

    def test_preferences_save_and_a_missing_choice_is_retained(self):
        page, fixture = self.make_page('linux')
        page.open_more()
        page._choices['mic_input'].setCurrentIndex(1)
        page._choices['capture_app'].setCurrentIndex(1)
        page.automatic.mic.click()
        self.assertEqual(fixture.settings['audio_follow']['mic_input'], 'desk-mic')
        self.assertEqual(fixture.settings['audio_follow']['capture_app'], 'music')
        self.assertTrue(fixture.settings['audio_follow']['mic_enabled'])
        fixture.devices['mic_inputs'] = []
        page.refresh()
        self.assertEqual(page._choices['mic_input'].currentData(), 'desk-mic')
        self.assertEqual(page._choices['mic_input'].currentText(), 'Saved choice (unavailable)')

    def test_failed_save_restores_the_switch(self):
        page, fixture = self.make_page('windows')
        def fail(_raw):
            raise ConfigError('Synthetic save failure')
        page._save = fail
        page.automatic.toggle.click()
        self.assertTrue(page.automatic.toggle.isChecked())
        self.assertTrue(fixture.settings['audio_follow']['hear_controlled'])
        self.assertEqual(page.feedback.text(), 'Synthetic save failure')


if __name__ == '__main__':
    unittest.main()
