"""Native custom crossing-colour controls, laid out around a large live preview.

Like the rest of the Design page, a valid colour applies as you make it: a short pause after
typing, picking or dragging saves it, and Return saves at once. Undo colour changes goes back
to the colour the editor was opened on."""

import math

import AppKit
import objc

from core import colour_catalogue, custom_colours
from core.i18n import tr
import motion
import theme
import widgets

PREVIEW_HEIGHT = 72
SWATCH_SIZE = 28
DIAL_SIZE = 32
COMMIT_DELAY = 0.35
# The shared colour panel, held here so tests can stand in for it.
ColourPanel = AppKit.NSColorPanel


def _colour(value):
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
        *(int(value[index:index + 2], 16) / 255 for index in (1, 3, 5)), 1.0)


def hex_of(colour):
    """#rrggbb for any NSColor the colour panel hands back, read in sRGB."""
    srgb = colour.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    if srgb is None:
        srgb = colour.colorUsingColorSpaceName_(AppKit.NSCalibratedRGBColorSpace)
    channels = (srgb.redComponent(), srgb.greenComponent(), srgb.blueComponent())
    return "#" + "".join(f"{max(0, min(255, round(channel * 255))):02x}" for channel in channels)


def describe(value):
    """What the preview shows, for VoiceOver and the tooltip."""
    spec = custom_colours.parse(value)
    if spec is None:
        return ""
    if len(spec["stops"]) == 1:
        return tr("Solid {colour}").format(colour=spec["stops"][0])
    return tr("Gradient of {count} stops at {angle} degrees: {colours}").format(
        count=len(spec["stops"]), angle=spec["angle"], colours=", ".join(spec["stops"]))


class _CustomColourBand(AppKit.NSView):
    """The large preview: the solid colour or the gradient at its angle, full editor width."""

    value = None

    def isFlipped(self):
        return True

    def isAccessibilityElement(self):
        return True

    def accessibilityRole(self):
        return AppKit.NSAccessibilityImageRole

    @objc.python_method
    def show(self, value):
        self.value = value
        words = describe(value)
        self.setAccessibilityValueDescription_(words)
        self.setToolTip_(words)
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        spec = custom_colours.parse(self.value)
        bounds = self.bounds()
        width, height = bounds.size.width, bounds.size.height
        if spec is None or width <= 0:
            return
        stops = spec["stops"]
        colours = [_colour(value) for value in stops]
        if len(colours) == 1:
            colours *= 2
        radius = theme.RADIUS["field"] + 2
        shape = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            ((0.5, 0.5), (width - 1, height - 1)), radius, radius)
        x0, y0, x1, y1 = custom_colours.endpoints(width, height, spec["angle"])
        AppKit.NSGraphicsContext.saveGraphicsState()
        shape.addClip()
        AppKit.NSGradient.alloc().initWithColors_(colours).drawFromPoint_toPoint_options_((x0, y0), (x1, y1), 3)
        AppKit.NSGraphicsContext.restoreGraphicsState()
        _colour(custom_colours.accent(stops[0], theme.is_dark())).setStroke()
        shape.setLineWidth_(1)
        shape.stroke()


class _CustomStopSwatch(widgets._LayoutPressable):
    """A stop's colour. Click, Space or Return opens the colour panel on it."""

    colour = None

    def isFlipped(self):
        return True

    @objc.python_method
    def show(self, colour):
        self.colour = colour
        self.setAccessibilityValueDescription_(
            tr("Current colour {colour}").format(colour=colour or tr("empty")))
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        chip = AppKit.NSInsetRect(self.bounds(), 2.5, 2.5)
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(chip, 5, 5)
        if self.colour:
            _colour(self.colour).setFill()
            path.fill()
            theme.colour("edge").setStroke()
        else:
            theme.colour("fault").setStroke()
            path.moveToPoint_((AppKit.NSMinX(chip), AppKit.NSMaxY(chip)))
            path.lineToPoint_((AppKit.NSMaxX(chip), AppKit.NSMinY(chip)))
        path.setLineWidth_(1)
        path.stroke()
        if not getattr(self, "enabled", True):
            theme.colour("panel").colorWithAlphaComponent_(.55).setFill()
            path.fill()


