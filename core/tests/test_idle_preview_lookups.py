"""Exercise catalogue idle dispatch without importing AppKit or creating a window."""

import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from core.tests.test_idle_work_budget import load_functions


class NativeView:
    def __init__(self):
        self.native_lookups = []

    def __getattr__(self, name):
        self.native_lookups.append(name)
        raise AttributeError(name)


class IdlePreviewLookupTests(unittest.TestCase):
    def setUp(self):
        self.canvas = load_functions('mac_app/effects_overlay.py', {'EffectsCanvas'},
            dict(AppKit=SimpleNamespace(NSView=NativeView)))['EffectsCanvas']
        self.set_active = load_functions('mac_app/effect_library.py', {'set_active'},
            {}, 'EffectLibrary')['set_active']

    def test_idle_catalogues_do_not_probe_native_selectors_for_undrawn_previews(self):
        for active, expanded, visible in ((False, True, True), (True, False, True),
                                           (True, True, False)):
            with self.subTest(active=active, expanded=expanded, visible=visible):
                canvases = [self.canvas() for _ in range(36)]
                library = SimpleNamespace(active=active, expanded=expanded, clock=None,
                    view=object(), family_cards={index: {'preview': canvas}
                                                for index, canvas in enumerate(canvases)})
                with mock.patch.dict(sys.modules, {
                        'effects_overlay': SimpleNamespace(reduce_motion=lambda: False),
                        'previews': SimpleNamespace(on_screen=lambda _view: visible)}):
                    for _ in range(60):
                        self.set_active(library, active)
                self.assertEqual(sum(len(view.native_lookups) for view in canvases), 0)
                self.assertTrue(all(view.playing_since is None for view in canvases))
                self.assertIsNone(library.clock)

    def test_stopping_releases_each_preview_lease_once(self):
        first, second = self.canvas(), self.canvas()
        lease = first.surface_lease = object()
        clock = mock.Mock()
        library = SimpleNamespace(active=True, expanded=True, clock=clock, view=object(),
            family_cards={'first': {'preview': first}, 'second': {'preview': second}})
        with mock.patch.dict(sys.modules, {
                'effects_overlay': SimpleNamespace(reduce_motion=lambda: False),
                'previews': SimpleNamespace(on_screen=lambda _view: False)}), \
                mock.patch('core.design_policy.SURFACES.release') as release:
            self.set_active(library, False)
            self.set_active(library, False)
        release.assert_called_once_with(lease)
        clock.stop.assert_called_once_with()
        self.assertIsNone(first.surface_lease)
        self.assertIsNone(getattr(second, 'surface_lease', None))
        self.assertEqual(first.native_lookups + second.native_lookups, [])


if __name__ == '__main__':
    unittest.main()
