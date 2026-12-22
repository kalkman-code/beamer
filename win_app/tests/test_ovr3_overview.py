"""The Qt Overview fits the default window, shows a way into each setting and keeps each
quick control in step with its page. Real QTest events on synthetic offscreen settings."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import PropertyMock, patch

import qt_geometry_collector
import test_map160

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QAccessible, QFontMetrics, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caption_pixels import erase_caption, painted_caption_bounds

import app_config
import overview_page
import platform_parts
from core import audio_product, crossing_state, overview as model, profiles, protocol
import test_qtport_pages as fixture
from test_overview_scrolled import automatic_audio_warning
import theme
import tokens

DEFAULT_SIZE = (900, 640)
SIZES = (DEFAULT_SIZE, (640, 540), (840, 600), (1100, 700), (1280, 800), (1440, 900), (1840, 2000), (2560, 1440))
SIDEBAR_SIZES = ((640, 540), (640, 728), (1004, 540), (1004, 728))


def load_tests(loader, tests, pattern):
    # Restrict discovery to this module. The map fixture runs its own tests separately.
    return unittest.TestSuite(OverviewOVR3(name) for name in sorted(vars(OverviewOVR3)) if name.startswith('test_'))


class OverviewOVR3(test_map160.PageMap):
    @staticmethod
    def history_trace_pixels(chart):
        image = chart.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        signal = QColor(theme.colour('signal'))
        if chart.samples:
            metrics = QFontMetrics(theme.font(theme.TYPE['small']))
            ticks = model.latency_scale(chart.samples)
            left = metrics.horizontalAdvance(f'{ticks[-1]:g} ms') + 9
            top = 10
            right = chart.width() - 12
            bottom = chart.height() - 19 - metrics.height()
        else:
            left, top, right, bottom = 0, 0, chart.width(), chart.height()
        return sum(
            1
            for x in range(max(0, int(left)), min(image.width(), int(right)))
            for y in range(max(0, int(top)), min(image.height(), int(bottom)))
            if max(abs(image.pixelColor(x, y).red() - signal.red()),
                   abs(image.pixelColor(x, y).green() - signal.green()),
                   abs(image.pixelColor(x, y).blue() - signal.blue())) < 30
        )

    def test_quick_controls_and_connection_details_have_separate_homes(self):
        self.prepare()
        page = self.overview()
        self.assertEqual(set(page.controls), {'profile', 'crossing', 'send', 'receive'})
        self.assertEqual(set(page.links), {'computers'})
        before = Path(self.window.config_path).read_bytes()
        quick = page.groups['quick']
        self.assertEqual(quick.rows, [page.rows[key] for key in ('crossing', 'send', 'receive')])
        self.assertFalse(quick.isAncestorOf(page.connection_details))
        self.assertFalse(page.node_switch.isVisibleTo(self.window))
        self.assertFalse(page.fields.isVisibleTo(self.window))
        for key in ('crossing', 'send', 'receive'):
            self.assertTrue(page.controls[key].isVisibleTo(self.window))
            self.assertTrue(page.reasons[key].text())
        self.click(page.connection_link)
        self.assertEqual(self.window._page, 'computers')
        section = self.window.settings_destinations['computers', 'connection'][0]
        self.assertTrue(section.isAncestorOf(page.connection_details))
        self.assertTrue(page.node_switch.isVisibleTo(self.window))
        self.assertTrue(page.fields.isVisibleTo(self.window))
        self.assertEqual({key for key, card in page.live_fields.items() if card.isVisible()},
                         {key for key, _, _ in page._field_data})
        self.assertTrue(page.node_policy.isVisibleTo(self.window))
        self.back_in_settings()
        self.assertEqual(self.window._page, 'overview')
        self.assertFalse(page.connection_details.isVisibleTo(self.window))
        self.assertEqual(Path(self.window.config_path).read_bytes(), before)

    def test_connection_tiles_refresh_on_computers_without_visiting_overview(self):
        window = self.window
        self.click(window.sidebar._buttons['computers'])
        page = window.overview_page
        self.assertEqual(window._page, 'computers')
        self.assertTrue(page.fields.isVisibleTo(window))
        with patch.object(window, '_settings_window_active', return_value=True):
            for status in ('Input on this PC', 'Driving the paired computer'):
                with self.subTest(status=status), patch.object(window, '_drive_status', return_value=status):
                    window._refresh_window()
                    fixture.settle(self.app)
                    self.assertEqual(page.live_fields['input'].value.accessibleName(), status)
                    self.assertTrue(page.live_fields['input'].isVisibleTo(window))
        self.assertFalse(page.quick.isVisibleTo(window))

    def test_node_status_keeps_the_standard_card_text_inset(self):
        self.prepare()
        page = self.overview()
        self.click(page.connection_link)
        card = page.node_card
        status = QRect(page.node_status.mapTo(card, QPoint()), page.node_status.size())
        self.assertEqual(status.left(), page.node_switch.mapTo(card, QPoint()).x())
        self.assertEqual(status.right(), card.layout().contentsRect().right())

    def test_overview_uses_roomy_group_gaps_on_tall_windows(self):
        self.prepare()
        page = self.overview()
        for size in ((1227, 1296), (1840, 1296)):
            with self.subTest(size=size):
                self.window.resize(*size)
                page.refresh()
                fixture.settle(self.app)
                for spacing in (page.quick_grid.verticalSpacing(), page.panel.layout().spacing()):
                    self.assertGreaterEqual(spacing, 40)
                    self.assertLessEqual(spacing, 48)

    def test_dark_minimum_transfers_actions_clear_the_fixed_footer(self):
        self.prepare()
        window = self.window
        window.resize(640, 540)
        window._apply_appearance('dark')
        window._select_page('transfers')
        fixture.settle(self.app)
        button = window.files_page.send_folder
        self.scroll_to_control(button)
        footer = window.footer_note.parentWidget()
        button_bottom = button.mapTo(window, QPoint(0, button.height())).y()
        scroll = window.stack.currentWidget()
        geometry = lambda widget: (widget.geometry().getRect(),
                                   widget.mapTo(window, QPoint(0, widget.height())).y())
        self.assertLessEqual(button_bottom, footer.mapTo(window, QPoint()).y(),
                             f'Send folder action is covered: button={button.geometry().getRect()}, '
                             f'viewport={scroll.viewport().geometry().getRect()}, '
                             f'document={scroll.widget().geometry().getRect()}, '
                             f'scroll={scroll.verticalScrollBar().value()}/{scroll.verticalScrollBar().maximum()}, '
                             f'viewport-bottom={geometry(scroll.viewport())}, stack={geometry(window.stack)}, '
                             f'body={geometry(window._body)}, content={geometry(window._zoom_content)}, '
                             f'zoom-viewport={geometry(window._zoom_view.viewport())}')

    def test_minimum_audio_route_link_clears_the_fixed_footer(self):
        self.prepare()
        window = self.window
        window.resize(640, 540)
        for appearance in ('light', 'dark'):
            with self.subTest(appearance=appearance):
                window._apply_appearance(appearance)
                window._select_page('audio')
                window.audio_page.open_more()
                fixture.settle(self.app)
                link = window.audio_page.preferences.rows[-1]
                self.scroll_to_control(link)
                footer = window.footer_note.parentWidget()
                link_bottom = link.mapTo(window, QPoint(0, link.height())).y()
                footer_top = footer.mapTo(window, QPoint()).y()
                self.assertLessEqual(link_bottom, footer_top,
                                     f'Route media keys is covered in {appearance}: '
                                     f'link={link.geometry().getRect()}, footer={footer.geometry().getRect()}, '
                                     f'scroll={window.stack.currentWidget().verticalScrollBar().value()}/'
                                     f'{window.stack.currentWidget().verticalScrollBar().maximum()}')

    def test_readiness_does_not_show_an_unexplained_error_in_the_sidebar(self):
        from kvm_bridge_win import ServerState
        self.prepare()
        window = self.window
        window._select_page('readiness')
        with patch.object(window, '_header_response_time',
                          return_value=('Synthetic computer', None, False)):
            window._refresh_response_time(ServerState.ERROR, 'fault')
        self.assertEqual(window.sidebar.link_word.text(), 'Waiting')
        self.assertEqual(window.sidebar.link_led.tone, 'off')

    def test_overview_at_1280x800(self):
        self.check_overview_size((1280, 800))

    def test_overview_at_1840x2000(self):
        self.check_overview_size((1840, 2000))

    def test_empty_response_chart_uses_only_the_timing_label(self):
        from kvm_bridge_win import ServerState

        self.prepare()
        window = self.window
        page = self.overview()
        chart = page.history
        response = self.enterContext(patch.object(window, '_header_response_time'))
        cases = (
            ('paired without samples', protocol.read_id(window._peer_entries[0]['id']),
             ('Synthetic computer 1', None, True)),
            ('no connected computer', None, ('', None, False)),
        )
        for scheme in ('light', 'dark'):
            window._appearance_chosen(scheme)
            for state, peer, result in cases:
                window._response_peer_id = peer
                window._status = ServerState.CONNECTED
                response.return_value = result
                for size in ((640, 540), (688, 540), (840, 600), (900, 640),
                             (1280, 800), (1440, 900), (1840, 2000), (2560, 1440)):
                    with self.subTest(scheme=scheme, state=state, size=size):
                        window.resize(*size)
                        page.refresh(measurement=True)
                        fixture.settle(self.app)
                        self.assertEqual(chart.samples, [])
                        self.assertTrue(chart.isHidden())
                        with patch.object(overview_page, 'QPainter') as painter:
                            chart.paintEvent(None)
                            painter.assert_not_called()
                        self.assertEqual(page.delay.displayed_text(), 'Not measured')
                        self.assertTrue(page.delay.visibleRegion().contains(page.delay.rect()))
                        timing = page.delay.grab().toImage()
                        background = timing.pixel(0, 0)
                        self.assertTrue(any(timing.pixel(x, y) != background
                                            for y in range(timing.height())
                                            for x in range(timing.width())), 'Timing caption did not paint')
                        timing_bottom = page.delay.mapTo(page.connection, page.delay.rect().bottomLeft()).y()
                        self.assertLessEqual(page.connection.height() - timing_bottom, 8)

    def check_overview_size(self, size):
        self.prepare()
        page = self.overview()
        self.window.resize(*size)
        fixture.settle(self.app)
        self.assertEqual(self.window.size().toTuple(), size)
        self.assert_fits(page, size)
        self.viewport_geometry(page)
        if capture := getattr(self, 'capture_widget', None):
            capture(self.window, 'Overview at {}x{}'.format(*size))

    def test_overview_switch_accepts_the_parent_offer_and_leaves_locally(self):
        from node_window import NodeWindow
        from core.tests.test_node_integration import NodeIntegrationTests, HERE, PARENT, node, policy

        self.prepare()
        window = self.window
        page = self.overview()
        paired = NodeIntegrationTests()
        paired.pair()
        paired.documents[HERE]['peers'][0].update(name='Synthetic parent', label='Synthetic parent')
        session = paired.sessions[HERE]
        settings = policy()
        settings['values']['resistance_px'] = 297
        paired.sessions[PARENT].request_parent(HERE, settings, local_consent=True)
        paired.drain()
        self.assertEqual(node.runtime_role(paired.documents[HERE]), 'full')
        raw = window._window_settings()
        restarted = []
        with patch.object(window, '_window_settings', side_effect=lambda *a, **k: {**raw, **paired.documents[HERE]}), \
                patch.object(window, 'node_session', session), \
                patch.object(window, '_restart_for_node_mode', lambda: restarted.append('node')), \
                patch.object(window, '_reconcile_displays', lambda *a, **k: None):
            # The patched reader adds Node fields the synthetic file lacks; a display reconcile would
            # try to persist them and the membership guard would rightly refuse it.
            page.refresh()
            fixture.settle(self.app)
            self.assertTrue(page.node_switch.isEnabled())
            self.assertFalse(page.node_switch.isChecked())
            self.assertTrue(page.groups['profile'].isVisibleTo(window))
            self.click(page.connection_link)
            self.click(page.node_switch)
            paired.drain()
            self.assertEqual(node.load_record(paired.documents[HERE])['status'], 'active')
            self.assertEqual(paired.documents[HERE]['crossing']['resistance_px'], 297)
            self.assertTrue(page.node_switch.isChecked())
            self.assertFalse(page.controls['send'].isEnabled())
            # The readiness link is a local control too, so Node mode greys it like the others.
            self.assertFalse(page.attention_link.isEnabled())
            QTest.mouseClick(page.attention_link, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertEqual(window._page, 'computers')
            self.assertTrue(page.groups['profile'].isHidden())
            self.assertFalse(page.profile_manage.isEnabled())
            self.assertIn('Settings follow', page.node_status.text())
            window.resize(*window.minimumSize().toTuple())
            fixture.settle(self.app)
            self.reveal(page.node_status)
            self.assertTrue(page.node_status.visibleRegion().contains(page.node_status.rect()))
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')
            self.assertTrue(all(page.rows[key].isHidden() for key in model.QUICK_HELP))
            self.assertTrue(page.connection_link.isEnabled())
            self.click(page.connection_link)
            self.reveal(page.node_switch)
            self.capture_state('Parent policy applied and local controls are read-only', page.node_switch)
            managed = NodeWindow(session, restart=lambda: restarted.append('full'))
            self.addCleanup(managed.close)
            managed.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            managed.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            managed.show()
            self.assertTrue(managed.leave_button.isChecked())
            self.assertEqual(managed.following.text(), 'Settings follow Synthetic parent.')
            if capture := getattr(self, 'capture_widget', None):
                capture(managed, 'Managed Overview before turning Node mode off')
            QTest.mouseClick(managed.leave_button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            QTest.mouseClick(managed.keep_button, Qt.MouseButton.LeftButton)
            self.assertEqual(node.runtime_role(paired.documents[HERE]), 'full')
            self.assertFalse(managed.leave_button.isChecked())
            page.refresh()
            fixture.settle(self.app)
            self.assertFalse(page.node_switch.isChecked())
            self.assertTrue(page.controls['send'].isEnabled())
            self.assertTrue(page.attention_link.isEnabled())
            self.assertTrue(page.profile_manage.isEnabled())
            self.back_in_settings()
            self.assertTrue(page.groups['profile'].isVisibleTo(window))
            self.capture_state('Full Overview after local control is restored', page.controls['send'])
        self.assertEqual(restarted, ['node', 'full'])

    def test_manage_selected_computer_waits_for_the_first_node_refresh(self):
        import sys
        import overview_page
        faults = []
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
        self.prepare()
        # The window's own Overview is refreshed while the fixture starts, so a fresh page shows the
        # state a click can meet before its first Node refresh.
        host = QWidget()
        self.addCleanup(host.deleteLater)
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        # The page takes over the shell's heading row, as the window's page shell builds it.
        heading = QWidget()
        QHBoxLayout(heading).addWidget(QLabel('Overview'))
        layout.addWidget(heading)
        with patch.object(overview_page.OverviewPage, 'refresh_node', lambda *_args: None), \
                patch.object(sys, 'excepthook', lambda *info: faults.append(info[1])):
            page = overview_page.OverviewPage(self.window, layout)
            layout.addWidget(page.connection_details)
            host.resize(900, 640)
            host.show()
            fixture.settle(self.app)
            button = page.node_policy
            # A click that lands before the Node state loads must not reach a missing computer.
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertEqual([fault for fault in faults if isinstance(fault, AttributeError)], [])
            self.assertFalse(button.isVisibleTo(host))
            self.assertIsNone(page._node_peer)

    def frame(self, name):
        """Keep a named still where the Windows run collects them; plans also record timeline frames."""
        folder = os.environ.get('BEAMER_MAP160_EVIDENCE')
        if folder:
            path = Path(folder) / 'ovr3'
            path.mkdir(parents=True, exist_ok=True)
            self.assertTrue(self.window.grab().save(str(path / (name + '.png'))), name)

    def scroll_top(self):
        self.window.stack.currentWidget().verticalScrollBar().setValue(0)
        fixture.settle(self.app)

    def reveal(self, widget):
        parent = widget.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent is not None:
            parent.ensureWidgetVisible(widget, 0, 0)
            fixture.settle(self.app)

    def click(self, widget):
        self.reveal(widget)
        return super().click(widget)

    def hover(self, button, on=True):
        # Offscreen Qt has no pointer; the enter and leave events are what a real pointer sends.
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter if on else QEvent.Type.Leave))
        fixture.settle(self.app)
        self.assertEqual(bool(button.property('hovered')), on)

    def press_sidebar(self, key):
        button = self.window.sidebar._buttons[key]
        self.assertGreater(button.width(), 0, key)
        self.assertGreater(button.height(), 0, key)
        self.assertTrue(button.visibleRegion().contains(button.rect()), key)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window._page, key)

    def assert_status_labels_in_viewport(self, page, active_label=None):
        viewport = self.window.stack.currentWidget().viewport()
        labels = {}
        for key, label in page.reasons.items():
            row = page.rows[key]
            row_rect = QRect(row.mapTo(viewport, QPoint()), row.size())
            if label.isVisibleTo(self.window) and label.text() and viewport.rect().intersects(row_rect):
                labels[f'reason/{key}'] = label
        if active_label is not None:
            labels['audio status'] = active_label
        for key, label in labels.items():
            rect = QRect(label.mapTo(viewport, QPoint()), label.size())
            self.assertGreater(label.width(), 0, key)
            self.assertGreater(label.height(), 0, key)
            self.assertTrue(viewport.rect().contains(rect), (key, rect, viewport.rect()))
            self.assertTrue(label.visibleRegion().contains(label.rect()), key)
            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), key)

    def viewport_geometry(self, page, *, attention=False):
        window = self.window
        self.assertEqual(window._page, 'overview')
        self.assertEqual(self.app.platformName(), 'offscreen')
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
        self.assertTrue(window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertFalse(window.sidebar.keyboard_mode)
        scroll = window.stack.currentWidget()
        viewport = scroll.viewport()
        document = scroll.widget()
        vertical = scroll.verticalScrollBar()
        minimum_height = window.height() <= window.minimumHeight() and window._ui_zoom <= 1
        context_only = minimum_height and page._node_state.checked
        whole_body = (window.width() <= 640 and context_only) or window.width() >= 1440
        self.assertEqual(vertical.value(), 0)
        if whole_body:
            self.assertEqual(vertical.maximum(), 0, (window.size().toTuple(),
                                                     document.height(), viewport.height(), vertical.maximum()))
            self.assertLessEqual(document.height(), viewport.height())
        self.assertEqual(document.mapTo(viewport, QPoint()), QPoint())
        self.assertEqual(page.attention.isVisibleTo(window), attention)
        connection = page.rows['computers']
        self.assertTrue(connection.contentsRect().contains(connection.header.geometry()))

        if minimum_height:
            self.assertTrue(page.connection_metrics.isHidden())
        self.assertFalse(page.quick.isHidden())
        self.assertFalse(page.node_switch.isVisibleTo(window))
        self.assertFalse(page.connection_details.isVisibleTo(window))
        groups = {group for group, _title, _rows in model.GROUPS
                  if group == 'computers' or not context_only}
        expected = {key for group, _title, rows in model.GROUPS if group in groups for key, _caption, _kind in rows}
        expected.add('profile')
        groups.add('profile')
        visible_rows = {key for key, row in page.rows.items() if row.isVisibleTo(window)}
        self.assertEqual(visible_rows, expected | {'computers'} | ({'readiness'} if attention else set()))
        views = {'panel': page.panel, 'pair': page.pair,
                 'manage/profile': page.profile_manage, 'scope/profile': page.profile_scope}
        if page.history.isVisibleTo(window):
            views['chart'] = page.history
        for key, group in page.groups.items():
            if key in groups:
                views[f'group/{key}'] = group
                views[f'heading/{key}'] = page.headings[key]
        for key, card in page.live_fields.items():
            if card.isVisibleTo(window):
                views[f'field/{key}'] = card
        for key in expected:
            if key in page.controls:
                views[f'control/{key}'] = page.controls[key]
        for key in expected | {'computers'}:
            views[f'row/{key}'] = page.rows[key]
            if key in page.links:
                views[f'arrow/{key}'] = page.links[key]
        if attention:
            views['attention'] = page.attention
            views['row/readiness'] = page.rows['readiness']

        bounds = {}
        for key, widget in views.items():
            rect = QRect(widget.mapTo(viewport, QPoint()), widget.size())
            self.assertTrue(widget.isVisibleTo(window) and rect.isValid(), (key, rect))
            self.assertTrue(document.rect().contains(rect), (key, rect, document.rect()))
            if whole_body or key in ('chart', 'node', 'attention') or key.endswith('/profile'):
                self.assertTrue(viewport.rect().contains(rect), (key, rect, viewport.rect()))
                self.assertTrue(widget.visibleRegion().contains(widget.rect()), key)
            bounds[key] = rect.getRect()
        return dict(document=document.geometry().getRect(), viewport=viewport.rect().getRect(),
                    scroll=vertical.maximum(), views=bounds)

    def assert_fits(self, page, size):
        window = self.window
        scroll = window.stack.currentWidget()
        column = scroll.column_fit.column
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, size)
        self.assertGreaterEqual(page.panel.width(), column.width() - 2, size)
        expected_width = scroll.contentsRect().width() - 16 - 2 * tokens.GROUPED['column_inset']
        self.assertAlmostEqual(column.width(), expected_width, delta=1, msg=f'settings column at {size}')
        self.assertEqual(tuple(page.groups), ('profile', *(group for group, _name, _rows in model.GROUPS)))
        quick = [card for key, card in page.groups.items()
                 if key not in ('computers', 'profile') and card.isVisibleTo(window)]
        viewport_height = scroll.viewport().height()
        columns = (1 if column.width() < overview_page.NARROW_WIDTH or 1050 <= viewport_height < 1500
                   else model.section_columns(column.width(), compact=True))
        self.assertEqual(len({card.mapTo(page.panel, QPoint()).x() for card in quick}),
                         min(columns, len(quick)))
        self.assertAlmostEqual(page.connection.width(), page.panel.width(), delta=1)
        if size == (1840, 2000):
            self.assertGreaterEqual(page.panel.width() / scroll.viewport().width(), .60)
        profile = page.groups['profile']
        self.assertTrue(page.header.isAncestorOf(profile))
        self.assertEqual(page.header.x(), page.panel.x())
        self.assertAlmostEqual(page.header.width(), page.panel.width(), delta=1)
        header_bottom = page.header.mapToGlobal(QPoint(0, page.header.height() - 1)).y()
        self.assertLess(header_bottom, page.panel.mapToGlobal(QPoint()).y())
        self.assertTrue(page.header.rect().contains(profile.geometry()))
        for group, heading in page.headings.items():
            if group != 'profile' and heading.isVisibleTo(window):
                self.assertIs(heading, page.groups[group].title)
            self.assertGreaterEqual(heading.height(), heading.heightForWidth(heading.width()), group)
        for key, caption in page.captions.items():
            if not caption.isVisibleTo(window):
                continue
            self.assertNotIn('…', caption.text(), key)
            if caption.wordWrap():
                self.assertGreaterEqual(caption.height() + 1, caption.heightForWidth(caption.width()), key)
            else:
                self.assertGreaterEqual(caption.contentsRect().width(),
                                        caption.fontMetrics().horizontalAdvance(caption.text()), key)
        for key, link in page.links.items():
            if page.rows[key].isVisibleTo(window):
                self.assertGreaterEqual(link.height(), 30, key)
                labels = link.findChildren(type(page.attention_text))
                self.assertEqual(labels[-1].text(), '›', key)
                self.assertNotEqual(labels[0].text(), '', key)
                self.assertTrue(link.isVisibleTo(window), key)
        for key, control in page.controls.items():
            if control.isVisibleTo(window):
                section = profile if key == 'profile' else page.panel
                rect = control.rect().translated(control.mapTo(section, QPoint()))
                self.assertTrue(section.rect().contains(rect), (key, rect.getRect()))

    def collector(self):
        path = os.environ.get('BEAMER_QT_GEOMETRY_COLLECTOR')
        folder = os.environ.get('BEAMER_MAP160_EVIDENCE')
        if not path:
            return None
        resolved = qt_geometry_collector.resolve_collector_path(path)
        if not folder:
            return None
        return qt_geometry_collector.load_collector('ovr3_geometry_collector', resolved)

    def test_collector_refuses_relative_path_and_loads_absolute_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / 'executed.txt'
            script = root / 'collector.py'
            script.write_text(
                f"from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n"
                f"COLLECTOR_OK = True\n",
                encoding='utf-8',
            )
            nested = root / 'sub'
            nested.mkdir()

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('BEAMER_QT_GEOMETRY_COLLECTOR', None)
                os.environ.pop('BEAMER_MAP160_EVIDENCE', None)
                self.assertIsNone(self.collector())

            previous_cwd = os.getcwd()
            try:
                os.chdir(root)
                for evidence in ('', str(root)):
                    for bad_path in ('collector.py', './collector.py', f'../{root.name}/collector.py'):
                        with self.subTest(evidence=bool(evidence), bad_path=bad_path), patch.dict(
                            os.environ,
                            {'BEAMER_QT_GEOMETRY_COLLECTOR': bad_path, 'BEAMER_MAP160_EVIDENCE': evidence},
                            clear=False,
                        ):
                            with self.assertRaises(ValueError):
                                self.collector()
                self.assertFalse(marker.exists())
            finally:
                os.chdir(previous_cwd)

            with patch.dict(
                os.environ,
                {'BEAMER_QT_GEOMETRY_COLLECTOR': str(script), 'BEAMER_MAP160_EVIDENCE': ''},
                clear=False,
            ):
                self.assertIsNone(self.collector())
            self.assertFalse(marker.exists())

            with patch.dict(
                os.environ,
                {'BEAMER_QT_GEOMETRY_COLLECTOR': str(root / 'missing.py'), 'BEAMER_MAP160_EVIDENCE': str(root)},
                clear=False,
            ):
                with self.assertRaises(FileNotFoundError):
                    self.collector()

            with patch.dict(
                os.environ,
                {'BEAMER_QT_GEOMETRY_COLLECTOR': str(root), 'BEAMER_MAP160_EVIDENCE': str(root)},
                clear=False,
            ):
                with self.assertRaises(ValueError):
                    self.collector()

            with patch.dict(
                os.environ,
                {'BEAMER_QT_GEOMETRY_COLLECTOR': str(nested / '..' / 'collector.py'), 'BEAMER_MAP160_EVIDENCE': str(root)},
                clear=False,
            ):
                loaded = self.collector()
            self.assertIsNotNone(loaded)
            self.assertTrue(loaded.COLLECTOR_OK)
            self.assertEqual(Path(loaded.__file__), script.resolve())
            self.assertTrue(marker.exists())

    def scene(self, collector, page, ident):
        containers = []
        cards = []
        for key, section in page.groups.items():
            if section.isVisibleTo(self.window):
                if key == 'computers':
                    cards.append((key + ':response-time', section, section.layout().contentsMargins().left()))
                    continue
                cards.append((key + ':heading', page.headings[key], 0))
                if key == 'profile':
                    cards.append((key + ':row', page.rows[key], 0))
                else:
                    cards.extend((f'{key}:row-{index}', row, row.line.contentsMargins().left())
                                 for index, row in enumerate(section.rows) if row.isVisibleTo(section))
        if page.attention.isVisibleTo(self.window):
            cards.append(('attention', page.attention, 0))
        cards.extend((f'field:{key}', card, 12) for key, card in page.live_fields.items()
                     if card.isVisibleTo(self.window))
        for key, card, inset in cards:
            containers.append(dict(id='overview-card:' + key, rect=[0, 0, card.width(), card.height()],
                                   minInset=inset, texts=collector.text_records(card, card, [])))
        return dict(id=ident, containers=containers)

    def test_fits_every_size_light_and_dark(self):
        import platform
        window = self.window
        self.assertEqual(window.size().toTuple(), DEFAULT_SIZE)
        self.prepare()
        page = self.overview()
        saved = window._config.appearance
        collector = self.collector()
        scenes = []
        measurements = []
        for appearance in ('light', 'dark'):
            window._appearance_chosen(appearance)
            for width, height in SIZES:
                with self.subTest(appearance=appearance, width=width):
                    if window.size().toTuple() != (width, height):
                        window.resize(width, height)
                    fixture.settle(self.app)
                    page.refresh()
                    fixture.settle(self.app)
                    self.assertEqual(window.size().toTuple(), (width, height))
                    self.assertEqual(window.appearance_choice.value, appearance)
                    self.assertNotIn('appearance', page.controls)
                    self.assert_fits(page, (width, height))
                    initial = self.viewport_geometry(page)
                    if width >= DEFAULT_SIZE[0] and height >= DEFAULT_SIZE[1]:
                        self.press_sidebar('features')
                        fixture.settle(self.app)
                        self.press_sidebar('overview')
                        immediate = self.viewport_geometry(page)
                        self.assertEqual(immediate, initial)
                        if capture := getattr(self, 'capture_widget', None):
                            capture(window, f'Overview {appearance} {width}x{height} immediately after sidebar return')
                        self.frame(f'immediate-{appearance}-{width}')
                        QTest.qWait(1000)
                        page.refresh()
                        fixture.settle(self.app)
                        final = self.viewport_geometry(page)
                        self.assertEqual(final, initial)
                        observed = dict(appearance=appearance, size=[width, height], visible_items=len(initial['views']))
                        for phase, geometry in (('before_sidebar', initial), ('immediate_after_sidebar', immediate),
                                                ('settled_after_sidebar', final)):
                            observed[phase] = dict(document=geometry['document'], viewport=geometry['viewport'],
                                                   column=geometry['views']['panel'])
                        measurements.append(observed)
                        print(json.dumps(observed), flush=True)
                    else:
                        self.scroll_top()
                    self.capture_state(f'Overview fit {appearance} {width}x{height}', page.headings['quick'])
                    self.frame(f'fit-{appearance}-{width}')
                    if collector is not None:
                        scenes.append(self.scene(collector, page, f'overview/{appearance}/{width}x{height}'))
        if collector is not None:
            manifest = dict(version=1, source=dict(sha=os.environ.get('MAP160_SOURCE_SHA', os.environ.get('TGDESK_SOURCE_SHA', '0' * 40)),
                            platform=platform.system() + '-Qt-offscreen', units='dp'),
                            expectedScenes=[scene['id'] for scene in scenes], scenes=scenes)
            (Path(os.environ['BEAMER_MAP160_EVIDENCE']) / 'ovr3-geometry.json').write_text(json.dumps(manifest, indent=2))
        if folder := os.environ.get('BEAMER_MAP160_EVIDENCE'):
            (Path(folder) / 'ovr5-viewport.json').write_text(json.dumps(measurements, indent=2) + '\n')
        window._appearance_chosen(saved)

    def test_actual_minimum_fits_overview(self):
        self.prepare()
        page = self.overview()
        self.window.resize(480, 300)
        fixture.settle(self.app)
        self.assertEqual(self.window.size().toTuple(), (640, 540))
        self.assertTrue(page.compact)
        self.viewport_geometry(page)

    def test_minimum_overview_controls_keep_their_labels_inside_their_bounds(self):
        self.prepare()
        page = self.overview()
        self.window.resize(640, 540)
        page._attention_reason = "Checking your settings"
        page._show_attention()
        fixture.settle(self.app)
        manage = page.profile_manage
        self.assertGreaterEqual(manage.width(), manage.fontMetrics().horizontalAdvance(manage.text()) + 8)
        control = page.controls['profile']
        widest = max(control.fontMetrics().horizontalAdvance(control.itemText(index))
                     for index in range(control.count()))
        self.assertGreaterEqual(control.width(), widest)
        self.assertGreaterEqual(page.attention.width(),
                                page.attention_text.fontMetrics().horizontalAdvance(page.attention_text.text()) + 16)

    def test_response_time_title_and_readout_share_the_card_content_edges(self):
        self.prepare()
        page = self.overview()
        window = self.window
        card = page.connection
        heading = page.headings['computers']
        link = page.connection_link
        node = page.node_switch
        inset = overview_page.WORDS_INSET
        scenes = []

        def rect(view):
            return QRect(view.mapTo(card, QPoint()), view.size())

        window._response_peer_id = protocol.read_id(window._peer_entries[0]['id'])
        with patch.object(window, '_header_response_time', return_value=('', None, False)):
            for size in ((1227, 1333), window.minimumSize().toTuple()):
                with self.subTest(size=size):
                    window.resize(*size)
                    page.refresh()
                    fixture.settle(self.app)
                    self.assertEqual(window.size().toTuple(), size)
                    self.assertEqual(card.property('vernier'), 'module')
                    self.assertEqual(heading.font().pixelSize(), node.font().pixelSize())
                    self.assertGreater(heading.font().weight(), node.font().weight())
                    title = rect(heading)
                    self.assertTrue(card.rect().contains(title))
                    self.assertEqual(title.left(), inset)
                    self.assertEqual(rect(page.delay).left(), inset)
                    self.assertTrue(page.history.isHidden())
                    self.assertGreaterEqual(rect(link).top() - title.bottom(), 5)
                    self.assertFalse(node.isVisibleTo(window))
                    self.assertGreater(card.mapTo(window, QPoint()).y(), page.header.mapTo(window, QPoint()).y())
                    self.assertEqual(QAccessible.queryAccessibleInterface(heading).text(QAccessible.Text.Name),
                                     'Response time')
                    self.assertEqual(link.accessibleName(), 'Connection details ›')
                    self.assertEqual(link.accessibleDescription(), 'Open this setting')
                    self.assertEqual(link.toolTip(), 'Connection details ›')
                    self.assertTrue(page.identity.text().endswith(' · Offline'))
                    self.assertEqual(page.identity.accessibleName(), page.identity.text())
                    self.assertIn(page.identity.text(), card.toolTip())
                    self.assertEqual(page.delay.accessibleName(), 'Response time: Not measured')
                    self.assertEqual(page.history.accessibleName(), 'Response history')
                    self.assertEqual(page.identity.displayed_text(), page.identity.text())
                    chevron = link.findChildren(type(page.connection_words))[-1]
                    texts = []
                    leading = (heading, page.connection_words, page.identity, page.delay)
                    for label in (*leading, chevron):
                        contents = label.contentsRect()
                        bounds = label.fontMetrics().boundingRect(label.text())
                        self.assertGreaterEqual(contents.width(), label.fontMetrics().horizontalAdvance(label.text()))
                        self.assertGreaterEqual(contents.height(), bounds.height())
                        position = label.mapTo(card, contents.topLeft())
                        text_rect = QRect(position, bounds.size())
                        self.assertTrue(card.rect().contains(text_rect), label.text())
                        item = dict(id=label.text(), rect=text_rect.getRect())
                        if label in leading:
                            item['group'] = 'leading'
                        texts.append(item)
                    scenes.append(dict(id=f'overview/offline/{size[0]}x{size[1]}', containers=[
                        dict(id='response-time', rect=card.rect().getRect(), minInset=inset, texts=texts)]))
            with patch.object(window.settings_filter, 'navigate') as destination:
                self.click(link)
                destination.assert_called_once_with('computers', 'connection', peer=protocol.id_text(page.peer_id))
        if output := os.environ.get('COMPLAYOUT2_OUT'):
            (Path(output) / 'response-geometry.json').write_text(json.dumps(scenes))

    def test_wide_overview_shows_each_fact_once_and_keeps_spare_height_out_of_cards(self):
        self.prepare()
        page = self.overview()
        window = self.window
        for size in ((1227, 1333), (1840, 1333)):
            with self.subTest(size=size):
                window.resize(*size)
                page.refresh()
                fixture.settle(self.app)
                shown = set(page._section_keys[1])
                self.assertFalse(page.fields.isVisibleTo(window))
                self.assertFalse(page.panel.isAncestorOf(page.fields))
                self.assertTrue(page.history.isHidden())
                for key in shown:
                    card = page.groups[key]
                    self.assertLessEqual(card.height(), card.sizeHint().height() + 1, key)
                self.assertEqual(page.pair.height(), page.pair.sizeHint().height())
                manage_right = page.profile_manage.mapTo(window, QPoint(page.profile_manage.width(), 0)).x()
                card_right = page.connection.mapTo(window, QPoint(page.connection.width(), 0)).x()
                self.assertLessEqual(abs(manage_right - card_right), 2)

    def test_disconnect_paints_the_full_timing_label_on_the_first_frame(self):
        from kvm_bridge_win import ServerState

        self.prepare()
        window = self.window
        window.resize(640, 540)
        page = self.overview()
        peer = protocol.read_id(window._peer_entries[0]['id'])
        with patch.object(window.server, 'links', return_value={peer}) as links, \
                patch.object(window.server, 'response_time_ms', return_value=31), \
                patch.object(window, '_settings_window_active', return_value=True):
            window._set_status(ServerState.CONNECTED, '')
            window._refresh_window(timed=True)
            fixture.settle(self.app)
            self.assertEqual(page.delay.text(), '31 ms')
            self.assertEqual(page.history.samples, [31])

            links.return_value = set()
            window._set_status(ServerState.WAITING, '')
            self.assertTrue(window.refresh_timer.isActive())
            window.refresh_timer.timeout.emit()
            self.assertEqual(page.history.samples, [])
            self.assertEqual(page.delay.text(), 'Not measured')
            self.assertEqual(page.delay.displayed_text(), page.delay.text())
            self.assertEqual(page.history.accessibleName(), "Response history")
            self.frame('first-offline-timing')
            fixture.settle(self.app)
            self.assertEqual(page.delay.displayed_text(), page.delay.text())

    def test_sidebar_collapses_before_page_names_wrap(self):
        from kvm_bridge_win import ServerState

        self.prepare()
        self.overview()
        window = self.window
        sidebar = window.sidebar
        sidebar.navigation_scroll.setStyleSheet('QScrollBar:vertical { width: 16px; }')
        features = sidebar._buttons['features']
        with patch.object(window, '_header_response_time', return_value=('Synthetic computer 1', 31, True)):
            for appearance in ('light', 'dark'):
                window._apply_appearance(appearance)
                for width, height in SIDEBAR_SIZES:
                    with self.subTest(appearance=appearance, size=(width, height)):
                        window.resize(width, height)
                        window._refresh_response_time(ServerState.CONNECTED, 'signal')
                        fixture.settle(self.app)
                        self.assertEqual(window.size().toTuple(), (width, height))
                        self.assertEqual(features.toolTip(), 'Keys & mouse')
                        self.assertEqual(features.accessibleName(), 'Keys & mouse')
                        if width == 640:
                            self.assertEqual(sidebar.width(), 56)
                            self.assertTrue(features._rail)
                            self.assertEqual(features.width(), 44)
                        else:
                            self.assertEqual(sidebar.width(), 176)
                            self.assertFalse(features._rail)
                            self.assertEqual(features._caption_layout(features._text_rect().width()).lineCount(), 1)

    def test_sidebar_rows_stay_whole_above_the_version_footer(self):
        from kvm_bridge_win import ServerState

        self.prepare()
        self.overview()
        window = self.window
        sidebar = window.sidebar
        scroll = sidebar.navigation_scroll
        viewport = scroll.viewport()
        with patch.object(window, '_header_response_time', return_value=('Synthetic computer 1', 31, True)):
            for appearance in ('light', 'dark'):
                window._apply_appearance(appearance)
                for width, height in SIDEBAR_SIZES:
                    with self.subTest(appearance=appearance, size=(width, height)):
                        window.resize(width, height)
                        window._refresh_response_time(ServerState.CONNECTED, 'signal')
                        fixture.settle(self.app)
                        self.assertTrue(sidebar.foot.isVisibleTo(window))
                        self.assertIn('Beamer', sidebar.foot.accessibleName())
                        footer_top = sidebar.foot.mapTo(sidebar, QPoint()).y()
                        for key, button in sidebar._buttons.items():
                            row = QRect(button.mapTo(viewport, QPoint()), button.size())
                            self.assertTrue(viewport.rect().contains(row), (key, row, viewport.rect()))
                            self.assertLessEqual(button.mapTo(sidebar, QPoint(0, button.height())).y(), footer_top, key)
                        if width == 640:
                            self.assertIn(sidebar._foot_text.splitlines()[0], sidebar.foot.toolTip())
                        self.press_sidebar('app')
                        self.press_sidebar('overview')
                        fixture.settle(self.app)
                        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
                        self.frame(f'sidebar-{appearance}-{width}x{height}')

    def test_compact_sidebar_keeps_captions_visible_when_scrolling(self):
        from kvm_bridge_win import ServerState

        self.prepare()
        window = self.window
        window.resize(680, 540)
        self.overview()
        sidebar = window.sidebar
        scroll = sidebar.navigation_scroll
        # Reserve less height for navigation so this exercises overflow with every font.
        scroll.setMaximumHeight(180)
        peer = 'Synthetic workstation with a long name for the connected display and input computer'
        with patch.object(window, '_header_response_time', return_value=(peer, 31, True)):
            window._refresh_response_time(ServerState.CONNECTED, 'signal')
            fixture.settle(self.app)
            bar = scroll.verticalScrollBar()
            self.assertGreater(bar.maximum(), bar.minimum())
            self.assertTrue(
                bar.isVisible(),
                f"content={scroll.widget().height()} viewport={scroll.viewport().height()} "
                f"range={bar.minimum()}..{bar.maximum()} sidebar={sidebar.size().toTuple()} "
                f"window={window.size().toTuple()} buttons="
                f"{[(key, item.height()) for key, item in sidebar._buttons.items()]}",
            )
            self.assertEqual(scroll.viewport().width(), 144)
            self.assertEqual(sidebar.width(), 144 + bar.width())
            before = bar.value()
            computers = sidebar._buttons['computers']
            self.click(computers)
            self.assertEqual(window._page, 'computers')
            self.assertGreater(bar.maximum(), bar.minimum())
            self.assertGreater(bar.value(), before)
            self.assertTrue(bar.isVisible())

            viewport = scroll.viewport()
            bounds = viewport.rect()
            self.assertTrue(bounds.contains(QRect(computers.mapTo(viewport, QPoint()), computers.size())))
            for key, button in sidebar._buttons.items():
                with self.subTest(page=key):
                    self.assertTrue(button._compact)
                    area = button._text_rect()
                    layout = button._caption_layout(area.width())
                    self.assertEqual(layout.lineCount(), 1, button.text())
                    self.assertLessEqual(layout.boundingRect().height(), area.height())
                    self.assertLessEqual(layout.lineAt(0).naturalTextWidth(), area.width())
                    caption = QRect(button.mapTo(viewport, area.topLeft()), area.size())
                    self.assertGreaterEqual(caption.left(), bounds.left())
                    self.assertLessEqual(caption.right(), bounds.right())
                    button.setAutoExclusive(False)
                    checked = button.isChecked()
                    for selected in (False, True):
                        button.setChecked(selected)
                        fixture.settle(self.app)
                        painted_caption_bounds(button)
                    button.setChecked(checked)
                    button.setAutoExclusive(True)

            image = computers.grab().toImage()
            for clipped in (False, True):
                with self.subTest(negative_control='clipped' if clipped else 'blank'):
                    damaged = erase_caption(image.copy(), computers, clipped=clipped)
                    with self.assertRaises(AssertionError):
                        painted_caption_bounds(computers, damaged)
            self.frame('compact-sidebar-computers')

    def test_latency_updates_and_metrics_follow_the_viewport(self):
        import platform
        import overview_page
        from kvm_bridge_win import ServerState

        self.prepare()
        window = self.window
        self.press_sidebar('features')
        self.press_sidebar('overview')
        page = window.overview_page
        chart = page.history
        output = os.environ.get('BEAMER_OVERVIEW_EVIDENCE')
        collector = self.collector()
        scenes = []
        window._response_peer_id = protocol.read_id(window._peer_entries[0]['id'])
        window._status = ServerState.CONNECTED
        response = self.enterContext(patch.object(window, '_header_response_time'))
        for scheme in ('light', 'dark'):
            window._appearance_chosen(scheme)
            window.resize(640, 540)
            response.return_value = ('Synthetic computer 1', None, True)
            page.refresh(measurement=True)
            fixture.settle(self.app)
            self.assertEqual(page.delay.text(), 'Not measured')
            self.assertEqual(chart.samples, [])
            self.assertTrue(chart.isHidden())
            self.assertEqual(page.delay.displayed_text(), page.delay.text())
            self.viewport_geometry(page)
            self.capture_state(f'Overview {scheme} response history without samples', page.delay)
            empty_height = page.connection.height()
            empty = chart.grab().toImage()
            for sample in (9, 14, 11, 22, 16, 13):
                response.return_value = ('Synthetic computer 1', sample, True)
                page.refresh(measurement=True)
            window._refresh_response_time(ServerState.CONNECTED, 'signal')
            fixture.settle(self.app)
            self.assertIs(page.history, chart)
            self.assertTrue(chart.isVisible())
            self.assertNotEqual(chart.grab().toImage(), empty)
            self.assertGreater(self.history_trace_pixels(chart), 4,
                               f'Response history trace is missing from the {scheme} plot')
            self.assertGreater(page.connection.height(), empty_height)
            chart_bounds = QRect(chart.mapTo(page.connection, QPoint()), chart.size())
            self.assertEqual(chart_bounds.left(), overview_page.WORDS_INSET)
            self.assertEqual(chart_bounds.right(), page.connection.rect().right() - overview_page.WORDS_INSET)
            self.assertEqual(chart.samples, [9, 14, 11, 22, 16, 13])
            self.assertEqual(page.delay.text(), '13 ms')
            self.assertEqual(page.delay.displayed_text(), page.delay.text())
            for width, height, expected in ((640, 540, ()), (900, 640, None),
                                            (1280, 800, None),
                                            (1440, 900, ('average', 'range', 'jitter')),
                                            (1840, 2000, ('average', 'range', 'jitter')), (640, 540, ())):
                window.resize(width, height)
                fixture.settle(self.app)
                self.viewport_geometry(page)
                self.assertGreater(chart.width(), 0)
                self.assertGreaterEqual(chart.height(), overview_page.HISTORY_MIN_HEIGHT)
                self.assertLessEqual(chart.height(), overview_page.HISTORY_MAX_HEIGHT)
                self.assertEqual(chart.height(), overview_page.history_height_for_width(chart.width()))
                self.assertTrue(chart.visibleRegion().contains(chart.rect()))
                if width >= 1440:
                    self.assertEqual(chart.height(), overview_page.HISTORY_MAX_HEIGHT)
                fields = tuple(key for key, label in page.latency_fields.items() if label.isVisible())
                if expected is None:
                    self.assertTrue(fields)
                    self.assertEqual(fields, model.LATENCY_FIELDS[:len(fields)])
                else:
                    self.assertEqual(fields, expected, (scheme, width, page.panel.width()))
                self.assertFalse(any(card.isVisible() for card in page.live_fields.values()))
                self.click(page.connection_link)
                self.assertEqual(window._page, 'computers')
                fixture.settle(self.app)
                live = [key for key, card in page.live_fields.items() if card.isVisible()]
                self.assertEqual(live, [key for key, _, _ in page._field_data])
                if width >= 900:
                    self.assertIn('input', live)
                    self.assertIn('address', live)
                    self.assertEqual(page.live_fields['address'].value.text(), page.endpoint.text())
                if width >= 1440:
                    self.assertIn('phones', live)  # This fixture enables phones.
                self.back_in_settings()
                self.assertEqual(window._page, 'overview')
                fixture.settle(self.app)
                for key in fields:
                    self.assertGreater(page.latency_fields[key].width(), 0, key)
                    self.assertGreater(page.latency_fields[key].height(), 0, key)
                    self.assertTrue(page.latency_fields[key].visibleRegion().contains(page.latency_fields[key].rect()))
                ident = f'overview/live/{scheme}/{width}x{height}'
                if collector and ident not in {scene['id'] for scene in scenes}:
                    scenes.append(self.scene(collector, page, ident))
                if output:
                    self.assertTrue(window.grab().save(str(Path(output) / f'{scheme}-{width}x{height}.png')))
                self.capture_state(f'Overview {scheme} response history at {width}x{height}', page.delay)
            first = window._response_peer_id
            window._response_peer_id = protocol.read_id(window._peer_entries[1]['id'])
            response.return_value = ('Synthetic computer 2', 31, True)
            page.refresh(measurement=True)
            self.assertEqual(chart.samples, [31])
            self.assertEqual(page.latency_fields['average'].text(), 'Average 31.0 ms')
            self.assertEqual(page.latency_fields['range'].text(), '')
            response.return_value = ('', None, False)
            page.refresh(measurement=True)
            self.assertEqual(chart.samples, [])
            self.assertEqual(page.delay.text(), 'Not measured')
            self.assertTrue(chart.isHidden())
            window._response_peer_id = first
        self.assertEqual(self.history_trace_pixels(chart), 0,
                         'Empty response history painted a trace after samples cleared')
        if scenes:
            manifest = dict(version=1, source=dict(sha=os.environ['MAP160_SOURCE_SHA'],
                            platform=platform.system() + '-Qt-offscreen', units='dp'),
                            expectedScenes=[scene['id'] for scene in scenes], scenes=scenes)
            (Path(output) / 'live-geometry.json').write_text(json.dumps(manifest, indent=2))

    def test_compact_overview_is_stable_when_returning_with_audio_available(self):
        self.prepare()
        page = self.overview()
        service = self.window.audio_service
        peer = self.window._peer_entries[0]['id']
        caption = self.window._label_of(protocol.read_id(peer))
        audio_status = f'{caption}’s sound plays here'
        route = {'state': 'live', 'reason': '', 'owner': 'local'}
        with patch.object(service, 'automatic_status', return_value={
                'peer': peer, 'role': 'controller', 'rows': {'sound': route}}):
            for size in ((840, 600), (640, 540), (640, 728)):
                with self.subTest(size=size):
                    self.window.resize(*size)
                    page.refresh()
                    fixture.settle(self.app)
                    status = page.audio_status

                    def assert_audio(text):
                        self.assertNotIn('audio', page.controls)
                        self.assertTrue(status.isVisibleTo(self.window))
                        self.assertEqual(status.text(), text)
                        self.assertEqual(status.toolTip(), text)
                        self.assertEqual(status.accessibleDescription(), text)
                        self.assert_control_in_view(status)

                    before = self.viewport_geometry(page)
                    assert_audio(audio_status)
                    self.press_sidebar('features')
                    fixture.settle(self.app)
                    self.press_sidebar('overview')
                    self.assertEqual(self.viewport_geometry(page), before)
                    assert_audio(audio_status)
                    QTest.qWait(1000)
                    page.refresh()
                    fixture.settle(self.app)
                    self.assertEqual(self.viewport_geometry(page), before)
                    assert_audio(audio_status)
                    if size[0] == 640:
                        for state, text in (('paused', 'Audio is paused'), ('live', audio_status)):
                            route['state'] = state
                            page.refresh()
                            fixture.settle(self.app)
                            self.assertTrue(self.window.audio_page.automatic.toggle.isChecked())
                            self.assertEqual(self.window.stack.currentWidget().horizontalScrollBar().maximum(), 0)
                            self.viewport_geometry(page)
                            assert_audio(text)

    def test_unavailable_audio_keeps_its_saved_on_warning_inline_when_returning(self):
        self.prepare()
        page = self.overview()
        service = self.window.audio_service
        with automatic_audio_warning(service, 'Opus unavailable'):
            for size in ((840, 600), (640, 540)):
                with self.subTest(size=size):
                    self.window.resize(*size)
                    page.refresh()
                    fixture.settle(self.app)
                    self.window.stack.currentWidget().verticalScrollBar().setValue(0)
                    fixture.settle(self.app)
                    warning = page.audio_status
                    self.assertIn('Opus unavailable', warning.text())
                    self.assertTrue(self.window.audio_page.automatic.toggle.isChecked())
                    self.assertTrue(warning.isVisibleTo(self.window))
                    before = self.viewport_geometry(page)
                    self.press_sidebar('features')
                    fixture.settle(self.app)
                    self.press_sidebar('overview')
                    self.assertTrue(warning.isVisibleTo(self.window))
                    self.assertEqual(self.viewport_geometry(page), before)
                    QTest.qWait(1000)
                    page.refresh()
                    fixture.settle(self.app)
                    self.assertTrue(warning.isVisibleTo(self.window))
                    self.assertEqual(self.viewport_geometry(page), before)
                    self.scroll_to_control(warning)
                    self.assert_control_in_view(warning)

    def test_every_row_shows_a_way_in_with_hover(self):
        window = self.window
        page = self.overview()
        window.resize(1100, 700)
        fixture.settle(self.app)
        for key, link in page.links.items():
            if not page.rows[key].isVisibleTo(window):
                continue
            self.assertGreaterEqual(link.height(), 30, key)
            self.assertEqual(link.findChildren(type(page.attention_text))[-1].text(), '›', key)
            self.assertIn('›', link.accessibleName(), key)
            self.assertEqual(link.cursor().shape(), Qt.CursorShape.PointingHandCursor, key)
        for group, heading in page.headings.items():
            if heading.isVisibleTo(window):
                self.assertTrue(page.groups[group].isAncestorOf(heading))
                self.assertEqual(heading.focusPolicy(), Qt.FocusPolicy.NoFocus, group)
                self.assertNotIn('›', heading.text(), group)
        self.assertEqual(set(page.links), {'computers'})
        self.reveal(page.connection_link)
        before = page.connection_link.grab().toImage()
        self.hover(page.connection_link)
        after = page.connection_link.grab().toImage()
        self.assertNotEqual(before, after, 'Hover changes the Computers link')
        self.hover(page.connection_link, False)
        for destination in ('crossing', 'features', 'design', 'mobile', 'transfers', 'audio', 'app'):
            with self.subTest(page=destination):
                self.press_sidebar(destination)
                self.assertEqual(window._page, destination)
                self.press_sidebar('overview')
                self.assertEqual(window._page, 'overview')

    def prepare(self):
        window = self.window
        self.enterContext(patch.object(window, '_grants_in', return_value=True))
        self.enterContext(patch.object(window, '_input_controller_blocked', False))
        window.files_page.destination = str(Path(self.folder) / 'received')
        Path(window.files_page.destination).mkdir(exist_ok=True)
        window.files_page.refresh_destination()
        window._profile_event(crossing_state.set_same_ways, True)
        window._profile_event(crossing_state.new_profile, 'Sofa')
        # A synthetic output device on an available service, as a machine with headphones has.
        outputs = [dict(id='studio', name='Studio headphones', available=True)]
        service = window.audio_service
        self.assertIsNotNone(service)
        snapshot = service.snapshot
        self.enterContext(patch.object(service, 'snapshot', lambda *a, **k: dict(snapshot(*a, **k), outputs=outputs)))
        self.enterContext(patch.object(type(service), 'available', new_callable=PropertyMock, return_value=True))
        self.enterContext(patch.object(service, 'configure'))
        window.audio_page.refresh()

    def choose(self, combo, data):
        self.reveal(combo)
        index = combo.findData(data)
        self.assertGreaterEqual(index, 0, data)
        combo.setFocus()
        if combo.objectName() == 'overview-control-profile':
            while combo.currentIndex() != index:
                before = combo.currentIndex()
                key = Qt.Key.Key_Down if before < index else Qt.Key.Key_Up
                QTest.keyClick(combo, key)
                fixture.settle(self.app)
                self.assertNotEqual(combo.currentIndex(), before)
            return
        combo.setCurrentIndex(index)
        fixture.settle(self.app)

    def test_each_quick_control_works_and_matches_its_page(self):
        window = self.window
        self.prepare()
        page = self.overview()
        window.resize(1280, 800)
        fixture.settle(self.app)
        page.refresh()
        fixture.settle(self.app)
        self.assertTrue(page.rows['profile'].isVisibleTo(window))
        self.capture_state('Overview with every quick control', page.headings['quick'])
        self.frame('controls-before')

        def saved():
            return app_config.load_config(window.config_path)

        def routing():
            return audio_product.normalise(app_config.load_settings(window.config_path).get('audio_follow'))

        checks = []
        # key, overview action, page control state, persisted state
        paused = window.sender.crossing_paused
        self.click(page.controls['crossing'])
        checks.append(('crossing', window.sender.crossing_paused != paused,
                       page.controls['crossing'].isChecked() == (not window.sender.crossing_paused)))
        for key, toggle, setting in (('send', window.clipboard_privacy.send, 'clipboard_send_enabled'),
                                     ('receive', window.clipboard_privacy.receive, 'clipboard_receive_enabled')):
            before = getattr(window._config, setting)
            self.assertTrue(page.controls[key].isEnabled(), key)
            self.click(page.controls[key])
            self.assertEqual(window._page, 'overview')
            after = getattr(saved(), setting)
            checks.append((key, after != before, (toggle.isChecked(), page.controls[key].isChecked()) == (after, after),
                           (toggle.isChecked(), page.controls[key].isChecked(), after)))
        for key in ('files', 'audio', 'output', 'input', 'appearance', 'phones'):
            self.assertNotIn(key, page.controls)
        self.press_sidebar('transfers')
        before = saved().files_receive
        self.click(window.files_page.receive)
        self.assertEqual(saved().files_receive, not before)
        self.press_sidebar('audio')
        if window.audio_page.switch_panel is not None:
            self.click(window.audio_page.more.header)
        toggle = window.audio_page.automatic.toggle
        self.assertTrue(toggle.isEnabled())
        before = routing()['hear_controlled']
        with patch.object(window.audio_service, 'request_automatic_permission') as capture:
            self.click(toggle)
            capture.assert_not_called()
        self.assertEqual(routing()['hear_controlled'], not before)
        if not toggle.isChecked():
            self.click(toggle)
        self.choose(window.audio_page.output, 'studio')
        self.assertEqual(routing()['output'], 'studio')
        self.press_sidebar('features')
        if not platform_parts.WAYLAND:
            window._set_input_mode('keyboard')
            self.assertEqual(saved().input_mode, 'keyboard')
        self.press_sidebar('app')
        window._appearance_chosen('dark')
        self.assertEqual(saved().appearance, 'dark')
        self.assertEqual(window.appearance_choice.value, 'dark')
        page = self.overview()
        profiles = [page.controls['profile'].itemData(index) for index in range(page.controls['profile'].count())]
        other = next(pid for pid in profiles if pid != page.controls['profile'].currentData())
        self.choose(page.controls['profile'], other)
        active = window._profile_settings()['crossing_desk']['active']['value']
        caption = window.profile_indicators['crossing'].text()
        checks.append(('profile', active == other, page.controls['profile'].currentText() in caption))
        page.refresh()
        fixture.settle(self.app)
        self.scroll_top()
        self.capture_state('Every quick control changed from the Overview', page.headings['quick'])
        self.frame('controls-after')
        for key, persisted, page_matches, *detail in checks:
            with self.subTest(control=key):
                self.assertTrue(persisted, key + ' saved')
                self.assertTrue(page_matches, (key + ' page control matches', *detail))
        # The page's own control changes the Overview too.
        toggle = window.clipboard_privacy.send
        self.press_sidebar('transfers')
        self.click(toggle)
        state = toggle.isChecked()
        self.capture_state('Send changed on its page', toggle)
        self.back_in_settings()
        page = self.overview()
        self.assertEqual(page.controls['send'].isChecked(), state)
        self.press_sidebar('features')
        if not platform_parts.WAYLAND:
            window._set_input_mode('mouse')
            self.assertEqual(saved().input_mode, 'mouse')
        self.press_sidebar('mobile')
        window._pair_mobile()
        self.assertEqual(window._page, 'mobile')
        self.assertTrue(window._pairing_open)

    def test_global_profile_switch_reads_back_each_page_and_survives_reload(self):
        window = self.window
        path = window.config_path
        service = window.audio_service
        self.enterContext(patch.object(service, 'snapshot',
                                       return_value=dict(available=True, permission='ready')))

        def save_preferences(on):
            settings = app_config.load_settings(path)
            settings.update(edge_glow=on, block_while_dragging=on,
                            clipboard_send_enabled=on, hide_addresses=on)
            settings['phone_zone'] = {**settings.get('phone_zone', {}), 'enabled': on}
            settings['audio_follow'] = dict(hear_controlled=on)
            app_config.write_settings(path, settings)

        def select(ident):
            page = self.overview()
            self.choose(page.controls['profile'], ident)
            self.assertEqual(profiles.active_id(app_config.load_settings(path)), ident)

        def check_pages(name, on):
            controls = {
                'crossing': window.dragging_switch,
                'design': window.glow_toggle,
                'mobile': window.mobile_page.phone_zone_enabled,
                'transfers': window.clipboard_privacy.send,
                'audio': window.audio_page.automatic.toggle,
                'computers': window.hide_switch,
            }
            for key, control in controls.items():
                with self.subTest(profile=name, page=key):
                    self.press_sidebar(key)
                    fixture.settle(self.app)
                    indicator = window.profile_indicators[key]
                    if key == 'design':
                        page = window.stack.currentWidget()
                        self.assertTrue(indicator.isVisibleTo(page))
                        self.assertGreater(indicator.width(), 0)
                        self.assertGreater(indicator.height(), 0)
                        self.assertTrue(indicator.visibleRegion().contains(indicator.rect()))
                        rect = QRect(indicator.mapTo(page, QPoint()), indicator.size())
                        self.assertTrue(page.rect().contains(rect), rect.getRect())
                    else:
                        self.assert_control_in_view(indicator)
                    self.assertIn(name, indicator.text())
                    self.assertEqual(control.isChecked(), on)

        window.resize(1280, 820)
        save_preferences(False)
        window.reload_config()
        original_id = profiles.active_id(app_config.load_settings(path))
        self.assertTrue(window._profile_event(crossing_state.new_profile, 'Studio'))
        studio_id = next(entry['id'] for entry in profiles.profile_list(app_config.load_settings(path))
                         if entry['name'] == 'Studio')
        select(studio_id)
        save_preferences(True)
        select(original_id)
        check_pages('Desk', False)
        select(studio_id)
        check_pages('Studio', True)
        window.reload_config()
        check_pages('Studio', True)
        select(original_id)
        check_pages('Desk', False)

    def test_computers_quick_action_adds_another_computer(self):
        window = self.window
        window.resize(1100, 700)
        page = self.overview()
        fixture.settle(self.app)
        self.assertTrue(page.pair.isVisibleTo(window))
        self.assertEqual(page.pair.text(), 'Pair another computer')
        self.capture_state('Computers quick action', page.pair)
        self.frame('pair-computer')
        self.click(page.pair)
        self.assertEqual(window._page, 'computers')
        self.assertTrue(window.sheet.isVisibleTo(window))
        self.back_in_settings()
        self.assertEqual(window._page, 'overview')

    def test_attention_row_only_when_something_needs_fixing(self):
        window = self.window
        self.prepare()
        page = self.overview()
        window.resize(*DEFAULT_SIZE)
        fixture.settle(self.app)
        self.assertFalse(page.attention.isVisible())
        self.assertFalse(any('Readiness' == key for key in page.headings))
        with patch.object(window, '_input_controller_blocked', True):
            page.refresh()
            fixture.settle(self.app)
            self.assertTrue(page.attention.isVisible())
            self.assertIn('Readiness', page.attention_text.text())
            self.assertFalse(page.controls['crossing'].isEnabled())
            measurements = self.viewport_geometry(page, attention=True)
            print(json.dumps(dict(size=DEFAULT_SIZE, document=measurements['document'],
                                  viewport=measurements['viewport'],
                                  attention=measurements['views']['attention'])), flush=True)
            self.capture_state('Attention row when input needs fixing', page.attention_link)
            self.frame('attention')
            self.click(page.attention_link)
            self.assertEqual(window._page, 'readiness')
            self.back_in_settings()
        page.refresh()
        fixture.settle(self.app)
        self.assertFalse(page.attention.isVisible())

        window.resize(640, 540)
        fixture.settle(self.app)
        with patch.object(window, '_input_controller_blocked', True):
            page.refresh()
            fixture.settle(self.app)
            self.assertTrue(page.attention.isVisible())
            self.assertEqual(page.attention_link.accessibleName(), 'Fix input permissions in Readiness ›')
            scroll = window.stack.currentWidget()
            print(json.dumps(dict(size=(640, 540), document=scroll.widget().height(),
                                  viewport=scroll.viewport().height(), scrollMax=scroll.verticalScrollBar().maximum())),
                  flush=True)
            self.viewport_geometry(page, attention=True)
            self.capture_state('Compact Overview fits with its Readiness warning', page.attention_link)
            self.frame('attention-compact')
            QTest.mouseClick(page.attention_link, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertEqual(window._page, 'readiness')
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')

    def test_failed_quick_save_keeps_the_saved_state_and_says_so(self):
        window = self.window
        page = self.overview()
        before = window._config.clipboard_send_enabled
        with patch.object(window, 'set_clipboard_settings', return_value=False):
            self.click(page.controls['send'])
        self.assertEqual(page.controls['send'].isChecked(), before)
        self.assertIn('could not be saved', page.message.text())
        self.assertTrue(page.message.isVisible())
        self.assertTrue(page.rows['send'].isAncestorOf(page.message))
        self.assertGreater(page.message.width(), 0)
        self.assertGreater(page.message.height(), 0)
        self.assertTrue(page.message.visibleRegion().contains(page.message.rect()))
        self.capture_state('Failed quick save', page.message)
        with patch.object(window, 'set_clipboard_settings', side_effect=OSError()):
            self.click(page.controls['send'])
        self.assertEqual(page.controls['send'].isChecked(), before)
        self.assertIn('could not be saved', page.message.text())
        self.assertTrue(page.message.isVisible())

    def test_audio_refusal_is_reflected_in_the_overview_routing_row(self):
        window = self.window
        self.prepare()
        service = window.audio_service
        peer = window._peer_entries[0]['id']
        name = window._label_of(protocol.read_id(peer))
        status = f'Audio is blocked on {name}. Sound can’t play because no speakers or headphones are connected. Connect speakers or headphones.'
        self.enterContext(patch.object(service, 'automatic_status', return_value={
            'peer': peer, 'role': 'controller', 'rows': {'sound': {
                'state': 'blocked', 'reason': 'output_missing', 'owner': 'remote'}}}))
        page = self.overview()
        page.refresh()
        fixture.settle(self.app)
        self.assertTrue(window.audio_page.automatic.toggle.isChecked())
        self.assertEqual(page.audio_status.text(), status)
        self.assertTrue(page.audio_status.isVisible())
        self.assertEqual(page.audio_status.accessibleDescription(), status)

    def test_node_policy_button_uses_available_row_width(self):
        window = self.window
        page = self.overview()
        self.click(page.connection_link)
        peer = dict(window._peer_entries[0], name='DESK-WIN11', label='')
        settings = {'peers': [peer]}
        for size in ((1700, 1000), (900, 640)):
            window.resize(*size)
            page.refresh_node(settings, peer['id'])
            fixture.settle(self.app)
            button = page.node_policy
            self.assertTrue(button.isVisibleTo(window), size)
            self.assertEqual(button.full_text, 'Manage Node policy for DESK-WIN11…', size)
            self.assertEqual(button.text(), button.full_text, size)
            self.assertLessEqual(button.geometry().right(), page.node_card.contentsRect().right(), size)
            self.assertGreater(button.geometry().left(), page.node_switch.geometry().right(), size)
        peer['name'] = 'Studio MacBook Pro with an exceptionally long name'
        window.resize(900, 640)
        page.refresh_node(settings, peer['id'])
        fixture.settle(self.app)
        button = page.node_policy
        self.assertLessEqual(button.geometry().right(), page.node_card.contentsRect().right())
        self.assertGreater(button.geometry().left(), page.node_switch.geometry().right())

    def test_response_time_plot_scales_height_with_width(self):
        from kvm_bridge_win import ServerState

        self.assertEqual(overview_page.history_height_for_width(200), overview_page.HISTORY_MIN_HEIGHT)
        self.assertEqual(overview_page.history_height_for_width(360), 90)
        self.assertEqual(overview_page.history_height_for_width(480), 120)
        self.assertEqual(overview_page.history_height_for_width(640), 160)
        self.assertEqual(overview_page.history_height_for_width(1200), overview_page.HISTORY_MAX_HEIGHT)

        self.prepare()
        window = self.window
        page = self.overview()
        window._response_peer_id = protocol.read_id(window._peer_entries[0]['id'])
        window._status = ServerState.CONNECTED
        response = self.enterContext(patch.object(window, '_header_response_time'))
        for sample in (9, 14, 11, 22, 16, 13):
            response.return_value = ('Synthetic computer 1', sample, True)
            page.refresh(measurement=True)

        heights = {}
        for size in ((640, 540), (900, 640), (1280, 800), (1440, 900)):
            window.resize(*size)
            fixture.settle(self.app)
            chart = page.history
            self.assertTrue(chart.isVisibleTo(window), size)
            self.assertGreaterEqual(chart.height(), 90, size)
            self.assertLessEqual(chart.height(), 160, size)
            self.assertEqual(chart.height(), overview_page.history_height_for_width(chart.width()), size)
            heights[size] = chart.height()
        self.assertLess(heights[(640, 540)], heights[(900, 640)])
        self.assertEqual(heights[(1280, 800)], 160)
        self.assertEqual(heights[(1440, 900)], 160)
