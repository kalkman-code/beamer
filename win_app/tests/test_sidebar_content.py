"""Exercise the Windows sidebar status and footer in Settings."""

from itertools import product
import sys
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox, QStyle, QStyleOptionButton

import test_map160
import test_qtport_pages as fixture
from core import protocol
from core.response_time import FRESH_SECONDS
import kvm_bridge_win as kvm
from test_whole_window_response_metrics import SampleLink
from test_overview_scrolled import automatic_audio_warning


SIZES = ((640, 540), (640, 728), (1004, 728))
APPEARANCES = ('light', 'dark')
AUDIO_STATES = ('', 'Audio forwarding is unavailable: the Opus audio codec is missing.')


class SidebarContent(test_map160.PageMap):
    def test_compact_about_shows_the_version_and_opens_the_website_link(self):
        self.overview()
        self.window.resize(640, 540)
        fixture.settle(self.app)
        self.click(self.window.sidebar.foot)
        dialog = next(box for box in self.window.findChildren(QMessageBox) if box.isVisible())
        self.addCleanup(dialog.close)
        # Qt's macOS build drops QMessageBox titles (Apple's guideline), so the
        # title only shows on the Windows and Linux builds this app ships on.
        if sys.platform != 'darwin':
            self.assertEqual(dialog.windowTitle(), 'About Beamer')
        message = next(label for label in dialog.findChildren(QLabel) if kvm.HOME_PAGE in label.text())
        self.assertIn(f'Beamer {kvm.VERSION}', message.text())
        self.assertIn(kvm.HOME_PAGE_TEXT, message.text())
        self.assertTrue(message.openExternalLinks())
        # Capture the link locally while still exercising the dialog's real link hit target.
        activated = []
        message.setOpenExternalLinks(False)
        message.linkActivated.connect(activated.append)
        contents = message.contentsRect()
        rich_text = QTextDocument(message)
        rich_text.setDocumentMargin(0)
        rich_text.setDefaultFont(message.font())
        rich_text.setHtml(message.text())
        rich_text.setTextWidth(contents.width())
        layout = rich_text.documentLayout()
        points = [QPoint(x, y) for y in range(contents.height())
                  for x in range(4, min(contents.width(), 40), 4)
                  if layout.anchorAt(QPointF(x, y)) == kvm.HOME_PAGE]
        self.assertTrue(points)
        point = points[len(points) // 2]
        QTest.mouseClick(message, Qt.MouseButton.LeftButton, pos=contents.topLeft() + point)
        self.assertEqual(activated, [kvm.HOME_PAGE])

    def test_receiver_connects_during_header_refresh(self):
        page = self.overview()
        window = self.window
        peer = protocol.read_id(window._peer_entries[0]['id'])
        name = window._label_of(peer)
        window._set_status(kvm.ServerState.WAITING, '')

        def incoming_links():
            # Model the receiver callback arriving after the GUI has read its previous state.
            if window._status is kvm.ServerState.WAITING:
                window._set_status(kvm.ServerState.CONNECTED, '')
            return {peer}

        with patch.object(window.server, 'links', side_effect=incoming_links), \
                patch.object(window, '_settings_window_active', return_value=True), \
                patch.object(window, '_sync_refresh_timer'):
            window._refresh_window(timed=True)
            self.assertEqual(page.identity.text(), f'{name} · Connected')
            self.assertEqual(window.sidebar.link_word.text(), 'Connected')

    def test_outgoing_link_and_response_card_stay_in_agreement(self):
        page = self.overview()
        window = self.window
        sidebar = window.sidebar
        peer = protocol.read_id(window._peer_entries[0]['id'])
        name = window._label_of(peer)
        now = 10.0
        link = SampleLink(lambda: now)

        with patch.object(window.audio_service, 'snapshot') as audio, \
                patch.object(window.server, 'links', return_value=set()), \
                patch.object(window.sender.links, '_link', side_effect=lambda ident: link if ident == peer else None), \
                patch.object(window.sender.links, 'up', side_effect=lambda ident: ident == peer and link.live()), \
                patch.object(window, '_settings_window_active', return_value=True):
            window._set_status(kvm.ServerState.WAITING, '')
            for appearance, size, warning in product(APPEARANCES, SIZES, AUDIO_STATES):
                audio.return_value = {'available': not warning, 'unavailable_reason': warning}
                window._apply_appearance(appearance)
                window.resize(*size)
                fixture.settle(self.app)
                link.connected = True
                for scenario, timing, connected in (('fresh', '31 ms', True),
                                                     ('expired', 'Not measured', True),
                                                     ('disconnected', 'Not measured', False)):
                    with self.subTest(appearance=appearance, size=size, warning=bool(warning), scenario=scenario):
                        if scenario == 'fresh':
                            self.assertTrue(link.samples.report(31))
                        elif scenario == 'expired':
                            now += FRESH_SECONDS + 0.001
                        else:
                            link.stop()
                        with patch.object(window, '_header_response_time', wraps=window._header_response_time) as read:
                            if connected:
                                with patch.object(window, '_sync_refresh_timer'):
                                    window._refresh_window(timed=True)
                            else:
                                page.refresh(measurement=True)
                            read.assert_called_once_with()
                        window.refresh_timer.stop()
                        fixture.settle(self.app)
                        self.assertEqual(window.size().toTuple(), size)
                        status = 'Connected' if connected else 'Waiting'
                        summary = f'Connected — {name}' if connected else status
                        self.assertEqual(sidebar.link_word.text(), status)
                        self.assertEqual(sidebar.link_led.accessibleName(), summary)
                        self.assertEqual(sidebar.link_led.toolTip(), summary)
                        self.assertEqual(sidebar.link_led.tone, 'signal' if connected else 'amber')
                        self.assertTrue(sidebar.link_led.visibleRegion().contains(sidebar.link_led.rect()))
                        self.assertEqual(sidebar.link_word.isVisibleTo(window), size[0] != 640)
                        if sidebar.link_word.isVisibleTo(window):
                            label = sidebar.link_word
                            self.assertGreaterEqual(label.contentsRect().width(), label.fontMetrics().horizontalAdvance(status))
                        self.assertEqual(page.identity.text(), name + (' · Connected' if connected else ' · Offline'))
                        self.assertEqual(page.delay.text(), timing)
                        self.assertEqual(page.history.samples, [31] if scenario == 'fresh' else [])
                        self.assertEqual(window._status, kvm.ServerState.WAITING)
                        self.scroll_to_control(page.identity)
                        self.assertTrue(page.identity.visibleRegion().contains(page.identity.rect()))
                        self.assertEqual(page.identity.displayed_text(), page.identity.text())
                        self.assertTrue(page.connection.rect().contains(
                            QRect(page.identity.mapTo(page.connection, QPoint()), page.identity.size())))

    def test_footer_exposes_version_and_website_with_and_without_audio_warning(self):
        page = self.overview()
        window = self.window
        sidebar = window.sidebar
        foot = sidebar.foot
        for appearance, size, warning in product(APPEARANCES, SIZES, AUDIO_STATES):
            with self.subTest(appearance=appearance, size=size, warning=bool(warning)):
                window._apply_appearance(appearance)
                window.resize(*size)
                with automatic_audio_warning(window.audio_service, warning):
                    page.refresh()
                    fixture.settle(self.app)
                self.assertEqual(window.size().toTuple(), size)
                reason = page.audio_status
                if warning:
                    self.assertTrue(reason.isVisibleTo(window))
                    self.assertEqual(reason.accessibleName(), warning)
                else:
                    self.assertNotIn('codec is missing', reason.accessibleName())
                self.assertTrue(foot.isVisibleTo(window))
                self.assertTrue(foot.visibleRegion().contains(foot.rect()))
                self.assertTrue(sidebar.rect().contains(QRect(foot.mapTo(sidebar, QPoint()), foot.size())))
                self.assertLess(sidebar.navigation_scroll.geometry().bottom(), foot.mapTo(sidebar, QPoint()).y())
                viewport = sidebar.navigation_scroll.viewport()
                for button in sidebar._buttons.values():
                    self.assertTrue(viewport.rect().contains(QRect(button.mapTo(viewport, QPoint()),
                                                                   button.size())), button.text())
                self.assertIn(kvm.HOME_PAGE, foot.toolTip())
                if size[0] == 640:
                    self.check_about(foot)
                else:
                    self.check_website(foot)

    def check_about(self, foot):
        self.assertEqual(foot.accessibleName(), 'About Beamer')
        self.assertEqual(foot.text(), 'About')
        self.assertEqual(foot.displayed_text(), foot.text())
        option = QStyleOptionButton()
        foot.initStyleOption(option)
        content = foot.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, foot)
        self.assertGreaterEqual(content.width(), foot.fontMetrics().horizontalAdvance(foot.text()))
        self.assertGreaterEqual(content.height(), foot.fontMetrics().height())
        self.assertIn('About Beamer', foot.toolTip())
        for text in (kvm.VERSION, kvm.HOME_PAGE_TEXT, kvm.HOME_PAGE):
            self.assertIn(text, foot.accessibleDescription())
            self.assertIn(text, foot.toolTip())
        for keyboard in (False, True):
            with patch.object(kvm, 'QMessageBox') as box, patch.object(kvm.QDesktopServices, 'openUrl') as browser:
                if keyboard:
                    self.app.setActiveWindow(self.window)
                    self.window.sidebar.keyboard_mode = True
                    foot.setFocus(Qt.FocusReason.TabFocusReason)
                    self.assertIs(self.app.focusWidget(), foot)
                    QTest.keyClick(foot, Qt.Key.Key_Space)
                else:
                    self.click(foot)
                box.assert_called_once_with(self.window)
                dialog = box.return_value
                dialog.setWindowTitle.assert_called_once_with('About Beamer')
                self.assertIn(f'Beamer {kvm.VERSION}', dialog.setText.call_args.args[0])
                self.assertIn(f'href="{kvm.HOME_PAGE}"', dialog.setText.call_args.args[0])
                dialog.show.assert_called_once_with()
                browser.assert_not_called()

    def check_website(self, foot):
        sidebar = self.window.sidebar
        version = sidebar.foot_version
        self.assertEqual(version.text(), f'Beamer {kvm.VERSION}')
        self.assertEqual(version.displayed_text(), version.text())
        self.assertTrue(version.visibleRegion().contains(version.rect()))
        self.assertLess(version.mapTo(sidebar, version.rect().bottomLeft()).y(),
                        foot.mapTo(sidebar, QPoint()).y())
        option = QStyleOptionButton()
        foot.initStyleOption(option)
        content = foot.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, foot)
        self.assertEqual(foot.text(), kvm.HOME_PAGE_TEXT)
        self.assertEqual(version.contentsRect().left(), content.left())
        self.assertGreaterEqual(content.width(), foot.fontMetrics().horizontalAdvance(foot.text()))
        self.assertGreaterEqual(content.height(), foot.fontMetrics().height())
        with patch.object(kvm.QDesktopServices, 'openUrl') as browser:
            self.click(foot)
            self.assertEqual(browser.call_args.args[0].toString(), kvm.HOME_PAGE)


    def test_packaged_build_shows_in_sidebar_footer(self):
        with patch.object(kvm, '_source_receipt', return_value={'source_sha': 'a' * 40, 'build_count': 12695}):
            self.assertEqual(kvm.packaged_build(), '12695')
            window = fixture.layout_fixture.SyntheticWindow(self.window.config_path)
            window.full_screen_timer.stop()
            window.refresh_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            def cleanup():
                window.server.stop()
                if window.audio_service is not None:
                    window.audio_service.close()
                if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
                    window.beam_endpoint.runtime.close()
                window.close()
                window.deleteLater()
                fixture.settle(self.app)
            self.addCleanup(cleanup)
            window.resize(1000, 720)
            window.show()
            fixture.settle(self.app)
            sidebar = window.sidebar
            version = sidebar.foot_version
            foot = sidebar.foot
            self.assertEqual(version.text(), f'Beamer {kvm.VERSION}\nBuild 12695')
            self.assertEqual(version.displayed_text(), version.text())
            self.assertTrue(version.isVisibleTo(window))
            self.assertTrue(version.visibleRegion().contains(version.rect()))
            self.assertGreaterEqual(version.height(), version.fontMetrics().height() * 2)
            self.assertLess(version.mapTo(sidebar, version.rect().bottomLeft()).y(),
                            foot.mapTo(sidebar, QPoint()).y())
            self.assertEqual(foot.text(), kvm.HOME_PAGE_TEXT)
            self.assertIn('Build 12695', foot.accessibleName())
            self.assertEqual(window._diagnostic_export()['producer']['app_build'], '12695')


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite(SidebarContent(name) for name in vars(SidebarContent) if name.startswith('test_'))
