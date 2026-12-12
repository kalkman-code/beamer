"""Native editor checks for custom colours."""

import unittest
from pathlib import Path
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

import AppKit

from core import custom_colours
import custom_colour_editor
from custom_colour_editor import CustomColourEditor
import notch_beam


class FakePanel:
    """Stands in for NSColorPanel: records how it was opened and plays colours back."""

    def __init__(self):
        self._target = self.action = self.colour = self.title = None
        self.continuous = False
        self.shown = 0

    def sharedColorPanel(self):
        return self

    def sharedColorPanelExists(self):
        return True

    def setShowsAlpha_(self, _value):
        pass

    def setContinuous_(self, value):
        self.continuous = value

    def setTarget_(self, target):
        self._target = target

    def target(self):
        return self._target

    def setAction_(self, action):
        self.action = action

    def setColor_(self, colour):
        self.colour = colour

    def color(self):
        return self.colour

    def setTitle_(self, title):
        self.title = title

    def orderFront_(self, _sender):
        self.shown += 1

    def choose(self, value):
        self.colour = custom_colour_editor._colour(value)
        getattr(self._target, self.action.replace(":", "_"))(self)


class CustomColourEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.saved, self.reverted = [], []
        self.editor = CustomColourEditor(self.saved.append, on_revert=self.reverted.append)
        self.addCleanup(self.editor.cancel)

    def type(self, field, text):
        field.setStringValue_(text)
        self.editor.edited(field)

    def test_solid_and_eight_stop_gradient_load_and_apply(self):
        self.editor.load("ocean")
        for stops, angle in ((["#123456"], 0), (["#123456", "#abcdef"] * 4, 127)):
            value = custom_colours.make(stops, angle)
            self.editor.mode.value = "solid" if len(stops) == 1 else "gradient"
            self.editor.count.value = str(max(2, len(stops)))
            self.editor._reflect()
            for field, colour in zip(self.editor.fields, stops):
                field.setStringValue_(colour)
            self.editor.angle.setStringValue_(str(angle))
            self.editor.apply()
            self.assertEqual(self.saved[-1], value)
            self.assertEqual(self.editor.sample.value, value)
            for index, row in enumerate(self.editor.rows):
                self.assertEqual(row.isHidden(), index >= len(stops))

    def test_invalid_draft_cannot_replace_saved_colour(self):
        self.editor.load(custom_colours.make(["#123456"]))
        self.type(self.editor.fields[0], "#broken")
        self.editor.apply()
        self.assertEqual(self.saved, [])
        self.assertEqual(self.editor.sample.value, custom_colours.make(["#123456"]))
        self.assertEqual(self.editor.note.ink, "fault")
        self.assertIsNone(self.editor.swatches[0].colour)

    def test_typing_applies_after_a_pause_and_undo_goes_back(self):
        self.editor.load("custom:0:#123456")
        self.assertFalse(self.editor.undo.enabled)
        self.type(self.editor.fields[0], "0, 128, 255")
        self.assertTrue(self.editor.pending)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.editor.swatches[0].colour, "#0080ff")
        self.editor.delegate.commit_(None)
        self.assertEqual(self.saved, ["custom:0:#0080ff"])
        self.assertFalse(self.editor.pending)
        # The app reflecting the saved colour keeps the text as typed.
        self.editor._applying = True
        self.editor.load("custom:0:#0080ff")
        self.editor._applying = False
        self.assertEqual(str(self.editor.fields[0].stringValue()), "0, 128, 255")
        self.assertTrue(self.editor.undo.enabled)
        self.editor.undo.view.performClick_(None)
        self.assertEqual(self.reverted, ["custom:0:#123456"])

    def test_following_a_design_locks_every_editable_control(self):
        panel = FakePanel()
        with mock.patch.object(custom_colour_editor, "ColourPanel", panel):
            self.editor.pick(0)
            self.editor.set_enabled(False)
            self.assertIsNone(panel._target)
            self.editor.pick(1)
        self.assertEqual(panel.shown, 1)
        self.assertFalse(self.editor.count.enabled)
        self.assertFalse(self.editor.count.add.view.isEnabled())
        self.assertFalse(self.editor.count.remove.view.isEnabled())
        self.assertTrue(all(not field.isEnabled() for field in self.editor.fields))
        self.assertFalse(self.editor.angle.isEnabled())
        self.assertFalse(any(swatch.isAccessibilityEnabled() for swatch in self.editor.swatches))
        self.assertFalse(self.editor.undo.view.isEnabled())
        self.editor.set_angle(90)
        self.assertEqual(str(self.editor.angle.stringValue()), "0")
        self.editor.apply()
        self.editor.revert()
        self.assertEqual((self.saved, self.reverted), ([], []))

    def test_preset_selection_clears_custom_active_status(self):
        self.editor.load(custom_colours.make(["#123456"]))
        self.editor.load("ocean")
        self.assertIn("named colour", self.editor.note.text)
        self.assertFalse(self.editor.sample.isHidden())
        self.assertEqual(custom_colours.parse(self.editor.sample.value)["stops"], list(notch_beam.palette_values("ocean")))

    def test_preview_is_a_full_width_band(self):
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (600, 900)), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
        self.addCleanup(window.close)
        window.setReleasedWhenClosed_(False)
        content = window.contentView()
        content.addSubview_(self.editor.view)
        for constraint in (self.editor.view.leadingAnchor().constraintEqualToAnchor_(content.leadingAnchor()),
                           self.editor.view.trailingAnchor().constraintEqualToAnchor_(content.trailingAnchor()),
                           self.editor.view.topAnchor().constraintEqualToAnchor_(content.topAnchor())):
            constraint.setActive_(True)
        self.editor.load("custom:90:#ff0000,#0000ff")
        content.layoutSubtreeIfNeeded()
        band = self.editor.sample.frame()
        self.assertEqual(band.size.height, custom_colour_editor.PREVIEW_HEIGHT)
        self.assertGreaterEqual(band.size.width, self.editor.view.frame().size.width - 1)
        self.assertEqual(self.editor.sample.accessibilityLabel(), "Custom colour preview")
        self.assertIn("90 degrees", self.editor.sample.accessibilityValueDescription())
        # The band sits right under the mode switch, above the stops and angle that shape it.
        views = list(self.editor.view.arrangedSubviews())
        self.assertLess(views.index(self.editor.sample), views.index(self.editor.shape_row))
        self.assertLess(views.index(self.editor.shape_row), views.index(self.editor.rows[0]))
        # Drawn: red at the top, blue at the bottom for 90 degrees.
        rep = self.editor.sample.bitmapImageRepForCachingDisplayInRect_(self.editor.sample.bounds())
        self.editor.sample.cacheDisplayInRect_toBitmapImageRep_(self.editor.sample.bounds(), rep)
        top = rep.colorAtX_y_(int(rep.pixelsWide() / 2), 8)
        bottom = rep.colorAtX_y_(int(rep.pixelsWide() / 2), rep.pixelsHigh() - 8)
        self.assertGreater(top.redComponent(), top.blueComponent())
        self.assertGreater(bottom.blueComponent(), bottom.redComponent())

    def test_swatch_opens_the_colour_panel_and_hex_follows_it(self):
        self.editor.load("custom:0:#112233,#445566")
        swatch = self.editor.swatches[1]
        self.assertEqual(swatch.accessibilityLabel(), "Pick colour for stop 2")
        self.assertTrue(swatch.acceptsFirstResponder())
        panel = FakePanel()
        with mock.patch.object(custom_colour_editor, "ColourPanel", panel):
            swatch.accessibilityPerformPress()
            self.assertEqual(panel.shown, 1)
            self.assertEqual(custom_colour_editor.hex_of(panel.colour), "#445566")
            self.assertEqual(panel.title, "Pick a colour for stop 2")
            self.assertTrue(panel.continuous)
            panel.choose("#ff0000")
            self.assertEqual(str(self.editor.fields[1].stringValue()), "#ff0000")
            self.assertEqual(swatch.colour, "#ff0000")
            self.assertEqual(self.editor.sample.value, "custom:0:#112233,#ff0000")
            self.assertEqual(self.saved, [])
            panel.choose("#00ff00")
            self.assertTrue(self.editor.pending)
            self.editor.delegate.commit_(None)
            self.assertEqual(self.saved, ["custom:0:#112233,#00ff00"])
            # Typing moves the swatch, and the panel opens on the typed colour.
            self.editor.fields[1].setStringValue_("0, 0, 255")
            self.editor.edited(self.editor.fields[1])
            self.assertEqual(swatch.colour, "#0000ff")
            swatch.accessibilityPerformPress()
            self.assertEqual(custom_colour_editor.hex_of(panel.colour), "#0000ff")
            # Loading another colour lets go of the panel.
            self.editor.load("ocean")
            self.assertIsNone(panel._target)

    def test_dial_points_the_gradient(self):
        self.editor.load("custom:0:#112233,#445566")
        self.editor.dial.setFrame_(((0, 0), (32, 32)))
        self.editor.dial.point(AppKit.NSMakePoint(16, 31))
        self.assertEqual(str(self.editor.angle.stringValue()), "90")
        self.assertEqual(self.editor.sample.value, "custom:90:#112233,#445566")
        self.editor.dial.point(AppKit.NSMakePoint(1, 16))
        self.assertEqual(str(self.editor.angle.stringValue()), "180")
        self.assertTrue(self.editor.pending)
        self.assertFalse(self.editor.dial.acceptsFirstResponder())

    def test_mac_palette_and_gradient_coordinates(self):
        value = custom_colours.make(["#123456", "#abcdef"], 90)
        self.assertEqual(list(notch_beam.palette_values(value)), ["#123456", "#abcdef"])
        self.assertEqual(notch_beam.custom_gradient_points(value, 200, 20), ((.5, 1), (.5, 0)))
        self.assertIsNone(notch_beam.custom_gradient_points("ocean", 200, 20))


if __name__ == "__main__":
    unittest.main()
