"""Grouped Design picks through native events, real disk storage and a fresh reload."""

import json
from types import SimpleNamespace
from unittest import mock

import shell_windows_mac
import test_row_interaction as row_interaction

from core import surprise
from settings_store import SettingsStore, config_to_raw
from test_crossing_page_machines import BEE, Page, token


class DesignPickPersistenceTests(Page):
    def test_different_design_clicks_end_shuffle_and_survive_fresh_store_load(self):
        self.enterContext(mock.patch.object(shell_windows_mac, 'windows', return_value=[]))
        control = self.build([(BEE, token(100), 'Bee', {'side': 'right'})])
        control._select_page('design')
        self.assertTrue(hasattr(control, 'grouped_design_panels'))
        clicker = SimpleNamespace(window=control.window)

        for expected in ('beam', 'aperture'):
            with self.subTest(style=expected):
                control._shuffle_favourites(None)
                control._flush()
                self.assertTrue(SettingsStore(self.store.path).load().crossing['surprise_style'])
                self.assertNotEqual(control.controller.cfg.crossing['glow_style'], expected)

                row_interaction.RowInteractionTests.click(clicker, control.glow_style_select.cells[expected][0])
                control._flush()
                saved = json.loads(self.store.path.read_text())['crossing']
                self.assertEqual(saved['glow_style'], expected)
                for key in ('surprise_style', 'surprise_colour', 'surprise_size', 'surprise_length'):
                    self.assertFalse(saved[key], key)

                fresh = SettingsStore(self.store.path).load()
                self.assertEqual(fresh.crossing['glow_style'], expected)
                self.assertEqual(surprise.roll(fresh.crossing, ('#112233', '#abcdef')), {})
                control._select_page('app')
                control.controller.apply_settings(fresh)
                control._load_shared(config_to_raw(fresh))
                control._select_page('design')
                self.assertEqual(control.glow_style_select.value, expected)
                self.assertFalse(control.shuffle_styles_switch.value)
                self.assertFalse(control.window.isVisible())

    def test_style_click_for_one_crossing_makes_it_custom_and_keeps_the_default(self):
        self.enterContext(mock.patch.object(shell_windows_mac, 'windows', return_value=[]))
        control = self.build([(BEE, token(100), 'Bee', {'side': 'right'})])
        control._select_page('design')
        clicker = SimpleNamespace(window=control.window)
        default_style = control.glow_style_select.value
        target = next(value for value in control._design_target_map if value != 'default')
        control.design_target_select.value = target
        control._design_target_changed(target)
        row_interaction.settle(control.window)
        self.assertFalse(control.design_custom_switch.value)
        self.assertTrue(control.glow_style_select.enabled)

        expected = 'aperture' if default_style != 'aperture' else 'beam'
        row_interaction.RowInteractionTests.click(clicker, control.glow_style_select.cells[expected][0])
        control._flush()
        self.assertTrue(control.design_custom_switch.value)
        self.assertEqual(control.glow_style_select.value, expected)
        saved = json.loads(self.store.path.read_text())['crossing']
        self.assertEqual(saved['glow_style'], default_style)
        peer, way = control._design_target
        from core import crossing_designs
        self.assertTrue(crossing_designs.overridden(saved['crossing_designs'], peer, way))
        self.assertEqual(crossing_designs.resolve(saved, saved['crossing_designs'], peer, way)['glow_style'], expected)

        control.design_target_select.value = 'default'
        control._design_target_changed('default')
        self.assertEqual(control.glow_style_select.value, default_style)
        control.design_target_select.value = target
        control._design_target_changed(target)
        self.assertEqual(control.glow_style_select.value, expected)
        self.assertFalse(control.window.isVisible())
