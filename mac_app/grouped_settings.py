"""Grouped inset lists. Section titles belong to the page; rows own their padding."""

from functools import cache

import AppKit
import macos_compat
import Quartz
import objc
import weakref
import importlib
import importlib.util
import closed_rows
import widgets
import theme
import tokens
import settings_ledger
from row_controls import detach
from core.row_descriptions import (SETTINGS_CAPTION_MINIMUM, SETTINGS_CHEVRON_GAP, SETTINGS_CHEVRON_WIDTH,
                                   SETTINGS_GROUPED_CONTROL_GAP, SETTINGS_ROW_HEIGHT, setting_header_width)
from core.i18n import tr

G = tokens.GROUPED


_PAGE_ADAPTERS = {
    "features": "grouped_input_pages",
    "app-beam": "grouped_input_pages",
    "crossing": "grouped_crossing_pages",
    "design": "grouped_design_pages",
    **dict.fromkeys(("mobile", "transfers", "audio", "computers", "app", "parity"),
                    "grouped_remaining_pages"),
}


def page_adapter_steps(owner, key, scroll):
    module = _PAGE_ADAPTERS.get(key)
    if module and importlib.util.find_spec(module) is not None:
        owner.grouped_pages.add(key)
        work = importlib.import_module(module).apply(owner, key, scroll)
        if work is not None:
            yield from work


def register_disclosures(owner, page_key, *disclosures):
    owner.grouped_disclosures.setdefault(page_key, []).extend(disclosures)


def destination_link(owner, title, page, section, *, text_alignment=AppKit.NSTextAlignmentCenter, cap=360, **context):
    link = widgets.action_button(tr(title) + ' ›',
        lambda: owner.settings_filter.open_destination(page, section,
            **{key: value() if callable(value) else value for key, value in context.items()}),
        style='link', text_alignment=text_alignment, cap=cap)
    link.view.setAccessibilityLabel_(tr(title) + ', ' + tr('Open this setting'))
    link.view.settings_destination = (page, section, context)
    return link


# One point between the rounded corners can stretch without distorting either cap.
_SHADOW_MARGIN = 10
_SHADOW_CAP = _SHADOW_MARGIN + int(tokens.RADIUS["section"]) + 1
_SHADOW_SCALE = 2


@cache
def _section_shadow():
    """Share four thin shadow strips across all cards, leaving their controls untouched."""
    radius = int(tokens.RADIUS["section"])
    cap, scale = _SHADOW_CAP, _SHADOW_SCALE
    size = 2 * cap + 1
    pixels = size * scale
    context = Quartz.CGBitmapContextCreate(None, pixels, pixels, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                           Quartz.kCGImageAlphaPremultipliedLast)
    if context is None:
        return None
    edge = _SHADOW_MARGIN * scale
    shape = Quartz.CGPathCreateWithRoundedRect(((edge, edge), (pixels - 2 * edge,) * 2),
                                              radius * scale, radius * scale, None)
    # Cast the shadow into the bitmap from outside it. Clear the middle so the panel's
    # existing border, fill and controls keep their colours in either appearance.
    Quartz.CGContextSaveGState(context)
    Quartz.CGContextTranslateCTM(context, -pixels, 0)
    Quartz.CGContextSetShadowWithColor(context, (pixels, -scale), 6 * scale,
                                       Quartz.CGColorCreateGenericRGB(0, 0, 0, 0.08))
    Quartz.CGContextAddPath(context, shape)
    Quartz.CGContextFillPath(context)
    Quartz.CGContextRestoreGState(context)
    Quartz.CGContextSetBlendMode(context, Quartz.kCGBlendModeClear)
    Quartz.CGContextAddPath(context, shape)
    Quartz.CGContextFillPath(context)
    image = Quartz.CGBitmapContextCreateImage(context)
    if image is None:
        return None
    strip = cap * scale
    # Image crops use a top-left origin. The layer positions below start at the bottom.
    rects = (((0, pixels - strip), (pixels, strip)), ((0, 0), (pixels, strip)),
             ((0, strip), (edge, scale)), ((pixels - edge, strip), (edge, scale)))
    pieces = tuple(Quartz.CGImageCreateWithImageInRect(image, rect) for rect in rects)
    if any(piece is None for piece in pieces):
        return None
    return pieces, ((cap / size, 0), (1 / size, 1))


