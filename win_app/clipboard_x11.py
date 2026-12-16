"""Linux X11 clipboard access through Qt's QClipboard, the same four functions as clipboard_win.py.

On X11 a clipboard is not a store but a promise: the owner keeps the data and answers other
apps' requests for it from its own event loop. QClipboard therefore must only be touched on the
GUI thread, which owns the selection; touched from elsewhere it reads stale data or never answers
a paste. Beamer's callers are the network receiver and sender threads, so every call here runs on
the GUI thread, directly when already on it and otherwise queued to it and waited on. The wait is
bounded: a wedged GUI thread costs one clipboard sync, never the link.

PNG crosses the wire as it lives on the clipboard, so the raw image/png data is handed on
untouched when the source offers it; only an image offered in another form is encoded.
"""

from core.i18n import N_

import logging
import os
from pathlib import Path
import threading
from typing import Optional, Tuple

from PySide6.QtCore import QBuffer, QIODevice, QMimeData, QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImage, QImageReader

from core.clipboard import (MAX_BUNDLE_BYTES, MAX_REPRESENTATION_BYTES, SUPPORTED_REPRESENTATIONS,
                            local_files_from_uri_list, normalise_bundle, privacy_reason,
                            uri_list_from_local_files)
from core import protocol

LOGGER = logging.getLogger(__name__)

PNG_MIME = "image/png"
# Stamped on everything Beamer writes, with a token per write, so dataChanged can tell the echo of
# Beamer's own write from another app's copy.
OWN_FORMAT = "application/x-beamer-own"
TIMEOUT_SECONDS = 2.0
_ANY_STAMP = object()
PRIVACY_FORMATS = ("x-kde-passwordManagerHint", "application/x-kde-passwordManagerHint",
                   "org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
                   "application/x-nspasteboard-concealed", "application/x-nspasteboard-transient",
                   "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")

# Counts dataChanged signals. _synced_counter is its value when the clipboard was last sent to the
# other machine or written from it; None until then and after forget_sync. A switch sends the
# clipboard only when the counter has moved since, so an unchanged screenshot is not pushed across
# on every switch.
_change_counter = 0
_synced_counter = None
_write_stamp = None
_received_file_stamp = None
_received_file_paths = ()
_own_token = 0
_connected_to = None

_runner = None
_runner_app = None
_runner_lock = threading.Lock()


class _Job:
    def __init__(self, fn, args, default):
        self.fn = fn
        self.args = args
        self.result = default
        self.done = threading.Event()
        self.cancelled = False


class _Runner(QObject):
    """Lives on the GUI thread; a queued signal is how a worker gets code run there."""

    run = Signal(object)

    def __init__(self):
        super().__init__()
        self.run.connect(self._execute, Qt.ConnectionType.QueuedConnection)

    def _execute(self, job):
        try:
            # A caller that timed out has been told False, so its write must not land late.
            if not job.cancelled:
                job.result = job.fn(*job.args)
        except Exception:
            LOGGER.exception("clipboard call failed on the GUI thread")
        finally:
            job.done.set()


def _runner_for(app):
    global _runner, _runner_app
    with _runner_lock:
        if _runner is None or _runner_app is not app:
            runner = _Runner()
            runner.moveToThread(app.thread())
            _runner, _runner_app = runner, app
        return _runner


def _on_gui(fn, *args, default, wait=True):
    """fn on the GUI thread. wait=False queues it and returns `default` at once off that thread."""
    app = QGuiApplication.instance()
    if app is None:
        return default
    if QThread.currentThread() == app.thread():
        try:
            return fn(*args)
        except Exception:
            LOGGER.exception("clipboard call failed")
            return default
    job = _Job(fn, args, default)
    _runner_for(app).run.emit(job)
    if not wait:
        return default
    if not job.done.wait(TIMEOUT_SECONDS):
        job.cancelled = True
        LOGGER.warning("the GUI thread did not answer a clipboard call within %s s; skipping it", TIMEOUT_SECONDS)
        return default
    return job.result


def _owns(clipboard) -> bool:
    return clipboard.ownsClipboard()


def _is_own_write(clipboard) -> bool:
    # Ownership first: asking a foreign owner for its formats is a blocking round trip to that app.
    if not _owns(clipboard):
        return False
    mime = clipboard.mimeData()
    return mime is not None and mime.hasFormat(OWN_FORMAT) and bytes(mime.data(OWN_FORMAT)) == str(_own_token).encode()


