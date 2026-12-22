"""Fail loudly on any unmocked macOS TCC permission check or request in Mac tests.

Installed before any Mac test module or fixture imports so a headless test run can never
trigger a macOS privacy consent dialog or query live TCC state unmocked.
"""

from collections import Counter
from contextlib import ExitStack
import ctypes
import importlib.abc
import importlib.util
import os
from pathlib import Path
import shlex
import subprocess
import sys
import traceback
import unittest
from unittest import mock

_STATE_ATTR = "_beamer_tcc_guard_state"

_CDLL_SYMBOLS = frozenset((
    "IOHIDRequestAccess",
    "IOHIDCheckAccess",
    "CGRequestScreenCaptureAccess",
    "CGPreflightScreenCaptureAccess",
    "CGRequestListenEventAccess",
    "CGPreflightListenEventAccess",
    "CGRequestPostEventAccess",
    "CGPreflightPostEventAccess",
    "AXIsProcessTrusted",
    "AXIsProcessTrustedWithOptions",
))
_CDLL_NAMES = _CDLL_SYMBOLS | frozenset(name.encode("ascii") for name in _CDLL_SYMBOLS)

_QUARTZ_FUNCS = (
    "CGRequestScreenCaptureAccess",
    "CGPreflightScreenCaptureAccess",
    "CGRequestListenEventAccess",
    "CGPreflightListenEventAccess",
    "CGRequestPostEventAccess",
    "CGPreflightPostEventAccess",
    "CGEventTapCreate",
    "CGEventTapCreateForPSN",
    "CGEventTapCreateForPid",
    "CGWindowListCopyWindowInfo",
    "CGWindowListCreateImage",
    "CGDisplayCreateImage",
)

_AX_FUNCS = (
    "AXIsProcessTrusted",
    "AXIsProcessTrustedWithOptions",
    "AXUIElementPerformAction",
    "AXUIElementSetAttributeValue",
)

_SC_METHODS = (
    "getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_",
    "getShareableContentWithCompletionHandler_",
    "getCurrentProcessShareableContentWithCompletionHandler_",
)

_AV_METHODS = (
    "requestAccessForMediaType_completionHandler_",
    "authorizationStatusForMediaType_",
)

_APPLESCRIPT_METHODS = (
    "alloc",
    "new",
    "initWithSource_",
    "initWithContentsOfURL_error_",
    "executeAndReturnError_",
)

_BLOCKED_EXECUTABLES = frozenset(("osascript", "tccutil"))
_BLOCKED_AUDIO_VERBS = frozenset((
    "mic-permission",
    "system-audio-permission",
    "tap-permission",
    "tap-all-permission",
    "mic-preflight",
    "system-audio-preflight",
))

_GUARDED_MODULES = frozenset((
    "Quartz",
    "ApplicationServices",
    "ScreenCaptureKit",
    "AVFoundation",
    "Foundation",
    "AppKit",
    "objc",
))

_OBJC_LOOKUPS = {
    "AVCaptureDevice": ("AVFoundation.AVCaptureDevice", _AV_METHODS),
    "SCShareableContent": ("ScreenCaptureKit.SCShareableContent", _SC_METHODS),
    "NSAppleScript": ("Foundation.NSAppleScript", _APPLESCRIPT_METHODS),
}


class _GuardState:
    def __init__(self):
        self.attempts = []
        self.current_test = None
        self.installed = False


def _get_state():
    state = getattr(sys, _STATE_ATTR, None)
    if state is None:
        state = _GuardState()
        setattr(sys, _STATE_ATTR, state)
    return state


def _caller_site():
    this_file = os.path.abspath(__file__)
    frames = [frame for frame in traceback.extract_stack() if os.path.abspath(frame.filename) != this_file]
    return " <- ".join(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in reversed(frames[-6:]))


def _active_test():
    state = _get_state()
    if state.current_test:
        return state.current_test
    return "<module/setup>"


def _trip(api, detail=""):
    state = _get_state()
    test_name = _active_test()
    site = _caller_site()
    entry = f"{api}{detail} in {test_name} at {site}"
    state.attempts.append(entry)
    raise AssertionError(f"Unmocked TCC call blocked: {entry}")


def _make_func_guard(api):
    def blocked(*args, **kwargs):
        detail = ""
        if api.endswith("AXIsProcessTrustedWithOptions") and args and isinstance(args[0], dict):
            if any(bool(value) for value in args[0].values()):
                detail = "(prompt=True)"
            else:
                detail = "(prompt=False)"
        _trip(api, detail)

    blocked._beamer_tcc_guarded = True
    blocked.__name__ = api.rsplit(".", 1)[-1]
    return blocked