class _SectionCard(AppKit.NSView):
    _outline = None

    def layout(self):
        objc.super(_SectionCard, self).layout()
        if self._outline is None or self.layer() is None:
            return
        # Use the current bounds every time. Autoresizing accumulates half-point
        # errors when the window changes width or zoom repeatedly.
        outline, bottom, top, left, right = self._outline
        margin = _SHADOW_MARGIN
        bounds = Quartz.CGRectInset(self.layer().bounds(), -margin, -margin)
        if Quartz.CGRectEqualToRect(outline.frame(), bounds):
            return
        outline.setFrame_(bounds)
        width, height = bounds.size
        band = min(_SHADOW_CAP, height / 2)
        centre = max(0, height - 2 * band)
        bottom.setFrame_(((0, 0), (width, band)))
        top.setFrame_(((0, height - band), (width, band)))
        left.setFrame_(((0, band), (margin, centre)))
        right.setFrame_(((width - margin, band), (margin, centre)))


def _shadow_panel(panel):
    # AppKit otherwise blurs the entire list of controls whenever the page is painted.
    backing = panel.layer()
    tile = _section_shadow() if backing is not None and hasattr(panel, "setClipsToBounds_") else None
    if tile is not None:
        images, centre = tile
        panel.setClipsToBounds_(False)
        outline = Quartz.CALayer.layer()
        actions = {k: AppKit.NSNull.null() for k in ("position", "bounds", "hidden")}
        outline.setActions_(actions)
        edges = []
        for index, image in enumerate(images):
            layer = Quartz.CALayer.layer()
            layer.setActions_(actions)
            layer.setContentsScale_(_SHADOW_SCALE)
            layer.setContents_(image)
            if index < 2:
                layer.setContentsCenter_(centre)
            outline.addSublayer_(layer)
            edges.append(layer)
        panel._outline = (outline, *edges)
        backing.insertSublayer_atIndex_(outline, 0)
        return
    # Preserve the native effect on macOS versions without view clipping control.
    shadow = AppKit.NSShadow.alloc().init()
    shadow.setShadowOffset_((0, -1))
    shadow.setShadowBlurRadius_(3)
    shadow.setShadowColor_(AppKit.NSColor.blackColor().colorWithAlphaComponent_(0.08))
    panel.setShadow_(shadow)


