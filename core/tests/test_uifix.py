import unittest
from core import effects, feature_flags


class UIFixTests(unittest.TestCase):
    def test_saved_live_portals_on_is_inert(self):
        for saved in (True, False, None):
            self.assertFalse(feature_flags.live_portals_enabled(saved))

    def test_shared_pace_formatter(self):
        for value, expected in ((1.7861673810840708, '1.79'), (1, '1'),
                                (.25, '0.25'), (2.5, '2.5')):
            self.assertEqual(effects.format_pace(value), expected)
