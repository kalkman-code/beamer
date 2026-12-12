"""Runtime sharing-source refresh keeps Grouped status words neutral."""
import AppKit
import Quartz
import settings_store
import theme
from core import settings_sync
import test_same_on_both as fixture


class SharedMarkerRefresh(fixture.SameOnBothTests):
    def test_source_refresh_keeps_status_words_and_rings_neutral_in_both_appearances(self):
        self.pair_sources(fixture.PEER)
        marker = self.window.same_markers['design']
        stamp = 100
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for state, source in (('following', fixture.PEER), ('here', self.window.own_id()),
                                  ('off', self.window.own_id()), ('following', fixture.PEER)):
                with self.subTest(appearance=appearance, state=state):
                    stamp += 1
                    raw = settings_store.config_to_raw(self.window.controller.cfg)
                    raw.update(same_on_both=state != 'off', same_groups=['design'] if state != 'off' else [])
                    held = settings_sync.held_stamps(raw['same_stamps'], raw['same_set_at'], raw['same_by'])
                    held['effect_length'] = (stamp, source)
                    raw['same_stamps'] = settings_sync.stored_stamps(held)
                    self.window.controller.apply_settings(self.store.save(raw))
                    self.window._show_same()
                    expected = 'Following Paired test PC' if state == 'following' else 'Set here' if state == 'here' else ''
                    self.assertEqual(marker.words.text, expected)
                    self.assertEqual(marker.chip.isHidden(), state == 'off')
                    self.assertEqual(marker.dot.isHidden(), state != 'following')
                    if expected:
                        colour, _ = marker.words.view.attributedStringValue().attribute_atIndex_effectiveRange_(
                            AppKit.NSForegroundColorAttributeName, 0, None)
                        colour = colour.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                        neutral = theme.colour('ink').colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                        self.assertEqual((colour.redComponent(), colour.greenComponent(), colour.blueComponent()),
                                         (neutral.redComponent(), neutral.greenComponent(), neutral.blueComponent()))
                    self.assertTrue(Quartz.CGColorEqualToColor(marker.chip.layer().borderColor(), theme.cg('rule')))
                    self.assertTrue(Quartz.CGColorEqualToColor(marker.chip.layer().backgroundColor(),
                        theme.cg('signal_dim' if state == 'following' else 'panel')))
        self.assertFalse(self.window.window.isVisible())


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromName(
        'test_source_refresh_keeps_status_words_and_rings_neutral_in_both_appearances',
        SharedMarkerRefresh)
