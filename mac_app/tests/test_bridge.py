"""The Mac controller's event tap, its pointer and its local effects, with the links faked. The
wire itself is core/tests/test_link.py's; where input goes, and the clipboard, are also
test_mac_links.py's. The names re-exported from bridge_fakes below are still imported from here by
the test modules that have not moved to bridge_fakes."""

import errno
import gc
import logging
import os
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
import weakref
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import config
import media_keys
import mobile_page
import pages
import settings_ledger
from core import desk_zones, phone_zone, protocol, receiver
from core import settings_sync, media_key_policy
from core.tests import pngs, waiting
from bridge import (
    CONNECT_TIMEOUT_SECONDS,
    CROSSING_RETRY_SECONDS,
    KVMController,
    KeyResult,
    QuartzEventTranslator,
)
from bridge_fakes import (  # noqa: F401  (re-exported)
    FAKE_PNG,
    PAIRED_TOKEN,
    FakeClipboard,
    FakeClock,
    FakeGestureEvent,
    FakeQuartz,
    crossing_config,
    make_config,
    quiet_logger,
    redirect_to,
    settle,
    stop_controller,
)
from fake_link import OTHER_ID, PEER_ID, FakeLink, bring_up
from gestures import CHORD, DOCK_CONTROL_TYPE, GESTURE_TYPE, MAGNIFY_TYPE, SWIPE_TYPE
from input_injector_mac import INJECTED_MARK
from wake import WakingController


class AppTimerTests(unittest.TestCase):
    def test_native_timer_dispatches_and_can_stop_and_restart(self):
        import app_timer
        import Foundation

        received = []
        timer = app_timer.AppTimer(received.append, 0.01)
        self.addCleanup(timer.stop)
        loop = Foundation.NSRunLoop.currentRunLoop()
        for _ in range(2):
            count = len(received)
            timer.start()
            waiting.until(lambda: loop.runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.01))
                          or len(received) > count, "the timer never fired")
            self.assertGreater(len(received), count)
            self.assertIs(received[-1], timer)
            timer.stop()
            count = len(received)
            loop.runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.03))
            self.assertEqual(len(received), count)

    def test_bound_and_function_callbacks_do_not_inspect_the_app(self):
        import app_timer
        import rumps

        received = []
        class Target:
            def tick(self, timer):
                received.append(timer)

        class App:
            def __dir__(self):
                raise AssertionError("timer inspected every application member")

        with mock.patch.object(rumps.App, '*app_instance', App(), create=True):
            for callback in (Target().tick, received.append):
                timer = app_timer.AppTimer(callback, 1)
                timer.callback_(None)
                self.assertIs(received[-1:] and received[-1], timer)

    def test_callback_exception_is_reported_and_later_ticks_still_run(self):
        import app_timer

        callback = mock.Mock(side_effect=[RuntimeError('synthetic timer failure'), None])
        timer = app_timer.AppTimer(callback, 1)
        with self.assertLogs('Beamer', level='ERROR') as logged:
            timer.callback_(None)
        self.assertIn('synthetic timer failure', '\n'.join(logged.output))
        timer.callback_(None)
        self.assertEqual(callback.call_count, 2)


class DesktopSettingsNavigationTests(unittest.TestCase):
    def test_settings_navigation_includes_the_design_page(self):
        self.assertEqual(
            tuple(page[0] for page in pages.PAGES),
            ("overview", "crossing", "features", "design", "transfers", "audio", "computers", "readiness", "app"),
        )

    def test_capability_registers_cover_the_five_ledger_pages(self):
        self.assertEqual(tuple(settings_ledger.CAPABILITIES),
                         ("features", "crossing", "mobile", "transfers", "app"))
        expected = {"features": 13, "crossing": 14, "mobile": 3, "transfers": 4,
                    "app": 4}
        self.assertEqual({page: len(rows) for page, rows in settings_ledger.CAPABILITIES.items()}, expected)

    def test_return_home_and_mouse_shortcut_states_read_their_own_controls(self):
        ledger = object.__new__(settings_ledger.CapabilityLedger)
        ledger.page = "crossing"
        ledger.window = mock.Mock()
        ledger.window.input_mode_select.choices = (("both", "Keyboard and mouse"),)
        ledger.window.settings_store.current.return_value = {
            "crossing": {"resistance_px": 120},
            "crossing_own": {"shake": False},
            "crossing_desk": {"on": {"value": False}},
            "mouse_back_home": True,
            "mouse_forward_cycle": False,
        }
        ledger.window._selected_ways.return_value = {"methods": ["edge"]}
        self.assertEqual(ledger._state("crossing"), "On · Edge")
        self.assertEqual(ledger._state("return-home"), "Off")
        state = ledger._state("mouse-shortcuts")
        self.assertIn("Back button on", state)
        self.assertIn("forward button off", state)

    def test_shortcut_only_visibility_is_derived_from_shared_ways(self):
        settings = {
            "machine_id": "local",
            "peers": [{"id": "remote", "port": 24820, "in_use": True}],
            "crossing_desk": {
                "on": {"value": True}, "active": {"value": "desk"},
                "profiles": {"desk": {"mode": {"value": "shortcut"}, "rows": {}}},
            },
        }
        self.assertTrue(pages.shortcut_only(settings))
        self.assertTrue(pages.crossing_mode_visible(settings))
        settings["crossing_desk"]["profiles"]["desk"]["mode"]["value"] = "edges"
        self.assertFalse(pages.shortcut_only(settings))
        settings["peers"].clear()
        self.assertFalse(pages.shortcut_only(settings))

    def test_shortcut_mode_design_edits_use_the_shared_target(self):
        crossing_target = ("remote", "edge:right")
        self.assertEqual(pages.design_target_for_mode("shortcut", crossing_target), (None, None))
        self.assertEqual(pages.design_target_for_mode("edges", crossing_target), crossing_target)
        self.assertEqual(pages.design_target_for_mode("switch", crossing_target), (None, None))
        self.assertEqual(pages.design_target_for_mode("shake", crossing_target), (None, None))
        settings = {"machine_id": "local", "peers": [{"id": "remote", "port": 24820}],
                    "crossing_desk": {"on": {"value": False}}}
        self.assertFalse(pages.crossing_mode_visible(settings))
        settings["crossing_desk"]["on"]["value"] = True
        self.assertTrue(pages.crossing_mode_visible(settings))

    def test_local_wrap_keeps_other_zones_and_removes_only_wrap_jobs(self):
        document = desk_zones.paint(desk_zones.empty(), "local", "0",
            [{"side": "left", "span": [0.2, 0.8]}],
            {"kind": "desktop", "number": 2}, zone_id="desktop-zone")
        wrapped = pages.local_wrap_document(document, "local", "0", "horizontal", True,
                                            zone_id="wrap")
        self.assertEqual(len(wrapped["zones"]), 4)
        self.assertTrue(any(zone["id"] == "desktop-zone" for zone in wrapped["zones"]))
        restored = pages.local_wrap_document(wrapped, "local", "0", "horizontal", False,
                                             zone_id="unused")
        self.assertEqual(restored["zones"], document["zones"])

    def test_painted_zone_preserves_jobs_and_cuts_the_notch(self):
        document = desk_zones.paint(desk_zones.empty(), "local", "0",
            [{"side": "left", "span": [0.2, 0.4]}], {"kind": "wrap"}, zone_id="wrap")
        painted = pages.paint_zone_document(document, "local", "0",
            [{"side": "top", "span": [0.0, 1.0]}], {"kind": "cross", "target": "peer"},
            zone_id="cross", notch_span=[0.45, 0.55], display_width_px=1000)
        self.assertEqual(painted["zones"][0]["job"], {"kind": "wrap"})
        self.assertEqual(painted["zones"][1]["job"], {"kind": "cross", "target": "peer"})
        self.assertEqual(painted["zones"][1]["path"], [
            {"side": "top", "span": [0.0, 0.446]},
            {"side": "top", "span": [0.554, 1.0]}])

    def test_notch_marker_is_stored_separately_from_painted_zones(self):
        document = desk_zones.paint(desk_zones.empty(), "local", "0",
            [{"side": "top", "span": [0.1, 0.4]}], {"kind": "wrap"}, zone_id="wrap")
        updated = pages.notch_zone_document(document, "local", "0",
                                                 {"kind": "cross", "target": "peer"})
        self.assertEqual(updated["zones"], document["zones"])
        self.assertEqual(updated["notches"], [{"computer": "local", "display": "0",
                                               "job": {"kind": "cross", "target": "peer"}}])

    def test_shortcut_zone_summary_accepts_hold_jobs(self):
        jobs = pages.local_zone_job_kinds({"zones": [
            {"computer": "local", "display": "0", "path": [], "job": None},
            {"computer": "local", "display": "0", "path": [], "job": {"kind": "wrap"}},
            {"computer": "other", "display": "0", "path": [], "job": {"kind": "next"}},
        ]}, "local")
        self.assertEqual(jobs, {None, "wrap"})

    def test_notch_display_selection_is_saved_before_refresh(self):
        import kvm_bridge_app

        window = kvm_bridge_app.ControlWindow.__new__(kvm_bridge_app.ControlWindow)
        window._refresh_zone_editor = mock.Mock()
        window._zone_notch_display_changed("1")
        self.assertEqual(window._zone_display_id, "1")
        window._refresh_zone_editor.assert_called_once_with()

    def test_local_wrap_display_selection_is_saved_before_refresh(self):
        import kvm_bridge_app

        window = kvm_bridge_app.ControlWindow.__new__(kvm_bridge_app.ControlWindow)
        window._show_local_wrap = mock.Mock()
        window._local_wrap_display_changed("1")
        self.assertEqual(window._local_wrap_display_id, "1")
        window._show_local_wrap.assert_called_once_with()

    def test_phone_zone_selector_uses_shared_size_geometry(self):
        choices = mobile_page.phone_zone_size_choices()
        self.assertEqual(tuple(key for key, _label in choices), tuple(mobile_page.PHONE_ZONE_SIZES))
        for key, (width, height) in mobile_page.PHONE_ZONE_SIZES.items():
            label = dict(choices)[key]
            self.assertEqual(label, mobile_page.PHONE_ZONE_SIZE_NAMES[key])
            self.assertNotIn(f"{width} × {height}", label)


def make_controller(clock, cfg=None, *, cleanup=None, **overrides):
    """A controller whose links are FakeLinks and whose clipboard is not the pasteboard."""
    options = dict(
        logger=quiet_logger(), quartz=FakeQuartz, clock=clock, clipboard=FakeClipboard(),
        link_factory=FakeLink, desktop_bounds=lambda: (0, 0, 1920, 1080),
    )
    options.update(overrides)
    controller = KVMController(cfg or make_config(PAIRED_TOKEN), **options)
    if cleanup is not None:
        cleanup(stop_controller, controller)
    return controller


def drain(controller):
    messages = []
    while not controller.outbound.empty():
        messages.append(controller.outbound.get_nowait())
    return messages



class EventTapReturnTests(unittest.TestCase):
    def test_retry_keeps_failure_reason_and_cannot_reuse_a_stopped_tap(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        controller.event_tap = object()
        self.assertTrue(controller.input_ready)

        with mock.patch.object(controller, '_event_tap_worker', side_effect=RuntimeError('Tap stopped')):
            controller._input_thread_entry()

        self.assertFalse(controller.input_ready)
        with mock.patch('bridge.threading.Thread') as thread:
            self.assertTrue(controller.start_input_capture())
            self.assertIsNone(controller.event_tap)
            self.assertFalse(controller.input_ready)
            self.assertEqual(controller.input_error, 'Tap stopped')
            self.assertEqual(thread.call_count, 2)

    def test_failed_attempt_with_previous_grants_does_not_restore_its_reason(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)

        def fail_after_permission_change():
            controller.capture_permissions_changed()
            raise RuntimeError("Stale permission context")

        with mock.patch.object(controller, '_event_tap_worker', side_effect=fail_after_permission_change):
            controller._input_thread_entry()

        self.assertEqual(controller.input_capture_state(), (False, None))

    def test_runtime_failure_after_grant_change_reports_its_current_reason(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        controller.event_tap = object()
        controller.capture_permissions_changed()

        with mock.patch.object(controller, '_event_tap_worker', side_effect=RuntimeError('Live tap stopped')):
            controller._input_thread_entry()

        self.assertEqual(controller.input_capture_state(), (False, 'Live tap stopped'))

    def test_annotated_tap_does_not_keep_each_event_alive(self):
        class Event:
            pass

        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        leaked_results = []
        events = []
        for _ in range(1000):
            event = Event()
            events.append(weakref.ref(event))
            leaked_results.append(controller._drag19_annotated_callback_ref(None, 5, event, None))
        del event
        gc.collect()
        self.assertEqual(sum(ref() is not None for ref in events), 1)
        self.assertTrue(all(result is leaked_results[0] for result in leaked_results))

    def test_trampoline_retention_does_not_keep_each_event_alive(self):
        class Event:
            pass

        leaked_results = []
        events = []
        with mock.patch.object(KVMController, "_event_tap_callback", new=lambda self, p, t, e, r: e):
            controller = make_controller(FakeClock(), cleanup=self.addCleanup)
            for _ in range(1000):
                event = Event()
                events.append(weakref.ref(event))
                leaked_results.append(controller.tap_callback_ref(None, 5, event, None))
        del event
        gc.collect()
        self.assertEqual(sum(ref() is not None for ref in events), 1)
        self.assertTrue(all(result is leaked_results[0] for result in leaked_results))

    def test_swallow_releases_the_previous_event_and_holders_are_per_tap(self):
        class Event:
            pass

        with mock.patch.object(KVMController, "_event_tap_callback", new=lambda self, p, t, e, r: e):
            first = make_controller(FakeClock(), cleanup=self.addCleanup).tap_callback_ref
            second = make_controller(FakeClock(), cleanup=self.addCleanup).tap_callback_ref
            event = Event()
            ref = weakref.ref(event)
            first_result = first(None, 5, event, None)
            second_result = second(None, 5, object(), None)
            self.assertIsNot(first_result, second_result)
            del event
            self.assertIsNotNone(ref())
            self.assertIsNone(first(None, 5, None, None))
            self.assertIsNone(ref())

    def test_callback_boundary_preserves_all_event_results(self):
        event_types = {
            value for name, value in vars(FakeQuartz).items()
            if name.startswith("kCGEvent") and isinstance(value, int)
        } | set((GESTURE_TYPE, SWIPE_TYPE, MAGNIFY_TYPE, DOCK_CONTROL_TYPE,
                 media_keys.NX_SYSDEFINED_EVENT_TYPE))
        with mock.patch.object(KVMController, "_event_tap_callback") as callback:
            controller = make_controller(FakeClock(), cleanup=self.addCleanup)
            for event_type in event_types:
                for mode in ("pass", "swallow", "replace"):
                    with self.subTest(event_type=event_type, mode=mode):
                        event = object()
                        expected = None if mode == "swallow" else event if mode == "pass" else object()
                        callback.return_value = expected
                        result = controller.tap_callback_ref("proxy", event_type, event, "refcon")
                        callback.assert_called_with("proxy", event_type, event, "refcon")
                        if expected is None:
                            self.assertIsNone(result)
                        else:
                            self.assertIs(result.__pyobjc_object__, expected)


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        self.translator = QuartzEventTranslator(FakeQuartz)
        self.key_map = dict(config.DEFAULT_KEY_MAP)

    def test_option_held_sends_the_key_not_the_composed_character(self):
        # Option+V composes U+221A on macOS; Windows needs "v" or the Alt+V
        # chord does not exist there.
        self.translator.modifier_down.add(0x3A)
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x09,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "\u221a",
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventKeyDown, event, 0x3D, self.key_map
        )
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "v", "us": "v"}}
        ])

    def test_shift_still_composes_its_character(self):
        self.translator.modifier_down.add(0x38)
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x09,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "V",
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventKeyDown, event, 0x3D, self.key_map
        )
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "V", "us": "v"}}
        ])

    def test_printable_key_uses_unicode(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "å",
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventKeyDown,
            event,
            0x3D,
            self.key_map,
        )
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "å", "us": "a"}}
        ])

    def test_printable_keyup_reuses_keydown_character(self):
        down = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "A",
        }
        up = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "",
        }
        self.translator.key_result(FakeQuartz.kCGEventKeyDown, down, 0x3D, self.key_map)
        result = self.translator.key_result(FakeQuartz.kCGEventKeyUp, up, 0x3D, self.key_map)
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYUP, "data": {"key": "A", "us": "a"}}
        ])

    def test_command_modifier_uses_configured_mapping(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x37,
            "flags": FakeQuartz.kCGEventFlagMaskCommand,
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventFlagsChanged,
            event,
            0x3D,
            self.key_map,
        )
        self.assertTrue(result.is_down)
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "ctrl"}}
        ])

    def test_control_modifier_sends_the_windows_key(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3B,
            "flags": FakeQuartz.kCGEventFlagMaskControl,
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventFlagsChanged,
            event,
            0x3D,
            self.key_map,
        )
        self.assertTrue(result.is_down)
        self.assertEqual(result.messages, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "cmd"}}
        ])

    def test_right_option_flags_changed_is_the_trigger(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
            "flags": FakeQuartz.kCGEventFlagMaskAlternate,
        }
        result = self.translator.key_result(
            FakeQuartz.kCGEventFlagsChanged,
            event,
            0x3D,
            self.key_map,
        )
        self.assertTrue(result.is_trigger)
        self.assertTrue(result.is_down)
        self.assertEqual(result.messages, [])

    def test_missed_keyup_does_not_desync_the_next_keydown(self):
        # The old toggle-based tracking flipped is_down by membership in
        # modifier_down; if a key-up was ever missed (tap timeout/restart),
        # every subsequent transition for that key was inverted. Detection
        # must now be derived from the event's own flags instead.
        down_event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
            "flags": FakeQuartz.kCGEventFlagMaskAlternate | 0x0040,  # + right-alt device bit
        }
        first = self.translator.key_result(
            FakeQuartz.kCGEventFlagsChanged, down_event, 0x00, self.key_map
        )
        self.assertTrue(first.is_down)
        # Simulate the missed key-up: bookkeeping is left stuck as if the key
        # were still held.
        self.assertIn(0x3D, self.translator.modifier_down)
        second = self.translator.key_result(
            FakeQuartz.kCGEventFlagsChanged, down_event, 0x00, self.key_map
        )
        self.assertTrue(second.is_down)

    def test_modifiers_let_go_on_the_lock_screen_do_not_lower_the_next_capital(self):
        control, command = FakeQuartz.kCGEventFlagMaskControl, FakeQuartz.kCGEventFlagMaskCommand
        for keycode, flags in ((0x3B, control), (0x37, control | command)):
            self.translator.key_result(FakeQuartz.kCGEventFlagsChanged, {
                FakeQuartz.kCGKeyboardEventKeycode: keycode, "flags": flags}, 0x00, self.key_map)
        capital = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "A",
                   "flags": FakeQuartz.kCGEventFlagMaskShift}
        result = self.translator.key_result(FakeQuartz.kCGEventKeyDown, capital, 0x3D, self.key_map)
        self.assertEqual(result.messages[0]["data"]["key"], "A")
        self.assertEqual(self.translator.modifier_down, set())

    def test_mouse_delta_and_middle_button_match_wire_vocabulary(self):
        movement = {
            FakeQuartz.kCGMouseEventDeltaX: 4,
            FakeQuartz.kCGMouseEventDeltaY: -3,
        }
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, movement),
            [{"type": protocol.MSG_MOUSEMOVE, "data": {"dx": 4, "dy": -3}}],
        )
        middle = {FakeQuartz.kCGMouseEventButtonNumber: 2}
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventOtherMouseDown, middle),
            [{"type": protocol.MSG_MOUSEDOWN, "data": {"button": "middle"}}],
        )

    def test_subpixel_mouse_deltas_accumulate_and_carry_remainder(self):
        # Slow, precise trackpad motion reports fractional per-event deltas.
        # Reading them as integers (the old behaviour) truncates every one of
        # these to zero and the motion is lost outright.
        tiny_move = {
            FakeQuartz.kCGMouseEventDeltaX: 0.4,
            FakeQuartz.kCGMouseEventDeltaY: 0.0,
        }
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move), []
        )
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move), []
        )
        # 0.4 + 0.4 + 0.4 = 1.2 -> emits the whole pixel, carries 0.2.
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move),
            [{"type": protocol.MSG_MOUSEMOVE, "data": {"dx": 1, "dy": 0}}],
        )
        # 0.2 + 0.4 = 0.6 -> still below a whole pixel.
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move), []
        )

    def test_reset_mouse_accumulators_clears_carried_remainder(self):
        tiny_move = {
            FakeQuartz.kCGMouseEventDeltaX: 0.4,
            FakeQuartz.kCGMouseEventDeltaY: -0.4,
        }
        self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move)
        self.assertNotEqual(self.translator._move_accum_x, 0.0)
        self.assertNotEqual(self.translator._move_accum_y, 0.0)
        self.translator.reset_mouse_accumulators()
        self.assertEqual(self.translator._move_accum_x, 0.0)
        self.assertEqual(self.translator._move_accum_y, 0.0)
        # The carried 0.4 is gone: another 0.4 alone must not yet round up.
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventMouseMoved, tiny_move), []
        )

    def test_discrete_scroll_wheel_is_line_mode_with_horizontal_delta(self):
        event = {
            FakeQuartz.kCGScrollWheelEventIsContinuous: 0,
            FakeQuartz.kCGScrollWheelEventDeltaAxis1: 2,
            FakeQuartz.kCGScrollWheelEventDeltaAxis2: -1,
        }
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventScrollWheel, event),
            [{"type": protocol.MSG_SCROLL, "data": {"dy": 2, "dx": -1, "mode": "line"}}],
        )

    def test_continuous_scroll_wheel_is_pixel_mode_with_float_deltas(self):
        event = {
            FakeQuartz.kCGScrollWheelEventIsContinuous: 1,
            FakeQuartz.kCGScrollWheelEventPointDeltaAxis1: 12.5,
            FakeQuartz.kCGScrollWheelEventPointDeltaAxis2: -3.25,
        }
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventScrollWheel, event),
            [{"type": protocol.MSG_SCROLL, "data": {"dy": 12.5, "dx": -3.25, "mode": "pixel"}}],
        )

    def test_scroll_wheel_with_no_motion_on_either_axis_is_dropped(self):
        event = {
            FakeQuartz.kCGScrollWheelEventIsContinuous: 0,
            FakeQuartz.kCGScrollWheelEventDeltaAxis1: 0,
            FakeQuartz.kCGScrollWheelEventDeltaAxis2: 0,
        }
        self.assertEqual(
            self.translator.mouse_messages(FakeQuartz.kCGEventScrollWheel, event), []
        )


