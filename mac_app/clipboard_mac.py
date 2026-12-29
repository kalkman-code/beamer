"""macOS clipboard access via AppKit's NSPasteboard.

`get_contents`/`set_contents` are called from background threads: the
controller's clipboard thread, and the responder's link threads when this Mac
is driven. Apple doesn't document NSPasteboard as thread-safe, and two threads
reading it at once have raised from inside AppKit, so every read and write of
the contents takes `_LOCK`.

AppKit is imported at module level (pyobjc is already a hard dependency of
this app -- bridge.py imports Quartz/objc the same way) but guarded so the
module stays importable, and its behaviour fakeable, on a machine without
it: tests replace the module-level `AppKit` attribute with a fake object
rather than mocking imports.
"""

import logging
import re
import threading
from pathlib import Path

from core.i18n import N_
from macos_compat import data_bytes
from urllib.parse import unquote, urlsplit

from core.clipboard import (
    MAX_BUNDLE_BYTES, MAX_REPRESENTATION_BYTES, app_is_excluded, privacy_reason,
)

try:
    import AppKit
except ImportError:  # pragma: no cover - exercised only off macOS
    AppKit = None

LOGGER = logging.getLogger("Beamer")

# The pasteboard's changeCount when it was last sent to the peer or written from it; None until
# then and after forget_sync. A switch sends the clipboard only when the count has moved since,
# so an unchanged screenshot is not pushed across on every switch.
_synced_count = None
_written_count = None
_received_file_count = None
_received_file_paths = ()

# Every read and write of the contents, from whichever thread: one at a time. The change count is
# left out, so a caller that only asks whether the pasteboard moved never waits behind a slow read.
_LOCK = threading.Lock()

_NATIVE_TYPES = {
    "text/plain": "public.utf8-plain-text",
    "text/html": "public.html",
    "text/rtf": "public.rtf",
    "image/png": "public.png",
    "image/jpeg": "public.jpeg",
    "image/tiff": "public.tiff",
    "image/bmp": "com.microsoft.bmp",
    "image/webp": "org.webmproject.webp",
}
_SOURCE_TYPE = "org.nspasteboard.source"
_FILE_TYPE = "public.file-url"
_MAX_ITEMS = 256
_MAX_TYPES = 128
_MAX_SOURCE_BYTES = 4096
_MAX_FILE_URL_BYTES = 32768


def _empty_bundle(reason="", source="", method=""):
    return {"representations": {}, "files": [], "blocked": bool(reason), "reason": reason,
            "source_app": source, "source_app_method": method}


def _frontmost_app():
    """NSPasteboard has no public owner identity; this is a conservative fallback only."""
    try:
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.bundleIdentifier() or ""), str(app.localizedName() or "")
    except Exception:
        return "", ""


def _bounded_data(item, kind, limit):
    data = item.dataForType_(kind)
    if data is None:
        return None
    if len(data) > limit:
        raise ValueError("Clipboard content exceeds the sharing limit")
    return data_bytes(data)


def _snapshot(pasteboard, exclusions):
    count = pasteboard.changeCount()
    items = list(pasteboard.pasteboardItems() or [])
    if len(items) > _MAX_ITEMS:
        raise ValueError("Clipboard has too many items to share")
    entries = [(item, tuple(str(kind) for kind in (item.types() or []))) for item in items]
    board_types = tuple(str(kind) for kind in (pasteboard.types() or []))
    if len(board_types) > _MAX_TYPES or any(len(kinds) > _MAX_TYPES for _, kinds in entries):
        raise ValueError("Clipboard has too many formats to share")
    reason = privacy_reason(set(board_types).union(*(set(kinds) for _, kinds in entries)))
    if reason:
        return count, entries, _empty_bundle(reason)
    if pasteboard.changeCount() != count:
        raise ValueError("Clipboard changed while being read")
    frontmost, name = _frontmost_app()
    source, method = frontmost, "frontmost-fallback" if frontmost else ""
    sources = []
    for item, kinds in entries:
        if _SOURCE_TYPE in kinds:
            if pasteboard.changeCount() != count:
                raise ValueError("Clipboard changed while being read")
            raw = _bounded_data(item, _SOURCE_TYPE, _MAX_SOURCE_BYTES)
            source, method = (raw or b"").decode("utf-8"), "pasteboard-marker"
            if len(source) > 255 or (source and not re.fullmatch(r"[A-Za-z0-9_.-]+", source)):
                raise ValueError("Clipboard source could not be identified safely")
            sources.append(source)
    if pasteboard.changeCount() != count:
        raise ValueError("Clipboard changed while being read")
    identities = sources + [frontmost, name]
    if any(app_is_excluded(identity, exclusions) for identity in identities if identity):
        return count, entries, _empty_bundle(N_("Clipboard source is excluded from sharing"), source, method)
    return count, entries, _empty_bundle(source=source, method=method)


