"""Measurements for the campaign's Qt polish faults, using synthetic settings only."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontInfo, QFontMetrics, QImage, QPainter, QPalette
from PySide6.QtWidgets import QComboBox, QLabel, QStyle, QStyleOptionComboBox, QWidget

import test_settings_layout_acceptance as acceptance
from design_scope import TargetChoice
import diagram
import effect_previews
import pages_win
import theme
import tokens
import widgets


class QtPolishTests(unittest.TestCase):
    setUpClass = acceptance.SettingsLayoutAcceptance.__dict__["setUpClass"]
    setUp = acceptance.SettingsLayoutAcceptance.setUp
    tearDown = acceptance.SettingsLayoutAcceptance.tearDown
    settle = acceptance.SettingsLayoutAcceptance.settle
    set_size = acceptance.SettingsLayoutAcceptance.set_size
    page_scroll = acceptance.SettingsLayoutAcceptance.page_scroll

    def test_01_selected_preview_caption_contrasts_in_both_appearances(self):
        self.set_size(900)
        for dark in (False, True):
            theme.set_dark(dark)
            self.window.setStyleSheet(theme.stylesheet())
            self.page_scroll("design")
            self.window._page_ledgers["design"].select("effect-pace")
            menu = self.window.effect_method_choice.view
            self.settle()
            self.assertTrue(menu.isVisible())
            image = menu.grab().toImage()
            bg = image.pixelColor(image.width() // 2, round(5 * image.devicePixelRatio()))
            # Measure actual painted glyph ink, rather than merely the stylesheet palette.
            centre = image.copy(round(12 * image.devicePixelRatio()), round(10 * image.devicePixelRatio()),
                                image.width() - round(24 * image.devicePixelRatio()),
                                image.height() - round(20 * image.devicePixelRatio()))
            def luminance(colour):
                values = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
                          for v in colour.getRgbF()[:3]]
                return sum(v * w for v, w in zip(values, (.2126, .7152, .0722)))
            bg_luminance = luminance(bg)
            ink = (max if bg_luminance < .5 else min)(
                (centre.pixelColor(x, y) for x in range(centre.width()) for y in range(centre.height())),
                key=luminance,
            )
            ratio = (max(bg_luminance, luminance(ink)) + .05) / (min(bg_luminance, luminance(ink)) + .05)
            self.assertGreaterEqual(ratio, 4.5)

    def test_02_segments_measure_longest_label_and_never_wrap(self):
        for width in (480, 640, 900, 1440, 1920):
            self.set_size(width)
            for key, *_ in pages_win.PAGES:
                self.page_scroll(key)
                for view in self.window.stack.currentWidget().findChildren(widgets._SegmentedView):
                    if not view.isVisible():
                        continue
                    if isinstance(view, TargetChoice):
                        with self.subTest(width=width, page=key, control='Crossing scope'):
                            self.assertEqual([button.text() for button in view.buttons],
                                             [label for _value, label in view.choices])
                            for button in view.buttons:
                                self.assertTrue(button.isVisible())
                                self.assertTrue(view.rect().contains(button.geometry()))
                                self.assertGreaterEqual(button.width(), min(view.width(), button.sizeHint().width()))
                                self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
                        continue
                    widths = [button.width() for button in view.buttons]
                    self.assertLessEqual(max(widths, default=0) - min(widths, default=0), 1)
                    for button in view.buttons:
                        with self.subTest(width=width, page=key, text=button.text()):
                            required = button.fontMetrics().horizontalAdvance(button.text()) + 16
                            longest = max(b.fontMetrics().horizontalAdvance(b.text()) + 16 for b in view.buttons)
                            if longest <= view.width():
                                self.assertGreaterEqual(button.width(), required)
                                self.assertEqual(button.height(), 30)
                            else:
                                # Full machine names can be longer than the entire narrow column.
                                self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))

    def test_03_form_controls_follow_label_track_exactly(self):
        for width in (900, 1440, 1920):
            self.set_size(width)
            self.page_scroll("design")
            for row in self.window.look_module.findChildren(widgets.FormRow):
                control = row.holder.layout().itemAt(0).widget()
                x = control.mapTo(row, QPoint()).x()
                self.assertGreaterEqual(x, 196)
                self.assertEqual(x + control.width(), row.width())

    def test_04_hover_hint_is_plain_secondary_text(self):
        self.assertEqual(self.window.style_preview_hint.text(), "Hover to preview")

    def test_05_effect_layer_preserves_screen_transform(self):
        # Identical screen/pointer scene with and without a pen in its own layer.
        scene = {"screens": [(100, 0, 100, 100, "windows")], "pens": [], "pointer": None, "notch": None}
        def paint(pens):
            image = QImage(300, 120, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor("magenta"))
            painter = QPainter(image)
            painter.translate(50, 10)
            effect_previews.paint_scene(painter, __import__("PySide6.QtCore", fromlist=["QRectF"]).QRectF(0, 0, 200, 100),
                                       __import__("PySide6.QtCore", fromlist=["QRectF"]).QRectF(100, 0, 200, 100),
                                       dict(scene, pens=pens), 10, False)
            painter.end()
            return image
        from unittest.mock import patch
        with patch.object(effect_previews, "replay", lambda painter, _: painter.fillRect(QRectF(100, 0, 10, 10), QColor("cyan"))):
            self.assertEqual(paint([object()]).pixelColor(55, 15), QColor("cyan"))

    def test_06_peer_actions_are_grouped_at_left_edge(self):
        self.set_size(1920)
        self.page_scroll("overview")
        self.window._select_page("computers")
        self.settle()
        from unittest.mock import patch
        import motion
        with patch.object(motion, "reduced", return_value=True):
            for row in self.window.machines.rows.values():
                row.more.set_open(True)
        self.settle()
        for row in self.window.machines.rows.values():
            self.assertTrue(row.isVisibleTo(self.window))
            self.assertFalse(row.facts.isHidden())
            self.assertGreaterEqual(row.facts.mapTo(row, QPoint()).x(), 0)
            self.assertFalse(row.directions.isVisibleTo(row))
            self.assertFalse(row.direction_group.isVisibleTo(row))
            self.assertTrue(row.direction_choice.isVisibleTo(row))
            self.assertTrue(row.send_input.isVisibleTo(row))
            for control in (row.left_out, row.remove_button):
                rect = control.rect().translated(control.mapTo(row, QPoint()))
                self.assertTrue(row.rect().contains(rect))
            self.assertGreater(row.remove_button.mapTo(row, QPoint()).x(),
                               row.name.mapTo(row, QPoint()).x())

    def test_07_atlas_canvas_and_ledger_replace_the_inspector(self):
        self.assertIsInstance(self.window.atlas_canvas, diagram.AtlasCanvas)
        self.set_size(1440)
        self.page_scroll("crossing")
        self.window.crossing_page.other_ways_button.click()
        self.settle()
        self.assertFalse(self.window.crossing_ledger.isHidden())
        for row in self.window.crossing_ledger.rows.values():
            self.assertEqual(len(row.edge_chips.chips), 4)
            self.assertEqual(len(row.corner_grid.buttons), 4)
        self.assertFalse(hasattr(self.window, "way_boxes"))

    def test_08_every_legend_way_has_a_description(self):
        self.assertTrue(all(description for _, _, description in pages_win.WAY_ROWS))

    def test_09_headers_and_diagram_labels_wrap(self):
        self.assertTrue(self.window.ways_module.eyebrow.wordWrap())
        self.assertFalse(hasattr(self.window, "selected_machine_header"))
        for row in self.window.crossing_ledger.rows.values():
            self.assertTrue(row.status.wordWrap())
            self.assertTrue(row.edge_note.wordWrap())
        strip = self.window.resistance_strip
        strip.resize(400, 72)
        strip.set_other_name("Other machine")
        metrics = QFontMetrics(theme.font(theme.TYPE["eyebrow"], 600))
        self.assertEqual(strip.accessibleName(), "Resistance")
        self.assertEqual(strip.height(), 44)
        strip.set_other_name("Synthetic workstation with a long machine name")
        strip.resize(320, 72)
        self.assertLessEqual(metrics.horizontalAdvance(strip.peer_label_text()), 144)

    def test_10_status_uses_hanken_with_normal_tracking(self):
        self.page_scroll("overview")
        labels = [self.window.location_readout, *[row.word for row in self.window.machines.rows.values()]]
        for item in labels:
            self.assertEqual(QFontInfo(item.font()).family(), theme.sans())
            self.assertIn(item.font().letterSpacing(), (0, 100))

    def test_11_narrow_rows_have_readable_targets_and_whole_diagram(self):
        self.set_size(480)
        self.page_scroll("overview")
        self.window._select_page("computers")
        self.settle()
        for row in self.window.machines.rows.values():
            self.assertTrue(row.isVisibleTo(self.window))
            self.assertFalse(row.facts.isHidden())
            self.assertGreaterEqual(row.facts.mapTo(row, QPoint()).y(), row.name.mapTo(row, QPoint()).y() + row.name.height())
            for button in (row.send_input, row.remove_button):
                self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()) + 16)
                self.assertGreaterEqual(button.height(), 30)
        self.page_scroll("crossing")
        self.window._select_feature_capability("crossing-overview")
        self.settle()
        canvas = self.window.atlas_canvas
        self.assertTrue(canvas.isVisibleTo(self.window))
        self.assertGreaterEqual(canvas.width(), 120)
        for peer in canvas.tiles:
            rect = canvas.tile_rect(peer)
            with self.subTest(peer=peer):
                self.assertGreaterEqual(rect.left(), 0)
                self.assertGreaterEqual(rect.top(), 0)
                self.assertLessEqual(rect.right(), canvas.width())
                self.assertLessEqual(rect.bottom(), canvas.height())
        self.set_size(900)
        self.page_scroll("crossing")
        self.window._select_feature_capability("crossing-overview")
        self.settle()
        canvas = self.window.atlas_canvas
        self.assertTrue(canvas.isVisibleTo(self.window))
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QMouseEvent
        for peer in canvas.tiles:
            point = canvas.tile_rect(peer).center()
            self.app.sendEvent(canvas, QMouseEvent(QEvent.Type.MouseMove, point, point,
                               Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
            self.assertIn(canvas.labels[peer], canvas.toolTip())
            self.assertIn(canvas.labels[peer], canvas.accessibleDescription())
        self.window._select_feature_capability("crossing-ways")
        self.window.crossing_page.other_ways_button.setChecked(True)
        self.settle()
        for row in self.window.crossing_ledger.rows.values():
            self.assertTrue(row.isVisibleTo(self.window))
            self.assertGreaterEqual(row.jump.height(), row.jump.heightForWidth(row.jump.width()))

    def test_12_rail_ends_above_footer_at_minimum_height(self):
        self.enterContext(mock.patch.dict(tokens.MIN_WINDOW, windows=(480, 300)))
        self.window.setMinimumSize(*tokens.MIN_WINDOW["windows"])
        self.set_size(480, 300)
        sidebar = self.window.sidebar
        self.assertEqual(self.window.width(), 480)
        self.assertTrue(sidebar._rail)
        footer = sidebar.foot
        footer_version = sidebar.foot_version
        viewport = sidebar.navigation_scroll.viewport()
        footer_top = footer.mapTo(sidebar, QPoint()).y()
        version_top = footer_version.mapTo(sidebar, QPoint()).y()
        self.assertFalse(footer_version.isVisibleTo(sidebar))
        self.assertTrue(footer_version.text())
        self.assertLessEqual(viewport.mapTo(sidebar, QPoint()).y() + viewport.height(), footer_top)
        self.assertLessEqual(viewport.mapTo(sidebar, QPoint()).y() + viewport.height(), version_top)
        for key, child in sidebar._buttons.items():
            sidebar.select(key)
            self.settle()
            rect = child.rect()
            rect.moveTopLeft(child.mapTo(viewport, QPoint()))
            self.assertTrue(viewport.rect().contains(rect), (key, viewport.rect(), rect))
            self.assertLessEqual(child.mapTo(sidebar, QPoint()).y() + child.height(), footer_top)
            self.assertLessEqual(child.mapTo(sidebar, QPoint()).y() + child.height(), version_top)

    def test_13_full_document_background_is_opaque(self):
        import render_settings_layout as render
        page = self.page_scroll("design").widget()
        image = render.capture_document(page) if hasattr(render, "capture_document") else page.grab().toImage()
        self.assertEqual(image.pixelColor(0, 0).alpha(), 255)
        self.assertEqual(image.pixelColor(0, 0).name(), theme.colour("ground"))

    def test_14_picker_text_changes_fit_without_resizing_the_row(self):
        choice = QComboBox()
        choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        choice.setMinimumContentsLength(1)
        choice.addItems(["Display 1", "Large second display in the upstairs office", ""])
        row = widgets.FormRow(QLabel("Computer display assignment"), choice)
        row.setStyleSheet(theme.stylesheet())
        self.addCleanup(row.deleteLater)
        row.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        row.resize(480, 80)
        row.show()
        self.app.processEvents()
        for index in (0, 1, 0, 2):
            choice.setCurrentIndex(index)
            self.app.processEvents()
            self.assertEqual(row.width(), 480)
            self.assertTrue(row.rect().contains(choice.geometry().translated(choice.parentWidget().pos())))
            option = QStyleOptionComboBox()
            choice.initStyleOption(option)
            room = choice.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                QStyle.SubControl.SC_ComboBoxEditField, choice).width()
            self.assertGreaterEqual(room, choice.fontMetrics().horizontalAdvance(choice.currentText()))
        self.assertEqual(choice.minimumWidth(), 0)


if __name__ == "__main__":
    unittest.main()
