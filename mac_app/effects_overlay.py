"""The crossing effects on the Mac: effects.py's recorded Pens replayed into Core Graphics, over the
desktop while a crossing plays and in the Design page's previews.

`replay` is the whole port of the Pen to Quartz, and takes the Quartz module as an argument so the
tests can hand it a recording fake. `EffectsOverlay` owns one effects.Player, fed the same events
today's glow is fed, and shows its frames in click-through panels only while something is
playing. It keeps a panel per display and group of overlapping Pens the frame touches, because a window
spanning two displays shows on only one of them while displays have separate Spaces, which is
macOS's default, and one backing across two distant fans would cost the budget.

Main thread only. Any failure logs once with the effect's id and turns the effects off for the run;
the app then falls back to today's glow, which never depended on this.
"""

import math
import random
import time

import AppKit
import Quartz
import objc

import crossing
import desktop_mac
from core import effects, design_policy, custom_colours, surprise, shake_effects, cursor_dissolve, portal_debug
from frame_clock import FrameClock, divisor
import notch_beam
import notch_island
import theme

# Canvas's line caps and joins, as Core Graphics names them.
_CAPS = {"butt": "kCGLineCapButt", "round": "kCGLineCapRound", "square": "kCGLineCapSquare"}
_JOINS = {"miter": "kCGLineJoinMiter", "round": "kCGLineJoinRound", "bevel": "kCGLineJoinBevel"}
CONIC_WEDGES = 72
NOTCH_RADIUS = 10.0
SEAM_TICK = 10
SPECIMEN_FEATHER = 0.1
LONG_PATH = 8


def replay(cg, ctx, pens):
    design_policy.validate_pens(pens)
    space = cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB)
    gradients = {}
    strips = {}
    for pen in pens:
        clip = getattr(pen, "clip", None)
        cg.CGContextSaveGState(ctx)
        try:
            if clip is not None:
                cg.CGContextClipToRect(ctx, ((clip[0], clip[1]), (clip[2] - clip[0], clip[3] - clip[1])))
            held = {"alpha": 1.0, "composite": "source-over"}
            outline = None
            for index, op in enumerate(pen.ops):
                path = op[1]
                if outline is None or path != pen.ops[index - 1][1]:
                    repeats = (len(path) >= LONG_PATH and index + 1 < len(pen.ops)
                               and path == pen.ops[index + 1][1])
                    outline = _outline(cg, path) if repeats else None
                _replay_op(cg, ctx, op, space, gradients, strips, outline, held)
        finally:
            cg.CGContextRestoreGState(ctx)


def _changed(held, key, value):
    if held.get(key) == value:
        return False
    held[key] = value
    return True


def _replay_op(cg, ctx, op, space, gradients, strips, outline, held):
    kind, path, paint, alpha, composite = op[:5]
    gradient = isinstance(paint, effects.Gradient)
    clips = gradient or kind in ("image", "masked")
    if clips:
        held = dict(held)
        cg.CGContextSaveGState(ctx)
    try:
        if _changed(held, "alpha", alpha):
            cg.CGContextSetAlpha(ctx, alpha)
        if _changed(held, "composite", composite):
            cg.CGContextSetBlendMode(
                ctx, cg.kCGBlendModePlusLighter if composite == "lighter" else cg.kCGBlendModeNormal)
        if outline is None:
            _add_path(cg, ctx, path)
        else:
            cg.CGContextBeginPath(ctx)
            cg.CGContextAddPath(ctx, outline)
        if kind == 'image':
            from portal_capture_mac import decode_frame
            image = decode_frame(paint)
            if image is not None:
                if portal_debug.enabled():
                    basis = [cg.CGContextConvertPointToDeviceSpace(ctx, op[5][index:index+2])
                             for index in (0, 2, 4)]
                    path = cg.CGPathCreateCopyByTransformingPath(cg.CGContextCopyPath(ctx),
                        cg.CGContextGetUserSpaceToDeviceSpaceTransform(ctx))
                    box = cg.CGPathGetPathBoundingBox(path)
                    portal_debug.record('quartz', op, basis,
                        (box.origin.x, box.origin.y, box.size.width, box.size.height))
                cg.CGContextClip(ctx)
                x, y, rx, ry, bx, by = op[5]
                w, h = paint.width, paint.height
                cg.CGContextConcatCTM(ctx, ((rx-x)/w, (ry-y)/w, (bx-x)/h, (by-y)/h, x, y))
                cg.CGContextTranslateCTM(ctx, 0, h)
                cg.CGContextScaleCTM(ctx, 1, -1)
                cg.CGContextDrawImage(ctx, ((0, 0), (w, h)), image)
            return
        if kind == "stroke":
            width, cap, join = op[5:8]
            if _changed(held, "width", width):
                cg.CGContextSetLineWidth(ctx, width)
            if _changed(held, "cap", cap):
                cg.CGContextSetLineCap(ctx, getattr(cg, _CAPS.get(cap, "kCGLineCapButt")))
            if _changed(held, "join", join):
                cg.CGContextSetLineJoin(ctx, getattr(cg, _JOINS.get(join, "kCGLineJoinMiter")))
            if gradient:
                cg.CGContextReplacePathWithStrokedPath(ctx)
                cg.CGContextClip(ctx)
                _draw_gradient(cg, ctx, paint, space, gradients)
            else:
                cg.CGContextSetRGBStrokeColor(ctx, *paint)
                cg.CGContextStrokePath(ctx)
        else:
            evenodd = op[5] == "evenodd"
            if kind == "masked":
                (cg.CGContextEOClip if evenodd else cg.CGContextClip)(ctx)
                for mask in op[6]:
                    _clip_to_mask(cg, ctx, mask, {} if strips is None else strips)
                if gradient:
                    _draw_gradient(cg, ctx, paint, space, gradients)
                else:
                    cg.CGContextSetRGBFillColor(ctx, *paint)
                    cg.CGContextFillRect(ctx, cg.CGContextGetClipBoundingBox(ctx))
            elif gradient:
                (cg.CGContextEOClip if evenodd else cg.CGContextClip)(ctx)
                _draw_gradient(cg, ctx, paint, space, gradients)
            else:
                cg.CGContextSetRGBFillColor(ctx, *paint)
                (cg.CGContextEOFillPath if evenodd else cg.CGContextFillPath)(ctx)
    finally:
        if clips:
            cg.CGContextRestoreGState(ctx)


def _clip_to_mask(cg, ctx, mask, strips):
    """Narrow the clip by `mask`, resolved per device pixel across the clip's device box: a one
    pixel strip along its axis, stretched over the other, in device space so it lands on pixels.
    `strips` keeps each strip made for the call, by Mask and span."""
    device = cg.CGContextGetUserSpaceToDeviceSpaceTransform(ctx)
    x0, y0, x1, y1 = mask.geometry
    a = cg.CGPointApplyAffineTransform((x0, y0), device)
    b = cg.CGPointApplyAffineTransform((x1, y1), device)
    box = cg.CGRectIntegral(cg.CGRectApplyAffineTransform(cg.CGContextGetClipBoundingBox(ctx), device))
    (left, top), (width, height) = box
    # A clip that misses the backing is the null rect, with an infinite origin: nothing to draw.
    if not all(map(math.isfinite, (left, top, width, height))):
        return
    left, top, width, height = int(left), int(top), int(width), int(height)
    if width <= 0 or height <= 0:
        return
    level = abs(b.x - a.x) >= abs(b.y - a.y)
    key = (id(mask), level, a.x, a.y, b.x, b.y) + ((left, width) if level else (top, height))
    held = strips.get(key)
    if held is None:
        if level:
            values = effects.mask_coverage(mask, a.x, b.x, left, width)
            size = (width, 1)
        else:
            # An image's first row lands at the top of its rect's y range.
            values = effects.mask_coverage(mask, a.y, b.y, top, height)[::-1]
            size = (1, height)
        data = bytes(round(value * 255.0) for value in values)
        # The mask and bytes are held with the image: the key is the mask's id, and the provider
        # reads the bytes in place.
        held = strips[key] = (cg.CGImageCreate(
            size[0], size[1], 8, 8, size[0], cg.CGColorSpaceCreateDeviceGray(), cg.kCGImageAlphaNone,
            cg.CGDataProviderCreateWithData(None, data, len(data), None), None, False, cg.kCGRenderingIntentDefault),
            mask, data)
    image = held[0]
    cg.CGContextConcatCTM(ctx, cg.CGAffineTransformInvert(device))
    cg.CGContextSetInterpolationQuality(ctx, cg.kCGInterpolationNone)
    cg.CGContextClipToMask(ctx, ((left, top), (width, height)), image)
    cg.CGContextConcatCTM(ctx, device)