class ControllerTests(unittest.TestCase):
    def test_prior_selected_key_route_keeps_repeats_and_release_during_recording(self):
        for available in (True, False):
            for stop_recording in (False, True):
                with self.subTest(available=available, stop_recording=stop_recording):
                    routed = []
                    peer = protocol.id_text(PEER_ID)
                    transport = types.SimpleNamespace(peer_id=peer, key_route_ready=lambda name: available,
                        key_route_send=lambda name, down: routed.append((name, down)) or True)
                    router = object.__new__(receiver.LinkResponder)
                    router._key_route_lock = threading.RLock()
                    router._key_route_presses = {}
                    router._key_route_settings = lambda: ({"left": peer}, {})
                    router._key_route_transports = lambda: [transport]
                    self.controller.responder = router
                    event = {FakeQuartz.kCGKeyboardEventKeycode: 0x7B,
                             FakeQuartz.kCGKeyboardEventAutorepeat: 0}
                    self.controller.jump_recording = False
                    expected = None if available else event
                    self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, event), expected)
                    self.controller.jump_recording = True
                    repeat = {**event, FakeQuartz.kCGKeyboardEventAutorepeat: 1}
                    self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, repeat), None if available else repeat)
                    self.controller.jump_recording = not stop_recording
                    self.assertIs(self._tap(FakeQuartz.kCGEventKeyUp, event), expected)
                    self.assertNotIn("left", router._key_route_presses)
                    self.assertNotIn(0x7B, self.controller._recording_keys)
                    self.assertEqual(routed, [("left", True), ("left", True), ("left", False)] if available else [])

    def test_newly_recorded_selected_key_does_not_start_a_route(self):
        peer, routed = protocol.id_text(PEER_ID), []
        transport = types.SimpleNamespace(peer_id=peer, key_route_ready=lambda name: True,
            key_route_send=lambda name, down: routed.append((name, down)) or True)
        router = object.__new__(receiver.LinkResponder)
        router._key_route_lock = threading.RLock()
        router._key_route_presses = {}
        router._key_route_settings = lambda: ({"left": peer}, {})
        router._key_route_transports = lambda: [transport]
        self.controller.responder = router
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x7B, FakeQuartz.kCGKeyboardEventAutorepeat: 0}
        self.controller.jump_recording = True
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, event), event)
        self.controller.jump_recording = False
        repeat = {**event, FakeQuartz.kCGKeyboardEventAutorepeat: 1}
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, repeat), repeat)
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyUp, event), event)
        self.assertEqual(routed, [])
        self.assertEqual(router._key_route_presses, {})

    def setUp(self):
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.addCleanup(self.controller.stop_event.set)
        self.alerts = []
        self.controller.on_user_alert = lambda title, message: self.alerts.append((title, message))
        self.own = protocol.id_text(self.controller.identity()["id"])

    def _tap(self, event_type, event):
        return self.controller._event_tap_callback(None, event_type, event, None)

    def _double_tap(self):
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        self._tap(FakeQuartz.kCGEventFlagsChanged, up)
        self.clock.value = 10.2
        return (
            self._tap(FakeQuartz.kCGEventFlagsChanged, down),
            self._tap(FakeQuartz.kCGEventFlagsChanged, up),
        )

    def test_local_event_passes_through(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "a",
        }
        returned = self._tap(FakeQuartz.kCGEventKeyDown, event)
        self.assertIs(returned, event)
        self.assertTrue(self.controller.outbound.empty())

    def test_recording_keeps_trigger_press_and_release_local_in_every_input_state(self):
        for style in ("double_tap", "hold"):
            for state in ("local", "receiving", "redirected"):
                with self.subTest(style=style, state=state):
                    cfg = crossing_config(PAIRED_TOKEN, methods=["shortcut", "edge"])
                    cfg.trigger_style = style
                    controller = make_controller(self.clock, cfg, cleanup=self.addCleanup)
                    self.addCleanup(controller.stop_event.set)
                    bring_up(controller)
                    homes = []
                    controller.send_peer_home = lambda: homes.append(True) or True
                    if state == "receiving":
                        controller.receiving = True
                    elif state == "redirected":
                        redirect_to(controller)
                    drain(controller)
                    controller.jump_recording = True
                    down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
                            "flags": FakeQuartz.kCGEventFlagMaskAlternate}
                    up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
                    self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, down, None), down)
                    controller.jump_recording = False
                    self.assertIs(controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, up, None), up)
                    self.assertEqual(controller.redirecting, state == "redirected")
                    self.assertEqual(controller.receiving, state == "receiving")
                    self.assertEqual(homes, [])
                    self.assertEqual(drain(controller), [])

    def test_cancelled_recording_discards_an_earlier_half_double_tap(self):
        bring_up(self.controller)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        self._tap(FakeQuartz.kCGEventFlagsChanged, up)
        self.controller.jump_recording = True
        self.controller.jump_recording = False
        self.clock.value += .1
        self.assertIs(self._tap(FakeQuartz.kCGEventFlagsChanged, down), down)
        self.assertFalse(self.controller.redirecting)

    def test_a_recorded_typing_key_and_its_release_stay_local_while_input_is_away(self):
        bring_up(self.controller)
        redirect_to(self.controller)
        drain(self.controller)
        self.controller.jump_recording = True
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x00,
                FakeQuartz.kCGKeyboardEventAutorepeat: 0, "unicode": "a"}
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, down), down)
        self.controller.jump_recording = False
        repeat = {**down, FakeQuartz.kCGKeyboardEventAutorepeat: 1}
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, repeat), repeat)
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyUp, down), down)
        self.assertEqual(drain(self.controller), [])

    def test_recording_preserves_the_release_of_a_key_already_sent_to_a_peer(self):
        bring_up(self.controller)
        redirect_to(self.controller)
        drain(self.controller)
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x00,
                 FakeQuartz.kCGKeyboardEventAutorepeat: 0, "unicode": "a"}
        self.assertIsNone(self._tap(FakeQuartz.kCGEventKeyDown, event))
        self.controller.jump_recording = True
        self.assertIsNone(self._tap(FakeQuartz.kCGEventKeyUp, event))
        messages = drain(self.controller)
        self.assertEqual([message["type"] for message in messages], [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP])

    def test_recording_cancels_hold_state_without_leaking_a_previously_claimed_release(self):
        self.controller.cfg.trigger_style = "hold"
        bring_up(self.controller)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        self.assertIsNone(self._tap(FakeQuartz.kCGEventFlagsChanged, down))
        self.assertTrue(self.controller.redirecting)
        self.controller.jump_recording = True
        self.controller.jump_recording = False
        self.assertIsNone(self._tap(FakeQuartz.kCGEventFlagsChanged, up))
        self.assertTrue(self.controller.redirecting)

    def test_release_press_home_routes_captured_release_locally(self):
        entry = "button:left"
        self.controller._remember_press(
            entry, [{"type": "mousedown", "data": {"button": "left"}}], True
        )

        self.controller.release_press_home(entry)

        self.assertIs(self.controller._captured_press(entry, False), False)
        self.assertTrue(self.controller.outbound.empty())

    def test_captured_release_without_home_override_uses_captured_route(self):
        entry = "button:left"
        self.controller._remember_press(
            entry, [{"type": "mousedown", "data": {"button": "left"}}], True
        )

        self.assertTrue(self.controller._captured_press(entry, False))
        self.assertEqual([{"type": "mouseup", "data": {"button": "left"}}], drain(self.controller))

    def test_drag36_a_carried_home_press_sends_its_release_to_the_peer(self):
        import file_drag_mac

        bring_up(self.controller)
        down = {0: 100, 1: 1, FakeQuartz.kCGEventSourceStateID: 1, "location": (1727, 484)}
        self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseDown, down), down)
        drain(self.controller)
        adapter = file_drag_mac.NativeFileDrag.alloc().init()
        adapter.controller = self.controller
        adapter.service = mock.Mock(**{"begin.return_value": True})
        self.controller.file_drag = adapter
        # Never configured, so the controller's teardown must not close it.
        self.addCleanup(setattr, self.controller, "file_drag", None)
        held = mock.Mock(**{"pressedMouseButtons.return_value": 1})
        with mock.patch.object(file_drag_mac.AppKit, "NSEvent", held):
            adapter._switch(PEER_ID, {"reason": "shortcut double-tap"}, ["/tmp/a.ini"])
        self.assertTrue(self.controller.redirecting)
        drain(self.controller)
        adapter.service.source_input.reset_mock()

        up = {0: 100, 1: 1, FakeQuartz.kCGEventSourceStateID: 1, "location": (1727, 484)}
        # macOS saw the press, so it gets the release too, or the session keeps the button held.
        self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseUp, up), up)

        release = {"type": "mouseup", "data": {"button": "left"}}
        self.assertEqual(drain(self.controller), [release])
        adapter.service.source_input.assert_called_once_with(release)

    def _drag36_file_drag(self, adapter, file_drag_mac):
        """One Mac to PC file drag: press at home, the switch carries it, release at the PC."""
        down = {0: 100, 1: 1, FakeQuartz.kCGEventSourceStateID: 1, "location": (1727, 484)}
        self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseDown, down), down)
        drain(self.controller)
        held = mock.Mock(**{"pressedMouseButtons.return_value": 1})
        with mock.patch.object(file_drag_mac.AppKit, "NSEvent", held):
            adapter._switch(PEER_ID, {"reason": "edge"}, ["/tmp/a.ini"])
        self.assertTrue(self.controller.redirecting)
        drain(self.controller)
        adapter.service.source_input.reset_mock()
        up = {0: 100, 1: 1, FakeQuartz.kCGEventSourceStateID: 1, "location": (1727, 484)}
        returned = self._tap(FakeQuartz.kCGEventLeftMouseUp, up)
        sent = drain(self.controller)
        return returned is up, sent

    def test_drag36b_two_file_drags_in_a_row_each_release_reaches_both_sides(self):
        import file_drag_mac

        bring_up(self.controller)
        adapter = file_drag_mac.NativeFileDrag.alloc().init()
        adapter.controller = self.controller
        adapter.service = mock.Mock(**{"begin.return_value": True})
        self.controller.file_drag = adapter
        self.addCleanup(setattr, self.controller, "file_drag", None)
        release = {"type": "mouseup", "data": {"button": "left"}}
        from core import ignored
        left = ignored.button("left")
        for attempt in ("first", "second"):
            with self.subTest(attempt):
                to_mac, sent = self._drag36_file_drag(adapter, file_drag_mac)
                self.assertTrue(to_mac, "macOS never saw the release: its session keeps the left button held")
                self.assertEqual(sent, [release])
                adapter.service.source_input.assert_called_once_with(release)
                self.assertNotIn(left, self.controller._captured_presses)
                self.assertNotIn(left, self.controller._local_presses)
                self.assertNotIn(left, self.controller._carried_releases)
                self.assertNotIn(left, self.controller._home_releases)
                self.assertNotIn(("button", "left"), self.controller._home_presses)
                self.controller.set_redirecting(False)
                drain(self.controller)
                self.assertFalse(self.controller.redirecting)

    def test_drag36b_a_press_after_a_drop_is_not_carried(self):
        import file_drag_mac

        bring_up(self.controller)
        adapter = file_drag_mac.NativeFileDrag.alloc().init()
        adapter.controller = self.controller
        adapter.service = mock.Mock(**{"begin.return_value": True})
        self.controller.file_drag = adapter
        self.addCleanup(setattr, self.controller, "file_drag", None)
        self._drag36_file_drag(adapter, file_drag_mac)
        self.controller.set_redirecting(False)
        drain(self.controller)
        # A plain click at home afterwards stays at home: nothing of the drop is left to send.
        click = {0: 100, 1: 1, FakeQuartz.kCGEventSourceStateID: 1, "location": (900, 500)}
        adapter.service.source_input.reset_mock()
        self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseDown, click), click)
        click_up = dict(click)
        self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseUp, click_up), click_up)
        self.assertEqual(drain(self.controller), [])
        adapter.service.source_input.assert_not_called()
        self.assertFalse(self.controller._carried_releases or self.controller._captured_presses
                         or self.controller._local_presses)

    def test_drag20_home_promise_passes_the_first_physical_release(self):
        from file_drag_mac import NativeFileDrag

        bring_up(self.controller)
        redirect_to(self.controller)
        self.controller.owner.carries_home = lambda peer: True
        down = {0: 23151, 1: 1, FakeQuartz.kCGEventSourceStateID: 1}
        self.assertIsNone(self._tap(FakeQuartz.kCGEventLeftMouseDown, down))
        self.controller.owner.input({"type": "mousedown", "data": {"button": "left"}})
        self.controller.set_redirecting(False)
        adapter = NativeFileDrag.alloc().init()
        adapter.controller = self.controller
        self.assertTrue(adapter._came_home(PEER_ID))
        drain(self.controller)

        sequence = [
            (1, 0, 1, 0, (1725, 1060), True),
            (6, 0, 1, 0, (1726, 1060), True),
            (6, 23151, 1, 1, (1245, 1084), False),
            (6, 23151, 1, 1, (1153, 714), False),
            (2, 23151, 0, 1, (1145, 644), False),
        ]
        for kind, number, clicks, source, location, injected in sequence:
            event = {0: number, 1: clicks,
                     FakeQuartz.kCGEventSourceStateID: source, "location": location}
            if injected:
                event[FakeQuartz.kCGEventSourceUserData] = INJECTED_MARK
            with self.subTest(kind=kind, eventNumber=number):
                self.assertIs(self._tap(kind, event), event)
        self.assertNotIn("button:left", self.controller._captured_presses)
        self.assertNotIn("button:left", self.controller._home_releases)
        self.assertFalse(any(message["type"] == "mouseup" for message in drain(self.controller)))

    def test_shortcut_off_passes_the_key_without_switching_in_each_input_state(self):
        for style in ("double_tap", "hold"):
            for state in ("local", "receiving", "redirected"):
                with self.subTest(style=style, state=state):
                    cfg = crossing_config(PAIRED_TOKEN, methods=["edge"])
                    cfg.trigger_style = style
                    controller = make_controller(self.clock, cfg, cleanup=self.addCleanup)
                    self.addCleanup(controller.stop_event.set)
                    bring_up(controller)
                    homes = []
                    controller.send_peer_home = lambda: homes.append(True) or True
                    if state == "receiving":
                        controller.receiving = True
                    elif state == "redirected":
                        redirect_to(controller)
                    for flags in (FakeQuartz.kCGEventFlagMaskAlternate, 0) * 2:
                        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": flags}
                        returned = controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, event, None)
                        if state == "redirected":
                            self.assertIsNone(returned)
                        else:
                            self.assertIs(returned, event)
                    self.assertEqual(controller.receiving, state == "receiving")
                    self.assertEqual(controller.redirecting, state == "redirected")
                    self.assertEqual(homes, [])
                    messages = drain(controller)
                    expected = [{"type": kind, "data": {"key": "alt_r"}}
                                for kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP) * 2]
                    self.assertEqual(messages, expected if state == "redirected" else [])

    def test_switching_shortcut_off_discards_an_unfinished_double_tap(self):
        bring_up(self.controller)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        self._tap(FakeQuartz.kCGEventFlagsChanged, up)
        self.controller.apply_settings(crossing_config(PAIRED_TOKEN, methods=["edge"]))
        self.controller.apply_settings(crossing_config(PAIRED_TOKEN, methods=["shortcut", "edge"]))
        self.assertIs(self._tap(FakeQuartz.kCGEventFlagsChanged, down), down)
        self.assertFalse(self.controller.redirecting)

    def test_redirected_event_is_queued_and_swallowed(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "a",
        }
        redirect_to(self.controller)
        returned = self._tap(FakeQuartz.kCGEventKeyDown, event)
        self.assertIsNone(returned)
        self.assertEqual(
            self.controller.outbound.get_nowait(),
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "a", "us": "a"}},
        )

    def test_pointer_only_ownership_keeps_dead_key_composition_on_this_mac(self):
        import keyboard_layout
        from core.capture_types import DeadKey
        saved = (keyboard_layout._chars, keyboard_layout._translations)
        self.addCleanup(keyboard_layout.install, *saved)
        keyboard_layout.install({39: None}, {(39, 0): DeadKey("´")})
        bring_up(self.controller)
        redirect_to(self.controller)
        self.controller.owner.sends = lambda kind: kind == "mouse"
        event = {FakeQuartz.kCGKeyboardEventKeycode: 39, FakeQuartz.kCGKeyboardEventAutorepeat: 0}
        self.assertIs(self._tap(FakeQuartz.kCGEventKeyDown, event), event)
        self.assertIsNone(self.controller.translator.dead_keys.pending)
        self.assertTrue(self.controller.outbound.empty())

    def test_the_tap_queues_physical_key_names_and_the_link_gets_the_peers(self):
        link = bring_up(self.controller)
        self.assertTrue(self.controller.set_redirecting(True))
        command = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x37,
            "flags": FakeQuartz.kCGEventFlagMaskCommand,
        }
        self.assertIsNone(self._tap(FakeQuartz.kCGEventFlagsChanged, command))
        queued = drain(self.controller)
        self.assertEqual(queued, [{"type": protocol.MSG_KEYDOWN, "data": {"key": "cmd"}}])
        for message in queued:
            self.controller._process_outbound(message)
        self.assertEqual(link.sent, [{"type": protocol.MSG_KEYDOWN, "data": {"key": "ctrl"}}])

    def test_queue_failure_restores_local_before_returning_event(self):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "a",
        }
        self.controller.outbound = queue.Queue(maxsize=1)
        self.controller.outbound.put_nowait({"full": True})
        redirect_to(self.controller)
        returned = self._tap(FakeQuartz.kCGEventKeyDown, event)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)

    def test_double_tap_right_option_only_flips_redirect_flag(self):
        link = bring_up(self.controller)
        down = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
            "flags": FakeQuartz.kCGEventFlagMaskAlternate,
        }
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        first_down = self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        first_up = self._tap(FakeQuartz.kCGEventFlagsChanged, up)
        self.clock.value = 10.2
        second_down = self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        second_up = self._tap(FakeQuartz.kCGEventFlagsChanged, up)
        self.assertIs(first_down, down)
        self.assertIs(first_up, up)
        self.assertIsNone(second_down)
        self.assertIsNone(second_up)
        self.assertTrue(self.controller.redirecting)
        self.assertTrue(link.live())
        self.assertEqual(link.dropped, [])
        self.assertFalse(link.stopped)

    def _redirected_after_a_pause(self):
        class ActiveHIDQuartz(FakeQuartz):
            kCGEventSourceStateHIDSystemState = 1
            kCGAnyInputEventType = 0
            hid_seconds_ago = 0.0

            @classmethod
            def CGEventSourceSecondsSinceLastEventType(cls, source, event_type):
                return cls.hid_seconds_ago

        controller = make_controller(self.clock, quartz=ActiveHIDQuartz, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        link = bring_up(controller)
        controller.event_tap = object()
        event = {FakeQuartz.kCGMouseEventDeltaX: 1, FakeQuartz.kCGMouseEventDeltaY: 0}
        controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None)
        self.assertTrue(controller.set_redirecting(True))
        self.clock.value += 3.0
        return controller, link, ActiveHIDQuartz, event

    def test_hid_activity_missing_from_the_tap_returns_input_home(self):
        controller, link, quartz, _event = self._redirected_after_a_pause()
        with self.assertNoLogs(controller.logger, level="WARNING"):
            controller._check_tap_watchdog()
        self.assertTrue(controller.redirecting)

        self.clock.value += 2.5
        with self.assertLogs(controller.logger, level="WARNING") as said:
            controller._check_tap_watchdog()

        self.assertFalse(controller.redirecting)
        self.assertFalse(controller.owner.away)
        self.assertIn(True, [enabled for _tap, enabled in quartz.tap_enable_calls])
        self.assertTrue(any("event tap is not receiving input" in line for line in said.output), said.output)
        self.assertTrue(link.live())

    def test_a_key_let_go_on_the_lock_screen_is_typed_at_its_next_press(self):
        controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        link = bring_up(controller)

        def work():
            while not controller.outbound.empty():
                controller._process_outbound(controller.outbound.get_nowait())
            settle(controller)

        self.assertTrue(controller.set_redirecting(True))
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "a"}
        controller._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, event, None)
        work()
        controller.set_redirecting(False)
        work()
        self.assertTrue(controller.set_redirecting(True))
        sent = len(link.sent)
        controller._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, event, None)
        controller._event_tap_callback(None, FakeQuartz.kCGEventKeyUp, event, None)
        work()
        self.assertEqual([message["type"] for message in link.sent[sent:]
                          if message["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)],
                         [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP])

    def test_typing_macos_keeps_from_beamer_does_not_stay_on_this_mac_unannounced(self):
        class SecureInputQuartz(FakeQuartz):
            @classmethod
            def CGEventSourceSecondsSinceLastEventType(cls, source, event_type):
                return 0.1 if event_type in (cls.kCGAnyInputEventType, cls.kCGEventKeyDown) else 0.4

        secure = []
        alerts = []
        controller = make_controller(self.clock, quartz=SecureInputQuartz, cleanup=self.addCleanup,
                                     secure_input=lambda: bool(secure))
        controller.on_user_alert = lambda _title, message: alerts.append(message)
        self.addCleanup(controller.stop_event.set)
        bring_up(controller)
        controller.event_tap = object()
        self.assertTrue(controller.set_redirecting(True))
        secure.append(True)
        moved = {FakeQuartz.kCGMouseEventDeltaX: 1, FakeQuartz.kCGMouseEventDeltaY: 0}
        for _ in range(20):
            controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, moved, None)
            self.clock.value += 0.5
            controller._check_tap_watchdog()
        self.assertFalse(controller.redirecting)
        self.assertEqual(alerts, ["An app is keeping the keyboard to itself. Input returned to this Mac"])

    def test_first_input_after_a_pause_is_not_mistaken_for_a_dead_tap(self):
        # The HID system had the touch that ended a 14 s pause 18 ms before
        # the watchdog looked, and the tap had not been called with it yet.
        controller, _link, quartz, event = self._redirected_after_a_pause()
        with self.assertNoLogs(controller.logger, level="WARNING"):
            controller._check_tap_watchdog()
            self.clock.value += 0.02
            controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None)
            self.clock.value += 2.5
            quartz.hid_seconds_ago = 2.5
            controller._check_tap_watchdog()
        self.assertTrue(controller.redirecting)
        self.assertTrue(controller.owner.away)

    def test_an_event_the_tap_had_is_not_unseen_for_reading_the_clocks_apart(self):
        # The age is read before the clock, so the event the tap last had comes out a little newer.
        controller, _link, quartz, event = self._redirected_after_a_pause()
        controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None)
        self.clock.value += 3.0
        quartz.hid_seconds_ago = 2.998
        with self.assertNoLogs(controller.logger, level="WARNING"):
            controller._check_tap_watchdog()
        self.assertTrue(controller.redirecting)

    def test_hid_input_the_tap_never_asks_for_does_not_send_input_home(self):
        class GestureOnlyHIDQuartz(FakeQuartz):
            kCGEventSourceStateHIDSystemState = 1
            kCGAnyInputEventType = 0
            any_age = 25.0

            @classmethod
            def CGEventSourceSecondsSinceLastEventType(cls, source, event_type):
                return cls.any_age if event_type == cls.kCGAnyInputEventType else 25.0

        controller = make_controller(self.clock, quartz=GestureOnlyHIDQuartz, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        bring_up(controller)
        controller.event_tap = object()
        event = {FakeQuartz.kCGMouseEventDeltaX: 1, FakeQuartz.kCGMouseEventDeltaY: 0}
        controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None)
        self.assertTrue(controller.set_redirecting(True))
        self.clock.value += 3.0
        GestureOnlyHIDQuartz.any_age = 0.0
        with self.assertNoLogs(controller.logger, level="WARNING"):
            controller._check_tap_watchdog()
            self.clock.value += 2.5
            controller._check_tap_watchdog()
            self.clock.value += 10.0
            controller._check_tap_watchdog()
        self.assertTrue(controller.redirecting)
        self.assertTrue(controller.owner.away)

    def test_watchdog_logs_one_info_line_with_evidence_when_sending_input_home(self):
        class DetailedHIDQuartz(FakeQuartz):
            hid_ages = {
                FakeQuartz.kCGAnyInputEventType: 0.0,
                FakeQuartz.kCGEventMouseMoved: 0.0,
            }
            tap_enabled = False
            reenable_succeeds = True

            @classmethod
            def CGEventSourceSecondsSinceLastEventType(cls, source, event_type):
                return cls.hid_ages.get(event_type, 25.0)

            @classmethod
            def CGEventTapIsEnabled(cls, tap):
                return cls.tap_enabled

            @classmethod
            def CGEventTapEnable(cls, tap, enabled):
                super().CGEventTapEnable(tap, enabled)
                if enabled and cls.reenable_succeeds:
                    cls.tap_enabled = True

        cases = (
            ("active-mouse", None, True, "mouse_moved", "none", "enabled"),
            ("disabled-by-timeout", FakeQuartz.kCGEventTapDisabledByTimeout, True, "mouse_moved", "timeout", "enabled"),
            ("disabled-by-user-input", FakeQuartz.kCGEventTapDisabledByUserInput, False, "mouse_moved", "user_input", "still_disabled"),
        )
        for label, disable_event, reenable_ok, expected_event, expected_disabled, expected_reenable in cases:
            with self.subTest(case=label):
                self.clock.value = 10.0
                DetailedHIDQuartz.tap_enabled = False
                DetailedHIDQuartz.reenable_succeeds = reenable_ok
                controller = make_controller(self.clock, quartz=DetailedHIDQuartz, cleanup=self.addCleanup)
                self.addCleanup(controller.stop_event.set)
                bring_up(controller)
                controller.event_tap = object()
                move_event = {FakeQuartz.kCGMouseEventDeltaX: 1, FakeQuartz.kCGMouseEventDeltaY: 0}
                controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, move_event, None)
                if disable_event is not None:
                    controller._event_tap_callback(None, disable_event, {}, None)
                DetailedHIDQuartz.tap_enabled = False
                self.assertTrue(controller.set_redirecting(True))
                self.clock.value += 3.0
                controller._check_tap_watchdog()
                self.clock.value += 2.5
                with self.assertLogs(controller.logger, level="INFO") as said:
                    controller._check_tap_watchdog()
                evidence = [line for line in said.output if "tap watchdog evidence:" in line]
                self.assertEqual(len(evidence), 1, said.output)
                line = evidence[0]
                self.assertIn("INFO:", line)
                self.assertIn("latest_hid=15.500", line)
                self.assertIn("last_tap=10.000", line)
                self.assertIn("gap=5.500s", line)
                self.assertIn(f"event_type={expected_event}", line)
                self.assertIn("last_tap_event=mouse_moved", line)
                self.assertIn(f"tap_disabled={expected_disabled}", line)
                self.assertIn("tap_enabled_before=false", line)
                self.assertIn(f"reenable={expected_reenable}", line)

    def test_move_logs_that_the_shortcut_double_tap_started_it(self):
        bring_up(self.controller)
        with self.assertLogs(self.controller.logger, level="INFO") as said:
            self._double_tap()
        self.assertTrue(any("move started by shortcut double-tap" in line for line in said.output), said.output)

    def test_the_shortcut_there_and_back_never_clicks_on_this_mac(self):
        """A click made while away stays remote, including its physical release after returning home
        (WIRE.md section 4). Fresh local button pairs still pass unchanged; no button is posted."""
        bring_up(self.controller)
        landings = []
        self.controller.on_crossing = lambda kind, step: landings.append(kind)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}

        def double_tap(start):
            for at, event in ((start, down), (start, up), (start + 0.1, down), (start + 0.1, up)):
                self.clock.value = at
                self._tap(FakeQuartz.kCGEventFlagsChanged, event)

        posted = []
        with mock.patch("input_injector_mac._post", side_effect=posted.append):
            double_tap(10.0)
            self.assertTrue(self.controller.redirecting)
            click = [self._tap(FakeQuartz.kCGEventLeftMouseDown, {}), self._tap(FakeQuartz.kCGEventLeftMouseUp, {})]
            self.assertEqual(click, [None, None])
            held = self._tap(FakeQuartz.kCGEventLeftMouseDown, {})
            self.assertIsNone(held)
            drain(self.controller)
            double_tap(11.0)
            self.assertFalse(self.controller.redirecting)
            release = {"mine": True}
            self.assertIsNone(self._tap(FakeQuartz.kCGEventLeftMouseUp, release))
            local_down, local_up = {"mine": "local down"}, {"mine": "local up"}
            self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseDown, local_down), local_down)
            self.assertIs(self._tap(FakeQuartz.kCGEventLeftMouseUp, local_up), local_up)
        self.assertEqual(posted, [])
        self.assertEqual(landings, ["home"])
        self.assertNotIn(protocol.MSG_MOUSEDOWN, [message["type"] for message in drain(self.controller)])

    def test_a_failed_connection_while_redirecting_brings_input_home_and_alerts_at_once(self):
        # Otherwise input would simply vanish into a dead connection.
        link = bring_up(self.controller)
        self.assertTrue(self.controller.set_redirecting(True))
        self.controller._connection_failed("Windows stopped responding")
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(link.dropped, ["Windows stopped responding"])
        self.assertEqual(self.controller.connection_status, "Windows stopped responding")
        self.assertEqual(self.alerts, [("Beamer", "Input returned to this Mac")])

    def test_jump_chord_for_the_current_peer_returns_input_home_and_is_swallowed(self):
        link = bring_up(self.controller)
        self.controller.book.data["peers"][0]["id"] = protocol.id_text(PEER_ID)
        self.controller.book.data["peers"][0]["jump_key"] = "ctrl+shift+2"
        self.assertTrue(self.controller.set_redirecting(True))
        flags = FakeQuartz.kCGEventFlagMaskControl | FakeQuartz.kCGEventFlagMaskShift
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x13, FakeQuartz.kCGKeyboardEventAutorepeat: 0, "flags": flags,
                "unicode": "2"}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x13, FakeQuartz.kCGKeyboardEventAutorepeat: 0, "flags": flags,
              "unicode": "2"}
        self.assertIsNone(self._tap(FakeQuartz.kCGEventKeyDown, down))
        self.assertFalse(self.controller.redirecting)
        repeat = {**down, FakeQuartz.kCGKeyboardEventAutorepeat: 1}
        self.assertIsNone(self._tap(FakeQuartz.kCGEventKeyDown, repeat))
        self.assertFalse(self.controller.redirecting)
        self.assertIsNone(self._tap(FakeQuartz.kCGEventKeyUp, up))
        self.assertEqual(link.sent, [])

    def test_a_key_repeating_when_its_modifiers_arrive_is_not_a_jump_and_nothing_jumps_while_recording(self):
        bring_up(self.controller)
        self.controller.book.data["peers"][0]["id"] = protocol.id_text(PEER_ID)
        self.controller.book.data["peers"][0]["jump_key"] = "ctrl+shift+2"
        flags = FakeQuartz.kCGEventFlagMaskControl | FakeQuartz.kCGEventFlagMaskShift
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x13, FakeQuartz.kCGKeyboardEventAutorepeat: 0, "flags": flags,
                "unicode": "2"}
        self._tap(FakeQuartz.kCGEventKeyDown, {**down, FakeQuartz.kCGKeyboardEventAutorepeat: 1})
        self.assertFalse(self.controller.redirecting)
        self.controller.jump_recording = True
        self._tap(FakeQuartz.kCGEventKeyDown, down)
        self.assertFalse(self.controller.redirecting)
        self.controller.jump_recording = False
        self._tap(FakeQuartz.kCGEventKeyDown, down)
        self.assertFalse(self.controller.redirecting)
        self._tap(FakeQuartz.kCGEventKeyUp, down)
        self._tap(FakeQuartz.kCGEventKeyDown, down)
        self.assertTrue(self.controller.redirecting)

    def test_a_failed_connection_while_idle_drops_the_link_without_an_alert(self):
        link = bring_up(self.controller)
        self.controller._connection_failed("Windows stopped responding")
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(link.dropped, ["Windows stopped responding"])
        self.assertEqual(self.controller.connection_status, "Windows stopped responding")
        self.assertEqual(self.alerts, [])

    def test_input_is_dropped_while_not_redirecting(self):
        link = bring_up(self.controller)
        self.controller._process_outbound({"type": protocol.MSG_KEYDOWN, "data": {"key": "a"}})
        self.assertEqual(link.sent, [])

    def test_set_redirecting_true_refuses_while_receiving(self):
        # Redirecting and receiving must never both be True: a Mac driven by another machine
        # and driving one at once is a machine with two owners.
        bring_up(self.controller)
        self.controller.receiving = True
        self.controller.set_redirecting(True)
        self.assertFalse(
            self.controller.redirecting and self.controller.receiving,
            "redirecting and receiving are both True at once",
        )

    def test_switching_while_receiving_sends_the_pcs_input_home(self):
        # Seen in practice: the PC's mouse was on this Mac, its push back through
        # the edge never fired, and the menu's switch only said Windows was
        # already driving. Switching now sends the PC's input home instead.
        sent_home = []
        bring_up(self.controller)
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        self.assertTrue(self.controller.set_redirecting(True))
        self.assertEqual(sent_home, [True])
        self.assertFalse(self.controller.redirecting)

    def test_switching_while_receiving_with_the_pc_unreachable_is_refused(self):
        bring_up(self.controller)
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: False
        self.assertFalse(self.controller.set_redirecting(True))
        self.assertFalse(self.controller.redirecting)

    def test_this_macs_trigger_sends_the_pcs_input_home_while_receiving(self):
        sent_home = []
        bring_up(self.controller)
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        second_down, second_up = self._double_tap()
        self.assertIsNone(second_down)
        self.assertIsNone(second_up)
        self.assertEqual(sent_home, [True])
        self.assertFalse(self.controller.redirecting)

    def test_next_shortcut_moves_from_home_to_the_first_machine(self):
        cfg = crossing_config(PAIRED_TOKEN, methods=["shortcut"])
        cfg.crossing["shortcut_goes_to"] = "next"
        controller = make_controller(self.clock, cfg, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        bring_up(controller)
        target = protocol.id_text(PEER_ID)
        controller._shortcut_cycle = lambda: [target, None]
        controller._ready = lambda _ident: True
        selected = []
        controller.set_redirecting = lambda value, **kwargs: selected.append((value, kwargs.get("peer"))) or True
        controller._handle_trigger(KeyResult(True, True, False, []), object())
        self.clock.value = 10.2
        controller._handle_trigger(KeyResult(True, True, False, []), object())
        self.assertEqual(selected, [(True, target)])

    def test_hold_shortcut_announces_an_unready_last_machine(self):
        cfg = crossing_config(PAIRED_TOKEN, methods=["shortcut"])
        cfg.trigger_style = "hold"
        controller = make_controller(self.clock, cfg, cleanup=self.addCleanup)
        self.addCleanup(controller.stop_event.set)
        bring_up(controller)
        first, second = "first", protocol.id_text(PEER_ID)
        controller._last_peer = first
        controller._shortcut_cycle = lambda: [first, second, None]
        controller._ready = lambda ident: ident == second
        skipped = []
        selected = []
        controller._announce_shortcut_skips = skipped.extend
        controller.set_redirecting = lambda value, **kwargs: selected.append((value, kwargs.get("peer"))) or True
        controller._handle_trigger(KeyResult(True, True, False, []), object())
        self.assertEqual((selected, skipped), ([(True, second)], [first]))

    def test_the_pcs_injected_trigger_is_not_this_macs_while_receiving(self):
        sent_home = []
        bring_up(self.controller)
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        down = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
            "flags": FakeQuartz.kCGEventFlagMaskAlternate,
            FakeQuartz.kCGEventSourceUserData: INJECTED_MARK,
        }
        for _ in range(2):
            self.assertIs(self._tap(FakeQuartz.kCGEventFlagsChanged, down), down)
        self.assertEqual(sent_home, [])

    def test_sending_to_windows_switched_off_refuses_the_switch(self):
        bring_up(self.controller)
        self.controller.cfg.send_to_windows = False
        self.assertFalse(self.controller.set_redirecting(True))
        self.assertFalse(self.controller.redirecting)

    def test_sending_to_windows_switched_off_still_sends_the_pcs_input_home(self):
        # Each switch covers one direction: the PC's input on this Mac still goes home.
        sent_home = []
        bring_up(self.controller)
        self.controller.cfg.send_to_windows = False
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        self.assertTrue(self.controller.set_redirecting(True))
        self.assertEqual(sent_home, [True])

    def test_alert_fired_when_double_tap_cannot_switch_because_disconnected(self):
        self.controller.connection_status = "Waiting to connect"
        self.assertFalse(self.controller.set_redirecting(True))
        self.assertEqual(
            self.alerts,
            [("Beamer", "Cannot switch — Waiting to connect")],
        )

    def test_alert_callback_exception_does_not_propagate(self):
        def boom(title, message):
            raise RuntimeError("synthetic notification failure")

        self.controller.on_user_alert = boom
        self.controller.connection_status = "Waiting to connect"
        # Must not raise even though the callback is broken.
        self.assertFalse(self.controller.set_redirecting(True))

    def test_holding_a_key_trigger_never_toggles(self):
        # The Windows trigger counted autorepeat as taps until 1.5.2; the Mac reads the tap's
        # autorepeat field, and this holds it to that.
        bring_up(self.controller)
        self.controller.cfg.trigger_key = "f13"
        press = {FakeQuartz.kCGKeyboardEventKeycode: 0x69, FakeQuartz.kCGKeyboardEventAutorepeat: 0, "flags": 0}
        repeat = dict(press)
        repeat[FakeQuartz.kCGKeyboardEventAutorepeat] = 1
        self._tap(FakeQuartz.kCGEventKeyDown, press)
        for step in range(30):
            self.clock.value = 10.5 + 0.033 * step
            self._tap(FakeQuartz.kCGEventKeyDown, repeat)
            self.assertFalse(self.controller.redirecting)

    def test_double_tap_survives_a_missed_key_up(self):
        # Regression: the old toggle-based modifier tracking desynced when a
        # key-up went missing (e.g. a tap restart never delivered it), which
        # silently killed the double-tap trigger on the very next press.
        bring_up(self.controller)
        down = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x3D,
            "flags": FakeQuartz.kCGEventFlagMaskAlternate | 0x0040,
        }
        # Simulate the effect of the missed key-up: stale bookkeeping left
        # over as if the trigger key were still held down.
        self.controller.translator.modifier_down.add(0x3D)
        first_down = self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        self.clock.value = 10.2
        second_down = self._tap(FakeQuartz.kCGEventFlagsChanged, down)
        self.assertIs(first_down, down)
        self.assertIsNone(second_down)
        self.assertTrue(self.controller.redirecting)

    def test_worker_exception_forces_local(self):
        redirect_to(self.controller)

        def fail():
            raise RuntimeError("synthetic failure")

        self.controller._thread_entry("synthetic", fail)
        self.assertFalse(self.controller.redirecting)

    def test_outbound_worker_survives_a_bad_message(self):
        # The only thread that drains the queue is never restarted, so a raise
        # inside one message must force input local and leave the worker
        # running for the next message.
        bring_up(self.controller)
        self.assertTrue(self.controller.set_redirecting(True))
        seen = []

        def route(message):
            seen.append(message["type"])
            if len(seen) == 1:
                raise RuntimeError("synthetic routing failure")
            return []

        self.controller.owner.input = route
        self.controller.outbound.put_nowait({"type": protocol.MSG_KEYDOWN, "data": {"key": "a"}})
        self.controller.stop_event.clear()
        self.addCleanup(self.controller.stop_event.set)

        def stop_after_one():
            self.controller.outbound.join()
            self.controller.outbound.put_nowait({"type": protocol.MSG_KEYUP, "data": {"key": "a"}})
            self.controller.outbound.join()
            self.controller.stop_event.set()

        stopper = threading.Thread(target=stop_after_one, daemon=True)
        worker = threading.Thread(target=self.controller._outbound_worker, daemon=True)
        self.addCleanup(worker.join, 1.0)
        stopper.start()
        worker.start()
        waiting.ended(stopper)
        waiting.ended(worker)
        self.assertFalse(stopper.is_alive(), "outbound.join() timed out after a bad message")
        self.assertFalse(worker.is_alive(), "_outbound_worker did not exit after stop_event.set()")
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(seen, [protocol.MSG_KEYDOWN, protocol.MSG_KEYUP])
        self.assertEqual(self.controller.outbound.qsize(), 0)

    def test_every_way_home_tells_windows_while_the_link_is_up(self):
        # Windows keeps treating this Mac as driving, with whatever keys it was
        # holding still down, until it hears otherwise.
        link = bring_up(self.controller)
        for way_home in (
            lambda: self.controller._force_local("synthetic"),
            lambda: self._tap(FakeQuartz.kCGEventTapDisabledByTimeout, {}),
        ):
            with self.subTest(way_home=way_home):
                self.controller.event_tap = object()
                self.assertTrue(self.controller.set_redirecting(True))
                link.posted.clear()
                way_home()
                lets_go = [
                    message for message in link.posted
                    if message["type"] == protocol.MSG_FOCUS and message["data"]["target"] == self.own
                ]
                self.assertEqual(len(lets_go), 1)

    def test_every_way_home_reassociates_the_cursor(self):
        # A path that only cleared `redirecting` left the pointer decoupled
        # from the hand: keyboard back, pointer frozen.
        bring_up(self.controller)
        for way_home in (
            lambda: self.controller._connection_failed("synthetic drop"),
            lambda: self.controller._force_local("synthetic"),
            lambda: self.controller.update_config(crossing_config(PAIRED_TOKEN)),
            lambda: self.controller._thread_entry("synthetic", lambda: (_ for _ in ()).throw(RuntimeError())),
        ):
            with self.subTest(way_home=way_home):
                self.assertTrue(self.controller.set_redirecting(True))
                FakeQuartz.reset_cursor_spies()
                way_home()
                self.assertFalse(self.controller.redirecting)
                self.assertIn(True, FakeQuartz.associate_calls)

    def test_the_primary_link_gets_the_ssh_fallback_and_it_dials_the_local_tunnel(self):
        dialled = []
        sock = object()

        def socket_factory(address, timeout):
            dialled.append((address, timeout))
            return sock

        controller = make_controller(self.clock, socket_factory=socket_factory, cleanup=self.addCleanup)
        link = controller._primary_link
        self.assertEqual(link.tunnel, controller._connect_via_ssh_fallback)
        self.assertIs(link.tunnel(), sock)
        self.assertEqual(dialled, [(("127.0.0.1", 24822), CONNECT_TIMEOUT_SECONDS)])

    def test_a_missing_ssh_tunnel_says_where_to_open_it(self):
        def socket_factory(address, timeout):
            raise ConnectionRefusedError("nothing listening")

        controller = make_controller(self.clock, socket_factory=socket_factory, cleanup=self.addCleanup)
        with self.assertRaises(OSError) as caught:
            controller._primary_link.tunnel()
        self.assertEqual(caught.exception.errno, errno.EHOSTUNREACH)
        self.assertEqual(caught.exception.strerror, "Open /Applications/Beamer Tunnel.command")

    def test_set_redirecting_off_resets_mouse_accumulators(self):
        bring_up(self.controller)
        redirect_to(self.controller)
        self.controller.translator._move_accum_x = 0.4
        self.controller.translator._move_accum_y = -0.4
        self.controller.set_redirecting(False)
        self.assertEqual(self.controller.translator._move_accum_x, 0.0)
        self.assertEqual(self.controller.translator._move_accum_y, 0.0)


