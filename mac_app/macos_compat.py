"""Optional macOS APIs, resolved at use rather than when the app imports."""
import ctypes
from functools import cache
from pathlib import Path
import platform
import plistlib


@cache
def _ax_copy_functions():
    library = ctypes.CDLL(None)
    copy = library.AXUIElementCopyAttributeValue
    copy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    copy.restype = ctypes.c_int32
    create = library.CFStringCreateWithCString
    create.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    create.restype = ctypes.c_void_p
    release = library.CFRelease
    release.argtypes = [ctypes.c_void_p]
    release.restype = None
    return copy, create, release


def ax_copy_attribute_value(element, name):
    import ApplicationServices  # Load the native AX symbols before resolving them.
    import objc

    copy, create, release = _ax_copy_functions()
    attribute = create(None, name.encode("utf-8"), 0x08000100)
    if not attribute:
        raise MemoryError("Cannot create accessibility attribute name")
    value = ctypes.c_void_p()
    try:
        error = copy(objc.pyobjc_id(element) if element is not None else None,
                     attribute, ctypes.byref(value))
        if error or not value.value:
            return int(error), None
        # PyObjC 12.2.2 omits Copy-result cleanup for its unicode proxy. Conversion
        # retains the native value; release only our raw Copy-owned reference below.
        return int(error), objc.objc_object(c_void_p=value.value)
    finally:
        if value.value:
            release(value)
        release(attribute)


def data_bytes(data):
    # PyObjC 12.2.2's NSData.__bytes__ retains its buffer exporter on each copy (#689).
    return memoryview(data).tobytes()


def native_dictionary(values):
    # PyObjC 12.2.2's OC_PythonDictionary leaks a value on every native lookup (#688).
    # Parallel arrays build a native dictionary without routing lookups through that proxy.
    from Foundation import NSDictionary
    return NSDictionary.dictionaryWithObjects_forKeys_(tuple(values.values()), tuple(values))


def heading_role(appkit):
    # NSAccessibilityHeadingRole is in the macOS 26 SDK only; macOS 13 to 15 lack the constant.
    return getattr(appkit, "NSAccessibilityHeadingRole", "AXHeading")