def _runs(path):
    if len(path) < LONG_PATH:
        yield from path
        return
    points = None
    for segment in path:
        verb = segment[0]
        if verb == "M":
            if points:
                yield ("P", points)
            points = [segment[1:3]]
        elif verb == "L" and points:
            points.append(segment[1:3])
        else:
            if points:
                yield ("P", points)
                points = None
            yield segment
    if points:
        yield ("P", points)


def _add_path(cg, ctx, path):
    cg.CGContextBeginPath(ctx)
    for segment in _runs(path):
        verb = segment[0]
        if verb == "P":
            points = segment[1]
            if len(points) == 1:
                cg.CGContextMoveToPoint(ctx, *points[0])
            else:
                cg.CGContextAddLines(ctx, points, len(points))
        elif verb == "M":
            cg.CGContextMoveToPoint(ctx, segment[1], segment[2])
        elif verb == "L":
            cg.CGContextAddLineToPoint(ctx, segment[1], segment[2])
        elif verb == "Q":
            cg.CGContextAddQuadCurveToPoint(ctx, *segment[1:5])
        elif verb == "C":
            cg.CGContextAddCurveToPoint(ctx, *segment[1:7])
        elif verb == "Z":
            cg.CGContextClosePath(ctx)


def _outline(cg, path):
    made = cg.CGPathCreateMutable()
    for segment in _runs(path):
        verb = segment[0]
        if verb == "P":
            points = segment[1]
            if len(points) == 1:
                cg.CGPathMoveToPoint(made, None, *points[0])
            else:
                cg.CGPathAddLines(made, None, points, len(points))
        elif verb == "L":
            cg.CGPathAddLineToPoint(made, None, segment[1], segment[2])
        elif verb == "Q":
            cg.CGPathAddQuadCurveToPoint(made, None, *segment[1:5])
        elif verb == "C":
            cg.CGPathAddCurveToPoint(made, None, *segment[1:7])
        elif verb == "Z":
            cg.CGPathCloseSubpath(made)
    return made


def _stops(paint):
    """Canvas sorts stops by offset, keeping insertion order among equals; one stop is a flat
    colour, which CGGradient needs as two."""
    stops = sorted(paint.stops, key=lambda stop: stop[0])
    if len(stops) == 1:
        stops = [(0.0, stops[0][1]), (1.0, stops[0][1])]
    return stops


def _draw_gradient(cg, ctx, paint, space, gradients):
    stops = _stops(paint)
    if not stops:
        return
    held = gradients.get(id(paint))
    if held is None:
        components = [value for _offset, rgba in stops for value in rgba]
        held = gradients[id(paint)] = (
            paint,
            cg.CGGradientCreateWithColorComponents(space, components, [offset for offset, _rgba in stops], len(stops)),
        )
    made = held[1]
    extend = cg.kCGGradientDrawsBeforeStartLocation | cg.kCGGradientDrawsAfterEndLocation
    g = paint.geometry
    if paint.kind == "linear":
        cg.CGContextDrawLinearGradient(ctx, made, (g[0], g[1]), (g[2], g[3]), extend)
    elif paint.kind == "radial":
        cg.CGContextDrawRadialGradient(ctx, made, (g[0], g[1]), g[2], (g[3], g[4]), g[5], extend)
    elif hasattr(cg, "CGContextDrawConicGradient"):
        # In a flipped context this starts at the angle and turns clockwise on screen, as canvas does.
        cg.CGContextDrawConicGradient(ctx, made, (g[1], g[2]), g[0])
    else:
        _conic_wedges(cg, ctx, g, stops)


def _colour_at(stops, offset):
    if offset <= stops[0][0]:
        return stops[0][1]
    for (o0, c0), (o1, c1) in zip(stops, stops[1:]):
        if offset <= o1:
            u = 0.0 if o1 <= o0 else (offset - o0) / (o1 - o0)
            return tuple(a + (b - a) * u for a, b in zip(c0, c1))
    return stops[-1][1]


def _conic_wedges(cg, ctx, geometry, stops):
    """A conic gradient on a macOS without CGContextDrawConicGradient: filled wedges out to the
    clip's farthest corner, each the colour at its middle."""
    start, cx, cy = geometry
    box = cg.CGContextGetClipBoundingBox(ctx)
    (x, y), (w, h) = box
    reach = max(math.hypot(px - cx, py - cy) for px in (x, x + w) for py in (y, y + h)) + 2.0
    step = effects.TAU / CONIC_WEDGES
    # The wedges overlap so no seam shows, and are copied, not blended, inside a layer that takes
    # the op's alpha and blend mode as a whole: blended, every overlap doubles a translucent colour
    # into a spoke.
    cg.CGContextBeginTransparencyLayer(ctx, None)
    cg.CGContextSetAlpha(ctx, 1.0)
    cg.CGContextSetBlendMode(ctx, cg.kCGBlendModeCopy)
    for index in range(CONIC_WEDGES):
        a0 = start + index * step
        a1 = a0 + step * 1.02
        cg.CGContextSetRGBFillColor(ctx, *_colour_at(stops, (index + 0.5) / CONIC_WEDGES))
        cg.CGContextBeginPath(ctx)
        cg.CGContextMoveToPoint(ctx, cx, cy)
        cg.CGContextAddLineToPoint(ctx, cx + reach * math.cos(a0), cy + reach * math.sin(a0))
        cg.CGContextAddLineToPoint(ctx, cx + reach * math.cos(a1), cy + reach * math.sin(a1))
        cg.CGContextClosePath(ctx)
        cg.CGContextFillPath(ctx)
    cg.CGContextEndTransparencyLayer(ctx)


def palette(name):
    """The colours of a glow_colour setting, today's palettes and the effects' packs alike."""
    return notch_beam.palette_values(name)


def style_is_effect(style):
    return style in effects.EFFECT_IDS


