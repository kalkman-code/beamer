"""Exercise a real settings window without ordering it or starting input capture."""

import cProfile
import io
import json
import os
import pstats
import time
import unittest
from unittest import mock

from mac_app.tests import test_appearance as appearance
import theme
import AppKit
import Quartz
import widgets
import motion
from tools.page_switch_benchmark import instructions

CHOICE_WORK = {"app": 2230, "design": 2890, "crossing": 1500}
ALLOWANCE = 1.25


class InheritedThemeTile(widgets.Pressable):
    pass


class ThemeTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        appearance.WindowAppearanceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        appearance.WindowAppearanceTests.tearDownClass.__func__(cls)

    def test_complete_choice_and_paint_stays_within_its_work(self):
        window = self.window
        window._apply_appearance("dark")
        page_ids = {key: id(page) for key, page in window.pages.items()}
        cross_fade = motion.cross_fade

        def on_screen_fade(view):
            with mock.patch.object(motion, "live", return_value=True):
                cross_fade(view)

        for page in ("app", "design", "crossing"):
            window._select_page(page)
            content = window.window.contentView()
            content.layoutSubtreeIfNeeded()
            bitmap = content.bitmapImageRepForCachingDisplayInRect_(content.bounds())
            content.cacheDisplayInRect_toBitmapImageRep_(content.bounds(), bitmap)
            for choice in ("light", "dark"):
                profile = cProfile.Profile() if os.environ.get("BEAMER_THEME_PROFILE") else None
                with mock.patch.object(window.previews, "_hold", wraps=window.previews._hold) as images, \
                        mock.patch.object(window, "_select_page", wraps=window._select_page) as reloads, \
                        mock.patch.object(motion, "cross_fade", side_effect=on_screen_fade), \
                        self.assertLogs(window.logger, level="INFO") as phases:
                    start, before = time.perf_counter(), instructions()
                    if profile:
                        profile.enable()
                    window._appearance_chosen(choice)
                    transition = content.layer().animationForKey_("transition")
                    self.assertIsNotNone(transition)
                    fade_seconds = transition.duration()
                    content.cacheDisplayInRect_toBitmapImageRep_(content.bounds(), bitmap)
                    if profile:
                        profile.disable()
                    elapsed, work = time.perf_counter() - start, (instructions() - before) / 1e6
                if profile:
                    output = io.StringIO()
                    pstats.Stats(profile, stream=output).sort_stats("cumulative").print_stats(18)
                    print(output.getvalue())
                print("THEME_TIMING", json.dumps({"page": page, "choice": choice, "seconds": elapsed, "million_instructions": work,
                                                 "fade_seconds": fade_seconds,
                                                 "completion_upper_bound": elapsed + fade_seconds,
                                                 "preview_renders": images.call_count,
                                                 "page_reloads": reloads.call_count}))
                timing_logs = [line for line in phases.output if "theme timing " in line]
                self.assertEqual(len(timing_logs), 1)
                print(timing_logs[0])
                with self.subTest(page=page, choice=choice):
                    self.assertEqual(theme.is_dark(), choice == "dark")
                    self.assertEqual(reloads.call_count, 0)
                    self.assertLessEqual(work, CHOICE_WORK[page] * ALLOWANCE)
                    self.assertLessEqual(fade_seconds, 0.2)
                    self.assertFalse(window.window.isVisible())
        self.assertEqual(page_ids, {key: id(page) for key, page in window.pages.items()})

    def test_detached_tints_and_inherited_control_colours_follow_the_palette(self):
        detached = Quartz.CAGradientLayer.layer()
        theme.tint(detached, colours=["panel", "ground"], border="signal")
        theme.tint(detached, background="well")
        theme.tint(detached, border=None)
        root = AppKit.NSView.alloc().initWithFrame_(((0, 0), (100, 100)))
        tile = InheritedThemeTile.alloc().initWithFrame_(((0, 0), (50, 50)))
        tile.setWantsLayer_(True)
        tile.set_tile_state(selected=True, hovered=False)
        root.addSubview_(tile)
        hidden = InheritedThemeTile.alloc().initWithFrame_(((0, 0), (50, 50)))
        hidden.setWantsLayer_(True)
        hidden.set_tile_state(selected=False, hovered=True)
        hidden.setHidden_(True)
        root.addSubview_(hidden)
        theme.set_dark(False)
        seen = set()
        with mock.patch.object(theme, "_retint_layer", wraps=theme._retint_layer) as recolours:
            theme.repaint(root, seen=seen, visible_only=True)
            first_pass = recolours.call_count
            theme.repaint(tile, seen=seen)
            self.assertEqual(recolours.call_count, first_pass)
        self.assertEqual(appearance._hex(detached.backgroundColor()), theme.T["well"])
        self.assertEqual([appearance._hex(colour) for colour in detached.colors()],
                         [theme.T["panel"], theme.T["ground"]])
        self.assertIsNone(detached.borderColor())
        self.assertEqual(appearance._hex(tile.layer().borderColor()), theme.T["signal"])
        self.assertEqual(appearance._hex(hidden.layer().backgroundColor()), theme.T["panel"])
        theme.set_dark(True)


if __name__ == "__main__":
    unittest.main()