class ClipboardSyncTests(unittest.TestCase):
    """What the controller reads from and writes to the pasteboard. When the owner sends the
    clipboard and whether it takes a peer's is test_mac_links.py's ClipboardTests."""

    def setUp(self):
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.link = bring_up(self.controller)
        self.link.posted.clear()

    def _take_with(self, clipboard):
        self.controller.clipboard = clipboard
        self.assertTrue(self.controller.set_redirecting(True))
        settle(self.controller)

    def _arrives_from_a_machine_just_let_go(self, message):
        self.controller.set_redirecting(True)
        self.controller.set_redirecting(False)
        self.link.arrives(self.controller, message, began=self.clock.value)

    def test_the_clipboard_follows_the_focus(self):
        self._take_with(FakeClipboard("hello from the Mac"))
        self.assertEqual(self.link.types(), [protocol.MSG_FOCUS, protocol.MSG_CLIPBOARD])
        self.assertEqual(self.link.posted[1], protocol.clipboard_msg("hello from the Mac"))

    def test_an_empty_clipboard_sends_the_focus_only(self):
        self._take_with(FakeClipboard(""))
        self.assertEqual(self.link.types(), [protocol.MSG_FOCUS])

    def test_an_oversized_text_is_skipped_but_the_focus_still_goes(self):
        self._take_with(FakeClipboard("z" * (protocol.CLIPBOARD_MAX_BYTES + 1)))
        self.assertEqual(self.link.types(), [protocol.MSG_FOCUS])

    def test_text_and_image_go_together(self):
        self._take_with(FakeClipboard("shot.png", FAKE_PNG))
        self.assertEqual(self.link.types(), [protocol.MSG_FOCUS, protocol.MSG_CLIPBOARD])
        self.assertEqual(self.link.posted[1], protocol.clipboard_msg("shot.png", FAKE_PNG))

    def test_an_image_alone_sends_no_text_key(self):
        self._take_with(FakeClipboard(None, FAKE_PNG))
        self.assertEqual(self.link.posted[1], protocol.clipboard_msg(None, FAKE_PNG))

    def test_an_oversized_image_is_dropped_but_the_text_is_sent(self):
        big = protocol.PNG_SIGNATURE + b"\x00" * protocol.CLIPBOARD_IMAGE_MAX_BYTES
        self._take_with(FakeClipboard("shot.png", big))
        self.assertEqual(self.link.posted[1], protocol.clipboard_msg("shot.png"))

    def test_an_image_too_large_to_decode_is_dropped_but_the_text_is_sent(self):
        self._take_with(FakeClipboard("shot.png", pngs.png(16384, 16384)))
        self.assertEqual(self.link.posted[1], protocol.clipboard_msg("shot.png"))

    def test_text_is_sent_only_to_a_peer_advertising_clipboard(self):
        controller = make_controller(self.clock, cleanup=self.addCleanup)
        link = bring_up(controller, caps=("clipboard_image",))
        link.posted.clear()
        controller.clipboard = FakeClipboard("hello from the Mac", None)
        controller.set_redirecting(True)
        settle(controller)
        self.assertEqual(link.types(), [protocol.MSG_FOCUS])

    def test_image_is_sent_only_to_a_peer_advertising_clipboard_image(self):
        controller = make_controller(self.clock, cleanup=self.addCleanup)
        link = bring_up(controller, caps=("clipboard",))
        link.posted.clear()
        controller.clipboard = FakeClipboard("shot.png", FAKE_PNG)
        controller.set_redirecting(True)
        settle(controller)
        self.assertEqual(link.types(), [protocol.MSG_FOCUS, protocol.MSG_CLIPBOARD])
        self.assertEqual(link.posted[1], protocol.clipboard_msg("shot.png"))

    def test_an_inbound_clipboard_sets_text_and_image(self):
        fake = FakeClipboard()
        self.controller.clipboard = fake
        self._arrives_from_a_machine_just_let_go(protocol.clipboard_msg("shot.png", FAKE_PNG))
        self.assertEqual(fake.set_calls, [("shot.png", FAKE_PNG)])

    def test_an_oversized_inbound_clipboard_is_ignored(self):
        fake = FakeClipboard()
        self.controller.clipboard = fake
        self._arrives_from_a_machine_just_let_go(protocol.clipboard_msg("y" * (protocol.CLIPBOARD_MAX_BYTES + 1)))
        self.assertEqual(fake.set_calls, [])

    def test_a_malformed_inbound_image_is_ignored_but_the_text_is_kept(self):
        fake = FakeClipboard()
        self.controller.clipboard = fake
        for image in ("not base64!", "", protocol.clipboard_msg(None, b"GIF89a")["data"]["image"]):
            message = {"type": protocol.MSG_CLIPBOARD, "data": {"text": "t", "image": image, "image_format": "png"}}
            self._arrives_from_a_machine_just_let_go(message)
        self._arrives_from_a_machine_just_let_go(
            {"type": protocol.MSG_CLIPBOARD, "data": {"image": "AAAA", "image_format": "bmp"}}
        )
        self.assertEqual(fake.set_calls, [("t", None)] * 3)

    def test_an_inbound_clipboard_whose_image_is_not_a_string_is_malformed_and_ignored_whole(self):
        # An image that is not text makes the whole message malformed (protocol.read_clipboard),
        # so the text beside it is not kept, unlike an image that is only unreadable.
        fake = FakeClipboard()
        self.controller.clipboard = fake
        message = {"type": protocol.MSG_CLIPBOARD, "data": {"text": "t", "image": 42, "image_format": "png"}}
        self._arrives_from_a_machine_just_let_go(message)
        self.assertEqual(fake.set_calls, [])