def _local_file_path(text):
    url = urlsplit(text)
    if url.scheme != "file" or url.netloc not in ("", "localhost") or url.query or url.fragment:
        return None
    path = unquote(url.path, errors="strict")
    return path if path.startswith("/") and "\x00" not in path else None


def get_bundle(exclusions=(), *, strict=False):
    """Read supported representations from one stable pasteboard generation.

    All item type lists are inspected before reading any payload. NSPasteboard cannot lock out
    other apps: a generation change discards the whole result, and each read uses the captured
    item rather than looking up a potentially newer item on the general pasteboard. Source
    markers are advisory; without one, the frontmost app is only an exclusion fallback.
    File URLs are local offers for the separate consent flow, never wire representations.
    """
    if AppKit is None:
        if strict:
            raise OSError("the macOS clipboard is unavailable")
        return _empty_bundle(N_("Clipboard is unavailable"))
    try:
        with _LOCK:
            board = AppKit.NSPasteboard.generalPasteboard()
            count, entries, bundle = _snapshot(board, exclusions)
            if bundle["blocked"]:
                return bundle
            has_file_urls = any(_FILE_TYPE in kinds for _, kinds in entries)
            total = 0
            failed = False
            for item, kinds in entries:
                for mime, native in _NATIVE_TYPES.items():
                    if has_file_urls or native not in kinds or mime in bundle["representations"]:
                        continue
                    if board.changeCount() != count:
                        raise ValueError("Clipboard changed while being read")
                    try:
                        data = _bounded_data(item, native, min(MAX_REPRESENTATION_BYTES, MAX_BUNDLE_BYTES - total))
                    except ValueError:
                        raise
                    except Exception:
                        # Privacy was checked across every item first; an unavailable image
                        # provider need not hide stable text from that same generation.
                        if mime.startswith("image/"):
                            failed = True
                            continue
                        raise
                    if data is None:
                        failed = True
                        continue
                    if mime in ("text/plain", "text/html"):
                        # Native HTML can be UTF-16; the wire representation is always UTF-8.
                        data = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8").encode("utf-8")
                        if len(data) > min(MAX_REPRESENTATION_BYTES, MAX_BUNDLE_BYTES - total):
                            raise ValueError("Clipboard content exceeds the sharing limit")
                    total += len(data)
                    bundle["representations"][mime] = data
                if _FILE_TYPE in kinds:
                    if board.changeCount() != count:
                        raise ValueError("Clipboard changed while being read")
                    raw = _bounded_data(item, _FILE_TYPE, _MAX_FILE_URL_BYTES)
                    if raw:
                        text = raw.decode("utf-8")
                        path = _local_file_path(text)
                        if path and path.startswith("/.file/id="):
                            reference = AppKit.NSURL.URLWithString_(text)
                            resolved = reference.filePathURL() if reference else None
                            path = _local_file_path(str(resolved.absoluteString())) if resolved else None
                            if not path or path.startswith("/.file/id="):
                                return _empty_bundle(N_("Clipboard could not be read safely"))
                        if path and path not in bundle["files"]:
                            bundle["files"].append(path)
            if board.changeCount() != count:
                raise ValueError("Clipboard changed while being read")
            if strict and failed and not bundle["representations"] and not bundle["files"]:
                raise OSError("the advertised pasteboard provider could not be read")
            return bundle
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc) == "Clipboard content exceeds the sharing limit":
            return _empty_bundle(N_("Clipboard exceeds the size limit"))
        if strict:
            raise OSError("the pasteboard could not be read safely") from exc
        # Native providers may raise with content in their error messages; do not log them.
        return _empty_bundle(N_("Clipboard could not be read safely"))


def read_bundle(exclusions=()):
    return get_bundle(exclusions, strict=True)


def set_bundle_if_unchanged(bundle, expected_stamp, *, allowed=lambda: True):
    return set_bundle(bundle, expected_stamp=expected_stamp, allowed=allowed)


