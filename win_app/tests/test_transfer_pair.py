"""Compact transfer diagrams in the shared Windows/Linux Qt path, offscreen only."""
import json
import os
from pathlib import Path
import unittest
from unittest import mock

import test_qtport_pages as fixture
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
import feature_previews
import tokens
import theme
from render_settings_layout import capture_document


class TransferPairTests(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.enterContext(mock.patch.object(fixture.responder_harness, 'free_port', return_value=24820))
        fixture.QtPortPages.setUp(self)

    def test_compact_receiving_can_scroll_fully_into_view(self):
        window = self.window
        window.resize(640, 728)
        QTest.mouseClick(window.sidebar._buttons['transfers'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(window._page, 'transfers')
        self.assertEqual(window.size().toTuple(), (640, 728))
        scroll, _ = fixture.page_parts(window)
        viewport = scroll.viewport()
        bar = scroll.verticalScrollBar()
        section = window._page_ledgers['transfers'].sections['file-receiving']
        picture = section.findChild(feature_previews.FeaturePicture)
        destination = window.files_page.choose_destination
        self.assertEqual(bar.value(), bar.minimum())
        self.assertFalse(viewport.rect().contains(QRect(destination.mapTo(viewport, QPoint()), destination.size())))
        position = QPointF(viewport.mapTo(window, viewport.rect().center())) * window.devicePixelRatio()
        for _ in range(30):
            QTest.wheelEvent(window.windowHandle(), position, QPoint(0, -120))
            fixture.settle(self.app)
            if viewport.rect().contains(QRect(section.mapTo(viewport, QPoint()), section.size())):
                break
        self.assertGreater(bar.value(), bar.minimum())
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertTrue(viewport.rect().contains(QRect(section.mapTo(viewport, QPoint()), section.size())),
                        (section.height(), viewport.height(), bar.value()))
        for widget in (section.title, picture, destination):
            self.assertTrue(viewport.rect().contains(QRect(widget.mapTo(viewport, QPoint()), widget.size())),
                            (widget, bar.value()))
            self.assertTrue(widget.visibleRegion().contains(widget.rect()), widget)
        self.assertTrue(destination.isEnabled())

    def test_transfer_pair_on_page_at_both_widths_and_themes(self):
        before = self.window.config_path.read_bytes()
        records = []
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (640, 1004):
                self.window.resize(width, 860)
                QTest.mouseClick(self.window.sidebar._buttons['transfers'], Qt.MouseButton.LeftButton)
                fixture.settle(self.app)
                self.assertEqual(self.window._page, 'transfers')
                root = self.window.stack.currentWidget()
                QTest.mouseClick(self.window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
                QTest.mouseClick(self.window.sidebar._buttons['transfers'], Qt.MouseButton.LeftButton)
                self.window._refresh_window()
                fixture.settle(self.app)
                pair = [p for p in root.findChildren(feature_previews.FeaturePicture)
                        if p.isVisibleTo(root) and p.spec[2] in ('Files and folders', 'Offers you accept')]
                self.assertEqual(len(pair), 2)
                sending = next(picture for picture in pair if picture.spec[2] == 'Files and folders')
                self.assertIs(sending.parentWidget().second, self.window.files_page.send_module)
                self.assertEqual(sending.parentWidget().beside(), width == 1004)
                self.assertIsNone(self.window.files_page.peer.currentData())
                self.assertFalse(self.window.files_page.send_files.isEnabled())
                self.assertEqual(self.window.files_page.send_files.property('vernier'), '')
                state = []
                for picture in pair:
                    self.assertTrue(hasattr(picture, 'pair_geometry'), 'Transfers still uses the stretched arrow')
                    layout = picture.pair_geometry(picture.width())
                    self.assertEqual(layout['chevron'][2:], (32, 32))
                    self.assertEqual([r[2] for r in layout['machines']], [150, 150])
                    self.assertEqual(layout['machines'][1][0] + 150, 348)
                    self.assertIn('Paired computer', picture.accessibleName())
                    expected = ('This computer', 'Paired computer') if picture.spec[2] == 'Files and folders' else ('Paired computer', 'This computer')
                    self.assertEqual(picture.spec[:2], expected)
                    self.assertEqual(picture.spec[3], 'right')
                    self.assertGreaterEqual(picture.width(), 348)
                    self.assertGreaterEqual(picture.height(), layout['height'])
                    origin = picture.mapTo(root, QPoint())
                    self.assertGreaterEqual(origin.x(), tokens.CONTROL_EDGE_CLEARANCE)
                    self.assertLessEqual(origin.x() + 348, root.width() - tokens.CONTROL_EDGE_CLEARANCE)
                    raster = picture.grab().toImage()
                    signal = QColor(theme.colour('signal'))
                    coloured = []
                    scale = raster.devicePixelRatio()
                    for y in range(raster.height()):
                        for x in range(raster.width()):
                            pixel = raster.pixelColor(x,y)
                            if pixel.alpha() > 128 and max(abs(a-b) for a,b in zip(pixel.getRgb()[:3],signal.getRgb()[:3])) < 21:
                                coloured.append((x / scale, y / scale))
                    self.assertTrue(coloured, 'The chevron must actually be painted')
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
                    state.append(dict(spec=picture.spec, layout=layout, frame=[picture.x(),picture.y(),picture.width(),picture.height()], painted_chevron=bounds))
                scroll, document = fixture.page_parts(self.window)
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertEqual(before, self.window.config_path.read_bytes())
                records.append(dict(width=width, appearance=appearance, pictures=state))
                if os.environ.get('ARROWBUILD_OUT'):
                    destination = Path(os.environ['ARROWBUILD_OUT'])
                    capture_document(document).save(str(destination / f'qt-transfers-{width}-{appearance}-page.png'))
                    scroll.verticalScrollBar().setValue(0)
                    fixture.settle(self.app)
                    self.window.grab().save(str(destination / f'qt-transfers-{width}-{appearance}-window.png'))
        if os.environ.get('ARROWBUILD_OUT'):
            Path(os.environ['ARROWBUILD_OUT'], 'geometry.json').write_text(json.dumps(records, indent=2))

    def test_wrapped_labels_fit_without_changing_chevron(self):
        picture = feature_previews.picture('file-receiving')
        self.addCleanup(picture.deleteLater)
        self.assertTrue(hasattr(picture, 'pair_geometry'), 'No compact layout')
        picture.spec = ('A paired computer with a longer translated label', 'This computer', 'Offers you accept', 'right')
        heights = []
        for width in (260, 300, 348, 720):
            layout = picture.pair_geometry(width)
            picture.resize(width, picture.heightForWidth(width))
            heights.append(layout['machines'][0][3])
            self.assertEqual(layout['chevron'][2:], (32, 32))
            self.assertLessEqual(layout['machines'][1][0] + layout['machines'][1][2], width)
            for label, machine in zip(layout['labels'], layout['machines']):
                self.assertGreater(label[2], 0)
                self.assertLessEqual(label[1] + label[3], machine[1] + machine[3] - 8)
            self.assertGreaterEqual(picture.height(), layout['height'])
            self.assertFalse(picture.grab().isNull())
        self.assertGreater(heights[0], heights[-1])

    def test_send_actions_follow_the_available_recipient(self):
        files = self.window.files_page
        self.assertIsNone(files.peer.currentData())
        self.assertFalse(files.send_files.isEnabled())
        self.assertFalse(files.send_folder.isEnabled())
        self.assertFalse(files.paste.isEnabled())
        peer_id = '31' * 16
        with mock.patch('files_view.local_clipboard_paths', return_value=[]):
            files.refresh([(peer_id, 'Synthetic paired computer')])
        self.assertEqual(files.peer.currentData(), peer_id)
        self.assertTrue(files.send_files.isEnabled())
        self.assertEqual(files.send_files.property('vernier'), 'primary')
        self.assertTrue(files.send_folder.isEnabled())
        files.refresh([])
        self.assertIsNone(files.peer.currentData())
        self.assertFalse(files.send_files.isEnabled())
        self.assertEqual(files.send_files.property('vernier'), '')
        self.assertFalse(files.send_folder.isEnabled())
        self.assertFalse(files.paste.isEnabled())
