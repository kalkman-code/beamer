"""Replay the three Design moments through real widgets and production painters."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import test_qtport_pages as fixture
import app_config
import effect_previews
import pages_win


class AnimationJourney(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_replay_changes_real_frames_restarts_and_never_saves(self):
        window = self.window
        crossing = {key for _title, entries in pages_win.style_groups() for key, _name, _detail in entries}
        shortcut = {key for _title, entries in pages_win.switch_groups() for key, _name, _detail in entries}
        self.assertTrue({'circuit_run', 'shadow_handoff'} <= crossing)
        self.assertTrue({'home_fold', 'key_imprint'} <= shortcut)
        self.assertTrue({'cloud-dust', 'firefly-flick'} <= window.shake_animation_choice._buttons.keys())
        window._select_page('design')
        window.glow_style_choice.set_value('beam')
        window.switch_style_choice.set_value('locator')
        window.shake_animation_choice.set_value('cloud-dust')
        window._apply_look()
        output = os.environ.get('BEAMER_NEXTQT_ANIMATIONS')
        clock = 100.0
        with patch.object(effect_previews, 'system_reduced_motion', return_value=False):
            for scope in ('crossing', 'switch', 'shake'):
                QTest.mouseClick(window.design_moment_choice._buttons[scope], Qt.MouseButton.LeftButton)
                fixture.settle(self.app)
                preview = window.shake_preview if scope == 'shake' else window.effect_preview
                self.assertTrue(preview.isVisible())
                self.assertTrue(window.replay_preview.isVisible())
                before = app_config.load_settings(window.config_path)
                with patch.object(window, '_persist', side_effect=AssertionError('Replay saved settings')):
                    with patch.object(effect_previews.time, 'monotonic', return_value=clock):
                        QTest.mouseClick(window.replay_preview, Qt.MouseButton.LeftButton)
                    self.assertIs(window.tile_hover.current, preview)
                    self.assertTrue(window.tile_hover._timer.isActive())
                    started = preview.playing_since
                    frames = []
                    moments = (preview._still_time(), preview._still_time() + .2) if scope == 'crossing' else (.18, .52)
                    for index, elapsed in enumerate(moments):
                        with patch.object(effect_previews.time, 'monotonic', return_value=started + elapsed):
                            frames.append(preview.grab().toImage())
                        self.assertFalse(frames[-1].isNull())
                        if output:
                            destination = Path(output)
                            destination.mkdir(parents=True, exist_ok=True)
                            self.assertTrue(frames[-1].save(str(destination / f'{scope}-{index}.png')))
                    self.assertNotEqual(frames[0], frames[1], scope)
                    coloured = 0
                    for frame in frames:
                        for y in range(frame.height()):
                            for x in range(frame.width()):
                                rgb = frame.pixelColor(x, y).getRgb()[:3]
                                coloured += max(rgb) > 75 and (scope == 'shake' or max(rgb) - min(rgb) > 30)
                    self.assertGreater(coloured, 5, f'{scope} drew no artwork')
                    clock += 10
                    with patch.object(effect_previews.time, 'monotonic', return_value=clock):
                        QTest.mouseClick(window.replay_preview, Qt.MouseButton.LeftButton)
                    self.assertGreater(preview.playing_since, started)
                window.tile_hover.stop()
                self.assertEqual(app_config.load_settings(window.config_path), before)
            window._select_page('crossing')
            fixture.settle(self.app)
            self.assertIsNone(window.tile_hover.current)
            self.assertFalse(window.tile_hover._timer.isActive())
            self.assertFalse(window.preview_loop._timer.isActive())


if __name__ == '__main__':
    unittest.main()
