"""Resolve Windows drag selections from the drag data object."""
import ctypes
import ntpath
import struct

from core.file_transfer import MAX_ENTRIES, MAX_MANIFEST_BYTES, implicit_drag_item

SHELL_SELECTION = 'application/x-qt-windows-mime;value="Shell IDList Array"'


def _shell_path(pidl):
    resolve = ctypes.windll.shell32.SHGetPathFromIDListEx
    resolve.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint)
    resolve.restype = ctypes.c_int
    path = ctypes.create_unicode_buffer(32768)
    return path.value if resolve(ctypes.create_string_buffer(pidl), path, len(path), 0) else ""


def _shell_children(data):
    """Combine the CIDA parent with each selected child after bounding the native structures."""
    if not 12 <= len(data) <= MAX_MANIFEST_BYTES:
        raise ValueError("Invalid Shell selection size")
    count, = struct.unpack_from("<I", data)
    start = 4 * (count + 2)
    if not 1 <= count <= MAX_ENTRIES or start > len(data):
        raise ValueError("Invalid Shell selection count")
    offsets = struct.unpack_from(f"<{count + 1}I", data, 4)
    ordered = sorted(offsets)
    if ordered[0] < start or ordered[-1] + 2 > len(data) or len(set(ordered)) != len(offsets):
        raise ValueError("Invalid Shell selection offsets")
    bounds = dict(zip(ordered, [*ordered[1:], len(data)]))
    items = []
    for offset in offsets:
        end = offset
        while end + 2 <= bounds[offset]:
            size, = struct.unpack_from("<H", data, end)
            if size == 0:
                items.append(data[offset:end])
                break
            if size < 2:
                raise ValueError("Invalid Shell item size")
            end += size
        else:
            raise ValueError("Unterminated Shell item")
    parent, *children = items
    if not all(children):
        raise ValueError("Empty Shell selection item")
    return (parent + child + b"\0\0" for child in children)


def windows_drag_paths(mime):
    if mime.hasFormat(SHELL_SELECTION):
        try:
            paths = [_shell_path(item) for item in _shell_children(bytes(mime.data(SHELL_SELECTION)))]
        except ValueError:
            return []
    else:
        # Qt also maps a single Internet URL to urls(). Preserve file-only drags from
        # apps without a Shell selection, but require a Shell item for hidden metadata.
        urls = mime.urls()
        paths = [url.toLocalFile() for url in urls if url.isLocalFile()]
        if len(paths) != len(urls) or any(implicit_drag_item(ntpath.basename(path)) for path in paths):
            return []
    return paths if all(path and ntpath.isabs(path) and ntpath.splitdrive(path)[0] for path in paths) else []
