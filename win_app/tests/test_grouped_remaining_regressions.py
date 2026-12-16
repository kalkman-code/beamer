"""Native text and computer regressions, measured without screenshots."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
from PySide6.QtTest import QTest
import test_qtport_pages as fixture
import test_i18n_pages as i18n_fixture
from core import feature_flags
from test_complayout import ComplayoutQtTests


class ComputerMetrics(fixture.QtPortPages):
    def test_compact_computers_keep_disk_and_response_visible(self):
        for width in (480, 640, 900):
            self.window.resize(width, 860)
            self.window._select_page('computers')
            fixture.settle(self.app)
            for row in self.window.machines.rows.values():
                row.more.set_open(True)
                row.set_disk_usage('12 GB free')
                row.set_response_metrics(12, 15, 3)
            fixture.settle(self.app)
            for row in self.window.machines.rows.values():
                for view in (row.disk, row.response_metrics):
                    self.assertTrue(view.isVisibleTo(row))
                    rect = view.rect()
                    rect.moveTopLeft(view.mapTo(row, QPoint()))
                    self.assertTrue(row.rect().contains(rect), (width, rect, row.rect()))


class FrenchApp(i18n_fixture.LocalisedPages):
    def test_french_app_notes_fit_at_480(self):
        self._window_in_language('fr')
        self.window.resize(480, 900)
        self.window._select_page('app')
        self.settle()
        page = self.window.stack.currentWidget()
        labels = [label for label in page.findChildren(QLabel) if label.isVisibleTo(page) and label.text()]
        self.assertGreater(len(labels), 10)
        for label in labels:
            with self.subTest(text=label.text()):
                if label.wordWrap():
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
                else:
                    self.assertGreaterEqual(label.contentsRect().width(), label.fontMetrics().horizontalAdvance(label.text()))


class UISweepRegressions(unittest.TestCase):
    setUpClass = ComplayoutQtTests.__dict__['setUpClass']
    setUp = ComplayoutQtTests.setUp
    dispose = ComplayoutQtTests.dispose

    def test_minimum_window_reaches_rendered_setup_check_links(self):
        from PySide6.QtWidgets import QScrollArea
        self.window.resize(self.window.minimumSize())
        self.window._select_page('readiness')
        fixture.settle(self.app)
        readiness = self.window._page_ledgers['readiness']
        panel = readiness.sections['groups']
        links = [button for button in panel.findChildren(QPushButton)
                 if button.text().removesuffix(' ›') in (
                     'Check connection in Computers', 'Change startup in App',
                     'Review pending requests in Computers')]
        self.assertEqual(len(links), 3)
        scroll = self.window.stack.currentWidget()
        self.assertIsInstance(scroll, QScrollArea)
        for button in links:
            scroll.ensureWidgetVisible(button)
            fixture.settle(self.app)
            self.assertFalse(button.visibleRegion().isEmpty(), button.text())
            image = button.grab().toImage()
            pixels = {image.pixelColor(x, y).rgba()
                      for x in range(image.width()) for y in range(image.height())}
            self.assertGreater(len(pixels), 1, button.text())
            from PySide6.QtGui import QColor
            import theme
            self.assertIn(QColor(theme.colour('signal')).rgba(), pixels, button.text())

    def test_readiness_sidebar_downgrades_stale_error_to_waiting(self):
        from kvm_bridge_win import ServerState
        self.window._select_page('overview')
        self.window._refresh_response_time(ServerState.ERROR, 'fault')
        self.assertEqual(self.window.sidebar.link_word.text(), 'Error')
        self.window._select_page('readiness')
        self.assertEqual(self.window.sidebar.link_word.text(), 'Waiting')

    def test_search_field_edges_follow_the_readiness_column(self):
        from PySide6.QtCore import QPoint
        self.window._select_page('readiness')
        for size in ((1227, 1333), (640, 540)):
            self.window.resize(*size)
            fixture.settle(self.app)
            scroll = self.window.stack.currentWidget()
            column = scroll.widget().findChild(QWidget, 'page_column')
            field = self.window.settings_filter.fields[0]
            field_rect = field.rect()
            field_rect.moveTopLeft(field.mapTo(self.window, QPoint()))
            column_rect = column.rect()
            column_rect.moveTopLeft(column.mapTo(self.window, QPoint()))
            self.assertLessEqual(abs(field_rect.left() - column_rect.left()), 1,
                                 (size, field_rect, column_rect))
            self.assertLessEqual(abs(field_rect.right() - column_rect.right()), 1,
                                 (size, field_rect, column_rect))
            pixels = field.grab().toImage()
            colours = {pixels.pixelColor(x, y).rgba()
                       for x in range(pixels.width()) for y in range(pixels.height())}
            self.assertGreater(len(colours), 1)

    def test_transfer_details_keep_feedback_and_everyday_choices_visible(self):
        from pathlib import Path
        window = self.window
        window._select_page('transfers')
        fixture.settle(self.app)
        files = window.files_page
        clipboard = window.clipboard_privacy
        portal = window.pinned_portal_settings
        page = window._page_ledgers['transfers']
        before = Path(window.config_path).read_bytes()
        self.assertEqual(len(page.disclosures), 3)
        self.assertEqual(len({row.button.accessibleName() for row in page.disclosures}), 3)
        for row, controls in zip(page.disclosures, (
                (clipboard.exclusions,), (files.maximum, files.clipboard_paste, files.clipboard_paste_max),
                (portal.peer, portal.screen, portal.position, portal.idle_opacity, portal.receive))):
            self.assertFalse(row.is_open)
            for control in controls:
                self.assertFalse(control.isVisibleTo(window))
            row.button.click()
            fixture.settle(self.app)
            for control in controls:
                self.assertTrue(control.isVisibleTo(window))
            row.button.click()
            fixture.settle(self.app)
        for control in (clipboard.send, clipboard.receive, clipboard.status, files.receive, files.destination_note,
                        files.choose_destination, files.send_files, files.send_folder, files.paste, files.transfers,
                        portal.enabled, portal.status):
            self.assertTrue(control.isVisibleTo(window), control)
        previous = files.receive.isChecked()
        with patch.object(files, 'save', return_value=False):
            files.receive_changed(not previous)
        self.assertEqual(files.receive.isChecked(), previous)
        self.assertTrue(files.receive_feedback.isVisibleTo(window))
        self.assertIn('could not be saved', files.receive_feedback.text())
        self.assertEqual(Path(window.config_path).read_bytes(), before)

    def test_transferred_field_keeps_focus_while_typing(self):
        self.window._select_page('computers')
        self.window.connection_more.set_open(True)
        QTest.qWait(250)
        fixture.settle(self.app)
        field = self.window.port_entry
        page = self.window._page_ledgers['computers']
        QApplication.setActiveWindow(self.window)
        field.setFocus(Qt.FocusReason.OtherFocusReason)
        fixture.settle(self.app)
        self.assertTrue(field.hasFocus())
        for text in ('24831', '24902'):
            QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClicks(field, text)
            fixture.settle(self.app)
            self.assertTrue(page.isAncestorOf(field))
            self.assertTrue(field.isVisibleTo(self.window))
            self.assertTrue(field.hasFocus())
            self.assertEqual(field.text(), text)

    def test_moved_controls_remain_visible_with_their_mounted_rows(self):
        from grouped_settings import DisclosureRow
        for page in ('crossing', 'features', 'design'):
            self.window._select_page(page)
            fixture.settle(self.app)
            disclosures = self.window.stack.currentWidget().findChildren(DisclosureRow)
            for row in disclosures:
                for current in disclosures:
                    current.set_open(False)
                for ancestor in disclosures:
                    if ancestor is not row and ancestor.well.isAncestorOf(row):
                        ancestor.set_open(True)
                QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                fixture.settle(self.app)
        controls = {
            'computers': (self.window.host_readout, self.window.port_entry),
            'transfers': (self.window.files_page.maximum,),
        }
        if feature_flags.PHONE_FEATURES:
            controls['mobile'] = (self.window.mobile_page.phone_zone_enabled,
                                  self.window.mobile_page.phone_zone_screen,
                                  self.window.mobile_page.phone_zone_position,
                                  self.window.mobile_page.phone_zone_size)
        else:
            self.assertFalse(hasattr(self.window, 'mobile_page'))
        if hasattr(self.window, 'audio_page'):
            controls['audio'] = (self.window.audio_page.automatic.toggle,
                                 self.window.audio_page.automatic.mic, self.window.audio_page.output)
        for key, views in controls.items():
            self.window._select_page(key)
            if key == 'audio':
                self.window.audio_page.open_more()
            if key == 'computers':
                self.window.connection_more.set_open(True)
            for control in views:
                parent = control.parentWidget()
                while parent is not None:
                    if isinstance(parent, DisclosureRow):
                        parent.set_open(True)
                    parent = parent.parentWidget()
            QTest.qWait(250)
            fixture.settle(self.app)
            root = self.window.stack.currentWidget()
            for control in views:
                chain = []
                parent = control
                while parent is not None:
                    chain.append((type(parent).__name__, parent.isHidden(), parent.geometry().getRect()))
                    parent = parent.parentWidget()
                with self.subTest(page=key, control=control.accessibleName()):
                    self.assertTrue(control.isVisibleTo(root), chain)
                    self.assertGreater(control.width(), 0)
                    self.assertGreater(control.height(), 0)
                    root.ensureWidgetVisible(control)
                    fixture.settle(self.app)
                    self.assertFalse(control.visibleRegion().isEmpty(), chain)
                    image = control.grab().toImage()
                    colours = {image.pixelColor(x, y).rgba() for x in range(image.width())
                               for y in range(image.height())}
                    self.assertGreater(len(colours), 1, (key, control.accessibleName(), chain))

    def test_grouped_reading_uses_available_width_and_has_one_caption(self):
        for key, captions in (('features', ('Send from this computer', 'Pointer speed', 'Scroll speed')),
                              ('crossing', ('How you press it', 'Shortcut goes to', 'Shake sensitivity')),
                              ('computers', ('Group to manage', 'Member computer', 'Introduce to'))):
            self.window._select_page(key)
            if key == 'computers':
                self.window.groups_more.set_open(True)
                self.window.sharing_more.set_open(True)
            fixture.settle(self.app)
            root = self.window.stack.currentWidget()
            for caption in captions:
                labels = [label for label in root.findChildren(QLabel)
                          if label.isVisibleTo(root) and label.text() == caption]
                with self.subTest(page=key, caption=caption):
                    self.assertEqual(len(labels), 1, [(label.geometry().getRect(),
                        type(label.parentWidget()).__name__) for label in labels])
        self.window._select_page('computers')
        for width in (640, 900, 1800):
            self.window.resize(width, 860)
            fixture.settle(self.app)
            for row in self.window.same_table.rows:
                with self.subTest(width=width, group=row.title.text()):
                    self.assertGreater(row.description.width(), row.width() / 2)

    def test_resistance_detail_card_tracks_its_retained_controls(self):
        self.window._select_page('crossing')
        fixture.settle(self.app)
        strip = self.window.own_screens_strip
        row = next(row for row in self.window.crossing_page.module_rows
                   if row.content_only is not None and row.content_only.isAncestorOf(strip))
        switch = self.window.own_screens_switch
        for enabled in (False, True, False):
            switch.setChecked(enabled)
            fixture.settle(self.app)
            self.window.crossing_page.refresh_states()
            self.assertEqual(not row.isHidden(), enabled)
            self.assertEqual(not strip.isHidden(), enabled)

    def test_short_pages_do_not_distribute_surplus_height_into_controls(self):
        self.window.resize(2560, 1440)
        for key in ('app', 'computers'):
            self.window._select_page(key)
            fixture.settle(self.app)
            title = self.window.page_subtitles[key]
            with self.subTest(page=key):
                self.assertLessEqual(title.height(), title.heightForWidth(title.width()) + 2)
                for panel in self.window._page_ledgers[key].sections.values():
                    if panel.scope_chip.isVisibleTo(panel):
                        self.assertLess(panel.scope_chip.height(), 50)
        self.window._select_page('app')
        fixture.settle(self.app)
        self.assertLess(self.window.parity_button.height(), 60)

    def test_live_summaries_have_one_caption_and_no_empty_card(self):
        self.window._select_page('computers')
        page = self.window._page_ledgers['computers']
        readiness = self.window._page_ledgers['readiness']
        pending = page.disclosures[0]
        for text in ('Synthetic pending request', 'Synthetic updated request'):
            with self.subTest(surface='computers', summary=text):
                readiness.request_summary.setText(text)
                readiness.refresh_states()
                self.assertEqual(pending.title.text(), 'Pending group requests')
                self.assertEqual(sum(label.text() == text for label in page.findChildren(QLabel)), 1)
        self.window._select_page('audio')
        audio = self.window.audio_page
        audio.open_more()
        fixture.settle(self.app)
        self.assertEqual(sum(label.text() == 'Output device' for label in audio.findChildren(QLabel)), 1)
        self.assertEqual(audio.output.currentData(), '')
        with patch.object(audio, '_settings', side_effect=OSError('Synthetic settings unavailable')):
            audio.refresh()
            fixture.settle(self.app)
            self.assertTrue(audio.feedback.isVisibleTo(audio))
            self.assertEqual(audio.feedback.text(), 'Synthetic settings unavailable')
        audio.refresh()
        self.assertTrue(audio.feedback.isHidden())
        if feature_flags.PHONE_FEATURES:
            self.window._select_page('mobile')
            mobile = self.window.mobile_page
            fallback_row = mobile.phone_zone_fallback_note
            self.assertTrue(any(row.content_only is not None and row.content_only.isAncestorOf(fallback_row)
                                for panel in mobile._grouped_panels for row in panel.rows))
            state = mobile._phone_zone_state()
            for fallback in (False, True, False):
                with self.subTest(surface='mobile', fallback=fallback), patch.object(mobile,
                        '_phone_zone_state', return_value={**state, 'supported': True, 'fallback': fallback}):
                    mobile.refresh()
                    fixture.settle(self.app)
                    self.assertEqual(not fallback_row.isHidden(), fallback)

    @unittest.skipUnless(feature_flags.PHONE_FEATURES, 'Mobile and Pocket are hidden')
    def test_pocket_anchor_uses_semantic_colour_after_appearance_change(self):
        import theme
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            self.window._select_page('mobile')
            fixture.settle(self.app)
            link = self.window.mobile_access_page.address
            self.assertEqual(link.palette().color(QPalette.ColorRole.Link).name(),
                             theme.colour('signal'))
            image = link.grab().toImage()
            wanted = theme.colour('signal').lower()
            colours = {image.pixelColor(x, y).name() for x in range(image.width())
                       for y in range(image.height())}
            self.assertIn(wanted, colours, (appearance, wanted, sorted(colours)))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite((ComputerMetrics('test_compact_computers_keep_disk_and_response_visible'),
                               FrenchApp('test_french_app_notes_fit_at_480'),
                               unittest.TestSuite(UISweepRegressions(name) for name in
                                   UISweepRegressions.__dict__ if name.startswith('test_'))))
