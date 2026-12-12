"""Contextual feature diagrams, matching the Mac's two-computer illustrations."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

import theme
from core.i18n import N_, tr
from core.transfer_preview import pair_geometry


PICTURES = {
    "input-mode": (N_('This computer'), N_("Other computer"), N_("Keyboard and mouse"), "right"),
    "input-sources": (N_("Two computers"), N_('This computer'), N_("Keyboard from one, pointer from the other"), "right"),
    "key-routes": (N_('This computer'), N_("Other computer"), N_("Only the keys you chose"), "right"),
    "key-source": (N_("Other computer"), N_('This computer'), N_("Only the keys you allow"), "right"),
    "ignored-inputs": (N_('This computer'), N_("Other computer"), N_("These keys stay here"), "stop"),
    "media-keys": (N_('This computer'), N_("Other computer"), N_("Media keys"), "right"),
    "file-sending": (N_('This computer'), N_("Paired computer"), N_("Files and folders"), "right"),
    "file-receiving": (N_("Paired computer"), N_('This computer'), N_("Offers you accept"), "right"),
    "clipboard": (N_('This computer'), N_("Other computer"), N_("Text and images you copy"), "both"),
}


class FeaturePicture(QWidget):
    def __init__(self, spec, compact=False):
        super().__init__()
        self.spec = spec
        self.compact = compact
        self.setProperty("vernier", "plain")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFont(theme.font(theme.TYPE["small"]))
        left, right, words, _way = spec
        self.setAccessibleName(f"{tr(left)}, {tr(words)}, {tr(right)}")

    @theme.qt_override
    def hasHeightForWidth(self):
        return True

    @theme.qt_override
    def heightForWidth(self, width):
        if self.compact:
            return int(self.pair_geometry(width)['height'])
        caption = self.fontMetrics().boundingRect(
            0, 0, max(1, width), 1000, int(Qt.TextFlag.TextWordWrap), tr(self.spec[2]))
        return max(96, caption.height() + 76)

    @theme.qt_override
    def sizeHint(self):
        return QSize(400, self.heightForWidth(400))

    def pair_geometry(self, width):
        def measure(text, room, bold):
            font = theme.font(theme.TYPE['small'], 600 if bold else 400)
            return QFontMetricsF(font).boundingRect(QRectF(0, 0, room, 10000),
                int(Qt.TextFlag.TextWordWrap), tr(text)).height()
        return pair_geometry(width, self.spec[:2], self.spec[2], measure)

    def _draw_pair(self, painter):
        layout = self.pair_geometry(self.width())
        for title, machine, icon, label in zip(self.spec[:2], layout['machines'], layout['icons'], layout['labels']):
            painter.setPen(QPen(QColor(theme.colour('edge')), 1))
            painter.setBrush(QColor(theme.colour('well')))
            painter.drawRoundedRect(QRectF(*machine).adjusted(.5, .5, -.5, -.5), 7, 7)
            x, y, _, _ = icon
            painter.setPen(QPen(QColor(theme.colour('ink_3')), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(x + 2.5, y + 3.5, 15, 10), 1, 1)
            painter.drawLine(QPointF(x + 10, y + 13.5), QPointF(x + 10, y + 17))
            painter.drawLine(QPointF(x + 6, y + 17), QPointF(x + 14, y + 17))
            painter.setFont(theme.font(theme.TYPE['small'], 600))
            painter.setPen(QColor(theme.colour('ink')))
            painter.drawText(QRectF(*label), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, tr(title))
        x, y, _, _ = layout['chevron']
        arrow = QPainterPath()
        arrow.moveTo(x + 13, y + 10)
        arrow.lineTo(x + 19, y + 16)
        arrow.lineTo(x + 13, y + 22)
        painter.setPen(QPen(QColor(theme.colour('signal')), 2, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(arrow)
        painter.setFont(self.font())
        painter.setPen(QColor(theme.colour('ink_2')))
        painter.drawText(QRectF(*layout['caption']),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                         tr(self.spec[2]))

    @theme.qt_override
    def paintEvent(self, _event):
        left, right, words, way = self.spec
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.compact:
            self._draw_pair(painter)
            return
        painter.setFont(self.font())
        caption_height = self.height() - 76
        painter.setPen(QColor(theme.colour("ink_2")))
        painter.drawText(QRectF(0, 0, self.width(), caption_height),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                         tr(words))
        top, machine_width = caption_height + 8, min(150, max(1, (self.width() - 64) / 2))
        for x, title in ((0.5, left), (self.width() - machine_width - 0.5, right)):
            rect = QRectF(x, top + 0.5, machine_width, 56)
            painter.setPen(QPen(QColor(theme.colour("edge")), 1))
            painter.setBrush(QColor(theme.colour("well")))
            painter.drawRoundedRect(rect, 7, 7)
            painter.setPen(QColor(theme.colour("ink")))
            title = self.fontMetrics().elidedText(tr(title), Qt.TextElideMode.ElideRight, round(machine_width - 12))
            painter.drawText(rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, title)
        start, end = machine_width + 8, self.width() - machine_width - 8
        middle, centre = top + 28, self.width() / 2
        ink = QColor(theme.colour("ink_3" if way == "stop" else "signal"))
        pen = QPen(ink, 1.5)
        if way == "stop":
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(start, middle), QPointF(centre - 7, middle))
            painter.drawLine(QPointF(centre + 7, middle), QPointF(end, middle))
            painter.setPen(QPen(ink, 2))
            painter.drawLine(round(centre - 5), round(middle - 5), round(centre + 5), round(middle + 5))
            painter.drawLine(round(centre - 5), round(middle + 5), round(centre + 5), round(middle - 5))
        else:
            painter.setPen(pen)
            painter.drawLine(round(start), round(middle), round(end - 2), round(middle))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            for x, direction in ((end, 1), (start, -1)) if way == "both" else ((end, 1),):
                head = QPainterPath()
                head.moveTo(x, middle)
                head.lineTo(x - 8 * direction, middle - 5)
                head.lineTo(x - 8 * direction, middle + 5)
                head.closeSubpath()
                painter.drawPath(head)


def picture(key):
    spec = PICTURES.get(key)
    return FeaturePicture(spec, key in ('file-sending', 'file-receiving')) if spec else None