def _on_data_changed() -> None:
    global _change_counter, _received_file_stamp, _received_file_paths
    # A deferred own notification must not invalidate the stamp already cached by a caller.
    if _synced_counter == _change_counter and _is_own_write(QGuiApplication.clipboard()):
        return
    _change_counter += 1
    _received_file_stamp = None
    _received_file_paths = ()


def _connect() -> None:
    global _connected_to
    app = QGuiApplication.instance()
    if _connected_to is not app:
        QGuiApplication.clipboard().dataChanged.connect(_on_data_changed)
        _connected_to = app


def _image_to_png(image: QImage) -> Optional[bytes]:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        return None
    return bytes(buffer.data())


def legacy_bundle(bundle):
    """Add a bounded PNG fallback from the captured bytes, without another clipboard read.

    This Qt image codec is shared by Windows and the Wayland portal. Header dimensions are
    inspected before decode so a tiny compressed image cannot allocate an unbounded bitmap.
    """
    bundle = normalise_bundle(bundle)
    representations = dict(bundle["representations"])
    if bundle.get("blocked") or PNG_MIME in representations:
        return bundle
    for name in ("image/jpeg", "image/tiff", "image/bmp", "image/webp"):
        payload = representations.get(name)
        if payload is None:
            continue
        source = QBuffer()
        source.setData(payload)
        source.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(source)
        try:
            reader.setDecideFormatFromContent(True)
            size = reader.size()
            if (not size.isValid() or not 1 <= size.width() <= protocol.PNG_MAX_SIDE
                    or not 1 <= size.height() <= protocol.PNG_MAX_SIDE
                    or size.width() * size.height() * 4 > MAX_REPRESENTATION_BYTES):
                continue
            image = reader.read()
            if image.isNull() or image.width() != size.width() or image.height() != size.height():
                continue
            png = _image_to_png(image)
            if protocol.png_fits(png):
                representations[PNG_MIME] = png
                return {**bundle, "representations": representations}
        finally:
            # Qt's codec must release its device while the Python-owned buffer is still alive.
            reader.setDevice(None)
    return bundle


def _read() -> Tuple[Optional[str], Optional[bytes]]:
    for _ in range(3):
        counter = _change_counter
        bundle = _read_bundle()
        if counter != _change_counter:
            continue
        representations = bundle["representations"]
        text = representations.get("text/plain")
        text = text.decode("utf-8", "replace") if text is not None else None
        png = representations.get(PNG_MIME)
        return text or None, png
    return None, None


def _empty_bundle(reason=""):
    return {"representations": {}, "files": [], "blocked": bool(reason), "reason": reason}


def _selection_owner():
    """X11 exposes the selection owner; WM_CLASS/PID belong to it, not keyboard focus."""
    app = QGuiApplication.instance()
    if app is None or app.platformName() != "xcb":
        return None, ""
    try:
        from Xlib.display import Display
        display = Display()
        try:
            window = display.get_selection_owner(display.intern_atom("CLIPBOARD"))
            if not window:
                return 0, ""
            owner_id = window.id
            names = []
            for _ in range(8):
                names.extend(window.get_wm_class() or ())
                pid = window.get_full_property(display.intern_atom("_NET_WM_PID"), 0)
                if pid is not None and len(pid.value):
                    try:
                        names.append(os.readlink(f"/proc/{int(pid.value[0])}/exe"))
                    except OSError:
                        pass
                if names:
                    break
                parent = window.query_tree().parent
                if not parent or parent.id == window.id:
                    break
                window = parent
            return owner_id, " ".join(names)
        finally:
            display.close()
    except Exception:
        return None, ""


def _bounded_data(mime, name, maximum=MAX_REPRESENTATION_BYTES):
    data = mime.data(name)
    if data.size() > maximum:
        raise ValueError("Clipboard exceeds the size limit")
    return bytes(data)