class _CustomAngleDial(AppKit.NSView):
    """Shows the gradient's direction; click or drag to point it. The angle field beside it is the
    keyboard and VoiceOver control, so the dial takes no focus."""

    owner = None
    enabled = True

    def isFlipped(self):
        return True

    def acceptsFirstResponder(self):
        return False

    def acceptsFirstMouse_(self, _event):
        return True

    @objc.python_method
    def point(self, location):
        if not self.enabled or self.owner is None:
            return
        bounds = self.bounds()
        dx = location.x - AppKit.NSMidX(bounds)
        dy = location.y - AppKit.NSMidY(bounds)
        if abs(dx) < 1 and abs(dy) < 1:
            return
        self.owner.set_angle(round(math.degrees(math.atan2(dy, dx))) % 360)

    def mouseDown_(self, event):
        self.point(self.convertPoint_fromView_(event.locationInWindow(), None))

    def mouseDragged_(self, event):
        self.point(self.convertPoint_fromView_(event.locationInWindow(), None))

    def drawRect_(self, _rect):
        ring = AppKit.NSInsetRect(self.bounds(), 2, 2)
        theme.colour("rule").setStroke()
        circle = AppKit.NSBezierPath.bezierPathWithOvalInRect_(ring)
        circle.setLineWidth_(1.5)
        circle.stroke()
        try:
            angle = int(str(self.owner.angle.stringValue()).strip()) % 360
        except (AttributeError, ValueError):
            angle = 0
        radians = math.radians(angle)
        length = ring.size.width / 2 - 4
        centre = (AppKit.NSMidX(ring), AppKit.NSMidY(ring))
        tip = (centre[0] + math.cos(radians) * length, centre[1] + math.sin(radians) * length)
        ink = theme.colour("ink" if self.enabled else "ink_3")
        ink.set()
        line = AppKit.NSBezierPath.bezierPath()
        line.moveToPoint_(centre)
        line.lineToPoint_(tip)
        line.setLineWidth_(2)
        line.setLineCapStyle_(AppKit.NSLineCapStyleRound)
        line.stroke()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((tip[0] - 2.5, tip[1] - 2.5), (5, 5))).fill()


class _Edit(AppKit.NSObject):
    """Field delegate, colour panel target and the short commit timer."""

    def controlTextDidChange_(self, notification):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner.edited(notification.object())

    def control_textView_doCommandBySelector_(self, _control, _view, selector):
        if selector in ("insertNewline:", b"insertNewline:"):
            owner = getattr(self, "owner", None)
            if owner is not None:
                owner.apply()
        return False

    def colourChanged_(self, panel):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner.picked(panel.color())

    def commit_(self, _ignored):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner.apply()


class _StopCount:
    """Two to eight stops: the count between Remove stop and Add stop."""

    def __init__(self, on_change):
        self._value = "2"
        self.on_change = on_change
        self.view = widgets.stack(False, spacing=6)
        self.view.setAccessibilityLabel_(tr("Stops"))
        self.remove = widgets.action_button("−", lambda: self.step(-1), scale="small", cap=40)
        self.remove.view.setAccessibilityLabel_(tr("Remove the last stop"))
        self.remove.view.setToolTip_(tr("Remove the last stop"))
        self.label = widgets.Label("", theme.TYPE["body"])
        self.add = widgets.action_button("+", lambda: self.step(1), scale="small", cap=40)
        self.add.view.setAccessibilityLabel_(tr("Add stop"))
        self.add.view.setToolTip_(tr("Add stop"))
        for view in (self.remove.view, self.label.view, self.add.view):
            self.view.addArrangedSubview_(view)
        self.enabled = True
        self.value = "2"

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        self._value = str(max(2, min(8, int(value))))
        self.label.set(text=tr("2 stops") if self._value == "2" else tr("{count} stops").format(count=self._value))
        self.add.set_enabled(self.enabled and int(self._value) < 8)
        self.remove.set_enabled(self.enabled and int(self._value) > 2)

    def step(self, delta):
        if self.enabled:
            self.value = int(self.value) + delta
            self.on_change(edited=True)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self.value = self.value


