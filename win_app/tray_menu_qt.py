"""Render the desktop's shared audio rows with native Qt menu actions."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QStyle, QStyleOptionMenuItem


import theme


def pending_audio_icon():
    dot = QPixmap(16, 16)
    dot.fill(Qt.GlobalColor.transparent)
    painter = QPainter(dot)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(theme.colour('signal')))
    painter.drawEllipse(5, 5, 6, 6)
    painter.end()
    return QIcon(dot)


def add_tray_action(menu, title="", callback=None, *, separator=False):
    action = QAction(title, menu)
    action.setSeparator(separator)
    if callback is not None:
        action.triggered.connect(callback)
    menu.addAction(action)
    return action


def add_tray_submenu(menu, title):
    # Give PySide a Python-created wrapper before Qt takes ownership of the submenu.
    submenu = QMenu(title, menu)
    menu.addMenu(submenu)
    return submenu


def set_menu_caption(menu, action, title):
    title = " ".join(title.splitlines()).replace("\t", " ")
    screen = menu.screen()
    caption = title
    if screen is not None:
        # QMenu clips an oversized menu to the screen without eliding individual labels.
        style = menu.style()
        option = QStyleOptionMenuItem()
        menu.initStyleOption(option, action)
        metric = style.pixelMetric
        margins = 2 * sum(max(0, metric(value, option, menu)) for value in (
            QStyle.PixelMetric.PM_MenuPanelWidth, QStyle.PixelMetric.PM_MenuHMargin,
            QStyle.PixelMetric.PM_MenuDesktopFrameWidth,
        ))
        chrome = style.sizeFromContents(QStyle.ContentsType.CT_MenuItem, option,
                                        QSize(0, option.fontMetrics.height()), menu).width()
        width = screen.availableGeometry().width() - margins - chrome
        caption = option.fontMetrics.elidedText(title, Qt.TextElideMode.ElideMiddle, max(0, width))
    action.setText(caption.replace("&", "&&"))
    action.setToolTip(title if caption != title else "")


def _keyed(rows):
    states = 0
    for row in rows:
        if row.children:
            key = ("submenu", row.value)
        elif row.action is None:
            key = ("state", states)
            states += 1
        elif row.action in ("destination", "output"):
            key = (row.action, row.value)
        elif row.action == "separator":
            key = ("separator", row.value)
        else:
            key = (row.action, None)
        yield key, row


class AudioActions:
    def __init__(self, menu, before, dispatch, shown):
        self.menu = menu
        self.before = before
        self.dispatch = dispatch
        self.shown = shown
        self.entries = []
        self._open = set()
        self._groups = {}

    def rebuild(self, rows):
        self._open.clear()
        self.entries = self._reconcile(self.menu, self.entries, rows, self.before)

    def _reconcile(self, menu, entries, rows, before=None):
        remaining = {entry[0]: entry for entry in entries}
        ordered = []
        for key, row in _keyed(rows):
            entry = remaining.pop(key, None)
            ordered.append(entry if entry is not None else self._create(menu, key, row))
        for _, action, submenu, _ in remaining.values():
            menu.removeAction(action)
            if submenu is not None:
                submenu.deleteLater()
            action.deleteLater()
        if [entry[0] for entry in ordered] != [entry[0] for entry in entries]:
            for _, action, _, _ in ordered:
                menu.insertAction(before, action)
        self._refresh(menu, ordered, rows)
        return ordered

    def _create(self, menu, key, row):
        action = QAction(menu)
        if row.children:
            submenu = QMenu(menu)
            # Own a Python-created QAction too. PySide can invalidate a wrapper
            # from QMenu.menuAction() when a popup opens a regular window.
            action.setMenu(submenu)
            # A Linux tray host can display Qt's exported menu without showing a QWidget.
            submenu.aboutToShow.connect(lambda: self._open.add(submenu))
            submenu.aboutToHide.connect(lambda: self._open.discard(submenu))
            return key, action, submenu, []
        if row.action == "separator":
            action.setSeparator(True)
        elif row.action is not None:
            action.triggered.connect(lambda _checked, item=action, kind=row.action:
                                     self.dispatch(kind, item.data()))
            if row.action in ("destination", "output"):
                if menu not in self._groups:
                    self._groups[menu] = QActionGroup(menu)
                self._groups[menu].addAction(action)
        return key, action, None, []

    def refresh(self, rows):
        self._refresh(self.menu, self.entries, rows)

    def _refresh(self, menu, entries, rows):
        current = dict(_keyed(rows))
        for key, action, submenu, children in entries:
            row = current.get(key)
            if row is None:
                action.setEnabled(False)
                if key[0] in ("state", "separator"):
                    action.setVisible(False)
                if action.isCheckable():
                    action.setChecked(False)
                continue
            action.setVisible(True)
            self._reflect(menu, action, row)
            if submenu is not None:
                if submenu in self._open:
                    self._refresh(submenu, children, row.children)
                else:
                    children[:] = self._reconcile(submenu, children, row.children)

    def _reflect(self, menu, action, row):
        action.setEnabled(row.enabled)
        action.setCheckable(row.checked is not None)
        if row.checked is not None:
            action.setChecked(row.checked)
        action.setData(row.value)
        if not action.isSeparator():
            set_menu_caption(menu, action, self.shown(row.title))
