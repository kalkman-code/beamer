import unittest

from core.settings_catalogue import SearchEntry, search_settings


class SettingsSearchTests(unittest.TestCase):
    def test_matches_all_words_across_labels_and_normalises_keystrokes(self):
        wake = SearchEntry('advanced', 'connection', 'Connection settings', 'Wake-on-LAN', ('MAC address',))
        shortcut = SearchEntry('crossing', 'desktop-shortcuts', 'Return home', 'Control + Alt + H', ())
        self.assertEqual(search_settings([wake, shortcut], 'wake mac'), [wake])
        self.assertEqual(search_settings([wake, shortcut], 'ctrl+alt+h'), [shortcut])
        self.assertEqual(search_settings([wake, shortcut], 'unfindable'), [])
        self.assertEqual(search_settings([wake, shortcut], '   '), [])

    def test_localised_labels_are_searchable_and_title_matches_come_first(self):
        entries = [SearchEntry('app', 'other', 'Other', 'Clipboard', ()),
                   SearchEntry('transfers', 'clipboard', 'Clipboard', 'Share', ('Zwischenablage',))]
        self.assertEqual(search_settings(entries, 'clipboard')[0], entries[1])
        self.assertEqual(search_settings(entries, 'zwischenablage'), [entries[1]])
