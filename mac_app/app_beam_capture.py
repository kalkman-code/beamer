"""ScreenCaptureKit app-window capture. No display or desktop fallback."""
import os
import threading

from core.app_beam import MAX_BYTES, QUALITIES
from macos_compat import data_bytes, native_dictionary
from portal_capture_mac import _ScreenCaptureKit


def window_key(window):
    owner = window.owningApplication()
    return f'{int(window.windowID())}:{int(owner.processID())}' if owner is not None else ''


class AppWindowCapture:
    def __init__(self):
        self._native = None

    def _adapter(self):
        if self._native is None:
            self._native = _MacWindows()
        return self._native

    def available(self):
        return self._adapter().available()

    def request_permission(self):
        return self._adapter().request_permission()

    def windows(self):
        return self._adapter().windows()

    def capture(self, window, quality):
        return self._adapter().capture(window, quality)

    def close(self):
        if self._native is not None:
            self._native.stop()


class _MacWindows(_ScreenCaptureKit):
    def _content(self):
        if not self.safe() or not self.available():
            return None
        ready, result = threading.Event(), []
        def completed(content, error):
            try:
                if error is None and content is not None and self.safe() and self.available():
                    result.append(content)
            except Exception:
                pass
            finally:
                ready.set()
        self.sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
            True, True, completed)
        return result[0] if ready.wait(.8) and result else None

    def windows(self):
        content = self._content()
        if content is None:
            return []
        choices = []
        for window in content.windows():
            owner = window.owningApplication()
            if (owner is None or owner.processID() == os.getpid() or window.windowLayer() != 0
                    or not window.isOnScreen() or window.frame().size.width < 32
                    or window.frame().size.height < 32 or not window.title()):
                continue
            label = f'{owner.applicationName()} — {window.title()}'
            label = ''.join(c for c in label if ord(c) >= 32 and ord(c) != 127)[:160]
            choices.append((window_key(window), label))
        return sorted(choices, key=lambda item: item[1].casefold())[:128]

    def capture(self, key, quality):
        content = self._content()
        if content is None or quality not in QUALITIES or not hasattr(self.sc, 'SCScreenshotManager'):
            return None
        matches = [window for window in content.windows() if window_key(window) == key
                   and window.windowLayer() == 0 and window.isOnScreen()]
        if len(matches) != 1:
            return None
        window = matches[0]
        extent = window.frame().size
        if extent.width < 1 or extent.height < 1:
            return None
        max_width, max_height, _fps = QUALITIES[quality]
        scale = min(max_width / extent.width, max_height / extent.height, 1)
        configuration = self.sc.SCStreamConfiguration.alloc().init()
        configuration.setWidth_(max(1, int(extent.width * scale)))
        configuration.setHeight_(max(1, int(extent.height * scale)))
        configuration.setShowsCursor_(False)
        content_filter = self.sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(window)
        ready, result = threading.Event(), []
        active = self._cancel
        def completed(image, error):
            try:
                if image is not None and error is None and not active.is_set() and self.safe() and self.available():
                    encoded = self._encode_window(image, max_width, max_height)
                    if encoded is not None:
                        result.append(encoded)
            except Exception:
                pass
            finally:
                ready.set()
        self.sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(
            content_filter, configuration, completed)
        return result[0] if ready.wait(.8) and result and self.safe() and self.available() else None

    def _encode_window(self, image, max_width, max_height):
        q = self.q
        if not (0 < q.CGImageGetWidth(image) <= max_width and 0 < q.CGImageGetHeight(image) <= max_height):
            return None
        for quality in (.65, .4, .2):
            data = self.foundation.NSMutableData.data()
            destination = q.CGImageDestinationCreateWithData(data, 'public.jpeg', 1, None)
            if destination is None:
                return None
            q.CGImageDestinationAddImage(destination, image, native_dictionary({q.kCGImageDestinationLossyCompressionQuality: quality}))
            if not q.CGImageDestinationFinalize(destination):
                return None
            encoded = data_bytes(data)
            if len(encoded) <= MAX_BYTES:
                return encoded
        return None