def system_symbol(appkit, name, description=None):
    create = getattr(appkit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
    return create(name, description) if create is not None else None


def configure_symbol(appkit, view, size):
    configuration = getattr(appkit, "NSImageSymbolConfiguration", None)
    create = getattr(configuration, "configurationWithPointSize_weight_", None)
    apply = getattr(view, "setSymbolConfiguration_", None)
    if create is not None and apply is not None:
        apply(create(size, appkit.NSFontWeightRegular))


def _iohid_access(request_type, request=False):
    try:
        library = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        helper = getattr(library, "IOHIDRequestAccess" if request else "IOHIDCheckAccess")
        # IOHIDLib.h: PostEvent is 0, ListenEvent is 1; Granted is 0. The request returns C bool.
        helper.argtypes = [ctypes.c_uint32]
        helper.restype = ctypes.c_bool if request else ctypes.c_uint32
        result = helper(request_type)
        return bool(result) if request else result == 0
    except (OSError, AttributeError):
        return False


def iohid_access_state(request_type):
    """Return 'granted', 'denied', 'not_determined', or 'unavailable' via IOHIDCheckAccess."""
    try:
        library = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        helper = getattr(library, "IOHIDCheckAccess")
        # IOHIDLib.h: 0 = Granted, 1 = Denied, 2 = Unknown (not determined).
        helper.argtypes = [ctypes.c_uint32]
        helper.restype = ctypes.c_uint32
        result = int(helper(request_type))
    except (OSError, AttributeError):
        return "unavailable"
    return {0: "granted", 1: "denied", 2: "not_determined"}.get(result, "unavailable")


def input_monitoring(quartz, request=False):
    name = "CGRequestListenEventAccess" if request else "CGPreflightListenEventAccess"
    helper = getattr(quartz, name, None)
    if helper is not None:
        return bool(helper())
    return _iohid_access(1, request=request)


def post_event(quartz, request=False):
    name = "CGRequestPostEventAccess" if request else "CGPreflightPostEventAccess"
    helper = getattr(quartz, name, None)
    if helper is not None:
        return bool(helper())
    return _iohid_access(0, request=request)


def post_event_access(quartz, application_services):
    check = getattr(quartz, "CGPreflightPostEventAccess", None)
    return bool((check is None or check()) and application_services.AXIsProcessTrusted())


@cache
def macos_version():
    """Return the running macOS version as (major, minor), or (0, 0) if unavailable."""
    raw = platform.mac_ver()[0]
    parts = [part for part in raw.split(".") if part.isdigit()]
    if not parts:
        return (0, 0)
    major = int(parts[0])
    minor = int(parts[1]) if len(parts) > 1 else 0
    return (major, minor)


_PRIVACY_LOCTABLE = Path(
    "/System/Library/ExtensionKit/Extensions/SecurityPrivacyExtension.appex"
    "/Contents/Resources/Localizable.loctable"
)


@cache
def _system_accessibility_label():
    """Read the English ACCESSIBILITY pane title shipped by macOS System Settings, if present."""
    try:
        with _PRIVACY_LOCTABLE.open("rb") as handle:
            data = plistlib.load(handle)
        english = data.get("en")
        value = english.get("ACCESSIBILITY") if isinstance(english, dict) else None
        return value if isinstance(value, str) else ""
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""


def accessibility_pane_variant(version=None):
    """Which System Settings pane title macOS shows for Accessibility / Post-event.

    macOS <= 26 shows 'Accessibility'; macOS 27.0-27.2 shows 'Device Control and Data Access';
    macOS 27.3+ shows 'System & App Protection Override'. When running on macOS 27+ without an
    explicit test version, confirm against the installed SecurityPrivacyExtension loctable so
    point-release or seed renames match the exact pane the user sees.
    """
    if version is None:
        version = macos_version()
        if version >= (27, 0):
            label = _system_accessibility_label()
            if label == "System & App Protection Override":
                return "protection_override"
            if label == "Device Control and Data Access":
                return "device_control"
    if version >= (27, 3):
        return "protection_override"
    if version >= (27, 0):
        return "device_control"
    return "accessibility"


def post_event_shares_accessibility_pane(version=None):
    """True on macOS 27+ where Accessibility and PostEvent live in the same System Settings pane."""
    return accessibility_pane_variant(version) != "accessibility"


@cache
def _flipped_runtime():
    library = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    for name, restype, argtypes in (
            ("objc_getClass", ctypes.c_void_p, [ctypes.c_char_p]),
            ("sel_registerName", ctypes.c_void_p, [ctypes.c_char_p]),
            ("class_getInstanceMethod", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
            ("method_getImplementation", ctypes.c_void_p, [ctypes.c_void_p]),
            ("method_getTypeEncoding", ctypes.c_char_p, [ctypes.c_void_p]),
            ("class_replaceMethod", ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                                      ctypes.c_char_p])):
        function = getattr(library, name)
        function.restype, function.argtypes = restype, argtypes
    selector = library.sel_registerName(b"isFlipped")
    # NSTextView's isFlipped is AppKit's own constant YES; it reads nothing from the receiver.
    method = library.class_getInstanceMethod(library.objc_getClass(b"NSTextView"), selector)
    if not method:
        return None
    return library, selector, library.method_getImplementation(method), library.method_getTypeEncoding(method)


def native_flipped(cls):
    """Answer isFlipped for an NSView subclass natively instead of through a Python callback.

    AppKit asks every ancestor whether it is flipped on each coordinate conversion, so a Python
    isFlipped on a page container ran about 80,000 times in one first visit to Crossing. The
    class keeps its Python isFlipped for Python callers; Objective-C callers get AppKit's
    constant YES. Without the runtime it leaves the Python method in place."""
    import objc

    try:
        runtime = _flipped_runtime()
    except (OSError, AttributeError):
        runtime = None
    name = cls.__name__.encode()
    if runtime is not None and objc.lookUpClass(cls.__name__) is cls:
        library, selector, implementation, encoding = runtime
        library.class_replaceMethod(library.objc_getClass(name), selector, implementation, encoding)
    return cls