class CursorPinningTests(unittest.TestCase):
    """Bug: on some macOS versions (seen on 27 beta)
    CGAssociateMouseAndMouseCursorPosition(False) doesn't hold, so the Mac
    cursor keeps moving even while input is redirected to Windows.
    KVMController compensates belt-and-braces: it pins the cursor location
    captured at redirect start and warps back to it on every captured mouse
    move/drag while redirecting."""

    def setUp(self):
        FakeQuartz.reset_cursor_spies()
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        bring_up(self.controller)

    def test_pin_captured_and_association_disabled_at_redirect_start(self):
        self.assertTrue(self.controller.set_redirecting(True))
        self.assertEqual(self.controller.cursor_pin_point, FakeQuartz.cursor_pin_location)
        self.assertEqual(FakeQuartz.associate_calls, [False])

    def test_warp_called_on_every_mouse_move_while_redirecting(self):
        self.controller.set_redirecting(True)
        move_event = {
            FakeQuartz.kCGMouseEventDeltaX: 4,
            FakeQuartz.kCGMouseEventDeltaY: -3,
        }
        self.controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, move_event, None)
        self.controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, move_event, None)
        self.assertEqual(FakeQuartz.warp_calls, [FakeQuartz.cursor_pin_location] * 2)

    def test_warp_called_on_mouse_drag_while_redirecting(self):
        self.controller.set_redirecting(True)
        drag_event = {
            FakeQuartz.kCGMouseEventDeltaX: 1,
            FakeQuartz.kCGMouseEventDeltaY: 1,
        }
        self.controller._event_tap_callback(
            None, FakeQuartz.kCGEventLeftMouseDragged, drag_event, None
        )
        self.assertEqual(FakeQuartz.warp_calls, [FakeQuartz.cursor_pin_location])

    def test_warp_not_called_when_local(self):
        move_event = {
            FakeQuartz.kCGMouseEventDeltaX: 4,
            FakeQuartz.kCGMouseEventDeltaY: -3,
        }
        self.controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, move_event, None)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_warp_not_called_for_key_events_while_redirecting(self):
        self.controller.set_redirecting(True)
        key_event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "a",
        }
        self.controller._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, key_event, None)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_pin_and_association_cleared_on_redirect_end(self):
        self.controller.set_redirecting(True)
        self.controller.set_redirecting(False)
        self.assertIsNone(self.controller.cursor_pin_point)
        # The way home re-associates once as the owner's move is applied and once more in
        # _return_local, which is what every other way home ends in.
        self.assertEqual(FakeQuartz.associate_calls[0], False)
        self.assertEqual(set(FakeQuartz.associate_calls[1:]), {True})

    def test_association_status_logged_once_not_every_toggle(self):
        logger = logging.getLogger("kvm-bridge-tests.cursor-assoc")
        logger.setLevel(logging.INFO)
        controller = make_controller(self.clock, logger=logger, cleanup=self.addCleanup)
        bring_up(controller)
        with self.assertLogs(logger, level="INFO") as captured:
            controller.set_redirecting(True)
            controller.set_redirecting(False)
        assoc_logs = [
            line for line in captured.output
            if "CGAssociateMouseAndMouseCursorPosition" in line
        ]
        self.assertEqual(len(assoc_logs), 1)

    def test_tap_disabled_while_redirecting_gives_the_cursor_back(self):
        # Input is forced local when macOS disables the tap, so the cursor
        # follows the hand again; it used to be re-pinned, which left the
        # pointer frozen while the keyboard already worked here.
        self.controller.set_redirecting(True)
        FakeQuartz.reset_cursor_spies()
        self.controller.event_tap = object()
        self.controller._event_tap_callback(
            None, FakeQuartz.kCGEventTapDisabledByTimeout, {}, None
        )
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.tap_enable_calls, [(self.controller.event_tap, True)])
        self.assertTrue(FakeQuartz.associate_calls)
        self.assertEqual(set(FakeQuartz.associate_calls), {True})

    def test_warp_error_logged_once_not_spammed(self):
        logger = logging.getLogger("kvm-bridge-tests.warp-error")
        logger.setLevel(logging.WARNING)

        class ErroringQuartz(FakeQuartz):
            @classmethod
            def CGWarpMouseCursorPosition(cls, point):
                cls.warp_calls.append(point)
                return 1  # non-zero: a synthetic CGError

        ErroringQuartz.reset_cursor_spies()
        controller = make_controller(self.clock, logger=logger, quartz=ErroringQuartz, cleanup=self.addCleanup)
        bring_up(controller)
        controller.set_redirecting(True)
        move_event = {
            ErroringQuartz.kCGMouseEventDeltaX: 4,
            ErroringQuartz.kCGMouseEventDeltaY: -3,
        }
        with self.assertLogs(logger, level="WARNING") as captured:
            controller._event_tap_callback(None, ErroringQuartz.kCGEventMouseMoved, move_event, None)
            controller._event_tap_callback(None, ErroringQuartz.kCGEventMouseMoved, move_event, None)
        warp_warnings = [line for line in captured.output if "CGWarpMouseCursorPosition" in line]
        self.assertEqual(len(warp_warnings), 1)
        self.assertEqual(len(ErroringQuartz.warp_calls), 2)


class OverlayGestureTests(unittest.TestCase):
    """Bug 3: the CGEventTap-based gesture path (event types 29-32) is
    best-effort and was observed to never deliver on macOS 27 beta at all.
    KVMController.handle_overlay_gesture is the counterpart entry point fed
    by the invisible overlay NSPanel's ordinary AppKit responder methods
    (see kvm_bridge_app.py's GestureOverlay/_GestureCaptureView), which is
    fully-supported API and actually receives gestures."""

    def setUp(self):
        self.clock = FakeClock()
        self.controller = make_controller(self.clock, cleanup=self.addCleanup)
        self.link = bring_up(self.controller)

    def test_overlay_gesture_translated_and_enqueued_while_redirecting(self):
        self.assertTrue(self.controller.set_redirecting(True))
        self.controller.handle_overlay_gesture(MAGNIFY_TYPE, FakeGestureEvent(magnification=0.05))
        drained = drain(self.controller)
        self.assertEqual(drained, [{"type": CHORD, "data": {"action": "zoom_in"}}])
        # Fed back through the normal outbound path, the chord reaches the
        # link in the shape the PC at its end answers to.
        for message in drained:
            self.controller._process_outbound(message)
        self.assertEqual(
            [message["type"] for message in self.link.sent],
            [protocol.MSG_KEYDOWN, protocol.MSG_SCROLL, protocol.MSG_KEYUP],
        )
        self.assertEqual([m["data"]["key"] for m in self.link.sent if "key" in m["data"]], ["ctrl", "ctrl"])

    def test_overlay_gesture_ignored_when_not_redirecting(self):
        self.controller.redirecting = False
        self.controller.handle_overlay_gesture(MAGNIFY_TYPE, FakeGestureEvent(magnification=0.05))
        self.assertTrue(self.controller.outbound.empty())

    def test_overlay_gesture_translator_exception_does_not_raise(self):
        redirect_to(self.controller)

        def boom(event_type, ns_event):
            raise RuntimeError("synthetic overlay translation failure")

        self.controller.gesture_translator.translate = boom
        # Must not raise even though the translator is broken.
        self.controller.handle_overlay_gesture(MAGNIFY_TYPE, FakeGestureEvent(magnification=0.05))
        self.assertTrue(self.controller.outbound.empty())

    def test_overlay_gesture_capture_logged_once_on_first_gesture(self):
        logger = logging.getLogger("kvm-bridge-tests.overlay-gesture-capture")
        logger.setLevel(logging.INFO)
        controller = make_controller(self.clock, logger=logger, cleanup=self.addCleanup)
        redirect_to(controller)
        with self.assertLogs(logger, level="INFO") as captured:
            controller.handle_overlay_gesture(MAGNIFY_TYPE, FakeGestureEvent(magnification=0.01))
            controller.handle_overlay_gesture(MAGNIFY_TYPE, FakeGestureEvent(magnification=0.01))
        overlay_logs = [
            line for line in captured.output if "gesture capture active (overlay)" in line
        ]
        self.assertEqual(len(overlay_logs), 1)

    def test_overlay_gesture_swipe_translated_while_redirecting(self):
        redirect_to(self.controller)
        self.controller.handle_overlay_gesture(SWIPE_TYPE, FakeGestureEvent(deltaX=1.0))
        drained = []
        while not self.controller.outbound.empty():
            drained.append(self.controller.outbound.get_nowait())
        self.assertEqual(drained, [{"type": CHORD, "data": {"action": "back"}}])


class MediaKeyWiringTests(unittest.TestCase):
    """Exercises _event_tap_callback's NSSystemDefined branch with an
    injected system_event_converter, standing in for the real AppKit
    conversion, exactly as GestureWiringTests does for gestures."""

    SYSDEFINED = media_keys.NX_SYSDEFINED_EVENT_TYPE

    def _controller(self, converter):
        return make_controller(FakeClock(), system_event_converter=converter, cleanup=self.addCleanup)

    @staticmethod
    def _data1(nx_code, down=True):
        return (nx_code << 16) | ((0x0A if down else 0x0B) << 8)

    def test_system_keys_follow_keyboard_ownership_in_both_and_mouse_only_modes(self):
        for mode in ("both", "keyboard", "mouse"):
            for code, name in media_keys.NX_KEY_NAMES.items():
                with self.subTest(mode=mode, key=name):
                    controller = self._controller(lambda event: (8, event["data1"]))
                    controller.cfg.crossing["media_policy"] = "follow"
                    controller.owner.set_input_mode(mode)
                    redirect_to(controller)
                    for down in (True, False):
                        event = {"data1": self._data1(code, down)}
                        result = controller._event_tap_callback(None, self.SYSDEFINED, event, None)
                        if mode == "mouse":
                            self.assertIs(result, event)
                            self.assertTrue(controller.outbound.empty())
                        else:
                            self.assertIsNone(result)
                            self.assertEqual(controller.outbound.get_nowait(), {
                                "type": protocol.MSG_KEYDOWN if down else protocol.MSG_KEYUP,
                                "data": {"key": name}})

    def test_selected_media_route_requires_grant_even_while_pointer_is_away(self):
        from core import key_routes
        from core.tests.responder_harness import Machine

        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                controller = self._controller(lambda event: (8, event["data1"]))
                controller.cfg.crossing["media_policy"] = "send"
                controller.owner.set_input_mode("mouse")
                redirect_to(controller)
                machine = Machine([])
                responder = machine.responder
                peer_id = protocol.id_text(PEER_ID)
                target = types.SimpleNamespace(peer_id=peer_id,
                    key_route_ready=lambda _name: allowed,
                    key_route_send=lambda name, down: sent.append((name, down)) or True)
                sent = []
                responder._key_routes = lambda: {name: peer_id for name in key_routes.MEDIA_KEYS}
                responder._key_route_links = lambda: [target]
                responder._media_keys_send_allowed = lambda: media_key_policy.permits_send(
                    controller.cfg.crossing["media_policy"])
                controller.responder = responder
                for down in (True, False):
                    event = {"data1": self._data1(0, down)}
                    result = controller._event_tap_callback(None, self.SYSDEFINED, event, None)
                    self.assertIs(result, None if allowed else event)
                self.assertEqual(sent, [("volume_up", True), ("volume_up", False)] if allowed else [])
                self.assertTrue(controller.outbound.empty())

    def test_play_pause_is_forwarded_and_swallowed(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        controller.cfg.crossing["media_policy"] = "follow"
        redirect_to(controller)
        self.assertIsNone(
            controller._event_tap_callback(None, self.SYSDEFINED, object(), None)
        )
        self.assertEqual(
            controller.outbound.get_nowait(),
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "media_play_pause"}},
        )

    def test_policy_change_still_forwards_release_of_a_media_key_already_sent(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        controller.cfg.crossing["media_policy"] = "follow"
        redirect_to(controller)
        self.assertIsNone(controller._event_tap_callback(None, self.SYSDEFINED, object(), None))
        controller.outbound.get_nowait()
        controller.cfg.crossing["media_policy"] = "local"
        event = object()
        released = self._data1(16, down=False)
        controller.system_event_converter = lambda _event: (8, released)
        self.assertIsNone(controller._event_tap_callback(None, self.SYSDEFINED, event, None))
        self.assertEqual(controller.outbound.get_nowait(),
                         {"type": protocol.MSG_KEYUP, "data": {"key": "media_play_pause"}})

    def test_media_keys_stay_local_by_default_even_while_pointer_is_away(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        redirect_to(controller)
        event = object()
        self.assertIs(controller._event_tap_callback(None, self.SYSDEFINED, event, None), event)
        self.assertTrue(controller.outbound.empty())

    def press_home(self, controller):
        controller.cfg.crossing["home_chord"] = "alt+shift+cmd+f12"
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x6F,
            "flags": (FakeQuartz.kCGEventFlagMaskCommand | FakeQuartz.kCGEventFlagMaskAlternate |
                      FakeQuartz.kCGEventFlagMaskShift),
        }
        return controller._handle_jump_key(FakeQuartz.kCGEventKeyDown, event)

    def test_home_command_returns_all_input_home(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        redirect_to(controller)
        self.assertTrue(self.press_home(controller))
        self.assertFalse(controller.redirecting)
        self.assertIsNone(controller.owner.on)

    def test_home_command_sends_home_when_another_machine_drives_this_mac(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        homes = []
        controller.receiving = True
        controller.send_peer_home = lambda: homes.append(True) or True
        self.assertTrue(self.press_home(controller))
        self.assertEqual(homes, [True])

    def test_pause_with_an_unsupported_peer_preserves_all_input_ownership(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        redirect_to(controller)
        peer = controller.owner.on
        self.assertFalse(controller.toggle_pause())
        self.assertFalse(controller.crossing_paused)
        self.assertTrue(controller.redirecting)
        self.assertEqual(controller.owner.on, peer)
        self.assertEqual(controller.owner.crossing_hold_reason, "unsupported")
        self.assertTrue(controller.outbound.empty())

    def test_pause_is_local_when_another_machine_drives_this_mac(self):
        controller = self._controller(lambda event: (8, self._data1(16)))
        homes = []
        controller.receiving = True
        controller.send_peer_home = lambda: homes.append(True) or True
        self.assertTrue(controller.toggle_pause())
        self.assertTrue(controller.crossing_paused)
        self.assertTrue(controller.receiving)
        self.assertIsNone(controller.owner.on)
        self.assertEqual(homes, [])

    def test_remote_crossing_hold_needs_confirmation_and_keeps_input_and_pressed_keys(self):
        controller = self._controller(lambda event: None)
        cap = protocol.CROSSING_HOLD_CAPABILITY
        link = controller._primary_link
        link._own_caps = frozenset({cap})
        link.up(controller, caps=(cap,))
        self.assertTrue(controller.set_redirecting(True))
        link.arrives(controller, protocol.accept_msg(controller.owner.route))
        peer = controller.owner.on
        self.assertIsNotNone(peer)
        controller._step(lambda state: state.input({"type": protocol.MSG_KEYDOWN, "data": {"key": "ctrl"}}))
        self.assertEqual(link.sent[-1], {"type": protocol.MSG_KEYDOWN, "data": {"key": "cmd"}})
        pressed = dict(controller.owner._pressed[peer])
        self.assertTrue(pressed)
        self.assertFalse(controller.toggle_pause())
        self.assertTrue(controller.owner.crossing_hold_pending)
        self.assertFalse(controller.crossing_paused)
        requests = [message for message in link.posted if message["type"] == protocol.MSG_CROSSING_HOLD]
        self.assertEqual(len(requests), 1)
        result = {"type": protocol.MSG_CROSSING_HOLD_RESULT,
                  "data": dict(requests[0]["data"], accepted=True, local_held=False)}
        link.arrives(controller, result)
        self.assertTrue(controller.crossing_paused)
        self.assertFalse(controller.owner.crossing_hold_pending)
        self.assertTrue(controller.redirecting)
        self.assertEqual(controller.owner.on, peer)
        self.assertEqual(controller.owner._pressed[peer], pressed)
        release = {"type": protocol.MSG_KEYUP, "data": {"key": "ctrl"}}
        controller._step(lambda state: state.input(release))
        self.assertEqual(link.sent[-1], {"type": protocol.MSG_KEYUP, "data": {"key": "cmd"}})
        self.assertFalse(controller.owner._pressed.get(peer))
        self.assertTrue(self.press_home(controller))
        self.assertFalse(controller.redirecting)
        self.assertIsNone(controller.owner.on)
        self.assertFalse(controller.crossing_paused)

    def test_unsupported_remote_crossing_hold_keeps_ownership_without_claiming_success(self):
        controller = self._controller(lambda event: None)
        redirect_to(controller)
        peer = controller.owner.on
        self.assertFalse(controller.toggle_pause())
        self.assertFalse(controller.crossing_paused)
        self.assertFalse(controller.owner.crossing_hold_pending)
        self.assertEqual(controller.owner.crossing_hold_reason, "unsupported")
        self.assertTrue(controller.redirecting)
        self.assertEqual(controller.owner.on, peer)

    def test_local_crossing_hold_while_receiving_keeps_the_current_driver(self):
        controller = self._controller(lambda event: None)
        homes = []
        controller.receiving = True
        controller.send_peer_home = lambda: homes.append(True) or True
        self.assertTrue(controller.toggle_pause())
        self.assertTrue(controller.crossing_paused)
        self.assertTrue(controller.receiving)
        self.assertEqual(homes, [])

    def test_home_chord_sends_home_when_another_machine_drives_this_mac(self):
        controller = self._controller(lambda event: None)
        controller.cfg.crossing["home_chord"] = "alt+shift+cmd+f12"
        homes = []
        controller.receiving = True
        controller.send_peer_home = lambda: homes.append(True) or True
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x6F,
            "flags": (FakeQuartz.kCGEventFlagMaskCommand | FakeQuartz.kCGEventFlagMaskAlternate |
                      FakeQuartz.kCGEventFlagMaskShift),
        }
        self.assertTrue(controller._handle_jump_key(FakeQuartz.kCGEventKeyDown, event))
        self.assertEqual(homes, [True])

    def test_default_home_chord_returns_input_without_a_function_key(self):
        controller = self._controller(lambda _event: None)
        bring_up(controller)
        self.assertTrue(controller.set_redirecting(True))
        flags = (FakeQuartz.kCGEventFlagMaskControl | FakeQuartz.kCGEventFlagMaskAlternate
                 | FakeQuartz.kCGEventFlagMaskShift)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x04,
                FakeQuartz.kCGKeyboardEventAutorepeat: 0, "flags": flags, "unicode": "h"}
        self.assertTrue(controller._handle_jump_key(FakeQuartz.kCGEventKeyDown, down))
        self.assertFalse(controller.redirecting)
        self.assertTrue(controller._handle_jump_key(FakeQuartz.kCGEventKeyUp, down))

    def test_media_policies_allow_only_the_selected_directions(self):
        self.assertEqual(
            [(media_key_policy.permits_send(value), media_key_policy.permits_receive(value))
             for value in ("local", "follow", "send", "receive")],
            [(False, False), (True, True), (True, False), (False, True)],
        )

    def test_media_policy_and_home_chord_are_synced_with_shortcut_settings(self):
        raw = {"trigger_key": "alt_r", "trigger_style": "double_tap", "double_tap_ms": 300,
               "crossing": {"methods": ["shortcut"], "media_policy": "receive",
                            "home_chord": "alt+shift+cmd+f12"}}
        values = settings_sync.mac_values(raw)
        self.assertNotIn("media_policy", values)
        self.assertEqual(values["home_chord"], "alt+shift+cmd+f12")
        changed = settings_sync.apply_mac(raw, {"media_policy": "send", "home_chord": "cmd+shift+f11"})
        self.assertEqual(changed["crossing"]["media_policy"], "receive")
        self.assertEqual(changed["crossing"]["home_chord"], "cmd+shift+f11")

    def test_directional_media_policy_is_inverted_for_the_peer(self):
        outgoing = {"by": "A", "stamps": {"media_policy": [1, "A"]},
                    "crossing": {"media_policy": "send", "home_chord": "cmd+shift+f11"}}
        peer = settings_sync.for_capabilities(outgoing, {"settings"}, own_id="A")
        self.assertNotIn("media_policy", peer["crossing"])
        self.assertNotIn("media_policy", peer["stamps"])
        self.assertEqual(peer["crossing"]["home_chord"], "cmd+shift+f11")
        self.assertEqual(outgoing["crossing"]["media_policy"], "send")

    def test_volume_key_up_sends_keyup(self):
        controller = self._controller(lambda event: (8, self._data1(0, down=False)))
        controller.cfg.crossing["media_policy"] = "follow"
        redirect_to(controller)
        controller._event_tap_callback(None, self.SYSDEFINED, object(), None)
        self.assertEqual(
            controller.outbound.get_nowait(),
            {"type": protocol.MSG_KEYUP, "data": {"key": "volume_up"}},
        )

    def test_brightness_system_event_is_forwarded(self):
        controller = self._controller(lambda event: (8, self._data1(3)))
        controller.cfg.crossing["media_policy"] = "follow"
        redirect_to(controller)
        self.assertIs(
            controller._event_tap_callback(None, self.SYSDEFINED, object(), None),
            None,
        )
        self.assertEqual(
            controller.outbound.get_nowait(),
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "brightness_down"}},
        )

    def test_not_redirecting_passes_through_without_converting(self):
        calls = []

        def converter(event):
            calls.append(event)
            return (8, self._data1(16))

        controller = self._controller(converter)
        controller.redirecting = False
        raw_event = object()
        self.assertIs(
            controller._event_tap_callback(None, self.SYSDEFINED, raw_event, None),
            raw_event,
        )
        self.assertEqual(calls, [])

    def test_failed_conversion_passes_through_rather_than_disconnecting(self):
        def converter(event):
            raise RuntimeError("boom")

        controller = self._controller(converter)
        redirect_to(controller)
        raw_event = object()
        self.assertIs(
            controller._event_tap_callback(None, self.SYSDEFINED, raw_event, None),
            raw_event,
        )
        self.assertTrue(controller.redirecting)


