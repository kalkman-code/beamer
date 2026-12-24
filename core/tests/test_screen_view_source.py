import unittest
import threading
import sys
import types
from unittest.mock import patch

from win_app import screen_view_source as source
from core.tests import waiting


class LocalInputStub:
    def begin_local_decision(self, generation=1):
        return 1

    def bind_local_decision(self, token, generation, prompt, affirmative):
        return bool(token and generation and prompt and affirmative)

    def consume_local_decision(self, token, generation=1):
        return token == 1

    def cancel_local_decision(self, token, generation):
        return None


def accept(decided, prompt=101):
    if decided.bind_prompt(prompt, prompt + 1) is not True:
        raise AssertionError('local approval prompt did not bind')
    decided(True)

class ScreenViewSourceTests(unittest.TestCase):
    def test_disabled_module_gate_does_not_construct_native_or_consent_ui(self):
        with patch.object(source, '_default_source') as factory:
            self.assertFalse(source.WINDOWS_SOURCE_QUALIFIED)
            self.assertFalse(source.available())
            factory.assert_not_called()

    def test_configure_initialises_when_no_production_source_exists(self):
        previous = source._production
        source._production = None
        try:
            helper = object()
            approval_ui = object()
            indicator_factory = object()
            source.configure(helper, approval_ui, indicator_factory)
            self.assertIsInstance(source._production, source.SourceController)
            self.assertIs(source._production._helper, helper)
            self.assertIs(source._production._approval_ui, approval_ui)
            self.assertIs(source._production._indicator_factory, indicator_factory)
            self.assertFalse(source._production._qualified)
        finally:
            source._production = previous

    def test_default_source_composes_with_fake_qt_and_ui_modules(self):
        previous = source._production
        source._production = None
        app_thread = object()

        class FakeApplication:
            @staticmethod
            def instance():
                return app

            def thread(self):
                return app_thread

        app = FakeApplication()
        qt_widgets = types.ModuleType('PySide6.QtWidgets')
        qt_widgets.QApplication = FakeApplication
        qt_core = types.ModuleType('PySide6.QtCore')
        qt_core.QThread = type('QThread', (), {
            'currentThread': staticmethod(lambda: app_thread),
        })
        pyside = types.ModuleType('PySide6')
        pyside.__path__ = []
        ui_module = types.ModuleType('win_app.screen_view_source_ui')
        helper = object()
        approval_ui = object()
        indicator_factory = object()
        cancel_calls = []
        owner = types.SimpleNamespace(
            approval_ui=approval_ui,
            indicator_factory=indicator_factory,
            cancel_pending=lambda: cancel_calls.append('cancelled'))
        ui_module.create_consent_ui = lambda: owner

        with patch.dict(sys.modules, {
                'PySide6': pyside,
                'PySide6.QtWidgets': qt_widgets,
                'PySide6.QtCore': qt_core,
                'win_app.screen_view_source_ui': ui_module,
        }), patch.object(source, 'NativeCaptureHelper', return_value=helper) as factory:
            try:
                controller = source._default_source()
                self.assertIs(source._production, controller)
                factory.assert_called_once_with()
                self.assertIs(controller._helper, helper)
                self.assertIs(controller._approval_ui, approval_ui)
                self.assertIs(controller._indicator_factory, indicator_factory)
                self.assertFalse(controller._qualified)
                controller._pending_generation = 3
                controller.stop('test-cancel')
                self.assertEqual(cancel_calls, ['cancelled'])
            finally:
                source._production = previous

    def test_stop_cancels_pending_consent_after_releasing_controller_lock(self):
        from win_app.screen_view_source import SourceController

        events = []
        controller = None

        def cancel_pending():
            start = threading.Barrier(2)
            result = []

            def acquire_from_another_thread():
                start.wait()
                acquired = controller._lock.acquire(blocking=False)
                result.append(acquired)
                if acquired:
                    controller._lock.release()

            worker = threading.Thread(target=acquire_from_another_thread)
            worker.start()
            start.wait()
            worker.join()
            events.extend(result)

        controller = SourceController(cancel_pending=cancel_pending)
        controller._pending_generation = 1
        controller.stop("timeout")
        self.assertEqual(events, [True])

    def test_helper_without_prompt_binding_is_unavailable(self):
        from win_app.screen_view_source import SourceController

        ui_calls = []

        class HelperWithoutBinding:
            qualified = True

            def begin_local_decision(self, _generation):
                return 1

            def consume_local_decision(self, _token, _generation):
                return True

        controller = SourceController(
            HelperWithoutBinding(),
            lambda *_args: ui_calls.append(True),
            lambda *_args: object(),
            qualified=True)

        self.assertFalse(controller.available())
        with self.assertRaises(source.ScreenViewUnavailable):
            controller.request_approval('Viewer', 'small', lambda *_: None, lambda: None)
        self.assertEqual(ui_calls, [])

    def test_native_decisions_bind_each_prompt_and_stop_cancels_pending_token(self):
        from win_app.screen_view_source import SourceController

        events = []

        class Helper(LocalInputStub):
            def __init__(self):
                self.next_token = 40
                self.bound = set()

            def begin_local_decision(self, _generation):
                self.next_token += 1
                return self.next_token

            def bind_local_decision(self, token, generation, prompt, affirmative):
                events.append(('bind', token, generation, prompt, affirmative))
                self.bound.add(token)
                return True

            def consume_local_decision(self, token, _generation):
                events.append(('consume', token))
                return token in self.bound

            def cancel_local_decision(self, token, _generation):
                events.append(('cancel', token))
                self.bound.discard(token)

            def select_primary_display(self):
                return type('Selection', (), {'display_id': 'display-bound'})()

        helper = Helper()
        pending = []

        def approval_ui(_name, _profile, _display, _scope, decided):
            if _display is None:
                accept(decided)
            else:
                decided.bind_prompt(201, 202)
                pending.append(decided)

        controller = SourceController(helper, approval_ui, lambda *_: None, qualified=True)
        approvals = []
        controller.request_approval('Viewer', 'small', approvals.append, lambda: None)
        self.assertEqual(events[:2], [('bind', 41, 1, 101, 102), ('consume', 41)])
        self.assertEqual(len(pending), 1)
        self.assertEqual(events[2], ('bind', 42, 1, 201, 202))

        controller.stop('cancel-pending-scoped-decision')
        self.assertIn(('cancel', 42), events)
        pending[0](True)
        self.assertEqual(approvals, [])

    def test_unqualified_backend_declines_without_opening_picker_or_approving(self):
        approved, declined = [], []
        with self.assertRaises(RuntimeError) as raised:
            source.request_approval('Synthetic viewer', 'expanded', approved.append, declined.append)
        self.assertEqual(type(raised.exception).__name__, 'ScreenViewUnavailable')
        self.assertEqual(str(raised.exception), source.UNAVAILABLE_REASON)
        self.assertEqual(approved, [])
        self.assertEqual(declined, [])

    def test_unqualified_backend_cannot_start_capture_or_request_keyframe(self):
        self.assertFalse(source.available())
        with self.assertRaises(RuntimeError) as raised:
            source.start(object(), lambda *_: self.fail('frame callback fired'),
                         lambda *_: self.fail('unsafe callback fired'))
        self.assertEqual(type(raised.exception).__name__, 'ScreenViewUnavailable')
        self.assertFalse(source.request_keyframe())
        self.assertIsNone(source.stop('synthetic-stop'))

    def test_attended_approval_binds_display_and_indicator_precedes_native_start(self):
        from win_app.screen_view_source import SourceController

        events = []
        test_case = self

        class Selection:
            display_id = 'display-7'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                events.append('select-primary-display')
                return Selection()

            def start(self, selection, generation, profile, on_frame, on_unsafe):
                events.append(('start', selection.display_id, generation, profile))
                self.on_frame = on_frame
                self.on_unsafe = on_unsafe

            def stop(self):
                test_case.assertEqual(unsafe, ['local-stop'])
                events.append('helper-stop')

            def release_selection(self, selection):
                events.append(('release', selection.display_id))

            def request_keyframe(self):
                return True

        class Indicator:
            def close(self):
                events.append('indicator-close')

        def approve_ui(viewer_name, profile, display_id, scope, decided):
            events.append(('approval-ui', viewer_name, profile, display_id, scope))
            accept(decided, 111 if display_id is None else 211)

        def indicator_factory(viewer_name, stop):
            events.append(('indicator-open', viewer_name))
            self.local_stop = stop
            return Indicator()

        helper = Helper()
        controller = SourceController(helper, approve_ui, indicator_factory, qualified=True)
        approvals, frames, unsafe = [], [], []
        controller.request_approval('Paired viewer', 'expanded', approvals.append,
                                     lambda: self.fail('approval declined'))
        approval = approvals[0]
        controller.start(approval, lambda *frame: frames.append(frame), unsafe.append)
        self.assertEqual(events[:4], [
            ('approval-ui', 'Paired viewer', 'expanded', None, None),
            'select-primary-display',
            ('approval-ui', 'Paired viewer', 'expanded', 'display-7',
             'screen-visible-content'),
            ('indicator-open', 'Paired viewer')])
        self.assertEqual(events[4], ('start', 'display-7', approval.generation, 'expanded'))
        helper.on_frame(b'synthetic-au', True, 123)
        self.assertEqual(frames, [(b'synthetic-au', True, 123)])
        self.assertTrue(controller.request_keyframe())
        self.local_stop()
        self.assertEqual(unsafe, ['local-stop'])
        helper.on_frame(b'late-au', True, 124)
        self.assertEqual(frames, [(b'synthetic-au', True, 123)])
        self.assertEqual(events[-3:], ['helper-stop', ('release', 'display-7'),
                                      'indicator-close'])
        self.assertFalse(controller.request_keyframe())

    def test_denial_and_pending_revocation_never_open_picker(self):
        from win_app.screen_view_source import SourceController

        calls = []

        class Helper(LocalInputStub):
            def select_primary_display(self):
                calls.append('select-primary-display')
                return type('Selection', (), {'display_id': 'display-1'})()

        controller = SourceController(Helper(),
                                      lambda _name, _profile, _display, _scope, decided: decided(False),
                                      lambda *_: self.fail('indicator must not open'),
                                      qualified=True)
        declined = []
        controller.request_approval('Viewer', 'small', lambda *_: self.fail('approved'),
                                    lambda: declined.append(True))
        self.assertEqual(declined, [True])
        self.assertEqual(calls, [])

        pending = []
        controller._approval_ui = lambda _name, _profile, _display, _scope, decided: pending.append(decided)
        approved = []
        controller.request_approval('Viewer', 'small', approved.append, lambda: None)
        with self.assertRaises(RuntimeError):
            controller.request_approval('Second viewer', 'small', lambda *_: None,
                                         lambda: None)
        controller.stop('cancel-before-local-decision')
        pending[0](True)
        self.assertEqual(approved, [])
        self.assertEqual(calls, [])

    def test_picker_result_after_stop_is_released_without_opening_scope_prompt(self):
        from win_app.screen_view_source import SourceController

        entered_picker = threading.Event()
        finish_picker = threading.Event()
        released = []
        scope_prompts = []

        class Selection:
            display_id = 'display-3'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                entered_picker.set()
                finish_picker.wait(2)
                return Selection()

            def release_selection(self, selection):
                released.append(selection)

        def approval_ui(_name, _profile, display_id, _scope, decided):
            if display_id is None:
                accept(decided)
            else:
                scope_prompts.append(display_id)

        controller = SourceController(Helper(), approval_ui, lambda *_: None, qualified=True)
        request_thread = threading.Thread(
            target=controller.request_approval,
            args=('Viewer', 'small', lambda *_: self.fail('stale approval dispatched'),
                  lambda: None))
        request_thread.start()
        self.assertTrue(waiting.happened(entered_picker))
        controller.stop('local-cancel-during-picker')
        finish_picker.set()
        waiting.ended(request_thread)

        self.assertFalse(request_thread.is_alive())
        self.assertEqual(scope_prompts, [])
        self.assertEqual(len(released), 1)

    def test_scoped_decision_is_consumed_once_after_selection_transfer(self):
        from win_app.screen_view_source import SourceController

        decisions = []
        released = []

        class Selection:
            display_id = 'display-4'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                return Selection()

            def release_selection(self, selection):
                released.append(selection)

        def approval_ui(_name, _profile, display_id, _scope, decided):
            if display_id is None:
                accept(decided)
            else:
                decided.bind_prompt(201, 202)
                decisions.append(decided)

        controller = SourceController(Helper(), approval_ui, lambda *_: None, qualified=True)
        approvals = []
        controller.request_approval('Viewer', 'small', approvals.append, lambda: None)
        decisions[0](True)
        approval = approvals[0]
        decisions[0](False)

        self.assertEqual(len(approvals), 1)
        self.assertIs(controller._approval, approval)
        self.assertEqual(released, [])

    def test_stop_releases_pending_selection_once_if_scoped_prompt_never_returns(self):
        from win_app.screen_view_source import SourceController

        decisions = []
        released = []

        class Selection:
            display_id = 'display-5'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                return Selection()

            def release_selection(self, selection):
                released.append(selection)

        def approval_ui(_name, _profile, display_id, _scope, decided):
            if display_id is None:
                accept(decided)
            else:
                decided.bind_prompt(201, 202)
                decisions.append(decided)

        controller = SourceController(Helper(), approval_ui, lambda *_: None, qualified=True)
        declined = []
        controller.request_approval('Viewer', 'small', lambda *_: self.fail('approved'),
                                    lambda: declined.append(True))
        controller.stop('local-stop-during-scoped-prompt')
        decisions[0](True)

        self.assertEqual(len(released), 1)
        self.assertEqual(declined, [])
        self.assertIsNone(controller._pending_selection)

    def test_prompt_error_after_synchronous_approval_stops_before_single_release(self):
        from win_app.screen_view_source import SourceController

        events = []

        class Selection:
            display_id = 'display-6'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                return Selection()

            def start(self, *_args):
                events.append('native-start')

            def stop(self):
                events.append('native-stop')

            def release_selection(self, _selection):
                events.append('selection-release')

        class Indicator:
            def close(self):
                events.append('indicator-close')

        def approval_ui(_name, _profile, display_id, _scope, decided):
            accept(decided, 111 if display_id is None else 211)
            if display_id is not None:
                raise RuntimeError('prompt teardown failed')

        controller = SourceController(
            Helper(), approval_ui, lambda *_: Indicator(), qualified=True)
        declined = []
        controller.request_approval(
            'Viewer', 'small',
            lambda approval: controller.start(approval, lambda *_: None, lambda *_: None),
            lambda: declined.append(True))

        self.assertEqual(events, [
            'native-start', 'native-stop', 'selection-release', 'indicator-close'])
        self.assertEqual(declined, [])
        self.assertFalse(controller._running)

    def test_stop_serialises_after_native_start_and_revokes_before_cleanup(self):
        from win_app.screen_view_source import SourceController

        events = []
        start_entered = threading.Event()
        release_start = threading.Event()
        stop_entered = threading.Event()
        release_native_stop = threading.Event()
        native_stop_entered = threading.Event()

        class Selection:
            display_id = 'display-2'

        class Helper(LocalInputStub):
            def select_primary_display(self):
                return Selection()

            def start(self, _selection, _generation, _profile, _frame, _unsafe):
                events.append('native-start-enter')
                start_entered.set()
                release_start.wait(2)
                events.append('native-start-return')

            def stop(self):
                events.append('native-stop')
                native_stop_entered.set()
                release_native_stop.wait(2)

            def release_selection(self, _selection):
                events.append('release-selection')

        class Indicator:
            def close(self):
                events.append('indicator-close')

        controller = SourceController(
            Helper(),
            lambda _name, _profile, display_id, _scope, decided: accept(
                decided, 111 if display_id is None else 211),
            lambda _name, stop: Indicator(), qualified=True)
        approvals = []
        controller.request_approval('Viewer', 'small', approvals.append, lambda: None)
        start_thread = threading.Thread(
            target=controller.start,
            args=(approvals[0], lambda *_: None, lambda *_: None))
        start_thread.start()
        self.assertTrue(waiting.happened(start_entered))

        def stop_source():
            stop_entered.set()
            controller.stop('local-stop')

        stop_thread = threading.Thread(target=stop_source)
        stop_thread.start()
        self.assertTrue(waiting.happened(stop_entered))
        self.assertNotIn('native-stop', events)
        release_start.set()
        self.assertTrue(waiting.happened(native_stop_entered))
        with self.assertRaises(RuntimeError):
            controller.request_approval('Second viewer', 'small', lambda *_: None,
                                        lambda: None)
        release_native_stop.set()
        waiting.ended(start_thread)
        stop_thread.join(2)
        self.assertFalse(start_thread.is_alive())
        self.assertFalse(stop_thread.is_alive())
        self.assertLess(events.index('native-start-return'), events.index('native-stop'))
        self.assertLess(events.index('native-stop'), events.index('release-selection'))
        self.assertLess(events.index('release-selection'), events.index('indicator-close'))

    def test_indicator_stop_during_creation_revokes_before_native_start(self):
        events, approvals, unsafe = [], [], []
        selection = type('Selection', (), {'display_id': 'display-1'})()
        helper = type('Helper', (LocalInputStub,), {
            'select_primary_display': lambda _self: selection,
            'start': lambda *_args: events.append('native-start'),
            'release_selection': lambda *_args: events.append('release'),
        })()
        indicator = type('Indicator', (), {'close': lambda _self: events.append('close')})()

        def make_indicator(_viewer, stop):
            stop()
            return indicator

        controller = source.SourceController(
            helper,
            lambda _name, _profile, _display, _scope, decide: accept(decide),
            make_indicator, qualified=True)
        controller.request_approval('Viewer', 'small', approvals.append, lambda: None)
        with self.assertRaises(source.ScreenViewUnavailable):
            controller.start(approvals[0], lambda *_args: None, unsafe.append)
        self.assertNotIn('native-start', events)
        self.assertEqual(unsafe, ['local-stop'])

    def test_native_selection_requires_explicit_displayconfig_identity(self):
        identity = source.DisplayIdentity(
            gdi_name=r'\\.\DISPLAY1',
            target_device_path=r'\\?\DISPLAY#SYNTHETIC#TARGET',
            source_adapter_luid=(0, 7), source_id=1,
            target_adapter_luid=(0, 7), target_id=0)
        self.assertEqual(identity.display_id,
                         r'\\.\DISPLAY1|\\?\DISPLAY#SYNTHETIC#TARGET|0:7:1|0:7:0')
        self.assertEqual(source.DisplayIdentity.from_native_id(identity.display_id), identity)
        with self.assertRaises(ValueError):
            source.DisplayIdentity(
                gdi_name=r'\\.\DISPLAY2',
                target_device_path=r'\\?\DISPLAY#SYNTHETIC#TARGET',
                source_adapter_luid=(0, 7), source_id=1,
                target_adapter_luid=(0, 7), target_id=0)

    def test_native_helper_never_uses_os_picker_fallback(self):
        helper = object.__new__(source.NativeCaptureHelper)
        helper.qualified = True
        helper._handle = 55
        helper._lib = type('Lib', (), {
            'BSVSelectPrimaryDisplay': staticmethod(lambda handle: 0),
        })()
        with self.assertRaises(source.ScreenViewUnavailable) as raised:
            helper.select_primary_display()
        self.assertEqual(str(raised.exception), 'display-selection-unavailable')

    def test_native_helper_rejects_stale_generation_before_frame_delivery(self):
        import ctypes

        helper = object.__new__(source.NativeCaptureHelper)
        helper.qualified = True
        helper._handle = 55
        helper._frame_callback = None
        helper._unsafe_callback = None
        selection = source._NativeSelection(helper, 66, 'display-1')
        unsafe, frames = [], []
        payload = ctypes.create_string_buffer(b'synthetic-au')

        class Lib:
            @staticmethod
            def BSVStart(_handle, _selection, _generation, _profile,
                         frame_callback, unsafe_callback, _context):
                frame_callback(None, ctypes.cast(payload, ctypes.POINTER(ctypes.c_uint8)),
                               len(b'synthetic-au'), 1, 123, 6)
                return 1

        helper._lib = Lib()
        helper.start(selection, 7, 'small', frames.append, unsafe.append)
        self.assertEqual(frames, [])
        self.assertEqual(unsafe, ['native-generation-mismatch'])

    def test_remote_or_injected_approval_input_is_declined_before_display_selection(self):
        events = []

        class Helper(LocalInputStub):
            def begin_local_decision(self, _generation):
                events.append('begin-local-decision')
                return 9

            def consume_local_decision(self, token, _generation):
                events.append(('consume-local-decision', token))
                return False

            def select_primary_display(self):
                events.append('select-display')
                raise AssertionError('untrusted input must not select a display')

        controller = source.SourceController(
            Helper(),
            lambda _name, _profile, _display, _scope, decide: decide(True),
            lambda *_args: self.fail('untrusted input must not open an indicator'),
            qualified=True)
        declined = []
        controller.request_approval('Viewer', 'small',
                                    lambda *_args: self.fail('untrusted input approved'),
                                    lambda: declined.append(True))
        self.assertEqual(events, ['begin-local-decision', ('consume-local-decision', 9)])
        self.assertEqual(declined, [True])

    def test_remote_or_injected_scoped_input_is_declined_before_approval(self):
        events, approvals, declined = [], [], []
        tokens = iter((1, 2))
        selection = type('Selection', (), {'display_id': 'display-1'})()

        class Helper:
            def begin_local_decision(self, _generation):
                token = next(tokens)
                events.append(('begin-local-decision', token))
                return token

            def bind_local_decision(self, token, generation, prompt, affirmative):
                return bool(token and generation and prompt and affirmative)

            def consume_local_decision(self, token, _generation):
                events.append(('consume-local-decision', token))
                return token == 1

            def cancel_local_decision(self, _token, _generation):
                return None

            def select_primary_display(self):
                events.append('select-primary-display')
                return selection

            def release_selection(self, selected):
                events.append(('release', selected.display_id))

        def approve_ui(_name, _profile, display_id, scope, decide):
            events.append(('approval-ui', display_id, scope))
            accept(decide, 111 if display_id is None else 211)

        controller = source.SourceController(
            Helper(), approve_ui, lambda *_: self.fail('untrusted input must not open an indicator'),
            qualified=True)
        controller.request_approval('Viewer', 'small', approvals.append,
                                     lambda: declined.append(True))
        self.assertEqual(events, [
            ('begin-local-decision', 1), ('approval-ui', None, None),
            ('consume-local-decision', 1),
            'select-primary-display', ('begin-local-decision', 2),
            ('approval-ui', 'display-1', 'screen-visible-content'),
            ('consume-local-decision', 2), ('release', 'display-1')])
        self.assertEqual(approvals, [])
        self.assertEqual(declined, [True])


    def test_indicator_stop_during_creation_revokes_before_native_start(self):
        events, approvals, unsafe = [], [], []
        selection = type('Selection', (), {'display_id': 'display-1'})()
        helper = type('Helper', (LocalInputStub,), {
            'select_primary_display': lambda _self: selection,
            'start': lambda *_args: events.append('native-start'),
            'release_selection': lambda *_args: events.append('release'),
        })()
        indicator = type('Indicator', (), {'close': lambda _self: events.append('close')})()
        def make_indicator(_viewer, stop):
            stop()
            return indicator
        controller = source.SourceController(helper,
            lambda _name, _profile, _display, _scope, decide: accept(decide),
            make_indicator, qualified=True)
        controller.request_approval('Viewer', 'small', approvals.append, lambda: None)
        with self.assertRaises(source.ScreenViewUnavailable):
            controller.start(approvals[0], lambda *_args: None, unsafe.append)
        self.assertNotIn('native-start', events)
        self.assertEqual(unsafe, ['local-stop'])


if __name__ == '__main__':
    unittest.main()
