"""Ten swatches at a time, on the animation gallery's responsive grid."""

import AppKit
import objc

from core import colour_catalogue, colour_choices
from core.i18n import tr
from design_page_model import sheet_geometry
from design_studio import TargetChoice
from macos_compat import native_dictionary
import theme
import widgets


class _Swatch(widgets.Pressable):
    def drawRect_(self, _rect):
        selected = self.owner.value == self.choice
        width, height = self.bounds().size
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            ((10, height - 66), (max(1, width - 20), 56)), 5, 5)
        colours = [AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*theme.rgb(value), 1)
                   for value in colour_catalogue.palette(self.choice)]
        if len(colours) == 1:
            colours *= 2
        AppKit.NSGradient.alloc().initWithColors_(colours).drawInBezierPath_angle_(path, 0)
        theme.colour("ink" if selected else "rule").setStroke()
        path.setLineWidth_(2 if selected else 1)
        path.stroke()
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(AppKit.NSTextAlignmentCenter)
        AppKit.NSString.stringWithString_(self.title).drawInRect_withAttributes_(
            ((6, 4), (max(1, width - 12), height - 74)), native_dictionary({
                AppKit.NSFontAttributeName: theme.font(theme.TYPE["small"], 600 if selected else 400),
                AppKit.NSForegroundColorAttributeName: theme.colour("ink"),
                AppKit.NSParagraphStyleAttributeName: paragraph,
            }))

    def acceptsFirstResponder(self):
        return self.enabled and self.choice == self.owner.focus_value()

    def keyDown_(self, event):
        if self.enabled and event.keyCode() in (123, 124, 125, 126):
            if self.window() is not None:
                self.window().keyboard_navigation = True
            delta = -1 if event.keyCode() in (123, 126) else 1
            if event.keyCode() in (125, 126):
                delta *= self.owner.columns
            self.owner.move(delta)
        else:
            objc.super(_Swatch, self).keyDown_(event)


class _Grid(AppKit.NSView):
    def isFlipped(self):
        return True

    def layout(self):
        objc.super(_Grid, self).layout()
        self.owner.arrange(self.bounds().size.width)


class ColourPacks:
    def __init__(self, on_change):
        for _ in self._build(on_change):
            pass

    @classmethod
    def prepare(cls, on_change):
        packs = cls.__new__(cls)
        yield from packs._build(on_change)
        return packs

    def _build(self, on_change):
        self.on_change = on_change
        self.enabled = True
        self._value = "signal"
        self._arrangement = None
        self.packs = colour_catalogue.packs()
        self.choices = [(value, tr(name)) for _key, _title, entries in self.packs for value, name in entries]
        self.view = widgets.stack(spacing=8)
        self.pack = TargetChoice([(key, tr(title)) for key, title, _entries in self.packs],
                                 on_change=self._pack_changed)
        self.pack.view.setAccessibilityLabel_(tr("Colour pack"))
        widgets.add(self.view, self.pack.view)
        self.grid = _Grid.alloc().init()
        self.grid.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.grid.owner = self
        self.height = self.grid.heightAnchor().constraintEqualToConstant_(112)
        self.height.setActive_(True)
        self.grid_cells = {}
        self._mounted_values = ()
        for value, title in self.choices:
            cell = widgets.pressable(lambda value=value: self.choose(value), cls=_Swatch,
                                     role=AppKit.NSAccessibilityRadioButtonRole)
            cell.owner, cell.choice, cell.title = self, value, title
            cell.setTranslatesAutoresizingMaskIntoConstraints_(True)
            cell.setAccessibilityLabel_(title)
            cell.setToolTip_(title)
            cell.setHidden_(True)
            self.grid_cells[value] = cell
            self._paint_swatch(value)
            yield
        widgets.add(self.view, self.grid)
        yield
        self.current = widgets.note()
        widgets.add(self.view, self.current.view)
        self.value = self._value

    def catalogue(self):
        return self.view

    def visible_values(self):
        return tuple(value for key, _title, entries in self.packs if key == self.pack.value
                     for value, _name in entries)

    def holds(self, value):
        """Whether any pack offers `value`, so going back to it returns to the packs."""
        return any(value == entry for _key, _title, entries in self.packs for entry, _name in entries)

    def _pack_changed(self, _key):
        self.arrange(self.grid.bounds().size.width)

    def arrange(self, width):
        arrangement = (width, self.pack.value)
        if width <= 0 or arrangement == self._arrangement:
            return
        self._arrangement = arrangement
        values = self.visible_values()
        if values != self._mounted_values:
            # Hidden swatches stay indexed for selection, without joining the window's view tree.
            for value in self._mounted_values:
                cell = self.grid_cells[value]
                cell.setHidden_(True)
                cell.removeFromSuperview()
            for value in values:
                cell = self.grid_cells[value]
                self.grid.addSubview_(cell)
                cell.setHidden_(False)
            self._mounted_values = values
        geometry = sheet_geometry(width, len(values), balanced=True)
        self.columns = sum(y == 0 for _x, y, _w, _h in geometry) or 1
        for value, frame in zip(values, geometry):
            self.grid_cells[value].setFrame_(((frame[0], frame[1]), (frame[2], frame[3])))
        height = max((y + h for _x, y, _w, h in geometry), default=0)
        if self.height.constant() != height:
            self.height.setConstant_(height)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        previous = self._value
        self._value = colour_catalogue.migrate(value)
        for key, _title, entries in self.packs:
            if any(choice == self._value for choice, _name in entries):
                self.pack.value = key
                break
        if self._value != previous:
            for choice in (previous, self._value):
                if choice in self.grid_cells:
                    self._paint_swatch(choice)
        name = dict(self.choices).get(self._value, tr("Custom colour"))
        self.current.set(tr("Selected colour: {name}").format(name=name))
        self.arrange(self.grid.bounds().size.width)

    def _paint_swatch(self, choice):
        cell = self.grid_cells[choice]
        selected = choice == self._value
        cell.setAccessibilityValue_(int(selected))
        widgets.paint(cell, "well", "ink" if selected else "rule", theme.RADIUS["field"])
        cell.setNeedsDisplay_(True)

    def focus_value(self):
        values = self.visible_values()
        if not values:
            return None
        return self.value if self.value in values else values[0]

    def choose(self, value):
        if self.enabled:
            self.value = value
            self.on_change(value)

    def move(self, direction):
        value = colour_choices.step(self.visible_values(), self.focus_value(), direction)
        self.choose(value)
        if self.grid.window() is not None:
            self.grid.window().makeFirstResponder_(self.grid_cells[value])

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.view.setAlphaValue_(1 if enabled else .45)
        self.pack.enabled = enabled
        if self.pack.popup is not None:
            self.pack.popup.setEnabled_(enabled)
        for _key, cell, _words in self.pack.cells:
            cell.enabled = enabled
        for cell in self.grid_cells.values():
            cell.enabled = enabled
