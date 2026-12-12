from pathlib import Path
import time
import unittest

from test_window_geometry import offscreen_control_window
from design_offscreen import AppKit, raster, settle


# Fast page switching with pages kept loaded was chosen over fast zoom for this version.
def zoom_budget_ms(version):
    return 300 if version == '1.6.0' else 100


class ResizeAndNavigationTests(unittest.TestCase):
    def setUp(self):
        self.window = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.window.window.close)
        self.addCleanup(self.window.previews.stop)
        self.addCleanup(self.window.appearance_watch.stop)

    def test_window_size_layout_answers_within_the_existing_switch_budget(self):
        window = self.window
        window._select_page('app')
        settle(window.window)
        cpu_started = time.process_time()
        started = time.monotonic()
        window._set_zoom(.9)
        elapsed_ms = (time.monotonic() - started) * 1000
        cpu_ms = (time.process_time() - cpu_started) * 1000
        attached = [key for key, page in window.pages.items() if page.window() is not None]
        settings_pages = [key for key in window.sidebar.rows if key in window.pages]
        stale_widths = [(key, page.documentView().bounds().size.width)
                        for key, page in window.pages.items()
                        if key in settings_pages
                        and abs(page.documentView().bounds().size.width - window.page_host.bounds().size.width) > 1]
        print(f'FIX160 zoom wall={elapsed_ms:.3f}ms process_cpu={cpu_ms:.3f}ms '
              f'attached_pages={attached} stale_widths={stale_widths}', flush=True)
        content = window.window.contentView()
        self.assertAlmostEqual(content.bounds().size.width, content.frame().size.width / .9)
        self.assertFalse(window.window.isVisible())
        self.assertEqual(set(attached), set(settings_pages))
        self.assertEqual(stale_widths, [])
        version = (Path(__file__).resolve().parents[2] / 'VERSION').read_text().strip()
        self.assertLessEqual(elapsed_ms, zoom_budget_ms(version),
                             f'Window size callback: {elapsed_ms:.3f} ms; CPU {cpu_ms:.3f} ms')

    def test_zoom_budget_is_relaxed_only_for_version_160(self):
        self.assertEqual(zoom_budget_ms('1.6.0'), 300)
        self.assertEqual(zoom_budget_ms('1.6.1'), 100)

    def test_every_sidebar_page_stays_attached_at_current_width_without_replacing_its_document(self):
        window = self.window
        documents = {key: page.documentView() for key, page in window.pages.items()}
        window._select_page('app')
        window._set_zoom(.9)
        keys = [key for key in window.sidebar.rows if key in window.pages]
        for index in range(200):
            key = keys[index % len(keys)]
            with self.subTest(page=key, switch=index):
                window.sidebar.rows[key][1].accessibilityPerformPress()
                settle(window.window)
                self.assertEqual(window.page, key)
                attached = {name for name, page in window.pages.items() if page.window() is not None}
                self.assertEqual(attached, set(keys))
                self.assertIs(window.pages[key].documentView(), documents[key])
                for name in keys:
                    self.assertAlmostEqual(window.pages[name].frame().size.width,
                                           window.page_host.bounds().size.width, delta=1)
        window.sidebar.rows['app'][1].accessibilityPerformPress()
        settle(window.window)
        window.parity_button.view.scrollRectToVisible_(window.parity_button.view.bounds())
        window.parity_button.view.accessibilityPerformPress()
        settle(window.window)
        self.assertEqual(window.page, 'parity')
        self.assertFalse(window.pages['parity'].isHiddenOrHasHiddenAncestor())

    def test_native_computers_link_activates_through_appkit_accessibility(self):
        window = self.window
        window._select_page('computers')
        link = next(row.home_link.view for row in window.same_well.rows
                    if hasattr(row, 'home_link') and str(row.home_link.view.title()).startswith('Change in Crossing'))
        self.assertTrue(link.isEnabled())
        self.assertFalse(link.isHiddenOrHasHiddenAncestor())
        link.scrollRectToVisible_(link.bounds())
        settle(window.window)
        link.accessibilityPerformPress()
        settle(window.window)
        self.assertEqual(window.page, 'crossing')
        self.assertEqual(window.sidebar.selected, 'crossing')
        self.assertFalse(window.pages['crossing'].isHiddenOrHasHiddenAncestor())
        self.assertFalse(window.window.isVisible())

    def test_short_window_keeps_selected_navigation_readable_and_every_page_reachable(self):
        window = self.window

        def readable(key):
            words = window.sidebar.rows[key][3].view
            needed = words.cell().cellSizeForBounds_(AppKit.NSMakeRect(
                0, 0, words.bounds().size.width, 1000)).height
            root = window.sidebar.view
            visible = words.convertRect_toView_(words.bounds(), root)
            parent = words.superview()
            ancestry = []
            while parent is not None:
                clip = parent.convertRect_toView_(parent.bounds(), root)
                visible = AppKit.NSIntersectionRect(visible, clip)
                ancestry.append((type(parent).__name__, round(clip.origin.y, 1), round(clip.size.height, 1)))
                if parent is root:
                    break
                parent = parent.superview()
            self.assertFalse(words.isHiddenOrHasHiddenAncestor(), key)
            self.assertGreater(needed, 0, key)
            self.assertGreaterEqual(visible.size.height + 1, needed,
                                    f'{key} at {window.window.frame().size.height:g}pt: '
                                    f'visible text {visible.size.height:g}pt, needs {needed:g}pt; {ancestry}')

        def rendered():
            deadline = time.monotonic() + .55
            next_frame = 0
            while time.monotonic() < deadline:
                settle(window.window)
                if time.monotonic() >= next_frame:
                    raster(window.window.contentView())
                    next_frame = time.monotonic() + .1

        window.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
        window.sidebar.rows['computers'][1].accessibilityPerformPress()
        rendered()
        readable('computers')
        for width in (490, 1100):
            window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            rendered()
        for height in (420, 540):
            window.window.setFrame_display_(((100000, 100000), (1100, height)), False)
            rendered()
            readable(window.sidebar.selected)
            for key, (_name, row, *_rest) in window.sidebar.rows.items():
                row.scrollRectToVisible_(row.bounds())
                settle(window.window)
                readable(key)
                row.accessibilityPerformPress()
                settle(window.window)
                self.assertEqual(window.page, key)
                readable(key)
        window.window.setFrame_display_(((100000, 100000), (1100, 900)), False)
        settle(window.window)
        for key in window.sidebar.rows:
            readable(key)
        self.assertFalse(window.window.isVisible())


if __name__ == '__main__':
    unittest.main()
