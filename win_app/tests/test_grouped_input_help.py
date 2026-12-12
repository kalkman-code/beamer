"""Short Input guidance stays visible through native action and page-return journeys."""
import json
import unittest
from unittest import mock

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QLabel
import app_config
import grouped_settings
import test_qtport_pages as fixture
import tokens
import widgets


class InputHelp(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        kvm = fixture.layout_fixture.kvm
        self.enterContext(mock.patch.object(kvm.WindowsApplication, '_make_idle_pointer',
            return_value=mock.Mock(spec=('cancel', 'driver_left'))))
        if kvm.platform_parts.WAYLAND:
            # The X11 build forced below passes an own-motion hook the portal capture part lacks.
            hooks = kvm.capture_win.Hooks
            self.enterContext(mock.patch.object(kvm.capture_win, 'Hooks',
                lambda *args, on_own_motion=None, **kwargs: hooks(*args, **kwargs)))
        self.enterContext(mock.patch.object(kvm.platform_parts, 'WAYLAND', False))
        for name in ('hide_pointer', 'show_pointer', 'restore_pointer'):
            self.enterContext(mock.patch.object(kvm.desktop_win, name, create=True))
        # With WAYLAND forced off the shared fixture patches local_display_map, which the Wayland
        # desktop module does not have: give it one for the fixture to replace.
        if not hasattr(kvm.desktop_win, 'local_display_map'):
            self.enterContext(mock.patch.object(kvm.desktop_win, 'local_display_map', create=True))
        fixture.QtPortPages.setUp(self)

    def test_short_idle_guidance_stays_inline_after_search_switch_refresh_and_return(self):
        window = self.window
        page = window.features_page
        note = page._targets['idle-pointer'].description
        retained = window.pointer_switch
        records = []
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 900):
                window.resize(width, 760)
                window._select_page('features')
                fixture.settle(self.app)
                self.assertTrue(note.isVisibleTo(window))
                self.assertIsInstance(page._targets['idle-pointer'], grouped_settings.OptionRow)
                self.assertNotIsInstance(page._targets['idle-pointer'], grouped_settings.DisclosureRow)
                parent = note.parentWidget()
                while parent is not None and parent is not page:
                    self.assertNotIsInstance(parent, grouped_settings.DisclosureRow)
                    parent = parent.parentWidget()
                window.settings_filter.set_query('after control ends')
                entry = next(entry for entry in window.settings_filter.matches
                             if entry.page == 'features' and entry.key == 'idle-pointer')
                window.settings_filter.open_result(entry)
                fixture.settle(self.app)
                self.assertEqual(window._page, 'features')
                before = retained.isChecked()
                retained.click()
                fixture.settle(self.app)
                self.assertEqual(retained.isChecked(), not before)
                self.assertEqual(app_config.load_settings(window.config_path)['hide_idle_pointer'], not before)
                retained.click()
                page.refresh_states()
                window._select_page('app')
                window._select_page('features')
                fixture.settle(self.app)
                self.assertIs(window.pointer_switch, retained)
                self.assertTrue(note.isVisibleTo(window))
                self.assertGreater(note.width(), 0)
                self.assertGreater(note.height(), 0)
                metrics = note.fontMetrics()
                measured = metrics.boundingRect(QRect(0, 0, int(tokens.READING_WIDTH), 10000),
                    Qt.TextFlag.TextWordWrap, note.text()).height()
                self.assertLessEqual(measured, 3 * metrics.lineSpacing())
                records.append(dict(appearance=appearance, width=width,
                    note=note.geometry().getRect(), measured_help_height=measured,
                    line_spacing=metrics.lineSpacing()))
        print(json.dumps(dict(inline_idle_guidance=records)), flush=True)

    def test_long_and_interactive_help_keep_functional_disclosures(self):
        page = self.window.features_page
        section = page._section('synthetic-help', 'Synthetic helper qualification')
        long = page._plain()
        long.layout().addWidget(widgets.label('Long guidance remains grouped. ' * 45, 'note', wrap=True))
        interactive = page._plain()
        calls = []
        control = widgets.Switch('Synthetic retained control')
        control.toggled.connect(calls.append)
        interactive.layout().addWidget(widgets.label('Short control guidance.', 'note', wrap=True))
        interactive.layout().addWidget(control)
        rows = [page._details(section, title, content) for title, content in
                (('Long help', long), ('Interactive help', interactive))]
        self.window._select_page('features')
        fixture.settle(self.app)
        for row in rows:
            self.assertIsInstance(row, grouped_settings.DisclosureRow)
            self.assertIn(row, page.disclosures)
            row.button.click()
            fixture.settle(self.app)
            self.assertTrue(row.is_open)
            self.assertTrue(row.well.isVisibleTo(page))
        self.assertTrue(rows[1].well.isAncestorOf(control))
        control.click()
        self.assertEqual(calls, [True])
        page.collapse_all()
        fixture.settle(self.app)
        self.assertTrue(all(not row.is_open for row in rows))
        self.assertTrue(control.isChecked())


if __name__ == '__main__':
    unittest.main()
