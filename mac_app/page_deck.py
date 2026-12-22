"""The settings pages, kept loaded in one window without the hidden ones costing it any layout.

Every built page stays in the window, so showing it again does not rebuild its constraints. Only the
shown page follows the window. A page that stops being shown keeps the size it had and is put away
once the window is idle, into its own lens beside the zoomed content, where neither a live resize nor
a zoom step reaches it. It takes the current size and zoom while the window is idle, or when shown."""

from __future__ import annotations

import AppKit

import closed_rows
import tokens
import widgets

# Entering the window solves a page's constraints, about 0.1 ms a view: 120 ms for Crossing whole.
# Smaller pieces make shorter slices, 10 ms at 60, but each one re-solves the rows around it: at 60
# all pages take half as much work again as they do whole, at 120 a little less for 15 ms slices.
PIECE_VIEWS = 60


def _pieces(root):
    """Rows of at most PIECE_VIEWS views, with the stacks and panels around them left standing.
    The outermost stack comes first. Put back the other way round, each of its rows moved all the
    rows already below it, and AppKit's solver now and then took twice as long over the last one:
    1,000 million instructions, 48 ms, for a support card of 17 views."""
    stacks = []

    def visit(view):
        """The view count of `view`; rows small enough to travel whole are left to its parent."""
        rows = []
        stacks.append(rows)
        sizes = [(child, visit(child)) for child in view.subviews()]
        total = 1 + sum(size for _child, size in sizes)
        if total > PIECE_VIEWS and isinstance(view, AppKit.NSStackView):
            arranged = set(view.arrangedSubviews())
            rows.extend((child, view) for child, size in sizes
                        if 3 < size <= PIECE_VIEWS and child in arranged)
        return total

    visit(root)
    return [closed_rows.Piece(row, stack) for rows in stacks for row, stack in rows]


class ArrivingPage:
    """Answers a click on a page that is still being built: its title, where the page will have it,
    over the page being left. Without it the old page stood there unanswered for up to 0.6 s."""

    def __init__(self, host):
        self.view = widgets.box("ground")
        self.view.setHidden_(True)
        self.title = widgets.Label("", tokens.TYPE["page_title"], 700, tracking=-0.01)
        self.view.addSubview_(self.title.view)
        self.leading = self.title.view.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor())
        self.top = self.title.view.topAnchor().constraintEqualToAnchor_(self.view.topAnchor())
        host.superview().addSubview_(self.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.leading, self.top, *(
                getattr(self.view, edge)().constraintEqualToAnchor_(getattr(host, edge)())
                for edge in ("leadingAnchor", "trailingAnchor", "topAnchor", "bottomAnchor"))])

    def show(self, title, leading, top):
        self.title.set(title)
        self.leading.setConstant_(leading)
        self.top.setConstant_(top)
        self.view.setHidden_(False)

    def clear(self):
        self.view.setHidden_(True)


class _Slot:
    def __init__(self, page, lens, host):
        self.page, self.lens = page, lens
        self.follow = page.widthAnchor().constraintEqualToAnchor_(host.widthAnchor())
        size = host.bounds().size
        self.width = page.widthAnchor().constraintEqualToConstant_(size.width)
        self.height = page.heightAnchor().constraintEqualToConstant_(size.height)
        self.held = (self.width, self.height)
        self.corner = (page.leadingAnchor().constraintEqualToAnchor_(lens.leadingAnchor()),
                       page.topAnchor().constraintEqualToAnchor_(lens.topAnchor()))


