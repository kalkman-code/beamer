"""Exercise native Map events with synthetic settings and without desktop input or services."""
import unittest
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox
import app_config
from core import audio_product, protocol
from core.tests import responder_harness
import pages_win
import theme
import test_qtport_pages as fixture
from actions_on_fixture import actions_on_for


class PageMap(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    def setUp(self):
        self.callback_errors = []
        import sys
        self.enterContext(patch.object(sys, 'excepthook', lambda kind, value, trace: self.callback_errors.append(str(value))))
        self.addCleanup(lambda: self.assertEqual(self.callback_errors, []))
        actions_on_for(self, "test_action_cue_selects_its_assignment_and_back_restores_the_unfinished_draft",
                       "test_task_homes_mount", "test_same_page_back_restores_crossing_extras")
        fixture.QtPortPages.setUp(self)
    dispose = fixture.QtPortPages.dispose

    def capture_state(self, note, *controls):
        """Recording plans override this hook to retain transient asserted states."""

    def scroll_to_control(self, control, margin=0):
        from PySide6.QtWidgets import QScrollArea
        fixture.settle(self.app)
        parent = control.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea) and parent.widget().isAncestorOf(control):
                # A pointer event needs the field itself visible in the viewport.
                point = control.mapTo(parent.widget(), control.rect().center())
                parent.ensureVisible(point.x(), point.y(), (control.width() + 1) // 2 + margin,
                                     (control.height() + 1) // 2 + margin)
            parent = parent.parentWidget()
        fixture.settle(self.app)

    def capture_visible_state(self, note, *controls):
        from PySide6.QtWidgets import QScrollArea
        from grouped_settings import DisclosureRow
        from feature_details import _Details
        for control in controls:
            buttons = []
            parent = control.parentWidget()
            while parent is not None:
                button = parent.toggle if isinstance(parent, _Details) else parent.button if isinstance(parent, DisclosureRow) else None
                if button is not None and button not in buttons:
                    buttons.append(button)
                parent = parent.parentWidget()
            for button in reversed(buttons):
                if not button.isChecked():
                    self.click(button)
            self.scroll_to_control(control, 24)
            self.assertTrue(control.isVisibleTo(self.window), note)
            self.assertTrue(control.visibleRegion().contains(control.rect()), note)
            parent = control.parentWidget()
            while parent is not None:
                if isinstance(parent, QScrollArea):
                    rect = QRect(control.mapTo(parent.viewport(), QPoint()), control.size())
                    self.assertTrue(parent.viewport().rect().contains(rect), (note, rect.getRect()))
                parent = parent.parentWidget()
            self.capture_state(note, control)

    def back_in_settings(self):
        QApplication.setActiveWindow(self.window)
        QTest.keyClick(self.window, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        fixture.settle(self.app)

    def click(self, control):
        self.scroll_to_control(control)
        self.assertTrue(control.isVisible(), control.accessibleName())
        self.assertFalse(control.visibleRegion().isEmpty(), control.accessibleName())
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)

    def overview(self):
        self.click(self.window.sidebar._buttons['overview'])
        return self.window.overview_page

    def assert_control_in_view(self, control):
        from PySide6.QtWidgets import QScrollArea
        QTest.qWait(40)
        fixture.settle(self.app)
        self.assertTrue(control.isVisibleTo(self.window), control.accessibleName())
        parent, checked = control.parentWidget(), False
        while parent is not None:
            if isinstance(parent, QScrollArea):
                rect = QRect(control.mapTo(parent.viewport(), QPoint()), control.size())
                self.assertTrue(parent.viewport().rect().adjusted(-1, -1, 1, 1).contains(rect),
                                (type(control).__name__, control.objectName(), control.accessibleName(),
                                 rect.getRect(), parent.viewport().size().toTuple()))
                checked = True
            parent = parent.parentWidget()
        self.assertTrue(checked, control.accessibleName())

    def test_task_homes_mount(self):
        window = self.window
        self.assertNotIn('advanced', window.sidebar._buttons)
        for row in window.crossing_ledger.rows.values():
            self.assertTrue(row.leave.isHidden())
            self.assertTrue(row.cycle.isHidden())
            self.assertTrue(row.clear.isHidden())
        for page, control in (('computers', window.port_entry), ('computers', window.hide_switch),
                              ('computers', window.same_master_switch), ('computers', window.machines.groups),
                              ('design', window.frame_rate_choice.view), ('app', window.app_shortcuts)):
            window._select_page(page)
            if control is window.port_entry:
                window.connection_more.set_open(True)
                QTest.qWait(250)
            fixture.settle(self.app)
            self.assertTrue(control.isVisibleTo(window.stack.currentWidget()), page)
        window._select_page('readiness')
        fixture.settle(self.app)
        from grouped_settings import OptionRow
        readiness = window._page_ledgers['readiness']
        retired = next(row for row in readiness.findChildren(OptionRow)
                       if row.isAncestorOf(window.input_module))
        self.assertFalse(retired.isVisibleTo(readiness))
        self.assertEqual(readiness.sections['groups'].title.text(), 'Setup checks')
        self.assertTrue(window.settings_destinations['computers', 'connection'][0].isAncestorOf(window.wayland_send_note))
        self.assertTrue(window.crossing_page.sections['guard'][0].isAncestorOf(window.wayland_crossing_note))
        self.assertTrue(readiness.sections['groups'].isAncestorOf(window.send_hint))
        self.assertTrue(window._page_ledgers['app'].isAncestorOf(window.app_shortcuts))
        self.click(window.sidebar._buttons['app'])
        self.capture_visible_state('Show in tray on App', window.tray_switch)
        checks = window.local_actions_module.shortcuts_module
        self.assertTrue(window.crossing_page.sections['desktop-actions'][0].isAncestorOf(checks))
        self.assertFalse(window.shortcut_customiser.isAncestorOf(checks))
        self.assertTrue(window.shortcut_verification.isHidden())
        self.assertEqual(window.shortcut_customiser.intro.text(), 'Choose a shortcut to open its settings.')
        self.assertTrue(window.shortcut_customiser.desktop_note.isHidden())

    def test_jump_link_keyboard_activation_reveals_without_recording_or_writing(self):
        window = self.window
        before = window.config_path.read_bytes()
        self.click(window.sidebar._buttons['crossing'])
        row = next(iter(window.crossing_ledger.rows.values()))
        window.crossing_page.other_disclosure.set_open(True)
        fixture.settle(self.app)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            with self.subTest(key=key):
                self.assertTrue(row.jump.property('settings_page'))
                window.stack.currentWidget().ensureWidgetVisible(row.jump)
                row.jump.setFocus()
                fixture.settle(self.app)
                QTest.keyClick(row.jump, key)
                fixture.settle(self.app)
                recorder = window.switching_shortcuts.rows['peer:' + row.peer]['recorder']
                self.assertTrue(recorder.isVisible())
                self.assertFalse(recorder.visibleRegion().isEmpty())
                self.assertFalse(row.jump.armed)
                self.assertFalse(window.sender.jump_recording)
                self.back_in_settings()
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_overview_native_controls_and_fit(self):
        window = self.window
        window.resize(1100, 660)
        QTest.mouseClick(window.sidebar._buttons['overview'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        overview = window.overview_page
        from core import overview as model
        kinds = {key: kind for _group, _name, rows in model.GROUPS for key, _caption, kind in rows}
        self.assertEqual(set(overview.controls), {key for key, kind in kinds.items() if kind != 'link'} | {'profile'})
        for key, kind in kinds.items():
            self.assertNotIn(key, overview.links)
            self.assertTrue(overview.reasons[key].text())
            control = overview.controls[key]
            if kind == 'switch':
                self.assertIsInstance(control, QCheckBox)
            self.assertTrue(control.isVisible(), key)
        profile = overview.controls['profile']
        self.assertIsInstance(profile, QComboBox)
        self.assertTrue(profile.isVisible())
        self.assertTrue(profile.isEnabled())
        scroll = window.stack.currentWidget()
        print('OVERVIEW', window.size(), scroll.size(), scroll.column_fit.column.size(),
              [(key, row.size()) for key, row in overview.rows.items()],
              overview.connection.size(), overview.message.size(), flush=True)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        last_link = overview.controls['receive']
        scroll.ensureWidgetVisible(last_link)
        fixture.settle(self.app)
        self.assertTrue(last_link.visibleRegion().contains(last_link.rect()))
        self.capture_visible_state('Overview last control', overview.controls['receive'])
        self.assertEqual(set(overview.values), {'computers'})
        if window._grants_in():
            self.assertFalse(overview.attention.isVisible())
        else:
            # On Wayland, portal input permissions start ungranted until Readiness grants them.
            self.assertTrue(overview.attention.isVisible())
            self.assertIn('Readiness', overview.attention_text.text())
            with patch.object(window, '_grants_in', return_value=True):
                overview.refresh()
                fixture.settle(self.app)
                self.assertFalse(overview.attention.isVisible())

    def test_each_quick_control_uses_canonical_action_and_persists(self):
        import platform_parts
        window = self.window
        self.enterContext(patch.object(window, '_grants_in', return_value=True))
        self.enterContext(patch.object(type(window.audio_service), 'available',
                                       new_callable=PropertyMock, return_value=True))
        overview = self.overview()
        paused = window.sender.crossing_paused
        self.click(overview.controls['crossing'])
        self.assertNotEqual(window.sender.crossing_paused, paused)
        for key, setting in (('send', 'clipboard_send_enabled'), ('receive', 'clipboard_receive_enabled')):
            before = getattr(window._config, setting)
            self.click(overview.controls[key])
            self.assertEqual(window._page, 'overview')
            self.assertNotEqual(getattr(window._config, setting), before)
            self.assertEqual(getattr(app_config.load_config(window.config_path), setting), not before)
        self.assertNotIn('input', overview.controls)
        self.click(window.sidebar._buttons['features'])
        choice = window.input_mode_choice
        if platform_parts.WAYLAND:
            self.assertFalse(choice._buttons['keyboard'].isEnabled())
            self.assertIn('Wayland', choice._buttons['keyboard'].toolTip())
            expected_input_mode = window._config.input_mode
        else:
            self.click(choice._buttons['keyboard'])
            expected_input_mode = 'keyboard'
            self.assertEqual(window._config.input_mode, expected_input_mode)
            self.assertEqual(app_config.load_config(window.config_path).input_mode, expected_input_mode)
        self.click(window.sidebar._buttons['audio'])
        if window.audio_page.switch_panel is not None:
            self.click(window.audio_page.more.header)
        audio = window.audio_page.automatic.toggle
        before = audio_product.normalise(app_config.load_settings(window.config_path).get('audio_follow'))
        self.assertTrue(audio.isEnabled())
        with patch.object(window.audio_service, 'request_automatic_permission') as capture, \
             patch.object(window.audio_service, 'configure') as configure:
            self.click(audio)
            capture.assert_not_called()
        after = audio_product.normalise(app_config.load_settings(window.config_path).get('audio_follow'))
        self.assertNotEqual(after['hear_controlled'], before['hear_controlled'])
        self.assertEqual(audio.isChecked(), after['hear_controlled'])
        self.assertEqual(configure.call_args.args[0]['hear_controlled'], after['hear_controlled'])
        for key in ('capture_consent', 'sources', 'capture_app'):
            self.assertEqual(after.get(key), before.get(key))
        self.click(window.sidebar._buttons['app'])
        self.overview()
        self.assertEqual(window.input_mode_choice.value, expected_input_mode)
        self.assertNotIn('animation', overview.controls)
        self.assertNotIn('animation', overview.links)
        self.assertNotIn('audio', overview.controls)
        self.assertEqual(audio.isChecked(), after['hear_controlled'])

    def test_audio_route_link_is_in_more_and_uses_the_current_theme_colour(self):
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QPushButton
        import tokens
        window = self.window
        self.click(window.sidebar._buttons['audio'])
        window.audio_page.open_more()
        link = next(button for button in window.audio_page.findChildren(QPushButton)
                    if button.property('settings_section') == 'keyboard/key-routes')
        target = window.settings_destinations['features', 'keyboard/key-routes'][0]
        self.assertTrue(target.isAncestorOf(window.route_media_target))
        status = window.audio_page.preferences
        self.assertTrue(status.rows[-1].isAncestorOf(link))
        self.assertEqual(status.rows[-1].property('grouped'), 'audio-row-last')
        self.assertEqual(status.rows[-2].property('grouped'), 'audio-row')
        self.assertEqual(link.styleSheet(), '')
        try:
            for dark in (True, False):
                with self.subTest(dark=dark):
                    window._apply_appearance('dark' if dark else 'light')
                    fixture.settle(self.app)
                    image = link.grab().toImage()
                    pixels = [image.pixelColor(x, y).rgb() for y in range(image.height())
                              for x in range(image.width())]
                    own = QColor(theme.colour('signal')).rgb()
                    other = QColor((tokens.PALETTE_LIGHT if dark else tokens.PALETTE)['signal']).rgb()
                    self.assertGreater(pixels.count(own), 5)
                    self.assertEqual(pixels.count(other), 0)
        finally:
            window._apply_appearance('light')
            fixture.settle(self.app)

    def test_failed_quick_saves_restore_persisted_state(self):
        window = self.window
        overview = self.overview()
        for key, setting in (('send', 'clipboard_send_enabled'), ('receive', 'clipboard_receive_enabled')):
            before = getattr(window._config, setting)
            with patch.object(window, '_persist', return_value=False):
                self.click(overview.controls[key])
            self.assertEqual(overview.controls[key].isChecked(), before)
            self.assertEqual(getattr(window._config, setting), before)
            self.assertIn('could not be saved', overview.message.text())

    def test_space_toggles_once_and_enter_opens_connection_details(self):
        window = self.window
        overview = self.overview()
        control = overview.controls['send']
        before = window._config.clipboard_send_enabled
        control.setFocus()
        QTest.keyClick(control, Qt.Key.Key_Space)
        fixture.settle(self.app)
        self.assertEqual(window._config.clipboard_send_enabled, not before)
        self.assertEqual(window._page, 'overview')
        overview.connection_link.setFocus()
        QTest.keyClick(overview.connection_link, Qt.Key.Key_Return)
        fixture.settle(self.app)
        self.assertEqual(window._page, 'computers')

    def test_links_reveal_each_changed_page_and_return(self):
        window = self.window
        overview = self.overview()
        from core.overview import DESTINATIONS
        self.click(overview.connection_link)
        self.assertEqual(window._page, 'computers')
        self.assertTrue(overview.fields.isVisibleTo(window))
        self.assertTrue(window.port_entry.isVisible())
        self.scroll_to_control(window.port_entry)
        self.assert_control_in_view(window.port_entry)
        self.back_in_settings()
        controls = dict(crossing=window.identify_button, input=window.input_mode_choice.view,
                        animation=window.glow_toggle, send=window.clipboard_privacy.send,
                        receive=window.clipboard_privacy.receive, audio=window.audio_page.automatic.toggle)
        for key, page in (('crossing', 'crossing'), ('input', 'features'), ('animation', 'design'),
                          ('send', 'transfers'), ('receive', 'transfers'), ('audio', 'audio')):
            self.assertNotIn(key, overview.links)
            window.settings_filter.navigate(*DESTINATIONS[key])
            fixture.settle(self.app)
            self.assertEqual(window._page, page)
            with self.subTest(link=key, page=page):
                if key != 'audio':
                    self.scroll_to_control(controls[key])
                self.assert_control_in_view(controls[key])
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')
        for page in ('computers', 'mobile', 'app'):
            window.settings_filter.navigate(page)
            fixture.settle(self.app)
            self.assertEqual(window._page, page)
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')

    def test_clipboard_failure_keeps_canonical_feedback_consistent(self):
        window = self.window
        overview = self.overview()
        window.settings_filter.navigate('transfers', 'clipboard')
        fixture.settle(self.app)
        self.assertEqual(window._page, 'transfers')
        privacy = window.clipboard_privacy
        self.click(privacy.send)
        before = privacy.send.isChecked()
        self.assertIn('Clipboard settings saved.', privacy.status.text())
        self.capture_state('Clipboard saved before failure', privacy.status)
        persisted = window.config_path.read_bytes()
        with patch.object(window, 'set_clipboard_settings', return_value=False):
            self.click(privacy.send)
        self.assertEqual(privacy.send.isChecked(), before)
        self.assertEqual(window.config_path.read_bytes(), persisted)
        self.assertIn('could not be saved', privacy.feedback.text())
        self.assertNotIn('Clipboard settings saved.', privacy.status.text())
        self.capture_state('Clipboard failed save: visible error and current status', privacy.feedback, privacy.status)
        privacy.refresh()
        self.assertNotIn('Clipboard settings saved.', privacy.status.text())
        self.capture_state('Clipboard failure survives refresh', privacy.feedback, privacy.status)
        self.back_in_settings()
        self.assertEqual(window._page, 'overview')
        window.settings_filter.navigate('transfers', 'clipboard')
        fixture.settle(self.app)
        self.assertIn('could not be saved', privacy.feedback.text())
        self.assertNotIn('Clipboard settings saved.', privacy.status.text())
        self.capture_state('Clipboard failure survives Back and re-entry', privacy.feedback, privacy.status)
        self.click(privacy.send)
        self.assertEqual(privacy.feedback.text(), '')
        self.assertIn('Clipboard settings saved.', privacy.status.text())
        self.capture_state('Clipboard save recovered without stale error', privacy.status)

    def test_contextual_cues_reveal_their_task_sections_without_writing(self):
        from PySide6.QtWidgets import QAbstractButton
        window = self.window
        before = window.config_path.read_bytes()
        checked = []
        for origin in ('crossing', 'features', 'design', 'mobile', 'transfers', 'audio', 'computers', 'readiness'):
            self.click(window.sidebar._buttons[origin])
            root = window.stack.currentWidget()
            cues = [button for button in root.findChildren(QAbstractButton) if button.property('settings_page')]
            for cue in cues:
                self.click(window.sidebar._buttons[origin])
                if origin == 'design' and window.design_target_header.isAncestorOf(cue):
                    self.click(window.design_moment_choice._buttons['crossing'])
                if origin == 'crossing':
                    extra = window.crossing_page.extras.isAncestorOf(cue)
                    advanced = window.crossing_page.advanced_edges.isAncestorOf(cue)
                    if extra and not window.crossing_page.showing_extras:
                        if window.crossing_page.showing_advanced_edges:
                            self.click(window.crossing_page.advanced_back_button)
                        self.click(window.crossing_extra_button)
                    elif advanced and not window.crossing_page.showing_advanced_edges:
                        if window.crossing_page.showing_extras:
                            self.click(window.crossing_page.back_button)
                        self.click(window.crossing_page.advanced_edges_button)
                    elif not extra and not advanced:
                        if window.crossing_page.showing_extras:
                            self.click(window.crossing_page.back_button)
                        if window.crossing_page.showing_advanced_edges:
                            self.click(window.crossing_page.advanced_back_button)
                from grouped_settings import DisclosureRow
                from feature_details import _Details
                ancestors = []
                ancestor = cue.parentWidget()
                while ancestor is not None:
                    ancestors.append(ancestor)
                    ancestor = ancestor.parentWidget()
                for ancestor in reversed(ancestors):
                    if isinstance(ancestor, DisclosureRow) and not ancestor.is_open:
                        self.click(ancestor.button)
                    elif isinstance(ancestor, _Details) and not ancestor.toggle.isChecked():
                        self.click(ancestor.toggle)
                if not cue.isVisible():
                    chain = []
                    ancestor = cue
                    while ancestor is not None:
                        chain.append((type(ancestor).__name__, ancestor.isHidden(), ancestor.objectName()))
                        ancestor = ancestor.parentWidget()
                    self.fail((origin, cue.text(), cue.property('settings_section'), chain))
                self.click(cue)
                self.assertEqual(window._page, cue.property('settings_page'))
                expected, _title = window.settings_destinations[
                    cue.property('settings_page'), cue.property('settings_section')]
                self.assertIsNotNone(window.settings_filter.highlighted, cue.text())
                revealed, _outline = window.settings_filter.highlighted
                self.assertTrue(revealed is expected or expected.isAncestorOf(revealed), cue.text())
                self.assertFalse(revealed.visibleRegion().isEmpty(), cue.text())
                if cue.property('settings_section') == 'map/display-size':
                    self.assert_control_in_view(window.display_size_smaller)
                    self.assert_control_in_view(window.display_size_larger)
                checked.append(cue.text())
                self.back_in_settings()
                self.assertEqual(window._page, origin)
        self.assertGreaterEqual(len(checked), 20)
        self.assertEqual(window.config_path.read_bytes(), before)
        print('CONTEXT CUES', len(checked), flush=True)

    def test_design_selection_and_draft_restore_after_a_contextual_visit(self):
        window = self.window
        self.click(window.sidebar._buttons['design'])
        mode, target = window._design_scope, window.design_target_choice.value
        before = window.config_path.read_bytes()
        import copy
        window._page_ledgers['design'].select('colour-palette')
        fixture.settle(self.app)
        self.click(window.glow_colour_choice.mode._buttons['custom'])
        self.click(window.custom_colour_mode._buttons['gradient'])
        window.custom_colour_count.setValue(3)
        window.custom_colour_angle.setValue(73)
        for field, text in zip(window.custom_colour_stops, ('#12', '#abcdef', 'bad colour')):
            self.click(field)
            field.selectAll()
            QTest.keyClicks(field, text)
        def form():
            return (window.custom_colour_mode.value, window.custom_colour_count.value(),
                    window.custom_colour_angle.value(), tuple(field.text() for field in window.custom_colour_stops),
                    window.custom_colour_preview.styleSheet())
        raw = form()
        draft = copy.deepcopy(window._custom_colour_draft)
        controls = (window.custom_colour_mode._buttons['gradient'], *window.custom_colour_stops[:3],
                    window.custom_colour_count, window.custom_colour_angle, window.custom_colour_preview)
        self.capture_visible_state('Design raw colour draft before App cue', *controls)
        self.click(window.design_appearance_link)
        self.assertEqual(window._page, 'app')
        self.capture_visible_state('Design draft App destination', *window.appearance_choice.view.buttons)
        self.back_in_settings()
        self.assertEqual(window._page, 'design')
        self.assertEqual((window._design_scope, window.design_target_choice.value), (mode, target))
        self.assertEqual(window._custom_colour_draft, draft)
        self.assertEqual(form(), raw)
        self.capture_visible_state('Design raw colour draft after Back', *controls)
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_action_cue_selects_its_assignment_and_back_restores_the_unfinished_draft(self):
        from core import virtual_desktops
        from grouped_settings import OptionRow
        from widgets import FormRow

        window = self.window
        settings = app_config.load_settings(window.config_path)
        settings['virtual_desktops'] = virtual_desktops.normalise(dict(actions=[dict(
            id='map160-work', action='next', shape='hotkey', display='synthetic',
            hotkey='alt+cmd+f8', enabled=True)], numbered_shortcuts={'2': 'ctrl+alt+2', '7': 'ctrl+alt+7'},
            numbered_checked={'2': True, '7': False}), platform='windows')
        app_config.write_settings(window.config_path, settings)
        window._window_settings(force=True)
        from dataclasses import replace
        window._config = replace(window._config, virtual_desktops=settings['virtual_desktops'])
        # This fixture bypasses sender startup; a file-watcher callback is not fixture setup.
        window.sender.update_config(window._config)
        editor = window.local_actions_module
        ssh_target_row = next(row for row in editor.findChildren(FormRow) if row.control is editor.ssh_peer)
        ssh_target_card = next(row for row in editor.findChildren(OptionRow) if row.content_only is ssh_target_row)
        editor.load_external(settings['virtual_desktops'])
        self.assertEqual(set(editor.ssh_targets), {
            peer['id'] for peer in settings['peers']
            if peer.get('host') and peer.get('in_use', True) is True
            and peer.get('port', 0) != 0 and peer.get('platform') in ('macos', 'windows', 'linux')})
        window.shortcut_customiser.refresh()
        window.settings_filter.navigate('crossing', 'desktop-actions')
        fixture.settle(self.app)
        editor.selection.setCurrentIndex(0)
        editor.action.setCurrentIndex(editor.action.findData('desktop'))
        editor.shape.setCurrentIndex(editor.shape.findData('hotkey'))
        editor.desktop.setValue(7)
        editor.start.setValue(12)
        editor.hotkey.set_value('alt+cmd+f9')
        editor.ssh_user.setText('unfinished-user')
        draft = editor.navigation_state()
        before = window.config_path.read_bytes()
        self.capture_visible_state('Action desktop draft before assignment cue', editor.hotkey, editor.hotkey.key, editor.desktop)
        cue = window.shortcut_customiser.rows['action:map160-work']['disable']
        self.click(cue)
        self.assertEqual(editor.selection.currentData(), 'map160-work')
        self.assertEqual(editor.hotkey.value, 'alt+cmd+f8')
        self.capture_visible_state('Action canonical assignment destination', editor.hotkey, editor.hotkey.key)
        self.back_in_settings()
        self.assertEqual(editor.navigation_state(), draft)
        self.capture_visible_state('Action desktop draft after Back', editor.hotkey, editor.hotkey.key, editor.desktop)
        self.assertEqual(window.config_path.read_bytes(), before)
        editor.action.setCurrentIndex(editor.action.findData('ssh'))
        self.assertTrue(ssh_target_card.isVisible())
        self.assertTrue(editor.ssh_peer.isVisible())
        self.assertGreater(editor.ssh_peer.count(), 1)
        editor.ssh_peer.setCurrentIndex(1)
        fixture.settle(self.app)
        self.assertIn(editor.ssh_peer.currentData(), editor.ssh_targets)
        self.capture_visible_state('Paired SSH user field before editing', editor.ssh_user)
        self.click(editor.ssh_user)
        editor.ssh_user.selectAll()
        QTest.keyClicks(editor.ssh_user, 'unfinished-user')
        ssh_draft = editor.navigation_state()
        self.capture_visible_state('Action SSH draft before assignment cue', editor.ssh_user)
        self.click(cue)
        self.assertEqual(editor.selection.currentData(), 'map160-work')
        self.capture_visible_state('Action SSH canonical assignment destination', editor.hotkey, editor.hotkey.key)
        self.back_in_settings()
        self.assertEqual(editor.navigation_state(), ssh_draft)
        self.capture_visible_state('Action SSH draft after Back', editor.ssh_user)
        self.assertEqual(window.config_path.read_bytes(), before)
        editor.numbered_slot.setValue(2)
        window.settings_filter.navigate('crossing', 'desktop-actions', shortcut='numbered:7')
        fixture.settle(self.app)
        self.assertEqual(editor.numbered_slot.value(), 7)
        self.back_in_settings()
        self.assertEqual(editor.numbered_slot.value(), 2)
        self.assertEqual(editor.numbered_recorder.value, editor.config['numbered_shortcuts']['2'])
        self.assertTrue(editor.numbered_checked.isChecked())
        self.assertEqual(window.config_path.read_bytes(), before)
        editor.config['actions'] = []
        editor.refresh_assignments()
        self.click(cue)
        self.assertIn('no longer available', window.footer_note.text())
        self.assertTrue(ssh_target_card.isHidden())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_shared_map_size_destination_uses_local_map_and_back_restores_selection(self):
        from core import crossing_state
        window = self.window
        settings = crossing_state.set_same_ways(app_config.load_settings(window.config_path), True,
                                                 platform='pc', now=100)['settings']
        app_config.write_settings(window.config_path, settings)
        window._pull_peer_fields()
        peer = window._peer_entries[0]['id']
        window._edit_profile_machine(peer)
        self.assertTrue(window.atlas_canvas.remote)
        old_size = window.display_size_machine.currentData()
        self.click(window.sidebar._buttons['computers'])
        before = window.config_path.read_bytes()
        window.settings_filter.navigate('crossing', 'map/display-size', peer=peer)
        fixture.settle(self.app)
        self.assertFalse(window.atlas_canvas.remote)
        self.assertEqual(window.display_size_machine.currentData(), peer)
        self.assertTrue(window.display_size_machine.isEnabled())
        self.assertTrue(window.display_size_larger.isEnabled() or window.display_size_smaller.isEnabled())
        self.assert_control_in_view(window.display_size_smaller)
        self.assert_control_in_view(window.display_size_larger)
        self.back_in_settings()
        self.assertEqual(window._page, 'computers')
        self.assertEqual(window._profile_machine(), peer)
        self.assertEqual(window.display_size_machine.currentData(), old_size)
        self.assertEqual(window.config_path.read_bytes(), before)
        refresh_sizes = window._refresh_display_sizes
        def disappear_from_map():
            window.atlas_canvas.tiles.pop(peer, None)
            refresh_sizes()
        with patch.object(window, '_refresh_display_sizes', side_effect=disappear_from_map):
            window.settings_filter.navigate('crossing', 'map/display-size', peer=peer)
            fixture.settle(self.app)
        self.assertEqual(window.display_size_machine.currentIndex(), -1)
        with patch.object(window, '_refresh_display_sizes', side_effect=disappear_from_map):
            window._refresh_display_sizes()
        self.assertEqual(window.display_size_machine.currentIndex(), -1)
        self.assertFalse(window.display_size_smaller.isEnabled())
        self.assertFalse(window.display_size_larger.isEnabled())
        self.assertIn('unavailable', window.footer_note.text())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_return_in_moved_port_field_uses_the_existing_save_action(self):
        window = self.window
        self.click(window.sidebar._buttons['computers'])
        window.settings_filter.navigate('computers', 'connection')
        fixture.settle(self.app)
        window.port_entry.setFocus()
        with patch.object(window, 'save_button') as button:
            QTest.keyClick(window.port_entry, Qt.Key.Key_Return)
            fixture.settle(self.app)
            button.click.assert_called_once_with()
        window.port_entry.setReadOnly(True)
        with patch.object(window, 'save_button') as button:
            QTest.keyClick(window.port_entry, Qt.Key.Key_Return)
            fixture.settle(self.app)
            button.click.assert_not_called()

    def test_same_page_back_cancels_canonical_recorders(self):
        window = self.window
        before = window.config_path.read_bytes()
        for page, section, editor in (('crossing', 'switching', window.switching_shortcuts),
                                      ('app', 'keyboard-shortcuts', window.app_shortcuts)):
            self.click(window.sidebar._buttons[page])
            key, row = next(iter(editor.rows.items()))
            window.settings_filter.navigate(page, section, shortcut=key)
            fixture.settle(self.app)
            recorder = row['recorder']
            self.click(recorder)
            self.assertTrue(recorder.armed)
            self.back_in_settings()
            self.assertEqual(window._page, page)
            self.assertFalse(recorder.armed)
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_nested_crossing_context_restores_view_selection_and_map_size(self):
        from PySide6.QtWidgets import QAbstractButton
        from core import crossing_state, peerlist
        window = self.window
        peers = peerlist.desktops(window._peer_entries)
        own, first, second = window._config.machine_id, peers[0]['id'], peers[1]['id']
        window._design_peer_caps = lambda: {entry['id']: {'layout', 'profiles'} for entry in peers}
        self.assertTrue(window._profile_event(crossing_state.set_same_ways, True))
        before = window.config_path.read_bytes()
        for viewed in (own, first):
            self.click(window.sidebar._buttons['crossing'])
            window._edit_profile_machine(viewed)
            window._choose_machine(first if viewed == own else own)
            original = (window._profile_viewed, window._chosen, window.atlas_canvas.selected,
                        window.display_size_machine.currentData())
            cue = next(button for button in window.crossing_page.sections['back'][0].findChildren(QAbstractButton)
                       if button.property('settings_page') == 'computers')
            self.click(cue)
            self.assertEqual(window._page, 'computers')
            row = window.machines.rows[peers[1]['token']]
            row.more.set_open(True)
            QTest.qWait(250)
            fixture.settle(self.app)
            arrange = next(button for button in row.findChildren(QAbstractButton)
                           if button.property('settings_page') == 'crossing')
            self.click(arrange)
            self.assertEqual(window._profile_viewed, second)
            self.back_in_settings()
            self.assertEqual(window._page, 'computers')
            self.assertEqual((window._profile_viewed, window._chosen, window.atlas_canvas.selected,
                              window.display_size_machine.currentData()), original)
            self.back_in_settings()
            self.assertEqual(window._page, 'crossing')
            self.assertEqual(window._profile_machine(), viewed)
            self.assertEqual(window.atlas_canvas.remote, viewed != own)
            self.assertEqual((window._profile_viewed, window._chosen, window.atlas_canvas.selected,
                              window.display_size_machine.currentData()), original)
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_same_page_back_restores_crossing_extras(self):
        window = self.window
        self.click(window.sidebar._buttons['crossing'])
        before = window.config_path.read_bytes()
        self.click(window.crossing_extra_button)
        self.assertTrue(window.crossing_page.showing_extras)
        window.settings_filter.navigate('crossing', 'map')
        fixture.settle(self.app)
        self.assertFalse(window.crossing_page.showing_extras)
        self.back_in_settings()
        self.assertTrue(window.crossing_page.showing_extras)
        self.click(window.crossing_page.back_button)
        window.settings_filter.navigate('crossing', 'desktop-actions')
        fixture.settle(self.app)
        self.assertTrue(window.crossing_page.showing_extras)
        self.back_in_settings()
        self.assertFalse(window.crossing_page.showing_extras)
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_map_size_destination_uses_editable_local_shared_owner(self):
        from core import crossing_state, peerlist
        window = self.window
        peers = peerlist.desktops(window._peer_entries)
        window._design_peer_caps = lambda: {entry['id']: {'layout', 'profiles'} for entry in peers}
        self.assertTrue(window._profile_event(crossing_state.set_same_ways, True))
        window._edit_profile_machine(peers[0]['id'])
        self.assertTrue(window.atlas_canvas.remote)
        self.click(window.sidebar._buttons['computers'])
        before = window.config_path.read_bytes()
        window.settings_filter.navigate('crossing', 'map/display-size', peer=peers[1]['id'])
        fixture.settle(self.app)
        self.assertEqual(window._profile_machine(), window._config.machine_id)
        self.assertFalse(window.atlas_canvas.remote)
        self.assertEqual(window.display_size_machine.currentData(), peers[1]['id'])
        self.assertTrue(window.display_size_machine.isEnabled())
        self.assertTrue(window.display_size_smaller.isEnabled() or window.display_size_larger.isEnabled())
        self.back_in_settings()
        self.assertEqual(window._profile_machine(), peers[0]['id'])
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_unavailable_map_size_destination_reveals_parent_without_writing(self):
        from core import peerlist
        window = self.window
        peer = peerlist.desktops(window._peer_entries)[1]
        window._set_peer_left_out(peer['token'], True)
        window._reflect_ways()
        self.assertLess(window.display_size_machine.findData(peer['id']), 0)
        self.click(window.sidebar._buttons['computers'])
        before = window.config_path.read_bytes()
        window.settings_filter.navigate('crossing', 'map/display-size', peer=peer['id'])
        fixture.settle(self.app)
        self.assertEqual(window._page, 'crossing')
        self.assertFalse(window.crossing_page.showing_extras)
        self.assertIn('unavailable', window.footer_note.text())
        self.assertTrue(window.settings_filter.highlighted[0].isVisible())
        window._refresh_display_sizes()
        self.assertIsNone(window.display_size_machine.currentData())
        self.assertFalse(window.display_size_smaller.isEnabled())
        self.assertFalse(window.display_size_larger.isEnabled())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_back_to_unavailable_map_size_reveals_parent(self):
        from PySide6.QtWidgets import QAbstractButton
        from core import peerlist
        window = self.window
        peer = peerlist.desktops(window._peer_entries)[1]
        self.click(window.sidebar._buttons['crossing'])
        window.display_size_machine.setCurrentIndex(window.display_size_machine.findData(peer['id']))
        window.settings_filter.navigate('crossing', 'profiles')
        fixture.settle(self.app)
        cue = next(button for button in window.crossing_page.sections['profiles'][0].findChildren(QAbstractButton)
                   if button.property('settings_page') == 'computers')
        self.click(cue)
        window._set_peer_left_out(peer['token'], True)
        window._reflect_ways()
        before = window.config_path.read_bytes()
        self.back_in_settings()
        self.assertEqual(window._page, 'crossing')
        self.assertFalse(window.crossing_page.showing_extras)
        self.assertIn('unavailable', window.footer_note.text())
        window._refresh_display_sizes()
        self.assertIsNone(window.display_size_machine.currentData())
        self.assertFalse(window.display_size_smaller.isEnabled())
        self.assertFalse(window.display_size_larger.isEnabled())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_active_peer_endpoint_response_and_privacy_are_one_identity(self):
        window = self.window
        overview = self.overview()
        peers = window._peer_entries
        peers = [dict(entry) for entry in peers]
        peers[0]['host'], peers[1]['host'] = '192.0.2.10', '192.0.2.20'
        for peer in peers[:2]:
            peer['label'] = peer['name'] = 'Same name'
        settings = dict(window._window_settings(), peers=peers)
        first, second = (protocol.read_id(entry['id']) for entry in peers[:2])
        link = SimpleNamespace(response_time_ms=23, live=lambda: True)
        with patch.object(window, '_window_settings', return_value=settings), \
             patch.object(window.sender.links, 'up', side_effect=lambda peer: peer == second), \
             patch.object(window.sender.links, '_link', return_value=link), \
             patch.object(window, '_label_of', return_value='Same name'), \
             patch.object(type(window.sender), 'owner', new_callable=unittest.mock.PropertyMock, return_value=second), \
             patch.object(window.server, 'links', return_value=set()):
            overview.refresh(measurement=True)
            self.assertEqual(overview.peer_id, second)
            self.assertEqual(overview.delay.text(), '23 ms')
            self.assertTrue(overview.identity.accessibleName().startswith('Same name · '))
            self.assertIn(peers[1]['host'], overview.endpoint.accessibleName())
            self.assertNotIn(peers[0]['host'] + ':', overview.endpoint.accessibleName())
            self.assertEqual(overview.history.samples, [23])
            peers[1]['host'] = '2001:db8::20'
            overview.refresh()
            endpoint = f"[2001:db8::20]:{peers[1]['port']}"
            self.assertEqual(overview.endpoint.accessibleName(), endpoint)
            self.assertEqual(overview.endpoint.toolTip(), endpoint)
            with patch.object(window, '_hide_addresses', return_value=True):
                self.click(overview.connection_link)
                overview.refresh()
                fixture.settle(self.app)
                self.assertEqual(overview.endpoint.text(), 'Addresses hidden')
                self.assertEqual(overview.endpoint.accessibleName(), 'Addresses hidden')
                self.assertEqual(overview.endpoint.toolTip(), 'Addresses hidden')
                for value in (overview.endpoint.text(), overview.endpoint.accessibleName(), overview.endpoint.toolTip()):
                    self.assertNotIn('2001:db8', value)
                    self.assertNotIn('192.0.2', value)
                address = overview.live_fields.get('address')
                label = address.value if address is not None and address.isVisibleTo(window) else overview.endpoint
                self.assertEqual(label.accessibleName(), 'Addresses hidden')
                self.capture_visible_state('Connection details endpoint with addresses hidden', label)
                self.back_in_settings()
            self.click(overview.connection_link)
            self.assertEqual(window._page, 'computers')
            self.assertNotIn('no longer paired', window.footer_note.text())
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')
            self.assertEqual(overview.peer_id, second)
            link.response_time_ms = None
            overview.refresh(measurement=True)
            self.assertEqual(overview.delay.text(), 'Not measured')
            self.assertEqual(overview.history.samples, [])
            self.assertNotIn('Not measured', overview.history.accessibleName())
            self.capture_state('Connected peer without a response sample', overview.delay)
        with patch.object(window.sender.links, 'up', return_value=False), patch.object(window.server, 'links', return_value=set()):
            overview.refresh(measurement=True)
            self.assertEqual(overview.history.samples, [])
            self.assertEqual(overview.delay.text(), 'Not measured')

    def test_disarmed_and_wayland_controls_keep_their_reason_and_saved_mode(self):
        window = self.window
        overview = self.overview()
        with patch.object(window, '_input_controller_blocked', True):
            overview.refresh()
            self.assertFalse(overview.controls['crossing'].isEnabled())
            self.assertIn('Readiness', overview.attention_text.text())
            self.capture_visible_state('Overview missing input permission', overview.attention_link)
            self.click(overview.attention_link)
            self.assertEqual(window._page, 'readiness')
            self.back_in_settings()
            overview = self.overview()
        import platform_parts
        window._config.input_mode = 'keyboard'
        with patch.object(platform_parts, 'WAYLAND', True):
            overview.refresh()
            self.assertNotIn('input', overview.controls)
            module = window._input_mode_module(window._config)
            self.addCleanup(module.deleteLater)
            choice = window.input_mode_choice
            self.assertEqual(choice.value, 'keyboard')
            for mode in ('keyboard', 'mouse'):
                self.assertFalse(choice._buttons[mode].isEnabled())
                self.assertIn('Wayland', choice._buttons[mode].toolTip())

    def test_crossing_settings_sharing_and_display_size_stay_with_the_map(self):
        window = self.window
        crossing = window.crossing_page
        mapping = crossing.sections['map'][0]
        profiles = crossing.sections['profiles'][0]
        display_size = crossing.sections['display-size'][0]
        self.assertTrue(mapping.isAncestorOf(crossing.crossing_sharing))
        self.assertTrue(display_size.isAncestorOf(window._page_ledgers['readiness'].resize_row))
        self.assertTrue(crossing.advanced_edges.isAncestorOf(display_size))
        before = window.config_path.read_bytes()
        self.click(window.sidebar._buttons['crossing'])
        window.settings_filter.navigate('crossing', 'profiles')
        fixture.settle(self.app)
        self.assertTrue(crossing.showing_extras)
        self.assertTrue(crossing.showing_extras)
        self.assertFalse(profiles.visibleRegion().isEmpty())
        self.assertEqual(window.config_path.read_bytes(), before)
        search = window.settings_filter
        field = search.fields[0]
        for key in ('section:profiles', 'crossing:profiles'):
            field.setFocus()
            field.selectAll()
            QTest.keyClicks(field, 'Saved crossing routes')
            fixture.settle(self.app)
            index = next(index for index, entry in enumerate(search.matches)
                         if entry.page == 'crossing' and entry.key == key)
            search.list.setCurrentRow(index)
            search.list.setFocus()
            QTest.keyClick(search.list, Qt.Key.Key_Return)
            fixture.settle(self.app)
            self.assertTrue(crossing.showing_extras)
            self.assertTrue(crossing.showing_extras)
            self.assertFalse(profiles.visibleRegion().isEmpty())
            self.assertEqual(window.config_path.read_bytes(), before)
        window._select_feature_capability('crossing-profile')
        fixture.settle(self.app)
        self.assertTrue(crossing.showing_extras)
        self.assertTrue(crossing.showing_extras)
        self.assertFalse(profiles.visibleRegion().isEmpty())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_aliases_and_removed_peer_recovery_never_write(self):
        window = self.window
        before = window.config_path.read_bytes()
        for alias, page in (('advanced', 'computers'), ('connection', 'computers'), ('diagnostics', 'computers'), ('frame-rate', 'design')):
            window._select_page(alias)
            fixture.settle(self.app)
            self.assertEqual(window._page, page)
        import feature_ledger
        import platform_parts
        window._select_feature_capability('fullscreen-hold')
        fixture.settle(self.app)
        self.assertEqual(window._page, 'crossing')
        expected_hold = feature_ledger.is_available(window.features_page.fullscreen_row)
        self.assertEqual(expected_hold, not platform_parts.WAYLAND)
        self.assertEqual(window.hold_switch.isVisibleTo(window.crossing_page), expected_hold)
        if platform_parts.WAYLAND:
            self.assertTrue(window.wayland_crossing_note.isVisibleTo(window.crossing_page))
        window.settings_filter.navigate('computers', 'paired', peer='ff' * 16)
        fixture.settle(self.app)
        self.assertIn('no longer paired', window.footer_note.text())
        self.assertEqual(window.config_path.read_bytes(), before)

    def test_long_labels_peer_counts_and_repeated_owner_changes(self):
        window = self.window
        overview = self.overview()
        window.resize(1100, 660)
        for key, caption in overview.captions.items():
            if caption.isVisible():
                # Captions wrap: a long translation grows its row, never an ellipsis.
                caption.setText(caption.text() + ' · ' + 'Lange Bezeichnung für diesen Computer ' * 3)
        fixture.settle(self.app)
        for key, caption in overview.captions.items():
            if caption.isVisible():
                self.assertNotIn('…', caption.text(), key)
                self.assertGreaterEqual(caption.height(), caption.heightForWidth(caption.width()) - 1, key)
        scroll = window.stack.currentWidget()
        for control in overview.controls.values():
            if control.isVisibleTo(window):
                # Long captions legitimately grow the page past the window, so each control is
                # scrolled in first; one clipped even then is a defect.
                scroll.ensureWidgetVisible(control)
                fixture.settle(self.app)
                self.assertFalse(control.visibleRegion().isEmpty())
        scroll.verticalScrollBar().setValue(0)
        for count in (0, 1, 2, 5):
            settings = dict(window._window_settings())
            settings['peers'] = [responder_harness.entry(bytes([90 + index]) * 16, 'Synthetic workstation ' + str(index))
                                 for index in range(count)]
            with patch.object(window, '_window_settings', return_value=settings):
                overview.refresh()
                self.assertEqual(overview.connection_words.text(), 'Connection details' if count else 'Pair a computer')
                if count:
                    self.assertIn('Synthetic workstation 0', overview.identity.text())
                self.capture_visible_state('Overview synthetic peer count ' + str(count), overview.identity)
        # Chosen through the App setting, so the Overview App row names the palette it shows.
        saved_appearance = window._config.appearance
        for appearance in ('light', 'dark'):
            window._appearance_chosen(appearance)
            overview.refresh()
            for width in (640, 1440):
                window.resize(width, 660)
                fixture.settle(self.app)
                self.capture_visible_state(f'Overview {appearance} width {width} top', overview.controls['crossing'])
                self.capture_visible_state(f'Overview {appearance} width {width} lower', overview.controls['receive'])
        window._appearance_chosen(saved_appearance)
        overview.refresh()
        window.resize(1100, 660)
        for zoom in (1.5, 2.0):
            window._set_zoom(zoom)
            fixture.settle(self.app)
            self.assertEqual(window._zoom_view.zoom, zoom)
            scroll = window.stack.currentWidget()
            page_scroll = scroll.verticalScrollBar()
            page_scroll.setValue(0)
            fixture.settle(self.app)
            heading = scroll.column_fit.column.layout().itemAt(0).widget()
            self.assertTrue(heading.visibleRegion().contains(heading.rect()), 'Overview heading at scroll top')
            self.capture_state(f'Overview zoom {zoom} top')
            self.assertEqual(page_scroll.value(), 0, 'The Overview heading must stay fully visible at the top')
            self.capture_visible_state(f'Overview zoom {zoom} first control', overview.controls['crossing'])
            self.capture_visible_state(f'Overview zoom {zoom} lower', overview.controls['receive'])
        window._set_zoom(1.0)
        fixture.settle(self.app)
        draft = '55123'
        window.port_entry.setText(draft)
        for index in range(200):
            window.settings_filter.navigate('transfers', 'clipboard')
            fixture.settle(self.app)
            self.assertEqual(window._page, 'transfers')
            self.back_in_settings()
            self.assertEqual(window._page, 'overview')
        self.assertEqual(window.port_entry.text(), draft)
        self.assertEqual(len(window.settings_filter._history), 0)

    def test_compact_zoom_sidebar_scrolls_to_its_last_page(self):
        window = self.window
        self.overview()
        window.resize(1100, 660)
        window._set_zoom(2.0)
        fixture.settle(self.app)
        self.assertEqual(window.minimumSize(), QSize(1280, 1080))
        self.assertEqual(window.size(), window.minimumSize())
        window.resize(1360, window.minimumHeight())
        fixture.settle(self.app)

        sidebar = window.sidebar
        scroll = sidebar.navigation_scroll
        viewport = scroll.viewport()
        rail = viewport.rect()
        bar = scroll.verticalScrollBar()
        self.assertEqual(bar.value(), 0)
        for key, button in sidebar._buttons.items():
            self.assertTrue(button._compact)
            icon_origin = QPoint(3, (button.height() - 18) // 2)
            icon = QRect(button.mapTo(viewport, icon_origin), QSize(18, 18))
            if rail.intersects(icon):
                self.assertTrue(rail.contains(icon), (key, icon.getRect(), rail.getRect()))
        self.capture_state('200% sidebar at the top')

        # Wrapped captions can still overflow the sidebar at the supported window minimum.
        for button in sidebar._buttons.values():
            button.setText(f"{button.text()} · Synthetic translated settings caption")
            button.setMinimumHeight(button.heightForWidth(button.width()))
        fixture.settle(self.app)
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), 0)
        zoom = window._zoom_view
        logical = viewport.mapTo(zoom._content, rail.center())
        physical = zoom.viewport().mapTo(window, zoom.mapFromScene(QPointF(logical)))
        for _ in range(4):
            if bar.value() == bar.maximum():
                break
            before = bar.value()
            QTest.wheelEvent(window.windowHandle(), QPointF(physical), QPoint(0, -1200))
            fixture.settle(self.app)
            self.assertGreater(bar.value(), before)
        self.assertEqual(bar.value(), bar.maximum())
        last = sidebar._buttons['app']
        self.assertTrue(viewport.rect().contains(QRect(last.mapTo(viewport, QPoint()), last.size())))
        self.assertTrue(sidebar.rect().contains(sidebar.foot.geometry()))
        self.capture_state('200% sidebar scrolled to the last page')
        self.click(last)
        self.assertEqual(window._page, 'app')

    def test_required_badge_has_equal_rendered_insets(self):
        from test_badge_centring import measure_badge
        window = self.window
        page = window._page_ledgers['readiness']
        with patch.object(window, '_grants_in', return_value=False):
            self.click(window.sidebar._buttons['readiness'])
            page.refresh_states()
            fixture.settle(self.app)
            badge = page.required_badge
            self.assertTrue(badge.isVisible())
            for dark in (False, True):
                window._apply_appearance('dark' if dark else 'light')
                fixture.settle(self.app)
                measured = measure_badge(badge)
                print('REQUIRED', json.dumps(measured), flush=True)
                self.assertLessEqual(abs(measured['left'] - measured['right']), 1)
                self.assertLessEqual(abs(measured['top'] - measured['bottom']), 1)

    def test_navigation_preserves_query_and_draft(self):
        window = self.window
        search = window.settings_filter
        window._select_page('overview')
        search.fields[0].setText('listening port')
        fixture.settle(self.app)
        entry = next(entry for entry in search.matches if entry.page == 'computers')
        search.open_result(entry)
        fixture.settle(self.app)
        self.assertEqual(search.query, 'listening port')
        self.assertEqual(window._page, 'computers')
        window.port_entry.setText('55123')
        self.back_in_settings()
        fixture.settle(self.app)
        self.assertIs(window.stack.currentWidget(), search.results)
        self.assertEqual(search.fields[0].text(), 'listening port')
        self.assertEqual(window.port_entry.text(), '55123')
