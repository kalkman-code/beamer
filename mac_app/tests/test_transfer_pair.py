"""Compact transfer diagrams in a synthetic AppKit window that is never ordered."""
import copy
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from mac_app.tests import design_offscreen as fixture
from mac_app.tests.test_uibuild import click
from mac_app.tests.render_gate5 import opaque_capture
import feature_previews
import theme
import tokens


def pictures(view):
    if isinstance(view, feature_previews.FeaturePicture):
        yield view
    for child in view.subviews():
        yield from pictures(child)


class TransferPairTests(unittest.TestCase):
    def test_transfer_pair_on_page_at_both_widths_and_themes(self):
        theme.init_fonts()
        displays = {'synthetic': fixture.kvm_bridge_app.return_edge.Rect(0, 0, 1920, 1080)}
        placeholder_image = fixture.AppKit.NSImage.alloc().initWithSize_((176, 176))
        with mock.patch.object(fixture.kvm_bridge_app.local_actions_ui.desktop_mac,
                               'stable_display_map', return_value=displays), mock.patch.object(
                fixture.kvm_bridge_app.mobile_page.qr, 'image', return_value=placeholder_image):
            control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.tile_hover.stop)
        self.addCleanup(control.appearance_watch.stop)
        before = copy.deepcopy(control.settings_store.current())
        records = []
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                click(control.window, control.sidebar.rows['transfers'][1])
                self.assertEqual(control.page, 'transfers')
                document = control.pages['transfers'].documentView()
                fixture.settle(control.window)
                click(control.window, control.sidebar.rows['app'][1])
                click(control.window, control.sidebar.rows['transfers'][1])
                control.refresh()
                fixture.settle(control.window)
                pair = [p for p in pictures(document) if p.spec[2] in ('Files and folders', 'Offers you accept')]
                self.assertEqual(len(pair), 2)
                state = []
                for picture in pair:
                    self.assertTrue(hasattr(picture, 'pair_geometry'), 'Transfers still uses the stretched arrow')
                    self.assertFalse(picture.isHiddenOrHasHiddenAncestor())
                    layout = picture.pair_geometry(picture.bounds().size.width)
                    self.assertEqual(layout['chevron'][2:], (32, 32))
                    self.assertEqual([r[2] for r in layout['machines']], [150, 150])
                    self.assertEqual(layout['machines'][1][0] + 150, 348)
                    self.assertIn('Paired computer', picture.accessibilityLabel())
                    expected = ('This Mac', 'Paired computer') if picture.spec[2] == 'Files and folders' else ('Paired computer', 'This Mac')
                    self.assertEqual(picture.spec[:2], expected)
                    self.assertEqual(picture.spec[3], 'right')
                    frame = picture.convertRect_toView_(picture.bounds(), document)
                    self.assertGreaterEqual(frame.origin.x, tokens.CONTROL_EDGE_CLEARANCE)
                    self.assertLessEqual(frame.origin.x + 348, document.bounds().size.width - tokens.CONTROL_EDGE_CLEARANCE)
                    picture.scrollRectToVisible_(picture.bounds())
                    fixture.settle(control.window)
                    raster = fixture.raster(picture)
                    coloured = []
                    scale = raster.pixelsWide() / picture.bounds().size.width
                    for y in range(raster.pixelsHigh()):
                        for x in range(raster.pixelsWide()):
                            pixel = raster.colorAtX_y_(x, y).colorUsingColorSpace_(fixture.AppKit.NSColorSpace.sRGBColorSpace())
                            rgb = (pixel.redComponent(), pixel.greenComponent(), pixel.blueComponent())
                            if pixel.alphaComponent() > .5 and rgb[2] - rgb[0] > .16 and rgb[1] - rgb[0] > .10:
                                coloured.append((x / scale, y / scale))
                    self.assertTrue(coloured, f'The chevron must actually be painted: {picture.spec}')
                    cx, cy, _, _ = layout['chevron']
                    self.assertGreaterEqual(min(x for x,y in coloured), cx + 11)
                    self.assertLessEqual(max(x for x,y in coloured), cx + 21)
                    self.assertGreaterEqual(min(y for x,y in coloured), cy + 8)
                    self.assertLessEqual(max(y for x,y in coloured), cy + 24)
                    left = [y for x,y in coloured if x <= min(px for px,py in coloured) + 1]
                    right = [y for x,y in coloured if x >= max(px for px,py in coloured) - 1]
                    self.assertGreater(max(left) - min(left), max(right) - min(right) + 4, 'Chevron points right')
                    bounds = [min(x for x,y in coloured), min(y for x,y in coloured),
                              max(x for x,y in coloured), max(y for x,y in coloured)]
                    state.append(dict(spec=picture.spec, layout=layout, frame=fixture.rect_list(frame), painted_chevron=bounds))
                scroll = control.pages['transfers']
                self.assertLessEqual(document.bounds().size.width, scroll.contentView().bounds().size.width)
                self.assertEqual(before, control.settings_store.current())
                records.append(dict(width=width, appearance=appearance, pictures=state))
                if os.environ.get('ARROWBUILD_OUT'):
                    destination = Path(os.environ['ARROWBUILD_OUT'])
                    (destination / f'mac-transfers-{width}-{appearance}-page.png').write_bytes(opaque_capture(document))
                    scroll.contentView().scrollToPoint_((0, 0))
                    scroll.reflectScrolledClipView_(scroll.contentView())
                    fixture.settle(control.window)
                    (destination / f'mac-transfers-{width}-{appearance}-window.png').write_bytes(opaque_capture(control.window.contentView()))
                self.assertFalse(control.window.isVisible())
        if os.environ.get('ARROWBUILD_OUT'):
            Path(os.environ['ARROWBUILD_OUT'], 'geometry.json').write_text(json.dumps(records, indent=2))

    def test_wrapped_labels_fit_without_changing_chevron(self):
        fixture.AppKit.NSApplication.sharedApplication()
        picture = feature_previews.picture('receiving')
        self.assertTrue(hasattr(picture, 'pair_geometry'), 'No compact layout')
        picture.spec = ('A paired computer with a longer translated label', 'This Mac', 'Offers you accept', 'right')
        heights = []
        for width in (260, 300, 348, 720):
            picture.setFrameSize_((width, 96))
            layout = picture.pair_geometry(width)
            heights.append(layout['machines'][0][3])
            self.assertEqual(layout['chevron'][2:], (32, 32))
            self.assertLessEqual(layout['machines'][1][0] + layout['machines'][1][2], width)
            for label, machine in zip(layout['labels'], layout['machines']):
                self.assertGreater(label[2], 0)
                self.assertLessEqual(label[1] + label[3], machine[1] + machine[3] - 8)
            self.assertLessEqual(layout['height'], picture.bounds().size.height)
            fixture.raster(picture)
        self.assertGreater(heights[0], heights[-1])