def set_bundle(bundle, *, expected_stamp=None, allowed=lambda: True):
    """Stage every representation on one native item before replacing the clipboard.

    File references require set_file_paths after explicit file-transfer consent; a received
    clipboard bundle must never publish paths from another machine into Finder.
    """
    global _synced_count, _written_count
    if AppKit is None or not isinstance(bundle, dict) or bundle.get("blocked"):
        return False
    representations = bundle.get("representations")
    if not isinstance(representations, dict) or not representations:
        return False
    try:
        total = 0
        prepared = []
        for mime, data in representations.items():
            if mime not in _NATIVE_TYPES or not isinstance(data, bytes) or len(data) > MAX_REPRESENTATION_BYTES:
                return False
            if mime in ("text/plain", "text/html"):
                data.decode("utf-8")
            total += len(data)
            if total > MAX_BUNDLE_BYTES:
                return False
            prepared.append((_NATIVE_TYPES[mime], data))
        with _LOCK:
            item = AppKit.NSPasteboardItem.alloc().init()
            for native, data in prepared:
                if not item.setData_forType_(AppKit.NSData.dataWithBytes_length_(data, len(data)), native):
                    return False
            # An empty source explicitly means unknown; do not attribute peer content to Beamer.
            if not item.setData_forType_(AppKit.NSData.dataWithBytes_length_(b"", 0), _SOURCE_TYPE):
                return False
            board = AppKit.NSPasteboard.generalPasteboard()
            if not allowed() or (expected_stamp is not None and board.changeCount() != expected_stamp):
                return False
            board.clearContents()
            wrote = bool(board.writeObjects_([item]))
            if wrote:
                _synced_count = _written_count = board.changeCount()
                _clear_received_files()
            return wrote
    except Exception:
        return False


def _png_from_pasteboard(pasteboard, *, strict=False):
    """PNG bytes for the image on the pasteboard, or None. PNG is taken as
    is; TIFF (what most apps put up, and what a Retina grab carries
    uncompressed at 25MB+) is re-encoded through NSBitmapImageRep, which
    also handles the odd TIFF a Windows consumer would never open."""
    png = pasteboard.dataForType_(AppKit.NSPasteboardTypePNG)
    if png is not None and 0 < len(png) <= MAX_REPRESENTATION_BYTES:
        return data_bytes(png)
    missing_png = (strict and png is None and
                   AppKit.NSPasteboardTypePNG in (getattr(pasteboard, "types", lambda: ())() or ()))
    tiff = pasteboard.dataForType_(AppKit.NSPasteboardTypeTIFF)
    return _png_from_tiff(tiff)


def _png_from_tiff(tiff):
    return _png_from_image(tiff)


def _legacy_image_dimensions(data):
    """Read bounded JPEG/TIFF headers before asking AppKit to allocate decoded pixels."""
    if data.startswith(b"\xff\xd8"):
        pos = 2
        while pos + 4 <= len(data):
            if data[pos] != 0xff:
                return None
            while pos < len(data) and data[pos] == 0xff:
                pos += 1
            if pos >= len(data):
                return None
            marker = data[pos]
            pos += 1
            if marker in (0xd8, 0xd9, 0xda):
                return None
            length = int.from_bytes(data[pos:pos + 2], "big")
            if length < 2 or pos + length > len(data):
                return None
            if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7,
                          0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
                if length < 8:
                    return None
                return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 3:pos + 5], "big")
            pos += length
        return None
    if len(data) < 8 or data[:4] not in (b"II*\x00", b"MM\x00*"):
        return None
    endian = "little" if data[:2] == b"II" else "big"
    offset = int.from_bytes(data[4:8], endian)
    if offset < 8 or offset + 2 > len(data):
        return None
    count = int.from_bytes(data[offset:offset + 2], endian)
    if count > 256 or offset + 2 + count * 12 > len(data):
        return None
    dimensions = {}
    for pos in range(offset + 2, offset + 2 + count * 12, 12):
        tag = int.from_bytes(data[pos:pos + 2], endian)
        kind = int.from_bytes(data[pos + 2:pos + 4], endian)
        values = int.from_bytes(data[pos + 4:pos + 8], endian)
        if tag in (256, 257) and values == 1 and kind in (3, 4):
            dimensions[tag] = int.from_bytes(data[pos + 8:pos + (10 if kind == 3 else 12)], endian)
    if 256 in dimensions and 257 in dimensions:
        return dimensions[256], dimensions[257]
    return None


def _png_from_image(image):
    if image is None or not 0 < len(image) <= MAX_REPRESENTATION_BYTES:
        return None
    image = data_bytes(image)
    size = _legacy_image_dimensions(image)
    if not size or not all(0 < side <= 16384 for side in size) or size[0] * size[1] > 32_000_000:
        return None
    native = AppKit.NSData.dataWithBytes_length_(image, len(image))
    rep = AppKit.NSBitmapImageRep.imageRepWithData_(native)
    if rep is None:
        return None
    if (rep.pixelsWide(), rep.pixelsHigh()) != size:
        return None
    png = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None)
    return data_bytes(png) if png is not None and 0 < len(png) <= MAX_REPRESENTATION_BYTES else None


def legacy_bundle(bundle):
    representations = dict(bundle.get('representations') or {})
    if not bundle.get('blocked') and not representations.get('image/png'):
        with _LOCK:
            source = representations.get('image/tiff') or representations.get('image/jpeg')
            png = _png_from_image(source) if source else None
        if png:
            representations['image/png'] = png
    return {**bundle, 'representations': representations}


