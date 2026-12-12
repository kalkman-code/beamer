"""Runtime sharing-source refresh keeps Grouped status words neutral."""
import unittest

from PySide6.QtGui import QColor, QPalette
import theme
from core import settings_sync
import test_qtport_pages as fixture


class SharedMarkerRefresh(fixture.QtPortPages):
    def test_source_refresh_keeps_status_words_and_rings_neutral_in_both_appearances(self):
        cfg = self.window._config
        peer = fixture.app_config.load_settings(self.window.config_path)['peers'][0]
        marker = self.window.same_markers['design']
        stamp = 100
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for state, source in (('following', peer['id']), ('here', cfg.machine_id),
                                  ('off', cfg.machine_id), ('following', peer['id'])):
                with self.subTest(appearance=appearance, state=state):
                    stamp += 1
                    cfg.same_on_both = state != 'off'
                    cfg.same_groups = ['design'] if state != 'off' else []
                    held = settings_sync.held_stamps(cfg.same_stamps, cfg.same_set_at, cfg.same_by)
                    held['effect_length'] = (stamp, source)
                    cfg.same_stamps = settings_sync.stored_stamps(held)
                    self.window._same_controls_seen = None
                    self.window._show_same()
                    fixture.settle(self.app)
                    expected = ('Following ' + peer.get('label', peer['name']) if state == 'following'
                                else 'Set here' if state == 'here' else '')
                    self.assertEqual(marker.chip_text.text(), expected)
                    self.assertEqual(marker.chip.isHidden(), state == 'off')
                    self.assertEqual(marker.dot.isHidden(), state != 'following')
                    self.assertEqual(marker.chip_text.palette().color(QPalette.ColorRole.WindowText),
                                     QColor(theme.colour('ink')))
                    self.assertIn('border: 1px solid ' + theme.colour('rule'), marker.chip.styleSheet())
                    self.assertIn('background: ' + theme.colour('signal_dim' if state == 'following' else 'panel'),
                                  marker.chip.styleSheet())


def load_tests(loader, tests, pattern):
    # Only this case, not the inherited QtPortPages tests. As tests.test_grouped_shared_markers,
    # __import__(__name__) returned the tests package, so the name lookup failed.
    return unittest.TestSuite([SharedMarkerRefresh(
        'test_source_refresh_keeps_status_words_and_rings_neutral_in_both_appearances')])
