"""Small pictures that show what a feature does: two machines and what travels between them.

Drawn from the theme, so they follow the palette and need no asset for either appearance."""

import AppKit
import objc
import math

import theme
from macos_compat import native_dictionary
from core.i18n import N_, tr
from core.transfer_preview import pair_geometry

HEIGHT = 96.0
MACHINE = (150.0, 56.0)

# key: (left machine, right machine, words on the arrow, arrow direction)
PICTURES = {
    "input-mode": (N_("This Mac"), N_("Other computer"), N_("Keyboard and mouse"), "right"),
    "input-sources": (N_("Two computers"), N_("This Mac"), N_("Keyboard from one, pointer from the other"), "right"),
    "key-routes": (N_("This Mac"), N_("Other computer"), N_("Only the keys you chose"), "right"),
    "key-source": (N_("Other computer"), N_("This Mac"), N_("Only the keys you allow"), "right"),
    "local-keys": (N_("This Mac"), N_("Other computer"), N_("These keys stay here"), "stop"),
    "media-keys": (N_("This Mac"), N_("Other computer"), N_("Media keys"), "right"),
    "sending": (N_("This Mac"), N_("Paired computer"), N_("Files and folders"), "right"),
    "receiving": (N_("Paired computer"), N_("This Mac"), N_("Offers you accept"), "right"),
    "clipboard": (N_("This Mac"), N_("Other computer"), N_("Text and images you copy"), "both"),
}


