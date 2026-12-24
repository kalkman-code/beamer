"""Vernier's components for the macOS control window, in AppKit.

Page flow uses Auto Layout; preview grids place their cells locally so resizing does not solve
the entire preview tree. Labels keep their measured height. The custom controls draw with the
palette from theme.py; anything clickable takes keyboard focus, answers Space and shows a signal
focus ring.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
import weakref

import AppKit
import CoreText
import Quartz
import objc
from PyObjCTools import AppHelper

import highlight_style
import media_keys
import macos_compat
import motion
import theme
import tokens
from core.i18n import N_, tr
from core import i18n, key_names
from ignored_titles import is_modifier_release, recorded_entry
from key_codes import KEY_NAME_TO_CODE, PRINTABLE_KEY_FALLBACKS, SPECIAL_KEY_NAMES, key_cap, key_title
from core import alpha as core_alpha
from core import peerlist
from core import ways as core_ways
from core.row_descriptions import (SETTINGS_CAPTION_MINIMUM, SETTINGS_CONTROL_GAP,
                                   SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE, setting_header_width)

CARD_PADDING_KEY = "widgets.card_padding"
EMPTY_NOTE_KEY = "widgets.empty_note"
SETTING_NOTE_KEY = "widgets.setting_note"
CONTENT_REFRESH_KEY = "widgets.content_refresh"
STACK_FILL_PRIORITY_KEY = "widgets.stack_fill_priority"


def is_card(view):
    return objc.getAssociatedObject(view, CARD_PADDING_KEY) is not None


def view_metadata(view):
    # Missing Python attributes on native views trigger expensive Objective-C selector searches.
    return vars(view) if type(view).__hasdict__ else {}


def centre_in(view, container, inset_x=10, inset_y=5):
    """Centre `view` in `container`, never closer to an edge than the insets (rowstyle C's pill
    centres its value, as the Qt pill does)."""
    AppKit.NSLayoutConstraint.activateConstraints_([
        view.centerXAnchor().constraintEqualToAnchor_(container.centerXAnchor()),
        view.centerYAnchor().constraintEqualToAnchor_(container.centerYAnchor()),
        view.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(container.leadingAnchor(), inset_x),
        container.trailingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.trailingAnchor(), inset_x),
        view.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(container.topAnchor(), inset_y),
        container.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.bottomAnchor(), inset_y),
    ])
    return view


def setting_value_pill(control):
    pill = box()
    pill.addSubview_(control)
    pin(control, pill)
    field_control = view_metadata(control).get("field_control")
    if (field_control is not None
            or isinstance(control, AppKit.NSTextField) and control.isEditable()):
        # Scrollable inputs need a preferred width, but existing required caps still apply.
        preferred = control.widthAnchor().constraintEqualToConstant_(STATE_PILL_SIZE[0] - 20)
        preferred.setPriority_(AppKit.NSLayoutPriorityDefaultHigh)
        preferred.setActive_(True)
    hug(pill, AppKit.NSLayoutPriorityRequired)
    squeeze(pill, AppKit.NSLayoutPriorityRequired)
    return pill


def _autolayout(view):
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    return view


def stack(vertical: bool = True, spacing: float = 10.0):
    view = _autolayout(AppKit.NSStackView.alloc().init())
    view.setOrientation_(
        AppKit.NSUserInterfaceLayoutOrientationVertical if vertical else AppKit.NSUserInterfaceLayoutOrientationHorizontal
    )
    view.setSpacing_(spacing)
    view.setAlignment_(AppKit.NSLayoutAttributeLeading if vertical else AppKit.NSLayoutAttributeCenterY)
    view.setDistribution_(AppKit.NSStackViewDistributionFill)
    return view


class ResponsiveRow(AppKit.NSStackView):
    """Keep natural-sized controls together while they fit; stack at smaller widths."""

    def setFrameSize_(self, size):
        self._observe_viewport()
        self._reflow(size[0])
        objc.super(ResponsiveRow, self).setFrameSize_(size)

    def viewDidMoveToSuperview(self):
        objc.super(ResponsiveRow, self).viewDidMoveToSuperview()
        self._observe_viewport()
        self.setNeedsLayout_(True)

    def viewDidMoveToWindow(self):
        objc.super(ResponsiveRow, self).viewDidMoveToWindow()
        self._observe_viewport()
        self.setNeedsLayout_(True)

    def responsiveViewportChanged_(self, _notification):
        self.setNeedsLayout_(True)

    def layout(self):
        self._observe_viewport()
        self._reflow(self.bounds().size.width)
        objc.super(ResponsiveRow, self).layout()

    @objc.python_method
    def _observe_viewport(self):
        scroll = self.enclosingScrollView()
        clip = scroll.contentView() if scroll is not None else None
        reference = getattr(self, '_clip_reference', None)
        previous = reference() if reference is not None else None
        if previous == clip:
            return
        centre = AppKit.NSNotificationCenter.defaultCenter()
        centre.removeObserver_name_object_(self, AppKit.NSViewFrameDidChangeNotification, None)
        self._clip_reference = objc.WeakRef(clip) if clip is not None else None
        if clip is not None:
            clip.setPostsFrameChangedNotifications_(True)
            centre.addObserver_selector_name_object_(
                self, 'responsiveViewportChanged:', AppKit.NSViewFrameDidChangeNotification, clip)

    @objc.python_method
    def _reflow(self, width):
        visible = [view for view in self.arrangedSubviews() if not view.isHidden()]
        needed = sum(view.fittingSize().width for view in visible) + self.spacing() * max(0, len(visible) - 1)
        insets = self.edgeInsets()
        needed += insets.left + insets.right
        available = width
        scroll = self.enclosingScrollView()
        if scroll is not None and scroll.contentView().bounds().size.width > 0:
            # These rows can hug their controls; document slack is not padding.
            available = min(available, scroll.contentView().bounds().size.width)
        wide = available <= 0 or needed <= available
        orientation = (AppKit.NSUserInterfaceLayoutOrientationHorizontal if wide
                       else AppKit.NSUserInterfaceLayoutOrientationVertical)
        if self.orientation() != orientation:
            self.setOrientation_(orientation)
        alignment = AppKit.NSLayoutAttributeCenterY if wide else AppKit.NSLayoutAttributeLeading
        if self.alignment() != alignment:
            self.setAlignment_(alignment)


class SideBySide:
    """Two blocks in one stack, beside each other when their minimum widths and gap fit."""

    def __init__(self, first, second, first_minimum, second_minimum, gap=None,
                 beside_alignment=AppKit.NSLayoutAttributeTop):
        self.first = first
        self.beside_alignment = beside_alignment
        self.second = second
        self.first_minimum = first_minimum
        self.second_minimum = second_minimum
        self.gap = theme.tokens.SIDE_BY_SIDE_GAP if gap is None else gap
        self.minimum = first_minimum + second_minimum
        self.view = stack(spacing=self.gap)
        self.view.setAlignment_(AppKit.NSLayoutAttributeWidth)
        self.view.addArrangedSubview_(first)
        self.view.addArrangedSubview_(second)
        for child, minimum in ((first, first_minimum), (second, second_minimum)):
            constraint = child.widthAnchor().constraintGreaterThanOrEqualToConstant_(minimum)
            constraint.setPriority_(AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
            constraint.setActive_(True)
        self.stacked_widths = [child.widthAnchor().constraintEqualToAnchor_(self.view.widthAnchor())
                               for child in (first, second)]
        # A capped button cannot fill a wider row; its cap must not shrink the whole module.
        self.stacked_priorities = [489 if _width_cap(child) is not None else 1000
                                   for child in (first, second)]
        for constraint, priority in zip(self.stacked_widths, self.stacked_priorities):
            constraint.setPriority_(priority)
        AppKit.NSLayoutConstraint.activateConstraints_(self.stacked_widths)
        self.view.setIdentifier_("side-by-side")
        self._beside = False

    def needed(self):
        return self.minimum + self.gap

    def orientation(self):
        return self.view.orientation()

    def bounds(self):
        return self.view.bounds()

    def isHidden(self):
        return self.view.isHidden()

    def update_orientation(self, width=None):
        width = self.view.bounds().size.width if width is None else width
        # A live resize can alternate rounded widths around the breakpoint. Keep the current
        # layout within a 16pt band rather than rebuilding the stack on every pointer step.
        threshold = self.needed() + (-16 if self._beside else 16)
        beside = width >= threshold
        if beside == self._beside:
            return
        self._beside = beside
        # AppKit forbids changing an installed constraint between required and optional.
        # Keep each priority fixed and remove the vertical fills before changing axis.
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.stacked_widths)
        self.view.setOrientation_(
            AppKit.NSUserInterfaceLayoutOrientationHorizontal if beside
            else AppKit.NSUserInterfaceLayoutOrientationVertical
        )
        self.view.setAlignment_(
            self.beside_alignment if beside else AppKit.NSLayoutAttributeWidth
        )
        if not beside:
            AppKit.NSLayoutConstraint.activateConstraints_(self.stacked_widths)


def _width_cap(view):
    for c in view.constraints():
        if (
            c.isActive()
            and c.firstItem() == view
            and c.secondItem() is None
            and c.firstAttribute() == AppKit.NSLayoutAttributeWidth
            and c.relation() == AppKit.NSLayoutRelationLessThanOrEqual
        ):
            return c.constant()
    return None


def available_column_width(view, width):
    scroll = view.enclosingScrollView()
    if scroll is None or scroll.contentView().bounds().size.width <= 0:
        return width
    child, inset = view, 0
    while child != scroll.documentView():
        parent = child.superview()
        if parent is None:
            return width
        inset += max(0, parent.bounds().size.width - child.bounds().size.width)
        child = parent
    return min(width, max(0, scroll.contentView().bounds().size.width - inset))


def add(parent, view, full_width: bool = True):
    """Adds an arranged subview, stretched to the stack's width. NSStackView aligns its children
    but does not stretch them, and a control that stops short of the module edge is the giveaway.
    A child with its own maximum width (a note at the reading width) is as wide as the stack up to
    that maximum. Tied to the stack outright, it fixed its whole column at that width, and through
    the column the window: on 1.5.0 the window could not be made wider than 773 to 837 pt."""
    view = balanced_setting_view(parent, view)
    parent.addArrangedSubview_(view)
    if not full_width:
        return view
    if isinstance(view, _WrappingButton):
        view.widthAnchor().constraintLessThanOrEqualToAnchor_(parent.widthAnchor()).setActive_(True)
        return view
    insets = parent.edgeInsets()
    horizontal = insets.left + insets.right
    cap = _width_cap(view)
    if cap is None:
        fill = view.widthAnchor().constraintEqualToAnchor_constant_(parent.widthAnchor(), -horizontal)
        # Hidden arranged children retain their external constraints. A required fill links their
        # intrinsic minima back into NSWindow's user-resize limit even while detached by the stack.
        fill.setPriority_(objc.getAssociatedObject(view, STACK_FILL_PRIORITY_KEY)
                          or AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
        objc.setAssociatedObject(view, motion.STACK_FILL, fill)
        fill.setActive_(True)
        return view
    view.widthAnchor().constraintLessThanOrEqualToAnchor_constant_(parent.widthAnchor(), -horizontal).setActive_(True)
    # Towards the cap rather than the stack, so the pull never grows with the column. Above the
    # label's own hugging (251), so it fills to the cap; below NSStackView's equal sizing (260),
    # so it cannot unbalance Pairing's two halves.
    reach = next((constraint for constraint in view.constraints()
                  if constraint.firstItem() == view and constraint.secondItem() is None
                  and constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth
                  and constraint.relation() == AppKit.NSLayoutRelationEqual
                  and constraint.priority() == 255), None)
    if reach is None:
        reach = view.widthAnchor().constraintEqualToConstant_(cap)
        reach.setPriority_(255)
    else:
        reach.setConstant_(cap)
    reach.setActive_(True)
    return view


def pin(view, container, insets=(0, 0, 0, 0)):
    if is_card(container):
        insets = tuple(max(value, tokens.CARD_PADDING) for value in insets)
    top, leading, bottom, trailing = insets
    AppKit.NSLayoutConstraint.activateConstraints_([
        view.topAnchor().constraintEqualToAnchor_constant_(container.topAnchor(), top),
        view.leadingAnchor().constraintEqualToAnchor_constant_(container.leadingAnchor(), leading),
        container.bottomAnchor().constraintEqualToAnchor_constant_(view.bottomAnchor(), bottom),
        container.trailingAnchor().constraintEqualToAnchor_constant_(view.trailingAnchor(), trailing),
    ])
    return view


def size(view, width=None, height=None):
    if width is not None:
        view.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
    if height is not None:
        view.heightAnchor().constraintEqualToConstant_(height).setActive_(True)
    return view


def hug(view, priority=AppKit.NSLayoutPriorityRequired, horizontal=True):
    orientation = AppKit.NSLayoutConstraintOrientationHorizontal if horizontal else AppKit.NSLayoutConstraintOrientationVertical
    view.setContentHuggingPriority_forOrientation_(priority, orientation)
    if isinstance(view, AppKit.NSStackView):
        view.setHuggingPriority_forOrientation_(priority, orientation)
    return view


def squeeze(view, priority=AppKit.NSLayoutPriorityDefaultLow):
    view.setContentCompressionResistancePriority_forOrientation_(priority, AppKit.NSLayoutConstraintOrientationHorizontal)
    return view


def box(fill=None, stroke=None, radius=0.0, cls=None):
    view = _autolayout((cls or AppKit.NSView).alloc().init())
    view.setWantsLayer_(True)
    paint(view, fill, stroke, radius)
    return view


def card(fill="panel", stroke="rule", radius=6, cls=None):
    view = box(fill, stroke, radius, cls)
    objc.setAssociatedObject(view, CARD_PADDING_KEY, tokens.CARD_PADDING)
    return view


def embed_card(view):
    """An enclosing card already supplies the border and edge clearance."""
    if not is_card(view):
        return
    paint(view, 'panel', radius=0)
    objc.setAssociatedObject(view, CARD_PADDING_KEY, None)
    for constraint in view.constraints():
        if (constraint.secondItem() is not None
                and (constraint.firstItem() == view or constraint.secondItem() == view)
                and abs(constraint.constant()) == tokens.CARD_PADDING):
            constraint.setConstant_(0)


def paint(view, fill=None, stroke=None, radius=None):
    layer = view.layer()
    theme.tint(layer, background=fill, border=stroke)
    layer.setBorderWidth_(1 if stroke else 0)
    if radius is not None:
        layer.setCornerRadius_(radius)


_paragraph_styles = {}


def _paragraph_style(align, wrap):
    # Immutable copies, one per alignment and wrap: every attributed string used to make its own.
    key = (align, bool(wrap))
    style = _paragraph_styles.get(key)
    if style is None:
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(AppKit.NSTextAlignmentNatural if align is None else align)
        paragraph.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping if wrap else AppKit.NSLineBreakByTruncatingTail)
        style = _paragraph_styles[key] = paragraph.copy()
    return style


_text_sizes = {}


def text_size(text, size, weight=400, mono=False, tracking=0.0, upper=False, align=None, wrap=False, tabular=False):
    """attributed(...).size(), remembered per face: the same titles are measured again on every
    restyle, menu refresh and page build. Ink never changes the size, so it is not part of the key."""
    key = (str(text), size, weight, mono, tracking, upper, align, bool(wrap), bool(tabular),
           theme.mono() if mono else theme.sans())
    measured = _text_sizes.get(key)
    if measured is None:
        if len(_text_sizes) > 8192:
            _text_sizes.clear()
        value = attributed(text, size, weight, "ink", mono, tracking, upper, align, wrap, tabular).size()
        measured = _text_sizes[key] = (value.width, value.height)
    return measured


def text_width(text, size, weight=400, **options):
    return text_size(text, size, weight, **options)[0]


def attributed(text, size, weight=400, ink="ink", mono=False, tracking=0.0, upper=False, align=None, wrap=False,
               tabular=False):
    paragraph = _paragraph_style(align, wrap)
    face = theme.mono_font(size, weight) if mono else theme.font(size, weight, tabular=tabular)
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(
        i18n.upper(text) if upper else text,
        macos_compat.native_dictionary({
            AppKit.NSFontAttributeName: face,
            AppKit.NSForegroundColorAttributeName: theme.colour(ink),
            AppKit.NSKernAttributeName: size * tracking,
            AppKit.NSParagraphStyleAttributeName: paragraph,
        }),
    )


def _update_full_text_metadata(view, text, previous):
    if view.toolTip() in (None, previous):
        view.setToolTip_(text)
    if view.accessibilityLabel() in (None, "", previous):
        view.setAccessibilityLabel_(text)


class _PreviewCaption(AppKit.NSView):
    text = None

    @objc.python_method
    def setAttributedStringValue_(self, text):
        self.text = text
        self.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
        self.setAccessibilityLabel_(text.string())
        self.setNeedsDisplay_(True)

    @objc.python_method
    def attributedStringValue(self):
        return self.text

    def isAccessibilityElement(self):
        return True

    def drawRect_(self, _rect):
        self.text.drawInRect_(self.bounds())

    @objc.python_method
    def refresh_fonts(self):
        updated = theme.refaced_attributed(self.text)
        if updated is not None:
            self.setAttributedStringValue_(updated)


class _WrappingLabel(AppKit.NSTextField):
    _wrap_measurement = None

    def intrinsicContentSize(self):
        cell, bounds = self.cell(), self.bounds()
        width = cell.drawingRectForBounds_(bounds).size.width
        if width <= 0:
            return objc.super(_WrappingLabel, self).intrinsicContentSize()
        # A palette change invalidates AppKit's intrinsic sizes even though the text metrics stay put.
        text = self.attributedStringValue()
        key = (width, bounds.size.width, cell, text)
        cached = self._wrap_measurement
        if cached is not None and cached[0] == key:
            return cached[1]
        natural = objc.super(_WrappingLabel, self).intrinsicContentSize()
        measured = text.boundingRectWithSize_options_((width, 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
        # Not natural.height: that follows the frame height last given, snapped to the zoomed pixel
        # grid, so at some widths it flipped on every constraints pass until AppKit stopped the app.
        cell_size = cell.cellSizeForBounds_(((0, 0), (bounds.size.width, 10000)))
        height = max(math.ceil(cell_size.height), math.ceil(measured.size.height))
        size = AppKit.NSMakeSize(natural.width, height)
        self._wrap_measurement = key, size
        return size

    def setFrameSize_(self, size):
        changed = size.width != self.bounds().size.width
        objc.super(_WrappingLabel, self).setFrameSize_(size)
        if changed:
            self.invalidateIntrinsicContentSize()


class _BadgeCell(AppKit.NSTextFieldCell):
    def drawInteriorWithFrame_inView_(self, frame, view):
        text = self.attributedStringValue()
        bounds = view.bounds()
        if self.wraps():
            setter = CoreText.CTFramesetterCreateWithAttributedString(text)
            path = Quartz.CGPathCreateWithRect(((0, 0), (max(1, frame.size.width), 10000)), None)
            layout = CoreText.CTFramesetterCreateFrame(setter, (0, 0), path, None)
            lines = CoreText.CTFrameGetLines(layout)
            origins = CoreText.CTFrameGetLineOrigins(layout, (0, len(lines)), None)
        else:
            lines = [CoreText.CTLineCreateWithAttributedString(text)]
            origins = [AppKit.NSMakePoint(0, 0)]
        if not lines:
            return
        inks = [CoreText.CTLineGetBoundsWithOptions(line, CoreText.kCTLineBoundsUseGlyphPathBounds)
                for line in lines]
        low = min(origin.y + ink.origin.y for origin, ink in zip(origins, inks))
        high = max(origin.y + AppKit.NSMaxY(ink) for origin, ink in zip(origins, inks))
        shift = (bounds.size.height - (high - low)) / 2 - low
        context = AppKit.NSGraphicsContext.currentContext().CGContext()
        Quartz.CGContextSaveGState(context)
        if view.isFlipped():
            Quartz.CGContextTranslateCTM(context, 0, bounds.size.height)
            Quartz.CGContextScaleCTM(context, 1, -1)
        Quartz.CGContextSetTextMatrix(context, Quartz.CGAffineTransformIdentity)
        # Fractional baselines gave 1x raster ink unequal opposing insets.
        scale = abs(Quartz.CGContextGetCTM(context).d)
        for line, origin, ink in zip(lines, origins, inks):
            Quartz.CGContextSetTextPosition(context,
                (bounds.size.width - ink.size.width) / 2 - ink.origin.x,
                round((origin.y + shift) * scale) / scale)
            CoreText.CTLineDraw(line, context)
        Quartz.CGContextRestoreGState(context)


def centre_badge_text(label):
    """Centre the glyph ink; native line boxes reserve unequal ascender/descender space."""
    text = label.view.attributedStringValue()
    cell = _BadgeCell.alloc().initTextCell_('')
    cell.setBordered_(False)
    cell.setBezeled_(False)
    cell.setDrawsBackground_(False)
    cell.setEditable_(False)
    cell.setSelectable_(False)
    cell.setWraps_(label.wrap)
    cell.setScrollable_(not label.wrap)
    label.view.setCell_(cell)
    label.view.setAttributedStringValue_(text)


class Label:
    """A label that keeps its style, so the text, colour or size can change without restating it.
    NSFont has no letter spacing, so tracking is NSKern in the attributed string."""

    def __init__(self, text="", size=None, weight=400, ink="ink", wrap=False, mono=False, tracking=0.0,
                 upper=False, align=None, preview=False, tabular=False, view_cls=None):
        self.text = text
        self.size = size or theme.TYPE["body"]
        self.weight = weight
        self.ink = ink
        self.wrap = wrap
        self.mono = mono
        self.tracking = tracking
        self.upper = upper
        self.align = align
        self.tabular = tabular
        self._metadata_text = ""
        self._cell_layout = None
        if view_cls is not None:
            maker = view_cls.wrappingLabelWithString_ if wrap else view_cls.labelWithString_
        else:
            maker = _WrappingLabel.wrappingLabelWithString_ if wrap else AppKit.NSTextField.labelWithString_
        self.view = _autolayout(_PreviewCaption.alloc().init() if preview else maker(""))
        if wrap and not preview:
            # The empty string's frame is a few points wide. Measured at that width, the first
            # solve laid every new label out a glyph a line before Auto Layout gave it its width.
            self.view.setFrameSize_(AppKit.NSMakeSize(0, self.view.frame().size.height))
        if not preview:
            # wrappingLabelWithString makes a selectable field. A click on one, inside a segment,
            # tile or switch, opened the field editor: I-beam, selected text, and the label redrawn
            # in the editor's own size, alignment and ink.
            self.view.setSelectable_(False)
        if wrap:
            squeeze(self.view)
        self._render()

    def set(self, text=None, ink=None, size=None, weight=None, mono=None):
        changed = False
        for name, value in (("text", text), ("ink", ink), ("size", size), ("weight", weight), ("mono", mono)):
            if value is not None and value != getattr(self, name):
                setattr(self, name, value)
                changed = True
        if changed:
            self._render()
            pill = getattr(self, "status_pill", None)
            if pill is not None:
                pill.refresh()

    def _render(self):
        text = self.text
        self.view.setAttributedStringValue_(attributed(
            text, self.size, self.weight, self.ink, self.mono, self.tracking,
            self.upper, self.align, self.wrap, self.tabular
        ))
        if not self.wrap:
            _update_full_text_metadata(self.view, text, self._metadata_text)
            self._metadata_text = text
        owner = self._cell_layout() if self._cell_layout is not None else None
        if owner is not None:
            owner.refresh()

        refresh = objc.getAssociatedObject(self.view, CONTENT_REFRESH_KEY)
        callback = refresh() if refresh is not None else None
        if callback is not None:
            # Status-label subclasses update their hidden state after rendering their text.
            AppHelper.callAfter(callback)


def label(text, size=None, weight=400, ink="ink", wrap=False, mono=False):
    return Label(text, size, weight, ink, wrap, mono).view


def eyebrow(text, ink="ink_3"):
    return Label(text, theme.TYPE["eyebrow"], 700, ink, wrap=True, tracking=theme.TRACKING["eyebrow"], upper=True).view


class AlphaBadge:
    """Marks one surface new in Beamer 1.6 (`surface` is its core.alpha id): the eyebrow's tracked
    capitals in amber inside a hairline amber outline. Amber, not signal, because signal means live;
    the outline, not a fill, so it stays quieter than the title beside it."""

    def __init__(self, surface):
        self.surface = surface
        self.view = box(stroke="amber", radius=theme.RADIUS["field"])
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityStaticTextRole)
        self.view.setAccessibilityLabel_(tr(core_alpha.label(surface)))
        self.view.setAccessibilityHelp_(tr(core_alpha.tip(surface)))
        self.view.setAccessibilityIdentifier_(f"alpha:{surface}")
        self.view.setToolTip_(tr(core_alpha.tip(surface)))
        self.words = Label(tr(core_alpha.label(surface)), theme.TYPE["readout_key"], 700, ink="amber",
                           tracking=theme.TRACKING["readout_key"], upper=True)
        centre_badge_text(self.words)
        self.view.addSubview_(self.words.view)
        pin(self.words.view, self.view, (2, 6, 2, 6))
        hug(self.words.view)
        hug(self.view)
        self.view.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationHorizontal)
        self.words.view.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationHorizontal)


def with_alpha(view, surface):
    """`view` with the Alpha mark after it on one line, in an alpha build; `view` itself otherwise.
    The title takes the spare width and wraps or truncates first, so the mark is never what the
    narrowest window squeezes out."""
    if not core_alpha.marked(surface):
        return view
    line = stack(vertical=False, spacing=8)
    line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
    # The title hugs its text and the spare width goes to a spacer after the mark, so the mark sits
    # beside the words; the title still gives way first when the line is too narrow for both.
    line.addArrangedSubview_(squeeze(hug(view, 260)))
    line.addArrangedSubview_(AlphaBadge(surface).view)
    spacer = squeeze(hug(box(), 1), 1)
    line.addArrangedSubview_(spacer)
    return line


class _Note(Label):
    def _render(self):
        was_empty = not getattr(self, '_previous_note_text', '')
        super()._render()
        objc.setAssociatedObject(self.view, EMPTY_NOTE_KEY, not bool(self.text))
        if not self.text:
            self.view.setHidden_(True)
        elif was_empty:
            self.view.setHidden_(False)
        self._previous_note_text = self.text


def note(text="", ink="ink_2", align=None, reading=True, setting_note=False):
    """`reading=False` for a note beside a control in a row: capped there, nothing could take the
    row's spare width, and the row, its module and the page column stopped at note plus control."""
    label = _Note(text, theme.TYPE["note"], ink=ink, wrap=True, align=align)
    label.view.setFont_(theme.font(theme.TYPE["note"]))
    if setting_note:
        objc.setAssociatedObject(label.view, SETTING_NOTE_KEY, True)
    if reading:
        label.view.widthAnchor().constraintLessThanOrEqualToConstant_(theme.READING_WIDTH).setActive_(True)
    return label


