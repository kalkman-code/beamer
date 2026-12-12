import unittest
import copy
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from unittest import mock
from core import effects
from win_app.tests import test_settings_layout_acceptance as acceptance


class DeskSmallTests(unittest.TestCase):
    setUpClass = acceptance.SettingsLayoutAcceptance.__dict__['setUpClass']
    setUp = acceptance.SettingsLayoutAcceptance.setUp
    tearDown = acceptance.SettingsLayoutAcceptance.tearDown
    settle = acceptance.SettingsLayoutAcceptance.settle

    def test_map_sizing_uses_settings_and_the_layout_save_path(self):
        window = self.window
        canvas = window.atlas_canvas
        peer = next(key for key in canvas.tiles if key != canvas._own_id())
        self.assertTrue(canvas._can_resize(peer))
        self.assertGreater(window.display_size_machine.count(), 0)
        with mock.patch.object(window, '_layout_dropped') as saved:
            window._resize_display(1)
        tiles, selected = saved.call_args.args
        self.assertGreater(tiles[selected]['w'], window.atlas_canvas.tiles[selected]['w'])

    def test_family_gallery_fills_each_row_before_starting_the_next(self):
        library = self.window.glow_style_choice
        library.family_area.resize(800, 500)
        library._layout_family_cards()
        columns, visible, _selected = library._family_layout_key
        positions = library._family_grid_positions
        self.assertEqual(len(positions), len(visible))
        for _title, families in library._family_sections:
            rows = {}
            for name, _entries in families:
                if name in positions:
                    rows.setdefault(positions[name][0], []).append(name)
            sizes = [len(rows[row]) for row in sorted(rows)]
            if sizes:
                self.assertLessEqual(max(sizes), columns)
                self.assertEqual(sizes[:-1], [columns] * (len(sizes) - 1))

    def test_settings_resize_preserves_a_peer_origin_near_a_drag_snap_position(self):
        import app_config
        window = self.window
        own = window._config.machine_id
        peer = next(key for key in window.atlas_canvas.tiles if key != own)
        tiles = {own: dict(x=0, y=0, w=160, h=100), peer: dict(x=165, y=2, w=160, h=100)}
        settings = app_config.load_settings(window.config_path)
        settings['layout'] = copy.deepcopy(tiles)
        app_config.write_settings(window.config_path, settings)
        window._config.layout = copy.deepcopy(tiles)
        window.atlas_canvas.tiles = copy.deepcopy(tiles)
        window._refresh_display_sizes()
        window.display_size_machine.setCurrentIndex(window.display_size_machine.findData(peer))
        window._resize_display(1)
        saved = app_config.load_settings(window.config_path)['layout'][peer]
        self.assertEqual((saved['x'], saved['y']), (165, 2))
        self.assertEqual((saved['w'], saved['h']), (180, 112))

    def test_random_preview_keeps_one_sample_across_frames(self):
        preview = self.window.effect_preview
        preview.set_effect('random', 'glow', True)
        with mock.patch.object(effects, 'switch_effect', wraps=effects.switch_effect) as choose:
            first = preview._resolved_switch_effect()
            self.assertIs(preview._resolved_switch_effect(), first)
            self.assertEqual(choose.call_count, 1)

    def test_inspector_resolves_the_new_selection_before_naming_its_preview(self):
        window = self.window
        window._design_scope = 'switch'
        window.switch_style_choice.value = 'random'
        window.effect_preview.set_effect('locator', 'glow', True)
        window.effect_preview._switch_effect_key = None
        chosen = effects.CLASSIC['aperture']
        with mock.patch.object(effects, 'switch_effect', side_effect=lambda choice, _crossing:
                               chosen if choice == 'random' else effects.LOCATOR):
            window._reflect_look()
        self.assertEqual(window.effect_preview.effect_id, 'random')
        self.assertEqual(window.effect_name.text(), chosen.name)
        import os
        import platform_parts
        if platform_parts.WAYLAND and (not os.environ.get('DISPLAY') or window._effects_failed):
            # Wayland does not let Beamer draw at the screen edges, so the note says so instead of the blurb.
            self.assertIn('On Wayland', window.effect_note.text())
        else:
            self.assertIn(chosen.blurb, window.effect_note.text())

    def test_local_home_disk_readout_is_present(self):
        self.assertIn('Home disk', self.window.machines.local_disk.text())