def get_contents(*, strict=False):
    """(text, png) from the general pasteboard, either None when absent.
    Both are read independently and both are sent: an image copied from
    Finder or a browser usually carries a filename or URL as its text, and
    the pasting app on the other side picks the representation it wants,
    exactly as it would from the source clipboard. Never raises."""
    try:
        for _ in range(3):
            before = _change_count()
            bundle = legacy_bundle(get_bundle(strict=strict))
            if before is not None and _change_count() != before:
                continue
            if bundle["blocked"]:
                return None, None
            representations = bundle["representations"]
            text = representations.get("text/plain", b"").decode("utf-8") or None
            png = representations.get("image/png")
            return text, png
        if strict:
            raise OSError("the pasteboard kept changing during a read")
        return None, None
    except Exception:
        if strict:
            raise
        return None, None


def read_contents():
    """Like get_contents, but raise OSError on failure so a caller can retry an unchanged copy."""
    return get_contents(strict=True)


def _change_count():
    try:
        return AppKit.NSPasteboard.generalPasteboard().changeCount()
    except Exception:
        return None


def change_stamp():
    """A number that changes whenever the pasteboard does, or None when it cannot be read."""
    return _change_count()


def changed_contents():
    """get_contents(), or (None, None) when the pasteboard has not changed since it was last sent
    to or written from the peer. Either way the current contents count as sent from here on."""
    global _synced_count
    if AppKit is None:
        return None, None
    count = _change_count()
    if count is not None and count == _synced_count:
        return None, None
    text, png = get_contents()
    # Only what was read counts as sent: a failed read must not hold this clipboard back.
    if text is not None or png is not None:
        _synced_count = count
    return text, png


def forget_sync():
    """A new link: the peer may have lost what it was sent, so the next switch sends again."""
    global _synced_count
    _synced_count = None


def _clear_received_files():
    global _received_file_count, _received_file_paths
    _received_file_count = None
    _received_file_paths = ()


def is_received_file_stamp(stamp=None):
    """True when the pasteboard still holds files Beamer itself wrote from a peer."""
    if _received_file_count is None:
        return False
    current = _change_count() if stamp is None else stamp
    return current is not None and current == _received_file_count


def received_file_paths():
    """The staged file paths last written by set_file_paths(), when still active."""
    return list(_received_file_paths) if is_received_file_stamp() else []


def write_stamp():
    """The peer write's count, so a later local copy remains eligible for sharing."""
    return _written_count


def set_contents(text, png):
    """Replace the general pasteboard with `text` and/or `png`. Returns True
    when at least one of them was set, False otherwise. Only the PNG
    representation is written for the image; every current app pastes it,
    and a TIFF alongside would double the memory for nothing. Never raises."""
    global _synced_count, _written_count
    if AppKit is None or (text is None and png is None):
        return False
    try:
        with _LOCK:
            pasteboard = AppKit.NSPasteboard.generalPasteboard()
            count = pasteboard.clearContents()
            wrote = False
            if text is not None:
                wrote |= bool(pasteboard.setString_forType_(text, AppKit.NSPasteboardTypeString))
            if png is not None:
                data = AppKit.NSData.dataWithBytes_length_(png, len(png))
                wrote |= bool(pasteboard.setData_forType_(data, AppKit.NSPasteboardTypePNG))
            if wrote:
                _synced_count = _written_count = count
                _clear_received_files()
        return wrote
    except Exception:
        LOGGER.exception("failed to set the macOS clipboard")
        return False


def get_file_paths():
    """Only local file URLs copied deliberately in Finder; plain text is never a file offer."""
    return get_bundle()["files"]


def set_file_paths(paths, *, expected_stamp=None, allowed=lambda: True):
    """Publish received files as NSPasteboard public.file-url entries for Finder's Cmd+V."""
    global _synced_count, _written_count, _received_file_count, _received_file_paths
    if AppKit is None or not paths or len(paths) > _MAX_ITEMS:
        return False
    try:
        with _LOCK:
            local = [Path(path) for path in paths]
            if any(not path.is_absolute() or not path.exists() or path.is_symlink() for path in local):
                return False
            pasteboard = AppKit.NSPasteboard.generalPasteboard()
            if not allowed() or (expected_stamp is not None and pasteboard.changeCount() != expected_stamp):
                return False
            urls = [AppKit.NSURL.fileURLWithPath_(str(path)) for path in local]
            pasteboard.clearContents()
            wrote = bool(pasteboard.writeObjects_(urls))
            if wrote:
                count = pasteboard.changeCount()
                _synced_count = _written_count = _received_file_count = count
                _received_file_paths = tuple(str(path) for path in local)
            return wrote
    except Exception:
        LOGGER.exception("failed to copy received files for paste")
        return False


def set_file_paths_if_unchanged(paths, expected_stamp, *, allowed=lambda: True):
    return set_file_paths(paths, expected_stamp=expected_stamp, allowed=allowed)