class SameMarker:
    """The source and local-change state for one Same on all machines group."""

    def __init__(self, undo):
        self.view = stack(spacing=4)
        self.row = ResponsiveRow.alloc().init()
        self.row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        self.row.setSpacing_(8)
        self.row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.chip = box("panel", "rule", theme.RADIUS["field"])
        self.dot = box("signal", radius=3)
        size(self.dot, 6, 6)
        self.words = Label("", theme.TYPE["small"], 600, ink="ink")
        chip_line = stack(vertical=False, spacing=5)
        chip_line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        chip_line.addArrangedSubview_(self.dot)
        chip_line.addArrangedSubview_(self.words.view)
        self.chip.addSubview_(chip_line)
        pin(chip_line, self.chip, (3, 7, 3, 7))
        hug(self.chip)
        self.detail = note("", reading=False)
        squeeze(self.detail.view)
        self.undo_button = action_button(tr("Undo"), undo, style="quiet", scale="small", single_line=True)
        hug(self.undo_button.view)
        for view in (self.chip, self.detail.view, self.undo_button.view):
            self.row.addArrangedSubview_(view)
        add(self.view, self.row)
        self._state = None
        self.set("off", "crossing", "", "", "mac", False)

    def set(self, state, group, name, machines, platform, just_now=False):
        from core import settings_sync

        chip, detail = settings_sync.marker(state, group, name, machines, platform, just_now)
        self._state = state
        self.words.set(chip)
        self.detail.set(detail)
        visible_chip = bool(chip)
        self.chip.setHidden_(not visible_chip)
        self.dot.setHidden_(state != "following")
        paint(self.chip, "signal_dim" if state == "following" else "panel", "rule", theme.RADIUS["field"])
        self.words.set(ink="ink")
        self.undo_button.set_title(tr("Undo shared name changes" if group == "names" else "Undo"))
        self.undo_button.view.setHidden_(not (state == "here" and just_now))


def hairline():
    rule = box("rule")
    rule.setIdentifier_("hairline")
    rule.heightAnchor().constraintEqualToConstant_(1).setActive_(True)
    return rule


class Module:
    """One panel in a rack: padded body stack on `panel`. The module is only as tall as its content
    wants, but a rack may stretch it to match the tallest neighbour in its row."""

    def __init__(self, spacing=tokens.MODULE_CONTENT_GAP):
        self.view = card()
        self.body = stack(spacing=spacing)
        self.view.addSubview_(self.body)
        vertical, horizontal = tokens.MODULE_PADDING
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.body.topAnchor().constraintEqualToAnchor_constant_(self.view.topAnchor(), vertical),
            self.body.leadingAnchor().constraintEqualToAnchor_constant_(self.view.leadingAnchor(), horizontal),
            self.view.trailingAnchor().constraintEqualToAnchor_constant_(self.body.trailingAnchor(), horizontal),
            self.view.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(self.body.bottomAnchor(), horizontal),
        ])
        collapse = self.view.heightAnchor().constraintEqualToConstant_(0)
        collapse.setPriority_(AppKit.NSLayoutPriorityFittingSizeCompression)
        collapse.setActive_(True)

    def add(self, view, full_width=True):
        if view_metadata(view).get('segmented_owner') is not None:
            view = field_row(None, view)[0]
        return add(self.body, view, full_width)




def grid(views, columns):
    """Views in equal columns on the `rule` colour, 1pt apart inside a 1pt border, each row as tall
    as its tallest view."""
    frame = box("rule")
    rows = _autolayout(_ResponsiveView.alloc().init())
    for view in views:
        rows.addSubview_(view)
    rows.owner = FormGrid(rows, views, columns)
    rows.owner.arrange(600)
    frame.addSubview_(rows)
    pin(rows, frame, (1, 1, 1, 1))
    return frame


class FormGrid:
    def __init__(self, view, cells, columns):
        self.view, self.cells, self.columns = view, list(cells), columns
        self.constraints, self.count = [], None

    def arrange(self, width):
        # A cell under about 100 pt cannot hold its caption and value, so a wide grid folds into
        # fewer columns at the narrowest windows rather than squeeze every cell.
        count = 1 if width < 350 else self.columns if width >= 100 * self.columns else max(2, int(width // 100))
        if self.count == count:
            return
        self.count = count
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.constraints)
        constraints, previous = [], None
        for start in range(0, len(self.cells), count):
            row = self.cells[start:start + count]
            for index, cell in enumerate(row):
                constraints.extend([
                    cell.topAnchor().constraintEqualToAnchor_constant_(previous.bottomAnchor() if previous else self.view.topAnchor(), 1 if previous else 0),
                    cell.leadingAnchor().constraintEqualToAnchor_constant_(self.view.leadingAnchor() if index == 0 else row[index-1].trailingAnchor(), 0 if index == 0 else 1),
                    cell.heightAnchor().constraintEqualToAnchor_(row[0].heightAnchor()),
                ])
                # The last cell of a short row runs to the edge: an empty slot would show the
                # grid's `rule` ground as an odd grey cell.
                if index == len(row) - 1 and len(row) < count:
                    constraints.append(cell.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()))
                else:
                    constraints.append(cell.widthAnchor().constraintEqualToAnchor_multiplier_constant_(self.view.widthAnchor(), 1/count, -(count-1)/count))
            previous = row[0]
        constraints.append(self.view.bottomAnchor().constraintEqualToAnchor_(previous.bottomAnchor()))
        self.constraints = constraints
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


def flipped(cls):
    return _autolayout(cls.alloc().init())


class Figure:
    """A figure and its unit as one attributed string. Two labels in a baseline-aligned stack
    let the smaller unit drift below the figure once the row is squeezed; one string cannot."""

    def __init__(self, text, size, unit="", unit_size=None, tracking=0.0, ink="ink", mono=True):
        self.text, self.size, self.unit, self.ink, self.tracking = text, size, unit, ink, tracking
        self.mono = mono
        self.unit_size = unit_size or theme.TYPE["small"]
        self._metadata_text = ""
        self.view = squeeze(_autolayout(AppKit.NSTextField.labelWithString_("")))
        self._render()

    def set(self, text=None, ink=None, size=None):
        changed = False
        for name, value in (("text", text), ("ink", ink), ("size", size)):
            if value is not None and value != getattr(self, name):
                setattr(self, name, value)
                changed = True
        if changed:
            self._render()

    def _render(self):
        text = self.text + (" " + self.unit if self.unit else "")
        string = AppKit.NSMutableAttributedString.alloc().initWithAttributedString_(
            attributed(self.text, self.size, ink=self.ink, mono=self.mono, tracking=self.tracking)
        )
        if self.unit:
            string.appendAttributedString_(attributed(" " + self.unit, self.unit_size, ink="ink_3", mono=True))
        self.view.setAttributedStringValue_(string)
        _update_full_text_metadata(self.view, text, self._metadata_text)
        self._metadata_text = text


class Readout:
    """A figure in a `ground` well: the tracked key, the value in mono with its unit, then a footer
    such as a spark strip or a scale, kept at the bottom whatever the well's height. `sizes` is the
    value's size at the wide and the narrow grid."""

    def __init__(self, key, unit, footer, sizes=None):
        self.sizes = sizes or (theme.TYPE["readout"], theme.TYPE["readout_narrow"])
        self.view = box("ground")
        column = stack(spacing=6)
        column.setDistribution_(AppKit.NSStackViewDistributionEqualSpacing)
        add(column, Label(key, theme.TYPE["readout_key"], 700, "ink_3", tracking=theme.TRACKING["readout_key"], upper=True).view)
        self.value = Figure("—", self.sizes[0], unit, tracking=theme.TIGHT["readout"])
        add(column, self.value.view)
        add(column, footer)
        self.view.addSubview_(column)
        pin(column, self.view, (9, 10, 8, 10))

    def set_narrow(self, narrow):
        self.value.set(size=self.sizes[1 if narrow else 0])


class LED:
    def __init__(self, diameter=8.0):
        self.view = size(box(), diameter, diameter)
        self.view.layer().setMasksToBounds_(False)
        # The lamp is a sublayer, not the view's own layer: AppKit clears a backing layer's shadow
        # when the window's appearance changes, which would put the glow out on a palette switch.
        self.lamp = Quartz.CALayer.layer()
        self.lamp.setFrame_(((0, 0), (diameter, diameter)))
        self.lamp.setCornerRadius_(diameter / 2)
        self.view.layer().addSublayer_(self.lamp)
        self.tone = None
        self.blink = False
        self.set("off")

    def set(self, tone, blink=False):
        if (tone, blink) == (self.tone, self.blink):
            return
        self.tone, self.blink = tone, blink
        layer = self.lamp
        theme.tint(layer, background=tone, shadow="signal")
        glow = tone == "signal"
        layer.setShadowOffset_((0, 0))
        layer.setShadowRadius_(4 if glow else 0)
        layer.setShadowOpacity_(0.55 if glow else 0)
        layer.removeAnimationForKey_("blink")
        if blink:
            animation = Quartz.CABasicAnimation.animationWithKeyPath_("opacity")
            animation.setFromValue_(1.0)
            animation.setToValue_(0.25)
            animation.setDuration_(0.55)
            animation.setAutoreverses_(True)
            animation.setRepeatCount_(float("inf"))
            layer.addAnimation_forKey_(animation, "blink")


_NAVIGATION_KEYS = {"\t", "\x19", 
    AppKit.NSLeftArrowFunctionKey, AppKit.NSRightArrowFunctionKey,
    AppKit.NSUpArrowFunctionKey, AppKit.NSDownArrowFunctionKey}


def is_navigation_key(event):
    """Tab, Shift-Tab and the arrows turn focus rings on (spec section 6). Any other key, a
    shortcut included, leaves them as the last click left them: off."""
    keys = event.charactersIgnoringModifiers()
    return (bool(keys) and keys[0] in _NAVIGATION_KEYS
            and not event.modifierFlags() & AppKit.NSEventModifierFlagCommand)


def keyboard_focus_visible(view):
    window = view.window()
    return (window is not None and window.firstResponder() == view
            and bool(getattr(window, 'keyboard_navigation', False)))


def set_keyboard_navigation(window, enabled):
    """Update keyboard_navigation on windows that track focus-ring mode; plain NSPanels do not."""
    if window is not None and hasattr(window, "keyboard_navigation"):
        window.keyboard_navigation = bool(enabled)