def _read_bundle(exclusions=()):
    _connect()
    counter = _change_counter
    owner, identifier = _selection_owner()
    clipboard = QGuiApplication.clipboard()
    mime = clipboard.mimeData()
    if mime is None:
        return _empty_bundle()
    try:
        value_formats = {name.casefold() for name in PRIVACY_FORMATS}
        markers = {name: _bounded_data(mime, name, 4096) if name.casefold() in value_formats else None
                   for name in mime.formats()}
        reason = privacy_reason(markers, identifier, exclusions)
        if reason:
            return _empty_bundle(reason)
        has_file_urls = mime.hasFormat("text/uri-list")
        representations = {}
        total = 0
        for name in (() if has_file_urls else SUPPORTED_REPRESENTATIONS):
            source = name
            if not mime.hasFormat(source):
                if name == "text/rtf" and mime.hasFormat("application/rtf"):
                    source = "application/rtf"
                elif name == "text/plain" and mime.hasFormat("text/plain;charset=utf-8"):
                    source = "text/plain;charset=utf-8"
                else:
                    continue
            try:
                payload = _bounded_data(mime, source)
            except RuntimeError:
                if name.startswith("image/"):
                    continue
                raise
            total += len(payload)
            if total > MAX_BUNDLE_BYTES:
                return _empty_bundle(N_("Clipboard exceeds the size limit"))
            representations[name] = payload
        if not has_file_urls and not any(name.startswith("image/") for name in representations) and mime.hasImage():
            try:
                image = clipboard.image()
                if not image.isNull():
                    if image.width() * image.height() * 4 > MAX_REPRESENTATION_BYTES:
                        return _empty_bundle(N_("Clipboard image exceeds the size limit"))
                    png = _image_to_png(image)
                    if png:
                        representations[PNG_MIME] = png
            except RuntimeError:
                pass
        files = local_files_from_uri_list(_bounded_data(mime, "text/uri-list")) if has_file_urls else []
        if counter != _change_counter or _selection_owner()[0] != owner:
            return _empty_bundle(N_("Clipboard changed while reading"))
        return normalise_bundle({"representations": representations, "files": files})
    except (ValueError, UnicodeError, RuntimeError) as error:
        if str(error) == "Clipboard exceeds the size limit":
            return _empty_bundle(N_("Clipboard exceeds the size limit"))
        return _empty_bundle(N_("Clipboard could not be read safely"))


def get_bundle(exclusions=()):
    return _on_gui(_read_bundle, exclusions, default=_empty_bundle())


def read_bundle(exclusions=()):
    result = _on_gui(_read_bundle, exclusions, default=None)
    if result is None:
        raise OSError("the X11 clipboard could not be read")
    return result


def _write_bundle(bundle, expected_stamp=_ANY_STAMP, allowed=lambda: True):
    global _own_token, _synced_counter, _write_stamp, _change_counter, _received_file_stamp, _received_file_paths
    bundle = normalise_bundle(bundle)
    if bundle.get("blocked") or not bundle["representations"]:
        return False
    _connect()
    mime = QMimeData()
    for name, payload in bundle["representations"].items():
        if name == "text/plain":
            mime.setText(payload.decode("utf-8").replace("\r\n", "\n"))
        else:
            mime.setData(name, payload)
    if (expected_stamp is not _ANY_STAMP and _change_counter != expected_stamp) or not allowed():
        return False
    _own_token += 1
    mime.setData(OWN_FORMAT, str(_own_token).encode())
    before = _change_counter
    QGuiApplication.clipboard().setMimeData(mime)
    if _change_counter == before:
        _change_counter += 1
    _synced_counter = _change_counter
    _write_stamp = _change_counter
    _received_file_stamp = None
    _received_file_paths = ()
    return True


def _write_file_paths(paths, expected_stamp=_ANY_STAMP, allowed=lambda: True):
    global _own_token, _synced_counter, _write_stamp, _change_counter, _received_file_stamp, _received_file_paths
    if not paths or len(paths) > 1024:
        return False
    try:
        local = [Path(path) for path in paths]
        if any(not path.is_absolute() or not path.exists() or path.is_symlink() for path in local):
            return False
    except (OSError, TypeError, ValueError):
        return False
    resolved = [str(path) for path in local]
    uri_payload = uri_list_from_local_files(resolved)
    if not uri_payload:
        return False
    _connect()
    if (expected_stamp is not _ANY_STAMP and _change_counter != expected_stamp) or not allowed():
        return False
    mime = QMimeData()
    urls = [QUrl.fromLocalFile(path) for path in resolved]
    mime.setUrls(urls)
    mime.setData("text/uri-list", uri_payload)
    mime.setData("x-special/gnome-copied-files", ("copy\n" + "\n".join(url.toString() for url in urls)).encode("utf-8"))
    mime.setData("application/x-kde-cutselection", b"0")
    _own_token += 1
    mime.setData(OWN_FORMAT, str(_own_token).encode())
    before = _change_counter
    QGuiApplication.clipboard().setMimeData(mime)
    if _change_counter == before:
        _change_counter += 1
    _synced_counter = _change_counter
    _write_stamp = _change_counter
    _received_file_stamp = _change_counter
    _received_file_paths = tuple(resolved)
    return True


def get_file_paths():
    """Local file paths currently on the X11 clipboard (text/uri-list)."""
    return get_bundle()["files"]


