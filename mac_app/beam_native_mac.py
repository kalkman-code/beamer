"""Current-user Mac Beam operations. Imported only by the native app."""

import ctypes
import os
from pathlib import Path

import AppKit
import ApplicationServices
import Quartz
import objc
from PyObjCTools import AppHelper

import desktop_mac
import input_injector_mac as injector
import keyboard_layout
import macos_compat
from key_codes import KEY_NAME_TO_CODE, SPECIAL_KEY_NAMES, PRINTABLE_KEY_FALLBACKS
from core.beam_runner import RunAbort, StepFailure
from core.beam_store import _check_bindings
from core.beam_native import native_completion


class Backend:
    platform = 'macos'

    def __init__(self, controller, beamer_action):
        self.controller = controller
        self.beamer_action = beamer_action

    def _runtime(self):
        endpoint = self.controller.beam_endpoint
        return endpoint.runtime if endpoint is not None else None

    def session_ready(self):
        try:
            session = Quartz.CGSessionCopyCurrentDictionary()
            if (not session or session.get('kCGSSessionOnConsoleKey') is not True
                    or session.get('kCGSessionLoginDoneKey') is not True
                    or session.get('CGSSessionScreenIsLocked', False)
                    or self.controller.local_actions_backend.suspended):
                return False
            carbon = ctypes.CDLL('/System/Library/Frameworks/Carbon.framework/Carbon')
            secure = carbon.IsSecureEventInputEnabled
            secure.restype = ctypes.c_bool
            if secure():
                return False
            return bool(macos_compat.post_event_access(Quartz, ApplicationServices)
                        and Quartz.CGPreflightListenEventAccess())
        except (AttributeError, OSError, TypeError):
            return None

    def resolve_app(self, identity):
        _check_bindings({'app': {'kind': 'app', 'identity': identity, 'label': 'Application'}})
        if '/' in identity or '\\' in identity:
            return None
        with objc.autorelease_pool():
            url = AppKit.NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(identity)
            if url is None:
                return None
            bundle = AppKit.NSBundle.bundleWithURL_(url)
            if bundle is None or bundle.bundleIdentifier() != identity:
                return None
            _check_bindings({'app': {'kind': 'app', 'identity': identity,
                'label': str(bundle.objectForInfoDictionaryKey_('CFBundleName') or 'Application')}})
            return identity

    def frontmost(self):
        with objc.autorelease_pool():
            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            return str(app.bundleIdentifier()) if app is not None and app.bundleIdentifier() else None

    def displays(self): return desktop_mac.stable_display_map()
    def pointer(self): return desktop_mac.cursor_position()

    def physical_inputs(self):
        state = Quartz.kCGEventSourceStateCombinedSessionState
        held = set()
        names = dict(PRINTABLE_KEY_FALLBACKS)
        names.update(SPECIAL_KEY_NAMES)
        with injector._state_lock:
            names.update({code: name for name, code in injector._held_codes.items()})
        for code in range(128):
            if Quartz.CGEventSourceKeyState(state, code):
                held.add(('key', names.get(code, f'code_{code}')))
        for index, name in enumerate(('left', 'right', 'middle', 'back', 'forward')):
            if Quartz.CGEventSourceButtonState(state, index): held.add(('button', name))
        return held

    def injected_inputs(self):
        with injector._state_lock:
            return ({('key', name) for name in injector._mods_down | set(injector._held_codes)}
                    | {('button', name) for name in injector._buttons_down})

    def physically_held(self, kind, name):
        runtime = self._runtime()
        return runtime is not None and (kind, name) in runtime.hardware_held()

    def forget_owned(self, kind, name):
        with injector._state_lock:
            if kind == 'button': injector._buttons_down.discard(name)
            else:
                injector._mods_down.discard(name)
                injector._held_codes.pop(name, None)

    def supports_key(self, key):
        return (key in KEY_NAME_TO_CODE or key in injector.WINDOWS_ONLY_KEY_CODES
                or len(key) == 1 and keyboard_layout.code_for(key.lower()) is not None)

    def inject_key(self, name, down): injector.inject_key(name, down)
    def inject_text(self, text): injector.inject_text(text)
    def inject_mouse_button(self, name, down): injector.inject_mouse_button(name, down)

    def move(self, x, y):
        event = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved,
                                             Quartz.CGPointMake(x, y), 0)
        if event is None:
            raise StepFailure('Pointer event unavailable')
        injector._post(event)

    def local_file(self, path):
        try:
            with objc.autorelease_pool():
                key = AppKit.NSURLVolumeIsLocalKey
                url = AppKit.NSURL.fileURLWithPath_(str(path))
                values, error = url.resourceValuesForKeys_error_([key], None)
                return bool(error is None and values is not None and values.get(key) is True)
        except (AttributeError, OSError, TypeError):
            return False

    def _open(self, url):
        workspace = AppKit.NSWorkspace.sharedWorkspace()
        handler = workspace.URLForApplicationToOpenURL_(url)
        if handler is None:
            raise StepFailure('No application accepts this object')
        bundle = AppKit.NSBundle.bundleWithURL_(handler)
        if bundle is None or not bundle.bundleIdentifier():
            raise RunAbort('unsupported_context')
        identity = str(bundle.bundleIdentifier())
        if self.resolve_app(identity) is None:
            raise RunAbort('unsupported_context')
        # Pin the validated handler rather than consulting a changed default on another thread.
        configuration = AppKit.NSWorkspaceOpenConfiguration.configuration()
        configuration.setPromptsUserIfNeeded_(False)
        configuration.setAllowsRunningApplicationSubstitution_(False)
        def submit(complete):
            def open_main():
                try:
                    self.before_effect()
                    workspace.openURLs_withApplicationAtURL_configuration_completionHandler_(
                        [url], handler, configuration, lambda app, error: complete(error is None and app is not None))
                except Exception as error:
                    complete(error)
            AppHelper.callAfter(open_main)
        native_completion(submit, self.cancel_event)

    def open_app(self, identity):
        with objc.autorelease_pool():
            workspace = AppKit.NSWorkspace.sharedWorkspace()
            url = workspace.URLForApplicationWithBundleIdentifier_(identity)
            if url is None:
                raise StepFailure('Application unavailable')
            configuration = AppKit.NSWorkspaceOpenConfiguration.configuration()
            configuration.setPromptsUserIfNeeded_(False)
            configuration.setAllowsRunningApplicationSubstitution_(False)
            def submit(complete):
                def open_main():
                    try:
                        self.before_effect()
                        workspace.openApplicationAtURL_configuration_completionHandler_(
                            url, configuration, lambda app, error: complete(error is None and app is not None))
                    except Exception as error:
                        complete(error)
                AppHelper.callAfter(open_main)
            native_completion(submit, self.cancel_event)

    def open_file(self, path):
        with objc.autorelease_pool():
            self._open(AppKit.NSURL.fileURLWithPath_(str(path)))

    def open_url(self, url):
        with objc.autorelease_pool():
            self._open(AppKit.NSURL.URLWithString_(url))

    def beamer(self, action):
        def submit(complete):
            def perform():
                try:
                    self.before_effect()
                    self.beamer_action(action)
                    complete(True)
                except Exception as error:
                    complete(error)
            AppHelper.callAfter(perform)
        native_completion(submit, self.cancel_event)

    def subscribe(self, changed):
        centre = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        names = (AppKit.NSWorkspaceDidActivateApplicationNotification,
                 AppKit.NSWorkspaceSessionDidResignActiveNotification,
                 AppKit.NSWorkspaceSessionDidBecomeActiveNotification)
        observers = [centre.addObserverForName_object_queue_usingBlock_(
            name, None, None, lambda _notice: changed()) for name in names]
        return lambda: [centre.removeObserver_(observer) for observer in observers]
