"""Offscreen source actions use the existing viewer without granting phone input."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
from test_machines_panel import Base, FIRST, SECOND_TOKEN, SECOND, THIRD_TOKEN
from screen_view_feature import ScreenViewFeature
from screen_view_window import ScreenViewWindow
from core import feature_flags, picture_in_picture as pip
from core.tests.phone_features import phone_features


class IOSScreenActionTests(Base):
    def setUp(self):
        # The window must be built with the Mobile page in it.
        self.enterContext(phone_features())
        super().setUp()

    def buttons(self):
        found, pending = [], list(self.panel.phone_list.arrangedSubviews())
        while pending:
            child = pending.pop()
            if child.isHidden():
                continue
            if isinstance(child, AppKit.NSButton) and child.title() in ('View screen', 'Stop screen view'):
                found.append(child)
            pending.extend(child.subviews())
        return found

    def test_only_capable_ios_source_shows_action_and_selected_peer_is_requested(self):
        self.enterContext(patch.object(feature_flags, "PHONE_VIDEO_ENABLED", True))
        self.pair(FIRST, SECOND_TOKEN, 'iPhone', platform='ios', port=0)
        self.pair(SECOND, THIRD_TOKEN, 'Android', platform='android', port=0)
        feature = ScreenViewFeature(self.controller)
        self.addCleanup(feature.close)
        feature.timer.stop()
        self.window._select_page('mobile')
        self.panel.refresh()
        self.assertEqual(self.buttons(), [])
        sent = []
        feature.service.attach(object(), FIRST, 'iPhone', {pip.CAPABILITY},
                               lambda message: sent.append(message) or True, allow_capture=False)
        # Even a forged Android service entry must never become a phone UI action.
        feature.service.attach(object(), SECOND, 'Android', {pip.CAPABILITY}, lambda _: True)
        for width in (640, 1024):
            self.window.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            self.window.windowDidResize_(None)
            self.panel.refresh()
            self.window.window.contentView().layoutSubtreeIfNeeded()
            buttons = self.buttons()
            self.assertEqual(len(buttons), 1)
            button = buttons[0]
            card = self.panel.phone_list.arrangedSubviews()[0]
            rect = button.convertRect_toView_(button.bounds(), card)
            self.assertGreaterEqual(rect.origin.x, -1)
            self.assertLessEqual(rect.origin.x + rect.size.width, card.bounds().size.width + 1)
            self.assertFalse(self.window.window.isVisible())
        with patch.object(ScreenViewWindow, 'show'):
            button.performClick_(None)
        self.assertEqual(sent[0]['action'], 'request')
        self.assertTrue(feature.service.viewing(FIRST))
        feature.timer.stop()
        self.panel.refresh()
        self.assertEqual(self.buttons()[0].title(), 'Stop screen view')
        self.buttons()[0].performClick_(None)
        self.assertEqual(sent[-1]['action'], 'stop')
        self.assertFalse(feature.service.viewing(FIRST))
