import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
import app_config
import theme

OUT = Path(os.environ.get('BEAMER_TEST_RENDER_ROOT', Path(__file__).resolve().parents[2] / 'docs/uifix-01-11-2026'))


class UIFixTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        self.folder = tempfile.TemporaryDirectory()
        path = write_synthetic_settings(Path(self.folder.name))
        raw = app_config.load_settings(path)
        raw['portal_peek_enabled'] = True
        raw['effect_pace'] = 1.7861673810840708
        app_config.write_settings(path, raw)
        self.window = SyntheticWindow(path)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.sidebar._foot_text = 'Beamer 1.6.0-alpha.2\nBuild 5237'
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._select_page('design')
        self.window.show()
        for _ in range(5):
            self.app.processEvents()

    def tearDown(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.folder.cleanup()

    def test_design_no_live_portals_and_rounded_pace(self):
        self.window._config.effect_pace = 1.7861673810840708
        ledger = self.window._page_ledgers['design']
        ledger.refresh_states()
        ledger.select('effect-pace')
        for _ in range(5):
            self.app.processEvents()
        records = ledger._records
        self.assertNotIn('Live portals', [cap.title for _, cap in records])
        self.assertFalse(hasattr(self.window, 'portal_peek_settings'))
        item, capability = next((item, cap) for item, cap in records if cap.key == 'effect-pace')
        self.assertEqual(capability.state_text(), '1.79× pace')
        # Grouped Design (3d35429a6) retired the register's pace chip; the saved pace now shows
        # through the Playback panel's length readout, which must be rounded and on screen.
        readout = self.window.length_readout
        self.assertTrue(item.isAncestorOf(readout))
        self.assertTrue(readout.isVisible())
        self.assertRegex(readout.text(), r'^\d+\.\d{1,2} s$')
        shown = [label.text() for label in ledger.findChildren(QLabel) if label.isVisible()]
        self.assertFalse([text for text in shown if '1.786' in text])
        self.assertIn('two_portals', self.window.glow_style_choice._items)
        parent = readout.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(readout)
                self.app.processEvents()
                rect = readout.rect().translated(readout.mapTo(parent.viewport(), QPoint()))
                self.assertTrue(parent.viewport().rect().contains(rect), (parent.viewport().rect(), rect))
            parent = parent.parentWidget()
        self.assertTrue(self.window.grab().save(str(OUT / 'qt-design.png')))

    def test_saved_on_inert_at_start_tick_and_permission_change(self):
        import kvm_bridge_win
        feature = self.window.portal_feature
        self.window._input_controller_blocked = True
        kvm_bridge_win.WindowsApplication._start_receiver(self.window, self.window._config)
        kvm_bridge_win.WindowsApplication._start_sending(self.window, self.window._config)
        with patch.object(feature.capture, 'request_permission') as permission:
            feature.change(True)
            feature.tick()
            self.assertFalse(feature.runtime.enabled)
            self.assertFalse(feature.timer.isActive())
            permission.assert_not_called()
        self.window._input_controller_blocked = False
        self.assertTrue(self.window._config.portal_peek_enabled)

    def test_footer_minimum_height(self):
        minimum = self.window.minimumSize()
        for appearance, width in ((appearance, width) for appearance in ('dark', 'light')
                                  for width in (minimum.width(), 640, 900)):
            self.window._apply_appearance(appearance)
            self.window.resize(width, minimum.height())
            for _ in range(5):
                self.app.processEvents()
            sidebar = self.window.sidebar
            for key, button in sidebar._buttons.items():
                sidebar.select(key)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                # The selected row is revealed by a zero-delay fit after the viewport resizes
                # (a50849e33), so the check waits for posted layout and that queued fit.
                for _ in range(7):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.app.processEvents()
                # 402ffa866 groups the version and website link inside a footer widget.
                # Compare the whole footer and the button in sidebar coordinates.
                footer_widget = sidebar.foot.parentWidget()
                footer = footer_widget.rect().translated(footer_widget.mapTo(sidebar, QPoint()))
                rect = button.geometry()
                rect.moveTopLeft(button.mapTo(sidebar, QPoint()))
                viewport = sidebar.navigation_scroll.viewport()
                self.assertFalse(rect.intersects(footer), (width, key, rect, footer))
                visible_rect = button.rect()
                visible_rect.moveTopLeft(button.mapTo(viewport, QPoint()))
                self.assertTrue(viewport.rect().contains(visible_rect),
                                (width, key, viewport.rect(), visible_rect))
                self.assertEqual(self.window._page, key)
            self.assertTrue(sidebar.rect().contains(footer))
            self.assertEqual(sidebar.navigation_scroll.horizontalScrollBar().maximum(), 0)
            print(f'Qt {appearance}: window {width}×{minimum.height()}, footer {footer}; '
                  'all page buttons clicked and fully visible above footer')
            self.assertTrue(self.window.grab().save(str(OUT / f'qt-minimum-{width}-{appearance}.png')))
