"""Text in a popup or a field needs space from its border. The grouped popup rule used
4 px of vertical padding with no horizontal padding.

Check that QComboBox and QLineEdit padding rules keep the minimum inset in the theme
and inline styles, and that styled controls report it when built."""

import os
import re
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SHELL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SHELL))

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QComboBox, QLineEdit, QStyle, QStyleOptionComboBox,
                               QStyleOptionFrame, QWidget)

import highlight_style
import theme
from machines_win import PairCodeEdit

# Points between the outer edge of a field and its text: a one-point border and eight of padding.
# A focus rule may trade a point of padding for a point of border; the text does not move.
INSET = 9
RULE = re.compile(r"(Q(?:ComboBox|LineEdit)[^{};\n]*)\{+([^{}]*)\}")
# The pairing code has no border and draws each digit in a cell of its own.
EXEMPT = ('vernier="pair-code"',)
PATH_NOTE = 'QLineEdit[vernier="path-note"]'


def sides(body):
    """(left, right) padding a rule declares, or None when it declares none."""
    found = re.search(r"(?<![-\w])padding:\s*([^;]+)", body)
    if not found:
        return None
    values = [int(float(value)) for value in re.findall(r"(-?[\d.]+)(?:px)?", found.group(1))]
    if len(values) == 1:
        return values[0], values[0]
    if len(values) in (2, 3):
        return values[1], values[1]
    return values[3], values[1]


def border(body, inherited=1):
    found = re.search(r"(?<![-\w])border:\s*(\d+)(?:px)?(?=\s|;|$)", body)
    return int(found.group(1)) if found else inherited


def short_rules(text):
    """Every field or popup rule in a stylesheet whose text would sit closer than INSET to an edge."""
    short = []
    rules = RULE.findall(text)
    path_border = next((border(body) for selector, body in rules
                        if PATH_NOTE in (part.strip() for part in selector.split(","))), 1)
    for selector, body in rules:
        if "::" in selector or any(mark in selector for mark in EXEMPT):
            continue
        padding = sides(body)
        if padding is None:
            continue
        left, right = padding
        edge = border(body)
        if selector.strip() == f"{PATH_NOTE}:focus":
            # The focused receive path inherits its border. Native QLineEdit ink
            # starts 2 px inside the contents, where the idle custom paint starts at
            # the edge (b63d35acc).
            left += 2
            edge = border(body, inherited=path_border)
        if min(left, right) + edge < INSET:
            short.append(f"{selector.strip()} {{ {body.strip()} }}")
    return short


class FieldPaddingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.previous_stylesheet = self.app.styleSheet()
        theme.apply_stylesheet(self.app)
        self.host = QWidget()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        self.app.setStyleSheet(self.previous_stylesheet)

    def test_the_audit_sees_a_popup_with_no_side_padding(self):
        self.assertEqual(short_rules('QComboBox[grouped_choice="true"] { padding: 4px 0px; }'),
                         ['QComboBox[grouped_choice="true"] { padding: 4px 0px; }'])
        self.assertEqual(short_rules("QLineEdit:focus { border: 2px solid red; padding: 5px 7px; }"), [])

    def test_no_theme_rule_puts_text_against_the_border(self):
        self.assertEqual(short_rules(theme.stylesheet()), [])

    def test_focused_path_accounts_for_native_padding_and_its_border(self):
        base = f"{PATH_NOTE}, {PATH_NOTE}:focus {{ border: 2px solid transparent; padding: 2px 7px; }}"
        focus = f"{PATH_NOTE}:focus"
        self.assertEqual(short_rules(base + f"{focus} {{ padding: 2px 7px 2px 5px; }}"), [])
        for rule in ("padding: 2px 7px 2px 4px;", "border: 0; padding: 2px 7px 2px 5px;"):
            with self.subTest(rule=rule):
                self.assertEqual(short_rules(base + f"{focus} {{ {rule} }}"), [f"{focus} {{ {rule} }}"])

    def test_no_inline_style_puts_text_against_the_border(self):
        short = []
        for path in sorted(SHELL.glob("*.py")):
            for rule in short_rules(path.read_text(encoding="utf-8")):
                short.append(f"{path.name}: {rule}")
        self.assertEqual(short, [])

    def test_a_built_popup_and_field_keep_the_inset(self):
        plain = QComboBox(self.host)
        grouped = QComboBox(self.host)
        grouped.setProperty("grouped_choice", True)
        for combo in (plain, grouped):
            combo.addItem("Automatic")
            combo.resize(200, combo.sizeHint().height())
            combo.ensurePolished()
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            text = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
            with self.subTest(grouped=combo is grouped):
                self.assertGreaterEqual(text.left(), INSET)
                self.assertGreaterEqual(combo.width() - text.right() - 1, INSET)
        field = QLineEdit(self.host)
        field.setText("Office PC")
        field.resize(200, field.sizeHint().height())
        field.ensurePolished()
        option = QStyleOptionFrame()
        field.initStyleOption(option)
        text = field.style().subElementRect(QStyle.SubElement.SE_LineEditContents, option, field)
        self.assertGreaterEqual(text.left(), INSET)
        self.assertGreaterEqual(field.width() - text.right() - 1, INSET)

    def test_a_popup_keeps_room_between_its_text_and_its_arrow(self):
        combo = QComboBox(self.host)
        combo.addItem("Choose a paired computer")
        combo.resize(combo.sizeHint())
        combo.ensurePolished()
        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        style = combo.style()
        text = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
        arrow = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, combo)
        words = combo.fontMetrics().horizontalAdvance(combo.currentText())
        self.assertGreaterEqual(arrow.left() - (text.left() + words), 6)

    def test_closed_fields_paint_distinct_inset_hover_and_pressed_states(self):
        class ClosedCombo(QComboBox):
            def showPopup(self):
                pass

        self.host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.host.resize(400, 180)
        self.host.show()
        previous_dark = theme.is_dark()
        self.addCleanup(lambda: (theme.set_dark(previous_dark), theme.apply_stylesheet(self.app)))
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for field_type in (QLineEdit, ClosedCombo, PairCodeEdit):
                with self.subTest(dark=dark, field=field_type.__name__):
                    field = field_type(self.host)
                    field.setGeometry(30, 30, 320, 50)
                    field.show()
                    self.app.processEvents()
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
                    field.close()
                    self.assertEqual(len({pixel.name() for pixel in (resting, hovered, pressed)}), 3,
                                     (resting.name(), hovered.name(), pressed.name()))
                    self.assertEqual(released, hovered)
                    self.assertNotEqual(pressed, QColor(theme.colour("ground")))

    def test_closed_fields_paint_one_inset_focus_outline(self):
        self.host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.host.resize(400, 180)
        neutral = QLineEdit(self.host)
        neutral.move(20, 100)
        self.host.show()
        self.app.setActiveWindow(self.host)
        for field in (QLineEdit(self.host), QComboBox(self.host)):
            with self.subTest(field=type(field).__name__):
                field.setGeometry(30, 20, 300, 50)
                field.show()
                neutral.setFocus()
                self.app.processEvents()
                rest = field.grab().toImage()
                field.setFocus(Qt.FocusReason.TabFocusReason)
                self.app.processEvents()
                self.assertTrue(field.hasFocus())
                focus = field.grab().toImage()
                scale = focus.devicePixelRatio()
                edge = round(highlight_style.INSET * scale)
                x = focus.width() // 2
                changes = [y for y in range(edge + 3) if rest.pixel(x, y) != focus.pixel(x, y)]
                self.assertTrue(changes)
                self.assertGreaterEqual(min(changes), edge - 1)
                field.close()


if __name__ == "__main__":
    unittest.main()
