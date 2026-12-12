"""Layer-shell helper readiness and monitor matching with inert GTK widgets."""
import contextlib
import io
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import identify_layer_shell as identify


class LayerShellPolicyTests(unittest.TestCase):
    def run_helper(self, *, geometry=(0, 0, 1920, 1080), focus=False, initialised=True, supported=True):
        gtk, layer, gdk, glib, pango, pangocairo, cairo, gi = [Mock() for _ in range(8)]
        monitor = NS(get_geometry=lambda: NS(x=0, y=0, width=1920, height=1080))
        display = NS(get_n_monitors=lambda: 1, get_monitor=lambda index: monitor)
        gdk.Display.get_default.return_value = display
        gtk.init_check.return_value = (initialised, [])
        layer.is_supported.return_value = supported
        window = Mock()
        window.get_allocated_width.return_value = 208
        window.has_toplevel_focus.return_value = focus
        window.is_active.return_value = window.has_focus.return_value = False
        gtk.Window.return_value = window
        callbacks = {}
        window.connect.side_effect = lambda event, callback, *args: callbacks.update({event: (callback, args)})
        layout = pangocairo.create_layout.return_value
        layout.get_pixel_extents.return_value = (None, NS(width=100, height=112, x=0, y=0))
        pango.SCALE = 1024
        gtk.main.side_effect = lambda: callbacks["draw"][0](window, Mock(), *callbacks["draw"][1])
        modules = {"cairo": cairo, "gi": gi,
                   "gi.repository": NS(Gdk=gdk, GLib=glib, Gtk=gtk, GtkLayerShell=layer, Pango=pango, PangoCairo=pangocairo)}
        argv = ["identify_layer_shell", json.dumps([{"geometry": list(geometry), "number": 2}]),
                json.dumps({"panel": "#111111", "edge": "#222222", "ink": "#FFFFFF"}), "Test Sans"]
        output, error = io.StringIO(), io.StringIO()
        with patch.dict("sys.modules", modules), patch.object(identify.sys, "argv", argv), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            result = identify.run()
        return result, output.getvalue(), error.getvalue(), gtk, layer, glib, window

    def test_ready_is_emitted_only_after_draw_with_no_focus_and_cleanup_follows(self):
        code, output, error, gtk, layer, glib, window = self.run_helper()
        self.assertEqual(code, 0)
        self.assertIn("ready\n", output)
        self.assertIn('"focus_window": false', output)
        self.assertEqual(error, "")
        window.set_accept_focus.assert_called_once_with(False)
        window.set_focus_on_map.assert_called_once_with(False)
        layer.set_exclusive_zone.assert_called_once_with(window, -1)
        self.assertEqual(glib.timeout_add.call_args.args[0], 3000)
        window.destroy.assert_called_once()

    def test_unexpected_focus_quits_without_announcing_ready(self):
        code, output, _, gtk, _, glib, _ = self.run_helper(focus=True)
        self.assertEqual(code, 0)
        self.assertNotIn("ready\n", output)
        gtk.main_quit.assert_called_once()
        glib.timeout_add.assert_not_called()

    def test_missing_display_protocol_or_monitor_fails_before_showing_widgets(self):
        for options, message in (({"initialised": False}, "could not open"),
                                 ({"supported": False}, "does not offer"),
                                 ({"geometry": (1920, 0, 1920, 1080)}, "geometry mismatch")):
            with self.subTest(options=options):
                code, output, error, gtk, _, _, window = self.run_helper(**options)
                self.assertEqual(code, 1)
                self.assertIn(message, error)
                self.assertEqual(output, "")
                window.show_all.assert_not_called()
                gtk.main.assert_not_called()
