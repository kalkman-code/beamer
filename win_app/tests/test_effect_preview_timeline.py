import os
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from PySide6.QtCore import QCoreApplication, QEvent, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

import effect_previews
import motion
import theme
from core import design_policy, effects


class EffectPreviewTimelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _frame_at(self, picture, now, playing_since=None, reduced=False):
        picture.resize(180, effect_previews.STILL_HEIGHT)
        picture.playing_since = playing_since
        picture._image = None
        frames = []
        picture._paint_still = lambda _painter, t, still=False: frames.append((t, still))
        with patch.object(effect_previews.time, "monotonic", return_value=now), \
                patch.object(effect_previews, "system_reduced_motion", return_value=reduced), \
                patch.object(effect_previews, "QPainter"):
            picture.paintEvent(None)
        return frames[-1]

    def _rocket_preview(self):
        window = QWidget()
        column = QVBoxLayout(window)
        picture = effect_previews.LibraryPreview("rocket_spark", ("#5fd4f4",))
        column.addWidget(picture)
        window.resize(300, 220)
        window.show()
        self.app.processEvents()
        hover = effect_previews.TileHover(Mock(), window)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.addCleanup(design_policy.SURFACES.release, picture)
        self.addCleanup(hover._timer.stop)
        return window, picture, hover

    def test_rocket_still_survives_late_hover_exit_and_an_interrupted_fade(self):
        with patch.object(effect_previews, "system_reduced_motion", return_value=False), \
                patch.object(motion, "reduced", return_value=False):
            window, picture, hover = self._rocket_preview()
            resting = picture.grab().toImage()
            self.assertFalse(resting.isNull())
            with patch.object(effect_previews.time, "monotonic", return_value=100.0):
                hover.enter(picture)
            with patch.object(effect_previews.time, "monotonic", return_value=103.8):
                self.assertNotEqual(picture.grab().toImage(), resting)
                hover.stop()
                self.assertIsNotNone(picture._motion_ghost)
                self.assertIsNone(picture.graphicsEffect())
                self.assertEqual(picture.grab().toImage(), resting)
                hover.enter(picture)
                hover.stop()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
            self.assertIsNone(picture._motion_ghost)
            self.assertIsNone(picture.playing_since)
            self.assertEqual(picture.grab().toImage(), resting)

    def test_rocket_still_returns_after_playback_shutdown_and_hover_exit(self):
        with patch.object(effect_previews, "system_reduced_motion", return_value=False), \
                patch.object(motion, "reduced", return_value=False):
            window, picture, hover = self._rocket_preview()
            resting = picture.grab().toImage()
            self.assertFalse(resting.isNull())
            picture._frame_budget.observe = lambda _seconds: setattr(picture._frame_budget, "rate", 0)
            with patch.object(effect_previews.time, "monotonic", return_value=100.0):
                hover.enter(picture)
            with patch.object(effect_previews.time, "monotonic", return_value=103.8):
                picture.grab()
                hover._tick()
                hover.stop()
            self.app.processEvents()
            self.assertEqual(picture._frame_budget.rate, 0)
            self.assertIsNone(picture.playing_since)
            self.assertFalse(picture._still_failed)
            self.assertEqual(picture.grab().toImage(), resting)

    def test_crossing_preview_stays_on_its_canonical_still_until_hover_intent_expires(self):
        picture = effect_previews.EffectStill("rupture", ("#ff0000",))
        with patch.object(effects, "still_time", return_value=1.9):
            idle = self._frame_at(picture, 100.0)
            intent = self._frame_at(picture, 100.05, playing_since=100.1)
        self.assertEqual(idle, (1.9, True))
        self.assertEqual(intent, (1.9, True))

    def test_crossing_preview_starts_at_approach_zero_then_uses_live_elapsed_time(self):
        picture = effect_previews.EffectStill("rupture", ("#ff0000",))
        with patch.object(effects, "still_time", return_value=1.9):
            approach = self._frame_at(picture, 100.15, playing_since=100.1)
            live = self._frame_at(picture, 100.8, playing_since=100.1)
        self.assertAlmostEqual(approach[0], 0.05)
        self.assertFalse(approach[1])
        self.assertAlmostEqual(live[0], 0.7)
        self.assertFalse(live[1])

    def test_reduced_motion_returns_to_the_canonical_still_during_playback(self):
        picture = effect_previews.EffectStill("rupture", ("#ff0000",))
        with patch.object(effects, "still_time", return_value=1.9):
            frame = self._frame_at(picture, 100.8, playing_since=100.1, reduced=True)
        self.assertEqual(frame, (1.9, True))

    def test_switch_preview_continues_from_its_existing_still(self):
        picture = effect_previews.SwitchStill("match", "rupture", ("#ff0000",))
        with patch.object(effects, "still_time", return_value=0.8):
            frame = self._frame_at(picture, 100.3, playing_since=100.1)
        self.assertAlmostEqual(frame[0], 1.0)
        self.assertFalse(frame[1])

    def test_reduced_motion_keeps_a_switch_on_its_canonical_still(self):
        picture = effect_previews.SwitchStill("match", "rupture", ("#ff0000",))
        with patch.object(effects, "still_time", return_value=0.8):
            frame = self._frame_at(picture, 100.3, playing_since=100.1, reduced=True)
        self.assertEqual(frame, (0.8, True))

    def test_specimen_screens_use_the_card_ground_while_live_scenes_keep_the_dark_ground(self):
        original_appearance = theme.is_dark()
        theme.set_dark(False)
        ground = theme.colour("ground")
        view = QRectF(0, 0, 200, 100)

        def render(scene):
            image = QImage(200, 100, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            effect_previews.paint_scene(painter, QRectF(0, 0, 200, 100), view, scene, 11, False)
            painter.end()
            return image

        scene = {"screens": [(0, 0, 200, 100, "mac")], "pens": [], "pointer": None, "notch": None}
        try:
            specimen = render(dict(scene, seam=(100, 0, 100, 100)))
            self.assertEqual(specimen.pixelColor(50, 50), ground)
            # The seam is the monitor frames' edge line, so the two screens read as two.
            self.assertEqual(specimen.pixelColor(100, 50), QColor(theme.colour("edge")))
            self.assertEqual(render(scene).pixelColor(50, 50), QColor(effects.PREVIEW_TILE_GROUND))
        finally:
            theme.set_dark(original_appearance)

    def _render_stage(self, style, place, width, t, show=True, strip=False):
        picture = effect_previews.LibraryPreview(style, ("#5fd4f4", "#f45fa8"))
        picture.set_place(place)
        picture.resize(width, 180)
        original = effect_previews.paint_scene

        def paint(painter, rect, view, scene, pointer_size, labels=True):
            if strip == "pens":
                scene = dict(scene, pens=[])
            elif strip:
                scene = dict(scene, notch=None, pens=[], pointer=None)
            original(painter, rect, view, scene, pointer_size, show)

        image = QImage(width, 180, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        with patch.object(effect_previews, "paint_scene", paint), \
                patch.object(effect_previews, "system_reduced_motion", return_value=False):
            picture._paint_still(painter, t, still=False)
        painter.end()
        return image

    @staticmethod
    def _changed(a, b):
        return {(x, y) for y in range(a.height()) for x in range(a.width())
                if a.pixel(x, y) != b.pixel(x, y)}

    def test_notch_label_stays_fully_visible_clear_of_the_notch_art(self):
        original_appearance = theme.is_dark()
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                for width in (360, 522, 700, 960):
                    for style in ("circuit_run", "dissolve", "beam", "glow", "rocket_spark"):
                        for t in (2.5, 3.0, 3.6, 4.4):
                            with self.subTest(dark=dark, width=width, style=style, t=t):
                                whole = self._changed(self._render_stage(style, "notch", width, t, True),
                                                      self._render_stage(style, "notch", width, t, False))
                                bare = self._changed(self._render_stage(style, "notch", width, t, True, strip=True),
                                                     self._render_stage(style, "notch", width, t, False, strip=True))
                                self.assertGreater(len(bare), 40)
                                self.assertEqual(len(bare - whole), 0, "label pixels hidden by the notch art")
        finally:
            theme.set_dark(original_appearance)

    def test_quiet_edge_styles_draw_a_readable_effect_mid_play_at_both_stage_sizes(self):
        original_appearance = theme.is_dark()
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                for width in (360, 522):
                    for style in ("rocket_spark", "rule", "circuit_run", "pipe_pop", "thread"):
                        for t in (1.0, 1.4, 2.0):
                            with self.subTest(dark=dark, width=width, style=style, t=t):
                                drawn = self._changed(self._render_stage(style, "edge", width, t, False),
                                                      self._render_stage(style, "edge", width, t, False, strip="pens"))
                                self.assertGreaterEqual(len(drawn), 200)
        finally:
            theme.set_dark(original_appearance)


if __name__ == "__main__":
    unittest.main()