def reduce_motion():
    try:
        return bool(AppKit.NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
    except Exception:
        return False


dark_appearance = notch_beam.dark_appearance


def corner_name(region, box):
    """Which corner of the desktop a corner region's box sits in, as crossing.CORNERS names them."""
    x, y, w, h = region
    left, top, right, bottom = box
    vertical = "top" if y - top <= bottom - (y + h) else "bottom"
    horizontal = "left" if x - left <= right - (x + w) else "right"
    return f"{vertical}_{horizontal}"


def _monitor_path(cg, screen, view, seam, radius):
    x, y, width, height = screen[:4]
    left, top, right, bottom = x, y, x + width, y + height
    radius = min(radius, (right - left) / 4, (bottom - top) / 4)
    rounded = {"top_left": True, "top_right": True, "bottom_right": True, "bottom_left": True}
    if seam is not None:
        x0, y0, x1, y1 = seam
        if x0 == x1:
            if abs(right - x0) < 0.01:
                rounded["top_right"] = rounded["bottom_right"] = False
            elif abs(left - x0) < 0.01:
                rounded["top_left"] = rounded["bottom_left"] = False
        elif abs(top - y0) < 0.01 and abs(top - y1) < 0.01:
            rounded["top_left"] = rounded["top_right"] = False
        elif abs(bottom - y0) < 0.01 and abs(bottom - y1) < 0.01:
            rounded["bottom_left"] = rounded["bottom_right"] = False

    path = cg.CGPathCreateMutable()
    cg.CGPathMoveToPoint(path, None, left + (radius if rounded["top_left"] else 0), top)
    cg.CGPathAddLineToPoint(path, None, right - (radius if rounded["top_right"] else 0), top)
    if rounded["top_right"]:
        cg.CGPathAddQuadCurveToPoint(path, None, right, top, right, top + radius)
    cg.CGPathAddLineToPoint(path, None, right, bottom - (radius if rounded["bottom_right"] else 0))
    if rounded["bottom_right"]:
        cg.CGPathAddQuadCurveToPoint(path, None, right, bottom, right - radius, bottom)
    cg.CGPathAddLineToPoint(path, None, left + (radius if rounded["bottom_left"] else 0), bottom)
    if rounded["bottom_left"]:
        cg.CGPathAddQuadCurveToPoint(path, None, left, bottom, left, bottom - radius)
    cg.CGPathAddLineToPoint(path, None, left, top + (radius if rounded["top_left"] else 0))
    if rounded["top_left"]:
        cg.CGPathAddQuadCurveToPoint(path, None, left, top, left + radius, top)
    cg.CGPathCloseSubpath(path)
    return path


def region_of(via, mac_edge, region, box):
    """effects.Player's region dict for an engine strip, relative to the desktop's top-left."""
    x, y, w, h = region
    found = {"kind": via or "edge", "edge": mac_edge, "x": x - box[0], "y": y - box[1], "w": w, "h": h}
    if via == "corner":
        found["corner"] = corner_name(region, box)
    return found


# The screens in a preview, drawn the way the settings window draws everything else.
_SCREEN_DARK = (effects.PREVIEW_TILE_GROUND, effects.PREVIEW_TILE_GROUND)
_SCREEN_LIGHT = _SCREEN_DARK


def _rgb(hex_value, alpha=1.0):
    value = hex_value.lstrip("#")
    return tuple(int(value[index:index + 2], 16) / 255.0 for index in (0, 2, 4)) + (alpha,)


def draw_scene(cg, ctx, scene, width, height, method, dark, crop=None, pointer=18.0):
    """One real preview frame fitted to its camera, with screen fragments round a crossing seam."""
    scene_w, scene_h = effects.preview_size(method) if crop is None else crop[2:]
    ox, oy = (0.0, 0.0) if crop is None else crop[:2]
    scale = min(width / scene_w, height / scene_h)
    cg.CGContextSaveGState(ctx)
    try:
        cg.CGContextTranslateCTM(ctx, (width - scene_w * scale) / 2.0, (height - scene_h * scale) / 2.0)
        cg.CGContextScaleCTM(ctx, scale, scale)
        cg.CGContextTranslateCTM(ctx, -ox, -oy)
        cg.CGContextClipToRect(ctx, ((ox, oy), (scene_w, scene_h)))
        specimen = "seam" in scene
        seam = scene.get("seam")
        if seam is None and len(scene["screens"]) == 2:
            first, second = scene["screens"]
            seam = ((first[0] + first[2], first[1], first[0] + first[2], first[1] + first[3])
                    if first[1] == second[1] else
                    (first[0], max(first[1], second[1]), first[0] + first[2], max(first[1], second[1])))
        if len(scene["screens"]) == 2:
            for screen in scene["screens"]:
                path = _monitor_path(cg, screen, (ox, oy, scene_w, scene_h), seam,
                                     theme.RADIUS["field"] * 4)
                if path is None:
                    continue
                cg.CGContextAddPath(ctx, path)
                fill = "well" if screen[4] == "mac" else ("rule" if dark else "well")
                cg.CGContextSetFillColorWithColor(ctx, theme.cg(fill))
                cg.CGContextSetStrokeColorWithColor(ctx, theme.cg("edge"))
                cg.CGContextSetLineWidth(ctx, 2 / scale)
                cg.CGContextDrawPath(ctx, cg.kCGPathFillStroke)
        elif specimen and scene["screens"]:
            for x, y, w, h, _os in scene["screens"]:
                left, top = max(x, ox), max(y, oy)
                right, bottom = min(x + w, ox + scene_w), min(y + h, oy + scene_h)
                if right <= left or bottom <= top:
                    continue
                path = cg.CGPathCreateWithRect(((left, top), (right - left, bottom - top)), None)
                cg.CGContextAddPath(ctx, path)
                cg.CGContextSetFillColorWithColor(ctx, theme.cg("ground"))
                cg.CGContextSetStrokeColorWithColor(ctx, theme.cg("rule"))
                cg.CGContextSetLineWidth(ctx, 1 / scale)
                cg.CGContextDrawPath(ctx, cg.kCGPathFillStroke)
        if specimen:
            ground = theme.rgb(theme.T["ground"])
            shadow = cg.CGColorCreateGenericRGB(*(tuple(value * 0.8 for value in ground) + (0.35,)))
            cg.CGContextSetShadowWithColor(ctx, (0.0, 1.0 / scale), 1.0 / scale, shadow)
            cg.CGContextBeginTransparencyLayer(ctx, None)
        elif len(scene["screens"]) != 2:
            top, bottom = _SCREEN_DARK if dark else _SCREEN_LIGHT
            space = cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB)
            ground = cg.CGGradientCreateWithColorComponents(space, list(_rgb(top) + _rgb(bottom)), [0.0, 1.0], 2)
            for x, y, w, h, _os in scene["screens"]:
                cg.CGContextSaveGState(ctx)
                path = cg.CGPathCreateWithRect(((x, y), (w, h)), None)
                cg.CGContextAddPath(ctx, path)
                cg.CGContextClip(ctx)
                cg.CGContextDrawLinearGradient(ctx, ground, (x, y), (x, y + h), 0)
                cg.CGContextRestoreGState(ctx)
        if len(scene["screens"]) == 2:
            mac, pc = scene["screens"]
            cg.CGContextSetStrokeColorWithColor(ctx, theme.cg("edge"))
            cg.CGContextSetLineWidth(ctx, 2 / scale)
            cg.CGContextBeginPath(ctx)
            if mac[1] > pc[1]:
                cg.CGContextMoveToPoint(ctx, mac[0], mac[1])
                cg.CGContextAddLineToPoint(ctx, mac[0] + mac[2], mac[1])
            else:
                cg.CGContextMoveToPoint(ctx, pc[0], pc[1])
                cg.CGContextAddLineToPoint(ctx, pc[0], pc[1] + pc[3])
            cg.CGContextStrokePath(ctx)
        if scene["notch"] is not None:
            x, y, w, h, r = scene["notch"]
            cg.CGContextSetRGBFillColor(ctx, 0.0, 0.0, 0.0, 1.0)
            cg.CGContextAddPath(ctx, cg.CGPathCreateWithRoundedRect(((x, y - r), (w, h + r)), r, r, None))
            cg.CGContextFillPath(ctx)
        replay(cg, ctx, scene["pens"])
        if specimen:
            _feather_specimen(cg, ctx, ox, oy, scene_w, scene_h)
            cg.CGContextEndTransparencyLayer(ctx)
            cg.CGContextSetShadowWithColor(ctx, (0.0, 0.0), 0.0, None)
            if scene["seam"] is not None:
                _paint_seam_tick(cg, ctx, scene["seam"], ox, oy, scene_w, scene_h, scale)
        if scene["pointer"] is not None:
            _pointer(cg, ctx, scene["pointer"][0], scene["pointer"][1], pointer / scale)
    finally:
        cg.CGContextRestoreGState(ctx)


