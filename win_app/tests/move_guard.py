"""Record widgets that app code moves while they are still in a layout.

Qt's implicit move (addWidget, insertWidget or setParent on a widget another layout still holds)
deletes the old QWidgetItem without telling PySide. A wrapper made earlier by an itemAt walk then
stays registered at the freed address, and a later QObject built there can crash PySide 6.12 in
retrieveMetaObject. App code must call widgets.detach_widget first. Deleting a widget a layout
still holds (deleteLater without removeWidget) drops its QWidgetItem through the same Qt path, so
it counts too. While watching() is active, each implicit move or laid-out delete made from win_app
code (not from tests) is recorded as "file:line".
"""
import contextlib
import os
import traceback

import shiboken6
from PySide6 import QtWidgets as W
from PySide6.QtCore import QObject

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TESTS = os.path.join(_APP, "tests") + os.sep


def holding_layout(widget):
    if not isinstance(widget, W.QWidget):
        return None
    parent = widget.parentWidget()
    if parent is None:
        return None
    for layout in parent.findChildren(W.QLayout):
        if layout.indexOf(widget) >= 0:
            return layout
    return None


def _site():
    for frame in reversed(traceback.extract_stack()[:-3]):
        path = os.path.abspath(frame.filename)
        if path.startswith(_APP + os.sep) and not path.startswith(_TESTS):
            return f"{os.path.relpath(path, _APP)}:{frame.lineno}"
    return None


# (class, method, index of the widget argument)
_TARGETS = (
    (W.QLayout, "addWidget", 0),
    (W.QBoxLayout, "addWidget", 0),
    (W.QBoxLayout, "insertWidget", 1),
    (W.QGridLayout, "addWidget", 0),
    (W.QStackedLayout, "addWidget", 0),
    (W.QStackedLayout, "insertWidget", 1),
    (W.QFormLayout, "addRow", 1),
    (W.QFormLayout, "setWidget", 2),
    (W.QStackedWidget, "addWidget", 0),
    (W.QStackedWidget, "insertWidget", 1),
    (W.QSplitter, "addWidget", 0),
    (W.QSplitter, "insertWidget", 1),
    (W.QScrollArea, "setWidget", 0),
)


@contextlib.contextmanager
def watching():
    """Yield a dict of site -> count of implicit moves made while active."""
    moves = {}

    def note():
        site = _site()
        if site is not None:
            moves[site] = moves.get(site, 0) + 1

    originals = []
    for cls, name, position in _TARGETS:
        if name not in cls.__dict__:
            continue
        original = cls.__dict__[name]

        def patched(self, *args, _original=original, _position=position, **kwargs):
            if len(args) > _position and holding_layout(args[_position]) is not None:
                note()
            return _original(self, *args, **kwargs)
        originals.append((cls, name, original))
        setattr(cls, name, patched)
    set_parent = W.QWidget.__dict__["setParent"]

    def patched_set_parent(self, *args):
        if holding_layout(self) is not None and (len(args) > 1 or (args[0] if args else None)
                                                  is not self.parentWidget()):
            note()
        return set_parent(self, *args)
    originals.append((W.QWidget, "setParent", set_parent))
    W.QWidget.setParent = patched_set_parent
    delete_later = QObject.__dict__["deleteLater"]

    def patched_delete_later(self):
        if shiboken6.isValid(self) and holding_layout(self) is not None:
            note()
        return delete_later(self)
    originals.append((QObject, "deleteLater", delete_later))
    QObject.deleteLater = patched_delete_later
    try:
        yield moves
    finally:
        for cls, name, original in reversed(originals):
            setattr(cls, name, original)
