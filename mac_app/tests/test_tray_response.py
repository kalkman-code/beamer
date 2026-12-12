"""Menu bar response setting and title without creating a visible status item."""
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import AppKit
import kvm_bridge_app as app
from core.tray_response import TrayResponseCounter

from settings_store import SettingsError, SettingsStore


class TrayResponseSettingsTests(unittest.TestCase):
    def test_off_by_default_and_restored_after_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            store = SettingsStore(path)
            settings = store.current()
            self.assertFalse(settings['tray_response_time'])
            settings['tray_response_time'] = True
            store.save_settings(settings)
            restored = SettingsStore(path).current()
            self.assertTrue(restored['tray_response_time'])
            from core import settings_sync
            self.assertNotIn('tray_response_time', settings_sync.mac_values(restored))

    def test_only_booleans_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            for value in (None, 1, 'yes'):
                settings = store.current()
                settings['tray_response_time'] = value
                with self.subTest(value=value), self.assertRaises(SettingsError):
                    store.save_settings(settings)


class TrayResponseTitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.button = AppKit.NSButton.alloc().initWithFrame_(((0, 0), (90, 22)))
        self.button.setBordered_(False)
        self.counter = TrayResponseCounter(lambda: None, clock=lambda: 1)
        self.counter.set_enabled(True)
        self.item = SimpleNamespace(button=lambda: self.button, setLength_=mock.Mock())
        self.tray = SimpleNamespace(_quitting=False, tray_response_counter=self.counter,
            _nsapp=SimpleNamespace(nsstatusitem=self.item),
            control_window=SimpleNamespace(_header_response_time=lambda: ('Peer', 5, True)),
            _symbol='local', _icon_nsimage=object(), status_item_view=self.item,
            controller=SimpleNamespace(cfg=SimpleNamespace(hide_addresses=False)),
            _drive_status=lambda: 'Driving Work PC', _last_drive_status='Driving Work PC',
            _last_refusal='', _refusal_notices=SimpleNamespace(reset=mock.Mock()))
        self.tray._refresh_tray_state = lambda: app.TrayApp._refresh_tray_state(self.tray)

    def test_native_button_has_only_title_and_monospaced_digits(self):
        for value in (None, 0, 5, 24, 999, 3000):
            text = app.set_response_title(self.button, value)
            self.assertEqual(self.button.title(), '—' if value is None else f'{value} ms')
            self.assertIsNone(self.button.image())
            self.assertIn('Response time:', self.button.accessibilityLabel())
            self.assertLessEqual(self.button.cell().cellSize().width, 90)
        font = self.button.font()
        widths = [AppKit.NSAttributedString.alloc().initWithString_attributes_(
            digit, {AppKit.NSFontAttributeName: font}).size().width for digit in '0189']
        self.assertLess(max(widths) - min(widths), .01)
        self.assertEqual(font.pointSize(), AppKit.NSFont.menuBarFontOfSize_(0).pointSize())

    def test_slot_keeps_one_width_while_the_value_changes_digits(self):
        lengths = []
        self.item.setLength_ = lengths.append
        for value in (6, 16, None, 9, 99):
            self.tray.control_window._header_response_time = lambda value=value: ('Peer', value, value is not None)
            self.counter._sampled_at = None
            app.TrayApp._refresh_tray_response(self.tray)
        self.assertEqual(len(set(lengths)), 1, lengths)
        self.assertEqual(self.button.title(), '99 ms')
        self.assertGreaterEqual(lengths[0], self.button.intrinsicContentSize().width)
        self.tray.control_window._header_response_time = lambda: ('Peer', 120, True)
        self.counter._sampled_at = None
        app.TrayApp._refresh_tray_response(self.tray)
        self.assertGreater(lengths[-1], lengths[0])
        self.assertEqual(self.button.title(), '120 ms')

    def test_title_reuses_sidebar_selection_and_clears_on_disconnect(self):
        app.TrayApp._refresh_tray_response(self.tray)
        self.assertEqual(self.button.title(), '5 ms')
        self.assertIsNone(self.tray._icon_nsimage)
        self.assertEqual(self.button.toolTip(), 'Driving Work PC\nResponse time: 5 ms')
        self.tray.control_window._header_response_time = lambda: ('', 5, False)
        app.TrayApp._refresh_tray_response(self.tray)
        self.assertEqual(self.button.title(), '—')
        self.assertEqual(self.button.toolTip(), 'Driving Work PC\nResponse time: —')

    def test_response_tooltip_preserves_redacted_drive_state_and_refusal(self):
        self.tray.controller.cfg.hide_addresses = True
        self.tray._drive_status = lambda: 'Driving 192.0.2.21'
        self.tray._last_drive_status = 'Driving 192.0.2.21'
        self.tray._last_refusal = (
            "Can't cross to 192.0.2.21: it is being driven from 192.0.2.22.")
        app.TrayApp._refresh_tray_response(self.tray)
        tooltip = self.button.toolTip()
        self.assertIn('Driving', tooltip)
        self.assertIn("Can't cross to", tooltip)
        self.assertIn('Response time: 5 ms', tooltip)
        self.assertNotIn('192.0.2.', tooltip)

    def test_cold_start_stages_title_before_status_item_exists(self):
        self.tray._nsapp = SimpleNamespace()
        self.tray.control_window._header_response_time = lambda: ('', None, False)
        app.TrayApp._refresh_tray_response(self.tray)
        self.assertEqual(self.tray._title, '—')
        self.assertIsNone(self.tray._icon_nsimage)
        self.tray._nsapp = SimpleNamespace(nsstatusitem=self.item)
        app.TrayApp._refresh_tray_response(self.tray)
        self.assertEqual(self.button.title(), '—')

    def test_disabling_restores_original_template_glyph(self):
        app.TrayApp._refresh_tray_response(self.tray)
        self.tray.settings_store = SimpleNamespace(current=lambda: {'tray_response_time': False})
        self.tray._nsapp.setStatusBarIcon = mock.Mock()
        self.item.title = self.button.title
        self.item.setTitle_ = self.button.setTitle_
        app.TrayApp.set_menu_bar_symbol(self.tray, 'local')
        self.assertFalse(self.counter.enabled)
        self.assertEqual(self.tray._symbol, 'local')
        self.assertIsNotNone(self.tray._icon_nsimage)
        self.assertEqual(self.button.title(), '')
        self.assertEqual(self.button.accessibilityLabel(), app.tr('Input on this Mac'))
        self.tray._nsapp.setStatusBarIcon.assert_called_once()
        self.item.setLength_.assert_called_with(AppKit.NSVariableStatusItemLength)


class TrayResponseControlTests(unittest.TestCase):
    def test_keyboard_event_saves_preference_and_survives_page_change(self):
        from design_offscreen import offscreen_control_window, settle
        control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.tile_hover.stop)
        self.addCleanup(control.previews.stop)
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            control.settings_store = store
            control._select_page('app')
            settle(control.window)
            switch = control.tray_response_switch
            self.assertFalse(switch.value)
            self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
            event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, control.window.windowNumber(), None, ' ', ' ', False, 49)
            switch.view.keyDown_(event)
            self.assertTrue(switch.value)
            self.assertTrue(SettingsStore(store.path).current()['tray_response_time'])
            control._select_page('crossing')
            control._select_page('app')
            settle(control.window)
            self.assertTrue(switch.value)
            self.assertFalse(control.window.isVisible())
