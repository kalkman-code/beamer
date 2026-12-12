"""Display-only floating screen viewer; no input forwarding authority."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import QLabel, QMainWindow, QPushButton
from core.i18n import tr
from core.picture_in_picture import frame_dimensions
import theme


class _FrameView(QLabel):
    def __init__(self, expand, parent):
        super().__init__(parent)
        self._expand, self._image = expand, QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAccessibleName(tr('Screen view'))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(240, 160)

    @theme.qt_override
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._expand()
            event.accept()
        else:
            super().mousePressEvent(event)

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._expand()
            event.accept()
        else:
            super().keyPressEvent(event)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        if self._image.isNull():
            self.setPixmap(QPixmap())
            return
        ratio = self.devicePixelRatioF()
        pixels = self._image.scaled(round(self.width() * ratio), round(self.height() * ratio),
                                    Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        pixels.setDevicePixelRatio(ratio)
        self.setPixmap(pixels)


class ScreenViewWindow(QMainWindow):
    def __init__(self, on_close=None, parent=None):
        super().__init__(parent)
        self._on_close, self._closed = on_close, False
        self.setWindowTitle(tr('Screen view'))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumSize(320, 220)
        self.resize(480, 320)
        self.frame_view = _FrameView(self.toggle_expanded, self)
        self.setCentralWidget(self.frame_view)
        QShortcut(QKeySequence.StandardKey.Close, self, activated=self.close)
        self.retry = QPushButton(tr("Try again"))
        self.retry.clicked.connect(lambda: self._retry())
        self._retry = None
        self.statusBar().addPermanentWidget(self.retry)
        self.set_status(tr("Waiting for approval"))
        self.layout().activate()

    def set_close_callback(self, callback):
        self._on_close = callback

    def pixel_size(self):
        ratio = self.frame_view.devicePixelRatioF()
        return max(1, round(self.frame_view.width() * ratio)), max(1, round(self.frame_view.height() * ratio))

    def set_frame(self, frame):
        if frame_dimensions(frame.data, sharp=True) != (frame.width, frame.height):
            return False
        image = QImage.fromData(frame.data, 'JPEG')
        return not image.isNull() and (image.width(), image.height()) == (frame.width, frame.height) and self.set_image(image)

    def set_image(self, image):
        if self._closed:
            return False
        self.frame_view._image = QPixmap.fromImage(image)
        self.frame_view.fit()
        self.statusBar().showMessage(tr('Screen is live'))
        return True

    def set_status(self, text):
        self._retry = None
        self.retry.hide()
        self.statusBar().showMessage(text)

    def show_failure(self, text, retry):
        self.clear()
        self.set_status(text)
        self._retry = retry
        self.retry.show()

    def clear(self):
        self.frame_view._image = QPixmap()
        self.frame_view.fit()
        self.set_status(tr("Screen view stopped"))

    def toggle_expanded(self):
        if not self._closed:
            self.showNormal() if self.isMaximized() else self.showMaximized()

    @theme.qt_override
    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self.clear()
            callback, self._on_close = self._on_close, None
            if callback is not None:
                callback()
        event.accept()
