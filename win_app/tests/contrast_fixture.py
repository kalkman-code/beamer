from contextlib import contextmanager

from PySide6.QtGui import QFont


@contextmanager
def grayscale_text(app, font=None):
    original = app.font()
    measured = QFont(original if font is None else font)
    # LCD colour fringes vary by executor. WCAG permits disabling antialiasing when
    # assessing text contrast: https://www.w3.org/WAI/WCAG21/Understanding/contrast-minimum.html
    measured.setStyleStrategy(measured.styleStrategy() | QFont.StyleStrategy.NoSubpixelAntialias)
    app.setFont(measured)
    try:
        yield
    finally:
        app.setFont(original)
