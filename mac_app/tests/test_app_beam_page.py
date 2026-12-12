"""One-process, unordered AppKit checks using synthetic peers and pixels only."""
import os
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokens
import AppKit
import Foundation

from app_beam_page import AppBeamPage
import theme
import widgets


class Feature:
    def __init__(self):
        self.windows = [('12:34', 'Text editor — Synthetic notes')]
        self.status = 'Choose an app window to share.'
        self.state = dict(state='idle', incoming=None, links=[('session', 'desktop')], image=None)
        self.calls = []
        self.service = SimpleNamespace(snapshot=lambda: dict(self.state), stop=self.stop)

    def arm_approval(self):
        pass

    def start(self, *args):
        self.calls.append(('start', args))

    def refresh_windows(self, **kwargs):
        self.calls.append(('refresh', kwargs))

    def decide(self, allowed):
        self.calls.append(('decide', allowed))

    def stop(self):
        self.state.update(state='idle', image=None)


class AppBeamPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        theme.init_fonts()

    def setUp(self):
        self.feature = Feature()
        self.page = AppBeamPage(lambda: {'peers': [dict(id='desktop', name='Studio PC')]}, self.feature)

    def test_open_and_refresh_never_capture_or_approve(self):
        self.page.refresh()
        self.assertEqual(self.feature.calls, [])
        self.assertFalse(self.page.start.enabled)
        self.page.app.selectItemAtIndex_(1)
        self.page.app.target().fire_(self.page.app)
        self.page.destination.selectItemAtIndex_(1)
        self.page.destination.target().fire_(self.page.destination)
        self.assertTrue(self.page.start.enabled)
        self.assertEqual(self.feature.calls, [])
        self.page.start.target.fire_(self.page.start.view)
        self.assertEqual(self.feature.calls[-1], ('start', ('session', '12:34',
                         'Text editor — Synthetic notes', 'balanced')))

    def test_incoming_request_names_computer_and_app_and_needs_action(self):
        self.feature.state.update(state='pending', incoming=dict(stream='a'*32, peer='desktop', label='Synthetic editor'))
        self.page.refresh()
        self.assertIn('Studio PC', self.page.feedback.text)
        self.assertIn('Synthetic editor', self.page.feedback.text)
        self.assertFalse(self.page.allow.view.isHidden())
        self.assertTrue(self.page.stop.view.isHidden())
        self.assertTrue(self.page.allow.enabled)
        self.assertFalse(self.page.start.enabled)
        self.assertEqual(self.feature.calls, [])
        self.page.allow.target.fire_(self.page.allow.view)
        self.assertEqual(self.feature.calls[-1], ('decide', True))

    def test_disconnect_removes_destination_and_stop_clears_image(self):
        self.feature.state['links'] = []
        self.page.refresh()
        self.assertFalse(self.page.destination.isEnabled())
        self.feature.state.update(state='viewing', image=self.jpeg())
        self.page.refresh()
        self.assertIsNotNone(self.page.picture.image())
        self.page.stop.target.fire_(self.page.stop.view)
        self.assertIsNone(self.page.picture.image())
        self.assertTrue(self.page.picture.isHidden())

    @staticmethod
    def jpeg():
        rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, 320, 180, 8, 3, False, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
        pixels = rep.bitmapData()
        memoryview(pixels)[:] = b''.join(
            (bytes((224, 232, 224)) if 24 <= x < 250 and (45 <= y < 55 or 70 <= y < 80)
             else bytes((41, 76, 61)))
            for y in range(180) for x in range(320))
        return bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypeJPEG, {}))

    def test_offscreen_states_fit_narrow_and_wide_columns(self):
        import importlib
        from unittest import mock
        from core import feature_flags

        with mock.patch.object(feature_flags, 'APP_BEAM_ENABLED', True):
            import pages
            importlib.reload(pages)
            self.addCleanup(importlib.reload, pages)
            from design_offscreen import offscreen_control_window, settle
            owner = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(owner.window.close)
        self.addCleanup(owner.previews.stop)
        self.addCleanup(owner.appearance_watch.stop)
        owner._select_page('app-beam')
        page = owner.app_beam_page
        page._settings = lambda: {'peers': [dict(id='desktop', name='Studio PC')]}
        scroll = owner.pages['app-beam']
        self.assertIsInstance(scroll, AppKit.NSScrollView)
        self.assertIs(page.view.enclosingScrollView(), scroll)
        self.assertFalse(scroll.hasHorizontalScroller())
        destination = os.environ.get('APPBEAM_RENDERS')
        records = []
        for appearance in ('light', 'dark'):
            owner._apply_appearance(appearance)
            for width in (640, 900):
                owner.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                settle(owner.window)
                viewport_height = scroll.contentView().bounds().size.height
                for state in ('idle', 'pending', 'viewing'):
                    with self.subTest(appearance=appearance, width=width, state=state):
                        feature = Feature()
                        feature.state.update(state=state,
                            incoming=dict(stream='a'*32, peer='desktop', label='Synthetic editor') if state == 'pending' else None,
                            image=self.jpeg() if state == 'viewing' else None)
                        page.feature = feature
                        page.refresh()
                        settle(owner.window)
                        self.assertFalse(owner.window.isVisible())
                        document = scroll.documentView()
                        self.assertTrue(page.view.isDescendantOf_(document))
                        self.assertAlmostEqual(scroll.contentView().bounds().size.height, viewport_height, delta=1)
                        self.assertLessEqual(page.view.bounds().size.width, tokens.PAGE_CONTENT_MAX)
                        for panel in page.view.arrangedSubviews():
                            self.assertAlmostEqual(panel.frame().size.width, page.view.frame().size.width, delta=1)
                        fields = []

                        def check(view):
                            if view.isHidden():
                                return
                            self.assertNotIsInstance(view, AppKit.NSScrollView)
                            rect = view.convertRect_toView_(view.bounds(), document)
                            self.assertGreaterEqual(AppKit.NSMinX(rect), AppKit.NSMinX(document.bounds()) - 1)
                            self.assertLessEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(document.bounds()) + 1)
                            if isinstance(view, AppKit.NSTextField):
                                fields.append(str(view.stringValue()))
                            for child in view.subviews():
                                check(child)

                        check(page.view)
                        self.assertEqual(page.allow.view.isHidden(), state != 'pending')
                        self.assertEqual(page.decline.view.isHidden(), state != 'pending')
                        self.assertEqual(page.stop.view.isHidden(), state != 'viewing')
                        self.assertEqual(page.picture.isHidden(), state != 'viewing')
                        self.assertEqual(page.picture.image() is None, state != 'viewing')
                        if state == 'pending':
                            self.assertIn('Studio PC', page.feedback.text)
                            self.assertIn('Synthetic editor', page.feedback.text)
                        self.assertEqual(feature.calls, [])
                        target = page.picture if state == 'viewing' else page.incoming.view
                        target.scrollRectToVisible_(target.bounds())
                        settle(owner.window)
                        rect = target.convertRect_toView_(target.bounds(), scroll.contentView())
                        visible = scroll.contentView().bounds()
                        self.assertGreaterEqual(AppKit.NSMinX(rect), AppKit.NSMinX(visible) - 1)
                        self.assertGreaterEqual(AppKit.NSMinY(rect), AppKit.NSMinY(visible) - 1)
                        self.assertLessEqual(AppKit.NSMaxX(rect), AppKit.NSMaxX(visible) + 1)
                        self.assertLessEqual(AppKit.NSMaxY(rect), AppKit.NSMaxY(visible) + 1)
                        if destination:
                            Path(destination).mkdir(parents=True, exist_ok=True)
                            host = owner.window.contentView()
                            rep = host.bitmapImageRepForCachingDisplayInRect_(host.bounds())
                            host.cacheDisplayInRect_toBitmapImageRep_(host.bounds(), rep)
                            rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(
                                str(Path(destination) / f'app-beam-{appearance}-{width}-{state}.png'), True)
                        records.append((width, state, round(page.view.frame().size.height), fields))
        print('Offscreen layout:', records)