class SectionPanel:
    def __init__(self, title, scope="", *, heading_width=0, inline_width=0, wrap_title=True, inset_heading=True,
                 fit_heading_frame=False):
        self.heading = widgets.stack(False, spacing=8)
        if inset_heading:
            self.heading.addArrangedSubview_(widgets.size(
                widgets.box(), tokens.CARD_PADDING - self.heading.spacing(), 1))
        self.title = widgets.Label(title, tokens.TYPE["section"], 600, wrap=wrap_title)
        self.title.view.setAccessibilityRole_(macos_compat.heading_role(AppKit))
        self.heading.addArrangedSubview_(self.title.view)
        self.scope = widgets.Label(scope, tokens.TYPE["small"], ink="ink_3", wrap=True)
        widgets.centre_badge_text(self.scope)
        self.scope_chip = widgets.box("well", "rule", radius=4)
        self.scope_chip.addSubview_(self.scope.view)
        widgets.pin(self.scope.view, self.scope_chip, (2, 6, 2, 6))
        self.heading.addArrangedSubview_(self.scope_chip)
        self.scope_chip.setHidden_(not scope)
        widgets.hug(self.scope_chip)
        spacer = widgets.box()
        spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        spacer.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical)
        spacer.heightAnchor().constraintEqualToConstant_(1).setActive_(True)
        self.heading.addArrangedSubview_(spacer)
        self.heading.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical)
        widgets.squeeze(self.title.view)
        self.panel = widgets.card(radius=tokens.RADIUS["section"], cls=_SectionCard)
        _shadow_panel(self.panel)
        self.body = widgets.stack(spacing=0)
        self.panel.addSubview_(self.body)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.body.topAnchor().constraintEqualToAnchor_(self.panel.topAnchor()),
            self.body.leadingAnchor().constraintEqualToAnchor_(self.panel.leadingAnchor()),
            self.panel.bottomAnchor().constraintEqualToAnchor_(self.body.bottomAnchor()),
            self.panel.trailingAnchor().constraintEqualToAnchor_(self.body.trailingAnchor()),
        ])
        if heading_width:
            gap = 12
            self.inline_heading = widgets.SideBySide(self.heading, self.panel, heading_width,
                                                     inline_width - heading_width - gap - 16, gap=gap)
            self.view = self.inline_heading.view
            width = self.heading.widthAnchor().constraintEqualToConstant_(heading_width)
            width.setPriority_(480)
            width.setActive_(True)
        else:
            self.view = widgets.stack(spacing=G["title_gap"])
            widgets.add(self.view, self.heading)
            if fit_heading_frame:
                # AppKit lays out labels by their alignment rect, inside the full text field frame.
                insets = self.title.view.alignmentRectInsets()
                self.heading.setEdgeInsets_(AppKit.NSEdgeInsetsMake(0, insets.left, 0, insets.right))
                holder = widgets.box()
                holder.addSubview_(self.panel)
                widgets.pin(self.panel, holder, (0, insets.left, 0, insets.right))
                settings_ledger.hold(widgets.add(self.view, holder))
            else:
                settings_ledger.hold(widgets.add(self.view, self.panel))
        objc.setAssociatedObject(self.view, widgets.STACK_FILL_PRIORITY_KEY, settings_ledger.HOLD)
        self.rows = []
        self.separators = []

    def add(self, row):
        if isinstance(row, OptionRow):
            row.refresh_visibility()
        if self.rows:
            line = widgets.box()
            rule = widgets.hairline()
            line.addSubview_(rule)
            widgets.pin(rule, line, (0, 16, 0, 16))
            widgets.add(self.body, line)
            self.separators.append(line)
            line.setHidden_(row.view.isHidden()
                            or not any(not earlier.view.isHidden() for earlier in reversed(self.rows)))
        settings_ledger.hold(widgets.add(self.body, row.view))
        self.rows.append(row)
        if isinstance(getattr(row, 'content_only', None), AppKit.NSTextField):
            objc.setAssociatedObject(row.content_only, widgets.CONTENT_REFRESH_KEY, weakref.WeakMethod(self.refresh))
        return row

    def refresh(self):
        preceding = False
        for index, row in enumerate(self.rows):
            if isinstance(row, OptionRow):
                row.refresh_visibility()
            visible = not row.view.isHidden()
            if index:
                self.separators[index - 1].setHidden_(not (preceding and visible))
            preceding = preceding or visible


class _OptionView(AppKit.NSView):
    list_row_owner = None

    def layout(self):
        objc.super(_OptionView, self).layout()
        owner = self.list_row_owner
        if owner is not None:
            try:
                owner.arrange(self.bounds().size.width)
            except ReferenceError:
                self.list_row_owner = None


class _DisclosureOptionView(_OptionView):
    disclosure_header = None

    def hitTest_(self, point):
        header = self.disclosure_header
        if (header is not None and not self.isHidden() and not header.isHidden()
                and getattr(header, "enabled", True)):
            row = header._row() if header._row is not None else None
            if row is None or (not row.button.view.isHidden() and row.button.enabled):
                superview = self.superview()
                local = self.convertPoint_fromView_(point, superview) if superview is not None else point
                if AppKit.NSPointInRect(local, header.frame()):
                    return header
        return objc.super(_DisclosureOptionView, self).hitTest_(point)


