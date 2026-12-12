"""Native colour swatches with one saved value and wrapping keyboard navigation."""

import AppKit
import objc

from core import alpha as core_alpha
from core import colour_choices, custom_colours, effects
from core.i18n import tr
from macos_compat import native_dictionary
import theme
import widgets


class _ColourCell(widgets.Pressable):
    owner = None
    colour_value = None

    def drawRect_(self, _rect):
        selected = self.owner.selected(self.colour_value)
        chip = ((10, 30), (44, 28))
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(chip, 5, 5)
        stops = self.owner.stops(self.colour_value)
        colours = [AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*theme.rgb(value), 1) for value in stops]
        if len(colours) == 1:
            colours *= 2
        parsed = custom_colours.parse(self.owner.value) if self.colour_value is None else None
        AppKit.NSGradient.alloc().initWithColors_(colours).drawInBezierPath_angle_(
            path, -parsed["angle"] if parsed else 0)
        theme.colour("ink" if selected else "rule").setStroke()
        path.setLineWidth_(2 if selected else 1)
        path.stroke()
        if self.group_title:
            paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
            paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
            paragraph.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
            AppKit.NSString.stringWithString_(self.group_title).drawInRect_withAttributes_(
                ((0, 59), (64, 13)), native_dictionary({
                    AppKit.NSFontAttributeName: theme.font(theme.TYPE["small"], 500),
                    AppKit.NSForegroundColorAttributeName: theme.colour("ink_2"),
                    AppKit.NSParagraphStyleAttributeName: paragraph,
                }))
        if self.colour_value is None and not selected:
            theme.colour("ink").setStroke()
            mark = AppKit.NSBezierPath.bezierPath()
            mark.moveToPoint_((27, 49))
            mark.lineToPoint_((37, 49))
            mark.moveToPoint_((32, 44))
            mark.lineToPoint_((32, 54))
            mark.setLineWidth_(1.5)
            mark.stroke()
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
        AppKit.NSString.stringWithString_(self.title).drawInRect_withAttributes_(
            ((0, 0), (64, 29)), native_dictionary({
                AppKit.NSFontAttributeName: theme.font(theme.TYPE["small"], 600 if selected else 400),
                AppKit.NSForegroundColorAttributeName: theme.colour("ink"),
                AppKit.NSParagraphStyleAttributeName: paragraph,
            }))

    def acceptsFirstResponder(self):
        return bool(self.owner.enabled and (self.colour_value is None or self.owner.selected(self.colour_value)))

    def keyDown_(self, event):
        if event.keyCode() in (123, 124):
            if self.window() is not None:
                self.window().keyboard_navigation = True
            self.owner.move(-1 if event.keyCode() == 123 else 1)
        else:
            objc.super(_ColourCell, self).keyDown_(event)

    def becomeFirstResponder(self):
        self.scrollRectToVisible_(self.bounds())
        return objc.super(_ColourCell, self).becomeFirstResponder()


class _ColourStrip(AppKit.NSView):
    owner = None

    def layout(self):
        objc.super(_ColourStrip, self).layout()
        if self.owner is not None:
            self.owner.arrange(self.bounds().size.width)


class _ColourGrid(AppKit.NSView):
    """Every swatch at once in rows that wrap to the width offered. Its height follows the rows."""
    owner = None

    def isFlipped(self):
        return True

    def layout(self):
        objc.super(_ColourGrid, self).layout()
        if self.owner is not None:
            self.owner.arrange_grid(self.bounds().size.width)


class _CycleButton(widgets.Pressable):
    direction = 1

    def drawRect_(self, _rect):
        theme.colour("ink").setStroke()
        x, y = self.bounds().size.width / 2, self.bounds().size.height / 2
        path = AppKit.NSBezierPath.bezierPath()
        path.moveToPoint_((x - self.direction * 3, y - 5))
        path.lineToPoint_((x + self.direction * 3, y))
        path.lineToPoint_((x - self.direction * 3, y + 5))
        path.setLineWidth_(1.5)
        path.stroke()


