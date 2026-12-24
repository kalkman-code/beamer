from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import desktop_portal
import inject_hyprland
import inject_portal
from win_app.tests.test_inject_portal import FakeKeymap
from core.tests import waiting


class Native:
    def __init__(self):
        self.events = []
        self.next_id = 10
        self.closed = False

    def keyboard(self, text):
        self.next_id += 1
        self.events.append(('keymap', self.next_id, text))
        return self.next_id

    def key(self, *args): self.events.append(('key', *args))
    def modifiers(self, *args): self.events.append(('modifiers', *args))
    def button(self, *args): self.events.append(('button', *args))
    def motion(self, *args): self.events.append(('motion', *args))
    def absolute(self, *args): self.events.append(('absolute', *args))
    def scroll(self, *args): self.events.append(('scroll', *args))
    def destroy_keyboard(self, *args): self.events.append(('destroy', *args))
    def drain(self): pass
    def roundtrip(self): pass
    def close(self): self.closed = True


class Keymap(FakeKeymap):
    def modifier_mask(self, code):
        return {50: 1, 62: 1, 37: 4, 105: 4, 64: 8, 108: 8, 133: 64, 134: 64}.get(code, 0)


class HyprlandInjectionTests(unittest.TestCase):
    def setUp(self):
        self.native = Native()
        self.carrier = Native()
        self.remote = inject_hyprland.Remote(connect=lambda: self.native, keymap=lambda text: Keymap(),
                                             carrier=lambda: self.carrier)
        self.patch = mock.patch.object(inject_hyprland, '_remote', self.remote)
        self.patch.start()
        # Keep these tests off the real clipboard_portal fallback, which would probe a live compositor.
        for name in ('on_clipboard_state', 'on_clipboard_stop'):
            clipboard = mock.patch.object(inject_portal, name, lambda *args: None)
            clipboard.start()
            self.addCleanup(clipboard.stop)
        self.remote.start()
        self.assertTrue(waiting.happened(self.remote.ready))

    def test_right_alt_uses_the_modifier_from_the_keyboard_map(self):
        self.remote.layout.keymap.modifier_mask = lambda code: 8 if code == 108 else 0
        inject_hyprland.inject_key('alt_r', True)
        self.flush()
        self.assertIn(('modifiers', self.remote.keyboard, 8, 0), self.native.events)

    def test_ready_waits_until_the_compositor_accepts_the_keyboard(self):
        self.remote.stop()
        entered, proceed = threading.Event(), threading.Event()
        native = Native()
        def acknowledge():
            entered.set()
            proceed.wait(waiting.HANG_SECONDS)
        native.roundtrip = acknowledge
        remote = inject_hyprland.Remote(connect=lambda: native, keymap=lambda text: Keymap(), carrier=Native)
        try:
            remote.start()
            self.assertTrue(waiting.happened(entered))
            self.assertFalse(remote.ready.is_set())
            proceed.set()
            self.assertTrue(waiting.happened(remote.ready))
        finally:
            proceed.set()
            remote.stop()

    def test_a_silent_session_keyboard_outlives_a_broken_input_connection(self):
        # The seat must stay populated between connections, or the recipient releases its
        # keyboard and Hyprland drops the first key after the reconnect.
        carrier_maps = [event for event in self.carrier.events if event[0] == 'keymap']
        self.assertEqual(len(carrier_maps), 1)
        def disconnected(*args):
            raise OSError('synthetic compositor protocol error')
        self.native.drain = disconnected
        waiting.ended(self.remote._thread)
        self.assertFalse(self.remote._thread.is_alive())
        self.assertTrue(self.native.closed)
        self.assertFalse(self.carrier.closed, 'the session keyboard went with the input connection')
        replacement = Native()
        self.remote._connect = lambda: replacement
        self.remote.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        inject_hyprland.inject_key('a', True)
        inject_hyprland.inject_key('a', False)
        self.flush()
        self.assertIn(('key', self.remote.keyboard, 30, True), replacement.events)
        self.assertFalse(self.carrier.closed)
        self.assertEqual([event for event in self.carrier.events if event[0] != 'keymap'], [],
                         'the session keyboard must never send input')
        self.assertEqual(len([event for event in self.carrier.events if event[0] == 'keymap']), 1)

    def test_stop_releases_the_session_keyboard(self):
        self.remote.stop()
        self.assertTrue(self.carrier.closed)

    def test_a_lost_session_keyboard_connection_is_reopened_without_touching_input(self):
        def ended():
            raise RuntimeError('The Wayland input connection ended')
        self.carrier.drain = ended
        reopened = Native()
        self.remote._carry = lambda: reopened
        self.flush()
        self.flush()
        self.assertTrue(self.carrier.closed)
        self.assertIs(self.remote._carrier, reopened)
        self.assertFalse(self.native.closed)
        self.assertTrue(self.remote.ready.is_set())

    def test_a_failed_session_keyboard_reopen_is_retried(self):
        def ended():
            raise RuntimeError('The Wayland input connection ended')
        attempts = []
        reopened = Native()
        def reopen():
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError('The Wayland compositor did not answer virtual input setup')
            return reopened
        with mock.patch.object(inject_hyprland, 'CARRIER_RETRY_SECONDS', 0):
            self.remote._carry = reopen
            self.carrier.drain = ended
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while self.remote._carrier is not reopened and time.monotonic() < deadline:
                self.flush()
        self.assertGreaterEqual(len(attempts), 2)
        self.assertIs(self.remote._carrier, reopened)
        self.assertFalse(self.native.closed)

    def test_input_still_starts_when_the_session_keyboard_cannot(self):
        self.remote.stop()
        native = Native()
        def refused():
            raise RuntimeError('This Wayland desktop has no virtual keyboard protocol')
        remote = inject_hyprland.Remote(connect=lambda: native, keymap=lambda text: Keymap(), carrier=refused)
        try:
            remote.start()
            self.assertTrue(waiting.happened(remote.ready))
            self.assertTrue(remote._input_ready())
            self.assertIsNone(remote._carrier)
        finally:
            remote.stop()
        self.assertFalse(remote._input_ready())

    def test_disconnected_release_clears_state_before_retrying_the_same_remote(self):
        inject_hyprland.inject_key('ctrl', True)
        inject_hyprland.inject_key('a', True, 'a')
        inject_hyprland.inject_key('Ж', True)
        inject_hyprland.inject_mouse_button('left', True)
        self.flush()
        error = OSError('synthetic compositor disconnection')
        def disconnected(*args):
            raise error
        with self.assertLogs(inject_hyprland.LOGGER, level='ERROR') as logged:
            self.native.key = self.native.button = self.native.drain = disconnected
            waiting.ended(self.remote._thread)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('inject_hyprland', 'ERROR', 'Could not release Hyprland input before disconnect', (), OSError, error)])
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(self.remote.pressed, set())
        self.assertEqual(self.remote.buttons, set())
        self.assertEqual(self.remote.characters, {})
        self.assertFalse(self.remote.state.chars_down)
        replacement = Native()
        self.remote._connect = lambda: replacement
        self.remote.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        primary = self.remote.keyboard
        self.assertIn(('key', primary, 29, False), replacement.events)
        self.assertIn(('key', primary, 30, False), replacement.events)
        self.assertIn(('button', 0x110, False), replacement.events)
        unicode_map = next(event for event in replacement.events
                           if event[0] == 'keymap' and 'U0416' in event[2])
        self.assertIn(('key', unicode_map[1], 1, False), replacement.events)
        self.assertNotIn(('key', primary, 1, False), replacement.events)
        self.assertEqual(replacement.events[-1], ('modifiers', primary, 0, 0))
        inject_hyprland.inject_key('a', True)
        self.flush()
        self.assertIn(('key', self.remote.keyboard, 30, True), replacement.events)

    def test_failed_recovery_keeps_release_debt_until_a_compositor_acknowledges_it(self):
        inject_hyprland.inject_key('a', True)
        self.flush()
        error = OSError('synthetic compositor disconnection')
        def disconnected(*args):
            raise error
        with self.assertLogs(inject_hyprland.LOGGER, level='ERROR') as logged:
            self.native.key = self.native.drain = disconnected
            self.remote._thread.join(waiting.HANG_SECONDS)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('inject_hyprland', 'ERROR', 'Could not release Hyprland input before disconnect', (), OSError, error)])
        failed = Native()
        failed.roundtrip = disconnected
        self.remote._connect = lambda: failed
        self.remote.request_again()
        self.remote._thread.join(waiting.HANG_SECONDS)
        self.assertFalse(self.remote.ready.is_set())
        replacement = Native()
        entered, proceed = threading.Event(), threading.Event()
        def acknowledge():
            entered.set()
            proceed.wait(waiting.HANG_SECONDS)
        replacement.roundtrip = acknowledge
        self.remote._connect = lambda: replacement
        self.remote.request_again()
        try:
            self.assertTrue(waiting.happened(entered))
            self.assertFalse(self.remote.ready.is_set())
            self.assertIn(('key', replacement.next_id, 30, False), replacement.events)
        finally:
            proceed.set()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertEqual(self.remote.pressed, set())
        replacement.drain = disconnected
        self.remote._thread.join(waiting.HANG_SECONDS)
        final = Native()
        self.remote._connect = lambda: final
        self.remote.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertFalse(any(event[0] == 'key' for event in final.events))

    def test_a_press_written_before_a_transport_error_is_released_after_retry(self):
        key = self.native.key
        error = OSError('synthetic compositor disconnection')
        def disconnected(*args):
            raise error
        def write_then_disconnect(*args):
            key(*args)
            self.native.key = self.native.drain = disconnected
            disconnected()
        with self.assertLogs(inject_hyprland.LOGGER, level='ERROR') as logged:
            self.native.key = write_then_disconnect
            inject_hyprland.inject_key('a', True)
            waiting.ended(self.remote._thread)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [('inject_hyprland', 'ERROR', 'Could not release Hyprland input before disconnect', (), OSError, error)])
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(self.remote.pressed, set())
        replacement = Native()
        self.remote._connect = lambda: replacement
        self.remote.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertIn(('key', self.remote.keyboard, 30, False), replacement.events)

    def test_teardown_keeps_release_identities_when_acknowledgement_fails(self):
        inject_hyprland.inject_key('a', True)
        inject_hyprland.inject_key('Ж', True)
        inject_hyprland.inject_mouse_button('left', True)
        self.flush()
        def disconnected(*args):
            raise OSError('synthetic lost compositor acknowledgement')
        self.native.roundtrip = disconnected
        with self.assertRaises(OSError):
            self.remote.release()
        self.assertFalse(self.remote.pressed or self.remote.characters or self.remote.buttons)
        self.native.drain = disconnected
        self.remote._thread.join(waiting.HANG_SECONDS)
        replacement = Native()
        self.remote._connect = lambda: replacement
        self.remote.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertIn(('key', self.remote.keyboard, 30, False), replacement.events)
        self.assertIn(('button', 0x110, False), replacement.events)
        unicode_map = next(event for event in replacement.events
                           if event[0] == 'keymap' and 'U0416' in event[2])
        self.assertIn(('key', unicode_map[1], 1, False), replacement.events)

    def test_normal_up_keeps_its_identity_until_the_compositor_acknowledges_it(self):
        for kind, name, code in (('key', 'a', 30), ('key', 'Ж', 1), ('button', 'left', 0x110)):
            with self.subTest(name=name):
                action = (inject_hyprland.inject_key if kind == 'key'
                          else inject_hyprland.inject_mouse_button)
                action(name, True)
                self.flush()
                native = self.remote.native
                send = getattr(native, kind)
                error = OSError('synthetic lost compositor acknowledgement')
                def disconnected(*args):
                    raise error
                def lose_acknowledgement(*args):
                    send(*args)
                    if not args[-1]:
                        native.roundtrip = native.drain = disconnected
                with self.assertLogs(inject_hyprland.LOGGER, level='ERROR') as logged:
                    setattr(native, kind, lose_acknowledgement)
                    action(name, False)
                    waiting.ended(self.remote._thread)
                self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                                 [('inject_hyprland', 'ERROR', 'Could not release Hyprland input before disconnect', (), OSError, error)])
                self.assertFalse(self.remote._thread.is_alive())
                replacement = Native()
                self.remote._connect = lambda: replacement
                self.remote.request_again()
                self.assertTrue(waiting.happened(self.remote.ready))
                if kind == 'button':
                    self.assertIn(('button', code, False), replacement.events)
                else:
                    keyboard = self.remote.keyboard
                    if name == 'Ж':
                        maps = [event for event in replacement.events
                                if event[0] == 'keymap' and 'U0416' in event[2]]
                        self.assertTrue(maps)
                        keyboard = maps[0][1]
                    self.assertIn(('key', keyboard, code, False), replacement.events)

    def test_text_preserves_a_character_held_before_the_paste(self):
        inject_hyprland.inject_key('a', True)
        inject_hyprland.inject_text('a')
        self.flush()
        self.assertIn(30, self.remote.pressed)
        inject_hyprland.inject_key('a', False)
        self.flush()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertEqual(keys, [(30, True), (30, False), (30, True), (30, False),
                                (30, True), (30, False)])

    def test_text_preserves_a_mouse_drag(self):
        inject_hyprland.inject_mouse_button('left', True)
        inject_hyprland.inject_text('a')
        self.flush()
        self.assertEqual(self.remote.buttons, {0x110})
        self.assertNotIn(('button', 0x110, False), self.native.events)

    def test_text_preserves_a_held_unicode_keyboard(self):
        inject_hyprland.inject_key('Ж', True)
        self.flush()
        keyboard = self.remote.characters['Ж']
        inject_hyprland.inject_text('Ж')
        self.flush()
        self.assertEqual(self.remote.characters, {'Ж': keyboard})
        inject_hyprland.inject_key('Ж', False)
        self.flush()
        self.assertIn(('destroy', keyboard), self.native.events)

    def tearDown(self):
        self.remote.stop()
        self.patch.stop()

    def test_inject_cased_key_types_the_senders_case_under_this_caps_lock(self):
        # GitHub #64: a Hyprland receiver, like X11 and the portal, types a caps_case peer's
        # letters in their case with Caps Lock on here, and never presses the lock for it.
        inject_hyprland.inject_key('caps_lock', True)
        inject_hyprland.inject_key('caps_lock', False)
        self.flush()
        self.assertEqual(self.remote.locks, 2)
        self.native.events.clear()
        for letter in ('a', 'A'):
            inject_hyprland.inject_cased_key(letter, True, 'a')
            inject_hyprland.inject_cased_key(letter, False, 'a')
        self.flush()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertEqual(keys, [(42, True), (30, True), (30, False), (42, False), (30, True), (30, False)])

    def flush(self):
        event = threading.Event()
        self.remote.submit(lambda session: event.set())
        self.assertTrue(waiting.happened(event))

    def test_named_chord_and_text_reach_virtual_keyboard_and_release_on_stop(self):
        inject_hyprland.inject_key('ctrl', True)
        inject_hyprland.inject_key('a', True, 'a')
        inject_hyprland.inject_mouse_button('left', True)
        self.flush()
        self.remote.stop()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertEqual(keys, [(29, True), (30, True), (29, False), (30, False)])
        self.assertIn(('button', 0x110, False), self.native.events)
        self.assertTrue(self.native.closed)

    def test_unicode_uses_owned_keymap_and_releases_before_destruction(self):
        inject_hyprland.inject_key('Ж', True)
        inject_hyprland.inject_key('Ж', False)
        self.flush()
        maps = [event for event in self.native.events if event[0] == 'keymap']
        self.assertIn('U0416', maps[-1][2])
        keyboard = maps[-1][1]
        self.assertIn(('key', keyboard, 1, True), self.native.events)
        self.assertLess(self.native.events.index(('key', keyboard, 1, False)),
                        self.native.events.index(('destroy', keyboard)))

    def test_text_temporarily_releases_and_restores_remote_modifiers(self):
        inject_hyprland.inject_key('ctrl', True)
        inject_hyprland.inject_text('Ж')
        self.flush()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertEqual(keys, [(29, True), (29, False), (1, True), (1, False), (29, True)])

    def test_text_case_is_independent_of_the_temporarily_released_modifier(self):
        inject_hyprland.inject_key('ctrl', True)
        inject_hyprland.inject_text('A')
        self.flush()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertIn((42, True), keys)
        self.assertEqual(keys[-1], (29, True))

    def test_chord_character_releases_its_original_code_after_modifier_release(self):
        inject_hyprland.inject_key('ctrl', True)
        inject_hyprland.inject_key('Ж', True, 'a')
        inject_hyprland.inject_key('ctrl', False)
        inject_hyprland.inject_key('Ж', False, 's')
        self.flush()
        keys = [event[2:] for event in self.native.events if event[0] == 'key']
        self.assertEqual(keys, [(29, True), (30, True), (29, False), (30, False)])

    def test_pointer_landing_and_scroll_use_existing_desktop_geometry(self):
        from core.return_edge import Rect
        with mock.patch.object(desktop_portal, 'monitors', return_value=[Rect(-200, 0, 1000, 700)]):
            inject_hyprland.move_to(-100, 150)
            inject_hyprland.inject_mouse_move(5, -2)
            inject_hyprland.inject_scroll_phased(3, 2, 4, 0)
            self.flush()
        self.assertIn(('absolute', -100, 150, (-200, 0, 1000, 700)), self.native.events)
        self.assertIn(('motion', 5, -2), self.native.events)
        self.assertIn(('scroll', 3, 2, 'pixel', 4, 0), self.native.events)

    def test_place_keeps_cached_position_when_native_absolute_raises(self):
        from core.return_edge import Rect
        self.addCleanup(setattr, desktop_portal, '_position', None)
        self.addCleanup(desktop_portal.set_zones, [])
        self.addCleanup(desktop_portal.set_captured, False)
        desktop_portal.set_zones([Rect(0, 0, 1920, 1080)])
        desktop_portal.set_captured(False)
        desktop_portal.note_position(400, 300)

        original = self.native.absolute
        def failing_absolute(*_args):
            raise OSError('synthetic absolute move failure')
        self.native.absolute = failing_absolute
        try:
            with self.assertRaises(OSError):
                self.remote.place(100, 200)
        finally:
            self.native.absolute = original
        self.assertEqual(desktop_portal.position(), (400, 300))

        desktop_portal.set_cursor_position(100, 200)
        self.flush()
        self.assertIn(('absolute', 100, 200, (0, 0, 1920, 1080)), self.native.events)
        self.assertEqual(desktop_portal.position(), (100, 200))

    def test_beta16_receiver_dispatches_legacy_scroll_to_the_native_injector(self):
        from core import protocol, receiver
        from types import SimpleNamespace
        link = SimpleNamespace(peer_platform='macos', pointer_gesture=[])
        responder = receiver.LinkResponder(None, lambda: {}, status_callback=None, injector=inject_hyprland)
        read = protocol.read_input(protocol.scroll_msg(3, 2, 'pixel', 1))
        responder._inject_locked(link, read)
        self.flush()
        self.assertIn(('scroll', 3, 2, 'pixel', 0, 0), self.native.events)

    def test_release_all_discards_queued_old_generation_input(self):
        entered, resume = threading.Event(), threading.Event()
        self.remote.submit(lambda session: (entered.set(), resume.wait(waiting.HANG_SECONDS)))
        self.assertTrue(waiting.happened(entered))
        inject_hyprland.inject_key('a', True)
        inject_hyprland.release_all()
        resume.set()
        self.flush()
        self.assertFalse(any(event[0] == 'key' and event[-1] for event in self.native.events))

    def test_a_stopped_backend_never_reconnects_for_input(self):
        self.remote.stop()
        inject_hyprland.inject_key('a', True)
        time.sleep(.02)
        self.assertTrue(self.native.closed)
        self.assertFalse(self.remote.ready.is_set())

    def test_cancelling_active_text_stops_it_without_restoring_held_modifiers(self):
        inject_hyprland.inject_key('ctrl', True)
        self.flush()
        key = self.native.key
        def cancel_after_first_character(keyboard, code, down):
            key(keyboard, code, down)
            if keyboard != self.remote.keyboard and not down:
                self.remote.release_all()
        self.native.key = cancel_after_first_character
        finished = threading.Event()
        self.remote.submit(lambda session: (session.text('ЖЯЖЯ'), finished.set()))
        self.assertTrue(waiting.happened(finished))
        character_presses = [event for event in self.native.events
                             if event[0] == 'key' and event[1] != self.remote.keyboard and event[-1]]
        self.assertEqual(len(character_presses), 1)
        control_presses = [event for event in self.native.events
                           if event[0] == 'key' and event[2:] == (29, True)]
        self.assertEqual(len(control_presses), 1)