class _DisclosureHeader(widgets._StatePressable):
    _row = None

    def acceptsFirstResponder(self):
        row = self._row() if self._row is not None else None
        if row is not None and (row.button.view.isHidden() or not row.button.enabled):
            return False
        return objc.super(_DisclosureHeader, self).acceptsFirstResponder()

    def canBecomeKeyView(self):
        return self.acceptsFirstResponder() and not self.isHiddenOrHasHiddenAncestor()

    def resetCursorRects(self):
        row = self._row() if self._row is not None else None
        active = getattr(self, "enabled", True) and (
            row is None or (not row.button.view.isHidden() and row.button.enabled))
        if active:
            self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.pointingHandCursor())

    def keyDown_(self, event):
        if self.window() is not None and widgets.is_navigation_key(event):
            widgets.set_keyboard_navigation(self.window(), True)
        if event.charactersIgnoringModifiers() in (" ", "\r", "\x03"):
            self.press()
        else:
            objc.super(_DisclosureHeader, self).keyDown_(event)

    def accessibilityLabel(self):
        row = self._row() if self._row is not None else None
        if row is not None:
            label = row.button.view.accessibilityLabel()
            if label:
                return label
            return row.button.title
        return objc.super(_DisclosureHeader, self).accessibilityLabel()

    @objc.python_method
    def refresh_colours(self):
        objc.super(_DisclosureHeader, self).refresh_colours()
        row = self._row() if self._row is not None else None
        if row is None:
            return
        active = bool(self.enabled and (self.hovered or self.pressed))
        if row.chevron.hovered != active:
            row.chevron.hovered = active
            row.chevron.setNeedsDisplay_(True)
        if row.button.enabled:
            ink = "ink" if active else "ink_2"
            title = widgets.attributed(
                row.button.title, theme.TYPE["option"], 600, ink,
                align=row.button.text_alignment,
                wrap=not row.button.view.cell().usesSingleLineMode(),
            )
            row.button.view.setAttributedTitle_(title)


