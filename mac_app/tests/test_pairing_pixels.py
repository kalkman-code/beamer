"""Real AppKit pairing views, cached without ordering a window onto the desktop."""

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

import AppKit

import machines
import machines_panel
import kvm_bridge_app
import theme
from mac_app.tests.render_output import source_sha
import widgets
from core import feature_flags, settings_sync
from core.tests.phone_features import phone_features


def bitmap(view, scale):
    view.layoutSubtreeIfNeeded()
    bounds = view.bounds()
    width, height = round(bounds.size.width), round(bounds.size.height)
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, width * scale, height * scale, 8, 4, True, False,
        AppKit.NSCalibratedRGBColorSpace, 0, 0,
    )
    rep.setSize_((width, height))
    view.cacheDisplayInRect_toBitmapImageRep_(bounds, rep)
    return rep


def save(rep, path):
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True)


def colour(rep, x, y):
    c = rep.colorAtX_y_(x, y)
    if c is None:
        return 1.0, 1.0, 1.0
    c = c.colorUsingColorSpace_(AppKit.NSColorSpace.sRGBColorSpace())
    return c.redComponent(), c.greenComponent(), c.blueComponent()


def offsets(rep, boxes, scale):
    measured = []
    for field in boxes.fields:
        container = field.superview()
        rect = container.convertRect_toView_(container.bounds(), boxes.view)
        # Bitmap rows run top-down; NSStackView's coordinates run bottom-up.
        x, y, w, h = rect.origin.x, boxes.view.bounds().size.height - rect.origin.y - rect.size.height, rect.size.width, rect.size.height
        left, right = round((x + 4) * scale), round((x + w - 4) * scale)
        top, bottom = round((y + 4) * scale), round((y + h - 4) * scale)
        foreground = theme.rgb(theme.T["ink"])
        ink = [(px, py) for py in range(top, bottom) for px in range(left, right)
               if sum(abs(a - b) for a, b in zip(colour(rep, px, py), foreground)) < 0.45]
        if not ink:
            measured.append(None)
            continue
        lx, rx = min(p[0] for p in ink), max(p[0] for p in ink) + 1
        ty, by = min(p[1] for p in ink), max(p[1] for p in ink) + 1
        measured.append({"digit": field.stringValue(), "dx": round((lx + rx) / 2 - (x + w / 2) * scale, 3),
                         "dy": round((ty + by) / 2 - (y + h / 2) * scale, 3),
                         "ink": [lx, ty, rx, by], "inner": [(x + 1) * scale, (y + 1) * scale, (x + w - 1) * scale, (y + h - 1) * scale]})
    return measured


