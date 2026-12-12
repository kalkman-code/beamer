import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from pathlib import Path

from mac_app.tests.design_offscreen import AppKit, settle, capture, kvm_bridge_app
from mac_app.tests.test_window_geometry import offscreen_control_window

OUT = Path(__file__).resolve().parents[2] / 'docs/uifix-01-11-2026'


class UIFixTests(unittest.TestCase):
    def setUp(self):
        with patch.object(kvm_bridge_app, 'packaged_build', return_value='5237'):
            self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.window = self.control.window

    def tearDown(self):
        self.control.previews.stop()
        self.control.appearance_watch.stop()
        self.window.close()

    def test_design_has_no_live_portals_and_rounds_pace(self):
        c = self.control
        c._select_page('design')
        c.length_select.slider.setDoubleValue_(1.7861673810840708 * c.length_select.scale)
        for section in c.design_sections:
            section.refresh()
        self.assertFalse(hasattr(c, 'portal_peek_switch'))
        self.assertEqual(kvm_bridge_app.effects.format_pace(c.length_select.numeric_value()), '1.79')
        self.assertTrue(any(key == 'two_portals' for key, *_ in c.glow_style_select.entries))
        section = next(section for section in c.design_sections if section.key == 'playback')
        scroll = c.pages['design']
        clip = scroll.contentView()
        target = section.row.view.convertRect_toView_(section.row.view.bounds(), scroll.documentView())
        clip.scrollToPoint_((0, max(0, target.origin.y - 40)))
        scroll.reflectScrolledClipView_(clip)
        settle(self.window)
        # The grouped heading, with its scope chip, is the line the section keeps in view.
        rect = section.scope_chip.convertRect_toView_(section.scope_chip.bounds(), clip)
        self.assertTrue(AppKit.NSContainsRect(clip.bounds(), rect), (clip.bounds(), rect))
        (OUT / 'mac-design.png').write_bytes(capture(self.window.contentView()))

    def test_saved_on_does_not_start_runtime_or_ask_permission(self):
        import portal_feature_mac
        from settings_store import SettingsStore
        c = self.control
        stored = SettingsStore(c.settings_store.path)
        stored.load()
        stored.set_portal_peek(True)
        reloaded = SettingsStore(stored.path)
        reloaded.load()
        tray = SimpleNamespace(controller=c.controller, settings_store=reloaded,
                               control_window=c, _quitting=False, effects_overlay=Mock())
        with patch.object(portal_feature_mac, 'PortalCapture') as capture_type, \
                patch.object(portal_feature_mac, 'AppTimer') as timer_type:
            feature = portal_feature_mac.PortalFeature(tray)
            self.addCleanup(feature.runtime.close)
            feature.change(True)
            feature.tick()
            self.assertFalse(feature.runtime.enabled)
            capture_type.return_value.request_permission.assert_not_called()
            timer_type.return_value.start.assert_not_called()
            self.assertTrue(reloaded.current()['portal_peek_enabled'])

    def test_sidebar_footer_at_minimum_height(self):
        c = self.control
        minimum = self.window.minSize()
        for appearance, width in ((appearance, width) for appearance in ('dark', 'light')
                                  for width in (minimum.width, 900)):
            c._apply_appearance(appearance)
            self.window.setFrame_display_(((100000, 100000), (width, minimum.height)), False)
            settle(self.window)
            sidebar = c.sidebar
            footer = sidebar.footer_words.view.superview()
            footer_rect = footer.convertRect_toView_(footer.bounds(), sidebar.view)
            # Pages scroll in their own viewport when the window is too short for every row
            # (1f7bf39b2); the footer must sit below that viewport, never over a shown row.
            clip = sidebar.navigation_scroll.contentView()
            viewport = clip.convertRect_toView_(clip.bounds(), sidebar.view)
            self.assertFalse(AppKit.NSIntersectsRect(viewport, footer_rect), (viewport, footer_rect))
            shown = 0
            for _name, row, *_ in sidebar.rows.values():
                rect = AppKit.NSIntersectionRect(row.convertRect_toView_(row.bounds(), sidebar.view), viewport)
                self.assertFalse(AppKit.NSIntersectsRect(rect, footer_rect), (rect, footer_rect))
                shown += not AppKit.NSIsEmptyRect(rect)
            self.assertGreater(shown, 0)
            selected = sidebar.rows[sidebar.selected][1]
            selected_rect = selected.convertRect_toView_(selected.bounds(), sidebar.view)
            self.assertTrue(AppKit.NSContainsRect(viewport, selected_rect), (viewport, selected_rect))
            self.assertTrue(AppKit.NSContainsRect(sidebar.view.bounds(), footer_rect))
            print(f'Mac {appearance}: window {int(width)}×{int(minimum.height)}, '
                  f'footer y={footer_rect.origin.y:g}, height={footer_rect.size.height:g}; all rows separate')
            (OUT / f'mac-minimum-{int(width)}-{appearance}.png').write_bytes(capture(self.window.contentView()))