class OptionRow:
    def __init__(self, title="", control=None, description="", *, content=None, child=False,
                 row_height=SETTINGS_ROW_HEIGHT, padding=None, reading_minimum=SETTINGS_CAPTION_MINIMUM,
                 stacked_alignment=AppKit.NSLayoutAttributeTrailing, caption=None, wrap_title=False,
                 fill_control=False, view_cls=_OptionView):
        self.content_only = content if not title and not description and control is None else None
        self.control = control
        self.side = G["child_inset_mac"] if child else G["option_inset"]
        self.reading_minimum = reading_minimum
        self.fill_control = fill_control
        self.stacked_alignment = stacked_alignment
        self.wells = []
        self.view = widgets.box(cls=view_cls)
        self.view.list_row_owner = weakref.proxy(self)
        self.body = widgets.stack(spacing=G["description_gap"])
        self.view.addSubview_(self.body)
        side = G["child_inset_mac"] if child else G["option_inset"]
        vertical = (G["child_padding_mac"] if child else G["option_padding_mac"]) if padding is None else padding
        self.side_constraints = [
            self.body.leadingAnchor().constraintEqualToAnchor_constant_(self.view.leadingAnchor(), side),
            self.view.trailingAnchor().constraintEqualToAnchor_constant_(self.body.trailingAnchor(), side),
        ]
        AppKit.NSLayoutConstraint.activateConstraints_([
            *self.side_constraints,
            self.body.topAnchor().constraintEqualToAnchor_constant_(self.view.topAnchor(), vertical),
            self.view.bottomAnchor().constraintEqualToAnchor_constant_(self.body.bottomAnchor(), vertical),
        ])
        self.line = widgets.stack(False, spacing=SETTINGS_GROUPED_CONTROL_GAP)
        # The floor is the whole row, padding included, so a title and a switch make a 56-point row.
        self.line.heightAnchor().constraintGreaterThanOrEqualToConstant_(
            max(24, row_height - 2 * vertical)).setActive_(True)
        self.line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.reading = widgets.stack(spacing=G["description_gap"])
        self.title = widgets.Label(title, tokens.TYPE["child" if child else "option"],
                                   500 if child else 600, wrap=wrap_title)
        self.title_wrap_width = self.title.view.attributedStringValue().size().width + 4 if wrap_title else 0
        self.description = widgets.Label(description, tokens.TYPE["small" if child else "note"],
                                         ink="ink_3" if child else "ink_2", wrap=True)
        self.caption = caption
        if caption is not None:
            widgets.add(self.reading, caption)
        for label in (self.title, self.description):
            widgets.add(self.reading, label.view)
            label.view.setHidden_(not label.text)
        widgets.hug(self.reading, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(self.reading, AppKit.NSLayoutPriorityDefaultLow)
        self.reading.setClippingResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal)
        self.line.addArrangedSubview_(self.reading)
        self.reading_width = self.reading.widthAnchor().constraintEqualToAnchor_(self.line.widthAnchor())
        # Not required: a required tie collapsed a stacked row's Segmented to 28 pt, labels a
        # letter wide, and it stayed collapsed at every later width.
        self.reading_width.setPriority_(AppKit.NSLayoutPriorityRequired - 1)
        if control is not None:
            detach(control)
            # A single control sits bare at the row's edge; the 264 x 48 value pill belongs to folded
            # rows' values only.
            # Natural size both ways: the 120 pt row floor must not stretch the control, and a
            # control too wide for the row stacks under its title in arrange().
            widgets.hug(control, AppKit.NSLayoutPriorityDefaultLow if self.fill_control
                        else AppKit.NSLayoutPriorityRequired)
            widgets.hug(control, AppKit.NSLayoutPriorityRequired, horizontal=False)
            # Composite controls (Segmented) have no intrinsic size. Keep their natural width,
            # never wider than the row, so a stacked row cannot collapse them and wrap their
            # labels a letter a line; then settle their height at its minimum. Both sit above the
            # row stack's edge hugging and below the content's own compression resistance, and
            # below the page's scroll-document bridge (490): above it, a 303 pt Frame rate
            # selector and another App page control widened the page past a 320 pt window.
            natural = control.widthAnchor().constraintEqualToConstant_(max(1, control.fittingSize().width))
            natural.setPriority_(480)
            natural.setActive_(True)
            fit = control.heightAnchor().constraintEqualToConstant_(0)
            fit.setPriority_(AppKit.NSLayoutPriorityDefaultHigh - 10)
            fit.setActive_(True)
            widgets.squeeze(control, AppKit.NSLayoutPriorityDefaultHigh)
            self.line.addArrangedSubview_(control)
            control.widthAnchor().constraintLessThanOrEqualToAnchor_(self.line.widthAnchor()).setActive_(True)
            if self.fill_control:
                self.fill_constraint = control.widthAnchor().constraintEqualToAnchor_constant_(
                    self.line.widthAnchor(), -self.reading_minimum - self.line.spacing())
                self.fill_constraint.setPriority_(AppKit.NSLayoutPriorityDefaultHigh)
                self.fill_constraint.setActive_(True)
        self.selector = widgets.view_metadata(control).get('segmented_owner') if control is not None else None
        if self.selector is not None:
            self.selector.width_owner = self
        self.content_selector = widgets.view_metadata(content).get('segmented_owner') if content is not None else None
        if self.content_selector is not None:
            self.content_selector.width_owner = self
        if title or description or control is not None or caption is not None:
            widgets.add(self.body, self.line)
        if content is not None:
            self.add(content)

    def set_inset(self, inset):
        self.side = inset
        for constraint in self.side_constraints:
            constraint.setConstant_(inset)

    def arrange(self, width):
        if self.title_wrap_width:
            label = self.title.view
            wraps = width - 2 * self.side < self.title_wrap_width
            if label.cell().wraps() != wraps:
                label.cell().setWraps_(wraps)
                label.invalidateIntrinsicContentSize()
        if self.content_selector is not None and width > 2 * self.side:
            self.content_selector.set_available_width(width - 2 * self.side, owner=self)
        if self.control is None:
            return
        if width <= 2 * self.side:
            return
        has_reading = any(not view.isHidden() for view in self.reading.arrangedSubviews())
        natural = (self.selector.single_line_width if self.selector is not None
                   else self.control.fittingSize().width)
        caption_width = (self.caption.fittingSize().width if self.caption is not None
                         else self.title.view.intrinsicContentSize().width)
        reading = max(self.reading_minimum, caption_width)
        required = setting_header_width(caption_width, natural, 2 * self.side,
                                        self.line.spacing(), self.reading_minimum)
        stacked = has_reading and width < required
        if self.selector is not None:
            room = width - 2 * self.side - (0 if stacked else reading + self.line.spacing())
            self.selector.set_available_width(max(1, room), owner=self)
        orientation = (AppKit.NSUserInterfaceLayoutOrientationVertical if stacked
                       else AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        if self.line.orientation() != orientation:
            self.reading_width.setActive_(False)
            self.line.setOrientation_(orientation)
            self.line.setAlignment_(self.stacked_alignment if stacked
                                    else AppKit.NSLayoutAttributeCenterY)
            self.reading_width.setActive_(stacked)
            # Fill would hand the 120 pt floor's spare height to the title; packing at the top leaves it below.
            self.line.setDistribution_(AppKit.NSStackViewDistributionGravityAreas if stacked
                                       else AppKit.NSStackViewDistributionFill)
        if self.fill_control and self.control is not None:
            self.fill_constraint.setConstant_(0 if stacked else -reading - self.line.spacing())

    def add(self, view):
        detach(view)
        # A plain row of buttons keeps its natural width. Stretched, its required end pins tie the
        # card's width to buttons that cannot grow, and the whole column stops at that width (the
        # Map card held at 391 pt in a 960 pt column, even inside the closed VM screen disclosure).
        # A ResponsiveRow reflows by its width, and a row with a note takes the spare width, so
        # both still fill.
        row = (isinstance(view, AppKit.NSStackView) and not isinstance(view, widgets.ResponsiveRow)
               and view.orientation() == AppKit.NSUserInterfaceLayoutOrientationHorizontal
               and bool(view.arrangedSubviews())
               and all(isinstance(child, AppKit.NSButton) for child in view.arrangedSubviews()))
        return widgets.add(self.body, view, full_width=not row)

    def add_well(self, well):
        self.wells.append(well)
        self.body.setCustomSpacing_afterView_(G["well_gap"], self.body.arrangedSubviews()[-1])
        widgets.add(self.body, well.view)
        return well

    def refresh_visibility(self):
        if self.content_only is not None:
            empty = (isinstance(self.content_only, AppKit.NSTextField)
                     and not self.content_only.isEditable() and not str(self.content_only.stringValue()).strip())
            self.view.setHidden_(not self.content_only.isDescendantOf_(self.view)
                                 or self.content_only.isHidden() or empty)


class ChildWell:
    def __init__(self, *, nested=False):
        # A well sits at x16; its labels start at x28.
        self.view = widgets.box("panel" if nested else "well", radius=tokens.RADIUS["well"])
        self.body = widgets.stack(spacing=0)
        self.view.addSubview_(self.body)
        # Child rows keep 9pt padding; the well adds 3pt so edge controls retain 12pt clearance.
        widgets.pin(self.body, self.view, (3, 0, 3, 0))
        self.rows = []
        self._disabled_controls = {}
        self._disabled_owners = {}
        self._disabled_alpha = {}

    def add(self, row):
        if self.rows:
            holder = widgets.box()
            holder.addSubview_(line := widgets.hairline())
            widgets.pin(line, holder, (0, 12, 0, 12))
            widgets.add(self.body, holder)
        widgets.add(self.body, row.view)
        self.rows.append(row)
        return row

    def set_enabled(self, enabled):
        if enabled:
            # A control that was off before the well went off is left to whatever owns it: the page
            # may have turned it on since, and putting the old "off" back left a control dim under
            # a switch that is on (Design: Ticks at, after Tick as the push builds went off and on).
            for owner, previous in self._disabled_owners.items():
                if previous:
                    owner.set_enabled(previous)
            for view, previous in self._disabled_controls.items():
                if not previous:
                    continue
                if isinstance(view, AppKit.NSControl):
                    view.setEnabled_(previous)
                else:
                    view.enabled = previous
            live = {owner.view for owner in self._disabled_owners if getattr(owner, 'enabled', False)}
            for view, alpha in self._disabled_alpha.items():
                if view not in live:
                    view.setAlphaValue_(alpha)
            self._disabled_controls.clear()
            self._disabled_owners.clear()
            self._disabled_alpha.clear()
        else:
            pending = closed_rows.subviews(self.view)
            recorders = set()
            while pending:
                view = pending.pop()
                pending.extend(closed_rows.subviews(view))
                self._disabled_alpha.setdefault(view, view.alphaValue())
                if isinstance(view, AppKit.NSControl):
                    self._disabled_controls.setdefault(view, bool(view.isEnabled()))
                elif isinstance(view, widgets.Pressable):
                    self._disabled_controls.setdefault(view, view.enabled)
                attributes = widgets.view_metadata(view)
                owners = (attributes.get('owner'), attributes.get('segmented_owner'),
                          getattr(attributes.get('callback'), '__self__', None))
                for owner in owners:
                    if owner is None or getattr(owner, 'view', None) is not view:
                        continue
                    if callable(getattr(owner, 'set_enabled', None)) and hasattr(owner, 'enabled'):
                        self._disabled_owners.setdefault(owner, owner.enabled)
                    if callable(getattr(owner, 'cancel', None)) and getattr(owner, 'monitor', None) is not None:
                        recorders.add(owner)
            for recorder in recorders:
                recorder.cancel()
            for owner in self._disabled_owners:
                owner.set_enabled(False)
            for view in self._disabled_controls:
                if isinstance(view, AppKit.NSControl):
                    view.setEnabled_(False)
                else:
                    view.enabled = False
            # Custom setters dim their own views; the well owns the single disabled fade.
            for view in self._disabled_alpha:
                view.setAlphaValue_(1.0)
        self.view.setAlphaValue_(1.0 if enabled else 0.65)


class GroupCaption:
    def __init__(self, text):
        self.view = widgets.box()
        self.label = widgets.eyebrow(text)
        self.view.addSubview_(self.label)
        widgets.pin(self.label, self.view, (G["caption_gap"], 16, 8, 16))


# A details header is at least about 480 pt wide at the narrowest window; the chevron takes the rest.
DISCLOSURE_TITLE_CAP = 360


class DisclosureRow(OptionRow):
    def __init__(self, title, content, *, opened=False, nested=False):
        # The caption has the row's width to itself, so the title sizes to its text up to
        # DISCLOSURE_TITLE_CAP; at the default 240 a longer translation ("Подробности о
        # маршрутизации клавиш") wrapped inside the fixed-height header.
        self.button = widgets.action_button(title, self.toggle, style="disclosure", single_line=True,
                                            cap=DISCLOSURE_TITLE_CAP)
        self.button.view.setBordered_(False)
        self.button.view.setAlignment_(AppKit.NSTextAlignmentLeft)
        self.button.view.setAccessibilityLabel_(title)
        self.button.view.setRefusesFirstResponder_(True)
        self.button.view.setAccessibilityElement_(False)
        self.chevron = _Chevron.alloc().init()
        widgets.size(self.chevron, SETTINGS_CHEVRON_WIDTH, SETTINGS_CHEVRON_WIDTH)
        caption = widgets.stack(False, spacing=SETTINGS_CHEVRON_GAP)
        caption.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        caption.addArrangedSubview_(widgets.hug(self.button.view, AppKit.NSLayoutPriorityRequired))
        caption.addArrangedSubview_(self.chevron)
        cap_spacer = widgets.box()
        cap_spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationHorizontal)
        cap_spacer.setContentHuggingPriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical)
        cap_spacer.heightAnchor().constraintEqualToConstant_(1).setActive_(True)
        caption.addArrangedSubview_(cap_spacer)
        super().__init__(caption=caption, view_cls=_DisclosureOptionView)
        self.line.heightAnchor().constraintEqualToConstant_(
            SETTINGS_ROW_HEIGHT - 2 * G["option_padding_mac"]).setActive_(True)
        self.closed_height = self.view.heightAnchor().constraintEqualToConstant_(SETTINGS_ROW_HEIGHT)
        self.header = widgets.pressable(
            self._activate, radius=max(0.0, tokens.RADIUS["section"] - 1.0),
            role=AppKit.NSAccessibilityButtonRole, cls=_DisclosureHeader,
        )
        self.header.ring_inset = 1.0
        self.header._row = weakref.ref(self)
        self.view.disclosure_header = self.header
        self.view.addSubview_positioned_relativeTo_(self.header, AppKit.NSWindowBelow, self.body)
        self._header_bottom = self.header.bottomAnchor().constraintEqualToAnchor_constant_(
            self.line.bottomAnchor(), G["option_padding_mac"])
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.header.topAnchor().constraintEqualToAnchor_(self.view.topAnchor()),
            self.header.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
            self.header.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
            self._header_bottom,
        ])
        if isinstance(content, ChildWell):
            self.well = content
        else:
            self.well = ChildWell(nested=nested)
            self.well.add(OptionRow(content=content, child=True))
        self.add_well(self.well)
        closed_rows.keep_out(self.well.view)
        self.set_open(opened)

    def _activate(self):
        if self.button.view.isHidden() or not self.button.enabled:
            return
        self.button.target.callback(self.button.view)

    @property
    def is_open(self):
        import motion

        return not motion.heading_hidden(self.well.view)

    def add(self, view):
        self.closed_height.setActive_(False)
        return super().add(view)

    def set_open(self, opened, done=None):
        import motion

        # The well slides like the Windows details rows; is_open reads where it is going, and
        # `done` runs once a close has landed, never when another change overtakes it.
        if opened:
            self.closed_height.setActive_(False)
            motion.set_hidden(self.well.view, False)
            if done is not None:
                done()
        else:
            def settled():
                header_only = all(view in (self.line, self.well.view) or view.isHidden()
                                  for view in self.body.arrangedSubviews())
                self.closed_height.setActive_(header_only)
                if done is not None:
                    done()

            motion.set_hidden(self.well.view, True, settled)
        self.chevron.opened = bool(opened)
        self.chevron.setNeedsDisplay_(True)
        self.button.view.setAccessibilityValue_("1" if opened else "0")
        self.button.view.setAccessibilityExpanded_(bool(opened))
        self.header.setAccessibilityValue_("1" if opened else "0")
        self.header.setAccessibilityExpanded_(bool(opened))
        self._header_bottom.setConstant_(G["well_gap"] if opened else G["option_padding_mac"])

    def toggle(self):
        self.set_open(not self.is_open)


