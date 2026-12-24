"""Flat Qt animation families and colour editing, using synthetic settings only."""

import json
import os
import unittest
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import app_config
import pages_win
import platform_parts
from core import colour_catalogue, crossing_designs, custom_colours, effect_gallery, settings_sync
from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings
import tempfile


class QtPortGalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import theme
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        if sys.platform.startswith("linux") and not platform_parts.WAYLAND:
            self.enterContext(mock.patch.object(platform_parts.desktop, "monitors",
                                                return_value=responder_harness.MONITORS))
            self.enterContext(mock.patch.object(platform_parts.desktop, "local_display_map",
                return_value={"synthetic-display": responder_harness.MONITORS[0]}))
        self.folder = tempfile.TemporaryDirectory()
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window._select_page("design")
        self.window.show()
        self.window._open_design_picker()
        self.choice = self.window.glow_style_choice
        self.choice._set_category("All")
        self.settle()

    def tearDown(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.settle()
        self.folder.cleanup()

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def colours(self):
        self.window._page_ledgers["design"].select("colour-palette")
        self.choice._select_card_effect("glow")
        self.settle()
        return self.window.glow_colour_choice

    def test_flat_families_middle_selection_and_selected_adjustments(self):
        expected = effect_gallery.groups(pages_win.style_groups())
        self.assertEqual(len(self.choice._family_cards), len(expected))
        self.assertEqual(set(self.choice.category_buttons), {"All", "Favourites"})
        self.assertTrue(self.choice.search.isHidden())
        self.assertTrue(self.choice.featured_scroll.isHidden())
        self.assertTrue(self.choice.disclosure.isHidden())
        for family, entries in expected:
            self.choice.set_value("glow")
            self.choice._family_buttons[family].click()
            self.assertEqual(self.choice.value, effect_gallery.representative(entries, "glow"), family)
            if effect_gallery.adjustment(entries) == "slider":
                row, slider, readout = self.choice._adjustments[family]
                card = self.choice._family_cards[family][0]
                self.assertFalse(row.isHidden(),
                                 f"{family}: value={self.choice.value!r}, enabled={self.choice._enabled}, "
                                 f"card_hidden={card.isHidden()}, layout={self.choice._family_layout_key}")
                self.assertEqual(slider.value(), len(entries) // 2)
                QTest.keyClick(slider, Qt.Key.Key_Right)
                self.assertEqual(self.choice.value, entries[-1][0])
                self.assertEqual(readout.text(), entries[-1][1])
        self.choice._family_buttons["Instrument"].click()
        self.choice._tier_buttons["rangefinder"].click()
        self.assertEqual(self.choice.value, "rangefinder")

    def test_favourite_tick_is_independent_shared_and_empty_filter_recovers(self):
        family = "Membrane"
        before = self.choice.value
        favourite = self.choice._family_cards[family][1]
        favourite.click()
        self.assertEqual(self.choice.value, before)
        self.assertIn("skin", self.window._config.style_favourites["crossing"])
        shared = settings_sync.pc_values(self.window._config)
        self.assertIn("skin", shared["style_favourites"]["crossing"])
        self.choice._set_category("Favourites")
        favourite.click()
        self.assertTrue(self.choice.empty.isVisible())
        self.choice._set_category("All")
        self.assertFalse(self.choice.empty.isVisible())
        self.assertEqual(self.choice.value, before)
        self.window._reflect_config(self.window._config)
        self.assertFalse(favourite.isChecked())

    def test_type_headings_order_families_and_arrow_navigation_skip_headings(self):
        sections = self.choice._family_sections
        self.assertEqual([title for title, _families in sections], list(effect_gallery.TYPE_TITLES))
        self.assertEqual(list(self.choice._family_headings), list(effect_gallery.TYPE_TITLES))
        for title, families in sections:
            heading = self.choice._family_headings[title]
            heading_row = self.choice.family_grid.getItemPosition(
                next(index for index in range(self.choice.family_grid.count())
                     if self.choice.family_grid.itemAt(index).widget() is heading))[0]
            self.assertTrue(heading.accessibleName())
            for family, _entries in families:
                self.assertGreater(self.choice._family_grid_positions[family][0], heading_row)
        ordered = [family for _title, families in sections for family, _entries in families]
        current = self.choice._family_buttons[ordered[0]]
        visited = [current.family]
        for family in ordered[1:]:
            target = self.choice._family_buttons[family]
            with mock.patch.object(target, "setFocus") as focus:
                QTest.keyClick(current, Qt.Key.Key_Right)
                focus.assert_called_once_with()
            current = target
            visited.append(current.family)
        self.assertEqual(visited, ordered)

    def test_partial_family_rows_start_at_the_first_column(self):
        by_row = {}
        for family, (row, column) in self.choice._family_grid_positions.items():
            by_row.setdefault(row, []).append(column)
        for row, positions in by_row.items():
            with self.subTest(row=row):
                self.assertEqual(sorted(positions), list(range(len(positions))))

    def test_all_colour_packs_browse_without_saving_and_100_swatches_select(self):
        palette = self.colours()
        self.assertEqual(len(palette.packs), 10)
        self.assertEqual(len(palette.values), 100)
        for index, (_key, _title, entries) in enumerate(palette.packs):
            before = palette.value
            palette.pack_picker.setCurrentIndex(index)
            self.assertEqual(palette.value, before)
            self.assertEqual(len(entries), 10)
            for value, _name in entries:
                palette._swatches[value].click()
                self.assertEqual(self.window._config.glow_colour, value)
                self.assertEqual(self.window._selected_glow_colour_name(), palette._swatches[value].title)
                self.assertEqual(palette._mode, "packs")
                self.assertTrue(self.window.custom_colour_editor.isHidden())

    def test_rgb_draft_applies_as_you_type_undoes_and_shortcut_stays_independent(self):
        palette = self.colours()
        saved = self.window._config.glow_colour
        palette.mode._buttons["custom"].click()
        self.assertTrue(self.window.custom_colour_editor.isVisible())
        self.assertFalse(self.window.custom_colour_revert.isEnabled())
        self.window.custom_colour_stops[0].setText("0, 128, 255")
        self.assertEqual(self.window._custom_colour_draft, "custom:0:#0080ff")
        # A short pause after typing saves it, like every other Design control.
        self.assertEqual(self.window._config.glow_colour, saved)
        self.assertTrue(self.window._custom_colour_timer.isActive())
        self.window._custom_colour_timer.timeout.emit()
        crossing = self.window._config.glow_colour
        self.assertEqual(crossing, "custom:0:#0080ff")
        self.assertTrue(self.window.custom_colour_revert.isEnabled())
        self.window.custom_colour_stops[0].setText("256, 0, 0")
        self.window._custom_colour_timer.timeout.emit()
        self.assertEqual(self.window._config.glow_colour, crossing)
        self.assertTrue(self.window.custom_colour_error.isVisible())
        self.window.custom_colour_revert.click()
        self.assertEqual(self.window._config.glow_colour, saved)
        self.assertTrue(self.window.custom_colour_editor.isHidden())
        palette.mode._buttons["custom"].click()
        # The pack colour opens as its gradient; Solid colour and Return save one colour at once.
        self.window.custom_colour_mode._buttons["solid"].click()
        self.window.custom_colour_stops[0].setText("0, 128, 255")
        self.window.custom_colour_stops[0].returnPressed.emit()
        self.assertEqual(self.window._config.glow_colour, crossing)
        self.window.design_moment_choice._buttons["switch"].click()
        self.window.colour_unlock_button.click()
        palette.choose("fuchsia")
        self.assertEqual(self.window._config.shortcut_colour, "fuchsia")
        self.assertEqual(self.window._selected_glow_colour_name(), palette._swatches["fuchsia"].title)
        self.assertEqual(self.window._config.glow_colour, crossing)
        self.assertEqual(settings_sync.pc_values(self.window._config)["shortcut_colour"], "fuchsia")
        self.window._reflect_config(self.window._config)
        self.assertEqual(palette.value, "fuchsia")
        loaded = app_config.config_from_dict(app_config.config_to_dict(self.window._config))
        self.assertEqual(loaded.shortcut_colour, "fuchsia")
        saved = app_config.load_config(self.window.config_path, unpaired_ok=True)
        self.assertEqual(saved.shortcut_colour, "fuchsia")
        renderer = mock.Mock(failed=False, _fx=object())
        self.window._config.edge_glow = True
        self.window._config.shortcut_arrival = True
        with mock.patch.object(self.window, "effects", renderer):
            self.assertIs(self.window._switch_overlay(), renderer)
        self.assertEqual(renderer.configure.call_args.args[1], "fuchsia")

    def test_fixed_artwork_colour_lock_recovers_to_colourable_animation(self):
        palette = self.colours()
        self.choice._select_card_effect("two_portals")
        self.assertEqual(self.window.colour_title.text(), "Colour locked")
        self.assertIn("blue departure", self.window.colour_note.text())
        self.assertFalse(palette.view.isEnabled())
        self.window.colour_unlock_button.click()
        self.assertEqual(self.choice.value, "glow")
        self.assertTrue(palette.view.isEnabled())
        self.assertFalse(self.window.shuffle_styles_toggle.isChecked())

    def test_locked_colour_note_translates_its_role_and_recovery_separately(self):
        self.colours()
        self.window.glow_style_choice._enabled = False
        from core import i18n
        try:
            for language in ("it", "es", "de", "fr", "pt_BR", "zh_Hans", "ru", "tr"):
                with self.subTest(language=language):
                    i18n.install(language)
                    self.window._reflect_look()
                    note = self.window.colour_note.text()
                    self.assertNotIn("Colours the", note)
                    self.assertNotIn("This design follows", note)
                    self.assertIn(i18n.tr("This design follows another computer. Choose None in Match design with to edit."), note)
        finally:
            i18n.install("en")

    def test_shortcut_edit_preserves_default_colour_after_viewing_crossing_override(self):
        palette = self.colours()
        palette.choose("fuchsia")
        picker = self.window.design_target_choice
        peer_id = app_config.load_settings(self.window.config_path)["peers"][0]["id"]
        target = (peer_id, "edge:right")
        picker.set_choices(picker.choices + [(target, "Synthetic crossing")])
        self.window._config.crossing_designs = crossing_designs.with_override(
            self.window._config.crossing_designs, *target, {"glow_colour": "ocean"})
        picker._buttons[target].click()
        self.assertEqual(palette.value, "ocean")
        self.assertEqual(self.window._config.glow_colour, "fuchsia")
        self.window.design_moment_choice._buttons["shake"].click()
        self.window._apply_look()
        self.assertEqual(self.window._config.glow_colour, "fuchsia")
        self.window.design_moment_choice._buttons["switch"].click()
        self.window.shortcut_colour_match.setChecked(False)
        palette.choose("signal")
        self.assertEqual(self.window._config.glow_colour, "fuchsia")
        self.assertEqual(self.window._selected_glow_colour(), "fuchsia")
        saved = app_config.load_config(self.window.config_path, unpaired_ok=True)
        self.assertEqual(saved.glow_colour, "fuchsia")
        self.window.design_moment_choice._buttons["crossing"].click()
        self.assertEqual(palette.value, "ocean")
        self.assertEqual(crossing_designs.resolve({}, self.window._config.crossing_designs, *target)["glow_colour"], "ocean")

    def test_keyboard_pack_browsing_reaches_visible_swatch_and_cycles_from_it(self):
        palette = self.colours()
        palette.pack_picker.setCurrentIndex(0)
        before = palette.value
        self.assertEqual(self.app.platformName(), "offscreen")
        self.app.setActiveWindow(self.window)
        palette.pack_picker.setFocus()
        self.assertIs(self.app.focusWidget(), palette.pack_picker)
        QTest.keyClick(palette.pack_picker, Qt.Key.Key_Down)
        self.settle()
        self.assertEqual(palette.pack_picker.currentIndex(), 1)
        self.assertEqual(palette.value, before)
        QTest.keyClick(palette.pack_picker, Qt.Key.Key_Tab)
        focused = self.app.focusWidget()
        first, second = (entry[0] for entry in palette.packs[1][2][:2])
        self.assertIs(focused, palette._swatches[first])
        self.assertTrue(focused.isVisible())
        QTest.keyClick(focused, Qt.Key.Key_Right)
        self.assertEqual(palette.value, second)
        self.assertIs(self.app.focusWidget(), palette._swatches[second])

    def test_repeated_gallery_filters_and_width_changes_reclaim_unused_height(self):
        self.choice._family_buttons["Instrument"].click()
        self.choice.set_favourites(["skin"])
        for width in (640, 1300, 640, 1300):
            self.window.resize(width, 720)
            self.choice._set_category("All")
            self.settle()
            all_height = self.choice.view.height()
            self.choice._set_category("Favourites")
            self.settle()
            scroll = self.window._page_ledgers['design'].scroll
            self.assertEqual(scroll.widget().height(),
                             max(scroll.column_fit.column.minimumHeight(), scroll.viewport().height()))
            metrics = {name: (view.height(), view.sizeHint().height(), view.minimumSizeHint().height(), view.minimumHeight())
                       for name, view in (("picker", self.window.design_picker), ("gallery", self.choice.view),
                                          ("content", self.choice.content), ("grid", self.choice.family_area),
                                          ("filter", self.choice.category_bar))}
            print("FILTER GEOMETRY", width, metrics)
            self.assertLess(self.choice.view.height(), all_height)
            self.assertLessEqual(self.choice.view.height(), 400)
            card = self.choice._family_cards["Membrane"][0]
            heading = self.choice._family_headings["Physical & Craft"]
            self.assertLess(heading.y(), card.y())
            self.assertLessEqual(self.choice.family_area.height(), heading.height() + card.height() + 24)
            self.choice._set_category("All")
            self.settle()
            self.assertGreater(self.choice.view.height(), 400)

    def test_repeated_colour_modes_fit_the_whole_permanent_body(self):
        ledger = self.window._page_ledgers["design"]
        output = os.environ.get("BEAMER_QTPORT_COLOUR_CROPS")
        folder = Path(output) if output else None
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
        measurements = []
        issues = []

        def measure(width, mode, repeat):
            self.settle()
            module = self.window.colour_module
            natural = max(module.minimumSizeHint().height(), module.minimumHeight(),
                          module.heightForWidth(module.width()) if module.hasHeightForWidth()
                          else module.sizeHint().height())
            owner = module.parentWidget()
            column = ledger.scroll.column_fit.column
            document = ledger.scroll.widget()
            self.assertTrue(document is column or document.isAncestorOf(column))
            self.assertTrue(column.isAncestorOf(ledger))
            self.assertTrue(ledger.preview.isAncestorOf(owner))
            self.assertTrue(column.isAncestorOf(owner))
            self.assertTrue(owner.isVisibleTo(self.window))
            self.assertGreaterEqual(owner.layout().indexOf(module), 0)
            margins = owner.layout().contentsMargins()
            expected = natural + margins.top() + margins.bottom()
            result = dict(width=width, mode=mode, repeat=repeat, actual=module.height(),
                          natural=natural, body=owner.height(), expected=expected)
            measurements.append(result)
            if (abs(module.height() - natural) > 1 or owner.height() < expected - 1
                    or not owner.rect().contains(module.geometry())):
                issues.append(dict(result,
                    module_geometry=module.geometry().getRect(), module_width=module.width(),
                    hints=(module.sizeHint().height(), module.minimumSizeHint().height(),
                           module.heightForWidth(module.width())),
                    limits=(module.minimumHeight(), module.maximumHeight()),
                    owner_alignment=owner.layout().alignment().value,
                    children=[dict(type=type(child).__name__, text=child.text() if hasattr(child, "text") else "",
                                   hidden=child.isHidden(), geometry=child.geometry().getRect(),
                                   hints=(child.sizeHint().height(), child.minimumSizeHint().height(),
                                          child.heightForWidth(child.width())),
                                   limits=(child.minimumHeight(), child.maximumHeight()))
                              for child in module.findChildren(
                                  QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)]))
            for control in module.findChildren(QWidget):
                if not control.isVisibleTo(module):
                    continue
                position = control.mapTo(module, QPoint())
                if (position.x() < 0 or position.y() < 0
                        or position.x() + control.width() > module.width()
                        or position.y() + control.height() > module.height()):
                    issues.append(dict(result, clipped=type(control).__name__,
                        geometry=[position.x(), position.y(), control.width(), control.height()]))
            if folder:
                from render_settings_layout import capture_document
                path = folder / f"colour-body-{repeat}-{width}-{mode}.png"
                self.assertTrue(capture_document(owner).save(str(path)))

        for repeat, width in enumerate((1300, 640, 1300, 640)):
            self.window.resize(width, 720)
            ledger.select("animation-styles")
            self.choice._set_category("All")
            self.settle()
            palette = self.colours()
            palette.mode._buttons["packs"].click()
            palette.pack_picker.setCurrentIndex(9)
            measure(width, "pack-10", repeat)
            palette.mode._buttons["custom"].click()
            self.window.custom_colour_mode._buttons["solid"].click()
            self.window.custom_colour_stops[0].setText("0, 128, 255")
            measure(width, "rgb", repeat)
            self.window.custom_colour_mode._buttons["gradient"].click()
            self.window.custom_colour_stops[1].setText("#ff8800")
            measure(width, "gradient", repeat)
        ledger.select("animation-styles")
        self.settle()
        if folder:
            (folder / "colour-body-geometry.json").write_text(
                json.dumps(measurements, indent=2) + "\n", encoding="utf-8")
        print("COLOUR BODY GEOMETRY", json.dumps(measurements))
        self.assertEqual(issues, [])


if __name__ == "__main__":
    unittest.main()