class HyprlandClipboardFallbackTests(unittest.TestCase):
    """Hyprland's portal has no Clipboard interface and this backend opens no RemoteDesktop session,
    so each Remote session itself tells clipboard_portal to start and stop its Wayland fallback."""

    def setUp(self):
        self.calls = []
        self.lock = threading.Lock()
        self.reported = threading.Event()
        self.ended = threading.Event()
        self.natives = []
        self.remote = inject_hyprland.Remote(connect=self.connect, keymap=lambda text: Keymap(), carrier=None)
        for patch in (mock.patch.object(inject_hyprland, '_remote', self.remote),
                      mock.patch.object(inject_portal, 'on_clipboard_state', self.state),
                      mock.patch.object(inject_portal, 'on_clipboard_stop', self.stopped)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.remote.stop)

    def connect(self):
        native = Native()
        self.natives.append(native)
        return native

    def state(self, enabled):
        with self.lock:
            self.calls.append(('state', enabled, self.remote.ready.is_set(),
                               threading.current_thread() is self.remote._thread))
        self.reported.set()

    def stopped(self):
        with self.lock:
            self.calls.append(('stop',))
        self.ended.set()

    def recorded(self):
        with self.lock:
            return list(self.calls)

    def flush(self):
        done = threading.Event()
        self.remote.submit(lambda session: done.set())
        self.assertTrue(waiting.happened(done))

    def test_start_reports_the_state_on_the_worker_before_ready_and_stop_ends_the_fallback(self):
        proceed = threading.Event()
        def slow_connect():
            self.assertTrue(waiting.happened(proceed))
            return self.connect()
        self.remote._connect = slow_connect
        inject_hyprland.start()
        # start() runs on the Qt UI thread, so it must not open the fallback itself.
        self.assertEqual(self.recorded(), [])
        proceed.set()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertEqual(self.recorded(), [('state', False, False, True)])
        inject_hyprland.stop()
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(self.recorded()[0], ('state', False, False, True))
        self.assertEqual(set(self.recorded()[1:]), {('stop',)})

    def test_repeated_start_leaves_the_live_fallback_alone(self):
        inject_hyprland.start()
        self.assertTrue(waiting.happened(self.remote.ready))
        inject_hyprland.start()
        inject_hyprland.start()
        self.flush()
        self.assertEqual(self.recorded(), [('state', False, False, True)])

    def test_start_after_stop_starts_no_fallback(self):
        inject_hyprland.start()
        self.assertTrue(waiting.happened(self.remote.ready))
        inject_hyprland.stop()
        before = self.recorded()
        inject_hyprland.start()
        inject_hyprland.request_again()
        self.assertFalse(self.remote._thread.is_alive())
        self.assertEqual(self.recorded(), before)

    def test_lazy_start_from_input_reports_the_state(self):
        # A freshly paired session starts the injector from its first input, not from start().
        inject_hyprland.inject_key('a', True)
        self.assertTrue(waiting.happened(self.reported))
        self.flush()
        self.assertEqual(self.recorded(), [('state', False, False, True)])
        inject_hyprland.inject_key('a', False)
        self.flush()

    def test_disconnect_ends_the_fallback_and_request_again_restarts_it(self):
        inject_hyprland.start()
        self.assertTrue(waiting.happened(self.remote.ready))
        first = self.remote._thread
        def disconnected(*args):
            raise OSError('synthetic compositor disconnection')
        with self.assertLogs(inject_hyprland.LOGGER, level='WARNING'):
            self.natives[-1].drain = disconnected
            waiting.ended(first)
        self.assertFalse(first.is_alive())
        self.assertTrue(self.ended.is_set())
        self.assertEqual(self.recorded(), [('state', False, False, True), ('stop',)])
        self.reported.clear()
        inject_hyprland.request_again()
        self.assertTrue(waiting.happened(self.remote.ready))
        self.assertTrue(waiting.happened(self.reported))
        self.assertEqual(self.recorded(), [('state', False, False, True), ('stop',), ('state', False, False, True)])

    def test_failed_connect_reports_no_clipboard_state(self):
        def refused():
            raise OSError('no virtual keyboard protocol')
        self.remote._connect = refused
        with self.assertLogs(inject_hyprland.LOGGER, level='WARNING'):
            inject_hyprland.start()
            waiting.ended(self.remote._thread)
        self.assertFalse(self.remote._thread.is_alive())
        self.assertNotIn(('state', False, False, True), self.recorded())
        self.assertEqual(self.recorded(), [('stop',)])


if __name__ == '__main__':
    unittest.main()