class PageDeck:
    def __init__(self, content, host):
        self.content, self.host = content, host
        self._slots = {}
        self._entering = {}

    def mounted(self, key):
        return key in self._slots

    def mount(self, key, page):
        """Puts a page in the window at once, hidden and out of the way."""
        if key in self._entering:
            self.finish_entering()
        elif key not in self._slots:
            for _ in closed_rows.take_out_steps(page.documentView()):
                pass
            self._add(key, page)

    def enter(self, key, page):
        """The same a few rows at a time, for an idle window. Returns whether there is more to do;
        until there is not, some of the page's rows are out of its view tree."""
        if key in self._slots and key not in self._entering:
            return False
        work = self._entering.get(key)
        if work is None:
            work = self._entering[key] = self._enter_steps(key, page)
        if next(work, None) is None:
            del self._entering[key]
            return False
        return True

    def finish_entering(self):
        """Makes every page whole, for a caller that walks their views."""
        while self._entering:
            key, work = self._entering.popitem()
            for _ in work:
                pass

    def _add(self, key, page):
        page.setHidden_(True)
        slot = self._slots[key] = _Slot(page, self.content.parking_lens(), self.host)
        AppKit.NSLayoutConstraint.activateConstraints_(slot.held)
        self._put_away(slot)

    def _enter_steps(self, key, page):
        document = page.documentView()
        for _ in closed_rows.take_out_steps(document):
            yield True
        pieces = _pieces(document)
        yield True
        for piece in pieces:
            piece.take_out()
            yield True
        self._add(key, page)
        page.layoutSubtreeIfNeeded()
        yield True
        waiting = []
        for piece in pieces:
            piece.put_back()
            waiting = closed_rows.activate_joins([*waiting, *piece.joins])
            page.layoutSubtreeIfNeeded()
            yield True

    def show(self, key, page):
        self.mount(key, page)
        slot = self._slots[key]
        if page.superview() != self.host:
            if slot.lens.zoom != self.content.zoom_level():
                # Sizes are rounded to whole pixels at one zoom. Let its own lens tell the page that
                # it has another; moving between the two does not.
                slot.lens.set_zoom(self.content.zoom_level())
            # Moved as a plain subview: addArrangedSubview_ takes a view out of its old superview
            # before adding it, so the page would leave the window and every one of its constraints
            # would be solved again (ten times the work).
            self.host.addSubview_(page)
        if not slot.follow.isActive():
            slot.follow.setActive_(True)
            AppKit.NSLayoutConstraint.deactivateConstraints_(slot.held)
        page.setHidden_(False)
        if page not in self.host.arrangedSubviews():
            self.host.addArrangedSubview_(page)

    def hide(self, key):
        """Lets go of the window's width, where it stands; put_away moves it off later."""
        slot = self._slots[key]
        self.host.removeArrangedSubview_(slot.page)
        slot.page.setHidden_(True)
        if slot.follow.isActive():
            size = slot.page.frame().size
            slot.follow.setActive_(False)
            slot.width.setConstant_(size.width)
            slot.height.setConstant_(size.height)
            AppKit.NSLayoutConstraint.activateConstraints_(slot.held)

    def _put_away(self, slot):
        slot.lens.set_zoom(self.content.zoom_level())
        slot.lens.addSubview_(slot.page)
        AppKit.NSLayoutConstraint.activateConstraints_(slot.corner)

    def left_behind(self):
        """Hidden pages still standing in the host, where a zoom step would reach them."""
        return [key for key, slot in self._slots.items()
                if slot.page.superview() == self.host and not slot.follow.isActive()]

    def put_away(self, key):
        self._put_away(self._slots[key])

    def clear_host(self):
        for key in self.left_behind():
            self.put_away(key)

    def stale(self):
        """Hidden pages whose next visit would first lay them out for a new width or zoom."""
        width, zoom = self.host.bounds().size.width, self.content.zoom_level()
        return [key for key, slot in self._slots.items() if not slot.follow.isActive()
                and (slot.width.constant() != width
                     or slot.page.superview() != self.host and slot.lens.zoom != zoom)]

    def catch_up(self, key):
        slot = self._slots[key]
        slot.lens.set_zoom(self.content.zoom_level())
        slot.width.setConstant_(self.host.bounds().size.width)
