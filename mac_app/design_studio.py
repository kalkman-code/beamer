"""A flat animation gallery, exact variant adjustments and three moment buttons."""

import math
import AppKit
import objc
import macos_compat
import theme
import widgets
from core.i18n import tr
from core import effect_gallery
from design_page_model import DesignSelection, TRIGGERS, sheet_geometry, style_entries


class _TargetChoiceView(widgets._ResponsiveView):
    def isFlipped(self):
        return True


class TargetChoice:
    def __init__(self, choices, on_change, single_row=False):
        self.on_change = on_change
        self.single_row = single_row
        self.enabled = True
        self._value = "default"
        self.choices = []
        self.cells = []
        self.view = widgets._autolayout(_TargetChoiceView.alloc().init())
        self.view.owner = self
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityRadioGroupRole)
        self.view.setAccessibilityLabel_(tr("Design applies to"))
        self.height = self.view.heightAnchor().constraintEqualToConstant_(30)
        self.height.setActive_(True)
        self.popup = None
        if single_row:
            self.popup = widgets.choice_state()
            self.popup.setTranslatesAutoresizingMaskIntoConstraints_(True)
            self.popup.setFont_(theme.font(theme.TYPE["small"]))
            self.popup.setAccessibilityLabel_(tr("Design applies to"))
            self.popup_target = widgets._Target.alloc().initWithCallback_(
                lambda sender: self.choose(self.keys[sender.indexOfSelectedItem()]))
            self.popup.setTarget_(self.popup_target)
            self.popup.setAction_("fire:")
            self.view.addSubview_(self.popup)
        self.set_choices(choices)

    def set_choices(self, choices):
        choices = list(choices)
        if choices == self.choices:
            return
        for _, cell, _ in self.cells:
            cell.removeFromSuperview()
        self.choices, self.cells = choices, []
        self.keys = [key for key, _ in choices]
        if self.popup is not None:
            self.popup.removeAllItems()
            for _key, title in choices:
                self.popup.addItemWithTitle_(title)
        self.radio_cells = {}
        for key, title in choices:
            cell = widgets.pressable(lambda key=key: self.choose(key), "well", "rule",
                                     role=AppKit.NSAccessibilityRadioButtonRole, cls=_ScopeCell)
            cell.owner, cell.choice = self, key
            cell.setTranslatesAutoresizingMaskIntoConstraints_(True)
            cell.setAccessibilityLabel_(title)
            cell.setToolTip_(title)
            words = widgets.Label(title, theme.TYPE["small"], wrap=True,
                                  align=AppKit.NSTextAlignmentCenter)
            cell.addSubview_(words.view)
            widgets.pin(words.view, cell, (7, 12, 7, 12))
            self.view.addSubview_(cell)
            self.cells.append((key, cell, words))
            self.radio_cells[key] = cell
        self.value = self._value if self._value in self.keys else (self.keys[0] if self.keys else None)
        self.arrange(self.view.bounds().size.width or 640)

    def arrange(self, width):
        if width <= 0:
            return
        if not self.single_row:
            self._arrange_wrapped(width)
            return
        measured = []
        for (key, cell, words), (_, title) in zip(self.cells, self.choices):
            # Measure the selected weight too, so choosing a scope cannot move its neighbours.
            text = widgets.attributed(title, theme.TYPE["small"], 600)
            measured.append(math.ceil(text.size().width) + 28)
        overflow = sum(measured) + 8 * max(0, len(measured) - 1) > width
        self.popup.setHidden_(not overflow)
        self.popup.setFrame_(((0, 0), (width, 30)))
        left = 0
        for (_key, cell, words), cell_width in zip(self.cells, measured):
            cell.setHidden_(overflow)
            words.view.setPreferredMaxLayoutWidth_(max(1, cell_width - 24))
            cell.setFrame_(((left if not overflow else 0, 0), (min(width, cell_width), 30)))
            left += cell_width + 8
        self.columns = len(self.keys)
        self.rows = [list(self.keys)]

    def _arrange_wrapped(self, width):
        rows, row, used = [], [], 0
        for (_key, cell, words), (_, title) in zip(self.cells, self.choices):
            text = widgets.attributed(title, theme.TYPE["small"], 600, wrap=True)
            cell_width = min(width, 240, math.ceil(text.size().width) + 28)
            if row and used + 8 + cell_width > width:
                rows.append(row)
                row, used = [], 0
            available = max(1, cell_width - 28)
            words.view.setPreferredMaxLayoutWidth_(available)
            measured = text.boundingRectWithSize_options_(
                (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
            row.append((cell, cell_width, max(30, math.ceil(measured.size.height) + 18)))
            used += (8 if used else 0) + cell_width
        if row:
            rows.append(row)
        if (len(rows) > 1 and len(rows[-1]) == 1 and len(rows[-2]) > 2
                and rows[-2][-1][1] + 8 + rows[-1][0][1] <= width):
            rows[-1].insert(0, rows[-2].pop())
        while len(rows) > 1 and len(rows[-1]) + 1 < len(rows[-2]):
            candidate = rows[-2][-1]
            used = sum(item[1] for item in rows[-1]) + 8 * len(rows[-1])
            if used + 8 + candidate[1] > width:
                break
            rows[-2].pop()
            rows[-1].insert(0, candidate)
        self.columns = max((len(row) for row in rows), default=1)
        self.rows = [[cell.choice for cell, _, _ in row] for row in rows]
        top = 0
        for row in rows:
            height = max(item[2] for item in row)
            left = 0
            for cell, cell_width, _ in row:
                cell.setFrame_(((left, top), (cell_width, height)))
                left += cell_width + 8
            top += height + 8
        height = max(0, top - 8)
        if self.height.constant() != height:
            self.height.setConstant_(height)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        if self.popup is not None and value in self.keys:
            self.popup.selectItemAtIndex_(self.keys.index(value))
            self.popup.setToolTip_(dict(self.choices)[value])
        for key, cell, words in self.cells:
            chosen = key == value
            widgets.paint(cell, "ink" if chosen else "well", "ink" if chosen else "rule",
                          theme.RADIUS["field"])
            words.set(ink="ground" if chosen else "ink_2", weight=600 if chosen else 400)
            cell.setAccessibilityValue_(int(chosen))

    def choose(self, value):
        if self.enabled and value in self.keys and value != self.value:
            self.value = value
            if self.on_change is not None:
                self.on_change(value)

    def vertical_choice(self, value, delta):
        if self.single_row:
            return self.keys[(self.keys.index(value) + delta) % len(self.keys)]
        row = next(i for i, keys in enumerate(self.rows) if value in keys)
        candidates = self.rows[(row + delta) % len(self.rows)]
        centre = AppKit.NSMidX(self.radio_cells[value].frame())
        return min(candidates, key=lambda key: abs(AppKit.NSMidX(self.radio_cells[key].frame()) - centre))


@macos_compat.native_flipped
class _Sheet(AppKit.NSView):
    owner = None

    def isFlipped(self):
        return True

    def layout(self):
        if self.owner is not None:
            self.owner.arrange(self.bounds().size.width)
        objc.super(_Sheet, self).layout()


class _RadioCell(widgets.Pressable):
    def acceptsFirstResponder(self):
        if not self.enabled or not self.owner.keys:
            return False
        selected = self.owner.value if self.owner.value in self.owner.keys else self.owner.keys[0]
        return self.choice == selected

    def keyDown_(self, event):
        if not self.enabled:
            return
        code = event.keyCode()
        if code in (123, 124, 125, 126):
            if not self.owner.keys or self.choice not in self.owner.keys:
                return
            delta = -1 if code in (123, 126) else 1
            vertical = code in (125, 126)
            if vertical and hasattr(self.owner, "vertical_choice"):
                value = self.owner.vertical_choice(self.choice, delta)
            elif not vertical and hasattr(self.owner, "horizontal_choice"):
                value = self.owner.horizontal_choice(self.choice, delta)
            else:
                keys = self.owner.keys
                step = delta * (self.owner.columns if vertical else 1)
                value = keys[(keys.index(self.choice) + step) % len(keys)]
            window = self.window()
            if window is not None:
                window.keyboard_navigation = True
            self.owner.choose(value)
            if window is not None:
                window.makeFirstResponder_(self.owner.radio_cells[value])
        else:
            objc.super(_RadioCell, self).keyDown_(event)


class _ScopeCell(_RadioCell):
    def keyDown_(self, event):
        if self.enabled and event.keyCode() in (125, 126):
            if not self.owner.keys or self.choice not in self.owner.keys:
                return
            value = self.owner.vertical_choice(self.choice, 1 if event.keyCode() == 125 else -1)
            window = self.window()
            if window is not None:
                window.keyboard_navigation = True
            self.owner.choose(value)
            if window is not None:
                window.makeFirstResponder_(self.owner.radio_cells[value])
        else:
            objc.super(_ScopeCell, self).keyDown_(event)


_GALLERY_CAPTION_INSET = 12
_GALLERY_THUMBNAIL = 32
_GALLERY_STAR_INSET = 4
_GALLERY_LEADING = _GALLERY_THUMBNAIL + _GALLERY_CAPTION_INSET
_GALLERY_STAR_WIDTH = 30
_GALLERY_STAR_OFFSET = _GALLERY_STAR_WIDTH + _GALLERY_STAR_INSET
# NSTextField extends 2 pt beyond its alignment rect. Keep the whole frame
# clear of the favourite button even when a column lands between pixels.
_GALLERY_TRAILING = _GALLERY_STAR_OFFSET + 4


class StyleSheet:
    def __init__(self, groups, on_change, preview_factory, on_favourites_change=None):
        for _ in self._build(groups, on_change, preview_factory, on_favourites_change):
            pass

    @classmethod
    def prepare(cls, groups, on_change, preview_factory, on_favourites_change=None):
        sheet = cls.__new__(cls)
        yield from sheet._build(groups, on_change, preview_factory, on_favourites_change)
        return sheet

    def _build(self, groups, on_change, preview_factory, on_favourites_change):
        self.sections = effect_gallery.sections(groups)
        self.groups = [family for _section, families in self.sections for family in families]
        self.entries = list(style_entries(self.groups))
        yield
        self.on_change = on_change
        self.on_favourites_change = on_favourites_change
        self.favourites = set()
        self._value = None
        self.preview_value = None
        self._arrangement = None
        self.enabled = True
        self.expanded = True
        self.view = widgets.stack(spacing=8)
        self.view.setIdentifier_("design-contact-sheet")
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityRadioGroupRole)
        self.view.setAccessibilityLabel_(tr("Animation styles"))
        self.keys = []
        self.columns = 1
        self.radio_cells = {}
        self.caption_heights = {}
        self.filter = widgets.Segmented([("all", tr("All animations")), ("favourites", tr("Favourites"))],
                                        on_change=self._filter_changed)
        self.filter.value = "all"
        self.filter.view.setAccessibilityLabel_(tr("Show animations"))
        filter_height = self.filter.view.heightAnchor().constraintEqualToConstant_(32)
        filter_height.setPriority_(AppKit.NSLayoutPriorityDefaultHigh - 1)
        filter_height.setActive_(True)
        widgets.add(self.view, self.filter.view)
        # Keep the standalone filter bar at its preferred width when the sheet has room;
        # leaving it at priority 255 allowed Auto Layout to crush it to its 19 pt minimum
        # during cross-page resizes, wrapping "All animations" into a 4 pt column.
        self.filter.preference.setPriority_(AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
        yield
        self.grid = _Sheet.alloc().init()
        self.grid.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.grid.owner = self
        self.height = self.grid.heightAnchor().constraintEqualToConstant_(112)
        self.height.setActive_(True)
        widgets.add(self.view, self.grid)
        self.empty = widgets.note(tr("No favourites yet. Tick an animation in All animations."))
        widgets.add(self.view, self.empty.view)
        self.group_headings = []
        self.section_headings = {}
        for section, _families in self.sections:
            heading = widgets.Label(tr(section), theme.TYPE["small"], 600, wrap=True)
            heading.view.setAccessibilityElement_(True)
            heading.view.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
            heading.view.setAccessibilityLabel_(tr(section))
            self.grid.addSubview_(heading.view)
            self.group_headings.append(heading.view)
            self.section_headings[section] = heading.view
            yield
        self.cells = {}
        self.favourite_cells = {}
        self.previews = {}
        for title, entries in self.groups:
            key = entries[0][0]
            cell = widgets.pressable(lambda entries=entries: self.choose(
                effect_gallery.representative(entries, self.value)), "well", "rule",
                role=AppKit.NSAccessibilityRadioButtonRole, cls=_GalleryCell)
            cell.owner, cell.choice = self, effect_gallery.representative(entries)
            cell.setTranslatesAutoresizingMaskIntoConstraints_(True)
            cell.setAccessibilityLabel_(tr("Choose {name}").format(name=title))
            picture = preview_factory(lambda entries=entries: effect_gallery.representative(entries, self.value))
            picture.setAccessibilityElement_(False)
            for constraint in list(picture.constraints()):
                if constraint.firstAttribute() in (AppKit.NSLayoutAttributeWidth, AppKit.NSLayoutAttributeHeight):
                    constraint.setActive_(False)
            words = widgets.Label(title, theme.TYPE["small"], wrap=True)
            cell.addSubview_(picture)
            cell.addSubview_(words.view)
            AppKit.NSLayoutConstraint.activateConstraints_([
                picture.leadingAnchor().constraintEqualToAnchor_constant_(cell.leadingAnchor(), 4),
                picture.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
                picture.widthAnchor().constraintEqualToConstant_(_GALLERY_THUMBNAIL),
                picture.heightAnchor().constraintEqualToConstant_(_GALLERY_THUMBNAIL),
                words.view.leadingAnchor().constraintEqualToAnchor_constant_(cell.leadingAnchor(), _GALLERY_LEADING),
                words.view.trailingAnchor().constraintEqualToAnchor_constant_(cell.trailingAnchor(), -_GALLERY_TRAILING),
                words.view.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
            ])
            self.caption_heights[key] = words.view.heightAnchor().constraintEqualToConstant_(16)
            self.caption_heights[key].setActive_(True)
            self.grid.addSubview_(cell)
            self.cells[key] = (cell, words)
            self.previews[key] = picture
            tick = widgets.pressable(lambda key=key: self.toggle_favourite(key), cls=_FavouriteTick,
                                     role=AppKit.NSAccessibilityCheckBoxRole)
            tick.setTranslatesAutoresizingMaskIntoConstraints_(True)
            cell.addSubview_(tick)
            cell.favourite_tick = tick
            self.favourite_cells[key] = tick
            yield
        # Placed by constraints, not a frame. A frame pinned its height: the first solve ran at the
        # empty stack's zero frame, could not fit the variant chooser, and AppKit's recovery left it
        # 28 pt wide and 180 pt tall ("Adjust Instrument · Gauge", 1.6.0 build 12411).
        self.adjust_view = widgets.stack(spacing=4)
        self.adjust_title = widgets.Label("", theme.TYPE["small"], 600, wrap=True)
        widgets.add(self.adjust_view, self.adjust_title.view)
        self.variant_slider = _VariantSlider.alloc().initWithFrame_(((0, 0), (240, 26)))
        self.variant_slider.owner = self
        self.variant_slider.setMinValue_(0)
        self.variant_slider.setMaxValue_(2)
        self.variant_slider.setNumberOfTickMarks_(3)
        self.variant_slider.setAllowsTickMarkValuesOnly_(True)
        self.variant_slider.setContinuous_(True)
        self.variant_target = widgets.callback_target(self._slider_changed)
        self.variant_slider.setTarget_(self.variant_target)
        self.variant_slider.setAction_("fire:")
        widgets.cap_field_width(self.variant_slider, 320)
        widgets.add(self.adjust_view, self.variant_slider)
        self.variant_picker = None
        self._adjusted_family = None
        self.grid.addSubview_(self.adjust_view)
        self.adjust_top = self.adjust_view.topAnchor().constraintEqualToAnchor_constant_(self.grid.topAnchor(), 0)
        # Below required, so an unplaced sheet's zero width can never make the chooser unsatisfiable.
        self.adjust_width = self.adjust_view.widthAnchor().constraintEqualToConstant_(0)
        self.adjust_width.setPriority_(AppKit.NSLayoutPriorityRequired - 1)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.adjust_top, self.adjust_width,
            self.adjust_view.leadingAnchor().constraintEqualToAnchor_(self.grid.leadingAnchor()),
        ])
        self.refresh()

    def _filter_changed(self, _value):
        self.refresh()

    def refresh(self):
        self._arrangement = None
        self.visible_keys = [entries[0][0] for _section, families in self.sections
                             for _family, entries in families
                             if self.filter.value != "favourites" or entries[0][0] in self.favourites]
        self.keys = []
        self.radio_cells = {}
        for family, entries in self.groups:
            key = entries[0][0]
            cell, words = self.cells[key]
            chosen = any(entry[0] == self.value for entry in entries)
            cell.choice = effect_gallery.representative(entries, self.value)
            if key in self.visible_keys:
                self.keys.append(cell.choice)
            self.radio_cells[cell.choice] = cell
            cell.setHidden_(key not in self.visible_keys)
            widgets.paint(cell, "well", "signal" if chosen else "rule", theme.RADIUS["field"])
            cell.layer().setBorderWidth_(2 if chosen else 1)
            words.set(weight=600 if chosen else 400)
            cell.setAccessibilityValue_(int(chosen))
            tick = self.favourite_cells[key]
            tick.checked = key in self.favourites
            action = tr("Remove {name} from favourites" if tick.checked else
                        "Add {name} to favourites").format(name=family)
            tick.setAccessibilityLabel_(action)
            tick.setToolTip_(action)
            tick.setAccessibilityValue_(int(tick.checked))
            tick.setNeedsDisplay_(True)
            self.previews[key].setNeedsDisplay_(True)
        self.empty.view.setHidden_(bool(self.visible_keys))
        self._refresh_adjustment()
        self.arrange(self.grid.bounds().size.width)

    def _refresh_adjustment(self):
        selected = next(((name, entries) for name, entries in self.groups
                         if any(entry[0] == self.value for entry in entries)), None)
        kind = effect_gallery.adjustment(selected[1]) if selected else "none"
        shown = selected is not None and selected[1][0][0] in self.visible_keys and kind != "none"
        self.adjust_view.setHidden_(not shown)
        if not shown:
            return
        name, entries = selected
        picked = next(entry for entry in entries if entry[0] == self.value)
        variant = tr("{variant}, {intensity}").format(variant=picked[1], intensity=picked[2]) if kind == "slider" else picked[1]
        self.adjust_title.set(tr("Adjust {name} · {variant}").format(name=name, variant=variant))
        self.variant_slider.setHidden_(kind != "slider")
        if kind == "slider":
            self.variant_slider.setIntValue_(next(i for i, entry in enumerate(entries) if entry[0] == self.value))
            self.variant_slider.setAccessibilityLabel_(tr("{name} intensity").format(name=name))
            self.variant_slider.setAccessibilityValueDescription_(picked[2])
            self.variant_slider.setToolTip_(tr("Quiet · Medium · Showpiece"))
        if self._adjusted_family != name:
            if self.variant_picker is not None:
                self.adjust_view.removeArrangedSubview_(self.variant_picker.view)
                self.variant_picker.view.removeFromSuperview()
            self.variant_picker = widgets.Segmented([(key, label) for key, label, _detail in entries],
                                                    on_change=self.choose)
            self.variant_picker.view.setAccessibilityLabel_(tr("{name} variant").format(name=name))
            widgets.add(self.adjust_view, self.variant_picker.view)
            self._adjusted_family = name
        self.variant_picker.view.setHidden_(kind != "picker")
        self.variant_picker.value = self.value
        self.variant_picker.set_enabled(self.enabled)
        self.variant_slider.setEnabled_(self.enabled)

    def _slider_changed(self):
        entries = next(entries for _name, entries in self.groups if any(entry[0] == self.value for entry in entries))
        self.choose(entries[self.variant_slider.intValue()][0])

    def load_favourites(self, ids):
        self.favourites = set(ids)
        self.refresh()

    def toggle_favourite(self, key):
        if not self.enabled:
            return
        self.favourites.symmetric_difference_update((key,))
        self.refresh()
        if self.on_favourites_change is not None:
            self.on_favourites_change()

    def arrange(self, width):
        if width <= 0 or self._arrangement == width:
            return
        self._arrangement = width
        self.columns = min(4, max(1, int((width + 8) // 148)))
        self.rows = []
        top = 0
        selected = next((entries[0][0] for _family, entries in self.groups
                         if any(entry[0] == self.value for entry in entries)), None)
        adjustment_shown = not self.adjust_view.isHidden()
        adjustment_height = 0
        if adjustment_shown:
            self.adjust_width.setConstant_(width)
            self.adjust_title.view.setPreferredMaxLayoutWidth_(width)
            # Measure the picker at this column's width; layout can still be
            # carrying the old width.
            if self.variant_picker is not None and not self.variant_picker.view.isHidden():
                self.variant_picker.arrange(min(width, self.variant_picker.cap) - 2)
            adjustment_height = max(52, math.ceil(self.adjust_view.fittingSize().height))
        adjustment_space = adjustment_height + 12
        insert_y = 0
        for section, families in self.sections:
            keys = [entries[0][0] for _family, entries in families if entries[0][0] in self.visible_keys]
            heading = self.section_headings[section]
            heading.setHidden_(not bool(keys))
            if not keys:
                continue
            if top:
                top += 12
            heading.setPreferredMaxLayoutWidth_(width)
            heading_bounds = heading.attributedStringValue().boundingRectWithSize_options_(
                (width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
            heading_height = max(18, math.ceil(heading_bounds.size.height))
            heading.setFrame_(((0, top), (width, heading_height)))
            top += heading_height + 8
            estimate = sheet_geometry(width, len(keys), columns=self.columns)
            heights = []
            for key, (_x, _y, w, _h) in zip(keys, estimate):
                words = self.cells[key][1].view
                text_width = max(1, w - _GALLERY_LEADING - _GALLERY_TRAILING)
                words.setPreferredMaxLayoutWidth_(text_width)
                bounds = words.attributedStringValue().boundingRectWithSize_options_(
                    (text_width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
                caption_height = max(16, math.ceil(bounds.size.height))
                heights.append(caption_height)
                if self.caption_heights[key].constant() != caption_height:
                    self.caption_heights[key].setConstant_(caption_height)
            geometry = sheet_geometry(width, len(keys), heights, preview_height=0,
                                      columns=self.columns, minimum_height=42)
            selected_row = keys.index(selected) // self.columns if adjustment_shown and selected in keys else None
            section_rows = []
            for index, (key, (x, y, w, h)) in enumerate(zip(keys, geometry)):
                row = index // self.columns
                if len(section_rows) <= row:
                    section_rows.append([])
                section_rows[row].append(self.cells[key][0].choice)
                shift = 0
                if selected_row is not None:
                    if row > selected_row:
                        shift = adjustment_space
                    elif row == selected_row:
                        insert_y = top + y + h
                self.cells[key][0].setFrame_(((x, top + y + shift), (w, h)))
                self.favourite_cells[key].setFrame_(
                    ((w - _GALLERY_STAR_OFFSET, (h - _GALLERY_STAR_WIDTH) / 2),
                     (_GALLERY_STAR_WIDTH, _GALLERY_STAR_WIDTH)))
            self.rows.extend(section_rows)
            top += max((y + h for _x, y, _w, h in geometry), default=0)
            if selected_row is not None:
                top += adjustment_space
        if adjustment_shown:
            self.adjust_top.setConstant_(insert_y + 8)
        height = top
        if self.height.constant() != height:
            self.height.setConstant_(height)

    def horizontal_choice(self, value, delta):
        keys = [key for row in self.rows for key in row]
        return keys[(keys.index(value) + delta) % len(keys)]

    def vertical_choice(self, value, delta):
        row = next(i for i, row in enumerate(self.rows) if value in row)
        candidates = self.rows[(row + delta) % len(self.rows)]
        family = self._family_for(value)
        centre = AppKit.NSMidX(self.cells[family][0].frame())
        return min(candidates, key=lambda key: abs(AppKit.NSMidX(
            self.cells[self._family_for(key)][0].frame()) - centre))

    def _family_for(self, value):
        return next(entries[0][0] for _family, entries in self.groups
                    if any(entry[0] == value for entry in entries))

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        self.refresh()

    def choose(self, value):
        if self.enabled:
            self.value = value
            self.on_change(value)


    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.view.setAlphaValue_(1 if enabled else .45)
        for cell, _words in self.cells.values():
            cell.enabled = self.enabled
        for tick in self.favourite_cells.values():
            tick.enabled = self.enabled
        self.variant_slider.setEnabled_(self.enabled)
        if self.variant_picker is not None:
            self.variant_picker.set_enabled(self.enabled)

    def cancel(self):
        self.preview_value = None

    def set_active(self, active):
        # TileHover owns one shared clock and stops it when this page leaves the window.
        pass

    def set_detail(self, value, detail):
        key = next((entries[0][0] for _name, entries in self.groups if any(entry[0] == value for entry in entries)), None)
        if key in self.cells:
            self.cells[key][0].setToolTip_(detail)


class _GalleryCell(_RadioCell):
    def hitTest_(self, point):
        hit = objc.super(_GalleryCell, self).hitTest_(point)
        if hit is not None and (hit is self.favourite_tick or hit.isDescendantOf_(self.favourite_tick)):
            return self.favourite_tick
        return self if hit is not None else None


class _FavouriteTick(widgets.Pressable):
    checked = False

    def drawRect_(self, _rect):
        path = AppKit.NSBezierPath.bezierPath()
        for index in range(10):
            angle = math.pi / 2 + index * math.pi / 5
            radius = 10 if index % 2 == 0 else 4.5
            point = AppKit.NSMakePoint(15 + math.cos(angle) * radius,
                                       15 + math.sin(angle) * radius)
            path.moveToPoint_(point) if index == 0 else path.lineToPoint_(point)
        path.closePath()
        colour = theme.colour("signal" if self.checked else "ink_2")
        if self.checked:
            colour.setFill()
            path.fill()
        else:
            colour.setStroke()
            path.setLineWidth_(2.5)
            path.stroke()


class _VariantSlider(AppKit.NSSlider):
    owner = None

    def keyDown_(self, event):
        if self.isEnabled() and event.keyCode() in (123, 124, 125, 126):
            if self.window() is not None:
                self.window().keyboard_navigation = True
            delta = -1 if event.keyCode() in (123, 125) else 1
            self.setIntValue_(max(0, min(2, self.intValue() + delta)))
            self.owner._slider_changed()
        else:
            objc.super(_VariantSlider, self).keyDown_(event)



class _TriggerRow(AppKit.NSStackView):
    owner = None

    def layout(self):
        if self.owner is not None:
            self.owner.arrange(self.bounds().size.width)
        objc.super(_TriggerRow, self).layout()


class TriggerBar:
    def __init__(self, on_change):
        self.on_change = on_change
        self.selection = DesignSelection()
        self.view = widgets._autolayout(_TriggerRow.alloc().init())
        self.view.owner = self
        self.view.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        self.view.setSpacing_(8)
        self.view.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityRadioGroupRole)
        self.view.setAccessibilityLabel_(tr("Animation trigger"))
        self.view.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
        self.cells = []
        self.keys = [key for key, *_rest in TRIGGERS]
        self.columns = 3
        self.radio_cells = {}
        self.captions = []
        for key, title, sentence, symbol in TRIGGERS:
            cell = widgets.pressable(lambda key=key: self.choose(key), "well", "rule",
                                     role=AppKit.NSAccessibilityRadioButtonRole, cls=_RadioCell)
            cell.owner, cell.choice = self, key
            self.radio_cells[key] = cell
            cell.setAccessibilityLabel_(tr(title) + ". " + tr(sentence))
            content = widgets.stack(spacing=4)
            icon = widgets.size(widgets._autolayout(AppKit.NSImageView.alloc().init()), 18, 18)
            icon.setImage_(macos_compat.system_symbol(AppKit, symbol))
            macos_compat.configure_symbol(AppKit, icon, 15)
            widgets.add(content, icon, full_width=False)
            words = widgets.Label(tr(title), theme.TYPE["body"], 600, wrap=True)
            note = widgets.note(tr(sentence), reading=False)
            note.set(size=theme.TYPE["small"])
            for label in (words, note):
                height = label.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(1)
                height.setActive_(True)
                self.captions.append((label.view, height))
            widgets.add(content, words.view)
            widgets.add(content, note.view)
            cell.addSubview_(content)
            widgets.pin(content, cell, (10, 10, 10, 10))
            self.view.addArrangedSubview_(cell)
            if self.cells:
                cell.heightAnchor().constraintEqualToAnchor_(self.cells[0][1].heightAnchor()).setActive_(True)
            self.cells.append((key, cell, words))
        self.value = "crossing"

    def arrange(self, width):
        if width <= 0:
            return
        available = max(1, (width - 16) / 3 - 20)
        for label, height in self.captions:
            label.setPreferredMaxLayoutWidth_(available)
            measured = label.attributedStringValue().boundingRectWithSize_options_(
                (available, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
            needed = math.ceil(measured.size.height)
            if height.constant() != needed:
                height.setConstant_(needed)

    @property
    def value(self):
        return self.selection.trigger

    @value.setter
    def value(self, value):
        self.selection.select_trigger(value)
        for key, cell, words in self.cells:
            chosen = key == value
            widgets.paint(cell, "well", "signal" if chosen else "rule", theme.RADIUS["field"])
            words.set(ink="ink" if chosen else "ink_2")
            cell.setAccessibilityValue_(int(chosen))

    def choose(self, value):
        if value != self.value:
            self.value = value
            self.on_change(value)