class GestureWiringTests(unittest.TestCase):
    """Exercises _event_tap_callback's gesture branch with an injected
    gesture_event_converter, standing in for the real AppKit conversion.
    Never touches AppKit/Quartz gesture APIs, matching how the rest of this
    file fakes Quartz."""

    def setUp(self):
        self.clock = FakeClock()

    def _controller(self, converter):
        return make_controller(self.clock, gesture_event_converter=converter, cleanup=self.addCleanup)

    def test_gesture_while_redirecting_is_translated_enqueued_and_swallowed(self):
        controller = self._controller(lambda event: FakeGestureEvent(deltaX=1.0))
        link = bring_up(controller)
        self.assertTrue(controller.set_redirecting(True))
        returned = controller._event_tap_callback(None, SWIPE_TYPE, object(), None)
        self.assertIsNone(returned)
        drained = drain(controller)
        self.assertEqual(drained, [{"type": CHORD, "data": {"action": "back"}}])
        # Fed back through the normal outbound path, the chord reaches the
        # link in the shape the PC at its end answers to.
        for message in drained:
            controller._process_outbound(message)
        self.assertEqual(link.sent, [
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "alt"}},
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "left"}},
            {"type": protocol.MSG_KEYUP, "data": {"key": "left"}},
            {"type": protocol.MSG_KEYUP, "data": {"key": "alt"}},
        ])

    def test_gesture_while_not_redirecting_is_passed_through_untouched(self):
        calls = []

        def converter(event):
            calls.append(event)
            return FakeGestureEvent(deltaX=1.0)

        controller = self._controller(converter)
        controller.redirecting = False
        raw_event = object()
        returned = controller._event_tap_callback(None, SWIPE_TYPE, raw_event, None)
        self.assertIs(returned, raw_event)
        self.assertTrue(controller.outbound.empty())
        # "Passed through untouched" means conversion is never even
        # attempted while not redirecting.
        self.assertEqual(calls, [])

    def test_gesture_conversion_failure_passes_through_and_capture_continues(self):
        def converter(event):
            raise RuntimeError("synthetic AppKit failure")

        controller = self._controller(converter)
        redirect_to(controller)
        raw_event = object()
        returned = controller._event_tap_callback(None, SWIPE_TYPE, raw_event, None)
        self.assertIs(returned, raw_event)
        self.assertTrue(controller.outbound.empty())
        # Fail open: a broken conversion must not force a full disconnect.
        self.assertTrue(controller.redirecting)
        # An ordinary keyboard event right afterwards proves capture as a
        # whole is unaffected by the failed gesture conversion.
        key_event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x00,
            FakeQuartz.kCGKeyboardEventAutorepeat: 0,
            "unicode": "a",
        }
        keyboard_returned = controller._event_tap_callback(
            None, FakeQuartz.kCGEventKeyDown, key_event, None
        )
        self.assertIsNone(keyboard_returned)
        self.assertEqual(
            controller.outbound.get_nowait(),
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "a", "us": "a"}},
        )

    def test_swipe_while_redirecting_is_translated_and_swallowed(self):
        controller = self._controller(lambda event: FakeGestureEvent(deltaX=1.0))
        redirect_to(controller)
        returned = controller._event_tap_callback(None, SWIPE_TYPE, object(), None)
        self.assertIsNone(returned)
        drained = []
        while not controller.outbound.empty():
            drained.append(controller.outbound.get_nowait())
        self.assertEqual(drained, [{"type": CHORD, "data": {"action": "back"}}])

    def test_gesture_capture_active_logged_once_on_first_success(self):
        logger = logging.getLogger("kvm-bridge-tests.gesture-capture")
        logger.setLevel(logging.INFO)
        controller = make_controller(
            self.clock, logger=logger, cleanup=self.addCleanup,
            gesture_event_converter=lambda event: FakeGestureEvent(magnification=0.01),
        )
        redirect_to(controller)
        with self.assertLogs(logger, level="INFO") as captured:
            # 0.01 stays below the 0.05 zoom step both times, so no
            # keydown/scroll/keyup messages are emitted at all -- the log
            # must still fire, since it only proves a gesture event arrived
            # and converted, not that it produced output.
            controller._event_tap_callback(None, SWIPE_TYPE, object(), None)
            controller._event_tap_callback(None, SWIPE_TYPE, object(), None)
        active_logs = [line for line in captured.output if "gesture capture active" in line]
        self.assertEqual(len(active_logs), 1)
        self.assertTrue(controller.outbound.empty())




class DockControlWiringTests(unittest.TestCase):
    """The tap's type-30 event is a system swipe (DockControl), read through
    an injected dock_event_reader standing in for the private CGEvent
    fields. While redirecting it is always swallowed, so Mission Control
    and Spaces stay shut on the Mac; classified or not."""

    def _controller(self, reader):
        return make_controller(FakeClock(), dock_event_reader=reader, macos_major=26, cleanup=self.addCleanup)

    def _ended(self, motion, progress):
        return types.SimpleNamespace(hid=23, motion=motion, phase=4, progress=progress, velocity=0.0)

    def test_swipe_up_while_redirecting_becomes_one_gesture_message_and_is_swallowed(self):
        controller = self._controller(lambda event: self._ended(motion=2, progress=-0.4))
        redirect_to(controller)
        returned = controller._event_tap_callback(None, DOCK_CONTROL_TYPE, object(), None)
        self.assertIsNone(returned)
        self.assertEqual(controller.outbound.get_nowait(), protocol.gesture_msg("swipe_up"))
        self.assertTrue(controller.outbound.empty())

    def test_dock_event_while_not_redirecting_is_passed_through_unread(self):
        calls = []

        def reader(event):
            calls.append(event)
            return self._ended(motion=2, progress=-0.4)

        controller = self._controller(reader)
        controller.redirecting = False
        raw_event = object()
        self.assertIs(controller._event_tap_callback(None, DOCK_CONTROL_TYPE, raw_event, None), raw_event)
        self.assertEqual(calls, [])
        self.assertTrue(controller.outbound.empty())

    def test_unreadable_dock_event_is_still_swallowed_and_capture_continues(self):
        def reader(event):
            raise RuntimeError("synthetic field failure")

        controller = self._controller(reader)
        redirect_to(controller)
        self.assertIsNone(controller._event_tap_callback(None, DOCK_CONTROL_TYPE, object(), None))
        self.assertTrue(controller.outbound.empty())
        self.assertTrue(controller.redirecting)


