"""ScreenCast consent and lease-scoped PipeWire consumption, without an XWayland fallback."""

import ctypes as c
import ctypes.util
import os
import threading

from core.portal_peek import Frame, MAX_BYTES
from core.portal_wire import frame_dimensions
from portal import JeepneyBus, Portal, SESSION, TokenStore, plain

SCREENCAST = "org.freedesktop.portal.ScreenCast"


def matching_stream(streams, region, *, screens=None):
    x, y, width, height = region
    found = []
    for node, properties in streams:
        properties = plain(properties)
        position, size = properties.get("position"), properties.get("size")
        if (type(node) is not int or node <= 0 or properties.get("source_type", 1) != 1
                or not isinstance(position, (tuple, list)) or len(position) != 2
                or not isinstance(size, (tuple, list)) or len(size) != 2
                or any(type(value) is not int for value in (*position, *size))
                or not 0 < size[0] <= 16384 or not 0 < size[1] <= 16384):
            continue
        sx, sy = position
        sw, sh = size
        if screens is not None and (sx, sy, sw, sh) not in screens:
            continue
        if sx <= x and sy <= y and x + width <= sx + sw and y + height <= sy + sh:
            found.append((node, properties))
    return found[0] if len(found) == 1 else None


def _current_screens():
    from desktop_portal import display_map
    return [(rect.x, rect.y, rect.width, rect.height) for rect in display_map().values()]


class ScreenCastCapture:
    def __init__(self, *, connect=None, tokens=None, consumer=None, safety=None, close_fd=os.close,
                 screens=_current_screens):
        self._connect = connect or (lambda: Portal(JeepneyBus()))
        self._tokens = tokens or TokenStore("portal-peek-screencast")
        self._consumer = consumer
        self._safety = safety or (lambda: False)
        self._close_fd = close_fd
        self._screens = screens
        self._enabled = False
        self._generation = 0
        self._portal = self._session = self._fd = None
        self._streams = []
        self._lock = threading.RLock()

    def set_enabled(self, enabled):
        self._enabled = enabled is True
        self._generation += 1
        if not self._enabled:
            self._close()

    def request_permission(self):
        self._close()
        self._enabled = True
        self._generation += 1
        generation = self._generation
        try:
            if self._consumer is None:
                self._consumer = PipeWireConsumer()
            portal = self._connect()
            self._portal = portal
            version = portal.version(SCREENCAST)
            if version < 1:
                raise RuntimeError("ScreenCast unavailable")
            session_token = portal.token()
            created = portal.request(SCREENCAST, "CreateSession", "a{sv}", lambda token: ({
                "handle_token": ("s", token), "session_handle_token": ("s", session_token)},))
            self._session = session = created["session_handle"]
            if not isinstance(session, str) or not session.startswith("/"):
                raise ValueError("Invalid session")
            options = {"types": ("u", 1), "multiple": ("b", True)}
            if version >= 2:
                options["cursor_mode"] = ("u", 1)
            if version >= 4:
                options["persist_mode"] = ("u", 2)
                restored = self._tokens.read()
                self._tokens.write("")
                if restored:
                    options["restore_token"] = ("s", restored)
            portal.request(SCREENCAST, "SelectSources", "oa{sv}", lambda token: (
                session, dict(options, handle_token=("s", token))), session=session)
            started = portal.request(SCREENCAST, "Start", "osa{sv}", lambda token: (
                session, "", {"handle_token": ("s", token)}), session=session)
            if generation != self._generation or not self._enabled:
                self._close()
                return False
            streams = started.get("streams", [])
            if not isinstance(streams, (list, tuple)) or not streams or len(streams) > 16:
                raise ValueError("Missing monitor streams")
            self._streams = streams
            restore = started.get("restore_token", "")
            if version >= 4 and isinstance(restore, str) and len(restore) <= 4096:
                self._tokens.write(restore)
            reply = portal.call(SCREENCAST, "OpenPipeWireRemote", "oa{sv}", (session, {}))
            fd = reply[0]
            if type(fd) is not int or fd < 0:
                raise ValueError("Missing PipeWire remote")
            self._fd = fd
            if generation != self._generation or not self._enabled:
                self._close()
                return False
            return True
        except Exception:
            self._close()
            return False

    def available(self):
        with self._lock:
            if not self._enabled or self._portal is None or self._fd is None:
                return False
            try:
                for path, interface, member, _body in self._portal.signals(0):
                    if path == self._session and interface == SESSION and member == "Closed":
                        self._close()
                        return False
                return True
            except Exception:
                self._close()
                return False

    def safe(self):
        try:
            return self._enabled and self._safety() is True
        except Exception:
            return False

    def capture(self, region):
        if (type(region) is not tuple or len(region) != 4 or any(type(v) is not int for v in region)
                or not 0 < region[2] <= 640 or not 0 < region[3] <= 384
                or not self.available() or not self.safe()):
            return None
        generation = self._generation
        leased_fd = None
        try:
            stream = matching_stream(self._streams, region, screens=self._screens())
            if stream is None:
                return None
            with self._lock:
                if generation != self._generation or self._fd is None or not self._enabled:
                    return None
                leased_fd = os.dup(self._fd)
            frame = self._consumer.capture(leased_fd, stream, region)
            if generation != self._generation or not self.available() or not self.safe():
                return None
            return frame
        except Exception:
            return None
        finally:
            if leased_fd is not None:
                os.close(leased_fd)

    def stop(self):
        self.set_enabled(False)

    def _close(self):
        with self._lock:
            portal, fd = self._portal, self._fd
            self._portal = self._session = self._fd = None
            self._streams = []
            if portal is not None:
                try:
                    # Closing this dedicated bus connection revokes its portal session, without
                    # waiting up to the D-Bus call timeout on the GUI's disable path.
                    portal.close()
                except Exception:
                    pass
            if fd is not None:
                try:
                    self._close_fd(fd)
                except OSError:
                    pass