def _make_class_proxy(real_cls, api_prefix, blocked_methods):
    if getattr(real_cls, "_beamer_tcc_guarded", None) is True:
        return real_cls

    class _GuardedClassProxy:
        _beamer_tcc_guarded = True
        _beamer_real_class = real_cls

        def __getattr__(self, name):
            if name in blocked_methods:
                return _make_func_guard(f"{api_prefix}.{name}")
            return getattr(real_cls, name)

        def __call__(self, *args, **kwargs):
            _trip(api_prefix)

    proxy = _GuardedClassProxy()
    for method in blocked_methods:
        setattr(proxy, method, _make_func_guard(f"{api_prefix}.{method}"))
    return proxy


def _patch_module(fullname, module):
    if module is None:
        return
    if fullname == "Quartz":
        for name in _QUARTZ_FUNCS:
            existing = module.__dict__.get(name)
            if getattr(existing, "_beamer_tcc_guarded", None) is not True:
                setattr(module, name, _make_func_guard(f"Quartz.{name}"))
    elif fullname == "ApplicationServices":
        for name in _AX_FUNCS:
            existing = module.__dict__.get(name)
            if getattr(existing, "_beamer_tcc_guarded", None) is not True:
                setattr(module, name, _make_func_guard(f"ApplicationServices.{name}"))
    elif fullname == "ScreenCaptureKit":
        existing = module.__dict__.get("SCShareableContent")
        if existing is None:
            try:
                existing = getattr(module, "SCShareableContent")
            except AttributeError:
                existing = None
        if existing is not None and getattr(existing, "_beamer_tcc_guarded", None) is not True:
            setattr(module, "SCShareableContent",
                    _make_class_proxy(existing, "ScreenCaptureKit.SCShareableContent", _SC_METHODS))
    elif fullname == "AVFoundation":
        existing = module.__dict__.get("AVCaptureDevice")
        if existing is None:
            try:
                existing = getattr(module, "AVCaptureDevice")
            except AttributeError:
                existing = None
        if existing is not None and getattr(existing, "_beamer_tcc_guarded", None) is not True:
            setattr(module, "AVCaptureDevice",
                    _make_class_proxy(existing, "AVFoundation.AVCaptureDevice", _AV_METHODS))
    elif fullname in ("Foundation", "AppKit"):
        existing = module.__dict__.get("NSAppleScript")
        if existing is None:
            try:
                existing = getattr(module, "NSAppleScript")
            except AttributeError:
                existing = None
        if existing is not None and getattr(existing, "_beamer_tcc_guarded", None) is not True:
            setattr(module, "NSAppleScript",
                    _make_class_proxy(existing, f"{fullname}.NSAppleScript", _APPLESCRIPT_METHODS))
    elif fullname == "objc":
        lookup = getattr(module, "lookUpClass", None)
        if callable(lookup) and getattr(lookup, "_beamer_tcc_guarded", None) is not True:
            def guarded_lookup(name):
                cls = lookup(name)
                spec = _OBJC_LOOKUPS.get(name)
                if spec is not None:
                    prefix, methods = spec
                    return _make_class_proxy(cls, prefix, methods)
                return cls

            guarded_lookup._beamer_tcc_guarded = True
            module.lookUpClass = guarded_lookup


class _GuardedLoader(importlib.abc.Loader):
    def __init__(self, loader, fullname):
        self._loader = loader
        self._fullname = fullname

    def create_module(self, spec):
        create = getattr(self._loader, "create_module", None)
        return create(spec) if callable(create) else None

    def exec_module(self, module):
        self._loader.exec_module(module)
        _patch_module(self._fullname, module)

    def load_module(self, fullname):
        module = self._loader.load_module(fullname)
        _patch_module(self._fullname, module)
        return module


class _ImportGuard(importlib.abc.MetaPathFinder):
    _beamer_tcc_import_guard = True

    def __init__(self):
        self._in_progress = set()

    def find_spec(self, fullname, path, target=None):
        if fullname not in _GUARDED_MODULES or fullname in self._in_progress:
            return None
        self._in_progress.add(fullname)
        try:
            spec = importlib.util.find_spec(fullname)
        finally:
            self._in_progress.discard(fullname)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _GuardedLoader(spec.loader, fullname)
        return spec