class Pressable(AppKit.NSView):
    """A view that acts on a click or Space, the base for every custom control here. A focus ring in
    `signal` is drawn as its own sublayer, outside the view unless `ring_inset` says inside."""

    # Missing Python attributes on an NSView fall through to expensive Objective-C lookup.
    ring = None
    ring_owner = None
    selection_mark = None
    selection_check = None
    tile_content = None
    ring_inset = -3.0
    pointer_cursor = False
    selection_size = 16
    _cell_layout = None
    tile_selected = None
    tile_hovered = False

    @objc.python_method
    def set_tile_state(self, selected=None, hovered=None):
        if selected is not None:
            self.tile_selected = selected
        if hovered is not None:
            self.tile_hovered = hovered
        if self.tile_selected is None:
            return
        layer = self.layer()
        theme.tint(layer, background="tile_hover" if self.tile_hovered else "ground",
                   border="signal" if self.tile_selected else ("ink", .18) if self.tile_hovered else "rule")
        layer.setBorderWidth_(2 if self.tile_selected else 1)

    @objc.python_method
    def refresh_colours(self):
        self.set_tile_state()

    @objc.python_method
    def add_selection_mark(self):
        mark = Quartz.CAShapeLayer.layer()
        mark.setPath_(Quartz.CGPathCreateWithEllipseInRect(((0, 0), (self.selection_size, self.selection_size)), None))
        mark.setHidden_(True)
        frame = ((self.bounds().size.width - 24, self.bounds().size.height - 24),
                 (self.selection_size, self.selection_size))
        mark.setFrame_(frame)
        mark.setAutoresizingMask_(Quartz.kCALayerMinXMargin | Quartz.kCALayerMinYMargin)
        mark.setActions_({"bounds": AppKit.NSNull.null(), "position": AppKit.NSNull.null()})
        self.layer().addSublayer_(mark)
        self.selection_mark = mark
        check = Quartz.CAShapeLayer.layer()
        path = Quartz.CGPathCreateMutable()
        # The tile's layer is unflipped: y runs up, so the tick's foot is its lowest y.
        Quartz.CGPathMoveToPoint(path, None, 3.5, 8)
        Quartz.CGPathAddLineToPoint(path, None, 6.5, 5.5)
        Quartz.CGPathAddLineToPoint(path, None, 12.5, 12)
        check.setPath_(path)
        check.setFillColor_(None)
        check.setLineWidth_(2)
        check.setLineCap_(Quartz.kCALineCapRound)
        check.setLineJoin_(Quartz.kCALineJoinRound)
        check.setHidden_(True)
        check.setFrame_(frame)
        check.setAutoresizingMask_(Quartz.kCALayerMinXMargin | Quartz.kCALayerMinYMargin)
        check.setActions_({"bounds": AppKit.NSNull.null(), "position": AppKit.NSNull.null()})
        self.layer().addSublayer_(check)
        self.selection_check = check

    @objc.python_method
    def show_selection_mark(self, selected):
        self.selection_mark.setHidden_(not selected)
        self.selection_check.setHidden_(not selected)
        if selected:
            # The preview and captions are subviews added after the mark, so their layers sit
            # above it; zPosition would lift it on screen but not in renderInContext.
            self.layer().addSublayer_(self.selection_mark)
            self.layer().addSublayer_(self.selection_check)
        theme.tint(self.selection_mark, fill='signal')
        theme.tint(self.selection_check, stroke='ground')
        self.setNeedsLayout_(True)
        owner = self._cell_layout() if self._cell_layout is not None else None
        if owner is not None:
            owner.selected = bool(selected)
            owner.refresh()

    def acceptsFirstResponder(self):
        return getattr(self, "enabled", True) and getattr(self, "callback", None) is not None

    def acceptsFirstMouse_(self, _event):
        return True

    def hitTest_(self, point):
        hit = objc.super(Pressable, self).hitTest_(point)
        if hit is None or hit is self:
            return hit
        node = hit
        while node is not None and node is not self:
            if isinstance(node, (Pressable, _RulerView)):
                return hit
            if isinstance(node, AppKit.NSTextField):
                if node.isEditable() or node.isSelectable():
                    return hit
            elif isinstance(node, AppKit.NSControl):
                return hit
            else:
                for cls in type(node).__mro__:
                    if cls is AppKit.NSView:
                        break
                    if "mouseDown_" in cls.__dict__:
                        return hit
            node = node.superview()
        return self

    def mouseDown_(self, _event):
        if self.window() is not None:
            set_keyboard_navigation(self.window(), False)
            self._ring(False)

    def mouseUp_(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        if AppKit.NSPointInRect(point, self.bounds()):
            self.press()

    def keyDown_(self, event):
        if self.window() is not None and is_navigation_key(event):
            set_keyboard_navigation(self.window(), True)
        if event.charactersIgnoringModifiers() in (" ", "\r"):
            self.press()
        else:
            objc.super(Pressable, self).keyDown_(event)

    def accessibilityPerformPress(self):
        if not getattr(self, "enabled", True) or getattr(self, "callback", None) is None:
            return False
        self.press()
        return True

    def isAccessibilityElement(self):
        return True

    def isAccessibilityEnabled(self):
        return bool(getattr(self, "enabled", True))

    @objc.python_method
    def press(self):
        if getattr(self, "enabled", True) and getattr(self, "callback", None) is not None:
            self.callback()

    def becomeFirstResponder(self):
        self.scrollRectToVisible_(self.bounds())
        self._ring(True)
        return True

    def resignFirstResponder(self):
        self._ring(False)
        return True

    def resetCursorRects(self):
        # A pointing hand is for the one Pressable that opens something outside the app (the
        # sidebar's link back); every other one is a control, which macOS leaves as the arrow.
        if getattr(self, "pointer_cursor", False):
            self.addCursorRect_cursor_(self.bounds(), AppKit.NSCursor.pointingHandCursor())

    @objc.python_method
    def _ring(self, on):
        window = self.window()
        on = on and (window is None or getattr(window, 'keyboard_navigation', False))
        sidebar = getattr(self, 'sidebar_owner', None)
        if sidebar is not None:
            on = on and sidebar.rows[sidebar.selected][1] == self
        if getattr(self, "ring", None) is None:
            self.setWantsLayer_(True)
            ring = Quartz.CALayer.layer()
            ring.setCornerRadius_(self.layer().cornerRadius() + 2)
            highlight_style.paint_focus(ring, self.bounds(), self.ring_inset)
            ring.setAutoresizingMask_(Quartz.kCALayerWidthSizable | Quartz.kCALayerHeightSizable)
            ring.setActions_({"bounds": AppKit.NSNull.null(), "position": AppKit.NSNull.null()})
            self.layer().addSublayer_(ring)
            self.ring = ring
            self.setNeedsLayout_(True)
        self.ring.setHidden_(not on)
        owner = self._cell_layout() if self._cell_layout is not None else None
        if owner is not None:
            self.ring.setAutoresizingMask_(0)
            owner.set_ring(self.ring, self.ring_inset)


class _LayoutPressable(Pressable):
    def layout(self):
        objc.super(_LayoutPressable, self).layout()
        content = getattr(self, 'tile_content', None)
        if content is not None:
            if hasattr(content, "preview"):
                content.arrange(self.bounds().size, selected=not self.selection_mark.isHidden())
            else:
                content.arrange(self.bounds().size)
        ring = getattr(self, "ring", None)
        if ring is not None:
            inset = getattr(self, "ring_inset", -3.0)
            ring.setFrame_(highlight_style.focus_frame(self.bounds(), inset))
        mark = getattr(self, 'selection_mark', None)
        if mark is not None and not mark.isHidden():
            content = getattr(self, 'tile_content', None)
            if content is not None and hasattr(content, "preview"):
                name_frame = content.name.view.frame()
                frame = ((8, name_frame.origin.y + (name_frame.size.height - self.selection_size) / 2),
                         (self.selection_size, self.selection_size))
            else:
                frame = ((self.bounds().size.width - 24, self.bounds().size.height - 24),
                         (self.selection_size, self.selection_size))
            mark.setFrame_(frame)
            self.selection_check.setFrame_(frame)
        elif getattr(self, 'tile_content', None) is not None and hasattr(self.tile_content, "preview"):
            self.tile_content.arrange(self.bounds().size, selected=False)
        owner = getattr(self, "ring_owner", None)
        if owner is not None:
            owner.follow(self)


class _StatePressable(_LayoutPressable):
    hovered = False
    pressed = False
    selected = False
    resting_fill = None
    selected_fill = "signal_dim"
    tracking_area = None

    def updateTrackingAreas(self):
        objc.super(_StatePressable, self).updateTrackingAreas()
        if self.tracking_area is None:
            self.tracking_area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(), AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveInKeyWindow
                | AppKit.NSTrackingInVisibleRect, self, None)
            self.addTrackingArea_(self.tracking_area)

    @objc.python_method
    def refresh_colours(self):
        state = "pressed" if self.pressed else "hover" if self.hovered else None
        highlight_style.paint_fill(
            self.layer(), state if self.enabled else None, rest=self.resting_fill,
            selected=self.selected, selection=self.selected_fill,
        )

    @objc.python_method
    def set_hovered(self, hovered):
        self.hovered = bool(hovered)
        self.refresh_colours()

    def mouseEntered_(self, _event):
        self.set_hovered(True)

    def mouseExited_(self, _event):
        self.pressed = False
        self.set_hovered(False)

    def mouseDown_(self, event):
        objc.super(_StatePressable, self).mouseDown_(event)
        self.pressed = True
        self.refresh_colours()

    def mouseDragged_(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        self.pressed = AppKit.NSPointInRect(point, self.bounds())
        self.set_hovered(self.pressed)

    def mouseUp_(self, event):
        self.pressed = False
        self.refresh_colours()
        objc.super(_StatePressable, self).mouseUp_(event)


def pressable(callback, fill=None, stroke=None, radius=0.0, role=AppKit.NSAccessibilityButtonRole,
              cls=_LayoutPressable):
    view = box(fill, stroke, radius, cls=cls)
    view.callback = callback
    view.enabled = True
    view.setAccessibilityRole_(role)
    return view


class _WrappingButton(AppKit.NSButton):
    ring = None
    ring_inset = -3.0
    # The Button that styles this view, as a weak reference; a class default so a plain lookup
    # never costs PyObjC a selector search.
    button_ref = None

    @objc.python_method
    def refresh_fonts(self):
        # theme.refresh_fonts refaces the title but not the width constraints Button measured from
        # it, so a wider face (High legibility) clipped the title in the old width (#82).
        owner = self.button_ref() if self.button_ref is not None else None
        if owner is not None:
            owner._restyle()

    def intrinsicContentSize(self):
        title = self.attributedTitle()
        natural_width = min(
            getattr(self, "button_cap", 240),
            max(64, getattr(self, "button_min_width", 0), math.ceil(title.size().width) + 24),
        )
        minimum_height = getattr(self, "button_height", 28)
        if self.cell().usesSingleLineMode():
            return AppKit.NSMakeSize(natural_width, minimum_height)
        width = self.bounds().size.width or natural_width
        ink = title.boundingRectWithSize_options_(
            (max(1, width - 24), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
        return AppKit.NSMakeSize(natural_width, max(minimum_height, math.ceil(ink.size.height) + 12))

    def setFrameSize_(self, size):
        changed = size.width != self.bounds().size.width
        objc.super(_WrappingButton, self).setFrameSize_(size)
        if changed:
            self.invalidateIntrinsicContentSize()

    @objc.python_method
    def _focus_ring_rect(self):
        bounds = self.bounds()
        if getattr(self, "button_style", "plain") not in ("link", "disclosure"):
            return highlight_style.focus_frame(bounds, self.ring_inset)
        title = self.attributedTitle()
        text_size = title.size()
        if not self.cell().usesSingleLineMode() and bounds.size.width > 0:
            measured = title.boundingRectWithSize_options_(
                (max(1, bounds.size.width), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin).size
            text_width = min(bounds.size.width, math.ceil(measured.width))
            text_height = math.ceil(measured.height)
        else:
            text_width = min(bounds.size.width, math.ceil(text_size.width))
            text_height = math.ceil(text_size.height)
        align = getattr(self, "button_alignment", AppKit.NSTextAlignmentCenter)
        if align == AppKit.NSTextAlignmentRight:
            x = bounds.size.width - text_width
        elif align == AppKit.NSTextAlignmentLeft:
            x = 0.0
        else:
            x = (bounds.size.width - text_width) / 2.0
        y = (bounds.size.height - text_height) / 2.0
        pad_x = highlight_style.HORIZONTAL
        pad_y = highlight_style.VERTICAL + 2
        return AppKit.NSMakeRect(x - pad_x, y - pad_y, text_width + 2 * pad_x, text_height + 2 * pad_y)

    @objc.python_method
    def _ring(self, on):
        window = self.window()
        on = bool(on) and (window is None or getattr(window, "keyboard_navigation", False))
        if getattr(self, "ring", None) is None:
            self.setWantsLayer_(True)
            layer = self.layer()
            if layer is None:
                return
            layer.setMasksToBounds_(False)
            ring = Quartz.CALayer.layer()
            ring.setCornerRadius_((layer.cornerRadius() or tokens.RADIUS["button"]) + 2)
            theme.tint(ring, border="signal")
            ring.setBorderWidth_(highlight_style.FOCUS_WIDTH)
            ring.setFrame_(self._focus_ring_rect())
            ring.setActions_({"bounds": AppKit.NSNull.null(), "position": AppKit.NSNull.null()})
            layer.addSublayer_(ring)
            self.ring = ring
        else:
            self.ring.setFrame_(self._focus_ring_rect())
        self.ring.setHidden_(not on)

    def becomeFirstResponder(self):
        accepted = objc.super(_WrappingButton, self).becomeFirstResponder()
        if accepted:
            self._ring(True)
        return accepted

    def resignFirstResponder(self):
        resigned = objc.super(_WrappingButton, self).resignFirstResponder()
        if resigned:
            self._ring(False)
        return resigned

    def mouseDown_(self, event):
        if self.window() is not None:
            set_keyboard_navigation(self.window(), False)
            self._ring(False)
        objc.super(_WrappingButton, self).mouseDown_(event)

    def layout(self):
        objc.super(_WrappingButton, self).layout()
        if self.ring is not None:
            self.ring.setFrame_(self._focus_ring_rect())

    def focusRingMaskBounds(self):
        return self._focus_ring_rect()

    def drawFocusRingMask(self):
        rect = self._focus_ring_rect()
        radius = (self.layer().cornerRadius() if self.layer() is not None else tokens.RADIUS["button"]) + 2
        AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius).fill()

    def setAccessibilityLabel_(self, label):
        objc.super(_WrappingButton, self).setAccessibilityLabel_(label)
        cell = self.cell()
        if cell is not None:
            cell.setAccessibilityLabel_(self.accessibilityLabel())


class Button:
    """A Vernier button. Wraps NSButton rather than subclassing it: its width is recomputed from the
    rendered title on every change, and an AppKit object has nowhere to keep that constraint.
    Styles are `plain` (well, edge border), `primary` (ink) and `live` (signal)."""

    HEIGHTS = {"small": 24, "regular": 28, "big": 28}

    def __init__(self, title, target, action, style="plain", scale="regular", full_width=False,
                 single_line=False, cap=240, text_alignment=AppKit.NSTextAlignmentCenter, min_width=0):
        # `cap` is the widest the button grows before its title wraps. A title within 24 points of
        # the cap draws on one line but is measured as two, so a row of links with titles either
        # side of it came out at two heights; such a row takes a cap all its titles clear.
        self.cap = max(cap, min_width)
        self.min_width = max(0, math.ceil(min_width))
        self.text_alignment = text_alignment
        # Not buttonWithTitle_target_action_, which measures the title to give the button a size of
        # its own, six times the work, before any of the style below is set.
        self.view = _autolayout(_WrappingButton.alloc().initWithFrame_(((0, 0), (0, 0))))
        self.view.setButtonType_(AppKit.NSButtonTypeMomentaryPushIn)
        self.view.cell().setImageScaling_(AppKit.NSImageScaleProportionallyDown)
        self.view.setTitle_(title)
        self.view.setTarget_(target)
        self.view.setAction_(action)
        self.view.button_ref = weakref.ref(self)
        self.view.button_cap = self.cap
        self.view.button_min_width = self.min_width
        self.view.button_height = self.HEIGHTS[scale]
        self.view.button_style = style
        self.view.button_alignment = text_alignment
        self.view.setBordered_(False)
        self.view.setFocusRingType_(AppKit.NSFocusRingTypeNone)
        self.view.setWantsLayer_(True)
        self.view.layer().setMasksToBounds_(False)
        self.view.layer().setCornerRadius_(tokens.RADIUS["button"])
        self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(self.HEIGHTS[scale]).setActive_(True)
        self.maximum_width = self.view.widthAnchor().constraintLessThanOrEqualToConstant_(self.cap)
        self.maximum_width.setActive_(True)
        self.view.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail if single_line
                                          else AppKit.NSLineBreakByWordWrapping)
        self.view.cell().setUsesSingleLineMode_(single_line)
        self.view.cell().setWraps_(not single_line)
        squeeze(self.view)
        self.style = style
        self.scale = scale
        self.full_width = full_width
        self.single_line = single_line
        self.title = title
        self.enabled = True
        self.width = None
        self.minimum_width = None
        self._restyle()

    def single_line_width(self):
        text_size = theme.TYPE["option"] if self.style == "disclosure" else theme.TYPE["small"]
        return max(64, math.ceil(text_width(self.title, text_size, 600)) + 24)

    def set_min_width(self, width):
        width = max(0, math.ceil(width))
        if width > self.cap:
            self.cap = width
            self.view.button_cap = width
        if width != self.min_width:
            self.min_width = width
            self.view.button_min_width = width
            self._restyle()

    def set_title(self, title):
        if title != self.title:
            self.title = title
            self._restyle()

    def set_style(self, style):
        if style != self.style:
            self.style = style
            self._restyle()

    def set_enabled(self, enabled):
        self.view.setEnabled_(enabled)
        if enabled != self.enabled:
            self.enabled = enabled
            self._restyle()

    def _restyle(self):
        fill, ink = {"primary": ("signal", "ground"), "neutral-primary": ("ink", "ground"), "live": ("signal", "ground"),
                     "link": (None, "signal"), "disclosure": (None, "ink_2"),
                     "ghost": ("panel", "ink_2"), "quiet": ("panel", "ink_2"),
                     "destructive": ("panel", "fault")}.get(self.style, ("well", "ink"))
        stroke = (None if self.style in ("link", "disclosure") else "edge" if self.style == "plain"
                  else "rule" if self.style in ("ghost", "quiet")
                  else ink if self.style == "destructive" else fill)
        if not self.enabled:
            # Faded, a filled button turns into a grey slab with its words lost in it; every style
            # disables to the same quiet outline instead.
            fill, stroke, ink = "panel", "edge", "ink_2"
        text_size = theme.TYPE["option"] if self.style == "disclosure" else theme.TYPE["small"]
        single_line = self.single_line and text_width(self.title, text_size, 600) <= self.cap - 24
        self.view.cell().setUsesSingleLineMode_(single_line)
        self.view.cell().setWraps_(not single_line)
        self.view.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail if single_line
                                         else AppKit.NSLineBreakByWordWrapping)
        title = attributed(self.title, text_size, 600, ink, align=self.text_alignment,
                           wrap=not single_line)
        self.view.setAttributedTitle_(title)
        natural_width = max(64, self.min_width, math.ceil(text_width(
            self.title, text_size, 600, align=self.text_alignment, wrap=not single_line)) + 24)
        capped_width = min(self.cap, natural_width)
        self.maximum_width.setConstant_(capped_width)
        self.view.button_style = self.style
        self.view.invalidateIntrinsicContentSize()
        paint(self.view, fill, stroke)
        if self.view.ring is not None:
            self.view.ring.setFrame_(self.view._focus_ring_rect())
        # Width comes from the rendered title, not a measured pixel, so a longer word or a
        # fallback face widens the button instead of clipping it.
        if self.width is not None:
            self.width.setActive_(False)
        self.width = self.view.widthAnchor().constraintEqualToConstant_(capped_width)
        # Generic stack fills also use 490. A full-column section wraps its compact actions so
        # this measured width cannot compete with the section's fill at the same priority.
        self.width.setPriority_(249 if self.full_width else 490)
        self.width.setActive_(True)
        if self.minimum_width is not None:
            self.minimum_width.setActive_(False)
        self.minimum_width = self.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(
            natural_width if single_line else capped_width)
        self.minimum_width.setPriority_(750)
        self.minimum_width.setActive_(True)


class _Target(AppKit.NSObject):
    """An NSObject that turns a control's action into a Python callback, so the widgets below
    can hand back plain functions instead of making every window a target for every control."""

    def initWithCallback_(self, callback):
        self = objc.super(_Target, self).init()
        if self is None:
            return None
        self.callback = callback
        return self

    def fire_(self, sender):
        self.callback(sender)


def callback_target(callback):
    """A target for a control whose action should call `callback()`. The control holds its target
    weakly, so the caller keeps this."""
    return _Target.alloc().initWithCallback_(lambda _sender: callback())


def action_button(title, callback, **options):
    """A Button that calls `callback()`, for the buttons a window builds as it goes."""
    target = callback_target(callback)
    button = Button(title, target, "fire:", **options)
    button.target = target
    # Many callers retain only the native view; NSControl's target is weak.
    objc.setAssociatedObject(button.view, "widgets.action_target", target)
    return button


class _ChoiceButtonRow(ResponsiveRow):
    """A row of equal-sized choice buttons that stacks vertically when its column is too narrow."""

    @objc.python_method
    def _reflow(self, width):
        visible = [view for view in self.arrangedSubviews() if not view.isHidden()]
        needed = sum(view.fittingSize().width for view in visible) + self.spacing() * max(0, len(visible) - 1)
        insets = self.edgeInsets()
        needed += insets.left + insets.right
        available = width
        parent = self.superview()
        if parent is not None and parent.bounds().size.width > 0:
            available = min(available, parent.bounds().size.width) if available > 0 else parent.bounds().size.width
        scroll = self.enclosingScrollView()
        if scroll is not None and scroll.contentView().bounds().size.width > 0:
            available = min(available, scroll.contentView().bounds().size.width) if available > 0 else scroll.contentView().bounds().size.width
        wide = available <= 0 or needed <= available
        orientation = (AppKit.NSUserInterfaceLayoutOrientationHorizontal if wide
                       else AppKit.NSUserInterfaceLayoutOrientationVertical)
        if self.orientation() != orientation:
            self.setOrientation_(orientation)
        alignment = AppKit.NSLayoutAttributeCenterY if wide else AppKit.NSLayoutAttributeLeading
        if self.alignment() != alignment:
            self.setAlignment_(alignment)


def choice_button_row(buttons, spacing=8):
    """Arrange sibling choice buttons at one equal width (fitting the widest single-line label)
    and one equal height, without wrapping their labels."""
    buttons = tuple(buttons)
    row = _autolayout(_ChoiceButtonRow.alloc().init())
    row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
    row.setSpacing_(spacing)
    row.setAlignment_(AppKit.NSLayoutAttributeCenterY)
    row.setDistribution_(AppKit.NSStackViewDistributionGravityAreas)
    if not buttons:
        return row
    shared_width = max(button.single_line_width() for button in buttons)
    for button in buttons:
        changed = False
        if not button.single_line:
            button.single_line = True
            changed = True
        if shared_width > button.cap:
            button.cap = shared_width
            button.view.button_cap = shared_width
            changed = True
        if shared_width != button.min_width:
            button.min_width = shared_width
            button.view.button_min_width = shared_width
            changed = True
        if changed:
            button._restyle()
        row.addView_inGravity_(button.view, AppKit.NSStackViewGravityLeading)
    anchor = buttons[0].view
    for button in buttons[1:]:
        button.view.widthAnchor().constraintEqualToAnchor_(anchor.widthAnchor()).setActive_(True)
        button.view.heightAnchor().constraintEqualToAnchor_(anchor.heightAnchor()).setActive_(True)
    return row


class _CentredCell(AppKit.NSTextFieldCell):
    def drawingRectForBounds_(self, bounds):
        rect = objc.super(_CentredCell, self).drawingRectForBounds_(bounds)
        height = self.cellSizeForBounds_(rect).height
        return AppKit.NSMakeRect(rect.origin.x, rect.origin.y + max(0, (rect.size.height - height) / 2),
                                 rect.size.width, min(height, rect.size.height))

    def setUpFieldEditorAttributes_(self, editor):
        editor = objc.super(_CentredCell, self).setUpFieldEditorAttributes_(editor)
        control = self.controlView()
        if getattr(control, "pair_editor", None) is None:
            control.pair_editor = editor
            control.pair_selected_attributes = dict(editor.selectedTextAttributes())
            AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                control, "pairingSelectionChanged:", AppKit.NSTextViewDidChangeSelectionNotification, editor)
        editor.setSelectedTextAttributes_(macos_compat.native_dictionary({
            AppKit.NSForegroundColorAttributeName: AppKit.NSColor.clearColor(),
            AppKit.NSBackgroundColorAttributeName: AppKit.NSColor.clearColor(),
        }))
        return editor


class _DigitInk(AppKit.NSView):
    """Draw above the field editor: its selection compositor can erase an underlying glyph."""

    def hitTest_(self, _point):
        return None

    def drawRect_(self, rect):
        control = self.control()
        editor = control.currentEditor()
        text = editor.string() if editor is not None else control.stringValue()
        if not text:
            return
        font = CoreText.CTFontCreateWithName(control.font().fontName(), control.font().pointSize(), None)
        found, glyphs = CoreText.CTFontGetGlyphsForCharacters(font, text[-1], None, 1)
        if not found:
            return
        path = CoreText.CTFontCreatePathForGlyph(font, glyphs[0], None)
        ink = Quartz.CGPathGetBoundingBox(path)
        bounds = self.bounds()
        context = AppKit.NSGraphicsContext.currentContext().CGContext()
        Quartz.CGContextSaveGState(context)
        if editor is not None and editor.selectedRange().length:
            Quartz.CGContextSetFillColorWithColor(context, theme.cg("signal_dim"))
            Quartz.CGContextFillRect(context, bounds)
        Quartz.CGContextTranslateCTM(context, bounds.size.width / 2, bounds.size.height / 2)
        if self.isFlipped():
            Quartz.CGContextScaleCTM(context, 1, -1)
        Quartz.CGContextTranslateCTM(context, -ink.origin.x - ink.size.width / 2, -ink.origin.y - ink.size.height / 2)
        Quartz.CGContextSetFillColorWithColor(context, theme.cg("ink"))
        Quartz.CGContextAddPath(context, path)
        Quartz.CGContextFillPath(context)
        Quartz.CGContextRestoreGState(context)


class _CentredField(AppKit.NSTextField):
    """Keep native editing/accessibility while the overlay centres the outline, not the line box."""

    @classmethod
    def cellClass(cls):
        return _CentredCell

    def pairingSelectionChanged_(self, _notification):
        self.ink_view.setNeedsDisplay_(True)

    def becomeFirstResponder(self):
        focused = objc.super(_CentredField, self).becomeFirstResponder()
        if focused:
            self.delegate().owner.begin_editing(self)
        return focused

    def setStringValue_(self, value):
        objc.super(_CentredField, self).setStringValue_(value)
        self.setNeedsDisplay_(True)
        overlay = getattr(self, "ink_view", None)
        if overlay is not None:
            overlay.setNeedsDisplay_(True)

    def setFont_(self, font):
        objc.super(_CentredField, self).setFont_(font)
        overlay = getattr(self, "ink_view", None)
        if overlay is None:
            return
        native = CoreText.CTFontCreateWithName(font.fontName(), font.pointSize(), None)
        digits = "0123456789"
        _, glyphs = CoreText.CTFontGetGlyphsForCharacters(native, digits, None, len(digits))
        sizes = [Quartz.CGPathGetBoundingBox(CoreText.CTFontCreatePathForGlyph(native, glyph, None)).size
                 for glyph in glyphs]
        self.ink_width.setConstant_(math.ceil(max(size.width for size in sizes)) + 8)
        self.ink_height.setConstant_(math.ceil(max(size.height for size in sizes)) + 8)
        overlay.setNeedsDisplay_(True)


def field(secure=False, mono=True, cls=None):
    """A text input on `ground` with an `edge` border and the text inset off it. Returns
    (container, control): add the container, read the control."""
    cls = cls or (AppKit.NSSecureTextField if secure else AppKit.NSTextField)
    control = _autolayout(cls.alloc().init())
    control.setBordered_(False)
    control.setDrawsBackground_(False)
    control.setFocusRingType_(AppKit.NSFocusRingTypeExterior)
    control.setFont_(theme.mono_font() if mono else theme.font(theme.TYPE["body"]))
    control.setTextColor_(theme.colour("ink"))
    control.cell().setUsesSingleLineMode_(True)
    control.cell().setScrollable_(True)
    squeeze(control)
    container = box("ground", "edge", theme.RADIUS["field"], cls=_ControlBox)
    container.field_control = control
    container.addSubview_(control)
    pin(control, container, (5, 8, 5, 8))
    return container, control


class _ResponsiveView(AppKit.NSView):
    owner = None

    def viewDidUnhide(self):
        objc.super(_ResponsiveView, self).viewDidUnhide()
        self.setNeedsLayout_(True)

    def setFrameSize_(self, size):
        changed = size.width != self.bounds().size.width
        objc.super(_ResponsiveView, self).setFrameSize_(size)
        if changed and self.owner is not None:
            self.setNeedsLayout_(True)

    def layout(self):
        # Detached collapsed bodies have no allocated width. Rebuilding their grids from
        # intrinsic widths can alternate column counts forever inside AppKit's layout pass.
        if self.owner is not None and not self.isHiddenOrHasHiddenAncestor():
            self.owner.arrange(self.bounds().size.width)
        objc.super(_ResponsiveView, self).layout()


# A row stacks below this width. The settings window's chrome steps (sidebar at 800 pt, page
# padding at 833 pt) make the row width non-monotonic, 551 at a 760 pt window against 559 at 800,
# so the threshold sits below that band: a step inside it flips rows without any resize across it.
FIELD_ROW_STACK_BELOW = 420


