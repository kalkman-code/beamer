import unittest
from unittest.mock import patch
from core import effects


class RandomArrivalTests(unittest.TestCase):
    def test_randomise_is_offered_and_resolves_only_visible_effects(self):
        self.assertIn('random', effects.SWITCH_STYLES)
        with patch('core.effects.random.choice', side_effect=lambda values: values[-1]) as choose:
            resolved = effects.switch_effect('random', 'glow')
        ids = {fx.id for fx in choose.call_args.args[0]}
        self.assertEqual(ids, {'locator'} | set(effects.EFFECT_IDS) | set(effects.SWITCH_ONLY_EFFECT_IDS))
        self.assertIn(resolved.id, ids)
