"""Design library integration, using synthetic settings offscreen."""
import os
import re
import sys
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRectF, Qt, QSignalBlocker
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QSlider
import kvm_bridge_win
import app_config
import highlight_style
import theme
import tokens
from core import i18n
from core import effect_gallery
from effect_library import filter_family_groups
from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings


def luminance(colour):
    channels = [channel / 255 for channel in colour.getRgb()[:3]]
    linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in channels]
    return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))


class DesignLibraryTest(unittest.TestCase):
    def test_keyboard_mouse_sidebar_caption_stays_on_one_line_at_large_width(self):
        sidebar = self.window.sidebar
        sidebar.set_window_width(1840)
        button = sidebar._buttons["features"]
        self.assertLessEqual(button.heightForWidth(160), 32)

    def test_shared_design_section_names_only_the_controls_it_contains(self):
        section = self.window._page_ledgers["design"].sharing
        self.assertEqual(section.title.text(), i18n.tr("Shared design"))

    def test_family_cards_show_their_effect_on_edge_and_notch(self):
        from effect_previews import LibraryPreview

        cards = {}
        for name, (_card, _star, picture) in self.choice._family_cards.items():
            # Compare full-size raster samples. Separate geometry tests cover the compact mounts.
            sample = LibraryPreview(picture.effect_id, picture.palette, specimen=True)
            sample.setFixedSize(160, 90)
            self.addCleanup(sample.deleteLater)
            cards[name] = sample
        self.assertGreater(len(cards), 10)
        for place in ("edge", "notch"):
            frames = {}
            for name, preview in cards.items():
                with self.subTest(place=place, style=name):
                    preview.playing_since = None
                    preview.set_place(place)
                    image = preview.grab().toImage()
                    self.assertFalse(image.isNull())
                    pixels = [image.pixelColor(x, y).getRgb()[:3]
                              for y in range(image.height()) for x in range(image.width())]
                    green = sum(g > max(r, b) + 55 for r, g, b in pixels)
                    self.assertLess(green, len(pixels) * .25)
                    self.assertGreater(sum(max(pixel) - min(pixel) > 35 for pixel in pixels), 5)
                    import effect_previews
                    preview._image = None
                    with mock.patch.object(effect_previews, "replay", side_effect=lambda *_args: None):
                        baseline = preview.grab().toImage()
                    preview._image = None
                    baseline_pixels = [baseline.pixelColor(x, y).getRgb()[:3]
                                       for y in range(image.height()) for x in range(image.width())]
                    changed = [pixel for pixel, empty in zip(pixels, baseline_pixels)
                               if sum(abs(a - b) for a, b in zip(pixel, empty)) > 24]
                    with self.subTest(metric="rendered effect pixels", place=place, style=name):
                        self.assertGreater(len(changed) / max(1, len(pixels)), .001)
                        self.assertGreater(len(set(changed)), 10)
                    frames[name] = (image.size().toTuple(), tuple(pixels))
            if place == "edge":
                self.assertEqual(len(set(frames.values())), len(cards))
            else:
                self.assertNotEqual(frames["Glow"], frames["Beam"])

    def test_selected_preview_renders_effect_pixels_on_edge_and_notch(self):
        import effect_previews

        preview = self.window.effect_preview
        self.window.resize(1227, 1333)
        self.settle()
        for place in ("edge", "notch"):
            preview.set_place(place)
            preview.set_effect("dissolve", "glow", False)
            preview._image = None
            image = preview.grab().toImage()
            pixels = [image.pixelColor(x, y).getRgb()[:3]
                      for y in range(image.height()) for x in range(image.width())]
            preview._image = None
            with mock.patch.object(effect_previews, "replay", side_effect=lambda *_args: None):
                baseline = preview.grab().toImage()
            baseline_pixels = [baseline.pixelColor(x, y).getRgb()[:3]
                               for y in range(image.height()) for x in range(image.width())]
            changed = [pixel for pixel, empty in zip(pixels, baseline_pixels)
                       if sum(abs(a - b) for a, b in zip(pixel, empty)) > 24]
            with self.subTest(place=place):
                self.assertGreater(len(changed) / max(1, len(pixels)), .001)
                self.assertGreater(len(set(changed)), 10)

    def test_dissolve_click_saves_the_crossing_choice_and_updates_its_preview(self):
        self.window._open_design_picker()
        self.settle()
        QTest.mouseClick(self.choice.category_buttons["All"], Qt.MouseButton.LeftButton)
        QTest.keyClicks(self.choice.search, "Dissolve")
        self.settle()
        button = self.choice._family_buttons["Dissolve"]
        self.assertTrue(button.isVisible())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertEqual(self.window._config.glow_style, "dissolve")
        self.assertEqual(self.choice.value, "dissolve")
        self.assertEqual(self.window.effect_preview.effect_id, "dissolve")
        self.assertEqual(app_config.load_settings(self.window.config_path)["glow_style"], "dissolve")
        self.assertGreaterEqual(len(app_config.load_settings(self.window.config_path)["peers"]), 2)
        if kvm_bridge_win.platform_parts.WAYLAND and not os.environ.get("DISPLAY"):
            self.window.glow_toggle.setChecked(True)
            with mock.patch.object(self.window, "_effect_overlay") as overlay:
                self.window._on_pressure("right", 1, True)
            overlay.assert_not_called()
            return
        from core.cursor_dissolve import Lifetime, Snapshot
        import effect_overlay

        reasons = set()
        capture = mock.Mock(return_value=Snapshot(2, 2, bytes((255, 255, 255, 255)) * 4))
        cursor = Lifetime(capture, reasons.add, reasons.discard)
        self.window.glow_toggle.setChecked(True)
        with mock.patch.object(effect_overlay.EffectOverlay, "_cursor_lifetime", return_value=cursor), \
                mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False):
            overlay = self.window._effect_overlay()
            overlay._cursor = cursor
            try:
                self.window._on_pressure("right", .8, False)
                self.assertFalse(reasons)
                self.window._on_pressure("right", 1, True)
                self.assertEqual(reasons, {"dissolve"})
                self.app.processEvents()
                self.assertFalse(overlay.failed)
                self.assertTrue(overlay._pens)
                self.assertIs(overlay.player.cursor_snapshot, capture.return_value)
            finally:
                overlay.stop()
            self.assertFalse(reasons)

    def test_picking_the_current_style_ends_shuffle_and_saves_a_fixed_design(self):
        choice = self.window.glow_style_choice
        choice._choose_shuffle("all")
        self.assertTrue(self.window._config.surprise_style)
        style = choice.value
        choice._select_card_effect(style)
        saved = app_config.load_settings(self.window.config_path)
        self.assertEqual(saved["glow_style"], style)
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(saved[key], key)
        self.assertFalse(self.window.shuffle_styles_toggle.isChecked())

    def test_catalogue_pick_ends_favourites_shuffle_and_survives_refresh(self):
        choice = self.window.glow_style_choice
        choice._toggle_favourite("Selvedge", True)
        choice._choose_shuffle("favourites")
        self.assertTrue(self.window._config.surprise_style)
        self.assertEqual(self.window._config.surprise_style_pool, "selected")
        choice._category = "All"
        choice._apply_family_filter()
        choice._items["beam"].parent().setExpanded(True)
        choice.list.itemClicked.emit(choice._items["beam"], 0)
        saved = app_config.load_settings(self.window.config_path)
        self.assertEqual(saved["glow_style"], "beam")
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(saved[key], key)
        self.assertEqual(saved["surprise_style_pool"], "all")
        self.window._reflect_config(self.window._config)
        self.window._apply_look()
        self.assertFalse(app_config.load_settings(self.window.config_path)["surprise_style"])

    def test_reflection_audition_and_a_locked_picker_preserve_explicit_shuffle(self):
        choice = self.window.glow_style_choice
        choice._choose_shuffle("all")
        self.window._reflect_config(self.window._config)
        self.window._audition_effect("beam")
        self.window._audition_effect(None)
        choice.set_enabled(False)
        choice._select_card_effect("beam")
        self.assertTrue(self.window.shuffle_styles_toggle.isChecked())
        self.assertTrue(app_config.load_settings(self.window.config_path)["surprise_style"])

    def test_shuffle_favourites_saves_the_playlist_and_preserves_it_on_other_edits(self):
        choice = self.window.glow_style_choice
        self.assertNotIn("__shuffle__", self.window.switch_style_choice.featured_buttons)
        choice._favourites = {"Two portals", "Selvedge"}
        choice._apply_family_filter()
        choice._choose_shuffle("favourites")
        self.assertTrue(self.window._config.surprise_style)
        self.assertTrue(self.window._config.edge_glow)
        self.assertEqual(self.window._config.surprise_style_pool, "selected")
        self.assertEqual(self.window._config.surprise_styles, ["two_portals", "thread", "weave", "jacquard"])

        self.window._apply_look()
        self.assertEqual(self.window._config.surprise_style_pool, "selected")
        self.assertEqual(self.window._config.surprise_styles, ["two_portals", "thread", "weave", "jacquard"])
        saved = app_config.load_settings(self.window.config_path)
        self.assertEqual(saved["surprise_style_pool"], "selected")
        self.assertEqual(saved["surprise_styles"], ["two_portals", "thread", "weave", "jacquard"])

    def test_favourite_shuffle_reaches_shortcut_arrivals(self):
        choice = self.window.glow_style_choice
        choice._favourites = {"Two portals", "Selvedge"}
        choice._choose_shuffle("favourites")
        overlay = mock.Mock()
        with mock.patch.object(self.window, "_switch_overlay", return_value=overlay):
            self.window._on_arrival("switch", "", 0, 0)
        if kvm_bridge_win.platform_parts.WAYLAND and not os.environ.get("DISPLAY"):
            # Wayland without XWayland draws no arrivals (_on_arrival returns first).
            overlay.switched.assert_not_called()
            return
        selected = overlay.switched.call_args.args[-1]
        self.assertIn(selected, {"two_portals", "thread", "weave", "jacquard"})

        overlay.switched.reset_mock()
        self.window._config.surprise_style = False
        self.window._config.shortcut_arrival_style = "ring"
        with mock.patch.object(self.window, "_switch_overlay", return_value=overlay):
            self.window._on_arrival("switch", "", 0, 0)
        self.assertEqual(overlay.switched.call_args.args[-1], "ring")

    def test_shuffle_styles_removes_a_legacy_style_pool_limit(self):
        self.window._config.surprise_style_pool = "selected"
        self.window._config.surprise_styles = ["beam"]
        self.window.shuffle_styles_toggle.setChecked(True)
        self.assertEqual(self.window._config.surprise_style_pool, "all")

    def test_family_filters_match_category_and_search(self):
        groups = (("Instrument", (("rule", "Rule", "Quiet"), ("gauge", "Gauge", "Medium"))),
                  ("Membrane", (("skin", "Skin", "Quiet"), ("film", "Film", "Medium"))),
                  ("Rocket", (("rocket", "Rocket", "Quiet"),)))
        self.assertEqual([name for name, _entries in filter_family_groups(groups, "Physical & Craft")],
                         ["Membrane"])
        self.assertEqual([name for name, _entries in filter_family_groups(groups, "Light & Optics")],
                         ["Instrument"])
        self.assertEqual([name for name, _entries in filter_family_groups(groups, "All", "gauge")],
                         ["Instrument"])
        self.assertEqual([name for name, _entries in filter_family_groups(groups, "Favourites", favourites={"Rocket"})],
                         ["Rocket"])

    def test_design_page_has_the_requested_ledger_rows(self):
        records = self.window._page_ledgers["design"]._records
        self.assertEqual([capability.title for _item, capability in records], [
            "Animation styles", "Playback and placement", "Colours", "Shuffle crossing animations",
            "On-screen animation", "Shortcut & menu arrival", "Match design with",
            "Saved designs", "Window appearance", "Animation frame rate",
        ])
        saved = next(capability for _item, capability in records if capability.key == "saved-designs")
        self.window._page_ledgers["design"].select("saved-designs")
        self.settle()
        self.assertTrue(saved.controls.isVisible())
        self.assertEqual(saved.controls.title.text(), "Design library")
        button = self.window.saved_designs_button
        self.assertTrue(saved.controls.isAncestorOf(button))
        self.assertTrue(button.isVisible())
        self.assertIn("Saved designs", button.text())

    def setUp(self):
        self.language = os.environ.get("BEAMER_LANGUAGE")
        fixture_language = getattr(self, "fixture_language", "en")
        os.environ["BEAMER_LANGUAGE"] = fixture_language
        i18n.install(fixture_language)
        region = mock.patch("core.locale.is_us_region", return_value=False)
        region.start()
        self.addCleanup(region.stop)
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        self.folder = tempfile.TemporaryDirectory()
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._select_page("design")
        self.window.show()
        self.window._open_design_picker()
        self.window._page_ledgers["design"].select("colour-palette")
        self.choice = self.window.glow_style_choice
        self.settle()
        if self.app.platformName() == "offscreen":
            # Windows offscreen can retain a hidden construction widget as its active owner.
            # Update Qt's internal owner without requesting native keyboard focus.
            QApplication.setActiveWindow(self.window)
            self.settle()

    def tearDown(self):
        self.window.design_picker.hide()
        self.window.quit()
        runtime = self.window.beam_endpoint.runtime if self.window.beam_endpoint is not None else None
        if runtime is not None:
            runtime.journal.close()
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.folder.cleanup()
        if self.language is None:
            os.environ.pop("BEAMER_LANGUAGE", None)
        else:
            os.environ["BEAMER_LANGUAGE"] = self.language
        i18n.install(self.language or "en")

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_saved_choice_uses_one_marker_separate_from_audition(self):
        self.choice.set_value("glow")
        self.choice.list.setCurrentItem(self.choice._items["beam"])
        self.assertEqual(self.choice.value, "glow")
        self.assertEqual(self.choice._items["glow"].checkState(0), Qt.CheckState.Checked)
        self.assertIsNone(self.choice._items["beam"].data(0, Qt.ItemDataRole.CheckStateRole))

    def test_hint_has_plain_secondary_text_and_accessible_contrast(self):
        hint = self.window.style_preview_hint
        self.assertEqual(hint.text(), "Hover to preview")
        foreground = hint.palette().color(QPalette.ColorRole.WindowText)
        self.assertEqual(foreground.name(), QColor(theme.colour("ink_2")).name())
        values = sorted((luminance(foreground), luminance(QColor(theme.colour("panel")))))
        self.assertGreaterEqual((values[1] + .05) / (values[0] + .05), 4.5)

    def test_synced_custom_gradient_populates_editor_and_selects_custom_swatch(self):
        value = "custom:135:#ff0000,#00ff00,#0000ff"
        self.window._config.glow_colour = value
        with mock.patch.object(self.window, "_persist") as persist:
            self.window._reflect_config(self.window._config)
        persist.assert_not_called()
        self.assertEqual(self.window._selected_glow_colour(), value)
        self.assertEqual(self.window.glow_colour_choice.value, value)
        self.assertEqual(self.window.custom_colour_mode.value, "gradient")
        self.assertEqual(self.window.custom_colour_count.value(), 3)
        self.assertEqual([entry.text() for entry in self.window.custom_colour_stops[:3]],
                         ["#ff0000", "#00ff00", "#0000ff"])
        self.assertEqual(self.window.custom_colour_angle.value(), 135)
        self.assertTrue(self.window.custom_colour_angle_row.isVisible())
        self.assertEqual(self.window.glow_colour_choice.mode.value, "custom")
        self.window.design_moment_choice._buttons["switch"].click()
        self.window._apply_look()
        self.assertEqual(self.window._config.glow_colour, value)
        self.window._reflect_config(self.window._config)
        self.assertEqual(self.window._selected_glow_colour(), value)

    def test_custom_colour_apply_rejects_a_missing_stop_inline(self):
        self.window._open_custom_colour()
        self.window.custom_colour_mode.set_value("gradient")
        self.window._custom_colour_mode_changed("gradient")
        self.window.custom_colour_count.setValue(2)
        self.window.custom_colour_stops[0].setText("#336699")
        self.window.custom_colour_stops[1].clear()
        self.window._apply_custom_colour()
        self.assertTrue(self.window.custom_colour_error.isVisible())
        self.assertEqual(self.window.custom_colour_stops[1].accessibleName(), "Stop 2 hex colour")

    def test_custom_colour_preview_is_a_full_width_band(self):
        self.window._open_custom_colour()
        self.settle()
        preview = self.window.custom_colour_preview
        editor = self.window.custom_colour_editor
        self.assertGreaterEqual(preview.height(), 64)
        self.assertLessEqual(preview.height(), 80)
        self.assertGreaterEqual(preview.width(), editor.width() - 2)
        self.assertTrue(preview.accessibleName())
        self.window._reflect_custom_colour("custom:90:#ff0000,#0000ff")
        self.assertIn("90", preview.accessibleDescription())
        image = preview.grab().toImage()
        top = image.pixelColor(image.width() // 2, 6)
        bottom = image.pixelColor(image.width() // 2, image.height() - 6)
        self.assertGreater(top.red(), top.blue())
        self.assertGreater(bottom.blue(), bottom.red())

    def _fake_dialog(self, shown, result):
        from PySide6.QtWidgets import QDialog
        test = self

        class FakeDialog:
            ColorDialogOption = __import__("PySide6.QtWidgets", fromlist=["QColorDialog"]).QColorDialog.ColorDialogOption

            def __init__(self, initial, parent):
                test.opened.append(initial.name())
                self.currentColorChanged = mock.Mock()
                self.listeners = []
                self.currentColorChanged.connect.side_effect = self.listeners.append

            def setWindowTitle(self, title):
                test.titles.append(title)

            def setOption(self, *_args):
                pass

            def exec(self):
                for colour in shown:
                    for listener in self.listeners:
                        listener(QColor(colour))
                    test.during.append((test.window.custom_colour_stops[1].text(),
                                        test.window.custom_colour_preview.stops[:],
                                        test.window._config.glow_colour))
                return QDialog.DialogCode.Accepted if result else QDialog.DialogCode.Rejected

            def selectedColor(self):
                return QColor(result or "#000000")

            def deleteLater(self):
                pass
        return FakeDialog

    def test_stop_swatch_opens_the_colour_picker_and_keeps_hex_in_sync(self):
        import colour_choice
        self.opened, self.titles, self.during = [], [], []
        self.window._open_custom_colour()
        self.window.custom_colour_mode._buttons["gradient"].click()
        self.window.custom_colour_count.setValue(2)
        self.window.custom_colour_stops[0].setText("#112233")
        self.window.custom_colour_stops[1].setText("#445566")
        self.window._commit_custom_colour()
        saved = self.window._config.glow_colour
        self.assertEqual(saved, "custom:0:#112233,#445566")
        swatch = self.window.custom_colour_samples[1]
        self.assertEqual(swatch.accessibleName(), "Pick colour for stop 2")
        self.assertTrue(swatch.focusPolicy() & Qt.FocusPolicy.TabFocus)
        with mock.patch.object(colour_choice, "QColorDialog", self._fake_dialog(["#ff0000", "#00ff00"], "#00ff00")):
            swatch.click()
        self.assertEqual(self.opened, ["#445566"])
        self.assertEqual(self.titles, ["Pick a colour for stop 2"])
        # The hex field and the preview follow the picker; nothing saves until OK.
        self.assertEqual(self.during, [("#ff0000", ["#112233", "#ff0000"], saved),
                                       ("#00ff00", ["#112233", "#00ff00"], saved)])
        self.assertEqual(self.window.custom_colour_stops[1].text(), "#00ff00")
        self.assertEqual(swatch.colour, "#00ff00")
        self.assertEqual(self.window._config.glow_colour, "custom:0:#112233,#00ff00")
        # Typing a hex value moves the swatch, and the picker opens on it.
        self.window.custom_colour_stops[1].setText("0, 0, 255")
        self.assertEqual(swatch.colour, "#0000ff")
        self.opened.clear()
        with mock.patch.object(colour_choice, "QColorDialog", self._fake_dialog(["#abcdef"], None)):
            QTest.keyClick(swatch, Qt.Key.Key_Space)
        self.assertEqual(self.opened, ["#0000ff"])
        # Cancel puts the stop back as it was.
        self.assertEqual(self.window.custom_colour_stops[1].text(), "0, 0, 255")
        self.assertEqual(swatch.colour, "#0000ff")

    def test_followed_design_locks_swatches_dial_and_undo(self):
        import colour_choice
        self.window._open_custom_colour()
        self.window.custom_colour_stops[0].setText("#336699")
        self.window._commit_custom_colour()
        self.assertTrue(self.window.custom_colour_revert.isEnabled())
        self.window._lock_followed_design(("peer", "design"), "Studio Mac")
        self.assertFalse(self.window.custom_colour_editor.isEnabled())
        self.assertFalse(self.window.custom_colour_samples[0].isEnabled())
        self.assertFalse(self.window.custom_colour_dial.isEnabled())
        before = self.window._config.glow_colour
        with mock.patch.object(colour_choice, "QColorDialog") as dialog:
            self.window._pick_custom_colour(0)
            dialog.assert_not_called()
        self.window._reflect_custom_colour("custom:0:#abcdef")
        self.assertFalse(self.window._custom_colour_timer.isActive())
        self.window._revert_custom_colour()
        self.assertEqual(self.window._config.glow_colour, before)

    def test_angle_dial_points_the_gradient(self):
        self.window._open_custom_colour()
        self.window.custom_colour_mode._buttons["gradient"].click()
        dial = self.window.custom_colour_dial
        self.assertEqual(dial.focusPolicy(), Qt.FocusPolicy.NoFocus)
        middle_x, middle_y = dial.width() // 2, dial.height() // 2
        QTest.mouseClick(dial, Qt.MouseButton.LeftButton, pos=QPoint(middle_x, dial.height() - 2))
        self.assertEqual(self.window.custom_colour_angle.value(), 90)
        QTest.mouseClick(dial, Qt.MouseButton.LeftButton, pos=QPoint(dial.width() - 2, middle_y))
        self.assertEqual(self.window.custom_colour_angle.value(), 0)
        self.assertTrue(self.window._custom_colour_timer.isActive())

    def test_custom_swatch_opens_editor_without_changing_saved_colour(self):
        self.assertFalse(self.window.custom_colour_editor.isVisible())
        choice = self.window.glow_colour_choice
        before = self.window._selected_glow_colour()
        with mock.patch.object(self.window, "_persist") as persist:
            choice.mode._buttons["custom"].click()
            persist.assert_not_called()
        self.assertEqual(self.window._selected_glow_colour(), before)
        self.assertTrue(self.window.custom_colour_editor.isVisible())
        self.assertTrue(choice.view.isVisible())
        choice.mode._buttons["packs"].click()
        choice._swatches["signal"].click()
        self.assertFalse(self.window.custom_colour_editor.isVisible())
        self.assertTrue(choice.view.isVisible())

    def test_legacy_mono_has_a_selected_swatch_without_renaming_the_saved_value(self):
        choice = self.window.glow_colour_choice
        choice.set_value("mono")
        self.assertEqual(choice.value, "mono")
        self.assertTrue(choice._swatches["mono"].isChecked())

    def test_swatch_click_and_arrow_keys_apply_replay_and_wrap(self):
        choice = self.window.glow_colour_choice
        with mock.patch.object(self.window, "_replay_effect_preview") as replay:
            choice._swatches[choice.values[-1]].click()
            self.assertEqual(self.window._config.glow_colour, choice.values[-1])
            last = choice._swatches[choice.values[-1]]
            last.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(self.window._config.glow_colour, choice.values[0])
            first = choice._swatches[choice.values[0]]
            first.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(self.window._config.glow_colour, choice.values[-1])
            self.assertEqual(replay.call_count, 3)
            self.assertTrue(last.hasFocus())
        saved = app_config.load_settings(self.window.config_path)
        self.assertEqual(saved["glow_colour"], choice.values[-1])

    def test_swatches_have_names_and_packs_stay_flat(self):
        choice = self.window.glow_colour_choice
        self.assertEqual(len(choice._swatches), 100)
        for swatch in choice._swatches.values():
            self.assertEqual(swatch.toolTip(), swatch.accessibleName())
            self.assertTrue(swatch.accessibleName())
        choice.view.setFixedWidth(260)
        self.settle()
        self.assertLessEqual(choice._columns, 3)
        self.assertEqual(sum(not swatch.isHidden() for swatch in choice._swatches.values()), 10)

    def test_custom_swatch_stays_visible_at_narrow_width(self):
        choice = self.window.glow_colour_choice
        choice.view.setFixedWidth(260)
        self.settle()
        custom = choice.mode._buttons["custom"]
        left = custom.mapTo(choice.view, QPoint()).x()
        self.assertGreaterEqual(left, 0)
        self.assertLessEqual(left + custom.width(), choice.view.width())
        self.assertIsNot(custom.parentWidget(), choice.canvas)
        custom.click()
        self.assertTrue(self.window.custom_colour_editor.isVisible())

    def test_resize_reveals_selected_named_swatch_and_preserves_focus(self):
        choice = self.window.glow_colour_choice
        choice.view.setFixedWidth(900)
        choice.set_value(choice.values[-2])
        selected = choice._swatches[choice.value]
        selected.setFocus()
        self.settle()
        choice.view.setFixedWidth(260)
        self.settle()
        left = selected.mapTo(choice.view, QPoint()).x()
        self.assertGreaterEqual(left, 0)
        self.assertLessEqual(left + selected.width(), choice.view.width())
        self.assertTrue(selected.hasFocus())
        self.assertTrue(selected.isChecked())

    def test_custom_swatch_stays_keyboard_reachable_after_selecting_named_colour(self):
        choice = self.window.glow_colour_choice
        choice.set_value("sunset")
        self.assertTrue(choice.mode._buttons["custom"].focusPolicy() & Qt.FocusPolicy.TabFocus)
        self.assertEqual(choice._swatches["sunset"].focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(choice._swatches["signal"].focusPolicy(), Qt.FocusPolicy.ClickFocus)

    def test_disabled_colour_strip_rejects_direct_selection_and_custom_open(self):
        choice = self.window.glow_colour_choice
        before = choice.value
        choice.set_enabled(False)
        with mock.patch.object(self.window, "_replay_effect_preview") as replay:
            choice.choose("sunset" if before != "sunset" else "signal")
            choice.choose("custom")
            choice.cycle(1)
            replay.assert_not_called()
        self.assertEqual(choice.value, before)
        self.assertFalse(self.window.custom_colour_editor.isVisible())

    def test_solid_and_gradient_stops_keep_their_labels_samples_and_hex_fields_together(self):
        self.window._open_custom_colour()
        self.window._custom_colour_mode_changed("solid")
        self.assertEqual(self.window.custom_colour_stop_labels[0].text(), "Colour")
        self.assertEqual(self.window.custom_colour_stops[0].accessibleName(), "Hex colour")
        self.window._custom_colour_mode_changed("gradient")
        self.assertEqual(self.window.custom_colour_stop_labels[0].text(), "Stop 1")
        for entry, caption, sample in zip(self.window.custom_colour_stops,
                                         self.window.custom_colour_stop_labels,
                                         self.window.custom_colour_samples):
            self.assertIs(entry.parentWidget(), caption.parentWidget())
            self.assertIs(entry.parentWidget(), sample.parentWidget())
            self.assertEqual(sample.text(), "")

    def test_custom_gradient_angle_survives_the_qt_preview_adapter(self):
        from core import custom_colours
        from effect_previews import EffectStill
        palette = custom_colours.palette(custom_colours.make(["#336699", "#ffcc00"], angle=90))
        still = EffectStill("glow", palette)
        self.assertEqual(still.palette.angle, 90)
        still.set_palette(custom_colours.palette(custom_colours.make(["#336699", "#ffcc00"], angle=180)))
        self.assertEqual(still.palette.angle, 180)

    def test_library_uses_one_preview_and_audition_does_not_save(self):
        from effect_previews import LibraryPreview
        preview = self.window.effect_preview
        stage = self.window.design_preview_stage
        self.assertEqual([picture for picture in stage.findChildren(LibraryPreview) if not picture.specimen], [preview])
        self.assertTrue(all(picture.specimen for picture in self.choice.view.findChildren(LibraryPreview)))
        saved = self.window._config.glow_style
        with mock.patch.object(self.window, "_persist") as persist:
            self.window._audition_effect("beam")
            self.assertEqual(preview.effect_id, "beam")
            self.assertEqual(self.window._config.glow_style, saved)
            persist.assert_not_called()
            self.window._audition_effect(None)
            self.assertEqual(preview.effect_id, saved)

    def test_reflected_peer_design_clears_old_audition_without_saving(self):
        from dataclasses import replace
        self.window._audition_effect("beam")
        incoming = replace(self.window._config, glow_style="aperture", shortcut_arrival_style="ring")
        with mock.patch.object(self.window, "_persist") as persist:
            self.window._reflect_config(incoming)
        self.assertIsNone(self.window._auditioned_effect)
        self.assertEqual(self.window.effect_preview.effect_id, "aperture")
        self.assertEqual(self.choice.value, "aperture")
        self.assertEqual(self.window.switch_style_choice.value, "ring")
        persist.assert_not_called()

    def test_animation_off_keeps_library_available_and_landing_value(self):
        self.window._open_design_picker()
        self.window.landing_toggle.setChecked(True)
        self.window.glow_toggle.setChecked(False)
        self.settle()
        self.assertTrue(self.choice.view.isVisible())
        self.assertFalse(self.window.landing_toggle.isEnabled())
        self.assertTrue(self.window.landing_toggle.isChecked())
        menu = self.window.effect_method_choice.view
        self.assertEqual({menu.itemData(index) for index in range(menu.count())}, {"edge", "corner", "notch"})

    def test_family_cards_stay_under_type_headings_when_resized_or_filtered(self):
        self.window._page_ledgers["design"].select("animation-styles")
        names = tuple(self.choice._family_cards)
        for count in (len(names), 5, 7):
            self.choice._favourites = set(names[:count])
            self.choice._set_category("All" if count == len(names) else "Favourites")
            for width in (640, 900, 1300):
                with self.subTest(count=count, width=width):
                    self.window.resize(width, 900)
                    self.settle()
                    visible_count = 0
                    for title, families in self.choice._family_sections:
                        cards = [self.choice._family_cards[name][0] for name, _entries in families
                                 if self.choice._family_cards[name][0].isVisibleTo(self.choice.family_area)]
                        if not cards:
                            continue
                        visible_count += len(cards)
                        heading = self.choice._family_headings[title]
                        self.assertTrue(heading.isVisibleTo(self.choice.family_area))
                        for card in cards:
                            self.assertGreater(card.y(), heading.y())
                        if len(cards) > 1:
                            row_sizes = {}
                            for name, _entries in families:
                                if name in self.choice._family_grid_positions:
                                    grid_row, _column = self.choice._family_grid_positions[name]
                                    row_sizes[grid_row] = row_sizes.get(grid_row, 0) + 1
                            columns = self.choice._family_layout_key[0]
                            self.assertTrue(all(row_sizes[row] == columns for row in sorted(row_sizes)[:-1]))
                    self.assertEqual(visible_count, count)

    def test_long_family_names_fit_their_caption_at_minimum_window_width(self):
        self.window.resize(self.window.minimumSize())
        self.settle()
        for name in ("Pointer handoff", "Knock-out burst"):
            with self.subTest(family=name):
                title = self.choice._family_buttons[name].title
                self.assertGreaterEqual(title.height(), title.heightForWidth(title.width()))

    def test_sparse_favourites_preserve_normal_card_width(self):
        self.window._page_ledgers["design"].select("animation-styles")
        names = tuple(self.choice._family_cards)
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for count in (1, 2):
                self.choice._favourites = set(names[:count])
                self.choice._set_category("Favourites")
                for width in (640, 900, 1300):
                    with self.subTest(appearance=appearance, count=count, width=width):
                        self.window.resize(width, 900)
                        self.settle()
                        for name in names[:count]:
                            self.assertLessEqual(self.choice._family_cards[name][0].width(), 240)
                        output = os.environ.get("BEAMER_QTPORT_RENDERS")
                        if output and width in (640, 1300):
                            self.choice.family_area.grab().save(str(
                                Path(output) / f"sparse-{count}-{appearance}-{width}.png"))

    def test_family_picker_and_preview_stage_fit_supported_widths(self):
        self.choice.disclosure.setChecked(True)
        self.choice.category_buttons["All"].click()
        expected = [key for _title, families in effect_gallery.sections(kvm_bridge_win.pages_win.style_groups())
                    for _family, entries in families for key, _name, _detail in entries]
        self.assertEqual(self.choice.visible_values(), expected)
        for width in (640, 799, 800, 900, 1440, 1920):
            self.window.resize(width, 900)
            self.window._open_design_picker()
            self.settle()
            with self.subTest(width=width):
                preview = self.window.effect_preview
                library = self.choice.view
                self.assertTrue(library.isVisible())
                self.assertTrue(preview.isVisible())
                self.assertGreaterEqual(library.width(), 240)
                self.assertEqual(library.width(), preview.width())
                self.assertEqual(preview.height(), round(preview.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
                self.assertLessEqual(self.choice.family_area.width(), library.width())
                scroll = self.window._page_ledgers["design"].scroll
                self.assertEqual(scroll.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                for choice, readout in ((self.window.length_choice, self.window.length_readout),
                                        (self.window.size_choice, self.window.size_readout)):
                    self.window._page_ledgers["design"].select("effect-pace")
                    self.settle()
                    module = self.window.length_module if choice is self.window.length_choice else self.window.size_module
                    self.assertGreaterEqual(choice.view.width(), choice.view.sizeHint().width())
                    self.assertTrue(module.isAncestorOf(readout))
                    self.assertLessEqual(choice.view.height(), choice.view.sizeHint().height())
                    self.assertTrue(readout.alignment() & Qt.AlignmentFlag.AlignRight)

    def test_scope_keeps_crossing_and_shortcut_choices_separate(self):
        self.choice.set_value("beam")
        self.window._apply_look()
        self.window.switch_style_choice.set_value("ring")
        self.window.design_moment_choice._buttons["switch"].click()
        self.assertTrue(self.window.effect_preview.switching)
        self.assertEqual(self.window.effect_preview.effect_id, "ring")
        self.window._audition_effect("match")
        self.assertEqual(self.window.effect_preview.crossing_style, "beam")
        self.assertEqual(self.window.switch_style_choice.value, "ring")
        self.window.design_moment_choice._buttons["crossing"].click()
        self.assertFalse(self.window.effect_preview.switching)
        self.assertEqual(self.choice.value, "beam")

    def test_keyboard_picker_navigation_keeps_saved_style(self):
        self.window.resize(900, 640)
        saved = self.choice.value
        first_family = next(iter(self.choice._family_cards.values()))[0]
        first_family.setFocus()
        self.settle()
        self.assertEqual(self.choice.value, saved)

    def test_classic_notch_specimen_contains_visible_colour_marks(self):
        preview = self.window.effect_preview
        preview.resize(320, 180)
        preview.set_place("notch")
        frames = {}
        for style in ("glow", "beam"):
            preview.set_effect(style, style, False)
            image = QImage(320, 180, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            preview._paint_still(painter, .5, still=True)
            painter.end()
            frames[style] = bytes(image.constBits()[:image.sizeInBytes()])
            visible = sum(image.pixelColor(x, y).alpha() > 0
                          for y in range(image.height()) for x in range(image.width()))
            self.assertGreater(visible, 100)
        self.assertNotEqual(frames["glow"], frames["beam"])

    def test_notch_effects_paint_over_the_hardware_cutout(self):
        from core import effects
        import effect_previews

        preview = self.window.effect_preview
        preview.resize(320, 180)
        preview.set_place("notch")
        for style in ("lightning_hop", "circuit_run", "dissolve"):
            with self.subTest(style=style):
                scene = effects.preview_scene(effects.preview_effect(style), effects.still_time(style, "notch"),
                                              "notch", preview.palette, dark=False)
                view = QRectF(*effects.still_view(style, "notch", preview.effect_size, preview.pace,
                                                 preview.effect_size_fraction, resting=True))
                self.assertTrue(scene["pens"])
                scene["pointer"] = None
                image = QImage(320, 180, QImage.Format.Format_ARGB32_Premultiplied)
                painter = QPainter(image)
                events = []
                with mock.patch.object(effect_previews, "_paint_notch",
                                       side_effect=lambda *_args: events.append("notch")), \
                        mock.patch.object(effect_previews, "replay",
                                          side_effect=lambda *_args: events.append("effect")):
                    effect_previews.paint_scene(painter, QRectF(0, 0, 320, 180), view,
                                                scene, 11, labels=False)
                painter.end()
                self.assertLess(events.index("notch"), events.index("effect"))

    def test_selected_preview_labels_stay_inside_the_screen_pair(self):
        from effect_previews import paint_scene

        preview = self.window.effect_preview
        preview.resize(320, 180)
        preview.set_place("notch")
        preview.set_effect("dissolve", "glow", False)
        image = QImage(320, 180, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(image)
        with mock.patch("effect_previews.paint_scene") as draw, \
                mock.patch("effect_previews.effects.still_view", return_value=QRectF(0, 0, 100, 100)):
            preview._paint_still(painter, .5, still=True)
        painter.end()
        self.assertTrue(draw.call_args.args[-1])
        captions = [label.text() for label in self.window.preview_frame.findChildren(QLabel)]
        self.assertNotIn("This PC", captions)
        self.assertNotIn("Paired screen", captions)

    def test_monitor_frame_corners_do_not_change_with_the_effect_camera(self):
        from effect_previews import _monitor_path

        screen = (0, 0, 50, 50, "mac")
        seam = (50, 0, 50, 50)
        whole = _monitor_path(screen, QRectF(0, 0, 50, 50), seam, 24)
        close = _monitor_path(screen, QRectF(5, 5, 30, 30), seam, 24)
        self.assertEqual(whole.boundingRect(), close.boundingRect())

    def _states_page(self, size=(984, 705)):
        import widgets
        self.window.resize(*size)
        self.window._page_ledgers["design"].select("animation-styles")
        self.settle()
        widgets.keyboard_navigation().set(True)
        self.addCleanup(widgets.keyboard_navigation().set, False)

    def _pixels(self, widget, hover=False, down=False):
        with mock.patch.object(type(widget), "underMouse", lambda _self: hover or down):
            widget.setDown(down)
            widget.update()
            self.app.processEvents()
            image = widget.grab().toImage()
            widget.setDown(False)
        return image

    def test_keyboard_focus_on_a_style_tile_never_looks_selected(self):
        self._states_page()
        tiles = self.choice._family_buttons
        selected, focused = tiles["Glow"], tiles["Beam"]
        selected.setChecked(True)
        focused.setFocus(Qt.FocusReason.TabFocusReason)
        self.settle()
        self.assertTrue(focused.hasFocus() and not focused.isChecked())
        signal, ink = QColor(theme.colour("signal")).rgb(), QColor(theme.colour("ink")).rgb()
        # 8cc0733e6 paints the tile rings through highlight_style, inset by the shared state
        # padding: the focus ring sits on the content edge and the selected ring 2 px inside it.
        ring = int(highlight_style.content_rect(focused.rect()).left())
        edge = lambda button, x: button.grab().toImage().pixel(x, button.height() // 2)
        self.assertEqual(edge(selected, ring + 2), signal)
        self.assertEqual(edge(focused, ring), ink)
        self.assertNotEqual(edge(focused, ring + 2), signal)
        self.assertNotEqual(edge(selected, ring), ink)
        focused.setChecked(True)
        image = focused.grab().toImage()
        self.assertEqual(image.pixel(ring, focused.height() // 2), ink)
        self.assertEqual(image.pixel(ring + 2, focused.height() // 2), signal)

    def test_pressed_style_tile_and_replay_differ_from_hover(self):
        self._states_page()
        for button in (self.choice._family_buttons["Beam"], self.window.replay_preview):
            with self.subTest(button=type(button).__name__):
                hover = self._pixels(button, hover=True)
                pressed = self._pixels(button, down=True)
                self.assertNotEqual(hover, pressed)
                point = (button.width() // 2, button.height() - 4) if button is not self.window.replay_preview \
                    else (6, button.height() // 2)
                self.assertNotEqual(hover.pixel(*point), pressed.pixel(*point))

    def test_replay_focus_ring_sits_on_the_button_edge_and_keeps_its_padding(self):
        self._states_page()
        replay = self.window.replay_preview
        replay.setFocus(Qt.FocusReason.TabFocusReason)
        self.settle()
        self.assertTrue(replay.hasFocus())
        image = replay.grab().toImage()
        signal = QColor(theme.colour("signal")).rgb()
        text = replay.fontMetrics().boundingRect(replay.text())
        for y in range(image.height()):
            for x in range(image.width()):
                if image.pixel(x, y) == signal:
                    self.assertTrue(min(x, y, image.width() - 1 - x, image.height() - 1 - y) < 3, (x, y))
        self.assertLess(text.width() + 2 * 6, image.width())
        self.assertEqual(image.pixel(image.width() // 2 - text.width() // 2 - 4, image.height() // 2),
                         image.pixel(image.width() // 2 - text.width() // 2 - 5, image.height() // 2))

    def test_tile_previews_and_caption_fit_side_by_side(self):
        minimum = self.window.minimumSize().toTuple()
        for size in ((1227, 1333), minimum):
            self.window.resize(*size)
            self.settle()
            for family, (card, _star, preview) in self.choice._family_cards.items():
                button = self.choice._family_buttons[family]
                with self.subTest(size=size, family=family):
                    self.assertTrue(button.rect().contains(preview.geometry()))
                    self.assertEqual(preview.size().toTuple(), (32, 34))
                    self.assertGreaterEqual(button.title.height(), button.title.heightForWidth(button.title.width()))

    def test_style_tiles_keep_their_preview_and_caption_height_at_supported_sizes(self):
        minimum = self.window.minimumSize().toTuple()
        for size in ((1227, 1333), minimum):
            self.window.resize(*size)
            self.window._page_ledgers["design"].select("animation-styles")
            self.settle()
            for family, (card, _star, preview) in self.choice._family_cards.items():
                with self.subTest(size=size, family=family):
                    button = self.choice._family_buttons[family]
                    self.assertGreaterEqual(card.height(), button.height())
                    self.assertGreaterEqual(button.height(), preview.height())
                    self.assertGreaterEqual(button.title.height(), button.title.fontMetrics().height())
                    image = button.grab().toImage()
                    colours = {image.pixelColor(x, y).rgba()
                               for y in range(image.height()) for x in range(image.width())}
                    self.assertGreater(len(colours), 8)

    def test_tile_names_sit_beside_the_art(self):
        for size in ((640, 540), (984, 705), (1840, 1100)):
            self.window.resize(*size)
            self.window._page_ledgers["design"].select("animation-styles")
            self.settle()
            for family, (_card, _star, preview) in self.choice._family_cards.items():
                button = self.choice._family_buttons[family]
                with self.subTest(size=size, family=family):
                    art = preview.geometry().translated(preview.parentWidget().mapTo(button, QPoint()))
                    label = button.title
                    text = label.rect().translated(label.mapTo(button, QPoint()))
                    self.assertFalse(art.intersects(text), f"{label.text()} {text} crosses art {art}")
                    self.assertGreater(text.left(), art.right())
                    self.assertLessEqual(button.title.mapTo(button, QPoint()).y() + button.title.height(),
                                         button.height())

    def test_tile_name_matches_the_selected_heading_or_a_variant_selector_shows(self):
        self.window.resize(*self.window.minimumSize().toTuple())
        self.window._page_ledgers["design"].select("animation-styles")
        self.settle()
        for family, entries in self.choice._family_groups:
            with self.subTest(family=family):
                self.choice._select_family(family)
                self.settle()
                tile = self.choice._family_buttons[family].title.text()
                heading = self.window.effect_name.text()
                if len(entries) == 1:
                    self.assertEqual(heading.split(",")[0], tile)
                else:
                    self.assertTrue(self.choice._adjustments[family][0].isVisibleTo(self.choice.family_area))

    def test_family_sections_share_full_width_left_aligned_columns(self):
        for size in ((640, 540), (984, 705), (1227, 1333), (1840, 1100)):
            self.window.resize(*size)
            self.window._page_ledgers["design"].select("animation-styles")
            self.settle()
            area = self.choice.family_area
            columns = self.choice._family_layout_key[0]
            gap = self.choice.family_grid.horizontalSpacing()
            pitch = (area.width() + gap) / columns
            for section, families in self.choice._family_sections:
                heading = self.choice._family_headings[section]
                for index, (family, _entries) in enumerate(families):
                    card, _star, _preview = self.choice._family_cards[family]
                    column = index % columns
                    with self.subTest(size=size, section=section, family=family):
                        self.assertAlmostEqual(card.x(), heading.x() + column * pitch, delta=1)
                        self.assertAlmostEqual(card.width(), pitch - gap, delta=1)

    def test_selected_family_title_and_star_clear_selection_at_large_text(self):
        self.window._page_ledgers["design"].select("animation-styles")
        self.choice.set_value("film")
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            style = self.window.styleSheet()
            for scale in (1, 2):
                self.window.setStyleSheet(re.sub(
                    r"(font-size:\s*)(\d+(?:\.\d+)?)px",
                    lambda match: f"{match[1]}{float(match[2]) * scale:g}px", style))
                for width in (640, 1400):
                    self.window.resize(width, 780)
                    self.settle()
                    with self.subTest(appearance=appearance, scale=scale, width=width):
                        button = self.choice._family_buttons["Membrane"]
                        _card, star, preview = self.choice._family_cards["Membrane"]
                        self.assertTrue(button.isChecked())
                        title = button.title
                        text = title.contentsRect().translated(title.mapTo(button, QPoint()))
                        art = preview.rect().translated(preview.mapTo(button, QPoint()))
                        star_rect = star.rect().translated(button.mapFromGlobal(star.mapToGlobal(QPoint())))
                        ring = highlight_style.content_rect(button.rect()).adjusted(3, 3, -3, -3)
                        self.assertTrue(ring.contains(QRectF(text)))
                        self.assertTrue(ring.contains(QRectF(star_rect)))
                        self.assertGreater(text.left(), art.right())
                        self.assertLess(text.right(), star_rect.left())
                        self.assertGreaterEqual(title.height(), title.heightForWidth(title.width()))
            self.window.setStyleSheet(style)

    def test_every_visible_gallery_slider_has_a_label_and_value(self):
        self.window._page_ledgers["design"].select("animation-styles")
        gallery = self.choice
        for family in gallery._intensity_families:
            gallery._select_family(family)
            self.settle()
            row, slider, value = gallery._adjustments[family]
            with self.subTest(family=family):
                self.assertEqual([s for s in gallery.family_area.findChildren(QSlider)
                                  if s.isVisibleTo(gallery.family_area)], [slider])
                labels = [label for label in row.findChildren(QLabel) if label.isVisibleTo(row)]
                self.assertEqual([label.text() for label in labels if label.buddy() is slider],
                                 [slider.accessibleName()])
                self.assertIn(value, labels)
                self.assertTrue(value.text())

    def test_playback_cards_do_not_leave_a_wide_gap_right_of_the_sliders(self):
        from grouped_settings import OptionRow
        for size in ((640, 540), (984, 705), (1840, 1100)):
            self.window.resize(*size)
            self.window._page_ledgers["design"].select("effect-pace")
            self.settle()
            modules = (self.window.length_module, self.window.size_module)
            card = modules[0].parentWidget()
            while not isinstance(card, OptionRow):
                card = card.parentWidget()
            right = max(module.mapTo(card, QPoint()).x() + module.width() for module in modules)
            with self.subTest(size=size):
                self.assertLessEqual(card.width() - right, 48)
                self.assertLess(modules[0].y(), modules[1].y())
                self.assertEqual(modules[0].x(), modules[1].x())

    def test_minimum_light_optics_gallery_uses_multiple_full_width_columns(self):
        self.window.resize(*self.window.minimumSize().toTuple())
        self.choice._set_category("Light & Optics")
        self.settle()
        columns = self.choice._family_layout_key[0]
        self.assertGreaterEqual(columns, 2)
        visible = [self.choice._family_grid_positions[name][1]
                   for name, _entries in self.choice._family_groups
                   if name in self.choice._family_grid_positions]
        self.assertEqual(set(visible), set(range(columns)))

    def test_design_shuffle_heading_is_not_repeated_inside_its_section(self):
        section = self.window._page_ledgers["design"].sections["shuffle"]
        visible_labels = [label.text() for label in section.findChildren(QLabel) if label.isVisible()]
        self.assertEqual(visible_labels.count("Shuffle crossing animations"), 1)

    def test_off_switch_knobs_use_the_same_rendered_colour(self):
        expected = QColor(theme.colour("ink_2"))
        for switch in (self.window.same_master_switch, self.window.shuffle_styles_toggle):
            blocker = QSignalBlocker(switch)
            switch.setChecked(False)
            del blocker
            switch.ensurePolished()
            switch.resize(max(150, switch.sizeHint().width()), switch.minimumHeight())
            image = switch.grab().toImage()
            x = image.width() - 29
            y = image.height() // 2
            with self.subTest(switch=switch.accessibleName() or switch.text()):
                self.assertEqual(image.pixelColor(x, y), expected)

    def test_playback_sliders_use_the_available_card_width(self):
        for size in ((640, 540), (1227, 1333)):
            self.window.resize(*size)
            self.window._page_ledgers["design"].select("effect-pace")
            self.settle()
            for name, module, control in (("Length", self.window.length_module, self.window.length_choice),
                                          ("Size", self.window.size_module, self.window.size_choice)):
                with self.subTest(size=size, control=name):
                    self.assertGreaterEqual(control.view.width(), control.view.sizeHint().width())
                    self.assertEqual(module.width(), self.window._page_ledgers["design"].timing.width())

    def test_design_footer_stays_on_one_line_at_the_minimum_window(self):
        self.window.resize(*self.window.minimumSize().toTuple())
        self.settle()
        note = self.window.footer_note
        self.assertLessEqual(note.fontMetrics().horizontalAdvance(note.text()), note.width())

    def test_hide_addresses_removes_the_real_hostname_and_ip(self):
        import pages_win

        hostname = socket.gethostname()
        try:
            address = socket.gethostbyname(hostname)
        except socket.gaierror:
            # Hosts without DNS for their own name: take the address of the interface that
            # would route out. A UDP connect sends nothing.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                try:
                    probe.connect(("192.0.2.1", 9))
                    address = probe.getsockname()[0]
                except OSError:
                    address = "127.0.0.1"
        displayed = pages_win.redact(f"{hostname} {address}", True)
        self.assertFalse(hostname.casefold() in displayed.casefold(), "hidden hostname leaked")
        self.assertFalse(address in displayed, "hidden address leaked")

    def test_family_preview_has_no_selected_only_subline(self):
        family, entries = next((name, entries) for name, entries in self.choice._family_groups
                               if name in self.choice._intensity_families)
        quiet = next(key for key, _name, detail in entries if detail == "Quiet")
        self.choice.set_value(quiet)
        self.assertTrue(self.choice._family_buttons[family].metadata.isHidden())
        self.assertEqual(self.choice._family_buttons[family].metadata.text(), "")
        card, star, _preview = self.choice._family_cards[family]
        self.assertNotIn("Favourite", [label.text() for label in card.findChildren(QLabel)])
        self.assertEqual(star.toolTip(), star.accessibleName())
        self.assertIn(family, star.accessibleName())

    def test_design_selection_belongs_to_its_top_level_page(self):
        self.assertEqual(self.window._page, "design")
        for key, button in self.window.sidebar._buttons.items():
            self.assertEqual(button.isChecked(), key == "design")
            if key != "design":
                self.assertFalse(button.hasFocus())

    def test_match_design_is_disabled_without_a_paired_computer(self):
        self.window._peer_entries = []
        self.window._design_follow_signature = None
        self.window._refresh_design_follow()
        self.assertFalse(self.window.design_follow_choice.isEnabled())
        self.assertIn("No paired computer is connected", self.window.design_follow_note.text())


if __name__ == "__main__":
    unittest.main()