def _command_tokens(args):
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        try:
            return shlex.split(text)
        except ValueError:
            return text.split()
    if isinstance(args, (list, tuple)) and args:
        return [os.fsdecode(part) for part in args]
    return []


def _check_subprocess_command(args):
    tokens = _command_tokens(args)
    if not tokens:
        return
    executable = Path(tokens[0]).name
    if executable in _BLOCKED_EXECUTABLES:
        _trip(f"subprocess.{executable}")
    if executable == "beamer-audio" and len(tokens) > 1 and tokens[1] in _BLOCKED_AUDIO_VERBS:
        _trip(f"subprocess.beamer-audio({tokens[1]})")


def installed():
    return _get_state().installed


def attempts():
    return _get_state().attempts


def clear_attempts():
    _get_state().attempts.clear()


def assert_no_requests():
    recorded = _get_state().attempts
    if recorded:
        sites = "\n".join(f"{count}x {entry}" for entry, count in Counter(recorded).items())
        raise AssertionError(f"Blocked {len(recorded)} unmocked TCC call(s)\n{sites}")


def stub_mac_permissions(*, cleanup=None, accessibility=True, post_event=True,
                         input_monitoring=True, screen_recording=True,
                         shell_windows=None):
    """Stub Beamer's Mac permission seams so UI tests stay completely off live TCC."""
    import kvm_bridge_app
    import macos_compat
    import setup_card

    stack = ExitStack()
    stack.enter_context(mock.patch.object(kvm_bridge_app, "accessibility_granted", return_value=accessibility))
    stack.enter_context(mock.patch.object(kvm_bridge_app, "post_event_granted", return_value=post_event))
    stack.enter_context(mock.patch.object(kvm_bridge_app, "input_monitoring_granted", return_value=input_monitoring))
    stack.enter_context(mock.patch.object(setup_card, "screen_recording_granted", return_value=screen_recording))
    stack.enter_context(mock.patch.object(macos_compat, "post_event_access", return_value=post_event))
    if shell_windows is not None:
        import shell_windows_mac
        stack.enter_context(mock.patch.object(shell_windows_mac, "windows", return_value=shell_windows))
    if cleanup is not None:
        cleanup(stack.close)
    return stack


def _install():
    state = _get_state()
    if state.installed:
        return state

    # Track the active unittest test id so every AssertionError names the offending test.
    real_run = unittest.TestCase.run
    if not getattr(real_run, "_beamer_tcc_test_tracker", False):
        def tracked_run(self, result=None):
            previous = state.current_test
            state.current_test = self.id()
            try:
                return real_run(self, result)
            finally:
                state.current_test = previous

        tracked_run._beamer_tcc_test_tracker = True
        unittest.TestCase.run = tracked_run

    # Intercept TCC symbols looked up via ctypes.CDLL (e.g. IOHIDRequestAccess/IOHIDCheckAccess).
    lookup = ctypes.CDLL.__getitem__
    if not getattr(lookup, "_beamer_tcc_cdll_guarded", False):
        def guarded_cdll_lookup(library, name):
            if name in _CDLL_NAMES:
                symbol = name.decode("ascii") if isinstance(name, bytes) else name
                return _make_func_guard(f"ctypes.{symbol}")
            return lookup(library, name)

        guarded_cdll_lookup._beamer_tcc_cdll_guarded = True
        # Preserve automation_guard's attribute if it was already installed underneath.
        if hasattr(lookup, "_beamer_automation_attempts"):
            guarded_cdll_lookup._beamer_automation_attempts = lookup._beamer_automation_attempts
        ctypes.CDLL.__getitem__ = guarded_cdll_lookup

    # Intercept osascript, tccutil, and native audio permission helper subprocesses.
    real_popen_init = subprocess.Popen.__init__
    if not getattr(real_popen_init, "_beamer_tcc_popen_guarded", False):
        def guarded_popen_init(self, args, *rest, **kwargs):
            _check_subprocess_command(args)
            return real_popen_init(self, args, *rest, **kwargs)

        guarded_popen_init._beamer_tcc_popen_guarded = True
        subprocess.Popen.__init__ = guarded_popen_init

    # Patch already-imported Apple frameworks and hook future imports.
    for fullname in _GUARDED_MODULES:
        if fullname in sys.modules:
            _patch_module(fullname, sys.modules[fullname])

    if not any(getattr(finder, "_beamer_tcc_import_guard", False) for finder in sys.meta_path):
        sys.meta_path.insert(0, _ImportGuard())

    unittest.addModuleCleanup(assert_no_requests)
    state.installed = True
    return state


_install()
