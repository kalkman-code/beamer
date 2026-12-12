"""Raw digitizer reports and recognition with no hook, window or physical input."""

import ctypes
from pathlib import Path
import struct
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1])]

import precision_touchpad as pt
import capture_win
from core import protocol
from core.tests import test_linux_accents as accents


class RawApi:
    def __init__(self, packet):
        self.packet = packet
        self.registered = []

    def GetRawInputData(self, handle, command, output, size, header_size):
        ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents.value = len(self.packet)
        if output is not None:
            ctypes.memmove(output, self.packet, len(self.packet))
        return len(self.packet) if output is not None else 0

    def GetRawInputDeviceInfoW(self, device, command, output, size):
        ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents.value = 1
        if output is not None:
            ctypes.memmove(output, b'x', 1)
        return 1

    def RegisterRawInputDevices(self, device, count, size):
        value = ctypes.cast(device, ctypes.POINTER(pt.RAWINPUTDEVICE)).contents
        self.registered.append((value.usUsagePage, value.usUsage, value.dwFlags, value.hwndTarget))
        return 1


class HidApi:
    def HidP_GetCaps(self, data, output):
        caps = ctypes.cast(output, ctypes.POINTER(pt.HIDP_CAPS)).contents
        caps.UsagePage, caps.Usage, caps.NumberInputValueCaps = 0x0D, 0x05, 6
        return pt.HID_SUCCESS

    def HidP_GetValueCaps(self, kind, output, length, data):
        for index, (collection, page, usage) in enumerate((collection, page, usage)
                for collection in (1, 2) for page, usage in ((1, 0x30), (1, 0x31), (0x0D, 0x51))):
            value = output[index]
            value.UsagePage, value.LinkCollection, value.Usages[0] = page, collection, usage
            value.LogicalMax, value.PhysicalMax, value.Units, value.UnitsExp = 1000, 25400, 0x11, 12
        return pt.HID_SUCCESS

    def HidP_GetUsageValue(self, kind, page, collection, usage, output, data, report, size):
        frame = list(report)
        if collection == 0:
            value = frame[0] if usage == 0x54 else frame[1]
        else:
            offset = 2 + (collection - 1) * 5
            value = frame[offset + {(0x0D, 0x51): 0, (1, 0x30): 1, (1, 0x31): 2}[(page, usage)]]
        ctypes.cast(output, ctypes.POINTER(ctypes.c_uint32)).contents.value = value
        return pt.HID_SUCCESS

    def HidP_GetUsages(self, kind, page, collection, usages, length, data, report, size):
        offset = 2 + (collection - 1) * 5
        values = ([0x42] if report[offset + 3] else []) + ([0x47] if report[offset + 4] else [])
        for index, value in enumerate(values):
            usages[index] = value
        ctypes.cast(length, ctypes.POINTER(ctypes.c_uint32)).contents.value = len(values)
        return pt.HID_SUCCESS


def raw_packet(report):
    header = pt.RAWINPUTHEADER()
    header.dwType, header.hDevice = 2, 17
    payload = struct.pack('<II', len(report), 1) + bytes(report)
    header.dwSize = ctypes.sizeof(header) + len(payload)
    return bytes(header) + payload


def contact(ident, x, y, *, down=True, confident=True):
    return pt.Contact(ident, x, y, down, confident)


