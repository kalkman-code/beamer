"""Control bounds and responsive rows in the application's actual typeface."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QAccessible, QAccessibleActionInterface, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QGraphicsBlurEffect, QGraphicsOpacityEffect, QLabel, QVBoxLayout, QWidget

import theme
import widgets


class LayoutPrimitivesTests(unittest.TestCase):
    def test_long_sidebar_page_title_stays_on_one_line_at_standard_width(self):
        button = widgets.PageButton("Keyboard & mouse")
        self.addCleanup(button.deleteLater)
        self.assertEqual(button.heightForWidth(176), 32)

    def test_action_button_reuses_wrapping_measurements_and_tracks_text_and_font(self):
        button = widgets.ActionButton('A complete action label that wraps in a narrow column')
        self.mount(button, 400)
        native_metrics = button.fontMetrics
        queries = []

        class MeasuredMetrics:
            def __init__(self):
                self.actual = native_metrics()

            def __eq__(self, other):
                return isinstance(other, MeasuredMetrics) and self.actual == other.actual

            def __getattr__(self, name):
                return getattr(self.actual, name)

            def boundingRect(self, *args):
                queries.append(args)
                return self.actual.boundingRect(*args)

        with mock.patch.object(button, 'fontMetrics', side_effect=MeasuredMetrics):
            expected = {width: button.heightForWidth(width) for width in (120, 180)}
            queries.clear()
            for _ in range(40):
                for width, height in expected.items():
                    self.assertEqual(button.heightForWidth(width), height)
            self.assertLessEqual(len(queries), 2, 'unchanged layout repeats native text wrapping')
            queries.clear()
            button.setText('A changed complete translated action label. ' * 4)
            changed = button.heightForWidth(120)
            self.assertGreater(changed, expected[120])
            self.assertGreater(len(queries), 0, 'text changes must remeasure wrapping')
            queries.clear()
            button.setFont(theme.font(21))
            self.assertGreater(button.heightForWidth(120), changed)
            self.assertGreater(len(queries), 0, 'font changes must remeasure wrapping')
            button.setMinimumHeight(700)
            self.assertGreaterEqual(button.heightForWidth(120), 700)
            button.setMinimumHeight(28)
            self.assertLess(button.heightForWidth(120), 700)
            button.setMaximumWidth(80)
            self.assertEqual(button.heightForWidth(180), button.heightForWidth(80))
            button.setMaximumWidth(240)
            self.assertLess(button.heightForWidth(180), button.heightForWidth(80))

    def test_switch_column_keeps_bound_controls_when_balanced(self):
        from list_rows import balance_switches

        checks = [QCheckBox(f"Group {index}") for index in range(5)]
        grid = QWidget()
        column = QVBoxLayout(grid)
        for check in checks:
            column.addWidget(check)
        view = QWidget()
        view.setMaximumWidth(1200)
        view.setProperty("balanced_setting_rows", True)
        layout = QVBoxLayout(view)
        layout.addWidget(grid)
        host = self.mount(view, 1440)
        original_width = grid.width()
        balance_switches(view)
        self.settle()
        self.assertEqual(grid.width(), original_width, "cell replacement must reflow without a resize")
        for width in (640, 900, 1440, 640, 1440):
            self.resize_host(host, width, host.height())
            with self.subTest(width=width):
                rows = grid.findChildren(widgets.FormRow)
                self.assertEqual({row.control for row in rows}, set(checks))
                for row in rows:
                    pill = row.holder
                    self.assertLessEqual(pill.width() - row.control.width(), 22)
                    self.assertLessEqual(pill.height() - row.control.height(), 12)
                    self.assertTrue(row.rect().contains(QRect(pill.mapTo(row, QPoint()), pill.size())))
                    self.assertTrue(grid.rect().contains(QRect(pill.mapTo(grid, QPoint()), pill.size())))
        called = []
        checks[-1].toggled.connect(called.append)
        checks[-1].click()
        self.assertEqual(called, [True])

    def test_pending_combo_fit_keeps_a_restored_controls_explicit_cap(self):
        combo = QComboBox()
        combo.addItem("Synthetic display with a long complete native caption")
        row = widgets.FormRow(widgets.label("Display", "body"), combo)
        view = QWidget()
        view.setProperty("balanced_setting_rows", True)
        layout = QVBoxLayout(view)
        layout.addWidget(row)
        self.mount(view, 620)
        combo.resize(max(1, combo.width() - 1), combo.height())
        restored_owner = QWidget()
        self.addCleanup(restored_owner.deleteLater)
        combo.setParent(restored_owner)
        combo.setMaximumWidth(180)
        self.settle()
        self.assertIs(combo.parentWidget(), restored_owner)
        self.assertEqual(combo.maximumWidth(), 180)

    def test_async_combo_names_reveal_a_complete_native_editor(self):
        import test_settings_layout_acceptance as acceptance
        combo = QComboBox()
        combo.addItem("Short")
        row = widgets.FormRow(widgets.label("Output device", "body"), combo)
        view = QWidget()
        view.setProperty("balanced_setting_rows", True)
        layout = QVBoxLayout(view)
        layout.addWidget(row)
        self.mount(view, 620)
        caption = "Synthetic office headphones"
        while combo.fontMetrics().horizontalAdvance(caption) < 280:
            caption += " device"
        combo.blockSignals(True)
        combo.addItem(caption)
        combo.setCurrentIndex(1)
        combo.blockSignals(False)
        self.settle()
        self.assertIsNotNone(row.holder.summary)
        self.assertEqual(row.holder.summary.text(), "Selected")
        self.assertEqual(row.holder.summary.toolTip(), caption)
        self.assertEqual(row.holder.summary.accessibleDescription(), caption)
        self.assertEqual((row.holder.width(), row.holder.height()), (264, 48))
        self.settle()
        self.assertTrue(combo.isVisible())
        self.assertIsInstance(row.holder.summary, QLabel)
        self.assertEqual(row.holder.summary.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertGreaterEqual(row.holder.summary.height(),
                                row.holder.summary.heightForWidth(row.holder.summary.width()))
        summary = row.holder.summary
        content = summary.contentsRect()
        painted = summary.fontMetrics().boundingRect(
            content, summary.alignment() | Qt.TextFlag.TextWordWrap, summary.text())
        self.assertTrue(content.contains(painted), (content, painted))
        acceptance.SettingsLayoutAcceptance.assert_combo_caption_fits(self, combo)

    def test_rich_pill_updates_its_value_when_retained_content_changes(self):
        editor = QWidget()
        editor.setMinimumHeight(60)
        content = QVBoxLayout(editor)
        value = QLabel("Initial value")
        value.setWordWrap(True)
        content.addWidget(value)
        state = {"value": "Initial value"}
        pill = widgets.SettingValuePill(editor, lambda: state["value"])
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.addWidget(pill)
        layout.addWidget(pill.details)
        self.mount(view, 400)
        self.assertEqual(pill.summary.text(), "Initial value")
        self.settle()
        self.assertTrue(editor.isVisible())
        self.assertIsInstance(pill.summary, QLabel)
        changed = "A changed retained value with complete text across several wrapped lines. " * 3
        state["value"] = "Changed value"
        value.setText(changed)
        self.settle()
        self.assertEqual(pill.summary.text(), "Changed value")
        self.assertTrue(editor.isVisible())
        self.assertEqual((pill.width(), pill.height()), (264, 48))
        self.assertGreaterEqual(value.height(), value.heightForWidth(value.width()))

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))
        cls.app.setStyleSheet(theme.stylesheet())

    def mount(self, view, width):
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        host.resize(width, 600)
        host.show()
        self.addCleanup(host.deleteLater)
        self.settle()
        return host

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def resize_host(self, host, width, height=600):
        host.resize(width, height)
        self.settle()
        if QApplication.platformName() == "wayland":
            # The compositor's late first configure can undo a client resize; ask until it holds.
            for _ in range(40):
                if host.width() == width:
                    break
                QTest.qWait(25)
                host.resize(width, height)
                self.settle()

    def test_segmented_group_keeps_its_cap_in_a_wide_parent(self):
        choice = widgets.Choice((("a", "Short"), ("b", "Normal"), ("c", "Long")), 3, "a")
        self.mount(choice.view, 880)
        self.assertLessEqual(choice.view.width(), 360)
        self.assertLessEqual(max(button.width() for button in choice._buttons.values()), 120)

    def test_resizing_choices_reuses_text_measurements_until_the_labels_change(self):
        choice = widgets.Choice((("a", "Short"), ("b", "Normal")), 2, "a")
        self.addCleanup(choice.view.deleteLater)
        original = choice.view.cell_width()
        with mock.patch.object(widgets, "QFontMetrics", wraps=widgets.QFontMetrics) as metrics:
            for width in range(160, 800):
                choice.view.cell_width()
            metrics.assert_not_called()
            choice._buttons["a"].setText("A much longer translated design option")
            self.assertGreater(choice.view.cell_width(), original)
            self.assertGreater(metrics.call_count, 0)

    def test_sidebar_footer_shows_packaged_build_above_website(self):
        sidebar = widgets.Sidebar([("design", "Design", "")], lambda _key: None,
                                 foot="Beamer 1.6.2\nBuild 12695\nWebsite")
        self.addCleanup(sidebar.deleteLater)
        sidebar.resize(176, 400)
        sidebar.set_window_width(900)
        self.assertEqual(sidebar.foot_version.text(), "Beamer 1.6.2\nBuild 12695")
        self.assertEqual(sidebar.foot.text(), "Website")
        self.assertEqual(sidebar.foot.accessibleName(), "Beamer 1.6.2, Build 12695, Website")
        self.assertFalse(sidebar.foot_version.isHidden())
        sidebar.set_window_width(600)
        self.assertTrue(sidebar.foot_version.isHidden())

    def test_sidebar_resize_only_restyles_when_its_layout_changes(self):
        sidebar = widgets.Sidebar([("design", "Design", "")], lambda _key: None,
                                 foot="Beamer 1.6.1\nWebsite")
        self.addCleanup(sidebar.deleteLater)
        self.assertEqual(sidebar.foot_version.text(), "Beamer 1.6.1")
        self.assertEqual(sidebar.foot.text(), "Website")
        sidebar.set_window_width(900)
        caption = sidebar._buttons["design"]
        self.assertEqual(sidebar.foot.text(), "Website")
        with mock.patch.object(theme, "repolish") as restyle:
            for width in range(900, 1024):
                sidebar.set_window_width(width)
            restyle.assert_not_called()
            expected = [mock.call(caption), mock.call(sidebar.foot)]
            for width, sidebar_width in ((700, 144), (600, 56)):
                with self.subTest(width=width):
                    restyle.reset_mock()
                    sidebar.set_window_width(width)
                    self.assertEqual(sidebar.width(), sidebar_width)
                    self.assertEqual(restyle.call_args_list, expected)
                    sidebar.set_window_width(width - 1)
                    self.assertEqual(restyle.call_args_list, expected)

    def test_segmented_group_reflows_without_eliding_essential_options(self):
        choice = widgets.Choice((("a", "Same shortcuts"), ("b", "Same positions"),
                                 ("c", "Mac keyboard layout")), 3, "a")
        host = self.mount(choice.view, 160)
        self.assertLessEqual(host.width(), 160)
        self.assertLessEqual(choice.view.width(), 160)
        buttons = list(choice._buttons.values())
        self.assertEqual(len({button.x() for button in buttons}), 1)
        self.assertEqual(len({button.y() for button in buttons}), 3)
        for button in buttons:
            self.assertEqual(button.displayed_text(), button.text())
            self.assertGreaterEqual(button.height(), 30)

    def test_long_switch_wraps_and_keeps_a_constant_track(self):
        switch = widgets.Switch("Hold this PC's edges while an app on it is full screen")
        host = self.mount(switch, 183)
        self.assertLessEqual(host.width(), 183)
        self.assertGreaterEqual(switch.height(), switch.fontMetrics().height() * 2)
        self.assertEqual(switch.TRACK.toTuple(), (36, 20))

    def test_segmented_height_includes_each_buttons_minimum_target(self):
        choice = widgets.Choice((("a", "System"), ("b", "Light"), ("c", "Dark")), 3, "a")
        self.mount(choice.view, 800)
        for width in (252, 180, 90, 252):
            with self.subTest(width=width):
                choice.view.resize(width, choice.view.heightForWidth(width))
                self.settle()
                for button in choice._buttons.values():
                    self.assertTrue(choice.view.rect().contains(button.geometry()),
                                    (choice.view.rect(), button.geometry()))

    def test_form_row_hugs_the_label_and_keeps_controls_on_the_trailing_edge(self):
        choice = widgets.Choice((("a", "Crossing"), ("b", "Shortcut and menu")), 2, "a")
        choice.set_width(240)
        row = widgets.FormRow(widgets.label("Style for", "key"), choice.view)
        host = self.mount(row, 627)
        host.layout().addStretch(1)
        self.settle()
        self.assertEqual(row.heading.width(), row.heading.fontMetrics().horizontalAdvance(row.heading.text()))
        self.assertGreaterEqual(choice.view.mapTo(row, choice.view.rect().topLeft()).x(), row.heading.width() + 16)
        self.assertGreaterEqual(row.height(), choice.view.heightForWidth(choice.view.width()))
        for width in (183, 528, 627, 848, 183, 627):
            self.resize_host(host, width)
            point = choice.view.mapTo(row, choice.view.rect().topLeft())
            required = row.heading.fontMetrics().horizontalAdvance(row.heading.text()) + min(252, choice.view.sizeHint().width()) + 16
            if width >= required:
                self.assertGreaterEqual(point.x(), row.heading.width() + 16)
                self.assertEqual(point.x() + choice.view.width(), row.width())
                self.assertGreaterEqual(row.height(), choice.view.sizeHint().height())
            else:
                self.assertEqual(point.x(), 0)
                self.assertGreaterEqual(point.y(), row.heading.height() + 8)

    def test_sidebar_response_time_has_connected_pending_and_disconnected_states(self):
        sidebar = widgets.Sidebar([("home", "Home", "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)

        sidebar.set_link("signal", "Connected", response_time_ms=None, connected=True)
        self.assertEqual(sidebar.response_time.text(), "Response: —")
        self.assertEqual(sidebar.response_time.accessibleName(), "Response time: no fresh measurement")

        sidebar.set_link("signal", "Connected", response_time_ms=24, connected=True)
        self.assertEqual(sidebar.response_time.text(), "Response: 24 ms")
        self.assertEqual(sidebar.response_time.accessibleName(), "Response time: 24 ms")

        sidebar.set_link("quiet", "Disconnected", response_time_ms=24, connected=False)
        self.assertFalse(sidebar.response_time.isVisible())
        self.assertEqual(sidebar.response_time.text(), "")

    def test_readiness_dot_and_receiver_error_explain_the_next_step(self):
        sidebar = widgets.Sidebar([("readiness", "Readiness", "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)
        sidebar.set_dots({"readiness": "fault"})
        self.assertIn("Open this page to see why", sidebar._buttons["readiness"].toolTip())
        detail = "Another Beamer copy controls input on this PC."
        sidebar.set_link("fault", "Error", detail=detail)
        self.assertEqual(sidebar.link_peer.toolTip(), detail)

    def test_sidebar_response_time_fits_the_full_sidebar_at_its_minimum_width(self):
        sidebar = widgets.Sidebar([("home", "Home", "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)
        sidebar.set_link("signal", "Connected", "A machine with a long name", response_time_ms=3000, connected=True)
        sidebar.set_window_width(640)
        host = self.mount(sidebar, 640)
        response = sidebar.response_time
        for width in (640, 679, 639, 640):
            with self.subTest(width=width):
                self.resize_host(host, width, host.height())
                sidebar.set_window_width(width)
                self.settle()
                if width == 639:
                    self.assertFalse(response.isVisible())
                    continue
                self.assertTrue(response.isVisible())
                self.assertEqual(response.text(), "3000 ms")
                self.assertLessEqual(response.fontMetrics().horizontalAdvance(response.text()), response.width())
                self.assertTrue(sidebar.rect().contains(response.geometry()))

    def test_sidebar_response_time_keeps_the_value_and_unit_visible_in_the_rail(self):
        sidebar = widgets.Sidebar([("home", "Home", "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)
        sidebar.set_window_width(640)
        self.mount(sidebar, 640)
        sidebar.set_link("signal", "Connected", "Bee", response_time_ms=3000, connected=True)
        self.settle()
        self.assertTrue(sidebar.response_time.isVisible())
        self.assertEqual(sidebar.response_time.text(), "3000 ms")
        self.assertEqual(sidebar.response_time.accessibleName(), "Response time to Bee: 3000 ms")
        self.assertLessEqual(sidebar.response_time.fontMetrics().horizontalAdvance(sidebar.response_time.text()),
                             sidebar.response_time.width())

    def test_sidebar_peer_name_wraps_without_covering_response_time(self):
        sidebar = widgets.Sidebar([("home", "Home", "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)
        sidebar.set_window_width(900)
        self.mount(sidebar, 900)

        sidebar.set_link("signal", "Connected", "Gaming-PC", response_time_ms=24, connected=True)
        self.settle()
        self.assertFalse(sidebar.link_peer.font().fixedPitch())
        self.assertEqual(sidebar.link_peer.text(), "Gaming-PC")
        short_header_height = sidebar.link_header.height()
        short_image = sidebar.link_peer.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)

        thirty_char_name = "Studio MacBook Pro (14-inch)!!"
        self.assertEqual(len(thirty_char_name), 30)
        sidebar.set_link("signal", "Connected", thirty_char_name, response_time_ms=24, connected=True)
        self.settle()
        displayed = sidebar.link_peer.text()
        self.assertIn("\n", displayed)
        self.assertNotIn("…", displayed)
        self.assertEqual(displayed.replace("\n", ""), thirty_char_name)
        metrics = sidebar.link_peer.fontMetrics()
        self.assertLessEqual(max(metrics.horizontalAdvance(line) for line in displayed.splitlines()),
                             sidebar.link_peer.contentsRect().width())
        self.assertEqual(sidebar.link_peer.toolTip(), thirty_char_name)
        self.assertEqual(sidebar.link_peer.accessibleName(), thirty_char_name)
        self.assertGreater(sidebar.link_header.height(), short_header_height)
        self.assertLessEqual(sidebar.link_header.geometry().bottom(), sidebar.response_time.geometry().top())

        long_name = "Studio Primary Production MacBook Pro (16-inch, Late 2026, Studio Display)"
        sidebar.set_link("signal", "Connected", long_name, response_time_ms=24, connected=True)
        self.settle()
        long_image = sidebar.link_peer.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        self.assertEqual(sidebar.link_peer.text().replace("\n", ""), long_name)
        self.assertGreater(sidebar.link_header.height(), short_header_height)
        self.assertGreater(long_image.height(), short_image.height())
        background = long_image.pixelColor(0, 0)
        ink_rows = [y for y in range(long_image.height()) if any(
            max(abs(long_image.pixelColor(x, y).red() - background.red()),
                abs(long_image.pixelColor(x, y).green() - background.green()),
                abs(long_image.pixelColor(x, y).blue() - background.blue())) > 12
            for x in range(long_image.width()))]
        self.assertGreater(len(ink_rows), 0)
        self.assertEqual(sidebar.link_peer.toolTip(), long_name)
        self.assertEqual(sidebar.link_peer.accessibleName(), long_name)
        self.assertLessEqual(sidebar.link_header.geometry().bottom(), sidebar.response_time.geometry().top())

    def test_capped_segments_grow_together_to_keep_full_option_text(self):
        choice = widgets.Choice((("a", "Crossing"), ("b", "Shortcut and menu")), 2, "a")
        choice.set_width(240)
        self.mount(choice.view, 627)
        buttons = list(choice._buttons.values())
        self.assertEqual(len({button.height() for button in buttons}), 1)
        for button in buttons:
            self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))

    def test_style_tiles_expose_checked_state_and_accessible_activation(self):
        choice = widgets.ChoiceTiles(
            [(key, key, "Quiet", QWidget()) for key in ("a", "b", "c")], "a", responsive=True)
        self.mount(choice.view, 848)
        chosen = QAccessible.queryAccessibleInterface(choice.tile("a"))
        other = QAccessible.queryAccessibleInterface(choice.tile("b"))
        self.assertTrue(chosen.state().checked)
        self.assertFalse(other.state().checked)
        self.assertIn(QAccessibleActionInterface.pressAction(), other.actionInterface().actionNames())
        other.actionInterface().doAction(QAccessibleActionInterface.pressAction())
        for _ in range(60):
            if choice.value == "b":
                break
            QTest.qWait(50)
        self.assertEqual(choice.value, "b")
        self.assertTrue(other.state().checked)
        self.assertFalse(chosen.state().checked)

    def test_set_enabled_on_every_refresh_tick_leaves_no_orphaned_effects(self):
        choice = widgets.ChoiceTiles(
            [(key, key, "Quiet", QWidget()) for key in ("a", "b")], "a", responsive=True)
        # The effect is built with the view, switched off (so the view paints undimmed), not at
        # the first dim: that first dim runs in a click or refresh slot, where building a QObject
        # can meet a stale PySide 6.12 wrapper at a recycled address (08-12-2026).
        prepared = choice.view.graphicsEffect()
        self.assertIsInstance(prepared, QGraphicsOpacityEffect)
        self.assertFalse(prepared.isEnabled())
        for _ in range(500):
            choice.set_enabled(True)
        self.assertEqual(len(choice.view.findChildren(QGraphicsOpacityEffect)), 1)
        self.assertIs(choice.view.graphicsEffect(), prepared)
        self.assertFalse(prepared.isEnabled())
        for _ in range(500):
            choice.set_enabled(False)
        self.assertEqual(len(choice.view.findChildren(QGraphicsOpacityEffect)), 1)
        self.assertIs(choice.view.graphicsEffect(), prepared)
        self.assertEqual(choice.view.graphicsEffect().opacity(), 0.45)
        self.assertTrue(choice.view.graphicsEffect().isEnabled())
        choice.set_enabled(True)
        # Switched off, not deleted: the view paints undimmed and keeps the one effect.
        self.assertFalse(choice.view.graphicsEffect().isEnabled())
        self.assertEqual(len(choice.view.findChildren(QGraphicsOpacityEffect)), 1)
        self.assertTrue(all(tile.isEnabled() for tile in choice._tiles.values()))

    def test_dimming_on_and_off_reuses_one_effect_for_the_views_life(self):
        """Every undim once deleted the effect and every dim built a new one; that churn of C++
        effects at recycled addresses is what PySide's wrapper lookup tripped on at 13:30
        (QGraphicsOpacityEffect init -> retrieveMetaObject null)."""
        view = QWidget()
        widgets.set_dimmed(view, True)
        effect = view.graphicsEffect()
        for _ in range(300):
            widgets.set_dimmed(view, False)
            self.assertIs(view.graphicsEffect(), effect)
            self.assertFalse(effect.isEnabled())
            widgets.set_dimmed(view, True)
            self.assertIs(view.graphicsEffect(), effect)
            self.assertTrue(effect.isEnabled())
        self.assertEqual(effect.opacity(), 0.45)
        self.assertEqual(len(view.findChildren(QGraphicsOpacityEffect)), 1)

    def test_a_prepared_view_is_dimmed_without_building_an_effect(self):
        view = QWidget()
        widgets.prepare_dim(view)
        effect = view.graphicsEffect()
        self.assertFalse(effect.isEnabled(), "prepared, the view paints undimmed")
        widgets.prepare_dim(view)
        self.assertIs(view.graphicsEffect(), effect)
        widgets.set_dimmed(view, True)
        self.assertIs(view.graphicsEffect(), effect)
        self.assertTrue(effect.isEnabled())
        self.assertEqual(effect.opacity(), 0.45)

    def test_dimming_a_deleted_view_does_nothing(self):
        from shiboken6 import delete
        view = QWidget()
        widgets.set_dimmed(view, True)
        delete(view)
        widgets.set_dimmed(view, False)
        widgets.set_dimmed(view, True)
        gone = widgets.ChoiceTiles([(key, key, "Quiet", QWidget()) for key in ("a", "b")], "a")
        delete(gone.view)
        widgets.set_dimmed(gone.view, True)

    def test_a_motion_fade_borrows_a_switched_off_dim_and_hands_it_back(self):
        """Replacing the dim deleted it, and the next dim built a new effect inside a slot."""
        import motion
        view = QWidget()
        widgets.set_dimmed(view, True)
        dim = view.graphicsEffect()
        self.assertIsNone(motion._fade_of(view), "a live dim is never mistaken for a fade")
        widgets.set_dimmed(view, False)
        fade = motion._fade_of(view)
        self.assertIs(fade, dim, "the fade borrows the dim effect instead of replacing it")
        self.assertTrue(motion.is_fade(fade))
        self.assertTrue(fade.isEnabled())
        self.assertEqual(fade.opacity(), 1.0)
        self.assertIs(motion._fade_of(view), fade)
        widgets.set_dimmed(view, False)
        self.assertIs(view.graphicsEffect(), fade, "undimming leaves motion's fade to motion")
        self.assertTrue(fade.isEnabled())
        motion._drop_fade(view)
        self.assertIs(view.graphicsEffect(), dim, "handed back, not deleted")
        self.assertFalse(dim.isEnabled())
        self.assertFalse(motion.is_fade(dim))
        widgets.set_dimmed(view, True)
        self.assertIs(view.graphicsEffect(), dim)
        self.assertEqual(view.graphicsEffect().opacity(), 0.45)
        self.assertEqual(len(view.findChildren(QGraphicsOpacityEffect)), 1)

    def test_every_dimmable_choice_builds_its_effect_with_the_view(self):
        for choice in (widgets.Choice([("a", "A"), ("b", "B")], 2, "a"),
                       widgets.ChoiceTiles([(key, key, "Quiet", QWidget()) for key in ("a", "b")], "a")):
            effect = choice.view.graphicsEffect()
            self.assertIsInstance(effect, QGraphicsOpacityEffect)
            self.assertFalse(effect.isEnabled())
            choice.set_enabled(False)
            self.assertIs(choice.view.graphicsEffect(), effect)
            self.assertTrue(effect.isEnabled())

    def test_disabling_replaces_a_foreign_effect_with_the_fade(self):
        choice = widgets.ChoiceTiles(
            [(key, key, "Quiet", QWidget()) for key in ("a", "b")], "a", responsive=True)
        other = QGraphicsOpacityEffect(choice.view)
        other.setOpacity(0.8)
        choice.view.setGraphicsEffect(other)
        choice.set_enabled(False)
        self.assertIsInstance(choice.view.graphicsEffect(), QGraphicsOpacityEffect)
        self.assertEqual(choice.view.graphicsEffect().opacity(), 0.45)
        choice.view.setGraphicsEffect(QGraphicsBlurEffect(choice.view))
        choice.set_enabled(False)
        self.assertIsInstance(choice.view.graphicsEffect(), QGraphicsOpacityEffect)
        self.assertEqual(choice.view.graphicsEffect().opacity(), 0.45)

    def test_family_rows_distribute_rounding_remainder_to_the_final_edge(self):
        choice = widgets.ChoiceTiles(
            [(key, key, "Quiet", QWidget()) for key in ("a", "b", "c")], "a", responsive=True)
        self.mount(choice.view, 848)
        tiles = list(choice._tiles.values())
        self.assertEqual(tiles[0].x(), 0)
        self.assertEqual(tiles[-1].x() + tiles[-1].width(), choice.view.width())
        self.assertLessEqual(max(tile.width() for tile in tiles) - min(tile.width() for tile in tiles), 1)

    def test_accessible_toggle_keeps_one_style_selected_and_notifies_once(self):
        changes = []
        choice = widgets.ChoiceTiles(
            [(key, key, "Quiet", QWidget()) for key in ("a", "b", "c")],
            "a", on_change=changes.append, responsive=True)
        self.mount(choice.view, 848)
        other = QAccessible.queryAccessibleInterface(choice.tile("b"))
        other.actionInterface().doAction(QAccessibleActionInterface.toggleAction())
        self.assertEqual(choice.value, "b")
        self.assertEqual([tile.isChecked() for tile in choice._tiles.values()], [False, True, False])
        self.assertEqual(changes, ["b"])
        other.actionInterface().doAction(QAccessibleActionInterface.toggleAction())
        self.assertTrue(choice.tile("b").isChecked())
        self.assertEqual(changes, ["b"])
        choice.set_value("c")
        self.assertEqual(changes, ["b"])

    def test_accessible_colour_toggle_notifies_and_programmatic_change_stays_silent(self):
        changes = []
        choice = widgets.SwatchGroups(
            [("Mono", [(key, key, ["#ffffff", "#888888"]) for key in ("a", "b", "c")])],
            "a", on_change=changes.append)
        self.mount(choice.view, 848)
        other = QAccessible.queryAccessibleInterface(choice._swatches["b"])
        other.actionInterface().doAction(QAccessibleActionInterface.toggleAction())
        self.assertEqual(choice.value, "b")
        self.assertEqual(changes, ["b"])
        choice.set_value("c")
        self.assertEqual(choice.value, "c")
        self.assertEqual(changes, ["b"])

    def test_corrected_breakpoints_settle_identically_in_both_resize_directions(self):
        for kind, count in (("style", 3), ("colour", 5)):
            view = widgets._FamilyChoices(kind)
            for _ in range(count):
                cell = QWidget() if kind == "colour" else widgets._Tile(lambda: None)
                if kind == "style":
                    QVBoxLayout(cell).addWidget(QWidget())
                view.add_cell(cell)
            host = self.mount(view, 848)
            captured = {}
            widths = (399, 400, 401, 599, 600, 601, 879, 880, 881)
            for outer in (*widths, *reversed(widths)):
                self.resize_host(host, outer - 32)
                expected = ((3 if outer >= 600 else 2 if outer >= 400 else 1) if kind == "style"
                            else (5 if outer >= 600 else 3 if outer >= 400 else 2))
                self.assertEqual(sum(cell.y() == 0 for cell in view.cells), expected)
                geometry = tuple(cell.geometry().getRect() for cell in view.cells)
                self.settle()
                self.assertEqual(geometry, tuple(cell.geometry().getRect() for cell in view.cells))
                if outer in captured:
                    self.assertEqual(geometry, captured[outer])
                captured[outer] = geometry
        sidebar = widgets.Sidebar([("features", "Keyboard & mouse", ""), ("other", "Other", "")],
                                  lambda key: None)
        self.addCleanup(sidebar.deleteLater)
        self.mount(sidebar, 900)
        widths = (639, 640, 641, 679, 680, 681, 799, 800, 801)
        for width in (*widths, *reversed(widths)):
            sidebar.set_window_width(width)
            self.settle()
            self.assertEqual(sidebar.width(), 56 if width < 680 else 144 if width < 800 else 176)
            if width >= 680:
                button = sidebar._buttons["features"]
                caption = button._caption_layout(button._text_rect().width())
                self.assertEqual(caption.text(), button.text())
                self.assertEqual(caption.lineCount(), 1)
        row = widgets.FormRow(widgets.label("Licence or sharing terms (required)", "key"),
                              widgets.ActionButton("Save this item"))
        host = self.mount(row, 848)
        required = row.heading.fontMetrics().horizontalAdvance(row.heading.text()) + min(252, row.control.sizeHint().width()) + 16
        for width in (200, required - 1, required, required + 1, required, required - 1, 200, required):
            self.resize_host(host, width)
            self.assertEqual(row._box.direction(), QVBoxLayout.Direction.LeftToRight
                             if width >= required else QVBoxLayout.Direction.TopToBottom)


if __name__ == "__main__":
    unittest.main()