def _feather_specimen(cg, ctx, x, y, width, height):
    space = cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB)
    components = (1, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0)
    positions = (0, SPECIMEN_FEATHER, 1 - SPECIMEN_FEATHER, 1)
    cg.CGContextSetBlendMode(ctx, cg.kCGBlendModeDestinationIn)
    for start, end in (((x, y), (x + width, y)), ((x, y), (x, y + height))):
        gradient = cg.CGGradientCreateWithColorComponents(space, components, positions, 4)
        cg.CGContextDrawLinearGradient(ctx, gradient, start, end, 0)
    cg.CGContextSetBlendMode(ctx, cg.kCGBlendModeNormal)


def _paint_seam_tick(cg, ctx, seam, x, y, width, height, scale):
    x0, y0, x1, _y1 = seam
    cg.CGContextSetStrokeColorWithColor(ctx, theme.cg("ink_2"))
    cg.CGContextSetLineWidth(ctx, 1 / scale)
    cg.CGContextBeginPath(ctx)
    if x0 == x1:
        start = (x0, y + height)
        end = (x0, y + height - SEAM_TICK / scale)
    else:
        start = (x, y0)
        end = (x + SEAM_TICK / scale, y0)
    start = _pixel_centre(cg, ctx, start)
    end = _pixel_centre(cg, ctx, end)
    cg.CGContextMoveToPoint(ctx, *start)
    cg.CGContextAddLineToPoint(ctx, *end)
    cg.CGContextStrokePath(ctx)


def _pixel_centre(cg, ctx, point):
    device = cg.CGContextConvertPointToDeviceSpace(ctx, point)
    aligned = (math.floor(device.x) + 0.5, math.floor(device.y) + 0.5)
    user = cg.CGContextConvertPointToUserSpace(ctx, aligned)
    return user.x, user.y


def _pointer(cg, ctx, x, y, size):
    """The arrow pointer, `size` tall in the scene's own units."""
    unit = size / 18.0
    shape = effects.PREVIEW_POINTER
    cg.CGContextBeginPath(ctx)
    for index, (px, py) in enumerate(shape):
        (cg.CGContextMoveToPoint if index == 0 else cg.CGContextAddLineToPoint)(ctx, x + px * size, y + py * size)
    cg.CGContextClosePath(ctx)
    cg.CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 1.0)
    cg.CGContextSetRGBStrokeColor(ctx, 0.0, 0.0, 0.0, 1.0)
    cg.CGContextSetLineWidth(ctx, 1.2 * unit)
    cg.CGContextSetLineJoin(ctx, cg.kCGLineJoinRound)
    cg.CGContextDrawPath(ctx, cg.kCGPathFillStroke)


class EffectsCanvas(AppKit.NSView):
    """A flipped view that draws through a Python callable, `painter(ctx, width, height)`. A failure
    is logged to `logger` here, where its traceback is, and then reported to `on_error` from the
    main queue rather than raised inside AppKit's drawing."""

    # Idle catalogues poll undrawn canvases; a missing attribute makes PyObjC search native selectors.
    surface_lease = None

    def isFlipped(self):
        return True

    def viewWillMoveToWindow_(self, window):
        if window is None:
            lease = getattr(self, "surface_lease", None)
            if lease is not None:
                design_policy.SURFACES.release(lease)
                self.surface_lease = None
        objc.super(EffectsCanvas, self).viewWillMoveToWindow_(window)

    def viewDidChangeEffectiveAppearance(self):
        objc.super(EffectsCanvas, self).viewDidChangeEffectiveAppearance()
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        painter = getattr(self, "painter", None)
        if painter is None:
            return
        try:
            started = time.perf_counter()
            preview = not hasattr(self, "on_error")
            if preview:
                if not hasattr(self, "frame_budget"):
                    self.frame_budget = design_policy.FrameBudget(preview=True)
                if not self.frame_budget.rate:
                    return
            ctx = AppKit.NSGraphicsContext.currentContext().CGContext()
            bounds = self.bounds()
            if preview:
                scale = self.window().backingScaleFactor() if self.window() else 2.0
                design_policy.check_surfaces([(bounds.size.width, bounds.size.height, scale, 2)])
                # PyObjC views cannot be weak-referenced; the view owns the lease,
                # so the pool neither retains the view nor outlives its backing.
                if getattr(self, "surface_lease", None) is None:
                    self.surface_lease = design_policy.SurfaceLease([])
                design_policy.SURFACES.reserve(self.surface_lease, [(bounds.size.width, bounds.size.height, scale, 2)])
            painter(ctx, bounds.size.width, bounds.size.height)
            if preview:
                self.frame_budget.observe(time.perf_counter() - started)
        except Exception:
            self.painter = None
            if preview:
                self.frame_budget.rate = 0
                lease = getattr(self, "surface_lease", None)
                if lease is not None:
                    design_policy.SURFACES.release(lease)
                self.surface_lease = None
            logger = getattr(self, "logger", None)
            if logger is not None:
                logger.exception("drawing a crossing effect failed")
            on_error = getattr(self, "on_error", None)
            if on_error is not None:
                AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(on_error)


