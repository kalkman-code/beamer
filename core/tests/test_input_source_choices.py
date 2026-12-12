"""Pure presentation rules: a saved missing source must never become Automatic."""

import unittest

from core import input_sources, protocol


class SourceChoices(unittest.TestCase):
    def test_choices_include_local_and_automatic_and_keep_missing_selection(self):
        peer = protocol.id_text(bytes(range(16)))
        missing = protocol.id_text(bytes(range(16, 32)))
        choices = input_sources.choices([
            {"id": peer, "name": "Desk", "token": "synthetic", "platform": "windows"},
        ], [missing], local_label="This Mac")
        self.assertEqual(choices[:2], [("", "Automatic"), ("local", "This Mac")])
        self.assertIn((peer, "Desk"), choices)
        self.assertIn((missing, "Unavailable source"), choices)

    def test_phone_is_not_offered_as_an_independent_desktop_source(self):
        peer = protocol.id_text(bytes(range(16)))
        choices = input_sources.choices([
            {"id": peer, "name": "Phone", "token": "synthetic", "platform": "android", "port": 0},
        ], [])
        self.assertNotIn(peer, [value for value, _ in choices])

    def test_summary_names_each_live_source_and_local_category(self):
        self.assertEqual(input_sources.summary("B", None, lambda peer: "Desk"),
                         "Keyboard from Desk; mouse here")
        self.assertEqual(input_sources.summary("B", "C", lambda peer: {"B": "Laptop", "C": "Desk"}[peer]),
                         "Keyboard from Laptop; mouse from Desk")
