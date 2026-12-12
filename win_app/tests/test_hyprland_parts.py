from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import platform_parts


class HyprlandPartsTests(unittest.TestCase):
    def test_hyprland_uses_native_virtual_injection_but_keeps_portal_capture(self):
        parts = platform_parts.load('linux', {'XDG_SESSION_TYPE': 'wayland',
                                              'XDG_CURRENT_DESKTOP': 'Hyprland'})
        self.assertEqual(parts.injector.__name__, 'inject_hyprland')
        self.assertEqual(parts.capture.__name__, 'capture_portal')
        self.assertEqual(parts.desktop.__name__, 'desktop_portal')

    def test_gnome_and_kde_keep_the_consented_remote_desktop_portal(self):
        for desktop in ('GNOME', 'KDE', ''):
            parts = platform_parts.load('linux', {'XDG_SESSION_TYPE': 'wayland',
                                                  'XDG_CURRENT_DESKTOP': desktop})
            self.assertEqual(parts.injector.__name__, 'inject_portal')

    def test_x11_never_selects_virtual_wayland_input(self):
        parts = platform_parts.load('linux', {'XDG_SESSION_TYPE': 'x11',
                                              'XDG_CURRENT_DESKTOP': 'Hyprland'})
        self.assertEqual(parts.injector.__name__, 'inject_x11')