FINE_PRINT_LIMIT = 300


def fine_print_labels(content):
    """The labels a details row would hide, when they are only short static text; else None."""
    labels, pending = [], [content]
    while pending:
        view = pending.pop()
        if view.isHidden():
            continue
        if isinstance(view, AppKit.NSTextField):
            if view.isEditable():
                return None
            if str(view.stringValue()).strip():
                labels.append(view)
            continue
        plain = bool(view.isMemberOfClass_(AppKit.NSView))  # KVO subclasses still report NSView
        if isinstance(view, AppKit.NSControl) or not (plain or isinstance(view, AppKit.NSStackView)):
            return None
        pending.extend(view.subviews())
    if not labels or sum(len(str(label.stringValue())) for label in labels) > FINE_PRINT_LIMIT:
        return None
    return labels


def details(title, content, **kwargs):
    """A details row, unless the toggle would take more space than the text it hides.
    In that case, show the sentence or two as fine print in place."""
    labels = fine_print_labels(content)
    if labels is None:
        return DisclosureRow(title, content, **kwargs)
    for label in labels:
        label.setAttributedStringValue_(widgets.attributed(
            str(label.stringValue()), tokens.TYPE["small"], ink="ink_3", wrap=True))
    row = OptionRow(content=content)
    row.fine_print = True
    row.view.setAccessibilityLabel_(title)
    return row


