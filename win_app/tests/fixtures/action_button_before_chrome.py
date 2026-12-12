"""ActionButton measurements captured from widgets.py at 6e942bbe9."""

def _chrome(self, vertical=False):
    option = QStyleOptionButton()
    self.initStyleOption(option)
    option.rect = QRect(0, 0, 100, 100)
    content = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
    return option.rect.height() - content.height() if vertical else option.rect.width() - content.width()

def heightForWidth(self, width):
    width = min(width, self.maximumWidth())
    room = max(1, width - self._chrome())
    vertical_chrome = max(10, self._chrome(vertical=True))
    metrics = self.fontMetrics()
    bounds = metrics.boundingRect(QRect(0, 0, room, 10000), int(Qt.TextFlag.TextWordWrap), self.text())
    if metrics.horizontalAdvance(self.text()) < room:
        return max(28, self.minimumHeight(), max(metrics.height(), bounds.height()) + vertical_chrome)
    return max(28, self.minimumHeight(), bounds.height() + vertical_chrome)

def sizeHint(self):
    width = min(240, max(64, self.fontMetrics().horizontalAdvance(self.text()) + self._chrome() + 2))
    return QSize(width, self.heightForWidth(width))
