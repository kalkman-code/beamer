"""Exercise the mounted editor through the same controls as settings users."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint

import test_qtport_pages as fixture
import tokens


class DesignStageGeometry(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def open_editor(self):
        self.window._select_page("design")
        fixture.settle(self.app)

    def test_all_controls_stay_in_one_editor_across_widths(self):
        self.open_editor()
        window = self.window
        stage = window.design_preview_stage
        controls = (window.design_target_choice, window.design_custom_toggle,
                    window.glow_style_choice.view, window.switch_style_choice.view, window.shake_animation_row,
                    window.colour_module, window.length_module, window.size_module, window.preview_at_row,
                    window.frame_rate_choice.view, window.shuffle_styles_toggle, window.glow_toggle,
                    window.landing_toggle, window.design_follow_choice, window.saved_designs_button)
        for width in (640, 900, 1300, 640):
            with self.subTest(width=width):
                window.resize(width, 900)
                fixture.settle(self.app)
                self.assertTrue(all(stage.isAncestorOf(control) for control in controls))
                picture = window.preview_frame
                self.assertAlmostEqual(picture.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT,
                                       window.effect_preview.height(), delta=1)
                self.assertEqual(picture.width(), window.design_preview_details.width())
                duration, depth = (choice.view for choice in (window.length_choice, window.size_choice))
                self.assertEqual(duration.mapTo(stage, QPoint()).x(), depth.mapTo(stage, QPoint()).x())
                self.assertEqual(duration.width(), depth.width())
                self.assertGreaterEqual(duration.width(), 64)
                for row, menu in ((window.preview_at_row, window.effect_method_choice.view),
                                  (window._page_ledgers['design'].frame_rate, window.frame_rate_choice.view)):
                    self.assertTrue(menu.isVisibleTo(stage))
                    self.assertLessEqual(row.height(), 36)
                    self.assertTrue(row.rect().contains(menu.geometry()))
                rows = tuple(window._page_ledgers['design'].sections[key]
                             for key in ('shuffle', 'on-screen-rate', 'shortcut-arrival'))
                self.assertEqual(len({row.parentWidget() for row in rows}), 1)
                self.assertEqual(len({row.title.mapTo(stage, QPoint()).x() for row in rows}), 1)
                self.assertEqual(len({row.control.mapTo(stage, QPoint()).x() for row in rows}), 1)
                preview_at = picture.mapTo(stage, QPoint())
                timing_at = window.length_module.mapTo(stage, QPoint())
                if width == 640:
                    self.assertGreater(timing_at.y(), preview_at.y())
                else:
                    self.assertGreater(timing_at.x(), preview_at.x() + picture.width())
                scope = window.design_target_choice
                for button in scope.buttons:
                    self.assertTrue(button.isVisibleTo(stage))
                    self.assertTrue(scope.rect().contains(button.geometry()))
                    self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
                self.assertEqual(len(window._page_ledgers["design"].sharing.rows), 1)

    def test_editing_controls_replay_the_selected_moment(self):
        self.open_editor()
        window = self.window
        with mock.patch.object(window.tile_hover, "enter") as enter:
            def check(change, picture):
                enter.reset_mock()
                change()
                enter.assert_called_with(picture, immediate=True)

            def select(choice, value):
                choice.set_value(value)
                choice.view.activated.emit(choice.view.currentIndex())

            styles = window.glow_style_choice
            family = next(name for name, entries in styles._family_entries.items()
                          if not any(key == styles.value for key, *_ in entries))
            check(styles._family_buttons[family].click, window.effect_preview)
            check(lambda: window.length_choice.slider.setValue(115), window.effect_preview)
            check(lambda: window.size_choice.slider.setValue(50), window.effect_preview)
            check(lambda: select(window.effect_method_choice, "corner"), window.effect_preview)
            check(lambda: select(window.frame_rate_choice, "half"), window.effect_preview)
            check(window.design_moment_choice._buttons["shake"].click, window.shake_preview)
            check(window.shake_animation_choice._buttons["cloud-dust"].click, window.shake_preview)
            self.assertEqual(window.shake_preview.animation, "cloud-dust")
            self.assertTrue(window.colour_module.isHidden())
            self.assertFalse(window.length_module.isVisibleTo(window.design_preview_stage))

    def test_link_instead_of_overview_animation_switches(self):
        overview = self.window.overview_page
        for key in ("animation", "shuffle"):
            self.assertNotIn(key, overview.controls)
            self.assertIn(key, overview.links)
        for key, target in (("animation", self.window.glow_toggle), ("shuffle", self.window.shuffle_styles_toggle)):
            self.window.design_moment_choice.set_value("shake")
            self.window._design_moment_changed("shake")
            overview.links[key].click()
            fixture.settle(self.app)
            self.assertEqual(self.window._page, "design")
            self.assertEqual(self.window._design_scope, "crossing")
            self.assertTrue(target.isVisible())


if __name__ == "__main__":
    unittest.main()