class EffectsOverlay:
    """The chosen effect over the desktop, fed by the app: `departure` with the Mac's own crossing
    events, `return_push` with the PC-driven return edge's pressure, `arrival` whenever a
    crossing lands the pointer on this Mac, and `switched` when input arrives any other way.
    Coordinates in are Quartz global points."""

    PAD = 2.0
    # How far past the effect a panel grows when the effect outgrows it, in points.
    GROW = 48.0
    # Each shown panel's (display, slot) extent in the effect's space and its frame in global points; rebound,
    # never changed in place.
    _extents = _placed = {}
    _drawn = {}
    _work = {}
    SPARES = 2
    _spares = ()
    _rates = ()
    _clock_refresh = 0

    def __init__(self, controller, logger):
        self.controller = controller
        self.logger = logger
        self.player = effects.Player()
        self.cursor = cursor_dissolve.Lifetime(desktop_mac.capture_pointer,
                                              desktop_mac.hide_pointer, desktop_mac.show_pointer)
        controller.cursor_dissolve = self.cursor
        self._cursor_event = None
        self._pending_cursor_snapshot = None
        self._surprise_last_style = None
        self.disabled = False
        self.fx = None
        self.palette = None
        self.reduced = False
        self.dark = True
        self.notch = None
        self.box = None
        self.displays = []
        self.pressure_now = None
        self.panels = {}
        self._work = {}
        self.budget = design_policy.FrameBudget()
        self._generation_elapsed = 0.0
        self._frame_elapsed = 0.0
        self._remaining_paints = set()
        self._shake = None
        self._clock_point = None
        self.timer = FrameClock(None, lambda: self._tick(None))
        # Every module up front: a bundle without them (build 329) turns the effects off here, once,
        # and today's glow draws everything, instead of the first crossing finding out.
        try:
            effects._load()
        except Exception:
            self._fail()

    def prepare(self):
        if self.disabled:
            return
        spares = list(self._spares)
        while len(spares) < self.SPARES:
            spares.append(self._make_panel())
        self._spares = spares

    def wanted(self, feel):
        return not self.disabled and bool(feel["glow"]) and (style_is_effect(feel["glow_style"])
                or custom_colours.valid(feel["glow_colour"])
                or any(feel.get(key, False) for key in
                       ("surprise_style", "surprise_colour", "surprise_size", "surprise_length")))

    def wanted_switch(self, feel):
        """Whether a switch into this Mac shows where the pointer is: any style, Glow and Beam by
        the locator, while crossings are animated at all and the switch for it is on."""
        return not self.disabled and bool(feel["glow"]) and bool(feel.get("shortcut_arrival", True))

    def wanted_local(self, feel):
        """Whether a passive (zero-hold) slide between this Mac's own displays plays: any style,
        Glow and Beam as the Design pages' previews draw them, while crossings are animated and
        `local_displays` is on."""
        return (not self.disabled
                and bool(feel.get("glow", True))
                and bool(feel.get("local_displays", False)))

    def wanted_own_screen(self, feel):
        """Whether active own-display resistance crossings render through this overlay:
        true while crossings are animated and `local_displays` is on."""
        return (not self.disabled
                and bool(feel.get("glow", True))
                and bool(feel.get("local_displays", False)))

    def local_crossing(self, exit_point, exit_edge, entry_point, entry_edge, feel=None):
        """The pointer slid from one of this Mac's displays onto another, in Quartz global points:
        the departure plays where it left and the arrival where it landed, both at once."""
        self._guard(self._local_crossing, exit_point, exit_edge, entry_point, entry_edge, feel)

    def _local_crossing(self, exit_point, exit_edge, entry_point, entry_edge, feel=None):
        active = feel if feel is not None else getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if not (active.get("glow", True) and active.get("local_displays", False)):
            return
        now = time.monotonic()
        self._begin(feel=feel, force=True, local=True)
        if self.fx.id == "dissolve":
            self._prepare_cursor()
        self.pressure_now = None
        bounds = display_at(exit_point, self.box)
        region = region_of("edge", exit_edge, crossing.CrossingEngine._strip(exit_edge, bounds), self.box)
        display, at = self._display((exit_point[0] - self.box[0], exit_point[1] - self.box[1]))
        self.player.push(now, "edge", region, at, 1.0, display=display)
        self.player.cross(now)
        display, at = self._display((entry_point[0] - self.box[0], entry_point[1] - self.box[1]))
        self.player.arrive(now, "edge", at, entry_edge, display)
        if self.fx.arrive_seconds <= 0:
            # Glow and Beam have no arrival: the ring shows where the pointer landed, as a switch does.
            self.player.arrival["fx"] = effects.LOCATOR
        self._run()

    def own_screen(self, edge, pressure, crossed, cursor, resistance_px=120, source_display=None,
                   *, landing=None, entry_edge=None, feel=None):
        """Own-display resistance push or breakthrough from LocalScreens, in Quartz global points.
        Supports every 1.6 crossing style, custom colours, surprise rolls, and optional arrival
        playback on the landing display when `landing` is supplied."""
        self._guard(self._own_screen, edge, pressure, crossed, cursor, resistance_px,
                    source_display, landing, entry_edge, feel)

    def _own_screen(self, edge, pressure, crossed, cursor, resistance_px=120, source_display=None,
                    landing=None, entry_edge=None, feel=None):
        active = feel if feel is not None else getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if not (active.get("glow", True) and active.get("local_displays", False)):
            return
        now = time.monotonic()
        starting = self.player.depart is None or self.player.depart["crossed_at"] is not None
        self._begin(feel=feel, force=starting, local=True)
        if self.fx.id == "dissolve":
            self._prepare_cursor()
        bounds = source_display if source_display is not None else display_at(cursor, self.box)
        region = region_of("edge", edge, crossing.CrossingEngine._strip(edge, bounds), self.box)
        display, at = self._display((cursor[0] - self.box[0], cursor[1] - self.box[1]))
        if crossed:
            depart = self.player.depart
            if depart is None or depart["crossed_at"] is not None:
                self.player.push(now, "edge", region, at, 1.0, display=display)
            self.player.cross(now)
            self.pressure_now = None
            if landing is not None:
                arrive_edge = entry_edge or crossing.OPPOSITE.get(edge, edge)
                land_display, land_at = self._display((landing[0] - self.box[0], landing[1] - self.box[1]))
                self.player.arrive(now, "edge", land_at, arrive_edge, land_display)
                if self.fx.arrive_seconds <= 0:
                    self.player.arrival["fx"] = effects.LOCATOR
        else:
            self.player.push(now, "edge", region, at, pressure, display=display)
            level, since = float(pressure), now
            try:
                wall = float(resistance_px)
            except (TypeError, ValueError):
                wall = float(crossing.DEFAULT_CROSSING["own_screens_resistance_px"])
            decay_s = (wall / crossing.DECAY_PX_PER_SECOND) if wall > 0 else crossing.DECAY_S
            self.pressure_now = lambda: max(0.0, level - (time.monotonic() - since) / max(decay_s, 1e-6))
        self._run()

    def play_shake(self, style, point):
        if self.disabled or style not in shake_effects.STYLES or style == "standard":
            return
        self.reduced = reduce_motion()
        if self.reduced:
            return
        self.dark = dark_appearance()
        self.box = tuple(self.controller._current_desktop_bounds())
        self.displays = [(r.x - self.box[0], r.y - self.box[1], r.width, r.height)
                         for r in desktop_mac.monitors()]
        self._shake = (style, time.monotonic(), (point[0] - self.box[0], point[1] - self.box[1]))
        self._clock_point = self._shake[2]
        self._run()

    def departure(self, kind, step, feel=None):
        """One of the Mac engine's pressure, tick or cross events, as EdgeGlow gets them."""
        self._guard(self._departure, kind, step, feel)

    def _departure(self, kind, step, feel=None):
        if step.region is None or kind not in ("pressure", "tick", "cross"):
            return
        active = feel if feel is not None else getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if not active.get("glow", True):
            return
        now = time.monotonic()
        self._begin(feel=feel)
        if self.fx.id == "dissolve":
            self._prepare_cursor()
        # The notch as the engine measured it can disagree with the geometry read at the start; an
        # effect told it is at the notch with no notch to draw against plays it as the top edge.
        via = step.via or "edge"
        if via == "notch" and self.notch is None:
            via = "edge"
        region = region_of(via, step.mac_edge, step.region, self.box)
        at = _centre(region) if step.pin is None else (step.pin[0] - self.box[0], step.pin[1] - self.box[1])
        display, at = self._display(at)
        if kind == "cross":
            depart = self.player.depart
            if depart is None or depart["crossed_at"] is not None:
                # Crossed on its first event: the push starts and gives at once, where it gave.
                self.player.push(now, via, region, at, 1.0, display=display)
            self.player.cross(now)
        else:
            tick = min(3, int(step.pressure * 4)) if step.tick else None
            self.player.push(now, via, region, at, step.pressure, tick, display=display)
            self.pressure_now = self.controller.crossing_pressure_now
        self._run()

    def return_push(self, edge, pressure, crossed, cursor, corner=None, feel=None):
        """The PC is driving this Mac and pushing at the way home, through `edge` or into `corner`.
        The receiver reports pressure per movement, not between them, so it drains here at the
        engine's own rate."""
        self._guard(self._return_push, edge, pressure, crossed, cursor, corner, feel)

    def _return_push(self, edge, pressure, crossed, cursor, corner=None, feel=None):
        active = feel if feel is not None else getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if not active.get("glow", True):
            return
        now = time.monotonic()
        self._begin(feel=feel)
        if self.fx.id == "dissolve":
            self._prepare_cursor()
        bounds = display_at(cursor, self.box)
        if corner is not None:
            region = dict(region_of("corner", edge, corner_box(corner, bounds), self.box), corner=corner)
        else:
            region = region_of("edge", edge, crossing.CrossingEngine._strip(edge, bounds), self.box)
        via = region["kind"]
        display, at = self._display((cursor[0] - self.box[0], cursor[1] - self.box[1]))
        if crossed:
            depart = self.player.depart
            if depart is None or depart["crossed_at"] is not None:
                self.player.push(now, via, region, at, 1.0, display=display)
            self.player.cross(now)
        else:
            self.player.push(now, via, region, at, pressure, display=display)
            level, since = float(pressure), now
            self.pressure_now = lambda: max(0.0, level - (time.monotonic() - since) / crossing.DECAY_S)
        self._run()

    def arrival(self, method, x, y, edge, feel=None, portal_view=None):
        self._guard(self._arrival, method, x, y, edge, feel, portal_view)

    def _arrival(self, method, x, y, edge, feel=None, portal_view=None):
        active = feel if feel is not None else getattr(getattr(self.controller, "cfg", None), "crossing", {})
        if not active.get("glow", True):
            return
        self._begin(feel=feel)
        display, at = self._display((x - self.box[0], y - self.box[1]))
        self.player.arrive(time.monotonic(), method, at, edge, display, portal_view=portal_view)
        if self.fx.id == "dissolve":
            self._prepare_cursor()
        self._run()

    def crossed_in(self):
        """A crossing landed here that today's glow draws, not this overlay: a switch waiting to
        play gives way to it."""
        self.cursor.finish()
        self._guard(lambda: self.player.crossed_in(time.monotonic()))

    def switched(self, x, y):
        """Input came to this Mac without a crossing and the pointer is at (x, y)."""
        self._guard(self._switched, x, y)

    def _switched(self, x, y):
        from design_page_model import shortcut_colour
        feel = dict(self.controller.cfg.crossing)
        if not (feel.get("glow", True) and feel.get("shortcut_arrival", True)):
            return
        feel["glow_colour"] = shortcut_colour(feel)
        self._begin(surprise_crossing=False, feel=feel, force=True)
        display, at = self._display((x - self.box[0], y - self.box[1]))
        edge = effects.nearest_edge(at[0] - display[0], at[1] - display[1], display[2], display[3])
        feel = self.controller.cfg.crossing
        style = feel.get("shortcut_arrival_style", "match")
        if feel.get("surprise_style") and feel.get("surprise_style_pool") == "selected":
            pool = tuple(item for item in feel.get("surprise_styles", []) if item in effects.SWITCH_STYLES)
            if pool:
                style = random.choice(pool)
        fx = effects.switch_effect(style, feel["glow_style"])
        self.player.switched(time.monotonic(), at, edge, fx, display)
        if (fx or self.fx).id == "dissolve":
            self._prepare_cursor()
        self._run()

    def _prepare_cursor(self):
        if self._pending_cursor_snapshot is None:
            try:
                self._pending_cursor_snapshot = desktop_mac.capture_pointer()
            except Exception:
                self.logger.exception("could not capture the cursor for Dissolve")

    def _sync_cursor(self, now):
        depart, arrival = self.player.depart, self.player.arrival
        if (depart is not None and self.fx.id == "dissolve" and depart["crossed_at"] is not None
                and now - depart["crossed_at"] >= self.fx.depart_seconds * self.player.pace):
            self.player.depart = depart = None
        arrival_fx = (arrival.get("fx") or self.fx) if arrival is not None else None
        if (arrival is not None and arrival_fx.id == "dissolve"
                and now - arrival["started"] >= arrival_fx.arrive_seconds * self.player.pace):
            self.player.arrival = arrival = None
        event = None
        if arrival is not None and (arrival.get("fx") or self.fx).id == "dissolve" and now >= arrival["started"]:
            event = ("arrival", arrival["started"])
        elif depart is not None and self.fx.id == "dissolve" and depart["crossed_at"] is not None:
            event = ("depart", depart["crossed_at"])
        if event is not None:
            if event != self._cursor_event:
                self._cursor_event = event
                self.player.cursor_snapshot = self.cursor.begin(self._pending_cursor_snapshot)
                self._pending_cursor_snapshot = None
            elif not self.cursor.active:
                self.player.cursor_snapshot = None
        elif self._cursor_event is not None:
            self.cursor.finish()
            self.player.cursor_snapshot = None
            self._cursor_event = None
        # A failed capture leaves the real cursor visible; the catalogue's specimen is not a substitute.
        if self.player.cursor_snapshot is None:
            if depart is not None and self.fx.id == "dissolve" and depart["crossed_at"] is not None:
                self.player.depart = None
            if arrival is not None and (arrival.get("fx") or self.fx).id == "dissolve" and now >= arrival["started"]:
                self.player.arrival = None

    def _begin(self, surprise_crossing=True, feel=None, force=False, local=False):
        """Settles what plays when nothing is playing yet: the effect, its colours, reduced motion,
        the appearance and the notch are read as an effect starts, never per frame."""
        if self.player.busy and self.fx is not None and not force:
            return
        feel = feel or self.controller.cfg.crossing
        colours = palette(feel["glow_colour"])
        rolled = surprise.roll(feel, colours, previous_style=self._surprise_last_style) if surprise_crossing else {}
        if "glow_style" in rolled:
            self._surprise_last_style = rolled["glow_style"]
        # Glow and Beam normally use EdgeGlow; a surprise style roll renders the selected classic
        # style here so the random choice is visible. Between this Mac's own displays nothing else
        # draws them, so they play as the Design pages' previews draw them.
        style = rolled.get("glow_style", feel["glow_style"])
        if local:
            self.fx = effects.preview_effect(style) or effects.LOCATOR
        else:
            self.fx = (effects.CLASSIC.get(style) if style in ("glow", "beam")
                       and (rolled or custom_colours.valid(feel["glow_colour"])) else
                       effects.effect(style) if style_is_effect(style) else effects.LOCATOR)
        if self.fx is None:
            raise ValueError(f"no crossing effect called {feel['glow_style']!r}")
        self.palette = rolled.get("palette", colours)
        self.player.pace = rolled.get("effect_pace", feel.get("effect_pace", effects.pace(feel.get("effect_length"))))
        self.player.effect_size = rolled.get("effect_size", feel.get("effect_size", "medium"))
        self.player.effect_size_fraction = rolled.get("effect_size_fraction", feel.get("effect_size_fraction"))
        self.reduced = reduce_motion()
        self.dark = dark_appearance()
        self.box = tuple(self.controller._current_desktop_bounds())
        self.displays = [(r.x - self.box[0], r.y - self.box[1], r.width, r.height) for r in desktop_mac.monitors()]
        self.notch = self._notch()

    def _display(self, at):
        """The display `at` is on, as (x, y, w, h) relative to the desktop box, and `at` itself kept
        inside it: a point in the box that no display covers, as an arrival along a staggered
        edge can be, is where macOS puts the pointer, on the nearest display."""
        display, at = effects.display_for(at, self.displays or [(0.0, 0.0, self.box[2] - self.box[0], self.box[3] - self.box[1])])
        self._clock_point = at
        return display, at

    def _notch(self):
        geometry = notch_island.notch_geometry()
        if geometry is None:
            return None
        left, right, top, height = geometry
        primary_height = AppKit.NSScreen.screens()[0].frame().size.height
        return {"x": left - self.box[0], "y": primary_height - top - self.box[1], "w": right - left, "h": height,
                "r": NOTCH_RADIUS}

    def _run(self):
        """Events only move the Player on; the timer draws. Drawing here would put a frame on the
        main queue for every movement event, and at a 1000Hz mouse the ticks and the thud queue
        behind them."""
        # A crossing whose artwork the budget omitted stays dark; the next one starts afresh.
        if not self.budget.rate and not (self.budget.omitted and self.budget.bind(
                getattr(self, '_clock_refresh', 0), self._budget_key())):
            return
        screens = AppKit.NSScreen.screens()
        target = None
        if screens and self.box is not None and self._clock_point is not None:
            primary_height = screens[0].frame().size.height
            x, y = self._clock_point
            for screen in screens:
                frame = screen.frame()
                left = frame.origin.x - self.box[0]
                top = primary_height - frame.origin.y - frame.size.height - self.box[1]
                if left <= x < left + frame.size.width and top <= y < top + frame.size.height:
                    target = screen
                    break
        alive = getattr(self.timer, 'is_alive', lambda: False)()
        if not alive:
            self.budget.reset()
            self.timer.max_rate = None
        changed = self.timer.screen is not target
        clock_screen = target or max(screens or [None],
            key=lambda screen: screen.maximumFramesPerSecond() if screen else 0)
        self._clock_refresh = clock_screen.maximumFramesPerSecond() if clock_screen and divisor() == 1 else 0
        self._rates = self._refresh_rates(screens)
        if changed:
            self.timer.max_rate = None
        if alive and changed:
            self.timer.stop()
        if not alive or changed:
            self.timer.screen = target
            self.timer.start()

    def _refresh_rates(self, screens):
        if self.box is None or not screens:
            return ()
        primary_height = screens[0].frame().size.height
        rates = []
        for screen in screens:
            frame = screen.frame()
            rates.append((frame.origin.x - self.box[0],
                          primary_height - frame.origin.y - frame.size.height - self.box[1],
                          frame.size.width, frame.size.height, screen.maximumFramesPerSecond()))
        return tuple(rates)

    def _due(self, display, elapsed):
        clock = self._clock_refresh
        if not clock or display is None:
            return True
        x, y = display[0] + display[2] / 2.0, display[1] + display[3] / 2.0
        for left, top, width, height, rate in self._rates:
            if left <= x < left + width and top <= y < top + height:
                return not 0 < rate < clock or elapsed >= 1.0 / rate - 0.5 / clock
        return True

    def _tick(self, _timer):
        self._guard(self._draw)

    def portal_peek(self, frame, candidate=None, expires_at=None):
        self._portal_peek = (frame, candidate, expires_at if expires_at is not None else time.monotonic()+.25) if frame is not None and candidate else None
        if self._portal_peek is not None:
            self._begin()
            self._run()
        elif getattr(self.timer, 'is_alive', lambda: False)():
            self._guard(self._draw)

    def portal_arrival(self, view):
        if self.player.arrival is not None and self.player.arrival.get('portal_view') is not None:
            self.player.arrival['portal_view'] = view

    def _budget_key(self):
        """What the frame budget is for: the display, the effect and this crossing's compositions."""
        arrival = self.player.arrival
        return (id(self.timer.screen), getattr(self.fx, 'id', None), id(self.player.depart), id(arrival),
                getattr(arrival.get('fx') if arrival else None, 'id', None))

    def _draw(self):
        started = time.perf_counter()
        if not self.budget.rate:
            self.timer.stop()
            self._hide()
            return
        limited = self.timer.max_rate is not None
        if self.budget.bind(getattr(self, '_clock_refresh', 0), self._budget_key()) and limited:
            self.timer.stop()
            self.timer.max_rate = None
            self.timer.start()
        now = time.monotonic()
        depart = self.player.depart
        if depart is not None and depart["crossed_at"] is None and self.pressure_now is not None:
            level = self.pressure_now()
            self.player.push(now, depart["method"], depart["region"], depart["at"], level)
            if level <= 0.0:
                self.player.release()
        pens = []
        peek = getattr(self, '_portal_peek', None)
        if peek is not None and now < peek[2] and not self.player.busy:
            from core.portal_presentation import pens as portal_pens
            pens += portal_pens(peek[0], peek[1], (self.box[0], self.box[1]), 'mac', self.reduced)
        if self.fx is not None:
            from core.portal_presentation import player_view
            w, h = self.box[2] - self.box[0], self.box[3] - self.box[1]
            self._sync_cursor(now)
            pens += self.player.frames(now, self.fx, (w, h, "mac"), self.palette, self.reduced, self.dark,
                                       self.notch, portal_view=player_view(peek, (self.box[0], self.box[1])),
                                       due=self._due)
        if self._shake is not None:
            style, began, point = self._shake
            particle_pen = shake_effects.frame(style, now - began, point, dark=self.dark, reduced=self.reduced)
            if particle_pen is None:
                self._shake = None
            else:
                pens.append(particle_pen)
        if not pens:
            self._hide()
            if not self.player.busy and self._shake is None:
                self.timer.stop()
                self.fx = None
                self.pressure_now = None
                self._pending_cursor_snapshot = None
                self._cursor_event = None
            return
        self._generation_elapsed = time.perf_counter() - started
        self._frame_elapsed = self._generation_elapsed
        try:
            self._show(pens)
        except design_policy.RenderLimit:
            # Over the surface budget: this crossing's artwork is omitted and the next one binds
            # afresh, rather than _guard turning every effect off for the run.
            self.budget.rate = 0
            self.budget.omitted = True
            self.timer.stop()
            self._hide()
            return
        self._frame_elapsed = time.perf_counter() - started

    def _show(self, pens):
        boxes = [padded(pen, self.PAD) for pen in pens]
        screens = AppKit.NSScreen.screens()
        if not screens:
            self._hide()
            return
        primary_height = screens[0].frame().size.height
        # Resizing a window makes the window server replace its backing, and doing that every
        # frame drops frames, more at 120 Hz. A panel grows, with room to spare, only when the
        # effect outgrows it, and keeps its size until the effect ends. Pens that do not overlap
        # get a panel each, keyed (display, slot): two fans on opposite edges of one display
        # are two small backings, not one across the display.
        displays = []
        for screen in screens:
            frame = screen.frame()
            # This display in the effect's space: Quartz global, then relative to the desktop box.
            sx = frame.origin.x - self.box[0]
            sy = primary_height - (frame.origin.y + frame.size.height) - self.box[1]
            displays.append((sx, sy, sx + frame.size.width, sy + frame.size.height))
        extents, groups = panel_extents(boxes, displays, self._extents, self.GROW)
        members = {key: [pens[i] for i in indexes] for key, indexes in groups.items()}
        surfaces = [(right - left, bottom - top, screens[key[0]].backingScaleFactor(), 2)
                    for key, (left, top, right, bottom) in extents.items()]
        design_policy.check_surfaces(surfaces)
        design_policy.SURFACES.reserve(self, surfaces)
        self._remaining_paints = set()
        placed, drawn = {}, {}
        for key, (left, top, right, bottom) in extents.items():
            panel, view = self._panel(key)
            # Compared in global points, so a rearranged or resized display moves the panel too.
            placed[key] = (left + self.box[0], primary_height - (top + self.box[1]) - (bottom - top),
                           right - left, bottom - top)
            if self._placed.get(key) != placed[key]:
                panel.setFrame_display_(AppKit.NSMakeRect(*placed[key]), False)
            own = drawn[key] = members[key]
            before = self._drawn.get(key)
            if (before is not None and self._placed.get(key) == placed[key] and len(before) == len(own)
                    and all(a is b for a, b in zip(before, own))):
                continue
            self._remaining_paints.add(key)
            if self._work.get(key) is None:
                view.painter = lambda ctx, w, h, key=key: self._paint(ctx, *self._work[key], key, (w, h))
            self._work[key] = (own, (left, top))
            view.setNeedsDisplay_(True)
            if not panel.isVisible():
                panel.orderFrontRegardless()
        for key in [key for key in self.panels if key not in extents]:
            self._discard(key)
        self._extents, self._placed, self._drawn = extents, placed, drawn

    def _paint(self, ctx, pens, origin, key=(0, 0), size=None):
        started = time.perf_counter()
        if size is not None:
            # A kept panel still holds the last frame.
            Quartz.CGContextClearRect(ctx, ((0, 0), size))
        Quartz.CGContextTranslateCTM(ctx, -origin[0], -origin[1])
        replay(Quartz, ctx, pens)
        if key not in self._remaining_paints:
            return
        self._remaining_paints.discard(key)
        self._frame_elapsed += time.perf_counter() - started
        if not self._remaining_paints and self.budget.observe(self._frame_elapsed):
            self.timer.stop()
            self.timer.max_rate = self.budget.rate
            if self.budget.rate:
                self.timer.start()
            else:
                self._hide()

    def _panel(self, key):
        found = self.panels.get(key)
        if found is None:
            spares = list(self._spares)
            found = self.panels[key] = spares.pop() if spares else self._make_panel()
            self._spares = spares
        return found

    def _discard(self, key):
        panel, view = self.panels.pop(key)
        self._work.pop(key, None)
        view.painter = None
        if panel.isVisible():
            panel.orderOut_(None)
        panel.close()

    def _make_panel(self):
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 1, 1),
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        panel.setReleasedWhenClosed_(False)
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setHasShadow_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setIgnoresMouseEvents_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setAccessibilityElement_(False)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
            | AppKit.NSWindowCollectionBehaviorStationary
        )
        view = EffectsCanvas.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 1, 1))
        view.setAccessibilityElement_(False)
        view.logger = self.logger
        view.on_error = lambda: self._fail(logged=True)
        panel.setContentView_(view)
        return panel, view

    def _hide(self):
        self._extents = self._placed = self._drawn = {}
        self.cursor.finish()
        self.player.cursor_snapshot = None
        shown = bool(self.panels)
        for key in list(self.panels):
            self._discard(key)
        design_policy.SURFACES.release(self)
        if shown:
            self.prepare()

    def _guard(self, work, *args):
        if self.disabled:
            return
        try:
            work(*args)
        except Exception:
            self._fail()

    def _fail(self, logged=False):
        self.cursor.finish()
        if self.disabled:
            return
        self.disabled = True
        effect_id = getattr(self.fx, "id", None) or self.controller.cfg.crossing.get("glow_style")
        if logged:
            self.logger.error("crossing effect %r failed; effects off for this run", effect_id)
        else:
            self.logger.exception("crossing effect %r failed; effects off for this run", effect_id)
        self.player = effects.Player()
        try:
            self.timer.stop()
            self._hide()
        except Exception:
            pass


