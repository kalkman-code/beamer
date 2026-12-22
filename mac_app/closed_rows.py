"""Rows of a page that nobody has opened yet, kept out of the window until somebody does.

More than half the views on the heavy Settings pages sit in closed details and second decks. Hidden
in a stack they still cost the window everything but the drawing: their constraints are solved with
the page's, every zoom step and font change walks them, and they take as much memory as shown ones.

A row marked with `keep_out` leaves its stack while it is hidden, on the page's way into the window.
Its owner keeps and updates it as before. `motion` puts it back where it was when it is first shown,
after which it stays. Code that walks a page's views either asks `subviews` for them too, or calls
`bring_back_all` first."""

from __future__ import annotations

import weakref

import AppKit
import objc

_OUT = "beamer.closed_row.out"
_HELD = "beamer.closed_row.held"
# A smaller row is cheaper to leave in than to look after.
LEAST_VIEWS = 12

# Weak references to every marked row: there are a few dozen, in pages of a thousand views.
_marked = []
_prune_at = 256


class Piece:
    """One row of a stack, out of its page, with what is needed to put it back exactly."""

    def __init__(self, view, stack):
        self.view, self.stack = view, objc.WeakRef(stack)
        # Rows already out belong in the order too, or two neighbours could come back swapped.
        held = next((piece for piece in _held(stack) if view in piece.rows), None)
        self.rows = held.rows if held else list(stack.arrangedSubviews())
        self.views = held.views if held else list(stack.subviews())
        self.spacing = stack.customSpacingAfterView_(view)
        self.joins = []

    def take_out(self):
        """Keeps the constraints that joined this row to the rest of the page. An ancestor holds
        them, and AppKit drops them with the row; the stack makes its own again."""
        stack = holder = self.stack()
        while holder is not None:
            self.joins.extend(
                join for join in holder.constraints()
                if join.isActive() and not (join.identifier() or "").startswith("NSStackView")
                and any(isinstance(item, AppKit.NSView) and item.isDescendantOf_(self.view)
                        for item in (join.firstItem(), join.secondItem())))
            holder = holder.superview()
        stack.removeArrangedSubview_(self.view)
        self.view.removeFromSuperview()

    def put_back(self):
        stack = self.stack()

        def before(order):
            """The views ahead of this one that are in the stack now."""
            inside = set(stack.subviews())
            return [view for view in order[:order.index(self.view)] if view in inside]

        under = before(self.views)
        stack.addSubview_positioned_relativeTo_(
            self.view, AppKit.NSWindowAbove if under else AppKit.NSWindowBelow, under[-1] if under else None)
        arranged = list(stack.arrangedSubviews())
        ahead = [view for view in before(self.rows) if view in arranged]
        stack.insertArrangedSubview_atIndex_(self.view, arranged.index(ahead[-1]) + 1 if ahead else 0)
        if self.spacing != AppKit.NSStackViewSpacingUseDefault:
            stack.setCustomSpacing_afterView_(self.spacing, self.view)


def activate_joins(joins):
    """Activates the joins whose two ends are in one view tree again, and returns the others."""
    def top(view):
        while view.superview() is not None:
            view = view.superview()
        return view

    waiting = []
    for join in joins:
        ends = [item for item in (join.firstItem(), join.secondItem()) if isinstance(item, AppKit.NSView)]
        if len(ends) == 2 and top(ends[0]) != top(ends[1]):
            waiting.append(join)
        else:
            join.setActive_(True)
    return waiting


def keep_out(view):
    """Marks a row that opens hidden and is shown only through `motion`. Returns it."""
    global _prune_at
    if len(_marked) >= _prune_at:
        # The Computers rows are rebuilt, details and all, for as long as the window lives.
        _marked[:] = [row for row in _marked if row() is not None]
        _prune_at = max(256, 2 * len(_marked))
    _marked.append(objc.WeakRef(view))
    return view


def _large(view):
    pending, seen = [view], 0
    while pending and seen < LEAST_VIEWS:
        pending.extend(pending.pop().subviews())
        seen += 1
    return seen >= LEAST_VIEWS


def _held(stack):
    return objc.getAssociatedObject(stack, _HELD) or ()


def is_out(view):
    return objc.getAssociatedObject(view, _OUT) is not None


def subviews(view):
    """`view.subviews()` and the rows that are out of it."""
    held = _held(view) if isinstance(view, AppKit.NSStackView) else ()
    return [*view.subviews(), *(piece.view for piece in held)]


def take_out_steps(root):
    """Takes every closed marked row below `root` out of its stack, one a step. `root` must not be
    in a window: leaving one has every constraint of the row solved away again."""
    for row in list(_marked):
        view = row()
        if view is None or not view.isHidden() or not view.isDescendantOf_(root):
            continue
        stack = view.superview()
        if not isinstance(stack, AppKit.NSStackView) or view not in stack.arrangedSubviews() or not _large(view):
            continue
        piece = Piece(view, stack)
        piece.take_out()
        # The stack keeps its row alive, as it did when the row was in it. The row knows its piece
        # weakly, so nothing here outlives the page.
        objc.setAssociatedObject(stack, _HELD, [*_held(stack), piece])
        objc.setAssociatedObject(view, _OUT, weakref.ref(piece))
        yield


def bring_back(view):
    """Puts a row back, still hidden. Nothing to do for one that is in its page."""
    found = objc.getAssociatedObject(view, _OUT)
    if found is None:
        return
    piece = found()
    objc.setAssociatedObject(view, _OUT, None)
    stack = piece.stack() if piece is not None else None
    if stack is None:
        return
    held = [other for other in _held(stack) if other is not piece]
    objc.setAssociatedObject(stack, _HELD, held or None)
    piece.put_back()
    waiting = activate_joins(piece.joins)
    # A join to another row that is still out goes back with that one.
    for join in waiting:
        for item in (join.firstItem(), join.secondItem()):
            while item.superview() is not None:
                item = item.superview()
            other = objc.getAssociatedObject(item, _OUT)
            if other is not None and other() is not None:
                other().joins.append(join)
    import theme

    # The palette may have changed while nothing could tell it.
    theme.repaint(view, seen={-1})
    window = view.window()
    returned = getattr(window.delegate(), "row_returned", None) if window is not None else None
    if returned is not None:
        returned()


def bring_back_around(view):
    """Puts back every row that holds `view`."""
    while view is not None:
        bring_back(view)
        view = view.superview()


def bring_back_steps(root):
    """Puts back every row out of `root`, one a step."""
    pending = [root]
    while pending:
        view = pending.pop()
        if isinstance(view, AppKit.NSStackView):
            for piece in list(_held(view)):
                bring_back(piece.view)
                yield
        pending.extend(view.subviews())


def bring_back_all(root):
    for _ in bring_back_steps(root):
        pass
