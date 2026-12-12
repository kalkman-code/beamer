"""Observe a VM viewer without focusing it or changing hypervisor settings."""

VIEWER_NAMES = frozenset(("UTM", "Parallels Desktop", "prl_vm_app", "VMware Fusion",
                          "vmware-vmx", "VirtualBoxVM", "VirtualBox VM"))


def viewers(displays, windows):
    """Only the frontmost visible normal window on a display may represent its guest.

    Window identity is session-local. Exact coverage cannot prove guest scaling or capture
    policy; the person must confirm those before this observation can arm a route.
    """
    result = {}
    for key, display in displays.items():
        x, y, width, height = (display[field] for field in ("x", "y", "w", "h"))
        for window in windows or ():
            if (window.get("kCGWindowLayer") != 0 or window.get("kCGWindowAlpha", 1) <= 0
                    or not window.get("kCGWindowIsOnscreen", False)):
                continue
            bounds = window.get("kCGWindowBounds", {})
            left, top, w, h = (bounds.get(field, 0) for field in ("X", "Y", "Width", "Height"))
            if left >= x + width or left + w <= x or top >= y + height or top + h <= y:
                continue
            if ((left, top, w, h) == (x, y, width, height)
                    and window.get("kCGWindowOwnerName") in VIEWER_NAMES
                    and type(window.get("kCGWindowOwnerPID")) is int
                    and type(window.get("kCGWindowNumber")) is int):
                result[key] = (window["kCGWindowOwnerPID"], window["kCGWindowNumber"])
            break
    return result


def observe(quartz, displays):
    try:
        windows = quartz.CGWindowListCopyWindowInfo(
            quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements,
            quartz.kCGNullWindowID)
        return viewers(displays, windows)
    except Exception:
        return {}