def _centre(region):
    return (region["x"] + region["w"] / 2.0, region["y"] + region["h"] / 2.0)


def panel_extents(boxes, displays, held, grow):
    """The panels the pens' padded `boxes` need: ({(display, slot): (left, top, right, bottom)},
    {(display, slot): indexes of the boxes it draws}). `displays` are (left, top, right, bottom) in
    the effect's space and `held` is the previous frame's extents: a panel keeps the slot whose
    held extent its box overlaps most, and grows, by `grow` beyond what it needs, only once the
    effect outgrows it."""
    extents, members = {}, {}
    groups = design_policy.backing_groups(boxes)
    for index, (sx, sy, sr, sb) in enumerate(displays):
        claimed = set()
        for (x0, y0, x1, y1), indexes in groups:
            left, top, right, bottom = max(x0, sx), max(y0, sy), min(x1, sr), min(y1, sb)
            if right - left < 1.0 or bottom - top < 1.0:
                continue
            slot = _slot(held, index, (left, top, right, bottom), claimed)
            claimed.add(slot)
            old = held.get((index, slot))
            if old is None or left < old[0] or top < old[1] or right > old[2] or bottom > old[3]:
                if old is not None:
                    left, top = min(left, old[0]), min(top, old[1])
                    right, bottom = max(right, old[2]), max(bottom, old[3])
                old = (left - grow, top - grow, right + grow, bottom + grow)
            # Displays can change under a running effect: a held extent stays on its display.
            extents[(index, slot)] = (max(sx, old[0]), max(sy, old[1]), min(sr, old[2]), min(sb, old[3]))
            members[(index, slot)] = indexes
    return extents, members


