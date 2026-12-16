import unittest
from unittest import mock
from mac_app.tests.design_offscreen import offscreen_control_window
from core import effects


class DeskSmallTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)

    def test_map_sizing_uses_settings_and_persists_through_layout_transaction(self):
        control = self.control
        self.assertTrue(control.atlas_canvas._can_resize(control.own_id()))
        self.assertEqual(control.display_size_select.accessibilityLabel(), 'Computer display size')
        self.assertTrue(control.display_size_select.isDescendantOf_(control.map_display_size_row.view))
        with mock.patch.object(control, '_atlas_layout_changed') as saved:
            control._resize_display(1)
        tiles, selected = saved.call_args.args
        self.assertGreater(tiles[selected]['w'], control.atlas_canvas.tiles[selected]['w'])

    def test_visible_family_catalogue_is_four_columns_at_sufficient_width(self):
        gallery = self.control.glow_style_select
        gallery.arrange(584)
        self.assertEqual(gallery.columns, 4)
        self.assertTrue(gallery.visible_keys)

    def test_random_inspector_keeps_one_sample_across_refreshes(self):
        control = self.control
        control.style_for_select.value = 'switch'
        control.switch_style_select.value = 'random'
        with mock.patch.object(effects, 'switch_effect', wraps=effects.switch_effect) as choose:
            first = control._displayed_effect()
            self.assertIs(control._displayed_effect(), first)
            self.assertEqual(choose.call_count, 1)

    def test_computers_display_local_home_disk_without_path(self):
        self.control.panel.refresh()
        self.assertIn('Home disk', self.control.panel.own_disk_note.view.stringValue())