class PrecisionTouchpadTests(unittest.TestCase):
    def test_injected_api_keeps_its_python_calling_contract_on_windows(self):
        api = RawApi(raw_packet([0] * 12))
        with mock.patch.object(pt.sys, 'platform', 'win32'):
            native = pt.NativeTouchpad(api, HidApi())
        native.register(42)
        self.assertEqual(api.registered[-1], (0x0D, 0x05, 0x00000100, 42))
    def test_native_binding_reads_uint_failure_as_0xffffffff(self):
        # GetRawInputData and GetRawInputDeviceInfoW return UINT and fail with (UINT)-1.
        # Without a UINT restype ctypes hands back -1, so `== 0xFFFFFFFF` never matches.
        libraries = {}
        def windll(name, use_last_error=False):
            return libraries.setdefault(name, mock.MagicMock(name=name))
        with mock.patch.object(pt.sys, 'platform', 'win32'), mock.patch.object(pt.c, 'WinDLL', windll, create=True):
            native = pt.NativeTouchpad()
        for name in ('GetRawInputData', 'GetRawInputDeviceInfoW'):
            restype = getattr(native.user32, name).restype
            self.assertIs(restype, ctypes.c_uint32, name)
            failure = ctypes.CFUNCTYPE(restype)(lambda: 0xFFFFFFFF)()
            self.assertEqual(failure, 0xFFFFFFFF, name)

    def test_descriptor_read_failure_is_reported_before_hid_parsing(self):
        class FailingRead(RawApi):
            def GetRawInputDeviceInfoW(self, device, command, output, size):
                ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents.value = 1
                return 0xFFFFFFFF if output is not None else 0
        hid = mock.MagicMock()
        native = pt.NativeTouchpad(FailingRead(raw_packet([0] * 12)), hid)
        with self.assertRaisesRegex(ValueError, 'Could not read touchpad descriptor'):
            native._descriptor(7)
        hid.HidP_GetCaps.assert_not_called()

    def test_native_source_classifier_is_positive_only_for_identified_touchpad(self):
        class MessageApi(RawApi):
            device = 0
            success = True
            def GetCurrentInputMessageSource(self, output):
                source = ctypes.cast(output, ctypes.POINTER(pt.INPUT_MESSAGE_SOURCE)).contents
                source.deviceType, source.originId = self.device, 1
                return self.success
        api = MessageApi(b'')
        native = pt.NativeTouchpad(api, HidApi())
        for device in (0, 1, 2, 4, 8):
            api.device = device
            self.assertFalse(native.promoted(0x20A, 0, 0, 0))
        api.device = 0x10
        self.assertTrue(native.promoted(0x20A, 0, 0, 0))
        self.assertFalse(native.promoted(0x200, 0, 0, 0))
        api.success = False
        self.assertFalse(native.promoted(0x20A, 0, 0, 0))

    def test_native_descriptor_registration_and_report_contacts(self):
        api = RawApi(raw_packet([2, 1, 1, 20, 30, 1, 1, 2, 40, 30, 1, 1]))
        native = pt.NativeTouchpad(api, HidApi())
        native.register(123)
        self.assertEqual(api.registered, [(0x0D, 0x05, 0x100, 123)])
        frames = native.read(9)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][0], 17)
        self.assertEqual([contact.ident for contact in frames[0][1]], [1, 2])
        self.assertAlmostEqual(frames[0][1][0].x, 1.92)
        self.assertAlmostEqual(frames[0][1][0].y, 2.88)

    def test_non_touchpad_descriptor_is_ignored(self):
        class Other(HidApi):
            def HidP_GetCaps(self, data, output):
                result = super().HidP_GetCaps(data, output)
                ctypes.cast(output, ctypes.POINTER(pt.HIDP_CAPS)).contents.UsagePage = 1
                return result
        native = pt.NativeTouchpad(RawApi(raw_packet([0] * 12)), Other())
        self.assertEqual(native.read(9), [])

    def test_raw_window_message_reaches_opt_in_source_and_still_cleans_up(self):
        source = mock.Mock()
        hooks = capture_win.Hooks(None, None, lambda *_: None, touchpad=source)
        api = SimpleNamespace(DefWindowProcW=mock.Mock(return_value=5))
        with mock.patch.object(capture_win, 'user32', api), mock.patch.object(capture_win, '_raw_mouse_motion', return_value=None):
            self.assertEqual(hooks._window_proc(10, capture_win.WM_INPUT, 1, 20), 5)
        source.read.assert_called_once_with(20)
        api.DefWindowProcW.assert_called_once_with(10, capture_win.WM_INPUT, 1, 20)

    def test_touchpad_failure_does_not_block_raw_mouse_movement(self):
        source = mock.Mock()
        source.read.side_effect = RuntimeError('synthetic parser failure')
        motion = mock.Mock()
        hooks = capture_win.Hooks(None, None, motion, touchpad=source)
        api = SimpleNamespace(DefWindowProcW=mock.Mock(return_value=5))
        with mock.patch.object(capture_win, 'user32', api), \
                mock.patch.object(capture_win, '_raw_mouse_motion', return_value=(3, 4)), \
                mock.patch.object(capture_win.LOGGER, 'exception'):
            hooks._window_proc(10, capture_win.WM_INPUT, 1, 20)
        motion.assert_called_once_with(3, 4)

    def test_native_hid_frames_reach_negotiated_real_sender_as_pixel_phases(self):
        sender = accents.AccentTests.link_sender()
        cap = {protocol.SCROLL_PHASES_CAPABILITY}
        sender._identity = lambda: {'caps': cap}
        sender.links.caps = lambda peer: cap
        api = RawApi(raw_packet([2, 1, 1, 20, 30, 1, 1, 2, 40, 30, 1, 1]))
        clock = [0.]
        source = pt.TouchpadSource(pt.NativeTouchpad(api, HidApi()),
            lambda event: sender.on_scroll(event.dy, event.dx, phase=event.phase, momentum=event.momentum),
            qualified=True, promoted=lambda *_: True, allowed=sender.scroll_phases_ready, clock=lambda: clock[0])
        source.read(8)
        api.packet = raw_packet([2, 2, 1, 40, 60, 1, 1, 2, 60, 60, 1, 1])
        clock[0] = .02
        source.read(8)
        messages = accents.AccentTests.messages(sender)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['mode'], 'pixel')
        self.assertEqual(messages[0]['phase'], 1)
        self.assertAlmostEqual(messages[0]['dy'], -2.88)
        self.assertAlmostEqual(messages[0]['dx'], -1.92)
        sender.links.caps = lambda peer: ()
        self.assertFalse(sender.on_scroll(1, 2, phase=2))

    def test_native_packet_extracts_each_hid_report_with_bounds(self):
        header = pt.RAWINPUTHEADER()
        header.dwType, header.hDevice = 2, 17
        payload = struct.pack('<II', 3, 2) + b'abcdef'
        header.dwSize = ctypes.sizeof(header) + len(payload)
        self.assertEqual(pt.hid_reports(bytes(header) + payload), (17, [b'abc', b'def']))
        for payload in (b'', struct.pack('<II', 0, 1), struct.pack('<II', 3, 65), struct.pack('<II', 20, 1) + b'a'):
            header.dwSize = ctypes.sizeof(header) + len(payload)
            self.assertIsNone(pt.hid_reports(bytes(header) + payload))

    def test_hybrid_reports_form_one_complete_contact_frame(self):
        frames = pt.ContactFrames()
        self.assertIsNone(frames.add(10, 2, [contact(1, 20, 30)]))
        self.assertEqual(frames.add(10, 0, [contact(2, 40, 50)]),
                         [contact(1, 20, 30), contact(2, 40, 50)])
        self.assertEqual(frames.add(11, 0, []), [])
        self.assertIsNone(frames.add(12, 2, [contact(1, 22, 30)]))
        self.assertIsNone(frames.add(13, 2, [contact(1, 25, 30)]))
        self.assertEqual(frames.add(13, 0, [contact(2, 45, 50)]),
                         [contact(1, 25, 30), contact(2, 45, 50)])

    def test_invalid_or_duplicate_contact_frames_do_not_emit(self):
        frames = pt.ContactFrames()
        self.assertIsNone(frames.add(1, 200, []))
        self.assertIsNone(frames.add(2, 2, [contact(1, 2, 3), contact(1, 4, 5)]))

    def test_two_fingers_emit_fractional_pixels_and_phases_in_both_axes(self):
        recogniser = pt.ScrollRecognizer()
        self.assertEqual(recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0), [])
        events = recogniser.feed([contact(1, 1.25, 2.5), contact(2, 11.25, 2.5)], .02)
        self.assertEqual(events, [pt.Scroll(-2.5, 1.25, 1, 0)])
        self.assertEqual(recogniser.feed([contact(1, 1.5, 3), contact(2, 11.5, 3)], .04),
                         [pt.Scroll(-.5, .25, 2, 0)])
        self.assertEqual(recogniser.feed([], .2), [pt.Scroll(0, 0, 4, 0)])

    def test_reverse_setting_changes_axes_and_pan_disabled_emits_nothing(self):
        recogniser = pt.ScrollRecognizer(reverse=True)
        recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0)
        self.assertEqual(recogniser.feed([contact(1, 2, 3), contact(2, 12, 3)], .02),
                         [pt.Scroll(3, -2, 1, 0)])
        disabled = pt.ScrollRecognizer(enabled=False)
        self.assertEqual(disabled.feed([contact(1, 0, 0), contact(2, 10, 0)], 0), [])
        self.assertEqual(disabled.feed([contact(1, 2, 3), contact(2, 12, 3)], .02), [])

    def test_palm_third_finger_and_discontinuity_cancel_without_jump(self):
        for ending in ([contact(1, 3, 3, confident=False), contact(2, 13, 3)],
                       [contact(1, 3, 3), contact(2, 13, 3), contact(3, 25, 3)],
                       [contact(1, 500, 500), contact(2, 510, 500)]):
            recogniser = pt.ScrollRecognizer()
            recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0)
            recogniser.feed([contact(1, 2, 3), contact(2, 12, 3)], .02)
            self.assertEqual(recogniser.feed(ending, .04), [pt.Scroll(0, 0, 8, 0)])

    def test_optional_recogniser_inertia_is_bounded_and_cancels_on_contact(self):
        recogniser = pt.ScrollRecognizer(inertia=True)
        recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0)
        recogniser.feed([contact(1, 0, 4), contact(2, 10, 4)], .02)
        self.assertEqual(recogniser.feed([], .03), [pt.Scroll(0, 0, 4, 0)])
        events = []
        for step in range(1, 100):
            events.extend(recogniser.tick(.03 + step * .016))
        self.assertEqual(events[0].momentum, 1)
        self.assertEqual(events[-1], pt.Scroll(0, 0, 0, 3))
        self.assertLess(sum(abs(event.dy) for event in events), 100)
        self.assertEqual(recogniser.tick(100), [])

    def test_one_new_finger_stops_inertia_and_silent_contacts_expire(self):
        recogniser = pt.ScrollRecognizer(inertia=True)
        recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0)
        recogniser.feed([contact(1, 0, 4), contact(2, 10, 4)], .02)
        recogniser.feed([], .03)
        self.assertEqual(recogniser.tick(.04)[0].momentum, 1)
        self.assertEqual(recogniser.feed([contact(1, 0, 4)], .05), [pt.Scroll(0, 0, 0, 3)])
        self.assertEqual(recogniser.tick(.06), [])
        recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], .1)
        recogniser.feed([contact(1, 0, 4), contact(2, 10, 4)], .12)
        self.assertEqual(recogniser.tick(.5), [pt.Scroll(0, 0, 8, 0)])

    def test_parallel_report_unused_slots_do_not_become_extra_contacts(self):
        frames = pt.ContactFrames()
        self.assertEqual(frames.add(1, 2, [contact(1, 2, 3), contact(2, 4, 5),
                                              contact(0, 0, 0, down=False)]),
                         [contact(1, 2, 3), contact(2, 4, 5)])

    def test_unknown_wheel_origin_never_suppresses_or_transmits(self):
        emitted = []
        source = pt.TouchpadSource(None, emitted.append, qualified=False)
        source.deliver(1, [contact(1, 0, 0), contact(2, 10, 0)], 0)
        source.deliver(1, [contact(1, 2, 3), contact(2, 12, 3)], .02)
        self.assertEqual(emitted, [])
        self.assertFalse(source.consume_wheel(0x20A, 0, 0, 120 << 16))

    def test_positive_promotion_classifier_preserves_other_wheels(self):
        emitted = []
        source = pt.TouchpadSource(None, emitted.append, qualified=True, promoted=lambda *args: args[-1] == 99)
        source.deliver(1, [contact(1, 0, 0), contact(2, 10, 0)], 0)
        source.deliver(1, [contact(1, 2, 3), contact(2, 12, 3)], .02)
        self.assertEqual(emitted, [pt.Scroll(-3, 2, 1, 0)])
        self.assertTrue(source.consume_wheel(0x20A, 0, 0, 99))
        self.assertFalse(source.consume_wheel(0x20A, 0, 0, 100))

    def test_identified_promotion_retains_fallback_without_supported_raw_scroll(self):
        class Unsupported(HidApi):
            def HidP_GetCaps(self, data, output):
                result = super().HidP_GetCaps(data, output)
                ctypes.cast(output, ctypes.POINTER(pt.HIDP_CAPS)).contents.UsagePage = 1
                return result
        native = pt.NativeTouchpad(RawApi(raw_packet([0] * 12)), Unsupported())
        source = pt.TouchpadSource(native, lambda event: True, qualified=True, promoted=lambda *_: True)
        source.read(8)
        self.assertFalse(source.consume_wheel(0x20A, 0, 0, 0))

    def test_raw_failure_restores_wheel_fallback_after_successful_recognition(self):
        api = RawApi(raw_packet([2, 1, 1, 20, 30, 1, 1, 2, 40, 30, 1, 1]))
        native = pt.NativeTouchpad(api, HidApi())
        source = pt.TouchpadSource(native, lambda event: True, qualified=True, promoted=lambda *_: True)
        source.read(8)
        api.packet = raw_packet([2, 2, 1, 40, 60, 1, 1, 2, 60, 60, 1, 1])
        source.read(8)
        self.assertTrue(source.consume_wheel(0x20A, 0, 0, 0))
        native.hid.HidP_GetUsageValue = lambda *_: 0xC011000A
        source.read(8)
        self.assertFalse(source.consume_wheel(0x20A, 0, 0, 0))

    def test_two_fingers_to_one_finger_never_starts_inertia(self):
        recogniser = pt.ScrollRecognizer(inertia=True)
        recogniser.feed([contact(1, 0, 0), contact(2, 10, 0)], 0)
        recogniser.feed([contact(1, 0, 4), contact(2, 10, 4)], .02)
        self.assertEqual(recogniser.feed([contact(1, 0, 4)], .03), [pt.Scroll(0, 0, 4, 0)])
        self.assertEqual(recogniser.tick(.04), [])


if __name__ == '__main__':
    unittest.main()
