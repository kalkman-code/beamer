"""A peer's name reaches the status line, the machines list, the settings file and the log
unescaped, so a name from a hello or a beacon carries no control or bidi characters."""

import unittest

from core import pairing, protocol


class PeerNameTests(unittest.TestCase):
    def test_ordinary_names_pass(self):
        for name in ("Lab's Mac", "Studio PC 2", "Büro-Laptop", "工作站", "Dev \U0001F468‍\U0001F4BB", "a" * 48):
            with self.subTest(name=name):
                self.assertTrue(protocol.valid_name(name))
                self.assertTrue(pairing._name_ok(name))

    def test_control_and_bidi_characters_are_refused(self):
        for name in ("Bee\n2026-10-28 INFO forged line", "Bee\r", "Bee\x00", "Bee\x1b[31m", "‮exe.cod", "⁦Bee⁩",
                     "Bee\ud800", "", "a" * 49, 7):
            with self.subTest(name=repr(name)):
                self.assertFalse(protocol.valid_name(name))
                self.assertFalse(pairing._name_ok(name))


if __name__ == "__main__":
    unittest.main()