def atlas(reps, path, columns=1):
    width, height = reps[0].pixelsWide(), reps[0].pixelsHigh()
    rows = (len(reps) + columns - 1) // columns
    combined = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, width * columns, height * rows, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(combined))
    for index, rep in enumerate(reps):
        image = AppKit.NSImage.alloc().initWithSize_(rep.size())
        image.addRepresentation_(rep)
        image.drawInRect_fromRect_operation_fraction_(((index % columns * width, (rows - index // columns - 1) * height), (width, height)),
                                                      AppKit.NSZeroRect, AppKit.NSCompositingOperationCopy, 1)
    AppKit.NSGraphicsContext.restoreGraphicsState()
    save(combined, path)


class PairingPixelsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()
        cls.renders = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", ROOT / "renders"))
        cls.renders.mkdir(parents=True, exist_ok=True)

    def setUp(self):
        self.enterContext(phone_features())
        if self._testMethodName in {
            "test_code_pairing_leads_the_machines_and_uses_primary_style",
            "test_pairing_dialog_geometry_at_minimum_and_large_logical_sizes",
            "test_phone_button_visibility_tracks_the_feature_flag",
        }:
            self.enterContext(mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", True))
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 720, 920), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setAppearance_(theme.appearance_named(True))
        owner = SimpleNamespace(window=self.window, _shown=lambda text: text, _pair_mobile=lambda: None)
        controller = SimpleNamespace(cfg=SimpleNamespace(hide_addresses=False), input_ready=True,
                                     links={},
                                     owner=SimpleNamespace(on=None),
                                     book=SimpleNamespace(peers=lambda: [], read=lambda: []))
        settings_store = mock.Mock()
        settings_store.current.return_value = {"peers": []}
        self.panel = machines_panel.MachinesPanel(controller, settings_store, mock.Mock(), owner)
        self.panel.open = True
        self.panel.rows = lambda: []
        self.panel.service = SimpleNamespace(code=None, machines=lambda: [], seconds_left=60, outcome=None,
                                              known=None, error=None, tcp_error=None, tcp_port=24821,
                                              nearby_status={"state": "inactive"},
                                              qr_text=lambda address: None,
                                              cancel_nearby=lambda: None)
        self.address_patch = mock.patch.object(machines_panel.pairing, "pairing_address", return_value="192.0.2.20")
        self.address_patch.start()
        self.addCleanup(self.address_patch.stop)
        self.body = widgets.stack(spacing=20)
        widgets.add(self.body, self.panel.machines_module.view)
        widgets.add(self.panel.pairing_host, self.panel.sheet.view)
        self.window.contentView().addSubview_(self.body)
        content = self.window.contentView()
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.body.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 20),
            self.body.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 20),
            self.body.trailingAnchor().constraintEqualToAnchor_constant_(content.trailingAnchor(), -20),
            self.body.bottomAnchor().constraintLessThanOrEqualToAnchor_constant_(content.bottomAnchor(), -20),
        ])
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()

    def test_peer_metric_separator_renders_without_breaking_label_from_value(self):
        metrics = machines_panel.response_metrics_text(4, 5, 1)
        self.assertEqual(machines_panel.response_metrics_text(None, None, None), "")
        label = widgets.Label(metrics,
                              theme.TYPE["note"], wrap=True)
        container = widgets.stack(spacing=0)
        widgets.add(container, label.view)
        content = self.window.contentView()
        content.addSubview_(container)
        AppKit.NSLayoutConstraint.activateConstraints_([
            container.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 0),
            container.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 0),
            container.widthAnchor().constraintEqualToConstant_(250),
            container.heightAnchor().constraintEqualToConstant_(72),
        ])
        content.layoutSubtreeIfNeeded()
        image = bitmap(container, 2)
        occupied = []
        for y in range(image.pixelsHigh()):
            if any(sum(colour(image, x, y)) < 1.2 for x in range(image.pixelsWide())):
                occupied.append(y)
        self.assertTrue(occupied, "peer metrics did not render")
        self.assertIn("Other computer:\u00a05 ms", label.view.stringValue())
        self.assertLess(max(occupied), image.pixelsHigh(), "rendered metrics exceed the available card height")

    def test_minimum_peer_metrics_keep_each_label_with_its_value_in_the_render(self):
        metrics = machines_panel.response_metrics_text(4, 5, 1)
        self.assertIn("Other computer:\u00a05 ms", metrics)
        self.assertIn("Variation:\u00a01 ms", metrics)
        self.assertIn("\u00a0·\u00a0", metrics)
        label = widgets.Label(metrics, theme.TYPE["note"], wrap=True)
        container = widgets.stack(spacing=0)
        widgets.add(container, label.view)
        content = self.window.contentView()
        content.addSubview_(container)
        AppKit.NSLayoutConstraint.activateConstraints_([
            container.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 0),
            container.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 0),
            container.widthAnchor().constraintEqualToConstant_(250),
            container.heightAnchor().constraintEqualToConstant_(72),
        ])
        content.layoutSubtreeIfNeeded()
        image = bitmap(container, 2)
        ink_rows = [y for y in range(image.pixelsHigh())
                    if any(sum(colour(image, x, y)) < 1.2 for x in range(image.pixelsWide()))]
        bands = []
        for y in ink_rows:
            if not bands or y > bands[-1][-1] + 1:
                bands.append([y])
            else:
                bands[-1].append(y)
        self.assertGreaterEqual(len(bands), 1, "peer metrics must produce visible text")
        self.assertLess(max(ink_rows), image.pixelsHigh(),
                             "wrapped peer metrics must stay inside the card")

    def tearDown(self):
        self.window.makeFirstResponder_(None)
        self.window.close()

    def test_digits_are_centred_from_rendered_pixels_at_both_scales(self):
        self.panel.select_step("code")
        report = []
        failures = []
        for scale in (1, 2):
            for state in ("typed", "shown"):
                boxes = self.panel.code_boxes if state == "typed" else self.panel.shown_code_boxes
                if state == "shown":
                    self.panel.service.code = "012345"
                    self.panel.refresh()
                else:
                    self.panel.service.code = None
                    self.panel.refresh()
                strips = []
                for digit in "0123456789":
                    self.window.makeFirstResponder_(None)
                    if state == "typed":
                        boxes.clear()
                        boxes.focus(self.window)
                        boxes.fields[0].selectText_(None)
                        self.window.firstResponder().insertText_(digit * 6)
                        self.assertEqual(boxes.value, digit * 6)
                        editor = boxes.fields[-1].currentEditor()
                        self.assertIsNotNone(editor)
                        editor.setSelectedRange_((1, 0))
                        editor.setInsertionPointColor_(AppKit.NSColor.clearColor())
                    else:
                        self.panel.service.code = digit * 6
                        self.panel.refresh()
                    self.window.contentView().layoutSubtreeIfNeeded()
                    rep = bitmap(boxes.view, scale)
                    strips.append(rep)
                    rows = offsets(rep, boxes, scale)
                    report.append({"scale": scale, "state": state, "digit": digit, "boxes": rows})
                    for index, row in enumerate(rows):
                        if row is None or abs(row["dx"]) > 1 or abs(row["dy"]) > 1:
                            failures.append((scale, state, digit, index, row))
                atlas(strips, self.renders / f"mac-digits-{state}-{scale}x.png")
                if state == "typed":
                    self.window.makeFirstResponder_(None)
                    for field, digit in zip(boxes.fields, "482913"):
                        field.setStringValue_(digit)
                    save(bitmap(self.panel.sheet.view, scale), self.renders / f"mac-sheet-typed-{scale}x.png")
        (self.renders / "mac-measurements.json").write_text(json.dumps(report, indent=2))
        self.assertEqual(failures, [], f"ink must centre within one physical pixel ({len(failures)} failures): {failures[:6]}")
        self.assertTrue(hasattr(self.panel, "shown_code_boxes"), "the hosted code must use the same six boxes")

    def test_empty_pair_action_has_a_disabled_rendered_state(self):
        self.panel.select_step("code")
        self.panel._wanted = lambda: ("address", "192.0.2.40")
        self.panel._refresh_sheet(False)
        self.window.contentView().layoutSubtreeIfNeeded()
        empty = bitmap(self.panel.confirm_button.view, 2)
        self.assertEqual(self.panel.confirm_button.style, "plain")

        for field, digit in zip(self.panel.code_boxes.fields, "482913"):
            field.setStringValue_(digit)
        self.panel._refresh_sheet(False)
        self.window.contentView().layoutSubtreeIfNeeded()
        ready = bitmap(self.panel.confirm_button.view, 2)
        self.assertEqual(self.panel.confirm_button.style, "primary")

        differing = 0
        for y in range(empty.pixelsHigh()):
            for x in range(empty.pixelsWide()):
                first, second = colour(empty, x, y), colour(ready, x, y)
                if sum(abs(a - b) for a, b in zip(first, second)) > 0.12:
                    differing += 1
        self.assertGreater(differing, 12, "The empty-code action must paint differently from the enabled action")

    def test_disappeared_candidate_replaces_the_stale_hint_on_screen(self):
        candidate = {"name": "Laptop", "pair_id": "shown-code", "pairing": 3,
                     "address": "192.0.2.31", "platform": "macos"}
        self.panel.service.machines = lambda: [candidate]
        self.panel._heard_key = None
        self.panel._refresh_heard()
        row = self.panel.heard_list.arrangedSubviews()[0]
        row.accessibilityPerformPress()
        self.panel.service.machines = lambda: []
        self.panel._heard_key = None
        self.panel._refresh_heard()
        self.window.contentView().layoutSubtreeIfNeeded()

        image = bitmap(self.panel.pair_status.view, 2)
        ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                  if sum(colour(image, x, y)) < 1.2)
        self.assertIn("no longer available", self.panel.pair_status.text.lower())
        self.assertNotIn("Six digits, as shown on Laptop", self.panel.pair_status.text)
        self.assertGreater(ink, 12, "the disappearance message must paint in the visible status row")

    def test_hidden_nearby_name_is_distinct_and_draws_without_identity(self):
        self.panel.controller.cfg.hide_addresses = True
        entry = {"token": "synthetic-test-token", "id": "paired-pc", "name": "Computer 2",
                 "platform": "windows", "host": "192.0.2.30", "port": 24820,
                 "send": True, "allow_drive": True, "linked": True}
        paired = machines.row(entry, "Computer 2", live=True, kind="connected", status="", here=False,
                              driving=False, inbound=False, has_link=True)
        self.panel.rows = lambda: [paired]
        peer = {"id": "nearby-test", "name": "Computer 2", "address": "192.0.2.5",
                "platform": "macos", "pairing": 3}
        self.panel.service.nearby_status = {"state": "choosing", "seconds_left": 50,
                                            "peers": [peer], "peer": None}
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        row = self.panel.nearby_choices.arrangedSubviews()[0]
        rendered = bitmap(row, 2)
        ink = sum(1 for y in range(rendered.pixelsHigh()) for x in range(rendered.pixelsWide())
                  if sum(colour(rendered, x, y)) < 1.2)
        self.assertIn("Nearby device 1", row.accessibilityLabel())
        self.assertNotIn("Computer 2", row.accessibilityLabel())
        self.assertNotIn("192.0.2.5", row.accessibilityLabel())
        self.assertGreater(ink, 30, "the anonymised name must render in the candidate row")
        self.assertEqual(self.panel.nearby_next_action.text, "Select a nearby computer to continue.")
        self.assertFalse(self.panel.nearby_next_action.view.isHidden())
        action_ink = bitmap(self.panel.nearby_next_action.view, 2)
        self.assertTrue(any(sum(colour(action_ink, x, y)) < 1.2
                            for y in range(action_ink.pixelsHigh()) for x in range(action_ink.pixelsWide())))

    def test_nearby_candidate_tile_keeps_its_width_and_hostname_between_privacy_modes(self):
        peer = {"id": "candidate", "name": "fixture-candidate-with-a-long-descriptive-workstation-name.example",
                "address": "192.0.2.30", "platform": "windows", "pairing": 3}
        self.panel.service.nearby_status = {"state": "choosing", "seconds_left": 50,
                                            "peers": [peer], "peer": None}
        widths = []
        for hidden in (False, True):
            self.panel.controller.cfg.hide_addresses = hidden
            self.panel._nearby_key = None
            self.panel.refresh()
            self.window.contentView().layoutSubtreeIfNeeded()
            row = self.panel.nearby_choices.arrangedSubviews()[0]
            frame = row.convertRect_toView_(row.bounds(), self.panel.nearby_choices)
            widths.append(frame.size.width)
            self.assertGreater(frame.size.width, 400, "candidate tile must fill the available choice column")
            label = row.subviews()[0]
            image = bitmap(label, 2)
            ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                      if sum(colour(image, x, y)) < 1.2)
            self.assertGreater(ink, 30, "candidate name must paint within its full-width tile")
            if not hidden:
                self.assertIn("fixture\N{NON-BREAKING HYPHEN}candidate", label.stringValue())
        self.assertLess(max(widths) - min(widths), 1,
                        f"privacy changes must not shrink the candidate row: {widths}")

    def test_c13_hostname_hyphens_stay_unbroken_in_render_at_minimum_and_large_sizes(self):
        import subprocess

        peer = {"id": "candidate", "name": "fixture-candidate-with-a-long-descriptive-workstation-name.example",
                "address": "192.0.2.30", "platform": "windows", "pairing": 3}
        self.panel.service.nearby_status = {"state": "choosing", "seconds_left": 50,
                                            "peers": [peer], "peer": None}
        scenes = []
        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.setFrame_display_(((100000, 100000), (width, height)), False)
                self.panel._nearby_key = None
                self.panel.refresh()
                self.window.contentView().layoutSubtreeIfNeeded()
                row = self.panel.nearby_choices.arrangedSubviews()[0]
                label = row.subviews()[0]
                self.assertIn("fixture\N{NON-BREAKING HYPHEN}candidate", label.stringValue())
                text_storage = AppKit.NSTextStorage.alloc().initWithAttributedString_(label.attributedStringValue())
                layout = AppKit.NSLayoutManager.alloc().init()
                text_storage.addLayoutManager_(layout)
                text_container = AppKit.NSTextContainer.alloc().initWithContainerSize_(
                    (label.bounds().size.width, 1000))
                text_container.setLineFragmentPadding_(0)
                layout.addTextContainer_(text_container)
                glyph_range = layout.glyphRangeForTextContainer_(text_container)
                text = str(text_storage.string())
                index = glyph_range.location
                while index < glyph_range.location + glyph_range.length:
                    _rect, line_glyphs = layout.lineFragmentRectForGlyphAtIndex_effectiveRange_(index, None)
                    characters, _actual = layout.characterRangeForGlyphRange_actualGlyphRange_(line_glyphs, None)
                    line = text[characters.location:characters.location + characters.length].rstrip()
                    self.assertFalse(line.endswith(("-", "\N{NON-BREAKING HYPHEN}")),
                                     f"hostname must not wrap at its own hyphen: {line!r}")
                    index = line_glyphs.location + line_glyphs.length
                rendered = bitmap(label, 2)
                ink = [(x, y) for y in range(rendered.pixelsHigh())
                       for x in range(rendered.pixelsWide()) if sum(colour(rendered, x, y)) < 1.2]
                self.assertGreater(len(ink), 50, "the candidate hostname must paint in the row")
                self.assertGreaterEqual(min(x for x, _y in ink), 0)
                self.assertLess(max(x for x, _y in ink), rendered.pixelsWide())
                frame = label.convertRect_toView_(label.bounds(), self.panel.nearby_choices)
                scenes.append({"id": f"nearby-hostname-{width}x{height}", "containers": [{
                    "id": "nearby-candidate", "rect": [0, 0, frame.size.width, frame.size.height],
                    "minInset": 0, "texts": [{"id": "candidate-hostname",
                                                "rect": [0, 0, frame.size.width, frame.size.height]}],
                }]})
        geometry = {"version": 1, "source": {"sha": source_sha(ROOT),
            "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes}
        (self.renders / "c13-hostname-geometry.json").write_text(json.dumps(geometry, indent=2) + "\n")

    def test_p11_hidden_candidate_keeps_one_rendered_name_when_list_order_changes(self):
        self.panel.controller.cfg.hide_addresses = True
        first = {"id": "candidate-a", "name": "workstation-a.example", "address": "192.0.2.5",
                 "platform": "windows", "pairing": 3}
        second = {"id": "candidate-b", "name": "workstation-b.example", "address": "192.0.2.6",
                  "platform": "macos", "pairing": 3}
        selected_names = []
        for width, height, peers in ((640, 540, [first, second]), (1227, 1333, [second, first])):
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            self.panel.service.nearby_status = {"state": "choosing", "seconds_left": 50,
                                                "peers": peers, "peer": None}
            self.panel._nearby_key = None
            self.panel.refresh()
            self.window.contentView().layoutSubtreeIfNeeded()
            row = self.panel.nearby_choices.arrangedSubviews()[peers.index(first)]
            image = bitmap(row, 2)
            self.assertGreater(sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                                   if sum(colour(image, x, y)) < 1.2), 20,
                               "the privacy-safe candidate label must paint")
            self.assertIn("Nearby device 1", row.accessibilityLabel())
            self.panel.service.nearby_status = {"state": "exchanging", "seconds_left": 45,
                                                "peers": peers, "peer": first}
            self.panel.refresh()
            self.window.contentView().layoutSubtreeIfNeeded()
            selected = self.panel.nearby_peer_label.text
            self.assertIn("Nearby device 1", selected)
            self.assertNotIn("workstation-a.example", selected)
            self.assertNotIn("192.0.2.5", selected)
            label_image = bitmap(self.panel.nearby_peer_label.view, 2)
            self.assertGreater(sum(1 for y in range(label_image.pixelsHigh())
                                   for x in range(label_image.pixelsWide())
                                   if sum(colour(label_image, x, y)) < 1.2), 20,
                               "the selected private name must render at both window sizes")
            selected_names.append(selected)
        self.assertEqual(selected_names[0], selected_names[1])

    def test_p8_nearby_terminal_copy_keeps_its_last_pair_together_in_the_render(self):
        scenes = []
        for state in ("refused", "expired", "not_saved"):
            for width in (640, 1227):
                with self.subTest(state=state, width=width):
                    height = 540 if width == 640 else 1333
                    self.window.setFrame_display_(((100000, 100000), (width, height)), False)
                    self.panel.service.nearby_status = {"state": state, "seconds_left": 0,
                                                        "peers": [], "peer": None}
                    self.panel.refresh()
                    label = self.panel.nearby_status_label
                    image = bitmap(label.view, 2)
                    ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                              if sum(colour(image, x, y)) < 2.2)
                    self.assertGreater(ink, 10, "the terminal nearby guidance must paint")
                    self.assertIn("\u00a0", label.text,
                                  "the last two words must stay together at both rendered sizes")
                    frame = label.view.convertRect_toView_(label.view.bounds(), self.panel.sheet.view)
                    scenes.append({"id": f"{state}-{width}x{height}", "containers": [{
                        "id": "nearby-status", "rect": [0, 0, width, height], "minInset": 0,
                        "texts": [{"id": "status-copy", "rect": [frame.origin.x, frame.origin.y,
                                   frame.size.width, frame.size.height]}],
                    }]})
        source = source_sha(ROOT)
        (self.renders / "p8-nearby-copy-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": source, "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_p9_names_is_lowercase_in_the_rendered_shared_settings_note(self):
        note = widgets.note(settings_sync.group_note(["names"], True), reading=False)
        content = self.window.contentView()
        content.addSubview_(note.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            note.view.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 0),
            note.view.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 0),
            note.view.widthAnchor().constraintEqualToConstant_(360),
            note.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(24),
        ])
        for width, height in ((640, 540), (1227, 1333)):
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            content.layoutSubtreeIfNeeded()
            image = bitmap(note.view, 2)
            ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                      if sum(colour(image, x, y)) < 1.2)
            self.assertIn("names", note.text)
            self.assertNotIn("Names", note.text)
            self.assertGreater(ink, 20, "the lower-case sharing label must paint at both window sizes")

    def test_discovery_metadata_uses_one_rendered_trailing_column_at_minimum_and_large_sizes(self):
        first = {"name": "Second Synthetic Computer", "address": "192.0.2.40",
                 "pair_id": "first", "pairing": 3, "platform": "macos"}
        second = {"name": "Second Synthetic Computer", "address": "192.0.2.43",
                  "pair_id": "second", "pairing": 3, "platform": "macos"}
        self.panel.service.machines = lambda: [first, second]

        for width, height in ((640, 540), (1227, 1333)):
            with self.subTest(width=width, height=height):
                self.window.setFrame_display_(((100000, 100000), (width, height)), False)
                self.panel._heard_key = None
                self.panel.refresh()
                self.window.contentView().layoutSubtreeIfNeeded()
                rows = self.panel.heard_list.arrangedSubviews()
                details = [row.subviews()[0].arrangedSubviews()[2] for row in rows]
                frames = [view.convertRect_toView_(view.bounds(), self.panel.heard_list) for view in details]
                self.assertEqual(len(frames), 2)
                self.assertLessEqual(abs((frames[0].origin.x + frames[0].size.width) -
                                         (frames[1].origin.x + frames[1].size.width)), 1,
                                     f"discovery metadata must share a trailing edge: {frames}")
                for view in details:
                    rendered = bitmap(view, 2)
                    ink = sum(1 for y in range(rendered.pixelsHigh()) for x in range(rendered.pixelsWide())
                              if sum(colour(rendered, x, y)) < 1.2)
                    self.assertGreater(ink, 10, "candidate platform and address must remain visible")

    def test_empty_discovery_has_only_one_rendered_address_recovery_instruction(self):
        self.panel.select_step("code")
        self.panel.service.machines = lambda: []
        self.panel._heard_key = None
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        self.assertIn("go back and choose Enter an address", self.panel.host_instructions.stringValue())
        self.assertNotIn("choose IP address", self.panel.heard_empty.text.lower())
        for view in (self.panel.host_instructions, self.panel.heard_empty.view):
            image = bitmap(view, 2)
            ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                      if sum(colour(image, x, y)) < 1.2)
            self.assertGreater(ink, 10, "pairing guidance must remain visible after removing duplicate copy")

    def test_host_start_error_names_only_the_visible_recovery_action(self):
        self.panel.select_step("code")
        self.panel.service.begin_pairing = mock.Mock(
            side_effect=machines_panel.pairing.PairingError("Cannot bind 192.0.2.9"))
        self.panel._show_code()
        self.window.contentView().layoutSubtreeIfNeeded()
        message = self.panel.hosted_status.text
        image = bitmap(self.panel.hosted_status.view, 2)
        ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                  if sum(colour(image, x, y)) < 1.2)
        self.assertIn("Choose Back to select another method", message)
        self.assertNotIn("192.0.2.9", message)
        self.assertNotIn("address", message.lower())
        self.assertNotIn("retry", message.lower())
        self.assertGreater(ink, 10, "the recovery instruction must paint on the error card")
        self.assertEqual(self.panel.confirm_button.style, "plain",
                         "an error card must keep only Show a code as its primary action")

    def test_host_error_and_expiry_render_pair_as_secondary_to_show_code(self):
        for state in ("host-error", "host-expired"):
            with self.subTest(state=state):
                self.panel.select_step("code")
                if state == "host-error":
                    self.panel.service.begin_pairing = mock.Mock(
                        side_effect=machines_panel.pairing.PairingError("Cannot bind 192.0.2.9"))
                    self.panel._show_code()
                else:
                    self.panel._host_open_error = False
                    self.panel._showing = True
                    self.panel.service.outcome = "expired"
                    self.panel._refresh_code(False)
                    self.panel._refresh_sheet(False)
                self.window.contentView().layoutSubtreeIfNeeded()
                show = bitmap(self.panel.show_button.view, 2)
                pair = bitmap(self.panel.confirm_button.view, 2)
                point = lambda image: (image.pixelsWide() // 2, image.pixelsHigh() // 2)
                show_colour = colour(show, *point(show))
                pair_colour = colour(pair, *point(pair))
                difference = sum(abs(a - b) for a, b in zip(show_colour, pair_colour))
                self.assertGreater(difference, 0.25,
                                   f"{state} must paint Pair as a secondary action beside Show a code")

    def test_cancel_pairing_renders_as_a_secondary_action_on_the_method_step(self):
        self.panel.open = True
        self.panel.step = "choose"
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        cancel = bitmap(self.panel.pair_button.view, 2)
        self.assertEqual(self.panel.pair_button.style, "plain")
        self.panel.pair_button.set_style("primary")
        self.window.contentView().layoutSubtreeIfNeeded()
        primary = bitmap(self.panel.pair_button.view, 2)
        changed = sum(1 for y in range(cancel.pixelsHigh()) for x in range(cancel.pixelsWide())
                      if sum(abs(a - b) for a, b in zip(colour(cancel, x, y), colour(primary, x, y))) > 0.12)
        self.assertGreater(changed, 20, "the rendered cancel action must stay visually secondary")

    def test_hidden_pairing_errors_use_the_same_rendered_mask_as_other_identity_text(self):
        self.panel.controller.cfg.hide_addresses = True
        self.panel._say("Pairing could not use 192.0.2.42 at fixture.example.", "fault")
        self.window.contentView().layoutSubtreeIfNeeded()
        text = self.panel.pair_status.text
        self.assertNotIn("192.0.2.42", text)
        self.assertNotIn("fixture.example", text)
        self.assertIn("•••", text)
        rendered = bitmap(self.panel.pair_status.view, 2)
        ink = sum(1 for y in range(rendered.pixelsHigh()) for x in range(rendered.pixelsWide())
                  if sum(colour(rendered, x, y)) < 1.2)
        self.assertGreater(ink, 10, "the privacy-safe error text must remain visible")

    def test_pairing_method_buttons_share_the_rendered_width(self):
        import math
        from core import i18n

        previous_language = i18n.language()
        try:
            for code in i18n.LANGUAGES:
                with self.subTest(language=code):
                    i18n.install(code)
                    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                        AppKit.NSMakeRect(0, 0, 720, 920),
                        AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
                    window.setReleasedWhenClosed_(False)
                    window.setAppearance_(theme.appearance_named(True))
                    try:
                        owner = SimpleNamespace(window=window, _shown=lambda text: text, _pair_mobile=lambda: None)
                        controller = SimpleNamespace(cfg=SimpleNamespace(hide_addresses=False), input_ready=True,
                                                     links={},
                                                     owner=SimpleNamespace(on=None),
                                                     book=SimpleNamespace(peers=lambda: [], read=lambda: []))
                        settings_store = mock.Mock()
                        settings_store.current.return_value = {"peers": []}
                        panel = machines_panel.MachinesPanel(controller, settings_store, mock.Mock(), owner)
                        panel.open = True
                        panel.rows = lambda: []
                        panel.service = self.panel.service
                        body = widgets.stack(spacing=20)
                        widgets.add(body, panel.machines_module.view)
                        widgets.add(panel.pairing_host, panel.sheet.view)
                        content = window.contentView()
                        content.addSubview_(body)
                        AppKit.NSLayoutConstraint.activateConstraints_([
                            body.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 20),
                            body.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 20),
                            body.trailingAnchor().constraintEqualToAnchor_constant_(content.trailingAnchor(), -20),
                            body.bottomAnchor().constraintLessThanOrEqualToAnchor_constant_(content.bottomAnchor(), -20),
                        ])
                        panel.refresh()
                        panel.select_step("choose")
                        content.layoutSubtreeIfNeeded()
                        buttons = list(panel.method_buttons.values())
                        widths = [button.view.frame().size.width for button in buttons]
                        heights = [button.view.frame().size.height for button in buttons]
                        self.assertTrue(all(width > 0 for width in widths), f"method choices did not render: {widths}")
                        self.assertTrue(all(height > 0 for height in heights), f"method choices had zero height: {heights}")
                        self.assertLess(max(widths) - min(widths), 1,
                                        f"pairing method choices must share a width: {widths}")
                        self.assertLess(max(heights) - min(heights), 1,
                                        f"pairing method choices must share a height: {heights}")
                        rects = []
                        for button in buttons:
                            title = button.view.attributedTitle()
                            frame = button.view.frame()
                            self.assertTrue(button.view.cell().usesSingleLineMode(),
                                            f"choice button must stay single-line: {button.title!r}")
                            self.assertFalse(button.view.cell().wraps(),
                                             f"choice button must not wrap: {button.title!r}")
                            self.assertGreaterEqual(frame.size.width, math.ceil(title.size().width) + 24,
                                                    f"choice button too narrow for {button.title!r}: {frame.size.width}")
                            wrapped = title.boundingRectWithSize_options_(
                                (max(1, frame.size.width - 24), 10000),
                                AppKit.NSStringDrawingUsesLineFragmentOrigin,
                            )
                            self.assertLessEqual(math.ceil(wrapped.size.height), math.ceil(title.size().height) + 1,
                                                 f"choice button wrapped onto multiple lines: {button.title!r}")
                            rects.append(button.view.convertRect_toView_(button.view.bounds(), panel.sheet.view))
                        for index, first in enumerate(rects):
                            self.assertLessEqual(AppKit.NSMaxX(first), panel.sheet.view.bounds().size.width + 1)
                            for second in rects[index + 1:]:
                                self.assertFalse(AppKit.NSIntersectsRect(first, second),
                                                 f"choice buttons overlapped in {code}: {first} vs {second}")
                    finally:
                        window.close()
        finally:
            i18n.install(previous_language)

    def test_hosted_and_entered_code_digits_render_at_the_same_weight(self):
        self.panel.select_step("code")
        self.panel.service.code = "888888"
        self.panel.refresh()
        self.panel.code_boxes.fields[0].setStringValue_("8")
        self.window.contentView().layoutSubtreeIfNeeded()
        hosted = offsets(bitmap(self.panel.shown_code_boxes.view, 2), self.panel.shown_code_boxes, 2)[0]
        entered = offsets(bitmap(self.panel.code_boxes.view, 2), self.panel.code_boxes, 2)[0]
        hosted_size = (hosted["ink"][2] - hosted["ink"][0], hosted["ink"][3] - hosted["ink"][1])
        entered_size = (entered["ink"][2] - entered["ink"][0], entered["ink"][3] - entered["ink"][1])
        self.assertLessEqual(max(abs(a - b) for a, b in zip(hosted_size, entered_size)), 1,
                             f"the rendered digit weights must match: hosted={hosted_size}, entered={entered_size}")

    def test_missing_peer_disk_usage_does_not_paint_unavailable_copy(self):
        entry = {"token": "disk-usage-pixel-test", "id": "disk-peer", "name": "Pixel peer",
                 "platform": "windows", "host": "192.0.2.30", "port": 24820,
                 "send": True, "allow_drive": True, "linked": True}
        paired = machines.row(entry, "Pixel peer", live=True, kind="connected", status="", here=False,
                              driving=False, inbound=False, has_link=True)
        self.panel.rows = lambda: [paired]
        self.panel._rows_key = None
        self.panel.refresh(force_rows=True)
        self.panel.computer_more[entry["token"]].set_open(True)
        self.window.contentView().layoutSubtreeIfNeeded()
        card = self.panel.list.arrangedSubviews()[0]
        disk = self.panel._disk_notes[entry["token"]]
        self.assertEqual(disk.text, "")
        without_copy = bitmap(card, 2)
        disk.set("Home disk usage unavailable")
        disk.view.setHidden_(False)
        self.window.contentView().layoutSubtreeIfNeeded()
        with_copy = bitmap(card, 2)
        difference = sum(
            1 for y in range(with_copy.pixelsHigh()) for x in range(with_copy.pixelsWide())
            if sum(abs(a - b) for a, b in zip(colour(without_copy, x, y), colour(with_copy, x, y))) > 0.12
        )
        self.assertGreater(difference, 20, "the card must omit the missing-data status in its rendered pixels")

    def test_disabled_send_action_has_rendered_reason(self):
        entry = {"token": "send-help-pixel-test", "id": "send-peer", "name": "Pixel peer",
                 "platform": "windows", "host": "192.0.2.30", "port": 24820,
                 "send": True, "allow_drive": True, "linked": True, "in_use": False}
        paired = machines.row(entry, "Pixel peer", live=True, kind="connected", status="", here=False,
                              driving=False, inbound=False, has_link=True)
        self.panel.rows = lambda: [paired]
        self.panel._rows_key = None
        self.panel.refresh(force_rows=True)
        self.panel.computer_more[entry["token"]].set_open(True)
        self.window.contentView().layoutSubtreeIfNeeded()
        help_label = self.panel._action_help_labels[entry["token"]]
        rendered = bitmap(help_label.view, 2)
        ink = sum(1 for y in range(rendered.pixelsHigh()) for x in range(rendered.pixelsWide())
                  if sum(colour(rendered, x, y)) < 1.2)
        self.assertGreater(ink, 20, "the disabled send reason must paint in the peer card")

    def test_selected_discovery_row_has_a_rendered_accent_outline(self):
        first = {"name": "Selected computer", "address": "192.0.2.40", "port": 24820,
                 "reply_port": 24821, "pair_id": "first", "pairing": 3, "platform": "macos", "id": None}
        second = {**first, "name": "Another computer", "address": "192.0.2.41", "pair_id": "second"}
        self.panel.service.machines = lambda: [first, second]
        self.panel.chosen = first
        self.panel._heard_key = None
        self.panel.refresh()
        rows = self.panel.heard_list.arrangedSubviews()
        self.assertEqual([row.accessibilityValue() for row in rows], [1, 0])
        image = bitmap(rows[0], 2)
        signal = theme.rgb(theme.T["signal"])
        target = signal
        accent_ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                         if sum(abs(a - b) for a, b in zip(colour(image, x, y), target)) < 0.4)
        self.assertGreater(accent_ink, 20, "the selected row border must render in the signal colour")

    def test_hidden_own_name_does_not_repeat_the_this_mac_heading(self):
        self.panel.controller.cfg.hide_addresses = True
        module = widgets.Module()
        heading = widgets.Label("This Mac", theme.TYPE["small"], 600)
        module.add(heading.view)
        name = widgets.Label(self.panel._own_name(), theme.TYPE["body"], 600)
        module.add(name.view)
        self.window.contentView().addSubview_(module.view)
        AppKit.NSLayoutConstraint.activateConstraints_([
            module.view.leadingAnchor().constraintEqualToAnchor_constant_(self.window.contentView().leadingAnchor(), 0),
            module.view.topAnchor().constraintEqualToAnchor_constant_(self.window.contentView().topAnchor(), 0),
            module.view.widthAnchor().constraintEqualToConstant_(400),
        ])
        self.window.contentView().layoutSubtreeIfNeeded()
        image = bitmap(module.view, 2)
        ink = sum(1 for y in range(image.pixelsHigh()) for x in range(image.pixelsWide())
                  if sum(colour(image, x, y)) < 1.2)
        self.assertEqual(name.text, "Name hidden")
        self.assertGreater(ink, 20, "the privacy-safe name state must render beneath the This Mac heading")

    def test_pairing_dialog_geometry_at_minimum_and_large_logical_sizes(self):
        scenes = []
        sheet = self.panel.sheet.view
        for width, height, step in ((640, 540, "address"), (1227, 1333, "code"), (640, 540, "nearby")):
            self.window.setFrame_display_(((100000, 100000), (width, height)), False)
            if step == "nearby":
                peer = {"id": "candidate", "name": "Fixture laptop with a deliberately long discovered name",
                        "address": "192.0.2.30", "pairing": 3, "platform": "windows"}
                self.panel.service.nearby_status = {"state": "confirm", "seconds_left": 50,
                                                    "peers": [peer], "peer": peer,
                                                    "sas": "0123456", "attempt": "fixture-attempt"}
                self.panel._nearby_key = None
                self.panel.refresh()
            else:
                self.panel.service.nearby_status = {"state": "inactive"}
                self.panel.select_step(step)
            if step == "code":
                self.panel.service.code = "482913"
                self.panel.service.qr_text = lambda _address: "beamer://pair?host=192.0.2.20&port=24821&code=482913"
                with mock.patch.object(machines_panel.mobile_onboarding, "unlocked", return_value=True):
                    self.panel.refresh()
            else:
                self.panel.refresh()
            self.window.contentView().layoutSubtreeIfNeeded()
            sheet.layoutSubtreeIfNeeded()
            body_width = self.panel.sheet.body.bounds().size.width
            grid_frame = self.panel.pair_grid.convertRect_toView_(self.panel.pair_grid.bounds(), self.panel.sheet.body)
            self.assertGreaterEqual(grid_frame.size.width, body_width - 1,
                                    f"pairing halves must fill the module at {width}x{height}")
            for half in (self.panel.code_host_view, self.panel.code_entry_view):
                half_frame = half.convertRect_toView_(half.bounds(), self.panel.pair_grid)
                self.assertGreaterEqual(half_frame.size.width, self.panel.pair_grid.bounds().size.width - 1,
                                        f"pairing half collapsed at {width}x{height}")
            if step == "nearby":
                nearby_frame = self.panel.nearby_view.convertRect_toView_(
                    self.panel.nearby_view.bounds(), self.panel.code_entry_view)
                self.assertGreaterEqual(nearby_frame.size.width, self.panel.code_entry_view.bounds().size.width - 1,
                                        f"nearby confirmation collapsed at {width}x{height}")
                self.assertEqual(self.panel.nearby_sas.text.replace(" ", ""), "0123456")
                actions = self.panel.nearby_buttons
                frames = [button.view.convertRect_toView_(button.view.bounds(), actions)
                          for button in (self.panel.nearby_confirm, self.panel.nearby_cancel)]
                self.assertTrue(all(AppKit.NSContainsRect(actions.bounds(), frame) for frame in frames))
                self.assertFalse(AppKit.NSIntersectsRect(*frames))
            bounds = sheet.bounds()
            texts = []
            stack = [sheet]
            while stack:
                view = stack.pop()
                stack.extend(view.subviews())
                if (not isinstance(view, AppKit.NSTextField) or view.isEditable()
                        or view.isHiddenOrHasHiddenAncestor()):
                    continue
                value = view.stringValue().strip()
                if not value:
                    continue
                frame = view.convertRect_toView_(view.bounds(), sheet)
                if frame.size.width <= 0 or frame.size.height <= 0:
                    continue
                texts.append({"id": f"label-{len(texts)}", "rect": [
                    round(frame.origin.x, 2), round(frame.origin.y, 2),
                    round(frame.size.width, 2), round(frame.size.height, 2)]})
            self.assertTrue(texts, f"No rendered read-only labels at {width}x{height}")
            if step == "code":
                self.assertFalse(self.panel.qr_view.isHiddenOrHasHiddenAncestor())
                qr = self.panel.qr_view.convertRect_toView_(self.panel.qr_view.bounds(), self.panel.qr_block)
                caption = self.panel.qr_caption.view.convertRect_toView_(
                    self.panel.qr_caption.view.bounds(), self.panel.qr_block)
                gap = qr.origin.y - caption.origin.y - caption.size.height
                self.assertGreaterEqual(gap, 0)
                self.assertLessEqual(gap, 16, f"QR caption must sit close to its code, got {gap} pt")
            scene = f"{step}-{width}x{height}"
            scenes.append({"id": scene, "containers": [{
                "id": "pairing-sheet", "rect": [0, 0, bounds.size.width, bounds.size.height],
                "minInset": 0, "texts": texts,
            }]})
        sha = source_sha(ROOT)
        (self.renders / "pairing-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "mac-appkit", "units": "pt"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n")

    def test_long_nearby_confirmation_actions_stack_when_the_row_is_narrow(self):
        actions = self.panel.nearby_buttons
        buttons = (self.panel.nearby_confirm, self.panel.nearby_cancel)
        for button in buttons:
            button.view.setHidden_(False)
            button.set_title("A long confirmation caption " * 3)
        self.panel._sync_nearby_action_sizes()
        actions._reflow(buttons[0].width.constant() + 4)
        self.assertEqual(actions.orientation(), AppKit.NSUserInterfaceLayoutOrientationVertical)

    def test_code_pairing_leads_the_machines_and_uses_primary_style(self):
        panel = self.panel
        panel.open = False
        panel.refresh()
        primary = bitmap(panel.pair_button.view, 2)
        for scale in (1, 2):
            save(bitmap(panel.machines_module.view, scale), self.renders / f"mac-machines-empty-{scale}x.png")
            save(bitmap(panel.sheet.view, scale), self.renders / f"mac-sheet-empty-{scale}x.png")
        order = list(panel.machines_module.body.arrangedSubviews())
        self.assertLess(order.index(panel.pair_button.view.superview()), order.index(panel.list))
        self.assertEqual(panel.pair_button.style, "primary")
        self.assertFalse(hasattr(panel, "nearby_button"))
        self.assertFalse(panel.phone_button.view.isHidden())
        self.assertFalse(panel.pair_button.view.isHidden())
        entry = {"token": "synthetic-test-token", "id": "test-pc", "name": "Studio PC", "platform": "windows",
                 "host": "192.0.2.30", "port": 24820, "send": True, "allow_drive": True, "linked": True}
        row = machines.row(entry, "Studio PC", live=True, kind="connected", status="", here=False,
                           driving=False, inbound=False, has_link=True)
        panel.rows = lambda: [row]
        panel.refresh()
        for scale in (1, 2):
            save(bitmap(panel.machines_module.view, scale), self.renders / f"mac-machines-filled-{scale}x.png")
        panel.open = True
        panel.refresh()
        self.assertEqual(panel.pair_button.style, "plain")
        cancel = bitmap(panel.pair_button.view, 2)
        changed = sum(1 for y in range(primary.pixelsHigh()) for x in range(primary.pixelsWide())
                      if sum(abs(a - b) for a, b in zip(colour(primary, x, y), colour(cancel, x, y))) > 0.15)
        self.assertGreater(changed, 30, "Cancel must render with secondary styling")

    def test_phone_button_visibility_tracks_the_feature_flag(self):
        self.assertFalse(self.panel.phone_button.view.isHidden())
        for phones in (False, True):
            for qr in (False, True):
                with self.subTest(phones=phones, qr=qr), \
                        mock.patch.object(feature_flags, "PHONE_FEATURES", phones), \
                        mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", qr):
                    self.panel._machines_module()
                    self.assertEqual(self.panel.phone_button.view.isHidden(), not (phones and qr))

    def test_typed_address_keeps_its_text_and_inset_when_enlarged(self):
        panel = self.panel
        panel.select_step("address")
        view, control = panel.find_boxes[0], panel.find_field
        normal = control.font()
        for dark in (False, True):
            self.window.setAppearance_(theme.appearance_named(dark))
            for scale in (1, 2):
                control.setFont_(AppKit.NSFontManager.sharedFontManager().convertFont_toSize_(
                    normal, normal.pointSize() * scale))
                for address in ("192.0.2.3", "studio-mac.local"):
                    with self.subTest(dark=dark, scale=scale, address=address):
                        control.setStringValue_(address)
                        self.window.contentView().layoutSubtreeIfNeeded()
                        self.assertEqual(panel._address_text(), address)
                        content = control.convertRect_toView_(control.bounds(), view)
                        # The field's frame overhangs its alignment rect (the drawn text) by 2 pt a side.
                        seen = control.convertRect_toView_(control.alignmentRectForFrame_(control.bounds()), view)
                        self.assertGreaterEqual(seen.origin.x, 7)
                        self.assertGreaterEqual(view.bounds().size.width - AppKit.NSMaxX(seen), 7)
                        self.assertGreaterEqual(content.size.width + 1,
                                                control.attributedStringValue().size().width)
                        self.assertGreaterEqual(content.size.height + 1,
                                                control.attributedStringValue().size().height)

    def test_machine_addresses_use_the_reading_face_without_mono_dot_spacing(self):
        panel = self.panel
        panel.service.code = "482913"
        panel.refresh()
        address_font = panel.code_address.view.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSFontAttributeName, 0, None)[0]
        entry = {"token": "synthetic-test-token", "id": "test-pc", "name": "Studio PC",
                 "platform": "windows", "host": "192.0.2.30", "port": 24820,
                 "send": True, "allow_drive": True, "linked": True}
        row = machines.row(entry, "Studio PC", live=True, kind="connected", status="", here=False,
                           driving=False, inbound=False, has_link=True)
        rendered = panel._row_view(row)
        panel._refresh_response_metrics()
        stack = [rendered]
        seen, addresses = [], []
        while stack:
            view = stack.pop()
            if view in seen:
                continue
            seen.append(view)
            if isinstance(view, AppKit.NSTextField) and "192.0.2.30" in view.stringValue():
                addresses.append(view)
            stack.extend(view.subviews())
            if hasattr(view, "arrangedSubviews"):
                stack.extend(view.arrangedSubviews())
        self.assertEqual(len(addresses), 1)
        machine_address = addresses[0]
        self.assertTrue(machine_address.stringValue().startswith(" · ".join((row.platform, row.address))))
        machine_font = machine_address.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSFontAttributeName, 0, None)[0]
        heard = {"address": "192.0.2.30", "name": "Studio PC", "platform": "windows",
                 "pairing": machines_panel.pairing.PAIRING_V3, "pair_id": None}
        panel._heard_row(0, heard, picked=False, shared_name=True)
        heard_row = panel.heard_list.arrangedSubviews()[-1]
        heard_detail = heard_row.subviews()[0].arrangedSubviews()[-1]
        heard_font = heard_detail.attributedStringValue().attribute_atIndex_effectiveRange_(
            AppKit.NSFontAttributeName, 0, None)[0]
        expected = theme.font(theme.TYPE["small"]).fontName()
        self.assertEqual(address_font.fontName(), expected)
        self.assertEqual(machine_font.fontName(), expected)
        self.assertEqual(heard_font.fontName(), expected)

    def test_shown_boxes_are_read_only_and_empty_boxes_draw_no_ink(self):
        self.panel.select_step("code")
        boxes = self.panel.code_boxes
        for scale in (1, 2):
            self.assertEqual(offsets(bitmap(boxes.view, scale), boxes, scale), [None] * 6)
        shown = getattr(self.panel, "shown_code_boxes", None)
        self.assertIsNotNone(shown)
        self.panel.service.code = "482913"
        self.panel.service.qr_text = lambda _address: "beamer://pair?host=192.0.2.20&port=24821&code=482913&k=" + "A" * 22
        self.panel.refresh()
        self.assertEqual(shown.value, "482913")
        self.assertTrue(all(not field.isEditable() for field in shown.fields))
        for scale in (1, 2):
            save(bitmap(self.panel.sheet.view, scale), self.renders / f"mac-sheet-shown-{scale}x.png")

    @mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", False)
    def test_pairing_dialog_hides_the_qr_and_caption(self):
        self.panel.service.code = "482913"
        self.panel.service.qr_text = lambda _address: "synthetic pairing payload"
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        caption = bitmap(self.panel.qr_caption.view, 2)
        empty = widgets.note("")
        empty.view.setFrameSize_(self.panel.qr_caption.view.frame().size)
        blank = bitmap(empty.view, 2)
        ink = lambda rep: sum(1 for y in range(rep.pixelsHigh()) for x in range(rep.pixelsWide())
                              if sum(colour(rep, x, y)) < 1.2)
        self.assertEqual(ink(caption), ink(blank), "QR caption text remains in the rendered view")
        for scale in (1, 2):
            save(bitmap(self.panel.sheet.view, scale), self.renders / f"mac-pairing-dialog-{scale}x.png")

    def test_hidden_addresses_do_not_repeat_the_hidden_state_below_the_code(self):
        self.panel.controller.cfg.hide_addresses = True
        self.panel.service.code = "482913"
        self.panel.service.qr_text = lambda _address: "synthetic pairing payload"
        self.panel.refresh()
        self.window.contentView().layoutSubtreeIfNeeded()
        image = bitmap(self.panel.sheet.view, 2)
        caption = bitmap(self.panel.qr_caption.view, 2)
        empty = widgets.note("")
        empty.view.setFrameSize_(self.panel.qr_caption.view.frame().size)
        blank = bitmap(empty.view, 2)
        ink = lambda rep: sum(1 for y in range(rep.pixelsHigh()) for x in range(rep.pixelsWide())
                              if sum(colour(rep, x, y)) < 1.2)
        self.assertEqual(ink(caption), ink(blank), "hidden address state repeats under the code")
        self.assertTrue(self.panel.code_address.text.startswith("Addresses hidden"))
        self.assertGreater(image.pixelsWide(), 0)

    def test_selected_digits_use_the_same_centred_ink_and_restore_shared_editor_style(self):
        self.panel.select_step("address")
        boxes = self.panel.code_boxes
        report, failures = [], []
        for scale in (1, 2):
            strips = []
            for digit in "0123456789":
                self.window.makeFirstResponder_(None)
                boxes.clear()
                boxes.focus(self.window)
                boxes.fields[0].selectText_(None)
                self.window.firstResponder().insertText_(digit * 6)
                for index, field in enumerate(boxes.fields):
                    self.window.makeFirstResponder_(field)
                    editor = field.currentEditor()
                    editor.setSelectedRange_((0, 1))
                    rep = bitmap(boxes.view, scale)
                    strips.append(rep)
                    row = offsets(rep, boxes, scale)[index]
                    report.append({"scale": scale, "digit": digit, "slot": index, "selected": row})
                    if row is None or abs(row["dx"]) > 1 or abs(row["dy"]) > 1:
                        failures.append((scale, digit, index, row))
            atlas(strips, self.renders / f"mac-digits-selected-{scale}x.png", columns=6)
        (self.renders / "mac-selected-measurements.json").write_text(json.dumps(report, indent=2))
        self.assertEqual(failures, [], f"selected ink offsets: {failures[:6]}")
        self.window.makeFirstResponder_(self.panel.find_field)
        self.assertNotEqual(self.panel.find_field.currentEditor().selectedTextAttributes()[AppKit.NSForegroundColorAttributeName],
                            AppKit.NSColor.clearColor())

    def test_leaving_an_empty_box_restores_the_shared_editor_without_typing(self):
        self.panel.select_step("address")
        for field in self.panel.code_boxes.fields:
            self.window.makeFirstResponder_(field)
            self.assertIsNotNone(field.currentEditor())
            self.window.makeFirstResponder_(self.panel.find_field)
            attributes = self.panel.find_field.currentEditor().selectedTextAttributes()
            self.assertNotEqual(attributes[AppKit.NSForegroundColorAttributeName], AppKit.NSColor.clearColor())
            self.assertIsNone(field.pair_editor)


if __name__ == "__main__":
    unittest.main()
