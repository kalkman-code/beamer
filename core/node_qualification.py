"""Offline qualification of a built Node shell using a caller-supplied synthetic profile."""

import json
from pathlib import Path
import sys
import time
import socket
from types import SimpleNamespace


class InertInjector:
    def __init__(self):
        self.events = 0

    def release_all(self):
        pass

    def __getattr__(self, name):
        if name.startswith('inject_'):
            def refuse(*args, **kwargs):
                self.events += 1
                raise AssertionError('Qualification cannot inject native input')
            return refuse
        raise AttributeError(name)


def qualify(path, platform, output):
    began = time.monotonic()
    from .node_receiver_runtime import NodeRuntime
    from .receiver import LinkResponder
    from .return_edge import Rect
    injector = InertInjector()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(('127.0.0.1', 0))
    bindings = [list(listener.getsockname())]
    desktop = SimpleNamespace(monitors=lambda: [Rect(0, 0, 1920, 1080)],
        display_map=lambda: {'synthetic': Rect(0, 0, 1920, 1080)}, cursor_position=lambda: (0, 0))
    clipboard = SimpleNamespace(change_stamp=lambda: 0, get_contents=lambda: ('', None),
                                set_contents=lambda *args: None)
    parts = SimpleNamespace(injector=injector, desktop=desktop, clipboard=clipboard,
                            unlock=SimpleNamespace(is_locked=lambda: False))
    runtime = NodeRuntime(path, platform=platform, app_version='qualification', parts=parts,
        server_factory=lambda *args, **kwargs: LinkResponder(*args, listener=listener, **kwargs))
    if runtime.state()['role'] != 'node':
        raise ValueError('Qualification requires a synthetic enrolled Node')
    if platform == 'macos':
        import clipboard_mac
        import desktop_mac
        import input_injector_mac
        import no_unlock
        native_modules = [module.__name__ for module in (clipboard_mac, desktop_mac, input_injector_mac, no_unlock)]
        import AppKit
        AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        def refuse(*args, **kwargs):
            raise AssertionError('Qualification cannot order or activate a window')
        for name in ('orderFrontRegardless', 'orderFront_', 'makeKeyAndOrderFront_', 'makeKeyWindow'):
            setattr(AppKit.NSWindow, name, refuse)
        import node_shell_mac
        panel = node_shell_mac.NodeWindow(runtime, restart=lambda: None, confirm=lambda text: False)
        visible = panel.window.isVisible()
        panel.window.close()
    else:
        import node_parts
        native = node_parts.load()
        native_modules = [getattr(module, '__name__', 'platform adapter') for module in
                          (native.injector, native.desktop, native.clipboard, native.unlock)]
        import os
        if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
            raise ValueError('Qt qualification requires the offscreen platform')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        import node_shell_qt
        panel = node_shell_qt.NodeWindow(runtime, restart=lambda: None, confirm=lambda text: False)
        visible = panel.isVisible()
        panel.timer.stop()
        panel.close()
    if visible:
        raise AssertionError('The synthetic qualification window became visible')
    runtime.start()
    thread = runtime.server._thread
    try:
        deadline = time.monotonic() + 3
        while not runtime.server.listening and time.monotonic() < deadline:
            time.sleep(0.005)
        if not runtime.server.listening:
            raise AssertionError('The isolated Node receiver did not start')
        setup_seconds = time.monotonic() - began
        idle_cpu = time.process_time()
        idle_wall = time.monotonic()
        time.sleep(0.25)
        idle_cpu = time.process_time() - idle_cpu
        idle_wall = time.monotonic() - idle_wall
    finally:
        runtime.stop()
        listener.close()
    if thread.is_alive() or injector.events:
        raise AssertionError('The qualification receiver did not stop without input')
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        rss = counters.WorkingSetSize
    else:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)
    production = {name: str(getattr(module, '__file__', 'built in')) for name, module in sorted(sys.modules.items())
                  if name.startswith('core.') or name.startswith('node_') or name in native_modules
                  or name in ('kvm_bridge_app', 'kvm_bridge_win', 'bridge', 'sender')}
    result = {'platform': platform, 'role': runtime.state()['role'], 'rss_bytes': rss,
              'shell_construction_seconds': setup_seconds, 'visible': visible,
              'receiver_started': True, 'receiver_stopped': not thread.is_alive(),
              'listener_bindings': bindings, 'receiver_bindings': [binding[0] for binding in bindings],
              'native_input_events': injector.events, 'native_modules_imported': native_modules,
              'idle_cpu_seconds': idle_cpu, 'idle_wall_seconds': idle_wall,
              'full_controller_constructed': False,
              'module_count': len(sys.modules), 'production_origins': production}
    Path(output).write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result