class Type29GestureWiringTests(unittest.TestCase):
    def test_zoom_fields_are_translated_and_swallowed_while_redirecting(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        redirect_to(controller)
        raw_event = {110: 8, 113: 0.06, 132: 2}

        returned = controller._event_tap_callback(None, GESTURE_TYPE, raw_event, None)

        self.assertIsNone(returned)
        self.assertEqual(controller.outbound.get_nowait(), {"type": CHORD, "data": {"action": "zoom_in"}})
        self.assertTrue(controller.outbound.empty())

    def test_type29_scroll_subtype_passes_through_unchanged(self):
        controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        redirect_to(controller)
        raw_event = {110: 6, 113: 0.5, 132: 2}

        self.assertIs(controller._event_tap_callback(None, GESTURE_TYPE, raw_event, None), raw_event)
        self.assertTrue(controller.outbound.empty())


class CrossingWiringTests(unittest.TestCase):
    """The engine is exercised in test_crossing.py; these prove the bridge
    feeds it the right things at the right moment and acts on the answer."""

    BOUNDS = (0, 0, 1728, 1117)

    def setUp(self):
        FakeQuartz.reset_cursor_spies()
        self.clock = FakeClock()
        self.feedback = []
        self.controller = self._controller(crossing_config(PAIRED_TOKEN))

    def _controller(self, cfg):
        controller = WakingController(
            cfg, logger=quiet_logger(), quartz=FakeQuartz, clock=self.clock,
            clipboard=FakeClipboard("copied here"), link_factory=FakeLink,
            desktop_bounds=lambda: self.BOUNDS,
        )
        self.addCleanup(stop_controller, controller)
        self.link = bring_up(controller)
        self.link.posted.clear()
        controller.on_crossing = lambda kind, step: self.feedback.append((kind, step))
        return controller

    def _move(self, x, y, dx, dy=0, event_type=FakeQuartz.kCGEventMouseMoved):
        event = {
            "location": (x, y),
            FakeQuartz.kCGMouseEventDeltaX: dx,
            FakeQuartz.kCGMouseEventDeltaY: dy,
        }
        self.clock.value += 0.01
        return event, self.controller._event_tap_callback(None, event_type, event, None)

    def _push(self, times, x=1727.0, y=558.0, dx=30, dy=0, event_type=FakeQuartz.kCGEventMouseMoved):
        returned = None
        for _ in range(times):
            event, returned = self._move(x, y, dx, dy, event_type)
            if self.controller.redirecting:
                break
        return event, returned

    def _focuses(self):
        return [message for message in self.link.posted if message["type"] == protocol.MSG_FOCUS]

    def _own(self):
        return protocol.read_id(protocol.id_text(self.controller.identity()["id"]))

    def _install_internal_crossing(self):
        from crossing import CrossingEngine, Ways

        self.controller.crossing = CrossingEngine(
            resistance_px=20,
            ways=[Ways(None, frozenset({"edge"}), "right", frozenset(), "top_right",
                       "0", "peer-display", "left")],
        )
        self.controller._displays_cache = [(0, 0, 100, 100), (100, 0, 200, 100)]
        self.controller._displays_at = self.clock.value
        self.controller._bounds_cache = (0, 0, 200, 100)
        self.controller._bounds_at = self.clock.value

    def test_drag19_opt_in_trace_reports_the_left_edge_gates_and_owner_reply(self):
        from crossing import CrossingEngine, Ways

        self.controller.crossing = CrossingEngine(
            resistance_px=20,
            ways=[Ways(None, frozenset({"edge"}), "left", frozenset(), "top_left")],
        )
        records = []

        def record(*args):
            if args and args[0] == "DRAG19 crossing trace: %s":
                records.append(args[1])

        with mock.patch.object(self.controller.logger, "info", side_effect=record):
            self._move(500, 558, -30)
        self.assertEqual(records, [], "the trace stays off until DRAG19 opts in")

        self.controller._drag19_trace_until = self.clock.value + 60
        self.controller._drag19_trace_moves = 24
        with mock.patch.object(self.controller.logger, "info", side_effect=record):
            for _ in range(8):
                event = {
                    "location": (0, 558),
                    FakeQuartz.kCGMouseEventDeltaX: -30,
                    FakeQuartz.kCGMouseEventDeltaY: 0,
                    FakeQuartz.kCGEventSourceUserData: 0xD19,
                }
                self.clock.value += 0.01
                returned = self.controller._event_tap_callback(
                    None, FakeQuartz.kCGEventMouseMoved, event, None)
                if self.controller.redirecting:
                    break

        reasons = [record["reason"] for record in records]
        for reason in ("tap_entry", "pre_crossing_gates", "target_selection",
                       "crossing_step", "ownership_request_reply", "tap_return"):
            self.assertIn(reason, reasons)
        entry = next(record for record in records if record["reason"] == "tap_entry")
        self.assertEqual(entry["mark"], 0xD19)
        self.assertEqual(entry["position"], (0, 558))
        self.assertEqual(entry["delta"], (-30.0, 0.0))
        target = next(record for record in records if record["reason"] == "target_selection")
        self.assertEqual(target["selected_edge"], "left")
        reply = next(record for record in records if record["reason"] == "ownership_request_reply")
        self.assertEqual(reply["request"], "set_redirecting")
        self.assertTrue(reply["reply"])
        self.assertIn("owner_on", reply)
        self.assertTrue(reply["redirecting"])

        from windows_input import WindowsInput

        self.controller.driver = "synthetic-driver"
        self.controller.receiving = True
        self.controller._drag19_pending_owner_request = {
            "request": "send_peer_home", "owner_peer": "synthetic-driver",
            "peer": "synthetic-target", "edge": "left", "trace_id": 7,
            "event": {"type": FakeQuartz.kCGEventMouseMoved, "mark": 0xD19,
                      "position": (0, 558), "delta": (-30.0, 0.0)},
        }
        self.controller.set_receiving = mock.Mock(
            side_effect=lambda value: setattr(self.controller, "receiving", bool(value)))
        input_server = types.SimpleNamespace(_receive_awake=mock.Mock(), _controller=self.controller)
        records.clear()
        with mock.patch.object(self.controller.logger, "info", side_effect=record):
            WindowsInput._on_owner(input_server, None)
        owner_reply = next(record for record in records if record["reason"] == "owner_request_reply")
        self.assertEqual(owner_reply["reply"], "owner_transition_to_home")
        self.assertEqual(owner_reply["trace_id"], 7)
        self.assertEqual(owner_reply["event"]["mark"], 0xD19)
        self.assertFalse(owner_reply["receiving"])

        self.controller.set_redirecting(False)
        self.controller._drag19_trace_until = self.clock.value + 60
        self.controller.crossing_paused = True
        records.clear()
        with mock.patch.object(self.controller.logger, "info", side_effect=record):
            event = {
                "location": (0, 558),
                FakeQuartz.kCGMouseEventDeltaX: -30,
                FakeQuartz.kCGMouseEventDeltaY: 0,
                FakeQuartz.kCGEventSourceUserData: 0xD19,
            }
            self.controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None)
        self.assertIn("crossing_or_drawing_hold", [record["reason"] for record in records])

    def test_drag19_left_edge_gate_reasons_log_only_during_the_trace_window(self):
        from contextlib import ExitStack
        from core import return_edge
        from bridge import feature_flags

        def no_change(_controller, _stack):
            pass

        def input_ownership(controller, _stack):
            controller.redirecting = True
            controller.owner.input_mode = "keyboard"

        def home_hold(controller, _stack):
            controller.home_hold.motion(self.clock.value + 1)

        def crossing_hold(controller, _stack):
            controller.drawing_hold = True

        def display_handled(controller, stack):
            stack.enter_context(mock.patch.object(feature_flags, "VM_DISPLAY_ENABLED", True))
            stack.enter_context(mock.patch.object(controller, "_handle_display_peer_mouse", return_value=True))

        def no_active(controller, _stack):
            controller.redirecting = True
            controller.owner.input_mode = "both"
            controller.crossing.ways = []

        def cursor_failure(_controller, stack):
            stack.enter_context(mock.patch.object(FakeQuartz, "CGEventGetLocation",
                                                  side_effect=RuntimeError("synthetic cursor failure")))

        def display_peer_screen(controller, stack):
            stack.enter_context(mock.patch.object(feature_flags, "VM_DISPLAY_ENABLED", True))
            stack.enter_context(mock.patch.object(controller, "_handle_display_peer_mouse", return_value=False))
            controller._display_peer_result = {"routes": [{"host_display": "0"}]}
            stack.enter_context(mock.patch.object(controller, "_current_displays", return_value=[(0, 0, 100, 100)]))

        def local_action(controller, stack):
            controller.local_actions = types.SimpleNamespace(
                enabled=True, cancel=mock.Mock(), motion=mock.Mock(return_value=(True, False)))
            stack.enter_context(mock.patch.object(controller.local_actions_backend, "displays", return_value={}))
            stack.enter_context(mock.patch("bridge.local_actions_mac.motion_origin", return_value=(0, 0)))

        def two_screens(controller, stack):
            stack.enter_context(mock.patch.object(controller, "_current_displays",
                                                  return_value=[(0, 0, 100, 100), (100, 0, 200, 100)]))

        def local_screen_return(controller, stack):
            two_screens(controller, stack)
            controller.crossing.ways = []
            outcome = types.SimpleNamespace(action=return_edge.HOLD, position=(1, 50), display=None,
                                            edge="left", pressure=1.0)
            stack.enter_context(mock.patch.object(controller.local_screens, "feed", return_value=outcome))

        def peer_not_ready(controller, stack):
            # With one display the earlier no-active-crossing gate wins.
            two_screens(controller, stack)
            controller._peers_up.clear()

        def crossing_exception(controller, stack):
            stack.enter_context(mock.patch.object(controller.crossing, "feed",
                                                  side_effect=RuntimeError("synthetic crossing failure")))

        scenarios = (
            ("input_ownership_mode", FakeQuartz.kCGEventMouseMoved, input_ownership),
            ("home_hold", FakeQuartz.kCGEventMouseMoved, home_hold),
            ("crossing_or_drawing_hold", FakeQuartz.kCGEventMouseMoved, crossing_hold),
            ("not_movement", FakeQuartz.kCGEventLeftMouseDown, no_change),
            ("display_peer_handled", FakeQuartz.kCGEventMouseMoved, display_handled),
            ("no_active_crossing_or_action", FakeQuartz.kCGEventMouseMoved, no_active),
            ("cursor_read_failed", FakeQuartz.kCGEventMouseMoved, cursor_failure),
            ("display_peer_screen", FakeQuartz.kCGEventMouseMoved, display_peer_screen),
            ("local_action", FakeQuartz.kCGEventMouseMoved, local_action),
            ("local_screen_return_edge", FakeQuartz.kCGEventMouseMoved, local_screen_return),
            ("peer_not_ready_or_edge_unarmed", FakeQuartz.kCGEventMouseMoved, peer_not_ready),
            ("crossing_exception", FakeQuartz.kCGEventMouseMoved, crossing_exception),
        )

        for expected, event_type, configure in scenarios:
            with self.subTest(gate=expected):
                for enabled in (True, False):
                    controller = self._controller(crossing_config(PAIRED_TOKEN))
                    controller._drag19_trace_until = self.clock.value + 60 if enabled else 0
                    controller._drag19_trace_sample = enabled
                    event = {"location": (0, 50), FakeQuartz.kCGMouseEventDeltaX: -30,
                             FakeQuartz.kCGMouseEventDeltaY: 0}
                    self.clock.value += 0.01
                    records = []

                    def record(*args):
                        if args and args[0] == "DRAG19 crossing trace: %s":
                            records.append(args[1])

                    with ExitStack() as stack:
                        configure(controller, stack)
                        with mock.patch.object(controller.logger, "info", side_effect=record):
                            controller._handle_local_mouse(event_type, event)
                    logged = [item["reason"] for item in records]
                    if enabled:
                        self.assertIn(expected, logged, logged)
                    else:
                        self.assertEqual(logged, [], logged)

    def test_first_internal_seam_event_is_warped_to_the_source_display(self):
        self._install_internal_crossing()

        event, returned = self._move(105, 50, 10)

        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        self.assertGreater(self.controller.crossing.pressure, 0)
        self.assertFalse(self.controller.redirecting)

    def test_paused_seams_pass_through_and_offline_peers_leave_local_resistance(self):
        self._install_internal_crossing()
        self.controller.crossing_paused = True
        event, returned = self._move(105, 50, 10)
        self.assertIs(returned, event)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertEqual(self.controller.crossing.pressure, 0.0)

        self.controller.crossing_paused = False
        self.controller._peers_up.clear()
        self.assertFalse(self.controller.cfg.crossing["own_screens_resistance"])
        event, returned = self._move(105, 50, 10)
        self.assertIs(returned, event)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertEqual(self.controller.crossing.pressure, 0.0)

        self.controller.cfg.crossing["own_screens_resistance"] = True
        self.controller._local_screens_pointer = None
        event, returned = self._move(105, 50, 10)
        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self._focuses(), [])
        self.assertEqual(self.controller.crossing.pressure, 0.0)

    def _start_without_workers(self):
        with mock.patch("bridge.threading.Thread") as worker:
            self.controller.start()
        worker.return_value.start.assert_called()

    def test_start_releases_a_preexisting_visit_and_shows_the_pointer(self):
        self.assertTrue(self.controller.set_redirecting(True))
        with mock.patch.object(FakeQuartz, "CGDisplayShowCursor", return_value=0) as show:
            self._start_without_workers()
        show.assert_called_once()
        self.assertFalse(self.controller.owner.away)
        self.assertFalse(self.controller.redirecting)
        self.assertIsNone(self.controller.cursor_pin_point)
        self.assertTrue(FakeQuartz.associate_calls[-1])

    def test_login_with_pointer_parked_at_edge_waits_for_local_motion_inside(self):
        self._start_without_workers()
        # The first movement can be minutes after capture started, after a link refresh.
        self.clock.value += 325
        self.controller.crossing = self.controller._crossing_engine()
        self._move(850, 558, 0)
        event, returned = self._push(12)
        self.assertIs(returned, event)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertEqual(FakeQuartz.associate_calls, [True])
        self.assertIsNone(self.controller.cursor_pin_point)
        self.assertFalse(self.controller.owner.away)
        self.assertEqual(self._focuses(), [])
        self._move(1600, 558, -127)
        self._push(12)
        self.assertTrue(self.controller.redirecting)

    def test_shortcut_home_does_not_recross_from_the_parked_edge(self):
        self._push(12)
        self.assertTrue(self.controller.set_redirecting(False))
        FakeQuartz.reset_cursor_spies()
        self.clock.value += 0.22
        event, returned = self._push(12)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self._move(1600, 558, -127)
        self._push(12)
        self.assertTrue(self.controller.redirecting)

    def test_local_resistance_warp_restores_hardware_motion(self):
        self._push(2)
        self.assertTrue(FakeQuartz.warp_calls)
        self.assertEqual(FakeQuartz.associate_calls, [True])
        event, returned = self._move(1726, 558, -1)
        self.assertIs(returned, event)
        event, returned = self._move(1726, 565, 0, 7)
        self.assertIs(returned, event)
        self.assertEqual(len(FakeQuartz.warp_calls), 1)

    def test_peer_return_stays_local_at_edge_after_timed_grace(self):
        self.assertTrue(self.controller.set_redirecting(True))
        self.link.arrives(self.controller, protocol.switch_v6(1, self._own(), "right", 0.5))
        self.assertTrue(FakeQuartz.associate_calls[-1])
        FakeQuartz.reset_cursor_spies()
        self.clock.value += 0.52
        event, returned = self._push(12)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_movement_away_from_the_edge_passes_through(self):
        event, returned = self._move(800.0, 500.0, 30)
        self.assertIs(returned, event)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertFalse(self.controller.redirecting)

    def test_confirmed_file_crosses_after_a_held_drag_enter_at_the_inset_edge(self):
        native = self.controller.file_drag = mock.Mock()
        native.capture.return_value = False
        native.service.capable.side_effect = lambda peer: peer == PEER_ID
        event, returned = self._move(1727, 558, 24, event_type=FakeQuartz.kCGEventLeftMouseDragged)
        self.assertIs(returned, event)
        self.assertEqual(event["location"], (1726, 558))
        self.assertEqual(FakeQuartz.warp_calls, [(1726, 558)])
        native.cross.assert_not_called()
        self.controller.file_drag_captured()
        self.controller.file_drag_captured()
        native.cross.assert_called_once_with(protocol.id_text(PEER_ID), "left", 0.5, None, None)
        self.assertEqual([kind for kind, _step in self.feedback], ["cross"])

    def test_pushing_the_edge_swallows_and_warps_then_crosses_with_the_offset(self):
        self._move(1727.0, 558.0, 30)
        event, returned = self._move(1727.0, 558.0, 30)
        self.assertIsNone(returned, "the push is swallowed")
        self.assertEqual(FakeQuartz.warp_calls, [(1727.0, 558.0)])
        self.assertFalse(self.controller.redirecting)
        _event, returned = self._push(10)
        self.assertIsNone(returned)
        self.assertTrue(self.controller.redirecting)
        self.assertEqual(
            self._focuses(),
            [protocol.focus_v6(1, PEER_ID, edge="left", offset=0.5, resistance_px=120, reach=[])],
        )
        kinds = [kind for kind, _ in self.feedback]
        self.assertEqual(kinds[-1], "cross")
        self.assertEqual(kinds.count("tick"), 3)

    def test_a_machine_that_just_refused_is_not_pushed_at_until_its_back_off_ends(self):
        # A push that cannot take it must not pin the pointer and glow as if it would.
        self._push(12)
        self.link.arrives(self.controller, protocol.refuse_msg(self.controller.owner.route, "owned"))
        self.assertFalse(self.controller.redirecting)
        self.feedback.clear()
        FakeQuartz.reset_cursor_spies()
        event, returned = self._move(1727.0, 558.0, 30)
        event, returned = self._move(1727.0, 558.0, 30)
        self.assertIs(returned, event)
        self.assertEqual((FakeQuartz.warp_calls, self.feedback), ([], []))

    def test_this_macs_own_push_while_windows_drives_sends_the_pc_home_and_crosses(self):
        # Regression: this Mac's trackpad could not push back while the PC drove it. The push
        # itself is let through; this Mac's input follows once the PC's has let go.
        sent_home = []
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        for _ in range(10):
            _event, returned = self._move(1727.0, 558.0, 30)
            if sent_home:
                break
        self.assertIs(returned, _event)
        self.assertEqual(sent_home, [True])
        self.assertFalse(self.controller.redirecting)
        self.controller.set_receiving(False)
        waiting.until(lambda: self.controller.redirecting)
        self.assertTrue(self.controller.redirecting)
        focus = self._focuses()[0]["data"]
        self.assertEqual((focus["target"], focus["edge"], focus["offset"]), (protocol.id_text(PEER_ID), "left", 0.5))
        self.assertEqual(self.feedback[-1][0], "cross")

    def test_the_pcs_own_moves_never_push_while_it_drives(self):
        sent_home = []
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: sent_home.append(True) or True
        for _ in range(10):
            event = {
                "location": (1727.0, 558.0),
                FakeQuartz.kCGMouseEventDeltaX: 30,
                FakeQuartz.kCGMouseEventDeltaY: 0,
                FakeQuartz.kCGEventSourceUserData: INJECTED_MARK,
            }
            self.assertIs(self.controller._event_tap_callback(None, FakeQuartz.kCGEventMouseMoved, event, None), event)
        self.assertEqual(sent_home, [])
        self.assertTrue(self.controller.receiving)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_a_click_resets_this_macs_push_while_windows_drives(self):
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: True
        self._push(3)
        self.assertGreater(self.controller.crossing.pressure, 0)
        event = {"location": (1727.0, 558.0)}
        self.assertIs(self.controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, event, None), event)
        self.assertEqual(self.controller.crossing.pressure, 0)

    def test_no_crossing_while_windows_drives_and_cannot_be_reached(self):
        self.controller.receiving = True
        self.controller.send_peer_home = lambda: False
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertTrue(self.controller.receiving)
        self.assertFalse(self.controller.redirecting)

    def test_no_crossing_while_disconnected(self):
        self.link.down(self.controller)
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_no_crossing_while_a_button_is_held(self):
        event, returned = self._push(10, event_type=FakeQuartz.kCGEventLeftMouseDragged)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)

    def test_a_mouse_button_resets_the_push(self):
        self._push(3)
        self.assertGreater(self.controller.crossing.pressure, 0)
        event = {"location": (1727.0, 558.0)}
        returned = self.controller._event_tap_callback(None, FakeQuartz.kCGEventLeftMouseDown, event, None)
        self.assertIs(returned, event)
        self.assertEqual(self.controller.crossing.pressure, 0)

    def test_shortcut_only_leaves_the_edge_alone(self):
        self.controller = self._controller(crossing_config(PAIRED_TOKEN, methods=["shortcut"]))
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)

    def test_a_failure_in_the_crossing_path_returns_the_event_and_disarms(self):
        self.controller.desktop_bounds = lambda: (_ for _ in ()).throw(RuntimeError("no displays"))
        self.controller._bounds_cache = None
        event, returned = self._move(1727.0, 558.0, 30)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertTrue(self.controller._crossing_failed)
        event, returned = self._move(1727.0, 558.0, 30)
        self.assertIs(returned, event)
        self.controller.update_config(crossing_config(PAIRED_TOKEN))
        self.assertFalse(self.controller._crossing_failed)

    def test_a_failed_cursor_read_skips_that_event_without_disabling_crossing(self):
        original = FakeQuartz.__dict__["CGEventGetLocation"]
        reads = iter([PermissionError("access denied"), PermissionError("access denied")])

        def cursor_position(_quartz, event):
            try:
                result = next(reads)
            except StopIteration:
                return event.get("location", FakeQuartz.cursor_pin_location)
            raise result

        FakeQuartz.CGEventGetLocation = classmethod(cursor_position)
        self.addCleanup(setattr, FakeQuartz, "CGEventGetLocation", original)
        with mock.patch.object(self.controller.logger, "warning") as warning, \
                mock.patch.object(self.controller.logger, "exception") as error:
            for _ in range(2):
                event, returned = self._move(1727.0, 558.0, 30)
                self.assertIs(returned, event)
                self.assertFalse(self.controller.redirecting)
                self.assertFalse(self.controller._crossing_failed)
            self.assertEqual(warning.call_count, 1)
            error.assert_not_called()
            _event, returned = self._push(10)
            self.assertFalse(self.controller._cursor_read_error_logged)
            error.assert_not_called()

        self.assertIsNone(returned)
        self.assertTrue(self.controller.redirecting)
        self.assertEqual(warning.call_count, 1)

    def test_a_passing_failure_in_the_crossing_path_heals_by_itself(self):
        self.controller.desktop_bounds = lambda: (_ for _ in ()).throw(RuntimeError("no displays"))
        self.controller._bounds_cache = None
        self._move(1727.0, 558.0, 30)
        self.assertTrue(self.controller._crossing_failed)
        self.controller.desktop_bounds = lambda: self.BOUNDS
        self.controller._bounds_cache = None
        self.clock.value += CROSSING_RETRY_SECONDS
        _event, returned = self._push(10)
        self.assertIsNone(returned)
        self.assertTrue(self.controller.redirecting)

    def test_applying_settings_keeps_the_link(self):
        link = self.controller._primary_link
        self.controller.apply_settings(crossing_config(PAIRED_TOKEN, resistance_px=40, methods=["shortcut", "notch"]))
        self.assertIs(self.controller._primary_link, link)
        self.assertTrue(link.live())
        self.assertEqual(link.dropped, [])
        self.assertFalse(link.stopped)
        self.assertEqual(self.controller.crossing.resistance_px, 40)

    def test_shortcut_switch_takes_with_no_position_and_shows_no_arrival(self):
        self.controller.set_redirecting(True)
        self.assertEqual(self._focuses(), [protocol.focus_v6(1, PEER_ID, resistance_px=120, reach=[])])
        self.assertEqual(self.feedback, [])

    def test_notch_crossing_sends_a_return_stretch_and_its_return_lands_at_the_notch(self):
        self.controller.apply_settings(crossing_config(PAIRED_TOKEN, methods=["shortcut", "notch"]))
        self.controller.notch_range = (770, 960)
        self.controller.notch_depth = 32
        self._push(12, x=860, y=0, dx=0, dy=-30)
        self.assertTrue(self.controller.redirecting)
        focus = self._focuses()[-1]
        self.assertEqual(focus["data"]["notch_return"], [770 / 1728, 960 / 1728])
        FakeQuartz.reset_cursor_spies()
        self.link.arrives(self.controller, protocol.switch_v6(
            focus["data"]["route"], self._own(), "top", 0.5, notch_return=True))
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.feedback[-1][1].via, "notch")
        x, y = FakeQuartz.warp_calls[-1]
        self.assertTrue(770 <= x <= 960)
        self.assertGreater(y, 32)

    def test_display_crossing_through_the_app_controller_keeps_its_return_zone(self):
        return_zone = {
            "peer": protocol.id_text(self._own()), "kind": "edge", "display": "0",
            "side": "left", "target_display": "1", "target_side": "right",
            "contact_span": [0.0, 1.0], "target_span": [0.25, 0.75],
        }
        self.assertTrue(self.controller.set_redirecting(
            True, edge="left", offset=0.5, peer=protocol.id_text(PEER_ID),
            display="0", side="left", display_peer=return_zone))
        focus = self._focuses()[-1]
        self.assertEqual(focus["data"]["display_peer"], return_zone)
        parsed = protocol.read_focus(focus, PEER_ID)
        self.assertFalse(parsed["malformed"])
        self.assertEqual(parsed["display_peer"], return_zone)

    def test_inbound_switch_returns_input_and_lands_the_pointer(self):
        self.controller.set_redirecting(True)
        taken = len(self.link.posted)
        FakeQuartz.reset_cursor_spies()
        self.link.arrives(self.controller, protocol.switch_v6(1, self._own(), "right", 0.5))
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [(1725.0, 558.0)])
        self.assertEqual([m["type"] for m in self.link.posted[taken:]], [protocol.MSG_FOCUS])
        self.assertEqual(self.feedback[-1][0], "arrive")
        # Where it landed, for the arrival effect.
        self.assertEqual((self.feedback[-1][1].mac_edge, self.feedback[-1][1].pin), ("right", (1725.0, 558.0)))

    def test_inbound_switch_without_a_position_still_returns_input(self):
        self.controller.set_redirecting(True)
        FakeQuartz.reset_cursor_spies()
        self.link.arrives(self.controller, protocol.switch_v6(1, self._own()))
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertIsNone(self.feedback[-1][1].pin)

    def _kinds(self):
        return [kind for kind, _step in self.feedback]

    def test_the_shortcut_home_reports_where_the_pointer_is(self):
        self.controller.set_redirecting(True)
        self.feedback.clear()
        self.controller.set_redirecting(False)
        self.assertEqual(self._kinds(), ["home"])
        self.assertEqual(self.feedback[0][1].pin, FakeQuartz.cursor_pin_location)

    def test_a_crossing_home_reports_only_its_own_arrival(self):
        self.controller.set_redirecting(True)
        self.feedback.clear()
        self.link.arrives(self.controller, protocol.switch_v6(1, self._own(), "right", 0.5))
        self.assertEqual(self._kinds(), ["arrive"])

    def test_the_pc_sending_input_home_by_its_switch_reports_it_once(self):
        self.controller.set_redirecting(True)
        self.feedback.clear()
        self.link.arrives(self.controller, protocol.switch_v6(1, self._own()))
        self.assertEqual(self._kinds(), ["arrive"])

    def test_the_pc_taking_this_mac_over_is_not_a_switch_home(self):
        self.controller.set_redirecting(True)
        self.feedback.clear()
        self.controller.set_receiving(True)
        self.assertNotIn("home", self._kinds())

    def test_a_left_press_held_across_the_handover_back_remembers_the_drag_board_without_polling(self):
        self.controller.file_drag = mock.Mock()
        self.controller.set_receiving(True)
        self.controller._shake_presses[("button", "left")] = 1
        with mock.patch.object(self.controller, "_shake_reconcile_input_state"):
            self.controller.set_receiving(False)
        self.controller.file_drag.prepare.assert_called_once()
        self.controller.file_drag.wake.assert_not_called()

    def test_a_dropped_link_shows_nothing(self):
        self.controller.set_redirecting(True)
        self.feedback.clear()
        self.controller._connection_failed("Windows stopped responding")
        self.assertEqual(self._kinds(), [])

    def test_switching_home_while_already_home_shows_nothing(self):
        self.controller.set_redirecting(False)
        self.assertEqual(self._kinds(), [])

    def test_inbound_switch_to_an_unknown_target_is_ignored(self):
        self.controller.set_redirecting(True)
        self.link.arrives(self.controller, protocol.switch_v6(1, OTHER_ID, "right", 0.5))
        self.assertTrue(self.controller.redirecting)

    def test_hold_style_redirects_only_while_the_key_is_down(self):
        cfg = crossing_config(PAIRED_TOKEN)
        cfg.trigger_style = "hold"
        self.controller = self._controller(cfg)
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        self.assertIsNone(self.controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, down, None))
        self.assertTrue(self.controller.redirecting)
        settle(self.controller)
        self.assertIsNone(self.controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, up, None))
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(
            self.link.types(),
            [protocol.MSG_FOCUS, protocol.MSG_CLIPBOARD, protocol.MSG_FOCUS],
        )

    def test_default_desktop_bounds_is_the_union_of_every_display(self):
        class DisplayQuartz(FakeQuartz):
            @staticmethod
            def CGGetActiveDisplayList(limit, displays, count):
                return 0, [1, 2], 2

            @staticmethod
            def CGDisplayBounds(display):
                rects = {
                    1: types.SimpleNamespace(
                        origin=types.SimpleNamespace(x=0.0, y=0.0),
                        size=types.SimpleNamespace(width=1728.0, height=1117.0),
                    ),
                    2: types.SimpleNamespace(
                        origin=types.SimpleNamespace(x=1728.0, y=-300.0),
                        size=types.SimpleNamespace(width=1920.0, height=1080.0),
                    ),
                }
                return rects[display]

        controller = make_controller(self.clock, crossing_config(PAIRED_TOKEN), quartz=DisplayQuartz, desktop_bounds=None, cleanup=self.addCleanup)
        self.assertEqual(controller._default_desktop_bounds(), (0.0, -300.0, 3648.0, 1117.0))

    def test_a_sleeping_display_still_bounds_the_desktop(self):
        # Seen in practice: the active list is empty while the display sleeps; the first push after
        # waking raised and turned crossing off until settings were next saved.
        class SleepingQuartz(FakeQuartz):
            @staticmethod
            def CGGetActiveDisplayList(limit, displays, count):
                return 0, (), 0

            @staticmethod
            def CGGetOnlineDisplayList(limit, displays, count):
                return 0, [1], 1

            @staticmethod
            def CGDisplayBounds(display):
                return types.SimpleNamespace(
                    origin=types.SimpleNamespace(x=0.0, y=0.0),
                    size=types.SimpleNamespace(width=1728.0, height=1117.0),
                )

        controller = make_controller(self.clock, crossing_config(PAIRED_TOKEN), quartz=SleepingQuartz, desktop_bounds=None, cleanup=self.addCleanup)
        self.assertEqual(controller._default_desktop_bounds(), (0.0, 0.0, 1728.0, 1117.0))

    def test_paused_crossing_leaves_the_edge_alone_while_the_shortcut_still_switches(self):
        self.controller.crossing_paused = True
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self._double_tap()
        self.assertTrue(self.controller.redirecting)
        self.controller.set_redirecting(False)
        self.controller.crossing_paused = False
        self._push(10)
        self.assertTrue(self.controller.redirecting, "resuming re-arms the edge with no other change")

    def test_the_drawing_hold_leaves_the_edge_alone_without_touching_the_persons_pause(self):
        self.controller.drawing_hold = True
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self.assertFalse(self.controller.crossing_paused)
        self.controller.drawing_hold = False
        self._push(10)
        self.assertTrue(self.controller.redirecting, "releasing the hold re-arms the edge")

    def test_a_full_screen_app_inhibits_the_pointer_methods_but_not_the_shortcut(self):
        # The hold is off by default.
        self.controller.cfg.crossing["hold_full_screen"] = True
        self.controller.full_screen_app = "Steam"
        event, returned = self._push(10)
        self.assertIs(returned, event)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(FakeQuartz.warp_calls, [])
        self._double_tap()
        self.assertTrue(self.controller.redirecting)
        self.controller.set_redirecting(False)
        self.controller.full_screen_app = None
        self._push(10)
        self.assertTrue(self.controller.redirecting)

    def test_with_the_hold_off_a_full_screen_app_does_not_hold_the_edges(self):
        self.controller.cfg.crossing["hold_full_screen"] = False
        self.controller.full_screen_app = "Steam"
        self.assertIsNone(self.controller.full_screen_app)
        self._push(10)
        self.assertTrue(self.controller.redirecting)

    def test_turning_the_hold_back_on_holds_for_the_app_still_in_front(self):
        self.controller.cfg.crossing["hold_full_screen"] = False
        self.controller.full_screen_app = "Steam"
        self.controller.cfg.crossing["hold_full_screen"] = True
        self.assertEqual(self.controller.full_screen_app, "Steam")

    def _double_tap(self):
        down = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": FakeQuartz.kCGEventFlagMaskAlternate}
        up = {FakeQuartz.kCGKeyboardEventKeycode: 0x3D, "flags": 0}
        for event in (down, up, down, up):
            self.clock.value += 0.05
            self.controller._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, event, None)


class LocalScreensWiringTests(unittest.TestCase):
    def setUp(self):
        FakeQuartz.reset_cursor_spies()
        self.clock = FakeClock()
        cfg = make_config("")
        cfg.crossing["own_screens_resistance"] = True
        cfg.crossing["own_screens_resistance_px"] = 20
        self.controller = make_controller(self.clock, cfg, cleanup=self.addCleanup)
        self.addCleanup(self.controller.stop_event.set)
        self.controller._displays_cache = [(0, 0, 100, 100), (100, 0, 200, 100)]
        self.controller._displays_at = self.clock.value
        self.feedback = []
        self.controller.on_local_screens = lambda *args: self.feedback.append(args)

    def move(self, x, dx):
        event = {
            "location": (x, 50),
            FakeQuartz.kCGMouseEventDeltaX: dx,
            FakeQuartz.kCGMouseEventDeltaY: 0,
        }
        self.clock.value += 0.01
        return self.controller._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, event)

    def test_first_event_overshooting_internal_seam_is_held_without_a_peer(self):
        returned = self.move(105, 10)

        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        self.assertEqual(len(self.controller.book.peers()), 0)
        self.assertEqual(self.feedback[0][-1], (0, 0, 100, 100))

    def crossed_freely(self):
        FakeQuartz.reset_cursor_spies()
        self.feedback.clear()
        self.controller.local_screens.reset()
        self.controller._local_screens_pointer = None
        event = {
            "location": (105, 50),
            FakeQuartz.kCGMouseEventDeltaX: 10,
            FakeQuartz.kCGMouseEventDeltaY: 0,
        }
        self.clock.value += 0.01
        returned = self.controller._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, event)
        if returned is event:
            self.assertEqual(FakeQuartz.warp_calls, [])
            self.assertEqual(self.feedback, [])
            return True
        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        return False

    def test_own_screens_switch_reaches_the_running_controller(self):
        from core import crossing_resistance

        crossing = self.controller.cfg.crossing
        tracker = self.controller.local_screens
        seam = crossing_resistance.pair("0", "", "1")
        for name, overrides in (("same on", {"same": True, "distances": {}}),
                                ("same off, seam set", {"same": False, "distances": {seam: 60}}),
                                ("same off, seam unset", {"same": False, "distances": {}})):
            with self.subTest(map=name):
                crossing[crossing_resistance.KEY] = overrides
                crossing["own_screens_resistance"] = True
                self.assertFalse(self.crossed_freely())
                self.assertEqual(self.feedback[0][4], overrides["distances"].get(seam, crossing["resistance_px"]))
                crossing["own_screens_resistance"] = False
                self.assertTrue(self.crossed_freely())
                del crossing["own_screens_resistance"]
                self.assertTrue(self.crossed_freely())
                crossing["own_screens_resistance"] = True
                self.assertFalse(self.crossed_freely())
        self.assertIs(self.controller.local_screens, tracker)

    def test_local_full_screen_hold_is_independent_of_resistance(self):
        self.controller.cfg.crossing["own_screens_resistance"] = False
        self.controller.cfg.crossing["own_screens_hold_full_screen"] = True
        self.controller.full_screen_app = "Synthetic full-screen app"

        returned = self.move(105, 10)

        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        self.assertFalse(self.controller.redirecting)

    def test_shortcut_ownership_change_discards_local_pressure_and_pointer(self):
        self.move(105, 10)
        self.assertEqual(self.controller._local_screens_pointer, (99, 50))

        self.controller.redirecting = True
        self.controller.redirecting = False
        FakeQuartz.reset_cursor_spies()

        returned = self.move(105, 10)

        self.assertIsNone(returned)
        self.assertEqual(FakeQuartz.warp_calls, [(99, 50)])
        self.assertEqual(self.controller._local_screens_pointer, (99, 50))


class WindowsLockStatusTests(unittest.TestCase):
    """Windows says on its acks that it is clearing the lock screen, which the link reads as
    `peer_locked`, so the Mac can explain the pause instead of just looking dead."""

    def setUp(self):
        self.controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        self.link = bring_up(self.controller)
        self.controller.connection_status = "Connected to 192.0.2.3:51820"

    def test_a_locked_peer_shows_the_unlock_and_clearing_it_restores_the_status(self):
        self.link.peer_locked = True
        self.assertTrue(self.controller.windows_locked)
        self.assertEqual(self.controller.peer_label, "Office PC")
        self.assertEqual(self.controller.connection_status, "Unlocking Office PC…")
        # Read again while still locked: the saved status must not be lost to the unlock text.
        self.assertEqual(self.controller.connection_status, "Unlocking Office PC…")
        self.link.peer_locked = False
        self.assertFalse(self.controller.windows_locked)
        self.assertEqual(self.controller.connection_status, "Connected to 192.0.2.3:51820")

    def test_the_ssh_fallback_wording_survives_an_unlock(self):
        """The status is restored verbatim, not rebuilt, so the macOS 27
        fallback does not silently become an ordinary connection."""
        self.controller.connection_status = "Connected to Windows via secure macOS 27 fallback"
        self.link.peer_locked = True
        self.link.peer_locked = False
        self.assertEqual(
            self.controller.connection_status,
            "Connected to Windows via secure macOS 27 fallback",
        )

    def test_a_peer_that_does_not_say_it_is_locked_is_not_locked(self):
        self.assertFalse(self.controller.windows_locked)
        self.assertEqual(self.controller.connection_status, "Connected to 192.0.2.3:51820")


class RoundTripTests(unittest.TestCase):
    """The figure shown in the control window is the link's samples (their smoothing and how stale
    they may be are core/tests/test_link.py's; the upper median is test_mac_links.py's); this is
    when the controller shows one at all."""

    def setUp(self):
        self.controller = make_controller(FakeClock(), cleanup=self.addCleanup)
        self.link = bring_up(self.controller)
        self.link.samples = [0.02]

    def test_nothing_is_shown_when_there_are_no_samples(self):
        self.link.samples = []
        self.assertTrue(self.controller.set_redirecting(True))
        self.assertIsNone(self.controller.round_trip_ms)

    def test_a_sample_is_shown_while_input_is_on_the_other_machine(self):
        self.assertTrue(self.controller.set_redirecting(True))
        self.assertEqual(self.controller.round_trip_ms, 20)

    def test_nothing_is_shown_when_input_is_not_on_the_other_machine(self):
        self.assertIsNone(self.controller.round_trip_ms)
        self.controller.set_redirecting(True)
        self.controller.set_redirecting(False)
        self.assertIsNone(self.controller.round_trip_ms)
        self.controller.set_redirecting(True)
        self.assertEqual(self.controller.round_trip_ms, 20)

    def test_nothing_is_shown_when_the_link_is_down(self):
        self.controller.set_redirecting(True)
        self.link.down(self.controller)
        self.assertIsNone(self.controller.round_trip_ms)