def cap_field_width(view, width):
    view.widthAnchor().constraintLessThanOrEqualToConstant_(width).setActive_(True)
    preferred = view.widthAnchor().constraintEqualToConstant_(width)
    preferred.setPriority_(255)
    preferred.setActive_(True)
    return view


class FieldRow:
    def __init__(self, caption, control, compact=False, balanced=True, label_max=180, *,
                 inline_control_width=0, inline_padding=0):
        self.view = _autolayout(_ResponsiveView.alloc().init())
        self.view.owner = self
        self.view.field_owner = self
        self.control = control
        self.caption = caption
        self.compact = compact
        self.inline_control_width = inline_control_width
        self.inline_padding = inline_padding
        self.use_balanced_row = bool(balanced)
        self.label_max = label_max
        metadata = view_metadata(control)
        state = metadata.get("choice_popup")
        if state is not None and caption and not state.accessibilityLabel():
            state.setAccessibilityLabel_(caption)
        self.words = Label(caption or '', theme.TYPE['note'], ink='ink_2')
        squeeze(self.words.view)
        hug(self.words.view, AppKit.NSLayoutPriorityRequired, horizontal=False)
        self.words.view.setHidden_(caption is None)
        self.rule = box("rule")
        self.rule.setHidden_(caption is None)
        for child in ((self.words.view, control, self.rule) if caption is not None else (control,)):
            self.view.addSubview_(child)
        if caption is not None:
            AppKit.NSLayoutConstraint.activateConstraints_([
                self.rule.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
                self.rule.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
                self.rule.bottomAnchor().constraintEqualToAnchor_(self.view.bottomAnchor()),
                self.rule.heightAnchor().constraintEqualToConstant_(1),
            ])
        self.constraints = []
        self.stacked = None
        self._state = None
        if caption is not None and not control.accessibilityLabel():
            control.setAccessibilityLabel_(caption)
        field_control = metadata.get("field_control")
        if caption and field_control is not None and not field_control.accessibilityLabel():
            field_control.setAccessibilityLabel_(caption)
        # Looked up once: a missing attribute on an AppKit view is a slow selector search, and a
        # slider has none, so asking on every layout pass cost each live-resize frame 2 ms.
        self.selector = selector = metadata.get('segmented_owner')
        self.ruler = metadata.get("owner")
        if not isinstance(self.ruler, Ruler):
            self.ruler = None
        self.summary_editor = self.selector or self.ruler
        if selector is not None:
            selector.set_cap({'Length': 240, 'Size': 240, 'This window': 252,
                              'Ticks at': 360, 'Style for': 240, 'Show at': 264}.get(caption, selector.cap))
        self.arrange(640)

    def set_balanced(self):
        if not self.use_balanced_row or hasattr(self, "value_pill"):
            return
        if self.caption is None and self.summary_editor is not None:
            self.summary_editor.value_row_ref = weakref.ref(self)
            return
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.constraints)
        self.words.set(size=theme.TYPE["body"], weight=600, ink="ink")
        self.control.removeFromSuperview()
        if self.summary_editor is not None:
            self.value_header = box("ground")
            self.words.view.removeFromSuperview()
            self.value_header.addSubview_(self.words.view)
            self.view.addSubview_(self.value_header)
            self.value_pill = box()
            self.value_words = Label("", theme.TYPE["body"], align=AppKit.NSTextAlignmentCenter)
            self.value_pill.addSubview_(self.value_words.view)
            pin(self.value_words.view, self.value_pill)
            self.option_body = box("panel")
            self.option_body.addSubview_(self.control)
            self.option_body.setHidden_(False)
            self.control.setHidden_(False)
            self.view.addSubview_(self.option_body)
        else:
            self.value_pill = setting_value_pill(self.control)
        (self.value_header if self.summary_editor is not None else self.view).addSubview_(self.value_pill)
        if self.summary_editor is not None:
            self.summary_editor.value_row_ref = weakref.ref(self)
        self._state = None
        self.arrange(self.view.bounds().size.width or 640)

    def refresh_value(self):
        value = (dict(self.selector.choices).get(self.selector.value, "") if self.selector is not None
                 else f"{self.ruler.value}%")
        if hasattr(self, "value_words"):
            self.value_words.set(str(value))
            self.value_pill.setAccessibilityLabel_(self.caption or self.value_words.text)
            self.value_pill.setAccessibilityValue_(self.value_words.text)
        else:
            from settings_ledger import CapabilitySection
            parent = self.view.superview()
            while parent is not None:
                try:
                    owner = vars(parent).get("owner")
                except TypeError:
                    owner = None
                if isinstance(owner, CapabilitySection):
                    owner.row.set_state(str(value))
                    break
                parent = parent.superview()

    def arrange(self, width):
        # A control adopted by a grouped row leaves its retired legacy row behind; never
        # re-constrain it across view hierarchies or shrink it to a hidden legacy row's width.
        if not self.control.isDescendantOf_(self.view):
            if self.constraints:
                AppKit.NSLayoutConstraint.deactivateConstraints_(self.constraints)
                self.constraints = []
            self._state = None
            return
        if self.use_balanced_row and not hasattr(self, "value_pill") and balanced_list_parent(self.view.superview()):
            if self.caption is None and self.summary_editor is not None:
                # The existing capability header already owns this setting's title and pill.
                self.summary_editor.value_row_ref = weakref.ref(self)
                self.refresh_value()
            else:
                self.set_balanced()
                return
        # A row's intrinsic minimum can already have widened its document before reflow.
        width = available_column_width(self.view, width)
        captionless = self.caption is None or self.words.view.isHidden()
        balanced = hasattr(self, "value_pill")
        if balanced and self.summary_editor is not None:
            self.refresh_value()
        value_width = self.value_pill.fittingSize().width if balanced else self.control.fittingSize().width
        caption_width = self.words.view.intrinsicContentSize().width + 2
        required_width = setting_header_width(caption_width, value_width)
        stacked = captionless or width < required_width
        label_width = min(width, max(SETTINGS_CAPTION_MINIMUM, caption_width))
        if self.label_max is not None and not stacked:
            label_width = min(label_width, self.label_max)
        metadata = view_metadata(self.control)
        choice_width = metadata.get("minimum_width") or metadata.get("preferred_width")
        inline_width = max(self.inline_control_width, choice_width.constant() if choice_width is not None else 0)
        if not balanced and inline_width and width - label_width - SETTINGS_CONTROL_GAP < inline_width:
            stacked = True
        # Beside its caption a three-across choice could be squeezed until "Next among ticked"
        # wrapped in a 71-point cell at the 640-point minimum; caption above gives it the full row.
        if (not balanced and self.selector is not None and not stacked
                and width - label_width - SETTINGS_CONTROL_GAP < self.selector.single_line_width):
            stacked = True
        if self.selector is not None:
            self.selector.set_available_width(
                width if balanced else max(0, width - (0 if stacked else label_width + SETTINGS_CONTROL_GAP)))
        state = (captionless, stacked, label_width)
        if state == self._state:
            return
        self._state = state
        self.stacked = stacked
        self.rule.setHidden_(captionless)
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.constraints)
        label, control, view = self.words.view, getattr(self, "value_pill", self.control), self.view
        if balanced and self.summary_editor is not None:
            root = view
            self.value_header.setHidden_(captionless)
            if captionless:
                self.constraints = [
                    self.option_body.leadingAnchor().constraintEqualToAnchor_(root.leadingAnchor()),
                    self.option_body.trailingAnchor().constraintEqualToAnchor_(root.trailingAnchor()),
                    self.option_body.topAnchor().constraintEqualToAnchor_(root.topAnchor()),
                    self.option_body.bottomAnchor().constraintEqualToAnchor_(root.bottomAnchor()),
                    self.control.topAnchor().constraintEqualToAnchor_(self.option_body.topAnchor()),
                    self.control.bottomAnchor().constraintEqualToAnchor_(self.option_body.bottomAnchor()),
                    self.control.leadingAnchor().constraintEqualToAnchor_(self.option_body.leadingAnchor()),
                    self.control.trailingAnchor().constraintLessThanOrEqualToAnchor_(self.option_body.trailingAnchor()),
                ]
                AppKit.NSLayoutConstraint.activateConstraints_(self.constraints)
                return
            view = self.value_header
            constraints = [
                view.heightAnchor().constraintGreaterThanOrEqualToConstant_(24),
                view.topAnchor().constraintEqualToAnchor_(root.topAnchor()),
                view.leadingAnchor().constraintEqualToAnchor_(root.leadingAnchor()),
                view.trailingAnchor().constraintEqualToAnchor_(root.trailingAnchor()),
                control.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.topAnchor(), 0),
                view.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(control.bottomAnchor(), 0),
                control.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()),
                control.leadingAnchor().constraintGreaterThanOrEqualToAnchor_(view.leadingAnchor()),
            ]
            if not captionless:
                constraints.extend([
                    label.topAnchor().constraintEqualToAnchor_constant_(view.topAnchor(), 0) if stacked else
                    label.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.topAnchor(), 0),
                    label.leadingAnchor().constraintEqualToAnchor_(view.leadingAnchor()),
                    label.trailingAnchor().constraintLessThanOrEqualToAnchor_constant_(
                        control.leadingAnchor(), -SETTINGS_CONTROL_GAP) if not stacked else
                    label.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()),
                    control.topAnchor().constraintEqualToAnchor_constant_(label.bottomAnchor(), 8) if stacked else
                    label.centerYAnchor().constraintEqualToAnchor_(control.centerYAnchor()),
                ])
                if not stacked:
                    constraints.append(control.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()))
            if not self.option_body.isHidden():
                constraints.extend([
                    self.option_body.leadingAnchor().constraintEqualToAnchor_(root.leadingAnchor()),
                    self.option_body.trailingAnchor().constraintEqualToAnchor_(root.trailingAnchor()),
                    self.option_body.topAnchor().constraintEqualToAnchor_(view.bottomAnchor()),
                    self.control.leadingAnchor().constraintEqualToAnchor_(self.option_body.leadingAnchor()),
                    self.control.trailingAnchor().constraintEqualToAnchor_(self.option_body.trailingAnchor())
                        if self.ruler is not None else
                    self.control.trailingAnchor().constraintLessThanOrEqualToAnchor_(self.option_body.trailingAnchor()),
                    self.control.topAnchor().constraintEqualToAnchor_(self.option_body.topAnchor()),
                    self.option_body.bottomAnchor().constraintEqualToAnchor_(self.control.bottomAnchor()),
                    root.bottomAnchor().constraintEqualToAnchor_(self.option_body.bottomAnchor()),
                ])
            else:
                constraints.append(root.bottomAnchor().constraintEqualToAnchor_(view.bottomAnchor()))
            self.constraints = constraints
            AppKit.NSLayoutConstraint.activateConstraints_(constraints)
            return
        if captionless:
            self.constraints = [
                control.topAnchor().constraintGreaterThanOrEqualToAnchor_(view.topAnchor()) if balanced else
                    control.topAnchor().constraintEqualToAnchor_(view.topAnchor()),
                control.bottomAnchor().constraintLessThanOrEqualToAnchor_(view.bottomAnchor()) if balanced else
                    control.bottomAnchor().constraintEqualToAnchor_(view.bottomAnchor()),
                control.leadingAnchor().constraintGreaterThanOrEqualToAnchor_(view.leadingAnchor()) if self.compact else
                    control.leadingAnchor().constraintEqualToAnchor_(view.leadingAnchor()),
                control.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()) if self.compact else
                    control.trailingAnchor().constraintLessThanOrEqualToAnchor_(view.trailingAnchor()),
            ]
            if balanced:
                self.constraints.extend([
                    view.heightAnchor().constraintGreaterThanOrEqualToConstant_(SETTINGS_ROW_HEIGHT),
                    control.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
                ])
            AppKit.NSLayoutConstraint.activateConstraints_(self.constraints)
            if self.compact and self.selector is not None:
                self.selector.set_available_width(width)
            return
        minimum = SETTINGS_ROW_HEIGHT if balanced else 24
        height_min = view.heightAnchor().constraintGreaterThanOrEqualToConstant_(minimum)
        height_pref = view.heightAnchor().constraintEqualToConstant_(minimum)
        height_pref.setPriority_(249)
        if stacked:
            constraints = [
                height_min,
                label.topAnchor().constraintEqualToAnchor_constant_(view.topAnchor(), 6),
                label.leadingAnchor().constraintEqualToAnchor_(view.leadingAnchor()),
                label.widthAnchor().constraintEqualToAnchor_(view.widthAnchor()),
                control.topAnchor().constraintEqualToAnchor_constant_(label.bottomAnchor(), 8),
                control.leadingAnchor().constraintGreaterThanOrEqualToAnchor_(view.leadingAnchor()),
                control.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()),
                view.bottomAnchor().constraintEqualToAnchor_constant_(control.bottomAnchor(), 8),
            ]
        else:
            caption_preference = label.widthAnchor().constraintEqualToConstant_(label_width)
            # The previous caption width has to yield while a resize reaches the stacking threshold.
            caption_preference.setPriority_(480)
            constraints = [
                height_min,
                height_pref,
                label.leadingAnchor().constraintEqualToAnchor_(view.leadingAnchor()),
                caption_preference,
                label.centerYAnchor().constraintEqualToAnchor_(control.centerYAnchor()),
                label.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.topAnchor(), 0),
                view.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(label.bottomAnchor(), 0),
                control.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
                control.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(view.topAnchor(), self.inline_padding),
                view.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(control.bottomAnchor(), self.inline_padding),
                control.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(label.trailingAnchor(), SETTINGS_CONTROL_GAP),
                control.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()),
            ]
        available = control.widthAnchor().constraintEqualToAnchor_constant_(
            view.widthAnchor(), 0 if stacked else -label_width - SETTINGS_CONTROL_GAP)
        available.setPriority_(249)
        constraints.append(available)
        self.constraints = constraints
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


def balanced_list_parent(view):
    while view is not None:
        if str(view.identifier() or "") == "balanced-setting-list":
            return True
        # Dictless native ancestors search Objective-C selectors for a missing __dict__.
        metadata = view_metadata(view)
        if any(metadata.get(key) is not None for key in
               ("property_owner", "field_owner", "list_row_owner", "row_ref")):
            return False
        view = view.superview()
    return False


def balanced_setting_view(parent, view, *, in_place=False):
    metadata = view_metadata(view)
    popup = metadata.get("choice_popup")
    if popup is None and isinstance(view, AppKit.NSPopUpButton):
        popup = view
    ruler = metadata.get("owner")
    switch = getattr(metadata.get("callback"), "__self__", None)
    if popup is None and not isinstance(ruler, Ruler) and (not isinstance(switch, Switch) or view.isHidden()):
        return view
    if not balanced_list_parent(parent):
        return view

    # Wrapping can reparent the control and invalidate the stack's constraints. Take a snapshot
    # only for a row that will be replaced, while the old control is still in the stack.
    arranged = list(parent.arrangedSubviews()) if in_place or popup is not None or isinstance(ruler, Ruler) else ()
    index = arranged.index(view) if view in arranged else None
    if in_place and index is not None:
        constraints = [constraint for constraint in parent.constraints()
                       if constraint.firstItem() == view or constraint.secondItem() == view]

    if popup is not None:
        from app_settings import PropertyRow
        caption = str(popup.accessibilityLabel() or "")
        if index is not None and index > 0:
            previous = arranged[index - 1]
            if isinstance(previous, AppKit.NSTextField) and str(previous.stringValue()) == caption:
                previous.setHidden_(True)
        balanced = PropertyRow(caption, view).view
    elif isinstance(ruler, Ruler):
        if index is not None:
            parent.removeArrangedSubview_(view)
        view.removeFromSuperview()
        row = FieldRow(ruler.title, view)
        row.set_balanced()
        balanced = row.view
    else:
        from app_settings import PropertyRow
        switch.words.view.setHidden_(True)
        balanced = PropertyRow(switch.words.text, view).view

    if not in_place:
        return balanced
    if index is None:
        return view
    AppKit.NSLayoutConstraint.deactivateConstraints_(constraints)
    parent.insertArrangedSubview_atIndex_(balanced, index)
    if parent.orientation() == AppKit.NSUserInterfaceLayoutOrientationVertical:
        balanced.widthAnchor().constraintEqualToAnchor_(parent.widthAnchor()).setActive_(True)
    return balanced


def balance_list_rows(root):
    for _ in balance_list_row_steps(root):
        pass


def balance_list_row_steps(root):
    pending = [root]
    while pending:
        view = pending.pop()
        metadata = view_metadata(view)
        field = metadata.get("field_owner")
        if field is not None and field.use_balanced_row:
            field.set_balanced()
        row_ref = metadata.get("row_ref")
        row = row_ref() if row_ref is not None else None
        if row is not None:
            row.set_balanced()
        parent = view.superview()
        if isinstance(parent, AppKit.NSStackView):
            view = balanced_setting_view(parent, view, in_place=True)
        pending.extend(view.subviews())
        yield


def field_row(caption, control, compact=False, balanced=True, label_max=180, *,
              inline_control_width=0, inline_padding=0):
    row = FieldRow(caption, control, compact=compact, balanced=balanced, label_max=label_max,
                   inline_control_width=inline_control_width, inline_padding=inline_padding)
    return row.view, row.words


class _Tick(AppKit.NSView):
    def isFlipped(self):
        return True

    def drawRect_(self, _rect):
        on = getattr(self, "on", False)
        bounds = AppKit.NSInsetRect(self.bounds(), 0.5, 0.5)
        outline = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bounds, 3, 3)
        if on:
            theme.colour("signal").setFill()
            outline.fill()
            check = AppKit.NSBezierPath.bezierPath()
            check.moveToPoint_((3.5, 7.8))
            check.lineToPoint_((6.3, 10.6))
            check.lineToPoint_((11.5, 4.6))
            check.setLineWidth_(1.8)
            check.setLineCapStyle_(AppKit.NSLineCapStyleRound)
            check.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
            theme.colour("ground").setStroke()
            check.stroke()
        else:
            theme.colour("well").setFill()
            outline.fill()
            theme.colour("edge").setStroke()
            outline.stroke()


class WayTile:
    """A way in: a checkbox, its name and a line saying what it is, the whole tile clickable."""

    def __init__(self, title, detail="", on_change=None):
        self.on_change = on_change
        self._value = False
        self.enabled = True
        self.view = pressable(self._toggle, "ground", role=AppKit.NSAccessibilityCheckBoxRole)
        self.view.setAccessibilityLabel_(title)
        # A tile nothing assigns (one that starts unticked) would otherwise report no state.
        self.view.setAccessibilityValue_(0)
        self.view.ring_inset = 1.0
        self.tick = size(_autolayout(_Tick.alloc().init()), 15, 15)
        self.name = Label(title, theme.TYPE["body"], 600, wrap=True)
        self.detail = Label(detail, theme.TYPE["small"], ink="ink_3", wrap=True)
        # No detail takes no line, so a tile that is only a name stays one line tall.
        self.detail.view.setHidden_(not detail)
        words = stack(spacing=2)
        add(words, self.name.view)
        add(words, self.detail.view)
        line = stack(vertical=False, spacing=9)
        line.setAlignment_(AppKit.NSLayoutAttributeTop)
        line.addArrangedSubview_(self.tick)
        line.addArrangedSubview_(words)
        hug(words, AppKit.NSLayoutPriorityDefaultLow)
        self.view.addSubview_(line)
        pin(line, self.view, (9, 10, 9, 10))

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = bool(value)
        self.tick.on = self._value
        self.tick.setNeedsDisplay_(True)
        self.view.setAccessibilityValue_(1 if self._value else 0)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.view.enabled = enabled
        self.name.set(ink="ink" if enabled else "ink_3")
        self.tick.setAlphaValue_(1.0 if enabled else 0.45)

    def set_detail(self, text):
        self.detail.set(text)
        self.detail.view.setHidden_(not text)

    def _toggle(self):
        self.value = not self._value
        if self.on_change is not None:
            self.on_change(self._value)


@macos_compat.native_flipped
class _Track(AppKit.NSView):
    """The switch's track, drawn; the knob is its own layer so it can slide across."""

    # Class defaults: a name missing from an AppKit object has PyObjC search all its selectors,
    # 0.7 ms for every switch built.
    on = False
    knob = None

    def isFlipped(self):
        return True

    def drawRect_(self, _rect):
        on = self.on
        track = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(AppKit.NSInsetRect(self.bounds(), 0.5, 0.5), 10, 10)
        theme.colour("signal" if on else "well").setFill()
        track.fill()
        theme.colour("signal" if on else "edge").setStroke()
        track.stroke()

    @objc.python_method
    def place_knob(self, on, animate):
        knob = self.knob
        if knob is None:
            self.setWantsLayer_(True)
            knob = Quartz.CALayer.layer()
            knob.setCornerRadius_(7)
            self.layer().addSublayer_(knob)
            self.knob = knob
        motion.transaction(animate, motion.DURATION * 0.75)
        # Layer frames here are in the view's own flipped space, top left at the origin.
        knob.setFrame_(((19 if on else 3, 3), (14, 14)))
        theme.tint(knob, background="ground" if on else "ink_2")
        Quartz.CATransaction.commit()


class QuietScroller(AppKit.NSScroller):
    """Reserve a stable gutter while retaining AppKit's visible, accessible scroll thumb."""


class Switch:
    """A labelled on/off switch: the words on the left, the track on the right, the row clickable."""

    def __init__(self, title, on_change=None):
        self.on_change = on_change
        self._value = False
        self.enabled = True
        self.view = pressable(self._toggle, role=AppKit.NSAccessibilityCheckBoxRole)
        self.view.setAccessibilityLabel_(title)
        # A switch nothing assigns (one that starts off) would otherwise report no state.
        self.view.setAccessibilityValue_(0)
        self.track = size(_autolayout(_Track.alloc().init()), 36, 20)
        self.track.place_knob(False, False)
        self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(30).setActive_(True)
        self.words = Label(title, theme.TYPE["body"], wrap=True)
        line = stack(vertical=False, spacing=12)
        line.addArrangedSubview_(self.words.view)
        line.addArrangedSubview_(self.track)
        hug(self.words.view, AppKit.NSLayoutPriorityDefaultLow)
        self.view.addSubview_(line)
        pin(line, self.view, (3, 0, 3, 0))

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        value = bool(value)
        changed = value != self._value
        self._value = value
        self.track.on = value
        self.track.setNeedsDisplay_(True)
        self.track.place_knob(value, changed and motion.live(self.view))
        self.view.setAccessibilityValue_(1 if value else 0)

    def set_enabled(self, enabled):
        self.enabled = enabled
        # Off the tab order too, not only faded: a dimmed switch that still takes Space reads as
        # broken.
        self.view.enabled = enabled
        self.view.setAlphaValue_(1.0 if enabled else 0.42)

    def _toggle(self):
        if not self.enabled:
            return
        self.value = not self._value
        if self.on_change is not None:
            self.on_change(self._value)


