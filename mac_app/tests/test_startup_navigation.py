"""Native button activation in an unordered window uses its control action after hit-testing."""
import unittest
from unittest import mock

import AppKit
from test_window_geometry import kvm_bridge_app, offscreen_control_window


class StartupNavigationTests(unittest.TestCase):
    def make_control(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup, preload=False)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.window.close)
        return control

    def test_pages_attach_after_their_controls_are_built(self):
        build_features = kvm_bridge_app.ControlWindow._features_page
        windows_during_build = []

        def build(control, body):
            for _ in build_features(control, body):
                self.assertNotIn('features', control.pages)
                windows_during_build.append(body.window())
                yield

        with mock.patch.object(kvm_bridge_app.ControlWindow, '_features_page', autospec=True, side_effect=build):
            control = self.make_control()
            self.assertEqual(set(control.pages), {control.page})
            self.assertEqual(windows_during_build, [])
            control.sidebar.rows['features'][1].accessibilityPerformPress()
        self.assertTrue(windows_during_build)
        self.assertEqual(set(windows_during_build), {None})
        self.assertEqual(control.pages['features'].window(), control.window)
        first_visit = control.pages['features']
        step_count = len(windows_during_build)
        control.sidebar.rows['overview'][1].accessibilityPerformPress()
        control.sidebar.rows['features'][1].accessibilityPerformPress()
        self.assertIs(control.pages['features'], first_visit)
        self.assertEqual(len(windows_during_build), step_count)

    def test_opening_overview_is_fitted_once(self):
        fit_overview = kvm_bridge_app.ControlWindow._fit_overview
        with mock.patch.object(kvm_bridge_app.ControlWindow, '_fit_overview', autospec=True,
                               side_effect=fit_overview) as fit:
            control = self.make_control()
        self.assertEqual(control.page, 'overview')
        fit.assert_called_once_with(control)

    def test_page_switch_leaves_sidebar_width_measurements_alone(self):
        control = self.make_control()
        with mock.patch.object(control.sidebar, 'fit_alpha_marks', wraps=control.sidebar.fit_alpha_marks) as fit:
            control.sidebar.rows['features'][1].accessibilityPerformPress()
        fit.assert_not_called()
        self.assertEqual(control.page, 'features')

    def test_sidebar_selects_the_destination_once_per_click(self):
        control = self.make_control()
        sidebar = control.sidebar
        with mock.patch.object(sidebar, 'select', wraps=sidebar.select) as select:
            sidebar.rows['features'][1].accessibilityPerformPress()
        select.assert_called_once_with('features')
        self.assertEqual(control.page, 'features')
        self.assertEqual(sidebar.selected, 'features')

    def test_computers_settings_link_uses_native_press_and_opens_crossing(self):
        control = self.make_control()
        control._select_page('computers')
        for more in control.grouped_disclosures.get('computers', ()):
            more.set_open(True)
        pending = [control.pages['computers']]
        link = None
        while pending:
            view = pending.pop()
            if isinstance(view, AppKit.NSButton) and str(view.title()).startswith('Change in Crossing'):
                link = view
                break
            pending.extend(view.subviews())
        self.assertIsNotNone(link)
        self.assertTrue(link.isEnabled())
        self.assertFalse(link.isHiddenOrHasHiddenAncestor())
        link.performClick_(None)
        self.assertEqual(control.page, 'crossing')


if __name__ == '__main__':
    unittest.main()