def _slot(held, index, box, claimed):
    """The slot on display `index` whose held extent overlaps `box` most, else the lowest free."""
    best, best_area = None, 0.0
    taken = set()
    for (display, slot), extent in held.items():
        if display != index:
            continue
        taken.add(slot)
        if slot in claimed:
            continue
        area = (max(0.0, min(box[2], extent[2]) - max(box[0], extent[0]))
                * max(0.0, min(box[3], extent[3]) - max(box[1], extent[1])))
        if area > best_area:
            best, best_area = slot, area
    if best is not None:
        return best
    slot = 0
    while slot in claimed or slot in taken:
        slot += 1
    return slot


def padded(pen, pad):
    """`pen`'s bounds grown by `pad`, but never past the display it is clipped to, where the pad
    would open an empty panel on the display beside it."""
    x0, y0, x1, y1 = pen.bounds[0] - pad, pen.bounds[1] - pad, pen.bounds[2] + pad, pen.bounds[3] + pad
    clip = getattr(pen, "clip", None)
    if clip is not None:
        x0, y0, x1, y1 = max(x0, clip[0]), max(y0, clip[1]), min(x1, clip[2]), min(y1, clip[3])
    return (x0, y0, x1, y1)


def strip_on_display(region, point, box):
    """A Quartz (x, y, w, h) strip cut to the display holding `point`: the engine measures an edge
    along the whole desktop, and a band along all of it spans displays one panel cannot show on,
    and empty space beside a shorter display."""
    if point is None or box is None:
        return region
    left, top, right, bottom = display_at(point, box)
    x, y, w, h = region
    x0, y0, x1, y1 = max(x, left), max(y, top), min(x + w, right), min(y + h, bottom)
    return region if x1 <= x0 or y1 <= y0 else (x0, y0, x1 - x0, y1 - y0)


def corner_box(corner, display):
    """The Quartz (x, y, w, h) box of `corner` of `display` (left, top, right, bottom), as the
    engine reports a corner push."""
    left, top, right, bottom = display
    vertical, horizontal = corner.split("_")
    size = crossing.CORNER_PX
    return (left if horizontal == "left" else right - size, top if vertical == "top" else bottom - size, size, size)


def display_at(point, box):
    """(left, top, right, bottom) of the display under `point` in Quartz points, else the desktop
    box: on displays of different sizes the way home runs along the pointer's own display, not
    along empty space in the box."""
    x, y = point
    for rect in desktop_mac.monitors():
        if rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height:
            return (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height)
    return box