class _ControlBox(AppKit.NSView):
    # Plain text fields share this wrapper; missing markers otherwise search native selectors.
    segmented_owner = None

    @objc.python_method
    def refresh_fonts(self):
        owner = self.segmented_owner
        if owner is not None:
            owner.refit()


# The widest a choice's cell grows before its label wraps; the chosen label is bold, so it is the one measured.
SEGMENT_MAX = 144


class Segmented:
    """One choice of several, laid out `columns` across in as many rows as it takes. `.value` reads
    and writes the value rather than the index; a value that is not a choice selects nothing."""

    def __init__(self, choices, columns=None, on_change=None, cap_columns=3):
        self.choices = list(choices)
        self.on_change = on_change
        # The width cap counts at most this many columns; four short choices in one row ask for four.
        self.cap_columns = cap_columns
        self._value = None
        self.enabled = True
        self.disabled_choices = set()
        columns = min(columns or len(self.choices), len(self.choices)) or 1
        self.view = box("edge", "edge", theme.RADIUS["segment"], cls=_ControlBox)
        self.view.layer().setMasksToBounds_(True)
        # One group to VoiceOver, named by its field_row caption, with the choices inside it.
        self.view.setAccessibilityElement_(True)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityRadioGroupRole)
        grid = _autolayout(_ResponsiveView.alloc().init())
        grid.owner = self
        self.grid = grid
        self.columns = columns
        self.layout_columns = None
        self.available_width = None
        self.layout_constraints = []
        self.cells = []
        for start in range(0, len(self.choices), columns):
            for value, title in self.choices[start:start + columns]:
                cell = pressable(lambda value=value: self._choose(value), "well",
                                 role=AppKit.NSAccessibilityRadioButtonRole, cls=_StatePressable)
                cell.resting_fill = "well"
                cell.selected_fill = "ink"
                cell.setAccessibilityLabel_(title)
                cell.ring_inset = 2.0
                words = Label(title, theme.TYPE["small"], ink="ink_2", wrap=True, align=AppKit.NSTextAlignmentCenter)
                squeeze(words.view)
                cell.addSubview_(words.view)
                # Centred inside at-least insets, not pinned: pinned, every label in a row took
                # the row's equal height, and two one-line labels hugging at 750 outvoted a
                # wrapping one's 750 resistance, clipping "Keyboard and mouse" to one line.
                AppKit.NSLayoutConstraint.activateConstraints_([
                    words.view.leadingAnchor().constraintEqualToAnchor_constant_(
                        cell.leadingAnchor(), highlight_style.SEGMENT_HORIZONTAL),
                    cell.trailingAnchor().constraintEqualToAnchor_constant_(
                        words.view.trailingAnchor(), highlight_style.SEGMENT_HORIZONTAL),
                    words.view.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
                    words.view.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(
                        cell.topAnchor(), highlight_style.SEGMENT_VERTICAL),
                ])
                cell.heightAnchor().constraintGreaterThanOrEqualToConstant_(30).setActive_(True)
                # Hug the content: with nothing pulling it down, a stack with spare height handed it
                # all to the choices (1.6.0 build 12411: "Colour packs | Custom colour" as two
                # 1,050 pt panels). Just under the label's 750 resistance, so a wrapped label keeps
                # its lines.
                hug = cell.heightAnchor().constraintEqualToConstant_(30)
                hug.setPriority_(AppKit.NSLayoutPriorityDefaultHigh - 1)
                hug.setActive_(True)
                grid.addSubview_(cell)
                self.cells.append((value, cell, words))
        self.view.addSubview_(grid)
        pin(grid, self.view, (1, 1, 1, 1))
        self.view.segmented_owner = self
        # NSView has no intrinsic height to hug. Prefer the smallest height the
        # rows admit, leaving their labels free to wrap at narrow widths.
        fit = self.view.heightAnchor().constraintEqualToConstant_(0)
        fit.setPriority_(AppKit.NSLayoutPriorityFittingSizeCompression)
        fit.setActive_(True)
        measured = self._measure() + 2 * highlight_style.SEGMENT_HORIZONTAL + 16
        self.cap_constraint = self.view.widthAnchor().constraintLessThanOrEqualToConstant_(360)
        self.cap_constraint.setActive_(True)
        self.preference = self.view.widthAnchor().constraintEqualToConstant_(360)
        self.preference.setPriority_(255)
        self.preference.setActive_(True)
        self.set_cap(min(SEGMENT_MAX, measured) * columns)
        # The cap this control measured for itself; refit re-measures it unless a caller set its own.
        self.measured_cap = self.cap
        self.arrange(self.cap - 2)

    def _measure(self):
        """The widest chosen (bold) label in the active face. Sets the narrowest width at which every
        choice stays on one line: label insets, NSTextFieldCell drawing padding (4 pt) and a point of
        cell rounding per column, the 1-point separators and the 1-point border on each side."""
        ink = max(text_width(title, theme.TYPE['small'], 600) for _, title in self.choices)
        columns = self.columns
        self.single_line_width = (ink + 2 * highlight_style.SEGMENT_HORIZONTAL + 5) * columns + (columns - 1) + 2
        return ink

    def refit(self):
        # A live font switch (theme.refresh_fonts) keeps the build-time measure otherwise: rows that
        # stack a choice under its caption when it no longer fits on one line read single_line_width,
        # and High legibility's wider face wrapped "System" mid-word at 300% (28 > 19.5 pt).
        ink = self._measure()
        if self.cap == getattr(self, "measured_cap", None):
            # The build-time cap is the build face's ink: a wider face would stay capped below its
            # own single_line_width and wrap where a fresh start in that face does not.
            self.set_cap(min(SEGMENT_MAX, ink + 2 * highlight_style.SEGMENT_HORIZONTAL + 16) * self.columns)
            self.measured_cap = self.cap
        if self.available_width is not None:
            cap = min(self.cap, max(1, self.available_width))
            self.cap_constraint.setConstant_(cap)
            self.preference.setConstant_(cap)
            self.arrange(cap - 2)
        else:
            self.arrange(self.cap - 2)
        for view in (self.view, self.view.superview()):
            if view is not None:
                view.setNeedsLayout_(True)

    def set_cap(self, width):
        self.cap = min(width, SEGMENT_MAX * min(self.columns, self.cap_columns))
        self.cap_constraint.setConstant_(self.cap)
        self.preference.setConstant_(self.cap)

    width_owner = None

    def set_available_width(self, width, owner=None):
        # A grouped row that adopts the control owns its width; the retired legacy row it came
        # from keeps laying out at its own collapsed width and must not shrink it.
        if self.width_owner is not None and owner is not self.width_owner:
            return
        self.available_width = width
        # A laid-out width is rounded to the half point, so it can fall just under the cap it was sized from.
        # Collapsing the choices into one column must not leave a wide single-choice slab.
        cap = min(self.cap, max(1, width))
        if cap != self.cap_constraint.constant():
            self.cap_constraint.setConstant_(cap)
            self.preference.setConstant_(cap)
            # Labels wrap to the new width too; left at an old narrow width they stayed a letter
            # wide once the room came back ("Match screen" on two lines).
            self.arrange(cap - 2)
            self.grid.setNeedsLayout_(True)

    def arrange(self, width):
        # A detached or transiently collapsed grid can briefly have zero or inset-only width.
        # Measuring it then makes the next fitting pass reserve one line per character.
        min_grid = self.columns * (2 * highlight_style.SEGMENT_HORIZONTAL + 1)
        if width <= min_grid and self.layout_columns is not None:
            return
        columns = self.columns
        rows = [self.cells[start:start + columns] for start in range(0, len(self.cells), columns)]
        for row in rows:
            label_width = max(1, math.floor((width - (len(row) - 1)) / len(row) - 2 * highlight_style.SEGMENT_HORIZONTAL))
            for _value, _cell, words in row:
                if words.view.preferredMaxLayoutWidth() != label_width:
                    words.view.setPreferredMaxLayoutWidth_(label_width)
        if self.layout_columns == columns:
            return
        self.layout_columns = columns
        AppKit.NSLayoutConstraint.deactivateConstraints_(self.layout_constraints)
        constraints = []
        previous = None
        for row in rows:
            for index, (_value, cell, _words) in enumerate(row):
                constraints.extend([
                    cell.topAnchor().constraintEqualToAnchor_constant_(previous.bottomAnchor() if previous else self.grid.topAnchor(), 1 if previous else 0),
                    cell.leadingAnchor().constraintEqualToAnchor_constant_(self.grid.leadingAnchor() if index == 0 else row[index-1][1].trailingAnchor(), 0 if index == 0 else 1),
                    cell.widthAnchor().constraintEqualToAnchor_multiplier_constant_(self.grid.widthAnchor(), 1 / len(row), -(len(row) - 1) / len(row)),
                    cell.heightAnchor().constraintEqualToAnchor_(row[0][1].heightAnchor()),
                ])
            previous = row[0][1]
        constraints.append(self.grid.bottomAnchor().constraintEqualToAnchor_(previous.bottomAnchor()))
        self.layout_constraints = constraints
        AppKit.NSLayoutConstraint.activateConstraints_(constraints)


    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value

        def mark():
            for candidate, cell, words in self.cells:
                chosen = candidate == value
                # Disabled, the choice stays marked by weight but loses the ink fill, which would
                # otherwise still read as live through the fade.
                lit = chosen and self.enabled
                cell.selected = lit
                cell.refresh_colours()
                words.set(ink="ground" if lit else "ink_2", weight=600 if chosen else 400)
                cell.setAccessibilityValue_(1 if chosen else 0)

        motion.fade_paint(self.view, mark)
        row = self.value_row_ref() if hasattr(self, "value_row_ref") else None
        if row is not None:
            row.refresh_value()

    def set_enabled(self, enabled):
        if enabled == self.enabled:
            return
        self.enabled = enabled
        self.view.setAlphaValue_(1.0 if enabled else 0.45)
        for value, cell, _words in self.cells:
            cell.enabled = enabled and value not in self.disabled_choices
        self.value = self._value

    def set_choice_enabled(self, value, enabled):
        # Re-enabling the whole control must not revive a choice that was switched off on its own.
        (self.disabled_choices.discard if enabled else self.disabled_choices.add)(value)
        for candidate, cell, _words in self.cells:
            if candidate == value:
                cell.enabled = bool(enabled) and self.enabled
                cell.refresh_colours()
                return

    def _choose(self, value):
        if value == self._value:
            return
        self.value = value
        if self.on_change is not None:
            self.on_change(value)


def choice_state():
    from inline_choice import choice_state as make_state
    return make_state()


def compact_popup(popup):
    from inline_choice import InlineChoice
    view = InlineChoice.alloc().initWithState_(popup)
    popup.setFont_(theme.font(theme.TYPE["small"], 600))
    return view


def themed_popup(popup):
    return compact_popup(popup)

class MenuChoice:
    """A compact native popup with stable keyed choices."""
    def __init__(self, choices, on_change=None, label=None, width=320, fit_text=False):
        self.choices = []
        self.on_change = on_change
        self.popup = choice_state()
        if label:
            self.popup.setAccessibilityLabel_(label)
        self.view = themed_popup(self.popup)
        self.items = []
        self.set_choices(choices)
        # PyObjC cannot collect a cycle through an NSObject's Python attributes.
        owner = weakref.ref(self)
        self.fit_floor = width if fit_text else None
        if fit_text:
            # A translation longer than the English ("Повышенная читаемость") was shortened with an
            # ellipsis in the closed popup: grow to the longest title, never shrink below `width`.
            # Measured again on a live font switch (ChoiceState.refresh_fonts): a wider face
            # truncated the title in the width measured in the old one (#82, ru).
            width = max(width, self.widest_title() + 36)
            self.popup.refit_ref = owner

        def changed(sender):
            menu = owner()
            if menu is not None:
                menu._changed(sender)

        self.target = _Target.alloc().initWithCallback_(changed)
        self.popup.setTarget_(self.target)
        self.popup.setAction_('fire:')
        self.width_limit = self.view.widthAnchor().constraintLessThanOrEqualToConstant_(width)
        self.width_limit.setPriority_(490)
        self.width_limit.setActive_(True)
        self.width_preference = self.view.widthAnchor().constraintEqualToConstant_(width)
        self.width_preference.setPriority_(255)
        self.width_preference.setActive_(True)
        self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(30).setActive_(True)
        squeeze(self.view)
        squeeze(self.popup)

    def widest_title(self):
        attributes = macos_compat.native_dictionary({AppKit.NSFontAttributeName: self.popup.font()})
        return max((math.ceil(AppKit.NSString.stringWithString_(title).sizeWithAttributes_(attributes).width)
                    for _key, title in self.choices), default=0)

    @property
    def enabled(self):
        return self.popup.isEnabled()

    def set_enabled(self, enabled):
        self.popup.setEnabled_(enabled)

    def refit(self):
        if self.fit_floor is not None:
            self.set_width(max(self.fit_floor, self.widest_title() + 36))

    def set_width(self, width):
        if self.width_limit.constant() == width:
            return False
        self.width_limit.setConstant_(width)
        self.width_preference.setConstant_(width)
        return True

    def set_choices(self, choices):
        choices = list(choices)
        if choices == self.choices:
            return
        value = self.value if self.choices else ""
        self.popup.removeAllItems()
        self.choices = choices
        self.items = []
        self.popup.presentation_suspended = True
        for value_key, title in choices:
            self.popup.menu().addItemWithTitle_action_keyEquivalent_(title, None, '')
            item = self.popup.lastItem()
            item.setToolTip_(title)
            self.items.append((value_key, item))
        self.popup.presentation_suspended = False
        self.value = value

    @property
    def value(self):
        index = self.popup.indexOfSelectedItem()
        return self.choices[index][0] if 0 <= index < len(self.choices) else ""

    @value.setter
    def value(self, value):
        if not self.choices:
            self.popup.setAccessibilityValue_(tr("No choices available"))
            return
        self.popup.selectItemAtIndex_(next((i for i, pair in enumerate(self.choices) if pair[0] == value), 0))
        self.popup.setAccessibilityValue_(self.popup.titleOfSelectedItem() or "")

    def _changed(self, _sender):
        self.popup.setAccessibilityValue_(self.popup.titleOfSelectedItem() or "")
        if self.on_change is not None:
            self.on_change(self.value)


class Selector:
    """The MAC / WINDOWS indicator: shows where input is, and is not itself a control."""

    def __init__(self):
        self.view = box(stroke="edge", radius=theme.RADIUS["field"])
        self.view.layer().setMasksToBounds_(True)
        row = stack(vertical=False, spacing=0)
        row.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
        self.halves = {}
        for side, title in (("mac", tr("Mac")), ("windows", tr("Windows"))):
            half = box()
            words = Label(title, theme.TYPE["eyebrow"], 700, "ink_3", tracking=theme.TRACKING["selector"], upper=True,
                          align=AppKit.NSTextAlignmentCenter)
            half.addSubview_(words.view)
            pin(words.view, half, (7, 4, 7, 4))
            bar = box()
            half.addSubview_(bar)
            AppKit.NSLayoutConstraint.activateConstraints_([
                bar.leadingAnchor().constraintEqualToAnchor_(half.leadingAnchor()),
                bar.trailingAnchor().constraintEqualToAnchor_(half.trailingAnchor()),
                bar.bottomAnchor().constraintEqualToAnchor_(half.bottomAnchor()),
                bar.heightAnchor().constraintEqualToConstant_(2),
            ])
            row.addArrangedSubview_(half)
            self.halves[side] = (half, words, bar)
        self.view.addSubview_(row)
        pin(row, self.view, (1, 1, 1, 1))
        self.side = None
        self.set("mac")

    def set(self, side):
        if side == self.side:
            return
        self.side = side
        for name, (half, words, bar) in self.halves.items():
            on = name == side
            accent = "signal" if name == "windows" else "ink_2"
            paint(half, "well" if on else None)
            paint(bar, accent if on else None)
            words.set(ink=("signal" if name == "windows" else "ink") if on else "ink_3")


class _Flipped(AppKit.NSView):
    def isFlipped(self):
        return True


def _fill(name, rect):
    theme.colour(name).setFill()
    AppKit.NSBezierPath.fillRect_(rect)


class Spark(_Flipped):
    """The last 24 round-trip samples as bars, the newest lit when live."""

    SAMPLES = 24

    def drawRect_(self, _rect):
        samples = list(getattr(self, "samples", ()))[-self.SAMPLES:]
        live = getattr(self, "live", False)
        width, height = self.bounds().size.width, self.bounds().size.height
        show_unmeasured = getattr(self, 'show_unmeasured_slots', True)
        if not show_unmeasured and not samples:
            _fill('edge', ((0, height - 1), (width, 1)))
            return
        gap = 2.0 if show_unmeasured else 1.0
        slots = self.SAMPLES if show_unmeasured else max(8, len(samples))
        bar = (width - gap * (slots - 1)) / slots
        peak = max(samples) if samples else 1
        padded = [None] * (slots - len(samples)) + samples
        for index, sample in enumerate(padded):
            if sample is None and not show_unmeasured:
                continue
            tall = 1.0 if sample is None else max(1.0, height * min(1.0, sample / max(peak, 1)))
            colour = "ink_3"
            if live and sample is not None:
                colour = "signal" if index == slots - 1 else "signal_dim" if show_unmeasured else "ink_3"
            _fill(colour, ((index * (bar + gap), height - tall), (bar, tall)))


class Scale(_Flipped):
    """A short tick scale with a marker at `fraction`, the resistance readout's vernier."""

    def drawRect_(self, _rect):
        width, height = self.bounds().size.width, self.bounds().size.height
        for step in range(11):
            x = min(width - 1, step * width / 10)
            major = step % 5 == 0
            tall = 9 if major else 5
            _fill("ink_3" if major else "edge", ((x, height - tall), (1, tall)))
        x = 5 + getattr(self, "fraction", 0.0) * (width - 10)
        marker = AppKit.NSBezierPath.bezierPath()
        marker.moveToPoint_((x - 5, 0))
        marker.lineToPoint_((x + 5, 0))
        marker.lineToPoint_((x, 6))
        marker.closePath()
        theme.colour("signal").setFill()
        marker.fill()


def scale_fraction(value, low, high, scale="linear"):
    """Where `value` sits along a ruler from 0 to 1, pinned to the ends outside the range."""
    value = min(max(value, low), high)
    if scale == "sqrt":
        return (math.sqrt(value) - math.sqrt(low)) / (math.sqrt(high) - math.sqrt(low))
    return (value - low) / (high - low)


def scale_value(fraction, low, high, scale="linear"):
    fraction = min(max(fraction, 0.0), 1.0)
    if scale == "sqrt":
        root = math.sqrt(low) + fraction * (math.sqrt(high) - math.sqrt(low))
        return root * root
    return low + fraction * (high - low)


class _RulerView(_Flipped):
    TRACK = 30.0
    TOP = 4.0
    drawn_focus = False

    def acceptsFirstResponder(self):
        return self.owner.enabled

    def refresh_keyboard_focus(self):
        if keyboard_focus_visible(self) != self.drawn_focus:
            self.setNeedsDisplay_(True)

    def acceptsFirstMouse_(self, _event):
        return True

    def becomeFirstResponder(self):
        self.scrollRectToVisible_(self.bounds())
        self.setNeedsDisplay_(True)
        return True

    def resignFirstResponder(self):
        self.setNeedsDisplay_(True)
        return True

    def mouseDown_(self, event):
        self._drag(event)

    def mouseDragged_(self, event):
        self._drag(event)

    @objc.python_method
    def _drag(self, event):
        if not self.owner.enabled:
            return
        self.window().makeFirstResponder_(self)
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        span = max(1.0, self.bounds().size.width - 3)
        self.owner.move_to((point.x - 1.5) / span)

    def keyDown_(self, event):
        keys = event.charactersIgnoringModifiers()
        steps = {AppKit.NSLeftArrowFunctionKey: -1, AppKit.NSDownArrowFunctionKey: -1,
                 AppKit.NSRightArrowFunctionKey: 1, AppKit.NSUpArrowFunctionKey: 1}
        direction = steps.get(keys[0]) if keys else None
        if direction is None or not self.owner.enabled:
            objc.super(_RulerView, self).keyDown_(event)
            return
        self.owner.nudge(direction, fine=bool(event.modifierFlags() & AppKit.NSEventModifierFlagOption))

    def isAccessibilityElement(self):
        return True

    def isAccessibilityEnabled(self):
        return bool(self.owner.enabled)

    def accessibilityRole(self):
        return AppKit.NSAccessibilitySliderRole

    def accessibilityLabel(self):
        return self.owner.title

    def accessibilityValue(self):
        return self.owner.value

    def accessibilityMinValue(self):
        return self.owner.low

    def accessibilityMaxValue(self):
        return self.owner.high

    def accessibilityPerformIncrement(self):
        if not self.owner.enabled:
            return False
        self.owner.nudge(1)
        return True

    def accessibilityPerformDecrement(self):
        if not self.owner.enabled:
            return False
        self.owner.nudge(-1)
        return True

    def drawRect_(self, _rect):
        owner = self.owner
        width = self.bounds().size.width
        base = self.TOP + self.TRACK
        span = width - 3
        thumb = 1.5 + owner.fraction() * span
        _fill(owner.fill, ((0, base - 2), (thumb, 2)))
        for step in range(owner.minor + 1):
            _fill("edge", ((min(width - 1, step * width / owner.minor), base - 8), (1, 8)))
        attributes = macos_compat.native_dictionary({
            AppKit.NSFontAttributeName: theme.mono_font(theme.TYPE["eyebrow"]),
            AppKit.NSForegroundColorAttributeName: theme.colour("ink_3"),
        })
        for index, value in enumerate(owner.labels):
            x = 1.5 + scale_fraction(value, owner.low, owner.high, owner.scale) * span
            _fill("ink_3", ((min(width - 1, x - 0.5), base - 16), (1, 16)))
            text = AppKit.NSString.stringWithString_(str(value))
            text_width = text.sizeWithAttributes_(attributes).width
            left = 0 if index == 0 else width - text_width if index == len(owner.labels) - 1 else x - text_width / 2
            text.drawAtPoint_withAttributes_((left, base + 5), attributes)
        # A drag makes the ruler first responder so the arrows nudge it next, which is not
        # keyboard navigation: the signal thumb waits for Tab or an arrow.
        focused = keyboard_focus_visible(self)
        self.drawn_focus = focused
        _fill("panel", ((thumb - 4.5, self.TOP), (9, self.TRACK)))
        _fill("signal" if focused else "ink", ((thumb - 1.5, self.TOP), (3, self.TRACK)))