class PipeWireConsumer:
    """A fresh bounded appsink per lease: no streaming or cached pixels between calls."""

    def __init__(self):
        self.gst = c.CDLL(ctypes.util.find_library("gstreamer-1.0") or "libgstreamer-1.0.so.0")
        self.app = c.CDLL(ctypes.util.find_library("gstapp-1.0") or "libgstapp-1.0.so.0")
        def bind(lib, name, result, *args):
            function = getattr(lib, name)
            function.restype, function.argtypes = result, args
        bind(self.gst, "gst_init", None, c.c_void_p, c.c_void_p)
        bind(self.gst, "gst_parse_launch", c.c_void_p, c.c_char_p, c.c_void_p)
        bind(self.gst, "gst_element_set_state", c.c_int, c.c_void_p, c.c_int)
        bind(self.gst, "gst_bin_get_by_name", c.c_void_p, c.c_void_p, c.c_char_p)
        bind(self.gst, "gst_object_unref", None, c.c_void_p)
        bind(self.gst, "gst_sample_unref", None, c.c_void_p)
        bind(self.gst, "gst_sample_get_buffer", c.c_void_p, c.c_void_p)
        bind(self.gst, "gst_buffer_get_size", c.c_size_t, c.c_void_p)
        bind(self.gst, "gst_buffer_extract", c.c_size_t, c.c_void_p, c.c_size_t, c.c_void_p, c.c_size_t)
        bind(self.gst, "gst_element_factory_find", c.c_void_p, c.c_char_p)
        bind(self.app, "gst_app_sink_try_pull_sample", c.c_void_p, c.c_void_p, c.c_uint64)
        self.gst.gst_init(None, None)
        for name in ("pipewiresrc", "videoconvert", "videoscale", "videocrop", "jpegenc", "appsink"):
            factory = self.gst.gst_element_factory_find(name.encode("ascii"))
            if not factory:
                raise RuntimeError("Missing screen-cast consumer")
            self.gst.gst_object_unref(factory)

    def capture(self, remote_fd, stream, region):
        node, properties = stream
        sx, sy = properties["position"]
        sw, sh = properties["size"]
        x, y, width, height = region
        left, top = x - sx, y - sy
        fd = os.dup(remote_fd)
        try:
            # Scaling to compositor coordinates first makes fractional-scale crops explicit.
            source = f"pipewiresrc fd={fd} path={node} do-timestamp=true"
            serial = properties.get("pipewire-serial")
            if type(serial) is int and 0 < serial < 2 ** 64:
                source += f' target-object="{serial}"'
            description = (f"{source} ! videoconvert ! videoscale ! video/x-raw,width={sw},height={sh} "
                           f"! videocrop left={left} top={top} right={sw-left-width} bottom={sh-top-height} "
                           "! videoscale ! video/x-raw,width=160,height=96 ! jpegenc quality=55 "
                           "! appsink name=portal_sink max-buffers=1 drop=true sync=false")
            return self._pull(description)
        finally:
            os.close(fd)

    def capture_window(self, remote_fd, stream, quality):
        from core.app_beam import MAX_BYTES as WINDOW_MAX_BYTES, QUALITIES
        if quality not in QUALITIES:
            return None
        node, properties = stream
        if type(node) is not int or not 0 < node < 2**32 or properties.get('source_type') != 2:
            return None
        width, height, _fps = QUALITIES[quality]
        fd = os.dup(remote_fd)
        try:
            # Only nodes in this portal's private remote are reachable. Fit the complete window;
            # its size may change while sharing and is not necessarily reported by the portal.
            description = (f'pipewiresrc fd={fd} path={node} do-timestamp=true ! videoconvert ! '
                           f'videoscale add-borders=true ! video/x-raw,width={width},height={height} ! '
                           'jpegenc quality=55 ! appsink name=portal_sink max-buffers=1 drop=true sync=false')
            from core.app_beam import dimensions
            frame = self._pull(description, width=width, height=height, max_bytes=WINDOW_MAX_BYTES,
                               dimensions=dimensions)
            return frame.data if frame is not None else None
        finally:
            os.close(fd)

    def capture_screen(self, remote_fd, stream, viewport=(), quality=55):
        from core import picture_in_picture as pip
        node, properties = stream
        if (type(node) is not int or not 0 < node < 2**32
                or type(properties.get('source_type')) is not int or properties['source_type'] != 1):
            return None
        size = properties.get('size', (960, 540))
        if (not isinstance(size, (tuple, list)) or len(size) != 2
                or any(type(value) is not int or not 0 < value <= 16384 for value in size)):
            return None
        if viewport:
            width, height = pip.fit_size(*size, viewport)
        else:
            width, height = (960, 540) if size[0] >= size[1] else (540, 960)
        fd = os.dup(remote_fd)
        try:
            description = (f'pipewiresrc fd={fd} path={node} do-timestamp=true ! videoconvert ! '
                           f'videoscale add-borders=true ! video/x-raw,width={width},height={height} ! '
                           f'jpegenc quality={quality} ! appsink name=portal_sink max-buffers=1 drop=true sync=false')
            return self._pull(description, width=width, height=height,
                              max_bytes=pip.byte_limit(width, height) if viewport else pip.MAX_BYTES,
                              dimensions=lambda data: pip.frame_dimensions(data, sharp=bool(viewport)))
        finally:
            os.close(fd)

    def _pull(self, description, *, width=160, height=96, max_bytes=MAX_BYTES,
              dimensions=lambda data: frame_dimensions(data, 'jpeg')):
        pipeline = self.gst.gst_parse_launch(description.encode("ascii"), None)
        if not pipeline:
            return None
        sink = sample = None
        try:
            sink = self.gst.gst_bin_get_by_name(pipeline, b"portal_sink")
            if not sink or self.gst.gst_element_set_state(pipeline, 4) == 0:
                return None
            sample = self.app.gst_app_sink_try_pull_sample(sink, 350_000_000)
            if not sample:
                return None
            buffer = self.gst.gst_sample_get_buffer(sample)
            count = self.gst.gst_buffer_get_size(buffer)
            if not 0 < count <= max_bytes:
                return None
            output = c.create_string_buffer(count)
            if self.gst.gst_buffer_extract(buffer, 0, output, count) != count:
                return None
            data = output.raw
            return Frame(data, width, height, "jpeg") if dimensions(data) == (width, height) else None
        finally:
            self.gst.gst_element_set_state(pipeline, 1)
            if sample:
                self.gst.gst_sample_unref(sample)
            if sink:
                self.gst.gst_object_unref(sink)
            self.gst.gst_object_unref(pipeline)
