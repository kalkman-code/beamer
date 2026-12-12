"""App choices remain labelled, reachable and persistent in an offscreen window."""

import json
import unittest

from PySide6.QtWidgets import QLabel
from core import i18n
import app_config
import theme
from win_app.tests import test_settings_ledger as fixture


class AppControlsTests(unittest.TestCase):
    setUpClass = classmethod(fixture.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(fixture.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = fixture.SettingsLedgerJourneys.setUp
    tearDown = fixture.SettingsLedgerJourneys.tearDown
    settle = fixture.SettingsLedgerJourneys.settle

    def test_app_choices_stay_labelled_and_inside_the_page_at_every_width(self):
        window = self.window
        window._select_page("app")
        page = window._page_ledgers["app"]
        before = json.loads(self.path.read_text())
        for dark in (False, True):
            theme.set_dark(dark)
            for width in (640, 720, 900, 1440):
                window.resize(width, 900)
                self.settle()
                for title, choice in (("Language", window.language_choice),
                                      ("Settings text and controls size", window.window_size_choice)):
                    with self.subTest(dark=dark, width=width, title=title):
                        self.assertTrue(choice.isVisibleTo(page))
                        self.assertEqual(choice.accessibleName(), title)
                        self.assertGreater(choice.width(), 20)
                        self.assertGreater(choice.height(), 10)
                        self.assertLessEqual(choice.width(), page.width())
                        self.assertTrue(any(label.text() == title and label.isVisibleTo(page)
                                            for label in page.findChildren(QLabel)))
        self.assertEqual(json.loads(self.path.read_text()), before)

    def test_every_language_choice_saves_and_survives_page_changes(self):
        window = self.window
        window._select_page("app")
        choice = window.language_choice
        self.assertEqual([choice.itemData(n) for n in range(choice.count())],
                         ["auto", *i18n.LANGUAGES])
        for index in range(choice.count()):
            with self.subTest(language=choice.itemData(index)):
                choice.setCurrentIndex(index)
                self.settle()
                self.assertEqual(app_config.load_config(self.path).language, choice.currentData())
                window._select_page("features")
                window._select_page("app")
                self.settle()
                self.assertEqual(choice.currentIndex(), index)
                self.assertTrue(choice.isVisibleTo(window._page_ledgers["app"]))