class _Chevron(AppKit.NSView):
    opened = False
    hovered = False

    def drawRect_(self, rect):
        width, height = self.bounds().size
        path = AppKit.NSBezierPath.bezierPath()
        path.setLineWidth_(1.5)
        y = height * (0.65 if self.opened else 0.35)
        path.moveToPoint_((3, height - y))
        path.lineToPoint_((width / 2, y))
        path.lineToPoint_((width - 3, height - y))
        theme.colour("ink" if self.hovered else "ink_2").setStroke()
        path.stroke()


class StatusPill:
    def __init__(self, label, *, fixed_width=None):
        self.variant = None
        self.fixed_width = fixed_width
        self.view = widgets.box(radius=5)
        widgets.centre_badge_text(label)
        detach(label.view)
        self.view.addSubview_(label.view)
        widgets.pin(label.view, self.view, (3, 6, 3, 6))
        widgets.hug(self.view, AppKit.NSLayoutPriorityRequired)
        # Fit a one-line badge to its text. A wrapping status (App Beam) keeps wrapping: its
        # intrinsic width is the whole line, and pinning that above the window's own size
        # held it on one line however narrow the room.
        self.width = self.view.widthAnchor().constraintEqualToConstant_(0)
        self.width.setPriority_(AppKit.NSLayoutPriorityRequired - 1)
        self.width.setActive_(not label.wrap)
        label.set(ink="ink", mono=False)
        label.status_pill = self
        self.label = label
        objc.setAssociatedObject(label.view, widgets.CONTENT_REFRESH_KEY, weakref.WeakMethod(self.refresh))
        self.refresh()

    def refresh(self):
        natural = self.label.view.intrinsicContentSize().width + 12
        self.width.setConstant_(max(self.fixed_width, natural) if self.fixed_width is not None else natural)
        variant = "required" if self.label.text.casefold() == "required" else "status"
        if variant == self.variant:
            return
        self.variant = variant
        widgets.paint(self.view, "panel" if variant == "required" else "signal_dim",
                      "signal" if variant == "required" else None, 5)
