"""Select an existing terminal window through Accessibility, without AppleScript."""

import uuid

import AppKit
import ApplicationServices as AX
from CoreFoundation import CFEqual

from core import shell_targets
from macos_compat import ax_copy_attribute_value, native_dictionary

TERMINALS = frozenset(('com.apple.Terminal', 'com.googlecode.iterm2', 'com.mitchellh.ghostty',
                       'dev.warp.Warp-Stable', 'org.alacritty', 'com.github.wez.wezterm', 'net.kovidgoyal.kitty'))
_references = {}


def _attribute(element, key):
    AX.AXUIElementSetMessagingTimeout(element, .25)
    error, value = ax_copy_attribute_value(element, key)
    return value if not error else None


def windows():
    if not AX.AXIsProcessTrustedWithOptions(native_dictionary({AX.kAXTrustedCheckOptionPrompt: False})):
        return []
    result, active = [], set()
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if app.bundleIdentifier() not in TERMINALS or app.isTerminated() or app.launchDate() is None:
            continue
        pid = app.processIdentifier()
        started = str(app.launchDate().timeIntervalSince1970())
        element = AX.AXUIElementCreateApplication(pid)
        AX.AXUIElementSetMessagingTimeout(element, .25)
        for window in _attribute(element, 'AXWindows') or ():
            AX.AXUIElementSetMessagingTimeout(window, .25)
            if _attribute(window, 'AXRole') != 'AXWindow':
                continue
            key = next((key for key, held in _references.items()
                        if held[0] == pid and held[1] == started and CFEqual(held[2], window)), None)
            key = key or uuid.uuid4().hex
            _references[key] = (pid, started, window, app)
            active.add(key)
            title = str(_attribute(window, 'AXTitle') or app.localizedName())[:512]
            title = ''.join(char if ord(char) >= 32 else ' ' for char in title)
            result.append(dict(platform='mac', app=str(app.bundleIdentifier()), pid=int(pid), started=started,
                               window=key, session=shell_targets.SESSION, title=title))
    for key in set(_references) - active:
        del _references[key]
    return result


def observed(target):
    held = _references.get(target['window'])
    if held is None or held[0] != target['pid'] or held[1] != target['started']:
        return False
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if front is None or front.processIdentifier() != target['pid']:
        return False
    focused = _attribute(AX.AXUIElementCreateApplication(target['pid']), 'AXFocusedWindow')
    return focused is not None and CFEqual(focused, held[2])


def _request(target):
    held = _references.get(target['window'])
    if held is None:
        return False
    window, app = held[2:]
    if _attribute(window, 'AXMinimized'):
        if AX.AXUIElementSetAttributeValue(window, 'AXMinimized', False) != 0:
            return False
    if AX.AXUIElementPerformAction(window, 'AXRaise') != 0:
        return False
    return bool(app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps))


def activate(target):
    return shell_targets.activate(target, windows(), _request, observed)
