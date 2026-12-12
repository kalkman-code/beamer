"""X11 workspace and physical identity policy with inert EWMH/RANDR connections."""
from contextlib import nullcontext
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import desktop_x11 as desktop


class DesktopX11PolicyTests(unittest.TestCase):
    def connection(self):
        display, root = Mock(), Mock()
        display.intern_atom.side_effect = lambda value: value
        return NS(display=display, root=root)

    def switch(self, conn, state, direction, *, escape=False, properties=None):
        client = Mock(side_effect=lambda **kwargs: kwargs)
        with patch.object(desktop, "_session", return_value=nullcontext(conn)), \
                patch.object(desktop, "_workspace_state", side_effect=state), \
                patch.object(desktop, "_property", side_effect=lambda conn, window, name: (properties or {}).get(name)), \
                patch.dict("sys.modules", {"Xlib.protocol.event": NS(ClientMessage=client)}):
            return desktop.switch_workspace(direction, escape=escape)

    def test_numbered_switch_is_requested_without_claiming_observed_arrival(self):
        conn = self.connection()
        self.assertEqual(self.switch(conn, [(0, 3), (0, 3)], 2), ("accepted", (1, 3)))
        event = conn.root.send_event.call_args.args[0]
        self.assertEqual(event["data"], (32, [1, 0, 0, 0, 0]))
        conn.display.flush.assert_called_once()
        with patch.object(desktop, "_session", return_value=nullcontext(conn)), \
                patch.object(desktop, "_workspace_state", return_value=(0, 3)):
            self.assertFalse(desktop.workspace_observed((1, 3)))

    def test_boundaries_invalid_targets_and_unknown_state_never_send(self):
        for state, direction, status in (((2, 3), "next", "boundary"), ((0, 3), "previous", "boundary"),
                                          ((0, 3), 0, "unsupported"), ((0, 3), True, "unsupported"),
                                          (None, "next", "unsupported")):
            conn = self.connection()
            self.assertEqual(self.switch(conn, [state], direction), (status, None))
            conn.root.send_event.assert_not_called()

    def test_workspace_change_during_validation_is_not_sent(self):
        conn = self.connection()
        self.assertEqual(self.switch(conn, [(0, 3), (1, 3)], "next"), ("failed_unknown", None))
        conn.root.send_event.assert_not_called()

    def test_escape_refuses_an_occupied_fullscreen_destination(self):
        conn = self.connection()
        properties = {"_NET_SUPPORTED": ["_NET_CLIENT_LIST", "_NET_WM_DESKTOP", "_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN"],
                      "_NET_CLIENT_LIST": [77], "_NET_WM_DESKTOP": [1], "_NET_WM_STATE": ["_NET_WM_STATE_FULLSCREEN"]}
        self.assertEqual(self.switch(conn, [(0, 3)], "next", escape=True, properties=properties), ("unsupported", None))
        conn.root.send_event.assert_not_called()
        properties["_NET_WM_DESKTOP"] = None
        self.assertEqual(self.switch(conn, [(0, 3)], "next", escape=True, properties=properties), ("failed_unknown", None))

    def test_workspace_properties_must_be_supported_and_self_consistent(self):
        conn = self.connection()
        for current, count, expected in ((0, 3, (0, 3)), (3, 3, None), (-1, 3, None)):
            values = {"_NET_SUPPORTED": ["_NET_CURRENT_DESKTOP", "_NET_NUMBER_OF_DESKTOPS"],
                      "_NET_CURRENT_DESKTOP": [current], "_NET_NUMBER_OF_DESKTOPS": [count]}
            with patch.object(desktop, "_property", side_effect=lambda conn, window, name: values.get(name)):
                self.assertEqual(desktop._workspace_state(conn), expected)

    def test_hardware_identity_requires_edid_and_duplicate_identities_are_excluded(self):
        conn = self.connection()
        monitor = NS(outputs=[1], x=-1920, y=0, width_in_pixels=1920, height_in_pixels=1080)
        conn.display.has_extension.return_value = True
        conn.root.xrandr_get_monitors.return_value.monitors = [monitor]
        conn.display.xrandr_get_output_info.return_value.name = "HDMI-1"
        conn.display.xrandr_get_output_property.return_value = NS(value=b"synthetic EDID")
        with patch.object(desktop, "_session", side_effect=lambda: nullcontext(conn)):
            mapping = desktop.local_display_map()
            self.assertEqual(len(mapping), 1)
            self.assertEqual(next(iter(mapping.values())).x, -1920)
            conn.root.xrandr_get_monitors.return_value.monitors = [monitor, monitor]
            self.assertEqual(desktop.local_display_map(), {})
            conn.root.xrandr_get_monitors.return_value.monitors = [monitor]
            conn.display.xrandr_get_output_property.return_value = None
            self.assertEqual(desktop.local_display_map(), {})

    def test_lock_observation_expires_and_unknown_service_never_means_unlocked(self):
        with patch.object(desktop.time, "monotonic", return_value=100), \
                patch.object(desktop, "_lock_observed_at", 99.5), patch.object(desktop, "_lock_observation", False):
            self.assertTrue(desktop.local_lock_available())
        with patch.object(desktop.time, "monotonic", return_value=101), \
                patch.object(desktop, "_lock_observed_at", 99.5), patch.object(desktop, "_lock_observation", False):
            self.assertFalse(desktop.local_lock_available())
        with patch.object(desktop, "_lock_observation", None):
            self.assertFalse(desktop.local_lock_available())
