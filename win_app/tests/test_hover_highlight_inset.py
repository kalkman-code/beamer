"""Qt controls paint inset hover, press and focus highlights without wrapping text tightly."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(ROOT / "win_app" / "tests"))

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QEnterEvent, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QStyle, QStyleOptionButton

import highlight_style
import test_qtport_pages as fixture
import theme
import tokens
import widgets
from qt_pointer import move_pointer


def _render_paint_state(button, state):
    image = QImage(button.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor(theme.colour("panel")))
    painter = QPainter(image)
    try:
        highlight_style.paint(painter, button, state)
    finally:
        painter.end()
    return image


def _styled_button_paint(button, state_flags):
    option = QStyleOptionButton()
    button.initStyleOption(option)
    option.text = ""
    option.state = QStyle.StateFlag.State_Enabled | state_flags
    if button.isChecked():
        option.state |= QStyle.StateFlag.State_On
    image = QImage(button.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor(theme.colour("panel")))
    painter = QPainter(image)
    try:
        button.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, button)
    finally:
        painter.end()
    content = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
    return image, content


class HighlightStyleUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.previous_stylesheet = self.app.styleSheet()
        self.previous_dark = theme.is_dark()
        self.addCleanup(self._restore_theme)

    def _restore_theme(self):
        theme.set_dark(self.previous_dark)
        self.app.setStyleSheet(self.previous_stylesheet)

    def test_shared_frame_uses_the_same_inset_on_every_side(self):
        content = QRectF(2, 3, 100, 60)
        highlight = highlight_style.frame(content)
        inset = highlight_style.INSET
        self.assertEqual(highlight.left() - content.left(), inset)
        self.assertEqual(highlight.top() - content.top(), inset)
        self.assertEqual(content.right() - highlight.right(), inset)
        self.assertEqual(content.bottom() - highlight.bottom(), inset)
        horizontal, vertical = tokens.STATE_PADDING
        padded = highlight_style.content_rect(content)
        self.assertEqual(padded.left() - content.left(), horizontal)
        self.assertEqual(padded.top() - content.top(), vertical)
        self.assertEqual(content.right() - padded.right(), horizontal)
        self.assertEqual(content.bottom() - padded.bottom(), vertical)

    def test_paint_keeps_keyboard_focus_distinct_on_selected_ink_controls(self):
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            ink_2 = QColor(theme.colour("ink_2"))
            ink_3 = QColor(theme.colour("ink_3"))
            for vernier, checkable in (("primary", False), ("live", False),
                                       ("choice", True), ("map_action", True)):
                with self.subTest(dark=dark, vernier=vernier):
                    button = QPushButton("Action")
                    button.setProperty("vernier", vernier)
                    button.resize(120, 36)
                    if checkable:
                        button.setCheckable(True)
                        button.setChecked(True)
                    self.assertTrue(highlight_style.on_ink_fill(button))

                    selected = _render_paint_state(button, "selected")
                    focused = _render_paint_state(button, "focus")
                    hovered = _render_paint_state(button, "hover")
                    pressed = _render_paint_state(button, "pressed")

                    edge_x = button.width() // 2
                    edge_y = highlight_style.INSET
                    centre_y = button.height() // 2
                    panel = QColor(theme.colour("panel"))
                    ink = QColor(theme.colour("ink"))
                    self.assertEqual(selected.pixelColor(edge_x, centre_y), ink)
                    self.assertEqual(selected.pixelColor(edge_x, edge_y), ink)
                    expected_focus = QImage(button.size(), QImage.Format.Format_ARGB32)
                    expected_focus.fill(panel)
                    painter = QPainter(expected_focus)
                    try:
                        highlight_style.paint_rect(painter, button.rect(), "focus", radius=4,
                                                   fill=False, outline="signal",
                                                   inset=highlight_style.INSET, pen_width=1)
                    finally:
                        painter.end()
                    self.assertNotEqual(focused.pixelColor(edge_x, edge_y), panel)
                    self.assertNotEqual(focused.pixelColor(edge_x, edge_y), ink)
                    self.assertEqual(focused.pixelColor(edge_x, edge_y),
                                     expected_focus.pixelColor(edge_x, edge_y))
                    self.assertEqual(hovered.pixelColor(edge_x, centre_y), ink_2)
                    self.assertEqual(pressed.pixelColor(edge_x, centre_y), ink_3)
                    self.assertEqual(len({color.name() for color in (
                        selected.pixelColor(edge_x, centre_y),
                        hovered.pixelColor(edge_x, centre_y),
                        pressed.pixelColor(edge_x, centre_y),
                    )}), 3)
                    button.deleteLater()

    def test_primary_and_choice_buttons_keep_distinct_states_and_padded_content(self):
        flags = QStyle.StateFlag
        horizontal, vertical = tokens.STATE_PADDING
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for vernier, checked in (("primary", False), ("choice", False), ("choice", True)):
                with self.subTest(dark=dark, vernier=vernier, checked=checked):
                    button = QPushButton("Pair now")
                    button.setProperty("vernier", vernier)
                    button.setProperty("keyboard_ring", True)
                    button.setCheckable(vernier == "choice")
                    button.setChecked(checked)
                    button.resize(140, 36)
                    button.ensurePolished()

                    rest_img, rest_content = _styled_button_paint(button, flags.State_Raised)
                    hover_img, _ = _styled_button_paint(button, flags.State_Raised | flags.State_MouseOver)
                    press_img, _ = _styled_button_paint(button, flags.State_Sunken | flags.State_MouseOver)
                    focus_img, _ = _styled_button_paint(button, flags.State_Raised | flags.State_HasFocus)

                    self.assertGreaterEqual(rest_content.left(), horizontal)
                    self.assertGreaterEqual(rest_content.top(), vertical)
                    self.assertGreaterEqual(button.rect().right() - rest_content.right(), horizontal)
                    self.assertGreaterEqual(button.rect().bottom() - rest_content.bottom(), vertical)

                    x = button.width() // 2
                    fills = {img.pixelColor(x, 6).name() for img in (rest_img, hover_img, press_img)}
                    self.assertEqual(len(fills), 3, fills)
                    self.assertEqual(focus_img.pixelColor(x, 0).name(), theme.colour("signal"))
                    self.assertNotEqual(rest_img.pixelColor(x, 0).name(), theme.colour("signal"))
                    button.deleteLater()


class InteractionHighlightInsetTests(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_combo_popup_reserves_full_item_width_and_row_height(self):
        combo = QComboBox(self.window)
        combo.setObjectName("files_peer")
        combo.addItems(("Synthetic laptop", "A longer synthetic destination"))
        combo.resize(120, 40)
        highlight_style.mark_combo(combo)
        view = combo.view()
        required_width = max(view.sizeHintForColumn(column)
                             for column in range(view.model().columnCount())) + 2 * view.frameWidth()
        required_height = sum(view.sizeHintForRow(row) for row in range(view.model().rowCount()))
        self.assertGreaterEqual(view.minimumWidth(), max(combo.width(), required_width))
        self.assertGreaterEqual(view.minimumHeight(), required_height)
        combo.deleteLater()

    def test_combo_filled_after_marking_refits_its_popup_to_the_padded_rows(self):
        # Pages mark a picker when it is polished and fill it on a later refresh.
        combo = QComboBox(self.window)
        highlight_style.mark_combo(combo)
        combo.setFixedWidth(60)
        combo.show()
        fixture.settle(self.app)
        combo.addItems(("Keyboard and mouse", "Mouse only", "Keyboard only"))
        fixture.settle(self.app)
        view = combo.view()
        required = view.sizeHintForColumn(0) + 2 * view.frameWidth()
        self.assertGreaterEqual(view.minimumWidth(), required)
        combo.showPopup()
        fixture.settle(self.app)
        try:
            self.assertTrue(view.isVisible())
            viewport = view.viewport().rect()
            for row in range(combo.count()):
                index = view.model().index(row, 0)
                needed = view.sizeHintForIndex(index).width()
                self.assertGreaterEqual(viewport.width(), needed, (index.data(), viewport, needed))
                self.assertLessEqual(view.visualRect(index).right(), viewport.right(), index.data())
        finally:
            combo.hidePopup()
            fixture.settle(self.app)
            combo.deleteLater()

    def test_transfers_peer_popup_keeps_full_rows_during_hover(self):
        window = self.window
        window._select_page("transfers")
        page = window.files_page
        page.refresh([("11" * 16, "Synthetic laptop")])
        combo = page.peer

        for width, height in ((640, 540), (1227, 1333)):
            for appearance in ("light", "dark"):
                with self.subTest(width=width, appearance=appearance):
                    window.resize(width, height)
                    window._apply_appearance(appearance)
                    widgets.reveal(combo)
                    fixture.settle(self.app)
                    combo.showPopup()
                    fixture.settle(self.app)
                    view = combo.view()
                    try:
                        self.assertTrue(view.isVisible())
                        self.assertEqual(combo.count(), 1)
                        index = combo.model().index(0, combo.modelColumn(), combo.rootModelIndex())
                        move_pointer(view.viewport(), view.visualRect(index).center())
                        fixture.settle(self.app)
                        rect = view.visualRect(index)
                        row_height = view.sizeHintForIndex(index).height()
                        self.assertEqual(rect.height(), row_height)
                        self.assertGreaterEqual(view.minimumHeight(), row_height + 2 * view.frameWidth())
                        self.assertTrue(view.viewport().rect().contains(rect),
                                        (index.data(), rect, view.viewport().rect()))
                    finally:
                        if view.isVisible():
                            combo.hidePopup()
                            fixture.settle(self.app)

    def test_click_on_combo_leaves_no_focus_ring_while_tab_paints_inset_ring(self):
        window = self.window
        window._select_page("transfers")
        page = window.files_page
        page.refresh([("11" * 16, "Synthetic laptop")])
        combo = page.peer
        widgets.reveal(combo)
        navigation = widgets.keyboard_navigation()
        self.addCleanup(navigation.set, False)
        QApplication.setActiveWindow(window)
        fixture.settle(self.app)

        navigation.set(False)
        combo.clearFocus()
        fixture.settle(self.app)
        unfocused = combo.grab().toImage()

        combo.setFocus(Qt.FocusReason.MouseFocusReason)
        fixture.settle(self.app)
        self.assertTrue(combo.hasFocus())
        self.assertEqual(combo.grab().toImage(), unfocused)

        navigation.set(True)
        combo.setFocus(Qt.FocusReason.TabFocusReason)
        fixture.settle(self.app)
        focused = combo.grab().toImage()
        scale = focused.devicePixelRatio()
        edge = round(highlight_style.INSET * scale)
        x = focused.width() // 2
        changes = [y for y in range(edge + 3) if unfocused.pixel(x, y) != focused.pixel(x, y)]
        self.assertTrue(changes)
        self.assertGreaterEqual(min(changes), edge - 1)

    def test_mounted_line_edit_paints_inset_hover_press_and_focus_states(self):
        window = self.window
        window._select_page("computers")
        window.connection_more.set_open(True)
        fixture.settle(self.app)
        field = window.port_entry
        widgets.reveal(field)
        QApplication.setActiveWindow(window)
        field.clearFocus()
        fixture.settle(self.app)

        target = field.rect().center()

        def ring_pixel():
            frame = field.grab().toImage()
            scale = frame.devicePixelRatio()
            return frame.pixelColor(round(target.x() * scale), round(highlight_style.INSET * scale))

        resting = ring_pixel()
        self.app.sendEvent(field, QEnterEvent(QPointF(target), QPointF(target), QPointF(target)))
        hovered = ring_pixel()
        QTest.mousePress(field, Qt.MouseButton.LeftButton, pos=target)
        pressed = ring_pixel()
        QTest.mouseRelease(field, Qt.MouseButton.LeftButton, pos=target)
        released = ring_pixel()
        self.assertEqual(len({pixel.name() for pixel in (resting, hovered, pressed)}), 3,
                         (resting.name(), hovered.name(), pressed.name()))
        self.assertEqual(released, hovered)


if __name__ == "__main__":
    unittest.main()
