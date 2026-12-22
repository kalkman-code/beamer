"""Offscreen Qt tests for the custom colour editor Stops and Angle spinboxes across text sizes."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT / "win_app" / "tests", ROOT / "win_app", ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QRect, Qt
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import (
        QApplication, QHBoxLayout, QProxyStyle, QStyle, QStyleOptionFrame,
        QStyleOptionSpinBox, QWidget,
    )
    import app_config
    import colour_choice
    import kvm_bridge_win as kvm
    import theme
    from core import protocol, ui_font, ui_text_size
    from core.tests import responder_harness
    from phone_features_fixture import phone_features
    from test_settings_layout_acceptance import SyntheticWindow
except ImportError:
    theme = None


if theme is not None:
    class _WideButtonsSpinStyle(QProxyStyle):
        """Simulate Windows 11 side-by-side spin buttons whose width grows with control height."""

        def subControlRect(self, cc, opt, sc, widget=None):
            if cc == QStyle.ComplexControl.CC_SpinBox:
                rect = opt.rect
                frame = 2
                btn_w = max(20, rect.height() - 2)
                buttons_total = 2 * btn_w
                if sc == QStyle.SubControl.SC_SpinBoxEditField:
                    return QRect(
                        rect.left() + frame,
                        rect.top() + frame,
                        max(0, rect.width() - 2 * frame - buttons_total),
                        max(0, rect.height() - 2 * frame),
                    )
                if sc == QStyle.SubControl.SC_SpinBoxUp:
                    return QRect(rect.right() - frame - buttons_total + 1, rect.top() + frame, btn_w, max(0, rect.height() - 2 * frame))
                if sc == QStyle.SubControl.SC_SpinBoxDown:
                    return QRect(rect.right() - frame - btn_w + 1, rect.top() + frame, btn_w, max(0, rect.height() - 2 * frame))
            return super().subControlRect(cc, opt, sc, widget)
else:
    _WideButtonsSpinStyle = None


def _line_edit_style_margins(line_edit):
    opt = QStyleOptionFrame()
    line_edit.initStyleOption(opt)
    opt.rect = QRect(0, 0, 200, 100)
    se = line_edit.style().subElementRect(QStyle.SubElement.SE_LineEditContents, opt, line_edit)
    tm = line_edit.textMargins()
    return (
        max(0, 200 - se.width()) + tm.left() + tm.right(),
        max(0, 100 - se.height()) + tm.top() + tm.bottom(),
    )


def _assert_spinbox_fits(case: unittest.TestCase, spin, widest: str, label: str) -> None:
    line_edit = spin.lineEdit()
    case.assertIsNotNone(line_edit, f"{label}: spinbox must have a lineEdit")
    metrics = QFontMetrics(line_edit.font())
    text_width = metrics.horizontalAdvance(widest)
    text_height = metrics.height()

    le_margin_w, le_margin_h = _line_edit_style_margins(line_edit)
    le_contents = line_edit.contentsRect()
    fopt = QStyleOptionFrame()
    line_edit.initStyleOption(fopt)
    se_rect = line_edit.style().subElementRect(QStyle.SubElement.SE_LineEditContents, fopt, line_edit)

    sopt = QStyleOptionSpinBox()
    spin.initStyleOption(sopt)
    edit_field = spin.style().subControlRect(
        QStyle.ComplexControl.CC_SpinBox, sopt, QStyle.SubControl.SC_SpinBoxEditField, spin)
    chrome_w = max(0, spin.contentsRect().width() - edit_field.width())

    case.assertLessEqual(
        text_width + le_margin_w,
        le_contents.width(),
        f"{label}: {widest!r} advance {text_width} + margins {le_margin_w} > lineEdit contentsRect width {le_contents.width()} (spin={spin.size().toTuple()})",
    )
    case.assertLessEqual(
        text_width,
        se_rect.width(),
        f"{label}: {widest!r} advance {text_width} > SE_LineEditContents width {se_rect.width()} (spin={spin.size().toTuple()})",
    )
    case.assertLessEqual(
        text_width + le_margin_w + chrome_w,
        spin.contentsRect().width(),
        f"{label}: {widest!r} + margins + chrome ({text_width + le_margin_w + chrome_w}) > spin contentsRect width {spin.contentsRect().width()}",
    )
    case.assertLessEqual(
        text_height + le_margin_h,
        le_contents.height(),
        f"{label}: font height {text_height} + margins {le_margin_h} > lineEdit contentsRect height {le_contents.height()} (spin={spin.size().toTuple()})",
    )
    case.assertLessEqual(
        text_height,
        se_rect.height(),
        f"{label}: font height {text_height} > SE_LineEditContents height {se_rect.height()} (spin={spin.size().toTuple()})",
    )


@unittest.skipIf(theme is None, "PySide6 is not installed")
class CustomColourSpinboxTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.app = QApplication.instance() or QApplication([])
        self.addCleanup(self._reset)
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm.capture_win.Hooks, "start", side_effect=AssertionError))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-custom-spin-")))
        self.port = responder_harness.free_port()

    def _reset(self):
        theme.init_fonts("default")
        theme.apply_ui_text("default", "standard")
        self.app.setFont(theme.font(theme.TYPE["body"]))

    def _settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def _window(self, font_choice: str = "default", text_size: str = "standard", width: int = 1040, height: int = 820):
        self._reset()
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(
            port=self.port,
            check_updates=False,
            ui_font=font_choice,
            ui_text_size=text_size,
            appearance="dark",
        )
        path = self.folder / f"settings-{font_choice}-{text_size}-{len(list(self.folder.iterdir()))}.json"
        app_config.write_settings(path, settings)
        window = SyntheticWindow(path, input_controller_available=False)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(width, height)
        window.show()
        self._settle()
        window._select_page("design")
        window._open_custom_colour()
        window.custom_colour_mode._buttons["gradient"].click()
        window.custom_colour_count.setValue(4)
        window.custom_colour_angle.setValue(45)
        self._settle()
        self.addCleanup(self._close, window)
        return window

    def _close(self, window):
        window.server.stop()
        if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
            window.beam_endpoint.runtime.close()
        window.close()
        window.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_custom_colour_spinboxes_fit_and_grow_across_all_text_sizes_live(self):
        window = self._window("default", "standard")
        count_heights = {}
        angle_heights = {}
        row_heights = {}

        for size_key in ui_text_size.CHOICES:
            with self.subTest(text_size=size_key):
                theme.apply_ui_text("default", size_key)
                self._settle()
                _assert_spinbox_fits(self, window.custom_colour_count, "8", f"count/{size_key}")
                _assert_spinbox_fits(self, window.custom_colour_angle, "359°", f"angle/{size_key}")
                _assert_spinbox_fits(
                    self, window.custom_colour_angle, window.custom_colour_angle.widest_text(),
                    f"angle-widest/{size_key}")
                count_heights[size_key] = window.custom_colour_count.height()
                angle_heights[size_key] = window.custom_colour_angle.height()
                row_heights[size_key] = window.custom_colour_shape_row.height()
                self.assertGreaterEqual(row_heights[size_key], count_heights[size_key])
                self.assertGreaterEqual(row_heights[size_key], angle_heights[size_key])

        self.assertLess(count_heights["standard"], count_heights["large"])
        self.assertLess(count_heights["large"], count_heights["larger"])
        self.assertLess(angle_heights["standard"], angle_heights["large"])
        self.assertLess(angle_heights["large"], angle_heights["larger"])
        self.assertLess(row_heights["standard"], row_heights["large"])
        self.assertLess(row_heights["large"], row_heights["larger"])

    def test_custom_colour_spinboxes_fit_across_fonts_and_sizes(self):
        # Verify all font x text-size combinations on live switches plus fresh starts at XL.
        window = self._window("default", "standard")
        for font_choice in ui_font.CHOICES:
            for size_key in ui_text_size.CHOICES:
                with self.subTest(mode="live", font=font_choice, text_size=size_key):
                    theme.apply_ui_text(font_choice, size_key)
                    self._settle()
                    _assert_spinbox_fits(self, window.custom_colour_count, "8", f"live/count/{font_choice}/{size_key}")
                    _assert_spinbox_fits(self, window.custom_colour_angle, "359°", f"live/angle/{font_choice}/{size_key}")
        for font_choice in ("default", "readable"):
            with self.subTest(mode="fresh", font=font_choice, text_size="larger"):
                fresh = self._window(font_choice, "larger")
                _assert_spinbox_fits(self, fresh.custom_colour_count, "8", f"fresh/count/{font_choice}/larger")
                _assert_spinbox_fits(self, fresh.custom_colour_angle, "359°", f"fresh/angle/{font_choice}/larger")

    def test_fitted_spinboxes_fit_under_wide_side_by_side_buttons_style(self):
        # Exercises the exact Windows 11 failure mode (side-by-side spin buttons growing with height)
        # even when tests run under Fusion on macOS or Linux.
        host = QWidget()
        layout = QHBoxLayout(host)
        count = colour_choice.FittedSpinBox()
        count.setRange(2, 8)
        count.setValue(4)
        angle = colour_choice.FittedSpinBox()
        angle.setRange(0, 359)
        angle.setSuffix("°")
        angle.setValue(45)
        proxy = _WideButtonsSpinStyle()
        count.setStyle(proxy)
        angle.setStyle(proxy)
        layout.addWidget(count)
        layout.addWidget(angle)
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        host.resize(400, 120)
        host.show()

        def cleanup():
            host.close()
            host.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(cleanup)

        widths = {}
        heights = {}
        for size_key in ui_text_size.CHOICES:
            with self.subTest(text_size=size_key):
                theme.apply_ui_text("default", size_key)
                self._settle()
                _assert_spinbox_fits(self, count, "8", f"win11-proxy/count/{size_key}")
                _assert_spinbox_fits(self, angle, "359°", f"win11-proxy/angle/{size_key}")
                widths[size_key] = angle.width()
                heights[size_key] = angle.height()

        self.assertLess(widths["standard"], widths["large"])
        self.assertLess(widths["large"], widths["larger"])
        self.assertLess(heights["standard"], heights["large"])
        self.assertLess(heights["large"], heights["larger"])

    def test_gradient_shape_row_wraps_cleanly_when_column_is_narrow(self):
        window = self._window("default", "larger")
        row = window.custom_colour_shape_row
        self.assertFalse(row._stacked)
        row.setFixedWidth(max(120, row.needed_width() - 40))
        self._settle()
        self.assertTrue(row._stacked)
        self.assertGreater(
            window.custom_colour_angle_row.y(),
            window.custom_colour_count_row.y(),
        )
        _assert_spinbox_fits(self, window.custom_colour_count, "8", "narrow/count")
        _assert_spinbox_fits(self, window.custom_colour_angle, "359°", "narrow/angle")


if __name__ == "__main__":
    unittest.main()
