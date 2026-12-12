"""Logical settings controls, independent of their decorative and implementation children."""

import AppKit
from functools import lru_cache


@lru_cache(maxsize=None)
def _takes_mouse(kind):
    for cls in kind.__mro__:
        if cls is AppKit.NSView:
            break
        if "mouseDown_" in cls.__dict__:
            return True
    return False


@lru_cache(maxsize=None)
def _control_kind(kind):
    import widgets
    from feature_details import _DisclosureStack
    from inline_choice import InlineChoice

    # Native isinstance checks cross the ObjC bridge. Class membership is static; visibility,
    # editability and the responsive view's owner still come from each current view below.
    if issubclass(kind, (InlineChoice, _DisclosureStack, widgets._ControlBox)):
        return "control"
    if issubclass(kind, widgets._ResponsiveView):
        return "responsive"
    if issubclass(kind, AppKit.NSTextField):
        return "text"
    if issubclass(kind, (AppKit.NSControl, widgets.Pressable, widgets._RulerView)) or _takes_mouse(kind):
        return "control"
    return "container"


def logical_controls(root, include_hidden=()):
    found = []

    def walk(view, first=False):
        if not first and view.isHidden() and view not in include_hidden:
            return
        kind = _control_kind(type(view))
        if kind == "control":
            found.append(view)
            return
        if kind == "responsive":
            import widgets
            if isinstance(view.owner, (widgets.FieldRow, widgets.ChoiceGrid)) or _takes_mouse(type(view)):
                found.append(view)
                return
        if kind == "text":
            if view.isEditable():
                found.append(view)
            return
        for child in view.subviews():
            walk(child)

    walk(root, True)
    return found


def detach(view):
    parent = view.superview()
    if isinstance(parent, AppKit.NSStackView):
        parent.removeArrangedSubview_(view)
    view.removeFromSuperview()
