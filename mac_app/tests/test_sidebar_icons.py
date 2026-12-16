"""Every page in the sidebar has a symbol macOS can draw, and its row shows it."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import AppKit

import macos_compat
import pages
import widgets


class SidebarIconTests(unittest.TestCase):
    def test_badge_fits_the_selected_label_weight(self):
        with mock.patch.object(widgets.core_alpha, 'EXPERIMENTAL', frozenset({'page-audio'})):
            sidebar = widgets.Sidebar([('audio', 'An audio output preference', 'headphones'),
                                       ('overview', 'Overview', 'rectangle.grid.1x2')], lambda key: None)
        badge = sidebar.alpha_marks['audio'].view
        words = sidebar.rows['audio'][3]
        words.set(weight=600)
        selected_width = words.view.intrinsicContentSize().width
        words.set(weight=400)
        idle_width = words.view.intrinsicContentSize().width
        self.assertGreater(selected_width, idle_width)
        sidebar.select('overview')
        sidebar.fit_alpha_marks(68 + badge.fittingSize().width + (selected_width + idle_width) / 2)
        self.assertFalse(badge.isHidden())
        sidebar.select('audio')
        self.assertTrue(badge.isHidden())
        sidebar.select('overview')
        self.assertFalse(badge.isHidden())

    def test_audio_pending_dot_stays_when_other_page_alerts_update(self):
        sidebar = widgets.Sidebar(pages.PAGES, lambda _key: None)
        sidebar.select('overview')
        name, row, _icon, _words, _bar, dot = sidebar.rows['audio']
        self.assertTrue(dot.isHidden())
        sidebar.set_audio_pending(True)
        sidebar.set_dots({'readiness': 'amber'})
        self.assertFalse(dot.isHidden())
        self.assertEqual(row.accessibilityLabel(), 'Audio · Waiting for your answer')
        sidebar.set_audio_pending(False)
        self.assertTrue(dot.isHidden())
        self.assertEqual(row.accessibilityLabel(), name)

    def test_only_rows_whose_selection_changes_are_repainted(self):
        sidebar = widgets.Sidebar(pages.PAGES, lambda key: None)
        sidebar.select('overview')
        overview = sidebar.rows['overview']
        features = sidebar.rows['features']

        # Rows repaint their own fill through refresh_colours; only the selection bars use paint.
        refreshed = []
        for key, values in sidebar.rows.items():
            values[1].refresh_colours = (lambda row=values[1], real=values[1].refresh_colours:
                                         (refreshed.append(row), real())[1])
        with mock.patch.object(widgets, 'paint', wraps=widgets.paint) as paint:
            sidebar.select('features')
            self.assertCountEqual([call.args[0] for call in paint.call_args_list], [overview[4], features[4]])
            self.assertCountEqual(refreshed, [overview[1], features[1]])
            paint.reset_mock()
            refreshed.clear()
            sidebar.select('features')
            paint.assert_not_called()
            self.assertEqual(refreshed, [])

        self.assertEqual(overview[1].accessibilityValue(), 0)
        self.assertEqual(features[1].accessibilityValue(), 1)
        self.assertEqual(sidebar.rows['app'][1].accessibilityValue(), 0)

    def test_every_page_symbol_resolves_to_an_image(self):
        for key, _name, symbol, _purpose in pages.PAGES:
            with self.subTest(page=key):
                self.assertIsNotNone(macos_compat.system_symbol(AppKit, symbol), f"{symbol} is not a symbol here")

    def test_no_two_pages_share_a_symbol(self):
        symbols = [symbol for _key, _name, symbol, _purpose in pages.PAGES]
        self.assertEqual(len(set(symbols)), len(symbols))

    def test_every_row_of_the_sidebar_shows_its_icon(self):
        sidebar = widgets.Sidebar(pages.PAGES, lambda key: None)
        self.assertTrue(sidebar.symbols_available)
        for key, (_name, _row, icon, _words, _bar, _dot) in sidebar.rows.items():
            with self.subTest(page=key):
                self.assertFalse(icon.isHidden())
                self.assertIsNotNone(icon.image())

    def test_keyboard_mouse_label_uses_one_rendered_line_at_minimum_sidebar_width(self):
        sidebar = widgets.Sidebar(pages.PAGES, lambda _key: None)
        sidebar.view.setFrameSize_(AppKit.NSMakeSize(150, 900))
        sidebar.view.layoutSubtreeIfNeeded()
        words = sidebar.rows["features"][3].view
        bounds = words.bounds()
        rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, round(bounds.size.width * 2), round(bounds.size.height * 2), 8, 4, True, False,
            AppKit.NSCalibratedRGBColorSpace, 0, 0)
        rep.setSize_(bounds.size)
        words.cacheDisplayInRect_toBitmapImageRep_(bounds, rep)
        ink_rows = []
        for y in range(rep.pixelsHigh()):
            for x in range(rep.pixelsWide()):
                colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                if max(colour.redComponent(), colour.greenComponent(), colour.blueComponent()) < 0.55:
                    ink_rows.append(y)
                    break
        self.assertTrue(ink_rows, "sidebar label did not render")
        self.assertLess(max(ink_rows) - min(ink_rows), 30, "label wrapped onto a second line")

    def test_large_sidebar_peer_status_stays_on_one_rendered_line(self):
        from types import SimpleNamespace

        renders = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", Path(__file__).parent / "renders"))
        scenes = []
        for width, height in ((144, 540), (176, 1333)):
            sidebar = widgets.Sidebar(pages.PAGES, lambda _key: None)
            sidebar.view.setFrameSize_(AppKit.NSMakeSize(width, height))
            sidebar.view.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
            sidebar.arrange(width)
            sidebar.set_link(SimpleNamespace(led="off", blink=False, word="Waiting", tone="amber"),
                             "Synthetic Editing / Computer")
            sidebar.view.layoutSubtreeIfNeeded()
            peer = sidebar.peer.view
            bounds = peer.bounds()
            rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, round(bounds.size.width * 2), round(bounds.size.height * 2), 8, 4, True, False,
                AppKit.NSCalibratedRGBColorSpace, 0, 0)
            rep.setSize_(bounds.size)
            peer.cacheDisplayInRect_toBitmapImageRep_(bounds, rep)
            ink_rows = []
            for y in range(rep.pixelsHigh()):
                for x in range(rep.pixelsWide()):
                    colour = rep.colorAtX_y_(x, y).colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
                    if max(colour.redComponent(), colour.greenComponent(), colour.blueComponent()) < 0.7:
                        ink_rows.append(y)
                        break
            self.assertTrue(ink_rows, "sidebar peer status did not render")
            if width == 176:
                self.assertLess(max(ink_rows) - min(ink_rows), 30,
                                "large sidebar peer status wrapped to a second rendered line")
            rect = peer.convertRect_toView_(bounds, sidebar.view)
            self.assertLessEqual(rect.origin.x + rect.size.width, width - 10,
                                 f"sidebar peer status extends beyond the rendered sidebar inset: "
                                 f"sidebar={sidebar.view.bounds()}, link={sidebar.link_words.frame()}, "
                                 f"peer={rect}")
            scenes.append({"id": f"sidebar-{width}x{height}", "containers": [{
                "id": "sidebar", "rect": [0, 0, width, height], "minInset": 10,
                "texts": [{"id": "peer-status", "rect": [round(rect.origin.x, 2), round(rect.origin.y, 2),
                                                               round(rect.size.width, 2), round(rect.size.height, 2)]}],
            }]})
        if os.environ.get("BEAMER_PAIRUI_RENDERS"):
            renders.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (renders / "sidebar-geometry.json").write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