class HeldKeyMappingTests(unittest.TestCase):
    def test_command_tab_switches_to_alt_for_the_hold_and_releases_alt(self):
        controller = KVMController.__new__(KVMController)
        controller.cfg = types.SimpleNamespace(key_map=config.KEY_MAP_STYLES["semantic"])
        controller._sent_names = {}
        peer = protocol.id_text(PEER_ID)
        controller.book = receiver.PeerBook(lambda: {"peers": [{"id": peer}]}, lambda _: None)
        link = FakeLink("token", controller.book, lambda: {})
        link.peer_id = peer
        link._live = True
        link.peer_platform = "windows"
        controller._peers_up = {peer: link}

        for kind, key in (
            (protocol.MSG_KEYDOWN, "cmd"),
            (protocol.MSG_KEYDOWN, "tab"),
            (protocol.MSG_KEYDOWN, "tab"),
            (protocol.MSG_KEYDOWN, "shift"),
            (protocol.MSG_KEYDOWN, "tab"),
            (protocol.MSG_KEYUP, "tab"),
            (protocol.MSG_KEYUP, "shift"),
            (protocol.MSG_KEYUP, "cmd"),
        ):
            controller._send(types.SimpleNamespace(peer=peer, message={"type": kind, "data": {"key": key}}))

        self.assertEqual(
            [(message["type"], message["data"]["key"]) for message in link._sent],
            [(protocol.MSG_KEYDOWN, "ctrl"), (protocol.MSG_KEYUP, "ctrl"),
             (protocol.MSG_KEYDOWN, "alt"), (protocol.MSG_KEYDOWN, "tab"),
             (protocol.MSG_KEYDOWN, "tab"), (protocol.MSG_KEYDOWN, "shift"),
             (protocol.MSG_KEYDOWN, "tab"), (protocol.MSG_KEYUP, "tab"),
             (protocol.MSG_KEYUP, "shift"), (protocol.MSG_KEYUP, "alt")],
        )

    def test_key_release_keeps_the_mapping_used_for_its_press(self):
        controller = KVMController.__new__(KVMController)
        controller.cfg = types.SimpleNamespace(key_map=config.KEY_MAP_STYLES["semantic"])
        controller._sent_names = {}
        peer = types.SimpleNamespace(peer_id=b"peer", peer_platform="windows", caps=set())
        press = controller._for_peer(
            {"type": protocol.MSG_KEYDOWN, "data": {"key": "cmd"}}, peer
        )
        controller.cfg = types.SimpleNamespace(key_map=config.KEY_MAP_STYLES["positional"])
        release = controller._for_peer(
            {"type": protocol.MSG_KEYUP, "data": {"key": "cmd"}}, peer
        )
        self.assertEqual(press["data"]["key"], release["data"]["key"])

    def test_shared_semantic_modifier_stays_down_until_both_physical_keys_release(self):
        controller = KVMController.__new__(KVMController)
        controller.cfg = types.SimpleNamespace(key_map=config.KEY_MAP_STYLES["semantic"])
        controller._sent_names = {}
        peer = types.SimpleNamespace(peer_id=b"peer", peer_platform="windows", caps=set())
        events = []
        for kind, key in (
            (protocol.MSG_KEYDOWN, "ctrl"),
            (protocol.MSG_KEYDOWN, "ctrl_r"),
            (protocol.MSG_KEYUP, "ctrl"),
        ):
            event = controller._for_peer({"type": kind, "data": {"key": key}}, peer)
            if event is not None:
                events.append(event)
        held_on_peer = set()
        for event in events:
            key = event["data"]["key"]
            if event["type"] == protocol.MSG_KEYDOWN:
                held_on_peer.add(key)
            else:
                held_on_peer.discard(key)
        self.assertEqual(held_on_peer, {"cmd"})
        final_release = controller._for_peer(
            {"type": protocol.MSG_KEYUP, "data": {"key": "ctrl_r"}}, peer
        )
        self.assertEqual(final_release["data"]["key"], "cmd")
        held_on_peer.discard(final_release["data"]["key"])
        self.assertEqual(held_on_peer, set())

    def test_a_dropped_peer_forgets_its_held_key_names(self):
        controller = KVMController.__new__(KVMController)
        controller._sent_names = {(b"peer", "cmd"): "ctrl", (b"other", "cmd"): "ctrl"}
        controller._clip_lock = threading.Lock()
        controller._clip_wait = {}
        controller.clipboard_channel = type('ClipboardChannelStub', (), {'forget': lambda self, peer: None})()
        controller._forget_held(b"peer")
        self.assertEqual(controller._sent_names, {(b"other", "cmd"): "ctrl"})


class MediaKeyEditorTests(unittest.TestCase):
    def test_explicit_media_destination_uses_the_native_editor_policy(self):
        import kvm_bridge_app
        cfg = make_config(PAIRED_TOKEN)
        cfg.crossing["media_policy"] = "local"
        saved = types.SimpleNamespace(crossing={"media_policy": "send"})
        owner = types.SimpleNamespace(
            controller=types.SimpleNamespace(cfg=cfg, apply_settings=mock.Mock()),
            settings_store=types.SimpleNamespace(save=mock.Mock(return_value=saved)),
            own_id=lambda: protocol.id_text(bytes([2]) * 16),
            _refresh_key_routes=mock.Mock())
        target = protocol.id_text(bytes([3]) * 16)
        kvm_bridge_app.ControlWindow._save_key_routes(
            owner, routes={"media_play_pause": target}, media_direction="send")
        raw = owner.settings_store.save.call_args.args[0]
        self.assertEqual(raw["key_routes"], {"media_play_pause": target})
        self.assertEqual(raw["crossing"]["media_policy"], "send")
        owner.controller.apply_settings.assert_called_once_with(saved)
        self.assertEqual(raw["media_route_mode"], "send")
        owner._refresh_key_routes.assert_called_once_with()


class DesignStickyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_window_geometry import offscreen_control_window
        cls.control = offscreen_control_window(cleanup=cls.addClassCleanup)
        cls.control._select_page("design")

    def setUp(self):
        self.control._select_page("design")
        self.control.tile_hover.stop()
        self.control.style_for_select.value = "crossing"
        self.control.glow_style_select.value = "glow"
        self.control.switch_style_select.value = "match"
        self.control.place = "edge"
        self.control._design_target = (None, None)
        self.control._reflect()

    def tearDown(self):
        self.control.tile_hover.stop()

    @classmethod
    def tearDownClass(cls):
        cls.control.glow_style_select.set_active(False)
        cls.control.switch_style_select.set_active(False)
        cls.control.tile_hover.stop()
        cls.control.appearance_watch.stop()
        cls.control.window.close()

    def test_studio_fills_the_column_and_keeps_all_named_previews_and_three_moments(self):
        from mac_app.tests.design_offscreen import AppKit, settle
        from design_page_model import style_entries
        from core import effect_gallery
        control = self.control
        library = control.glow_style_select
        grouped = [family for _heading, families in
                   effect_gallery.sections(pages.style_groups(control.effects_ready))
                   for family in families]
        self.assertEqual(library.entries, list(style_entries(grouped)))
        self.assertEqual(len(library.keys), len(set(library.keys)))
        group_titles = {key: title for title, entries in library.groups for key, *_ in entries}
        for width in (640, 900, 1440):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(control.window)
                library.arrange(library.grid.bounds().size.width)
                settle(control.window)
                self.assertGreater(library.grid.bounds().size.width, 100)
                moments = [cell.frame() for _key, cell, _words in control.style_for_select.cells]
                self.assertEqual(len(moments), 3)
                for frame in moments:
                    self.assertAlmostEqual(frame.size.width, moments[0].size.width, delta=1)
                    self.assertAlmostEqual(frame.origin.y, moments[0].origin.y, delta=1)
                for key, (cell, words) in library.cells.items():
                    self.assertTrue(AppKit.NSContainsRect(library.grid.bounds(), cell.frame()))
                    picture = library.previews[key]
                    self.assertIs(picture.superview(), cell)
                    self.assertEqual(tuple(picture.bounds().size), (32, 32))
                    self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                    self.assertEqual(words.text, group_titles[key])
                self.assertFalse(control.pages["design"].hasHorizontalScroller())
                self.assertFalse(control.window.isVisible())
        self.assertGreaterEqual(library.columns, 2)

    def test_named_selection_keeps_stable_controls_and_one_accessible_choice(self):
        library = self.control.glow_style_select
        cells = dict(library.cells)
        pictures = {key: cell.subviews()[0] for key, (cell, _words) in cells.items()}
        for value in ("beam", "two_portals", "glow"):
            with self.subTest(style=value), mock.patch.object(library, "on_change") as changed:
                library.cells[value][0].press()
                changed.assert_called_once_with(value)
                self.assertEqual(library.value, value)
                self.assertEqual([key for key, (cell, _words) in library.cells.items()
                                  if cell.accessibilityValue() == 1], [value])
                for key, (cell, _words) in library.cells.items():
                    self.assertIs(cell, cells[key][0])
                    self.assertIs(cell.subviews()[0], pictures[key])
                    self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
        library.set_enabled(False)
        try:
            with mock.patch.object(library, "on_change") as changed:
                library.cells["beam"][0].press()
                changed.assert_not_called()
                self.assertEqual(library.value, "glow")
        finally:
            library.set_enabled(True)

    def test_contact_sheet_holds_stills_and_only_the_replayed_stage_plays(self):
        import previews
        control = self.control
        with mock.patch.object(previews, "on_screen", return_value=True), \
                mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=False), \
                mock.patch.object(previews, "FrameClock") as clock:
            control.glow_style_select.set_active(True)
            self.assertEqual(clock.call_count, 0)
            control.replayDesign_(None)
            self.assertEqual(clock.call_count, 1)
            self.assertIs(control.tile_hover.target, control.design_preview)
            self.assertIsNotNone(control.design_preview.playing_since)
            for library in (control.glow_style_select, control.switch_style_select):
                self.assertTrue(all(cell.subviews()[0].playing_since is None
                                    for cell, _words in library.cells.values()))
            with mock.patch.object(previews, "on_screen", return_value=False):
                control.tile_hover.sync_clock()
                clock.return_value.stop.assert_called()
            with mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=True):
                control.tile_hover.sync_clock()
                self.assertEqual(previews._played(control.design_preview, .4), .4)
            control._select_page("app")
            self.assertIsNone(control.tile_hover.clock)
            self.assertIsNone(control.design_preview.playing_since)

    def test_studio_offscreen_states_keep_the_selected_style_and_its_inspector(self):
        from mac_app.tests.design_offscreen import settle
        control = self.control
        for moment, value in (("crossing", "glow"), ("crossing", "two_portals"),
                              ("switch", "aperture"), ("shake", "cloud-dust")):
            for width in (640, 1200):
                with self.subTest(moment=moment, value=value, width=width):
                    control.window.setFrame_display_(((100000, 100000), (width, 640)), False)
                    control.style_for_select.value = moment
                    selector = (control.shake_animation if moment == "shake" else
                                control.switch_style_select if moment == "switch" else control.glow_style_select)
                    if moment == "shake":
                        # The synthetic store mocks saving; model its in-memory round trip while
                        # exercising the same choice action as the real inline buttons.
                        settings = control.settings_store.current()
                        original = settings.get("shake_animation", "standard")
                        def save(raw):
                            settings["shake_animation"] = raw["shake_animation"]
                        with mock.patch.object(control.settings_store, "save_settings", side_effect=save):
                            next(cell for key, cell, _ in selector.cells if key == value).press()
                    else:
                        selector.value = value
                    try:
                        control._reflect()
                        settle(control.window)
                        self.assertEqual(selector.value, value)
                        if moment == "shake":
                            self.assertEqual(settings["shake_animation"], value)
                            self.assertEqual(control.effect_name.text, "Cloud dust")
                        else:
                            cell = selector.cells[value][0]
                            self.assertEqual(cell.accessibilityValue(), 1)
                            self.assertFalse(cell.isHiddenOrHasHiddenAncestor())
                        self.assertFalse(control.design_inspector.isHiddenOrHasHiddenAncestor())
                        self.assertIs(control.design_preview.enclosingScrollView(), control.pages["design"])
                        self.assertFalse(control.window.isVisible())
                    finally:
                        if moment == "shake":
                            settings["shake_animation"] = original
                            selector.value = original

    def test_stage_clock_follows_its_frame_budget_and_stops_at_zero(self):
        import previews
        control = self.control
        picture = control.design_preview
        budget = types.SimpleNamespace(rate=15, reset=mock.Mock())
        clock = mock.Mock(max_rate=previews.PREVIEW_MAX_RATE)
        clock.is_alive.return_value = False
        clock.start.side_effect = lambda: setattr(clock.is_alive, "return_value", True)
        clock.stop.side_effect = lambda: setattr(clock.is_alive, "return_value", False)
        # The canvas creates its frame budget on its first real draw.
        with mock.patch.object(picture, "frame_budget", budget, create=True), \
                mock.patch.object(picture, "setNeedsDisplay_") as repaint, \
                mock.patch.object(previews, "on_screen", return_value=True), \
                mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=False), \
                mock.patch.object(previews, "FrameClock", return_value=clock):
            control.replayDesign_(None)
            budget.reset.assert_called_once()
            # Replay requests its first paint immediately, before the clock ticks.
            repaint.assert_called_once_with(True)
            repaint.reset_mock()
            control.tile_hover._tick()
            self.assertEqual(clock.max_rate, 15)
            repaint.assert_called_once_with(True)
            budget.rate = 0
            control.tile_hover._tick()
            clock.stop.assert_called()
            repaint.assert_called_once_with(True)
            control.tile_hover.stop()

    def test_inspector_scrolls_with_the_sheet_and_can_be_reached_at_every_width(self):
        from mac_app.tests.design_offscreen import AppKit, settle
        control = self.control
        for width in (640, 900, 1440):
            with self.subTest(width=width):
                control.window.setFrame_display_(((100000, 100000), (width, 640)), False)
                settle(control.window)
                scroll = control.pages["design"]
                clip, document = scroll.contentView(), scroll.documentView()
                clip.scrollToPoint_((0, 0))
                settle(control.window)
                before = control.design_preview.convertRect_toView_(control.design_preview.bounds(), document)
                maximum = max(0, document.bounds().size.height - clip.bounds().size.height)
                self.assertGreater(maximum, 0)
                clip.scrollToPoint_((0, maximum))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                after = control.design_preview.convertRect_toView_(control.design_preview.bounds(), document)
                self.assertEqual(before, after)
                self.assertAlmostEqual(clip.bounds().origin.y, maximum, delta=1)
                self.assertIs(control.design_preview.enclosingScrollView(), scroll)
                clip.scrollToPoint_((0, max(0, before.origin.y - 8)))
                scroll.reflectScrolledClipView_(clip)
                settle(control.window)
                self.assertTrue(AppKit.NSIntersectsRect(control.design_preview.visibleRect(),
                                                       control.design_preview.bounds()))
                self.assertFalse(control.window.isVisible())

    def test_stage_leaves_other_pages_and_returns_once_in_the_single_document(self):
        control = self.control
        for _ in range(2):
            control._select_page("app")
            self.assertTrue(control.design_preview_stage.isHiddenOrHasHiddenAncestor())
            control._select_page("design")
            self.assertEqual([view for view in control.page_host.arrangedSubviews() if not view.isHidden()],
                             [control.pages["design"]])
            self.assertIs(control.design_preview_stage.enclosingScrollView(), control.pages["design"])
            self.assertIs(control.design_preview_stage.window(), control.window)

    def test_height_only_resize_keeps_the_stage_in_the_scroll_document(self):
        from mac_app.tests.design_offscreen import settle
        control = self.control
        for height in (300, 800, 300):
            with self.subTest(height=height):
                control.window.setFrame_display_(((100000, 100000), (640, height)), False)
                control.windowDidResize_(None)
                settle(control.window)
                self.assertIs(control.design_preview_stage.enclosingScrollView(), control.pages["design"])
                self.assertGreater(control.pages["design"].contentView().bounds().size.height, 0)
                self.assertGreater(control.design_preview.bounds().size.height, 0)
                self.assertEqual([view for view in control.page_host.arrangedSubviews() if not view.isHidden()],
                                 [control.pages["design"]])
                self.assertFalse(control.window.isVisible())

    def test_remote_zone_choices_include_this_mac_as_a_crossing_target(self):
        control = self.control
        own = control.own_id()
        remote = OTHER_ID
        choices = control._zone_job_choices({
            "machine_id": own,
            "peers": [{"id": remote, "port": 24820, "name": "Other computer"}],
        }, remote)
        self.assertTrue(any(key == f"cross:{own}" for key, _label in choices))
        self.assertFalse(any(key == f"cross:{remote}" for key, _label in choices))

    def test_non_crossing_design_moments_reset_a_custom_crossing_target(self):
        control = self.control
        crossing_target = (OTHER_ID, "edge:right")
        control._design_target = crossing_target
        control._design_target_map = {"default": (None, None), "custom": crossing_target}
        control.design_target_select.value = "custom"
        control.style_for_select.value = "switch"
        with mock.patch.object(control, "_design_target_changed") as changed, \
                mock.patch.object(control, "_reflect"):
            control._design_moment_changed("switch")
        changed.assert_called_once_with("default")
        self.assertEqual(control.design_target_select.value, "default")
        control._design_target = (None, None)
        control.style_for_select.value = "crossing"

    def test_stage_plays_departure_and_arrival_on_separate_screens(self):
        import previews
        from core import effects
        control = self.control
        control.place = "edge"
        control.style_for_select.value = "crossing"
        view = control.design_preview
        with mock.patch.object(control, "_displayed_effect", return_value=effects.preview_effect("rupture")), \
                mock.patch.object(previews, "_played", return_value=effects._P_CROSS + .12), \
                mock.patch.object(previews, "_live", return_value=True), \
                mock.patch.object(previews.effects_overlay, "draw_scene") as draw:
            view.painter(None, 500, 220)
        scene = draw.call_args.args[2]
        self.assertNotIn("seam", scene)
        self.assertEqual(scene["screens"][1][0], scene["screens"][0][0] + scene["screens"][0][2])
        self.assertEqual(scene["pointer"][2], "windows")
        self.assertGreaterEqual(len(scene["pens"]), 2)

    def test_shake_design_preview_uses_the_selected_production_renderer(self):
        import previews
        from core import effects
        import theme
        control = self.control
        control.style_for_select.value = "shake"
        control.shake_animation.value = "cloud-dust"
        particle = object()
        with mock.patch.object(previews, "_played", return_value=0.3), \
                mock.patch.object(theme, "is_dark", return_value=True), \
                mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=False), \
                mock.patch.object(previews.shake_effects, "frame", return_value=particle) as frame, \
                mock.patch.object(previews.effects_overlay, "draw_scene") as draw:
            control.design_preview.painter(None, 500, 220)
        frame.assert_called_once_with("cloud-dust", 0.3,
                                      (effects.PREVIEW_SCREEN[0] / 2, effects.PREVIEW_SCREEN[1] / 2),
                                      dark=True, reduced=False)
        scene = draw.call_args.args[2]
        self.assertEqual(scene["pens"], [particle])
        self.assertEqual(scene["screens"], [(0.0, 0.0, *effects.PREVIEW_SCREEN, "mac")])
        control.style_for_select.value = "crossing"

    def test_stage_keeps_each_phase_and_placement_on_the_production_timeline(self):
        import previews
        from core import effects
        control = self.control
        fx = effects.preview_effect("rupture")
        for place in ("edge", "corner", "notch", "switch"):
            control.place = place if place != "switch" else "edge"
            control.style_for_select.value = "switch" if place == "switch" else "crossing"
            # The first camera fit renders sample frames to locate the effect's bounds.
            options = (control.size_select.value, control.length_select.numeric_value(),
                       control.size_select.numeric_value())
            crop = effects.still_view(fx, place, *options, resting=False)
            phases = ((effects._S_START + .12, ["arrive"]),) if place == "switch" else (
                (effects._P_PUSH + .1, ["depart"]),
                (effects._P_CROSS + .12, ["depart", "arrive"]))
            for at, roles in phases:
                with self.subTest(place=place, at=at), \
                        mock.patch.object(control, "_displayed_effect", return_value=fx), \
                        mock.patch.object(previews, "_played", return_value=at), \
                        mock.patch.object(previews, "_live", return_value=True), \
                        mock.patch.object(previews.effects_overlay, "reduce_motion", return_value=False), \
                        mock.patch.object(effects, "draw", wraps=effects.draw) as draw, \
                        mock.patch.object(previews.effects_overlay, "draw_scene") as paint:
                    control.design_preview.painter(None, 500, 220)
                    self.assertEqual([call.args[1] for call in draw.call_args_list], roles)
                    scene = paint.call_args.args[2]
                    self.assertEqual(len(scene["screens"]), 1 if place == "switch" else 2)
                    # The preview expands its camera to the canvas aspect without
                    # cutting off or moving the centre of the production frame.
                    x, y, w, h = paint.call_args.kwargs["crop"]
                    self.assertAlmostEqual(w / h, 500 / 220)
                    self.assertAlmostEqual(x + w / 2, crop[0] + crop[2] / 2)
                    self.assertAlmostEqual(y + h / 2, crop[1] + crop[3] / 2)
                    self.assertGreaterEqual(w, crop[2])
                    self.assertGreaterEqual(h, crop[3])
                    self.assertTrue(w == crop[2] or h == crop[3])
        control.place = "edge"
        control.style_for_select.value = "crossing"


class SplitCapsCaseTests(unittest.TestCase):
    """Split input_mode gating for caps_case (#64 / PR #91)."""

    def _controller(self, caps=None, input_mode="both"):
        cfg = make_config(PAIRED_TOKEN)
        cfg.input_mode = input_mode
        ctrl = KVMController(
            cfg,
            logger=quiet_logger(),
            quartz=FakeQuartz,
            clock=FakeClock(),
            clipboard=FakeClipboard(),
            link_factory=FakeLink,
            desktop_bounds=lambda: (0, 0, 1920, 1080),
        )
        self.addCleanup(stop_controller, ctrl)
        link = bring_up(ctrl, PEER_ID, caps=caps)
        return ctrl, link

    def test_mouse_only_split_mode_does_not_track_remote_caps_lock(self):
        ctrl, link = self._controller(caps=("text", protocol.CAPS_CASE_CAPABILITY), input_mode="mouse")
        ctrl.owner.set_input_mode("mouse")
        redirect_to(ctrl, link.peer_id)
        self.assertIsNone(ctrl.translator.remote_caps_lock)
        event = {FakeQuartz.kCGKeyboardEventKeycode: 0x39, "flags": 0}
        self.assertIs(ctrl._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, event, None), event)
        self.assertIsNone(ctrl.translator.remote_caps_lock)

    def test_keyboard_split_mode_tracks_remote_caps_lock_for_caps_case_peer(self):
        ctrl, link = self._controller(caps=("text", protocol.CAPS_CASE_CAPABILITY), input_mode="keyboard")
        ctrl.owner.set_input_mode("keyboard")
        redirect_to(ctrl, link.peer_id)
        self.assertFalse(ctrl.translator.remote_caps_lock)
        caps_ev = {FakeQuartz.kCGKeyboardEventKeycode: 0x39, "flags": 0}
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, caps_ev, None))
        self.assertTrue(ctrl.translator.remote_caps_lock)
        a_ev = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "a", "flags": 0}
        res = ctrl.translator.key_result(FakeQuartz.kCGEventKeyDown, a_ev, 0x3D, {})
        self.assertEqual(res.messages[0]["data"]["key"], "A")

    def test_handover_to_legacy_peer_clears_remote_caps_lock(self):
        ctrl, link = self._controller(caps=("text", protocol.CAPS_CASE_CAPABILITY))
        legacy = bring_up(ctrl, OTHER_ID, caps=("text",))
        redirect_to(ctrl, link.peer_id)
        self.assertFalse(ctrl.translator.remote_caps_lock)
        ctrl._follow_caps_lock(legacy.peer_id)
        self.assertIsNone(ctrl.translator.remote_caps_lock)


