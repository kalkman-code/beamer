"""Portal event translation and native reference ownership through an inert libei seam."""
import unittest
from unittest.mock import Mock, call, patch

import libei


class LibeiTests(unittest.TestCase):
    def context(self, lib=None, sender=False):
        lib = lib or Mock()
        lib.ei_new_sender.return_value = lib.ei_new_receiver.return_value = 10
        lib.ei_setup_backend_fd.return_value = 0
        lib.ei_device_ref.side_effect = lambda pointer: pointer
        lib.ei_device_get_name.return_value = b"Portal keyboard"
        lib.ei_device_has_capability.side_effect = lambda pointer, cap: cap in (libei.CAP_KEYBOARD, libei.CAP_POINTER)
        with patch.object(libei, "_load", return_value=lib):
            context = libei.Context(12, sender)
        self.addCleanup(context.close)
        return context, lib

    def test_removed_device_stays_alive_until_consumer_has_read_removal(self):
        context, lib = self.context()
        lib.ei_get_event.side_effect = [1, 2, None, None]
        lib.ei_event_get_type.side_effect = [libei.EV_DEVICE_ADDED, libei.EV_DEVICE_REMOVED]
        lib.ei_event_get_device.return_value = 50
        added, removed = context.events()
        self.assertEqual((added[0], removed[0]), ("device_added", "device_removed"))
        self.assertIs(added[1], removed[1])
        self.assertEqual(removed[1].pointer, 50)
        self.assertTrue(added[1].has(libei.CAP_KEYBOARD))
        lib.ei_device_unref.assert_not_called()
        self.assertEqual(context.events(), [])
        self.assertIsNone(removed[1].pointer)
        lib.ei_device_unref.assert_called_once_with(50)
        self.assertEqual(lib.ei_event_unref.call_count, 2)

    def test_event_payloads_keep_motion_units_keys_and_modifier_groups(self):
        context, lib = self.context()
        lib.ei_event_get_device.return_value = 50
        lib.ei_event_pointer_get_dx.return_value = 1.5
        lib.ei_event_pointer_get_dy.return_value = -2.25
        lib.ei_event_keyboard_get_key.return_value = 30
        lib.ei_event_keyboard_get_key_is_press.return_value = 1
        for name, value in (("depressed", 1), ("latched", 2), ("locked", 4)):
            getattr(lib, "ei_event_keyboard_get_xkb_mods_" + name).return_value = value
        lib.ei_event_keyboard_get_xkb_group.return_value = 3
        for kind, expected in ((libei.EV_POINTER_MOTION, ("motion", 1.5, -2.25)),
                               (libei.EV_KEYBOARD_KEY, ("key", 30, True)),
                               (libei.EV_KEYBOARD_MODIFIERS, ("modifiers", 1, 2, 4, 3)),
                               (libei.EV_SCROLL_CANCEL, ("scroll_stop",)),
                               (libei.EV_DEVICE_PAUSED, ("device_paused",)),
                               (libei.EV_DEVICE_RESUMED, ("device_resumed",))):
            lib.ei_event_get_type.return_value = kind
            item = context._read(1)
            self.assertEqual((item[0], *item[2:]), expected)

    def test_connect_disconnect_and_seat_binding_do_not_create_devices(self):
        context, lib = self.context()
        for kind, expected in ((libei.EV_CONNECT, ("connect",)), (libei.EV_DISCONNECT, ("disconnect",)),
                               (libei.EV_SEAT_REMOVED, None)):
            lib.ei_event_get_type.return_value = kind
            self.assertEqual(context._read(1), expected)
        lib.ei_event_get_type.return_value = libei.EV_SEAT_ADDED
        lib.ei_event_get_seat.return_value = 99
        lib.ei_seat_has_capability.side_effect = lambda seat, cap: cap == libei.CAP_KEYBOARD
        self.assertEqual(context._read(1), ("seat",))
        args = lib.ei_seat_bind_capabilities.call_args.args
        self.assertEqual([value.value for value in args], [99, libei.CAP_KEYBOARD, None])
        self.assertEqual(context._devices, {})

    def test_keymap_uses_pread_without_changing_portal_descriptor_offset(self):
        context, lib = self.context()
        device = context._device(50)
        lib.ei_device_keyboard_get_keymap.return_value = 60
        lib.ei_keymap_get_type.return_value = libei.KEYMAP_XKB
        lib.ei_keymap_get_size.return_value = 8
        lib.ei_keymap_get_fd.return_value = 7
        with patch.object(libei.os, "pread", return_value=b"keymap\0\0", create=True) as read:
            self.assertEqual(device.keymap(), "keymap")
        read.assert_called_once_with(7, 8, 0)
        lib.ei_keymap_get_fd.return_value = -1
        self.assertIsNone(device.keymap())
        lib.ei_keymap_get_type.return_value = 99
        self.assertIsNone(device.keymap())

    def test_regions_retain_compositor_scale_and_signed_position(self):
        context, lib = self.context()
        lib.ei_device_get_region.side_effect = [60, None]
        for name, value in (("x", -1920), ("y", 10), ("width", 1920), ("height", 1080), ("physical_scale", 1.5)):
            getattr(lib, "ei_region_get_" + name).return_value = value
        self.assertEqual(context._device(50).regions(), [(-1920, 10, 1920, 1080, 1.5)])

    def test_closed_devices_cannot_send_more_input(self):
        context, lib = self.context(sender=True)
        device = context._device(50)
        context.key(device, 30, True)
        context.motion(device, 1.5, -2)
        lib.ei_device_keyboard_key.assert_called_once_with(50, 30, True)
        lib.ei_device_pointer_motion.assert_called_once_with(50, 1.5, -2)
        device.close()
        for method, args in (("start", (1,)), ("stop", ()), ("frame", ()), ("motion", (1, 2)),
                             ("absolute", (1, 2)), ("button", (272, True)), ("scroll", (1, 2)),
                             ("scroll_discrete", (120, 0)), ("scroll_stop", ()), ("key", (30, False))):
            getattr(context, method)(device, *args)
        lib.ei_device_keyboard_key.assert_called_once()
        lib.ei_device_pointer_motion.assert_called_once()
        context.close()
        context.close()
        lib.ei_disconnect.assert_called_once_with(10)
        lib.ei_unref.assert_called_once_with(10)

    def test_close_without_ei_disconnect_still_releases_the_context(self):
        # libei 1.2 (Ubuntu 24.04, the Zorin 18 base) has no ei_disconnect; it arrived in 1.4.
        lib = Mock()
        del lib.ei_disconnect
        context, lib = self.context(lib)
        context._device(50)
        context.close()
        lib.ei_device_unref.assert_called_once_with(50)
        lib.ei_unref.assert_called_once_with(10)
        # On 1.2 that ei_unref destroys the context, so every device must be let go first.
        calls = lib.mock_calls
        self.assertLess(calls.index(call.ei_device_unref(50)), calls.index(call.ei_unref(10)))

    def test_backend_refusal_releases_context(self):
        lib = Mock()
        lib.ei_new_sender.return_value = 10
        lib.ei_setup_backend_fd.return_value = -13
        with patch.object(libei, "_load", return_value=lib), self.assertRaises(OSError) as raised:
            libei.Context(12, True)
        self.assertEqual(raised.exception.errno, 13)
        lib.ei_unref.assert_called_once_with(10)
