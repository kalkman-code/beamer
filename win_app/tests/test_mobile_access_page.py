"""Real offscreen Qt controls with synthetic pairing records; no phone or service starts."""
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

import app_config
import feature_ledger
import machines_win
import mobile_page
import pages_win
import qr_code
import theme
import widgets
import kvm_bridge_win as kvm
from core import feature_flags, mobile_access, pairing, peerlist, phone_zone, protocol, ways
from core.tests.phone_features import phone_features
from core.i18n import tr
from core.tests.app_methods import load_methods


class MobileAccessPageTests(unittest.TestCase):
    def test_long_screen_caption_survives_the_mobile_width_adapter(self):
        self.check_long_screen_caption()

    def test_grouped_long_screen_caption_survives_the_mobile_width_adapter(self):
        self.surface.grouped()
        self.zone['config']['enabled'] = True
        self.check_long_screen_caption()

    def test_grouped_screen_caption_after_enable_and_selection_events(self):
        import test_settings_layout_acceptance as acceptance
        self.surface.grouped()
        self.complete_pairing()
        control = self.surface.phone_zone_screen
        caption = 'Synthetic office display'
        while control.fontMetrics().horizontalAdvance(caption) < 280:
            caption += ' display'
        self.zone['displays'].append(dict(id='office', name=caption, rect=(1920, 0, 1920, 1080)))
        self.refresh()
        self.click(self.surface.phone_zone_enabled)
        self.assertTrue(self.zone['config']['enabled'])
        self.assertTrue(control.isVisibleTo(self.page))
        QTest.keyClick(control, Qt.Key.Key_End)
        self.flush()
        self.assertEqual(self.zone['config']['screen_id'], 'office')
        self.assertEqual(control.currentText(), caption)
        renders = os.environ.get('Q03_EVIDENCE_DIR')
        previous_dark, previous_sheet = theme.is_dark(), self.app.styleSheet()
        self.addCleanup(theme.set_dark, previous_dark)
        self.addCleanup(self.app.setStyleSheet, previous_sheet)
        for dark in (False, True):
            theme.set_dark(dark)
            self.app.setStyleSheet(theme.stylesheet())
            for step, width in enumerate((640, 900, 640)):
                self.page.resize(width, 760)
                self.refresh()
                self.surface._adapt_zone_width(self.surface.phone_zone_module.width())
                self.flush()
                self.page.ensureWidgetVisible(control, 0, 30)
                self.flush()
                with self.subTest(width=width, dark=dark):
                    self.assertEqual(control.currentData(), 'office')
                    acceptance.SettingsLayoutAcceptance.assert_combo_caption_fits(self, control)
                    self.assert_bounds()
                    shown = QRect(control.mapTo(self.page.viewport(), QPoint()), control.size())
                    self.assertTrue(self.page.viewport().rect().contains(shown))
                    if renders:
                        name = f'{"dark" if dark else "light"}-{step}-{width}.png'
                        self.assertTrue(self.page.grab().save(str(Path(renders) / name)))
        self.click(self.surface.phone_zone_enabled)
        self.assertFalse(self.zone['config']['enabled'])
        self.assertEqual(self.zone['config']['screen_id'], 'office')
        self.click(self.surface.phone_zone_enabled)
        self.assertTrue(control.isVisibleTo(self.page))
        self.assertEqual(control.currentData(), 'office')

    def check_long_screen_caption(self):
        import test_settings_layout_acceptance as acceptance
        self.complete_pairing()
        control = self.surface.phone_zone_screen
        caption = "Synthetic office display"
        while control.fontMetrics().horizontalAdvance(caption) < 280:
            caption += " display"
        self.zone["displays"][0]["name"] = caption
        self.refresh()
        for width in (640, 900, 640):
            with self.subTest(width=width):
                self.page.resize(width, 760)
                self.flush()
                self.surface._adapt_zone_width(self.surface.phone_zone_module.width())
                self.flush()
                self.assertTrue(control.isVisibleTo(self.page))
                self.assertEqual(control.currentText(), caption)
                acceptance.SettingsLayoutAcceptance.assert_combo_caption_fits(self, control)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))

    def setUp(self):
        self.enterContext(phone_features())
        qr_rows = mock.patch.object(qr_code, 'modules', return_value=[[True, False], [False, True]])
        qr_rows.start()
        self.addCleanup(qr_rows.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'settings.json'
        self.settings = app_config.migrate(None, machine_id=protocol.id_text(bytes([1]) * 16))
        self.desktop = pairing.peer_entry(bytes([2]) * 16, 'Synthetic desktop', 'windows', 24820,
                                          pairing._b64(bytes([2]) * 32), '192.0.2.2', 1)
        self.phone = pairing.peer_entry(bytes([3]) * 16, 'Synthetic phone', 'android', 0,
                                        pairing._b64(bytes([3]) * 32), '', 1)
        self.settings['peers'] = [self.desktop]
        app_config.write_settings(self.path, self.settings)
        self.zone = dict(config=dict(enabled=False, screen_id='primary', position='right', size='standard'),
                         displays=[dict(id='primary', name='Primary display', rect=(0, 0, 1920, 1080))],
                         supported=True, fallback=False)
        self.surface = mobile_page.MobilePage(phone_zone_state=lambda: self.zone,
            update_phone_zone=self.change_zone, has_paired=self.paired)
        methods = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
            ['_remove_peer', '_mobile_settings_page', '_mobile_unlocked', '_refresh_mobile_connection_order',
             '_pair_mobile', '_close_phone_pairing', '_refresh_phone_offer', '_refresh_phone_codes'],
            dict(app_config=app_config, ways=ways, peerlist=peerlist, mobile_page=mobile_page,
                 machines_win=machines_win, phone_zone=phone_zone,
                 pairing=pairing, feature_flags=feature_flags, tr=tr, OWN_PLATFORM=kvm.OWN_PLATFORM,
                 ConfigError=ValueError, LOGGER=logging.getLogger('mobile-access-test')))
        self.host = methods()
        self.host.config_path = self.path
        self.host._window_settings = self.window_settings
        self.host.page_subtitles = {}
        self.host._profile_settings = self.window_settings
        self.host._page = 'mobile'
        self.host.mobile_page = self.surface
        self.surface._has_paired = self.host._mobile_unlocked
        self.host.phone_zone_state = lambda: self.zone
        self.host._mobile_status = lambda: 'Paired' if self.paired() else 'Not paired'
        self.host._page_shell = lambda *args: kvm.WindowsApplication._page_shell(self.host, *args)
        self.host.scope_labels = {}
        self.host.profile_indicators = {}
        self.surface._pair_callback = self.host._pair_mobile
        for name in ('_set_peer_send', '_set_peer_allow', '_set_peer_in_use', '_set_peer_left_out',
                     '_set_desktop_context', '_set_desk_power', '_rename_peer', '_re_pair', '_ledger_page_selected',
                     '_set_inspector_source', '_sync_mobile_services'):
            setattr(self.host, name, mock.Mock())
        self.host._pairing_open = False
        self.host._pairing_owner = 'computer'
        self.host.pairing = mock.Mock(error=None, code='123456', seconds_left=60, outcome=None)
        inner = pairing.qr_text('192.0.2.1', 24820, '123456', bytes([1]) * 16)
        self.host.pairing.qr_text.return_value = inner
        self.host._pairing_address = lambda: '192.0.2.1'
        self.host._hide_addresses = lambda: False
        self.host._refresh_pairing = self.host._refresh_phone_codes
        self.host._cancel_code = self.host.pairing.cancel_pairing
        self.host._cancel_nearby = self.host.pairing.cancel_nearby
        self.host._select_page = mock.Mock()
        self.host.sheet = mock.Mock()
        self.host.machines = mock.Mock()
        self.host._after_peers_edit = self.refresh
        self.page = self.host._mobile_settings_page('Mobile',
            'Pair a phone or tablet, check its connection and choose where its phone zone sits.')
        if os.environ.get('BEAMER_MOBILE_PROBE_ADAPTER') == '1':
            import grouped_remaining_pages
            grouped_remaining_pages.apply(self.host, 'mobile', self.page)
        self.access = self.host.mobile_access_page
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.page.resize(640, 760)
        self.page.show()
        self.addCleanup(self.dispose)
        self.pair_button = QPushButton('Synthetic pairing completion')
        self.pair_button.clicked.connect(self.complete_pairing)
        self.remove_button = QPushButton('Remove phone')
        self.remove_button.clicked.connect(lambda: self.host._remove_peer(self.phone['token']))
        self.flush()

    def window_settings(self, *, force=False):
        if force or not hasattr(self, 'window_cache'):
            self.window_cache = app_config.load_settings(self.path)
        return self.window_cache

    def dispose(self):
        for widget in (self.page, self.surface, self.pair_button, self.remove_button):
            widget.close()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def paired(self):
        return mobile_access.paired(app_config.load_settings(self.path))

    def refresh(self):
        self.surface.refresh()
        self.host._refresh_mobile_connection_order()
        items = [(self.phone, 'Synthetic phone', SimpleNamespace(tone='amber', word='Waiting',
            detail='Waiting for Synthetic phone to connect.'), 'Android')] if self.paired() else []
        self.host.phone_machines.set_peers(items)
        self.flush()

    def flush(self):
        for _ in range(4):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def assert_bounds(self):
        for child in self.page.widget().findChildren(QWidget):
            if child.isVisibleTo(self.page):
                left = child.mapTo(self.page, child.rect().topLeft()).x()
                right = child.mapTo(self.page, child.rect().bottomRight()).x()
                self.assertGreaterEqual(left, 0, child.objectName() or type(child).__name__)
                name = child.objectName() or type(child).__name__
                if isinstance(child, QLabel):
                    name += ': ' + child.text()[:80]
                if right >= self.page.width():
                    chain = []
                    parent = child
                    while parent is not None:
                        layout = parent.layout()
                        chain.append(dict(kind=type(parent).__name__, name=parent.objectName(),
                                          geometry=parent.geometry().getRect(),
                                          minimum=parent.minimumSize().toTuple(),
                                          maximum=parent.maximumSize().toTuple(),
                                          hint=parent.sizeHint().toTuple(),
                                          minimum_hint=parent.minimumSizeHint().toTuple(),
                                          direction=(layout.direction().value if layout is not None
                                                     and hasattr(layout, 'direction') else None)))
                        if parent is self.page:
                            break
                        parent = parent.parentWidget()
                    name = json.dumps(dict(check='mobile-bounds', child=name, left=left, right=right,
                                           page_width=self.page.width(), paired=self.paired(),
                                           adapter=os.environ.get('BEAMER_MOBILE_PROBE_ADAPTER', '0'),
                                           grouped=bool(self.page.column_fit.column.property('grouped_page')),
                                           chain=chain))
                    print(name, flush=True)
                    destination = os.environ.get('BEAMER_MOBILE_RENDER_DIR')
                    if destination:
                        Path(destination).mkdir(parents=True, exist_ok=True)
                        self.assertTrue(self.page.grab().save(str(Path(destination) / 'overflow.png')))
                self.assertLess(right, self.page.width(), name)

    def change_zone(self, **changes):
        self.zone['config'].update(changes)

    def complete_pairing(self):
        settings = app_config.load_settings(self.path)
        peerlist.add_peer(settings, self.phone, None)
        app_config.write_settings(self.path, settings)
        self.refresh()

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.flush()

    def test_download_address_fits_at_supported_widths(self):
        previous_dark, previous_sheet = theme.is_dark(), self.app.styleSheet()
        self.addCleanup(theme.set_dark, previous_dark)
        self.addCleanup(self.app.setStyleSheet, previous_sheet)
        address = self.access.address
        text = 'beamerapp.co.uk/pocket'
        for dark in (False, True):
            theme.set_dark(dark)
            self.app.setStyleSheet(theme.stylesheet())
            address.refresh_colours()
            # This fixture mounts the real page without the sidebar and its one-pixel rule.
            for width, rail in ((480, 56), (640, 144), (900, 176), (1440, 176), (2560, 176)):
                with self.subTest(width=width, dark=dark):
                    self.page.resize(width - rail - 1, 760)
                    self.flush()
                    self.page.ensureWidgetVisible(address, 0, 0)
                    self.flush()
                    self.assertTrue(address.isVisibleTo(self.page))
                    self.assertIn(f'>{text}</a>', address.text())
                    shown = QRect(address.mapTo(self.page.viewport(), QPoint()), address.size())
                    self.assertTrue(self.page.viewport().rect().contains(shown))
                    contents = address.contentsRect()
                    text_width = address.fontMetrics().horizontalAdvance(text)
                    self.assertGreaterEqual(contents.width(), text_width)
                    self.assertGreaterEqual(address.height() + 1, address.heightForWidth(address.width()))
                    with mock.patch.object(mobile_page, '_open_url') as open_url:
                        QTest.mouseClick(address, Qt.MouseButton.LeftButton,
                                         pos=QPoint(contents.left() + text_width - 4, contents.center().y()))
                    open_url.assert_called_once_with(mobile_access.DOWNLOAD_URL)

    def test_download_only_then_pair_controls_then_last_unpair_returns_download(self):
        self.assertIn('mobile', pages_win.KEYS)
        self.assertTrue(self.access.download.isVisibleTo(self.page))
        visible_labels = [label.text() for label in self.page.findChildren(QLabel)
                          if label.isVisibleTo(self.page)]
        for text in ('Mobile', 'Get Beamer Pocket'):
            self.assertIn(text, visible_labels)
        badges = [badge for badge in self.page.findChildren(widgets.AlphaBadge)
                  if badge.isVisibleTo(self.page)]
        self.assertEqual([badge.accessibleName() for badge in badges], ['Beta'])
        self.assertIn('beamerapp.co.uk/pocket', self.access.address.text())
        self.assertFalse(self.page.findChildren(feature_ledger.CapabilityLedgerPage))
        self.assertFalse(self.surface.phone_zone_enabled.isVisibleTo(self.page))
        self.assertFalse(self.host.phone_machines.isVisibleTo(self.page))
        self.assertFalse(self.surface.shortcuts_module.isVisibleTo(self.page))
        self.assertEqual(self.access.qr.accessibleDescription(), 'https://beamerapp.co.uk/pocket')
        self.assertTrue(self.access.qr._rows)
        # One sentence explains the invited Pocket test, the next explains how to request a place.
        self.assertEqual(self.access.download_note.text().count('.'), 2)
        self.click(self.pair_button)
        self.assertFalse(self.access.qr.isVisibleTo(self.page))
        self.flush()
        self.assertTrue(self.surface.phone_zone_enabled.isVisibleTo(self.page))
        self.assertTrue(self.host.phone_machines.isVisibleTo(self.page))
        self.assertTrue(self.surface.shortcuts_module.isVisibleTo(self.page))
        self.click(self.surface.phone_zone_enabled)
        self.assertTrue(self.zone['config']['enabled'])
        self.click(self.remove_button)
        self.assertFalse(self.paired())
        self.host._sync_mobile_services.assert_called_once()
        self.assertTrue(self.access.download.isVisibleTo(self.page))
        self.assertFalse(self.surface.phone_zone_enabled.isVisibleTo(self.page))
        self.assertFalse(self.host.phone_machines.isVisibleTo(self.page))
        self.assertFalse(self.surface.shortcuts_module.isVisibleTo(self.page))
        self.host._set_inspector_source.assert_called_with('', 'mobile-download')

    def test_grouped_preview_fills_its_card_and_tracks_each_setting(self):
        self.surface.grouped()
        self.zone['displays'].extend((
            dict(id='wide', name='Wide display', rect=(1920, 0, 1920, 1200)),
            dict(id='portrait', name='Portrait display', rect=(3840, 0, 1080, 1920)),
        ))
        self.click(self.pair_button)
        self.click(self.surface.phone_zone_enabled)
        preview = self.surface.phone_zone_preview
        strip = self.surface.phone_zone_preview_target

        def check(ratio):
            self.flush()
            self.assertTrue(strip.isVisibleTo(self.page))
            self.assertEqual(preview.width(), preview.parentWidget().contentsRect().width())
            x, _, width, height = preview.screen_rect
            self.assertAlmostEqual(x, 1, delta=1)
            self.assertAlmostEqual(width, preview.width() - 2, delta=2)
            self.assertAlmostEqual(width / height, ratio, places=2)
            self.assertTrue(preview.rect().contains(strip.geometry()))
            return QRect(strip.geometry())

        right = check(16 / 9)
        screen = self.surface.phone_zone_screen
        QTest.keyClick(screen, Qt.Key.Key_Down)
        self.assertEqual(self.zone['config']['screen_id'], 'wide')
        wide = check(16 / 10)
        QTest.keyClick(screen, Qt.Key.Key_End)
        self.assertEqual(self.zone['config']['screen_id'], 'portrait')
        portrait = check(9 / 16)
        self.assertNotEqual(right, wide)
        self.assertNotEqual(wide, portrait)
        QTest.keyClick(self.surface.phone_zone_position, Qt.Key.Key_Home)
        left = check(9 / 16)
        self.assertLess(left.x(), portrait.x())
        QTest.keyClick(self.surface.phone_zone_size, Qt.Key.Key_End)
        large = check(9 / 16)
        self.assertGreater(large.width(), left.width())
        self.assertGreater(large.height(), left.height())

    def test_in_use_copy_follows_computer_and_phone_switches(self):
        noop = lambda *_args: None
        waiting = SimpleNamespace(tone='amber', word='Waiting', detail='Waiting for peer')
        for entry in (self.desktop, self.phone):
            with self.subTest(platform=entry['platform']):
                row = machines_win.PeerRow(entry['token'], noop, noop, noop, noop, noop)
                row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                self.addCleanup(row.deleteLater)
                for initial in (True, False):
                    row.refresh({**entry, 'in_use': initial}, entry['name'], waiting, '')
                    if entry is self.desktop and hasattr(row, 'more'):
                        row.more.set_open(True)
                    row.show()
                    self.flush()
                    for enabled in (initial, not initial, initial):
                        self.assertTrue(row.in_use.isVisible())
                        self.assertTrue(row._in_use_note.isVisible())
                        self.assertEqual(row.in_use.isChecked(), enabled)
                        if entry is self.phone:
                            prefix = 'On:' if enabled else 'Off on this PC:'
                        else:
                            prefix = 'The paired computer can connect.' if enabled else 'The paired computer is disconnected.'
                        self.assertTrue(row._in_use_note.text().startswith(prefix), row._in_use_note.text())
                        self.assertEqual(row._in_use_note.text(), row.in_use.toolTip())
                        self.click(row.in_use)

    def test_sticky_history_never_reveals_controls_without_current_trust(self):
        settings = app_config.load_settings(self.path)
        settings['mobile_ever_paired'] = True
        app_config.write_settings(self.path, settings)
        self.refresh()
        self.assertTrue(self.access.download.isVisibleTo(self.page))

    def test_native_renders_and_bounds_across_pairing_widths_and_appearances(self):
        destination = os.environ.get('BEAMER_MOBILE_RENDER_DIR')
        geometry = []
        for dark in (False, True):
            theme.set_dark(dark)
            self.app.setStyleSheet(theme.stylesheet())
            for width in (360, 640, 900, 1100, 2560):
                self.page.resize(width, 760)
                for paired in (False, True):
                    self.click(self.pair_button if paired else self.remove_button)
                    if paired:
                        self.assertTrue(self.surface.zone_section.isVisibleTo(self.page))
                    self.flush()
                    self.assertEqual(self.page.width(), width)
                    active = self.page.widget()
                    self.assertLessEqual(active.width(), width)
                    self.assert_bounds()
                    name = f'qt-{width}-{"dark" if dark else "light"}-{"paired" if paired else "unpaired"}'
                    geometry.append(dict(name=name, width=width, paired=paired,
                        active=active.objectName(), qr_width=self.access.qr.width()))
                    if destination:
                        directory = Path(destination)
                        directory.mkdir(parents=True, exist_ok=True)
                        self.assertTrue(self.page.grab().save(str(directory / f'{name}.png')))
                    self.click(self.surface.pair_button)
                    self.assert_bounds()
                    self.assertTrue(self.host.pocket_pairing.isVisibleTo(self.page))
                    self.page.ensureWidgetVisible(self.host.pocket_pairing.cancel_button, 0, 0)
                    self.flush()
                    if destination:
                        self.assertTrue(self.page.grab().save(str(directory / f'{name}-codes.png')))
                    self.click(self.host.pocket_pairing.cancel_button)
                    self.page.verticalScrollBar().setValue(0)
                    self.flush()
        if destination:
            (Path(destination) / 'qt-geometry.json').write_text(json.dumps(geometry, indent=2))

    def test_explicit_unpaired_route_opens_pairing_without_mobile_services(self):
        self.host._pair_mobile()
        self.host.pairing.begin_pairing.assert_called_once()
        self.assertTrue(self.host._pairing_open)
        self.assertFalse(self.paired())
        self.host._sync_mobile_services.assert_not_called()
        self.refresh()
        self.assertTrue(self.host._pairing_open)

    def test_inline_pairing_survives_refresh_and_cancel_when_expired_or_unavailable(self):
        self.host.pairing.begin_pairing.assert_not_called()
        self.click(self.surface.pair_button)
        self.host.pairing.begin_pairing.assert_called_once()
        self.assertTrue(self.host.pocket_pairing.isVisibleTo(self.page))
        self.assertFalse(self.surface.pair_row.isVisibleTo(self.page))
        self.assertTrue(all(qr._rows for qr in self.host.pocket_pairing.qrs.values()))
        self.assertIn('123456', self.host.pocket_pairing.manual.text())
        self.refresh()
        self.assertTrue(self.host._pairing_open)
        self.click(self.host.pocket_pairing.refresh_button)
        self.assertEqual(self.host.pairing.begin_pairing.call_count, 2)
        self.host.pocket_pairing.set_offer(None)
        self.click(self.host.pocket_pairing.cancel_button)
        self.assertFalse(self.host._pairing_open)
        self.assertTrue(self.surface.pair_row.isVisibleTo(self.page))
        self.assertFalse(self.host.pocket_pairing.isVisibleTo(self.page))
        self.host.pairing.error = 'Synthetic unavailable service'
        self.click(self.surface.pair_button)
        self.assertIn('unavailable', self.host.pocket_pairing.status.text())
        self.click(self.host.pocket_pairing.cancel_button)
        self.assertTrue(self.surface.pair_button.isVisibleTo(self.page))

    def test_phone_permissions_stay_visible_and_confirmation_restores_them(self):
        self.complete_pairing()
        row = self.host.phone_machines.rows[self.phone['token']]
        self.assertFalse(row.directions.isVisibleTo(self.page))
        self.assertTrue(row.context_group.isVisibleTo(self.page))
        self.assertFalse(row.send.isVisibleTo(self.page))
        self.assertFalse(row.allow.isVisibleTo(self.page))
        self.assertEqual(row.context_status.isVisibleTo(self.page), kvm.OWN_PLATFORM != 'windows')
        if kvm.OWN_PLATFORM == 'windows':
            self.click(row.context_switches['enabled'])
            self.host._set_desktop_context.assert_called_once_with(self.phone['token'], 'enabled', True)
        else:
            self.assertFalse(row.context_switches['enabled'].isEnabled())
            self.host._set_desktop_context.assert_not_called()
        self.click(row.remove_button)
        self.assertFalse(row.context_group.isVisibleTo(self.page))
        self.click(row.keep)
        self.assertTrue(row.context_group.isVisibleTo(self.page))

    def test_last_phone_removed_cancels_open_pairing_and_hides_zone(self):
        self.complete_pairing()
        self.click(self.surface.pair_button)
        self.assertTrue(self.host._pairing_open)
        self.click(self.remove_button)
        self.assertFalse(self.host._pairing_open)
        self.assertFalse(self.surface.zone_section.isVisibleTo(self.page))
        self.assertTrue(self.access.download.isVisibleTo(self.page))

    def test_stale_settings_hide_trusted_controls_and_cancel_pairing(self):
        self.complete_pairing()
        self.click(self.surface.pair_button)
        self.host._window_settings_stale = True
        self.refresh()
        self.assertFalse(self.host._pairing_open)
        self.assertFalse(self.surface.zone_section.isVisibleTo(self.page))
        self.assertFalse(self.host.phone_machines.isVisibleTo(self.page))
        self.assertTrue(self.access.download.isVisibleTo(self.page))


    def test_desktop_shortcuts_wait_for_the_first_pairing_in_both_layouts(self):
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                if grouped:
                    self.surface.grouped()
                    self.refresh()
                section = getattr(self.surface, 'shortcuts_section', self.surface.shortcuts_module)
                self.assertEqual(section is not self.surface.shortcuts_module, grouped)
                self.assertTrue(self.access.download.isVisibleTo(self.page))
                self.assertFalse(section.isVisibleTo(self.page))
                self.assertFalse(self.surface.add_shortcut_button.isVisibleTo(self.page))
                self.complete_pairing()
                self.assertTrue(section.isVisibleTo(self.page))
                self.assertTrue(self.surface.add_shortcut_button.isVisibleTo(self.page))
                self.click(self.remove_button)
                self.assertFalse(section.isVisibleTo(self.page))
                self.assertTrue(self.access.download.isVisibleTo(self.page))

    def test_grouped_pair_button_lines_up_with_its_hint(self):
        self.surface.grouped()
        for width in (900, 640, 900):
            with self.subTest(width=width):
                self.page.resize(width, 760)
                self.refresh()
                button = self.surface.pair_button.mapTo(self.page, QPoint()).x()
                note = self.surface.unlock_note.mapTo(self.page, QPoint()).x()
                self.assertTrue(self.surface.unlock_note.isVisibleTo(self.page))
                self.assertLessEqual(abs(button - note), 2, (button, note))

    def test_grouped_download_stage_opens_the_phones_card_over_pair_a_phone(self):
        """The stage and Pair a phone read as two unrelated blocks."""
        self.surface.grouped()
        self.access.grouped()
        connection = self.surface.connection_module
        self.assertIs(self.access.download.parentWidget(), connection)
        self.assertEqual(connection.layout().indexOf(self.access.download), 0)
        self.assertFalse(self.access.stage_frame.objectName() == 'mobile_download_stage')
        for width in (640, 900, 1440):
            with self.subTest(width=width):
                self.page.resize(width, 760)
                self.refresh()
                self.assertTrue(self.access.download.isVisibleTo(self.page))
                qr = self.access.qr.mapTo(self.page, QPoint())
                address = self.access.address.mapTo(self.page, QPoint())
                button = self.surface.pair_button.mapTo(self.page, QPoint())
                # QR left, words right, Pair a phone under both in the same card.
                self.assertGreater(address.x(), qr.x() + self.access.qr.width())
                self.assertGreater(button.y(), qr.y() + self.access.qr.height())
                self.assertLessEqual(abs(button.x() - qr.x()), 2, (button.x(), qr.x()))

    def test_reconnect_keeps_saved_trust_and_phone_options(self):
        self.complete_pairing()
        expected_peers = json.loads(self.path.read_text())['peers']
        for word in ("Waiting", "Connected", "Reconnecting", "Connected"):
            with self.subTest(state=word):
                state = SimpleNamespace(tone="signal" if word == "Connected" else "amber",
                                        word=word, detail="Synthetic connection state")
                self.host.phone_machines.set_peers([(self.phone, "Synthetic phone", state, "Android")])
                self.access.refresh()
                self.flush()
                self.assertTrue(self.paired())
                self.assertFalse(self.access.download.isVisibleTo(self.page))
                self.assertTrue(self.surface.zone_section.isVisibleTo(self.page))
                self.assertFalse(self.host._pairing_open)
        self.assertEqual(json.loads(self.path.read_text())['peers'], expected_peers)


if __name__ == '__main__':
    unittest.main()