class KeyboardSyncBridgeTests(unittest.TestCase):
    """Mac keyboard layout sync wiring (#47 / PR #53)."""

    def _controller(self, *, keyboard_sync_on=True, caps=("text", protocol.INPUT_LANGUAGE_CAPABILITY)):
        cfg = make_config(PAIRED_TOKEN)
        cfg.keyboard_sync = keyboard_sync_on
        ctrl = KVMController(
            cfg,
            logger=quiet_logger(),
            quartz=FakeQuartz,
            clock=FakeClock(),
            clipboard=FakeClipboard(),
            link_factory=FakeLink,
            desktop_bounds=lambda: (0, 0, 1920, 1080),
        )
        self.addCleanup(stop_controller, ctrl)
        link = bring_up(ctrl, PEER_ID, caps=caps)
        return ctrl, link

    def test_bare_fn_tap_while_redirecting_queues_visit_guarded_toggle(self):
        import fn_language

        ctrl, link = self._controller(keyboard_sync_on=True)
        redirect_to(ctrl, link.peer_id)
        fn_down = {FakeQuartz.kCGKeyboardEventKeycode: fn_language.FN_CODE, "flags": fn_language.FN_FLAG}
        fn_up = {FakeQuartz.kCGKeyboardEventKeycode: fn_language.FN_CODE, "flags": 0}
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, fn_down, None))
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventFlagsChanged, fn_up, None))
        queued = ctrl.outbound.get_nowait()
        self.assertEqual(queued["type"], fn_language.TOGGLE)
        self.assertEqual(queued["target"], (link.peer_id, ctrl.owner._visit_route))
        with mock.patch.object(ctrl._keyboard_sync, "toggle_language",
                               return_value={"type": protocol.MSG_INPUT_LANGUAGE, "data": {"language": "ru"}}):
            ctrl._process_outbound(queued)
        self.assertTrue(any(m.get("type") == protocol.MSG_INPUT_LANGUAGE and m["data"]["language"] == "ru"
                            for m in link.sent))

    def test_fn_toggle_dropped_after_returning_home(self):
        import fn_language

        ctrl, link = self._controller(keyboard_sync_on=True)
        redirect_to(ctrl, link.peer_id)
        stale = {"type": fn_language.TOGGLE, "target": (link.peer_id, ctrl.owner._visit_route)}
        ctrl._local_cleanup()
        with mock.patch.object(ctrl._keyboard_sync, "toggle_language") as toggle:
            ctrl._process_outbound(stale)
        toggle.assert_not_called()

    def test_responder_setter_wires_keyboard_sync_provider(self):
        ctrl, _link = self._controller(keyboard_sync_on=False)
        server = types.SimpleNamespace()
        ctrl.responder = server
        self.assertFalse(server._keyboard_sync_provider())
        ctrl.cfg.keyboard_sync = True
        self.assertTrue(server._keyboard_sync_provider())


class EscapeHomeBridgeTests(unittest.TestCase):
    """Triple-Esc come-home wiring (#24 / PR #27)."""

    def _controller(self, *, escape_home=True, input_mode="both"):
        clock = FakeClock(10.0)
        cfg = make_config(PAIRED_TOKEN)
        cfg.escape_home = escape_home
        cfg.input_mode = input_mode
        ctrl = KVMController(
            cfg,
            logger=quiet_logger(),
            quartz=FakeQuartz,
            clock=clock,
            clipboard=FakeClipboard(),
            link_factory=FakeLink,
            desktop_bounds=lambda: (0, 0, 1920, 1080),
        )
        self.addCleanup(stop_controller, ctrl)
        link = bring_up(ctrl, PEER_ID)
        return ctrl, link, clock

    def _tap_esc(self, ctrl, down=True, repeat=False):
        event = {
            FakeQuartz.kCGKeyboardEventKeycode: 0x35,
            FakeQuartz.kCGKeyboardEventAutorepeat: int(repeat),
        }
        kind = FakeQuartz.kCGEventKeyDown if down else FakeQuartz.kCGEventKeyUp
        return ctrl._event_tap_callback(None, kind, event, None)

    def test_disabled_by_default_forwards_three_escapes(self):
        ctrl, link, clock = self._controller(escape_home=False)
        redirect_to(ctrl, link.peer_id)
        for _ in range(3):
            clock.value += 0.1
            self.assertIsNone(self._tap_esc(ctrl, True))
            self.assertIsNone(self._tap_esc(ctrl, False))
        self.assertTrue(ctrl.redirecting)

    def test_three_quick_taps_bring_input_home_and_swallow_third_press_and_release(self):
        ctrl, link, clock = self._controller(escape_home=True)
        redirect_to(ctrl, link.peer_id)
        while not ctrl.outbound.empty():
            ctrl.outbound.get_nowait()
        for _ in range(2):
            clock.value += 0.1
            self.assertIsNone(self._tap_esc(ctrl, True))
            self.assertIsNone(self._tap_esc(ctrl, False))
        self.assertTrue(ctrl.redirecting)
        clock.value += 0.1
        self.assertIsNone(self._tap_esc(ctrl, True))
        self.assertFalse(ctrl.redirecting)
        # Matching release of 3rd Esc is swallowed at home too.
        self.assertIsNone(self._tap_esc(ctrl, False))
        sent = []
        while not ctrl.outbound.empty():
            sent.append(ctrl.outbound.get_nowait())
        esc_downs = [m for m in sent if m.get("type") == protocol.MSG_KEYDOWN and m["data"].get("key") == "esc"]
        self.assertEqual(len(esc_downs), 2)

    def test_autorepeat_and_intervening_key_do_not_trigger(self):
        ctrl, link, clock = self._controller(escape_home=True)
        redirect_to(ctrl, link.peer_id)
        clock.value += 0.1
        self.assertIsNone(self._tap_esc(ctrl, True))
        self.assertIsNone(self._tap_esc(ctrl, True, repeat=True))
        self.assertIsNone(self._tap_esc(ctrl, True, repeat=True))
        self.assertIsNone(self._tap_esc(ctrl, False))
        self.assertTrue(ctrl.redirecting)
        clock.value += 0.1
        self.assertIsNone(self._tap_esc(ctrl, True))
        self.assertIsNone(self._tap_esc(ctrl, False))
        # Intervening key resets count.
        a_ev = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "a"}
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, a_ev, None))
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventKeyUp, a_ev, None))
        clock.value += 0.1
        self.assertIsNone(self._tap_esc(ctrl, True))
        self.assertIsNone(self._tap_esc(ctrl, False))
        self.assertTrue(ctrl.redirecting)

    def test_mouse_only_split_mode_never_hijacks_local_escape(self):
        ctrl, link, clock = self._controller(escape_home=True, input_mode="mouse")
        ctrl.owner.set_input_mode("mouse")
        redirect_to(ctrl, link.peer_id)
        for _ in range(3):
            clock.value += 0.1
            ev = {FakeQuartz.kCGKeyboardEventKeycode: 0x35}
            self.assertIs(ctrl._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, ev, None), ev)
            self.assertIs(ctrl._event_tap_callback(None, FakeQuartz.kCGEventKeyUp, ev, None), ev)
        self.assertTrue(ctrl.redirecting)


class Wave12BridgeWiringTests(unittest.TestCase):
    """Wave 1-2 feature hooks in KVMController (#79, #23/#30/#69, #31, #76, #77, #29, PR #81, #74, #37)."""

    def _controller(self, cfg=None, **kwargs):
        clock = kwargs.pop("clock", FakeClock(10.0))
        ctrl = KVMController(
            cfg or make_config(PAIRED_TOKEN),
            logger=quiet_logger(),
            quartz=FakeQuartz,
            clock=clock,
            clipboard=kwargs.pop("clipboard", FakeClipboard()),
            link_factory=FakeLink,
            desktop_bounds=lambda: (0, 0, 1920, 1080),
            **kwargs,
        )
        self.addCleanup(stop_controller, ctrl)
        return ctrl, clock

    def test_awdl_lifecycle_hooks_link_up_down_settings_sleep_and_stop(self):
        events = []

        class StubAwdl:
            def on_link_up(self, peer, local_addr=None, *, on_wifi=None):
                events.append(("up", peer, local_addr, on_wifi))

            def on_link_down(self, peer):
                events.append(("down", peer))

            def set_enabled(self, enabled):
                events.append(("enabled", enabled))

            def on_sleep(self):
                events.append(("sleep",))

            def on_wake(self):
                events.append(("wake",))

            def stop(self):
                events.append(("stop",))

        ctrl, _clock = self._controller(awdl_controller=StubAwdl())
        link = bring_up(ctrl, PEER_ID)
        self.assertEqual(events[-1][:2], ("up", link.peer_id))
        cfg = make_config(PAIRED_TOKEN)
        cfg.disable_awdl_while_linked = True
        ctrl.apply_settings(cfg)
        self.assertIn(("enabled", True), events)
        ctrl.on_sleep()
        ctrl.on_wake()
        self.assertIn(("sleep",), events)
        self.assertIn(("wake",), events)
        link.down(ctrl)
        self.assertIn(("down", link.peer_id), events)
        stop_controller(ctrl)
        self.assertIn(("stop",), events)

    def test_start_restores_awdl_left_down_by_a_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "awdl-lowered"
            marker.touch()
            with mock.patch("awdl_mac.hardware_mac.awdl_exists", return_value=True), \
                    mock.patch("awdl_mac.hardware_mac.awdl_active", return_value=False), \
                    mock.patch("awdl_mac.AwdlController._run_ifconfig", return_value=(True, False, "")) as run:
                ctrl, _clock = self._controller(awdl_marker=marker)
                recovered = threading.Event()
                run.side_effect = lambda action: (recovered.set(), (True, False, ""))[1]
                with mock.patch.object(ctrl, "_connection_worker"), mock.patch.object(ctrl, "_outbound_worker"), \
                        mock.patch.object(ctrl, "_beam_results_worker"), mock.patch.object(ctrl, "_return_local"):
                    ctrl.start()
                    self.assertTrue(waiting.happened(recovered))
                stop_controller(ctrl)
            run.assert_called_once_with("up")
            self.assertFalse(marker.exists())

    def test_audio_service_receives_focus_changes_on_move_home_and_receiving(self):
        focus_log = []
        audio = types.SimpleNamespace(
            available=False,
            offered=False,
            on_focus_changed=lambda peer: focus_log.append(peer),
            close=lambda: None,
        )
        ctrl, _clock = self._controller(audio_service=audio)
        link = bring_up(ctrl, PEER_ID)
        ctrl.set_redirecting(True)
        self.assertEqual(focus_log[-1], link.peer_id)
        ctrl.set_redirecting(False)
        self.assertIsNone(focus_log[-1])
        focus_log.clear()
        ctrl.set_receiving(True)
        self.assertEqual(focus_log, [None])

    def test_local_screens_drag_bypass_and_exact_seam_coordinate(self):
        cfg = crossing_config(PAIRED_TOKEN, own_screens_resistance=True, own_screens_resistance_px=20)
        ctrl, clock = self._controller(cfg=cfg)
        ctrl._displays_cache = [(0, 0, 100, 100), (100, 0, 200, 100)]
        ctrl._displays_at = clock.value
        feedback = []
        ctrl.on_local_screens = lambda *args: feedback.append(args)
        FakeQuartz.reset_cursor_spies()
        drag = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10, FakeQuartz.kCGMouseEventDeltaY: 0}
        # Default own_screens_drag_bypass=True passes drags across the local seam without holding.
        self.assertIs(ctrl._handle_local_mouse(FakeQuartz.kCGEventLeftMouseDragged, drag), drag)
        self.assertEqual(FakeQuartz.warp_calls, [])
        # Ordinary moves still hold and pass exact seam coordinate (99, 50).
        ctrl._local_screens_pointer = (95, 50)
        move = {"location": (105, 50), FakeQuartz.kCGMouseEventDeltaX: 10, FakeQuartz.kCGMouseEventDeltaY: 0}
        self.assertIsNone(ctrl._handle_local_mouse(FakeQuartz.kCGEventMouseMoved, move))
        self.assertEqual(feedback[0][3], (99, 50))

    def test_crossing_excluded_apps_hold_edge_crossing(self):
        cfg = crossing_config(PAIRED_TOKEN, hold_full_screen=False)
        cfg.crossing_excluded_apps = ["Valorant"]
        ctrl, _clock = self._controller(cfg=cfg)
        ctrl.foreground_app = ("com.riotgames.valorant", "Valorant")
        self.assertEqual(ctrl.full_screen_app, "Valorant")
        self.assertEqual(ctrl.excluded_crossing_app, "Valorant")
        ctrl.foreground_app = ("com.apple.Safari", "Safari")
        self.assertIsNone(ctrl.full_screen_app)
        self.assertIsNone(ctrl.excluded_crossing_app)

    def test_cursor_centering_on_shortcut_and_edge_arrivals(self):
        cfg = crossing_config(PAIRED_TOKEN, cursor_centering="shortcut")
        ctrl, _clock = self._controller(cfg=cfg)
        ctrl._displays_cache = [(0, 0, 1920, 1080)]
        ctrl._displays_at = ctrl.clock()
        FakeQuartz.reset_cursor_spies()
        ctrl._arrive(None, None)
        self.assertEqual(FakeQuartz.warp_calls, [(960.0, 540.0)])
        FakeQuartz.reset_cursor_spies()
        ctrl._arrive("right", 0.1)
        self.assertNotEqual(FakeQuartz.warp_calls[-1], (960.0, 540.0))
        ctrl.cfg.crossing["cursor_centering"] = "always"
        FakeQuartz.reset_cursor_spies()
        ctrl._arrive("right", 0.1)
        self.assertEqual(FakeQuartz.warp_calls[-1], (960.0, 540.0))
        server = types.SimpleNamespace()
        ctrl.responder = server
        self.assertEqual(server._cursor_centering_provider(), "always")

    def test_bringing_input_home_from_here_centres_the_pointer_when_asked_to(self):
        for centering, centred in (("off", False), ("shortcut", True), ("always", True)):
            with self.subTest(centering=centering):
                ctrl, _clock = self._controller(cfg=crossing_config(PAIRED_TOKEN, cursor_centering=centering))
                ctrl._displays_cache = [(0, 0, 1920, 1080)]
                ctrl._displays_at = ctrl.clock()
                bring_up(ctrl, PEER_ID)
                self.assertTrue(ctrl.set_redirecting(True))
                FakeQuartz.reset_cursor_spies()
                ctrl.set_redirecting(False)
                self.assertEqual((960.0, 540.0) in FakeQuartz.warp_calls, centred)

    def test_centre_pointer_on_leave_mac_sender_and_responder_provider(self):
        # Default off: leaving Mac pins at the departure edge and does not warp to centre.
        cfg = crossing_config(PAIRED_TOKEN, centre_pointer_on_leave=False)
        ctrl, _clock = self._controller(cfg=cfg)
        displays = [(0.0, 0.0, 1440.0, 900.0), (1440.0, 0.0, 3360.0, 1080.0)]
        ctrl._displays_cache = displays
        ctrl._displays_at = ctrl.clock()
        bring_up(ctrl, PEER_ID)
        FakeQuartz.reset_cursor_spies()
        with mock.patch.object(ctrl, "_capture_cursor_pin_point", return_value=(3359.0, 500.0)):
            self.assertTrue(ctrl.set_redirecting(True, edge="right", offset=0.5))
        self.assertEqual(ctrl.cursor_pin_point, (3359.0, 500.0))
        self.assertEqual(FakeQuartz.warp_calls, [])
        ctrl.set_redirecting(False)

        # Enabled: does not move pointer while Mac still has control (unreachable peer).
        ctrl.cfg.crossing["centre_pointer_on_leave"] = True
        server = types.SimpleNamespace(driven=False)
        ctrl.responder = server
        self.assertTrue(server._centre_pointer_on_leave_provider())
        FakeQuartz.reset_cursor_spies()
        unknown_peer = bytes([0x99]) * 16
        self.assertFalse(ctrl.set_redirecting(True, peer=unknown_peer))
        self.assertEqual(FakeQuartz.warp_calls, [])

        # Leaving from display 2 parks and pins at display 2's centre (2400.0, 540.0) without
        # fighting arrival Pointer landing or triggering an edge crossing.
        FakeQuartz.reset_cursor_spies()
        with mock.patch.object(ctrl, "_capture_cursor_pin_point", return_value=(3359.0, 500.0)):
            self.assertTrue(ctrl.set_redirecting(True, edge="right", offset=0.5))
        self.assertEqual(ctrl.cursor_pin_point, (2400.0, 540.0))
        self.assertEqual(FakeQuartz.warp_calls, [(2400.0, 540.0)])
        self.assertFalse(ctrl._waiting_for_interior_motion)

        # Subsequent redirected warp keeps it at the parked centre, not the departure edge.
        FakeQuartz.reset_cursor_spies()
        ctrl._warp_cursor_to_pin()
        self.assertEqual(FakeQuartz.warp_calls, [(2400.0, 540.0)])

        # Returning by edge with Pointer landing off places the pointer at the arrival edge (no fight).
        ctrl.cfg.crossing["cursor_centering"] = "off"
        ctrl.set_redirecting(False)
        FakeQuartz.reset_cursor_spies()
        ctrl._arrive("right", 0.25)
        self.assertNotEqual(FakeQuartz.warp_calls[-1], (2400.0, 540.0))

        # Keyboard-only mode never moves this Mac's pointer when leaving.
        ctrl.owner.input_mode = "keyboard"
        FakeQuartz.reset_cursor_spies()
        with mock.patch.object(ctrl, "_capture_cursor_pin_point", return_value=(10.0, 10.0)):
            self.assertTrue(ctrl.set_redirecting(True))
        self.assertIsNone(ctrl.cursor_pin_point)
        self.assertEqual(FakeQuartz.warp_calls, [])

    def test_clipboard_toggle_off_discards_outbox_and_advances_epoch(self):
        ctrl, _clock = self._controller()
        link = bring_up(ctrl, PEER_ID)
        discarded = []
        link.discard_clipboard = lambda: discarded.append(True)
        responder_changed = []
        ctrl.responder = types.SimpleNamespace(
            clipboard_settings_changed=lambda: responder_changed.append(True),
            clipboard_channel=types.SimpleNamespace(forget=lambda: None),
        )
        before_epoch = ctrl.owner.clipboard_epoch
        ctrl.set_clipboard_settings(send_enabled=False)
        self.assertEqual(discarded, [True])
        self.assertEqual(responder_changed, [True])
        self.assertGreater(ctrl.owner.clipboard_epoch, before_epoch)
        self.assertFalse(ctrl.owner.allows_clipboard(before_epoch))

    def test_clipboard_file_paste_offers_clipboard_when_negotiated_and_blocks_echo(self):
        ctrl, _clock = self._controller()
        link = bring_up(ctrl, PEER_ID, caps=("files_v1", "files_v2", protocol.CLIPBOARD_FILE_PASTE_CAPABILITY))
        with ctrl.book.lock:
            settings = ctrl.book._load()
            settings["clipboard_file_paste"] = True
            ctrl.book._save(settings)
        offered = []
        ctrl.file_transfers.offer_clipboard = lambda peer, paths: offered.append(("clipboard", peer, list(paths)))
        ctrl.file_transfers.offer = lambda peer, paths: offered.append(("plain", peer, list(paths)))
        ctrl.clipboard_files(link.peer_id, ["/tmp/a.txt"])
        self.assertEqual(offered, [("clipboard", PEER_ID, ["/tmp/a.txt"])])
        # Echo suppression after populating received files onto our own clipboard.
        ctrl.clipboard_file_paste._written_stamp = ctrl.clipboard.change_stamp()
        ctrl.clipboard_file_paste._written_paths = frozenset({os.path.normcase(os.path.realpath("/tmp/a.txt"))})
        ctrl.clipboard_files(link.peer_id, ["/tmp/a.txt"])
        self.assertEqual(len(offered), 1)

    def test_network_resume_grace_redials_fast_and_cancels_cleanly(self):
        from core import owner as owner_module

        ctrl, clock = self._controller()
        link = bring_up(ctrl, PEER_ID, platform="macos")
        redials = []
        link.redial_now = lambda *, duration=0.0, interval=0.25: redials.append((duration, interval))
        ctrl.set_redirecting(True)
        link.arrives(ctrl, protocol.accept_msg(ctrl.owner.route))
        link.down(ctrl, "Wi-Fi blip", kind="stalled")
        self.assertTrue(ctrl.redirecting)
        self.assertEqual(ctrl.owner.resuming, link.peer_id)
        self.assertEqual(ctrl.owner.resume_mode, "network")
        self.assertEqual(redials, [(owner_module.NETWORK_RESUME_WAIT, owner_module.NETWORK_RESUME_REDIAL)])
        # Transient redial failure within grace keeps hold alive.
        clock.value += 1.0
        link.down(ctrl, "still unreachable", kind="timeout")
        self.assertEqual(ctrl.owner.resuming, link.peer_id)
        # Immediate local escape cancels resume cleanly.
        ctrl._return_local()
        self.assertFalse(ctrl.redirecting)
        self.assertIsNone(ctrl.owner.resuming)

    def test_shared_pointer_allows_collaborative_input_while_driven(self):
        cfg = make_config(PAIRED_TOKEN)
        cfg.shared_pointer_mode = True
        ctrl, _clock = self._controller(cfg=cfg)
        link = bring_up(ctrl, PEER_ID, caps=("text", protocol.SHARED_POINTER_CAPABILITY))
        server = types.SimpleNamespace(
            driven=True,
            exclusive_driven=False,
            split_inputs=False,
            crossing_held=False,
            _callbacks={},
        )
        ctrl.responder = server
        self.assertTrue(server._shared_pointer_provider())
        self.assertIn("shared_focus", server._callbacks)
        ctrl.receiving = True
        redirect_to(ctrl, link.peer_id)
        while not ctrl.outbound.empty():
            ctrl.outbound.get_nowait()
        # Local key while collaboratively driven & redirecting forwards to shared target.
        ev = {FakeQuartz.kCGKeyboardEventKeycode: 0x00, "unicode": "a"}
        self.assertIsNone(ctrl._event_tap_callback(None, FakeQuartz.kCGEventKeyDown, ev, None))
        queued = ctrl.outbound.get_nowait()
        self.assertEqual(queued["type"], protocol.MSG_KEYDOWN)
        self.assertEqual(queued["data"]["key"], "a")


if __name__ == "__main__":
    unittest.main()