class FeaturePicture(AppKit.NSView):
    def isFlipped(self):
        return True

    @objc.python_method
    def configure(self, spec, compact=False):
        self.spec = spec
        self.compact = compact
        self._geometry = None
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.picture_height = self.heightAnchor().constraintEqualToConstant_(HEIGHT)
        self.picture_height.setActive_(True)
        left, right, words, _way = spec
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
        self.setAccessibilityLabel_(f"{tr(left)}, {tr(words)}, {tr(right)}")
        return self

    @objc.python_method
    def _attributes(self, font, ink, alignment=AppKit.NSTextAlignmentCenter):
        paragraph = AppKit.NSMutableParagraphStyle.alloc().init()
        paragraph.setAlignment_(alignment)
        paragraph.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        return native_dictionary({AppKit.NSFontAttributeName: font,
                AppKit.NSForegroundColorAttributeName: theme.colour(ink),
                AppKit.NSParagraphStyleAttributeName: paragraph})

    @objc.python_method
    def _text_height(self, text, width, font):
        rect = AppKit.NSString.stringWithString_(tr(text)).boundingRectWithSize_options_attributes_(
            (max(1, width), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin,
            self._attributes(font, "ink"))
        return math.ceil(rect.size.height)

    @objc.python_method
    def _measure(self, width):
        width = min(720, width)
        if self._geometry is not None and self._geometry[0] == width:
            return self._geometry[1]
        machine_width = min(MACHINE[0], max(1, (width - 64) / 2))
        machine_height = max(MACHINE[1], *(self._text_height(title, machine_width - 12,
            theme.font(theme.TYPE["small"], 600)) + 20 for title in self.spec[:2]))
        caption = self._text_height(self.spec[2], width, theme.font(theme.TYPE["small"]))
        result = machine_width, machine_height, caption
        self._geometry = width, result
        return result

    def setFrameSize_(self, size):
        width, height = size
        if hasattr(self, "spec") and width > 0:
            if self.compact:
                height = self.pair_geometry(width)['height']
            else:
                _machine_width, machine_height, caption = self._measure(width)
                height = max(HEIGHT, caption + machine_height + 24)
            self.picture_height.setConstant_(height)
        objc.super(FeaturePicture, self).setFrameSize_((width, height))

    @objc.python_method
    def pair_geometry(self, width):
        return pair_geometry(width, self.spec[:2], self.spec[2],
            lambda text, room, bold: self._text_height(text, room,
                theme.font(theme.TYPE['small'], 600 if bold else 400)))

    @objc.python_method
    def _draw_pair(self):
        layout = self.pair_geometry(self.bounds().size.width)
        def rect(box):
            x, y, width, height = box
            return ((x, y), (width, height))
        for title, machine, icon, label in zip(self.spec[:2], layout['machines'], layout['icons'], layout['labels']):
            box = AppKit.NSInsetRect(rect(machine), .5, .5)
            path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(box, 7, 7)
            theme.colour('well').setFill()
            path.fill()
            theme.colour('edge').setStroke()
            path.stroke()
            x, y, _, _ = icon
            monitor = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((x + 2.5, y + 3.5), (15, 10)), 1, 1)
            monitor.setLineWidth_(1.5)
            monitor.moveToPoint_((x + 10, y + 13.5))
            monitor.lineToPoint_((x + 10, y + 17))
            monitor.moveToPoint_((x + 6, y + 17))
            monitor.lineToPoint_((x + 14, y + 17))
            theme.colour('ink_3').setStroke()
            monitor.stroke()
            AppKit.NSString.stringWithString_(tr(title)).drawInRect_withAttributes_(
                rect(label), self._attributes(theme.font(theme.TYPE['small'], 600), 'ink'))
        x, y, _, _ = layout['chevron']
        arrow = AppKit.NSBezierPath.bezierPath()
        arrow.setLineWidth_(2)
        arrow.setLineJoinStyle_(AppKit.NSRoundLineJoinStyle)
        arrow.setLineCapStyle_(AppKit.NSRoundLineCapStyle)
        arrow.moveToPoint_((x + 13, y + 10))
        arrow.lineToPoint_((x + 19, y + 16))
        arrow.lineToPoint_((x + 13, y + 22))
        theme.colour('signal').setStroke()
        arrow.stroke()
        AppKit.NSString.stringWithString_(tr(self.spec[2])).drawInRect_withAttributes_(
            rect(layout['caption']), self._attributes(theme.font(theme.TYPE['small']), 'ink_2', AppKit.NSTextAlignmentLeft))

    @objc.python_method
    def _machine(self, x, y, title):
        width, height, _caption = self._measure(self.bounds().size.width)
        rect = ((x, y), (width, height))
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 7, 7)
        theme.colour("well").setFill()
        path.fill()
        theme.colour("edge").setStroke()
        path.stroke()
        font = theme.font(theme.TYPE["small"], 600)
        text_height = self._text_height(title, width - 12, font)
        AppKit.NSString.stringWithString_(tr(title)).drawInRect_withAttributes_(
            ((x + 6, y + (height - text_height) / 2), (width - 12, text_height + 1)),
            self._attributes(font, "ink"))

    @objc.python_method
    def _head(self, x, y, direction):
        path = AppKit.NSBezierPath.bezierPath()
        path.moveToPoint_((x, y))
        path.lineToPoint_((x - 8 * direction, y - 5))
        path.lineToPoint_((x - 8 * direction, y + 5))
        path.closePath()
        path.fill()

    def drawRect_(self, _rect):
        if self.compact:
            self._draw_pair()
            return
        left, right, words, way = self.spec
        width = min(720, self.bounds().size.width)
        AppKit.NSGraphicsContext.saveGraphicsState()
        transform = AppKit.NSAffineTransform.transform()
        transform.translateXBy_yBy_((self.bounds().size.width - width) / 2, 0)
        transform.concat()
        machine_width, machine_height, caption = self._measure(width)
        top = caption + 12
        middle = top + machine_height / 2
        self._machine(0.5, top + 0.5, tr(left))
        self._machine(width - machine_width - 0.5, top + 0.5, tr(right))
        start, end = machine_width + 8, width - machine_width - 8
        centre = (start + end) / 2
        ink = "ink_3" if way == "stop" else "signal"
        theme.colour(ink).setFill()
        theme.colour(ink).setStroke()
        line = AppKit.NSBezierPath.bezierPath()
        line.setLineWidth_(1.5)
        if way == "stop":
            line.moveToPoint_((start, middle))
            line.lineToPoint_((centre - 7, middle))
            line.moveToPoint_((centre + 7, middle))
            line.lineToPoint_((end, middle))
            line.setLineDash_count_phase_([3.0, 4.0], 2, 0)
            line.stroke()
            cross = AppKit.NSBezierPath.bezierPath()
            cross.setLineWidth_(2)
            for sign in (1, -1):
                cross.moveToPoint_((centre - 5, middle - 5 * sign))
                cross.lineToPoint_((centre + 5, middle + 5 * sign))
            cross.stroke()
        else:
            line.moveToPoint_((start, middle))
            line.lineToPoint_((end - 2, middle))
            line.stroke()
            self._head(end, middle, 1)
            if way == "both":
                self._head(start, middle, -1)
        AppKit.NSString.stringWithString_(tr(words)).drawInRect_withAttributes_(
            ((0, 4), (width, caption + 1)), self._attributes(theme.font(theme.TYPE["small"]), "ink_2"))
        AppKit.NSGraphicsContext.restoreGraphicsState()


def picture(key):
    """The picture for a feature row, or None where a picture would add nothing to the words."""
    spec = PICTURES.get(key)
    return FeaturePicture.alloc().init().configure(spec, key in ('sending', 'receiving')) if spec else None
