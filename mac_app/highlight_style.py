"""State colours and content geometry for AppKit controls."""

import AppKit
import theme
import tokens


HORIZONTAL, VERTICAL = tokens.STATE_PADDING
FOCUS_WIDTH = 2
LINK_HORIZONTAL, LINK_VERTICAL = tokens.LINK_PADDING
LINK_INSETS = (LINK_VERTICAL, LINK_HORIZONTAL, LINK_VERTICAL, LINK_HORIZONTAL)
COMPACT_LINK_INSETS = LINK_INSETS
SEGMENT_HORIZONTAL = HORIZONTAL
SEGMENT_VERTICAL = 2 * VERTICAL
STATES = frozenset(("hover", "pressed", "focus", "selected"))


def paint_fill(layer, state, *, rest=None, selected=False, selection="signal_dim"):
    fills = {
        "hover": "signal_dim",
        "pressed": "rule",
        None: selection if selected else rest,
    }
    if selected and selection == "ink":
        fills.update(hover="ink_2", pressed="ink_3")
    theme.tint(layer, background=fills[state])


def focus_frame(bounds, inset):
    return AppKit.NSInsetRect(bounds, inset, inset)


def paint_focus(layer, bounds, inset):
    theme.tint(layer, border="signal")
    layer.setBorderWidth_(FOCUS_WIDTH)
    layer.setFrame_(focus_frame(bounds, inset))


def content_frame(bounds):
    return AppKit.NSInsetRect(bounds, HORIZONTAL, VERTICAL)


def paint_box(bounds, *, fills=(), state=None, hover=(), pressed=(), selected=(),
              border=None, border_alpha=1.0, dashed=False, radius=5, line_width=1):
    """Paint a boxed control's full background, including the padding around its content."""
    if state not in STATES and state is not None:
        raise ValueError(f"Unknown highlight state: {state}")
    path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        AppKit.NSInsetRect(bounds, .5, .5), radius, radius)
    active = {None: fills, "hover": hover, "pressed": pressed, "focus": (), "selected": selected}[state]
    for name, alpha in active or ():
        colour = theme.colour(name)
        (colour.colorWithAlphaComponent_(alpha) if alpha < 1 else colour).setFill()
        path.fill()
    if border:
        colour = theme.colour(border)
        (colour.colorWithAlphaComponent_(border_alpha) if border_alpha < 1 else colour).setStroke()
        path.setLineWidth_(line_width)
        path.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
        path.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
        if dashed:
            path.setLineDash_count_phase_([3, 3], 2, 0)
        path.stroke()