class Ruler:
    """A slider drawn as a ruler: ticks, a filled run to the thumb, labelled majors. `scale` is
    `linear` or `sqrt`, which gives the low end of a wide range most of the travel. `.value` is the
    true value even when it lies outside the ruler, in which case the thumb pins to the end; it
    only changes when the ruler is moved. `on_change` fires continuously."""

    def __init__(self, low, high, labels, step=1, scale="linear", minor=25, fill="ink_2", on_change=None,
                 title="", arrow_step=None):
        self.low, self.high, self.labels, self.step, self.scale = low, high, labels, step, scale
        self.minor, self.fill, self.on_change = minor, fill, on_change
        self.title = title
        # A linear ruler's arrows move this far, and `step` with Option held.
        self.arrow_step = arrow_step or step
        self.enabled = True
        self._value = low
        self.view = _autolayout(_RulerView.alloc().init())
        self.view.owner = self
        self.view.heightAnchor().constraintEqualToConstant_(_RulerView.TOP + _RulerView.TRACK + 16).setActive_(True)

    def fraction(self):
        return scale_fraction(self._value, self.low, self.high, self.scale)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = int(value)
        self.view.setNeedsDisplay_(True)
        row = self.value_row_ref() if hasattr(self, "value_row_ref") else None
        if row is not None:
            row.refresh_value()

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.view.setAlphaValue_(1.0 if enabled else 0.4)

    def move_to(self, fraction):
        raw = scale_value(fraction, self.low, self.high, self.scale)
        self._set(int(round(raw / self.step) * self.step))

    def nudge(self, direction, fine=False):
        pinned = min(max(self._value, self.low), self.high)
        # Equal steps along the ruler rather than in units, so arrows move evenly across a square
        # root scale; never less than one step, or a rounded step could go nowhere.
        target = scale_value(self.fraction() + direction / self.minor, self.low, self.high, self.scale)
        target = int(round(target / self.step) * self.step)
        if self.scale == "linear":
            target = pinned + direction * (self.step if fine else self.arrow_step)
        elif fine or target == pinned:
            target = pinned + direction * self.step
        self._set(target)

    def _set(self, value):
        value = min(max(value, self.low), self.high)
        if value == self._value:
            return
        self.value = value
        if self.on_change is not None:
            self.on_change(value)


# Loaded if a config names them, never offered by the recorder: typing keys and input-method
# toggles are unsuitable as a double-tap or hold trigger.
UNRECORDABLE_TRIGGERS = {"enter", "tab", "space", "backspace", "esc", "hangul", "hanja"}


class KeyRecorder:
    """A keycap that records the next key pressed as the trigger. Clicking arms it; the next key
    or modifier press that Beamer can use as a trigger becomes the value, anything else cancels.
    Recorded through a local event monitor rather than the event tap, so it works before either
    Mac permission is granted."""

    RECORDING_TITLE = N_("Press a key…")
    HINT = N_("Click, then press the key")
    RECORDING_HINT = N_("Click again to cancel")

    def __init__(self, value, on_change=None, *, hint=HINT, recording_title=RECORDING_TITLE,
                 recording_hint=RECORDING_HINT):
        self.value = value
        self.on_change = on_change
        self.hint_text = hint
        self.recording_title = recording_title
        self.recording_hint = recording_hint
        self.monitor = None
        self.enabled = True
        # The keycap's thicker bottom edge is the outer box showing through a 3pt gap.
        self.view = pressable(self._clicked, "edge", radius=theme.RADIUS["keycap"])
        self.view.owner = self
        # Translators: {key} is the key combination recorded by the person.
        self.view.setAccessibilityLabel_(tr("Shortcut key, {key}").format(key=key_title(value)))
        face = box("ground", radius=theme.RADIUS["keycap"] - 1)
        self.view.addSubview_(face)
        pin(face, self.view, (1, 1, 3, 1))
        self.key = Label(key_title(value), theme.TYPE["keycap"], mono=True, tracking=-0.02, wrap=True)
        squeeze(self.key.view)
        self.hint = Label(self.hint_text, theme.TYPE["small"], ink="ink_3", align=AppKit.NSTextAlignmentRight, wrap=True)
        line = stack(spacing=8)
        line.addArrangedSubview_(self.key.view)
        line.addArrangedSubview_(self.hint.view)
        hug(self.key.view, AppKit.NSLayoutPriorityDefaultLow)
        face.addSubview_(line)
        pin(line, face, (9, 12, 8, 12))

    def set_value(self, value):
        self.value = value
        self.key.set(key_title(value))
        # Translators: {key} is the key combination recorded by the person.
        self.view.setAccessibilityLabel_(tr("Shortcut key, {key}").format(key=key_title(value)))

    def _clicked(self):
        if self.monitor is not None:
            self._stop()
            return
        self.key.set(self.recording_title, ink="signal")
        self.hint.set(self.recording_hint)
        paint(self.view, "signal")
        mask = AppKit.NSEventMaskKeyDown | AppKit.NSEventMaskFlagsChanged
        self.monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, self._recorded)

    def _recorded(self, event):
        # Modifier keys arrive as flagsChanged twice, down then up; the first is the press.
        # A key Beamer cannot use as a trigger cancels, so the previous value is what shows.
        name = SPECIAL_KEY_NAMES.get(int(event.keyCode()))
        self._stop()
        if name in KEY_NAME_TO_CODE and name not in UNRECORDABLE_TRIGGERS:
            self.set_value(name)
            if self.on_change is not None:
                self.on_change(name)
        return None

    def cancel(self):
        self._stop()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.view.enabled = self.enabled
        if not self.enabled:
            self.cancel()

    def _stop(self):
        if self.monitor is not None:
            AppKit.NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
        self.key.set(key_title(self.value), ink="ink")
        self.hint.set(self.hint_text)
        paint(self.view, "edge")


class JumpKeyRecorder:
    """Records a modifier chord for a peer-specific local jump key."""

    HINT = N_("Click, then press a key combination")
    title_suffix = ""
    compact_empty_title = N_("Set a key")

    def __init__(self, value="", on_change=None, on_arm=None, compact=False, *, hint=HINT,
                 recording_title=N_("Press a key combination…"), recording_hint=N_("Click again to cancel")):
        self.value = value or ""
        self.on_change = on_change
        self.on_arm = on_arm
        self.hint_text = tr(hint)
        self.recording_title = tr(recording_title)
        self.recording_hint = tr(recording_hint)
        self.monitor = None
        self.compact = compact
        self.enabled = True
        self.view = pressable(self._clicked, "edge", radius=theme.RADIUS["keycap"])
        self.view.owner = self
        # Translators: {key} is the key combination recorded by the person.
        self.view.setAccessibilityLabel_(tr("Jump straight here key, {key}").format(key=self._title()))
        if compact:
            self.key = Label("", theme.TYPE["small"], ink="ink_2", wrap=True)
            self.hint = Label(self.hint_text, theme.TYPE["small"], ink="ink_3", wrap=True)
            for label in (self.key, self.hint):
                label.view.setTranslatesAutoresizingMaskIntoConstraints_(True)
                self.view.addSubview_(label.view)
            self._show_title()
            return
        face = box("ground", radius=theme.RADIUS["keycap"] - 1)
        self.view.addSubview_(face)
        pin(face, self.view, (1, 1, 3, 1))
        self.key = Label(self._title(), theme.TYPE["body"], ink="ink_3", wrap=True)
        squeeze(self.key.view)
        self.hint = Label(self.hint_text, theme.TYPE["small"], ink="ink_3", align=AppKit.NSTextAlignmentLeft, wrap=True)
        self.line = stack(spacing=5)
        self.line.addArrangedSubview_(self.key.view)
        self.line.addArrangedSubview_(self.hint.view)
        line = self.line
        face.addSubview_(line)
        pin(line, face, (7, 12, 7, 12))

    def _show_title(self, ink=None):
        has_value = bool(self.value)
        if self.compact:
            symbols = {"ctrl": "⌃", "alt": "⌥", "shift": "⇧", "cmd": "⌘"}
            parts = self.value.split("+")
            title = "".join(symbols.get(part, part) for part in parts[:-1]) + " " + key_title(parts[-1])
            title = title.strip() if has_value else tr(self.compact_empty_title)
            self.key.set(title + self.title_suffix, size=theme.TYPE["small"] if has_value else 12.5,
                         ink=ink or ("ink" if has_value else "ink_2"), mono=has_value)
            self.hint.view.setHidden_(True)
            paint(self.view, "well" if has_value else None, "edge" if has_value else None, radius=4)
            return
        self.key.set(
            self._title(),
            size=theme.TYPE["body"],
            ink=ink or ("ink" if has_value else "ink_3"),
            mono=False,
        )

    def _title(self):
        if not self.value:
            return tr("Choose a key combination")
        names = {"ctrl": "Control", "alt": "Option", "shift": "Shift", "cmd": "Command"}
        return " ".join(key_names.shown(names[part]) if part in names else key_title(part) for part in self.value.split("+"))

    def set_value(self, value):
        self.value = value or ""
        self._show_title()
        # Translators: {key} is the key combination recorded for a machine.
        self.view.setAccessibilityLabel_(tr("Jump straight here key, {key}").format(key=self._title()))

    def _clicked(self):
        if self.monitor is not None:
            self._stop()
            return
        self.key.set(self.recording_title, size=theme.TYPE["body"], ink="signal", mono=False)
        self.hint.set(self.recording_hint)
        paint(self.view, "signal")
        if self.compact:
            self.hint.view.setHidden_(False)
            paint(self.view, "well", "signal", radius=4)
        self.monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            AppKit.NSEventMaskKeyDown | AppKit.NSEventMaskFlagsChanged, self._recorded
        )
        if self.on_arm is not None:
            self.on_arm(True)

    def _recorded(self, event):
        if event.type() != AppKit.NSEventTypeKeyDown:
            return event
        flags = int(event.modifierFlags())
        if int(event.keyCode()) == 53 and not flags & (
                AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption |
                AppKit.NSEventModifierFlagShift | AppKit.NSEventModifierFlagCommand):
            self._stop()
            return None
        modifiers = []
        for name, flag in (("ctrl", AppKit.NSEventModifierFlagControl), ("alt", AppKit.NSEventModifierFlagOption),
                           ("shift", AppKit.NSEventModifierFlagShift), ("cmd", AppKit.NSEventModifierFlagCommand)):
            if flags & flag:
                modifiers.append(name)
        keycode = int(event.keyCode())
        key = SPECIAL_KEY_NAMES.get(keycode) or PRINTABLE_KEY_FALLBACKS.get(keycode)
        chord = core_ways.jump_chord(modifiers, key)
        if chord is None:
            return None
        self._stop()
        self.set_value(chord)
        if self.on_change is not None:
            self.on_change(chord)
        return None

    def cancel(self):
        self._stop()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.view.enabled = self.enabled
        if not self.enabled:
            self.cancel()

    def _stop(self):
        was_armed = self.monitor is not None
        if self.monitor is not None:
            AppKit.NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
        self._show_title()
        self.hint.set(self.hint_text)
        if not self.compact:
            paint(self.view, "edge")
        if was_armed and self.on_arm is not None:
            self.on_arm(False)

    def arrange_compact(self, available):
        padding = 6 if self.value or self.monitor is not None else 0
        text = self.key.view.attributedStringValue()
        width = min(available, math.ceil(text.size().width) + 2 * padding + 4)
        if self.monitor is not None:
            width = available
        text_width = max(1, width - 2 * padding)
        options = AppKit.NSStringDrawingUsesLineFragmentOrigin | AppKit.NSStringDrawingUsesFontLeading
        height = max(24, math.ceil(text.boundingRectWithSize_options_((text_width, 1000), options).size.height) + 8)
        self.key.view.setFrame_(((padding, 3), (text_width, height - 6)))
        if self.monitor is not None:
            hint_height = math.ceil(self.hint.view.attributedStringValue().boundingRectWithSize_options_(
                (text_width, 1000), options).size.height) + 4
            self.hint.view.setFrame_(((padding, height), (text_width, hint_height)))
            height += hint_height + 6
        return width, height


class IgnoredRecorder:
    """A keycap that records the next key, mouse button or media key as an entry to keep on this
    Mac while its input is on Windows. Clicking arms it; the left mouse button is never recorded,
    since a left click on the control is what cancels it. The current trigger key refuses rather
    than recording -- it always stays with Beamer -- and `on_recorded` is called with None for
    that refusal. Recorded through a local event monitor, same as KeyRecorder, so it works before
    either Mac permission is granted."""

    TITLE = N_("Add a key or button")
    RECORDING_TITLE = N_("Press a key or button…")
    HINT = N_("Click, then press it")
    RECORDING_HINT = N_("Click again to cancel")

    def __init__(self, trigger_code, on_recorded=None, *, title=TITLE, recording_title=RECORDING_TITLE,
                 hint=HINT, recording_hint=RECORDING_HINT):
        self.trigger_code = trigger_code
        self.on_recorded = on_recorded
        self.title_text = title
        self.recording_title = recording_title
        self.hint_text = hint
        self.recording_hint = recording_hint
        self.monitor = None
        self.view = pressable(self._clicked, "edge", radius=theme.RADIUS["keycap"])
        self.view.setAccessibilityLabel_(tr("Add a key or button that stays on this Mac"))
        face = box("ground", radius=theme.RADIUS["keycap"] - 1)
        self.view.addSubview_(face)
        pin(face, self.view, (1, 1, 3, 1))
        # Body size, unlike the shortcut's keycap: this is an action at the foot of a list, and at
        # keycap size it outweighed the entries above it.
        self.title = Label(self.title_text, theme.TYPE["body"], 600, wrap=True)
        squeeze(self.title.view)
        self.hint = Label(self.hint_text, theme.TYPE["small"], ink="ink_3", align=AppKit.NSTextAlignmentRight, wrap=True)
        line = stack(spacing=8)
        line.addArrangedSubview_(self.title.view)
        line.addArrangedSubview_(self.hint.view)
        hug(self.title.view, AppKit.NSLayoutPriorityDefaultLow)
        face.addSubview_(line)
        pin(line, face, (9, 12, 8, 12))

    def set_trigger_code(self, trigger_code):
        self.trigger_code = trigger_code

    def _clicked(self):
        if self.monitor is not None:
            self._stop()
            return
        self.title.set(self.recording_title, ink="signal")
        self.hint.set(self.recording_hint)
        paint(self.view, "signal")
        mask = (
            AppKit.NSEventMaskKeyDown
            | AppKit.NSEventMaskFlagsChanged
            | AppKit.NSEventMaskRightMouseDown
            | AppKit.NSEventMaskOtherMouseDown
            | AppKit.NSEventMaskSystemDefined
        )
        self.monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, self._recorded)

    def _recorded(self, event):
        event_type = event.type()
        if event_type == AppKit.NSEventTypeSystemDefined:
            # Brightness, Mission Control and several undocumented events share this subtype-8
            # event type; only NX_SUBTYPE_AUX_CONTROL_BUTTONS is a media key.
            if int(event.subtype()) != media_keys.NX_SUBTYPE_AUX_CONTROL_BUTTONS:
                return event
            entry = recorded_entry("media", int(event.data1()), self.trigger_code)
            if entry is None:
                # A key going up, or one Beamer does not track, such as brightness: it keeps
                # working, and the recorder keeps listening.
                return event
        elif event_type == AppKit.NSEventTypeRightMouseDown:
            entry = recorded_entry("right", 0, self.trigger_code)
        elif event_type == AppKit.NSEventTypeOtherMouseDown:
            entry = recorded_entry("other", int(event.buttonNumber()), self.trigger_code)
        else:
            if event_type == AppKit.NSEventTypeFlagsChanged and is_modifier_release(event.keyCode(), event.modifierFlags()):
                return event
            entry = recorded_entry("key", int(event.keyCode()), self.trigger_code)
        self._stop()
        if self.on_recorded is not None:
            self.on_recorded(entry)
        return None

    def cancel(self):
        self._stop()

    def _stop(self):
        if self.monitor is not None:
            AppKit.NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
        self.title.set(self.title_text, ink="ink")
        self.hint.set(self.hint_text)
        paint(self.view, "edge")


class _CodeDelegate(AppKit.NSObject):
    def controlTextDidBeginEditing_(self, notification):
        self.owner.begin_editing(notification.object())

    def controlTextDidChange_(self, notification):
        self.owner.changed(notification.object())

    def controlTextDidEndEditing_(self, notification):
        self.owner.end_editing(notification.object())

    def control_textView_doCommandBySelector_(self, control, _text_view, selector):
        return self.owner.command(control, selector)


class CodeBoxes:
    """Six single-digit boxes for the pairing code. Typing moves on, Backspace in an empty box moves
    back, pasting the whole code fills every box, and Return submits."""

    def __init__(self, digits, on_submit, editable=True):
        self.on_submit = on_submit
        self.delegate = _CodeDelegate.alloc().init()
        self.delegate.owner = self
        self.view = stack(vertical=False, spacing=4)
        self.view.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
        self.fields = []
        for index in range(digits):
            container, control = field(cls=_CentredField)
            control.cell().setScrollable_(False)
            control.setAlignment_(AppKit.NSTextAlignmentCenter)
            control.setTextColor_(AppKit.NSColor.clearColor())
            control.setEditable_(editable)
            control.setSelectable_(editable)
            overlay = _autolayout(_DigitInk.alloc().init())
            overlay.control = objc.WeakRef(control)
            control.ink_view = overlay
            control.ink_width = overlay.widthAnchor().constraintGreaterThanOrEqualToConstant_(0)
            control.ink_height = overlay.heightAnchor().constraintGreaterThanOrEqualToConstant_(0)
            container.addSubview_(overlay)
            preferred_height = container.heightAnchor().constraintEqualToConstant_(48)
            preferred_height.setPriority_(AppKit.NSLayoutPriorityDefaultHigh)
            AppKit.NSLayoutConstraint.activateConstraints_([
                overlay.leadingAnchor().constraintEqualToAnchor_(control.leadingAnchor()),
                overlay.trailingAnchor().constraintEqualToAnchor_(control.trailingAnchor()),
                overlay.topAnchor().constraintEqualToAnchor_(control.topAnchor()),
                overlay.bottomAnchor().constraintEqualToAnchor_(control.bottomAnchor()),
                control.ink_width, control.ink_height, preferred_height,
            ])
            control.setFont_(theme.mono_font(theme.TYPE["keycap"]))
            control.setDelegate_(self.delegate)
            control.setAccessibilityLabel_(tr("Digit {n}").format(n=index + 1))
            self.view.addArrangedSubview_(container)
            self.fields.append(control)
        self._held = [""] * digits

    @property
    def value(self):
        return "".join(control.stringValue() for control in self.fields)

    def clear(self):
        for control in self.fields:
            control.setStringValue_("")
        self._remember()

    def _remember(self):
        self._held = [control.stringValue() for control in self.fields]

    def focus(self, window):
        window.makeFirstResponder_(self.fields[0])

    def begin_editing(self, control):
        editor = control.currentEditor()
        if editor is None:
            return
        editor.setTextColor_(AppKit.NSColor.clearColor())
        editor.setInsertionPointColor_(theme.colour("ink"))
        font = control.font()
        inset = max(0.0, (editor.bounds().size.height - font.capHeight()) / 2 - (font.ascender() - font.capHeight()))
        editor.setTextContainerInset_(AppKit.NSMakeSize(0, inset))

    def end_editing(self, control):
        editor = getattr(control, "pair_editor", None)
        if editor is not None:
            editor.setTextContainerInset_(AppKit.NSMakeSize(0, 0))
            editor.setSelectedTextAttributes_(macos_compat.native_dictionary(control.pair_selected_attributes))
            AppKit.NSNotificationCenter.defaultCenter().removeObserver_name_object_(
                control, AppKit.NSTextViewDidChangeSelectionNotification, editor)
            control.pair_editor = None
            control.setNeedsDisplay_(True)
            control.ink_view.setNeedsDisplay_(True)

    def changed(self, control):
        index = self.fields.index(control)
        digits = "".join(character for character in control.stringValue() if character.isdigit())
        held = self._held[index]
        if len(digits) == 2 and held and held in digits:
            # One digit typed beside the one the box held, not a paste of two: it replaces it.
            digits = digits.replace(held, "", 1)
        if len(digits) > len(self.fields):
            # Never turn a pasted comparison number into a valid, shorter code.
            self.clear()
            return
        if len(digits) >= len(self.fields):
            for position, control_at in enumerate(self.fields):
                control_at.setStringValue_(digits[position] if position < len(digits) else "")
            target = self.fields[min(len(digits), len(self.fields) - 1)]
        elif len(digits) > 1:
            for offset, digit in enumerate(digits):
                if index + offset < len(self.fields):
                    self.fields[index + offset].setStringValue_(digit)
            filled = min(index + len(digits), len(self.fields))
            target = self.fields[filled] if filled < len(self.fields) else self.fields[-1]
        else:
            control.setStringValue_(digits[-1:] if digits else "")
            target = self.fields[index + 1] if digits and index + 1 < len(self.fields) else None
        self._remember()
        if target is not None and control.window() is not None:
            control.window().makeFirstResponder_(target)

    def command(self, control, selector):
        index = self.fields.index(control)
        if selector == "insertNewline:":
            self.on_submit(control)
            return True
        if selector == "deleteBackward:" and not control.stringValue() and index > 0:
            previous = self.fields[index - 1]
            previous.setStringValue_("")
            self._remember()
            control.window().makeFirstResponder_(previous)
            return True
        return False


class _PageList(AppKit.NSView):
    def isFlipped(self):
        return True

    def keyDown_(self, event):
        keys = event.charactersIgnoringModifiers()
        arrows = {AppKit.NSUpArrowFunctionKey: -1, AppKit.NSDownArrowFunctionKey: 1}
        direction = arrows.get(keys[0]) if keys else None
        if direction is None:
            objc.super(_PageList, self).keyDown_(event)
        else:
            self.owner.step(direction)


