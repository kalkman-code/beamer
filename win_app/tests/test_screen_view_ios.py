"""Offscreen iOS source actions retain the existing Qt viewer and phone controls."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QWidget
from core import feature_flags, picture_in_picture as pip
from machines_win import PeerRow
from peers_view import PeerState
from screen_view_feature import ScreenViewFeature
from screen_view_window import ScreenViewWindow


class IOSScreenActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_only_capable_ios_source_shows_action_and_selected_peer_is_requested(self):
        self.enterContext(patch.object(feature_flags, "PHONE_VIDEO_ENABLED", True))
        parent = QWidget()
        feature = ScreenViewFeature(parent)
        feature.timer.stop()
        self.addCleanup(feature.close)
        self.addCleanup(parent.deleteLater)
        sent, peer = [], 'synthetic-ios'
        key = object()
        row = PeerRow('synthetic', *([lambda *_: None] * 5), on_screen_view=feature.toggle,
                      screen_view_info=lambda value: (feature.service.available(value), feature.service.viewing(value)))
        self.addCleanup(row.deleteLater)
        self.addCleanup(row.close)
        entry = dict(id=peer, platform='ios', port=0, send=False, allow_drive=False)
        state = PeerState('signal', 'Connected', '')
        row.refresh(entry, 'iPhone', state, 'iPhone')
        self.assertTrue(row.screen_view.isHidden())
        feature.service.attach(key, peer, 'iPhone', {pip.CAPABILITY},
                               lambda message: sent.append(message) or True, allow_capture=False)
        row.refresh(entry, 'iPhone', state, 'iPhone')
        self.assertFalse(row.screen_view.isHidden())
        # The action now sits in a flowing actions row, which lays out only once the row is shown.
        row.show()
        for width in (400, 720):
            row.resize(width, row.sizeHint().height())
            row.layout().activate()
            QApplication.processEvents()
            rect = row.screen_view.rect()
            rect.moveTopLeft(row.screen_view.mapTo(row, QPoint()))
            self.assertGreaterEqual(rect.left(), 0)
            self.assertLessEqual(rect.right(), row.width())
        row.hide()
        with patch.object(ScreenViewWindow, 'show'):
            row.screen_view.click()
        self.assertEqual(sent[0]['action'], 'request')
        row.refresh(entry, 'iPhone', state, 'iPhone')
        self.assertEqual(row.screen_view.text(), 'Stop screen view')
        row.screen_view.click()
        self.assertEqual(sent[-1]['action'], 'stop')
        self.assertFalse(feature.service.viewing(peer))
        row._ask(True)
        self.assertTrue(row.screen_view.isHidden())
        row._ask(False)
        self.assertFalse(row.screen_view.isHidden())
        row.refresh(dict(entry, platform='android'), 'Android', state, 'Android')
        self.assertTrue(row.screen_view.isHidden())
        self.assertTrue(row.send_input.isHidden())
        # Node mode lives on Overview, so no computer or phone row carries a Node control.
        self.assertFalse(hasattr(row, 'node_mode'))
        self.assertTrue(row.direction_choice.isHidden())
        feature.service.detach(key)
        row.refresh(entry, 'iPhone', state, 'iPhone')
        self.assertTrue(row.screen_view.isHidden())
        self.assertFalse(row.isVisible())