class CustomColourEditor:
    def __init__(self, on_apply, on_preview=None, on_revert=None):
        self.on_apply = on_apply
        self.on_preview = on_preview
        self.on_revert = on_revert or on_apply
        self.enabled = True
        self._loading = False
        self._applying = False
        self._picking = None
        self._baseline = None
        self._saved = None
        self.delegate = _Edit.alloc().init()
        self.delegate.owner = self
        self.view = widgets.stack(spacing=10)
        self.view.setAlignment_(AppKit.NSLayoutAttributeWidth)
        widgets.add(self.view, widgets.with_alpha(widgets.Label(tr("Custom colour"), theme.TYPE["body"], 600).view, "design-custom-colour"))
        self.mode = widgets.Segmented(
            [("solid", tr("Solid colour")), ("gradient", tr("Gradient"))], on_change=self._mode_changed)
        self.mode.view.setAccessibilityLabel_(tr("Custom colour mode"))
        widgets.add(self.view, widgets.field_row(None, self.mode.view)[0])

        self.sample = _CustomColourBand.alloc().init()
        self.sample.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.sample.heightAnchor().constraintEqualToConstant_(PREVIEW_HEIGHT).setActive_(True)
        self.sample.setAccessibilityLabel_(tr("Custom colour preview"))
        self.sample.show(custom_colours.make(["#5fd4f4"]))
        widgets.add(self.view, self.sample)

        # Stop count and angle sit directly under the preview they shape.
        self.count = _StopCount(self._reflect)
        container, self.angle = widgets.field()
        widgets.cap_field_width(container, 64)
        widgets.size(container, width=64)
        self.angle.setStringValue_("0")
        self.angle.setDelegate_(self.delegate)
        self.angle.setAccessibilityLabel_(tr("Gradient angle in degrees"))
        self.angle.setToolTip_(tr("Angle in degrees, 0 to 359"))
        self.dial = _CustomAngleDial.alloc().init()
        self.dial.owner = self
        widgets.size(self.dial, DIAL_SIZE, DIAL_SIZE)
        self.dial.setToolTip_(tr("Drag to set the gradient direction"))
        self.dial.setAccessibilityElement_(False)
        # Beside the preview the inspector is too narrow for both controls
        # on one line. The count already includes the translated word for stops.
        self.shape_row = widgets.stack(spacing=8)
        widgets.add(self.shape_row, self.count.view, full_width=False)
        self.angle_row = widgets.stack(False, spacing=8)
        angle_label = widgets.Label(tr("Angle"), theme.TYPE["small"], 600, ink="ink_2").view
        angle_label.widthAnchor().constraintGreaterThanOrEqualToConstant_(96).setActive_(True)
        self.angle_row.addArrangedSubview_(angle_label)
        self.angle_row.addArrangedSubview_(self.dial)
        self.angle_row.addArrangedSubview_(container)
        self.angle_row.addArrangedSubview_(widgets.Label("°", theme.TYPE["body"], ink="ink_2").view)
        widgets.add(self.shape_row, self.angle_row, full_width=False)
        widgets.add(self.view, self.shape_row)

        self.fields, self.rows, self.swatches, self.captions = [], [], [], []
        for index in range(8):
            container, control = widgets.field()
            widgets.cap_field_width(container, 160)
            control.setStringValue_("#5fd4f4" if index == 0 else "#c57cf4")
            control.setAccessibilityLabel_(tr("Colour stop {number}").format(number=index + 1))
            control.setToolTip_(tr("Hex #RRGGBB or RGB 0, 128, 255"))
            control.setDelegate_(self.delegate)
            swatch = widgets.pressable(lambda number=index: self.pick(number), radius=6, cls=_CustomStopSwatch)
            widgets.size(swatch, SWATCH_SIZE, SWATCH_SIZE)
            swatch.setToolTip_(tr("Pick a colour"))
            caption = widgets.Label(tr("Colour stop {number}").format(number=index + 1), theme.TYPE["small"], 600, ink="ink_2")
            # Captions line up at 96 points; a longer translation widens its own row.
            caption.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(96).setActive_(True)
            row = widgets.stack(False, spacing=8)
            for view in (caption.view, swatch, container):
                row.addArrangedSubview_(view)
            row.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
            widgets.add(self.view, row)
            self.fields.append(control)
            self.rows.append(row)
            self.swatches.append(swatch)
            self.captions.append(caption)

        self.note = widgets.Label(tr("Choose a colour above or apply your own colour."), theme.TYPE["note"], ink="ink_2", wrap=True)
        widgets.add(self.view, self.note.view)
        self.undo = widgets.action_button(tr("Undo colour changes"), self.revert)
        self.undo.view.setToolTip_(tr("Go back to the colour you had before these changes"))
        # Help, then Undo, both at the leading edge under the stops they describe.
        self.help = widgets.Label(tr(
            "Click a swatch to pick a colour, or type hex #RRGGBB or RGB 0, 128, 255. "
            "Changes apply as you make them."), theme.TYPE["note"], ink="ink_2", wrap=True)
        widgets.add(self.view, self.help.view)
        undo_row = widgets.stack(False, spacing=0)
        undo_row.addArrangedSubview_(self.undo.view)
        undo_row.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        widgets.add(self.view, undo_row)
        self.mode.value = "solid"
        self._reflect()
        self._loaded_form = self._form_state(use_editor=False)
        self._loaded_source, self._loaded_sample = 'custom', self.sample.value
        self._reflect_undo()

    def _mode_changed(self, *_ignored):
        self._reflect(edited=True)

    def _count(self):
        return int(self.count.value or "2") if self.mode.value == "gradient" else 1

    def _reflect(self, *_ignored, edited=False):
        gradient = self.mode.value == "gradient"
        count = self._count()
        motion.set_hidden_now(self.shape_row, not gradient)
        for index, row in enumerate(self.rows):
            motion.set_hidden_now(row, index >= count)
        if gradient:
            # A stop the count reveals starts as its neighbour, so the gradient stays valid.
            for previous, field in zip(self.fields, self.fields[1:count]):
                if not str(field.stringValue()).strip():
                    field.setStringValue_(previous.stringValue())
        self.captions[0].set(text=tr("Colour stop {number}").format(number=1) if gradient else tr("Colour"))
        self.fields[0].setAccessibilityLabel_(
            tr("Colour stop {number}").format(number=1) if gradient else tr("Hex colour"))
        for index, swatch in enumerate(self.swatches):
            swatch.setAccessibilityLabel_(tr("Pick colour") if count == 1 else
                                          tr("Pick colour for stop {number}").format(number=index + 1))
        if hasattr(self, "note"):
            self.preview()
            if edited:
                self.schedule()

    def _form_state(self, *, use_editor=True):
        def text(field):
            editor = field.currentEditor() if use_editor else None
            return str(editor.string() if editor is not None else field.stringValue())
        return dict(mode=self.mode.value, count=self.count.value, angle=text(self.angle),
                    fields=[text(field) for field in self.fields])

    def navigation_state(self, *, source=None, draft=None):
        form = self._form_state()
        return dict(**form, dirty=form != self._loaded_form, sample=self.sample.value,
                    source_changed=source is not None and source != self._loaded_source,
                    draft_changed=draft is not None and draft != self._loaded_sample,
                    note=(self.note.text, self.note.ink))

    def restore_navigation_state(self, state):
        # Keep incomplete text and its last preview without publishing a new draft.
        self._loading = True
        try:
            self.mode.value = state['mode']
            self.count.value = state['count']
            for field, text in zip((*self.fields, self.angle), (*state['fields'], state['angle'])):
                field.setStringValue_(text)
                editor = field.currentEditor()
                if editor is not None:
                    editor.setString_(text)
            self._reflect()
            self.sample.show(state['sample'])
            self.note.set(state['note'][0], ink=state['note'][1])
        finally:
            self._loading = False

    def load(self, value):
        if self._applying:
            # The app reflecting the colour this editor just applied: keep the text as typed.
            self._saved = value
            self._loaded_form = self._form_state(use_editor=False)
            self._loaded_source, self._loaded_sample = 'custom', value
            self.note.set(tr("Custom colour is selected."), ink="ink_2")
            self._reflect_undo()
            return
        self.cancel()
        self._detach_panel()
        self._loading = True
        spec = custom_colours.parse(value)
        named = spec is None
        if spec is None:
            spec = {"stops": list(colour_catalogue.palette(value)), "angle": 0}
        self.mode.value = "solid" if len(spec["stops"]) == 1 else "gradient"
        self.count.value = str(max(2, len(spec["stops"])))
        self.angle.setStringValue_(str(spec["angle"]))
        for control, colour in zip(self.fields, spec["stops"]):
            control.setStringValue_(colour)
        self.sample.show(custom_colours.make(spec["stops"], spec["angle"]))
        self._reflect()
        self.note.set(tr("A named colour is selected. Pick or type a colour to replace it.") if named else
                      tr("Custom colour is selected."), ink="ink_2")
        self._loading = False
        self._loaded_form = self._form_state(use_editor=False)
        self._loaded_source = 'named' if named else 'custom'
        self._loaded_sample = self.sample.value
        self._baseline = self._saved = value
        self._reflect_undo()

    def _value(self):
        gradient = self.mode.value == "gradient"
        count = self._count()
        angle = int(str(self.angle.stringValue()).strip()) if gradient else 0
        return custom_colours.make([custom_colours.input_colour(field.stringValue())
                                    for field in self.fields[:count]], angle)

    def preview(self):
        for swatch, field in zip(self.swatches, self.fields):
            try:
                swatch.show(custom_colours.input_colour(field.stringValue()))
            except (TypeError, ValueError):
                swatch.show(None)
        self.dial.setNeedsDisplay_(True)
        try:
            value = self._value()
        except (TypeError, ValueError):
            value = None
        if value is None:
            self.note.set(tr("Enter hex #RRGGBB or three RGB numbers from 0 to 255, and an angle from 0 to 359."), ink="fault")
            return
        self.sample.show(value)
        if self._saved is not None and value != self._saved:
            self.note.set(tr("Previewing. This colour saves when you pause."), ink="ink_2")
        if (self.on_preview is not None and not self._loading
                and self.enabled and not self.view.isHiddenOrHasHiddenAncestor()):
            self.on_preview(value)

    # Live apply ------------------------------------------------------------------------------

    def edited(self, _field=None):
        self.preview()
        self.schedule()

    def schedule(self):
        """Save after a short pause, like every other Design control."""
        if self._loading or not self.enabled:
            return
        self.cancel()
        self.delegate.performSelector_withObject_afterDelay_("commit:", None, COMMIT_DELAY)
        self.pending = True

    def cancel(self):
        AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(self.delegate, "commit:", None)
        self.pending = False

    def dispose(self):
        self.cancel()
        self._detach_panel()

    pending = False

    def apply(self):
        self.cancel()
        if not self.enabled:
            return
        self.preview()
        try:
            value = self._value()
        except (TypeError, ValueError):
            return
        if value is None or value == self._saved:
            return
        self._applying = True
        try:
            self.on_apply(value)
        finally:
            self._applying = False
        self._saved = value
        self._reflect_undo()

    def revert(self):
        self.cancel()
        if not self.enabled or self._baseline is None or self._baseline == self._saved:
            return
        baseline = self._baseline
        self._detach_panel()
        self.on_revert(baseline)
        self._baseline = baseline
        self._reflect_undo()

    def _reflect_undo(self):
        self.undo.set_enabled(self.enabled and self._baseline is not None and self._baseline != self._saved)

    # Colour panel -----------------------------------------------------------------------------

    def pick(self, index):
        """Open the colour panel on a stop. The panel stays open; the hex field, swatch and
        preview follow it, and the colour saves when the pointer rests."""
        if not self.enabled:
            return
        try:
            start = custom_colours.input_colour(self.fields[index].stringValue())
        except (TypeError, ValueError):
            start = "#ffffff"
        panel = ColourPanel.sharedColorPanel()
        panel.setShowsAlpha_(False)
        panel.setContinuous_(True)
        self._picking = None
        panel.setTarget_(None)
        panel.setColor_(_colour(start))
        panel.setTitle_(tr("Pick a colour") if self._count() == 1 else
                        tr("Pick a colour for stop {number}").format(number=index + 1))
        self._picking = index
        panel.setTarget_(self.delegate)
        panel.setAction_("colourChanged:")
        panel.orderFront_(None)

    def picked(self, colour):
        if self._picking is None or not self.enabled:
            return
        field = self.fields[self._picking]
        field.setStringValue_(hex_of(colour))
        editor = field.currentEditor()
        if editor is not None:
            editor.setString_(field.stringValue())
        self.edited(field)

    def _detach_panel(self):
        if self._picking is None:
            return
        self._picking = None
        if ColourPanel.sharedColorPanelExists():
            panel = ColourPanel.sharedColorPanel()
            if panel.target() is self.delegate:
                panel.setTarget_(None)
                panel.setAction_(None)

    def set_angle(self, angle):
        if not self.enabled:
            return
        self.angle.setStringValue_(str(angle))
        editor = self.angle.currentEditor()
        if editor is not None:
            editor.setString_(str(angle))
        self.edited(self.angle)

    def set_enabled(self, enabled):
        self.enabled = enabled
        if not enabled:
            self.cancel()
            self._detach_panel()
        self.mode.set_enabled(enabled)
        self.count.set_enabled(enabled)
        for field in self.fields + [self.angle]:
            field.setEnabled_(enabled)
        for swatch in self.swatches:
            swatch.enabled = enabled
            swatch.setNeedsDisplay_(True)
        self.dial.enabled = enabled
        self.dial.setNeedsDisplay_(True)
        self._reflect_undo()
