"""One freshly consented monitor, using the same revocable lease as App Beam."""

from app_beam_wayland import WindowPortalCapture


class ScreenPortalCapture(WindowPortalCapture):
    _source_type = 1

    def screens(self, selection=None):
        return self.windows(selection)

    def capture(self, screen, viewport=(), quality=55):
        return self._capture(screen, (viewport, quality) if viewport else 'screen')

    def _consume(self, fd, stream, quality):
        if quality == 'screen':
            return self._consumer.capture_screen(fd, stream)
        return self._consumer.capture_screen(fd, stream, *quality)