class _SidebarClip(AppKit.NSClipView):
    owner = None

    def setFrameSize_(self, size):
        changed = size != self.bounds().size
        objc.super(_SidebarClip, self).setFrameSize_(size)
        if changed:
            self.setNeedsLayout_(True)

    def layout(self):
        objc.super(_SidebarClip, self).layout()
        if self.owner is not None:
            self.owner.reveal_selection()


class _SidebarPageRow(_StatePressable):
    selected_fill = "well"

    def hitTest_(self, point):
        # Collapsed rows contain only an icon, which must not steal the row's hit target.
        hit = objc.super(_SidebarPageRow, self).hitTest_(point)
        return self if hit is not None else None


class Sidebar:
    """The window's page list under a link block that stays in view whichever page is open: the
    LED, the state word in its tone and the peer. Each row is a focusable control, and while one
    has focus the up and down arrows move the selection. `pages` is (key, name, SF Symbol, ...)
    per row; `on_select` gets the key of a row the user chose. `footer_text`, if given, is a quiet
    line pinned to the foot of the sidebar, opening `on_footer` when clicked."""

    def __init__(self, pages, on_select, footer_text=None, footer_label=None, on_footer=None):
        self.on_select = on_select
        self.keys = [page[0] for page in pages]
        self.selected = None
        self._sidebar_width = 176
        # The words start where the page names do, and the lamp sits in the icons' column.
        self._link_insets = (14, 36, 14, 12)
        self._peer_name = ""
        self.view = box("ground", cls=_ResponsiveView)
        self.view.owner = self
        column = stack(spacing=0)
        self.view.addSubview_(column)
        default_width = self.view.widthAnchor().constraintEqualToConstant_(176)
        default_width.setPriority_(AppKit.NSLayoutPriorityDefaultLow)
        bottom = column.bottomAnchor().constraintEqualToAnchor_(self.view.bottomAnchor())
        AppKit.NSLayoutConstraint.activateConstraints_([
            default_width,
            column.topAnchor().constraintEqualToAnchor_(self.view.topAnchor()),
            column.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
            column.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
        ])

        link = self.header = box()
        # The lamp's slot is one word-line tall, so it centres on the first line when a long
        # state word wraps onto a second, and wide enough that its glow is not clipped square.
        slot = size(box(), 16, 18)
        self.led = LED()
        slot.addSubview_(self.led.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.led.view.centerXAnchor().constraintEqualToAnchor_(slot.centerXAnchor()),
            self.led.view.centerYAnchor().constraintEqualToAnchor_(slot.centerYAnchor()),
        ])
        self.word = Label("", theme.SIDEBAR_WORD, 700, wrap=True)
        self.peer = Label("", theme.TYPE["small"] - 1, ink="ink_3", wrap=True)
        self.response_time = Label("", theme.TYPE["small"], ink="ink_3", wrap=True)
        self.response_time.view.setHidden_(True)
        self._peer_width = self.peer.view.widthAnchor().constraintEqualToConstant_(
            self._sidebar_width - self._link_insets[1] - self._link_insets[3])
        squeeze(self.peer.view)
        for text_view in (self.word.view, self.peer.view, self.response_time.view):
            text_view.setContentCompressionResistancePriority_forOrientation_(
                AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical
            )
        words = stack(spacing=2)
        self.link_words = words
        add(words, self.word.view)
        add(words, self.peer.view)
        add(words, self.response_time.view)
        self._peer_width.setPriority_(AppKit.NSLayoutPriorityRequired)
        self._peer_width.setActive_(True)
        link.addSubview_(words)
        link.addSubview_(slot)
        top, leading, under, trailing = self._link_insets
        self._link_open = [
            words.topAnchor().constraintEqualToAnchor_constant_(link.topAnchor(), top),
            words.leadingAnchor().constraintEqualToAnchor_constant_(link.leadingAnchor(), leading),
            link.bottomAnchor().constraintEqualToAnchor_constant_(words.bottomAnchor(), under),
            link.trailingAnchor().constraintEqualToAnchor_constant_(words.trailingAnchor(), trailing),
            slot.leadingAnchor().constraintEqualToAnchor_constant_(link.leadingAnchor(), 16),
        ]
        # The icon rail keeps only the lamp, centred in a header the height of a page row.
        self._link_rail = [
            link.heightAnchor().constraintEqualToConstant_(top * 2 + 18),
            slot.centerXAnchor().constraintEqualToAnchor_(link.centerXAnchor()),
        ]
        AppKit.NSLayoutConstraint.activateConstraints_(self._link_open + [
            slot.topAnchor().constraintEqualToAnchor_constant_(link.topAnchor(), top),
        ])
        add(column, link)
        self.response_rail = Label("", theme.TYPE["small"], ink="ink_3", align=AppKit.NSTextAlignmentCenter)
        self.response_rail.view.setHidden_(True)
        add(column, self.response_rail.view)
        column.setCustomSpacing_afterView_(6, self.response_rail.view)
        rule = self.rule = add(column, hairline())
        column.setCustomSpacing_afterView_(8, rule)

        rows = self.page_rows = _autolayout(_PageList.alloc().init())
        rows.owner = self
        self._list_stack = list_stack = stack(spacing=1)
        self._task_headings = []
        self.by_task = False
        rows.addSubview_(list_stack)
        AppKit.NSLayoutConstraint.activateConstraints_([
            list_stack.topAnchor().constraintEqualToAnchor_(rows.topAnchor()),
            list_stack.leadingAnchor().constraintEqualToAnchor_(rows.leadingAnchor()),
            list_stack.trailingAnchor().constraintEqualToAnchor_(rows.trailingAnchor()),
            list_stack.bottomAnchor().constraintEqualToAnchor_(rows.bottomAnchor()),
        ])
        self.symbols_available = hasattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_")
        self.rows = {}
        self.row_insets = []
        self.row_widths = []
        self.dot_insets = []
        self.alpha_marks = {}
        for index, (key, name, symbol, *_rest) in enumerate(pages):
            row = pressable(lambda key=key: self._choose(key), role=AppKit.NSAccessibilityRadioButtonRole,
                            cls=_SidebarPageRow)
            name = tr(name)
            row.setAccessibilityLabel_(name)
            row.setToolTip_(tr("{name} ⌘{key}").format(name=name, key=index + 1))
            row.ring_inset = 2.0
            row.sidebar_owner = self
            row.heightAnchor().constraintGreaterThanOrEqualToConstant_(32).setActive_(True)
            preferred_height = row.heightAnchor().constraintEqualToConstant_(32)
            preferred_height.setPriority_(AppKit.NSLayoutPriorityDefaultHigh)
            preferred_height.setActive_(True)
            row.setContentHuggingPriority_forOrientation_(
                AppKit.NSLayoutPriorityDefaultHigh, AppKit.NSLayoutConstraintOrientationVertical
            )
            row_width = row.widthAnchor().constraintEqualToAnchor_(self.view.widthAnchor())
            self.row_widths.append(row_width)
            icon = size(_autolayout(AppKit.NSImageView.alloc().init()), 16, 16)
            image = macos_compat.system_symbol(AppKit, symbol)
            self.symbols_available = self.symbols_available and (not symbol or image is not None)
            icon.setImage_(image)
            icon.setHidden_(image is None)
            macos_compat.configure_symbol(AppKit, icon, 13)
            words = Label(name, theme.TYPE["small"], ink="ink_2", wrap=False)
            words.view.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
            squeeze(words.view)
            words.view.setContentCompressionResistancePriority_forOrientation_(
                AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical
            )
            dot = size(box(radius=3), 6, 6)
            dot.setHidden_(True)
            line = stack(vertical=False, spacing=4)
            line.addArrangedSubview_(icon)
            line.addArrangedSubview_(hug(words.view, AppKit.NSLayoutPriorityDefaultLow))
            surface = core_alpha.page_mark(key, sidebar=True)
            if core_alpha.marked(surface):
                mark = AlphaBadge(surface)
                line.addArrangedSubview_(mark.view)
                self.alpha_marks[key] = mark
                row.setAccessibilityHelp_(tr(core_alpha.tip(surface)))
            row.addSubview_(line)
            row.addSubview_(dot)
            dot_inset = row.trailingAnchor().constraintEqualToAnchor_constant_(dot.trailingAnchor(), 8)
            self.dot_insets.append(dot_inset)
            AppKit.NSLayoutConstraint.activateConstraints_([
                dot_inset,
                dot.centerYAnchor().constraintEqualToAnchor_(row.centerYAnchor()),
            ])
            AppKit.NSLayoutConstraint.activateConstraints_([
                line.centerYAnchor().constraintEqualToAnchor_(row.centerYAnchor()),
                line.centerXAnchor().constraintEqualToAnchor_(row.centerXAnchor()),
                line.topAnchor().constraintGreaterThanOrEqualToAnchor_constant_(row.topAnchor(), 6),
                row.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(line.bottomAnchor(), 6),
            ])
            inset = line.widthAnchor().constraintEqualToAnchor_constant_(row.widthAnchor(), -8)
            inset.setActive_(True)
            self.row_insets.append(inset)
            bar = box()
            row.addSubview_(bar)
            AppKit.NSLayoutConstraint.activateConstraints_([
                bar.leadingAnchor().constraintEqualToAnchor_(row.leadingAnchor()),
                bar.topAnchor().constraintEqualToAnchor_(row.topAnchor()),
                bar.bottomAnchor().constraintEqualToAnchor_(row.bottomAnchor()),
                bar.widthAnchor().constraintEqualToConstant_(2),
            ])
            add(list_stack, row)
            self.rows[key] = (name, row, icon, words, bar, dot)
        spacer = box()
        hug(spacer, AppKit.NSLayoutPriorityDefaultLow, horizontal=False)
        add(list_stack, spacer)
        scroll = self.navigation_scroll = _autolayout(AppKit.NSScrollView.alloc().init())
        scroll.setDrawsBackground_(False)
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        scroll.setAutohidesScrollers_(True)
        scroll.setScrollerStyle_(AppKit.NSScrollerStyleOverlay)
        clip = _SidebarClip.alloc().init()
        clip.owner = self
        clip.setDrawsBackground_(False)
        scroll.setContentView_(clip)
        scroll.setDocumentView_(rows)
        # The document owns the rows' natural height, independently of the viewport.
        shrink = rows.heightAnchor().constraintEqualToConstant_(0)
        shrink.setPriority_(1)
        shrink.setActive_(True)
        document_bridge = [
            rows.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
            rows.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
            rows.widthAnchor().constraintEqualToAnchor_(clip.widthAnchor()),
        ]
        for constraint in document_bridge:
            constraint.setPriority_(490)
        AppKit.NSLayoutConstraint.activateConstraints_(document_bridge + [
            rows.heightAnchor().constraintGreaterThanOrEqualToConstant_(0),
            scroll.heightAnchor().constraintGreaterThanOrEqualToConstant_(0),
        ])
        add(column, scroll)
        AppKit.NSLayoutConstraint.activateConstraints_(self.row_widths)

        if footer_text and on_footer is not None:
            footer = pressable(on_footer)
            footer.pointer_cursor = True
            footer.setAccessibilityLabel_(footer_label or footer_text)
            footer.setToolTip_(f'{footer_label or footer_text}\n{footer_text}')
            footer_label_view = Label(footer_text, theme.TYPE["small"], ink="ink_3", wrap=True)
            self.footer_words = footer_label_view
            footer.addSubview_(footer_label_view.view)
            # A slim right inset, with nothing beside the text: the address is 144pt of a 180pt
            # sidebar and wrapped onto a third line at the default window width at 14.
            pin(footer_label_view.view, footer, (8, 16, 8, 4))
            # Collapsed to the icon rail, the hidden address still wrapped into a 36pt column and
            # held the footer 86pt tall over the last page row at the minimum window height.
            self.footer_text_bottom = next(
                constraint for constraint in footer.constraints()
                if constraint.firstItem() == footer and constraint.secondItem() == footer_label_view.view
                and constraint.firstAttribute() == AppKit.NSLayoutAttributeBottom)
            self.footer_collapsed_height = footer.heightAnchor().constraintEqualToConstant_(36)
            self.footer_icon = size(_autolayout(AppKit.NSImageView.alloc().init()), 18, 18)
            self.footer_icon.setImage_(macos_compat.system_symbol(AppKit, 'arrow.up.right.square', footer_label))
            self.footer_icon.setContentTintColor_(theme.colour('ink_3'))
            self.footer_icon.setHidden_(True)
            footer.addSubview_(self.footer_icon)
            AppKit.NSLayoutConstraint.activateConstraints_([
                self.footer_icon.centerXAnchor().constraintEqualToAnchor_(footer.centerXAnchor()),
                self.footer_icon.centerYAnchor().constraintEqualToAnchor_(footer.centerYAnchor()),
                footer.heightAnchor().constraintGreaterThanOrEqualToConstant_(36),
            ])
            self.view.addSubview_(footer)
            AppKit.NSLayoutConstraint.activateConstraints_([
                footer.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
                footer.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
                footer.bottomAnchor().constraintEqualToAnchor_(self.view.bottomAnchor()),
            ])
            bottom = column.bottomAnchor().constraintEqualToAnchor_(footer.topAnchor())
        bottom.setActive_(True)

    def set_by_task(self, enabled):
        """Move the live rows in place, keeping shortcuts and badges tied to page keys."""
        from core.settings_catalogue import sidebar_groups

        if self.by_task == enabled:
            return
        self.by_task = enabled
        column = self._list_stack
        for heading in self._task_headings:
            column.removeArrangedSubview_(heading)
            heading.removeFromSuperview()
        self._task_headings.clear()
        self.keys = []
        views = []
        # rows stays in the original order, paired with the width and inset constraints.
        for title, keys in sidebar_groups(self.rows, enabled):
            if title:
                heading = stack(spacing=0)
                heading.setEdgeInsets_((8, 16, 3, 12))
                add(heading, label(tr(title), theme.TYPE["small"], 600, ink="ink_3", wrap=True))
                add(column, heading)
                self._task_headings.append(heading)
                views.append(heading)
            self.keys.extend(keys)
            views.extend(self.rows[key][1] for key in keys)
        for index, view in enumerate(views):
            column.insertArrangedSubview_atIndex_(view, index)
        for heading in self._task_headings:
            heading.setHidden_(getattr(self, "collapsed", False))
        self._reveal_state = None
        self.navigation_scroll.contentView().setNeedsLayout_(True)

    def select(self, key):
        previous = self.selected
        self.selected = key
        if previous is None:
            changed = self.rows
        elif previous == key:
            changed = ()
        else:
            changed = (previous, key)
        for page in changed:
            if page not in self.rows:
                continue
            _name, row, icon, words, bar, _dot = self.rows[page]
            on = page == key
            row.selected = on
            row.refresh_colours()
            paint(bar, "signal" if on else None)
            words.set(ink="ink" if on else "ink_2", weight=600 if on else 400)
            icon.setContentTintColor_(theme.colour("ink" if on else "ink_3"))
            row.setAccessibilityValue_(1 if on else 0)
            if page in self.alpha_marks:
                self._fit_alpha_mark(page, self._sidebar_width)
        window = self.view.window()
        responder = window.firstResponder() if window else None
        if window and responder in [values[1] for values in self.rows.values()] and getattr(window, 'keyboard_navigation', False):
            window.makeFirstResponder_(self.rows[key][1])
        self.refresh_focus()
        self.reveal_selection()

    def reveal_selection(self):
        clip = self.navigation_scroll.contentView()
        size = clip.bounds().size
        state = (self.selected, size.width, size.height)
        if self.selected not in self.rows or size.height <= 0 or state == getattr(self, '_reveal_state', None):
            return
        self._reveal_state = state
        self.rows[self.selected][1].scrollRectToVisible_(self.rows[self.selected][1].bounds())

    def refresh_focus(self):
        window = self.view.window()
        for key, (_name, row, *_rest) in self.rows.items():
            row._ring(bool(window and getattr(window, 'keyboard_navigation', False)
                           and key == self.selected and window.firstResponder() == row))

    def set_collapsed(self, collapsed):
        collapsed = bool(collapsed and self.symbols_available)
        if collapsed == getattr(self, 'collapsed', None):
            return
        self.collapsed = collapsed
        self.link_words.setHidden_(collapsed)
        for heading in self._task_headings:
            heading.setHidden_(collapsed)
        self._reveal_state = None
        AppKit.NSLayoutConstraint.deactivateConstraints_(self._link_open if collapsed else self._link_rail)
        AppKit.NSLayoutConstraint.activateConstraints_(self._link_rail if collapsed else self._link_open)
        self.response_rail.view.setHidden_(not collapsed or not getattr(self, "_response_connected", False))
        for (_name, _row, _icon, words, _bar, dot), inset, width, dot_inset in zip(
                self.rows.values(), self.row_insets, self.row_widths, self.dot_insets):
            words.view.setHidden_(collapsed)
            inset.setConstant_(-26 if collapsed else -32)
            width.setConstant_(-12 if collapsed else 0)
            dot_inset.setConstant_(0 if collapsed else 8)
        if hasattr(self, 'footer_words'):
            self.footer_words.view.setHidden_(collapsed)
            self.footer_icon.setHidden_(not collapsed)
            if collapsed:
                self.footer_text_bottom.setActive_(False)
                self.footer_collapsed_height.setActive_(True)
            else:
                self.footer_collapsed_height.setActive_(False)
                self.footer_text_bottom.setActive_(True)

    def arrange(self, width):
        if width > 0 and width != self._sidebar_width:
            self._sidebar_width = width
            self._fit_peer()

    def fit_alpha_marks(self, width):
        """Shows a page's Alpha mark only where it fits beside the whole name at this sidebar
        `width`; the page's own heading carries it whenever the row cannot."""
        if width > 0 and width != self._sidebar_width:
            self._sidebar_width = width
            self._fit_peer()
        for key in self.alpha_marks:
            self._fit_alpha_mark(key, width)

    def _fit_alpha_mark(self, key, width):
        words = self.rows[key][3].view
        badge = self.alpha_marks[key].view
        need = 32 + 18 + 10 + words.intrinsicContentSize().width + 8 + badge.fittingSize().width
        badge.setHidden_(bool(getattr(self, "collapsed", False)) or need > width)

    def _measure_peer(self, candidate):
        return math.ceil(attributed(candidate, self.peer.size, self.peer.weight, self.peer.ink).size().width)

    def _fit_word(self, word, available):
        """"On {name}" keeps to one line, cut off like the computer name; any other state word that
        is too long stops at two. The tooltip has all of it."""
        def measure(candidate):
            return math.ceil(attributed(candidate, self.word.size, self.word.weight, self.word.ink).size().width)

        lines = peerlist.wrap_peer_name(word, available, measure).split("\n")
        if getattr(self, "_word_names_peer", False):
            self.word.set(peerlist.elide_peer_name(word, available, measure))
        elif len(lines) > 2:
            self.word.set(lines[0].rstrip() + "\n" + peerlist.elide_peer_name("".join(lines[1:]), available, measure))
        else:
            self.word.set(word)
        self.word.view.setAccessibilityLabel_(word)

    def _fit_peer(self):
        peer = getattr(self, "_peer_name", "") or ""
        # windowDidResize_ can ask us to fit the target sidebar width before AppKit
        # updates this view's bounds. Prefer that target over the previous frame.
        sidebar_width = self._sidebar_width or self.view.bounds().size.width or 176
        # Child bounds still contain the previous width while the sidebar handles a resize.
        words_width = max(1.0, sidebar_width - self._link_insets[1] - self._link_insets[3])
        available = max(1.0, words_width - 4.0)
        self._peer_width.setConstant_(words_width)
        # Every status tick lands here: an unchanged name at an unchanged width must cost nothing.
        word = getattr(self, "_word_text", "")
        key = (peer, word, getattr(self, "_word_names_peer", False), round(words_width, 1))
        if key == getattr(self, "_peer_fit_key", None):
            return
        self._peer_fit_key = key
        self._fit_word(word, available)
        self.peer.view.setPreferredMaxLayoutWidth_(words_width)
        formatted = peerlist.elide_peer_name(peer, available, self._measure_peer) if peer else ""
        self.peer.set(formatted)
        self.peer.view.setToolTip_(peer)
        self.peer.view.setAccessibilityLabel_(peer)

    def step(self, direction):
        set_keyboard_navigation(self.view.window(), True)
        index = min(max(self.keys.index(self.selected) + direction, 0), len(self.keys) - 1)
        key = self.keys[index]
        self._choose(key)
        row = self.rows[key][1]
        if row.window() is not None:
            row.window().makeFirstResponder_(row)
        self.refresh_focus()

    def _choose(self, key):
        self.on_select(key)

    def set_link(self, state, peer, response_time_ms=None, connected=False):
        self._response_connected = connected
        self._peer_name = peer or ""
        self.led.set(state.led, state.blink)
        self._word_text = state.word
        self._word_names_peer = getattr(state, "key", "") == "windows"
        self.word.set(ink=state.tone)
        self._fit_peer()
        # "On {name}" has already said which computer.
        named = state.word == tr("On {name}").format(name=self._peer_name)
        self.peer.view.setHidden_(not self._peer_name or named)
        if connected:
            response = tr("Response time: {value} ms").format(value=response_time_ms) if response_time_ms is not None else tr("Response time: —")
            spoken_response = response if response_time_ms is not None else tr("Response time: no fresh measurement")
        else:
            response = spoken_response = ""
        self.response_time.set(response)
        self.response_time.view.setHidden_(not connected)
        self.response_rail.set(f"{response_time_ms} ms" if response_time_ms is not None else "—")
        self.response_rail.view.setAccessibilityLabel_(spoken_response)
        self.response_rail.view.setHidden_(not connected or not getattr(self, "collapsed", False))
        description = ", ".join(part for part in (state.word, peer, spoken_response) if part)
        if self.header.accessibilityLabel() != description:
            self.header.setAccessibilityLabel_(description)
        if self.header.toolTip() != description:
            self.header.setToolTip_(description)

    def set_dots(self, marks):
        for page, (name, row, _icon, _words, _bar, dot) in self.rows.items():
            if page == 'audio':
                continue
            tone = marks.get(page)
            dot.setHidden_(tone is None)
            if tone is not None:
                paint(dot, tone)
            # Translators: {name} is a settings page name.
            row.setAccessibilityLabel_(name if tone is None else tr("{name}, needs attention").format(name=name))

    def set_audio_pending(self, pending):
        entry = self.rows.get('audio')
        if entry is not None:
            from core.audio_page_model import PENDING_AUDIO_CAPTION

            name, row, _icon, _words, _bar, dot = entry
            if dot.isHidden() == pending:
                dot.setHidden_(not pending)
                if pending:
                    paint(dot, 'signal')
                row.setAccessibilityLabel_(tr(PENDING_AUDIO_CAPTION) if pending else name)