class PaletteChoice:
    def __init__(self, groups, on_change=None, on_custom=None, inline=False):
        if groups and isinstance(groups[0][1], (list, tuple)) and groups[0][1] and isinstance(groups[0][1][0], (list, tuple)):
            self.choices = [(value, tr(str(title))) for _group, items in groups for value, title in items]
            group_titles = {items[0][0]: tr(str(group)) for group, items in groups if items}
        else:
            self.choices = list(groups)
            group_titles = {}
        self.group_titles = group_titles
        self.grid = None
        self.on_change, self.on_custom = on_change, on_custom
        self._value = None
        self.enabled = True
        self.view = _ColourStrip.alloc().init()
        self.view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.view.owner = self
        widgets.size(self.view, height=84)
        self.scroll = AppKit.NSScrollView.alloc().init()
        self.scroll.setDrawsBackground_(False)
        self.scroll.setHasVerticalScroller_(False)
        self.scroll.setHasHorizontalScroller_(False)
        self.scroll.setIdentifier_("colour-swatches")
        self.document = AppKit.NSView.alloc().initWithFrame_(((0, 0), (68 * len(self.choices), 84)))
        self.scroll.setDocumentView_(self.document)
        self.view.addSubview_(self.scroll)
        self.cells = {}
        for index, (value, title) in enumerate([*self.choices, (None, tr("Custom"))]):
            cell = widgets.pressable(lambda value=value: self.choose(value), cls=_ColourCell,
                                     role=AppKit.NSAccessibilityRadioButtonRole if value is not None
                                     else AppKit.NSAccessibilityButtonRole)
            cell.owner, cell.colour_value, cell.title = self, value, title
            cell.group_title = group_titles.get(value, "")
            accessible_title = core_alpha.titled(title) if value in core_alpha.PACKS else title
            cell.setToolTip_(accessible_title)
            cell.setAccessibilityLabel_(accessible_title)
            cell.ring_inset = 0
            cell.setFrame_(((index * 68, 0), (64, 84)))
            (self.view if value is None else self.document).addSubview_(cell)
            self.cells[value] = cell
        self.previous = widgets.pressable(lambda: self.move(-1), cls=_CycleButton)
        self.next = widgets.pressable(lambda: self.move(1), cls=_CycleButton)
        self.previous.direction = -1
        for button, title in ((self.previous, tr("Previous colour")), (self.next, tr("Next colour"))):
            button.setTranslatesAutoresizingMaskIntoConstraints_(True)
            button.setAccessibilityLabel_(title)
            button.setToolTip_(title)
            self.view.addSubview_(button)
        self.strip_view = self.view
        if inline:
            self.view = self.catalogue()

    def catalogue(self):
        """The grid of every swatch, built on first use; it shares this palette's value and handlers."""
        if getattr(self, "grid", None) is None:
            self.grid = _ColourGrid.alloc().init()
            self.grid.setTranslatesAutoresizingMaskIntoConstraints_(False)
            self.grid.owner = self
            self.grid_cells = {}
            self.grid_height = self.grid.heightAnchor().constraintEqualToConstant_(84)
            self.grid_height.setActive_(True)
            group_titles = {value: title for value, title in self.group_titles.items()}
            for value, title in self.choices:
                cell = widgets.pressable(lambda value=value: self.choose(value), cls=_ColourCell,
                                         role=AppKit.NSAccessibilityRadioButtonRole)
                cell.owner, cell.colour_value, cell.title = self, value, title
                cell.group_title = ""
                accessible_title = core_alpha.titled(title) if value in core_alpha.PACKS else title
                cell.setToolTip_(accessible_title)
                cell.setAccessibilityLabel_(accessible_title)
                cell.setAccessibilityValue_(int(self.selected(value)))
                cell.ring_inset = 0
                self.grid.addSubview_(cell)
                self.grid_cells[value] = cell
            # Each family is one row of its own under one complete caption, never a caption over a
            # single swatch in the middle of a wrapped row.
            self.grid_headings = {}
            for value, title in group_titles.items():
                heading = widgets.Label(title, theme.TYPE["small"], 600, ink="ink_2")
                heading.view.setTranslatesAutoresizingMaskIntoConstraints_(True)
                self.grid.addSubview_(heading.view)
                self.grid_headings[value] = heading.view
        return self.grid

    def arrange_grid(self, width):
        columns = max(1, int(width // 68))
        y, column = 0, 0
        for value, _title in self.choices:
            heading = self.grid_headings.get(value)
            if heading is not None:
                if column:
                    y, column = y + 84, 0
                if y:
                    y += 12
                heading.setFrame_(((0, y), (width, 18)))
                y += 10
            self.grid_cells[value].setFrame_(((column * 68, y), (64, 84)))
            column += 1
            if column == columns:
                y, column = y + 84, 0
        if column:
            y += 84
        if self.grid_height.constant() != y:
            self.grid_height.setConstant_(y)

    def selected(self, value):
        return custom_colours.valid(self._value) if value is None else value == self._value

    def stops(self, value):
        if value is None:
            return custom_colours.palette(self._value) or (theme.T["well"],)
        return theme.PALETTES[value] if value in theme.PALETTES else effects.pack(value)[1]

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        for key, cell in (*self.cells.items(), *(self.grid_cells.items() if self.grid is not None else ())):
            cell.setAccessibilityValue_(int(self.selected(key)))
            cell.setNeedsDisplay_(True)
        self.reveal()

    def reveal(self):
        cell = self.cells.get(self._value)
        if cell is not None:
            cell.scrollRectToVisible_(cell.bounds())

    def arrange(self, width):
        overflow = width < self.document.frame().size.width + 68
        side = 34 if overflow else 0
        self.previous.setHidden_(not overflow)
        self.next.setHidden_(not overflow)
        self.previous.setFrame_(((0, 32), (30, 34)))
        self.next.setFrame_(((max(0, width - 98), 32), (30, 34)))
        self.cells[None].setFrame_(((max(0, width - 64), 0), (64, 84)))
        self.scroll.setFrame_(((side, 0), (max(1, width - 68 - side * 2), 84)))
        self.reveal()

    def choose(self, value):
        if not self.enabled:
            return
        if value is None:
            if self.on_custom is not None:
                self.on_custom()
            return
        self.value = value
        if self.on_change is not None:
            self.on_change(value)

    def move(self, direction):
        if not self.enabled:
            return
        value = colour_choices.step(dict(self.choices), self.value, direction)
        if value is not None:
            self.choose(value)
            if self.grid is not None and self.grid.window() is not None and not self.grid.isHiddenOrHasHiddenAncestor():
                self.grid.window().makeFirstResponder_(self.grid_cells[value])
            elif self.view.window() is not None:
                self.view.window().makeFirstResponder_(self.cells[value])

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.view.setAlphaValue_(1 if enabled else .45)
        if self.grid is not None:
            self.grid.setAlphaValue_(1 if enabled else .45)
        for cell in (*self.cells.values(), *(self.grid_cells.values() if self.grid is not None else ())):
            cell.enabled = enabled
        self.previous.enabled = enabled
        self.next.enabled = enabled