def set_file_paths(paths, *, expected_stamp=_ANY_STAMP, allowed=lambda: True) -> bool:
    """Publish received local files as X11 text/uri-list for direct Ctrl+V."""
    stamp = _ANY_STAMP if expected_stamp is None else expected_stamp
    return _on_gui(_write_file_paths, list(paths or ()), stamp, allowed, default=False)


def set_file_paths_if_unchanged(paths, expected_stamp, allowed=lambda: True) -> bool:
    return set_file_paths(paths, expected_stamp=expected_stamp, allowed=allowed)


def is_received_file_stamp(stamp=None) -> bool:
    """True when the X11 clipboard still holds files Beamer itself wrote from a peer."""
    if _received_file_stamp is None:
        return False
    current = _change_counter if stamp is None else stamp
    return current is not None and current == _received_file_stamp


def received_file_paths():
    """The staged file paths last written by set_file_paths(), when still active."""
    return list(_received_file_paths) if is_received_file_stamp() else []


def set_bundle(bundle):
    return _on_gui(_write_bundle, bundle, default=False)


def set_bundle_if_unchanged(bundle, expected_stamp, allowed=lambda: True):
    return _on_gui(_write_bundle, bundle, expected_stamp, allowed, default=False)


def _stamp():
    _connect()
    return _change_counter


def change_stamp():
    """A number that moves whenever the clipboard changes, or None until it is being watched.

    Read without waiting, as every platform's change_stamp is: the sender asks under its lock, and
    the GUI thread takes that lock too (update_config when a link comes back). Waiting here for the
    GUI thread wedged both for 2 s at a time after a network blip, and the link's reader, queued
    on the same lock, missed its deadline, so input never resumed on the peer (all-platforms-74).
    The counter is moved only by dataChanged on the GUI thread; reading an int needs no hop. The
    first call off the GUI thread queues the connection and reports None (unknown) meanwhile."""
    if _connected_to is not None and _connected_to is QGuiApplication.instance():
        return _change_counter
    return _on_gui(_stamp, default=None, wait=False)


def write_stamp():
    return _write_stamp


def _changed() -> Tuple[Optional[str], Optional[bytes]]:
    global _synced_counter
    _connect()
    counter = _change_counter
    if counter == _synced_counter:
        return None, None
    text, png = _read()
    # Only what was read counts as sent: a failed read must not hold this clipboard back.
    if text is not None or png is not None:
        _synced_counter = counter
    return text, png


def _write(text: Optional[str], png: Optional[bytes]) -> bool:
    global _own_token, _synced_counter, _write_stamp, _change_counter, _received_file_stamp, _received_file_paths
    _connect()
    mime = QMimeData()
    if text is not None:
        # X11 text is LF; a Windows peer's CRLF would show as stray carriage returns.
        mime.setText(text.replace("\r\n", "\n"))
    if png is not None:
        mime.setData(PNG_MIME, png)
    _own_token += 1
    mime.setData(OWN_FORMAT, str(_own_token).encode())
    before = _change_counter
    QGuiApplication.clipboard().setMimeData(mime)
    if _change_counter == before:
        _change_counter += 1
    _synced_counter = _change_counter
    _write_stamp = _change_counter
    _received_file_stamp = None
    _received_file_paths = ()
    return True


def get_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """(text, png) from the X11 clipboard, either None when absent, both None if there is no Qt
    application or reading failed for any reason. Never raises."""
    return _on_gui(_read, default=(None, None))


def read_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """Like get_contents, but raise OSError if the GUI read failed or timed out."""
    result = _on_gui(_read, default=None)
    if result is None:
        raise OSError("the X11 clipboard could not be read")
    return result


def changed_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """get_contents(), or (None, None) when the clipboard has not changed since it was last sent
    to or written from the other machine. Either way the current contents count as sent from here
    on."""
    return _on_gui(_changed, default=(None, None))


def forget_sync() -> None:
    """A new link: the other machine may have lost what it was sent, so the next switch sends again."""
    global _synced_counter
    _synced_counter = None


def set_contents(text: Optional[str], png: Optional[bytes]) -> bool:
    """Replace the X11 clipboard with `text` and/or `png`. Returns True when at least one was set,
    False if there is no Qt application or the write failed. Never raises."""
    try:
        if png is not None and QImage.fromData(png, "PNG").isNull():
            LOGGER.warning("inbound clipboard image did not decode; setting the text only")
            png = None
        if text is None and png is None:
            return False
    except Exception:
        LOGGER.exception("failed to check an inbound clipboard image")
        return False
    return _on_gui(_write, text, png, default=False)