class _Overlay(AppKit.NSView):
    """A view over its host that draws and takes no clicks: the ring's own layer tree. A layer
    added straight onto a stack view's backing layer is never drawn."""

    def hitTest_(self, _point):
        return None

    def isAccessibilityElement(self):
        return False

    def ringPositionChanged_(self, _notification):
        reference = getattr(self, "ring_owner", None)
        owner = reference() if reference is not None else None
        if owner is not None and owner.target is not None:
            owner.follow(owner.target)


class Ring:
    """The one ring round a group's chosen tile or chip. It lives over `host`, above what it rings,
    and slides from the old choice to the new. Tile layout and ancestor frame changes both
    carry the ring with a reflow."""

    def __init__(self, host, radius, inset=0.0):
        self.overlay = _autolayout(_Overlay.alloc().init())
        self.overlay.setWantsLayer_(True)
        host.addSubview_(self.overlay)
        pin(self.overlay, host)
        self.host = self.overlay
        self.inset = inset
        self.target = None
        self.enabled = True
        self.overlay.ring_owner = weakref.ref(self)
        self.layer = Quartz.CALayer.layer()
        self.layer.setBorderWidth_(2)
        self.layer.setCornerRadius_(radius)
        self.layer.setHidden_(True)
        self.overlay.layer().addSublayer_(self.layer)
        self.inner = Quartz.CALayer.layer()
        self.inner.setBorderWidth_(1)
        self.inner.setCornerRadius_(max(0, radius - 2))
        self.layer.addSublayer_(self.inner)

    def show(self, target, enabled=True):
        moving = self.target is not None and target is not None and target != self.target
        self.target, self.enabled = target, enabled
        centre = AppKit.NSNotificationCenter.defaultCenter()
        centre.removeObserver_name_object_(self.overlay, AppKit.NSViewFrameDidChangeNotification, None)
        if target is not None:
            target.ring_owner = self
            # A group's frame can move without changing its tile's own frame or layout.
            ancestor = target
            while ancestor is not None and ancestor != self.host.superview():
                ancestor.setPostsFrameChangedNotifications_(True)
                centre.addObserver_selector_name_object_(
                    self.overlay, "ringPositionChanged:", AppKit.NSViewFrameDidChangeNotification, ancestor
                )
                ancestor = ancestor.superview()
        motion.transaction(moving and motion.live(self.host))
        self.layer.setHidden_(target is None)
        if target is not None:
            self.layer.setFrame_(self._frame(target))
        theme.tint(self.layer, border="ink" if enabled else "rule")
        theme.tint(self.inner, border='ground')
        self.inner.setFrame_(AppKit.NSInsetRect(self.layer.bounds(), 2, 2))
        Quartz.CATransaction.commit()

    def follow(self, view):
        if view is not self.target:
            return
        motion.transaction(False)
        self.layer.setFrame_(self._frame(view))
        self.inner.setFrame_(AppKit.NSInsetRect(self.layer.bounds(), 2, 2))
        Quartz.CATransaction.commit()

    def _frame(self, target):
        rect = target.convertRect_toView_(target.bounds(), self.host)
        return AppKit.NSInsetRect(rect, self.inset, self.inset)


class _CellLayout:
    """A grid owns cached bridge calls; native controls and captions refer back weakly."""

    def __init__(self, view, content):
        self.content = content
        self.set_frame = view.setFrame_
        self.style = isinstance(content, _TileContent)
        self.selected = not view.selection_mark.isHidden()
        self.mark_frame, self.check_frame = view.selection_mark.setFrame_, view.selection_check.setFrame_
        self.mark_size = view.selection_size
        self.size, self.ring_frame, self.ring_inset = None, None, None
        reference = weakref.ref(self)
        view._cell_layout = reference
        view.selection_mark.setAutoresizingMask_(0)
        view.selection_check.setAutoresizingMask_(0)
        content.name._cell_layout = reference
        if self.style:
            content.detail._cell_layout = reference
            content.preview.setAutoresizingMask_(0)
            content.name.view.setAutoresizingMask_(0)
            content.detail.view.setAutoresizingMask_(0)
        else:
            content.chip.setAutoresizingMask_(0)
            content.name.view.setAutoresizingMask_(0)
            content.chip.gradient.setAutoresizingMask_(0)

    def arrange(self, size):
        self.size = size
        width, height = size.width, size.height
        if self.style:
            self.content.arrange(size, selected=self.selected)
            if self.selected:
                _dimensions, caption, _selected = self.content.last_size
                name_height, detail_height = self.content.measurements[(max(1, width - 16), caption)]
                preview_height = max(1, min(max(1, width - 16) / 2,
                                            height - name_height - detail_height - 26))
                mark_y = height - 14 - preview_height - name_height + (name_height - self.mark_size) / 2
                frame = ((8, mark_y), (self.mark_size, self.mark_size))
        else:
            self.content.arrange(size)
            frame = ((width - 24, height - 24), (self.mark_size, self.mark_size))
        if self.selected:
            self.mark_frame(frame)
            self.check_frame(frame)
        if self.ring_frame is not None:
            inset = self.ring_inset
            self.ring_frame(((inset, inset), (width - 2 * inset, height - 2 * inset)))

    def refresh(self):
        if self.size is not None:
            Quartz.CATransaction.begin()
            Quartz.CATransaction.setDisableActions_(True)
            try:
                self.arrange(self.size)
            finally:
                Quartz.CATransaction.commit()

    def set_ring(self, ring, inset):
        self.ring_frame, self.ring_inset = ring.setFrame_, inset
        self.refresh()


class ChoiceGrid:
    """Each family wraps within its own equal-width grid; partial rows keep that width."""
    def __init__(self, view, cells, owner, swatches=False, keep_columns=False):
        self.view, self.cells, self.owner = view, cells, owner
        self.swatches = swatches
        # A style group shorter than a row keeps its family's tile width, so a lone Aperture is
        # the size of the tiles above and below it rather than the whole row.
        self.keep_columns = keep_columns
        self.columns = None
        self.last_width = None
        self.height = view.heightAnchor().constraintEqualToConstant_(0)
        self.height.setActive_(True)
        self.set_height = self.height.setConstant_
        self.cell_layouts = [_CellLayout(cell, cell.tile_content) for cell in cells]
        for width in (0, 368, 568):
            self.arrange(width)

    def arrange(self, width):
        column = width + 32
        count = (5 if column >= 600 else 3 if column >= 400 else 2) if self.swatches else (3 if column >= 600 else 2 if column >= 400 else 1)
        if not self.keep_columns:
            count = min(count, len(self.cells))
        if width == self.last_width:
            return
        self.last_width = width
        self.columns = self.owner.columns = count
        gap = 8 if self.swatches else 12
        cell_width = max(0, (width - gap * (count - 1)) / count)
        cell_height = 68 if self.swatches else cell_width * 116 / 152 if self.owner.aspect else 116
        rows = math.ceil(len(self.cells) / count)
        height = rows * cell_height + (rows - 1) * gap
        self.set_height(height)
        dimensions = SimpleNamespace(width=cell_width, height=cell_height)
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        try:
            for index, cell in enumerate(self.cell_layouts):
                row, column = divmod(index, count)
                cell.set_frame(((column * (cell_width + gap), height - (row + 1) * cell_height - row * gap),
                                (cell_width, cell_height)))
                cell.arrange(dimensions)
        finally:
            Quartz.CATransaction.commit()


class _TileContent:
    """Keep preview geometry out of the page's constraint engine during live resize."""
    CHECK_ROOM = 22
    def __init__(self, preview, name, detail):
        self.preview, self.name, self.detail = preview, name, detail
        self.last_size = None
        self.measurements = {}
        self.preview_frame, self.preview_layout = preview.setFrame_, preview.setNeedsLayout_
        self.name_frame, self.name_display = name.view.setFrame_, name.view.setNeedsDisplay_
        self.detail_frame, self.detail_display = detail.view.setFrame_, detail.view.setNeedsDisplay_
        self.attributed_values = {name: name.view.attributedStringValue, detail: detail.view.attributedStringValue}
        AppKit.NSLayoutConstraint.deactivateConstraints_([
            c for c in preview.constraints()
            if c.firstItem() == preview and c.secondItem() in (None, preview)
        ])

    def arrange(self, size, selected=False):
        dimensions = (size.width, size.height)
        caption = tuple((label.text, label.size, label.weight) for label in (self.name, self.detail))
        if (dimensions, caption, selected) == self.last_size:
            return
        self.last_size = (dimensions, caption, selected)
        width, height = dimensions
        text_width = max(1, width - 16)
        # The name always leaves room for the check it shows while chosen, so choosing a tile
        # moves its name and nothing else.
        name_width = max(1, text_width - self.CHECK_ROOM)
        key = (text_width, caption)
        heights = self.measurements.get(key)
        if heights is None:
            heights = [math.ceil(self.attributed_values[label]().boundingRectWithSize_options_(
                (room, 1000), AppKit.NSStringDrawingUsesLineFragmentOrigin).size.height)
                       for label, room in ((self.name, name_width), (self.detail, text_width))]
            if len(self.measurements) >= 64:
                self.measurements.clear()
            self.measurements[key] = heights
        name_height, detail_height = heights
        preview_height = max(1, min(text_width / 2, height - name_height - detail_height - 26))
        preview_width = preview_height * 2
        self.preview_frame(((width / 2 - preview_width / 2, height - 8 - preview_height),
                               (preview_width, preview_height)))
        self.preview_layout(True)
        self.name_frame(((8 + (self.CHECK_ROOM if selected else 0), height - 14 - preview_height - name_height),
                                 (name_width, name_height)))
        self.detail_frame(((8, height - 18 - preview_height - name_height - detail_height),
                                   (text_width, detail_height)))
        self.name_display(True)
        self.detail_display(True)


class _SwatchContent:
    def __init__(self, chip, name):
        self.chip, self.name = chip, name
        self.last_size = None
        self.chip_frame, self.name_frame = chip.setFrame_, name.view.setFrame_
        self.gradient_frame = chip.gradient.setFrame_
        self.chip_layout = chip.setNeedsLayout_ if isinstance(chip, _LayoutChip) else None
        self.name_display = name.view.setNeedsDisplay_
        AppKit.NSLayoutConstraint.deactivateConstraints_(list(chip.constraints()))

    def arrange(self, size):
        dimensions = (size.width, size.height)
        if dimensions == self.last_size:
            return
        self.last_size = dimensions
        width, height = dimensions
        chip_size = (max(0, width - 6), 28)
        self.chip_frame(((3, height - 31), chip_size))
        if self.chip_layout is not None:
            self.chip_layout(True)
        self.name_frame(((3, 3), (max(0, width - 6), max(0, height - 39))))
        self.gradient_frame(((0, 0), chip_size))
        self.name_display(True)


class ChoiceTiles:
    """A row or stack of preview cards. Style families use the full-width stacked form."""

    def __init__(self, choices, on_change=None, columns=None, tile_width=None, vertical=False, responsive=False, aspect=True,
                 keep_columns=False):
        self.on_change = on_change
        self._value = None
        self.enabled = True
        self.tiles = []
        self.values = [choice[0] for choice in choices]
        self.previews = [choice[3] for choice in choices]
        self.vertical = vertical
        self.aspect = aspect
        self.view = _autolayout(_ResponsiveView.alloc().init()) if responsive else stack(vertical=vertical, spacing=8 if vertical else 10)
        if vertical and not responsive:
            self.view.setContentCompressionResistancePriority_forOrientation_(
                AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
            )
        if not responsive:
            self.view.setDistribution_(AppKit.NSStackViewDistributionFill if vertical
                                       else AppKit.NSStackViewDistributionFillEqually)
            self.view.setAlignment_(AppKit.NSLayoutAttributeWidth if vertical else AppKit.NSLayoutAttributeTop)
        for value, title, detail, preview in choices:
            tile = pressable(lambda value=value: self._choose(value), "ground", "rule", theme.RADIUS["segment"],
                             role=AppKit.NSAccessibilityRadioButtonRole,
                             cls=Pressable if responsive else _LayoutPressable)
            if vertical:
                tile.tile_selected = False
                tile.tile_hovered = False
                tile.set_tile_state()
                tile.setContentCompressionResistancePriority_forOrientation_(
                    AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
                )
            tile.setAccessibilityLabel_(title)
            tile.add_selection_mark()
            if responsive:
                name = Label(title, theme.TYPE["body"], 600, wrap=True, preview=True)
                words = Label(detail, theme.TYPE["small"], ink="ink_3", wrap=True, preview=True)
                for child in (preview, name.view, words.view):
                    tile.addSubview_(child)
                tile.tile_content = _TileContent(preview, name, words)
                self.view.addSubview_(tile)
                self.tiles.append((value, tile, name))
                continue
            column = stack(spacing=6)
            if vertical:
                column.setAlignment_(AppKit.NSLayoutAttributeWidth)
                column.setContentCompressionResistancePriority_forOrientation_(
                    AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
                )
            add(column, preview)
            if vertical:
                preview.setContentCompressionResistancePriority_forOrientation_(
                    AppKit.NSLayoutPriorityDefaultLow, AppKit.NSLayoutConstraintOrientationHorizontal
                )
            column.setCustomSpacing_afterView_(10, preview)
            name = Label(title, theme.TYPE["body"], 600, wrap=True)
            words = Label(detail, theme.TYPE["small"], ink="ink_3", wrap=True)
            # A narrow tile wraps its detail onto more lines; the row grows to fit rather than
            # squeezing the title or the last line out.
            for view in (name.view, words.view):
                view.setContentCompressionResistancePriority_forOrientation_(
                    AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationVertical
                )
            add(column, name.view)
            add(column, words.view)
            tile.addSubview_(column)
            if vertical:
                self.view.addArrangedSubview_(tile)
                AppKit.NSLayoutConstraint.activateConstraints_([
                    tile.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
                    tile.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
                    column.topAnchor().constraintEqualToAnchor_constant_(tile.topAnchor(), 8),
                    column.leadingAnchor().constraintEqualToAnchor_constant_(tile.leadingAnchor(), 8),
                    tile.trailingAnchor().constraintEqualToAnchor_constant_(column.trailingAnchor(), 8),
                    tile.bottomAnchor().constraintEqualToAnchor_constant_(column.bottomAnchor(), 12),
                ])
            else:
                # Top-aligned, with the slack below so each preview and caption keep the same gap.
                AppKit.NSLayoutConstraint.activateConstraints_([
                    column.topAnchor().constraintEqualToAnchor_constant_(tile.topAnchor(), 8),
                    column.leadingAnchor().constraintEqualToAnchor_constant_(tile.leadingAnchor(), 8),
                    tile.trailingAnchor().constraintEqualToAnchor_constant_(column.trailingAnchor(), 8),
                    tile.bottomAnchor().constraintGreaterThanOrEqualToAnchor_constant_(column.bottomAnchor(), 12),
                ])
            if not vertical:
                self.view.addArrangedSubview_(tile)
                if tile_width is not None:
                    tile.widthAnchor().constraintEqualToConstant_(tile_width).setActive_(True)
                tile.heightAnchor().constraintEqualToAnchor_(self.view.heightAnchor()).setActive_(True)
            self.tiles.append((value, tile, name))
        if not vertical:
            _pad(self.view, columns, len(choices))
        self.ring = None if vertical else Ring(self.view, theme.RADIUS["segment"])
        self.ring_shared = False
        if responsive:
            self.grid = ChoiceGrid(self.view, [tile for _, tile, _ in self.tiles], self, keep_columns=keep_columns)
            self.view.owner = self.grid
            self.grid.arrange(640)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        chosen_tile = None
        for candidate, tile, name in self.tiles:
            chosen = candidate == value
            tile.show_selection_mark(chosen)
            if chosen:
                chosen_tile = tile
            name.set(ink="ink" if self.enabled else "ink_3")
            tile.setAccessibilityValue_(1 if chosen else 0)
            if self.vertical:
                tile.set_tile_state(selected=chosen)
        if self.ring is not None and (chosen_tile is not None or not self.ring_shared):
            self.ring.show(chosen_tile, self.enabled)

    def set_enabled(self, enabled):
        if enabled == self.enabled:
            return
        self.enabled = enabled
        self.view.setAlphaValue_(1.0 if enabled else 0.45)
        for _value, tile, _name in self.tiles:
            tile.enabled = enabled
        self.value = self._value

    def set_detail(self, value, detail):
        for candidate, tile, _name in self.tiles:
            if candidate == value:
                tile.tile_content.detail.set(detail)
                tile.setNeedsLayout_(True)
                return

    def _choose(self, value):
        if value == self._value:
            return
        self.value = value
        if self.on_change is not None:
            self.on_change(value)


class _Chip(AppKit.NSView):
    # A responsive chip's grid sets its gradient and its ring follows frame-change notifications;
    # the class defaults let both attributes be set on it without a Python layout pass.
    ring_owner = None
    gradient = None


class _LayoutChip(_Chip):
    def layout(self):
        objc.super(_LayoutChip, self).layout()
        gradient = getattr(self, "gradient", None)
        if gradient is not None:
            Quartz.CATransaction.begin()
            Quartz.CATransaction.setDisableActions_(True)
            gradient.setFrame_(self.bounds())
            Quartz.CATransaction.commit()
        owner = getattr(self, "ring_owner", None)
        if owner is not None:
            owner.follow(self)


class Swatches:
    """One colour of several: a chip of each palette's gradient over its name, the chosen chip ringed
    in ink. `.value` reads and writes the palette name. A choice is (name, title), coloured from
    theme.PALETTES, or (name, title, hex colours); `columns` pads as ChoiceTiles does."""

    def __init__(self, choices, on_change=None, columns=None, responsive=False):
        self.on_change = on_change
        self._value = None
        self.enabled = True
        self.cells = []
        self.values = [choice[0] for choice in choices]
        self.view = _autolayout(_ResponsiveView.alloc().init()) if responsive else stack(vertical=False, spacing=8)
        if not responsive:
            self.view.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
        for choice in choices:
            value, title = choice[:2]
            cell = pressable(lambda value=value: self._choose(value), role=AppKit.NSAccessibilityRadioButtonRole,
                             cls=Pressable if responsive else _LayoutPressable)
            cell.setAccessibilityLabel_(title)
            cell.add_selection_mark()
            chip = size(box(None, "rule", theme.RADIUS["field"], cls=_Chip if responsive else _LayoutChip), height=28)
            chip.layer().setMasksToBounds_(True)
            colours = list(choice[2] if len(choice) > 2 else theme.PALETTES[value])
            if len(colours) == 1:
                colours *= 2
            gradient = Quartz.CAGradientLayer.layer()
            gradient.setColors_([AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*theme.rgb(hex_value), 1.0).CGColor() for hex_value in colours])
            gradient.setStartPoint_((0.0, 0.5))
            gradient.setEndPoint_((1.0, 0.5))
            if responsive:
                gradient.setActions_({"bounds": AppKit.NSNull.null(), "position": AppKit.NSNull.null()})
            chip.layer().insertSublayer_atIndex_(gradient, 0)
            chip.gradient = gradient
            name = Label(title, theme.TYPE["small"], ink="ink_2", wrap=True,
                         align=AppKit.NSTextAlignmentCenter, preview=responsive)
            squeeze(name.view)
            if responsive:
                cell.addSubview_(chip)
                cell.addSubview_(name.view)
                cell.tile_content = _SwatchContent(chip, name)
                self.view.addSubview_(cell)
            else:
                column = stack(spacing=5)
                add(column, chip)
                add(column, name.view)
                cell.addSubview_(column)
                pin(column, cell, (3, 3, 3, 3))
                self.view.addArrangedSubview_(cell)
            self.cells.append((value, cell, chip, name))
        if not responsive:
            _pad(self.view, columns, len(choices))
        self.ring = Ring(self.view, theme.RADIUS["field"])
        self.ring_shared = False
        if responsive:
            self.grid = ChoiceGrid(self.view, [cell for _, cell, _, _ in self.cells], self, swatches=True)
            self.view.owner = self.grid
            self.grid.arrange(640)

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        chosen_chip = None
        for candidate, cell, chip, name in self.cells:
            chosen = candidate == value
            cell.show_selection_mark(chosen)
            if chosen:
                chosen_chip = chip
            name.set(ink="ink" if chosen else "ink_2", weight=600 if chosen else 400)
            cell.setAccessibilityValue_(1 if chosen else 0)
        if chosen_chip is not None or not self.ring_shared:
            self.ring.show(chosen_chip, self.enabled)

    def set_enabled(self, enabled):
        if enabled == self.enabled:
            return
        self.enabled = enabled
        self.view.setAlphaValue_(1.0 if enabled else 0.45)
        for _value, cell, _chip, _name in self.cells:
            cell.enabled = enabled
        self.value = self._value

    def _choose(self, value):
        if value == self._value:
            return
        self.value = value
        if self.on_change is not None:
            self.on_change(value)


def _pad(row, columns, count):
    """Empty cells after the last choice, so a row of `count` sits in a grid `columns` wide."""
    for _ in range(max(0, (columns or count) - count)):
        row.addArrangedSubview_(_autolayout(AppKit.NSView.alloc().init()))


class Linked:
    """Several one-of-several rows (ChoiceTiles, Swatches) acting as one choice: choosing in any row
    clears the others. `.value`, `on_change` and `set_enabled` work as each row's do."""

    def __init__(self, rows, on_change=None, host=None):
        self.rows = list(rows)
        self.on_change = on_change
        self._value = None
        # With a host holding every row, one ring serves them all and slides between rows.
        self.ring = None
        if host is not None and self.rows and getattr(self.rows[0], "ring", None) is not None:
            first = self.rows[0].ring
            self.ring = Ring(host, first.layer.cornerRadius(), first.inset)
        for row in self.rows:
            row.on_change = self._chosen
            if self.ring is not None:
                if row.ring is not None:
                    row.ring.overlay.removeFromSuperview()
                row.ring = self.ring
                row.ring_shared = True

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = value
        for row in self.rows:
            row.value = value if value in row.values else None
        if self.ring is not None and not any(value in row.values for row in self.rows):
            self.ring.show(None)

    def set_enabled(self, enabled):
        for row in self.rows:
            row.set_enabled(enabled)

    def set_detail(self, value, detail):
        for row in self.rows:
            if value in row.values:
                row.set_detail(value, detail)
                return

    def _chosen(self, value):
        self.value = value
        if self.on_change is not None:
            self.on_change(value)
