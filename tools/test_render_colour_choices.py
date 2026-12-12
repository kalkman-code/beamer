"""One-shot native preview ownership, without importing a GUI framework."""

from types import SimpleNamespace
import unittest
from unittest import mock

from core import design_policy
from tools.render_colour_choices import MacRenderer


class MacPreviewLifetimeTests(unittest.TestCase):
    def test_one_shot_previews_release_their_surface_even_when_capture_fails(self):
        pool = design_policy.SurfacePool()
        with mock.patch.object(design_policy, "SURFACES", pool):
            retained = design_policy.SurfaceLease([(16, 16, 1, 1)])
            for style in ("glow", "switch:locator"):
                for failure in (False, True):
                    with self.subTest(style=style, failure=failure):
                        renderer = MacRenderer.__new__(MacRenderer)
                        view = SimpleNamespace(painter=lambda *_: None,
                                               surface_lease=design_policy.SurfaceLease([(180, 84, 2, 2)]),
                                               setFrame_=mock.Mock())
                        factory = mock.Mock(return_value=view)
                        renderer.previews = SimpleNamespace(effect_still=factory, switch_still=factory)
                        renderer.capture = mock.Mock(side_effect=ValueError("capture failed") if failure else None)
                        if failure:
                            with self.assertRaisesRegex(ValueError, "capture failed"):
                                renderer.preview(style, "citron")
                        else:
                            self.assertIs(renderer.preview(style, "citron"), renderer.capture.return_value)
                        self.assertIsNone(view.painter)
                        self.assertIsNone(view.surface_lease)
                        self.assertEqual(pool.used, 16 * 16 * 4)
            self.assertIn(retained, pool.reservations)


if __name__ == "__main__":
    unittest.main()
