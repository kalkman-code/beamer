"""Native Windows laser marker, in Qt's global logical coordinates."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QPainter, QPen
from PySide6.QtWidgets import QWidget
import theme


class LaserOverlay(QWidget):
    SIZE = 20

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(self.SIZE, self.SIZE)

    @staticmethod
    def position():
        point = QCursor.pos()
        return point.x(), point.y()

    def show_at(self, point):
        self.move(round(point[0] - self.SIZE / 2), round(point[1] - self.SIZE / 2))
        super().show()

    @theme.qt_override
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("white"), 2))
        painter.setBrush(QColor(255, 31, 31, 224))
        painter.drawEllipse(QRectF(1, 1, self.SIZE - 2, self.SIZE - 2))
