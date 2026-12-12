import unittest

from core import design_policy, shake_effects


class ShakeEffectTests(unittest.TestCase):
    def test_default_reduced_motion_and_expired_frames_are_plain(self):
        for style, elapsed, reduced in (("standard", 0.1, False),
                                        ("cloud-dust", 0.1, True),
                                        ("firefly-flick", 0.9, False)):
            with self.subTest(style=style, elapsed=elapsed, reduced=reduced):
                self.assertIsNone(shake_effects.frame(style, elapsed, (300, 200), reduced=reduced))

    def test_cloud_dust_frames_fade_and_stay_inside_the_recording_budget(self):
        pen = shake_effects.frame("cloud-dust", 0.24, (300, 200))
        self.assertIsNotNone(pen)
        self.assertGreater(len(pen.ops), 10)
        design_policy.validate_pens((pen,))
        self.assertLessEqual(len(pen.ops), 128)

    def test_firefly_flick_frames_are_finite_and_dark_aware(self):
        pen = shake_effects.frame("firefly-flick", 0.18, (300, 200), dark=False)
        self.assertIsNotNone(pen)
        design_policy.validate_pens((pen,))
        self.assertGreater(len(pen.ops), 10)


if __name__ == "__main__":
    unittest.main()
