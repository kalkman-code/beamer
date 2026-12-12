"""Pixel checks for captions painted by compact Windows sidebar buttons."""

from PySide6.QtCore import QRectF
from PySide6.QtGui import QFontMetricsF, QPalette


def caption_bounds(button):
    area = button._text_rect()
    layout = button._caption_layout(area.width())
    if layout.lineCount() != 1:
        raise AssertionError(f"caption wraps into {layout.lineCount()} lines: {button.text()!r}")
    line = layout.lineAt(0)
    top = area.y() + (area.height() - layout.boundingRect().height()) / 2 + line.y()
    glyphs = QFontMetricsF(button._caption_font()).tightBoundingRect(button.text())
    return QRectF(area.x() + line.x() + glyphs.x(), top + line.ascent() + glyphs.y(),
                  glyphs.width(), glyphs.height())


def painted_caption_bounds(button, image=None):
    if image is None:
        image = button.grab().toImage()
    area = button._text_rect()
    expected = caption_bounds(button)
    scale = image.devicePixelRatio()
    background = image.pixelColor(round((area.right() - 1) * scale), round(area.center().y() * scale))
    foreground = button.palette().color(QPalette.ColorRole.ButtonText)
    scan = expected.adjusted(-1, -1, 1, 1).intersected(QRectF(area))

    def distance(first, second):
        return sum((a - b) ** 2 for a, b in zip(first.getRgb()[:3], second.getRgb()[:3]))

    # How far a pixel sits from the background towards the caption colour. Unhinted greyscale
    # antialiasing (Linux) can split a thin stem across two pixels near half coverage each.
    contrast = max(1, distance(foreground, background))

    def coverage(colour):
        return sum((c - b) * (f - b) for c, b, f in zip(colour.getRgb()[:3], background.getRgb()[:3],
                                                        foreground.getRgb()[:3])) / contrast

    xs = []
    ys = []
    for y in range(max(0, round(scan.top() * scale)), min(image.height(), round((scan.bottom() + 1) * scale))):
        for x in range(max(0, round(scan.left() * scale)), min(image.width(), round((scan.right() + 1) * scale))):
            colour = image.pixelColor(x, y)
            if distance(colour, background) > 225 and coverage(colour) >= 0.3:
                xs.append(x)
                ys.append(y)
    if not xs:
        raise AssertionError(f"no caption pixels inside {area.getRect()}: {button.text()!r}")

    actual = QRectF(min(xs) / scale, min(ys) / scale,
                    (max(xs) - min(xs) + 1) / scale, (max(ys) - min(ys) + 1) / scale)
    if not area.contains(actual.toAlignedRect()):
        raise AssertionError(f"caption ink escapes its area: {actual} outside {area}")
    # Font metrics describe fractional edges. Compare with where each edge can land in this raster.
    differences = tuple(abs(a - round(b * scale) / scale) for a, b in zip(
        (actual.left(), actual.top(), actual.right(), actual.bottom()),
        (expected.left(), expected.top(), expected.right(), expected.bottom())))
    if max(differences) > 2:
        raise AssertionError(f"caption ink bounds {actual} differ from expected {expected}: {button.text()!r}")
    return actual


def erase_caption(image, button, *, clipped=False):
    area = caption_bounds(button)
    scale = image.devicePixelRatio()
    sample = button._text_rect()
    background = image.pixelColor(round((sample.right() - 1) * scale), round(sample.center().y() * scale))
    if not clipped:
        image.fill(background)
        return image
    area.setLeft(area.center().x())
    left = max(0, round(area.left() * scale))
    top = max(0, round(area.top() * scale))
    right = min(image.width(), round((area.right() + 1) * scale))
    bottom = min(image.height(), round((area.bottom() + 1) * scale))
    for y in range(top, bottom):
        for x in range(left, right):
            image.setPixelColor(x, y, background)
    return image
